"""Unit and integration tests for "Project from a product" (Step 1 + Step 2)."""

from __future__ import annotations

import csv
import json
import unittest

import openpyxl

from compliance_agent import db, ui
from compliance_agent.__main__ import main as cli_main
from compliance_agent.db import (
    repo_categories,
    repo_changes,
    repo_library,
    repo_products,
    repo_projects,
    repo_ranking,
    repo_requirements,
    repo_specs,
)
from compliance_agent.domain import AttributeDraft, SpecDecision, TypedRequirementInput, baseline_label
from compliance_agent.scoring import build_effective_requirements
from compliance_agent.services.cleanup import delete_products
from compliance_agent.services.export import (
    export_catalogue_sheet,
    export_client_report,
    export_compliance_sheet,
    export_requirements_sheet,
)
from compliance_agent.services.import_specs import import_single_reference_datasheet, import_specs
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.projects import (
    create_product_target_project,
    create_typed_project,
    export_redacted_pdf,
    get_product_target_requirements,
    get_project_ticks,
    list_pending_target_specs,
    reset_all_product_target_priorities,
    reset_product_target_priority,
    save_project_ticks,
    set_all_product_target_priorities,
    set_product_target_priority,
    set_project_reference_product,
)
from compliance_agent.services.rank import get_latest_ranking, rank_project, set_project_override
from compliance_agent.services.review import (
    add_datasheets,
    apply_spec_review_decisions,
    inspect_datasheet_addition,
    list_datasheet_files,
    set_product_status,
)
from compliance_agent.ui import UserError
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import CaptureUI, make_pdf, temp_data_env


