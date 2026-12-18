"""Advanced screen: compare AI models, golden eval, SQLite AI cost table, backup, cleanup, & tests.

# ported from legacy gui/screens/advanced.py
Reads and writes strictly through ``compliance_agent.services.*`` (no SQLite/db imports).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any

from compliance_agent import ui as app_ui
from compliance_agent.gui import model
from compliance_agent.gui.model.ai import AiChoice
from compliance_agent.gui.widgets import BG, PANEL, Panel, Screen, ScrollPage, Table, heading, muted
from compliance_agent.services.cleanup import OldLogsResult, clean_old_logs, find_old_logs
from compliance_agent.services.compare import CompareResult, compare_model
from compliance_agent.services.evaluate import EvalResult, evaluate_category, init_golden
from compliance_agent.services.import_specs import ImportSpecsResult, import_specs
from compliance_agent.services.init_cmd import BackupResult, backup_database
from compliance_agent.services.models import RunsCostSummary, runs_cost_summary
from compliance_agent.services.replies import (
    SavedReplyInfo,
    UseReplyResult,
    cached_products,
    delete_reply,
    saved_replies,
    use_reply,
)
from compliance_agent.services.review import list_products_with_specs


class AdvancedScreen(Screen):
    """Advanced tools for comparing models, running golden evals, checking spend, and maintenance."""

    title = "Advanced"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.replies: list[SavedReplyInfo] = []
        self.cmp_others: list[AiChoice] = []
        self.cost_summary: RunsCostSummary | None = None
        self._load_token = 0
        self._replies_token = 0

        page = ScrollPage(self)
        page.pack(fill="both", expand=True)

        top = tk.Frame(page.body, bg=BG)
        top.pack(fill="x", pady=(0, 10))
        heading(top, "Advanced", 16, bg=BG).pack(side="left")
        muted(
            top,
            "For checking AI accuracy, comparing models, costs, and troubleshooting – normal workflow "
            "does not need this screen. Only Compare → Read and compare calls an AI (it asks first).",
            bg=BG,
            wrap=760,
        ).pack(side="left", padx=(16, 0))

        cols = tk.Frame(page.body, bg=BG)
        cols.pack(fill="both", expand=True)
        cols.columnconfigure(0, weight=1, uniform="adv_cols")
        cols.columnconfigure(1, weight=1, uniform="adv_cols")
        cols.rowconfigure(1, weight=1)

        a, b, c, d = Panel(cols), Panel(cols), Panel(cols), Panel(cols)
        a.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=(0, 8))
        b.grid(row=0, column=1, sticky="nsew", padx=(8, 0), pady=(0, 8))
        c.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        d.grid(row=1, column=1, sticky="nsew", padx=(8, 0))

        self._build_compare(a)
        self._build_eval(b)
        self._build_cost(c)
        self._build_tools(d)

    # ---------------------------------------------------------------- A. Compare AI models
    def _build_compare(self, f: tk.Frame) -> None:
        heading(f, "A. Compare AI models").pack(anchor="w")
        muted(
            f,
            "Compare one product's cached datasheet replies side by side (Excel workbook), switch which "
            "reply fills SQLite, or read its datasheet with another model to compare.",
            wrap=470,
        ).pack(anchor="w", pady=(4, 8))

        row = tk.Frame(f, bg=PANEL)
        row.pack(fill="x")
        tk.Label(row, text="Product", bg=PANEL).pack(side="left")
        self.cmp_product = tk.StringVar()
        self.cmp_box = ttk.Combobox(row, textvariable=self.cmp_product, state="readonly", width=34)
        self.cmp_box.pack(side="left", padx=(8, 8))
        self.cmp_box.bind("<<ComboboxSelected>>", lambda _e: self.load_models())
        ttk.Button(row, text="Compare", command=self.compare).pack(side="left")

        self.cmp_saved = muted(f, "", wrap=470)
        self.cmp_saved.pack(anchor="w", pady=(6, 0))

        self.reply_table = Table(
            f,
            [
                ("model", "AI model", 230, "w"),
                ("saved", "Saved", 120, "w"),
                ("active", "In database", 80, "center"),
            ],
            height=4,
            stretch="model",
            header_tips={"active": "✓ = the product's active spec values in SQLite came from this reply."},
        )
        self.reply_table.pack(fill="x", pady=(4, 0))

        btn_row = tk.Frame(f, bg=PANEL)
        btn_row.pack(fill="x", pady=(4, 0))
        ttk.Button(btn_row, text="Use for database…", command=self.use_reply).pack(side="left")
        ttk.Button(btn_row, text="Delete reply…", command=self.delete_reply).pack(side="left", padx=(8, 0))

        add_row = tk.Frame(f, bg=PANEL)
        add_row.pack(fill="x", pady=(6, 0))
        tk.Label(add_row, text="Add a model", bg=PANEL).pack(side="left")
        self.cmp_other = tk.StringVar()
        self.cmp_other_box = ttk.Combobox(add_row, textvariable=self.cmp_other, state="readonly", width=34)
        self.cmp_other_box.pack(side="left", padx=(8, 8))
        ttk.Button(add_row, text="Read and compare", command=self.read_and_compare).pack(side="left")

    def load_models(self) -> None:
        cat = self.app.category
        name = self.cmp_product.get().strip()
        if not cat or cat == model.NEW_CATEGORY or not name:
            self._show_models([])
            return
        data_dir, loc = self.app.paths.root, self.app.location_file
        self._replies_token += 1
        token = self._replies_token

        def fn(_ui: Any) -> list[SavedReplyInfo]:
            return saved_replies(cat, name, data_dir=data_dir, location_file=loc)

        self.app.read(fn, lambda res: token == self._replies_token and self._show_models(res))

    def _show_models(self, replies: list[SavedReplyInfo]) -> None:
        self.replies = replies
        self.reply_table.set_rows(model.reply_rows(self.app.ai_choices, replies))
        saved_keys = {r.key for r in replies}
        saved_labels, self.cmp_others = model.compare_options(self.app.ai_choices, saved_keys)
        self.cmp_saved.configure(
            text=(
                f"Saved replies ({len(saved_labels)}) – select one to apply to SQLite or delete:"
                if saved_labels
                else "No saved replies for this product."
            )
        )
        labels = [c.label for c in self.cmp_others]
        self.cmp_other_box.configure(values=labels)
        if self.cmp_other.get() not in labels:
            self.cmp_other.set(labels[0] if labels else "")

    def compare(self, _res: Any = None) -> None:
        cat = self.app.category
        name = self.cmp_product.get().strip()
        if not cat or cat == model.NEW_CATEGORY or not name:
            self.app.info("Choose a product with saved AI replies first.")
            return
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> CompareResult:
            return compare_model(cat, name, data_dir=data_dir, location_file=loc)

        def done(res: CompareResult | None) -> None:
            if res is not None:
                self.app.log(
                    f"Compare workbook: {res.workbook_path} ({res.differ} differing attribute(s)).",
                    style="note",
                )
                self.app.open_path(res.workbook_path)
            self.load_models()

        self.app.run_task(f"Compare AI models – {name}", fn, done)

    def _chosen_reply(self) -> SavedReplyInfo | None:
        row = self.reply_table.selected()
        picked = next((r for r in self.replies if row and r.key == row["id"]), None)
        return self.need(picked, "Select a saved reply in the table first.")  # type: ignore[return-value]

    def use_reply(self) -> None:
        r = self._chosen_reply()
        cat = self.app.category
        name = self.cmp_product.get().strip()
        if r is None or not name:
            return
        label = model.reply_rows(self.app.ai_choices, [r])[0]["model"]
        if r.in_catalogue:
            self.app.info(f"SQLite already uses the reply from {label} for {name}.")
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def preview_fn(_ui: Any) -> UseReplyResult:
            return use_reply(cat, name, r.key, dry_run=True, data_dir=data_dir, location_file=loc)

        def ask_and_apply(prev: UseReplyResult | None) -> None:
            if prev is None or not self.ask(model.use_reply_question(name, label, prev)):
                return

            def apply_fn(_ui: Any) -> UseReplyResult:
                return use_reply(
                    cat,
                    name,
                    r.key,
                    dry_run=False,
                    who=who,
                    data_dir=data_dir,
                    location_file=loc,
                )

            def done(res: UseReplyResult | None) -> None:
                if res is not None:
                    self.app.log(
                        f"{name}: loaded reply from {label} into SQLite "
                        f"({res.changed} changed, {res.kept_ok} OK kept, {res.pending} Pending).",
                        style="note",
                    )
                self.app.refresh_status()
                self.load_models()

            self.app.run_task(f"Use {label} for {name}", apply_fn, done)

        self.app.run_task(f"Check reply from {label} for {name}", preview_fn, ask_and_apply)

    def delete_reply(self) -> None:
        r = self._chosen_reply()
        cat = self.app.category
        name = self.cmp_product.get().strip()
        if r is None or not name:
            return
        label = model.reply_rows(self.app.ai_choices, [r])[0]["model"]
        if not self.ask(
            model.delete_reply_question(name, label, len(r.files), r.in_catalogue, self.app.paths.bin),
            icon="warning",
        ):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> Path:
            return delete_reply(cat, name, r.key, data_dir=data_dir, location_file=loc)

        def done(bin_dir: Path | None) -> None:
            if bin_dir is not None:
                self.app.log(f"{name}: reply from {label} moved to {bin_dir}.", style="note")
            self.refresh()

        self.app.run_task(f"Delete reply ({label}) for {name}", fn, done)

    def read_and_compare(self) -> None:
        cat = self.app.category
        name = self.cmp_product.get().strip()
        choice = next((c for c in self.cmp_others if c.label == self.cmp_other.get()), None)
        if not cat or cat == model.NEW_CATEGORY or not name or choice is None:
            self.app.info("Choose a product and an uncached AI model first.")
            return

        avg = None
        if self.cost_summary is not None:
            avg = model.average_profile_cost(self.cost_summary, choice.profile, choice.model)
        if not self.ask(model.compare_question(name, [choice], [avg])):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        ai_model = choice.model if choice.model != choice.configured else None

        def fn(_ui: Any) -> tuple[ImportSpecsResult, CompareResult]:
            imp = import_specs(
                cat,
                profile=choice.profile,
                model=ai_model,
                only=name,
                dry_run=True,
                reread=True,
                data_dir=data_dir,
                location_file=loc,
            )
            cmp_res = compare_model(cat, name, data_dir=data_dir, location_file=loc)
            return imp, cmp_res

        def done(out: tuple[ImportSpecsResult, CompareResult] | None) -> None:
            if out is not None:
                imp, cmp_res = out
                if imp.failed:
                    text = model.failure_text(imp.failed, imp.halted)
                    self.app.log(text, style="error")
                self.app.log(
                    f"Compared {name}: {cmp_res.workbook_path} ({cmp_res.differ} differing attribute(s)).",
                    style="note",
                )
                self.app.open_path(cmp_res.workbook_path)
            self.refresh()

        self.app.run_task(f"Read & compare {name} ({choice.label})", fn, done)

    # ---------------------------------------------------------------- B. Accuracy (golden eval)
    def _build_eval(self, f: tk.Frame) -> None:
        heading(f, "B. Accuracy against checked values").pack(anchor="w")
        muted(
            f,
            "1. Create a starter golden CSV for a product and fill Expected + Checked = Y from the datasheet.\n"
            "2. Score every model's cached replies against your golden CSVs (no live AI calls).",
            wrap=470,
        ).pack(anchor="w", pady=(4, 8))

        row = tk.Frame(f, bg=PANEL)
        row.pack(fill="x")
        tk.Label(row, text="Product", bg=PANEL).pack(side="left")
        self.ev_product = tk.StringVar()
        self.ev_box = ttk.Combobox(row, textvariable=self.ev_product, state="readonly", width=34)
        self.ev_box.pack(side="left", padx=(8, 8))
        ttk.Button(row, text="Start golden file", command=self.eval_init).pack(side="left")

        self.eval_verify_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            f,
            text="Include cached second-pass verifier verdicts",
            variable=self.eval_verify_var,
        ).pack(anchor="w", pady=(10, 4))
        ttk.Button(f, text="Score every model", command=self.eval_run).pack(anchor="w")

    def eval_init(self) -> None:
        cat = self.app.category
        name = self.ev_product.get().strip()
        if not cat or cat == model.NEW_CATEGORY or not name:
            self.app.info("Choose a product first.")
            return
        prof, _ai_model = self.app.task_ai("product")
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> Path:
            return init_golden(cat, name, profile=prof, data_dir=data_dir, location_file=loc)

        def done(path: Path | None) -> None:
            if path is not None:
                self.app.log(f"Golden file created: {path}", style="note")
                self.app.open_path(path)

        self.app.run_task(f"Start golden file – {name}", fn, done)

    def eval_run(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Select or create a category first.")
            return
        verify = bool(self.eval_verify_var.get())
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> EvalResult:
            return evaluate_category(cat, verify=verify, data_dir=data_dir, location_file=loc)

        def done(res: EvalResult | None) -> None:
            if res is not None:
                for tot in res.totals:
                    self.app.log(
                        f"Eval {tot.run_label}: {tot.correct}/{tot.scored} correct, "
                        f"{tot.wrong} wrong, {tot.missed} missed, {tot.invented} invented.",
                        style="note",
                    )
                self.app.log(f"Eval report: {res.report_csv}", style="note")
                self.app.open_path(res.report_csv)

        self.app.run_task("Score every model (eval)", fn, done)

    # ---------------------------------------------------------------- C. AI cost
    def _build_cost(self, f: tk.Frame) -> None:
        top = tk.Frame(f, bg=PANEL)
        top.pack(fill="x")
        heading(top, "C. AI cost (SQLite runs)").pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right")

        self.cost_note = muted(f, "", wrap=470)
        self.cost_note.pack(anchor="w", pady=(4, 6))

        self.cost_table = Table(
            f,
            [
                ("month", "Month", 76, "w"),
                ("model", "Profile / model", 210, "w"),
                ("calls", "Calls", 55, "e"),
                ("hits", "Cache", 55, "e"),
                ("cost", "US$", 75, "e"),
                ("time", "Time", 80, "e"),
            ],
            height=8,
            stretch="model",
            header_tips={
                "calls": "Recorded runs per month and model.",
                "hits": "Cached replies reused (zero API cost).",
                "cost": "Estimated from prices in settings.toml.",
                "time": "Summed AI call duration.",
            },
        )
        self.cost_table.pack(fill="both", expand=True)

    # ---------------------------------------------------------------- D. Tools & maintenance
    def _build_tools(self, f: tk.Frame) -> None:
        heading(f, "D. Tools & maintenance").pack(anchor="w")

        row_top = tk.Frame(f, bg=PANEL)
        row_top.pack(fill="x", pady=(8, 0))
        ttk.Button(row_top, text="Back up SQLite database", command=self.backup_now).pack(side="left")
        ttk.Button(row_top, text="Run the tests", command=self.run_tests).pack(side="left", padx=(8, 0))

        self.show_mock = tk.BooleanVar(value=bool(self.app.state.get("show_mock")))
        ttk.Checkbutton(
            f,
            text="Show the test profile (mock – no live AI) in the AI model dropdown",
            variable=self.show_mock,
            command=self.toggle_mock,
        ).pack(anchor="w", pady=(10, 0))

        folders_row = tk.Frame(f, bg=PANEL)
        folders_row.pack(fill="x", pady=(10, 0))
        for label, cb in (
            ("Open data folder", self.open_data_folder),
            ("Open logs", lambda: self.app.open_path(self.app.paths.logs)),
            ("Open settings.toml", lambda: self.app.open_path(self.app.paths.settings)),
            ("Open backups", lambda: self.app.open_path(self.app.paths.backups)),
        ):
            ttk.Button(folders_row, text=label, command=cb).pack(side="left", padx=(0, 6))

        tk.Label(f, text="Old run logs (compare, eval, specs, client):", bg=PANEL).pack(anchor="w", pady=(12, 0))
        clean_row = tk.Frame(f, bg=PANEL)
        clean_row.pack(fill="x", pady=(4, 0))
        tk.Label(clean_row, text="older than", bg=PANEL).pack(side="left")
        self.clean_days = tk.StringVar(value="30")
        ttk.Combobox(
            clean_row,
            textvariable=self.clean_days,
            values=["7", "14", "30", "60", "90"],
            width=4,
            state="readonly",
        ).pack(side="left", padx=(6, 4))
        tk.Label(clean_row, text="days:", bg=PANEL).pack(side="left")
        ttk.Button(clean_row, text="Move to the bin…", command=self.clean_outputs).pack(side="left", padx=(6, 6))
        ttk.Button(clean_row, text="Open the bin", command=self.open_bin).pack(side="left")

        muted(
            f,
            "SQLite backups use SQLite's safe online backup API (even while WAL is active). "
            "Moving old logs keeps logs\\gui and the database intact.",
            wrap=470,
        ).pack(anchor="w", pady=(10, 0))

    def backup_now(self) -> None:
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> BackupResult:
            return backup_database(data_dir=data_dir, reason="manual", location_file=loc)

        def done(res: BackupResult | None) -> None:
            if res is not None:
                self.app.log(f"Backup saved: {res.backup_path} (DB v{res.schema_version}).", style="note")

        self.app.run_task("Back up SQLite database", fn, done)

    def clean_outputs(self) -> None:
        days = int(self.clean_days.get() or 30)
        data_dir, loc = self.app.paths.root, self.app.location_file
        items = find_old_logs(days, data_dir=data_dir, location_file=loc)
        if not items:
            self.app.info(f"Nothing in logs\\ is older than {days} days.")
            return
        if not self.ask(
            model.clean_logs_question(items, days, self.app.paths.root, self.app.paths.bin),
            icon="warning",
        ):
            return

        def fn(_ui: Any) -> OldLogsResult:
            return clean_old_logs(days, data_dir=data_dir, location_file=loc)

        def done(res: OldLogsResult | None) -> None:
            if res is not None and res.bin_dir is not None:
                self.app.log(
                    f"Moved {len(res.moved_files)} old log item(s) to {res.bin_dir}.",
                    style="note",
                )

        self.app.run_task(f"Move logs older than {days} days to bin", fn, done)

    def open_bin(self) -> None:
        self.app.paths.bin.mkdir(parents=True, exist_ok=True)
        self.app.open_path(self.app.paths.bin)

    def toggle_mock(self) -> None:
        self.app.state["show_mock"] = bool(self.show_mock.get())
        self.app.save_state()
        self.app.refresh_models()

    def run_tests(self) -> None:
        """Run ``python -m compliance_agent test`` in a separate process without blocking the UI."""
        repo_root = self.app._repo_root()
        exe = sys.executable
        if exe.lower().endswith("pythonw.exe"):
            alt = exe[: -len("pythonw.exe")] + "python.exe"
            if os.path.exists(alt):
                exe = alt

        def fn(_ui: Any) -> int:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            env = dict(os.environ, PYTHONIOENCODING="utf-8")
            proc = subprocess.Popen(
                [exe, "-m", "compliance_agent", "test"],
                cwd=str(repo_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
                env=env,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                app_ui.say(line.rstrip())
                if app_ui.cancelled():
                    proc.terminate()
                    app_ui.say("Stopped.")
                    break
            return proc.wait()

        def done(code: int | None) -> None:
            if code == 0:
                self.app.log("Tests: all passed.", style="note")
            elif code is not None:
                self.app.log(f"Tests: finished with exit code {code} – check the log above.", style="error")

        self.app.run_task("Run compliance_agent tests", fn, done)

    # ---------------------------------------------------------------- refresh
    def refresh(self) -> None:
        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        self._load_token += 1
        token = self._load_token

        def load(_ui: Any) -> dict[str, Any]:
            cached: list[str] = []
            eval_models: list[str] = []
            if cat and cat != model.NEW_CATEGORY:
                try:
                    cached = cached_products(cat, data_dir=data_dir, location_file=loc)
                except Exception:  # noqa: BLE001
                    cached = []
                try:
                    catalogue = list_products_with_specs(cat, data_dir=data_dir, location_file=loc)
                    all_names: dict[str, str] = {
                        p.summary.product.model.casefold(): p.summary.product.model
                        for p in catalogue.products
                    }
                    for name in cached:
                        all_names.setdefault(name.casefold(), name)
                    eval_models = sorted(all_names.values(), key=str.casefold)
                except Exception:  # noqa: BLE001
                    eval_models = list(cached)
            summary = runs_cost_summary(data_dir=data_dir, location_file=loc)
            return {
                "category": cat,
                "cached": cached,
                "eval_models": eval_models,
                "summary": summary,
            }

        self.app.read(load, lambda out: self._loaded(token, out))

    def _loaded(self, token: int, out: dict[str, Any]) -> None:
        if token != self._load_token or out.get("category") != self.app.category:
            return

        cached = out["cached"]
        eval_models = out["eval_models"]
        self.cmp_box.configure(values=cached)
        if self.cmp_product.get() not in cached:
            self.cmp_product.set(cached[0] if cached else "")
        self.ev_box.configure(values=eval_models)
        if self.ev_product.get() not in eval_models:
            self.ev_product.set(eval_models[0] if eval_models else "")

        self.load_models()

        summary: RunsCostSummary = out["summary"]
        self.cost_summary = summary
        self.cost_table.set_rows(model.cost_table_rows(summary))
        self.cost_note.configure(text=model.cost_summary_text(summary))
