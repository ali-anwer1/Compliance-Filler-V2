"""Pure-Python GUI model for Settings, API key status, and data-folder switching.

# ported from legacy gui/dialogs.py (cloud_keys, key_status)
ZERO tkinter imports so all validation and formatting can be tested without a display.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping, Sequence

from compliance_agent.config import ClientConfig, RedactConfig, Settings, VerifyConfig
from compliance_agent.gui.model.common import is_onedrive_path
from compliance_agent.llm import credentials
from compliance_agent.paths import DataPaths
from compliance_agent.ui import UserError


def cloud_keys(settings: Settings) -> dict[str, str]:
    """Return ``{api_key_env: first_profile_name}`` for configured OpenAI cloud profiles."""
    out: dict[str, str] = {}
    for name, prof in settings.profiles.items():
        if prof.provider.casefold() == "openai":
            env_name = prof.api_key_env.strip() or "OPENAI_API_KEY"
            out.setdefault(env_name, name)
    return out


def key_status(env_name: str, *, environ: Mapping[str, str] | None = None) -> str:
    """Return a plain-English description of where ``env_name`` is currently stored."""
    env_map = environ if environ is not None else os.environ
    saved = credentials.get(env_name)
    env_val = env_map.get(env_name)
    if saved:
        msg = f"Saved in Windows Credential Manager ({credentials.masked(saved)}) – this one is used."
        if env_val:
            msg += f"\nThe environment variable {env_name} is also set ({credentials.masked(env_val)}) – it is ignored."
        return msg
    if env_val:
        return f"No key saved here. The environment variable {env_name} is used ({credentials.masked(env_val)})."
    return "No key set yet."


def parse_name_lines(text: str) -> tuple[str, ...]:
    """Split multiline/semicolon-separated terms, strip, drop empties, and deduplicate case-insensitively."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in re.split(r"[\r\n;]+", text or ""):
        item = raw.strip()
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return tuple(out)


def format_name_lines(values: Sequence[str]) -> str:
    """Format a sequence of redaction/keep terms as one line per entry."""
    return "\n".join(str(v) for v in values if str(v).strip())


def local_profile_names(settings: Settings) -> list[str]:
    """Return local profile names allowed as the D19 redaction helper (never cloud)."""
    names = [n for n, p in settings.profiles.items() if p.provider == "ollama"]
    current_llm = settings.redact.llm_profile.strip()
    if (
        current_llm
        and current_llm not in names
        and current_llm in settings.profiles
        and settings.profiles[current_llm].provider == "mock"
    ):
        names.append(current_llm)
    return names


@dataclass(frozen=True)
class SettingsFormInput:
    """Values collected from the Settings dialog before validation."""

    default_profile: str
    cloud_ok: bool
    verify_always: bool
    verify_profile: str
    redact_names_text: str
    redact_keep_text: str
    redact_drop_images: bool
    redact_llm_profile: str
    profile_models: Mapping[str, str]
    show_mock: bool = False


def apply_settings_form(current: Settings, form: SettingsFormInput) -> Settings:
    """Validate ``form`` and return an updated ``Settings`` dataclass without mutating ``current``."""
    default_profile = form.default_profile.strip()
    if not default_profile or default_profile not in current.profiles:
        available = ", ".join(sorted(current.profiles)) or "(none)"
        raise UserError(f"Default profile {default_profile!r} must be one of: {available}.")

    verify_profile = form.verify_profile.strip()
    if verify_profile and verify_profile not in current.profiles:
        raise UserError(f"Verifier profile {verify_profile!r} is not in configured profiles.")

    redact_llm = form.redact_llm_profile.strip()
    if redact_llm:
        if redact_llm not in current.profiles:
            raise UserError(f"Redaction helper profile {redact_llm!r} is not in configured profiles.")
        if current.profiles[redact_llm].provider == "openai":
            raise UserError("Redaction helper profile must be a local profile (never cloud).")

    updated_profiles = dict(current.profiles)
    for name, model_text in form.profile_models.items():
        if name not in updated_profiles:
            continue
        prof = updated_profiles[name]
        if prof.provider == "mock":
            continue
        cleaned_model = model_text.strip()
        if not cleaned_model:
            raise UserError(f"Profile {name!r}: model name cannot be empty.")
        updated_profiles[name] = replace(prof, model=cleaned_model)

    return Settings(
        default_profile=default_profile,
        client=ClientConfig(cloud_ok=bool(form.cloud_ok)),
        verify=VerifyConfig(always=bool(form.verify_always), profile=verify_profile),
        redact=RedactConfig(
            names=parse_name_lines(form.redact_names_text),
            keep=parse_name_lines(form.redact_keep_text),
            drop_images=bool(form.redact_drop_images),
            llm_profile=redact_llm,
        ),
        profiles=updated_profiles,
    )


@dataclass(frozen=True)
class DataFolderSwitchPlan:
    """Validated preview before switching the active external data folder."""

    target_dir: Path
    is_existing_db: bool
    is_onedrive: bool
    summary: str


def plan_data_folder_switch(current_dir: Path, target: Path | str) -> DataFolderSwitchPlan:
    """Validate and describe switching from ``current_dir`` to ``target``."""
    raw = str(target or "").strip()
    if not raw:
        raise UserError("Choose a folder path first.")
    resolved = Path(raw).expanduser().resolve()
    if resolved == Path(current_dir).expanduser().resolve():
        raise UserError("That folder is already the active data folder.")

    dp = DataPaths(root=resolved)
    existing_db = dp.db.is_file()
    onedrive = is_onedrive_path(resolved)
    action = (
        "Open the existing database and settings in:"
        if existing_db
        else "Create a new empty database and starter settings in:"
    )
    summary = (
        f"{action}\n{resolved}\n\n"
        "Files in your previous data folder are left untouched (nothing is moved or deleted)."
    )
    return DataFolderSwitchPlan(
        target_dir=resolved,
        is_existing_db=existing_db,
        is_onedrive=onedrive,
        summary=summary,
    )
