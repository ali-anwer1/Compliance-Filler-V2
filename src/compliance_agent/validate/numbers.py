"""Number normalisation, range parsing, and quote-number matching.

# ported from legacy validate.py and apply.py
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

NUMBER_RE = re.compile(r"^-?\d+(\.\d+)?$")
_BOUND_RE = re.compile(r"^\s*(?:[<>≤≥]=?|up to|max\.?|min\.?)\s*", re.I)
_RATIO_RE = re.compile(r"\s*:\s*1\s*$")
_RATIO_QUAL_RE = re.compile(
    r"^\s*(?:[<>≤≥]=?|up to|max\.?|min\.?)?\s*(\d[\d,\s]*(?:\.\d+)?)\s*:\s*1"
    r"(?:\s*\(([^)]+)\)|\s+([A-Za-z][A-Za-z0-9 /-]*))?\s*$",
    re.I,
)

_RES_PAIR_RE = re.compile(
    r"^\s*(\d{3,5})\s*[x×*]\s*(\d{3,5})(?!\s*[x×*]\s*\d)(?:\s*(?:pixels?|px|p))?\b",
    re.I,
)
_RES_PAIR_ANY_RE = re.compile(r"\b(\d{3,5})\s*[x×*]\s*(\d{3,5})(?!\s*[x×*]\s*\d)\b")
_RES_WORDS: tuple[tuple[str, tuple[int, int]], ...] = (
    ("8k", (7680, 4320)),
    ("4320p", (7680, 4320)),
    ("4k", (3840, 2160)),
    ("2160p", (3840, 2160)),
    ("ultra hd", (3840, 2160)),
    ("uhd", (3840, 2160)),
    ("wqhd", (2560, 1440)),
    ("qhd", (2560, 1440)),
    ("1440p", (2560, 1440)),
    ("2k", (2560, 1440)),
    ("wuxga", (1920, 1200)),
    ("full hd", (1920, 1080)),
    ("fhd", (1920, 1080)),
    ("1080p", (1920, 1080)),
    ("wxga", (1280, 800)),
    ("720p", (1280, 720)),
    ("hd ready", (1280, 720)),
    ("sxga", (1280, 1024)),
    ("xga", (1024, 768)),
    ("svga", (800, 600)),
    ("vga", (640, 480)),
)
_RES_NAME_RE = re.compile(r"resolution|pixel|lines|\bpx\b", re.I)
_HORIZ_AXIS_RE = re.compile(r"\b(?:horizontal|horiz\.?|width)\b", re.I)
_VERT_AXIS_RE = re.compile(r"\b(?:vertical|vert\.?|height|lines?)\b", re.I)
_LENGTH_UNITS = frozenset({"mm", "cm", "m", "inch"})
_MP_RE = re.compile(r"\bmp\b|mega\s*pixel", re.I)
_UNIT_TAIL_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:[a-zA-Z°%/\"'.µΩ()\s-]*)$")

_UNIT_ALIASES: dict[str, str] = {
    "nit": "nits",
    "nits": "nits",
    "cd/m2": "nits",
    "cd/m²": "nits",
    "cd/m": "nits",
    "cdm2": "nits",
    "cdm": "nits",
    "in": "inch",
    "inch": "inch",
    "inches": "inch",
    '"': "inch",
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "centimetre": "cm",
    "centimetres": "cm",
    "mm": "mm",
    "millimeter": "mm",
    "millimeters": "mm",
    "millimetre": "mm",
    "millimetres": "mm",
    "m": "m",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "kg": "kg",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "g": "g",
    "gm": "g",
    "gram": "g",
    "grams": "g",
    "lb": "lbs",
    "lbs": "lbs",
    "pound": "lbs",
    "pounds": "lbs",
    "h": "hours",
    "hr": "hours",
    "hrs": "hours",
    "hour": "hours",
    "hours": "hours",
    "ms": "ms",
    "msec": "ms",
    "millisecond": "ms",
    "milliseconds": "ms",
    "s": "s",
    "sec": "s",
    "secs": "s",
    "second": "s",
    "seconds": "s",
    "min": "minutes",
    "mins": "minutes",
    "minute": "minutes",
    "minutes": "minutes",
    "mo": "months",
    "mos": "months",
    "month": "months",
    "months": "months",
    "y": "years",
    "yr": "years",
    "yrs": "years",
    "year": "years",
    "years": "years",
    "w": "w",
    "watt": "w",
    "watts": "w",
    "kw": "kw",
    "kilowatt": "kw",
    "kilowatts": "kw",
    "mw": "mw",
    "milliwatt": "mw",
    "milliwatts": "mw",
    "v": "v",
    "vac": "v",
    "vdc": "v",
    "volt": "v",
    "volts": "v",
    "a": "a",
    "amp": "a",
    "amps": "a",
    "ma": "ma",
    "mah": "mah",
    "wh": "wh",
    "hz": "hz",
    "hertz": "hz",
    "khz": "khz",
    "mhz": "mhz",
    "ghz": "ghz",
    "kb": "kb",
    "kilobyte": "kb",
    "kilobytes": "kb",
    "mb": "mb",
    "megabyte": "mb",
    "megabytes": "mb",
    "gb": "gb",
    "gigabyte": "gb",
    "gigabytes": "gb",
    "tb": "tb",
    "terabyte": "tb",
    "terabytes": "tb",
    "kbps": "kbps",
    "kb/s": "kbps",
    "kbit/s": "kbps",
    "mbps": "mbps",
    "mb/s": "mbps",
    "mbit/s": "mbps",
    "gbps": "gbps",
    "gb/s": "gbps",
    "gbit/s": "gbps",
    "db": "db",
    "dba": "db",
    "db(a)": "db",
    "decibel": "db",
    "decibels": "db",
    "dbm": "dbm",
    "dbv": "dbv",
    "dbu": "dbu",
    "dbfs": "dbfs",
    "dbi": "dbi",
    "dbw": "dbw",
    "c": "°c",
    "°c": "°c",
    "deg c": "°c",
    "degc": "°c",
    "celsius": "°c",
    "f": "°f",
    "°f": "°f",
    "deg f": "°f",
    "degf": "°f",
    "fahrenheit": "°f",
    "%": "%",
    "%rh": "%",
    "percent": "%",
    "pct": "%",
    "°": "°",
    "deg": "°",
    "degree": "°",
    "degrees": "°",
    "mp": "mp",
    "megapixel": "mp",
    "megapixels": "mp",
    "px": "px",
    "pixel": "px",
    "pixels": "px",
    "lines": "lines",
    "lines (vertical)": "lines",
    "vertical lines": "lines",
    "lm": "lm",
    "lumen": "lm",
    "lumens": "lm",
    "ansi lm": "lm",
    "ansi lumen": "lm",
    "ansi lumens": "lm",
    "bit": "bits",
    "bits": "bits",
    "ratio": "ratio",
    ":1": "ratio",
    "rpm": "rpm",
    "dpi": "dpi",
    "ppi": "ppi",
    "ft": "ft",
    "foot": "ft",
    "feet": "ft",
    "kv": "kv",
    "kilovolt": "kv",
    "kilovolts": "kv",
    "″": "inch",
    "megawatt": "megawatt",
    "megawatts": "megawatt",
    "megabyte/s": "mb/s",
    "megabytes/s": "mb/s",
    "kilobyte/s": "kb/s",
    "kilobytes/s": "kb/s",
    "gigabyte/s": "gb/s",
    "gigabytes/s": "gb/s",
}

# Exact unit forms where letter case changes meaning (e.g. MB/s vs Mb/s, GB vs Gb, MW vs mW).
# Lower-case "gb", "mb", "kb", "tb" stay mapped to byte units via _UNIT_ALIASES.
_CASE_SENSITIVE_UNITS: dict[str, str] = {
    "KB": "kb",
    "MB": "mb",
    "GB": "gb",
    "TB": "tb",
    "Kb": "kbits",
    "Mb": "mbits",
    "Gb": "gbits",
    "MB/s": "mb/s",
    "MBps": "mb/s",
    "MB/sec": "mb/s",
    "KB/s": "kb/s",
    "KBps": "kb/s",
    "KB/sec": "kb/s",
    "GB/s": "gb/s",
    "GBps": "gb/s",
    "GB/sec": "gb/s",
    "Mb/s": "mbps",
    "Mbps": "mbps",
    "Mbit/s": "mbps",
    "Kb/s": "kbps",
    "Kbps": "kbps",
    "Kbit/s": "kbps",
    "Gb/s": "gbps",
    "Gbps": "gbps",
    "Gbit/s": "gbps",
    "MW": "megawatt",
    "mW": "mw",
    "MHz": "mhz",
    "mHz": "millihz",
}

# Unified (dimension, factor_to_dimension_base) table.
# Separate dimensions keep bits != bytes, bytes/s != bits/s, and minutes != years.
_UNIT_SPECS: dict[str, tuple[str, float]] = {
    # length -> m
    "mm": ("length", 0.001),
    "cm": ("length", 0.01),
    "m": ("length", 1.0),
    "km": ("length", 1000.0),
    "inch": ("length", 0.0254),
    "ft": ("length", 0.3048),
    # mass -> kg
    "g": ("mass", 0.001),
    "kg": ("mass", 1.0),
    "lbs": ("mass", 0.45359237),
    # storage size (bytes) -> B
    "kb": ("size", 1e3),
    "mb": ("size", 1e6),
    "gb": ("size", 1e9),
    "tb": ("size", 1e12),
    # storage size (bits) -> bits
    "bits": ("size_bits", 1.0),
    "kbits": ("size_bits", 1e3),
    "mbits": ("size_bits", 1e6),
    "gbits": ("size_bits", 1e9),
    # power -> W (MW intentionally kept outside mW/W/kW so MW vs mW is refused)
    "mw": ("power", 0.001),
    "w": ("power", 1.0),
    "kw": ("power", 1000.0),
    "megawatt": ("power_mw", 1e6),
    # data rate (bits/s) -> bps
    "kbps": ("rate", 1e3),
    "mbps": ("rate", 1e6),
    "gbps": ("rate", 1e9),
    # data rate (bytes/s) -> B/s
    "kb/s": ("rate_bytes", 1e3),
    "mb/s": ("rate_bytes", 1e6),
    "gb/s": ("rate_bytes", 1e9),
    # frequency -> Hz (millihz separate so mHz vs MHz is never silently mixed)
    "millihz": ("frequency_milli", 0.001),
    "hz": ("frequency", 1.0),
    "khz": ("frequency", 1e3),
    "mhz": ("frequency", 1e6),
    "ghz": ("frequency", 1e9),
    # voltage -> V
    "v": ("voltage", 1.0),
    "kv": ("voltage", 1e3),
    # current -> A
    "ma": ("current", 0.001),
    "a": ("current", 1.0),
    # time -> s
    "ms": ("time", 0.001),
    "s": ("time", 1.0),
    "minutes": ("time", 60.0),
    "hours": ("time", 3600.0),
    # calendar time (months <-> years only)
    "months": ("calendar_time", 1.0),
    "years": ("calendar_time", 12.0),
}

_HYPHEN_TRANS = str.maketrans("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d", "---------")

_EU_THOUSANDS_RE = re.compile(r"^[+-]?[1-9]\d{0,2}(?:\.\d{3})+$")
_EU_MULTI_THOUSANDS_RE = re.compile(r"^[+-]?[1-9]\d{0,2}(?:\.\d{3}){2,}$")
_EU_ZERO_THOUSANDS_RE = re.compile(r"^[+-]?([1-9]\d{0,2})\.000$")
_THOUSANDS_COMMA_RE = re.compile(r"(?<![\d.,])([+-]?[1-9]\d{0,2}(?:,\d{3})+)(?!\d)")
_LEADING_ZERO_COMMA_RE = re.compile(r"(?<![\d.,])([+-]?0,\d+)(?![\d,])")
_LARGE_INT_UNITS = frozenset({
    "hours", "lm", "nits", "hz",
    "px", "lines", "mah", "rpm", "dpi", "ppi", "kbps", "mbps",
})
_EU_THOUSANDS_TOKEN_RE = re.compile(r"(?<![\d.])[1-9]\d{0,2}(?:\.\d{3})+(?![\d.])")
_QUOTE_NUM_UNIT_RE = re.compile(
    r"(?<![\w.])([+-]?\d[\d,]*(?:\.\d+)?)\s*(°[CFcf]\b|[%°\"]|:1(?=\b|\s|$|[),;])|"
    r"(?:ANSI[ \t]+)?(?:cd\s*/\s*m[²2]|(?:[kmg]?bit|[kmg]?b|lm|m|km)\s*/\s*(?:s|h|w|m[²2])|dB\(A\)|[A-Za-z]+))?",
    re.I,
)
_SCALE_RE = re.compile(r"\b(thousand|million|billion|trillion|bn)\b", re.I)

_OPTIONS_RE = re.compile(
    r"^\s*(?:[^:]*:)?\s*((?:\d+(?:\.\d+)?\s*[A-Za-z]*\s*(?:/|\bor\b)\s*)+\d+(?:\.\d+)?)"
    r"\s*[A-Za-z ]*$",
    re.I,
)
_SPAN_NUM_RE = re.compile(r"(?<![\d.])[-−]?\d+(?:\.\d+)?")
NEG_RE = re.compile(r"(?:(?<![\w.])[-−–]|\bminus\s*)\s?(\d+(?:[.,]\d+)?)", re.I)
ABSENT_RE = re.compile(
    r"\bN/?A\b|\bnone\b|\bw/o\b|\bwithout\b|\bnot (?:available|supported|included)\b",
    re.I,
)

NUMBER_WORDS: dict[str, int] = {
    "single": 1,
    "one": 1,
    "dual": 2,
    "two": 2,
    "double": 2,
    "twin": 2,
    "triple": 3,
    "three": 3,
    "quad": 4,
    "four": 4,
    "five": 5,
    "hexa": 6,
    "six": 6,
    "seven": 7,
    "octa": 8,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "sixteen": 16,
}


def to_cell_value(text: str) -> int | float | str:
    """Convert plain numeric text into int/float when finite; leave non-numeric/overflow text as string."""
    if NUMBER_RE.match(text):
        try:
            n = float(text)
        except (ValueError, OverflowError):
            return text
        if not math.isfinite(n):
            return text
        return int(n) if n.is_integer() and "." not in text else n
    return text


def strip_thousands_commas(text: str) -> str:
    """Strip commas only from valid 1-3 digit thousands groups starting with 1-9 (never ``0,500``)."""
    return _THOUSANDS_COMMA_RE.sub(lambda m: m.group(1).replace(",", ""), text or "")


def leading_zero_decimal_comma(raw_value: object) -> str:
    """Return an error suggesting decimal dot when a number starts with ``0,`` (e.g. ``0,500`` -> ``0.5``)."""
    if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        return ""
    s = unicodedata.normalize("NFKC", str(raw_value or "")).strip()
    if not s:
        return ""
    m = _LEADING_ZERO_COMMA_RE.search(s)
    if not m:
        return ""
    tok = m.group(1).lstrip("+")
    suggested = fmt_num(float(tok.replace(",", ".")))
    return f"{tok!r} looks like a decimal comma – write {suggested} instead"


def plain_number_text(text: str) -> str:
    """Strip bound signs, ``:1`` ratio suffix, and thousands commas when a plain number remains."""
    s = unicodedata.normalize("NFKC", text or "").strip()
    s = _RATIO_RE.sub("", _BOUND_RE.sub("", s))
    s = strip_thousands_commas(s)
    return s if NUMBER_RE.match(s) else text


def _clean_unit_raw(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").replace("″", '"').strip()
    if s in ('"', "%", "°", ":1"):
        return s
    s = re.sub(r"\(.*?\)", "", s)
    s = re.sub(r"\b(?:typ|approx|max)\b\.?", "", s, flags=re.I)
    s = " ".join(s.replace("²", "2").split()).strip(" .,:;")
    # Drop 'min' as 'minimum' ONLY when another unit token remains (so '30 min' stays minutes).
    if re.search(r"\bmin\b\.?", s, flags=re.I):
        without_min = " ".join(re.sub(r"\bmin\b\.?", "", s, flags=re.I).split()).strip(" .,:;")
        if without_min:
            s = without_min
    return s


def _clean_unit_token(text: str) -> str:
    return _clean_unit_raw(text).casefold()


def canonical_unit(unit: str) -> str:
    """Return canonical unit key when recognized (e.g. ``cd/m²`` -> ``nits``), else cleaned token."""
    raw = _clean_unit_raw(unit)
    if not raw:
        return ""
    compact_raw = raw.replace(" ", "")
    if raw in _CASE_SENSITIVE_UNITS:
        return _CASE_SENSITIVE_UNITS[raw]
    if compact_raw in _CASE_SENSITIVE_UNITS:
        return _CASE_SENSITIVE_UNITS[compact_raw]
    cleaned = raw.casefold()
    if cleaned in _UNIT_ALIASES:
        return _UNIT_ALIASES[cleaned]
    compact = cleaned.replace(" ", "")
    if compact in _UNIT_ALIASES:
        return _UNIT_ALIASES[compact]
    return re.sub(r"[^a-z0-9/%°\"]+", "", compact)


def is_known_unit(unit: str) -> bool:
    """Return True if ``unit`` is a recognized physical/technical unit in ``_UNIT_ALIASES``."""
    raw = _clean_unit_raw(unit)
    if not raw:
        return False
    compact_raw = raw.replace(" ", "")
    if raw in _CASE_SENSITIVE_UNITS or compact_raw in _CASE_SENSITIVE_UNITS:
        return True
    cleaned = raw.casefold()
    return cleaned in _UNIT_ALIASES or cleaned.replace(" ", "") in _UNIT_ALIASES


def unit_dimension(unit: str) -> str:
    """Return the physical dimension name for ``unit`` (e.g. ``'length'``, ``'rate'``), or ``''``."""
    canon = canonical_unit(unit)
    if not canon:
        return ""
    spec = _UNIT_SPECS.get(canon)
    if spec is not None:
        return spec[0]
    if canon in ("°c", "°f"):
        return "temperature"
    return canon


def convert_unit(val: float, from_unit: str, to_unit: str) -> tuple[int | float | None, str]:
    """Convert ``val`` within the same physical dimension using ``_UNIT_SPECS`` or °F <-> °C."""
    src = canonical_unit(from_unit)
    dst = canonical_unit(to_unit)
    if not src or not dst or src == dst:
        return None, ""
    if (src, dst) == ("°f", "°c"):
        raw_scaled = (val - 32.0) * 5.0 / 9.0
        label = "°F to °C"
    elif (src, dst) == ("°c", "°f"):
        raw_scaled = val * 9.0 / 5.0 + 32.0
        label = "°C to °F"
    else:
        spec_src = _UNIT_SPECS.get(src)
        spec_dst = _UNIT_SPECS.get(dst)
        if spec_src is None or spec_dst is None or spec_src[0] != spec_dst[0]:
            return None, ""
        raw_scaled = val * spec_src[1] / spec_dst[1]
        label = "cm to inches" if (src, dst) == ("cm", "inch") else f"{src} to {dst}"
    if not math.isfinite(raw_scaled):
        return None, ""
    if raw_scaled == 0:
        converted: int | float = 0
    elif abs(raw_scaled) < 0.01:
        converted = clean_float(float(f"{raw_scaled:.7g}"))
    else:
        clean_6 = round(raw_scaled, 6)
        converted = int(clean_6) if float(clean_6).is_integer() else clean_float(clean_6)
    return converted, f"{fmt_num(val)} {src} -> {fmt_num(converted)} {dst} ({label})"


def ambiguous_eu_thousands(raw_value: str, quote: str = "", value_num: float | None = None) -> str:
    """Return a token like ``'20.000'`` if raw value or quote looks like a European thousands number (W-01)."""
    s = unicodedata.normalize("NFKC", str(raw_value or "")).strip()
    if _EU_THOUSANDS_RE.match(s):
        return s.lstrip("+")
    if value_num is not None and quote:
        t = unicodedata.normalize("NFKC", quote)
        for m in _EU_THOUSANDS_TOKEN_RE.finditer(t):
            tok = m.group(0)
            try:
                if same_number(float(tok), value_num):
                    return tok
            except ValueError:
                continue
    return ""


def doubtful_typed_eu_thousands(raw_value: object, unit: str = "", name: str = "") -> str:
    """Return a helpful error if a human-typed value looks like European thousands (e.g. ``20.000 hours``) (X-04, Y-01, AA-01)."""
    if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        return ""
    s = unicodedata.normalize("NFKC", str(raw_value or "")).strip()
    if not s:
        return ""
    s = _BOUND_RE.sub("", s)
    m = re.match(r"^\s*([+-]?\d+(?:\.\d+)*)(.*)$", s)
    if not m:
        return ""
    tok = m.group(1)
    tail = m.group(2).strip()
    if _EU_MULTI_THOUSANDS_RE.match(tok):
        clean_tok = tok.lstrip("+")
        plain = clean_tok.replace(".", "")
        grouped = f"{int(plain):,}" if plain.lstrip("-").isdigit() else plain
        return f"{clean_tok!r} looks like a European thousands separator – write {plain} or {grouped} instead"
    if _EU_THOUSANDS_RE.match(tok):
        clean_tok = tok.lstrip("+")
        tail_tok = ":1" if re.match(r"^:\s*1(?:\b|$)", tail) else (tail.split()[0] if tail else "")
        eff_unit = canonical_unit(tail_tok if is_known_unit(tail_tok) else unit)
        plain = clean_tok.replace(".", "")
        grouped = f"{int(plain):,}" if plain.lstrip("-").isdigit() else plain
        dec_str = fmt_num(float(clean_tok))
        is_contrast = "contrast" in (name or "").casefold() and eff_unit in ("ratio", "")
        # Large-integer units (lm, nits, hours, ...) and contrast ratios reject every 1-3.3-digit European thousands token (Y-01, AA-01);
        # unitless non-contrast entries only flag large .000 values (e.g. >= 10.000) so small decimals pass.
        z_m = _EU_ZERO_THOUSANDS_RE.match(tok)
        if eff_unit in _LARGE_INT_UNITS or is_contrast or (not eff_unit and z_m and int(z_m.group(1)) >= 10):
            return (
                f"{clean_tok!r} looks like a European thousands separator – "
                f"write {plain} or {grouped} (or {dec_str} if you meant {dec_str})"
            )
    return ""


def quote_units_for_number(value_num: float, quote: str) -> list[str]:
    """Return recognized unit tokens immediately following occurrences of ``value_num`` in ``quote``."""
    t = unicodedata.normalize("NFKC", (quote or "").replace("²", "2").replace("³", "3"))
    pair_products = products_of_pairs(t)
    units: list[str] = []
    for m in _QUOTE_NUM_UNIT_RE.finditer(t):
        raw_num = m.group(1)
        if _LEADING_ZERO_COMMA_RE.match(raw_num):
            continue
        num_str = strip_thousands_commas(raw_num)
        unit_str = (m.group(2) or "").strip()
        try:
            n = float(num_str)
        except ValueError:
            continue
        if not unit_str or not is_known_unit(unit_str):
            continue
        # Match either the extracted number or a pair factor (e.g. 20 W in "2 x 20 W" for value 40).
        if same_number(n, value_num) or any(same_number(p, value_num) for p in pair_products):
            units.append(unit_str)
    return units


def _same_unit(tail: str, unit: str) -> bool:
    """Return True when the trailing unit matches the Library's unit (or either is blank)."""
    if _SCALE_RE.search(tail):
        return False
    a = _clean_unit_raw(tail)
    b = _clean_unit_raw(unit)
    if not a or not b:
        return True
    return canonical_unit(a) == canonical_unit(b)


