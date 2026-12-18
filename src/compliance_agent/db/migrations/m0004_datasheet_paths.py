"""Migration 0004: index ``datasheets`` by ``(category_id, rel_path)`` instead of ``sha256`` (W-10)."""

from __future__ import annotations

import sqlite3

from compliance_agent.db.migrations.m0001_initial import execute_sql_script

_MIGRATION_SQL = """
CREATE TABLE datasheets_v4 (
    id          INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    rel_path    TEXT NOT NULL,
    file_name   TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    pages       INTEGER NOT NULL DEFAULT 0,
    blank_pages TEXT NOT NULL DEFAULT '',
    added_at    TEXT NOT NULL,
    UNIQUE (category_id, rel_path)
);

INSERT INTO datasheets_v4 (
    id, category_id, rel_path, file_name, sha256, pages, blank_pages, added_at
)
SELECT
    id, category_id, rel_path, file_name, sha256, pages, blank_pages, added_at
FROM datasheets;

DROP TABLE datasheets;
ALTER TABLE datasheets_v4 RENAME TO datasheets;

CREATE INDEX idx_datasheets_cat_sha ON datasheets(category_id, sha256);
"""


def _datasheet_fk_columns(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Return ``(table_name, column_name)`` pairs with a foreign key referencing ``datasheets``."""
    refs: list[tuple[str, str]] = []
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    for trow in tables:
        tbl = str(trow["name"])
        if tbl == "datasheets":
            continue
        safe_tbl = tbl.replace('"', '""')
        for fk in conn.execute(f'PRAGMA foreign_key_list("{safe_tbl}")').fetchall():
            if str(fk["table"]).lower() == "datasheets":
                refs.append((tbl, str(fk["from"])))
    return refs


def _merge_duplicate_paths(conn: sqlite3.Connection) -> None:
    """Merge v3 ``datasheets`` rows sharing ``(category_id, rel_path)`` before rebuilding (X-01)."""
    dups = conn.execute(
        "SELECT category_id, rel_path FROM datasheets GROUP BY category_id, rel_path HAVING COUNT(*) > 1"
    ).fetchall()
    if not dups:
        return

    fk_cols = _datasheet_fk_columns(conn)
    for dup in dups:
        cat_id = int(dup["category_id"])
        rel_path = str(dup["rel_path"])
        # Prefer any row referenced by a non-deleted product; otherwise keep the newest row.
        candidates = conn.execute(
            """
            SELECT d.id,
                   EXISTS(
                       SELECT 1 FROM products p
                       WHERE p.current_datasheet_id = d.id AND p.deleted_at IS NULL
                   ) AS active_used,
                   d.added_at
            FROM datasheets d
            WHERE d.category_id = ? AND d.rel_path = ?
            ORDER BY active_used DESC, d.added_at DESC, d.id DESC
            """,
            (cat_id, rel_path),
        ).fetchall()
        keep_id = int(candidates[0]["id"])
        for drop_row in candidates[1:]:
            drop_id = int(drop_row["id"])
            for tbl, col in fk_cols:
                safe_tbl = tbl.replace('"', '""')
                safe_col = col.replace('"', '""')
                conn.execute(
                    f'UPDATE "{safe_tbl}" SET "{safe_col}" = ? WHERE "{safe_col}" = ?',
                    (keep_id, drop_id),
                )
            conn.execute("DELETE FROM datasheets WHERE id = ?", (drop_id,))


def apply(conn: sqlite3.Connection) -> None:
    """Rebuild ``datasheets`` with ``UNIQUE (category_id, rel_path)`` so identical PDFs stay separate."""
    _merge_duplicate_paths(conn)
    execute_sql_script(conn, _MIGRATION_SQL)
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        sample = [tuple(r) for r in fk_errors[:5]]
        raise sqlite3.IntegrityError(f"m0004 foreign_key_check failed: {sample}")
