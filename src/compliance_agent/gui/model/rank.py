"""Pure-Python GUI model for Step 4 Rank screen, overrides, scoring weights, and export gates.

# ported from legacy gui/model/rank.py
ZERO tkinter imports so all formatting, banners, validation, and export gates can be tested without a display.
"""

from __future__ import annotations

import json
import math
from typing import Any, Mapping, Sequence

from compliance_agent.domain import (
    ALLOWED_OVERRIDES,
    Override,
    PendingSpecItem,
    RankBaseline,
    RankCellResult,
    RankRun,
    ScoringSettings,
    StalenessInfo,
    baseline_label,
)
from compliance_agent.gui.model.common import FAIL, GOOD, PLAIN, WARN, one_line, plural
from compliance_agent.scoring.rules import DEFAULT_SCORES, DEFAULT_WEIGHTS
from compliance_agent.services.rank import LatestRanking

TOPS: tuple[str, ...] = tuple(str(n) for n in range(2, 11))

STATUS_KINDS: tuple[tuple[str, str], ...] = (
    ("FULLY COMPLIANT", GOOD),
    ("COMPLIANT", GOOD),
    ("BEST AVAILABLE", WARN),
    ("REVIEW", WARN),
    ("UNREVIEWED", WARN),
    ("PARTIAL", FAIL),
    ("NO DATA", FAIL),
    ("LIBRARY NOT", FAIL),
)

RANK_SORT_BY: dict[str, str] = {"score": "score_n", "bar": "score_n", "star": "slot_n"}

PROVISIONAL_NOTE = (
    "* Provisional score: every scorable requirement was REVIEW, so REVIEW rows were scored as "
    "NOT STATED as a placeholder until decided."
)

SCORING_SCORE_KEYS: tuple[str, ...] = tuple(DEFAULT_SCORES.keys())
SCORING_WEIGHT_KEYS: tuple[str, ...] = tuple(DEFAULT_WEIGHTS.keys())


def parse_rank_settings_meta(rank_run: RankRun | None) -> dict[str, Any]:
    """Parse ``rank_run.settings_json`` safely into a dict."""
    if rank_run is None or not str(rank_run.settings_json or "").strip():
        return {}
    try:
        loaded = json.loads(rank_run.settings_json)
        return loaded if isinstance(loaded, dict) else {}
    except (ValueError, TypeError):
        return {}


def status_kind(status: str) -> str:
    """Map a product's ranking status banner prefix to ``GOOD`` / ``WARN`` / ``FAIL`` / ``PLAIN``."""
    # ported from legacy gui/model/rank.py status_kind
    s = (status or "").upper()
    return next((kind for prefix, kind in STATUS_KINDS if s.startswith(prefix)), PLAIN)


def score_text(score: float | None, *, provisional: bool = False) -> str:
    """Format score percentage cleanly (appending ``*`` for provisional all-REVIEW scores)."""
    if score is None:
        return ""
    suffix = " %*" if provisional else " %"
    return f"{score * 100:.1f}{suffix}"


def score_bar(score: float | None, width: int = 10) -> str:
    """Render an ASCII block bar for the Rank table (``██████░░░░``)."""
    # ported from legacy gui/model/rank.py score_bar
    if score is None:
        return ""
    filled = max(0, min(width, round(score * width)))
    return "█" * filled + "░" * (width - filled)


def _cell_item_label(cell: RankCellResult, *, include_mandatory: bool = True) -> str:
    label = f"{cell.display_id} {cell.attr_name}".strip()
    if include_mandatory and cell.req_priority.casefold() == "mandatory":
        return f"{label} (M)"
    return label


def _item_name(item: str) -> str:
    """Format ``'SB-A01 Screen size (M)'`` -> ``'Screen size (Mandatory)'`` for Why? bullets."""
    # ported from legacy gui/model/rank.py _item_name
    s = item.strip()
    head, _, rest = s.partition(" ")
    s = rest if rest and "-" in head else s
    return s[:-4] + " (Mandatory)" if s.endswith(" (M)") else s


