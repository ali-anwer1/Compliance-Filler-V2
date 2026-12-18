"""Project ranking service, overrides, scoring settings, and snapshot queries (``rank``).

# ported from legacy rank_cmd.py
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from compliance_agent import db, ui
from compliance_agent.db import (
    repo_categories,
    repo_library,
    repo_products,
    repo_projects,
    repo_ranking,
    repo_requirements,
    repo_specs,
)
from compliance_agent.domain import (
    RANK_ORDERS,
    Override,
    Project,
    RankBaseline,
    RankCellResult,
    RankRow,
    RankRun,
    ScoringSettings,
    StalenessInfo,
    baseline_label,
    parse_rank_baseline,
    serialize_rank_baseline,
)
from compliance_agent.paths import resolve_paths
from compliance_agent.scoring import (
    ORDER_TEXT,
    EvalOverride,
    EvalProduct,
    ScoredProduct,
    build_effective_requirements,
    rank_scored_products,
    score_product,
    spec_input_map,
)
from compliance_agent.services.import_specs import _write_csv
from compliance_agent.ui import UserError

TOP_MIN = 2
TOP_MAX = 10

RANK_CSV_HEADERS = [
    "Rank",
    "Model",
    "Brand",
    "Score",
    "Status",
    "Mandatory FAILS",
    "Mandatory failed items",
    "Mandatory NOT STATED / CLARIFY",
    "All FAILS",
    "All NOT STATED",
    "To review",
    "Spec rows not reviewed",
    "Top N",
    "Not stated items",
    "Failed items",
    "Provisional score",
]


@dataclass(frozen=True)
class RankExecutionResult:
    """Typed summary returned by ``rank_project``."""

    project: Project
    rank_run: RankRun | None
    ranked: tuple[ScoredProduct, ...]
    top_n: int
    rank_order: str
    ranking_csv: Path
    staleness: StalenessInfo | None = None
    baseline: RankBaseline | None = None


@dataclass(frozen=True)
class LatestRanking:
    """Persisted latest ranking snapshot paired with its live staleness check."""

    rank_run: RankRun | None
    rows: tuple[RankRow, ...]
    cells: tuple[RankCellResult, ...]
    staleness: StalenessInfo
    baseline: RankBaseline | None = None


def parse_model_list(models: str | Sequence[str] | None) -> list[str]:
    """Parse ``--models 'A; B'`` or a sequence into unique model names preserving order."""
    if not models:
        return []
    items = models.split(";") if isinstance(models, str) else list(models)
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        clean = str(raw).strip()
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            out.append(clean)
    return out


def rank_project(
    category: str,
    project_name: str | None = None,
    *,
    top_n: int | None = None,
    order: str | None = None,
    models: str | Sequence[str] | None = None,
    dry_run: bool = False,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> RankExecutionResult:
    """Score and rank candidate products for a project and save a snapshot in SQLite."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        if project_name is not None and project_name.strip():
            proj = repo_projects.require_project(conn, cat.id, project_name)
        else:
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
            proj = all_projs[0].project

        chosen_top = proj.top_n if top_n is None else int(top_n)
        if not TOP_MIN <= chosen_top <= TOP_MAX:
            raise UserError(f"--top must be between {TOP_MIN} and {TOP_MAX} (got {chosen_top}).")

        chosen_order = proj.rank_order if order is None else order.strip()
        if chosen_order not in RANK_ORDERS:
            raise UserError(
                f"Rank order must be {' or '.join(repr(x) for x in RANK_ORDERS)}, not {chosen_order!r}."
            )

        reqs = repo_requirements.list_requirements(conn, proj.id)
        if not reqs and proj.reference_product_id is None:
            raise UserError(
                f"Project {proj.name!r} has no requirements and no reference product – map requirements first."
            )

        ref_prod = None
        if proj.reference_product_id is not None:
            ref_prod = repo_products.get_product(
                conn, cat.id, proj.reference_product_id, include_deleted=False
            )
            if ref_prod is None:
                if proj.source == "product":
                    raise UserError(
                        f"The requested target product for {proj.name!r} has been deleted – "
                        "choose another target product on Project & requirements before ranking."
                    )
                raise UserError(
                    f"The reference product for {proj.name!r} has been deleted – "
                    "clear it or choose another reference product on Review → Client requirements before ranking."
                )

        all_products = [s.product for s in repo_products.list_products(conn, cat.id, include_deleted=False)]
        if not all_products:
            raise UserError(f"No products found in {cat.label}. Import datasheets with `specs` first.")

        wanted = parse_model_list(models)
        by_model = {p.model.casefold(): p for p in all_products}
        target_prod_id = proj.reference_product_id if proj.source == "product" else None
        if wanted:
            missing = [m for m in wanted if m.casefold() not in by_model]
            if missing:
                raise UserError(
                    f"Product(s) not found in {cat.label}: {', '.join(missing)}. Import their datasheets first."
                )
            selected_products = [by_model[m.casefold()] for m in wanted]
            if target_prod_id is not None:
                chosen_target = next((p for p in selected_products if p.id == target_prod_id), None)
                if chosen_target is not None:
                    raise UserError(
                        f"Product {chosen_target.model!r} is the requested baseline for {proj.name!r} "
                        "and cannot be ranked."
                    )
            ref_only = [p.model for p in selected_products if p.status == "reference_only"]
            if ref_only:
                raise UserError(
                    f"Product(s) marked reference-only cannot be ranked: {', '.join(ref_only)}. "
                    "Mark them as stocked first if you want to compare them."
                )
        else:
            ticks = repo_projects.get_project_ticks(conn, proj.id, cat.id)
            selected_products = [
                p
                for p in all_products
                if p.status == "stocked" and ticks.get(p.id, True) and p.id != target_prod_id
            ]
            if not selected_products:
                if target_prod_id is not None:
                    raise UserError(
                        f"No other stocked products are selected for {proj.name!r} to compare against "
                        "the requested product."
                    )
                raise UserError(
                    f"No products are selected for {proj.name!r}. Tick at least one product or pass --models."
                )

        library = repo_library.list_attributes(conn, cat.id, include_retired=True)
        library_by_id = {a.id: a for a in library}

        ref_specs_by_attr: dict[int, object] | None = None
        if ref_prod is not None:
            ref_specs = repo_specs.list_current_specs(conn, ref_prod.id)
            ref_specs_by_attr = {sv.attribute_id: sv for sv in ref_specs}

        effective_reqs = build_effective_requirements(library, reqs, ref_specs_by_attr)  # type: ignore[arg-type]
        if not effective_reqs:
            raise UserError(
                f"Project {proj.name!r} has no scorable requirements yet."
            )

        all_overrides = repo_ranking.list_overrides(conn, proj.id)
        ov_by_prod: dict[int, dict[str, EvalOverride]] = {}
        for ov in all_overrides:
            ov_by_prod.setdefault(ov.product_id, {})[ov.target_key] = EvalOverride(
                result=ov.result, note=ov.note
            )

        scoring_cfg = repo_ranking.get_scoring_settings(
            conn, category_id=cat.id, project_id=proj.id
        )

        scored: list[ScoredProduct] = []
        for prod in selected_products:
            cur_specs = repo_specs.list_current_specs(conn, prod.id)
            spec_map, unreviewed = spec_input_map(library_by_id, cur_specs)
            eval_prod = EvalProduct(
                product_id=prod.id,
                model=prod.model,
                brand=prod.brand,
                specs_by_attr_id=spec_map,
                unreviewed=unreviewed,
                overrides=ov_by_prod.get(prod.id, {}),
            )
            scored.append(
                score_product(
                    eval_prod,
                    effective_reqs,
                    scores=scoring_cfg.scores,
                    weights=scoring_cfg.weights,
                    library_reviewed=cat.is_reviewed,
                )
            )

        ranked = rank_scored_products(
            scored, order=chosen_order, library_reviewed=cat.is_reviewed
        )

        baseline: RankBaseline | None = None
        if proj.source == "product" and ref_prod is not None:
            baseline = RankBaseline(
                product_id=ref_prod.id,
                model=ref_prod.model,
                brand=ref_prod.brand,
                values=tuple(
                    (
                        req.target_key,
                        req.value_text if not req.value2_text else f"{req.value_text} – {req.value2_text}",
                    )
                    for req in effective_reqs
                    if req.source == "Reference"
                ),
            )

        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        run_tag = f"{stamp}_rank_{cat.slug}{'_dry' if dry_run else ''}"
        run_dir = paths.run_log_dir("rank", run_tag)
        csv_rows: list[list[object]] = []
        if baseline is not None:
            csv_rows.append(
                [
                    "",
                    baseline_label(baseline.model),
                    baseline.brand,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                ]
            )
        csv_rows.extend(
            [
                d.rank,
                d.model,
                d.brand,
                "" if d.score is None else round(d.score, 4),
                d.status,
                d.mand_fails,
                "; ".join(d.mand_fail_items),
                d.mand_ns,
                d.fails,
                d.not_stated,
                d.review,
                d.unreviewed,
                f"Top {chosen_top}" if d.rank <= chosen_top else "",
                "; ".join(d.ns_items),
                "; ".join(d.fail_items),
                "Yes (all REVIEW – scored as NOT STATED)" if d.provisional_score else "",
            ]
            for d in ranked
        )
        csv_path = run_dir / f"{run_tag}_ranking.csv"

        rank_run: RankRun | None = None
        updated_proj = proj
        staleness: StalenessInfo | None = None
        if not dry_run:
            meta: dict[str, object] = {
                "scores": scoring_cfg.scores,
                "weights": scoring_cfg.weights,
                "library_version": cat.library_version,
                "library_reviewed": cat.is_reviewed,
                "reference_product_id": proj.reference_product_id,
                "ticked_product_ids": [p.id for p in selected_products],
                "provisional_product_ids": [d.product_id for d in ranked if d.provisional_score],
                "explicit_models": bool(wanted),
                "ranking_csv": str(csv_path),
            }
            if baseline is not None:
                meta["baseline"] = serialize_rank_baseline(baseline)
            with db.transaction(conn):
                rank_run = repo_ranking.save_rank_run(
                    conn,
                    project_id=proj.id,
                    rank_order=chosen_order,
                    top_n=chosen_top,
                    settings_meta=meta,
                    scored_products=ranked,
                )
            reloaded = repo_projects.get_project(conn, proj.id)
            assert reloaded is not None
            updated_proj = reloaded
            staleness = repo_ranking.check_rank_staleness(conn, proj.id)

        # Write the CSV only after the DB transaction commits so a locked/failed write leaves no orphan file.
        csv_path = _write_csv(csv_path, RANK_CSV_HEADERS, csv_rows)
        ui.output_file("ranking", csv_path)
        ui.say(
            f"Project: {updated_proj.name} ({cat.label})"
            + ("   DRY RUN" if dry_run else "")
            + f"\n{len(ranked)} product(s) ranked against {len(effective_reqs)} requirement(s)"
            + (f" – only the {len(wanted)} chosen (--models)" if wanted else "")
            + ".\n"
        )
        ui.say(f"{'#':>3}  {'Model':28} {'Score':>7}  {'Status':36} {'M-fail':>6} {'NotSt':>5} {'Review':>6}")
        if baseline is not None:
            brand_suffix = f"  ({baseline.brand})" if baseline.brand else ""
            ui.say(f"{'':>3}  {baseline_label(baseline.model)}{brand_suffix}")
        for d in ranked:
            mark = "  ←" if d.rank <= chosen_top else ""
            if d.score is None:
                sc = ""
            elif d.provisional_score:
                sc = f"{d.score:.1%}*"
            else:
                sc = f"{d.score:.1%}"
            ui.say(
                f"{d.rank:>3}  {d.model[:28]:28} {sc:>7}  {d.status[:36]:36} "
                f"{d.mand_fails:>6} {d.not_stated:>5} {d.review:>6}{mark}"
            )
        ui.say(f"\nOrder: {chosen_order} – {ORDER_TEXT[chosen_order]}.")
        ui.say(f"Top {min(chosen_top, len(ranked))} marked (←). Full CSV: {csv_path}")
        if any(d.provisional_score for d in ranked):
            ui.say(
                "NOTE: * Provisional score – every compared row was REVIEW, so REVIEW rows were scored as "
                "NOT STATED as a placeholder until decided."
            )
        if any(d.unreviewed for d in ranked[:chosen_top]):
            ui.say(
                "NOTE: Some of the top products still have pending spec rows to review – "
                "their results can change after review."
            )
        open_checks = repo_requirements.list_open_check_items(conn, updated_proj.id)
        if open_checks:
            ui.say(
                f"\nWARNING: {len(open_checks)} requirement(s) still have open CHECK: notes – "
                "confirm them (or re-run `client --recheck`) before sending a client report:"
            )
            for item in open_checks:
                ui.say(f"  - {item}")

        pending_target = repo_requirements.list_pending_target_specs(conn, updated_proj.id)
        if pending_target:
            ui.say(
                f"\nWARNING: Requested product has {len(pending_target)} unreviewed spec row(s) – "
                "review its specs before sending a client report:"
            )
            for item in pending_target:
                ui.say(f"  - {item.attr_id} {item.attr_name}: {item.value_text or 'Not stated'}")

        return RankExecutionResult(
            project=updated_proj,
            rank_run=rank_run,
            ranked=tuple(ranked),
            top_n=chosen_top,
            rank_order=chosen_order,
            ranking_csv=csv_path,
            staleness=staleness,
            baseline=baseline,
        )
    finally:
        conn.close()


