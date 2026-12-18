"""Phase 4 unit and integration tests for ranking, overrides, scoring settings, and staleness."""

from __future__ import annotations

import csv
import json
import unittest
from unittest.mock import patch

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
from compliance_agent.domain import (
    AttributeDraft,
    CheckFix,
    SpecDecision,
    TypedRequirementInput,
)
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.projects import (
    apply_project_check_fixes,
    create_typed_project,
    set_project_reference_product,
    update_typed_project,
)
from compliance_agent.services.rank import (
    clear_project_override,
    get_latest_ranking,
    rank_project,
    set_project_override,
    set_project_scoring,
)
from compliance_agent.ui import UserError
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import CaptureUI, temp_data_env


def _seed_ranking_env(data_paths):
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
                        name="Weight",
                        unit="kg",
                        check_type="MAX",
                        default_priority="Optional",
                        look_for="Weight",
                        keywords="weight",
                        exclude="",
                        mapping="",
                        sort_order=20,
                    ),
                    AttributeDraft(
                        attr_id="SB-A03",
                        section="Display",
                        name="Operating temperature",
                        unit="C",
                        check_type="RANGE",
                        default_priority="Optional",
                        look_for="Temp",
                        keywords="temp",
                        exclude="",
                        mapping="",
                        sort_order=30,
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
                        sort_order=40,
                    ),
                    AttributeDraft(
                        attr_id="SB-C01",
                        section="Connectivity",
                        name="Wi-Fi",
                        unit="",
                        check_type="YESNO",
                        default_priority="Important",
                        look_for="Built-in Wi-Fi",
                        keywords="wifi",
                        exclude="",
                        mapping="",
                        sort_order=50,
                    ),
                    AttributeDraft(
                        attr_id="SB-D01",
                        section="Software",
                        name="Operating system",
                        unit="",
                        check_type="CONTAINS",
                        default_priority="Mandatory",
                        look_for="Supported OS",
                        keywords="os",
                        exclude="",
                        mapping="",
                        sort_order=60,
                    ),
                ],
            )
            repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)

            p_alpha = repo_products.create_product(conn, category_id=cat.id, model="Alpha 100", brand="Acme")
            p_beta = repo_products.create_product(conn, category_id=cat.id, model="Beta 200", brand="BetaCo")
            p_ref = repo_products.create_product(conn, category_id=cat.id, model="Ref 50", brand="RefCo")

            def add_specs(prod_id: int, model: str, rows: list[tuple[str, object, float | None, float | None, int | None, int, str]]) -> None:
                validated = [
                    ValidatedSpecRow(
                        model=model,
                        attr_id=aid,
                        value=val,
                        value_text=str(val),
                        num=n1,
                        num2=n2,
                        yes_no=yn,
                        stated=stated,
                        source="p.1",
                        page=1,
                        quote=f"{aid}: {val}" if stated else "",
                        options="",
                        review=rev,
                    )
                    for aid, val, n1, n2, yn, stated, rev in rows
                ]
                repo_specs.insert_spec_values(
                    conn,
                    product_id=prod_id,
                    attr_id_to_db={a.attr_id: a.id for a in attrs},
                    rows=validated,
                    datasheet_id=None,
                    run_id=None,
                )

            add_specs(
                p_alpha.id,
                "Alpha 100",
                [
                    ("SB-A01", "86", 86.0, None, None, 1, "auto"),
                    ("SB-A02", "40", 40.0, None, None, 1, "ok"),
                    ("SB-A03", "25", 25.0, None, None, 1, "auto"),
                    ("SB-B01", "90 to 264", 90.0, 264.0, None, 1, "auto"),
                    ("SB-C01", "Yes", None, None, 1, 1, "auto"),
                    ("SB-D01", "Windows 11", None, None, None, 1, "auto"),
                ],
            )
            add_specs(
                p_beta.id,
                "Beta 200",
                [
                    ("SB-A01", "65", 65.0, None, None, 1, "auto"),
                    ("SB-A02", "35", 35.0, None, None, 1, "auto"),
                    ("SB-A03", "50", 50.0, None, None, 1, "auto"),
                    ("SB-B01", "110 to 240", 110.0, 240.0, None, 1, "auto"),
                    ("SB-C01", "Not stated", None, None, None, 0, "auto"),
                    ("SB-D01", "Android 14", None, None, None, 1, "auto"),
                ],
            )
            add_specs(
                p_ref.id,
                "Ref 50",
                [
                    ("SB-A01", "75", 75.0, None, None, 1, "auto"),
                    ("SB-A02", "42", 42.0, None, None, 1, "auto"),
                    ("SB-A03", "20", 20.0, None, None, 1, "auto"),
                    ("SB-B01", "100 to 240", 100.0, 240.0, None, 1, "auto"),
                    ("SB-C01", "No", None, None, 0, 1, "auto"),
                    ("SB-D01", "Windows 10", None, None, None, 1, "pending"),
                ],
            )
            return cat, attrs, p_alpha, p_beta, p_ref
    finally:
        conn.close()


