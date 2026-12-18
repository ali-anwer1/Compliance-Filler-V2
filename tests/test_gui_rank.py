"""Non-Tk tests for Step 7.7 Rank model helpers, overrides/scoring validation, and export gates."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.db import (
    repo_categories,
    repo_library,
    repo_products,
    repo_projects,
    repo_requirements,
    repo_specs,
)
from compliance_agent.db.repo_requirements import RequirementInsert
from compliance_agent.domain import (
    AttributeDraft,
    Override,
    RankCellResult,
    RankRow,
    RankRun,
    ScoringSettings,
    StalenessInfo,
)
from compliance_agent.gui import model
from compliance_agent.gui.model import rank as rank_model
from compliance_agent.scoring.rules import DEFAULT_SCORES, DEFAULT_WEIGHTS
from compliance_agent.services.export import export_client_report, export_compliance_sheet
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.rank import (
    LatestRanking,
    clear_project_override,
    get_latest_ranking,
    get_project_scoring,
    list_project_overrides,
    rank_project,
    set_project_override,
    set_project_scoring,
)
from compliance_agent.ui import UserError
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import HAS_TKINTER, CaptureUI, temp_data_env


class TestGuiRank(unittest.TestCase):
    def test_architectural_invariants_and_imports(self) -> None:
        # gui/model/rank.py must contain zero tkinter imports.
        assert rank_model.__file__ is not None
        model_src = Path(rank_model.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", model_src)
        self.assertNotIn("from tkinter", model_src)

        # screens/rank.py and gui/dialogs.py never import sqlite3/db.
        gui_root = Path(rank_model.__file__).resolve().parents[1]
        for path in (gui_root / "dialogs.py", gui_root / "screens" / "rank.py"):
            src = path.read_text(encoding="utf-8")
            self.assertNotIn("import sqlite3", src)
            self.assertNotIn("from compliance_agent import db", src)
            self.assertNotIn("compliance_agent.db", src)

        # W-03: RankScreen.rank never passes ticked_models as a manual --models subset.
        rank_screen_src = (gui_root / "screens" / "rank.py").read_text(encoding="utf-8")
        self.assertIn("models=None", rank_screen_src)
        self.assertNotIn("models=models", rank_screen_src)

        # STEPS marks "rank" as built (None).
        step_entry = next(s for s in model.STEPS if s[0] == "rank")
        self.assertIsNone(step_entry[2])

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_rank_screen_and_dialogs_import_cleanly(self) -> None:
        import compliance_agent.gui.dialogs as dialogs_mod  # noqa: F401
        import compliance_agent.gui.screens.rank as rank_screen  # noqa: F401

        self.assertIn("compliance_agent.gui.dialogs", sys.modules)
        self.assertIn("compliance_agent.gui.screens.rank", sys.modules)
        self.assertTrue(hasattr(rank_screen, "RankScreen"))

    def test_rank_model_formatting_why_overrides_scoring_and_gates(self) -> None:
        self.assertEqual(model.status_kind("FULLY COMPLIANT"), model.GOOD)
        self.assertEqual(model.status_kind("BEST AVAILABLE (misses 1 Mandatory)"), model.WARN)
        self.assertEqual(model.status_kind("PARTIAL – check misses"), model.FAIL)
        self.assertEqual(model.score_text(0.875), "87.5 %")
        self.assertEqual(model.score_text(0.25, provisional=True), "25.0 %*")
        self.assertEqual(model.score_text(None), "")
        self.assertEqual(model.score_bar(0.5, width=10), "█████░░░░░")

        run = RankRun(
            id=7,
            project_id=1,
            ran_at="2026-12-01T10:00:00",
            rank_order="Mandatory first",
            top_n=2,
            settings_json=json.dumps(
                {"provisional_product_ids": [12], "ranking_csv": "D:/Data/logs/rank/ranking.csv"}
            ),
        )
        self.assertEqual(model.parse_rank_settings_meta(run)["ranking_csv"], "D:/Data/logs/rank/ranking.csv")
        self.assertEqual(model.parse_rank_settings_meta(RankRun(1, 1, "", "Mandatory first", 5, "{bad")), {})

        cells = (
            RankCellResult(7, 11, "req:1", 1, 1, "SB-A01", "Screen size", "MIN", "inch", "Client", "75", 75.0, None, "Mandatory", 10, "65", "FAILS", False, "65 < 75", 10),
            RankCellResult(7, 11, "req:2", 2, 2, "SB-B01", "Wi-Fi", "YESNO", "", "Client", "Yes", None, None, "Important", None, "", "NOT STATED", False, "Not stated", 20),
            RankCellResult(7, 11, "req:3", 3, 3, "SB-C01", "Mount", "MANUAL", "", "Client", "VESA", None, None, "Optional", 11, "Included", "REVIEW", True, "Override CLARIFY", 30),
            RankCellResult(7, 12, "req:1", 1, 1, "SB-A01", "Screen size", "MIN", "inch", "Client", "75", 75.0, None, "Mandatory", 12, "See manual", "REVIEW", False, "Check manual", 10),
        )
        rows = (
            RankRow(7, 11, "Alpha-65", "Alpha", 1, 0.45, "BEST AVAILABLE", 1, 0, 1, 1, 1, 2),
            RankRow(7, 12, "Beta-75", "Beta", 2, 0.25, "REVIEW – all rows REVIEW", 0, 0, 0, 0, 1, 0),
        )
        latest = LatestRanking(
            rank_run=run,
            rows=rows,
            cells=cells,
            staleness=StalenessInfo(is_stale=True, reasons=("overrides changed",)),
        )
        ovs = (Override(1, 11, "req:3", 3, None, "EQUIVALENT", "Confirmed bracket compatible", "2026-12-01T10:01:00"),)

        details = model.build_ranked_details(latest, ovs)
        self.assertEqual(len(details), 2)
        d0, d1 = details[0], details[1]
        self.assertEqual(d0["slot"], "Top 2")
        self.assertFalse(d0["provisional"])
        self.assertTrue(d1["provisional"])

        t0 = model.rank_row(d0)
        t1 = model.rank_row(d1)
        self.assertEqual(t0["star"], "★")
        self.assertEqual(t0["score"], "45.0 %")
        self.assertEqual(t1["score"], "25.0 %*")

        why0 = model.why_text(d0)
        self.assertIn("Mandatory requirements missed (1):", why0)
        self.assertIn("Screen size", why0)
        self.assertIn("Not stated in the datasheet (1)", why0)
        self.assertIn("2 spec row(s) not reviewed yet", why0)
        self.assertIn("Active reviewer overrides (1):", why0)
        self.assertIn("Confirmed bracket compatible", why0)

        ns = model.not_stated_list(d0, "Room Tender")
        self.assertIn("Alpha-65 – values not stated in the datasheet (for Room Tender):", ns)
        self.assertIn("- Wi-Fi", ns)

        notes = model.rank_notes(latest, 2, 4, has_provisional=True)
        self.assertTrue(any("2 of 4 product(s) ticked" in n for n in notes))
        self.assertTrue(any("Provisional score" in n for n in notes))
        self.assertIn("overrides changed", model.stale_banner_text(latest.staleness))
        self.assertIn("SB-A01: CHECK: confirm", model.open_checks_banner_text(["SB-A01: CHECK: confirm"]))

        # Overrides table & validation
        ov_rows = model.override_cell_rows(d0["cells"], ovs)
        self.assertEqual(ov_rows[2]["override"], "EQUIVALENT")
        self.assertEqual(model.validate_override_input("EQUIVALENT"), [])
        self.assertTrue(model.validate_override_input("BOGUS"))

        # Scoring validation & diffs
        parsed, probs = model.validate_scoring_inputs(
            {k: str(v) for k, v in DEFAULT_SCORES.items()},
            {k: str(v) for k, v in DEFAULT_WEIGHTS.items()},
        )
        self.assertEqual(probs, [])
        parsed["EQUIVALENT"] = 0.85
        self.assertEqual(
            model.scoring_diffs(ScoringSettings(dict(DEFAULT_SCORES), dict(DEFAULT_WEIGHTS)), parsed),
            [("EQUIVALENT", 0.85)],
        )
        _bad, bad_probs = model.validate_scoring_inputs(
            {**{k: str(v) for k, v in DEFAULT_SCORES.items()}, "MEETS": "1.5"},
            {**{k: str(v) for k, v in DEFAULT_WEIGHTS.items()}, "Optional": "-1"},
        )
        self.assertEqual(len(bad_probs), 2)

        # Client export gate (open CHECK, stale, and listed unreviewed specs).
        has_chk, stale_flag, gate_msg = model.client_export_gate(latest, ["SB-A01: CHECK: verify"])
        self.assertTrue(has_chk)
        self.assertTrue(stale_flag)
        self.assertIn("open CHECK requirement", gate_msg)
        self.assertIn("unreviewed spec values", gate_msg)
        self.assertIn("Alpha-65", gate_msg)
        self.assertIn("out of date", gate_msg)

        unrev_only = LatestRanking(run, rows, cells, StalenessInfo(False, ()))
        has_unrev, stale_flag2, gate_msg2 = model.client_export_gate(unrev_only, [])
        self.assertTrue(has_unrev)
        self.assertFalse(stale_flag2)
        self.assertIn("Alpha-65: 2 unreviewed spec rows", gate_msg2)

        clean_rows = (
            RankRow(7, 11, "Alpha-65", "Alpha", 1, 0.45, "BEST AVAILABLE", 1, 0, 1, 1, 1, 0),
            RankRow(7, 12, "Beta-75", "Beta", 2, 0.25, "REVIEW – all rows REVIEW", 0, 0, 0, 0, 1, 0),
        )
        clean_latest = LatestRanking(run, clean_rows, cells, StalenessInfo(False, ()))
        self.assertEqual(model.client_export_gate(clean_latest, []), (False, False, ""))

        # BB-01: NO DATA product in Top N triggers client_export_gate and FAIL status kind.
        self.assertEqual(model.status_kind("NO DATA"), model.FAIL)
        no_data_rows = (
            RankRow(7, 11, "Alpha-65", "Alpha", 1, 0.9, "FULLY COMPLIANT", 0, 0, 0, 0, 0, 0),
            RankRow(7, 12, "Blank-00", "Blank", 2, None, "NO DATA", 0, 1, 0, 1, 0, 0),
        )
        no_data_latest = LatestRanking(run, no_data_rows, cells, StalenessInfo(False, ()))
        has_nd, stale_nd, gate_nd = model.client_export_gate(no_data_latest, [])
        self.assertTrue(has_nd)
        self.assertFalse(stale_nd)
        self.assertIn("Blank-00", gate_nd)
        self.assertIn("NO DATA", gate_nd)

    def test_rank_overrides_scoring_staleness_and_export_gates_flow(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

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
                            AttributeDraft("SB-A01", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 10),
                        ],
                    )
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                    p1 = repo_products.create_product(conn, category_id=cat.id, model="Alpha-75", brand="Alpha")
                    p2 = repo_products.create_product(conn, category_id=cat.id, model="Beta-65", brand="Beta")
                    attr_map = {a.attr_id: a.id for a in attrs}
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p1.id,
                        rows=[ValidatedSpecRow("Alpha-75", "SB-A01", 75, "75", 75.0, None, None, 1, "p.1", 1, "75 inch", "", "ok", [])],
                        attr_id_to_db=attr_map,
                        datasheet_id=None,
                        run_id=None,
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p2.id,
                        rows=[ValidatedSpecRow("Beta-65", "SB-A01", 65, "65", 65.0, None, None, 1, "p.1", 1, "65 inch", "", "ok", [])],
                        attr_id_to_db=attr_map,
                        datasheet_id=None,
                        run_id=None,
                    )
                    proj = repo_projects.create_project(
                        conn,
                        category_id=cat.id,
                        name="Tender One",
                        source="pdf",
                        document_name="Tender One",
                        library_version=1,
                    )
                    repo_requirements.replace_project_requirements(
                        conn,
                        proj.id,
                        [
                            RequirementInsert(
                                attribute_id=attrs[0].id,
                                new_label="",
                                value=70,
                                value2=None,
                                check_type="MIN",
                                priority="Mandatory",
                                client_wording="At least 70 inch",
                                confidence="Low",
                                check_note="CHECK: confirm unit",
                            )
                        ],
                    )
            finally:
                conn.close()

            # Initial ranking succeeds and creates CSV + RankRun.
            with ui.use(CaptureUI()):
                res1 = rank_project(
                    "smartboard",
                    "Tender One",
                    top_n=2,
                    order="Mandatory first",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual([d.model for d in res1.ranked], ["Alpha-75", "Beta-65"])
            self.assertTrue(res1.ranking_csv.is_file())

            # B-14 blocks client report while CHECK row is open; allow_unchecked overrides it.
            with self.assertRaises(UserError):
                with ui.use(CaptureUI()):
                    export_client_report(
                        "smartboard",
                        "Tender One",
                        out=root / "blocked.xlsx",
                        data_dir=data_paths.root,
                        location_file=location_file,
                    )
            with ui.use(CaptureUI()):
                uncheck_exp = export_client_report(
                    "smartboard",
                    "Tender One",
                    out=root / "unchecked_ok.xlsx",
                    allow_unchecked=True,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(uncheck_exp.path.is_file())

            # Apply an override and verify staleness triggers cleanly.
            ov = set_project_override(
                "smartboard",
                "Tender One",
                "Beta-65",
                "EQUIVALENT",
                note="Internal note for sales only",
                attr_id="SB-A01",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(ov.result, "EQUIVALENT")
            latest_stale = get_latest_ranking(
                "smartboard",
                "Tender One",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertTrue(latest_stale.staleness.is_stale)

            # Scoring update & re-rank refreshes staleness.
            set_project_scoring(
                "smartboard",
                "Tender One",
                "EQUIVALENT",
                0.8,
                data_dir=data_paths.root,
                location_file=location_file,
            )
            scoring = get_project_scoring(
                "smartboard",
                "Tender One",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertAlmostEqual(scoring.scores["EQUIVALENT"], 0.8)

            with ui.use(CaptureUI()):
                res2 = rank_project(
                    "smartboard",
                    "Tender One",
                    top_n=2,
                    order="Score first",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertAlmostEqual(res2.ranked[1].score or 0.0, 0.8)

            latest_fresh = get_latest_ranking(
                "smartboard",
                "Tender One",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertFalse(latest_fresh.staleness.is_stale)
            self.assertEqual(
                len(list_project_overrides("smartboard", "Tender One", data_dir=data_paths.root, location_file=location_file)),
                1,
            )

            # Clear override & export internal compliance workbook.
            self.assertTrue(
                clear_project_override(
                    "smartboard",
                    "Tender One",
                    "Beta-65",
                    attr_id="SB-A01",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            )
            with ui.use(CaptureUI()):
                comp = export_compliance_sheet(
                    "smartboard",
                    "Tender One",
                    out=root / "compliance.xlsx",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(comp.path.is_file())

    def test_ee06_ranking_flushes_pending_ticks_and_uses_ticked_models(self) -> None:
        from compliance_agent.domain import RANK_ORDERS
        from compliance_agent.gui.screens.rank import RankScreen
        from compliance_agent.services.projects import save_project_ticks

        with temp_data_env() as (root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, save_location_file=False, location_file=location_file)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [AttributeDraft("SB-A01", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 10)],
                    )
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                    p1 = repo_products.create_product(conn, category_id=cat.id, model="Alpha-75", brand="Alpha")
                    p2 = repo_products.create_product(conn, category_id=cat.id, model="Beta-65", brand="Beta")
                    attr_map = {a.attr_id: a.id for a in attrs}
                    repo_specs.insert_spec_values(
                        conn, product_id=p1.id,
                        rows=[ValidatedSpecRow("Alpha-75", "SB-A01", 75, "75", 75.0, None, None, 1, "p.1", 1, "75 inch", "", "ok", [])],
                        attr_id_to_db=attr_map, datasheet_id=None, run_id=None,
                    )
                    repo_specs.insert_spec_values(
                        conn, product_id=p2.id,
                        rows=[ValidatedSpecRow("Beta-65", "SB-A01", 65, "65", 65.0, None, None, 1, "p.1", 1, "65 inch", "", "ok", [])],
                        attr_id_to_db=attr_map, datasheet_id=None, run_id=None,
                    )
                    proj = repo_projects.create_project(
                        conn, category_id=cat.id, name="Tender Ticks", source="typed",
                        document_name="Tender Ticks", library_version=1,
                    )
                    repo_requirements.replace_project_requirements(
                        conn, proj.id,
                        [
                            RequirementInsert(
                                attribute_id=attrs[0].id,
                                new_label="",
                                value=70,
                                value2=None,
                                check_type="MIN",
                                priority="Mandatory",
                                client_wording="At least 70 inch",
                                confidence="High",
                                check_note="",
                            )
                        ],
                    )
            finally:
                conn.close()

            # DB initially has ONLY Alpha-75 ticked; Beta-65 is unticked in DB.
            save_project_ticks("smartboard", "Tender Ticks", {p1.id: True, p2.id: False}, data_dir=data_paths.root, location_file=location_file)

            # Simulate user having ticked Beta-65 (and unticked Alpha-75) whose async _save_ticks hasn't run yet.
            pending_ticks = {p1.id: False, p2.id: True}

            class _FakeVar:
                def __init__(self, v):
                    self._v = v
                def get(self):
                    return self._v

            class _StubApp:
                def __init__(self):
                    self.category = "smartboard"
                    self.project = {"name": "Tender Ticks", "category_slug": "smartboard", "stage": "checked"}
                    self.paths = data_paths
                    self.location_file = location_file
                    self.state = {"prepared_by": ""}
                    self._pending = {("smartboard", "Tender Ticks"): (dict(pending_ticks), ["Beta-65"])}
                    self.logs = []
                def active_projects(self, _c):
                    return [self.project]
                def pending_ticks_for(self, cat_slug, proj_name):
                    return self._pending.get((cat_slug, proj_name))
                def clear_pending_ticks(self, cat_slug, proj_name, expected):
                    cur = self._pending.get((cat_slug, proj_name))
                    if cur and cur[0] == expected:
                        self._pending.pop((cat_slug, proj_name), None)
                def info(self, msg):
                    self.logs.append(msg)
                def log(self, msg, **_kw):
                    self.logs.append(msg)
                def refresh_status(self):
                    pass
                def run_task(self, _label, fn, done):
                    with ui.use(CaptureUI()):
                        res = fn(None)
                    done(res)

            fake_app = _StubApp()
            scr = object.__new__(RankScreen)
            scr.app = fake_app
            scr.ticked_models = ["Alpha-75"]  # Stale loaded list before pending_ticks flush!
            scr.top_var = _FakeVar("5")
            scr.order_var = _FakeVar(RANK_ORDERS[0])
            scr.refresh = lambda: None

            scr.rank()

            latest = get_latest_ranking("smartboard", "Tender Ticks", data_dir=data_paths.root, location_file=location_file)
            self.assertEqual([r.model for r in latest.rows], ["Beta-65"])


if __name__ == "__main__":
    unittest.main()