def resolution_axis(unit: str = "", name: str = "") -> str:
    """Return ``'horizontal'``, ``'vertical'``, or ``''`` (ambiguous) from attribute name/unit (W-02)."""
    combined = f"{name or ''} {unit or ''}"
    horiz = bool(_HORIZ_AXIS_RE.search(combined))
    vert = bool(_VERT_AXIS_RE.search(combined))
    if horiz and not vert:
        return "horizontal"
    if vert and not horiz:
        return "vertical"
    return ""


def ambiguous_resolution_in_text(value_num: float, quote_or_wording: str, unit: str = "", name: str = "") -> str:
    """Return a review reason if ``quote_or_wording`` has ``W x H`` for an axis-ambiguous attribute (W-02)."""
    if resolution_axis(unit, name) or _MP_RE.search(unit or "") or canonical_unit(unit) in _LENGTH_UNITS:
        return ""
    for w_str, h_str in _RES_PAIR_ANY_RE.findall(quote_or_wording or ""):
        w, h = int(w_str), int(h_str)
        if min(w, h) >= 240 and w != h and (same_number(value_num, w) or same_number(value_num, h)):
            return (
                f"ambiguous resolution ({w} × {h}) – confirm whether width ({w}) or "
                f"height ({h}) was meant (add horizontal/width or vertical/height/lines)"
            )
    return ""


