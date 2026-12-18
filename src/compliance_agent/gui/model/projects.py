"""Pure-Python GUI model for the Projects (Start) screen, redacted export, and v1 import validation.

# ported from legacy gui/model/projects.py
ZERO tkinter imports so all formatting, sorting/filtering, and validation can be tested without a display.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from compliance_agent.domain import Project, ProjectSummary, Requirement
from compliance_agent.gui.model.common import (
    FAIL,
    GOOD,
    PLAIN,
    WARN,
    _rel_list,
    fmt_time,
    fmt_value,
    one_line,
    plural,
)
from compliance_agent.gui.model.new_project import RANGE_CHECKS, rule_for
from compliance_agent.scoring import EvalRequirement
from compliance_agent.services.categories import CategoryStatus
from compliance_agent.ui import UserError

TYPED_NOTHING_SENT = (
    "This project's requirements were typed by hand – no client document was sent to an AI model, so "
    "there is no redacted PDF to export."
)
PRODUCT_TARGET_NOTHING_SENT = (
    "This project was created from a catalogue product – no client document was sent to an AI model, so "
    "there is no redacted PDF to export."
)

_PREFIX_RE = re.compile(r"^[A-Za-z]{2,3}$")


def category_row(st: CategoryStatus) -> dict:
    """Format a ``CategoryStatus`` into one row of the Start screen's categories table."""
    cat = st.category
    if cat.is_reviewed:
        lib, kind = f"reviewed · {st.active_attributes}", GOOD
    else:
        lib, kind = f"NOT reviewed · {st.active_attributes}", FAIL
    return {
        "id": cat.slug,
        "slug": cat.slug,
        "category": cat.label,
        "library": lib,
        "library_kind": kind,
        "products": st.product_count,
        "to_review": st.pending_spec_rows,
        "projects": st.project_count,
    }


def project_stage_display(summary: ProjectSummary) -> tuple[str, str]:
    """Return ``(stage_text, tag_kind)`` for one ``ProjectSummary`` row."""
    proj = summary.project
    if (proj.source or "") == "product":
        req_part = f"From {summary.reference_model}" if summary.reference_model else "From product"
    else:
        req_part = plural(summary.requirement_count, "requirement")

    check_bits: list[str] = []
    if summary.check_count > 0:
        check_bits.append(f"{summary.check_count} to check")
    if (proj.source or "") != "product" and proj.reference_note.strip().upper().startswith("CHECK:"):
        check_bits.append("reference to check")
    if check_bits:
        return f"{req_part} · {', '.join(check_bits)}", WARN

    stage = (proj.stage or "").casefold()
    if stage == "reported":
        return f"{req_part} · Reported", GOOD
    if stage == "ranked":
        return f"{req_part} · Ranked", GOOD
    if stage == "checked":
        return f"{req_part} · Checked", PLAIN
    return f"{req_part} · Mapped", PLAIN


def project_row(summary: ProjectSummary) -> dict:
    """Format a ``ProjectSummary`` into one row of the Start screen's projects table."""
    proj = summary.project
    source = proj.source or "pdf"
    source_label = {"pdf": "PDF", "typed": "Typed", "text": "Text", "product": "Product"}.get(source, source)
    stage_text, stage_kind = project_stage_display(summary)
    return {
        "id": f"{summary.category_slug}|{proj.id}",
        "project_id": proj.id,
        "name": proj.name,
        "document": proj.document_name or proj.name,
        "source": source,
        "source_label": source_label,
        "reference_model": summary.reference_model,
        "reference_product_id": proj.reference_product_id,
        "category": summary.category_label,
        "category_slug": summary.category_slug,
        "prepared_by": proj.prepared_by,
        "updated_at": proj.updated_at,
        "last_change": fmt_time(proj.updated_at),
        "stage": stage_text,
        "stage_kind": stage_kind,
        "check_count": summary.check_count,
        "requirement_count": summary.requirement_count,
        "_project": proj,
        "_summary": summary,
    }


def is_typed(row: dict | None) -> bool:
    """Return True when the project row's requirements were typed by hand (no PDF/text sent)."""
    return bool(row) and (row.get("source") or "pdf") == "typed"


