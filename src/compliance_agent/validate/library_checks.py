"""Library draft checks, mechanical suggested fixes, reference matching, and keyword filtering.

# ported from legacy library_cmd.py
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from compliance_agent.domain import (
    CHECK_TYPES,
    LIBRARY_PRIORITIES,
    NUMERIC_CHECKS,
    Attribute,
    AttributeDraft,
    LibraryCheckRow,
)
from compliance_agent.validate.keywords import (
    found_terms,
    is_generic_keyword,
    keyword_matches_name_word,
    parse_mapping,
    parse_terms,
    term_spans,
    tokens,
)
from compliance_agent.validate.numbers import canonical_unit
from compliance_agent.validate.quotes import DocText, uncovered_lines

CONTEXT_MAX_LINES = 3
REF_MIN_WORDS = 2
REF_MAX_WORDS = 10
KW_MAX_TERMS = 5

NONE = "(none)"
ARROW = " → "
FIX_SEPARATORS = ("→", "->", "=>", ":", "=")

FIELDS: dict[str, str] = {
    "unit": "Unit",
    "check_type": "Check",
    "default_priority": "Priority",
    "keywords": "Keywords",
    "exclude": "Exclude",
    "mapping": "Mapping",
    "look_for": "What to look for",
    "name": "Attribute",
}
FIELD_BY_LABEL: dict[str, str] = {label.casefold(): key for key, label in FIELDS.items()}

LOWER_RE = re.compile(
    r"\b(weight|thick\w*|(?<!color )(?<!colour )(?<!bit )depth|noise|consumption|standby|"
    r"latency|response time|delay|boot\w*|start-?up time|bezel|lowest|minimum operating|price)\b",
    re.I,
)
HIGHER_RE = re.compile(
    r"\b(brightness|resolution|contrast|warranty|battery|capacity|memory|ram|storage|"
    r"touch points?|refresh|number of|count|speed|cores|threads|viewing angle|lifespan|life|"
    r"lifetime|highest|maximum operating|output power|power output|ports?)\b",
    re.I,
)
RANKED_RE = re.compile(r"\b(version|standard|generation|gen|class|grade|level)\b", re.I)
UNIT_RE = re.compile(
    r"\d(?:[\d.,]*)\s*(inches|inch|in|cm|mm|kg|g|W|VAC|V|Hz|GHz|MHz|ms|hours|h|years|"
    r"GB|TB|MB|MP|cd/m²|cd/m2|nits|dB|°|%|pixels|points)\b",
    re.I,
)
RES_PAIR_RE = re.compile(r"\b\d{3,5}\s*[x×*]\s*\d{3,5}\b")
_TRIPLE_DIM_RE = re.compile(r"\b\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?\b")
_LENGTH_UNITS = frozenset({"mm", "cm", "m", "inch"})
# Legitimate single compound ratio units (must not be split on '/' or flagged as multi-unit).
_COMPOUND_UNIT_RE = re.compile(
    r"^(?:cd\s*/\s*m[²2]|lm\s*/\s*w|w\s*/\s*m[²2]|(?:k|m|g|t)?b\s*/\s*s|m\s*/\s*s|"
    r"km\s*/\s*h|kg\s*/\s*m[²2]|(?:dots|pixels|px|lines)\s*/\s*(?:inch|in|cm|mm)|"
    r"pages\s*/\s*min|frames\s*/\s*s|fps)$",
    re.I,
)
_UNIT_SPLIT_RE = re.compile(r"\s*(?:,|;|&|\band\b|\+|/)\s*", re.I)
_NAME_SPLIT_RE = re.compile(r"\s*(?:\band\b|&|/)\s*", re.I)

_VOLT_UNITS = frozenset({"v", "vac", "vdc", "volt", "volts"})
_FREQ_UNITS = frozenset({"hz", "khz", "mhz"})
_TEMP_UNITS = frozenset({"°c", "c", "deg c", "celsius", "°f", "f", "deg f", "fahrenheit"})
_HUM_UNITS = frozenset({"%", "%rh", "rh", "% rh"})


def split_unit_parts(unit: str) -> list[str]:
    """Split a combined unit string into distinct unit tokens (preserving single compound ratios)."""
    u = (unit or "").strip()
    if not u:
        return []
    if _COMPOUND_UNIT_RE.match(u):
        return [u]
    parts: list[str] = []
    seen: set[str] = set()
    for raw in _UNIT_SPLIT_RE.split(u):
        item = raw.strip()
        if item and item.casefold() not in seen:
            seen.add(item.casefold())
            parts.append(item)
    return parts


def combined_measurement_kind(name: str, unit: str) -> tuple[str, list[str]]:
    """Detect if ``(name, unit)`` combines two separate measurements (T-06).

    Returns ``(kind, unit_parts)`` where ``kind`` is ``'voltage_frequency'``,
    ``'temp_humidity'``, ``'generic'``, or ``''`` when the attribute is single-measurement.
    """
    unit_parts = split_unit_parts(unit)
    unit_low = {p.casefold() for p in unit_parts}
    name_low = (name or "").casefold()

    has_v_unit = bool(unit_low & _VOLT_UNITS)
    has_hz_unit = bool(unit_low & _FREQ_UNITS)
    has_temp_unit = bool(unit_low & _TEMP_UNITS)
    has_hum_unit = bool(unit_low & _HUM_UNITS)

    has_v_name = bool(re.search(r"\bvolt(?:age)?\b|\bvac\b", name_low))
    has_hz_name = bool(re.search(r"\bfreq(?:uency)?\b|\bhz\b", name_low))
    has_temp_name = bool(re.search(r"\btemp(?:erature)?\b", name_low))
    has_hum_name = bool(re.search(r"\bhumidit(?:y|ies)\b|\brh\b", name_low))

    if (has_v_unit and has_hz_unit) or (has_v_name and has_hz_name):
        return "voltage_frequency", ["V", "Hz"]
    if (has_temp_unit and has_hum_unit) or (has_temp_name and has_hum_name):
        temp_u = next((p for p in unit_parts if p.casefold() in _TEMP_UNITS), "°C")
        norm_temp = "°F" if temp_u.casefold() in {"°f", "f", "deg f", "fahrenheit"} else "°C"
        return "temp_humidity", [norm_temp, "%"]
    if len(unit_parts) >= 2:
        return "generic", unit_parts
    return "", []


def split_combined_row(row: LibraryCheckRow) -> list[LibraryCheckRow] | None:
    """Split a combined multi-measurement draft row into two single-measurement rows (T-06)."""
    if row.check_type not in NUMERIC_CHECKS:
        return None
    kind, parts = combined_measurement_kind(row.name, row.unit)
    if not kind:
        return None

    def _clone(
        *,
        name: str,
        unit: str,
        look_for: str,
        keywords: str,
        exclude: str,
    ) -> LibraryCheckRow:
        return LibraryCheckRow(
            section=row.section,
            letter=row.letter,
            name=name,
            unit=unit,
            check_type=row.check_type,
            default_priority=row.default_priority,
            look_for=look_for,
            keywords=keywords,
            exclude=exclude,
            mapping="",
            evidence=row.evidence,
            origin=row.origin,
        )

    name_low = (row.name or "").casefold()
    if kind == "voltage_frequency":
        qual = re.sub(
            r"\b(?:input|ac|mains|power\s+supply|power|voltage|freq(?:uency)?|vac|vdc|hz|and)\b|[&/,():\-]+",
            " ",
            row.name or "",
            flags=re.I,
        )
        qual = " ".join(qual.split())
        if qual:
            qual_title = qual[0].upper() + qual[1:] if qual[0].islower() else qual
            qual_low = qual.lower()
            excl_extra = "input; " if qual_low == "output" else ""
            return [
                _clone(
                    name=f"{qual_title} voltage",
                    unit="V",
                    look_for=f"{qual_title} voltage range in V.",
                    keywords=f"{qual_low}; voltage; vac; vdc",
                    exclude=f"{excl_extra}frequency; hz",
                ),
                _clone(
                    name=f"{qual_title} frequency",
                    unit="Hz",
                    look_for=f"{qual_title} frequency range in Hz.",
                    keywords=f"{qual_low}; frequency; hz",
                    exclude=f"{excl_extra}voltage; vac",
                ),
            ]
        return [
            _clone(
                name="Input voltage",
                unit="V",
                look_for="AC input voltage range in V (e.g. 100 to 240).",
                keywords="voltage; vac; ac; power",
                exclude="output; frequency; hz",
            ),
            _clone(
                name="Mains frequency",
                unit="Hz",
                look_for="AC mains frequency range in Hz (e.g. 50 to 60).",
                keywords="frequency; hz; power",
                exclude="output; voltage; vac",
            ),
        ]
    if kind == "temp_humidity":
        # Check Non-operating before Operating; never put 'operating' in Non-operating's exclude (U-06).
        if re.search(r"\bnon[-\s]?operating\b", name_low):
            prefix_word, temp_excl, hum_excl = "Non-operating", "humidity", "temp*"
        elif re.search(r"\bstorage\b", name_low):
            prefix_word, temp_excl, hum_excl = "Storage", "operating; humidity", "operating; temp*"
        elif re.search(r"\btransport\b", name_low):
            prefix_word, temp_excl, hum_excl = "Transport", "operating; humidity", "operating; temp*"
        elif re.search(r"\bshipping\b", name_low):
            prefix_word, temp_excl, hum_excl = "Shipping", "operating; humidity", "operating; temp*"
        elif re.search(r"\bambient\b", name_low) and not re.search(r"\boperating\b", name_low):
            prefix_word, temp_excl, hum_excl = "Ambient", "humidity", "temp*"
        elif re.search(r"\boperating\b", name_low):
            prefix_word = "Operating"
            temp_excl = "storage; non-operating; humidity"
            hum_excl = "storage; non-operating; temp*"
        else:
            custom = re.sub(
                r"\b(?:relative|temp(?:erature)?|humidit(?:y|ies)|rh|and)\b|[&/,():\-]+",
                " ",
                row.name or "",
                flags=re.I,
            )
            custom = " ".join(custom.split())
            prefix_word = (custom[0].upper() + custom[1:] if custom[0].islower() else custom) if custom else "Operating"
            temp_excl = "storage; non-operating; humidity"
            hum_excl = "storage; non-operating; temp*"
        return [
            _clone(
                name=f"{prefix_word} temperature",
                unit=parts[0],
                look_for=f"{prefix_word} temperature range in {parts[0]}.",
                keywords=f"{prefix_word.lower()} temp*; temperature",
                exclude=temp_excl,
            ),
            _clone(
                name=f"{prefix_word} humidity",
                unit="%",
                look_for=f"{prefix_word} relative humidity range in %.",
                keywords=f"{prefix_word.lower()} humidit*; humidity; rh",
                exclude=hum_excl,
            ),
        ]
    if kind == "generic" and len(parts) == 2:
        name_parts = [p.strip() for p in _NAME_SPLIT_RE.split(row.name or "") if p.strip()]
        if len(name_parts) == 2 and all(sum(ch.isalpha() for ch in np) >= 2 for np in name_parts):
            return [
                _clone(
                    name=name_parts[0],
                    unit=parts[0],
                    look_for=row.look_for,
                    keywords=row.keywords,
                    exclude=row.exclude,
                ),
                _clone(
                    name=name_parts[1],
                    unit=parts[1],
                    look_for=row.look_for,
                    keywords=row.keywords,
                    exclude=row.exclude,
                ),
            ]
    return None


_COVERS_SUFFIX_RE = re.compile(
    r"^(?P<base>.+?)(?:[\s\-–—:,(]+)(?P<bound>"
    r"(?:lower|upper|minimum|maximum|min\.?|max\.?|lowest|highest|low|high)(?:\s+(?:limit|bound|end|value))?"
    r"|from|to)\)?\s*$",
    re.I,
)
_COVERS_PREFIX_RE = re.compile(
    r"^(?P<bound>lower(?:\s+(?:limit|bound|value))?|upper(?:\s+(?:limit|bound|value))?|"
    r"minimum(?:\s+(?:limit|bound|value))?|maximum(?:\s+(?:limit|bound|value))?|"
    r"min\.?|max\.?|lowest|highest)\s+(?P<base>.+?)\s*$",
    re.I,
)
_COVERS_BOUND_WORDS = frozenset(
    {"lower", "upper", "min", "max", "minimum", "maximum", "lowest", "highest", "low", "high", "from", "to"}
)


_CONTAINED_RANGE_RE = re.compile(
    r"\b(?:throw\s*ratio|zoom(?:\s*ratio)?|focal\s*length|frequency\s*response|"
    r"operating\s*temp\w*|operating\s*humid\w*|storage\s*temp\w*|"
    r"input\s*voltage|mains\s*frequency|projection\s*(?:size|distance)|image\s*size)\b",
    re.I,
)

def covers_bound_base(name: str) -> tuple[str, str]:
    """Detect if a COVERS attribute name describes only one end of a range (U-01).

    Returns ``(base_name, side)`` where ``side`` is ``'low'``, ``'high'``, or ``''``.
    """
    text = " ".join((name or "").split())
    for rx in (_COVERS_SUFFIX_RE, _COVERS_PREFIX_RE):
        m = rx.match(text)
        if not m:
            continue
        base = m.group("base").strip(" \t-–—:,()")
        if sum(ch.isalpha() for ch in base) < 2:
            continue
        bound = m.group("bound").casefold()
        side = "low" if bound.startswith(("lower", "min", "low", "from")) else "high"
        return base, side
    return "", ""


def _norm_covers_unit(unit: str) -> str:
    u = (unit or "").strip().casefold()
    if u in _VOLT_UNITS:
        return "v"
    if u in {"°c", "c", "deg c", "celsius"}:
        return "°c"
    if u in {"°f", "f", "deg f", "fahrenheit"}:
        return "°f"
    if u in _HUM_UNITS:
        return "%"
    return u


def _dedup_terms(cells: Sequence[str], *, drop_words: frozenset[str] = frozenset()) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for cell in cells:
        for term in keyword_terms(cell):
            key = term.casefold()
            if key in drop_words or key in seen:
                continue
            seen.add(key)
            out.append(term)
    return "; ".join(out)


def merge_split_covers_rows(rows: list[LibraryCheckRow]) -> tuple[list[LibraryCheckRow], list[str]]:
    """Merge lower/upper (or min/max) COVERS row pairs of the same measurement into one COVERS row (U-01).

    Never merges non-COVERS pairs (such as MIN/MAX throw ratio or frequency response).
    """
    candidates: list[tuple[int, str, str, str]] = []
    plain_rows_by_key: dict[str, list[int]] = {}
    for idx, row in enumerate(rows):
        base, side = covers_bound_base(row.name)
        if row.check_type == "COVERS" and side:
            base_key = " ".join(tokens(base))
            if base_key:
                candidates.append((idx, base, base_key, side))
            continue
        plain_key = " ".join(tokens(row.name))
        if plain_key:
            plain_rows_by_key.setdefault(plain_key, []).append(idx)

    consumed: set[int] = set()
    merged_at: dict[int, LibraryCheckRow] = {}
    notes: list[str] = []

    for i_pos, (idx1, base1, key1, side1) in enumerate(candidates):
        if idx1 in consumed:
            continue
        r1 = rows[idx1]
        u1 = _norm_covers_unit(r1.unit)
        for idx2, _base2, key2, side2 in candidates[i_pos + 1 :]:
            if idx2 in consumed or key2 != key1 or side2 == side1:
                continue
            r2 = rows[idx2]
            u2 = _norm_covers_unit(r2.unit)
            if u1 and u2 and u1 != u2:
                continue

            existing_plain = [
                k for k in plain_rows_by_key.get(key1, ()) if k not in consumed and k not in (idx1, idx2)
            ]
            if existing_plain:
                if any(rows[k].check_type == "COVERS" for k in existing_plain):
                    consumed.add(idx1)
                    consumed.add(idx2)
                    notes.append(
                        f"removed duplicate split COVERS rows {r1.name!r} and {r2.name!r} "
                        f"(already covered by {rows[existing_plain[0]].name!r})"
                    )
                    break
                continue

            unit = r1.unit.strip() or r2.unit.strip()
            merged_name = base1[0].upper() + base1[1:] if base1 and base1[0].islower() else base1
            prio = "Important" if "Important" in (r1.default_priority, r2.default_priority) else r1.default_priority
            if r1.origin == "client" and r1.evidence:
                evidence, origin = r1.evidence, r1.origin
            elif r2.origin == "client" and r2.evidence:
                evidence, origin = r2.evidence, r2.origin
            elif r1.evidence:
                evidence, origin = r1.evidence, r1.origin
            else:
                evidence, origin = r2.evidence, r2.origin

            merged_at[idx1] = LibraryCheckRow(
                section=r1.section,
                letter=r1.letter,
                name=merged_name,
                unit=unit,
                check_type="COVERS",
                default_priority=prio,
                look_for=f"{merged_name} operating range{f' in {unit}' if unit else ''} (both lower and upper limits).",
                keywords=_dedup_terms([r1.keywords, r2.keywords]),
                exclude=_dedup_terms([r1.exclude, r2.exclude], drop_words=_COVERS_BOUND_WORDS),
                mapping="",
                evidence=evidence,
                origin=origin,
            )
            consumed.add(idx1)
            consumed.add(idx2)
            plain_rows_by_key.setdefault(key1, []).append(idx1)
            notes.append(
                f"merged split COVERS rows {r1.name!r} and {r2.name!r} into one COVERS row {merged_name!r}"
            )
            break

    out: list[LibraryCheckRow] = []
    for idx, row in enumerate(rows):
        if idx in merged_at:
            out.append(merged_at[idx])
        elif idx not in consumed:
            out.append(row)
    return out, notes


def keyword_terms(cell: str) -> list[str]:
    """Split a semicolon- or newline-delimited keyword cell into stripped entries."""
    return [t.strip() for t in re.split(r"[;\n]", cell or "") if t.strip()]


def _hits(cell: str, toks: list[str]) -> list[str]:
    return [
        " ".join(term) + ("*" if prefix else "")
        for term, prefix in parse_terms(cell)
        if term_spans(term, prefix, toks)
    ]


def origin_and_evidence(cell: str) -> tuple[str, str]:
    """Parse stored ``evidence`` string back into ``(origin, raw_evidence)``."""
    s = (cell or "").strip()
    match = re.match(r"^(client|datasheet)\s*:\s*(.*)$", s, re.S | re.I)
    if match:
        return match.group(1).lower(), match.group(2).strip()
    if s.lower().startswith("typical"):
        return "typical", ""
    return "", ""


def format_evidence(origin: str, evidence: str) -> str:
    """Format ``(origin, evidence)`` for persistent storage in ``attributes.evidence``."""
    ev = evidence.strip()
    if ev:
        prefix = origin.strip().lower() or "client"
        return f"{prefix}: {ev}"
    if origin.strip().lower() == "typical":
        return "typical for the category (no document)"
    return ""


def format_flag_cell(flags: Sequence[str]) -> str:
    """Format check flags into the stored ``attributes.flag`` string."""
    return ("CHECK: " + " | ".join(flags)) if flags else ""


def rows_from_attributes(attrs: Sequence[Attribute]) -> list[LibraryCheckRow]:
    """Convert database ``Attribute`` records into mutable ``LibraryCheckRow`` items."""
    out: list[LibraryCheckRow] = []
    for attr in attrs:
        sec_match = re.match(r"^([A-Z])\s+(.*)$", attr.section.strip())
        letter = sec_match.group(1) if sec_match else ""
        section = sec_match.group(2) if sec_match else attr.section.strip()
        origin, ev = origin_and_evidence(attr.evidence)
        out.append(
            LibraryCheckRow(
                section=section,
                letter=letter,
                name=attr.name,
                unit=attr.unit,
                check_type=attr.check_type.upper(),
                default_priority=attr.default_priority,
                look_for=attr.look_for,
                keywords=attr.keywords,
                exclude=attr.exclude,
                mapping=attr.mapping,
                evidence=ev,
                origin=origin,
                attr_id=attr.attr_id,
                db_id=attr.id,
                sort_order=attr.sort_order,
            )
        )
    return out


def drafts_from_rows(rows: Sequence[LibraryCheckRow]) -> list[AttributeDraft]:
    """Convert checked ``LibraryCheckRow`` items into ``AttributeDraft`` records for DB insert."""
    drafts: list[AttributeDraft] = []
    for idx, r in enumerate(rows, start=1):
        full_section = f"{r.letter} {r.section}".strip() if r.letter else r.section.strip()
        drafts.append(
            AttributeDraft(
                attr_id=r.attr_id,
                section=full_section,
                name=r.name,
                unit=r.unit,
                check_type=r.check_type,
                default_priority=r.default_priority,
                look_for=r.look_for,
                keywords=r.keywords,
                exclude=r.exclude,
                mapping=r.mapping,
                sort_order=r.sort_order or idx * 10,
                flag=format_flag_cell(r.flags),
                suggested_fix=fix_text(r.fix) or "",
                fix_state="",
                evidence=format_evidence(r.origin, r.evidence),
            )
        )
    return drafts


def spec_lines(text: str) -> list[tuple[str, list[str]]]:
    """Return ``(line, tokens)`` pairs for non-page-marker lines of a spec document."""
    out: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        s = line.strip()
        if s and not re.match(r"^---\s*Page\s+\d+\s*---$", s):
            out.append((s, tokens(s)))
    return out


def _contains_seq(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return n > 0 and any(hay[i : i + n] == needle for i in range(len(hay) - n + 1))


def context_for(evidence: str, lines: Sequence[tuple[str, list[str]]]) -> list[str]:
    """Return spec lines containing ``evidence`` verbatim (used for table cells)."""
    ev = tokens(evidence)
    if not ev:
        return []
    found = [s for s, toks in lines if _contains_seq(toks, ev)]
    return found if len(found) <= CONTEXT_MAX_LINES else []


def check_rows(
    rows: list[LibraryCheckRow],
    client: DocText | None,
    sheets: DocText | None,
    sheet_tokens: Sequence[list[str]],
    lines: Sequence[tuple[str, list[str]]],
) -> None:
    """Run all flag-only Library checks on ``rows`` in place."""
    for r in rows:
        r.flags, r.issues = [], []
        r.context = context_for(r.evidence, lines) if r.evidence and r.origin in ("client", "") else []

    ev_tokens = {id(r): tokens(" ".join([r.evidence, *r.context])) for r in rows}
    seen: dict[str, str] = {}
    seen_bracket: dict[tuple[str, str, str], str] = {}
    pair_sides: dict[str, set[str]] = {}
    for row in rows:
        b_base, b_side = covers_bound_base(row.name)
        if b_side:
            b_key = " ".join(tokens(b_base))
            if b_key:
                pair_sides.setdefault(b_key, set()).add(b_side)

    for r in rows:
        own = ev_tokens[id(r)]
        key = " ".join(tokens(r.name))
        if key in seen:
            r.flag("dup", f"same attribute name as {seen[key]} – merge or delete one")
        else:
            b_name = " ".join(tokens(re.sub(r"\([^()]*\)", " ", r.name or "")))
            u_norm = canonical_unit(r.unit) or (r.unit or "").strip().casefold()
            b_tuple = (b_name, u_norm, (r.check_type or "").upper())
            if b_name and b_tuple in seen_bracket:
                r.flag(
                    "dup_bracket",
                    f"same property as {seen_bracket[b_tuple]} apart from bracketed wording – "
                    "keep one product attribute",
                )
            elif b_name:
                seen_bracket.setdefault(b_tuple, r.attr_id)
        seen.setdefault(key, r.attr_id)

        if r.check_type not in CHECK_TYPES:
            r.flag(
                "check_invalid",
                f"check type {r.check_type or '(empty)'} is not one of {', '.join(CHECK_TYPES)}",
            )
        if r.default_priority not in LIBRARY_PRIORITIES:
            r.flag(
                "prio",
                f"default priority {r.default_priority or '(empty)'} – use Important or Optional "
                "(Mandatory is set per client)",
            )

        dir_flagged = False
        b_base, b_side = covers_bound_base(r.name)
        b_key = " ".join(tokens(b_base)) if b_side else ""
        is_range_bound = bool(b_side) and (
            {"low", "high"} <= pair_sides.get(b_key, set())
            or bool(_CONTAINED_RANGE_RE.search(b_base))
        )
        if is_range_bound:
            if b_side == "low" and r.check_type == "MIN":
                r.flag(
                    "dir",
                    f"lower end of a range ('{r.name}') should use MAX (product min <= client min) or one COVERS row – MAX?",
                    "MAX",
                )
                dir_flagged = True
            elif b_side == "high" and r.check_type == "MAX":
                r.flag(
                    "dir",
                    f"upper end of a range ('{r.name}') should use MIN (product max >= client max) or one COVERS row – MIN?",
                    "MIN",
                )
                dir_flagged = True

        lo, hi = LOWER_RE.search(r.name), HIGHER_RE.search(r.name)
        if not dir_flagged and r.check_type == "MIN" and lo and not hi:
            r.flag("dir", f"MIN (higher is better), but '{lo.group(0)}' is usually lower-is-better – MAX?", "MAX")
        if not dir_flagged and r.check_type == "MAX" and hi and not lo:
            r.flag("dir", f"MAX (lower is better), but '{hi.group(0)}' is usually higher-is-better – MIN?", "MIN")

        if r.check_type in NUMERIC_CHECKS and not r.unit:
            r.flag("no_unit", "numeric check without a unit – values can't be compared")
        if r.check_type in ("MIN", "MAX"):
            name_has_kind = bool(
                re.search(r"\b(?:max(?:imum)?|recommend(?:ed)?|typical)\b", r.name or "", re.I)
            )
            # Strip exclusion phrases ("do not substitute the recommended figure", "not the maximum", "instead of typical")
            # before checking whether look_for mixes maximum and recommended/typical (CC-05).
            clean_look = re.sub(
                r"(?i)(?:[,;(]\s*)?\b(?:do\s+not|don't|never|ignore|avoid|exclude|excluding|except|"
                r"rather\s+than|instead\s+of|not)\b[^.;,\n)]*",
                " ",
                r.look_for or "",
            )
            if (
                not name_has_kind
                and re.search(r"\bmax(?:imum)?\b", clean_look, re.I)
                and re.search(r"\b(?:recommend(?:ed)?|typical)\b", clean_look, re.I)
            ):
                r.flag(
                    "max_vs_rec",
                    "what to look for mixes maximum and recommended/typical – pick one "
                    "(default to maximum for capacity) or split into two attributes",
                )
        if r.check_type in NUMERIC_CHECKS:
            multi_kind, multi_parts = combined_measurement_kind(r.name, r.unit)
            if multi_kind:
                r.flag(
                    "multi_unit",
                    f"combines two measurements/units ({' / '.join(multi_parts)}) in one {r.check_type} row – "
                    "split into two separate attributes",
                )
        if r.check_type == "COVERS":
            covers_base, covers_side = covers_bound_base(r.name)
            if covers_side:
                r.flag(
                    "covers_split",
                    f"COVERS row looks like a single limit ({covers_side}) of '{covers_base}' – "
                    "a COVERS range must be ONE row holding both ends, not separate lower/upper rows",
                )
        res_text = _TRIPLE_DIM_RE.sub("", " ".join([r.evidence, *r.context, r.name]))
        if (
            r.check_type in ("MIN", "MAX", "RANGE")
            and canonical_unit(r.unit) not in _LENGTH_UNITS
            and RES_PAIR_RE.search(res_text)
            and not re.search(r"\b(?:horizontal|horiz\.?|width)\b", r.name or "", re.I)
            and not re.search(r"\bmp\b|mega|line|vertical", r.unit or "", re.I)
        ):
            r.flag(
                "res_unit",
                "resolution: values like 3840 × 2160 are compared as vertical lines (2160) – "
                "unit 'lines (vertical)'",
            )
        if r.check_type in ("YESNO", "CONTAINS", "MANUAL") and r.unit:
            r.flag("unit_on_text", f"unit '{r.unit}' on a {r.check_type} check – numeric check, or remove the unit?")

        if r.mapping:
            if not parse_mapping(r.mapping):
                r.flag("map_form", "mapping isn't in term=number form (e.g. Wi-Fi 6E=6.5; Wi-Fi 7=7)")
            elif r.check_type != "MIN":
                r.flag("map_check", f"has a mapping (ranked values) but the check is {r.check_type} – ranked values are MIN")
        elif r.check_type == "MIN" and RANKED_RE.search(r.name):
            r.flag("ranked", "looks ranked (version / standard) but has no mapping – the number check can't read it")

        if not r.keywords:
            r.flag("no_kw", "no keywords – the wrong-attribute check is off for this row")
        else:
            terms = keyword_terms(r.keywords)
            short = [t for t in terms if len(re.sub(r"[\W_]", "", t.rstrip("*"))) < 2]
            if short:
                r.flag("kw_short", f"keyword(s) too short to mean anything: {', '.join(short)}", short)
            for term in terms:
                if term in short:
                    continue
                others = [
                    o.attr_id
                    for o in rows
                    if o is not r and ev_tokens[id(o)] and _hits(term, ev_tokens[id(o)])
                ]
                if len(others) >= 3:
                    preview = ", ".join(others[:4]) + ("…" if len(others) > 4 else "")
                    r.flag(
                        "kw_broad",
                        f"keyword '{term}' also matches the evidence of {len(others)} other rows "
                        f"({preview}) – too broad",
                        term,
                    )
            if own and r.evidence and not _hits(r.keywords, own):
                r.flag(
                    "kw_own",
                    "none of the keywords is in its own evidence"
                    f"{' or its spec line' if r.context else ''} – correct quotes would be flagged",
                )
            if sheet_tokens and not any(_hits(r.keywords, toks) for toks in sheet_tokens):
                r.flag(
                    "kw_no_sheet",
                    "no datasheet contains any keyword – add the datasheets' wording "
                    "(or datasheets rarely state it)",
                )

        if r.origin == "typical":
            backed = bool(
                r.evidence
                and ((client and client.contains(r.evidence)) or (sheets and sheets.contains(r.evidence)))
            )
            if not backed:
                r.flag(
                    "typical",
                    "not in the sample documents (typical for the category) – keep only if tenders ask for it",
                )
        elif r.origin in ("client", "datasheet"):
            if not r.evidence:
                r.flag("no_evidence", f"evidence_from is {r.origin} but no evidence was given")
            else:
                in_client = bool(client and client.contains(r.evidence))
                in_sheets = bool(sheets and sheets.contains(r.evidence))
                if not in_client and not in_sheets:
                    r.flag("ev_missing", "evidence not found in the documents – the attribute may be invented")
                elif r.origin == "client" and not in_client:
                    r.flag("ev_sheet", "evidence is from a datasheet, not the client spec")


def uncovered(spec_texts: Sequence[str], rows: Sequence[LibraryCheckRow]) -> list[tuple[int, str]]:
    """Return ``(page, line)`` for client spec lines not covered by any Library row's evidence."""
    wordings = [w for r in rows for w in [r.evidence, *r.context] if w]
    out: list[tuple[int, str]] = []
    for text in spec_texts:
        out.extend(uncovered_lines(text, wordings))
    return out


