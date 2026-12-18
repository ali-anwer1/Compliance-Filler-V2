"""Main desktop window: top bar, step sidebar, screens, run log, and first-start picker.

# ported from legacy gui/main.py
Started by ``Compliance Agent.pyw`` (pythonw – no console) or ``python -m compliance_agent gui``.
The window reads and writes only through ``compliance_agent.services.*`` and ``config``;
slow work runs in a background thread via ``Runner``.
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import tempfile
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk
from typing import Any, Callable, Sequence

from compliance_agent.config import Settings, load_settings
from compliance_agent.gui import model, widgets
from compliance_agent.gui.model.ai import AiChoice
from compliance_agent.gui.runner import Runner, is_retryable_error
from compliance_agent.gui.screens.placeholder import PlaceholderScreen
from compliance_agent.gui.widgets import (
    APP_NAME,
    BG,
    BLUE,
    LINE,
    MUTED,
    PANEL,
    SIDE,
    LogPane,
    Tooltip,
    heading,
    modal,
    muted,
    px,
    tag,
)
from compliance_agent.paths import DataPaths, default_data_dir, resolve_data_dir
from compliance_agent.services.categories import CategoryStatus, category_status, list_category_statuses
from compliance_agent.services.init_cmd import GuiStartupState, init_data_folder, prepare_gui_startup
from compliance_agent.services.models import ModelProfileEntry, list_ai_models
from compliance_agent.services.projects import export_redacted_pdf, unmapped_documents
from compliance_agent.ui import UserError

ICON_PATH = Path(__file__).with_name("icon.ico")


def _fallback_error_log() -> Path:
    return Path(tempfile.gettempdir()) / "compliance_agent_gui_errors.log"


def write_error_log(log_path: Path, details: str) -> None:
    """Append an unexpected GUI traceback to ``log_path`` (outside the git repo)."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"---- {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n{details}\n")
    except OSError:
        pass


class FirstStartDialog(tk.Toplevel):
    """Modal first-start wizard asking where to store the external Compliance Agent data folder."""

    def __init__(
        self,
        parent: tk.Misc,
        initial_dir: Path,
        *,
        location_file: Path | None = None,
        save_location_file: bool = True,
    ) -> None:
        super().__init__(parent)
        self.title(f"{APP_NAME} – Choose Data Folder")
        # Only attach as transient when parent is viewable; on Windows a transient
        # Toplevel of a withdrawn root stays hidden and blocks modal()'s wait_visibility().
        if parent.winfo_viewable():
            self.transient(parent)
        self.configure(bg=PANEL, padx=18, pady=16)
        self.resizable(False, False)
        self.location_file = location_file
        self.save_location_file = save_location_file
        self.chosen_dir: Path | None = None

        heading(self, "Welcome to Compliance Agent", size=14).pack(anchor="w")
        muted(
            self,
            "Choose a folder on this PC for your database, settings, datasheets, client documents, "
            "exports, and logs. Keep it outside OneDrive or cloud-sync folders so the database is never locked.",
            wrap=520,
        ).pack(anchor="w", pady=(6, 12))

        row = tk.Frame(self, bg=PANEL)
        row.pack(fill="x", pady=(0, 8))
        row.columnconfigure(0, weight=1)
        self.dir_var = tk.StringVar(value=str(initial_dir))
        ttk.Entry(row, textvariable=self.dir_var, width=56).grid(row=0, column=0, sticky="we")
        ttk.Button(row, text="Browse…", command=self._browse).grid(row=0, column=1, padx=(8, 0))

        self.warn_label = tk.Label(
            self,
            text="",
            bg=PANEL,
            fg="#7a4300",
            anchor="w",
            justify="left",
            wraplength=px(520),
        )
        self.warn_label.pack(fill="x", pady=(0, 8))
        self.dir_var.trace_add("write", lambda *_a: self._check_path_hint())
        self._check_path_hint()

        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(6, 0))
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side="right")
        ttk.Button(btns, text="Create / Use Folder", command=self._confirm).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.deiconify()
        modal(self)

    def _browse(self) -> None:
        picked = filedialog.askdirectory(
            parent=self,
            title="Choose Compliance Agent Data Folder",
            initialdir=self.dir_var.get().strip() or str(default_data_dir().parent),
        )
        if picked:
            self.dir_var.set(picked)

    def _check_path_hint(self) -> None:
        raw = self.dir_var.get().strip()
        if raw and model.is_onedrive_path(raw):
            self.warn_label.configure(
                text="Warning: this path looks like a OneDrive folder. OneDrive syncing can lock the SQLite database."
            )
        else:
            self.warn_label.configure(text="")

    def _cancel(self) -> None:
        self.chosen_dir = None
        self.destroy()

    def _confirm(self) -> None:
        raw = self.dir_var.get().strip()
        if not raw:
            messagebox.showwarning(APP_NAME, "Choose a folder path first.", parent=self)
            return
        candidate = Path(raw).expanduser().resolve()
        if model.is_onedrive_path(candidate):
            proceed = messagebox.askyesno(
                APP_NAME,
                f"{candidate}\n\nappears to be inside OneDrive, which can lock SQLite database files.\n\n"
                "Use this folder anyway?",
                icon="warning",
                default="no",
                parent=self,
            )
            if not proceed:
                return
        try:
            init_data_folder(
                candidate,
                save_location_file=self.save_location_file,
                location_file=self.location_file,
            )
        except (UserError, OSError) as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.chosen_dir = candidate
        self.destroy()


