"""Step 1 – New project screen (PDF redaction + mapping, or typed requirements).

# ported from legacy gui/screens/new_project.py
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from compliance_agent.domain import Project
from compliance_agent.gui import model
from compliance_agent.gui.typed_table import TypedTable
from compliance_agent.gui.widgets import BG, PANEL, Panel, Screen, heading, muted
from compliance_agent.services.categories import CategoryStatus, category_status
from compliance_agent.services.import_specs import (
    ImportSpecsResult,
    import_single_reference_datasheet,
)
from compliance_agent.services.library import list_library_attributes
from compliance_agent.services.map_client import map_client_documents
from compliance_agent.services.models import runs_cost_summary
from compliance_agent.services.projects import (
    StagedClientPdf,
    create_product_target_project,
    create_typed_project,
    get_remap_impact,
    inspect_client_pdf,
    list_projects,
    stage_client_pdf,
)
from compliance_agent.services.redact import redact_client_pdfs
from compliance_agent.services.review import inspect_datasheet_addition, list_products_with_specs
from compliance_agent.ui import UserError


class NewProjectScreen(Screen):
    """Create a project from a client PDF (redacted locally first) or hand-typed requirements."""

    title = "New project"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.staged: StagedClientPdf | None = None
        self.loaded_cat: str | None = None
        self.cat_label = ""
        self.prod_choices: list[model.ProductTargetChoice] = []
        self._filtered_prod_choices: list[model.ProductTargetChoice] = []
        self._auto_name: str = ""
        self._select_product_after_load: str | None = None

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(0, 10))
        heading(top, "New project", 16, bg=BG).pack(side="left")
        self.current = muted(top, "", bg=BG)
        self.current.pack(side="left", padx=16)

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(side="bottom", fill="x", pady=(10, 0))
        self.go_btn = ttk.Button(bottom, text="Map requirements and continue", command=self.create)
        self.go_btn.pack(side="right")
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="right", padx=(0, 8))
        self.go_note = muted(bottom, "", bg=BG, wrap=700)
        self.go_note.pack(side="left")

        cols = tk.Frame(self, bg=BG)
        cols.pack(fill="both", expand=True)
        cols.columnconfigure(0, weight=2, uniform="c")
        cols.columnconfigure(1, weight=3, uniform="c")
        cols.rowconfigure(0, weight=1)
        a, b = Panel(cols), Panel(cols)
        a.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        b.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        heading(a, "A. Project and category").pack(anchor="w", pady=(0, 8))
        heading(b, "B. The client's requirements").pack(anchor="w", pady=(0, 8))
        self._build_a(a)
        self._build_b(b)

    # ---------------------------------------------------------------- A
    def _build_a(self, f: tk.Misc) -> None:
        self.cat_kind = tk.StringVar(value="existing")
        ttk.Radiobutton(
            f,
            text="Products from the active category",
            variable=self.cat_kind,
            value="existing",
        ).pack(anchor="w")
        self.cat_text = muted(f, "", wrap=380)
        self.cat_text.pack(anchor="w", padx=(22, 0), pady=(0, 8))

        row = tk.Frame(f, bg=PANEL)
        row.pack(anchor="w", pady=(0, 14))
        muted(row, "A new type of device?").pack(side="left")
        ttk.Button(
            row,
            text="Set up a new category first…",
            command=lambda: self.app.show("new_category"),
        ).pack(side="left", padx=(8, 0))

        grid = tk.Frame(f, bg=PANEL)
        grid.pack(fill="x")
        tk.Label(grid, text="Project name", bg=PANEL).grid(row=0, column=0, sticky="w", pady=3)
        self.name = tk.StringVar()
        ttk.Entry(grid, textvariable=self.name, width=40).grid(row=0, column=1, sticky="we", padx=(8, 0), pady=3)
        tk.Label(grid, text="Prepared by", bg=PANEL).grid(row=1, column=0, sticky="w", pady=3)
        self.prepared = tk.StringVar(value=str(self.app.state.get("prepared_by") or ""))
        ttk.Entry(grid, textvariable=self.prepared, width=40).grid(row=1, column=1, sticky="we", padx=(8, 0), pady=3)
        grid.columnconfigure(1, weight=1)
        muted(
            f,
            "Saved on the project in SQLite and shown in exported reports. With a PDF, Project name defaults "
            "to the PDF's filename.",
            wrap=380,
        ).pack(anchor="w", pady=(6, 0))

    # ---------------------------------------------------------------- B
    def _build_b(self, f: tk.Misc) -> None:
        self.source = tk.StringVar(value="pdf")
        self.source.trace_add("write", lambda *_a: self._source_changed())
        ttk.Radiobutton(f, text="From the client's document (PDF)", variable=self.source, value="pdf").pack(anchor="w")
        row = tk.Frame(f, bg=PANEL)
        row.pack(fill="x", padx=(22, 0), pady=(2, 0))
        self.pdf_btn = ttk.Button(row, text="Choose PDF…", command=self.choose_pdf)
        self.pdf_btn.pack(side="left")
        self.pdf_text = muted(f, model.pdf_status(None), wrap=520)
        self.pdf_text.pack(anchor="w", padx=(22, 0), pady=(4, 10))

        ttk.Radiobutton(
            f,
            text="From a product (closest match to a catalogue product)",
            variable=self.source,
            value="product",
        ).pack(anchor="w")
        prod_box = tk.Frame(f, bg=PANEL)
        prod_box.pack(fill="x", padx=(22, 0), pady=(2, 10))
        prow = tk.Frame(prod_box, bg=PANEL)
        prow.pack(fill="x")
        tk.Label(prow, text="Filter", bg=PANEL).pack(side="left")
        self.prod_filter = tk.StringVar()
        self.prod_filter.trace_add("write", lambda *_a: self._filter_products())
        self.prod_filter_entry = ttk.Entry(prow, textvariable=self.prod_filter, width=14)
        self.prod_filter_entry.pack(side="left", padx=(4, 8))
        self.prod_var = tk.StringVar()
        self.prod_combo = ttk.Combobox(
            prow,
            textvariable=self.prod_var,
            state="readonly",
            width=34,
            values=[],
        )
        self.prod_combo.pack(side="left", fill="x", expand=True)
        self.prod_combo.bind("<<ComboboxSelected>>", lambda _e: self._product_picked())
        self.add_target_btn = ttk.Button(prow, text="Add datasheet…", command=self.add_target_datasheet)
        self.add_target_btn.pack(side="left", padx=(8, 0))
        self.prod_status = muted(prod_box, model.product_target_status(None), wrap=520)
        self.prod_status.pack(anchor="w", pady=(4, 0))

        ttk.Radiobutton(f, text="Type the requirements myself (no AI)", variable=self.source, value="typed").pack(
            anchor="w"
        )
        self.typed_frame = tk.Frame(f, bg=PANEL)
        self.typed_frame.pack(fill="both", expand=True, padx=(22, 0), pady=(4, 0))
        self.tt = TypedTable(self.typed_frame, self.app, on_change=self._go_text)
        self.tt.pack(fill="both", expand=True)
        self._source_changed()

    def _source_changed(self) -> None:
        src = self.source.get()
        typed = src == "typed"
        is_prod = src == "product"
        self.tt.enable(typed)
        self.pdf_btn.configure(state="normal" if src == "pdf" else "disabled")
        self.prod_filter_entry.configure(state="normal" if is_prod else "disabled")
        self.prod_combo.configure(state="readonly" if is_prod else "disabled")
        self.add_target_btn.configure(state="normal" if is_prod else "disabled")
        self.go_btn.configure(
            text="Map requirements and continue" if src == "pdf" else "Create project and continue"
        )
        if is_prod:
            self._maybe_fill_product_name(self._selected_product_choice())
        self._go_text()

    def _selected_product_choice(self) -> model.ProductTargetChoice | None:
        label = self.prod_var.get()
        return next((c for c in self.prod_choices if c.label == label), None)

    def _filter_products(self) -> None:
        filtered, next_label, _selected = model.filtered_product_selection(
            self.prod_choices,
            self.prod_filter.get(),
            self.prod_var.get(),
        )
        self._filtered_prod_choices = filtered
        self.prod_combo.configure(values=[c.label for c in filtered])
        prev = self.prod_var.get()
        if next_label != prev:
            self.prod_var.set(next_label)
        if next_label != prev or self.source.get() == "product":
            self._product_picked()
        else:
            self._update_product_status()

    def _product_picked(self) -> None:
        choice = self._selected_product_choice()
        if self.source.get() == "product":
            self._maybe_fill_product_name(choice)
        self._update_product_status()
        self._go_text()

    def _maybe_fill_product_name(self, choice: model.ProductTargetChoice | None) -> None:
        if choice is None:
            return
        cur = self.name.get().strip()
        if not cur or cur == self._auto_name:
            suggested = model.default_product_project_name(choice.model)
            self._auto_name = suggested
            self.name.set(suggested)

    def _update_product_status(self) -> None:
        choice = self._selected_product_choice()
        self.prod_status.configure(text=model.product_target_status(choice))

    def _go_text(self) -> None:
        c = self.app.task_choice("client") if hasattr(self.app, "task_choice") else None
        prof = c.label if c else ""
        src = self.source.get()
        if src == "typed":
            n = len(self.tt.service_rows())
            self.go_note.configure(text=f"{n} requirement(s) typed – saved without an AI call.")
        elif src == "product":
            self.go_note.configure(text=model.product_target_footer_note(self._selected_product_choice()))
        elif self.staged is not None:
            prefix = (
                "Redact on this laptop (you confirm the preview), then map with "
                if not self.staged.redacted
                else "Map with "
            )
            self.go_note.configure(text=prefix + (prof or "the top bar AI model") + ".")
        else:
            self.go_note.configure(text="Choose the client's PDF, pick a product, or type the requirements.")

    def add_target_datasheet(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Set up or choose a category first.")
            return
        picked = filedialog.askopenfilename(
            parent=self,
            title="Choose the requested product's datasheet (PDF)",
            filetypes=[("PDF datasheet", "*.pdf")],
        )
        if not picked:
            return
        data_dir, loc = self.app.paths.root, self.app.location_file
        info = inspect_datasheet_addition(cat, picked, data_dir=data_dir, location_file=loc)
        stem = info.stem
        if info.already_in_catalogue:
            existing = next((c for c in self.prod_choices if c.model.casefold() == stem.casefold()), None)
            if existing is not None:
                self.source.set("product")
                self.prod_filter.set("")
                self.prod_var.set(existing.label)
                self._product_picked()
                self.app.info(f"{stem} is already in {self.cat_label or cat} and has been selected.")
                return
        if info.skip_reason:
            self.warn(f"Skipped {info.source_path.name}: {info.skip_reason}.")
            return

        prof, ai_model = self.app.task_ai("product")
        choice = self.app.task_choice("product")
        pcfg = self.app.settings.profiles.get(prof)
        local = bool(pcfg and pcfg.provider == "ollama")
        avg: model.AverageCost | None = None
        try:
            summary = runs_cost_summary(data_dir=data_dir, location_file=loc)
            avg = model.average_profile_cost(summary, prof, ai_model)
        except Exception:
            avg = None
        label = choice.label if choice is not None else self.app.profile_var.get()
        if not self.ask(model.import_question(1, label, local, avg)):
            return

        def fn(_ui: Any) -> ImportSpecsResult:
            return import_single_reference_datasheet(
                cat,
                picked,
                profile=prof,
                model=ai_model,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(imp: ImportSpecsResult | None) -> None:
            if imp is None:
                return
            if imp.failed:
                text = model.failure_text(imp.failed, imp.halted)
                self.app.log(text, style="error")
                if model.key_problem(imp.halted):
                    if self.ask(text + "\n\nSet a new API key now?"):
                        self.app.open_key_dialog()
                else:
                    self.warn(text)
                return
            if not imp.imported:
                self.app.info(f"No specs were imported for {stem}.")
                return
            imported_model = imp.imported[0]
            self.app.log(
                f"Imported {imported_model} as reference-only ({imp.pending_count} spec row(s) to review).",
                style="note",
            )
            self._select_product_after_load = imported_model
            self.source.set("product")
            self.prod_filter.set("")
            self.refresh()
            if imp.pending_count > 0:
                self.app.open_review_specs(imported_model)

        self.app.run_task(f"Import {stem} (reference only)", fn, done)

    # ---------------------------------------------------------------- PDF
    def choose_pdf(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Set up or choose a category first.")
            return
        path = filedialog.askopenfilename(
            parent=self,
            title="The client's requirement PDF",
            filetypes=[("PDF", "*.pdf")],
        )
        if not path:
            return
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> StagedClientPdf:
            return inspect_client_pdf(cat, path, data_dir=data_dir, location_file=loc)

        self.app.run_task("Check the client's PDF", fn, self._staged)

    def _staged(self, staged: StagedClientPdf) -> None:
        self.staged = staged
        prof_name, _ai = self.app.task_ai("client")
        pcfg = self.app.settings.profiles.get(prof_name)
        provider = pcfg.provider if pcfg else ""
        self.pdf_text.configure(text=model.pdf_status(staged, provider))
        if not self.name.get().strip():
            self.name.set(staged.name)
        self.app.log(
            f"{staged.name}.pdf selected (already redacted – ready to map)."
            if staged.redacted
            else f"{staged.name}.pdf selected (will be redacted before mapping).",
            style="note",
        )
        self.source.set("pdf")
        self._go_text()

    # ---------------------------------------------------------------- create
    def create(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.app.info("Set up or choose a category first.")
            return

        name = self.name.get().strip()
        prepared = self.prepared.get().strip()
        data_dir, loc = self.app.paths.root, self.app.location_file

        if prepared != str(self.app.state.get("prepared_by") or ""):
            self.app.state["prepared_by"] = prepared
            self.app.save_state()

        if self.source.get() == "product":
            choice = self._selected_product_choice()
            if choice is None:
                self.app.info("Pick a product from the catalogue first (B), or add a datasheet.")
                return
            if choice.stated_scorable <= 0:
                self.app.info(
                    f"{choice.model} has no stated scorable specs yet – review or import its datasheet first."
                )
                return
            proj_name = name or model.default_product_project_name(choice.model)

            def fn_prod(_ui: Any) -> Project:
                return create_product_target_project(
                    cat,
                    proj_name,
                    choice.model,
                    prepared_by=prepared,
                    who=prepared,
                    data_dir=data_dir,
                    location_file=loc,
                )

            self.app.run_task(f"New project {proj_name} (from {choice.model})", fn_prod, self._created)
            return

        if self.source.get() == "typed":
            rows = self.tt.service_rows()
            if not name:
                self.app.info("Give the project a name (A).")
                return

            def fn_typed(_ui: Any) -> Project:
                return create_typed_project(
                    cat,
                    name,
                    rows,
                    prepared_by=prepared,
                    data_dir=data_dir,
                    location_file=loc,
                )

            self.app.run_task(f"New project {name} (typed requirements)", fn_typed, self._created)
            return

        if self.staged is None:
            self.app.info("Choose the client's PDF first (B), or type the requirements.")
            return

        staged = self.staged
        proj_name = name or staged.name
        existing = list_projects(cat, data_dir=data_dir, location_file=loc)
        doc_match = next(
            (p for p in existing if p.project.document_name.casefold() == staged.name.casefold()),
            None,
        )
        name_match = next(
            (p for p in existing if p.project.name.casefold() == proj_name.casefold()),
            None,
        )
        if name_match is not None and (doc_match is None or name_match.project.id != doc_match.project.id):
            self.app.info(
                f"A project named {proj_name!r} already exists in {cat} "
                f"(for {name_match.project.document_name or name_match.project.source}). Choose a different project name."
            )
            return
        if doc_match is not None:
            impact = get_remap_impact(
                cat, staged.name, project_name=proj_name, data_dir=data_dir, location_file=loc
            )
            extra = ""
            if impact is not None and (impact.overrides or impact.hand_checked):
                extra = (
                    f"\n\nThis will replace {impact.overrides} reviewer override(s) and "
                    f"{impact.hand_checked} hand-corrected requirement(s)."
                )
            if not self.ask(
                f"{staged.name} already has a project in {cat} ({doc_match.project.name!r}). "
                f"Map it again? Its requirements will be updated in place.{extra}"
            ):
                return

        prof, ai = self.app.task_ai("client")
        red_llm = self.app.redaction_llm()

        def fn_pdf(_ui: Any) -> tuple[Project | None, tuple[tuple[str, str], ...]]:
            actual = stage_client_pdf(cat, staged.path, data_dir=data_dir, location_file=loc)
            if not actual.redacted:
                red = redact_client_pdfs(
                    cat,
                    [actual.name],
                    data_dir=data_dir,
                    location_file=loc,
                    **red_llm,
                )
                if not red.redacted:
                    # User declined or cancelled redaction: remove the freshly staged incoming copy (G-03).
                    if actual.copied:
                        try:
                            actual.path.unlink(missing_ok=True)
                        except OSError:
                            pass
                    if red.failed:
                        details = "\n".join(f"• {stem}: {why}" for stem, why in red.failed)
                        raise UserError(f"Redaction failed – the PDF was not sent:\n{details}")
                    return None, ()
            res = map_client_documents(
                cat,
                [actual.name],
                profile=prof,
                model=ai,
                prepared_by=prepared,
                project_name=proj_name,
                data_dir=data_dir,
                location_file=loc,
            )
            return (res.projects[-1] if res.projects else None), res.warnings

        def done_pdf(result: tuple[Project | None, tuple[tuple[str, str], ...]] | None) -> None:
            if result is None:
                self._created(None)
                return
            proj, warnings = result
            for doc_label, w in warnings:
                self.app.log(f"[{doc_label}] WARNING: {w}", style="error")
            if warnings:
                self.warn("\n".join(f"• {doc_label}: {w}" for doc_label, w in warnings))
            self._created(proj)

        self.app.run_task(f"New project {proj_name}", fn_pdf, done_pdf)

    def _created(self, proj: Project | None) -> None:
        if proj is None:
            self.app.log("No project was made – see the messages above.", style="error")
            return
        cat = self.app.category
        data_dir, loc = self.app.paths.root, self.app.location_file
        self.app.log(
            f"Project ready: {proj.name}. Next: choose the products (step 2), review (step 3).",
            style="note",
        )

        def find(_ui: Any) -> Any:
            return next(
                (p for p in list_projects(cat, data_dir=data_dir, location_file=loc) if p.project.id == proj.id),
                None,
            )

        def opened(summary: Any) -> None:
            self.app.making_new = False
            if summary is not None:
                self.app.set_project(model.project_row(summary))
            self.reset()
            self.app.show("project" if proj.source == "product" else "products")

        self.app.read(find, opened)

    def reset(self) -> None:
        self.staged = None
        self.tt.set_rows([])
        self._auto_name = ""
        self.name.set("")
        self.prod_filter.set("")
        self.pdf_text.configure(text=model.pdf_status(None))
        self._go_text()

    def cancel(self) -> None:
        if (self.staged or self.tt.typed or self.name.get().strip()) and not self.ask(
            "Discard this new project?"
        ):
            return
        self.reset()
        self.app.making_new = False
        self.app.show("start")

    # ---------------------------------------------------------------- screen protocol
    def refresh(self) -> None:
        cat = self.app.category
        p = self.app.project
        if p:
            self.current.configure(
                text=f"(current project: {p.get('name') or p.get('document')} – stays open until this one is made)"
            )
        else:
            self.current.configure(text="")

        if not cat or cat == model.NEW_CATEGORY:
            self.cat_text.configure(text="No category set up yet – click 'Set up a new category first…'.")
            self.tt.set_choices([], {})
            return

        if cat != self.loaded_cat and self.loaded_cat is not None:
            self.reset()
        self.loaded_cat = cat
        data_dir, loc = self.app.paths.root, self.app.location_file

        def load(_ui: Any) -> tuple[Any, CategoryStatus, dict[str, tuple[str, int]], list[model.ProductTargetChoice]]:
            _cat_obj, attrs = list_library_attributes(cat, data_dir=data_dir, location_file=loc)
            choices = model.library_choices(attrs)
            st = category_status(cat, data_dir=data_dir, location_file=loc)
            try:
                cat_full = list_products_with_specs(cat, data_dir=data_dir, location_file=loc)
                examples = model.value_examples(cat_full)
                prod_choices = model.product_target_choices(cat_full)
            except Exception:  # noqa: BLE001
                examples = {}
                prod_choices = []
            return choices, st, examples, prod_choices

        self.app.read(load, self._loaded)

    def _loaded(
        self,
        value: tuple[Any, CategoryStatus, dict[str, tuple[str, int]], list[model.ProductTargetChoice]],
    ) -> None:
        choices, st, examples, prod_choices = value
        self.tt.set_choices(choices, examples)
        self.prod_choices = prod_choices
        wanted = self._select_product_after_load
        self._select_product_after_load = None
        self._filter_products()
        if wanted:
            match = next((c for c in self.prod_choices if c.model.casefold() == wanted.casefold()), None)
            if match is not None:
                self.prod_var.set(match.label)
                self._product_picked()
        self.cat_label = st.category.label
        self.cat_text.configure(
            text=(
                f"{st.category.label} – {st.active_attributes} attributes, "
                f"{st.product_count} products. You choose the products in step 2."
            )
        )
        self._go_text()
        self._go_text()