def suggest(r: LibraryCheckRow) -> list[tuple[str, str]]:
    """Generate mechanical ``(field_name, new_value)`` fixes for unambiguous flags."""
    edits: list[tuple[str, str]] = []
    kinds: dict[str, object] = dict(r.issues) if r.issues else {}

    drop: set[str] = set()
    broad_dropped = False
    for kind, data in r.issues:
        if kind == "kw_short" and isinstance(data, list):
            drop.update(str(x) for x in data)
        elif kind == "kw_broad" and isinstance(data, str) and len(tokens(data)) == 1:
            if keyword_matches_name_word(data, r.name) and not is_generic_keyword(data):
                # Never strip the core attribute-name keyword automatically; keep the row flagged (Z-01).
                continue
            drop.add(data)
            broad_dropped = True
    if drop:
        keep = [t for t in keyword_terms(r.keywords) if t not in drop]
        own = tokens(" ".join([r.evidence, *r.context]))
        still_matches = (not own) or any(_hits(t, own) for t in keep)
        has_specific = (not broad_dropped) or any(not is_generic_keyword(t) for t in keep)
        if keep and still_matches and has_specific:
            edits.append(("keywords", "; ".join(keep)))

    if "dir" in kinds and isinstance(kinds["dir"], str):
        edits.append(("check_type", kinds["dir"]))
    if "unit_on_text" in kinds:
        edits.append(("unit", NONE))
    if "no_unit" in kinds:
        match = UNIT_RE.search(" ".join([r.evidence, *r.context]))
        if match:
            unit_map = {"inches": "inch", "in": "inch", "cd/m2": "cd/m²", "vac": "V"}
            unit = unit_map.get(match.group(1).lower(), match.group(1))
            edits.append(("unit", unit))
    if "res_unit" in kinds:
        edits.append(("unit", "lines (vertical)"))
    if "prio" in kinds and r.default_priority.casefold() == "mandatory":
        edits.append(("default_priority", "Important"))
    return edits


