"""Datasheet import pipeline: PDFs -> AI extraction -> validation -> SQLite (``specs``).

# ported from legacy specs_cmd.py
"""

from __future__ import annotations

import csv
import errno
import gc
import io
import os
import re
import shutil
import sqlite3
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Mapping, Sequence

from compliance_agent import db, ui
from compliance_agent.config import ProfileConfig, Settings, load_settings, resolve_profile
from compliance_agent.db import repo_categories, repo_library, repo_products, repo_specs
from compliance_agent.llm.cache import Caller, quarantine, sha_hex
from compliance_agent.llm.prompts import build_specs_prompt, prompt_hash
from compliance_agent.llm.providers import Doc, ProviderError, timing_text
from compliance_agent.llm.schemas import specs_schema
from compliance_agent.llm.verify import verifier_for
from compliance_agent.paths import DataPaths, resolve_paths
from compliance_agent.pdf.text import NoTextLayer, UnreadablePDF, blank_pages, estimate_tokens, pdf_texts, pdf_to_text
from compliance_agent.services.categories import datasheet_pdfs
from compliance_agent.ui import UserError
from compliance_agent.validate.keywords import BadOutput, parse_ai_json
from compliance_agent.validate.quotes import DocText
from compliance_agent.validate.specs import legacy_review_label, validate_specs


@dataclass(frozen=True)
class ImportSpecsResult:
    """Typed summary returned by ``import_specs``."""

    imported: tuple[str, ...]
    skipped: tuple[str, ...]
    failed: tuple[tuple[str, str], ...]
    pending_count: int
    stopped: bool
    halted: str | None
    rows_csv: Path
    review_csv: Path


def send_as_text(profile: ProfileConfig, pdf: Path) -> tuple[bool, str]:
    """Return ``(use_text_mode, warning)`` checking ``max_file_mb`` for cloud file mode."""
    if profile.pdf_mode == "text":
        return True, ""
    limit = float(profile.max_file_mb or 20)
    mb = pdf.stat().st_size / 1e6
    if mb > limit:
        return True, (
            f"{pdf.name} is {mb:.0f} MB (over max_file_mb = {limit:g}) – sending the extracted "
            "text instead of the file."
        )
    return False, ""


def profile_tag(settings: Settings, profile: ProfileConfig) -> str:
    """Return e.g. ``'openai'`` or ``'local-qwen3-8b'`` when ``--model`` overrides the default."""
    configured = settings.get_profile(profile.name).model
    if not profile.model or profile.model == configured:
        return profile.name
    cleaned = re.sub(r"[^A-Za-z0-9.]+", "-", profile.model).strip("-")
    return f"{profile.name}-{cleaned}"


def find_datasheet(paths: DataPaths, slug: str, model: str) -> Path | None:
    """Locate ``<model>.pdf`` under ``datasheets/<slug>`` (including brand subfolders & ``processed``)."""
    want = model.strip().casefold()
    ds_root = paths.category_datasheets(slug)
    for root in (ds_root, ds_root / "processed"):
        if root.exists():
            for pdf in sorted(root.rglob("*")):
                if pdf.is_file() and pdf.suffix.lower() == ".pdf" and pdf.stem.strip().casefold() == want:
                    return pdf
    return None


def _pdf_page_count(pdf: Path) -> int:
    try:
        raw = pdf.read_bytes()
    except OSError:
        return 0
    try:
        import pymupdf

        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            return len(doc)
    except Exception:
        try:
            from pypdf import PdfReader

            return len(PdfReader(io.BytesIO(raw)).pages)
        except Exception:
            return 0


