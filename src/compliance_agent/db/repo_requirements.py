"""SQLite repository for ``requirements`` with CHECK fixes, re-mapping, and typed updates."""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from typing import Sequence

from compliance_agent.db.connect import now_iso
from compliance_agent.db.repo_changes import record_change
from compliance_agent.db.repo_library import get_attribute, list_attributes
from compliance_agent.db.repo_projects import get_project, recompute_project_stage
from compliance_agent.domain import (
    NUMERIC_CHECKS,
    PRIORITIES,
    UNSET,
    Attribute,
    CheckFix,
    PendingSpecItem,
    Requirement,
    TypedRequirementInput,
    format_reference_note,
)
from compliance_agent.ui import UserError
from compliance_agent.validate.client import (
    TYPED_NOTE,
    check_typed_rows,
    negative_value_check,
    split_check_note,
)
from compliance_agent.validate.numbers import cell_value, fmt_num


@dataclass(frozen=True)
class RequirementInsert:
    """Normalized requirement row ready for insertion into ``requirements``."""

    attribute_id: int | None
    new_label: str
    check_type: str
    value: str | int | float | None
    value2: str | int | float | None
    priority: str
    client_wording: str
    confidence: str
    check_note: str
    checked_at: str | None = None


@dataclass(frozen=True)
class TypedRepoUpdateResult:
    """Repository summary returned by ``update_typed_requirements``."""

    added: tuple[str, ...]
    changed: tuple[str, ...]
    removed: tuple[str, ...]
    saved: bool


_REQ_SELECT = """
    SELECT
        r.id,
        r.project_id,
        r.attribute_id,
        COALESCE(a.attr_id, '') AS attr_id,
        COALESCE(a.name, '(Additional requirement)') AS attr_name,
        COALESCE(a.check_type, 'MANUAL') AS check_type,
        COALESCE(a.unit, '') AS unit,
        r.new_label,
        r.value_text,
        r.num,
        r.num2,
        r.yes_no,
        r.priority,
        r.client_wording,
        r.confidence,
        r.check_note,
        r.checked_at,
        r.updated_at,
        r.sort_order
    FROM requirements r
    LEFT JOIN attributes a ON a.id = r.attribute_id
"""


def _row_to_requirement(row: sqlite3.Row) -> Requirement:
    attr_db_id = row["attribute_id"]
    num = row["num"]
    num2 = row["num2"]
    yes_no = row["yes_no"]
    return Requirement(
        id=int(row["id"]),
        project_id=int(row["project_id"]),
        attribute_id=int(attr_db_id) if attr_db_id is not None else None,
        attr_id=str(row["attr_id"]),
        attr_name=str(row["attr_name"]),
        check_type=str(row["check_type"]),
        unit=str(row["unit"]),
        new_label=str(row["new_label"]),
        value_text=str(row["value_text"]),
        num=float(num) if num is not None else None,
        num2=float(num2) if num2 is not None else None,
        yes_no=int(yes_no) if yes_no is not None else None,
        priority=str(row["priority"]),
        client_wording=str(row["client_wording"]),
        confidence=str(row["confidence"]),
        check_note=str(row["check_note"]),
        checked_at=row["checked_at"],
        updated_at=str(row["updated_at"]),
        sort_order=int(row["sort_order"]),
    )


def _encode_requirement_values(
    check_type: str,
    value: object,
    value2: object,
) -> tuple[str, float | None, float | None, int | None]:
    """Encode typed/mapped requirement values into ``(value_text, num, num2, yes_no)``."""
    check = (check_type or "MANUAL").upper()
    num: float | None = None
    num2: float | None = None
    yes_no: int | None = None

    if value is None or (isinstance(value, str) and not value.strip()):
        value_text = ""
    elif check in NUMERIC_CHECKS:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            num = float(value)
            value_text = fmt_num(num)
        else:
            value_text = str(value).strip()
    elif check == "YESNO":
        low = str(value).strip().casefold()
        if low == "yes":
            yes_no = 1
            value_text = "Yes"
        elif low == "no":
            yes_no = 0
            value_text = "No"
        else:
            value_text = str(value).strip()
    else:
        value_text = str(value).strip()

    if isinstance(value2, (int, float)) and not isinstance(value2, bool):
        num2 = float(value2)
    return value_text, num, num2, yes_no


