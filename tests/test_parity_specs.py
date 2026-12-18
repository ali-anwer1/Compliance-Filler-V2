"""Parity tests verifying v2 validate_specs() matches v1 validate() exactly."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from compliance_agent.domain import Attribute
from compliance_agent.pdf.text import pdf_texts
from compliance_agent.validate.quotes import DocText
from compliance_agent.validate.specs import legacy_review_label, validate_specs
from tests.helpers import make_pdf

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "legacy" / "spec_validation.json"


class TestParitySpecs(unittest.TestCase):
    def test_v2_matches_v1_spec_validation_fixtures(self) -> None:
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        library = [
            Attribute(
                id=idx,
                category_id=1,
                attr_id=a["id"],
                section=a["section"],
                name=a["name"],
                unit=a["unit"],
                check_type=a["check"],
                default_priority=a["priority"],
                look_for=a["look_for"],
                keywords=a["keywords"],
                exclude=a["exclude"],
                mapping=a["mapping"],
                sort_order=idx * 10,
                added_in=1,
                retired_in=None,
                flag="",
                suggested_fix="",
                fix_state="",
                evidence="",
            )
            for idx, a in enumerate(fixture["library"], start=1)
        ]

        with tempfile.TemporaryDirectory() as tmp:
            for idx, case in enumerate(fixture["cases"]):
                with self.subTest(case=case["name"]):
                    pdf_path = Path(tmp) / f"case_{idx}.pdf"
                    make_pdf(pdf_path, case["pages"])
                    doc = DocText(pdf_texts(pdf_path))
                    res = validate_specs(
                        case["model"],
                        case["reply"],
                        library,
                        doc=doc,
                        web=bool(case["web"]),
                        allow_no_quotes=bool(case["allow_no_quotes"]),
                    )
                    exp = case["expected"]
                    self.assertEqual(res.brand, exp["brand"])
                    self.assertEqual(res.ai_model_name, exp["ai_model_name"])
                    self.assertEqual(res.configuration, exp["configuration"])
                    self.assertEqual(res.quote_checked, exp["quote_checked"])
                    self.assertEqual(res.missing, exp["missing"])
                    # CC-01: duplicate datasheet IDs now report the dropped value too.
                    expected_dropped = [
                        d.replace(" (duplicate, first value kept)", " (duplicate, first kept; dropped: 43)")
                        for d in exp["dropped"]
                    ]
                    self.assertEqual(res.dropped, expected_dropped)

                    actual_rows = [
                        {
                            "id": r.attr_id,
                            "value": r.value,
                            "source": r.source,
                            "review": legacy_review_label(r.review),
                            "reasons": r.reasons,
                            "quote": r.quote,
                            "options": r.options,
                        }
                        for r in res.rows
                    ]
                    self.assertEqual(actual_rows, exp["rows"])


if __name__ == "__main__":
    unittest.main()