_LEAD_AT_LEAST_RE = re.compile(
    r"^\s*(?:>=|≥|>|at\s+least|minimum|not\s+less\s+than|no\s+less\s+than|more\s+than|above|over|min\.?)\s+",
    re.I,
)
_LEAD_AT_LEAST_SYM_RE = re.compile(r"^\s*(?:>=|≥|>)\s*")
_LEAD_AT_MOST_RE = re.compile(
    r"^\s*(?:<=|≤|<|at\s+most|maximum|up\s+to|not\s+more\s+than|no\s+more\s+than|"
    r"not\s+exceeding|less\s+than|under|below|max\.?)\s+",
    re.I,
)
_LEAD_AT_MOST_SYM_RE = re.compile(r"^\s*(?:<=|≤|<)\s*")
_TRAIL_AT_LEAST_RE = re.compile(r"(?:\s+(?:or\s+(?:more|above|higher|greater)|and\s+(?:above|up))|\s*\+)\s*$", re.I)
_TRAIL_AT_MOST_RE = re.compile(r"\s+(?:or\s+(?:less|below|lower|under))\s*$", re.I)
_HARMLESS_PARENS_RE = re.compile(r"\(\s*(?:typ\.?|approx\.?|nominal|non[- ]condensing|min\.?|max\.?)\s*\)", re.I)
_SPACE_THOUSANDS_RE = re.compile(r"(?<![\d.])([+\-]?[1-9]\d{0,2}(?: \d{3})+)(?![\d./-])")
_NUMBER_WORD_LEAD_RE = re.compile(
    r"^([A-Za-z]+)(?=\s|$)",
)
_SPAN_SPLIT_RE = re.compile(
    r"^\s*([^\s].*?)\s*"
    r"(?:\bto\b|[~]|(?<=[\dA-Za-z°%\"]):?1?\s*[-/]|(?<=\d)[-/])"
    r"\s*([+\-−]?\s*(?:\.\d+|\d).*)$",
    re.I,
)


