"""Projects (Start) screen and v1 workbook import dialog.

# ported from legacy gui/screens/start.py
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from compliance_agent.gui import model
from compliance_agent.gui.model.projects import LegacyImportInput
from compliance_agent.gui.widgets import (
    APP_NAME,
    BG,
    FAIL_FG,
    PANEL,
    Panel,
    Screen,
    Table,
    heading,
    modal,
    muted,
)
from compliance_agent.legacy.import_workbook import import_legacy_workbooks
from compliance_agent.services.categories import list_category_statuses
from compliance_agent.services.cleanup import delete_project, project_files
from compliance_agent.services.projects import list_projects, safe_name
from compliance_agent.ui import UserError


class ImportLegacyDialog(tk.Toplevel):
    """Modal dialog for selecting v1 Excel master and client-copy workbooks to import."""

    def __init__(
        self,
        parent: tk.Misc,
        on_import: Callable[[LegacyImportInput], None],
    ) -> None:
        super().__init__(parent)
        self.title("Import v1 workbooks")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)
        self.on_import = on_import
        self.copy_paths: list[str] = []

        heading(self, "Import v1 Excel workbooks").pack(anchor="w")
        muted(
            self,
            "Read a v1 category master workbook (and optional client copies) read-only into SQLite. "
            "You will see a full summary and confirm Yes/No before anything is written.",
            wrap=560,
        ).pack(anchor="w", pady=(4, 10))

        self.master_var = tk.StringVar()
        self.into_existing_var = tk.BooleanVar(value=False)
        self.slug_var = tk.StringVar()
        self.prefix_var = tk.StringVar()

        tk.Label(self, text="v1 Category Master (.xlsx)", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        mrow = tk.Frame(self, bg=PANEL)
        mrow.pack(fill="x", pady=(2, 10))
        mrow.columnconfigure(0, weight=1)
        ttk.Entry(mrow, textvariable=self.master_var, width=56).grid(row=0, column=0, sticky="we")
        ttk.Button(mrow, text="Browse…", command=self._pick_master).grid(row=0, column=1, padx=(8, 0))

        tk.Label(
            self,
            text="v1 Client Copy workbooks (.xlsx, optional)",
            bg=PANEL,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w")
        crow = tk.Frame(self, bg=PANEL)
        crow.pack(fill="both", expand=True, pady=(2, 8))
        crow.columnconfigure(0, weight=1)
        self.copies_box = tk.Listbox(crow, height=4, selectmode="extended")
        self.copies_box.grid(row=0, column=0, rowspan=3, sticky="nsew")
        ttk.Button(crow, text="Add client copies…", command=self._add_copies).grid(
            row=0, column=1, sticky="we", padx=(8, 0), pady=(0, 4)
        )
        ttk.Button(crow, text="Remove selected", command=self._remove_selected).grid(
            row=1, column=1, sticky="we", padx=(8, 0), pady=(0, 4)
        )
        ttk.Button(crow, text="Clear", command=self._clear_copies).grid(
            row=2, column=1, sticky="we", padx=(8, 0)
        )

        ttk.Checkbutton(
            self,
            text="Add client copies into an existing category (--into-existing)",
            variable=self.into_existing_var,
            command=self._toggle_existing,
        ).pack(anchor="w", pady=(4, 6))

        opt = tk.Frame(self, bg=PANEL)
        opt.pack(fill="x", pady=(0, 10))
        tk.Label(opt, text="Slug override (optional)", bg=PANEL).grid(row=0, column=0, sticky="w")
        self.slug_entry = ttk.Entry(opt, textvariable=self.slug_var, width=22)
        self.slug_entry.grid(row=0, column=1, sticky="w", padx=(6, 16))
        tk.Label(opt, text="ID prefix (optional)", bg=PANEL).grid(row=0, column=2, sticky="w")
        self.prefix_entry = ttk.Entry(opt, textvariable=self.prefix_var, width=10)
        self.prefix_entry.grid(row=0, column=3, sticky="w", padx=(6, 0))

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(6, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="Import…", command=self._submit).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self.destroy())
        modal(self)

    def _pick_master(self) -> None:
        picked = filedialog.askopenfilename(
            parent=self,
            title="Choose v1 Category Master Workbook",
            filetypes=[("Excel workbooks", "*.xlsx")],
        )
        if picked:
            self.master_var.set(picked)

    def _add_copies(self) -> None:
        picked = filedialog.askopenfilenames(
            parent=self,
            title="Choose v1 Client Copy Workbooks",
            filetypes=[("Excel workbooks", "*.xlsx")],
        )
        if not picked:
            return
        existing = {Path(p).resolve() for p in self.copy_paths}
        for raw in picked:
            p = Path(raw)
            if p.resolve() not in existing:
                self.copy_paths.append(str(p))
                self.copies_box.insert("end", str(p))
                existing.add(p.resolve())

    def _remove_selected(self) -> None:
        indices = list(self.copies_box.curselection())
        for idx in reversed(indices):
            self.copies_box.delete(idx)
            del self.copy_paths[idx]

    def _clear_copies(self) -> None:
        self.copies_box.delete(0, "end")
        self.copy_paths.clear()

    def _toggle_existing(self) -> None:
        state = "disabled" if self.into_existing_var.get() else "normal"
        self.slug_entry.configure(state=state)
        self.prefix_entry.configure(state=state)

    def _submit(self) -> None:
        try:
            validated = model.validate_legacy_import_inputs(
                self.master_var.get(),
                self.copy_paths,
                slug=self.slug_var.get(),
                prefix=self.prefix_var.get(),
                into_existing=self.into_existing_var.get(),
            )
        except UserError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.destroy()
        self.on_import(validated)


class StartScreen(Screen):
    """Home page: start/import projects, browse categories, open/export/delete projects."""

    title = "Projects"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.projects: list[dict] = []
        self.columnconfigure(0, weight=1, uniform="top")
        self.columnconfigure(1, weight=1, uniform="top")
        self.rowconfigure(2, weight=1)

        heading(self, "Welcome", 16, bg=BG).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))

        # ---- start or import
        new_panel = Panel(self)
        new_panel.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(0, 16))
        heading(new_panel, "Start a new compliance project").pack(anchor="w")
        muted(
            new_panel,
            "One project = one client request: its requirements, the products you compare, and the result.",
            wrap=430,
        ).pack(anchor="w", pady=(6, 10))
        row = tk.Frame(new_panel, bg=PANEL)
        row.pack(anchor="w")
        ttk.Button(row, text="New project…", command=self.app.new_project).pack(side="left")
        ttk.Button(row, text="Import v1 workbooks…", command=self.open_import_legacy).pack(
            side="left", padx=(8, 0)
        )
        muted(
            new_panel,
            "From a client PDF (redacted locally first), a catalogue product, or typed requirements, or import v1 Excel workbooks.",
            wrap=430,
        ).pack(anchor="w", pady=(8, 0))

        # ---- categories
        cats_panel = Panel(self)
        cats_panel.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(0, 16))
        heading(cats_panel, "Product categories").pack(anchor="w", pady=(0, 6))
        self.cat_table = Table(
            cats_panel,
            [
                ("category", "Category", 120, "w"),
                ("library", "Library", 130, "w"),
                ("products", "Products", 65, "e"),
                ("to_review", "To review", 75, "e"),
                ("projects", "Projects", 65, "e"),
            ],
            height=3,
            on_open=self.open_category_library,
            tags={model.FAIL: FAIL_FG},
        )
        self.cat_table.pack(fill="x")
        cbtns = tk.Frame(cats_panel, bg=PANEL)
        cbtns.pack(anchor="w", pady=(8, 0))
        ttk.Button(
            cbtns,
            text="Open Library",
            command=lambda: self.open_category_library(self.cat_table.selected()),
        ).pack(side="left")
        ttk.Button(
            cbtns,
            text="New category…",
            command=lambda: self.app.show("new_category"),
        ).pack(side="left", padx=(8, 0))

        # ---- previous projects
        prev = Panel(self)
        prev.grid(row=2, column=0, columnspan=2, sticky="nsew")
        top = tk.Frame(prev, bg=PANEL)
        top.pack(fill="x", pady=(0, 8))
        heading(top, "Open a previous project").pack(side="left")
        self.search = tk.StringVar()
        self.search.trace_add("write", lambda *_a: self.show_projects())
        ttk.Entry(top, textvariable=self.search, width=34).pack(side="right")
        muted(top, "Search  ").pack(side="right")

        pbtns = tk.Frame(prev, bg=PANEL)
        pbtns.pack(side="bottom", fill="x", pady=(8, 0))
        self.empty_note = muted(prev, "")
        self.empty_note.pack(side="bottom", anchor="w", pady=(4, 0))

        self.proj_table = Table(
            prev,
            [
                ("name", "Project", 260, "w"),
                ("source_label", "Source", 70, "center"),
                ("category", "Category", 110, "w"),
                ("last_change", "Last change", 135, "w"),
                ("stage", "Where it stands", 280, "w"),
            ],
            height=4,
            sort_by={"last_change": "updated_at"},
            on_open=self.open_project,
            tags={model.WARN: "#7a4300", model.GOOD: "#1d6431", model.FAIL: FAIL_FG},
        )
        self.proj_table.pack(fill="both", expand=True)

        ttk.Button(
            pbtns,
            text="Open",
            command=lambda: self.open_project(self.proj_table.selected()),
        ).pack(side="left")
        ttk.Button(pbtns, text="Open exports folder", command=self.open_exports_folder).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(
            pbtns,
            text="Export redacted PDF…",
            command=lambda: self.app.export_redacted(self._need(self.proj_table.selected())),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(pbtns, text="Refresh", command=self.refresh).pack(side="left", padx=(24, 0))
        ttk.Button(pbtns, text="Delete…", command=self.delete_project).pack(side="right")

    # ---- data
    def refresh(self) -> None:
        data_dir, loc = self.app.paths.root, self.app.location_file

        def load(_ui: Any) -> tuple[list[Any], list[Any]]:
            return (
                list_category_statuses(data_dir=data_dir, location_file=loc),
                list_projects(data_dir=data_dir, location_file=loc),
            )

        self.empty_note.configure(text="Reading database…")
        self.app.read(load, self._loaded)

    def _loaded(self, value: tuple[list[Any], list[Any]]) -> None:
        sts, projs = value
        cat_rows = [model.category_row(s) for s in sts]
        self.cat_table.set_rows(
            cat_rows,
            row_tag=lambda r: model.FAIL if r["library_kind"] == model.FAIL else None,
        )
        self.projects = [model.project_row(p) for p in projs]
        self.show_projects()
        if cat_rows and not self.cat_table.selected():
            self.cat_table.tree.selection_set(str(cat_rows[0]["id"]))

    def show_projects(self) -> None:
        rows = model.filter_rows(self.projects, self.search.get())
        self.proj_table.set_rows(
            rows,
            row_tag=lambda r: r["stage_kind"] if r["stage_kind"] != model.PLAIN else None,
        )
        if not self.projects:
            self.empty_note.configure(
                text="No projects yet. Create one with New project… or Import v1 workbooks…."
            )
        elif not rows:
            self.empty_note.configure(text=f"No project matches “{self.search.get()}”.")
        else:
            self.empty_note.configure(
                text=f"{len(rows)} of {len(self.projects)} project(s). Double-click or Open to make one the current project."
            )

    # ---- actions
    def _need(self, row: dict | None, what: str = "a project") -> dict | None:
        return self.need(row, f"Select {what} in the table first.")

    def open_category_library(self, row: dict | None) -> None:
        if not self._need(row, "a category"):
            return
        assert row is not None
        if self.app.select_category(row["slug"]):
            self.app.show("library")

    def open_project(self, row: dict | None) -> None:
        if self._need(row):
            assert row is not None
            self.app.set_project(row)

    def open_exports_folder(self) -> None:
        row = self._need(self.proj_table.selected())
        if not row:
            return
        exp_dir = self.app.paths.project_exports(row["category_slug"], safe_name(row["name"]))
        if exp_dir.is_dir():
            self.app.open_path(exp_dir)
        else:
            self.app.info(
                f"No exports saved yet for {row['name']}.\n\n"
                f"Exports will be written to:\n{exp_dir}"
            )

    def delete_project(self) -> None:
        row = self._need(self.proj_table.selected())
        if not row:
            return
        files = project_files(self.app.paths, row["category_slug"], row["_project"])
        if not self.ask(
            model.delete_project_question(row, files, self.app.paths.root, self.app.paths.bin),
            icon="warning",
        ):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        slug, name, pid = row["category_slug"], row["name"], row["project_id"]

        def fn(_ui: Any) -> Any:
            return delete_project(slug, name, data_dir=data_dir, location_file=loc)

        def done(res: Any) -> None:
            if self.app.project and self.app.project.get("project_id") == pid:
                self.app.clear_project()
            if res.bin_dir:
                self.app.log(f"{name}: {len(res.moved_files)} item(s) moved to {res.bin_dir}", style="note")
            self.refresh()

        self.app.run_task(f"Delete project {name}", fn, done)

    def open_import_legacy(self) -> None:
        ImportLegacyDialog(self, self._run_legacy_import)

    def _run_legacy_import(self, spec: LegacyImportInput) -> None:
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> Any:
            return import_legacy_workbooks(
                spec.master_path,
                spec.client_copies,
                slug=spec.slug,
                prefix=spec.prefix,
                into_existing=spec.into_existing,
                assume_yes=False,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: Any) -> None:
            if res and res.committed:
                self.app.refresh_categories(select_slug=res.category_slug)
                self.app.log(
                    f"Imported {res.category_slug}: {res.attributes_imported} attributes, "
                    f"{res.products_imported} products, {res.projects_imported} project(s).",
                    style="note",
                )
            self.refresh()

        self.app.run_task("Import v1 workbooks", fn, done)
