"""SQLite repository for ``spec_values`` with supersede history and review decisions."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Mapping, Sequence

from compliance_agent.db.connect import now_iso
from compliance_agent.db.repo_changes import record_change
from compliance_agent.db.repo_library import list_attributes
from compliance_agent.db.repo_products import get_product
from compliance_agent.domain import (
    NUMERIC_CHECKS,
    ModeRecheckHit,
    ModeRecheckResult,
    PendingSpecItem,
    SpecDecision,
    SpecValue,
)
from compliance_agent.ui import UserError
from compliance_agent.validate.client import negative_value_check
from compliance_agent.validate.numbers import cell_value
from compliance_agent.validate.specs import ValidatedSpecRow, operating_mode_reason, parse_typed_spec

_DECISION_MAP = {"ok": "OK", "fix": "Fix", "not stated": "Not stated"}


def _row_to_spec(row: sqlite3.Row) -> SpecValue:
    return SpecValue(
        id=int(row["id"]),
        product_id=int(row["product_id"]),
        attribute_id=int(row["attribute_id"]),
        attr_id=str(row["attr_code"]),
        datasheet_id=int(row["datasheet_id"]) if row["datasheet_id"] is not None else None,
        run_id=int(row["run_id"]) if row["run_id"] is not None else None,
        value_text=str(row["value_text"]),
        num=float(row["num"]) if row["num"] is not None else None,
        num2=float(row["num2"]) if row["num2"] is not None else None,
        yes_no=int(row["yes_no"]) if row["yes_no"] is not None else None,
        stated=int(row["stated"]),
        source=str(row["source"]),
        page=int(row["page"]) if row["page"] is not None else None,
        quote=str(row["quote"]),
        options=str(row["options"]),
        review=str(row["review"]),
        why=str(row["why"]),
        superseded_by=int(row["superseded_by"]) if row["superseded_by"] is not None else None,
        created_at=str(row["created_at"]),
    )


def _fetch_spec_by_id(conn: sqlite3.Connection, spec_id: int) -> SpecValue:
    row = conn.execute(
        """
        SELECT sv.id, sv.product_id, sv.attribute_id, a.attr_id AS attr_code,
               sv.datasheet_id, sv.run_id, sv.value_text, sv.num, sv.num2, sv.yes_no,
               sv.stated, sv.source, sv.page, sv.quote, sv.options, sv.review, sv.why,
               sv.superseded_by, sv.created_at
        FROM spec_values sv
        JOIN attributes a ON a.id = sv.attribute_id
        WHERE sv.id = ?
        """,
        (spec_id,),
    ).fetchone()
    assert row is not None
    return _row_to_spec(row)


def insert_spec_values(
    conn: sqlite3.Connection,
    *,
    product_id: int,
    rows: Sequence[ValidatedSpecRow],
    attr_id_to_db: Mapping[str, int],
    datasheet_id: int | None,
    run_id: int | None,
) -> list[SpecValue]:
    """Insert initial current ``spec_values`` rows for a newly imported product."""
    created_at = now_iso()
    inserted_ids: list[int] = []
    for row in rows:
        attr_db_id = attr_id_to_db[row.attr_id]
        why_text = "; ".join(row.reasons)
        cur = conn.execute(
            """
            INSERT INTO spec_values (
                product_id, attribute_id, datasheet_id, run_id,
                value_text, num, num2, yes_no, stated,
                source, page, quote, options, review, why, superseded_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                product_id,
                attr_db_id,
                datasheet_id,
                run_id,
                row.value_text,
                row.num,
                row.num2,
                row.yes_no,
                row.stated,
                row.source,
                row.page,
                row.quote,
                row.options,
                row.review,
                why_text,
                created_at,
            ),
        )
        inserted_ids.append(int(cur.lastrowid))
    return [_fetch_spec_by_id(conn, sid) for sid in inserted_ids]


