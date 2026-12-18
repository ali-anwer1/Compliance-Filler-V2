"""Datasheet spec validation rules (quote check, keywords, hints, config detection).

# ported from legacy validate.py
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from compliance_agent.domain import NUMERIC_CHECKS, Attribute
from compliance_agent.validate.keywords import (
    GENERIC_KEYWORDS,
    _singular,
    found_terms,
    is_generic_keyword,
    is_hint_broad_word,
    keyword_matches_name_word,
    parse_terms,
    term_spans,
    tokens,
)
from compliance_agent.validate.numbers import (
    NUMBER_RE,
    ambiguous_eu_thousands,
    ambiguous_resolution_in_text,
    canonical_unit,
    convert_unit,
    leading_zero_decimal_comma,
    normalise_number,
    number_in,
    parse_span,
    parse_span_with_units,
    plain_number_text,
    quote_units_for_number,
    same_number,
    span_text,
    strip_thousands_commas,
    to_cell_value,
    unwrap_json_value,
    value_supported,
)
from compliance_agent.validate.quotes import DocText, quote_too_short

HEDGE_RE = re.compile(
    r"\b(implied|implies|not explicitly|not stated|not mentioned|not specified|not listed|assumed|"
    r"inferred|presumably)\b",
    re.I,
)
HEDGED_SOURCE = "AI value dropped – its own quote said it isn't stated"
INTERPRET_RE = re.compile(r"convert|interpret|diameter|conflict|assum|estimat|approx", re.I)
CONFIG_RE = re.compile(r"\boptions?\b|best of|configuration", re.I)
GUESS_RE = re.compile(
    r"infer|\bimpl(y|ied|ies|icit|icitly)\b|\blikely\b|typical|presum|guess|probabl|deduc",
    re.I,
)
WEB_RE = re.compile(r"\bWEB\s*:", re.I)
URL_RE = re.compile(r"https?://\S+", re.I)
CONVERT_RE = re.compile(r"convert\w*", re.I)
_RISKY_RE = re.compile(r"diameter|conflict|assum|estimat|approx", re.I)
_PAGE_RE = re.compile(r"\b(?:page|p\.?)\s*(\d+)\b", re.I)

# Operating modes (Normal / Eco / Quiet …) are not hardware configurations (T-01, U-04).
# Exclude non-mode technical terms that reuse Full/High/Low (V-04).
_NON_MODE_PHRASES_RE = re.compile(
    r"(?:"
    r"\beco[- ]?friendly\b"
    r"|\bfull\s+on\s*/\s*(?:full\s+)?off\b"
    r"|\b(?:high|full|low)\s+speed(?:\s*/\s*(?:high|full|low)\s+speed)*\b"
    r"|\b(?:low|high)(?:\s*/\s*(?:low|high))?\s+impedance\b"
    r"|\bimpedance\s*[:(]?\s*(?:low|high)(?:\s*/\s*(?:low|high))?\b"
    r"|\d+(?:\.\d+)?\s*(?:k?hz|[mg]hz|°\s*[cf]|[cf])\s+(?:low|high)\b"
    r"|\b(?:low|high)(?:\s*/\s*(?:low|high))?\s+(?:frequency|freq\.?|temp(?:erature)?|pass|cut|voltage|current|pressure|humidity)\b"
    r")",
    re.I,
)


def _value_mode_re(word: str) -> re.Pattern[str]:
    """Match a generic word (High/Low/Full/Boost) only when it labels a value or mode pair."""
    return re.compile(
        rf"(?:"
        rf"\(\s*{word}\s*\)"
        rf"|\b{word}\s*(?::|mode\b|/|\d)"
        rf"|/\s*{word}\b"
        rf"|\d\s*(?:[a-zA-Z%°²]+\s+)?{word}\b"
        rf")",
        re.I,
    )


_CORE_MODES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Normal", re.compile(r"\bnormal\b", re.I)),
    ("Eco", re.compile(r"\b(?:(?:super[- ]?)?eco(?:\d|\+(?!\w))?|economy)(?=\b|\s|$|[,;:/)\]])", re.I)),
    ("Quiet", re.compile(r"\b(?:quiet|silent|silence|whisper)\b", re.I)),
)
_LABELED_MODES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("High", _value_mode_re(r"high")),
    ("Low", _value_mode_re(r"low")),
    ("Full", _value_mode_re(r"full(?!\s*hd\b)")),
    ("Boost", _value_mode_re(r"boost")),
)
_EXTRA_MODES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Standard", re.compile(r"\bstandard\b", re.I)),
    ("Dynamic", re.compile(r"\bdynamic\b", re.I)),
    ("Bright", re.compile(r"\bbright\b", re.I)),
)

WRONG_ATTR = "wrong attribute?"
CONVERSION = "conversion / interpretation"
GUESS_FLAG = "source suggests the value was inferred"
CONVERSION_UNCHANGED = (
    "source says converted, but the number is unchanged from the datasheet – check the unit"
)
HINT_PREFIX = "Not stated, but the datasheet mentions"

_PACKAGE_CONTENT_RE = re.compile(
    r"\b(?:package\s+contents|in\s+the\s+box|included\s+accessories|box\s+contents|packing\s+list)\b",
    re.I,
)
_RELATED_SOURCE_RE = re.compile(
    r"\b(?:ordering\s+(?:information|info|guide|table|part|numbers?|matrix|list)|"
    r"related\s+products?|compatible\s+(?:products?|controllers?|switches?|accessories)|"
    r"optional\s+accessories|sold\s+separately)\b",
    re.I,
)
_SEPARATE_PRODUCT_QUOTE_RE = re.compile(
    r"(?:\b(?:sold\s+separately|optional\s+accessor(?:y|ies)|related\s+products?|for\s+ordering\s+only|"
    r"ordering\s+(?:code|info|part)|add-?on\s+license)\b"
    r"|\b\d+\s+ap\s+license\b"
    r"|\bwireless\s+lan\s+controller\b.*\blicense\b"
    r"|\bcontroller\s+with\s+\d+\s+ap\b)",
    re.I,
)


def _model_id_in_quote(model: str, quote: str) -> bool:
    q_low = (quote or "").casefold()
    q_compact = re.sub(r"[^a-z0-9]+", "", q_low)
    for tok in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", (model or "").casefold()):
        has_digit = any(ch.isdigit() for ch in tok)
        if not (has_digit or len(tok) >= 5):
            continue
        if tok in q_low or tok.replace("-", "") in q_compact:
            return True
    return False


def related_product_reason(quote: str, source: str, model: str) -> str:
    """Flag specs quoted from ordering, accessories, or related-products tables for another product (Z-02)."""
    if not (quote or "").strip():
        return ""
    if _PACKAGE_CONTENT_RE.search(source or "") or _PACKAGE_CONTENT_RE.search(quote):
        return ""
    if _model_id_in_quote(model, quote):
        return ""
    if _SEPARATE_PRODUCT_QUOTE_RE.search(quote):
        if "controller" in (model or "").casefold() and not re.search(r"sold\s+separately|optional\s+accessor", quote, re.I):
            return ""
        return "quote appears to describe a different product, license, or optional accessory – confirm it applies to this model"
    if _RELATED_SOURCE_RE.search(source or ""):
        return "source is an ordering, accessories, or related-products section without this model name – confirm it applies to this model"
    return ""


_DIAGRAM_SOURCE_RE = re.compile(
    r"\b(?:diagram|figure|fig\.?|chart|graphic|illustration|architecture)\b",
    re.I,
)
_FEATURE_LIST_SOURCE_RE = re.compile(
    r"\b(?:feature|spec|table|list|capabilit\w*|function\w*|matrix|module|protection|package|included|summary|overview)\b",
    re.I,
)
_PROBLEM_QUOTE_RE = re.compile(
    r"(?:\b(?:are|is)\s+on\s+the\s+rise\b|\bgrowing\s+threat\b|"
    r"\bincreasingly\s+(?:common|frequent|sophisticated|prevalent)\b|"
    r"\bposes?\s+(?:a\s+)?(?:serious\s+|major\s+)?(?:risk|threat|danger)\b|"
    r"\b(?:threats?|attacks?|breaches?|incidents?)\b[^.]{0,60}\b(?:are\s+growing|are\s+increasing|on\s+the\s+rise|continue\s+to\s+(?:grow|rise))\b)",
    re.I,
)
_PRODUCT_CLAIM_RE = re.compile(
    r"\b(?:blocks?|prevents?|protects?|detects?|stops?|defends?|filters?|mitigates?|remediates?|"
    r"scans?|removes?|supports?|includes?|provides?|offers?|features?|enables?|built[- ]?in|integrated|yes)\b",
    re.I,
)


def yesno_weak_quote_reason(value_text: str, quote: str, source: str) -> str:
    """Flag YESNO 'Yes' when quote is only a bare diagram term or threat/problem prose (Z-03)."""
    if (value_text or "").strip().casefold() != "yes":
        return ""
    q = (quote or "").strip()
    if not q or WEB_RE.search(source or ""):
        return ""
    if _PROBLEM_QUOTE_RE.search(q) and not _PRODUCT_CLAIM_RE.search(q):
        return (
            "quote describes a threat or problem, not that the product does it – "
            "give a quote that says the product provides or supports it"
        )
    toks = tokens(q)
    if len(toks) == 1:
        if _DIAGRAM_SOURCE_RE.search(source or ""):
            return (
                "quote is only a bare term from a diagram – "
                "give a quote that says the product provides or supports it"
            )
        is_bullet_or_list = bool(_FEATURE_LIST_SOURCE_RE.search(source or "")) or q.startswith(
            ("•", "-", "–", "✓", "✔", "☑")
        )
        if not is_bullet_or_list:
            return (
                "quote is only a bare term – "
                "give a quote that says the product provides or supports it"
            )
    return ""

_REVIEW_LABELS = {
    "auto": "Auto",
    "auto_config": "Auto (config)",
    "pending": "Pending",
    "ok": "OK",
}


def legacy_review_label(review: str) -> str:
    """Convert v2 DB review enum (``auto``, ``auto_config``, ``pending``, ``ok``) to v1 label."""
    return _REVIEW_LABELS.get(review, review)


@dataclass
class ValidatedSpecRow:
    """One validated attribute row ready for reporting and ``spec_values`` persistence."""

    model: str
    attr_id: str
    value: str | int | float
    value_text: str
    num: float | None
    num2: float | None
    yes_no: int | None
    stated: int
    source: str
    page: int | None
    quote: str
    options: str
    review: str  # 'auto' | 'auto_config' | 'pending' | 'ok'
    reasons: list[str] = field(default_factory=list)


@dataclass
class SpecValidationResult:
    """Full validation result for one datasheet extraction."""

    model: str
    brand: str = ""
    ai_model_name: str = ""
    configuration: str = ""
    quote_checked: bool = True
    rows: list[ValidatedSpecRow] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)

    @property
    def pending(self) -> list[ValidatedSpecRow]:
        return [r for r in self.rows if r.review == "pending"]

    @property
    def config_rows(self) -> list[ValidatedSpecRow]:
        return [r for r in self.rows if r.review == "auto_config"]

    @property
    def quote_failures(self) -> list[ValidatedSpecRow]:
        return [
            r
            for r in self.rows
            if any("quote" in msg and not msg.startswith(WRONG_ATTR) for msg in r.reasons)
        ]

    @property
    def attribute_flags(self) -> list[ValidatedSpecRow]:
        return [
            r
            for r in self.rows
            if any(msg.startswith((WRONG_ATTR, "verifier:")) for msg in r.reasons)
        ]


def _t(v: object) -> str:
    return "" if v is None else str(v).strip()


def value_to_text(v: object) -> str:
    """Normalize raw JSON value field (turning JSON booleans into Yes/No)."""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    return _t(v)


def _quote_parts(text: str) -> list[str]:
    """Split a quote on newlines, semicolons, commas, slashes, and 'and', stripping list headings before ':' (CC-07)."""
    parts: list[str] = []
    for line in re.split(r"\r?\n", text or ""):
        chunk = line.strip()
        if not chunk:
            continue
        m_head = re.match(r"^([^:\n]+?):\s+(.+)$", chunk)
        # Skip numeric ratio/aspect colons like "16:9" or "1000:1".
        if (
            m_head
            and not re.search(r"\d$", m_head.group(1).strip())
            and not re.match(r"^1\b", m_head.group(2).strip())
        ):
            body_items = [p.strip() for p in re.split(r"[;,/]|\band\b", m_head.group(2).strip(), flags=re.I) if p.strip()]
            # Only strip the heading before ':' when the body lists multiple items (keep "Packaging weight: 50 kg." whole).
            if len(body_items) >= 2:
                parts.extend(body_items)
                continue
        parts.extend(p.strip() for p in re.split(r"[;,/]|\band\b", chunk, flags=re.I) if p.strip())
    return parts


def _part_has_value(part: str, value_text: str, check_type: str, mapping: str) -> bool:
    ct = (check_type or "").upper()
    if ct in ("MIN", "MAX", "RANGE") and NUMBER_RE.match(value_text):
        return value_supported(value_text, part, mapping)
    if ct == "COVERS":
        span = parse_span(value_text)
        if span:
            return all(number_in(n, part) for n in set(span))
    return True


def keyword_reasons(
    attr: Attribute | None,
    text: str,
    what: str = "quote",
    *,
    value_text: str = "",
    check_type: str = "",
) -> list[str]:
    """Check Library ``keywords`` / ``exclude`` against ``text``, ignoring excluded siblings on shared lines (CC-07)."""
    if attr is None or not any(len(t) >= 2 and t[0].isalpha() for t in tokens(text)):
        return []
    reasons: list[str] = []
    if attr.keywords and not found_terms(attr.keywords, text):
        reasons.append(f"{WRONG_ATTR} the {what} has none of the keywords ({attr.keywords})")
    bad = found_terms(attr.exclude, text) if attr.exclude else []
    if bad:
        parts = _quote_parts(text)
        kw_parts = [p for p in parts if not attr.keywords or found_terms(attr.keywords, p)]
        ct = check_type or attr.check_type
        clean_supported = any(
            not found_terms(attr.exclude, p)
            and _part_has_value(p, value_text, ct, attr.mapping or "")
            for p in kw_parts
        )
        if not clean_supported:
            reasons.append(f"{WRONG_ATTR} the {what} mentions {', '.join(bad)}")
    return reasons


def quote_reasons(
    value_text: str,
    quote: str,
    source: str,
    check_type: str,
    doc: DocText | None,
    attr: Attribute | None = None,
) -> list[str]:
    """Validate verbatim quote presence, keywords/exclude, and numeric support."""
    if value_text.lower() == "not stated" or WEB_RE.search(source):
        return []
    if doc is None:
        return ["quote not checked – no text could be extracted from the PDF"]
    if not quote.strip():
        return ["no quote given"]
    if quote_too_short(quote):
        return ["quote too short to check"]
    if not doc.contains(quote):
        parts = [p for p in re.split(r"\s*;\s*", quote) if p.strip()]
        if (
            len(parts) < 2
            or not all(doc.contains(p) for p in parts if not quote_too_short(p))
            or all(quote_too_short(p) for p in parts)
        ):
            return ["quote not found in the PDF text"]

    reasons = keyword_reasons(attr, quote, value_text=value_text, check_type=check_type)
    mapping = attr.mapping if attr else ""
    if check_type in ("MIN", "MAX", "RANGE") and NUMBER_RE.match(value_text) and not INTERPRET_RE.search(source):
        if not value_supported(value_text, quote, mapping):
            reasons.append("number not in the quote")
    if check_type == "COVERS" and not INTERPRET_RE.search(source):
        span = parse_span(value_text)
        if span and not all(number_in(n, quote) for n in set(span)):
            reasons.append("number not in the quote")
    return reasons


_REC_ATTR_NAME_RE = re.compile(r"\b(?:recommend(?:ed)?|typical|optimal)\b", re.I)
_REC_OR_TYPICAL_RE = re.compile(r"\b(?:recommend(?:ed)?|typical)\b", re.I)
_MAX_WORD_RE = re.compile(r"\bmax(?:imum)?\b", re.I)
_SLASH_SPEED_RE = re.compile(
    r"\b(\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)+)\s*"
    r"(kbps|mbps|gbps|kb/s|mb/s|gb/s|kbit/s|mbit/s|gbit/s|hz|khz|mhz|ghz)\b",
    re.I,
)


def slash_speed_reason(
    value_text: str,
    check_type: str,
    quote: str,
    target_unit: str = "",
) -> str:
    """Flag MIN speeds when a quote lists slash-separated speeds with a higher value (e.g. 10/100/1000 Mbps) (CC-04)."""
    if (check_type or "").upper() != "MIN" or not NUMBER_RE.match(value_text) or not quote:
        return ""
    val = float(value_text)
    for m in _SLASH_SPEED_RE.finditer(quote):
        nums = [float(p.strip()) for p in m.group(1).split("/")]
        top = max(nums)
        unit_tok = m.group(2)
        if target_unit and canonical_unit(unit_tok) != canonical_unit(target_unit):
            cv, _ = convert_unit(top, unit_tok, target_unit)
            if cv is not None:
                top = float(cv)
        if top > val and not same_number(val, top):
            return (
                f"quote lists speeds {m.group(1)} {unit_tok} – "
                f"use the highest speed ({top:g})"
            )
    return ""


def _value_paired_with_max(quote: str, value_text: str, alt_value: str = "") -> bool:
    """True when the extracted number sits in a 'max/maximum' part of ``quote`` without 'recommended/typical' (DD-07)."""
    nums: list[float] = []
    for raw in (value_text, alt_value):
        if NUMBER_RE.match(raw or ""):
            nums.append(float(raw))
    if not nums or not quote:
        return False
    parts = [p.strip() for p in re.split(r"[,;/\r\n]+", quote) if p.strip()]
    for part in parts:
        if _MAX_WORD_RE.search(part) and not _REC_OR_TYPICAL_RE.search(part):
            if any(number_in(n, part) for n in nums):
                return True
    return False


def recommended_vs_max_reason(
    attr: Attribute | None,
    value_text: str,
    check_type: str,
    quote: str,
    source: str,
    options: str,
    *,
    quote_check_value: str = "",
) -> str:
    """Flag MIN/MAX/RANGE values drawn from recommended/typical figures or contradicted by a maximum in options (AA-02, DD-07)."""
    if value_text == "Not stated" or check_type not in ("MIN", "MAX", "RANGE"):
        return ""
    if attr is not None and _REC_ATTR_NAME_RE.search(attr.name or ""):
        return ""
    rec_match = _REC_OR_TYPICAL_RE.search(f"{quote} {source}")
    if rec_match and (
        _REC_OR_TYPICAL_RE.search(source or "")
        or not _value_paired_with_max(quote, value_text, quote_check_value)
    ):
        return (
            f"quote/source mentions '{rec_match.group(0)}' rather than maximum – "
            "confirm the right figure was taken"
        )
    if _MAX_WORD_RE.search(options or "") and NUMBER_RE.match(value_text):
        val = float(value_text)
        opt_nums = [
            float(strip_thousands_commas(n))
            for n in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", options or "")
        ]
        if any(not same_number(n, val) for n in opt_nums):
            return (
                f"options list a different maximum ({options.strip()}) than value {value_text} – "
                "confirm maximum vs recommended"
            )
    return ""


def operating_mode_reason(value_text: str, quote: str, source: str, options: str) -> str:
    """Flag rows that mention operating modes (Normal/Eco/Quiet/High/Low/Full/Boost) so they go to Review (T-01, U-04).

    Operating modes on the same product are not buyable hardware configurations. If several modes
    appear in the quote/source/options, or an operating mode is listed in ``options``, return a
    reason string so the row is sent to ``pending`` instead of ``auto`` / ``auto_config``.
    """
    if value_text == "Not stated":
        return ""
    clean_combined = _NON_MODE_PHRASES_RE.sub("", f"{quote} {source} {options}")
    clean_options = _NON_MODE_PHRASES_RE.sub("", options)
    core_hits = [label for label, rx in _CORE_MODES if rx.search(clean_combined)]
    labeled_hits = [label for label, rx in _LABELED_MODES if rx.search(clean_combined)]
    extra_hits = (
        [label for label, rx in _EXTRA_MODES if rx.search(clean_combined)]
        if (core_hits or labeled_hits)
        else []
    )
    all_hits = list(dict.fromkeys([*core_hits, *labeled_hits, *extra_hits]))
    options_modes = [
        label for label, rx in (*_CORE_MODES, *_LABELED_MODES) if rx.search(clean_options)
    ]
    if len(all_hits) >= 2:
        return f"several operating modes listed ({', '.join(all_hits)}) – check that the right mode was used"
    if options_modes:
        return f"operating mode listed in options ({', '.join(options_modes)}) – check that the right mode was used"
    return ""


def review_reasons(
    value_text: str,
    source: str,
    check_type: str,
    web: bool = False,
) -> list[str]:
    """Rule-based flags on extracted value and source (excluding quote text checks)."""
    reasons: list[str] = []
    v = value_text.lower()
    stated = v != "not stated"
    is_number = bool(NUMBER_RE.match(value_text))

    if v == "no":
        reasons.append("value No – confirm the feature is really absent")
    if WEB_RE.search(source):
        reasons.append("web source – open the link")
        if not URL_RE.search(source):
            reasons.append("web source without a URL")
        if not web:
            reasons.append("web source but web search was off")
    if INTERPRET_RE.search(source):
        reasons.append(CONVERSION)
    if stated and GUESS_RE.search(source):
        reasons.append(GUESS_FLAG)
    if stated and "not stated" in source.lower():
        reasons.append("source says not stated")
    if check_type in ("MIN", "MAX", "RANGE") and not is_number and stated:
        reasons.append("expected a number")
    if check_type == "COVERS" and stated and parse_span(value_text) is None:
        reasons.append("expected a range (lower to upper) or one number")
    if check_type == "YESNO" and v not in ("yes", "no", "not stated"):
        reasons.append("expected Yes or No")
    if stated and source == "":
        reasons.append("no source given")
    return reasons


def _numbers_in_quote(value_text: str, quote: str, check_type: str) -> bool:
    if check_type == "COVERS":
        span = parse_span(value_text)
        return bool(span) and all(number_in(n, quote) for n in set(span))
    return bool(NUMBER_RE.match(value_text)) and number_in(value_text, quote)


def split_conversion_flag(
    reasons: list[str],
    value_text: str,
    quote: str,
    source: str,
    check_type: str = "",
) -> list[str]:
    """Relax false-positive conversion/guess flags when the quote already contains the number (D32)."""
    if not _numbers_in_quote(value_text, quote, check_type):
        return reasons
    if GUESS_FLAG in reasons and not GUESS_RE.search(re.sub(r"typical", "", source, flags=re.I)):
        reasons = [r for r in reasons if r != GUESS_FLAG]
    if CONVERSION not in reasons or _RISKY_RE.search(source):
        return reasons
    if check_type == "COVERS" or not CONVERT_RE.search(source):
        return [r for r in reasons if r != CONVERSION]
    if re.search(r"\bnits?\b", source + " " + quote, re.I) and re.search(r"cd\s*/\s*m", source, re.I):
        return [r for r in reasons if r != CONVERSION]
    return [CONVERSION_UNCHANGED if r == CONVERSION else r for r in reasons]


def _hint_hits(
    attr: Attribute | None,
    doc: DocText,
    *,
    shared_terms: frozenset[str] = frozenset(),
) -> list[tuple[list[str], bool]]:
    """Return matching hint terms only when a PDF block shows a phrase, 2+ attribute words, or a specific 1-word name (CC-02)."""
    if attr is None or not attr.keywords:
        return []
    multi_terms: list[tuple[list[str], bool]] = []
    single_terms: list[tuple[list[str], bool]] = []
    for t, p in parse_terms(attr.keywords):
        if sum(ch.isalnum() for tok in t for ch in tok) < 2:
            continue
        raw = " ".join(t) + ("*" if p else "")
        if is_generic_keyword(raw):
            continue
        if len(t) >= 2:
            multi_terms.append((t, p))
        elif len(t) == 1:
            single_terms.append((t, p))
    if not multi_terms and not single_terms:
        return []

    name_words = [
        w for w in tokens(attr.name)
        if sum(ch.isalnum() for ch in w) >= 2 and w not in GENERIC_KEYWORDS
    ]
    is_one_word_name = len(name_words) == 1

    blocks = getattr(doc, "block_tokens", None) or [toks for toks, _ in doc.versions]
    for btoks in blocks:
        # 1. A multi-word keyword phrase matching inside one block is strong signal on its own.
        phrase_hits = [(t, p) for t, p in multi_terms if term_spans(t, p, btoks)]
        if phrase_hits:
            return phrase_hits

        # 2. A specific single-word term (e.g. a 1-word attribute name or unique exact name word like "Rollback").
        strong_single_hits: list[tuple[list[str], bool]] = []
        matched_kw_hits: list[tuple[list[str], bool]] = []
        matched_positions: set[int] = set()
        for t, p in single_terms:
            spans = term_spans(t, p, btoks)
            if not spans:
                continue
            matched_kw_hits.append((t, p))
            for a, _b in spans:
                matched_positions.add(a)
            w = t[0]
            if w in shared_terms or _singular(w) in shared_terms:
                continue
            if is_hint_broad_word(w, p):
                continue
            raw = w + ("*" if p else "")
            if is_one_word_name or (not p and len(w) >= 6 and keyword_matches_name_word(raw, attr.name)):
                strong_single_hits.append((t, p))
        if strong_single_hits:
            return strong_single_hits

        if not matched_kw_hits:
            continue

        # 3. Two different words (at distinct token positions) from name + keywords inside the same PDF block.
        for w in name_words:
            for a, _b in term_spans([w], False, btoks):
                matched_positions.add(a)
        for t, p in multi_terms:
            for w in t:
                if sum(ch.isalnum() for ch in w) >= 2 and w not in GENERIC_KEYWORDS:
                    for a, _b in term_spans([w], False, btoks):
                        matched_positions.add(a)
        if len(matched_positions) >= 2:
            return matched_kw_hits
    return []


def not_stated_hint(
    attr: Attribute | None,
    doc: DocText,
    *,
    shared_terms: frozenset[str] = frozenset(),
) -> str:
    """Return a hint flag when a Not stated attribute's specific keywords appear in the PDF (Z-04)."""
    hits = _hint_hits(attr, doc, shared_terms=shared_terms)
    if not hits:
        return ""
    shown = ", ".join(" ".join(t) for t, _ in hits[:3])
    return f"{HINT_PREFIX} {shown} – check it isn't there"


