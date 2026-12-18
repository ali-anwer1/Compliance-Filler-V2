"""Deterministic product compliance status computation (D43).

# ported from legacy rank_cmd.py (status, relative_status)
"""

from __future__ import annotations

from typing import Protocol, Sequence


class _StatusTarget(Protocol):
    mand_fails: int
    unreviewed: int
    review: int
    mand_ns: int
    status: str


def compute_status(
    *,
    library_reviewed: bool,
    unreviewed: int,
    mand_fails: int,
    review: int,
    mand_ns: int,
    fewest_mand_fails: int | None = None,
    no_data: bool = False,
) -> str:
    """Return the Compliance status string for one product (D43)."""
    if not library_reviewed:
        return "LIBRARY NOT REVIEWED"
    if no_data:
        return "NO DATA"
    if unreviewed:
        return f"UNREVIEWED SPECS ({unreviewed})"
    if mand_fails:
        best = fewest_mand_fails is not None and mand_fails == fewest_mand_fails
        return f"{'BEST AVAILABLE' if best else 'PARTIAL'} – MISSES {mand_fails} MANDATORY"
    if review:
        return f"REVIEW {review} ROWS"
    if mand_ns:
        return f"COMPLIANT – {mand_ns} TO CONFIRM"
    return "FULLY COMPLIANT"


def apply_relative_statuses(
    rows: Sequence[_StatusTarget],
    *,
    library_reviewed: bool,
) -> None:
    """Update each product's ``status`` relative to the compared group."""
    # C8-01 / BB-01: products with unresolved Mandatory REVIEW rows, provisional-only scores,
    # or NO DATA have not cleared real checks, so exclude them from setting fewest_mand_fails.
    eligible = [
        r
        for r in rows
        if getattr(r, "mand_review", 0) == 0
        and not getattr(r, "provisional_score", False)
        and not getattr(r, "no_data", False)
    ]
    fewest = min(r.mand_fails for r in eligible) if len(rows) > 1 and eligible else None
    for row in rows:
        row.status = compute_status(
            library_reviewed=library_reviewed,
            unreviewed=row.unreviewed,
            mand_fails=row.mand_fails,
            review=row.review,
            mand_ns=row.mand_ns,
            fewest_mand_fails=fewest,
            no_data=bool(getattr(row, "no_data", False)),
        )
