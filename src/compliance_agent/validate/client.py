"""Client requirement mapping validation and typed-requirement checking.

# ported from legacy validate.py, project.py, and readers.py
"""

from __future__ import annotations

import datetime as dt
import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from compliance_agent.domain import NUMERIC_CHECKS, PRIORITIES, Attribute
from compliance_agent.llm.schemas import MAX_NEW_IDS
from compliance_agent.validate.keywords import tokens
from compliance_agent.validate.numbers import (
    NUMBER_RE,
    ambiguous_resolution_in_text,
    cell_value,
    clean_float,
    doubtful_typed_eu_thousands,
    fmt_num,
    leading_zero_decimal_comma,
    lowest_listed_option,
    normalise_number,
    parse_quantity,
    parse_span,
    parse_span_with_units,
    same_number,
    strip_thousands_commas,
    to_cell_value,
    unwrap_json_value,
    value_supported,
)
from compliance_agent.validate.quotes import DocText, quote_too_short
from compliance_agent.validate.specs import CONVERT_RE, keyword_reasons, value_to_text

# v2 removes the 20-item NEW-20 and 200-row workbook caps while preserving NEW-01..NEW-99+ format.
NEW_ID_RE = re.compile(r"^NEW-(?:0[1-9]|[1-9]\d+)$")
PRIORITY_SET: dict[str, str] = {
    "mandatory": "Mandatory",
    "important": "Important",
    "optional": "Optional",
}
CONFIDENCE_SET: dict[str, str] = {
    "high": "High",
    "medium": "Medium",
    "low": "Low",
}

MUST_RE = re.compile(
    r"\b(shall|must|mandatory|compulsory|required|requirement is|wajib|mesti|hendaklah|diwajibkan)\b",
    re.I,
)
OPTIONAL_RE = re.compile(
    r"\b(optional|preferred|preferably|preferable|desirable|desired|nice to have|if available|where available|"
    r"advantage|advantageous|added value|not necessary|not required|not mandatory|not compulsory|"
    r"pilihan|digalakkan|tidak wajib|jika ada)\b",
    re.I,
)

TYPED_NOTE = "Typed by hand"
WORDS: dict[str, str] = {
    "MIN": "at least",
    "MAX": "at most",
    "RANGE": "between",
    "COVERS": "covering",
    "YESNO": "",
    "CONTAINS": "includes",
    "EXACT": "exactly",
}
RULE_WORDS: dict[str, str] = {
    "MIN": "at least",
    "MAX": "at most",
    "RANGE": "between",
    "COVERS": "must cover",
    "YESNO": "Yes / No",
    "CONTAINS": "contains",
    "MANUAL": "free text",
}

# Units that are strictly non-negative physical quantities (T-07).
_NON_NEGATIVE_UNITS = frozenset({
    "lm", "lumen", "lumens", "ansi lumens", "ansi lm", "nits", "nit", "cd/m²", "cd/m2",
    "h", "hr", "hrs", "hour", "hours", "ms", "s", "sec", "seconds", "min", "mins", "minute", "minutes",
    "year", "years", "yr", "yrs", "month", "months", "day", "days",
    "mm", "cm", "m", "km", "in", "inch", "inches", "ft",
    "g", "kg", "lb", "lbs",
    "px", "pixel", "pixels", "lines", "lines (vertical)", "mp", "megapixel", "megapixels",
    "count", "points", "point", "port", "ports", "channel", "channels", "core", "cores", "thread", "threads",
    "client", "clients", "user", "users", "device", "devices", "ap", "aps", "endpoint", "endpoints",
    "seat", "seats", "license", "licenses", "unit", "units", "node", "nodes", "session", "sessions",
    "vlan", "vlans", "ssid", "ssids",
    "version", "gen", "generation",
    "gb", "tb", "mb", "kb", "mah", "wh", "w", "watt", "watts", "kw",
    "v", "vac", "vdc", "volt", "volts", "a", "ma", "amp", "amps",
    "hz", "khz", "mhz", "ghz", "ratio", "%rh", "rpm", "mbps", "gbps", "dpi", "ppi",
})
_TEMP_UNITS = frozenset({"°c", "c", "deg c", "celsius", "°f", "f", "deg f", "fahrenheit"})
_SIGNED_SIGNAL_UNITS = frozenset({"dbm", "dbv", "dbu", "dbfs", "dbi", "dbw"})


