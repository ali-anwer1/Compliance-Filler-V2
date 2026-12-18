"""Review screen: Product specs, Client requirements, and Library tabs.

# ported from legacy gui/screens/review.py
Reads and writes strictly through ``compliance_agent.services.*`` (no SQLite/db imports).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from compliance_agent.gui import model
from compliance_agent.gui.screens.review_client import ClientTab
from compliance_agent.gui.screens.review_library import LibraryTab
from compliance_agent.gui.screens.review_specs import SpecsTab
from compliance_agent.gui.widgets import BG, PANEL, EditRowDialog, Screen, heading
from compliance_agent.services.library import list_library_attributes
from compliance_agent.services.projects import (
    example_spec_values,
    get_project_requirements,
    list_open_check_items,
)
from compliance_agent.services.review import list_pending_reviews, list_products_with_specs

TAB_NAMES: tuple[str, ...] = ("specs", "client", "library")
TAB_LABELS: dict[str, str] = {
    "specs": "Product specs",
    "client": "Client requirements",
    "library": "Library",
}


class ReviewScreen(SpecsTab, ClientTab, LibraryTab, Screen):
    """Step 3 / Library review screen with 3 tabs and unsaved-change protection."""

    title = "Review"

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, app)
        self.specs: list[dict[str, Any]] = []
        self.spec_dec: dict[tuple[str, str], dict[str, str]] = {}
        self.group: str = model.ALL_GROUPS

        self.checks: dict[str, Any] = {
            "project": "",
            "reference_model": "",
            "reference_note": "",
            "rows": [],
            "error": "",
        }
        self.check_edits: dict[int, dict[str, Any]] = {}
        self.check_project: str = ""
        self.choices: list[model.LibraryChoice] = []
        self.examples: dict[str, tuple[str, int]] = {}
        self.product_models: list[str] = []

        self.lib: dict[str, Any] = {"category": None, "rows": [], "reviewed": False, "error": ""}
        self.lib_edits: dict[str, dict[str, Any]] = {}
        self.loaded_cat: str | None = None
        self._load_token = 0
        self._pending_model_filter: str | None = None

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(0, 10))
        heading(top, "Review", 16, bg=BG).pack(side="left")
        ttk.Button(top, text="Reload", command=self.refresh).pack(side="right")

        self.book = ttk.Notebook(self)
        self.book.pack(fill="both", expand=True)
        self.tabs: dict[str, tk.Frame] = {}
        for name in TAB_NAMES:
            frame = tk.Frame(self.book, bg=PANEL, padx=12, pady=10)
            self.book.add(frame, text=TAB_LABELS[name])
            self.tabs[name] = frame

        self._build_specs(self.tabs["specs"])
        self._build_client(self.tabs["client"])
        self._build_library(self.tabs["library"])

    def _form(
        self,
        title: str,
        note: str,
        fields: list[dict[str, Any]],
        ok: Callable[[dict[str, str]], None],
    ) -> None:
        EditRowDialog(self, title, note, fields, ok)

    def _discard_tab(self, tab: str) -> None:
        n = {
            "specs": len(self.spec_dec),
            "client": sum(1 for e in self.check_edits.values() if e.get("done")),
            "library": len(model.library_marks(self.lib["rows"], self.lib_edits)),
        }[tab]
        if n and not self.ask(f"Discard the {n} unsaved change(s) on this tab?"):
            return
        if tab == "specs":
            self.spec_dec.clear()
            self.show_specs()
        elif tab == "client":
            self.check_edits.clear()
            self.show_checks()
        else:
            self.lib_edits.clear()
            self.show_library()

    def select_tab(self, name: str) -> None:
        if name in self.tabs:
            self.book.select(self.tabs[name])

    def open_specs_for_model(self, model_name: str = "") -> None:
        """Switch to the Product specs tab and pre-filter to ``model_name``."""
        self.select_tab("specs")
        clean = (model_name or "").strip()
        self._pending_model_filter = clean or None
        if clean:
            values = list(self.model_box.cget("values") or ())
            if clean in values:
                self.model_var.set(clean)
                self._pending_model_filter = None

    def _tab_labels(self) -> None:
        n_specs = len({model.spec_key(r) for r in self.specs})
        n_check = len(self.checks["rows"]) if self._active_project_for_category() else 0
        n_lib = sum(1 for r in self.lib["rows"] if r["flags"] and not r["keep"])
        texts = {
            "specs": f"Product specs · {n_specs} to check",
            "client": f"Client requirements · {n_check} CHECK",
            "library": f"Library · {n_lib} flagged",
        }
        for name, text in texts.items():
            try:
                self.book.tab(self.tabs[name], text=text)
            except tk.TclError:
                pass

    def unsaved(self) -> dict[str, int]:
        return {
            "Product specs": len(self.spec_dec),
            "Client requirements": sum(1 for e in self.check_edits.values() if e.get("done")),
            "Library": len(model.library_marks(self.lib["rows"], self.lib_edits)),
        }

    def discard(self, what: str = "all") -> None:
        if what in ("all", "category"):
            self.spec_dec.clear()
            self.lib_edits.clear()
        if what in ("all", "category", "client"):
            self.check_edits.clear()

    def refresh(self) -> None:
        cat = self.app.category
        if not cat or cat == model.NEW_CATEGORY:
            self.specs = []
            self.checks = {"project": "", "reference_model": "", "reference_note": "", "rows": [], "error": ""}
            self.lib = {"category": None, "rows": [], "reviewed": False, "error": "Select or create a category first."}
            self.product_models = []
            self.choices = []
            self.examples = {}
            self.show_specs()
            self.show_checks()
            self.show_library()
            return

        if self.loaded_cat not in (None, cat):
            self.discard("category")
        self.loaded_cat = cat

        project = self._active_project_for_category()
        proj_key = f"{cat}|{project['name']}" if project else ""
        if proj_key != self.check_project:
            self.check_edits.clear()
            self.check_project = proj_key

        data_dir, loc = self.app.paths.root, self.app.location_file
        proj_name = str(project["name"]) if project else ""
        self._load_token += 1
        token = self._load_token

        def load(_ui: Any) -> dict[str, Any]:
            out: dict[str, Any] = {"category": cat}
            try:
                cat_obj, attrs = list_library_attributes(
                    cat,
                    include_retired=False,
                    data_dir=data_dir,
                    location_file=loc,
                )
                out["choices"] = model.library_choices(attrs)
                out["lib"] = {
                    "category": cat_obj,
                    "reviewed": cat_obj.is_reviewed,
                    "rows": [model.library_attr_row(a) for a in attrs],
                    "error": "",
                }
            except Exception as exc:  # noqa: BLE001
                out["choices"] = []
                out["lib"] = {"category": None, "reviewed": False, "rows": [], "error": f"Couldn't read Library: {exc}"}

            try:
                pending = list_pending_reviews(cat, data_dir=data_dir, location_file=loc)
                out["specs"] = {"rows": [model.pending_spec_row(item) for item in pending], "error": ""}
            except Exception as exc:  # noqa: BLE001
                out["specs"] = {"rows": [], "error": f"Couldn't read pending specs: {exc}"}

            try:
                catalogue = list_products_with_specs(cat, data_dir=data_dir, location_file=loc)
                out["product_models"] = [p.summary.product.model for p in catalogue.products]
            except Exception:  # noqa: BLE001
                out["product_models"] = []

            try:
                raw_examples = example_spec_values(cat, data_dir=data_dir, location_file=loc)
                out["examples"] = model.examples_from_spec_values(raw_examples)
            except Exception:  # noqa: BLE001
                out["examples"] = {}

            if proj_name:
                try:
                    proj_obj, reqs = get_project_requirements(
                        cat,
                        proj_name,
                        only_check=True,
                        data_dir=data_dir,
                        location_file=loc,
                    )
                    list_open_check_items(cat, proj_name, data_dir=data_dir, location_file=loc)
                    ref_model_name = str(project.get("reference_model") or "") if project else ""
                    if not ref_model_name and proj_obj.reference_product_id is not None:
                        try:
                            ref_prod = next(
                                (
                                    p.summary.product.model
                                    for p in catalogue.products
                                    if p.summary.product.id == proj_obj.reference_product_id
                                ),
                                "",
                            )
                            ref_model_name = ref_prod
                        except Exception:
                            ref_model_name = ""
                    out["checks"] = {
                        "project": proj_obj.name,
                        "reference_model": ref_model_name,
                        "reference_note": proj_obj.reference_note,
                        "rows": [model.check_req_row(req) for req in reqs],
                        "error": "",
                    }
                except Exception as exc:  # noqa: BLE001
                    out["checks"] = {
                        "project": proj_name,
                        "reference_model": "",
                        "reference_note": "",
                        "rows": [],
                        "error": f"Couldn't read project requirements: {exc}",
                    }
            else:
                out["checks"] = {
                    "project": "",
                    "reference_model": "",
                    "reference_note": "",
                    "rows": [],
                    "error": "",
                }
            return out

        self.spec_bar.set(0, "Reading from SQLite…")
        self.app.read(load, lambda out: self._loaded(token, out))

    def _loaded(self, token: int, out: dict[str, Any]) -> None:
        if token != self._load_token or out.get("category") != self.app.category:
            return
        self.choices = out["choices"]
        self.examples = out["examples"]
        self.product_models = out["product_models"]

        self.specs = out["specs"]["rows"]
        valid_spec_keys = {model.spec_key(r) for r in self.specs}
        for k in list(self.spec_dec):
            if k not in valid_spec_keys:
                self.spec_dec.pop(k)

        models = sorted({r["model"] for r in self.specs}, key=str.casefold)
        choices = [model.ALL_MODELS] + models
        self.model_box.configure(values=choices)
        wanted_model = self._pending_model_filter
        self._pending_model_filter = None
        if wanted_model and wanted_model in choices:
            self.model_var.set(wanted_model)
        elif self.model_var.get() not in choices:
            self.model_var.set(model.ALL_MODELS)

        self.checks = out["checks"]
        valid_req_ids = {int(r["req_id"]) for r in self.checks["rows"]}
        for rid in list(self.check_edits):
            if rid not in valid_req_ids:
                self.check_edits.pop(rid)

        self.lib = out["lib"]
        valid_attr_ids = {r["id"] for r in self.lib["rows"]}
        for aid in list(self.lib_edits):
            if aid not in valid_attr_ids:
                self.lib_edits.pop(aid)

        self.show_specs()
        self.show_checks()
        self.show_library()
