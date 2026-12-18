"""Pure-Python GUI model for New Project, TypedTable, and New Category helpers.

# ported from legacy gui/model/new_project.py
ZERO tkinter imports so all validation, hints, and row conversions can be tested without a display.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from compliance_agent.domain import (
    NUMERIC_CHECKS,
    PRIORITIES,
    Attribute,
    Requirement,
    TypedRequirementInput,
)
from compliance_agent.gui.model.common import NO_CHANGE, fmt_value, plural
from compliance_agent.services.categories import default_prefix
from compliance_agent.services.projects import StagedClientPdf
from compliance_agent.services.review import CategoryCatalogue
from compliance_agent.validate.client import RULE_WORDS
from compliance_agent.validate.numbers import fmt_num

RANGE_CHECKS: tuple[str, ...] = ("RANGE", "COVERS")
TYPED_PRIORITIES: tuple[str, ...] = ("", *PRIORITIES)

CHECK_HINTS: dict[str, str] = {
    "MIN": "type the smallest value the client accepts in Requirement",
    "MAX": "type the largest value the client accepts in Requirement",
    "RANGE": "Requirement = the lowest, Up to = the highest value the client accepts",
    "COVERS": (
        "the range the product must cover: Requirement = from, Up to = to "
        "(Up to empty = it must include Requirement)"
    ),
    "YESNO": "Yes if the client requires it, No if the client doesn't want it",
    "CONTAINS": "a word the product's value must contain (e.g. Android)",
    "MANUAL": "free text – a person compares it",
}

GENERIC_EXAMPLE: dict[str, str] = {
    "MIN": 'a number – for "at least 75 inch" type 75',
    "MAX": 'a number – for "at most 30 kg" type 30',
    "RANGE": 'two numbers – for "between 10 and 20" type 10 and 20 in Up to',
    "COVERS": 'two numbers – for "100–240 V" type 100 and 240 in Up to',
    "YESNO": "Yes",
    "CONTAINS": "a word, e.g. Android",
    "MANUAL": "the client's words",
}


@dataclass(frozen=True)
class LibraryChoice:
    """One active Library attribute formatted for typed-requirement dropdowns."""

    attr_id: str
    name: str
    unit: str
    check_type: str
    default_priority: str
    look_for: str
    label: str


def rule_for(check: str) -> str:
    """Convert ``MIN`` -> ``'at least'``, etc."""
    key = (check or "").upper()
    return RULE_WORDS.get(key, check or "")


def library_choices(attributes: Sequence[Attribute]) -> list[LibraryChoice]:
    """Build ``LibraryChoice`` entries from active Library attributes."""
    out: list[LibraryChoice] = []
    for attr in attributes:
        if attr.retired_in is not None:
            continue
        label = f"{attr.name} ({attr.unit})  [{attr.attr_id}]" if attr.unit else f"{attr.name}  [{attr.attr_id}]"
        out.append(
            LibraryChoice(
                attr_id=attr.attr_id,
                name=attr.name,
                unit=attr.unit,
                check_type=attr.check_type,
                default_priority=attr.default_priority,
                look_for=attr.look_for,
                label=label,
            )
        )
    return out


def _number(v: object) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def value_examples(catalogue: CategoryCatalogue | None) -> dict[str, tuple[str, int]]:
    """Build ``{attr_id: (example_text, product_count)}`` from stated product specs."""
    if catalogue is None:
        return {}
    out: dict[str, tuple[str, int]] = {}
    for attr in catalogue.attributes:
        code = attr.attr_id.upper()
        specs = [
            prod.specs_by_attr_id.get(code)
            for prod in catalogue.products
        ]
        stated_specs = [
            sv
            for sv in specs
            if sv is not None and sv.stated and sv.value_text.strip()
            and sv.value_text.strip().casefold() != "not stated"
        ]
        if not stated_specs:
            continue
        unit = f" {attr.unit}" if attr.unit else ""
        if attr.check_type in NUMERIC_CHECKS:
            nums: list[float] = []
            for sv in stated_specs:
                if sv.num is not None:
                    nums.append(sv.num)
                if sv.num2 is not None:
                    nums.append(sv.num2)
                if sv.num is None and sv.num2 is None:
                    n = _number(sv.value_text)
                    if n is not None:
                        nums.append(n)
            if not nums:
                continue
            lo, hi = min(nums), max(nums)
            text = f"{fmt_num(lo)}{unit}" if lo == hi else f"{fmt_num(lo)}–{fmt_num(hi)}{unit}"
        else:
            seen: list[str] = []
            seen_cf: set[str] = set()
            for sv in stated_specs:
                t = sv.value_text.strip()
                if t.casefold() not in seen_cf:
                    seen_cf.add(t.casefold())
                    seen.append(t)
            text = ", ".join(seen[:3]) + (" …" if len(seen) > 3 else "")
        out[code] = (text, len(stated_specs))
    return out


def attribute_hint(
    choice: LibraryChoice | None,
    examples: Mapping[str, tuple[str, int]] | None = None,
) -> str:
    """Return the two-line hint shown beneath ``TypedTable`` for ``choice``."""
    if choice is None:
        return (
            "Double-click a row for a form: pick the attribute from the Library (type a few letters to narrow the "
            "list), then type the Requirement. Priority empty = the Library's default."
        )
    check = choice.check_type.upper()
    unit = f", unit: {choice.unit}" if choice.unit else ""
    what = CHECK_HINTS.get(check, "the value the client asks for")
    head = f"{choice.name} – rule: {rule_for(check)}{unit}. {what[:1].upper()}{what[1:]}."
    ex = (examples or {}).get(choice.attr_id.upper())
    if ex:
        text, count = ex
        who = "your product" if count == 1 else f"your {count} products"
        tail = f"Example – {who}: {text}."
    elif choice.look_for.strip():
        tail = f"Example – the Library's \"What to look for\": {choice.look_for.strip()}"
    else:
        tail = f"Example – {GENERIC_EXAMPLE.get(check, 'the value the client asks for')}."
    return f"{head}\n{tail}"


def typed_table_row(
    n: int,
    row: Mapping[str, object],
    choices: Sequence[LibraryChoice] = (),
) -> dict[str, str]:
    """Normalize one editable row dictionary for ``TypedTable``."""
    by_label = {c.label: c for c in choices}
    attr_label = str(row.get("attr") or "")
    choice = by_label.get(attr_label)
    return {
        "id": str(n),
        "attr": attr_label,
        "rule": rule_for(choice.check_type) if choice else str(row.get("rule") or ""),
        "value": str(row.get("value") or ""),
        "value2": str(row.get("value2") or ""),
        "priority": str(row.get("priority") or ""),
    }


def typed_rows_from_requirements(
    reqs: Sequence[Requirement],
    choices: Sequence[LibraryChoice],
) -> list[dict[str, str]]:
    """Convert a typed project's saved ``Requirement`` rows back into ``TypedTable`` rows."""
    by_id = {c.attr_id.upper(): c for c in choices}
    out: list[dict[str, str]] = []
    for idx, req in enumerate(reqs, start=1):
        code = (req.attr_id or req.display_id).upper()
        choice = by_id.get(code)
        check = choice.check_type if choice else req.check_type
        if check.upper() in RANGE_CHECKS and req.num is not None:
            val1 = fmt_value(req.num)
            val2 = fmt_value(req.num2)
        else:
            val1 = req.value_text
            val2 = fmt_value(req.num2) if req.num2 is not None else ""
        out.append(
            {
                "id": str(idx),
                "attr": choice.label if choice else req.display_id,
                "rule": rule_for(check),
                "value": val1,
                "value2": val2,
                "priority": req.priority,
            }
        )
    return out


