"""Tests for SQLite schema_v1, migrations, transactions, and WAL backups."""

from __future__ import annotations

import sqlite3
import unittest

from compliance_agent import db
from compliance_agent.db.migrations import MIGRATIONS, Migration
from compliance_agent.ui import UserError
from tests.helpers import temp_data_env


EXPECTED_TABLES = {
    "meta",
    "categories",
    "attributes",
    "datasheets",
    "products",
    "runs",
    "spec_values",
    "projects",
    "requirements",
    "project_products",
    "overrides",
    "scoring",
    "rank_runs",
    "rank_rows",
    "results",
    "changes",
}


class TestDatabaseAndMigrations(unittest.TestCase):
    def test_fresh_migration_0_to_1_and_idempotency(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.open_db(data_paths)
            try:
                self.assertEqual(db.schema_version(conn), db.LATEST_SCHEMA_VERSION)
                tables = {
                    row["name"]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                self.assertTrue(EXPECTED_TABLES.issubset(tables))

                # Default scoring rows seeded
                scores = {
                    row["key"]: row["value"]
                    for row in conn.execute(
                        "SELECT key, value FROM scoring WHERE scope = 'default' AND scope_id = 0"
                    )
                }
                self.assertEqual(scores["NOT STATED"], 0.25)
                self.assertEqual(scores["Mandatory"], 3.0)
                self.assertEqual(len(scores), 9)

                # Re-running migrate is a no-op
                self.assertEqual(
                    db.migrate(conn, migrations=MIGRATIONS, backups_dir=data_paths.backups),
                    (),
                )
            finally:
                conn.close()

    def test_forward_migration_creates_backup_and_failed_migration_rolls_back(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.open_db(data_paths)
            try:
                base_v = db.LATEST_SCHEMA_VERSION
                next_v = base_v + 1
                bad_v = base_v + 2

                def m_next_ok(c: sqlite3.Connection) -> None:
                    c.execute("CREATE TABLE extra_next (id INTEGER PRIMARY KEY)")
                    c.execute("INSERT INTO extra_next (id) VALUES (42)")

                migrations_next = (
                    *MIGRATIONS,
                    Migration(version=next_v, name="add_extra", apply=m_next_ok),
                )
                applied = db.migrate(
                    conn, migrations=migrations_next, backups_dir=data_paths.backups
                )
                self.assertEqual(applied, (next_v,))
                self.assertEqual(db.schema_version(conn), next_v)
                self.assertTrue(
                    list(data_paths.backups.glob(f"compliance_*_before-v{next_v}.db"))
                )

                def m_fail(c: sqlite3.Connection) -> None:
                    c.execute("CREATE TABLE should_rollback (id INTEGER PRIMARY KEY)")
                    raise RuntimeError("boom during migration")

                migrations_fail = (
                    *migrations_next,
                    Migration(version=bad_v, name="broken", apply=m_fail),
                )
                with self.assertRaises(RuntimeError):
                    db.migrate(
                        conn, migrations=migrations_fail, backups_dir=data_paths.backups
                    )

                # Version and schema remain cleanly at next_v.
                self.assertEqual(db.schema_version(conn), next_v)
                row = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'should_rollback'"
                ).fetchone()
                self.assertIsNone(row)

                # Opening with older code (only up to LATEST_SCHEMA_VERSION known) raises UserError.
                with self.assertRaises(UserError):
                    db.migrate(conn, migrations=MIGRATIONS)
            finally:
                conn.close()

    def test_v1_to_v2_migration_preserves_overrides_results_and_allows_reference_targets(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.connect_raw(data_paths.db)
            try:
                db.migrate(conn, migrations=MIGRATIONS[:1], backups_dir=data_paths.backups)
                self.assertEqual(db.schema_version(conn), 1)
                now = db.now_iso()
                with db.transaction(conn):
                    cat_id = conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('sb', 'Smartboard', 'SB', ?)",
                        (now,),
                    ).lastrowid
                    attr_id = conn.execute(
                        "INSERT INTO attributes(category_id, attr_id, name, check_type, default_priority) "
                        "VALUES (?, 'SB-A01', 'Screen size', 'MIN', 'Mandatory')",
                        (cat_id,),
                    ).lastrowid
                    attr2_id = conn.execute(
                        "INSERT INTO attributes(category_id, attr_id, name, check_type, default_priority) "
                        "VALUES (?, 'SB-A02', 'Wi-Fi', 'YESNO', 'Important')",
                        (cat_id,),
                    ).lastrowid
                    prod_id = conn.execute(
                        "INSERT INTO products(category_id, model, created_at) "
                        "VALUES (?, 'Alpha 100', ?)",
                        (cat_id, now),
                    ).lastrowid
                    proj_id = conn.execute(
                        "INSERT INTO projects(category_id, name, source, created_at, updated_at) "
                        "VALUES (?, 'P1', 'pdf', ?, ?)",
                        (cat_id, now, now),
                    ).lastrowid
                    req_id = conn.execute(
                        "INSERT INTO requirements(project_id, attribute_id, new_label, value_text, num, priority, updated_at) "
                        "VALUES (?, ?, '', '75', 75.0, 'Mandatory', ?)",
                        (proj_id, attr_id, now),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO overrides(project_id, product_id, requirement_id, result, note, set_at) "
                        "VALUES (?, ?, ?, 'EQUIVALENT', 'legacy note', ?)",
                        (proj_id, prod_id, req_id, now),
                    )
                    run_id = conn.execute(
                        "INSERT INTO rank_runs(project_id, ran_at, rank_order, top_n, settings_json) "
                        "VALUES (?, ?, 'Mandatory first', 5, '{}')",
                        (proj_id, now),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO results(rank_run_id, product_id, requirement_id, spec_value_id, outcome, overridden, reason) "
                        "VALUES (?, ?, ?, NULL, 'EQUIVALENT', 1, 'Override')",
                        (run_id, prod_id, req_id),
                    )

                applied = db.migrate(conn, migrations=MIGRATIONS[:2], backups_dir=data_paths.backups)
                self.assertEqual(applied, (2,))
                self.assertEqual(db.schema_version(conn), 2)

                ov = conn.execute("SELECT target_key, requirement_id, attribute_id, result FROM overrides").fetchone()
                self.assertEqual(ov["target_key"], f"req:{req_id}")
                self.assertEqual(ov["requirement_id"], req_id)
                self.assertIsNone(ov["attribute_id"])
                self.assertEqual(ov["result"], "EQUIVALENT")

                # Deleting the requirement leaves the historical snapshot result intact with requirement_id = NULL.
                with db.transaction(conn):
                    conn.execute("DELETE FROM requirements WHERE id = ?", (req_id,))
                    # Reference-attribute override & result (target_key='attr:<id>') are valid.
                    conn.execute(
                        "INSERT INTO overrides(project_id, product_id, target_key, requirement_id, attribute_id, result, note, set_at) "
                        "VALUES (?, ?, ?, NULL, ?, 'MEETS', 'ref ov', ?)",
                        (proj_id, prod_id, f"attr:{attr2_id}", attr2_id, now),
                    )
                res_row = conn.execute(
                    "SELECT target_key, requirement_id, display_id, outcome FROM results WHERE rank_run_id = ?",
                    (run_id,),
                ).fetchone()
                self.assertIsNone(res_row["requirement_id"])
                self.assertEqual(res_row["display_id"], "SB-A01")
                self.assertEqual(res_row["outcome"], "EQUIVALENT")
            finally:
                conn.close()

    def test_v2_to_v3_migration_preserves_all_child_tables_and_ranking(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.connect_raw(data_paths.db)
            try:
                db.migrate(conn, migrations=MIGRATIONS[:2], backups_dir=data_paths.backups)
                self.assertEqual(db.schema_version(conn), 2)
                now = db.now_iso()
                with db.transaction(conn):
                    cat_id = conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, library_reviewed_version, created_at) "
                        "VALUES ('sb', 'Smartboard', 'SB', 1, ?)",
                        (now,),
                    ).lastrowid
                    attr1_id = conn.execute(
                        "INSERT INTO attributes(category_id, attr_id, name, check_type, default_priority, sort_order) "
                        "VALUES (?, 'SB-A01', 'Screen size', 'MIN', 'Mandatory', 10)",
                        (cat_id,),
                    ).lastrowid
                    attr2_id = conn.execute(
                        "INSERT INTO attributes(category_id, attr_id, name, check_type, default_priority, sort_order) "
                        "VALUES (?, 'SB-A02', 'Wi-Fi', 'YESNO', 'Important', 20)",
                        (cat_id,),
                    ).lastrowid
                    p1_id = conn.execute(
                        "INSERT INTO products(category_id, model, brand, created_at) "
                        "VALUES (?, 'Alpha 100', 'Alpha', ?)",
                        (cat_id, now),
                    ).lastrowid
                    p2_id = conn.execute(
                        "INSERT INTO products(category_id, model, brand, created_at) "
                        "VALUES (?, 'Beta 200', 'Beta', ?)",
                        (cat_id, now),
                    ).lastrowid
                    sv1_id = conn.execute(
                        "INSERT INTO spec_values(product_id, attribute_id, value_text, num, stated, review, created_at) "
                        "VALUES (?, ?, '75', 75.0, 1, 'ok', ?)",
                        (p1_id, attr1_id, now),
                    ).lastrowid
                    proj_id = conn.execute(
                        "INSERT INTO projects(category_id, name, source, reference_product_id, stage, created_at, updated_at) "
                        "VALUES (?, 'Legacy Tender', 'pdf', ?, 'ranked', ?, ?)",
                        (cat_id, p2_id, now, now),
                    ).lastrowid
                    req_id = conn.execute(
                        "INSERT INTO requirements(project_id, attribute_id, new_label, value_text, num, priority, updated_at, sort_order) "
                        "VALUES (?, ?, '', '75', 75.0, 'Mandatory', ?, 10)",
                        (proj_id, attr1_id, now),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO project_products(project_id, product_id, ticked) VALUES (?, ?, 1), (?, ?, 0)",
                        (proj_id, p1_id, proj_id, p2_id),
                    )
                    conn.execute(
                        "INSERT INTO overrides(project_id, product_id, target_key, requirement_id, attribute_id, result, note, set_at) "
                        "VALUES (?, ?, ?, NULL, ?, 'EQUIVALENT', 'ref override', ?)",
                        (proj_id, p1_id, f"attr:{attr2_id}", attr2_id, now),
                    )
                    run_id = conn.execute(
                        "INSERT INTO rank_runs(project_id, ran_at, rank_order, top_n, settings_json) "
                        "VALUES (?, ?, 'Mandatory first', 5, '{}')",
                        (proj_id, now),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO rank_rows(rank_run_id, product_id, rank, score, status, mand_fails, mand_ns, fails, not_stated, review, unreviewed) "
                        "VALUES (?, ?, 1, 1.0, 'FULLY COMPLIANT', 0, 0, 0, 0, 0, 0)",
                        (run_id, p1_id),
                    )
                    conn.execute(
                        "INSERT INTO results(rank_run_id, product_id, target_key, requirement_id, attribute_id, "
                        "display_id, attr_name, check_type, unit, req_source, req_value_text, req_num, req_priority, "
                        "spec_value_id, spec_value_text, outcome, overridden, reason, sort_order) "
                        "VALUES (?, ?, ?, ?, ?, 'SB-A01', 'Screen size', 'MIN', 'inch', 'Client', '75', 75.0, 'Mandatory', ?, '75', 'MEETS', 0, '75 >= 75', 10)",
                        (run_id, p1_id, f"req:{req_id}", req_id, attr1_id, sv1_id),
                    )

                pre_projects = [tuple(r) for r in conn.execute("SELECT * FROM projects ORDER BY id")]
                pre_reqs = [tuple(r) for r in conn.execute("SELECT * FROM requirements ORDER BY id")]
                pre_ticks = [tuple(r) for r in conn.execute("SELECT * FROM project_products ORDER BY project_id, product_id")]
                pre_ovs = [tuple(r) for r in conn.execute("SELECT * FROM overrides ORDER BY project_id, product_id, target_key")]
                pre_runs = [tuple(r) for r in conn.execute("SELECT * FROM rank_runs ORDER BY id")]
                pre_rows = [tuple(r) for r in conn.execute("SELECT * FROM rank_rows ORDER BY rank_run_id, product_id")]
                pre_results = [tuple(r) for r in conn.execute("SELECT * FROM results ORDER BY rank_run_id, product_id, target_key")]

                applied = db.migrate(conn, migrations=MIGRATIONS[:3], backups_dir=data_paths.backups)
                self.assertEqual(applied, (3,))
                self.assertEqual(db.schema_version(conn), 3)
                self.assertTrue(list(data_paths.backups.glob("compliance_*_before-v3*.db")))
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)

                self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM projects ORDER BY id")], pre_projects)
                self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM requirements ORDER BY id")], pre_reqs)
                self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM project_products ORDER BY project_id, product_id")], pre_ticks)
                self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM overrides ORDER BY project_id, product_id, target_key")], pre_ovs)
                self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM rank_runs ORDER BY id")], pre_runs)
                self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM rank_rows ORDER BY rank_run_id, product_id")], pre_rows)
                self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM results ORDER BY rank_run_id, product_id, target_key")], pre_results)

                statuses = [r["status"] for r in conn.execute("SELECT status FROM products ORDER BY id")]
                self.assertEqual(statuses, ["stocked", "stocked"])

                with db.transaction(conn):
                    conn.execute(
                        "INSERT INTO projects(category_id, name, source, reference_product_id, stage, created_at, updated_at) "
                        "VALUES (?, 'Product Target', 'product', ?, 'checked', ?, ?)",
                        (cat_id, p2_id, now, now),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO projects(category_id, name, source, created_at, updated_at) "
                            "VALUES (?, 'Bad Source', 'bogus', ?, ?)",
                            (cat_id, now, now),
                        )
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO products(category_id, model, status, created_at) "
                            "VALUES (?, 'Bad Status', 'retired', ?)",
                            (cat_id, now),
                        )
            finally:
                conn.close()

    def test_v3_to_v4_migration_separates_identical_sha_datasheets(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.connect_raw(data_paths.db)
            try:
                db.migrate(conn, migrations=MIGRATIONS[:3], backups_dir=data_paths.backups)
                self.assertEqual(db.schema_version(conn), 3)
                now = db.now_iso()
                with db.transaction(conn):
                    conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) VALUES ('sb', 'Smartboard', 'SB', ?)",
                        (now,),
                    )
                    cat_id = conn.execute("SELECT id FROM categories WHERE slug = 'sb'").fetchone()["id"]
                    conn.execute(
                        "INSERT INTO datasheets(category_id, rel_path, file_name, sha256, pages, blank_pages, added_at) "
                        "VALUES (?, 'categories/sb/datasheets/Prod A.pdf', 'Prod A.pdf', 'same_sha_123', 1, '', ?)",
                        (cat_id, now),
                    )

                applied = db.migrate(conn, migrations=MIGRATIONS, backups_dir=data_paths.backups)
                self.assertEqual(applied, (4,))
                self.assertEqual(db.schema_version(conn), 4)
                self.assertTrue(list(data_paths.backups.glob("compliance_*_before-v4*.db")))

                # Identical SHA-256 under a different filename creates a second row, not an overwrite.
                from compliance_agent.db import repo_products

                with db.transaction(conn):
                    ds2 = repo_products.upsert_datasheet(
                        conn,
                        category_id=cat_id,
                        rel_path="categories/sb/datasheets/Prod B.pdf",
                        file_name="Prod B.pdf",
                        sha256="same_sha_123",
                        pages=1,
                    )
                rows = conn.execute(
                    "SELECT id, rel_path, file_name, sha256 FROM datasheets ORDER BY rel_path"
                ).fetchall()
                self.assertEqual(len(rows), 2)
                self.assertEqual([(r["rel_path"], r["file_name"], r["sha256"]) for r in rows], [
                    ("categories/sb/datasheets/Prod A.pdf", "Prod A.pdf", "same_sha_123"),
                    ("categories/sb/datasheets/Prod B.pdf", "Prod B.pdf", "same_sha_123"),
                ])
                self.assertEqual(rows[1]["id"], ds2.id)

                # Updating an existing rel_path keeps the same row id.
                with db.transaction(conn):
                    ds2_again = repo_products.upsert_datasheet(
                        conn,
                        category_id=cat_id,
                        rel_path="categories/sb/datasheets/Prod B.pdf",
                        file_name="Prod B.pdf",
                        sha256="same_sha_123",
                        pages=2,
                    )
                self.assertEqual(ds2_again.id, ds2.id)

                # Duplicate (category_id, rel_path) is still rejected.
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO datasheets(category_id, rel_path, file_name, sha256, pages, blank_pages, added_at) "
                            "VALUES (?, 'categories/sb/datasheets/Prod B.pdf', 'Prod B.pdf', 'other_sha', 1, '', ?)",
                            (cat_id, now),
                        )
            finally:
                conn.close()

    def test_v3_to_v4_migration_merges_duplicate_rel_path_datasheets(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.connect_raw(data_paths.db)
            try:
                db.migrate(conn, migrations=MIGRATIONS[:3], backups_dir=data_paths.backups)
                self.assertEqual(db.schema_version(conn), 3)
                with db.transaction(conn):
                    cat_id = conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('sb', 'Smartboard', 'SB', '2026-12-01T09:00:00')"
                    ).lastrowid
                    attr_id = conn.execute(
                        "INSERT INTO attributes(category_id, attr_id, name, check_type, default_priority, sort_order) "
                        "VALUES (?, 'SB-A01', 'Brightness', 'MIN', 'Important', 10)",
                        (cat_id,),
                    ).lastrowid
                    ds_old = conn.execute(
                        "INSERT INTO datasheets(category_id, rel_path, file_name, sha256, pages, blank_pages, added_at) "
                        "VALUES (?, 'datasheets/sb/Alpha.pdf', 'Alpha.pdf', 'old_sha', 1, '', '2026-12-01T10:00:00')",
                        (cat_id,),
                    ).lastrowid
                    p_del = conn.execute(
                        "INSERT INTO products(category_id, model, current_datasheet_id, created_at, deleted_at) "
                        "VALUES (?, 'Alpha', ?, '2026-12-01T10:05:00', '2026-12-02T10:00:00')",
                        (cat_id, ds_old),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO spec_values(product_id, attribute_id, datasheet_id, value_text, stated, review, created_at) "
                        "VALUES (?, ?, ?, '400', 1, 'auto', '2026-12-01T10:05:00')",
                        (p_del, attr_id, ds_old),
                    )

                    # Replace PDF under the same path and re-import.
                    ds_new = conn.execute(
                        "INSERT INTO datasheets(category_id, rel_path, file_name, sha256, pages, blank_pages, added_at) "
                        "VALUES (?, 'datasheets/sb/Alpha.pdf', 'Alpha.pdf', 'new_sha', 2, '', '2026-12-03T10:00:00')",
                        (cat_id,),
                    ).lastrowid
                    p_act = conn.execute(
                        "INSERT INTO products(category_id, model, current_datasheet_id, created_at) "
                        "VALUES (?, 'Alpha', ?, '2026-12-03T10:05:00')",
                        (cat_id, ds_new),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO spec_values(product_id, attribute_id, datasheet_id, value_text, stated, review, created_at) "
                        "VALUES (?, ?, ?, '500', 1, 'auto', '2026-12-03T10:05:00')",
                        (p_act, attr_id, ds_new),
                    )

                    # Second pair where neither row is linked to an active product -> newest added_at wins.
                    conn.execute(
                        "INSERT INTO datasheets(category_id, rel_path, file_name, sha256, pages, blank_pages, added_at) "
                        "VALUES (?, 'datasheets/sb/DeletedOnly.pdf', 'DeletedOnly.pdf', 'del_old', 1, '', '2026-12-01T08:00:00')",
                        (cat_id,),
                    )
                    conn.execute(
                        "INSERT INTO datasheets(category_id, rel_path, file_name, sha256, pages, blank_pages, added_at) "
                        "VALUES (?, 'datasheets/sb/DeletedOnly.pdf', 'DeletedOnly.pdf', 'del_new', 1, '', '2026-12-05T08:00:00')",
                        (cat_id,),
                    )
            finally:
                conn.close()

            # Program must open and upgrade cleanly via db.open_db.
            app_conn = db.open_db(data_paths, daily_backup=False)
            try:
                self.assertEqual(db.schema_version(app_conn), 4)
                self.assertEqual(app_conn.execute("PRAGMA foreign_key_check").fetchall(), [])

                alpha_rows = app_conn.execute(
                    "SELECT id, sha256 FROM datasheets WHERE category_id = ? AND rel_path = 'datasheets/sb/Alpha.pdf'",
                    (cat_id,),
                ).fetchall()
                self.assertEqual(len(alpha_rows), 1)
                kept_alpha_id = int(alpha_rows[0]["id"])
                self.assertEqual(alpha_rows[0]["sha256"], "new_sha")

                prod_ds = [
                    r["current_datasheet_id"]
                    for r in app_conn.execute("SELECT id, current_datasheet_id FROM products ORDER BY id")
                ]
                self.assertEqual(prod_ds, [kept_alpha_id, kept_alpha_id])

                sv_ds = [
                    r["datasheet_id"]
                    for r in app_conn.execute("SELECT id, datasheet_id FROM spec_values ORDER BY id")
                ]
                self.assertEqual(sv_ds, [kept_alpha_id, kept_alpha_id])

                del_only = app_conn.execute(
                    "SELECT sha256 FROM datasheets WHERE category_id = ? AND rel_path = 'datasheets/sb/DeletedOnly.pdf'",
                    (cat_id,),
                ).fetchall()
                self.assertEqual([r["sha256"] for r in del_only], ["del_new"])
            finally:
                app_conn.close()

    def test_nested_transaction_savepoint_rollback(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.open_db(data_paths)
            try:
                now = db.now_iso()
                with db.transaction(conn):
                    conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('sb', 'Smartboard', 'SB', ?)",
                        (now,),
                    )
                    with self.assertRaises(ValueError):
                        with db.transaction(conn):
                            conn.execute(
                                "INSERT INTO categories(slug, label, id_prefix, created_at) "
                                "VALUES ('vc', 'Video Conf', 'VC', ?)",
                                (now,),
                            )
                            raise ValueError("inner rollback")

                slugs = [
                    r["slug"]
                    for r in conn.execute("SELECT slug FROM categories ORDER BY id")
                ]
                self.assertEqual(slugs, ["sb"])
            finally:
                conn.close()

    def test_schema_constraints_and_partial_unique_indexes(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn = db.open_db(data_paths)
            try:
                now = db.now_iso()
                with db.transaction(conn):
                    cat_id = conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('smartboard', 'Smartboard', 'SB', ?)",
                        (now,),
                    ).lastrowid
                    attr_id = conn.execute(
                        "INSERT INTO attributes(category_id, attr_id, name, check_type, default_priority) "
                        "VALUES (?, 'SB-A01', 'Screen size', 'MIN', 'Mandatory')",
                        (cat_id,),
                    ).lastrowid
                    prod_id = conn.execute(
                        "INSERT INTO products(category_id, model, created_at) "
                        "VALUES (?, 'Model-X', ?)",
                        (cat_id, now),
                    ).lastrowid

                # Foreign key enforced.
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO attributes(category_id, attr_id, name, check_type, default_priority) "
                            "VALUES (9999, 'XX-A01', 'Bad', 'MIN', 'Mandatory')"
                        )

                # Case-insensitive active product uniqueness blocks duplicate active model.
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO products(category_id, model, created_at) "
                            "VALUES (?, 'model-x', ?)",
                            (cat_id, now),
                        )

                # Soft-deleting allows re-importing the same model name.
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE products SET deleted_at = ? WHERE id = ?",
                        (now, prod_id),
                    )
                    prod2_id = conn.execute(
                        "INSERT INTO products(category_id, model, created_at) "
                        "VALUES (?, 'Model-X', ?)",
                        (cat_id, now),
                    ).lastrowid

                # one_current partial unique index on spec_values allows superseded history.
                with db.transaction(conn):
                    sv1 = conn.execute(
                        "INSERT INTO spec_values(product_id, attribute_id, value_text, stated, review, created_at) "
                        "VALUES (?, ?, '65', 1, 'auto', ?)",
                        (prod2_id, attr_id, now),
                    ).lastrowid
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO spec_values(product_id, attribute_id, value_text, stated, review, created_at) "
                            "VALUES (?, ?, '75', 1, 'auto', ?)",
                            (prod2_id, attr_id, now),
                        )
                with db.transaction(conn):
                    sv2 = conn.execute(
                        "INSERT INTO spec_values(product_id, attribute_id, value_text, stated, review, superseded_by, created_at) "
                        "VALUES (?, ?, '75', 1, 'ok', ?, ?)",
                        (prod2_id, attr_id, sv1, now),
                    ).lastrowid
                    # Flip: sv2 becomes current, sv1 points to sv2
                    conn.execute(
                        "UPDATE spec_values SET superseded_by = ? WHERE id = ?",
                        (sv2, sv1),
                    )
                    conn.execute(
                        "UPDATE spec_values SET superseded_by = NULL WHERE id = ?",
                        (sv2,),
                    )

                # projects.source allows 'pdf', 'typed', 'text' and soft-delete frees name.
                with db.transaction(conn):
                    p_id = conn.execute(
                        "INSERT INTO projects(category_id, name, source, created_at, updated_at) "
                        "VALUES (?, 'Client A', 'text', ?, ?)",
                        (cat_id, now, now),
                    ).lastrowid
                    conn.execute(
                        "UPDATE projects SET deleted_at = ? WHERE id = ?",
                        (now, p_id),
                    )
                    p2_id = conn.execute(
                        "INSERT INTO projects(category_id, name, source, created_at, updated_at) "
                        "VALUES (?, 'client a', 'pdf', ?, ?)",
                        (cat_id, now, now),
                    ).lastrowid

                # requirements must have either attribute_id or new_label, never both or neither.
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO requirements(project_id, attribute_id, new_label, updated_at) "
                            "VALUES (?, NULL, '', ?)",
                            (p2_id, now),
                        )
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO requirements(project_id, attribute_id, new_label, updated_at) "
                            "VALUES (?, ?, 'NEW-01', ?)",
                            (p2_id, attr_id, now),
                        )

                # scoring prevents invalid scope_id for default vs category.
                with self.assertRaises(sqlite3.IntegrityError):
                    with db.transaction(conn):
                        conn.execute(
                            "INSERT INTO scoring(scope, scope_id, key, value) "
                            "VALUES ('default', 1, 'MEETS', 1.0)"
                        )
            finally:
                conn.close()

    def test_locked_database_raises_user_error(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            conn1 = db.open_db(data_paths, daily_backup=False)
            conn2 = db.connect_raw(data_paths.db)
            try:
                conn2.execute("PRAGMA busy_timeout = 100")
                conn1.execute("BEGIN IMMEDIATE")
                with self.assertRaises(UserError) as ctx:
                    with db.transaction(conn2):
                        pass
                self.assertIn("in use by another window or command", str(ctx.exception))
            finally:
                if conn1.in_transaction:
                    conn1.execute("ROLLBACK")
                conn2.close()
                conn1.close()

    def test_dd08_invalid_database_raises_plain_user_error_without_modifying_file(self) -> None:
        with temp_data_env() as (_root, data_paths, _location_file):
            payload = b"Not a valid SQLite database file!\x00\xff"
            data_paths.db.parent.mkdir(parents=True, exist_ok=True)
            data_paths.db.write_bytes(payload)

            with self.assertRaises(UserError) as ctx:
                db.open_db(data_paths, daily_backup=False)

            msg = str(ctx.exception)
            self.assertIn("compliance.db", msg)
            self.assertIn("backups", msg)
            self.assertEqual(data_paths.db.read_bytes(), payload)
            self.assertFalse(data_paths.db.with_name(f"{data_paths.db.name}-wal").exists())
            self.assertFalse(data_paths.db.with_name(f"{data_paths.db.name}-shm").exists())

    def test_ee03_restore_db_and_service_safety_guards(self) -> None:
        from compliance_agent import ui
        from compliance_agent.__main__ import main as cli_main
        from compliance_agent.services.init_cmd import backup_database, init_data_folder, restore_database
        from tests.helpers import CaptureUI

        with temp_data_env() as (root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)

            # Seed an initial category ("cat-before"), take backup, then mutate DB ("cat-after") + leave a -wal file.
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('cat-before', 'Before', 'CB', '2026-12-16T00:00:00')"
                    )
            finally:
                conn.close()

            with ui.use(CaptureUI()):
                b_res = backup_database(data_dir=data_paths.root, reason="good")
            backup_file = b_res.backup_path

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    conn.execute(
                        "INSERT INTO categories(slug, label, id_prefix, created_at) "
                        "VALUES ('cat-after', 'After', 'CA', '2026-12-16T01:00:00')"
                    )
            finally:
                conn.close()
            # Simulate a leftover -wal/-shm sidecar next to compliance.db.
            wal_file = data_paths.db.with_name(f"{data_paths.db.name}-wal")
            shm_file = data_paths.db.with_name(f"{data_paths.db.name}-shm")
            wal_file.write_bytes(b"stale-wal-bytes")
            shm_file.write_bytes(b"stale-shm-bytes")

            # 1. Corrupt backup rejected without modifying live DB.
            bad_backup = root / "bad_backup.db"
            bad_backup.write_bytes(b"corrupt")
            with self.assertRaises(UserError):
                db.restore_db(data_paths, bad_backup)

            # 2. Backup from newer schema version rejected.
            newer_backup = root / "newer_schema.db"
            newer_conn = sqlite3.connect(newer_backup)
            try:
                newer_conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                newer_conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
                    (str(db.LATEST_SCHEMA_VERSION + 5),),
                )
                newer_conn.commit()
            finally:
                newer_conn.close()
            with self.assertRaises(UserError) as ctx_new:
                db.restore_db(data_paths, newer_backup)
            self.assertIn("newer", str(ctx_new.exception).lower())

            # 3. Restore refused while another connection holds a lock.
            lock_conn = db.connect_raw(data_paths.db)
            try:
                lock_conn.execute("BEGIN IMMEDIATE")
                with self.assertRaises(UserError) as ctx_lock:
                    db.restore_db(data_paths, backup_file)
                self.assertIn("in use by another window", str(ctx_lock.exception))
            finally:
                if lock_conn.in_transaction:
                    lock_conn.execute("ROLLBACK")
                lock_conn.close()
            # Ensure leftover WAL/SHM still tested on real restore even if lock_conn reopened WAL.
            wal_file.write_bytes(b"stale-wal-bytes")
            shm_file.write_bytes(b"stale-shm-bytes")

            # 4. Declining confirmation (default No) in restore_database leaves DB untouched.
            decline_ui = CaptureUI()
            with ui.use(decline_ui):
                declined = restore_database(backup_file, data_dir=data_paths.root)
            self.assertIsNone(declined)

            # 5. Confirmed restore creates pre-restore safety backup, removes old -wal/-shm, and restores content.
            confirm_ui = CaptureUI(answers=[True])
            with ui.use(confirm_ui):
                res = restore_database(backup_file, data_dir=data_paths.root)
            self.assertIsNotNone(res)
            assert res is not None
            self.assertTrue(res.safety_backup_path.is_file())
            self.assertTrue(confirm_ui.questions and "[y/N]" in confirm_ui.questions[0])
            self.assertFalse(wal_file.exists())
            self.assertFalse(shm_file.exists())

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                slugs = [r["slug"] for r in conn.execute("SELECT slug FROM categories").fetchall()]
                self.assertEqual(slugs, ["cat-before"])
            finally:
                conn.close()

            # 6. CLI `restore <backup_file> --yes` also succeeds cleanly.
            rc = cli_main(["restore", str(backup_file), "--data-dir", str(data_paths.root), "--yes"])
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
