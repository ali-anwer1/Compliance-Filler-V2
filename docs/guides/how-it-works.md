# How It Works

Compliance Agent separates **AI reading** from **deterministic scoring** so results are repeatable, auditable, and easy to review.

---

## 1. AI reads; Python decides

- **Datasheets:** Each product datasheet PDF is sent in its own AI call (never two datasheets together, so specs never leak between products).
- **Client documents:** Client PDFs are mapped to the category Library (with `NEW-01`, `NEW-02`, ... rows for specs not yet in the Library).
- **Scoring & ranking:** Every `PASS`, `REVIEW`, `FAIL`, and overall score is computed strictly by deterministic Python rules (`compliance_agent/scoring/`), never by AI judgement.

---

## 2. Verbatim quotes and human review

- **Never guess:** Missing specs become `Not stated`. A `No` is recorded only when the document explicitly says a feature is absent.
- **Quote verification:** Every extracted value must carry a verbatim quote (and every mapped requirement carries the client's exact wording). Python checks each quote against the actual PDF text.
- **Review queue:** Unmatched quotes, unusual values, or low-confidence items are flagged `Pending` (product specs) or `CHECK:` (client requirements). You confirm or fix only those flagged rows before finalizing.

---

## 3. Local redaction before cloud AI

Client PDFs often contain customer names, addresses, phone numbers, or tender references:

1. Redaction runs **locally on your laptop first** (`redact`), stripping identifying patterns, custom names from `settings.toml`, embedded images, and PDF metadata.
2. A preview (`*_PREVIEW.pdf`) opens for your explicit approval before the redacted copy is saved.
3. Only the approved redacted PDF is sent to cloud AI — always under the generic filename `document.pdf`.

---

## 4. Projects from a product

Instead of a client PDF, you can create a project **From a product** (`Start / Project & requirements → From a product` or CLI `project-from-product`):

- Select any catalogue product — stocked or **reference-only** — as the target baseline.
- The target product is excluded from ranking and shown as a pinned baseline row (`Requested: <model> (baseline – not ranked)`).
- Its `Pending` spec rows trigger a warning in **Rank** and a confirmation gate before **Client report** export so unverified specs do not slip out unnoticed.

---

## 5. Exports and client privacy

All Excel exports are **values-only `.xlsx` files** with zero formulas, and lock-checked so partially written files do not happen if Excel is open:

- **Client report:** customer-safe workbook. Verbatim datasheet quotes, internal sheets, and internal override reasons are omitted.
- **Compliance sheet:** full internal comparison with quotes, reasons, `CHECK:` banners, and ranking breakdown.
- **Requirements / Library / Catalogue:** clean snapshots of the active project requirements, Library, or product catalogue.
