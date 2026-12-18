"""Pure-Python GUI model for Review (Product specs, Client requirements, Library) and Fix/Attribute forms.

# ported from legacy gui/model/review.py and readers.py
ZERO tkinter imports so every helper, filter, form, and validation check can be tested without a display.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from compliance_agent.domain import (
    AI_VISIBLE_ATTR_FIELDS,
    CHECK_TYPES,
    LIBRARY_PRIORITIES,
    PRIORITIES as DOMAIN_PRIORITIES,
    UNSET,
    Attribute,
    CheckFix,
    LibraryMark,
    PendingSpecItem,
    Requirement,
    SpecDecision,
)
from compliance_agent.gui.model.common import NO_CHANGE, fmt_value, one_line
from compliance_agent.gui.model.new_project import (
    CHECK_HINTS,
    RANGE_CHECKS,
    LibraryChoice,
    attribute_hint,
    rule_for,
)
from compliance_agent.services.library import LibraryCheckResult
from compliance_agent.validate.library_checks import FIELDS, NONE, parse_fix
from compliance_agent.validate.numbers import cell_value

# ---------------------------------------------------------------- Shared parsers
CHECK_PREFIX = "CHECK:"


def split_list(text: str, sep: str = ";") -> list[str]:
    """Split ``text`` on ``sep`` while ignoring separators inside brackets/parens."""
    # ported from legacy readers.split_list
    out: list[str] = []
    depth = 0
    cur = ""
    for ch in text or "":
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return [x for x in out if x]


def reason_group(reason: str) -> str:
    """Shorten a review reason into its group heading for the Review -> Product specs filter table."""
    # ported from legacy readers.reason_group
    s = re.sub(r"\s*\([^)]*\)", "", reason or "").strip()
    s = re.split(r"\s+[–—-]\s+|:", s, maxsplit=1)[0].strip()
    s = re.sub(r"\b(mentions|returned)\b.*$", r"\1 …", s)
    return s or "(no reason recorded)"


def split_check_note(note: str) -> tuple[list[str], str]:
    """Parse ``'CHECK: a; b | model note'`` into ``(['a', 'b'], 'model note')``."""
    # ported from legacy readers.split_note
    s = (note or "").strip()
    if not s.upper().startswith(CHECK_PREFIX):
        return [], s
    s = s[len(CHECK_PREFIX) :].strip()
    flags, _, rest = s.partition(" | ")
    return split_list(flags), rest.strip()


def examples_from_spec_values(raw: Mapping[str, Sequence[str]] | None) -> dict[str, tuple[str, int]]:
    """Convert ``services.projects.example_spec_values()`` output for ``attribute_hint()``."""
    out: dict[str, tuple[str, int]] = {}
    for code, vals in (raw or {}).items():
        clean = [str(v).strip() for v in vals if str(v).strip()]
        if clean:
            out[code.upper()] = (", ".join(clean), len(clean))
    return out


# ---------------------------------------------------------------- Product specs tab
DECISIONS: tuple[str, ...] = ("", "OK", "Fix", "Not stated")
DECISION_LABELS: dict[str, str] = {
    "": "(not decided – stays Pending)",
    "OK": "OK – the value is right",
    "Fix": "Fix – type the right value below",
    "Not stated": "Not stated – the datasheet doesn't give it",
}
ALL_GROUPS = "(all reasons)"
ALL_MODELS = "(all products)"

SPEC_TIPS: dict[str, str] = {
    "model": "The product (its datasheet's file name). Double-click a row for the Edit form.",
    "attribute": "The Library attribute this value is for.",
    "value": "The value the AI read from the datasheet.",
    "decision": "Your decision: OK, Fix (with a new value) or Not stated. Empty = not decided yet.",
    "new_value": "The right value, for Fix.",
}


def pending_spec_row(item: PendingSpecItem) -> dict[str, Any]:
    """Convert one ``PendingSpecItem`` from SQLite into the normalized dict used by Review."""
    reasons = split_list(item.why)
    groups = [reason_group(x) for x in reasons] or ["(no reason recorded)"]
    return {
        "spec_value_id": item.spec_value_id,
        "product_id": item.product_id,
        "model": item.model,
        "id": item.attr_id.upper(),
        "attribute": item.attr_name,
        "check": item.check_type.upper(),
        "unit": item.unit,
        "value": item.value_text,
        "source": item.source,
        "page": item.page,
        "quote": item.quote,
        "why": item.why,
        "reasons": reasons,
        "groups": groups,
    }


def spec_key(row: Mapping[str, Any]) -> tuple[str, str]:
    """Return canonical ``(model, attr_id)`` key matching ``apply_spec_decisions``."""
    return str(row["model"]).casefold(), str(row["id"]).casefold()


def spec_groups(rows: Sequence[dict[str, Any]], model_filter: str = "") -> list[dict[str, Any]]:
    """Group pending spec rows by their first reason (largest group first)."""
    # ported from legacy gui/model/review.py spec_groups
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if model_filter and model_filter != ALL_MODELS and r["model"] != model_filter:
            continue
        first_group = r["groups"][0] if r.get("groups") else "(no reason recorded)"
        groups.setdefault(first_group, []).append(r)
    out = [{"id": g, "group": g, "rows": rs, "count": len(rs)} for g, rs in groups.items()]
    return sorted(out, key=lambda g: (-g["count"], g["group"].casefold()))


def spec_group_rows(
    groups: Sequence[Mapping[str, Any]],
    decisions: Mapping[tuple[str, str], Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Build rows for the top reasons-group summary table."""
    out: list[dict[str, Any]] = [
        {
            "id": ALL_GROUPS,
            "group": ALL_GROUPS,
            "count": sum(int(g["count"]) for g in groups),
            "decided": sum(
                1
                for g in groups
                for r in g["rows"]
                if decisions.get(spec_key(r), {}).get("decision")
            ),
        }
    ]
    for g in groups:
        out.append(
            {
                "id": g["id"],
                "group": g["group"],
                "count": g["count"],
                "decided": sum(1 for r in g["rows"] if decisions.get(spec_key(r), {}).get("decision")),
            }
        )
    return out


