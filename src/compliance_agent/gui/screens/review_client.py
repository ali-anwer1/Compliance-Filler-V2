"""Review -> Client requirements tab: open CHECK rows, reference product, --recheck, and export.

# ported from legacy gui/screens/review_client.py
Reads and writes strictly through ``compliance_agent.services.*`` (no SQLite/db imports).
"""

from __future__ import annotations

import copy
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from compliance_agent.domain import format_reference_note
from compliance_agent.gui import model
from compliance_agent.gui.widgets import PANEL, SaveBar, Table, muted, table_pane
from compliance_agent.services.export import (
    ExportResult,
    default_project_export_path,
    export_requirements_sheet,
)
from compliance_agent.services.map_client import MapClientResult, map_client_documents
from compliance_agent.services.projects import (
    CheckFixResult,
    apply_project_check_fixes,
    set_project_reference_product,
)

NONE_REF = "(none)"


class ClientTab:
    """Client requirements tab mixin hosted inside ``ReviewScreen``."""

    def _build_client(self, f: tk.Frame) -> None:
        bar = tk.Frame(f, bg=PANEL)
        bar.pack(fill="x", pady=(0, 6))
        self.client_title = tk.Label(bar, text="", bg=PANEL, font=("Segoe UI", 9, "bold"), anchor="w")
        self.client_title.pack(side="left")

        self.export_req_btn = ttk.Button(
            bar,
            text="Export requirements…",
            command=self._export_requirements,
        )
        self.export_req_btn.pack(side="right")
        self.recheck_btn = ttk.Button(
            bar,
            text="Re-run AI on CHECK rows",
            command=self.recheck_client,
        )
        self.recheck_btn.pack(side="right", padx=(0, 8))

        ref_bar = tk.Frame(f, bg=PANEL)
        ref_bar.pack(fill="x", pady=(0, 6))
        tk.Label(ref_bar, text="Reference product:", bg=PANEL).pack(side="left")
        self.ref_var = tk.StringVar(value=NONE_REF)
        self.ref_box = ttk.Combobox(
            ref_bar,
            textvariable=self.ref_var,
            values=[NONE_REF],
            state="readonly",
            width=28,
        )
        self.ref_box.pack(side="left", padx=(6, 6))
        self.ref_save_btn = ttk.Button(ref_bar, text="Save reference", command=self.save_reference)
        self.ref_save_btn.pack(side="left")
        self.ref_status = muted(ref_bar, "", wrap=560)
        self.ref_status.pack(side="left", padx=(12, 0), fill="x", expand=True)

        self.client_note = muted(f, "", wrap=900)
        self.client_note.pack(fill="x", pady=(0, 6))

        acts = tk.Frame(f, bg=PANEL)
        acts.pack(fill="x", pady=(0, 4))
        ttk.Button(
            acts,
            text="Edit…",
            command=lambda: self.edit_check(self.check_table.selected()),
        ).pack(side="left")
        ttk.Button(acts, text="Untick all", command=lambda: self.tick_checks(False)).pack(side="right")
        ttk.Button(acts, text="Tick all Done", command=lambda: self.tick_checks(True)).pack(side="right", padx=(0, 6))

        self.check_bar = SaveBar(
            f,
            "Save fixes to SQLite",
            self.save_checks,
            lambda: self._discard_tab("client"),
        )
        self.check_bar.pack(side="bottom", fill="x", pady=(6, 0))

        top, self.check_detail = table_pane(f)
        self.check_table = Table(
            top,
            [
                ("attr", "Attribute", 230, "w"),
                ("rule", "Rule", 80, "w"),
                ("value", "Requirement ✎", 110, "w"),
                ("value2", "Up to ✎", 80, "w"),
                ("unit", "Unit", 60, "w"),
                ("priority", "Priority ✎", 90, "w"),
                ("flags", "Flagged because", 220, "w"),
            ],
            height=10,
            stretch="flags",
            on_toggle=self._check_toggled,
            tick_label="Done",
            editors={"value": None, "value2": None, "priority": list(model.PRIORITIES)},
            on_edit=self._check_edited,
            on_select=self._check_selected,
            on_edit_row=self.edit_check,
            header_tips=model.CHECK_TIPS,
        )
        self.check_table.pack(fill="both", expand=True)

    def _active_project_for_category(self) -> dict[str, Any] | None:
        project = self.app.project
        if not project or project.get("category_slug") != self.app.category:
            return None
        return project

    def show_checks(self) -> None:
        project = self._active_project_for_category()
        if not project:
            self.client_title.configure(text="No project open")
            self.ref_box.configure(values=[NONE_REF], state="disabled")
            self.ref_var.set(NONE_REF)
            self.ref_save_btn.configure(state="disabled")
            self.ref_status.configure(text="")
            self.export_req_btn.configure(state="disabled")
            self.recheck_btn.configure(state="disabled")
            self.client_note.configure(
                text="Open a project on the Projects screen (select it -> Open) to check its "
                "client requirements here."
            )
            self.check_table.set_rows([])
            self.check_detail.configure(text="")
            self.check_bar.set(0, " ")
            self._tab_labels()
            return

        proj_name = str(project.get("name") or "")
        stage = str(project.get("stage") or "")
        self.client_title.configure(text=f"Project: {proj_name}" + (f"   ·   {stage}" if stage else ""))

        models = list(getattr(self, "product_models", []))
        is_prod_target = model.is_product_target(project)
        ref_choices = models if is_prod_target else ([NONE_REF] + models)
        self.ref_box.configure(values=ref_choices or [NONE_REF], state="readonly")
        ref_cur = str(self.checks.get("reference_model") or project.get("reference_model") or "").strip()
        if ref_cur in models:
            self.ref_var.set(ref_cur)
        elif is_prod_target and models:
            self.ref_var.set(models[0])
        else:
            self.ref_var.set(NONE_REF)
        self.ref_save_btn.configure(state="normal")
        self.export_req_btn.configure(state="normal")

        is_typed = model.is_typed(project)
        has_checks = bool(self.checks.get("rows"))
        self.recheck_btn.configure(
            state="normal" if (has_checks and not is_typed and not is_prod_target) else "disabled"
        )

        ref_note = format_reference_note(str(self.checks.get("reference_note") or ""))
        ref_flagged = bool(ref_note and ref_note.upper().startswith("CHECK:"))
        self.ref_status.configure(
            text="Needs confirmation – pick the matching product and click Save reference"
            if ref_flagged
            else ref_note
        )

        notes: list[str] = []
        if self.checks.get("error"):
            notes.append(str(self.checks["error"]))
        if ref_flagged:
            notes.append(f"Reference product flagged: {ref_note}")
        if not has_checks and not self.checks.get("error"):
            notes.append("No requirement is marked CHECK in this project – nothing to review here.")
        elif has_checks:
            notes.append(
                "Requirements the AI wasn't sure about (marked CHECK). Double-click a row (or Edit…) to "
                "correct it, or tick Done if it is right as it is. Save writes fixes to SQLite and clears CHECK."
            )
        self.client_note.configure(text="\n".join(notes))

        rows = self._check_rows_for_table()
        self.check_table.set_rows(
            rows,
            row_tag=lambda r: model.CHANGED
            if model.check_changed(r["_row"], self.check_edits.get(int(r["req_id"])))
            else None,
        )
        self.check_detail.configure(text=model.check_detail(None))
        self._check_counts()

    def _check_rows_for_table(self) -> list[dict[str, Any]]:
        return [
            model.check_table_row(r, self.check_edits.get(int(r["req_id"])), self.choices)
            for r in self.checks["rows"]
        ]

    def _check_selected(self, row: dict[str, Any] | None) -> None:
        r = row["_row"] if row else None
        edit = self.check_edits.get(int(r["req_id"])) if r else None
        self.check_detail.configure(text=model.check_detail(r, edit, self.choices, self.examples))

    def _check_counts(self) -> None:
        n = len(self.checks["rows"])
        d = sum(1 for e in self.check_edits.values() if e.get("done"))
        label = (
            (f"{d} of {n} row(s) Done – not saved yet" if d else f"0 of {n} row(s) Done")
            if n
            else " "
        )
        self.check_bar.set(d, label)
        self._tab_labels()

    def edit_check(self, row: dict[str, Any] | None) -> None:
        if not self.need(row):
            return
        assert row is not None
        r = row["_row"]
        req_id = int(r["req_id"])
        title, note, fields = model.check_form(r, self.check_edits.get(req_id), self.choices, self.examples)

        def ok(out: dict[str, str]) -> None:
            model.check_form_result(r, out, self.check_edits, self.choices)
            new_row = model.check_table_row(r, self.check_edits.get(req_id), self.choices)
            row.update({k: v for k, v in new_row.items() if k != "id"})
            self.check_table.update_row(row)
            self._check_selected(row)
            self._check_counts()

        self._form(title, note, fields, ok)

    def _check_toggled(self, row: dict[str, Any]) -> None:
        model.set_check_edit(self.check_edits, row["_row"], "done", row["_tick"])
        self.check_table.update_row(row)
        self._check_counts()

    def tick_checks(self, on: bool) -> None:
        for row in self.check_table.rows:
            model.set_check_edit(self.check_edits, row["_row"], "done", on)
            row["_tick"] = on
        self.check_table.refresh_ticks()
        self.check_table.refresh_all()
        self._check_counts()

    def _check_edited(self, row: dict[str, Any], key: str, value: str) -> None:
        r = row["_row"]
        if key == "new_id":
            value = model.other_id_from_label(value, self.choices)
        model.set_check_edit(self.check_edits, r, key, value)
        new_row = model.check_table_row(r, self.check_edits.get(int(r["req_id"])), self.choices)
        row.update({k: v for k, v in new_row.items() if k != "id"})
        self.check_table.update_row(row)
        self._check_selected(row)
        self._check_counts()

    def save_checks(self) -> None:
        project = self._active_project_for_category()
        if not project:
            return
        fixes = model.check_fixes(self.checks["rows"], self.check_edits)
        if not fixes:
            return
        cat = self.app.category
        proj_name = str(project["name"])
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> CheckFixResult:
            return apply_project_check_fixes(
                cat,
                proj_name,
                fixes,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        sent = copy.deepcopy(self.check_edits)
        self.app.run_task(
            f"Save {len(fixes)} client requirement fix(es)",
            fn,
            lambda res: self._checks_saved(res, sent=sent),
        )

    def _checks_saved(self, res: CheckFixResult | None, *, sent: dict[Any, Any] | None = None) -> None:
        if res is not None:
            self.app.log(
                f"Saved {res.changed} requirement fix(es) for {res.project.name}; "
                f"{res.remaining} CHECK row(s) remaining. Rank again (step 4) to update scores.",
                style="note",
            )
            if self.app.project and self.app.project.get("name") == res.project.name:
                self.app.project["stage"] = res.project.stage
            if sent is not None:
                model.drop_saved_decisions(self.check_edits, sent)
            else:
                self.check_edits.clear()
        self.app.refresh_status()
        self.refresh()

    def save_reference(self) -> None:
        project = self._active_project_for_category()
        if not project:
            return
        chosen = self.ref_var.get().strip()
        target_model: str | None = None if chosen in ("", NONE_REF) else chosen
        cat = self.app.category
        proj_name = str(project["name"])
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> Any:
            return set_project_reference_product(
                cat,
                proj_name,
                target_model,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(updated: Any) -> None:
            if updated is not None and self.app.project:
                self.app.project["reference_model"] = target_model or ""
                self.app.project["reference_product_id"] = updated.reference_product_id
                self.app.project["stage"] = updated.stage
            self.app.log(
                f"Reference product for {proj_name}: {target_model or '(cleared)'}.",
                style="note",
            )
            self.refresh()

        self.app.run_task("Save reference product", fn, done)

    def recheck_client(self) -> None:
        project = self._active_project_for_category()
        if not project:
            return
        if model.is_typed(project):
            self.app.info("Typed projects do not use AI mapping.")
            return
        if not self.checks.get("rows") and not str(self.checks.get("reference_note") or "").upper().startswith("CHECK:"):
            self.app.info("No open CHECK rows to re-run.")
            return

        cat = self.app.category
        proj_name = str(project["name"])
        doc_name = str(project.get("document") or proj_name)
        prof, ai_model = self.app.task_ai("client")
        choice = self.app.task_choice("client")
        label = choice.label if choice is not None else self.app.profile_var.get()

        dirty_note = "\n\nUnsaved edits on this tab will be discarded." if self.check_edits else ""
        if not self.ask(
            f"Re-run AI ({label}) on open CHECK row(s) of {proj_name}?\n\n"
            f"Confirmed requirements are kept untouched; only CHECK rows are re-evaluated.{dirty_note}"
        ):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        prepared_by = str(self.app.state.get("prepared_by") or project.get("prepared_by") or "")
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
                    f"Re-checked {proj_name}: {res.to_check} CHECK row(s) remain to confirm.",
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
            self.check_edits.clear()
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Re-run AI on CHECK rows ({proj_name})", fn, done)

    def _export_requirements(self) -> None:
        project = self._active_project_for_category()
        if not project:
            return
        cat = self.app.category
        proj_name = str(project["name"])
        suggested = default_project_export_path(self.app.paths, cat, proj_name, "requirements")
        suggested.parent.mkdir(parents=True, exist_ok=True)
        out = filedialog.asksaveasfilename(
            parent=self,
            title="Export requirements to Excel",
            initialdir=str(suggested.parent),
            initialfile=suggested.name,
            defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx")],
        )
        if not out:
            return
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> ExportResult:
            return export_requirements_sheet(
                cat,
                proj_name,
                out=Path(out),
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: ExportResult | None) -> None:
            if res is not None:
                self.app.log(f"Requirements exported: {res.path}", style="note")
                self.app.open_path(res.path)

        self.app.run_task("Export project requirements", fn, done)
