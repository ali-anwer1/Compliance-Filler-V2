# Limitations

Keep these practical boundaries in mind when using Compliance Agent v2:

- **Scanned PDFs without selectable text:** Datasheets or client tenders that are pure scanned images (no embedded text layer) cannot be read reliably without running OCR first.
- **Close Excel before exporting:** Excel locks open `.xlsx` files on Windows. Close the target workbook (or let the tool create a new timestamped file) before exporting.
- **Human review is still required:** AI extraction and mapping reduce review work to flagged rows, but are not infallible. Clear `Pending` specs and `CHECK:` requirements before exporting a final **Client report**.
- **Commercial factors are out of scope:** Pricing, lead times, discounts, and commercial terms are not extracted, scored, or ranked.
- **Single-user local database:** SQLite is built for one user on a local drive (`C:\Compliance Agent Data`). Do not store the data folder inside OneDrive or on a shared network drive for simultaneous multi-user writes.
- **Small local models are weaker:** Running local models via Ollama (≤8B on 16 GB RAM) keeps everything offline, but is slower and less accurate on dense spec tables than cloud models.
- **Large workbooks take a few seconds:** Exporting very large categories (hundreds of products × ~100 attributes) takes ~20–30 seconds because every cell is styled in Python.
