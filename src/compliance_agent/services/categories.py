"""Device category creation and AI-assisted Library drafting (``new-category``).

# ported from legacy category_cmd.py and common.py (datasheet_pdfs)
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Sequence

from compliance_agent import db, ui
from compliance_agent.config import ProfileConfig, load_settings, resolve_profile
from compliance_agent.db import repo_categories, repo_library
from compliance_agent.domain import CHECK_TYPES, LIBRARY_PRIORITIES, Category, LibraryCheckRow
from compliance_agent.llm.cache import Caller, quarantine, sha_hex
from compliance_agent.llm.prompts import build_library_prompt, prompt_hash
from compliance_agent.llm.providers import Doc, ProviderError
from compliance_agent.llm.schemas import library_schema
from compliance_agent.paths import DataPaths, resolve_paths
from compliance_agent.pdf.text import NoTextLayer, UnreadablePDF, estimate_tokens, pdf_texts, pdf_to_text
from compliance_agent.ui import UserError
from compliance_agent.validate.keywords import BadOutput, parse_ai_json, tokens
from compliance_agent.validate.library_checks import (
    drafts_from_rows,
    merge_split_covers_rows,
    reference_labels,
    run_checks,
    split_combined_row,
    unmatched_reference,
    write_review_csv,
)
from compliance_agent.validate.quotes import DocText

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,30}$")
PREFIX_RE = re.compile(r"^[A-Z]{2,3}$")
MAX_SPECS = 3
MAX_DOC_CHARS = 20000
MAX_CLIENT_DOC_CHARS = 80000


@dataclass(frozen=True)
class NewCategoryResult:
    """Typed result returned by ``new_category``."""

    category: Category | None
    dry_run: bool
    needs_files: bool
    row_count: int
    flagged_count: int
    uncovered_count: int
    from_cache: bool
    review_csv: Path | None
    cut_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class CategoryStatus:
    """Summary counts for one category shown in the GUI top bar and Projects screen."""

    category: Category
    active_attributes: int
    flagged_attributes: int
    kept_attributes: int
    product_count: int
    pending_spec_rows: int
    project_count: int


@dataclass(frozen=True)
class StagedCategoryFiles:
    """Result returned by ``stage_category_files`` before calling ``new_category``."""

    slug: str
    label: str
    id_prefix: str
    datasheets_dir: Path
    client_docs_dir: Path
    incoming_dir: Path
    reference_dir: Path
    copied_files: tuple[Path, ...]
    spec_text: Path | None


def _t(val: object) -> str:
    return "" if val is None else str(val).strip()


def default_prefix(slug: str) -> str:
    """Derive a default 2-3 letter uppercase ID prefix from a category slug."""
    words = [w for w in re.split(r"[-_]+", slug) if w]
    raw = "".join(w[0] for w in words[:3]) if len(words) > 1 else slug[:2]
    return re.sub(r"[^A-Za-z]", "X", raw).upper()


def check_names(
    conn,
    label: str,
    slug: str | None = None,
    prefix: str | None = None,
) -> tuple[str, str, str]:
    """Validate and normalize ``(slug, label, id_prefix)`` for a new category."""
    clean_label = (label or "").strip()
    derived_slug = re.sub(r"[^a-z0-9]+", "-", clean_label.casefold()).strip("-")[:31]
    clean_slug = (slug or derived_slug).strip().lower()
    if not NAME_RE.match(clean_slug):
        raise UserError(
            f"Category name {clean_slug!r}: use 2–31 lower-case letters, digits, - or _ (e.g. smartboard)."
        )
    if repo_categories.get_category(conn, clean_slug) is not None:
        raise UserError(f"Category {clean_slug!r} is already set up. Choose another name.")

    if not clean_label:
        clean_label = clean_slug.replace("-", " ").replace("_", " ").title()
    clean_prefix = (prefix or default_prefix(clean_slug)).strip().upper()
    if not PREFIX_RE.match(clean_prefix):
        raise UserError(f"ID prefix {clean_prefix!r}: use 2–3 letters (e.g. SB).")

    existing_prefix = conn.execute(
        "SELECT slug FROM categories WHERE id_prefix = ? COLLATE NOCASE",
        (clean_prefix,),
    ).fetchone()
    if existing_prefix is not None:
        raise UserError(
            f"ID prefix {clean_prefix!r} is already used by category '{existing_prefix['slug']}'. "
            "Choose another 2–3 letter prefix."
        )
    return clean_slug, clean_label, clean_prefix


def _skipped_dir(path: Path, root: Path, processed: Path | None) -> bool:
    if processed is not None:
        try:
            path.relative_to(processed)
            return True
        except ValueError:
            pass
    return any(part.casefold() in ("processed", "review") for part in path.relative_to(root).parts[:-1])


def datasheet_pdfs(folder: Path, processed: Path | None = None) -> list[Path]:
    """Return every datasheet PDF under ``folder`` (brand subfolders allowed).

    # ported from legacy common.datasheet_pdfs

    Raises ``UserError`` if two subfolders hold a PDF with the same model stem.
    """
    if not folder.exists():
        return []
    pdfs = [
        p
        for p in folder.rglob("*")
        if p.is_file() and p.suffix.lower() == ".pdf" and not _skipped_dir(p, folder, processed)
    ]
    pdfs.sort(key=lambda p: str(p.relative_to(folder)).casefold())
    seen: dict[str, list[Path]] = {}
    for p in pdfs:
        seen.setdefault(p.stem.strip().casefold(), []).append(p)
    dups = {k: v for k, v in seen.items() if len(v) > 1}
    if dups:
        lines = [
            f"  {vals[0].stem}: " + ", ".join(str(x.relative_to(folder)) for x in vals)
            for vals in dups.values()
        ]
        raise UserError(
            "The same datasheet name is in more than one folder. The file name is the model name, so it must\n"
            "be unique – rename or remove one of each:\n" + "\n".join(lines)
        )
    return pdfs


def brand_of(pdf: Path, folder: Path) -> str:
    """Return the brand subfolder name, or the first word of a loose PDF's filename."""
    rel = pdf.relative_to(folder)
    return rel.parts[0] if len(rel.parts) > 1 else (pdf.stem.split() or [pdf.stem])[0]


