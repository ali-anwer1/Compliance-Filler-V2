"""Tests for compliance_agent.ui."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from compliance_agent import db, ui
from compliance_agent.db import repo_categories, repo_library, repo_products, repo_specs
from compliance_agent.domain import AttributeDraft, TypedRequirementInput
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.projects import create_typed_project
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import CaptureUI, temp_data_env


class TestUI(unittest.TestCase):
    def test_use_scopes_and_restores_nested_ui(self) -> None:
        outer = CaptureUI()
        inner = CaptureUI()
        baseline = ui.current()

        with ui.use(outer):
            self.assertIs(ui.current(), outer)
            ui.say("outer", "msg")
            with ui.use(inner):
                self.assertIs(ui.current(), inner)
                ui.say("inner")
            self.assertIs(ui.current(), outer)
            ui.say("after")

        self.assertIs(ui.current(), baseline)
        self.assertEqual(outer.messages, ["outer msg\n", "after\n"])
        self.assertEqual(inner.messages, ["inner\n"])

    def test_confirm_progress_output_file_and_cancelled(self) -> None:
        cap = CaptureUI(answers=[True, False], cancel_after=1)
        with ui.use(cap):
            self.assertTrue(ui.confirm("Proceed?"))
            self.assertFalse(ui.confirm("Delete?"))
            ui.progress(2, 5, "item.pdf")
            returned = ui.output_file("backup", "tmp/backup.db")
            self.assertFalse(ui.cancelled())
            self.assertTrue(ui.cancelled())

        self.assertEqual(cap.questions, ["Proceed?", "Delete?"])
        self.assertEqual(cap.progress_events, [(2, 5, "item.pdf")])
        self.assertEqual(returned, Path("tmp/backup.db"))
        self.assertEqual(cap.files, [("backup", Path("tmp/backup.db"))])

    def test_console_ui_eof_defaults_to_false(self) -> None:
        console = ui.ConsoleUI()
        buf = io.StringIO()
        with patch("builtins.input", side_effect=EOFError), redirect_stdout(buf):
            self.assertFalse(console.confirm("Continue?"))
        self.assertFalse(console.cancelled())

    def test_user_error_preserves_message(self) -> None:
        err = ui.UserError("Library is not reviewed yet.")
        self.assertEqual(str(err), "Library is not reviewed yet.")

    def test_cli_redirected_cp1252_handles_unicode_arrows(self) -> None:
        with temp_data_env() as (_root, paths, loc):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=paths.root, location_file=loc)
                conn = db.open_db(paths, daily_backup=False)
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
                                    default_priority="Mandatory",
                                    look_for="Diagonal size",
                                    keywords="inch",
                                    exclude="",
                                    mapping="",
                                    sort_order=10,
                                )
                            ],
                        )
                        repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                        prod = repo_products.create_product(conn, category_id=cat.id, model="Model-A", brand="Alpha")
                        repo_specs.insert_spec_values(
                            conn,
                            product_id=prod.id,
                            datasheet_id=None,
                            run_id=None,
                            attr_id_to_db={attrs[0].attr_id: attrs[0].id},
                            rows=[
                                ValidatedSpecRow(
                                    model="Model-A",
                                    attr_id="SB-A01",
                                    value=75,
                                    value_text="75",
                                    num=75.0,
                                    num2=None,
                                    yes_no=None,
                                    stated=1,
                                    source="p.1",
                                    page=1,
                                    quote="75 inch",
                                    options="",
                                    review="auto",
                                )
                            ],
                        )
                finally:
                    conn.close()
                create_typed_project(
                    "smartboard",
                    "Demo",
                    [TypedRequirementInput("SB-A01", 75, None, "Mandatory")],
                    data_dir=paths.root,
                    location_file=loc,
                )

            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "cp1252"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "compliance_agent",
                    "rank",
                    "--category",
                    "smartboard",
                    "Demo",
                    "--data-dir",
                    str(paths.root),
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
            self.assertNotIn("UnicodeEncodeError", proc.stderr)
            self.assertIn("Model-A", proc.stdout)


if __name__ == "__main__":
    unittest.main()
