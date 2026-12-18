"""Side-by-side comparison workbook across cached AI replies for one product (D77).

# ported from legacy specs_cmd.py (cmd_compare, cloud_agreement, write_compare_xlsx)
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from compliance_agent import db, ui
from compliance_agent.config import load_settings
from compliance_agent.db import repo_categories, repo_library
from compliance_agent.domain import Attribute
from compliance_agent.export.xlsx_style import apply_print_setup
from compliance_agent.llm.providers import timing_text
from compliance_agent.paths import resolve_paths
from compliance_agent.services.cleanup import glob_escape
from compliance_agent.services.import_specs import find_datasheet
from compliance_agent.ui import UserError
from compliance_agent.validate.keywords import BadOutput, parse_ai_json
from compliance_agent.validate.numbers import parse_span
from compliance_agent.validate.specs import ValidatedSpecRow, datasheet_text, legacy_review_label, validate_specs


@dataclass(frozen=True)
class CloudAgreement:
    """Comparison metrics for one reply relative to the cloud reference model."""

    cloud_found: int
    same: int
    missed: int
    different: int
    extra: int
    unchecked: int


@dataclass(frozen=True)
class CompareModelStats:
    """Per-model summary statistics written to the Compare workbook."""

    key: str
    seconds: float | None
    tokens: int | None
    split: str
    agreement: CloudAgreement | None = None


@dataclass(frozen=True)
class CompareResult:
    """Result returned by ``compare_model``."""

    differ: int
    workbook_path: Path
    reference: str | None
    stats: dict[str, CompareModelStats]


def _norm(val: object) -> str:
    return str(val if val is not None else "").strip().casefold()


def _same_value(a: object, b: object) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-9  # type: ignore[arg-type]
    except (TypeError, ValueError):
        pass
    sa, sb = parse_span(str(a)), parse_span(str(b))
    return (sa is not None and sa == sb) or _norm(a) == _norm(b)


def _is_stated(row: ValidatedSpecRow | None) -> bool:
    return row is not None and bool(row.stated) and _norm(row.value_text) not in ("", "not stated")


def cloud_agreement(
    rows: Mapping[str, ValidatedSpecRow],
    ref: Mapping[str, ValidatedSpecRow],
) -> CloudAgreement:
    """Compare one reply's rows against a cloud model's reply."""
    cloud_found = 0
    same = 0
    missed = 0
    different = 0
    extra = 0
    unchecked = 0

    for attr_id, ref_row in ref.items():
        got_row = rows.get(attr_id)
        if _is_stated(ref_row):
            cloud_found += 1
            if not _is_stated(got_row):
                missed += 1
            elif got_row is not None and _same_value(got_row.value_text, ref_row.value_text):
                same += 1
            else:
                different += 1
                if got_row is not None and got_row.review != "pending":
                    unchecked += 1
        elif _is_stated(got_row):
            extra += 1
            if got_row is not None and got_row.review != "pending":
                unchecked += 1

    return CloudAgreement(
        cloud_found=cloud_found,
        same=same,
        missed=missed,
        different=different,
        extra=extra,
        unchecked=unchecked,
    )


def write_compare_xlsx(
    out_path: Path,
    product: str,
    library: Sequence[Attribute],
    profs: Sequence[str],
    results: Mapping[str, Mapping[str, ValidatedSpecRow]],
    pdf: Path | None,
    stats: Mapping[str, CompareModelStats] | None = None,
    ref: str | None = None,
) -> int:
    """Generate the values-only ``Compare`` + ``Details`` Excel workbook atomically."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    bold = Font(bold=True)
    grey = Font(color="808080")
    red = Font(color="C00000")
    fills = {
        "head": PatternFill("solid", fgColor="D9E1F2"),
        "differ": PatternFill("solid", fgColor="FCE4D6"),
        "pending": PatternFill("solid", fgColor="FFF2CC"),
        "none": PatternFill("solid", fgColor="F2F2F2"),
    }
    wrap = Alignment(wrap_text=True, vertical="top", horizontal="left")

    rows: list[tuple[int, Attribute, list[ValidatedSpecRow | None], bool, bool]] = []
    diff = 0
    for attr in library:
        rs = [results[p].get(attr.attr_id) for p in profs]
        found = any(_is_stated(r) for r in rs)
        differ = len({_norm(r.value_text) if _is_stated(r) else "" for r in rs}) > 1
        diff += int(differ)
        rows.append((0 if differ else 1 if found else 2, attr, rs, differ, found))
    rows.sort(key=lambda item: item[0])

    wb = Workbook()
    ws = wb.active
    ws.title = "Compare"
    ws["A1"] = f"{product} – AI models compared"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = (
        f"Datasheet: {pdf.name if pdf else 'not found – quotes not checked'} · "
        f"{dt.datetime.now():%d %b %Y %H:%M} · {diff} of {len(library)} attributes differ"
    )
    ws["A2"].font = grey
    ws["A3"] = (
        "Orange row = the models differ · yellow value = the script couldn't confirm it (Pending) · "
        "red text = its quote isn't in the PDF · grey = no model found a value"
    )
    ws["A3"].font = grey

    r0 = 5
    stats = stats or {}
    extra_heads = (
        ["Seconds", "Tokens written"]
        + (
            [
                f"Same as {ref}",
                "Missed",
                "Different",
                "Found where the cloud didn't",
                "Differences that would go in as Auto",
            ]
            if ref
            else []
        )
        + ["Time split (Ollama)"]
    )
    heads = ["AI model", "Values found", "Not stated", "To check (Pending)", "Quote not found"] + extra_heads
    for col, heading in enumerate(heads, 1):
        cell = ws.cell(r0, col, heading)
        cell.font = bold
        cell.fill = fills["head"]
        cell.alignment = wrap

    for i, prof in enumerate(profs, 1):
        rs = list(results[prof].values())
        st = stats.get(prof)
        vals: list[object] = [
            prof,
            sum(_is_stated(r) for r in rs),
            sum(not _is_stated(r) for r in rs),
            sum(r.review == "pending" for r in rs),
            sum(any("quote not found" in msg for msg in r.reasons) for r in rs),
            st.seconds if st else None,
            st.tokens if st else None,
        ]
        if ref:
            ag = st.agreement if st else None
            if ag is not None:
                vals.extend([f"{ag.same} of {ag.cloud_found}", ag.missed, ag.different, ag.extra, ag.unchecked])
            else:
                vals.extend(["(the reference)", None, None, None, None])
        vals.append((st.split or None) if st else None)
        for col, val in enumerate(vals, 1):
            ws.cell(r0 + i, col, val).alignment = wrap

    t0 = r0 + len(profs) + 2
    table_heads = ["ID", "Attribute", "Check", *profs, "Models agree?"]
    for col, heading in enumerate(table_heads, 1):
        cell = ws.cell(t0, col, heading)
        cell.font = bold
        cell.fill = fills["head"]
        cell.alignment = wrap

    for idx, (_grp, attr, rs, differ, found) in enumerate(rows, 1):
        r = t0 + idx
        ws.cell(r, 1, attr.attr_id)
        ws.cell(r, 2, attr.name)
        ws.cell(r, 3, attr.check_type)
        for j, item in enumerate(rs):
            val = (item.value_text if _is_stated(item) else "–") if item else "–"
            c = ws.cell(r, 4 + j, val)
            c.alignment = wrap
            if item and _is_stated(item) and item.review == "pending":
                c.fill = fills["pending"]
            if item and any("quote not found" in y for y in item.reasons):
                c.font = red
        ws.cell(r, 4 + len(profs), "DIFFER" if differ else "yes" if found else "none found")
        for col in range(1, 5 + len(profs)):
            cell = ws.cell(r, col)
            cell.alignment = wrap
            if differ and cell.fill.fgColor.rgb in (None, "00000000"):
                cell.fill = fills["differ"]
            if not found:
                cell.font = grey
                cell.fill = fills["none"]

    widths = [10, 34, 10] + [26] * len(profs) + [14]
    widths[0] = max(10, min(40, max(len(p) for p in profs) + 2))
    for col, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = ws.cell(t0 + 1, 4)
    apply_print_setup(ws, header_rows=f"{t0}:{t0}")
    ws.auto_filter.ref = f"A{t0}:{get_column_letter(len(table_heads))}{t0 + len(rows)}"

    det = wb.create_sheet("Details")
    dh = ["ID", "Attribute", "AI model", "Value", "Review", "Why it needs checking", "Source", "Quote"]
    det.append(dh)
    for col in range(1, len(dh) + 1):
        det.cell(1, col).font = bold
        det.cell(1, col).fill = fills["head"]
    for _grp, attr, rs, _differ, _found in rows:
        for prof, item in zip(profs, rs):
            if item is not None:
                det.append([
                    attr.attr_id,
                    attr.name,
                    prof,
                    item.value_text,
                    legacy_review_label(item.review),
                    "; ".join(item.reasons),
                    item.source,
                    item.quote,
                ])
    for col, width in enumerate([10, 30, 26, 22, 10, 40, 14, 60], 1):
        det.column_dimensions[get_column_letter(col)].width = width
    det.freeze_panes = "D2"
    apply_print_setup(det, header_rows="1:1")
    det.auto_filter.ref = f"A1:H{det.max_row}"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    wb.save(tmp)
    wb.close()
    os.replace(tmp, out_path)
    return diff


