"""Non-Tk tests for Step 7.0 service helpers and config writer."""

from __future__ import annotations

import os
import time
import unittest
from dataclasses import replace
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from compliance_agent import db, ui
from compliance_agent.config import ProfileConfig, load_settings, save_settings
from compliance_agent.db import (
    repo_categories,
    repo_library,
    repo_products,
    repo_projects,
    repo_requirements,
    repo_specs,
)
from compliance_agent.db.repo_requirements import RequirementInsert
from compliance_agent.domain import AttributeDraft, TypedRequirementInput
from compliance_agent.redact.redact import MARK
from compliance_agent.services.categories import (
    category_status,
    list_category_statuses,
    stage_category_files,
)
from compliance_agent.services.cleanup import clean_old_logs, find_old_logs
from compliance_agent.services.init_cmd import init_data_folder, prepare_gui_startup
from compliance_agent.services.library import list_library_attributes
from compliance_agent.services.models import runs_cost_summary
from compliance_agent.services.projects import (
    create_typed_project,
    example_spec_values,
    get_project_ticks,
    list_open_check_items,
    save_project_ticks,
)
from compliance_agent.services.rank import (
    get_project_scoring,
    list_project_overrides,
    set_project_override,
    set_project_scoring,
)
from compliance_agent.services.review import list_products_with_specs
from compliance_agent.ui import UserError
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import CaptureUI, make_pdf, temp_data_env


def _mark_pdf_redacted(src: Path, dst: Path) -> Path:
    reader = PdfReader(str(src))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.add_metadata({"/Keywords": f"{MARK} 2026-11-30"})
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as fh:
        writer.write(fh)
    return dst


def _seed_gui_service_env(data_paths):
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
                        "SB-A01", "Display", "Screen size", "inch", "MIN", "Important",
                        "Diagonal size", "screen", "", "", 10, flag="unit?", suggested_fix="",
                    ),
                    AttributeDraft(
                        "SB-A02", "Display", "Weight", "kg", "MAX", "Optional",
                        "Weight", "weight", "", "", 20,
                    ),
                    AttributeDraft(
                        "SB-B01", "Connectivity", "Wi-Fi", "", "YESNO", "Important",
                        "Built-in Wi-Fi", "wifi", "", "", 30,
                    ),
                ],
            )
            ds_file = data_paths.category_datasheets("smartboard") / "Alpha 100.pdf"
            make_pdf(ds_file, [["Alpha 100", "75 inch", "50 kg", "Wi-Fi yes"]])
            ds_a = repo_products.upsert_datasheet(
                conn,
                category_id=cat.id,
                rel_path="datasheets/smartboard/Alpha 100.pdf",
                file_name="Alpha 100.pdf",
                sha256="aaa111",
                pages=1,
            )
            prod_a = repo_products.create_product(
                conn,
                category_id=cat.id,
                model="Alpha 100",
                brand="Alpha",
                current_datasheet_id=ds_a.id,
            )
            prod_b = repo_products.create_product(
                conn,
                category_id=cat.id,
                model="Beta 200",
                brand="Beta",
            )
            attr_map = {a.attr_id: a.id for a in attrs}
            repo_specs.insert_spec_values(
                conn,
                product_id=prod_a.id,
                rows=[
                    ValidatedSpecRow("Alpha 100", "SB-A01", 75.0, "75", 75.0, None, None, 1, "p.1", 1, "75 inch", "", "ok", []),
                    ValidatedSpecRow("Alpha 100", "SB-A02", 50.0, "50", 50.0, None, None, 1, "p.1", 1, "50 kg", "", "pending", ["check unit"]),
                    ValidatedSpecRow("Alpha 100", "SB-B01", "Yes", "Yes", None, None, 1, 1, "p.1", 1, "Wi-Fi yes", "", "auto", []),
                ],
                attr_id_to_db=attr_map,
                datasheet_id=ds_a.id,
                run_id=None,
            )
            repo_specs.insert_spec_values(
                conn,
                product_id=prod_b.id,
                rows=[
                    ValidatedSpecRow("Beta 200", "SB-A01", 86.0, "86", 86.0, None, None, 1, "p.1", 1, "86 inch", "", "ok", []),
                ],
                attr_id_to_db=attr_map,
                datasheet_id=None,
                run_id=None,
            )
            db.record_run(
                conn,
                command="specs",
                category_id=cat.id,
                target="Alpha 100",
                input_sha256="sha1",
                profile="openai",
                provider="openai",
                model="gpt-6-luna",
                prompt_hash="ph1",
                cache_hit=False,
                started_at="2026-11-30T10:00:00+08:00",
                input_tokens=1000,
                output_tokens=200,
                cost_usd=0.05,
                log_dir="",
            )
            db.record_run(
                conn,
                command="specs",
                category_id=cat.id,
                target="Alpha 100",
                input_sha256="sha1",
                profile="openai",
                provider="openai",
                model="gpt-6-luna",
                prompt_hash="ph1",
                cache_hit=True,
                started_at="2026-11-30T10:05:00+08:00",
                input_tokens=1000,
                output_tokens=200,
                cost_usd=0.05,
                log_dir="",
            )
        return cat, attrs, prod_a, prod_b, ds_file
    finally:
        conn.close()


