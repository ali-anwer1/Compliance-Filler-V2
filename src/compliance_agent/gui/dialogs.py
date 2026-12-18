"""Modal dialogs for API key management (Windows Credential Manager).

# ported from legacy gui/dialogs.py
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Sequence

from compliance_agent.domain import (
    ALLOWED_OVERRIDES,
    CHECK_TYPES,
    LIBRARY_PRIORITIES,
    Attribute,
    Override,
    RankCellResult,
    ScoringSettings,
)
from compliance_agent.gui import model
from compliance_agent.gui.widgets import APP_NAME, CHANGED_BG, FAIL_FG, PANEL, Table, heading, modal, muted
from compliance_agent.scoring.rules import DEFAULT_SCORES, DEFAULT_WEIGHTS
from compliance_agent.llm import credentials


class ApiKeyDialog(tk.Toplevel):
    """Settings -> Set API key...: store or remove OpenAI keys in Windows Credential Manager."""

    def __init__(self, app: Any, parent: tk.Misc | None = None) -> None:
        super().__init__(parent or app)
        self.app = app
        self.title("Set API key")
        self.transient(parent or app)
        self.configure(bg=PANEL, padx=16, pady=14)
        self.keys = model.cloud_keys(app.settings)

        heading(self, "OpenAI API key").pack(anchor="w")
        muted(
            self,
            "Paste the key from platform.openai.com -> API keys. It is kept in Windows Credential Manager, "
            "encrypted with your Windows login – not in your data folder, logs, or settings.toml – and "
            "is used from the next run on. Tip: give the key a monthly spending limit and access to one project only.",
            wrap=520,
        ).pack(anchor="w", pady=(4, 10))

        self.name = tk.StringVar(value=next(iter(self.keys), "OPENAI_API_KEY"))
        if len(self.keys) > 1:
            row = tk.Frame(self, bg=PANEL)
            row.pack(fill="x", pady=(0, 6))
            tk.Label(row, text="For", bg=PANEL).pack(side="left")
            box = ttk.Combobox(
                row,
                textvariable=self.name,
                values=list(self.keys),
                state="readonly",
                width=28,
            )
            box.pack(side="left", padx=6)
            box.bind("<<ComboboxSelected>>", lambda _e: self._show_status())

        self.status = muted(self, "", wrap=520)
        self.status.pack(anchor="w", pady=(0, 8))

        self.key = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.key, show="•", width=60)
        self.entry.pack(fill="x")

        self.reveal = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            self,
            text="Show the key",
            variable=self.reveal,
            command=lambda: self.entry.configure(show="" if self.reveal.get() else "•"),
        ).pack(anchor="w", pady=4)

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Close", command=self.destroy).pack(side="right")
        self.remove_btn = ttk.Button(btns, text="Remove saved key", command=self.remove)
        self.remove_btn.pack(side="right", padx=(0, 8))
        self.save_btn = ttk.Button(btns, text="Save and check", command=self.save)
        self.save_btn.pack(side="right", padx=(0, 8))

        if not credentials.available():
            self.entry.configure(state="disabled")
            self.save_btn.configure(state="disabled")
            self.remove_btn.configure(state="disabled")

        self.bind("<Return>", lambda _e: self.save())
        self.bind("<Escape>", lambda _e: self.destroy())
        self._show_status()
        self.entry.focus_set()
        modal(self)

    def _show_status(self) -> None:
        text = model.key_status(self.name.get())
        if not credentials.available():
            text += "\nSaving a key here needs Windows."
        self.status.configure(text=text)

    def save(self) -> None:
        name = self.name.get()
        try:
            credentials.save(name, self.key.get())
        except credentials.CredentialError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.key.set("")
        self._show_status()
        self.app.log(
            f"API key saved for {name} (Windows Credential Manager) – checking it with OpenAI …",
            style="note",
        )
        self.app.check_api_key(self.keys.get(name))

    def remove(self) -> None:
        name = self.name.get()
        if not credentials.get(name):
            messagebox.showinfo(APP_NAME, "No key is saved here.", parent=self)
            return
        if not messagebox.askyesno(
            APP_NAME,
            f"Remove the saved key for {name}? Runs then use the environment variable, if it is set.",
            parent=self,
        ):
            return
        try:
            credentials.remove(name)
        except credentials.CredentialError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.app.log(f"Saved API key for {name} removed.", style="note")
        self._show_status()


class FixDialog(tk.Toplevel):
    """Library tab -> Edit fix...: form showing current vs suggested/edited attribute fields."""

    def __init__(self, parent: tk.Misc, row: dict[str, Any], fix: str | None) -> None:
        super().__init__(parent)
        self.row = row
        self.result: str | None = None
        self.title(f"Fix for {row['id']} {row['attribute']}")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)

        heading(self, f"{row['id']}  {row['attribute']}").pack(anchor="w")
        if row.get("flags"):
            muted(self, "Flagged: " + " | ".join(row["flags"]), wrap=640).pack(anchor="w", pady=(2, 0))
        muted(self, model.FIX_EXAMPLE, wrap=640).pack(anchor="w", pady=(6, 10))

        values, suggested, problems = model.fix_fields(row, fix)
        current = model.fix_current(row)
        grid = tk.Frame(self, bg=PANEL)
        grid.pack(fill="x")
        for col_idx, text in enumerate(("Field", "Now", "New value")):
            tk.Label(grid, text=text, bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
                row=0, column=col_idx, sticky="w", padx=(0, 10)
            )

        self.vars: dict[str, tk.StringVar] = {}
        for idx, (key, label) in enumerate(model.FIX_FIELDS, start=1):
            tk.Label(grid, text=label, bg=PANEL).grid(row=idx, column=0, sticky="w", padx=(0, 10), pady=2)
            now = current.get(key) or "(empty)"
            tk.Label(grid, text=model.one_line(now, 40), bg=PANEL, fg="#5c5c5c").grid(
                row=idx, column=1, sticky="w", padx=(0, 10)
            )
            var = tk.StringVar(value=values.get(key, ""))
            w: tk.Misc
            if key in ("check_type", "default_priority"):
                choices = list(CHECK_TYPES if key == "check_type" else LIBRARY_PRIORITIES)
                if var.get() and var.get() not in choices:
                    choices.append(var.get())
                w = ttk.Combobox(grid, textvariable=var, values=choices, state="readonly", width=20)
            else:
                wide = key in ("look_for", "keywords", "exclude", "mapping")
                w = ttk.Entry(grid, textvariable=var, width=60 if wide else 30)
            w.grid(row=idx, column=2, sticky="we", pady=2)
            if key in suggested:
                tk.Label(grid, text="suggested", bg=CHANGED_BG, padx=4).grid(
                    row=idx, column=3, sticky="w", padx=(6, 0)
                )
            self.vars[key] = var
        grid.columnconfigure(2, weight=1)

        if problems:
            muted(
                self,
                "The previous fix had lines the form couldn't read (left out): " + "; ".join(problems),
                wrap=640,
            ).pack(anchor="w", pady=(8, 0))

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(12, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="OK", command=self._ok).pack(side="right", padx=(0, 8))
        ttk.Button(btns, text="Undo all changes", command=self._reset).pack(side="left")
        self.bind("<Escape>", lambda _e: self.destroy())
        modal(self)

    def _reset(self) -> None:
        for key, val in model.fix_current(self.row).items():
            self.vars[key].set(val)

    def _ok(self) -> None:
        self.result = model.fix_text_from_values(self.row, {k: v.get() for k, v in self.vars.items()})
        self.destroy()


class LibraryAttributeDialog(tk.Toplevel):
    """Modal dialog to add a new Library attribute or edit an existing one in SQLite."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        prefix: str,
        sections: Sequence[str],
        existing_ids: Sequence[str],
        attr: Attribute | None = None,
    ) -> None:
        super().__init__(parent)
        self.is_new = attr is None
        self.existing_ids = list(existing_ids)
        self.result: dict[str, str] | None = None
        self.title("Add Library attribute" if self.is_new else f"Edit {attr.attr_id} {attr.name}")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)

        heading(self, "Add attribute to Library" if self.is_new else f"Edit {attr.attr_id}").pack(anchor="w")
        if self.is_new:
            muted(
                self,
                "Adding an attribute increments the Library version and requires marking the Library reviewed again.",
                wrap=600,
            ).pack(anchor="w", pady=(4, 10))
        else:
            muted(
                self,
                "Changing Attribute name, Unit, Check, or What to look for bumps the Library version (review gate D22). "
                "Changing Keywords, Exclude, or Mapping leaves the reviewed status intact.",
                wrap=600,
            ).pack(anchor="w", pady=(4, 10))

        default_section = (attr.section if attr is not None else (sections[0] if sections else "A General"))
        default_id = (
            attr.attr_id
            if attr is not None
            else model.next_attribute_id(prefix, default_section, existing_ids)
        )

        self.vars: dict[str, tk.StringVar] = {
            "attr_id": tk.StringVar(value=default_id),
            "section": tk.StringVar(value=default_section),
            "name": tk.StringVar(value=attr.name if attr is not None else ""),
            "unit": tk.StringVar(value=attr.unit if attr is not None else ""),
            "check_type": tk.StringVar(value=attr.check_type if attr is not None else "MIN"),
            "default_priority": tk.StringVar(value=attr.default_priority if attr is not None else "Important"),
            "look_for": tk.StringVar(value=attr.look_for if attr is not None else ""),
            "keywords": tk.StringVar(value=attr.keywords if attr is not None else ""),
            "exclude": tk.StringVar(value=attr.exclude if attr is not None else ""),
            "mapping": tk.StringVar(value=attr.mapping if attr is not None else ""),
        }

        grid = tk.Frame(self, bg=PANEL)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)

        fields_spec: list[tuple[str, str, dict[str, Any]]] = [
            ("attr_id", "Attribute ID", {"readonly": not self.is_new}),
            ("section", "Section", {"choices": list(sections), "editable": True}),
            ("name", "Attribute name", {}),
            ("unit", "Unit", {}),
            ("check_type", "Check type", {"choices": list(CHECK_TYPES)}),
            ("default_priority", "Default priority", {"choices": list(LIBRARY_PRIORITIES)}),
            ("look_for", "What to look for", {}),
            ("keywords", "Keywords (;)", {}),
            ("exclude", "Exclude (;)", {}),
            ("mapping", "Mapping (term=num;)", {}),
        ]
        first_focus: tk.Misc | None = None
        for idx, (key, label, opts) in enumerate(fields_spec):
            tk.Label(grid, text=label, bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
                row=idx, column=0, sticky="w", padx=(0, 10), pady=3
            )
            var = self.vars[key]
            if opts.get("readonly"):
                w: tk.Misc = tk.Label(grid, textvariable=var, bg=PANEL, fg="#5c5c5c", anchor="w")
            elif opts.get("choices") is not None:
                choices = list(opts["choices"])
                if var.get() and var.get() not in choices:
                    choices.append(var.get())
                state = "normal" if opts.get("editable") else "readonly"
                w = ttk.Combobox(grid, textvariable=var, values=choices, state=state, width=56)
            else:
                w = ttk.Entry(grid, textvariable=var, width=58)
            w.grid(row=idx, column=1, sticky="we", pady=3)
            if first_focus is None and not opts.get("readonly"):
                first_focus = w

        self.err_label = tk.Label(self, text="", bg=PANEL, fg=FAIL_FG, anchor="w", justify="left", wraplength=600)
        self.err_label.pack(fill="x", pady=(8, 0))

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="Save", command=self._save).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self.destroy())
        if first_focus is not None:
            first_focus.focus_set()
        modal(self)

    def _save(self) -> None:
        raw = {k: v.get().strip() for k, v in self.vars.items()}
        problems = model.validate_attribute_form(
            raw,
            is_new=self.is_new,
            existing_ids=self.existing_ids,
        )
        if problems:
            self.err_label.configure(text="\n".join(problems))
            return
        raw["attr_id"] = raw["attr_id"].upper()
        raw["check_type"] = raw["check_type"].upper()
        raw["default_priority"] = raw["default_priority"].capitalize()
        self.result = raw
        self.destroy()


