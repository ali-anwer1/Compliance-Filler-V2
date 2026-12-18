"""Step 1 when a project is open: view requirements, edit typed projects, and export requirements.

# ported from legacy gui/screens/requirements.py
"""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk
from typing import Any

from compliance_agent.domain import Project, Requirement
from compliance_agent.gui import model
from compliance_agent.gui.typed_table import TypedTable
from compliance_agent.gui.widgets import BG, FAIL_FG, PANEL, Panel, Screen, Table, heading, muted, px
from compliance_agent.services.export import default_project_export_path, export_requirements_sheet
from compliance_agent.services.library import list_library_attributes
from compliance_agent.services.projects import (
    ProductTargetRequirements,
    get_product_target_requirements,
    get_project_requirements,
    reset_product_target_priority,
    set_all_product_target_priorities,
    set_product_target_priority,
    set_project_reference_product,
    update_typed_project,
)
from compliance_agent.services.rank import get_latest_ranking
from compliance_agent.services.review import list_products_with_specs

WARN_FG = "#7a4300"


class RequirementsScreen(Screen):
    """Read-only requirements table, inline TypedTable editor, or product-target priority editor."""

    title = "Project & requirements"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.proj: Project | None = None
        self.reqs: list[Requirement] = []
        self.target_view: ProductTargetRequirements | None = None
        self.cat_label: str = ""
        self.is_stale: bool = False
        self.editing = False
        self.edit_start: list[dict[str, str]] = []

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(0, 4))
        self.head = heading(top, "Project & requirements", 16, bg=BG)
        self.head.pack(side="left")
        ttk.Button(top, text="New project…", command=self.app.new_project).pack(side="right")
        self.export_btn = ttk.Button(top, text="Export requirements…", command=self.export)
        self.export_btn.pack(side="right", padx=(0, 6))
        self.redacted_btn = ttk.Button(
            top,
            text="Export redacted PDF…",
            command=lambda: self.app.export_redacted(self.app.project),
        )
        self.redacted_btn.pack(side="right", padx=(0, 6))

        self.sub = muted(self, "", bg=BG, wrap=900)
        self.sub.pack(fill="x", pady=(0, 8))

        self.panel = Panel(self)
        self.panel.pack(fill="both", expand=True)
        bar = tk.Frame(self.panel, bg=PANEL)
        bar.pack(fill="x", pady=(0, 6))
        self.bar_btns = tk.Frame(bar, bg=PANEL)
        self.bar_btns.pack(side="right")
        self.note = muted(bar, "", wrap=700)
        self.note.pack(side="left", fill="x", expand=True, padx=(0, 8))
        bar.bind(
            "<Configure>",
            lambda e: self.note.configure(wraplength=max(px(220), e.width - self.bar_btns.winfo_reqwidth() - px(16))),
        )
        self.edit_btn = ttk.Button(self.bar_btns, text="Edit requirements", command=self.start_edit)
        self.save_btn = ttk.Button(self.bar_btns, text="Save changes", command=self.save)
        self.cancel_btn = ttk.Button(self.bar_btns, text="Cancel editing", command=self.cancel_edit)
        self.bulk_prio_btn = ttk.Menubutton(self.bar_btns, text="Set all priorities…")
        prio_menu = tk.Menu(self.bulk_prio_btn, tearoff=0)
        for prio in model.PRIORITIES:
            prio_menu.add_command(
                label=f"Set all to {prio}",
                command=lambda p=prio: self._bulk_set_priority(p),
            )
        prio_menu.add_separator()
        prio_menu.add_command(
            label="Reset all to Library default",
            command=lambda: self._bulk_set_priority(None),
        )
        self.bulk_prio_btn.configure(menu=prio_menu)
        self.reset_prio_btn = ttk.Button(
            self.bar_btns,
            text="Reset priority to Library default",
            command=self._reset_target_priority,
        )

        self.view = tk.Frame(self.panel, bg=PANEL)
        self.view.pack(fill="both", expand=True)

        # Product-target controls bar (shown only for source='product' projects).
        self.target_bar = tk.Frame(self.view, bg=PANEL)
        tk.Label(self.target_bar, text="Requested product:", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(side="left")
        self.target_model_var = tk.StringVar()
        self.target_box = ttk.Combobox(
            self.target_bar,
            textvariable=self.target_model_var,
            values=[],
            state="readonly",
            width=30,
        )
        self.target_box.pack(side="left", padx=(6, 6))
        self.change_target_btn = ttk.Button(
            self.target_bar,
            text="Change target",
            command=self._change_target_product,
        )
        self.change_target_btn.pack(side="left")
        self.review_target_btn = ttk.Button(
            self.target_bar,
            text="Open Review",
            command=self._open_target_review,
        )
        self.target_pending_label = tk.Label(self.target_bar, text="", bg=PANEL, fg=WARN_FG)

        self.detail = muted(self.view, "", wrap=900)
        self.detail.pack(side="bottom", fill="x", pady=(6, 0))
        self.table = Table(
            self.view,
            [
                ("rid", "ID", 80, "w"),
                ("attribute", "Attribute", 220, "w"),
                ("rule", "Rule", 80, "w"),
                ("value", "Requirement", 95, "w"),
                ("value2", "Up to", 70, "w"),
                ("unit", "Unit", 60, "w"),
                ("priority", "Priority", 120, "w"),
                ("check", "Check", 60, "w"),
                ("wording", "Client wording", 320, "w"),
            ],
            height=12,
            stretch="wording",
            tags={"check": FAIL_FG},
            on_select=self._selected,
        )
        self.table.pack(fill="both", expand=True)

        self.prod_table = Table(
            self.view,
            [
                ("rid", "ID", 80, "w"),
                ("attribute", "Attribute", 220, "w"),
                ("rule", "Rule", 80, "w"),
                ("value", "Requirement", 95, "w"),
                ("value2", "Up to", 70, "w"),
                ("unit", "Unit", 60, "w"),
                ("priority", "Priority ✎", 120, "w"),
                ("source", "Source", 130, "w"),
                ("notes", "Notes", 240, "w"),
            ],
            height=12,
            stretch="notes",
            editors={"priority": list(model.PRIORITIES)},
            on_edit=self._prod_priority_edited,
            on_select=self._prod_selected,
        )

        self.edit_frame = tk.Frame(self.panel, bg=PANEL)
        self.tt = TypedTable(self.edit_frame, self.app, on_change=self._edit_changed, height=12, wrap=900)
        self.tt.pack(fill="both", expand=True)

    # ---------------------------------------------------------------- screen protocol
    def refresh(self) -> None:
        p = self.app.project
        if not p:
            self.proj = None
            self.reqs = []
            self._stop_edit()
            self._show()
            return
        if self.editing and self.proj is not None and self.proj.id == p.get("project_id"):
            return
        if self.editing:
            self._stop_edit()

        cat = str(p.get("category_slug") or self.app.category)
        proj_name = str(p.get("name") or "")
        proj_id = p.get("project_id")
        data_dir, loc = self.app.paths.root, self.app.location_file

        def load(
            _ui: Any,
        ) -> tuple[
            Project,
            list[Requirement],
            str,
            bool,
            list[Any],
            dict[str, tuple[str, int]],
            ProductTargetRequirements | None,
        ]:
            proj, reqs = get_project_requirements(cat, proj_name, data_dir=data_dir, location_file=loc)
            latest = get_latest_ranking(cat, proj_name, data_dir=data_dir, location_file=loc)
            cat_label = str(p.get("category") or cat)
            choices: list[Any] = []
            examples: dict[str, tuple[str, int]] = {}
            target_view: ProductTargetRequirements | None = None
            if proj.source == "product":
                target_view = get_product_target_requirements(
                    cat, proj_name, data_dir=data_dir, location_file=loc
                )
                cat_label = target_view.category_label
            elif proj.source == "typed":
                cat_obj, attrs = list_library_attributes(cat, data_dir=data_dir, location_file=loc)
                cat_label = cat_obj.label
                choices = model.library_choices(attrs)
                try:
                    examples = model.value_examples(
                        list_products_with_specs(cat, data_dir=data_dir, location_file=loc)
                    )
                except Exception:  # noqa: BLE001
                    examples = {}
            return (
                proj,
                reqs,
                cat_label,
                bool(latest.rank_run and latest.staleness.is_stale),
                choices,
                examples,
                target_view,
            )

        self.app.read(load, lambda val: self._loaded(proj_id, val))

    def _loaded(
        self,
        expected_id: Any,
        value: tuple[
            Project,
            list[Requirement],
            str,
            bool,
            list[Any],
            dict[str, tuple[str, int]],
            ProductTargetRequirements | None,
        ],
    ) -> None:
        p = self.app.project
        if not p or p.get("project_id") != expected_id:
            return
        proj, reqs, cat_label, is_stale, choices, examples, target_view = value
        self.proj = proj
        self.reqs = reqs
        self.target_view = target_view
        self.cat_label = cat_label
        self.is_stale = is_stale
        if choices:
            self.tt.set_choices(choices, examples)
        self._show()

    def _show(self) -> None:
        proj = self.proj
        self.export_btn.configure(state="normal" if proj else "disabled")
        self.redacted_btn.configure(
            state="normal" if proj and proj.source not in ("typed", "product") else "disabled"
        )
        self.target_bar.pack_forget()
        self.prod_table.pack_forget()
        self.bulk_prio_btn.pack_forget()
        self.reset_prio_btn.pack_forget()
        self.review_target_btn.pack_forget()
        self.target_pending_label.pack_forget()

        if proj is None:
            self.head.configure(text="Project & requirements")
            self.sub.configure(text="No project is open. Open one on the Projects screen, or start a New project.")
            self.note.configure(text="")
            self.edit_btn.pack_forget()
            self.table.pack(fill="both", expand=True)
            self.table.set_rows([])
            self.detail.configure(text="")
            return

        self.head.configure(text=proj.name)
        if proj.source == "product" and self.target_view is not None:
            tv = self.target_view
            target_model = tv.target_product.model if tv.target_product is not None else ""
            self.sub.configure(
                text=model.requirements_heading(
                    proj,
                    self.cat_label,
                    self.reqs,
                    effective_count=len(tv.effective),
                    reference_model=target_model,
                )
            )
            self.edit_btn.pack_forget()
            self.table.pack_forget()

            all_models = sorted([prod.model for prod in tv.all_products], key=str.casefold)
            self.target_box.configure(values=all_models)
            self.target_model_var.set(target_model if target_model in all_models else (all_models[0] if all_models else ""))
            self.target_bar.pack(fill="x", pady=(0, 6))
            if tv.pending_target_specs:
                self.target_pending_label.configure(
                    text=f"{len(tv.pending_target_specs)} pending spec row(s) on {target_model} – review before sending client report"
                )
                self.review_target_btn.pack(side="right", padx=(6, 0))
                self.target_pending_label.pack(side="right")

            self.reset_prio_btn.configure(state="disabled")
            self.reset_prio_btn.pack(side="right")
            self.bulk_prio_btn.configure(state="normal" if tv.effective else "disabled")
            self.bulk_prio_btn.pack(side="right", padx=(0, 6))
            notes = ["Requirements come from the requested product's stated specs. Click a Priority ✎ cell to customize it."]
            if self.is_stale:
                notes.insert(0, "Data changed since the last ranking – rank again (step 4).")
            self.note.configure(text=" ".join(notes))

            by_attr_id = {
                (r.attr_id or "").upper(): r
                for r in tv.explicit_requirements
                if not r.is_new and r.attr_id
            }
            eff_rows = [
                model.effective_requirement_row(
                    eff,
                    default_priority=tv.library_defaults_by_attr_id.get(eff.display_id.upper(), "Important"),
                    explicit_req=by_attr_id.get(eff.display_id.upper()),
                )
                for eff in tv.effective
            ]
            self.prod_table.pack(fill="both", expand=True)
            self.prod_table.set_rows(eff_rows)
            self.detail.configure(text=model.effective_requirement_detail(None))
            return

        self.table.pack(fill="both", expand=True)
        self.sub.configure(text=model.requirements_heading(proj, self.cat_label, self.reqs))
        typed = proj.source == "typed"
        notes_std: list[str] = []
        if self.is_stale:
            notes_std.append("Data changed since the last ranking – rank again (step 4).")
        notes_std.append(
            "Typed by hand – Edit requirements to add, change or remove rows."
            if typed
            else "Mapped from the client's document – read-only here. Correct flagged rows on Review → Client requirements."
        )
        self.note.configure(text=" ".join(notes_std))
        if typed and not self.editing:
            self.edit_btn.pack(side="right")
        elif not typed:
            self.edit_btn.pack_forget()
        rows = [model.requirement_row(r) for r in self.reqs]
        self.table.set_rows(rows, row_tag=lambda r: "check" if r["check"] else None)
        self.detail.configure(text="Select a requirement to see the client's wording and notes in full.")

    def _selected(self, row: dict | None) -> None:
        if not row:
            return
        req: Requirement = row["_req"]
        self.detail.configure(text=model.requirement_detail(req))

    # ---------------------------------------------------------------- product-target helpers
    def _prod_selected(self, row: dict | None) -> None:
        self.reset_prio_btn.configure(state="normal" if (row and row.get("can_reset")) else "disabled")
        self.detail.configure(text=model.effective_requirement_detail(row))

    def _prod_priority_edited(self, row: dict[str, Any], key: str, value: str) -> None:
        if key != "priority" or self.proj is None or row.get("_no_edit"):
            return
        new_prio = (value or "").strip()
        if not new_prio or new_prio == row.get("_eff").priority:
            return
        attr_id = str(row["rid"])
        p = self.app.project or {}
        cat = str(p.get("category_slug") or self.app.category)
        proj_name = self.proj.name
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> Any:
            return set_product_target_priority(
                cat,
                proj_name,
                attr_id,
                new_prio,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(_res: Any) -> None:
            self.app.log(f"Priority for {attr_id} set to {new_prio}.", style="note")
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Update priority ({attr_id})", fn, done)

    def _reset_target_priority(self) -> None:
        if self.proj is None or self.proj.source != "product":
            return
        row = self.prod_table.selected()
        if not row or not row.get("can_reset"):
            return
        attr_id = str(row["rid"])
        p = self.app.project or {}
        cat = str(p.get("category_slug") or self.app.category)
        proj_name = self.proj.name
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> bool:
            return reset_product_target_priority(
                cat,
                proj_name,
                attr_id,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(changed: bool | None) -> None:
            if changed:
                self.app.log(f"Priority for {attr_id} reset to Library default.", style="note")
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Reset priority ({attr_id})", fn, done)

    def _bulk_set_priority(self, priority: str | None) -> None:
        if self.proj is None or self.proj.source != "product" or self.target_view is None:
            return
        count = len(self.target_view.effective)
        if count <= 0:
            return
        if not self.ask(model.bulk_priority_question(self.proj.name, count, priority)):
            return

        p = self.app.project or {}
        cat = str(p.get("category_slug") or self.app.category)
        proj_name = self.proj.name
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> int:
            return set_all_product_target_priorities(
                cat,
                proj_name,
                priority,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(changed: int | None) -> None:
            if changed is not None:
                if priority is None:
                    self.app.log(f"Reset {changed} priority override(s) to Library defaults.", style="note")
                else:
                    self.app.log(
                        f"Set priority to {priority} across {proj_name} ({changed} updated).",
                        style="note",
                    )
            self.app.refresh_status()
            self.refresh()

        label = "Reset all priorities" if priority is None else f"Set all priorities to {priority}"
        self.app.run_task(label, fn, done)

    def _change_target_product(self) -> None:
        if self.proj is None or self.proj.source != "product":
            return
        chosen = self.target_model_var.get().strip()
        cur = (
            self.target_view.target_product.model
            if self.target_view and self.target_view.target_product is not None
            else ""
        )
        if not chosen or chosen.casefold() == cur.casefold():
            return
        if not self.ask(
            f"Switch the requested product of {self.proj.name!r} from {cur or '(none)'} to {chosen}?\n\n"
            "Requirements will come from the new product's specs (any saved ranking will be marked stale)."
        ):
            self.target_model_var.set(cur)
            return
        p = self.app.project or {}
        cat = str(p.get("category_slug") or self.app.category)
        proj_name = self.proj.name
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> Project:
            return set_project_reference_product(
                cat,
                proj_name,
                chosen,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(updated: Project | None) -> None:
            if updated is not None and self.app.project:
                self.app.project["reference_model"] = chosen
                self.app.project["reference_product_id"] = updated.reference_product_id
                self.app.project["stage"] = updated.stage
            self.app.log(f"Requested product changed to {chosen}.", style="note")
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Change target product to {chosen}", fn, done)

    def _open_target_review(self) -> None:
        if self.target_view and self.target_view.target_product is not None:
            self.app.open_review_specs(self.target_view.target_product.model)

    # ---------------------------------------------------------------- editing a typed project
    def start_edit(self) -> None:
        if self.proj is None or self.proj.source != "typed":
            return
        rows = model.typed_rows_from_requirements(self.reqs, self.tt.choices)
        self.tt.set_rows(rows)
        self.edit_start = [dict(r) for r in self.tt.typed]
        self.editing = True
        self.view.pack_forget()
        self.edit_frame.pack(fill="both", expand=True)
        self.edit_btn.pack_forget()
        self.save_btn.pack(side="right")
        self.save_btn.configure(state="disabled")
        self.cancel_btn.pack(side="right", padx=(0, 6))
        self.note.configure(
            text="Editing – double-click a row for a form (or click a ✎ cell). Save changes writes these rows "
            "into SQLite; re-run Rank (step 4) afterwards."
        )

    def has_unsaved(self) -> bool:
        return self.editing and self._rows_key(self.tt.typed) != self._rows_key(self.edit_start)

    @staticmethod
    def _rows_key(rows: list[dict[str, str]]) -> list[tuple[str, str, str, str]]:
        return [
            (r.get("attr", ""), str(r.get("value", "")), str(r.get("value2", "")), r.get("priority", ""))
            for r in rows
        ]

    def _edit_changed(self) -> None:
        if self.editing:
            self.save_btn.configure(state="normal" if self.has_unsaved() else "disabled")

    def cancel_edit(self) -> None:
        if self.has_unsaved() and not self.ask("Discard the changes to the requirements?"):
            return
        self._stop_edit()
        self._show()

    def _stop_edit(self) -> None:
        self.editing = False
        self.edit_frame.pack_forget()
        self.save_btn.pack_forget()
        self.cancel_btn.pack_forget()
        self.view.pack(fill="both", expand=True)

    def save(self) -> None:
        if self.proj is None:
            return
        rows = self.tt.service_rows()
        p = self.app.project or {}
        cat = str(p.get("category_slug") or self.app.category)
        proj_name = self.proj.name
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> Any:
            return update_typed_project(cat, proj_name, rows, data_dir=data_dir, location_file=loc)

        self.app.run_task("Save the requirements", fn, self._saved)

    def _saved(self, res: Any) -> None:
        if not res.saved:
            self.app.log("Nothing changed in the requirements.", style="note")
        else:
            parts = [
                f"{len(getattr(res, k))} {w}"
                for k, w in (("added", "added"), ("changed", "changed"), ("removed", "removed"))
                if getattr(res, k)
            ]
            self.app.log(
                f"Requirements saved ({', '.join(parts) or 'updated'}) for {res.project.name}. "
                "Rank again (step 4) for an up-to-date ranking and client report.",
                style="note",
            )
        self._stop_edit()
        self.note.configure(text="Saved – refreshing…")
        self.refresh()

    # ---------------------------------------------------------------- export
    def export(self) -> None:
        if self.proj is None:
            return
        p = self.app.project or {}
        cat = str(p.get("category_slug") or self.app.category)
        proj_name = self.proj.name
        suggested = default_project_export_path(self.app.paths, cat, proj_name, "requirements")
        suggested.parent.mkdir(parents=True, exist_ok=True)
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Export requirements",
            initialdir=str(suggested.parent),
            initialfile=suggested.name,
            defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx")],
        )
        if not path:
            return
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> Any:
            return export_requirements_sheet(cat, proj_name, out=path, data_dir=data_dir, location_file=loc)

        def done(res: Any) -> None:
            self.app.log(f"Requirements exported: {res.path}", style="note")
            self.app.file("requirements", res.path)

        self.app.run_task("Export the requirements", fn, done)
