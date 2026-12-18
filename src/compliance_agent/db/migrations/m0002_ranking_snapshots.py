"""Migration 0002: support Reference-attribute overrides and immutable rank snapshot metadata."""

from __future__ import annotations

import sqlite3

from compliance_agent.db.migrations.m0001_initial import execute_sql_script

_MIGRATION_SQL = """
CREATE TABLE overrides_v2 (
    project_id     INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    product_id     INTEGER NOT NULL REFERENCES products(id),
    target_key     TEXT NOT NULL,
    requirement_id INTEGER REFERENCES requirements(id) ON DELETE CASCADE,
    attribute_id   INTEGER REFERENCES attributes(id),
    result         TEXT NOT NULL CHECK (result IN ('EXCEEDS','MEETS','EQUIVALENT','CLARIFY','NOT STATED','FAILS','N/A')),
    note           TEXT NOT NULL DEFAULT '',
    set_at         TEXT NOT NULL,
    PRIMARY KEY (project_id, product_id, target_key),
    CHECK ((requirement_id IS NOT NULL AND attribute_id IS NULL)
        OR (requirement_id IS NULL AND attribute_id IS NOT NULL))
);

INSERT INTO overrides_v2 (
    project_id, product_id, target_key, requirement_id, attribute_id, result, note, set_at
)
SELECT
    project_id,
    product_id,
    'req:' || requirement_id,
    requirement_id,
    NULL,
    result,
    note,
    set_at
FROM overrides;

DROP TABLE overrides;
ALTER TABLE overrides_v2 RENAME TO overrides;
CREATE INDEX idx_overrides_project ON overrides(project_id, product_id);

CREATE TABLE results_v2 (
    rank_run_id     INTEGER NOT NULL REFERENCES rank_runs(id) ON DELETE CASCADE,
    product_id      INTEGER NOT NULL REFERENCES products(id),
    target_key      TEXT NOT NULL,
    requirement_id  INTEGER REFERENCES requirements(id) ON DELETE SET NULL,
    attribute_id    INTEGER REFERENCES attributes(id),
    display_id      TEXT NOT NULL DEFAULT '',
    attr_name       TEXT NOT NULL DEFAULT '',
    check_type      TEXT NOT NULL DEFAULT '',
    unit            TEXT NOT NULL DEFAULT '',
    req_source      TEXT NOT NULL DEFAULT 'Client' CHECK (req_source IN ('Client','Reference')),
    req_value_text  TEXT NOT NULL DEFAULT '',
    req_num         REAL,
    req_num2        REAL,
    req_priority    TEXT NOT NULL DEFAULT '',
    spec_value_id   INTEGER REFERENCES spec_values(id),
    spec_value_text TEXT NOT NULL DEFAULT '',
    outcome         TEXT NOT NULL,
    overridden      INTEGER NOT NULL DEFAULT 0 CHECK (overridden IN (0, 1)),
    reason          TEXT NOT NULL DEFAULT '',
    sort_order      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (rank_run_id, product_id, target_key)
);

INSERT INTO results_v2 (
    rank_run_id, product_id, target_key, requirement_id, attribute_id,
    display_id, attr_name, check_type, unit, req_source,
    req_value_text, req_num, req_num2, req_priority,
    spec_value_id, spec_value_text, outcome, overridden, reason, sort_order
)
SELECT
    res.rank_run_id,
    res.product_id,
    'req:' || res.requirement_id,
    res.requirement_id,
    req.attribute_id,
    COALESCE(attr.attr_id, req.new_label, ''),
    COALESCE(attr.name, '(Additional requirement)'),
    COALESCE(attr.check_type, 'NEW'),
    COALESCE(attr.unit, ''),
    'Client',
    COALESCE(req.value_text, ''),
    req.num,
    req.num2,
    COALESCE(req.priority, ''),
    res.spec_value_id,
    COALESCE(sv.value_text, ''),
    res.outcome,
    res.overridden,
    res.reason,
    COALESCE(req.sort_order, 0)
FROM results res
LEFT JOIN requirements req ON req.id = res.requirement_id
LEFT JOIN attributes attr ON attr.id = req.attribute_id
LEFT JOIN spec_values sv ON sv.id = res.spec_value_id;

DROP TABLE results;
ALTER TABLE results_v2 RENAME TO results;
CREATE INDEX idx_results_run_product ON results(rank_run_id, product_id, sort_order);
"""


def apply(conn: sqlite3.Connection) -> None:
    """Rebuild ``overrides`` and ``results`` to support Reference fallback and snapshot safety."""
    execute_sql_script(conn, _MIGRATION_SQL)
