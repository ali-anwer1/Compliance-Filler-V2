"""Non-Tk tests for Step 7.5 Products model helpers, datasheet discovery, and service flow."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.config import ProfileConfig, load_settings, save_settings
from compliance_agent.db import repo_categories, repo_library
from compliance_agent.domain import (
    Attribute,
    AttributeDraft,
    Category,
    Product,
    ProductSummary,
    SpecValue,
    TypedRequirementInput,
)
from compliance_agent.gui import model
from compliance_agent.gui.model import products as products_model
from compliance_agent.services.cleanup import delete_products, product_files
from compliance_agent.services.export import export_catalogue_sheet
from compliance_agent.services.import_specs import import_specs
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.models import RunCostRow, RunsCostSummary
from compliance_agent.services.projects import (
    create_typed_project,
    get_project_ticks,
    save_project_ticks,
)
from compliance_agent.services.review import (
    CategoryCatalogue,
    ProductCatalogueRow,
    add_datasheets,
    list_datasheet_files,
    list_products_with_specs,
)
from tests.helpers import HAS_TKINTER, CaptureUI, make_pdf, temp_data_env


def _make_attr(attr_id: str, name: str, unit: str = "") -> Attribute:
    return Attribute(
        id=1,
        category_id=1,
        attr_id=attr_id,
        section="Display",
        name=name,
        unit=unit,
        check_type="MIN",
        default_priority="Important",
        look_for="",
        keywords="",
        exclude="",
        mapping="",
        sort_order=10,
        added_in=1,
        retired_in=None,
        flag="",
        suggested_fix="",
        fix_state="",
        evidence="",
    )


def _make_spec(
    attr_id: str,
    value_text: str,
    *,
    num: float | None = None,
    num2: float | None = None,
    stated: bool = True,
) -> SpecValue:
    return SpecValue(
        id=1,
        product_id=1,
        attribute_id=1,
        attr_id=attr_id,
        datasheet_id=1,
        run_id=1,
        value_text=value_text,
        num=num,
        num2=num2,
        yes_no=None,
        stated=stated,
        source="p.1",
        page="1",
        quote=value_text,
        options="",
        review="ok",
        why="",
        superseded_by=None,
        created_at="2026-11-30T10:00:00",
    )


def _sample_catalogue() -> CategoryCatalogue:
    cat = Category(1, "smartboard", "Smartboard", "SB", 1, 1, "2026-11-30T09:00:00")
    attrs = (
        _make_attr("SB-A01", "Screen size", "inch"),
        _make_attr("SB-A02", "Operating humidity", "%"),
        _make_attr("SB-A03", "Panel type"),
    )
    p1 = Product(10, 1, "Alpha-75", "AlphaBrand", "75-inch", "", 1, "2026-11-30T10:00:00", None)
    p2 = Product(11, 1, "Beta-65", "BetaBrand", "65-inch", "", 2, "2026-11-30T11:00:00", None)
    p3 = Product(12, 1, "Gamma-86", "AlphaBrand", "", "", 3, "2026-11-30T12:00:00", None)

    rows = (
        ProductCatalogueRow(
            summary=ProductSummary(p1, 3, 3, 0, 0),
            datasheet_path=Path("AlphaBrand/Alpha-75.pdf"),
            specs_by_attr_id={
                "SB-A01": _make_spec("SB-A01", "75", num=75.0),
                "SB-A02": _make_spec("SB-A02", "10 to 90", num=10.0, num2=90.0),
                "SB-A03": _make_spec("SB-A03", "IPS ADS"),
            },
        ),
        ProductCatalogueRow(
            summary=ProductSummary(p2, 3, 2, 1, 1),
            datasheet_path=None,
            specs_by_attr_id={
                "SB-A01": _make_spec("SB-A01", "65", num=65.0),
                "SB-A02": _make_spec("SB-A02", "20 to 80", num=20.0, num2=80.0),
                "SB-A03": _make_spec("SB-A03", "Not stated", stated=False),
            },
        ),
        ProductCatalogueRow(
            summary=ProductSummary(p3, 3, 3, 0, 2),
            datasheet_path=Path("AlphaBrand/Gamma-86.pdf"),
            specs_by_attr_id={
                "SB-A01": _make_spec("SB-A01", "86", num=86.0),
                "SB-A02": _make_spec("SB-A02", "100 to 240"),
                "SB-A03": _make_spec("SB-A03", "VA"),
            },
        ),
    )
    return CategoryCatalogue(category=cat, attributes=attrs, products=rows)


class TestGuiProducts(unittest.TestCase):
    def test_architectural_invariants_and_imports(self) -> None:
        # model/products.py must contain zero tkinter imports.
        assert products_model.__file__ is not None
        model_path = Path(products_model.__file__)
        model_src = model_path.read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", model_src)
        self.assertNotIn("from tkinter", model_src)

        # screens/products.py has zero sqlite3/db imports.
        screen_path = model_path.resolve().parents[1] / "screens" / "products.py"
        screen_src = screen_path.read_text(encoding="utf-8")
        self.assertNotIn("import sqlite3", screen_src)
        self.assertNotIn("from compliance_agent import db", screen_src)
        self.assertNotIn("compliance_agent.db", screen_src)

        # STEPS marks "products" as built (None).
        step_entry = next(s for s in model.STEPS if s[0] == "products")
        self.assertIsNone(step_entry[2])

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_products_screen_imports_cleanly(self) -> None:
        import compliance_agent.gui.screens.products as products_screen  # noqa: F401

        self.assertIn("compliance_agent.gui.screens.products", sys.modules)
        self.assertTrue(hasattr(products_screen, "ProductsScreen"))

    def test_attribute_label_rows_matches_and_filters(self) -> None:
        self.assertEqual(model.attribute_label(_make_attr("SB-A01", "Screen size", "inch")), "SB-A01  Screen size (inch)")
        self.assertEqual(model.attribute_label(_make_attr("SB-A03", "Panel type")), "SB-A03  Panel type")

        cat = _sample_catalogue()

        # Per-project ticked_by_id takes precedence over unticked_models.
        rows_proj = model.product_rows(
            cat,
            ticked_by_id={10: True, 11: False, 12: True},
            unticked_models=["Alpha-75"],
        )
        self.assertEqual([r["_tick"] for r in rows_proj], [True, False, True])
        self.assertEqual([r["to_review"] for r in rows_proj], [0, 1, 2])
        self.assertEqual(rows_proj[0]["values"]["SB-A01"], "75")
        self.assertEqual(rows_proj[0]["datasheet_path"], Path("AlphaBrand/Alpha-75.pdf"))

        # Category fallback uses unticked_models when ticked_by_id is None.
        rows_cat = model.product_rows(cat, ticked_by_id=None, unticked_models=["beta-65"])
        self.assertEqual([r["_tick"] for r in rows_cat], [True, False, True])

        # matches(): SpecValue and raw strings/numbers across operators.
        self.assertTrue(model.matches(_make_spec("SB-A01", "75", num=75.0), "at least", "75"))
        self.assertFalse(model.matches(_make_spec("SB-A01", "65", num=65.0), "at least", "75"))
        # Ranges: at least uses upper bound, at most uses lower bound.
        self.assertTrue(model.matches(_make_spec("SB-A02", "10 to 90", num=10.0, num2=90.0), "at least", "85"))
        self.assertTrue(model.matches(_make_spec("SB-A02", "10 to 90", num=10.0, num2=90.0), "at most", "15"))
        self.assertTrue(model.matches("100 to 240", "at least", "230"))
        self.assertTrue(model.matches("100 to 240", "at most", "110"))
        self.assertFalse(model.matches("100 to 240", "at most", "90"))
        # Equals & contains.
        self.assertTrue(model.matches(_make_spec("SB-A01", "75.0", num=75.0), "equals", "75"))
        self.assertTrue(model.matches("VA", "equals", " va "))
        self.assertTrue(model.matches("IPS ADS", "contains", "ads"))
        # Unstated / Not stated never passes; non-numeric wanted returns None for numeric ops.
        self.assertFalse(model.matches(_make_spec("SB-A03", "Not stated", stated=False), "contains", "not"))
        self.assertFalse(model.matches("Not stated", "equals", "Not stated"))
        self.assertIsNone(model.matches("75", "at least", "big"))

        # filter_products(): search, brand, reviewed_only, attribute filter, and invalid number note.
        shown, note = model.filter_products(rows_proj, text="alpha", brands={"AlphaBrand"}, reviewed_only=True)
        self.assertEqual(note, "")
        self.assertEqual([r["model"] for r in shown], ["Alpha-75"])

        shown_num, note_num = model.filter_products(rows_proj, attr="SB-A01", op="at least", wanted="70")
        self.assertEqual(note_num, "")
        self.assertEqual([r["model"] for r in shown_num], ["Alpha-75", "Gamma-86"])

        shown_bad, note_bad = model.filter_products(rows_proj, attr="SB-A01", op="at least", wanted="abc")
        self.assertEqual(note_bad, "Type a number for “at least”.")
        self.assertEqual(len(shown_bad), 3)

        # selection_text().
        self.assertEqual(
            model.selection_text(rows_proj, shown_num, project_name="Tender A"),
            "2 of 3 selected (for Tender A) – Rank compares only these · 2 shown",
        )
        self.assertEqual(
            model.selection_text(rows_proj, rows_proj),
            "2 of 3 selected – Rank compares only these",
        )

    def test_cost_prompt_failures_and_delete_text(self) -> None:
        summary = RunsCostSummary(
            rows=(
                RunCostRow("2026-12", "openai", "gpt-6-luna", "openai", calls=3, cache_hits=0, input_tokens=3000, output_tokens=500, cost_usd=0.045, seconds=36.0),
                RunCostRow("2026-12", "openai", "gpt-6-mini", "openai", calls=2, cache_hits=0, input_tokens=1000, output_tokens=200, cost_usd=0.010, seconds=10.0),
                RunCostRow("2026-12", "local", "qwen3.5:4b", "ollama", calls=2, cache_hits=0, input_tokens=2000, output_tokens=300, cost_usd=0.0, seconds=90.0),
            ),
            total_cost_usd=0.055,
            total_calls=7,
            total_cache_hits=0,
        )
        self.assertIsNone(model.average_profile_cost(summary, "missing"))
        avg_all_openai = model.average_profile_cost(summary, "openai")
        self.assertIsNotNone(avg_all_openai)
        assert avg_all_openai is not None
        self.assertEqual(avg_all_openai.calls, 5)
        self.assertAlmostEqual(avg_all_openai.avg_cost_usd, 0.011, places=5)

        avg_luna = model.average_profile_cost(summary, "openai", "gpt-6-luna")
        self.assertIsNotNone(avg_luna)
        assert avg_luna is not None
        self.assertEqual(avg_luna.calls, 3)
        self.assertAlmostEqual(avg_luna.avg_seconds, 12.0, places=5)
        self.assertAlmostEqual(avg_luna.avg_cost_usd, 0.015, places=5)

        q_cloud = model.import_question(2, "openai – gpt-6-luna (cloud)", False, avg_luna, verify=True, web=True, dry_run=True)
        self.assertIn("to the cloud AI model", q_cloud)
        self.assertIn("US$0.015", q_cloud)
        self.assertIn("Second-pass verification", q_cloud)
        self.assertIn("Web search", q_cloud)
        self.assertIn("Dry run", q_cloud)

        q_local = model.import_question(
            1,
            "local – qwen3.5:4b (local)",
            True,
            model.average_profile_cost(summary, "local", "qwen3.5:4b"),
        )
        self.assertIn("on this laptop (local model)", q_local)
        self.assertNotIn("US$", q_local)

        self.assertTrue(model.key_problem("API key was refused by OpenAI"))
        self.assertTrue(model.key_problem("No API key found for openai"))
        self.assertFalse(model.key_problem("Rate limit reached"))

        many_fails = [(f"Model-{i}", "timeout " * 60) for i in range(8)]
        ft_halted = model.failure_text(many_fails, halted="API key refused")
        self.assertIn("8 datasheet(s) failed:", ft_halted)
        self.assertIn("and 2 more", ft_halted)
        self.assertIn("The run stopped there", ft_halted)

        ft_partial = model.failure_text([("Model-1", "parse error")], halted=None)
        self.assertIn("The other files were processed", ft_partial)

        dq = model.delete_products_question(
            ["Alpha-75", "Beta-65"],
            [Path("D:/Data/datasheets/smartboard/Alpha-75.pdf")],
            Path("D:/Data"),
            Path("D:/Data/bin"),
        )
        self.assertIn("Alpha-75, Beta-65", dq)
        self.assertIn("bin", dq)
        self.assertIn("deleted.json", dq)

    def test_datasheet_discovery_import_ticks_export_and_delete_flow(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            # Seed category, attributes, and mock profile settings.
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
                            AttributeDraft("SB-A01", "Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 10),
                        ],
                    )
            finally:
                conn.close()

            settings = load_settings(data_paths.settings)
            mock_dir = root / "mock_replies"
            mock_dir.mkdir()
            settings.profiles["mock"] = ProfileConfig(
                name="mock",
                provider="mock",
                model="mock",
                mock_dir=str(mock_dir),
                pdf_mode="text",
            )
            save_settings(data_paths.settings, settings)

            # Create source PDFs + add one via add_datasheets and one in a brand subfolder.
            src_a = root / "incoming" / "Model-A.pdf"
            make_pdf(src_a, [["Model-A Interactive Board Datasheet", "Display size specification", "Screen size: 75 inch"]])
            sub_b = data_paths.category_datasheets("smartboard") / "BrandB" / "Model-B.pdf"
            make_pdf(sub_b, [["Model-B Interactive Display Datasheet", "Display size specification", "Screen size: 65 inch"]])

            with ui.use(CaptureUI()):
                add_res = add_datasheets(
                    "smartboard",
                    [src_a],
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(len(add_res.added), 1)

            info1 = list_datasheet_files(
                "smartboard",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(info1.error, "")
            self.assertEqual({p.stem for p in info1.new_files}, {"Model-A", "Model-B"})

            # Prepare mock AI replies for Model-A and Model-B.
            for m_name, brand, val in (("Model-A", "BrandA", "75"), ("Model-B", "BrandB", "65")):
                (mock_dir / f"{m_name}.json").write_text(
                    json.dumps(
                        {
                            "model": m_name,
                            "brand": brand,
                            "configuration": "",
                            "rows": [
                                {
                                    "id": "SB-A01",
                                    "value": val,
                                    "source": "p.1",
                                    "quote": f"Screen size: {val} inch",
                                    "options": "",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )

            cap = CaptureUI()
            with ui.use(cap):
                imp = import_specs(
                    "smartboard",
                    profile="mock",
                    mock_dir=mock_dir,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(imp.failed, (), cap.output_text)
            self.assertEqual(set(imp.imported), {"Model-A", "Model-B"})

            info2 = list_datasheet_files(
                "smartboard",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(info2.new_files, ())

            cat_data = list_products_with_specs(
                "smartboard",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            rows = model.product_rows(cat_data)
            self.assertEqual(len(rows), 2)

            # Create a project and verify per-project tick persistence round-trip.
            with ui.use(CaptureUI()):
                proj = create_typed_project(
                    "smartboard",
                    "Board Tender",
                    [TypedRequirementInput("SB-A01", "75", priority="Mandatory")],
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(proj.name, "Board Tender")

            ticks_before = get_project_ticks(
                "smartboard",
                "Board Tender",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertTrue(all(ticks_before.values()))

            by_model = {r["model"]: int(r["product_id"]) for r in rows}
            updated_ticks = {by_model["Model-A"]: True, by_model["Model-B"]: False}
            save_project_ticks(
                "smartboard",
                "Board Tender",
                updated_ticks,
                data_dir=data_paths.root,
                location_file=location_file,
            )
            loaded_ticks = get_project_ticks(
                "smartboard",
                "Board Tender",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(loaded_ticks, updated_ticks)

            rows_proj = model.product_rows(cat_data, ticked_by_id=loaded_ticks)
            self.assertEqual({r["model"]: r["_tick"] for r in rows_proj}, {"Model-A": True, "Model-B": False})

            # Export catalogue workbook.
            with ui.use(CaptureUI()):
                exp = export_catalogue_sheet(
                    "smartboard",
                    out=root / "catalogue.xlsx",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(exp.path.is_file())

            # Duplicate filename across brand folders reports a readable error cleanly.
            dup_a = data_paths.category_datasheets("smartboard") / "OtherBrand" / "Model-A.pdf"
            make_pdf(dup_a, [["Duplicate Model-A"]])
            dup_info = list_datasheet_files(
                "smartboard",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertIn("more than one folder", dup_info.error)

            # Delete Model-B moves its files to bin and removes it from active catalogue.
            files_b = product_files(data_paths, "smartboard", "Model-B")
            self.assertTrue(any(f.stem == "Model-B" for f in files_b))
            with ui.use(CaptureUI()):
                del_res = delete_products(
                    "smartboard",
                    ["Model-B"],
                    move_files=True,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(del_res.deleted, ("Model-B",))
            self.assertIsNotNone(del_res.bin_dir)
            cat_after = list_products_with_specs(
                "smartboard",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual([p.summary.product.model for p in cat_after.products], ["Model-A"])


if __name__ == "__main__":
    unittest.main()
