"""Deterministic per-requirement compliance rules.

# ported from legacy rank_cmd.py (excel_value, _span, result)
"""

from __future__ import annotations

import math
import re

from compliance_agent.validate.numbers import clean_float, fmt_num, leading_zero_decimal_comma, parse_span, strip_thousands_commas

ALLOWED_OVERRIDES: tuple[str, ...] = (
    "EXCEEDS",
    "MEETS",
    "EQUIVALENT",
    "CLARIFY",
    "NOT STATED",
    "FAILS",
    "N/A",
)

DEFAULT_SCORES: dict[str, float] = {
    "EXCEEDS": 1.0,
    "MEETS": 1.0,
    "EQUIVALENT": 0.75,
    "CLARIFY": 0.5,
    "NOT STATED": 0.25,
    "FAILS": 0.0,
}

DEFAULT_WEIGHTS: dict[str, float] = {
    "Mandatory": 3.0,
    "Important": 2.0,
    "Optional": 1.0,
}

_NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


_CONTAINS_CLAUSE_SPLIT_RE = re.compile(r"[;\n]+|(?<!\d)\.(?!\d)|,")
_COLON_NEG_HEAD_RE = re.compile(
    r"\b(?:no|not|without|never|neither|nor|lacks?|lacking|excludes?|excluded|excluding|"
    r"absent|missing|unsupported|unavailable|omitted|except|unlike|optional)\b",
    re.I,
)
_CLAUSE_NEG_LEAD_RE = re.compile(
    r"^\s*(?:no(?:\s+support\s+for)?|not|without|never|neither|nor|except|unlike|instead\s+of|"
    r"excluding|excluded|lacks?|lacking|missing|optional)\b",
    re.I,
)
# Positive contrast parentheticals preserved from BB-06/Y-02 (e.g. "Android 13 (no GMS)", "IPS (not OLED)"),
# while excluding status phrases like "(not supported)" / "(not included)" / "(no)".
_CONTRAST_PAREN_RE = re.compile(
    r"\(\s*(?:no|not)\s+(?!supported\b|included\b|available\b|provided\b|present\b|certified\b|tested\b|yet\b|longer\b)"
    r"[A-Za-z0-9][A-Za-z0-9.\- ]*\s*\)",
    re.I,
)
# Short allowlist of non-qualifying filler words permitted in the matched clause (DD-02).
_ALLOWED_CONTAINS_WORDS = frozenset({
    "yes", "supported", "supports", "support", "include", "includes", "included",
    "certified", "compliant", "built-in", "built", "in", "integrated",
    "with", "and", "or", "both", "also", "for", "on", "of", "the", "a", "an",
    "version", "ver", "v", "os", "edition", "pro", "home", "enterprise", "iot",
    "standard", "type", "ready", "compatible", "native", "full", "all",
    "edla", "gms", "aspect", "ratio", "backlight", "lcd",
})
_UNIT_OR_NUM_TOKEN_RE = re.compile(
    r"^(?:v?\d+(?:\.\d+)*[a-z]?|[a-z]?\d+(?:\.\d+)+|gb|mb|tb|kb|kbps|mbps|gbps|hz|khz|mhz|ghz|w|kw|v|a|lm|nits|db|ms|hrs?|hours?|yrs?|years?|%|\+)$",
    re.I,
)
_PAREN_PAIR_ALLOWED = {"yes", "included", "certified", "compliant", "built-in", "built", "in", "integrated", "supported", "edla"}


_UNICODE_HYPHENS_TRANS = str.maketrans("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d", "---------")


def _clean_contains_text(text: str) -> str:
    return re.sub(r"[™®]", "", text or "").translate(_UNICODE_HYPHENS_TRANS)


_EQUIV_REQ_RE = re.compile(r",?\s*\bor\s+(?:equivalent|similar|better|approved\s+equal)\b", re.I)


