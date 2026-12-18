"""Values-only project requirements export builder (D59).

# ported from legacy project.export_requirements
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Sequence

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from compliance_agent.domain import Category, Project, Requirement
from compliance_agent.export.xlsx_style import (
    RULE_WORDS,
    SOFT_HEADER_FILL,
    apply_print_setup,
    save_workbook,
    set_cell_value,
    style_header_row,
)
from compliance_agent.scoring.score import EvalRequirement


def build_requirements_workbook(
    *,
    project: Project,
    category: Category,
    requirements: Sequence[Requirement],
    out: Path,
    effective_requirements: Sequence[EvalRequirement] | None = None,
    reference_model: str = "",
) -> Path:
    """Export a project's requirements as a plain values-only ``.xlsx`` workbook."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Requirements"
    set_cell_value(ws, 1, 1, "Client requirements", font=Font(bold=True, size=14))

    if project.source == "product":
        req_from = f"Requested product: {reference_model}" if reference_model else "Requested product"
    elif project.source == "typed":
        req_from = "typed by hand"
    elif project.source == "pdf" and project.document_name:
        req_from = f"{project.document_name}.pdf"
    else:
        req_from = project.document_name or project.source

    meta = [
        ("Project", project.name or project.document_name),
        ("Prepared by", project.prepared_by),
        ("Date", dt.date.today()),
        ("Category", category.label),
        ("Requirements from", req_from),
    ]
    for row_idx, (label, val) in enumerate(meta, start=3):
        set_cell_value(ws, row_idx, 1, label, font=Font(bold=True))
        ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=2)
        set_cell_value(
            ws,
            row_idx,
            3,
            val,
            horizontal="left",
            number_format="d mmm yyyy" if isinstance(val, dt.date) else None,
        )

    top = 3 + len(meta) + 1
    heads = ["No.", "ID", "Attribute", "Rule", "Requirement", "Up to", "Unit", "Priority", "Client wording", "Source"]
    widths = [5, 10, 34, 12, 13, 10, 10, 18, 60, 18]
    style_header_row(ws, top, heads, widths, fill=SOFT_HEADER_FILL, font_color="000000")

    wordings_by_req_id = {r.id: r.client_wording for r in requirements}
    row_count = 0
    if effective_requirements is not None:
        row_count = len(effective_requirements)
        for n, eff in enumerate(effective_requirements, start=1):
            rule = "" if eff.check_type == "NEW" else RULE_WORDS.get(eff.check_type.upper(), eff.check_type)
            val1: object = eff.num if eff.num is not None else (eff.value_text or None)
            val2: object = eff.num2
            wording = wordings_by_req_id.get(eff.requirement_id, "") if eff.requirement_id is not None else ""
            src_label = "Requested product" if eff.source == "Reference" else "Client"
            vals: list[object] = [
                n,
                eff.display_id,
                eff.attr_name,
                rule,
                val1,
                val2,
                eff.unit or None,
                eff.priority,
                wording,
                src_label,
            ]
            for col_idx, val in enumerate(vals, start=1):
                set_cell_value(
                    ws,
                    top + n,
                    col_idx,
                    None if val == "" else val,
                    wrap=col_idx in (3, 9),
                    vertical="top",
                )
    else:
        row_count = len(requirements)
        for n, req in enumerate(requirements, start=1):
            rule = "" if req.is_new else RULE_WORDS.get(req.check_type.upper(), req.check_type)
            val1 = req.num if req.num is not None else (req.value_text or None)
            val2 = req.num2
            vals = [
                n,
                req.display_id,
                req.attr_name,
                rule,
                val1,
                val2,
                req.unit or None,
                req.priority,
                req.client_wording,
                "Client",
            ]
            for col_idx, val in enumerate(vals, start=1):
                set_cell_value(
                    ws,
                    top + n,
                    col_idx,
                    None if val == "" else val,
                    wrap=col_idx in (3, 9),
                    vertical="top",
                )

    ws.freeze_panes = ws.cell(top + 1, 1)
    ws.auto_filter.ref = f"A{top}:{get_column_letter(len(heads))}{top + max(row_count, 1)}"
    apply_print_setup(ws, header_rows=f"{top}:{top}")
    return save_workbook(wb, out)
