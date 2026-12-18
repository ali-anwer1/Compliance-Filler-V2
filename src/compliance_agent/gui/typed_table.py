"""Editable typed-requirements table shared by New project and Edit requirements.

# ported from legacy gui/typed_table.py
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Sequence

from compliance_agent.domain import TypedRequirementInput
from compliance_agent.gui import model
from compliance_agent.gui.model.new_project import LibraryChoice
from compliance_agent.gui.widgets import PANEL, EditRowDialog, Table, muted


class TypedTable(tk.Frame):
    """Editable grid of Library-backed requirements with live hints and double-click form."""

    def __init__(
        self,
        parent: tk.Misc,
        app: Any,
        on_change: Callable[[], None] | None = None,
        height: int = 7,
        wrap: int = 520,
    ) -> None:
        super().__init__(parent, bg=PANEL)
        self.app = app
        self.on_change = on_change
        self.choices: list[LibraryChoice] = []
        self.examples: dict[str, tuple[str, int]] = {}
        self.typed: list[dict[str, str]] = []
        self.next_id = 1

        acts = tk.Frame(self, bg=PANEL)
        acts.pack(fill="x", pady=(0, 4))
        self.add_btn = ttk.Button(acts, text="+ Add requirement", command=self.add_row)
        self.add_btn.pack(side="left")
        self.remove_btn = ttk.Button(acts, text="Remove selected", command=self.remove_rows)
        self.remove_btn.pack(side="left", padx=(6, 0))
        self.edit_btn = ttk.Button(acts, text="Edit…", command=lambda: self.edit_row(self.table.selected()))
        self.edit_btn.pack(side="left", padx=(6, 0))
        muted(acts, "Double-click a row for a form, or click a ✎ cell.").pack(side="left", padx=(12, 0))

        self.hint = muted(self, model.attribute_hint(None), wrap=wrap)
        self.hint.pack(side="bottom", anchor="w", pady=(4, 0))

        self.table = Table(
            self,
            [
                ("attr", "Attribute ✎", 260, "w"),
                ("rule", "Rule", 80, "w"),
                ("value", "Requirement ✎", 100, "w"),
                ("value2", "Up to (ranges only) ✎", 130, "w"),
                ("priority", "Priority ✎", 95, "w"),
            ],
            height=height,
            stretch="attr",
            selectmode="extended",
            on_edit=self._edited,
            editors={"attr": [], "value": None, "value2": None, "priority": list(model.TYPED_PRIORITIES)},
            filter_keys=("attr",),
            on_select=self._selected,
            on_edit_row=self.edit_row,
            header_tips={
                "attr": "The Library attribute – type a few letters to narrow the list.",
                "rule": "Filled in from the attribute: at least, at most, between, must cover, Yes / No, contains, free text.",
                "value": "The client's value for this rule (see the hint below).",
                "value2": "Only for ranges (between / must cover): the upper limit.",
                "priority": "Empty = the Library's default priority.",
            },
        )
        self.table.pack(fill="both", expand=True)

    def set_choices(
        self,
        choices: Sequence[LibraryChoice],
        examples: dict[str, tuple[str, int]] | None = None,
    ) -> None:
        self.choices = list(choices)
        self.examples = dict(examples or {})
        self.table.editors["attr"] = [c.label for c in self.choices]
        for r in self.typed:
            r["rule"] = model.typed_table_row(0, r, self.choices)["rule"]
        self._fill()

    def set_rows(self, rows: Sequence[dict[str, str]]) -> None:
        self.typed = [dict(r) for r in rows]
        self.next_id = max([int(r["id"]) for r in self.typed if str(r["id"]).isdigit()] + [0]) + 1
        self._fill()

    def service_rows(self) -> list[TypedRequirementInput]:
        return model.typed_rows_for_service(self.typed, self.choices)

    def enable(self, on: bool) -> None:
        state = "normal" if on else "disabled"
        for btn in (self.add_btn, self.remove_btn, self.edit_btn):
            btn.configure(state=state)

    def add_row(self) -> None:
        self.typed.append(
            {"id": str(self.next_id), "attr": "", "rule": "", "value": "", "value2": "", "priority": ""}
        )
        self.next_id += 1
        self._fill()
        self.table.select_ids([self.typed[-1]["id"]])
        last = self.table.rows[-1]
        self.table.after(150, lambda: self.table.begin_edit(last, "attr"))

    def remove_rows(self) -> None:
        gone = {r["id"] for r in self.table.selected_all()}
        if not gone:
            self.app.info("Select the rows to remove first.")
            return
        self.typed = [r for r in self.typed if r["id"] not in gone]
        self._fill()

    def _fill(self) -> None:
        self.table.set_rows([dict(r) for r in self.typed])
        self._changed()

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()

    def _edited(self, row: dict, key: str, value: str) -> None:
        r = next((x for x in self.typed if x["id"] == row["id"]), None)
        if r is None:
            return
        r[key] = value
        row[key] = value
        if key == "attr":
            r["rule"] = row["rule"] = model.typed_table_row(0, r, self.choices)["rule"]
            self.hint.configure(text=model.attribute_hint(self._choice(value), self.examples))
        self.table.update_row(row)
        self._changed()

    def edit_row(self, row: dict | None) -> None:
        if not row:
            self.app.info("Select a row first (or + Add requirement).")
            return
        c = self._choice(row.get("attr"))
        rng = bool(c) and c.check_type.upper() in model.RANGE_CHECKS
        fields = [
            {
                "key": "attr",
                "label": "Attribute",
                "value": row.get("attr", ""),
                "filter": True,
                "choices": [x.label for x in self.choices],
                "hint": "Type a few letters to narrow the list; only a name from the list is taken.",
            },
            {
                "key": "value",
                "label": "Requirement",
                "value": row.get("value", ""),
                "hint": "What the client asks for – see the rule and example above.",
            },
            {
                "key": "value2",
                "label": "Up to",
                "value": row.get("value2", ""),
                "readonly": not rng and not str(row.get("value2", "")).strip(),
                "hint": (
                    "The upper limit – only for between / must cover."
                    if rng
                    else "Not used for this attribute's rule – leave it empty."
                ),
            },
            {
                "key": "priority",
                "label": "Priority",
                "value": row.get("priority", ""),
                "choices": list(model.TYPED_PRIORITIES),
                "hint": "Empty = the Library's default.",
            },
        ]

        def ok(out: dict[str, str]) -> None:
            for key in ("attr", "value", "value2", "priority"):
                if key in out:
                    self._edited(row, key, out[key])

        EditRowDialog(self, "Requirement", model.attribute_hint(c, self.examples), fields, ok)

    def _choice(self, label: str | None) -> LibraryChoice | None:
        if not label:
            return None
        return next((c for c in self.choices if c.label == label), None)

    def _selected(self, row: dict | None) -> None:
        self.hint.configure(
            text=model.attribute_hint(self._choice(row["attr"]) if row else None, self.examples)
        )
