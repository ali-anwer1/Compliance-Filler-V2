"""Non-Tk tests for Step 7.3 New Project, TypedTable, and Requirements view models."""

from __future__ import annotations

import unittest
from pathlib import Path

from compliance_agent.domain import (
    Attribute,
    Category,
    Product,
    ProductSummary,
    Project,
    Requirement,
    SpecValue,
    TypedRequirementInput,
)
from compliance_agent.gui import model
from compliance_agent.gui.model import new_project as new_project_model
from compliance_agent.services.projects import StagedClientPdf
from compliance_agent.services.review import CategoryCatalogue, ProductCatalogueRow
from tests.helpers import HAS_TKINTER


def _attr(
    attr_id: str,
    name: str,
    check_type: str,
    *,
    unit: str = "",
    default_priority: str = "Important",
    look_for: str = "",
    retired_in: int | None = None,
) -> Attribute:
    return Attribute(
        id=hash(attr_id) & 0xFFFF,
        category_id=1,
        attr_id=attr_id,
        section="Display",
        name=name,
        unit=unit,
        check_type=check_type,
        default_priority=default_priority,
        look_for=look_for,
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


def _spec(product_id: int, attr: Attribute, value_text: str, *, num: float | None = None, num2: float | None = None, stated: int = 1) -> SpecValue:
    return SpecValue(
        id=1,
        product_id=product_id,
        attribute_id=attr.id,
        attr_id=attr.attr_id,
        datasheet_id=None,
        run_id=None,
        value_text=value_text,
        num=num,
        num2=num2,
        yes_no=None,
        stated=stated,
        source="p.1",
        page=1,
        quote="quote",
        options="",
        review="ok",
        why="",
        superseded_by=None,
        created_at="2026-11-30T10:00:00",
    )


class TestGuiNewProjectAndRequirements(unittest.TestCase):
    def test_new_project_model_does_not_import_tkinter(self) -> None:
        assert new_project_model.__file__ is not None
        text = Path(new_project_model.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", text)
        self.assertNotIn("from tkinter", text)

    def test_library_choices_value_examples_and_hints(self) -> None:
        a1 = _attr("SB-A01", "Screen size", "MIN", unit="inch")
        a2 = _attr("SB-A02", "OS", "CONTAINS", look_for="Android version")
        a3 = _attr("SB-A03", "Power input", "COVERS", unit="V")
        a_ret = _attr("SB-A99", "Legacy", "MANUAL", retired_in=2)

        choices = model.library_choices([a1, a2, a3, a_ret])
        self.assertEqual([c.attr_id for c in choices], ["SB-A01", "SB-A02", "SB-A03"])
        self.assertEqual(choices[0].label, "Screen size (inch)  [SB-A01]")
        self.assertEqual(choices[1].label, "OS  [SB-A02]")

        cat = Category(1, "smartboard", "Smartboard", "SB", 2, 2, "2026-11-30T09:00:00")
        p1 = Product(1, 1, "Alpha 100", "Alpha", "", "", None, "2026-11-30", None)
        p2 = Product(2, 1, "Beta 200", "Beta", "", "", None, "2026-11-30", None)
        p3 = Product(3, 1, "Gamma 300", "Gamma", "", "", None, "2026-11-30", None)
        p4 = Product(4, 1, "Delta 400", "Delta", "", "", None, "2026-11-30", None)

        catalogue = CategoryCatalogue(
            category=cat,
            attributes=(a1, a2, a3),
            products=(
                ProductCatalogueRow(
                    ProductSummary(p1, 3, 3, 0, 0),
                    None,
                    {
                        "SB-A01": _spec(1, a1, "75", num=75.0),
                        "SB-A02": _spec(1, a2, "Android 13"),
                    },
                ),
                ProductCatalogueRow(
                    ProductSummary(p2, 3, 2, 0, 0),
                    None,
                    {
                        "SB-A01": _spec(2, a1, "86", num=86.0),
                        "SB-A02": _spec(2, a2, "Android 14"),
                    },
                ),
                ProductCatalogueRow(
                    ProductSummary(p3, 3, 2, 0, 0),
                    None,
                    {
                        "SB-A01": _spec(3, a1, "Not stated", stated=0),
                        "SB-A02": _spec(3, a2, "Windows 11"),
                    },
                ),
                ProductCatalogueRow(
                    ProductSummary(p4, 3, 1, 0, 0),
                    None,
                    {
                        "SB-A02": _spec(4, a2, "Linux"),
                    },
                ),
            ),
        )

        examples = model.value_examples(catalogue)
        self.assertEqual(examples["SB-A01"], ("75–86 inch", 2))
        self.assertEqual(examples["SB-A02"], ("Android 13, Android 14, Windows 11 …", 4))
        self.assertNotIn("SB-A03", examples)

        h_default = model.attribute_hint(None)
        self.assertIn("Double-click", h_default)
        h_prod = model.attribute_hint(choices[0], examples)
        self.assertIn("your 2 products: 75–86 inch", h_prod)
        h_look = model.attribute_hint(choices[1], {})
        self.assertIn("What to look for", h_look)
        h_gen = model.attribute_hint(choices[2], {})
        self.assertIn("100–240 V", h_gen)

    def test_typed_row_conversions_and_pdf_status(self) -> None:
        a1 = _attr("SB-A01", "Screen size", "MIN", unit="inch")
        a3 = _attr("SB-A03", "Power input", "COVERS", unit="V")
        choices = model.library_choices([a1, a3])

        row = model.typed_table_row(1, {"attr": choices[0].label, "value": "75"}, choices)
        self.assertEqual(row["rule"], "at least")

        reqs = [
            Requirement(
                id=10, project_id=1, attribute_id=a1.id, attr_id="SB-A01", attr_name="Screen size",
                check_type="MIN", unit="inch", new_label="", value_text="75", num=75.0, num2=None,
                yes_no=None, priority="Mandatory", client_wording="Typed: 75", confidence="High",
                check_note="", checked_at="2026-11-30", updated_at="2026-11-30", sort_order=10,
            ),
            Requirement(
                id=11, project_id=1, attribute_id=a3.id, attr_id="SB-A03", attr_name="Power input",
                check_type="COVERS", unit="V", new_label="", value_text="100 to 240", num=100.0, num2=240.0,
                yes_no=None, priority="Important", client_wording="Typed: 100 to 240", confidence="High",
                check_note="", checked_at="2026-11-30", updated_at="2026-11-30", sort_order=20,
            ),
            Requirement(
                id=12, project_id=1, attribute_id=999, attr_id="SB-A99", attr_name="Old spec",
                check_type="MANUAL", unit="", new_label="", value_text="Custom", num=None, num2=None,
                yes_no=None, priority="Optional", client_wording="Typed: Custom", confidence="High",
                check_note="", checked_at="2026-11-30", updated_at="2026-11-30", sort_order=30,
            ),
        ]
        editable = model.typed_rows_from_requirements(reqs, choices)
        self.assertEqual(editable[0]["attr"], choices[0].label)
        self.assertEqual(editable[1]["value"], "100")
        self.assertEqual(editable[1]["value2"], "240")
        self.assertEqual(editable[2]["attr"], "SB-A99")

        # Blank rows are dropped; blank priority stays "" so C8-04 uses Library default.
        editable.append({"id": "4", "attr": "", "rule": "", "value": "", "value2": "", "priority": ""})
        editable[0]["priority"] = ""
        svc = model.typed_rows_for_service(editable, choices)
        self.assertEqual(
            svc,
            [
                TypedRequirementInput("SB-A01", "75", None, ""),
                TypedRequirementInput("SB-A03", "100", "240", "Important"),
                TypedRequirementInput("SB-A99", "Custom", None, "Optional"),
            ],
        )

        self.assertEqual(model.pdf_status(None), "No PDF chosen.")
        self.assertIn("already redacted", model.pdf_status(StagedClientPdf(Path("a.pdf"), True, "Tender", True)))
        self.assertIn("to openai", model.pdf_status(StagedClientPdf(Path("a.pdf"), False, "Tender", True), "openai"))

    def test_requirement_view_helpers_and_new_category_helpers(self) -> None:
        proj = Project(
            id=1, category_id=1, name="Tender Alpha", prepared_by="Tester",
            source="pdf", document_name="Tender", redacted_rel_path="", received="2026-11-30",
            reference_product_id=None, reference_note="", library_version=1,
            rank_order="Mandatory first", top_n=5, stage="mapped",
            created_at="2026-11-30", updated_at="2026-11-30", deleted_at=None,
        )
        r_ok = Requirement(
            id=1, project_id=1, attribute_id=1, attr_id="SB-A01", attr_name="Screen size",
            check_type="MIN", unit="inch", new_label="", value_text="75", num=75.0, num2=None,
            yes_no=None, priority="Mandatory", client_wording="At least 75 inches diagonal.",
            confidence="High", check_note="", checked_at="2026-11-30", updated_at="2026-11-30", sort_order=10,
        )
        r_chk = Requirement(
            id=2, project_id=1, attribute_id=None, attr_id="", attr_name="(Additional requirement)",
            check_type="MANUAL", unit="", new_label="NEW-01", value_text="5 year warranty", num=None, num2=None,
            yes_no=None, priority="Important", client_wording="5 years onsite warranty",
            confidence="Medium", check_note="CHECK: confirm years", checked_at=None,
            updated_at="2026-11-30", sort_order=20,
        )
        row_ok = model.requirement_row(r_ok)
        row_chk = model.requirement_row(r_chk)
        self.assertEqual(row_ok["rid"], "SB-A01")
        self.assertEqual(row_ok["check"], "")
        self.assertEqual(row_chk["rid"], "NEW-01")
        self.assertEqual(row_chk["check"], "CHECK")

        hd = model.requirements_heading(proj, "Smartboard", [r_ok, r_chk])
        self.assertIn("Smartboard", hd)
        self.assertIn("prepared by Tester", hd)
        self.assertIn("1 to check", hd)
        detail = model.requirement_detail(r_chk)
        self.assertIn("NEW-01", detail)
        self.assertIn("CHECK: confirm years", detail)

        self.assertEqual(model.category_slug("Document Camera"), "document-camera")
        self.assertEqual(model.default_id_prefix("document-camera"), "DC")
        ds = model.datasheet_rows(["C:/ds/Alpha 100.pdf", "C:/ds/Beta 200.pdf"])
        self.assertIn("2 brand(s): Alpha, Beta", model.brands_note(ds))
        probs = model.new_category_problems("Smartboard", "smartboard", "SB", "typed", [], "a\nb", [], ["smartboard"])
        self.assertEqual(len(probs), 3)

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_step_7_3_modules_import_cleanly(self) -> None:
        from compliance_agent.gui import typed_table
        from compliance_agent.gui.screens import new_project, requirements

        self.assertTrue(hasattr(typed_table, "TypedTable"))
        self.assertTrue(hasattr(new_project, "NewProjectScreen"))
        self.assertTrue(hasattr(requirements, "RequirementsScreen"))


if __name__ == "__main__":
    unittest.main()
