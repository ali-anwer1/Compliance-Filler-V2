-- Compliance Agent v2 – SQLite schema v1
-- Requires PRAGMA foreign_keys = ON. All timestamps are ISO 8601 local strings.

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE categories (
    id                       INTEGER PRIMARY KEY,
    slug                     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    label                    TEXT NOT NULL,
    id_prefix                TEXT NOT NULL UNIQUE COLLATE NOCASE,
    library_version          INTEGER NOT NULL DEFAULT 1,
    library_reviewed_version INTEGER,
    created_at               TEXT NOT NULL
);

CREATE TABLE attributes (
    id               INTEGER PRIMARY KEY,
    category_id      INTEGER NOT NULL REFERENCES categories(id),
    attr_id          TEXT NOT NULL COLLATE NOCASE,
    section          TEXT NOT NULL DEFAULT '',
    name             TEXT NOT NULL,
    unit             TEXT NOT NULL DEFAULT '',
    check_type       TEXT NOT NULL CHECK (check_type IN ('MIN','MAX','RANGE','COVERS','YESNO','CONTAINS','MANUAL')),
    default_priority TEXT NOT NULL CHECK (default_priority IN ('Mandatory','Important','Optional')),
    look_for         TEXT NOT NULL DEFAULT '',
    keywords         TEXT NOT NULL DEFAULT '',
    exclude          TEXT NOT NULL DEFAULT '',
    mapping          TEXT NOT NULL DEFAULT '',
    sort_order       INTEGER NOT NULL DEFAULT 0,
    added_in         INTEGER NOT NULL DEFAULT 1,
    retired_in       INTEGER,
    flag             TEXT NOT NULL DEFAULT '',
    suggested_fix    TEXT NOT NULL DEFAULT '',
    fix_state        TEXT NOT NULL DEFAULT '' CHECK (fix_state IN ('','apply','keep')),
    evidence         TEXT NOT NULL DEFAULT '',
    UNIQUE (category_id, attr_id)
);

CREATE TABLE datasheets (
    id          INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    rel_path    TEXT NOT NULL,
    file_name   TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    pages       INTEGER NOT NULL DEFAULT 0,
    blank_pages TEXT NOT NULL DEFAULT '',
    added_at    TEXT NOT NULL,
    UNIQUE (category_id, sha256)
);

CREATE TABLE products (
    id                   INTEGER PRIMARY KEY,
    category_id          INTEGER NOT NULL REFERENCES categories(id),
    model                TEXT NOT NULL COLLATE NOCASE,
    brand                TEXT NOT NULL DEFAULT '',
    configuration        TEXT NOT NULL DEFAULT '',
    notes                TEXT NOT NULL DEFAULT '',
    current_datasheet_id INTEGER REFERENCES datasheets(id),
    created_at           TEXT NOT NULL,
    deleted_at           TEXT
);
-- Allow soft-deleted models to be re-imported with the same name later.
CREATE UNIQUE INDEX idx_products_active_model
    ON products(category_id, model) WHERE deleted_at IS NULL;

CREATE TABLE runs (
    id            INTEGER PRIMARY KEY,
    command       TEXT NOT NULL,
    category_id   INTEGER REFERENCES categories(id),
    target        TEXT NOT NULL DEFAULT '',
    input_sha256  TEXT NOT NULL DEFAULT '',
    profile       TEXT NOT NULL DEFAULT '',
    provider      TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    prompt_hash   TEXT NOT NULL DEFAULT '',
    cache_hit     INTEGER NOT NULL DEFAULT 0 CHECK (cache_hit IN (0, 1)),
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('running','ok','error','cancelled')),
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    web_calls     INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL NOT NULL DEFAULT 0.0,
    log_dir       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE spec_values (
    id            INTEGER PRIMARY KEY,
    product_id    INTEGER NOT NULL REFERENCES products(id),
    attribute_id  INTEGER NOT NULL REFERENCES attributes(id),
    datasheet_id  INTEGER REFERENCES datasheets(id),
    run_id        INTEGER REFERENCES runs(id),
    value_text    TEXT NOT NULL DEFAULT '',
    num           REAL,
    num2          REAL,
    yes_no        INTEGER CHECK (yes_no IN (0, 1)),
    stated        INTEGER NOT NULL DEFAULT 0 CHECK (stated IN (0, 1)),
    source        TEXT NOT NULL DEFAULT '',
    page          INTEGER,
    quote         TEXT NOT NULL DEFAULT '',
    options       TEXT NOT NULL DEFAULT '',
    review        TEXT NOT NULL DEFAULT 'pending' CHECK (review IN ('auto','auto_config','pending','ok')),
    why           TEXT NOT NULL DEFAULT '',
    superseded_by INTEGER REFERENCES spec_values(id),
    created_at    TEXT NOT NULL
);
-- Enforce at most one active spec value per product + attribute while preserving history.
CREATE UNIQUE INDEX idx_spec_values_one_current
    ON spec_values(product_id, attribute_id) WHERE superseded_by IS NULL;

