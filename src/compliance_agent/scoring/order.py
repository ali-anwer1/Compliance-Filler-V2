"""Ranking sort orders (D39, D52).

# ported from legacy rank_cmd.py (order_key, MANDATORY_FIRST, SCORE_FIRST)
"""

from __future__ import annotations

from typing import Callable, Protocol, Sequence, TypeVar

from compliance_agent.scoring.status import apply_relative_statuses

MANDATORY_FIRST = "Mandatory first"
SCORE_FIRST = "Score first"

ORDER_TEXT: dict[str, str] = {
    MANDATORY_FIRST: "fewest Mandatory requirements missed first, then the higher score, then fewer values not stated",
    SCORE_FIRST: "the higher score first, then fewest Mandatory requirements missed, then fewer values not stated",
}


class _Rankable(Protocol):
    model: str
    score: float | None
    mand_fails: int
    not_stated: int
    unreviewed: int
    review: int
    mand_ns: int
    status: str
    rank: int


T = TypeVar("T", bound=_Rankable)


def sort_key(order: str) -> Callable[[_Rankable], tuple]:
    """Return the deterministic sort key for ``Mandatory first`` or ``Score first``."""
    def _neg_score(item: _Rankable) -> float:
        return -(item.score if item.score is not None else -1.0)

    def _rank_bucket(item: _Rankable) -> int:
        # BB-01: products with NO DATA always rank after every product that has stated data.
        # C8-01: products with only a provisional REVIEW score rank after real-scored products.
        if getattr(item, "no_data", False):
            return 2
        return 1 if getattr(item, "provisional_score", False) else 0

    if order == SCORE_FIRST:
        return lambda d: (_rank_bucket(d), _neg_score(d), d.mand_fails, d.not_stated, d.model.casefold())
    return lambda d: (_rank_bucket(d), d.mand_fails, _neg_score(d), d.not_stated, d.model.casefold())


def rank_scored_products(
    scored: Sequence[T],
    *,
    order: str,
    library_reviewed: bool,
) -> list[T]:
    """Apply relative statuses, sort products by ``order``, and assign 1-based ``rank``."""
    items = list(scored)
    apply_relative_statuses(items, library_reviewed=library_reviewed)
    items.sort(key=sort_key(order))
    for idx, item in enumerate(items, start=1):
        item.rank = idx
    return items
