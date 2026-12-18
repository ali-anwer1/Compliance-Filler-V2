"""Human review decisions and datasheet staging services.

# ported from legacy apply.py
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from compliance_agent import db, ui
from compliance_agent.db import repo_categories, repo_library, repo_products, repo_projects, repo_specs
from compliance_agent.domain import (
    PRODUCT_STATUSES,
    Attribute,
    Category,
    ModeRecheckResult,
    PendingSpecItem,
    Product,
    ProductSummary,
    SpecDecision,
    SpecValue,
)
from compliance_agent.paths import resolve_paths
from compliance_agent.pdf.text import UnreadablePDF, check_readable_pdf
from compliance_agent.services.categories import datasheet_pdfs
from compliance_agent.services.import_specs import find_datasheet
from compliance_agent.ui import UserError


@dataclass(frozen=True)
class ProductCatalogueRow:
    """One active product with its resolved datasheet path and active spec values keyed by ``attr_id``."""

    summary: ProductSummary
    datasheet_path: Path | None
    specs_by_attr_id: dict[str, SpecValue]


@dataclass(frozen=True)
class CategoryCatalogue:
    """Active Library attributes and products-with-specs snapshot for the Products screen."""

    category: Category
    attributes: tuple[Attribute, ...]
    products: tuple[ProductCatalogueRow, ...]


@dataclass(frozen=True)
class AddDatasheetsResult:
    """Result returned by ``add_datasheets`` (D54)."""

    folder: Path
    added: tuple[Path, ...]
    skipped: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class DatasheetInspection:
    """Read-only validation result before copying a datasheet PDF (CR-02)."""

    source_path: Path
    stem: str
    already_in_catalogue: bool = False
    already_in_folder: bool = False
    skip_reason: str = ""


@dataclass(frozen=True)
class DatasheetFilesInfo:
    """Datasheet PDF discovery status for one category's ``datasheets/<slug>`` folder."""

    folder: Path
    files: tuple[Path, ...]
    new_files: tuple[Path, ...]
    error: str = ""