def negative_value_check(attr: Attribute | None, val: float) -> tuple[str, str]:
    """Classify a negative numeric requirement as valid ``''``, invalid ``'error'``, or ambiguous ``'review'`` (T-07)."""
    if val >= 0:
        return "", ""
    unit_raw = (attr.unit if attr else "").strip()
    unit_low = unit_raw.casefold()
    look_for = (attr.look_for if attr else "").strip()
    desc = f"{attr.name} {look_for}".casefold() if attr else ""

    if (
        unit_low in _TEMP_UNITS
        or unit_low in _SIGNED_SIGNAL_UNITS
        or (unit_low in ("", "°") and re.search(r"\b(?:celsius|fahrenheit|temp(?:erature)?)\b", desc))
        or "±" in unit_raw
        or "±" in look_for
        or "+/-" in look_for
        or bool(re.search(r"\b(?:negative|below zero)\b", desc))
    ):
        return "", ""

    is_non_neg = (
        unit_low in _NON_NEGATIVE_UNITS
        or (unit_low in ("db", "dba", "db(a)") and bool(re.search(r"\b(?:noise|acoustic|sound|fan)\b", desc)))
        or (unit_low == "%" and bool(re.search(r"\b(?:humidit|gamut|coverage|ntsc|srgb|dci|efficiency|uniformity|battery)\b", desc)))
        or (unit_low in ("°", "deg", "degree", "degrees") and bool(re.search(r"\bviewing\b", desc)))
    )
    if is_non_neg:
        unit_label = f" ({unit_raw})" if unit_raw else ""
        attr_label = attr.name if attr else "this attribute"
        return "error", f"negative value ({_fmt_num(val)}) is not valid for {attr_label}{unit_label}"

    return "review", f"negative value ({_fmt_num(val)}) – confirm whether this attribute allows negative values"


def _t(v: object) -> str:
    return "" if v is None else str(v).strip()


def _fmt_num(v: object) -> str:
    return fmt_num(v) if isinstance(v, float) else str(v)


def split_list(text: str, sep: str = ";") -> list[str]:
    """Split ``text`` on ``sep`` outside parentheses/brackets/braces.

    # ported from legacy readers.split_list
    """
    out: list[str] = []
    depth = 0
    cur = ""
    for ch in text or "":
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        if ch == sep and depth == 0:
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def split_check_note(note: str) -> tuple[list[str], str]:
    """Split ``'CHECK: a; b | model note'`` into ``(['a', 'b'], 'model note')``.

    # ported from legacy readers.split_note
    """
    s = _t(note)
    if not s.upper().startswith("CHECK:"):
        return [], s
    s = s[len("CHECK:") :].strip()
    flags, _, rest = s.partition(" | ")
    return split_list(flags), rest.strip()


@dataclass
class ClientRow:
    """One validated client requirement row returned by ``validate_client``."""

    attr_id: str
    check_type: str
    attribute: str
    value: str | int | float | None
    value2: str | int | float | None
    priority: str
    wording: str
    confidence: str
    note: str
    flags: list[str] = field(default_factory=list)

    @property
    def client_wording(self) -> str:
        return self.wording

    @property
    def is_new(self) -> bool:
        return self.attr_id.upper().startswith("NEW-")

    def note_cell(self) -> str:
        """Format the combined CHECK flags + model note (matching v1 Client Input column G)."""
        if not self.flags:
            return self.note
        return "CHECK: " + "; ".join(self.flags) + (f" | {self.note}" if self.note else "")


@dataclass
class ClientValidationResult:
    """Full validation output for one client requirement mapping call."""

    rows: list[ClientRow] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    merged: list[tuple[str, str, str]] = field(default_factory=list)
    reference_given: str = ""
    reference_model: str = ""
    reference_flags: list[str] = field(default_factory=list)
    no_requirements: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def flagged(self) -> list[ClientRow]:
        return [r for r in self.rows if r.flags]