def is_product_target(row: Mapping[str, Any] | None) -> bool:
    """Return True when the project row targets a catalogue product's specifications."""
    return bool(row) and (row.get("source") or "") == "product"


def redacted_export_name(document: str, day: dt.date | None = None, text: bool = False) -> str:
    """Build the default save filename for ``Export redacted PDF...``."""
    safe = "".join(ch if ch not in '<>:"/\\|?*' else "_" for ch in (document or "")).strip() or "document"
    stamp = (day or dt.date.today()).strftime("%Y-%m-%d")
    kind = "sent" if text else "redacted"
    ext = "txt" if text else "pdf"
    return f"{safe} - {kind} {stamp}.{ext}"


def delete_project_question(
    row: dict,
    files: Sequence[Path],
    root: Path,
    bin_dir: Path,
) -> str:
    """Build the confirmation message before soft-deleting a project and moving its files to ``bin/``."""
    name = row.get("name") or row.get("document") or "this project"
    file_block = _rel_list(files, root) if files else "  (no export or client files on disk)"
    return (
        f"Delete the project {name}?\n\n"
        "It will be hidden from the Projects list (soft-deleted in SQLite) and these files will move to the bin:\n"
        f"{file_block}\n\n"
        f"Nothing is deleted for good: the bin is {bin_dir}. Products and the Library are not touched."
    )


@dataclass(frozen=True)
class LegacyImportInput:
    """Validated inputs collected from the ``Import v1 workbooks`` dialog."""

    master_path: Path
    client_copies: tuple[Path, ...]
    slug: str | None
    prefix: str | None
    into_existing: bool


def validate_legacy_import_inputs(
    master_text: str,
    copy_paths: Sequence[str | Path],
    *,
    slug: str = "",
    prefix: str = "",
    into_existing: bool = False,
) -> LegacyImportInput:
    """Validate master + client-copy paths and optional overrides before running ``import_legacy_workbooks``."""
    master_raw = (master_text or "").strip()
    if not master_raw:
        raise UserError("Choose a v1 category master workbook (.xlsx).")
    master = Path(master_raw).expanduser()
    if master.suffix.lower() != ".xlsx":
        raise UserError(f"{master.name}: master workbook must be an .xlsx file.")
    if not master.is_file():
        raise UserError(f"Master workbook not found: {master}")

    copies: list[Path] = []
    seen: set[str] = set()
    for raw in copy_paths:
        text = str(raw or "").strip()
        if not text:
            continue
        p = Path(text).expanduser()
        if p.suffix.lower() != ".xlsx":
            raise UserError(f"{p.name}: client copy workbook must be an .xlsx file.")
        if not p.is_file():
            raise UserError(f"Client copy workbook not found: {p}")
        key = str(p.resolve()).casefold()
        if key not in seen:
            seen.add(key)
            copies.append(p)

    if into_existing and not copies:
        raise UserError("Add at least one client copy workbook when importing into an existing category.")

    clean_slug = (slug or "").strip().lower() or None
    clean_prefix_raw = (prefix or "").strip().upper()
    if clean_prefix_raw and not _PREFIX_RE.match(clean_prefix_raw):
        raise UserError(f"ID prefix {clean_prefix_raw!r}: use 2–3 letters (e.g. SB).")

    return LegacyImportInput(
        master_path=master,
        client_copies=tuple(copies),
        slug=None if into_existing else clean_slug,
        prefix=None if into_existing else (clean_prefix_raw or None),
        into_existing=bool(into_existing),
    )


def requirement_row(req: Requirement) -> dict:
    """Format one ``Requirement`` for the read-only Requirements screen table."""
    if req.check_type.upper() in RANGE_CHECKS and req.num is not None:
        val1 = fmt_value(req.num)
        val2 = fmt_value(req.num2)
    else:
        val1 = req.value_text
        val2 = fmt_value(req.num2) if req.num2 is not None else ""
    return {
        "id": str(req.id),
        "rid": req.display_id,
        "attribute": req.attr_name,
        "rule": rule_for(req.check_type),
        "value": val1,
        "value2": val2,
        "unit": req.unit,
        "priority": req.priority,
        "check": "CHECK" if req.needs_check else "",
        "wording": one_line(req.client_wording, 200),
        "_req": req,
    }


