# Compliance Agent v2 – Handoff

Use this file to continue work on Compliance Agent v2 in a fresh chat without re-discovering Phases 0–7 and the Round 1–2 testing fixes.

---

## 1. Current State (2 Dec 2026)

- **Branch & commits:** `main` (Phases 0–8 complete, including Round 1 & 2 fixes and "Project from a product" Steps 1–3).
- **Completed phases:**
  - **Phase 0 (Skeleton):** git repo, Python 3.14 `.venv` (`src/` registered via `.venv\Lib\site-packages\compliance_agent.pth`), `pyproject.toml`, `requirements.txt`, `ui.py`, `paths.py`, `config.py`, `db/` (`schema_v1.sql`, transaction-safe migrations, WAL-safe `conn.backup()` + daily backups, `UserError` on locked/busy SQLite), `init` / `backup` / `test` CLI, `tools/check_publish.py`.
  - **Phase 1 (Categories & Library):** `domain.py`, `repo_categories.py`, `repo_library.py`, `repo_changes.py`, `pdf/text.py` (with `pypdf` logger quieted to `ERROR`), `validate/keywords.py`, `validate/quotes.py`, `validate/library_checks.py`, `llm/prompts/{library,keywords}.txt`, `llm/cache.py`, `services/categories.py` (`new-category`), `services/library.py` (`library` checks/apply/suggest-keywords/review-gate).
  - **Phase 2 (Catalogue):** `llm/credentials.py`, `llm/providers.py` (`OpenAIResponsesProvider`, `OllamaProvider`, `MockProvider`), `llm/prompts/{specs,verify_specs,verify_client}.txt`, `llm/verify.py`, `validate/numbers.py`, `validate/specs.py`, `db/repo_products.py`, `db/repo_specs.py`, `services/{import_specs,review,cleanup,replies,evaluate,compare,models}.py`, CLI `specs`/`review`/`eval`/`compare`/`models`, and v1 parity fixture `tests/fixtures/legacy/spec_validation.json`.
  - **Phase 3 (Projects, `3fcd897`..`c1871b7`):** `redact/redact.py` + `services/redact.py` (patterns, Malay address rules, `[redact] names`/`keep`, local-only `--llm`, `*_PREVIEW.pdf` + `y/N`, re-read check, metadata/image removal, `redaction_mark()`, batch skip of already-redacted PDFs unless named/`--all`), `new-category` auto-redaction of `incoming/*.pdf`, `llm/prompts/client.txt` + `client_schema()` (`NEW-01..NEW-50`) + `Verifier.check_client()`, `validate/client.py`, `db/repo_projects.py`, `db/repo_requirements.py`, `services/map_client.py` (including `--recheck`), `services/projects.py` (`stage_client_pdf`, `create_typed_project`, `update_typed_project`, `apply_project_check_fixes`, `set_project_reference_product`, `export_redacted_pdf` + `redaction_record`, `unmapped_documents`), `cleanup.delete_project()` to `bin/`, CLI `redact`/`client`/`typed`, and v1 parity fixture `tests/fixtures/legacy/client_validation.json`.
  - **Phase 4 (Ranking, `7302137`..`6b355d8`):** schema migration `0002` (`m0002_ranking_snapshots.py` — `LATEST_SCHEMA_VERSION = 2`), `scoring/{rules,reasons,status,order,score}.py`, `db/repo_ranking.py` (layered `scoring` weights, ID-keyed `overrides` for both client requirements and Reference attributes, immutable `rank_runs`/`rank_rows`/`results` snapshots, deterministic staleness detection), `services/rank.py` (`rank_project`, `set_project_override`, `clear_project_override`, `set_project_scoring`, `get_latest_ranking`), CLI `rank`, and v1 parity fixture `tests/fixtures/legacy/ranking.json`.
  - **Phase 5 (Exports, `6ada2b5`..`548ff1e`):** `export/{xlsx_style,client_report,compliance_xlsx,requirements_xlsx,library_xlsx}.py`, `services/export.py`, CLI `export <client-report|compliance|requirements|library|catalogue>`, `WorkbookLocked` lock-file check, literal string safety for `=`-prefixed quotes, D48 privacy (no quotes, internal sheets, or internal override notes in client report), stale-snapshot & open-CHECK gates (`--allow-stale`, `--allow-unchecked` for client report; warning banners for compliance sheet), and `docs/guides/testing-guide.md`.
  - **Phase 6 (`import-legacy`) & Round 1 Testing Fixes (`1cc8d83`..`fd49473`):** `legacy/import_workbook.py`, CLI `import-legacy`, real-data parity verification (`docs/prompts-and-handoffs/TEST_FINDINGS.md`), UTF-8 console reconfiguration (`__main__.py`), accurate `runs` spend/cache-hit logging (`db.record_run`), `client --recheck`, open `CHECK:` gates, all-`REVIEW` provisional `*` score (`0.25`, always sorted after real-score products in both orders, excluded from `BEST AVAILABLE`), retired-attribute preservation in `typed --update`, and multi-project name requirement in `rank`/`export`.
  - **Phase 7 (Desktop GUI, Steps 7.0–7.8, `..57c8384`):** Tkinter + ttk desktop application (`Compliance Agent.pyw`, `gui/{main,runner,widgets,dialogs,typed_table}.py`, `gui/model/*`, `gui/screens/*`) plus `tools/benchmark_scale.py` (300×95 C13 scale benchmark). Covers first-start `location.toml` chooser, top-bar category/AI profile picker & per-task model overrides, Settings & Windows Credential Manager API key dialogs, Projects & v1 import, New category, Project & requirements (PDF redaction preview + Yes/No or inline `TypedTable`), Products (filters, per-project ticks, datasheet import/progress/Cancel, catalogue export), Review (Product specs, Client requirements + `--recheck`, Library), Rank (`Why?`, `Overrides…`, `Scoring weights…`, stale/open-`CHECK:` banners & export gates), and Advanced (compare models, saved replies, golden eval, SQLite AI spend, backup, old-log cleanup, test runner).
  - **Round 2 Fixes & Product Target:** `G-01`..`G-06`, `R2-01`, `R2-02`, `R2-04`, `D-01`, schema migration `0003` (`m0003_product_target.py`, `LATEST_SCHEMA_VERSION = 3`), `products.status`, `project-from-product`, `product-status`, `specs --reference-only`, pinned rank baseline & pending-target client-report gate, and GUI "From a product" flow.
  - **Phase 8 (Docs & Release):** `tools/{make_icon.py,make_shortcut.ps1,setup.ps1}`, `src/compliance_agent/gui/icon.ico`, Help menu updates in `gui/main.py`, concise user & developer guides (`README.md`, `docs/{setup,how-it-works,limitations,commands,developers}.md`), and `tests/test_release_tools.py`.
