"""SQLite repository for ``datasheets`` and ``products``."""

from __future__ import annotations

import sqlite3

from compliance_agent.db.connect import now_iso
from compliance_agent.db.repo_changes import record_change
from compliance_agent.domain import PRODUCT_STATUSES, Datasheet, Product, ProductSummary
from compliance_agent.ui import UserError


def _row_to_datasheet(row: sqlite3.Row) -> Datasheet:
    return Datasheet(
        id=int(row["id"]),
        category_id=int(row["category_id"]),
        rel_path=str(row["rel_path"]),
        file_name=str(row["file_name"]),
        sha256=str(row["sha256"]),
        pages=int(row["pages"]),
        blank_pages=str(row["blank_pages"]),
        added_at=str(row["added_at"]),
    )


def _row_to_product(row: sqlite3.Row) -> Product:
    ds_id = row["current_datasheet_id"]
    return Product(
        id=int(row["id"]),
        category_id=int(row["category_id"]),
        model=str(row["model"]),
        brand=str(row["brand"]),
        configuration=str(row["configuration"]),
        notes=str(row["notes"]),
        current_datasheet_id=int(ds_id) if ds_id is not None else None,
        created_at=str(row["created_at"]),
        deleted_at=row["deleted_at"],
        status=str(row["status"]),
    )


def upsert_datasheet(
    conn: sqlite3.Connection,
    *,
    category_id: int,
    rel_path: str,
    file_name: str,
    sha256: str,
    pages: int = 0,
    blank_pages: str = "",
) -> Datasheet:
    """Insert a datasheet by ``(category_id, rel_path)`` so identical files stay per-product (W-10)."""
    existing = conn.execute(
        "SELECT id, category_id, rel_path, file_name, sha256, pages, blank_pages, added_at "
        "FROM datasheets WHERE category_id = ? AND rel_path = ?",
        (category_id, rel_path),
    ).fetchone()
    if existing is not None:
        conn.execute(
            "UPDATE datasheets SET file_name = ?, sha256 = ?, pages = ?, blank_pages = ? WHERE id = ?",
            (file_name, sha256, pages, blank_pages, existing["id"]),
        )
        row = conn.execute(
            "SELECT id, category_id, rel_path, file_name, sha256, pages, blank_pages, added_at "
            "FROM datasheets WHERE id = ?",
            (existing["id"],),
        ).fetchone()
        assert row is not None
        return _row_to_datasheet(row)

    cur = conn.execute(
        "INSERT INTO datasheets(category_id, rel_path, file_name, sha256, pages, blank_pages, added_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (category_id, rel_path, file_name, sha256, pages, blank_pages, now_iso()),
    )
    row = conn.execute(
        "SELECT id, category_id, rel_path, file_name, sha256, pages, blank_pages, added_at "
        "FROM datasheets WHERE id = ?",
        (cur.lastrowid,),
    ).fetchone()
    assert row is not None
    return _row_to_datasheet(row)


def update_datasheet_path(
    conn: sqlite3.Connection,
    datasheet_id: int,
    *,
    rel_path: str,
) -> None:
    """Update stored ``rel_path`` after moving a datasheet into a brand folder."""
    conn.execute(
        "UPDATE datasheets SET rel_path = ? WHERE id = ?",
        (rel_path, datasheet_id),
    )


def relocate_datasheet_path(
    conn: sqlite3.Connection,
    *,
    category_id: int,
    old_rel_path: str,
    new_rel_path: str,
) -> None:
    """Move a datasheet's ``rel_path``, merging any obsolete deleted-product row at ``new_rel_path`` (X-03)."""
    if old_rel_path == new_rel_path:
        return
    src = conn.execute(
        "SELECT id FROM datasheets WHERE category_id = ? AND rel_path = ?",
        (category_id, old_rel_path),
    ).fetchone()
    if src is None:
        return
    src_id = int(src["id"])
    dst = conn.execute(
        "SELECT id FROM datasheets WHERE category_id = ? AND rel_path = ?",
        (category_id, new_rel_path),
    ).fetchone()
    if dst is not None and int(dst["id"]) != src_id:
        dst_id = int(dst["id"])
        active_use = conn.execute(
            "SELECT 1 FROM products WHERE current_datasheet_id = ? AND deleted_at IS NULL",
            (dst_id,),
        ).fetchone()
        if active_use is not None:
            raise UserError(f"Another active product already uses {new_rel_path}.")
        conn.execute(
            "UPDATE products SET current_datasheet_id = ? WHERE current_datasheet_id = ?",
            (src_id, dst_id),
        )
        conn.execute(
            "UPDATE spec_values SET datasheet_id = ? WHERE datasheet_id = ?",
            (src_id, dst_id),
        )
        conn.execute("DELETE FROM datasheets WHERE id = ?", (dst_id,))
    conn.execute(
        "UPDATE datasheets SET rel_path = ? WHERE id = ?",
        (new_rel_path, src_id),
    )