def requirements_heading(
    project: Project,
    category_label: str,
    reqs: Sequence[Requirement],
    *,
    effective_count: int | None = None,
    reference_model: str = "",
) -> str:
    """Format the summary line beneath the project title on Step 1."""
    count = effective_count if effective_count is not None else len(reqs)
    checks = sum(1 for r in reqs if r.needs_check)
    if project.source == "product":
        source_part = f"from product {reference_model}" if reference_model else "from product"
    elif project.source == "typed":
        source_part = "typed by hand"
    elif project.source == "text":
        source_part = f"from {project.document_name or project.name}.txt"
    else:
        source_part = f"from {project.document_name or project.name}.pdf"

    parts = [
        category_label,
        f"prepared by {project.prepared_by}" if project.prepared_by else "",
        source_part,
        plural(count, "requirement") + (f" ({checks} to check)" if checks else ""),
    ]
    return " · ".join(p for p in parts if p)


def requirement_detail(req: Requirement) -> str:
    """Format full multi-line details for the selected requirement row."""
    unit = f" ({req.unit})" if req.unit else ""
    lines = [
        f"{req.display_id} {req.attr_name}{unit} – {rule_for(req.check_type)}",
        f"Wording: {req.client_wording or '(none)'}",
    ]
    if req.confidence:
        lines.append(f"Confidence: {req.confidence}")
    if req.check_note.strip():
        lines.append(f"Check note: {req.check_note.strip()}")
    return "\n".join(lines)


def effective_requirement_row(
    eff: EvalRequirement,
    *,
    default_priority: str,
    explicit_req: Requirement | None = None,
) -> dict[str, Any]:
    """Format one effective requirement for the ``source='product'`` Step 1 table."""
    if eff.check_type.upper() in RANGE_CHECKS and eff.num is not None:
        val1 = fmt_value(eff.num)
        val2 = fmt_value(eff.num2)
    else:
        val1 = eff.value_text
        val2 = fmt_value(eff.num2) if eff.num2 is not None else ""

    from_ref = eff.source == "Reference"
    if not from_ref:
        notes = one_line(explicit_req.client_wording, 160) if explicit_req is not None else "Client value"
    elif explicit_req is not None:
        notes = f"Custom priority (Library default: {default_priority or 'Important'})"
    else:
        notes = "Library default"

    return {
        "id": eff.display_id,
        "rid": eff.display_id,
        "attribute": eff.attr_name,
        "rule": rule_for(eff.check_type),
        "value": val1,
        "value2": val2,
        "unit": eff.unit,
        "priority": eff.priority,
        "default_priority": default_priority,
        "source": "Requested product" if from_ref else "Client",
        "notes": notes,
        "can_reset": bool(from_ref and explicit_req is not None),
        "_no_edit": not from_ref,
        "_eff": eff,
        "_req": explicit_req,
    }


def effective_requirement_detail(row: Mapping[str, Any] | None) -> str:
    """Format detail text beneath the effective requirements table on Step 1."""
    if not row:
        return (
            "Requirements are taken from the requested product's stated datasheet specs. "
            "Click a Priority cell (✎) to change Mandatory / Important / Optional for this project."
        )
    eff: EvalRequirement = row["_eff"]
    unit = f" ({eff.unit})" if eff.unit else ""
    val = f"{row['value']}" + (f" to {row['value2']}" if row.get("value2") else "")
    lines = [
        f"{eff.display_id} {eff.attr_name}{unit} – {rule_for(eff.check_type)}: {val}",
        f"Priority: {eff.priority} (Library default: {row.get('default_priority') or 'Important'}) · Source: {row['source']}",
    ]
    req: Requirement | None = row.get("_req")
    if req is not None and req.client_wording.strip():
        lines.append(f"Client note: {req.client_wording.strip()}")
    return "\n".join(lines)


def bulk_priority_question(project_name: str, count: int, priority: str | None) -> str:
    """Format the confirmation prompt before changing every priority on a product project (CR-10)."""
    target = "back to each attribute's Library default" if priority is None else f"to {priority}"
    return (
        f"Set all {count} requirement(s) in {project_name!r} {target}?\n\n"
        "You can still change individual Priority ✎ cells afterwards "
        "(any saved ranking will be marked stale)."
    )