CREATE TABLE projects (
    id                   INTEGER PRIMARY KEY,
    category_id          INTEGER NOT NULL REFERENCES categories(id),
    name                 TEXT NOT NULL COLLATE NOCASE,
    prepared_by          TEXT NOT NULL DEFAULT '',
    source               TEXT NOT NULL CHECK (source IN ('pdf','typed','text')),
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
-- Allow soft-deleted projects to have their name reused.
CREATE UNIQUE INDEX idx_projects_active_name
    ON projects(category_id, name) WHERE deleted_at IS NULL;

CREATE TABLE requirements (
    id             INTEGER PRIMARY KEY,
    project_id     INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    attribute_id   INTEGER REFERENCES attributes(id),
    new_label      TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    value_text     TEXT NOT NULL DEFAULT '',
    num            REAL,
    num2           REAL,
    yes_no         INTEGER CHECK (yes_no IN (0, 1)),
    priority       TEXT NOT NULL DEFAULT 'Important'
                   CHECK (priority IN ('Mandatory','Important','Optional')),
    client_wording TEXT NOT NULL DEFAULT '',
    confidence     TEXT NOT NULL DEFAULT '' CHECK (confidence IN ('','High','Medium','Low')),
    check_note     TEXT NOT NULL DEFAULT '',
    checked_at     TEXT,
    updated_at     TEXT NOT NULL,
    sort_order     INTEGER NOT NULL DEFAULT 0,
    CHECK ((attribute_id IS NOT NULL AND new_label = '')
        OR (attribute_id IS NULL AND new_label <> ''))
);

CREATE TABLE project_products (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    ticked     INTEGER NOT NULL DEFAULT 1 CHECK (ticked IN (0, 1)),
    PRIMARY KEY (project_id, product_id)
);

CREATE TABLE overrides (
    project_id     INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    product_id     INTEGER NOT NULL REFERENCES products(id),
    requirement_id INTEGER NOT NULL REFERENCES requirements(id) ON DELETE CASCADE,
    result         TEXT NOT NULL CHECK (result IN ('EXCEEDS','MEETS','EQUIVALENT','CLARIFY','NOT STATED','FAILS','N/A')),
    note           TEXT NOT NULL DEFAULT '',
    set_at         TEXT NOT NULL,
    PRIMARY KEY (project_id, product_id, requirement_id)
);

CREATE TABLE scoring (
    scope    TEXT NOT NULL CHECK (scope IN ('default','category','project')),
    scope_id INTEGER NOT NULL DEFAULT 0,
    key      TEXT NOT NULL,
    value    REAL NOT NULL,
    PRIMARY KEY (scope, scope_id, key),
    CHECK ((scope = 'default' AND scope_id = 0)
        OR (scope <> 'default' AND scope_id > 0))
);

CREATE TABLE rank_runs (
    id            INTEGER PRIMARY KEY,
    project_id    INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    ran_at        TEXT NOT NULL,
    rank_order    TEXT NOT NULL,
    top_n         INTEGER NOT NULL,
    settings_json TEXT NOT NULL
);

CREATE TABLE rank_rows (
    rank_run_id INTEGER NOT NULL REFERENCES rank_runs(id) ON DELETE CASCADE,
    product_id  INTEGER NOT NULL REFERENCES products(id),
    rank        INTEGER NOT NULL,
    score       REAL,
    status      TEXT NOT NULL,
    mand_fails  INTEGER NOT NULL,
    mand_ns     INTEGER NOT NULL,
    fails       INTEGER NOT NULL,
    not_stated  INTEGER NOT NULL,
    review      INTEGER NOT NULL,
    unreviewed  INTEGER NOT NULL,
    PRIMARY KEY (rank_run_id, product_id)
);

CREATE TABLE results (
    rank_run_id    INTEGER NOT NULL REFERENCES rank_runs(id) ON DELETE CASCADE,
    product_id     INTEGER NOT NULL REFERENCES products(id),
    requirement_id INTEGER NOT NULL REFERENCES requirements(id),
    spec_value_id  INTEGER REFERENCES spec_values(id),
    outcome        TEXT NOT NULL,
    overridden     INTEGER NOT NULL DEFAULT 0 CHECK (overridden IN (0, 1)),
    reason         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (rank_run_id, product_id, requirement_id)
);

CREATE TABLE changes (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL,
    who       TEXT NOT NULL DEFAULT '',
    entity    TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    field     TEXT NOT NULL,
    old       TEXT,
    new       TEXT,
    why       TEXT NOT NULL DEFAULT ''
);

-- Lookup indexes
CREATE INDEX idx_attributes_category  ON attributes(category_id, sort_order);
CREATE INDEX idx_spec_values_product  ON spec_values(product_id);
CREATE INDEX idx_spec_values_attr     ON spec_values(attribute_id);
CREATE INDEX idx_requirements_project ON requirements(project_id, sort_order);
CREATE INDEX idx_rank_runs_project    ON rank_runs(project_id, ran_at);
CREATE INDEX idx_changes_entity       ON changes(entity, entity_id, at);
CREATE INDEX idx_runs_category_target ON runs(category_id, target);

-- Default scoring & priority weights (D36)
INSERT INTO scoring (scope, scope_id, key, value) VALUES
    ('default', 0, 'EXCEEDS',    1.0),
    ('default', 0, 'MEETS',      1.0),
    ('default', 0, 'EQUIVALENT', 0.75),
    ('default', 0, 'CLARIFY',    0.5),
    ('default', 0, 'NOT STATED', 0.25),
    ('default', 0, 'FAILS',      0.0),
    ('default', 0, 'Mandatory',  3.0),
    ('default', 0, 'Important',  2.0),
    ('default', 0, 'Optional',   1.0);