def get_product(
    conn: sqlite3.Connection,
    category_id: int,
    model_or_id: str | int,
    *,
    include_deleted: bool = False,
) -> Product | None:
    """Fetch a product by numeric ID or case-insensitive model name."""
    deleted_sql = "" if include_deleted else "AND deleted_at IS NULL"
    cols = (
        "id, category_id, model, brand, configuration, notes, "
        "current_datasheet_id, created_at, deleted_at, status"
    )
    if isinstance(model_or_id, int):
        row = conn.execute(
            f"SELECT {cols} FROM products WHERE category_id = ? AND id = ? {deleted_sql}",
            (category_id, model_or_id),
        ).fetchone()
    else:
        row = conn.execute(
            f"SELECT {cols} FROM products WHERE category_id = ? AND model = ? COLLATE NOCASE {deleted_sql}",
            (category_id, model_or_id.strip()),
        ).fetchone()
    return _row_to_product(row) if row is not None else None


def create_product(
    conn: sqlite3.Connection,
    *,
    category_id: int,
    model: str,
    brand: str = "",
    configuration: str = "",
    notes: str = "",
    current_datasheet_id: int | None = None,
    status: str = "stocked",
) -> Product:
    """Insert a new active product, refusing duplicates in the same category."""
    clean_model = model.strip()
    if not clean_model:
        raise UserError("Product model name cannot be empty.")
    if status not in PRODUCT_STATUSES:
        raise UserError(f"Product status must be one of {', '.join(PRODUCT_STATUSES)}, not {status!r}.")
    if get_product(conn, category_id, clean_model, include_deleted=False) is not None:
        raise UserError(
            f"Product {clean_model!r} is already in the catalogue. "
            "Delete it first if you want to re-import it."
        )
    cur = conn.execute(
        "INSERT INTO products(category_id, model, brand, configuration, notes, current_datasheet_id, created_at, deleted_at, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
        (
            category_id,
            clean_model,
            brand.strip(),
            configuration.strip(),
            notes.strip(),
            current_datasheet_id,
            now_iso(),
            status,
        ),
    )
    prod = get_product(conn, category_id, int(cur.lastrowid), include_deleted=True)
    assert prod is not None
    return prod


def set_product_status(
    conn: sqlite3.Connection,
    category_id: int,
    model_or_id: str | int,
    status: str,
    *,
    who: str = "",
    why: str = "",
) -> tuple[Product, bool]:
    """Update a product's ``status`` (``'stocked'`` or ``'reference_only'``) with an audit record."""
    if status not in PRODUCT_STATUSES:
        raise UserError(f"Product status must be one of {', '.join(PRODUCT_STATUSES)}, not {status!r}.")
    prod = get_product(conn, category_id, model_or_id, include_deleted=False)
    if prod is None:
        raise UserError(f"Product {model_or_id!r} was not found in this category.")
    if prod.status == status:
        return prod, False
    conn.execute("UPDATE products SET status = ? WHERE id = ?", (status, prod.id))
    record_change(
        conn,
        entity="product",
        entity_id=prod.id,
        field="status",
        old=prod.status,
        new=status,
        who=who,
        why=why or "Product status changed",
    )
    updated = get_product(conn, category_id, prod.id, include_deleted=False)
    assert updated is not None
    return updated, True