def build_ranked_details(
    latest: LatestRanking,
    overrides: Sequence[Override] = (),
) -> list[dict[str, Any]]:
    """Build detailed product dicts from ``LatestRanking`` and active ``Override`` records."""
    if latest.rank_run is None or not latest.rows:
        return []

    meta = parse_rank_settings_meta(latest.rank_run)
    provisional_ids = {int(pid) for pid in (meta.get("provisional_product_ids") or ())}
    top_n = int(latest.rank_run.top_n)

    cells_by_prod: dict[int, list[RankCellResult]] = {}
    for cell in latest.cells:
        cells_by_prod.setdefault(cell.product_id, []).append(cell)

    ov_by_prod: dict[int, list[Override]] = {}
    for ov in overrides:
        ov_by_prod.setdefault(ov.product_id, []).append(ov)

    out: list[dict[str, Any]] = []
    for row in latest.rows:
        prod_cells = tuple(cells_by_prod.get(row.product_id, ()))
        prod_ovs = tuple(ov_by_prod.get(row.product_id, ()))

        mand_fail_items: list[str] = []
        other_fail_items: list[str] = []
        ns_items: list[str] = []
        review_items: list[str] = []
        for cell in prod_cells:
            outcome = cell.outcome.strip().upper()
            mandatory = cell.req_priority.casefold() == "mandatory"
            if outcome == "FAILS":
                if mandatory:
                    mand_fail_items.append(_cell_item_label(cell, include_mandatory=False))
                else:
                    other_fail_items.append(_cell_item_label(cell, include_mandatory=False))
            elif outcome == "NOT STATED":
                ns_items.append(_cell_item_label(cell))
            elif outcome == "REVIEW":
                review_items.append(_cell_item_label(cell))

        slot = f"Top {top_n}" if row.rank <= top_n else ""
        out.append(
            {
                "product_id": row.product_id,
                "rank": row.rank,
                "slot": slot,
                "model": row.model,
                "brand": row.brand,
                "score": row.score,
                "provisional": row.product_id in provisional_ids,
                "status": row.status,
                "mand_fails": row.mand_fails,
                "mand_ns": row.mand_ns,
                "fails": row.fails,
                "not_stated": row.not_stated,
                "review": row.review,
                "unreviewed": row.unreviewed,
                "mand_fail_items": mand_fail_items,
                "other_fail_items": other_fail_items,
                "ns_items": ns_items,
                "review_items": review_items,
                "overrides": prod_ovs,
                "cells": prod_cells,
            }
        )
    return out


def rank_row(d: Mapping[str, Any]) -> dict[str, Any]:
    """Convert a product detail dict into a sortable ``Table`` row dict."""
    # ported from legacy gui/model/rank.py rank_row
    provisional = bool(d.get("provisional"))
    score = d.get("score")
    return {
        "id": str(d["product_id"]),
        "product_id": d["product_id"],
        "rank": d["rank"],
        "star": "★" if d.get("slot") else "",
        "model": d["model"],
        "brand": d.get("brand", ""),
        "score": score_text(score, provisional=provisional),
        "bar": score_bar(score),
        "score_n": -1.0 if score is None else float(score),
        "status": d.get("status", ""),
        "kind": status_kind(str(d.get("status", ""))),
        "mand": int(d.get("mand_fails") or 0),
        "ns": int(d.get("not_stated") or 0),
        "review": int(d.get("review") or 0),
        "slot_n": 0 if d.get("slot") else 1,
        "_d": d,
    }


def baseline_rank_row(baseline: RankBaseline) -> dict[str, Any]:
    """Build the pinned non-ranked baseline row for a ``source='product'`` project."""
    return {
        "id": "__baseline__",
        "product_id": None,
        "rank": "",
        "star": "",
        "model": baseline_label(baseline.model),
        "brand": baseline.brand,
        "score": "",
        "bar": "",
        "score_n": None,
        "status": "",
        "kind": "baseline",
        "mand": "",
        "ns": "",
        "review": "",
        "slot_n": -1,
        "_pin_top": True,
        "_baseline": True,
        "_d": {"_baseline": True, "baseline": baseline},
    }


