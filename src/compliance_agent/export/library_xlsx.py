"""Read-only Library and full Catalogue Excel export builders."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from compliance_agent.domain import Attribute, Category, Datasheet, ProductSummary, SpecValue
from compliance_agent.export.xlsx_style import (
    BOX_BORDER,
    apply_print_setup,
    save_workbook,
    set_cell_value,
    style_header_row,
)
from compliance_agent.validate.specs import legacy_review_label


def _populate_library_sheet(ws: Worksheet, category: Category, attrs: Sequence[Attribute]) -> None:
    set_cell_value(ws, 1, 1, f"Attribute Library – {category.label}", font=Font(bold=True, size=14))
    meta = [
        ("Category", category.label),
        ("Slug", category.slug),
        ("ID prefix", category.id_prefix),
        ("Library version", category.library_version),
        ("Reviewed", "Yes" if category.is_reviewed else "No"),
        ("Exported", dt.date.today().isoformat()),
    ]
    for row_idx, (label, val) in enumerate(meta, start=3):
        set_cell_value(ws, row_idx, 1, label, font=Font(bold=True))
        set_cell_value(ws, row_idx, 2, val)

    top = 3 + len(meta) + 1
    headers = [
        "ID",
        "Section",
        "Attribute",
        "Unit",
        "Check",
        "Default priority",
        "Look for",
        "Keywords",
        "Exclude",
        "Mapping",
        "Status",
        "Added in",
        "Retired in",
        "Flag",
        "Suggested fix",
        "Fix state",
        "Evidence",
    ]
    widths = [10, 18, 28, 12, 10, 14, 38, 26, 20, 20, 10, 10, 10, 26, 26, 10, 30]
    style_header_row(ws, top, headers, widths)

    for offset, attr in enumerate(attrs, start=1):
        status = "Retired" if attr.retired_in is not None else "Active"
        vals: list[object] = [
            attr.attr_id,
            attr.section,
            attr.name,
            attr.unit,
            attr.check_type,
            attr.default_priority,
            attr.look_for,
            attr.keywords,
            attr.exclude,
            attr.mapping,
            status,
            attr.added_in,
            attr.retired_in,
            attr.flag,
            attr.suggested_fix,
            attr.fix_state,
            attr.evidence,
        ]
        for col_idx, val in enumerate(vals, start=1):
            set_cell_value(ws, top + offset, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)

    ws.freeze_panes = f"A{top + 1}"
    ws.auto_filter.ref = f"A{top}:{get_column_letter(len(headers))}{top + max(len(attrs), 1)}"
    apply_print_setup(ws, header_rows=f"{top}:{top}")


def build_library_workbook(
    *,
    category: Category,
    attrs: Sequence[Attribute],
    out: Path,
) -> Path:
    """Export a read-only Attribute Library workbook."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Library"
    _populate_library_sheet(ws, category, attrs)
    return save_workbook(wb, out)


