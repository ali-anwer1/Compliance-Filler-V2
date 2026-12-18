"""Migration 0003: add ``products.status`` and allow ``projects.source = 'product'``."""

from __future__ import annotations

import sqlite3

from compliance_agent.db.migrations.m0001_initial import execute_sql_script

_MIGRATION_SQL = """
ALTER TABLE products
    ADD COLUMN status TEXT NOT NULL DEFAULT 'stocked'
    CHECK (status IN ('stocked','reference_only'));

CREATE TABLE projects_v3 (
    id                   INTEGER PRIMARY KEY,
    category_id          INTEGER NOT NULL REFERENCES categories(id),
    name                 TEXT NOT NULL COLLATE NOCASE,
    prepared_by          TEXT NOT NULL DEFAULT '',
    source               TEXT NOT NULL CHECK (source IN ('pdf','typed','text','product')),
    document_name        TEXT NOT NULL DEFAULT '',
    redacted_rel_path    TEXT NOT NULL DEFAULT '',
    received             TEXT NOT NULL DEFAULT '',
    reference_product_id INTEGER REFERENCES products(id),
    reference_note       TEXT NOT NULL DEFAULT '',
    library_version      INTEGER NOT NULL DEFAULT 1,
    rank_order           TEXT NOT NULL DEFAULT 'Mandatory first'
                         CHECK (rank_order IN ('Mandatory first','Score first')),
    top_n                INTEGER NOT NULL DEFAULT 5 CHECK (top_n BETWEEN 2 AND 10),
    stage                TEXT NOT NULL DEFAULT 'mapped'
                         CHECK (stage IN ('mapped','checked','ranked','reported')),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    deleted_at           TEXT
);

INSERT INTO projects_v3 (
    id, category_id, name, prepared_by, source, document_name, redacted_rel_path,
    received, reference_product_id, reference_note, library_version,
    rank_order, top_n, stage, created_at, updated_at, deleted_at
)
SELECT
    id, category_id, name, prepared_by, source, document_name, redacted_rel_path,
    received, reference_product_id, reference_note, library_version,
    rank_order, top_n, stage, created_at, updated_at, deleted_at
FROM projects;

DROP TABLE projects;
ALTER TABLE projects_v3 RENAME TO projects;

CREATE UNIQUE INDEX idx_projects_active_name
    ON projects(category_id, name) WHERE deleted_at IS NULL;
"""


def apply(conn: sqlite3.Connection) -> None:
    """Add ``products.status`` and rebuild ``projects`` to allow ``source = 'product'``."""
    execute_sql_script(conn, _MIGRATION_SQL)