def list_pending_reviews(
    category: str,
    *,
    model: str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[PendingSpecItem]:
    """List pending spec values awaiting review for ``category`` (optionally one product)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        items = repo_specs.list_pending_specs(conn, cat.id, model=model)
        if items:
            ui.say(f"{len(items)} pending row(s) in {cat.label}:")
            for item in items:
                ui.say(
                    f"  {item.model} | {item.attr_id} {item.attr_name} = {item.value_text!r} ({item.why})"
                )
        else:
            ui.say(f"No pending rows in {cat.label}.")
        return items
    finally:
        conn.close()


def apply_spec_review_decisions(
    category: str,
    decisions: Sequence[SpecDecision],
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> int:
    """Validate and apply all spec review decisions inside one transaction."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        with db.transaction(conn):
            changed = repo_specs.apply_spec_decisions(conn, cat.id, decisions, who=who)
        ui.say(f"Saved {changed} spec review decision(s) to {cat.label}.")
        return changed
    finally:
        conn.close()


def recheck_spec_operating_modes(
    category: str,
    *,
    model: str | None = None,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ModeRecheckResult:
    """Offline check of stored ``auto`` / ``auto_config`` specs for operating modes (U-03)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        with db.transaction(conn):
            res = repo_specs.recheck_operating_modes(conn, cat.id, model=model, who=who)

        if res.flagged:
            ui.say(f"Moved {len(res.flagged)} stored row(s) to Pending in {cat.label}:")
            for h in res.flagged:
                ui.say(
                    f"  {h.model} | {h.attr_id} {h.attr_name} = {h.value_text!r} "
                    f"(was {h.prev_review}) – {h.reason}"
                )
        else:
            ui.say(f"No stored Auto / Auto (config) rows matched operating modes in {cat.label}.")

        if res.ok_matches:
            ui.say(
                f"{len(res.ok_matches)} row(s) already marked OK by a person were NOT changed – "
                "check them manually if needed:"
            )
            for h in res.ok_matches:
                ui.say(
                    f"  {h.model} | {h.attr_id} {h.attr_name} = {h.value_text!r} (kept OK) – {h.reason}"
                )
        return res
    finally:
        conn.close()


def _check_datasheet_candidate(
    paths,
    slug: str,
    src: Path,
    existing_models: set[str],
    seen_names: set[str] | None = None,
) -> DatasheetInspection:
    key = src.stem.strip().casefold()
    if src.suffix.lower() != ".pdf":
        return DatasheetInspection(src, src.stem, skip_reason="not a PDF")
    if not src.is_file():
        return DatasheetInspection(src, src.stem, skip_reason="file not found")
    if seen_names is not None and key in seen_names:
        return DatasheetInspection(src, src.stem, skip_reason="chosen twice")
    if key in existing_models:
        return DatasheetInspection(
            src,
            src.stem,
            already_in_catalogue=True,
            skip_reason="already a product in the catalogue",
        )
    if find_datasheet(paths, slug, src.stem) is not None:
        return DatasheetInspection(
            src,
            src.stem,
            already_in_folder=True,
            skip_reason="a datasheet with this name is already in the folder",
        )
    try:
        check_readable_pdf(src)
    except UnreadablePDF as exc:
        return DatasheetInspection(src, src.stem, skip_reason=str(exc))
    return DatasheetInspection(src, src.stem)


def inspect_datasheet_addition(
    category: str,
    pdf_path: Path | str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> DatasheetInspection:
    """Validate a single datasheet PDF without creating folders or copying it (CR-02)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        existing_models = {
            p.product.model.casefold()
            for p in repo_products.list_products(conn, cat.id, include_deleted=False)
        }
        return _check_datasheet_candidate(paths, cat.slug, Path(pdf_path), existing_models)
    finally:
        conn.close()


def add_datasheets(
    category: str,
    pdf_paths: Sequence[Path | str],
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> AddDatasheetsResult:
    """Copy datasheet PDFs into ``datasheets/<slug>/`` without moving originals (D54)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        dest = paths.category_datasheets(cat.slug)
        existing_models = {
            p.product.model.casefold()
            for p in repo_products.list_products(conn, cat.id, include_deleted=False)
        }
    finally:
        conn.close()

    added: list[Path] = []
    skipped: list[tuple[str, str]] = []
    seen_names: set[str] = set()

    for src in (Path(p) for p in pdf_paths):
        check = _check_datasheet_candidate(paths, cat.slug, src, existing_models, seen_names)
        if check.skip_reason:
            skipped.append((src.name, check.skip_reason))
        else:
            dest.mkdir(parents=True, exist_ok=True)
            target = dest / src.name
            shutil.copy2(src, target)
            added.append(target)
            seen_names.add(src.stem.strip().casefold())

    return AddDatasheetsResult(
        folder=dest,
        added=tuple(added),
        skipped=tuple(skipped),
    )


def list_products_with_specs(
    category: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> CategoryCatalogue:
    """Return active attributes, products, datasheet paths, and active specs for ``category``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        attrs = tuple(repo_library.list_attributes(conn, cat.id, include_retired=False))
        summaries = repo_products.list_products(conn, cat.id, include_deleted=False)
        datasheets_by_id = repo_products.list_datasheets_by_category(conn, cat.id)

        spec_rows = conn.execute(
            """
            SELECT sv.id, sv.product_id, sv.attribute_id, a.attr_id AS attr_code,
                   sv.datasheet_id, sv.run_id, sv.value_text, sv.num, sv.num2, sv.yes_no,
                   sv.stated, sv.source, sv.page, sv.quote, sv.options, sv.review, sv.why,
                   sv.superseded_by, sv.created_at
            FROM spec_values sv
            JOIN products p ON p.id = sv.product_id
            JOIN attributes a ON a.id = sv.attribute_id
            WHERE p.category_id = ?
              AND p.deleted_at IS NULL
              AND sv.superseded_by IS NULL
            ORDER BY sv.product_id ASC, a.sort_order ASC, a.id ASC
            """,
            (cat.id,),
        ).fetchall()

        specs_by_product: dict[int, dict[str, SpecValue]] = {}
        for row in spec_rows:
            sv = repo_specs._row_to_spec(row)
            specs_by_product.setdefault(sv.product_id, {})[sv.attr_id.upper()] = sv

        catalogue_rows: list[ProductCatalogueRow] = []
        for summary in summaries:
            prod = summary.product
            ds_path: Path | None = None
            if prod.current_datasheet_id is not None and prod.current_datasheet_id in datasheets_by_id:
                candidate = paths.root / datasheets_by_id[prod.current_datasheet_id].rel_path
                if candidate.is_file():
                    ds_path = candidate
            if ds_path is None:
                ds_path = find_datasheet(paths, cat.slug, prod.model)
            catalogue_rows.append(
                ProductCatalogueRow(
                    summary=summary,
                    datasheet_path=ds_path,
                    specs_by_attr_id=specs_by_product.get(prod.id, {}),
                )
            )
        return CategoryCatalogue(
            category=cat,
            attributes=attrs,
            products=tuple(catalogue_rows),
        )
    finally:
        conn.close()


def list_datasheet_files(
    category: str,
    *,
    existing_models: Sequence[str] | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> DatasheetFilesInfo:
    """List datasheet PDFs in ``datasheets/<slug>/`` and identify unimported files."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        if existing_models is None:
            models = [s.product.model for s in repo_products.list_products(conn, cat.id, include_deleted=False)]
        else:
            models = list(existing_models)
    finally:
        conn.close()

    folder = paths.category_datasheets(cat.slug)
    try:
        found = datasheet_pdfs(folder)
    except UserError as exc:
        return DatasheetFilesInfo(folder=folder, files=(), new_files=(), error=str(exc))

    known = {m.strip().casefold() for m in models}
    new_files = tuple(p for p in found if p.stem.strip().casefold() not in known)
    return DatasheetFilesInfo(folder=folder, files=tuple(found), new_files=new_files, error="")


@dataclass(frozen=True)
class ProductStatusResult:
    """Result returned by ``set_product_status``."""

    product: Product
    changed: bool
    unticked_projects: int


def normalize_product_status(raw: str) -> str:
    """Normalize ``'reference-only'`` / ``'reference_only'`` / ``'stocked'`` into a valid status."""
    clean = (raw or "").strip().lower().replace("-", "_")
    if clean not in PRODUCT_STATUSES:
        raise UserError("Product status must be 'stocked' or 'reference-only'.")
    return clean


def set_product_status(
    category: str,
    model: str,
    status: str,
    *,
    who: str = "",
    why: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ProductStatusResult:
    """Switch a product between ``'stocked'`` and ``'reference_only'`` and sync project ticks."""
    normalized = normalize_product_status(status)
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        unticked = 0
        with db.transaction(conn):
            updated, changed = repo_products.set_product_status(
                conn,
                cat.id,
                model,
                normalized,
                who=who,
                why=why,
            )
            if changed:
                unticked = repo_projects.sync_product_status_ticks(
                    conn,
                    cat.id,
                    updated.id,
                    normalized,
                )
        label = "reference-only" if normalized == "reference_only" else "stocked"
        if not changed:
            ui.say(f"{updated.model} in {cat.label} is already marked {label}.")
        elif normalized == "reference_only":
            extra = f" (unticked in {unticked} active project(s))" if unticked else ""
            ui.say(f"Marked {updated.model} as reference-only{extra} – it can still be used as a target.")
        else:
            ui.say(
                f"Marked {updated.model} as stocked – it can now be ticked for ranking in projects."
            )
        return ProductStatusResult(product=updated, changed=changed, unticked_projects=unticked)
    finally:
        conn.close()
