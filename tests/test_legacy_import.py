"""Phase 6 unit and integration tests for the legacy v1 Excel workbook importer."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import unittest
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import range_boundaries
from openpyxl.worksheet.table import Table

from compliance_agent import db, ui
from compliance_agent.__main__ import main as cli_main
from compliance_agent.db import (
    repo_categories,
    repo_library,
    repo_products,
    repo_projects,
    repo_ranking,
    repo_requirements,
    repo_specs,
)
from compliance_agent.legacy import import_legacy_workbooks
from compliance_agent.services.export import export_client_report, export_compliance_sheet
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.rank import rank_project
from compliance_agent.ui import UserError
from tests.helpers import CaptureUI, temp_data_env

def _create_blank_template(path: Path) -> None:
    """Build a clean, synthetic v1 master template workbook with zero reference/ dependency (EE-04)."""
    wb = openpyxl.Workbook()
    lib = wb.active
    lib.title = "Library"
    lib_headers = [
        "ID", "Section", "Attribute", "Unit", "Check", "Priority",
        "What to look for", "Keywords", "Exclude", "Mapping",
        "Flag", "Suggested fix", "Fix state", "Apply?",
    ]
    for col, hdr in enumerate(lib_headers, start=1):
        lib.cell(3, col).value = hdr

    prod = wb.create_sheet("Products")
    prod_headers = ["Model", "Brand", "Configuration", "Datasheet", "Date checked", "Notes", "Extra1", "Extra2"]
    for col, hdr in enumerate(prod_headers, start=1):
        prod.cell(3, col).value = hdr
    prod.add_table(Table(displayName="tblProducts", ref="A3:H4"))

    specs = wb.create_sheet("Product Specs")
    specs_headers = [
        "Model", "ID", "Value", "Source", "Review", "Page", "Option",
        "Why it needs checking", "Quote",
    ]
    for col, hdr in enumerate(specs_headers, start=1):
        specs.cell(3, col).value = hdr
    specs.add_table(Table(displayName="tblSpecs", ref="A3:I4"))

    settings = wb.create_sheet("Settings")
    for r, (key, val) in enumerate(
        (
            ("EXCEEDS", 1.0),
            ("MEETS", 1.0),
            ("EQUIVALENT", 0.75),
            ("CLARIFY", 0.5),
            ("NOT STATED", 0.25),
            ("FAILS", 0.0),
        ),
        start=5,
    ):
        settings.cell(r, 1).value = key
        settings.cell(r, 2).value = val
    for r, (prio, wt) in enumerate((("Mandatory", 3.0), ("Important", 2.0), ("Optional", 1.0)), start=18):
        settings.cell(r, 1).value = prio
        settings.cell(r, 2).value = wt
    settings["B33"] = "Mandatory first"

    wb.create_sheet("Client Input")
    wb.create_sheet("Compliance")
    wb.save(path)
    wb.close()


def _write_table_rows(ws, table_name: str, rows: list[dict[str, object]]) -> None:
    tbl = ws.tables[table_name]
    min_col, hdr_row, max_col, max_row = range_boundaries(tbl.ref)
    headers = [str(ws.cell(hdr_row, c).value or "").strip() for c in range(min_col, max_col + 1)]
    end_row = max(max_row, hdr_row + len(rows))
    for r in range(hdr_row + 1, end_row + 1):
        for c in range(min_col, max_col + 1):
            ws.cell(r, c).value = None
    for idx, data in enumerate(rows, start=hdr_row + 1):
        for offset, hdr in enumerate(headers):
            if hdr in data:
                ws.cell(idx, min_col + offset).value = data[hdr]
    tbl.ref = f"{get_column_letter(min_col)}{hdr_row}:{get_column_letter(max_col)}{max(hdr_row + 1, hdr_row + len(rows))}"


def _build_legacy_workbooks(tmp_dir: Path) -> tuple[Path, Path]:
    """Build test v1 master & client-copy workbooks from a clean synthetic template (EE-04)."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    master_path = tmp_dir / "Smartboard_Master.xlsx"
    _create_blank_template(master_path)

    wb = openpyxl.load_workbook(master_path, data_only=False)
    try:
        lib = wb["Library"]
        for r in range(4, 154):
            for c in range(1, 15):
                lib.cell(r, c).value = None

        lib["B1"] = "Smartboard"
        lib["E1"] = "Yes"

        lib_rows = [
            ("SB-A01", "Display", "Screen size", "inch", "MIN", "Important", "Diagonal size", "screen;inch", "", "", "Missing unit?", "client: size", "Priority → Mandatory", "Yes"),
            ("SB-A02", "Power", "Power draw", "W", "MAX", "Optional", "Max power", "power;W", "", "", "Check standby", "datasheet: power", "", "Keep"),
            ("SB-B01", "Power", "Input voltage", "V", "COVERS", "Mandatory", "AC voltage", "VAC;V", "", "", "", "", "", ""),
            ("SB-C01", "Connectivity", "Wi-Fi", "", "YESNO", "Important", "Built-in Wi-Fi", "wifi", "", "", "", "", "", ""),
            ("SB-D01", "Warranty", "Warranty", "", "MANUAL", "Optional", "Warranty terms", "warranty", "", "", "", "", "", ""),
        ]
        for idx, vals in enumerate(lib_rows, start=4):
            for c, val in enumerate(vals, start=1):
                lib.cell(idx, c).value = val

        _write_table_rows(
            wb["Products"],
            "tblProducts",
            [
                {"Model": "Alpha-75", "Brand": "Alpha", "Configuration": "75 inch Pro", "Datasheet": "Alpha-75.pdf", "Date checked": dt.date(2026, 11, 18), "Notes": "Flagship"},
                {"Model": "Beta-75", "Brand": "Beta", "Configuration": "", "Datasheet": "Beta-75.pdf", "Date checked": dt.date(2026, 11, 18), "Notes": ""},
                {"Model": "Gamma-65", "Brand": "Gamma", "Configuration": "", "Datasheet": "Gamma-65.pdf", "Date checked": dt.date(2026, 11, 18), "Notes": ""},
            ],
        )

        _write_table_rows(
            wb["Product Specs"],
            "tblSpecs",
            [
                {"Model": "Alpha-75", "ID": "SB-A01", "Value": 86, "Source": "Datasheet p.1", "Review": "Auto (config)", "Why it needs checking": "", "Quote": "Display 86 inch"},
                {"Model": "Alpha-75", "ID": "SB-A02", "Value": 280, "Source": "Datasheet p.2", "Review": "OK", "Why it needs checking": "", "Quote": "Power 280 W"},
                {"Model": "Alpha-75", "ID": "SB-B01", "Value": "100 to 240", "Source": "Datasheet p.2", "Review": "Auto", "Why it needs checking": "", "Quote": "100-240 V AC"},
                {"Model": "Alpha-75", "ID": "SB-C01", "Value": "Yes", "Source": "Datasheet p.3", "Review": "OK", "Why it needs checking": "", "Quote": "Built-in Wi-Fi"},
                {"Model": "Alpha-75", "ID": "SB-D01", "Value": "5 years", "Source": "Datasheet p.4", "Review": "Pending", "Why it needs checking": "Confirm onsite terms", "Quote": "5 years warranty"},
                # Duplicate row: first value 86 must win with a warning
                {"Model": "Alpha-75", "ID": "SB-A01", "Value": 75, "Source": "Datasheet p.5", "Review": "Pending", "Why it needs checking": "Duplicate", "Quote": "75 inch"},
                {"Model": "Beta-75", "ID": "SB-A01", "Value": 75, "Source": "Datasheet p.1", "Review": "OK", "Why it needs checking": "", "Quote": "75 inch panel"},
                {"Model": "Beta-75", "ID": "SB-A02", "Value": 310, "Source": "Datasheet p.2", "Review": "Auto", "Why it needs checking": "", "Quote": "310 W max"},
                {"Model": "Beta-75", "ID": "SB-B01", "Value": "100 to 240", "Source": "Datasheet p.2", "Review": "Auto", "Why it needs checking": "", "Quote": "100 to 240 V"},
                {"Model": "Beta-75", "ID": "SB-C01", "Value": "Not stated", "Source": "", "Review": "Auto", "Why it needs checking": "", "Quote": ""},
                {"Model": "Beta-75", "ID": "SB-D01", "Value": "3 years", "Source": "Datasheet p.3", "Review": "OK", "Why it needs checking": "", "Quote": "3 years"},
                {"Model": "Gamma-65", "ID": "SB-A01", "Value": 65, "Source": "Datasheet p.1", "Review": "OK", "Why it needs checking": "", "Quote": "65 inch"},
                {"Model": "Gamma-65", "ID": "SB-A02", "Value": 400, "Source": "Datasheet p.1", "Review": "OK", "Why it needs checking": "", "Quote": "400 W"},
                {"Model": "Gamma-65", "ID": "SB-B01", "Value": "220 to 240", "Source": "Datasheet p.2", "Review": "OK", "Why it needs checking": "", "Quote": "220-240 V"},
                {"Model": "Gamma-65", "ID": "SB-C01", "Value": "No", "Source": "Datasheet p.2", "Review": "OK", "Why it needs checking": "", "Quote": "No Wi-Fi"},
                {"Model": "Gamma-65", "ID": "SB-D01", "Value": "1 year", "Source": "Datasheet p.2", "Review": "OK", "Why it needs checking": "", "Quote": "1 year"},
            ],
        )

        # Category-level scoring customization: NOT STATED = 0.2
        wb["Settings"]["B9"] = 0.2
        wb.save(master_path)
    finally:
        wb.close()

    # Build client copy + sibling project.json
    copy_dir = tmp_dir / "Tender_One"
    copy_dir.mkdir(parents=True, exist_ok=True)
    copy_path = copy_dir / "Tender_One_20261120-100000.xlsx"
    shutil.copy2(master_path, copy_path)
    (copy_dir / "project.json").write_text(
        json.dumps({"name": "Tender One", "unticked": ["Gamma-65"]}, indent=2),
        encoding="utf-8",
    )

    cwb = openpyxl.load_workbook(copy_path, data_only=False)
    try:
        ci = cwb["Client Input"]
        ci["B2"] = "Client Org"
        ci["B3"] = "Tender One"
        ci["B4"] = "Tender_One_RFP.pdf"
        ci["B5"] = dt.date(2026, 11, 20)
        ci["B6"] = "Sales A"
        ci["B7"] = "Alpha-75"
        ci["D7"] = ""

        # Leave SB-C01 out of Client Input so Alpha-75 (Reference model) supplies it!
        ci_rows = [
            ("SB-A01", 75, None, "Important", "At least 75 inch", "High", "Checked by hand 2026-11-21"),
            ("SB-A02", 320, None, "Optional", "Max 320W", "High", ""),
            ("SB-B01", 100, 240, "Mandatory", "100-240V AC", "High", ""),
            ("NEW-01", "Wall mount included", None, "Optional", "Must include wall mount", "High", ""),
        ]
        for idx, row_vals in enumerate(ci_rows, start=9):
            for c, val in enumerate(row_vals, start=1):
                ci.cell(idx, c).value = val

        co = cwb["Compliance"]
        co["J3"] = "Alpha-75"
        co["M3"] = "Beta-75"
        # SB-A01 (Library row 4 -> Compliance row 15) on Alpha-75
        co["L15"] = "EQUIVALENT"
        # SB-C01 (Library row 7 -> Compliance row 18, Reference-derived!) on Beta-75
        co["O18"] = "EXCEEDS"
        # NEW-01 (Compliance row 166) on Alpha-75
        co["L166"] = "MEETS"

        # Project-level scoring customization: Optional weight = 1.5, Score first
        cwb["Settings"]["B20"] = 1.5
        cwb["Settings"]["B33"] = "Score first"
        cwb.save(copy_path)
    finally:
        cwb.close()

    return master_path, copy_path