def project_remap_impact(conn: sqlite3.Connection, project_id: int) -> tuple[int, int]:
    """Return ``(override_count, hand_checked_count)`` that full re-mapping of ``project_id`` will replace."""
    ov_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM overrides WHERE project_id = ? AND requirement_id IS NOT NULL",
            (project_id,),
        ).fetchone()[0]
    )
    hand_count = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM requirements
            WHERE project_id = ?
              AND (checked_at IS NOT NULL OR check_note LIKE '%Checked by hand%')
            """,
            (project_id,),
        ).fetchone()[0]
    )
    return ov_count, hand_count


def _clear_requirement_overrides(
    conn: sqlite3.Connection,
    project_id: int,
    requirement_id: int,
    *,
    who: str = "",
    why: str = "",
) -> int:
    """Delete overrides attached to ``requirement_id`` and record each removal in ``changes`` (W-05)."""
    rows = conn.execute(
        """
        SELECT o.product_id, o.target_key, o.result, o.note, p.model
        FROM overrides o
        JOIN products p ON p.id = o.product_id
        WHERE o.project_id = ? AND o.requirement_id = ?
        ORDER BY o.product_id ASC, o.target_key ASC
        """,
        (project_id, requirement_id),
    ).fetchall()
    if not rows:
        return 0
    for r in rows:
        record_change(
            conn,
            entity="project",
            entity_id=project_id,
            field=f"override.{int(r['product_id'])}.{r['target_key']}",
            old=f"{r['model']}: {r['result']} ({r['note']})" if r["note"] else f"{r['model']}: {r['result']}",
            new=None,
            who=who,
            why=why or "Requirement changed",
        )
    conn.execute(
        "DELETE FROM overrides WHERE project_id = ? AND requirement_id = ?",
        (project_id, requirement_id),
    )
    return len(rows)


def list_requirements(conn: sqlite3.Connection, project_id: int) -> list[Requirement]:
    """Return all requirements for ``project_id`` in display order."""
    rows = conn.execute(
        f"{_REQ_SELECT} WHERE r.project_id = ? ORDER BY r.sort_order ASC, r.id ASC",
        (project_id,),
    ).fetchall()
    return [_row_to_requirement(r) for r in rows]


def list_check_requirements(conn: sqlite3.Connection, project_id: int) -> list[Requirement]:
    """Return only requirements currently flagged with ``CHECK:``."""
    return [r for r in list_requirements(conn, project_id) if r.needs_check]


def list_open_check_items(conn: sqlite3.Connection, project_id: int) -> list[str]:
    """Return human-readable descriptions of every open ``CHECK:`` item on a project."""
    proj = get_project(conn, project_id)
    if proj is None:
        return []
    items: list[str] = []
    if proj.reference_note.strip().upper().startswith("CHECK:"):
        items.append(f"Reference model: {format_reference_note(proj.reference_note)}")
    for req in list_check_requirements(conn, project_id):
        items.append(f"{req.display_id}: {req.check_note.strip()}")
    return items


def recheck_project_requirements(
    conn: sqlite3.Connection,
    project_id: int,
    inserts: Sequence[RequirementInsert],
    *,
    model_label: str,
    new_ref_id: int | None = None,
    new_ref_note: str = "",
    who: str = "",
) -> tuple[int, str]:
    """Update only currently open ``CHECK:`` rows from a re-mapping run (B-14).

    Clean/confirmed rows stay untouched, and updated rows keep a ``CHECK: re-mapped (...) – confirm``
    note so a human still confirms the final value (AGENTS rule 5).
    """
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")

    existing = list_requirements(conn, project_id)
    open_reqs = [r for r in existing if r.needs_check]

    by_attr_id: dict[int, RequirementInsert] = {}
    by_new_label: dict[str, RequirementInsert] = {}
    for item in inserts:
        if item.attribute_id is not None:
            by_attr_id[item.attribute_id] = item
        elif item.new_label:
            by_new_label[item.new_label.strip().upper()] = item

    ts = now_iso()
    updated_ids: list[str] = []
    for req in open_reqs:
        matched = (
            by_attr_id.get(req.attribute_id)
            if req.attribute_id is not None
            else by_new_label.get(req.new_label.strip().upper())
        )
        if matched is None:
            continue

        val_text, num, num2, yes_no = _encode_requirement_values(
            matched.check_type, matched.value, matched.value2
        )
        priority = matched.priority if matched.priority in PRIORITIES else req.priority
        _, detail = split_check_note(matched.check_note)
        if not detail and not matched.check_note.strip().upper().startswith("CHECK:"):
            detail = matched.check_note.strip()
        new_check_note = f"CHECK: re-mapped ({model_label}) – confirm" + (
            f" | {detail}" if detail else ""
        )

        conn.execute(
            """
            UPDATE requirements
            SET value_text = ?, num = ?, num2 = ?, yes_no = ?, priority = ?,
                client_wording = ?, confidence = ?, check_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                val_text,
                num,
                num2,
                yes_no,
                priority,
                matched.client_wording,
                matched.confidence,
                new_check_note,
                ts,
                req.id,
            ),
        )
        if val_text != req.value_text:
            record_change(
                conn,
                entity="requirement",
                entity_id=req.id,
                field="value_text",
                old=req.value_text,
                new=val_text,
                who=who,
                why=f"Re-checked with {model_label}",
            )
        if priority != req.priority:
            record_change(
                conn,
                entity="requirement",
                entity_id=req.id,
                field="priority",
                old=req.priority,
                new=priority,
                who=who,
                why=f"Re-checked with {model_label}",
            )
        if new_check_note != req.check_note:
            record_change(
                conn,
                entity="requirement",
                entity_id=req.id,
                field="check_note",
                old=req.check_note,
                new=new_check_note,
                who=who,
                why=f"Re-checked with {model_label}",
            )
        if val_text != req.value_text or num2 != req.num2:
            _clear_requirement_overrides(
                conn,
                project_id,
                req.id,
                who=who,
                why=f"Requirement {req.display_id} value changed on re-check ({model_label})",
            )
        updated_ids.append(req.display_id)

    ref_updated = False
    if proj.reference_note.strip().upper().startswith("CHECK:") and (
        new_ref_id is not None or new_ref_note.strip()
    ):
        _, ref_detail = split_check_note(new_ref_note)
        final_ref_note = f"CHECK: re-mapped ({model_label}) – confirm" + (
            f" | {ref_detail}" if ref_detail else ""
        )
        conn.execute(
            "UPDATE projects SET reference_product_id = ?, reference_note = ?, updated_at = ? WHERE id = ?",
            (new_ref_id, final_ref_note, ts, project_id),
        )
        if proj.reference_product_id != new_ref_id:
            from compliance_agent.db.repo_ranking import clear_reference_overrides_for_project

            clear_reference_overrides_for_project(
                conn,
                project_id,
                who=who,
                why=f"Reference product changed on re-check ({model_label})",
            )
        record_change(
            conn,
            entity="project",
            entity_id=project_id,
            field="reference_note",
            old=proj.reference_note,
            new=final_ref_note,
            who=who,
            why=f"Re-checked reference with {model_label}",
        )
        ref_updated = True

    if updated_ids or ref_updated:
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
    recompute_project_stage(conn, project_id)

    parts: list[str] = []
    if updated_ids:
        parts.append(f"re-mapped {len(updated_ids)} open CHECK row(s): {', '.join(updated_ids)}")
    else:
        parts.append("no open CHECK rows changed")
    if ref_updated:
        parts.append("updated reference CHECK note")
    return len(updated_ids), "; ".join(parts)