def _seed_product_target_env(data_paths):
    conn = db.open_db(data_paths, daily_backup=False)
    try:
        with db.transaction(conn):
            cat = repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
            attrs = repo_library.insert_initial_attributes(
                conn,
                cat.id,
                [
                    AttributeDraft("SB-A01", "Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 10),
                    AttributeDraft("SB-A02", "Physical", "Weight", "kg", "MAX", "Important", "Weight.", "weight", "", "", 20),
                    AttributeDraft("SB-A03", "Power", "Operating temp", "C", "RANGE", "Optional", "Temp range.", "temp", "", "", 30),
                    AttributeDraft("SB-B01", "Power", "Power input", "V", "COVERS", "Mandatory", "Voltage.", "voltage", "", "", 40),
                    AttributeDraft("SB-C01", "Conn", "Wi-Fi", "", "YESNO", "Important", "Wi-Fi.", "wifi", "", "", 50),
                    AttributeDraft("SB-D01", "Software", "OS", "", "CONTAINS", "Optional", "OS.", "android", "", "", 60),
                    AttributeDraft("SB-E01", "Other", "Brightness", "nits", "MIN", "Important", "Brightness.", "nits", "", "", 70),
                    AttributeDraft("SB-M01", "Service", "Warranty notes", "", "MANUAL", "Optional", "Warranty.", "warranty", "", "", 80),
                ],
            )
            repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
            attr_map = {a.attr_id: a.id for a in attrs}

            def _row(model, aid, val_text, *, num=None, num2=None, yn=None, stated=1, review="ok"):
                return ValidatedSpecRow(
                    model=model,
                    attr_id=aid,
                    value=val_text,
                    value_text=val_text,
                    num=num,
                    num2=num2,
                    yes_no=yn,
                    stated=stated,
                    source="p.1",
                    page=1,
                    quote=val_text,
                    options="",
                    review=review,
                )

            p_target = repo_products.create_product(
                conn, category_id=cat.id, model="Target-75", brand="TargetCo", status="reference_only"
            )
            repo_specs.insert_spec_values(
                conn,
                product_id=p_target.id,
                datasheet_id=None,
                run_id=None,
                attr_id_to_db=attr_map,
                rows=[
                    _row("Target-75", "SB-A01", "75", num=75.0, review="pending"),
                    _row("Target-75", "SB-A02", "45", num=45.0),
                    _row("Target-75", "SB-A03", "20", num=20.0),
                    _row("Target-75", "SB-B01", "110 to 230", num=110.0, num2=230.0),
                    _row("Target-75", "SB-C01", "No", yn=0),
                    _row("Target-75", "SB-D01", "Android", review="ok"),
                    _row("Target-75", "SB-E01", "Not stated", stated=0),
                    _row("Target-75", "SB-M01", "5 years onsite", review="pending"),
                ],
            )

            p_alpha = repo_products.create_product(conn, category_id=cat.id, model="Alpha-86", brand="Alpha")
            repo_specs.insert_spec_values(
                conn,
                product_id=p_alpha.id,
                datasheet_id=None,
                run_id=None,
                attr_id_to_db=attr_map,
                rows=[
                    _row("Alpha-86", "SB-A01", "86", num=86.0),
                    _row("Alpha-86", "SB-A02", "40", num=40.0),
                    _row("Alpha-86", "SB-A03", "20", num=20.0),
                    _row("Alpha-86", "SB-B01", "100 to 240", num=100.0, num2=240.0),
                    _row("Alpha-86", "SB-C01", "Yes", yn=1),
                    _row("Alpha-86", "SB-D01", "Android 13"),
                    _row("Alpha-86", "SB-E01", "400", num=400.0),
                    _row("Alpha-86", "SB-M01", "3 years"),
                ],
            )

            p_beta = repo_products.create_product(conn, category_id=cat.id, model="Beta-65", brand="Beta")
            repo_specs.insert_spec_values(
                conn,
                product_id=p_beta.id,
                datasheet_id=None,
                run_id=None,
                attr_id_to_db=attr_map,
                rows=[
                    _row("Beta-65", "SB-A01", "65", num=65.0),
                    _row("Beta-65", "SB-A02", "50", num=50.0),
                    _row("Beta-65", "SB-A03", "25", num=25.0),
                    _row("Beta-65", "SB-B01", "220 to 240", num=220.0, num2=240.0),
                    _row("Beta-65", "SB-C01", "No", yn=0),
                    _row("Beta-65", "SB-D01", "Linux"),
                    _row("Beta-65", "SB-E01", "350", num=350.0),
                    _row("Beta-65", "SB-M01", "3 years"),
                ],
            )

            p_empty = repo_products.create_product(conn, category_id=cat.id, model="Empty-00", brand="Empty")
            repo_specs.insert_spec_values(
                conn,
                product_id=p_empty.id,
                datasheet_id=None,
                run_id=None,
                attr_id_to_db=attr_map,
                rows=[
                    _row("Empty-00", "SB-A01", "Not stated", stated=0),
                    _row("Empty-00", "SB-M01", "Manual only", stated=1),
                ],
            )
            return cat, attrs, p_target, p_alpha, p_beta, p_empty
    finally:
        conn.close()


class TestProductTargetStep1(unittest.TestCase):
    def test_product_status_transitions_ticks_staleness_and_refusals(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                cat, _attrs, p_target, p_alpha, p_beta, _p_empty = _seed_product_target_env(data_paths)

                typed_proj = create_typed_project(
                    "smartboard",
                    "Existing Tender",
                    [TypedRequirementInput("SB-A01", 70, None, "Mandatory")],
                    data_dir=data_paths.root,
                )
                ticks = get_project_ticks("smartboard", "Existing Tender", data_dir=data_paths.root)
                self.assertFalse(ticks[p_target.id])
                self.assertTrue(ticks[p_alpha.id])
                self.assertTrue(ticks[p_beta.id])

                # Cannot tick a reference_only product.
                with self.assertRaises(UserError):
                    save_project_ticks(
                        "smartboard",
                        "Existing Tender",
                        {p_target.id: True, p_alpha.id: True},
                        data_dir=data_paths.root,
                    )

                # Explicit --models refuses reference_only product.
                with self.assertRaises(UserError):
                    rank_project(
                        "smartboard",
                        "Existing Tender",
                        models="Alpha-86; Target-75",
                        data_dir=data_paths.root,
                    )

                rank_project("smartboard", "Existing Tender", data_dir=data_paths.root)
                self.assertFalse(
                    get_latest_ranking("smartboard", "Existing Tender", data_dir=data_paths.root).staleness.is_stale
                )

                # Switching Alpha-86 to reference_only unticks it in Existing Tender, logs change, and marks stale.
                res_ref = set_product_status(
                    "smartboard", "Alpha-86", "reference-only", who="reviewer", data_dir=data_paths.root
                )
                self.assertTrue(res_ref.changed)
                self.assertEqual(res_ref.product.status, "reference_only")
                self.assertEqual(res_ref.unticked_projects, 1)

                ticks_after = get_project_ticks("smartboard", "Existing Tender", data_dir=data_paths.root)
                self.assertFalse(ticks_after[p_alpha.id])
                stale = get_latest_ranking("smartboard", "Existing Tender", data_dir=data_paths.root).staleness
                self.assertTrue(stale.is_stale)
                self.assertIn("selected products changed", stale.reasons)

                # Switching Alpha-86 back to stocked does NOT auto-tick it in Existing Tender.
                res_stock = set_product_status(
                    "smartboard", "Alpha-86", "stocked", who="reviewer", data_dir=data_paths.root
                )
                self.assertTrue(res_stock.changed)
                self.assertEqual(res_stock.product.status, "stocked")
                ticks_restocked = get_project_ticks("smartboard", "Existing Tender", data_dir=data_paths.root)
                self.assertFalse(ticks_restocked[p_alpha.id])

                # Audit trail recorded both status changes.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    changes = repo_changes.list_project_changes(conn, typed_proj.id)
                    _ = changes
                    prod_changes = conn.execute(
                        "SELECT field, old, new FROM changes WHERE entity = 'product' AND entity_id = ? ORDER BY id",
                        (p_alpha.id,),
                    ).fetchall()
                    self.assertEqual(
                        [(r["field"], r["old"], r["new"]) for r in prod_changes],
                        [("status", "stocked", "reference_only"), ("status", "reference_only", "stocked")],
                    )
                finally:
                    conn.close()

                # Re-running same status is a clean no-op.
                noop = set_product_status("smartboard", "Alpha-86", "stocked", data_dir=data_paths.root)
                self.assertFalse(noop.changed)

    def test_create_product_target_project_requirements_priorities_overrides_and_pending_gate(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                cat, attrs, p_target, p_alpha, p_beta, p_empty = _seed_product_target_env(data_paths)

                # Decision 3A: product with 0 stated non-MANUAL specs is refused.
                with self.assertRaises(UserError) as ctx:
                    create_product_target_project(
                        "smartboard", "Empty Target", p_empty.model, data_dir=data_paths.root
                    )
                self.assertIn("no stated scorable specs", str(ctx.exception))

                # Create product-target project from Target-75.
                proj = create_product_target_project(
                    "smartboard",
                    "Target-75 equivalent",
                    "Target-75",
                    prepared_by="Sales A",
                    who="Sales A",
                    data_dir=data_paths.root,
                )
                self.assertEqual(proj.source, "product")
                self.assertEqual(proj.reference_product_id, p_target.id)
                self.assertEqual(proj.stage, "checked")

                ticks = get_project_ticks("smartboard", proj.name, data_dir=data_paths.root)
                self.assertFalse(ticks[p_target.id])
                self.assertTrue(ticks[p_alpha.id])
                self.assertTrue(ticks[p_beta.id])

                # Cannot clear reference_product_id or export redacted PDF on a product-target project.
                with self.assertRaises(UserError):
                    set_project_reference_product("smartboard", proj.name, None, data_dir=data_paths.root)
                with self.assertRaises(UserError):
                    export_redacted_pdf("smartboard", proj.name, data_paths.exports / "x.pdf", data_dir=data_paths.root)

                # Effective requirements: numeric MIN/MAX/RANGE/COVERS, YESNO No -> EXCEEDS, CONTAINS;
                # Not stated (SB-E01) and MANUAL (SB-M01) skipped.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    lib = repo_library.list_attributes(conn, cat.id, include_retired=False)
                    reqs = repo_requirements.list_requirements(conn, proj.id)
                    self.assertEqual(reqs, [])
                    ref_map = {sv.attribute_id: sv for sv in repo_specs.list_current_specs(conn, p_target.id)}
                    eff = build_effective_requirements(lib, reqs, ref_map)
                finally:
                    conn.close()

                eff_ids = [e.display_id for e in eff]
                self.assertEqual(eff_ids, ["SB-A01", "SB-A02", "SB-A03", "SB-B01", "SB-C01", "SB-D01"])
                by_id = {e.display_id: e for e in eff}
                self.assertEqual(by_id["SB-A01"].priority, "Important")
                self.assertEqual(by_id["SB-B01"].value2, 230.0)
                self.assertEqual(by_id["SB-C01"].source, "Reference")
                self.assertEqual(by_id["SB-C01"].value, "No")

                # Ranking verifies YESNO No (Reference) + Yes (Alpha-86) -> EXCEEDS.
                rank_res = rank_project("smartboard", proj.name, data_dir=data_paths.root)
                alpha_row = next(r for r in rank_res.ranked if r.model == "Alpha-86")
                alpha_c01 = next(c for c in alpha_row.cells if c.display_id == "SB-C01")
                self.assertEqual(alpha_c01.outcome, "EXCEEDS")

                # Add an override on SB-D01 (currently attr:<id>) then change priority -> override preserved on req:<id>.
                set_project_override(
                    "smartboard",
                    proj.name,
                    "Beta-65",
                    "EQUIVALENT",
                    note="Linux approved",
                    attr_id="SB-D01",
                    data_dir=data_paths.root,
                )
                req_d01 = set_product_target_priority(
                    "smartboard", proj.name, "SB-D01", "Mandatory", who="reviewer", data_dir=data_paths.root
                )
                self.assertIsNotNone(req_d01)
                assert req_d01 is not None
                self.assertEqual(req_d01.value_text, "")
                self.assertEqual(req_d01.priority, "Mandatory")

                rank_res2 = rank_project("smartboard", proj.name, data_dir=data_paths.root)
                beta_row2 = next(r for r in rank_res2.ranked if r.model == "Beta-65")
                beta_d01 = next(c for c in beta_row2.cells if c.display_id == "SB-D01")
                self.assertEqual(beta_d01.req_priority, "Mandatory")
                self.assertEqual(beta_d01.outcome, "EQUIVALENT")
                self.assertTrue(beta_d01.overridden)

                # Reset priority back to Library default (Optional) -> removes blank-value row and preserves override on attr:<id>.
                changed_reset = reset_product_target_priority(
                    "smartboard", proj.name, "SB-D01", who="reviewer", data_dir=data_paths.root
                )
                self.assertTrue(changed_reset)
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    self.assertEqual(repo_requirements.list_requirements(conn, proj.id), [])
                    ovs = repo_ranking.list_overrides(conn, proj.id)
                    self.assertEqual(len(ovs), 1)
                    self.assertTrue(ovs[0].target_key.startswith("attr:"))
                finally:
                    conn.close()

                # Client value overrides reference value when a row in requirements has a value.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    a01_db = next(a.id for a in attrs if a.attr_id == "SB-A01")
                    with db.transaction(conn):
                        repo_requirements.replace_project_requirements(
                            conn,
                            proj.id,
                            [
                                repo_requirements.RequirementInsert(
                                    attribute_id=a01_db,
                                    new_label="",
                                    check_type="MIN",
                                    value=86.0,
                                    value2=None,
                                    priority="Mandatory",
                                    client_wording="Client raised minimum to 86",
                                    confidence="High",
                                    check_note="",
                                )
                            ],
                        )
                    eff_after = build_effective_requirements(
                        repo_library.list_attributes(conn, cat.id, include_retired=False),
                        repo_requirements.list_requirements(conn, proj.id),
                        {sv.attribute_id: sv for sv in repo_specs.list_current_specs(conn, p_target.id)},
                    )
                finally:
                    conn.close()
                eff_a01 = next(e for e in eff_after if e.display_id == "SB-A01")
                self.assertEqual(eff_a01.source, "Client")
                self.assertEqual(eff_a01.num, 86.0)

                # Decision 2A: list_pending_target_specs flags only non-MANUAL pending specs not overridden by client value,
                # and only on source='product' projects (not source='pdf').
                # Clear the client override on SB-A01 first so Target-75's pending SB-A01 is visible.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_requirements.replace_project_requirements(conn, proj.id, [], allow_empty=True)
                finally:
                    conn.close()

                pending_target = list_pending_target_specs("smartboard", proj.name, data_dir=data_paths.root)
                self.assertEqual([item.attr_id for item in pending_target], ["SB-A01"])  # SB-M01 (MANUAL) excluded

                # A source='pdf' project with the same reference_product_id returns [] (Decision 2A).
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_projects.create_project(
                            conn,
                            category_id=cat.id,
                            name="PDF Tender With Ref",
                            source="pdf",
                            reference_product_id=p_target.id,
                            stage="checked",
                        )
                finally:
                    conn.close()
                self.assertEqual(
                    list_pending_target_specs("smartboard", "PDF Tender With Ref", data_dir=data_paths.root),
                    [],
                )

                # Reviewing Target-75's SB-A01 in Product specs clears the pending gate automatically.
                apply_spec_review_decisions(
                    "smartboard",
                    [SpecDecision(model="Target-75", attr_id="SB-A01", decision="OK")],
                    data_dir=data_paths.root,
                )
                self.assertEqual(
                    list_pending_target_specs("smartboard", proj.name, data_dir=data_paths.root),
                    [],
                )

    def test_specs_reference_only_and_cli_commands(self) -> None:
        with temp_data_env() as (root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
                    repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("SB-A01", "Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 10),
                        ],
                    )
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
            finally:
                conn.close()

            mock_dir = root / "mock"
            mock_dir.mkdir()
            pdf1 = root / "in" / "RefTarget-90.pdf"
            pdf2 = root / "in" / "Stocked-75.pdf"
            make_pdf(
                pdf1,
                [["RefTarget-90 Interactive Flat Panel Datasheet", "Display specification - Screen size: 90 inch diagonal panel"]],
            )
            make_pdf(
                pdf2,
                [["Stocked-75 Interactive Flat Panel Datasheet", "Display specification - Screen size: 75 inch diagonal panel"]],
            )
            with ui.use(CaptureUI()):
                add_datasheets("smartboard", [pdf1, pdf2], data_dir=data_paths.root)

            for name, sz in (("RefTarget-90", "90"), ("Stocked-75", "75")):
                (mock_dir / f"{name}.json").write_text(
                    json.dumps(
                        {
                            "model": name,
                            "brand": "Demo",
                            "configuration": "",
                            "rows": [
                                {"id": "SB-A01", "value": sz, "source": "p.1", "quote": f"Screen size: {sz} inch", "options": ""}
                            ],
                        }
                    ),
                    encoding="utf-8",
                )

            # Safeguard 4: multiple new PDFs with --reference-only and no --only is refused.
            with ui.use(CaptureUI()):
                with self.assertRaises(UserError) as ctx:
                    import_specs(
                        "smartboard",
                        profile="mock",
                        reference_only=True,
                        data_dir=data_paths.root,
                        mock_dir=mock_dir,
                    )
                self.assertIn("--only", str(ctx.exception))

            # Dry run with --reference-only writes nothing.
            with ui.use(CaptureUI()):
                dry = import_specs(
                    "smartboard",
                    profile="mock",
                    only="RefTarget-90",
                    reference_only=True,
                    dry_run=True,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(dry.imported, ())
            self.assertTrue(dry.rows_csv.is_file())
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                self.assertIsNone(repo_products.get_product(conn, cat.id, "RefTarget-90"))
            finally:
                conn.close()

            # Verify CLI `specs --reference-only --dry-run` flag parses and executes cleanly.
            with ui.use(CaptureUI()):
                rc_specs = cli_main(
                    [
                        "specs",
                        "--data-dir",
                        str(data_paths.root),
                        "--category",
                        "smartboard",
                        "--profile",
                        "mock",
                        "--only",
                        "RefTarget-90",
                        "--reference-only",
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc_specs, 0)

            # Real import with --only + --reference-only stores status='reference_only', then normal import stores 'stocked'.
            with ui.use(CaptureUI()):
                import_specs(
                    "smartboard",
                    profile="mock",
                    only="RefTarget-90",
                    reference_only=True,
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
                import_specs(
                    "smartboard",
                    profile="mock",
                    only="Stocked-75",
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )

            # CLI project-from-product + product-status smoke test.
            rc1 = cli_main(
                [
                    "project-from-product",
                    "--data-dir",
                    str(data_paths.root),
                    "--category",
                    "smartboard",
                    "RefTarget-90 equivalent",
                    "--model",
                    "RefTarget-90",
                    "--prepared-by",
                    "Tester",
                ]
            )
            self.assertEqual(rc1, 0)

            rc2 = cli_main(
                [
                    "product-status",
                    "--data-dir",
                    str(data_paths.root),
                    "--category",
                    "smartboard",
                    "RefTarget-90",
                    "stocked",
                ]
            )
            self.assertEqual(rc2, 0)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                p_ref = repo_products.get_product(conn, cat.id, "RefTarget-90")
                p_stk = repo_products.get_product(conn, cat.id, "Stocked-75")
                proj = repo_projects.get_project_by_name(conn, cat.id, "RefTarget-90 equivalent")
                assert p_ref is not None and p_stk is not None and proj is not None
                self.assertEqual(p_ref.status, "stocked")
                self.assertEqual(p_stk.status, "stocked")
                self.assertEqual(proj.source, "product")
                self.assertEqual(proj.reference_product_id, p_ref.id)
                ticks = repo_projects.get_project_ticks(conn, proj.id, cat.id)
                self.assertFalse(ticks[p_ref.id])
                self.assertTrue(ticks[p_stk.id])
            finally:
                conn.close()


class TestProductTargetStep2(unittest.TestCase):
    def test_baseline_exclusion_console_csv_and_stocked_target_staleness(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                cat, _attrs, p_target, p_alpha, p_beta, _p_empty = _seed_product_target_env(data_paths)

                # Even if a stocked product is picked as target AND ticked in project_products,
                # rank_project must exclude it from ranking, BEST AVAILABLE, Top N, and staleness.
                set_product_status("smartboard", "Target-75", "stocked", data_dir=data_paths.root)
                proj = create_product_target_project(
                    "smartboard", "Target Stocked Equivalent", "Target-75", data_dir=data_paths.root
                )
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_projects.set_project_ticks(
                            conn, proj.id, {p_target.id: True, p_alpha.id: True, p_beta.id: True}
                        )
                finally:
                    conn.close()

                # Refused if explicitly requested via --models.
                with self.assertRaises(UserError) as ctx:
                    rank_project(
                        "smartboard",
                        proj.name,
                        models="Target-75; Alpha-86",
                        data_dir=data_paths.root,
                    )
                self.assertIn("requested baseline", str(ctx.exception))

                cap.messages.clear()
                res = rank_project("smartboard", proj.name, top_n=2, data_dir=data_paths.root)
                self.assertEqual([r.model for r in res.ranked], ["Alpha-86", "Beta-65", "Empty-00"])
                self.assertEqual(res.ranked[2].status, "NO DATA")
                self.assertNotIn(p_target.id, [r.product_id for r in res.ranked])
                self.assertIsNotNone(res.baseline)
                assert res.baseline is not None
                self.assertEqual(res.baseline.model, "Target-75")
                self.assertEqual(res.baseline.brand, "TargetCo")
                self.assertGreater(len(res.baseline.values), 0)

                # Immediately after ranking, staleness must be False (ticked target didn't pollute snapshot).
                latest = get_latest_ranking("smartboard", proj.name, data_dir=data_paths.root)
                self.assertFalse(latest.staleness.is_stale)
                self.assertIsNotNone(latest.baseline)
                assert latest.baseline is not None
                self.assertEqual(latest.baseline.model, "Target-75")
                self.assertEqual([r.model for r in latest.rows], ["Alpha-86", "Beta-65", "Empty-00"])

                # Console output prints baseline row before rank 1 and warns about pending target spec SB-A01.
                console = "\n".join(cap.messages)
                self.assertIn(baseline_label("Target-75"), console)
                self.assertIn("WARNING: Requested product has 1 unreviewed spec row(s)", console)
                self.assertIn("SB-A01 Screen size", console)

                # Ranking CSV has baseline row first with blank rank, score, status, counts, and Top N.
                with res.ranking_csv.open(newline="", encoding="utf-8-sig") as fh:
                    csv_rows = list(csv.reader(fh))
                self.assertEqual(csv_rows[1][0], "")
                self.assertEqual(csv_rows[1][1], baseline_label("Target-75"))
                self.assertEqual(csv_rows[1][2], "TargetCo")
                self.assertEqual(csv_rows[1][3:13], [""] * 10)
                self.assertEqual(csv_rows[2][0], "1")
                self.assertEqual(csv_rows[2][1], "Alpha-86")

    def test_pending_target_gate_compliance_and_client_report_exports(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                cat, _attrs, _p_target, p_alpha, _p_beta, _p_empty = _seed_product_target_env(data_paths)

                # Add a distinctive datasheet quote on Alpha-86 so we can prove D48 hides it in client report.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        conn.execute(
                            "UPDATE spec_values SET quote = 'INTERNAL-DATASHEET-QUOTE' WHERE product_id = ? AND superseded_by IS NULL",
                            (p_alpha.id,),
                        )
                finally:
                    conn.close()

                proj = create_product_target_project(
                    "smartboard", "Target-75 equivalent", "Target-75", prepared_by="Sales A", data_dir=data_paths.root
                )
                set_project_target_priority = __import__(
                    "compliance_agent.services.projects", fromlist=["set_product_target_priority"]
                ).set_product_target_priority
                set_project_target_priority("smartboard", proj.name, "SB-D01", "Mandatory", data_dir=data_paths.root)
                set_project_override(
                    "smartboard",
                    proj.name,
                    "Beta-65",
                    "EQUIVALENT",
                    note="INTERNAL-OVERRIDE-SECRET",
                    attr_id="SB-D01",
                    data_dir=data_paths.root,
                )

                rank_project("smartboard", proj.name, top_n=2, data_dir=data_paths.root)

                # Internal compliance workbook shows baseline row, yellow pending-target banner,
                # and "Requested product" wording/source (including on priority-edited SB-D01).
                cap.messages.clear()
                comp_res = export_compliance_sheet("smartboard", proj.name, data_dir=data_paths.root)
                self.assertIn("WARNING:", "\n".join(cap.messages))
                wb_comp = openpyxl.load_workbook(comp_res.path, data_only=False)
                ws_rank = wb_comp["Ranking"]
                all_rank_texts = [
                    str(cell.value)
                    for row in ws_rank.iter_rows()
                    for cell in row
                    if cell.value is not None
                ]
                self.assertTrue(
                    any("pending spec row(s)" in txt for txt in all_rank_texts),
                    f"Expected pending-target warning banner in Ranking sheet: {all_rank_texts}",
                )
                # Find the table header row ("Rank") and assert baseline row is immediately below it.
                hdr_row = next(r for r in range(1, ws_rank.max_row + 1) if ws_rank.cell(r, 1).value == "Rank")
                self.assertIsNone(ws_rank.cell(hdr_row + 1, 1).value)
                self.assertEqual(ws_rank.cell(hdr_row + 1, 2).value, baseline_label("Target-75"))
                self.assertEqual(ws_rank.cell(hdr_row + 1, 3).value, "TargetCo")
                self.assertIsNone(ws_rank.cell(hdr_row + 1, 4).value)
                self.assertIsNone(ws_rank.cell(hdr_row + 1, 5).value)
                self.assertEqual(ws_rank.cell(hdr_row + 2, 1).value, 1)
                self.assertEqual(ws_rank.cell(hdr_row + 2, 2).value, "Alpha-86")

                ws_cc = wb_comp["Compliance"]
                d01_row = next(r for r in range(2, ws_cc.max_row + 1) if ws_cc.cell(r, 1).value == "SB-D01")
                self.assertEqual(ws_cc.cell(d01_row, 5).value, "Requested product")
                self.assertEqual(ws_cc.cell(d01_row, 6).value, "Mandatory")
                self.assertEqual(ws_cc.cell(d01_row, 7).value, "(Requested product)")

                # Client report blocks while Target-75 has pending SB-A01.
                with self.assertRaises(UserError) as ctx:
                    export_client_report("smartboard", proj.name, data_dir=data_paths.root)
                self.assertIn("SB-A01", str(ctx.exception))

                # --allow-unchecked exports with warning and does NOT advance stage to 'reported'.
                cap.messages.clear()
                allow_res = export_client_report(
                    "smartboard", proj.name, allow_unchecked=True, data_dir=data_paths.root
                )
                self.assertTrue(allow_res.path.is_file())
                self.assertIn("--allow-unchecked", "\n".join(cap.messages))
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    reloaded = repo_projects.get_project(conn, proj.id)
                    assert reloaded is not None
                    self.assertEqual(reloaded.stage, "ranked")
                finally:
                    conn.close()

                # Review Target-75's SB-A01 -> snapshot becomes stale -> re-rank -> client report succeeds cleanly.
                apply_spec_review_decisions(
                    "smartboard",
                    [SpecDecision(model="Target-75", attr_id="SB-A01", decision="OK")],
                    data_dir=data_paths.root,
                )
                self.assertTrue(get_latest_ranking("smartboard", proj.name, data_dir=data_paths.root).staleness.is_stale)
                rank_project("smartboard", proj.name, top_n=2, data_dir=data_paths.root)

                client_res = export_client_report("smartboard", proj.name, data_dir=data_paths.root)
                wb_cli = openpyxl.load_workbook(client_res.path, data_only=False)
                self.assertEqual(wb_cli.sheetnames, ["Summary", "Compliance", "How it was evaluated"])
                for sheet in wb_cli.sheetnames:
                    for row in wb_cli[sheet].iter_rows():
                        for cell in row:
                            self.assertNotEqual(cell.data_type, "f")

                ws_sum = wb_cli["Summary"]
                self.assertEqual(ws_sum["A3"].value, "Requested product")
                self.assertEqual(ws_sum["B3"].value, "Target-75")
                self.assertEqual(ws_sum["A4"].value, "Comparison basis")
                self.assertIn("closest matches", str(ws_sum["B4"].value).lower())

                ws_cli_c = wb_cli["Compliance"]
                d01_cli_row = next(r for r in range(2, ws_cli_c.max_row + 1) if ws_cli_c.cell(r, 1).value == "SB-D01")
                self.assertEqual(ws_cli_c.cell(d01_cli_row, 5).value, "(Requested product)")
                self.assertIn("requested product", str(wb_cli["How it was evaluated"]["B2"].value).lower())

                # D48: no quotes and no internal reviewer override notes in the client report.
                full_text = "\n".join(
                    str(cell.value)
                    for sheet in wb_cli.sheetnames
                    for row in wb_cli[sheet].iter_rows()
                    for cell in row
                    if cell.value is not None
                )
                self.assertNotIn("INTERNAL-DATASHEET-QUOTE", full_text)
                self.assertNotIn("INTERNAL-OVERRIDE-SECRET", full_text)

                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    reported_proj = repo_projects.get_project(conn, proj.id)
                    assert reported_proj is not None
                    self.assertEqual(reported_proj.stage, "reported")
                finally:
                    conn.close()

    def test_requirements_and_catalogue_exports_for_product_target(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                cat, attrs, _p_target, _p_alpha, _p_beta, _p_empty = _seed_product_target_env(data_paths)
                proj = create_product_target_project(
                    "smartboard", "Target-75 equivalent", "Target-75", prepared_by="Sales B", data_dir=data_paths.root
                )

                # Requirements export before any client edits: 6 stated non-MANUAL attributes.
                req_res = export_requirements_sheet("smartboard", proj.name, data_dir=data_paths.root)
                wb_req = openpyxl.load_workbook(req_res.path, data_only=False)
                ws_req = wb_req["Requirements"]
                self.assertEqual(ws_req["C7"].value, "Requested product: Target-75")
                exported_ids = [ws_req.cell(r, 2).value for r in range(10, ws_req.max_row + 1)]
                self.assertEqual(exported_ids, ["SB-A01", "SB-A02", "SB-A03", "SB-B01", "SB-C01", "SB-D01"])
                for r in range(10, ws_req.max_row + 1):
                    self.assertEqual(ws_req.cell(r, 10).value, "Requested product")

                # Add an explicit client value override on SB-A01 -> Source for SB-A01 becomes "Client".
                a01_db = next(a.id for a in attrs if a.attr_id == "SB-A01")
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_requirements.replace_project_requirements(
                            conn,
                            proj.id,
                            [
                                repo_requirements.RequirementInsert(
                                    attribute_id=a01_db,
                                    new_label="",
                                    check_type="MIN",
                                    value=86.0,
                                    value2=None,
                                    priority="Mandatory",
                                    client_wording="Client wants 86 inch minimum",
                                    confidence="High",
                                    check_note="",
                                )
                            ],
                        )
                finally:
                    conn.close()

                req_res2 = export_requirements_sheet("smartboard", proj.name, data_dir=data_paths.root)
                ws_req2 = openpyxl.load_workbook(req_res2.path, data_only=False)["Requirements"]
                self.assertEqual(ws_req2.cell(10, 5).value, 86)
                self.assertEqual(ws_req2.cell(10, 10).value, "Client")
                self.assertEqual(ws_req2.cell(11, 10).value, "Requested product")

                # Catalogue export includes Status column ("Stocked" vs "Reference only").
                cat_res = export_catalogue_sheet("smartboard", data_dir=data_paths.root)
                ws_prods = openpyxl.load_workbook(cat_res.path, data_only=False)["Products"]
                self.assertEqual(ws_prods.cell(1, 13).value, "Status")
                statuses = {
                    ws_prods.cell(r, 1).value: ws_prods.cell(r, 13).value
                    for r in range(2, ws_prods.max_row + 1)
                }
                self.assertEqual(statuses["Target-75"], "Reference only")
                self.assertEqual(statuses["Alpha-86"], "Stocked")

    def test_cr02_add_datasheet_inspection_and_cleanup_on_fail_or_stop(self) -> None:
        with temp_data_env() as (root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                _seed_product_target_env(data_paths)

                pdf = root / "Requested_Kit.pdf"
                make_pdf(
                    pdf,
                    [["Requested Kit Datasheet", "75 inch display", "16 GB RAM", "Android OS"]],
                )

                # Inspect before confirmation must not create datasheets/<slug>/ or copy the file.
                info = inspect_datasheet_addition("smartboard", pdf, data_dir=data_paths.root)
                self.assertFalse(info.already_in_catalogue)
                self.assertFalse(info.already_in_folder)
                self.assertEqual(info.skip_reason, "")
                self.assertFalse((data_paths.category_datasheets("smartboard") / pdf.name).exists())

                # Inspecting an already-imported model flags already_in_catalogue.
                existing_pdf = root / "Target-75.pdf"
                make_pdf(existing_pdf, [["Target-75"]])
                dup_info = inspect_datasheet_addition("smartboard", existing_pdf, data_dir=data_paths.root)
                self.assertTrue(dup_info.already_in_catalogue)

                # Stopped import (cancel before processing) cleans up the copied PDF.
                cancel_ui = CaptureUI(cancel_after=0)
                with ui.use(cancel_ui):
                    imp_stop = import_single_reference_datasheet(
                        "smartboard",
                        pdf,
                        profile="mock",
                        data_dir=data_paths.root,
                        mock_dir=root / "mock_replies",
                    )
                self.assertTrue(imp_stop.stopped)
                self.assertFalse((data_paths.category_datasheets("smartboard") / pdf.name).exists())
                self.assertEqual(list_datasheet_files("smartboard", data_dir=data_paths.root).new_files, ())

                # Failed import (missing mock reply -> ProviderError) also cleans up the copied PDF.
                empty_mock = root / "empty_mock"
                empty_mock.mkdir()
                imp_fail = import_single_reference_datasheet(
                    "smartboard",
                    pdf,
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=empty_mock,
                )
                self.assertTrue(imp_fail.failed)
                self.assertFalse((data_paths.category_datasheets("smartboard") / pdf.name).exists())
                self.assertEqual(list_datasheet_files("smartboard", data_dir=data_paths.root).new_files, ())

                # Successful import keeps the PDF and registers the product as reference_only.
                (empty_mock / "Requested_Kit.json").write_text(
                    json.dumps(
                        {
                            "model": "Requested_Kit",
                            "brand": "ReqCo",
                            "configuration": "",
                            "rows": [
                                {"id": "SB-A01", "value": "75 inch", "source": "p.1", "quote": "75 inch display", "options": ""},
                                {"id": "SB-A02", "value": "16 GB", "source": "p.1", "quote": "16 GB RAM", "options": ""},
                                {"id": "SB-A03", "value": "Not stated", "source": "", "quote": "", "options": ""},
                                {"id": "SB-B01", "value": "Not stated", "source": "", "quote": "", "options": ""},
                                {"id": "SB-C01", "value": "Not stated", "source": "", "quote": "", "options": ""},
                                {"id": "SB-D01", "value": "Android OS", "source": "p.1", "quote": "Android OS", "options": ""},
                                {"id": "SB-M01", "value": "Not stated", "source": "", "quote": "", "options": ""},
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                imp_ok = import_single_reference_datasheet(
                    "smartboard",
                    pdf,
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=empty_mock,
                )
                self.assertEqual(imp_ok.imported, ("Requested_Kit",))
                self.assertTrue((data_paths.category_datasheets("smartboard") / pdf.name).is_file())
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    added_prod = repo_products.get_product(conn, 1, "Requested_Kit")
                    assert added_prod is not None
                    self.assertEqual(added_prod.status, "reference_only")
                finally:
                    conn.close()

    def test_t03_unreadable_pdf_rejected_before_copy_and_cleanup_handles_windows_locks(self) -> None:
        from pathlib import Path
        from unittest.mock import patch
        from pypdf import PdfWriter
        from compliance_agent.services.import_specs import _unlink_if_exists
        from compliance_agent.services.review import add_datasheets

        with temp_data_env() as (root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                _seed_product_target_env(data_paths)

                ds_dir = data_paths.category_datasheets("smartboard")
                broken_pdf = root / "Broken_Kit.pdf"
                broken_pdf.write_bytes(b"not a pdf")

                locked_pdf = root / "Locked_Kit.pdf"
                writer = PdfWriter()
                writer.add_blank_page(200, 200)
                writer.encrypt("secret")
                with open(locked_pdf, "wb") as fh:
                    writer.write(fh)

                # Both inspect_datasheet_addition and add_datasheets reject bad PDFs before copying.
                for bad in (broken_pdf, locked_pdf):
                    info = inspect_datasheet_addition("smartboard", bad, data_dir=data_paths.root)
                    self.assertTrue(info.skip_reason)
                    add_res = add_datasheets("smartboard", [bad], data_dir=data_paths.root)
                    self.assertEqual(add_res.added, ())
                    self.assertEqual(len(add_res.skipped), 1)
                    self.assertFalse((ds_dir / bad.name).exists())

                    with self.assertRaises(UserError):
                        import_single_reference_datasheet(
                            "smartboard",
                            bad,
                            profile="mock",
                            data_dir=data_paths.root,
                            mock_dir=root / "mock_replies",
                        )
                    self.assertFalse((ds_dir / bad.name).exists())

                # Simulate an open file handle held inside a raised exception's frame (WinError 32).
                good_pdf = root / "Transient_Kit.pdf"
                make_pdf(good_pdf, [["Transient Kit", "75 inch display"]])

                def fail_while_holding_open(*_args, **_kwargs):
                    fh = open(ds_dir / "Transient_Kit.pdf", "rb")
                    try:
                        raise RuntimeError("boom during import")
                    except Exception as exc:
                        # Keep fh alive in this frame on purpose to exercise frame-clearing + GC.
                        _ = fh
                        raise exc

                with patch("compliance_agent.services.import_specs.import_specs", side_effect=fail_while_holding_open):
                    with self.assertRaises(RuntimeError):
                        import_single_reference_datasheet(
                            "smartboard",
                            good_pdf,
                            profile="mock",
                            data_dir=data_paths.root,
                            mock_dir=root / "mock_replies",
                        )
                self.assertFalse((ds_dir / "Transient_Kit.pdf").exists())

                # If unlink still fails permanently, a warning is reported instead of swallowed.
                warn_cap = CaptureUI()
                sample = root / "LockedCleanup.pdf"
                sample.write_bytes(b"%PDF-1.4")
                with ui.use(warn_cap):
                    with patch.object(Path, "unlink", side_effect=PermissionError(32, "in use")):
                        removed, err = _unlink_if_exists(sample)
                self.assertFalse(removed)
                self.assertIn("in use", err)

                with ui.use(warn_cap):
                    with patch(
                        "compliance_agent.services.import_specs._unlink_if_exists",
                        return_value=(False, "still locked"),
                    ):
                        import_single_reference_datasheet(
                            "smartboard",
                            good_pdf,
                            profile="mock",
                            data_dir=data_paths.root,
                            mock_dir=root / "empty_mock",
                        )
                self.assertIn("WARNING: could not remove unimported datasheet", warn_cap.output_text)
                self.assertIn("still locked", warn_cap.output_text)
                _unlink_if_exists(ds_dir / "Transient_Kit.pdf")

    def test_cr03_delete_refuses_target_and_reference_and_rank_refuses_deleted_target(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                _seed_product_target_env(data_paths)

                prod_proj = create_product_target_project(
                    "smartboard", "Target Project", "Target-75", data_dir=data_paths.root
                )
                typed_proj = create_typed_project(
                    "smartboard",
                    "Typed With Ref",
                    [TypedRequirementInput(attr_id="SB-A01", value="75", priority="Mandatory")],
                    data_dir=data_paths.root,
                )
                set_project_reference_product(
                    "smartboard", typed_proj.name, "Alpha-86", data_dir=data_paths.root
                )

                # Deleting Target-75 (target of product project) is refused and names the project.
                with self.assertRaises(UserError) as ctx_target:
                    delete_products("smartboard", ["Target-75"], data_dir=data_paths.root)
                self.assertIn("Target Project", str(ctx_target.exception))
                self.assertIn("target product", str(ctx_target.exception))

                # Deleting Alpha-86 (D23 reference of typed project) together with Beta-65 is refused atomically.
                with self.assertRaises(UserError) as ctx_ref:
                    delete_products("smartboard", ["Beta-65", "Alpha-86"], data_dir=data_paths.root)
                self.assertIn("Typed With Ref", str(ctx_ref.exception))
                self.assertIn("reference product", str(ctx_ref.exception))
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    self.assertIsNotNone(repo_products.get_product(conn, 1, "Beta-65"))
                    self.assertIsNotNone(repo_products.get_product(conn, 1, "Alpha-86"))
                    self.assertIsNotNone(repo_products.get_product(conn, 1, "Target-75"))
                finally:
                    conn.close()

                # Reassigning the product project's target allows deleting Target-75.
                set_project_reference_product(
                    "smartboard", prod_proj.name, "Beta-65", data_dir=data_paths.root
                )
                del_ok = delete_products("smartboard", ["Target-75"], data_dir=data_paths.root)
                self.assertEqual(del_ok.deleted, ("Target-75",))

                # If a target product is deleted directly in SQLite (simulating legacy/corrupted DB),
                # rank_project refuses with a clear UserError rather than reading deleted specs.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_products.soft_delete_product(conn, 1, "Beta-65")
                finally:
                    conn.close()

                with self.assertRaises(UserError) as ctx_rank:
                    rank_project("smartboard", prod_proj.name, data_dir=data_paths.root)
                self.assertIn("has been deleted", str(ctx_rank.exception))
                self.assertIn(prod_proj.name, str(ctx_rank.exception))

    def test_cr04_pending_target_count_includes_not_stated_everywhere(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                _seed_product_target_env(data_paths)

                # Mark Target-75's "Not stated" SB-E01 row as pending review (SB-A01 stated is already pending,
                # and SB-M01 MANUAL pending must stay excluded -> expected pending count = 2 everywhere).
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        tprod = repo_products.get_product(conn, 1, "Target-75")
                        assert tprod is not None
                        conn.execute(
                            "UPDATE spec_values SET review = 'pending', why = 'Confirm absence' "
                            "WHERE product_id = ? AND attribute_id = (SELECT id FROM attributes WHERE attr_id = 'SB-E01')",
                            (tprod.id,),
                        )
                finally:
                    conn.close()

                cap.messages.clear()
                proj = create_product_target_project(
                    "smartboard", "Unified Pending", "Target-75", data_dir=data_paths.root
                )
                self.assertIn("(2 target spec(s) are still pending review)", cap.output_text)

                pending_svc = list_pending_target_specs("smartboard", proj.name, data_dir=data_paths.root)
                self.assertEqual([p.attr_id for p in pending_svc], ["SB-A01", "SB-E01"])

                req_view = get_product_target_requirements("smartboard", proj.name, data_dir=data_paths.root)
                self.assertEqual([p.attr_id for p in req_view.pending_target_specs], ["SB-A01", "SB-E01"])

                rank_project("smartboard", proj.name, top_n=2, data_dir=data_paths.root)
                with self.assertRaises(UserError) as ctx_exp:
                    export_client_report("smartboard", proj.name, data_dir=data_paths.root)
                self.assertIn("2 unreviewed", str(ctx_exp.exception))
                self.assertIn("SB-A01", str(ctx_exp.exception))
                self.assertIn("SB-E01", str(ctx_exp.exception))

    def test_cr06_target_change_reticks_stocked_old_target_and_new_projects_do_not_inherit_target_untick(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                _cat, _attrs, p_ref, p_alpha, p_beta, p_empty = _seed_product_target_env(data_paths)

                # Start a product project targeting stocked Alpha-86 (so Alpha-86 is unticked, Beta-65 ticked).
                prod_proj = create_product_target_project(
                    "smartboard", "Stocked Target Proj", "Alpha-86", data_dir=data_paths.root
                )
                ticks1 = get_project_ticks("smartboard", prod_proj.name, data_dir=data_paths.root)
                self.assertFalse(ticks1[p_alpha.id])
                self.assertTrue(ticks1[p_beta.id])
                self.assertFalse(ticks1[p_ref.id])

                # Also untick Empty-00 manually so we verify genuine manual unticks STILL inherit.
                save_project_ticks(
                    "smartboard",
                    prod_proj.name,
                    {p_empty.id: False},
                    data_dir=data_paths.root,
                )

                # Creating a typed project right after the product project must NOT inherit Alpha-86's target untick,
                # while keeping Empty-00 unticked and Target-75 (reference_only) unticked.
                typed_proj = create_typed_project(
                    "smartboard",
                    "Typed Right After",
                    [TypedRequirementInput(attr_id="SB-A01", value="75", priority="Important")],
                    data_dir=data_paths.root,
                )
                ticks_typed = get_project_ticks("smartboard", typed_proj.name, data_dir=data_paths.root)
                self.assertTrue(ticks_typed[p_alpha.id])
                self.assertTrue(ticks_typed[p_beta.id])
                self.assertFalse(ticks_typed[p_empty.id])
                self.assertFalse(ticks_typed[p_ref.id])

                # Switching prod_proj target from stocked Alpha-86 -> stocked Beta-65 re-ticks Alpha-86 and unticks Beta-65.
                set_project_reference_product(
                    "smartboard", prod_proj.name, "Beta-65", data_dir=data_paths.root
                )
                ticks2 = get_project_ticks("smartboard", prod_proj.name, data_dir=data_paths.root)
                self.assertTrue(ticks2[p_alpha.id])
                self.assertFalse(ticks2[p_beta.id])

                # Switching from stocked Beta-65 -> reference_only Target-75 re-ticks Beta-65 and keeps Target-75 unticked.
                set_project_reference_product(
                    "smartboard", prod_proj.name, "Target-75", data_dir=data_paths.root
                )
                ticks3 = get_project_ticks("smartboard", prod_proj.name, data_dir=data_paths.root)
                self.assertTrue(ticks3[p_beta.id])
                self.assertFalse(ticks3[p_ref.id])

                # Switching away from reference_only Target-75 -> Alpha-86 keeps Target-75 unticked (still reference_only!).
                set_project_reference_product(
                    "smartboard", prod_proj.name, "Alpha-86", data_dir=data_paths.root
                )
                ticks4 = get_project_ticks("smartboard", prod_proj.name, data_dir=data_paths.root)
                self.assertFalse(ticks4[p_ref.id])
                self.assertFalse(ticks4[p_alpha.id])

    def test_cr10_bulk_set_and_reset_product_target_priorities(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                _cat, _attrs, _p_ref, p_alpha, _p_beta, _p_empty = _seed_product_target_env(data_paths)

                proj = create_product_target_project(
                    "smartboard", "Bulk Prio Proj", "Target-75", data_dir=data_paths.root
                )
                # Rank once and add an attribute-keyed override (SB-A01 default is Important).
                rank_project("smartboard", proj.name, top_n=2, data_dir=data_paths.root)
                set_project_override(
                    "smartboard",
                    proj.name,
                    "Alpha-86",
                    "EXCEEDS",
                    attr_id="SB-A01",
                    note="Keep override across bulk updates",
                    data_dir=data_paths.root,
                )

                # 1. Set all to Mandatory -> all 6 stated attributes become Mandatory, override preserved.
                changed_mand = set_all_product_target_priorities(
                    "smartboard", proj.name, "Mandatory", data_dir=data_paths.root
                )
                self.assertGreater(changed_mand, 0)
                view_mand = get_product_target_requirements("smartboard", proj.name, data_dir=data_paths.root)
                self.assertTrue(all(eff.priority == "Mandatory" for eff in view_mand.effective))

                # Snapshot is now stale; re-ranking works and preserves the migrated req:<id> override.
                self.assertTrue(get_latest_ranking("smartboard", proj.name, data_dir=data_paths.root).staleness.is_stale)
                ranked_mand = rank_project("smartboard", proj.name, top_n=2, data_dir=data_paths.root)
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    ovs = repo_ranking.list_overrides(conn, proj.id)
                    self.assertEqual(len(ovs), 1)
                    self.assertTrue(ovs[0].target_key.startswith("req:"))
                finally:
                    conn.close()
                alpha_row = next(r for r in ranked_mand.ranked if r.product_id == p_alpha.id)
                self.assertTrue(any(c.overridden and c.outcome == "EXCEEDS" for c in alpha_row.cells))

                # 2. Set all to Important -> removes blank rows whose Library default is Important.
                changed_imp = set_all_product_target_priorities(
                    "smartboard", proj.name, "Important", data_dir=data_paths.root
                )
                self.assertGreater(changed_imp, 0)
                view_imp = get_product_target_requirements("smartboard", proj.name, data_dir=data_paths.root)
                self.assertTrue(all(eff.priority == "Important" for eff in view_imp.effective))
                # Attributes with Library default == 'Important' (SB-A01, SB-A02) no longer keep blank rows.
                explicit_codes = {r.attr_id for r in view_imp.explicit_requirements}
                self.assertNotIn("SB-A01", explicit_codes)
                self.assertNotIn("SB-A02", explicit_codes)
                self.assertIn("SB-B01", explicit_codes)

                # 3. Reset all to Library default -> no blank rows remain, defaults restored, override back on attr:<id>.
                reset_cnt = reset_all_product_target_priorities(
                    "smartboard", proj.name, data_dir=data_paths.root
                )
                self.assertGreater(reset_cnt, 0)
                view_reset = get_product_target_requirements("smartboard", proj.name, data_dir=data_paths.root)
                self.assertEqual(view_reset.explicit_requirements, ())
                by_code = {e.display_id: e.priority for e in view_reset.effective}
                self.assertEqual(by_code["SB-A01"], "Important")
                self.assertEqual(by_code["SB-B01"], "Mandatory")
                self.assertEqual(by_code["SB-D01"], "Optional")
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    ovs_after = repo_ranking.list_overrides(conn, proj.id)
                    self.assertEqual(len(ovs_after), 1)
                    self.assertTrue(ovs_after[0].target_key.startswith("attr:"))
                finally:
                    conn.close()

                # Refuses non-product projects with UserError.
                typed_proj = create_typed_project(
                    "smartboard",
                    "Typed No Bulk",
                    [TypedRequirementInput(attr_id="SB-A01", value="75", priority="Important")],
                    data_dir=data_paths.root,
                )
                with self.assertRaises(UserError):
                    set_all_product_target_priorities(
                        "smartboard", typed_proj.name, "Mandatory", data_dir=data_paths.root
                    )


if __name__ == "__main__":
    unittest.main()