def explained_hints(
    rows: list[ValidatedSpecRow],
    hits_by_id: Mapping[str, list[tuple[list[str], bool]]],
) -> None:
    """Drop 'Not stated, but …' hints when another stated attribute's quote explains every hit (D31)."""
    quotes = [tokens(r.quote) for r in rows if r.quote and r.stated]
    for row in rows:
        hits = hits_by_id.get(row.attr_id)
        if not hits or not any(x.startswith(HINT_PREFIX) for x in row.reasons):
            continue
        if all(any(term_spans(t, p, q) for q in quotes) for t, p in hits):
            row.reasons = [x for x in row.reasons if not x.startswith(HINT_PREFIX)]
            if not row.reasons:
                row.review = "auto"


def extract_page_number(source: str, raw_page: object = None) -> int | None:
    """Extract an integer page number from an explicit ``page`` field or ``source`` string."""
    if isinstance(raw_page, int) and not isinstance(raw_page, bool) and raw_page > 0:
        return raw_page
    if isinstance(raw_page, str) and raw_page.strip().isdigit():
        num = int(raw_page.strip())
        if num > 0:
            return num
    match = _PAGE_RE.search(source or "")
    return int(match.group(1)) if match else None


def parse_typed_spec(
    cell_val: object,
    check_type: str,
) -> tuple[int, float | None, float | None, int | None, str]:
    """Return ``(stated, num, num2, yes_no, display_text)`` for SQLite storage."""
    display = str(cell_val)
    if display.casefold() == "not stated" or not display.strip():
        return 0, None, None, None, "Not stated"
    if check_type in ("MIN", "MAX", "RANGE"):
        if isinstance(cell_val, (int, float)) and not isinstance(cell_val, bool):
            return 1, float(cell_val), None, None, display
        return 1, None, None, None, display
    if check_type == "COVERS":
        span = parse_span(display)
        if span is not None:
            return 1, float(span[0]), float(span[1]), None, display
        return 1, None, None, None, display
    if check_type == "YESNO":
        low = display.strip().casefold()
        if low == "yes":
            return 1, None, None, 1, "Yes"
        if low == "no":
            return 1, None, None, 0, "No"
        return 1, None, None, None, display
    return 1, None, None, None, display


