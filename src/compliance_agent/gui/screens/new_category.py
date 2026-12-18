"""New category screen: stage initial files and draft the Library with one AI call.

# ported from legacy gui/screens/new_category.py
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from compliance_agent.gui import model
from compliance_agent.gui.widgets import BG, PANEL, Panel, Screen, Table, Tooltip, heading, muted
from compliance_agent.services.categories import (
    NewCategoryResult,
    list_category_statuses,
    new_category,
    stage_category_files,
)


class NewCategoryScreen(Screen):
    """Set up a new device category and draft its Library from client specs and datasheets."""

    title = "New category"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.pdfs: list[str] = []
        self.sheets: list[str] = []
        self.refs: list[str] = []
        self.existing_slugs: list[str] = []
        self._auto_name = True
        self._auto_prefix = True
        self._setting = False
        self._psetting = False

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(0, 10))
        heading(top, "New category", 16, bg=BG).pack(side="left")
        muted(
            top,
            "One type of device. Its Library – the checklist products and clients are compared on – is drafted "
            "from a client specification and a few datasheets with one AI call.",
            bg=BG,
            wrap=760,
        ).pack(side="left", padx=(16, 0))

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(side="bottom", fill="x", pady=(10, 0))
        self.go_btn = ttk.Button(bottom, text="Create category and draft the Library", command=self.create)
        self.go_btn.pack(side="right")
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="right", padx=(0, 8))
        self.go_note = muted(bottom, "", bg=BG, wrap=760)
        self.go_note.pack(side="left")

        cols = tk.Frame(self, bg=BG)
        cols.pack(fill="both", expand=True)
        cols.columnconfigure(0, weight=1, uniform="c")
        cols.columnconfigure(1, weight=1, uniform="c")
        cols.rowconfigure(1, weight=1)
        a, b, c, d = Panel(cols), Panel(cols), Panel(cols), Panel(cols)
        a.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=(0, 8))
        b.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(8, 0), pady=(0, 8))
        c.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(0, 8))
        d.grid(row=2, column=0, columnspan=2, sticky="nsew")

        self._build_a(a)
        self._build_b(b)
        self._build_c(c)
        self._build_d(d)
        self._update()

    # ---------------------------------------------------------------- A. names
    def _build_a(self, f: tk.Misc) -> None:
        heading(f, "A. Name").pack(anchor="w", pady=(0, 6))
        g = tk.Frame(f, bg=PANEL)
        g.pack(fill="x")
        g.columnconfigure(1, weight=1)
        self.label = tk.StringVar()
        self.name = tk.StringVar()
        self.prefix = tk.StringVar()
        for i, (text, var, tip) in enumerate(
            (
                ("Name", self.label, "Shown in the window and exports, e.g. Document camera."),
                (
                    "Short name",
                    self.name,
                    "For SQLite slug and data folders – filled in from Name; lower-case letters, digits, - or _.",
                ),
                (
                    "ID prefix",
                    self.prefix,
                    "2–3 letters for the Library IDs (DC -> DC-A01, DC-A02 …). Filled in from Short name.",
                ),
            )
        ):
            lb = tk.Label(g, text=text, bg=PANEL)
            lb.grid(row=i, column=0, sticky="w", pady=3)
            e = ttk.Entry(g, textvariable=var, width=30)
            e.grid(row=i, column=1, sticky="we", padx=(8, 0), pady=3)
            Tooltip(lb, tip)
            Tooltip(e, tip)
        self.label.trace_add("write", lambda *_a: self._label_changed())
        self.name.trace_add("write", lambda *_a: self._name_changed())
        self.prefix.trace_add("write", lambda *_a: self._prefix_changed())
        self.ids_note = muted(f, "", wrap=440)
        self.ids_note.pack(anchor="w", pady=(6, 0))

    def _label_changed(self) -> None:
        if self._auto_name:
            self._setting = True
            self.name.set(model.category_slug(self.label.get()))
            self._setting = False
        self._update()

    def _name_changed(self) -> None:
        if not self._setting:
            self._auto_name = False
        if self._auto_prefix:
            self._psetting = True
            self.prefix.set(model.default_id_prefix(self.name.get()))
            self._psetting = False
        self._update()

    def _prefix_changed(self) -> None:
        if not self._psetting:
            self._auto_prefix = not self.prefix.get().strip()
        self._update()

    # ---------------------------------------------------------------- B. requirements
    def _build_b(self, f: tk.Misc) -> None:
        heading(f, "B. The client's requirements").pack(anchor="w", pady=(0, 6))
        self.source = tk.StringVar(value="pdf")
        self.source.trace_add("write", lambda *_a: self._update())
        ttk.Radiobutton(f, text="From the client's document (PDF)", variable=self.source, value="pdf").pack(anchor="w")
        row = tk.Frame(f, bg=PANEL)
        row.pack(fill="x", padx=(22, 0), pady=(2, 0))
        ttk.Button(row, text="Choose PDF…", command=self.choose_pdfs).pack(side="left")
        ttk.Button(row, text="Clear", command=self.clear_pdfs).pack(side="left", padx=(6, 0))
        self.pdf_text = muted(f, "", wrap=430)
        self.pdf_text.pack(anchor="w", padx=(22, 0), pady=(4, 2))
        muted(
            f,
            "Redacted on this laptop first: the preview opens, and you answer Yes only if every client detail is "
            "boxed. Only the redacted copy goes to the AI model.",
            wrap=430,
        ).pack(anchor="w", padx=(22, 0), pady=(0, 12))

        ttk.Radiobutton(f, text="Type the requirements myself", variable=self.source, value="typed").pack(anchor="w")
        muted(
            f,
            "One requirement per line, e.g. Screen size: at least 75 inch. Sent as typed (not redacted) – "
            "do not type client names, addresses, or contacts.",
            wrap=430,
        ).pack(anchor="w", padx=(22, 0))
        box = tk.Frame(f, bg=PANEL)
        box.pack(fill="both", expand=True, padx=(22, 0), pady=(4, 0))
        self.typed = tk.Text(box, height=6, wrap="word", font=("Segoe UI", 9), relief="solid", borderwidth=1)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.typed.yview)
        self.typed.configure(yscrollcommand=sb.set)
        self.typed.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.typed.bind("<KeyRelease>", lambda _e: self._update())

    def choose_pdfs(self) -> None:
        files = filedialog.askopenfilenames(
            parent=self,
            title="The client's requirement PDF (1–3)",
            filetypes=[("PDF", "*.pdf")],
        )
        if files:
            self.pdfs = list(files)[:3]
            self.source.set("pdf")
        self._update()

    def clear_pdfs(self) -> None:
        self.pdfs = []
        self._update()

    def typed_text(self) -> str:
        return self.typed.get("1.0", "end").strip()

    # ---------------------------------------------------------------- C. datasheets
    def _build_c(self, f: tk.Misc) -> None:
        heading(f, "C. Product datasheets").pack(anchor="w", pady=(0, 6))
        btns = tk.Frame(f, bg=PANEL)
        btns.pack(fill="x")
        ttk.Button(btns, text="Add datasheets…", command=self.add_sheets).pack(side="left")
        ttk.Button(btns, text="Remove selected", command=self.remove_sheet).pack(side="left", padx=(6, 0))
        muted(
            f,
            "One PDF per model, named after it with the brand (e.g. BrandX 7500.pdf). Copied – the originals stay.",
            wrap=440,
        ).pack(anchor="w", pady=(6, 4))
        self.sheet_table = Table(
            f,
            [("brand", "Brand", 110, "w"), ("product", "Product (file name)", 260, "w")],
            height=5,
            stretch="product",
        )
        self.sheet_table.pack(fill="both", expand=True)
        self.sheet_note = muted(f, "", wrap=440)
        self.sheet_note.pack(anchor="w", pady=(4, 0))

    def add_sheets(self) -> None:
        files = filedialog.askopenfilenames(
            parent=self,
            title="Product datasheets (PDF)",
            filetypes=[("PDF", "*.pdf")],
        )
        known = {str(x).casefold() for x in self.sheets}
        self.sheets.extend(x for x in files if str(x).casefold() not in known)
        self._update()

    def remove_sheet(self) -> None:
        row = self.sheet_table.selected()
        if row:
            self.sheets = [x for x in self.sheets if str(x) != row["id"]]
        self._update()

    # ---------------------------------------------------------------- D. old compliance sheet
    def _build_d(self, f: tk.Misc) -> None:
        row = tk.Frame(f, bg=PANEL)
        row.pack(fill="x")
        h = heading(row, "D. Old compliance sheet (optional)  ⓘ")
        h.pack(side="left")
        Tooltip(
            h,
            "A compliance sheet made by hand for this kind of device (.xlsx / .csv). Read on this laptop only, "
            "never sent to the AI: its row names are compared with the draft, and rows the draft misses are flagged.",
        )
        ttk.Button(row, text="Choose…", command=self.choose_ref).pack(side="left", padx=(12, 0))
        ttk.Button(row, text="Clear", command=self.clear_ref).pack(side="left", padx=(6, 0))
        self.ref_text = muted(row, "", wrap=560)
        self.ref_text.pack(side="left", padx=(12, 0))

    def choose_ref(self) -> None:
        f = filedialog.askopenfilename(
            parent=self,
            title="Old compliance sheet",
            filetypes=[("Excel or CSV", "*.xlsx *.csv")],
        )
        if f:
            self.refs = [f]
        self._update()

    def clear_ref(self) -> None:
        self.refs = []
        self._update()

    # ---------------------------------------------------------------- state
    def problems(self) -> list[str]:
        return model.new_category_problems(
            self.label.get(),
            self.name.get().strip(),
            self.prefix.get().strip(),
            self.source.get(),
            self.pdfs,
            self.typed_text(),
            self.sheets,
            self.existing_slugs,
        )

    def _update(self) -> None:
        pre = self.prefix.get().strip().upper() or "??"
        slug_show = self.name.get().strip() or "category"
        if hasattr(self, "ids_note"):
            self.ids_note.configure(
                text=(
                    f"Library IDs: {pre}-A01, {pre}-A02 … (A–Z = sections, numbered by the script). "
                    f"Saved in SQLite (compliance.db); files copied into datasheets\\{slug_show}\\ "
                    f"and client_docs\\{slug_show}\\."
                )
            )
        if hasattr(self, "pdf_text"):
            self.pdf_text.configure(
                text=", ".join(Path(x).name for x in self.pdfs) if self.pdfs else "No PDF chosen."
            )
        if hasattr(self, "sheet_table"):
            rows = model.datasheet_rows(self.sheets)
            self.sheet_table.set_rows(rows)
            self.sheet_note.configure(text=model.brands_note(rows))
        if hasattr(self, "ref_text"):
            self.ref_text.configure(
                text=", ".join(Path(x).name for x in self.refs) if self.refs else "none"
            )
        if hasattr(self, "go_note"):
            probs = self.problems()
            c = self.app.task_choice("library")
            ai_label = f"AI model: {c.label}" if c is not None else "AI model: the top bar's"
            self.go_note.configure(
                text=(
                    "Still needed: " + "; ".join(probs) + "."
                    if probs
                    else f"Ready – one AI call. {ai_label}."
                )
            )
            self.go_btn.configure(state="disabled" if probs else "normal")

    def refresh(self) -> None:
        data_dir, loc = self.app.paths.root, self.app.location_file

        def load(_ui: Any) -> list[str]:
            return [s.category.slug for s in list_category_statuses(data_dir=data_dir, location_file=loc)]

        def loaded(slugs: list[str]) -> None:
            self.existing_slugs = slugs
            self._update()

        self.app.read(load, loaded)
        self._update()

    def cancel(self) -> None:
        self.app.show("start")

    # ---------------------------------------------------------------- create
    def create(self) -> None:
        if self.problems():
            self._update()
            return
        c = self.app.task_choice("library")
        if c is not None and c.local and not self.ask(
            "The AI model is a local model – not validated. The draft Library will need an even closer check. Continue?"
        ):
            return

        prof, ai = self.app.task_ai("library")
        red = self.app.redaction_llm()
        red_opts = (
            {"use_llm": True, "llm_profile": red["profile"], "llm_model": red["model"]}
            if red
            else {}
        )
        label = self.label.get().strip()
        slug = self.name.get().strip()
        prefix = self.prefix.get().strip().upper()
        pdfs = list(self.pdfs) if self.source.get() == "pdf" else []
        typed = self.typed_text() if self.source.get() == "typed" else ""
        sheets = list(self.sheets)
        refs = list(self.refs)
        data_dir, loc = self.app.paths.root, self.app.location_file

        def fn(_ui: Any) -> NewCategoryResult:
            staged = stage_category_files(
                label,
                slug=slug,
                prefix=prefix,
                client_pdfs=pdfs,
                datasheets=sheets,
                reference=refs,
                typed_text=typed,
                data_dir=data_dir,
                location_file=loc,
            )
            return new_category(
                staged.slug,
                label=staged.label,
                prefix=staged.id_prefix,
                spec_text=staged.spec_text,
                profile=prof,
                model=ai,
                data_dir=data_dir,
                location_file=loc,
                **red_opts,
            )

        self.app.run_task(f"New category {label}", fn, self._created)

    def _created(self, res: NewCategoryResult | None) -> None:
        if res is None or res.category is None:
            self.app.log(
                "The category was not set up – see the messages above (e.g. redaction was not confirmed). "
                "Fix it and press Create again: files already copied are reused.",
                style="error",
            )
            return
        self.app.refresh_categories(select_slug=res.category.slug)
        done_msg = model.NEW_CATEGORY_DONE.format(
            label=res.category.label,
            rows=res.row_count,
            flagged=res.flagged_count,
        )
        if res.cut_warnings:
            for warn in res.cut_warnings:
                self.app.log(f"WARNING: {warn}", style="error")
            self.app.warn(
                done_msg
                + "\n\nSome documents were cut before sending to the AI:\n"
                + "\n".join(f"- {w}" for w in res.cut_warnings)
            )
        else:
            self.app.info(done_msg)
        self.reset()
        self.app.show("library")

    def reset(self) -> None:
        self.pdfs, self.sheets, self.refs = [], [], []
        self._auto_name = True
        self._auto_prefix = True
        self.label.set("")
        self.name.set("")
        self.prefix.set("")
        self.typed.delete("1.0", "end")
        self.source.set("pdf")
        self._update()
