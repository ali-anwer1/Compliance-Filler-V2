"""SQLite repository for ``projects`` and ``project_products`` ticks (D62)."""

from __future__ import annotations

import sqlite3
from typing import Mapping, Sequence

from compliance_agent.db.connect import now_iso
from compliance_agent.db.repo_changes import record_change
from compliance_agent.domain import PROJECT_SOURCES, PROJECT_STAGES, RANK_ORDERS, Project, ProjectSummary
from compliance_agent.ui import UserError

_PROJECT_COLS = (
    "id, category_id, name, prepared_by, source, document_name, redacted_rel_path, "
    "received, reference_product_id, reference_note, library_version, rank_order, "
    "top_n, stage, created_at, updated_at, deleted_at"
)


def _row_to_project(row: sqlite3.Row) -> Project:
    ref_id = row["reference_product_id"]
    return Project(
        id=int(row["id"]),
        category_id=int(row["category_id"]),
        name=str(row["name"]),
        prepared_by=str(row["prepared_by"]),
        source=str(row["source"]),
        document_name=str(row["document_name"]),
        redacted_rel_path=str(row["redacted_rel_path"]),
        received=str(row["received"]),
        reference_product_id=int(ref_id) if ref_id is not None else None,
        reference_note=str(row["reference_note"]),
        library_version=int(row["library_version"]),
        rank_order=str(row["rank_order"]),
        top_n=int(row["top_n"]),
        stage=str(row["stage"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        deleted_at=row["deleted_at"],
    )


def create_project(
    conn: sqlite3.Connection,
    *,
    category_id: int,
    name: str,
    source: str,
    prepared_by: str = "",
    document_name: str = "",
    redacted_rel_path: str = "",
    received: str = "",
    reference_product_id: int | None = None,
    reference_note: str = "",
    library_version: int = 1,
    rank_order: str = "Mandatory first",
    top_n: int = 5,
    stage: str = "mapped",
) -> Project:
    """Insert a new active project row inside the caller's transaction."""
    clean_name = name.strip()
    if not clean_name:
        raise UserError("Give the project a name.")
    if source not in PROJECT_SOURCES:
        raise UserError(f"Invalid project source {source!r}.")
    if stage not in PROJECT_STAGES:
        raise UserError(f"Invalid project stage {stage!r}.")
    if rank_order not in RANK_ORDERS:
        raise UserError(f"Rank order must be one of {', '.join(RANK_ORDERS)}.")

    dup = get_project_by_name(conn, category_id, clean_name, include_deleted=False)
    if dup is not None:
        raise UserError(
            f"A project named {clean_name!r} already exists in this category – "
            "choose another name or open the existing project."
        )

    ts = now_iso()
    cur = conn.execute(
        """
        INSERT INTO projects (
            category_id, name, prepared_by, source, document_name, redacted_rel_path,
            received, reference_product_id, reference_note, library_version,
            rank_order, top_n, stage, created_at, updated_at, deleted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
        """,
        (
            category_id,
            clean_name,
            prepared_by.strip(),
            source,
            document_name.strip(),
            redacted_rel_path.strip(),
            received.strip(),
            reference_product_id,
            reference_note.strip(),
            int(library_version),
            rank_order,
            int(top_n),
            stage,
            ts,
            ts,
        ),
    )
    proj = get_project(conn, int(cur.lastrowid), include_deleted=True)
    assert proj is not None
    return proj


def get_project(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    include_deleted: bool = False,
) -> Project | None:
    """Fetch a project by primary key ID."""
    deleted_sql = "" if include_deleted else "AND deleted_at IS NULL"
    row = conn.execute(
        f"SELECT {_PROJECT_COLS} FROM projects WHERE id = ? {deleted_sql}",
        (project_id,),
    ).fetchone()
    return _row_to_project(row) if row is not None else None


def get_project_by_name(
    conn: sqlite3.Connection,
    category_id: int,
    name: str,
    *,
    include_deleted: bool = False,
) -> Project | None:
    """Fetch a project in ``category_id`` by case-insensitive (casefold) name."""
    clean = name.strip()
    if not clean:
        return None
    deleted_sql = "" if include_deleted else "AND deleted_at IS NULL"
    rows = conn.execute(
        f"SELECT {_PROJECT_COLS} FROM projects WHERE category_id = ? {deleted_sql} ORDER BY id DESC",
        (category_id,),
    ).fetchall()
    # Prefer an exact match first so legacy databases with accented-case pairs remain accessible.
    for row in rows:
        if str(row["name"]) == clean:
            return _row_to_project(row)
    target_cf = clean.casefold()
    for row in rows:
        if str(row["name"]).casefold() == target_cf:
            return _row_to_project(row)
    return None


def get_project_by_document(
    conn: sqlite3.Connection,
    category_id: int,
    document_name: str,
) -> Project | None:
    """Fetch the active project mapped from ``document_name`` (casefold-insensitive), if any."""
    clean = document_name.strip()
    if not clean:
        return None
    rows = conn.execute(
        f"SELECT {_PROJECT_COLS} FROM projects "
        "WHERE category_id = ? AND deleted_at IS NULL "
        "ORDER BY id DESC",
        (category_id,),
    ).fetchall()
    for row in rows:
        if str(row["document_name"]) == clean:
            return _row_to_project(row)
    target_cf = clean.casefold()
    for row in rows:
        if str(row["document_name"]).casefold() == target_cf:
            return _row_to_project(row)
    return None


def require_project(
    conn: sqlite3.Connection,
    category_id: int,
    name_or_id: str | int,
) -> Project:
    """Return an active project by ID or name, or raise ``UserError``."""
    proj = (
        get_project(conn, name_or_id)
        if isinstance(name_or_id, int)
        else get_project_by_name(conn, category_id, name_or_id)
    )
    if proj is None or proj.category_id != category_id:
        raise UserError(f"Project {name_or_id!r} was not found in this category.")
    return proj


def list_projects_using_product(
    conn: sqlite3.Connection,
    category_id: int,
    product_id: int,
) -> list[Project]:
    """Return active projects in ``category_id`` whose target or reference product is ``product_id`` (CR-03)."""
    rows = conn.execute(
        f"SELECT {_PROJECT_COLS} FROM projects "
        "WHERE category_id = ? AND reference_product_id = ? AND deleted_at IS NULL "
        "ORDER BY name COLLATE NOCASE, id",
        (category_id, product_id),
    ).fetchall()
    return [_row_to_project(row) for row in rows]


def list_projects(
    conn: sqlite3.Connection,
    category_id: int | None = None,
    *,
    include_deleted: bool = False,
) -> list[ProjectSummary]:
    """List projects with category metadata, reference model, and requirement/CHECK counts."""
    clauses: list[str] = []
    params: list[object] = []
    if category_id is not None:
        clauses.append("p.category_id = ?")
        params.append(category_id)
    if not include_deleted:
        clauses.append("p.deleted_at IS NULL")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT
            p.id, p.category_id, p.name, p.prepared_by, p.source, p.document_name,
            p.redacted_rel_path, p.received, p.reference_product_id, p.reference_note,
            p.library_version, p.rank_order, p.top_n, p.stage, p.created_at, p.updated_at, p.deleted_at,
            c.slug AS category_slug,
            c.label AS category_label,
            COALESCE(ref.model, '') AS reference_model,
            COUNT(r.id) AS requirement_count,
            SUM(CASE WHEN UPPER(TRIM(r.check_note)) LIKE 'CHECK:%' THEN 1 ELSE 0 END) AS check_count
        FROM projects p
        JOIN categories c ON c.id = p.category_id
        LEFT JOIN products ref ON ref.id = p.reference_product_id AND ref.deleted_at IS NULL
        LEFT JOIN requirements r ON r.project_id = p.id
        {where}
        GROUP BY p.id
        ORDER BY p.updated_at DESC, p.id DESC
        """,
        params,
    ).fetchall()
    return [
        ProjectSummary(
            project=_row_to_project(row),
            category_slug=str(row["category_slug"]),
            category_label=str(row["category_label"]),
            reference_model=str(row["reference_model"]),
            requirement_count=int(row["requirement_count"] or 0),
            check_count=int(row["check_count"] or 0),
        )
        for row in rows
    ]


def update_project_metadata(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    name: str | None = None,
    prepared_by: str | None = None,
    who: str = "",
) -> Project:
    """Update project ``name`` and/or ``prepared_by`` with audit history."""
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")

    new_name = proj.name if name is None else name.strip()
    if not new_name:
        raise UserError("Project name cannot be empty.")
    if new_name != proj.name:
        existing = conn.execute(
            "SELECT id, name FROM projects WHERE category_id = ? AND deleted_at IS NULL",
            (proj.category_id,),
        ).fetchall()
        new_cf = new_name.casefold()
        if any(int(r["id"]) != project_id and str(r["name"]).casefold() == new_cf for r in existing):
            raise UserError(f"A project named {new_name!r} already exists in this category.")
    new_prep = proj.prepared_by if prepared_by is None else prepared_by.strip()

    ts = now_iso()
    if new_name != proj.name:
        record_change(
            conn,
            entity="project",
            entity_id=project_id,
            field="name",
            old=proj.name,
            new=new_name,
            who=who,
            why="Project metadata updated",
        )
    if new_prep != proj.prepared_by:
        record_change(
            conn,
            entity="project",
            entity_id=project_id,
            field="prepared_by",
            old=proj.prepared_by,
            new=new_prep,
            who=who,
            why="Project metadata updated",
        )
    conn.execute(
        "UPDATE projects SET name = ?, prepared_by = ?, updated_at = ? WHERE id = ?",
        (new_name, new_prep, ts, project_id),
    )
    updated = get_project(conn, project_id)
    assert updated is not None
    return updated


def update_project_mapping(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    source: str,
    redacted_rel_path: str,
    received: str,
    reference_product_id: int | None,
    reference_note: str,
    library_version: int,
    stage: str,
    prepared_by: str = "",
    who: str = "",
) -> Project:
    """Update an existing active project when re-mapping its client document in place."""
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    if source not in PROJECT_SOURCES:
        raise UserError(f"Invalid project source {source!r}.")
    if stage not in PROJECT_STAGES:
        raise UserError(f"Invalid project stage {stage!r}.")

    final_prep = prepared_by.strip() if prepared_by.strip() else proj.prepared_by
    diffs: list[tuple[str, str | None, str | None]] = [
        ("source", proj.source, source),
        ("redacted_rel_path", proj.redacted_rel_path, redacted_rel_path),
        ("received", proj.received, received),
        (
            "reference_product_id",
            str(proj.reference_product_id) if proj.reference_product_id is not None else None,
            str(reference_product_id) if reference_product_id is not None else None,
        ),
        ("reference_note", proj.reference_note, reference_note),
        ("library_version", str(proj.library_version), str(library_version)),
        ("stage", proj.stage, stage),
        ("prepared_by", proj.prepared_by, final_prep),
    ]
    for field, old_v, new_v in diffs:
        if old_v != new_v:
            record_change(
                conn,
                entity="project",
                entity_id=project_id,
                field=field,
                old=old_v,
                new=new_v,
                who=who,
                why="Re-mapped client document",
            )

    ts = now_iso()
    conn.execute(
        """
        UPDATE projects
        SET source = ?, redacted_rel_path = ?, received = ?,
            reference_product_id = ?, reference_note = ?,
            library_version = ?, stage = ?, prepared_by = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            source,
            redacted_rel_path,
            received,
            reference_product_id,
            reference_note,
            int(library_version),
            stage,
            final_prep,
            ts,
            project_id,
        ),
    )
    if proj.reference_product_id != reference_product_id:
        from compliance_agent.db.repo_ranking import clear_reference_overrides_for_project

        clear_reference_overrides_for_project(
            conn,
            project_id,
            who=who,
            why="Reference product changed on re-mapping",
        )
    updated = get_project(conn, project_id)
    assert updated is not None
    return updated


