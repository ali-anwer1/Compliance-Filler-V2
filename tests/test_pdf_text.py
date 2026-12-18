"""Tests for compliance_agent.pdf.text (ported from v1 extract.py)."""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path

from compliance_agent.pdf.text import (
    NoTextLayer,
    UnreadablePDF,
    blank_pages,
    check_readable_pdf,
    estimate_tokens,
    pdf_texts,
    pdf_to_text,
)
from tests.helpers import make_pdf


class TestPdfText(unittest.TestCase):
    def test_extracts_page_markers_and_detects_blank_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = make_pdf(
                Path(tmp) / "sample.pdf",
                [
                    ["Interactive Smartboard Datasheet", "Screen size: 75 inch UHD 4K", "Brightness: 400 nits"],
                    [],
                    ["Audio Output: 2 x 20 W speakers", "Connectivity: Wi-Fi 6 and Bluetooth 5.2"],
                ],
                title="Sample",
            )
            text = pdf_to_text(pdf)
            self.assertIn("--- Page 1 ---", text)
            self.assertIn("--- Page 3 ---", text)
            self.assertIn("Screen size: 75 inch", text)
            self.assertEqual(blank_pages(pdf), [2])
            self.assertGreaterEqual(len(pdf_texts(pdf)), 1)
            self.assertGreater(estimate_tokens(text), 10)

    def test_no_text_layer_raises_on_blank_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = make_pdf(Path(tmp) / "scanned.pdf", [[], []])
            with self.assertRaises(NoTextLayer):
                pdf_to_text(pdf)

    def test_pypdf_logger_is_quieted(self) -> None:
        self.assertGreaterEqual(logging.getLogger("pypdf").level, logging.ERROR)

    def test_t02_unreadable_empty_and_encrypted_pdfs_raise_unreadable_pdf(self) -> None:
        from pypdf import PdfWriter

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            corrupt = root / "Broken.pdf"
            corrupt.write_bytes(b"not a valid pdf file")

            empty = root / "Empty.pdf"
            empty.write_bytes(b"")

            locked = root / "Locked.pdf"
            w = PdfWriter()
            w.add_blank_page(200, 200)
            w.encrypt("secret")
            with open(locked, "wb") as fh:
                w.write(fh)

            owner_only = root / "OwnerOnly.pdf"
            w2 = PdfWriter()
            w2.add_blank_page(200, 200)
            w2.encrypt("", "owner-pass")
            with open(owner_only, "wb") as fh:
                w2.write(fh)

            for bad in (corrupt, empty, locked):
                with self.assertRaises(UnreadablePDF) as ctx:
                    check_readable_pdf(bad)
                self.assertIn(bad.name, str(ctx.exception))
                with self.assertRaises(UnreadablePDF):
                    pdf_to_text(bad)
                with self.assertRaises(UnreadablePDF):
                    blank_pages(bad)

            # Owner-password-only PDFs with empty user password open without error.
            check_readable_pdf(owner_only)
            self.assertEqual(blank_pages(owner_only), [1])

    def test_z08_saved_web_page_rejected_with_plain_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            html_pdf = root / "SavedPage.pdf"
            html_pdf.write_bytes(b"<!DOCTYPE html><html><body>Login or web page</body></html>")

            for fn in (check_readable_pdf, pdf_to_text, blank_pages):
                with self.assertRaises(UnreadablePDF) as ctx:
                    fn(html_pdf)
                self.assertIn("This file is not a PDF. It may be a saved web page.", str(ctx.exception))
            self.assertEqual(pdf_texts(html_pdf), [])

            # Leading whitespace/preamble followed by %PDF- within the first 1024 bytes still reads.
            valid = make_pdf(root / "WithPreamble.pdf", [["Screen size: 75 inch"]])
            padded = root / "Padded.pdf"
            padded.write_bytes(b"\x00\r\n" + valid.read_bytes())
            check_readable_pdf(padded)


if __name__ == "__main__":
    unittest.main()
