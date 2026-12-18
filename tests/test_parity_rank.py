"""Parity tests verifying v2 Python scoring engine matches v1 rank_cmd.py.

Intentional v2 divergence (C8-01): products whose scorable rows are all REVIEW receive a
provisional placeholder score (NOT STATED weight = 0.25), sort after all products with a real
score in both ``Mandatory first`` and ``Score first``, and never set ``fewest_mand_fails``
(``BEST AVAILABLE``).
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from compliance_agent.domain import Attribute, Requirement, SpecValue
from compliance_agent.scoring import (
    EvalOverride,
    EvalProduct,
    build_effective_requirements,
    compute_status,
    evaluate_raw_rule,
    rank_scored_products,
    score_product,
    spec_input_map,
)
from compliance_agent.validate.numbers import parse_span

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "legacy" / "ranking.json"


def _review_enum(label: str) -> str:
    low = label.strip().casefold()
    if low == "ok":
        return "ok"
    if low == "auto (config)":
        return "auto_config"
    if low == "auto":
        return "auto"
    return "pending"


class TestParityRank(unittest.TestCase):
    def test_v2_matches_v1_rule_and_status_cases(self) -> None:
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

        for case in fixture["rule_cases"]:
            with self.subTest(rule=case):
                got = evaluate_raw_rule(
                    case["check"],
                    case["j"],
                    case["f"],
                    case["g"],
                    case["source"],
                )
                self.assertEqual(got, case["expected"])

        for sc in fixture["status_cases"]:
            with self.subTest(status=sc):
                got = compute_status(
                    library_reviewed=sc["reviewed"],
                    unreviewed=sc["unreviewed"],
                    mand_fails=sc["mand_fails"],
                    review=sc["review"],
                    mand_ns=sc["mand_ns"],
                    fewest_mand_fails=sc["fewest"],
                )
                self.assertEqual(got, sc["expected"])

    def test_v2_matches_v1_client_copy_ranking_scenarios(self) -> None:
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

        library: list[Attribute] = []
        attr_by_code: dict[str, Attribute] = {}
        for idx, raw_a in enumerate(fixture["library"], start=1):
            attr = Attribute(
                id=idx,
                category_id=1,
                attr_id=raw_a["id"],
                section=raw_a["section"],
                name=raw_a["name"],
                unit=raw_a["unit"],
                check_type=raw_a["check"],
                default_priority=raw_a["priority"],
                look_for=raw_a["look_for"],
                keywords="",
                exclude="",
                mapping="",
                sort_order=idx * 10,
                added_in=1,
                retired_in=None,
                flag="",
                suggested_fix="",
                fix_state="",
                evidence="",
            )
            library.append(attr)
            attr_by_code[attr.attr_id] = attr
        library_by_id = {a.id: a for a in library}

        products = {p["model"]: idx for idx, p in enumerate(fixture["products"], start=1)}
        brands = {p["model"]: p["brand"] for p in fixture["products"]}

        specs_by_model: dict[str, list[SpecValue]] = {m: [] for m in products}
        for sv_idx, raw_sv in enumerate(fixture["specs"], start=1):
            m = raw_sv["model"]
            attr = attr_by_code[raw_sv["id"]]
            raw_v = raw_sv["value"]
            stated = 0 if str(raw_v).strip().casefold() == "not stated" else 1
            num = num2 = yes_no = None
            if stated:
                if attr.check_type in ("MIN", "MAX", "RANGE") and isinstance(raw_v, (int, float)):
                    num = float(raw_v)
                elif attr.check_type == "COVERS":
                    span = parse_span(raw_v)
                    if span is not None:
                        num, num2 = span
                elif attr.check_type == "YESNO":
                    yes_no = 1 if str(raw_v).strip().casefold() == "yes" else 0
            specs_by_model[m].append(
                SpecValue(
                    id=sv_idx,
                    product_id=products[m],
                    attribute_id=attr.id,
                    attr_id=attr.attr_id,
                    datasheet_id=1,
                    run_id=1,
                    value_text=str(raw_v),
                    num=num,
                    num2=num2,
                    yes_no=yes_no,
                    stated=stated,
                    source="p.1",
                    page=1,
                    quote="",
                    options="",
                    review=_review_enum(raw_sv["review"]),
                    why="",
                    superseded_by=None,
                    created_at="2026-11-29T00:00:00",
                )
            )

        req_rows: list[Requirement] = []
        req_id_by_code: dict[str, int] = {}
        for r_idx, raw_r in enumerate(fixture["client_rows"], start=1):
            code = raw_r["id"]
            is_new = code.startswith("NEW-")
            attr = None if is_new else attr_by_code[code]
            v1, v2 = raw_r["value"], raw_r["value2"]
            num = float(v1) if isinstance(v1, (int, float)) else None
            num2 = float(v2) if isinstance(v2, (int, float)) else None
            yes_no = None
            if attr is not None and attr.check_type == "YESNO":
                yes_no = 1 if str(v1).strip().casefold() == "yes" else 0
            req = Requirement(
                id=r_idx,
                project_id=1,
                attribute_id=attr.id if attr else None,
                attr_id=attr.attr_id if attr else "",
                attr_name=attr.name if attr else "(Additional requirement)",
                check_type=attr.check_type if attr else "MANUAL",
                unit=attr.unit if attr else "",
                new_label=code if is_new else "",
                value_text=str(v1),
                num=num,
                num2=num2,
                yes_no=yes_no,
                priority=raw_r["priority"],
                client_wording=raw_r["wording"],
                confidence="High",
                check_note="",
                checked_at="2026-11-29T00:00:00",
                updated_at="2026-11-29T00:00:00",
                sort_order=r_idx * 10,
            )
            req_rows.append(req)
            req_id_by_code[code] = req.id

        ref_specs = {sv.attribute_id: sv for sv in specs_by_model[fixture["reference_model"]]}
        eff_reqs = build_effective_requirements(library, req_rows, ref_specs)

        for scen in fixture["scenarios"]:
            with self.subTest(scenario=scen["name"]):
                scored = []
                for model_name, pid in products.items():
                    smap, unrev = spec_input_map(library_by_id, specs_by_model[model_name])
                    raw_ov = fixture["overrides"].get(model_name, {})
                    ov_map = {
                        f"req:{req_id_by_code[code]}": EvalOverride(result=res_str)
                        for code, res_str in raw_ov.items()
                    }
                    ep = EvalProduct(
                        product_id=pid,
                        model=model_name,
                        brand=brands[model_name],
                        specs_by_attr_id=smap,
                        unreviewed=unrev,
                        overrides=ov_map,
                    )
                    scored.append(
                        score_product(
                            ep,
                            eff_reqs,
                            scores=scen["scores"],
                            weights=scen["weights"],
                            library_reviewed=scen["library_reviewed"],
                        )
                    )
                ranked = rank_scored_products(
                    scored,
                    order=scen["order"],
                    library_reviewed=scen["library_reviewed"],
                )
                actual = [
                    {
                        "rank": d.rank,
                        "model": d.model,
                        "brand": d.brand,
                        "score": None if d.score is None else round(d.score, 8),
                        "status": d.status,
                        "mand_fails": d.mand_fails,
                        "mand_ns": d.mand_ns,
                        "fails": d.fails,
                        "not_stated": d.not_stated,
                        "review": d.review,
                        "exceeds": d.exceeds,
                        "unreviewed": d.unreviewed,
                        "mand_fail_items": d.mand_fail_items,
                        "fail_items": d.fail_items,
                        "ns_items": d.ns_items,
                        "cells": [
                            {
                                "id": c.display_id,
                                "result": c.outcome,
                                "overridden": c.overridden,
                            }
                            for c in d.cells
                        ],
                    }
                    for d in ranked
                ]
                self.assertEqual(actual, scen["ranked"])

    def test_all_review_provisional_score_and_mandatory_review_best_available(self) -> None:
        """C8-01 (intentional v2 divergence from v1): all-REVIEW gets provisional score, sorts
        after all real-score products in both orders, and never blocks real products from BEST AVAILABLE."""
        library = [
            Attribute(
                id=1,
                category_id=1,
                attr_id="SB-A01",
                section="Display",
                name="Screen size",
                unit="inch",
                check_type="MIN",
                default_priority="Mandatory",
                look_for="Diagonal size",
                keywords="",
                exclude="",
                mapping="",
                sort_order=10,
                added_in=1,
                retired_in=None,
                flag="",
                suggested_fix="",
                fix_state="",
                evidence="",
            ),
            Attribute(
                id=2,
                category_id=1,
                attr_id="SB-A02",
                section="Power",
                name="Weight",
                unit="kg",
                check_type="MAX",
                default_priority="Mandatory",
                look_for="Weight",
                keywords="",
                exclude="",
                mapping="",
                sort_order=20,
                added_in=1,
                retired_in=None,
                flag="",
                suggested_fix="",
                fix_state="",
                evidence="",
            ),
        ]
        reqs = [
            Requirement(
                id=1,
                project_id=1,
                attribute_id=1,
                attr_id="SB-A01",
                attr_name="Screen size",
                check_type="MIN",
                unit="inch",
                new_label="",
                value_text="75",
                num=75.0,
                num2=None,
                yes_no=None,
                priority="Mandatory",
                client_wording="75 inch",
                confidence="High",
                check_note="",
                checked_at="2026-11-30T00:00:00",
                updated_at="2026-11-30T00:00:00",
                sort_order=10,
            ),
            Requirement(
                id=2,
                project_id=1,
                attribute_id=2,
                attr_id="SB-A02",
                attr_name="Weight",
                check_type="MAX",
                unit="kg",
                new_label="",
                value_text="50",
                num=50.0,
                num2=None,
                yes_no=None,
                priority="Mandatory",
                client_wording="Max 50 kg",
                confidence="High",
                check_note="",
                checked_at="2026-11-30T00:00:00",
                updated_at="2026-11-30T00:00:00",
                sort_order=20,
            ),
        ]
        eff = build_effective_requirements(library, reqs)
        lib_by_id = {a.id: a for a in library}

        # Product A: meets one Mandatory, fails one Mandatory -> score 0.5, 1 mand_fail
        s_a, _ = spec_input_map(
            lib_by_id,
            [
                SpecValue(1, 1, 1, "SB-A01", 1, 1, "75", 75.0, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
                SpecValue(2, 1, 2, "SB-A02", 1, 1, "60", 60.0, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
            ],
        )
        # Product Gamma: fails both Mandatory -> score 0.0 (below 0.25 provisional!), 2 mand_fails
        s_g, _ = spec_input_map(
            lib_by_id,
            [
                SpecValue(5, 3, 1, "SB-A01", 3, 1, "65", 65.0, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
                SpecValue(6, 3, 2, "SB-A02", 3, 1, "70", 70.0, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
            ],
        )
        # Products Beta & Delta: non-numeric text on both Mandatory rows -> all REVIEW (provisional 0.25)
        s_b, _ = spec_input_map(
            lib_by_id,
            [
                SpecValue(3, 2, 1, "SB-A01", 2, 1, "Large", None, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
                SpecValue(4, 2, 2, "SB-A02", 2, 1, "Light", None, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
            ],
        )
        s_d, _ = spec_input_map(
            lib_by_id,
            [
                SpecValue(7, 4, 1, "SB-A01", 4, 1, "Wide", None, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
                SpecValue(8, 4, 2, "SB-A02", 4, 1, "Slim", None, None, None, 1, "p.1", 1, "", "", "ok", "", None, ""),
            ],
        )

        for order in ("Mandatory first", "Score first"):
            with self.subTest(order=order):
                scored = [
                    score_product(EvalProduct(2, "Beta-ReviewOnly", "B", s_b, 0), eff, library_reviewed=True),
                    score_product(EvalProduct(3, "Gamma-TwoFails", "G", s_g, 0), eff, library_reviewed=True),
                    score_product(EvalProduct(1, "Alpha", "A", s_a, 0), eff, library_reviewed=True),
                    score_product(EvalProduct(4, "Delta-ReviewOnly", "D", s_d, 0), eff, library_reviewed=True),
                ]
                ranked = rank_scored_products(scored, order=order, library_reviewed=True)
                self.assertEqual(
                    [d.model for d in ranked],
                    ["Alpha", "Gamma-TwoFails", "Beta-ReviewOnly", "Delta-ReviewOnly"],
                )
                by_model = {d.model: d for d in ranked}
                self.assertTrue(by_model["Beta-ReviewOnly"].provisional_score)
                self.assertAlmostEqual(by_model["Beta-ReviewOnly"].score or 0.0, 0.25)
                self.assertFalse(by_model["Alpha"].provisional_score)
                self.assertEqual(by_model["Alpha"].status, "BEST AVAILABLE – MISSES 1 MANDATORY")
                self.assertEqual(by_model["Gamma-TwoFails"].status, "PARTIAL – MISSES 2 MANDATORY")
                self.assertEqual(by_model["Beta-ReviewOnly"].status, "REVIEW 2 ROWS")


if __name__ == "__main__":
    unittest.main()