def why_text(d: Mapping[str, Any] | None) -> str:
    """Format the right-hand ``Why?`` explanation panel for one ranked product."""
    # ported from legacy gui/model/rank.py why_text
    if not d:
        return "Select a product to see why it placed where it did. Double-click a product to inspect or set overrides."
    if d.get("_baseline"):
        base: RankBaseline = d["baseline"]
        brand_part = f" ({base.brand})" if base.brand else ""
        n_vals = len(base.values)
        val_part = (
            f"{plural(n_vals, 'stated attribute')} from its datasheet became requirements."
            if n_vals
            else "Its stated datasheet specifications serve as the requirements."
        )
        return (
            f"{base.model}{brand_part} – Requested product (baseline)\n\n"
            f"{val_part}\n\n"
            "Baseline rows are shown only for comparison – they are never scored, ranked, or placed in Top N."
        )
    provisional = bool(d.get("provisional"))
    score_str = score_text(d.get("score"), provisional=provisional) or "–"
    lines = [
        f"#{d['rank']}  {d['model']}" + (f"  ({d['brand']})" if d.get("brand") else ""),
        f"Score {score_str} · {d.get('status', '')}"
        + (f" · in Compliance ({d['slot']})" if d.get("slot") else ""),
    ]
    if provisional:
        lines.append(PROVISIONAL_NOTE)
    lines.append("")

    mf = d.get("mand_fail_items") or []
    lines.append(f"Mandatory requirements missed ({len(mf)}):" if mf else "Misses no Mandatory requirement.")
    lines.extend(f"  • {_item_name(x)}" for x in mf)

    other = d.get("other_fail_items") or []
    if other:
        lines.extend(["", f"Other requirements failed ({len(other)}):"])
        lines.extend(f"  • {_item_name(x)}" for x in other)

    ns = d.get("ns_items") or []
    lines.extend(
        ["", f"Not stated in the datasheet ({len(ns)}) – ask the vendor:" if ns else "Every value is stated."]
    )
    lines.extend(f"  • {_item_name(x)}" for x in ns)

    rev_items = d.get("review_items") or []
    if rev_items or d.get("review"):
        n_rev = int(d.get("review") or len(rev_items))
        lines.extend(["", f"Needs reviewer decision / Override ({n_rev}):"])
        if rev_items:
            lines.extend(f"  • {_item_name(x)}" for x in rev_items)
        else:
            lines.append("  • Double-click this product (or click Overrides…) to set an outcome.")

    if d.get("unreviewed"):
        lines.extend(["", f"{d['unreviewed']} spec row(s) not reviewed yet (Review → Product specs)."])

    ovs: Sequence[Override] = d.get("overrides") or ()
    if ovs:
        cell_names = {c.target_key: f"{c.display_id} {c.attr_name}".strip() for c in (d.get("cells") or ())}
        lines.extend(["", f"Active reviewer overrides ({len(ovs)}):"])
        for ov in ovs:
            target = cell_names.get(ov.target_key, ov.target_key)
            note_part = f" – note: {one_line(ov.note, 140)}" if ov.note else ""
            lines.append(f"  • {target} → {ov.result}{note_part}")
    return "\n".join(lines)


def not_stated_list(d: Mapping[str, Any] | None, project: str = "") -> str:
    """Format the clipboard bullet list of ``NOT STATED`` requirements to send to a vendor."""
    # ported from legacy gui/model/rank.py not_stated_list
    if not d or not d.get("ns_items"):
        return ""
    head = f"{d['model']} – values not stated in the datasheet" + (f" (for {project})" if project else "") + ":"
    return "\n".join([head] + [f"- {_item_name(x)}" for x in d["ns_items"]])


def rank_button_text(n: int) -> str:
    """Label for the primary Rank action button."""
    return f"Rank {plural(n, 'selected product')}"


def rank_notes(
    latest: LatestRanking | None,
    ticked: int,
    total: int,
    *,
    has_provisional: bool = False,
) -> list[str]:
    """Build concise status notes shown inside the Rank controls card."""
    out: list[str] = []
    if total and ticked < total:
        out.append(f"{ticked} of {total} product(s) ticked on step 2 Products – only these are ranked.")
    elif total == 0:
        out.append("No products in this category yet – add and import datasheets on step 2 Products first.")
    if latest is None or latest.rank_run is None:
        out.append("Not ranked yet – choose Top N / Rank order and click Rank.")
    elif has_provisional:
        out.append(PROVISIONAL_NOTE)
    return out


def stale_banner_text(staleness: StalenessInfo | None) -> str:
    """Return warning text when data/overrides/scoring changed after the latest ranking."""
    if staleness is None or not staleness.is_stale:
        return ""
    reasons = "; ".join(staleness.reasons) if staleness.reasons else "project data changed"
    return f"Ranking snapshot is out of date ({reasons}) – click Rank again to update scores and reports."