def replace_project_requirements(
    conn: sqlite3.Connection,
    project_id: int,
    rows: Sequence[RequirementInsert],
    *,
    who: str = "",
    why: str = "",
    allow_empty: bool = False,
) -> tuple[list[Requirement], str]:
    """Replace all requirements of ``project_id`` inside the caller's transaction.

    Refuses to wipe existing saved requirements with an empty list unless
    ``allow_empty=True`` is passed explicitly (DD-01). When prior requirements
    existed, logs a summary entry in ``changes`` and returns a plain-English
    history note alongside the inserted rows.
    """
    old_rows = list_requirements(conn, project_id)
    if not rows and old_rows and not allow_empty:
        raise UserError("Refused to replace existing requirements with an empty list.")
    ov_cleared = 0
    _, hand_replaced = project_remap_impact(conn, project_id)
    for old_r in old_rows:
        ov_cleared += _clear_requirement_overrides(
            conn,
            project_id,
            old_r.id,
            who=who,
            why=why or "Re-mapped client document",
        )
    conn.execute("DELETE FROM requirements WHERE project_id = ?", (project_id,))

    ts = now_iso()
    for idx, item in enumerate(rows, start=1):
        val_text, num, num2, yes_no = _encode_requirement_values(
            item.check_type, item.value, item.value2
        )
        priority = item.priority if item.priority in PRIORITIES else "Important"
        conn.execute(
            """
            INSERT INTO requirements (
                project_id, attribute_id, new_label, value_text, num, num2, yes_no,
                priority, client_wording, confidence, check_note, checked_at,
                updated_at, sort_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                item.attribute_id,
                item.new_label,
                val_text,
                num,
                num2,
                yes_no,
                priority,
                item.client_wording,
                item.confidence,
                item.check_note,
                item.checked_at,
                ts,
                idx * 10,
            ),
        )

    inserted = list_requirements(conn, project_id)
    history_note = ""
    if old_rows:
        old_ids = [r.display_id for r in old_rows]
        new_ids = [r.display_id for r in inserted]
        old_set = {x.casefold(): x for x in old_ids}
        new_set = {x.casefold(): x for x in new_ids}
        added = [v for k, v in new_set.items() if k not in old_set]
        removed = [v for k, v in old_set.items() if k not in new_set]
        parts: list[str] = []
        if added:
            parts.append(f"added: {', '.join(added)}")
        if removed:
            parts.append(f"removed: {', '.join(removed)}")
        detail = f" ({'; '.join(parts)})" if parts else " (same IDs)"
        history_note = (
            f"Replaced {len(old_rows)} previous requirement(s) with {len(inserted)} requirement(s){detail}."
        )
        if ov_cleared or hand_replaced:
            history_note += (
                f" Cleared {ov_cleared} reviewer override(s) and replaced {hand_replaced} hand-checked row(s)."
            )
        record_change(
            conn,
            entity="project",
            entity_id=project_id,
            field="requirements",
            old=f"{len(old_rows)} requirement(s): {', '.join(old_ids)}",
            new=f"{len(inserted)} requirement(s): {', '.join(new_ids)}",
            who=who,
            why=why or "Re-mapped client document",
        )
    return inserted, history_note


def _t(v: object) -> str:
    return "" if v is None else str(v).strip()


def apply_check_fixes(
    conn: sqlite3.Connection,
    project_id: int,
    fixes: Sequence[CheckFix],
    *,
    who: str = "",
) -> tuple[int, int]:
    """Validate and apply ``CHECK:`` requirement fixes all-or-nothing (D51, D63).

    Returns ``(changed_count, remaining_check_count)``.
    """
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    if not fixes:
        remaining = len(list_check_requirements(conn, project_id))
        return 0, remaining

    active_attrs: dict[str, Attribute] = {
        a.attr_id.upper(): a
        for a in list_attributes(conn, proj.category_id, include_retired=False)
    }
    existing = list_requirements(conn, project_id)
    by_req_id = {r.id: r for r in existing}
    taken_attr_ids = {r.display_id.upper() for r in existing}

    problems: list[str] = []
    seen_req_ids: set[int] = set()
    plan: list[tuple[Requirement, Attribute | None, str, str, float | None, float | None, int | None, str, dict[str, tuple[str | None, str | None]]]] = []

    for idx, fix in enumerate(fixes, start=1):
        req = by_req_id.get(fix.requirement_id)
        what = f"{idx}. {req.display_id if req else f'#{fix.requirement_id}'}"
        if req is None:
            problems.append(f"{what}: requirement not found in this project")
            continue
        if req.id in seen_req_ids:
            problems.append(f"{what}: decided twice")
            continue
        seen_req_ids.add(req.id)

        cur_id = req.display_id.upper()
        target_attr: Attribute | None = (
            active_attrs.get(req.attr_id.upper()) if not req.is_new else None
        )
        new_id = _t(fix.new_attr_id).upper() or cur_id
        if new_id != cur_id:
            if new_id.startswith("NEW-") or new_id not in active_attrs:
                # D63: re-mapping to a NEW-xx ID is not offered; target must be an active Library attribute.
                problems.append(f"{what}: {new_id} is not an active Library attribute")
                continue
            if new_id in taken_attr_ids:
                problems.append(f"{what}: {new_id} already has a row in this project")
                continue
            taken_attr_ids.discard(cur_id)
            taken_attr_ids.add(new_id)
            target_attr = active_attrs[new_id]

        target_check = target_attr.check_type if target_attr is not None else "MANUAL"
        target_unit = target_attr.unit if target_attr is not None else ""
        target_name = target_attr.name if target_attr is not None else "(Additional requirement)"

        # Resolve final value and value2, keeping existing values when not provided in fix.
        cur_val: object = req.num if req.num is not None else req.value_text
        cur_val2: object = req.num2

        final_val: object = cur_val
        final_val2: object = cur_val2
        field_diffs: dict[str, tuple[str | None, str | None]] = {}

        if new_id != cur_id:
            field_diffs["attribute_id"] = (cur_id, new_id)

        if fix.value is not UNSET:
            if _t(fix.value) == "":
                final_val = None
            else:
                v, why = cell_value(fix.value, target_check, target_unit, target_name)
                if why or v == "Not stated":
                    problems.append(
                        f"{what}: Requirement: {why or 'a requirement value cannot be Not stated'}"
                    )
                    continue
                final_val = v

        if fix.value2 is not UNSET:
            if _t(fix.value2) == "":
                final_val2 = None
            elif target_check not in ("RANGE", "COVERS"):
                problems.append(
                    f"{what}: Up to is only for a range (between / must cover) – "
                    f"{new_id} is {target_check}: leave Up to empty"
                )
                continue
            else:
                v2, why2 = cell_value(fix.value2, target_check, target_unit, target_name)
                if why2 or v2 == "Not stated":
                    problems.append(
                        f"{what}: Up to: {why2 or 'a requirement value cannot be Not stated'}"
                    )
                    continue
                final_val2 = v2

        # Validate the resulting row state (catches ✓ without edits and re-maps).
        if target_check not in ("RANGE", "COVERS") and final_val2 is not None and fix.value2 is UNSET:
            problems.append(
                f"{what}: Up to holds {fmt_num(float(final_val2))} but {new_id} is {target_check} "
                "(not a range): clear Up to"
            )
            continue
        if target_check == "RANGE" and final_val2 is None:
            problems.append(f"{what}: RANGE needs a number in Up to")
            continue
        if (
            target_check in ("RANGE", "COVERS")
            and isinstance(final_val, (int, float))
            and not isinstance(final_val, bool)
            and isinstance(final_val2, (int, float))
            and not isinstance(final_val2, bool)
            and float(final_val2) < float(final_val)
        ):
            problems.append(f"{what}: Up to ({fmt_num(float(final_val2))}) is below Requirement ({fmt_num(float(final_val))})")
            continue
        if target_attr is not None and target_check in NUMERIC_CHECKS:
            neg_err = ""
            for num_val in (final_val, final_val2):
                if isinstance(num_val, (int, float)) and not isinstance(num_val, bool):
                    sev, msg = negative_value_check(target_attr, float(num_val))
                    if sev == "error":
                        neg_err = msg
                        break
            if neg_err:
                problems.append(f"{what}: {neg_err}")
                continue
        if target_attr is not None and new_id != cur_id and fix.value is UNSET and _t(cur_val):
            _, why_fit = cell_value(cur_val, target_check, target_unit, target_name)
            if why_fit:
                problems.append(
                    f"{what}: Requirement doesn't fit {target_attr.attr_id} {target_attr.name} "
                    f"({target_check}): {why_fit} – type the value for the new attribute"
                )
                continue

        final_priority = req.priority
        if fix.priority is not None:
            clean_prio = _t(fix.priority).capitalize()
            if clean_prio not in PRIORITIES:
                problems.append(
                    f"{what}: priority must be Mandatory, Important or Optional (got {fix.priority!r})"
                )
                continue
            final_priority = clean_prio

        val_text, num, num2, yes_no = _encode_requirement_values(target_check, final_val, final_val2)
        if val_text != req.value_text:
            field_diffs["value_text"] = (req.value_text, val_text)
        if num2 != req.num2:
            field_diffs["num2"] = (
                fmt_num(req.num2) if req.num2 is not None else None,
                fmt_num(num2) if num2 is not None else None,
            )
        if final_priority != req.priority:
            field_diffs["priority"] = (req.priority, final_priority)

        plan.append((req, target_attr, val_text, target_check, num, num2, yes_no, final_priority, field_diffs))

    if problems:
        raise UserError("Nothing was saved – fix these first:\n  " + "\n  ".join(problems))

    today = dt.date.today().isoformat()
    ts = now_iso()
    for req, target_attr, val_text, _check, num, num2, yes_no, final_priority, field_diffs in plan:
        _, note_rest = split_check_note(req.check_note)
        if note_rest.startswith("Checked by hand"):
            note_rest = note_rest.partition(" | ")[2].strip()
        new_check_note = f"Checked by hand {today}" + (f" | {note_rest}" if note_rest else "")

        new_attr_db_id = target_attr.id if target_attr is not None else None
        new_label = "" if new_attr_db_id is not None else req.new_label

        conn.execute(
            """
            UPDATE requirements
            SET attribute_id = ?, new_label = ?, value_text = ?, num = ?, num2 = ?, yes_no = ?,
                priority = ?, check_note = ?, checked_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_attr_db_id,
                new_label,
                val_text,
                num,
                num2,
                yes_no,
                final_priority,
                new_check_note,
                ts,
                ts,
                req.id,
            ),
        )
        for field, (old_v, new_v) in field_diffs.items():
            record_change(
                conn,
                entity="requirement",
                entity_id=req.id,
                field=field,
                old=old_v,
                new=new_v,
                who=who,
                why="CHECK requirement fixed/confirmed",
            )
        if req.check_note != new_check_note:
            record_change(
                conn,
                entity="requirement",
                entity_id=req.id,
                field="check_note",
                old=req.check_note,
                new=new_check_note,
                who=who,
                why="CHECK requirement fixed/confirmed",
            )
        if new_attr_db_id != req.attribute_id or "value_text" in field_diffs or "num2" in field_diffs:
            _clear_requirement_overrides(
                conn,
                project_id,
                req.id,
                who=who,
                why=f"Requirement {req.display_id} value or attribute changed",
            )

    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
    recompute_project_stage(conn, project_id)
    remaining = len(list_check_requirements(conn, project_id))
    return len(plan), remaining


