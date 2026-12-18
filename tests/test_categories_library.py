"""Phase 1 end-to-end tests for Categories, Library CRUD, versioning, and checks.

# ported from legacy tests/test_new_category.py (Library & category behaviour)
"""

from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.__main__ import main as cli_main
from compliance_agent.db import repo_categories, repo_changes, repo_library
from compliance_agent.domain import LibraryMark
from compliance_agent.services.categories import list_all_categories, new_category
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.library import (
    add_library_attribute,
    check_library,
    edit_library_attribute,
    mark_library_rows,
    retire_library_attribute,
    set_library_review_state,
)
from compliance_agent.ui import UserError
from tests.helpers import CaptureUI, make_pdf, temp_data_env

SPEC_PAGES = [[
    "Technical specification",
    "Screen size: minimum 75 inch",
    "A2 Contrast ratio 3000:1",
    "Wi-Fi 6 or higher",
    "Operating system: Android 13 or later",
    "Anti-glare glass with 7H hardness required",
    "Speakers: at least 2 x 15 W",
]]
SB75_PAGES = [[
    "ALPHA SB75 interactive display",
    "Screen size: 75 inch",
    "Brightness: 400 cd/m2",
    "Weight: 45 kg",
    "Wi-Fi 6 (802.11ax)",
    "Bluetooth 5.2",
    "Speakers: 2 x 16 W",
    "Android 13",
    "Warranty: 3 years",
]]
SB65_PAGES = [["ALPHA SB65", "Screen size: 65 inch", "Weight: 35 kg"]]
X75_PAGES = [[
    "BETA X75 panel",
    "Screen size: 75 inch",
    "Brightness 350 nits",
    "Weight 48 kg",
    "Touch: 40 points",
    "Windows 11",
]]
SB55_PAGES = [["ALPHA SB55 interactive display", "Screen size: 55 inch", "Weight: 25 kg"]]


def _draft_item(section, attr, unit, check, prio, kw, evidence, origin, mapping=""):
    return {
        "section": section,
        "attribute": attr,
        "unit": unit,
        "check": check,
        "priority": prio,
        "look_for": f"{attr} as stated.",
        "keywords": kw,
        "exclude": "",
        "mapping": mapping,
        "evidence": evidence,
        "evidence_from": origin,
    }


LIBRARY_REPLY = {
    "notes": "",
    "rows": [
        _draft_item("Display", "Screen size", "inch", "MIN", "Important", "screen; size; inch*", "Screen size: minimum 75 inch", "client"),
        _draft_item("Physical", "Weight", "kg", "MIN", "Optional", "weight", "Weight: 45 kg", "datasheet"),
        _draft_item("Connectivity", "Wi-Fi version", "", "MIN", "Important", "wi fi; wifi", "Wi-Fi 6 or higher", "client", mapping="Wi-Fi 6=6; Wi-Fi 6E=6.5"),
        _draft_item("Display", "Brightness", "cd/m2", "MAX", "Important", "brightness; nits", "Brightness: 400 cd/m2", "datasheet"),
        _draft_item("Connectivity", "Bluetooth version", "version", "MIN", "Optional", "bluetooth", "Bluetooth 5.2", "datasheet"),
        _draft_item("Touch", "Touch points", "count", "MIN", "Important", "touch", "Touch points: 50", "datasheet"),
        _draft_item("Platform", "Operating system", "version", "CONTAINS", "Important", "android; windows", "Operating system: Android 13 or later", "client"),
        _draft_item("C Audio", "Speaker output", "W", "MIN", "Optional", "audio", "Speakers: at least 2 x 15 W", "client"),
        _draft_item("Warranty", "Warranty", "years", "MIN", "Mandatory", "warranty; year*", "", "typical"),
        _draft_item("Display", "Contrast ratio", "ratio", "MIN", "Important", "contrast ratio; contrast; x", "3000:1", "client"),
    ],
}

EXPECTED_IDS = {
    "Screen size": "SB-A01",
    "Brightness": "SB-A02",
    "Contrast ratio": "SB-A03",
    "Weight": "SB-B01",
    "Wi-Fi version": "SB-C01",
    "Bluetooth version": "SB-C02",
    "Touch points": "SB-D01",
    "Operating system": "SB-E01",
    "Speaker output": "SB-F01",
    "Warranty": "SB-G01",
}


