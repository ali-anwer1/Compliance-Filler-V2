"""Step 4 – Rank screen: deterministic ranking, Why? breakdown, overrides, scoring weights, and exports.

# ported from legacy gui/screens/rank.py
Reads and writes strictly through ``compliance_agent.services.*`` (no SQLite/db imports).
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from compliance_agent.domain import RANK_ORDERS, Override, PendingSpecItem, RankCellResult, ScoringSettings
from compliance_agent.gui import model
from compliance_agent.gui.dialogs import ClientExportGateDialog, OverridesDialog, ScoringDialog
from compliance_agent.gui.widgets import (
    BG,
    CHANGED_BG,
    FAIL_FG,
    MUTED,
    PANEL,
    Panel,
    Screen,
    Table,
    heading,
    muted,
)
from compliance_agent.scoring import ORDER_TEXT
from compliance_agent.services.export import (
    ExportResult,
    default_project_export_path,
    export_client_report,
    export_compliance_sheet,
)
from compliance_agent.services.map_client import MapClientResult, map_client_documents
from compliance_agent.services.projects import (
    get_project_ticks,
    list_open_check_items,
    list_pending_target_specs,
    save_project_ticks,
)
from compliance_agent.services.rank import (
    LatestRanking,
    RankExecutionResult,
    clear_project_override,
    get_latest_ranking,
    get_project_scoring,
    list_project_overrides,
    rank_project,
    set_project_override,
    set_project_scoring,
)
from compliance_agent.services.review import list_products_with_specs

GOOD_FG = "#1d6431"
WARN_FG = "#7a4300"


class RankScreen(Screen):
    """Step 4 screen: run ranking, inspect scores/reasons, edit overrides & weights, and export Excel."""

    title = "Rank"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.latest: LatestRanking | None = None
        self.details: list[dict[str, Any]] = []
        self.overrides: list[Override] = []
        self.scoring: ScoringSettings | None = None
        self.open_checks: list[str] = []
        self.pending_target: list[PendingSpecItem] = []
        self.product_models: list[str] = []
        self.ticked_models: list[str] = []
        self.project_order: str = RANK_ORDERS[0]
        self.loaded_proj_key: str = ""
        self.selected: dict[str, Any] | None = None
        self._load_token = 0

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(0, 4))
        self.head = heading(top, "Rank", 16, bg=BG)
        self.head.pack(side="left")
        self.sub = muted(self, "", bg=BG, wrap=940)
        self.sub.pack(fill="x", pady=(0, 8))

        # Dynamic banners (shown only when stale or open CHECK items exist)
        self.stale_banner = tk.Frame(
            self,
            bg=CHANGED_BG,
            highlightbackground="#d4b106",
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        self.stale_label = tk.Label(
            self.stale_banner,
            text="",
            bg=CHANGED_BG,
            fg="#5c4a00",
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.stale_label.pack(side="left", fill="x", expand=True)
        ttk.Button(self.stale_banner, text="Rank again", command=self.rank).pack(side="right", padx=(8, 0))

        self.check_banner = tk.Frame(
            self,
            bg="#fff8e6",
            highlightbackground="#e6c98a",
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        self.check_label = tk.Label(
            self.check_banner,
            text="",
            bg="#fff8e6",
            fg=WARN_FG,
            anchor="w",
            justify="left",
            wraplength=640,
        )
        self.check_label.pack(side="left", fill="x", expand=True)
        self.recheck_banner_btn = ttk.Button(
            self.check_banner,
            text="Re-run AI on CHECK rows",
            command=self.recheck_open_checks,
        )
        self.recheck_banner_btn.pack(side="right", padx=(6, 0))
        ttk.Button(
            self.check_banner,
            text="Open Review",
            command=self._open_client_review,
        ).pack(side="right", padx=(8, 0))

        self.target_banner = tk.Frame(
            self,
            bg="#fff8e6",
            highlightbackground="#e6c98a",
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        self.target_label = tk.Label(
            self.target_banner,
            text="",
            bg="#fff8e6",
            fg=WARN_FG,
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.target_label.pack(side="left", fill="x", expand=True)
        ttk.Button(
            self.target_banner,
            text="Open Review",
            command=self._open_target_specs_review,
        ).pack(side="right", padx=(8, 0))

        # Controls card
        self.ctl = Panel(self)
        self.ctl.pack(fill="x", pady=(0, 8))
        row = tk.Frame(self.ctl, bg=PANEL)
        row.pack(fill="x")
        tk.Label(row, text="Top", bg=PANEL).pack(side="left")
        self.top_var = tk.StringVar(value="5")
        ttk.Combobox(
            row,
            textvariable=self.top_var,
            values=list(model.TOPS),
            state="readonly",
            width=4,
        ).pack(side="left", padx=(6, 4))
        muted(row, "into client report").pack(side="left", padx=(0, 16))

        tk.Label(row, text="Rank order", bg=PANEL).pack(side="left")
        self.order_var = tk.StringVar(value=RANK_ORDERS[0])
        order_box = ttk.Combobox(
            row,
            textvariable=self.order_var,
            values=list(RANK_ORDERS),
            state="readonly",
            width=16,
        )
        order_box.pack(side="left", padx=(6, 6))
        order_box.bind("<<ComboboxSelected>>", lambda _e: self._order_changed())
        self.order_flag = tk.Label(row, text="", bg=PANEL, fg="#5c4a00")
        self.order_flag.pack(side="left")

        self.rank_btn = ttk.Button(row, text=model.rank_button_text(0), command=self.rank)
        self.rank_btn.pack(side="right")
        self.scoring_btn = ttk.Button(row, text="Scoring weights…", command=self.open_scoring)
        self.scoring_btn.pack(side="right", padx=(0, 8))

        self.order_text = muted(self.ctl, "", wrap=920)
        self.order_text.pack(anchor="w", pady=(4, 0))
        self.notes = muted(self.ctl, "", wrap=920)
        self.notes.pack(anchor="w", pady=(4, 0))

        # Bottom export/count bar
        bottom = tk.Frame(self, bg=BG)
        bottom.pack(side="bottom", fill="x", pady=(8, 0))
        self.client_btn = ttk.Button(bottom, text="Export client report…", command=self.export_client)
        self.client_btn.pack(side="right")
        self.comp_btn = ttk.Button(
            bottom,
            text="Export internal compliance…",
            command=self.export_compliance,
        )
        self.comp_btn.pack(side="right", padx=(0, 6))
        self.csv_btn = ttk.Button(bottom, text="Open full ranking (CSV)", command=self._open_csv)
        self.csv_btn.pack(side="right", padx=(0, 6))
        self.count = muted(bottom, "", bg=BG)
        self.count.pack(side="left")

        # Main split: table left, Why? right
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=5, uniform="rank_cols")
        body.columnconfigure(1, weight=2, uniform="rank_cols")
        body.rowconfigure(0, weight=1)

        left, right = Panel(body), Panel(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right.grid(row=0, column=1, sticky="nsew")

        self.table = Table(
            left,
            [
                ("rank", "#", 30, "e"),
                ("star", "★", 26, "center"),
                ("model", "Model", 140, "w"),
                ("score", "Score", 62, "e"),
                ("bar", "", 65, "w"),
                ("status", "Status", 230, "w"),
                ("mand", "Mand. misses", 80, "center"),
                ("ns", "Not stated", 70, "center"),
                ("review", "Review", 56, "center"),
            ],
            height=14,
            stretch="model",
            sort_by=model.RANK_SORT_BY,
            tags={model.GOOD: GOOD_FG, model.WARN: WARN_FG, model.FAIL: FAIL_FG, "baseline": MUTED},
            on_select=self._selected,
            on_open=lambda _r: self.open_overrides(),
        )
        self.table.pack(fill="both", expand=True)

        heading(right, "Why?").pack(anchor="w", pady=(0, 6))
        r_btns = tk.Frame(right, bg=PANEL)
        r_btns.pack(side="bottom", fill="x", pady=(6, 0))
        self.copy_btn = ttk.Button(r_btns, text="Copy not-stated list", command=self.copy_not_stated)
        self.copy_btn.pack(side="right")
        self.overrides_btn = ttk.Button(r_btns, text="Overrides…", command=self.open_overrides)
        self.overrides_btn.pack(side="left")

        why_box = tk.Frame(right, bg=PANEL)
        why_box.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(why_box, orient="vertical")
        self.why = tk.Text(
            why_box,
            wrap="word",
            height=14,
            font=("Segoe UI", 9),
            relief="flat",
            bg=PANEL,
            borderwidth=0,
            state="disabled",
            yscrollcommand=scroll.set,
        )
        scroll.configure(command=self.why.yview)
        scroll.pack(side="right", fill="y")
        self.why.pack(side="left", fill="both", expand=True)
        self._set_why(None)

    def _active_project(self) -> dict[str, Any] | None:
        p = self.app.project
        if not p or p.get("category_slug") != self.app.category:
            return None
        return p

    # ---------------------------------------------------------------- loading & display
    def refresh(self) -> None:
        proj = self._active_project()
        if not proj:
            self.latest = None
            self.details = []
            self.overrides = []
            self.scoring = None
            self.open_checks = []
            self.pending_target = []
            self.product_models = []
            self.ticked_models = []
            self.loaded_proj_key = ""
            self._show()
            return

        cat = self.app.category
        proj_name = str(proj["name"])
        proj_key = f"{cat}|{proj_name}"
        data_dir, loc = self.app.paths.root, self.app.location_file
        self._load_token += 1
        token = self._load_token

        def load(_ui: Any) -> dict[str, Any]:
            latest = get_latest_ranking(cat, proj_name, data_dir=data_dir, location_file=loc)
            overrides = list_project_overrides(cat, proj_name, data_dir=data_dir, location_file=loc)
            scoring = get_project_scoring(cat, proj_name, data_dir=data_dir, location_file=loc)
            open_checks = list_open_check_items(cat, proj_name, data_dir=data_dir, location_file=loc)
            pending_target = list_pending_target_specs(cat, proj_name, data_dir=data_dir, location_file=loc)
            ticks = get_project_ticks(cat, proj_name, data_dir=data_dir, location_file=loc)
            catalogue = list_products_with_specs(cat, data_dir=data_dir, location_file=loc)
            return {
                "proj_key": proj_key,
                "latest": latest,
                "overrides": overrides,
                "scoring": scoring,
                "open_checks": open_checks,
                "pending_target": pending_target,
                "ticks": ticks,
                "catalogue": catalogue,
            }

        self.app.read(load, lambda out: self._loaded(token, out))

    def _loaded(self, token: int, out: dict[str, Any]) -> None:
        if token != self._load_token:
            return
        proj = self._active_project()
        if not proj or out.get("proj_key") != f"{self.app.category}|{proj['name']}":
            return

        is_new_proj = self.loaded_proj_key != out["proj_key"]
        self.loaded_proj_key = out["proj_key"]
        self.latest = out["latest"]
        self.overrides = out["overrides"]
        self.scoring = out["scoring"]
        self.open_checks = out["open_checks"]
        self.pending_target = out["pending_target"]

        catalogue = out["catalogue"]
        ticks: dict[int, bool] = dict(out["ticks"])
        get_pending = getattr(self.app, "pending_ticks_for", None)
        if callable(get_pending):
            pending_info = get_pending(self.app.category, str(proj["name"]))
            if pending_info is not None:
                ticks.update(pending_info[0])
        target_prod_id = proj.get("reference_product_id") if model.is_product_target(proj) else None
        eligible = [
            p.summary.product
            for p in catalogue.products
            if p.summary.product.status == "stocked" and p.summary.product.id != target_prod_id
        ]
        self.product_models = [p.model for p in eligible]
        self.ticked_models = [p.model for p in eligible if ticks.get(p.id, True)]

        assert self.latest is not None
        run = self.latest.rank_run
        self.project_order = run.rank_order if run is not None else str(proj.get("rank_order") or RANK_ORDERS[0])
        if is_new_proj:
            self.order_var.set(self.project_order)
            raw_top = run.top_n if run is not None else int(proj.get("top_n") or 5)
            self.top_var.set(str(min(10, max(2, raw_top))))

        self.details = model.build_ranked_details(self.latest, self.overrides)
        self._show()

    def _show(self) -> None:
        proj = self._active_project()
        has_proj = bool(proj and self.latest is not None)
        has_run = bool(self.latest and self.latest.rank_run is not None)

        self.stale_banner.pack_forget()
        self.check_banner.pack_forget()
        self.target_banner.pack_forget()

        self.rank_btn.configure(state="normal" if has_proj else "disabled")
        self.scoring_btn.configure(state="normal" if (has_proj and self.scoring is not None) else "disabled")
        self.comp_btn.configure(state="normal" if has_run else "disabled")
        self.client_btn.configure(state="normal" if has_run else "disabled")

        meta = model.parse_rank_settings_meta(self.latest.rank_run if self.latest else None)
        csv_raw = str(meta.get("ranking_csv") or "")
        csv_exists = bool(csv_raw and Path(csv_raw).is_file())
        self.csv_btn.configure(state="normal" if csv_exists else "disabled")

        if not has_proj:
            self.head.configure(text="Rank")
            self.sub.configure(text="No project is open. Open one on the Projects screen, or start a New project (step 1).")
            self.notes.configure(text="")
            self.order_text.configure(text="")
            self.order_flag.configure(text="", bg=PANEL)
            self.table.set_rows([])
            self.count.configure(text="")
            self._set_why(None)
            return

        assert proj is not None and self.latest is not None
        self.head.configure(text=f"Rank – {proj['name']}")

        stale_msg = model.stale_banner_text(self.latest.staleness)
        if stale_msg:
            self.stale_label.configure(text=stale_msg)
            self.stale_banner.pack(fill="x", pady=(0, 6), before=self.ctl)

        checks_msg = model.open_checks_banner_text(self.open_checks)
        if checks_msg:
            self.check_label.configure(text=checks_msg)
            self.recheck_banner_btn.configure(state="disabled" if model.is_typed(proj) else "normal")
            self.check_banner.pack(fill="x", pady=(0, 6), before=self.ctl)

        target_msg = model.pending_target_banner_text(self.pending_target)
        if target_msg:
            self.target_label.configure(text=target_msg)
            self.target_banner.pack(fill="x", pady=(0, 6), before=self.ctl)

        self.rank_btn.configure(text=model.rank_button_text(len(self.ticked_models)))
        when = model.fmt_time(self.latest.rank_run.ran_at) if self.latest.rank_run else ""
        self.sub.configure(
            text=f"{proj.get('document') or proj['name']} · {proj.get('category') or self.app.category}"
            + (f" · last ranked {when}" if when else "")
        )

        has_provisional = any(d.get("provisional") for d in self.details)
        notes_list = model.rank_notes(
            self.latest,
            len(self.ticked_models),
            len(self.product_models),
            has_provisional=has_provisional,
        )
        self.notes.configure(text="\n".join(notes_list))
        self._order_changed()

        rows: list[dict[str, Any]] = []
        if self.latest.baseline is not None and self.details:
            rows.append(model.baseline_rank_row(self.latest.baseline))
        rows.extend(model.rank_row(d) for d in self.details)
        self.table.set_rows(rows, row_tag=lambda r: r["kind"])
        n_top = sum(1 for d in self.details if d.get("slot"))
        self.count.configure(
            text=f"{len(self.details)} product(s) ranked · ★ {n_top} in Top {self.latest.rank_run.top_n} client report"
            if self.details and self.latest.rank_run
            else ""
        )

        # Preserve selected product if still present after refresh.
        if self.selected is not None:
            pid = self.selected.get("product_id")
            match = next((d for d in self.details if d["product_id"] == pid), None)
            if match is not None:
                self.table.select_ids([str(pid)])
                self._set_why(match)
                return
        self._set_why(None)

    def _order_changed(self) -> None:
        order = self.order_var.get()
        self.order_text.configure(text=f"{order}: {ORDER_TEXT.get(order, '')}.")
        changed = bool(self.latest and self.latest.rank_run) and order != self.project_order
        self.order_flag.configure(
            text=" changed – applied when you rank " if changed else "",
            bg=CHANGED_BG if changed else PANEL,
        )

    def _selected(self, row: dict[str, Any] | None) -> None:
        self._set_why(row["_d"] if row else None)

    def _set_why(self, d: dict[str, Any] | None) -> None:
        self.selected = d
        self.why.configure(state="normal")
        self.why.delete("1.0", "end")
        self.why.insert("1.0", model.why_text(d))
        self.why.configure(state="disabled")
        is_base = bool(d and d.get("_baseline"))
        self.copy_btn.configure(state="normal" if (d and not is_base and d.get("ns_items")) else "disabled")
        self.overrides_btn.configure(state="normal" if (d and not is_base and d.get("cells")) else "disabled")

    def copy_not_stated(self) -> None:
        proj = self._active_project()
        text = model.not_stated_list(self.selected, str(proj["name"]) if proj else "")
        if not text or self.selected is None:
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.app.log(
            f"Not-stated list for {self.selected['model']} copied ({len(self.selected['ns_items'])} item(s)) – "
            "paste into your message to the vendor.",
            style="note",
        )

    # ---------------------------------------------------------------- actions
    def _open_client_review(self) -> None:
        self.app.show("review")
        scr = self.app.screen()
        if scr is not None and hasattr(scr, "select_tab"):
            scr.select_tab("client")  # type: ignore[attr-defined]

    def _open_target_specs_review(self) -> None:
        proj = self._active_project()
        target_model = (
            self.pending_target[0].model
            if self.pending_target
            else (
                self.latest.baseline.model
                if self.latest and self.latest.baseline is not None
                else str((proj or {}).get("reference_model") or "")
            )
        )
        self.app.open_review_specs(target_model)

    def rank(self) -> None:
        proj = self._active_project()
        if not proj:
            return
        cat = self.app.category
        proj_name = str(proj["name"])
        get_pending = getattr(self.app, "pending_ticks_for", None)
        pending_info = get_pending(cat, proj_name) if callable(get_pending) else None
        effective_ticked = list(pending_info[1]) if pending_info is not None else list(self.ticked_models)
        if not effective_ticked:
            self.app.info("No product is ticked on step 2 Products – tick at least one product to compare first.")
            return
        top_n = int(self.top_var.get())
        order = self.order_var.get()
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> RankExecutionResult:
            if pending_info is not None:
                save_project_ticks(
                    cat,
                    proj_name,
                    pending_info[0],
                    who=who,
                    data_dir=data_dir,
                    location_file=loc,
                )
            return rank_project(
                cat,
                proj_name,
                top_n=top_n,
                order=order,
                models=None,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: RankExecutionResult | None) -> None:
            clear_pending = getattr(self.app, "clear_pending_ticks", None)
            if pending_info is not None and callable(clear_pending):
                clear_pending(cat, proj_name, pending_info[0])
            if res is not None:
                self.app.log(
                    f"Ranked {len(res.ranked)} product(s) for {res.project.name} (Top {res.top_n}, {res.rank_order}).",
                    style="note",
                )
                if self.app.project and self.app.project.get("name") == res.project.name:
                    self.app.project["stage"] = res.project.stage
                    self.app.project["rank_order"] = res.rank_order
                    self.app.project["top_n"] = res.top_n
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Rank {len(effective_ticked)} product(s)", fn, done)

    def open_overrides(self) -> None:
        proj = self._active_project()
        if not proj or not self.selected or self.selected.get("_baseline"):
            self.app.info("Select a ranked product first.")
            return
        cells: tuple[RankCellResult, ...] = self.selected.get("cells") or ()
        if not cells:
            self.app.info("This product has no evaluated cells in the latest ranking.")
            return

        cat = self.app.category
        proj_name = str(proj["name"])
        prod_model = str(self.selected["model"])
        prod_ovs = [ov for ov in self.overrides if ov.product_id == self.selected["product_id"]]
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def on_save(cell: RankCellResult, result: str, note: str) -> Override:
            return set_project_override(
                cat,
                proj_name,
                prod_model,
                result,
                note=note,
                requirement_id=cell.requirement_id,
                attr_id=None if cell.requirement_id is not None else cell.display_id,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def on_clear(cell: RankCellResult) -> bool:
            return clear_project_override(
                cat,
                proj_name,
                prod_model,
                requirement_id=cell.requirement_id,
                attr_id=None if cell.requirement_id is not None else cell.display_id,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        dlg = OverridesDialog(
            self,
            product_model=prod_model,
            cells=cells,
            overrides=prod_ovs,
            on_save=on_save,
            on_clear=on_clear,
        )
        self.wait_window(dlg)
        if dlg.changed:
            self.app.log(
                f"Updated overrides on {prod_model} – click Rank again to recalculate scores.",
                style="note",
            )
            self.refresh()

    def open_scoring(self) -> None:
        proj = self._active_project()
        if not proj or self.scoring is None:
            return
        proj_name = str(proj["name"])
        dlg = ScoringDialog(self, self.scoring, proj_name)
        self.wait_window(dlg)
        if dlg.result is None:
            return

        diffs = model.scoring_diffs(self.scoring, dlg.result)
        if not diffs:
            return

        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> int:
            for key, val in diffs:
                set_project_scoring(
                    cat,
                    proj_name,
                    key,
                    val,
                    who=who,
                    data_dir=data_dir,
                    location_file=loc,
                )
            return len(diffs)

        def done(n: int | None) -> None:
            if n:
                self.app.log(
                    f"Saved {n} scoring change(s) for {proj_name} – click Rank again to recalculate scores.",
                    style="note",
                )
            self.refresh()

        self.app.run_task(f"Save scoring weights ({proj_name})", fn, done)

    def recheck_open_checks(self) -> None:
        proj = self._active_project()
        if not proj or model.is_typed(proj) or not self.open_checks:
            return
        cat = self.app.category
        proj_name = str(proj["name"])
        doc_name = str(proj.get("document") or proj_name)
        prof, ai_model = self.app.task_ai("client")
        choice = self.app.task_choice("client")
        label = choice.label if choice is not None else self.app.profile_var.get()

        if not self.ask(
            f"Re-run AI ({label}) on the {len(self.open_checks)} open CHECK item(s) of {proj_name}?\n\n"
            "Confirmed requirements are kept untouched; updated CHECK rows remain flagged until you confirm them."
        ):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        prepared_by = str(self.app.state.get("prepared_by") or proj.get("prepared_by") or "")
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> MapClientResult:
            return map_client_documents(
                cat,
                [doc_name],
                recheck=True,
                profile=prof,
                model=ai_model,
                prepared_by=prepared_by,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: MapClientResult | None) -> None:
            if res is not None:
                self.app.log(
                    f"Re-checked {proj_name}: {res.to_check} CHECK row(s) remain to confirm in Review.",
                    style="note",
                )
                if res.warnings:
                    for doc_label, w in res.warnings:
                        self.app.log(f"[{doc_label}] WARNING: {w}", style="error")
                    if not res.failed:
                        self.warn("\n".join(f"• {doc_label}: {w}" for doc_label, w in res.warnings))
                if res.failed:
                    text = model.failure_text(res.failed, res.halted, what="document")
                    self.app.log(text, style="error")
                    if model.key_problem(res.halted):
                        if self.ask(text + "\n\nSet a new API key now?"):
                            self.app.open_key_dialog()
                    else:
                        self.warn(text)
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Re-run AI on CHECK rows ({proj_name})", fn, done)

    # ---------------------------------------------------------------- exports
    def export_compliance(self) -> None:
        proj = self._active_project()
        if not proj or not self.latest or self.latest.rank_run is None:
            return
        cat = self.app.category
        proj_name = str(proj["name"])
        suggested = default_project_export_path(self.app.paths, cat, proj_name, "compliance")
        suggested.parent.mkdir(parents=True, exist_ok=True)
        out = filedialog.asksaveasfilename(
            parent=self,
            title="Export internal compliance workbook",
            initialdir=str(suggested.parent),
            initialfile=suggested.name,
            defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx")],
        )
        if not out:
            return

        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> ExportResult:
            return export_compliance_sheet(
                cat,
                proj_name,
                out=Path(out),
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: ExportResult | None) -> None:
            if res is not None:
                self.app.log(f"Internal compliance workbook: {res.path}", style="note")
                self.app.open_path(res.path)

        self.app.run_task(f"Export compliance workbook ({proj_name})", fn, done)

    def export_client(self) -> None:
        proj = self._active_project()
        if not proj or not self.latest or self.latest.rank_run is None:
            return

        has_unchecked, is_stale, explanation = model.client_export_gate(
            self.latest,
            self.open_checks,
            self.pending_target,
        )
        top_n = max(1, int(self.latest.rank_run.top_n))
        unreviewed_models = [r.model for r in self.latest.rows[:top_n] if r.unreviewed > 0]
        no_data_models = [r.model for r in self.latest.rows[:top_n] if r.status.strip().upper() == "NO DATA"]
        if has_unchecked or is_stale:
            dlg = ClientExportGateDialog(
                self,
                explanation=explanation,
                has_open_checks=bool(self.open_checks),
                can_recheck=not model.is_typed(proj) and not model.is_product_target(proj),
                has_pending_target=bool(self.pending_target),
                has_unreviewed_specs=bool(unreviewed_models),
                has_no_data=bool(no_data_models),
            )
            self.wait_window(dlg)
            if dlg.action is None:
                return
            if dlg.action == "review":
                self._open_client_review()
                return
            if dlg.action == "review_target":
                self._open_target_specs_review()
                return
            if dlg.action == "review_specs":
                self.app.open_review_specs(unreviewed_models[0] if unreviewed_models else "")
                return
            if dlg.action == "recheck":
                self.recheck_open_checks()
                return
            if dlg.action == "rank_again":
                self.rank()
                return

        cat = self.app.category
        proj_name = str(proj["name"])
        suggested = default_project_export_path(self.app.paths, cat, proj_name, "client_report")
        suggested.parent.mkdir(parents=True, exist_ok=True)
        out = filedialog.asksaveasfilename(
            parent=self,
            title="Export client compliance report (values only)",
            initialdir=str(suggested.parent),
            initialfile=suggested.name,
            defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx")],
        )
        if not out:
            return

        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> ExportResult:
            return export_client_report(
                cat,
                proj_name,
                out=Path(out),
                allow_stale=is_stale,
                allow_unchecked=has_unchecked,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: ExportResult | None) -> None:
            if res is not None:
                self.app.log(f"Client compliance report: {res.path}", style="note")
                if not res.stale and not has_unchecked and self.app.project:
                    self.app.project["stage"] = "reported"
                self.app.open_path(res.path)
                self.refresh()

        self.app.run_task(f"Export client report ({proj_name})", fn, done)

    def _open_csv(self) -> None:
        meta = model.parse_rank_settings_meta(self.latest.rank_run if self.latest else None)
        csv_path = meta.get("ranking_csv")
        if csv_path:
            self.app.open_path(Path(str(csv_path)))