class TestLegacyImport(unittest.TestCase):
    def test_decline_confirm_writes_nothing(self) -> None:
        with temp_data_env() as (root, paths, loc):
            master_path, copy_path = _build_legacy_workbooks(root / "legacy")
            cap = CaptureUI(answers=[False])
            with ui.use(cap):
                init_data_folder(data_dir=paths.root, location_file=loc)
                res = import_legacy_workbooks(
                    master_path,
                    [copy_path],
                    data_dir=paths.root,
                    location_file=loc,
                )

            self.assertFalse(res.committed)
            self.assertFalse(res.category_created)
            self.assertEqual(res.attributes_imported, 0)
            self.assertEqual(res.projects_imported, 0)
            self.assertTrue(any("Cancelled" in m for m in cap.messages))

            conn = db.open_db(paths, daily_backup=False)
            try:
                self.assertEqual(repo_categories.list_categories(conn), [])
            finally:
                conn.close()

    def test_full_round_trip_import_rank_and_export(self) -> None:
        with temp_data_env() as (root, paths, loc):
            master_path, copy_path = _build_legacy_workbooks(root / "legacy")
            cap = CaptureUI(answers=[True])
            with ui.use(cap):
                init_data_folder(data_dir=paths.root, location_file=loc)
                res = import_legacy_workbooks(
                    master_path,
                    [copy_path],
                    data_dir=paths.root,
                    location_file=loc,
                )

            self.assertTrue(res.committed)
            self.assertTrue(res.category_created)
            self.assertEqual(res.category_slug, "smartboard")
            self.assertEqual(res.attributes_imported, 5)
            self.assertEqual(res.products_imported, 3)
            self.assertEqual(res.specs_imported, 15)
            self.assertEqual(res.projects_imported, 1)
            self.assertEqual(res.requirements_imported, 4)
            self.assertEqual(res.overrides_imported, 3)
            self.assertTrue(any("duplicate row(s) skipped" in w for w in res.warnings))

            conn = db.open_db(paths, daily_backup=False)
            try:
                cat = repo_categories.require_category(conn, "smartboard")
                self.assertEqual(cat.id_prefix, "SB")
                self.assertTrue(cat.is_reviewed)

                attrs = {a.attr_id: a for a in repo_library.list_attributes(conn, cat.id)}
                self.assertEqual(attrs["SB-A01"].flag, "Missing unit?")
                self.assertEqual(attrs["SB-A01"].evidence, "client: size")
                self.assertEqual(attrs["SB-A01"].suggested_fix, "Priority → Mandatory")
                self.assertEqual(attrs["SB-A01"].fix_state, "apply")
                self.assertEqual(attrs["SB-A02"].fix_state, "keep")

                alpha = repo_products.get_product(conn, cat.id, "Alpha-75")
                assert alpha is not None
                self.assertEqual(alpha.brand, "Alpha")
                self.assertEqual(alpha.configuration, "75 inch Pro")
                self.assertIn("Alpha-75.pdf", alpha.notes)

                alpha_specs = {
                    sv.attr_id: sv for sv in repo_specs.list_current_specs(conn, alpha.id)
                }
                self.assertEqual(alpha_specs["SB-A01"].num, 86.0)  # first row kept over duplicate 75
                self.assertEqual(alpha_specs["SB-A01"].review, "auto_config")
                self.assertEqual(alpha_specs["SB-A01"].page, 1)
                self.assertEqual(alpha_specs["SB-B01"].num, 100.0)
                self.assertEqual(alpha_specs["SB-B01"].num2, 240.0)
                self.assertEqual(alpha_specs["SB-C01"].yes_no, 1)
                self.assertEqual(alpha_specs["SB-D01"].review, "pending")
                self.assertEqual(alpha_specs["SB-D01"].why, "Confirm onsite terms")
                self.assertEqual(alpha_specs["SB-D01"].quote, "5 years warranty")

                cat_scoring = repo_ranking.get_scoring_settings(conn, category_id=cat.id)
                self.assertAlmostEqual(cat_scoring.scores["NOT STATED"], 0.2)

                proj = repo_projects.require_project(conn, cat.id, "Tender One")
                self.assertEqual(proj.source, "pdf")
                self.assertEqual(proj.document_name, "Tender_One_RFP")
                self.assertEqual(proj.received, "2026-11-20")
                self.assertEqual(proj.prepared_by, "Sales A")
                self.assertEqual(proj.reference_product_id, alpha.id)
                self.assertEqual(proj.rank_order, "Score first")
                self.assertEqual(proj.top_n, 2)
                self.assertEqual(proj.stage, "checked")

                reqs = {r.display_id: r for r in repo_requirements.list_requirements(conn, proj.id)}
                self.assertEqual(reqs["SB-A01"].num, 75.0)
                self.assertIsNotNone(reqs["SB-A01"].checked_at)
                self.assertEqual(reqs["SB-B01"].num, 100.0)
                self.assertEqual(reqs["SB-B01"].num2, 240.0)
                self.assertEqual(reqs["NEW-01"].value_text, "Wall mount included")

                ticks = repo_projects.get_project_ticks(conn, proj.id, cat.id)
                beta = repo_products.get_product(conn, cat.id, "Beta-75")
                gamma = repo_products.get_product(conn, cat.id, "Gamma-65")
                assert beta is not None and gamma is not None
                self.assertTrue(ticks[alpha.id])
                self.assertTrue(ticks[beta.id])
                self.assertFalse(ticks[gamma.id])

                proj_scoring = repo_ranking.get_scoring_settings(
                    conn, category_id=cat.id, project_id=proj.id
                )
                self.assertAlmostEqual(proj_scoring.scores["NOT STATED"], 0.2)
                self.assertAlmostEqual(proj_scoring.weights["Optional"], 1.5)

                ovs = repo_ranking.list_overrides(conn, proj.id)
                ov_keys = {(o.product_id, o.target_key): o.result for o in ovs}
                self.assertEqual(ov_keys[(alpha.id, f"req:{reqs['SB-A01'].id}")], "EQUIVALENT")
                self.assertEqual(ov_keys[(beta.id, f"attr:{attrs['SB-C01'].id}")], "EXCEEDS")
                self.assertEqual(ov_keys[(alpha.id, f"req:{reqs['NEW-01'].id}")], "MEETS")
            finally:
                conn.close()

            # Imported project should rank and export cleanly right away.
            with ui.use(CaptureUI()):
                rank_res = rank_project(
                    "smartboard", "Tender One", data_dir=paths.root, location_file=loc
                )
                self.assertEqual([r.model for r in rank_res.ranked], ["Beta-75", "Alpha-75"])
                self.assertAlmostEqual(rank_res.ranked[0].score or 0.0, 1.0)
                self.assertAlmostEqual(rank_res.ranked[1].score or 0.0, 0.95)
                with self.assertRaises(ui.UserError) as err:
                    export_client_report(
                        "smartboard", "Tender One", data_dir=paths.root, location_file=loc
                    )
                self.assertIn("unreviewed spec", str(err.exception))
                rep = export_client_report(
                    "smartboard",
                    "Tender One",
                    allow_unchecked=True,
                    data_dir=paths.root,
                    location_file=loc,
                )
                comp = export_compliance_sheet(
                    "smartboard", "Tender One", data_dir=paths.root, location_file=loc
                )
            self.assertTrue(rep.path.is_file())
            self.assertTrue(comp.path.is_file())

    def test_into_existing_imports_extra_client_copy_and_defaults_all_ticked(self) -> None:
        with temp_data_env() as (root, paths, loc):
            master_path, copy_path = _build_legacy_workbooks(root / "legacy")
            extra_copy = root / "legacy" / "Tender_Two_typed.xlsx"
            shutil.copy2(copy_path, extra_copy)
            cwb = openpyxl.load_workbook(extra_copy, data_only=False)
            try:
                ci = cwb["Client Input"]
                ci["B3"] = "Tender Two"
                ci["B4"] = "(typed requirements)"
                ci["B7"] = ""
                co = cwb["Compliance"]
                co["J3"] = "Alpha-75"
                co["M3"] = "Beta-75"
                co["P3"] = "Gamma-65"
                cwb.save(extra_copy)
            finally:
                cwb.close()

            with ui.use(CaptureUI(answers=[True, True])):
                init_data_folder(data_dir=paths.root, location_file=loc)
                import_legacy_workbooks(
                    master_path, [copy_path], data_dir=paths.root, location_file=loc
                )

                # Importing master again without --into-existing must refuse cleanly.
                with self.assertRaises(UserError) as ctx:
                    import_legacy_workbooks(
                        master_path, [extra_copy], data_dir=paths.root, location_file=loc
                    )
                self.assertIn("--into-existing", str(ctx.exception))

                res2 = import_legacy_workbooks(
                    master_path,
                    [extra_copy],
                    into_existing=True,
                    data_dir=paths.root,
                    location_file=loc,
                )

            self.assertTrue(res2.committed)
            self.assertFalse(res2.category_created)
            self.assertEqual(res2.products_imported, 0)
            self.assertEqual(res2.projects_imported, 1)

            conn = db.open_db(paths, daily_backup=False)
            try:
                cat = repo_categories.require_category(conn, "smartboard")
                proj2 = repo_projects.require_project(conn, cat.id, "Tender Two")
                self.assertEqual(proj2.source, "typed")
                self.assertEqual(proj2.document_name, "")
                self.assertEqual(proj2.top_n, 3)
                ticks = repo_projects.get_project_ticks(conn, proj2.id, cat.id)
                self.assertEqual(len(ticks), 3)
                self.assertTrue(all(ticks.values()))
            finally:
                conn.close()

    def test_older_master_without_optional_columns_and_orphans_warn(self) -> None:
        with temp_data_env() as (root, paths, loc):
            master_path, copy_path = _build_legacy_workbooks(root / "legacy")

            # Strip Configuration from tblProducts and Why/Quote from tblSpecs, and add orphan spec row.
            mwb = openpyxl.load_workbook(master_path, data_only=False)
            try:
                wp = mwb["Products"]
                wp.delete_cols(3, 1)  # remove Configuration
                wp.tables["tblProducts"].ref = "A3:G6"

                ws = mwb["Product Specs"]
                ws.delete_cols(8, 2)  # remove Why it needs checking & Quote
                ws["A20"] = "Missing-Model"
                ws["B20"] = "SB-A01"
                ws["C20"] = 99
                ws["D20"] = "p.1"
                ws["E20"] = "OK"
                ws.tables["tblSpecs"].ref = "A3:G20"
                mwb.save(master_path)
            finally:
                mwb.close()

            # Add an invalid override value in Compliance
            cwb = openpyxl.load_workbook(copy_path, data_only=False)
            try:
                cwb["Compliance"]["L16"] = "BOGUS_OVERRIDE"
                cwb.save(copy_path)
            finally:
                cwb.close()

            with ui.use(CaptureUI()):
                init_data_folder(data_dir=paths.root, location_file=loc)
                res = import_legacy_workbooks(
                    master_path,
                    [copy_path],
                    assume_yes=True,
                    data_dir=paths.root,
                    location_file=loc,
                )

            self.assertTrue(res.committed)
            self.assertEqual(res.products_imported, 3)
            self.assertTrue(any("not in Products/Library" in w for w in res.warnings))
            self.assertTrue(any("unmapped or invalid override" in w for w in res.warnings))

    def test_cli_import_legacy_smoke(self) -> None:
        with temp_data_env() as (root, paths, loc):
            master_path, copy_path = _build_legacy_workbooks(root / "legacy")
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=paths.root, location_file=loc)
                code = cli_main(
                    [
                        "import-legacy",
                        str(master_path),
                        str(copy_path),
                        "--slug",
                        "sb-legacy",
                        "--prefix",
                        "SL",
                        "--yes",
                        "--data-dir",
                        str(paths.root),
                    ]
                )
            self.assertEqual(code, 0)
            conn = db.open_db(paths, daily_backup=False)
            try:
                cat = repo_categories.require_category(conn, "sb-legacy")
                self.assertEqual(cat.id_prefix, "SL")
                proj = repo_projects.require_project(conn, cat.id, "Tender One")
                self.assertEqual(proj.name, "Tender One")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