def typed_rows_for_service(
    rows: Sequence[Mapping[str, object]],
    choices: Sequence[LibraryChoice],
) -> list[TypedRequirementInput]:
    """Convert ``TypedTable`` rows to ``TypedRequirementInput`` list (drops completely blank rows)."""
    by_label = {c.label: c.attr_id for c in choices}
    out: list[TypedRequirementInput] = []
    for row in rows:
        if not any(str(row.get(k) or "").strip() for k in ("attr", "value", "value2", "priority")):
            continue
        raw_attr = str(row.get("attr") or "").strip()
        attr_id = by_label.get(raw_attr, raw_attr)
        val = str(row.get("value") or "").strip()
        val2 = str(row.get("value2") or "").strip() or None
        prio = str(row.get("priority") or "").strip()
        out.append(TypedRequirementInput(attr_id=attr_id, value=val, value2=val2, priority=prio))
    return out


def pdf_status(staged: StagedClientPdf | None, provider: str = "") -> str:
    """Return the status text shown below ``Choose PDF...`` on New Project."""
    if staged is None:
        return "No PDF chosen."
    if staged.redacted:
        return f"{staged.name}.pdf – already redacted: it goes straight to mapping."
    dest = f" to {provider}" if provider else ""
    return (
        f"{staged.name}.pdf – will be redacted on this laptop first: the preview opens and you confirm before "
        f"anything is sent{dest}."
    )


