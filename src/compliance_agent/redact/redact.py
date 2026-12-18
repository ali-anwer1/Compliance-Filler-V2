"""Pre-flight local redaction of client requirement PDFs.

# ported from legacy redact.py

Flow:
  client_docs/<category>/incoming/<doc>.pdf   (original, never leaves the laptop)
        1. find: regex patterns + [redact] names + (optional --llm) LOCAL model only
        2. review: findings CSV + preview PDF with boxes drawn on the original
        3. human confirms (y/N)
        4. redact: apply_redactions removes underlying text, strips images, metadata,
           links, annotations, widgets, TOC, and embedded files, and writes MARK
        5. check: re-read output and refuse if any finding, metadata, or image remains,
           or if no text layer is left
  client_docs/<category>/<doc>.pdf            (redacted copy ready for `client`)
"""

from __future__ import annotations

import csv
import datetime as dt
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from compliance_agent import ui
from compliance_agent.config import ProfileConfig, Settings, resolve_profile
from compliance_agent.llm.cache import Caller
from compliance_agent.llm.providers import Doc
from compliance_agent.paths import DataPaths
from compliance_agent.pdf.text import NoTextLayer, UnreadablePDF, check_readable_pdf, pdf_texts, pdf_to_text
from compliance_agent.ui import UserError
from compliance_agent.validate.keywords import parse_ai_json, tokens
from compliance_agent.validate.quotes import DocText

MARK = "redacted-by-compliance-filler"
LOCAL_PROVIDERS = frozenset({"ollama", "mock"})


def redaction_mark(pdf: Path) -> str:
    """Return the redaction marker from PDF ``/Keywords`` (or ``''`` if absent/unreadable).

    Uses ``pypdf`` so callers can check the marker even without PyMuPDF.
    """
    try:
        from pypdf import PdfReader

        with open(pdf, "rb") as fh:
            meta = PdfReader(fh).metadata or {}
        kw = str(meta.get("/Keywords", "") or "")
        return kw if MARK in kw else ""
    except Exception:
        return ""


# ---------------------------------------------------------------- detection
STATES = (
    r"Kuala Lumpur|Putrajaya|Cyberjaya|Selangor|Johor Bahru|Johor|Pulau Pinang|Penang|Perak|Pahang|Kedah|"
    r"Kelantan|Terengganu|Melaka|Malacca|Negeri Sembilan|Sabah|Sarawak|Perlis|Labuan|Shah Alam|"
    r"Petaling Jaya|Subang Jaya|Ipoh|Kuching|Kota Kinabalu|Seremban|Alor Setar|Kuantan|Kota Bharu|"
    r"Kuala Terengganu|George Town|Klang|Bangi|Kajang|Nilai|Miri|Sibu|Sandakan|Tawau"
)
_CAP = r"(?:\(?[A-Z](?:\.[A-Z])*\.|\(?[A-Z][\w&'’()-]*)"
_JOIN = r"(?:&|and|dan|of|the|bagi|AND|DAN|OF|THE|BAGI)"
# Title Case or CAPITALS only ("Jabatan", "JABATAN") – lowercase generic words are not names.
_ORG = [
    "Kementerian", "Jabatan", "Agensi", "Majlis", "Lembaga", "Suruhanjaya", "Perbadanan", "Universiti", "Kolej",
    "Sekolah", "Hospital", "Klinik", "Bahagian", "Pejabat", "Institut", "Akademi", "Polis", "Angkatan", "Kerajaan",
    "Pihak Berkuasa", "Ministry", "Department", "Agency", "Council", "Commission", "Authority", "University",
    "Institute", "Bureau",
]
_ORG_WORDS = "|".join(w for o in _ORG for w in (o, o.upper()))

PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("website", re.compile(r"\b(?:https?://|www\.)[^\s<>()\"']+")),
    ("IC number", re.compile(r"\b\d{6}-\d{2}-\d{4}\b")),
    ("phone / fax", re.compile(r"(?<![\w.])(?:\+?6?0)[ \t-]?\d{1,2}[ \t-]?\d{3,4}[ \t-]?\d{3,4}(?![\w.])")),
    (
        "company",
        re.compile(
            rf"\b{_CAP}(?:[ \t]+(?:{_CAP}|{_JOIN})){{0,6}}[ \t]+(?:Sdn\.?[ \t]*Bhd\.?|Berhad|Bhd\.?|"
            r"Corporation|Corp\.|Inc\.|Ltd\.?|Limited|PLC|LLC|Pte\.?[ \t]*Ltd\.?)"
        ),
    ),
    (
        "organisation",
        re.compile(
            rf"\b(?:{_ORG_WORDS})(?:[ \t]+{_JOIN})*(?:[ \t]+{_CAP})(?:[ \t]+(?:{_CAP}|{_JOIN}))*"
        ),
    ),
    (
        "person (title)",
        re.compile(
            r"\b(?:Encik|En\.|Puan|Pn\.|Cik|Tuan|Dato'?|Dato’|Datuk|Datin|Tan Sri|Puan Sri|Dr\.|Ir\.|Ts\.|Mr\.|Mrs\.|"
            rf"Ms\.|Prof\.)[ \t]+{_CAP}(?:[ \t]+(?:{_CAP}|(?:binti\b|bin\b|bt\.?|a/l\b|a/p\b))){{0,6}}"
        ),
    ),
    (
        "person (bin / binti)",
        re.compile(
            rf"\b{_CAP}(?:[ \t]+{_CAP}){{0,3}}[ \t]+(?:bin|binti|bt\.|a/l|a/p)[ \t]+{_CAP}(?:[ \t]+{_CAP}){{0,3}}"
        ),
    ),
    ("address", re.compile(rf"\b\d{{5}},?[ \t]+(?:{_CAP}[ \t]+){{0,3}}(?:{STATES})\b")),
)

# Match mixed-case reference numbers to the end, including slash-delimited
# segments that contain spaces (e.g. "ORG/ST/12/Tender/2026/Laser projector /30"),
# trailing Bil/No/Jld numbers after a slash (e.g. "KPM/2026/Bil 14"), joined triggers
# (RefNo, TenderNo, TENDERNO.), and multi-word triggers ("Tender Document No"), while
# still requiring a word boundary on the trigger word so "Refresh:" / "Failure/" never match (T-05, U-05, V-01).
_REF_SUFFIX_LABEL = r"(?i:Jld|Jilid|Bhg|Vol|Part|Bil|Rev|No)"
REF_RE = re.compile(
    r"(?i:\b(?:no\.?[ \t]*)?"
    r"(?:rujukan|ruj|ref(?:erence)?|tender|sebut[ \t]*harga|quotation|rfq|rfp|fail|file)"
    r"(?:"
    r"(?:no|number|bil)\b\.?"
    r"|\b\.?(?:[ \t]+(?:document|dokumen)\b\.?)?(?:[ \t]*(?:kami|tuan|no|number|bil)\b\.?)?"
    r")"
    r"(?:[ \t]*[:.][ \t]*|[ \t]+))"
    r"("
    rf"(?:[A-Z]{{2,}}[ \t]+)?[A-Za-z0-9][A-Za-z0-9/().:\-]*/[ \t]*{_REF_SUFFIX_LABEL}\.?[ \t]+(?=[A-Za-z0-9.\-]*\d)[A-Za-z0-9.\-]+"
    r"|"
    r"(?:[A-Z]{2,}[ \t]+)?"
    r"[A-Za-z0-9][A-Za-z0-9().:\-]*/[ \t]*[A-Za-z0-9][A-Za-z0-9/().:\-]*"
    r"(?:(?:[ \t]+[A-Za-z][A-Za-z\-]*){0,4}[ \t]*/[ \t]*[A-Z0-9][A-Za-z0-9/().:\-]*)*"
    r"(?:[ \t]+(?:(?:Jld|Jilid|Bhg|Vol|Part|Bil|Rev|No)\.?(?:[ \t]+[A-Za-z0-9.\-]+)?|\([A-Za-z0-9.\-]+\))){0,2}"
    r"|"
    r"[A-Za-z0-9][A-Za-z0-9().:\-]*[0-9][A-Za-z0-9().:\-]*"
    r")"
)
_PLAIN_NUM_PAIR_RE = re.compile(r"^\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?$")
_PLAIN_UNIT_INLINE_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?[ \t]*(?:v(?:ac|dc)?|hz|khz|mhz|ghz|w|kw|mw|h|hrs?|hours?)$",
    re.I,
)
_REF_UNIT_AFTER_RE = re.compile(
    r"^[ \t]*(?:v(?:ac|dc)?|hz|khz|mhz|ghz|w|kw|mw|h|hrs?|hours?)(?![A-Za-z.])\b",
    re.I,
)


