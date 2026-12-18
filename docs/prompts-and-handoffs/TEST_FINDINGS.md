# Compliance Agent v2 – test findings (pre-Phase 7)

Tested against commit `1cc8d83`. Plan: `docs/prompts-and-handoffs/HANDOFF_Testing.md` section 5.
Severity: **A** = wrong result, data loss or privacy leak · **B** = error or confusing behaviour · **C** = minor · **info** = observation, no fix asked. "Design question" = matches SPEC/v1 but needs the user's decision.
Status: open / fixed / accepted. Findings are for Antigravity as a fix list; `src/` was not changed during testing.

## Environments

| Code | Where | Notes |
|---|---|---|
| CLOUD | Linux, Python 3.13, openpyxl 3.1.5, pypdf 6.17.0 (pinned 6.20.1), LibreOffice | no PyMuPDF, no `openai` (a local exception-class stub was used for the provider tests only) |
| WIN | user's laptop, `.venv` Python 3.14, pinned packages | full suite, Excel, Credential Manager |

## Results by section

### A. Baseline

| Step | Env | Result |
|---|---|---|
| A1 suite | CLOUD | 62 tests: 57 pass, 0 skipped; 5 not run (need PyMuPDF): `test_redact` ×2, `test_projects_services` ×3 |
| A1 suite | WIN | **62/62 pass**, 0 skipped (24 s). Packages match `requirements.txt` |
| A2 `check_publish` | CLOUD | 0 errors / 0 warnings, but 0 private terms loaded (terms come from the data folder + OS user) – not meaningful here |
| A2 `check_publish` | WIN | default: 1 term (OS user), 0 problems – no saved location and no `C:\Compliance Agent Data` on this laptop, so no data-folder names were checked (correct behaviour). `--data-dir <test-data-dir>`: 2 terms, **14 problems, all the placeholder "Tester"** (see A-04) |
| A2 `compileall src` | WIN | no errors |
| A2 `compileall src` | CLOUD | no errors |
| A2 `git status` | WIN | clean except untracked `docs/prompts-and-handoffs/HANDOFF_Testing.md` (and this file) |
| A3 `--help` | CLOUD | all 16 commands OK |
| A4 import all modules | CLOUD | 66/66 import, with and without `openai` installed |
| A5 print/input/sys.exit | CLOUD | only in `ui.ConsoleUI` and `__main__.py` – OK |
| A6 network blocked | CLOUD | 57 runnable tests pass; only socket use is urllib3's import-time IPv6 probe on `::1` (local). The 5 PyMuPDF tests not covered here |
| A6 network blocked | WIN | 62/62 pass; same urllib3 `::1` probe only – no test calls out |

### B. Testing guide, run as written (WIN, live OpenAI `gpt-6-luna`, real datasheets from v1 `inputs\datasheets\smartboard`, fictional Dummy Tenders 1–2)

PowerShell 5.1 in `<test-data-dir>\ps_run`; then the Command Prompt translation (`docs/guides/testing-guide-cmd.md`) in
`<test-data-dir>\cmd_run` with the AI cache copied over. Total AI spend ≈ $0.10.

| Guide step | PowerShell | cmd |
|---|---|---|
| §1 init, models | OK | OK |
| §2 new-category (datasheets only, as written) | does nothing, rc 0 (B-01) | – |
| §2 new-category with a client PDF in incoming\ | OK after preview N then Y; 55 attributes, 23 flagged, $0.004 | OK (from cache) |
| §2 library, export library, --mark-reviewed | OK, 0 formulas | OK |
| §3 specs --dry-run / specs (18 datasheets) | values saved, then crash on "→" (B-05); dry run also prompts to move files (B-13) | OK with `PYTHONIOENCODING=utf-8` and `echo n\|` |
| §3 review, export catalogue | OK (308 pending of 990) | OK |
| §4A redact (N, then Y) | OK; answer-key items all found (B-08, B-09) | OK |
| §4A client | Tender 1 saved, then crash before Tender 2 (B-05); re-run OK | OK |
| §4B typed as written | refused cleanly – IDs don't fit this Library (B-10) | OK with SB-A14 |
| §5 rank (no project named) | picks latest project (B-11); crash on "←" (B-05) | OK |
| §5 rank --order "Score first" | snapshot stale at once (B-12) | – |
| §6 export client-report / compliance | OK, 0 formulas, sheets as documented, no quotes/notes in client report | OK |
| §7 override → stale block → banner → re-rank → report | OK, as documented | OK |
| §8 backup, compare, eval, models --all | OK (eval: clear "no golden files" message) | OK |