@dataclass(frozen=True)
class TypedRequirementRow:
    """One validated typed-by-hand requirement row ready for DB persistence."""

    attr_id: str
    value: str | int | float
    value2: str | int | float | None
    priority: str
    wording: str
    note: str


def _number_cell(text: str) -> int | float | str | None:
    """Convert ``'10,000'``, ``'2.45'``, or ``'1.47:1'`` into a number via ``parse_quantity``; return None otherwise."""
    q = parse_quantity(text, allow_eu_thousands=False, allow_range=False)
    if q.problem or q.low is None:
        return None
    s = text.strip()
    return int(q.low) if float(q.low).is_integer() and "." not in s and not q.note else clean_float(q.low)


def _norm_name(s: str) -> str:
    return " ".join(tokens(s))


def match_product(name: str, products: Sequence[str]) -> tuple[str, str]:
    """Match a named reference product against ``products`` -> ``(model, 'exact' | 'close' | '')``.

    # ported from legacy validate.match_product (D23)
    """
    norm = {_norm_name(p): p for p in products if _t(p)}
    key = _norm_name(name)
    if key in norm:
        return norm[key], "exact"
    close = difflib.get_close_matches(key, list(norm), n=1, cutoff=0.8)
    if close:
        return norm[close[0]], "close"
    hits = [p for k, p in norm.items() if key and (key in k or k in key)]
    if len(hits) == 1:
        return hits[0], "close"
    return "", ""


def priority_flags(priority: str, wording: str) -> list[str]:
    """Flag a priority that disagrees with English or Malay modal words in ``wording``.

    # ported from legacy validate.priority_flags
    """
    if not priority or not wording:
        return []
    opt = OPTIONAL_RE.search(wording)
    if opt and priority == "Mandatory":
        return [f"priority Mandatory, but the wording says '{opt.group(0)}'"]
    must = MUST_RE.search(wording)
    if must and not opt and priority != "Mandatory":
        return [f"priority {priority}, but the wording says '{must.group(0)}'"]
    return []


def _covers_bounds(row: ClientRow) -> tuple[float, float] | None:
    v1 = row.value if isinstance(row.value, (int, float)) and not isinstance(row.value, bool) else None
    v2 = row.value2 if isinstance(row.value2, (int, float)) and not isinstance(row.value2, bool) else None
    if v1 is not None and v2 is not None:
        return min(float(v1), float(v2)), max(float(v1), float(v2))
    if v1 is not None:
        return float(v1), float(v1)
    span = parse_span(value_to_text(row.value))
    return span


def _row_val_display(row: ClientRow) -> str:
    v1 = value_to_text(row.value)
    v2 = value_to_text(row.value2)
    if row.check_type in ("RANGE", "COVERS") and v2:
        return f"{fmt_num(row.value) if isinstance(row.value, float) else v1} to {fmt_num(row.value2) if isinstance(row.value2, float) else v2}"
    if isinstance(row.value, float):
        return fmt_num(row.value)
    return v1 or "(blank)"


