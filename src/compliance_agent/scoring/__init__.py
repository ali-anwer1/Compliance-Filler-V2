"""Deterministic Python compliance scoring, status, ordering, and reasons."""

from compliance_agent.scoring.order import (
    MANDATORY_FIRST,
    ORDER_TEXT,
    SCORE_FIRST,
    rank_scored_products,
    sort_key,
)
from compliance_agent.scoring.reasons import build_reason
from compliance_agent.scoring.rules import (
    ALLOWED_OVERRIDES,
    DEFAULT_SCORES,
    DEFAULT_WEIGHTS,
    evaluate_raw_rule,
    excel_value,
    parse_covers_span,
    value_to_text,
)
from compliance_agent.scoring.score import (
    CellEvaluation,
    EvalOverride,
    EvalProduct,
    EvalRequirement,
    EvalSpec,
    ScoredProduct,
    build_effective_requirements,
    score_product,
    spec_input_map,
)
from compliance_agent.scoring.status import apply_relative_statuses, compute_status

__all__ = [
    "ALLOWED_OVERRIDES",
    "CellEvaluation",
    "DEFAULT_SCORES",
    "DEFAULT_WEIGHTS",
    "EvalOverride",
    "EvalProduct",
    "EvalRequirement",
    "EvalSpec",
    "MANDATORY_FIRST",
    "ORDER_TEXT",
    "SCORE_FIRST",
    "ScoredProduct",
    "apply_relative_statuses",
    "build_effective_requirements",
    "build_reason",
    "compute_status",
    "evaluate_raw_rule",
    "excel_value",
    "parse_covers_span",
    "rank_scored_products",
    "score_product",
    "sort_key",
    "spec_input_map",
    "value_to_text",
]
