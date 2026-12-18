"""Phase 5 unit and integration tests for Excel exports (values-only, D48 privacy, locks, CLI)."""

from __future__ import annotations

import datetime as dt
import json
import unittest
from pathlib import Path

import openpyxl

from compliance_agent import db, ui
from compliance_agent.__main__ import main as cli_main
from compliance_agent.db import (
    repo_categories,
    repo_library,
    repo_products,
    repo_projects,
    repo_requirements,
    repo_specs,
)
from compliance_agent.db.repo_requirements import RequirementInsert
from compliance_agent.domain import AttributeDraft, CheckFix, TypedRequirementInput
from compliance_agent.export import WorkbookLocked
from compliance_agent.export.xlsx_style import BOX_BORDER, fill_hex, save_workbook, set_cell_value
from compliance_agent.services.export import (
    default_category_export_path,
    default_project_export_path,
    export_catalogue_sheet,
    export_client_report,
    export_compliance_sheet,
    export_library_sheet,
    export_requirements_sheet,
)
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.map_client import TYPED_SUFFIX, map_client_documents
from compliance_agent.services.projects import apply_project_check_fixes, create_typed_project
from compliance_agent.services.rank import rank_project, set_project_override, set_project_scoring
from compliance_agent.ui import UserError
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import CaptureUI, temp_data_env


def _assert_values_only(testcase: unittest.TestCase, path: Path) -> openpyxl.Workbook:
    wb = openpyxl.load_workbook(path, data_only=False)
    for name in wb.sheetnames:
        ws = wb[name]
        for row in ws.iter_rows():
            for cell in row:
                testcase.assertNotEqual(
                    cell.data_type,
                    "f",
                    f"Formula cell found at {name}!{cell.coordinate}: {cell.value!r}",
                )
    return wb


def _sheet_texts(wb: openpyxl.Workbook) -> list[str]:
    out: list[str] = []
    for name in wb.sheetnames:
        ws = wb[name]
        for row in ws.iter_rows(values_only=True):
            for val in row:
                if val is not None:
                    out.append(str(val))
    return out