def spec_table_row(r: dict[str, Any], d: Mapping[str, Any] | None) -> dict[str, Any]:
    """Build one editable row dict for the Product specs table (keyed by ``spec_value_id``)."""
    d = d or {}
    val = r.get("value")
    unit = f" {r['unit']}" if r.get("unit") and val not in (None, "", "Not stated") else ""
    return {
        "id": str(r["spec_value_id"]),
        "spec_value_id": r["spec_value_id"],
        "model": r["model"],
        "attribute": f"{r['id']}  {r['attribute']}",
        "value": fmt_value(val) + unit,
        "quote": one_line(r.get("quote")) or "(no quote)",
        "decision": d.get("decision", ""),
        "new_value": d.get("value", ""),
        "_row": r,
    }


def spec_detail(r: Mapping[str, Any] | None) -> str:
    """Format detailed explanation, source, and full quote beneath the Product specs table."""
    # ported from legacy gui/model/review.py spec_detail
    if not r:
        return "Select a row to see why it needs checking. Double-click it for the form; Open datasheet opens the PDF."
    unit_part = f", {r['unit']}" if r.get("unit") else ""
    lines = [
        f"{r['model']} – {r['id']} {r['attribute']} ({r.get('check') or '?'}{unit_part}): {fmt_value(r.get('value'))}",
        "Why: " + ("; ".join(r.get("reasons") or ()) or "(no reason recorded)"),
    ]
    if r.get("quote"):
        lines.append(f"Quote: “{one_line(r['quote'])}”")
    if r.get("source"):
        lines.append(f"Source: {one_line(r['source'], 300)}")
    return "\n".join(lines)


def spec_form(r: Mapping[str, Any], d: Mapping[str, Any] | None) -> tuple[str, str, list[dict[str, Any]]]:
    """Build ``(title, note, fields)`` for ``EditRowDialog`` on a Product specs row."""
    # ported from legacy gui/model/review.py spec_form
    d = d or {}
    note = (
        spec_detail(r)
        + "\n\nOK = the value is right · Fix = type the right value · Not stated = the datasheet "
        "doesn't give it (Open datasheet opens the PDF)."
    )
    unit = f" ({r['unit']})" if r.get("unit") else ""
    fields = [
        {
            "key": "decision",
            "label": "Decision",
            "value": DECISION_LABELS.get(str(d.get("decision", "")), ""),
            "choices": list(DECISION_LABELS.values()),
        },
        {
            "key": "new_value",
            "label": f"New value{unit}",
            "value": d.get("value", ""),
            "hint": (
                f"Only for Fix. Rule: {rule_for(str(r.get('check') or ''))}"
                + (f", unit {r['unit']}" if r.get("unit") else "")
                + " – a number for at least / at most, Yes or No for Yes / No."
            ),
        },
    ]
    return f"Check {r['model']} – {r['attribute']}", note, fields