def _same_req_value(a: object, b: object) -> bool:
    sa, sb = _t(a), _t(b)
    if sa == "" and sb == "":
        return True
    try:
        return float(sa) == float(sb)
    except (TypeError, ValueError):
        return sa.casefold() == sb.casefold()


def update_typed_requirements(
    conn: sqlite3.Connection,
    project_id: int,
    rows: Sequence[TypedRequirementInput],
    *,
    who: str = "",
) -> TypedRepoUpdateResult:
    """Replace/diff a ``source='typed'`` project's requirements inside the caller's transaction.

    Unchanged rows keep their existing ``id``, ``client_wording``, ``check_note``, and ``checked_at``.
    """
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    if proj.source != "typed":
        raise UserError(
            f"{proj.name!r} was mapped from a client document – its requirements are corrected via "
            "Review -> Client requirements, not edited as typed requirements."
        )

    all_attrs = list_attributes(conn, proj.category_id, include_retired=True)
    active_attrs = {a.attr_id.upper(): a for a in all_attrs if a.retired_in is None}
    retired_attrs = {a.attr_id.upper(): a for a in all_attrs if a.retired_in is not None}
    attrs = {a.attr_id.upper(): a for a in all_attrs}

    existing = list_requirements(conn, project_id)
    old_by_attr = {r.attr_id.upper(): r for r in existing if not r.is_new}
    existing_retired_ids = {aid for aid in old_by_attr if aid in retired_attrs}
    built, problems = check_typed_rows(
        active_attrs,
        rows,
        retired_attrs=retired_attrs,
        allowed_retired_ids=existing_retired_ids,
    )
    if not problems:
        for b in built:
            aid = b.attr_id.upper()
            if aid in existing_retired_ids:
                attr = attrs[aid]
                old_req = old_by_attr[aid]
                val_text, _, num2, _ = _encode_requirement_values(attr.check_type, b.value, b.value2)
                if not (
                    _same_req_value(old_req.value_text, val_text)
                    and _same_req_value(old_req.num2, num2)
                    and old_req.priority == b.priority
                ):
                    problems.append(
                        f"{attr.name} ({aid}): attribute is retired – keep this existing row unchanged or remove it"
                    )
    if problems:
        raise UserError("Nothing was saved – fix these requirements first:\n  " + "\n  ".join(problems))

    old_order = [r.attr_id.upper() for r in existing if not r.is_new]
    new_order = [b.attr_id.upper() for b in built]

    added: list[str] = []
    changed: list[str] = []
    removed: list[str] = [r.attr_id for r in existing if r.attr_id.upper() not in set(new_order)]

    ts = now_iso()
    any_change = bool(removed) or (old_order != new_order)

    # Delete removed rows first (logging/clearing any attached overrides cleanly).
    for old_req in existing:
        if old_req.attr_id.upper() not in set(new_order):
            _clear_requirement_overrides(
                conn,
                project_id,
                old_req.id,
                who=who,
                why=f"Removed typed requirement {old_req.attr_id}",
            )
            conn.execute("DELETE FROM requirements WHERE id = ?", (old_req.id,))
            record_change(
                conn,
                entity="requirement",
                entity_id=old_req.id,
                field="deleted",
                old=f"{old_req.attr_id}: {old_req.value_text}",
                new=None,
                who=who,
                why="Removed typed requirement",
            )

    for idx, b in enumerate(built, start=1):
        sort_order = idx * 10
        attr = attrs[b.attr_id.upper()]
        val_text, num, num2, yes_no = _encode_requirement_values(attr.check_type, b.value, b.value2)
        is_flagged = b.note.strip().upper().startswith("CHECK:")
        checked_ts = None if is_flagged else ts
        old_req = old_by_attr.get(b.attr_id.upper())
        if old_req is not None:
            same_val = _same_req_value(old_req.value_text, val_text)
            same_v2 = _same_req_value(old_req.num2, num2)
            same_prio = old_req.priority == b.priority
            if same_val and same_v2 and same_prio:
                if old_req.sort_order != sort_order:
                    conn.execute(
                        "UPDATE requirements SET sort_order = ? WHERE id = ?",
                        (sort_order, old_req.id),
                    )
                continue

            changed.append(b.attr_id)
            any_change = True
            conn.execute(
                """
                UPDATE requirements
                SET value_text = ?, num = ?, num2 = ?, yes_no = ?, priority = ?,
                    client_wording = ?, check_note = ?, checked_at = ?, updated_at = ?, sort_order = ?
                WHERE id = ?
                """,
                (
                    val_text,
                    num,
                    num2,
                    yes_no,
                    b.priority,
                    b.wording,
                    b.note,
                    checked_ts,
                    ts,
                    sort_order,
                    old_req.id,
                ),
            )
            record_change(
                conn,
                entity="requirement",
                entity_id=old_req.id,
                field="value_text",
                old=f"{old_req.value_text} ({old_req.priority})",
                new=f"{val_text} ({b.priority})",
                who=who,
                why="Updated typed requirement",
            )
            if not same_val or not same_v2:
                _clear_requirement_overrides(
                    conn,
                    project_id,
                    old_req.id,
                    who=who,
                    why=f"Typed requirement {b.attr_id} value changed",
                )
        else:
            added.append(b.attr_id)
            any_change = True
            cur = conn.execute(
                """
                INSERT INTO requirements (
                    project_id, attribute_id, new_label, value_text, num, num2, yes_no,
                    priority, client_wording, confidence, check_note, checked_at,
                    updated_at, sort_order
                ) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, 'High', ?, ?, ?, ?)
                """,
                (
                    project_id,
                    attr.id,
                    val_text,
                    num,
                    num2,
                    yes_no,
                    b.priority,
                    b.wording,
                    b.note,
                    checked_ts,
                    ts,
                    sort_order,
                ),
            )
            record_change(
                conn,
                entity="requirement",
                entity_id=int(cur.lastrowid),
                field="created",
                old=None,
                new=f"{b.attr_id}: {val_text} ({b.priority})",
                who=who,
                why="Added typed requirement",
            )

    if any_change:
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
        recompute_project_stage(conn, project_id)

    return TypedRepoUpdateResult(
        added=tuple(added),
        changed=tuple(changed),
        removed=tuple(removed),
        saved=any_change,
    )


