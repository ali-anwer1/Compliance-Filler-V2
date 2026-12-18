"""Non-Tk tests for Step 7.6 Review screen pure-Python models and 3-tab service flows."""

from __future__ import annotations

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
    UNSET,
    Attribute,
    AttributeDraft,
    CheckFix,
    PendingSpecItem,
    Requirement,
    SpecDecision,
)
from compliance_agent.gui import model
from compliance_agent.gui.model import review as review_model
from compliance_agent.services.export import export_library_sheet
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.library import (
    LibraryCheckResult,
    add_library_attribute,
    check_library,
    edit_library_attribute,
    list_library_attributes,
    mark_library_rows,
    retire_library_attribute,
    set_library_review_state,
)
from compliance_agent.services.projects import (
    apply_project_check_fixes,
    get_project_requirements,
    list_open_check_items,
    set_project_reference_product,
)
from compliance_agent.services.review import apply_spec_review_decisions, list_pending_reviews
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import HAS_TKINTER, CaptureUI, make_pdf, temp_data_env


def _sample_attr(
    attr_id: str = "SB-A01",
    *,
    name: str = "Screen size",
    unit: str = "inch",
    check_type: str = "MIN",
    default_priority: str = "Important",
    keywords: str = "screen",
    flag: str = "",
    suggested_fix: str = "",
    fix_state: str = "",
) -> Attribute:
    return Attribute(
        id=1,
        category_id=1,
        attr_id=attr_id,
        section="A Display",
        name=name,
        unit=unit,
        check_type=check_type,
        default_priority=default_priority,
        look_for="Diagonal size",
        keywords=keywords,
        exclude="",
        mapping="",
        sort_order=10,
        added_in=1,
        retired_in=None,
        flag=flag,
        suggested_fix=suggested_fix,
        fix_state=fix_state,
        evidence="datasheet: 75 inch",
    )