def list_current_specs(conn: sqlite3.Connection, product_id: int) -> list[SpecValue]:
    """Return all active (``superseded_by IS NULL``) spec values in Library order."""
    rows = conn.execute(
        """
        SELECT sv.id, sv.product_id, sv.attribute_id, a.attr_id AS attr_code,
               sv.datasheet_id, sv.run_id, sv.value_text, sv.num, sv.num2, sv.yes_no,
               sv.stated, sv.source, sv.page, sv.quote, sv.options, sv.review, sv.why,
               sv.superseded_by, sv.created_at
        FROM spec_values sv
        JOIN attributes a ON a.id = sv.attribute_id
        WHERE sv.product_id = ? AND sv.superseded_by IS NULL
        ORDER BY a.sort_order ASC, a.id ASC
        """,
        (product_id,),
    ).fetchall()
    return [_row_to_spec(r) for r in rows]


def list_spec_history(
    conn: sqlite3.Connection,
    product_id: int,
    attribute_id: int,
) -> list[SpecValue]:
    """Return every version (superseded and active) for one product + attribute."""
    rows = conn.execute(
        """
        SELECT sv.id, sv.product_id, sv.attribute_id, a.attr_id AS attr_code,
               sv.datasheet_id, sv.run_id, sv.value_text, sv.num, sv.num2, sv.yes_no,
               sv.stated, sv.source, sv.page, sv.quote, sv.options, sv.review, sv.why,
               sv.superseded_by, sv.created_at
        FROM spec_values sv
        JOIN attributes a ON a.id = sv.attribute_id
        WHERE sv.product_id = ? AND sv.attribute_id = ?
        ORDER BY sv.id ASC
        """,
        (product_id, attribute_id),
    ).fetchall()
    return [_row_to_spec(r) for r in rows]


