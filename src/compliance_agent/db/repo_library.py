"""SQLite repository for Library checklist rows in ``attributes``."""

from __future__ import annotations

import sqlite3
from typing import Callable, Mapping, Sequence

from compliance_agent.db.repo_categories import bump_library_version
from compliance_agent.db.repo_changes import record_change
from compliance_agent.domain import (
    AI_VISIBLE_ATTR_FIELDS,
    CHECK_TYPES,
    FIX_STATES,
    PRIORITIES,
    Attribute,
    AttributeDraft,
    LibraryMark,
)
from compliance_agent.ui import UserError

EDITABLE_ATTR_FIELDS = frozenset({
    "section",
    "name",
    "unit",
    "check_type",
    "default_priority",
    "look_for",
    "keywords",
    "exclude",
    "mapping",
    "sort_order",
})


def _row_to_attribute(row: sqlite3.Row) -> Attribute:
    retired = row["retired_in"]
    return Attribute(
        id=int(row["id"]),
        category_id=int(row["category_id"]),
        attr_id=str(row["attr_id"]),
        section=str(row["section"]),
        name=str(row["name"]),
        unit=str(row["unit"]),
        check_type=str(row["check_type"]),
        default_priority=str(row["default_priority"]),
        look_for=str(row["look_for"]),
        keywords=str(row["keywords"]),
        exclude=str(row["exclude"]),
        mapping=str(row["mapping"]),
        sort_order=int(row["sort_order"]),
        added_in=int(row["added_in"]),
        retired_in=int(retired) if retired is not None else None,
        flag=str(row["flag"]),
        suggested_fix=str(row["suggested_fix"]),
        fix_state=str(row["fix_state"]),
        evidence=str(row["evidence"]),
    )


def list_attributes(
    conn: sqlite3.Connection,
    category_id: int,
    *,
    include_retired: bool = False,
) -> list[Attribute]:
    """Return Library attributes for a category ordered by ``sort_order, id``."""
    retired_sql = "" if include_retired else "AND retired_in IS NULL"
    rows = conn.execute(
        f"""
        SELECT id, category_id, attr_id, section, name, unit, check_type, default_priority,
               look_for, keywords, exclude, mapping, sort_order, added_in, retired_in,
               flag, suggested_fix, fix_state, evidence
        FROM attributes
        WHERE category_id = ? {retired_sql}
        ORDER BY sort_order ASC, id ASC
        """,
        (category_id,),
    ).fetchall()
    return [_row_to_attribute(r) for r in rows]


def get_attribute(
    conn: sqlite3.Connection,
    category_id: int,
    attr_id: str,
) -> Attribute | None:
    """Return one attribute (active or retired) by ``category_id`` and ``attr_id``."""
    row = conn.execute(
        """
        SELECT id, category_id, attr_id, section, name, unit, check_type, default_priority,
               look_for, keywords, exclude, mapping, sort_order, added_in, retired_in,
               flag, suggested_fix, fix_state, evidence
        FROM attributes
        WHERE category_id = ? AND attr_id = ? COLLATE NOCASE
        """,
        (category_id, attr_id.strip()),
    ).fetchone()
    return _row_to_attribute(row) if row is not None else None


def next_sort_order(conn: sqlite3.Connection, category_id: int) -> int:
    """Return the next sort_order value after all existing attributes in the category."""
    row = conn.execute(
        "SELECT COALESCE(MAX(sort_order), 0) AS max_order FROM attributes WHERE category_id = ?",
        (category_id,),
    ).fetchone()
    return int(row["max_order"]) + 10 if row is not None else 10


def insert_initial_attributes(
    conn: sqlite3.Connection,
    category_id: int,
    rows: Sequence[AttributeDraft],
) -> list[Attribute]:
    """Bulk-insert initial drafted attributes for a new category (``added_in = 1``)."""
    for row in rows:
        conn.execute(
            """
            INSERT INTO attributes (
                category_id, attr_id, section, name, unit, check_type, default_priority,
                look_for, keywords, exclude, mapping, sort_order, added_in, retired_in,
                flag, suggested_fix, fix_state, evidence
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, ?, ?, ?, ?)
            """,
            (
                category_id,
                row.attr_id.strip().upper(),
                row.section.strip(),
                row.name.strip(),
                row.unit.strip(),
                row.check_type.strip().upper(),
                row.default_priority.strip().capitalize(),
                row.look_for.strip(),
                row.keywords.strip(),
                row.exclude.strip(),
                row.mapping.strip(),
                row.sort_order,
                row.flag,
                row.suggested_fix,
                row.fix_state,
                row.evidence,
            ),
        )
    return list_attributes(conn, category_id)


