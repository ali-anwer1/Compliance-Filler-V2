# Handoff – Compliance Agent v2: test everything before the GUI

Written 30 Nov 2026, from the chat of 28–30 Nov (v1 review → v2 design → Antigravity build). The next chat tests
every v2 feature **before Phase 7 (GUI) starts**.

## Opening message for a new chat

> Continuing Compliance Agent v2. The v2 repository (`<v2-repo>`) is connected. Read `docs\prompts-and-handoffs\HANDOFF_Testing.md`
> there first, then `AGENTS.md`, `docs\prompts-and-handoffs\SPEC.md`, `docs\prompts-and-handoffs\HANDOFF.md` and `docs\guides\testing-guide.md`. Phases 0–6 are built
> (everything except the GUI). Your job: test every feature – the testing guide plus the extra tests in section 5
> of the handoff – and record findings. Don't change `src\` unless I say so. Start with section 5.A (baseline), then
> tell me the plan for the rest.

---

## 1. What happened in the earlier chat

- **v1** (`<v1-repo>`, the "Compliance Agent" window, Excel-based) was reviewed for
  architecture and workbooks. The findings are in the project at `<v1-repo>/REVIEW_2026-11-29.md`:
  - the workbook is the store, the calculation engine and the report at once (16,726 formulas per master);
  - pass/fail logic lives twice (formulas and `rank_cmd.py`);
  - cell positions are spread over 6 modules;
  - overrides are keyed by row number;
  - there are no migrations;
  - code and data share one folder.
- **Decided:** rebuild as **v2** with SQLite as the only store, Python as the only scoring engine and Excel as an
  export. Tkinter stays. NoSQL was rejected: the data is relational, and every NoSQL option needs a server or
  gives up transactions. For transparency, every result gets a plain-words reason, every value keeps its quote,
  source and page, and each rank run is a snapshot.
