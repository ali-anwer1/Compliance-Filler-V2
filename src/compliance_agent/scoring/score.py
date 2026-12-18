"""Product scoring and effective-requirement resolution (D23, D36, D43).

# ported from legacy rank_cmd.py (ClientCopy.requirement_rows, ClientCopy.score)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from compliance_agent.domain import NUMERIC_CHECKS, Attribute, Requirement, SpecValue
from compliance_agent.scoring.reasons import build_reason
from compliance_agent.scoring.rules import (
    DEFAULT_SCORES,
    DEFAULT_WEIGHTS,
    evaluate_raw_rule,
    excel_value,
    is_blank,
    value_to_text,
)
from compliance_agent.scoring.status import compute_status


@dataclass(frozen=True)
class EvalRequirement:
    """One effective requirement row evaluated for every product."""

    target_key: str
    requirement_id: int | None
    attribute_id: int | None
    display_id: str
    attr_name: str
    check_type: str
    unit: str
    value: object
    value2: object
    value_text: str
    value2_text: str
    num: float | None
    num2: float | None
    priority: str
    source: str  # 'Client' | 'Reference' | ''
    sort_order: int


@dataclass(frozen=True)
class EvalSpec:
    """Product spec input used during scoring."""

    spec_value_id: int | None
    value: object
    value_text: str
    stated: bool


@dataclass(frozen=True)
class EvalOverride:
    """Reviewer override applied to ``(product_id, target_key)``."""

    result: str
    note: str = ""


@dataclass(frozen=True)
class EvalProduct:
    """One candidate product with its active specs, unreviewed count, and overrides."""

    product_id: int
    model: str
    brand: str
    specs_by_attr_id: Mapping[int, EvalSpec]
    unreviewed: int
    overrides: Mapping[str, EvalOverride] = field(default_factory=dict)


@dataclass(frozen=True)
class CellEvaluation:
    """Evaluated outcome and plain-English reason for one ``(product, requirement)``."""

    target_key: str
    requirement_id: int | None
    attribute_id: int | None
    display_id: str
    attr_name: str
    check_type: str
    unit: str
    req_source: str
    req_value_text: str
    req_num: float | None
    req_num2: float | None
    req_priority: str
    spec_value_id: int | None
    spec_value_text: str
    outcome: str
    overridden: bool
    reason: str
    sort_order: int


@dataclass
class ScoredProduct:
    """Full scoring summary for one product."""

    product_id: int
    model: str
    brand: str
    rank: int = 0
    score: float | None = None
    status: str = ""
    mand_fails: int = 0
    mand_ns: int = 0
    mand_review: int = 0
    fails: int = 0
    not_stated: int = 0
    review: int = 0
    exceeds: int = 0
    unreviewed: int = 0
    provisional_score: bool = False
    no_data: bool = False
    mand_fail_items: list[str] = field(default_factory=list)
    fail_items: list[str] = field(default_factory=list)
    ns_items: list[str] = field(default_factory=list)
    cells: list[CellEvaluation] = field(default_factory=list)


def _spec_to_eval_value(check_type: str, sv: SpecValue) -> object:
    if not sv.stated:
        return "Not stated"
    check = (check_type or "").upper()
    if check in ("MIN", "MAX", "RANGE") and sv.num is not None:
        return float(sv.num)
    if check == "COVERS" and sv.num is not None:
        if sv.num2 is not None and sv.num2 != sv.num:
            return f"{value_to_text(sv.num)} to {value_to_text(sv.num2)}"
        return float(sv.num)
    if check == "YESNO" and sv.yes_no is not None:
        return "Yes" if sv.yes_no == 1 else "No"
    return excel_value(sv.value_text)


def spec_input_map(
    library_by_id: Mapping[int, Attribute],
    specs: Sequence[SpecValue],
) -> tuple[dict[int, EvalSpec], int]:
    """Convert active ``SpecValue`` rows into ``({attribute_id: EvalSpec}, unreviewed_count)``."""
    out: dict[int, EvalSpec] = {}
    unreviewed = 0
    for sv in specs:
        if sv.review not in ("ok", "auto", "auto_config"):
            unreviewed += 1
        attr = library_by_id.get(sv.attribute_id)
        check = attr.check_type if attr is not None else ""
        val = _spec_to_eval_value(check, sv)
        out[sv.attribute_id] = EvalSpec(
            spec_value_id=sv.id,
            value=val,
            value_text=sv.value_text,
            stated=bool(sv.stated),
        )
    return out, unreviewed


def _req_to_eval_values(check_type: str, req: Requirement) -> tuple[object, object, str, str]:
    check = (check_type or "").upper()
    if check in NUMERIC_CHECKS and req.num is not None:
        v1: object = float(req.num)
        v2: object = float(req.num2) if req.num2 is not None else ""
        t1 = req.value_text or value_to_text(req.num)
        t2 = value_to_text(req.num2) if req.num2 is not None else ""
        return v1, v2, t1, t2
    if check == "YESNO" and req.yes_no is not None:
        yn = "Yes" if req.yes_no == 1 else "No"
        return yn, "", yn, ""
    v1 = excel_value(req.value_text)
    v2 = float(req.num2) if req.num2 is not None else ""
    t2 = value_to_text(req.num2) if req.num2 is not None else ""
    return v1, v2, req.value_text, t2


def build_effective_requirements(
    library: Sequence[Attribute],
    requirements: Sequence[Requirement],
    ref_specs_by_attr_id: Mapping[int, SpecValue] | None = None,
) -> list[EvalRequirement]:
    """Combine client requirements, Reference-model fallback (D23), and ``NEW-*`` items."""
    req_by_attr_id: dict[int, Requirement] = {}
    new_reqs: list[Requirement] = []
    for req in requirements:
        if req.attribute_id is not None:
            req_by_attr_id.setdefault(req.attribute_id, req)
        else:
            new_reqs.append(req)

    # Order Library attributes by sort_order, including any retired attribute used by a client row.
    ordered_attrs = sorted(
        (a for a in library if a.retired_in is None or a.id in req_by_attr_id),
        key=lambda a: (a.sort_order, a.id),
    )

    out: list[EvalRequirement] = []
    next_sort = 10
    for attr in ordered_attrs:
        req = req_by_attr_id.get(attr.id)
        ag: object = ""
        g_val: object = ""
        t1 = ""
        t2 = ""
        if req is not None:
            ag, g_val, t1, t2 = _req_to_eval_values(attr.check_type, req)

        ae: object = ""
        ae2: object = ""
        ae_t1 = ""
        ae_t2 = ""
        if (
            is_blank(ag)
            and ref_specs_by_attr_id is not None
            and attr.retired_in is None
            and attr.check_type != "MANUAL"
        ):
            ref_sv = ref_specs_by_attr_id.get(attr.id)
            if ref_sv is not None and ref_sv.stated and not is_blank(ref_sv.value_text):
                if attr.check_type in NUMERIC_CHECKS and ref_sv.num is not None:
                    ae = float(ref_sv.num)
                    ae_t1 = ref_sv.value_text or value_to_text(ref_sv.num)
                    if attr.check_type == "COVERS" and ref_sv.num2 is not None and ref_sv.num2 != ref_sv.num:
                        ae2 = float(ref_sv.num2)
                        ae_t2 = value_to_text(ref_sv.num2)
                elif attr.check_type == "YESNO" and ref_sv.yes_no is not None:
                    ae = "Yes" if ref_sv.yes_no == 1 else "No"
                    ae_t1 = str(ae)
                else:
                    ae = excel_value(ref_sv.value_text)
                    ae_t1 = ref_sv.value_text

        has_client = not is_blank(ag)
        has_ref = not is_blank(ae)
        f_val = ag if has_client else ae
        final_g = g_val if has_client else ae2
        final_t1 = t1 if has_client else ae_t1
        final_t2 = t2 if has_client else ae_t2
        source = "Client" if has_client else ("Reference" if has_ref else "")
        pri = ((req.priority if req and req.priority else attr.default_priority) if not is_blank(f_val) else "")
        if req is None and is_blank(f_val):
            continue

        target_key = f"req:{req.id}" if req is not None else f"attr:{attr.id}"
        out.append(
            EvalRequirement(
                target_key=target_key,
                requirement_id=req.id if req is not None else None,
                attribute_id=attr.id,
                display_id=attr.attr_id,
                attr_name=attr.name,
                check_type=attr.check_type,
                unit=attr.unit,
                value=f_val,
                value2=final_g,
                value_text=final_t1,
                value2_text=final_t2,
                num=float(f_val) if isinstance(f_val, (int, float)) and not isinstance(f_val, bool) else None,
                num2=float(final_g) if isinstance(final_g, (int, float)) and not isinstance(final_g, bool) else None,
                priority=pri,
                source=source,
                sort_order=next_sort,
            )
        )
        next_sort += 10

    for req in sorted(new_reqs, key=lambda r: (r.sort_order, r.id)):
        val_txt = req.value_text or "(see wording)"
        out.append(
            EvalRequirement(
                target_key=f"req:{req.id}",
                requirement_id=req.id,
                attribute_id=None,
                display_id=req.new_label,
                attr_name=req.value_text or req.new_label,
                check_type="NEW",
                unit="",
                value=val_txt,
                value2="",
                value_text=val_txt,
                value2_text="",
                num=None,
                num2=None,
                priority=req.priority or "Important",
                source="Client",
                sort_order=next_sort,
            )
        )
        next_sort += 10

    return out


def score_product(
    product: EvalProduct,
    reqs: Sequence[EvalRequirement],
    *,
    scores: Mapping[str, float] | None = None,
    weights: Mapping[str, float] | None = None,
    library_reviewed: bool = True,
) -> ScoredProduct:
    """Evaluate every requirement for ``product``, applying overrides and computing weighted score."""
    score_map = {k.casefold(): float(v) for k, v in (scores or DEFAULT_SCORES).items()}
    weight_map = {k.casefold(): float(v) for k, v in (weights or DEFAULT_WEIGHTS).items()}

    num = 0.0
    den = 0.0
    review_den = 0.0
    scored_req_count = 0
    stated_req_count = 0
    out = ScoredProduct(
        product_id=product.product_id,
        model=product.model,
        brand=product.brand,
        unreviewed=product.unreviewed,
    )

    for req in reqs:
        spec = product.specs_by_attr_id.get(req.attribute_id) if req.attribute_id is not None else None
        ov = product.overrides.get(req.target_key)
        overridden = ov is not None and not is_blank(ov.result)

        if overridden:
            assert ov is not None
            outcome = ov.result.strip().upper()
            override_note = ov.note
        else:
            outcome = evaluate_raw_rule(
                req.check_type,
                spec.value if spec is not None else "",
                req.value,
                req.value2,
                req.source,
            )
            override_note = ""

        if not is_blank(req.value) or overridden:
            scored_req_count += 1
            if overridden:
                if outcome in ("EXCEEDS", "MEETS", "EQUIVALENT", "FAILS"):
                    stated_req_count += 1
            elif (
                spec is not None
                and spec.stated
                and not is_blank(spec.value)
                and value_to_text(spec.value).strip().upper() != "NOT STATED"
            ):
                stated_req_count += 1

        spec_val = spec.value if spec is not None else ""
        spec_text = spec.value_text if spec is not None else ""
        reason = build_reason(
            check_type=req.check_type,
            attr_name=req.attr_name,
            unit=req.unit,
            spec_val=spec_val,
            spec_text=spec_text,
            req_val=req.value,
            req_val2=req.value2,
            req_text=req.value_text,
            req2_text=req.value2_text,
            req_source=req.source,
            outcome=outcome,
            overridden=overridden,
            override_note=override_note,
        )

        if not is_blank(req.value) or overridden:
            out.cells.append(
                CellEvaluation(
                    target_key=req.target_key,
                    requirement_id=req.requirement_id,
                    attribute_id=req.attribute_id,
                    display_id=req.display_id,
                    attr_name=req.attr_name,
                    check_type=req.check_type,
                    unit=req.unit,
                    req_source=req.source or "Client",
                    req_value_text=req.value_text,
                    req_num=req.num,
                    req_num2=req.num2,
                    req_priority=req.priority,
                    spec_value_id=spec.spec_value_id if spec is not None else None,
                    spec_value_text=spec_text,
                    outcome=outcome,
                    overridden=overridden,
                    reason=reason,
                    sort_order=req.sort_order,
                )
            )

        mandatory = req.priority.casefold() == "mandatory"
        weight = weight_map.get(req.priority.casefold(), 0.0) if not is_blank(req.value) else 0.0
        if outcome.casefold() in score_map:
            num += score_map[outcome.casefold()] * weight
            den += weight

        if outcome == "FAILS":
            out.fails += 1
            out.fail_items.append(f"{req.display_id} {req.attr_name}" + (" (M)" if mandatory else ""))
            if mandatory:
                out.mand_fails += 1
                out.mand_fail_items.append(f"{req.display_id} {req.attr_name}")
        elif outcome in ("NOT STATED", "CLARIFY"):
            if mandatory:
                out.mand_ns += 1

        if outcome == "NOT STATED":
            out.not_stated += 1
            out.ns_items.append(f"{req.display_id} {req.attr_name}" + (" (M)" if mandatory else ""))
        elif outcome == "REVIEW":
            out.review += 1
            if mandatory:
                out.mand_review += 1
            review_den += weight
        elif outcome == "EXCEEDS":
            out.exceeds += 1

    out.no_data = (
        scored_req_count > 0
        and stated_req_count == 0
        and (out.not_stated > 0 or (out.review == 0 and den == 0))
    )
    if out.no_data:
        out.score = None
        out.provisional_score = False
    elif den > 0:
        out.score = num / den
    elif out.review > 0 and review_den > 0:
        # C8-01: when every compared row is REVIEW, assign a provisional placeholder
        # score treating REVIEW rows as NOT STATED (0.25 by default) so the product
        # does not outrank real scored products with score=None under Mandatory first.
        out.score = score_map.get("not stated", DEFAULT_SCORES["NOT STATED"])
        out.provisional_score = True
    else:
        out.score = None
    out.status = compute_status(
        library_reviewed=library_reviewed,
        unreviewed=out.unreviewed,
        mand_fails=out.mand_fails,
        review=out.review,
        mand_ns=out.mand_ns,
        fewest_mand_fails=None,
        no_data=out.no_data,
    )
    return out
