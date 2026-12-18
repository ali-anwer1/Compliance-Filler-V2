"""Unit and integration tests for Step 3 GUI support of "Project from a product"."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.domain import (
    Attribute,
    AttributeDraft,
    Category,
    PendingSpecItem,
    Product,
    ProductSummary,
    Project,
    ProjectSummary,
    RankBaseline,
    RankRun,
    SpecValue,
    StalenessInfo,
    baseline_label,
)
from compliance_agent.gui import model
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.projects import (
    create_product_target_project,
    get_product_target_requirements,
    reset_product_target_priority,
    set_product_target_priority,
)
from compliance_agent.services.rank import LatestRanking
from compliance_agent.services.review import CategoryCatalogue, ProductCatalogueRow
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import HAS_TKINTER, CaptureUI, temp_data_env


def _attr(
    aid: str,
    name: str,
    check_type: str = "MIN",
    default_priority: str = "Important",
    *,
    retired_in: int | None = None,
) -> Attribute:
    return Attribute(
        id=abs(hash(aid)) % 1000 + 1,
        category_id=1,
        attr_id=aid,
        section="Display",
        name=name,
        unit="inch" if check_type == "MIN" else "",
        check_type=check_type,
        default_priority=default_priority,
        look_for="",
        keywords="",
        exclude="",
        mapping="",
        sort_order=10,
        added_in=1,
        retired_in=retired_in,
        flag="",
        suggested_fix="",
        fix_state="",
        evidence="",
    )


def _spec(
    aid: str,
    value_text: str,
    *,
    num: float | None = None,
    stated: bool = True,
    review: str = "ok",
) -> SpecValue:
    return SpecValue(
        id=1,
        product_id=1,
        attribute_id=1,
        attr_id=aid,
        datasheet_id=1,
        run_id=1,
        value_text=value_text,
        num=num,
        num2=None,
        yes_no=None,
        stated=1 if stated else 0,
        source="p.1",
        page=1,
        quote=value_text,
        options="",
        review=review,
        why="" if review != "pending" else "Needs check",
        superseded_by=None,
        created_at="2026-12-01T10:00:00",
    )


class TestGuiProductTarget(unittest.TestCase):
    def test_architectural_invariants(self) -> None:
        gui_root = Path(model.__file__).resolve().parents[1]
        for mod_path in (gui_root / "model").glob("*.py"):
            src = mod_path.read_text(encoding="utf-8")
            self.assertNotIn("import tkinter", src, f"{mod_path.name} must not import tkinter")
            self.assertNotIn("from tkinter", src, f"{mod_path.name} must not import tkinter")

        for py_path in list((gui_root / "screens").glob("*.py")) + [gui_root / "dialogs.py", gui_root / "main.py"]:
            src = py_path.read_text(encoding="utf-8")
            self.assertNotIn("import sqlite3", src, f"{py_path.name} must not import sqlite3")
            self.assertNotIn("from compliance_agent import db", src, f"{py_path.name} must not import db")
            self.assertNotIn("compliance_agent.db", src, f"{py_path.name} must not import compliance_agent.db")

    def test_new_project_product_picker_helpers(self) -> None:
        cat = Category(1, "smartboard", "Smartboard", "SB", 1, 1, "2026-12-01T09:00:00")
        attrs = (
            _attr("SB-A01", "Screen size", "MIN", "Important"),
            _attr("SB-D01", "OS", "CONTAINS", "Optional"),
            _attr("SB-M01", "Warranty note", "MANUAL", "Optional"),
            _attr("SB-OLD", "Legacy port", "MIN", "Optional", retired_in=1),
        )
        p_ref = Product(1, 1, "Target-75", "TargetCo", "", "", 1, "2026-12-01T09:00:00", None, status="reference_only")
        p_stk = Product(2, 1, "Alpha-86", "Alpha", "", "", 2, "2026-12-01T09:00:00", None, status="stocked")
        p_empty = Product(3, 1, "Empty-00", "Empty", "", "", 3, "2026-12-01T09:00:00", None, status="stocked")

        cat_full = CategoryCatalogue(
            category=cat,
            attributes=attrs,
            products=(
                ProductCatalogueRow(
                    summary=ProductSummary(p_ref, 3, 2, 1, 1),
                    datasheet_path=None,
                    specs_by_attr_id={
                        "SB-A01": _spec("SB-A01", "75", num=75.0, review="pending"),
                        "SB-D01": _spec("SB-D01", "Android"),
                        "SB-M01": _spec("SB-M01", "5 yr", review="pending"),
                    },
                ),
                ProductCatalogueRow(
                    summary=ProductSummary(p_stk, 2, 1, 0, 0),
                    datasheet_path=None,
                    specs_by_attr_id={
                        "SB-A01": _spec("SB-A01", "86", num=86.0),
                        "SB-D01": _spec("SB-D01", "Not stated", stated=False),
                    },
                ),
                ProductCatalogueRow(
                    summary=ProductSummary(p_empty, 1, 0, 0, 0),
                    datasheet_path=None,
                    specs_by_attr_id={
                        "SB-M01": _spec("SB-M01", "3 yr"),
                    },
                ),
            ),
        )

        self.assertEqual(model.product_target_choices(None), [])
        choices = model.product_target_choices(cat_full)
        self.assertEqual([c.model for c in choices], ["Alpha-86", "Empty-00", "Target-75"])

        c_target = next(c for c in choices if c.model == "Target-75")
        self.assertEqual(c_target.stated_scorable, 2)  # excludes SB-M01 (MANUAL)
        self.assertEqual(c_target.pending_specs, 1)  # excludes SB-M01 pending
        self.assertIn("[Reference only]", c_target.label)
        self.assertIn("pending review", model.product_target_status(c_target))

        c_alpha = next(c for c in choices if c.model == "Alpha-86")
        self.assertEqual(c_alpha.stated_scorable, 1)
        self.assertEqual(c_alpha.pending_specs, 0)
        self.assertNotIn("[Reference only]", c_alpha.label)
        self.assertEqual(model.default_product_project_name("Target-75"), "Target-75 equivalent")
        self.assertEqual(model.default_product_project_name(" "), "")

        c_empty = next(c for c in choices if c.model == "Empty-00")
        self.assertEqual(c_empty.stated_scorable, 0)
        self.assertIn("no stated scorable specs", model.product_target_status(c_empty))
        self.assertIn("Pick a product", model.product_target_status(None))

        self.assertEqual(
            [c.model for c in model.filter_product_target_choices(choices, "reference target")],
            ["Target-75"],
        )

    def test_projects_model_and_effective_requirements_service(self) -> None:
        with temp_data_env() as (_root, data_paths, loc):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc, save_location_file=False)
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        cat = db.repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
                        attrs = db.repo_library.insert_initial_attributes(
                            conn,
                            cat.id,
                            [
                                AttributeDraft("SB-A01", "Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 10),
                                AttributeDraft("SB-D01", "Software", "OS", "", "CONTAINS", "Optional", "OS.", "android", "", "", 20),
                            ],
                        )
                        db.repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                        attr_map = {a.attr_id: a.id for a in attrs}
                        p_ref = db.repo_products.create_product(
                            conn, category_id=cat.id, model="Target-75", brand="TargetCo", status="reference_only"
                        )
                        db.repo_specs.insert_spec_values(
                            conn,
                            product_id=p_ref.id,
                            datasheet_id=None,
                            run_id=None,
                            attr_id_to_db=attr_map,
                            rows=[
                                ValidatedSpecRow("Target-75", "SB-A01", "75", "75", 75.0, None, None, 1, "p.1", 1, "75", "", "pending"),
                                ValidatedSpecRow("Target-75", "SB-D01", "Android", "Android", None, None, None, 1, "p.1", 1, "Android", "", "ok"),
                            ],
                        )
                finally:
                    conn.close()

                proj = create_product_target_project(
                    "smartboard", "Target-75 equivalent", "Target-75", prepared_by="Sales A", data_dir=data_paths.root
                )
                summary = ProjectSummary(
                    project=proj,
                    category_slug="smartboard",
                    category_label="Smartboard",
                    reference_model="Target-75",
                    requirement_count=0,
                    check_count=0,
                )
                prow = model.project_row(summary)
                self.assertTrue(model.is_product_target(prow))
                self.assertEqual(prow["source_label"], "Product")
                self.assertEqual(prow["stage"], "From Target-75 · Checked")
                self.assertEqual(prow["reference_model"], "Target-75")

                heading_text = model.requirements_heading(
                    proj, "Smartboard", [], effective_count=2, reference_model="Target-75"
                )
                self.assertIn("from product Target-75", heading_text)
                self.assertIn("2 requirements", heading_text)

                set_product_target_priority("smartboard", proj.name, "SB-D01", "Mandatory", data_dir=data_paths.root)
                tv = get_product_target_requirements("smartboard", proj.name, data_dir=data_paths.root)
                self.assertEqual([e.display_id for e in tv.effective], ["SB-A01", "SB-D01"])
                self.assertEqual([p.attr_id for p in tv.pending_target_specs], ["SB-A01"])

                by_attr_id = {r.attr_id.upper(): r for r in tv.explicit_requirements if r.attr_id}
                rows = [
                    model.effective_requirement_row(
                        eff,
                        default_priority=tv.library_defaults_by_attr_id[eff.display_id.upper()],
                        explicit_req=by_attr_id.get(eff.display_id.upper()),
                    )
                    for eff in tv.effective
                ]
                self.assertFalse(rows[0]["can_reset"])
                self.assertEqual(rows[0]["notes"], "Library default")
                self.assertTrue(rows[1]["can_reset"])
                self.assertEqual(rows[1]["priority"], "Mandatory")
                self.assertIn("Custom priority", rows[1]["notes"])
                self.assertIn("Library default: Optional", model.effective_requirement_detail(rows[1]))

                reset_product_target_priority("smartboard", proj.name, "SB-D01", data_dir=data_paths.root)
                tv2 = get_product_target_requirements("smartboard", proj.name, data_dir=data_paths.root)
                self.assertEqual(tv2.explicit_requirements, ())

    def test_products_model_status_filter_and_disabled_ticks(self) -> None:
        cat = Category(1, "smartboard", "Smartboard", "SB", 1, 1, "2026-12-01T09:00:00")
        attrs = (_attr("SB-A01", "Screen size", "MIN", "Important"),)
        p_ref = Product(10, 1, "Target-75", "TargetCo", "", "", 1, "2026-12-01T09:00:00", None, status="reference_only")
        p_a = Product(11, 1, "Alpha-86", "Alpha", "", "", 2, "2026-12-01T09:00:00", None, status="stocked")
        p_b = Product(12, 1, "Beta-65", "Beta", "", "", 3, "2026-12-01T09:00:00", None, status="stocked")

        cat_full = CategoryCatalogue(
            category=cat,
            attributes=attrs,
            products=(
                ProductCatalogueRow(ProductSummary(p_ref, 1, 1, 0, 0), None, {"SB-A01": _spec("SB-A01", "75", num=75.0)}),
                ProductCatalogueRow(ProductSummary(p_a, 1, 1, 0, 0), None, {"SB-A01": _spec("SB-A01", "86", num=86.0)}),
                ProductCatalogueRow(ProductSummary(p_b, 1, 1, 0, 0), None, {"SB-A01": _spec("SB-A01", "65", num=65.0)}),
            ),
        )

        # Reference-only row cannot be ticked even if ticked_by_id claims True; target_product_id also locks Alpha-86.
        rows = model.product_rows(
            cat_full,
            ticked_by_id={10: True, 11: True, 12: True},
            target_product_id=11,
        )
        by_model = {r["model"]: r for r in rows}
        self.assertFalse(by_model["Target-75"]["_tick"])
        self.assertTrue(by_model["Target-75"]["_tick_disabled"])
        self.assertEqual(by_model["Target-75"]["status_label"], "Reference only")

        self.assertFalse(by_model["Alpha-86"]["_tick"])
        self.assertTrue(by_model["Alpha-86"]["_tick_disabled"])
        self.assertEqual(by_model["Alpha-86"]["status_label"], "Stocked (target)")

        self.assertTrue(by_model["Beta-65"]["_tick"])
        self.assertFalse(by_model["Beta-65"]["_tick_disabled"])
        self.assertEqual(by_model["Beta-65"]["status_label"], "Stocked")

        only_ref, _ = model.filter_products(rows, status_filter="Reference only")
        self.assertEqual([r["model"] for r in only_ref], ["Target-75"])
        only_stk, _ = model.filter_products(rows, status_filter="Stocked")
        self.assertEqual([r["model"] for r in only_stk], ["Alpha-86", "Beta-65"])

        sel = model.selection_text(rows, rows, project_name="Alpha eq")
        self.assertIn("1 of 1 comparable selected", sel)
        self.assertIn("1 reference only", sel)

        self.assertIn("unticked in every project", model.status_change_question(["Alpha-86"], "reference_only"))
        self.assertIn("will NOT automatically tick", model.status_change_question(["Target-75"], "stocked"))

    def test_rank_model_baseline_row_pinning_why_and_gate(self) -> None:
        baseline = RankBaseline(product_id=10, model="Target-75", brand="TargetCo", values=(("attr:1", "75"),))
        base_row = model.baseline_rank_row(baseline)
        self.assertEqual(base_row["model"], baseline_label("Target-75"))
        self.assertTrue(base_row["_pin_top"])
        self.assertTrue(base_row["_baseline"])
        self.assertEqual(base_row["kind"], "baseline")

        # Sorting ascending or descending keeps the pinned baseline row at index 0.
        r1 = {"id": "1", "rank": 1, "score_n": 0.9, "model": "Alpha"}
        r2 = {"id": "2", "rank": 2, "score_n": 0.4, "model": "Beta"}
        sorted_asc = model.sort_rows([r2, r1, base_row], "score", descending=False, by=model.RANK_SORT_BY)
        sorted_desc = model.sort_rows([r2, r1, base_row], "score", descending=True, by=model.RANK_SORT_BY)
        self.assertEqual([r["id"] for r in sorted_asc], ["__baseline__", "2", "1"])
        self.assertEqual([r["id"] for r in sorted_desc], ["__baseline__", "1", "2"])

        why = model.why_text(base_row["_d"])
        self.assertIn("Target-75", why)
        self.assertIn("1 stated attribute", why)
        self.assertIn("never scored, ranked", why)

        pending = [
            PendingSpecItem(1, 10, "Target-75", 1, "SB-A01", "Screen size", "MIN", "inch", "75", "p.1", 1, "75", "check"),
        ]
        banner = model.pending_target_banner_text(pending)
        self.assertIn("1 unreviewed spec row", banner)
        self.assertIn("SB-A01 Screen size", banner)

        latest_ok = LatestRanking(
            rank_run=RankRun(1, 1, "2026-12-01", "Mandatory first", 5, json.dumps({})),
            rows=(),
            cells=(),
            staleness=StalenessInfo(is_stale=False, reasons=()),
            baseline=baseline,
        )
        has_unchecked, is_stale, msg = model.client_export_gate(latest_ok, [], pending)
        self.assertTrue(has_unchecked)
        self.assertFalse(is_stale)
        self.assertIn("SB-A01 Screen size: 75", msg)
        self.assertIn("Review → Product specs", msg)
        self.assertEqual(model.client_export_gate(latest_ok, [], []), (False, False, ""))

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_tk_screens_import_and_table_tick_disabled_behavior(self) -> None:
        import tkinter as tk

        import compliance_agent.gui.dialogs as dialogs_mod  # noqa: F401
        import compliance_agent.gui.screens.new_project as new_proj_mod  # noqa: F401
        import compliance_agent.gui.screens.products as prod_mod  # noqa: F401
        import compliance_agent.gui.screens.rank as rank_mod  # noqa: F401
        import compliance_agent.gui.screens.requirements as req_mod  # noqa: F401
        import compliance_agent.gui.screens.review as rev_mod  # noqa: F401
        import compliance_agent.gui.screens.review_client as rev_cli_mod  # noqa: F401
        from compliance_agent.gui.widgets import Table

        root = tk.Tk()
        try:
            root.withdraw()
            toggled: list[dict] = []
            tbl = Table(
                root,
                [("model", "Model", 120, "w")],
                on_toggle=lambda r: toggled.append(r),
                tick_label="Compare",
            )
            r_dis = {"id": "1", "model": "RefTarget", "_tick": False, "_tick_disabled": True}
            r_ok = {"id": "2", "model": "StockedModel", "_tick": False, "_tick_disabled": False}
            tbl.set_rows([r_dis, r_ok])
            self.assertEqual(tbl.tree.item("1", "values")[0], "—")
            self.assertEqual(tbl.tree.item("2", "values")[0], "☐")

            tbl._toggle(r_dis)
            self.assertFalse(r_dis["_tick"])
            self.assertEqual(toggled, [])

            tbl._toggle(r_ok)
            self.assertTrue(r_ok["_tick"])
            self.assertEqual(len(toggled), 1)
        finally:
            root.destroy()

    def test_cr01_filter_product_selection_model_helpers(self) -> None:
        c1 = model.ProductTargetChoice(1, "Model-A", "BrandOne", "stocked", 12, 0, "Model-A (BrandOne)")
        c2 = model.ProductTargetChoice(2, "Model-B", "BrandTwo", "reference_only", 30, 2, "Model-B (BrandTwo) [Reference only]")
        choices = [c1, c2]

        filtered, next_label, picked = model.filtered_product_selection(choices, "Model-B", c1.label)
        self.assertEqual(filtered, [c2])
        self.assertEqual(next_label, c2.label)
        self.assertEqual(picked, c2)
        self.assertEqual(
            model.product_target_footer_note(picked),
            "Uses Model-B's 30 stated attribute(s) as requirements – saved without another AI call.",
        )

        filtered_none, next_empty, picked_none = model.filtered_product_selection(choices, "NoSuchModel", c1.label)
        self.assertEqual(filtered_none, [])
        self.assertEqual(next_empty, "")
        self.assertIsNone(picked_none)
        self.assertIn("Pick a product", model.product_target_footer_note(picked_none))

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_cr01_filter_products_updates_name_status_and_footer(self) -> None:
        import tkinter as tk

        from compliance_agent.gui.screens.new_project import NewProjectScreen

        class _FakeApp:
            state: dict = {}
            category = "smartboard"

            def task_choice(self, _task: str) -> None:
                return None

            def show(self, _name: str) -> None:
                return None

        root = tk.Tk()
        try:
            root.withdraw()
            scr = NewProjectScreen(root, _FakeApp())
            c1 = model.ProductTargetChoice(1, "Model-A", "BrandOne", "stocked", 12, 0, "Model-A (BrandOne)")
            c2 = model.ProductTargetChoice(2, "Model-B", "BrandTwo", "stocked", 28, 1, "Model-B (BrandTwo)")
            scr.prod_choices = [c1, c2]
            scr.prod_combo.configure(values=[c1.label, c2.label])
            scr.prod_var.set(c1.label)
            scr.source.set("product")

            self.assertEqual(scr.name.get(), "Model-A equivalent")
            self.assertIn("Uses Model-A's 12 stated attribute(s)", scr.go_note.cget("text"))

            # Filtering to Model-B must update auto-filled name, status line, and footer note.
            scr.prod_filter.set("Model-B")
            self.assertEqual(scr.prod_var.get(), c2.label)
            self.assertEqual(scr.name.get(), "Model-B equivalent")
            self.assertIn("Model-B: 28 stated attributes", scr.prod_status.cget("text"))
            self.assertIn("Uses Model-B's 28 stated attribute(s)", scr.go_note.cget("text"))

            # Filtering with a custom user-typed name keeps the custom name while refreshing status/footer.
            scr.name.set("Custom Client Project")
            scr.prod_filter.set("Model-A")
            self.assertEqual(scr.prod_var.get(), c1.label)
            self.assertEqual(scr.name.get(), "Custom Client Project")
            self.assertIn("Uses Model-A's 12 stated attribute(s)", scr.go_note.cget("text"))
        finally:
            root.destroy()

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_cr11_products_footer_does_not_overlap_at_1280(self) -> None:
        import tkinter as tk

        from compliance_agent.gui.screens.products import ProductsScreen

        class _FakeApp:
            state: dict = {}
            category = "smartboard"
            project = None

            def show(self, _name: str) -> None:
                return None

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        win = None
        try:
            win = tk.Toplevel(root)
            # Match main window content width (~1280 minus ~220 sidebar).
            win.geometry("1040x700+0+0")
            scr = ProductsScreen(win, _FakeApp())
            scr.pack(fill="both", expand=True)
            win.update()

            help_bottom = scr.help_label.winfo_y() + scr.help_label.winfo_height()
            btn_top = scr.btn_row.winfo_y()
            self.assertLessEqual(help_bottom, btn_top)

            btns = sorted(scr.btn_row.winfo_children(), key=lambda w: w.winfo_x())
            self.assertEqual(len(btns), 4)
            for i in range(len(btns) - 1):
                self.assertLessEqual(btns[i].winfo_x() + btns[i].winfo_width(), btns[i + 1].winfo_x() + 1)
            self.assertGreaterEqual(btns[0].winfo_x(), 0)
        finally:
            if win is not None:
                try:
                    win.destroy()
                except tk.TclError:
                    pass
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_cr10_bulk_priority_question_helper(self) -> None:
        q_mand = model.bulk_priority_question("Target-75 equivalent", 39, "Mandatory")
        self.assertIn("39 requirement(s)", q_mand)
        self.assertIn("Target-75 equivalent", q_mand)
        self.assertIn("to Mandatory", q_mand)

        q_reset = model.bulk_priority_question("Target-75 equivalent", 39, None)
        self.assertIn("back to each attribute's Library default", q_reset)

        if HAS_TKINTER:
            import tkinter as tk
            from compliance_agent.gui.screens.requirements import RequirementsScreen

            class _FakeApp:
                state: dict = {}
                category = "smartboard"
                project = None

                def new_project(self) -> None:
                    return None

                def export_redacted(self, _proj) -> None:
                    return None

            try:
                root = tk.Tk()
            except tk.TclError:
                return
            root.withdraw()
            try:
                scr = RequirementsScreen(root, _FakeApp())
                self.assertEqual(str(scr.bulk_prio_btn.cget("text")), "Set all priorities…")
            finally:
                try:
                    root.destroy()
                except tk.TclError:
                    pass


if __name__ == "__main__":
    unittest.main()