def _extract_text(pdf: Path) -> str | None:
    try:
        return pdf_to_text(pdf)
    except (NoTextLayer, UnreadablePDF):
        return None


def _cut_text(text: str, limit: int = MAX_DOC_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "\n[… rest of the document cut]"


def cut_text_with_warning(
    text: str,
    *,
    limit: int,
    label: str,
) -> tuple[str, str | None]:
    """Truncate ``text`` at ``limit`` characters and return a plain warning if cut (Z-06)."""
    if len(text) <= limit:
        return text, None
    omitted = len(text) - limit
    warning = (
        f"{label} was cut from {len(text):,} to {limit:,} characters "
        f"({omitted:,} characters left out)."
    )
    return _cut_text(text, limit=limit), warning


def pick_datasheets(
    pdfs: list[Path],
    folder: Path,
    limit: int,
) -> tuple[list[tuple[str, Path, str]], list[str]]:
    """Select one datasheet per brand (the longest text), up to ``limit`` brands."""
    best: dict[str, tuple[Path, str]] = {}
    notes: list[str] = []
    for pdf in pdfs:
        try:
            text = pdf_to_text(pdf)
        except UnreadablePDF as exc:
            notes.append(f"FAILED: {exc} – skipped")
            continue
        except NoTextLayer:
            notes.append(f"{pdf.name}: no text layer – not used for the draft")
            continue
        brand = brand_of(pdf, folder)
        key = brand.casefold()
        if key not in best or len(text) > len(best[key][1]):
            best[key] = (pdf, text)
    brands = sorted(best)
    if len(brands) > limit:
        notes.append(
            f"{len(brands)} brands found – the draft uses the first {limit} (--max-datasheets): "
            + ", ".join(brands[:limit])
        )
    selected = [(brand_of(best[k][0], folder), best[k][0], best[k][1]) for k in brands[:limit]]
    return selected, notes


def bundle_documents(
    specs: list[tuple[Path, str]],
    sheets: list[tuple[str, Path, str]],
    *,
    warnings: list[str] | None = None,
) -> str:
    """Build the anonymized document bundle sent to the model (client filenames omitted)."""
    parts: list[str] = []
    for idx, (path, text) in enumerate(specs, start=1):
        # Client tenders use a larger limit so later requirement sections are not dropped (Z-06);
        # keep client filenames out of the AI bundle, naming them only in local warnings.
        cut_spec, spec_warn = cut_text_with_warning(
            text, limit=MAX_CLIENT_DOC_CHARS, label=path.name
        )
        if spec_warn and warnings is not None:
            warnings.append(spec_warn)
        parts.append(f"=== CLIENT SPECIFICATION {idx} (redacted) ===\n{cut_spec}")
    for brand, path, text in sheets:
        cut_sheet, sheet_warn = cut_text_with_warning(
            text, limit=MAX_DOC_CHARS, label=path.name
        )
        if sheet_warn and warnings is not None:
            warnings.append(sheet_warn)
        parts.append(f"=== DATASHEET: {path.stem} (brand: {brand}) ===\n{cut_sheet}")
    return "\n\n".join(parts)


def draft_rows(data: dict, prefix: str) -> tuple[list[LibraryCheckRow], list[str]]:
    """Normalize AI draft rows, group by section, and assign ``<PREFIX>-<LETTER><NN>`` IDs.

    Unlike v1, v2 does not cap the Library at 150 attributes.
    """
    raw = data.get("rows")
    if not isinstance(raw, list) or not raw:
        raise BadOutput("the reply has no rows")
    notes: list[str] = []
    rows: list[LibraryCheckRow] = []

    for item in raw:
        if not isinstance(item, dict):
            continue
        name = _t(item.get("attribute"))
        if not name:
            notes.append("a row without an attribute name was dropped")
            continue
        section = re.sub(r"^[A-Z](?:[\s.:)-]+)(?=\w)", "", _t(item.get("section"))) or "General"
        row = LibraryCheckRow(
            section=section,
            name=name,
            unit=_t(item.get("unit")),
            check_type=_t(item.get("check")).upper(),
            default_priority=_t(item.get("priority")).capitalize(),
            look_for=_t(item.get("look_for")),
            keywords=_t(item.get("keywords")),
            exclude=_t(item.get("exclude")),
            mapping=_t(item.get("mapping")),
            evidence=_t(item.get("evidence")),
            origin=_t(item.get("evidence_from")).lower() or "typical",
        )
        if row.check_type not in CHECK_TYPES:
            row.flag("draft_check", f"check type {row.check_type or '(empty)'} is not valid – set to MANUAL")
            row.check_type = "MANUAL"
        if row.default_priority not in LIBRARY_PRIORITIES:
            row.flag(
                "draft_prio",
                f"default priority was {row.default_priority or '(empty)'} – set to Important "
                "(Mandatory is set per client)",
            )
            row.default_priority = "Important"
        rows.append(row)

    # Split any combined multi-measurement rows (e.g. "V / Hz") into two attributes before numbering IDs (T-06).
    existing_keys = {" ".join(tokens(r.name)) for r in rows}
    expanded: list[LibraryCheckRow] = []
    for row in rows:
        split_parts = split_combined_row(row)
        if split_parts:
            orig_key = " ".join(tokens(row.name))
            kept_parts: list[LibraryCheckRow] = []
            for part in split_parts:
                pkey = " ".join(tokens(part.name))
                if pkey not in existing_keys or pkey == orig_key:
                    kept_parts.append(part)
            if kept_parts:
                for part in kept_parts:
                    existing_keys.add(" ".join(tokens(part.name)))
                expanded.extend(kept_parts)
                notes.append(
                    f"split combined row {row.name!r} ({row.unit or row.check_type}) into "
                    + " and ".join(f"{p.name!r} ({p.unit})" for p in kept_parts)
                )
                continue
        expanded.append(row)
    rows = expanded
    rows, merge_notes = merge_split_covers_rows(rows)
    notes.extend(merge_notes)

    section_order: list[str] = []
    for row in rows:
        if row.section.casefold() not in [s.casefold() for s in section_order]:
            section_order.append(row.section)
    if len(section_order) > 26:
        notes.append(
            f"{len(section_order)} sections – only 26 letters, so the last {len(section_order) - 25} were merged into Z"
        )

    letter_map = {s.casefold(): chr(ord("A") + min(i, 25)) for i, s in enumerate(section_order)}
    rows.sort(key=lambda r: letter_map[r.section.casefold()])
    counts: dict[str, int] = {}
    for idx, row in enumerate(rows, start=1):
        row.letter = letter_map[row.section.casefold()]
        row.section = next(s for s in section_order if s.casefold() == row.section.casefold())
        counts[row.letter] = counts.get(row.letter, 0) + 1
        row.attr_id = f"{prefix}-{row.letter}{counts[row.letter]:02d}"
        row.sort_order = idx * 10
    return rows, notes


def _resolve_mock_dir(paths: DataPaths, profile: ProfileConfig, explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit
    if profile.provider != "mock" or not profile.mock_dir:
        return None
    raw = Path(profile.mock_dir)
    if raw.is_absolute():
        return raw
    in_data = paths.root / raw
    return in_data if in_data.exists() else raw


def list_all_categories(
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
):
    """List all categories with attribute and product counts."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        return repo_categories.list_categories(conn)
    finally:
        conn.close()


def _category_extra_counts(conn, category_id: int | None = None) -> tuple[dict[int, int], dict[int, int]]:
    where_cat = "AND p.category_id = ?" if category_id is not None else ""
    params = (category_id,) if category_id is not None else ()
    pending_rows = conn.execute(
        f"""
        SELECT p.category_id, COUNT(sv.id) AS cnt
        FROM spec_values sv
        JOIN products p ON p.id = sv.product_id
        WHERE p.deleted_at IS NULL
          AND sv.superseded_by IS NULL
          AND sv.review = 'pending'
          {where_cat}
        GROUP BY p.category_id
        """,
        params,
    ).fetchall()
    proj_where = "AND category_id = ?" if category_id is not None else ""
    proj_rows = conn.execute(
        f"""
        SELECT category_id, COUNT(id) AS cnt
        FROM projects
        WHERE deleted_at IS NULL
          {proj_where}
        GROUP BY category_id
        """,
        params,
    ).fetchall()
    return (
        {int(r["category_id"]): int(r["cnt"]) for r in pending_rows},
        {int(r["category_id"]): int(r["cnt"]) for r in proj_rows},
    )


def list_category_statuses(
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[CategoryStatus]:
    """List every category with Library, product, pending-spec, and project counts."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        summaries = repo_categories.list_categories(conn)
        pending_by_cat, projects_by_cat = _category_extra_counts(conn)
        return [
            CategoryStatus(
                category=s.category,
                active_attributes=s.active_attributes,
                flagged_attributes=s.flagged_attributes,
                kept_attributes=s.kept_attributes,
                product_count=s.product_count,
                pending_spec_rows=pending_by_cat.get(s.category.id, 0),
                project_count=projects_by_cat.get(s.category.id, 0),
            )
            for s in summaries
        ]
    finally:
        conn.close()


def category_status(
    category: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> CategoryStatus:
    """Return status counts for one category (raises ``UserError`` if not found)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        summary = next(
            (s for s in repo_categories.list_categories(conn) if s.category.id == cat.id),
            None,
        )
        assert summary is not None
        pending_by_cat, projects_by_cat = _category_extra_counts(conn, cat.id)
        return CategoryStatus(
            category=summary.category,
            active_attributes=summary.active_attributes,
            flagged_attributes=summary.flagged_attributes,
            kept_attributes=summary.kept_attributes,
            product_count=summary.product_count,
            pending_spec_rows=pending_by_cat.get(cat.id, 0),
            project_count=projects_by_cat.get(cat.id, 0),
        )
    finally:
        conn.close()


def stage_category_files(
    label: str,
    *,
    slug: str | None = None,
    prefix: str | None = None,
    client_pdfs: Sequence[Path | str] = (),
    datasheets: Sequence[Path | str] = (),
    reference: Sequence[Path | str] = (),
    typed_text: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> StagedCategoryFiles:
    """Validate and copy a new category's initial files into the data folder.

    # ported from legacy category_cmd.stage_new_category
    """
    from compliance_agent.redact.redact import redaction_mark
    from compliance_agent.services.map_client import TYPED_SUFFIX

    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        clean_slug, clean_label, clean_prefix = check_names(conn, label, slug, prefix)
    finally:
        conn.close()

    pdfs = [Path(x) for x in client_pdfs]
    sheets = [Path(x) for x in datasheets]
    refs = [Path(x) for x in reference]
    clean_typed = (typed_text or "").strip()

    if not pdfs and not clean_typed:
        raise UserError("Add the client's requirement PDF, or type the requirements.")
    if len(pdfs) > MAX_SPECS:
        raise UserError(f"At most {MAX_SPECS} client PDFs (the draft uses {MAX_SPECS}).")
    if not sheets:
        raise UserError("Add at least one product datasheet (PDF) – the draft needs the datasheets' wording.")

    problems: list[str] = []
    for group, exts in ((pdfs, (".pdf",)), (sheets, (".pdf",)), (refs, (".xlsx", ".csv"))):
        seen: set[str] = set()
        for f in group:
            if f.suffix.lower() not in exts:
                problems.append(f"{f.name}: must be {' or '.join(exts)}")
            elif not f.is_file():
                problems.append(f"{f.name}: file not found")
            elif f.name.casefold() in seen:
                problems.append(f"{f.name}: chosen twice")
            seen.add(f.name.casefold())
    if problems:
        raise UserError("Nothing was copied:\n" + "\n".join(f"  {x}" for x in problems))

    ds_dir = paths.category_datasheets(clean_slug)
    client_dir = paths.category_client_docs(clean_slug)
    incoming_dir = paths.category_incoming(clean_slug)
    ref_dir = paths.category_reference(clean_slug)

    plan: list[tuple[Path, Path]] = []
    for f in pdfs:
        dest_dir = client_dir if redaction_mark(f) else incoming_dir
        plan.append((f, dest_dir / f.name))
    plan.extend((f, ds_dir / f.name) for f in sheets)
    plan.extend((f, ref_dir / f.name) for f in refs)

    for src, dst in plan:
        if dst.exists() and dst.read_bytes() != src.read_bytes():
            problems.append(f"{dst.name}: a different file with this name is already in {dst.parent}")

    spec_text: Path | None = None
    typed_body = clean_typed + "\n" if clean_typed else ""
    if clean_typed:
        safe = re.sub(r'[<>:"/\\|?*]+', "_", clean_label).strip(" .") or clean_slug
        spec_text = client_dir / f"{safe}{TYPED_SUFFIX}"
        if spec_text.exists() and spec_text.read_text(encoding="utf-8") != typed_body:
            problems.append(f"{spec_text.name}: a different file with this name is already in {spec_text.parent}")

    if problems:
        raise UserError("Nothing was copied:\n" + "\n".join(f"  {x}" for x in problems))

    for d in (ds_dir, client_dir, incoming_dir, ref_dir):
        d.mkdir(parents=True, exist_ok=True)
    for src, dst in plan:
        if not dst.exists():
            shutil.copy2(src, dst)
    if spec_text is not None and not spec_text.exists():
        spec_text.write_text(typed_body, encoding="utf-8")

    return StagedCategoryFiles(
        slug=clean_slug,
        label=clean_label,
        id_prefix=clean_prefix,
        datasheets_dir=ds_dir,
        client_docs_dir=client_dir,
        incoming_dir=incoming_dir,
        reference_dir=ref_dir,
        copied_files=tuple(dst for _, dst in plan),
        spec_text=spec_text,
    )


def new_category(
    slug: str | None = None,
    *,
    label: str = "",
    prefix: str | None = None,
    spec_text: Path | None = None,
    profile: str | None = None,
    model: str | None = None,
    use_llm: bool = False,
    llm_profile: str | None = None,
    llm_model: str | None = None,
    max_datasheets: int = 5,
    dry_run: bool = False,
    refresh: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    mock_dir: Path | None = None,
) -> NewCategoryResult:
    """Create a category's folders and draft its initial Library via one AI call."""
    paths = resolve_paths(data_dir, location_file=location_file)
    if spec_text is not None and not spec_text.is_file():
        raise UserError(f"Typed requirements file not found: {spec_text}")
    typed = spec_text.read_text(encoding="utf-8-sig").strip() if spec_text else ""

    conn = db.open_db(paths, daily_backup=False)
    try:
        clean_slug, clean_label, clean_prefix = check_names(conn, label, slug, prefix)

        ds_dir = paths.category_datasheets(clean_slug)
        client_dir = paths.category_client_docs(clean_slug)
        incoming_dir = paths.category_incoming(clean_slug)
        ref_dir = paths.category_reference(clean_slug)

        created = [d for d in (ds_dir, incoming_dir, ref_dir) if not d.exists()]
        for d in created:
            d.mkdir(parents=True, exist_ok=True)

        datasheets = datasheet_pdfs(ds_dir, ds_dir / "processed")
        originals = sorted(p for p in incoming_dir.glob("*.pdf") if p.is_file())
        redacted = sorted(p for p in client_dir.glob("*.pdf") if p.is_file())

        if not datasheets or not (originals or redacted or typed):
            ui.say(
                f"{'Created the folders for' if created else 'Folders for'} {clean_slug!r}. "
                "Put the files in, then run this again:"
            )
            ui.say(
                f"  {ds_dir}\\   product datasheets (one PDF per model, file name = model name; "
                f"brand subfolders allowed){'  – EMPTY' if not datasheets else ''}"
            )
            ui.say(
                f"  {incoming_dir}\\   the client's requirement PDF, as received"
                f"{'  – EMPTY' if not (originals or redacted or typed) else ''}"
            )
            ui.say(
                f"  {ref_dir}\\   optional: an old compliance sheet (.xlsx/.csv) – read locally only"
            )
            return NewCategoryResult(
                category=None,
                dry_run=dry_run,
                needs_files=True,
                row_count=0,
                flagged_count=0,
                uncovered_count=0,
                from_cache=False,
                review_csv=None,
            )

        settings = load_settings(paths.settings)
        chosen_profile = resolve_profile(settings, profile, model)
        cloud = chosen_profile.provider == "openai"
        if cloud and not settings.client.cloud_ok:
            raise UserError(
                f"Profile {chosen_profile.name!r} would send the client spec to openai. "
                "Set cloud_ok = true under [client] in settings.toml once redaction is your process."
            )

        ui.say(
            f"New category: {clean_slug}   label: {clean_label}   IDs: {clean_prefix}-A01 …   "
            f"profile: {chosen_profile.name}"
            + (f" ({chosen_profile.model})" if chosen_profile.model else "")
            + ("   DRY RUN" if dry_run else "")
        )

        # Step 1: redact any incoming client spec PDFs that do not have a redacted copy yet.
        todo = [orig for orig in originals if not (client_dir / orig.name).exists()]
        if todo:
            try:
                import pymupdf
            except ImportError as exc:
                raise UserError(
                    "Redacting the client spec needs PyMuPDF (pip install pymupdf) – or put a redacted copy in "
                    f"{client_dir}."
                ) from exc
            from compliance_agent.redact.redact import local_llm, redact_pdfs

            keep = list(settings.redact.keep) + sorted(
                {brand_of(d, ds_dir) for d in datasheets} | {d.stem for d in datasheets}
            )
            ui.say(f"\nStep 1 – redact the client spec before it goes to the model ({len(todo)} PDF):")
            resolved_llm = local_llm(settings, use_llm, llm_profile, llm_model)
            redact_pdfs(
                paths,
                settings,
                pymupdf,
                todo,
                client_dir,
                incoming_dir / "review",
                keep,
                resolved_llm,
                refresh=refresh,
                mock_dir=mock_dir,
            )
            redacted = sorted(p for p in client_dir.glob("*.pdf") if p.is_file())

        if not redacted and not typed:
            raise UserError(
                "No redacted client spec – the Library draft needs one. Run again and answer Yes at the preview "
                f"(or put a redacted copy in {client_dir})."
            )

        if len(redacted) > MAX_SPECS:
            ui.say(f"NOTE: {len(redacted)} client specs – the draft uses the first {MAX_SPECS}.")

        specs: list[tuple[Path, str]] = []
        for pdf in redacted[:MAX_SPECS]:
            try:
                text = pdf_to_text(pdf)
            except UnreadablePDF as exc:
                ui.say(f"FAILED: {exc} – skipped.")
                continue
            except NoTextLayer:
                ui.say(f"WARNING: {pdf.name} has no text layer – not used.")
                continue
            if cloud:
                from compliance_agent.redact.redact import redaction_mark

                if not redaction_mark(pdf):
                    ui.say(f"WARNING: {pdf.name} wasn't produced by `redact` – make sure it is redacted.")
            specs.append((pdf, text))
        if typed and spec_text is not None:
            if chosen_profile.provider == "openai":
                ui.say("NOTE: the typed requirements are sent as typed (not redacted) – do not name the client.")
            specs.append((spec_text, typed))
        if not specs:
            raise UserError("No usable client spec (no text layer).")

        sheets, sheet_notes = pick_datasheets(datasheets, ds_dir, max_datasheets)
        for note in sheet_notes:
            ui.say("NOTE:", note)
        if not sheets:
            raise UserError("No datasheet with a text layer – the draft needs at least one.")

        ui.say(
            f"\nDrafting the Library from {len(specs)} client spec(s) and {len(sheets)} datasheet(s): "
            + ", ".join(s[1].stem for s in sheets)
        )

        prompt = build_library_prompt(clean_label)
        schema = library_schema()
        cut_warnings: list[str] = []
        bundle_text = bundle_documents(specs, sheets, warnings=cut_warnings)
        for cut_warning in cut_warnings:
            ui.say("WARNING:", cut_warning)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_tag = f"{stamp}_new-category_{clean_slug}{'_dry' if dry_run else ''}"
        run_dir = paths.run_log_dir("new-category", run_tag)
        run_dir.mkdir(parents=True, exist_ok=True)

        input_file = paths.logs / "new-category" / f"{clean_slug}.txt"
        input_file.parent.mkdir(parents=True, exist_ok=True)
        input_file.write_text(bundle_text, encoding="utf-8")
        (run_dir / f"{run_tag}_prompt.txt").write_text(prompt, encoding="utf-8")

        est = estimate_tokens(prompt) + estimate_tokens(bundle_text) + 12000
        if chosen_profile.provider == "ollama" and chosen_profile.num_ctx and est > chosen_profile.num_ctx:
            ui.say(
                f"WARNING: about {est} tokens needed but num_ctx is {chosen_profile.num_ctx} – "
                "input may be cut off. Use a cloud profile or --max-datasheets 2."
            )

        resolved_mock = _resolve_mock_dir(paths, chosen_profile, mock_dir)
        caller = Caller(paths, chosen_profile, "library", refresh=refresh, mock_dir=resolved_mock)
        started_at = db.now_iso()
        try:
            reply, from_cache, cache_path = caller.get(
                input_file,
                prompt,
                schema,
                Doc(pdf=input_file, text=bundle_text, tag="library"),
                text_mode=True,
            )
        except ProviderError as exc:
            raise UserError(f"Model call failed: {exc}") from exc

        for warning in reply.warnings:
            ui.say("WARNING:", warning)

        if reply.incomplete:
            bad_path = quarantine(cache_path)
            raise UserError(
                f"The Library draft reply was cut off (incomplete) and not saved (kept in {bad_path}). "
                "Increase output/context limit or use a larger model, then run again."
            )

        try:
            data = parse_ai_json(reply.raw)
            rows, row_notes = draft_rows(data, clean_prefix)
        except BadOutput as exc:
            bad_path = quarantine(cache_path)
            raise UserError(
                f"The reply can't be used: {exc} (kept in {bad_path}). Run again to call the model again."
            ) from exc

        section_count = len({r.letter for r in rows})
        ui.say(
            f"  {len(rows)} attributes in {section_count} sections"
            + (
                " [from cache]"
                if from_cache
                else f" [{reply.seconds}s, {reply.input_tokens}+{reply.output_tokens} tokens, ${reply.cost_usd}]"
            )
        )

        client_doc = DocText(
            [v for s, t in specs for v in (pdf_texts(s) if s.suffix.lower() == ".pdf" else [t])]
        )
        sheet_doc = DocText([v for _, pdf, _ in sheets for v in pdf_texts(pdf)])
        draft_flags = {id(r): (list(r.flags), list(r.issues)) for r in rows}
        gaps = run_checks(rows, [t for _, t in specs], client_doc, sheet_doc, [tokens(t) for _, _, t in sheets])
        for r in rows:
            f_prev, i_prev = draft_flags[id(r)]
            r.flags = f_prev + r.flags
            r.issues = i_prev + r.issues

        ref_missing = unmatched_reference(reference_labels(ref_dir), rows)
        notes = list(row_notes)
        if data.get("notes"):
            notes.append(f"model's note: {data['notes']}")
        for note in notes:
            ui.say("NOTE:", note)

        flagged_count = sum(1 for r in rows if r.flags)
        review_csv = run_dir / f"{run_tag}_library_review.csv"
        write_review_csv(review_csv, rows, gaps, ref_missing)
        ui.output_file("review", review_csv)

        variant = f"{chosen_profile.model}|text|web=False"
        p_hash = prompt_hash(prompt, schema, variant)
        in_hash = sha_hex(input_file.read_bytes())

        if dry_run:
            with db.transaction(conn):
                db.record_run(
                    conn,
                    command="new-category (dry-run)",
                    category_id=None,
                    target=clean_slug,
                    input_sha256=in_hash,
                    profile=chosen_profile.name,
                    provider=chosen_profile.provider,
                    model=chosen_profile.model,
                    prompt_hash=p_hash,
                    cache_hit=from_cache,
                    started_at=started_at,
                    input_tokens=reply.input_tokens,
                    cached_tokens=reply.cached_tokens,
                    output_tokens=reply.output_tokens,
                    web_calls=reply.web_calls,
                    cost_usd=reply.cost_usd,
                    log_dir=str(run_dir),
                )
            ui.say("DRY RUN – no category written to the database.")
            return NewCategoryResult(
                category=None,
                dry_run=True,
                needs_files=False,
                row_count=len(rows),
                flagged_count=flagged_count,
                uncovered_count=len(gaps),
                from_cache=from_cache,
                review_csv=review_csv,
                cut_warnings=tuple(cut_warnings),
            )

        with db.transaction(conn):
            category = repo_categories.create_category(
                conn,
                slug=clean_slug,
                label=clean_label,
                id_prefix=clean_prefix,
            )
            repo_library.insert_initial_attributes(conn, category.id, drafts_from_rows(rows))
            db.record_run(
                conn,
                command="new-category",
                category_id=category.id,
                target=clean_slug,
                input_sha256=in_hash,
                profile=chosen_profile.name,
                provider=chosen_profile.provider,
                model=chosen_profile.model,
                prompt_hash=p_hash,
                cache_hit=from_cache,
                started_at=started_at,
                input_tokens=reply.input_tokens,
                cached_tokens=reply.cached_tokens,
                output_tokens=reply.output_tokens,
                web_calls=reply.web_calls,
                cost_usd=reply.cost_usd,
                log_dir=str(run_dir),
            )

        ui.say(
            f"\nCategory {clean_slug!r} saved to database (Library v{category.library_version}, not reviewed yet): "
            f"{len(rows)} attributes, {flagged_count} flagged."
        )
        return NewCategoryResult(
            category=category,
            dry_run=False,
            needs_files=False,
            row_count=len(rows),
            flagged_count=flagged_count,
            uncovered_count=len(gaps),
            from_cache=from_cache,
            review_csv=review_csv,
            cut_warnings=tuple(cut_warnings),
        )
    finally:
        conn.close()