def set_spec_decision(
    decisions: dict[tuple[str, str], dict[str, str]],
    r: Mapping[str, Any],
    decision: str,
    value: object = None,
) -> None:
    """Update unsaved ``decisions`` map; typing a new value automatically selects ``Fix``."""
    # ported from legacy gui/model/review.py set_spec_decision
    k = spec_key(r)
    if value is not None and str(value).strip() and decision in ("", "OK"):
        decision = "Fix"
    if not decision:
        decisions.pop(k, None)
        return
    entry: dict[str, str] = {"decision": decision}
    if decision == "Fix":
        existing_val = decisions.get(k, {}).get("value", "")
        entry["value"] = str(value if value is not None else existing_val).strip()
    decisions[k] = entry


def spec_form_result(
    r: Mapping[str, Any],
    out: Mapping[str, str],
    decisions: dict[tuple[str, str], dict[str, str]],
) -> None:
    """Apply changed fields from ``EditRowDialog`` back into ``decisions``."""
    label_to = {v: k for k, v in DECISION_LABELS.items()}
    cur = decisions.get(spec_key(r), {})
    dec = label_to.get(out.get("decision", ""), cur.get("decision", "")) if "decision" in out else cur.get("decision", "")
    val = out.get("new_value", cur.get("value"))
    if val is not None and str(val).strip() and dec in ("", "OK"):
        dec = "Fix"
    set_spec_decision(decisions, r, dec, val if dec == "Fix" else None)


def spec_changed(row: Mapping[str, Any]) -> bool:
    """Return True when a Product specs table row has an unsaved decision."""
    return bool(row.get("decision"))


def decided_text(n_decided: int, n_rows: int, what: str = "rows") -> str:
    """Format progress text for the Product specs SaveBar."""
    if not n_rows:
        return ""
    return f"Decided {n_decided} of {n_rows} {what} · undecided rows stay as they are"


def spec_decisions(
    rows: Sequence[Mapping[str, Any]],
    decisions: Mapping[tuple[str, str], Mapping[str, Any]],
) -> tuple[list[SpecDecision], list[str]]:
    """Convert unsaved ``decisions`` into ``SpecDecision`` objects and validate ``Fix`` values."""
    # ported from legacy gui/model/review.py spec_decisions
    out: list[SpecDecision] = []
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for r in rows:
        k = spec_key(r)
        d = decisions.get(k)
        if not d or k in seen:
            continue
        seen.add(k)
        dec = str(d.get("decision") or "")
        if dec == "Fix":
            raw_val = str(d.get("value") or "")
            _, why = cell_value(raw_val, str(r.get("check") or ""), str(r.get("unit") or ""), str(r.get("attribute") or ""))
            if why:
                problems.append(f"{r['model']} {r['id']} {r['attribute']}: {why}")
            out.append(SpecDecision(model=str(r["model"]), attr_id=str(r["id"]), decision="Fix", value=raw_val))
        else:
            out.append(SpecDecision(model=str(r["model"]), attr_id=str(r["id"]), decision=dec))
    return out, problems


# ---------------------------------------------------------------- Client requirements tab
PRIORITIES: tuple[str, ...] = ("", *DOMAIN_PRIORITIES)
KEEP_ATTRIBUTE = "(keep this attribute)"

CHECK_TIPS: dict[str, str] = {
    "attr": "The Library attribute the client's requirement was mapped to. Double-click a row for the Edit form (also to map it to another attribute).",
    "rule": "How a product is compared: at least, at most, between, must cover, Yes / No, contains.",
    "value": "The client's value for this rule.",
    "value2": "Only for ranges (between / must cover): the upper limit. Empty otherwise.",
    "unit": "The Library's unit for this attribute.",
    "priority": "Mandatory / Important / Optional – how much it counts (Mandatory misses rank first).",
    "flags": "Why the script wasn't sure (it marked the row CHECK).",
}


def check_req_row(req: Requirement) -> dict[str, Any]:
    """Convert one flagged ``Requirement`` dataclass into the Review dict format."""
    check = req.check_type.upper()
    if check in RANGE_CHECKS and req.num is not None:
        val1: object = fmt_value(req.num)
        val2: object = fmt_value(req.num2)
    else:
        val1 = req.value_text
        val2 = fmt_value(req.num2) if req.num2 is not None else ""
    flags, note = split_check_note(req.check_note)
    return {
        "req_id": req.id,
        "id": req.display_id.upper(),
        "attribute": req.attr_name if not req.is_new else "(new requirement)",
        "check": check,
        "unit": req.unit,
        "value": val1,
        "value2": val2,
        "priority": req.priority,
        "wording": req.client_wording,
        "confidence": req.confidence,
        "flags": flags,
        "note": note,
        "is_new": req.is_new,
    }