class TestCategoriesAndLibrary(unittest.TestCase):
    def _setup_mock_env(self, root, data_paths, location_file):
        cap = CaptureUI()
        with ui.use(cap):
            init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
        mock_dir = root / "mock"
        mock_dir.mkdir(parents=True, exist_ok=True)
        return cap, mock_dir

    def test_new_category_flow_library_apply_and_suggest_keywords(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            cap, mock_dir = self._setup_mock_env(root, data_paths, location_file)

            # 1. Empty folders: stops cleanly and reports what is missing without creating category.
            with ui.use(cap):
                res_empty = new_category(
                    "smartboard",
                    prefix="SB",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(res_empty.needs_files)
            self.assertIsNone(res_empty.category)
            self.assertIn("EMPTY", cap.output_text)
            self.assertTrue(data_paths.category_datasheets("smartboard").is_dir())
            self.assertTrue(data_paths.category_incoming("smartboard").is_dir())
            self.assertEqual(list_all_categories(data_dir=data_paths.root), [])

            # 2. Populate brand subfolders, loose files, redacted client PDF, and mock reply.
            ds = data_paths.category_datasheets("smartboard")
            make_pdf(ds / "Alpha" / "ALPHA SB75.pdf", SB75_PAGES)
            make_pdf(ds / "Alpha" / "ALPHA SB65.pdf", SB65_PAGES)
            make_pdf(ds / "BETA X75.pdf", X75_PAGES)
            make_pdf(ds / "ALPHA SB55.pdf", SB55_PAGES)
            make_pdf(data_paths.category_client_docs("smartboard") / "Smartboard Spec.pdf", SPEC_PAGES)
            (mock_dir / "smartboard.library.json").write_text(json.dumps(LIBRARY_REPLY), encoding="utf-8")

            # 3. Dry run writes review CSV only, leaves DB empty, anonymizes client filename.
            cap.messages.clear()
            with ui.use(cap):
                res_dry = new_category(
                    "smartboard",
                    prefix="SB",
                    profile="mock",
                    dry_run=True,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertTrue(res_dry.dry_run)
            self.assertFalse(res_dry.needs_files)
            self.assertIsNone(res_dry.category)
            self.assertIsNotNone(res_dry.review_csv)
            self.assertTrue(res_dry.review_csv.is_file())
            self.assertEqual(list_all_categories(data_dir=data_paths.root), [])
            self.assertIn("ALPHA SB75, BETA X75", cap.output_text)
            sent_bundle = (data_paths.logs / "new-category" / "smartboard.txt").read_text(encoding="utf-8")
            self.assertNotIn("Smartboard Spec", sent_bundle)
            self.assertIn("CLIENT SPECIFICATION 1", sent_bundle)
            self.assertIn("Anti-glare glass", res_dry.review_csv.read_text(encoding="utf-8-sig"))

            # 4. Real run uses cached draft and saves category + 10 attributes in SQLite.
            with ui.use(cap):
                res_real = new_category(
                    "smartboard",
                    prefix="SB",
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertTrue(res_real.from_cache)
            self.assertIsNotNone(res_real.category)
            self.assertFalse(res_real.category.is_reviewed)
            self.assertEqual(res_real.row_count, 10)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                attrs = repo_library.list_attributes(conn, res_real.category.id)
            finally:
                conn.close()

            by_name = {a.name: a for a in attrs}
            self.assertEqual({k: v.attr_id for k, v in by_name.items()}, EXPECTED_IDS)
            self.assertEqual(by_name["Speaker output"].section, "F Audio")
            self.assertIn("lower-is-better", by_name["Weight"].flag)
            self.assertIn("higher-is-better", by_name["Brightness"].flag)
            self.assertIn("without a unit", by_name["Wi-Fi version"].flag)
            self.assertNotIn("no mapping", by_name["Wi-Fi version"].flag)
            self.assertIn("no mapping", by_name["Bluetooth version"].flag)
            self.assertIn("not found in the documents", by_name["Touch points"].flag)
            self.assertIn("unit 'version'", by_name["Operating system"].flag)
            self.assertIn("own evidence", by_name["Speaker output"].flag)
            self.assertEqual(by_name["Warranty"].default_priority, "Important")
            self.assertIn("Mandatory is set per client", by_name["Warranty"].flag)
            self.assertEqual(by_name["Screen size"].flag, "")
            self.assertEqual(by_name["Weight"].suggested_fix, "Check → MAX")
            self.assertEqual(by_name["Operating system"].suggested_fix, "Unit → (none)")
            self.assertEqual(by_name["Contrast ratio"].suggested_fix, "Keywords → contrast ratio; contrast")
            self.assertEqual(by_name["Touch points"].suggested_fix, "")

            # Duplicate category refused.
            with self.assertRaises(UserError):
                with ui.use(cap):
                    new_category("smartboard", profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)

            # 5. library --apply with nothing marked raises UserError.
            with self.assertRaises(UserError):
                with ui.use(cap):
                    check_library("smartboard", apply=True, data_dir=data_paths.root)

            # Mark rows (Weight, Contrast ratio, Screen size hand-edited, Touch points invalid fix)
            mark_res = mark_library_rows(
                "smartboard",
                [
                    LibraryMark("SB-B01", apply=True),
                    LibraryMark("SB-A03", apply=True),
                    LibraryMark("SB-A01", apply=True, suggested_fix="Keywords → screen size; panel size"),
                ],
                who="reviewer",
                data_dir=data_paths.root,
            )
            self.assertEqual(mark_res.ticked, 3)

            # A check-only pass preserves existing apply marks.
            with ui.use(cap):
                check_only = check_library("smartboard", data_dir=data_paths.root)
            self.assertEqual(check_only.applied_count, 0)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                sb_b01 = repo_library.get_attribute(conn, res_real.category.id, "SB-B01")
                sb_a01 = repo_library.get_attribute(conn, res_real.category.id, "SB-A01")
                self.assertEqual(sb_b01.fix_state, "apply")
                self.assertEqual(sb_a01.suggested_fix, "Keywords → screen size; panel size")
            finally:
                conn.close()

            # Apply marks cleanly; Weight bumps library_version (check_type changed).
            with ui.use(cap):
                applied_res = check_library("smartboard", apply=True, who="reviewer", data_dir=data_paths.root)
            self.assertEqual(applied_res.applied_count, 3)
            self.assertTrue(applied_res.version_bumped)
            self.assertEqual(applied_res.category.library_version, 2)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                sb_b01 = repo_library.get_attribute(conn, res_real.category.id, "SB-B01")
                sb_a03 = repo_library.get_attribute(conn, res_real.category.id, "SB-A03")
                sb_a01 = repo_library.get_attribute(conn, res_real.category.id, "SB-A01")
                self.assertEqual(sb_b01.check_type, "MAX")
                self.assertEqual(sb_b01.fix_state, "")
                self.assertNotIn("lower-is-better", sb_b01.flag)
                self.assertEqual(sb_a03.keywords, "contrast ratio; contrast")
                self.assertEqual(sb_a01.keywords, "screen size; panel size")
            finally:
                conn.close()

            # 6. --suggest-keywords (mock): keeps only datasheet-verified phrases, never sends client evidence.
            (mock_dir / "smartboard.keywords.json").write_text(
                json.dumps({
                    "rows": [
                        {"id": "SB-F01", "keywords": ["Speakers", "sound bar", "audio"], "note": ""},
                        {"id": "SB-A03", "keywords": ["contrast"], "note": ""},
                        {"id": "SB-XX9", "keywords": ["Weight"], "note": ""},
                    ]
                }),
                encoding="utf-8",
            )
            cap.messages.clear()
            with ui.use(cap):
                check_library(
                    "smartboard",
                    suggest_keywords=True,
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertIn("1 phrase(s) kept, 3 dropped", cap.output_text)
            kw_sent = (data_paths.logs / "library" / "smartboard.txt").read_text(encoding="utf-8")
            self.assertNotIn("minimum 75 inch", kw_sent)
            self.assertNotIn("Smartboard Spec", kw_sent)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                sb_f01 = repo_library.get_attribute(conn, res_real.category.id, "SB-F01")
                self.assertEqual(sb_f01.suggested_fix, "Keywords → audio; Speakers")
                self.assertIn("AI-suggested keywords, found in the datasheets: Speakers", sb_f01.flag)
            finally:
                conn.close()

            # 7. Duplicate datasheet filename across brand subfolders stops check_library.
            shutil.copy(ds / "Alpha" / "ALPHA SB75.pdf", ds / "ALPHA SB75.pdf")
            with self.assertRaises(UserError) as ctx:
                with ui.use(cap):
                    check_library("smartboard", data_dir=data_paths.root)
            self.assertIn("more than one folder", str(ctx.exception))

    def test_library_crud_versioning_keep_survival_and_mark_validation(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            cap, _mock_dir = self._setup_mock_env(root, data_paths, location_file)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
                    a1, v1 = repo_library.add_attribute(
                        conn,
                        cat.id,
                        attr_id="SB-A01",
                        section="A Display",
                        name="Screen size",
                        check_type="MIN",
                        default_priority="Important",
                        unit="inch",
                        look_for="Diagonal size",
                        keywords="screen; size",
                        who="tester",
                    )
                    self.assertEqual(v1, 2)
                    a2, v2 = repo_library.add_attribute(
                        conn,
                        cat.id,
                        attr_id="SB-A02",
                        section="A Display",
                        name="Weight",
                        check_type="MIN",
                        default_priority="Optional",
                        unit="kg",
                        keywords="weight",
                        who="tester",
                    )
                    self.assertEqual(v2, 3)
            finally:
                conn.close()

            # Mark reviewed at v3.
            with ui.use(cap):
                cat_rev = set_library_review_state("smartboard", reviewed=True, who="tester", data_dir=data_paths.root)
            self.assertTrue(cat_rev.is_reviewed)
            self.assertEqual(cat_rev.library_reviewed_version, 3)

            # Editing keywords (D16: never sent to AI) does NOT bump library_version or break review gate.
            _attr, cat_after_kw, bumped_kw = edit_library_attribute(
                "smartboard",
                "SB-A01",
                updates={"keywords": "screen; display; panel"},
                who="tester",
                data_dir=data_paths.root,
            )
            self.assertFalse(bumped_kw)
            self.assertTrue(cat_after_kw.is_reviewed)
            self.assertEqual(cat_after_kw.library_version, 3)

            # Editing name (AI-visible) DOES bump library_version and trips D22 gate while keeping history.
            _attr, cat_after_name, bumped_name = edit_library_attribute(
                "smartboard",
                "SB-A01",
                updates={"name": "Diagonal screen size"},
                who="tester",
                data_dir=data_paths.root,
            )
            self.assertTrue(bumped_name)
            self.assertEqual(cat_after_name.library_version, 4)
            self.assertEqual(cat_after_name.library_reviewed_version, 3)
            self.assertFalse(cat_after_name.is_reviewed)

            # Re-review at v4, then retire SB-A02 -> bumps to v5, cannot reuse SB-A02.
            with ui.use(cap):
                set_library_review_state("smartboard", reviewed=True, who="tester", data_dir=data_paths.root)
            retired_a2, cat_after_retire = retire_library_attribute(
                "smartboard", "SB-A02", who="tester", data_dir=data_paths.root
            )
            self.assertEqual(retired_a2.retired_in, 5)
            self.assertFalse(cat_after_retire.is_reviewed)
            with self.assertRaises(UserError):
                add_library_attribute(
                    "smartboard",
                    attr_id="SB-A02",
                    section="A Display",
                    name="Duplicate ID",
                    check_type="MIN",
                    data_dir=data_paths.root,
                )

            # Add an attribute with a flag (Weight MIN), mark Keep (D60).
            add_library_attribute(
                "smartboard",
                attr_id="SB-B01",
                section="B Physical",
                name="Weight",
                check_type="MIN",
                default_priority="Optional",
                unit="kg",
                keywords="weight",
                data_dir=data_paths.root,
            )
            with ui.use(cap):
                check_library("smartboard", data_dir=data_paths.root)
            mark_library_rows("smartboard", [LibraryMark("SB-B01", keep=True)], data_dir=data_paths.root)

            # Same flags -> Keep survives.
            with ui.use(cap):
                res_kept = check_library("smartboard", data_dir=data_paths.root)
            self.assertEqual(res_kept.kept, ("SB-B01",))
            self.assertEqual(res_kept.keep_dropped, ())

            # Flag changes (remove unit -> adds no_unit flag) -> Keep automatically drops so user sees it.
            edit_library_attribute("smartboard", "SB-B01", updates={"unit": ""}, data_dir=data_paths.root)
            with ui.use(cap):
                res_dropped = check_library("smartboard", data_dir=data_paths.root)
            self.assertEqual(res_dropped.kept, ())
            self.assertEqual(res_dropped.keep_dropped, ("SB-B01",))

            # apply_library_marks is all-or-nothing: one invalid mark aborts all marks.
            with self.assertRaises(UserError):
                mark_library_rows(
                    "smartboard",
                    [
                        LibraryMark("SB-A01", keep=True),
                        LibraryMark("SB-B01", apply=True, suggested_fix="Colour -> red"),
                    ],
                    data_dir=data_paths.root,
                )
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                sb_a01 = repo_library.get_attribute(conn, cat.id, "SB-A01")
                self.assertEqual(sb_a01.fix_state, "")
                # Verify changes audit table recorded edits and retirements.
                all_changes = repo_changes.list_changes(conn)
                self.assertTrue(any(c.field == "keywords" for c in all_changes))
                self.assertTrue(any(c.field == "retired_in" for c in all_changes))
                self.assertTrue(any(c.field == "library_reviewed_version" for c in all_changes))
            finally:
                conn.close()

    def test_cli_new_category_missing_client_spec_returns_nonzero(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            (data_paths.datasheets / "smartboard").mkdir(parents=True, exist_ok=True)
            make_pdf(
                data_paths.datasheets / "smartboard" / "BrandX.pdf",
                [["BrandX 75 inch smartboard datasheet."]],
            )
            with ui.use(cap):
                rc = cli_main(
                    [
                        "new-category",
                        "--data-dir",
                        str(data_paths.root),
                        "--profile",
                        "mock",
                        "smartboard",
                    ]
                )
            self.assertNotEqual(rc, 0)

    def test_t02_new_category_skips_unreadable_and_encrypted_pdfs(self) -> None:
        from pypdf import PdfWriter

        with temp_data_env() as (root, data_paths, location_file):
            cap, mock_dir = self._setup_mock_env(root, data_paths, location_file)

            ds = data_paths.category_datasheets("smartboard")
            ds.mkdir(parents=True, exist_ok=True)
            (ds / "BrokenBrand" / "Broken.pdf").parent.mkdir(parents=True, exist_ok=True)
            (ds / "BrokenBrand" / "Broken.pdf").write_bytes(b"not a pdf")
            (ds / "LockedBrand").mkdir(parents=True, exist_ok=True)
            writer = PdfWriter()
            writer.add_blank_page(200, 200)
            writer.encrypt("secret")
            with open(ds / "LockedBrand" / "Locked.pdf", "wb") as fh:
                writer.write(fh)
            make_pdf(ds / "Alpha" / "ALPHA SB75.pdf", SB75_PAGES)

            cdir = data_paths.category_client_docs("smartboard")
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "01_BrokenSpec.pdf").write_bytes(b"damaged spec")
            make_pdf(cdir / "02_ValidSpec.pdf", SPEC_PAGES)
            (mock_dir / "smartboard.library.json").write_text(json.dumps(LIBRARY_REPLY), encoding="utf-8")

            with ui.use(cap):
                res = new_category(
                    "smartboard",
                    prefix="SB",
                    profile="mock",
                    dry_run=True,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertIsNotNone(res.review_csv)
            self.assertGreater(res.row_count, 0)
            self.assertIn("Broken.pdf", cap.output_text)
            self.assertIn("Locked.pdf", cap.output_text)
            self.assertIn("01_BrokenSpec.pdf", cap.output_text)

    def test_t06_draft_rows_splits_combined_multi_measurement_attributes(self) -> None:
        from compliance_agent.services.categories import draft_rows
        from compliance_agent.validate.keywords import tokens
        from compliance_agent.validate.library_checks import run_checks
        from compliance_agent.validate.quotes import DocText

        reply = {
            "notes": "",
            "rows": [
                _draft_item("Power", "Power supply", "V / Hz", "COVERS", "Important", "power; voltage", "100-240 V, 50/60 Hz", "client"),
                _draft_item("Environment", "Operating temperature and humidity", "°C / %", "COVERS", "Optional", "operating", "0 to 40 C, 20 to 80 %", "datasheet"),
                _draft_item("Physical", "Weight and noise", "kg / dB", "MAX", "Optional", "weight; noise", "3.5 kg, 30 dB", "datasheet"),
                _draft_item("Other", "Power spec", "W, dB", "MAX", "Optional", "power", "200 W, 30 dB", "datasheet"),
            ],
        }
        rows, notes = draft_rows(reply, "PR")
        names = [(r.attr_id, r.name, r.unit, r.check_type) for r in rows]
        self.assertEqual(
            names,
            [
                ("PR-A01", "Input voltage", "V", "COVERS"),
                ("PR-A02", "Mains frequency", "Hz", "COVERS"),
                ("PR-B01", "Operating temperature", "°C", "COVERS"),
                ("PR-B02", "Operating humidity", "%", "COVERS"),
                ("PR-C01", "Weight", "kg", "MAX"),
                ("PR-C02", "noise", "dB", "MAX"),
                ("PR-D01", "Power spec", "W, dB", "MAX"),
            ],
        )
        self.assertTrue(any("Power supply" in n and "Input voltage" in n and "Mains frequency" in n for n in notes))

        doc = "100-240 V, 50/60 Hz\n0 to 40 C, 20 to 80 %\n3.5 kg, 30 dB\n200 W, 30 dB"
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}
        self.assertFalse(any("split into two separate attributes" in f for f in by_id["PR-A01"].flags))
        self.assertFalse(any("split into two separate attributes" in f for f in by_id["PR-A02"].flags))
        self.assertTrue(any("split into two separate attributes" in f for f in by_id["PR-D01"].flags))

    def test_u01_draft_rows_merges_split_covers_pairs_and_keeps_min_max_pairs(self) -> None:
        from compliance_agent.services.categories import draft_rows
        from compliance_agent.validate.keywords import tokens
        from compliance_agent.validate.library_checks import run_checks
        from compliance_agent.validate.quotes import DocText

        reply = {
            "notes": "",
            "rows": [
                _draft_item("Power", "Input voltage lower limit", "V", "COVERS", "Important", "voltage; lower", "100-240 V", "client"),
                _draft_item("Power", "Input voltage upper limit", "V", "COVERS", "Important", "voltage; upper", "100-240 V", "datasheet"),
                _draft_item("Power", "Minimum mains frequency", "Hz", "COVERS", "Important", "frequency", "50/60 Hz", "client"),
                _draft_item("Power", "Maximum mains frequency", "Hz", "COVERS", "Optional", "hz", "50/60 Hz", "datasheet"),
                _draft_item("Env", "Operating temperature (min)", "°C", "COVERS", "Optional", "temp*", "0 to 40 C", "datasheet"),
                _draft_item("Env", "Operating temperature (max)", "°C", "COVERS", "Optional", "temperature", "0 to 40 C", "datasheet"),
                _draft_item("Env", "Storage humidity lower limit", "%", "COVERS", "Optional", "humidity", "20 to 80 %", "datasheet"),
                # Non-COVERS MIN/MAX pairs must stay separate:
                _draft_item("Optics", "Throw ratio minimum", "ratio", "MAX", "Optional", "throw", "1.2 - 1.8", "datasheet"),
                _draft_item("Optics", "Throw ratio maximum", "ratio", "MIN", "Optional", "throw", "1.2 - 1.8", "datasheet"),
            ],
        }
        rows, notes = draft_rows(reply, "PR")
        summary = [(r.attr_id, r.name, r.unit, r.check_type) for r in rows]
        self.assertEqual(
            summary,
            [
                ("PR-A01", "Input voltage", "V", "COVERS"),
                ("PR-A02", "Mains frequency", "Hz", "COVERS"),
                ("PR-B01", "Operating temperature", "°C", "COVERS"),
                ("PR-B02", "Storage humidity lower limit", "%", "COVERS"),
                ("PR-C01", "Throw ratio minimum", "ratio", "MAX"),
                ("PR-C02", "Throw ratio maximum", "ratio", "MIN"),
            ],
        )
        self.assertTrue(any("merged split COVERS rows" in n and "Input voltage" in n for n in notes))

        doc = "100-240 V\n50/60 Hz\n0 to 40 C\n20 to 80 %\n1.2 - 1.8"
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}
        self.assertFalse(any("must be ONE row" in f for f in by_id["PR-A01"].flags))
        # Unpaired single lower-limit COVERS row is flagged for review.
        self.assertTrue(any("must be ONE row holding both ends" in f for f in by_id["PR-B02"].flags))

    def test_w04_unit_or_check_change_moves_specs_pending_and_flags_requirements(self) -> None:
        from compliance_agent.db import repo_products, repo_projects, repo_requirements, repo_specs
        from compliance_agent.db.repo_requirements import RequirementInsert
        from compliance_agent.domain import AttributeDraft
        from compliance_agent.services.library import (
            get_attribute_edit_impact,
            get_library_marks_edit_impact,
        )
        from compliance_agent.validate.specs import ValidatedSpecRow

        with temp_data_env() as (_root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=location_file, save_location_file=False)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="projector", label="Projector", id_prefix="PR")
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("PR-A01", "A Physical", "Weight", "kg", "MAX", "Important", "Weight in kg.", "weight", "", "", 10),
                            AttributeDraft("PR-A02", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal size.", "size", "", "", 20),
                        ],
                    )
                    p1 = repo_products.create_product(conn, category_id=cat.id, model="ProjOne", brand="Acme")
                    p_del = repo_products.create_product(conn, category_id=cat.id, model="ProjDeleted", brand="Acme")
                    conn.execute("UPDATE products SET deleted_at = '2026-01-01T00:00:00' WHERE id = ?", (p_del.id,))
                    id_map = {a.attr_id: a.id for a in attrs}
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p1.id,
                        attr_id_to_db=id_map,
                        rows=[
                            ValidatedSpecRow("ProjOne", "PR-A01", 6.8, "6.8", 6.8, None, None, 1, "p.1", 1, "6.8 kg", "", "ok"),
                            ValidatedSpecRow("ProjOne", "PR-A02", 80, "80", 80.0, None, None, 1, "p.1", 1, "80 inch", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p_del.id,
                        attr_id_to_db=id_map,
                        rows=[
                            ValidatedSpecRow("ProjDeleted", "PR-A01", 5.0, "5", 5.0, None, None, 1, "p.1", 1, "5 kg", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
                    proj = repo_projects.create_project(
                        conn, category_id=cat.id, name="Hall Tender", source="typed", document_name="hall", stage="checked"
                    )
                    repo_requirements.replace_project_requirements(
                        conn,
                        proj.id,
                        [
                            RequirementInsert(attrs[0].id, "", "MAX", 7.0, None, "Mandatory", "Weight max 7 kg", "High", "Checked by hand", "2026-12-01T00:00:00"),
                            RequirementInsert(attrs[1].id, "", "MIN", 75.0, None, "Important", "75 inch min", "High", "Typed by hand", "2026-12-01T00:00:00"),
                        ],
                    )
            finally:
                conn.close()

            impact = get_attribute_edit_impact("projector", "PR-A01", data_dir=data_paths.root)
            self.assertEqual((impact.spec_count, impact.requirement_count, impact.project_count), (1, 1, 1))
            marks_impact = get_library_marks_edit_impact(
                "projector", {"PR-A01": "Unit → g"}, data_dir=data_paths.root
            )
            self.assertEqual(marks_impact, impact)

            # 1. Name/keywords edit leaves specs & requirements alone.
            with ui.use(cap):
                edit_library_attribute("projector", "PR-A02", updates={"keywords": "screen; size; panel"}, data_dir=data_paths.root)

            # 2. Unit change moves PR-A01 spec to Pending, flags project requirement CHECK, and logs both.
            cap.messages.clear()
            with ui.use(cap):
                edit_library_attribute("projector", "PR-A01", updates={"unit": "g"}, data_dir=data_paths.root)
            self.assertIn("1 saved product value(s) to Pending", cap.output_text)
            self.assertIn("1 requirement(s) CHECK", cap.output_text)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                specs = {s.attr_id: s for s in repo_specs.list_current_specs(conn, p1.id)}
                self.assertEqual(specs["PR-A01"].review, "pending")
                self.assertIn("unit 'kg' → 'g'", specs["PR-A01"].why)
                self.assertEqual(specs["PR-A02"].review, "auto")

                reqs = {r.attr_id: r for r in repo_requirements.list_requirements(conn, proj.id)}
                self.assertTrue(reqs["PR-A01"].check_note.startswith("CHECK:"))
                self.assertIn("unit 'kg' → 'g'", reqs["PR-A01"].check_note)
                self.assertIsNone(reqs["PR-A01"].checked_at)
                self.assertFalse(reqs["PR-A02"].check_note.startswith("CHECK:"))

                updated_proj = repo_projects.require_project(conn, cat.id, "Hall Tender")
                self.assertEqual(updated_proj.stage, "mapped")
            finally:
                conn.close()

            # 3. Check-type change on PR-A02 via edit_library_attribute also invalidates specs & requirements.
            cap.messages.clear()
            with ui.use(cap):
                edit_library_attribute("projector", "PR-A02", updates={"check_type": "RANGE"}, data_dir=data_paths.root)
            self.assertIn("1 saved product value(s) to Pending", cap.output_text)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                specs = {s.attr_id: s for s in repo_specs.list_current_specs(conn, p1.id)}
                reqs = {r.attr_id: r for r in repo_requirements.list_requirements(conn, proj.id)}
                self.assertEqual(specs["PR-A02"].review, "pending")
                self.assertIn("check type 'MIN' → 'RANGE'", specs["PR-A02"].why)
                self.assertTrue(reqs["PR-A02"].check_note.startswith("CHECK:"))
            finally:
                conn.close()

    def test_z06_long_client_tender_not_cut_at_20k_and_truncation_warns(self) -> None:
        from compliance_agent.services.categories import bundle_documents

        # 1. Client tender of 30,000 chars must not be cut at 20,000; 25,000-char datasheet is cut and warns.
        warns: list[str] = []
        bundle = bundle_documents(
            [(Path("secret_client_tender.pdf"), "A" * 30000)],
            [("Alpha", Path("ALPHA SB75.pdf"), "B" * 25000)],
            warnings=warns,
        )
        self.assertIn("A" * 30000, bundle)
        self.assertNotIn("secret_client_tender.pdf", bundle)
        self.assertEqual(len(warns), 1)
        self.assertIn("ALPHA SB75.pdf", warns[0])
        self.assertIn("5,000", warns[0])

        # 2. Extremely huge client tender (90,000 chars) cuts at 80,000 and warns using filename locally.
        warns2: list[str] = []
        bundle2 = bundle_documents(
            [(Path("huge_tender.pdf"), "C" * 90000)],
            [],
            warnings=warns2,
        )
        self.assertNotIn("huge_tender.pdf", bundle2)
        self.assertIn("rest of the document cut", bundle2)
        self.assertEqual(len(warns2), 1)
        self.assertIn("huge_tender.pdf", warns2[0])
        self.assertIn("10,000", warns2[0])

        # 3. End-to-end new_category and check_library(suggest_keywords=True) surface cut_warnings and ui.say WARNING.
        with temp_data_env() as (root, data_paths, location_file):
            cap, mock_dir = self._setup_mock_env(root, data_paths, location_file)
            ds = data_paths.category_datasheets("longdoc")
            c_red = data_paths.category_client_docs("longdoc")
            c_inc = data_paths.category_incoming("longdoc")
            ds.mkdir(parents=True, exist_ok=True)
            c_red.mkdir(parents=True, exist_ok=True)
            c_inc.mkdir(parents=True, exist_ok=True)

            long_spec_lines = ["Screen size: minimum 75 inch"] + [
                f"Requirement line {i:03d}: vendor must provide documentation item number {i:03d}"
                for i in range(420)
            ]  # > 25,000 chars, < 80,000 chars
            long_ds_lines = ["ALPHA SB75 interactive display", "Screen size: 75 inch"] + [
                f"Specification detail {i:03d}: hardware support note and compliance clause {i:03d}"
                for i in range(350)
            ]  # > 20,000 chars
            make_pdf(c_red / "LongTender.pdf", [long_spec_lines[i : i + 40] for i in range(0, len(long_spec_lines), 40)])
            make_pdf(ds / "ALPHA LONG.pdf", [long_ds_lines[i : i + 40] for i in range(0, len(long_ds_lines), 40)])
            (mock_dir / "longdoc.library.json").write_text(
                json.dumps({
                    "notes": "",
                    "rows": [
                        _draft_item("Display", "Screen size", "inch", "MIN", "Important", "screen size", "Screen size: minimum 75 inch", "client"),
                        _draft_item("Physical", "Weight", "kg", "MAX", "Optional", "", "", "typical"),
                    ],
                }),
                encoding="utf-8",
            )
            (mock_dir / "longdoc.keywords.json").write_text(
                json.dumps({"rows": [{"id": "LD-B01", "keywords": ["Specification detail"], "note": ""}]}),
                encoding="utf-8",
            )

            with ui.use(cap):
                res = new_category(
                    "longdoc",
                    label="Long Doc",
                    prefix="LD",
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(len(res.cut_warnings), 1)
            self.assertIn("ALPHA LONG.pdf", res.cut_warnings[0])
            self.assertIn("WARNING:", cap.output_text)
            self.assertIn("ALPHA LONG.pdf", cap.output_text)
            sent_bundle = (data_paths.logs / "new-category" / "longdoc.txt").read_text(encoding="utf-8")
            self.assertIn("Requirement line 419", sent_bundle)

            cap.messages.clear()
            with ui.use(cap):
                chk = check_library(
                    "longdoc",
                    suggest_keywords=True,
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(len(chk.cut_warnings), 1)
            self.assertIn("ALPHA LONG.pdf", chk.cut_warnings[0])
            self.assertIn("WARNING:", cap.output_text)
            self.assertIn("ALPHA LONG.pdf", cap.output_text)

    def test_y03_attribute_unit_or_check_change_clears_overrides_and_logs(self) -> None:
        from compliance_agent.db import repo_products, repo_projects, repo_requirements, repo_specs
        from compliance_agent.db.repo_requirements import RequirementInsert
        from compliance_agent.domain import AttributeDraft
        from compliance_agent.services.projects import create_product_target_project
        from compliance_agent.services.rank import list_project_overrides, set_project_override
        from compliance_agent.validate.specs import ValidatedSpecRow

        with temp_data_env() as (root, data_paths, location_file):
            cap, _mock_dir = self._setup_mock_env(root, data_paths, location_file)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="projector", label="Projector", id_prefix="PR")
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("PR-A01", "A Display", "Brightness", "lm", "MIN", "Important", "Lumens.", "brightness", "", "", 10),
                            AttributeDraft("PR-A02", "A Physical", "Weight", "kg", "MAX", "Important", "Weight.", "weight", "", "", 20),
                        ],
                    )
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                    p_cand = repo_products.create_product(conn, category_id=cat.id, model="Cand-A", brand="Acme")
                    p_ref = repo_products.create_product(conn, category_id=cat.id, model="Ref-A", brand="Acme")
                    id_map = {a.attr_id: a.id for a in attrs}
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p_cand.id,
                        attr_id_to_db=id_map,
                        rows=[
                            ValidatedSpecRow("Cand-A", "PR-A01", 4000, "4000", 4000.0, None, None, 1, "p.1", 1, "4000 lm", "", "auto"),
                            ValidatedSpecRow("Cand-A", "PR-A02", 4.5, "4.5", 4.5, None, None, 1, "p.1", 1, "4.5 kg", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p_ref.id,
                        attr_id_to_db=id_map,
                        rows=[
                            ValidatedSpecRow("Ref-A", "PR-A01", 4500, "4500", 4500.0, None, None, 1, "p.1", 1, "4500 lm", "", "auto"),
                            ValidatedSpecRow("Ref-A", "PR-A02", 4.0, "4.0", 4.0, None, None, 1, "p.1", 1, "4.0 kg", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
                    typed_proj = repo_projects.create_project(
                        conn, category_id=cat.id, name="Typed Ov", source="typed", document_name="", stage="checked"
                    )
                    repo_requirements.replace_project_requirements(
                        conn,
                        typed_proj.id,
                        [
                            RequirementInsert(attrs[0].id, "", "MIN", 4200.0, None, "Important", "4200 lm min", "High", "Typed", "2026-12-01T00:00:00"),
                            RequirementInsert(attrs[1].id, "", "MAX", 4.0, None, "Important", "4.0 kg max", "High", "Typed", "2026-12-01T00:00:00"),
                        ],
                    )
                    repo_projects.init_project_ticks(conn, typed_proj.id, cat.id)
                    reqs = {r.attr_id: r for r in repo_requirements.list_requirements(conn, typed_proj.id)}
            finally:
                conn.close()

            with ui.use(cap):
                create_product_target_project("projector", "Ref Ov", "Ref-A", data_dir=data_paths.root)
                set_project_override(
                    "projector", "Typed Ov", "Cand-A", "MEETS", note="ok lumens", requirement_id=reqs["PR-A01"].id, data_dir=data_paths.root
                )
                set_project_override(
                    "projector", "Typed Ov", "Cand-A", "EQUIVALENT", note="ok weight", requirement_id=reqs["PR-A02"].id, data_dir=data_paths.root
                )
                set_project_override(
                    "projector", "Ref Ov", "Cand-A", "MEETS", note="ref lumens ok", attr_id="PR-A01", data_dir=data_paths.root
                )
                set_project_override(
                    "projector", "Ref Ov", "Cand-A", "MEETS", note="ref weight ok", attr_id="PR-A02", data_dir=data_paths.root
                )

            # 1. Changing PR-A01 unit clears PR-A01 overrides (req: and attr:) and logs in changes, leaving PR-A02 intact.
            with ui.use(cap):
                edit_library_attribute("projector", "PR-A01", updates={"unit": "nits"}, who="editor", data_dir=data_paths.root)

            typed_ovs = list_project_overrides("projector", "Typed Ov", data_dir=data_paths.root)
            ref_ovs = list_project_overrides("projector", "Ref Ov", data_dir=data_paths.root)
            self.assertEqual([o.requirement_id for o in typed_ovs], [reqs["PR-A02"].id])
            self.assertEqual([o.attribute_id for o in ref_ovs], [id_map["PR-A02"]])

            # 2. Changing PR-A02 check_type clears PR-A02 overrides across both projects and logs in changes.
            with ui.use(cap):
                edit_library_attribute("projector", "PR-A02", updates={"check_type": "RANGE"}, who="editor", data_dir=data_paths.root)

            self.assertEqual(list_project_overrides("projector", "Typed Ov", data_dir=data_paths.root), [])
            self.assertEqual(list_project_overrides("projector", "Ref Ov", data_dir=data_paths.root), [])

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                ov_logs = conn.execute(
                    "SELECT field, old, new, why FROM changes WHERE entity = 'project' AND field LIKE 'override.%' AND new IS NULL"
                ).fetchall()
                self.assertEqual(len(ov_logs), 4)
                self.assertTrue(all("PR-A01" in r["why"] or "PR-A02" in r["why"] for r in ov_logs))
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
