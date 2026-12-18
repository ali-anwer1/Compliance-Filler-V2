"""SQLite connection management, transactions, migrations, and WAL-safe backups."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Iterator, Sequence

from compliance_agent.db.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS, Migration
from compliance_agent.paths import DataPaths
from compliance_agent.ui import UserError

_SAFE_REASON_RE = re.compile(r"[^A-Za-z0-9._-]+")
_TX_DEPTH_LOCK = threading.Lock()
_TX_DEPTHS: dict[int, int] = {}
_LOCKED_MSG = "The database is in use by another window or command – try again."


def _is_locked_error(exc: BaseException) -> bool:
    """Return True when SQLite rejected an operation because the database is busy/locked."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def now_iso() -> str:
    """Return the current local time as an ISO 8601 string with timezone offset."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def record_run(
    conn: sqlite3.Connection,
    *,
    command: str,
    category_id: int | None,
    target: str,
    input_sha256: str,
    profile: str,
    provider: str,
    model: str,
    prompt_hash: str,
    cache_hit: bool,
    started_at: str,
    input_tokens: int = 0,
    cached_tokens: int = 0,
    output_tokens: int = 0,
    web_calls: int = 0,
    cost_usd: float = 0.0,
    log_dir: str = "",
) -> int:
    """Insert an AI run row; cached hits record zero tokens and zero cost."""
    hit = bool(cache_hit)
    cur = conn.execute(
        """
        INSERT INTO runs (
            command, category_id, target, input_sha256, profile, provider, model,
            prompt_hash, cache_hit, started_at, finished_at, status,
            input_tokens, cached_tokens, output_tokens, web_calls, cost_usd, log_dir
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', ?, ?, ?, ?, ?, ?)
        """,
        (
            command,
            category_id,
            target,
            input_sha256,
            profile,
            provider,
            model,
            prompt_hash,
            1 if hit else 0,
            started_at,
            now_iso(),
            0 if hit else input_tokens,
            0 if hit else cached_tokens,
            0 if hit else output_tokens,
            0 if hit else web_calls,
            0.0 if hit else cost_usd,
            log_dir,
        ),
    )
    return int(cur.lastrowid)


def _corrupt_db_error(db_path: Path, backups_dir: Path | None = None) -> UserError:
    bdir = backups_dir or (db_path.parent / "backups")
    return UserError(
        f"'{db_path}' is not a valid Compliance Agent database. "
        f"Restore a backup from '{bdir}' or move the damaged file aside before retrying."
    )


def connect_raw(db_path: Path, *, backups_dir: Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys, WAL mode, and explicit transactions."""
    if db_path.exists() and db_path.stat().st_size > 0:
        with db_path.open("rb") as fh:
            header = fh.read(16)
        if header != b"SQLite format 3\x00":
            raise _corrupt_db_error(db_path, backups_dir)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None gives full explicit control over BEGIN / COMMIT / SAVEPOINT.
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError as exc:
        conn.close()
        if _is_locked_error(exc):
            raise UserError(_LOCKED_MSG) from exc
        raise _corrupt_db_error(db_path, backups_dir) from exc
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise _corrupt_db_error(db_path, backups_dir) from exc
    except BaseException:
        conn.close()
        raise
    return conn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block inside a SQLite transaction (using SAVEPOINT when already nested)."""
    if conn.in_transaction:
        conn_id = id(conn)
        with _TX_DEPTH_LOCK:
            sp_id = _TX_DEPTHS.get(conn_id, 0) + 1
            _TX_DEPTHS[conn_id] = sp_id
        savepoint = f"sp_{sp_id}"
        try:
            conn.execute(f"SAVEPOINT {savepoint}")
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        except sqlite3.OperationalError as exc:
            if _is_locked_error(exc):
                raise UserError(_LOCKED_MSG) from exc
            raise
        finally:
            with _TX_DEPTH_LOCK:
                remaining = _TX_DEPTHS.get(conn_id, 1) - 1
                if remaining <= 0:
                    _TX_DEPTHS.pop(conn_id, None)
                else:
                    _TX_DEPTHS[conn_id] = remaining
    else:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if _is_locked_error(exc):
                raise UserError(_LOCKED_MSG) from exc
            raise
        try:
            yield conn
        except BaseException as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            if _is_locked_error(exc):
                raise UserError(_LOCKED_MSG) from exc
            raise
        else:
            try:
                conn.execute("COMMIT")
            except sqlite3.OperationalError as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if _is_locked_error(exc):
                    raise UserError(_LOCKED_MSG) from exc
                raise


def peek_schema_version(db_path: Path) -> int | None:
    """Inspect ``db_path`` schema version read-only without creating or altering files, or return None (EE-09)."""
    if not db_path.is_file() or db_path.stat().st_size < 16:
        return None
    try:
        with db_path.open("rb") as fh:
            if fh.read(16) != b"SQLite format 3\x00":
                return None
        conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error):
        return None
    try:
        return schema_version(conn)
    except (sqlite3.Error, UserError):
        return None
    finally:
        conn.close()


def schema_version(conn: sqlite3.Connection) -> int:
    """Return the database's ``meta.schema_version``, or ``0`` for an empty database."""
    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
    ).fetchone()
    if has_meta is None:
        return 0
    row = conn.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None:
        return 0
    try:
        return int(row["value"])
    except (TypeError, ValueError) as exc:
        raise UserError(
            f"Database metadata has an invalid schema_version ({row['value']!r})."
        ) from exc


