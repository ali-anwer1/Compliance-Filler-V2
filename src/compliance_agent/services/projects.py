"""Project creation, typed requirements, CHECK fixes, redacted PDF export, and queries.

# ported from legacy project.py and apply.py
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from compliance_agent import db, ui
from compliance_agent.config import Settings, load_settings
from compliance_agent.db import (
    repo_categories,
    repo_changes,
    repo_library,
    repo_products,
    repo_projects,
    repo_requirements,
    repo_specs,
)
from compliance_agent.db.repo_requirements import RequirementInsert
from compliance_agent.domain import (
    PRIORITIES,
    Category,
    CheckFix,
    PendingSpecItem,
    Product,
    Project,
    ProjectSummary,
    Requirement,
    TypedRequirementInput,
)
from compliance_agent.llm.cache import sha_hex
from compliance_agent.paths import DataPaths, clean_fs_name, resolve_paths
from compliance_agent.redact.redact import redaction_mark
from compliance_agent.scoring import EvalRequirement, build_effective_requirements
from compliance_agent.services.map_client import TYPED_SUFFIX
from compliance_agent.ui import UserError
from compliance_agent.validate.client import check_typed_rows


def safe_name(label: str) -> str:
    """Sanitize a project or document label for Windows folder/file names."""
    return clean_fs_name(label, default="client")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _glob_escape(s: str) -> str:
    return "".join(f"[{c}]" if c in "[]*?" else c for c in s)


@dataclass(frozen=True)
class StagedClientPdf:
    """Result returned by ``stage_client_pdf``."""

    path: Path
    redacted: bool
    name: str
    copied: bool


@dataclass(frozen=True)
class CheckFixResult:
    """Result returned by ``apply_project_check_fixes``."""

    project: Project
    changed: int
    remaining: int


@dataclass(frozen=True)
class TypedUpdateResult:
    """Result returned by ``update_typed_project``."""

    project: Project
    added: tuple[str, ...]
    changed: tuple[str, ...]
    removed: tuple[str, ...]
    saved: bool


@dataclass(frozen=True)
class ExportRedactedResult:
    """Result returned by ``export_redacted_pdf`` (D64)."""

    exported_file: Path
    record_file: Path | None
    source_file: Path


@dataclass(frozen=True)
class UnmappedDocument:
    """Client document ready for mapping that does not yet have an active project (D70)."""

    name: str
    path: Path
    source: str  # 'pdf' | 'text'


@dataclass(frozen=True)
class ProductTargetRequirements:
    """Resolved view of a ``source='product'`` project's effective requirements for the GUI."""

    project: Project
    category_label: str
    target_product: Product | None
    effective: tuple[EvalRequirement, ...]
    explicit_requirements: tuple[Requirement, ...]
    library_defaults_by_attr_id: Mapping[str, str]
    pending_target_specs: tuple[PendingSpecItem, ...]
    all_products: tuple[Product, ...]


