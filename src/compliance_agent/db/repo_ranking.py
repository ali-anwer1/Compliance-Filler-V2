"""SQLite repository for ``scoring``, ``overrides``, ``rank_runs``, ``rank_rows``, and ``results``."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Mapping, Sequence

from compliance_agent.db.connect import now_iso
from compliance_agent.db.repo_categories import get_category
from compliance_agent.db.repo_changes import record_change
from compliance_agent.db.repo_projects import get_project
from compliance_agent.domain import (
    ALLOWED_OVERRIDES,
    Override,
    RankCellResult,
    RankRow,
    RankRun,
    ScoringSettings,
    StalenessInfo,
)
from compliance_agent.scoring.rules import DEFAULT_SCORES, DEFAULT_WEIGHTS
from compliance_agent.scoring.score import ScoredProduct
from compliance_agent.ui import UserError

_CANONICAL_KEYS: dict[str, tuple[str, str]] = {
    **{k.casefold(): ("score", k) for k in DEFAULT_SCORES},
    **{k.casefold(): ("weight", k) for k in DEFAULT_WEIGHTS},
}


def _hash_rows(rows: object) -> str:
    payload = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def make_target_key(*, requirement_id: int | None = None, attribute_id: int | None = None) -> str:
    """Build the stable override/result key for a client requirement or Reference attribute."""
    if (requirement_id is None) == (attribute_id is None):
        raise UserError("Specify either requirement_id or attribute_id (not both).")
    return f"req:{requirement_id}" if requirement_id is not None else f"attr:{attribute_id}"


# ---------------------------------------------------------------- scoring weights & scores
def get_scoring_settings(
    conn: sqlite3.Connection,
    *,
    category_id: int | None = None,
    project_id: int | None = None,
) -> ScoringSettings:
    """Resolve effective scores & priority weights across ``default -> category -> project``."""
    scores = dict(DEFAULT_SCORES)
    weights = dict(DEFAULT_WEIGHTS)
    scopes: list[tuple[str, int]] = [("default", 0)]
    if category_id is not None:
        scopes.append(("category", int(category_id)))
    if project_id is not None:
        scopes.append(("project", int(project_id)))

    for scope, scope_id in scopes:
        rows = conn.execute(
            "SELECT key, value FROM scoring WHERE scope = ? AND scope_id = ?",
            (scope, scope_id),
        ).fetchall()
        for row in rows:
            mapped = _CANONICAL_KEYS.get(str(row["key"]).strip().casefold())
            if mapped is None:
                continue
            kind, canonical = mapped
            if kind == "score":
                scores[canonical] = float(row["value"])
            else:
                weights[canonical] = float(row["value"])
    return ScoringSettings(scores=scores, weights=weights)


def set_scoring_value(
    conn: sqlite3.Connection,
    *,
    scope: str,
    scope_id: int,
    key: str,
    value: float,
    who: str = "",
) -> None:
    """Set one score or priority weight at ``default``, ``category``, or ``project`` scope."""
    if scope not in ("default", "category", "project"):
        raise UserError(f"Invalid scoring scope {scope!r}.")
    if scope == "default" and scope_id != 0:
        raise UserError("Default scoring scope must use scope_id = 0.")
    if scope != "default" and scope_id <= 0:
        raise UserError(f"Scoring scope {scope!r} requires a positive scope_id.")
    mapped = _CANONICAL_KEYS.get(key.strip().casefold())
    if mapped is None:
        raise UserError(f"Unknown scoring key {key!r}.")
    canonical = mapped[1]
    val = float(value)

    existing = conn.execute(
        "SELECT value FROM scoring WHERE scope = ? AND scope_id = ? AND key = ?",
        (scope, scope_id, canonical),
    ).fetchone()
    old_val = str(existing["value"]) if existing is not None else None
    conn.execute(
        """
        INSERT INTO scoring(scope, scope_id, key, value) VALUES (?, ?, ?, ?)
        ON CONFLICT(scope, scope_id, key) DO UPDATE SET value = excluded.value
        """,
        (scope, scope_id, canonical, val),
    )
    if scope == "project":
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now_iso(), scope_id))
    record_change(
        conn,
        entity="scoring" if scope != "project" else "project",
        entity_id=scope_id,
        field=f"scoring.{scope}.{canonical}",
        old=old_val,
        new=str(val),
        who=who,
        why="Updated scoring settings",
    )


def reset_project_scoring(conn: sqlite3.Connection, project_id: int, *, who: str = "") -> None:
    """Remove project-level scoring overrides so category/default settings apply."""
    conn.execute("DELETE FROM scoring WHERE scope = 'project' AND scope_id = ?", (project_id,))
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now_iso(), project_id))
    record_change(
        conn,
        entity="project",
        entity_id=project_id,
        field="scoring.project",
        old="custom",
        new="reset",
        who=who,
        why="Reset project scoring settings",
    )


# ---------------------------------------------------------------- overrides
def _row_to_override(row: sqlite3.Row) -> Override:
    req_id = row["requirement_id"]
    attr_id = row["attribute_id"]
    return Override(
        project_id=int(row["project_id"]),
        product_id=int(row["product_id"]),
        target_key=str(row["target_key"]),
        requirement_id=int(req_id) if req_id is not None else None,
        attribute_id=int(attr_id) if attr_id is not None else None,
        result=str(row["result"]),
        note=str(row["note"]),
        set_at=str(row["set_at"]),
    )


def list_overrides(conn: sqlite3.Connection, project_id: int) -> list[Override]:
    """Return all overrides for ``project_id``."""
    rows = conn.execute(
        "SELECT project_id, product_id, target_key, requirement_id, attribute_id, result, note, set_at "
        "FROM overrides WHERE project_id = ? ORDER BY product_id, target_key",
        (project_id,),
    ).fetchall()
    return [_row_to_override(r) for r in rows]


def set_override(
    conn: sqlite3.Connection,
    *,
    project_id: int,
    product_id: int,
    result: str,
    note: str = "",
    requirement_id: int | None = None,
    attribute_id: int | None = None,
    who: str = "",
) -> Override:
    """Create or update a reviewer override by requirement/attribute ID."""
    clean_res = result.strip().upper()
    if clean_res not in ALLOWED_OVERRIDES:
        raise UserError(
            f"Override result must be one of {', '.join(ALLOWED_OVERRIDES)} (got {result!r})."
        )
    target_key = make_target_key(requirement_id=requirement_id, attribute_id=attribute_id)
    ts = now_iso()

    existing = conn.execute(
        "SELECT result, note FROM overrides WHERE project_id = ? AND product_id = ? AND target_key = ?",
        (project_id, product_id, target_key),
    ).fetchone()
    conn.execute(
        """
        INSERT INTO overrides(project_id, product_id, target_key, requirement_id, attribute_id, result, note, set_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(project_id, product_id, target_key) DO UPDATE SET
            result = excluded.result,
            note = excluded.note,
            set_at = excluded.set_at
        """,
        (project_id, product_id, target_key, requirement_id, attribute_id, clean_res, note.strip(), ts),
    )
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
    record_change(
        conn,
        entity="project",
        entity_id=project_id,
        field=f"override.{product_id}.{target_key}",
        old=f"{existing['result']} ({existing['note']})" if existing is not None else None,
        new=f"{clean_res} ({note.strip()})",
        who=who,
        why="Reviewer override saved",
    )
    row = conn.execute(
        "SELECT project_id, product_id, target_key, requirement_id, attribute_id, result, note, set_at "
        "FROM overrides WHERE project_id = ? AND product_id = ? AND target_key = ?",
        (project_id, product_id, target_key),
    ).fetchone()
    assert row is not None
    return _row_to_override(row)


def clear_override(
    conn: sqlite3.Connection,
    *,
    project_id: int,
    product_id: int,
    requirement_id: int | None = None,
    attribute_id: int | None = None,
    who: str = "",
) -> bool:
    """Remove an existing reviewer override, returning True if a row was deleted."""
    target_key = make_target_key(requirement_id=requirement_id, attribute_id=attribute_id)
    existing = conn.execute(
        "SELECT result, note FROM overrides WHERE project_id = ? AND product_id = ? AND target_key = ?",
        (project_id, product_id, target_key),
    ).fetchone()
    if existing is None:
        return False
    conn.execute(
        "DELETE FROM overrides WHERE project_id = ? AND product_id = ? AND target_key = ?",
        (project_id, product_id, target_key),
    )
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now_iso(), project_id))
    record_change(
        conn,
        entity="project",
        entity_id=project_id,
        field=f"override.{product_id}.{target_key}",
        old=f"{existing['result']} ({existing['note']})",
        new=None,
        who=who,
        why="Reviewer override cleared",
    )
    return True


def _delete_override_rows(
    conn: sqlite3.Connection,
    rows: Sequence[sqlite3.Row],
    *,
    who: str = "",
    why: str = "",
) -> int:
    if not rows:
        return 0
    ts = now_iso()
    touched_projects: set[int] = set()
    for r in rows:
        proj_id = int(r["project_id"])
        prod_id = int(r["product_id"])
        target_key = str(r["target_key"])
        record_change(
            conn,
            entity="project",
            entity_id=proj_id,
            field=f"override.{prod_id}.{target_key}",
            old=(
                f"{r['model']}: {r['result']} ({r['note']})"
                if r["note"]
                else f"{r['model']}: {r['result']}"
            ),
            new=None,
            who=who,
            why=why,
        )
        conn.execute(
            "DELETE FROM overrides WHERE project_id = ? AND product_id = ? AND target_key = ?",
            (proj_id, prod_id, target_key),
        )
        touched_projects.add(proj_id)
    for proj_id in sorted(touched_projects):
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, proj_id))
    return len(rows)


def clear_overrides_for_product_attribute(
    conn: sqlite3.Connection,
    product_id: int,
    attribute_id: int,
    *,
    who: str = "",
    why: str = "",
) -> int:
    """Clear overrides invalidated because ``product_id``'s value for ``attribute_id`` changed (X-09)."""
    rows = conn.execute(
        """
        SELECT o.project_id, o.product_id, o.target_key, o.result, o.note, cand.model
        FROM overrides o
        JOIN projects proj ON proj.id = o.project_id
        JOIN products cand ON cand.id = o.product_id
        WHERE proj.deleted_at IS NULL
          AND (
              (
                  o.product_id = ?
                  AND (
                      o.attribute_id = ?
                      OR EXISTS (
                          SELECT 1 FROM requirements r
                          WHERE r.id = o.requirement_id AND r.attribute_id = ?
                      )
                  )
              )
              OR (
                  proj.reference_product_id = ?
                  AND (
                      o.attribute_id = ?
                      OR EXISTS (
                          SELECT 1 FROM requirements r
                          WHERE r.id = o.requirement_id
                            AND r.attribute_id = ?
                            AND TRIM(r.value_text) = ''
                            AND r.num IS NULL
                            AND r.yes_no IS NULL
                      )
                  )
              )
          )
        ORDER BY o.project_id ASC, o.product_id ASC, o.target_key ASC
        """,
        (product_id, attribute_id, attribute_id, product_id, attribute_id, attribute_id),
    ).fetchall()
    return _delete_override_rows(
        conn,
        rows,
        who=who,
        why=why or f"Product #{product_id} spec value changed for attribute #{attribute_id}",
    )


def clear_overrides_for_attribute(
    conn: sqlite3.Connection,
    attribute_id: int,
    *,
    who: str = "",
    why: str = "",
) -> int:
    """Clear overrides invalidated because Library ``attribute_id`` unit or check type changed (Y-03)."""
    rows = conn.execute(
        """
        SELECT o.project_id, o.product_id, o.target_key, o.result, o.note, cand.model
        FROM overrides o
        JOIN projects proj ON proj.id = o.project_id
        JOIN products cand ON cand.id = o.product_id
        WHERE proj.deleted_at IS NULL
          AND (
              o.attribute_id = ?
              OR EXISTS (
                  SELECT 1 FROM requirements r
                  WHERE r.id = o.requirement_id AND r.attribute_id = ?
              )
          )
        ORDER BY o.project_id ASC, o.product_id ASC, o.target_key ASC
        """,
        (attribute_id, attribute_id),
    ).fetchall()
    return _delete_override_rows(
        conn,
        rows,
        who=who,
        why=why or f"Library attribute #{attribute_id} unit or check type changed",
    )


def clear_reference_overrides_for_project(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    who: str = "",
    why: str = "",
) -> int:
    """Clear overrides tied to a project's reference/target product specs when that product changes (X-09)."""
    rows = conn.execute(
        """
        SELECT o.project_id, o.product_id, o.target_key, o.result, o.note, cand.model
        FROM overrides o
        JOIN products cand ON cand.id = o.product_id
        WHERE o.project_id = ?
          AND (
              o.attribute_id IS NOT NULL
              OR EXISTS (
                  SELECT 1 FROM requirements r
                  WHERE r.id = o.requirement_id
                    AND TRIM(r.value_text) = ''
                    AND r.num IS NULL
                    AND r.yes_no IS NULL
              )
          )
        ORDER BY o.product_id ASC, o.target_key ASC
        """,
        (project_id,),
    ).fetchall()
    return _delete_override_rows(
        conn,
        rows,
        who=who,
        why=why or "Project reference product changed",
    )


# ---------------------------------------------------------------- fingerprints & staleness
def compute_project_fingerprints(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    product_ids: Sequence[int] | None = None,
) -> dict[str, str]:
    """Compute per-area deterministic hashes for snapshot staleness detection."""
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    cat = get_category(conn, proj.category_id)
    assert cat is not None

    if product_ids is None:
        # For product-target projects, never include the requested target product in the
        # ranked selection fingerprint even if it is stocked and ticked.
        exclude_ref = proj.source == "product" and proj.reference_product_id is not None
        ref_clause = "AND p.id != ?" if exclude_ref else ""
        params: list[object] = [project_id, proj.category_id]
        if exclude_ref:
            params.append(proj.reference_product_id)
        prod_rows = conn.execute(
            f"""
            SELECT p.id
            FROM products p
            LEFT JOIN project_products pp ON pp.project_id = ? AND pp.product_id = p.id
            WHERE p.category_id = ?
              AND p.deleted_at IS NULL
              AND p.status = 'stocked'
              AND COALESCE(pp.ticked, 1) = 1
              {ref_clause}
            ORDER BY p.id
            """,
            params,
        ).fetchall()
        selected_ids = [int(r["id"]) for r in prod_rows]
    else:
        selected_ids = sorted(int(pid) for pid in product_ids)

    spec_targets = sorted(set(selected_ids) | ({proj.reference_product_id} if proj.reference_product_id else set()))
    if spec_targets:
        placeholders = ",".join("?" for _ in spec_targets)
        spec_rows = conn.execute(
            f"""
            SELECT id, product_id, attribute_id, value_text, num, num2, yes_no, stated, review
            FROM spec_values
            WHERE product_id IN ({placeholders}) AND superseded_by IS NULL
            ORDER BY product_id, attribute_id
            """,
            spec_targets,
        ).fetchall()
    else:
        spec_rows = []

    req_rows = conn.execute(
        """
        SELECT id, attribute_id, new_label, value_text, num, num2, yes_no, priority, check_note, sort_order
        FROM requirements
        WHERE project_id = ?
        ORDER BY sort_order, id
        """,
        (project_id,),
    ).fetchall()

    ov_rows = conn.execute(
        """
        SELECT product_id, target_key, result, note
        FROM overrides
        WHERE project_id = ?
        ORDER BY product_id, target_key
        """,
        (project_id,),
    ).fetchall()

    settings = get_scoring_settings(conn, category_id=proj.category_id, project_id=project_id)
    lib_rows = conn.execute(
        """
        SELECT id, attr_id, check_type, default_priority, retired_in, sort_order
        FROM attributes
        WHERE category_id = ?
        ORDER BY sort_order, id
        """,
        (proj.category_id,),
    ).fetchall()

    return {
        "specs": _hash_rows([tuple(r) for r in spec_rows]),
        "products": _hash_rows(selected_ids),
        "requirements": _hash_rows([tuple(r) for r in req_rows]),
        "overrides": _hash_rows([tuple(r) for r in ov_rows]),
        "scoring": _hash_rows(
            {
                "scores": settings.scores,
                "weights": settings.weights,
                "reference_product_id": proj.reference_product_id,
                "rank_order": proj.rank_order,
            }
        ),
        "library": _hash_rows(
            {
                "version": cat.library_version,
                "reviewed": cat.is_reviewed,
                "attrs": [tuple(r) for r in lib_rows],
            }
        ),
    }


# ---------------------------------------------------------------- rank runs & snapshots
def _row_to_rank_run(row: sqlite3.Row) -> RankRun:
    return RankRun(
        id=int(row["id"]),
        project_id=int(row["project_id"]),
        ran_at=str(row["ran_at"]),
        rank_order=str(row["rank_order"]),
        top_n=int(row["top_n"]),
        settings_json=str(row["settings_json"]),
    )


def save_rank_run(
    conn: sqlite3.Connection,
    *,
    project_id: int,
    rank_order: str,
    top_n: int,
    settings_meta: Mapping[str, object],
    scored_products: Sequence[ScoredProduct],
) -> RankRun:
    """Persist a complete ranking snapshot (``rank_runs`` + ``rank_rows`` + ``results``)."""
    ran_at = now_iso()
    # Update the project's sticky rank_order/top_n before computing fingerprints
    # so changing --order or --top does not make the new snapshot immediately stale.
    conn.execute(
        "UPDATE projects SET rank_order = ?, top_n = ?, stage = 'ranked', updated_at = ? WHERE id = ?",
        (rank_order, int(top_n), ran_at, project_id),
    )
    meta_payload = dict(settings_meta)
    if "fingerprints" not in meta_payload:
        meta_payload["fingerprints"] = compute_project_fingerprints(
            conn,
            project_id,
            product_ids=[p.product_id for p in scored_products],
        )
    settings_json = json.dumps(meta_payload, sort_keys=True, ensure_ascii=False)

    cur = conn.execute(
        "INSERT INTO rank_runs(project_id, ran_at, rank_order, top_n, settings_json) VALUES (?, ?, ?, ?, ?)",
        (project_id, ran_at, rank_order, int(top_n), settings_json),
    )
    run_id = int(cur.lastrowid)

    for prod in scored_products:
        conn.execute(
            """
            INSERT INTO rank_rows(
                rank_run_id, product_id, rank, score, status,
                mand_fails, mand_ns, fails, not_stated, review, unreviewed
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                prod.product_id,
                prod.rank,
                prod.score,
                prod.status,
                prod.mand_fails,
                prod.mand_ns,
                prod.fails,
                prod.not_stated,
                prod.review,
                prod.unreviewed,
            ),
        )
        for cell in prod.cells:
            conn.execute(
                """
                INSERT INTO results(
                    rank_run_id, product_id, target_key, requirement_id, attribute_id,
                    display_id, attr_name, check_type, unit, req_source,
                    req_value_text, req_num, req_num2, req_priority,
                    spec_value_id, spec_value_text, outcome, overridden, reason, sort_order
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    prod.product_id,
                    cell.target_key,
                    cell.requirement_id,
                    cell.attribute_id,
                    cell.display_id,
                    cell.attr_name,
                    cell.check_type,
                    cell.unit,
                    cell.req_source,
                    cell.req_value_text,
                    cell.req_num,
                    cell.req_num2,
                    cell.req_priority,
                    cell.spec_value_id,
                    cell.spec_value_text,
                    cell.outcome,
                    1 if cell.overridden else 0,
                    cell.reason,
                    cell.sort_order,
                ),
            )

    row = conn.execute(
        "SELECT id, project_id, ran_at, rank_order, top_n, settings_json FROM rank_runs WHERE id = ?",
        (run_id,),
    ).fetchone()
    assert row is not None
    return _row_to_rank_run(row)


def get_latest_rank_run(conn: sqlite3.Connection, project_id: int) -> RankRun | None:
    """Return the most recent ``RankRun`` for ``project_id``, or None."""
    row = conn.execute(
        "SELECT id, project_id, ran_at, rank_order, top_n, settings_json "
        "FROM rank_runs WHERE project_id = ? ORDER BY id DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    return _row_to_rank_run(row) if row is not None else None


def list_rank_runs(conn: sqlite3.Connection, project_id: int) -> list[RankRun]:
    """Return all ``RankRun`` records for ``project_id``, newest first."""
    rows = conn.execute(
        "SELECT id, project_id, ran_at, rank_order, top_n, settings_json "
        "FROM rank_runs WHERE project_id = ? ORDER BY id DESC",
        (project_id,),
    ).fetchall()
    return [_row_to_rank_run(r) for r in rows]


def get_rank_rows(conn: sqlite3.Connection, rank_run_id: int) -> list[RankRow]:
    """Return all ``RankRow`` entries for ``rank_run_id`` ordered by ``rank ASC``."""
    rows = conn.execute(
        """
        SELECT rr.rank_run_id, rr.product_id, p.model, p.brand, rr.rank, rr.score, rr.status,
               rr.mand_fails, rr.mand_ns, rr.fails, rr.not_stated, rr.review, rr.unreviewed
        FROM rank_rows rr
        JOIN products p ON p.id = rr.product_id
        WHERE rr.rank_run_id = ?
        ORDER BY rr.rank ASC, rr.product_id ASC
        """,
        (rank_run_id,),
    ).fetchall()
    return [
        RankRow(
            rank_run_id=int(r["rank_run_id"]),
            product_id=int(r["product_id"]),
            model=str(r["model"]),
            brand=str(r["brand"]),
            rank=int(r["rank"]),
            score=float(r["score"]) if r["score"] is not None else None,
            status=str(r["status"]),
            mand_fails=int(r["mand_fails"]),
            mand_ns=int(r["mand_ns"]),
            fails=int(r["fails"]),
            not_stated=int(r["not_stated"]),
            review=int(r["review"]),
            unreviewed=int(r["unreviewed"]),
        )
        for r in rows
    ]


def get_rank_results(
    conn: sqlite3.Connection,
    rank_run_id: int,
    *,
    product_id: int | None = None,
) -> list[RankCellResult]:
    """Return persisted per-cell evaluation results for ``rank_run_id``."""
    clauses = ["rank_run_id = ?"]
    params: list[object] = [rank_run_id]
    if product_id is not None:
        clauses.append("product_id = ?")
        params.append(product_id)
    rows = conn.execute(
        f"""
        SELECT rank_run_id, product_id, target_key, requirement_id, attribute_id,
               display_id, attr_name, check_type, unit, req_source,
               req_value_text, req_num, req_num2, req_priority,
               spec_value_id, spec_value_text, outcome, overridden, reason, sort_order
        FROM results
        WHERE {' AND '.join(clauses)}
        ORDER BY product_id ASC, sort_order ASC, target_key ASC
        """,
        params,
    ).fetchall()
    return [
        RankCellResult(
            rank_run_id=int(r["rank_run_id"]),
            product_id=int(r["product_id"]),
            target_key=str(r["target_key"]),
            requirement_id=int(r["requirement_id"]) if r["requirement_id"] is not None else None,
            attribute_id=int(r["attribute_id"]) if r["attribute_id"] is not None else None,
            display_id=str(r["display_id"]),
            attr_name=str(r["attr_name"]),
            check_type=str(r["check_type"]),
            unit=str(r["unit"]),
            req_source=str(r["req_source"]),
            req_value_text=str(r["req_value_text"]),
            req_num=float(r["req_num"]) if r["req_num"] is not None else None,
            req_num2=float(r["req_num2"]) if r["req_num2"] is not None else None,
            req_priority=str(r["req_priority"]),
            spec_value_id=int(r["spec_value_id"]) if r["spec_value_id"] is not None else None,
            spec_value_text=str(r["spec_value_text"]),
            outcome=str(r["outcome"]),
            overridden=bool(r["overridden"]),
            reason=str(r["reason"]),
            sort_order=int(r["sort_order"]),
        )
        for r in rows
    ]


def check_rank_staleness(conn: sqlite3.Connection, project_id: int) -> StalenessInfo:
    """Detect whether specs, requirements, overrides, ticks, or Library changed after the latest rank."""
    latest = get_latest_rank_run(conn, project_id)
    if latest is None:
        return StalenessInfo(is_stale=False, reasons=())

    reasons: list[str] = []
    try:
        meta = json.loads(latest.settings_json or "{}")
    except ValueError:
        meta = {}

    old_fp = meta.get("fingerprints") if isinstance(meta, dict) else None
    if isinstance(old_fp, dict):
        ranked_ids = [
            int(r["product_id"])
            for r in conn.execute(
                "SELECT product_id FROM rank_rows WHERE rank_run_id = ?", (latest.id,)
            ).fetchall()
        ]
        # Compare live ticked products against what was ranked unless a --models subset was used.
        explicit_subset = bool(meta.get("explicit_models"))
        cur_fp = compute_project_fingerprints(
            conn,
            project_id,
            product_ids=ranked_ids if explicit_subset else None,
        )
        labels = [
            ("specs", "product specs were updated or reviewed"),
            ("products", "selected products changed"),
            ("requirements", "requirements changed"),
            ("overrides", "overrides changed"),
            ("scoring", "scoring weights, reference product, or rank order changed"),
            ("library", "Library changed or review status updated"),
        ]
        for key, message in labels:
            if key in old_fp and cur_fp.get(key) != old_fp.get(key):
                reasons.append(message)

    # Also verify direct superseded spec_value links in case fingerprints were absent.
    superseded = conn.execute(
        """
        SELECT 1
        FROM results res
        JOIN spec_values sv ON sv.id = res.spec_value_id
        WHERE res.rank_run_id = ? AND sv.superseded_by IS NOT NULL
        LIMIT 1
        """,
        (latest.id,),
    ).fetchone()
    if superseded is not None and "product specs were updated or reviewed" not in reasons:
        reasons.append("product specs were updated or reviewed")

    deleted_prod = conn.execute(
        """
        SELECT 1
        FROM rank_rows rr
        JOIN products p ON p.id = rr.product_id
        WHERE rr.rank_run_id = ? AND p.deleted_at IS NOT NULL
        LIMIT 1
        """,
        (latest.id,),
    ).fetchone()
    if deleted_prod is not None and "selected products changed" not in reasons:
        reasons.append("selected products changed")

    return StalenessInfo(is_stale=bool(reasons), reasons=tuple(reasons))
