"""Soft-delete products/files into ``bin/`` (never permanent deletion, D78).

# ported from legacy cleanup.py
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Sequence

from compliance_agent import db, ui
from compliance_agent.db import repo_categories, repo_products, repo_projects
from compliance_agent.domain import Project
from compliance_agent.paths import DataPaths, legacy_fs_names, resolve_paths
from compliance_agent.services.import_specs import find_datasheet
from compliance_agent.services.projects import safe_name
from compliance_agent.ui import UserError


@dataclass(frozen=True)
class DeleteProductsResult:
    """Summary returned by ``delete_products``."""

    deleted: tuple[str, ...]
    bin_dir: Path | None
    moved_files: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class DeleteProjectResult:
    """Summary returned by ``delete_project``."""

    project_name: str
    bin_dir: Path | None
    moved_files: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class OldLogsResult:
    """Summary returned by ``clean_old_logs``."""

    bin_dir: Path | None
    moved_files: tuple[dict[str, str], ...]


def glob_escape(s: str) -> str:
    """Escape glob wildcard characters in product/project filenames."""
    return "".join(f"[{c}]" if c in "[]*?" else c for c in s)


def _iter_regular_files(items: Sequence[Path]) -> list[Path]:
    out: list[Path] = []
    for item in items:
        if not item.exists():
            continue
        if item.is_file():
            out.append(item)
        elif item.is_dir():
            out.extend(sorted(p for p in item.rglob("*") if p.is_file()))
    return out


def _move_single_file(src: Path, dst: Path) -> None:
    """Move one file atomically via ``os.replace``, falling back to verified copy on ``EXDEV``."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copy2(src, dst)
        if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
            try:
                dst.unlink(missing_ok=True)
            except OSError:
                pass
            raise OSError(f"Verified copy failed for {src.name}") from exc
        try:
            os.unlink(src)
        except OSError:
            if src.exists():
                try:
                    dst.unlink(missing_ok=True)
                except OSError:
                    pass
            raise


def _rollback_moved(moved: Sequence[dict[str, str]], bin_dir: Path) -> None:
    """Restore moved files from ``bin_dir``; never delete a bin copy whose original is missing (X-02)."""
    all_restored = True
    for rec in reversed(moved):
        src = Path(rec["to"])
        dst = Path(rec["from"])
        if src.exists():
            try:
                _move_single_file(src, dst)
            except OSError:
                all_restored = False
        elif not dst.exists():
            all_restored = False
    if all_restored:
        meta = bin_dir / "deleted.json"
        if meta.is_file():
            try:
                meta.unlink()
            except OSError:
                pass
    if bin_dir.is_dir():
        for root_dir, _dirnames, _filenames in os.walk(bin_dir, topdown=False):
            try:
                os.rmdir(root_dir)
            except OSError:
                pass