def _seed_export_env(data_paths):
    conn = db.open_db(data_paths, daily_backup=False)
    try:
        with db.transaction(conn):
            cat = repo_categories.create_category(
                conn, slug="smartboard", label="Smartboard", id_prefix="SB"
            )
            attrs = repo_library.insert_initial_attributes(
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
                        look_for="Diagonal size",
                        keywords="screen",
                        exclude="",
                        mapping="",
                        sort_order=10,
                    ),
                    AttributeDraft(
                        attr_id="SB-A02",
                        section="Display",
                        name="Resolution",
                        unit="pixels",
                        check_type="MIN",
                        default_priority="Mandatory",
                        look_for="Vertical resolution",
                        keywords="2160",
                        exclude="",
                        mapping="",
                        sort_order=20,
                    ),
                    AttributeDraft(
                        attr_id="SB-A03",
                        section="Power",
                        name="Power draw",
                        unit="W",
                        check_type="MAX",
                        default_priority="Optional",
                        look_for="Max power",
                        keywords="power",
                        exclude="",
                        mapping="",
                        sort_order=30,
                    ),
                    AttributeDraft(
                        attr_id="SB-A04",
                        section="Environment",
                        name="Operating temp",
                        unit="C",
                        check_type="RANGE",
                        default_priority="Optional",
                        look_for="Temp range",
                        keywords="temp",
                        exclude="",
                        mapping="",
                        sort_order=40,
                    ),
                    AttributeDraft(
                        attr_id="SB-B01",
                        section="Power",
                        name="Input voltage",
                        unit="V",
                        check_type="COVERS",
                        default_priority="Mandatory",
                        look_for="AC voltage",
                        keywords="voltage",
                        exclude="",
                        mapping="",
                        sort_order=50,
                    ),
                    AttributeDraft(
                        attr_id="SB-C01",
                        section="Connectivity",
                        name="Wi-Fi",
                        unit="",
                        check_type="YESNO",
                        default_priority="Important",
                        look_for="Wi-Fi",
                        keywords="wifi",
                        exclude="",
                        mapping="",
                        sort_order=60,
                    ),
                    AttributeDraft(
                        attr_id="SB-D01",
                        section="Software",
                        name="OS support",
                        unit="",
                        check_type="CONTAINS",
                        default_priority="Important",
                        look_for="Supported OS",
                        keywords="android",
                        exclude="",
                        mapping="",
                        sort_order=70,
                    ),
                    AttributeDraft(
                        attr_id="SB-E01",
                        section="Warranty",
                        name="Warranty",
                        unit="",
                        check_type="MANUAL",
                        default_priority="Optional",
                        look_for="Warranty terms",
                        keywords="warranty",
                        exclude="",
                        mapping="",
                        sort_order=80,
                    ),
                    AttributeDraft(
                        attr_id="SB-Z99",
                        section="Legacy",
                        name="Retired VGA port",
                        unit="",
                        check_type="YESNO",
                        default_priority="Optional",
                        look_for="VGA",
                        keywords="vga",
                        exclude="",
                        mapping="",
                        sort_order=90,
                    ),
                ],
            )
            repo_library.retire_attribute(
                conn,
                cat.id,
                "SB-Z99",
                who="tester",
                why="Obsolete attribute",
            )
            cat = repo_categories.set_library_reviewed(conn, cat.id, reviewed=True, who="tester")
            attr_id_to_db = {a.attr_id: a.id for a in attrs if a.attr_id != "SB-Z99"}

            ds1 = repo_products.upsert_datasheet(
                conn,
                category_id=cat.id,
                rel_path="datasheets/smartboard/Alpha/Alpha-X1.pdf",
                file_name="Alpha-X1.pdf",
                sha256="a" * 64,
                pages=6,
                blank_pages="4",
            )
            ds2 = repo_products.upsert_datasheet(
                conn,
                category_id=cat.id,
                rel_path="datasheets/smartboard/Beta/Beta-B2.pdf",
                file_name="Beta-B2.pdf",
                sha256="b" * 64,
                pages=4,
                blank_pages="",
            )
            ds3 = repo_products.upsert_datasheet(
                conn,
                category_id=cat.id,
                rel_path="datasheets/smartboard/Gamma/Gamma-G3.pdf",
                file_name="Gamma-G3.pdf",
                sha256="c" * 64,
                pages=5,
                blank_pages="",
            )

            p1 = repo_products.create_product(
                conn,
                category_id=cat.id,
                model="Alpha-X1",
                brand="Alpha",
                configuration="75 inch Pro",
                current_datasheet_id=ds1.id,
            )
            p2 = repo_products.create_product(
                conn,
                category_id=cat.id,
                model="Beta-B2",
                brand="Beta",
                current_datasheet_id=ds2.id,
            )
            p3 = repo_products.create_product(
                conn,
                category_id=cat.id,
                model="Gamma-G3",
                brand="Gamma",
                current_datasheet_id=ds3.id,
            )

            def _spec(model: str, code: str, val_text: str, *, num=None, num2=None, yn=None, stated=1, quote="", review="auto", options="", why=""):
                return ValidatedSpecRow(
                    model=model,
                    attr_id=code,
                    value=val_text,
                    value_text=val_text,
                    num=num,
                    num2=num2,
                    yes_no=yn,
                    stated=stated,
                    source="Datasheet p.1",
                    page=1,
                    quote=quote or f"{code}: {val_text}",
                    options=options,
                    review=review,
                    reasons=[why] if why else [],
                )

            repo_specs.insert_spec_values(
                conn,
                product_id=p1.id,
                datasheet_id=ds1.id,
                run_id=None,
                attr_id_to_db=attr_id_to_db,
                rows=[
                    _spec("Alpha-X1", "SB-A01", "86", num=86.0, quote="=SUM(A1:A2) 75 inch panel", review="auto_config", options="65/75/86 inch"),
                    _spec("Alpha-X1", "SB-A02", "2160", num=2160.0),
                    _spec("Alpha-X1", "SB-A03", "280", num=280.0),
                    _spec("Alpha-X1", "SB-A04", "20", num=20.0),
                    _spec("Alpha-X1", "SB-B01", "100 to 240", num=100.0, num2=240.0),
                    _spec("Alpha-X1", "SB-C01", "Yes", yn=1),
                    _spec("Alpha-X1", "SB-D01", "Android 13", review="ok"),
                    _spec("Alpha-X1", "SB-E01", "5 years onsite", review="ok"),
                ],
            )
            repo_specs.insert_spec_values(
                conn,
                product_id=p2.id,
                datasheet_id=ds2.id,
                run_id=None,
                attr_id_to_db=attr_id_to_db,
                rows=[
                    _spec("Beta-B2", "SB-A01", "75", num=75.0),
                    _spec("Beta-B2", "SB-A02", "2160", num=2160.0),
                    _spec("Beta-B2", "SB-A03", "310", num=310.0),
                    _spec("Beta-B2", "SB-A04", "25", num=25.0),
                    _spec("Beta-B2", "SB-B01", "110 to 230", num=110.0, num2=230.0),
                    _spec("Beta-B2", "SB-C01", "Not stated", stated=0),
                    _spec("Beta-B2", "SB-D01", "Linux OS"),
                    _spec("Beta-B2", "SB-E01", "3 years"),
                ],
            )
            repo_specs.insert_spec_values(
                conn,
                product_id=p3.id,
                datasheet_id=ds3.id,
                run_id=None,
                attr_id_to_db=attr_id_to_db,
                rows=[
                    _spec("Gamma-G3", "SB-A01", "65", num=65.0),
                    _spec("Gamma-G3", "SB-A02", "1080", num=1080.0),
                    _spec("Gamma-G3", "SB-A03", "400", num=400.0),
                    _spec("Gamma-G3", "SB-A04", "55", num=55.0),
                    _spec("Gamma-G3", "SB-B01", "220 to 240", num=220.0, num2=240.0),
                    _spec("Gamma-G3", "SB-C01", "No", yn=0),
                    _spec("Gamma-G3", "SB-D01", "Proprietary"),
                    _spec("Gamma-G3", "SB-E01", "1 year", review="pending", why="Needs manual check"),
                ],
            )

            # Project 1: PDF-sourced with library requirements + NEW-01
            pdf_proj = repo_projects.create_project(
                conn,
                category_id=cat.id,
                name="Tender Alpha",
                source="pdf",
                prepared_by="Analyst A",
                document_name="Tender_Alpha_RFP",
                redacted_rel_path="client_docs/smartboard/Tender_Alpha_RFP.pdf",
                library_version=cat.library_version,
                top_n=2,
            )
            repo_requirements.replace_project_requirements(
                conn,
                pdf_proj.id,
                [
                    RequirementInsert(attr_id_to_db["SB-A01"], "", "MIN", 75, None, "Important", "At least 75 inch screen", "High", ""),
                    RequirementInsert(attr_id_to_db["SB-A02"], "", "MIN", 2160, None, "Mandatory", "4K UHD 2160p minimum", "High", ""),
                    RequirementInsert(attr_id_to_db["SB-A03"], "", "MAX", 320, None, "Optional", "Max 320W", "High", ""),
                    RequirementInsert(attr_id_to_db["SB-A04"], "", "RANGE", 0, 40, "Optional", "0 to 40 C", "High", ""),
                    RequirementInsert(attr_id_to_db["SB-B01"], "", "COVERS", 100, 240, "Mandatory", "100-240V AC", "High", ""),
                    RequirementInsert(attr_id_to_db["SB-C01"], "", "YESNO", "Yes", None, "Important", "Built-in Wi-Fi", "High", ""),
                    RequirementInsert(attr_id_to_db["SB-D01"], "", "CONTAINS", "Android", None, "Important", "Android OS", "High", ""),
                    RequirementInsert(attr_id_to_db["SB-E01"], "", "MANUAL", "5 years warranty", None, "Optional", "5 years warranty", "High", ""),
                    RequirementInsert(None, "NEW-01", "MANUAL", "Wall mount included", None, "Optional", "Must include wall mount", "High", ""),
                ],
                who="tester",
            )
            return cat, pdf_proj
    finally:
        conn.close()