def _merge_duplicate_row(existing: ClientRow, new_row: ClientRow) -> tuple[str, str]:
    """Merge a duplicate AI row into ``existing`` keeping stricter value/priority and both wordings (CC-01)."""
    prio_rank = {"Mandatory": 3, "Important": 2, "Optional": 1}
    merged_prio = existing.priority
    if prio_rank.get(new_row.priority, 0) > prio_rank.get(existing.priority, 0):
        merged_prio = new_row.priority

    wording_parts = [w for w in (existing.wording, new_row.wording) if w]
    combined_wording = wording_parts[0] if wording_parts else ""
    if len(wording_parts) == 2 and wording_parts[1].casefold() not in combined_wording.casefold():
        combined_wording = f"{combined_wording} | {wording_parts[1]}"

    flags = [f for f in existing.flags if not f.startswith("priority ")]
    for f in new_row.flags:
        if not f.startswith("priority ") and f not in flags:
            flags.append(f)
    for w_part in wording_parts:
        for pf in priority_flags(merged_prio, w_part):
            if pf not in flags:
                flags.append(pf)

    check = existing.check_type
    cur_disp = _row_val_display(existing)
    new_disp = _row_val_display(new_row)
    same_val = False
    detail = ""

    if check == "COVERS":
        b1 = _covers_bounds(existing)
        b2 = _covers_bounds(new_row)
        if b1 is not None and b2 is not None:
            same_val = same_number(b1[0], b2[0]) and same_number(b1[1], b2[1])
            if not same_val:
                lo, hi = min(b1[0], b2[0]), max(b1[1], b2[1])
                existing.value = to_cell_value(fmt_num(lo))
                existing.value2 = to_cell_value(fmt_num(hi))
                kept_disp = f"{fmt_num(lo)} to {fmt_num(hi)}"
                other_disp = new_disp if kept_disp == cur_disp else (cur_disp if kept_disp == new_disp else f"{cur_disp} / {new_disp}")
                flags.append(f"duplicate requirement merged – kept widest {kept_disp} (inputs: {cur_disp}; {new_disp})")
                detail = f"widest {kept_disp} (other: {other_disp})"
        else:
            same_val = cur_disp.casefold() == new_disp.casefold()
            if not same_val:
                flags.append(f"duplicate requirement merged – kept {cur_disp}, other was {new_disp}")
                detail = f"kept {cur_disp}, other was {new_disp}"
    elif check in ("MIN", "MAX", "RANGE"):
        v1 = float(existing.value) if isinstance(existing.value, (int, float)) and not isinstance(existing.value, bool) else None
        v2 = float(new_row.value) if isinstance(new_row.value, (int, float)) and not isinstance(new_row.value, bool) else None
        v1_hi = float(existing.value2) if isinstance(existing.value2, (int, float)) and not isinstance(existing.value2, bool) else None
        v2_hi = float(new_row.value2) if isinstance(new_row.value2, (int, float)) and not isinstance(new_row.value2, bool) else None
        if v1 is not None and v2 is not None:
            if check == "RANGE":
                same_val = same_number(v1, v2) and (
                    (v1_hi is None and v2_hi is None)
                    or (v1_hi is not None and v2_hi is not None and same_number(v1_hi, v2_hi))
                )
            else:
                same_val = same_number(v1, v2)
            if not same_val:
                take_new = (check == "MIN" and v2 > v1) or (check == "MAX" and v2 < v1)
                if take_new:
                    existing.value, existing.value2 = new_row.value, new_row.value2
                    kept_disp, other_disp = new_disp, cur_disp
                else:
                    kept_disp, other_disp = cur_disp, new_disp
                flags.append(f"duplicate requirement merged – kept {kept_disp}, other was {other_disp}")
                detail = f"kept {kept_disp}, other was {other_disp}"
        else:
            same_val = cur_disp.casefold() == new_disp.casefold()
            if not same_val:
                if v1 is None and v2 is not None:
                    existing.value, existing.value2 = new_row.value, new_row.value2
                    kept_disp, other_disp = new_disp, cur_disp
                else:
                    kept_disp, other_disp = cur_disp, new_disp
                flags.append(f"duplicate requirement merged – kept {kept_disp}, other was {other_disp}")
                detail = f"kept {kept_disp}, other was {other_disp}"
    else:
        same_val = cur_disp.casefold() == new_disp.casefold()
        if not same_val:
            flags.append(f"duplicate requirement merged – kept {cur_disp!r}, other was {new_disp!r}")
            detail = f"kept {cur_disp!r}, other was {new_disp!r}"

    if same_val:
        detail = f"same value {cur_disp} (wordings combined)"
    existing.priority = merged_prio
    existing.wording = combined_wording
    existing.flags = flags
    if new_row.note and new_row.note not in existing.note:
        existing.note = f"{existing.note}; {new_row.note}".strip("; ") if existing.note else new_row.note
    return detail, new_row.wording


