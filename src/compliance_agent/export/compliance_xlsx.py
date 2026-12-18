"""Internal compliance workbook builder for sales (Ranking, Compliance, Evidence, Changes)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from compliance_agent.domain import (
    Attribute,
    Category,
    ChangeRecord,
    PendingSpecItem,
    Project,
    RankBaseline,
    RankCellResult,
    RankRow,
    RankRun,
    SpecValue,
    StalenessInfo,
    baseline_label,
    parse_rank_baseline,
)
from compliance_agent.export.xlsx_style import (
    BOX_BORDER,
    OUTCOME_FILLS,
    WARN_FILL,
    apply_print_setup,
    fill_hex,
    requirement_text,
    save_workbook,
    set_cell_value,
    status_fill_hex,
    style_header_row,
)
from compliance_agent.ui import UserError
from compliance_agent.validate.specs import legacy_review_label


def build_compliance_workbook(
    *,
    project: Project,
    category: Category,
    rank_run: RankRun,
    rows: Sequence[RankRow],
    cells: Sequence[RankCellResult],
    attr_by_id: Mapping[int, Attribute],
    req_wordings: Mapping[int, str],
    specs_by_id: Mapping[int, SpecValue],
    changes: Sequence[ChangeRecord],
    staleness: StalenessInfo,
    out: Path,
    open_checks: Sequence[str] = (),
    baseline: RankBaseline | None = None,
    pending_target_specs: Sequence[PendingSpecItem] = (),
) -> Path:
    """Build the internal compliance workbook across all ranked products."""
    if not rows:
        raise UserError("No ranked products to export.")

    try:
        meta = json.loads(rank_run.settings_json or "{}")
    except ValueError:
        meta = {}
    effective_baseline = baseline if baseline is not None else parse_rank_baseline(rank_run.settings_json)
    lib_ver = meta.get("library_version", category.library_version) if isinstance(meta, dict) else category.library_version
    provisional_ids: set[int] = (
        {int(pid) for pid in meta.get("provisional_product_ids", [])}
        if isinstance(meta, dict) and isinstance(meta.get("provisional_product_ids"), list)
        else set()
    )

    by_prod: dict[int, dict[str, RankCellResult]] = {}
    for cell in cells:
        by_prod.setdefault(cell.product_id, {})[cell.target_key] = cell

    req_order = sorted(
        by_prod.get(rows[0].product_id, {}).values(),
        key=lambda c: (c.sort_order, c.target_key),
    )

    wb = Workbook()

    # ---- Sheet 1: Ranking
    wr = wb.active
    wr.title = "Ranking"
    set_cell_value(wr, 1, 1, f"Internal compliance – {project.name}", font=Font(bold=True, size=15))

    stamp_rows: list[tuple[str, object]] = [
        ("Project", project.name),
        ("Category", f"{category.label} ({category.slug})"),
        ("Rank run ID", rank_run.id),
        ("Ranked at", rank_run.ran_at),
        ("Library version", lib_ver),
        ("Rank order", rank_run.rank_order),
        ("Top N", rank_run.top_n),
        (
            "Snapshot status",
            "STALE – re-run rank to refresh" if staleness.is_stale else "Current",
        ),
        ("Open CHECK rows", len(open_checks)),
    ]
    if effective_baseline is not None:
        stamp_rows.append(("Requested product", effective_baseline.model))
        stamp_rows.append(("Pending target specs", len(pending_target_specs)))
    for idx, (label, val) in enumerate(stamp_rows, start=3):
        set_cell_value(wr, idx, 1, label, font=Font(bold=True))
        set_cell_value(wr, idx, 2, val)

    cur_row = 3 + len(stamp_rows) + 1
    if staleness.is_stale:
        banner = (
            "WARNING: Data changed since this ranking ("
            + "; ".join(staleness.reasons)
            + "). Run rank again before sending a client report."
        )
        for col_idx in range(1, 9):
            set_cell_value(
                wr,
                cur_row,
                col_idx,
                banner if col_idx == 1 else "",
                wrap=True,
                vertical="center",
                border=BOX_BORDER,
                fill=WARN_FILL,
                font=Font(bold=True),
            )
        wr.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=8)
        wr.row_dimensions[cur_row].height = 28
        cur_row += 2

    if open_checks:
        chk_banner = (
            f"WARNING: {len(open_checks)} open CHECK row(s) still need human confirmation before sending a client report: "
            + "; ".join(open_checks)
        )
        for col_idx in range(1, 9):
            set_cell_value(
                wr,
                cur_row,
                col_idx,
                chk_banner if col_idx == 1 else "",
                wrap=True,
                vertical="center",
                border=BOX_BORDER,
                fill=WARN_FILL,
                font=Font(bold=True),
            )
        wr.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=8)
        wr.row_dimensions[cur_row].height = 30
        cur_row += 2

    if pending_target_specs:
        pending_labels = "; ".join(
            f"{p.attr_id} {p.attr_name}" for p in pending_target_specs
        )
        pending_banner = (
            f"WARNING: Requested product has {len(pending_target_specs)} pending spec row(s) "
            f"to review before sending a client report: {pending_labels}"
        )
        for col_idx in range(1, 9):
            set_cell_value(
                wr,
                cur_row,
                col_idx,
                pending_banner if col_idx == 1 else "",
                wrap=True,
                vertical="center",
                border=BOX_BORDER,
                fill=WARN_FILL,
                font=Font(bold=True),
            )
        wr.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=8)
        wr.row_dimensions[cur_row].height = 30
        cur_row += 2

    rank_headers = [
        "Rank",
        "Model",
        "Brand",
        "Score",
        "Status",
        "Mandatory FAILS",
        "Mandatory failed items",
        "Mandatory NOT STATED / CLARIFY",
        "All FAILS",
        "All NOT STATED",
        "To review",
        "Spec rows not reviewed",
        "Top N",
        "Not stated items",
        "Failed items",
    ]
    rank_widths = [6, 26, 14, 9, 34, 14, 42, 16, 10, 12, 10, 16, 10, 46, 46]
    style_header_row(wr, cur_row, rank_headers, rank_widths, height=34)

    row_offset = 0
    if effective_baseline is not None:
        base_row_num = cur_row + 1
        base_vals: list[object] = [
            "",
            baseline_label(effective_baseline.model),
            effective_baseline.brand,
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ]
        base_fill = fill_hex("F2F2F2")
        for col_idx, val in enumerate(base_vals, start=1):
            set_cell_value(
                wr,
                base_row_num,
                col_idx,
                val,
                wrap=True,
                vertical="top",
                border=BOX_BORDER,
                fill=base_fill,
                font=Font(bold=(col_idx == 2), italic=True),
            )
        row_offset = 1

    any_provisional = False
    for offset, r in enumerate(rows, start=1):
        row_num = cur_row + row_offset + offset
        prod_cells = [by_prod.get(r.product_id, {}).get(c.target_key) for c in req_order]
        mand_fail_items = [
            f"{c.display_id} {c.attr_name}"
            for c in prod_cells
            if c is not None and c.req_priority.casefold() == "mandatory" and c.outcome == "FAILS"
        ]
        ns_items = [
            f"{c.display_id} {c.attr_name}"
            + (" (M)" if c.req_priority.casefold() == "mandatory" else "")
            for c in prod_cells
            if c is not None and c.outcome == "NOT STATED"
        ]
        fail_items = [
            f"{c.display_id} {c.attr_name}"
            + (" (M)" if c.req_priority.casefold() == "mandatory" else "")
            for c in prod_cells
            if c is not None and c.outcome == "FAILS"
        ]
        vals: list[object] = [
            r.rank,
            r.model,
            r.brand,
            r.score,
            r.status,
            r.mand_fails,
            "; ".join(mand_fail_items),
            r.mand_ns,
            r.fails,
            r.not_stated,
            r.review,
            r.unreviewed,
            f"Top {rank_run.top_n}" if r.rank <= rank_run.top_n else "",
            "; ".join(ns_items),
            "; ".join(fail_items),
        ]
        for col_idx, val in enumerate(vals, start=1):
            cell_fill = None
            if col_idx == 5:
                hx = status_fill_hex(r.status)
                if hx:
                    cell_fill = fill_hex(hx)
            is_prov = r.product_id in provisional_ids
            if is_prov:
                any_provisional = True
            set_cell_value(
                wr,
                row_num,
                col_idx,
                val,
                wrap=True,
                vertical="top",
                border=BOX_BORDER,
                fill=cell_fill,
                number_format=('0.0%"*"' if is_prov else "0.0%") if col_idx == 4 else None,
            )

    if any_provisional:
        set_cell_value(
            wr,
            cur_row + row_offset + len(rows) + 2,
            1,
            "* Provisional score: all compared rows were REVIEW, scored as NOT STATED as a placeholder until decided.",
            font=Font(italic=True, color="595959"),
        )

    wr.freeze_panes = f"A{cur_row + 1}"
    wr.auto_filter.ref = f"A{cur_row}:{get_column_letter(len(rank_headers))}{cur_row + row_offset + len(rows)}"
    apply_print_setup(wr, header_rows=f"{cur_row}:{cur_row}")

    # ---- Sheet 2: Compliance
    wc = wb.create_sheet("Compliance")
    comp_headers = ["ID", "Section", "Requirement", "Check", "Source", "Priority", "Client wording", "Required"]
    comp_widths = [9, 18, 28, 10, 12, 11, 44, 16]
    for r in rows:
        comp_headers += [f"{r.model}\nValue", f"{r.model}\nResult", f"{r.model}\nReason"]
        comp_widths += [16, 12, 38]
    style_header_row(wc, 1, comp_headers, comp_widths, height=42)

    for row_idx, cell0 in enumerate(req_order, start=2):
        attr = attr_by_id.get(cell0.attribute_id) if cell0.attribute_id else None
        section = attr.section if attr is not None else ""
        wording = req_wordings.get(cell0.requirement_id, "") if cell0.requirement_id is not None else ""
        if not wording and cell0.req_source == "Reference":
            wording = "(Requested product)" if project.source == "product" else "(Reference model)"
        source_label = (
            "Requested product"
            if project.source == "product" and cell0.req_source == "Reference"
            else cell0.req_source
        )
        req_text = (
            "(see client requirement)"
            if cell0.check_type in ("NEW", "MANUAL")
            else requirement_text(
                cell0.check_type,
                cell0.req_num if cell0.req_num is not None else cell0.req_value_text,
                cell0.req_num2,
                cell0.unit,
            )
        )
        base = [
            cell0.display_id,
            section,
            cell0.attr_name,
            cell0.check_type,
            source_label,
            cell0.req_priority,
            wording,
            req_text,
        ]
        for col_idx, val in enumerate(base, start=1):
            set_cell_value(wc, row_idx, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)

        for prod_idx, r in enumerate(rows):
            c = by_prod.get(r.product_id, {}).get(cell0.target_key)
            base_col = 9 + 3 * prod_idx
            if c is None:
                for offset in range(3):
                    set_cell_value(
                        wc, row_idx, base_col + offset, "", wrap=True, vertical="top", border=BOX_BORDER
                    )
                continue
            res_disp = c.outcome + (" *" if c.overridden else "")
            res_hex = OUTCOME_FILLS.get(c.outcome)
            set_cell_value(
                wc,
                row_idx,
                base_col,
                c.spec_value_text or "Not stated",
                wrap=True,
                vertical="top",
                border=BOX_BORDER,
            )
            set_cell_value(
                wc,
                row_idx,
                base_col + 1,
                res_disp,
                wrap=True,
                vertical="top",
                border=BOX_BORDER,
                fill=fill_hex(res_hex) if res_hex else None,
            )
            set_cell_value(
                wc,
                row_idx,
                base_col + 2,
                c.reason,
                wrap=True,
                vertical="top",
                border=BOX_BORDER,
            )

    wc.freeze_panes = "I2"
    wc.auto_filter.ref = f"A1:{get_column_letter(len(comp_headers))}{max(len(req_order) + 1, 1)}"
    wide_compliance = len(rows) > 6
    apply_print_setup(
        wc,
        header_rows="1:1",
        repeat_cols="A:H" if wide_compliance else None,
        fit_width=0 if wide_compliance else 1,
    )

    # ---- Sheet 3: Evidence
    we = wb.create_sheet("Evidence")
    ev_headers = [
        "Model",
        "ID",
        "Section",
        "Attribute",
        "Value",
        "Unit",
        "Source",
        "Page",
        "Quote",
        "Options",
        "Review",
        "Why",
        "Recorded at",
    ]
    ev_widths = [24, 10, 18, 28, 18, 10, 22, 7, 52, 24, 14, 34, 20]
    style_header_row(we, 1, ev_headers, ev_widths)

    ev_row = 2
    for r in rows:
        seen_attrs: set[int] = set()
        for cell0 in req_order:
            c = by_prod.get(r.product_id, {}).get(cell0.target_key)
            if c is None or c.attribute_id is None or c.attribute_id in seen_attrs:
                continue
            seen_attrs.add(c.attribute_id)
            attr = attr_by_id.get(c.attribute_id)
            sv = specs_by_id.get(c.spec_value_id) if c.spec_value_id is not None else None
            if sv is not None:
                vals: list[object] = [
                    r.model,
                    c.display_id,
                    attr.section if attr else "",
                    c.attr_name,
                    sv.value_text,
                    attr.unit if attr else c.unit,
                    sv.source,
                    sv.page,
                    sv.quote,
                    sv.options,
                    legacy_review_label(sv.review),
                    sv.why,
                    sv.created_at,
                ]
            else:
                vals = [
                    r.model,
                    c.display_id,
                    attr.section if attr else "",
                    c.attr_name,
                    "Not stated",
                    attr.unit if attr else c.unit,
                    "",
                    None,
                    "",
                    "",
                    "",
                    "",
                    "",
                ]
            for col_idx, val in enumerate(vals, start=1):
                set_cell_value(we, ev_row, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)
            ev_row += 1

    we.freeze_panes = "A2"
    we.auto_filter.ref = f"A1:{get_column_letter(len(ev_headers))}{max(ev_row - 1, 1)}"
    apply_print_setup(we, header_rows="1:1")

    # ---- Sheet 4: Changes
    wch = wb.create_sheet("Changes")
    ch_headers = ["Change ID", "Timestamp", "Who", "Entity", "Entity ID", "Field", "Old", "New", "Why"]
    ch_widths = [10, 20, 14, 14, 10, 26, 26, 26, 36]
    style_header_row(wch, 1, ch_headers, ch_widths)

    if changes:
        for idx, ch in enumerate(changes, start=2):
            vals = [ch.id, ch.at, ch.who, ch.entity, ch.entity_id, ch.field, ch.old, ch.new, ch.why]
            for col_idx, val in enumerate(vals, start=1):
                set_cell_value(wch, idx, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)
        wch.auto_filter.ref = f"A1:{get_column_letter(len(ch_headers))}{len(changes) + 1}"
    else:
        set_cell_value(wch, 2, 1, "No recorded changes for this project yet.", font=Font(italic=True))
    wch.freeze_panes = "A2"
    apply_print_setup(wch, header_rows="1:1")

    return save_workbook(wb, out)
