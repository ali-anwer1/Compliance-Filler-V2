"""Pure-Python Products screen helpers: table rows, filters, import prompts, and deletions.

# ported from legacy gui/model/products.py and gui/model/projects.py
ZERO tkinter imports so every function can be tested without a display.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from compliance_agent.domain import Attribute, SpecValue
from compliance_agent.gui.model.common import _rel_list, fmt_time, fmt_value
from compliance_agent.services.models import RunsCostSummary
from compliance_agent.services.review import CategoryCatalogue
from compliance_agent.validate.numbers import parse_span

OPS: tuple[str, ...] = ("at least", "at most", "equals", "contains")
NO_ATTRIBUTE = "(any attribute)"
STATUS_FILTERS: tuple[str, ...] = ("All", "Stocked", "Reference only")


@dataclass(frozen=True)
class AverageCost:
    """Average runtime and cost for one AI profile/model across prior ``runs``."""

    calls: int
    avg_seconds: float
    avg_cost_usd: float


def _number(v: object) -> float | None:
    """Parse a plain number (no booleans, inf, or nan); strip thousands commas."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) else None
    text = str(v).strip().replace(",", "")
    if not text:
        return None
    try:
        f = float(text)
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def attribute_label(attr: Attribute) -> str:
    """Format a Library attribute for the Products filter dropdown."""
    return f"{attr.attr_id}  {attr.name}" + (f" ({attr.unit})" if attr.unit else "")


def spec_display_value(sv: SpecValue | None) -> str:
    """Format one ``SpecValue`` cleanly for table cells and fallback text matching."""
    if sv is None:
        return ""
    raw = sv.value_text.strip()
    if not sv.stated and not raw:
        return "Not stated"
    if raw:
        return raw
    if sv.num is not None and sv.num2 is not None:
        return f"{fmt_value(sv.num)} to {fmt_value(sv.num2)}"
    if sv.num is not None:
        return fmt_value(sv.num)
    if sv.yes_no is not None:
        return "Yes" if sv.yes_no else "No"
    return "Not stated" if not sv.stated else ""


def product_rows(
    catalogue: CategoryCatalogue,
    *,
    ticked_by_id: Mapping[int, bool] | None = None,
    unticked_models: Sequence[str] = (),
    target_product_id: int | None = None,
) -> list[dict[str, Any]]:
    """Build sortable/tickable Products table rows from a ``CategoryCatalogue`` snapshot."""
    off = {m.casefold() for m in unticked_models}
    rows: list[dict[str, Any]] = []
    for item in catalogue.products:
        prod = item.summary.product
        is_ref_only = prod.status == "reference_only"
        is_target = target_product_id is not None and prod.id == target_product_id
        tick_disabled = is_ref_only or is_target
        if tick_disabled:
            ticked = False
        elif ticked_by_id is not None:
            ticked = bool(ticked_by_id.get(prod.id, True))
        else:
            ticked = prod.model.casefold() not in off
        status_label = (
            "Reference only"
            if is_ref_only
            else ("Stocked (target)" if is_target else "Stocked")
        )
        specs = {k.upper(): sv for k, sv in item.specs_by_attr_id.items()}
        values = {k: spec_display_value(sv) for k, sv in specs.items()}
        rows.append(
            {
                "id": prod.id,
                "product_id": prod.id,
                "model": prod.model,
                "brand": prod.brand,
                "status": prod.status,
                "status_label": status_label,
                "configuration": prod.configuration,
                "added": fmt_time(prod.created_at),
                "added_sort": prod.created_at,
                "to_review": item.summary.unreviewed_specs,
                "datasheet_path": item.datasheet_path,
                "specs": specs,
                "values": values,
                "attr_value": "",
                "_tick": ticked,
                "_tick_disabled": tick_disabled,
            }
        )
    return rows


