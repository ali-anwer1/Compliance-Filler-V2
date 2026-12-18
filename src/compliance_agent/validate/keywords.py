"""Tokenisation, keyword/exclude matching, ranked-term mappings, and AI JSON parsing.

# ported from legacy validate.py
"""

from __future__ import annotations

import json
import re
import unicodedata

TOKEN_RE = re.compile(r"\d+(?:\.\d+)?|[^\W\d_]+")

# Generic nouns/verbs that match too many attributes across categories when used alone as keywords (Z-01, Z-04).
GENERIC_KEYWORDS: frozenset[str] = frozenset({
    "endpoint", "endpoints",
    "protection", "protect", "protects", "protected", "protecting",
    "support", "supports", "supported", "supporting",
    "device", "devices",
    "management", "manage", "manages", "managed", "managing",
    "security", "secure",
    "technical",
    "system", "systems",
    "feature", "features",
    "solution", "solutions",
    "capability", "capabilities",
    "function", "functions",
    "service", "services",
    "product", "products",
})


# Additional broad single words that may still confirm quotes but are too broad alone for "Not stated" hints (CC-02).
HINT_BROAD_TERMS: frozenset[str] = frozenset({
    "report", "reports", "reporting",
    "license", "licenses", "licensing", "licence", "licences",
    "operating", "threat", "threats",
    "detect", "detects", "detected", "detection",
    "automated", "automatic", "automatically", "automation",
    "application", "applications", "app", "apps",
    "network", "networks", "networking",
    "cloud", "policy", "policies", "rule", "rules",
    "alert", "alerts", "audit", "scan", "scans", "scanning",
    "control", "controls", "update", "updates", "log", "logs", "logging",
    "user", "users", "data", "web", "file", "files", "email", "emails",
    "mode", "agent", "client", "server", "monitoring", "monitor",
    "software", "hardware", "windows", "linux", "mac", "macos", "android", "ios",
    "enterprise", "standard", "pro", "local", "remote", "real-time", "realtime",
    "time", "status", "version", "panel", "port", "ports", "power", "output", "input",
}) | GENERIC_KEYWORDS


def is_hint_broad_word(tok: str, prefix: bool = False) -> bool:
    """Return True if a single-word term is too broad to raise a standalone 'Not stated' hint (CC-02)."""
    w = (tok or "").casefold()
    if w in HINT_BROAD_TERMS or _singular(w) in HINT_BROAD_TERMS:
        return True
    if prefix and len(w) >= 4:
        return any(g.startswith(w) for g in HINT_BROAD_TERMS)
    return False


def _singular(word: str) -> str:
    w = (word or "").casefold()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ses", "xes", "ches", "shes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def is_generic_keyword(term: str) -> bool:
    """Return True if ``term`` consists solely of generic words such as ``protection`` or ``device`` (Z-01)."""
    parsed = parse_terms(term)
    if not parsed:
        return False
    toks, prefix = parsed[0]
    if prefix and len(toks) == 1:
        head = toks[0]
        return head in GENERIC_KEYWORDS or (
            len(head) >= 4 and any(g.startswith(head) for g in GENERIC_KEYWORDS)
        )
    return all(t in GENERIC_KEYWORDS for t in toks)


def keyword_matches_name_word(term: str, attr_name: str) -> bool:
    """Return True if single-token ``term`` matches any word in ``attr_name`` (singular/plural/*) (Z-01)."""
    parsed = parse_terms(term)
    if not parsed or len(parsed[0][0]) != 1:
        return False
    kw, prefix = parsed[0][0][0], parsed[0][1]
    kw_sing = _singular(kw)
    for nw in tokens(attr_name):
        if nw == kw or _singular(nw) == kw_sing:
            return True
        if prefix and (nw.startswith(kw) or _singular(nw).startswith(kw)):
            return True
    return False


class BadOutput(Exception):
    """Raised when an AI reply does not contain a usable JSON payload."""


def tokens(text: str) -> list[str]:
    """Return lower-case word and number tokens with punctuation and glued units split off.

    NFKC normalization unfolds ligatures, and ``™`` / ``℠`` are stripped beforehand so
    ``Android™`` becomes ``["android"]`` rather than ``["androidtm"]``.
    """
    # ™ / ℠ first: NFKC turns them into 'tm' / 'sm' glued onto the word.
    t = unicodedata.normalize("NFKC", re.sub("[\u2122\u2120]", " ", text or "")).lower()
    t = re.sub(r"(?<![\d.,])([1-9]\d{0,2}(?:,\d{3})+)(?!\d)", lambda m: m.group(1).replace(",", ""), t)  # 1,000 -> 1000
    t = re.sub(r"(?<=\d),(?=\d)", ".", t)           # decimal comma 2,5 -> 2.5
    return TOKEN_RE.findall(t)


def parse_terms(cell: str) -> list[tuple[list[str], bool]]:
    """Parse ``;`` or newline-separated terms into ``(token_list, prefix_wildcard)``."""
    out: list[tuple[list[str], bool]] = []
    for raw in re.split(r"[;\n]", cell or ""):
        cleaned = raw.strip()
        if not cleaned:
            continue
        prefix = cleaned.endswith("*")
        toks = tokens(cleaned.rstrip("*"))
        if toks:
            out.append((toks, prefix))
    return out