@dataclass(frozen=True)
class ParsedQuantity:
    """Unified parsed value/range with extracted unit, bound direction, and error message."""

    low: float | None
    high: float | None
    unit: str
    direction: str  # 'at_least' | 'at_most' | ''
    note: str
    problem: str
    is_range: bool
    ratio_qual: str = ""


def _with_expected_unit(problem: str, expected_unit: str) -> str:
    if problem and expected_unit and f"expected {expected_unit.casefold()}" not in problem.casefold():
        return f"{problem} (expected {expected_unit})"
    return problem


def _norm_unicode_chars(raw: str) -> str:
    # Replace double-prime BEFORE NFKC because NFKC turns U+2033 ("″") into two single primes ("′′").
    s = (raw or "").replace("″", '"')
    s = unicodedata.normalize("NFKC", s).replace("″", '"').replace("′′", '"')
    s = s.translate(_HYPHEN_TRANS)
    return re.sub(r"\u00ad(?=\s*\d)", "-", s).replace("\u00ad", "")


def _clean_quantity_text(raw: str) -> str:
    s = _norm_unicode_chars(raw)
    # Remove harmless electrical / environmental words and symbols without losing real units.
    s = _HARMLESS_PARENS_RE.sub("", s)
    s = re.sub(r"(?i)\b(?:AC|DC|non[- ]condensing)\b", " ", s)
    s = re.sub(r"(?i)(?<=[A-Za-z%°\"″])\s*[~=]+\s*$", "", s.strip())
    s = re.sub(r"(?i)\bfrom\s+(?=[+\-]?(?:\.\d+|\d))", "", s)
    s = _SPACE_THOUSANDS_RE.sub(lambda m: m.group(1).replace(" ", ""), s)
    s = re.sub(r"(?<![\d.])(\.\d+)", r"0\1", s)
    # Hyphenated modifiers such as "3-year" or "65-inch".
    s = re.sub(r"(?<=\d)-(?=[A-Za-z″°%\"])", " ", s)
    return " ".join(s.split())