def _sanitize_reason(reason: str) -> str:
    cleaned = _SAFE_REASON_RE.sub("-", reason.strip()).strip("-")
    return cleaned or "manual"


def _unique_backup_path(backups_dir: Path, stamp: str, safe_reason: str) -> Path:
    base = f"compliance_{stamp}_{safe_reason}"
    candidate = backups_dir / f"{base}.db"
    suffix = 2
    while candidate.exists():
        candidate = backups_dir / f"{base}_{suffix}.db"
        suffix += 1
    return candidate


def _prune_daily_backups(backups_dir: Path, keep_daily: int) -> None:
    if keep_daily <= 0:
        return
    daily_files = sorted(backups_dir.glob("compliance_*_daily*.db"))
    excess = len(daily_files) - keep_daily
    for old_file in daily_files[: max(0, excess)]:
        try:
            old_file.unlink()
        except OSError:
            pass


def backup_db(
    conn: sqlite3.Connection,
    backups_dir: Path,
    reason: str = "manual",
    *,
    keep_daily: int = 14,
) -> Path:
    """Create a consistent WAL-safe SQLite backup via ``conn.backup()`` and return its path."""
    backups_dir.mkdir(parents=True, exist_ok=True)
    safe_reason = _sanitize_reason(reason)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    dest = _unique_backup_path(backups_dir, stamp, safe_reason)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.name}.",
        suffix=".tmp",
        dir=str(backups_dir),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    dst_conn: sqlite3.Connection | None = None
    try:
        dst_conn = sqlite3.connect(tmp_path)
        conn.backup(dst_conn)
        dst_conn.close()
        dst_conn = None
        os.replace(tmp_path, dest)
    except Exception:
        if dst_conn is not None:
            try:
                dst_conn.close()
            except sqlite3.Error:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    if safe_reason == "daily":
        _prune_daily_backups(backups_dir, keep_daily)
    return dest