def validate_client(
    data: dict,
    library: Sequence[Attribute],
    doc: DocText | None,
    products: Sequence[str],
) -> ClientValidationResult:
    """Validate AI client-mapping JSON against the Library, document text, and products.

    # ported from legacy validate.validate_client
    """
    attr = {a.attr_id: a for a in library}
    rows_in = data.get("rows") or []
    if not isinstance(rows_in, list):
        from compliance_agent.validate.keywords import BadOutput

        raise BadOutput("rows is not a list.")

    res = ClientValidationResult(no_requirements=bool(data.get("no_requirements")))

    # ---- reference model (D23)
    ref = _t(data.get("reference_model"))
    res.reference_given = ref
    if ref:
        if doc is not None and not doc.contains(ref):
            res.reference_flags.append("the name isn't in the document text – check it was really named")
        model, how = match_product(ref, products)
        if how == "exact":
            res.reference_model = model
        elif how == "close":
            res.reference_flags.append(
                f"not an exact match – did you mean {model!r}? reference product left empty; if it is "
                "the same product, set it as the project's reference product"
            )
        else:
            res.reference_flags.append(
                "not in Products – import its datasheet with `specs`, then set it as the project's reference product"
            )

    if res.no_requirements and rows_in:
        res.warnings.append("no_requirements is true but rows were returned – rows were kept; check the document.")
    if not rows_in and not ref:
        res.warnings.append("no requirements and no reference model were found.")

    row_by_id: dict[str, ClientRow] = {}
    for r in rows_in:
        if not isinstance(r, dict):
            res.dropped.append("(row is not an object)")
            continue
        id_ = _t(r.get("id")).upper()
        is_new = id_.startswith("NEW-")
        if is_new and not NEW_ID_RE.match(id_):
            res.dropped.append(f"{id_} – additional requirements use NEW-01, NEW-02, …")
            continue
        if not is_new and id_ not in attr:
            res.dropped.append(f"{id_ or '(blank ID)'} – not in the Library")
            continue

        check = "MANUAL" if is_new else attr[id_].check_type
        name = "(Additional requirement)" if is_new else attr[id_].name
        raw_v = r.get("value")
        unwrapped_v, json_v_err = unwrap_json_value(raw_v)
        v_text = unwrapped_v if isinstance(raw_v, (dict, list)) or json_v_err or unwrapped_v != value_to_text(raw_v) else value_to_text(raw_v)
        raw_v2 = r.get("value2")
        unwrapped_v2, json_v2_err = unwrap_json_value(raw_v2)
        v2_text = unwrapped_v2 if isinstance(raw_v2, (dict, list)) or json_v2_err or unwrapped_v2 != value_to_text(raw_v2) else value_to_text(raw_v2)
        wording = _t(r.get("client_wording"))
        note = _t(r.get("note"))
        flags: list[str] = []
        if json_v_err:
            flags.append(json_v_err)
        if json_v2_err:
            flags.append(json_v2_err)

        priority = PRIORITY_SET.get(_t(r.get("priority")).lower(), "")
        if not priority:
            flags.append("priority missing or not Mandatory / Important / Optional")
        confidence = CONFIDENCE_SET.get(_t(r.get("confidence")).lower(), "")
        if not confidence:
            flags.append("confidence missing")
        elif confidence != "High":
            flags.append(f"confidence {confidence}")

        value: str | int | float | None = v_text or None
        value2: str | int | float | None = v2_text or None
        converted = False

        if check in NUMERIC_CHECKS:
            if v_text:
                target_unit = "" if is_new else attr[id_].unit
                allow_r = check in ("RANGE", "COVERS") and not v2_text
                q = parse_quantity(
                    v_text,
                    target_unit,
                    check_type=check,
                    name=name,
                    allow_eu_thousands=False,
                    check_typed_eu=False,
                    allow_range=allow_r,
                )
                if q.problem or q.low is None:
                    flags.append(q.problem or "expected a number")
                else:
                    if q.is_range and q.high is not None:
                        v1_val = to_cell_value(fmt_num(q.low))
                        v2_val = to_cell_value(fmt_num(q.high))
                        value = v1_val
                        value2 = v2_val
                        v2_text = str(v2_val)
                    else:
                        value = (
                            int(q.low)
                            if float(q.low).is_integer() and "." not in v_text and not q.note
                            else clean_float(q.low)
                        )
                    if q.note:
                        converted = True
                        note = f"{note} ({q.note})".strip() if note else q.note
                    if not is_new and isinstance(value, (int, float)) and not isinstance(value, bool) and wording:
                        ambig_msg = ambiguous_resolution_in_text(
                            float(value), wording, attr[id_].unit, name
                        )
                        if ambig_msg:
                            flags.append(ambig_msg)
            if check == "RANGE":
                if not v2_text:
                    flags.append("RANGE needs a number in Value 2")
                else:
                    q2 = parse_quantity(
                        v2_text,
                        "" if is_new else attr[id_].unit,
                        check_type=check,
                        name=name,
                        allow_eu_thousands=False,
                        allow_range=False,
                    )
                    if q2.problem or q2.low is None:
                        flags.append(q2.problem or "RANGE needs a number in Value 2")
                    else:
                        n2 = int(q2.low) if float(q2.low).is_integer() and "." not in v2_text and not q2.note else clean_float(q2.low)
                        value2 = n2
                        if (
                            isinstance(value, (int, float))
                            and not isinstance(value, bool)
                            and float(n2) < float(value)
                        ):
                            flags.append("Value 2 (upper limit) is below the requirement value (lower limit)")
            if check == "COVERS" and v2_text and value2 == v2_text:
                q2 = parse_quantity(
                    v2_text,
                    "" if is_new else attr[id_].unit,
                    check_type=check,
                    name=name,
                    allow_eu_thousands=False,
                    allow_range=False,
                )
                if q2.problem or q2.low is None:
                    flags.append(q2.problem or "Value 2 (upper limit) must be a number")
                else:
                    n2 = int(q2.low) if float(q2.low).is_integer() and "." not in v2_text and not q2.note else clean_float(q2.low)
                    value2 = n2
                    if (
                        isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and float(n2) < float(value)
                    ):
                        flags.append("Value 2 (upper limit) is below the requirement value (lower limit)")
            if not is_new:
                for num_val in (value, value2):
                    if isinstance(num_val, (int, float)) and not isinstance(num_val, bool):
                        _sev, neg_msg = negative_value_check(attr[id_], float(num_val))
                        if neg_msg and neg_msg not in flags:
                            flags.append(neg_msg)
        elif check == "YESNO" and v_text:
            if v_text.lower() in ("yes", "no"):
                value = v_text.capitalize()
            else:
                flags.append("expected Yes or No")

        if check not in ("RANGE", "COVERS") and v2_text:
            flags.append("Value 2 is only used for RANGE and COVERS")
        if not v_text and not ref:
            flags.append("no requirement value")

        # Client wording must appear verbatim in the document.
        if not wording:
            flags.append("no client wording")
        elif doc is None:
            flags.append("wording not checked – no document text")
        elif quote_too_short(wording):
            flags.append("client wording too short to check")
        elif not doc.contains(wording):
            flags.append("client wording not found in the document")
        else:
            a = None if is_new else attr[id_]
            flags.extend(keyword_reasons(a, wording, "client wording", value_text=value_to_text(value), check_type=check))
            if check in NUMERIC_CHECKS and confidence == "High" and not CONVERT_RE.search(note):
                for label, num_val in (("value", value), ("Value 2", value2)):
                    if label == "value" and converted:
                        continue
                    if (
                        isinstance(num_val, (int, float))
                        and not isinstance(num_val, bool)
                        and not value_supported(num_val, wording, a.mapping if a else "")
                    ):
                        flags.append(f"{label} {num_val} not in the client wording")
            if confidence == "Medium":
                low = lowest_listed_option(wording) if check == "MIN" else None
                if check == "MANUAL" or (
                    low is not None
                    and isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and same_number(float(value), low)
                ):
                    flags.remove("confidence Medium")
                    if check != "MANUAL":
                        note = (
                            f"{note} (lowest of the listed options)".strip()
                            if note
                            else "lowest of the listed options"
                        )

        flags.extend(priority_flags(priority, wording))

        row_obj = ClientRow(
            attr_id=id_,
            check_type=check,
            attribute=name,
            value=value,
            value2=value2,
            priority=priority,
            wording=wording,
            confidence=confidence,
            note=note,
            flags=flags,
        )
        if id_ in row_by_id:
            detail, extra_wording = _merge_duplicate_row(row_by_id[id_], row_obj)
            res.merged.append((id_, detail, extra_wording))
        else:
            row_by_id[id_] = row_obj
            res.rows.append(row_obj)

    new_rows = [r for r in res.rows if r.is_new]
    if len(new_rows) >= MAX_NEW_IDS or any(r.attr_id == f"NEW-{MAX_NEW_IDS:02d}" for r in new_rows):
        res.warnings.append(
            f"Reached the NEW-{MAX_NEW_IDS:02d} limit ({len(new_rows)} additional requirements) – "
            "later requirements in the document may have been left out; check the document and add any missing ones."
        )

    return res


