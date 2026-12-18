# CLI Commands

Run commands from the project folder using the virtual environment:

```powershell
.\.venv\Scripts\python.exe -m compliance_agent <command>
```

Pass `--data-dir <path>` on any command to target a different data folder for that run.

---

## Setup & maintenance

| Command | What it does |
| :--- | :--- |
| `gui` | Open the desktop window (`Compliance Agent.pyw` runs this with `pythonw`). |
| `init [--dir <path>] [--no-save-location]` | Create or verify the data folder and SQLite database. |
| `backup [--reason <label>]` | Write a WAL-safe backup of `compliance.db`. |
| `models [--all]` | List configured cloud profiles and installed Ollama models. |
| `test [pattern]` | Run the offline test suite with `unittest`. |

---

## Categories & Library

| Command | What it does |
| :--- | :--- |
| `new-category <slug> [--label <name>] [--prefix <XX>] [--spec-text <file>] [--dry-run]` | Create a category and draft its Library from datasheets/requirements. |
| `library --category <slug> [--apply] [--suggest-keywords] [--mark-reviewed \| --unmark-reviewed]` | Check the Library, apply fixes, suggest keywords, or set the reviewed gate. |

---

## Catalogue & Review

| Command | What it does |
| :--- | :--- |
| `specs --category <slug> [--only "M1;M2"] [--reference-only] [--verify] [--dry-run]` | Import datasheet PDFs into SQLite (`--reference-only` marks non-ranked targets). |
| `review --category <slug> [--model <model>]` | List pending spec values awaiting review. |
| `product-status --category <slug> <model> <stocked \| reference-only>` | Switch a product between ranked (`stocked`) and non-ranked (`reference-only`). |
| `eval --category <slug> [--init <model>] [--profile <name>] [--verify]` | Score cached AI replies against hand-checked golden CSVs. |
| `compare <model> --category <slug> [--with "p1/m1;p2/m2"]` | Compare cached AI replies side by side for one product. |

---

## Projects, Redaction & Ranking

| Command | What it does |
| :--- | :--- |
| `redact --category <slug> [names...] [--all] [--llm]` | Redact incoming client PDFs locally (writes `*_PREVIEW.pdf` and asks confirmation). |
| `client --category <slug> [names...] [--recheck] [--all] [--verify] [--project <name>]` | Map redacted client requirements into SQLite projects. |
| `typed --category <slug> <name> (--from-json <file> \| --req ID=VAL[:VAL2][:PRIO]) [--update]` | Create or update a typed-requirements project without AI. |
| `project-from-product --category <slug> <name> --model <model>` | Create a project using a catalogue product's stated specs as the baseline. |
| `rank --category <slug> [project] [--top N] [--order ...] [--models "M1;M2"] [--dry-run]` | Run deterministic scoring and save a rank snapshot + CSV. |

---

## Exports & v1 import

| Command | What it does |
| :--- | :--- |
| `export <client-report \| compliance \| requirements \| library \| catalogue> --category <slug> [project] [--out <xlsx>] [--allow-stale] [--allow-unchecked]` | Export values-only Excel workbooks (use `--top N` on `client-report`). |
| `import-legacy <master.xlsx> [client_copy.xlsx...] [--slug <slug>] [--into-existing] [--yes]` | Import v1 Excel workbooks into SQLite. |
