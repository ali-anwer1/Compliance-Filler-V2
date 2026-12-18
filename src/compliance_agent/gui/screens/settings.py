"""Settings dialog: data folder switcher, AI profiles, verification, and local PDF redaction."""

from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

from compliance_agent.config import save_settings
from compliance_agent.gui import model
from compliance_agent.gui.model.settings import SettingsFormInput
from compliance_agent.gui.widgets import (
    APP_NAME,
    BG,
    LINE,
    PANEL,
    Panel,
    ScrollPage,
    heading,
    modal,
    muted,
    px,
)
from compliance_agent.ui import UserError

_SAME_AS_RUN = "(Same as run)"
_NO_REDACT_AI = "(None)"


class SettingsDialog(tk.Toplevel):
    """Modal Settings dialog editing ``settings.toml``, ``gui_state.json``, and active data folder."""

    def __init__(self, app: Any) -> None:
        super().__init__(app)
        self.app = app
        self.title("Settings")
        self.transient(app)
        self.configure(bg=BG)

        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(px(760), int(sw * 0.88)), min(px(680), int(sh * 0.84))
        self.geometry(f"{w}x{h}")
        self.minsize(min(px(620), w), min(px(500), h))

        self.page = ScrollPage(self, bg=BG)
        self.page.pack(fill="both", expand=True, padx=14, pady=(12, 8))

        self.data_dir_var = tk.StringVar()
        self.default_profile_var = tk.StringVar()
        self.cloud_ok_var = tk.BooleanVar()
        self.verify_always_var = tk.BooleanVar()
        self.verify_profile_var = tk.StringVar()
        self.show_mock_var = tk.BooleanVar()
        self.drop_images_var = tk.BooleanVar()
        self.redact_llm_var = tk.StringVar()
        self.profile_model_vars: dict[str, tk.StringVar] = {}

        self._build_data_folder_panel()
        self._build_profiles_panel()
        self._build_redaction_panel()

        footer = tk.Frame(self, bg=PANEL, highlightbackground=LINE, highlightthickness=1, padx=14, pady=10)
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(footer, text="Save settings", command=self._save).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self.destroy())
        self._load_from_app()
        modal(self)

    def _build_data_folder_panel(self) -> None:
        card = Panel(self.page.body)
        card.pack(fill="x", pady=(0, 10))
        heading(card, "Data folder").pack(anchor="w")
        muted(
            card,
            "Your SQLite database, settings, datasheets, client documents, exports, cache, and logs live here. "
            "Switching updates location.toml and reloads the window without moving or deleting files in the previous folder.",
            wrap=680,
        ).pack(anchor="w", pady=(3, 8))

        row = tk.Frame(card, bg=PANEL)
        row.pack(fill="x")
        row.columnconfigure(0, weight=1)
        ttk.Entry(row, textvariable=self.data_dir_var, state="readonly").grid(row=0, column=0, sticky="we")
        ttk.Button(row, text="Change data folder…", command=self._change_data_folder).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(row, text="Open folder", command=lambda: self.app.open_path(self.app.paths.root)).grid(
            row=0, column=2, padx=(6, 0)
        )
        ttk.Button(row, text="Restore backup…", command=self._restore_backup).grid(
            row=0, column=3, padx=(6, 0)
        )

    def _build_profiles_panel(self) -> None:
        card = Panel(self.page.body)
        card.pack(fill="x", pady=(0, 10))
        heading(card, "AI profiles & verification").pack(anchor="w")
        muted(
            card,
            "Choose the default profile and model IDs saved in settings.toml. API keys live in Windows Credential Manager.",
            wrap=680,
        ).pack(anchor="w", pady=(3, 8))

        self.profiles_grid = tk.Frame(card, bg=PANEL)
        self.profiles_grid.pack(fill="x")
        self.profiles_grid.columnconfigure(1, weight=1)

        tk.Label(self.profiles_grid, text="Default profile", bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky="w", pady=3
        )
        self.default_prof_box = ttk.Combobox(
            self.profiles_grid,
            textvariable=self.default_profile_var,
            state="readonly",
            width=26,
        )
        self.default_prof_box.grid(row=0, column=1, sticky="w", padx=(10, 0), pady=3)

        self.models_frame = tk.Frame(card, bg=PANEL)
        self.models_frame.pack(fill="x", pady=(6, 4))
        self.models_frame.columnconfigure(1, weight=1)

        ttk.Checkbutton(
            card,
            text="Allow sending redacted client documents to cloud AI (client.cloud_ok)",
            variable=self.cloud_ok_var,
        ).pack(anchor="w", pady=(6, 2))

        verify_row = tk.Frame(card, bg=PANEL)
        verify_row.pack(fill="x", pady=(4, 2))
        ttk.Checkbutton(
            verify_row,
            text="Always run second-pass verifier (verify.always)",
            variable=self.verify_always_var,
        ).pack(side="left")
        tk.Label(verify_row, text="Verifier profile", bg=PANEL).pack(side="left", padx=(16, 6))
        self.verify_prof_box = ttk.Combobox(
            verify_row,
            textvariable=self.verify_profile_var,
            state="readonly",
            width=22,
        )
        self.verify_prof_box.pack(side="left")

        ttk.Checkbutton(
            card,
            text="Show mock test profile in AI model dropdown",
            variable=self.show_mock_var,
        ).pack(anchor="w", pady=(4, 6))

        actions = tk.Frame(card, bg=PANEL)
        actions.pack(fill="x", pady=(4, 0))
        ttk.Button(actions, text="Set API key…", command=self._open_key_dialog).pack(side="left")
        ttk.Button(actions, text="AI model per task…", command=self.app.open_task_models).pack(
            side="left", padx=(8, 0)
        )

    def _build_redaction_panel(self) -> None:
        card = Panel(self.page.body)
        card.pack(fill="x", pady=(0, 4))
        heading(card, "Client PDF redaction").pack(anchor="w")
        muted(
            card,
            "Client documents are always redacted locally before any cloud AI sees them (one name or phrase per line).",
            wrap=680,
        ).pack(anchor="w", pady=(3, 8))

        tk.Label(card, text="Names to always redact", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.names_text = tk.Text(card, height=4, wrap="word", font=("Segoe UI", 9), relief="solid", borderwidth=1)
        self.names_text.pack(fill="x", pady=(2, 8))

        tk.Label(card, text="Terms to keep (never redact)", bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.keep_text = tk.Text(card, height=3, wrap="word", font=("Segoe UI", 9), relief="solid", borderwidth=1)
        self.keep_text.pack(fill="x", pady=(2, 8))

        ttk.Checkbutton(
            card,
            text="Remove images from redacted PDFs (drop_images)",
            variable=self.drop_images_var,
        ).pack(anchor="w", pady=(0, 6))

        llm_row = tk.Frame(card, bg=PANEL)
        llm_row.pack(fill="x")
        tk.Label(llm_row, text="Local redaction helper profile", bg=PANEL).pack(side="left")
        self.redact_llm_box = ttk.Combobox(
            llm_row,
            textvariable=self.redact_llm_var,
            state="readonly",
            width=26,
        )
        self.redact_llm_box.pack(side="left", padx=(10, 0))

    def _rebuild_profile_model_rows(self) -> None:
        for w in self.models_frame.winfo_children():
            w.destroy()
        self.profile_model_vars.clear()
        row_idx = 0
        for name, prof in self.app.settings.profiles.items():
            if prof.provider == "mock":
                continue
            where = "local" if prof.provider == "ollama" else "cloud"
            tk.Label(self.models_frame, text=f"{name} model ({where})", bg=PANEL).grid(
                row=row_idx, column=0, sticky="w", pady=2
            )
            var = tk.StringVar(value=prof.model)
            self.profile_model_vars[name] = var
            ttk.Entry(self.models_frame, textvariable=var, width=42).grid(
                row=row_idx, column=1, sticky="we", padx=(10, 0), pady=2
            )
            row_idx += 1

    def _load_from_app(self) -> None:
        settings = self.app.settings
        show_mock = bool(self.app.state.get("show_mock"))
        self.data_dir_var.set(str(self.app.paths.root))

        prof_names = [
            n for n, p in settings.profiles.items() if p.provider != "mock" or show_mock
        ]
        if settings.default_profile not in prof_names and settings.default_profile in settings.profiles:
            prof_names.append(settings.default_profile)
        self.default_prof_box.configure(values=prof_names)
        self.default_profile_var.set(settings.default_profile)

        self._rebuild_profile_model_rows()

        self.cloud_ok_var.set(bool(settings.client.cloud_ok))
        self.verify_always_var.set(bool(settings.verify.always))
        self.verify_prof_box.configure(values=[_SAME_AS_RUN] + list(settings.profiles))
        self.verify_profile_var.set(settings.verify.profile or _SAME_AS_RUN)
        self.show_mock_var.set(show_mock)

        self.names_text.delete("1.0", "end")
        self.names_text.insert("1.0", model.format_name_lines(settings.redact.names))
        self.keep_text.delete("1.0", "end")
        self.keep_text.insert("1.0", model.format_name_lines(settings.redact.keep))
        self.drop_images_var.set(bool(settings.redact.drop_images))

        locals_only = model.local_profile_names(settings)
        self.redact_llm_box.configure(values=[_NO_REDACT_AI] + locals_only)
        cur_llm = settings.redact.llm_profile
        self.redact_llm_var.set(cur_llm if cur_llm in locals_only else _NO_REDACT_AI)

    def _open_key_dialog(self) -> None:
        from compliance_agent.gui.dialogs import ApiKeyDialog

        ApiKeyDialog(self.app, parent=self)

    def _change_data_folder(self) -> None:
        if self.app.choose_and_switch_data_folder(parent=self):
            self._load_from_app()

    def _restore_backup(self) -> None:
        from compliance_agent.services.init_cmd import restore_database

        if self.app.runner.busy:
            messagebox.showinfo(
                APP_NAME,
                "Wait for the current task to finish before restoring a backup.",
                parent=self,
            )
            return
        picked = filedialog.askopenfilename(
            parent=self,
            title="Choose Compliance Agent Backup",
            initialdir=str(self.app.paths.backups),
            filetypes=[("SQLite backups", "*.db"), ("All files", "*.*")],
        )
        if not picked:
            return
        backup_path = Path(picked)
        proceed = messagebox.askyesno(
            APP_NAME,
            f"Replace your active database:\n{self.app.paths.db}\n\n"
            f"with backup:\n{backup_path}\n\n"
            f"A safety backup of the current database will be saved first.",
            icon="warning",
            default="no",
            parent=self,
        )
        if not proceed:
            return

        def done(ok: bool, _err: str) -> None:
            if ok:
                self.app.switch_data_folder(self.app.paths.root)
                self._load_from_app()

        self.app.run_task(
            f"Restore {backup_path.name}",
            lambda: restore_database(backup_path, data_dir=self.app.paths.root, yes=True),
            done,
        )

    def _save(self) -> None:
        vprof = self.verify_profile_var.get()
        rprof = self.redact_llm_var.get()
        form = SettingsFormInput(
            default_profile=self.default_profile_var.get(),
            cloud_ok=self.cloud_ok_var.get(),
            verify_always=self.verify_always_var.get(),
            verify_profile="" if vprof == _SAME_AS_RUN else vprof,
            redact_names_text=self.names_text.get("1.0", "end"),
            redact_keep_text=self.keep_text.get("1.0", "end"),
            redact_drop_images=self.drop_images_var.get(),
            redact_llm_profile="" if rprof == _NO_REDACT_AI else rprof,
            profile_models={k: v.get() for k, v in self.profile_model_vars.items()},
            show_mock=self.show_mock_var.get(),
        )
        try:
            updated = model.apply_settings_form(self.app.settings, form)
            save_settings(self.app.paths.settings, updated)
        except UserError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.app.state["show_mock"] = form.show_mock
        self.app.save_state()
        self.app.reload_settings()
        self.app.log("Settings saved.", style="note")
        self.destroy()
