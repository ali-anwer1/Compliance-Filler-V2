"""Manage saved AI replies for a product: list, switch to another reply, or delete (D80).

# ported from legacy replies.py
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.db import repo_categories, repo_library, repo_products, repo_specs
from compliance_agent.paths import DataPaths, resolve_paths
from compliance_agent.services.categories import datasheet_pdfs
from compliance_agent.services.cleanup import glob_escape, to_bin
from compliance_agent.services.import_specs import find_datasheet
from compliance_agent.ui import UserError
from compliance_agent.validate.keywords import BadOutput, parse_ai_json
from compliance_agent.validate.specs import datasheet_text, validate_specs

NOTE_TEMPLATE = "Imported by script – {profile} / {model}"
_NOTE_RE = re.compile(r"Imported by script – (\S+) / (.+?)(?: \||$)")


@dataclass(frozen=True)
class SavedReplyInfo:
    """Summary of one profile/model's cached ``specs`` replies for a product."""

    key: str
    profile: str
    model: str
    created: str
    files: tuple[Path, ...]
    in_catalogue: bool


@dataclass(frozen=True)
class UseReplyResult:
    """Summary returned by ``use_reply`` (D80)."""

    rows: int
    changed: int
    kept_ok: int
    lost_ok: int
    pending: int
    reply_file: Path


def _model_id(val: object) -> str:
    return "?" if val in (None, "", "None") else str(val)


def _cached_files(paths: DataPaths, product: str) -> dict[str, list[tuple[Path, dict]]]:
    out: dict[str, list[tuple[Path, dict]]] = {}
    if not paths.cache.is_dir():
        return out
    for f in paths.cache.glob(f"*/specs/{glob_escape(product)}__*.json"):
        if f.name.endswith(".bad.json") or f.name.split("__")[0].casefold() != product.casefold():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        key = f"{f.parts[-3]}/{_model_id(data.get('model'))}"
        out.setdefault(key, []).append((f, data))
    for items in out.values():
        items.sort(key=lambda item: item[0].stat().st_mtime, reverse=True)
    return out


def _catalogue_key(conn, category_id: int, product: str) -> str | None:
    prod = repo_products.get_product(conn, category_id, product, include_deleted=False)
    if prod is None:
        return None
    hit = _NOTE_RE.search(prod.notes or "")
    return f"{hit.group(1)}/{_model_id(hit.group(2).strip())}" if hit else None


