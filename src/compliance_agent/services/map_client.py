"""Client requirement mapping pipeline: redacted PDF/text -> AI mapping -> validation -> SQLite (``client``).

# ported from legacy client_cmd.py
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from compliance_agent import db, ui
from compliance_agent.config import load_settings, resolve_profile
from compliance_agent.db import repo_categories, repo_library, repo_products, repo_projects, repo_requirements
from compliance_agent.db.repo_requirements import RequirementInsert
from compliance_agent.domain import Attribute, Project
from compliance_agent.llm.cache import Caller, quarantine, sha_hex
from compliance_agent.llm.prompts import build_client_prompt, prompt_hash
from compliance_agent.llm.providers import Doc, ProviderError, timing_text
from compliance_agent.llm.schemas import client_schema
from compliance_agent.llm.verify import verifier_for
from compliance_agent.paths import resolve_paths
from compliance_agent.pdf.text import NoTextLayer, UnreadablePDF, blank_pages, estimate_tokens, pdf_texts, pdf_to_text
from compliance_agent.redact.redact import redaction_mark
from compliance_agent.services.import_specs import _resolve_mock_dir, _write_csv, profile_tag, send_as_text
from compliance_agent.ui import UserError
from compliance_agent.validate.client import validate_client
from compliance_agent.validate.keywords import BadOutput, parse_ai_json
from compliance_agent.validate.quotes import DocText, uncovered_lines

TYPED_SUFFIX = " - typed requirements.txt"


def is_typed_doc(path: Path) -> bool:
    """Return True when ``path`` is a typed-requirements text file rather than a PDF."""
    return path.name.endswith(TYPED_SUFFIX) or path.suffix.lower() == ".txt"


@dataclass(frozen=True)
class MapClientResult:
    """Typed summary returned by ``map_client_documents``."""

    projects: tuple[Project, ...]
    skipped: tuple[str, ...]
    failed: tuple[tuple[str, str], ...]
    to_check: int
    stopped: bool
    halted: str | None
    rows_csv: Path
    review_csv: Path
    summary_txt: Path
    warnings: tuple[tuple[str, str], ...] = ()


def _pick_docs(
    conn,
    category_id: int,
    docs: Sequence[Path],
    names: Sequence[str] | None,
    folder: Path,
    *,
    all_docs: bool,
    dry_run: bool,
    recheck: bool = False,
) -> tuple[list[Path], list[str]]:
    clean_names = [n.strip() for n in (names or ()) if n.strip()]
    if clean_names:
        want = {n.casefold().removesuffix(".pdf") for n in clean_names}
        picked = [p for p in docs if p.stem.casefold() in want]
        missing = want - {p.stem.casefold() for p in picked}
        if missing:
            raise UserError(
                f"Not found in {folder}: {', '.join(sorted(missing))}\n"
                f"Documents there: {', '.join(p.stem for p in docs)}"
            )
        if recheck:
            with_checks: list[Path] = []
            for p in picked:
                proj = repo_projects.get_project_by_document(conn, category_id, p.stem.strip())
                if proj is None:
                    raise UserError(f"{p.stem!r} has not been mapped yet – run `client` without --recheck first.")
                if not repo_requirements.list_open_check_items(conn, proj.id):
                    ui.say(f"Skipping {p.stem}: no open CHECK rows.")
                    continue
                with_checks.append(p)
            if not with_checks:
                raise UserError("None of the named documents have open CHECK rows to re-check.")
            return with_checks, []
        return picked, []

    if recheck:
        picked_recheck: list[Path] = []
        skipped: list[str] = []
        for p in docs:
            proj = repo_projects.get_project_by_document(conn, category_id, p.stem.strip())
            if proj is not None and repo_requirements.list_open_check_items(conn, proj.id):
                picked_recheck.append(p)
            else:
                skipped.append(p.stem)
        if not picked_recheck:
            raise UserError("No mapped documents have open CHECK rows to re-check.")
        return picked_recheck, skipped

    if all_docs or dry_run:
        return list(docs), []

    done: list[Path] = []
    todo: list[Path] = []
    for p in docs:
        if repo_projects.get_project_by_document(conn, category_id, p.stem.strip()) is not None:
            done.append(p)
        else:
            todo.append(p)

    if done:
        ui.say(
            f"Skipping {len(done)} document(s) that already have a project: "
            f"{', '.join(p.stem for p in done)}\n"
            f'(name one to re-map it:  client "{done[0].stem}", or use --all)\n'
        )
    if not todo:
        raise UserError("Nothing new to map.")
    return todo, [p.stem for p in done]


def _build_requirement_inserts(
    res_rows,
    attr_by_id: dict[str, Attribute],
) -> list[RequirementInsert]:
    inserts: list[RequirementInsert] = []
    for r in res_rows:
        attr = None if r.is_new else attr_by_id[r.attr_id.upper()]
        inserts.append(
            RequirementInsert(
                attribute_id=attr.id if attr is not None else None,
                new_label=r.attr_id if attr is None else "",
                check_type="MANUAL" if attr is None else attr.check_type,
                value=r.value,
                value2=r.value2,
                priority=r.priority or (attr.default_priority if attr is not None else "Important"),
                client_wording=r.wording,
                confidence=r.confidence,
                check_note=r.note_cell(),
                checked_at=None,
            )
        )
    return inserts


def map_client_documents(
    category: str,
    names: Sequence[str] | None = None,
    *,
    input_dir: Path | None = None,
    profile: str | None = None,
    model: str | None = None,
    all_docs: bool = False,
    dry_run: bool = False,
    recheck: bool = False,
    refresh: bool = False,
    verify: bool = False,
    prepared_by: str = "",
    project_name: str | None = None,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    mock_dir: Path | None = None,
) -> MapClientResult:
    """Map redacted client requirement PDFs/text into SQLite projects and requirements."""
    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)
    chosen_profile = resolve_profile(settings, profile, model)
    cloud = chosen_profile.provider == "openai"

    # Privacy gate (D9): cloud profiles require explicit [client].cloud_ok confirmation.
    if cloud and not settings.client.cloud_ok:
        raise UserError(
            f"Profile {chosen_profile.name!r} sends client documents to {chosen_profile.provider}. "
            "Client documents must be redacted first.\n"
            "Once that is your process, set cloud_ok = true under [client] in settings.toml."
        )

    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        if not cat.is_reviewed:
            raise UserError(
                f"The Library for {cat.label} has not been marked reviewed yet (v{cat.library_version}). "
                "`client` is blocked until you review the Library and mark it reviewed (`library --mark-reviewed`). "
                "`specs` still runs so datasheets can help you check the Library."
            )
        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
        if not library:
            raise UserError(f"The Library for {cat.label} is empty – add attributes first.")
        attr_by_id = {a.attr_id.upper(): a for a in library}
        products = repo_products.list_products(conn, cat.id, include_deleted=False)
        product_by_model = {p.product.model: p.product for p in products}
        product_models = [p.product.model for p in products]

        folder = input_dir if input_dir is not None else paths.category_client_docs(cat.slug)
        if not folder.exists():
            folder.mkdir(parents=True, exist_ok=True)
            raise UserError(f"Created {folder} – put the redacted client requirement PDFs there and run again.")

        docs = sorted(
            p
            for p in [*folder.glob("*.pdf"), *folder.glob(f"*{TYPED_SUFFIX}")]
            if p.is_file()
        )
        if not docs:
            raise UserError(f"No PDFs found in {folder}")

        picked, skipped_names = _pick_docs(
            conn,
            cat.id,
            docs,
            names,
            folder,
            all_docs=all_docs,
            dry_run=dry_run,
            recheck=recheck,
        )
        if project_name and len(picked) > 1:
            raise UserError("--project can only be used when mapping a single client document.")
        if not dry_run and not recheck:
            for doc_path in picked:
                doc_label = doc_path.stem.strip()
                by_doc = repo_projects.get_project_by_document(conn, cat.id, doc_label)
                chosen_name = ((project_name or "").strip() if len(picked) == 1 else "") or doc_label
                conflict = repo_projects.get_project_by_name(conn, cat.id, chosen_name)
                if conflict is not None and (by_doc is None or conflict.id != by_doc.id):
                    raise UserError(
                        f"A project named {chosen_name!r} already exists in {cat.label} "
                        f"(source: {conflict.document_name or conflict.source}). Choose another name."
                    )

        schema = client_schema([a.attr_id for a in library])
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        ptag = profile_tag(settings, chosen_profile)
        run_tag = f"{stamp}_client_{ptag}{'_dry' if dry_run else ''}"
        run_dir = paths.run_log_dir("client", run_tag)
        run_dir.mkdir(parents=True, exist_ok=True)

        resolved_mock = _resolve_mock_dir(paths, chosen_profile, mock_dir)
        caller = Caller(paths, chosen_profile, "client", refresh=refresh, mock_dir=resolved_mock)
        verifier = verifier_for(
            settings,
            paths,
            chosen_profile,
            verify=verify,
            refresh=refresh,
            mock_dir=resolved_mock,
        )

        ui.say(
            f"Profile: {chosen_profile.name} ({chosen_profile.provider}, {chosen_profile.model or '-'})"
            + (", DRY RUN" if dry_run else "")
        )
        ui.say(f"Category: {cat.label} ({len(library)} Library attributes, {len(product_models)} products)")
        if cloud:
            ui.say(f"REMINDER: these PDFs go to {chosen_profile.provider} – they must already be redacted.")
        elif chosen_profile.provider == "ollama":
            ui.say(
                "NOTE: local models have not been validated for client mapping – review every row carefully."
            )
        if verifier is not None:
            ui.say(
                f"Verifier: {verifier.profile.name} ({verifier.profile.model or verifier.profile.provider}) "
                "checks every unflagged row against its wording"
            )
        ui.say(f"{len(picked)} document(s) in {folder}\n")

        all_rows: list[list[object]] = []
        review_rows: list[list[object]] = []
        summary: list[str] = []
        saved_projects: list[Project] = []
        failed: list[tuple[str, str]] = []
        skipped_list: list[str] = list(skipped_names)
        prompt_written = False
        stopped = False
        halted: str | None = None
        all_warnings: list[tuple[str, str]] = []

        for idx, doc_path in enumerate(picked):
            if ui.cancelled():
                stopped = True
                line = f"STOPPED by the user – {len(picked) - idx} document(s) not mapped, from {doc_path.stem}."
                ui.say("\n" + line)
                summary.append(line)
                break

            ui.progress(idx, len(picked), doc_path.stem)
            label = doc_path.stem.strip()
            tag = f"[{label}]"
            existing_proj = (
                repo_projects.get_project_by_document(conn, cat.id, label)
                if not dry_run and not recheck
                else None
            )
            if existing_proj is not None:
                ov_count, hand_count = repo_requirements.project_remap_impact(conn, existing_proj.id)
                if ov_count or hand_count:
                    warn_text = (
                        f"WARNING: re-mapping {existing_proj.name!r} will replace {ov_count} reviewer "
                        f"override(s) and {hand_count} hand-checked requirement(s)."
                    )
                    ui.say(tag, warn_text)
                    if not ui.confirm(f"{warn_text} Replace them? [y/N]"):
                        ui.say(tag, "Skipped – kept existing overrides and hand-checked requirements.")
                        summary.append(f"{label}: SKIPPED – kept existing overrides and hand-checked requirements.")
                        skipped_list.append(label)
                        continue
            typed = is_typed_doc(doc_path)
            blanks: list[int] = []

            if typed:
                try:
                    pdf_text = doc_path.read_text(encoding="utf-8-sig")
                except (UnicodeDecodeError, OSError) as exc:
                    reason = (
                        f"{doc_path.name}: not valid UTF-8 text – save the file as UTF-8 and try again ({exc})."
                        if isinstance(exc, UnicodeDecodeError)
                        else f"{doc_path.name}: could not read file ({exc})."
                    )
                    ui.say(tag, "FAILED:", reason)
                    summary.append(f"{label}: FAILED – {reason}")
                    failed.append((label, reason))
                    continue
                if not pdf_text.strip():
                    msg = "FAILED: the typed requirements are empty"
                    ui.say(tag, msg)
                    summary.append(f"{label}: {msg}")
                    failed.append((label, "the typed requirements are empty"))
                    continue
                text_mode, size_warning = True, ""
            else:
                if cloud and not redaction_mark(doc_path):
                    ui.say(
                        tag,
                        "WARNING: this PDF wasn't produced by `redact` – make sure it is redacted "
                        "before it goes to the cloud.",
                    )
                try:
                    pdf_text = pdf_to_text(doc_path)
                except (NoTextLayer, UnreadablePDF) as exc:
                    ui.say(tag, "FAILED:", exc)
                    summary.append(f"{label}: FAILED – {exc}")
                    failed.append((label, str(exc)))
                    continue

                blanks = blank_pages(doc_path)
                if blanks:
                    ui.say(
                        tag,
                        f"WARNING: page(s) {', '.join(map(str, blanks))} have almost no text – probably scanned. "
                        "Requirements on them are NOT mapped and the coverage check can't see them.",
                    )
                text_mode, size_warning = send_as_text(chosen_profile, doc_path)

            if size_warning:
                ui.say(tag, "WARNING:", size_warning)

            prompt = build_client_prompt(cat.label, library, text_mode=text_mode)
            if not prompt_written:
                (run_dir / f"{run_tag}_prompt_example.txt").write_text(prompt, encoding="utf-8")
                prompt_written = True

            doc = Doc(pdf=doc_path, text=pdf_text if text_mode else None)
            if text_mode and chosen_profile.provider == "ollama" and chosen_profile.num_ctx:
                est = estimate_tokens(prompt) + estimate_tokens(pdf_text) + 8000
                if est > chosen_profile.num_ctx:
                    ui.say(
                        tag,
                        f"WARNING: estimated {est} tokens needed but num_ctx is {chosen_profile.num_ctx} – "
                        "the input will probably be cut off. Raise num_ctx in settings.toml.",
                    )

            started_at = db.now_iso()
            try:
                reply, from_cache, cache_path = caller.get(
                    doc_path, prompt, schema, doc, text_mode=text_mode
                )
            except ProviderError as exc:
                ui.say(tag, "FAILED:", exc)
                summary.append(f"{label}: FAILED – {exc}")
                failed.append((label, str(exc)))
                if exc.fatal:
                    halted = str(exc)
                    if idx + 1 < len(picked):
                        line = (
                            f"STOPPED – {len(picked) - idx - 1} more document(s) not tried: "
                            "fix the problem above and run again."
                        )
                        ui.say("\n" + line)
                        summary.append(line)
                    break
                continue

            for warning in reply.warnings:
                ui.say(tag, "WARNING:", warning)

            try:
                doc_idx = DocText([pdf_text] if typed else pdf_texts(doc_path))
                res = validate_client(parse_ai_json(reply.raw), library, doc_idx, product_models)
            except BadOutput as exc:
                bad_path = quarantine(cache_path)
                prefix = "AI reply was cut off (incomplete) – " if reply.incomplete else ""
                msg = f"FAILED: {prefix}{exc} (raw reply kept in {bad_path})"
                ui.say(tag, msg)
                summary.append(f"{label}: {msg}")
                failed.append((label, f"{prefix}{exc} (raw reply kept in {bad_path})"))
                if reply.incomplete:
                    cut_msg = (
                        "AI reply was cut off (incomplete) – increase output token / context limit "
                        "or use a larger model."
                    )
                    warn_row = [label, "(warning)", "", "", "", "", "", "", "", "", cut_msg]
                    all_rows.append(warn_row)
                    review_rows.append(warn_row)
                    all_warnings.append((label, cut_msg))
                continue

            saved_existing_reqs = (
                repo_requirements.list_requirements(conn, existing_proj.id)
                if existing_proj is not None
                else []
            )
            if not dry_run and not recheck and existing_proj is not None and saved_existing_reqs:
                if reply.incomplete:
                    bad_path = quarantine(cache_path)
                    cut_reason = (
                        f"AI reply was cut off (incomplete) – kept {len(saved_existing_reqs)} saved "
                        f"requirement(s) and stage {existing_proj.stage!r} (raw reply kept in {bad_path})"
                    )
                    ui.say(tag, "FAILED:", cut_reason)
                    summary.append(f"{label}: FAILED – {cut_reason}")
                    failed.append((label, cut_reason))
                    warn_row = [label, "(warning)", "", "", "", "", "", "", "", "", cut_reason]
                    all_rows.append(warn_row)
                    review_rows.append(warn_row)
                    all_warnings.append((label, cut_reason))
                    continue
                if not res.rows:
                    bad_path = quarantine(cache_path)
                    empty_reason = (
                        f"AI reply returned no requirement rows – kept {len(saved_existing_reqs)} saved "
                        f"requirement(s) and stage {existing_proj.stage!r} (raw reply kept in {bad_path})"
                    )
                    ui.say(tag, "FAILED:", empty_reason)
                    summary.append(f"{label}: FAILED – {empty_reason}")
                    failed.append((label, empty_reason))
                    warn_row = [label, "(warning)", "", "", "", "", "", "", "", "", empty_reason]
                    all_rows.append(warn_row)
                    review_rows.append(warn_row)
                    all_warnings.append((label, empty_reason))
                    continue

            if not dry_run and not recheck and reply.incomplete and not res.rows:
                bad_path = quarantine(cache_path)
                cut_empty = f"AI reply was cut off (incomplete) with no rows – project not saved (kept in {bad_path})"
                ui.say(tag, "FAILED:", cut_empty)
                summary.append(f"{label}: FAILED – {cut_empty}")
                failed.append((label, cut_empty))
                warn_row = [label, "(warning)", "", "", "", "", "", "", "", "", cut_empty]
                all_rows.append(warn_row)
                review_rows.append(warn_row)
                all_warnings.append((label, cut_empty))
                continue

            if reply.incomplete and res.rows:
                cut_flag = "AI reply was cut off (incomplete) – later requirements may be missing"
                for r in res.rows:
                    if cut_flag not in r.flags:
                        r.flags.append(cut_flag)

            v_flagged = 0
            if verifier is not None:
                v_flagged, v_warn = verifier.check_client(res, library, doc_path)
                if v_warn:
                    ui.say(tag, "WARNING:", v_warn)

            gaps = uncovered_lines(pdf_text, [r.wording for r in res.rows])

            for r in res.rows:
                row_line = [
                    label,
                    r.attr_id,
                    r.attribute,
                    r.check_type,
                    r.value if r.value is not None else "",
                    r.value2 if r.value2 is not None else "",
                    r.priority,
                    r.wording,
                    r.confidence,
                    r.note,
                    "; ".join(r.flags),
                ]
                all_rows.append(row_line)
                if r.flags:
                    review_rows.append(row_line)
            for m_id, m_detail, m_wording in res.merged:
                m_attr = attr_by_id[m_id].name if m_id in attr_by_id else "(Additional requirement)"
                merged_line = [
                    label,
                    f"{m_id} (merged)",
                    m_attr,
                    "",
                    "",
                    "",
                    "",
                    m_wording,
                    "",
                    m_detail,
                    f"duplicate row merged into {m_id} – check combined requirement wording",
                ]
                all_rows.append(merged_line)
                review_rows.append(merged_line)
            for page_no in blanks:
                gap_line = [
                    label,
                    "(not mapped)",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    f"page {page_no}",
                    "page has no text (scanned?) – read it and add its requirements by hand",
                ]
                all_rows.append(gap_line)
                review_rows.append(gap_line)
            for page_no, line_text in gaps:
                gap_line = [
                    label,
                    "(not mapped)",
                    "",
                    "",
                    "",
                    "",
                    "",
                    line_text,
                    "",
                    f"page {page_no}",
                    "no row covers this line – check whether it's a requirement the model skipped",
                ]
                all_rows.append(gap_line)
                review_rows.append(gap_line)
            if res.reference_given:
                ref_line = [
                    label,
                    "REF",
                    "Reference model",
                    "",
                    res.reference_given,
                    res.reference_model,
                    "",
                    "",
                    "",
                    "",
                    "; ".join(res.reference_flags),
                ]
                all_rows.append(ref_line)
                if res.reference_flags:
                    review_rows.append(ref_line)

            history_note = ""
            saved_proj: Project | None = None
            in_hash = sha_hex(doc_path.read_bytes(), n=64)
            variant = f"{chosen_profile.model}|{'text' if text_mode else 'file'}|web=False"
            p_hash = prompt_hash(prompt, schema, variant)
            if dry_run:
                with db.transaction(conn):
                    db.record_run(
                        conn,
                        command="client (dry-run)",
                        category_id=cat.id,
                        target=doc_path.name,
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
            else:
                ref_prod = product_by_model.get(res.reference_model) if res.reference_model else None
                ref_note = (
                    "CHECK: " + "; ".join(res.reference_flags)
                    if (res.reference_given and res.reference_flags)
                    else ""
                )
                can_be_checked = (
                    not reply.incomplete
                    and not res.flagged
                    and not ref_note
                    and (bool(res.rows) or (res.no_requirements and bool(res.reference_model)))
                )
                stage = "checked" if can_be_checked else "mapped"
                source_kind = "text" if typed else "pdf"
                try:
                    rel_path = doc_path.relative_to(paths.root).as_posix()
                except ValueError:
                    rel_path = doc_path.name
                received_date = dt.date.today().isoformat()
                inserts = _build_requirement_inserts(res.rows, attr_by_id)

                with db.transaction(conn):
                    existing_proj = repo_projects.get_project_by_document(conn, cat.id, label)
                    if recheck and existing_proj is not None:
                        _, history_note = repo_requirements.recheck_project_requirements(
                            conn,
                            existing_proj.id,
                            inserts,
                            model_label=chosen_profile.model or chosen_profile.name,
                            new_ref_id=ref_prod.id if ref_prod is not None else None,
                            new_ref_note=ref_note,
                            who=who,
                        )
                        saved_proj = repo_projects.get_project(conn, existing_proj.id)
                    elif existing_proj is not None:
                        saved_proj = repo_projects.update_project_mapping(
                            conn,
                            existing_proj.id,
                            source=source_kind,
                            redacted_rel_path=rel_path,
                            received=received_date,
                            reference_product_id=ref_prod.id if ref_prod is not None else None,
                            reference_note=ref_note,
                            library_version=cat.library_version,
                            stage=stage,
                            prepared_by=prepared_by,
                            who=who,
                        )
                        _, history_note = repo_requirements.replace_project_requirements(
                            conn,
                            saved_proj.id,
                            inserts,
                            who=who,
                            why=f"Re-mapped client document ({doc_path.name})",
                        )
                    else:
                        chosen_name = (project_name or label).strip()
                        saved_proj = repo_projects.create_project(
                            conn,
                            category_id=cat.id,
                            name=chosen_name,
                            source=source_kind,
                            prepared_by=prepared_by,
                            document_name=label,
                            redacted_rel_path=rel_path,
                            received=received_date,
                            reference_product_id=ref_prod.id if ref_prod is not None else None,
                            reference_note=ref_note,
                            library_version=cat.library_version,
                            stage=stage,
                        )
                        repo_requirements.replace_project_requirements(conn, saved_proj.id, inserts)
                        repo_projects.init_project_ticks(conn, saved_proj.id, cat.id)

                    db.record_run(
                        conn,
                        command="client",
                        category_id=cat.id,
                        target=doc_path.name,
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
                saved_projects.append(saved_proj)

            doc_warnings: list[str] = []
            if reply.incomplete:
                doc_warnings.append(
                    "AI reply was cut off (incomplete) – later requirements may be missing; check the document."
                )
            for w in (*reply.warnings, *res.warnings):
                if w and w not in doc_warnings:
                    doc_warnings.append(w)
            for w in doc_warnings:
                warn_row = [label, "(warning)", "", "", "", "", "", "", "", "", w]
                all_rows.append(warn_row)
                review_rows.append(warn_row)
                all_warnings.append((label, w))

            msg = (
                f"{len(res.rows)} requirement row(s), {len(res.flagged)} to check"
                + (f" ({v_flagged} by the verifier)" if v_flagged else "")
                + f", {len(gaps)} requirement-like line(s) not mapped"
                + (f", {len(res.merged)} duplicate(s) merged" if res.merged else "")
                + (f", dropped: {'; '.join(res.dropped)}" if res.dropped else "")
            )
            if res.reference_given:
                msg += (
                    f"\n    reference model: {res.reference_given!r} → "
                    + (f"REF = {res.reference_model!r}" if res.reference_model else "left empty")
                    + (f" ({'; '.join(res.reference_flags)})" if res.reference_flags else "")
                )
            if res.no_requirements:
                msg += "\n    the document only names a product – Compliance uses the Reference model's specs."
            for w in doc_warnings:
                msg += f"\n    WARNING: {w}"
            if from_cache:
                msg += " [from cache]"
            else:
                t_info = timing_text(reply.timing)
                msg += (
                    f" [{reply.seconds}s"
                    + (f" ({t_info})" if t_info else "")
                    + f", {reply.input_tokens}+{reply.output_tokens} tokens, ${reply.cost_usd}]"
                )
            if saved_proj is not None:
                msg += f"\n    → project #{saved_proj.id}: {saved_proj.name} ({saved_proj.stage})"
            if history_note:
                msg += f"\n    history: {history_note}"
            ui.say(tag, msg)
            summary.append(f"{label}: {msg}")

        hdr = [
            "Document",
            "ID",
            "Attribute",
            "Check",
            "Value",
            "Value 2",
            "Priority",
            "Client wording",
            "Confidence",
            "Note",
            "Why it needs checking",
        ]
        rows_csv = _write_csv(run_dir / f"{run_tag}_rows.csv", hdr, all_rows)
        review_csv = _write_csv(run_dir / f"{run_tag}_review.csv", hdr, review_rows)
        summary_txt = run_dir / f"{run_tag}_summary.txt"
        summary_txt.write_text("\n".join(summary), encoding="utf-8")

        ui.progress(len(picked), len(picked))
        ui.say()
        ui.say(f"Rows report:   {ui.output_file('rows', rows_csv)}")
        ui.say(f"Review report: {ui.output_file('review', review_csv)}  ({len(review_rows)} row(s) to check)")

        return MapClientResult(
            projects=tuple(saved_projects),
            skipped=tuple(skipped_list),
            failed=tuple(failed),
            to_check=len(review_rows),
            stopped=stopped,
            halted=halted,
            rows_csv=rows_csv,
            review_csv=review_csv,
            summary_txt=summary_txt,
            warnings=tuple(all_warnings),
        )
    finally:
        conn.close()