def matches(value: SpecValue | object, op: str, wanted: str) -> bool | None:
    """Test whether a product spec value satisfies ``(op, wanted)``.

    Returns ``None`` when ``wanted`` is not a usable number for ``at least`` /
    ``at most``. Range values (``num``/``num2`` or ``'100 to 240'``) pass
    ``at least`` on their upper bound and ``at most`` on their lower bound.
    Empty or ``Not stated`` values never pass.
    """
    # ported from legacy gui/model/products.py matches
    if value is None:
        return False
    if isinstance(value, SpecValue):
        if not value.stated:
            return False
        text = spec_display_value(value)
    else:
        text = str(value).strip()
    if not text or text.casefold() == "not stated":
        return False

    if op in ("at least", "at most"):
        w = _number(wanted)
        if w is None:
            return None
        n: float | None = None
        if isinstance(value, SpecValue):
            if value.num is not None and value.num2 is not None:
                n = max(value.num, value.num2) if op == "at least" else min(value.num, value.num2)
            elif value.num is not None:
                n = value.num
            else:
                span = parse_span(value.value_text)
                if not span:
                    return False
                n = span[1] if op == "at least" else span[0]
        else:
            n = _number(value)
            if n is None:
                span = parse_span(text)
                if not span:
                    return False
                n = span[1] if op == "at least" else span[0]
        return n >= w if op == "at least" else n <= w

    if op == "equals":
        w = _number(wanted)
        if isinstance(value, SpecValue):
            if w is not None and value.num is not None and value.num2 is None:
                return value.num == w
            n = _number(text) if value.num2 is None else None
        else:
            n = _number(value)
        if w is not None and n is not None:
            return n == w
        return text.casefold() == str(wanted).strip().casefold()

    if op == "contains":
        return str(wanted).strip().casefold() in text.casefold()

    return None


def filter_products(
    rows: Sequence[dict[str, Any]],
    text: str = "",
    brands: set[str] | None = None,
    attr: str = "",
    op: str = "at least",
    wanted: str = "",
    reviewed_only: bool = False,
    status_filter: str = "All",
) -> tuple[list[dict[str, Any]], str]:
    """Return ``(rows_shown, note)`` applying search, brand, review, status, and attribute filters."""
    # ported from legacy gui/model/products.py filter_products
    words = (text or "").casefold().split()
    note = ""
    attr_key = (attr or "").strip().upper()
    use_attr = bool(attr_key) and str(wanted).strip() != ""
    if use_attr and matches("1", op, wanted) is None:
        note = f"Type a number for “{op}”."
        use_attr = False

    status_key = (status_filter or "All").strip().casefold()
    out: list[dict[str, Any]] = []
    for row in rows:
        if words and not all(w in str(row.get("model") or "").casefold() for w in words):
            continue
        if brands is not None and row.get("brand") not in brands:
            continue
        if reviewed_only and row.get("to_review"):
            continue
        if status_key == "stocked" and row.get("status", "stocked") != "stocked":
            continue
        if status_key == "reference only" and row.get("status") != "reference_only":
            continue
        if use_attr:
            specs = row.get("specs") or {}
            values = row.get("values") or {}
            val = specs.get(attr_key) if attr_key in specs else values.get(attr_key)
            if not matches(val, op, wanted):
                continue
        out.append(row)
    return out, note


def selection_text(
    rows: Sequence[dict[str, Any]],
    shown: Sequence[dict[str, Any]],
    *,
    project_name: str = "",
) -> str:
    """Format the summary line above the Products table."""
    selectable = [r for r in rows if not r.get("_tick_disabled")]
    n = sum(1 for r in selectable if r.get("_tick"))
    n_ref = sum(1 for r in rows if r.get("status") == "reference_only")
    for_proj = f" (for {project_name})" if project_name.strip() else ""
    extra = f" · {len(shown)} shown" if len(shown) != len(rows) else ""
    if n_ref == 0 and len(selectable) == len(rows):
        return f"{n} of {len(rows)} selected{for_proj} – Rank compares only these{extra}"
    ref_note = f" ({n_ref} reference only)" if n_ref else ""
    return f"{n} of {len(selectable)} comparable selected{for_proj}{ref_note} – Rank compares only these{extra}"


def average_profile_cost(
    summary: RunsCostSummary,
    profile: str,
    model: str | None = None,
) -> AverageCost | None:
    """Compute average per-call seconds and USD cost from ``runs_cost_summary()``."""
    calls = 0
    total_seconds = 0.0
    total_cost = 0.0
    for row in summary.rows:
        if row.profile != profile:
            continue
        if model and row.model != model:
            continue
        if row.calls <= 0:
            continue
        calls += row.calls
        total_seconds += row.seconds
        total_cost += row.cost_usd
    if calls == 0:
        return None
    return AverageCost(
        calls=calls,
        avg_seconds=total_seconds / calls,
        avg_cost_usd=total_cost / calls,
    )