class TestExports(unittest.TestCase):
    def test_client_report_structure_privacy_and_stage(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _cat, proj = _seed_export_env(paths)
                set_project_scoring("smartboard", proj.name, "Optional", 1.5, data_dir=data_dir)
                set_project_override(
                    "smartboard",
                    proj.name,
                    "Alpha-X1",
                    "EQUIVALENT",
                    note="INTERNAL_SECRET_NOTE: supplier confirmed via phone",
                    attr_id="SB-E01",
                    who="reviewer",
                    data_dir=data_dir,
                )
                rank_res = rank_project("smartboard", proj.name, top_n=2, data_dir=data_dir)
                assert rank_res.rank_run is not None

                exp = export_client_report("smartboard", proj.name, data_dir=data_dir)

            self.assertEqual(exp.kind, "client-report")
            self.assertFalse(exp.stale)
            self.assertTrue(exp.path.is_file())

            wb = _assert_values_only(self, exp.path)
            self.assertEqual(wb.sheetnames, ["Summary", "Compliance", "How it was evaluated"])

            # D48 privacy check across every cell in every sheet.
            all_text = "\n".join(_sheet_texts(wb))
            self.assertNotIn("INTERNAL_SECRET_NOTE", all_text)
            self.assertNotIn("=SUM(A1:A2)", all_text)
            for forbidden_sheet in ("Library", "Evidence", "Changes", "Product Specs"):
                self.assertNotIn(forbidden_sheet, wb.sheetnames)

            # Summary checks: top_n=2 only (Gamma-G3 excluded), score formatted 0.0%
            ws_sum = wb["Summary"]
            models_in_summary = [ws_sum.cell(10, 2).value, ws_sum.cell(11, 2).value]
            self.assertEqual(models_in_summary, ["Alpha-X1", "Beta-B2"])
            self.assertIsNone(ws_sum.cell(12, 2).value)
            self.assertEqual(ws_sum.cell(10, 4).number_format, "0.0%")

            # Compliance checks: Library unit preserved, Reason column, stripped override note
            ws_comp = wb["Compliance"]
            headers = [ws_comp.cell(1, c).value for c in range(1, ws_comp.max_column + 1)]
            self.assertEqual(
                headers,
                [
                    "ID",
                    "Section",
                    "Requirement",
                    "Priority",
                    "Client requirement",
                    "Required",
                    "Alpha-X1\nvalue",
                    "result",
                    "reason",
                    "Beta-B2\nvalue",
                    "result",
                    "reason",
                ],
            )
            res_req_cell = next(
                ws_comp.cell(r, 6).value
                for r in range(2, ws_comp.max_row + 1)
                if ws_comp.cell(r, 1).value == "SB-A02"
            )
            self.assertEqual(res_req_cell, "≥ 2160 pixels")

            e01_row = next(
                r for r in range(2, ws_comp.max_row + 1) if ws_comp.cell(r, 1).value == "SB-E01"
            )
            self.assertEqual(ws_comp.cell(e01_row, 8).value, "EQUIVALENT *")
            self.assertEqual(ws_comp.cell(e01_row, 9).value, "Confirmed by reviewer: EQUIVALENT")

            # How it was evaluated checks: EQUIVALENT and custom Optional weight 1.5
            ws_eval = wb["How it was evaluated"]
            eval_map = {
                str(ws_eval.cell(r, 1).value).strip(): ws_eval.cell(r, 2).value
                for r in range(1, ws_eval.max_row + 1)
                if ws_eval.cell(r, 1).value is not None
            }
            self.assertIn("EQUIVALENT", eval_map)
            self.assertEqual(eval_map.get("Optional"), "weight 1.5")

            # Project stage updated to 'reported'
            conn = db.open_db(paths, daily_backup=False)
            try:
                updated_proj = repo_projects.get_project(conn, proj.id)
                assert updated_proj is not None
                self.assertEqual(updated_proj.stage, "reported")
            finally:
                conn.close()

    def test_client_report_stale_gate_and_allow_stale(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _cat, proj = _seed_export_env(paths)
                rank_project("smartboard", proj.name, top_n=2, data_dir=data_dir)

                # Mutate an override after ranking -> snapshot becomes stale.
                set_project_override(
                    "smartboard",
                    proj.name,
                    "Beta-B2",
                    "MEETS",
                    note="Changed later",
                    attr_id="SB-E01",
                    data_dir=data_dir,
                )

                with self.assertRaises(UserError) as ctx:
                    export_client_report("smartboard", proj.name, data_dir=data_dir)
                self.assertIn("Data changed since the last ranking", str(ctx.exception))

                exp = export_client_report(
                    "smartboard", proj.name, allow_stale=True, data_dir=data_dir
                )
            self.assertTrue(exp.stale)
            self.assertTrue(exp.path.is_file())
            self.assertTrue(any("WARNING: Exporting stale ranking snapshot" in m for m in cap.messages))

            conn = db.open_db(paths, daily_backup=False)
            try:
                reloaded = repo_projects.get_project(conn, proj.id)
                assert reloaded is not None
                self.assertEqual(reloaded.stage, "ranked")
            finally:
                conn.close()

    def test_compliance_workbook_all_sheets_and_stale_banner(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _cat, proj = _seed_export_env(paths)
                set_project_override(
                    "smartboard",
                    proj.name,
                    "Alpha-X1",
                    "EQUIVALENT",
                    note="INTERNAL_SECRET_NOTE",
                    attr_id="SB-E01",
                    who="reviewer",
                    data_dir=data_dir,
                )
                rank_project("smartboard", proj.name, top_n=2, data_dir=data_dir)
                exp = export_compliance_sheet("smartboard", proj.name, data_dir=data_dir)

            self.assertFalse(exp.stale)
            wb = _assert_values_only(self, exp.path)
            self.assertEqual(wb.sheetnames, ["Ranking", "Compliance", "Evidence", "Changes"])

            # Ranking sheet includes all 3 products even though top_n=2
            ws_rank = wb["Ranking"]
            hdr_row = next(
                r for r in range(1, ws_rank.max_row + 1) if ws_rank.cell(r, 1).value == "Rank"
            )
            ranked_models = [ws_rank.cell(hdr_row + i, 2).value for i in range(1, 4)]
            self.assertEqual(ranked_models, ["Alpha-X1", "Beta-B2", "Gamma-G3"])

            # Compliance sheet preserves internal override notes
            ws_comp = wb["Compliance"]
            comp_text = "\n".join(
                str(ws_comp.cell(r, c).value)
                for r in range(1, ws_comp.max_row + 1)
                for c in range(1, ws_comp.max_column + 1)
                if ws_comp.cell(r, c).value is not None
            )
            self.assertIn("INTERNAL_SECRET_NOTE", comp_text)

            # Evidence sheet stores '='-prefixed quote verbatim as string ('s')
            ws_ev = wb["Evidence"]
            quote_cell = next(
                ws_ev.cell(r, 9)
                for r in range(2, ws_ev.max_row + 1)
                if ws_ev.cell(r, 1).value == "Alpha-X1" and ws_ev.cell(r, 2).value == "SB-A01"
            )
            self.assertEqual(quote_cell.value, "=SUM(A1:A2) 75 inch panel")
            self.assertEqual(quote_cell.data_type, "s")

            # Changes sheet includes override change record
            ws_chg = wb["Changes"]
            chg_text = "\n".join(
                str(ws_chg.cell(r, c).value)
                for r in range(2, ws_chg.max_row + 1)
                for c in range(1, ws_chg.max_column + 1)
                if ws_chg.cell(r, c).value is not None
            )
            self.assertIn("override.", chg_text)

            # Now make snapshot stale and verify compliance export warns + adds banner
            with ui.use(cap):
                set_project_scoring("smartboard", proj.name, "Optional", 2.0, data_dir=data_dir)
                stale_exp = export_compliance_sheet("smartboard", proj.name, data_dir=data_dir)
            self.assertTrue(stale_exp.stale)
            wb_stale = _assert_values_only(self, stale_exp.path)
            ws_stale_rank = wb_stale["Ranking"]
            banner_text = "\n".join(
                str(ws_stale_rank.cell(r, c).value)
                for r in range(1, 15)
                for c in range(1, 3)
                if ws_stale_rank.cell(r, c).value is not None
            )
            self.assertIn("WARNING: Data changed since this ranking", banner_text)

    def test_requirements_export_pdf_and_typed(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _cat, pdf_proj = _seed_export_env(paths)
                create_typed_project(
                    "smartboard",
                    "Typed Inquiry",
                    [
                        TypedRequirementInput("SB-A01", 86, None, "Mandatory"),
                        TypedRequirementInput("SB-A04", 5, 35, "Optional"),
                    ],
                    prepared_by="Sales B",
                    data_dir=data_dir,
                )

                pdf_exp = export_requirements_sheet("smartboard", pdf_proj.name, data_dir=data_dir)
                typed_exp = export_requirements_sheet("smartboard", "Typed Inquiry", data_dir=data_dir)

            wb_pdf = _assert_values_only(self, pdf_exp.path)
            self.assertEqual(wb_pdf.sheetnames, ["Requirements"])
            ws_pdf = wb_pdf["Requirements"]
            self.assertEqual(ws_pdf["C7"].value, "Tender_Alpha_RFP.pdf")
            self.assertEqual(ws_pdf["D10"].value, "at least")
            self.assertEqual(ws_pdf["E10"].value, 75)

            wb_typed = _assert_values_only(self, typed_exp.path)
            ws_typed = wb_typed["Requirements"]
            self.assertEqual(ws_typed["C7"].value, "typed by hand")
            self.assertEqual(ws_typed["D11"].value, "between")
            self.assertEqual(ws_typed["E11"].value, 5)
            self.assertEqual(ws_typed["F11"].value, 35)

    def test_library_and_catalogue_exports(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _seed_export_env(paths)
                lib_exp = export_library_sheet("smartboard", data_dir=data_dir)
                cat_exp = export_catalogue_sheet("smartboard", data_dir=data_dir)

            wb_lib = _assert_values_only(self, lib_exp.path)
            self.assertEqual(wb_lib.sheetnames, ["Library"])
            ws_lib = wb_lib["Library"]
            lib_ids = [ws_lib.cell(r, 1).value for r in range(11, ws_lib.max_row + 1)]
            self.assertIn("SB-A01", lib_ids)
            self.assertIn("SB-Z99", lib_ids)
            retired_row = next(r for r in range(11, ws_lib.max_row + 1) if ws_lib.cell(r, 1).value == "SB-Z99")
            self.assertEqual(ws_lib.cell(retired_row, 11).value, "Retired")

            wb_cat = _assert_values_only(self, cat_exp.path)
            self.assertEqual(
                wb_cat.sheetnames,
                ["Products", "Product Specs", "Specs Matrix", "Library"],
            )
            ws_prods = wb_cat["Products"]
            self.assertEqual(ws_prods.cell(2, 1).value, "Alpha-X1")
            self.assertEqual(ws_prods.cell(2, 5).value, 6)
            self.assertEqual(ws_prods.cell(2, 6).value, "4")

            ws_specs = wb_cat["Product Specs"]
            reviews = {
                (ws_specs.cell(r, 1).value, ws_specs.cell(r, 3).value): ws_specs.cell(r, 12).value
                for r in range(2, ws_specs.max_row + 1)
            }
            self.assertEqual(reviews[("Alpha-X1", "SB-A01")], "Auto (config)")
            self.assertEqual(reviews[("Alpha-X1", "SB-D01")], "OK")
            self.assertEqual(reviews[("Gamma-G3", "SB-E01")], "Pending")

    def test_workbook_locked_raises_user_error(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _seed_export_env(paths)
                locked_out = data_dir / "exports" / "locked_library.xlsx"
                locked_out.parent.mkdir(parents=True, exist_ok=True)
                locked_out.write_bytes(b"original-content")
                lock_file = locked_out.parent / "~$locked_library.xlsx"
                lock_file.write_text("lock", encoding="utf-8")

                with self.assertRaises(WorkbookLocked):
                    export_library_sheet("smartboard", out=locked_out, data_dir=data_dir)
                self.assertEqual(locked_out.read_bytes(), b"original-content")

    def test_cli_export_commands(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _cat, proj = _seed_export_env(paths)
                rank_project("smartboard", proj.name, top_n=2, data_dir=data_dir)

                out_dir = data_dir / "cli_exports"
                cases = [
                    ("client-report", out_dir / "client.xlsx", ["--top", "2"]),
                    ("compliance", out_dir / "compliance.xlsx", []),
                    ("requirements", out_dir / "reqs.xlsx", []),
                    ("library", out_dir / "lib.xlsx", []),
                    ("catalogue", out_dir / "cat.xlsx", []),
                ]
                for kind, target, extra in cases:
                    argv = [
                        "export",
                        kind,
                        "--category",
                        "smartboard",
                        "--out",
                        str(target),
                        "--data-dir",
                        str(data_dir),
                        *extra,
                    ]
                    if kind in ("client-report", "compliance", "requirements"):
                        argv.insert(2, proj.name)
                    code = cli_main(argv)
                    self.assertEqual(code, 0, f"CLI export {kind} failed")
                    self.assertTrue(target.is_file(), f"Missing output {target}")
                    _assert_values_only(self, target)

    def test_open_check_rows_warn_block_and_recheck(self) -> None:
        with temp_data_env() as (root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _seed_export_env(paths)

                doc_stem = "Check_Tender"
                txt_doc = paths.category_client_docs("smartboard") / f"{doc_stem}{TYPED_SUFFIX}"
                txt_doc.parent.mkdir(parents=True, exist_ok=True)
                txt_doc.write_text(
                    "Screen size: at least 75 inch.\nResolution: at least 2160 lines.\n",
                    encoding="utf-8",
                )
                mock_dir = root / "mock"
                mock_dir.mkdir(parents=True, exist_ok=True)
                mock_reply_path = mock_dir / f"{txt_doc.stem}.json"
                # First mapping leaves SB-A02 flagged with CHECK (confidence Medium + wrong value)
                mock_reply_path.write_text(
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
                                    "client_wording": "Screen size: at least 75 inch.",
                                    "confidence": "High",
                                    "note": "",
                                },
                                {
                                    "id": "SB-A02",
                                    "value": "8294400",
                                    "value2": "",
                                    "priority": "Mandatory",
                                    "client_wording": "Resolution: at least 2160 lines.",
                                    "confidence": "Medium",
                                    "note": "",
                                },
                            ],
                        }
                    ),
                    encoding="utf-8",
                )

                map_res = map_client_documents(
                    "smartboard",
                    profile="mock",
                    data_dir=data_dir,
                    mock_dir=mock_dir,
                )
                proj = map_res.projects[0]

                # Ranking warns about the open CHECK row.
                rank_cap = CaptureUI()
                with ui.use(rank_cap):
                    rank_project("smartboard", proj.name, top_n=2, data_dir=data_dir)
                self.assertIn("open CHECK:", rank_cap.output_text)
                self.assertIn("SB-A02", rank_cap.output_text)

                # Internal compliance export shows open CHECK banner on Ranking tab.
                comp = export_compliance_sheet("smartboard", proj.name, data_dir=data_dir)
                wb_comp = _assert_values_only(self, comp.path)
                ws_rank = wb_comp["Ranking"]
                banner_text = "\n".join(
                    str(ws_rank.cell(r, c).value)
                    for r in range(1, 20)
                    for c in range(1, 3)
                    if ws_rank.cell(r, c).value is not None
                )
                self.assertIn("open CHECK", banner_text)
                self.assertIn("SB-A02", banner_text)

                # Client report blocks by default while CHECK row is open.
                with self.assertRaises(UserError) as ctx:
                    export_client_report("smartboard", proj.name, data_dir=data_dir)
                self.assertIn("SB-A02", str(ctx.exception))

                # --allow-unchecked escapes the block with a warning and does not set 'reported'.
                draft_rep = export_client_report(
                    "smartboard", proj.name, allow_unchecked=True, data_dir=data_dir
                )
                self.assertTrue(draft_rep.path.is_file())
                conn = db.open_db(paths, daily_backup=False)
                try:
                    p_after = repo_projects.get_project(conn, proj.id)
                    assert p_after is not None
                    self.assertNotEqual(p_after.stage, "reported")
                finally:
                    conn.close()

                # Now simulate `client --recheck` with an updated reply:
                # SB-A01 was already clean (must NOT be touched); SB-A02 updates to 2160
                # while keeping CHECK: re-mapped ... – confirm until human confirms.
                mock_reply_path.write_text(
                    json.dumps(
                        {
                            "reference_model": "",
                            "no_requirements": False,
                            "rows": [
                                {
                                    "id": "SB-A01",
                                    "value": "99",
                                    "value2": "",
                                    "priority": "Optional",
                                    "client_wording": "Screen size: at least 75 inch.",
                                    "confidence": "High",
                                    "note": "",
                                },
                                {
                                    "id": "SB-A02",
                                    "value": "2160",
                                    "value2": "",
                                    "priority": "Mandatory",
                                    "client_wording": "Resolution: at least 2160 lines.",
                                    "confidence": "High",
                                    "note": "",
                                },
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                map_client_documents(
                    "smartboard",
                    profile="mock",
                    recheck=True,
                    refresh=True,
                    data_dir=data_dir,
                    mock_dir=mock_dir,
                )

                conn = db.open_db(paths, daily_backup=False)
                try:
                    reqs = {r.display_id: r for r in repo_requirements.list_requirements(conn, proj.id)}
                finally:
                    conn.close()
                self.assertEqual(reqs["SB-A01"].num, 75.0)  # untouched by --recheck
                self.assertEqual(reqs["SB-A01"].priority, "Important")
                self.assertEqual(reqs["SB-A02"].num, 2160.0)  # updated value
                self.assertTrue(reqs["SB-A02"].needs_check)  # still requires human confirmation!

                # Still blocked until human confirms the CHECK fix.
                with self.assertRaises(UserError):
                    export_client_report("smartboard", proj.name, data_dir=data_dir)

                apply_project_check_fixes(
                    "smartboard",
                    proj.name,
                    [CheckFix(requirement_id=reqs["SB-A02"].id)],
                    data_dir=data_dir,
                )
                rank_project("smartboard", proj.name, top_n=2, data_dir=data_dir)
                final_rep = export_client_report("smartboard", proj.name, data_dir=data_dir)
                self.assertTrue(final_rep.path.is_file())

    def test_multi_project_without_name_requires_explicit_project(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _seed_export_env(paths)
                create_typed_project(
                    "smartboard",
                    "Second Project",
                    [TypedRequirementInput("SB-A01", 75, None, "Mandatory")],
                    data_dir=data_dir,
                )

                for fn in (rank_project, export_client_report, export_compliance_sheet, export_requirements_sheet):
                    with self.subTest(fn=fn.__name__):
                        with self.assertRaises(UserError) as ctx:
                            fn("smartboard", data_dir=data_dir)
                        msg = str(ctx.exception)
                        self.assertIn("More than one project", msg)
                        self.assertIn("Second Project", msg)

    def test_default_export_paths_match_cli_layout_and_sanitize_names(self) -> None:
        from compliance_agent.paths import project_export_folder_name

        with temp_data_env() as (_root, paths, _loc):
            stamp = dt.datetime(2026, 12, 1, 14, 30, 5)
            folder_sym = project_export_folder_name("Client: A/B*?", default="project")
            self.assertEqual(folder_sym, "Client_ A_B_372f0b")
            proj_path = default_project_export_path(
                paths,
                "smartboard",
                "Client: A/B*?",
                "client_report",
                now=stamp,
            )
            self.assertEqual(
                proj_path,
                paths.exports / "smartboard" / folder_sym / f"{folder_sym}_client_report_20261201-143005.xlsx",
            )
            plain_path = default_project_export_path(
                paths,
                "smartboard",
                "Tender 2026",
                "client_report",
                now=stamp,
            )
            self.assertEqual(
                plain_path,
                paths.exports / "smartboard" / "Tender 2026" / "Tender 2026_client_report_20261201-143005.xlsx",
            )
            cat_path = default_category_export_path(paths, "smartboard", "catalogue", now=stamp)
            self.assertEqual(
                cat_path,
                paths.exports / "smartboard" / "smartboard_catalogue_20261201-143005.xlsx",
            )

    def test_style_cache_isolates_workbooks_and_cell_mutations(self) -> None:
        from openpyxl.styles import Font

        self.assertIs(fill_hex("C6EFCE"), fill_hex("C6EFCE"))

        with temp_data_env() as (_root, paths, _loc):
            wb1 = openpyxl.Workbook()
            ws1 = wb1.active
            c1 = set_cell_value(
                ws1, 1, 1, "MEETS",
                wrap=True, vertical="top", border=BOX_BORDER, fill=fill_hex("C6EFCE"),
                font=Font(bold=True),
            )
            c2 = set_cell_value(
                ws1, 1, 2, "MEETS",
                wrap=True, vertical="top", border=BOX_BORDER, fill=fill_hex("C6EFCE"),
                font=Font(bold=True),
            )
            c2.font = Font(italic=True)
            self.assertFalse(c1.font.italic)
            set_cell_value(
                ws1, 2, 1, 0.875,
                wrap=True, vertical="top", border=BOX_BORDER, number_format="0.0%",
            )
            set_cell_value(ws1, 2, 2, "=SUM(A1:A2)", wrap=True, vertical="top", border=BOX_BORDER)

            # Second workbook registers styles in reverse order; must not reuse wb1's style IDs.
            wb2 = openpyxl.Workbook()
            ws2 = wb2.active
            set_cell_value(
                ws2, 1, 1, "FAILS",
                wrap=True, vertical="top", border=BOX_BORDER, fill=fill_hex("FFC7CE"),
            )
            set_cell_value(
                ws2, 1, 2, 0.5,
                wrap=True, vertical="top", border=BOX_BORDER, number_format="0.0%",
            )
            set_cell_value(
                ws2, 2, 1, "MEETS",
                wrap=True, vertical="top", border=BOX_BORDER, fill=fill_hex("C6EFCE"),
                font=Font(bold=True),
            )
            set_cell_value(ws2, 2, 2, "=SUM(A1:A2)", wrap=True, vertical="top", border=BOX_BORDER)

            p1 = save_workbook(wb1, paths.exports / "wb1.xlsx")
            p2 = save_workbook(wb2, paths.exports / "wb2.xlsx")

            r1 = openpyxl.load_workbook(p1, data_only=False).active
            self.assertEqual(r1.cell(1, 1).fill.fgColor.rgb, "00C6EFCE")
            self.assertTrue(r1.cell(1, 1).font.bold)
            self.assertFalse(r1.cell(1, 1).font.italic)
            self.assertTrue(r1.cell(1, 2).font.italic)
            self.assertEqual(r1.cell(1, 1).border.left.style, "thin")
            self.assertTrue(r1.cell(1, 1).alignment.wrap_text)
            self.assertEqual(r1.cell(2, 1).number_format, "0.0%")
            self.assertEqual(r1.cell(2, 2).value, "=SUM(A1:A2)")
            self.assertEqual(r1.cell(2, 2).data_type, "s")

            r2 = openpyxl.load_workbook(p2, data_only=False).active
            self.assertEqual(r2.cell(1, 1).fill.fgColor.rgb, "00FFC7CE")
            self.assertEqual(r2.cell(1, 2).number_format, "0.0%")
            self.assertEqual(r2.cell(2, 1).fill.fgColor.rgb, "00C6EFCE")
            self.assertTrue(r2.cell(2, 1).font.bold)
            self.assertEqual(r2.cell(2, 2).value, "=SUM(A1:A2)")
            self.assertEqual(r2.cell(2, 2).data_type, "s")

    def test_t04_requirement_text_preserves_library_unit(self) -> None:
        from compliance_agent.export.xlsx_style import requirement_text

        self.assertEqual(requirement_text("MIN", 1920, None, "pixels"), "≥ 1920 pixels")
        self.assertEqual(requirement_text("MIN", 2160, None, "pixel"), "≥ 2160 pixel")
        self.assertEqual(requirement_text("MIN", 2160, None, "lines (vertical)"), "≥ 2160 lines (vertical)")

    def test_w08_unreviewed_specs_gate_summary_counts_and_eval_sheet(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                _cat, proj = _seed_export_env(paths)

                # Top 2 has Alpha-X1 and Beta-B2 (all reviewed), while rank 3 Gamma-G3 is pending.
                rank_project("smartboard", proj.name, top_n=2, data_dir=data_dir)
                rep2 = export_client_report("smartboard", proj.name, data_dir=data_dir)
                wb2 = openpyxl.load_workbook(rep2.path, data_only=True)
                ws_sum = wb2["Summary"]
                summary_map = {
                    str(ws_sum.cell(r, 1).value): ws_sum.cell(r, 2).value
                    for r in range(1, ws_sum.max_row + 1)
                    if ws_sum.cell(r, 1).value
                }
                self.assertEqual(summary_map["Products compared"], "3 compared (2 listed)")
                eval_labels = {
                    str(wb2["How it was evaluated"].cell(r, 1).value)
                    for r in range(1, wb2["How it was evaluated"].max_row + 1)
                    if wb2["How it was evaluated"].cell(r, 1).value
                }
                self.assertIn("UNREVIEWED SPECS (n)", eval_labels)

                # Top 3 includes Gamma-G3 (unreviewed): blocked unless allow_unchecked=True.
                with self.assertRaises(UserError) as ctx:
                    export_client_report("smartboard", proj.name, top_n=3, data_dir=data_dir)
                self.assertIn("Gamma-G3", str(ctx.exception))
                self.assertIn("unreviewed spec", str(ctx.exception))

                rep3 = export_client_report(
                    "smartboard", proj.name, top_n=3, allow_unchecked=True, data_dir=data_dir
                )
                self.assertTrue(rep3.path.is_file())
                self.assertIn("--allow-unchecked", cap.output_text)

    def test_w09_unified_name_cleaning_path_limit_legacy_delete_and_locked_file(self) -> None:
        from unittest.mock import patch

        from compliance_agent.export import safe_filename
        from compliance_agent.services.cleanup import delete_products, delete_project, project_files
        from compliance_agent.services.projects import safe_name

        # 1. safe_name and safe_filename produce identical sanitized names.
        sample = "Very   Long :: Project//Name??   Alpha Beta Gamma"
        self.assertEqual(safe_name(sample), safe_filename(sample, default="client"))
        self.assertEqual(safe_name("A/B*?"), "A_B_")

        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                cat, _proj = _seed_export_env(paths)

                # 2. Export path stays strictly under 218 characters even for 120-char project names.
                long_name = "Ultra Long Ministry Tender Specification   Project Name // " + ("X" * 90)
                exp_path = default_project_export_path(paths, cat.slug, long_name, "client_report")
                self.assertLess(len(str(exp_path)), 218)

                # 3. delete_project still finds and removes export folders made under old safe_name rules.
                conn = db.open_db(paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        old_proj = repo_projects.create_project(
                            conn,
                            category_id=cat.id,
                            name=long_name,
                            source="typed",
                            document_name="legacy_doc",
                        )
                finally:
                    conn.close()

                old_uncollapsed = "".join(ch if ch not in '<>:"/\\|?*' else "_" for ch in long_name).strip().rstrip(". ")
                legacy_dir = paths.exports / cat.slug / old_uncollapsed
                legacy_dir.mkdir(parents=True, exist_ok=True)
                (legacy_dir / "old_report.xlsx").write_bytes(b"xlsx")
                found = project_files(paths, cat.slug, old_proj)
                self.assertIn(legacy_dir, found)

                del_res = delete_project(cat.slug, long_name, data_dir=data_dir)
                self.assertFalse(legacy_dir.exists())
                self.assertIsNotNone(del_res.bin_dir)

                # 4. Locked PDF during delete_products raises UserError and leaves DB & PDF untouched.
                pdf_path = paths.category_datasheets(cat.slug) / "Alpha" / "Alpha-X1.pdf"
                pdf_path.parent.mkdir(parents=True, exist_ok=True)
                pdf_path.write_bytes(b"%PDF-1.4 dummy")
                with patch("compliance_agent.services.cleanup.os.replace", side_effect=PermissionError("locked")):
                    with self.assertRaises(UserError) as lock_err:
                        delete_products(cat.slug, ["Alpha-X1"], data_dir=data_dir)
                self.assertIn("open or locked", str(lock_err.exception))
                self.assertTrue(pdf_path.is_file())

                conn = db.open_db(paths, daily_backup=False)
                try:
                    self.assertIsNotNone(repo_products.get_product(conn, cat.id, "Alpha-X1", include_deleted=False))
                finally:
                    conn.close()

    def test_x02_locked_file_preserves_all_files_on_project_and_product_delete(self) -> None:
        from unittest.mock import patch

        from compliance_agent.services.cleanup import _rollback_moved, delete_products, delete_project

        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                cat, proj = _seed_export_env(paths)

                # 1. Project export folder with 3 files, one held open with open(..., "rb").
                exp_dir = paths.project_exports(cat.slug, proj.name)
                exp_dir.mkdir(parents=True, exist_ok=True)
                f_a = exp_dir / "a.xlsx"
                f_b = exp_dir / "b.xlsx"
                f_c = exp_dir / "c.xlsx"
                f_a.write_bytes(b"file-a-bytes")
                f_b.write_bytes(b"file-b-bytes")
                f_c.write_bytes(b"file-c-bytes")

                with open(f_b, "rb"):
                    with self.assertRaises(UserError) as proj_err:
                        delete_project(cat.slug, proj.name, data_dir=data_dir, location_file=loc)
                self.assertIn("open or locked", str(proj_err.exception))
                self.assertEqual(f_a.read_bytes(), b"file-a-bytes")
                self.assertEqual(f_b.read_bytes(), b"file-b-bytes")
                self.assertEqual(f_c.read_bytes(), b"file-c-bytes")

                # 2. Product with 3 files (datasheet, cache JSON, golden CSV), one held open with open(..., "rb").
                conn = db.open_db(paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_products.create_product(
                            conn, category_id=cat.id, model="Gamma-Lock", brand="Gamma"
                        )
                finally:
                    conn.close()

                ds_pdf = paths.category_datasheets(cat.slug) / "Gamma-Lock.pdf"
                cache_json = paths.cache / "mock" / "specs" / "Gamma-Lock__1234.json"
                gold_csv = paths.golden / cat.slug / "Gamma-Lock.csv"
                ds_pdf.parent.mkdir(parents=True, exist_ok=True)
                cache_json.parent.mkdir(parents=True, exist_ok=True)
                gold_csv.parent.mkdir(parents=True, exist_ok=True)
                ds_pdf.write_bytes(b"%PDF-gamma")
                cache_json.write_bytes(b'{"cached":true}')
                gold_csv.write_bytes(b"ID,Expected\n")

                with open(cache_json, "rb"):
                    with self.assertRaises(UserError) as prod_err:
                        delete_products(cat.slug, ["Gamma-Lock"], data_dir=data_dir, location_file=loc)
                self.assertIn("open or locked", str(prod_err.exception))
                self.assertEqual(ds_pdf.read_bytes(), b"%PDF-gamma")
                self.assertEqual(cache_json.read_bytes(), b'{"cached":true}')
                self.assertEqual(gold_csv.read_bytes(), b"ID,Expected\n")

                conn = db.open_db(paths, daily_backup=False)
                try:
                    self.assertIsNotNone(repo_projects.get_project_by_name(conn, cat.id, proj.name))
                    self.assertIsNotNone(repo_products.get_product(conn, cat.id, "Gamma-Lock", include_deleted=False))
                finally:
                    conn.close()

                # 3. _rollback_moved never removes a bin copy whose original is still missing.
                orig1 = exp_dir / "keep1.txt"
                orig2 = exp_dir / "keep2.txt"
                bin_dir = paths.bin / "rollback-test"
                bin_dir.mkdir(parents=True, exist_ok=True)
                bin1 = bin_dir / "keep1.txt"
                bin2 = bin_dir / "keep2.txt"
                bin1.write_bytes(b"bin-1")
                bin2.write_bytes(b"bin-2")
                moved = [
                    {"from": str(orig1), "to": str(bin1)},
                    {"from": str(orig2), "to": str(bin2)},
                ]

                def fail_on_orig1(src, dst):
                    if Path(dst) == orig1:
                        raise PermissionError("cannot restore")
                    orig_replace(src, dst)

                import os

                orig_replace = os.replace
                with patch("compliance_agent.services.cleanup.os.replace", side_effect=fail_on_orig1):
                    _rollback_moved(moved, bin_dir)
                self.assertTrue(orig2.is_file())
                self.assertFalse(orig1.exists())
                self.assertTrue(bin1.is_file())
                self.assertEqual(bin1.read_bytes(), b"bin-1")

    def test_x05_export_folder_disambiguation_and_safe_project_delete(self) -> None:
        from compliance_agent.services.cleanup import delete_project

        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_dir, location_file=loc)
                cat, _proj = _seed_export_env(paths)

                fixed_dt = dt.datetime(2026, 12, 16, 10, 0, 0)
                prefix80 = "Ministry of Public Works Auditorium Upgrade Project Phase One " + ("Z" * 18)
                self.assertGreaterEqual(len(prefix80), 80)
                name_a = prefix80 + " Lot Alpha"
                name_b = prefix80 + " Lot Beta"

                # 1. Two >80-char names sharing the first 80 chars get distinct folders and file paths.
                path_a = default_project_export_path(paths, cat.slug, name_a, "client_report", now=fixed_dt)
                path_b = default_project_export_path(paths, cat.slug, name_b, "client_report", now=fixed_dt)
                self.assertNotEqual(path_a.parent, path_b.parent)
                self.assertNotEqual(path_a, path_b)
                self.assertLess(len(str(path_a)), 218)
                self.assertLess(len(str(path_b)), 218)

                # 2. Names that collapse to the same cleaned string after symbol replacement get distinct folders.
                sym_slash = default_project_export_path(paths, cat.slug, "Tender A/B", "client_report", now=fixed_dt)
                sym_colon = default_project_export_path(paths, cat.slug, "Tender A:B", "client_report", now=fixed_dt)
                sym_under = default_project_export_path(paths, cat.slug, "Tender A_B", "client_report", now=fixed_dt)
                self.assertEqual(len({sym_slash.parent, sym_colon.parent, sym_under.parent}), 3)

                # 3. Clean short name keeps plain folder without hash suffix.
                plain_path = default_project_export_path(paths, cat.slug, "Tender One", "client_report", now=fixed_dt)
                self.assertEqual(plain_path.parent.name, "Tender One")

                # 4. Deleting Project A leaves Project B's folder and any shared legacy folder untouched.
                conn = db.open_db(paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_projects.create_project(conn, category_id=cat.id, name=name_a, source="typed")
                        repo_projects.create_project(conn, category_id=cat.id, name=name_b, source="typed")
                finally:
                    conn.close()

                path_a.parent.mkdir(parents=True, exist_ok=True)
                path_b.parent.mkdir(parents=True, exist_ok=True)
                path_a.write_bytes(b"report-a")
                path_b.write_bytes(b"report-b")

                # Legacy 80-char shared folder created under old naming rule.
                shared_legacy = paths.project_exports(cat.slug, prefix80[:80].rstrip(" ."))
                shared_legacy.mkdir(parents=True, exist_ok=True)
                (shared_legacy / "shared.xlsx").write_bytes(b"legacy-shared")

                delete_project(cat.slug, name_a, data_dir=data_dir, location_file=loc)
                self.assertFalse(path_a.exists())
                self.assertTrue(path_b.is_file())
                self.assertTrue((shared_legacy / "shared.xlsx").is_file())

                # Deleting the second project now moves the unshared legacy folder as well as folder B.
                delete_project(cat.slug, name_b, data_dir=data_dir, location_file=loc)
                self.assertFalse(path_b.exists())
                self.assertFalse(shared_legacy.exists())

    def test_ee02_every_exported_sheet_has_landscape_print_setup(self) -> None:
        from compliance_agent.export import build_compliance_workbook
        from compliance_agent.export.client_report import build_client_report
        from compliance_agent.services.rank import rank_project
        from compliance_agent.services.export import (
            export_catalogue_sheet,
            export_client_report,
            export_compliance_sheet,
            export_library_sheet,
            export_requirements_sheet,
        )

        with temp_data_env() as (_root, paths, loc):
            data_dir = paths.root
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_dir, location_file=loc)
                cat, proj = _seed_export_env(paths)
                rank_project(cat.slug, proj.name, data_dir=data_dir, location_file=loc)
                p_cli = export_client_report(cat.slug, proj.name, data_dir=data_dir, location_file=loc)
                p_comp = export_compliance_sheet(cat.slug, proj.name, data_dir=data_dir, location_file=loc)
                p_req = export_requirements_sheet(cat.slug, proj.name, data_dir=data_dir, location_file=loc)
                p_lib = export_library_sheet(cat.slug, data_dir=data_dir, location_file=loc)
                p_cat = export_catalogue_sheet(cat.slug, data_dir=data_dir, location_file=loc)

                for exp_res in (p_cli, p_comp, p_req, p_lib, p_cat):
                    path = exp_res.path
                    wb = openpyxl.load_workbook(path)
                    try:
                        for ws in wb.worksheets:
                            with self.subTest(workbook=path.name, sheet=ws.title):
                                self.assertEqual(ws.page_setup.orientation, "landscape")
                                self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)
                                self.assertEqual(ws.page_setup.fitToHeight, 0)
                                self.assertEqual(ws.page_setup.fitToWidth, 1)
                                self.assertTrue(ws.print_title_rows, "missing repeated header row")
                    finally:
                        wb.close()

                # Wide Compliance sheet (>6 products) wraps onto multiple wide pages repeating left requirement cols.
                from compliance_agent.domain import RankRow, RankRun, StalenessInfo

                wide_rows = [
                    RankRow(
                        rank_run_id=1,
                        product_id=100 + i,
                        model=f"Wide-{i:02d}",
                        brand="BrandW",
                        rank=i,
                        score=90.0 - i,
                        status="COMPLIANT",
                        mand_fails=0,
                        mand_ns=0,
                        fails=0,
                        not_stated=0,
                        review=0,
                        unreviewed=0,
                    )
                    for i in range(1, 8)
                ]
                wide_run = RankRun(1, proj.id, "2026-12-16T00:00:00", "score_desc", 10, "{}")
                wide_comp = data_dir / "wide_comp.xlsx"
                wide_cli = data_dir / "wide_cli.xlsx"
                build_compliance_workbook(
                    project=proj,
                    category=cat,
                    rank_run=wide_run,
                    rows=wide_rows,
                    cells=[],
                    attr_by_id={},
                    req_wordings={},
                    specs_by_id={},
                    changes=[],
                    staleness=StalenessInfo(is_stale=False),
                    out=wide_comp,
                )
                build_client_report(
                    project=proj,
                    category=cat,
                    rank_run=wide_run,
                    rows=wide_rows,
                    cells=[],
                    attr_sections={},
                    req_wordings={},
                    out=wide_cli,
                )
                for path, expected_cols in ((wide_comp, "$A:$H"), (wide_cli, "$A:$F")):
                    wb = openpyxl.load_workbook(path)
                    try:
                        wc = wb["Compliance"]
                        self.assertEqual(wc.page_setup.orientation, "landscape")
                        self.assertEqual(wc.page_setup.fitToWidth, 0)
                        self.assertEqual(wc.print_title_cols, expected_cols)
                    finally:
                        wb.close()


if __name__ == "__main__":
    unittest.main()