def fix_text(edits: Sequence[tuple[str, str]]) -> str | None:
    """Format ``[(field_name, new_value), ...]`` as ``'Label → value'`` lines."""
    return "\n".join(f"{FIELDS[f]}{ARROW}{v}" for f, v in edits) or None


def split_fix_line(line: str) -> tuple[str, str] | None:
    """Split a fix line on the earliest separator (``→``, ``->``, ``=>``, ``:``, ``=``)."""
    best: tuple[int, str] | None = None
    for sep in FIX_SEPARATORS:
        idx = line.find(sep)
        if idx > 0 and (best is None or (idx, -len(sep)) < (best[0], -len(best[1]))):
            best = (idx, sep)
    if best is None:
        return None
    pos, sep = best
    return line[:pos].strip(), line[pos + len(sep) :].strip()


def parse_fix(text: str | None) -> tuple[list[tuple[str, str]], list[str]]:
    """Parse ``'Field: value'`` (or ``→``, ``=``, ``->``, ``=>``) lines into validated DB edits."""
    edits: list[tuple[str, str]] = []
    problems: list[str] = []
    for line in str(text or "").splitlines():
        if not line.strip():
            continue
        parts = split_fix_line(line)
        if parts is None:
            problems.append(f"no ':' in: {line.strip()} (write Field: new value)")
            continue
        label, value = parts
        field_key = FIELD_BY_LABEL.get(label.casefold())
        if field_key is None:
            problems.append(f"unknown field {label!r} (use {', '.join(FIELDS.values())})")
            continue
        if value == NONE:
            value = ""
        if field_key == "check_type":
            upper = value.upper()
            if upper not in CHECK_TYPES:
                problems.append(f"check {value!r} is not one of {', '.join(CHECK_TYPES)}")
                continue
            value = upper
        elif field_key == "default_priority":
            cap = value.capitalize()
            if cap not in LIBRARY_PRIORITIES:
                problems.append(f"priority {value!r} – use Important or Optional")
                continue
            value = cap
        edits.append((field_key, value))
    return edits, problems