- **Verification baseline:**
  - `.\.venv\Scripts\python.exe -m compliance_agent test` → **146+ tests pass** (0 failures, 0 errors, including all unit, parity, release-tool, and GUI model/Tk visibility tests; optional `pymupdf`/`openai`/`tkinter` tests skip cleanly with a reason when absent).
  - `.\.venv\Scripts\python.exe tools\check_publish.py` → **OK – nothing private found** (**0 errors, 0 warnings**).

---

## 2. Settled User Decisions & Key Implementation Details

1. **SPEC Section 12 answers:**
   - **Library review:** GUI-only for editing + read-only Excel export (Phase 5).
   - **`reference/` & `FIRST_PROMPT.md`:** both stay inside this folder and gitignored (`.gitignore`); user will copy the clean repo into a separate publishing folder later.
   - **Test runner:** Python stdlib `unittest` (`.\.venv\Scripts\python.exe -m compliance_agent test`). Do not add `pytest`.
   - **Default data folder:** `C:\Compliance Agent Data` (directly on local disk, outside `Documents` and `%USERPROFILE%` to avoid OneDrive sync locks on SQLite WAL files).
2. **Phase 3 & 4 settled details:**
   - **Re-mapping an already-mapped client document:** `client` skips already-mapped documents by default; when named explicitly or with `--all`, it replaces requirements in place inside one transaction and records a history summary in `changes` + `ui.say`.
   - **`NEW-xx` limits:** `client_schema()` uses `NEW-01..NEW-50` for strict JSON schema enums, while `validate_client()` and SQLite allow any `NEW-01`+ with no 200-row cap.
   - **CLI `typed` syntax:** `python -m compliance_agent typed --category <slug> "<name>"` with `--from-json <file>` or repeatable `--req "ID=VALUE[:VALUE2][:PRIORITY]"`, plus `--prepared-by` and `--update`.
   - **Schema v2 (`m0002_ranking_snapshots.py`):** `overrides` and `results` use `target_key` (`'req:<id>'` or `'attr:<id>'`) so Reference-model-only attributes (D23) can be snapshotted and overridden by ID, and `results.requirement_id` uses `ON DELETE SET NULL` + snapshot metadata columns (`display_id`, `attr_name`, `check_type`, `unit`, `req_source`, `req_value_text`, `req_num`, `req_num2`, `req_priority`, `spec_value_text`) so editing/re-mapping requirements never breaks old rank runs.
   - **`unreviewed` count:** counts only existing active `spec_values` rows with `review = 'pending'` (matches v1 `rank_cmd.py` and SPEC).
   - **Phase 5 & Testing-fix choices:** `rank` stays DB + CSV only (no auto-export); `--order` and `--top` save onto `projects` before snapshotting (`--dry-run` for one-off checks); `export client-report` blocks on stale snapshots (`--allow-stale`) or open `CHECK:` rows (`--allow-unchecked`, while `client --recheck` re-maps only open `CHECK:` rows and keeps human confirmation mandatory); `export compliance` warns with yellow banners; all-`REVIEW` products get a provisional `*` score (`0.25`), always rank after real-score products in both orders (`Mandatory first` and `Score first`), and `mand_review > 0` or `provisional_score` excludes a product from `BEST AVAILABLE`; `"FULLY COMPLIANT"` wording kept per C8-02.
   - **Typed project rules:** existing retired attributes stay unchanged on `typed --update` (C8-03); blank priority uses the Library attribute's `default_priority` (C8-04).
   - **Multi-project CLI guard:** when a category has 2+ active projects, `rank` and `export` require the project name (B-11).