def choose_first_start_folder(
    initial_dir: Path | str | None = None,
    *,
    location_file: Path | None = None,
    save_location_file: bool = True,
) -> Path | None:
    """Show the modal first-start folder picker and return the initialized path (or None if cancelled)."""
    root = tk.Tk()
    root.withdraw()
    widgets.SCALE = max(1.0, root.winfo_fpixels("1i") / 96.0)
    default_target = (
        resolve_data_dir(initial_dir, location_file=location_file)
        if initial_dir is not None
        else default_data_dir()
    )
    dlg = FirstStartDialog(
        root,
        default_target,
        location_file=location_file,
        save_location_file=save_location_file,
    )
    root.wait_window(dlg)
    chosen = dlg.chosen_dir
    root.destroy()
    return chosen


class App(tk.Tk):
    """Main Compliance Agent v2 desktop application shell."""

    AUTO_OPEN = ("preview", "compare", "eval", "golden")
    SCREEN_OF = {"library": "review"}

    def __init__(
        self,
        startup: GuiStartupState,
        *,
        location_file: Path | None = None,
    ) -> None:
        super().__init__()
        self.startup = startup
        self.paths: DataPaths = startup.paths
        self.settings: Settings = startup.settings
        self.location_file = location_file
        self.error_log_path = self.paths.logs / "gui" / "gui_errors.log"

        widgets.SCALE = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self.title(APP_NAME)

        self.state = model.load_state(self.paths.gui_state)
        self._apply_window_geometry()
        self.configure(bg=BG)
        if ICON_PATH.is_file():
            try:
                self.iconbitmap(default=str(ICON_PATH))
            except tk.TclError:
                pass

        self._style()
        widgets.install_wheel(self)
        self._menu()

        self.bold = tkfont.nametofont("TkDefaultFont").copy()
        self.bold.configure(weight="bold")

        self.project: dict[str, Any] | None = None
        self.making_new = False
        self.current: str | None = None
        self.shown: str | None = None
        self.screens: dict[str, widgets.Screen] = {}
        self._reads: list[tuple[Callable[[Any], Any], Callable[[Any], None]]] = []
        self._category_statuses: list[CategoryStatus] = []
        self._pending_ticks: dict[tuple[str, str], tuple[dict[int, bool], list[str]]] = {}

        self.runner = Runner(self.after, self)
        self.reader = Runner(self.after, self)
        self.report_callback_exception = self._callback_error
        self.protocol("WM_DELETE_WINDOW", self._close)

        self._build()
        self.show("start")
        self.refresh_status()
        self._ai_tip()
        self.refresh_models()
        self.log(
            f"Ready. Data folder: {self.paths.root} (DB v{startup.schema_version}). "
            "Excel files must be closed while exporting."
        )

    def _connected_monitors(self) -> list[tuple[int, int, int, int]]:
        areas = widgets.win32_all_monitor_work_areas()
        if areas:
            return areas
        return [(0, 0, self.winfo_screenwidth(), self.winfo_screenheight())]

    def _apply_window_geometry(self) -> None:
        monitors = self._connected_monitors()
        pl, pt, pr, pb = monitors[0]
        sw, sh = max(1, pr - pl), max(1, pb - pt)
        w, h = min(px(1280), int(sw * 0.94)), min(px(800), int(sh * 0.86))
        self.minsize(min(px(1000), w), min(px(600), h))
        saved_geom = str(self.state.get("geometry") or "").strip()
        target_geom = model.resolve_window_geometry(saved_geom, monitors, w, h)
        try:
            self.geometry(target_geom)
        except tk.TclError:
            self.geometry(f"{w}x{h}+{pl + (sw - w) // 2}+{pt + max(0, (sh - h) // 3)}")

    def set_pending_ticks(
        self,
        category: str,
        project_name: str,
        ticks: dict[int, bool],
        ticked_models: Sequence[str],
    ) -> None:
        """Record latest in-flight product ticks until the background DB write finishes (EE-06)."""
        self._pending_ticks[(category, project_name)] = (dict(ticks), list(ticked_models))

    def clear_pending_ticks(self, category: str, project_name: str, expected_ticks: dict[int, bool]) -> None:
        cur = self._pending_ticks.get((category, project_name))
        if cur is not None and cur[0] == expected_ticks:
            self._pending_ticks.pop((category, project_name), None)

    def pending_ticks_for(self, category: str, project_name: str) -> tuple[dict[int, bool], list[str]] | None:
        cur = self._pending_ticks.get((category, project_name))
        return (dict(cur[0]), list(cur[1])) if cur is not None else None

    def _style(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        base = tkfont.nametofont("TkDefaultFont")
        style.configure("Treeview", rowheight=int(base.metrics("linespace") * 1.6))
        style.configure("Treeview.Heading", font=(base.actual("family"), base.actual("size"), "bold"))

    def _repo_root(self) -> Path:
        return Path(__file__).resolve().parents[3]

    def _menu(self) -> None:
        bar = tk.Menu(self)
        settings_menu = tk.Menu(bar, tearoff=0)
        settings_menu.add_command(label="Settings…", command=self.open_settings_dialog)
        settings_menu.add_command(label="Set API key…", command=self.open_key_dialog)
        settings_menu.add_command(label="AI model per task…", command=self.open_task_models)
        settings_menu.add_command(label="Change data folder…", command=self.choose_and_switch_data_folder)
        settings_menu.add_separator()
        settings_menu.add_command(label="Open data folder", command=lambda: self.open_path(self.paths.root))
        bar.add_cascade(label="Settings", menu=settings_menu)

        help_menu = tk.Menu(bar, tearoff=0)
        repo_root = self._repo_root()
        doc_pages = (
            ("README.md", "User guide"),
            ("docs/guides/setup.md", "Setup"),
            ("docs/guides/how-it-works.md", "How it works"),
            ("docs/guides/limitations.md", "Limitations"),
        )
        added = 0
        for rel, label in doc_pages:
            target = repo_root / rel
            if target.is_file():
                help_menu.add_command(label=label, command=lambda p=target: self.open_path(p))
                added += 1
        if added == 0:
            help_menu.add_command(label="Open data folder", command=lambda: self.open_path(self.paths.root))
        bar.add_cascade(label="Help", menu=help_menu)
        self.configure(menu=bar)

    def _load_categories(self) -> list[str]:
        try:
            self._category_statuses = list_category_statuses(
                data_dir=self.paths.root,
                location_file=self.location_file,
            )
        except Exception as exc:  # noqa: BLE001
            self._category_statuses = []
            self.log(f"Could not read categories: {exc}", style="error")
        return [s.category.slug for s in self._category_statuses]

    def _build(self) -> None:
        bar = tk.Frame(self, bg="#fafafa", highlightbackground=LINE, highlightthickness=1, padx=16, pady=8)
        bar.pack(side="top", fill="x")

        cats = self._load_categories()
        tk.Label(bar, text="Category", bg="#fafafa").pack(side="left")
        remembered = str(self.state.get("category") or "")
        start_cat = remembered if remembered in cats else (cats[0] if cats else "")
        self.cat_var = tk.StringVar(value=start_cat)
        self._last_cat = start_cat
        self.cat_box = ttk.Combobox(
            bar,
            textvariable=self.cat_var,
            values=cats + [model.NEW_CATEGORY],
            state="readonly",
            width=16,
        )
        self.cat_box.pack(side="left", padx=(6, 12))
        self.cat_box.bind("<<ComboboxSelected>>", lambda _e: self._category_chosen())

        entries = list_ai_models(
            self.settings,
            include_mock=bool(self.state.get("show_mock")),
            check_local=False,
        )
        self.ai_choices: list[AiChoice] = model.ai_model_choices(entries)
        start_ai = model.pick_ai_choice(
            self.ai_choices,
            str(self.state.get("profile") or ""),
            str(self.state.get("model") or ""),
            self.settings.default_profile,
        )
        tk.Label(bar, text="AI model", bg="#fafafa").pack(side="left")
        self.profile_var = tk.StringVar(value=start_ai.label if start_ai else "")
        self.ai_box = ttk.Combobox(
            bar,
            textvariable=self.profile_var,
            values=[c.label for c in self.ai_choices],
            state="readonly",
            width=30,
        )
        self.ai_box.pack(side="left", padx=(6, 2))
        self.ai_box.bind("<<ComboboxSelected>>", lambda _e: self.save_state())
        self.ai_tip = Tooltip(self.ai_box)
        refresh_btn = ttk.Button(bar, text="↻", width=3, command=self.refresh_models)
        refresh_btn.pack(side="left", padx=(0, 12))
        Tooltip(refresh_btn, "List installed local (Ollama) models again")

        # Pack status badges before the right-aligned project name so badges never clip first (G-06).
        self.tags = tk.Frame(bar, bg="#fafafa")
        self.tags.pack(side="left")
        self.project_label = tk.Label(bar, text="No project open", bg="#fafafa", fg=MUTED)
        self.project_label.pack(side="right", padx=(8, 0))
        self.project_tip = Tooltip(self.project_label)

        self.split = ttk.PanedWindow(self, orient="vertical")
        self.split.pack(fill="both", expand=True)
        upper_wrap = tk.Frame(self.split, bg=BG)
        bottom = tk.Frame(self.split, bg=PANEL, highlightbackground=LINE, highlightthickness=1)

        ctl = tk.Frame(bottom, bg=PANEL, padx=10, pady=4)
        ctl.pack(fill="x")
        self.state_label = tk.Label(ctl, text="Ready", bg=PANEL, fg=MUTED, width=46, anchor="w")
        self.state_label.pack(side="left")
        self.pbar = ttk.Progressbar(ctl, length=px(260), mode="determinate", maximum=100)
        self.pbar.pack(side="left", padx=8)
        self.stop_btn = ttk.Button(ctl, text="Stop", command=self._stop, state="disabled")
        self.stop_btn.pack(side="left")
        self.files_btn = ttk.Menubutton(ctl, text="Files from the last run", state="disabled")
        self.files_menu = tk.Menu(self.files_btn, tearoff=0)
        self.files_btn["menu"] = self.files_menu
        self.files_btn.pack(side="right")
        ttk.Button(ctl, text="Clear log", command=lambda: self.logpane.clear()).pack(side="right", padx=8)
        self.logpane = LogPane(bottom, height=5)
        self.logpane.pack(fill="both", expand=True)

        body = tk.Frame(upper_wrap, bg=BG)
        body.pack(fill="both", expand=True)
        self.split.add(upper_wrap, weight=5)
        self.split.add(bottom, weight=1)

        side = tk.Frame(body, bg=SIDE, width=px(200), highlightbackground=LINE, highlightthickness=1)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.nav: dict[str, tk.Label] = {}
        upper_steps = [s for s in model.STEPS if s[0] not in model.LOWER_STEPS]
        lower_steps = [s for s in model.STEPS if s[0] in model.LOWER_STEPS]
        tk.Frame(side, bg=SIDE, height=10).pack(side="top")
        for key, label, _ in upper_steps:
            self._nav_item(side, key, label, "top")
        for key, label, _ in reversed(lower_steps):
            self._nav_item(side, key, label, "bottom")

        self.main_area = tk.Frame(body, bg=BG, padx=24, pady=20)
        self.main_area.pack(side="left", fill="both", expand=True)

        saved_sash = self.state.get("sash_y")
        if isinstance(saved_sash, int) and saved_sash > 100:
            self.after_idle(lambda y=saved_sash: self._restore_sash(y))

    def _restore_sash(self, sash_y: int) -> None:
        try:
            self.split.sashpos(0, sash_y)
        except tk.TclError:
            pass

    def _nav_item(self, parent: tk.Misc, key: str, label: str, side_pos: str) -> None:
        item = tk.Label(parent, text=label, bg=SIDE, fg="#333333", anchor="w", padx=16, pady=9, cursor="hand2")
        item.pack(side=side_pos, fill="x")  # type: ignore[arg-type]
        item.bind("<Button-1>", lambda _e, k=key: self.show(k))
        self.nav[key] = item

    # ------------------------------------------------------------ screens
    def screen(self) -> widgets.Screen | None:
        return self.screens.get(self.shown) if self.shown else None

    def _target(self, key: str) -> str:
        if key == "project" and self.project and not self.making_new:
            return "requirements"
        return self.SCREEN_OF.get(key, key)

    def new_project(self) -> None:
        self.making_new = True
        self.show("project")

    def show(self, key: str) -> None:
        if key != "project":
            self.making_new = False
        target = self._target(key)
        old = self.screen()
        if old is not None:
            old.pack_forget()
        if target not in self.screens:
            self.screens[target] = self._build_screen(target)
        screen = self.screens[target]
        screen.pack(fill="both", expand=True)
        self.current, self.shown = key, target
        if target == "review" and hasattr(screen, "select_tab"):
            screen.select_tab("library" if key == "library" else "specs")  # type: ignore[attr-defined]
        for k, item in self.nav.items():
            on = k == key
            item.configure(
                bg=PANEL if on else SIDE,
                fg=BLUE if on else "#333333",
                font=self.bold if on else "TkDefaultFont",
            )
        self._set_title()
        screen.refresh()

    def open_review_specs(self, model_name: str = "") -> None:
        """Open Review → Product specs, pre-filtered to ``model_name`` when provided."""
        self.show("review")
        scr = self.screen()
        if scr is not None and hasattr(scr, "open_specs_for_model"):
            scr.open_specs_for_model(model_name)  # type: ignore[attr-defined]

    def _build_screen(self, target: str) -> widgets.Screen:
        # Screens are registered step by step in Steps 7.2–7.8; unbuilt ones use PlaceholderScreen.
        if target == "start":
            from compliance_agent.gui.screens.start import StartScreen

            return StartScreen(self.main_area, self)
        if target == "project":
            from compliance_agent.gui.screens.new_project import NewProjectScreen

            return NewProjectScreen(self.main_area, self)
        if target == "requirements":
            from compliance_agent.gui.screens.requirements import RequirementsScreen

            return RequirementsScreen(self.main_area, self)
        if target == "new_category":
            from compliance_agent.gui.screens.new_category import NewCategoryScreen

            return NewCategoryScreen(self.main_area, self)
        if target == "products":
            from compliance_agent.gui.screens.products import ProductsScreen

            return ProductsScreen(self.main_area, self)
        if target == "review":
            from compliance_agent.gui.screens.review import ReviewScreen

            return ReviewScreen(self.main_area, self)
        if target == "rank":
            from compliance_agent.gui.screens.rank import RankScreen

            return RankScreen(self.main_area, self)
        if target == "advanced":
            from compliance_agent.gui.screens.advanced import AdvancedScreen

            return AdvancedScreen(self.main_area, self)
        return PlaceholderScreen(self.main_area, self, target)

    def _set_title(self) -> None:
        screen = self.screen()
        parts = [APP_NAME]
        if screen and getattr(screen, "title", ""):
            parts.append(screen.title)
        if self.project:
            parts.append(str(self.project.get("name") or self.project.get("document") or ""))
        self.title(" – ".join(p for p in parts if p))

    def _category_chosen(self) -> None:
        cat = self.cat_var.get()
        if cat == model.NEW_CATEGORY:
            self.cat_var.set(self._last_cat)
            self.show("new_category")
            return
        if not self.select_category(cat, refresh_current=True):
            self.cat_var.set(self._last_cat)

    def select_category(self, slug: str, *, refresh_current: bool = False) -> bool:
        """Switch the active top-bar category if unsaved-changes confirmation succeeds."""
        if slug == self._last_cat:
            return True
        if not self.confirm_discard(f"Change the category to {slug}"):
            return False
        self.cat_var.set(slug)
        self._last_cat = slug
        if self.project and self.project.get("category_slug") != slug:
            name = self.project.get("name") or self.project.get("document") or ""
            self.log(f"Project {name} closed – it belongs to another category.", style="note")
            self.clear_project()
        self.save_state()
        self.refresh_status()
        if refresh_current:
            screen = self.screen()
            if screen:
                screen.refresh()
        return True

    def unsaved_review(self, only: str | None = None) -> str:
        review = self.screens.get("review")
        if not review or not hasattr(review, "unsaved"):
            return ""
        counts = review.unsaved()  # type: ignore[attr-defined]
        if only:
            counts = {k: v for k, v in counts.items() if k == only}
        return model.unsaved_text(counts)

    def confirm_discard(self, action: str, only: str | None = None) -> bool:
        text = self.unsaved_review(only)
        if not text:
            return True
        if not self.ask_yes_no(
            f"{action}? The Review screen has changes that aren't saved ({text}) – they would be lost."
        ):
            return False
        review = self.screens.get("review")
        if review and hasattr(review, "discard"):
            review.discard("client" if only == "Client requirements" else "all")  # type: ignore[attr-defined]
        return True

    def offer_project(self, cat: str) -> None:
        """After marking a Library reviewed, offer to map any waiting redacted documents."""
        data_dir, loc = self.paths.root, self.location_file

        def fn(_ui: Any) -> list[Any]:
            return unmapped_documents(cat, data_dir=data_dir, location_file=loc)

        def done(docs: list[Any] | None) -> None:
            if not docs:
                return
            names = ", ".join(d.name for d in docs[:4]) + (" …" if len(docs) > 4 else "")
            if self.ask_yes_no(
                f"The Library is now reviewed, and {len(docs)} prepared client document(s) ({names}) "
                "are ready to map into a project.\n\nGo to step 1 (Project & requirements) now?"
            ):
                self.new_project()

        self.read(fn, done)

    # ------------------------------------------------------------ remembered state & settings
    def reload_settings(self) -> None:
        """Reload ``settings.toml`` from the active data folder and refresh AI model choices."""
        self.settings = load_settings(self.paths.settings)
        entries = list_ai_models(
            self.settings,
            include_mock=bool(self.state.get("show_mock")),
            check_local=False,
        )
        keep = self.ai_choice
        self.ai_choices = model.ai_model_choices(entries)
        self.ai_box.configure(values=[c.label for c in self.ai_choices])
        picked = model.pick_ai_choice(
            self.ai_choices,
            keep.profile if keep else str(self.state.get("profile") or ""),
            keep.model if keep else str(self.state.get("model") or ""),
            self.settings.default_profile,
        )
        self.profile_var.set(picked.label if picked else "")
        self._ai_tip()
        self.refresh_models()

    def check_api_key(self, profile_name: str | None) -> None:
        """Run one free OpenAI ``models.retrieve`` check in the background."""
        pcfg = self.settings.profiles.get(profile_name or "")
        if pcfg is None:
            return

        def fn(_ui: Any) -> tuple[bool, str]:
            from compliance_agent.llm.providers import ProviderError, check_key

            try:
                return True, check_key(pcfg)
            except ProviderError as exc:
                return False, str(exc)
            except ImportError:
                return False, "The openai package isn't installed in this Python."

        def done(res: tuple[bool, str]) -> None:
            good, text = res
            self.log(text, style="note" if good else "error")
            (self.info if good else self.warn)(text)

        self.read(fn, done)

    def choose_and_switch_data_folder(self, parent: tk.Misc | None = None) -> bool:
        """Prompt for another data folder, confirm, update ``location.toml``, and reload the window."""
        if self.runner.busy:
            self.info("Wait for the current step to finish before changing the data folder.")
            return False
        owner = parent or self
        picked = filedialog.askdirectory(
            parent=owner,
            title="Choose Compliance Agent Data Folder",
            initialdir=str(self.paths.root.parent),
        )
        if not picked:
            return False
        try:
            plan = model.plan_data_folder_switch(self.paths.root, picked)
        except UserError as exc:
            messagebox.showinfo(APP_NAME, str(exc), parent=owner)
            return False

        if plan.is_onedrive:
            proceed = messagebox.askyesno(
                APP_NAME,
                f"{plan.target_dir}\n\nappears to be inside OneDrive, which can lock SQLite database files.\n\n"
                "Use this folder anyway?",
                icon="warning",
                default="no",
                parent=owner,
            )
            if not proceed:
                return False

        if not messagebox.askyesno(APP_NAME, plan.summary, parent=owner):
            return False
        return self.switch_data_folder(plan.target_dir)

    def switch_data_folder(self, new_dir: Path) -> bool:
        """Initialize/open ``new_dir``, persist ``location.toml``, and reload window state."""
        if self.runner.busy:
            self.info("Wait for the current step to finish before changing the data folder.")
            return False
        if not self.confirm_discard("Switch data folder"):
            return False
        req = self.screens.get("requirements")
        if (
            req is not None
            and getattr(req, "has_unsaved", lambda: False)()
            and not self.ask_yes_no(
                "Switch data folder? The requirements being edited on step 1 aren't saved – they would be lost."
            )
        ):
            return False

        try:
            self.state["geometry"] = self.geometry()
            self.state["sash_y"] = int(self.split.sashpos(0))
        except tk.TclError:
            pass
        self.save_state()

        try:
            init_data_folder(new_dir, save_location_file=True, location_file=self.location_file)
            startup = prepare_gui_startup(new_dir, location_file=self.location_file)
        except (UserError, OSError) as exc:
            self.warn(str(exc))
            return False

        self.startup = startup
        self.paths = startup.paths
        self.settings = startup.settings
        self.error_log_path = self.paths.logs / "gui" / "gui_errors.log"
        self.state = model.load_state(self.paths.gui_state)

        self.clear_project()
        for scr in self.screens.values():
            scr.destroy()
        self.screens.clear()
        self.shown = None

        self.refresh_categories()
        self.reload_settings()
        self.show(self.current or "start")
        self.log(f"Switched data folder to {self.paths.root} (DB v{startup.schema_version}).", style="note")
        return True

    def save_state(self) -> None:
        c = self.ai_choice
        self.state["category"] = self.category
        self.state["profile"] = self.profile
        self.state["model"] = c.model if c else ""
        self._ai_tip()
        model.save_state(self.paths.gui_state, self.state)

    def unticked(self, cat: str | None = None) -> list[str]:
        """Return remembered unticked product model names for ``cat`` (default: active category)."""
        slug = cat if cat is not None else self.category
        mapping = self.state.get("unticked")
        if not isinstance(mapping, dict):
            return []
        vals = mapping.get(slug)
        return [str(v) for v in vals] if isinstance(vals, list) else []

    def set_unticked(self, models: Sequence[str], cat: str | None = None) -> None:
        """Persist unticked product model names for ``cat`` in ``gui_state.json``."""
        slug = cat if cat is not None else self.category
        if not slug or slug == model.NEW_CATEGORY:
            return
        mapping = self.state.get("unticked")
        if not isinstance(mapping, dict):
            mapping = {}
            self.state["unticked"] = mapping
        mapping[slug] = [str(m) for m in models]
        self.save_state()

    def refresh_categories(self, select_slug: str | None = None) -> None:
        cats = self._load_categories()
        self.cat_box.configure(values=cats + [model.NEW_CATEGORY])
        chosen = select_slug if select_slug and select_slug in cats else self.category
        if chosen not in cats:
            chosen = cats[0] if cats else ""
        if self.project and chosen and self.project.get("category_slug") != chosen:
            self.clear_project()
        self.cat_var.set(chosen)
        self._last_cat = chosen
        self.save_state()
        self.refresh_status()

    # ------------------------------------------------------------ AI model (top bar + per-task)
    def refresh_models(self) -> None:
        settings = self.settings
        show_mock = bool(self.state.get("show_mock"))
        self.read(
            lambda _ui: list_ai_models(settings, include_mock=show_mock, check_local=True),
            self._models_loaded,
        )

    def _models_loaded(self, entries: list[ModelProfileEntry]) -> None:
        keep = self.ai_choice
        self.ai_choices = model.ai_model_choices(entries)
        self.ai_box.configure(values=[c.label for c in self.ai_choices])
        picked = model.pick_ai_choice(
            self.ai_choices,
            keep.profile if keep else None,
            keep.model if keep else None,
            self.settings.default_profile,
        )
        self.profile_var.set(picked.label if picked else "")
        self._ai_tip()
        errs = [e.error for e in entries if e.error]
        if errs:
            self.log(
                f"Local models: {errs[0]} – only the configured local model is listed (↻ to try again).",
                style="note",
            )

    def _ai_tip(self) -> None:
        c = self.ai_choice
        tip = getattr(self, "ai_tip", None)
        if tip is None:
            return
        if c is not None:
            tip.text = (
                "Local model on this laptop – not validated: check its results with eval / compare before trusting it (D10)."
                if c.local
                else "Cloud model – client documents go to it only redacted."
            )
        else:
            tip.text = ""
        per = model.task_overrides_text(self.state.get("task_models"), self.ai_choices)  # type: ignore[arg-type]
        if per:
            tip.text += ("\n\n" + per) if tip.text else per

    def open_settings_dialog(self) -> None:
        try:
            from compliance_agent.gui.screens.settings import SettingsDialog
        except ImportError:
            self.info("The Settings screen arrives in Step 7.1.")
            return
        SettingsDialog(self)

    def open_key_dialog(self) -> None:
        try:
            from compliance_agent.gui.dialogs import ApiKeyDialog
        except ImportError:
            self.info("The API Key dialog arrives in Step 7.1.")
            return
        ApiKeyDialog(self)

    def open_task_models(self) -> None:
        def ok(result: dict[str, dict[str, str] | None]) -> None:
            self.state["task_models"] = {t: v for t, v in result.items() if v}
            self.save_state()
            text = model.task_overrides_text(self.state["task_models"], self.ai_choices)  # type: ignore[arg-type]
            self.log(
                text.replace("\n", " · ") if text else "Every task uses the top bar's AI model.",
                style="note",
            )

        widgets.TaskModelsDialog(
            self,
            self.ai_choices,
            self.state.get("task_models") or {},  # type: ignore[arg-type]
            ok,
        )

    def task_choice(self, task: str) -> AiChoice | None:
        return model.task_choice(
            task,
            self.state.get("task_models"),  # type: ignore[arg-type]
            self.ai_choices,
            self.ai_choice,
        )

    def task_ai(self, task: str) -> tuple[str, str | None]:
        c = self.task_choice(task)
        if c is None:
            return self.profile, self.ai_model
        return c.profile, (c.model if c.model != c.configured else None)

    def redaction_llm(self) -> dict[str, Any]:
        """Options for ``redact_client_pdfs`` / ``new_category`` when a local redaction helper is set."""
        c = self.task_choice("redaction")
        return {"use_llm": True, "profile": c.profile, "model": c.model} if c and c.local else {}

    @property
    def ai_choice(self) -> AiChoice | None:
        label = self.profile_var.get()
        return next((c for c in getattr(self, "ai_choices", []) if c.label == label), None)

    @property
    def ai_model(self) -> str | None:
        c = self.ai_choice
        return c.model if c and c.model != c.configured else None

    @property
    def category(self) -> str:
        return self.cat_var.get()

    @property
    def profile(self) -> str:
        c = self.ai_choice
        return c.profile if c else self.settings.default_profile

    # ------------------------------------------------------------ status & project
    def refresh_status(self) -> None:
        cat = self.category
        if not cat or cat == model.NEW_CATEGORY:
            self._show_status(None)
            return
        data_dir, loc = self.paths.root, self.location_file
        self.read(lambda _ui: category_status(cat, data_dir=data_dir, location_file=loc), self._show_status)

    def _show_status(self, st: CategoryStatus | None) -> None:
        for w in self.tags.winfo_children():
            w.destroy()
        for text, kind in model.status_tags(st):
            tag(self.tags, text, kind).pack(side="left", padx=4)

    def set_project(self, row: dict[str, Any], quiet: bool = False) -> None:
        label = str(row.get("name") or row.get("document") or "")
        if (
            self.project
            and self.project.get("id") != row.get("id")
            and not self.confirm_discard(f"Open {label}", only="Client requirements")
        ):
            return
        req = self.screens.get("requirements")
        if (
            req is not None
            and getattr(req, "has_unsaved", lambda: False)()
            and self.project
            and self.project.get("id") != row.get("id")
        ):
            if not self.ask_yes_no(
                f"Open {label}? The requirements being edited on step 1 aren't saved – they would be lost."
            ):
                return
            if hasattr(req, "_stop_edit"):
                req._stop_edit()  # type: ignore[attr-defined]
        self.project = row
        self.project_label.configure(text=model.project_bar_text(label), fg="#333333")
        cat_label = row.get("category") or row.get("category_slug") or ""
        stage = row.get("stage") or ""
        self.project_tip.text = f"{label}\n{cat_label} – {stage}"
        self._set_title()
        cat_slug = str(row.get("category_slug") or "")
        if cat_slug and cat_slug != self.category:
            self.cat_var.set(cat_slug)
            self._last_cat = cat_slug
            self.save_state()
            self.refresh_status()
        if not quiet:
            self.log(f"Current project: {label} ({cat_label}) – {stage}.", style="note")

    def clear_project(self) -> None:
        self.project = None
        self.project_label.configure(text="No project open", fg=MUTED)
        self.project_tip.text = ""
        self._set_title()

    # ------------------------------------------------------------ running tasks & view protocol
    def read(self, fn: Callable[[Any], Any], on_done: Callable[[Any], None]) -> None:
        self._reads.append((fn, on_done))
        self._next_read()

    def _next_read(self) -> None:
        if self._reads and not self.reader.busy:
            fn, on_done = self._reads.pop(0)
            self.reader.start("Reading data", fn, on_done, can_retry=False, quiet=True)
        if self._reads:
            self.after(200, self._next_read)

    def run_task(self, label: str, fn: Callable[[Any], Any], on_done: Callable[[Any], None] | None = None) -> bool:
        if not self.runner.start(label, fn, on_done):
            self.info("Another step is still running – wait for it to finish, or press Stop.")
            return False
        return True

    def export_redacted(self, row: dict | None) -> None:
        """Export the redacted PDF (or sent text) and bookkeeping record for ``row``."""
        if not row:
            return
        if model.is_typed(row):
            self.info(model.TYPED_NOTHING_SENT)
            return
        if model.is_product_target(row):
            self.info(model.PRODUCT_TARGET_NOTHING_SENT)
            return
        is_text = row.get("source") == "text"
        doc_label = str(row.get("document") or row.get("name") or "document")
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Export what was sent",
            defaultextension=".txt" if is_text else ".pdf",
            filetypes=[("Text", "*.txt")] if is_text else [("PDF", "*.pdf")],
            initialfile=model.redacted_export_name(doc_label, text=is_text),
        )
        if not path:
            return

        data_dir, loc = self.paths.root, self.location_file
        slug, name = str(row["category_slug"]), str(row["name"])

        def fn(_ui: Any) -> Any:
            return export_redacted_pdf(
                slug,
                name,
                path,
                data_dir=data_dir,
                location_file=loc,
            )

        def done(res: Any) -> None:
            rec_note = f"  (record: {res.record_file.name})" if res.record_file else ""
            self.log(f"Redacted document exported: {res.exported_file}{rec_note}", style="note")
            self.file("sent text" if is_text else "redacted PDF", res.exported_file)
            if res.record_file:
                self.file("record", res.record_file)

        self.run_task("Export the redacted PDF", fn, done)

    def _stop(self) -> None:
        self.runner.stop()
        self.log("Stop requested – the item in progress finishes first, then the run stops.", style="note")
        self.stop_btn.configure(state="disabled")

    def log(self, text: str, end: str = "\n", style: str | None = None) -> None:
        self.logpane.add(str(text), end, style)

    def progress(self, done: int, total: int, label: str = "") -> None:
        if total:
            self.progress_bar(100.0 * done / total)
        self.state_label.configure(text=model.progress_text(done, total, label)[:60])

    def progress_bar(self, value: float) -> None:
        self.pbar.configure(value=value)

    def file(self, kind: str, path: Any) -> None:
        p = Path(path)
        self.files_menu.add_command(label=f"{kind}: {p.name}", command=lambda target=p: self.open_path(target))
        self.files_btn.configure(state="normal")
        if kind in self.AUTO_OPEN:
            self.log(f"Opening the {kind}: {p.name}", style="note")
            self.open_path(p)

    def busy(self, on: bool, label: str) -> None:
        if on:
            self.files_menu.delete(0, "end")
            self.files_btn.configure(state="disabled")
            self.progress_bar(0)
            self.stop_btn.configure(state="normal")
            self.state_label.configure(text=f"Running: {label}"[:60])
            self.log(f"▶ {label}", style="note")
        else:
            self.stop_btn.configure(state="disabled")
            self.state_label.configure(text="Ready")
            self.progress_bar(0)
            self.log(f"■ {label} – finished.", style="note")
            self.refresh_status()
            screen = self.screen()
            if screen:
                screen.refresh()

    def ask_yes_no(self, question: str) -> bool:
        return messagebox.askyesno(APP_NAME, question, parent=self)

    def user_error(self, message: str, can_retry: bool) -> bool:
        self.log(message, style="error")
        if can_retry and is_retryable_error(message):
            return messagebox.askretrycancel(APP_NAME, message, parent=self)
        self.warn(message)
        return False

    def error(self, summary: str, details: str) -> None:
        self.log(summary, style="error")
        self.log(details.rstrip(), style="error")
        write_error_log(self.error_log_path, f"{summary}\n{details}")
        messagebox.showerror(
            APP_NAME,
            f"{summary}\n\nThe details are in the log at the bottom of the window and in {self.error_log_path}.",
            parent=self,
        )

    def info(self, message: str) -> None:
        messagebox.showinfo(APP_NAME, message, parent=self)

    def warn(self, message: str) -> None:
        messagebox.showwarning(APP_NAME, message, parent=self)

    def open_path(self, path: Path | str | None) -> None:
        p = Path(path) if path else None
        if not p or not p.exists():
            self.info(f"Not found:\n{p}")
            return
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(p))
            else:
                subprocess.Popen(["xdg-open", str(p)])
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Couldn't open {p}:\n{exc}", parent=self)

    def _callback_error(self, exc: Any, val: Any, tb: Any) -> None:
        self.error("The window hit an unexpected error.", "".join(traceback.format_exception(exc, val, tb)))

    def _close(self) -> None:
        if self.runner.busy and not self.ask_yes_no(
            f"“{self.runner.label}” is still running. Close anyway? A file being written may be left incomplete."
        ):
            return
        if not self.confirm_discard("Close the window"):
            return
        req = self.screens.get("requirements")
        if (
            req is not None
            and getattr(req, "has_unsaved", lambda: False)()
            and not self.ask_yes_no(
                "Close the window? The requirements being edited on step 1 aren't saved – they would be lost."
            )
        ):
            return
        try:
            self.state["geometry"] = self.geometry()
            self.state["sash_y"] = int(self.split.sashpos(0))
        except tk.TclError:
            pass
        self.save_state()
        self.destroy()


def _dpi_aware() -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def main(
    data_dir: Path | str | None = None,
    *,
    location_file: Path | None = None,
) -> int:
    """Launch the Compliance Agent desktop window (showing the first-start picker if uninitialized)."""
    _dpi_aware()
    err_log = _fallback_error_log()
    try:
        chosen_dir: Path | str | None = data_dir
        if model.needs_first_start(data_dir, location_file=location_file):
            # CR-05: explicit --data-dir launches should not overwrite the user's saved location.toml.
            picked = choose_first_start_folder(
                data_dir,
                location_file=location_file,
                save_location_file=(data_dir is None),
            )
            if picked is None:
                return 0
            chosen_dir = picked

        startup = prepare_gui_startup(chosen_dir, location_file=location_file)
        err_log = startup.paths.logs / "gui" / "gui_errors.log"
        app = App(startup, location_file=location_file)
    except Exception as exc:
        details = traceback.format_exc()
        write_error_log(err_log, f"Startup failed\n{details}")
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(APP_NAME, f"The window couldn't start:\n{exc}\n\nDetails: {err_log}")
            root.destroy()
        except Exception:
            pass
        return 1
    app.mainloop()
    return 0