def set_reference_attribute_priority(
    conn: sqlite3.Connection,
    project_id: int,
    attr_id: str,
    priority: str,
    *,
    who: str = "",
) -> Requirement | None:
    """Set per-row priority for a reference-backed attribute via a blank-value ``requirements`` row.

    Migrates any existing reviewer overrides on ``attr:<id>`` to ``req:<id>`` inside the
    same transaction so overrides are preserved when a blank-value row is created.
    """
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    clean_prio = (priority or "").strip().capitalize()
    if clean_prio not in PRIORITIES:
        raise UserError(f"Priority must be one of {', '.join(PRIORITIES)}, not {priority!r}.")

    attr = get_attribute(conn, proj.category_id, attr_id)
    if attr is None or attr.retired_in is not None:
        raise UserError(f"Active attribute {attr_id!r} was not found in this category's Library.")
    if attr.check_type == "MANUAL":
        raise UserError(f"{attr.attr_id} ({attr.name}) is MANUAL and is not populated from a reference product.")

    existing = next((r for r in list_requirements(conn, project_id) if r.attribute_id == attr.id), None)
    ts = now_iso()
    if existing is not None:
        if existing.priority == clean_prio:
            return existing
        conn.execute(
            "UPDATE requirements SET priority = ?, updated_at = ? WHERE id = ?",
            (clean_prio, ts, existing.id),
        )
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
        record_change(
            conn,
            entity="requirement",
            entity_id=existing.id,
            field="priority",
            old=existing.priority,
            new=clean_prio,
            who=who,
            why="Updated requirement priority",
        )
        row = conn.execute(f"{_REQ_SELECT} WHERE r.id = ?", (existing.id,)).fetchone()
        assert row is not None
        return _row_to_requirement(row)

    if clean_prio == attr.default_priority:
        return None

    cur = conn.execute(
        """
        INSERT INTO requirements (
            project_id, attribute_id, new_label, value_text, num, num2, yes_no,
            priority, client_wording, confidence, check_note, checked_at,
            updated_at, sort_order
        ) VALUES (?, ?, '', '', NULL, NULL, NULL, ?, '', '', '', ?, ?, ?)
        """,
        (project_id, attr.id, clean_prio, ts, ts, attr.sort_order),
    )
    new_req_id = int(cur.lastrowid)
    # Move any existing overrides on this attribute to the new requirement row so nothing is orphaned.
    conn.execute(
        """
        UPDATE overrides
        SET target_key = ?, requirement_id = ?, attribute_id = NULL
        WHERE project_id = ? AND attribute_id = ? AND requirement_id IS NULL
        """,
        (f"req:{new_req_id}", new_req_id, project_id, attr.id),
    )
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
    record_change(
        conn,
        entity="requirement",
        entity_id=new_req_id,
        field="priority",
        old=attr.default_priority,
        new=clean_prio,
        who=who,
        why="Updated requirement priority",
    )
    row = conn.execute(f"{_REQ_SELECT} WHERE r.id = ?", (new_req_id,)).fetchone()
    assert row is not None
    return _row_to_requirement(row)