def _write_csv(path: Path, header: Sequence[str], rows: Sequence[Sequence[object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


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


def _norm_folder(s: str) -> str:
    return "".join(ch for ch in s.casefold() if ch.isalnum())


def _safe_folder(s: str) -> str:
    return "".join("_" if ch in '<>:"/\\|?*' else ch for ch in s).strip().rstrip(". ")


def brand_moves(
    folder: Path,
    pdfs: Sequence[Path],
    brands: Mapping[Path, str],
) -> tuple[list[tuple[Path, Path, bool]], list[str]]:
    """Plan moves for loose datasheets into brand subfolders (D27). Never renames."""
    subdirs = {_norm_folder(d.name): d for d in folder.iterdir() if d.is_dir()} if folder.exists() else {}
    moves: list[tuple[Path, Path, bool]] = []
    notes: list[str] = []
    for pdf in pdfs:
        brand = (brands.get(pdf) or "").strip()
        if not pdf.exists():
            continue
        if pdf.parent != folder:
            if brand and brand.casefold() != "not stated" and _norm_folder(pdf.parent.name) != _norm_folder(brand):
                notes.append(f"{pdf.relative_to(folder)}: the datasheet says brand {brand!r} – left where it is")
            continue
        if not brand or brand.casefold() == "not stated" or not _safe_folder(brand):
            notes.append(f"{pdf.name}: no brand found – left where it is")
            continue
        dest_dir = subdirs.get(_norm_folder(brand))
        is_new = dest_dir is None
        if is_new:
            dest_dir = folder / _safe_folder(brand)
            subdirs[_norm_folder(brand)] = dest_dir
        if (dest_dir / pdf.name).exists():
            notes.append(f"{pdf.name}: {dest_dir.name}\\{pdf.name} already exists – left where it is")
            continue
        moves.append((pdf, dest_dir / pdf.name, is_new))
    return moves, notes


def _move_datasheet_with_db(
    src: Path,
    dest: Path,
    *,
    paths: DataPaths | None,
    conn,
    category_id: int | None,
) -> None:
    """Move a datasheet file and update its DB ``rel_path`` so both succeed or neither does (X-03)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.move(str(src), str(dest))

    if conn is None or paths is None or category_id is None:
        return
    try:
        rel_new = dest.relative_to(paths.root).as_posix()
        rel_old = src.relative_to(paths.root).as_posix()
    except ValueError:
        return
    try:
        with db.transaction(conn):
            repo_products.relocate_datasheet_path(
                conn,
                category_id=category_id,
                old_rel_path=rel_old,
                new_rel_path=rel_new,
            )
    except Exception:
        if dest.exists() and not src.exists():
            try:
                os.replace(dest, src)
            except OSError:
                try:
                    shutil.move(str(dest), str(src))
                except OSError:
                    pass
        raise


def offer_brand_folders(
    folder: Path,
    pdfs: Sequence[Path],
    brands: Mapping[Path, str],
    *,
    paths: DataPaths | None = None,
    conn=None,
    category_id: int | None = None,
) -> int:
    """Prompt the user (y/N) to move loose datasheets into brand folders; updates DB ``rel_path``."""
    moves, notes = brand_moves(folder, pdfs, brands)
    if not moves:
        for n in notes:
            ui.say("note:", n)
        return 0

    ui.say(f"\nBrand folders – {len(moves)} datasheet(s) in {folder.name}\\ are not in a brand folder yet:")
    new_dirs: set[Path] = set()
    for src, dest, is_new in moves:
        suffix = "   (new folder)" if is_new and dest.parent not in new_dirs else ""
        ui.say(f"    {src.name:45} → {dest.parent.name}\\{suffix}")
        if is_new:
            new_dirs.add(dest.parent)
    for n in notes:
        ui.say("    note:", n)

    if not ui.confirm("Move them? Files are only moved, never renamed; the database keeps their specs. [y/N]"):
        ui.say("Left where they are.")
        return 0

    done = 0
    for src, dest, _ in moves:
        try:
            _move_datasheet_with_db(
                src,
                dest,
                paths=paths,
                conn=conn,
                category_id=category_id,
            )
            done += 1
        except (OSError, sqlite3.Error, UserError) as exc:
            ui.say(f"    could not move {src.name}: {exc}")
    ui.say(f"Moved {done} of {len(moves)}.")
    return done


def import_specs(
    category: str,
    *,
    input_dir: Path | str | None = None,
    profile: str | None = None,
    model: str | None = None,
    only: str | None = None,
    dry_run: bool = False,
    refresh: bool = False,
    reread: bool = False,
    web: bool = False,
    verify: bool = False,
    move_processed: bool = False,
    offer_folders: bool = True,
    reference_only: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    mock_dir: Path | None = None,
) -> ImportSpecsResult:
    """Extract specifications from datasheet PDFs into SQLite (one PDF per AI call)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)
    chosen_profile = resolve_profile(settings, profile, model)

    if web and chosen_profile.provider == "ollama":
        raise UserError("--web only works with a cloud profile.")
    if reread and not dry_run:
        raise UserError("--reread only works with --dry-run (delete a product first to re-import it).")

    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
        if not library:
            raise UserError(f"The Library of {cat.label!r} is empty – add attributes before importing datasheets.")

        ds_folder = Path(input_dir) if input_dir is not None else paths.category_datasheets(cat.slug)
        processed_dir = ds_folder / "processed"
        pdfs = datasheet_pdfs(ds_folder, processed_dir)

        only_set = [x.strip().casefold() for x in str(only or "").split(";") if x.strip()]
        if only_set:
            pdfs = [p for p in pdfs if p.stem.strip().casefold() in only_set]
        if reread and only_set:
            have = {p.stem.strip().casefold() for p in pdfs}
            for item in only_set:
                if item not in have:
                    found = find_datasheet(paths, cat.slug, item)
                    if found is not None:
                        pdfs.append(found)
        if not pdfs:
            raise UserError(f"No PDFs found in {ds_folder} (or its subfolders).")

        compact = bool(chosen_profile.compact)
        schema = specs_schema([a.attr_id for a in library], compact=compact)
        attr_name = {a.attr_id: a.name for a in library}
        attr_db_id = {a.attr_id: a.id for a in library}

        existing_products = repo_products.list_products(conn, cat.id, include_deleted=False)
        existing_models = {p.product.model.casefold() for p in existing_products}
        listed_brand = {p.product.model.casefold(): p.product.brand for p in existing_products}

        if reference_only and not only_set:
            candidates = (
                pdfs
                if reread
                else [p for p in pdfs if p.stem.strip().casefold() not in existing_models]
            )
            if len(candidates) > 1:
                raise UserError(
                    "Multiple new datasheets matched – pass --only \"<model>\" with --reference-only "
                    "so stocked products are not marked reference-only by mistake."
                )

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_tag = f"{stamp}_specs_{profile_tag(settings, chosen_profile)}{'_dry' if dry_run else ''}"
        run_dir = paths.run_log_dir("specs", run_tag)

        resolved_mock = _resolve_mock_dir(paths, chosen_profile, mock_dir)
        caller = Caller(
            paths,
            chosen_profile,
            "specs",
            refresh=refresh,
            web=web,
            mock_dir=resolved_mock,
        )
        verifier = verifier_for(
            settings,
            paths,
            chosen_profile,
            verify=verify,
            refresh=refresh,
            mock_dir=resolved_mock,
        )

        all_rows: list[list[object]] = []
        review_rows: list[list[object]] = []
        summary: list[str] = []
        imported_pdfs: list[Path] = []
        imported_names: list[str] = []
        skipped_names: list[str] = []
        failed: list[tuple[str, str]] = []
        brands: dict[Path, str] = {}
        not_stated: dict[str, list[str]] = {}
        prompt_written = False
        checked = 0
        stopped = False
        halted: str | None = None

        default_text = chosen_profile.pdf_mode == "text"
        ui.say(
            f"Profile: {chosen_profile.name} ({chosen_profile.provider}, {chosen_profile.model}), "
            f"input: {'text' if default_text else 'PDF file'}"
            + (", web search ON" if web else "")
            + (", short output" if compact else "")
            + (", reference-only" if reference_only else "")
            + (", DRY RUN" if dry_run else "")
        )
        ui.say(f"Category: {cat.label} ({cat.slug})")
        if verifier is not None:
            ui.say(f"Verifier: {verifier.profile.name} ({verifier.profile.model}) checks every Auto row")
        if not any(a.keywords for a in library):
            ui.say("NOTE: Library Keywords/Exclude/Mapping are empty – wrong-attribute checks are off.")
        if not cat.is_reviewed:
            ui.say(
                "NOTE: Library HAS NOT BEEN REVIEWED yet – `specs` runs anyway so you can spot wording issues; "
                "projects remain blocked until the Library is marked reviewed.\n"
            )
        ui.say(f"{len(pdfs)} PDF(s) in {ds_folder}\n")

        for idx, pdf in enumerate(pdfs):
            if ui.cancelled():
                stopped = True
                line = f"STOPPED by the user – {len(pdfs) - idx} PDF(s) not read, from {pdf.stem}."
                ui.say("\n" + line)
                summary.append(line)
                break

            ui.progress(idx, len(pdfs), pdf.stem)
            model_name = pdf.stem.strip()
            tag = f"[{model_name}]"

            if model_name.casefold() in existing_models and not reread:
                brands[pdf] = listed_brand.get(model_name.casefold(), "")
                msg = "SKIPPED: already in catalogue. Delete the product first to re-import it."
                ui.say(tag, msg)
                summary.append(f"{model_name}: {msg}")
                skipped_names.append(model_name)
                continue

            text_mode, size_warning = send_as_text(chosen_profile, pdf)
            if size_warning:
                ui.say(tag, "WARNING:", size_warning)
            try:
                blanks = blank_pages(pdf)
            except UnreadablePDF as exc:
                ui.say(tag, "FAILED:", exc)
                summary.append(f"{model_name}: FAILED – {exc}")
                failed.append((model_name, str(exc)))
                continue
            if blanks:
                ui.say(
                    tag,
                    f"WARNING: page(s) {', '.join(map(str, blanks))} have almost no text – probably scanned or "
                    "images. Specs on them can't be quote-checked.",
                )

            prompt = build_specs_prompt(
                cat.label,
                library,
                model_name,
                text_mode=text_mode,
                compact=compact,
            )
            if not prompt_written:
                run_dir.mkdir(parents=True, exist_ok=True)
                (run_dir / f"{run_tag}_prompt_example.txt").write_text(prompt, encoding="utf-8")
                prompt_written = True

            try:
                pdf_text: str | None = pdf_to_text(pdf)
            except UnreadablePDF as exc:
                ui.say(tag, "FAILED:", exc)
                summary.append(f"{model_name}: FAILED – {exc}")
                failed.append((model_name, str(exc)))
                continue
            except NoTextLayer as exc:
                if text_mode:
                    ui.say(tag, "FAILED:", exc)
                    summary.append(f"{model_name}: FAILED – {exc}")
                    failed.append((model_name, str(exc)))
                    continue
                pdf_text = None
                ui.say(
                    tag,
                    "WARNING: no text layer, so quotes can't be checked – every stated value will be Pending.",
                )

            doc = Doc(pdf=pdf, text=pdf_text if text_mode else None)
            if text_mode and doc.text is not None:
                est = estimate_tokens(prompt) + estimate_tokens(doc.text) + 3000
                if chosen_profile.provider == "ollama" and chosen_profile.num_ctx and est > chosen_profile.num_ctx:
                    ui.say(
                        tag,
                        f"WARNING: estimated {est} tokens needed but num_ctx is {chosen_profile.num_ctx} – "
                        "the input will probably be cut off. Raise num_ctx in settings.toml.",
                    )

            started_at = db.now_iso()
            try:
                reply, from_cache, cache_path = caller.get(
                    pdf, prompt, schema, doc, text_mode=text_mode
                )
            except ProviderError as exc:
                ui.say(tag, "FAILED:", exc)
                summary.append(f"{model_name}: FAILED – {exc}")
                failed.append((model_name, str(exc)))
                if exc.fatal:
                    halted = str(exc)
                    left = [q for q in pdfs[idx + 1 :] if q.stem.strip().casefold() not in existing_models]
                    if left:
                        line = f"STOPPED – {len(left)} more PDF(s) not tried: fix the problem above and import again."
                        ui.say("\n" + line)
                        summary.append(line)
                    break
                continue

            for w in reply.warnings:
                ui.say(tag, "WARNING:", w)

            if reply.incomplete:
                bad_path = quarantine(cache_path)
                cut_msg = (
                    f"AI reply was cut off (incomplete) – product not added; you can run `specs` again "
                    f"(raw reply kept in {bad_path})"
                )
                ui.say(tag, "FAILED:", cut_msg)
                summary.append(f"{model_name}: FAILED – {cut_msg}")
                failed.append((model_name, cut_msg))
                continue

            try:
                doc_idx = DocText(pdf_texts(pdf)) if pdf_text else None
                res = validate_specs(
                    model_name,
                    parse_ai_json(reply.raw),
                    library,
                    doc=doc_idx,
                    web=web,
                )
            except BadOutput as exc:
                bad_path = quarantine(cache_path)
                msg = f"FAILED: {exc} (raw reply kept in {bad_path})"
                ui.say(tag, msg)
                summary.append(f"{model_name}: {msg}")
                failed.append((model_name, f"{exc} (raw reply kept in {bad_path})"))
                continue

            brands[pdf] = res.brand
            v_flagged = 0
            if verifier is not None:
                v_flagged, v_warn = verifier.check_specs(res, library, pdf)
                if v_warn:
                    ui.say(tag, "WARNING:", v_warn)

            in_hash = sha_hex(pdf.read_bytes(), n=64)
            variant = f"{chosen_profile.model}|{'text' if text_mode else 'file'}|web={web}"
            p_hash = prompt_hash(prompt, schema, variant)
            stated = sum(1 for row in res.rows if row.stated)

            if stated == 0:
                warn_msg = (
                    "no stated specifications were found in the datasheet – product was not added "
                    "(check the PDF is not blank or for the wrong category)."
                )
                ui.say(tag, "WARNING:", warn_msg)
                summary.append(f"{model_name}: WARNING – {warn_msg}")
                failed.append((model_name, warn_msg))
                with db.transaction(conn):
                    db.record_run(
                        conn,
                        command="specs (dry-run)" if dry_run else "specs",
                        category_id=cat.id,
                        target=model_name,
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
                for row in res.rows:
                    rv_label = legacy_review_label(row.review)
                    reasons_str = "; ".join(row.reasons)
                    all_rows.append([
                        row.model,
                        row.attr_id,
                        attr_name.get(row.attr_id, ""),
                        row.value_text,
                        row.source,
                        row.quote,
                        rv_label,
                        reasons_str,
                    ])
                    if row.review == "pending":
                        review_rows.append([
                            row.model,
                            row.attr_id,
                            attr_name.get(row.attr_id, ""),
                            row.value_text,
                            row.source,
                            row.quote,
                            reasons_str,
                        ])
                continue

            if dry_run:
                with db.transaction(conn):
                    db.record_run(
                        conn,
                        command="specs (dry-run)",
                        category_id=cat.id,
                        target=model_name,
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
                try:
                    rel_path = pdf.relative_to(paths.root).as_posix()
                except ValueError:
                    rel_path = pdf.name
                notes = f"Imported by script – {chosen_profile.name} / {chosen_profile.model or chosen_profile.provider}"
                if res.configuration:
                    notes += f" | Compared at: {res.configuration}"

                with db.transaction(conn):
                    ds_row = repo_products.upsert_datasheet(
                        conn,
                        category_id=cat.id,
                        rel_path=rel_path,
                        file_name=pdf.name,
                        sha256=in_hash,
                        pages=_pdf_page_count(pdf),
                        blank_pages=",".join(map(str, blanks)),
                    )
                    run_id = db.record_run(
                        conn,
                        command="specs",
                        category_id=cat.id,
                        target=model_name,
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
                    prod = repo_products.create_product(
                        conn,
                        category_id=cat.id,
                        model=model_name,
                        brand=res.brand,
                        configuration=res.configuration,
                        notes=notes,
                        current_datasheet_id=ds_row.id,
                        status="reference_only" if reference_only else "stocked",
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=prod.id,
                        rows=res.rows,
                        attr_id_to_db=attr_db_id,
                        datasheet_id=ds_row.id,
                        run_id=run_id,
                    )

                imported_pdfs.append(pdf)
                imported_names.append(model_name)

            existing_models.add(model_name.casefold())

            for row in res.rows:
                rv_label = legacy_review_label(row.review)
                reasons_str = "; ".join(row.reasons)
                all_rows.append([
                    row.model,
                    row.attr_id,
                    attr_name.get(row.attr_id, ""),
                    row.value_text,
                    row.source,
                    row.quote,
                    rv_label,
                    reasons_str,
                ])
                if row.review == "pending":
                    review_rows.append([
                        row.model,
                        row.attr_id,
                        attr_name.get(row.attr_id, ""),
                        row.value_text,
                        row.source,
                        row.quote,
                        reasons_str,
                    ])
                if not row.stated:
                    not_stated.setdefault(row.attr_id, []).append(model_name)

            checked += 1
            stated = sum(1 for row in res.rows if row.stated)
            line = (
                f"{'would add' if dry_run else 'added'} {len(res.rows)} rows"
                f"{' (' + res.brand + ')' if res.brand else ''}: {stated} stated, {len(res.pending)} Pending"
                f" ({len(res.quote_failures)} failed the quote check"
                f"{f', {len(res.attribute_flags)} possible wrong attribute' if res.attribute_flags else ''}"
                f"{f', {v_flagged} by the verifier' if v_flagged else ''})"
                f"{f', {len(res.config_rows)} Auto (config)' if res.config_rows else ''}"
                f"{f', {len(res.missing)} missing from reply' if res.missing else ''}"
                f"{f', dropped: ' + ', '.join(res.dropped) if res.dropped else ''}"
                + (
                    " [from cache]"
                    if from_cache
                    else f" [{reply.seconds}s, {reply.input_tokens}+{reply.output_tokens} tokens, ${reply.cost_usd}]"
                )
            )
            if reply.timing and not from_cache:
                line += f"\n    time split: {timing_text(reply.timing, reply.input_tokens, reply.output_tokens)}"
            if res.configuration:
                line += f"\n    compared at: {res.configuration}"
            if res.ai_model_name and res.ai_model_name.casefold() != model_name.casefold():
                line += f"\n    note: the model called it {res.ai_model_name!r} – stored as {model_name!r} (file name)"
            ui.say(tag, line)
            summary.append(f"{model_name}: {line}")

        if checked >= 2:
            never = [a.attr_id for a in library if len(not_stated.get(a.attr_id, [])) == checked]
            if never:
                line = (
                    f"Not stated by any of the {checked} datasheets ({len(never)} attribute(s)) – check the Library "
                    "wording, or accept that datasheets rarely publish it: "
                    + ", ".join(f"{aid} {attr_name.get(aid, '')}" for aid in never)
                )
                ui.say("\n" + line)
                summary.append(line)

        rows_csv = _write_csv(
            run_dir / f"{run_tag}_rows.csv",
            ["Model", "ID", "Attribute", "Value", "Source", "Quote", "Review", "Reasons"],
            all_rows,
        )
        review_csv = _write_csv(
            run_dir / f"{run_tag}_review.csv",
            ["Model", "ID", "Attribute", "Value", "Source", "Quote", "Why it needs checking"],
            review_rows,
        )

        if not dry_run and move_processed and imported_pdfs:
            processed_dir.mkdir(parents=True, exist_ok=True)
            for pdf in imported_pdfs:
                try:
                    sub = pdf.parent.relative_to(ds_folder)
                except ValueError:
                    sub = Path()
                (processed_dir / sub).mkdir(parents=True, exist_ok=True)
                dest = processed_dir / sub / pdf.name
                _move_datasheet_with_db(
                    pdf,
                    dest,
                    paths=paths,
                    conn=conn,
                    category_id=cat.id,
                )

        if offer_folders and not dry_run and not move_processed and not reread:
            offer_brand_folders(
                ds_folder,
                pdfs,
                brands,
                paths=paths,
                conn=conn,
                category_id=cat.id,
            )

        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / f"{run_tag}_summary.txt").write_text("\n".join(summary), encoding="utf-8")
        ui.progress(len(pdfs), len(pdfs))
        ui.say()
        ui.say(f"Rows report:   {ui.output_file('rows', rows_csv)}")
        ui.say(f"Review report: {ui.output_file('review', review_csv)}  ({len(review_rows)} Pending row(s))")

        return ImportSpecsResult(
            imported=tuple(imported_names),
            skipped=tuple(skipped_names),
            failed=tuple(failed),
            pending_count=len(review_rows),
            stopped=stopped,
            halted=halted,
            rows_csv=rows_csv,
            review_csv=review_csv,
        )
    finally:
        conn.close()


def _clear_exception_frames(exc: BaseException | None) -> None:
    """Clear traceback frame locals on ``exc`` and its chain so closed handles release on Windows."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if cur.__traceback__ is not None:
            traceback.clear_frames(cur.__traceback__)
        cur = cur.__cause__ or cur.__context__


def _unlink_if_exists(path: Path | None, *, exc: BaseException | None = None) -> tuple[bool, str]:
    """Delete ``path`` if present, releasing any lingering traceback/GC references on Windows."""
    if path is None or not path.is_file():
        return True, ""
    last_err = ""
    for attempt in range(4):
        try:
            path.unlink()
            return True, ""
        except FileNotFoundError:
            return True, ""
        except OSError as err:
            last_err = str(err)
            # Clear frames from the caught exception chain before GC so Windows releases file locks.
            _clear_exception_frames(exc)
            gc.collect()
            if attempt < 3:
                time.sleep(0.05)
    return False, last_err


def import_single_reference_datasheet(
    category: str,
    pdf_path: Path | str,
    *,
    profile: str | None = None,
    model: str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    mock_dir: Path | None = None,
) -> ImportSpecsResult:
    """Copy a single PDF and import it as ``reference_only``, removing the copy on failure/stop (CR-02).

    Keeping an unimported requested-product PDF inside ``datasheets/<slug>/`` would cause a later
    normal import to add that client-requested product as ``stocked``.
    """
    from compliance_agent.services.review import add_datasheets

    src = Path(pdf_path)
    add_res = add_datasheets(
        category,
        [src],
        data_dir=data_dir,
        location_file=location_file,
    )
    copied_pdf = add_res.added[0] if add_res.added else None
    if copied_pdf is None and add_res.skipped:
        name, reason = add_res.skipped[0]
        raise UserError(f"Skipped {name}: {reason}.")

    stem = copied_pdf.stem if copied_pdf is not None else src.stem
    try:
        imp = import_specs(
            category,
            profile=profile,
            model=model,
            only=stem,
            reference_only=True,
            offer_folders=False,
            data_dir=data_dir,
            location_file=location_file,
            mock_dir=mock_dir,
        )
    except BaseException as exc:
        removed, err = _unlink_if_exists(copied_pdf, exc=exc)
        if not removed and copied_pdf is not None:
            ui.say(
                f"WARNING: could not remove unimported datasheet {copied_pdf}: {err}. "
                "Delete it manually from datasheets\\ so a later import cannot add it as stocked."
            )
        raise

    if imp.failed or imp.stopped or not imp.imported:
        removed, err = _unlink_if_exists(copied_pdf)
        if copied_pdf is not None:
            if removed:
                ui.say(
                    f"Removed unimported datasheet {copied_pdf.name} from datasheets\\ "
                    "so a later import cannot add it as stocked."
                )
            else:
                ui.say(
                    f"WARNING: could not remove unimported datasheet {copied_pdf}: {err}. "
                    "Delete it manually from datasheets\\ so a later import cannot add it as stocked."
                )
    return imp