def open_checks_banner_text(open_checks: Sequence[str]) -> str:
    """Return warning text when a project still has open ``CHECK:`` items."""
    n = len(open_checks)
    if not n:
        return ""
    preview = "; ".join(one_line(x, 80) for x in open_checks[:2])
    more = f" (+{n - 2} more)" if n > 2 else ""
    return (
        f"{plural(n, 'requirement')} still flagged CHECK ({preview}{more}) – "
        "confirm in Review or re-run AI before sending a client report."
    )


def pending_target_banner_text(pending_target: Sequence[PendingSpecItem]) -> str:
    """Return warning text when a ``source='product'`` target product still has unreviewed specs."""
    n = len(pending_target)
    if not n:
        return ""
    preview = "; ".join(f"{item.attr_id} {item.attr_name}" for item in pending_target[:2])
    more = f" (+{n - 2} more)" if n > 2 else ""
    return (
        f"Requested product has {plural(n, 'unreviewed spec row')} ({preview}{more}) – "
        "review its specs in step 3 before sending a client report."
    )


def override_cell_rows(
    cells: Sequence[RankCellResult],
    overrides: Sequence[Override],
) -> list[dict[str, Any]]:
    """Build sortable ``Table`` rows for ``OverridesDialog``."""
    by_key = {ov.target_key: ov for ov in overrides}
    out: list[dict[str, Any]] = []
    for cell in cells:
        ov = by_key.get(cell.target_key)
        note = ov.note if ov is not None else ""
        if ov is not None:
            ov_text = ov.result
        elif cell.overridden:
            ov_text = f"{cell.outcome} (ranked)"
        else:
            ov_text = ""
        req_text = cell.req_value_text + (f" {cell.unit}" if cell.unit and cell.req_value_text else "")
        spec_text = cell.spec_value_text or "Not stated"
        out.append(
            {
                "id": cell.target_key,
                "target_key": cell.target_key,
                "attr": f"{cell.display_id}  {cell.attr_name}".strip(),
                "priority": cell.req_priority,
                "req": req_text,
                "spec": spec_text,
                "outcome": cell.outcome,
                "override": ov_text,
                "note": one_line(note, 120),
                "_cell": cell,
                "_ov": ov,
            }
        )
    return out


def validate_override_input(result: str, note: str = "") -> list[str]:
    """Validate an override outcome selection before saving."""
    clean = (result or "").strip().upper()
    if clean not in ALLOWED_OVERRIDES:
        return [f"Override outcome must be one of: {', '.join(ALLOWED_OVERRIDES)}."]
    return []


def validate_scoring_inputs(
    score_texts: Mapping[str, str],
    weight_texts: Mapping[str, str],
) -> tuple[dict[str, float], list[str]]:
    """Parse and validate ``ScoringDialog`` score (0..1) and priority weight (>= 0) entries."""
    parsed: dict[str, float] = {}
    problems: list[str] = []

    for key in SCORING_SCORE_KEYS:
        raw = str(score_texts.get(key, "")).strip()
        try:
            val = float(raw)
        except ValueError:
            problems.append(f"Score {key}: enter a number between 0 and 1 (got {raw!r}).")
            continue
        if not math.isfinite(val) or not (0.0 <= val <= 1.0):
            problems.append(f"Score {key}: must be between 0.0 and 1.0 (got {val:g}).")
            continue
        parsed[key] = val

    for key in SCORING_WEIGHT_KEYS:
        raw = str(weight_texts.get(key, "")).strip()
        try:
            val = float(raw)
        except ValueError:
            problems.append(f"Weight {key}: enter a non-negative number (got {raw!r}).")
            continue
        if not math.isfinite(val) or val < 0.0:
            problems.append(f"Weight {key}: cannot be negative (got {val:g}).")
            continue
        parsed[key] = val

    return parsed, problems


def scoring_diffs(
    current: ScoringSettings,
    parsed: Mapping[str, float],
) -> list[tuple[str, float]]:
    """Return only scoring/weight entries that changed relative to ``current``."""
    diffs: list[tuple[str, float]] = []
    for key in SCORING_SCORE_KEYS:
        if key in parsed and abs(parsed[key] - float(current.scores.get(key, 0.0))) > 1e-12:
            diffs.append((key, float(parsed[key])))
    for key in SCORING_WEIGHT_KEYS:
        if key in parsed and abs(parsed[key] - float(current.weights.get(key, 0.0))) > 1e-12:
            diffs.append((key, float(parsed[key])))
    return diffs