def _strip_direction(s: str) -> tuple[str, str]:
    direction = ""
    t = s.strip()
    for rx, tag in (
        (_LEAD_AT_LEAST_RE, "at_least"),
        (_LEAD_AT_LEAST_SYM_RE, "at_least"),
        (_LEAD_AT_MOST_RE, "at_most"),
        (_LEAD_AT_MOST_SYM_RE, "at_most"),
    ):
        m = rx.match(t)
        if m:
            direction = tag
            t = t[m.end() :].strip()
            break
    if _TRAIL_AT_LEAST_RE.search(t):
        if not direction:
            direction = "at_least"
        t = _TRAIL_AT_LEAST_RE.sub("", t).strip()
    elif _TRAIL_AT_MOST_RE.search(t):
        if not direction:
            direction = "at_most"
        t = _TRAIL_AT_MOST_RE.sub("", t).strip()
    # Trailing "+" directly on a number before a unit (e.g. "100+ Mbps").
    m_plus = re.match(r"^([+\-]?\d[\d,]*(?:\.\d+)?)\+(?=\s|[A-Za-z%°\"]|$)(.*)$", t)
    if m_plus and not _SPAN_SPLIT_RE.match(t):
        if not direction:
            direction = "at_least"
        t = (m_plus.group(1) + m_plus.group(2)).strip()

    # Replace a leading count word ("three years" -> "3 years").
    m_w = _NUMBER_WORD_LEAD_RE.match(t)
    if m_w and m_w.group(1).casefold() in NUMBER_WORDS:
        t = f"{NUMBER_WORDS[m_w.group(1).casefold()]}{t[m_w.end(1):]}"
    return t, direction


def _strip_alt_paren_unit(t: str) -> str:
    """Drop trailing alternate-unit parenthetical like ``'2.5 kg (5.5 lbs)'`` when dimensions match."""
    m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", t)
    if not m:
        return t
    main_part, inner = m.group(1).strip(), m.group(2).strip()
    ep_main = _parse_span_endpoint(main_part)
    ep_inner = _parse_span_endpoint(inner)
    if ep_main is None or ep_inner is None:
        return t
    u_main, u_inner = _clean_unit_raw(ep_main[1]), _clean_unit_raw(ep_inner[1])
    if u_main and u_inner and unit_dimension(u_main) == unit_dimension(u_inner):
        return main_part
    return t


def _parse_span_endpoint(part: str) -> tuple[float, str] | None:
    """Extract ``(number, raw_unit)`` from one endpoint of a range or single value."""
    s = _norm_unicode_chars(part).strip()
    if not s:
        return None
    s = _SPACE_THOUSANDS_RE.sub(lambda m: m.group(1).replace(" ", ""), s)
    s = re.sub(r"(?<![\d.])(\.\d+)", r"0\1", s)
    s = strip_thousands_commas(s)
    if re.search(r"(?<=\d)\s*:\s*1\s*$", s):
        num_part = re.sub(r"\s*:\s*1\s*$", "", s).strip()
        if not NUMBER_RE.match(num_part):
            return None
        try:
            n = float(num_part)
        except (ValueError, OverflowError):
            return None
        return (n, ":1") if math.isfinite(n) else None
    s_cdm = re.sub(r"(?i)(cd\s*/\s*m)\s*2\b", r"\1", s)
    if NUMBER_RE.match(s_cdm):
        try:
            n = float(s_cdm)
        except (ValueError, OverflowError):
            return None
        return (n, "") if math.isfinite(n) else None
    m = _UNIT_TAIL_RE.match(s_cdm)
    if m and len(re.findall(r"\d+(?:\.\d+)?", s_cdm)) == 1:
        num_str = m.group(1).lstrip("+")
        try:
            n = float(num_str)
        except (ValueError, OverflowError):
            return None
        if not math.isfinite(n):
            return None
        tail = s_cdm[m.end(1) :].strip()
        return n, tail
    return None


def _json_scalar_num(val: object) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = strip_thousands_commas(val.strip())
        if NUMBER_RE.match(s):
            try:
                f = float(s)
                return f if math.isfinite(f) else None
            except ValueError:
                return None
    return None


def unwrap_json_value(raw: object) -> tuple[str, str]:
    """Unwrap structured JSON returned inside an AI 'value' field into plain text (EE-01).

    Returns ``(plain_text, error_message)``. Simple single-number dicts (``{"min": 6}``)
    or ``min``/``max`` (``low``/``high``) pairs become plain strings ready for normal checks;
    any other JSON object/array keeps its original text with an error so the row goes to review.
    """
    if isinstance(raw, (dict, list)):
        obj = raw
        orig = json.dumps(raw, ensure_ascii=False)
    else:
        orig = "" if raw is None else str(raw).strip()
        if not orig or orig[0] not in "{[":
            return orig, ""
        if orig[-1] not in "}]":
            return orig, "value looks like unfinished JSON – check value"
        try:
            obj = json.loads(orig)
        except json.JSONDecodeError:
            return orig, "value was returned as invalid JSON instead of plain text – check value"
        if not isinstance(obj, (dict, list)):
            return orig, ""

    if isinstance(obj, list):
        if len(obj) == 1:
            num = _json_scalar_num(obj[0])
            if num is not None:
                return fmt_num(num), ""
        return orig, "value was returned as JSON instead of plain text – check value"

    if len(obj) == 1:
        only_val = next(iter(obj.values()))
        num = _json_scalar_num(only_val)
        if num is not None:
            return fmt_num(num), ""
        return orig, "value was returned as JSON instead of plain text – check value"

    if len(obj) == 2:
        lowered = {str(k).strip().casefold(): v for k, v in obj.items()}
        lo_raw = lowered.get("min") if "min" in lowered else lowered.get("low")
        hi_raw = lowered.get("max") if "max" in lowered else lowered.get("high")
        if lo_raw is not None and hi_raw is not None and (
            {"min", "max"} == set(lowered) or {"low", "high"} == set(lowered)
        ):
            lo = _json_scalar_num(lo_raw)
            hi = _json_scalar_num(hi_raw)
            if lo is not None and hi is not None:
                return span_text(min(lo, hi), max(lo, hi)), ""
    return orig, "value was returned as JSON instead of plain text – check value"