def update_product_metadata(
    conn: sqlite3.Connection,
    product_id: int,
    *,
    brand: str | None = None,
    configuration: str | None = None,
    notes: str | None = None,
    current_datasheet_id: int | None = None,
) -> Product:
    """Update mutable metadata columns on an existing product."""
    sets: list[str] = []
    params: list[object] = []
    if brand is not None:
        sets.append("brand = ?")
        params.append(brand.strip())
    if configuration is not None:
        sets.append("configuration = ?")
        params.append(configuration.strip())
    if notes is not None:
        sets.append("notes = ?")
        params.append(notes.strip())
    if current_datasheet_id is not None:
        sets.append("current_datasheet_id = ?")
        params.append(current_datasheet_id)
    if sets:
        params.append(product_id)
        conn.execute(f"UPDATE products SET {', '.join(sets)} WHERE id = ?", params)

    row = conn.execute(
        "SELECT id, category_id, model, brand, configuration, notes, current_datasheet_id, created_at, deleted_at, status "
        "FROM products WHERE id = ?",
        (product_id,),
    ).fetchone()
    if row is None:
        raise UserError(f"Product id {product_id} not found.")
    return _row_to_product(row)


def list_products(
    conn: sqlite3.Connection,
    category_id: int,
    *,
    include_deleted: bool = False,
) -> list[ProductSummary]:
    """List products in ``category_id`` with active spec-value counts."""
    deleted_sql = "" if include_deleted else "AND p.deleted_at IS NULL"
    rows = conn.execute(
        f"""
        SELECT
            p.id, p.category_id, p.model, p.brand, p.configuration, p.notes,
            p.current_datasheet_id, p.created_at, p.deleted_at, p.status,
            COUNT(sv.id) AS total_specs,
            COALESCE(SUM(CASE WHEN sv.stated = 1 THEN 1 ELSE 0 END), 0) AS stated_specs,
            COALESCE(SUM(CASE WHEN sv.review = 'pending' THEN 1 ELSE 0 END), 0) AS pending_specs,
            COALESCE(SUM(CASE WHEN sv.review NOT IN ('ok','auto','auto_config') THEN 1 ELSE 0 END), 0) AS unreviewed_specs
        FROM products p
        LEFT JOIN spec_values sv ON sv.product_id = p.id AND sv.superseded_by IS NULL
        WHERE p.category_id = ? {deleted_sql}
        GROUP BY p.id
        ORDER BY p.model COLLATE NOCASE, p.id
        """,
        (category_id,),
    ).fetchall()
    return [
        ProductSummary(
            product=_row_to_product(r),
            total_specs=int(r["total_specs"]),
            stated_specs=int(r["stated_specs"]),
            pending_specs=int(r["pending_specs"]),
            unreviewed_specs=int(r["unreviewed_specs"]),
        )
        for r in rows
    ]


def soft_delete_product(
    conn: sqlite3.Connection,
    category_id: int,
    model: str,
    *,
    who: str = "",
    why: str = "",
) -> Product:
    """Soft-delete an active product (frees its model name for future re-import)."""
    prod = get_product(conn, category_id, model, include_deleted=False)
    if prod is None:
        raise UserError(f"Product {model!r} was not found in this category.")
    deleted_at = now_iso()
    conn.execute(
        "UPDATE products SET deleted_at = ? WHERE id = ?",
        (deleted_at, prod.id),
    )
    record_change(
        conn,
        entity="product",
        entity_id=prod.id,
        field="deleted_at",
        old=None,
        new=deleted_at,
        who=who,
        why=why or "Deleted product to bin",
    )
    updated = get_product(conn, category_id, prod.id, include_deleted=True)
    assert updated is not None
    return updated


def list_datasheets_by_category(conn: sqlite3.Connection, category_id: int) -> dict[int, Datasheet]:
    """Return ``{datasheet_id: Datasheet}`` for all datasheets in ``category_id``."""
    rows = conn.execute(
        "SELECT id, category_id, rel_path, file_name, sha256, pages, blank_pages, added_at "
        "FROM datasheets WHERE category_id = ? ORDER BY id ASC",
        (category_id,),
    ).fetchall()
    return {int(r["id"]): _row_to_datasheet(r) for r in rows}