def run_checks(
    rows: list[LibraryCheckRow],
    spec_texts: Sequence[str],
    client: DocText | None,
    sheets: DocText | None,
    sheet_tokens: Sequence[list[str]],
) -> list[tuple[int, str]]:
    """Run checks, populate ``row.fix``, and return uncovered client spec lines."""
    lines = [pair for text in spec_texts for pair in spec_lines(text)]
    check_rows(rows, client, sheets, sheet_tokens, lines)
    for row in rows:
        row.fix = suggest(row)
    return uncovered(spec_texts, rows)


def reference_labels(folder: Path) -> list[tuple[str, str]]:
    """Read label-like cells (columns A-C) from local legacy reference sheets (never sent to AI)."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    if not folder.exists():
        return out
    for file_path in sorted(folder.iterdir()):
        cells: list[str] = []
        try:
            suffix = file_path.suffix.lower()
            if suffix in (".xlsx", ".xlsm"):
                import openpyxl

                wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
                try:
                    for ws in wb.worksheets:
                        for row in ws.iter_rows(max_col=3, values_only=True):
                            cells.extend(v for v in row if isinstance(v, str))
                finally:
                    wb.close()
            elif suffix == ".csv":
                with open(file_path, newline="", encoding="utf-8-sig", errors="replace") as fh:
                    for row in csv.reader(fh):
                        cells.extend(row[:3])
            else:
                continue
        except Exception as exc:
            out.append((file_path.name, f"(could not read: {exc})"))
            continue

        for cell in cells:
            cleaned = " ".join(cell.split())
            word_count = len(tokens(cleaned))
            if not (REF_MIN_WORDS <= word_count <= REF_MAX_WORDS) or cleaned.startswith("="):
                continue
            key = cleaned.casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append((file_path.name, cleaned))
    return out


def unmatched_reference(
    labels: Sequence[tuple[str, str]],
    rows: Sequence[LibraryCheckRow],
) -> list[tuple[str, str]]:
    """Return reference-sheet labels not covered by any Library row's keywords or name."""
    stop = {"the", "of", "and", "or", "for", "a", "to", "in", "with", "type", "yes", "no"}
    names = [{t for t in tokens(r.name) if t not in stop and len(t) > 2} for r in rows]
    out: list[tuple[str, str]] = []
    for file_name, label in labels:
        toks = tokens(label)
        tok_set = set(toks)
        if any(r.keywords and _hits(r.keywords, toks) for r in rows):
            continue
        if any(n and (n <= tok_set or len(n & tok_set) >= 2) for n in names):
            continue
        out.append((file_name, label))
    return out


