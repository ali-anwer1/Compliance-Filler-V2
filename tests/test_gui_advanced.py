"""Non-Tk tests for Step 7.8 Advanced screen models, service round-trips, and Phase 7 completion."""

from __future__ import annotations

import csv
import json
import os
import sys
import time
import unittest
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.db import repo_categories, repo_library, repo_products, repo_specs
from compliance_agent.domain import AttributeDraft
from compliance_agent.gui import model
from compliance_agent.gui.model import ai as ai_model
from compliance_agent.services.cleanup import clean_old_logs, find_old_logs
from compliance_agent.services.compare import compare_model
from compliance_agent.services.evaluate import evaluate_category, init_golden
from compliance_agent.services.init_cmd import backup_database, init_data_folder
from compliance_agent.services.models import RunCostRow, RunsCostSummary
from compliance_agent.services.replies import (
    SavedReplyInfo,
    UseReplyResult,
    cached_products,
    delete_reply,
    saved_replies,
    use_reply,
)
from compliance_agent.validate.specs import ValidatedSpecRow
from tests.helpers import HAS_TKINTER, CaptureUI, make_pdf, temp_data_env


class TestGuiAdvanced(unittest.TestCase):
    def test_architectural_invariants_and_all_steps_built(self) -> None:
        # gui/model/ai.py must contain zero tkinter imports.
        assert ai_model.__file__ is not None
        ai_src = Path(ai_model.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", ai_src)
        self.assertNotIn("from tkinter", ai_src)

        # screens/advanced.py has zero sqlite3/db imports.
        adv_path = Path(ai_model.__file__).resolve().parents[1] / "screens" / "advanced.py"
        adv_src = adv_path.read_text(encoding="utf-8")
        self.assertNotIn("import sqlite3", adv_src)
        self.assertNotIn("from compliance_agent import db", adv_src)
        self.assertNotIn("compliance_agent.db", adv_src)

        # Every sidebar step in Phase 7 is now marked built (None).
        unbuilt = [(k, lbl, step) for k, lbl, step in model.STEPS if step is not None]
        self.assertEqual(unbuilt, [])

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_advanced_screen_imports_cleanly(self) -> None:
        import compliance_agent.gui.screens.advanced as adv_screen  # noqa: F401

        self.assertIn("compliance_agent.gui.screens.advanced", sys.modules)
        self.assertTrue(hasattr(adv_screen, "AdvancedScreen"))

    def test_advanced_pure_python_model_helpers(self) -> None:
        choices = [
            model.AiChoice("openai – gpt-6-luna (cloud)", "openai", "gpt-6-luna", "gpt-6-luna", False),
            model.AiChoice("local – qwen3.5:4b (local)", "local", "qwen3.5:4b", "qwen3.5:4b", True),
        ]
        replies = [
            SavedReplyInfo(
                key="openai/gpt-6-luna",
                profile="openai",
                model="gpt-6-luna",
                created="2026-12-01T10:00:00",
                files=(Path("a.json"),),
                in_catalogue=True,
            ),
            SavedReplyInfo(
                key="local/qwen3.5:4b",
                profile="local",
                model="qwen3.5:4b",
                created="2026-12-01T10:05:00",
                files=(Path("b.json"),),
                in_catalogue=False,
            ),
        ]
        rows = model.reply_rows(choices, replies)
        self.assertEqual(rows[0]["active"], "✓")
        self.assertEqual(rows[1]["active"], "")
        self.assertEqual(rows[0]["saved"], "2026-12-01 10:00")

        prev = UseReplyResult(
            rows=12,
            changed=3,
            kept_ok=4,
            lost_ok=1,
            pending=2,
            reply_file=Path("b.json"),
        )
        uq = model.use_reply_question("Alpha-75", "local – qwen3.5:4b (local)", prev)
        self.assertIn("12 value(s)", uq)
        self.assertIn("3 differ", uq)
        self.assertIn("4 row(s) set to OK keep OK", uq)
        self.assertIn("1 OK row(s) get a new value", uq)

        cq = model.compare_question(
            "Alpha-75",
            [choices[1]],
            [model.AverageCost(calls=2, avg_seconds=18.0, avg_cost_usd=0.0)],
        )
        self.assertIn("local – qwen3.5:4b", cq)
        self.assertIn("about 18 s", cq)
        self.assertNotIn("US$", cq)

        summary = RunsCostSummary(
            rows=(
                RunCostRow("2026-12", "openai", "gpt-6-luna", "openai", calls=4, cache_hits=2, input_tokens=5000, output_tokens=800, cost_usd=0.1234, seconds=72.0),
            ),
            total_cost_usd=0.1234,
            total_calls=4,
            total_cache_hits=2,
        )
        c_rows = model.cost_table_rows(summary)
        self.assertEqual(c_rows[0]["calls"], 4)
        self.assertEqual(c_rows[0]["hits"], 2)
        self.assertEqual(c_rows[0]["cost"], "0.1234")
        self.assertIn("Total so far: US$0.1234 over 4 AI call(s) (2 cache hit(s)).", model.cost_summary_text(summary))
        self.assertEqual(
            model.cost_summary_text(RunsCostSummary(rows=(), total_cost_usd=0.0, total_calls=0, total_cache_hits=0)),
            "No AI calls logged yet.",
        )

        clean_q = model.clean_logs_question(
            [Path("D:/Data/logs/specs/old_run")],
            30,
            Path("D:/Data"),
            Path("D:/Data/bin"),
        )
        self.assertIn("older than", clean_q.replace("not changed for 30 days", "older than 30 days"))
        self.assertIn(str(Path("logs", "specs", "old_run")), clean_q)
        self.assertIn("GUI error logs stay untouched", clean_q)

    def test_advanced_services_round_trip(self) -> None:
        with temp_data_env() as (_root, data_paths, location_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(
                        conn, slug="smartboard", label="Smartboard", id_prefix="SB"
                    )
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("SB-A01", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 10),
                        ],
                    )
                    prod = repo_products.create_product(
                        conn,
                        category_id=cat.id,
                        model="Alpha-75",
                        brand="Alpha",
                        notes="Imported by script – openai / gpt-6-luna",
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=prod.id,
                        rows=[
                            ValidatedSpecRow("Alpha-75", "SB-A01", 75, "75", 75.0, None, None, 1, "p.1", 1, "Screen size: 75 inch", "", "ok", []),
                        ],
                        attr_id_to_db={attrs[0].attr_id: attrs[0].id},
                        datasheet_id=None,
                        run_id=None,
                    )
            finally:
                conn.close()

            make_pdf(
                data_paths.category_datasheets("smartboard") / "Alpha-75.pdf",
                [["Alpha-75 Interactive Display", "Screen size: 75 inch diagonal panel, alternative 86 inch model."]],
            )

            # Seed two cached specs replies for Alpha-75 (openai + local).
            for prof_name, ai_model_id, val, quote in (
                ("openai", "gpt-6-luna", "75", "Screen size: 75 inch"),
                ("local", "qwen3.5:4b", "86", "alternative 86 inch model"),
            ):
                cache_dir = data_paths.cache / prof_name / "specs"
                cache_dir.mkdir(parents=True, exist_ok=True)
                (cache_dir / f"Alpha-75__abc12345.json").write_text(
                    json.dumps(
                        {
                            "model": ai_model_id,
                            "created": "2026-12-01T10:00:00",
                            "seconds": 3.0,
                            "input_tokens": 100,
                            "output_tokens": 40,
                            "raw": json.dumps(
                                {
                                    "model": "Alpha-75",
                                    "brand": "Alpha",
                                    "configuration": "",
                                    "rows": [
                                        {
                                            "id": "SB-A01",
                                            "value": val,
                                            "source": "p.1",
                                            "quote": quote,
                                            "options": "",
                                        }
                                    ],
                                }
                            ),
                        }
                    ),
                    encoding="utf-8",
                )

            self.assertEqual(
                cached_products("smartboard", data_dir=data_paths.root, location_file=location_file),
                ["Alpha-75"],
            )
            reps = saved_replies("smartboard", "Alpha-75", data_dir=data_paths.root, location_file=location_file)
            self.assertEqual({r.key for r in reps}, {"openai/gpt-6-luna", "local/qwen3.5:4b"})

            # Compare workbook across both cached replies.
            with ui.use(CaptureUI()):
                cmp_res = compare_model("smartboard", "Alpha-75", data_dir=data_paths.root, location_file=location_file)
            self.assertTrue(cmp_res.workbook_path.is_file())
            self.assertEqual(cmp_res.differ, 1)

            # Dry-run & apply local reply -> updates SQLite value.
            prev = use_reply(
                "smartboard",
                "Alpha-75",
                "local/qwen3.5:4b",
                dry_run=True,
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertEqual(prev.changed, 1)
            with ui.use(CaptureUI()):
                applied = use_reply(
                    "smartboard",
                    "Alpha-75",
                    "local/qwen3.5:4b",
                    dry_run=False,
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertEqual(applied.changed, 1)

            # Golden file init + checked evaluation.
            with ui.use(CaptureUI()):
                gold_path = init_golden(
                    "smartboard",
                    "Alpha-75",
                    profile="openai",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(gold_path.is_file())

            with open(gold_path, encoding="utf-8-sig", newline="") as fh:
                g_rows = list(csv.DictReader(fh))
            g_rows[0]["Expected"] = "75"
            g_rows[0]["Checked"] = "Y"
            with open(gold_path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(g_rows[0].keys()))
                writer.writeheader()
                writer.writerows(g_rows)

            with ui.use(CaptureUI()):
                ev_res = evaluate_category(
                    "smartboard",
                    data_dir=data_paths.root,
                    location_file=location_file,
                )
            self.assertTrue(ev_res.report_csv.is_file())
            by_label = {t.run_label: t for t in ev_res.totals}
            self.assertEqual(by_label["openai gpt-6-luna"].correct, 1)
            self.assertEqual(by_label["local qwen3.5:4b"].wrong, 1)

            # Delete one reply moves it to bin/.
            bin_dir = delete_reply(
                "smartboard",
                "Alpha-75",
                "openai/gpt-6-luna",
                data_dir=data_paths.root,
                location_file=location_file,
            )
            self.assertTrue(bin_dir.is_dir())
            self.assertEqual(
                [r.key for r in saved_replies("smartboard", "Alpha-75", data_dir=data_paths.root, location_file=location_file)],
                ["local/qwen3.5:4b"],
            )

            # Database backup + old logs cleanup.
            with ui.use(CaptureUI()):
                bk = backup_database(data_dir=data_paths.root, reason="manual", location_file=location_file)
            self.assertTrue(bk.backup_path.is_file())

            old_run = data_paths.logs / "specs" / "2025-01" / "20250101_old"
            old_run.mkdir(parents=True, exist_ok=True)
            old_file = old_run / "summary.txt"
            old_file.write_text("old log", encoding="utf-8")
            old_ts = time.time() - 60 * 86400
            os.utime(old_file, (old_ts, old_ts))
            os.utime(old_run, (old_ts, old_ts))

            found_old = find_old_logs(30, data_dir=data_paths.root, location_file=location_file)
            self.assertTrue(found_old)
            cleaned = clean_old_logs(30, data_dir=data_paths.root, location_file=location_file)
            self.assertIsNotNone(cleaned.bin_dir)
            self.assertFalse(old_run.exists())
            self.assertFalse(old_file.exists())


if __name__ == "__main__":
    unittest.main()