def other_id_choices(choices: Sequence[LibraryChoice] | None) -> list[str]:
    """Dropdown options for mapping a CHECK row to another Library attribute."""
    return [KEEP_ATTRIBUTE] + [c.label for c in (choices or ())]


def other_id_from_label(label: str, choices: Sequence[LibraryChoice] | None) -> str:
    """Resolve a picked dropdown label back to the target attribute ID (or ``''`` to keep)."""
    picked = next((c for c in (choices or ()) if c.label == label), None)
    return picked.attr_id if picked else ""


def check_target(
    r: Mapping[str, Any],
    e: Mapping[str, Any] | None,
    by_id: Mapping[str, LibraryChoice] | None = None,
) -> dict[str, Any]:
    """Return effective target attribute metadata (own attribute or re-mapped attribute)."""
    by_id = by_id or {}
    new_id = str((e or {}).get("new_id") or "").upper()
    row_id = str(r["id"]).upper()
    if new_id and new_id != row_id and new_id in by_id:
        c = by_id[new_id]
        return {
            "id": c.attr_id,
            "name": c.name,
            "check": c.check_type.upper(),
            "unit": c.unit,
            "look_for": c.look_for,
            "remapped": True,
        }
    c = by_id.get(row_id)
    return {
        "id": row_id,
        "name": str(r.get("attribute") or (c.name if c else "")),
        "check": str(r.get("check") or (c.check_type if c else "")).upper(),
        "unit": str(r.get("unit") or (c.unit if c else "")),
        "look_for": c.look_for if c else "",
        "remapped": False,
    }


def check_table_row(
    r: dict[str, Any],
    e: Mapping[str, Any] | None,
    choices: Sequence[LibraryChoice] | None = None,
) -> dict[str, Any]:
    """Build one editable row dict for the Review -> Client requirements table."""
    # ported from legacy gui/model/review.py check_table_row
    e = e or {}
    by_id = {c.attr_id.upper(): c for c in (choices or ())}
    t = check_target(r, e, by_id)

    def shown(key: str, cur: object) -> str:
        return str(e[key]) if key in e else fmt_value(cur)

    new_id = str(e.get("new_id") or "").upper()
    attr = f"{r['id']}  {r['attribute']}".strip()
    if t.get("remapped"):
        attr = f"{r['id']} → {t['id']}  {t['name']}"
    return {
        "id": str(r["req_id"]),
        "req_id": r["req_id"],
        "attr_code": r["id"],
        "attr": attr,
        "rule": rule_for(t["check"]),
        "value": shown("value", r["value"]),
        "value2": shown("value2", r["value2"]),
        "unit": t["unit"] or "",
        "priority": e.get("priority") or r["priority"],
        "new_id": by_id[new_id].label if new_id in by_id else new_id,
        "wording": one_line(r["wording"]),
        "flags": one_line("; ".join(r["flags"])),
        "_tick": bool(e.get("done")),
        "_row": r,
    }


def check_detail(
    r: Mapping[str, Any] | None,
    e: Mapping[str, Any] | None = None,
    choices: Sequence[LibraryChoice] | None = None,
    examples: Mapping[str, tuple[str, int]] | None = None,
) -> str:
    """Format guidance, client wording, and flag explanation beneath the Client requirements table."""
    # ported from legacy gui/model/review.py check_detail
    if not r:
        return (
            "Select a row to see the client's wording, why it was flagged and what to type. Double-click it for "
            "the form (Requirement, Up to, Priority, Map to another attribute); tick Done if it is right as it is."
        )
    by_id = {c.attr_id.upper(): c for c in (choices or ())}
    t = check_target(r, e, by_id)
    lines: list[str] = []
    if t["remapped"]:
        lines.append(f"Re-mapped: {r['id']} {r['attribute']} → {t['id']} {t['name']} (saved under {t['id']}).")
    if t["name"] and t["check"]:
        hint_choice = LibraryChoice(
            attr_id=t["id"],
            name=f"{t['id']} {t['name']}",
            unit=t["unit"],
            check_type=t["check"],
            default_priority="Important",
            look_for=t["look_for"],
            label=t["name"],
        )
        lines.extend(attribute_hint(hint_choice, examples).split("\n"))
    else:
        lines.append(
            f"{r['id']} is not in the Library – pick the attribute it belongs to (Edit… → Map to another "
            "attribute), or tick Done to keep it as a new requirement (it isn't scored)."
        )
    v2 = (e or {}).get("value2", fmt_value(r["value2"]))
    if t["check"] and t["check"] not in RANGE_CHECKS:
        extra = f" (it holds {v2} now: clear it)." if str(v2).strip() else "."
        lines.append(f"Up to: not used for “{rule_for(t['check'])}” – leave it empty{extra}")
    lines.extend(
        [
            f"Client's wording: “{one_line(r['wording'])}”",
            "Flagged: " + "; ".join(r["flags"]),
        ]
    )
    if r.get("note"):
        lines.append(f"Model's note: {one_line(r['note'], 300)}")
    return "\n".join(lines)