- **Antigravity builds v2.** The brief is in the project (`compliance-agent-v2/AGENTS.md`, `SPEC.md`) and in the
  folder.
  - `reference\legacy\` = a scrubbed snapshot of v1 (110 files, made 29 Nov with v1's publish allow-list and privacy
    check), plus `reference\docs\REVIEW_2026-11-29.md`.
  - Antigravity has no access to the original v1 folder and doesn't need it. It works with generated test data only
    (no real data; Antigravity runs on Google's cloud model).
- **v1 folder scrubbed (29 Nov):**
  - the Windows username became `<user>` (about 130 text files);
  - the full name was removed from Excel "Last modified by" (77 workbooks) and from 40 backup docs (now `<name>`);
  - the Prepared by name became **Tester** (`state.json`, `project.json`, client copies' B6, old tests);
  - 6 `__pycache__` folders were deleted.

  File dates were kept, so v1 doesn't see the masters as changed. `.venv` was left as it is. The project's copy of
  `compliance-filler/HANDOFF_Current.md` still contains the Windows username in its paths (not cleaned yet).
- v1 is frozen. Don't change it. It stays the oracle for parity checks.

## 2. Where things are

| What | Where |
|---|---|
| v2 repo (git, branch `main`) | `<v2-repo>` |
| v2 rules / design | `AGENTS.md`, `docs\prompts-and-handoffs\SPEC.md` (root + docs) |
| Antigravity's own handoff | `docs\prompts-and-handoffs\HANDOFF.md` (state, settled decisions, package map) |
| Antigravity's testing guide | `docs\guides\testing-guide.md` (sections 0–8, CLI walkthrough) |
| v1 reference (read-only) | `reference\legacy\` (gitignored) |
| v2 data folder (default) | `C:\Compliance Agent Data` (outside Documents to avoid OneDrive locking the WAL files). For tests: `$env:COMPLIANCE_AGENT_DATA_DIR = "<test-data-dir>"` |
| v1 data (for parity) | `<v1-repo>\masters\` (category masters), `<v1-repo>\outputs\clients\` (5 projects) |

## 3. State on 30 Nov 2026

- **35 commits**, last `1cc8d83` (30 Nov 06:18), clean tree when checked.
- **Built:** Phase 0 (skeleton, schema, migrations, backup, `check_publish`), 1 (categories, Library, review gate),
  2 (providers, cache, spec validation, `specs`, review), 3 (redaction, client mapping, typed projects), 4 (scoring,
  overrides by ID, rank snapshots, schema v2), 5 (exports), 6 (`import-legacy`).
- **Not built:** Phase 7 GUI, Phase 8 docs/release.
- **CLI commands:** `init`, `backup`, `new-category`, `library`, `specs`, `review` (list only), `eval`, `compare`,
  `models`, `redact`, `client`, `typed`, `rank`, `export <client-report|compliance|requirements|library|catalogue>`,
  `import-legacy`, `test`.
- **Not in the CLI (GUI-only later):** spec review decisions (OK / Fix / Not stated), CHECK fixes, product ticks,
  overrides. They are reachable from Python (`services.review`, `services.projects.apply_project_check_fixes`,
  `services.rank.set_project_override`), which is how to test them now.
- Antigravity's last reported baseline (Phase 5): 57 tests passing, `check_publish` 0 errors. The test files now hold
  62 `test_` functions, so re-establish the baseline (5.A).
- Settled by Antigravity with the user (see `docs\prompts-and-handoffs\HANDOFF.md` section 2):
  - stdlib `unittest`, no pytest;
  - Library edited in the GUI only, with a read-only Excel export;
  - `rank` writes DB + CSV, and exporting is separate;
  - the client report blocks on a stale snapshot (`--allow-stale`), the compliance sheet warns;
  - `NEW-01..NEW-50` in the schema;
  - overrides and results keyed by `target_key` (`req:<id>` / `attr:<id>`);
  - `pyproject` requires Python ≥ 3.11.

## 4. Where tests can run

| Place | Can do | Can't do |
|---|---|---|
| User's Windows venv (Python 3.14) | everything: live AI, Credential Manager, PyMuPDF redaction, Excel | – (the user runs it and shares output) |
| Claude's cloud workspace | unit tests, mock CLI runs, generated PDFs, openpyxl, LibreOffice recalc / open check | PyMuPDF (no PyPI), live AI, Windows-only parts |
| Laptop Linux shell (`device_bash`) | reads/writes the connected folders, git, grep | **Python 3.10 can't run v2** (needs ≥ 3.11) |

- To test in the cloud: tar the repo in `device_bash` (exclude `.venv`, `.git`, `reference\legacy\.venv`), stage it,
  untar, and add `src` to `PYTHONPATH`. The redaction tests will skip or fail without PyMuPDF. Report that as
  "not run here", not as a pass.
- Check md5 after every file written to the laptop. One commit once silently didn't land, and a re-commit from the
  same staged path kept old content.
- Deleting in a connected folder needs `device_request_delete_permission` each session.

## 5. Test plan

Record every result in `docs\prompts-and-handoffs\TEST_FINDINGS.md` in the v2 folder (ask before creating it), with: ID, area, what was
done, expected, actual, severity (A = wrong result, data loss or privacy leak; B = error or confusing behaviour;
C = minor). The findings go to Antigravity as a fix list. Don't fix `src\` here unless the user says so.

### A. Baseline (first)
1. `python -m compliance_agent test`: count, failures, skips (and why each skip).
2. `tools\check_publish.py` → 0 / 0. `git status` clean. `python -m compileall src` gives no errors.
3. Every command's `--help` works.
4. Import every module under `src\compliance_agent` (catches dead imports).
5. Grep `src\` for `print(`, `input(`, `sys.exit` outside `__main__.py` / `ConsoleUI` (AGENTS rule).
6. Run the suite with network blocked (patch `socket.socket` to raise). Proves no test calls out.

### B. Antigravity's testing guide (sections 0–8)
Run it exactly as written, copy-paste, on Windows (the user) or with mock replies (cloud). Every command that fails
as written is a finding (doc or code).

### C. Additional tests – so nothing fails unnoticed
Run `PRAGMA integrity_check` and `PRAGMA foreign_key_check` after every scenario below.

**C1 Data folder, migrations, backup**
- `init` twice (idempotent); a path with spaces and non-ASCII; a read-only target (clear error).
- Migrations: an empty DB → latest; a v1-schema DB with data → v2 (data kept, `schema_version` = 2); opening a DB with
  a *newer* version than the code refuses clearly.
- `backup` while another connection is open; the backup opens and passes integrity_check; the daily backup happens
  once a day only.

**C2 Transactions and failure handling**
- `specs` on 5 PDFs where reply 3 is missing or invalid: what's kept is the decision to check. Expected: nothing
  half-written, a clear message, and a re-run finishes from the cache.
- Exception injected mid-`client`, mid-`rank`, mid-`import-legacy` → DB byte-identical (compare a dump before and
  after).
- Two processes writing at once (e.g. `specs` + `rank`) → a "database busy" message, no corruption.
- `--dry-run` on `specs`, `client`, `rank`, `new-category` → DB dump unchanged.

**C3 Library**
- `new-category` (mock): IDs unique, prefix used, default priority never Mandatory (D26).
- Changing name, unit, check or look-for bumps `library_version` and clears reviewed. Changing keywords, exclude
  or mapping does not (D16).
- Retired attribute: old projects still rank and export. New ID after a retirement is never reused.
- 200+ attributes (no v1 150 cap); `--apply` / keep flags (D28, D60).

**C4 specs import – edge cases** (mock replies + generated PDFs)
- Not stated; "No" only when the text says absent; invented value (quote not in PDF) → pending; wrong-attribute
  quote caught by keywords.
- Duplicate IDs; `10,000`; negative numbers; `100–240 V` COVERS; `3840 × 2160` → 2160; `2 × 20 W`; comma lists.
- Best configuration: SKUs vs per-attribute options (D12) → review `auto_config`.
- Cut-off / incomplete reply not cached; corrupt cache file quarantined; blank or scanned page warned.
- File names with spaces, brackets, `&`, Malay or Chinese characters, 150+ characters.
- The same PDF twice (dedupe by hash); same model with a new datasheet → old values superseded, history kept, the
  latest rank run becomes stale.
- `--only`, `--move-processed`, brand subfolders.

**C5 Review decisions (Python API)**
- OK / Fix value / Not stated.
- A batch with one bad item → nothing saved, error lists all items.
- `changes` rows written (who, when, old, new). The UNREVIEWED SPECS count and status update.

**C6 Redaction (Windows only – PyMuPDF)**
- Kept: "Aras kebisingan tidak melebihi 50 dB", "Tingkat perlindungan sekurang-kurangnya IP67", "Boleh digunakan di
  dalam bangunan dan luar bangunan, suhu 0-45°C".
- Removed: addresses with postcode/state, emails, phones, IC numbers, `[redact] names`; images and metadata.
- Answering N writes nothing. The re-read refuses if anything found is still there. A file name containing a name
  warns.
- The provider payload's file name is `document.pdf` (spy on the mock provider).

**C7 Client mapping and typed projects**
- Wording not in the PDF → CHECK. No priority stated → Important (D41). "Minimum Technical Requirement" heading →
  Mandatory (D44). "Not necessary" items left out.
- NEW items past 20; reference model exact match only, with a close match noted (D23).
- Re-mapping replaces requirements in one transaction.
- Typed: bad ID, non-number for MIN, RANGE without an upper limit, duplicate attribute, `--update` keeps overrides
  that still apply.

**C8 Scoring and ranking** (the core – be thorough)
- Hand-worked cases for every check type at the boundaries:
  - MIN / MAX equal; RANGE at both limits;
  - COVERS same / wider / narrower / one number;
  - YESNO for client No vs reference No;
  - CONTAINS case;
  - MANUAL → REVIEW;
  - text where a number is expected → REVIEW.
- Score: NOT STATED 0.25; N/A, REVIEW and `—` excluded; weights 3/2/1; custom project weights.
- A product with every result REVIEW (no score) sorts last; ties broken by NOT STATED, then model.
- Statuses: each status in D43 reached once, including BEST AVAILABLE (2+ products) vs PARTIAL (1 product), LIBRARY
  NOT REVIEWED, UNREVIEWED SPECS (n).
- Mandatory first vs Score first; 12+ products (no 10-slot limit); `--models` subset; `--top` outside 2–10 refused.
- **Regression for review finding 3:** set overrides, then insert, retire or reorder Library rows → overrides stay on
  the same attribute.
- Staleness: a spec superseded, requirement edited, override changed or scoring changed → "rank again". The old
  `rank_run` rows are unchanged after every edit.
- Parity: the three fixtures pass. Also run v1 `rank_cmd` and v2 `rank` on the same generated project and compare
  every result.

**C9 Exports**
- Every workbook: zero formulas; opens in openpyxl and in LibreOffice headless (no repair); the user opens each in
  Excel once with no repair prompt.
- A quote starting with `=`, `+`, `-` or `@` is stored as text (formula injection).
- Client report privacy: scan every cell for any quote text, reviewer notes, "Internal", Library keywords or file
  names → none.
- Project names with `\ / : * ? [ ]` and 31+ characters (sheet/file names). 40+ products; 150+ requirements.
- Workbook open in Excel (`~$` lock) → clear message. `--out` to a missing folder.

**C10 Legacy import**
- Generated v1 master + client copies: confirm N writes nothing; then Y; counts match; override row → ID mapping
  correct; E1 = Yes → reviewed.
- **v1 copy vs v2 parity (user, on Windows):** import v1 masters and sample client copies into `<test-data-dir>`. For every
  project compare v2 `rank` with v1's Ranking sheet: same order, scores (to 3 decimals), statuses, Mandatory misses.
  Explain every difference before calling it a bug. v1 has a known Summary tie quirk.
- `--into-existing`; importing the same master twice is refused or merged clearly.

**C11 Live AI (user runs; a few cents)**
- `specs` with OpenAI on 2 datasheets; `client` on the dummy tender (redacted); `--profile local` with Ollama.
- A wrong key stops at once with a clear message; a wrong model id the same. The cost and tokens are in `runs`.
- A re-run costs nothing (cache hit).

**C12 Privacy and publishing**
- `check_publish` passes. Grep the repo for Windows user-folder paths, emails and `sk-` keys. The data folder is outside the repo.
- Logs, CSVs and `settings.toml` never contain the API key. The client PDF original never leaves the laptop.

**C13 Scale**
- Synthetic 300 products × 95 attributes, 20 projects: time `rank`, each `export`, the `catalogue` export, DB
  size. Note anything over ~5 s. (The GUI will call these.)

### D. Gate to start Phase 7 (GUI)
- All A findings fixed and re-tested; B findings fixed or accepted by the user; the suite green; `check_publish` clean.
- Real-data parity (C10) done, with every difference explained.
- `docs\guides\testing-guide.md` updated for any fixes. Then Antigravity gets the Phase 7 prompt.

## 6. Working rules carried over
- User preferences: short replies, no preamble, push back on weak reasoning, say when unsure. Ask before long
  outputs or large code. Never use the words "honest" or "this explains everything".
- No personal names, client names or local user paths in anything that goes into the repo.
- Real client originals never leave the laptop. Only redacted copies go to OpenAI (D9). Antigravity gets no real data.
- v1 decisions D1–D62 (`reference\legacy\docs\dev-notes\HANDOFF_Current.md`) still hold unless SPEC changes them.
