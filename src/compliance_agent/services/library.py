"""Library CRUD, check/apply workflow, keyword suggestions, and D22 review gate.

# ported from legacy library_cmd.py and apply.py
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Mapping, Sequence

from compliance_agent import db, ui
from compliance_agent.config import ProfileConfig, load_settings, resolve_profile
from compliance_agent.db import repo_categories, repo_library
from compliance_agent.domain import Attribute, Category, LibraryCheckRow, LibraryMark
from compliance_agent.llm.cache import Caller, quarantine
from compliance_agent.llm.prompts import build_keyword_prompt
from compliance_agent.llm.providers import Doc, ProviderError
from compliance_agent.llm.schemas import keyword_schema
from compliance_agent.paths import DataPaths, resolve_paths
from compliance_agent.pdf.text import NoTextLayer, UnreadablePDF, pdf_texts, pdf_to_text
from compliance_agent.services.categories import datasheet_pdfs
from compliance_agent.ui import UserError
from compliance_agent.validate.keywords import BadOutput, parse_ai_json, tokens
from compliance_agent.validate.library_checks import (
    filter_suggested_keywords,
    fix_text,
    format_flag_cell,
    keyword_targets,
    parse_fix,
    reference_labels,
    rows_from_attributes,
    run_checks,
    unmatched_reference,
    write_review_csv,
)
from compliance_agent.validate.quotes import DocText

KW_DOC_CHARS = 12000


@dataclass(frozen=True)
class LibraryCheckResult:
    """Typed summary returned by ``check_library``."""

    category: Category
    total_rows: int
    flagged_count: int
    applied_count: int
    not_applied: tuple[tuple[str, str], ...]
    still_flagged: tuple[str, ...]
    kept: tuple[str, ...]
    keep_dropped: tuple[str, ...]
    uncovered_count: int
    review_csv: Path
    version_bumped: bool
    cut_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class LibraryMarksResult:
    """Typed summary returned by ``mark_library_rows``."""

    category: Category
    ticked: int
    kept: int
    changed: int


@dataclass(frozen=True)
class AttributeEditImpact:
    """Counts of active saved product specs and project requirements affected by an attribute edit (W-04)."""

    spec_count: int
    requirement_count: int
    project_count: int


def _extract_text(pdf: Path) -> str | None:
    try:
        return pdf_to_text(pdf)
    except (NoTextLayer, UnreadablePDF):
        return None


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


def list_library_attributes(
    category: str,
    *,
    include_retired: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> tuple[Category, list[Attribute]]:
    """Return ``(Category, attributes)`` for ``category`` in Library display order."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        attrs = repo_library.list_attributes(conn, cat.id, include_retired=include_retired)
        return cat, attrs
    finally:
        conn.close()


