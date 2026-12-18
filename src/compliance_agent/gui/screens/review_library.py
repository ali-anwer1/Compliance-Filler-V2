"""Review -> Library tab: flags, fixes, Keep, Add/Edit/Retire attributes, review gate & export.

# ported from legacy gui/screens/review_library.py
Reads and writes strictly through ``compliance_agent.services.*`` (no SQLite/db imports).
"""

from __future__ import annotations

import copy
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from compliance_agent.gui import model
from compliance_agent.gui.dialogs import FixDialog, LibraryAttributeDialog
from compliance_agent.gui.widgets import PANEL, SaveBar, Table, muted, px, table_pane
from compliance_agent.services.export import (
    ExportResult,
    default_category_export_path,
    export_library_sheet,
)
from compliance_agent.services.library import (
    LibraryCheckResult,
    LibraryMarksResult,
    add_library_attribute,
    check_library,
    edit_library_attribute,
    get_attribute_edit_impact,
    get_library_marks_edit_impact,
    mark_library_rows,
    retire_library_attribute,
    set_library_review_state,
)


class LibraryTab:
    """Library tab mixin hosted inside ``ReviewScreen``."""

    def _build_library(self, f: tk.Frame) -> None:
        gate = tk.Frame(f, bg="#fff8e6", highlightbackground="#e6c98a", highlightthickness=1, padx=10, pady=6)
        gate.pack(fill="x", pady=(0, 8))
        self.gate = gate
        self.mark_btn = ttk.Button(gate, text="Mark Library reviewed…", command=self.mark_reviewed)
        self.mark_btn.pack(side="right")
        ttk.Button(gate, text="Export Library…", command=self._export_library).pack(side="right", padx=(0, 6))
        self.gate_text = tk.Label(gate, text="", bg="#fff8e6", anchor="w", justify="left", wraplength=px(640))
        self.gate_text.pack(side="left", fill="x", expand=True)

        muted(
            f,
            "Rows flagged by the Library check. Tick Apply to use a suggested fix, double-click a flagged row for "
            "Edit fix…, or select a row and press No change needed to hide it until its flag changes. Toggle "
            "Show all attributes to add, edit, or retire any row.",
            wrap=920,
        ).pack(fill="x", pady=(0, 4))

        bar = tk.Frame(f, bg=PANEL)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Button(bar, text="Tick all with a fix", command=lambda: self.tick_library(True)).pack(side="left")
        ttk.Button(bar, text="Untick all", command=lambda: self.tick_library(False)).pack(side="left", padx=(6, 0))

        ttk.Button(bar, text="Check again", command=lambda: self.recheck_library(False)).pack(side="right")
        ttk.Button(
            bar,
            text="Suggest keywords (AI)",
            command=lambda: self.recheck_library(True),
        ).pack(side="right", padx=(0, 6))
        ttk.Button(
            bar,
            text="Edit fix…",
            command=lambda: self.edit_fix(self.lib_table.selected()),
        ).pack(side="right", padx=(0, 6))
        ttk.Button(bar, text=f"{model.NO_CHANGE} / undo", command=self.keep_library).pack(side="right", padx=(0, 6))

        crud_bar = tk.Frame(f, bg=PANEL)
        crud_bar.pack(fill="x", pady=(0, 4))
        ttk.Button(crud_bar, text="Add attribute…", command=self.add_attribute).pack(side="left")
        ttk.Button(
            crud_bar,
            text="Edit attribute…",
            command=lambda: self.edit_attribute(self.lib_table.selected()),
        ).pack(side="left", padx=(6, 0))
        ttk.Button(
            crud_bar,
            text="Retire attribute…",
            command=lambda: self.retire_attribute(self.lib_table.selected()),
        ).pack(side="left", padx=(6, 0))

        self.show_all_lib = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            crud_bar,
            text="Show all attributes",
            variable=self.show_all_lib,
            command=self.show_library,
        ).pack(side="right")
        self.show_kept = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            crud_bar,
            text=f"Show rows marked {model.NO_CHANGE}",
            variable=self.show_kept,
            command=self.show_library,
        ).pack(side="right", padx=(0, 12))

        self.lib_note = muted(f, "", wrap=920)
        self.lib_note.pack(fill="x", pady=(0, 6))

        self.lib_bar = SaveBar(
            f,
            "Apply ticked fixes",
            self.save_library,
            lambda: self._discard_tab("library"),
        )
        self.lib_bar.pack(side="bottom", fill="x", pady=(6, 0))

        top, self.lib_detail = table_pane(f)
        self.lib_table = Table(
            top,
            [
                ("req", "Attribute", 230, "w"),
                ("flags", "Flagged because", 330, "w"),
                ("fix", "Suggested fix", 300, "w"),
                ("kept", model.NO_CHANGE, 120, "w"),
            ],
            height=10,
            stretch="fix",
            on_toggle=self._lib_toggled,
            on_open=self._open_lib_row,
            tick_label="Apply",
            header_tips=model.LIB_TIPS,
            on_select=lambda r: self.lib_detail.configure(
                text=model.library_detail(r and r["_row"], r and self.lib_edits.get(r["id"]))
            ),
        )
        self.lib_table.pack(fill="both", expand=True)

    def _open_lib_row(self, row: dict[str, Any]) -> None:
        r = row["_row"]
        e = self.lib_edits.get(r["id"], {})
        if r.get("flags") or e.get("fix", r.get("fix")):
            self.edit_fix(row)
        else:
            self.edit_attribute(row)

    def show_library(self) -> None:
        all_rows = self.lib.get("rows", [])
        shown = model.library_shown(
            all_rows,
            self.lib_edits,
            bool(self.show_kept.get()),
            bool(self.show_all_lib.get()),
        )
        rows = [model.library_table_row(r, self.lib_edits.get(r["id"])) for r in shown]
        self.lib_table.set_rows(
            rows,
            row_tag=lambda r: model.CHANGED
            if model.library_changed(r["_row"], self.lib_edits.get(r["id"]))
            else None,
        )

        notes: list[str] = []
        if self.lib.get("error"):
            notes.append(str(self.lib["error"]))
        elif not rows:
            notes.append(
                "No Library row is flagged (tick Show all attributes to add, edit, or retire rows)."
                if not self.show_all_lib.get()
                else "No active attributes in this Library yet."
            )

        flagged_only_rows = [r for r in all_rows if r["flags"] or r["fix"]]
        visible_unkept = model.library_shown(flagged_only_rows, self.lib_edits, False, False)
        n_kept = len(flagged_only_rows) - len(visible_unkept)
        if n_kept and not self.show_kept.get():
            notes.append(
                f"{n_kept} row(s) marked {model.NO_CHANGE} are hidden – tick Show rows marked "
                f"{model.NO_CHANGE} to see or undo them."
            )

        reviewed = bool(self.lib.get("reviewed"))
        flagged = sum(1 for r in all_rows if r["flags"] and not r["keep"])
        self.gate_text.configure(
            text=model.library_review_text(reviewed, flagged, n_kept),
            bg="#e3f2e6" if reviewed else "#fff8e6",
        )
        self.gate.configure(
            bg="#e3f2e6" if reviewed else "#fff8e6",
            highlightbackground="#9cc9a6" if reviewed else "#e6c98a",
        )
        self.mark_btn.configure(
            text="Library reviewed ✓" if reviewed else "Mark Library reviewed…",
            state="disabled" if (reviewed or bool(self.lib.get("error")) or not all_rows) else "normal",
        )
        self.lib_note.configure(text="\n".join(notes))
        self.lib_detail.configure(text=model.library_detail(None))
        self._lib_counts()

    def mark_reviewed(self) -> None:
        if model.library_marks(self.lib["rows"], self.lib_edits):
            self.app.info("Apply or discard the unsaved Library changes first.")
            return
        all_rows = self.lib["rows"]
        flagged = sum(1 for r in all_rows if r["flags"] and not r["keep"])
        q = (
            "Mark the Library reviewed?\n\nThis says a person has checked EVERY Library row – check type "
            "(at least / at most …), unit, priority and keywords – not only the flagged ones. Every result "
            "in this category depends on it."
            + (
                f"\n\n{flagged} row(s) are still flagged (not kept). Continue only if you have looked at them."
                if flagged
                else ""
            )
        )
        if not self.ask(q):
            return
        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> Any:
            return set_library_review_state(
                cat,
                reviewed=True,
                who=who,
                why="Marked reviewed in GUI",
                data_dir=data_dir,
                location_file=loc,
            )

        def done(updated_cat: Any) -> None:
            if updated_cat is not None and updated_cat.is_reviewed:
                self.app.log(
                    f"Library '{updated_cat.slug}' marked reviewed (v{updated_cat.library_version}). "
                    "Client documents can be mapped now.",
                    style="note",
                )
                self.app.offer_project(cat)
            self.app.refresh_status()
            self.refresh()

        self.app.run_task("Mark the Library reviewed", fn, done)

    def _lib_counts(self) -> None:
        rows = self.lib_table.rows
        ticked = sum(1 for r in rows if r["_tick"])
        changed = len(model.library_marks(self.lib["rows"], self.lib_edits))
        any_apply = any(
            bool(self.lib_edits.get(r["id"], {}).get("apply", r["apply"]))
            for r in self.lib["rows"]
        )
        summary = (
            (f"{ticked} of {len(rows)} fix(es) ticked Apply" + (f" · {changed} change(s) not saved yet" if changed else ""))
            if rows
            else " "
        )
        self.lib_bar.set(changed, summary, can_save=bool(any_apply or changed))
        self._tab_labels()

    def keep_library(self) -> None:
        sel = self.lib_table.selected_all()
        if not sel:
            self.app.info(
                "Select the Library rows to mark No change needed first (Shift- or Ctrl-click for several)."
            )
            return
        for row in sel:
            r = row["_row"]
            kept = bool(self.lib_edits.get(r["id"], {}).get("keep", r.get("keep", False)))
            model.set_library_keep(self.lib_edits, r, not kept)
        self.show_library()
        self.app.log(
            f"{len(sel)} row(s) updated – click Apply ticked fixes to save marks to SQLite.",
            style="note",
        )

    def _lib_toggled(self, row: dict[str, Any]) -> None:
        edit = self.lib_edits.setdefault(row["id"], {})
        edit["apply"] = row["_tick"]
        if row["_tick"]:
            edit["keep"] = False
        self.lib_table.update_row(row)
        self._lib_counts()

    def tick_library(self, on: bool) -> None:
        skipped = 0
        for row in self.lib_table.rows:
            e = self.lib_edits.get(row["id"], {})
            has_fix = bool(str(e.get("fix", row["_row"]["fix"]) or "").strip())
            if on and not has_fix:
                if not row["_tick"]:
                    skipped += 1
                continue
            edit = self.lib_edits.setdefault(row["id"], {})
            edit["apply"] = on
            if on:
                edit["keep"] = False
            row["_tick"] = on
        self.lib_table.refresh_ticks()
        self.lib_table.refresh_all()
        self._lib_counts()
        if skipped:
            self.app.log(
                f"{skipped} row(s) have no suggested fix yet – double-click one (or Edit fix…) to write one.",
                style="note",
            )

    def edit_fix(self, row: dict[str, Any] | None) -> None:
        if not self.need(row, "Select a Library row first."):
            return
        assert row is not None
        r = row["_row"]
        e = self.lib_edits.setdefault(row["id"], {})
        dlg = FixDialog(self, r, e.get("fix", r["fix"]))
        self.wait_window(dlg)
        if dlg.result is None:
            if not e:
                self.lib_edits.pop(row["id"], None)
            return
        e["fix"] = dlg.result
        e["apply"] = bool(dlg.result.strip())
        if e["apply"]:
            e["keep"] = False
        row["_tick"] = e["apply"]
        new_row = model.library_table_row(r, e)
        row.update({k: v for k, v in new_row.items() if k != "id"})
        self.lib_table.update_row(row)
        self.lib_detail.configure(text=model.library_detail(r, e))
        self._lib_counts()

    def save_library(self) -> None:
        marks = model.library_marks(self.lib["rows"], self.lib_edits)
        ticked_all = any(
            bool(self.lib_edits.get(r["id"], {}).get("apply", r["apply"]))
            for r in self.lib["rows"]
        )
        if not marks and not ticked_all:
            return

        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")
        if ticked_all:
            fixes_by_id = {
                r["id"]: str(self.lib_edits.get(r["id"], {}).get("fix", r["fix"]) or "")
                for r in self.lib["rows"]
                if bool(self.lib_edits.get(r["id"], {}).get("apply", r["apply"]))
            }
            impact = get_library_marks_edit_impact(cat, fixes_by_id, data_dir=data_dir, location_file=loc)
            if impact.spec_count or impact.requirement_count:
                if not self.ask(
                    "One or more ticked fixes change an attribute's unit or check type.\n\n"
                    f"Saving will move {impact.spec_count} saved product value(s) to Pending and flag "
                    f"{impact.requirement_count} requirement(s) CHECK across {impact.project_count} project(s).\n\n"
                    "Apply ticked fixes anyway?",
                    icon="warning",
                ):
                    return

        attr_names = {r["id"]: r["attribute"] for r in self.lib["rows"]}
        attr_flags = {r["id"]: r["flags"] for r in self.lib["rows"]}

        def fn(_ui: Any) -> tuple[LibraryMarksResult | None, LibraryCheckResult | None]:
            marked = (
                mark_library_rows(cat, marks, who=who, data_dir=data_dir, location_file=loc)
                if marks
                else None
            )
            applied = (
                check_library(cat, apply=True, who=who, data_dir=data_dir, location_file=loc)
                if ticked_all
                else None
            )
            return marked, applied

        def done(value: tuple[LibraryMarksResult | None, LibraryCheckResult | None] | None, sent: dict[Any, Any]) -> None:
            if value is not None:
                marked, applied = value
                if applied is not None:
                    kept = len(applied.kept)
                    self.app.log(
                        f"Library: {applied.applied_count} fix(es) applied; {applied.flagged_count} row(s) flagged"
                        + (f" ({kept} kept as they are)." if kept else "."),
                        style="note",
                    )
                    text = model.still_flagged_text(applied, attr_names=attr_names, attr_flags=attr_flags)
                    if text:
                        self.app.log(text, style="note")
                        self.after(150, lambda: self.app.info(text))
                elif marked is not None:
                    self.app.log(
                        f"Library: {marked.changed} row(s) saved (nothing ticked to apply).",
                        style="note",
                    )
                model.drop_saved_decisions(self.lib_edits, sent)
            self.app.refresh_status()
            self.refresh()

        sent = copy.deepcopy(self.lib_edits)
        n_apply = sum(1 for r in self.lib_table.rows if r["_tick"])
        label = f"Apply {n_apply} Library fix(es)" if ticked_all else "Save Library marks"
        self.app.run_task(label, fn, lambda value: done(value, sent))

    def recheck_library(self, suggest_keywords: bool = False) -> None:
        if model.library_marks(self.lib["rows"], self.lib_edits) and not self.ask(
            "The Library tab has unsaved changes – running a check replaces suggested fixes.\n\n"
            "Check again anyway?"
        ):
            return
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            return
        prof: str | None = None
        ai_model: str | None = None
        if suggest_keywords:
            prof, ai_model = self.app.task_ai("library")
            choice = self.app.task_choice("library")
            label = choice.label if choice is not None else self.app.profile_var.get()
            if not self.ask(
                f"Check Library and suggest datasheet keywords using {label}?\n\n"
                "Only phrases actually found in your category's datasheets (and not too broad) are kept."
            ):
                return

        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> LibraryCheckResult:
            return check_library(
                cat,
                suggest_keywords=suggest_keywords,
                profile=prof,
                model=ai_model,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: LibraryCheckResult | None) -> None:
            if res is not None:
                self.app.log(
                    f"Library checked: {res.flagged_count} of {res.total_rows} row(s) flagged; "
                    f"{res.uncovered_count} spec line(s) uncovered.",
                    style="note",
                )
                if res.cut_warnings:
                    for warn in res.cut_warnings:
                        self.app.log(f"WARNING: {warn}", style="error")
                    self.app.warn(
                        "Some datasheets were cut for keyword suggestions:\n\n"
                        + "\n".join(f"- {w}" for w in res.cut_warnings)
                    )
            self.lib_edits.clear()
            self.app.refresh_status()
            self.refresh()

        task_title = "Check Library + suggest keywords" if suggest_keywords else "Check the Library"
        self.app.run_task(task_title, fn, done)

    # ---- Add / Edit / Retire attributes directly
    def add_attribute(self) -> None:
        cat_obj = self.lib.get("category")
        if cat_obj is None:
            self.app.info("Select or create a category first.")
            return
        all_rows = self.lib["rows"]
        sections = list(dict.fromkeys(r["section"] for r in all_rows if r.get("section")))
        existing_ids = [r["id"] for r in all_rows]
        dlg = LibraryAttributeDialog(
            self,
            prefix=cat_obj.id_prefix,
            sections=sections or ["A General"],
            existing_ids=existing_ids,
            attr=None,
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return
        res_vals = dlg.result
        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> Any:
            return add_library_attribute(
                cat,
                attr_id=res_vals["attr_id"],
                section=res_vals["section"],
                name=res_vals["name"],
                check_type=res_vals["check_type"],
                default_priority=res_vals["default_priority"],
                unit=res_vals["unit"],
                look_for=res_vals["look_for"],
                keywords=res_vals["keywords"],
                exclude=res_vals["exclude"],
                mapping=res_vals["mapping"],
                who=who,
                why="Added in GUI",
                data_dir=data_dir,
                location_file=loc,
            )

        def done(out: Any) -> None:
            if out is not None:
                attr, updated_cat = out
                self.app.log(
                    f"Added attribute {attr.attr_id} {attr.name} (Library v{updated_cat.library_version} – review again).",
                    style="note",
                )
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Add {res_vals['attr_id']}", fn, done)

    def edit_attribute(self, row: dict[str, Any] | None) -> None:
        if not self.need(row, "Select an attribute row first (tick Show all attributes if hidden)."):
            return
        assert row is not None
        cat_obj = self.lib.get("category")
        if cat_obj is None:
            return
        attr = row["_row"]["attr"]
        all_rows = self.lib["rows"]
        sections = list(dict.fromkeys(r["section"] for r in all_rows if r.get("section")))
        existing_ids = [r["id"] for r in all_rows]
        dlg = LibraryAttributeDialog(
            self,
            prefix=cat_obj.id_prefix,
            sections=sections or [attr.section],
            existing_ids=existing_ids,
            attr=attr,
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return
        res_vals = dlg.result
        updates = {
            "section": res_vals["section"],
            "name": res_vals["name"],
            "unit": res_vals["unit"],
            "check_type": res_vals["check_type"],
            "default_priority": res_vals["default_priority"],
            "look_for": res_vals["look_for"],
            "keywords": res_vals["keywords"],
            "exclude": res_vals["exclude"],
            "mapping": res_vals["mapping"],
        }
        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")
        ai_fields = model.ai_visible_changes(attr, updates)
        reval_changed = (
            str(updates["unit"]).strip() != attr.unit.strip()
            or str(updates["check_type"]).strip().upper() != attr.check_type.upper()
        )
        impact = (
            get_attribute_edit_impact(cat, attr.attr_id, data_dir=data_dir, location_file=loc)
            if reval_changed
            else None
        )
        warnings: list[str] = []
        if impact is not None and (impact.spec_count or impact.requirement_count):
            warnings.append(
                f"Changing unit / check type will move {impact.spec_count} saved product value(s) to Pending "
                f"and flag {impact.requirement_count} requirement(s) CHECK across {impact.project_count} project(s)."
            )
        if ai_fields and cat_obj.is_reviewed:
            warnings.append(
                f"Changing {', '.join(ai_fields)} bumps the Library version and clears the reviewed mark "
                "(mapping new client documents will require marking the Library reviewed again)."
            )
        if warnings and not self.ask("\n\n".join(warnings) + "\n\nSave anyway?", icon="warning"):
            return

        def fn(_ui: Any) -> Any:
            return edit_library_attribute(
                cat,
                attr.attr_id,
                updates=updates,
                who=who,
                why="Edited in GUI",
                data_dir=data_dir,
                location_file=loc,
            )

        def done(out: Any) -> None:
            if out is not None:
                updated_attr, updated_cat, bumped = out
                bump_note = (
                    f" (Library bumped to v{updated_cat.library_version} – mark reviewed again)"
                    if bumped
                    else ""
                )
                self.app.log(f"Saved {updated_attr.attr_id} {updated_attr.name}{bump_note}.", style="note")
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Edit {attr.attr_id}", fn, done)

    def retire_attribute(self, row: dict[str, Any] | None) -> None:
        if not self.need(row, "Select an attribute row to retire first."):
            return
        assert row is not None
        attr = row["_row"]["attr"]
        if not self.ask(
            f"Retire {attr.attr_id} – {attr.name}?\n\n"
            "Retired attributes stay in SQLite history (the ID cannot be reused), are omitted from future "
            "AI extractions, and bump the Library version.",
            icon="warning",
        ):
            return
        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> Any:
            return retire_library_attribute(
                cat,
                attr.attr_id,
                who=who,
                why="Retired in GUI",
                data_dir=data_dir,
                location_file=loc,
            )

        def done(out: Any) -> None:
            if out is not None:
                retired_attr, updated_cat = out
                self.app.log(
                    f"Retired {retired_attr.attr_id} {retired_attr.name} (Library v{updated_cat.library_version}).",
                    style="note",
                )
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Retire {attr.attr_id}", fn, done)

    def _export_library(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Select or create a category first.")
            return
        suggested = default_category_export_path(self.app.paths, cat, "library")
        suggested.parent.mkdir(parents=True, exist_ok=True)
        out = filedialog.asksaveasfilename(
            parent=self,
            title="Export Library to Excel",
            initialdir=str(suggested.parent),
            initialfile=suggested.name,
            defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx")],
        )
        if not out:
            return
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> ExportResult:
            return export_library_sheet(
                cat,
                include_retired=True,
                out=Path(out),
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: ExportResult | None) -> None:
            if res is not None:
                self.app.log(f"Library exported: {res.path}", style="note")
                self.app.open_path(res.path)

        self.app.run_task("Export Library", fn, done)