def saved_replies(
    category: str,
    product: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[SavedReplyInfo]:
    """List saved AI replies per ``profile/model`` for ``product`` (newest first)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        in_cat = _catalogue_key(conn, cat.id, product)
    finally:
        conn.close()

    out: list[SavedReplyInfo] = []
    for key, items in sorted(_cached_files(paths, product).items()):
        newest_file, newest_data = items[0]
        created = str(
            newest_data.get("created")
            or dt.datetime.fromtimestamp(newest_file.stat().st_mtime).isoformat(timespec="seconds")
        )
        prof, mod = key.split("/", 1)
        out.append(
            SavedReplyInfo(
                key=key,
                profile=prof,
                model=mod,
                created=created,
                files=tuple(p for p, _ in items),
                in_catalogue=(key == in_cat),
            )
        )
    return out


def _same_value(a: str, b: str) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return a.strip().casefold() == b.strip().casefold()


def use_reply(
    category: str,
    product: str,
    key: str,
    *,
    dry_run: bool = False,
    who: str = "",
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> UseReplyResult:
    """Replace ``product``'s active ``spec_values`` with the newest cached reply of ``key`` (D80)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    items = _cached_files(paths, product).get(key)
    if not items:
        raise UserError(f"No saved reply from {key.replace('/', ' – ', 1)} for {product}.")
    reply_file, data = items[0]

    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        prod = repo_products.get_product(conn, cat.id, product, include_deleted=False)
        if prod is None:
            raise UserError(f"{product} isn't in the catalogue – import its datasheet first.")
        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
        attr_db_id = {a.attr_id: a.id for a in library}
        old_specs = {sv.attr_id.upper(): sv for sv in repo_specs.list_current_specs(conn, prod.id)}

        pdf = find_datasheet(paths, cat.slug, prod.model)
        doc = datasheet_text(pdf)
        try:
            res = validate_specs(
                prod.model,
                parse_ai_json(data["raw"]),
                library,
                doc=doc,
                web=bool(data.get("web", False)),
            )
        except (BadOutput, KeyError) as exc:
            raise UserError(f"That reply can't be used: {exc}") from exc

        if dry_run:
            old_ok_total = sum(1 for sv in old_specs.values() if sv.review == "ok")
            changed = 0
            kept_ok = 0
            for row in res.rows:
                old_sv = old_specs.get(row.attr_id.upper())
                if old_sv is None or not _same_value(old_sv.value_text, row.value_text):
                    changed += 1
                elif old_sv.review == "ok":
                    kept_ok += 1
            return UseReplyResult(
                rows=len(res.rows),
                changed=changed,
                kept_ok=kept_ok,
                lost_ok=old_ok_total - kept_ok,
                pending=len(res.pending),
                reply_file=reply_file,
            )

        prof, mod = key.split("/", 1)
        note = NOTE_TEMPLATE.format(profile=prof, model=mod)
        if res.configuration:
            note += f" | Compared at: {res.configuration} (best configuration offered)"

        with db.transaction(conn):
            changed, kept_ok, lost_ok = repo_specs.replace_product_specs(
                conn,
                product_id=prod.id,
                rows=res.rows,
                attr_id_to_db=attr_db_id,
                datasheet_id=prod.current_datasheet_id,
                run_id=None,
                preserve_ok_on_same=True,
                who=who,
                why=f"Switched reply to {key}",
            )
            repo_products.update_product_metadata(
                conn,
                prod.id,
                brand=res.brand or prod.brand,
                configuration=res.configuration,
                notes=note,
            )
        ui.say(f"Updated {prod.model} from {key}: {changed} changed, {kept_ok} OK kept, {len(res.pending)} pending.")
        return UseReplyResult(
            rows=len(res.rows),
            changed=changed,
            kept_ok=kept_ok,
            lost_ok=lost_ok,
            pending=len(res.pending),
            reply_file=reply_file,
        )
    finally:
        conn.close()


def delete_reply(
    category: str,
    product: str,
    key: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Path:
    """Move all cached replies of ``key`` for ``product`` into ``bin/`` (never touches SQLite)."""
    paths = resolve_paths(data_dir, location_file=location_file)
    items = _cached_files(paths, product).get(key)
    if not items:
        raise UserError(f"No saved reply from {key.replace('/', ' – ', 1)} for {product}.")
    bin_dir, _moved = to_bin(paths, f"reply {product} {key.replace('/', ' ')}", [p for p, _ in items])
    return bin_dir


def cached_products(
    category: str,
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[str]:
    """Return sorted product names in ``category`` that have at least one cached ``specs`` reply."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        known: dict[str, str] = {
            s.product.model.casefold(): s.product.model
            for s in repo_products.list_products(conn, cat.id, include_deleted=False)
        }
    finally:
        conn.close()

    ds_dir = paths.category_datasheets(cat.slug)
    try:
        for pdf in datasheet_pdfs(ds_dir, ds_dir / "processed"):
            stem = pdf.stem.strip()
            known.setdefault(stem.casefold(), stem)
    except UserError:
        pass

    found: dict[str, str] = {}
    if paths.cache.is_dir():
        for f in paths.cache.glob("*/specs/*__*.json"):
            if f.name.endswith(".bad.json"):
                continue
            stem = f.name.split("__", 1)[0].strip()
            if not stem:
                continue
            cf = stem.casefold()
            if cf in known:
                found[cf] = known[cf]
    return sorted(found.values(), key=str.casefold)