def _validate_attr_fields(check_type: str, default_priority: str, name: str) -> tuple[str, str, str]:
    clean_name = name.strip()
    if not clean_name:
        raise UserError("Attribute name cannot be empty.")
    clean_check = check_type.strip().upper()
    if clean_check not in CHECK_TYPES:
        raise UserError(f"Check type {check_type!r} must be one of {', '.join(CHECK_TYPES)}.")
    clean_prio = default_priority.strip().capitalize()
    if clean_prio not in PRIORITIES:
        raise UserError(f"Default priority {default_priority!r} must be one of {', '.join(PRIORITIES)}.")
    return clean_check, clean_prio, clean_name


def add_attribute(
    conn: sqlite3.Connection,
    category_id: int,
    *,
    attr_id: str,
    section: str,
    name: str,
    check_type: str,
    default_priority: str = "Important",
    unit: str = "",
    look_for: str = "",
    keywords: str = "",
    exclude: str = "",
    mapping: str = "",
    evidence: str = "",
    sort_order: int | None = None,
    who: str = "",
    why: str = "",
) -> tuple[Attribute, int]:
    """Add a new attribute to an existing category, bumping ``library_version``."""
    clean_id = attr_id.strip().upper()
    if not clean_id:
        raise UserError("Attribute ID cannot be empty.")
    if get_attribute(conn, category_id, clean_id) is not None:
        raise UserError(
            f"Attribute ID {clean_id!r} already exists in this category (retired IDs are never reused)."
        )
    clean_check, clean_prio, clean_name = _validate_attr_fields(check_type, default_priority, name)
    order = sort_order if sort_order is not None else next_sort_order(conn, category_id)
    new_version = bump_library_version(conn, category_id)
    cur = conn.execute(
        """
        INSERT INTO attributes (
            category_id, attr_id, section, name, unit, check_type, default_priority,
            look_for, keywords, exclude, mapping, sort_order, added_in, retired_in,
            flag, suggested_fix, fix_state, evidence
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '', '', '', ?)
        """,
        (
            category_id,
            clean_id,
            section.strip(),
            clean_name,
            unit.strip(),
            clean_check,
            clean_prio,
            look_for.strip(),
            keywords.strip(),
            exclude.strip(),
            mapping.strip(),
            order,
            new_version,
            evidence.strip(),
        ),
    )
    record_change(
        conn,
        entity="attribute",
        entity_id=int(cur.lastrowid),
        field="added",
        old=None,
        new=f"{clean_id}: {clean_name}",
        who=who,
        why=why or "Added attribute",
    )
    attr = get_attribute(conn, category_id, clean_id)
    assert attr is not None
    return attr, new_version


