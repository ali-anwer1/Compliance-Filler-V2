"""Non-Tk tests for Step 7.1 Settings model, API key status, and data-folder switching."""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from compliance_agent import ui
from compliance_agent.config import ProfileConfig, load_settings, save_settings
from compliance_agent.gui import model
from compliance_agent.gui.model import settings as settings_model
from compliance_agent.gui.model.settings import SettingsFormInput
from compliance_agent.llm import credentials
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.ui import UserError
from tests.helpers import CaptureUI, temp_data_env


class TestGuiSettingsModel(unittest.TestCase):
    def test_settings_model_does_not_import_tkinter(self) -> None:
        assert settings_model.__file__ is not None
        text = Path(settings_model.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", text)
        self.assertNotIn("from tkinter", text)

    def test_cloud_keys_and_key_status_with_memory_store(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            loaded = load_settings(data_paths.settings)
            extra = replace(
                loaded,
                profiles={
                    **loaded.profiles,
                    "openai_alt": ProfileConfig(
                        name="openai_alt",
                        provider="openai",
                        model="gpt-6-luna",
                        api_key_env="ALT_OPENAI_KEY",
                    ),
                },
            )
            keys = model.cloud_keys(extra)
            self.assertEqual(keys, {"OPENAI_API_KEY": "openai", "ALT_OPENAI_KEY": "openai_alt"})

            store = credentials.MemoryStore()
            with patch.object(credentials, "STORE", store):
                self.assertEqual(model.key_status("OPENAI_API_KEY", environ={}), "No key set yet.")
                env_only = model.key_status("OPENAI_API_KEY", environ={"OPENAI_API_KEY": "sk-env1234567890"})
                self.assertIn("environment variable", env_only)
                self.assertNotIn("sk-env1234567890", env_only)

                credentials.save("OPENAI_API_KEY", "sk-saved1234567890")
                saved_only = model.key_status("OPENAI_API_KEY", environ={})
                self.assertIn("Saved in Windows Credential Manager", saved_only)
                self.assertNotIn("sk-saved1234567890", saved_only)

                both = model.key_status("OPENAI_API_KEY", environ={"OPENAI_API_KEY": "sk-env1234567890"})
                self.assertIn("Saved in Windows Credential Manager", both)
                self.assertIn("ignored", both)

    def test_parse_and_format_name_lines(self) -> None:
        parsed = model.parse_name_lines(" Example Client ; \nexample client\n\nAlpha Corp;Beta Ltd ; ")
        self.assertEqual(parsed, ("Example Client", "Alpha Corp", "Beta Ltd"))
        self.assertEqual(model.format_name_lines(parsed), "Example Client\nAlpha Corp\nBeta Ltd")

    def test_apply_settings_form_round_trip_and_validation(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            current = load_settings(data_paths.settings)

            form = SettingsFormInput(
                default_profile="local",
                cloud_ok=False,
                verify_always=True,
                verify_profile="openai",
                redact_names_text="Example Client\nEC\nexample client",
                redact_keep_text="Alpha 100; Beta 200",
                redact_drop_images=False,
                redact_llm_profile="local",
                profile_models={"openai": "gpt-6-pro", "local": "qwen3:8b"},
                show_mock=True,
            )
            updated = model.apply_settings_form(current, form)
            save_settings(data_paths.settings, updated)
            reloaded = load_settings(data_paths.settings)

            self.assertEqual(reloaded.default_profile, "local")
            self.assertFalse(reloaded.client.cloud_ok)
            self.assertTrue(reloaded.verify.always)
            self.assertEqual(reloaded.verify.profile, "openai")
            self.assertEqual(reloaded.redact.names, ("Example Client", "EC"))
            self.assertEqual(reloaded.redact.keep, ("Alpha 100", "Beta 200"))
            self.assertFalse(reloaded.redact.drop_images)
            self.assertEqual(reloaded.redact.llm_profile, "local")
            self.assertEqual(reloaded.profiles["openai"].model, "gpt-6-pro")
            self.assertEqual(reloaded.profiles["local"].model, "qwen3:8b")
            # Untouched fields stay preserved.
            self.assertEqual(reloaded.profiles["local"].num_ctx, current.profiles["local"].num_ctx)
            self.assertEqual(reloaded.profiles["openai"].api_key_env, current.profiles["openai"].api_key_env)

            # D19: cloud profile must never be used as the redaction helper.
            with self.assertRaises(UserError):
                model.apply_settings_form(
                    current,
                    SettingsFormInput(
                        default_profile="openai",
                        cloud_ok=True,
                        verify_always=False,
                        verify_profile="",
                        redact_names_text="",
                        redact_keep_text="",
                        redact_drop_images=True,
                        redact_llm_profile="openai",
                        profile_models={"openai": "gpt-6-luna"},
                    ),
                )

            with self.assertRaises(UserError):
                model.apply_settings_form(
                    current,
                    SettingsFormInput(
                        default_profile="missing",
                        cloud_ok=True,
                        verify_always=False,
                        verify_profile="",
                        redact_names_text="",
                        redact_keep_text="",
                        redact_drop_images=True,
                        redact_llm_profile="",
                        profile_models={},
                    ),
                )

            with self.assertRaises(UserError):
                model.apply_settings_form(
                    current,
                    SettingsFormInput(
                        default_profile="openai",
                        cloud_ok=True,
                        verify_always=False,
                        verify_profile="missing",
                        redact_names_text="",
                        redact_keep_text="",
                        redact_drop_images=True,
                        redact_llm_profile="",
                        profile_models={},
                    ),
                )

            with self.assertRaises(UserError):
                model.apply_settings_form(
                    current,
                    SettingsFormInput(
                        default_profile="openai",
                        cloud_ok=True,
                        verify_always=False,
                        verify_profile="",
                        redact_names_text="",
                        redact_keep_text="",
                        redact_drop_images=True,
                        redact_llm_profile="",
                        profile_models={"openai": "   "},
                    ),
                )

    def test_plan_data_folder_switch(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            with self.assertRaises(UserError):
                model.plan_data_folder_switch(data_paths.root, data_paths.root)

            empty_target = root / "fresh_data"
            plan_empty = model.plan_data_folder_switch(data_paths.root, empty_target)
            self.assertFalse(plan_empty.is_existing_db)
            self.assertFalse(plan_empty.is_onedrive)
            self.assertIn("Create a new empty database", plan_empty.summary)

            existing_target = root / "existing_data"
            with ui.use(CaptureUI()):
                init_data_folder(existing_target, save_location_file=False, location_file=location_file)
            plan_existing = model.plan_data_folder_switch(data_paths.root, existing_target)
            self.assertTrue(plan_existing.is_existing_db)
            self.assertIn("Open the existing database", plan_existing.summary)

            onedrive_target = root / "OneDrive" / "Compliance"
            plan_od = model.plan_data_folder_switch(data_paths.root, onedrive_target)
            self.assertTrue(plan_od.is_onedrive)


if __name__ == "__main__":
    unittest.main()