def reset_reference_attribute_priority(
    conn: sqlite3.Connection,
    project_id: int,
    attr_id: str,
    *,
    who: str = "",
) -> bool:
    """Reset an attribute's priority back to the Library default.

    Removes any blank-value ``requirements`` row after migrating overrides back to ``attr:<id>``.
    """
    proj = get_project(conn, project_id)
    if proj is None:
        raise UserError(f"Project #{project_id} was not found.")
    attr = get_attribute(conn, proj.category_id, attr_id)
    if attr is None:
        raise UserError(f"Attribute {attr_id!r} was not found in this category's Library.")

    existing = next((r for r in list_requirements(conn, project_id) if r.attribute_id == attr.id), None)
    if existing is None:
        return False

    ts = now_iso()
    is_blank_row = not existing.value_text.strip() and existing.num is None and existing.yes_no is None
    if is_blank_row:
        # Migrate overrides BEFORE deleting the requirement so ON DELETE CASCADE does not drop them.
        conn.execute(
            """
            UPDATE overrides
            SET target_key = ?, requirement_id = NULL, attribute_id = ?
            WHERE project_id = ? AND requirement_id = ?
            """,
            (f"attr:{attr.id}", attr.id, project_id, existing.id),
        )
        conn.execute("DELETE FROM requirements WHERE id = ?", (existing.id,))
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
        record_change(
            conn,
            entity="requirement",
            entity_id=existing.id,
            field="priority",
            old=existing.priority,
            new=attr.default_priority,
            who=who,
            why="Reset requirement priority to Library default",
        )
        return True

    if existing.priority == attr.default_priority:
        return False
    conn.execute(
        "UPDATE requirements SET priority = ?, updated_at = ? WHERE id = ?",
        (attr.default_priority, ts, existing.id),
    )
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
    record_change(
        conn,
        entity="requirement",
        entity_id=existing.id,
        field="priority",
        old=existing.priority,
        new=attr.default_priority,
        who=who,
        why="Reset requirement priority to Library default",
    )
    return True