def update_attribute(
    conn: sqlite3.Connection,
    category_id: int,
    attr_id: str,
    *,
    updates: Mapping[str, str | int],
    who: str = "",
    why: str = "",
) -> tuple[Attribute, bool]:
    """Update editable fields on an active attribute and log each changed field.

    Bumps ``categories.library_version`` only if an AI-visible field changed
    (``name``, ``unit``, ``check_type``, ``look_for``). Changing ``keywords``,
    ``exclude``, or ``mapping`` leaves ``library_version`` unchanged (D16).
    """
    existing = get_attribute(conn, category_id, attr_id)
    if existing is None:
        raise UserError(f"Attribute {attr_id!r} was not found in this category.")
    if existing.retired_in is not None:
        raise UserError(f"Attribute {attr_id!r} is retired and cannot be edited.")

    unknown = sorted(set(updates) - EDITABLE_ATTR_FIELDS)
    if unknown:
        raise UserError(f"Unknown or read-only attribute field(s): {', '.join(unknown)}.")

    cleaned: dict[str, str | int] = {}
    for field_name, raw_val in updates.items():
        if field_name == "sort_order":
            cleaned[field_name] = int(raw_val)
        elif field_name == "check_type":
            val = str(raw_val).strip().upper()
            if val not in CHECK_TYPES:
                raise UserError(f"Check type {raw_val!r} must be one of {', '.join(CHECK_TYPES)}.")
            cleaned[field_name] = val
        elif field_name == "default_priority":
            val = str(raw_val).strip().capitalize()
            if val not in PRIORITIES:
                raise UserError(f"Priority {raw_val!r} must be one of {', '.join(PRIORITIES)}.")
            cleaned[field_name] = val
        elif field_name == "name":
            val = str(raw_val).strip()
            if not val:
                raise UserError("Attribute name cannot be empty.")
            cleaned[field_name] = val
        else:
            cleaned[field_name] = str(raw_val).strip()

    changed: list[tuple[str, str | int, str | int]] = []
    for field_name, new_val in cleaned.items():
        old_val = getattr(existing, field_name)
        if old_val != new_val:
            changed.append((field_name, old_val, new_val))

    if not changed:
        return existing, False

    set_clause = ", ".join(f"{field_name} = ?" for field_name, _, _ in changed)
    params = [new_val for _, _, new_val in changed] + [existing.id]
    conn.execute(f"UPDATE attributes SET {set_clause} WHERE id = ?", params)

    for field_name, old_val, new_val in changed:
        record_change(
            conn,
            entity="attribute",
            entity_id=existing.id,
            field=field_name,
            old=str(old_val),
            new=str(new_val),
            who=who,
            why=why,
        )

    ai_changed = any(field_name in AI_VISIBLE_ATTR_FIELDS for field_name, _, _ in changed)
    if ai_changed:
        bump_library_version(conn, category_id)

    updated = get_attribute(conn, category_id, existing.attr_id)
    assert updated is not None

    if any(field_name in ("unit", "check_type") for field_name, _, _ in changed):
        _invalidate_values_for_attribute_change(
            conn,
            existing=existing,
            new_attr=updated,
            changed=changed,
            who=who,
            why=why,
        )

    return updated, ai_changed


def attribute_change_impact(
    conn: sqlite3.Connection,
    category_id: int,
    attr_ids: Sequence[str],
) -> tuple[int, int, int]:
    """Return ``(spec_count, req_count, project_count)`` of active values affected if unit/check changes."""
    wanted = {str(a).strip().upper() for a in attr_ids if str(a).strip()}
    if not wanted:
        return 0, 0, 0
    placeholders = ",".join("?" for _ in wanted)
    attr_rows = conn.execute(
        f"SELECT id FROM attributes WHERE category_id = ? AND retired_in IS NULL AND UPPER(attr_id) IN ({placeholders})",
        [category_id, *sorted(wanted)],
    ).fetchall()
    db_ids = [int(r["id"]) for r in attr_rows]
    if not db_ids:
        return 0, 0, 0
    id_ph = ",".join("?" for _ in db_ids)
    spec_count = int(
        conn.execute(
            f"""
            SELECT COUNT(*) FROM spec_values sv
            JOIN products p ON p.id = sv.product_id
            WHERE sv.attribute_id IN ({id_ph})
              AND sv.superseded_by IS NULL
              AND sv.stated = 1
              AND p.deleted_at IS NULL
            """,
            db_ids,
        ).fetchone()[0]
    )
    req_row = conn.execute(
        f"""
        SELECT COUNT(*), COUNT(DISTINCT r.project_id)
        FROM requirements r
        JOIN projects p ON p.id = r.project_id
        WHERE r.attribute_id IN ({id_ph})
          AND p.deleted_at IS NULL
          AND (TRIM(r.value_text) <> '' OR r.num IS NOT NULL OR r.yes_no IS NOT NULL)
        """,
        db_ids,
    ).fetchone()
    return spec_count, int(req_row[0]), int(req_row[1])