def check_form(
    r: Mapping[str, Any],
    e: Mapping[str, Any] | None,
    choices: Sequence[LibraryChoice] | None,
    examples: Mapping[str, tuple[str, int]] | None,
) -> tuple[str, str, list[dict[str, Any]]]:
    """Build ``(title, note, fields)`` for ``EditRowDialog`` on one CHECK requirement row."""
    # ported from legacy gui/model/review.py check_form
    e = e or {}
    by_id = {c.attr_id.upper(): c for c in (choices or ())}
    t = check_target(r, e, by_id)
    rng = t["check"] in RANGE_CHECKS
    unit = f" ({t['unit']})" if t.get("unit") else ""
    new_id = str(e.get("new_id") or "").upper()
    v2_now = str(e.get("value2", fmt_value(r["value2"]))).strip()
    fields: list[dict[str, Any]] = [
        {
            "key": "value",
            "label": f"Requirement{unit}",
            "value": e.get("value", fmt_value(r["value"])),
            "hint": CHECK_HINTS.get(t["check"], "") if t.get("check") else "",
        },
        {
            "key": "value2",
            "label": f"Up to{unit}",
            "value": e.get("value2", fmt_value(r["value2"])),
            "readonly": not rng and not v2_now,
            "hint": (
                "The upper limit of the range."
                if rng
                else f"Not used for “{rule_for(t['check'])}” – leave it empty"
                + (" (it holds a value now: clear it)." if v2_now else ".")
            ),
        },
        {
            "key": "priority",
            "label": "Priority",
            "value": e.get("priority") or r["priority"],
            "choices": [p for p in PRIORITIES if p],
        },
        {
            "key": "new_id",
            "label": "Map to another attribute",
            "value": by_id[new_id].label if new_id in by_id else KEEP_ATTRIBUTE,
            "choices": other_id_choices(choices),
            "filter": True,
            "hint": "Only if the AI chose the wrong attribute – type a few letters to narrow the list.",
        },
    ]
    note = (
        check_detail(r, e, choices, examples)
        + "\n\nOK keeps your changes and ticks the row Done; Save writes "
        "the Done rows into SQLite and clears their CHECK flag."
    )
    return f"Check {r['id']} {r['attribute']}", note, fields


def set_check_edit(
    edits: dict[int, dict[str, Any]],
    r: Mapping[str, Any],
    key: str,
    value: object,
) -> None:
    """Update unsaved ``edits[req_id]`` map; any field edit automatically ticks ``done=True``."""
    # ported from legacy gui/model/review.py set_check_edit
    req_id = int(r["req_id"])
    e = edits.setdefault(req_id, {})
    if key == "done":
        e["done"] = bool(value)
        if not e["done"] and len(e) == 1:
            edits.pop(req_id, None)
        return
    v = str(value).strip() if value is not None else ""
    if key == "new_id" and v.upper() in ("", str(r["id"]).upper()):
        e.pop("new_id", None)
    else:
        e[key] = v
    e["done"] = True


def check_form_result(
    r: Mapping[str, Any],
    out: Mapping[str, str],
    edits: dict[int, dict[str, Any]],
    choices: Sequence[LibraryChoice] | None,
) -> None:
    """Apply ``EditRowDialog`` changes for a CHECK row back into ``edits``."""
    for key, val in out.items():
        if key == "new_id":
            val = other_id_from_label(val, choices)
        set_check_edit(edits, r, key, val)
    if not out:
        set_check_edit(edits, r, "done", True)


def check_changed(r: Mapping[str, Any], e: Mapping[str, Any] | None) -> bool:
    """Return True once a CHECK row is ticked Done or has an edited cell."""
    return bool(e) and (bool(e.get("done")) or any(k in e for k in ("value", "value2", "priority", "new_id")))