class TestRankingServices(unittest.TestCase):
    def test_rank_project_reasons_overrides_csv_cli_and_staleness(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                cat, _attrs, p_alpha, p_beta, p_ref = _seed_ranking_env(data_paths)

                proj = create_typed_project(
                    "smartboard",
                    "Board Tender",
                    [
                        TypedRequirementInput(attr_id="SB-A01", value="75", priority="Mandatory"),
                        TypedRequirementInput(attr_id="SB-A03", value="0", value2="40", priority="Optional"),
                        TypedRequirementInput(attr_id="SB-B01", value="100", value2="240", priority="Mandatory"),
                        TypedRequirementInput(attr_id="SB-D01", value="Windows", priority="Mandatory"),
                    ],
                    data_dir=data_paths.root,
                )
                # Untick Ref 50 so only Alpha 100 and Beta 200 are compared initially.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_projects.set_project_ticks(
                            conn, proj.id, {p_alpha.id: True, p_beta.id: True, p_ref.id: False}
                        )
                finally:
                    conn.close()

                res1 = rank_project("smartboard", "Board Tender", top_n=3, data_dir=data_paths.root)
                self.assertIsNotNone(res1.rank_run)
                self.assertEqual(res1.project.stage, "ranked")
                self.assertEqual([r.model for r in res1.ranked], ["Alpha 100", "Beta 200"])
                self.assertEqual(res1.ranked[0].status, "FULLY COMPLIANT")
                self.assertEqual(res1.ranked[1].mand_fails, 2)
                self.assertEqual(res1.ranked[1].status, "PARTIAL – MISSES 2 MANDATORY")
                self.assertTrue(res1.ranking_csv.is_file())
                with open(res1.ranking_csv, newline="", encoding="utf-8-sig") as fh:
                    csv_rows = list(csv.DictReader(fh))
                self.assertEqual([r["Model"] for r in csv_rows], ["Alpha 100", "Beta 200"])

                # Snapshot is fresh immediately after ranking.
                snap1 = get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root)
                self.assertFalse(snap1.staleness.is_stale)
                alpha_cells = {c.display_id: c for c in snap1.cells if c.product_id == p_alpha.id}
                self.assertIn("→ EXCEEDS", alpha_cells["SB-A01"].reason)
                self.assertIn("within", alpha_cells["SB-A03"].reason)
                self.assertIn("covers", alpha_cells["SB-B01"].reason)
                self.assertIn("includes", alpha_cells["SB-D01"].reason)

                # 1. Spec supersede makes snapshot stale.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        repo_specs.apply_spec_decisions(
                            conn,
                            cat.id,
                            [SpecDecision(model="Beta 200", attr_id="SB-A01", decision="Fix", value="75")],
                        )
                finally:
                    conn.close()
                stale_specs = get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness
                self.assertTrue(stale_specs.is_stale)
                self.assertIn("product specs were updated or reviewed", stale_specs.reasons)

                # Re-rank to refresh snapshot.
                rank_project("smartboard", "Board Tender", data_dir=data_paths.root)
                self.assertFalse(get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness.is_stale)

                # 2. Override on Beta 200 SB-D01 (EQUIVALENT) makes snapshot stale, then re-rank applies it cleanly.
                set_project_override(
                    "smartboard",
                    "Board Tender",
                    "Beta 200",
                    "EQUIVALENT",
                    note="Android app suite approved",
                    attr_id="SB-D01",
                    data_dir=data_paths.root,
                )
                self.assertTrue(get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness.is_stale)
                res_ov = rank_project("smartboard", "Board Tender", data_dir=data_paths.root)
                beta_row = next(r for r in res_ov.ranked if r.model == "Beta 200")
                beta_d01 = next(c for c in beta_row.cells if c.display_id == "SB-D01")
                self.assertEqual(beta_d01.outcome, "EQUIVALENT")
                self.assertTrue(beta_d01.overridden)
                self.assertIn("Override by reviewer: EQUIVALENT", beta_d01.reason)

                # Clear override and customize project scoring weight.
                self.assertTrue(
                    clear_project_override(
                        "smartboard", "Board Tender", "Beta 200", attr_id="SB-D01", data_dir=data_paths.root
                    )
                )
                set_project_scoring("smartboard", "Board Tender", "Mandatory", 5.0, data_dir=data_paths.root)
                self.assertTrue(get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness.is_stale)

                # 3. Updating typed requirements after ranking succeeds (no FK failure) and marks snapshot stale.
                update_typed_project(
                    "smartboard",
                    "Board Tender",
                    [
                        TypedRequirementInput(attr_id="SB-A01", value="75", priority="Mandatory"),
                        TypedRequirementInput(attr_id="SB-B01", value="100", value2="240", priority="Mandatory"),
                    ],
                    data_dir=data_paths.root,
                )
                stale_req = get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness
                self.assertTrue(stale_req.is_stale)
                self.assertIn("requirements changed", stale_req.reasons)
                # Historical snapshot cells remain intact even for the removed requirement!
                snap_old = get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root)
                self.assertTrue(any(c.display_id == "SB-A03" and c.requirement_id is None for c in snap_old.cells))

                # 4. Dry-run with --models and CLI `rank`.
                dry = rank_project(
                    "smartboard",
                    "Board Tender",
                    models="Alpha 100; Ref 50",
                    order="Score first",
                    dry_run=True,
                    data_dir=data_paths.root,
                )
                self.assertIsNone(dry.rank_run)
                self.assertEqual(len(dry.ranked), 2)
                self.assertEqual(dry.ranked[1].status, "UNREVIEWED SPECS (1)")

                rc = cli_main(
                    [
                        "rank",
                        "--data-dir",
                        str(data_paths.root),
                        "--category",
                        "smartboard",
                        "Board Tender",
                        "--top",
                        "2",
                        "--order",
                        "Score first",
                    ]
                )
                self.assertEqual(rc, 0)

    def test_reference_only_project_and_reference_attribute_overrides(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                cat, _attrs, p_alpha, _p_beta, p_ref = _seed_ranking_env(data_paths)

                # Create a project with no client requirements initially by mapping or inserting a project
                # with only reference_product_id (simulating no_requirements = true, D23).
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        proj = repo_projects.create_project(
                            conn,
                            category_id=cat.id,
                            name="Ref Only Project",
                            source="pdf",
                            document_name="ref_only",
                            reference_product_id=p_ref.id,
                            stage="checked",
                        )
                        repo_projects.init_project_ticks(conn, proj.id, cat.id)
                finally:
                    conn.close()

                res = rank_project(
                    "smartboard",
                    "Ref Only Project",
                    models="Alpha 100; Beta 200",
                    data_dir=data_paths.root,
                )
                # Reference Ref 50 has SB-C01 = No, while Alpha 100 has Yes -> EXCEEDS (Reference rule)!
                alpha_row = next(r for r in res.ranked if r.model == "Alpha 100")
                alpha_c01 = next(c for c in alpha_row.cells if c.display_id == "SB-C01")
                self.assertEqual(alpha_c01.req_source, "Reference")
                self.assertEqual(alpha_c01.outcome, "EXCEEDS")
                self.assertIn("(Reference)", alpha_c01.reason)

                # Override a Reference-derived attribute by attr_id ('SB-A03' on Beta 200).
                set_project_override(
                    "smartboard",
                    "Ref Only Project",
                    "Beta 200",
                    "EQUIVALENT",
                    note="Temp range verified with vendor",
                    attr_id="SB-A03",
                    data_dir=data_paths.root,
                )
                res2 = rank_project(
                    "smartboard",
                    "Ref Only Project",
                    models="Alpha 100; Beta 200",
                    data_dir=data_paths.root,
                )
                beta_row = next(r for r in res2.ranked if r.model == "Beta 200")
                beta_a03 = next(c for c in beta_row.cells if c.display_id == "SB-A03")
                self.assertEqual(beta_a03.outcome, "EQUIVALENT")
                self.assertTrue(beta_a03.overridden)

                # Changing reference product marks snapshot stale.
                set_project_reference_product(
                    "smartboard", "Ref Only Project", p_alpha.model, data_dir=data_paths.root
                )
                self.assertTrue(
                    get_latest_ranking("smartboard", "Ref Only Project", data_dir=data_paths.root).staleness.is_stale
                )

    def test_w03_ticked_subset_tracks_tick_changes_while_explicit_models_stays_subset(self) -> None:
        from compliance_agent.services.projects import save_project_ticks

        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                _cat, _attrs, p_alpha, p_beta, p_ref = _seed_ranking_env(data_paths)
                create_typed_project(
                    "smartboard",
                    "Board Tender",
                    [TypedRequirementInput(attr_id="SB-A01", value="75", priority="Mandatory")],
                    data_dir=data_paths.root,
                )

                # Untick one product (Ref 50), leaving Alpha 100 and Beta 200 ticked.
                save_project_ticks(
                    "smartboard",
                    "Board Tender",
                    {p_alpha.id: True, p_beta.id: True, p_ref.id: False},
                    data_dir=data_paths.root,
                )
                res = rank_project("smartboard", "Board Tender", data_dir=data_paths.root)
                self.assertEqual([r.model for r in res.ranked], ["Alpha 100", "Beta 200"])
                meta = json.loads(res.rank_run.settings_json)
                self.assertFalse(meta.get("explicit_models"))
                self.assertFalse(
                    get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness.is_stale
                )

                # Switching ticks later (tick Ref 50, untick Beta 200) marks the ranking stale.
                save_project_ticks(
                    "smartboard",
                    "Board Tender",
                    {p_alpha.id: True, p_beta.id: False, p_ref.id: True},
                    data_dir=data_paths.root,
                )
                stale = get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness
                self.assertTrue(stale.is_stale)
                self.assertIn("selected products changed", stale.reasons)

                # Explicit CLI --models run still stays a manual subset unaffected by tick changes.
                res_cli = rank_project(
                    "smartboard",
                    "Board Tender",
                    models="Alpha 100; Beta 200",
                    data_dir=data_paths.root,
                )
                self.assertTrue(json.loads(res_cli.rank_run.settings_json).get("explicit_models"))
                save_project_ticks(
                    "smartboard",
                    "Board Tender",
                    {p_alpha.id: True, p_beta.id: True, p_ref.id: True},
                    data_dir=data_paths.root,
                )
                self.assertFalse(
                    get_latest_ranking("smartboard", "Board Tender", data_dir=data_paths.root).staleness.is_stale
                )
                # Invalid --top rejected.
                with self.assertRaises(UserError):
                    rank_project("smartboard", "Ref Only Project", top_n=11, data_dir=data_paths.root)

    def test_w06_contains_word_boundaries_and_negation(self) -> None:
        from compliance_agent.scoring.rules import evaluate_raw_rule

        # Positive whole-word / model-token matches still return MEETS.
        for prod, req in (
            ("Windows 11 Pro + Android 13", "Android"),
            ("Supports 802.11a/b/g/n", "802.11a"),
            ("Built-in Wi-Fi 6E", "Wi-Fi"),
            ("LCD LED backlight", "LED"),
            ("Aspect ratio 16:9 / 4:3 supported", "4:3"),
        ):
            self.assertEqual(evaluate_raw_rule("CONTAINS", prod, req, None, "Client"), "MEETS", msg=(prod, req))

        # Substring inside another word/token or negated phrase returns REVIEW.
        for prod, req in (
            ("No Android", "Android"),
            ("Wi-Fi not included", "Wi-Fi"),
            ("Non-LED", "LED"),
            ("OLED", "LED"),
            ("802.11ac", "802.11a"),
            ("16:9 only, 4:3 not supported", "4:3"),
            ("Does not support Miracast", "Miracast"),
            ("Without Bluetooth", "Bluetooth"),
        ):
            self.assertEqual(evaluate_raw_rule("CONTAINS", prod, req, None, "Client"), "REVIEW", msg=(prod, req))

    def test_rank_with_new_order_and_top_is_not_immediately_stale(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                _seed_ranking_env(data_paths)
                create_typed_project(
                    "smartboard",
                    "Order Test",
                    [TypedRequirementInput("SB-A01", 75, None, "Mandatory")],
                    data_dir=data_paths.root,
                )
                res = rank_project(
                    "smartboard",
                    "Order Test",
                    order="Score first",
                    top_n=2,
                    data_dir=data_paths.root,
                )
                self.assertIsNotNone(res.staleness)
                assert res.staleness is not None
                self.assertFalse(res.staleness.is_stale, f"Unexpected stale reasons: {res.staleness.reasons}")

                from compliance_agent.services.export import export_client_report

                rep = export_client_report(
                    "smartboard", "Order Test", allow_unchecked=True, data_dir=data_paths.root
                )
                self.assertTrue(rep.path.is_file())
                self.assertFalse(rep.stale)

    def test_provisional_score_marked_in_rank_csv_and_both_exports(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                cat, attrs, _p_alpha, _p_beta, _p_ref = _seed_ranking_env(data_paths)
                by_code = {a.attr_id: a for a in attrs}
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        p_rev = repo_products.create_product(
                            conn, category_id=cat.id, model="ReviewOnly-1", brand="Rev"
                        )
                        repo_specs.insert_spec_values(
                            conn,
                            product_id=p_rev.id,
                            datasheet_id=None,
                            run_id=None,
                            attr_id_to_db={"SB-A01": by_code["SB-A01"].id},
                            rows=[
                                ValidatedSpecRow(
                                    model="ReviewOnly-1",
                                    attr_id="SB-A01",
                                    value="Large panel",
                                    value_text="Large panel",
                                    num=None,
                                    num2=None,
                                    yes_no=None,
                                    stated=1,
                                    source="p.1",
                                    page=1,
                                    quote="Large panel",
                                    options="",
                                    review="ok",
                                )
                            ],
                        )
                finally:
                    conn.close()

                create_typed_project(
                    "smartboard",
                    "Prov Test",
                    [TypedRequirementInput("SB-A01", 75, None, "Mandatory")],
                    data_dir=data_paths.root,
                )

                rank_cap = CaptureUI()
                with ui.use(rank_cap):
                    res = rank_project(
                        "smartboard",
                        "Prov Test",
                        models="Alpha 100; ReviewOnly-1",
                        data_dir=data_paths.root,
                    )

                self.assertEqual([r.model for r in res.ranked], ["Alpha 100", "ReviewOnly-1"])
                self.assertIn("25.0%*", rank_cap.output_text)
                self.assertIn("Provisional score", rank_cap.output_text)

                with res.ranking_csv.open(encoding="utf-8-sig", newline="") as fh:
                    rows = list(csv.DictReader(fh))
                by_m = {r["Model"]: r for r in rows}
                self.assertIn("all REVIEW", by_m["ReviewOnly-1"]["Provisional score"])
                self.assertEqual(by_m["Alpha 100"]["Provisional score"], "")

                from compliance_agent.services.export import export_client_report, export_compliance_sheet
                import openpyxl

                rep = export_client_report("smartboard", "Prov Test", data_dir=data_paths.root)
                comp = export_compliance_sheet("smartboard", "Prov Test", data_dir=data_paths.root)

                wb_rep = openpyxl.load_workbook(rep.path, data_only=False)
                ws_sum = wb_rep["Summary"]
                self.assertEqual(ws_sum.cell(11, 4).number_format, '0.0%"*"')
                sum_text = "\n".join(str(v) for row in ws_sum.iter_rows(values_only=True) for v in row if v is not None)
                self.assertIn("Provisional score", sum_text)

                wb_comp = openpyxl.load_workbook(comp.path, data_only=False)
                ws_rank = wb_comp["Ranking"]
                hdr_row = next(r for r in range(1, ws_rank.max_row + 1) if ws_rank.cell(r, 1).value == "Rank")
                self.assertEqual(ws_rank.cell(hdr_row + 2, 4).number_format, '0.0%"*"')
                rank_text = "\n".join(str(v) for row in ws_rank.iter_rows(values_only=True) for v in row if v is not None)
                self.assertIn("Provisional score", rank_text)

    def test_failed_rank_db_write_leaves_no_ranking_csv(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
                _seed_ranking_env(data_paths)
                create_typed_project(
                    "smartboard",
                    "Locked DB Test",
                    [TypedRequirementInput("SB-A01", 75, None, "Mandatory")],
                    data_dir=data_paths.root,
                )

                with patch(
                    "compliance_agent.services.rank.repo_ranking.save_rank_run",
                    side_effect=UserError("The database is in use by another window or command – try again."),
                ):
                    with self.assertRaises(UserError):
                        rank_project("smartboard", "Locked DB Test", data_dir=data_paths.root)

                self.assertIsNone(get_latest_ranking("smartboard", "Locked DB Test", data_dir=data_paths.root).rank_run)
                rank_log_dir = data_paths.logs / "rank"
                csv_files = list(rank_log_dir.rglob("*.csv")) if rank_log_dir.exists() else []
                self.assertEqual(csv_files, [])

                res = rank_project("smartboard", "Locked DB Test", data_dir=data_paths.root)
                self.assertIsNotNone(res.rank_run)
                assert res.rank_run is not None
                self.assertTrue(res.ranking_csv.is_file())
                self.assertEqual(json.loads(res.rank_run.settings_json)["ranking_csv"], str(res.ranking_csv))

    def test_x08_contains_not_yet_supported_optional_and_android_no_google(self) -> None:
        from compliance_agent.scoring.rules import evaluate_raw_rule

        for prod in (
            "Android not yet supported",
            "Android is not yet supported",
            "Android optional",
            "Optional Android",
            "Android (optional)",
            "Android (not yet supported)",
            "Android - optional",
            "Android: optional",
        ):
            self.assertEqual(evaluate_raw_rule("CONTAINS", prod, "Android", None, "Client"), "REVIEW", msg=prod)

        self.assertEqual(
            evaluate_raw_rule("CONTAINS", "Android 13, no Google services", "Android", None, "Client"),
            "MEETS",
        )

    def test_y02_contains_version_before_optional_or_unsupported_bracket(self) -> None:
        from compliance_agent.scoring.rules import evaluate_raw_rule

        for prod, req in (
            ("Android 13 (optional)", "Android"),
            ("Android 13 (not supported)", "Android"),
            ("Android 13.1 (not yet supported)", "Android"),
            ("Windows 11 Pro (optional)", "Windows"),
        ):
            self.assertEqual(evaluate_raw_rule("CONTAINS", prod, req, None, "Client"), "REVIEW", msg=prod)

        for prod, req in (
            ("Android 13 (no GMS)", "Android"),
            ("IPS (not OLED)", "IPS"),
            ("Android 13, optional OPS PC", "Android"),
        ):
            self.assertEqual(evaluate_raw_rule("CONTAINS", prod, req, None, "Client"), "MEETS", msg=prod)

    def test_bb01_no_data_product_ranks_last_and_blocks_client_report(self) -> None:
        from compliance_agent.services.export import export_client_report

        with temp_data_env() as (root, data_paths, _loc):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, save_location_file=False)
            cat, attrs, p_alpha, p_beta, p_ref = _seed_ranking_env(data_paths)
            cat_id = cat.id
            attr_map = {a.attr_id: a.id for a in attrs}
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    p_blank = repo_products.create_product(conn, category_id=cat_id, model="Blank-00", brand="Blank")
                    p_partial = repo_products.create_product(conn, category_id=cat_id, model="Partial-55", brand="Part")
                    p_fail = repo_products.create_product(conn, category_id=cat_id, model="Fail-50", brand="Fail")

                    def _insert(pid: int, model: str, rows: list[tuple[str, object, str, float | None, int]]) -> None:
                        repo_specs.insert_spec_values(
                            conn,
                            product_id=pid,
                            attr_id_to_db=attr_map,
                            datasheet_id=None,
                            run_id=None,
                            rows=[
                                ValidatedSpecRow(model, aid, val, txt, num, None, None, stated, "p.1", 1, txt, "", "ok", [])
                                for aid, val, txt, num, stated in rows
                            ],
                        )

                    # Blank-00 has no stated value for any scored requirement (even if an unscored attr were stated).
                    _insert(
                        p_blank.id,
                        "Blank-00",
                        [
                            ("SB-A01", "Not stated", "Not stated", None, 0),
                            ("SB-A02", "Not stated", "Not stated", None, 0),
                        ],
                    )
                    # Partial-55 has one stated value and one Not stated.
                    _insert(
                        p_partial.id,
                        "Partial-55",
                        [
                            ("SB-A01", 80, "80", 80.0, 1),
                            ("SB-A02", "Not stated", "Not stated", None, 0),
                        ],
                    )
                    # Fail-50 fails the Mandatory requirement (0.0 score) -> must still outrank Blank-00!
                    _insert(
                        p_fail.id,
                        "Fail-50",
                        [
                            ("SB-A01", 50, "50", 50.0, 1),
                            ("SB-A02", 80, "80", 80.0, 1),
                        ],
                    )
                    proj = repo_projects.create_project(
                        conn,
                        category_id=cat_id,
                        name="BB01 Tender",
                        source="typed",
                        stage="checked",
                        library_version=1,
                    )
                    repo_requirements.replace_project_requirements(
                        conn,
                        proj.id,
                        [
                            repo_requirements.RequirementInsert(
                                attribute_id=attr_map["SB-A01"],
                                new_label="",
                                check_type="MIN",
                                value=75,
                                value2=None,
                                priority="Mandatory",
                                client_wording="At least 75 inch",
                                confidence="High",
                                check_note="Checked",
                                checked_at="2026-12-16T00:00:00",
                            ),
                            repo_requirements.RequirementInsert(
                                attribute_id=attr_map["SB-A02"],
                                new_label="",
                                check_type="MAX",
                                value=50,
                                value2=None,
                                priority="Optional",
                                client_wording="At most 50 kg",
                                confidence="High",
                                check_note="Checked",
                                checked_at="2026-12-16T00:00:00",
                            ),
                        ],
                    )
                    repo_projects.init_project_ticks(conn, proj.id, cat_id, unticked_product_ids=[p_alpha.id, p_beta.id, p_ref.id])
            finally:
                conn.close()

            for order in ("Mandatory first", "Score first"):
                with self.subTest(order=order):
                    with ui.use(CaptureUI()):
                        res = rank_project(
                            "smartboard",
                            "BB01 Tender",
                            top_n=3,
                            order=order,
                            data_dir=data_paths.root,
                        )
                    self.assertEqual([d.model for d in res.ranked], ["Partial-55", "Fail-50", "Blank-00"])
                    by_model = {d.model: d for d in res.ranked}
                    self.assertEqual(by_model["Blank-00"].status, "NO DATA")
                    self.assertIsNone(by_model["Blank-00"].score)
                    self.assertEqual(by_model["Partial-55"].status, "FULLY COMPLIANT")
                    self.assertEqual(by_model["Fail-50"].status, "PARTIAL – MISSES 1 MANDATORY")

            # Also verify a NO DATA product (mand_fails=0) does not steal BEST AVAILABLE from real products.
            with ui.use(CaptureUI()):
                res_best = rank_project(
                    "smartboard",
                    "BB01 Tender",
                    models="Fail-50; Blank-00",
                    top_n=2,
                    data_dir=data_paths.root,
                )
            self.assertEqual([d.model for d in res_best.ranked], ["Fail-50", "Blank-00"])
            self.assertEqual(res_best.ranked[0].status, "BEST AVAILABLE – MISSES 1 MANDATORY")
            self.assertEqual(res_best.ranked[1].status, "NO DATA")

            with self.assertRaises(UserError) as ctx:
                with ui.use(CaptureUI()):
                    export_client_report(
                        "smartboard",
                        "BB01 Tender",
                        out=root / "blocked_no_data.xlsx",
                        data_dir=data_paths.root,
                    )
            self.assertIn("NO DATA", str(ctx.exception))

            with ui.use(CaptureUI()):
                exp_ok = export_client_report(
                    "smartboard",
                    "BB01 Tender",
                    out=root / "allowed_no_data.xlsx",
                    allow_unchecked=True,
                    data_dir=data_paths.root,
                )
            self.assertTrue(exp_ok.path.is_file())

    def test_bb06_contains_post_term_negatives(self) -> None:
        from compliance_agent.scoring.rules import _evaluate_contains

        for negated in (
            "Android = No",
            "Android: No",
            "Android ✗",
            "Android not certified",
            "Android (sold separately)",
            "Android support ended",
        ):
            self.assertEqual(_evaluate_contains(negated, "Android"), "REVIEW", msg=negated)

        self.assertEqual(_evaluate_contains("Android 13 (no GMS)", "Android 13"), "MEETS")
        self.assertEqual(_evaluate_contains("IPS (not OLED)", "IPS"), "MEETS")

    def test_aa05_contains_optional_parenthetical_variants(self) -> None:
        from compliance_agent.scoring.rules import _evaluate_contains

        self.assertEqual(_evaluate_contains("Windows 11 IoT (optional)", "Windows 11"), "REVIEW")
        self.assertEqual(_evaluate_contains("Android 13.0 OS (optional)", "Android 13"), "REVIEW")
        self.assertEqual(_evaluate_contains("Android™ 13 (optional)", "Android 13"), "REVIEW")
        # Trademark symbol alone when supported still meets.
        self.assertEqual(_evaluate_contains("Android™ 13", "Android 13"), "MEETS")
        # Positive controls stay MEETS.
        self.assertEqual(_evaluate_contains("Android 13 (no GMS)", "Android 13"), "MEETS")
        self.assertEqual(_evaluate_contains("IPS (not OLED)", "IPS"), "MEETS")
        self.assertEqual(_evaluate_contains("Android 13, optional OPS PC", "Android 13"), "MEETS")

    def test_bb07_contains_lists_unicode_hyphens_and_not_only(self) -> None:
        from compliance_agent.scoring.rules import _evaluate_contains

        # Order-independent lists split on comma, slash, and semicolon; every item required.
        self.assertEqual(_evaluate_contains("FCC/CE/NCC", "CE, FCC"), "MEETS")
        self.assertEqual(_evaluate_contains("FCC, CE, NCC", "CE/FCC"), "MEETS")
        self.assertEqual(_evaluate_contains("NCC; FCC; CE", "CE; FCC"), "MEETS")
        self.assertEqual(_evaluate_contains("FCC/CE/NCC", "CE, FCC, UL"), "REVIEW")

        # Non-breaking and other Unicode hyphens match ASCII "-".
        self.assertEqual(_evaluate_contains("Wi\u2011Fi 6 and RS\u2013232", "Wi-Fi 6"), "MEETS")
        self.assertEqual(_evaluate_contains("Wi-Fi 6", "Wi\u2011Fi 6"), "MEETS")

        # "not only X but also Y" is positive, not a negative.
        self.assertEqual(_evaluate_contains("Supports not only Android but also Windows", "Android"), "MEETS")
        self.assertEqual(_evaluate_contains("Supports not only Android but also Windows", "Windows"), "MEETS")

        # Do not split terms like "802.11a/b/g" into single letters.
        self.assertEqual(_evaluate_contains("Supports 802.11a/b/g/n", "802.11a/b/g"), "MEETS")
        self.assertEqual(_evaluate_contains("Supports 802.11a only", "802.11a/b/g"), "REVIEW")
        self.assertEqual(_evaluate_contains("802.11a, band B, g-sensor", "802.11a/b/g"), "REVIEW")


if __name__ == "__main__":
    unittest.main()
