# Compliance Agent v2 – rules for the coding agent

Read this file fully before any task. The full design is in `docs/prompts-and-handoffs/SPEC.md`. Read it before you plan any phase.

## What this project is

An IT reseller's sales team compares candidate products (smartboards, video-conferencing kits …) with a client's
written requirements and sends a compliance sheet. The program:

1. reads product **datasheet PDFs** with an AI and stores one value per checklist attribute, each with a verbatim quote;
2. reads a client's **requirement document** (redacted on the laptop first) and maps each requirement to the checklist;
3. lets a person **review** what the script couldn't confirm;
4. **ranks** the products by deterministic rules and exports Excel files for sales and for the client.

Version 1 works and is in `reference/legacy/` (read-only). It stores everything in Excel workbooks. This makes
it fragile, and the review in `reference/docs/REVIEW_2026-11-29.md` explains why. **v2 is a rebuild:** SQLite is
the only store, Python is the only scoring engine, Excel is an export. The rules v1 learned the hard way (validation,
number handling, redaction, prompts) are **ported**, not reinvented.

## The person you work for

- A non-full-time developer who will hand the tool to coworkers, so explain in plain words and keep messages short.
- **Ask before** writing large amounts of code, adding any package, deleting files, or making a design decision
  `docs/prompts-and-handoffs/SPEC.md` doesn't settle. Give a short plan per phase and wait for approval before building it.
- If something in SPEC looks wrong, say so plainly with the reason instead of building around it.
- Keep code comments. The user prefers more explanation in the code, not less.
- Never put personal names, client names, e-mail addresses, phone numbers or local user paths in code, docs, tests
  or commit messages.

## Hard rules (don't break them; ask if one blocks you)

1. **The AI only extracts and maps.** Every pass/fail result comes from deterministic Python rules. No AI judgement
   in scoring, ranking or in grading its own output.
2. **One product (datasheet) per AI call.** Several datasheets in one call leak values between products.
3. **Never fill a value from model knowledge.** Missing = "Not stated". "No" only when the document says the feature
   is absent.
4. **Every extracted value carries a verbatim quote, and every mapped requirement carries the client's exact wording.**
   Both are checked against the PDF text. A failed check sends the row to review; nothing is silently dropped.
5. **Human review stays.** Automation shrinks the review to a few rows per product. It never removes it.
6. **Client documents are redacted locally** before any cloud AI sees them, with a preview the person must
   approve. The redaction helper model, if used, is local only. The AI never sees the client's file name
   (send `document.pdf`).
7. **Commercial factors (price, lead time) are out of scope.**
8. **No real data in this workspace.** No real client documents, real masters or vendor datasheets from the user's
   work folder. Tests generate their own PDFs and data (see `reference/legacy/tests/helpers.py` for how v1 does it).
   Never ask for real files. The user tests with real data on their own.
9. **No live AI calls** (OpenAI, Ollama) unless the user asks for one in that message. Use the `mock` provider
   (it replays JSON files) for every test and demo.
10. **`reference/` is read-only.** Never edit, move or delete anything in it. You may run v1's code from a temporary
    copy to produce expected results for parity tests (see SPEC "Parity tests").
11. **Code and data are separate.** The repo holds code, docs, tests and the empty Excel templates only. Every
    user's data (database, PDFs, exports, cache, logs, settings) lives in a data folder outside the repo (SPEC "Data
    folder"). Nothing in `src/` writes inside the repo at run time.
12. **The database schema has a version and migrations from the first commit.** No hand edits to a user's database.
13. **Writes are transactions.** A command that fails halfway leaves the database as it was (except AI replies,
    which the cache keeps so a re-run costs nothing).

## Environment

- Windows 11 laptop, 16 GB RAM. Python **3.14** in a venv (`.venv`). PowerShell.
- Packages allowed now: the standard library (`sqlite3`, `tkinter`, `tomllib` …), `openpyxl`, `pymupdf`, `pypdf`,
  `openai`, `requests`. **Anything else: ask first**, including test tools.
- GUI: **Tkinter + ttk**, desktop window, started from a shortcut with `pythonw` (no console).
- AI providers: OpenAI Responses API (normal), Ollama (local, up to ~8B models), `mock` (tests). The API key lives in
  Windows Credential Manager (port `reference/legacy/app/credentials.py`), never in files or logs.
- Excel is installed but **closed** during runs. Never require Excel to be running.

## How to work

- **Phases** are in `docs/prompts-and-handoffs/SPEC.md` ("Build phases"). One phase at a time: plan → user approves → build → tests pass →
  short report → user checks → next phase. Don't start the next phase without approval.
- **git:** the repo is the project folder. Commit after each working step, with a clear message (what and why). Use
  small commits. Never commit anything under the data folder, `.venv`, or any `.env`/key file.
- **Tests:** every module gets tests. `python -m compliance_agent test` runs them all (or plain `unittest`; ask
  before adding pytest). Tests must run without network, Excel, LibreOffice or a display (GUI logic is tested without Tk,
  as in v1's `app/gui/model/`).
- **Port, don't paraphrase:** when SPEC says a rule comes from v1, open the v1 function, port its behaviour exactly,
  and port or rewrite its tests. Note the v1 source in a comment (`# ported from legacy validate.normalise_number`).
- **Where v1 explains itself:** `reference/legacy/docs/` (how-it-works, limitations), `reference/legacy/docs/dev-notes/HANDOFF_Current.md`
  (decisions D1–D62 with reasons), `reference/legacy/docs/dev-notes/CHANGELOG.md`, the two REVIEW files. The handoff's decisions still
  hold unless SPEC says v2 changes them.
- **No print / input / sys.exit in `src/` outside the CLI and GUI entry points.** Commands talk through `ui.py`
  (`say`, `confirm`, `progress`, `output_file`, `UserError`), as in v1, so the CLI and the GUI share them.
- **Errors the person can fix** (missing file, Library not reviewed, key refused) raise `UserError` with a plain
  message saying what to do.
- Use type hints and dataclasses for anything passed between modules. Don't pass dicts with string keys around.
- Keep functions short. Each step of a pipeline (find inputs → AI call → validate → store → report) is its own function.
- Don't optimise early. SQLite with a few indexes is fast enough for thousands of products.

## Reporting back

At the end of each step: what was built, test results (counts), anything that differs from SPEC and why, and what
the user should check. Keep it short. If you are unsure about something, say so; don't guess.