### C8. Scoring and ranking (CLOUD, generated data, expectations worked out by hand from SPEC §6)

| Script | Result |
|---|---|
| `c8_rules` – every check type at its boundaries (MIN/MAX equal, RANGE both limits, COVERS same/wider/narrower/one number, YESNO client No, CONTAINS case, MANUAL, text where a number is needed, `1,000`), scores, counts, statuses, both orders, 8 products × 10 requirements | **138/138 pass** |
| `c8_part2` – reference model (D23), overrides kept on the same attribute after Library insert / retire / reorder (review finding 3), no override leaking, staleness for spec Fix, requirement edit, override set/clear, project scoring, reference change; old rank_run rows unchanged; custom Mandatory weight; UNREVIEWED SPECS; LIBRARY NOT REVIEWED; PARTIAL for a single product; `--top` 1/0/-3/11 refused and 2/10 accepted; unknown `--models` and bad `--order` refused; 17 products (no 10 cap); ties by model name case-insensitive; typed duplicate / non-number / RANGE without upper / bad ID refused | **52/54 pass**; the 2 misses are explained: (1) `results.requirement_id` became NULL for a removed requirement – the designed `ON DELETE SET NULL`, all displayed snapshot values unchanged; (2) BEST AVAILABLE expectation was wrong in my test because of C8-01 |
| `c8_order_stale` | reproduces B-12 |

### C10. Real-data parity (WIN, v1 masters + latest client copy of each of the 5 projects, fresh folder `<test-data-dir>\parity_1`)

- `import-legacy` (CLI, answered y): Smartboard master 95 attributes, 18 products, 1710 specs, 4 projects / 107 requirements;
  VC master 47 attributes, 3 products, 141 specs, 1 project / 24 requirements. Summary shown before writing; ticks
  taken from each copy's `project.json`. "0 CHECK" on every project is correct (no `CHECK:` text in the copies).
- Compared v2 `rank` with v1's full ranking CSV written seconds after each copy was saved (4 projects; "Smartboard for
  XYZ Corp." was never ranked in v1).

| Project (v1 copy) | Products in both | Score (4 dp) | Status | Mandatory FAILS | Order |
|---|---|---|---|---|---|
| Tester Project | 16 | all equal | all equal | all equal | equal; v2 has 2 extra products (VendorA, VendorB) added to the master after the copy |
| Dummy Tender 1 ("Sample Project 1") | 13 | all equal | all equal | all equal | equal; VendorA extra in v2 |
| Dummy Tender 2 ("Sample Project 2") | 17 | all equal | all equal | all equal | equal; VendorA extra in v2, VendorC Board 2 removed from the master since the copy |
| VC ("VC Sample") | 3 | all equal | all equal | all equal | equal |

**Result: parity passes.** Every rank shift is explained by the product set (v2 imports specs from the current master,
v1 ranked the catalogue copied into each client copy); the 3 apparent 0.001 score gaps were rounding in my check
(v1 CSV 0.6825 vs v2 0.682539…). No finding.

### C2. Transactions (CLOUD, short version agreed with the user)

