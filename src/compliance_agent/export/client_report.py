"""Values-only client compliance report builder (D48).

# ported from legacy report_cmd.py
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from compliance_agent.domain import (
    Category,
    Project,
    RankBaseline,
    RankCellResult,
    RankRow,
    RankRun,
    parse_rank_baseline,
)
from compliance_agent.export.xlsx_style import (
    BOX_BORDER,
    OUTCOME_FILLS,
    apply_print_setup,
    fill_hex,
    requirement_text,
    save_workbook,
    set_cell_value,
    status_fill_hex,
    style_header_row,
)
from compliance_agent.scoring.order import ORDER_TEXT
from compliance_agent.scoring.rules import DEFAULT_SCORES, DEFAULT_WEIGHTS, excel_value, is_num
from compliance_agent.ui import UserError


def client_safe_reason(cell: RankCellResult) -> str:
    """Return a client-facing reason string with internal reviewer notes stripped (D48)."""
    if cell.overridden:
        return f"Confirmed by reviewer: {cell.outcome}"
    return cell.reason


def _score_lookup(mapping: Mapping[str, float], key: str) -> float | None:
    target = key.casefold()
    for k, v in mapping.items():
        if k.casefold() == target:
            return float(v)
    return None


def _display_spec_value(text: str) -> object:
    clean = (text or "").strip()
    if not clean:
        return "Not stated"
    parsed = excel_value(clean)
    if is_num(parsed) and clean.replace(",", "").replace(".", "", 1).lstrip("+-").isdigit():
        return parsed
    return clean


def build_client_report(
    *,
    project: Project,
    category: Category,
    rank_run: RankRun,
    rows: Sequence[RankRow],
    cells: Sequence[RankCellResult],
    attr_sections: Mapping[int, str],
    req_wordings: Mapping[int, str],
    out: Path,
    baseline: RankBaseline | None = None,
    compared_count: int | None = None,
) -> Path:
    """Build the client-facing values-only report (Summary, Compliance, How it was evaluated)."""
    if not rows:
        raise UserError("No ranked products to include in the client report.")

    effective_baseline = baseline if baseline is not None else parse_rank_baseline(rank_run.settings_json)

    try:
        settings = json.loads(rank_run.settings_json or "{}")
    except ValueError:
        settings = {}
    scores = dict(DEFAULT_SCORES)
    if isinstance(settings, dict) and isinstance(settings.get("scores"), dict):
        scores.update({str(k): float(v) for k, v in settings["scores"].items()})
    weights = dict(DEFAULT_WEIGHTS)
    if isinstance(settings, dict) and isinstance(settings.get("weights"), dict):
        weights.update({str(k): float(v) for k, v in settings["weights"].items()})
    provisional_ids: set[int] = (
        {int(pid) for pid in settings.get("provisional_product_ids", [])}
        if isinstance(settings, dict) and isinstance(settings.get("provisional_product_ids"), list)
        else set()
    )

    # Group cells by product_id -> target_key while preserving requirement sort order.
    by_prod: dict[int, dict[str, RankCellResult]] = {}
    for cell in cells:
        by_prod.setdefault(cell.product_id, {})[cell.target_key] = cell

    first_cells = sorted(
        by_prod.get(rows[0].product_id, {}).values(),
        key=lambda c: (c.sort_order, c.target_key),
    )
    req_order = [c for c in first_cells]
    asked_rows = [
        c for c in req_order if (c.req_value_text or "").strip() != "" or c.req_num is not None
    ]
    mand_count = sum(1 for c in asked_rows if c.req_priority.casefold() == "mandatory")

    wb = Workbook()

    # ---- Summary
    ws = wb.active
    ws.title = "Summary"
    set_cell_value(ws, 1, 1, f"Product compliance – {project.name}", font=Font(bold=True, size=15))

    total_compared = compared_count if compared_count is not None else len(rows)
    compared_text = f"{total_compared} compared ({len(rows)} listed)"
    if project.source == "product":
        requested_name = (
            effective_baseline.model
            if effective_baseline is not None
            else (project.document_name or "–")
        )
        info = [
            ("Requested product", requested_name),
            ("Comparison basis", "Closest matches from the catalogue"),
            ("Prepared by", project.prepared_by or "–"),
            ("Date", dt.date.today().isoformat()),
            ("Products compared", compared_text),
            ("Requirements", f"{len(asked_rows)} ({mand_count} mandatory)"),
        ]
    else:
        doc_label = (
            "Typed requirements"
            if project.source == "typed"
            else (project.document_name or "–")
        )
        info = [
            ("Client document", doc_label),
            ("Prepared by", project.prepared_by or "–"),
            ("Date", dt.date.today().isoformat()),
            ("Products compared", compared_text),
            ("Requirements", f"{len(asked_rows)} ({mand_count} mandatory)"),
        ]
    for idx, (label, val) in enumerate(info, start=3):
        set_cell_value(ws, idx, 1, label, font=Font(bold=True))
        set_cell_value(ws, idx, 2, val if val not in (None, "") else "–")

    top = 3 + len(info) + 1
    style_header_row(
        ws,
        top,
        [
            "Rank",
            "Model",
            "Brand",
            "Score",
            "Status",
            "Mandatory requirements missed",
            "To confirm with the supplier (not stated in the datasheet)",
        ],
        [6, 26, 14, 9, 34, 56, 66],
    )

    any_provisional = False
    for idx, r in enumerate(rows, start=1):
        row_num = top + idx
        prod_cells = [
            by_prod.get(r.product_id, {}).get(c.target_key)
            for c in req_order
        ]
        mand_fail_items = [
            f"{c.display_id} {c.attr_name}"
            for c in prod_cells
            if c is not None and c.req_priority.casefold() == "mandatory" and c.outcome == "FAILS"
        ]
        ns_items = [
            f"{c.display_id} {c.attr_name}"
            + (" (mandatory)" if c.req_priority.casefold() == "mandatory" else "")
            for c in prod_cells
            if c is not None and c.outcome == "NOT STATED"
        ]
        missed = "; ".join(mand_fail_items) if mand_fail_items else "None"
        missed_text = f"{r.mand_fails}: {missed}" if r.mand_fails else "None"
        ns_text = "; ".join(ns_items) or "None"

        vals: list[object] = [
            r.rank,
            r.model,
            r.brand,
            r.score,
            r.status,
            missed_text,
            ns_text,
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
            num_fmt = ('0.0%"*"' if is_prov else "0.0%") if col_idx == 4 else None
            set_cell_value(
                ws,
                row_num,
                col_idx,
                val,
                wrap=True,
                vertical="top",
                border=BOX_BORDER,
                fill=cell_fill,
                number_format=num_fmt,
            )

    note_row = top + len(rows) + 2
    set_cell_value(
        ws,
        note_row,
        1,
        'Status, score and the rules behind them: see the sheet "How it was evaluated". '
        'Per-requirement results: sheet "Compliance".',
        font=Font(italic=True, color="595959"),
    )
    if any_provisional:
        set_cell_value(
            ws,
            note_row + 1,
            1,
            "* Provisional score: every compared requirement was REVIEW, so REVIEW rows were scored as "
            "NOT STATED as a placeholder until decided.",
            font=Font(italic=True, color="595959"),
        )
    ws.freeze_panes = f"A{top + 1}"
    apply_print_setup(ws, header_rows=f"{top}:{top}")

    # ---- Compliance
    wc = wb.create_sheet("Compliance")
    labels = ["ID", "Section", "Requirement", "Priority", "Client requirement", "Required"]
    widths = [9, 18, 30, 11, 44, 16]
    for r in rows:
        labels += [f"{r.model}\nvalue", "result", "reason"]
        widths += [16, 12, 34]
    style_header_row(wc, 1, labels, widths, height=42)

    any_override = False
    for row_idx, cell0 in enumerate(req_order, start=2):
        section = attr_sections.get(cell0.attribute_id, "") if cell0.attribute_id else ""
        wording = req_wordings.get(cell0.requirement_id, "") if cell0.requirement_id is not None else ""
        if not wording and cell0.req_source == "Reference":
            wording = "(Requested product)" if project.source == "product" else "(Reference model)"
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
        base_vals = [
            cell0.display_id,
            section,
            cell0.attr_name,
            cell0.req_priority,
            wording,
            req_text,
        ]
        for col_idx, val in enumerate(base_vals, start=1):
            set_cell_value(wc, row_idx, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)

        for prod_idx, r in enumerate(rows):
            c = by_prod.get(r.product_id, {}).get(cell0.target_key)
            base_col = 7 + 3 * prod_idx
            if c is None:
                for offset in range(3):
                    set_cell_value(
                        wc, row_idx, base_col + offset, "", wrap=True, vertical="top", border=BOX_BORDER
                    )
                continue
            any_override = any_override or c.overridden
            val_disp = _display_spec_value(c.spec_value_text)
            res_disp = c.outcome + (" *" if c.overridden else "")
            reason_disp = client_safe_reason(c)
            res_hex = OUTCOME_FILLS.get(c.outcome)

            set_cell_value(wc, row_idx, base_col, val_disp, wrap=True, vertical="top", border=BOX_BORDER)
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
            set_cell_value(wc, row_idx, base_col + 2, reason_disp, wrap=True, vertical="top", border=BOX_BORDER)

    if any_override:
        set_cell_value(
            wc,
            len(req_order) + 3,
            1,
            "* result confirmed by a reviewer after checking (e.g. a MANUAL comparison).",
            font=Font(italic=True),
        )
    wc.freeze_panes = "G2"
    wc.auto_filter.ref = f"A1:{get_column_letter(len(labels))}{max(len(req_order) + 1, 1)}"
    wide_compliance = len(rows) > 6
    apply_print_setup(
        wc,
        header_rows="1:1",
        repeat_cols="A:F" if wide_compliance else None,
        fit_width=0 if wide_compliance else 1,
    )

    # ---- How it was evaluated
    we = wb.create_sheet("How it was evaluated")
    we.column_dimensions["A"].width = 26
    we.column_dimensions["B"].width = 100
    req_eval_desc = (
        "Taken from the requested product's stated datasheet specifications, one row per attribute, "
        "each with its Library or adjusted priority (Mandatory, Important or Optional)."
        if project.source == "product"
        else (
            "Taken from the client's document, one row per requirement, each with a priority "
            "(Mandatory, Important or Optional) as the document gives it."
        )
    )
    lines: list[tuple[str, str | None]] = [
        ("How it was evaluated", None),
        (
            "Requirements",
            req_eval_desc,
        ),
        (
            "Product values",
            "From the manufacturers' datasheets. A value the datasheet does not give is shown as "
            '"Not stated" – it is never assumed. Configurable products are compared at the best '
            "configuration offered.",
        ),
        ("Results", None),
        ("MEETS", "The product meets the requirement exactly."),
        ("EXCEEDS", "The product is better than required (higher for a minimum, lower for a maximum, a wider range)."),
        ("EQUIVALENT", "A reviewer judged the product functionally equivalent to the requirement."),
        ("FAILS", "The product does not meet the requirement."),
        ("NOT STATED", "The datasheet does not give this value – to confirm with the supplier."),
        ("CLARIFY", "A reviewer needs more information from the supplier."),
        ("REVIEW", "Could not be compared automatically (e.g. a model or text requirement) and has not been decided yet."),
        ("N/A", "Not applicable to this product."),
        ("Score", None),
    ]
    for res_name in ("MEETS", "EXCEEDS", "EQUIVALENT", "NOT STATED", "CLARIFY", "FAILS", "N/A"):
        val = _score_lookup(scores, res_name)
        if val is not None:
            lines.append((f"  {res_name}", f"counts {val:g} of a full point"))
    for pri in ("Mandatory", "Important", "Optional"):
        val = _score_lookup(weights, pri)
        if val is not None:
            lines.append((f"  {pri}", f"weight {val:g}"))
    order_desc = ORDER_TEXT.get(rank_run.rank_order, rank_run.rank_order)
    lines += [
        (
            "  Score =",
            "the sum of (result points × priority weight) over every compared requirement, divided by the "
            "sum of the weights. REVIEW and N/A rows are not counted.",
        ),
        (
            "  Provisional (*)",
            "when every compared requirement for a product is REVIEW, REVIEW rows are scored as NOT STATED "
            "as a placeholder until decided.",
        ),
        ("Status", None),
        ("FULLY COMPLIANT", "Meets every Mandatory requirement, and every one is stated in the datasheet."),
        (
            "COMPLIANT – n TO CONFIRM",
            "Meets every Mandatory requirement the datasheet states; n are not stated and need "
            "the supplier's confirmation.",
        ),
        (
            "BEST AVAILABLE – MISSES n",
            "Misses n Mandatory requirements, and none of the products compared misses fewer.",
        ),
        ("PARTIAL – MISSES n", "Misses n Mandatory requirements; another product compared misses fewer."),
        ("REVIEW n ROWS", "n results still need a decision before the status is final."),
        (
            "NO DATA",
            "The datasheet states none of the scored requirements – confirm specs or remove the product.",
        ),
        (
            "UNREVIEWED SPECS (n)",
            "n datasheet values on this product have not been checked by a person yet "
            "(review them on Review → Product specs before sending the final report).",
        ),
        ("Ranking", order_desc[0].upper() + order_desc[1:] + "."),
        ("Prepared", f"{dt.date.today().isoformat()} ({category.label})."),
    ]

    for row_idx, (label, body) in enumerate(lines, start=1):
        label_fill = None
        stripped = label.strip()
        if stripped in OUTCOME_FILLS:
            label_fill = fill_hex(OUTCOME_FILLS[stripped])
        else:
            st_hex = status_fill_hex(label)
            if st_hex:
                label_fill = fill_hex(st_hex)
        if body is None:
            set_cell_value(
                we,
                row_idx,
                1,
                label,
                font=Font(bold=True, size=13 if row_idx == 1 else 12),
                fill=label_fill,
            )
        else:
            set_cell_value(
                we,
                row_idx,
                1,
                label,
                font=Font(bold=not label.startswith("  ")),
                fill=label_fill,
            )
            set_cell_value(we, row_idx, 2, body, wrap=True, vertical="top")

    apply_print_setup(we, header_rows="1:1")
    return save_workbook(wb, out)
