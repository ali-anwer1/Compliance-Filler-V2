"""End-to-end Phase 2 tests for specs import, review, delete/re-import, replies, eval, compare, and models."""

from __future__ import annotations

import csv
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl
import requests

from compliance_agent import db, ui
from compliance_agent.config import ProfileConfig, load_settings
from compliance_agent.db import repo_categories, repo_changes, repo_library, repo_products, repo_specs
from compliance_agent.domain import AttributeDraft, SpecDecision
from compliance_agent.llm.providers import MockProvider, ProviderError, Reply
from compliance_agent.services.cleanup import delete_products
from compliance_agent.services.compare import compare_model
from compliance_agent.services.evaluate import evaluate_category, init_golden
from compliance_agent.services.import_specs import import_specs
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.models import FIT_BYTES, list_ai_models
from compliance_agent.services.replies import delete_reply, saved_replies, use_reply
from compliance_agent.services.review import (
    add_datasheets,
    apply_spec_review_decisions,
    list_pending_reviews,
)
from compliance_agent.ui import UserError
from tests.helpers import CaptureUI, make_pdf, temp_data_env


def _setup_category(data_paths) -> int:
    conn = db.open_db(data_paths, daily_backup=False)
    try:
        with db.transaction(conn):
            cat = repo_categories.create_category(conn, slug="smartboard", label="Smartboard", id_prefix="SB")
            repo_library.insert_initial_attributes(
                conn,
                cat.id,
                [
                    AttributeDraft("SB-A01", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen; display", "", "", 10),
                    AttributeDraft("SB-A02", "A Display", "Weight", "kg", "MAX", "Important", "Weight.", "weight", "box", "", 20),
                    AttributeDraft("SB-B01", "B Connectivity", "Wi-Fi", "", "YESNO", "Important", "Built-in Wi-Fi.", "wi fi; wifi", "", "", 30),
                ],
            )
            return cat.id
    finally:
        conn.close()


def _spec_reply(model: str, brand: str, rows: list[tuple[str, str, str]]) -> str:
    return json.dumps({
        "model": model,
        "brand": brand,
        "configuration": "",
        "rows": [
            {"id": rid, "value": val, "source": "p.1", "quote": quote, "options": ""}
            for rid, val, quote in rows
        ],
    })


class TestCatalogueServices(unittest.TestCase):
    def test_import_specs_review_supersede_delete_and_reimport(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            cat_id = _setup_category(data_paths)
            mock_dir = root / "mock"
            mock_dir.mkdir()
            ds_dir = data_paths.category_datasheets("smartboard")

            # Prepare loose datasheets (Alpha 100 has a blank page 2; Beta 200 has a Pending row).
            alpha_src = root / "incoming_ds" / "Alpha 100.pdf"
            beta_src = root / "incoming_ds" / "Beta 200.pdf"
            make_pdf(alpha_src, [
                ["Alpha 100 Interactive Display", "Display: 75 inch screen", "Weight: 42 kg", "Built-in Wi-Fi 6"],
                [],
            ])
            make_pdf(beta_src, [
                ["Beta 200 Panel", "Display: 65 inch screen", "Box weight: 50 kg", "Built-in Wi-Fi"],
            ])

            # add_datasheets copies without moving, and skips duplicates/non-PDFs.
            add_res = add_datasheets(
                "smartboard",
                [alpha_src, beta_src, alpha_src, root / "missing.txt"],
                data_dir=data_paths.root,
            )
            self.assertEqual(len(add_res.added), 2)
            self.assertEqual(len(add_res.skipped), 2)
            self.assertTrue(alpha_src.is_file())

            (mock_dir / "Alpha 100.json").write_text(
                _spec_reply("Alpha 100", "AlphaCorp", [
                    ("SB-A01", "75", "Display: 75 inch screen"),
                    ("SB-A02", "42", "Weight: 42 kg"),
                    ("SB-B01", "Yes", "Built-in Wi-Fi 6"),
                ]),
                encoding="utf-8",
            )
            (mock_dir / "Beta 200.json").write_text(
                _spec_reply("Beta 200", "BetaCorp", [
                    ("SB-A01", "65", "Display: 65 inch screen"),
                    ("SB-A02", "50", "Box weight: 50 kg"),  # exclude hit -> Pending
                    ("SB-B01", "No", "Display: 65 inch screen"),  # value No + missing keyword -> Pending
                ]),
                encoding="utf-8",
            )

            # Dry run leaves DB untouched and must never prompt or move files (B-13).
            dry_cap = CaptureUI(answers=[True])
            with ui.use(dry_cap):
                dry_res = import_specs(
                    "smartboard",
                    profile="mock",
                    dry_run=True,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(dry_res.imported, ())
            self.assertEqual(dry_cap.questions, [])
            self.assertTrue((ds_dir / "Alpha 100.pdf").is_file())
            self.assertIn("page(s) 2 have almost no text", dry_cap.output_text)

            # Real import; answer=True moves datasheets into brand folders and updates rel_path.
            real_cap = CaptureUI(answers=[True])
            with ui.use(real_cap):
                res = import_specs(
                    "smartboard",
                    profile="mock",
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(len(real_cap.questions), 1)
            self.assertEqual(res.imported, ("Alpha 100", "Beta 200"))
            self.assertEqual(res.pending_count, 2)
            self.assertTrue((ds_dir / "AlphaCorp" / "Alpha 100.pdf").is_file())
            self.assertTrue((ds_dir / "BetaCorp" / "Beta 200.pdf").is_file())

            # Re-running skips already imported products; --reread without --dry-run is refused.
            with self.assertRaises(UserError):
                import_specs("smartboard", profile="mock", reread=True, data_dir=data_paths.root, mock_dir=mock_dir)
            with ui.use(cap):
                res_skip = import_specs("smartboard", profile="mock", offer_folders=False, data_dir=data_paths.root, mock_dir=mock_dir)
            self.assertEqual(res_skip.skipped, ("Alpha 100", "Beta 200"))

            # Verify pending reviews & all-or-nothing review decisions with supersede chain.
            with ui.use(cap):
                pending = list_pending_reviews("smartboard", data_dir=data_paths.root)
            self.assertEqual({(p.model, p.attr_id) for p in pending}, {("Beta 200", "SB-A02"), ("Beta 200", "SB-B01")})

            # One invalid decision aborts entire batch.
            with self.assertRaises(UserError):
                with ui.use(cap):
                    apply_spec_review_decisions(
                        "smartboard",
                        [
                            SpecDecision("Beta 200", "SB-A02", "Not stated"),
                            SpecDecision("Beta 200", "SB-B01", "Fix", value="maybe"),
                        ],
                        data_dir=data_paths.root,
                    )
            with ui.use(cap):
                self.assertEqual(len(list_pending_reviews("smartboard", data_dir=data_paths.root)), 2)

            # Valid decisions save atomically, supersede changed values, and log changes.
            with ui.use(cap):
                changed = apply_spec_review_decisions(
                    "smartboard",
                    [
                        SpecDecision("Beta 200", "SB-A02", "Not stated"),
                        SpecDecision("Beta 200", "SB-B01", "Fix", value="Yes"),
                    ],
                    who="reviewer",
                    data_dir=data_paths.root,
                )
            self.assertEqual(changed, 2)
            with ui.use(cap):
                self.assertEqual(list_pending_reviews("smartboard", data_dir=data_paths.root), [])

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                beta = repo_products.get_product(conn, cat_id, "Beta 200")
                assert beta is not None
                specs_map = {sv.attr_id: sv for sv in repo_specs.list_current_specs(conn, beta.id)}
                self.assertEqual(specs_map["SB-A02"].value_text, "Not stated")
                self.assertEqual(specs_map["SB-A02"].review, "ok")
                self.assertEqual(specs_map["SB-B01"].value_text, "Yes")
                self.assertEqual(specs_map["SB-B01"].yes_no, 1)
                self.assertEqual(len(repo_specs.list_spec_history(conn, beta.id, specs_map["SB-B01"].attribute_id)), 2)
                self.assertTrue(any(c.entity == "spec_value" for c in repo_changes.list_changes(conn)))
            finally:
                conn.close()

            # Soft-delete Beta 200 -> files move to bin/, and re-importing Beta 200 works cleanly.
            with ui.use(cap):
                del_res = delete_products("smartboard", ["Beta 200"], who="reviewer", data_dir=data_paths.root)
            self.assertEqual(del_res.deleted, ("Beta 200",))
            self.assertIsNotNone(del_res.bin_dir)
            self.assertTrue((del_res.bin_dir / "deleted.json").is_file())
            self.assertFalse((ds_dir / "BetaCorp" / "Beta 200.pdf").exists())

            add_datasheets("smartboard", [beta_src], data_dir=data_paths.root)
            with ui.use(cap):
                re_res = import_specs(
                    "smartboard",
                    profile="mock",
                    only="Beta 200",
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(re_res.imported, ("Beta 200",))

    def test_replies_eval_compare_and_models(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            # Configure two profiles so we have a cloud-style reference and local reply in cache.
            settings_text = data_paths.settings.read_text(encoding="utf-8")
            settings_text += '\n[profiles.mock_alt]\nprovider = "mock"\npdf_mode = "text"\n'
            data_paths.settings.write_text(settings_text, encoding="utf-8")

            _setup_category(data_paths)
            mock_dir = root / "mock"
            mock_dir.mkdir()
            make_pdf(data_paths.category_datasheets("smartboard") / "Gamma 86.pdf", [
                ["Gamma 86 Display", "Display: 86 inch screen", "Weight: 60 kg", "Built-in Wi-Fi 6E"],
            ])
            (mock_dir / "Gamma 86.json").write_text(
                _spec_reply("Gamma 86", "Gamma", [
                    ("SB-A01", "86", "Display: 86 inch screen"),
                    ("SB-A02", "58", "Weight: 60 kg"),  # wrong number -> Pending
                    ("SB-B01", "Yes", "Built-in Wi-Fi 6E"),
                ]),
                encoding="utf-8",
            )

            with ui.use(cap):
                import_specs(
                    "smartboard",
                    profile="mock",
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
                # Mark SB-B01 OK by hand so we can test D80 preserving OK on unchanged values.
                apply_spec_review_decisions(
                    "smartboard",
                    [SpecDecision("Gamma 86", "SB-B01", "OK")],
                    data_dir=data_paths.root,
                )

            # Write a second cached reply under openai/gpt-6-luna so compare & use_reply see 2 models.
            (data_paths.cache / "openai" / "specs").mkdir(parents=True, exist_ok=True)
            (data_paths.cache / "openai" / "specs" / "Gamma 86__abc__def.json").write_text(
                json.dumps({
                    "model": "gpt-6-luna",
                    "raw": _spec_reply("Gamma 86", "Gamma", [
                        ("SB-A01", "86", "Display: 86 inch screen"),
                        ("SB-A02", "60", "Weight: 60 kg"),
                        ("SB-B01", "Yes", "Built-in Wi-Fi 6E"),
                    ]),
                    "seconds": 3.0,
                    "input_tokens": 500,
                    "output_tokens": 100,
                }),
                encoding="utf-8",
            )

            replies = saved_replies("smartboard", "Gamma 86", data_dir=data_paths.root)
            self.assertEqual(len(replies), 2)

            # Dry-run use_reply, then apply it: SB-A02 changes (58 -> 60), SB-B01 keeps OK.
            with ui.use(cap):
                dry_use = use_reply("smartboard", "Gamma 86", "openai/gpt-6-luna", dry_run=True, data_dir=data_paths.root)
                real_use = use_reply("smartboard", "Gamma 86", "openai/gpt-6-luna", data_dir=data_paths.root)
            self.assertEqual((dry_use.changed, dry_use.kept_ok), (1, 1))
            self.assertEqual((real_use.changed, real_use.kept_ok), (1, 1))

            # Compare generates Compare + Details Excel workbook.
            with ui.use(cap):
                cmp_res = compare_model("smartboard", "Gamma 86", data_dir=data_paths.root)
            self.assertEqual(cmp_res.differ, 1)
            self.assertEqual(cmp_res.reference, "openai gpt-6-luna")
            wb = openpyxl.load_workbook(cmp_res.workbook_path)
            self.assertEqual(wb.sheetnames, ["Compare", "Details"])
            wb.close()

            # Eval: init_golden creates blank Expected, then fill Expected + Checked and score.
            with ui.use(cap):
                gold_path = init_golden("smartboard", "Gamma 86", profile="mock", data_dir=data_paths.root)
            with open(gold_path, encoding="utf-8-sig", newline="") as fh:
                gold_rows = list(csv.DictReader(fh))
            for row in gold_rows:
                row["Checked"] = "Y"
                row["Expected"] = {"SB-A01": "86", "SB-A02": "60", "SB-B01": "Yes"}[row["ID"]]
            with open(gold_path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(gold_rows[0]))
                writer.writeheader()
                writer.writerows(gold_rows)

            with ui.use(cap):
                ev_res = evaluate_category("smartboard", data_dir=data_paths.root)
            by_run = {t.run_label: t for t in ev_res.totals}
            self.assertEqual(by_run["openai gpt-6-luna"].correct, 3)
            self.assertEqual(by_run["mock ?"].wrong, 1)
            self.assertEqual(by_run["mock ?"].slipped, 0)  # SB-A02 was Pending!

            # delete_reply moves only that reply's cache files to bin/.
            bin_dir = delete_reply("smartboard", "Gamma 86", "mock/?", data_dir=data_paths.root)
            self.assertTrue((bin_dir / "deleted.json").is_file())
            self.assertEqual(len(saved_replies("smartboard", "Gamma 86", data_dir=data_paths.root)), 1)

            # list_ai_models lists local Ollama models via mocked /api/tags.
            settings = load_settings(data_paths.settings)
            def fake_get(url, timeout=None):
                r = requests.Response()
                r.status_code = 200
                r._content = (
                    f'{{"models":[{{"name":"big-model:30b","size":{FIT_BYTES + 100},"details":{{"parameter_size":"30B"}}}}]}}'
                ).encode("utf-8")
                return r

            with patch("compliance_agent.llm.providers.requests.get", side_effect=fake_get):
                entries = list_ai_models(settings, include_mock=True, check_local=True)
            local_entry = next(e for e in entries if e.where == "local")
            self.assertEqual(local_entry.models[0].name, "big-model:30b")
            self.assertGreater(local_entry.models[0].size, FIT_BYTES)

    def test_dry_run_records_live_spend_and_cache_hit_records_zero_cost(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            _setup_category(data_paths)
            mock_dir = root / "mock"
            mock_dir.mkdir()
            make_pdf(data_paths.category_datasheets("smartboard") / "Delta 75.pdf", [
                ["Delta 75 Display", "Display: 75 inch screen", "Weight: 50 kg", "Built-in Wi-Fi 6E"],
            ])
            raw_json = _spec_reply("Delta 75", "Delta", [
                ("SB-A01", "75", "Display: 75 inch screen"),
                ("SB-A02", "50", "Weight: 50 kg"),
                ("SB-B01", "Yes", "Built-in Wi-Fi 6E"),
            ])

            def paid_mock_call(self_mock, prompt, schema, doc, web=False):
                return Reply(
                    raw=raw_json,
                    input_tokens=1000,
                    cached_tokens=200,
                    output_tokens=300,
                    web_calls=1,
                    seconds=1.5,
                    cost_usd=0.05,
                )

            with patch.object(MockProvider, "call", new=paid_mock_call):
                with ui.use(cap):
                    import_specs(
                        "smartboard",
                        profile="mock",
                        dry_run=True,
                        offer_folders=False,
                        data_dir=data_paths.root,
                        mock_dir=mock_dir,
                    )
                    # Second run hits disk cache and should log 0 tokens/cost.
                    import_specs(
                        "smartboard",
                        profile="mock",
                        dry_run=False,
                        offer_folders=False,
                        data_dir=data_paths.root,
                        mock_dir=mock_dir,
                    )

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                rows = conn.execute(
                    "SELECT command, cache_hit, input_tokens, cached_tokens, output_tokens, web_calls, cost_usd "
                    "FROM runs ORDER BY id ASC"
                ).fetchall()
                self.assertEqual(len(rows), 2)
                self.assertEqual(
                    (rows[0]["command"], rows[0]["cache_hit"], rows[0]["input_tokens"], rows[0]["cached_tokens"],
                     rows[0]["output_tokens"], rows[0]["web_calls"], rows[0]["cost_usd"]),
                    ("specs (dry-run)", 0, 1000, 200, 300, 1, 0.05),
                )
                self.assertEqual(
                    (rows[1]["command"], rows[1]["cache_hit"], rows[1]["input_tokens"], rows[1]["cached_tokens"],
                     rows[1]["output_tokens"], rows[1]["web_calls"], rows[1]["cost_usd"]),
                    ("specs", 1, 0, 0, 0, 0, 0.0),
                )
            finally:
                conn.close()

    def test_t02_unreadable_and_encrypted_pdfs_fail_per_file_and_continue(self) -> None:
        from pypdf import PdfWriter

        with temp_data_env() as (root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            _setup_category(data_paths)
            ds_dir = data_paths.category_datasheets("smartboard")
            ds_dir.mkdir(parents=True, exist_ok=True)
            mock_dir = root / "mock"
            mock_dir.mkdir()

            (ds_dir / "BrokenModel.pdf").write_bytes(b"corrupt pdf bytes")
            locked_pdf = ds_dir / "LockedModel.pdf"
            writer = PdfWriter()
            writer.add_blank_page(200, 200)
            writer.encrypt("secret")
            with open(locked_pdf, "wb") as fh:
                writer.write(fh)

            make_pdf(
                ds_dir / "GoodModel.pdf",
                [["GoodModel Interactive Display", "Display: 75 inch screen", "Weight: 42 kg", "Built-in Wi-Fi 6"]],
            )
            (mock_dir / "GoodModel.json").write_text(
                _spec_reply(
                    "GoodModel",
                    "GoodBrand",
                    [
                        ("SB-A01", "75", "Display: 75 inch screen"),
                        ("SB-A02", "42", "Weight: 42 kg"),
                        ("SB-B01", "Yes", "Built-in Wi-Fi 6"),
                    ],
                ),
                encoding="utf-8",
            )

            with ui.use(cap):
                dry_res = import_specs(
                    "smartboard",
                    profile="mock",
                    dry_run=True,
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual([name for name, _ in dry_res.failed], ["BrokenModel", "LockedModel"])
            self.assertIn("BrokenModel.pdf", dry_res.failed[0][1])
            self.assertIn("password-protected", dry_res.failed[1][1])

            cap.messages.clear()
            with ui.use(cap):
                res = import_specs(
                    "smartboard",
                    profile="mock",
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(res.imported, ("GoodModel",))
            self.assertEqual([name for name, _ in res.failed], ["BrokenModel", "LockedModel"])
            self.assertIn("FAILED", cap.output_text)

    def test_u03_offline_operating_mode_recheck_flags_auto_and_preserves_ok(self) -> None:
        from compliance_agent.__main__ import main as cli_main
        from compliance_agent.services.review import recheck_spec_operating_modes
        from compliance_agent.validate.specs import ValidatedSpecRow

        with temp_data_env() as (_root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(
                        conn, slug="projector", label="Projector", id_prefix="PR"
                    )
                    attrs = repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("PR-A01", "A Light", "Light source life", "hours", "MIN", "Important", "Normal mode.", "life", "", "", 10),
                            AttributeDraft("PR-A02", "A Noise", "Fan noise", "dB", "MAX", "Optional", "Normal mode.", "noise", "", "", 20),
                            AttributeDraft("PR-A03", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal.", "screen", "", "", 30),
                        ],
                    )
                    attr_map = {a.attr_id: a.id for a in attrs}
                    p1 = repo_products.create_product(conn, category_id=cat.id, model="Proj-AutoConfig", brand="BrandA")
                    p2 = repo_products.create_product(conn, category_id=cat.id, model="Proj-OK", brand="BrandB")

                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p1.id,
                        datasheet_id=None,
                        run_id=None,
                        attr_id_to_db=attr_map,
                        rows=[
                            ValidatedSpecRow(
                                model="Proj-AutoConfig",
                                attr_id="PR-A01",
                                value=30000,
                                value_text="30000",
                                num=30000.0,
                                num2=None,
                                yes_no=None,
                                stated=1,
                                source="p.1; best of options",
                                page=1,
                                quote="Light source life: 20,000 h (Normal) / 30,000 h (Eco)",
                                options="Normal: 20,000 h",
                                review="auto_config",
                                reasons=[],
                            ),
                            ValidatedSpecRow(
                                model="Proj-AutoConfig",
                                attr_id="PR-A02",
                                value=28,
                                value_text="28",
                                num=28.0,
                                num2=None,
                                yes_no=None,
                                stated=1,
                                source="p.1",
                                page=1,
                                quote="Noise: 32 dB (Normal) / 28 dB (Eco)",
                                options="",
                                review="auto",
                                reasons=[],
                            ),
                            ValidatedSpecRow(
                                model="Proj-AutoConfig",
                                attr_id="PR-A03",
                                value=100,
                                value_text="100",
                                num=100.0,
                                num2=None,
                                yes_no=None,
                                stated=1,
                                source="p.1; best of options",
                                page=1,
                                quote="Screen size: 80 / 100 inch",
                                options="80 inch",
                                review="auto_config",
                                reasons=[],
                            ),
                        ],
                    )
                    repo_specs.insert_spec_values(
                        conn,
                        product_id=p2.id,
                        datasheet_id=None,
                        run_id=None,
                        attr_id_to_db=attr_map,
                        rows=[
                            ValidatedSpecRow(
                                model="Proj-OK",
                                attr_id="PR-A01",
                                value=20000,
                                value_text="20000",
                                num=20000.0,
                                num2=None,
                                yes_no=None,
                                stated=1,
                                source="p.1",
                                page=1,
                                quote="Light source life: 20,000 h (Normal) / 30,000 h (Eco)",
                                options="Eco: 30,000 h",
                                review="ok",
                                reasons=[],
                            ),
                        ],
                    )
            finally:
                conn.close()

            # Offline check moves auto/auto_config mode rows to pending and leaves ok rows unchanged.
            with ui.use(cap):
                res = recheck_spec_operating_modes("projector", who="tester", data_dir=data_paths.root)

            self.assertEqual([(h.model, h.attr_id, h.prev_review) for h in res.flagged], [
                ("Proj-AutoConfig", "PR-A01", "auto_config"),
                ("Proj-AutoConfig", "PR-A02", "auto"),
            ])
            self.assertEqual([(h.model, h.attr_id, h.prev_review) for h in res.ok_matches], [
                ("Proj-OK", "PR-A01", "ok"),
            ])
            self.assertIn("kept OK", cap.output_text)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                p1_specs = {sv.attr_id: sv for sv in repo_specs.list_current_specs(conn, p1.id)}
                p2_specs = {sv.attr_id: sv for sv in repo_specs.list_current_specs(conn, p2.id)}
                self.assertEqual(p1_specs["PR-A01"].review, "pending")
                self.assertEqual(p1_specs["PR-A02"].review, "pending")
                self.assertIn("operating mode", p1_specs["PR-A01"].why)
                # Real hardware options stay auto_config; human-approved row stays ok.
                self.assertEqual(p1_specs["PR-A03"].review, "auto_config")
                self.assertEqual(p2_specs["PR-A01"].review, "ok")
                changes = repo_changes.list_changes(conn)
                self.assertTrue(any(c.field == "review" and c.new == "pending" for c in changes))
            finally:
                conn.close()

            # CLI `review --check-modes` smoke check (now 0 auto/auto_config left, 1 OK listed).
            cli_cap = CaptureUI()
            with ui.use(cli_cap):
                rc = cli_main(["review", "--data-dir", str(data_paths.root), "--category", "projector", "--check-modes"])
            self.assertEqual(rc, 0)
            self.assertIn("Proj-OK", cli_cap.output_text)

    def test_identical_pdf_bytes_stay_separate_and_nonfatal_error_continues_batch(self) -> None:
        with temp_data_env() as (root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            cat_id = _setup_category(data_paths)
            mock_dir = root / "mock"
            mock_dir.mkdir()
            ds_dir = data_paths.category_datasheets("smartboard")

            # Two distinct filenames containing identical PDF bytes.
            copy_a = ds_dir / "Copy A.pdf"
            copy_b = ds_dir / "Copy B.pdf"
            make_pdf(copy_a, [["Shared Datasheet", "Display: 75 inch screen", "Weight: 50 kg", "Built-in Wi-Fi 6E"]])
            copy_b.write_bytes(copy_a.read_bytes())

            (mock_dir / "Copy A.json").write_text(
                _spec_reply("Copy A", "BrandX", [
                    ("SB-A01", "75", "Display: 75 inch screen"),
                    ("SB-A02", "50", "Weight: 50 kg"),
                    ("SB-B01", "Yes", "Built-in Wi-Fi 6E"),
                ]),
                encoding="utf-8",
            )
            (mock_dir / "Copy B.json").write_text(
                _spec_reply("Copy B", "BrandX", [
                    ("SB-A01", "75", "Display: 75 inch screen"),
                    ("SB-A02", "50", "Weight: 50 kg"),
                    ("SB-B01", "Yes", "Built-in Wi-Fi 6E"),
                ]),
                encoding="utf-8",
            )

            with ui.use(cap):
                res = import_specs(
                    "smartboard",
                    profile="mock",
                    dry_run=False,
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )
            self.assertEqual(res.failed, ())
            self.assertEqual(len(res.imported), 2)

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                ds_rows = conn.execute(
                    "SELECT d.id, d.rel_path, d.sha256, p.model "
                    "FROM products p JOIN datasheets d ON d.id = p.current_datasheet_id "
                    "WHERE p.category_id = ? ORDER BY d.rel_path",
                    (cat_id,),
                ).fetchall()
                self.assertEqual(len(ds_rows), 2)
                self.assertTrue(ds_rows[0]["rel_path"].endswith("Copy A.pdf"))
                self.assertTrue(ds_rows[1]["rel_path"].endswith("Copy B.pdf"))
                self.assertEqual(ds_rows[0]["sha256"], ds_rows[1]["sha256"])
                self.assertNotEqual(ds_rows[0]["id"], ds_rows[1]["id"])
            finally:
                conn.close()

            # Deleting Copy A leaves Copy B's datasheet row and PDF intact.
            with ui.use(cap):
                delete_products("smartboard", ["Copy A"], data_dir=data_paths.root)
            self.assertFalse(copy_a.exists())
            self.assertTrue(copy_b.is_file())

            # A non-fatal ProviderError (such as Ollama read timeout) records one FAILED file and continues.
            timeout_pdf = ds_dir / "Timeout Model.pdf"
            ok_pdf = ds_dir / "Working Model.pdf"
            make_pdf(timeout_pdf, [["Timeout Model Datasheet", "Display: 86 inch screen", "Weight: 60 kg", "Built-in Wi-Fi 6E"]])
            make_pdf(ok_pdf, [["Working Model Datasheet", "Display: 86 inch screen", "Weight: 60 kg", "Built-in Wi-Fi 6E"]])

            def flaky_call(self_mock, prompt, schema, doc, web=False):
                if doc.pdf and doc.pdf.stem == "Timeout Model":
                    raise ProviderError("local Ollama timed out after 300 s.", fatal=False)
                return Reply(
                    raw=_spec_reply("Working Model", "BrandY", [
                        ("SB-A01", "86", "Display: 86 inch screen"),
                        ("SB-A02", "60", "Weight: 60 kg"),
                        ("SB-B01", "Yes", "Built-in Wi-Fi 6E"),
                    ]),
                )

            with patch.object(MockProvider, "call", new=flaky_call):
                with ui.use(cap):
                    res2 = import_specs(
                        "smartboard",
                        profile="mock",
                        dry_run=False,
                        offer_folders=False,
                        data_dir=data_paths.root,
                        mock_dir=mock_dir,
                    )
            self.assertEqual(len(res2.failed), 1)
            self.assertIn("Timeout Model", res2.failed[0][0])
            self.assertIn("timed out", res2.failed[0][1])
            self.assertEqual(res2.imported, ("Working Model",))

    def test_x03_brand_folder_move_reuses_deleted_datasheet_row_and_rolls_back_on_db_error(self) -> None:
        import sqlite3

        with temp_data_env() as (root, data_paths, location_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_paths.root, save_location_file=False, location_file=location_file)
            cat_id = _setup_category(data_paths)
            mock_dir = root / "mock"
            mock_dir.mkdir()
            ds_dir = data_paths.category_datasheets("smartboard")

            # 1. Import Alpha 100 and accept brand folder move -> datasheets/smartboard/AlphaCorp/Alpha 100.pdf.
            make_pdf(ds_dir / "Alpha 100.pdf", [["Alpha 100 V1", "Display: 75 inch screen", "Weight: 42 kg", "Built-in Wi-Fi 6"]])
            (mock_dir / "Alpha 100.json").write_text(
                _spec_reply("Alpha 100", "AlphaCorp", [
                    ("SB-A01", "75", "Display: 75 inch screen"),
                    ("SB-A02", "42", "Weight: 42 kg"),
                    ("SB-B01", "Yes", "Built-in Wi-Fi 6"),
                ]),
                encoding="utf-8",
            )
            with ui.use(CaptureUI(answers=[True])):
                res1 = import_specs("smartboard", profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)
            self.assertEqual(res1.imported, ("Alpha 100",))
            brand_pdf = ds_dir / "AlphaCorp" / "Alpha 100.pdf"
            self.assertTrue(brand_pdf.is_file())

            # 2. Delete Alpha 100 (its deleted datasheets row still holds the AlphaCorp rel_path).
            with ui.use(cap):
                delete_products("smartboard", ["Alpha 100"], data_dir=data_paths.root)
            self.assertFalse(brand_pdf.exists())

            # 3. Put a revised PDF in the category folder and re-import, accepting the brand folder move.
            revised_pdf = ds_dir / "Alpha 100.pdf"
            make_pdf(revised_pdf, [["Alpha 100 Revised V2", "Display: 86 inch screen", "Weight: 45 kg", "Built-in Wi-Fi 6"]])
            (mock_dir / "Alpha 100.json").write_text(
                _spec_reply("Alpha 100", "AlphaCorp", [
                    ("SB-A01", "86", "Display: 86 inch screen"),
                    ("SB-A02", "45", "Weight: 45 kg"),
                    ("SB-B01", "Yes", "Built-in Wi-Fi 6"),
                ]),
                encoding="utf-8",
            )
            with ui.use(CaptureUI(answers=[True])):
                res2 = import_specs("smartboard", profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)
            self.assertEqual(res2.imported, ("Alpha 100",))
            self.assertFalse(revised_pdf.exists())
            self.assertTrue(brand_pdf.is_file())

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                prod = repo_products.get_product(conn, cat_id, "Alpha 100", include_deleted=False)
                assert prod is not None and prod.current_datasheet_id is not None
                ds_row = conn.execute("SELECT rel_path FROM datasheets WHERE id = ?", (prod.current_datasheet_id,)).fetchone()
                self.assertIsNotNone(ds_row)
                self.assertEqual(ds_row["rel_path"], "datasheets/smartboard/AlphaCorp/Alpha 100.pdf")
            finally:
                conn.close()

            # 4. If DB update fails during brand move, the file move is rolled back so disk and DB match.
            beta_pdf = ds_dir / "Beta 200.pdf"
            make_pdf(beta_pdf, [["Beta 200", "Display: 65 inch screen", "Weight: 38 kg", "Built-in Wi-Fi 6"]])
            (mock_dir / "Beta 200.json").write_text(
                _spec_reply("Beta 200", "BetaCorp", [
                    ("SB-A01", "65", "Display: 65 inch screen"),
                    ("SB-A02", "38", "Weight: 38 kg"),
                    ("SB-B01", "Yes", "Built-in Wi-Fi 6"),
                ]),
                encoding="utf-8",
            )
            with patch(
                "compliance_agent.db.repo_products.relocate_datasheet_path",
                side_effect=sqlite3.OperationalError("simulated db error"),
            ):
                with ui.use(CaptureUI(answers=[True])):
                    res3 = import_specs("smartboard", profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)
            self.assertEqual(res3.imported, ("Beta 200",))
            self.assertTrue(beta_pdf.is_file())
            self.assertFalse((ds_dir / "BetaCorp" / "Beta 200.pdf").exists())

    def test_z08_html_saved_as_pdf_skipped_before_ai_and_others_continue(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            _setup_category(data_paths)
            ds_dir = data_paths.category_datasheets("smartboard")
            ds_dir.mkdir(parents=True, exist_ok=True)
            mock_dir = root / "mock"
            mock_dir.mkdir()

            # HTML file saved with a .pdf extension must fail cleanly without any AI call.
            (ds_dir / "01_WebSave.pdf").write_bytes(b"<!DOCTYPE html><html><body>Blocked page</body></html>")
            make_pdf(
                ds_dir / "02_Valid.pdf",
                [["02_Valid panel", "Display: 75 inch screen", "Weight: 42 kg", "Built-in Wi-Fi 6"]],
            )
            (mock_dir / "02_Valid.json").write_text(
                _spec_reply(
                    "02_Valid",
                    "AlphaCorp",
                    [
                        ("SB-A01", "75", "Display: 75 inch screen"),
                        ("SB-A02", "42", "Weight: 42 kg"),
                        ("SB-B01", "Yes", "Built-in Wi-Fi 6"),
                    ],
                ),
                encoding="utf-8",
            )

            seen_calls: list[str] = []
            orig_call = MockProvider.call

            def spy_call(self, prompt, schema, doc, web=False):
                seen_calls.append(doc.pdf.name)
                return orig_call(self, prompt, schema, doc, web=web)

            with patch.object(MockProvider, "call", spy_call):
                with ui.use(cap):
                    res = import_specs("smartboard", profile="mock", data_dir=data_paths.root, mock_dir=mock_dir)

            self.assertEqual(res.imported, ("02_Valid",))
            self.assertEqual(len(res.failed), 1)
            self.assertEqual(res.failed[0][0], "01_WebSave")
            self.assertIn("This file is not a PDF. It may be a saved web page.", res.failed[0][1])
            self.assertEqual(seen_calls, ["02_Valid.pdf"])

    def test_bb01_blank_datasheet_with_no_stated_values_is_not_added(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            cat_id = _setup_category(data_paths)
            ds_dir = data_paths.category_datasheets("smartboard")
            ds_dir.mkdir(parents=True, exist_ok=True)
            mock_dir = root / "mock"
            mock_dir.mkdir()

            make_pdf(
                ds_dir / "BlankSheet.pdf",
                [["BlankSheet marketing brochure cover page with plenty of general text and no specs."]],
            )
            (mock_dir / "BlankSheet.json").write_text(
                _spec_reply(
                    "BlankSheet",
                    "",
                    [
                        ("SB-A01", "Not stated", ""),
                        ("SB-A02", "Not stated", ""),
                        ("SB-B01", "Not stated", ""),
                    ],
                ),
                encoding="utf-8",
            )

            with ui.use(cap):
                res = import_specs(
                    "smartboard",
                    profile="mock",
                    offer_folders=False,
                    data_dir=data_paths.root,
                    mock_dir=mock_dir,
                )

            self.assertEqual(res.imported, ())
            self.assertEqual(len(res.failed), 1)
            self.assertEqual(res.failed[0][0], "BlankSheet")
            self.assertIn("no stated", res.failed[0][1].casefold())
            self.assertIn("no stated", cap.output_text.casefold())

            conn = db.open_db(data_paths, daily_backup=False)
            try:
                self.assertEqual(repo_products.list_products(conn, cat_id, include_deleted=False), [])
            finally:
                conn.close()

    def test_bb08_apply_spec_decisions_negative_value_check(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            cap = CaptureUI()
            with ui.use(cap):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(conn, slug="wifi", label="Wi-Fi", id_prefix="WF")
                    repo_library.insert_initial_attributes(
                        conn,
                        cat.id,
                        [
                            AttributeDraft("WF-A01", "A Support", "Warranty", "years", "MIN", "Important", "Years.", "warranty", "", "", 10),
                            AttributeDraft("WF-A02", "B Capacity", "Client capacity", "clients", "MIN", "Important", "Max clients.", "clients", "", "", 20),
                            AttributeDraft("WF-A03", "C Environment", "Operating temperature", "°C", "COVERS", "Important", "Operating range.", "temperature", "", "", 30),
                            AttributeDraft("WF-A04", "D Radio", "Wi-Fi", "", "YESNO", "Important", "Built-in Wi-Fi.", "wi-fi", "", "", 40),
                        ],
                    )
            finally:
                conn.close()

            ds_dir = data_paths.category_datasheets("wifi")
            ds_dir.mkdir(parents=True, exist_ok=True)
            mock_dir = root / "mock"
            mock_dir.mkdir()
            make_pdf(
                ds_dir / "AP_One.pdf",
                [["AP_One Access Point with Wi-Fi", "Warranty: 3 years", "Clients: 200", "Operating Temp: -20 to 60 C"]],
            )
            (mock_dir / "AP_One.json").write_text(
                _spec_reply(
                    "AP_One",
                    "NetCo",
                    [
                        ("WF-A01", "Not stated", ""),
                        ("WF-A02", "Not stated", ""),
                        ("WF-A03", "Not stated", ""),
                        ("WF-A04", "Yes", "AP_One Access Point with Wi-Fi"),
                    ],
                ),
                encoding="utf-8",
            )
            with ui.use(cap):
                import_specs("wifi", profile="mock", offer_folders=False, data_dir=data_paths.root, mock_dir=mock_dir)

            # Negative warranty years and negative client counts must be refused.
            with self.assertRaises(UserError) as ctx_yr:
                apply_spec_review_decisions(
                    "wifi",
                    [SpecDecision(model="AP_One", attr_id="WF-A01", decision="Fix", value="-3")],
                    data_dir=data_paths.root,
                )
            self.assertIn("negative", str(ctx_yr.exception).casefold())

            with self.assertRaises(UserError) as ctx_cl:
                apply_spec_review_decisions(
                    "wifi",
                    [SpecDecision(model="AP_One", attr_id="WF-A02", decision="Fix", value="-5")],
                    data_dir=data_paths.root,
                )
            self.assertIn("negative", str(ctx_cl.exception).casefold())

            # Negative temperatures must still work (both COVERS span and single temperature).
            saved = apply_spec_review_decisions(
                "wifi",
                [SpecDecision(model="AP_One", attr_id="WF-A03", decision="Fix", value="-20 to 60")],
                data_dir=data_paths.root,
            )
            self.assertEqual(saved, 1)

    def test_dd01_cutoff_datasheet_reply_does_not_add_product_and_can_rerun(self) -> None:
        with temp_data_env() as (root, data_paths, loc_file):
            with ui.use(CaptureUI()):
                init_data_folder(data_dir=data_paths.root, location_file=loc_file, save_location_file=False)
            cat_id = _setup_category(data_paths)
            ds_dir = data_paths.category_datasheets("smartboard")
            ds_dir.mkdir(parents=True, exist_ok=True)
            mock_dir = root / "mock"
            mock_dir.mkdir()
            make_pdf(
                ds_dir / "CutoffBoard.pdf",
                [["CutoffBoard Interactive Panel", "Display: 75 inch screen", "Weight: 42 kg"]],
            )
            partial = _spec_reply("CutoffBoard", "Vendor", [("SB-A01", "75", "Display: 75 inch screen")])
            with patch.object(MockProvider, "call", return_value=Reply(raw=partial, incomplete=True)):
                with ui.use(CaptureUI()):
                    res = import_specs(
                        "smartboard", profile="mock", offer_folders=False,
                        data_dir=data_paths.root, mock_dir=mock_dir,
                    )
            self.assertEqual(res.imported, ())
            self.assertEqual(len(res.failed), 1)
            self.assertIn("again", res.failed[0][1].casefold())
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                self.assertEqual(repo_products.list_products(conn, cat_id, include_deleted=False), [])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
