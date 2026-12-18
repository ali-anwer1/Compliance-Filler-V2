# Compliance Agent v2 – specification

Status: agreed direction (29 Nov 2026). Sections marked **(decide)** need the user's answer before that phase.
v1 = `reference/legacy/`. "Dn" = decision n in `reference/legacy/docs/dev-notes/HANDOFF_Current.md`.

## 1. Why v2

v1 keeps products, the Library, client requirements, scoring formulas, prompts and reports in Excel workbooks
(13,000+ formulas per master). `reference/docs/REVIEW_2026-11-29.md` lists what that costs:
- the scoring rules exist twice (formulas and `rank_cmd.py`);
- cell positions act as the data model, spread over 6 modules;
- overrides are keyed by row number;
- there are no migrations;
- every project copies the whole catalogue (~430 KB per project, for a 10–15 KB report);
- workarounds are needed for openpyxl dropping dropdowns.

v2 keeps v1's behaviour and its rules, and changes where data lives and who computes results.

| | v1 | v2 |
|---|---|---|
| Store | master workbook per category + client copy per project | one SQLite file per user (`compliance.db`) |
| Scoring | Excel formulas, mirrored in Python | Python only (`scoring/`) |
| Excel | working file | export only (values + reasons), never read back, except by the legacy importer |
| Prompts | Prompts sheet in each master | versioned text files in the package |
| History | whole-file copies in `masters\history\` | `changes` table (field-level, who/when/old/new) |
| Project state | inferred from folders, file names, mtimes, `project.json` | `projects` row with a stage |
| Limits | 150 attributes, 200 requirements, 10 product slots | none in the data model |

## 2. Repository layout

```
compliance-agent/                    ← git repo (this folder)
  AGENTS.md
  README.md                          ← user guide (port v1 README for the window)
  pyproject.toml                     ← metadata + `compliance-agent` entry point; no new dependencies
  requirements.txt                   ← exact versions (as v1)
  Compliance Agent.pyw               ← starts the GUI with pythonw
  docs/  SPEC.md, how-it-works.md, limitations.md, developers.md, commands.md, CHANGELOG.md
  src/compliance_agent/
    __main__.py                      ← `python -m compliance_agent <command>` (CLI)
    ui.py                            ← port of v1 ui.py (contextvars, UserError)
    config.py, paths.py              ← settings + data folder
    db/  connect.py, schema_v1.sql, migrations/0001_initial.py …, repo_*.py (one per area)
    domain.py                        ← dataclasses: Attribute, Product, SpecValue, Requirement, Result, RankRow …
    llm/  providers.py, cache.py, schemas.py, prompts/*.txt, prompts.py
    pdf/  text.py (pypdf/PyMuPDF text, blank pages)
    validate/  numbers.py, quotes.py, keywords.py, specs.py, client.py, library_checks.py
    redact/  redact.py
    scoring/  rules.py, score.py, status.py, order.py, reasons.py
    services/  categories.py, library.py, import_specs.py, review.py, projects.py, map_client.py, rank.py,
               evaluate.py, compare.py, cleanup.py
    export/  compliance_xlsx.py, client_report.py, library_xlsx.py, requirements_xlsx.py, xlsx_style.py
    legacy/  import_workbook.py      ← v1 master / client copy → database
    gui/  main.py, runner.py, widgets.py, model/…, screens/…
    templates/  export_style.xlsx (optional look for exports)
  tests/  helpers.py, mock/, test_*.py (named by feature)
  tools/  make_shortcut.ps1, make_icon.py, check_publish.py (port of v1 sync_repo --check as a pre-commit check)
  reference/                         ← read-only, not shipped (gitignored, or a separate folder – (decide))
```

## 3. Data folder

- Default: `%USERPROFILE%\Documents\Compliance Agent Data\`. Changeable in Settings. The path is stored in
  `%APPDATA%\Compliance Agent\location.toml`, the only file outside the data folder.
- Contents:
  ```
  compliance.db                  database (schema version in table meta)
  settings.toml                  this user's settings (profiles, redact names, folders) – port of v1 config.toml,
                                 minus [categories] (now in the database)
  datasheets\<category>\<Brand>\*.pdf
  client_docs\<category>\incoming\*.pdf   originals (never leave the laptop)
  client_docs\<category>\*.pdf            redacted copies
  exports\<category>\<project>\…          exported Excel files
  golden\<category>\*.csv                 hand-checked golden answers for `eval`
  reference\<category>\                   optional reference checklists checked by `new-category`
  cache\<provider>\<task>\*.json          AI replies (key = PDF hash + prompt hash + model)
  logs\<command>\<YYYY-MM>\<run tag>\     review CSVs, prompt examples
  backups\compliance_<time>.db           SQLite backup API copy before migrations and daily on first start
  bin\                                    deleted items (v1 outputs\_deleted)
  ```
- `python -m compliance_agent init` creates it. The GUI does it on first start, asking where to put it.

## 4. Database

SQLite, `PRAGMA foreign_keys = ON`, `journal_mode = WAL`. All times ISO 8601 local. Text compared case-insensitively
where v1 did (`COLLATE NOCASE`). Below is the intended shape. Refine it in phase 0 and show the user the final DDL.

```sql
meta(key TEXT PRIMARY KEY, value TEXT)                 -- schema_version, created_at

categories(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, label TEXT, id_prefix TEXT,   -- e.g. smartboard / Smartboard / SB
           library_version INTEGER NOT NULL DEFAULT 1,
           library_reviewed_version INTEGER,           -- = library_version when a person marked it reviewed (D22)
           created_at TEXT)

attributes(id INTEGER PRIMARY KEY, category_id REFERENCES categories,
           attr_id TEXT,                               -- 'SB-A01', never reused or renumbered
           section TEXT, name TEXT, unit TEXT,
           check_type TEXT CHECK (check_type IN ('MIN','MAX','RANGE','COVERS','YESNO','CONTAINS','MANUAL')),
           default_priority TEXT CHECK (default_priority IN ('Mandatory','Important','Optional')),
           look_for TEXT,                              -- sent to the AI
           keywords TEXT, exclude TEXT, mapping TEXT,  -- review checks only, NEVER sent to the AI (D16)
           sort_order INTEGER,
           added_in INTEGER, retired_in INTEGER,       -- library versions; retired rows stay for old projects
           flag TEXT, suggested_fix TEXT, fix_state TEXT CHECK (fix_state IN ('','apply','keep')),  -- D28, D60
           evidence TEXT,
           UNIQUE (category_id, attr_id))

datasheets(id INTEGER PRIMARY KEY, category_id, rel_path TEXT, file_name TEXT, sha256 TEXT, pages INTEGER,
           blank_pages TEXT, added_at TEXT, UNIQUE (category_id, sha256))

products(id INTEGER PRIMARY KEY, category_id, model TEXT, brand TEXT, configuration TEXT, notes TEXT,
         current_datasheet_id REFERENCES datasheets, deleted_at TEXT,
         UNIQUE (category_id, model))

runs(id INTEGER PRIMARY KEY, command TEXT, profile TEXT, provider TEXT, model TEXT, prompt_hash TEXT,
     started_at TEXT, finished_at TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, log_dir TEXT)

spec_values(id INTEGER PRIMARY KEY, product_id, attribute_id, datasheet_id, run_id,
            value_text TEXT,                           -- as stored for display (v1 Value cell)
            num REAL, num2 REAL,                       -- MIN/MAX/RANGE: num; COVERS: num..num2 (replaces "100 to 240", D30)
            yes_no INTEGER,                            -- YESNO: 1/0
            stated INTEGER,                            -- 0 = Not stated
            source TEXT, page INTEGER, quote TEXT, options TEXT,
            review TEXT CHECK (review IN ('auto','auto_config','pending','ok')),   -- D40
            why TEXT,                                  -- reasons it is pending (D46)
            superseded_by INTEGER REFERENCES spec_values, created_at TEXT)
-- one current value per product+attribute:
CREATE UNIQUE INDEX one_current ON spec_values(product_id, attribute_id) WHERE superseded_by IS NULL;

projects(id INTEGER PRIMARY KEY, category_id, name TEXT, prepared_by TEXT,
         source TEXT CHECK (source IN ('pdf','typed')), document_name TEXT, redacted_rel_path TEXT,
         received TEXT, reference_product_id REFERENCES products, reference_note TEXT,   -- D23
         library_version INTEGER,                      -- Library version the requirements were mapped against
         rank_order TEXT DEFAULT 'Mandatory first', top_n INTEGER DEFAULT 5,          -- D39, D52
         stage TEXT,                                   -- mapped / checked / ranked / reported
         created_at TEXT, updated_at TEXT, deleted_at TEXT,
         UNIQUE (category_id, name))

requirements(id INTEGER PRIMARY KEY, project_id, attribute_id REFERENCES attributes,   -- NULL for a NEW item
             new_label TEXT,                           -- v1 NEW-01…NEW-20 (no cap in v2)
             value_text TEXT, num REAL, num2 REAL, yes_no INTEGER,
             priority TEXT, client_wording TEXT, confidence TEXT,
             check_note TEXT,                          -- v1 "CHECK: …" note; '' when fine or checked
             checked_at TEXT, sort_order INTEGER)

project_products(project_id, product_id, ticked INTEGER DEFAULT 1, PRIMARY KEY (project_id, product_id))  -- D62

overrides(project_id, product_id, requirement_id, result TEXT, note TEXT, set_at TEXT,
          PRIMARY KEY (project_id, product_id, requirement_id))      -- by ID, never by row (review finding 3)

scoring(scope TEXT, scope_id INTEGER, key TEXT, value REAL,          -- scope 'default' / 'category' / 'project'
        PRIMARY KEY (scope, scope_id, key))                          -- result scores + priority weights

rank_runs(id INTEGER PRIMARY KEY, project_id, ran_at TEXT, rank_order TEXT, top_n INTEGER, settings_json TEXT)
rank_rows(rank_run_id, product_id, rank INTEGER, score REAL, status TEXT, mand_fails INTEGER, mand_ns INTEGER,
          fails INTEGER, not_stated INTEGER, review INTEGER, unreviewed INTEGER, PRIMARY KEY (rank_run_id, product_id))
results(rank_run_id, product_id, requirement_id, spec_value_id,      -- the exact value used (snapshot)
        outcome TEXT, overridden INTEGER, reason TEXT,               -- reason in plain words
        PRIMARY KEY (rank_run_id, product_id, requirement_id))

changes(id INTEGER PRIMARY KEY, at TEXT, who TEXT, entity TEXT, entity_id INTEGER, field TEXT,
        old TEXT, new TEXT, why TEXT)                                -- every human edit and every apply
```

**Snapshots:** a project shows its latest `rank_run`. If any `spec_value` it used has since been superseded, or a
requirement/override changed after `ran_at`, the screen says "data changed since this ranking – rank again". Old
results are never recomputed silently. This replaces v1's `refresh_copy` (D61).

**Library versions:** any change to a row the AI sees (name, unit, check, look_for, a new row) bumps
`categories.library_version` and clears `library_reviewed_version` (D22 gate). Changing keywords, exclude or mapping
doesn't bump it, because they aren't in the prompt (D16).

## 5. Behaviour to port from v1 (exactly)

| Area | v1 source | Notes |
|---|---|---|
| PDF text, blank-page warning | `app/extract.py` | review finding 8 |
| Providers, retries, fatal key/model errors, Ollama `num_ctx`, compact output for local models | `app/providers.py`, `common.py` (Caller, cache) | cache never stores cut-off replies; corrupt file quarantined |
| Prompts | `app/prompts.py` + the template's Prompts sheet (columns A and G constant lines), QUOTE_RULES, COMPACT_RULES, CLIENT_OUTPUT, the library prompt | move the text into `llm/prompts/*.txt`; keep the schemas; the prompt hash goes in the cache key |
| Spec validation | `app/validate.py` `validate()`, `normalise_number`, `quote_reasons`, `review_reasons`, `keyword_reasons`, `not_stated_hint`, `_explained_hints`, best-configuration (D12), duplicate IDs | D11, D12, D31, D32, D45 |
| Client validation | `validate_client`, `match_product` (exact only, D23), `priority_flags`, `uncovered_lines`, `lowest_listed_option` | D41 default Important; D44 "Minimum Technical Requirement" heading → Mandatory; "not necessary" items left out |
| Verifier (`--verify`, off by default) | `app/verify.py` | D17 |
| Redaction | `app/redact.py` | patterns, Malay address rule (review finding 2), names list, local-only LLM, preview + Yes, re-read refusal, images/metadata removed |
| New category | `app/category_cmd.py` | one AI call drafts the Library; the script assigns IDs; draft checks only flag (D26) |
| Library checks and fixes | `app/library_cmd.py` | flags, mechanical suggested fixes, `--suggest-keywords` kept only if found in a datasheet (D28), Keep (D60) |
| Typed requirements | `app/project.py` `requirement_value`, `typed_wording`, `check_typed_rows` | D57, D59; blank priority uses the Library attribute's `default_priority` (D41 Important applies to client-document mapping) |
| Review decisions | `app/apply.py` | all-or-nothing (D51), now one transaction; `changes` rows replace history copies |
| Scoring and status | `app/rank_cmd.py` `result`, `status`, `relative_status`, `order_key`, `ClientCopy.score/requirement_rows` | see 6 |
| Client report | `app/report_cmd.py` | values only, nothing internal (D48) |
| eval / compare / replies / models | `evaluate.py`, `specs_cmd.cmd_compare`, `replies.py`, `models_cmd.py` | eval against hand-checked golden CSVs (D20) |
| API key | `app/credentials.py` | Windows Credential Manager via ctypes (D56) |
| GUI | `app/gui/` | same screens, workflow and conventions (yellow = unsaved, ✎ editable, double-click form, runner thread) |

## 6. Scoring (Python only)

Port v1 `rank_cmd.py` semantics, with typed values instead of Excel text emulation:

- **Result per requirement** (`scoring/rules.py`). Requirement value missing → `—` (not scored). Product value not
  stated → `NOT STATED`. Then:
  - **MIN:** product > req → EXCEEDS, = → MEETS, < → FAILS.
  - **MAX:** the reverse of MIN.
  - **RANGE:** req ≤ product ≤ req2 → MEETS, else FAILS.
  - **COVERS:** product lo ≤ req and product hi ≥ (req2 or req). Same limits → MEETS, wider → EXCEEDS, else FAILS.
  - **YESNO:** same → MEETS. Required Yes, product No → FAILS. Required No (client), product Yes → FAILS. Required
    No (from the reference model), product Yes → EXCEEDS.
  - **CONTAINS:** case-insensitive substring → MEETS, else REVIEW.
  - **MANUAL and NEW items:** REVIEW.
  - Any non-numeric value where a number is needed → REVIEW.
- **Reference model** (D23): when a project has one, a requirement without a client value takes the reference
  product's value (source = Reference), except MANUAL.
- **Override** (by requirement ID) replaces the result. Allowed: EXCEEDS, MEETS, EQUIVALENT, CLARIFY, NOT STATED,
  FAILS, N/A.
- **Scores** (defaults, editable per project): EXCEEDS 1, MEETS 1, EQUIVALENT 0.75, CLARIFY 0.5, NOT STATED 0.25 (D36),
  FAILS 0. N/A, REVIEW and `—` are not scored. **Weights:** Mandatory 3, Important 2, Optional 1.
  Score = Σ(score × weight) ÷ Σ(weight).
- **Counts:** `mand_fails` = FAILS on Mandatory; `mand_ns` = NOT STATED or CLARIFY on Mandatory (review finding 27);
  `fails`, `not_stated`, `review`; `unreviewed` = the product's current spec values with review not ok/auto*.
- **Status** (D43, first that applies): LIBRARY NOT REVIEWED · UNREVIEWED SPECS (n) · BEST AVAILABLE – MISSES n
  MANDATORY (2+ products compared and n = the fewest) / PARTIAL – MISSES n MANDATORY · REVIEW n ROWS · COMPLIANT – n TO
  CONFIRM · FULLY COMPLIANT.
- **Order** (D39, D52): *Mandatory first* = (mand_fails, −score, not_stated, model); *Score first* = (−score,
  mand_fails, not_stated, model). A missing score sorts last.
- **Reason text** (`scoring/reasons.py`) for every result, in plain words, e.g. "Screen size 75 inch ≥ required 75 →
  MEETS", "Not stated in the datasheet", "Override by reviewer: EQUIVALENT – <note>".
- All products ticked in the project are ranked (no 10-slot limit). `top_n` (2–10) only decides what the client
  report shows.

## 7. Exports (Excel, generated with openpyxl, values only)

- **Client report** (as v1 D48): Summary, Compliance (top N), How it was evaluated. Add the reason column and the
  scores/weights used. No quotes, notes or internal sheets.
- **Internal compliance sheet:** requirements × ranked products (results + values + reasons), Ranking sheet (all
  products, Mandatory failed items, Not stated items), Evidence sheet (value, quote, source, page per product ×
  attribute), Changes sheet for this project, and a run stamp (rank run id, library version, date).
- **Library export / import for review in Excel** (decide): v1 let people check the Library in Excel. Option: export
  the Library to .xlsx, and accept an edited file back with a diff preview, applied as one transaction.
- **Requirements export** (D59) and the **full catalogue dump**.
- Exports are never read back by the program (except the Library round trip, if chosen).
- (decide) Optional formula export for sales who want live formulas, later. Not in the first release.

## 8. Legacy importer

`python -m compliance_agent import-legacy <master.xlsx> [<client copy.xlsx> …]` reads v1 files with openpyxl
(`data_only=False`, values only):
- Library rows A–N;
- Products and Product Specs, including review state, Why and Quote;
- Client Input A9:G208 plus B2–B7 and D7;
- Compliance row-3 picks and the override cells (mapped row → attribute ID through Compliance column A);
- Settings B5–B10, B18–B20 and B33.

It shows a summary and writes nothing until the user answers Yes. Build it against workbooks that the tests generate
from `reference/legacy/masters/template/Compliance_Master_Template.xlsx`. The user runs it on real masters
themselves.

## 9. Parity tests

v1 is the oracle. On generated data (test PDFs + mock replies in `tests/mock/`):
- the same datasheet reply gives the same value, review state and reasons in v1 `validate()` and v2;
- the same client reply gives the same requirement rows and CHECK notes;
- the same project gives the same result per requirement, score, status and rank as v1 `rank_cmd`.

Produce the v1 side by running v1's functions from a temporary copy of `reference/legacy/` (never in place), and
save its output as fixtures in `tests/fixtures/legacy/`. Differences are listed for the user. Never "fix" them
silently.

## 10. CLI

`python -m compliance_agent <command>`: `init`, `new-category`, `library [--apply] [--suggest-keywords]`, `specs`,
`review` (list pending), `redact`, `client`, `typed`, `rank`, `export`, `eval`, `compare`, `models`,
`import-legacy`, `backup`, `test`. Same options as v1 where they exist (`--profile`, `--model`, `--dry-run`,
`--verify`, `--web`, `--only`, `--top`). Commands are plain functions with named parameters returning dataclasses.
The CLI and the GUI both call them through `services/`.

## 11. Build phases (one at a time, each approved by the user)

| Phase | Builds | Done when |
|---|---|---|
| 0 Skeleton | repo, `pyproject.toml`, package, `ui.py`, config + data folder + `init`, DB connect + migrations runner + `schema_v1`, backup, test runner, `check_publish` | `init` makes a data folder and an empty DB; migration from 0 → 1 tested; tests pass |
| 1 Categories & Library | create category, Library CRUD, versions, review gate, library checks + fixes, new-category (mock AI) | v1 library tests ported and passing |
| 2 Catalogue | providers, cache, prompts, PDF text, spec validation, `specs` import, review decisions, delete/re-import with supersede | parity tests for spec validation pass |
| 3 Projects | redact, client mapping, typed requirements, CHECK fixes, reference model | parity tests for client mapping pass |
| 4 Ranking | scoring, status, order, reasons, overrides by ID, rank runs, snapshot warning | parity tests for ranking pass |
| 5 Exports | client report, internal sheet, library/requirements exports | files open in LibreOffice/openpyxl without errors; content tests |
| 6 Legacy import | importer + summary + Yes | round trip on a generated v1 master and client copy |
| 7 GUI | port screens: Projects, New project, New category, Products, Review (3 tabs), Rank, Advanced, Settings | screen logic tests without Tk; the user checks each screen |
| 8 Docs & release | README, how-it-works, limitations, developers, setup; shortcut; publish check | user's first-time test |

Rough sizes are unknown until phase 0. Give an estimate per phase in its plan.

## 12. Open questions for the user

1. Library review in Excel (export + re-import) or in the GUI only? (section 7)
2. `reference/` inside the repo folder (gitignored) or beside it? (section 2)
3. pytest, or the standard library's unittest? (AGENTS.md: ask before adding packages)
4. The data folder's default location (section 3).