def _split_contains_items(req_text: str) -> list[str]:
    cleaned_req = _EQUIV_REQ_RE.sub("", req_text or "")
    items: list[str] = []
    for chunk in re.split(r"[,;]+", cleaned_req):
        part = chunk.strip()
        if not part:
            continue
        if "/" in part:
            slash_parts = [p.strip() for p in part.split("/") if p.strip()]
            # Keep slash codes like "802.11a/b/g" or "I/O" intact rather than splitting single letters.
            if len(slash_parts) > 1 and all(sum(ch.isalnum() for ch in p) >= 2 for p in slash_parts):
                items.extend(slash_parts)
                continue
        items.append(part)
    return items


def _strip_allowed_clause_parts(leftover: str, match_slash_suffix: bool = False) -> str:
    """Clean neutral punctuation/quantities/slash-variants/contrast parens from leftover clause text."""
    s = leftover
    if match_slash_suffix:
        # e.g. "/b/g/n" immediately trailing "802.11a" -> drop slash variant suffixes.
        s = re.sub(r"^\s*(?:/[A-Za-z0-9]{1,4})+", " ", s)
    # Remove contrast qualifiers on other technologies (e.g. "(no GMS)", "(not OLED)").
    s = _CONTRAST_PAREN_RE.sub(" ", s)
    # Strip explicit item multipliers ("× 1", "2 ×") while keeping standalone negation "×".
    s = re.sub(r"(?:^|\s)\d+\s*[x×]\s*", " ", s, flags=re.I)
    s = re.sub(r"\s*[x×]\s*\d+(?:\s|$)", " ", s, flags=re.I)
    return s


def _clause_rest_allowed(clause: str, match_start: int, match_end: int) -> bool:
    """Return True only when everything in the matched clause besides the target term is allowlisted."""
    # Never accept if any standalone negation/qualification word sits in parens like "(no)" or "(optional)".
    before_raw = clause[:match_start]
    after_raw = clause[match_end:]

    # Allow a neutral section label before ':' when match is to the right ("OS: Android 13").
    colon_m = re.match(r"^\s*([^:]{1,40}):\s*(.*)$", before_raw)
    if colon_m:
        head_label = colon_m.group(1).strip()
        if _COLON_NEG_HEAD_RE.search(head_label):
            return False
        before_raw = colon_m.group(2)

    # Reject clause if led by a negative/excluding word ("without ...", "except ...", "no ...").
    if _CLAUSE_NEG_LEAD_RE.search(before_raw) or _CLAUSE_NEG_LEAD_RE.search(clause):
        return False

    # Reject if parenthetical right after match is negative/optional instead of positive/contrast.
    for pm in re.finditer(r"\(([^()]*)\)", clause[match_start:]):
        inner = pm.group(1).strip()
        if not inner:
            continue
        if _CONTRAST_PAREN_RE.fullmatch(f"({inner})"):
            continue
        inner_toks = re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", inner.casefold())
        if not inner_toks or not all(t in _ALLOWED_CONTAINS_WORDS or _UNIT_OR_NUM_TOKEN_RE.match(t) for t in inner_toks):
            return False

    after_clean = _strip_allowed_clause_parts(after_raw, match_slash_suffix=after_raw.startswith("/"))
    before_clean = _strip_allowed_clause_parts(before_raw)

    # Also allow list peers joined cleanly inside the same clause by '/', '+', 'and', 'or'
    # ONLY if there is no negative/qualifying word in the whole cleaned remainder.
    # First check direct remainder words before breaking into peers so phrases like
    # "only with dongle", "paid option", "to follow", "emulator", "pending", "×", "none" fail.
    combined = f"{before_clean} {after_clean}".strip()
    if re.search(r"[×✗✘✖✕]", combined):
        return False

    # Strip positive colon suffix label only when value is positive: "Android: Yes" -> ": Yes".
    combined = re.sub(r"^[\s:|\-()]+|[\s:|\-()]+$", " ", combined)
    raw_tokens = re.findall(r"[A-Za-z0-9]+(?:[.\-:/][A-Za-z0-9]+)*|[^\sA-Za-z0-9]", combined)
    for tok in raw_tokens:
        if tok in (":", "-", "(", ")", "/", "+", "&", "|"):
            if tok == "|":
                return False
            continue
        tl = tok.casefold()
        if tl in _ALLOWED_CONTAINS_WORDS or _UNIT_OR_NUM_TOKEN_RE.match(tok):
            continue
        # Slash-joined or hyphenated peers inside lists ("Android/Windows", "Windows, Android") are handled by list splitting;
        # anything unrecognized left inside the matched part is sent to REVIEW.
        return False
    return True