| Check | Result |
|---|---|
| Failure injected after a partial write in `rank` (save_rank_run), `client` (new project's requirements) and `import-legacy` (client-copy requirements) | DB dump byte-identical every time; integrity_check ok |
| Same command run normally afterwards | works |
| `rank --dry-run`, `client --dry-run` | DB unchanged. `specs --dry-run` also left the DB unchanged on WIN (cmd_run: 0 products after it), apart from the file-move prompt (B-13) |
| `import-legacy` of the same master twice | refused with a clear message, DB unchanged |
| `client` with several documents | one transaction per document (a failure on document 2 keeps document 1) – fine |
| Second writer while another connection holds the write lock | **finding C2-01** |

### C9. Exports – privacy and formula injection (CLOUD, short version)

15/15: an internal override note on the **top** product is absent from the client report and present in the internal
sheet; datasheet quotes absent from the client report; values starting with `=`, `+`, `-`, `@` (including a
`=cmd|…` requirement and a model named `=EVIL()`) stored as text – 0 formula cells in client report, compliance,
requirements and catalogue exports; a project name with `: / \ * ? [ ]` and over 31 characters exports cleanly;
LibreOffice headless opens all four. The WIN exports from section B also had 0 formulas and a clean client report.

### C12. Privacy (WIN data folders + repo)

No `sk-` key in any data folder, log or `_transfer` log; `settings.toml` only names the env variable. No client
identifier from either Dummy Tender in logs, cache or exports. OpenAI uploads use the fixed name `document.pdf`
(`llm/providers.py` SENT_NAME); the client file name appears only in local cache metadata (`input`) and cache file
names. Repo: `check_publish` clean (apart from A-04); no Windows username in tracked files.

### Not tested (user decision 30 Nov: test the high-risk parts only)

C1, C3, C4, C5, C6 beyond the two Dummy Tenders, C7 beyond C8's typed checks, C11 wrong key / wrong model / Ollama,
C13 scale. Covered partly by the unit tests and by section B; C5 and C13 are expected to be exercised in Phase 7.

### Retest after fixes (30 Nov, commits 07f8eb9..3792d13)

| Check | Env | Result |
|---|---|---|
| Suite | WIN | 76/76 pass |
| Suite | CLOUD | 70 pass, 6 skipped with reason "pymupdf not installed" (A-01/A-02 fixed) |
| `check_publish --data-dir <test-data-dir>` | WIN | passes; "Tester" no longer flagged (A-04) |
| `rank` with output redirected, no PYTHONIOENCODING | WIN | no crash (B-05) |
| `rank` with no project name, 3 projects | WIN | asks which project (B-11) |
| `specs --dry-run` redirected | WIN | no move prompt (B-13) |
| `rank --order "Score first"` then `export client-report` | WIN + CLOUD | exports; snapshot not stale (B-12) |
| `export client-report` on Dummy Tender 2 | WIN | blocked, lists the 15 open CHECK rows, offers `client --recheck` / `--allow-unchecked` (B-14). The reference-model note still says "B7" because it was stored by the old code (B-15 fixed for new mappings) |
| `new-category` without client spec | WIN | exit 1 (B-01) |
| Second writer while locked | CLOUD | "The database is in use by another window or command – try again.", exit 1 (C2-01) |
| typed --update with a retired attribute | CLOUD | existing row kept; new row refused "attribute … is retired" (C8-03) |
| `client --dry-run` | CLOUD | DB unchanged except the new `runs` row "client (dry-run)" recording its spend – intended (B-06) |
| C8 rules / C9 privacy & injection / C2 rollbacks | CLOUD | 138/138, 15/15, all rollbacks byte-identical |
| C8-01 | CLOUD | all-REVIEW product now scores 0.25 with `*` and a "Provisional score" note (console, CSV, client report, internal sheet); M1 correctly BEST AVAILABLE. **Still ranks #1 under "Mandatory first"** (0 Mandatory FAILS is compared before score) – see C8-01 status |
| C10 parity rerun (fresh folder parity_2) | WIN | identical to the first run; still equal to v1 for every product in both |

## Findings

| ID | Area | What was done | Expected | Actual | Sev | Status |
|---|---|---|---|---|---|---|
| A-01 | tests | Ran the suite without PyMuPDF / without `openai` | Tests that need an optional package skip with a reason | 4 tests error with `ModuleNotFoundError: pymupdf`, 1 fails (`rc_red 1 != 0`); `test_providers_credentials` fails to import (`import openai` at module top) | C | fixed (cfd273a) |
| A-02 | tests | Read `test_projects_services.py` | Typed-project and CLI tests run without redaction dependencies | All 3 tests in the file need PyMuPDF; `test_typed_project_text_source_ticks_and_cli_commands` stops at its `redact` CLI step, so the typed-project code is untested whenever PyMuPDF is missing. Split the redaction part out | C | fixed (cfd273a) |
| A-03 | docs | Compared baseline to `docs/prompts-and-handoffs/HANDOFF.md` | Handoff states the current baseline | Handoff says 57 tests; suite now has 62 | C | fixed (4330eb5) |
| A-04 | check_publish | `tools/check_publish.py --data-dir <test data folder>` where projects have Prepared by = Tester | Agreed placeholder "Tester" is not treated as private | 14 errors (`docs/guides/testing-guide.md`, `tests/test_categories_library.py`, `tests/test_exports.py`, `docs/prompts-and-handoffs/HANDOFF_Testing.md`, `check_publish.py` itself). `FICTIONAL_NAMES` has "Tester Project", but the filter checks *fictional ⊂ term*, so the bare term "Tester" is not exempt. Exit code 1 blocks a commit | B | fixed (fbc6500) |
| B-01 | guide §2 / new-category | Ran guide §2.2 with 5 datasheets and no client PDF (guide says the client PDF is optional) | Library drafted from datasheets | Prints "Put the files in, then run this again", creates nothing, exit 0; next two guide commands fail "Category 'smartboard' was not found". Code requires a client spec (incoming PDF, redacted PDF or --spec-text). Fix the guide (client spec required) and return a non-zero exit when nothing was created | B | fixed (a1542df, 4330eb5) |
| B-02 | init / docs | init | Folders as listed in guide §1 / SPEC §3 | init also creates golden\ and reference\ – not in the guide or SPEC folder list | C | fixed (4330eb5) |
| B-03 | redaction | new-category on Dummy Tender 1, preview inspected | each item listed once | All identifying items boxed, reference model kept (good). The list also has a partial duplicate "Puan [Name] bin" (title rule matched inside "binti") next to the full name – harmless but noisy | C | fixed (93e8491) |
| B-04 | pdf text / console | new-category and library on real datasheets | clean console output | ~13 lines per command of pypdf "fontTools is required to fully parse the encoding of a CFF Type1 font…" warnings (pypdf logger not silenced). Harmless, but buries the real messages; the GUI log will show them too | C | fixed (93e8491) |
| B-05 | console output (Windows) | guide §3 `specs` with output redirected to a file (PowerShell, `> log 2>&1`) | finishes normally | All 18 products saved, then crash in `offer_brand_folders`: `UnicodeEncodeError: 'charmap' codec can't encode character '→'` (cp1252 stdout). Exit 1, brand-folder step skipped. Any redirect/pipe/Tee/scheduled run hits it; other messages use "→", "≥", "…" too. Fix: reconfigure stdout/stderr to UTF-8 (errors="replace") in `__main__`/ConsoleUI | B | fixed (07f8eb9) |
| B-06 | runs / cost | `specs --dry-run` (18 live calls) then `specs` (all 18 from cache) | cached run records 0 cost (C11: "a re-run costs nothing"); real spend recorded | `runs` rows 2–19 (the cache-hit run) carry the original tokens and cost_usd (total ≈ $0.08) as if paid again; the dry run that actually paid is not in `runs` at all. Cost totals are misleading either way | B | fixed (50202eb) |
| B-07 | specs | live run on 18 real datasheets | – | 990 rows: 666 auto, 16 auto_config, **308 pending (31%)**; 5 attributes not stated by any datasheet. Many pending are "wrong attribute?" keyword hits where the quote legitimately mentions both (e.g. "8GB RAM + 128GB storage" flags RAM and storage). For the v1 benchmark, see C10 (same Library) | info | open |
| B-08 | redaction | redact Dummy Tender 2 (names list has the council name) | box covers the name only | Answer-key items all found and requirements untouched, but one box covers "District Council (fictional). Fictional" – the match runs past the full stop into the next word | C | fixed (93e8491) |
| B-09 | redact | `redact --category smartboard` after new-category had already redacted Dummy Tender 1 | already-redacted originals skipped (new-category does skip them) | redact re-processes every PDF in incoming\ and asks again; answering Y would overwrite the existing redacted copy. new-category and redact disagree on "already done" | C | fixed (93e8491) |
| B-05b | console output (Windows) | same as B-05, guide §4A `client` and §5 `rank` | – | `client` mapped Dummy Tender 1 (53 rows, saved), then crashed printing "→" before Dummy Tender 2 and before writing its review CSV. `rank` saved the snapshot, then crashed printing the first result row ("←" top-N mark), exit 1. With output redirected, specs, client and rank all fail. Raise to B with high priority: the GUI won't hit it, but every scripted/logged CLI run does | B | fixed (07f8eb9) |
| B-10 | guide §4B | typed exactly as written | runs | `SB-B01=100:240` refused cleanly ("Value 2 is only used for RANGE and COVERS") because in an AI-drafted Library SB-B01 is "Built-in speaker count", not voltage. Guide should say the IDs are examples, or use IDs that every Library has | C | fixed (4330eb5) |
| B-11 | rank / export, no project name | guide §5–6 commands with two projects in the category | ask, or name the project chosen | Silently uses the most recently updated project (prints "Project: …"). With several projects it is easy to export the wrong one; consider requiring the name when more than one project exists | C | fixed (cd0118a) |
| B-12 | rank --order | `rank "<project>" --order "Score first"` then `export client-report` | export works on the snapshot just made | Refused: "Data changed since the last ranking … (scoring weights, reference product, or rank order changed)". The run's fingerprint is taken before the new order is saved to the project, so a fresh snapshot is stale at once. Reproduced in CLOUD (c8_order_stale). Also: `--order` is sticky – later plain `rank` runs keep "Score first"; the guide presents it as a one-off comparison | B | fixed (bfc2a4c, 4330eb5) |
| B-13 | specs --dry-run | guide §3 `specs --dry-run` on loose datasheets (no brand folders) | dry run changes nothing | Asks "Move them? [y/N]" (brand folders) and waits for input. Code calls `offer_brand_folders(conn=None)` in dry-run: answering Y moves the PDFs on disk but leaves `datasheets.rel_path` in the DB pointing at the old place (when the products were imported earlier). A dry run must not move files | B | fixed (fe52d22) |
| B-14 | client mapping vs rank/export | Dummy Tender 2: SB-A02 mapped to 8 294 400 (pixel count) with "CHECK: confidence Medium"; 13 other CHECK rows open; then `rank` | rank/export say that CHECK rows are still open (or the client report blocks until checked, like the stale gate) | `rank` ranks silently; all 18 products FAIL SB-A02 (Mandatory) because products store 2160. Nothing in rank output, CSV or exports points to the 14 open CHECK rows. v1 has the same gap (rank_cmd/report_cmd ignore CHECK) – design decision for the user | B | fixed (4f9f009) |
| B-15 | client mapping | reference model "BrandX M7530 Pro" not an exact match | message tells the user what to do in v2 | Message says "B7 left empty; if it is the same product, pick it in B7" – B7 is the v1 workbook cell. Reword for v2 (Python API now, GUI later) | C | fixed (cd0118a) |
| B-16 | client mapping quality (AI, info) | Dummy Tender 2 vs `inputs/samples/Dummy Tender 2 - answer key.md` | – | Good: all section-2 rows Mandatory (D44), 2.1 no Value 2, 2.20 → 9, ref model exact-match rule, 2.1 flagged "wording says preferred". Off: 2.2 → 8 294 400 not 2160 (CHECK); 2.8 → 198–264 (±10% applied, CHECK); 2.9 → 500 without CHECK; section 3 "preferred/not mandatory" rows came out Important/Mandatory (3.4 says "wajib"), 3.1 and 3.5 dropped as duplicates of section-2 IDs; sections 5–6 (warranty, accessories "quoted separately") all Mandatory, incl. SB-J02 trolley wheels. Prompt/validation candidates, not code bugs | info | open |
| C8-01 | ranking (design question) | A product whose Mandatory rows are all REVIEW (non-numeric text) next to products with real scores | SPEC: "a missing score sorts last" | Under the default *Mandatory first* it ranks **#1** (0 Mandatory FAILS, score None), and its 0 sets the group's "fewest", so the real best product shows PARTIAL instead of BEST AVAILABLE. REVIEW on a Mandatory row never counts against a product. Identical to v1 `order_key`/`relative_status` – decide whether v2 should differ | B | fixed (2bca748, fd49473) |
| C8-02 | status (design question) | Product FAILS two Important/Optional requirements, no Mandatory issue | – | Status "FULLY COMPLIANT" (D43 only looks at Mandatory). Correct per SPEC and v1, but the client report then calls a product fully compliant while it fails requirements | C | accepted |
| C8-03 | typed --update / retired attribute | Retire an attribute that an existing typed project uses, then `update_typed_project` with the same rows | existing row kept (old projects still work, C3) | Refused: "TT-A02: choose an attribute from the Library". The only way to edit any other requirement of that project is to drop the retired row. Message also doesn't say the attribute was retired | B | fixed (737cf4e) |
| C8-04 | typed priority | typed requirement with blank priority | D41 (Important) or Library default – document which | Takes the Library default priority (Optional in the test). Reasonable, but not documented; D41 "Important" applies to client mapping only | C | fixed (4330eb5) |
| C2-01 | database busy | Held a write lock in one connection, ran `rank` from another process | clear message ("the database is in use by another window/command – try again"), exit 1 | After the 5 s busy_timeout: raw traceback `sqlite3.OperationalError: database is locked` from `BEGIN IMMEDIATE`. In the GUI this will surface as a crash. Catch it in `db.transaction`/CLI and raise `UserError` | B | fixed (a04457a) |

---

## Round 2 – C8-01 fix and Phase 7 GUI (1 Dec 2026, commit `57c8384`)

Plan: `docs/prompts-and-handoffs/HANDOFF_Retest.md` section 4, high-risk checks first. Same severities and status values as above.
Data: copies of round-1 folders (`gui_1` = copy of `ps_run`, `gui_2` = empty folder, `parity_3` = fresh v1 import). The user's own
data folder and `location.toml` were not changed (hash checked before and after). No live AI calls were made.

### A. Baseline

| Step | Env | Result |
|---|---|---|
| Suite | WIN | **119/119 pass** (34 s) |
| Suite | CLOUD | 119 run: 104 pass, 7 skipped with reason (PyMuPDF ×6, openai ×1), **7 errors + 1 failure** – see R2-01, R2-02 |
| `check_publish --data-dir <test-data-dir>` | WIN | OK, nothing private |
| `git status` | WIN | clean except untracked `docs/prompts-and-handoffs/HANDOFF_Retest.md` |
| Import every module | WIN | 95/95 |
| Import every module | CLOUD | 78/95; the 17 failures are all `gui.*` Tk modules (`No module named 'tkinter'`). `gui.model.*` and `gui.runner` import without Tk – as designed |
| print / input / sys.exit in `src/` | CLOUD | only `__main__.py` and `ui.py` – OK |

### B. Fix retest

| Check | Env | Result |
|---|---|---|
| **C8-01** (`c8_p2b` + a Score-first variant) | CLOUD | **Fixed.** All-REVIEW product M4 (25.0%*) ranks **last** under *Mandatory first* and under *Score first* (where its 0.25 beats M2's 0.0); M1 is BEST AVAILABLE in both orders; M4 never BEST AVAILABLE |
| `c8_part2` | CLOUD | 52/54 – the two misses are the known by-design ones (`requirement_id` SET NULL; "score None" written for pre-fix behaviour) |
| `c8_rules` / `c8_order_stale` / `c8_03` | CLOUD | 138/138 / not stale after `--order`/`--top` / retired row kept, new one refused |
| `c2_tx` | CLOUD | 13/14 – the miss is the intended `runs` row from `client --dry-run` (B-06); locked DB → clear message, rc 1 |
| `c9_priv` | CLOUD | 15/15 |
| **C10 parity** (fresh `parity_3`) | WIN | Ranking output for all 5 projects (71 rows: rank, score, status, counts, every cell) **identical** to `parity_2`, which matched v1; spec diff file identical. Parity holds |
| Prompt change `e54be67` (Dummy Tender 2 re-map, live) | – | not run (info only; see "Not tested") |

### C. GUI walkthrough (WIN, computer use, `gui_1` = copy of `ps_run`)

| Screen / check | Result |
|---|---|
| Start screen | opens; categories, 3 projects with stages; open project by double-click |
| Rank – client report gate (open CHECK) | **blocked**, lists the 15 open items, offers Open Review / Re-run AI on CHECK rows / Export anyway / Cancel |
| Rank – override + note | Overrides… form saves EQUIVALENT + note on the top product; `changes` row written; stale banner appears at once with the reason ("overrides changed") and **Rank again** |
| Rank – stale gate | client report dialog adds "latest ranking snapshot is out of date"; *Export anyway* exports |
| Export privacy | client report (3 sheets, 0 formulas) has **no** override note; internal workbook (Ranking, Compliance, Evidence, Changes; 0 formulas) has it |
| Robustness – DB locked | held a write lock from another process for 40 s, clicked Rank: popup "The database is in use by another window or command – try again." with Retry/Cancel; Retry after release ranks normally; no crash (see R2-04 for a leftover CSV) |
| Review – Product specs | OK / Not stated / Fix rows turn yellow, count shown; a batch with one bad Fix value (`abc` for a number) is refused: "Fix these first – nothing was saved" and the DB is unchanged; after correcting, all 3 saved, `changes` rows written, count 308 → 305 |
| Review – Client requirements | form shows the client wording and an example product value; SB-A02 8 294 400 → 2160 and SB-A01 ticked Done saved (CHECK cleared, `changes` rows); 14 → 12 CHECK; reference product set to BrandX M7530 and saved, flag cleared |
| Products | unticking a product saves at once (`project_products`); Rank shows "17 of 18 ticked" and ranks 17 |
| Rank after edits | stale banner lists every reason (specs reviewed, ticks, requirements, reference); Rank again clears it |
| New project – PDF path | preview PDF opens, Yes/No dialog; **No → no redacted copy, no project, no AI run** (only the local preview + findings CSV) |
| First start (`gui --data-dir <empty folder>`) | **fails – G-01** |
| `location.toml` | unchanged after all runs |

### D. Scale – C13 (`tools\benchmark_scale.py`, WIN)

| Step (300 products × 95 attributes) | Time |
|---|---|
| seed | 1.0 s |
| `list_products_with_specs` | 0.55 s |
| `rank_project` (60 requirements) | 1.28 s |
| export client report (top 5) | 0.70 s |
| **export compliance sheet** | **22.7 s** |
| **export catalogue** | **31.3 s** |
| export library | 0.15 s |

GUI exports on `gui_1` (18 products) finished in about a second.

### E. Docs

`docs/prompts-and-handoffs/HANDOFF.md` §4 still says "No GUI code has been written yet"; `docs/guides/testing-guide.md` scope line still says
Phases 0–6, §7 is titled "Before Phase 7 GUI", and the GUI is one table row in §8. `testing-guide-cmd.md` – no change
needed for the CLI (see D-01).

### Not tested in round 2 (left for later)

Settings dialog; Projects delete / redacted-PDF export / Import v1 workbooks; typed new project refusals; New category;
Products add + import with progress and Cancel, dry run; Review – Library (D16 version bump); Re-run AI on CHECK rows;
provisional `*` in the GUI (covered by CLI/C8); Advanced screen; closing the window mid-job; two GUI windows at once;
first start with no `location.toml` (blocked by G-01 anyway); live re-map of Dummy Tender 2 for `e54be67`.

### Round 2 findings

| ID | Area | What was done | Expected | Actual | Sev | Status |
|---|---|---|---|---|---|---|
| G-01 | GUI first start | `python -m compliance_agent gui --data-dir <new empty folder>` (twice) | Data-folder chooser appears | **Nothing appears.** The process keeps running with only a hidden window; no log, no error. Window list shows the dialog exists but is never shown. `choose_first_start_folder` creates a withdrawn `tk.Tk()` root and `FirstStartDialog` calls `self.transient(parent)` – on Windows a transient Toplevel of a withdrawn master stays hidden. The same function runs on a first double-click with no `location.toml`, so a new user can't start the app at all and gets a hidden `python.exe` per attempt. Fix: don't make the dialog transient to the withdrawn root (or show it with `deiconify()`/`lift()`/`focus_force()`), and add a test that the dialog is mapped | B | open – fix first |
| R2-01 | tests | Ran the suite where `tkinter` is missing | GUI screen tests skip with a reason (same rule as A-01) | 7 errors `ModuleNotFoundError: tkinter` (`test_gui_advanced`, `_new_category`, `_new_project`, `_products`, `_projects`, `_rank`, `_review` import-check tests) | C | open |
| R2-02 | tests | Same, on Linux | Path assertions don't depend on the OS | `test_gui_advanced.test_advanced_pure_python_model_helpers` asserts `logs\specs\old_run`; on Linux the message has `logs/specs/old_run`. Compare `Path` objects or build the expected string with `os.sep` | C | open |
| R2-03 | scale (C13) | `tools\benchmark_scale.py` | each step under ~5 s | Internal compliance export 22.7 s and catalogue export 31.3 s at 300 × 95. Real data (≤ 21 products) is fast; worth a look before the catalogue grows (openpyxl styling per cell is the likely cost) | B | open |
| R2-04 | rank on a locked DB | GUI Rank while another process held the write lock | a failed rank leaves nothing behind | Popup and Retry are correct, but the failed attempt left a full ranking CSV (`logs\rank\…\<time>_ranking.csv`) with no `rank_runs` row. Harmless, but "Open full ranking (CSV)"/log browsing can show a ranking that was never saved. Write the CSV after the DB commit, or delete it on failure | C | open |
| G-02 | redaction confirm (GUI) | New project from PDF | GUI wording | Yes/No dialog text ends with the CLI prompt "Write the redacted copy? [y/N]" | C | open |
| G-03 | New project | Choose PDF…, then No at the redaction prompt | nothing staged until the person confirms | Choosing the PDF copies it into `client_docs\<category>\incoming\` at once (log: "copied to …\incoming"). Answering No (or, presumably, Cancel) leaves the original there; it stays on the laptop, so no privacy issue | C | open |
| G-04 | export dialogs | Export client report / internal compliance | same place and naming as the CLI | Save dialog opens in `exports\<category>\` (CLI uses `exports\<category>\<project>\`) and proposes a name without the time stamp, so a second export with the default name asks to overwrite (and would fail while that file is still open – every export auto-opens in Excel; not tried) | C | open |
| G-05 | Review / Rank banners | Dummy Tender 2 (mapped before the B-15 fix) | v2 wording | Reference-model note still says "pick it in B7" in the Rank banner, the export dialog and twice on the Client requirements tab. Stored text from the old code; a re-map or a display-time rewrite would clear it | C | open |
| G-06 | top bar | window on a 1280 × 800 screen | status badges readable | "308 rows to review" badge is cut to "rows to rev" by the project name | C | open |
| G-07 | testing note | computer-use clicks | – | ttk buttons ignore the very short synthetic click from the test tool (press and release in the same instant); a press–short wait–release works. Not an app bug; note for future GUI testing | info | – |
| D-01 | docs | Read `HANDOFF.md`, `testing-guide.md` | describe the GUI | See section E above | C | open |