def _resolve_client_pdf_target(
    category: str,
    pdf_path: Path | str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> tuple[Path, bool, Path]:
    """Validate ``pdf_path`` for ``category`` and return ``(src, redacted, target_path)`` without writing."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
    finally:
        conn.close()

    src = Path(pdf_path)
    if not src.is_file():
        raise UserError(f"Not found: {src}")
    if src.suffix.lower() != ".pdf":
        raise UserError(f"{src.name} isn't a PDF.")

    redacted = bool(redaction_mark(src))
    folder = (
        paths.category_client_docs(cat.slug)
        if redacted
        else paths.category_incoming(cat.slug)
    )
    target = folder / src.name
    if target.exists() and target.resolve() != src.resolve() and _file_sha256(target) != _file_sha256(src):
        raise UserError(
            f"A different PDF named {src.name} is already in {folder}.\n"
            "Rename your file (the name becomes the project's document name) and choose it again."
        )
    return src, redacted, target


def inspect_client_pdf(
    category: str,
    pdf_path: Path | str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> StagedClientPdf:
    """Validate and inspect a client PDF without creating folders or copying it on disk (G-03)."""
    src, redacted, _target = _resolve_client_pdf_target(
        category, pdf_path, data_dir=data_dir, location_file=location_file
    )
    return StagedClientPdf(path=src, redacted=redacted, name=src.stem, copied=False)


def stage_client_pdf(
    category: str,
    pdf_path: Path | str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> StagedClientPdf:
    """Copy a client PDF into ``client_docs/<slug>/`` (if already redacted) or ``incoming/``.

    Refuses a different file with the same filename (the file stem is the document name).
    """
    src, redacted, target = _resolve_client_pdf_target(
        category, pdf_path, data_dir=data_dir, location_file=location_file
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    copied = False
    if not target.exists():
        shutil.copy2(src, target)
        copied = True
    return StagedClientPdf(path=target, redacted=redacted, name=src.stem, copied=copied)


def create_typed_project(
    category: str,
    name: str,
    rows: Sequence[TypedRequirementInput],
    *,
    prepared_by: str = "",
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Project:
    """Create a ``source='typed'`` project from hand-entered requirements (no AI call, D57)."""
    clean_name = name.strip()
    if not clean_name:
        raise UserError("Give the project a name.")

    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        existing = repo_projects.get_project_by_name(conn, cat.id, clean_name, include_deleted=False)
        if existing is not None:
            raise UserError(
                f"A project named {clean_name!r} already exists – choose another name, or open it on Projects."
            )
        all_library = repo_library.list_attributes(conn, cat.id, include_retired=True)
        attrs = {a.attr_id.upper(): a for a in all_library if a.retired_in is None}
        retired_attrs = {a.attr_id.upper(): a for a in all_library if a.retired_in is not None}
        if not attrs:
            raise UserError(f"The Library for {cat.label} is empty – add attributes first.")
        built, problems = check_typed_rows(attrs, rows, retired_attrs=retired_attrs)
        if problems:
            raise UserError("Nothing was saved – fix these requirements first:\n  " + "\n  ".join(problems))

        ts = db.now_iso()
        inserts = [
            RequirementInsert(
                attribute_id=attrs[b.attr_id.upper()].id,
                new_label="",
                check_type=attrs[b.attr_id.upper()].check_type,
                value=b.value,
                value2=b.value2,
                priority=b.priority,
                client_wording=b.wording,
                confidence="High",
                check_note=b.note,
                checked_at=None if b.note.strip().upper().startswith("CHECK:") else ts,
            )
            for b in built
        ]
        check_count = sum(1 for b in built if b.note.strip().upper().startswith("CHECK:"))
        with db.transaction(conn):
            proj = repo_projects.create_project(
                conn,
                category_id=cat.id,
                name=clean_name,
                source="typed",
                prepared_by=prepared_by,
                document_name="",
                received=dt.date.today().isoformat(),
                library_version=cat.library_version,
                stage="mapped" if check_count else "checked",
            )
            repo_requirements.replace_project_requirements(conn, proj.id, inserts, who=who)
            repo_projects.init_project_ticks(conn, proj.id, cat.id)
        suffix = f" ({check_count} row(s) flagged CHECK for review)" if check_count else ""
        ui.say(f"Created typed project {proj.name!r} ({len(inserts)} requirements){suffix}.")
        return proj
    finally:
        conn.close()


def update_typed_project(
    category: str,
    project_name: str,
    rows: Sequence[TypedRequirementInput],
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> TypedUpdateResult:
    """Update a typed project's requirements in one transaction (D59)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        with db.transaction(conn):
            res = repo_requirements.update_typed_requirements(conn, proj.id, rows, who=who)
            updated_proj = repo_projects.get_project(conn, proj.id)
            assert updated_proj is not None
        if res.saved:
            ui.say(
                f"Updated typed project {updated_proj.name!r}: "
                f"{len(res.added)} added, {len(res.changed)} changed, {len(res.removed)} removed."
            )
        else:
            ui.say(f"No changes in typed project {updated_proj.name!r}.")
        return TypedUpdateResult(
            project=updated_proj,
            added=res.added,
            changed=res.changed,
            removed=res.removed,
            saved=res.saved,
        )
    finally:
        conn.close()


def apply_project_check_fixes(
    category: str,
    project_name: str,
    fixes: Sequence[CheckFix],
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> CheckFixResult:
    """Apply ``CHECK:`` requirement fixes/confirmations to ``project_name`` atomically (D51, D63)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        with db.transaction(conn):
            changed, remaining = repo_requirements.apply_check_fixes(conn, proj.id, fixes, who=who)
            updated = repo_projects.get_project(conn, proj.id)
            assert updated is not None
        ui.say(
            f"Saved {changed} requirement fix(es) for {updated.name!r} "
            f"({remaining} CHECK row(s) remaining, stage: {updated.stage})."
        )
        return CheckFixResult(project=updated, changed=changed, remaining=remaining)
    finally:
        conn.close()


def set_project_reference_product(
    category: str,
    project_name: str,
    model: str | None,
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Project:
    """Assign (exact match) or clear a project's Reference product (D23)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        ref_id: int | None = None
        if model is not None and model.strip():
            prod = repo_products.get_product(conn, cat.id, model.strip(), include_deleted=False)
            if prod is None:
                raise UserError(f"Reference product {model!r} was not found in {cat.label}.")
            ref_id = prod.id
        elif proj.source == "product":
            raise UserError(
                "A product-target project must have a target product – choose another product instead of clearing it."
            )
        old_ref_id = proj.reference_product_id
        with db.transaction(conn):
            updated = repo_projects.set_reference_product(
                conn, proj.id, ref_id, reference_note="", who=who
            )
            if proj.source == "product" and old_ref_id != ref_id:
                if ref_id is not None:
                    conn.execute(
                        """
                        INSERT INTO project_products(project_id, product_id, ticked) VALUES (?, ?, 0)
                        ON CONFLICT(project_id, product_id) DO UPDATE SET ticked = 0
                        """,
                        (proj.id, ref_id),
                    )
                if old_ref_id is not None:
                    old_prod = repo_products.get_product(conn, cat.id, old_ref_id, include_deleted=False)
                    if old_prod is not None and old_prod.status == "stocked":
                        conn.execute(
                            """
                            INSERT INTO project_products(project_id, product_id, ticked) VALUES (?, ?, 1)
                            ON CONFLICT(project_id, product_id) DO UPDATE SET ticked = 1
                            """,
                            (proj.id, old_prod.id),
                        )
        return updated
    finally:
        conn.close()


def create_product_target_project(
    category: str,
    name: str,
    model: str,
    *,
    prepared_by: str = "",
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Project:
    """Create a ``source='product'`` project using a catalogue product's stated specs as targets."""
    clean_name = name.strip()
    if not clean_name:
        raise UserError("Give the project a name.")
    clean_model = model.strip()
    if not clean_model:
        raise UserError("Choose a target product model.")

    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        existing = repo_projects.get_project_by_name(conn, cat.id, clean_name, include_deleted=False)
        if existing is not None:
            raise UserError(
                f"A project named {clean_name!r} already exists – choose another name, or open it on Projects."
            )
        prod = repo_products.get_product(conn, cat.id, clean_model, include_deleted=False)
        if prod is None:
            raise UserError(f"Product {clean_model!r} was not found in {cat.label}.")

        usable_row = conn.execute(
            """
            SELECT COUNT(*) AS usable_cnt
            FROM spec_values sv
            JOIN attributes a ON a.id = sv.attribute_id
            WHERE sv.product_id = ?
              AND sv.superseded_by IS NULL
              AND sv.stated = 1
              AND TRIM(sv.value_text) <> ''
              AND LOWER(TRIM(sv.value_text)) <> 'not stated'
              AND a.retired_in IS NULL
              AND a.check_type <> 'MANUAL'
            """,
            (prod.id,),
        ).fetchone()
        usable_cnt = int(usable_row["usable_cnt"] or 0) if usable_row is not None else 0
        if usable_cnt == 0:
            raise UserError(
                f"Product {prod.model!r} has no stated scorable specs yet – "
                "import or review its datasheet before creating a project from it."
            )

        with db.transaction(conn):
            proj = repo_projects.create_project(
                conn,
                category_id=cat.id,
                name=clean_name,
                source="product",
                prepared_by=prepared_by,
                document_name=prod.model,
                received=dt.date.today().isoformat(),
                reference_product_id=prod.id,
                library_version=cat.library_version,
                stage="checked",
            )
            repo_projects.init_project_ticks(
                conn,
                proj.id,
                cat.id,
                unticked_product_ids=[prod.id],
            )
            repo_changes.record_change(
                conn,
                entity="project",
                entity_id=proj.id,
                field="created",
                old=None,
                new=f"product:{prod.model}",
                who=who,
                why="Created project from product",
            )
            # CR-04: use the same rule as Requirements, Rank banner, and Export gate (includes pending "Not stated").
            pending_cnt = len(repo_requirements.list_pending_target_specs(conn, proj.id))

        pending_note = (
            f" ({pending_cnt} target spec(s) are still pending review)"
            if pending_cnt > 0
            else ""
        )
        ui.say(
            f"Created product-target project {proj.name!r} from {prod.model!r} "
            f"({usable_cnt} stated attribute(s){pending_note})."
        )
        return proj
    finally:
        conn.close()


def set_product_target_priority(
    category: str,
    project_name: str,
    attr_id: str,
    priority: str,
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Requirement | None:
    """Override a reference-backed attribute's priority inside one transaction."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        with db.transaction(conn):
            return repo_requirements.set_reference_attribute_priority(
                conn, proj.id, attr_id, priority, who=who
            )
    finally:
        conn.close()


def reset_product_target_priority(
    category: str,
    project_name: str,
    attr_id: str,
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> bool:
    """Reset an attribute's priority back to the Library default inside one transaction."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        with db.transaction(conn):
            return repo_requirements.reset_reference_attribute_priority(
                conn, proj.id, attr_id, who=who
            )
    finally:
        conn.close()


def set_all_product_target_priorities(
    category: str,
    project_name: str,
    priority: str | None,
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> int:
    """Set every active effective requirement's priority on a ``source='product'`` project (CR-10).

    Pass ``priority=None`` to reset all custom priorities back to Library defaults.
    Runs atomically in one transaction while preserving any existing reviewer overrides.
    """
    clean_prio: str | None = None
    if priority is not None:
        clean_prio = (priority or "").strip().capitalize()
        if clean_prio not in PRIORITIES:
            raise UserError(f"Priority must be one of {', '.join(PRIORITIES)}, not {priority!r}.")

    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        if proj.source != "product":
            raise UserError(
                f"{proj.name!r} is not a product-target project – bulk priority setting applies only to 'From a product' projects."
            )

        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
        reqs = repo_requirements.list_requirements(conn, proj.id)
        target_prod = (
            repo_products.get_product(conn, cat.id, proj.reference_product_id, include_deleted=False)
            if proj.reference_product_id is not None
            else None
        )
        ref_specs = (
            {sv.attribute_id: sv for sv in repo_specs.list_current_specs(conn, target_prod.id)}
            if target_prod is not None
            else None
        )
        effective = build_effective_requirements(library, reqs, ref_specs)
        attr_by_code = {a.attr_id.upper(): a for a in library}
        req_by_attr_id = {r.attribute_id: r for r in reqs if r.attribute_id is not None}

        changed = 0
        with db.transaction(conn):
            for eff in effective:
                attr = attr_by_code.get(eff.display_id.upper())
                if attr is None or attr.check_type == "MANUAL":
                    continue
                existing = req_by_attr_id.get(attr.id)
                is_blank = (
                    existing is not None
                    and not existing.value_text.strip()
                    and existing.num is None
                    and existing.yes_no is None
                )
                if clean_prio is None:
                    if existing is not None and repo_requirements.reset_reference_attribute_priority(
                        conn, proj.id, attr.attr_id, who=who
                    ):
                        changed += 1
                elif clean_prio == attr.default_priority:
                    if is_blank:
                        # Clean up blank-value rows whose target matches Library default (migrating overrides back).
                        if repo_requirements.reset_reference_attribute_priority(
                            conn, proj.id, attr.attr_id, who=who
                        ):
                            changed += 1
                    elif existing is not None and existing.priority != clean_prio:
                        repo_requirements.set_reference_attribute_priority(
                            conn, proj.id, attr.attr_id, clean_prio, who=who
                        )
                        changed += 1
                else:
                    if eff.priority != clean_prio or (
                        existing is not None and existing.priority != clean_prio
                    ):
                        repo_requirements.set_reference_attribute_priority(
                            conn, proj.id, attr.attr_id, clean_prio, who=who
                        )
                        changed += 1

        if clean_prio is None:
            ui.say(f"Reset {changed} priority override(s) in {proj.name!r} to Library defaults.")
        else:
            ui.say(f"Set priority to {clean_prio} across {proj.name!r} ({changed} attribute(s) updated).")
        return changed
    finally:
        conn.close()


def reset_all_product_target_priorities(
    category: str,
    project_name: str,
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> int:
    """Reset all product-target requirement priorities in ``project_name`` back to Library defaults."""
    return set_all_product_target_priorities(
        category,
        project_name,
        None,
        who=who,
        data_dir=data_dir,
        location_file=location_file,
    )


def list_pending_target_specs(
    category: str,
    project_name: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[PendingSpecItem]:
    """Return unreviewed target-product specs for a ``source='product'`` project."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        return repo_requirements.list_pending_target_specs(conn, proj.id)
    finally:
        conn.close()


def get_product_target_requirements(
    category: str,
    project_name: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ProductTargetRequirements:
    """Return resolved effective requirements and target-product details for ``project_name``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
        reqs = repo_requirements.list_requirements(conn, proj.id)
        all_prods = [s.product for s in repo_products.list_products(conn, cat.id, include_deleted=False)]
        target_prod = (
            repo_products.get_product(conn, cat.id, proj.reference_product_id)
            if proj.reference_product_id is not None
            else None
        )
        ref_specs = (
            {sv.attribute_id: sv for sv in repo_specs.list_current_specs(conn, target_prod.id)}
            if target_prod is not None
            else None
        )
        effective = tuple(build_effective_requirements(library, reqs, ref_specs))
        pending = tuple(repo_requirements.list_pending_target_specs(conn, proj.id))
        defaults = {a.attr_id.upper(): a.default_priority for a in library}
        return ProductTargetRequirements(
            project=proj,
            category_label=cat.label,
            target_product=target_prod,
            effective=effective,
            explicit_requirements=tuple(reqs),
            library_defaults_by_attr_id=defaults,
            pending_target_specs=pending,
            all_products=tuple(all_prods),
        )
    finally:
        conn.close()


def list_projects(
    category: str | None = None,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[ProjectSummary]:
    """List active projects (optionally filtered to one category)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat_id: int | None = None
        if category is not None:
            cat_id = repo_categories.require_category(conn, category).id
        return repo_projects.list_projects(conn, cat_id, include_deleted=False)
    finally:
        conn.close()


def get_project_requirements(
    category: str,
    project_name: str,
    *,
    only_check: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> tuple[Project, list[Requirement]]:
    """Return ``(Project, requirements)`` for ``project_name``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        reqs = (
            repo_requirements.list_check_requirements(conn, proj.id)
            if only_check
            else repo_requirements.list_requirements(conn, proj.id)
        )
        return proj, reqs
    finally:
        conn.close()


def unmapped_documents(
    category: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[UnmappedDocument]:
    """Return redacted PDFs or typed-requirement text files that have no active project yet (D70)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        folder = paths.category_client_docs(cat.slug)
        if not folder.exists():
            return []
        docs = sorted(
            p
            for p in [*folder.glob("*.pdf"), *folder.glob(f"*{TYPED_SUFFIX}")]
            if p.is_file()
        )
        out: list[UnmappedDocument] = []
        for p in docs:
            if repo_projects.get_project_by_document(conn, cat.id, p.stem.strip()) is None:
                out.append(
                    UnmappedDocument(
                        name=p.stem,
                        path=p,
                        source="text" if p.suffix.lower() == ".txt" else "pdf",
                    )
                )
        return out
    finally:
        conn.close()


def _source_document_path(paths: DataPaths, cat: Category, project: Project) -> Path:
    if project.source == "typed":
        raise UserError(
            f"{project.name} was typed by hand – no client document was sent to an AI model, "
            "so there is no redacted PDF to export."
        )
    if project.source == "product":
        raise UserError(
            f"{project.name} uses a product from the catalogue as its target – no client document "
            "was sent to an AI model, so there is no redacted PDF to export."
        )
    doc_name = project.document_name or project.name
    client_dir = paths.category_client_docs(cat.slug)
    if project.source == "text":
        txt = client_dir / f"{doc_name}.txt"
        if not txt.is_file() and project.redacted_rel_path:
            candidate = paths.root / project.redacted_rel_path
            if candidate.is_file():
                txt = candidate
        if not txt.is_file():
            raise UserError(f"The typed requirements that were sent aren't there: {txt}")
        return txt

    pdf = client_dir / f"{doc_name}.pdf"
    if not pdf.is_file() and project.redacted_rel_path:
        candidate = paths.root / project.redacted_rel_path
        if candidate.is_file():
            pdf = candidate
    if not pdf.is_file():
        raise UserError(
            f"The redacted PDF isn't there: {pdf}\n"
            "(It is written by `redact` – moved or renamed?)"
        )
    if not redaction_mark(pdf):
        raise UserError(
            f"{pdf.name} in {pdf.parent} has no redaction marker, so it may not be a redacted copy – "
            "it was not exported. Redact it first."
        )
    return pdf


def redaction_record(
    conn,
    paths: DataPaths,
    settings: Settings,
    project: Project,
    cat: Category,
    src_file: Path,
    *,
    exported_to: Path | None = None,
) -> str:
    """Build the bookkeeping record written beside an exported redacted PDF (D64)."""
    data = src_file.read_bytes()
    full_sha = _file_sha256(src_file)
    short_sha = sha_hex(data)
    typed = src_file.suffix.lower() == ".txt"
    mark = "" if typed else redaction_mark(src_file)
    when = next((w for w in mark.split() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", w)), "")

    def where(profile_name: str, provider_name: str = "") -> str:
        prov = provider_name or (
            settings.profiles[profile_name].provider if profile_name in settings.profiles else ""
        )
        return {
            "openai": "cloud",
            "ollama": "local – stayed on this laptop",
            "mock": "test",
        }.get(prov, prov or "?")

    lines = [
        "Redacted client document – record",
        "",
        f"Exported:        {dt.datetime.now():%Y-%m-%d %H:%M}"
        + (f"  →  {exported_to.name}" if exported_to else ""),
        f"Project:         {project.name or project.document_name}",
        f"Document:        {src_file.name}   (category: {cat.slug})",
        f"{'Sent as typed:' if typed else 'Redacted copy:'}   {src_file}",
        (
            "Redacted on:     – (requirements typed by the user, not redacted)"
            if typed
            else f"Redacted on:     {when or '(date not in the marker)'}"
        ),
        f"Size / SHA-256:  {len(data):,} bytes / {full_sha}",
        "",
    ]

    run_rows = conn.execute(
        """
        SELECT started_at, profile, provider, model, cost_usd, input_sha256, log_dir
        FROM runs
        WHERE command = 'client' AND category_id = ? AND (target = ? OR input_sha256 = ?)
        ORDER BY id ASC
        """,
        (cat.id, src_file.name, full_sha),
    ).fetchall()
    lines.append("Sent to an AI model (runs history):")
    if run_rows:
        for r in run_rows:
            cost_val = float(r["cost_usd"] or 0.0)
            cost_str = f", US${cost_val:.4f}" if cost_val > 0 else ""
            when_str = str(r["started_at"]).replace("T", " ")[:16]
            lines.append(
                f"  {when_str}  {r['profile']} / {r['model'] or '–'}  "
                f"({where(str(r['profile']), str(r['provider']))}{cost_str})"
            )
    else:
        lines.append("  none logged – not mapped yet, or mapped from a saved reply only")

    cache_hits: list[str] = []
    if paths.cache.is_dir():
        pattern = f"*/client/{_glob_escape(src_file.stem)}__{short_sha}__*.json"
        for cf in paths.cache.glob(pattern):
            try:
                meta = json.loads(cf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            prof_name = str(meta.get("profile") or cf.parts[-3])
            prov_name = str(meta.get("provider") or "")
            created = str(meta.get("created") or "").replace("T", " ")[:16]
            if not created:
                created = dt.datetime.fromtimestamp(cf.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            cache_hits.append(
                f"{created}  {prof_name} / {meta.get('model') or '–'}  ({where(prof_name, prov_name)})"
            )

    lines.append("")
    if cache_hits:
        lines.append("This exact file (same hash) is what the model read – saved replies made from it:")
        lines.extend(f"  {h}" for h in sorted(cache_hits))
    elif run_rows:
        lines.append(
            "No saved reply matches this exact file: the calls above were made from an earlier version of "
            "a file with this name (redacted again since?)."
        )

    log_dirs = sorted(
        {Path(str(r["log_dir"])).name for r in run_rows if str(r["log_dir"]).strip()}
    )
    if log_dirs:
        lines.extend(["", "Mapping runs (logs/client/…): " + ", ".join(log_dirs)])

    lines.extend(
        [
            "",
            "Not exported: the original (…/incoming/), the redaction preview and the list of removed text –",
            "they show the client's details and stay on this laptop.",
        ]
    )
    return "\n".join(lines) + "\n"


def export_redacted_pdf(
    category: str,
    project_name: str,
    out_path: Path | str,
    *,
    include_record: bool = True,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ExportRedactedResult:
    """Copy a PDF/text project's redacted document to ``out_path`` with a bookkeeping record (D64)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        src = _source_document_path(paths, cat, proj)

        out = Path(out_path)
        if out.suffix.lower() != src.suffix.lower():
            out = out.with_name(out.name + src.suffix.lower())

        original = paths.category_incoming(cat.slug) / src.name
        for protected, desc in ((src, "the redacted PDF itself"), (original, "the client's original")):
            if out.exists() and protected.exists() and out.resolve() == protected.resolve():
                raise UserError(f"Choose another place or name – {out} is {desc}.")

        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out)

        rec_path: Path | None = None
        if include_record:
            rec_path = out.with_name(f"{out.stem} - record.txt")
            rec_text = redaction_record(conn, paths, settings, proj, cat, src, exported_to=out)
            rec_path.write_text(rec_text, encoding="utf-8")

        return ExportRedactedResult(
            exported_file=out,
            record_file=rec_path,
            source_file=src,
        )
    finally:
        conn.close()


def get_project_ticks(
    category: str,
    project_name: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> dict[int, bool]:
    """Return ``{product_id: ticked}`` for every active product in ``category``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        return repo_projects.get_project_ticks(conn, proj.id, cat.id)
    finally:
        conn.close()


def save_project_ticks(
    category: str,
    project_name: str,
    ticked_by_product_id: Mapping[int, bool],
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> dict[int, bool]:
    """Persist per-project product ticks inside one transaction and return updated ticks."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        with db.transaction(conn):
            repo_projects.set_project_ticks(conn, proj.id, ticked_by_product_id, who=who)
        return repo_projects.get_project_ticks(conn, proj.id, cat.id)
    finally:
        conn.close()


@dataclass(frozen=True)
class RemapImpact:
    """Counts of overrides and hand-checked requirements replaced when re-mapping a project (W-05)."""

    project: Project
    overrides: int
    hand_checked: int


def get_remap_impact(
    category: str,
    document_name: str,
    *,
    project_name: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> RemapImpact | None:
    """Return ``RemapImpact`` for an existing project matching ``document_name`` or ``project_name``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.get_project_by_document(conn, cat.id, document_name)
        if proj is None and project_name.strip():
            proj = repo_projects.get_project_by_name(conn, cat.id, project_name.strip())
        if proj is None:
            return None
        ov_count, hand_count = repo_requirements.project_remap_impact(conn, proj.id)
        return RemapImpact(project=proj, overrides=ov_count, hand_checked=hand_count)
    finally:
        conn.close()


def list_open_check_items(
    category: str,
    project_name: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[str]:
    """Return human-readable labels for any open ``CHECK:`` notes on ``project_name``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        return repo_requirements.list_open_check_items(conn, proj.id)
    finally:
        conn.close()


def example_spec_values(
    category: str,
    *,
    limit_per_attr: int = 3,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """Return up to ``limit_per_attr`` distinct stated spec values per attribute ID for Review hints."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        rows = conn.execute(
            """
            SELECT UPPER(a.attr_id) AS attr_code, sv.value_text
            FROM spec_values sv
            JOIN products p ON p.id = sv.product_id
            JOIN attributes a ON a.id = sv.attribute_id
            WHERE p.category_id = ?
              AND p.deleted_at IS NULL
              AND sv.superseded_by IS NULL
              AND sv.stated = 1
              AND TRIM(sv.value_text) <> ''
            ORDER BY a.sort_order ASC, sv.id ASC
            """,
            (cat.id,),
        ).fetchall()
        grouped: dict[str, list[str]] = {}
        seen: dict[str, set[str]] = {}
        limit = max(1, int(limit_per_attr))
        for row in rows:
            code = str(row["attr_code"])
            val = str(row["value_text"]).strip()
            if not val:
                continue
            bucket = grouped.setdefault(code, [])
            if len(bucket) >= limit:
                continue
            seen_vals = seen.setdefault(code, set())
            if val.casefold() in seen_vals:
                continue
            seen_vals.add(val.casefold())
            bucket.append(val)
        return {code: tuple(vals) for code, vals in grouped.items()}
    finally:
        conn.close()