@dataclass(frozen=True)
class ProductTargetChoice:
    """One catalogue product formatted for the New Project ``From a product`` picker."""

    product_id: int
    model: str
    brand: str
    status: str
    stated_scorable: int
    pending_specs: int
    label: str


def product_target_choices(catalogue: CategoryCatalogue | None) -> list[ProductTargetChoice]:
    """Build sorted ``ProductTargetChoice`` entries for all products in ``catalogue``."""
    if catalogue is None:
        return []
    scorable_ids = {
        a.attr_id.upper()
        for a in catalogue.attributes
        if a.retired_in is None and a.check_type.upper() != "MANUAL"
    }
    out: list[ProductTargetChoice] = []
    for row in catalogue.products:
        prod = row.summary.product
        stated = 0
        pending = 0
        for code in scorable_ids:
            sv = row.specs_by_attr_id.get(code)
            if sv is None:
                continue
            if sv.stated and sv.value_text.strip() and sv.value_text.strip().casefold() != "not stated":
                stated += 1
            if sv.review == "pending":
                pending += 1
        brand_part = f" ({prod.brand})" if prod.brand.strip() else ""
        ref_tag = " [Reference only]" if prod.status == "reference_only" else ""
        label = f"{prod.model}{brand_part}{ref_tag}"
        out.append(
            ProductTargetChoice(
                product_id=prod.id,
                model=prod.model,
                brand=prod.brand,
                status=prod.status,
                stated_scorable=stated,
                pending_specs=pending,
                label=label,
            )
        )
    out.sort(key=lambda c: c.model.casefold())
    return out


def filter_product_target_choices(
    choices: Sequence[ProductTargetChoice],
    query: str,
) -> list[ProductTargetChoice]:
    """Filter ``ProductTargetChoice`` items by all typed words across model, brand, and label."""
    words = (query or "").casefold().split()
    if not words:
        return list(choices)
    out: list[ProductTargetChoice] = []
    for c in choices:
        hay = f"{c.model} {c.brand} {c.label}".casefold()
        if all(w in hay for w in words):
            out.append(c)
    return out


def default_product_project_name(model_name: str) -> str:
    """Return the default project name ``'<model> equivalent'`` for a target product."""
    clean = (model_name or "").strip()
    return f"{clean} equivalent" if clean else ""


def filtered_product_selection(
    choices: Sequence[ProductTargetChoice],
    query: str,
    current_label: str,
) -> tuple[list[ProductTargetChoice], str, ProductTargetChoice | None]:
    """Return ``(filtered_choices, next_label, selected_choice)`` after applying ``query``."""
    filtered = filter_product_target_choices(choices, query)
    labels = [c.label for c in filtered]
    next_label = current_label if current_label in labels else (labels[0] if labels else "")
    selected = next((c for c in choices if c.label == next_label), None)
    return filtered, next_label, selected


def product_target_footer_note(choice: ProductTargetChoice | None) -> str:
    """Return the bottom-bar helper note for ``From a product`` mode."""
    if choice is None:
        return "Pick a product from the catalogue or click Add datasheet…"
    if choice.stated_scorable <= 0:
        return f"{choice.model} has no stated scorable specs yet."
    return (
        f"Uses {choice.model}'s {choice.stated_scorable} stated attribute(s) as requirements "
        "– saved without another AI call."
    )


