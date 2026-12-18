"""Migration 0001: create the initial Compliance Agent v2 SQLite schema."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from importlib import resources


def execute_sql_script(conn: sqlite3.Connection, sql: str) -> None:
    """Execute multi-statement SQL inside the caller's active transaction.

    Unlike ``conn.executescript()``, this splits statements via
    ``sqlite3.complete_statement()`` and runs ``conn.execute()`` directly so
    SQLite does NOT implicitly COMMIT before starting, preserving rollback safety.
    """
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            stmt = buffer.strip()
            if stmt:
                conn.execute(stmt)
            buffer = ""
    trailing = buffer.strip()
    if trailing:
        conn.execute(trailing)


def apply(conn: sqlite3.Connection) -> None:
    """Apply ``schema_v1.sql`` and record initial database creation metadata."""
    schema_sql = (
        resources.files("compliance_agent.db")
        .joinpath("schema_v1.sql")
        .read_text(encoding="utf-8")
    )
    execute_sql_script(conn, schema_sql)
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('created_at', ?)",
        (created_at,),
    )