def migrate(
    conn: sqlite3.Connection,
    *,
    migrations: Sequence[Migration] = MIGRATIONS,
    backups_dir: Path | None = None,
) -> tuple[int, ...]:
    """Apply all pending migrations in order and return the applied version numbers."""
    if not migrations:
        return ()

    latest = migrations[-1].version
    current = schema_version(conn)
    if current > latest:
        raise UserError(
            f"This database uses schema version {current}, which is newer than this "
            f"program supports (v{latest}). Update Compliance Agent before opening it."
        )

    pending = [m for m in migrations if m.version > current]
    if not pending:
        return ()

    # Verify strict sequential numbering so a misnumbered migration never silently skips.
    expected = current + 1
    for step in pending:
        if step.version != expected:
            raise ValueError(
                f"Migration sequence error: expected v{expected}, found v{step.version} ({step.name})."
            )
        expected += 1

    # Always back up an existing non-empty database before altering its schema.
    if current > 0 and backups_dir is not None:
        backup_db(conn, backups_dir, reason=f"before-v{latest}")

    applied: list[int] = []
    for step in pending:
        if step.disable_foreign_keys:
            conn.execute("PRAGMA foreign_keys = OFF")
            try:
                with transaction(conn):
                    step.apply(conn)
                    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
                    if fk_errors:
                        sample = [tuple(r) for r in fk_errors[:5]]
                        raise sqlite3.IntegrityError(
                            f"Migration v{step.version} failed foreign_key_check: {sample}"
                        )
                    conn.execute(
                        "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (str(step.version),),
                    )
            finally:
                conn.execute("PRAGMA foreign_keys = ON")
        else:
            with transaction(conn):
                step.apply(conn)
                conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(step.version),),
                )
        applied.append(step.version)
    return tuple(applied)


def maybe_daily_backup(
    conn: sqlite3.Connection,
    backups_dir: Path,
    *,
    today: str | None = None,
    keep_daily: int = 14,
) -> Path | None:
    """Take a daily backup on the first open of each local calendar day."""
    day_str = today or date.today().isoformat()
    row = conn.execute(
        "SELECT value FROM meta WHERE key = 'last_backup_date'"
    ).fetchone()
    if row is not None and row["value"] == day_str:
        return None

    backup_path = backup_db(conn, backups_dir, reason="daily", keep_daily=keep_daily)
    with transaction(conn):
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('last_backup_date', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (day_str,),
        )
    return backup_path