CLEAR_OVERRIDE = "(clear override)"


class OverridesDialog(tk.Toplevel):
    """Rank screen -> per-product reviewer override editor (callbacks persist to SQLite)."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        product_model: str,
        cells: Sequence[RankCellResult],
        overrides: Sequence[Override],
        on_save: Callable[[RankCellResult, str, str], Override],
        on_clear: Callable[[RankCellResult], bool],
    ) -> None:
        super().__init__(parent)
        self.product_model = product_model
        self.cells = list(cells)
        self.overrides_by_key: dict[str, Override] = {ov.target_key: ov for ov in overrides}
        self.on_save = on_save
        self.on_clear = on_clear
        self.changed = False

        self.title(f"Overrides – {product_model}")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)

        heading(self, f"Reviewer overrides – {product_model}").pack(anchor="w")
        muted(
            self,
            "Select a requirement row below to override its deterministic outcome (e.g. EQUIVALENT or CLARIFY) "
            "or clear an existing override. Internal reviewer notes appear in the internal compliance workbook "
            "only and never appear in the client report.",
            wrap=760,
        ).pack(anchor="w", pady=(4, 10))

        self.table = Table(
            self,
            [
                ("attr", "Requirement", 210, "w"),
                ("priority", "Priority", 85, "w"),
                ("req", "Target", 120, "w"),
                ("spec", "Product spec", 120, "w"),
                ("outcome", "Outcome", 95, "w"),
                ("override", "Override", 110, "w"),
                ("note", "Internal note", 180, "w"),
            ],
            height=10,
            stretch="note",
            on_select=self._selected,
        )
        self.table.pack(fill="both", expand=True)

        editor = tk.Frame(self, bg=PANEL)
        editor.pack(fill="x", pady=(10, 0))
        editor.columnconfigure(1, weight=1)

        self.sel_label = muted(editor, "Select a row above to set or clear an override.", wrap=740)
        self.sel_label.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        tk.Label(editor, text="Override outcome", bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=3
        )
        self.result_var = tk.StringVar(value=ALLOWED_OVERRIDES[2])
        self.result_box = ttk.Combobox(
            editor,
            textvariable=self.result_var,
            values=[CLEAR_OVERRIDE, *ALLOWED_OVERRIDES],
            state="readonly",
            width=24,
        )
        self.result_box.grid(row=1, column=1, sticky="w", pady=3)

        tk.Label(editor, text="Internal note", bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=3
        )
        self.note_var = tk.StringVar()
        self.note_entry = ttk.Entry(editor, textvariable=self.note_var, width=64)
        self.note_entry.grid(row=2, column=1, columnspan=2, sticky="we", pady=3)

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(12, 0))
        self.status_label = muted(btns, "", wrap=420)
        self.status_label.pack(side="left", fill="x", expand=True)
        ttk.Button(btns, text="Close", command=self.destroy).pack(side="right")
        self.clear_btn = ttk.Button(btns, text="Clear override", command=self._clear, state="disabled")
        self.clear_btn.pack(side="right", padx=(0, 8))
        self.save_btn = ttk.Button(btns, text="Save override", command=self._save, state="disabled")
        self.save_btn.pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self.destroy())
        self._reload_rows()
        if self.table.rows:
            self.table.select_ids([self.table.rows[0]["id"]])
            self._selected(self.table.rows[0])
        modal(self)

    def _reload_rows(self, select_key: str | None = None) -> None:
        rows = model.override_cell_rows(self.cells, list(self.overrides_by_key.values()))
        self.table.set_rows(rows, row_tag=lambda r: model.CHANGED if r.get("override") else None)
        if select_key:
            self.table.select_ids([select_key])

    def _selected(self, row: dict[str, Any] | None) -> None:
        if not row:
            self.sel_label.configure(text="Select a row above to set or clear an override.")
            self.save_btn.configure(state="disabled")
            self.clear_btn.configure(state="disabled")
            return
        cell: RankCellResult = row["_cell"]
        ov: Override | None = self.overrides_by_key.get(cell.target_key)
        self.sel_label.configure(
            text=f"{cell.display_id} {cell.attr_name}: {cell.reason}"
        )
        self.result_var.set(ov.result if ov is not None else "EQUIVALENT")
        self.note_var.set(ov.note if ov is not None else "")
        self.save_btn.configure(state="normal")
        self.clear_btn.configure(state="normal" if ov is not None else "disabled")

    def _save(self) -> None:
        row = self.table.selected()
        if not row:
            return
        cell: RankCellResult = row["_cell"]
        chosen = self.result_var.get().strip()
        if chosen == CLEAR_OVERRIDE:
            self._clear()
            return
        problems = model.validate_override_input(chosen, self.note_var.get())
        if problems:
            messagebox.showwarning(APP_NAME, "\n".join(problems), parent=self)
            return
        try:
            saved_ov = self.on_save(cell, chosen.upper(), self.note_var.get().strip())
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.overrides_by_key[cell.target_key] = saved_ov
        self.changed = True
        self.status_label.configure(text=f"Saved override for {cell.display_id} -> {saved_ov.result} (rank again to update scores).")
        self._reload_rows(select_key=cell.target_key)
        picked = self.table.selected()
        self._selected(picked)

    def _clear(self) -> None:
        row = self.table.selected()
        if not row:
            return
        cell: RankCellResult = row["_cell"]
        try:
            removed = self.on_clear(cell)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.overrides_by_key.pop(cell.target_key, None)
        if removed:
            self.changed = True
            self.status_label.configure(text=f"Cleared override for {cell.display_id} (rank again to update scores).")
        else:
            self.status_label.configure(text=f"No saved override on {cell.display_id}.")
        self._reload_rows(select_key=cell.target_key)
        picked = self.table.selected()
        self._selected(picked)


class ScoringDialog(tk.Toplevel):
    """Modal project scoring outcome points and priority weights dialog."""

    def __init__(self, parent: tk.Misc, current: ScoringSettings, project_name: str) -> None:
        super().__init__(parent)
        self.current = current
        self.result: dict[str, float] | None = None
        self.title(f"Scoring weights – {project_name}")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)

        heading(self, f"Scoring weights – {project_name}").pack(anchor="w")
        muted(
            self,
            "Points per requirement outcome (0.0 to 1.0) and weights per requirement priority (>= 0.0). "
            "Changes apply to this project; rank again afterwards so scores reflect them.",
            wrap=520,
        ).pack(anchor="w", pady=(4, 10))

        grid = tk.Frame(self, bg=PANEL)
        grid.pack(fill="x")

        tk.Label(grid, text="Outcome points (0–1)", bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )
        tk.Label(grid, text="Priority weights (>= 0)", bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
            row=0, column=2, columnspan=2, sticky="w", padx=(24, 0), pady=(0, 4)
        )

        self.score_vars: dict[str, tk.StringVar] = {}
        for idx, key in enumerate(model.SCORING_SCORE_KEYS, start=1):
            tk.Label(grid, text=key, bg=PANEL).grid(row=idx, column=0, sticky="w", pady=2)
            var = tk.StringVar(value=f"{float(current.scores.get(key, DEFAULT_SCORES[key])):g}")
            self.score_vars[key] = var
            ttk.Entry(grid, textvariable=var, width=10).grid(row=idx, column=1, sticky="w", padx=(8, 0), pady=2)

        self.weight_vars: dict[str, tk.StringVar] = {}
        for idx, key in enumerate(model.SCORING_WEIGHT_KEYS, start=1):
            tk.Label(grid, text=key, bg=PANEL).grid(row=idx, column=2, sticky="w", padx=(24, 0), pady=2)
            var = tk.StringVar(value=f"{float(current.weights.get(key, DEFAULT_WEIGHTS[key])):g}")
            self.weight_vars[key] = var
            ttk.Entry(grid, textvariable=var, width=10).grid(row=idx, column=3, sticky="w", padx=(8, 0), pady=2)

        self.err_label = tk.Label(self, text="", bg=PANEL, fg=FAIL_FG, anchor="w", justify="left", wraplength=520)
        self.err_label.pack(fill="x", pady=(8, 0))

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Reset to defaults", command=self._reset).pack(side="left")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="Save", command=self._save).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self.destroy())
        modal(self)

    def _reset(self) -> None:
        for key, var in self.score_vars.items():
            var.set(f"{DEFAULT_SCORES[key]:g}")
        for key, var in self.weight_vars.items():
            var.set(f"{DEFAULT_WEIGHTS[key]:g}")
        self.err_label.configure(text="")

    def _save(self) -> None:
        parsed, problems = model.validate_scoring_inputs(
            {k: v.get() for k, v in self.score_vars.items()},
            {k: v.get() for k, v in self.weight_vars.items()},
        )
        if problems:
            self.err_label.configure(text="\n".join(problems))
            return
        self.result = parsed
        self.destroy()


class ClientExportGateDialog(tk.Toplevel):
    """Modal B-14 / pending-target / stale-snapshot prompt before exporting a client report."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        explanation: str,
        has_open_checks: bool,
        can_recheck: bool,
        has_pending_target: bool = False,
        has_unreviewed_specs: bool = False,
        has_no_data: bool = False,
    ) -> None:
        super().__init__(parent)
        self.action: str | None = None
        self.title(f"{APP_NAME} – Before exporting client report")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)
        self.resizable(False, False)

        if has_open_checks:
            title_text = "Open CHECK requirements need confirmation"
        elif has_pending_target:
            title_text = "Requested product has unreviewed spec rows"
        elif has_unreviewed_specs:
            title_text = "Listed product(s) have unreviewed spec rows"
        elif has_no_data:
            title_text = "Listed product(s) have no stated spec data"
        else:
            title_text = "Ranking snapshot is out of date"
        heading(self, title_text).pack(anchor="w")
        muted(self, explanation, wrap=560).pack(anchor="w", pady=(6, 12))

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(
            btns,
            text="Export anyway",
            command=lambda: self._pick("export_anyway"),
        ).pack(side="right", padx=(0, 8))
        if has_open_checks:
            recheck_btn = ttk.Button(
                btns,
                text="Re-run AI on CHECK rows",
                command=lambda: self._pick("recheck"),
                state="normal" if can_recheck else "disabled",
            )
            recheck_btn.pack(side="right", padx=(0, 8))
            ttk.Button(
                btns,
                text="Open Review",
                command=lambda: self._pick("review"),
            ).pack(side="right", padx=(0, 8))
        elif has_pending_target:
            ttk.Button(
                btns,
                text="Open Review",
                command=lambda: self._pick("review_target"),
            ).pack(side="right", padx=(0, 8))
        elif has_unreviewed_specs:
            ttk.Button(
                btns,
                text="Open Review",
                command=lambda: self._pick("review_specs"),
            ).pack(side="right", padx=(0, 8))
        else:
            ttk.Button(
                btns,
                text="Rank again now",
                command=lambda: self._pick("rank_again"),
            ).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self.destroy())
        modal(self)

    def _pick(self, action: str) -> None:
        self.action = action
        self.destroy()

