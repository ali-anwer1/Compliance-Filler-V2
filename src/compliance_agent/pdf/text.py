"""PDF to text extraction with page markers and blank-page detection.

# ported from legacy extract.py

Uses PyMuPDF (best layout for datasheet tables) with a pypdf fallback.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

logging.getLogger("pypdf").setLevel(logging.ERROR)

try:
    import pymupdf
except ImportError:  # pragma: no cover
    pymupdf = None

# Below this average character count per page, the PDF is treated as scanned / image-only.
MIN_CHARS_PER_PAGE = 40


class NoTextLayer(Exception):
    """Raised when a PDF has no usable selectable text layer."""


class UnreadablePDF(Exception):
    """Raised when a PDF is damaged, unreadable, empty, or password-protected."""


def check_pdf_header(path: Path, raw: bytes) -> None:
    """Reject files that do not start with a ``%PDF-`` header (Z-08).

    The PDF specification allows leading preamble bytes before ``%PDF-`` within
    the first 1024 bytes. Files lacking ``%PDF-`` (for example, a saved HTML web
    page with a ``.pdf`` extension) must fail cleanly before PyMuPDF or any AI
    call touches them.
    """
    if b"%PDF-" not in raw[:1024]:
        raise UnreadablePDF(
            f"{path.name}: This file is not a PDF. It may be a saved web page."
        )


def _read_pdf_bytes(path: Path) -> bytes:
    """Read raw bytes from ``path`` without leaving a PDF-parser file handle open."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise UnreadablePDF(f"{path.name}: cannot read PDF ({exc}).") from None
    if not raw:
        raise UnreadablePDF(f"{path.name}: PDF file is empty.")
    check_pdf_header(path, raw)
    return raw


def _pages(path: Path) -> list[str]:
    # Read bytes first so neither PyMuPDF nor pypdf can keep a Windows file lock on failure.
    raw = _read_pdf_bytes(path)
    if pymupdf is not None:
        try:
            with pymupdf.open(stream=raw, filetype="pdf") as doc:
                if doc.needs_pass:
                    raise UnreadablePDF(
                        f"{path.name}: PDF is password-protected – remove the password and try again."
                    )
                if len(doc) == 0:
                    raise UnreadablePDF(f"{path.name}: PDF has no pages.")
                return [page.get_text("text", sort=True).strip() for page in doc]
        except UnreadablePDF:
            raise
        except Exception as exc:
            raise UnreadablePDF(f"{path.name}: unreadable or damaged PDF ({exc}).") from None
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ImportError("Install PyMuPDF: pip install pymupdf") from exc
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            try:
                decrypted = reader.decrypt("")
            except Exception:
                decrypted = 0
            if not decrypted:
                raise UnreadablePDF(
                    f"{path.name}: PDF is password-protected – remove the password and try again."
                )
        if len(reader.pages) == 0:
            raise UnreadablePDF(f"{path.name}: PDF has no pages.")
        return [(page.extract_text() or "").strip() for page in reader.pages]
    except UnreadablePDF:
        raise
    except Exception as exc:
        raise UnreadablePDF(f"{path.name}: unreadable or damaged PDF ({exc}).") from None


def check_readable_pdf(path: Path) -> None:
    """Verify ``path`` opens as a non-empty, unencrypted PDF without keeping a file handle open."""
    _pages(path)


def pdf_to_text(path: Path) -> str:
    """Extract PDF text with ``--- Page N ---`` markers; raises ``NoTextLayer`` if too sparse."""
    pages = _pages(path)
    n = len(pages)
    total = sum(len(t) for t in pages)
    if n == 0 or total / n < MIN_CHARS_PER_PAGE:
        raise NoTextLayer(
            f"{path.name}: almost no text could be extracted ({total} characters over {n} page(s)). "
            "It is probably a scanned or image-only PDF. Export it again from the original document "
            "so the text stays selectable."
        )
    return "\n\n".join(f"--- Page {i} ---\n{t}" for i, t in enumerate(pages, start=1))


def blank_pages(path: Path) -> list[int]:
    """Return 1-based page numbers with fewer than ``MIN_CHARS_PER_PAGE`` characters.

    Catches a few scanned annex pages inside an otherwise text-based PDF (review finding 8).
    """
    return [i for i, t in enumerate(_pages(path), start=1) if len(t) < MIN_CHARS_PER_PAGE]


def pdf_texts(path: Path) -> list[str]:
    """Return every distinct text extraction for verbatim quote/evidence checks only.

    Different extractors order two-column layouts and wrapped table cells differently,
    so a real quote split in one pass may stay intact in another.
    """
    try:
        raw = _read_pdf_bytes(path)
    except UnreadablePDF:
        return []
    texts: list[str] = []
    if pymupdf is not None:
        for sort in (True, False):
            try:
                with pymupdf.open(stream=raw, filetype="pdf") as doc:
                    if doc.needs_pass:
                        continue
                    texts.append("\n".join(page.get_text("text", sort=sort) for page in doc))
            except Exception:
                # One extractor failing should not block the fallback extractor.
                pass
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        if not reader.is_encrypted or reader.decrypt(""):
            texts.append("\n".join((page.extract_text() or "") for page in reader.pages))
    except Exception:
        pass

    unique: list[str] = []
    for text in texts:
        if text.strip() and text not in unique:
            unique.append(text)
    return unique


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 characters per token for English text)."""
    return len(text) // 4
