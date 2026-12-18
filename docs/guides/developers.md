# Developers

Quick architecture and contribution notes for maintaining Compliance Agent v2.

---

## 1. Repository layout

```text
Compliance Agent.pyw          Desktop launcher (pythonw, no console)
src/compliance_agent/
  __main__.py                 CLI entry point and command parser
  domain.py, config.py        Dataclasses, constants, TOML settings
  paths.py, ui.py             External data-folder layout & UI channel
  db/                         SQLite connection, migrations/, and repo_* modules
  pdf/, redact/               PDF text extraction and local PDF redaction
  llm/                        OpenAI / Ollama / mock providers, cache, prompts, verifier
  validate/, scoring/         Quote/number/client validation & deterministic scoring
  export/, legacy/            Values-only .xlsx exporters & v1 workbook importer
  services/                   Application use-cases (transactions live here)
  gui/                        Tkinter desktop window, screens/, and pure-Python model/
tools/                        setup.ps1, make_shortcut.ps1, make_icon.py, check_publish.py
tests/                        unittest suite + mock/fixture data (zero real client files)
```

Code, empty templates, docs, and tests stay in the repo. All user data (`compliance.db`, PDFs, settings, cache, logs, exports) lives outside the repo in the user's data folder.

---

## 2. Core rules

- **Layering:** `gui/screens/*` call `services/*` only (never import `sqlite3` or `db.*`). `gui/model/*` and `gui/runner.py` never import `tkinter` so logic stays unit-testable without a display.
- **No direct I/O in `src/`:** Do not call `print()`, `input()`, or `sys.exit()` inside `src/` outside CLI/GUI entry points. Communicate via `compliance_agent.ui` (`say`, `confirm`, `progress`, `output_file`, `UserError`).
- **Schema migrations:** Add new tables/columns via ordered migrations in `src/compliance_agent/db/migrations/` (never hand-edit user DBs). Writes wrap in a single transaction.
- **Scoring:** Keep scoring 100% deterministic Python (`scoring/`). Never add AI judgement to scoring or ranking.
- **Dependencies:** Standard library plus pinned packages in `requirements.txt`. Ask before adding new dependencies.

---

## 3. Running tests & checks

Run the full test suite (offline, uses the `mock` provider — no network, OpenAI key, or Excel required):

```powershell
.\.venv\Scripts\python.exe -m compliance_agent test
```

Run the privacy/pre-publish check before committing or sharing:

```powershell
.\.venv\Scripts\python.exe tools\check_publish.py
```

`tools\check_publish.py` must report **0 errors** (zero API keys, emails, phone numbers, local user paths, or client names from your active data folder).

---

## 4. Packaging & icons

- Rebuild the `.ico` file: `.\.venv\Scripts\python.exe tools\make_icon.py`
- Rebuild the Desktop shortcut: `powershell -ExecutionPolicy Bypass -File tools\make_shortcut.ps1`
- Full design spec and phase history live in [SPEC](../prompts-and-handoffs/SPEC.md) and [HANDOFF](../prompts-and-handoffs/HANDOFF.md).
