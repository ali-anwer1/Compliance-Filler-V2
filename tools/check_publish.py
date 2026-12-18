"""Pre-commit / pre-publish privacy check for Compliance Agent v2.

# ported from legacy tools/sync_repo.py (--check mode)

Scans tracked/shareable repository files (skipping gitignored/dev folders such as
``.venv``, ``reference``, ``.git``, and ``FIRST_PROMPT.md``) for API keys, local
Windows user paths, e-mail addresses, IC/phone numbers, Excel author tags, and
private client/user names read from the active Compliance Agent data folder.

Usage:
    python tools/check_publish.py
    python tools/check_publish.py --data-dir "C:\\Compliance Agent Data"
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sqlite3
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = frozenset({
    ".git",
    ".venv",
    "reference",
    "__pycache__",
    "build",
    "dist",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "Claude outputs",
})

SKIP_GLOBS = (
    "*.pyc",
    "*.pyo",
    "*.egg-info",
    "*.egg-info/*",
    "~$*",
    "*.tmp",
    "*.bad.json",
    "FIRST_PROMPT.md",
    "Compliance_Agent_Handoff.pdf",
    "tests/mock/*",
)

TEXT_EXTS = frozenset({
    ".py",
    ".pyw",
    ".md",
    ".toml",
    ".sql",
    ".txt",
    ".ps1",
    ".dot",
    ".csv",
    ".json",
    ".ts",
    ".gitignore",
    "",
})

# Always an error in a published file.
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("local Windows path", re.compile(r"[A-Za-z]:[/\\]+Users[/\\]+[^/\\\s\"']+", re.I)),
    ("e-mail address", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("IC number", re.compile(r"\b\d{6}-\d{2}-\d{4}\b")),
    ("phone number", re.compile(r"(?<![\d.])(?:\+?60|0)1\d[- ]?\d{3,4}[- ]?\d{4}(?![\d.])")),
    ("document author", re.compile(r"<(?:dc:creator|cp:lastModifiedBy)>(?!openpyxl<)[^<]+<")),
)

# Agency-style words flagged as warnings in documentation/text files.
WARN_WORDS = ("Lembaga", "Jabatan", "Kementerian", "Majlis", "Agensi", "Universiti")

# Fictional placeholders known to belong to tests or documentation examples.
FICTIONAL = (
    "@example.com",
    "@example.org",
    "@users.noreply.github.com",
    "noreply@",
    "@contoh.gov.my",
    "@mdtk-khayalan.gov.my",
    "019-555 7781",
)
FICTIONAL_NAMES = ("Dummy Tender", "XYZ Corp", "Tester Project", "Tester", "Contoh")


def _is_skipped(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in parts):
        return True
    return any(
        fnmatch.fnmatch(part, pat) for part in parts for pat in SKIP_GLOBS
    ) or any(fnmatch.fnmatch(rel_posix, pat) for pat in SKIP_GLOBS)


def iter_repo_files(repo_root: Path) -> list[str]:
    """Return sorted relative POSIX paths of all shareable files in ``repo_root``."""
    files: list[str] = []
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(repo_root).as_posix()
        if not _is_skipped(rel):
            files.append(rel)
    return files


def _resolve_optional_data_dir(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit
    env_val = os.environ.get("COMPLIANCE_AGENT_DATA_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        loc = (
            (Path(appdata) if appdata else Path.home() / "AppData" / "Roaming")
            / "Compliance Agent"
            / "location.toml"
        )
    else:
        loc = Path.home() / ".config" / "compliance-agent" / "location.toml"
    if loc.is_file():
        try:
            data = tomllib.loads(loc.read_text(encoding="utf-8"))
            raw = data.get("data_dir")
            if isinstance(raw, str) and raw.strip():
                return Path(raw.strip()).expanduser()
        except (OSError, tomllib.TOMLDecodeError):
            pass
    default_dir = (
        Path(os.environ.get("SystemDrive", "C:") + os.sep) / "Compliance Agent Data"
        if os.name == "nt"
        else Path.home() / "Compliance Agent Data"
    )
    return default_dir if default_dir.is_dir() else None


def collect_private_terms(
    data_dir: Path | None = None,
    *,
    include_os_user: bool = True,
) -> list[str]:
    """Collect private client/user names from the data folder and OS user environment."""
    terms: list[str] = []

    if data_dir is not None and data_dir.is_dir():
        settings_path = data_dir / "settings.toml"
        if settings_path.is_file():
            try:
                cfg = tomllib.loads(settings_path.read_text(encoding="utf-8"))
                names = cfg.get("redact", {}).get("names", [])
                if isinstance(names, list):
                    terms.extend(str(n) for n in names)
            except (OSError, tomllib.TOMLDecodeError):
                pass

        client_docs = data_dir / "client_docs"
        if client_docs.is_dir():
            terms.extend(p.stem for p in client_docs.rglob("*.pdf"))

        db_path = data_dir / "compliance.db"
        if db_path.is_file():
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                has_projects = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'"
                ).fetchone()
                if has_projects:
                    for name, prepared_by, doc_name in conn.execute(
                        "SELECT name, prepared_by, document_name FROM projects"
                    ):
                        for val in (name, prepared_by, doc_name):
                            if val:
                                terms.append(str(val))
            except sqlite3.Error:
                pass
            finally:
                if conn is not None:
                    conn.close()

        gui_state = data_dir / "gui_state.json"
        if gui_state.is_file():
            try:
                state_data = json.loads(gui_state.read_text(encoding="utf-8"))
                prepared = state_data.get("prepared_by")
                if prepared:
                    terms.append(str(prepared))
            except (OSError, ValueError):
                pass

    cleaned: list[str] = []
    for raw in terms:
        item = raw.strip()
        if len(item) < 4:
            continue
        if any(f.casefold() in item.casefold() for f in FICTIONAL_NAMES):
            continue
        cleaned.append(item)

    if include_os_user:
        for env_key in ("USERNAME", "USER"):
            val = os.environ.get(env_key, "").strip()
            if len(val) >= 3 and val.casefold() not in ("root", "user"):
                cleaned.append(val)

    return sorted(set(cleaned), key=str.casefold)


def _read_searchable_text(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        try:
            with zipfile.ZipFile(path) as zf:
                parts = [
                    zf.read(name).decode("utf-8", "replace")
                    for name in zf.namelist()
                    if name.endswith(".xml")
                    and (
                        "sharedStrings" in name
                        or "/worksheets/" in name
                        or name.startswith("docProps/")
                        or "comments" in name
                    )
                ]
                return " ".join(parts)
        except (OSError, zipfile.BadZipFile):
            return None
    if suffix == ".pdf":
        try:
            import pymupdf
        except ImportError:
            try:
                import fitz as pymupdf  # type: ignore[no-redef]
            except ImportError:
                return None
        try:
            with pymupdf.open(path) as doc:
                if doc.needs_pass:
                    return None
                return "\n".join(page.get_text("text") or "" for page in doc)
        except Exception:
            return None
    if suffix not in TEXT_EXTS:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def scan_files(
    repo_root: Path,
    files: list[str],
    terms: list[str],
) -> tuple[list[str], list[str]]:
    """Scan ``files`` inside ``repo_root`` and return ``(errors, warnings)``."""
    errors: list[str] = []
    warnings: list[str] = []

    term_res = [(t, re.compile(rf"(?<!\w){re.escape(t)}(?!\w)", re.I)) for t in terms]
    warn_res = [(w, re.compile(rf"\b{w}\b", re.I)) for w in WARN_WORDS]

    for rel in files:
        text = _read_searchable_text(repo_root / rel)
        if text is None:
            if not rel.lower().endswith((".png", ".jpg", ".jpeg", ".ico")):
                warnings.append(f"{rel}: not searched (not text) – inspect manually")
            continue
        for lineno, line in enumerate(text.splitlines() or [text], 1):
            for what, rx in PATTERNS:
                for match in rx.finditer(line):
                    snippet = match.group(0)
                    if any(f.casefold() in snippet.casefold() for f in FICTIONAL):
                        continue
                    errors.append(f"{rel}:{lineno}: {what}: {snippet[:60]}")
            for term, rx in term_res:
                if rx.search(line):
                    errors.append(f"{rel}:{lineno}: private name: {term}")
            if rel.endswith((".md", ".toml", ".txt", ".csv")):
                for word, rx in warn_res:
                    if rx.search(line):
                        warnings.append(
                            f"{rel}:{lineno}: '{word}' – verify fictional: {line.strip()[:90]}"
                        )
    return errors, warnings


def check_repo(
    repo_root: Path = ROOT,
    data_dir: Path | None = None,
    *,
    include_os_user: bool = True,
) -> tuple[list[str], list[str], int, int]:
    """Run the full privacy check and return ``(errors, warnings, file_count, term_count)``."""
    resolved_data = _resolve_optional_data_dir(data_dir)
    files = iter_repo_files(repo_root)
    terms = collect_private_terms(resolved_data, include_os_user=include_os_user)
    errors, warnings = scan_files(repo_root, files, terms)
    return errors, warnings, len(files), len(terms)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check repository files for leaked secrets, local paths, or private names."
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Optional data folder path to collect private names from.",
    )
    args = parser.parse_args(argv)

    errors, warnings, file_count, term_count = check_repo(
        repo_root=ROOT,
        data_dir=args.data_dir,
    )
    print(
        f"Checked {file_count} file(s) against {term_count} private term(s) "
        "and API-key / path / e-mail / IC / phone / author patterns."
    )
    for w in warnings:
        print("  look:", w)
    if errors:
        print(f"\nFOUND {len(errors)} problem(s) – fix before committing:")
        for e in errors:
            print("  !", e)
        return 1
    print("OK – nothing private found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