_PHONE_TECH_UNIT_AFTER_RE = re.compile(
    r"^[ \t]*(?:mbps|gbps|kbps|bps|mhz|ghz|khz|hz|mm|cm|m|in|inch|inches|kg|g|w|kw|"
    r"v|vac|vdc|a|ma|db|dbi|dbm|lm|lumens|nits|px|dpi|ppi|ms|us|ns|s|sec|hrs?|hours?|"
    r"gb|tb|mb|kb)(?![A-Za-z])\b",
    re.I,
)
# Additional phone patterns (Z-07): labeled numbers ("Ph. No: 01234 567890", "Tel: ...")
# and PBX trunk ranges ("8-1234567 to 27"), both guarded against technical measurements.
_PHONE_LABEL_RE = re.compile(
    r"(?i)\b(?:ph\.?[ \t]*no\.?|phone(?:[ \t]*no\.?)?|tel\.?(?:[ \t]*no\.?)?|"
    r"fax(?:[ \t]*no\.?)?|facsimile(?:[ \t]*no\.?)?|mob\.?(?:ile)?(?:[ \t]*no\.?)?|direct(?:[ \t]*line)?)"
    r"[ \t]*[:.\-]?[ \t]*(\+?\d[\d \t().\-]{6,22}\d(?:[ \t]*(?:to|–|-|/)[ \t]*\d{1,4})?)"
)
_TRUNK_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d{1,4}-\d{6,10}(?:[ \t]*(?:to|–|-|/)[ \t]*\d{1,4})?)(?![\w.])"
)


def _is_plain_tech_value(cleaned_ref: str, trailing_text: str) -> bool:
    """Return True only when the whole match is a plain numeric value + unit (never a letter-prefixed ref)."""
    if _PLAIN_UNIT_INLINE_RE.match(cleaned_ref):
        return True
    return bool(_PLAIN_NUM_PAIR_RE.match(cleaned_ref) and _REF_UNIT_AFTER_RE.match(trailing_text))

# Street words mark a line as an address when it also has a digit ("No. 3, Jalan Duta").
STREET_RE = re.compile(
    r"(?i)\b(?:jalan|jln\.?|lorong|persiaran|lebuh|lebuhraya|taman|wisma|menara|kompleks|"
    r"presint|peti surat|p\.?\s?o\.?\s?box)\b"
)
# Building words are also ordinary words in Malay specs ("Aras kebisingan", "dalam bangunan");
# they count only next to a street word, postcode, or state (review finding 2).
LEVEL_RE = re.compile(r"(?i)\b(?:bangunan|aras|tingkat|blok)\b")
POSTCODE_STATE_RE = re.compile(rf"\b\d{{5}}\b|\b(?:{STATES})\b")
TRIM_RE = re.compile(r"^(?:&|and|dan|of|the|bagi)\s+|\s+(?:&|and|dan|of|the|bagi)$|[\s,;:]+$", re.I)

# Regulators and standards bodies named in requirements – never the client.
DEFAULT_KEEP: list[str] = [
    "SIRIM",
    "SIRIM QAS International",
    "MCMC",
    "SKMM",
    "Malaysian Communications and Multimedia Commission (MCMC)",
    "Suruhanjaya Komunikasi dan Multimedia Malaysia (SKMM)",
    "Suruhanjaya Tenaga",
    "Energy Commission",
    "Federal Communications Commission (FCC)",
    "European Commission",
    "CyberSecurity Malaysia",
    "Standards Malaysia",
    "Microsoft",
    "Google",
    "Zoom",
    "Android Enterprise",
]


def is_address_line(line: str) -> bool:
    """Return True if ``line`` looks like a Malaysian street or building address."""
    if STREET_RE.search(line):
        return bool(re.search(r"\d", line))
    return bool(LEVEL_RE.search(line) and POSTCODE_STATE_RE.search(line))


def _short(text: str) -> bool:
    """A one-word finding of 4 characters or fewer – matched as whole word only."""
    return " " not in text.strip() and len(text.strip()) <= 4


@dataclass
class Finding:
    """One potentially identifying piece of text found during PDF redaction."""

    text: str
    kind: str
    source: str  # pattern / names list / local AI
    pages: set[int] = field(default_factory=set)
    boxes: int = 0


def _norm(s: str) -> str:
    return " ".join((s or "").split()).casefold()