def add_library_attribute(
    category: str,
    *,
    attr_id: str,
    section: str,
    name: str,
    check_type: str,
    default_priority: str = "Important",
    unit: str = "",
    look_for: str = "",
    keywords: str = "",
    exclude: str = "",
    mapping: str = "",
    evidence: str = "",
    sort_order: int | None = None,
    who: str = "",
    why: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> tuple[Attribute, Category]:
    """Add an attribute to ``category`` inside one transaction."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        with db.transaction(conn):
            attr, _ver = repo_library.add_attribute(
                conn,
                cat.id,
                attr_id=attr_id,
                section=section,
                name=name,
                check_type=check_type,
                default_priority=default_priority,
                unit=unit,
                look_for=look_for,
                keywords=keywords,
                exclude=exclude,
                mapping=mapping,
                evidence=evidence,
                sort_order=sort_order,
                who=who,
                why=why,
            )
            updated_cat = repo_categories.require_category(conn, cat.id)
        return attr, updated_cat
    finally:
        conn.close()


def get_attribute_edit_impact(
    category: str,
    attr_ids: str | Sequence[str],
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> AttributeEditImpact:
    """Return counts of active saved specs and project requirements affected by unit/check changes (W-04)."""
    ids = [attr_ids] if isinstance(attr_ids, str) else list(attr_ids)
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        specs, reqs, projs = repo_library.attribute_change_impact(conn, cat.id, ids)
        return AttributeEditImpact(spec_count=specs, requirement_count=reqs, project_count=projs)
    finally:
        conn.close()


def get_library_marks_edit_impact(
    category: str,
    fixes_by_attr_id: Mapping[str, str],
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> AttributeEditImpact:
    """Return impact counts for ticked Library fixes that change ``unit`` or ``check_type`` (W-04)."""
    affected_ids: list[str] = []
    for aid, fix_str in fixes_by_attr_id.items():
        edits, bad = parse_fix(fix_str)
        if bad or not edits:
            continue
        if any(field in ("unit", "check_type") for field, _ in edits):
            affected_ids.append(aid)
    if not affected_ids:
        return AttributeEditImpact(spec_count=0, requirement_count=0, project_count=0)
    return get_attribute_edit_impact(
        category, affected_ids, data_dir=data_dir, location_file=location_file
    )


def edit_library_attribute(
    category: str,
    attr_id: str,
    *,
    updates: Mapping[str, str | int],
    who: str = "",
    why: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> tuple[Attribute, Category, bool]:
    """Edit an active attribute inside one transaction."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        old_attr = repo_library.get_attribute(conn, cat.id, attr_id)
        reval_fields = {
            f
            for f in ("unit", "check_type")
            if old_attr is not None
            and f in updates
            and (
                str(updates[f]).strip().upper()
                if f == "check_type"
                else str(updates[f]).strip()
            )
            != getattr(old_attr, f)
        }
        impact = (
            repo_library.attribute_change_impact(conn, cat.id, [attr_id])
            if reval_fields
            else (0, 0, 0)
        )
        with db.transaction(conn):
            attr, bumped = repo_library.update_attribute(
                conn,
                cat.id,
                attr_id,
                updates=updates,
                who=who,
                why=why,
            )
            updated_cat = repo_categories.require_category(conn, cat.id)
        if reval_fields and (impact[0] or impact[1]):
            ui.say(
                f"{attr.attr_id} {', '.join(sorted(reval_fields))} changed: "
                f"moved {impact[0]} saved product value(s) to Pending and flagged {impact[1]} "
                f"requirement(s) CHECK across {impact[2]} project(s)."
            )
        return attr, updated_cat, bumped
    finally:
        conn.close()


def retire_library_attribute(
    category: str,
    attr_id: str,
    *,
    who: str = "",
    why: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> tuple[Attribute, Category]:
    """Retire an active attribute without deleting or reusing its ID."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        with db.transaction(conn):
            attr, _ver = repo_library.retire_attribute(
                conn,
                cat.id,
                attr_id,
                who=who,
                why=why,
            )
            updated_cat = repo_categories.require_category(conn, cat.id)
        return attr, updated_cat
    finally:
        conn.close()


def mark_library_rows(
    category: str,
    marks: Sequence[LibraryMark],
    *,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> LibraryMarksResult:
    """Validate and save Apply / Keep choices for Library rows in one transaction."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        with db.transaction(conn):
            ticked, kept, changed = repo_library.apply_library_marks(
                conn,
                cat.id,
                marks,
                parse_fix_fn=parse_fix,
                who=who,
            )
            updated_cat = repo_categories.require_category(conn, cat.id)
        return LibraryMarksResult(
            category=updated_cat,
            ticked=ticked,
            kept=kept,
            changed=changed,
        )
    finally:
        conn.close()


def set_library_review_state(
    category: str,
    *,
    reviewed: bool = True,
    who: str = "",
    why: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Category:
    """Mark a category's current Library version reviewed (or clear the mark)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        with db.transaction(conn):
            updated = repo_categories.set_library_reviewed(
                conn,
                cat.id,
                reviewed=reviewed,
                who=who,
                why=why,
            )
        ui.say(
            f"Library {updated.slug!r} (v{updated.library_version}) marked "
            f"{'REVIEWED' if updated.is_reviewed else 'NOT reviewed'}."
        )
        return updated
    finally:
        conn.close()


def _suggest_keywords_for_rows(
    paths: DataPaths,
    slug: str,
    rows: list[LibraryCheckRow],
    sheet_texts: list[tuple[Path, str]],
    *,
    profile: str | None,
    model: str | None,
    refresh: bool,
    mock_dir: Path | None,
) -> list[str]:
    cut_warnings: list[str] = []
    targets = keyword_targets(rows)
    if not targets:
        ui.say("Keyword suggestions: no row needs them.")
        return cut_warnings
    if not sheet_texts:
        ui.say("Keyword suggestions skipped: no datasheet with text.")
        return cut_warnings

    settings = load_settings(paths.settings)
    chosen_profile = resolve_profile(settings, profile, model)
    rows_text = "\n".join(
        f"{r.attr_id} | {r.name} | {r.unit or '-'} | {r.check_type} | {r.look_for or '-'} | "
        f"{r.keywords or '-'} | {why}"
        for r, why in targets
    )
    prompt = build_keyword_prompt(rows_text)
    schema = keyword_schema()
    bundle_parts: list[str] = []
    for p, t in sheet_texts:
        if len(t) <= KW_DOC_CHARS:
            body = t
        else:
            omitted = len(t) - KW_DOC_CHARS
            warn = (
                f"{p.name} was cut from {len(t):,} to {KW_DOC_CHARS:,} characters "
                f"({omitted:,} characters left out) for keyword suggestions."
            )
            cut_warnings.append(warn)
            ui.say("WARNING:", warn)
            body = t[:KW_DOC_CHARS] + "\n[… cut]"
        bundle_parts.append(f"=== DATASHEET: {p.stem} ===\n{body}")
    bundle_text = "\n\n".join(bundle_parts)

    input_file = paths.logs / "library" / f"{slug}.txt"
    input_file.parent.mkdir(parents=True, exist_ok=True)
    input_file.write_text(prompt + "\n\n" + bundle_text, encoding="utf-8")

    ui.say(
        f"Keyword suggestions: {len(targets)} rows, {len(sheet_texts)} datasheets → "
        f"{chosen_profile.name}" + (f" ({chosen_profile.model})" if chosen_profile.model else "")
    )
    resolved_mock = _resolve_mock_dir(paths, chosen_profile, mock_dir)
    caller = Caller(paths, chosen_profile, "keywords", refresh=refresh, mock_dir=resolved_mock)
    try:
        reply, from_cache, cache_path = caller.get(
            input_file,
            prompt,
            schema,
            Doc(pdf=input_file, text=bundle_text, tag="keywords"),
            text_mode=True,
        )
        if reply.incomplete:
            bad_path = quarantine(cache_path)
            ui.say(f"WARNING: keyword suggestion reply was cut off (incomplete, kept in {bad_path}) – skipped.")
            return cut_warnings
        data = parse_ai_json(reply.raw)
        raw_rows = data.get("rows")
        if not isinstance(raw_rows, list):
            raise BadOutput("no rows")
    except ProviderError as exc:
        ui.say(f"WARNING: keyword suggestions failed ({exc}) – the rest of the check is unaffected.")
        return cut_warnings
    except BadOutput as exc:
        bad_path = quarantine(cache_path)
        ui.say(f"WARNING: unusable keyword reply ({exc}, kept in {bad_path}) – the rest is unaffected.")
        return cut_warnings

    kept_count, rejected_count = filter_suggested_keywords(rows, targets, raw_rows, sheet_texts)
    ui.say(
        f"  {kept_count} phrase(s) kept, {rejected_count} dropped (not in any datasheet, duplicate, or too broad)"
        + (" [from cache]" if from_cache else f" [{reply.seconds}s, ${reply.cost_usd}]")
    )
    return cut_warnings


def check_library(
    category: str,
    *,
    apply: bool = False,
    suggest_keywords: bool = False,
    profile: str | None = None,
    model: str | None = None,
    refresh: bool = False,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    mock_dir: Path | None = None,
) -> LibraryCheckResult:
    """Re-check a category's Library (and optionally apply marked fixes or suggest keywords)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        attrs = repo_library.list_attributes(conn, cat.id, include_retired=False)
        if not attrs:
            raise UserError("The Library is empty.")

        ui.say(
            f"Category: {cat.slug}   {'applying to' if apply else 'checking'} {len(attrs)} Library rows"
            + ("   APPLY" if apply else "")
        )

        before_state = {a.attr_id: (a.suggested_fix, a.fix_state, a.flag) for a in attrs}
        applied: list[tuple[str, str]] = []
        not_applied: list[tuple[str, str]] = []
        version_bumped = False

        if apply:
            marked = [a for a in attrs if a.fix_state == "apply"]
            if not marked:
                raise UserError(
                    f"No row in {cat.label} is marked to apply – nothing to apply."
                )
            apply_plan: list[tuple[str, dict[str, str], str]] = []
            for a in marked:
                edits, bad = parse_fix(a.suggested_fix)
                if bad or not edits:
                    not_applied.append(
                        (a.attr_id, "; ".join(bad) or "marked to apply but suggested fix is empty")
                    )
                    continue
                summary = (fix_text(edits) or "").replace("\n", " ; ")
                apply_plan.append((a.attr_id, dict(edits), summary))

            if apply_plan:
                reval_ids = [
                    aid
                    for aid, edit_map, _ in apply_plan
                    if any(f in ("unit", "check_type") for f in edit_map)
                ]
                impact = (
                    repo_library.attribute_change_impact(conn, cat.id, reval_ids)
                    if reval_ids
                    else (0, 0, 0)
                )
                with db.transaction(conn):
                    for aid, edit_map, summary in apply_plan:
                        _updated, bumped = repo_library.update_attribute(
                            conn,
                            cat.id,
                            aid,
                            updates=edit_map,
                            who=who,
                            why="library --apply",
                        )
                        version_bumped = version_bumped or bumped
                        applied.append((aid, summary))
                if reval_ids and (impact[0] or impact[1]):
                    ui.say(
                        f"Unit/check changes affected {impact[0]} saved product value(s) (moved to Pending) "
                        f"and {impact[1]} requirement(s) across {impact[2]} project(s) (flagged CHECK)."
                    )
                attrs = repo_library.list_attributes(conn, cat.id, include_retired=False)

        ds_dir = paths.category_datasheets(cat.slug)
        client_dir = paths.category_client_docs(cat.slug)
        ref_dir = paths.category_reference(cat.slug)

        specs = [p for p in sorted(client_dir.glob("*.pdf")) if p.is_file()][:3] if client_dir.exists() else []
        spec_texts = [t for t in (_extract_text(p) for p in specs) if t]
        client_doc = DocText([v for p in specs for v in pdf_texts(p)]) if spec_texts else None

        sheets_pdfs = datasheet_pdfs(ds_dir, ds_dir / "processed")
        sheet_texts = [(p, t) for p, t in ((p, _extract_text(p)) for p in sheets_pdfs) if t]
        sheet_doc = DocText([v for p, _ in sheet_texts for v in pdf_texts(p)]) if sheet_texts else None
        sheet_tokens = [tokens(t) for _, t in sheet_texts]

        if not spec_texts:
            ui.say(f"NOTE: no redacted client spec with text in {client_dir} – evidence and coverage checks skipped.")

        rows = rows_from_attributes(attrs)
        gaps = run_checks(rows, spec_texts, client_doc, sheet_doc, sheet_tokens)
        cut_warnings: list[str] = []
        if suggest_keywords:
            cut_warnings = _suggest_keywords_for_rows(
                paths,
                cat.slug,
                rows,
                sheet_texts,
                profile=profile,
                model=model,
                refresh=refresh,
                mock_dir=mock_dir,
            )
        ref_missing = unmatched_reference(reference_labels(ref_dir), rows)

        updates: list[tuple[int, str, str, str]] = []
        kept: list[str] = []
        keep_dropped: list[str] = []
        for r in rows:
            new_flag = format_flag_cell(r.flags)
            new_fix = fix_text(r.fix) or ""
            prev_fix, prev_state, prev_flag = before_state[r.attr_id]

            if prev_state == "keep":
                if new_flag == prev_flag and r.flags:
                    new_fix = prev_fix
                    new_state = "keep"
                    kept.append(r.attr_id)
                else:
                    new_state = ""
                    if r.flags:
                        keep_dropped.append(r.attr_id)
            elif not apply and prev_state == "apply":
                new_fix = prev_fix
                new_state = "apply"
            else:
                new_state = ""

            updates.append((r.db_id, new_flag, new_fix, new_state))

        with db.transaction(conn):
            repo_library.save_check_annotations(conn, cat.id, updates)

        cat = repo_categories.require_category(conn, cat.id)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_tag = f"{stamp}_library_{cat.slug}{'_apply' if apply else ''}"
        review_csv = paths.run_log_dir("library", run_tag) / f"{run_tag}_review.csv"
        write_review_csv(review_csv, rows, gaps, ref_missing, applied)
        ui.output_file("review", review_csv)

        applied_ids = {aid for aid, _ in applied}
        still_flagged = tuple(r.attr_id for r in rows if r.attr_id in applied_ids and r.flags)
        open_flags = sum(1 for r in rows if r.flags and r.attr_id not in kept)
        if cat.is_reviewed and open_flags:
            ui.say(
                f"WARNING: Library is marked reviewed (v{cat.library_version}) but {open_flags} row(s) "
                "are still flagged (not kept as they are)."
            )

        if apply:
            ui.say(f"Applied {len(applied)} row(s).")
            for rid, why in not_applied:
                ui.say(f"  NOT applied {rid}: {why}")
        if kept:
            ui.say(f"{len(kept)} row(s) kept as they are: {', '.join(kept)}.")
        if keep_dropped:
            ui.say(f"Keep removed – the flags changed since: {', '.join(keep_dropped)}. Look at them again.")

        flagged_total = sum(1 for r in rows if r.flags)
        ui.say(f"Checks: {flagged_total} of {len(rows)} rows flagged, {len(gaps)} spec line(s) not covered.")
        ui.say(f"Report: {review_csv}")

        return LibraryCheckResult(
            category=cat,
            total_rows=len(rows),
            flagged_count=flagged_total,
            applied_count=len(applied),
            not_applied=tuple(not_applied),
            still_flagged=still_flagged,
            kept=tuple(kept),
            keep_dropped=tuple(keep_dropped),
            uncovered_count=len(gaps),
            review_csv=review_csv,
            version_bumped=version_bumped,
            cut_warnings=tuple(cut_warnings),
        )
    finally:
        conn.close()