def _invalidate_values_for_attribute_change(
    conn: sqlite3.Connection,
    *,
    existing: Attribute,
    new_attr: Attribute,
    changed: Sequence[tuple[str, str | int, str | int]],
    who: str,
    why: str,
) -> tuple[int, int, int]:
    """Move saved specs to Pending and flag project requirements CHECK when unit/check_type changes (W-04)."""
    from compliance_agent.db.connect import now_iso
    from compliance_agent.db import repo_ranking
    from compliance_agent.db.repo_projects import recompute_project_stage
    from compliance_agent.domain import NUMERIC_CHECKS
    from compliance_agent.validate.client import split_check_note
    from compliance_agent.validate.numbers import fmt_num, to_cell_value
    from compliance_agent.validate.specs import parse_typed_spec

    parts = [
        f"{'check type' if f == 'check_type' else 'unit'} {str(old_v or '(none)')!r} → {str(new_v or '(none)')!r}"
        for f, old_v, new_v in changed
        if f in ("unit", "check_type")
    ]
    reason = f"Library {existing.attr_id} changed ({'; '.join(parts)}) – re-check value"
    check_changed = any(f == "check_type" for f, _, _ in changed)
    ts = now_iso()

    spec_rows = conn.execute(
        """
        SELECT sv.id, sv.value_text, sv.review, sv.why
        FROM spec_values sv
        JOIN products p ON p.id = sv.product_id
        WHERE sv.attribute_id = ?
          AND sv.superseded_by IS NULL
          AND sv.stated = 1
          AND p.deleted_at IS NULL
        """,
        (existing.id,),
    ).fetchall()
    for sv in spec_rows:
        sv_id = int(sv["id"])
        old_rev = str(sv["review"])
        old_why = str(sv["why"] or "").strip()
        new_why = reason if not old_why else (old_why if reason in old_why else f"{reason}; {old_why}")
        if check_changed:
            _st, n1, n2, yn, _disp = parse_typed_spec(
                to_cell_value(str(sv["value_text"])), new_attr.check_type
            )
            conn.execute(
                "UPDATE spec_values SET review = 'pending', why = ?, num = ?, num2 = ?, yes_no = ? WHERE id = ?",
                (new_why, n1, n2, yn, sv_id),
            )
        else:
            conn.execute(
                "UPDATE spec_values SET review = 'pending', why = ? WHERE id = ?",
                (new_why, sv_id),
            )
        if old_rev != "pending":
            record_change(
                conn,
                entity="spec_value",
                entity_id=sv_id,
                field="review",
                old=old_rev,
                new="pending",
                who=who,
                why=why or reason,
            )

    req_rows = conn.execute(
        """
        SELECT r.id, r.project_id, r.value_text, r.num, r.num2, r.yes_no, r.check_note
        FROM requirements r
        JOIN projects p ON p.id = r.project_id
        WHERE r.attribute_id = ?
          AND p.deleted_at IS NULL
          AND (TRIM(r.value_text) <> '' OR r.num IS NOT NULL OR r.yes_no IS NOT NULL)
        """,
        (existing.id,),
    ).fetchall()
    touched_projects: set[int] = set()
    for rq in req_rows:
        req_id = int(rq["id"])
        pid = int(rq["project_id"])
        old_note = str(rq["check_note"] or "")
        flags, rest = split_check_note(old_note)
        if reason not in flags:
            flags.append(reason)
        new_note = "CHECK: " + "; ".join(flags) + (f" | {rest}" if rest else "")
        if check_changed:
            raw_v = str(rq["value_text"] or "").strip()
            cell_v = to_cell_value(raw_v)
            r_num: float | None = float(cell_v) if (new_attr.check_type in NUMERIC_CHECKS and isinstance(cell_v, (int, float)) and not isinstance(cell_v, bool)) else None
            r_num2: float | None = float(rq["num2"]) if (new_attr.check_type in ("RANGE", "COVERS") and rq["num2"] is not None) else None
            r_yn: int | None = (1 if raw_v.casefold() == "yes" else (0 if raw_v.casefold() == "no" else None)) if new_attr.check_type == "YESNO" else None
            r_text = fmt_num(r_num) if r_num is not None else raw_v
            conn.execute(
                """
                UPDATE requirements
                SET value_text = ?, num = ?, num2 = ?, yes_no = ?, check_note = ?, checked_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (r_text, r_num, r_num2, r_yn, new_note, ts, req_id),
            )
        else:
            conn.execute(
                "UPDATE requirements SET check_note = ?, checked_at = NULL, updated_at = ? WHERE id = ?",
                (new_note, ts, req_id),
            )
        if new_note != old_note:
            record_change(
                conn,
                entity="requirement",
                entity_id=req_id,
                field="check_note",
                old=old_note,
                new=new_note,
                who=who,
                why=why or reason,
            )
        touched_projects.add(pid)

    for pid in sorted(touched_projects):
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, pid))
        recompute_project_stage(conn, pid)

    repo_ranking.clear_overrides_for_attribute(
        conn,
        existing.id,
        who=who,
        why=why or reason,
    )

    return len(spec_rows), len(req_rows), len(touched_projects)


def retire_attribute(
    conn: sqlite3.Connection,
    category_id: int,
    attr_id: str,
    *,
    who: str = "",
    why: str = "",
) -> tuple[Attribute, int]:
    """Retire an active attribute without deleting it, bumping ``library_version``."""
    existing = get_attribute(conn, category_id, attr_id)
    if existing is None:
        raise UserError(f"Attribute {attr_id!r} was not found in this category.")
    if existing.retired_in is not None:
        raise UserError(f"Attribute {attr_id!r} is already retired (v{existing.retired_in}).")

    new_version = bump_library_version(conn, category_id)
    conn.execute(
        "UPDATE attributes SET retired_in = ? WHERE id = ?",
        (new_version, existing.id),
    )
    record_change(
        conn,
        entity="attribute",
        entity_id=existing.id,
        field="retired_in",
        old=None,
        new=str(new_version),
        who=who,
        why=why or "Retired attribute",
    )
    retired = get_attribute(conn, category_id, existing.attr_id)
    assert retired is not None
    return retired, new_version


def save_check_annotations(
    conn: sqlite3.Connection,
    category_id: int,
    updates: Sequence[tuple[int, str, str, str]],
) -> None:
    """Persist ``(attribute_db_id, flag, suggested_fix, fix_state)`` from Library checks."""
    for db_id, flag_text, fix_text_val, fix_state in updates:
        if fix_state not in FIX_STATES:
            raise ValueError(f"Invalid fix_state {fix_state!r}")
        conn.execute(
            "UPDATE attributes SET flag = ?, suggested_fix = ?, fix_state = ? "
            "WHERE id = ? AND category_id = ?",
            (flag_text, fix_text_val, fix_state, db_id, category_id),
        )


def apply_library_marks(
    conn: sqlite3.Connection,
    category_id: int,
    marks: Sequence[LibraryMark],
    *,
    parse_fix_fn: Callable[[str], tuple[list[tuple[str, str]], list[str]]],
    who: str = "",
) -> tuple[int, int, int]:
    """Validate and save all Library marks (``apply`` / ``keep`` / clear) atomically.

    # ported from legacy apply.apply_library_marks

    Returns ``(ticked_count, kept_count, changed_count)``. Raises ``UserError``
    listing every invalid mark without writing anything if any row fails validation.
    """
    if not marks:
        return 0, 0, 0

    by_id = {
        a.attr_id.upper(): a
        for a in list_attributes(conn, category_id, include_retired=False)
    }
    problems: list[str] = []
    plan: list[tuple[Attribute, str, str]] = []
    seen: set[str] = set()
    ticked = 0
    kept = 0

    for idx, mark in enumerate(marks, start=1):
        rid = mark.attr_id.strip().upper()
        what = f"{idx}. {rid or '?'}"
        attr = by_id.get(rid)
        if attr is None:
            problems.append(f"{what}: no such active ID in the Library")
            continue
        if rid in seen:
            problems.append(f"{what}: marked twice")
            continue
        seen.add(rid)

        fix_str = (
            mark.suggested_fix.replace("\r\n", "\n").strip()
            if mark.suggested_fix is not None
            else attr.suggested_fix
        )
        if mark.apply and mark.keep:
            problems.append(f"{what}: ticked to apply and marked Keep as is – choose one")
            continue
        if mark.apply:
            edits, bad = parse_fix_fn(fix_str)
            if bad or not edits:
                detail = "; ".join(bad) if bad else "ticked, but there is no fix to apply"
                problems.append(f"{what}: {detail}")
                continue
            new_state = "apply"
            ticked += 1
        elif mark.keep:
            new_state = "keep"
            kept += 1
        else:
            new_state = ""
        plan.append((attr, fix_str, new_state))

    if problems:
        raise UserError("Nothing was saved – fix these Library rows first:\n  " + "\n  ".join(problems))

    changed = 0
    for attr, fix_str, new_state in plan:
        if attr.suggested_fix == fix_str and attr.fix_state == new_state:
            continue
        changed += 1
        conn.execute(
            "UPDATE attributes SET suggested_fix = ?, fix_state = ? WHERE id = ?",
            (fix_str, new_state, attr.id),
        )
        if attr.suggested_fix != fix_str:
            record_change(
                conn,
                entity="attribute",
                entity_id=attr.id,
                field="suggested_fix",
                old=attr.suggested_fix,
                new=fix_str,
                who=who,
                why="Library mark edit",
            )
        if attr.fix_state != new_state:
            record_change(
                conn,
                entity="attribute",
                entity_id=attr.id,
                field="fix_state",
                old=attr.fix_state,
                new=new_state,
                who=who,
                why="Library mark edit",
            )

    return ticked, kept, changed
