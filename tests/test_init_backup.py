"""Tests for init_cmd services, daily backups, and CLI commands."""

from __future__ import annotations

import sqlite3
import unittest

from compliance_agent import __main__ as cli
from compliance_agent import db, ui
from compliance_agent.services.init_cmd import backup_database, init_data_folder
from compliance_agent.ui import UserError
from tests.helpers import CaptureUI, temp_data_env


class TestInitAndBackup(unittest.TestCase):
    def test_init_creates_folder_settings_db_and_is_idempotent(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                res1 = init_data_folder(
                    data_paths.root,
                    save_location_file=True,
                    location_file=location_file,
                )

            self.assertEqual(res1.schema_version, db.LATEST_SCHEMA_VERSION)
            self.assertTrue(res1.settings_created)
            self.assertTrue(data_paths.db.is_file())
            self.assertTrue(data_paths.settings.is_file())
            self.assertTrue(location_file.is_file())

            # Edit settings.toml and verify a second init preserves user edits.
            data_paths.settings.write_text(
                data_paths.settings.read_text(encoding="utf-8") + "\n# custom edit\n",
                encoding="utf-8",
            )
            with ui.use(cap):
                res2 = init_data_folder(
                    data_paths.root,
                    save_location_file=False,
                    location_file=location_file,
                )
            self.assertFalse(res2.settings_created)
            self.assertEqual(res2.created_dirs, ())
            self.assertIn("# custom edit", data_paths.settings.read_text(encoding="utf-8"))

    def test_manual_and_daily_backups(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            # Missing DB raises UserError.
            with self.assertRaises(UserError):
                backup_database(data_paths.root, location_file=location_file)

            with ui.use(CaptureUI()):
                init_data_folder(
                    data_paths.root,
                    save_location_file=False,
                    location_file=location_file,
                )
                # Insert a category so we verify the backup holds real data.
                conn = db.open_db(data_paths, daily_backup=False)
                try:
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO categories(slug, label, id_prefix, created_at) "
                            "VALUES ('vc', 'Video Conferencing', 'VC', ?)",
                            (db.now_iso(),),
                        )
                finally:
                    conn.close()

                res = backup_database(
                    data_paths.root,
                    reason="check",
                    location_file=location_file,
                )

            self.assertTrue(res.backup_path.is_file())
            bconn = sqlite3.connect(res.backup_path)
            try:
                row = bconn.execute("SELECT slug FROM categories").fetchone()
                self.assertEqual(row[0], "vc")
            finally:
                bconn.close()

            # Daily backup runs once per day and prunes older daily backups.
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                p1 = db.maybe_daily_backup(conn, data_paths.backups, today="2026-11-29", keep_daily=2)
                p2 = db.maybe_daily_backup(conn, data_paths.backups, today="2026-11-29", keep_daily=2)
                p3 = db.maybe_daily_backup(conn, data_paths.backups, today="2026-11-30", keep_daily=2)
                p4 = db.maybe_daily_backup(conn, data_paths.backups, today="2026-12-01", keep_daily=2)
            finally:
                conn.close()

            self.assertIsNotNone(p1)
            self.assertIsNone(p2)
            self.assertIsNotNone(p3)
            self.assertIsNotNone(p4)
            daily_files = list(data_paths.backups.glob("compliance_*_daily*.db"))
            self.assertEqual(len(daily_files), 2)

    def test_cli_init_and_backup_smoke(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            cap = CaptureUI()
            with ui.use(cap):
                rc_init = cli.main(["init", "--dir", str(data_paths.root), "--no-save-location"])
                rc_back1 = cli.main(["--data-dir", str(data_paths.root), "backup"])
                rc_back2 = cli.main(["backup", "--data-dir", str(data_paths.root)])
            self.assertEqual(rc_init, 0)
            self.assertEqual(rc_back1, 0)
            self.assertEqual(rc_back2, 0)
            self.assertTrue(data_paths.db.is_file())
            self.assertEqual(len(list(data_paths.backups.glob("compliance_*_manual*.db"))), 2)

    def test_ee09_cli_prints_data_folder_default_notice_and_upgrade_notice(self) -> None:
        import os
        from unittest.mock import patch

        with temp_data_env() as (root, data_paths, location_file):
            # 1. With no --data-dir, no env var, and no saved location.toml -> prints data folder & default notice.
            os_env_clear = os.environ.pop("COMPLIANCE_AGENT_DATA_DIR", None)
            def_dir = root / "default_data"
            try:
                cap_def = CaptureUI()
                with (
                    patch("compliance_agent.paths.default_data_dir", return_value=def_dir),
                    patch("compliance_agent.paths.default_location_file", return_value=location_file),
                    ui.use(cap_def),
                ):
                    rc = cli.main(["init", "--no-save-location"])
                self.assertEqual(rc, 0)
                joined = "\n".join(cap_def.messages)
                self.assertIn(f"Using data folder: {def_dir.resolve()}", joined)
                self.assertIn("default location", joined.lower())

                # 2. Seed an older DB schema version (v3) + save location.toml -> prints folder + upgrade notice (no default notice).
                save_conn = sqlite3.connect(def_dir / "compliance.db")
                try:
                    save_conn.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
                    save_conn.commit()
                finally:
                    save_conn.close()
                from compliance_agent.paths import save_location
                save_location(def_dir, location_file=location_file)

                cap_up = CaptureUI()
                with (
                    patch("compliance_agent.paths.default_location_file", return_value=location_file),
                    ui.use(cap_up),
                ):
                    rc_up = cli.main(["backup"])
                self.assertEqual(rc_up, 0)
                joined_up = "\n".join(cap_up.messages)
                self.assertIn(f"Using data folder: {def_dir.resolve()}", joined_up)
                self.assertNotIn("default location", joined_up.lower())
                self.assertIn("upgraded", joined_up.lower())
                self.assertIn("v3", joined_up.lower())
            finally:
                if os_env_clear is not None:
                    os.environ["COMPLIANCE_AGENT_DATA_DIR"] = os_env_clear


if __name__ == "__main__":
    unittest.main()