class TestGuiReview(unittest.TestCase):
    def test_architectural_invariants_and_imports(self) -> None:
        # gui/model/review.py must contain zero tkinter imports.
        assert review_model.__file__ is not None
        model_src = Path(review_model.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", model_src)
        self.assertNotIn("from tkinter", model_src)

        # Review screens and dialogs never import sqlite3/db.
        gui_root = Path(review_model.__file__).resolve().parents[1]
        for path in (
            gui_root / "dialogs.py",
            gui_root / "screens" / "review.py",
            gui_root / "screens" / "review_specs.py",
            gui_root / "screens" / "review_client.py",
            gui_root / "screens" / "review_library.py",
        ):
            src = path.read_text(encoding="utf-8")
            self.assertNotIn("import sqlite3", src)
            self.assertNotIn("from compliance_agent import db", src)
            self.assertNotIn("compliance_agent.db", src)

        # Both Review and Library sidebar items are now marked built.
        steps_map = {k: built for k, _lbl, built in model.STEPS}
        self.assertIsNone(steps_map["review"])
        self.assertIsNone(steps_map["library"])

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_review_screens_and_dialogs_import_cleanly(self) -> None:
        import compliance_agent.gui.dialogs as dialogs_mod  # noqa: F401
        import compliance_agent.gui.screens.review as review_mod  # noqa: F401
        import compliance_agent.gui.screens.review_client as client_mod  # noqa: F401
        import compliance_agent.gui.screens.review_library as lib_mod  # noqa: F401
        import compliance_agent.gui.screens.review_specs as specs_mod  # noqa: F401

        for mod_name in (
            "compliance_agent.gui.dialogs",
            "compliance_agent.gui.screens.review",
            "compliance_agent.gui.screens.review_specs",
            "compliance_agent.gui.screens.review_client",
            "compliance_agent.gui.screens.review_library",
        ):
            self.assertIn(mod_name, sys.modules)

    def test_specs_review_model_helpers(self) -> None:
        self.assertEqual(
            model.split_list("a; b (x; y); c"),
            ["a", "b (x; y)", "c"],
        )
        self.assertEqual(
            model.reason_group("wrong attribute? the quote has none of the keywords (a; b)"),
            "wrong attribute? the quote has none of the keywords",
        )
        self.assertEqual(model.reason_group("verifier: mismatch - says 65"), "verifier")

        item1 = PendingSpecItem(
            spec_value_id=101,
            product_id=10,
            model="Alpha-75",
            attribute_id=1,
            attr_id="SB-A01",
            attr_name="Screen size",
            check_type="MIN",
            unit="inch",
            value_text="75",
            source="p.1",
            page=1,
            quote="Display size 75",
            why="exclude hit (box); quote check – check value",
        )
        item2 = PendingSpecItem(
            spec_value_id=102,
            product_id=11,
            model="Beta-65",
            attribute_id=2,
            attr_id="SB-B01",
            attr_name="Wi-Fi",
            check_type="YESNO",
            unit="",
            value_text="Yes",
            source="p.2",
            page=2,
            quote="Wireless LAN",
            why="wrong attribute? missing keyword (wifi)",
        )
        rows = [model.pending_spec_row(item1), model.pending_spec_row(item2)]
        groups = model.spec_groups(rows)
        self.assertEqual(len(groups), 2)

        decisions: dict = {}
        trow1 = model.spec_table_row(rows[0], None)
        self.assertEqual(trow1["id"], "101")
        self.assertEqual(trow1["value"], "75 inch")
        self.assertFalse(model.spec_changed(trow1))

        # Typing a new value via form/inline automatically chooses Fix.
        title, note, fields = model.spec_form(rows[0], None)
        self.assertIn("Alpha-75", title)
        self.assertIn("Display size 75", note)
        self.assertEqual(len(fields), 2)

        model.spec_form_result(rows[0], {"new_value": "85"}, decisions)
        self.assertEqual(decisions[model.spec_key(rows[0])], {"decision": "Fix", "value": "85"})
        model.set_spec_decision(decisions, rows[1], "Not stated")

        group_rows = model.spec_group_rows(groups, decisions)
        self.assertEqual(group_rows[0]["count"], 2)
        self.assertEqual(group_rows[0]["decided"], 2)

        built, problems = model.spec_decisions(rows, decisions)
        self.assertEqual(problems, [])
        self.assertEqual(
            built,
            [
                SpecDecision("Alpha-75", "SB-A01", "Fix", "85"),
                SpecDecision("Beta-65", "SB-B01", "Not stated"),
            ],
        )

        # Invalid Fix value for numeric check produces a validation problem.
        model.set_spec_decision(decisions, rows[0], "Fix", "big")
        _b2, bad_probs = model.spec_decisions(rows, decisions)
        self.assertTrue(bad_probs)

    def test_client_check_model_helpers(self) -> None:
        self.assertEqual(
            model.split_check_note("CHECK: low confidence; missing unit | check PDF p.3"),
            (["low confidence", "missing unit"], "check PDF p.3"),
        )
        attrs = [
            _sample_attr("SB-A01", name="Screen size", unit="inch", check_type="MIN"),
            _sample_attr("SB-A02", name="Operating temperature", unit="C", check_type="RANGE"),
        ]
        choices = model.library_choices(attrs)
        examples = model.examples_from_spec_values({"SB-A01": ["75", "86"], "SB-A02": ["0 to 40"]})

        req = Requirement(
            id=55,
            project_id=1,
            attribute_id=1,
            attr_id="SB-A01",
            attr_name="Screen size",
            check_type="MIN",
            unit="inch",
            new_label="",
            value_text="75",
            num=75.0,
            num2=None,
            yes_no=None,
            priority="Mandatory",
            client_wording="Minimum 75-inch diagonal display",
            confidence="Low",
            check_note="CHECK: confirm unit | quoted 75",
            checked_at=None,
            updated_at="2026-12-01T09:00:00",
            sort_order=10,
        )
        r = model.check_req_row(req)
        self.assertEqual(r["req_id"], 55)
        self.assertEqual(r["flags"], ["confirm unit"])
        self.assertEqual(r["note"], "quoted 75")

        edits: dict[int, dict] = {}
        trow = model.check_table_row(r, None, choices)
        self.assertEqual(trow["id"], "55")
        self.assertFalse(trow["_tick"])

        title, note, _fields = model.check_form(r, None, choices, examples)
        self.assertIn("SB-A01", title)
        self.assertIn("quoted 75", note)

        # Remapping to SB-A02 + setting range bounds marks done=True and emits CheckFix.
        target_label = next(c.label for c in choices if c.attr_id == "SB-A02")
        model.check_form_result(
            r,
            {"value": "10", "value2": "40", "new_id": target_label, "priority": "Important"},
            edits,
            choices,
        )
        self.assertTrue(model.check_changed(r, edits[55]))
        trow2 = model.check_table_row(r, edits[55], choices)
        self.assertIn("SB-A01 → SB-A02", trow2["attr"])
        self.assertEqual(trow2["rule"], "between")
        self.assertTrue(trow2["_tick"])

        fixes = model.check_fixes([r], edits)
        self.assertEqual(
            fixes,
            [CheckFix(requirement_id=55, value="10", value2="40", priority="Important", new_attr_id="SB-A02")],
        )

        # Confirming as-is leaves value/value2 as UNSET (so existing value isn't cleared).
        edits.clear()
        model.check_form_result(r, {}, edits, choices)
        fixes_keep = model.check_fixes([r], edits)
        self.assertEqual(len(fixes_keep), 1)
        self.assertIs(fixes_keep[0].value, UNSET)
        self.assertIs(fixes_keep[0].value2, UNSET)
        self.assertIsNone(fixes_keep[0].priority)
        self.assertIsNone(fixes_keep[0].new_attr_id)

    def test_library_review_model_helpers(self) -> None:
        a1 = _sample_attr(
            "SB-A01",
            keywords="screen",
            flag="CHECK: keywords missing datasheet term",
            suggested_fix="Keywords → screen; panel",
        )
        a2 = _sample_attr(
            "SB-A02",
            name="Weight",
            unit="kg",
            check_type="MAX",
            flag="CHECK: ambiguous keyword",
            fix_state="keep",
        )
        a3 = _sample_attr("SB-A03", name="Ports", unit="", flag="", suggested_fix="")
        rows = [model.library_attr_row(a) for a in (a1, a2, a3)]

        edits: dict[str, dict] = {}
        # By default show only flagged/with-fix rows hiding Keep rows.
        self.assertEqual([r["id"] for r in model.library_shown(rows, edits, show_kept=False, show_all=False)], ["SB-A01"])
        self.assertEqual([r["id"] for r in model.library_shown(rows, edits, show_kept=True, show_all=False)], ["SB-A01", "SB-A02"])
        self.assertEqual([r["id"] for r in model.library_shown(rows, edits, show_kept=True, show_all=True)], ["SB-A01", "SB-A02", "SB-A03"])

        # FixDialog parsing & round-trip diffing.
        vals, changed, probs = model.fix_fields(rows[0], rows[0]["fix"])
        self.assertEqual(probs, [])
        self.assertEqual(changed, {"keywords"})
        self.assertEqual(vals["keywords"], "screen; panel")
        vals["keywords"] = "screen; panel"
        self.assertEqual(model.fix_text_from_values(rows[0], vals), "Keywords: screen; panel")

        # Mark Keep clears Apply and emits a LibraryMark.
        model.set_library_keep(edits, rows[0], True)
        marks = model.library_marks(rows, edits)
        self.assertEqual(len(marks), 1)
        self.assertTrue(marks[0].keep)
        self.assertFalse(marks[0].apply)

        # next_attribute_id & validation & ai_visible_changes helpers.
        self.assertEqual(model.next_attribute_id("SB", "A Display", ["SB-A01", "SB-A03"]), "SB-A04")
        self.assertEqual(model.next_attribute_id("SB", "B Connectivity", ["SB-A01"]), "SB-B01")
        bad = model.validate_attribute_form(
            {"attr_id": "SB-A01", "section": "", "name": "", "check_type": "NOPE", "default_priority": "High"},
            is_new=True,
            existing_ids=["SB-A01"],
        )
        self.assertEqual(len(bad), 5)
        self.assertEqual(model.ai_visible_changes(a1, {"name": "Display diagonal", "keywords": "screen; tv"}), ["Attribute"])
        self.assertEqual(model.ai_visible_changes(a1, {"keywords": "screen; tv"}), [])

        fake_res = LibraryCheckResult(
            category=repo_categories.Category(1, "sb", "SB", "SB", 1, None, ""),
            total_rows=3,
            flagged_count=1,
            applied_count=1,
            not_applied=(("SB-A02", "bad syntax"),),
            still_flagged=("SB-A01",),
            kept=(),
            keep_dropped=(),
            uncovered_count=0,
            review_csv=Path("review.csv"),
            version_bumped=False,
        )
        sf_text = model.still_flagged_text(fake_res, attr_names={"SB-A01": "Screen size"}, attr_flags={"SB-A01": ["still bad"]})
        self.assertIn("SB-A01 Screen size: still bad", sf_text)
        self.assertIn("SB-A02: not applied – bad syntax", sf_text)

    def test_end_to_end_review_services_for_all_three_tabs(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft(
                                "SB-A01", "A Display", "Screen size", "inch", "MIN", "Important",
                                "Diagonal.", "screen", "", "", 10,
                                flag="CHECK: keywords unused", suggested_fix="Keywords → display",
                            ),
                            AttributeDraft(
                                "SB-B01", "B Connectivity", "Wi-Fi", "", "YESNO", "Important",
                                "Built-in Wi-Fi.", "wifi", "", "", 20,
                            ),
                        ],
                    )
                    prod = repo_products.create_product(conn, category_id=cat.id, model="Alpha-75", brand="AlphaBrand")
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=prod.id,
                        rows=[
                            ValidatedSpecRow(
                                "Alpha-75", "SB-A01", 75, "75", 75.0, None, None, 1,
                                "p.1", 1, "Display 75 inch", "", "pending", ["quote check"],
                            ),
                            ValidatedSpecRow(
                                "Alpha-75", "SB-B01", "Yes", "Yes", None, None, 1, 1,
                                "p.1", 1, "Built-in wifi", "", "auto", [],
                            ),
                        ],
                        attr_id_to_db={a.attr_id: a.id for a in attrs},
                        datasheet_id=None,
                        run_id=None,
                    )
                    proj = repo_projects.create_project(
                        conn,
                        category_id=cat.id,
                        name="Room Tender",
                        source="pdf",
                        document_name="Room Tender",
                        library_version=1,
                    )
                    repo_requirements.replace_project_requirements(
                        conn,
                        proj.id,
                        [
                            RequirementInsert(
                                attribute_id=attrs[0].id,
                                new_label="",
                                value=65,
                                value2=None,
                                check_type="MIN",
                                priority="Mandatory",
                                client_wording="At least 65 inch display",
                                confidence="Low",
                                check_note="CHECK: verify size | check wording",
                            )
                        ],
                    )
            finally:
                conn.close()

            # Stage a datasheet matching "display" keyword so check_library confirms Keywords fix.
            make_pdf(
                data_paths.category_datasheets("smartboard") / "Alpha-75.pdf",
                [["Alpha-75 Display datasheet", "Display diagonal size is 75 inch with wifi support."]],
            )

            # 1) Product specs tab round-trip.
            with ui.use(CaptureUI()):
                pending = list_pending_reviews("smartboard", data_dir=data_paths.root, location_file=location_file)
            self.assertEqual(len(pending), 1)
            spec_row = model.pending_spec_row(pending[0])
            decs: dict = {}
            model.spec_form_result(spec_row, {"new_value": "75"}, decs)
            built_decs, probs = model.spec_decisions([spec_row], decs)
            self.assertEqual(probs, [])
            with ui.use(CaptureUI()):
                changed = apply_spec_review_decisions(
                    "smartboard",
                    built_decs,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(changed, 1)
            with ui.use(CaptureUI()):
                self.assertEqual(
                    list_pending_reviews("smartboard", data_dir=data_paths.root, location_file=location_file),
                    [],
                )

            # 2) Client requirements tab round-trip + reference product.
            proj_obj, check_reqs = get_project_requirements(
                "smartboard",
                "Room Tender",
                only_check=True,
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(len(check_reqs), 1)
            c_row = model.check_req_row(check_reqs[0])
            c_edits: dict[int, dict] = {}
            model.check_form_result(c_row, {"value": "75"}, c_edits, [])
            fixes = model.check_fixes([c_row], c_edits)
            with ui.use(CaptureUI()):
                fix_res = apply_project_check_fixes(
                    "smartboard",
                    "Room Tender",
                    fixes,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(fix_res.changed, 1)
            self.assertEqual(fix_res.remaining, 0)
            self.assertEqual(
                list_open_check_items("smartboard", "Room Tender", data_dir=data_paths.root, location_file=location_file),
                [],
            )
            updated_proj = set_project_reference_product(
                "smartboard",
                "Room Tender",
                "Alpha-75",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(updated_proj.reference_product_id, prod.id)

            # 3) Library tab round-trip: mark Apply -> check(apply=True) -> add/edit/retire -> review gate -> export.
            cat_before, attrs_list = list_library_attributes("smartboard", data_dir=data_paths.root, location_file=location_file)
            lib_rows = [model.library_attr_row(a) for a in attrs_list]
            lib_edits = {"SB-A01": {"apply": True, "keep": False}}
            marks = model.library_marks(lib_rows, lib_edits)
            mark_res = mark_library_rows("smartboard", marks, data_dir=data_paths.root, location_file=location_file)
            self.assertEqual(mark_res.changed, 1)

            with ui.use(CaptureUI()):
                chk_res = check_library(
                    "smartboard",
                    apply=True,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(chk_res.applied_count, 1)

            added_attr, cat_v2 = add_library_attribute(
                "smartboard",
                attr_id="SB-A02",
                section="A Display",
                name="Brightness",
                unit="nits",
                check_type="MIN",
                default_priority="Important",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(added_attr.attr_id, "SB-A02")
            self.assertGreater(cat_v2.library_version, cat_before.library_version)

            # Keywords edit does not bump library_version.
            _edited_kw, cat_kw, bumped_kw = edit_library_attribute(
                "smartboard",
                "SB-A02",
                updates={"keywords": "brightness; nits"},
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertFalse(bumped_kw)
            self.assertEqual(cat_kw.library_version, cat_v2.library_version)

            # Retiring bumps version, then marking reviewed restores is_reviewed=True.
            retired_attr, cat_v3 = retire_library_attribute(
                "smartboard",
                "SB-A02",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertIsNotNone(retired_attr.retired_in)
            self.assertGreater(cat_v3.library_version, cat_v2.library_version)

            with ui.use(CaptureUI()):
                rev_cat = set_library_review_state(
                    "smartboard",
                    reviewed=True,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(rev_cat.is_reviewed)

            with ui.use(CaptureUI()):
                exp = export_library_sheet(
                    "smartboard",
                    include_retired=True,
                    out=data_paths.category_exports("smartboard") / "sb_lib.xlsx",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(exp.path.is_file())

    def test_v06_check_operating_modes_button_and_service_action(self) -> None:
        from compliance_agent.services.review import recheck_spec_operating_modes

        gui_root = Path(review_model.__file__).resolve().parents[1]
        specs_src = (gui_root / "screens" / "review_specs.py").read_text(encoding="utf-8")
        self.assertIn("Check operating modes", specs_src)
        self.assertIn("recheck_spec_operating_modes", specs_src)

        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=location_file, save_location_file=False)
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        cat = repo_categories.create_category(conn, slug="projector", label="Projector", id_prefix="PR")
                        attrs = repo_library.insert_initial_attributes(
                            conn,
                            cat.id,
                            [
                                AttributeDraft("PR-A01", "A Light", "Lamp life", "hours", "MIN", "Important", "", "life", "", "", 10),
                            ],
                        )
                        p1 = repo_products.create_product(conn, category_id=cat.id, model="ProjOne", brand="Acme")
                        repo_specs.insert_spec_values(
                            conn,
                            product_id=p1.id,
                            attr_id_to_db={attrs[0].attr_id: attrs[0].id},
                            rows=[
                                ValidatedSpecRow("ProjOne", "PR-A01", 30000, "30000", 30000.0, None, None, 1, "p.1", 1, "20,000 h (Normal) / 30,000 h (Eco)", "", "auto"),
                            ],
                            datasheet_id=None,
                            run_id=None,
                        )
                finally:
                    conn.close()

                res = recheck_spec_operating_modes("projector", model="ProjOne", data_dir=data_paths.root, location_file=location_file)
            self.assertEqual(len(res.flagged), 1)
            self.assertEqual(res.flagged[0].model, "ProjOne")

    def test_ee07_save_callbacks_drop_only_sent_decisions(self) -> None:
        from compliance_agent.gui.screens.review_client import ClientTab
        from compliance_agent.gui.screens.review_specs import SpecsTab

        current = {
            "k1": {"action": "accept"},
            "k2": {"action": "fix", "value": "80"},
            "k3": {"action": "fix", "value": "90"},
        }
        sent = {
            "k1": {"action": "accept"},
            "k2": {"action": "fix", "value": "75"},  # edited again since Save started
        }
        model.drop_saved_decisions(current, sent)
        self.assertEqual(
            current,
            {"k2": {"action": "fix", "value": "80"}, "k3": {"action": "fix", "value": "90"}},
        )

        # Verify _specs_saved and _checks_saved preserve newer edits made after Save began.
        class _DummyApp:
            def __init__(self):
                self.logs = []
                self.project = None
            def log(self, msg, **_kw):
                self.logs.append(msg)
            def refresh_status(self):
                pass

        spec_tab = object.__new__(SpecsTab)
        spec_tab.app = _DummyApp()
        spec_tab.refresh = lambda: None
        spec_sent = {"A|S1": {"action": "ok"}}
        spec_tab.spec_dec = {"A|S1": {"action": "ok"}, "A|S2": {"action": "fix", "value": "50"}}
        spec_tab._specs_saved(1, sent=spec_sent)
        self.assertEqual(spec_tab.spec_dec, {"A|S2": {"action": "fix", "value": "50"}})

        cli_tab = object.__new__(ClientTab)
        cli_tab.app = _DummyApp()
        cli_tab.refresh = lambda: None
        cli_sent = {1: {"done": True}}
        cli_tab.check_edits = {1: {"done": True}, 2: {"value": "120"}}
        cli_tab._checks_saved(None, sent=cli_sent)  # Failed save drops nothing!
        self.assertEqual(cli_tab.check_edits, {1: {"done": True}, 2: {"value": "120"}})
        from types import SimpleNamespace
        cli_tab._checks_saved(SimpleNamespace(project=SimpleNamespace(name="P", stage="checked"), changed=1, remaining=0), sent=cli_sent)
        self.assertEqual(cli_tab.check_edits, {2: {"value": "120"}})

        # Also check Library tab source uses drop_saved_decisions rather than .clear().
        gui_root = Path(review_model.__file__).resolve().parents[1]
        lib_src = (gui_root / "screens" / "review_library.py").read_text(encoding="utf-8")
        self.assertIn("drop_saved_decisions", lib_src)


if __name__ == "__main__":
    unittest.main()