def _clean(s: str) -> str:
    s = " ".join(s.split())
    prev = None
    while prev != s:
        prev, s = s, TRIM_RE.sub("", s).strip()
    return s


def pattern_findings(pages: Sequence[str]) -> list[Finding]:
    """Detect emails, websites, ICs, phone numbers, companies, orgs, people, refs, and addresses."""
    out: list[Finding] = []
    for i, text in enumerate(pages, 1):
        for kind, rx in PATTERNS:
            for match in rx.finditer(text):
                cleaned = _clean(match.group(0))
                if kind == "phone / fax":
                    if not 9 <= sum(c.isdigit() for c in cleaned) <= 12:
                        continue
                    if _PHONE_TECH_UNIT_AFTER_RE.match(text[match.end() :]):
                        continue
                if len(cleaned) >= 3:
                    out.append(Finding(cleaned, kind, "pattern", {i}))
        for rx in (_PHONE_LABEL_RE, _TRUNK_PHONE_RE):
            for match in rx.finditer(text):
                cleaned = _clean(match.group(1))
                main_part = re.split(r"(?:to|–|/)", cleaned, maxsplit=1)[0]
                main_digits = sum(c.isdigit() for c in main_part)
                total_digits = sum(c.isdigit() for c in cleaned)
                if not (8 <= main_digits <= 15 and total_digits <= 17):
                    continue
                if _PHONE_TECH_UNIT_AFTER_RE.match(text[match.end() :]):
                    continue
                out.append(Finding(cleaned, "phone / fax", "pattern", {i}))
        for match in REF_RE.finditer(text):
            cleaned_ref = _clean(match.group(1))
            if len(cleaned_ref) < 4 or not any(c.isdigit() for c in cleaned_ref):
                continue
            if _is_plain_tech_value(cleaned_ref, text[match.end() :]):
                continue
            out.append(Finding(cleaned_ref, "reference number", "pattern", {i}))
        for line in text.splitlines():
            if is_address_line(line):
                cleaned_line = _clean(line)
                if cleaned_line:
                    out.append(Finding(cleaned_line, "address", "pattern", {i}))
    return out


def name_findings(pages: Sequence[str], names: Sequence[str]) -> list[Finding]:
    """Match configured ``[redact] names`` against ``pages`` (whole-word for short tokens)."""
    out: list[Finding] = []
    for raw_name in names:
        name = " ".join(str(raw_name).split())
        if not name:
            continue
        if _short(name):
            hits = {i for i, t in enumerate(pages, 1) if DocText(t).find(name) == "exact"}
        else:
            norm_name = _norm(name)
            hits = {i for i, t in enumerate(pages, 1) if norm_name in _norm(t)}
        if hits:
            out.append(Finding(name, "names list", "names list", hits))
    return out


