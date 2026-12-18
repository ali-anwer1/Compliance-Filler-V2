"""Data folder initialization and manual database backup services."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from compliance_agent import ui
from compliance_agent.config import Settings, load_settings, write_default_settings
from compliance_agent.db import backup_db, open_db, restore_db, schema_version
from compliance_agent.paths import (
    DataPaths,
    ensure_layout,
    resolve_paths,
    save_location,
)
from compliance_agent.ui import UserError


@dataclass(frozen=True)
class InitResult:
    """Result returned by ``init_data_folder``."""

    paths: DataPaths
    created_dirs: tuple[Path, ...]
    settings_created: bool
    schema_version: int
    location_file: Path | None


@dataclass(frozen=True)
class BackupResult:
    """Result returned by ``backup_database``."""

    backup_path: Path
    schema_version: int


@dataclass(frozen=True)
class RestoreResult:
    """Result returned by ``restore_database``."""

    restored_db: Path
    backup_source: Path
    safety_backup_path: Path | None
    schema_version: int


@dataclass(frozen=True)
class GuiStartupState:
    """Resolved data paths, loaded settings, and current DB schema version for GUI startup."""

    paths: DataPaths
    settings: Settings
    schema_version: int


def init_data_folder(
    data_dir: Path | str | None = None,
    *,
    save_location_file: bool = True,
    location_file: Path | None = None,
) -> InitResult:
    """Create the data folder, starter ``settings.toml``, and migrated ``compliance.db``.

    Safe and idempotent when run against an existing data folder: existing files
    and settings are preserved, and any missing folders or pending migrations are
    applied.
    """
    paths = resolve_paths(data_dir, location_file=location_file)
    created_dirs = ensure_layout(paths)
    settings_created = write_default_settings(paths.settings, overwrite=False)

    conn = open_db(paths, auto_migrate=True, daily_backup=False)
    try:
        version = schema_version(conn)
    finally:
        conn.close()

    saved_location: Path | None = None
    if save_location_file:
        saved_location = save_location(paths.root, location_file=location_file)

    ui.say(f"Data folder ready: {paths.root}")
    if settings_created:
        ui.say(f"Created default settings: {paths.settings}")
        ui.output_file("settings", paths.settings)
    ui.say(f"Database ready (schema v{version}): {paths.db}")
    ui.output_file("database", paths.db)

    return InitResult(
        paths=paths,
        created_dirs=created_dirs,
        settings_created=settings_created,
        schema_version=version,
        location_file=saved_location,
    )


def backup_database(
    data_dir: Path | str | None = None,
    *,
    reason: str = "manual",
    location_file: Path | None = None,
) -> BackupResult:
    """Create a WAL-safe backup of ``compliance.db`` in ``backups/``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    if not paths.db.is_file():
        raise UserError(
            f"Database not found at {paths.db}. Run 'python -m compliance_agent init' first."
        )

    conn = open_db(paths, auto_migrate=False, daily_backup=False)
    try:
        version = schema_version(conn)
        backup_path = backup_db(conn, paths.backups, reason=reason)
    finally:
        conn.close()

    ui.say(f"Backup written: {backup_path}")
    ui.output_file("backup", backup_path)
    return BackupResult(backup_path=backup_path, schema_version=version)


def restore_database(
    backup_file: Path | str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    yes: bool = False,
) -> RestoreResult | None:
    """Restore ``compliance.db`` from ``backup_file`` after safety checks and confirmation (EE-03)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    backup_path = Path(backup_file).expanduser().resolve()
    if not backup_path.is_file():
        raise UserError(f"Backup file not found: {backup_path}")

    if not yes:
        prompt = (
            f"Replace '{paths.db}' with backup '{backup_path}'?\n"
            f"A safety backup of the current database will be saved in '{paths.backups}' first. [y/N]"
        )
        if not ui.confirm(prompt):
            ui.say("Restore cancelled.")
            return None

    safety_backup, restored_version = restore_db(paths, backup_path)
    if safety_backup is not None:
        ui.say(f"Saved pre-restore safety backup: {safety_backup}")
    ui.say(f"Database restored from {backup_path} (schema v{restored_version}): {paths.db}")
    ui.output_file("database", paths.db)
    return RestoreResult(
        restored_db=paths.db,
        backup_source=backup_path,
        safety_backup_path=safety_backup,
        schema_version=restored_version,
    )


def prepare_gui_startup(
    data_dir: Path | str | None = None,
    *,
    location_file: Path | None = None,
) -> GuiStartupState:
    """Validate data folder initialization, migrate/back up ``compliance.db``, and load ``settings.toml``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    if not paths.db.is_file():
        raise UserError(
            f"Database not found at {paths.db}. Initialize the data folder first."
        )
    settings = load_settings(paths.settings)
    conn = open_db(paths, auto_migrate=True, daily_backup=True)
    try:
        version = schema_version(conn)
    finally:
        conn.close()
    return GuiStartupState(paths=paths, settings=settings, schema_version=version)
