"""Excel export service functions (``export`` CLI and GUI)."""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.db import (
    repo_categories,
    repo_changes,
    repo_library,
    repo_products,
    repo_projects,
    repo_ranking,
    repo_requirements,
    repo_specs,
)
from compliance_agent.domain import Category, Project, RankBaseline, RankRun, parse_rank_baseline
from compliance_agent.export import (
    build_catalogue_workbook,
    build_client_report,
    build_compliance_workbook,
    build_library_workbook,
    build_requirements_workbook,
    safe_filename,
)
from compliance_agent.paths import (
    EXCEL_MAX_PATH,
    DataPaths,
    clean_fs_name,
    project_export_folder_name,
    resolve_paths,
)
from compliance_agent.scoring import build_effective_requirements
from compliance_agent.ui import UserError


@dataclass(frozen=True)
class ExportResult:
    """Typed summary returned by every ``services.export`` function."""

    kind: str
    path: Path
    category_slug: str
    project_name: str = ""
    rank_run_id: int | None = None
    stale: bool = False
    stale_reasons: tuple[str, ...] = ()


def _stamp(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")


def _resolve_project(
    conn: sqlite3.Connection,
    cat: Category,
    project_name: str | None,
) -> Project:
    if project_name is not None and project_name.strip():
        clean = project_name.strip()
        proj = repo_projects.get_project_by_name(conn, cat.id, clean)
        if proj is None and clean.isdigit():
            by_id = repo_projects.get_project(conn, int(clean))
            if by_id is not None and by_id.category_id == cat.id:
                proj = by_id
        if proj is None:
            raise UserError(f"Project {clean!r} was not found in {cat.label}.")
        return proj

    all_projs = repo_projects.list_projects(conn, cat.id, include_deleted=False)
    if not all_projs:
        raise UserError(
            f"No projects found in {cat.label} – map a client document or create a typed project first."
        )
    if len(all_projs) > 1:
        names = ", ".join(p.project.name for p in all_projs)
        raise UserError(
            f"More than one project exists in {cat.label} ({names}) – specify which project to use."
        )
    return all_projs[0].project


def default_project_export_path(
    paths: DataPaths,
    category_slug: str,
    project_name: str,
    suffix: str,
    *,
    now: dt.datetime | None = None,
) -> Path:
    """Return the default timestamped path under ``exports/<category>/<project>/`` (< 218 chars, W-09, X-05)."""
    raw_name = (project_name or "").strip()
    digest = hashlib.sha256(raw_name.encode("utf-8", errors="replace")).hexdigest()[:6] if raw_name else ""
    proj_slug = project_export_folder_name(project_name, default="project")
    stamp_tail = f"_{suffix}_{_stamp(now)}.xlsx"
    folder = paths.project_exports(category_slug, proj_slug)
    candidate = folder / f"{proj_slug}{stamp_tail}"
    if len(str(candidate)) > EXCEL_MAX_PATH:
        clean_base = clean_fs_name(project_name, default="project")
        avail_stem = EXCEL_MAX_PATH - len(str(folder)) - 1 - len(stamp_tail)
        if avail_stem < 12:
            base_exports = paths.exports / category_slug
            max_dir = max(8, EXCEL_MAX_PATH - len(str(base_exports)) - 1 - 1 - len(stamp_tail) - 16)
            short_prefix = clean_base[: max(1, max_dir - 7)].rstrip(" ._")
            proj_slug = f"{short_prefix}_{digest}".strip("_") if (short_prefix and digest) else (digest or "project")
            folder = paths.project_exports(category_slug, proj_slug)
            avail_stem = max(4, EXCEL_MAX_PATH - len(str(folder)) - 1 - len(stamp_tail))
        if avail_stem >= len(proj_slug):
            file_stem = proj_slug
        elif digest and avail_stem > len(digest) + 2:
            short_stem = clean_base[: avail_stem - len(digest) - 1].rstrip(" ._")
            file_stem = f"{short_stem}_{digest}" if short_stem else digest
        else:
            file_stem = (digest[:avail_stem] if digest else "") or proj_slug[:avail_stem].rstrip(" ._") or "export"
        candidate = folder / f"{file_stem}{stamp_tail}"
    return candidate


def default_category_export_path(
    paths: DataPaths,
    category_slug: str,
    suffix: str,
    *,
    now: dt.datetime | None = None,
) -> Path:
    """Return the default timestamped path under ``exports/<category>/`` (< 218 chars, W-09)."""
    folder = paths.category_exports(category_slug)
    tail = f"_{suffix}_{_stamp(now)}.xlsx"
    candidate = folder / f"{category_slug}{tail}"
    if len(str(candidate)) > EXCEL_MAX_PATH:
        avail = max(4, EXCEL_MAX_PATH - len(str(folder)) - 1 - len(tail))
        stem = category_slug[:avail].rstrip(" ._") or category_slug[:avail] or "export"
        candidate = folder / f"{stem}{tail}"
    return candidate


def _default_project_export_path(
    paths: DataPaths,
    cat: Category,
    proj: Project,
    suffix: str,
) -> Path:
    return default_project_export_path(paths, cat.slug, proj.name, suffix)


def _resolve_baseline(conn: sqlite3.Connection, proj: Project, run: RankRun) -> RankBaseline | None:
    """Resolve ``RankBaseline`` from the snapshot JSON or fall back to the target product."""
    baseline = parse_rank_baseline(run.settings_json)
    if baseline is None and proj.source == "product" and proj.reference_product_id is not None:
        ref_prod = repo_products.get_product(conn, proj.category_id, proj.reference_product_id)
        if ref_prod is not None:
            baseline = RankBaseline(
                product_id=ref_prod.id,
                model=ref_prod.model,
                brand=ref_prod.brand,
            )
    return baseline


def export_client_report(
    category: str,
    project_name: str | None = None,
    *,
    top_n: int | None = None,
    out: Path | str | None = None,
    allow_stale: bool = False,
    allow_unchecked: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ExportResult:
    """Export the client-facing values-only compliance report (D48)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = _resolve_project(conn, cat, project_name)
        run = repo_ranking.get_latest_rank_run(conn, proj.id)
        if run is None:
            raise UserError(f"Project {proj.name!r} has not been ranked yet – run `rank` first.")

        open_checks = repo_requirements.list_open_check_items(conn, proj.id)
        if open_checks and not allow_unchecked:
            bullets = "\n  - ".join(open_checks)
            raise UserError(
                f"Project {proj.name!r} has {len(open_checks)} open CHECK requirement(s) that need confirmation:\n"
                f"  - {bullets}\n"
                "Confirm them, re-run `client --recheck` with another model/--verify, or pass --allow-unchecked."
            )
        if open_checks and allow_unchecked:
            ui.say(
                f"WARNING: Exporting client report for {proj.name!r} with {len(open_checks)} open CHECK "
                "requirement(s) (--allow-unchecked)."
            )

        pending_target = repo_requirements.list_pending_target_specs(conn, proj.id)
        if pending_target and not allow_unchecked:
            bullets = "\n  - ".join(
                f"{p.attr_id} {p.attr_name} ({p.value_text or 'Not stated'})"
                for p in pending_target
            )
            raise UserError(
                f"Requested product for {proj.name!r} has {len(pending_target)} unreviewed spec row(s):\n"
                f"  - {bullets}\n"
                "Review its specs first, or pass --allow-unchecked."
            )
        if pending_target and allow_unchecked:
            ui.say(
                f"WARNING: Exporting client report for {proj.name!r} with {len(pending_target)} pending spec "
                "row(s) on the requested product (--allow-unchecked)."
            )

        staleness = repo_ranking.check_rank_staleness(conn, proj.id)
        if staleness.is_stale and not allow_stale:
            raise UserError(
                f"Data changed since the last ranking for {proj.name!r} "
                f"({'; '.join(staleness.reasons)}). Run `rank` again first, or pass --allow-stale."
            )
        if staleness.is_stale and allow_stale:
            ui.say(
                f"WARNING: Exporting stale ranking snapshot for {proj.name!r} "
                f"({'; '.join(staleness.reasons)})."
            )

        rank_rows = repo_ranking.get_rank_rows(conn, run.id)
        if not rank_rows:
            raise UserError(f"Rank run #{run.id} for {proj.name!r} has no ranked products.")

        chosen_top = run.top_n if top_n is None else int(top_n)
        if chosen_top < 1:
            raise UserError(f"--top must be at least 1 (got {chosen_top}).")
        top_rows = rank_rows[:chosen_top]
        top_ids = {r.product_id for r in top_rows}

        unreviewed_top = [r for r in top_rows if r.unreviewed > 0]
        if unreviewed_top and not allow_unchecked:
            bullets = "\n  - ".join(
                f"{r.model} ({r.unreviewed} unreviewed spec row(s))" for r in unreviewed_top
            )
            raise UserError(
                f"Listed product(s) for {proj.name!r} still have unreviewed spec values:\n"
                f"  - {bullets}\n"
                "Review their specs first (Review → Product specs), or pass --allow-unchecked."
            )
        if unreviewed_top and allow_unchecked:
            ui.say(
                f"WARNING: Exporting client report for {proj.name!r} with unreviewed specs on "
                f"{len(unreviewed_top)} listed product(s) (--allow-unchecked)."
            )

        no_data_top = [r for r in top_rows if r.status.strip().upper() == "NO DATA"]
        if no_data_top and not allow_unchecked:
            bullets = "\n  - ".join(
                f"{r.model} (NO DATA – no stated values for the scored requirements)"
                for r in no_data_top
            )
            raise UserError(
                f"Listed product(s) for {proj.name!r} have no stated data for the scored requirements:\n"
                f"  - {bullets}\n"
                "Untick them or import/review their specs first, or pass --allow-unchecked."
            )
        if no_data_top and allow_unchecked:
            models_text = ", ".join(r.model for r in no_data_top)
            ui.say(
                f"WARNING: Exporting client report for {proj.name!r} with NO DATA product(s): "
                f"{models_text} (--allow-unchecked)."
            )

        all_cells = repo_ranking.get_rank_results(conn, run.id)
        top_cells = [c for c in all_cells if c.product_id in top_ids]
        attr_sections = {
            a.id: a.section for a in repo_library.list_attributes(conn, cat.id, include_retired=True)
        }
        req_wordings = {
            r.id: r.client_wording for r in repo_requirements.list_requirements(conn, proj.id)
        }

        baseline = _resolve_baseline(conn, proj, run)
        target = (
            Path(out)
            if out is not None
            else _default_project_export_path(paths, cat, proj, "client_report")
        )
        written = build_client_report(
            project=proj,
            category=cat,
            rank_run=run,
            rows=top_rows,
            cells=top_cells,
            attr_sections=attr_sections,
            req_wordings=req_wordings,
            out=target,
            baseline=baseline,
            compared_count=len(rank_rows),
        )

        if (
            not staleness.is_stale
            and not open_checks
            and not pending_target
            and not unreviewed_top
            and not no_data_top
        ):
            with db.transaction(conn):
                repo_projects.set_project_stage(conn, proj.id, "reported")

        ui.output_file("client_report", written)
        ui.say(
            f"Client report: {written}\n"
            f"  values only (Summary, Compliance, How it was evaluated) – top {len(top_rows)} "
            f"product(s) from rank run #{run.id}."
        )
        return ExportResult(
            kind="client-report",
            path=written,
            category_slug=cat.slug,
            project_name=proj.name,
            rank_run_id=run.id,
            stale=staleness.is_stale,
            stale_reasons=staleness.reasons,
        )
    finally:
        conn.close()


def export_compliance_sheet(
    category: str,
    project_name: str | None = None,
    *,
    out: Path | str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ExportResult:
    """Export the internal sales compliance workbook (Ranking, Compliance, Evidence, Changes)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = _resolve_project(conn, cat, project_name)
        run = repo_ranking.get_latest_rank_run(conn, proj.id)
        if run is None:
            raise UserError(f"Project {proj.name!r} has not been ranked yet – run `rank` first.")

        staleness = repo_ranking.check_rank_staleness(conn, proj.id)
        if staleness.is_stale:
            ui.say(
                f"WARNING: Ranking snapshot for {proj.name!r} is stale "
                f"({'; '.join(staleness.reasons)}). Exporting with a warning banner."
            )
        open_checks = repo_requirements.list_open_check_items(conn, proj.id)
        if open_checks:
            ui.say(
                f"WARNING: {proj.name!r} still has {len(open_checks)} open CHECK requirement(s). "
                "Exporting with a warning banner."
            )
        pending_target = repo_requirements.list_pending_target_specs(conn, proj.id)
        if pending_target:
            ui.say(
                f"WARNING: {proj.name!r} has {len(pending_target)} pending spec row(s) on the requested product. "
                "Exporting with a warning banner."
            )

        rank_rows = repo_ranking.get_rank_rows(conn, run.id)
        cells = repo_ranking.get_rank_results(conn, run.id)
        attr_by_id = {
            a.id: a for a in repo_library.list_attributes(conn, cat.id, include_retired=True)
        }
        req_wordings = {
            r.id: r.client_wording for r in repo_requirements.list_requirements(conn, proj.id)
        }
        spec_ids = [c.spec_value_id for c in cells if c.spec_value_id is not None]
        specs_by_id = repo_specs.get_specs_by_ids(conn, spec_ids)
        changes = repo_changes.list_project_changes(conn, proj.id, rank_run_id=run.id)
        baseline = _resolve_baseline(conn, proj, run)

        target = (
            Path(out)
            if out is not None
            else _default_project_export_path(paths, cat, proj, "compliance")
        )
        written = build_compliance_workbook(
            project=proj,
            category=cat,
            rank_run=run,
            rows=rank_rows,
            cells=cells,
            attr_by_id=attr_by_id,
            req_wordings=req_wordings,
            specs_by_id=specs_by_id,
            changes=changes,
            staleness=staleness,
            out=target,
            open_checks=open_checks,
            baseline=baseline,
            pending_target_specs=pending_target,
        )

        ui.output_file("compliance", written)
        ui.say(
            f"Internal compliance workbook: {written}\n"
            f"  {len(rank_rows)} product(s) from rank run #{run.id} "
            "(Ranking, Compliance, Evidence, Changes)."
        )
        return ExportResult(
            kind="compliance",
            path=written,
            category_slug=cat.slug,
            project_name=proj.name,
            rank_run_id=run.id,
            stale=staleness.is_stale,
            stale_reasons=staleness.reasons,
        )
    finally:
        conn.close()


def export_requirements_sheet(
    category: str,
    project_name: str | None = None,
    *,
    out: Path | str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ExportResult:
    """Export a project's requirements as a plain values-only ``.xlsx`` workbook (D59)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = _resolve_project(conn, cat, project_name)
        reqs = repo_requirements.list_requirements(conn, proj.id)
        effective_reqs = None
        reference_model = ""
        if proj.source == "product" and proj.reference_product_id is not None:
            library = repo_library.list_attributes(conn, cat.id, include_retired=True)
            ref_specs = {
                sv.attribute_id: sv
                for sv in repo_specs.list_current_specs(conn, proj.reference_product_id)
            }
            ref_prod = repo_products.get_product(conn, cat.id, proj.reference_product_id)
            reference_model = ref_prod.model if ref_prod is not None else ""
            effective_reqs = build_effective_requirements(library, reqs, ref_specs)

        target = (
            Path(out)
            if out is not None
            else _default_project_export_path(paths, cat, proj, "requirements")
        )
        written = build_requirements_workbook(
            project=proj,
            category=cat,
            requirements=reqs,
            out=target,
            effective_requirements=effective_reqs,
            reference_model=reference_model,
        )

        row_count = len(effective_reqs) if effective_reqs is not None else len(reqs)
        ui.output_file("requirements", written)
        ui.say(f"Requirements export: {written} ({row_count} requirement(s)).")
        return ExportResult(
            kind="requirements",
            path=written,
            category_slug=cat.slug,
            project_name=proj.name,
        )
    finally:
        conn.close()


def export_library_sheet(
    category: str,
    *,
    include_retired: bool = True,
    out: Path | str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ExportResult:
    """Export a read-only Attribute Library ``.xlsx`` workbook."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        attrs = repo_library.list_attributes(conn, cat.id, include_retired=include_retired)
        target = (
            Path(out)
            if out is not None
            else default_category_export_path(paths, cat.slug, "library")
        )
        written = build_library_workbook(category=cat, attrs=attrs, out=target)

        ui.output_file("library", written)
        ui.say(f"Library export: {written} ({len(attrs)} attribute(s)).")
        return ExportResult(
            kind="library",
            path=written,
            category_slug=cat.slug,
        )
    finally:
        conn.close()


def export_catalogue_sheet(
    category: str,
    *,
    include_retired: bool = False,
    out: Path | str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ExportResult:
    """Export the full product catalogue ``.xlsx`` dump for a category."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        attrs = repo_library.list_attributes(conn, cat.id, include_retired=include_retired)
        products = repo_products.list_products(conn, cat.id, include_deleted=False)
        datasheets = repo_products.list_datasheets_by_category(conn, cat.id)
        specs_by_product = {
            summary.product.id: repo_specs.list_current_specs(conn, summary.product.id)
            for summary in products
        }

        target = (
            Path(out)
            if out is not None
            else default_category_export_path(paths, cat.slug, "catalogue")
        )
        written = build_catalogue_workbook(
            category=cat,
            attrs=attrs,
            products=products,
            datasheets=datasheets,
            specs_by_product=specs_by_product,
            out=target,
        )

        ui.output_file("catalogue", written)
        ui.say(
            f"Catalogue export: {written} ({len(products)} product(s), {len(attrs)} attribute(s))."
        )
        return ExportResult(
            kind="catalogue",
            path=written,
            category_slug=cat.slug,
        )
    finally:
        conn.close()
