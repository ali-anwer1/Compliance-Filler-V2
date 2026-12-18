"""SQLite repository for field-level audit history in the ``changes`` table."""

from __future__ import annotations

import sqlite3

from compliance_agent.db.connect import now_iso
from compliance_agent.domain import ChangeRecord


def _row_to_change(row: sqlite3.Row) -> ChangeRecord:
    return ChangeRecord(
        id=int(row["id"]),
        at=str(row["at"]),
        who=str(row["who"]),
        entity=str(row["entity"]),
        entity_id=int(row["entity_id"]),
        field=str(row["field"]),
        old=row["old"],
        new=row["new"],
        why=str(row["why"]),
    )


def record_change(
    conn: sqlite3.Connection,
    *,
    entity: str,
    entity_id: int,
    field: str,
    old: str | None,
    new: str | None,
    who: str = "",
    why: str = "",
) -> int:
    """Append one field-level change record inside the caller's active transaction."""
    cur = conn.execute(
        "INSERT INTO changes(at, who, entity, entity_id, field, old, new, why) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (now_iso(), who, entity, entity_id, field, old, new, why),
    )
    return int(cur.lastrowid)


def list_changes(
    conn: sqlite3.Connection,
    *,
    entity: str | None = None,
    entity_id: int | None = None,
) -> list[ChangeRecord]:
    """Return recorded change rows filtered by optional ``entity`` and ``entity_id``."""
    clauses: list[str] = []
    params: list[object] = []
    if entity is not None:
        clauses.append("entity = ?")
        params.append(entity)
    if entity_id is not None:
        clauses.append("entity_id = ?")
        params.append(entity_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT id, at, who, entity, entity_id, field, old, new, why "
        f"FROM changes {where} ORDER BY id ASC",
        params,
    ).fetchall()
    return [_row_to_change(row) for row in rows]


def list_project_changes(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    rank_run_id: int | None = None,
) -> list[ChangeRecord]:
    """Return change history entries related to a project, its requirements, and snapshotted specs."""
    clauses = [
        "(entity = 'project' AND entity_id = ?)",
        "(entity = 'requirement' AND entity_id IN (SELECT id FROM requirements WHERE project_id = ?))",
    ]
    params: list[object] = [project_id, project_id]
    if rank_run_id is not None:
        clauses.append(
            "(entity = 'spec_value' AND entity_id IN ("
            "SELECT DISTINCT spec_value_id FROM results "
            "WHERE rank_run_id = ? AND spec_value_id IS NOT NULL))"
        )
        params.append(rank_run_id)
    rows = conn.execute(
        f"SELECT id, at, who, entity, entity_id, field, old, new, why "
        f"FROM changes WHERE {' OR '.join(clauses)} ORDER BY id ASC",
        params,
    ).fetchall()
    return [_row_to_change(row) for row in rows]
