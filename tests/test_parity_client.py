"""Parity tests verifying v2 client/typed validation matches v1 exactly."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from compliance_agent.domain import Attribute, TypedRequirementInput
from compliance_agent.pdf.text import pdf_texts, pdf_to_text
from compliance_agent.validate.client import (
    check_typed_rows,
    match_product,
    priority_flags,
    validate_client,
)
from compliance_agent.validate.quotes import DocText, uncovered_lines
from tests.helpers import make_pdf

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "legacy" / "client_validation.json"


def _build_library(raw_lib: list[dict]) -> list[Attribute]:
    return [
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
        for idx, a in enumerate(raw_lib, start=1)
    ]


class TestParityClient(unittest.TestCase):
    def test_v2_matches_v1_client_validation_fixtures(self) -> None:
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        library = _build_library(fixture["library"])
        attr_map = {a.attr_id: a for a in library}
        products: list[str] = fixture["products"]

        with tempfile.TemporaryDirectory() as tmp:
            for idx, case in enumerate(fixture["cases"]):
                with self.subTest(case=case["name"]):
                    pdf_path = Path(tmp) / f"client_{idx}.pdf"
                    make_pdf(pdf_path, case["pages"])
                    doc = DocText(pdf_texts(pdf_path))
                    full_text = pdf_to_text(pdf_path)

                    res = validate_client(case["reply"], library, doc, products)
                    gaps = uncovered_lines(full_text, [r.wording for r in res.rows])
                    exp = case["expected"]

                    self.assertEqual(res.reference_given, exp["reference_given"])
                    self.assertEqual(res.reference_model, exp["reference_model"])
                    # B-15: v2 rewords v1's "B7" cell reference for plain-text / GUI clarity.
                    for flag in res.reference_flags:
                        self.assertNotIn("B7", flag)
                    expected_ref_flags = [
                        f.replace(
                            "B7 left empty; if it is the same product, pick it in B7",
                            "reference product left empty; if it is the same product, set it as the project's reference product",
                        ).replace(
                            "then pick it in B7",
                            "then set it as the project's reference product",
                        )
                        for f in exp["reference_flags"]
                    ]
                    self.assertEqual(res.reference_flags, expected_ref_flags)
                    self.assertEqual(res.no_requirements, exp["no_requirements"])
                    self.assertEqual(res.warnings, exp["warnings"])
                    # CC-01: duplicate attribute IDs are merged rather than dropped.
                    merged_ids = {m[0] for m in res.merged}
                    expected_dropped = [
                        d.split(" – ", 1)[0]
                        for d in exp["dropped"]
                        if d.split(" – ", 1)[0] not in merged_ids
                    ]
                    self.assertEqual(
                        [d.split(" – ", 1)[0] for d in res.dropped],
                        expected_dropped,
                    )
                    self.assertEqual([[p, ln] for p, ln in gaps], exp["uncovered_lines"])

                    actual_rows = [
                        {
                            "id": r.attr_id,
                            "check": r.check_type,
                            "attribute": r.attribute,
                            "value": r.value,
                            "value2": r.value2,
                            "priority": r.priority,
                            "wording": r.wording,
                            "confidence": r.confidence,
                            "note": "" if r.attr_id in merged_ids and r.note == "duplicate" else r.note,
                            # CC-08 names the expected unit in every number refusal; normalize for v1 parity check.
                            "flags": [
                                (
                                    "expected a number"
                                    if "isn't a valid number (expected " in f
                                    else f
                                )
                                for f in r.flags
                                if not (
                                    r.attr_id in merged_ids
                                    and f.startswith("duplicate requirement merged")
                                )
                            ],
                            "note_cell": (
                                "CHECK: "
                                + "; ".join(
                                    (
                                        "expected a number"
                                        if "isn't a valid number (expected " in f
                                        else f
                                    )
                                    for f in r.flags
                                    if not (
                                        r.attr_id in merged_ids
                                        and f.startswith("duplicate requirement merged")
                                    )
                                )
                                + (f" | {'' if r.note == 'duplicate' else r.note}" if (r.note and r.note != 'duplicate') else "")
                                if r.attr_id in merged_ids and r.flags
                                else r.note_cell().replace("'notanumber' isn't a valid number (expected kg)", "expected a number")
                            ),
                        }
                        for r in res.rows
                    ]
                    self.assertEqual(actual_rows, exp["rows"])

        for mc in fixture["match_cases"]:
            with self.subTest(match_product=mc["name"]):
                self.assertEqual(list(match_product(mc["name"], products)), mc["expected"])

        for pc in fixture["priority_cases"]:
            with self.subTest(priority=pc["priority"], wording=pc["wording"]):
                self.assertEqual(priority_flags(pc["priority"], pc["wording"]), pc["expected"])

        tv = fixture["typed_valid"]
        t_rows, t_probs = check_typed_rows(attr_map, tv["rows_in"], today=fixture["today"])
        self.assertEqual(t_probs, tv["problems"])
        self.assertEqual(
            [
                {
                    "id": r.attr_id,
                    "value": r.value,
                    "value2": r.value2,
                    "priority": r.priority,
                    "wording": r.wording,
                    "note": r.note,
                }
                for r in t_rows
            ],
            tv["rows"],
        )

        tb = fixture["typed_bad"]
        _, tb_probs = check_typed_rows(attr_map, tb["rows_in"], today=fixture["today"])
        # CC-08 names the expected unit in number refusals; normalize for v1 parity comparison.
        tb_probs = [p.replace("isn't a valid number (expected inch)", "isn't a number") for p in tb_probs]
        self.assertEqual(tb_probs, tb["problems"])

    def test_v2_removes_v1_new20_and_200_row_caps(self) -> None:
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        library = _build_library(fixture["library"])
        products: list[str] = fixture["products"]

        with tempfile.TemporaryDirectory() as tmp:
            lines = [f"Requirement item {i:03d}: must support feature {i:03d}." for i in range(1, 211)]
            pdf_path = Path(tmp) / "large.pdf"
            make_pdf(pdf_path, [lines[:105], lines[105:]])
            doc = DocText(pdf_texts(pdf_path))
            reply = {
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {
                        "id": f"NEW-{i:02d}",
                        "value": f"Feature {i:03d}",
                        "value2": "",
                        "priority": "Mandatory",
                        "client_wording": f"Requirement item {i:03d}: must support feature {i:03d}.",
                        "confidence": "High",
                        "note": "Extra",
                    }
                    for i in range(1, 211)
                ],
            }
            res = validate_client(reply, library, doc, products)
            self.assertEqual(len(res.rows), 210)
            self.assertEqual(res.dropped, [])
            self.assertEqual(res.rows[24].attr_id, "NEW-25")
            self.assertEqual(res.rows[209].attr_id, "NEW-210")
            # TypedRequirementInput sequence works identically to dicts.
            attr_map = {a.attr_id: a for a in library}
            typed_rows, probs = check_typed_rows(
                attr_map,
                [TypedRequirementInput(attr_id="TS-A01", value="75", priority="Mandatory")],
            )
            self.assertEqual(probs, [])
            self.assertEqual(len(typed_rows), 1)


if __name__ == "__main__":
    unittest.main()