def datasheet_text(pdf: Path | None) -> DocText | None:
    """Extract selectable text for quote checking, or None if missing/image-only."""
    if pdf is None:
        return None
    from compliance_agent.pdf.text import NoTextLayer, UnreadablePDF, pdf_texts, pdf_to_text

    try:
        pdf_to_text(pdf)
        return DocText(pdf_texts(pdf))
    except (NoTextLayer, UnreadablePDF):
        return None


def validate_specs(
    model: str,
    data: dict,
    library: Sequence[Attribute],
    *,
    doc: DocText | None = None,
    web: bool = False,
    allow_no_quotes: bool = False,
) -> SpecValidationResult:
    """Validate one AI datasheet reply against ``library`` and ``doc``.

    # ported from legacy validate.validate
    """
    from compliance_agent.validate.keywords import BadOutput

    check_type = {a.attr_id: a.check_type for a in library}
    attr_by_id = {a.attr_id: a for a in library}
    lib_ids = [a.attr_id for a in library]
    term_attr_counts: Counter[str] = Counter()
    for a in library:
        seen_one = {t[0] for t, _p in parse_terms(a.keywords) if len(t) == 1}
        for tok in seen_one:
            term_attr_counts[tok] += 1
    shared_hint_terms = frozenset(tok for tok, cnt in term_attr_counts.items() if cnt >= 2)

    ai_rows = data.get("rows") or []
    if not isinstance(ai_rows, list) or not ai_rows:
        raise BadOutput("the output contains no rows.")

    compact = any(isinstance(r, dict) and "page" in r and "source" not in r for r in ai_rows)
    raw_pages: dict[str, object] = {}
    if compact:
        given = {_t(r.get("id")).upper() for r in ai_rows if isinstance(r, dict)}
        expanded: list[object] = []
        for r in ai_rows:
            if isinstance(r, dict):
                rid = _t(r.get("id")).upper()
                if "page" in r:
                    raw_pages[rid] = r.get("page")
                page_txt = f"Page {r['page']}" if _t(r.get("page")) else ""
                expanded.append({**r, "source": page_txt})
            else:
                expanded.append(r)
        expanded.extend(
            {"id": i, "value": "Not stated", "source": "", "quote": ""}
            for i in lib_ids
            if i not in given
        )
        ai_rows = expanded

    has_quotes = any(isinstance(r, dict) and "quote" in r for r in ai_rows)
    res = SpecValidationResult(
        model=model,
        brand=_t(data.get("brand")),
        ai_model_name=_t(data.get("model")),
        configuration=_t(data.get("configuration")),
        quote_checked=has_quotes or not allow_no_quotes,
    )

    seen: set[str] = set()
    dups: dict[str, list[str]] = {}
    hint_hits: dict[str, list[tuple[list[str], bool]]] = {}

    for r in ai_rows:
        if not isinstance(r, dict):
            res.dropped.append("(row is not an object)")
            continue
        id_ = _t(r.get("id")).upper()
        if id_ not in check_type:
            res.dropped.append(id_ or "(blank ID)")
            continue
        if id_ in seen:
            dups.setdefault(id_, []).append(value_to_text(r.get("value")) or "Not stated")
            continue
        seen.add(id_)

        raw_val_field = r.get("value")
        unwrapped_val, json_val_err = unwrap_json_value(raw_val_field)
        value_text = (
            unwrapped_val
            if isinstance(raw_val_field, (dict, list)) or json_val_err or unwrapped_val != value_to_text(raw_val_field)
            else value_to_text(raw_val_field)
        )
        if value_text == "" or value_text.lower() == "not stated":
            value_text = "Not stated"
        raw_value_text = value_text
        dec_comma_err = ""
        if check_type[id_] in NUMERIC_CHECKS and not json_val_err:
            dec_comma_err = leading_zero_decimal_comma(raw_value_text)
            if not dec_comma_err:
                value_text = strip_thousands_commas(value_text)

        source = _t(r.get("source"))
        quote = _t(r.get("quote"))
        options = _t(r.get("options"))
        attr_obj = attr_by_id[id_]
        quote_check_value = value_text
        extra_reasons: list[str] = []
        if json_val_err:
            extra_reasons.append(json_val_err)
        if dec_comma_err:
            extra_reasons.append(dec_comma_err)

        if check_type[id_] == "COVERS" and value_text != "Not stated" and not dec_comma_err and not json_val_err:
            raw_span = parse_span(value_text)
            span, conv_note, span_err = parse_span_with_units(value_text, attr_obj.unit, attr_obj.name)
            if span is not None:
                if conv_note:
                    quote_check_value = span_text(*raw_span) if raw_span is not None else value_text
                    value_text = span_text(*span)
                    source = f"{source} ({conv_note})" if source else conv_note
            elif span_err:
                extra_reasons.append(span_err)

        if check_type[id_] in ("MIN", "MAX", "RANGE") and not dec_comma_err and not json_val_err:
            value_text = plain_number_text(value_text)
            quote_check_value = value_text
            if value_text != "Not stated" and not NUMBER_RE.match(value_text):
                n, conv = normalise_number(value_text, attr_obj.unit, attr_obj.name)
                if n is not None:
                    # Preserve pre-conversion digits only for exact unit conversions (months->years, etc.).
                    m_pre = re.search(r"([+-]?\d+(?:\.\d+)?)\s+[a-z°%/\"]+\s*->", conv or "")
                    value_text = str(n)
                    quote_check_value = m_pre.group(1) if m_pre else value_text
                    if conv:
                        source = f"{source} ({conv})" if source else conv
                elif conv:
                    extra_reasons.append(conv)

            eu_tok = ambiguous_eu_thousands(
                raw_value_text,
                quote,
                float(value_text) if NUMBER_RE.match(value_text) else None,
            )
            if eu_tok:
                extra_reasons.append(
                    f"number {eu_tok!r} could be a European thousands separator – check value"
                )
            elif (
                value_text != "Not stated"
                and NUMBER_RE.match(value_text)
                and quote
            ):
                ambig_res = ambiguous_resolution_in_text(
                    float(value_text), quote, attr_obj.unit, attr_obj.name
                )
                if ambig_res:
                    extra_reasons.append(ambig_res)
                if canonical_unit(attr_obj.unit) and not INTERPRET_RE.search(source):
                    val_num = float(value_text)
                    q_units = quote_units_for_number(val_num, quote)
                    target_canon = canonical_unit(attr_obj.unit)
                    if q_units and not any(canonical_unit(u) == target_canon for u in q_units):
                        converted_note = ""
                        converted_val: int | float | None = None
                        for u in q_units:
                            cv, note = convert_unit(val_num, u, attr_obj.unit)
                            if cv is not None:
                                converted_val, converted_note = cv, note
                                break
                        if converted_val is not None:
                            quote_check_value = value_text
                            value_text = str(converted_val)
                            source = f"{source} ({converted_note})" if source else converted_note
                        else:
                            extra_reasons.append(
                                f"unit mismatch: quote says {q_units[0]!r}, Library expects {attr_obj.unit!r}"
                            )

        if value_text != "Not stated" and doc is not None and HEDGE_RE.search(quote) and not doc.contains(quote):
            value_text, quote, options, source = "Not stated", "", "", HEDGED_SOURCE
            quote_check_value = "Not stated"
            extra_reasons.clear()
        if options and options.lower() not in source.lower():
            source = f"{source}; options: {options}" if source else f"options: {options}"

        reasons = review_reasons(value_text, source, check_type[id_], web)
        reasons.extend(extra_reasons)
        rel_flag = related_product_reason(quote, source, model) if value_text != "Not stated" else ""
        if rel_flag:
            reasons.append(rel_flag)
        mode_flag = operating_mode_reason(value_text, quote, source, options)
        if mode_flag:
            reasons.append(mode_flag)
        rec_flag = recommended_vs_max_reason(
            attr_obj, value_text, check_type[id_], quote, source, options,
            quote_check_value=quote_check_value,
        )
        if rec_flag:
            reasons.append(rec_flag)
        speed_flag = slash_speed_reason(value_text, check_type[id_], quote, attr_obj.unit)
        if speed_flag:
            reasons.append(speed_flag)
        has_options = bool(options) or bool(CONFIG_RE.search(source))
        if value_text == "Not stated" and has_options:
            reasons.append("options listed but none chosen – rule 9 says use the best one")
        if res.quote_checked:
            q_reasons = quote_reasons(quote_check_value, quote, source, check_type[id_], doc, attr_obj)
            reasons.extend(q_reasons)
            if check_type[id_] == "YESNO" and value_text.casefold() == "yes":
                weak_msg = yesno_weak_quote_reason(value_text, quote, source)
                if weak_msg:
                    reasons.append(weak_msg)
            if not q_reasons:
                reasons = split_conversion_flag(reasons, quote_check_value, quote, source, check_type[id_])
        if value_text == "Not stated" and not reasons and doc is not None:
            hint = not_stated_hint(attr_obj, doc, shared_terms=shared_hint_terms)
            if hint:
                reasons.append(hint)
                hint_hits[id_] = _hint_hits(attr_obj, doc, shared_terms=shared_hint_terms)

        review = "pending" if reasons else ("auto_config" if has_options else "auto")
        cell: int | float | str = to_cell_value(value_text)
        if check_type[id_] == "COVERS" and value_text != "Not stated":
            span = parse_span(value_text)
            if span is not None:
                cell = to_cell_value(span_text(*span))

        stated, num, num2, yes_no, display_text = parse_typed_spec(cell, check_type[id_])
        page_num = extract_page_number(source, r.get("page") if "page" in r else raw_pages.get(id_))
        res.rows.append(
            ValidatedSpecRow(
                model=model,
                attr_id=id_,
                value=cell,
                value_text=display_text,
                num=num,
                num2=num2,
                yes_no=yes_no,
                stated=stated,
                source=source,
                page=page_num,
                quote=quote,
                options=options,
                review=review,
                reasons=reasons,
            )
        )

    explained_hints(res.rows, hint_hits)
    for row in res.rows:
        if row.attr_id in dups:
            others = dups[row.attr_id]
            row.reasons.append(
                f"the AI returned {len(others) + 1} values for this ID – first kept; "
                f"other(s): {', '.join(others)}"
            )
            row.review = "pending"
            res.dropped.append(f"{row.attr_id} (duplicate, first kept; dropped: {', '.join(others)})")

    for id_ in lib_ids:
        if id_ not in seen:
            res.missing.append(id_)
            res.rows.append(
                ValidatedSpecRow(
                    model=model,
                    attr_id=id_,
                    value="Not stated",
                    value_text="Not stated",
                    num=None,
                    num2=None,
                    yes_no=None,
                    stated=0,
                    source="Not returned by AI",
                    page=None,
                    quote="",
                    options="",
                    review="pending",
                    reasons=["not returned by AI"],
                )
            )

    order = {id_: idx for idx, id_ in enumerate(lib_ids)}
    res.rows.sort(key=lambda r: order[r.attr_id])
    return res
