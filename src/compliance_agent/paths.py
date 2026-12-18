"""Data folder path resolution, layout creation, and location pointer persistence.

All user data (SQLite database, settings, datasheets, client PDFs, exports, AI
cache, logs, backups, bin, golden files) lives outside the git repository in a
user-chosen data folder. Only ``location.toml`` sits in the per-user AppData
directory so the app knows where the data folder is on startup.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from compliance_agent.ui import UserError

DEFAULT_DATA_DIR_NAME = "Compliance Agent Data"
ENV_DATA_DIR = "COMPLIANCE_AGENT_DATA_DIR"
APP_CONFIG_DIR_NAME = "Compliance Agent"
LOCATION_FILE_NAME = "location.toml"
EXCEL_MAX_PATH = 217  # Keep exported paths strictly under Excel's 218-character limit (W-09).

_FS_INVALID_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def clean_fs_name(label: str, *, default: str = "export", max_len: int = 80) -> str:
    """Sanitize a project or category name once consistently for both export and cleanup (W-09)."""
    cleaned = _FS_INVALID_RE.sub("_", (label or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if max_len > 0 and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned or default


def project_export_folder_name(label: str, *, default: str = "project", max_len: int = 80) -> str:
    """Sanitize a project export folder name with a stable hash suffix whenever cut or changed (X-05)."""
    raw = (label or "").strip()
    if not raw:
        return default
    base = clean_fs_name(raw, default=default, max_len=max_len)
    if base != raw:
        digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:6]
        prefix = base[: max(1, max_len - 7)].rstrip(" ._")
        return f"{prefix}_{digest}" if prefix else digest
    return base


def legacy_fs_names(label: str) -> tuple[str, ...]:
    """Return current and historical cleaned names so cleanup still finds older exports (W-09, X-05)."""
    raw = (label or "").strip()
    old_safe_name = (
        "".join(ch if ch not in '<>:"/\\|?*' else "_" for ch in raw).strip().rstrip(". ")
        or "client"
    )
    candidates = [
        project_export_folder_name(raw, default="project"),
        clean_fs_name(raw, default="project"),
        clean_fs_name(raw, default="export"),
        clean_fs_name(raw, default="client"),
        old_safe_name,
    ]
    return tuple(dict.fromkeys(c for c in candidates if c))


def default_data_dir() -> Path:
    """Return the default data folder path directly on the local disk.

    Placed outside ``Documents`` and ``%USERPROFILE%`` so cloud-sync tools such
    as OneDrive do not lock or conflict with the SQLite WAL database files.
    """
    if os.name == "nt":
        system_drive = os.environ.get("SystemDrive", "C:")
        return Path(system_drive + os.sep) / DEFAULT_DATA_DIR_NAME
    return Path.home() / DEFAULT_DATA_DIR_NAME


def default_location_file() -> Path:
    """Return the path to the per-user pointer file storing ``data_dir``."""
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return base / APP_CONFIG_DIR_NAME / LOCATION_FILE_NAME
    return Path.home() / ".config" / "compliance-agent" / LOCATION_FILE_NAME


@dataclass(frozen=True)
class DataPaths:
    """Every file and subfolder inside a Compliance Agent data folder."""

    root: Path

    @property
    def db(self) -> Path:
        return self.root / "compliance.db"

    @property
    def settings(self) -> Path:
        return self.root / "settings.toml"

    @property
    def gui_state(self) -> Path:
        return self.root / "gui_state.json"

    @property
    def datasheets(self) -> Path:
        return self.root / "datasheets"

    @property
    def client_docs(self) -> Path:
        return self.root / "client_docs"

    @property
    def exports(self) -> Path:
        return self.root / "exports"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def bin(self) -> Path:
        return self.root / "bin"

    @property
    def golden(self) -> Path:
        return self.root / "golden"

    @property
    def reference(self) -> Path:
        return self.root / "reference"

    def all_dirs(self) -> tuple[Path, ...]:
        """Return every standard subdirectory inside the data folder."""
        return (
            self.datasheets,
            self.client_docs,
            self.exports,
            self.cache,
            self.logs,
            self.backups,
            self.bin,
            self.golden,
            self.reference,
        )

    def category_datasheets(self, slug: str) -> Path:
        """Return ``datasheets/<slug>`` for a category."""
        return self.datasheets / slug

    def category_client_docs(self, slug: str) -> Path:
        """Return ``client_docs/<slug>`` (redacted client PDFs) for a category."""
        return self.client_docs / slug

    def category_incoming(self, slug: str) -> Path:
        """Return ``client_docs/<slug>/incoming`` (unredacted client originals)."""
        return self.client_docs / slug / "incoming"

    def category_reference(self, slug: str) -> Path:
        """Return ``reference/<slug>`` (optional legacy compliance reference sheets)."""
        return self.reference / slug

    def category_exports(self, slug: str) -> Path:
        """Return ``exports/<slug>`` for category-level exports (Library, Catalogue)."""
        return self.exports / slug

    def project_exports(self, slug: str, project_folder: str) -> Path:
        """Return ``exports/<slug>/<project_folder>`` for project-level exports."""
        return self.exports / slug / project_folder

    def run_log_dir(self, command: str, run_tag: str) -> Path:
        """Return ``logs/<command>/<YYYY-MM>/<run_tag>`` for a run's artifacts.

        # ported from legacy common.run_folder
        """
        month = f"{run_tag[:4]}-{run_tag[4:6]}" if re.match(r"^\d{8}-", run_tag) else "other"
        return self.logs / command / month / run_tag


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write ``content`` to ``path`` via a temp file in the same directory + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_path, path)
    except Exception:
        # Clean up any leftover temp file before propagating the failure.
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_saved_location(location_file: Path | None = None) -> Path | None:
    """Read the saved data folder from ``location.toml``, or None if not created yet."""
    target = location_file or default_location_file()
    if not target.is_file():
        return None
    try:
        raw = target.read_text(encoding="utf-8")
        data = tomllib.loads(raw)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UserError(
            f"Could not read data folder location from {target}: {exc}. "
            "Fix or delete that file, or pass --data-dir."
        ) from exc

    value = data.get("data_dir")
    if not isinstance(value, str) or not value.strip():
        raise UserError(
            f"Location file {target} is missing a valid 'data_dir' string. "
            "Fix or delete that file, or run 'init --dir <folder>'."
        )
    return Path(value.strip()).expanduser()


def save_location(data_dir: Path, location_file: Path | None = None) -> Path:
    """Persist ``data_dir`` atomically into ``location.toml`` and return its path."""
    target = location_file or default_location_file()
    resolved = str(data_dir.expanduser().resolve())
    # json.dumps produces a valid TOML basic string with backslashes properly escaped.
    body = (
        "# Location of the Compliance Agent data folder.\n"
        f"data_dir = {json.dumps(resolved)}\n"
    )
    try:
        atomic_write_text(target, body)
    except OSError as exc:
        raise UserError(f"Could not save data folder location to {target}: {exc}") from exc
    return target


def resolve_data_dir_with_source(
    explicit: Path | str | None = None,
    *,
    location_file: Path | None = None,
) -> tuple[Path, str]:
    """Return ``(resolved_path, source)`` where ``source`` is ``explicit``, ``env``, ``saved``, or ``default`` (EE-09)."""
    if explicit is not None:
        text = str(explicit).strip()
        if not text:
            raise UserError("Data folder path cannot be empty.")
        return Path(text).expanduser().resolve(), "explicit"

    env_val = os.environ.get(ENV_DATA_DIR, "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve(), "env"

    saved = read_saved_location(location_file)
    if saved is not None:
        return saved.resolve(), "saved"

    return default_data_dir().resolve(), "default"


def resolve_data_dir(
    explicit: Path | str | None = None,
    *,
    location_file: Path | None = None,
) -> Path:
    """Resolve the active data folder in priority order:

    1. Explicit path argument (CLI ``--data-dir`` / ``--dir`` or function parameter)
    2. ``COMPLIANCE_AGENT_DATA_DIR`` environment variable
    3. Saved ``location.toml`` pointer
    4. Default local-disk folder (``C:\\Compliance Agent Data`` on Windows)
    """
    return resolve_data_dir_with_source(explicit, location_file=location_file)[0]


def resolve_paths(
    explicit: Path | str | None = None,
    *,
    location_file: Path | None = None,
) -> DataPaths:
    """Resolve the active data folder and wrap it in a ``DataPaths`` object."""
    return DataPaths(root=resolve_data_dir(explicit, location_file=location_file))


def ensure_layout(paths: DataPaths) -> tuple[Path, ...]:
    """Create the data folder root and all standard subdirectories if missing.

    Returns a tuple containing only the directories newly created by this call.
    Raises ``UserError`` with a clear message if the path is not writable.
    """
    created: list[Path] = []
    try:
        for directory in (paths.root, *paths.all_dirs()):
            if not directory.exists():
                directory.mkdir(parents=True, exist_ok=True)
                created.append(directory)
    except OSError as exc:
        raise UserError(
            f"Cannot create data folder at {paths.root}: {exc}. "
            "Choose a writable folder with --dir <path>."
        ) from exc
    return tuple(created)