def set_reference_product(
    conn: sqlite3.Connection,
    project_id: int,
    reference_product_id: int | None,
    *,
    reference_note: str = "",
    who: str = "",
    why: str = "",
) -> Project:
    """Set or clear a project's reference product and recompute its stage."""
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")

    clean_note = reference_note.strip()
    if proj.reference_product_id != reference_product_id:
        record_change(
            conn,
            entity="project",
            entity_id=project_id,
            field="reference_product_id",
            old=str(proj.reference_product_id) if proj.reference_product_id is not None else None,
            new=str(reference_product_id) if reference_product_id is not None else None,
            who=who,
            why=why or "Reference product changed",
        )
    if proj.reference_note != clean_note:
        record_change(
            conn,
            entity="project",
            entity_id=project_id,
            field="reference_note",
            old=proj.reference_note,
            new=clean_note,
            who=who,
            why=why or "Reference product changed",
        )
    conn.execute(
        "UPDATE projects SET reference_product_id = ?, reference_note = ?, updated_at = ? WHERE id = ?",
        (reference_product_id, clean_note, now_iso(), project_id),
    )
    if proj.reference_product_id != reference_product_id:
        from compliance_agent.db.repo_ranking import clear_reference_overrides_for_project

        clear_reference_overrides_for_project(
            conn,
            project_id,
            who=who,
            why=why or "Reference product changed",
        )
    recompute_project_stage(conn, project_id)
    updated = get_project(conn, project_id)
    assert updated is not None
    return updated