def parse_quantity(
    raw: object,
    expected_unit: str = "",
    *,
    check_type: str = "",
    name: str = "",
    allow_eu_thousands: bool = False,
    check_typed_eu: bool = False,
    allow_range: bool = True,
) -> ParsedQuantity:
    """Unified number/unit/range parser for typed inputs, Review Fix, AI client, and datasheet values."""
    exp_u = (expected_unit or "").strip()
    target_c = canonical_unit(exp_u) if _clean_unit_raw(exp_u) else ""
    check = (check_type or "").upper()

    if isinstance(raw, bool):
        return ParsedQuantity(None, None, "", "", "", _with_expected_unit("expected a number", exp_u), False)
    if isinstance(raw, (int, float)):
        fval = float(raw)
        if not math.isfinite(fval):
            return ParsedQuantity(None, None, "", "", "", _with_expected_unit("number is not finite", exp_u), False)
        return ParsedQuantity(fval, fval, target_c, "", "", "", False)

    orig = "" if raw is None else str(raw).strip()
    if not orig:
        return ParsedQuantity(None, None, "", "", "", "no value given", False)

    dec_err = leading_zero_decimal_comma(orig)
    if dec_err:
        return ParsedQuantity(None, None, "", "", "", _with_expected_unit(dec_err, exp_u), False)

    # Reject non-finite strings or wildly oversized numbers early.
    if orig.casefold() in ("inf", "+inf", "-inf", "infinity", "+infinity", "-infinity", "nan"):
        return ParsedQuantity(None, None, "", "", "", _with_expected_unit(f"{orig!r} is not finite", exp_u), False)

    # Resolution pairs ("1920 x 1080") and named presets ("4K", "Full HD") for non-range checks.
    if not allow_range:
        t_res = unicodedata.normalize("NFKC", orig.replace("²", "").replace("³", "")).translate(_HYPHEN_TRANS)
        mp = bool(_MP_RE.search(exp_u))
        axis = resolution_axis(exp_u, name)
        is_len = target_c in _LENGTH_UNITS
        res_m = _RES_PAIR_RE.match(t_res)
        if res_m:
            w, h = int(res_m.group(1)), int(res_m.group(2))
            if min(w, h) >= 240:
                if mp:
                    n = round(w * h / 1e6, 1)
                    return ParsedQuantity(n, n, target_c, "", f"{w} × {h} = {n:g} MP", "", False)
                if axis == "horizontal":
                    return ParsedQuantity(float(w), float(w), target_c, "", f"{w} × {h} → {w} (horizontal pixels)", "", False)
                if axis == "vertical":
                    return ParsedQuantity(float(h), float(h), target_c, "", f"{w} × {h} → {h} (vertical lines)", "", False)
                amb_msg = (
                    f"ambiguous resolution ({w} × {h}) – name/unit needs horizontal/width or "
                    "vertical/height/lines, or enter one number"
                )
                return ParsedQuantity(None, None, "", "", amb_msg, _with_expected_unit(amb_msg, exp_u), False)

        if not mp and not is_len and (_RES_NAME_RE.search(name or "") or _RES_NAME_RE.search(exp_u) or axis):
            low = " " + re.sub(r"[^a-z0-9]+", " ", t_res.casefold()) + " "
            for word, (w, h) in _RES_WORDS:
                if f" {word} " in low and not re.search(r"\d{3,5}\s*[x×*]", t_res):
                    if axis == "horizontal":
                        return ParsedQuantity(float(w), float(w), target_c, "", f"{word.upper()} → {w} (horizontal pixels)", "", False)
                    if axis == "vertical":
                        return ParsedQuantity(float(h), float(h), target_c, "", f"{word.upper()} → {h} (vertical lines)", "", False)
                    amb_msg = (
                        f"ambiguous resolution ({word.upper()}) – name/unit needs horizontal/width or "
                        "vertical/height/lines, or enter one number"
                    )
                    return ParsedQuantity(None, None, "", "", amb_msg, _with_expected_unit(amb_msg, exp_u), False)

        ratio_m = _RATIO_QUAL_RE.match(t_res)
        if ratio_m:
            if check_typed_eu:
                eu_err = doubtful_typed_eu_thousands(orig, exp_u, name)
                if eu_err:
                    return ParsedQuantity(None, None, "", "", "", _with_expected_unit(eu_err, exp_u), False)
            num_clean = re.sub(r"[\s,]+", "", ratio_m.group(1).strip())
            if (allow_eu_thousands or not _EU_THOUSANDS_RE.match(num_clean)) and NUMBER_RE.match(num_clean):
                if target_c and target_c != "ratio":
                    return ParsedQuantity(
                        None, None, "ratio", "", "",
                        _with_expected_unit("ratio ':1' does not match expected unit", exp_u), False,
                    )
                try:
                    rv = float(num_clean)
                except (ValueError, OverflowError):
                    rv = math.nan
                if not math.isfinite(rv):
                    return ParsedQuantity(None, None, "", "", "", _with_expected_unit(f"{orig!r} is not finite", exp_u), False)
                qual = (ratio_m.group(2) or ratio_m.group(3) or "").strip()
                return ParsedQuantity(rv, rv, "ratio", "", qual, "", False, ratio_qual=qual)

    cleaned = _clean_quantity_text(orig)
    body, direction = _strip_direction(cleaned)
    if not body:
        return ParsedQuantity(None, None, "", direction, "", _with_expected_unit(f"{orig!r} isn't a number", exp_u), False)

    if check == "MIN" and direction == "at_most":
        return ParsedQuantity(
            None, None, "", direction, "",
            _with_expected_unit(f"minimum check does not allow upper-bound wording ({orig!r})", exp_u), False,
        )
    if check == "MAX" and direction == "at_least":
        return ParsedQuantity(
            None, None, "", direction, "",
            _with_expected_unit(f"maximum check does not allow lower-bound wording ({orig!r})", exp_u), False,
        )

    split_m = _SPAN_SPLIT_RE.match(body)
    if split_m and re.search(r"\d", split_m.group(1)):
        if not allow_range:
            return ParsedQuantity(
                None, None, "", direction, "",
                _with_expected_unit(f"{orig!r} is a range, not one number", exp_u), True,
            )
        left_raw, right_raw = split_m.group(1).strip(), split_m.group(2).strip()
        ep_l = _parse_span_endpoint(left_raw)
        ep_r = _parse_span_endpoint(right_raw)
        if ep_l is None or ep_r is None:
            return ParsedQuantity(
                None, None, "", direction, "",
                _with_expected_unit(f"{orig!r} isn't a valid range (e.g. 100 to 240)", exp_u), True,
            )
        if not allow_eu_thousands:
            for side_raw in (left_raw, right_raw):
                side_num = strip_thousands_commas(side_raw.split()[0])
                if _EU_THOUSANDS_RE.match(side_num):
                    return ParsedQuantity(
                        None, None, "", direction, "",
                        _with_expected_unit(f"{side_num!r} could be a European thousands separator", exp_u), True,
                    )
        if check_typed_eu:
            for side_raw in (left_raw, right_raw):
                eu_err = doubtful_typed_eu_thousands(side_raw, exp_u, name)
                if eu_err:
                    return ParsedQuantity(None, None, "", direction, "", _with_expected_unit(eu_err, exp_u), True)

        val_l, u_l_raw = ep_l
        val_r, u_r_raw = ep_r
        cu_l = _clean_unit_raw(u_l_raw)
        cu_r = _clean_unit_raw(u_r_raw)
        # Support frequency prefix shorthands like "2.4G-2.483GHz" -> left inherits "GHz".
        if cu_l.casefold() in ("g", "m", "k") and canonical_unit(cu_r) in ("ghz", "mhz", "khz") and cu_r.casefold().startswith(cu_l.casefold()):
            cu_l = cu_r
        if not cu_l and cu_r:
            cu_l = cu_r
        if cu_l and _SCALE_RE.search(cu_l) or (cu_r and _SCALE_RE.search(cu_r)):
            return ParsedQuantity(
                None, None, "", direction, "",
                _with_expected_unit(f"unsupported scale word in {orig!r}", exp_u), True,
            )
        if not target_c and cu_l and cu_r and canonical_unit(cu_l) != canonical_unit(cu_r):
            return ParsedQuantity(
                None, None, "", direction, "",
                _with_expected_unit(f"mismatched units in range: {cu_l!r} and {cu_r!r}", exp_u), True,
            )

        notes: list[str] = []
        vals: list[float] = []
        for val, cu in ((val_l, cu_l), (val_r, cu_r)):
            if target_c and cu and canonical_unit(cu) != target_c:
                cv, note = convert_unit(val, cu, exp_u)
                if cv is None:
                    return ParsedQuantity(
                        None, None, canonical_unit(cu), direction, "",
                        _with_expected_unit(f"unit {cu!r} does not match expected unit {exp_u!r}", exp_u), True,
                    )
                vals.append(float(cv))
                notes.append(note)
            elif cu and not target_c and not is_known_unit(cu):
                return ParsedQuantity(
                    None, None, cu, direction, "",
                    _with_expected_unit(f"unknown unit {cu!r}", exp_u), True,
                )
            else:
                vals.append(val)
        return ParsedQuantity(
            min(vals),
            max(vals),
            target_c or canonical_unit(cu_r or cu_l),
            direction,
            "; ".join(notes),
            "",
            True,
        )

    # Single endpoint (including convertible alternate unit in parentheses like "2.5 kg (5.5 lbs)").
    body = _strip_alt_paren_unit(body)
    if not allow_eu_thousands:
        head_tok = _BOUND_RE.sub("", body).split()[0] if _BOUND_RE.sub("", body).split() else ""
        if _EU_THOUSANDS_RE.match(head_tok):
            return ParsedQuantity(
                None, None, "", direction, "",
                _with_expected_unit(f"{head_tok!r} could be a European thousands separator", exp_u), False,
            )
    if check_typed_eu:
        eu_err = doubtful_typed_eu_thousands(body, exp_u, name)
        if eu_err:
            return ParsedQuantity(None, None, "", direction, "", _with_expected_unit(eu_err, exp_u), False)

    ep = _parse_span_endpoint(body)
    if ep is None:
        return ParsedQuantity(
            None, None, "", direction, "",
            _with_expected_unit(f"{orig!r} isn't a valid number", exp_u), False,
        )
    val, tail = ep
    if tail and _SCALE_RE.search(tail):
        return ParsedQuantity(
            None, None, "", direction, "",
            _with_expected_unit(f"unsupported scale word in {orig!r}", exp_u), False,
        )
    cu = _clean_unit_raw(tail)
    if target_c and cu and canonical_unit(cu) != target_c:
        cv, note = convert_unit(val, cu, exp_u)
        if cv is not None:
            return ParsedQuantity(float(cv), float(cv), target_c, direction, note, "", False)
        return ParsedQuantity(
            None, None, canonical_unit(cu), direction, "",
            _with_expected_unit(f"unit {cu!r} does not match expected unit {exp_u!r}", exp_u), False,
        )
    if cu and not target_c and not is_known_unit(cu):
        # Allow bare non-unit count descriptors like "4 ports" only when no unit is expected if it matches word/simple count?
        # Keep existing unitless count support while still rejecting stray multi-word leftovers caught by _parse_span_endpoint.
        pass
    return ParsedQuantity(val, val, target_c or canonical_unit(cu), direction, "", "", False)