3. **Other conventions already in `src/`:**
   - **Library review gate (D22):** `Category.is_reviewed` checks `library_reviewed_version == library_version`.
   - **Soft-delete uniqueness:** `products` and `projects` use partial unique indexes (`WHERE deleted_at IS NULL`) with `COLLATE NOCASE`.
   - **Review enum:** `spec_values.review` uses `'auto' | 'auto_config' | 'pending' | 'ok'`; `validate.specs.legacy_review_label()` maps to v1 labels (`Auto`, `Auto (config)`, `Pending`, `OK`).

---

## 3. Existing Package Map (`Compliance Agent.pyw` & `src/compliance_agent/`)

- Entry points: `Compliance Agent.pyw` (no-console Windows launcher), `src/compliance_agent/__main__.py` (`gui` + CLI commands)
- Core: `__init__.py`, `ui.py`, `paths.py`, `config.py`, `domain.py`
- Database: `db/__init__.py`, `db/connect.py`, `db/schema_v1.sql`, `db/migrations/{__init__,m0001_initial,m0002_ranking_snapshots,m0003_product_target}.py`, `db/repo_{categories,library,changes,products,specs,projects,requirements,ranking}.py`
- LLM & credentials: `llm/{credentials,providers,cache,prompts,schemas,verify}.py`, `llm/prompts/{library,keywords,specs,client,verify_specs,verify_client}.txt`
- PDF, redaction & validation: `pdf/text.py`, `redact/redact.py`, `validate/{keywords,quotes,numbers,specs,client,library_checks}.py`
- Scoring: `scoring/{__init__,rules,reasons,status,order,score}.py`
- Exports: `export/{__init__,xlsx_style,client_report,compliance_xlsx,requirements_xlsx,library_xlsx}.py`
- Legacy importer: `legacy/import_workbook.py`
- Services: `services/{init_cmd,categories,library,import_specs,review,cleanup,replies,evaluate,compare,models,redact,map_client,projects,rank,export}.py`
- Desktop GUI:
  - Shell & helpers: `gui/{__init__,main,runner,widgets,dialogs,typed_table}.py`
  - Pure-Python view models (zero `tkinter` imports): `gui/model/{__init__,common,ai,settings,projects,new_project,products,review,rank}.py`
  - Screens: `gui/screens/{__init__,start,new_category,new_project,requirements,products,review,review_specs,review_client,review_library,rank,advanced,settings,placeholder}.py`
