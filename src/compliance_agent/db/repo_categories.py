"""SQLite repository for device ``categories``, Library version tracking, and D22 review gate."""

from __future__ import annotations

import sqlite3

from compliance_agent.db.connect import now_iso
from compliance_agent.db.repo_changes import record_change
from compliance_agent.domain import Category, CategorySummary
from compliance_agent.ui import UserError


def _row_to_category(row: sqlite3.Row) -> Category:
    reviewed = row["library_reviewed_version"]
    return Category(
        id=int(row["id"]),
        slug=str(row["slug"]),
        label=str(row["label"]),
        id_prefix=str(row["id_prefix"]),
        library_version=int(row["library_version"]),
        library_reviewed_version=int(reviewed) if reviewed is not None else None,
        created_at=str(row["created_at"]),
    )


def create_category(
    conn: sqlite3.Connection,
    *,
    slug: str,
    label: str,
    id_prefix: str,
) -> Category:
    """Create a new category with ``library_version = 1`` and ``library_reviewed_version = NULL``."""
    clean_slug = slug.strip().lower()
    clean_label = label.strip()
    clean_prefix = id_prefix.strip().upper()

    dup_slug = conn.execute(
        "SELECT id FROM categories WHERE slug = ? COLLATE NOCASE",
        (clean_slug,),
    ).fetchone()
    if dup_slug is not None:
        raise UserError(f"Category {clean_slug!r} is already set up. Choose another name.")

    dup_prefix = conn.execute(
        "SELECT slug FROM categories WHERE id_prefix = ? COLLATE NOCASE",
        (clean_prefix,),
    ).fetchone()
    if dup_prefix is not None:
        raise UserError(
            f"ID prefix {clean_prefix!r} is already used by category '{dup_prefix['slug']}'. "
            "Choose another 2-3 letter prefix."
        )

    created_at = now_iso()
    cur = conn.execute(
        "INSERT INTO categories(slug, label, id_prefix, library_version, library_reviewed_version, created_at) "
        "VALUES (?, ?, ?, 1, NULL, ?)",
        (clean_slug, clean_label, clean_prefix, created_at),
    )
    row = conn.execute(
        "SELECT id, slug, label, id_prefix, library_version, library_reviewed_version, created_at "
        "FROM categories WHERE id = ?",
        (cur.lastrowid,),
    ).fetchone()
    assert row is not None
    return _row_to_category(row)


def get_category(conn: sqlite3.Connection, slug_or_id: str | int) -> Category | None:
    """Fetch a category by numeric ID or case-insensitive slug, or None if missing."""
    if isinstance(slug_or_id, int):
        row = conn.execute(
            "SELECT id, slug, label, id_prefix, library_version, library_reviewed_version, created_at "
            "FROM categories WHERE id = ?",
            (slug_or_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id, slug, label, id_prefix, library_version, library_reviewed_version, created_at "
            "FROM categories WHERE slug = ? COLLATE NOCASE",
            (slug_or_id.strip(),),
        ).fetchone()
    return _row_to_category(row) if row is not None else None


def require_category(conn: sqlite3.Connection, slug_or_id: str | int) -> Category:
    """Return the category or raise ``UserError`` listing available categories."""
    cat = get_category(conn, slug_or_id)
    if cat is not None:
        return cat
    existing = [
        str(r["slug"])
        for r in conn.execute("SELECT slug FROM categories ORDER BY slug COLLATE NOCASE")
    ]
    hint = f"Available categories: {', '.join(existing)}." if existing else "No categories exist yet (run new-category first)."
    raise UserError(f"Category {slug_or_id!r} was not found. {hint}")


def list_categories(conn: sqlite3.Connection) -> list[CategorySummary]:
    """List all categories ordered by label with attribute and active-product counts."""
    rows = conn.execute(
        """
        SELECT
            c.id,
            c.slug,
            c.label,
            c.id_prefix,
            c.library_version,
            c.library_reviewed_version,
            c.created_at,
            COUNT(DISTINCT CASE WHEN a.retired_in IS NULL THEN a.id END) AS active_attributes,
            COUNT(DISTINCT CASE WHEN a.retired_in IS NULL AND a.flag <> '' AND a.fix_state <> 'keep' THEN a.id END) AS flagged_attributes,
            COUNT(DISTINCT CASE WHEN a.retired_in IS NULL AND a.fix_state = 'keep' THEN a.id END) AS kept_attributes,
            COUNT(DISTINCT CASE WHEN p.deleted_at IS NULL THEN p.id END) AS product_count
        FROM categories c
        LEFT JOIN attributes a ON a.category_id = c.id
        LEFT JOIN products p ON p.category_id = c.id
        GROUP BY c.id
        ORDER BY c.label COLLATE NOCASE, c.id
        """
    ).fetchall()
    return [
        CategorySummary(
            category=_row_to_category(r),
            active_attributes=int(r["active_attributes"]),
            flagged_attributes=int(r["flagged_attributes"]),
            kept_attributes=int(r["kept_attributes"]),
            product_count=int(r["product_count"]),
        )
        for r in rows
    ]


def bump_library_version(conn: sqlite3.Connection, category_id: int) -> int:
    """Increment ``library_version`` by 1 without clearing ``library_reviewed_version``.

    Keeping the previous ``library_reviewed_version`` still trips the D22 gate
    (``library_reviewed_version != library_version``) while preserving history.
    """
    conn.execute(
        "UPDATE categories SET library_version = library_version + 1 WHERE id = ?",
        (category_id,),
    )
    row = conn.execute(
        "SELECT library_version FROM categories WHERE id = ?",
        (category_id,),
    ).fetchone()
    if row is None:
        raise UserError(f"Category id {category_id} not found.")
    return int(row["library_version"])


def set_library_reviewed(
    conn: sqlite3.Connection,
    category_id: int,
    *,
    reviewed: bool = True,
    who: str = "",
    why: str = "",
) -> Category:
    """Set or clear the D22 Library reviewed gate for ``category_id`` and record the change."""
    cat = require_category(conn, category_id)
    new_val: int | None = cat.library_version if reviewed else None
    if cat.library_reviewed_version != new_val:
        conn.execute(
            "UPDATE categories SET library_reviewed_version = ? WHERE id = ?",
            (new_val, category_id),
        )
        record_change(
            conn,
            entity="category",
            entity_id=category_id,
            field="library_reviewed_version",
            old=None if cat.library_reviewed_version is None else str(cat.library_reviewed_version),
            new=None if new_val is None else str(new_val),
            who=who,
            why=why or ("Marked Library reviewed" if reviewed else "Cleared Library review mark"),
        )
    return require_category(conn, category_id)