def _iter_positive_list_units(hay: str) -> list[str]:
    """Split ``hay`` into clauses while tainting negative colon headings and splitting peer lists."""
    units: list[str] = []
    # Top-level sections split by ';' or '\n' keep colon-list taint scoped cleanly ("Not supported: iOS, Android").
    for section in re.split(r"[;\n]+", hay):
        sec = section.strip()
        if not sec:
            continue
        # Handle "not only X but also Y" as a positive list of peers (BB-07).
        sec = re.sub(r"\bnot\s+only\b(.*?)\bbut\s+also\b", r"\1,", sec, flags=re.I)
        # Check section-level negative colon heading ("Not supported: iOS, Android", "Excluded: Linux, Android").
        head_m = re.match(r"^([^:]{1,60}):\s*(.+)$", sec)
        if head_m and _COLON_NEG_HEAD_RE.search(head_m.group(1)):
            continue
        for clause in _CONTAINS_CLAUSE_SPLIT_RE.split(sec):
            cl = clause.strip()
            if not cl:
                continue
            if _CLAUSE_NEG_LEAD_RE.search(cl):
                continue
            # Within a non-negative clause, split peer items connected by ' / ', '+', 'and', 'or'
            # so "Android and Windows" or "macOS / Android / Windows" produces separate peer units,
            # while leaving "Android only with dongle" / "Android | No" / "Android available separately" intact.
            peer_parts = re.split(r"\s+(?:and|or|\+)\s+|\s+/\s+", cl, flags=re.I)
            if len(peer_parts) > 1:
                for p in peer_parts:
                    ps = p.strip()
                    if ps:
                        units.append(ps)
                continue
            # Also split tight "Android/Windows" when segments have >= 2 alnum chars (not "N/A" or "802.11a/b/g").
            if "/" in cl and not re.search(r"\bN/?A\b", cl, re.I):
                tight_parts = [p.strip() for p in cl.split("/") if p.strip()]
                if len(tight_parts) > 1 and all(sum(ch.isalnum() for ch in p) >= 2 for p in tight_parts):
                    units.extend(tight_parts)
                    # Keep original too for compound slash requirements like "802.11a/b/g/n".
                    units.append(cl)
                    continue
            units.append(cl)
    return units


def _evaluate_single_contains(hay: str, item: str) -> bool:
    needle = " ".join(item.split())
    if not needle:
        return bool(hay.strip())
    body = r"\s+".join(re.escape(part) for part in needle.split())
    prefix = r"(?<![A-Za-z0-9])" if needle[0].isalnum() else ""
    suffix = r"(?![A-Za-z0-9])" if needle[-1].isalnum() else ""
    rx = re.compile(f"{prefix}{body}{suffix}", re.I)
    for unit in _iter_positive_list_units(hay):
        for match in rx.finditer(unit):
            if _clause_rest_allowed(unit, match.start(), match.end()):
                return True
    return False


def _evaluate_contains(product_text: str, req_text: str) -> str:
    """Match ``req_text`` items with an allowlist so unknown negative/conditional phrasing goes to REVIEW (DD-02)."""
    hay = _clean_contains_text(product_text)
    items = _split_contains_items(_clean_contains_text(req_text))
    if not items:
        return "MEETS" if hay.strip() else "REVIEW"
    return "MEETS" if all(_evaluate_single_contains(hay, item) for item in items) else "REVIEW"


