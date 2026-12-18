# Compliance Agent v2 – Testing Guide

> **Scope:** Covers **Phases 0–7** (CLI + Desktop GUI + SQLite + Excel exports + v1 `import-legacy` migration). For Command Prompt (`cmd.exe`) CLI equivalents, see `docs/guides/testing-guide-cmd.md`.

Run all commands from the repository root in PowerShell using the virtual environment Python (`.venv`).

---

## 0. Use a Separate Test Folder First

To keep test runs separate from any real data folder, point `COMPLIANCE_AGENT_DATA_DIR` to a temporary test folder for your current PowerShell window (so you don't need `--data-dir` on every command):

```powershell
$env:COMPLIANCE_AGENT_DATA_DIR = "C:\ComplianceAgentDemo"
$PY = ".\.venv\Scripts\python.exe"
```

When you close PowerShell, this environment variable disappears automatically.

---

## 1. Initialize the Test Folder & Check AI Setup

```powershell
& $PY -m compliance_agent init --dir C:\ComplianceAgentDemo --no-save-location
& $PY -m compliance_agent models
```

- `init` creates `C:\ComplianceAgentDemo\` with `compliance.db`, `settings.toml`, and subfolders (`datasheets`, `client_docs`, `exports`, `golden`, `reference`, `cache`, `logs`, `backups`, `bin`).
- **Check `C:\ComplianceAgentDemo\settings.toml`** in Notepad before making live AI calls:
  - Under `[profiles.openai]`, confirm `model` is a valid OpenAI model you want to use (or pass `--model <name>`).
  - Under `[profiles.local]`, confirm `model` matches an installed Ollama model (from `models`) if you want to test locally with `--profile local`.
  - Under `[redact]`, add any client/company names to `names = [...]` if testing PDF redaction.
- **API key (for OpenAI):**
  - If you already saved your key in v1, v2 reads the same Windows Credential Manager entry (`Compliance Agent: OPENAI_API_KEY`) automatically.
  - Otherwise, set it for the current PowerShell session:
    ```powershell
    $env:OPENAI_API_KEY = "sk-..."
    ```
  - Or test locally with Ollama by adding `--profile local` to AI commands (`new-category`, `specs`, `client`).

---

## 2A. Shortcut: Import Existing v1 Workbooks (`import-legacy`)

If you already have working v1 Excel workbooks (a category master and any client copies), you can import them directly into your test SQLite database instead of running `new-category` and `specs` from scratch:

1. Point PowerShell to your test folder and run `init` (Section 0 & 1 above).
2. Import your v1 master and one or more client copies:
   ```powershell
   & $PY -m compliance_agent import-legacy "C:\path\to\Category_Master.xlsx" "C:\path\to\Client_Copy_1.xlsx"
   ```
   It reads the `.xlsx` files **read-only**, prints a full summary (Library rows, Products, Spec rows, Projects, Requirements, Overrides, and any warnings), and asks `[y/N]` before writing anything.
3. To bring in more old client copies for that same category later without re-importing the master:
   ```powershell
   & $PY -m compliance_agent import-legacy "C:\path\to\Category_Master.xlsx" "C:\path\to\Client_Copy_2.xlsx" --into-existing
   ```
4. Once imported, jump straight to **Section 5 (`rank`)** and **Section 6 (`export`)** to verify v2's rankings and Excel exports against your v1 workbooks:
   ```powershell
   & $PY -m compliance_agent rank --category <slug> "<project name>"
   & $PY -m compliance_agent export client-report --category <slug> "<project name>"
   & $PY -m compliance_agent export compliance --category <slug> "<project name>"
   ```

---

## 2. Create a Category & Review Its Library (From Scratch)

1. Put **1 to 5 sample product datasheet PDFs** in:
   `C:\ComplianceAgentDemo\datasheets\smartboard\` *(replace `smartboard` with any category slug)*.
   - **Required client spec:** also put a sample client PDF in `C:\ComplianceAgentDemo\client_docs\smartboard\incoming\` (or `client_docs\smartboard\` if already redacted), or pass `--spec-text <file.txt>`. Without a client spec, `new-category` tells you what is missing and exits non-zero. Unredacted incoming PDFs are redacted locally with a preview and `y/N` confirmation first.
2. Draft the category and Library (1 AI call):
   ```powershell
   & $PY -m compliance_agent new-category smartboard --label "Smartboard" --prefix SB
   ```
3. Run Library checks and export the Library to Excel to inspect every row:
   ```powershell
   & $PY -m compliance_agent library --category smartboard
   & $PY -m compliance_agent export library --category smartboard
   ```
   Open the exported `.xlsx` in `C:\ComplianceAgentDemo\exports\smartboard\` to review the checklist.
4. Mark the Library reviewed (unlocks the D22 review gate so ranking doesn't show `LIBRARY NOT REVIEWED`):
   ```powershell
   & $PY -m compliance_agent library --category smartboard --mark-reviewed
   ```

---

## 3. Import Product Datasheets (`specs`)

1. Put your candidate product datasheet PDFs into `C:\ComplianceAgentDemo\datasheets\smartboard\` (each file name becomes the product model name, e.g. `Model-A.pdf` → `Model-A`).
2. Run a dry run (optional) or import directly (1 AI call per datasheet; replies are cached in `cache\` so re-runs cost nothing):
   ```powershell
   & $PY -m compliance_agent specs --category smartboard --dry-run
   & $PY -m compliance_agent specs --category smartboard
   ```
   Optional flags: `--only "Model-A;Model-B"`, `--verify` (second-pass verification on Auto rows), `--profile local` (Ollama).
3. List pending rows for review and export the full catalogue to Excel:
   ```powershell
   & $PY -m compliance_agent review --category smartboard
   & $PY -m compliance_agent export catalogue --category smartboard
   ```
   Open the catalogue `.xlsx` to inspect `Products`, `Product Specs` (verbatim quotes, pages, review flags), `Specs Matrix`, and `Library`.

---

## 4. Create a Client Project

### Option A — From a Client PDF (local redaction + AI mapping)

1. Copy the original client PDF into:
   `C:\ComplianceAgentDemo\client_docs\smartboard\incoming\`
2. Redact locally first:
   ```powershell
   & $PY -m compliance_agent redact --category smartboard
   ```
   This writes a `*_PREVIEW.pdf` in `incoming\`, lists what was found, and asks `y/N`. Open the preview PDF to verify all client details are blacked out before answering `y`. Answering `y` writes the clean copy into `client_docs\smartboard\`. Batch runs automatically skip PDFs that already have a redacted copy — pass the file name or `--all` to redo one.
3. Map requirements from the redacted PDF:
   ```powershell
   & $PY -m compliance_agent client --category smartboard --prepared-by "Tester"
   ```
   If any mapped rows still show open `CHECK:` flags, pass `--recheck` (with optional `--profile` / `--model`) to re-run mapping for those open `CHECK:` rows only; a person still confirms the final value in Review before client export.

### Option B — Typed Requirements (fast, no AI call)

Pick 3–4 real attribute IDs from your Library export (the IDs below are examples; check which attribute ID in your Library has `Check = RANGE` or `COVERS` before passing `MIN:MAX`):

```powershell
& $PY -m compliance_agent typed --category smartboard "Demo Tender" `
  --req "SB-A01=75:Mandatory" `
  --req "SB-A02=2160:Mandatory" `
  --req "SB-A03=320" `
  --prepared-by "Tester"
```

*(Leaving `:PRIORITY` blank uses the Library attribute's `default_priority`. For `RANGE` or `COVERS` attributes, use `ID=MIN:MAX:PRIORITY`, e.g. `--req "SB-B01=100:240:Mandatory"` using your Library's `RANGE`/`COVERS` ID.)*

Export the project's requirements to Excel anytime:

```powershell
& $PY -m compliance_agent export requirements --category smartboard "Demo Tender"
```

---

## 5. Rank Products (`rank`)

```powershell
& $PY -m compliance_agent rank --category smartboard "Demo Tender" --top 3
```

- When a category has more than one project, you must pass `"<project name>"` (omit it only when there is a single project).
- Prints the ranked table on screen (`Rank`, `Model`, `Score`, `Status`, `M-fail`, `NotSt`, `Review`), warns if any `CHECK:` rows are still open, and saves a snapshot in SQLite plus a CSV in `C:\ComplianceAgentDemo\logs\rank\...`.
- Products where every scorable row is `REVIEW` show a provisional score (`*`, scored as `NOT STATED` = 0.25) with an explanatory note.
- `--order` and `--top` save onto the project so subsequent `rank` calls keep them; pass `--dry-run` for a one-off comparison (`--order "Score first"` vs the default `"Mandatory first"`).

---

## 6. Export & Inspect the Excel Workbooks (`export`)

```powershell
& $PY -m compliance_agent export client-report --category smartboard "Demo Tender"
& $PY -m compliance_agent export compliance --category smartboard "Demo Tender"
```

Open both `.xlsx` files in `C:\ComplianceAgentDemo\exports\smartboard\<project>\` in Excel and verify:

- **Client report (`*_client_report_*.xlsx`)**
  - Blocks if the project still has open `CHECK:` rows or a stale ranking snapshot (pass `--allow-unchecked` or `--allow-stale` only to preview intentionally).
  - Contains 3 tabs only: `Summary`, `Compliance` (top N products), `How it was evaluated`.
  - Every cell is **values-only** (zero Excel formulas).
  - Plain-English `reason` column next to each result, plus `*` notes for any provisional all-`REVIEW` scores.
  - No verbatim datasheet quotes, no internal sheets, and no internal reviewer override notes.
- **Internal compliance workbook (`*_compliance_*.xlsx`)**
  - Contains 4 tabs: `Ranking` (all ranked products + run stamp + banners if stale or if `CHECK:` rows are still open), `Compliance` (full reasons including override notes), `Evidence` (verbatim quotes, sources, pages, review status), and `Changes` (audit trail).

---

## 7. Testing the Desktop GUI (and Optional CLI Override Test)

Launch the desktop window against your test folder (keeps your normal `location.toml` untouched):

```powershell
& $PY -m compliance_agent gui --data-dir C:\ComplianceAgentDemo
```

*(For normal day-to-day use without `--data-dir`, double-click `Compliance Agent.pyw` or run `& $PY -m compliance_agent gui`. On first start—or if `--data-dir` points to a new uninitialized folder—a **Choose Data Folder** dialog opens so you can pick the folder and save `location.toml`.)*

Suggested GUI walkthrough:

1. **Top bar & Settings:** switch categories and AI profiles (`↻` refreshes installed Ollama models), open **Settings → Settings…** / **Set API key…** / **AI model per task…** (redaction helper accepts local Ollama models only).
2. **Projects (Start screen):** double-click a project to open it, export its redacted PDF/sent text, delete a dummy project to `bin/`, or click **Import v1 workbooks…** to bring in legacy Excel files.
3. **New category…:** stage 1–5 datasheets and a client PDF or typed requirements, review the local `*_PREVIEW.pdf` and confirm Yes/No, then inspect the drafted Library.
4. **1 Project & requirements:** create a project from a client PDF (redaction preview + Yes/No confirmation before any AI call) or via the inline **TypedTable** editor, edit typed rows, and export requirements.
5. **2 Products:** filter by brand/model/attribute value or "only fully reviewed", tick/untick products per project, add/import datasheets (with progress bar & Stop), and export the catalogue (defaults to `exports\<category>\<category>_catalogue_<timestamp>.xlsx`).
6. **3 Review / Library:**
   - *Product specs:* review pending rows grouped by reason, open the datasheet, double-click to edit (`OK` / `Fix` / `Not stated`).
   - *Client requirements:* confirm open `CHECK:` rows, set a Reference product, or click **Re-run AI on CHECK rows**.
   - *Library:* review flags and suggested fixes, `Apply`/`Keep`, add/edit/retire attributes, run **Check again**, mark the Library reviewed, and export the Library.
7. **4 Rank:** rank ticked products (`Top N` and `Rank order`), inspect the **Why?** pane and **Copy not-stated list**, add **Overrides…** (with an internal note) and adjust **Scoring weights…** — notice the yellow stale banner and **Rank again** button. Try **Export client report…** while a snapshot is stale or `CHECK:` rows remain open to verify the gate dialog (**Open Review** / **Re-run AI** / **Rank again** / **Export anyway**), and verify both exports default to `exports\<category>\<project>\` with timestamped filenames and that the client report hides quotes and override notes.
8. **Advanced:** compare cached AI replies, switch or delete saved replies, run golden evaluation, inspect SQLite AI spend, write a backup, clean old logs, and run the built-in test suite.

### Optional CLI Alternative for Overrides & Stale-Snapshot Warnings

If you want to test overrides and the stale-snapshot guard from PowerShell without the GUI:

```powershell
# Add an override with an internal note (replace Model-A, project name, and SB-A01 as needed)
& $PY -c "from compliance_agent.services.rank import set_project_override; set_project_override('smartboard', 'Demo Tender', 'Model-A', 'EQUIVALENT', note='Internal supplier note - do not share', attr_id='SB-A01')"

# Client report before re-ranking -> blocks as stale (unless --allow-stale is passed)
& $PY -m compliance_agent export client-report --category smartboard "Demo Tender"

# Internal compliance workbook -> succeeds with a yellow WARNING banner on Ranking
& $PY -m compliance_agent export compliance --category smartboard "Demo Tender"

# Re-rank, then export client-report -> succeeds and hides the internal note
& $PY -m compliance_agent rank --category smartboard "Demo Tender"
& $PY -m compliance_agent export client-report --category smartboard "Demo Tender"
```

---

## 8. Other Useful Commands

| Command | Purpose |
|---|---|
| `gui` | Launch the desktop GUI window (or double-click `Compliance Agent.pyw`); use **Projects** (open/export/delete or **Import v1 workbooks…**), **New category…** (stage PDFs/typed specs + datasheets and draft a Library), **1 Project & requirements** (create from PDF or typed table, edit typed rows, export requirements), **2 Products** (filter by brand/model/attribute/review status, tick products to compare per project, add/import datasheets with optional `--verify`/`--web`/`--dry-run`, export catalogue, or delete to `bin/`), **3 Review / Library** (Product specs grouped by reason with OK/Fix/Not stated + verbatim quotes, Client requirements open `CHECK:` fixes + Reference product + Re-run AI on CHECK rows + export requirements, and Library flags/fixes/Keep/Add/Edit/Retire attributes/Check again/Suggest keywords/Mark reviewed/export), **4 Rank** (rank selected products with Top N & order, inspect Why? breakdown & clipboard Not-stated list, edit per-cell **Overrides…** & **Scoring weights…**, act on stale/open-`CHECK:` banners & export gates, and export internal compliance or values-only client reports), **Advanced** (compare models side by side, switch/delete saved replies, golden accuracy eval, SQLite AI spend table, backup, old-log cleanup, mock-profile toggle, and in-app test runner), and **Settings → Settings…** / **Change data folder…** / **Set API key…** |
| `backup` | Write a WAL-safe SQLite backup to `backups\` |
| `compare <model> --category <slug>` | Compare cached AI replies across profiles/models side by side |
| `eval --category <slug>` | Score cached replies against hand-checked golden CSVs |
| `test` | Run the automated unit & parity test suite (no network/AI calls); also run `python tools/benchmark_scale.py` to check 300×95 performance |