def set_project_stage(conn: sqlite3.Connection, project_id: int, stage: str) -> None:
    """Directly set a project's ``stage`` column."""
    if stage not in PROJECT_STAGES:
        raise UserError(f"Invalid project stage {stage!r}.")
    conn.execute("UPDATE projects SET stage = ? WHERE id = ?", (stage, project_id))


def recompute_project_stage(conn: sqlite3.Connection, project_id: int) -> str:
    """Update ``stage`` between ``'mapped'`` and ``'checked'`` based on remaining CHECK notes."""
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM requirements WHERE project_id = ? AND UPPER(TRIM(check_note)) LIKE 'CHECK:%'",
        (project_id,),
    ).fetchone()
    remaining_checks = int(row["cnt"] or 0) if row is not None else 0
    has_ref_check = proj.reference_note.strip().upper().startswith("CHECK:")

    if remaining_checks > 0 or has_ref_check:
        new_stage = "mapped"
    elif proj.stage in ("mapped", "checked"):
        new_stage = "checked"
    else:
        new_stage = proj.stage

    if new_stage != proj.stage:
        conn.execute("UPDATE projects SET stage = ? WHERE id = ?", (new_stage, project_id))
    return new_stage


def set_rank_order(
    conn: sqlite3.Connection,
    project_id: int,
    rank_order: str,
    *,
    who: str = "",
) -> bool:
    """Set a project's ``rank_order`` (``'Mandatory first'`` or ``'Score first'``)."""
    if rank_order not in RANK_ORDERS:
        raise UserError(f"Rank order must be {' or '.join(repr(x) for x in RANK_ORDERS)}, not {rank_order!r}.")
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    if proj.rank_order == rank_order:
        return False
    record_change(
        conn,
        entity="project",
        entity_id=project_id,
        field="rank_order",
        old=proj.rank_order,
        new=rank_order,
        who=who,
        why="Rank order updated",
    )
    conn.execute(
        "UPDATE projects SET rank_order = ?, updated_at = ? WHERE id = ?",
        (rank_order, now_iso(), project_id),
    )
    return True