def to_bin(
    paths: DataPaths,
    label: str,
    files: Sequence[Path],
) -> tuple[Path, list[dict[str, str]]]:
    """Move ``files`` into ``bin/<timestamp> <label>/`` one file at a time (rolling back safely on error)."""
    for reg in _iter_regular_files(files):
        if os.access(reg, os.W_OK):
            try:
                with open(reg, "r+b"):
                    pass
            except (PermissionError, OSError) as exc:
                raise UserError(
                    f"Cannot delete because {reg.name!r} is open or locked in another program. "
                    "Close it and try again – nothing was deleted."
                ) from exc

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    safe_label = re.sub(r'[<>:"/\\|?*]+', "_", label)[:60].strip()
    base_name = f"{stamp} {safe_label}".strip()
    dest = paths.bin / base_name
    suffix_idx = 2
    while dest.exists():
        dest = paths.bin / f"{base_name}_{suffix_idx}"
        suffix_idx += 1

    moved: list[dict[str, str]] = []
    root_resolved = paths.root.resolve()
    file_moves: list[tuple[Path, Path]] = []
    source_dirs: list[Path] = []

    for item in files:
        if not item.exists():
            continue
        if item.is_dir():
            source_dirs.append(item)
            for sub in sorted(p for p in item.rglob("*") if p.is_file()):
                try:
                    rel = sub.resolve().relative_to(root_resolved)
                except ValueError:
                    rel = Path("_outside") / item.name / sub.relative_to(item)
                file_moves.append((sub, dest / rel))
        elif item.is_file():
            try:
                rel = item.resolve().relative_to(root_resolved)
            except ValueError:
                rel = Path("_outside") / item.name
            file_moves.append((item, dest / rel))

    for src_file, dst_file in file_moves:
        try:
            _move_single_file(src_file, dst_file)
        except (PermissionError, OSError) as exc:
            _rollback_moved(moved, dest)
            raise UserError(
                f"Cannot delete because {src_file.name!r} is open or locked in another program ({exc}). "
                "Close it and try again – nothing was deleted."
            ) from exc
        moved.append({"from": str(src_file), "to": str(dst_file)})

    for src_dir in source_dirs:
        if src_dir.is_dir():
            for root_dir, _dirnames, _filenames in os.walk(src_dir, topdown=False):
                try:
                    os.rmdir(root_dir)
                except OSError:
                    pass

    if moved:
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "deleted.json").write_text(
            json.dumps(
                {
                    "what": label,
                    "when": stamp,
                    "moved": moved,
                    "restore": "Move each file back to its 'from' path.",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return dest, moved


def product_files(paths: DataPaths, slug: str, model: str) -> list[Path]:
    """Return a product's datasheet PDF, cached specs replies, and golden CSV."""
    out: list[Path] = []
    pdf = find_datasheet(paths, slug, model)
    if pdf is not None:
        out.append(pdf)
    if paths.cache.is_dir():
        out.extend(
            sorted(
                f
                for f in paths.cache.glob(f"*/specs/{glob_escape(model)}__*")
                if f.is_file()
            )
        )
    gold = paths.golden / slug / f"{model}.csv"
    if gold.is_file():
        out.append(gold)
    return out


def delete_products(
    category: str,
    models: Sequence[str],
    *,
    move_files: bool = True,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> DeleteProductsResult:
    """Soft-delete products from SQLite and optionally move their files into ``bin/``."""
    want = [m.strip() for m in models if m.strip()]
    if not want:
        raise UserError("No products named to delete.")

    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        blocked: list[str] = []
        target_models: list[str] = []
        for model in want:
            prod = repo_products.get_product(conn, cat.id, model, include_deleted=False)
            if prod is None:
                # Let soft_delete_product raise the standard missing-product UserError cleanly.
                target_models.append(model)
                continue
            target_models.append(prod.model)
            using = repo_projects.list_projects_using_product(conn, cat.id, prod.id)
            if using:
                proj_list = ", ".join(
                    f"{p.name!r} ({'target product' if p.source == 'product' else 'reference product'})"
                    for p in using
                )
                blocked.append(f"{prod.model!r}: used by {proj_list}")
        if blocked:
            raise UserError(
                "Cannot delete product(s) still used as a project's target or reference product:\n"
                + "\n".join(f"  • {item}" for item in blocked)
                + "\n\nChange each project's target/reference product or delete the project first."
            )
        for model in want:
            if repo_products.get_product(conn, cat.id, model, include_deleted=False) is None:
                raise UserError(f"Product {model!r} was not found in {cat.label}.")

        files_to_move: list[Path] = []
        if move_files:
            for name in target_models:
                files_to_move.extend(product_files(paths, cat.slug, name))

        bin_dir: Path | None = None
        moved: list[dict[str, str]] = []
        if files_to_move:
            label = ", ".join(target_models) if len(target_models) <= 2 else f"{len(target_models)} products"
            bin_dir, moved = to_bin(paths, f"products {label}", files_to_move)

        deleted_names: list[str] = []
        try:
            with db.transaction(conn):
                for model in want:
                    prod = repo_products.soft_delete_product(
                        conn, cat.id, model, who=who, why="Deleted product"
                    )
                    deleted_names.append(prod.model)
        except BaseException:
            if bin_dir is not None and moved:
                _rollback_moved(moved, bin_dir)
            raise
    finally:
        conn.close()

    ui.say(f"Deleted {len(deleted_names)} product(s) from {cat.label}.")
    return DeleteProductsResult(
        deleted=tuple(deleted_names),
        bin_dir=bin_dir,
        moved_files=tuple(moved),
    )


def _project_export_dirs(paths: DataPaths, slug: str, project: Project) -> list[Path]:
    out: list[Path] = []
    exp_cat = paths.exports / slug
    doc_name = project.document_name.strip()
    for raw_label in (project.name, doc_name):
        if not raw_label:
            continue
        for folder_name in legacy_fs_names(raw_label):
            out.append(exp_cat / folder_name)
        digest = hashlib.sha256(raw_label.encode("utf-8", errors="replace")).hexdigest()[:6]
        if exp_cat.is_dir():
            out.extend(sorted(d for d in exp_cat.glob(f"*_{digest}") if d.is_dir()))
            out.append(exp_cat / digest)
    return list(dict.fromkeys(out))


def project_files(
    paths: DataPaths,
    slug: str,
    project: Project,
    *,
    with_pdfs: bool = True,
    other_projects: Sequence[Project] = (),
) -> list[Path]:
    """Return a project's exports folder (skipping folders shared with other active projects) and client docs (D78, W-09, X-05)."""
    out: list[Path] = []
    protected_dirs = {
        os.path.normcase(str(d.resolve()))
        for other in other_projects
        for d in _project_export_dirs(paths, slug, other)
    }
    for candidate_dir in _project_export_dirs(paths, slug, project):
        if os.path.normcase(str(candidate_dir.resolve())) not in protected_dirs:
            out.append(candidate_dir)

    doc_name = project.document_name.strip()
    if with_pdfs and doc_name:
        cd = paths.category_client_docs(slug)
        inc = paths.category_incoming(slug)
        review = inc / "review"
        out.extend([cd / f"{doc_name}.pdf", cd / f"{doc_name}.txt", inc / f"{doc_name}.pdf"])
        if review.is_dir():
            out.extend(sorted(review.glob(f"{glob_escape(doc_name)}_*")))
        if paths.cache.is_dir():
            out.extend(sorted(paths.cache.glob(f"*/client/{glob_escape(doc_name)}__*.json")))

    return [p for p in dict.fromkeys(out) if p.exists()]


def delete_project(
    category: str,
    project_name: str,
    *,
    with_pdfs: bool = True,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> DeleteProjectResult:
    """Soft-delete a project in SQLite and move its exports/client docs into ``bin/`` (D78)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        proj = repo_projects.require_project(conn, cat.id, project_name)
        other_active = [
            ps.project
            for ps in repo_projects.list_projects(conn, cat.id, include_deleted=False)
            if ps.project.id != proj.id
        ]
        files_to_move = project_files(
            paths,
            cat.slug,
            proj,
            with_pdfs=with_pdfs,
            other_projects=other_active,
        )
        bin_dir: Path | None = None
        moved: list[dict[str, str]] = []
        if files_to_move:
            bin_dir, moved = to_bin(paths, f"project {proj.name}", files_to_move)

        try:
            with db.transaction(conn):
                proj = repo_projects.soft_delete_project(
                    conn, cat.id, project_name, who=who, why="Deleted project"
                )
        except BaseException:
            if bin_dir is not None and moved:
                _rollback_moved(moved, bin_dir)
            raise
    finally:
        conn.close()

    ui.say(f"Deleted project {proj.name!r} from {cat.label}.")
    return DeleteProjectResult(
        project_name=proj.name,
        bin_dir=bin_dir,
        moved_files=tuple(moved),
    )


_KEEP_IN_LOGS = frozenset({"gui", "usage.csv"})


def _newest_mtime(directory: Path) -> float:
    times = [f.stat().st_mtime for f in directory.rglob("*") if f.is_file()]
    return max(times) if times else directory.stat().st_mtime


def find_old_logs(
    days: int = 30,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[Path]:
    """Return run folders/files under ``logs/`` older than ``days`` days (keeping ``logs/gui``).

    # ported from legacy cleanup.old_outputs
    """
    if days < 0:
        raise UserError("Days must be 0 or greater.")
    paths = resolve_paths(data_dir, location_file=location_file)
    logs_dir = paths.logs
    if not logs_dir.is_dir():
        return []

    cutoff = datetime.now().timestamp() - days * 86400
    old_items: list[Path] = []
    for top in sorted(logs_dir.iterdir()):
        if top.name in _KEEP_IN_LOGS:
            continue
        if top.is_file():
            if top.stat().st_mtime < cutoff:
                old_items.append(top)
            continue
        for item in sorted(top.rglob("*")):
            if any(item.is_relative_to(parent) for parent in old_items):
                continue
            if item.is_dir() and item.parent != top and _newest_mtime(item) < cutoff:
                old_items.append(item)
            elif item.is_file() and item.stat().st_mtime < cutoff:
                old_items.append(item)
    return old_items


def clean_old_logs(
    days: int = 30,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> OldLogsResult:
    """Move log folders/files older than ``days`` days into ``bin/``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    items = find_old_logs(days, data_dir=data_dir, location_file=location_file)
    if not items:
        return OldLogsResult(bin_dir=None, moved_files=())
    bin_dir, moved = to_bin(paths, f"logs older than {days} days", items)
    return OldLogsResult(bin_dir=bin_dir, moved_files=tuple(moved))
