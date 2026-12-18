"""Local redaction service for client requirement PDFs (``redact``).

# ported from legacy redact.py (cmd_redact)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from compliance_agent import db, ui
from compliance_agent.config import load_settings
from compliance_agent.db import repo_categories, repo_products
from compliance_agent.paths import resolve_paths
from compliance_agent.redact.redact import local_llm, redact_pdfs, redaction_mark
from compliance_agent.ui import UserError


@dataclass(frozen=True)
class RedactResult:
    """Typed summary returned by ``redact_client_pdfs``."""

    redacted: tuple[Path, ...]
    total_pdfs: int
    failed: tuple[tuple[str, str], ...] = ()


def redact_client_pdfs(
    category: str,
    names: Sequence[str] | None = None,
    *,
    input_dir: Path | None = None,
    use_llm: bool = False,
    profile: str | None = None,
    model: str | None = None,
    include_redacted: bool = False,
    refresh: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    mock_dir: Path | None = None,
) -> RedactResult:
    """Find identifying info, write previews, confirm, and output redacted client PDFs."""
    try:
        import pymupdf
    except ImportError as exc:
        raise UserError("`redact` needs PyMuPDF: pip install pymupdf") from exc

    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)

    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        products = repo_products.list_products(conn, cat.id, include_deleted=False)
    finally:
        conn.close()

    incoming = input_dir if input_dir is not None else paths.category_incoming(cat.slug)
    out_dir = paths.category_client_docs(cat.slug)
    review_dir = incoming / "review"

    if not incoming.exists():
        incoming.mkdir(parents=True, exist_ok=True)
        raise UserError(f"Created {incoming} – put the client's original PDFs there and run again.")

    pdfs = sorted(p for p in incoming.glob("*.pdf") if p.is_file())
    if not pdfs:
        raise UserError(f"No PDFs found in {incoming}")

    wanted = {n.strip().casefold().removesuffix(".pdf") for n in (names or ()) if n.strip()}
    if wanted:
        missing = wanted - {p.stem.casefold() for p in pdfs}
        if missing:
            raise UserError(f"Not found in {incoming}: {', '.join(sorted(missing))}")
        pdfs = [p for p in pdfs if p.stem.casefold() in wanted]
    elif not include_redacted:
        pending: list[Path] = []
        for p in pdfs:
            out_path = out_dir / f"{p.stem}.pdf"
            if out_path.is_file() and redaction_mark(out_path):
                ui.say(f"Skipping {p.name} (already redacted – pass the file name or --all to redo).")
            else:
                pending.append(p)
        pdfs = pending
        if not pdfs:
            ui.say(f"All PDFs in {incoming} are already redacted.")
            return RedactResult(redacted=(), total_pdfs=0)

    keep: list[str] = list(settings.redact.keep)
    for summary in products:
        if summary.product.model:
            keep.append(summary.product.model)
        if summary.product.brand:
            keep.append(summary.product.brand)

    llm_profile = local_llm(settings, use_llm, profile, model)
    ui.say(
        f"Category: {cat.slug}   names list: {len(settings.redact.names)}   "
        f"kept product names: {len(keep)}   "
        f"images: {'removed' if settings.redact.drop_images else 'kept'}   "
        f"local AI: {llm_profile.name + ' (' + llm_profile.model + ')' if llm_profile else 'off (--llm)'}"
    )
    ui.say(f"{len(pdfs)} PDF(s) in {incoming}\n")

    failed_items: list[tuple[str, str]] = []
    written = redact_pdfs(
        paths,
        settings,
        pymupdf,
        pdfs,
        out_dir,
        review_dir,
        keep,
        llm_profile,
        refresh=refresh,
        mock_dir=mock_dir,
        failed=failed_items,
    )
    return RedactResult(redacted=tuple(written), total_pdfs=len(pdfs), failed=tuple(failed_items))
