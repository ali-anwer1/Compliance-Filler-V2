# Compliance Agent v2 – Testing Guide (Command Prompt version)

The same steps as `docs/guides/testing-guide.md`, written for **Command Prompt (cmd.exe)** instead of PowerShell.
Section numbers match the PowerShell guide. Run everything from the repository root.

Differences from PowerShell, in short:

| PowerShell | Command Prompt |
|---|---|
| `$env:NAME = "value"` | `set NAME=value` (no quotes, no spaces around `=`) |
| `$PY = ".\.venv\Scripts\python.exe"` then `& $PY …` | `set PY=.venv\Scripts\python.exe` then `%PY% …` |
| line continuation with a backtick `` ` `` | line continuation with a caret `^` (nothing may follow it on the line) |
| `"y" \| & $PY …` (answer a y/N prompt) | `echo y\| %PY% …` (no space before `\|`) |
| two answers: `"n","y" \| …` | `(echo n& echo y) \| …` |

Notes:
- `new-category` needs a **client spec** as well as datasheets: a PDF in `client_docs\<category>\incoming\`
  (or `client_docs\<category>\`) or `--spec-text <file.txt>`. Without one it creates the folders and exits non-zero (B-01).
- The attribute IDs in section 4B are examples. Take real IDs from your Library export (B-10).
- CLI stdout/stderr now configure UTF-8 automatically, so redirecting output (`> log.txt 2>&1`) works without setting `PYTHONIOENCODING`.

---

## 0. Use a separate test folder

```bat
set COMPLIANCE_AGENT_DATA_DIR=C:\ComplianceAgentDemo
set PY=.venv\Scripts\python.exe
```

These last until you close the Command Prompt window.

## 1. Initialize the test folder and check the AI setup

```bat
%PY% -m compliance_agent init --dir C:\ComplianceAgentDemo --no-save-location
%PY% -m compliance_agent models
```

`init` creates `compliance.db`, `settings.toml`, and subfolders (`datasheets`, `client_docs`, `exports`, `golden`, `reference`, `cache`, `logs`, `backups`, `bin`). Open `C:\ComplianceAgentDemo\settings.toml` in Notepad (`notepad C:\ComplianceAgentDemo\settings.toml`) and check
the `[profiles.openai]` / `[profiles.local]` models and `[redact] names`, as in the PowerShell guide.

API key for this window only (if it isn't saved in Windows Credential Manager):

```bat
set OPENAI_API_KEY=sk-...
```

## 2A. Shortcut: import v1 workbooks

```bat
%PY% -m compliance_agent import-legacy "C:\path\to\Category_Master.xlsx" "C:\path\to\Client_Copy_1.xlsx"
%PY% -m compliance_agent import-legacy "C:\path\to\Category_Master.xlsx" "C:\path\to\Client_Copy_2.xlsx" --into-existing
%PY% -m compliance_agent rank --category <slug> "<project name>"
%PY% -m compliance_agent export client-report --category <slug> "<project name>"
%PY% -m compliance_agent export compliance --category <slug> "<project name>"
```

## 2. Create a category and review its Library

1. Put 1–5 datasheet PDFs in `C:\ComplianceAgentDemo\datasheets\smartboard\` **and** the client's requirement PDF in
   `C:\ComplianceAgentDemo\client_docs\smartboard\incoming\` (required – see the note above).
2. Draft the category (it redacts the client PDF first and asks y/N after the preview):
   ```bat
   %PY% -m compliance_agent new-category smartboard --label "Smartboard" --prefix SB
   ```
3. Check and export the Library:
   ```bat
   %PY% -m compliance_agent library --category smartboard
   %PY% -m compliance_agent export library --category smartboard
   ```
4. Mark it reviewed:
   ```bat
   %PY% -m compliance_agent library --category smartboard --mark-reviewed
   ```

## 3. Import product datasheets

```bat
%PY% -m compliance_agent specs --category smartboard --dry-run
%PY% -m compliance_agent specs --category smartboard
%PY% -m compliance_agent review --category smartboard
%PY% -m compliance_agent export catalogue --category smartboard
```

Optional flags: `--only "Model-A;Model-B"`, `--verify`, `--profile local`.

## 4. Create a client project

### Option A – from a client PDF

```bat
%PY% -m compliance_agent redact --category smartboard
%PY% -m compliance_agent client --category smartboard --prepared-by "Tester"
```

- Batch `redact` skips PDFs that already have a redacted copy (pass the file name or `--all` to redo).
- To re-run mapping on open `CHECK:` rows only: `%PY% -m compliance_agent client --category smartboard --recheck` (human confirmation is still required before export).

### Option B – typed requirements

Use IDs from your own Library export (`^` continues the command on the next line). Leaving `:PRIORITY` blank uses the Library attribute's `default_priority`:

```bat
%PY% -m compliance_agent typed --category smartboard "Demo Tender" ^
  --req "SB-A01=75:Mandatory" ^
  --req "SB-A02=2160:Mandatory" ^
  --req "SB-A03=320" ^
  --req "SB-A14=100:240:Mandatory" ^
  --prepared-by "Tester"
```

(`ID=MIN:MAX:PRIORITY` only works for RANGE or COVERS attributes – check your Library export for a RANGE/COVERS ID.)

```bat
%PY% -m compliance_agent export requirements --category smartboard "Demo Tender"
```

## 5. Rank products

```bat
%PY% -m compliance_agent rank --category smartboard "Demo Tender" --top 3
%PY% -m compliance_agent rank --category smartboard "Demo Tender" --order "Score first"
```

- When a category has only one project, you can omit `"<project name>"`; with two or more projects, `rank` and `export` require it.
- `--order` and `--top` save onto the project so later `rank` runs keep them; pass `--dry-run` for a one-off comparison.
- Open `CHECK:` rows print a warning; products with only `REVIEW` rows show a provisional `*` score (scored as `NOT STATED` = 0.25).

## 6. Export and inspect the workbooks

```bat
%PY% -m compliance_agent export client-report --category smartboard "Demo Tender"
%PY% -m compliance_agent export compliance --category smartboard "Demo Tender"
```

`export client-report` blocks while open `CHECK:` rows exist (pass `--allow-unchecked` only to override); `export compliance` warns and adds a banner.

## 7. Overrides and stale-snapshot warnings

Replace the model and ID with ones from your data. In cmd the outer quotes must be double quotes:

```bat
%PY% -c "from compliance_agent.services.rank import set_project_override; set_project_override('smartboard', 'Demo Tender', 'Model-A', 'EQUIVALENT', note='Internal supplier note - do not share', attr_id='SB-A01')"
%PY% -m compliance_agent export client-report --category smartboard "Demo Tender"
%PY% -m compliance_agent export compliance --category smartboard "Demo Tender"
%PY% -m compliance_agent rank --category smartboard "Demo Tender"
%PY% -m compliance_agent export client-report --category smartboard "Demo Tender"
```

## 8. Other commands

```bat
%PY% -m compliance_agent gui
%PY% -m compliance_agent backup
%PY% -m compliance_agent compare "<model>" --category smartboard
%PY% -m compliance_agent eval --category smartboard
%PY% -m compliance_agent test
```

## Running non-interactively (scripts, logs)

```bat
echo y| %PY% -m compliance_agent redact --category smartboard > redact_log.txt 2>&1
```