def requirement_value(
    value: object,
    check_type: str,
    unit: str = "",
    name: str = "",
) -> tuple[int | float | str | None, str]:
    """Validate and normalize one typed requirement value via ``parse_quantity`` -> ``(value, error_message)``.

    # ported from legacy project.requirement_value
    """
    s = _t(value)
    if not s:
        return None, "no value given"
    check = (check_type or "").upper()
    if check in NUMERIC_CHECKS:
        return cell_value(s, check, unit, name)
    if check == "YESNO":
        yn = {"yes": "Yes", "y": "Yes", "required": "Yes", "no": "No", "n": "No"}.get(s.casefold())
        return (yn, "") if yn else (None, f"{s!r} isn't Yes or No")
    return s, ""


def typed_wording(attr: Attribute, value: object, value2: object) -> str:
    """Build display wording for a typed-by-hand requirement (D57).

    # ported from legacy project.typed_wording
    """
    if attr.check_type == "YESNO":
        return f"{attr.name}: {'required' if value == 'Yes' else 'not wanted'}"
    v1_str = _fmt_num(value)
    v2_str = _fmt_num(value2) if value2 is not None else ""
    unit = f" {attr.unit}" if attr.unit and attr.check_type in NUMERIC_CHECKS else ""
    word = WORDS.get(attr.check_type, "")
    if attr.check_type in ("RANGE", "COVERS") and _t(v2_str):
        text = (
            f"{word} {v1_str} and {v2_str}{unit}"
            if attr.check_type == "RANGE"
            else f"{word} {v1_str} to {v2_str}{unit}"
        )
    else:
        text = f"{word} {v1_str}{unit}".strip()
    return f"{attr.name}: {text}"


