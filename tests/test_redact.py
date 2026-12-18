"""Unit tests for local PDF redaction and new-category auto-redaction."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

try:
    import pymupdf as _pymupdf
except ImportError:
    _pymupdf = None

HAS_PYMUPDF = _pymupdf is not None

from compliance_agent import db, ui
from compliance_agent.config import load_settings
from compliance_agent.db import repo_categories, repo_products
from compliance_agent.pdf.text import pdf_to_text
from compliance_agent.redact.redact import (
    Finding,
    check_output,
    is_address_line,
    local_llm,
    merge,
    name_findings,
    pattern_findings,
    redaction_mark,
)
from compliance_agent.services.categories import new_category
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.redact import redact_client_pdfs
from compliance_agent.ui import UserError
from tests.helpers import CaptureUI, make_pdf, temp_data_env


class TestRedaction(unittest.TestCase):
    def test_pattern_name_address_and_keep_rules(self) -> None:
        ic_sample = "800101" + "-14-" + "5566"
        phone_sample = "012" + "-345 " + "6789"
        email_sample = "buyer@example.com"
        pages = [
            "\n".join(
                [
                    "Acme Holdings Sdn Bhd",
                    f"Contact: Mr. John Tan ({email_sample}, Tel: {phone_sample}, IC: {ic_sample})",
                    "Ref: TEN/2026/001",
                    "No. 3, Jalan Duta, 50480 Kuala Lumpur",
                    "Tingkat 5, 62000 Putrajaya",
                    "Aras kebisingan: maksimum 30 dB dalam bangunan.",
                    "SIRIM and MCMC compliance required.",
                    "Alpha 100 panel size 75 inch backcover.",
                ]
            )
        ]

        found = pattern_findings(pages)
        texts = {f.text for f in found}
        self.assertIn("Acme Holdings Sdn Bhd", texts)
        self.assertIn(email_sample, texts)
        self.assertIn(phone_sample, texts)
        self.assertIn(ic_sample, texts)
        self.assertIn("TEN/2026/001", texts)
        self.assertIn("No. 3, Jalan Duta, 50480 Kuala Lumpur", texts)
        self.assertIn("Tingkat 5, 62000 Putrajaya", texts)
        # Malay technical spec phrase with "aras" and "bangunan" must NOT be flagged as an address.
        self.assertFalse(is_address_line("Aras kebisingan: maksimum 30 dB dalam bangunan."))
        self.assertTrue(is_address_line("Tingkat 5, 62000 Putrajaya"))

        # Short name matching is whole-word only ("KC" does not match "backcover").
        n_found = name_findings(pages, ["KC", "Alpha 100", "John Tan"])
        self.assertEqual({f.text for f in n_found}, {"Alpha 100", "John Tan"})

        # Keep list protects DEFAULT_KEEP ("SIRIM", "MCMC") and product names ("Alpha 100").
        combined = found + n_found + [Finding("SIRIM", "org", "pattern", {1})]
        red, kept = merge(combined, keep=["Alpha 100"])
        self.assertIn("SIRIM", {f.text for f in kept})
        self.assertIn("Alpha 100", {f.text for f in kept})
        self.assertNotIn("SIRIM", {f.text for f in red})
        self.assertNotIn("Alpha 100", {f.text for f in red})

        # B-03: "binti" must not produce a partial "... bin" duplicate.
        binti_found = pattern_findings(["Contact: Puan Siti Aminah binti Ahmad for clarification."])
        binti_texts = {f.text for f in binti_found}
        self.assertIn("Puan Siti Aminah binti Ahmad", binti_texts)
        self.assertNotIn("Puan Siti Aminah bin", binti_texts)

        # B-08: period after an organisation name stops the match before the next sentence.
        period_found = pattern_findings(["Majlis Daerah Tanjung Khayalan. Fictional specification follows."])
        period_texts = {f.text for f in period_found}
        self.assertIn("Majlis Daerah Tanjung Khayalan", period_texts)
        self.assertNotIn("Majlis Daerah Tanjung Khayalan. Fictional", period_texts)

        # T-05: mixed-case and slash-spaced tender references match to the end without eating trailing prose.
        ref_pages = [
            "\n".join(
                [
                    "Tender No: ABC/ST/12/Tender/2026/Laser projector /30",
                    "Ref: JKR/CKM/Tender-12/2025/Phase2",
                    "Quotation: qt-2026-ab12, delivery 30 days",
                    "Ref: ABC/2026/01 for 100/240 V",
                    "Ref: ABC/2026/01A on/off switch",
                    "Tender: Supply of 50 projectors with 4000 lumens.",
                    "Ref: ABC/DEF",
                ]
            )
        ]
        ref_texts = {f.text for f in pattern_findings(ref_pages) if f.kind == "reference number"}
        self.assertIn("ABC/ST/12/Tender/2026/Laser projector /30", ref_texts)
        self.assertIn("JKR/CKM/Tender-12/2025/Phase2", ref_texts)
        self.assertIn("qt-2026-ab12", ref_texts)
        self.assertIn("ABC/2026/01", ref_texts)
        self.assertIn("ABC/2026/01A", ref_texts)
        self.assertNotIn("ABC/ST/12/T", ref_texts)
        self.assertNotIn("ABC/DEF", ref_texts)
        self.assertFalse(any("Supply of 50" in t for t in ref_texts))

        # U-05: word boundary after trigger, ignore values followed by V/Hz/W/h, and support Rujukan Kami spaced refs.
        u5_pages = [
            "\n".join(
                [
                    "Refresh:60/120Hz",
                    "Failure/1000 h",
                    "Ref 100/240 V",
                    "Ref: 50/60 Hz",
                    "Ref: 200/300 W",
                    "Ref: 20000/30000 h",
                    "Rujukan Kami: ABC 1.2/345/6 Jld 3",
                    "Ruj. Kami: ABC 1.2/345/6 Jld. 3",
                    "Rujukan Kami : XYZ 100-1/2/3 (45)",
                    "Ref.No.: ABC-2026-01",
                ]
            )
        ]
        u5_refs = {f.text for f in pattern_findings(u5_pages) if f.kind == "reference number"}
        self.assertEqual(
            u5_refs,
            {
                "ABC 1.2/345/6 Jld 3",
                "ABC 1.2/345/6 Jld. 3",
                "XYZ 100-1/2/3 (45)",
                "ABC-2026-01",
            },
        )

        # V-01: joined triggers, Tender Document No, Bil 14, and never skip letter-prefixed refs as units.
        v1_pages = [
            "\n".join(
                [
                    "RefNo: ABC/12/26",
                    "TenderNo:DEF/34/26",
                    "TENDERNO. 2026/001",
                    "Ref No: PTJ/2026/77H",
                    "Tender No. T2026W",
                    "Ref: ABC/2026/15 W.P. Kuala Lumpur",
                    "Ref: KPM/2026/Bil 14",
                    "Tender Document No: KPM/2026/14",
                    "Ref: 60/120Hz",
                ]
            )
        ]
        v1_refs = {f.text for f in pattern_findings(v1_pages) if f.kind == "reference number"}
        self.assertEqual(
            v1_refs,
            {
                "ABC/12/26",
                "DEF/34/26",
                "2026/001",
                "PTJ/2026/77H",
                "T2026W",
                "ABC/2026/15",
                "KPM/2026/Bil 14",
                "KPM/2026/14",
            },
        )

    def test_local_llm_refuses_cloud_profile(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            settings = load_settings(data_paths.settings)
            with self.assertRaises(UserError):
                local_llm(settings, True, "openai")
            prof = local_llm(settings, True, "local")
            self.assertIsNotNone(prof)
            assert prof is not None
            self.assertEqual(prof.provider, "ollama")

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_redact_client_pdfs_preview_confirm_strip_and_local_ai(self) -> None:
        import pymupdf

        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI(answers=[False, True])
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)

            settings_text = data_paths.settings.read_text(encoding="utf-8")
            settings_text = settings_text.replace(
                "names = []",
                'names = ["Secret Project Horizon", "KC"]',
            )
            data_paths.settings.write_text(settings_text, encoding="utf-8")

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(
                        conn, slug="smartboard", label="Smartboard", id_prefix="SB"
                    )
                    repo_products.create_product(
                        conn, category_id=cat.id, model="Alpha 100", brand="AcmeBrand"
                    )
            finally:
                conn.close()

            incoming_pdf = data_paths.category_incoming("smartboard") / "Tender_A.pdf"
            make_pdf(
                incoming_pdf,
                [
                    [
                        "Client: Contoh Sdn Bhd (Secret Project Horizon)",
                        "Contact: procurement@example.com",
                        "Ref: RFQ-2026-09",
                        "Panel: Alpha 100 or equivalent, minimum 75 inch, backcover metal.",
                    ]
                ],
                title="Confidential Client Title",
            )
            # Also verify mock local AI drops non-verbatim suggestions and flags real ones.
            mock_dir = root / "mock"
            mock_dir.mkdir()
            (mock_dir / "Tender_A.redact_p1.json").write_text(
                json.dumps(
                    {
                        "items": [
                            {"text": "Contoh Sdn Bhd", "kind": "company"},
                            {"text": "Invented Hallucination", "kind": "person"},
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # 1. First run: confirm=False skips writing redacted PDF, keeps preview + findings CSV.
            with ui.use(cap):
                res_no = redact_client_pdfs(
                    "smartboard",
                    use_llm=True,
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(res_no.redacted, ())
            redacted_out = data_paths.category_client_docs("smartboard") / "Tender_A.pdf"
            self.assertFalse(redacted_out.exists())
            review_dir = data_paths.category_incoming("smartboard") / "review"
            self.assertTrue(list(review_dir.glob("*_PREVIEW.pdf")))
            self.assertTrue(list(review_dir.glob("*_findings.csv")))
            self.assertIn("ignored a local-model suggestion", cap.output_text)

            # 2. Second run: confirm=True writes verified redacted PDF, removes text & metadata.
            with ui.use(cap):
                res_yes = redact_client_pdfs(
                    "smartboard",
                    use_llm=True,
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(res_yes.redacted, (redacted_out,))
            self.assertTrue(redacted_out.is_file())
            self.assertTrue(redaction_mark(redacted_out))

            extracted = pdf_to_text(redacted_out)
            self.assertNotIn("Contoh Sdn Bhd", extracted)
            self.assertNotIn("Secret Project Horizon", extracted)
            self.assertNotIn("procurement@example.com", extracted)
            self.assertNotIn("RFQ-2026-09", extracted)
            # Kept product name and technical requirement remain intact.
            self.assertIn("Alpha 100", extracted)
            self.assertIn("75 inch", extracted)

            with pymupdf.open(str(redacted_out)) as doc:
                self.assertEqual(doc.metadata.get("title", ""), "")

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_check_output_refuses_unredacted_text_and_new_category_auto_redacts(self) -> None:
        import pymupdf

        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI(answers=[True])
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)

            unredacted = root / "unredacted.pdf"
            make_pdf(unredacted, [["Acme Corp Sdn Bhd requires 75 inch display."]])
            problems = check_output(
                pymupdf,
                unredacted,
                [Finding("Acme Corp Sdn Bhd", "company", "pattern", {1})],
                drop_images=True,
            )
            self.assertTrue(any("still in the text" in p for p in problems))

            # Auto-redaction inside new_category for incoming unredacted PDF.
            ds_dir = data_paths.category_datasheets("monitor")
            inc_dir = data_paths.category_incoming("monitor")
            make_pdf(
                ds_dir / "Dell U2723QE.pdf",
                [
                    [
                        "Dell U2723QE 27-inch 4K USB-C Hub Monitor",
                        "Screen size: 27 inch IPS Black technology panel",
                        "Resolution: 3840 x 2160 at 60 Hz",
                    ]
                ],
            )
            make_pdf(
                inc_dir / "ClientSpec.pdf",
                [
                    [
                        "Acme Corp Sdn Bhd",
                        "Contact: buyer@example.com",
                        "Technical specification for office display monitor:",
                        "Screen size: minimum 27 inch IPS panel with anti-glare finish.",
                        "Resolution: minimum 3840 x 2160 4K UHD display.",
                    ]
                ],
            )
            mock_dir = root / "mock"
            mock_dir.mkdir()
            (mock_dir / "monitor.library.json").write_text(
                json.dumps(
                    {
                        "notes": "",
                        "rows": [
                            {
                                "section": "Display",
                                "attribute": "Screen size",
                                "unit": "inch",
                                "check": "MIN",
                                "priority": "Important",
                                "look_for": "Diagonal size",
                                "keywords": "screen; inch",
                                "exclude": "",
                                "mapping": "",
                                "evidence": "Screen size: 27 inch",
                                "evidence_from": "client",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with ui.use(cap):
                res = new_category(
                    "monitor",
                    label="Monitor",
                    prefix="MN",
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertIsNotNone(res.category)
            redacted_spec = data_paths.category_client_docs("monitor") / "ClientSpec.pdf"
            self.assertTrue(redacted_spec.is_file())
            self.assertTrue(redaction_mark(redacted_spec))
            self.assertNotIn("Acme Corp Sdn Bhd", pdf_to_text(redacted_spec))

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_batch_redact_skips_already_redacted_unless_named_or_all(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    repo_categories.create_category(
                        conn, slug="smartboard", label="Smartboard", id_prefix="SB"
                    )
            finally:
                conn.close()

            make_pdf(
                data_paths.category_incoming("smartboard") / "Tender_One.pdf",
                [
                    [
                        "Client: Contoh Sdn Bhd",
                        "Technical Specification for Interactive Smartboard:",
                        "Screen size: minimum 75 inch interactive display panel with anti-glare finish.",
                    ]
                ],
            )

            cap_first = CaptureUI(answers=[True])
            with ui.use(cap_first):
                first = redact_client_pdfs("smartboard", data_dir=data_paths.root)
            self.assertEqual(len(first.redacted), 1)

            # Batch run without --all or explicit name skips Tender_One without prompting.
            cap_skip = CaptureUI(answers=[])
            with ui.use(cap_skip):
                skipped = redact_client_pdfs("smartboard", data_dir=data_paths.root)
            self.assertEqual(skipped.redacted, ())
            self.assertEqual(cap_skip.questions, [])
            self.assertIn("already redacted", cap_skip.output_text)

            # Explicit name or include_redacted=True still re-runs it.
            cap_all = CaptureUI(answers=[True])
            with ui.use(cap_all):
                redo_all = redact_client_pdfs("smartboard", include_redacted=True, data_dir=data_paths.root)
            self.assertEqual(len(redo_all.redacted), 1)

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_t02_redact_records_unreadable_and_encrypted_pdfs_and_continues(self) -> None:
        from pypdf import PdfWriter

        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    repo_categories.create_category(
                        conn, slug="smartboard", label="Smartboard", id_prefix="SB"
                    )
            finally:
                conn.close()

            inc = data_paths.category_incoming("smartboard")
            inc.mkdir(parents=True, exist_ok=True)
            (inc / "01_Broken.pdf").write_bytes(b"damaged bytes")

            writer = PdfWriter()
            writer.add_blank_page(200, 200)
            writer.encrypt("secret")
            with open(inc / "02_Locked.pdf", "wb") as fh:
                writer.write(fh)

            make_pdf(
                inc / "03_Valid.pdf",
                [["Client: Contoh Sdn Bhd", "Screen size: minimum 75 inch display."]],
            )

            cap = CaptureUI(answers=[True])
            with ui.use(cap):
                res = redact_client_pdfs("smartboard", data_dir=data_paths.root)

            self.assertEqual([name for name, _ in res.failed], ["01_Broken", "02_Locked"])
            self.assertEqual(res.redacted, (data_paths.category_client_docs("smartboard") / "03_Valid.pdf",))
            self.assertIn("01_Broken.pdf", cap.output_text)
            self.assertIn("02_Locked.pdf", cap.output_text)

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_w07_safety_check_failure_recorded_and_batch_continues(self) -> None:
        from unittest.mock import patch

        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    repo_categories.create_category(
                        conn, slug="smartboard", label="Smartboard", id_prefix="SB"
                    )
            finally:
                conn.close()

            inc = data_paths.category_incoming("smartboard")
            inc.mkdir(parents=True, exist_ok=True)
            make_pdf(inc / "01_SafetyFail.pdf", [["Client: Contoh Sdn Bhd", "Technical requirements for interactive smartboard:", "Screen size: minimum 75 inch display."]])
            (inc / "02_Damaged.pdf").write_bytes(b"not a valid pdf")
            make_pdf(inc / "03_Good.pdf", [["Client: Contoh Sdn Bhd", "Technical requirements for interactive smartboard:", "Screen size: minimum 86 inch display."]])

            real_check = check_output

            def fake_check(pymupdf_mod, out_pdf, items, drop_images):
                if "01_SafetyFail" in out_pdf.name:
                    return ["'Contoh Sdn Bhd' is still in the text"]
                return real_check(pymupdf_mod, out_pdf, items, drop_images)

            cap = CaptureUI(answers=[True, True])
            with ui.use(cap), patch("compliance_agent.redact.redact.check_output", side_effect=fake_check):
                res = redact_client_pdfs("smartboard", data_dir=data_paths.root)

            # Both failures recorded without AttributeError, unsafe PDF quarantined, 03_Good still written.
            self.assertEqual([name for name, _ in res.failed], ["01_SafetyFail", "02_Damaged"])
            self.assertIn("still in the text", res.failed[0][1])
            self.assertEqual(res.redacted, (data_paths.category_client_docs("smartboard") / "03_Good.pdf",))
            self.assertFalse((data_paths.category_client_docs("smartboard") / "01_SafetyFail.pdf").exists())
            self.assertTrue(list((inc / "review").glob("01_SafetyFail_*_FAILED.pdf")))

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_t05_mixed_case_reference_fully_redacted_in_pdf(self) -> None:
        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    repo_categories.create_category(
                        conn, slug="projector", label="Projector", id_prefix="PR"
                    )
            finally:
                conn.close()

            make_pdf(
                data_paths.category_incoming("projector") / "Tender_Mixed.pdf",
                [
                    [
                        "Tender No: ABC/ST/12/Tender/2026/Laser projector /30",
                        "Brightness: minimum 4000 lumens",
                    ]
                ],
            )
            with ui.use(CaptureUI(answers=[True])):
                res = redact_client_pdfs("projector", data_dir=data_paths.root)
            self.assertEqual(len(res.redacted), 1)
            extracted = pdf_to_text(res.redacted[0])
            self.assertNotIn("ABC/ST/12", extracted)
            self.assertNotIn("Tender/2026", extracted)
            self.assertNotIn("Laser projector /30", extracted)
            self.assertIn("4000 lumens", extracted)

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_z07_extra_phone_formats_non_tech_guard_and_preview_notice(self) -> None:
        # 1. Ph. No and trunk-range phone numbers detected; technical numbers skipped.
        pages = [
            "\n".join(
                [
                    "Office Ph. No: 01234 567890",
                    "Contact Tel: 8-1234567 to 27",
                    "Wi-Fi 802.11ax, 1-800 Mbps, 20-40 MHz, 8-1234567 Mbps",
                ]
            )
        ]
        phones = {f.text for f in pattern_findings(pages) if f.kind == "phone / fax"}
        self.assertIn("01234 567890", phones)
        self.assertIn("8-1234567 to 27", phones)
        self.assertFalse(any("802.11" in p or "1-800" in p or "20-40" in p or "Mbps" in p for p in phones))

        # 2. Preview step explicitly reminds user to check people's names and postal addresses by hand.
        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    repo_categories.create_category(
                        conn, slug="projector", label="Projector", id_prefix="PR"
                    )
            finally:
                conn.close()

            make_pdf(
                data_paths.category_incoming("projector") / "Tender_Phones.pdf",
                [["Ph. No: 01234 567890", "Screen brightness: 4000 lumens"]],
            )
            cap = CaptureUI(answers=[False])
            with ui.use(cap):
                redact_client_pdfs("projector", data_dir=data_paths.root)
            combined = (cap.output_text + "\n" + "\n".join(cap.questions)).casefold()
            self.assertIn("people", combined)
            self.assertIn("names", combined)
            self.assertIn("postal address", combined)

    @unittest.skipUnless(HAS_PYMUPDF, "pymupdf not installed")
    def test_bb09_facsimile_label_redacted(self) -> None:
        pages = ["Procurement Office\nFacsimile: 5-310-0037\nBrightness: 4000 lumens"]
        phones = {f.text for f in pattern_findings(pages) if f.kind == "phone / fax"}
        self.assertIn("5-310-0037", phones)

        with temp_data_env() as (_root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    repo_categories.create_category(conn, slug="projector", label="Projector", id_prefix="PR")
            finally:
                conn.close()

            make_pdf(
                data_paths.category_incoming("projector") / "Tender_Facsimile.pdf",
                [["Procurement Office", "Facsimile: 5-310-0037", "Brightness: 4000 lumens"]],
            )
            with ui.use(CaptureUI(answers=[True])):
                res = redact_client_pdfs("projector", data_dir=data_paths.root)
            self.assertEqual(len(res.redacted), 1)
            extracted = pdf_to_text(res.redacted[0])
            self.assertNotIn("5-310-0037", extracted)
            self.assertIn("4000 lumens", extracted)


if __name__ == "__main__":
    unittest.main()
