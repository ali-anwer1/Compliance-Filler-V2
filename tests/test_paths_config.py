"""Tests for compliance_agent.paths and compliance_agent.config."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from compliance_agent import config, paths
from compliance_agent.ui import UserError
from tests.helpers import temp_data_env


class TestPaths(unittest.TestCase):
    def test_default_data_dir_outside_documents_and_userprofile(self) -> None:
        d = paths.default_data_dir()
        self.assertEqual(d.name, "Compliance Agent Data")
        if os.name == "nt":
            self.assertNotIn("Documents", d.parts)
            user_profile = os.environ.get("USERPROFILE", "")
            if user_profile:
                self.assertFalse(d.is_relative_to(Path(user_profile)))

    def test_resolution_priority_explicit_env_saved_default(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            saved_dir = root / "saved_dir"
            env_dir = root / "env_dir"
            explicit_dir = root / "explicit_dir"

            # Without location.toml or env, falls back to default_data_dir().
            self.assertEqual(
                paths.resolve_data_dir(location_file=location_file),
                paths.default_data_dir().resolve(),
            )

            # Saved location.toml beats default.
            paths.save_location(saved_dir, location_file=location_file)
            self.assertEqual(
                paths.resolve_data_dir(location_file=location_file),
                saved_dir.resolve(),
            )

            # Env var beats location.toml.
            os.environ[paths.ENV_DATA_DIR] = str(env_dir)
            self.assertEqual(
                paths.resolve_data_dir(location_file=location_file),
                env_dir.resolve(),
            )

            # Explicit argument beats env var and location.toml.
            self.assertEqual(
                paths.resolve_data_dir(explicit_dir, location_file=location_file),
                explicit_dir.resolve(),
            )

    def test_bad_location_toml_raises_user_error(self) -> None:
        with temp_data_env() as (_root, _data_paths, location_file):
            location_file.parent.mkdir(parents=True, exist_ok=True)
            location_file.write_text("data_dir = [unclosed", encoding="utf-8")
            with self.assertRaises(UserError):
                paths.read_saved_location(location_file)

            location_file.write_text('other = "x"\n', encoding="utf-8")
            with self.assertRaises(UserError):
                paths.read_saved_location(location_file)

    def test_ensure_layout_creates_all_subdirs_and_handles_os_error(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            created = paths.ensure_layout(data_paths)
            self.assertIn(data_paths.root, created)
            for sub in data_paths.all_dirs():
                self.assertTrue(sub.is_dir())
                self.assertIn(sub, created)

            # Second call is idempotent.
            self.assertEqual(paths.ensure_layout(data_paths), ())

            with patch.object(Path, "mkdir", side_effect=PermissionError("denied")):
                bad_paths = paths.DataPaths(root=data_paths.root / "unwritable")
                with self.assertRaises(UserError):
                    paths.ensure_layout(bad_paths)


class TestConfig(unittest.TestCase):
    def test_write_and_load_default_settings(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            paths.ensure_layout(data_paths)
            self.assertTrue(config.write_default_settings(data_paths.settings))
            self.assertFalse(config.write_default_settings(data_paths.settings))

            loaded = config.load_settings(data_paths.settings)
            self.assertEqual(loaded.default_profile, "openai")
            self.assertTrue(loaded.client.cloud_ok)
            self.assertEqual(loaded.redact.llm_profile, "local")
            self.assertEqual(loaded.get_profile().provider, "openai")
            self.assertEqual(loaded.get_profile("local").provider, "ollama")
            self.assertEqual(loaded.get_profile("mock").provider, "mock")

    def test_invalid_settings_raise_user_error(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            paths.ensure_layout(data_paths)
            with self.assertRaises(UserError):
                config.load_settings(data_paths.settings)

            data_paths.settings.write_text(
                'default_profile = "missing"\n[profiles.mock]\nprovider = "mock"\n',
                encoding="utf-8",
            )
            with self.assertRaises(UserError):
                config.load_settings(data_paths.settings)

            data_paths.settings.write_text(
                'default_profile = "bad"\n[profiles.bad]\nprovider = "azure"\n',
                encoding="utf-8",
            )
            with self.assertRaises(UserError):
                config.load_settings(data_paths.settings)


if __name__ == "__main__":
    unittest.main()