def list_pending_target_specs(conn: sqlite3.Connection, project_id: int) -> list[PendingSpecItem]:
    """Return pending non-MANUAL target-product specs for a ``source='product'`` project."""
    proj = get_project(conn, project_id)
    if proj is None or proj.source != "product" or proj.reference_product_id is None:
        return []
    rows = conn.execute(
        """
        SELECT
            sv.id AS spec_value_id,
            sv.product_id,
            p.model,
            sv.attribute_id,
            a.attr_id,
            a.name AS attr_name,
            a.check_type,
            a.unit,
            sv.value_text,
            sv.source,
            sv.page,
            sv.quote,
            sv.why
        FROM spec_values sv
        JOIN products p ON p.id = sv.product_id
        JOIN attributes a ON a.id = sv.attribute_id
        LEFT JOIN requirements r
          ON r.project_id = ? AND r.attribute_id = sv.attribute_id
        WHERE sv.product_id = ?
          AND p.deleted_at IS NULL
          AND sv.superseded_by IS NULL
          AND sv.review = 'pending'
          AND a.retired_in IS NULL
          AND a.check_type <> 'MANUAL'
          AND (
              r.id IS NULL
              OR (TRIM(r.value_text) = '' AND r.num IS NULL AND r.yes_no IS NULL)
          )
        ORDER BY a.sort_order ASC, sv.id ASC
        """,
        (project_id, proj.reference_product_id),
    ).fetchall()
    return [
        PendingSpecItem(
            spec_value_id=int(r["spec_value_id"]),
            product_id=int(r["product_id"]),
            model=str(r["model"]),
            attribute_id=int(r["attribute_id"]),
            attr_id=str(r["attr_id"]),
            attr_name=str(r["attr_name"]),
            check_type=str(r["check_type"]),
            unit=str(r["unit"]),
            value_text=str(r["value_text"]),
            source=str(r["source"]),
            page=int(r["page"]) if r["page"] is not None else None,
            quote=str(r["quote"]),
            why=str(r["why"]),
        )
        for r in rows
    ]
