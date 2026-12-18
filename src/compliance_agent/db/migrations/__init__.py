"""Ordered registry of SQLite schema migrations."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable

from compliance_agent.db.migrations import (
    m0001_initial,
    m0002_ranking_snapshots,
    m0003_product_target,
    m0004_datasheet_paths,
)


@dataclass(frozen=True)
class Migration:
    """One forward schema step executed inside a single SQLite transaction."""

    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]
    disable_foreign_keys: bool = False


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, name="initial", apply=m0001_initial.apply),
    Migration(version=2, name="ranking_snapshots", apply=m0002_ranking_snapshots.apply),
    Migration(
        version=3,
        name="product_target",
        apply=m0003_product_target.apply,
        disable_foreign_keys=True,
    ),
    Migration(
        version=4,
        name="datasheet_paths",
        apply=m0004_datasheet_paths.apply,
        disable_foreign_keys=True,
    ),
)

LATEST_SCHEMA_VERSION = MIGRATIONS[-1].version
