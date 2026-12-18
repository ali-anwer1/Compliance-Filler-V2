"""Products screen: choose products to compare (filters, ticks), add/import datasheets, export catalogue.

# ported from legacy gui/screens/products.py
Reads and writes strictly through ``compliance_agent.services.*`` (no SQLite/db imports).
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from compliance_agent.gui import model
from compliance_agent.gui.widgets import BG, FAIL_FG, MUTED, PANEL, Panel, Screen, ScrollPage, Table, heading, muted, px
from compliance_agent.services.cleanup import delete_products, product_files
from compliance_agent.services.export import (
    ExportResult,
    default_category_export_path,
    export_catalogue_sheet,
)
from compliance_agent.services.import_specs import ImportSpecsResult, find_datasheet, import_specs
from compliance_agent.services.models import runs_cost_summary
from compliance_agent.services.projects import get_project_ticks, save_project_ticks
from compliance_agent.services.review import (
    CategoryCatalogue,
    DatasheetFilesInfo,
    add_datasheets,
    list_datasheet_files,
    list_products_with_specs,
    set_product_status,
)
from compliance_agent.ui import UserError

WARN_FG = "#7a4300"


class ProductsScreen(Screen):
    """Step 2 screen: filter products, tick Compare boxes, manage and import datasheets."""

    title = "Products"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.catalogue: CategoryCatalogue | None = None
        self.files_info: DatasheetFilesInfo | None = None
        self.rows: list[dict[str, Any]] = []
        self.brand_vars: dict[str, tk.BooleanVar] = {}
        self.attr_by_label: dict[str, str] = {}
        self._load_token = 0

        # ---- header
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(0, 12))
        heading(top, "Products to compare", 16, bg=BG).pack(side="left")
        self.import_btn = ttk.Button(top, text="Import new datasheets (0)", command=self.import_new)
        self.import_btn.pack(side="right")
        ttk.Button(top, text="Add datasheets…", command=self.add_datasheets).pack(side="right", padx=(0, 8))
        ttk.Button(top, text="Open datasheets folder", command=self.open_folder).pack(side="right", padx=(0, 8))
        ttk.Button(top, text="Export catalogue…", command=self.export_catalogue).pack(side="right", padx=(0, 8))

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)

        # ---- filters & import options (left)
        filter_card = Panel(body, width=px(270))
        filter_card.pack(side="left", fill="y", padx=(0, 16))
        filter_card.pack_propagate(False)
        scroll = ScrollPage(filter_card, bg=PANEL)
        scroll.pack(fill="both", expand=True)
        f = scroll.body

        heading(f, "Filters").pack(anchor="w", pady=(0, 8))
        tk.Label(f, text="Search model", bg=PANEL).pack(anchor="w")
        self.search = tk.StringVar()
        ttk.Entry(f, textvariable=self.search).pack(fill="x", pady=(2, 10))

        tk.Label(f, text="Brand", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.brand_box = tk.Frame(f, bg=PANEL)
        self.brand_box.pack(fill="x", pady=(2, 10))

        tk.Label(f, text="By attribute (from the Library)", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.attr = tk.StringVar(value=model.NO_ATTRIBUTE)
        self.attr_box = ttk.Combobox(
            f,
            textvariable=self.attr,
            state="readonly",
            values=[model.NO_ATTRIBUTE],
        )
        self.attr_box.pack(fill="x", pady=(2, 4))

        op_row = tk.Frame(f, bg=PANEL)
        op_row.pack(fill="x")
        self.op = tk.StringVar(value=model.OPS[0])
        ttk.Combobox(
            op_row,
            textvariable=self.op,
            values=list(model.OPS),
            state="readonly",
            width=9,
        ).pack(side="left")
        self.wanted = tk.StringVar()
        ttk.Entry(op_row, textvariable=self.wanted, width=12).pack(side="left", padx=(6, 0), fill="x", expand=True)

        self.reviewed_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            f,
            text="Only products with every spec\nrow reviewed",
            variable=self.reviewed_only,
        ).pack(anchor="w", pady=(12, 4))

        tk.Label(f, text="Product status", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(8, 0))
        self.status_filter = tk.StringVar(value=model.STATUS_FILTERS[0])
        ttk.Combobox(
            f,
            textvariable=self.status_filter,
            values=list(model.STATUS_FILTERS),
            state="readonly",
        ).pack(fill="x", pady=(2, 6))

        ttk.Button(f, text="Clear filters", command=self.clear_filters).pack(anchor="w", pady=(4, 8))
        self.filter_note = muted(f, "", wrap=230)
        self.filter_note.pack(anchor="w")
        self.files_note = muted(f, "", wrap=230)
        self.files_note.pack(anchor="w", pady=(8, 0))

        ttk.Separator(f, orient="horizontal").pack(fill="x", pady=(12, 8))
        tk.Label(f, text="Import options", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 4))
        self.opt_verify = tk.BooleanVar(value=False)
        self.opt_web = tk.BooleanVar(value=False)
        self.opt_dry_run = tk.BooleanVar(value=False)
        self.opt_ref_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Second-pass verify (--verify)", variable=self.opt_verify).pack(anchor="w", pady=1)
        ttk.Checkbutton(f, text="Web search (--web, cloud only)", variable=self.opt_web).pack(anchor="w", pady=1)
        ttk.Checkbutton(f, text="Dry run (preview only)", variable=self.opt_dry_run).pack(anchor="w", pady=1)
        ttk.Checkbutton(f, text="Import as reference only (1 PDF)", variable=self.opt_ref_only).pack(
            anchor="w", pady=1
        )

        for var in (self.search, self.attr, self.op, self.wanted, self.reviewed_only, self.status_filter):
            var.trace_add("write", lambda *_a: self.show())

        # ---- products table (right)
        p = Panel(body)
        p.pack(side="left", fill="both", expand=True)

        bar = tk.Frame(p, bg=PANEL)
        bar.pack(fill="x", pady=(0, 8))
        self.sel_label = tk.Label(bar, text="", bg=PANEL, font=("Segoe UI", 9, "bold"))
        self.sel_label.pack(side="left")
        ttk.Button(bar, text="Select none", command=lambda: self.tick_shown(False)).pack(side="right")
        ttk.Button(bar, text="Select all", command=lambda: self.tick_shown(True)).pack(side="right", padx=(0, 6))

        bottom = tk.Frame(p, bg=PANEL)
        bottom.pack(side="bottom", fill="x", pady=(8, 0))
        # CR-11: stack help text above the action buttons so they never overlap at 1280 x 800.
        self.help_label = muted(
            bottom,
            "Tick the products to compare (click ☐ or press Space). Double-click a product to open its "
            "datasheet; select rows (Ctrl / Shift-click) to change status or delete.",
            wrap=700,
        )
        self.help_label.pack(side="top", fill="x", anchor="w", pady=(0, 6))
        bottom.bind(
            "<Configure>",
            lambda e: self.help_label.configure(wraplength=max(px(220), e.width - px(8))),
        )
        self.btn_row = tk.Frame(bottom, bg=PANEL)
        self.btn_row.pack(side="top", fill="x")
        ttk.Button(self.btn_row, text="Continue to review", command=lambda: self.app.show("review")).pack(
            side="right"
        )
        ttk.Button(self.btn_row, text="Delete selected…", command=self.delete_selected).pack(
            side="right", padx=(0, 12)
        )
        ttk.Button(
            self.btn_row,
            text="Mark as reference only…",
            command=lambda: self._change_status("reference_only"),
        ).pack(side="right", padx=(0, 6))
        ttk.Button(
            self.btn_row,
            text="Mark as stocked…",
            command=lambda: self._change_status("stocked"),
        ).pack(side="right", padx=(0, 6))

        self.table = Table(
            p,
            [
                ("model", "Model", 180, "w"),
                ("brand", "Brand", 85, "w"),
                ("status_label", "Status", 110, "w"),
                ("attr_value", "—", 110, "w"),
                ("to_review", "To review", 75, "e"),
                ("added", "Added", 110, "w"),
                ("configuration", "Configuration", 180, "w"),
            ],
            height=12,
            stretch="configuration",
            sort_by={"added": "added_sort"},
            on_toggle=self.toggled,
            on_open=self.open_datasheet,
            tags={"review": WARN_FG, "ref_only": MUTED},
            tick_label="Compare",
            selectmode="extended",
            header_tips={
                "model": "The product (its datasheet's file name). Double-click to open the datasheet.",
                "status_label": "Stocked = compared in projects; Reference only = kept as target, never ticked or ranked.",
                "to_review": (
                    "Spec values of this product still to check (Review → Product specs). "
                    "A product with any left shows UNREVIEWED SPECS in ranking."
                ),
                "added": "When its datasheet was imported into SQLite.",
                "configuration": "The configuration its values come from, for products sold in several versions.",
            },
        )
        self.table.pack(fill="both", expand=True)

    def _active_project_name(self, cat: str) -> str:
        proj = self.app.project
        if proj and str(proj.get("category_slug") or "") == cat:
            return str(proj.get("name") or "")
        return ""

    # ---- data loading
    def refresh(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.catalogue = None
            self.files_info = None
            self.rows = []
            self.table.set_rows([])
            self.import_btn.configure(text="Import new datasheets (0)")
            self.files_note.configure(text="", fg=MUTED)
            self.sel_label.configure(text="Select or create a category first.")
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        proj_name = self._active_project_name(cat)
        self._load_token += 1
        token = self._load_token

        def load(_ui: Any) -> tuple[str, CategoryCatalogue, DatasheetFilesInfo, dict[int, bool] | None]:
            cat_data = list_products_with_specs(cat, data_dir=data_dir, location_file=loc)
            files = list_datasheet_files(
                cat,
                existing_models=[p.summary.product.model for p in cat_data.products],
                data_dir=data_dir,
                location_file=loc,
            )
            ticks: dict[int, bool] | None = None
            if proj_name:
                try:
                    ticks = get_project_ticks(cat, proj_name, data_dir=data_dir, location_file=loc)
                except UserError:
                    ticks = None
            return cat, cat_data, files, ticks

        self.sel_label.configure(text="Reading products from SQLite…")
        self.app.read(load, lambda value: self._loaded(token, value))

    def _loaded(
        self,
        token: int,
        value: tuple[str, CategoryCatalogue, DatasheetFilesInfo, dict[int, bool] | None],
    ) -> None:
        if token != self._load_token:
            return
        cat, cat_data, files, ticked_by_id = value
        if cat != self.app.category:
            return
        self.catalogue = cat_data
        self.files_info = files

        proj = self.app.project
        target_prod_id = (
            proj.get("reference_product_id")
            if proj and proj.get("category_slug") == cat and model.is_product_target(proj)
            else None
        )
        self.rows = model.product_rows(
            cat_data,
            ticked_by_id=ticked_by_id,
            unticked_models=self.app.unticked(cat),
            target_product_id=target_prod_id,
        )
        if ticked_by_id is not None:
            self.app.set_unticked(
                [r["model"] for r in self.rows if not r["_tick"] and not r.get("_tick_disabled")],
                cat,
            )

        brands = sorted({r["brand"] for r in self.rows if r["brand"]}, key=str.casefold)
        if list(self.brand_vars) != brands:
            for child in self.brand_box.winfo_children():
                child.destroy()
            old = {b: v.get() for b, v in self.brand_vars.items()}
            self.brand_vars = {}
            for b in brands:
                var = tk.BooleanVar(value=old.get(b, True))
                var.trace_add("write", lambda *_a: self.show())
                ttk.Checkbutton(self.brand_box, text=b, variable=var).pack(anchor="w")
                self.brand_vars[b] = var

        self.attr_by_label = {model.attribute_label(a): a.attr_id for a in cat_data.attributes}
        attr_choices = [model.NO_ATTRIBUTE] + list(self.attr_by_label)
        self.attr_box.configure(values=attr_choices)
        if self.attr.get() not in attr_choices:
            self.attr.set(model.NO_ATTRIBUTE)

        n_new = len(files.new_files)
        self.import_btn.configure(text=f"Import new datasheets ({n_new})")
        if files.error:
            self.files_note.configure(text=files.error, fg=FAIL_FG)
        elif n_new:
            names = ", ".join(p.stem for p in files.new_files[:4]) + (" …" if n_new > 4 else "")
            self.files_note.configure(
                text=f"{n_new} datasheet(s) in the folder not imported yet: {names}",
                fg=WARN_FG,
            )
        else:
            self.files_note.configure(text="Every datasheet in the folder is imported.", fg=MUTED)
        self.show()

    def show(self) -> None:
        cat = self.app.category
        attr_id = self.attr_by_label.get(self.attr.get(), "")
        brands = {b for b, v in self.brand_vars.items() if v.get()} if self.brand_vars else None
        shown, note = model.filter_products(
            self.rows,
            self.search.get(),
            brands,
            attr_id,
            self.op.get(),
            self.wanted.get(),
            self.reviewed_only.get(),
            status_filter=self.status_filter.get(),
        )
        for row in self.rows:
            row["attr_value"] = row["values"].get(attr_id.upper(), "") if attr_id else ""
        self.table.set_heading("attr_value", self.attr.get().split("  ", 1)[-1][:22] if attr_id else "—")
        self.table.set_rows(
            shown,
            row_tag=lambda r: (
                "ref_only"
                if r.get("status") == "reference_only"
                else ("review" if r.get("to_review") else None)
            ),
        )
        self.filter_note.configure(text=note)
        if self.rows:
            self.sel_label.configure(
                text=model.selection_text(
                    self.rows,
                    shown,
                    project_name=self._active_project_name(cat),
                )
            )
        elif self.catalogue is not None:
            self.sel_label.configure(
                text="No products in this category yet – add datasheets and import them."
            )

    def clear_filters(self) -> None:
        self.search.set("")
        self.attr.set(model.NO_ATTRIBUTE)
        self.wanted.set("")
        self.reviewed_only.set(False)
        self.status_filter.set(model.STATUS_FILTERS[0])
        for var in self.brand_vars.values():
            var.set(True)

    # ---- ticks
    def toggled(self, _row: dict[str, Any]) -> None:
        self._save_ticks()

    def tick_shown(self, on: bool) -> None:
        for row in self.table.rows:
            if not row.get("_tick_disabled"):
                row["_tick"] = on
        self.table.refresh_ticks()
        self._save_ticks()

    def _save_ticks(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            return
        self.app.set_unticked(
            [r["model"] for r in self.rows if not r["_tick"] and not r.get("_tick_disabled")],
            cat,
        )
        proj_name = self._active_project_name(cat)
        self.sel_label.configure(
            text=model.selection_text(self.rows, self.table.rows, project_name=proj_name)
        )
        if proj_name and self.rows:
            ticks = {
                int(r["product_id"]): bool(r["_tick"])
                for r in self.rows
                if r.get("status", "stocked") == "stocked"
            }
            if not ticks:
                return
            ticked_models = [
                r["model"]
                for r in self.rows
                if r.get("status", "stocked") == "stocked" and r.get("_tick") and not r.get("_tick_disabled")
            ]
            set_pending = getattr(self.app, "set_pending_ticks", None)
            if callable(set_pending):
                set_pending(cat, proj_name, ticks, ticked_models)
            clear_pending = getattr(self.app, "clear_pending_ticks", None)
            data_dir, loc = self.app.paths.root, self.app.location_file
            who = str(self.app.state.get("prepared_by") or "")
            self.app.read(
                lambda _ui: save_project_ticks(
                    cat,
                    proj_name,
                    ticks,
                    who=who,
                    data_dir=data_dir,
                    location_file=loc,
                ),
                lambda _res: clear_pending(cat, proj_name, ticks) if callable(clear_pending) else None,
            )

    # ---- datasheets & export
    def open_folder(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Select or create a category first.")
            return
        folder = self.files_info.folder if self.files_info else self.app.paths.category_datasheets(cat)
        folder.mkdir(parents=True, exist_ok=True)
        self.app.open_path(folder)

    def open_datasheet(self, row: dict[str, Any]) -> None:
        cat = self.app.category
        candidate: Path | None = row.get("datasheet_path")
        if candidate is None or not Path(candidate).is_file():
            candidate = find_datasheet(self.app.paths, cat, str(row["model"]))
        if candidate is not None and candidate.is_file():
            self.app.open_path(candidate)
        else:
            self.app.info(f"No datasheet named “{row['model']}.pdf” was found in the category's folders.")

    def add_datasheets(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Select or create a category first.")
            return
        picked = filedialog.askopenfilenames(
            parent=self,
            title="Add datasheets (one PDF per model)",
            filetypes=[("PDF datasheets", "*.pdf")],
        )
        if not picked:
            return
        res = add_datasheets(
            cat,
            list(picked),
            data_dir=self.app.paths.root,
            location_file=self.app.location_file,
        )
        lines: list[str] = []
        if res.added:
            lines.append(f"Copied {len(res.added)} datasheet(s) into {res.folder}.")
            for p in res.added:
                self.app.log(f"Added datasheet: {p.name}")
        for name, why in res.skipped:
            lines.append(f"Skipped {name}: {why}.")
            self.app.log(f"Skipped {name}: {why}.", style="error")
        if res.added:
            lines.append(
                "\nThe file name is used as the model name – rename a file before importing if it isn't. "
                "Then click “Import new datasheets”."
            )
        self.app.info("\n".join(lines))
        self.refresh()

    def export_catalogue(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Select or create a category first.")
            return
        suggested = default_category_export_path(self.app.paths, cat, "catalogue")
        suggested.parent.mkdir(parents=True, exist_ok=True)
        out = filedialog.asksaveasfilename(
            parent=self,
            title="Export product catalogue to Excel",
            initialdir=str(suggested.parent),
            initialfile=suggested.name,
            defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx")],
        )
        if not out:
            return
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> ExportResult:
            return export_catalogue_sheet(cat, out=out, data_dir=data_dir, location_file=loc)

        def done(res: ExportResult) -> None:
            self.app.log(f"Catalogue exported: {res.path}", style="note")
            self.app.open_path(res.path)

        self.app.run_task("Export product catalogue", fn, done)

    def import_new(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Select or create a category first.")
            return
        if self.files_info and self.files_info.error:
            self.app.info(self.files_info.error)
            return
        new_files = self.files_info.new_files if self.files_info else ()
        if not new_files:
            self.app.info(
                "No new datasheets to import. Use “Add datasheets…” (or put the PDFs in the category's "
                "datasheets folder) first."
            )
            return

        prof, ai_model = self.app.task_ai("product")
        choice = self.app.task_choice("product")
        pcfg = self.app.settings.profiles.get(prof)
        local = bool(pcfg and pcfg.provider == "ollama")
        verify = bool(self.opt_verify.get())
        web = bool(self.opt_web.get())
        dry_run = bool(self.opt_dry_run.get())
        ref_only = bool(self.opt_ref_only.get())

        if ref_only and len(new_files) != 1:
            self.warn(
                f"Import as reference only requires 1 new PDF in the folder (found {len(new_files)}).\n\n"
                "Leave 1 new PDF here, or use New project → From a product → Add datasheet…"
            )
            return

        if web and local:
            self.warn("Web search (--web) is only available with a cloud AI profile, not local Ollama.")
            return

        avg: model.AverageCost | None = None
        try:
            summary = runs_cost_summary(
                data_dir=self.app.paths.root,
                location_file=self.app.location_file,
            )
            avg = model.average_profile_cost(summary, prof, ai_model)
        except Exception:
            avg = None

        label = choice.label if choice is not None else self.app.profile_var.get()
        q = model.import_question(
            len(new_files),
            label,
            local,
            avg,
            verify=verify,
            web=web,
            dry_run=dry_run,
        )
        if not self.ask(q):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        only_stem = new_files[0].stem if ref_only else None

        def fn(_ui: Any) -> ImportSpecsResult:
            return import_specs(
                cat,
                profile=prof,
                model=ai_model,
                only=only_stem,
                reference_only=ref_only,
                verify=verify,
                web=web,
                dry_run=dry_run,
                data_dir=data_dir,
                location_file=loc,
            )

        self.app.run_task(f"Import {len(new_files)} datasheet(s)", fn, self._imported)

    def _imported(self, res: ImportSpecsResult | None) -> None:
        if res is None:
            return
        n = len(res.imported)
        msg = f"Imported {n} product(s); {res.pending_count} spec row(s) need checking."
        if res.stopped:
            msg += " Stopped before the end – the rest can be imported later."
        if res.pending_count:
            msg += " Review them in step 3 (Review → Product specs)."
        self.app.log(msg, style="note")
        if res.failed:
            text = model.failure_text(res.failed, res.halted)
            self.app.log(text, style="error")
            if model.key_problem(res.halted):
                if self.ask(text + "\n\nSet a new API key now?"):
                    self.app.open_key_dialog()
            else:
                self.warn(text)

    def delete_selected(self) -> None:
        """Soft-delete selected products from SQLite and move their files to ``bin/``."""
        cat = self.app.category
        rows = self.table.selected_all()
        if not rows:
            self.app.info(
                "Select the product(s) to delete in the table (Ctrl / Shift-click for several) – "
                "selecting is not the same as ticking Compare."
            )
            return
        models = [str(r["model"]) for r in rows]
        files = [f for m in models for f in product_files(self.app.paths, cat, m)]
        if not self.ask(
            model.delete_products_question(models, files, self.app.paths.root, self.app.paths.bin),
            icon="warning",
        ):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> Any:
            return delete_products(
                cat,
                models,
                move_files=True,
                who=who,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: Any) -> None:
            bin_note = f"; {len(res.moved_files)} file(s) moved to {res.bin_dir}" if res.bin_dir else ""
            self.app.log(f"Deleted {len(res.deleted)} product(s) from {cat}{bin_note}.", style="note")
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Delete {len(models)} product(s)", fn, done)

    def _change_status(self, target_status: str) -> None:
        """Switch selected products between ``stocked`` and ``reference_only``."""
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            return
        rows = [r for r in self.table.selected_all() if r.get("status", "stocked") != target_status]
        if not rows:
            label = "Reference only" if target_status == "reference_only" else "Stocked"
            self.app.info(f"Select at least one product that is not already {label}.")
            return
        models = [str(r["model"]) for r in rows]
        if not self.ask(model.status_change_question(models, target_status)):
            return

        data_dir, loc = self.app.paths.root, self.app.location_file
        who = str(self.app.state.get("prepared_by") or "")

        def fn(_ui: Any) -> int:
            changed = 0
            for m in models:
                res = set_product_status(
                    cat,
                    m,
                    target_status,
                    who=who,
                    data_dir=data_dir,
                    location_file=loc,
                )
                if res.changed:
                    changed += 1
            return changed

        def done(changed: int | None) -> None:
            if changed:
                label = "Reference only" if target_status == "reference_only" else "Stocked"
                self.app.log(f"Marked {changed} product(s) as {label}.", style="note")
            self.app.refresh_status()
            self.refresh()

        self.app.run_task(f"Update status for {len(models)} product(s)", fn, done)