_SSID_EQUIVALENTS = frozenset({"ssid", "ssids", "essid", "essids", "bssid", "bssids", "mbssid", "mbssids"})
_BSSID_EQUIVALENTS = frozenset({"bssid", "bssids", "mbssid", "mbssids"})
_ESSID_EQUIVALENTS = frozenset({"essid", "essids", "ssid", "ssids"})


def _token_matches_word(kw: str, tok: str, next_tok: str | None, prefix: bool) -> bool:
    if tok == kw or (prefix and tok.startswith(kw)):
        return True
    if kw in ("ssid", "ssids") and tok in _SSID_EQUIVALENTS:
        return True
    if kw in ("essid", "essids") and tok in _ESSID_EQUIVALENTS:
        return True
    if kw in ("bssid", "bssids") and tok in _BSSID_EQUIVALENTS:
        return True
    if len(kw) >= 2 and tok == f"{kw}v" and next_tok is not None and next_tok[0].isdigit():
        return True
    return False


def _simple_stems(word: str) -> set[str]:
    """Return ``word`` plus simple English inflection stems for multi-word phrase matching (AA-03)."""
    stems = {word}
    if len(word) <= 4:
        return stems
    if word.endswith("ies"):
        stems.add(word[:-3] + "y")
        stems.add(word[:-3])
    elif word.endswith("es"):
        stems.add(word[:-2])
        stems.add(word[:-1])
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        stems.add(word[:-1])
    if word.endswith("ied"):
        stems.add(word[:-3] + "y")
    elif word.endswith("ed"):
        stems.add(word[:-2])
        stems.add(word[:-1])
    if word.endswith("ing") and len(word) > 5:
        stems.add(word[:-3])
        stems.add(word[:-3] + "e")
    return stems


def _word_matches_inflected(kw: str, tok: str) -> bool:
    if kw == tok:
        return True
    if not (kw.isalpha() and tok.isalpha() and min(len(kw), len(tok)) >= 4):
        return False
    return bool(_simple_stems(kw) & _simple_stems(tok))


def term_spans(term: list[str], prefix: bool, toks: list[str]) -> list[tuple[int, int]]:
    """Return ``(start, end)`` token spans where ``term`` matches inside ``toks`` (Z-05, AA-03)."""
    n = len(term)
    spans: list[tuple[int, int]] = []
    for i in range(len(toks) - n + 1):
        head_ok = all(
            _token_matches_word(
                term[k],
                toks[i + k],
                toks[i + k + 1] if i + k + 1 < len(toks) else None,
                False,
            )
            or _word_matches_inflected(term[k], toks[i + k])
            for k in range(n - 1)
        )
        if not head_ok:
            continue
        last_idx = i + n - 1
        next_tok = toks[last_idx + 1] if last_idx + 1 < len(toks) else None
        if _token_matches_word(term[-1], toks[last_idx], next_tok, prefix) or (
            n >= 2 and _word_matches_inflected(term[-1], toks[last_idx])
        ):
            spans.append((i, i + n))
    # Support hyphenated or spaced compound words (e.g. lightweight <-> light-weight).
    if n == 1 and term[0].isalpha() and len(term[0]) >= 4:
        kw = term[0]
        for i in range(len(toks) - 1):
            a, b = toks[i], toks[i + 1]
            if len(a) >= 2 and len(b) >= 2 and a.isalpha() and b.isalpha():
                joined = a + b
                if joined == kw or (prefix and joined.startswith(kw)):
                    spans.append((i, i + 2))
    elif n == 2 and all(t.isalpha() and len(t) >= 2 for t in term):
        joined = term[0] + term[1]
        for i, tok in enumerate(toks):
            if tok == joined or (prefix and tok.startswith(joined)):
                spans.append((i, i + 1))
    return spans


def found_terms(cell: str, text: str) -> list[str]:
    """Return the terms from ``cell`` (keywords or exclude) that occur in ``text``."""
    toks = tokens(text)
    return [
        " ".join(term) + ("*" if prefix else "")
        for term, prefix in parse_terms(cell)
        if term_spans(term, prefix, toks)
    ]


def parse_mapping(cell: str) -> list[tuple[list[str], bool, float]]:
    """Parse ``term=number`` pairs (e.g. ``Wi-Fi 6E=6.5; stereo=2``)."""
    out: list[tuple[list[str], bool, float]] = []
    for raw in re.split(r"[;\n]", cell or ""):
        term, sep, num = raw.rpartition("=")
        if not sep:
            continue
        try:
            val = float(num.strip().replace(",", "."))
        except ValueError:
            continue
        parsed = parse_terms(term)
        if parsed:
            out.append((parsed[0][0], parsed[0][1], val))
    return out


def parse_ai_json(raw: str) -> dict:
    """Extract and parse a JSON object from an AI reply (tolerates code fences/prose)."""
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise BadOutput(f"no JSON object in the output. Start of output: {raw[:300]!r}")
    try:
        parsed = json.loads(raw[start : end + 1])
    except json.JSONDecodeError as exc:
        raise BadOutput(f"output is not valid JSON ({exc}). Start of output: {raw[:300]!r}") from exc
    if not isinstance(parsed, dict):
        raise BadOutput("top-level JSON value is not an object.")
    return parsed