def list_pending_specs(
    conn: sqlite3.Connection,
    category_id: int,
    *,
    model: str | None = None,
) -> list[PendingSpecItem]:
    """Return pending current spec values across active products in ``category_id``."""
    model_sql = ""
    params: list[object] = [category_id]
    if model is not None and model.strip():
        model_sql = "AND p.model = ? COLLATE NOCASE"
        params.append(model.strip())
    rows = conn.execute(
        f"""
        SELECT sv.id AS spec_value_id, p.id AS product_id, p.model, a.id AS attribute_id,
               a.attr_id, a.name AS attr_name, a.check_type, a.unit,
               sv.value_text, sv.source, sv.page, sv.quote, sv.why
        FROM spec_values sv
        JOIN products p ON p.id = sv.product_id
        JOIN attributes a ON a.id = sv.attribute_id
        WHERE p.category_id = ?
          AND p.deleted_at IS NULL
          AND sv.superseded_by IS NULL
          AND sv.review = 'pending'
          {model_sql}
        ORDER BY p.model COLLATE NOCASE, a.sort_order ASC, a.id ASC
        """,
        params,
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


def supersede_spec_value(
    conn: sqlite3.Connection,
    old_spec: SpecValue,
    *,
    value_text: str,
    num: float | None,
    num2: float | None,
    yes_no: int | None,
    stated: int,
    source: str,
    page: int | None,
    quote: str,
    options: str,
    review: str,
    why: str,
    datasheet_id: int | None = None,
    run_id: int | None = None,
) -> SpecValue:
    """Replace ``old_spec`` with a new active row while preserving ``idx_spec_values_one_current``."""
    # Insert with a temporary non-NULL superseded_by so the partial unique index
    # (WHERE superseded_by IS NULL) never observes two active rows simultaneously.
    cur = conn.execute(
        """
        INSERT INTO spec_values (
            product_id, attribute_id, datasheet_id, run_id,
            value_text, num, num2, yes_no, stated,
            source, page, quote, options, review, why, superseded_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            old_spec.product_id,
            old_spec.attribute_id,
            datasheet_id if datasheet_id is not None else old_spec.datasheet_id,
            run_id if run_id is not None else old_spec.run_id,
            value_text,
            num,
            num2,
            yes_no,
            stated,
            source,
            page,
            quote,
            options,
            review,
            why,
            old_spec.id,
            now_iso(),
        ),
    )
    new_id = int(cur.lastrowid)
    conn.execute("UPDATE spec_values SET superseded_by = ? WHERE id = ?", (new_id, old_spec.id))
    conn.execute("UPDATE spec_values SET superseded_by = NULL WHERE id = ?", (new_id,))
    return _fetch_spec_by_id(conn, new_id)


def _same_spec_value(a: str, b: str) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return a.strip().casefold() == b.strip().casefold()


def apply_spec_decisions(
    conn: sqlite3.Connection,
    category_id: int,
    decisions: Sequence[SpecDecision],
    *,
    who: str = "",
) -> int:
    """Validate and apply human review decisions atomically (all-or-nothing).

    # ported from legacy apply.apply_spec_decisions
    """
    if not decisions:
        return 0

    attrs = {a.attr_id.upper(): a for a in list_attributes(conn, category_id, include_retired=True)}
    problems: list[str] = []
    plan: list[tuple[SpecValue, object, str, object]] = []
    seen: set[tuple[int, int]] = set()
    product_cache: dict[str, int] = {}
    spec_cache: dict[int, dict[str, SpecValue]] = {}

    for idx, dec in enumerate(decisions, start=1):
        model = dec.model.strip()
        rid = dec.attr_id.strip().upper()
        what = f"{idx}. {model or '?'} {rid or '?'}"
        kind = _DECISION_MAP.get(dec.decision.strip().casefold())
        if not kind:
            problems.append(
                f"{what}: decision must be OK, Fix or Not stated (got {dec.decision!r})"
            )
            continue

        prod_key = model.casefold()
        if prod_key not in product_cache:
            prod = get_product(conn, category_id, model, include_deleted=False)
            if prod is None:
                problems.append(f"{what}: product {model!r} not found in catalogue")
                continue
            product_cache[prod_key] = prod.id
            spec_cache[prod.id] = {sv.attr_id.upper(): sv for sv in list_current_specs(conn, prod.id)}

        pid = product_cache[prod_key]
        current_sv = spec_cache[pid].get(rid)
        attr = attrs.get(rid)
        if current_sv is None or attr is None:
            problems.append(f"{what}: no current spec row for this product and attribute")
            continue

        pair = (pid, attr.id)
        if pair in seen:
            problems.append(f"{what}: decided twice")
            continue
        seen.add(pair)

        new_cell: object = None
        if kind == "Fix":
            new_cell, err = cell_value(dec.value, attr.check_type, attr.unit, attr.name)
            if err:
                problems.append(f"{what}: {err}")
                continue
            if attr.check_type in NUMERIC_CHECKS and str(new_cell).casefold() != "not stated":
                _, chk_num, chk_num2, _, _ = parse_typed_spec(new_cell, attr.check_type)
                neg_err = ""
                for val in (chk_num, chk_num2):
                    if val is not None:
                        sev, msg = negative_value_check(attr, float(val))
                        if sev == "error":
                            neg_err = msg
                            break
                if neg_err:
                    problems.append(f"{what}: {neg_err}")
                    continue
        plan.append((current_sv, attr, kind, new_cell))

    if problems:
        raise UserError("Nothing was saved – fix these decisions first:\n  " + "\n  ".join(problems))

    today = dt.date.today().isoformat()
    for current_sv, attr, kind, new_cell in plan:
        old_val = current_sv.value_text
        if kind == "Fix" or (kind == "Not stated" and old_val.casefold() != "not stated"):
            target_val = new_cell if kind == "Fix" else "Not stated"
            stated, num, num2, yes_no, display_val = parse_typed_spec(target_val, attr.check_type)
            if not _same_spec_value(display_val, old_val):
                label = "corrected by hand" if kind == "Fix" else "set to Not stated by hand"
                new_source = (
                    (f"{current_sv.source} | " if current_sv.source else "")
                    + f"{label} {today} (was {old_val or 'empty'})"
                )
                new_sv = supersede_spec_value(
                    conn,
                    current_sv,
                    value_text=display_val,
                    num=num,
                    num2=num2,
                    yes_no=yes_no,
                    stated=stated,
                    source=new_source,
                    page=current_sv.page,
                    quote=current_sv.quote,
                    options=current_sv.options,
                    review="ok",
                    why=current_sv.why,
                )
                from compliance_agent.db.repo_ranking import clear_overrides_for_product_attribute

                clear_overrides_for_product_attribute(
                    conn,
                    current_sv.product_id,
                    current_sv.attribute_id,
                    who=who,
                    why=f"Product spec {attr.attr_id} value changed ({old_val or 'empty'} -> {display_val})",
                )
                record_change(
                    conn,
                    entity="spec_value",
                    entity_id=new_sv.id,
                    field="value_text",
                    old=old_val,
                    new=display_val,
                    who=who,
                    why=f"Review decision ({kind})",
                )
                if current_sv.review != "ok":
                    record_change(
                        conn,
                        entity="spec_value",
                        entity_id=new_sv.id,
                        field="review",
                        old=current_sv.review,
                        new="ok",
                        who=who,
                        why=f"Review decision ({kind})",
                    )
                continue

        if current_sv.review != "ok":
            conn.execute("UPDATE spec_values SET review = 'ok' WHERE id = ?", (current_sv.id,))
            record_change(
                conn,
                entity="spec_value",
                entity_id=current_sv.id,
                field="review",
                old=current_sv.review,
                new="ok",
                who=who,
                why=f"Review decision ({kind})",
            )

    return len(plan)


def replace_product_specs(
    conn: sqlite3.Connection,
    *,
    product_id: int,
    rows: Sequence[ValidatedSpecRow],
    attr_id_to_db: Mapping[str, int],
    datasheet_id: int | None,
    run_id: int | None,
    preserve_ok_on_same: bool = False,
    who: str = "",
    why: str = "",
) -> tuple[int, int, int]:
    """Replace a product's current specs via ``superseded_by`` (used by D80 ``use_reply``).

    Returns ``(changed_count, kept_ok_count, lost_ok_count)``.
    """
    existing = {sv.attr_id.upper(): sv for sv in list_current_specs(conn, product_id)}
    old_ok_total = sum(1 for sv in existing.values() if sv.review == "ok")
    changed = 0
    kept_ok = 0

    for row in rows:
        attr_db_id = attr_id_to_db[row.attr_id]
        old_sv = existing.get(row.attr_id.upper())
        new_review = row.review
        new_why = "; ".join(row.reasons)

        if old_sv is None:
            changed += 1
            conn.execute(
                """
                INSERT INTO spec_values (
                    product_id, attribute_id, datasheet_id, run_id,
                    value_text, num, num2, yes_no, stated,
                    source, page, quote, options, review, why, superseded_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    product_id,
                    attr_db_id,
                    datasheet_id,
                    run_id,
                    row.value_text,
                    row.num,
                    row.num2,
                    row.yes_no,
                    row.stated,
                    row.source,
                    row.page,
                    row.quote,
                    row.options,
                    new_review,
                    new_why,
                    now_iso(),
                ),
            )
            continue

        same_val = _same_spec_value(old_sv.value_text, row.value_text)
        if not same_val:
            changed += 1
        elif preserve_ok_on_same and old_sv.review == "ok":
            new_review = "ok"
            new_why = ""
            kept_ok += 1

        new_sv = supersede_spec_value(
            conn,
            old_sv,
            value_text=row.value_text,
            num=row.num,
            num2=row.num2,
            yes_no=row.yes_no,
            stated=row.stated,
            source=row.source,
            page=row.page,
            quote=row.quote,
            options=row.options,
            review=new_review,
            why=new_why,
            datasheet_id=datasheet_id,
            run_id=run_id,
        )
        if not same_val:
            from compliance_agent.db.repo_ranking import clear_overrides_for_product_attribute

            clear_overrides_for_product_attribute(
                conn,
                product_id,
                attr_db_id,
                who=who,
                why=why or f"Product spec {row.attr_id} value changed",
            )
            record_change(
                conn,
                entity="spec_value",
                entity_id=new_sv.id,
                field="value_text",
                old=old_sv.value_text,
                new=row.value_text,
                who=who,
                why=why or "Replaced from saved AI reply",
            )

    lost_ok = old_ok_total - kept_ok
    return changed, kept_ok, lost_ok


def get_specs_by_ids(conn: sqlite3.Connection, spec_ids: Sequence[int]) -> dict[int, SpecValue]:
    """Return ``{spec_id: SpecValue}`` for exact snapshotted IDs (including superseded rows)."""
    unique_ids = sorted({int(sid) for sid in spec_ids})
    if not unique_ids:
        return {}
    placeholders = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"""
        SELECT sv.id, sv.product_id, sv.attribute_id, a.attr_id AS attr_code,
               sv.datasheet_id, sv.run_id, sv.value_text, sv.num, sv.num2, sv.yes_no,
               sv.stated, sv.source, sv.page, sv.quote, sv.options, sv.review, sv.why,
               sv.superseded_by, sv.created_at
        FROM spec_values sv
        JOIN attributes a ON a.id = sv.attribute_id
        WHERE sv.id IN ({placeholders})
        """,
        unique_ids,
    ).fetchall()
    return {int(r["id"]): _row_to_spec(r) for r in rows}