def soft_delete_project(
    conn: sqlite3.Connection,
    category_id: int,
    name_or_id: str | int,
    *,
    who: str = "",
    why: str = "",
) -> Project:
    """Soft-delete an active project so its name can be reused later."""
    proj = require_project(conn, category_id, name_or_id)
    ts = now_iso()
    conn.execute("UPDATE projects SET deleted_at = ?, updated_at = ? WHERE id = ?", (ts, ts, proj.id))
    record_change(
        conn,
        entity="project",
        entity_id=proj.id,
        field="deleted_at",
        old=None,
        new=ts,
        who=who,
        why=why or "Deleted project",
    )
    deleted = get_project(conn, proj.id, include_deleted=True)
    assert deleted is not None
    return deleted


# ---------------------------------------------------------------- project_products ticks (D62)
def init_project_ticks(
    conn: sqlite3.Connection,
    project_id: int,
    category_id: int,
    *,
    unticked_product_ids: Sequence[int] | None = None,
) -> None:
    """Populate ``project_products`` for all active products in ``category_id`` (D62).

    When ``unticked_product_ids`` is None, inherit the unticked set from the most recently
    updated other active project in the same category (defaulting to all ticked).
    """
    product_rows = conn.execute(
        "SELECT id, status FROM products WHERE category_id = ? AND deleted_at IS NULL ORDER BY id",
        (category_id,),
    ).fetchall()
    if not product_rows:
        return

    unticked: set[int]
    if unticked_product_ids is not None:
        unticked = {int(pid) for pid in unticked_product_ids}
    else:
        prev = conn.execute(
            "SELECT id, source, reference_product_id FROM projects "
            "WHERE category_id = ? AND id <> ? AND deleted_at IS NULL "
            "ORDER BY updated_at DESC, id DESC LIMIT 1",
            (category_id, project_id),
        ).fetchone()
        if prev is not None:
            rows = conn.execute(
                "SELECT product_id FROM project_products WHERE project_id = ? AND ticked = 0",
                (int(prev["id"]),),
            ).fetchall()
            unticked = {int(r["product_id"]) for r in rows}
            # CR-06: product projects untick their requested target by design; don't copy that untick into new projects.
            if str(prev["source"]) == "product" and prev["reference_product_id"] is not None:
                unticked.discard(int(prev["reference_product_id"]))
        else:
            unticked = set()

    for r in product_rows:
        pid = int(r["id"])
        is_ref_only = str(r["status"]) == "reference_only"
        tick_val = 0 if (is_ref_only or pid in unticked) else 1
        conn.execute(
            "INSERT OR IGNORE INTO project_products(project_id, product_id, ticked) VALUES (?, ?, ?)",
            (project_id, pid, tick_val),
        )