def keyword_targets(rows: Sequence[LibraryCheckRow]) -> list[tuple[LibraryCheckRow, str]]:
    """Return rows needing datasheet keyword suggestions (missing/unused/unfixable-broad)."""
    targets: list[tuple[LibraryCheckRow, str]] = []
    for row in rows:
        kinds = {k for k, _ in row.issues}
        has_kw_fix = any(f == "keywords" for f, _ in row.fix)
        if "kw_no_sheet" in kinds or "no_kw" in kinds:
            targets.append((row, "no datasheet uses any keyword"))
        elif "kw_broad" in kinds and not has_kw_fix:
            broad = [str(d) for k, d in row.issues if k == "kw_broad"]
            targets.append((row, "too broad: " + ", ".join(broad)))
    return targets


def filter_suggested_keywords(
    rows: Sequence[LibraryCheckRow],
    targets: Sequence[tuple[LibraryCheckRow, str]],
    reply_rows: Sequence[Mapping[str, object]],
    sheet_texts: Sequence[tuple[Path, str]],
) -> tuple[int, int]:
    """Keep only AI-suggested phrases found in at least one datasheet and not too broad.

    Returns ``(kept_count, rejected_count)`` and updates ``row.fix`` / ``row.flags`` in place.
    """
    by_id = {r.attr_id: r for r, _ in targets}
    sheet_toks = [tokens(text) for _, text in sheet_texts]
    ev_toks = {r.attr_id: tokens(" ".join([r.evidence, *r.context])) for r in rows}
    kept = 0
    rejected = 0

    for item in reply_rows:
        if not isinstance(item, Mapping):
            continue
        row = by_id.get(str(item.get("id", "")).strip())
        if row is None:
            continue
        base = next((val for field_name, val in row.fix if field_name == "keywords"), row.keywords)
        have = {t.casefold() for t in keyword_terms(base)}
        added: list[str] = []
        raw_kws = item.get("keywords")
        kw_list: Iterable[object] = raw_kws if isinstance(raw_kws, list) else []
        for raw_phrase in list(kw_list)[:KW_MAX_TERMS]:
            phrase = " ".join(str(raw_phrase).replace(";", " ").split())
            too_broad = (
                sum(
                    1
                    for other in rows
                    if other is not row and ev_toks[other.attr_id] and _hits(phrase, ev_toks[other.attr_id])
                )
                >= 3
            )
            if (
                not phrase
                or phrase.casefold() in have
                or len(re.sub(r"[\W_]", "", phrase)) < 2
                or not any(_hits(phrase, toks) for toks in sheet_toks)
                or too_broad
            ):
                rejected += 1
                continue
            added.append(phrase)
            have.add(phrase.casefold())

        if added:
            kept += len(added)
            merged = "; ".join([*keyword_terms(base), *added])
            row.fix = [(f, v) for f, v in row.fix if f != "keywords"] + [("keywords", merged)]
            row.flags.append(f"AI-suggested keywords, found in the datasheets: {', '.join(added)}")

    return kept, rejected


