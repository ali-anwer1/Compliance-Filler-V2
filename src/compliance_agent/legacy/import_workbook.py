"""Import v1 Excel master and client-copy workbooks into SQLite.

# ported from legacy workbook.py, rank_cmd.py, prompts.py, library_cmd.py, and project.py
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import openpyxl
from openpyxl.utils.cell import range_boundaries

from compliance_agent import db, ui
from compliance_agent.db import (
    repo_categories,
    repo_changes,
    repo_library,
    repo_products,
    repo_projects,
    repo_ranking,
    repo_requirements,
    repo_specs,
)
from compliance_agent.db.repo_requirements import RequirementInsert
from compliance_agent.domain import (
    ALLOWED_OVERRIDES,
    CHECK_TYPES,
    NUMERIC_CHECKS,
    PRIORITIES,
    PROJECT_SOURCES,
    RANK_ORDERS,
    Attribute,
    AttributeDraft,
)
from compliance_agent.paths import resolve_paths
from compliance_agent.scoring.order import MANDATORY_FIRST, SCORE_FIRST
from compliance_agent.scoring.rules import DEFAULT_SCORES, DEFAULT_WEIGHTS, is_num
from compliance_agent.services.categories import check_names, default_prefix
from compliance_agent.ui import UserError
from compliance_agent.validate.numbers import to_cell_value
from compliance_agent.validate.specs import ValidatedSpecRow, extract_page_number, parse_typed_spec

LIB_FIRST = 4
LIB_LAST = 153
COMP_FIRST = 15
NEW_FIRST = 166
NEW_LAST = 185
CI_FIRST = 9
CI_LAST = 208

# 10 product slots on v1 Compliance sheet: (value col, result col, override col).
PRODUCT_SLOTS: tuple[tuple[str, str, str], ...] = (
    ("J", "K", "L"),
    ("M", "N", "O"),
    ("P", "Q", "R"),
    ("S", "T", "U"),
    ("V", "W", "X"),
    ("Y", "Z", "AA"),
    ("AH", "AI", "AJ"),
    ("AK", "AL", "AM"),
    ("AN", "AO", "AP"),
    ("AQ", "AR", "AS"),
)

REVIEW_MAP: dict[str, str] = {
    "ok": "ok",
    "auto": "auto",
    "auto (config)": "auto_config",
    "pending": "pending",
    "": "pending",
}

FIX_STATE_MAP: dict[str, str] = {
    "yes": "apply",
    "apply": "apply",
    "keep": "keep",
    "": "",
}

_PREFIX_FROM_ID_RE = re.compile(r"^([A-Za-z]{2,3})-")


@dataclass(frozen=True)
class LegacyProduct:
    """One product row parsed from ``tblProducts`` in a v1 master."""

    model: str
    brand: str
    configuration: str
    datasheet: str
    date_checked: str
    notes: str


@dataclass(frozen=True)
class LegacySpec:
    """One spec row parsed from ``tblSpecs`` in a v1 master."""

    model: str
    attr_id: str
    raw_value: object
    source: str
    review: str
    why: str
    quote: str


@dataclass(frozen=True)
class LegacyMasterData:
    """All data extracted from a v1 category master workbook."""

    path: Path
    label: str
    slug: str
    id_prefix: str
    reviewed: bool
    attributes: tuple[AttributeDraft, ...]
    products: tuple[LegacyProduct, ...]
    specs: tuple[LegacySpec, ...]
    category_scores: dict[str, float]
    category_weights: dict[str, float]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class LegacyRequirement:
    """One client requirement row parsed from ``Client Input`` ``A9:G208``."""

    raw_id: str
    value: object
    value2: object
    priority: str
    client_wording: str
    confidence: str
    check_note: str
    checked_at: str | None


@dataclass(frozen=True)
class LegacyOverride:
    """One reviewer override cell parsed from ``Compliance``."""

    model: str
    raw_id: str
    result: str


@dataclass(frozen=True)
class LegacyClientCopyData:
    """All project, requirement, override, and settings data from one v1 client copy."""

    path: Path
    project_name: str
    document_name: str
    source: str
    received: str
    prepared_by: str
    reference_model: str
    reference_note: str
    rank_order: str
    top_n: int
    picked_models: tuple[str, ...]
    unticked_models: tuple[str, ...] | None
    requirements: tuple[LegacyRequirement, ...]
    overrides: tuple[LegacyOverride, ...]
    scores: dict[str, float]
    weights: dict[str, float]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class LegacyImportPlan:
    """Validated pre-import plan shown for confirmation before writing SQLite."""

    master: LegacyMasterData
    client_copies: tuple[LegacyClientCopyData, ...]
    into_existing: bool


@dataclass(frozen=True)
class LegacyImportResult:
    """Typed summary returned by ``import_legacy_workbooks``."""

    committed: bool
    category_slug: str
    category_created: bool
    attributes_imported: int
    products_imported: int
    specs_imported: int
    projects_imported: int
    requirements_imported: int
    overrides_imported: int
    warnings: tuple[str, ...] = ()


def _t(v: object) -> str:
    return "" if v is None else str(v).strip()


def _format_date(v: object) -> str:
    if isinstance(v, dt.datetime):
        return v.date().isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    return _t(v)


def _open_v1_workbook(path: Path) -> openpyxl.Workbook:
    if not path.is_file():
        raise UserError(f"Workbook not found: {path}")
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        raise UserError(f"{path.name} is not an .xlsx workbook.")
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Data Validation extension is not supported")
            warnings.filterwarnings("ignore", message="Conditional Formatting extension is not supported")
            return openpyxl.load_workbook(path, data_only=False)
    except Exception as exc:
        raise UserError(f"Could not open {path.name}: {exc}") from exc


def _read_excel_table(wb: openpyxl.Workbook, table_name: str) -> list[dict[str, object]]:
    """Read rows from a named Excel table using ``data_only=False``, skipping blank rows."""
    for ws in wb.worksheets:
        if table_name in ws.tables:
            tbl = ws.tables[table_name]
            min_col, hdr_row, max_col, max_row = range_boundaries(tbl.ref)
            headers = [_t(ws.cell(hdr_row, c).value) for c in range(min_col, max_col + 1)]
            out: list[dict[str, object]] = []
            for r in range(hdr_row + 1, max_row + 1):
                row_map: dict[str, object] = {}
                has_data = False
                for idx, header in enumerate(headers):
                    if not header:
                        continue
                    val = ws.cell(r, min_col + idx).value
                    if isinstance(val, str) and val.startswith("="):
                        val = None
                    if _t(val) != "":
                        has_data = True
                    row_map[header.casefold()] = val
                if has_data:
                    out.append(row_map)
            return out
    raise UserError(f"Table {table_name!r} was not found in the workbook.")


def _read_settings(wb: openpyxl.Workbook) -> tuple[dict[str, float], dict[str, float], str]:
    """Read ``Settings`` B5:B10 (scores), B18:B20 (weights), and B33 (rank order)."""
    scores: dict[str, float] = {}
    weights: dict[str, float] = {}
    rank_order = MANDATORY_FIRST
    if "Settings" not in wb.sheetnames:
        return scores, weights, rank_order

    ws = wb["Settings"]
    score_keys = {k.casefold(): k for k in DEFAULT_SCORES}
    weight_keys = {k.casefold(): k for k in DEFAULT_WEIGHTS}

    for r in range(5, 11):
        label = _t(ws.cell(r, 1).value).casefold()
        raw = ws.cell(r, 2).value
        if label in score_keys and is_num(raw):
            scores[score_keys[label]] = float(raw)

    for r in range(18, 21):
        label = _t(ws.cell(r, 1).value).casefold()
        raw = ws.cell(r, 2).value
        if label in weight_keys and is_num(raw):
            weights[weight_keys[label]] = float(raw)

    order_raw = _t(ws["B33"].value)
    if order_raw.casefold() == SCORE_FIRST.casefold():
        rank_order = SCORE_FIRST
    elif order_raw.casefold() == MANDATORY_FIRST.casefold():
        rank_order = MANDATORY_FIRST
    return scores, weights, rank_order


def _infer_slug(label: str, path: Path) -> str:
    raw = re.sub(r"[^a-z0-9]+", "-", (label or "").casefold()).strip("-")[:31]
    if len(raw) >= 2:
        return raw
    stem = re.sub(r"[^a-z0-9]+", "-", path.stem.casefold()).strip("-")[:31]
    return stem or "imported"


def _infer_prefix(attrs: Sequence[AttributeDraft], slug: str) -> str:
    for attr in attrs:
        m = _PREFIX_FROM_ID_RE.match(attr.attr_id)
        if m:
            return m.group(1).upper()
    return default_prefix(slug)


def parse_master_workbook(
    path: Path,
    *,
    slug: str | None = None,
    prefix: str | None = None,
) -> LegacyMasterData:
    """Parse a v1 category master ``.xlsx`` workbook without modifying it."""
    path = Path(path)
    wb = _open_v1_workbook(path)
    try:
        missing_sheets = [s for s in ("Library", "Products", "Product Specs") if s not in wb.sheetnames]
        if missing_sheets:
            raise UserError(
                f"{path.name} is missing sheet(s): {', '.join(missing_sheets)}."
            )

        lib = wb["Library"]
        label = _t(lib["B1"].value)
        if not label:
            raise UserError(f"{path.name}: Library!B1 (category name) is empty.")
        reviewed = _t(lib["E1"].value).casefold() == "yes"

        warn_list: list[str] = []
        attrs: list[AttributeDraft] = []
        seen_attr_ids: set[str] = set()

        for r in range(LIB_FIRST, LIB_LAST + 1):
            raw_id = _t(lib.cell(r, 1).value).upper()
            if not raw_id:
                continue
            if raw_id in seen_attr_ids:
                warn_list.append(f"{path.name} Library row {r}: duplicate attribute ID {raw_id!r} skipped.")
                continue
            check = _t(lib.cell(r, 5).value).upper()
            if check not in CHECK_TYPES:
                warn_list.append(
                    f"{path.name} Library row {r} ({raw_id}): invalid check type {check!r} skipped."
                )
                continue
            prio = _t(lib.cell(r, 6).value).capitalize()
            if prio not in PRIORITIES:
                if prio:
                    warn_list.append(
                        f"{path.name} Library row {r} ({raw_id}): priority {prio!r} defaulted to 'Important'."
                    )
                prio = "Important"

            raw_fix_state = _t(lib.cell(r, 14).value).casefold()
            fix_state = FIX_STATE_MAP.get(raw_fix_state, "")
            if raw_fix_state and raw_fix_state not in FIX_STATE_MAP:
                warn_list.append(
                    f"{path.name} Library row {r} ({raw_id}): unknown Apply? state {_t(lib.cell(r, 14).value)!r} cleared."
                )

            seen_attr_ids.add(raw_id)
            attrs.append(
                AttributeDraft(
                    attr_id=raw_id,
                    section=_t(lib.cell(r, 2).value),
                    name=_t(lib.cell(r, 3).value) or raw_id,
                    unit=_t(lib.cell(r, 4).value),
                    check_type=check,
                    default_priority=prio,
                    look_for=_t(lib.cell(r, 7).value),
                    keywords=_t(lib.cell(r, 8).value),
                    exclude=_t(lib.cell(r, 9).value),
                    mapping=_t(lib.cell(r, 10).value),
                    sort_order=(len(attrs) + 1) * 10,
                    flag=_t(lib.cell(r, 11).value),
                    evidence=_t(lib.cell(r, 12).value),
                    suggested_fix=_t(lib.cell(r, 13).value),
                    fix_state=fix_state,
                )
            )

        if not attrs:
            raise UserError(f"{path.name}: Library has no valid attribute rows in A4:A153.")

        final_slug = (slug or _infer_slug(label, path)).strip().lower()
        final_prefix = (prefix or _infer_prefix(attrs, final_slug)).strip().upper()

        prod_rows = _read_excel_table(wb, "tblProducts")
        products: list[LegacyProduct] = []
        seen_models: set[str] = set()
        for row in prod_rows:
            model = _t(row.get("model"))
            if not model:
                continue
            key = model.casefold()
            if key in seen_models:
                warn_list.append(f"{path.name} Products: duplicate model {model!r} skipped.")
                continue
            seen_models.add(key)
            datasheet = _t(row.get("datasheet"))
            notes = _t(row.get("notes"))
            if datasheet and datasheet.casefold() not in notes.casefold():
                notes = f"{notes} | Legacy datasheet: {datasheet}" if notes else f"Legacy datasheet: {datasheet}"
            products.append(
                LegacyProduct(
                    model=model,
                    brand=_t(row.get("brand")),
                    configuration=_t(row.get("configuration")),
                    datasheet=datasheet,
                    date_checked=_format_date(row.get("date checked")),
                    notes=notes,
                )
            )

        spec_rows = _read_excel_table(wb, "tblSpecs")
        specs: list[LegacySpec] = []
        seen_specs: set[tuple[str, str]] = set()
        dup_specs = 0
        orphan_specs = 0
        for row in spec_rows:
            model = _t(row.get("model"))
            attr_id = _t(row.get("id")).upper()
            if not model or not attr_id:
                continue
            if model.casefold() not in seen_models or attr_id not in seen_attr_ids:
                orphan_specs += 1
                continue
            pair = (model.casefold(), attr_id)
            if pair in seen_specs:
                dup_specs += 1
                continue
            seen_specs.add(pair)

            raw_rev = _t(row.get("review")).casefold()
            review = REVIEW_MAP.get(raw_rev)
            if review is None:
                warn_list.append(
                    f"{path.name} Product Specs ({model} {attr_id}): unknown review {_t(row.get('review'))!r} set to Pending."
                )
                review = "pending"

            specs.append(
                LegacySpec(
                    model=model,
                    attr_id=attr_id,
                    raw_value=row.get("value"),
                    source=_t(row.get("source")),
                    review=review,
                    why=_t(row.get("why it needs checking")),
                    quote=_t(row.get("quote")),
                )
            )

        if dup_specs:
            warn_list.append(
                f"{path.name} Product Specs: {dup_specs} duplicate row(s) skipped (first row kept, matching v1)."
            )
        if orphan_specs:
            warn_list.append(
                f"{path.name} Product Specs: {orphan_specs} row(s) skipped because model or ID was not in Products/Library."
            )

        raw_scores, raw_weights, _order = _read_settings(wb)
        cat_scores = {
            k: v for k, v in raw_scores.items() if abs(v - DEFAULT_SCORES.get(k, v)) > 1e-12
        }
        cat_weights = {
            k: v for k, v in raw_weights.items() if abs(v - DEFAULT_WEIGHTS.get(k, v)) > 1e-12
        }

        return LegacyMasterData(
            path=path,
            label=label,
            slug=final_slug,
            id_prefix=final_prefix,
            reviewed=reviewed,
            attributes=tuple(attrs),
            products=tuple(products),
            specs=tuple(specs),
            category_scores=cat_scores,
            category_weights=cat_weights,
            warnings=tuple(warn_list),
        )
    finally:
        wb.close()


def _read_sibling_project_json(copy_path: Path) -> dict:
    pj = copy_path.parent / "project.json"
    if not pj.is_file():
        return {}
    try:
        data = json.loads(pj.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_client_copy_workbook(path: Path) -> LegacyClientCopyData:
    """Parse a v1 client-copy ``.xlsx`` workbook (and optional sibling ``project.json``)."""
    path = Path(path)
    wb = _open_v1_workbook(path)
    try:
        missing_sheets = [s for s in ("Client Input", "Compliance", "Library") if s not in wb.sheetnames]
        if missing_sheets:
            raise UserError(
                f"{path.name} is missing sheet(s): {', '.join(missing_sheets)}."
            )

        warn_list: list[str] = []
        pj = _read_sibling_project_json(path)

        ci = wb["Client Input"]
        client_label = _t(ci["B2"].value)
        project_cell = _t(ci["B3"].value)
        doc_cell = _t(ci["B4"].value)
        received = _format_date(ci["B5"].value)
        prepared_by = _t(ci["B6"].value) or _t(pj.get("prepared_by"))
        reference_model = _t(ci["B7"].value)
        reference_note = _t(ci["D7"].value)

        pj_source = _t(pj.get("source")).lower()
        if pj_source in PROJECT_SOURCES:
            source = pj_source
        elif doc_cell.casefold() == "(typed requirements)":
            source = "typed"
        else:
            source = "pdf"

        if source == "typed":
            document_name = ""
        else:
            document_name = _t(pj.get("document")) or doc_cell or path.stem
            if document_name.casefold().endswith(".pdf"):
                document_name = document_name[:-4]

        project_name = (
            project_cell
            or _t(pj.get("name"))
            or (doc_cell if doc_cell and doc_cell.casefold() != "(typed requirements)" else "")
            or client_label
            or path.stem
        )

        # Client Input A9:G208 (first row wins, matching v1 MATCH)
        requirements: list[LegacyRequirement] = []
        seen_req_ids: set[str] = set()
        dup_reqs = 0
        for r in range(CI_FIRST, CI_LAST + 1):
            raw_id = _t(ci.cell(r, 1).value).upper()
            if not raw_id:
                continue
            if raw_id in seen_req_ids:
                dup_reqs += 1
                continue
            seen_req_ids.add(raw_id)

            raw_prio = _t(ci.cell(r, 4).value).capitalize()
            priority = raw_prio if raw_prio in PRIORITIES else ""
            check_note = _t(ci.cell(r, 7).value)
            checked_at = (
                dt.date.today().isoformat()
                if check_note.startswith("Checked by hand")
                else None
            )
            requirements.append(
                LegacyRequirement(
                    raw_id=raw_id,
                    value=ci.cell(r, 2).value,
                    value2=ci.cell(r, 3).value,
                    priority=priority,
                    client_wording=_t(ci.cell(r, 5).value),
                    confidence=_t(ci.cell(r, 6).value) or "High",
                    check_note=check_note,
                    checked_at=checked_at,
                )
            )
        if dup_reqs:
            warn_list.append(
                f"{path.name} Client Input: {dup_reqs} duplicate ID row(s) skipped (first row kept)."
            )

        # Build Compliance row -> attribute ID map from this copy's own Library sheet
        # without relying on Excel-cached formula values in Compliance!A15:A185.
        lib = wb["Library"]
        co = wb["Compliance"]
        row_to_id: dict[int, str] = {}
        for lib_row in range(LIB_FIRST, LIB_LAST + 1):
            comp_row = COMP_FIRST + lib_row - LIB_FIRST
            rid = _t(lib.cell(lib_row, 1).value).upper()
            if rid:
                row_to_id[comp_row] = rid
            else:
                lit = co.cell(comp_row, 1).value
                if isinstance(lit, str) and not lit.startswith("=") and lit.strip():
                    row_to_id[comp_row] = lit.strip().upper()
        for comp_row in range(NEW_FIRST, NEW_LAST + 1):
            row_to_id[comp_row] = f"NEW-{comp_row - NEW_FIRST + 1:02d}"

        picked_models: list[str] = []
        overrides: list[LegacyOverride] = []
        bad_overrides = 0
        for val_col, _res_col, ov_col in PRODUCT_SLOTS:
            model = _t(co[f"{val_col}3"].value)
            if not model or model.startswith("="):
                continue
            picked_models.append(model)
            for comp_row in range(COMP_FIRST, NEW_LAST + 1):
                if comp_row == NEW_FIRST - 1:
                    continue
                raw_ov = co[f"{ov_col}{comp_row}"].value
                if raw_ov is None:
                    continue
                if isinstance(raw_ov, str) and raw_ov.startswith("="):
                    continue
                ov_text = _t(raw_ov).upper()
                if not ov_text:
                    continue
                target_id = row_to_id.get(comp_row)
                if not target_id or ov_text not in ALLOWED_OVERRIDES:
                    bad_overrides += 1
                    continue
                overrides.append(LegacyOverride(model=model, raw_id=target_id, result=ov_text))

        if bad_overrides:
            warn_list.append(
                f"{path.name} Compliance: {bad_overrides} unmapped or invalid override cell(s) skipped."
            )

        top_n = max(2, min(10, len(picked_models))) if picked_models else 5
        raw_unticked = pj.get("unticked")
        unticked_models: tuple[str, ...] | None = (
            tuple(str(m).strip() for m in raw_unticked if str(m).strip())
            if isinstance(raw_unticked, list)
            else None
        )

        scores, weights, rank_order = _read_settings(wb)

        return LegacyClientCopyData(
            path=path,
            project_name=project_name,
            document_name=document_name,
            source=source,
            received=received,
            prepared_by=prepared_by,
            reference_model=reference_model,
            reference_note=reference_note,
            rank_order=rank_order,
            top_n=top_n,
            picked_models=tuple(picked_models),
            unticked_models=unticked_models,
            requirements=tuple(requirements),
            overrides=tuple(overrides),
            scores=scores,
            weights=weights,
            warnings=tuple(warn_list),
        )
    finally:
        wb.close()


def _coerce_req_val(v: object, check_type: str) -> object:
    if v is None or isinstance(v, (int, float, bool)):
        return v
    text = _t(v)
    if not text:
        return None
    if check_type in NUMERIC_CHECKS:
        return to_cell_value(text)
    return text


def _spec_to_validated_row(spec: LegacySpec, attr: Attribute) -> ValidatedSpecRow:
    raw = spec.raw_value
    if raw is None or _t(raw) == "":
        text = "Not stated"
    elif isinstance(raw, float) and raw.is_integer():
        text = str(int(raw))
    else:
        text = _t(raw)

    if text.casefold() == "not stated":
        cell: int | float | str = "Not stated"
    else:
        cell = to_cell_value(text)

    stated, num, num2, yes_no, display_text = parse_typed_spec(cell, attr.check_type)
    page = extract_page_number(spec.source, None)
    return ValidatedSpecRow(
        model=spec.model,
        attr_id=attr.attr_id,
        value=cell,
        value_text=display_text,
        num=num,
        num2=num2,
        yes_no=yes_no,
        stated=stated,
        source=spec.source,
        page=page,
        quote=spec.quote,
        options="",
        review=spec.review,
        reasons=[spec.why] if spec.why else [],
    )


def _format_summary(plan: LegacyImportPlan, target_slug: str, target_prefix: str) -> str:
    m = plan.master
    lines = ["Legacy import summary:"]
    if plan.into_existing:
        lines.append(f"  Target category: {target_slug} (existing – master Library/Products skipped)")
    else:
        flagged = sum(1 for a in m.attributes if a.flag)
        pending_specs = sum(1 for s in m.specs if s.review == "pending")
        lines.extend(
            [
                f"  Category:  {m.label} (slug: {target_slug}, prefix: {target_prefix}, "
                f"Library reviewed: {'Yes' if m.reviewed else 'No'})",
                f"  Library:   {len(m.attributes)} attribute(s)"
                + (f" ({flagged} flagged)" if flagged else ""),
                f"  Products:  {len(m.products)} product(s), {len(m.specs)} spec row(s)"
                + (f" ({pending_specs} pending review)" if pending_specs else ""),
            ]
        )
        if m.category_scores or m.category_weights:
            parts = [f"{k}={v:g}" for k, v in {**m.category_scores, **m.category_weights}.items()]
            lines.append(f"  Category scoring overrides: {', '.join(parts)}")

    if plan.client_copies:
        lines.append(f"  Client projects ({len(plan.client_copies)}):")
        for cc in plan.client_copies:
            new_cnt = sum(1 for r in cc.requirements if r.raw_id.startswith("NEW-"))
            chk_cnt = sum(1 for r in cc.requirements if r.check_note.upper().startswith("CHECK:"))
            ref_txt = cc.reference_model or "none"
            tick_txt = (
                f"{len(cc.unticked_models)} unticked (project.json)"
                if cc.unticked_models is not None
                else "all products ticked"
            )
            lines.append(
                f"    - {cc.project_name} [{cc.source}] ({cc.path.name}): "
                f"{len(cc.requirements)} req(s) ({new_cnt} NEW, {chk_cnt} CHECK), "
                f"{len(cc.overrides)} override(s), ref={ref_txt}, "
                f"order={cc.rank_order}, top={cc.top_n}, {tick_txt}"
            )
    else:
        lines.append("  Client projects: none")

    all_warnings = list(m.warnings)
    for cc in plan.client_copies:
        all_warnings.extend(cc.warnings)
    if all_warnings:
        lines.append("  Warnings:")
        for w in all_warnings:
            lines.append(f"    ! {w}")
    return "\n".join(lines)


def import_legacy_workbooks(
    master_path: Path | str,
    client_copy_paths: Sequence[Path | str] = (),
    *,
    slug: str | None = None,
    prefix: str | None = None,
    into_existing: bool = False,
    assume_yes: bool = False,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> LegacyImportResult:
    """Import a v1 category master and optional client copies into SQLite atomically."""
    master = parse_master_workbook(Path(master_path), slug=slug, prefix=prefix)
    copies = tuple(parse_client_copy_workbook(Path(p)) for p in client_copy_paths)

    if into_existing and not copies:
        raise UserError("Pass at least one client copy workbook with --into-existing.")

    # Check duplicate project names within the batch before touching the DB.
    seen_proj_names: set[str] = set()
    for cc in copies:
        key = cc.project_name.casefold()
        if key in seen_proj_names:
            raise UserError(
                f"Two client copies in this command share the project name {cc.project_name!r}."
            )
        seen_proj_names.add(key)

    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        if into_existing:
            target_slug = (slug or master.slug).strip().lower()
            existing_cat = repo_categories.get_category(conn, target_slug)
            if existing_cat is None:
                raise UserError(
                    f"Category {target_slug!r} does not exist yet – omit --into-existing to import the master first."
                )
            for cc in copies:
                if repo_projects.get_project_by_name(conn, existing_cat.id, cc.project_name) is not None:
                    raise UserError(
                        f"Project {cc.project_name!r} already exists in category {existing_cat.slug!r}."
                    )
            final_slug, final_prefix = existing_cat.slug, existing_cat.id_prefix
        else:
            candidate_slug = (slug or master.slug).strip().lower()
            if repo_categories.get_category(conn, candidate_slug) is not None:
                raise UserError(
                    f"Category {candidate_slug!r} already exists. Pass --slug <new-slug> for a separate copy, "
                    "or --into-existing to add client copies to it."
                )
            final_slug, _label, final_prefix = check_names(
                conn, master.label, slug=candidate_slug, prefix=prefix or master.id_prefix
            )

        plan = LegacyImportPlan(master=master, client_copies=copies, into_existing=into_existing)
        ui.say(_format_summary(plan, final_slug, final_prefix))

        if not assume_yes:
            if not ui.confirm("Import this legacy data into the database? [y/N]"):
                ui.say("Cancelled – nothing was written.")
                return LegacyImportResult(
                    committed=False,
                    category_slug=final_slug,
                    category_created=False,
                    attributes_imported=0,
                    products_imported=0,
                    specs_imported=0,
                    projects_imported=0,
                    requirements_imported=0,
                    overrides_imported=0,
                    warnings=master.warnings + tuple(w for cc in copies for w in cc.warnings),
                )

        runtime_warnings: list[str] = list(master.warnings)
        for cc in copies:
            runtime_warnings.extend(cc.warnings)

        attrs_imported = 0
        prods_imported = 0
        specs_imported = 0
        projs_imported = 0
        reqs_imported = 0
        ovs_imported = 0

        with db.transaction(conn):
            if not into_existing:
                cat = repo_categories.create_category(
                    conn,
                    slug=final_slug,
                    label=master.label,
                    id_prefix=final_prefix,
                )
                attrs = repo_library.insert_initial_attributes(conn, cat.id, master.attributes)
                attrs_imported = len(attrs)
                if master.reviewed:
                    cat = repo_categories.set_library_reviewed(
                        conn,
                        cat.id,
                        reviewed=True,
                        who=who,
                        why=f"Imported from {master.path.name}",
                    )
                for key, val in master.category_scores.items():
                    repo_ranking.set_scoring_value(
                        conn, scope="category", scope_id=cat.id, key=key, value=val, who=who
                    )
                for key, val in master.category_weights.items():
                    repo_ranking.set_scoring_value(
                        conn, scope="category", scope_id=cat.id, key=key, value=val, who=who
                    )

                attr_by_code = {a.attr_id.upper(): a for a in attrs}
                attr_id_to_db = {a.attr_id: a.id for a in attrs}
                specs_by_model: dict[str, list[LegacySpec]] = {}
                for spec in master.specs:
                    specs_by_model.setdefault(spec.model.casefold(), []).append(spec)

                for prod_item in master.products:
                    prod = repo_products.create_product(
                        conn,
                        category_id=cat.id,
                        model=prod_item.model,
                        brand=prod_item.brand,
                        configuration=prod_item.configuration,
                        notes=prod_item.notes,
                    )
                    prods_imported += 1
                    model_specs = specs_by_model.get(prod_item.model.casefold(), [])
                    if model_specs:
                        validated = [
                            _spec_to_validated_row(s, attr_by_code[s.attr_id])
                            for s in model_specs
                            if s.attr_id in attr_by_code
                        ]
                        inserted_specs = repo_specs.insert_spec_values(
                            conn,
                            product_id=prod.id,
                            rows=validated,
                            attr_id_to_db=attr_id_to_db,
                            datasheet_id=None,
                            run_id=None,
                        )
                        specs_imported += len(inserted_specs)

                repo_changes.record_change(
                    conn,
                    entity="category",
                    entity_id=cat.id,
                    field="legacy_import",
                    old=None,
                    new=f"{attrs_imported} attrs, {prods_imported} products, {specs_imported} specs",
                    who=who,
                    why=f"Imported from {master.path.name}",
                )
            else:
                cat = repo_categories.require_category(conn, final_slug)

            attrs_by_code = {
                a.attr_id.upper(): a
                for a in repo_library.list_attributes(conn, cat.id, include_retired=True)
            }
            prods_by_model = {
                s.product.model.casefold(): s.product
                for s in repo_products.list_products(conn, cat.id, include_deleted=False)
            }
            cat_scoring = repo_ranking.get_scoring_settings(conn, category_id=cat.id)

            for cc in copies:
                ref_prod_id: int | None = None
                if cc.reference_model:
                    ref_prod = prods_by_model.get(cc.reference_model.casefold())
                    if ref_prod is not None:
                        ref_prod_id = ref_prod.id
                    else:
                        runtime_warnings.append(
                            f"{cc.path.name}: reference model {cc.reference_model!r} was not found in Products."
                        )

                req_inserts: list[RequirementInsert] = []
                for req in cc.requirements:
                    if req.raw_id.startswith("NEW-"):
                        req_inserts.append(
                            RequirementInsert(
                                attribute_id=None,
                                new_label=req.raw_id,
                                check_type="MANUAL",
                                value=req.value,
                                value2=req.value2,
                                priority=req.priority or "Important",
                                client_wording=req.client_wording,
                                confidence=req.confidence,
                                check_note=req.check_note,
                                checked_at=req.checked_at,
                            )
                        )
                        continue
                    attr = attrs_by_code.get(req.raw_id)
                    if attr is None:
                        runtime_warnings.append(
                            f"{cc.path.name}: requirement {req.raw_id!r} skipped (not in Library)."
                        )
                        continue
                    req_inserts.append(
                        RequirementInsert(
                            attribute_id=attr.id,
                            new_label="",
                            check_type=attr.check_type,
                            value=_coerce_req_val(req.value, attr.check_type),
                            value2=_coerce_req_val(req.value2, attr.check_type),
                            priority=req.priority or attr.default_priority,
                            client_wording=req.client_wording,
                            confidence=req.confidence,
                            check_note=req.check_note,
                            checked_at=req.checked_at,
                        )
                    )

                has_check = any(
                    r.check_note.strip().upper().startswith("CHECK:") for r in req_inserts
                ) or cc.reference_note.strip().upper().startswith("CHECK:")
                stage = "mapped" if has_check else "checked"

                proj = repo_projects.create_project(
                    conn,
                    category_id=cat.id,
                    name=cc.project_name,
                    source=cc.source,
                    prepared_by=cc.prepared_by,
                    document_name=cc.document_name,
                    received=cc.received,
                    reference_product_id=ref_prod_id,
                    reference_note=cc.reference_note,
                    library_version=cat.library_version,
                    rank_order=cc.rank_order,
                    top_n=cc.top_n,
                    stage=stage,
                )
                projs_imported += 1

                inserted_reqs, _note = repo_requirements.replace_project_requirements(
                    conn,
                    proj.id,
                    req_inserts,
                    who=who,
                    why=f"Imported from {cc.path.name}",
                )
                reqs_imported += len(inserted_reqs)

                unticked_ids: list[int] = []
                if cc.unticked_models is not None:
                    for model_name in cc.unticked_models:
                        prod = prods_by_model.get(model_name.casefold())
                        if prod is not None:
                            unticked_ids.append(prod.id)
                repo_projects.init_project_ticks(
                    conn,
                    proj.id,
                    cat.id,
                    unticked_product_ids=unticked_ids,
                )

                for key, val in cc.scores.items():
                    if abs(val - cat_scoring.scores.get(key, val)) > 1e-12:
                        repo_ranking.set_scoring_value(
                            conn, scope="project", scope_id=proj.id, key=key, value=val, who=who
                        )
                for key, val in cc.weights.items():
                    if abs(val - cat_scoring.weights.get(key, val)) > 1e-12:
                        repo_ranking.set_scoring_value(
                            conn, scope="project", scope_id=proj.id, key=key, value=val, who=who
                        )

                req_by_display = {r.display_id.upper(): r for r in inserted_reqs}
                proj_ovs = 0
                for ov in cc.overrides:
                    prod = prods_by_model.get(ov.model.casefold())
                    if prod is None:
                        runtime_warnings.append(
                            f"{cc.path.name}: override for unknown model {ov.model!r} skipped."
                        )
                        continue
                    req_row = req_by_display.get(ov.raw_id)
                    if req_row is not None:
                        repo_ranking.set_override(
                            conn,
                            project_id=proj.id,
                            product_id=prod.id,
                            result=ov.result,
                            note="Imported from legacy workbook",
                            requirement_id=req_row.id,
                            who=who,
                        )
                        proj_ovs += 1
                        continue
                    attr = attrs_by_code.get(ov.raw_id)
                    if attr is not None:
                        repo_ranking.set_override(
                            conn,
                            project_id=proj.id,
                            product_id=prod.id,
                            result=ov.result,
                            note="Imported from legacy workbook",
                            attribute_id=attr.id,
                            who=who,
                        )
                        proj_ovs += 1
                        continue
                    runtime_warnings.append(
                        f"{cc.path.name}: override target {ov.raw_id!r} for {ov.model!r} skipped."
                    )
                ovs_imported += proj_ovs

                repo_changes.record_change(
                    conn,
                    entity="project",
                    entity_id=proj.id,
                    field="legacy_import",
                    old=None,
                    new=f"{len(inserted_reqs)} reqs, {proj_ovs} overrides",
                    who=who,
                    why=f"Imported from {cc.path.name}",
                )

        ui.say(
            f"Imported into {final_slug}: "
            + (
                f"{attrs_imported} attributes, {prods_imported} products, {specs_imported} specs, "
                if not into_existing
                else ""
            )
            + f"{projs_imported} project(s), {reqs_imported} requirement(s), {ovs_imported} override(s)."
        )
        return LegacyImportResult(
            committed=True,
            category_slug=final_slug,
            category_created=not into_existing,
            attributes_imported=attrs_imported,
            products_imported=prods_imported,
            specs_imported=specs_imported,
            projects_imported=projs_imported,
            requirements_imported=reqs_imported,
            overrides_imported=ovs_imported,
            warnings=tuple(runtime_warnings),
        )
    finally:
        conn.close()