def get_project_ticks(
    conn: sqlite3.Connection,
    project_id: int,
    category_id: int,
) -> dict[int, bool]:
    """Return ``{product_id: ticked}`` for every active product in ``category_id``."""
    rows = conn.execute(
        """
        SELECT p.id, CASE WHEN p.status = 'reference_only' THEN 0 ELSE COALESCE(pp.ticked, 1) END AS ticked
        FROM products p
        LEFT JOIN project_products pp ON pp.project_id = ? AND pp.product_id = p.id
        WHERE p.category_id = ? AND p.deleted_at IS NULL
        ORDER BY p.model COLLATE NOCASE, p.id
        """,
        (project_id, category_id),
    ).fetchall()
    return {int(r["id"]): bool(r["ticked"]) for r in rows}


def set_project_ticks(
    conn: sqlite3.Connection,
    project_id: int,
    ticked_by_product_id: Mapping[int, bool],
    *,
    who: str = "",
) -> None:
    """Persist per-project product ticks in ``project_products``."""
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    ticked_ids = [int(pid) for pid, ticked in ticked_by_product_id.items() if ticked]
    if ticked_ids:
        placeholders = ",".join("?" for _ in ticked_ids)
        bad = conn.execute(
            f"SELECT model FROM products WHERE id IN ({placeholders}) AND status = 'reference_only' AND deleted_at IS NULL",
            ticked_ids,
        ).fetchone()
        if bad is not None:
            raise UserError(
                f"Product {bad['model']!r} is marked reference-only and cannot be ticked for ranking – "
                "mark it as stocked first."
            )
    for pid, ticked in ticked_by_product_id.items():
        conn.execute(
            """
            INSERT INTO project_products(project_id, product_id, ticked) VALUES (?, ?, ?)
            ON CONFLICT(project_id, product_id) DO UPDATE SET ticked = excluded.ticked
            """,
            (project_id, int(pid), 1 if ticked else 0),
        )
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now_iso(), project_id))
    record_change(
        conn,
        entity="project",
        entity_id=project_id,
        field="project_products",
        old=None,
        new=f"{sum(1 for v in ticked_by_product_id.values() if v)}/{len(ticked_by_product_id)} ticked",
        who=who,
        why="Updated selected products",
    )


def sync_product_status_ticks(
    conn: sqlite3.Connection,
    category_id: int,
    product_id: int,
    new_status: str,
) -> int:
    """Keep ``project_products`` consistent after a product status change.

    - Moving to ``'reference_only'`` unticks the product in every active project and
      updates ``projects.updated_at`` on projects where it was ticked.
    - Moving to ``'stocked'`` inserts ``ticked = 0`` for existing projects that lack a
      row so it is never auto-ticked in older projects.
    """
    proj_rows = conn.execute(
        "SELECT id FROM projects WHERE category_id = ? AND deleted_at IS NULL",
        (category_id,),
    ).fetchall()
    if not proj_rows:
        return 0

    if new_status == "stocked":
        for r in proj_rows:
            conn.execute(
                "INSERT OR IGNORE INTO project_products(project_id, product_id, ticked) VALUES (?, ?, 0)",
                (int(r["id"]), product_id),
            )
        return 0

    unticked_count = 0
    ts = now_iso()
    for r in proj_rows:
        pid = int(r["id"])
        existing = conn.execute(
            "SELECT ticked FROM project_products WHERE project_id = ? AND product_id = ?",
            (pid, product_id),
        ).fetchone()
        was_ticked = True if existing is None else bool(existing["ticked"])
        conn.execute(
            """
            INSERT INTO project_products(project_id, product_id, ticked) VALUES (?, ?, 0)
            ON CONFLICT(project_id, product_id) DO UPDATE SET ticked = 0
            """,
            (pid, product_id),
        )
        if was_ticked:
            unticked_count += 1
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, pid))
    return unticked_count