def import_question(
    n: int,
    profile_label_text: str,
    local: bool,
    avg: AverageCost | None = None,
    *,
    verify: bool = False,
    web: bool = False,
    dry_run: bool = False,
) -> str:
    """Build the Yes/No confirmation prompt before importing new datasheets."""
    # ported from legacy gui/model/products.py import_question
    where = "on this laptop (local model)" if local else "to the cloud AI model"
    opts: list[str] = []
    if verify:
        opts.append("Second-pass verification (--verify) is enabled (doubles AI calls).")
    if web:
        opts.append("Web search (--web) is enabled for missing attributes (marked WEAK for review).")
    if dry_run:
        opts.append("Dry run is enabled: CSVs and run logs are written, without saving products.")
    opts_block = ("\n\nOptions:\n" + "\n".join(f"• {line}" for line in opts)) if opts else ""

    cost = ""
    if avg and avg.calls:
        cost = (
            f"\n\nSo far a call has taken about {avg.avg_seconds:.0f} s"
            + ("" if local else f" and cost about US${avg.avg_cost_usd:.3f}")
            + f" ({avg.calls} earlier call(s))."
        )
    return (
        f"Read {n} new datasheet(s) with {profile_label_text}?\n\n"
        f"Each datasheet is one AI call, sent {where}. You can press Stop between datasheets."
        f"{opts_block}{cost}"
    )


def key_problem(halted: str | None) -> bool:
    """Return True when a run halted due to missing or rejected API credentials."""
    # ported from legacy gui/model/products.py key_problem
    t = str(halted or "").casefold()
    return "api key" in t and ("refused" in t or "no api key" in t)


def failure_text(
    failed: Sequence[tuple[str, str]],
    halted: str | None = None,
    what: str = "datasheet",
    shown: int = 6,
    limit: int = 300,
) -> str:
    """Format a readable failure summary dialog after an import run."""
    # ported from legacy gui/model/products.py failure_text
    if not failed:
        return ""

    def short(t: object) -> str:
        s = " ".join(str(t).split())
        return s if len(s) <= limit else s[: limit - 1] + "…"

    lines = [f"{len(failed)} {what}(s) failed:"]
    lines.extend(f"• {name} – {short(reason)}" for name, reason in failed[:shown])
    if len(failed) > shown:
        lines.append(f"• … and {len(failed) - shown} more – see the log at the bottom of the window.")
    if halted:
        lines.append(
            "\nThe run stopped there: this is a settings or connection problem, so the other files "
            "would have failed the same way. Fix it, then run again – files already done are skipped."
        )
    else:
        lines.append(
            "\nThe other files were processed. Run again to retry the failed ones – files already done "
            "are skipped."
        )
    return "\n".join(lines)


def delete_products_question(
    models: Sequence[str],
    files: Sequence[Path | str],
    root: Path | str,
    bin_dir: Path | str,
) -> str:
    """Build the confirmation message before soft-deleting selected products into ``bin/``."""
    names = ", ".join(models[:6]) + (f" and {len(models) - 6} more" if len(models) > 6 else "")
    rel_files = _rel_list(files, root) or "  (no files on disk)"
    return (
        f"Delete {len(models)} product(s) – {names}?\n\n"
        "• They are marked deleted in the database (recorded in the audit log, freeing their model names for future re-import).\n"
        "• These files move to the bin:\n"
        f"{rel_files}\n\n"
        f"Nothing is deleted for good: the bin is {bin_dir}. To restore files, check deleted.json in that folder."
    )


def status_change_question(models: Sequence[str], target_status: str) -> str:
    """Build confirmation prompt before switching selected products between stocked and reference_only."""
    names = ", ".join(models[:6]) + (f" and {len(models) - 6} more" if len(models) > 6 else "")
    if target_status == "reference_only":
        return (
            f"Mark {len(models)} product(s) as Reference only – {names}?\n\n"
            "• Reference-only products stay in the catalogue as reusable targets (e.g. for 'From a product' projects).\n"
            "• They are unticked in every project and cannot be ticked or ranked.\n"
            "• Any saved ranking that included them will be marked stale."
        )
    return (
        f"Mark {len(models)} product(s) as Stocked – {names}?\n\n"
        "• Stocked products can be ticked and ranked in projects.\n"
        "• Existing projects will NOT automatically tick them – tick Compare wherever you want to include them."
    )