def check_fixes(
    rows: Sequence[Mapping[str, Any]],
    edits: Mapping[int, Mapping[str, Any]],
) -> list[CheckFix]:
    """Convert unsaved ``edits`` into typed ``CheckFix`` entries for ``apply_project_check_fixes``."""
    # ported from legacy gui/model/review.py check_fixes
    out: list[CheckFix] = []
    for r in rows:
        req_id = int(r["req_id"])
        e = edits.get(req_id)
        if not e or not e.get("done"):
            continue
        val: object = UNSET
        val2: object = UNSET
        if "value" in e and e["value"] != fmt_value(r["value"]):
            val = e["value"]
        if "value2" in e and e["value2"] != fmt_value(r["value2"]):
            val2 = e["value2"]
        prio = str(e["priority"]) if e.get("priority") and e["priority"] != r["priority"] else None
        new_id: str | None = None
        if e.get("new_id") and str(e["new_id"]).upper() != str(r["id"]).upper():
            new_id = str(e["new_id"]).upper()
        out.append(
            CheckFix(
                requirement_id=req_id,
                value=val,
                value2=val2,
                priority=prio,
                new_attr_id=new_id,
            )
        )
    return out


# ---------------------------------------------------------------- Library tab
FIX_SEP = "  ⏎  "
LIB_TIPS: dict[str, str] = {
    "req": "The Library row (ID and attribute). Double-click for Fix form (if flagged) or Edit attribute form.",
    "flags": "What the last Library check found suspicious.",
    "fix": "The script's suggested change, if it has one. Tick Apply to use it.",
    "kept": f"{NO_CHANGE}: you looked at the flag and the row is right as it is – hidden until the flag changes.",
}
FIX_FIELDS: tuple[tuple[str, str], ...] = (
    ("name", "Attribute"),
    ("unit", "Unit"),
    ("check_type", "Check"),
    ("default_priority", "Priority"),
    ("look_for", "What to look for"),
    ("keywords", "Keywords"),
    ("exclude", "Exclude"),
    ("mapping", "Mapping"),
)
FIX_EXAMPLE = (
    "Change only what's wrong and leave the rest. Example: Keywords  touch driver; driver-free  "
    "(separate keywords with ;). Empty a field to clear it."
)


def library_attr_row(attr: Attribute) -> dict[str, Any]:
    """Convert an ``Attribute`` record into the normalized dict used by the Library tab."""
    raw_flag = (attr.flag or "").strip()
    if raw_flag.upper().startswith(CHECK_PREFIX):
        raw_flag = raw_flag[len(CHECK_PREFIX) :].strip()
    flags = [x.strip() for x in raw_flag.split(" | ") if x.strip()]
    state = (attr.fix_state or "").strip().lower()
    return {
        "id": attr.attr_id.upper(),
        "db_id": attr.id,
        "section": attr.section,
        "attribute": attr.name,
        "unit": attr.unit,
        "check_type": attr.check_type.upper(),
        "default_priority": attr.default_priority,
        "keywords": attr.keywords,
        "exclude": attr.exclude,
        "look_for": attr.look_for,
        "mapping": attr.mapping,
        "flags": flags,
        "fix": attr.suggested_fix or "",
        "apply": state == "apply",
        "keep": state == "keep",
        "evidence": attr.evidence,
        "attr": attr,
    }


def library_shown(
    rows: Sequence[dict[str, Any]],
    edits: Mapping[str, Mapping[str, Any]],
    show_kept: bool,
    show_all: bool = False,
) -> list[dict[str, Any]]:
    """Filter Library rows for the table (either flagged/with-fix only or all active attributes)."""
    out: list[dict[str, Any]] = []
    for r in rows:
        if not show_all and not r["flags"] and not r["fix"]:
            continue
        kept = bool(edits.get(r["id"], {}).get("keep", r.get("keep", False)))
        if not show_kept and kept:
            continue
        out.append(r)
    return out


def library_table_row(r: dict[str, Any], e: Mapping[str, Any] | None) -> dict[str, Any]:
    """Build one editable/tickable row dict for the Review -> Library table."""
    # ported from legacy gui/model/review.py library_table_row
    e = e or {}
    fix = e.get("fix", r["fix"])
    return {
        "id": r["id"],
        "req": f"{r['id']}  {r['attribute']}",
        "check": r["check_type"],
        "flags": one_line(" | ".join(r["flags"])) or ("(not flagged)" if not r["fix"] else "(no flag – a fix is waiting)"),
        "fix": FIX_SEP.join(x.strip() for x in str(fix or "").splitlines() if x.strip()) or "(no suggested fix)",
        "_tick": bool(e.get("apply", r["apply"])),
        "kept": "kept" if e.get("keep", r.get("keep")) else "",
        "_row": r,
    }