def write_review_csv(
    path: Path,
    rows: Sequence[LibraryCheckRow],
    gaps: Sequence[tuple[int, str]],
    ref_missing: Sequence[tuple[str, str]] = (),
    applied: Sequence[tuple[str, str]] = (),
) -> Path:
    """Write the Library review report CSV (UTF-8-SIG for clean Excel display)."""
    header = [
        "ID",
        "Section",
        "Attribute",
        "Unit",
        "Check",
        "Default priority",
        "What to look for",
        "Keywords",
        "Exclude",
        "Mapping",
        "From",
        "Evidence",
        "Spec line",
        "Flags",
        "Suggested fix",
    ]
    out: list[list[str]] = []
    for r in rows:
        section_label = f"{r.letter} {r.section}".strip() if r.letter else r.section
        out.append([
            r.attr_id,
            section_label,
            r.name,
            r.unit,
            r.check_type,
            r.default_priority,
            r.look_for,
            r.keywords,
            r.exclude,
            r.mapping,
            r.origin,
            r.evidence,
            " / ".join(r.context),
            " | ".join(r.flags),
            (fix_text(r.fix) or "").replace("\n", " ; "),
        ])
    for pg, line in gaps:
        out.append([
            "", "", "", "", "", "", "", "", "", "",
            "client spec",
            line,
            "",
            f"page {pg}: no Library row covers this requirement line",
            "",
        ])
    for file_name, label in ref_missing:
        out.append([
            "", "", "", "", "", "", "", "", "", "",
            f"reference {file_name}",
            label,
            "",
            "no Library row matches this label",
            "",
        ])
    for rid, text in applied:
        out.append([rid, "", "", "", "", "", "", "", "", "", "applied", text, "", "", ""])

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(out)
    return path