def compare_model(
    category: str,
    model: str,
    *,
    with_models: str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> CompareResult:
    """Compare cached AI replies side by side for ``model`` and export ``compare_<model>.xlsx``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)

    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
    finally:
        conn.close()

    wanted = {
        x.strip().replace("/", " ", 1).casefold()
        for x in str(with_models or "").split(";")
        if x.strip()
    }
    found: dict[str, Path] = {}
    if paths.cache.is_dir():
        for f in paths.cache.glob(f"*/specs/{glob_escape(model)}__*.json"):
            if f.name.endswith(".bad.json"):
                continue
            try:
                ai_id = json.loads(f.read_text(encoding="utf-8")).get("model") or "?"
            except (OSError, ValueError):
                continue
            key = f"{f.parts[-3]} {ai_id}"
            if wanted and key.casefold() not in wanted:
                continue
            if key not in found or f.stat().st_mtime > found[key].stat().st_mtime:
                found[key] = f

    if not found:
        raise UserError(f"No cached replies for {model!r} under {paths.cache}. Run `specs` (or --dry-run) first.")

    pdf = find_datasheet(paths, cat.slug, model)
    doc = datasheet_text(pdf)
    if doc is None:
        ui.say(f"Note: {model}.pdf not found in {paths.category_datasheets(cat.slug)} (or has no text) – quotes not checked.")

    results: dict[str, dict[str, ValidatedSpecRow]] = {}
    raw_meta: dict[str, tuple[float | None, int | None, str]] = {}
    for prof_key, cf in sorted(found.items()):
        data = json.loads(cf.read_text(encoding="utf-8"))
        in_tok = int(data.get("input_tokens") or 0)
        out_tok = int(data.get("output_tokens") or 0)
        raw_meta[prof_key] = (
            data.get("seconds"),
            data.get("output_tokens"),
            timing_text(data.get("timing") or {}, in_tok, out_tok),
        )
        try:
            res = validate_specs(
                model,
                parse_ai_json(data["raw"]),
                library,
                doc=doc,
                web=bool(data.get("web", False)),
                allow_no_quotes=True,
            )
            results[prof_key] = {r.attr_id: r for r in res.rows}
            if not res.quote_checked:
                ui.say(f"{prof_key}: reply predates quote check – quote check skipped.")
        except BadOutput as exc:
            ui.say(f"{prof_key}: reply unusable – {exc}")

    profs = list(results)
    if not profs:
        raise UserError(f"No usable reply for {model!r}.")

    ref: str | None = None
    for p in profs:
        prof_name = p.split(" ", 1)[0]
        prof_cfg = settings.profiles.get(prof_name)
        if prof_cfg is not None and prof_cfg.provider not in ("ollama", "mock"):
            ref = p
            break

    stats: dict[str, CompareModelStats] = {}
    for p in profs:
        secs, toks, split = raw_meta[p]
        ag = cloud_agreement(results[p], results[ref]) if ref and p != ref else None
        stats[p] = CompareModelStats(key=p, seconds=secs, tokens=toks, split=split, agreement=ag)
        took = f"{secs:.0f} s, {toks} tokens written" if secs else "time not recorded"
        if split:
            took += f" ({split})"
        vs = (
            f" – vs {ref}: {ag.same} of {ag.cloud_found} the same, {ag.missed} missed, "
            f"{ag.different} different, {ag.extra} where it found none "
            f"({ag.unchecked} of these would go in unchecked as Auto)"
            if ag is not None
            else ""
        )
        ui.say(f"  {p}: {took}{vs}")

    out_path = paths.logs / "compare" / f"compare_{model}.xlsx"
    diff = write_compare_xlsx(out_path, model, library, profs, results, pdf, stats, ref)
    ui.say(f"Compared {', '.join(profs)}: {diff} of {len(library)} attributes differ.\n{ui.output_file('compare', out_path)}")
    return CompareResult(differ=diff, workbook_path=out_path, reference=ref, stats=stats)