def build_catalogue_workbook(
    *,
    category: Category,
    attrs: Sequence[Attribute],
    products: Sequence[ProductSummary],
    datasheets: Mapping[int, Datasheet],
    specs_by_product: Mapping[int, Sequence[SpecValue]],
    out: Path,
) -> Path:
    """Export the full product catalogue (Products, Product Specs, Specs Matrix, Library)."""
    wb = Workbook()
    attr_by_id = {a.id: a for a in attrs}

    # ---- Sheet 1: Products
    wp = wb.active
    wp.title = "Products"
    prod_headers = [
        "Model",
        "Brand",
        "Configuration",
        "Datasheet",
        "Pages",
        "Blank pages",
        "Total specs",
        "Stated",
        "Pending review",
        "Unreviewed",
        "Notes",
        "Added at",
        "Status",
    ]
    prod_widths = [26, 16, 28, 30, 8, 14, 12, 10, 14, 12, 34, 20, 16]
    style_header_row(wp, 1, prod_headers, prod_widths)

    for row_idx, summary in enumerate(products, start=2):
        prod = summary.product
        ds = datasheets.get(prod.current_datasheet_id) if prod.current_datasheet_id else None
        status_label = "Reference only" if prod.status == "reference_only" else "Stocked"
        vals: list[object] = [
            prod.model,
            prod.brand,
            prod.configuration,
            ds.file_name if ds is not None else "",
            ds.pages if ds is not None else None,
            ds.blank_pages if ds is not None else "",
            summary.total_specs,
            summary.stated_specs,
            summary.pending_specs,
            summary.unreviewed_specs,
            prod.notes,
            prod.created_at,
            status_label,
        ]
        for col_idx, val in enumerate(vals, start=1):
            set_cell_value(wp, row_idx, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)

    wp.freeze_panes = "A2"
    wp.auto_filter.ref = f"A1:{get_column_letter(len(prod_headers))}{max(len(products) + 1, 1)}"
    apply_print_setup(wp, header_rows="1:1")

    # ---- Sheet 2: Product Specs
    ws = wb.create_sheet("Product Specs")
    spec_headers = [
        "Model",
        "Brand",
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
        "Updated at",
    ]
    spec_widths = [24, 14, 10, 18, 28, 18, 10, 22, 7, 50, 24, 14, 34, 20]
    style_header_row(ws, 1, spec_headers, spec_widths)

    spec_row = 2
    for summary in products:
        prod = summary.product
        for sv in specs_by_product.get(prod.id, ()):
            attr = attr_by_id.get(sv.attribute_id)
            vals = [
                prod.model,
                prod.brand,
                sv.attr_id,
                attr.section if attr else "",
                attr.name if attr else sv.attr_id,
                sv.value_text,
                attr.unit if attr else "",
                sv.source,
                sv.page,
                sv.quote,
                sv.options,
                legacy_review_label(sv.review),
                sv.why,
                sv.created_at,
            ]
            for col_idx, val in enumerate(vals, start=1):
                set_cell_value(ws, spec_row, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)
            spec_row += 1

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(spec_headers))}{max(spec_row - 1, 1)}"
    apply_print_setup(ws, header_rows="1:1")

    # ---- Sheet 3: Specs Matrix
    wm = wb.create_sheet("Specs Matrix")
    mat_headers = ["ID", "Section", "Attribute", "Unit", "Check"] + [s.product.model for s in products]
    mat_widths = [10, 18, 28, 10, 10] + [20] * len(products)
    style_header_row(wm, 1, mat_headers, mat_widths)

    prod_spec_maps = {
        s.product.id: {sv.attribute_id: sv for sv in specs_by_product.get(s.product.id, ())}
        for s in products
    }
    for row_idx, attr in enumerate(attrs, start=2):
        base = [attr.attr_id, attr.section, attr.name, attr.unit, attr.check_type]
        for col_idx, val in enumerate(base, start=1):
            set_cell_value(wm, row_idx, col_idx, val, wrap=True, vertical="top", border=BOX_BORDER)
        for prod_idx, summary in enumerate(products):
            sv = prod_spec_maps.get(summary.product.id, {}).get(attr.id)
            val = sv.value_text if sv is not None and sv.value_text else "Not stated"
            set_cell_value(wm, row_idx, 6 + prod_idx, val, wrap=True, vertical="top", border=BOX_BORDER)

    wm.freeze_panes = "F2"
    wm.auto_filter.ref = f"A1:{get_column_letter(len(mat_headers))}{max(len(attrs) + 1, 1)}"
    wide_matrix = len(products) > 6
    apply_print_setup(
        wm,
        header_rows="1:1",
        repeat_cols="A:E" if wide_matrix else None,
        fit_width=0 if wide_matrix else 1,
    )

    # ---- Sheet 4: Library
    wl = wb.create_sheet("Library")
    _populate_library_sheet(wl, category, attrs)

    return save_workbook(wb, out)
