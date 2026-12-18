"""Tests for tools/check_publish.py privacy scanner."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.services.init_cmd import init_data_folder
from tests.helpers import CaptureUI
from tools import check_publish


class TestCheckPublish(unittest.TestCase):
    def test_clean_repo_passes_and_skips_ignored_folders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "src.py").write_text(
                'EMAIL = "user@example.com"\n',
                encoding="utf-8",
            )
            # Files inside reference/ and .venv/ must be ignored.
            (repo / "reference").mkdir()
            (repo / "reference" / "secret.txt").write_text(
                "sk-" + "a" * 24 + "\n",
                encoding="utf-8",
            )
            (repo / ".venv").mkdir()
            (repo / ".venv" / "leak.txt").write_text(
                "someone" + "@private-domain.invalid\n",
                encoding="utf-8",
            )

            errors, warnings, file_count, _term_count = check_publish.check_repo(
                repo_root=repo,
                data_dir=None,
                include_os_user=False,
            )
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])
            self.assertEqual(file_count, 1)

    def test_detects_patterns_and_private_names_from_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            data_dir = root / "data"

            with ui.use(CaptureUI()):
                init_data_folder(data_dir, save_location_file=False)

            (data_dir / "settings.toml").write_text(
                'default_profile = "mock"\n'
                '[redact]\nnames = ["Acme Holdings"]\n'
                '[profiles.mock]\nprovider = "mock"\n',
                encoding="utf-8",
            )
            conn = db.open_db(
                data_paths := check_publish_paths(data_dir),
                daily_backup=False,
            )
            try:
                now = db.now_iso()
                with db.transaction(conn):
                    cat_id = conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('sb', 'Smartboard', 'SB', ?)",
                        (now,),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO projects(category_id, name, prepared_by, source, created_at, updated_at) "
                        "VALUES (?, 'Secret Tender Nine', 'Alex Reviewer', 'pdf', ?, ?)",
                        (cat_id, now, now),
                    )
            finally:
                conn.close()

            # Build synthetic violations dynamically so this test file itself stays clean.
            fake_key = "sk-" + "x" * 24
            fake_path = "C:" + "\\Users\\" + "somebody\\notes.txt"
            fake_email = "contact" + "@private-corp.invalid"
            fake_ic = "900101" + "-10-" + "1234"
            fake_phone = "012-" + "345 6789"
            (repo / "leaky.py").write_text(
                "\n".join([
                    fake_key,
                    fake_path,
                    fake_email,
                    fake_ic,
                    fake_phone,
                    "Acme Holdings",
                    "Secret Tender Nine",
                    "Alex Reviewer",
                ]) + "\n",
                encoding="utf-8",
            )

            errors, _warnings, _count, _terms = check_publish.check_repo(
                repo_root=repo,
                data_dir=data_dir,
                include_os_user=False,
            )
            joined = "\n".join(errors)
            self.assertIn("API key", joined)
            self.assertIn("local Windows path", joined)
            self.assertIn("e-mail address", joined)
            self.assertIn("IC number", joined)
            self.assertIn("phone number", joined)
            self.assertIn("Acme Holdings", joined)
            self.assertIn("Secret Tender Nine", joined)
            self.assertIn("Alex Reviewer", joined)

    def test_fictional_tester_placeholder_is_exempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            data_dir = root / "data"

            with ui.use(CaptureUI()):
                init_data_folder(data_dir, save_location_file=False)

            conn = db.open_db(check_publish_paths(data_dir), daily_backup=False)
            try:
                now = db.now_iso()
                with db.transaction(conn):
                    cat_id = conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('sb', 'Smartboard', 'SB', ?)",
                        (now,),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO projects(category_id, name, prepared_by, source, created_at, updated_at) "
                        "VALUES (?, 'Dummy Tender', 'Tester', 'pdf', ?, ?)",
                        (cat_id, now, now),
                    )
            finally:
                conn.close()

            (repo / "guide.md").write_text(
                "Prepared by Tester for Dummy Tender.\n",
                encoding="utf-8",
            )
            errors, _warnings, _count, _terms = check_publish.check_repo(
                repo_root=repo,
                data_dir=data_dir,
                include_os_user=False,
            )
            self.assertEqual(errors, [])

    def test_ee08_pdf_text_scanned_with_pymupdf_and_handoff_gitignored(self) -> None:
        from tests.helpers import make_pdf

        gi = (Path(__file__).resolve().parent.parent / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("Claude outputs/", gi)
        self.assertIn("Compliance_Agent_Handoff.pdf", gi)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            data_dir = root / "empty_data"
            pdf_path = repo / "sample.pdf"
            make_pdf(
                pdf_path,
                [[
                    "Confidential contact: " + "secret.leak" + "@" + "privatecorp.test",
                    "Local path " + "C:\\" + "Users" + "\\someone\\secret.txt",
                ]],
            )
            errors, _warnings, _count, _terms = check_publish.check_repo(
                repo_root=repo,
                data_dir=data_dir,
                include_os_user=False,
            )
            joined = "\n".join(errors)
            self.assertIn("e-mail address", joined)
            self.assertIn("local Windows path", joined)


def check_publish_paths(data_dir: Path):
    from compliance_agent.paths import DataPaths

    return DataPaths(root=data_dir)


if __name__ == "__main__":
    unittest.main()