class TestGuiServiceHelpers(unittest.TestCase):
    def test_save_settings_round_trip_and_validation(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            loaded = load_settings(data_paths.settings)
            updated = replace(
                loaded,
                client=replace(loaded.client, cloud_ok=False),
                verify=replace(loaded.verify, always=True, profile="local"),
                redact=replace(loaded.redact, names=("Example Client", "EC"), keep=("Alpha",), drop_images=False),
            )
            save_settings(data_paths.settings, updated)
            reloaded = load_settings(data_paths.settings)
            self.assertEqual(reloaded, updated)

            bad_profile = ProfileConfig(name="bad", provider="invalid", model="x")
            with self.assertRaises(UserError):
                save_settings(
                    data_paths.settings,
                    replace(updated, profiles={**updated.profiles, "bad": bad_profile}),
                )

    def test_prepare_gui_startup_and_category_status_and_catalogue(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            _cat, attrs, prod_a, prod_b, ds_file = _seed_gui_service_env(data_paths)

            startup = prepare_gui_startup(data_dir=data_paths.root, location_file=location_file)
            self.assertEqual(startup.paths.root, data_paths.root.resolve())
            self.assertGreaterEqual(startup.schema_version, 2)
            self.assertTrue(list(data_paths.backups.glob("compliance_*_daily*.db")))

            with ui.use(CaptureUI()):
                proj = create_typed_project(
                    "smartboard",
                    "Tender One",
                    [TypedRequirementInput("SB-A01", 75, priority="Mandatory")],
                    data_dir=data_paths.root,
                )

            statuses = list_category_statuses(data_dir=data_paths.root)
            self.assertEqual(len(statuses), 1)
            st = category_status("smartboard", data_dir=data_paths.root)
            self.assertEqual(st, statuses[0])
            self.assertEqual(st.active_attributes, 3)
            self.assertEqual(st.flagged_attributes, 1)
            self.assertEqual(st.product_count, 2)
            self.assertEqual(st.pending_spec_rows, 1)
            self.assertEqual(st.project_count, 1)

            cat_obj, lib_attrs = list_library_attributes("smartboard", data_dir=data_paths.root)
            self.assertEqual(cat_obj.slug, "smartboard")
            self.assertEqual([a.attr_id for a in lib_attrs], [a.attr_id for a in attrs])

            catalogue = list_products_with_specs("smartboard", data_dir=data_paths.root)
            self.assertEqual(len(catalogue.attributes), 3)
            self.assertEqual(len(catalogue.products), 2)
            by_model = {row.summary.product.model: row for row in catalogue.products}
            self.assertEqual(by_model["Alpha 100"].datasheet_path, ds_file)
            self.assertEqual(by_model["Alpha 100"].specs_by_attr_id["SB-A01"].value_text, "75")
            self.assertEqual(by_model["Alpha 100"].summary.pending_specs, 1)
            self.assertIsNone(by_model["Beta 200"].datasheet_path)

            examples = example_spec_values("smartboard", data_dir=data_paths.root)
            self.assertEqual(examples["SB-A01"], ("75", "86"))
            self.assertEqual(examples["SB-A02"], ("50",))

            ticks = get_project_ticks("smartboard", proj.name, data_dir=data_paths.root)
            self.assertTrue(ticks[prod_a.id])
            self.assertTrue(ticks[prod_b.id])
            saved = save_project_ticks(
                "smartboard",
                proj.name,
                {prod_a.id: True, prod_b.id: False},
                data_dir=data_paths.root,
            )
            self.assertFalse(saved[prod_b.id])

    def test_stage_category_files_validation_and_staging(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            src_dir = root / "inputs_src"
            raw_client = make_pdf(src_dir / "Raw Tender.pdf", [["Need 75 inch"]])
            redacted_client = _mark_pdf_redacted(
                make_pdf(src_dir / "Clean Tender_tmp.pdf", [["Need 75 inch"]]),
                src_dir / "Clean Tender.pdf",
            )
            ds1 = make_pdf(src_dir / "BrandX Pro.pdf", [["75 inch"]])
            ref_csv = src_dir / "old.csv"
            ref_csv.parent.mkdir(parents=True, exist_ok=True)
            ref_csv.write_text("Attribute\nScreen size\n", encoding="utf-8")

            staged = stage_category_files(
                "Document Camera",
                client_pdfs=[raw_client, redacted_client],
                datasheets=[ds1],
                reference=[ref_csv],
                typed_text="DC-A01 = 1080p",
                data_dir=data_paths.root,
            )
            self.assertEqual(staged.slug, "document-camera")
            self.assertEqual(staged.id_prefix, "DC")
            self.assertTrue((staged.incoming_dir / "Raw Tender.pdf").is_file())
            self.assertTrue((staged.client_docs_dir / "Clean Tender.pdf").is_file())
            self.assertTrue((staged.datasheets_dir / "BrandX Pro.pdf").is_file())
            self.assertTrue((staged.reference_dir / "old.csv").is_file())
            self.assertIsNotNone(staged.spec_text)
            assert staged.spec_text is not None
            self.assertTrue(staged.spec_text.is_file())

            # Conflicting file with the same name must refuse without copying anything new.
            conflict_ds = make_pdf(root / "other" / "BrandX Pro.pdf", [["Different content"]])
            new_ds = make_pdf(root / "other" / "BrandY Mini.pdf", [["86 inch"]])
            with self.assertRaises(UserError):
                stage_category_files(
                    "Document Camera",
                    client_pdfs=[raw_client],
                    datasheets=[conflict_ds, new_ds],
                    data_dir=data_paths.root,
                )
            self.assertFalse((staged.datasheets_dir / "BrandY Mini.pdf").exists())

            with self.assertRaises(UserError):
                stage_category_files(
                    "Webcam",
                    client_pdfs=[raw_client, raw_client, raw_client, raw_client],
                    datasheets=[ds1],
                    data_dir=data_paths.root,
                )

    def test_open_check_items_overrides_scoring_cost_and_old_logs(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            _cat, attrs, _prod_a, _prod_b, _ds = _seed_gui_service_env(data_paths)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    proj = repo_projects.create_project(
                        conn,
                        category_id=_cat.id,
                        name="Check Project",
                        source="pdf",
                        document_name="Tender",
                        stage="mapped",
                    )
                    repo_requirements.replace_project_requirements(
                        conn,
                        proj.id,
                        [
                            RequirementInsert(
                                attribute_id=attrs[0].id,
                                new_label="",
                                check_type="MIN",
                                value="75",
                                value2=None,
                                priority="Mandatory",
                                client_wording="Min 75 inch",
                                confidence="Low",
                                check_note="CHECK: confirm unit",
                            )
                        ],
                    )
            finally:
                conn.close()

            checks = list_open_check_items("smartboard", "Check Project", data_dir=data_paths.root)
            self.assertEqual(len(checks), 1)
            self.assertIn("SB-A01", checks[0])

            set_project_override(
                "smartboard",
                "Check Project",
                "Alpha 100",
                "EQUIVALENT",
                note="Confirmed by vendor",
                attr_id="SB-A01",
                data_dir=data_paths.root,
            )
            overrides = list_project_overrides("smartboard", "Check Project", data_dir=data_paths.root)
            self.assertEqual(len(overrides), 1)
            self.assertEqual(overrides[0].result, "EQUIVALENT")

            set_project_scoring("smartboard", "Check Project", "EQUIVALENT", 0.8, data_dir=data_paths.root)
            scoring = get_project_scoring("smartboard", "Check Project", data_dir=data_paths.root)
            self.assertAlmostEqual(scoring.scores["EQUIVALENT"], 0.8)

            summary = runs_cost_summary(data_dir=data_paths.root)
            self.assertEqual(summary.total_calls, 2)
            self.assertEqual(summary.total_cache_hits, 1)
            self.assertAlmostEqual(summary.total_cost_usd, 0.05)
            self.assertEqual(len(summary.rows), 1)
            self.assertEqual(summary.rows[0].month, "2026-11")

            # Old logs cleanup: old run folder moves to bin/, gui logs and recent logs stay.
            old_run = data_paths.logs / "specs" / "2026-01" / "20260101-120000_specs_smartboard"
            old_run.mkdir(parents=True, exist_ok=True)
            old_file = old_run / "review.csv"
            old_file.write_text("col\nval\n", encoding="utf-8")
            old_ts = time.time() - 45 * 86400
            os.utime(old_file, (old_ts, old_ts))

            recent_run = data_paths.logs / "specs" / "2026-11" / "20261130-120000_specs_smartboard"
            recent_run.mkdir(parents=True, exist_ok=True)
            recent_file = recent_run / "review.csv"
            recent_file.write_text("col\nval\n", encoding="utf-8")

            gui_log = data_paths.logs / "gui" / "gui_errors.log"
            gui_log.parent.mkdir(parents=True, exist_ok=True)
            gui_log.write_text("err\n", encoding="utf-8")
            os.utime(gui_log, (old_ts, old_ts))

            found = find_old_logs(30, data_dir=data_paths.root)
            self.assertEqual(found, [old_run])
            cleaned = clean_old_logs(30, data_dir=data_paths.root)
            self.assertIsNotNone(cleaned.bin_dir)
            self.assertFalse(old_run.exists())
            self.assertTrue(recent_file.exists())
            self.assertTrue(gui_log.exists())


if __name__ == "__main__":
    unittest.main()