def product_target_status(choice: ProductTargetChoice | None) -> str:
    """Return the plain-English helper note beneath the ``From a product`` picker."""
    if choice is None:
        return "Pick a product from the catalogue, or click Add datasheet… to import one."
    if choice.stated_scorable <= 0:
        return (
            f"{choice.model} has no stated scorable specs yet – review or import its datasheet before creating "
            "a product-target project."
        )
    msg = (
        f"{choice.model}: {plural(choice.stated_scorable, 'stated attribute')} from its datasheet "
        "will become this project's requirements."
    )
    if choice.pending_specs > 0:
        msg += f" ({plural(choice.pending_specs, 'spec row')} still pending review in step 3.)"
    return msg


# ---- New category helpers (shared with Step 7.4)
def category_slug(label: str) -> str:
    """Convert ``'Document camera'`` to ``'document-camera'``."""
    return re.sub(r"[^a-z0-9]+", "-", (label or "").casefold()).strip("-")[:31]


def default_id_prefix(slug: str) -> str:
    """Derive a default 2-3 letter uppercase ID prefix from a slug."""
    return default_prefix(slug) if slug else ""


def datasheet_rows(paths: Sequence[Path | str]) -> list[dict[str, str]]:
    """Build rows for the New Category datasheet list (file, product stem, inferred brand)."""
    out: list[dict[str, str]] = []
    for item in paths:
        p = Path(item)
        brand = (p.stem.split() or [p.stem])[0]
        out.append({"id": str(p), "file": p.name, "product": p.stem, "brand": brand})
    return out


def new_category_problems(
    label: str,
    slug: str,
    prefix: str,
    source: str,
    pdfs: Sequence[object],
    typed: str,
    sheets: Sequence[object],
    existing: Sequence[str],
) -> list[str]:
    """Return missing/invalid items preventing New Category from running (empty = ready)."""
    out: list[str] = []
    if not (label or "").strip():
        out.append("type the category's name (A)")
    elif not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,30}", slug or ""):
        out.append("short name: 2–31 lower-case letters, digits, - or _ (A)")
    elif slug.casefold() in [e.casefold() for e in existing]:
        out.append(f"a category called {slug!r} already exists (A)")
    if not re.fullmatch(r"[A-Za-z]{2,3}", prefix or ""):
        out.append("ID prefix: 2–3 letters (A)")
    if source == "pdf" and not pdfs:
        out.append("choose the client's requirement PDF (B)")
    if source == "typed" and len([ln for ln in (typed or "").splitlines() if ln.strip()]) < 3:
        out.append("type at least 3 requirements, one per line (B)")
    if not sheets:
        out.append("add at least one product datasheet (C)")
    return out


def brands_note(sheets: Sequence[Mapping[str, str]], limit: int = 4) -> str:
    """Summarize distinct inferred brands among staged datasheets for New Category."""
    brands = sorted({r["brand"] for r in sheets}, key=str.casefold)
    if not brands:
        return "No datasheets yet."
    sent = min(len(brands), limit)
    return (
        f"{len(sheets)} datasheet(s), {len(brands)} brand(s): {', '.join(brands)}. "
        f"One datasheet per brand ({sent}) goes to the AI model with the requirements, to learn the datasheets' wording."
    )


NEW_CATEGORY_DONE = (
    "The category {label} is set up in SQLite with its draft Library ({rows} attributes, {flagged} flagged by the script).\n\n"
    "Next:\n"
    "1. Check every Library row on Review → Library.\n"
    "2. Click Mark Library reviewed (until then, mapping a client document is blocked). "
    "The window can then create a project from the client requirements you staged here.\n"
    "3. Go to Products → Import datasheets, then Review and Rank."
)


def library_review_text(reviewed: bool, flagged: int, kept: int) -> str:
    """Build the status banner at the top of Review -> Library."""
    if reviewed:
        kept_note = f", {kept} marked {NO_CHANGE}" if kept else ""
        return (
            f"Library reviewed. {flagged} row(s) still flagged by the last check{kept_note}. "
            "Editing AI-visible fields bumps the Library version and clears the review mark."
        )
    return (
        "Library NOT reviewed yet – mapping client documents is blocked. Check the flagged rows and edit "
        "any attribute as needed, then click Mark Library reviewed."
    )