def client_export_gate(
    latest: LatestRanking | None,
    open_checks: Sequence[str],
    pending_target_specs: Sequence[PendingSpecItem] = (),
) -> tuple[bool, bool, str]:
    """Evaluate B-14 open-CHECK, unreviewed target/listed specs, and stale-snapshot gates before export.

    Returns ``(has_unchecked, is_stale, explanation)``. Empty explanation means ready to export.
    """
    has_checks = bool(open_checks)
    has_target_pending = bool(pending_target_specs)
    top_n = max(1, int(latest.rank_run.top_n)) if (latest and latest.rank_run) else 0
    unreviewed_listed = (
        [r for r in latest.rows[:top_n] if r.unreviewed > 0]
        if (latest and latest.rank_run)
        else []
    )
    has_unreviewed_listed = bool(unreviewed_listed)
    no_data_listed = (
        [r for r in latest.rows[:top_n] if r.status.strip().upper() == "NO DATA"]
        if (latest and latest.rank_run)
        else []
    )
    has_no_data_listed = bool(no_data_listed)
    has_unchecked = has_checks or has_target_pending or has_unreviewed_listed or has_no_data_listed
    is_stale = bool(latest and latest.staleness.is_stale)
    if not has_unchecked and not is_stale:
        return False, False, ""

    parts: list[str] = []
    if has_checks:
        bullets = "\n".join(f"• {one_line(item, 140)}" for item in open_checks[:8])
        if len(open_checks) > 8:
            bullets += f"\n• … and {len(open_checks) - 8} more"
        parts.append(
            f"{plural(len(open_checks), 'open CHECK requirement')} still need human confirmation:\n{bullets}"
        )
    if has_target_pending:
        bullets = "\n".join(
            f"• {item.attr_id} {item.attr_name}: {item.value_text or 'Not stated'}"
            for item in pending_target_specs[:8]
        )
        if len(pending_target_specs) > 8:
            bullets += f"\n• … and {len(pending_target_specs) - 8} more"
        parts.append(
            f"The requested product still has {plural(len(pending_target_specs), 'unreviewed spec row')}:\n{bullets}"
        )
    if has_unreviewed_listed:
        bullets = "\n".join(
            f"• {r.model}: {plural(r.unreviewed, 'unreviewed spec row')}"
            for r in unreviewed_listed[:8]
        )
        if len(unreviewed_listed) > 8:
            bullets += f"\n• … and {len(unreviewed_listed) - 8} more"
        parts.append(
            f"{plural(len(unreviewed_listed), 'listed product')} in the Top {top_n} report still "
            f"have unreviewed spec values:\n{bullets}"
        )
    if has_no_data_listed:
        bullets = "\n".join(
            f"• {r.model}: NO DATA (no stated values for the scored requirements)"
            for r in no_data_listed[:8]
        )
        if len(no_data_listed) > 8:
            bullets += f"\n• … and {len(no_data_listed) - 8} more"
        parts.append(
            f"{plural(len(no_data_listed), 'listed product')} in the Top {top_n} report "
            f"has no stated data:\n{bullets}"
        )
    if is_stale and latest is not None:
        reasons = "; ".join(latest.staleness.reasons) or "project data changed"
        parts.append(f"The latest ranking snapshot is out of date ({reasons}).")

    if has_checks:
        parts.append(
            "You can open Review → Client requirements to confirm them, re-run AI on CHECK rows, "
            "or export anyway (with open-CHECK warnings)."
        )
    elif has_target_pending:
        parts.append(
            "Open Review → Product specs to confirm the requested product's values first, "
            "or export anyway (the project will not be marked Reported)."
        )
    elif has_unreviewed_listed:
        parts.append(
            "Open Review → Product specs to confirm those listed products' values first, "
            "or export anyway (the project will not be marked Reported)."
        )
    elif has_no_data_listed:
        parts.append(
            "Untick those NO DATA products on step 2 Products or import/review their specs first, "
            "or export anyway (the project will not be marked Reported)."
        )
    else:
        parts.append(
            "Run Rank again first so the report reflects the latest scores and overrides, or export anyway."
        )
    return has_unchecked, is_stale, "\n\n".join(parts)
