"""Non-Tk tests for client prompt compound-number fixes and Step 7.4 New Category screen helpers."""

from __future__ import annotations

import unittest

from compliance_agent.domain import Attribute
from compliance_agent.gui import model
from compliance_agent.llm.prompts import (
    build_client_prompt,
    build_verify_client_prompt,
    prompt_hash,
)
from compliance_agent.llm.schemas import client_schema
from tests.helpers import HAS_TKINTER


class TestClientPromptAndNewCategory(unittest.TestCase):
    def test_client_and_verify_prompts_cover_compound_axes(self) -> None:
        attrs = [
            Attribute(
                id=1,
                category_id=1,
                attr_id="SB-A01",
                section="Display",
                name="Horizontal resolution",
                unit="px",
                check_type="MIN",
                default_priority="Important",
                look_for="Horizontal pixels (first number in W x H, e.g. 3840 in 3840 x 2160)",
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
            ),
            Attribute(
                id=2,
                category_id=1,
                attr_id="SB-A02",
                section="Display",
                name="Vertical resolution",
                unit="px",
                check_type="MIN",
                default_priority="Important",
                look_for="Vertical pixels (second number in W x H, e.g. 2160 in 3840 x 2160)",
                keywords="",
                exclude="",
                mapping="",
                sort_order=20,
                added_in=1,
                retired_in=None,
                flag="",
                suggested_fix="",
                fix_state="",
                evidence="",
            ),
        ]
        prompt = build_client_prompt("Smartboard", attrs, text_mode=True)
        self.assertIn("3840 x 2160", prompt)
        self.assertIn("horizontal/width (3840)", prompt)
        self.assertIn("vertical/height (2160)", prompt)
        self.assertIn("Width, Height, and Depth", prompt)
        self.assertIn("horizontal vs vertical", prompt)
        self.assertIn("ATTRIBUTE LIST", prompt)
        self.assertIn("NEW-01", prompt)

        h1 = prompt_hash(prompt, client_schema(["SB-A01", "SB-A02"]), "gpt-6-luna|text|web=False")
        h2 = prompt_hash(prompt, client_schema(["SB-A01", "SB-A02"]), "gpt-6-luna|text|web=False")
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 8)

        verify_prompt = build_verify_client_prompt(
            [{"id": "SB-A02", "value": "3840", "client_wording": "Resolution: 3840 x 2160"}]
        )
        self.assertIn("horizontal used for vertical in 3840 x 2160", verify_prompt)

    def test_new_category_validation_and_formatting_helpers(self) -> None:
        self.assertEqual(model.category_slug("Document Camera"), "document-camera")
        self.assertEqual(model.default_id_prefix("document-camera"), "DC")
        self.assertEqual(model.default_id_prefix("smartboard"), "SM")

        # Duplicate slug detected, and uppercase slug flagged as invalid format.
        probs = model.new_category_problems(
            "Smartboard",
            "smartboard",
            "SB",
            "pdf",
            ["tender.pdf"],
            "",
            ["sheet.pdf"],
            ["smartboard"],
        )
        self.assertTrue(any("already exists" in p for p in probs))

        probs_upper = model.new_category_problems(
            "Smartboard",
            "SMARTBOARD",
            "SB",
            "pdf",
            ["tender.pdf"],
            "",
            ["sheet.pdf"],
            [],
        )
        self.assertTrue(any("lower-case" in p for p in probs_upper))

        # Typed requirements require >= 3 non-empty lines.
        probs_typed = model.new_category_problems(
            "Webcam",
            "webcam",
            "WC",
            "typed",
            [],
            "Line 1\nLine 2",
            ["cam.pdf"],
            [],
        )
        self.assertEqual(probs_typed, ["type at least 3 requirements, one per line (B)"])

        # Valid inputs return zero problems.
        ready = model.new_category_problems(
            "Webcam",
            "webcam",
            "WC",
            "pdf",
            ["client.pdf"],
            "",
            ["BrandA Cam.pdf", "BrandB Cam.pdf"],
            ["smartboard"],
        )
        self.assertEqual(ready, [])

        ds_rows = model.datasheet_rows(["BrandA Cam.pdf", "BrandB Cam.pdf"])
        self.assertIn("2 datasheet(s), 2 brand(s): BrandA, BrandB", model.brands_note(ds_rows))

        done_msg = model.NEW_CATEGORY_DONE.format(label="Webcam", rows=25, flagged=3)
        self.assertIn("Webcam", done_msg)
        self.assertIn("25 attributes, 3 flagged", done_msg)
        self.assertIn("Review → Library", done_msg)

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_new_category_screen_imports_cleanly(self) -> None:
        from compliance_agent.gui.screens import new_category as nc_screen

        self.assertTrue(hasattr(nc_screen, "NewCategoryScreen"))


if __name__ == "__main__":
    unittest.main()