- Docs: `README.md`, `docs/guides/{setup,how-it-works,limitations,commands,developers,testing-guide,testing-guide-cmd}.md, docs/prompts-and-handoffs/{SPEC,HANDOFF,HANDOFF_Testing,TEST_FINDINGS}.md`
- Tools & tests: `tools/{setup.ps1,make_shortcut.ps1,make_icon.py,check_publish.py,benchmark_scale.py}`, `tests/{helpers,test_*}.py`, `tests/fixtures/legacy/{spec_validation,client_validation,ranking}.json`

---

## 4. Phase 7 Desktop GUI Summary & Remaining Follow-Ups

Phase 7 (Steps 7.0–7.8) is complete on `main`:

- **Architecture:** `gui/screens/*` and `gui/main.py` read and write strictly through `compliance_agent.services.*` (zero `sqlite3`/`db` imports). Long operations run on a background worker thread via `gui/runner.py` (`Runner` + `TkUI` queue bridge) with cooperative Cancel, progress bar, and retry prompts on temporary SQLite/Excel locks.
- **First-start & exports:** `FirstStartDialog` (`choose_first_start_folder`) prompts for the external data folder when `location.toml` is missing or `--data-dir` points to an uninitialized folder and writes `location.toml`. GUI Save dialogs use `services.export.default_project_export_path` / `default_category_export_path` so defaults match the CLI (`exports\<category>\<project>\<project>_<kind>_YYYYMMDD-HHMMSS.xlsx` and `exports\<category>\<category>_<kind>_YYYYMMDD-HHMMSS.xlsx`).
- **Testing without Tk:** Pure-Python `src/compliance_agent/gui/model/*.py` and `gui/runner.py` run without a display; Tk module-import and `FirstStartDialog` visibility tests use `@unittest.skipUnless(HAS_TKINTER, "tkinter not installed")` so headless/Linux environments without Tk skip cleanly.
- **Open follow-ups in `docs/prompts-and-handoffs/TEST_FINDINGS.md`:**
  - `R2-03`: 300×95 scale benchmark (`tools/benchmark_scale.py`) takes ~22.7 s for internal compliance export and ~31.3 s for catalogue export due to per-cell openpyxl styling; optimization options reported for user decision.
  - Remaining Round 2 manual GUI checks listed under "Not tested in round 2" and minor items (`G-03`, `G-05`, `G-06`, `B-07`, `B-16`) left open unless requested.

---

## 5. Rules & Verification Commands

- Follow `AGENTS.md`: **one screen at a time** (plan → wait for user approval → build → verify → short report), never edit `reference/`, no live AI calls (`mock` + fakes only), no `print`/`input`/`sys.exit` in `src/` outside `ConsoleUI`/`__main__.py` (GUI uses `TkUI`), small commits, no personal names/emails/paths.
- Keep `docs/guides/testing-guide.md` and `docs/guides/testing-guide-cmd.md` updated whenever CLI commands, options, workflows, or GUI screens change.
- Run after every step:
  ```powershell
  .\.venv\Scripts\python.exe -m compliance_agent test
  .\.venv\Scripts\python.exe tools\check_publish.py
  ```

---

## 6. Opening Prompt for the New Chat

> Continue Compliance Agent v2 in this workspace. Read `AGENTS.md`, `docs/prompts-and-handoffs/SPEC.md`, `docs/prompts-and-handoffs/HANDOFF.md`, and `docs/prompts-and-handoffs/TEST_FINDINGS.md` first (Phases 0–8, Product Target Steps 1–3, and Round 1–2 fixes are complete on `main`). Review the next task with me before editing any code.
