"""Shared test helpers (no external network, Excel, or display required)."""

from __future__ import annotations

import contextlib
import importlib.util
import os
import tempfile
from pathlib import Path
from typing import Iterator

from compliance_agent.paths import DataPaths

HAS_TKINTER = (
    importlib.util.find_spec("tkinter") is not None
    and importlib.util.find_spec("_tkinter") is not None
)


class CaptureUI:
    """In-memory UI adapter for testing commands without stdin/stdout."""

    def __init__(
        self,
        *,
        answers: list[bool] | None = None,
        cancel_after: int | None = None,
    ) -> None:
        self.messages: list[str] = []
        self.files: list[tuple[str, Path]] = []
        self.progress_events: list[tuple[int, int, str]] = []
        self.questions: list[str] = []
        self._answers = list(answers or [])
        self._cancel_after = cancel_after
        self._cancel_checks = 0

    def message(self, text: str, end: str = "\n") -> None:
        self.messages.append(text + end)

    def confirm(self, question: str) -> bool:
        self.questions.append(question)
        if self._answers:
            return bool(self._answers.pop(0))
        return False

    def progress(self, done: int, total: int, label: str = "") -> None:
        self.progress_events.append((done, total, label))

    def file(self, kind: str, path: Path) -> None:
        self.files.append((kind, Path(path)))

    def cancelled(self) -> bool:
        self._cancel_checks += 1
        return (
            self._cancel_after is not None
            and self._cancel_checks > self._cancel_after
        )

    @property
    def output_text(self) -> str:
        return "".join(self.messages)


@contextlib.contextmanager
def temp_data_env() -> Iterator[tuple[Path, DataPaths, Path]]:
    """Provide an isolated temp folder with ``DataPaths`` and a temp ``location.toml``."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data_dir = root / "data"
        location_file = root / "appdata" / "location.toml"
        old_env = os.environ.pop("COMPLIANCE_AGENT_DATA_DIR", None)
        try:
            yield root, DataPaths(root=data_dir), location_file
        finally:
            if old_env is not None:
                os.environ["COMPLIANCE_AGENT_DATA_DIR"] = old_env
            else:
                os.environ.pop("COMPLIANCE_AGENT_DATA_DIR", None)


def _pdf_esc(s: str) -> bytes:
    b = s.encode("cp1252", errors="replace")
    return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def make_pdf(path: Path, pages: list[list[str]], title: str = "") -> Path:
    """Write a small selectable-text PDF readable by PyMuPDF and pypdf.

    # ported from legacy tests/helpers.py
    ``pages`` is a list of pages, each a list of text lines; ``[]`` creates a blank page.
    """
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    kids: list[int] = []
    for lines in pages:
        stream = (
            b"BT /F1 11 Tf 14 TL 50 790 Td "
            + b" ".join(b"(" + _pdf_esc(line) + b") Tj T*" for line in lines)
            + b" ET"
        )
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(
            add(
                b"<< /Type /Page /Parent PAGES 0 R /MediaBox [0 0 595 842] "
                b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>" % (font, content)
            )
        )
    pages_id = add(
        b"<< /Type /Pages /Kids ["
        + b" ".join(b"%d 0 R" % k for k in kids)
        + b"] /Count %d >>" % len(kids)
    )
    objs = [o.replace(b"PAGES", str(pages_id).encode()) for o in objs]
    info = add(b"<< /Title (" + _pdf_esc(title) + b") >>") if title else None
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for idx, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % idx + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root %d 0 R" % (len(objs) + 1, catalog)
    if info:
        out += b" /Info %d 0 R" % info
    out += b" >>\nstartxref\n%d\n%%%%EOF\n" % xref
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path