LLM_TASK = (
    "Below is one page of a client's requirement document. The document will be shared outside the client, "
    "so everything that identifies the client or a person must be removed first.\n"
    "List every piece of text on this page that identifies them: names of organisations (companies, "
    "ministries, departments, agencies, schools, hospitals, councils), names of people, a job title next to a "
    "name, addresses, phone and fax numbers, email addresses, websites, tender / quotation / file reference "
    "numbers, and project or site names.\n"
    "Do NOT list product names, equipment brands, technical requirements, specification values, or generic "
    "words such as 'the client' or 'the department'.\n"
    "Copy each item exactly as it appears on the page, one item per entry. If there is nothing, return an "
    "empty list."
)
LLM_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "kind": {"type": "string"}},
                "required": ["text", "kind"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def local_llm(
    settings: Settings,
    use: bool,
    profile_name: str | None = None,
    model: str | None = None,
) -> ProfileConfig | None:
    """Resolve the local-only profile for ``--llm``, refusing any cloud provider."""
    if not use:
        return None
    target_profile = profile_name or settings.redact.llm_profile or "local"
    chosen = resolve_profile(settings, target_profile, model)
    if chosen.provider not in LOCAL_PROVIDERS:
        raise UserError(
            f"Profile {chosen.name!r} uses provider {chosen.provider!r}. "
            "The unredacted document must never go to the cloud – use a local profile for --llm."
        )
    return chosen


def llm_findings(
    paths: DataPaths,
    profile: ProfileConfig,
    pdf: Path,
    pages: Sequence[str],
    *,
    refresh: bool = False,
    mock_dir: Path | None = None,
) -> tuple[list[Finding], list[str]]:
    """Run local-only AI redaction detection one page at a time; drop non-verbatim suggestions."""
    resolved_mock = mock_dir
    if resolved_mock is None and profile.provider == "mock" and profile.mock_dir:
        raw = Path(profile.mock_dir)
        resolved_mock = raw if raw.is_absolute() else (paths.root / raw if (paths.root / raw).exists() else raw)

    caller = Caller(paths, profile, "redact", refresh=refresh, mock_dir=resolved_mock)
    out: list[Finding] = []
    notes: list[str] = []
    for i, text in enumerate(pages, 1):
        if not text.strip():
            continue
        try:
            rep, _, _ = caller.get(
                pdf,
                f"{LLM_TASK}\n\nPAGE {i}",
                LLM_SCHEMA,
                Doc(pdf=pdf, text=text, tag=f"redact_p{i}"),
                text_mode=True,
            )
            items = parse_ai_json(rep.raw).get("items") or []
        except Exception as exc:
            notes.append(f"page {i}: local model failed ({exc}) – only patterns and the names list were used")
            continue
        if not isinstance(items, list):
            continue
        norm_page = _norm(text)
        for it in items:
            if not isinstance(it, dict):
                continue
            s = _clean(str(it.get("text", "")))
            if len(s) < 3:
                continue
            if _norm(s) not in norm_page:
                notes.append(f"page {i}: ignored a local-model suggestion that isn't in the page text: {s[:60]!r}")
                continue
            kind = str(it.get("kind", "")).strip()[:30]
            out.append(Finding(s, f"AI: {kind}", "local AI", {i}))
    return out, notes


def merge(findings: Sequence[Finding], keep: Sequence[str]) -> tuple[list[Finding], list[Finding]]:
    """Deduplicate findings and separate items covered solely by ``keep`` terms + ``DEFAULT_KEEP``."""
    keep_sets = [set(tokens(k)) for k in [*keep, *DEFAULT_KEEP] if str(k).strip()]
    by_norm: dict[str, Finding] = {}
    for f in findings:
        key = _norm(f.text)
        if not key:
            continue
        if key in by_norm:
            existing = by_norm[key]
            existing.pages |= set(f.pages)
            if f.source not in existing.source:
                existing.source += f" + {f.source}"
        else:
            by_norm[key] = Finding(f.text, f.kind, f.source, set(f.pages))

    red: list[Finding] = []
    kept: list[Finding] = []
    for f in by_norm.values():
        ft = set(tokens(f.text))
        if ft and any(ft <= ks for ks in keep_sets):
            kept.append(f)
        else:
            red.append(f)

    # Longest first so a short finding inside a longer one does not split its box.
    red.sort(key=lambda f: -len(f.text))
    return red, kept


# ---------------------------------------------------------------- PyMuPDF operations
def _rects(page, text: str) -> list:
    if _short(text):
        import pymupdf

        want = text.strip().casefold()
        return [
            pymupdf.Rect(w[:4])
            for w in page.get_text("words")
            if want in [p.casefold() for p in re.split(r"[^\w]+", w[4]) if p]
        ]
    rects = list(page.search_for(text))
    if not rects and "\n" not in text:
        # Handle findings that wrap onto the next line by searching the two halves.
        words = text.split()
        if len(words) >= 4:
            half = len(words) // 2
            rects = list(page.search_for(" ".join(words[:half]))) + list(page.search_for(" ".join(words[half:])))
    return rects


def locate(doc, findings: Sequence[Finding]) -> dict[int, list]:
    """Search every finding across every page and return ``{page_idx: [rects]}``."""
    boxes: dict[int, list] = {}
    for f in findings:
        for pno, page in enumerate(doc):
            rects = _rects(page, f.text)
            if rects:
                f.pages.add(pno + 1)
                f.boxes += len(rects)
                boxes.setdefault(pno, []).extend(rects)
    return boxes


def image_rects(page) -> list:
    """Return bounding rectangles of all embedded images on ``page``."""
    out: list = []
    for img in page.get_images(full=True):
        try:
            out.extend(page.get_image_rects(img[0]))
        except Exception:
            pass
    return out


def write_preview(pymupdf, src: Path, boxes: dict[int, list], drop_images: bool, out: Path) -> None:
    """Save a preview PDF outlining text boxes in red and image boxes in blue."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(str(src)) as doc:
        for pno, page in enumerate(doc):
            for r in boxes.get(pno, []):
                page.draw_rect(r, color=(1, 0, 0), width=1.2)
            if drop_images:
                for r in image_rects(page):
                    page.draw_rect(r, color=(0, 0, 1), width=1.2)
        doc.save(str(out))


def redact_pdf(pymupdf, src: Path, findings: Sequence[Finding], drop_images: bool, out: Path) -> None:
    """Apply permanent text/image redactions, strip metadata/links/annotations/attachments, and write MARK."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(str(src)) as doc:
        boxes = locate(doc, [Finding(f.text, f.kind, f.source) for f in findings])
        for pno, page in enumerate(doc):
            for r in boxes.get(pno, []):
                page.add_redact_annot(r, fill=(0, 0, 0))
            if drop_images:
                for r in image_rects(page):
                    page.add_redact_annot(r, fill=(1, 1, 1))
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_REMOVE if drop_images else pymupdf.PDF_REDACT_IMAGE_PIXELS
            )
            for link in list(page.get_links()):
                page.delete_link(link)
            for annot in list(page.annots() or []):
                page.delete_annot(annot)
            for widget in list(page.widgets() or []):
                try:
                    page.delete_widget(widget)
                except Exception:
                    pass
        doc.set_toc([])
        for emb_name in list(doc.embfile_names()):
            doc.embfile_del(emb_name)
        doc.del_xml_metadata()
        doc.set_metadata(
            {
                "author": "",
                "title": "",
                "subject": "",
                "creator": "",
                "producer": "compliance-agent",
                "keywords": f"{MARK} {dt.date.today().isoformat()}",
                "creationDate": "",
                "modDate": "",
            }
        )
        doc.save(str(out), garbage=4, deflate=True, clean=True)


