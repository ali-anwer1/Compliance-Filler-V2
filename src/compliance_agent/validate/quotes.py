"""Document text index for verbatim quote verification and uncovered-line checks.

# ported from legacy validate.py
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Sequence

from compliance_agent.validate.keywords import tokens

UNCHECKABLE_WORDS = frozenset({
    "yes", "no", "not", "none", "na", "n", "a", "the", "and", "or", "with", "up", "to",
})

REQ_HINT_RE = re.compile(
    r"\d|\b(shall|must|should|minimum|maximum|min|max|at least|not less than|not more than|"
    r"required|requirement|mandatory|compliant|compliance|comply|certified|certification|"
    r"compatible|compatibility|capable|support|supports|include|includes|provide|provides|"
    r"allow|allows|enable|enables|built[- ]?in|integrated|centrali[sz]ed|real[- ]?time|"
    r"automatic(?:ally)?|control|block|blocks|prevent|prevents|detect|detects|protect|protects|"
    r"encrypt\w*|monitor\w*|audit\w*|logging|policy|policies|rule|rules|exclusion\w*|"
    r"quarantine|rollback|remediat\w*|firewall|antivirus|malware|ransomware|phishing|"
    r"usb|bluetooth|hipaa|gdpr|pci|fedramp|sirim|mcmc|iso|soc|"
    r"wajib|mesti|hendaklah|sekurang|minima|maksima)\b",
    re.I,
)
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*•▪◦–]|\d+(?:\.\d+)*[.)])\s+\S")
_SHORT_LABEL_RE = re.compile(
    r"^(?:section|part|chapter|appendix|annex|table|figure|fig\.?|item|no\.?|clause|schedule|version|rev\.?|date)\b",
    re.I,
)
_ALL_CAPS_HEADING_RE = re.compile(r"^\d+(?:\.\d+)*[.)]?\s+[A-Z][A-Z\s/&,-]+$")
PAGE_LINE_RE = re.compile(
    r"^\s*(---\s*page\s+\d+\s*---|page\s+\d+(\s+of\s+\d+)?|\d+\s*/\s*\d+|\d+)\s*$",
    re.I,
)
COVER_STOP = frozenset({
    "the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "with", "be", "is", "are", "shall",
    "must", "should", "will", "by", "at", "as", "all", "any", "minimum", "maximum", "min", "max",
    "least", "than", "not", "less", "more", "dan", "atau", "yang", "untuk", "dengan", "hendaklah",
})
TABLE_HEADER_WORDS = frozenset({
    "no", "item", "items", "spec", "specification", "specifications", "category", "technical",
    "requirement", "requirements", "description", "remark", "remarks", "compliance", "comply",
    "quantity", "qty", "unit", "units", "bil", "perkara", "spesifikasi", "keterangan", "teknikal",
    "keperluan", "catatan", "particulars", "details", "feature", "features", "value", "proposed",
    "offered", "brand", "model",
})


def quote_too_short(quote: str) -> bool:
    """True when a quote has too little signal to confirm against a document."""
    toks = tokens(quote)
    if len(toks) >= 2:
        return False
    if not toks:
        return True
    tok = toks[0]
    return tok[0].isdigit() or len(tok) < 3 or tok in UNCHECKABLE_WORDS


class DocText:
    """Tokenized document index checking whether verbatim quotes appear in a PDF.

    ``find(quote)`` returns ``"exact"``, ``"near"`` (tokens in order within a short
    window for split table layouts), or ``""`` (not found).
    """

    def __init__(self, text: str | Sequence[str]) -> None:
        texts = [text] if isinstance(text, str) else list(text)
        self.versions: list[tuple[list[str], dict[str, list[int]]]] = []
        self.block_tokens: list[list[str]] = []
        for entry in texts:
            toks = tokens(entry)
            pos: dict[str, list[int]] = defaultdict(list)
            for idx, tok in enumerate(toks):
                pos[tok].append(idx)
            self.versions.append((toks, pos))
            for block in self._split_blocks(entry):
                bt = tokens(block)
                if bt:
                    self.block_tokens.append(bt)

    @staticmethod
    def _split_blocks(entry: str) -> list[str]:
        """Split document text into local blocks (blank-line paragraphs when present, else lines) (CC-02)."""
        text = entry or ""
        if re.search(r"\n\s*\n", text):
            chunks = re.split(r"\n\s*\n|^---\s*Page\s+\d+\s*---$", text, flags=re.M)
        else:
            chunks = re.split(r"\n|^---\s*Page\s+\d+\s*---$", text, flags=re.M)
        return [c.strip() for c in chunks if c and c.strip()]

    def find(self, quote: str) -> str:
        """Return ``'exact'``, ``'near'``, or ``''``."""
        q = tokens(quote)
        if not q:
            return ""
        found = [self._find(q, toks, pos) for toks, pos in self.versions]
        if "exact" in found:
            return "exact"
        if "near" in found:
            return "near"
        return ""

    @staticmethod
    def _find(q: list[str], toks: list[str], pos: dict[str, list[int]]) -> str:
        n = len(q)
        starts = pos.get(q[0], [])
        for p in starts:
            if toks[p : p + n] == q:
                return "exact"
        span = n + max(4, n)
        for p in starts:
            i = 1
            end = min(len(toks), p + span)
            for j in range(p + 1, end):
                if i < n and toks[j] == q[i]:
                    i += 1
            if i == n:
                return "near"
        return ""

    def contains(self, quote: str) -> bool:
        """True if ``quote`` appears either exactly or near-contiguously in any extraction."""
        return bool(self.find(quote))


def _content_tokens(text: str) -> list[str]:
    return [t for t in tokens(text) if t not in COVER_STOP]


def uncovered_lines(
    pdf_text: str,
    wordings: Sequence[str],
    min_tokens: int = 3,
    covered_share: float = 0.6,
) -> list[tuple[int, str]]:
    """Return ``(page, line)`` for requirement-like lines not covered by ``wordings``."""
    wording_sets = [set(_content_tokens(w)) for w in wordings if w]
    out: list[tuple[int, str]] = []
    page = 1
    for line in pdf_text.splitlines():
        page_match = re.match(r"^---\s*Page\s+(\d+)\s*---$", line.strip())
        if page_match:
            page = int(page_match.group(1))
            continue
        s = line.strip()
        if not s or PAGE_LINE_RE.match(s):
            continue
        ct = _content_tokens(s)
        is_list_item = bool(_LIST_ITEM_RE.match(s)) and any(
            t.isalpha() and len(t) >= 3 for t in ct
        )
        has_hint = bool(REQ_HINT_RE.search(s))
        if not has_hint and not is_list_item:
            continue
        effective_min = 2 if (has_hint or is_list_item) else min_tokens
        if len(ct) < effective_min:
            continue
        if len(ct) <= 2 and _SHORT_LABEL_RE.match(s):
            continue
        if not re.search(r"\d", s) and set(ct) <= TABLE_HEADER_WORDS:
            continue
        if re.match(r"^[A-Z]{1,2}[.)]\s+[^a-z\d]+$", s) or _ALL_CAPS_HEADING_RE.match(s):
            continue
        need = covered_share * len(set(ct))
        if any(len(set(ct) & ws) >= need for ws in wording_sets):
            continue
        out.append((page, s))
    return out