def _row_field(row: Any, key: str, alt: str = "") -> object:
    if isinstance(row, Mapping):
        if key in row:
            return row.get(key)
        return row.get(alt) if alt else None
    if hasattr(row, key):
        return getattr(row, key)
    if alt and hasattr(row, alt):
        return getattr(row, alt)
    return None


def check_typed_rows(
    attrs: Mapping[str, Attribute],
    rows: Sequence[Any],
    *,
    today: str | None = None,
    retired_attrs: Mapping[str, Attribute] | None = None,
    allowed_retired_ids: set[str] | frozenset[str] | None = None,
) -> tuple[list[TypedRequirementRow], list[str]]:
    """Validate all typed requirement rows at once -> ``(valid_rows, problem_messages)``.

    # ported from legacy project.check_typed_rows
    """
    out: list[TypedRequirementRow] = []
    problems: list[str] = []
    seen: set[str] = set()
    date_str = today or dt.date.today().isoformat()
    allowed_retired = {rid.upper() for rid in (allowed_retired_ids or ())}

    for idx, r in enumerate(rows, start=1):
        rid = _t(_row_field(r, "attr_id", "id")).upper()
        attr = attrs.get(rid)
        retired_attr = retired_attrs.get(rid) if (attr is None and retired_attrs) else None
        what_attr = attr or retired_attr
        what = f"{idx}. {what_attr.name if what_attr else rid or '?'}"
        if attr is None:
            if retired_attr is not None:
                if rid in allowed_retired:
                    attr = retired_attr
                else:
                    problems.append(f"{what}: attribute {rid} is retired – choose an active attribute from the Library")
                    continue
            else:
                problems.append(f"{what}: choose an attribute from the Library")
                continue
        if rid in seen:
            problems.append(f"{what}: typed twice – one row per attribute")
            continue
        seen.add(rid)

        raw_v1 = _row_field(r, "value")
        raw_v2 = _row_field(r, "value2")
        v2: str | int | float | None = None
        if (
            attr.check_type in ("RANGE", "COVERS")
            and not _t(raw_v2)
            and re.search(r"(?:\bto\b|[–—~]|(?<=[\dA-Za-z°%\"]):?1?\s*[-/]|(?<=\d)[-/])\s*[+\-−]?\s*\d", _t(raw_v1), re.I)
        ):
            span, _span_note, span_err = parse_span_with_units(raw_v1, attr.unit, attr.name, check_typed_eu=True)
            if span is not None:
                v = to_cell_value(fmt_num(span[0]))
                v2 = to_cell_value(fmt_num(span[1]))
                raw_v2 = str(v2)
                why = ""
            elif span_err:
                v, why = None, span_err
            else:
                v, why = requirement_value(raw_v1, attr.check_type, attr.unit, attr.name)
        else:
            v, why = requirement_value(raw_v1, attr.check_type, attr.unit, attr.name)
        if why:
            problems.append(f"{what}: {why}")
            continue
        assert v is not None

        if v2 is not None:
            pass
        elif attr.check_type == "RANGE" or (attr.check_type == "COVERS" and _t(raw_v2)):
            v2, why = requirement_value(raw_v2, attr.check_type, attr.unit, attr.name)
            if why:
                suffix = " (a range needs both limits)" if attr.check_type == "RANGE" else ""
                problems.append(f"{what}: Value 2 – {why}{suffix}")
                continue
        elif _t(raw_v2) and attr.check_type not in ("RANGE", "COVERS"):
            problems.append(f"{what}: Value 2 is only used for RANGE and COVERS")
            continue

        if (
            attr.check_type in ("RANGE", "COVERS")
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
            and isinstance(v2, (int, float))
            and not isinstance(v2, bool)
            and float(v2) < float(v)
        ):
            problems.append(f"{what}: Value 2 ({_fmt_num(v2)}) is below the lower limit ({_fmt_num(v)})")
            continue

        neg_errors: list[str] = []
        neg_reviews: list[str] = []
        if attr.check_type in NUMERIC_CHECKS:
            for num_val in (v, v2):
                if isinstance(num_val, (int, float)) and not isinstance(num_val, bool):
                    sev, msg = negative_value_check(attr, float(num_val))
                    if sev == "error":
                        neg_errors.append(msg)
                    elif sev == "review":
                        neg_reviews.append(msg)
        if neg_errors:
            problems.append(f"{what}: {neg_errors[0]}")
            continue

        raw_prio = _t(_row_field(r, "priority")).capitalize()
        priority = raw_prio or attr.default_priority or "Important"
        if priority not in PRIORITIES:
            problems.append(f"{what}: priority {priority!r} – use {', '.join(PRIORITIES)}")
            continue

        note = f"{TYPED_NOTE} {date_str}"
        if neg_reviews:
            unique_reviews = "; ".join(dict.fromkeys(neg_reviews))
            note = f"CHECK: {unique_reviews} | {note}"

        out.append(
            TypedRequirementRow(
                attr_id=rid,
                value=v,
                value2=v2,
                priority=priority,
                wording=typed_wording(attr, v, v2),
                note=note,
            )
        )

    if not rows:
        problems.append("Add at least one requirement.")
    return out, problems