def is_blank(v: object) -> bool:
    return v is None or (isinstance(v, str) and v == "")


def is_num(v: object) -> bool:
    """True when ``v`` is an ``int`` or ``float`` (excluding ``bool``)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def excel_value(v: object) -> object:
    """Convert numeric strings (including ``1,000`` and ``50%``) to float when finite; leave other values intact."""
    if is_blank(v):
        return ""
    if is_num(v):
        f = float(v)  # type: ignore[arg-type]
        return f if math.isfinite(f) else str(v)
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    s = str(v)
    if leading_zero_decimal_comma(s):
        return s
    t = strip_thousands_commas(s.strip())
    pct = t.endswith("%")
    t = t[:-1].strip() if pct else t
    if _NUM_RE.match(t):
        try:
            n = float(t)
        except (ValueError, OverflowError):
            return s
        if not math.isfinite(n):
            return s
        return float(clean_float(n / 100.0)) if pct else n
    return s


def value_to_text(v: object) -> str:
    """Format numeric or string values cleanly without trailing ``.0`` for integers."""
    if is_num(v):
        return fmt_num(float(v))  # type: ignore[arg-type]
    return "" if v is None else str(v)


def parse_covers_span(j: object) -> tuple[float | None, float | None]:
    """Parse a COVERS product value (single number or ``'<lo> to <hi>'``) into ``(lo, hi)``."""
    if is_num(j):
        fval = float(j)  # type: ignore[arg-type]
        return (fval, fval) if math.isfinite(fval) else (None, None)
    s = value_to_text(j)
    span = parse_span(s)
    if span is not None:
        return span
    return None, None


def evaluate_raw_rule(
    check_type: str,
    product_val: object,
    req_val: object,
    req_val2: object,
    req_source: str,
) -> str:
    """Evaluate one requirement cell deterministically without overrides.

    # ported from legacy rank_cmd.result
    """
    check = (check_type or "").upper()
    if is_blank(req_val):
        return "—"
    if check == "NEW":
        return "REVIEW"
    if is_blank(product_val) or value_to_text(product_val).strip().upper() == "NOT STATED":
        return "NOT STATED"

    if check == "MIN":
        if is_num(product_val) and is_num(req_val):
            p, r = float(product_val), float(req_val)  # type: ignore[arg-type]
            return "EXCEEDS" if p > r else ("MEETS" if p == r else "FAILS")
        return "REVIEW"

    if check == "MAX":
        if is_num(product_val) and is_num(req_val):
            p, r = float(product_val), float(req_val)  # type: ignore[arg-type]
            return "EXCEEDS" if p < r else ("MEETS" if p == r else "FAILS")
        return "REVIEW"

    if check == "COVERS":
        lo, hi = parse_covers_span(product_val)
        if lo is not None and hi is not None and is_num(req_val):
            low_req = float(req_val)  # type: ignore[arg-type]
            high_req = float(req_val2) if is_num(req_val2) else low_req  # type: ignore[arg-type]
            if lo <= low_req and hi >= high_req:
                return "MEETS" if (lo == low_req and hi == high_req) else "EXCEEDS"
            return "FAILS"
        return "REVIEW"

    if check == "RANGE":
        if is_num(product_val) and is_num(req_val) and is_num(req_val2):
            p = float(product_val)  # type: ignore[arg-type]
            lo, hi = float(req_val), float(req_val2)  # type: ignore[arg-type]
            return "MEETS" if lo <= p <= hi else "FAILS"
        return "REVIEW"

    if check == "YESNO":
        pu = value_to_text(product_val).strip().upper()
        ru = value_to_text(req_val).strip().upper()
        if pu == ru:
            return "MEETS"
        if ru == "YES" and pu == "NO":
            return "FAILS"
        if ru == "NO" and pu == "YES":
            return "EXCEEDS" if req_source == "Reference" else "FAILS"
        return "REVIEW"

    if check == "CONTAINS":
        return _evaluate_contains(value_to_text(product_val), value_to_text(req_val))

    return "REVIEW"
