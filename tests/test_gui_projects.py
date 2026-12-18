"""Non-Tk tests for Step 7.2 Projects screen model and legacy import validation."""

from __future__ import annotations

import datetime as dt
import unittest
from pathlib import Path

from compliance_agent.domain import Category, Project, ProjectSummary
from compliance_agent.gui import model
from compliance_agent.gui.model import projects as projects_model
from compliance_agent.services.categories import CategoryStatus
from compliance_agent.ui import UserError
from tests.helpers import HAS_TKINTER, temp_data_env


def _make_summary(
    *,
    pid: int = 1,
    name: str = "Demo Tender",
    source: str = "pdf",
    document_name: str = "TenderDoc",
    prepared_by: str = "Tester",
    stage: str = "mapped",
    updated_at: str = "2026-11-30T10:00:00+08:00",
    requirement_count: int = 12,
    check_count: int = 0,
    reference_note: str = "",
) -> ProjectSummary:
    proj = Project(
        id=pid,
        category_id=1,
        name=name,
        prepared_by=prepared_by,
        source=source,
        document_name=document_name,
        redacted_rel_path="",
        received="2026-11-30",
        reference_product_id=None,
        reference_note=reference_note,
        library_version=1,
        rank_order="Mandatory first",
        top_n=5,
        stage=stage,
        created_at=updated_at,
        updated_at=updated_at,
        deleted_at=None,
    )
    return ProjectSummary(
        project=proj,
        category_slug="smartboard",
        category_label="Smartboard",
        reference_model="",
        requirement_count=requirement_count,
        check_count=check_count,
    )


class TestGuiProjectsModel(unittest.TestCase):
    def test_projects_model_does_not_import_tkinter(self) -> None:
        assert projects_model.__file__ is not None
        text = Path(projects_model.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", text)
        self.assertNotIn("from tkinter", text)

    def test_category_row_and_project_rows_filtering_and_sorting(self) -> None:
        cat_rev = Category(1, "smartboard", "Smartboard", "SB", 2, 2, "2026-11-30T09:00:00")
        cat_unrev = Category(2, "camera", "Camera", "CM", 1, None, "2026-11-30T09:00:00")
        r_rev = model.category_row(CategoryStatus(cat_rev, 40, 0, 1, 5, 2, 3))
        r_unrev = model.category_row(CategoryStatus(cat_unrev, 15, 3, 0, 0, 0, 0))

        self.assertEqual(r_rev["library"], "reviewed · 40")
        self.assertEqual(r_rev["library_kind"], model.GOOD)
        self.assertEqual(r_rev["projects"], 3)
        self.assertEqual(r_unrev["library"], "NOT reviewed · 15")
        self.assertEqual(r_unrev["library_kind"], model.FAIL)

        s_checks = _make_summary(
            pid=1,
            name="Alpha Check",
            stage="mapped",
            check_count=2,
            reference_note="CHECK: confirm model",
            updated_at="2026-11-28T08:00:00+08:00",
        )
        s_checked = _make_summary(
            pid=2,
            name="Beta Typed",
            source="typed",
            document_name="",
            stage="checked",
            updated_at="2026-11-29T09:00:00+08:00",
        )
        s_ranked = _make_summary(
            pid=3,
            name="Gamma Ranked",
            source="text",
            stage="ranked",
            updated_at="2026-11-30T11:30:00+08:00",
        )
        s_reported = _make_summary(
            pid=4,
            name="Delta Reported",
            stage="reported",
            updated_at="2026-11-27T07:00:00+08:00",
        )

        rows = [model.project_row(s) for s in (s_checks, s_checked, s_ranked, s_reported)]
        self.assertEqual(rows[0]["stage_kind"], model.WARN)
        self.assertIn("2 to check", rows[0]["stage"])
        self.assertIn("reference to check", rows[0]["stage"])
        self.assertEqual(rows[1]["source_label"], "Typed")
        self.assertEqual(rows[1]["stage_kind"], model.PLAIN)
        self.assertEqual(rows[2]["source_label"], "Text")
        self.assertEqual(rows[2]["stage_kind"], model.GOOD)
        self.assertEqual(rows[3]["stage"], "12 requirements · Reported")

        self.assertEqual([r["name"] for r in model.filter_rows(rows, "gamma ranked")], ["Gamma Ranked"])
        self.assertEqual(
            [r["name"] for r in model.sort_rows(rows, "last_change", descending=True, by={"last_change": "updated_at"})],
            ["Gamma Ranked", "Beta Typed", "Alpha Check", "Delta Reported"],
        )

    def test_redacted_export_helpers_and_delete_question(self) -> None:
        self.assertTrue(model.is_typed({"source": "typed"}))
        self.assertFalse(model.is_typed({"source": "pdf"}))

        day = dt.date(2026, 11, 30)
        self.assertEqual(
            model.redacted_export_name("Spec: A/B*?", day=day, text=False),
            "Spec_ A_B__ - redacted 2026-11-30.pdf",
        )
        self.assertEqual(
            model.redacted_export_name("Spec", day=day, text=True),
            "Spec - sent 2026-11-30.txt",
        )

        q = model.delete_project_question(
            {"name": "Demo Tender"},
            [Path("C:/data/exports/smartboard/Demo Tender/report.xlsx")],
            Path("C:/data"),
            Path("C:/data/bin"),
        )
        self.assertIn("Demo Tender", q)
        self.assertIn("soft-deleted in SQLite", q)
        self.assertIn("report.xlsx", q)

    def test_validate_legacy_import_inputs(self) -> None:
        with temp_data_env() as (root, _data_paths, _loc):
            master = root / "Smartboard_Master.xlsx"
            copy1 = root / "Client_1.xlsx"
            copy2 = root / "Client_2.xlsx"
            bad_ext = root / "notes.txt"
            for f in (master, copy1, copy2, bad_ext):
                f.write_bytes(b"placeholder")

            res = model.validate_legacy_import_inputs(
                str(master),
                [str(copy1), str(copy1), str(copy2)],
                slug="Smartboard-V1",
                prefix="sb",
                into_existing=False,
            )
            self.assertEqual(res.master_path, master)
            self.assertEqual(res.client_copies, (copy1, copy2))
            self.assertEqual(res.slug, "smartboard-v1")
            self.assertEqual(res.prefix, "SB")
            self.assertFalse(res.into_existing)

            with self.assertRaises(UserError):
                model.validate_legacy_import_inputs("", [])
            with self.assertRaises(UserError):
                model.validate_legacy_import_inputs(str(bad_ext), [])
            with self.assertRaises(UserError):
                model.validate_legacy_import_inputs(str(root / "missing.xlsx"), [])
            with self.assertRaises(UserError):
                model.validate_legacy_import_inputs(str(master), [str(bad_ext)])
            with self.assertRaises(UserError):
                model.validate_legacy_import_inputs(str(master), [], into_existing=True)
            with self.assertRaises(UserError):
                model.validate_legacy_import_inputs(str(master), [], prefix="TOOLONG")

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_start_screen_imports_cleanly(self) -> None:
        from compliance_agent.gui.screens import start as start_screen

        self.assertTrue(hasattr(start_screen, "StartScreen"))
        self.assertTrue(hasattr(start_screen, "ImportLegacyDialog"))


if __name__ == "__main__":
    unittest.main()
