"""Phase 3 tests for client mapping, typed requirements, CHECK fixes, export, and CLI."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

try:
    import pymupdf as _pymupdf
except ImportError:
    _pymupdf = None

HAS_PYMUPDF = _pymupdf is not None

from compliance_agent import db, ui
from compliance_agent.__main__ import main as cli_main
from compliance_agent.db import (
    repo_categories,
    repo_changes,
    repo_library,
    repo_products,
    repo_projects,
    repo_requirements,
)
from compliance_agent.domain import (
    AttributeDraft,
    CheckFix,
    TypedRequirementInput,
    UNSET,
    format_reference_note,
)
from compliance_agent.redact.redact import MARK
from compliance_agent.services.cleanup import delete_project
from compliance_agent.services.map_client import TYPED_SUFFIX, map_client_documents
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.library import set_library_review_state
from compliance_agent.services.projects import (
    apply_project_check_fixes,
    create_typed_project,
    export_redacted_pdf,
    get_project_requirements,
    inspect_client_pdf,
    list_projects,
    set_project_reference_product,
    stage_client_pdf,
    unmapped_documents,
    update_typed_project,
)
from compliance_agent.ui import UserError
from tests.helpers import CaptureUI, make_pdf, temp_data_env


def _write_marked_pdf(path: Path, pages: list[list[str]], mark_date: str = "2026-11-29") -> Path:
    import pymupdf

    tmp = path.with_suffix(".tmp.pdf")
    make_pdf(tmp, pages)
    with pymupdf.open(str(tmp)) as doc:
        doc.set_metadata({"producer": "compliance-agent", "keywords": f"{MARK} {mark_date}"})
        doc.save(str(path))
    tmp.unlink(missing_ok=True)
    return path


def _seed_category_and_products(data_paths, *, reviewed: bool = True):
    conn = db.open_db(data_paths, daily_backup=False)
    try:
        with db.transaction(conn):
            cat = repo_categories.create_category(
                conn, slug="smartboard", label="Smartboard", id_prefix="SB"
            )
            repo_library.insert_initial_attributes(
                conn,
                cat.id,
                [
                    AttributeDraft(
                        attr_id="SB-A01",
                        section="Display",
                        name="Screen size",
                        unit="inch",
                        check_type="MIN",
                        default_priority="Important",
                        look_for="Diagonal size in inches.",
                        keywords="screen; size; inch",
                        exclude="",
                        mapping="",
                        sort_order=10,
                    ),
                    AttributeDraft(
                        attr_id="SB-A02",
                        section="Display",
                        name="Operating temperature",
                        unit="C",
                        check_type="RANGE",
                        default_priority="Optional",
                        look_for="Operating temp range.",
                        keywords="temperature; temp",
                        exclude="",
                        mapping="",
                        sort_order=20,
                    ),
                    AttributeDraft(
                        attr_id="SB-A03",
                        section="Connectivity",
                        name="Wi-Fi",
                        unit="",
                        check_type="YESNO",
                        default_priority="Important",
                        look_for="Built-in Wi-Fi.",
                        keywords="wi-fi; wifi",
                        exclude="",
                        mapping="",
                        sort_order=30,
                    ),
                    AttributeDraft(
                        attr_id="SB-A04",
                        section="Software",
                        name="Operating system",
                        unit="",
                        check_type="CONTAINS",
                        default_priority="Mandatory",
                        look_for="Supported OS.",
                        keywords="windows; android; os",
                        exclude="",
                        mapping="",
                        sort_order=40,
                    ),
                ],
            )
            if reviewed:
                repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
            p1 = repo_products.create_product(conn, category_id=cat.id, model="Alpha 100", brand="Acme")
            p2 = repo_products.create_product(conn, category_id=cat.id, model="Beta 200", brand="Beta")
            return cat, p1, p2
    finally:
        conn.close()


class TestProjectsServices(unittest.TestCase):
    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_stage_client_pdf_and_gates(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            _seed_category_and_products(data_paths, reviewed=False)

            raw_pdf = root / "ReqOne.pdf"
            make_pdf(raw_pdf, [["Screen size: 75 inch minimum."]])
            staged_raw = stage_client_pdf("smartboard", raw_pdf, data_dir=data_paths.root)
            self.assertFalse(staged_raw.redacted)
            self.assertEqual(staged_raw.path.parent, data_paths.category_incoming("smartboard"))

            marked_pdf = root / "ReqRedacted.pdf"
            _write_marked_pdf(marked_pdf, [["Screen size: 75 inch minimum.", "Wi-Fi: Yes."]])
            staged_red = stage_client_pdf("smartboard", marked_pdf, data_dir=data_paths.root)
            self.assertTrue(staged_red.redacted)
            self.assertEqual(staged_red.path.parent, data_paths.category_client_docs("smartboard"))

            # Different PDF with same name must be refused.
            different = root / "other" / "ReqRedacted.pdf"
            _write_marked_pdf(different, [["Different requirements"]])
            with self.assertRaises(UserError):
                stage_client_pdf("smartboard", different, data_dir=data_paths.root)

            # D22 gate blocks `client` until Library is marked reviewed.
            with self.assertRaises(UserError) as ctx:
                with ui.use(cap):
                    map_client_documents("smartboard", profile="mock", data_dir=data_paths.root)
            self.assertIn("not been marked reviewed", str(ctx.exception))

            # D9 gate blocks cloud profile when cloud_ok = false.
            with ui.use(cap):
                set_library_review_state("smartboard", reviewed=True, data_dir=data_paths.root)
            s_text = data_paths.settings.read_text(encoding="utf-8").replace("cloud_ok = true", "cloud_ok = false")
            data_paths.settings.write_text(s_text, encoding="utf-8")
            with self.assertRaises(UserError) as ctx2:
                with ui.use(cap):
                    map_client_documents("smartboard", profile="openai", data_dir=data_paths.root)
            self.assertIn("cloud_ok = true", str(ctx2.exception))

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_client_mapping_verify_remap_history_check_fixes_and_export(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            _cat, p1, _p2 = _seed_category_and_products(data_paths, reviewed=True)

            client_pdf = data_paths.category_client_docs("smartboard") / "Tender_One.pdf"
            _write_marked_pdf(
                client_pdf,
                [
                    [
                        "Existing product: Alpha 100.",
                        "Screen size: minimum 75 inch shall be provided.",
                        "Wi-Fi: Yes.",
                        "Warranty: 3 years onsite support.",
                    ]
                ],
            )
            mock_dir = root / "mock"
            mock_dir.mkdir()
            reply_path = mock_dir / "Tender_One.json"
            reply_path.write_text(
                json.dumps(
                    {
                        "reference_model": "Alpha 100",
                        "no_requirements": False,
                        "rows": [
                            {
                                "id": "SB-A01",
                                "value": "75",
                                "value2": "",
                                "priority": "Important",  # triggers priority flag because wording has "shall"
                                "client_wording": "Screen size: minimum 75 inch shall be provided.",
                                "confidence": "High",
                                "note": "converted check",
                            },
                            {
                                "id": "SB-A03",
                                "value": "Yes",
                                "value2": "",
                                "priority": "Important",
                                "client_wording": "Wi-Fi: Yes.",
                                "confidence": "High",
                                "note": "",
                            },
                            {
                                "id": "NEW-01",
                                "value": "3 years onsite",
                                "value2": "",
                                "priority": "Important",
                                "client_wording": "Warranty: 3 years onsite support.",
                                "confidence": "High",
                                "note": "Warranty",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (mock_dir / "Tender_One.verify_client.json").write_text(
                json.dumps(
                    {
                        "rows": [
                            {"id": "SB-A03", "verdict": "mismatch", "reason": "wrong section in mock"}
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # Unmapped doc visible before mapping.
            unmapped = unmapped_documents("smartboard", data_dir=data_paths.root)
            self.assertEqual([u.name for u in unmapped], ["Tender_One"])

            with ui.use(cap):
                res1 = map_client_documents(
                    "smartboard",
                    profile="mock",
                    verify=True,
                    prepared_by="Analyst",
                    project_name="Project Alpha",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(len(res1.projects), 1)
            proj = res1.projects[0]
            self.assertEqual(proj.name, "Project Alpha")
            self.assertEqual(proj.stage, "mapped")
            self.assertEqual(proj.reference_product_id, p1.id)
            self.assertTrue(res1.rows_csv.is_file())
            self.assertTrue(res1.review_csv.is_file())
            self.assertTrue(res1.summary_txt.is_file())
            self.assertEqual(unmapped_documents("smartboard", data_dir=data_paths.root), [])

            _, reqs = get_project_requirements("smartboard", "Project Alpha", data_dir=data_paths.root)
            self.assertEqual(len(reqs), 3)
            # Both SB-A01 (priority flag) and SB-A03 (verifier mismatch) are CHECK.
            check_reqs = [r for r in reqs if r.needs_check]
            self.assertEqual({r.display_id for r in check_reqs}, {"SB-A01", "SB-A03"})

            # Running client again with no names skips already-mapped doc.
            with self.assertRaises(UserError) as skip_err:
                with ui.use(cap):
                    map_client_documents("smartboard", profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)
            self.assertIn("Nothing new to map", str(skip_err.exception))

            # Re-mapping explicitly replaces requirements in place and records history.
            reply_path.write_text(
                json.dumps(
                    {
                        "reference_model": "Alpha 100",
                        "no_requirements": False,
                        "rows": [
                            {
                                "id": "SB-A01",
                                "value": "86",
                                "value2": "",
                                "priority": "Important",  # still CHECK due to "shall"
                                "client_wording": "Screen size: minimum 75 inch shall be provided.",
                                "confidence": "High",
                                "note": "",
                            },
                            {
                                "id": "NEW-01",
                                "value": "3 years onsite",
                                "value2": "",
                                "priority": "Important",
                                "client_wording": "Warranty: 3 years onsite support.",
                                "confidence": "High",
                                "note": "Warranty",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cap.messages.clear()
            with ui.use(cap):
                res2 = map_client_documents(
                    "smartboard",
                    ["Tender_One"],
                    profile="mock",
                    refresh=True,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(res2.projects[0].id, proj.id)
            self.assertEqual(res2.projects[0].name, "Project Alpha")
            self.assertEqual(res2.projects[0].prepared_by, "Analyst")
            self.assertIn("Replaced 3 previous requirement(s) with 2 requirement(s)", cap.output_text)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                hist = repo_changes.list_changes(conn, entity="project", entity_id=proj.id)
                self.assertTrue(any(c.field == "requirements" and "Re-mapped" in c.why for c in hist))
            finally:
                conn.close()

            # Apply CHECK fixes: all-or-nothing rejects bad fix, then valid fix clears CHECK -> stage='checked'.
            _, reqs2 = get_project_requirements("smartboard", "Project Alpha", data_dir=data_paths.root)
            sb_a01 = next(r for r in reqs2 if r.display_id == "SB-A01")
            new_01 = next(r for r in reqs2 if r.display_id == "NEW-01")

            # Cannot re-map to NEW-xx (D63) and cannot give Up to on MIN.
            with self.assertRaises(UserError):
                with ui.use(cap):
                    apply_project_check_fixes(
                        "smartboard",
                        "Project Alpha",
                        [
                            CheckFix(requirement_id=sb_a01.id, value="75", value2="85", priority="Mandatory"),
                            CheckFix(requirement_id=new_01.id, new_attr_id="NEW-05"),
                        ],
                        data_dir=data_paths.root,
                    )

            # Valid fix: fix SB-A01 value + priority, and re-map NEW-01 to SB-A04.
            with ui.use(cap):
                fix_res = apply_project_check_fixes(
                    "smartboard",
                    "Project Alpha",
                    [
                        CheckFix(requirement_id=sb_a01.id, value="75", priority="Mandatory"),
                        CheckFix(requirement_id=new_01.id, new_attr_id="SB-A04", value="Windows"),
                    ],
                    data_dir=data_paths.root,
                )
            self.assertEqual(fix_res.remaining, 0)
            self.assertEqual(fix_res.project.stage, "checked")
            _, reqs3 = get_project_requirements("smartboard", "Project Alpha", data_dir=data_paths.root)
            remapped = next(r for r in reqs3 if r.id == new_01.id)
            self.assertEqual(remapped.display_id, "SB-A04")
            self.assertEqual(remapped.new_label, "")
            self.assertEqual(remapped.value_text, "Windows")

            # Change reference product to Beta 200.
            updated_ref = set_project_reference_product(
                "smartboard", "Project Alpha", "Beta 200", data_dir=data_paths.root
            )
            self.assertIsNotNone(updated_ref.reference_product_id)

            # Export redacted PDF + record.txt (D64).
            exported = export_redacted_pdf(
                "smartboard",
                "Project Alpha",
                root / "exported" / "Tender_One_share",
                data_dir=data_paths.root,
            )
            self.assertTrue(exported.exported_file.is_file())
            self.assertIsNotNone(exported.record_file)
            assert exported.record_file is not None
            rec_txt = exported.record_file.read_text(encoding="utf-8")
            self.assertIn("Project Alpha", rec_txt)
            self.assertIn("This exact file (same hash)", rec_txt)

            # Delete project moves files to bin/ and soft-deletes in SQLite (D78).
            with ui.use(cap):
                del_res = delete_project("smartboard", "Project Alpha", data_dir=data_paths.root)
            self.assertIsNotNone(del_res.bin_dir)
            self.assertFalse(client_pdf.exists())
            self.assertEqual(list_projects("smartboard", data_dir=data_paths.root), [])

    def test_typed_project_text_source_ticks_and_cli_commands(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI(answers=[True])
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            cat, p1, p2 = _seed_category_and_products(data_paths, reviewed=True)

            # 1. Create typed project via service, verify ticks inherit (D62), then update typed rows.
            with ui.use(cap):
                tproj = create_typed_project(
                    "smartboard",
                    "Typed Tender",
                    [
                        TypedRequirementInput(attr_id="SB-A01", value="75 inch", priority="Mandatory"),
                        TypedRequirementInput(attr_id="SB-A02", value="0", value2="40"),
                        TypedRequirementInput(attr_id="SB-A03", value="required"),
                    ],
                    prepared_by="Sales",
                    data_dir=data_paths.root,
                )
            self.assertEqual(tproj.source, "typed")
            self.assertEqual(tproj.stage, "checked")

            # Export redacted PDF is refused for typed projects.
            with self.assertRaises(UserError):
                export_redacted_pdf("smartboard", "Typed Tender", root / "nope.pdf", data_dir=data_paths.root)

            # Untick p2 on Typed Tender, then create another project to verify ticks inherit (D62).
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    repo_projects.set_project_ticks(conn, tproj.id, {p1.id: True, p2.id: False})
            finally:
                conn.close()

            _, before_reqs = get_project_requirements("smartboard", "Typed Tender", data_dir=data_paths.root)
            a01_id_before = next(r.id for r in before_reqs if r.attr_id == "SB-A01")

            with ui.use(cap):
                upd = update_typed_project(
                    "smartboard",
                    "Typed Tender",
                    [
                        TypedRequirementInput(attr_id="SB-A01", value="75", priority="Mandatory"),  # unchanged
                        TypedRequirementInput(attr_id="SB-A03", value="Yes", priority="Important"),  # unchanged
                        TypedRequirementInput(attr_id="SB-A04", value="Windows 11", priority="Mandatory"),  # added
                    ],
                    data_dir=data_paths.root,
                )
            self.assertTrue(upd.saved)
            self.assertEqual(upd.added, ("SB-A04",))
            self.assertEqual(upd.removed, ("SB-A02",))
            _, after_reqs = get_project_requirements("smartboard", "Typed Tender", data_dir=data_paths.root)
            a01_id_after = next(r.id for r in after_reqs if r.attr_id == "SB-A01")
            self.assertEqual(a01_id_before, a01_id_after)

            # 2. CLI `typed` with --req and --update.
            with ui.use(cap):
                rc = cli_main(
                    [
                        "typed",
                        "--data-dir",
                        str(data_paths.root),
                        "--category",
                        "smartboard",
                        "CLI Typed Project",
                        "--prepared-by",
                        "Engineer",
                        "--req",
                        "SB-A01=85:Mandatory",
                        "--req",
                        "SB-A02=5:35:Optional",
                    ]
                )
            self.assertEqual(rc, 0)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                cli_proj = repo_projects.require_project(conn, cat.id, "CLI Typed Project")
                ticks = repo_projects.get_project_ticks(conn, cli_proj.id, cat.id)
                self.assertEqual(ticks, {p1.id: True, p2.id: False})
            finally:
                conn.close()

            # 2b. CLI `typed` with --from-json and --update.
            req_json = root / "typed_update.json"
            req_json.write_text(
                json.dumps(
                    [
                        {"id": "SB-A01", "value": "85", "priority": "Mandatory"},
                        {"id": "SB-A03", "value": "Yes", "priority": "Important"},
                    ]
                ),
                encoding="utf-8",
            )
            with ui.use(cap):
                rc_upd = cli_main(
                    [
                        "typed",
                        "--data-dir",
                        str(data_paths.root),
                        "--category",
                        "smartboard",
                        "CLI Typed Project",
                        "--from-json",
                        str(req_json),
                        "--update",
                    ]
                )
            self.assertEqual(rc_upd, 0)
            _, cli_reqs = get_project_requirements("smartboard", "CLI Typed Project", data_dir=data_paths.root)
            self.assertEqual([r.attr_id for r in cli_reqs], ["SB-A01", "SB-A03"])

            # 3. `source='text'` typed requirements file mapped via `client` + CLI `redact` / `client`.
            txt_doc = data_paths.category_client_docs("smartboard") / f"Sample{TYPED_SUFFIX}"
            txt_doc.parent.mkdir(parents=True, exist_ok=True)
            txt_doc.write_text("Screen size: 75 inch mandatory.\n", encoding="utf-8")
            mock_dir = root / "mock"
            mock_dir.mkdir(exist_ok=True)
            (mock_dir / "Sample - typed requirements.json").write_text(
                json.dumps(
                    {
                        "reference_model": "",
                        "no_requirements": False,
                        "rows": [
                            {
                                "id": "SB-A01",
                                "value": "75",
                                "value2": "",
                                "priority": "Mandatory",
                                "client_wording": "Screen size: 75 inch mandatory.",
                                "confidence": "High",
                                "note": "",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with ui.use(cap):
                res_txt = map_client_documents(
                    "smartboard",
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(res_txt.projects[0].source, "text")
            exp_txt = export_redacted_pdf(
                "smartboard",
                res_txt.projects[0].name,
                root / "exported_txt",
                data_dir=data_paths.root,
            )
            self.assertEqual(exp_txt.exported_file.suffix, ".txt")

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_cli_redact_and_client_dry_run(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI(answers=[True])
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            _seed_category_and_products(data_paths, reviewed=True)

            # CLI `redact` and `client --dry-run` smoke test.
            raw_inc = data_paths.category_incoming("smartboard") / "CLI_Doc.pdf"
            make_pdf(
                raw_inc,
                [
                    [
                        "Contoh Sdn Bhd",
                        "Technical Specification for Interactive Smartboard:",
                        "Screen size: minimum 75 inch interactive display panel.",
                    ]
                ],
            )
            with ui.use(cap):
                rc_red = cli_main(
                    ["redact", "--data-dir", str(data_paths.root), "--category", "smartboard", "CLI_Doc"]
                )
            self.assertEqual(rc_red, 0)
            self.assertTrue((data_paths.category_client_docs("smartboard") / "CLI_Doc.pdf").is_file())

            mock_dir = root / "mock"
            mock_dir.mkdir(exist_ok=True)
            (mock_dir / "CLI_Doc.json").write_text(
                json.dumps(
                    {
                        "reference_model": "",
                        "no_requirements": False,
                        "rows": [
                            {
                                "id": "SB-A01",
                                "value": "75",
                                "value2": "",
                                "priority": "Important",
                                "client_wording": "Screen size: minimum 75 inch interactive display panel.",
                                "confidence": "High",
                                "note": "",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            settings_txt = data_paths.settings.read_text(encoding="utf-8").replace(
                "[profiles.mock]\n",
                f"[profiles.mock]\ndir = {json.dumps(str(mock_dir))}\n",
            )
            data_paths.settings.write_text(settings_txt, encoding="utf-8")
            with ui.use(cap):
                rc_cli = cli_main(
                    [
                        "client",
                        "--data-dir",
                        str(data_paths.root),
                        "--category",
                        "smartboard",
                        "--profile",
                        "mock",
                        "--dry-run",
                        "CLI_Doc",
                    ]
                )
            self.assertEqual(rc_cli, 0)

    def test_typed_update_keeps_existing_retired_attribute_and_rejects_new_retired(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI(answers=[True])
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            cat, _p1, _p2 = _seed_category_and_products(data_paths, reviewed=True)

            with ui.use(cap):
                create_typed_project(
                    "smartboard",
                    "Typed Tender",
                    [
                        TypedRequirementInput(attr_id="SB-A01", value="75", priority="Mandatory"),
                        TypedRequirementInput(attr_id="SB-A03", value="Yes", priority="Important"),
                    ],
                    data_dir=data_paths.root,
                )

            # Retire SB-A03 and SB-A04 in the Library.
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    for aid in ("SB-A03", "SB-A04"):
                        repo_library.retire_attribute(conn, cat.id, aid)
            finally:
                conn.close()

            # Keeping existing retired SB-A03 unchanged while editing active SB-A01 succeeds.
            with ui.use(cap):
                upd = update_typed_project(
                    "smartboard",
                    "Typed Tender",
                    [
                        TypedRequirementInput(attr_id="SB-A01", value="85", priority="Mandatory"),
                        TypedRequirementInput(attr_id="SB-A03", value="Yes", priority="Important"),
                    ],
                    data_dir=data_paths.root,
                )
            self.assertTrue(upd.saved)
            self.assertEqual(upd.changed, ("SB-A01",))
            _, reqs_after = get_project_requirements("smartboard", "Typed Tender", data_dir=data_paths.root)
            self.assertEqual([r.attr_id for r in reqs_after], ["SB-A01", "SB-A03"])

            # Adding a newly chosen retired attribute (SB-A04) is refused with a retired message.
            with self.assertRaises(UserError) as ctx:
                with ui.use(cap):
                    update_typed_project(
                        "smartboard",
                        "Typed Tender",
                        [
                            TypedRequirementInput(attr_id="SB-A01", value="85", priority="Mandatory"),
                            TypedRequirementInput(attr_id="SB-A03", value="Yes", priority="Important"),
                            TypedRequirementInput(attr_id="SB-A04", value="Windows 11", priority="Optional"),
                        ],
                        data_dir=data_paths.root,
                    )
            self.assertIn("retired", str(ctx.exception).lower())

    def test_legacy_b7_reference_note_is_rewritten_for_display(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        cat = repo_categories.create_category(
                            conn, slug="smartboard", label="Smartboard", id_prefix="SB"
                        )
                        proj = repo_projects.create_project(
                            conn,
                            category_id=cat.id,
                            name="Legacy Note Proj",
                            source="pdf",
                            reference_note=(
                                "CHECK: reference model 'Model-Z' not in catalogue; B7 left empty; "
                                "if it is the same product, pick it in B7"
                            ),
                            stage="mapped",
                        )
                    open_checks = repo_requirements.list_open_check_items(conn, proj.id)
                finally:
                    conn.close()

            # G-05: display-time rewrite removes legacy "B7" cell wording (no PyMuPDF needed).
            self.assertEqual(len(open_checks), 1)
            self.assertNotIn("B7", open_checks[0])
            self.assertIn("Review → Client requirements", open_checks[0])
            self.assertEqual(format_reference_note("  "), "")

    @unittest.skipUnless(HAS_PYMUPDF, "PyMuPDF (pymupdf) is not installed")
    def test_inspect_client_pdf_defers_copy_and_rewrites_legacy_b7_note(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        cat = repo_categories.create_category(
                            conn, slug="smartboard", label="Smartboard", id_prefix="SB"
                        )
                        proj = repo_projects.create_project(
                            conn,
                            category_id=cat.id,
                            name="Legacy Note Proj",
                            source="pdf",
                            reference_note=(
                                "CHECK: reference model 'Model-Z' not in catalogue; B7 left empty; "
                                "if it is the same product, pick it in B7"
                            ),
                            stage="mapped",
                        )
                    open_checks = repo_requirements.list_open_check_items(conn, proj.id)
                finally:
                    conn.close()

            # G-05: display-time rewrite removes legacy "B7" cell wording.
            self.assertEqual(len(open_checks), 1)
            self.assertNotIn("B7", open_checks[0])
            self.assertIn("Review → Client requirements", open_checks[0])
            self.assertEqual(format_reference_note("  "), "")

            # G-03: inspect_client_pdf validates without creating incoming/ or copying the PDF.
            raw_pdf = root / "Picked_Client_Spec.pdf"
            make_pdf(raw_pdf, [["Client Tender Specification", "Minimum screen size 75 inch"]])
            inspected = inspect_client_pdf("smartboard", raw_pdf, data_dir=data_paths.root)
            self.assertFalse(inspected.redacted)
            self.assertFalse(inspected.copied)
            self.assertEqual(inspected.path, raw_pdf)
            incoming_dir = data_paths.category_incoming("smartboard")
            self.assertFalse(incoming_dir.exists())

            red_pdf = root / "Already_Redacted_Spec.pdf"
            _write_marked_pdf(red_pdf, [["Client Tender Specification", "Minimum screen size 75 inch"]])
            inspected_red = inspect_client_pdf("smartboard", red_pdf, data_dir=data_paths.root)
            self.assertTrue(inspected_red.redacted)
            self.assertFalse((data_paths.category_client_docs("smartboard") / red_pdf.name).exists())

            # Different content with the same filename already in incoming/ is still rejected cleanly.
            staged = stage_client_pdf("smartboard", raw_pdf, data_dir=data_paths.root)
            self.assertTrue(staged.copied)
            self.assertTrue(staged.path.is_file())
            conflicting = root / "other" / "Picked_Client_Spec.pdf"
            make_pdf(conflicting, [["Different client PDF", "Screen size 86 inch"]])
            with self.assertRaises(UserError):
                inspect_client_pdf("smartboard", conflicting, data_dir=data_paths.root)

    def test_t07_reversed_ranges_and_negative_values_typed_and_pdf(self) -> None:
        from compliance_agent.domain import Attribute, AttributeDraft, CheckFix
        from compliance_agent.validate.client import validate_client
        from compliance_agent.validate.quotes import DocText

        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(
                        conn, slug="projector", label="Projector", id_prefix="PR"
                    )
                    repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("PR-A01", "A Optical", "Brightness", "lumens", "MIN", "Important", "Light output.", "bright*", "", "", 10),
                            AttributeDraft("PR-A02", "A Optical", "Lens shift", "%", "RANGE", "Optional", "Vertical lens shift.", "shift", "", "", 20),
                            AttributeDraft("PR-B01", "B Env", "Operating temp", "°C", "COVERS", "Optional", "Ambient temp.", "temp*", "", "", 30),
                            AttributeDraft("PR-B02", "B Env", "Humidity", "%", "RANGE", "Optional", "Operating humidity.", "humid*", "", "", 40),
                        ],
                    )
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True, who="tester")
                    attrs_list = repo_library.list_attributes(conn, cat.id, include_retired=False)
            finally:
                conn.close()

            # 1. Typed route rejects negative brightness (-5 lumens) and reversed RANGE / COVERS.
            with ui.use(cap):
                with self.assertRaises(UserError) as neg_ctx:
                    create_typed_project(
                        "projector",
                        "Bad Neg",
                        [TypedRequirementInput("PR-A01", -5, None, "Mandatory")],
                        data_dir=data_paths.root,
                    )
                self.assertIn("not valid for Brightness", str(neg_ctx.exception))

                with self.assertRaises(UserError) as rev_range_ctx:
                    create_typed_project(
                        "projector",
                        "Bad Range",
                        [TypedRequirementInput("PR-B02", 40, 0, "Optional")],
                        data_dir=data_paths.root,
                    )
                self.assertIn("below the lower limit", str(rev_range_ctx.exception))

                with self.assertRaises(UserError) as rev_covers_ctx:
                    create_typed_project(
                        "projector",
                        "Bad Covers",
                        [TypedRequirementInput("PR-B01", 40, 0, "Optional")],
                        data_dir=data_paths.root,
                    )
                self.assertIn("below the lower limit", str(rev_covers_ctx.exception))

                # 2. Valid negative temperature (-20 to 60 °C) is accepted cleanly as stage='checked'.
                ok_proj = create_typed_project(
                    "projector",
                    "Cold Temp",
                    [TypedRequirementInput("PR-B01", -20, 60, "Optional")],
                    data_dir=data_paths.root,
                )
                self.assertEqual(ok_proj.stage, "checked")

                # 3. Ambiguous negative (Lens shift in % without ±) saves with CHECK: flag and stage='mapped'.
                amb_proj = create_typed_project(
                    "projector",
                    "Shift Neg",
                    [TypedRequirementInput("PR-A02", -15, 15, "Optional")],
                    data_dir=data_paths.root,
                )
                self.assertEqual(amb_proj.stage, "mapped")

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                reqs = repo_requirements.list_requirements(conn, amb_proj.id)
                self.assertEqual(len(reqs), 1)
                self.assertTrue(reqs[0].needs_check)
                self.assertIsNone(reqs[0].checked_at)
                self.assertIn("confirm whether this attribute allows negative values", reqs[0].check_note)
                shift_req_id = reqs[0].id
            finally:
                conn.close()

            # Reviewer can confirm an ambiguous negative value cleanly -> stage='checked'.
            with ui.use(cap):
                fix_res = apply_project_check_fixes(
                    "projector",
                    "Shift Neg",
                    [CheckFix(requirement_id=shift_req_id)],
                    who="reviewer",
                    data_dir=data_paths.root,
                )
            self.assertEqual(fix_res.remaining, 0)
            self.assertEqual(fix_res.project.stage, "checked")

            # Updating typed project back to positive keeps stage='checked'; adding negative re-flags 'mapped'.
            with ui.use(cap):
                upd_clean = update_typed_project(
                    "projector",
                    "Shift Neg",
                    [TypedRequirementInput("PR-A02", 0, 15, "Optional")],
                    data_dir=data_paths.root,
                )
            self.assertEqual(upd_clean.project.stage, "checked")

            # 4. PDF route flags reversed RANGE, invalid negative brightness, and ambiguous negative,
            # while allowing valid negative temperature (-20 to 60 °C).
            doc_txt = "\n".join(
                [
                    "Brightness: -5 lumens",
                    "Vertical lens shift: -15 to 15 %",
                    "Operating temperature: -20 to 60 C",
                    "Operating humidity: 40 to 0 %",
                ]
            )
            pdf_res = validate_client(
                {
                    "reference_model": "",
                    "no_requirements": False,
                    "rows": [
                        {
                            "id": "PR-A01",
                            "value": "-5",
                            "value2": "",
                            "priority": "Mandatory",
                            "client_wording": "Brightness: -5 lumens",
                            "confidence": "High",
                            "note": "",
                        },
                        {
                            "id": "PR-A02",
                            "value": "-15",
                            "value2": "15",
                            "priority": "Optional",
                            "client_wording": "Vertical lens shift: -15 to 15 %",
                            "confidence": "High",
                            "note": "",
                        },
                        {
                            "id": "PR-B01",
                            "value": "-20",
                            "value2": "60",
                            "priority": "Optional",
                            "client_wording": "Operating temperature: -20 to 60 C",
                            "confidence": "High",
                            "note": "",
                        },
                        {
                            "id": "PR-B02",
                            "value": "40",
                            "value2": "0",
                            "priority": "Optional",
                            "client_wording": "Operating humidity: 40 to 0 %",
                            "confidence": "High",
                            "note": "",
                        },
                    ],
                },
                attrs_list,
                DocText(doc_txt),
                (),
            )
            by_id = {r.attr_id: r for r in pdf_res.rows}
            self.assertTrue(any("not valid for Brightness" in f for f in by_id["PR-A01"].flags))
            self.assertTrue(any("confirm whether this attribute allows negative values" in f for f in by_id["PR-A02"].flags))
            self.assertEqual(by_id["PR-B01"].flags, [])
            self.assertTrue(any("below the requirement value" in f for f in by_id["PR-B02"].flags))

            # Confirming a PDF-mapped -5 lumens CHECK row without fixing it is blocked by apply_check_fixes.
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    pdf_proj = repo_projects.create_project(
                        conn,
                        category_id=cat.id,
                        name="PDF Neg",
                        source="pdf",
                        stage="mapped",
                    )
                    bright_attr = next(a for a in attrs_list if a.attr_id == "PR-A01")
                    repo_requirements.replace_project_requirements(
                        conn,
                        pdf_proj.id,
                        [
                            repo_requirements.RequirementInsert(
                                attribute_id=bright_attr.id,
                                new_label="",
                                check_type="MIN",
                                value=-5,
                                value2=None,
                                priority="Mandatory",
                                client_wording="Brightness: -5 lumens",
                                confidence="High",
                                check_note="CHECK: negative value (-5) is not valid for Brightness (lumens)",
                            )
                        ],
                    )
                    bad_req_id = repo_requirements.list_requirements(conn, pdf_proj.id)[0].id
            finally:
                conn.close()

            with ui.use(cap):
                with self.assertRaises(UserError):
                    apply_project_check_fixes(
                        "projector",
                        "PDF Neg",
                        [CheckFix(requirement_id=bad_req_id)],
                        data_dir=data_paths.root,
                    )
                fixed = apply_project_check_fixes(
                    "projector",
                    "PDF Neg",
                    [CheckFix(requirement_id=bad_req_id, value=4000)],
                    data_dir=data_paths.root,
                )
            self.assertEqual(fixed.remaining, 0)
            self.assertEqual(fixed.project.stage, "checked")

    def test_w05_clear_override_on_value_or_attr_change_and_warn_before_remap(self) -> None:
        from compliance_agent.db import repo_specs
        from compliance_agent.services.projects import get_remap_impact
        from compliance_agent.services.rank import list_project_overrides, rank_project, set_project_override
        from compliance_agent.validate.specs import ValidatedSpecRow

        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="projector", label="Projector", id_prefix="PR")
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("PR-A01", "A Physical", "Weight", "kg", "MAX", "Important", "Max weight.", "weight", "", "", 10),
                            AttributeDraft("PR-A02", "A Display", "Brightness", "lumens", "MIN", "Important", "Min lumens.", "brightness", "", "", 20),
                            AttributeDraft("PR-A03", "A Display", "Native weight", "kg", "MAX", "Important", "Net weight.", "net weight", "", "", 30),
                        ],
                    )
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                    prod = repo_products.create_product(conn, category_id=cat.id, model="Proj-2.9", brand="Acme")
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=prod.id,
                        attr_id_to_db={a.attr_id: a.id for a in attrs},
                        rows=[
                            ValidatedSpecRow("Proj-2.9", "PR-A01", 2.9, "2.9", 2.9, None, None, 1, "p.1", 1, "Weight: 2.9 kg", "", "auto"),
                            ValidatedSpecRow("Proj-2.9", "PR-A02", 4000, "4000", 4000.0, None, None, 1, "p.1", 1, "4000 lumens", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
            finally:
                conn.close()

            # 1. Typed project: override on PR-A01 survives priority change, clears & logs on value change (8 -> 1).
            with ui.use(cap):
                create_typed_project(
                    "projector",
                    "Typed Ov",
                    [TypedRequirementInput(attr_id="PR-A01", value="8", priority="Important")],
                    data_dir=data_paths.root,
                )
                set_project_override(
                    "projector",
                    "Typed Ov",
                    "Proj-2.9",
                    "EQUIVALENT",
                    note="ok at 8 kg",
                    attr_id="PR-A01",
                    data_dir=data_paths.root,
                )
                update_typed_project(
                    "projector",
                    "Typed Ov",
                    [TypedRequirementInput(attr_id="PR-A01", value="8", priority="Mandatory")],
                    data_dir=data_paths.root,
                )
                self.assertEqual(len(list_project_overrides("projector", "Typed Ov", data_dir=data_paths.root)), 1)

                update_typed_project(
                    "projector",
                    "Typed Ov",
                    [TypedRequirementInput(attr_id="PR-A01", value="1", priority="Mandatory")],
                    data_dir=data_paths.root,
                )
                self.assertEqual(list_project_overrides("projector", "Typed Ov", data_dir=data_paths.root), [])
                ranked = rank_project("projector", "Typed Ov", data_dir=data_paths.root)
                self.assertEqual(ranked.ranked[0].cells[0].outcome, "FAILS")

            # Verify deleted override was logged in changes.
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                ov_changes = conn.execute(
                    "SELECT field, old FROM changes WHERE entity = 'project' AND field LIKE 'override.%' AND new IS NULL"
                ).fetchall()
                self.assertTrue(ov_changes)
                self.assertIn("ok at 8 kg", ov_changes[0]["old"])
            finally:
                conn.close()

            # 2. PDF project: CHECK fix changing attribute clears override; remap warns with exact counts.
            pdf_path = data_paths.category_client_docs("projector") / "Tender_W05.pdf"
            make_pdf(pdf_path, [["Weight max 8 kg\nBrightness min 3500 lumens"]])
            mock_dir = root / "mock"
            mock_dir.mkdir(exist_ok=True)
            (mock_dir / "Tender_W05.json").write_text(
                json.dumps(
                    {
                        "reference_model": "",
                        "no_requirements": False,
                        "rows": [
                            {"id": "PR-A01", "value": "8", "value2": "", "priority": "Important", "client_wording": "Weight max 8 kg", "confidence": "Low", "note": ""},
                            {"id": "PR-A02", "value": "3500", "value2": "", "priority": "Important", "client_wording": "Brightness min 3500 lumens", "confidence": "High", "note": ""},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with ui.use(cap):
                map_client_documents(
                    "projector", ["Tender_W05"], profile="mock", data_dir=data_paths.root, mock_dir=mock_dir
                )
                _, reqs = get_project_requirements("projector", "Tender_W05", data_dir=data_paths.root)
                req_a01 = next(r for r in reqs if r.attr_id == "PR-A01")
                set_project_override(
                    "projector", "Tender_W05", "Proj-2.9", "MEETS", note="confirmed", attr_id="PR-A01", data_dir=data_paths.root
                )
                # Switching attribute clears override.
                apply_project_check_fixes(
                    "projector",
                    "Tender_W05",
                    [CheckFix(requirement_id=req_a01.id, new_attr_id="PR-A03", value=8)],
                    data_dir=data_paths.root,
                )
                self.assertEqual(list_project_overrides("projector", "Tender_W05", data_dir=data_paths.root), [])

                # Add another override then re-map document: service warns with override & hand-checked counts.
                set_project_override(
                    "projector", "Tender_W05", "Proj-2.9", "MEETS", note="keep check", attr_id="PR-A02", data_dir=data_paths.root
                )
                impact = get_remap_impact("projector", "Tender_W05", data_dir=data_paths.root)
                assert impact is not None
                self.assertEqual((impact.overrides, impact.hand_checked), (1, 1))

                cap.messages.clear()
                with ui.use(CaptureUI(answers=[True])) as cap_confirm:
                    map_client_documents(
                        "projector", ["Tender_W05"], profile="mock", data_dir=data_paths.root, mock_dir=mock_dir
                    )
                    self.assertIn("will replace 1 reviewer override(s) and 1 hand-checked requirement(s)", cap_confirm.output_text)
                    self.assertIn("Cleared 1 reviewer override(s) and replaced 1 hand-checked row(s)", cap_confirm.output_text)

    def test_map_client_prechecks_project_name_and_continues_on_bad_txt_encoding(self) -> None:
        from unittest.mock import patch
        from compliance_agent.llm.providers import MockProvider

        with temp_data_env() as (root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            _seed_category_and_products(data_paths, reviewed=True)
            cd_dir = data_paths.category_client_docs("smartboard")
            mock_dir = root / "mock"
            mock_dir.mkdir(exist_ok=True)

            make_pdf(cd_dir / "doc_one.pdf", [["Client Specification", "Screen size min 75 inch", "Operating temperature 0 to 40 C"]])
            make_pdf(cd_dir / "doc_two.pdf", [["Client Specification", "Screen size min 86 inch", "Operating temperature 0 to 40 C"]])
            (mock_dir / "doc_one.json").write_text(
                json.dumps({
                    "reference_model": "",
                    "no_requirements": False,
                    "rows": [{"id": "SB-A01", "value": "75", "value2": "", "priority": "Important", "client_wording": "Screen size min 75 inch", "confidence": "High", "note": ""}],
                }),
                encoding="utf-8",
            )
            with ui.use(cap):
                res1 = map_client_documents("smartboard", ["doc_one"], profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)
            self.assertEqual(res1.failed, ())
            self.assertEqual([p.name for p in res1.projects], ["doc_one"])

            # Naming doc_two after existing project "doc_one" fails BEFORE calling AI.
            with patch.object(MockProvider, "call", side_effect=AssertionError("AI must not run on name clash")):
                with ui.use(cap):
                    with self.assertRaises(UserError) as ctx:
                        map_client_documents(
                            "smartboard",
                            ["doc_two"],
                            project_name="doc_one",
                            profile="mock",
                            data_dir=data_paths.root,
                            mock_dir=mock_dir,
                        )
            self.assertIn("already exists", str(ctx.exception))
            self.assertIn("doc_one", str(ctx.exception))

            # Non-UTF-8 typed requirements file becomes a per-file failure; valid typed file still maps.
            bad_txt = cd_dir / f"BadEnc{TYPED_SUFFIX}"
            good_txt = cd_dir / f"GoodTxt{TYPED_SUFFIX}"
            bad_txt.write_bytes(b"\xff\xfeScreen\x80\x81size 75\n")
            good_txt.write_text("Screen size min 75 inch\nOperating temperature 0 to 40 C\n", encoding="utf-8")
            (mock_dir / f"{good_txt.stem}.json").write_text(
                json.dumps({
                    "reference_model": "",
                    "no_requirements": False,
                    "rows": [{"id": "SB-A01", "value": "75", "value2": "", "priority": "Important", "client_wording": "Screen size min 75 inch", "confidence": "High", "note": ""}],
                }),
                encoding="utf-8",
            )
            with ui.use(cap):
                res = map_client_documents(
                    "smartboard",
                    [bad_txt.stem, good_txt.stem],
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(len(res.failed), 1)
            self.assertEqual(res.failed[0][0], bad_txt.stem)
            self.assertIn("UTF-8", res.failed[0][1])
            self.assertEqual([p.name for p in res.projects], [good_txt.stem])

    def test_x09_clear_overrides_on_spec_value_or_reference_product_change(self) -> None:
        from compliance_agent.db import repo_specs
        from compliance_agent.domain import SpecDecision
        from compliance_agent.services.projects import create_product_target_project, set_product_target_priority
        from compliance_agent.services.rank import list_project_overrides, rank_project, set_project_override
        from compliance_agent.services.review import apply_spec_review_decisions
        from compliance_agent.validate.specs import ValidatedSpecRow

        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="projector", label="Projector", id_prefix="PR")
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("PR-A01", "A Physical", "Weight", "kg", "MAX", "Important", "Max weight.", "weight", "", "", 10),
                            AttributeDraft("PR-A02", "A Display", "Brightness", "lumens", "MIN", "Important", "Min lumens.", "brightness", "", "", 20),
                        ],
                    )
                    attr_map = {a.attr_id: a.id for a in attrs}
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                    p_cand = repo_products.create_product(conn, category_id=cat.id, model="Proj-2.9", brand="Acme")
                    p_ref_a = repo_products.create_product(conn, category_id=cat.id, model="Ref-A", brand="Ref")
                    p_ref_b = repo_products.create_product(conn, category_id=cat.id, model="Ref-B", brand="Ref")
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p_cand.id,
                        attr_id_to_db=attr_map,
                        rows=[
                            ValidatedSpecRow("Proj-2.9", "PR-A01", 2.9, "2.9", 2.9, None, None, 1, "p.1", 1, "Weight: 2.9 kg", "", "pending", ["confirm"]),
                            ValidatedSpecRow("Proj-2.9", "PR-A02", 4000, "4000", 4000.0, None, None, 1, "p.1", 1, "4000 lumens", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p_ref_a.id,
                        attr_id_to_db=attr_map,
                        rows=[
                            ValidatedSpecRow("Ref-A", "PR-A01", 5, "5", 5.0, None, None, 1, "p.1", 1, "Weight: 5 kg", "", "pending", ["confirm"]),
                            ValidatedSpecRow("Ref-A", "PR-A02", 4000, "4000", 4000.0, None, None, 1, "p.1", 1, "4000 lumens", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p_ref_b.id,
                        attr_id_to_db=attr_map,
                        rows=[
                            ValidatedSpecRow("Ref-B", "PR-A01", 3, "3", 3.0, None, None, 1, "p.1", 1, "Weight: 3 kg", "", "auto"),
                            ValidatedSpecRow("Ref-B", "PR-A02", 3500, "3500", 3500.0, None, None, 1, "p.1", 1, "3500 lumens", "", "auto"),
                        ],
                        datasheet_id=None,
                        run_id=None,
                    )
            finally:
                conn.close()

            with ui.use(cap):
                # 1. Candidate product's spec value changes (2.9 -> 9.9 kg) -> override clears and logs.
                create_typed_project(
                    "projector",
                    "Typed Max 5",
                    [TypedRequirementInput(attr_id="PR-A01", value="5", priority="Mandatory")],
                    data_dir=data_paths.root,
                )
                set_project_override(
                    "projector",
                    "Typed Max 5",
                    "Proj-2.9",
                    "MEETS",
                    note="accepted at 2.9 kg",
                    attr_id="PR-A01",
                    data_dir=data_paths.root,
                )
                self.assertEqual(len(list_project_overrides("projector", "Typed Max 5", data_dir=data_paths.root)), 1)

                apply_spec_review_decisions(
                    "projector",
                    [SpecDecision(model="Proj-2.9", attr_id="PR-A01", decision="Fix", value="9.9")],
                    data_dir=data_paths.root,
                )
                self.assertEqual(list_project_overrides("projector", "Typed Max 5", data_dir=data_paths.root), [])
                ranked = rank_project("projector", "Typed Max 5", data_dir=data_paths.root)
                proj29_row = next(r for r in ranked.ranked if r.model == "Proj-2.9")
                self.assertEqual(proj29_row.cells[0].outcome, "FAILS")

                # 2. Product-target project: target spec value change AND target replacement both clear overrides.
                create_product_target_project("projector", "Ref Target", "Ref-A", data_dir=data_paths.root)
                set_product_target_priority("projector", "Ref Target", "PR-A01", "Mandatory", data_dir=data_paths.root)
                set_project_override(
                    "projector",
                    "Ref Target",
                    "Proj-2.9",
                    "MEETS",
                    note="ok against 5 kg ref",
                    attr_id="PR-A01",
                    data_dir=data_paths.root,
                )
                set_project_override(
                    "projector",
                    "Ref Target",
                    "Proj-2.9",
                    "EXCEEDS",
                    note="brightness ok",
                    attr_id="PR-A02",
                    data_dir=data_paths.root,
                )
                self.assertEqual(len(list_project_overrides("projector", "Ref Target", data_dir=data_paths.root)), 2)

                # Changing target Ref-A's PR-A01 weight (5 -> 4) clears only PR-A01 override.
                apply_spec_review_decisions(
                    "projector",
                    [SpecDecision(model="Ref-A", attr_id="PR-A01", decision="Fix", value="4")],
                    data_dir=data_paths.root,
                )
                remaining_ovs = list_project_overrides("projector", "Ref Target", data_dir=data_paths.root)
                self.assertEqual(len(remaining_ovs), 1)
                self.assertEqual(remaining_ovs[0].attribute_id, attr_map["PR-A02"])

                # Replacing target product (Ref-A -> Ref-B) clears remaining reference overrides too.
                set_project_reference_product("projector", "Ref Target", "Ref-B", data_dir=data_paths.root)
                self.assertEqual(list_project_overrides("projector", "Ref Target", data_dir=data_paths.root), [])

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                cleared_logs = conn.execute(
                    "SELECT field, old, new FROM changes WHERE entity = 'project' AND field LIKE 'override.%' AND new IS NULL"
                ).fetchall()
                self.assertGreaterEqual(len(cleared_logs), 3)
            finally:
                conn.close()

    def test_get_remap_impact_falls_back_to_project_name_without_type_error(self) -> None:
        from compliance_agent.services.projects import get_remap_impact
        from compliance_agent.services.rank import set_project_override

        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            _seed_category_and_products(data_paths, reviewed=True)
            with ui.use(cap):
                create_typed_project(
                    "smartboard",
                    "Tender_Fallback",
                    [TypedRequirementInput(attr_id="SB-A01", value="75", priority="Important")],
                    data_dir=data_paths.root,
                )
                set_project_override(
                    "smartboard",
                    "Tender_Fallback",
                    "Alpha 100",
                    "MEETS",
                    note="checked",
                    attr_id="SB-A01",
                    data_dir=data_paths.root,
                )
            impact = get_remap_impact(
                "smartboard",
                "nonexistent_doc",
                project_name="Tender_Fallback",
                data_dir=data_paths.root,
            )
            self.assertIsNotNone(impact)
            assert impact is not None
            self.assertEqual(impact.project.name, "Tender_Fallback")
            self.assertEqual((impact.overrides, impact.hand_checked), (1, 1))

    def test_z08_client_import_skips_html_saved_as_pdf_before_ai(self) -> None:
        from unittest.mock import patch
        from compliance_agent.llm.providers import MockProvider

        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
                    repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [AttributeDraft("SB-A01", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen; inch", "", "", 10)],
                    )
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
            finally:
                conn.close()

            cd_dir = data_paths.category_client_docs("smartboard")
            cd_dir.mkdir(parents=True, exist_ok=True)
            (cd_dir / "01_WebTender.pdf").write_bytes(b"<!DOCTYPE html><html><body>Not really a PDF</body></html>")
            make_pdf(
                cd_dir / "02_RealTender.pdf",
                [["Technical specification for display:", "Screen size: minimum 75 inch"]],
            )
            mock_dir = root / "mock"
            mock_dir.mkdir()
            (mock_dir / "02_RealTender.json").write_text(
                json.dumps({
                    "notes": "",
                    "rows": [
                        {
                            "id": "SB-A01",
                            "value": "75",
                            "value2": "",
                            "priority": "Important",
                            "client_wording": "Screen size: minimum 75 inch",
                            "confidence": "High",
                            "note": "",
                        }
                    ],
                }),
                encoding="utf-8",
            )

            seen_calls: list[str] = []
            orig_call = MockProvider.call

            def spy_call(self, prompt, schema, doc, web=False):
                seen_calls.append(doc.pdf.name)
                return orig_call(self, prompt, schema, doc, web=web)

            with patch.object(MockProvider, "call", spy_call):
                with ui.use(cap):
                    res = map_client_documents("smartboard", profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)

            self.assertEqual([p.document_name for p in res.projects], ["02_RealTender"])
            self.assertEqual(len(res.failed), 1)
            self.assertEqual(res.failed[0][0], "01_WebTender")
            self.assertIn("This file is not a PDF. It may be a saved web page.", res.failed[0][1])
            self.assertEqual(seen_calls, ["02_RealTender.pdf"])

    def test_bb02_raised_new_limit_cutoff_warnings_and_uncovered_lines(self) -> None:
        from unittest.mock import patch
        from compliance_agent.llm.prompts import build_client_prompt
        from compliance_agent.llm.providers import MockProvider, Reply
        from compliance_agent.llm.schemas import NEW_IDS, client_schema
        from compliance_agent.validate.quotes import uncovered_lines

        # 1. Schema and prompt raise NEW-50 well above 50 (to NEW-200).
        self.assertGreaterEqual(len(NEW_IDS), 200)
        self.assertIn("NEW-200", NEW_IDS)
        schema = client_schema(["SB-A01"])
        enum_ids = schema["properties"]["rows"]["items"]["properties"]["id"]["enum"]
        self.assertIn("NEW-200", enum_ids)
        prompt = build_client_prompt("Smartboard", [], text_mode=False)
        self.assertIn("NEW-200", prompt)
        self.assertNotIn("NEW-50", prompt)

        # 2. Widened uncovered_lines catches short compliance lines & "should" rules when unmapped.
        doc_text = (
            "--- Page 1 ---\n"
            "Technical Requirements\n"
            "HIPAA Compliant\n"
            "Firewall rules should be location aware\n"
            "Screen size: minimum 75 inch\n"
        )
        gaps = uncovered_lines(doc_text, ["Screen size: minimum 75 inch"])
        gap_lines = [ln for _pg, ln in gaps]
        self.assertIn("HIPAA Compliant", gap_lines)
        self.assertIn("Firewall rules should be location aware", gap_lines)
        self.assertNotIn("Technical Requirements", gap_lines)
        self.assertEqual(
            uncovered_lines(
                doc_text,
                ["HIPAA Compliant", "Firewall rules should be location aware", "Screen size: minimum 75 inch"],
            ),
            [],
        )

        # 3. Reaching the NEW-200 limit or receiving an incomplete/cut-off reply warns in summary, review CSV, and result.
        with temp_data_env() as (root, data_paths, _loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, save_location_file=False)
            _seed_category_and_products(data_paths, reviewed=True)
            cd_dir = data_paths.category_client_docs("smartboard")
            cd_dir.mkdir(parents=True, exist_ok=True)
            mock_dir = root / "mock"
            mock_dir.mkdir()

            lines = [f"Requirement {i:03d}: must support control {i:03d}." for i in range(1, 201)]
            make_pdf(cd_dir / "LongTender.pdf", [lines[:100], lines[100:]])
            (mock_dir / "LongTender.json").write_text(
                json.dumps({
                    "reference_model": "",
                    "no_requirements": False,
                    "rows": [
                        {
                            "id": f"NEW-{i:02d}",
                            "value": f"Control {i:03d}",
                            "value2": "",
                            "priority": "Mandatory",
                            "client_wording": f"Requirement {i:03d}: must support control {i:03d}.",
                            "confidence": "High",
                            "note": "",
                        }
                        for i in range(1, 201)
                    ],
                }),
                encoding="utf-8",
            )
            with ui.use(cap):
                res_limit = map_client_documents(
                    "smartboard",
                    ["LongTender"],
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            summary_text = res_limit.summary_txt.read_text(encoding="utf-8")
            review_text = res_limit.review_csv.read_text(encoding="utf-8")
            self.assertIn("NEW-200", summary_text)
            self.assertIn("NEW-200", review_text)
            self.assertTrue(any("NEW-200" in w for _doc, w in res_limit.warnings))

            # Cut-off (incomplete=True) valid JSON reply also warns in summary, review CSV, and result.
            make_pdf(
                cd_dir / "CutoffTender.pdf",
                [["Technical specification for display requirements:", "Screen size: minimum 75 inch"]],
            )
            cutoff_json = json.dumps({
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {
                        "id": "SB-A01",
                        "value": "75",
                        "value2": "",
                        "priority": "Mandatory",
                        "client_wording": "Screen size: minimum 75 inch",
                        "confidence": "High",
                        "note": "",
                    }
                ],
            })
            with patch.object(
                MockProvider,
                "call",
                return_value=Reply(
                    raw=cutoff_json,
                    warnings=("response status was incomplete (max_output_tokens) – output was cut off.",),
                    incomplete=True,
                ),
            ):
                with ui.use(cap):
                    res_cut = map_client_documents(
                        "smartboard",
                        ["CutoffTender"],
                        profile="mock",
                        data_dir=data_paths.root,
                        mock_dir=mock_dir,
                    )
            cut_summary = res_cut.summary_txt.read_text(encoding="utf-8")
            cut_review = res_cut.review_csv.read_text(encoding="utf-8")
            self.assertIn("cut off", cut_summary.casefold())
            self.assertIn("cut off", cut_review.casefold())
            self.assertTrue(any("cut off" in w.casefold() for _doc, w in res_cut.warnings))

    def test_bb10_project_names_casefold_and_legacy_pair_safe(self) -> None:
        from compliance_agent.ui import UserError

        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="projector", label="Projector", id_prefix="PR")
                    p1 = repo_projects.create_project(conn, category_id=cat.id, name="café ünï", source="typed")

                # Accented-capital variant counts as same project in lookup, create, and rename.
                found = repo_projects.get_project_by_name(conn, cat.id, "CAFÉ ÜNÏ")
                self.assertIsNotNone(found)
                self.assertEqual(found.id, p1.id)

                with self.assertRaises(UserError):
                    with db.transaction(conn):
                        repo_projects.create_project(conn, category_id=cat.id, name="CAFÉ ÜNÏ", source="typed")

                with db.transaction(conn):
                    p2 = repo_projects.create_project(conn, category_id=cat.id, name="Other", source="typed")
                with self.assertRaises(UserError):
                    with db.transaction(conn):
                        repo_projects.update_project_metadata(conn, p2.id, name="CAFÉ ÜNÏ")

                # Legacy DB already containing both "café ünï" and "CAFÉ ÜNÏ" does not break open/list/lookup.
                with db.transaction(conn):
                    conn.execute(
                        """
                        INSERT INTO projects (
                            category_id, name, prepared_by, source, document_name, redacted_rel_path,
                            received, reference_product_id, reference_note, library_version,
                            rank_order, top_n, stage, created_at, updated_at, deleted_at
                        ) VALUES (?, 'CAFÉ ÜNÏ', '', 'typed', '', '', '', NULL, '', 1,
                                  'Mandatory first', 5, 'mapped', '2026-01-01', '2026-01-01', NULL)
                        """,
                        (cat.id,),
                    )
                conn.close()
                conn = db.open_db(data_paths, daily_backup=False)
                all_projs = repo_projects.list_projects(conn, cat.id)
                self.assertEqual({p.project.name for p in all_projs}, {"café ünï", "Other", "CAFÉ ÜNÏ"})
                exact_low = repo_projects.get_project_by_name(conn, cat.id, "café ünï")
                exact_up = repo_projects.get_project_by_name(conn, cat.id, "CAFÉ ÜNÏ")
                self.assertIsNotNone(exact_low)
                self.assertIsNotNone(exact_up)
                self.assertEqual(exact_low.name, "café ünï")
                self.assertEqual(exact_up.name, "CAFÉ ÜNÏ")
                self.assertNotEqual(exact_low.id, exact_up.id)
                with self.assertRaises(UserError):
                    with db.transaction(conn):
                        repo_projects.update_project_metadata(conn, exact_low.id, name="CAFÉ ÜNÏ")
            finally:
                conn.close()

    def test_dd01_cutoff_and_empty_replies_never_overwrite_saved_requirements_or_mark_checked(self) -> None:
        from unittest.mock import patch

        from compliance_agent.llm.providers import MockProvider, Reply
        from compliance_agent.services.rank import list_project_overrides, set_project_override

        with temp_data_env() as (root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            _seed_category_and_products(data_paths, reviewed=True)
            cd_dir = data_paths.category_client_docs("smartboard")
            mock_dir = root / "mock"
            mock_dir.mkdir(exist_ok=True)

            make_pdf(
                cd_dir / "ExistingTender.pdf",
                [["Screen size min 75 inch", "Operating temperature 0 to 40 C"]],
            )
            valid_two = {
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {
                        "id": "SB-A01",
                        "value": "75",
                        "value2": "",
                        "priority": "Important",
                        "client_wording": "Screen size min 75 inch",
                        "confidence": "High",
                        "note": "",
                    },
                    {
                        "id": "SB-A02",
                        "value": "0 to 40",
                        "value2": "",
                        "priority": "Important",
                        "client_wording": "Operating temperature 0 to 40 C",
                        "confidence": "High",
                        "note": "",
                    },
                ],
            }
            (mock_dir / "ExistingTender.json").write_text(json.dumps(valid_two), encoding="utf-8")
            with ui.use(CaptureUI()):
                init_res = map_client_documents(
                    "smartboard", ["ExistingTender"], profile="mock", data_dir=data_paths.root, mock_dir=mock_dir
                )
            self.assertEqual(init_res.projects[0].stage, "checked")
            _, initial_reqs = get_project_requirements("smartboard", "ExistingTender", data_dir=data_paths.root)
            self.assertEqual(len(initial_reqs), 2)

            # 1. Cut-off reply with valid rows on existing project keeps saved requirements & stage.
            partial_valid = json.dumps({
                "reference_model": "",
                "no_requirements": False,
                "rows": [valid_two["rows"][0]],
            })
            with patch.object(
                MockProvider,
                "call",
                return_value=Reply(raw=partial_valid, incomplete=True),
            ):
                with ui.use(CaptureUI()):
                    r1 = map_client_documents(
                        "smartboard", ["ExistingTender"], profile="mock", refresh=True,
                        data_dir=data_paths.root, mock_dir=mock_dir,
                    )
            self.assertEqual(len(r1.failed), 1)
            self.assertIn("cut off", r1.failed[0][1].casefold())
            proj1, reqs1 = get_project_requirements("smartboard", "ExistingTender", data_dir=data_paths.root)
            self.assertEqual(proj1.stage, "checked")
            self.assertEqual([r.attr_id for r in reqs1], ["SB-A01", "SB-A02"])

            # 2. Cut-off reply with broken JSON keeps saved requirements & stage.
            with patch.object(
                MockProvider,
                "call",
                return_value=Reply(raw='{"rows": [{"id": "SB-A01"', incomplete=True),
            ):
                with ui.use(CaptureUI()):
                    r2 = map_client_documents(
                        "smartboard", ["ExistingTender"], profile="mock", refresh=True,
                        data_dir=data_paths.root, mock_dir=mock_dir,
                    )
            self.assertEqual(len(r2.failed), 1)
            proj2, reqs2 = get_project_requirements("smartboard", "ExistingTender", data_dir=data_paths.root)
            self.assertEqual(proj2.stage, "checked")
            self.assertEqual(len(reqs2), 2)

            # 3. Empty reply (no rows) keeps saved requirements & stage.
            empty_reply = json.dumps({"reference_model": "", "no_requirements": False, "rows": []})
            with patch.object(MockProvider, "call", return_value=Reply(raw=empty_reply, incomplete=False)):
                with ui.use(CaptureUI()):
                    r3 = map_client_documents(
                        "smartboard", ["ExistingTender"], profile="mock", refresh=True,
                        data_dir=data_paths.root, mock_dir=mock_dir,
                    )
            self.assertEqual(len(r3.failed), 1)
            proj3, reqs3 = get_project_requirements("smartboard", "ExistingTender", data_dir=data_paths.root)
            self.assertEqual(proj3.stage, "checked")
            self.assertEqual(len(reqs3), 2)

            # 4. New project with cut-off valid rows saves partial rows, never as "checked", with CHECK note.
            make_pdf(cd_dir / "NewCutoff.pdf", [["Screen size min 75 inch\nOperating temperature 0 to 40 C"]])
            with patch.object(MockProvider, "call", return_value=Reply(raw=partial_valid, incomplete=True)):
                with ui.use(CaptureUI()):
                    r_new = map_client_documents(
                        "smartboard", ["NewCutoff"], profile="mock",
                        data_dir=data_paths.root, mock_dir=mock_dir,
                    )
            self.assertEqual(len(r_new.projects), 1)
            self.assertEqual(r_new.projects[0].stage, "mapped")
            _, new_reqs = get_project_requirements("smartboard", "NewCutoff", data_dir=data_paths.root)
            self.assertEqual(len(new_reqs), 1)
            self.assertTrue(any("cut off" in r.check_note.casefold() for r in new_reqs))

            # 5. Re-mapping a project with overrides asks confirm (default No); declining preserves everything.
            set_project_override(
                "smartboard", "ExistingTender", "Alpha 100", "MEETS", note="keep me",
                attr_id="SB-A01", data_dir=data_paths.root,
            )
            cap_no = CaptureUI(answers=[False])
            with ui.use(cap_no):
                r_declined = map_client_documents(
                    "smartboard", ["ExistingTender"], profile="mock", refresh=True,
                    data_dir=data_paths.root, mock_dir=mock_dir,
                )
            self.assertTrue(cap_no.questions)
            self.assertIn("ExistingTender", r_declined.skipped)
            self.assertEqual(len(list_project_overrides("smartboard", "ExistingTender", data_dir=data_paths.root)), 1)

    def test_cc01_merged_duplicate_requirements_in_review_csv_and_specs_dropped_value(self) -> None:
        from compliance_agent.validate.quotes import DocText
        from compliance_agent.validate.specs import validate_specs

        with temp_data_env() as (root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            _seed_category_and_products(data_paths, reviewed=True)
            cd_dir = data_paths.category_client_docs("smartboard")
            mock_dir = root / "mock"
            mock_dir.mkdir(exist_ok=True)
            make_pdf(
                cd_dir / "DupTender.pdf",
                [["Screen size: at least 65 inch\nScreen size: minimum 75 inch shall be provided"]],
            )
            (mock_dir / "DupTender.json").write_text(
                json.dumps({
                    "reference_model": "",
                    "no_requirements": False,
                    "rows": [
                        {
                            "id": "SB-A01",
                            "value": "65",
                            "value2": "",
                            "priority": "Important",
                            "client_wording": "Screen size: at least 65 inch",
                            "confidence": "High",
                            "note": "",
                        },
                        {
                            "id": "SB-A01",
                            "value": "75",
                            "value2": "",
                            "priority": "Mandatory",
                            "client_wording": "Screen size: minimum 75 inch shall be provided",
                            "confidence": "High",
                            "note": "",
                        },
                    ],
                }),
                encoding="utf-8",
            )
            with ui.use(CaptureUI()):
                res = map_client_documents(
                    "smartboard", ["DupTender"], profile="mock",
                    data_dir=data_paths.root, mock_dir=mock_dir,
                )
            _, reqs = get_project_requirements("smartboard", "DupTender", data_dir=data_paths.root)
            self.assertEqual(len(reqs), 1)
            self.assertEqual((reqs[0].num, reqs[0].priority), (75.0, "Mandatory"))
            self.assertIn("65 inch", reqs[0].client_wording)
            self.assertIn("75 inch", reqs[0].client_wording)
            review_text = res.review_csv.read_text(encoding="utf-8")
            self.assertIn("65 inch", review_text)
            self.assertIn("75 inch", review_text)
            self.assertIn("merged", review_text.casefold())

            # Datasheet duplicate ID also reports the dropped value in res.dropped.
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                attr = repo_library.list_attributes(conn, res.projects[0].category_id)[0]
            finally:
                conn.close()
            spec_doc = DocText(["Screen size 75 inch\nAlternate screen size 65 inch"])
            spec_res = validate_specs(
                "Panel-X",
                {
                    "model": "Panel-X",
                    "brand": "Vendor",
                    "configuration": "",
                    "rows": [
                        {"id": attr.attr_id, "value": "75", "source": "p.1", "quote": "Screen size 75 inch", "options": ""},
                        {"id": attr.attr_id, "value": "65", "source": "p.2", "quote": "Alternate screen size 65 inch", "options": ""},
                    ],
                },
                [attr],
                doc=spec_doc,
            )
            self.assertTrue(any("65" in d for d in spec_res.dropped), msg=spec_res.dropped)


if __name__ == "__main__":
    unittest.main()