def _resolve_override_target(
    conn,
    project: Project,
    *,
    requirement_id: int | None = None,
    attr_id: str | None = None,
) -> tuple[int | None, int | None]:
    if requirement_id is not None:
        row = conn.execute(
            "SELECT id FROM requirements WHERE id = ? AND project_id = ?",
            (requirement_id, project.id),
        ).fetchone()
        if row is None:
            raise UserError(f"Requirement #{requirement_id} was not found in project {project.name!r}.")
        return int(row["id"]), None

    if attr_id is not None and attr_id.strip():
        clean = attr_id.strip().upper()
        # Prefer an explicit requirement row in this project if one exists for attr_id/new_label.
        reqs = repo_requirements.list_requirements(conn, project.id)
        for req in reqs:
            if req.display_id.upper() == clean:
                return req.id, None
        attr = repo_library.get_attribute(conn, project.category_id, clean)
        if attr is not None:
            return None, attr.id
        raise UserError(f"Attribute {clean!r} was not found in project {project.name!r} or its Library.")

    raise UserError("Provide requirement_id or attr_id to identify the override target.")


def set_project_override(
    category: str,
    project_name: str,
    model: str,
    result: str,
    *,
    note: str = "",
    requirement_id: int | None = None,
    attr_id: str | None = None,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Override:
    """Save a reviewer override on a product's client or Reference requirement."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        prod = repo_products.get_product(conn, cat.id, model, include_deleted=False)
        if prod is None:
            raise UserError(f"Product {model!r} was not found in {cat.label}.")
        req_id, attr_db_id = _resolve_override_target(
            conn, proj, requirement_id=requirement_id, attr_id=attr_id
        )
        with db.transaction(conn):
            return repo_ranking.set_override(
                conn,
                project_id=proj.id,
                product_id=prod.id,
                result=result,
                note=note,
                requirement_id=req_id,
                attribute_id=attr_db_id,
                who=who,
            )
    finally:
        conn.close()


def clear_project_override(
    category: str,
    project_name: str,
    model: str,
    *,
    requirement_id: int | None = None,
    attr_id: str | None = None,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> bool:
    """Remove a reviewer override for ``(project, product, target)``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        prod = repo_products.get_product(conn, cat.id, model, include_deleted=False)
        if prod is None:
            raise UserError(f"Product {model!r} was not found in {cat.label}.")
        req_id, attr_db_id = _resolve_override_target(
            conn, proj, requirement_id=requirement_id, attr_id=attr_id
        )
        with db.transaction(conn):
            return repo_ranking.clear_override(
                conn,
                project_id=proj.id,
                product_id=prod.id,
                requirement_id=req_id,
                attribute_id=attr_db_id,
                who=who,
            )
    finally:
        conn.close()


def set_project_scoring(
    category: str,
    project_name: str,
    key: str,
    value: float,
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> None:
    """Customize a score or priority weight for a single project."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        with db.transaction(conn):
            repo_ranking.set_scoring_value(
                conn, scope="project", scope_id=proj.id, key=key, value=value, who=who
            )
    finally:
        conn.close()


def get_latest_ranking(
    category: str,
    project_name: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> LatestRanking:
    """Return the latest saved ranking snapshot and live staleness status for a project."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        run = repo_ranking.get_latest_rank_run(conn, proj.id)
        if run is None:
            return LatestRanking(
                rank_run=None,
                rows=(),
                cells=(),
                staleness=StalenessInfo(is_stale=False, reasons=()),
            )
        rows = tuple(repo_ranking.get_rank_rows(conn, run.id))
        cells = tuple(repo_ranking.get_rank_results(conn, run.id))
        staleness = repo_ranking.check_rank_staleness(conn, proj.id)
        baseline = parse_rank_baseline(run.settings_json)
        if baseline is None and proj.source == "product" and proj.reference_product_id is not None:
            target_prod = repo_products.get_product(conn, cat.id, proj.reference_product_id)
            if target_prod is not None:
                baseline = RankBaseline(
                    product_id=target_prod.id,
                    model=target_prod.model,
                    brand=target_prod.brand,
                )
        return LatestRanking(
            rank_run=run,
            rows=rows,
            cells=cells,
            staleness=staleness,
            baseline=baseline,
        )
    finally:
        conn.close()


def list_project_overrides(
    category: str,
    project_name: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[Override]:
    """Return all reviewer overrides stored for ``project_name``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        return repo_ranking.list_overrides(conn, proj.id)
    finally:
        conn.close()


def get_project_scoring(
    category: str,
    project_name: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> ScoringSettings:
    """Return effective ``default -> category -> project`` scoring settings for ``project_name``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        return repo_ranking.get_scoring_settings(conn, category_id=cat.id, project_id=proj.id)
    finally:
        conn.close()