def normalise_number(
    text: object,
    unit: str = "",
    name: str = "",
    *,
    allow_eu_thousands: bool = False,
) -> tuple[int | float | None, str]:
    """Extract ``(number, conversion_note)`` from a MIN/MAX/RANGE value or resolution."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return (text, "") if math.isfinite(text) else (None, "number is not finite")
    raw = str(text or "").strip()
    if not raw:
        return None, ""
    q = parse_quantity(
        raw,
        unit,
        name=name,
        allow_eu_thousands=allow_eu_thousands,
        check_typed_eu=False,
        allow_range=False,
    )
    if q.low is not None:
        val: int | float = int(q.low) if float(q.low).is_integer() and "." not in raw and not q.note else clean_float(q.low)
        return val, q.note
    if leading_zero_decimal_comma(raw) or "ambiguous resolution" in q.problem:
        return None, q.problem
    return None, ""


def products_of_pairs(text: str) -> list[float]:
    """Return products such as ``[40.0]`` for ``'2 × 20 W'``."""
    t = unicodedata.normalize("NFKC", text or "")
    return [float(a) * float(b) for a, b in re.findall(r"(?<![\d.])(\d{1,2})\s*[x×*]\s*(\d+(?:\.\d+)?)", t)]


def lowest_listed_option(wording: str) -> float | None:
    """Return the lowest number from an option list such as ``'8 GB / 16 GB'``, or None."""
    match = _OPTIONS_RE.match(unicodedata.normalize("NFKC", wording or ""))
    if not match:
        return None
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", match.group(1))]
    return min(nums) if len(nums) >= 2 else None


def parse_span_with_units(
    text: object,
    unit: str = "",
    name: str = "",
    *,
    check_typed_eu: bool = False,
) -> tuple[tuple[float, float] | None, str, str]:
    """Parse a COVERS/RANGE value checking and converting units on both endpoints via ``parse_quantity``."""
    q = parse_quantity(
        text,
        unit,
        name=name,
        allow_eu_thousands=True,
        check_typed_eu=check_typed_eu,
        allow_range=True,
    )
    if q.problem or q.low is None or q.high is None:
        return None, "", q.problem
    return (q.low, q.high), q.note, ""


def parse_span(text: object) -> tuple[float, float] | None:
    """Parse a COVERS range like ``'100 to 240'``, ``'1.13:1 to 1.47:1'``, or ``'-20 ~ 60'`` into ``(lo, hi)``."""
    span, _note, err = parse_span_with_units(text)
    if err or span is None:
        return None
    return span


def clean_float(n: int | float) -> int | float:
    """Strip IEEE-754 float noise (e.g. ``0.30000000000000004`` -> ``0.3``) without rounding away real digits."""
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        return n
    if isinstance(n, int) or not math.isfinite(n):
        return n
    if float(n).is_integer():
        return int(n)
    try:
        d = Decimal(f"{float(n):.12g}")
    except (InvalidOperation, ValueError):
        return n
    if d == d.to_integral_value():
        return int(d)
    return float(d)


def fmt_num(n: float) -> str:
    """Format a float cleanly without scientific notation, trailing ``.0``, or IEEE-754 noise."""
    cleaned = clean_float(n)
    if isinstance(cleaned, int):
        return str(cleaned)
    if not math.isfinite(cleaned):
        return str(cleaned)
    try:
        d = Decimal(f"{cleaned:.12g}").normalize()
    except (InvalidOperation, ValueError):
        return str(cleaned)
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def span_text(lo: float, hi: float) -> str:
    """Format a COVERS span as ``'100 to 240'`` (or a single number when ``lo == hi``)."""
    return fmt_num(lo) if lo == hi else f"{fmt_num(lo)} to {fmt_num(hi)}"


def same_number(a: float, b: float) -> bool:
    """Relative floating-point comparison matching v1 ``_same``."""
    return abs(a - b) <= 1e-9 * max(1.0, abs(b))


def _clean_quote_for_numbers(quote: str) -> str:
    t = _norm_unicode_chars(quote)
    t = _SPACE_THOUSANDS_RE.sub(lambda m: m.group(1).replace(" ", ""), t)
    t = re.sub(r"(?<![\d.])(\.\d+)", r"0\1", t)
    t = re.sub(r"(?<=\d)-(?=[A-Za-z″°%\"])", " ", t)
    return strip_thousands_commas(t)


def _quote_signed_numbers(quote: str) -> list[float]:
    """Extract signed numbers from ``quote`` keeping unary ``-`` distinct from range hyphens."""
    t = _clean_quote_for_numbers(quote)
    out: list[float] = []
    # Match a number together with an immediately preceding unary '-' (when not preceded by digit/unit letter).
    for m in re.finditer(r"(\d+(?:\.\d+)?)", t):
        val = float(m.group(1))
        if not math.isfinite(val):
            continue
        start = m.start()
        prefix = t[:start]
        is_neg = False
        if prefix.endswith("-") and len(prefix) >= 1:
            before_dash = prefix[-2] if len(prefix) >= 2 else ""
            if not before_dash or not (before_dash.isdigit() or before_dash.isalpha() or before_dash in "°%\""):
                is_neg = True
        elif re.search(r"(?:\bminus)\s+$", prefix, re.I):
            is_neg = True
        out.append(-val if is_neg else val)
    return out


def _negative_numbers(quote: str) -> list[float]:
    return [-n for n in _quote_signed_numbers(quote) if n < 0]


def number_in(value: object, quote: str) -> bool:
    """Return True if ``value`` appears with matching sign inside ``quote`` (DD-04)."""
    from compliance_agent.validate.keywords import tokens

    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if not math.isfinite(v):
        return False
    signed = _quote_signed_numbers(quote)
    if any(same_number(n, v) and ((n < 0) == (v < 0)) for n in signed):
        return True
    if v >= 0:
        toks = tokens(quote)
        word_nums = [float(NUMBER_WORDS[t]) for t in toks if t in NUMBER_WORDS]
        return any(same_number(n, v) for n in word_nums)
    return False


def mapped_values(cell: str, text: str) -> list[float]:
    """Return numbers mapped from Library ``mapping`` terms found in ``text`` (longest wins)."""
    from compliance_agent.validate.keywords import parse_mapping, term_spans, tokens

    toks = tokens(text)
    hits: list[tuple[int, int, float]] = []
    for term, prefix, num in parse_mapping(cell):
        hits.extend((a, b, num) for a, b in term_spans(term, prefix, toks))
    keep = [
        h
        for h in hits
        if not any(
            o is not h and o[0] <= h[0] and h[1] <= o[1] and (o[1] - o[0]) > (h[1] - h[0])
            for o in hits
        )
    ]
    return [num for _, _, num in keep]


def value_supported(value: object, text: str, mapping: str = "") -> bool:
    """True when ``value`` is in ``text`` directly, via ``0 = N/A``, ``a × b``, or ``mapping``."""
    if number_in(value, text):
        return True
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if v == 0 and ABSENT_RE.search(text or ""):
        return True
    if any(same_number(n, v) for n in products_of_pairs(text)):
        return True
    return any(same_number(n, v) for n in mapped_values(mapping, text))


def cell_value(
    value: object,
    check_type: str,
    unit: str = "",
    name: str = "",
) -> tuple[int | float | str | None, str]:
    """Validate and normalize a human-entered spec/requirement value via ``parse_quantity``.

    # ported from legacy apply.cell_value
    """
    s = "" if value is None else str(value).strip()
    if not s:
        return None, "no value given"
    if s.casefold() == "not stated":
        return "Not stated", ""
    check = (check_type or "").upper()
    if check in ("MIN", "MAX", "RANGE"):
        q = parse_quantity(
            value,
            unit,
            check_type=check,
            name=name,
            allow_eu_thousands=True,
            check_typed_eu=True,
            allow_range=False,
        )
        if q.problem or q.low is None:
            return None, q.problem or _with_expected_unit(f"{s!r} isn't one number", unit)
        val: int | float = int(q.low) if float(q.low).is_integer() and "." not in s and not q.note else clean_float(q.low)
        return val, ""
    if check == "COVERS":
        q = parse_quantity(
            value,
            unit,
            check_type=check,
            name=name,
            allow_eu_thousands=True,
            check_typed_eu=True,
            allow_range=True,
        )
        if not q.problem and q.low is not None and q.high is not None:
            if not q.is_range:
                val = int(q.low) if float(q.low).is_integer() and "." not in s and not q.note else clean_float(q.low)
                return val, ""
            return span_text(q.low, q.high), ""
        return None, q.problem or _with_expected_unit(f"{s!r} isn't a range (e.g. 100 to 240) or one number", unit)
    if check == "YESNO":
        yn = {"yes": "Yes", "y": "Yes", "no": "No", "n": "No"}.get(s.casefold())
        return (yn, "") if yn else (None, f"{s!r} isn't Yes or No")
    return s, ""
