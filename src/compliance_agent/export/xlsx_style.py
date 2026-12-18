"""Shared Excel styling, values-only cell writing, and atomic save helpers.

# ported from legacy report_cmd.py, project.py, and workbook.py
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Sequence
from weakref import WeakKeyDictionary

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.cell_style import StyleArray
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from compliance_agent.paths import clean_fs_name
from compliance_agent.scoring.rules import is_num
from compliance_agent.ui import UserError
from compliance_agent.validate.numbers import clean_float, fmt_num

OUTCOME_FILLS: dict[str, str] = {
    "MEETS": "C6EFCE",
    "EXCEEDS": "A9D08E",
    "EQUIVALENT": "E2EFDA",
    "FAILS": "FFC7CE",
    "NOT STATED": "FFEB9C",
    "CLARIFY": "FFEB9C",
    "REVIEW": "D9D9D9",
    "N/A": "F2F2F2",
}

STATUS_FILLS: tuple[tuple[str, str], ...] = (
    ("FULLY COMPLIANT", "A9D08E"),
    ("COMPLIANT", "C6EFCE"),
    ("BEST AVAILABLE", "FFEB9C"),
    ("PARTIAL", "FFC7CE"),
    ("NO DATA", "FFC7CE"),
    ("UNREVIEWED", "FFEB9C"),
    ("LIBRARY NOT REVIEWED", "FFC7CE"),
)

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
SOFT_HEADER_FILL = PatternFill("solid", fgColor="DDEBF7")
WARN_FILL = PatternFill("solid", fgColor="FFF2CC")

THIN_SIDE = Side(style="thin", color="BFBFBF")
BOX_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)

SYMBOL: dict[str, str] = {"MIN": "≥", "MAX": "≤"}
RULE_WORDS: dict[str, str] = {
    "MIN": "at least",
    "MAX": "at most",
    "RANGE": "between",
    "COVERS": "must cover",
    "YESNO": "Yes / No",
    "CONTAINS": "contains",
    "MANUAL": "free text",
}

_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_WIN_INVALID_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


class WorkbookLocked(UserError):
    """Excel (or another program) has the target workbook open."""


_FILL_CACHE: dict[str, PatternFill] = {}
_KNOWN_FILL_KEYS: dict[int, str] = {
    id(HEADER_FILL): "__HEADER__",
    id(SOFT_HEADER_FILL): "__SOFT_HEADER__",
    id(WARN_FILL): "__WARN__",
}
_ALIGNMENT_CACHE: dict[tuple[bool, str, str | None], Alignment] = {}
_WB_STYLE_CACHE: WeakKeyDictionary[Workbook, dict[tuple[object, ...], StyleArray]] = WeakKeyDictionary()


def fill_hex(hex_color: str) -> PatternFill:
    """Return a cached solid ``PatternFill`` for a 6-digit hex color string."""
    cached = _FILL_CACHE.get(hex_color)
    if cached is None:
        cached = PatternFill("solid", fgColor=hex_color)
        _FILL_CACHE[hex_color] = cached
        _KNOWN_FILL_KEYS[id(cached)] = hex_color
    return cached


def _cached_alignment(wrap: bool, vertical: str, horizontal: str | None) -> Alignment:
    key = (wrap, vertical, horizontal)
    cached = _ALIGNMENT_CACHE.get(key)
    if cached is None:
        cached = Alignment(wrap_text=wrap, vertical=vertical, horizontal=horizontal)
        _ALIGNMENT_CACHE[key] = cached
    return cached


def _apply_cached_style(
    ws: Worksheet,
    cell: object,
    *,
    border: Border | None,
    fill: PatternFill | None,
    font: Font | None,
    number_format: str | None,
    wrap: bool,
    vertical: str,
    horizontal: str | None,
) -> None:
    need_align = wrap or horizontal is not None or vertical != "bottom"
    if border is None and fill is None and font is None and number_format is None and not need_align:
        return

    wb = ws.parent
    if wb is None:
        if border is not None:
            cell.border = border  # type: ignore[attr-defined]
        if fill is not None:
            cell.fill = fill  # type: ignore[attr-defined]
        if font is not None:
            cell.font = font  # type: ignore[attr-defined]
        if number_format is not None:
            cell.number_format = number_format  # type: ignore[attr-defined]
        if need_align:
            cell.alignment = _cached_alignment(wrap, vertical, horizontal)  # type: ignore[attr-defined]
        return

    b_key: object = 0 if border is None else (1 if border is BOX_BORDER else border)
    f_key: object = 0 if fill is None else _KNOWN_FILL_KEYS.get(id(fill), fill)
    font_key: object = 0 if font is None else font
    align_key = (wrap, vertical, horizontal) if need_align else None
    key = (b_key, f_key, font_key, number_format, align_key)

    wb_cache = _WB_STYLE_CACHE.get(wb)
    if wb_cache is None:
        wb_cache = {}
        _WB_STYLE_CACHE[wb] = wb_cache

    cached_style = wb_cache.get(key)
    if cached_style is not None:
        cell._style = StyleArray(cached_style)  # type: ignore[attr-defined]
        return

    if border is not None:
        cell.border = border  # type: ignore[attr-defined]
    if fill is not None:
        cell.fill = fill  # type: ignore[attr-defined]
    if font is not None:
        cell.font = font  # type: ignore[attr-defined]
    if number_format is not None:
        cell.number_format = number_format  # type: ignore[attr-defined]
    if need_align:
        cell.alignment = _cached_alignment(wrap, vertical, horizontal)  # type: ignore[attr-defined]
    wb_cache[key] = StyleArray(cell._style)  # type: ignore[attr-defined]


def status_fill_hex(status: str) -> str | None:
    """Return the fill hex color matching a status prefix, or ``None``."""
    upper = (status or "").upper()
    for prefix, hx in STATUS_FILLS:
        if upper.startswith(prefix):
            return hx
    return None


def safe_filename(name: str, default: str = "export") -> str:
    """Sanitize a project or category name into a safe Windows filename stem."""
    return clean_fs_name(name, default=default)


def ensure_not_open(path: Path) -> None:
    """Refuse to overwrite a workbook that looks open or locked by Excel.

    # ported from legacy workbook.ensure_not_open
    """
    path = Path(path)
    lock_names = {"~$" + path.name}
    if len(path.name) > 2:
        lock_names.add("~$" + path.name[2:])
    for lock_name in lock_names:
        if (path.parent / lock_name).exists():
            raise WorkbookLocked(
                f"{path.name} looks open in Excel (lock file {lock_name} exists). Close it and run again."
            )
    if path.exists():
        try:
            with open(path, "r+b"):
                pass
        except PermissionError as exc:
            raise WorkbookLocked(
                f"{path.name} is locked by another program (probably Excel). Close it and run again."
            ) from exc


def save_workbook(wb: Workbook, out: Path) -> Path:
    """Save ``wb`` atomically as ``.xlsx`` after verifying the target is not locked."""
    target = Path(out)
    if target.suffix.lower() != ".xlsx":
        target = target.with_suffix(".xlsx")
    if target.exists():
        ensure_not_open(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.stem}.",
        suffix=".xlsx",
        dir=str(target.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        wb.save(tmp_path)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def set_cell_value(
    ws: Worksheet,
    row: int,
    col: int,
    value: object,
    *,
    wrap: bool = False,
    vertical: str = "top",
    horizontal: str | None = None,
    border: Border | None = None,
    fill: PatternFill | None = None,
    font: Font | None = None,
    number_format: str | None = None,
):
    """Write a cell value safely as values-only (never interpreting leading ``=`` as a formula)."""
    cell = ws.cell(row, col)
    if isinstance(value, str):
        clean = _ILLEGAL_XML_RE.sub("", value)
        cell.value = clean
        # Force literal string storage so verbatim PDF quotes starting with '='
        # never become Excel formulas.
        if clean.startswith("="):
            cell.data_type = "s"
    elif isinstance(value, float):
        cell.value = clean_float(value)
    else:
        cell.value = value

    _apply_cached_style(
        ws,
        cell,
        border=border,
        fill=fill,
        font=font,
        number_format=number_format,
        wrap=wrap,
        vertical=vertical,
        horizontal=horizontal,
    )
    return cell


def apply_print_setup(
    ws: Worksheet,
    *,
    header_rows: str | None = "1:1",
    repeat_cols: str | None = None,
    fit_width: int = 1,
) -> None:
    """Configure landscape fit-to-page print layout and repeated headers for an exported worksheet (EE-02)."""
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = fit_width
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    if header_rows:
        ws.print_title_rows = header_rows
    if repeat_cols:
        ws.print_title_cols = repeat_cols


def style_header_row(
    ws: Worksheet,
    row: int,
    labels: Sequence[str],
    widths: Sequence[int],
    *,
    fill: PatternFill = HEADER_FILL,
    font_color: str = "FFFFFF",
    height: float | None = None,
) -> None:
    """Populate a styled table header row and set column widths."""
    header_font = Font(bold=True, color=font_color)
    for col_idx, (label, width) in enumerate(zip(labels, widths), start=1):
        cell = set_cell_value(
            ws,
            row,
            col_idx,
            label,
            wrap=True,
            vertical="center",
            border=BOX_BORDER,
            fill=fill,
            font=header_font,
        )
        _ = cell
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    if height is not None:
        ws.row_dimensions[row].height = height


def format_num(v: object) -> str:
    """Format numbers cleanly without trailing ``.0`` for integers."""
    if is_num(v):
        return fmt_num(float(v))  # type: ignore[arg-type]
    return "" if v is None else str(v).strip()


def requirement_text(check: str, val1: object, val2: object, unit: str) -> str:
    """Format a client requirement in one human-readable cell.

    Always keeps the Library's own unit (the legacy smartboard ``pixels -> lines (vertical)``
    relabelling was removed per T-04 so horizontal resolution attributes are not mislabelled).
    """
    clean_unit = (unit or "").strip()
    u = f" {clean_unit}" if clean_unit and clean_unit.lower() not in ("none", "yes/no") else ""
    fv = format_num(val1)
    gv = format_num(val2)
    chk = (check or "").upper()
    if chk in SYMBOL and is_num(val1):
        return f"{SYMBOL[chk]} {fv}{u}"
    if chk in ("RANGE", "COVERS") and is_num(val1) and is_num(val2):
        return f"{fv} – {gv}{u}" if chk == "RANGE" else f"covers {fv} – {gv}{u}"
    if chk == "COVERS" and is_num(val1):
        return f"includes {fv}{u}"
    return f"{fv}{u}" if fv else ""