def restore_db(paths: DataPaths, backup_file: Path) -> tuple[Path | None, int]:
    """Safely restore ``paths.db`` from ``backup_file`` using SQLite's online backup API (EE-03).

    Checks that ``backup_file`` is a readable, valid Compliance Agent SQLite database not newer
    than ``LATEST_SCHEMA_VERSION``, refuses while another connection holds a write lock, takes
    a safety backup of the current database first, removes stale ``-wal`` / ``-shm`` files, and
    copies via ``src.backup(dst)``.
    """
    backup_path = Path(backup_file).expanduser().resolve()
    if not backup_path.is_file():
        raise UserError(f"Backup file not found: {backup_path}")
    if paths.db.exists() and backup_path == paths.db.resolve():
        raise UserError("Choose a backup file rather than the active compliance.db itself.")
    if backup_path.stat().st_size < 16:
        raise UserError(f"'{backup_path}' is not a valid SQLite database backup.")
    with backup_path.open("rb") as fh:
        if fh.read(16) != b"SQLite format 3\x00":
            raise UserError(f"'{backup_path}' is not a valid SQLite database backup.")

    src_conn: sqlite3.Connection | None = None
    try:
        try:
            src_conn = sqlite3.connect(f"file:{backup_path.as_posix()}?mode=ro", uri=True)
            src_conn.row_factory = sqlite3.Row
        except sqlite3.DatabaseError:
            src_conn = sqlite3.connect(backup_path)
            src_conn.row_factory = sqlite3.Row

        try:
            check_row = src_conn.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise UserError(f"'{backup_path}' is not a valid SQLite database backup.") from exc
        if check_row is None or str(check_row[0]).casefold() != "ok":
            raise UserError(f"Backup file '{backup_path}' failed SQLite integrity verification.")

        try:
            src_ver = schema_version(src_conn)
        except sqlite3.DatabaseError as exc:
            raise UserError(f"Backup file '{backup_path}' has unreadable schema metadata.") from exc
        if src_ver <= 0:
            raise UserError(f"'{backup_path}' is not a Compliance Agent database backup (missing schema version).")
        if src_ver > LATEST_SCHEMA_VERSION:
            raise UserError(
                f"Backup file '{backup_path}' uses schema v{src_ver}, which is newer than this "
                f"program supports (v{LATEST_SCHEMA_VERSION}). Update Compliance Agent before restoring."
            )

        safety_backup: Path | None = None
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.backups.mkdir(parents=True, exist_ok=True)
        if paths.db.is_file():
            cur_valid_header = False
            if paths.db.stat().st_size >= 16:
                with paths.db.open("rb") as fh:
                    cur_valid_header = fh.read(16) == b"SQLite format 3\x00"
            if cur_valid_header:
                cur_conn = sqlite3.connect(paths.db, isolation_level=None)
                cur_conn.row_factory = sqlite3.Row
                try:
                    cur_conn.execute("PRAGMA busy_timeout = 150")
                    cur_conn.execute("BEGIN IMMEDIATE")
                    cur_conn.execute("ROLLBACK")
                    safety_backup = backup_db(cur_conn, paths.backups, reason="pre_restore")
                except sqlite3.OperationalError as exc:
                    if _is_locked_error(exc):
                        raise UserError(_LOCKED_MSG) from exc
                    raise
                except sqlite3.DatabaseError:
                    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
                    safety_backup = _unique_backup_path(paths.backups, stamp, "corrupt_before_restore")
                    shutil.copy2(paths.db, safety_backup)
                finally:
                    if cur_conn.in_transaction:
                        try:
                            cur_conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                    cur_conn.close()
            else:
                stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
                safety_backup = _unique_backup_path(paths.backups, stamp, "corrupt_before_restore")
                shutil.copy2(paths.db, safety_backup)

        for suffix in ("-wal", "-shm"):
            sidecar = paths.db.with_name(f"{paths.db.name}{suffix}")
            if sidecar.exists():
                try:
                    sidecar.unlink()
                except OSError as exc:
                    raise UserError(_LOCKED_MSG) from exc

        dst_conn = sqlite3.connect(paths.db, isolation_level=None)
        try:
            dst_conn.execute("PRAGMA busy_timeout = 150")
            try:
                dst_conn.execute("BEGIN IMMEDIATE")
                dst_conn.execute("ROLLBACK")
                src_conn.backup(dst_conn)
            except sqlite3.OperationalError as exc:
                if _is_locked_error(exc):
                    raise UserError(_LOCKED_MSG) from exc
                raise
        finally:
            dst_conn.close()
        for suffix in ("-wal", "-shm"):
            sidecar = paths.db.with_name(f"{paths.db.name}{suffix}")
            sidecar.unlink(missing_ok=True)
        return safety_backup, src_ver
    finally:
        if src_conn is not None:
            src_conn.close()


def open_db(
    paths: DataPaths,
    *,
    auto_migrate: bool = True,
    daily_backup: bool = True,
) -> sqlite3.Connection:
    """Open ``paths.db``, migrate to the latest schema, and run the daily backup check."""
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.backups.mkdir(parents=True, exist_ok=True)
    conn = connect_raw(paths.db, backups_dir=paths.backups)
    try:
        try:
            pre_existing = schema_version(conn) > 0
            if auto_migrate:
                migrate(conn, migrations=MIGRATIONS, backups_dir=paths.backups)
            if daily_backup and pre_existing:
                maybe_daily_backup(conn, paths.backups)
        except sqlite3.OperationalError as exc:
            if _is_locked_error(exc):
                raise UserError(_LOCKED_MSG) from exc
            raise _corrupt_db_error(paths.db, paths.backups) from exc
        except sqlite3.DatabaseError as exc:
            raise _corrupt_db_error(paths.db, paths.backups) from exc
    except BaseException:
        conn.close()
        raise
    return conn


__all__ = [
    "LATEST_SCHEMA_VERSION",
    "backup_db",
    "connect_raw",
    "maybe_daily_backup",
    "migrate",
    "now_iso",
    "open_db",
    "peek_schema_version",
    "record_run",
    "restore_db",
    "schema_version",
    "transaction",
]