def library_detail(r: Mapping[str, Any] | None, e: Mapping[str, Any] | None = None) -> str:
    """Format Library row summary, keywords, flags, and suggested fix beneath the table."""
    # ported from legacy gui/model/review.py library_detail
    if not r:
        return (
            "Select a row to see its flags and suggested fix. Double-click a flagged row for Edit fix…, "
            "or an unflagged row to edit the attribute directly."
        )
    e = e or {}
    fix = str(e.get("fix", r["fix"]) or "")
    unit_part = f", {r['unit']}" if r.get("unit") else ""
    prio_part = f", {r['default_priority']}" if r.get("default_priority") else ""
    lines = [
        f"{r['id']} {r['attribute']} – {r['check_type']}{unit_part}{prio_part}",
        f"Keywords: {r['keywords'] or '(none)'}" + (f"   Exclude: {r['exclude']}" if r.get("exclude") else ""),
        "Flags: " + (" | ".join(r["flags"]) or "(none)"),
        "Suggested fix: " + (one_line(fix.replace("\n", " ; ")) if fix else "(none)"),
    ]
    return "\n".join(lines)


def library_marks(
    rows: Sequence[Mapping[str, Any]],
    edits: Mapping[str, Mapping[str, Any]],
) -> list[LibraryMark]:
    """Return ``LibraryMark`` items only for Library rows whose Apply/Keep/fix changed."""
    # ported from legacy gui/model/review.py library_marks
    out: list[LibraryMark] = []
    for r in rows:
        e = edits.get(r["id"])
        if not e:
            continue
        apply_val = bool(e.get("apply", r["apply"]))
        keep_val = bool(e.get("keep", r.get("keep", False)))
        fix_changed = "fix" in e and e["fix"] != r["fix"]
        if apply_val != bool(r["apply"]) or keep_val != bool(r.get("keep", False)) or fix_changed:
            out.append(
                LibraryMark(
                    attr_id=r["id"],
                    apply=apply_val,
                    keep=keep_val,
                    suggested_fix=str(e["fix"]) if fix_changed else None,
                )
            )
    return out


def library_changed(r: Mapping[str, Any], e: Mapping[str, Any] | None) -> bool:
    """Return True when a Library row has unsaved Apply/Keep/fix changes."""
    return bool(library_marks([r], {r["id"]: e} if e else {}))


def set_library_keep(
    edits: dict[str, dict[str, Any]],
    r: Mapping[str, Any],
    keep: bool,
) -> None:
    """Toggle ``keep`` for one Library row (keeping as-is clears Apply)."""
    # ported from legacy gui/model/review.py set_library_keep
    e = edits.setdefault(r["id"], {})
    e["keep"] = keep
    if keep:
        e["apply"] = False
    if (
        e.get("keep", False) == bool(r.get("keep", False))
        and e.get("apply", r["apply"]) == r["apply"]
        and ("fix" not in e or e["fix"] == r["fix"])
    ):
        edits.pop(r["id"], None)


def fix_current(r: Mapping[str, Any]) -> dict[str, str]:
    """Return a Library row's current field values keyed by DB attribute field names."""
    return {
        "name": str(r.get("attribute") or ""),
        "unit": str(r.get("unit") or ""),
        "check_type": str(r.get("check_type") or ""),
        "default_priority": str(r.get("default_priority") or ""),
        "look_for": str(r.get("look_for") or ""),
        "keywords": str(r.get("keywords") or ""),
        "exclude": str(r.get("exclude") or ""),
        "mapping": str(r.get("mapping") or ""),
    }


def fix_fields(r: Mapping[str, Any], fix: str | None) -> tuple[dict[str, str], set[str], list[str]]:
    """Apply suggested ``fix`` lines onto current field values for ``FixDialog``.

    Returns ``(starting_values, changed_field_keys, parse_problems)``.
    """
    # ported from legacy gui/model/review.py fix_fields
    values = fix_current(r)
    edits, problems = parse_fix(fix or "")
    changed: set[str] = set()
    for field_key, val in edits:
        if field_key in values:
            values[field_key] = val
            changed.add(field_key)
    return values, changed, problems