def check_output(pymupdf, out: Path, findings: Sequence[Finding], drop_images: bool) -> list[str]:
    """Re-read the redacted PDF and return a list of problems (empty = safe to use)."""
    problems: list[str] = []
    try:
        texts = pdf_texts(out)
    except Exception:
        texts = []
    flat = [_norm(t) for t in texts]
    doc_t = DocText(texts)
    for f in findings:
        if _short(f.text):
            left = doc_t.find(f.text) == "exact"
        else:
            left = any(_norm(f.text) in t for t in flat) or doc_t.find(f.text) == "exact"
        if left:
            problems.append(f"still in the text: {f.text!r} ({f.kind}) – redact it by hand")

    with pymupdf.open(str(out)) as doc:
        meta = {
            k: v
            for k, v in (doc.metadata or {}).items()
            if v and k not in ("producer", "keywords", "format", "encryption")
        }
        if meta:
            problems.append(f"metadata not empty: {meta}")
        if drop_images and any(page.get_images() for page in doc):
            problems.append("images are still in the file")

    try:
        pdf_to_text(out)
    except (NoTextLayer, UnreadablePDF):
        problems.append("the output has no text layer left – too much was removed")
    return problems


def redact_pdfs(
    paths: DataPaths,
    settings: Settings,
    pymupdf,
    pdfs: Sequence[Path],
    out_dir: Path,
    review_dir: Path,
    keep: Sequence[str],
    llm_profile: ProfileConfig | None,
    *,
    refresh: bool = False,
    mock_dir: Path | None = None,
    failed: list[tuple[str, str]] | None = None,
) -> list[Path]:
    """Find -> preview -> confirm (y/N) -> redact -> verify for each PDF.

    Returns the list of redacted PDF paths written to ``out_dir``.
    """
    drop_images = bool(settings.redact.drop_images)
    names = list(settings.redact.names)
    review_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    for n_done, pdf in enumerate(pdfs):
        if ui.cancelled():
            ui.say(f"STOPPED by the user – {len(pdfs) - n_done} PDF(s) not redacted, from {pdf.stem}.\n")
            break
        ui.progress(n_done, len(pdfs), pdf.stem)
        tag = f"[{pdf.stem}]"

        try:
            check_readable_pdf(pdf)
            with pymupdf.open(str(pdf)) as doc:
                if doc.needs_pass:
                    raise UnreadablePDF(
                        f"{pdf.name}: PDF is password-protected – remove the password and try again."
                    )
                pages = [page.get_text("text") for page in doc]
                n_images = sum(len(page.get_images()) for page in doc)
                meta = {
                    k: v
                    for k, v in (doc.metadata or {}).items()
                    if v and k not in ("format", "encryption")
                }
        except UnreadablePDF as exc:
            ui.say(tag, "FAILED:", exc)
            if failed is not None:
                failed.append((pdf.stem, str(exc)))
            continue
        except Exception as exc:
            msg = f"{pdf.name}: unreadable or damaged PDF ({exc})."
            ui.say(tag, "FAILED:", msg)
            if failed is not None:
                failed.append((pdf.stem, msg))
            continue

        found = pattern_findings(pages) + name_findings(pages, names)
        notes: list[str] = []
        if llm_profile is not None:
            lf, notes = llm_findings(paths, llm_profile, pdf, pages, refresh=refresh, mock_dir=mock_dir)
            found.extend(lf)

        red, kept = merge(found, keep)
        with pymupdf.open(str(pdf)) as doc:
            boxes = locate(doc, red)

        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        report_csv = review_dir / f"{pdf.stem}_{stamp}_findings.csv"
        with open(report_csv, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Action", "Kind", "Text", "Found by", "Pages", "Boxes"])
            for x in red:
                writer.writerow([
                    "REMOVE" if x.boxes else "NOT LOCATED – redact by hand",
                    x.kind,
                    x.text,
                    x.source,
                    ",".join(map(str, sorted(x.pages))),
                    x.boxes,
                ])
            for x in kept:
                writer.writerow([
                    "kept (product name)",
                    x.kind,
                    x.text,
                    x.source,
                    ",".join(map(str, sorted(x.pages))),
                    0,
                ])

        preview = review_dir / f"{pdf.stem}_{stamp}_PREVIEW.pdf"
        write_preview(pymupdf, pdf, boxes, drop_images, preview)
        ui.output_file("preview", preview)

        ui.say(
            f"{tag} {len(red)} item(s) to remove, {sum(not x.boxes for x in red)} not located, "
            f"{len(kept)} kept as product names, {n_images if drop_images else 0} image(s) to remove"
            + (f", metadata: {', '.join(meta)}" if meta else "")
        )
        for x in red:
            ui.say(f"    {'REMOVE' if x.boxes else 'NOT LOCATED'}  {x.kind:22} {x.text[:70]}")
        for note in notes:
            ui.say("    note:", note)
        ui.say(f"    findings: {report_csv}\n    preview:  {preview}  (the original with boxes – keep it on this laptop)")

        stem_norm = _norm(pdf.stem.replace("_", " "))
        hits = [x.text for x in red if _norm(x.text) and _norm(x.text) in stem_norm]
        if hits:
            ui.say(
                f"    WARNING: the file name contains {', '.join(repr(h) for h in hits)}. The AI never sees the "
                "file name, but the project and its log may reference it – consider renaming the PDF."
            )

        # D19: preview confirmation is mandatory before writing the redacted PDF.
        ui.say(
            "    NOTE: Check people's names and postal addresses by hand in the preview PDF – "
            "pattern matching cannot catch every personal name or address format."
        )
        if not ui.confirm(
            f"{tag} Open the preview. Check people's names and postal addresses by hand too. "
            "Is everything that identifies the client boxed, and nothing "
            "the requirements need? Write the redacted copy? [y/N]"
        ):
            ui.say(
                f"{tag} skipped – add missed names to [redact] names in settings.toml, or keep for "
                "wrongly boxed words, then run again.\n"
            )
            continue

        out = out_dir / pdf.name
        tmp = out_dir / f"{pdf.stem}.redacting.tmp"
        redact_pdf(pymupdf, pdf, red, drop_images, tmp)
        problems = check_output(pymupdf, tmp, red, drop_images)
        if problems:
            failed_path = review_dir / f"{pdf.stem}_{stamp}_FAILED.pdf"
            os.replace(tmp, failed_path)
            ui.say(f"{tag} NOT written to {out_dir}:")
            for p in problems:
                ui.say("    -", p)
            ui.say(f"    (the attempt is in {failed_path} – it is NOT safe to send)\n")
            if failed is not None:
                failed.append((pdf.stem, "; ".join(problems)))
            continue

        replaced = out.exists()
        os.replace(tmp, out)
        written.append(ui.output_file("redacted", out))
        ui.say(
            f"{tag} redacted copy {'replaced' if replaced else 'written'}: {out}\n"
            "    Check it once in a PDF viewer (try selecting text under a box), then run `client`.\n"
        )
    ui.progress(len(pdfs), len(pdfs))
    return written