def recheck_operating_modes(
    conn: sqlite3.Connection,
    category_id: int,
    *,
    model: str | None = None,
    who: str = "",
) -> ModeRecheckResult:
    """Re-check stored ``auto`` / ``auto_config`` specs for operating modes without AI calls (U-03).

    Rows still in ``auto`` or ``auto_config`` whose quote/source/options match
    ``operating_mode_reason`` are moved to ``pending`` with an audit entry in ``changes``.
    Rows already marked ``ok`` by a person are never modified – only returned in ``ok_matches``.
    """
    model_sql = ""
    params: list[object] = [category_id]
    if model is not None and model.strip():
        model_sql = "AND p.model = ? COLLATE NOCASE"
        params.append(model.strip())

    rows = conn.execute(
        f"""
        SELECT sv.id AS spec_value_id, p.model, a.attr_id, a.name AS attr_name,
               sv.value_text, sv.source, sv.quote, sv.options, sv.review, sv.why
        FROM spec_values sv
        JOIN products p ON p.id = sv.product_id
        JOIN attributes a ON a.id = sv.attribute_id
        WHERE p.category_id = ?
          AND p.deleted_at IS NULL
          AND sv.superseded_by IS NULL
          AND sv.stated = 1
          AND sv.review IN ('auto', 'auto_config', 'ok')
          {model_sql}
        ORDER BY p.model COLLATE NOCASE, a.sort_order ASC, a.id ASC
        """,
        params,
    ).fetchall()

    flagged: list[ModeRecheckHit] = []
    ok_matches: list[ModeRecheckHit] = []
    for r in rows:
        reason = operating_mode_reason(
            str(r["value_text"]),
            str(r["quote"]),
            str(r["source"]),
            str(r["options"]),
        )
        if not reason:
            continue
        sv_id = int(r["spec_value_id"])
        prev_review = str(r["review"])
        hit = ModeRecheckHit(
            spec_value_id=sv_id,
            model=str(r["model"]),
            attr_id=str(r["attr_id"]),
            attr_name=str(r["attr_name"]),
            value_text=str(r["value_text"]),
            prev_review=prev_review,
            reason=reason,
        )
        if prev_review == "ok":
            ok_matches.append(hit)
            continue

        old_why = str(r["why"] or "").strip()
        new_why = reason if not old_why else (old_why if reason in old_why else f"{old_why}; {reason}")
        conn.execute(
            "UPDATE spec_values SET review = 'pending', why = ? WHERE id = ?",
            (new_why, sv_id),
        )
        record_change(
            conn,
            entity="spec_value",
            entity_id=sv_id,
            field="review",
            old=prev_review,
            new="pending",
            who=who,
            why=reason,
        )
        flagged.append(hit)

    return ModeRecheckResult(flagged=tuple(flagged), ok_matches=tuple(ok_matches))