def fix_text_from_values(r: Mapping[str, Any], values: Mapping[str, str]) -> str:
    """Convert ``FixDialog`` form values back into ``'Field: value'`` lines (diff only)."""
    # ported from legacy gui/model/review.py fix_text
    cur = fix_current(r)
    lines: list[str] = []
    for field_key, _label in FIX_FIELDS:
        if field_key == "look_for":
            new = str(values.get(field_key, "")).strip()
        else:
            new = " ".join(str(values.get(field_key, "")).split())
        if new == cur.get(field_key, "").strip():
            continue
        if field_key == "check_type":
            new = new.upper()
        lines.append(f"{FIELDS[field_key]}: {new or NONE}")
    return "\n".join(lines)


def still_flagged_text(
    res: LibraryCheckResult,
    attr_names: Mapping[str, str] | None = None,
    attr_flags: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Summarize rows that stayed flagged (or couldn't apply) after ``check_library(apply=True)``."""
    names = attr_names or {}
    flags = attr_flags or {}
    lines: list[str] = []
    for aid in res.still_flagged:
        attr_label = f" {names[aid]}" if names.get(aid) else ""
        flag_txt = " | ".join(flags.get(aid) or ()) or "still flagged"
        lines.append(f"{aid}{attr_label}: {flag_txt}")
    for aid, why in res.not_applied:
        lines.append(f"{aid}: not applied – {why}")
    if not lines:
        return ""
    return (
        "These rows are still flagged after the fix:\n\n"
        + "\n".join(lines)
        + f"\n\nIf there is nothing more to fix (e.g. datasheets rarely state it), select the row and press "
        f"{NO_CHANGE} – it is hidden here and kept while its flag stays the same."
    )


def next_attribute_id(prefix: str, section: str, existing_ids: Sequence[str]) -> str:
    """Suggest the next unused ``<PREFIX>-<L><NN>`` attribute ID for ``section``."""
    clean_prefix = (prefix or "AT").strip().upper()
    clean_sec = (section or "").strip()
    letter = next((ch.upper() for ch in clean_sec if ch.isalpha()), "A")
    pattern = re.compile(rf"^{re.escape(clean_prefix)}-{re.escape(letter)}(\d+)$", re.I)
    used_nums = [int(m.group(1)) for aid in existing_ids if (m := pattern.match(aid.strip()))]
    nxt = (max(used_nums) + 1) if used_nums else 1
    candidate = f"{clean_prefix}-{letter}{nxt:02d}"
    existing_set = {a.strip().upper() for a in existing_ids}
    while candidate.upper() in existing_set:
        nxt += 1
        candidate = f"{clean_prefix}-{letter}{nxt:02d}"
    return candidate


def validate_attribute_form(
    values: Mapping[str, str],
    *,
    is_new: bool,
    existing_ids: Sequence[str] = (),
) -> list[str]:
    """Validate add/edit Library attribute dialog values before saving to SQLite."""
    problems: list[str] = []
    aid = str(values.get("attr_id") or "").strip().upper()
    if is_new:
        if not aid:
            problems.append("Enter an Attribute ID (e.g. SB-A05).")
        elif any(x.strip().upper() == aid for x in existing_ids):
            problems.append(f"Attribute ID {aid!r} already exists in this category (choose an unused ID).")
    if not str(values.get("section") or "").strip():
        problems.append("Enter a Section name (e.g. A Display).")
    if not str(values.get("name") or "").strip():
        problems.append("Enter an Attribute name.")
    check = str(values.get("check_type") or "").strip().upper()
    if check not in CHECK_TYPES:
        problems.append(f"Check type must be one of: {', '.join(CHECK_TYPES)}.")
    prio = str(values.get("default_priority") or "").strip().capitalize()
    if prio not in LIBRARY_PRIORITIES:
        problems.append(f"Default priority must be one of: {', '.join(LIBRARY_PRIORITIES)}.")
    return problems


def ai_visible_changes(attr: Attribute, updates: Mapping[str, str]) -> list[str]:
    """Return human labels for changed fields that bump ``library_version`` (D16/D22)."""
    labels: list[str] = []
    for field_key in ("name", "unit", "check_type", "look_for"):
        if field_key not in updates or field_key not in AI_VISIBLE_ATTR_FIELDS:
            continue
        new_val = str(updates[field_key]).strip()
        if field_key == "check_type":
            new_val = new_val.upper()
        if new_val != str(getattr(attr, field_key) or "").strip():
            labels.append(FIELDS.get(field_key, field_key))
    return labels


def drop_saved_decisions(current: dict[Any, Any], sent: Mapping[Any, Any]) -> dict[Any, Any]:
    """Remove only the saved ``sent`` entries still equal to what was sent, keeping newer edits (EE-07)."""
    for key, sent_val in sent.items():
        if key in current and current[key] == sent_val:
            current.pop(key, None)
    return current
