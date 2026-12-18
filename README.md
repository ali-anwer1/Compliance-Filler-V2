# Compliance Agent v2

Compare candidate products against client requirements and export clean compliance workbooks.

All data lives in a local SQLite database (`compliance.db`) outside this folder. AI is used only to read datasheets and map requirement text; every PASS / FAIL / REVIEW result and product rank comes from deterministic Python rules.

---

## Quick start (Windows)

1. Install **Python 3.11 or newer** (keep **tcl/tk** checked in the installer).
2. Open PowerShell in this folder and run once:
   ```powershell
   powershell -ExecutionPolicy Bypass -File tools\setup.ps1
   ```
   This creates `.venv`, installs packages, generates the app icon, and places a **Compliance Agent v2** shortcut on your Desktop.
3. Double-click **Compliance Agent v2** on your Desktop (no black console window opens).
4. Pick a data folder on first launch (`C:\Compliance Agent Data` is recommended — avoid OneDrive folders) and add your OpenAI key under **Settings → Set API key…** (or pick a local Ollama model).

See [Setup](docs/guides/setup.md) if you hit any issue or want to import v1 workbooks.

---

## Everyday workflow

1. **Category & Library:** Pick a category (or create one from sample PDFs on **Start → New category**), then check its Library once and mark it reviewed.
2. **Products:** Import vendor datasheet PDFs on **Products**. Products you do not sell can be marked **reference-only** so they are never ranked as candidates.
3. **Project:** Create a project from:
   - a **Client PDF** (redacted locally on your laptop with a preview you approve before any cloud AI sees it),
   - **Typed requirements**, or
   - **From a product** (use an existing catalogue product's stated specs as the target baseline).
4. **Review, Rank & Export:**
   - Clear flagged items on **Review** (`Product specs` and `Client requirements`).
   - Run **Rank**, check `Why?` reasons or apply project overrides if needed.
   - Export the **Client report** or internal **Compliance sheet** (keep Excel closed while exporting).

---

## Where your data lives

Everything you import, create, or export is stored in your chosen data folder (default `C:\Compliance Agent Data`), separate from the code folder:

- `compliance.db` — categories, Libraries, products, projects, and rank snapshots (with automatic daily backups in `backups\`).
- `datasheets\` and `client_docs\` — original and redacted PDFs.
- `exports\` — exported `.xlsx` workbooks (`exports\<category>\<project>\`).
- `settings.toml` and `cache\` — settings and cached AI replies.

---

## Short guides

- [Setup](docs/guides/setup.md) — Python install, one-step setup, Desktop shortcut, API key / Ollama, v1 import
- [How it works](docs/guides/how-it-works.md) — extraction, quote checks, local redaction, deterministic scoring, product baselines
- [Limitations](docs/guides/limitations.md) — what the tool does and does not handle
- [CLI commands](docs/guides/commands.md) — one-page command-line cheat sheet
- [Developers](docs/guides/developers.md) — repo layout, architecture rules, tests, privacy check

---

## Disclaimer

This program was built with the help of AI coding assistants. A person directed the design, reviewed the changes and tested the program, but some code and documentation were written by AI. Check its results, and always review flagged rows before you send a compliance sheet to a client.
