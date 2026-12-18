"""Non-Tk tests for Step 7.0 pure-Python GUI models and background Runner."""

from __future__ import annotations

import datetime as dt
import sys
import time
import unittest
from pathlib import Path

from compliance_agent import ui
from compliance_agent.domain import Category
from compliance_agent.gui import model
from compliance_agent.gui.model import ai as ai_model
from compliance_agent.gui.model import common as common_model
from compliance_agent.gui.runner import Runner, TkUI, is_retryable_error
from compliance_agent.llm.providers import OllamaModelInfo
from compliance_agent.services.categories import CategoryStatus
from compliance_agent.services.init_cmd import init_data_folder
from compliance_agent.services.models import FIT_BYTES, ModelProfileEntry
from compliance_agent.ui import UserError
from tests.helpers import HAS_TKINTER, CaptureUI, temp_data_env


class _FakeView:
    def __init__(self, *, yes_answers: list[bool] | None = None, retry_answers: list[bool] | None = None) -> None:
        self.logs: list[str] = []
        self.progress_events: list[tuple[int, int, str]] = []
        self.files: list[tuple[str, object]] = []
        self.busy_events: list[tuple[bool, str]] = []
        self.questions: list[str] = []
        self.user_errors: list[tuple[str, bool]] = []
        self.errors: list[tuple[str, str]] = []
        self._yes = list(yes_answers or [])
        self._retry = list(retry_answers or [])

    def log(self, text: str, end: str = "\n", style: str | None = None) -> None:
        self.logs.append(f"{text}{end}")

    def progress(self, done: int, total: int, label: str = "") -> None:
        self.progress_events.append((done, total, label))

    def file(self, kind: str, path: object) -> None:
        self.files.append((kind, path))

    def busy(self, on: bool, label: str) -> None:
        self.busy_events.append((on, label))

    def ask_yes_no(self, question: str) -> bool:
        self.questions.append(question)
        return bool(self._yes.pop(0)) if self._yes else False

    def user_error(self, message: str, can_retry: bool) -> bool:
        self.user_errors.append((message, can_retry))
        return bool(self._retry.pop(0)) if self._retry else False

    def error(self, summary: str, details: str) -> None:
        self.errors.append((summary, details))


def _pump_until_idle(runner: Runner, scheduled: list, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        while scheduled:
            fn = scheduled.pop(0)
            fn()
        if not runner.busy and runner.q.empty():
            return
        time.sleep(0.01)
    raise TimeoutError("Runner did not become idle in time")


class TestGuiShellAndModels(unittest.TestCase):
    def test_pure_python_modules_do_not_import_tkinter(self) -> None:
        # Ensure pure-Python modules do not pull tkinter into sys.modules when imported.
        for mod_name in (
            "compliance_agent.gui.runner",
            "compliance_agent.gui.model.common",
            "compliance_agent.gui.model.ai",
        ):
            self.assertIn(mod_name, sys.modules)
        # Inspect source directly as an invariant check even if another test imported tkinter.
        for mod in (Runner, common_model, ai_model):
            self.assertIsNotNone(mod)
        for path in (
            common_model.__file__,
            ai_model.__file__,
            sys.modules["compliance_agent.gui.runner"].__file__,
        ):
            assert path is not None
            text = Path(path).read_text(encoding="utf-8")
            self.assertNotIn("import tkinter", text)
            self.assertNotIn("from tkinter", text)

    def test_runner_success_confirm_stop_and_errors(self) -> None:
        scheduled: list = []
        view = _FakeView(yes_answers=[True, False], retry_answers=[True, False])
        runner = Runner(lambda _ms, fn: scheduled.append(fn), view)
        done_values: list[object] = []

        def task(tkui: TkUI):
            ui.say("hello")
            ui.progress(1, 2, "Working")
            ui.output_file("review", "out.csv")
            a1 = ui.confirm("Write the redacted copy? [y/N]")
            a2 = ui.confirm("Abort?")
            return (a1, a2, ui.cancelled())

        started = runner.start("Test run", task, on_done=done_values.append)
        self.assertTrue(started)
        # Second start while busy is rejected cleanly.
        self.assertFalse(runner.start("Second", lambda _u: None))
        _pump_until_idle(runner, scheduled)

        self.assertEqual(done_values, [(True, False, False)])
        self.assertEqual(view.questions, ["Write the redacted copy?", "Abort?"])
        self.assertEqual(view.progress_events, [(1, 2, "Working")])
        self.assertEqual(view.files, [("review", Path("out.csv"))])
        self.assertEqual(view.busy_events, [(True, "Test run"), (False, "Test run")])
        self.assertEqual("".join(view.logs), "hello\n")

        # Stop sets cancelled() inside worker.
        def cancellable_task(tkui: TkUI):
            runner.stop()
            return ui.cancelled()

        done_values.clear()
        runner.start("Cancel test", cancellable_task, on_done=done_values.append)
        _pump_until_idle(runner, scheduled)
        self.assertEqual(done_values, [True])

        # UserError retry path (retries once when view returns True, then stops when view returns False).
        attempts = {"n": 0}

        def locked_task(_tkui: TkUI):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise UserError("The database is in use by another window or command – try again.")
            raise UserError("Validation failed.")

        runner.start("Retry test", locked_task, can_retry=True)
        _pump_until_idle(runner, scheduled)
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(len(view.user_errors), 2)

        # Unexpected exception calls view.error and clears busy.
        def boom(_tkui: TkUI):
            raise RuntimeError("boom")

        runner.start("Boom", boom)
        _pump_until_idle(runner, scheduled)
        self.assertEqual(len(view.errors), 1)
        self.assertIn("Boom stopped with an unexpected error", view.errors[0][0])

    def test_is_retryable_error(self) -> None:
        self.assertTrue(is_retryable_error("Close it in Excel first"))
        self.assertTrue(is_retryable_error("Cannot write: lock file present"))
        self.assertTrue(is_retryable_error("The database is in use by another window or command – try again."))
        self.assertFalse(is_retryable_error("Unknown category 'foo'."))

    def test_common_model_helpers_and_first_start_checks(self) -> None:
        cat_unrev = Category(1, "smartboard", "Smartboard", "SB", 2, 1, "2026-11-30T10:00:00")
        cat_rev = Category(1, "smartboard", "Smartboard", "SB", 2, 2, "2026-11-30T10:00:00")
        st1 = CategoryStatus(cat_unrev, 10, 2, 0, 0, 3, 1)
        st2 = CategoryStatus(cat_rev, 10, 0, 0, 4, 0, 1)

        self.assertEqual(model.status_tags(None), [("No category", model.WARN)])
        self.assertEqual(
            model.status_tags(st1),
            [
                ("Library NOT reviewed (10)", model.FAIL),
                ("0 products", model.WARN),
                ("3 rows to review", model.WARN),
            ],
        )
        self.assertEqual(
            model.status_tags(st2),
            [
                ("Library reviewed (10)", model.GOOD),
                ("4 products", model.GOOD),
                ("0 rows to review", model.GOOD),
            ],
        )

        rows = [
            {"id": 1, "document": "Alpha Tender", "score": 0.9, "when": "2026-11-30T09:00:00"},
            {"id": 2, "document": "Beta Tender", "score": None, "when": "2026-11-29T08:00:00"},
            {"id": 3, "document": "Gamma Spec", "score": 0.5, "when": "2026-12-01T10:00:00"},
        ]
        self.assertEqual([r["id"] for r in model.filter_rows(rows, "tender beta")], [2])
        self.assertEqual([r["id"] for r in model.sort_rows(rows, "score", descending=True)], [1, 3, 2])
        self.assertEqual(model.fmt_time(dt.datetime(2026, 11, 17, 11, 2)), "17 Nov 2026, 11:02")
        self.assertEqual(model.fmt_time("2026-11-17T11:02:00"), "17 Nov 2026, 11:02")
        self.assertIn("…", model.middle_ellipsis("A" * 50, limit=20))
        self.assertEqual(model.unsaved_text({"Product specs": 3, "Library": 0}), "Product specs: 3")
        self.assertEqual(model.pick_choice(["Screen size (inch) [SB-A01]", "Weight (kg) [SB-A02]"], "screen"), "Screen size (inch) [SB-A01]")

        self.assertTrue(model.is_onedrive_path(r"D:\OneDrive\Compliance"))
        self.assertFalse(model.is_onedrive_path(r"C:\Compliance Agent Data"))

        with temp_data_env() as (_root, data_paths, location_file):
            self.assertTrue(model.needs_first_start(location_file=location_file))
            # Corrupt state file falls back to defaults cleanly.
            data_paths.gui_state.parent.mkdir(parents=True, exist_ok=True)
            data_paths.gui_state.write_text("{bad json", encoding="utf-8")
            loaded = model.load_state(data_paths.gui_state)
            self.assertEqual(loaded["category"], "")
            loaded["category"] = "smartboard"
            model.save_state(data_paths.gui_state, loaded)
            self.assertEqual(model.load_state(data_paths.gui_state)["category"], "smartboard")

            with ui.use(CaptureUI()):
                init_data_folder(data_paths.root, save_location_file=True, location_file=location_file)
            self.assertFalse(model.needs_first_start(location_file=location_file))

    def test_ai_model_choices_and_task_overrides(self) -> None:
        entries = [
            ModelProfileEntry(profile="openai", provider="openai", where="cloud", configured="gpt-6-luna"),
            ModelProfileEntry(
                profile="local",
                provider="ollama",
                where="local",
                configured="qwen3.5:4b",
                models=(
                    OllamaModelInfo(name="qwen3.5:4b", size=4 * 1024**3, params="4B", quant="Q4", embedding=False),
                    OllamaModelInfo(name="nomic-embed-text", size=500 * 1024**2, params="137M", quant="F16", embedding=True),
                    OllamaModelInfo(name="big-model:32b", size=FIT_BYTES + 1024**3, params="32B", quant="Q4", embedding=False),
                ),
                checked=True,
            ),
            ModelProfileEntry(profile="mock", provider="mock", where="test", configured=""),
        ]
        choices = model.ai_model_choices(entries)
        labels = [c.label for c in choices]
        self.assertTrue(any("openai – gpt-6-luna (cloud)" == lb for lb in labels))
        self.assertTrue(any("may not fit" in lb for lb in labels))
        self.assertFalse(any("nomic-embed-text" in lb for lb in labels))
        self.assertTrue(any(c.is_test for c in choices))

        picked = model.pick_ai_choice(choices, "local", "qwen3.5:4b", "openai")
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.profile, "local")
        self.assertEqual(picked.model, "qwen3.5:4b")

        # Redaction helper permits only local models (never cloud or mock).
        redaction_labels = model.task_labels("redaction", choices)
        self.assertEqual(redaction_labels[0], model.NO_REDACTION_AI)
        self.assertFalse(any("cloud" in lb or "test replies" in lb for lb in redaction_labels[1:]))

        cloud_override = {"redaction": {"profile": "openai", "model": "gpt-6-luna"}}
        self.assertIsNone(model.task_choice("redaction", cloud_override, choices, picked))
        local_override = {"redaction": {"profile": "local", "model": "qwen3.5:4b"}}
        red_choice = model.task_choice("redaction", local_override, choices, picked)
        self.assertIsNotNone(red_choice)
        assert red_choice is not None
        self.assertTrue(red_choice.local)

        text = model.task_overrides_text(local_override, choices)
        self.assertIn("Redaction helper", text)

    def test_place_tooltip_supports_multi_monitor_work_areas(self) -> None:
        # Primary monitor: normal below placement and right-edge clamping.
        self.assertEqual(
            model.place_tooltip(200, 100, 24, 300, 40, (0, 0, 1920, 1040)),
            (200, 126),
        )
        self.assertEqual(
            model.place_tooltip(1850, 100, 24, 300, 40, (0, 0, 1920, 1040)),
            (1612, 126),
        )

        # Secondary monitor to the right (x >= 1920): never clamped back onto primary laptop screen.
        self.assertEqual(
            model.place_tooltip(2400, 150, 24, 300, 40, (1920, 0, 3840, 1040)),
            (2400, 176),
        )
        self.assertEqual(
            model.place_tooltip(3750, 150, 24, 300, 40, (1920, 0, 3840, 1040)),
            (3532, 176),
        )

        # Secondary monitor to the left (negative x): keeps negative coordinates inside left monitor.
        self.assertEqual(
            model.place_tooltip(-1200, 150, 24, 300, 40, (-1920, 0, 0, 1040)),
            (-1200, 176),
        )
        self.assertEqual(
            model.place_tooltip(-1918, 150, 24, 300, 40, (-1920, 0, 0, 1040)),
            (-1912, 176),
        )

        # Secondary monitor above primary (negative y) + bottom-edge flip above widget.
        self.assertEqual(
            model.place_tooltip(400, -900, 24, 200, 40, (0, -1080, 1920, 0)),
            (400, -874),
        )
        self.assertEqual(
            model.place_tooltip(400, 1000, 24, 200, 60, (0, 0, 1920, 1040)),
            (400, 938),
        )

        if sys.platform == "win32" and HAS_TKINTER:
            from compliance_agent.gui.widgets import win32_monitor_work_area

            bounds = win32_monitor_work_area(10, 10)
            self.assertIsNotNone(bounds)
            assert bounds is not None
            self.assertLess(bounds[0], bounds[2])
            self.assertLess(bounds[1], bounds[3])

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_first_start_dialog_visible_with_withdrawn_root(self) -> None:
        import tkinter as tk

        from compliance_agent.gui.main import FirstStartDialog

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        dlg = None
        try:
            with temp_data_env() as (_root_dir, data_paths, location_file):
                dlg = FirstStartDialog(root, data_paths.root, location_file=location_file)
                dlg.update()
                self.assertEqual(dlg.wm_transient(), "")
                self.assertEqual(dlg.state(), "normal")
                self.assertTrue(bool(dlg.winfo_ismapped()))
                self.assertTrue(bool(dlg.winfo_viewable()))
                dlg._cancel()
                self.assertIsNone(dlg.chosen_dir)
                dlg = None
        finally:
            if dlg is not None:
                try:
                    dlg.destroy()
                except tk.TclError:
                    pass
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_project_bar_text_shortens_long_names_for_top_bar_badges(self) -> None:
        self.assertEqual(model.project_bar_text(""), "No project open")
        short = model.project_bar_text("Demo Tender")
        self.assertEqual(short, "Project: Demo Tender")
        long_text = model.project_bar_text("Very Long Interactive Display Compliance Evaluation Project 2026")
        self.assertTrue(long_text.startswith("Project: "))
        self.assertIn("…", long_text)
        self.assertLessEqual(len(long_text), len("Project: ") + 28)

    @unittest.skipUnless(HAS_TKINTER, "tkinter not installed")
    def test_top_bar_status_badges_keep_full_width_at_1280(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        from compliance_agent.gui.widgets import LINE, MUTED, tag

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        win = None
        try:
            win = tk.Toplevel(root)
            win.geometry("1280x200+0+0")
            bar = tk.Frame(win, bg="#fafafa", highlightbackground=LINE, highlightthickness=1, padx=16, pady=8)
            bar.pack(side="top", fill="x")
            tk.Label(bar, text="Category", bg="#fafafa").pack(side="left")
            ttk.Combobox(bar, values=["smartboard"], state="readonly", width=16).pack(side="left", padx=(6, 12))
            tk.Label(bar, text="AI model", bg="#fafafa").pack(side="left")
            ttk.Combobox(bar, values=["OpenAI – standard profile"], state="readonly", width=30).pack(
                side="left", padx=(6, 2)
            )
            ttk.Button(bar, text="↻", width=3).pack(side="left", padx=(0, 12))
            tags = tk.Frame(bar, bg="#fafafa")
            tags.pack(side="left")
            badge1 = tag(tags, "Library reviewed", model.GOOD)
            badge1.pack(side="left", padx=4)
            badge2 = tag(tags, "308 rows to review", model.WARN)
            badge2.pack(side="left", padx=4)
            proj_lbl = tk.Label(
                bar,
                text=model.project_bar_text("Sample Long Tender Project Name For Top Bar"),
                bg="#fafafa",
                fg=MUTED,
            )
            proj_lbl.pack(side="right", padx=(8, 0))
            win.update()

            self.assertLessEqual(bar.winfo_reqwidth(), 1280)
            self.assertGreaterEqual(badge2.winfo_width(), badge2.winfo_reqwidth())
            self.assertGreaterEqual(badge1.winfo_width(), badge1.winfo_reqwidth())
        finally:
            if win is not None:
                try:
                    win.destroy()
                except tk.TclError:
                    pass
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_cr05_explicit_data_dir_does_not_overwrite_location_file(self) -> None:
        from unittest.mock import patch

        with temp_data_env() as (root, data_paths, loc_file):
            existing_data = root / "UserData"
            init_data_folder(existing_data, save_location_file=True, location_file=loc_file)
            before_loc = loc_file.read_text(encoding="utf-8")

            explicit_dir = root / "ExplicitTestDir"
            self.assertTrue(model.needs_first_start(explicit_dir, location_file=loc_file))
            # Passing save_location_file=False (as GUI main does when --data-dir is set) leaves location.toml intact.
            init_data_folder(explicit_dir, save_location_file=False, location_file=loc_file)
            self.assertTrue((explicit_dir / "compliance.db").is_file())
            self.assertEqual(loc_file.read_text(encoding="utf-8"), before_loc)

            if HAS_TKINTER:
                import tkinter as tk
                from compliance_agent.gui.main import FirstStartDialog, choose_first_start_folder

                try:
                    test_root = tk.Tk()
                except tk.TclError:
                    return
                test_root.withdraw()
                dlg = None
                try:
                    dlg = FirstStartDialog(
                        test_root,
                        explicit_dir,
                        location_file=loc_file,
                        save_location_file=False,
                    )
                    dlg._confirm()
                    self.assertEqual(dlg.chosen_dir, explicit_dir.resolve())
                    self.assertEqual(loc_file.read_text(encoding="utf-8"), before_loc)
                    dlg = None
                finally:
                    if dlg is not None:
                        try:
                            dlg.destroy()
                        except tk.TclError:
                            pass
                    try:
                        test_root.destroy()
                    except tk.TclError:
                        pass

                # Also verify gui.main.main passes save_location_file=False when data_dir is provided
                # (mock _dpi_aware so unit test does not alter process-wide Windows DPI scaling).
                with (
                    patch("compliance_agent.gui.main._dpi_aware"),
                    patch("compliance_agent.gui.main.choose_first_start_folder", return_value=None) as mock_pick,
                ):
                    from compliance_agent.gui.main import main as gui_main

                    temp_new = root / "AnotherExplicit"
                    rc = gui_main(data_dir=temp_new, location_file=loc_file)
                    self.assertEqual(rc, 0)
                    mock_pick.assert_called_once_with(
                        temp_new,
                        location_file=loc_file,
                        save_location_file=False,
                    )

    def test_ee05_resolve_window_geometry_checks_connected_monitors(self) -> None:
        primary = (0, 0, 1920, 1040)
        left_mon = (-1920, 0, 0, 1040)
        above_mon = (0, -1080, 1920, 0)

        # 1. Valid geometry on primary monitor is kept.
        self.assertEqual(
            model.resolve_window_geometry("1200x760+120+80", [primary], 1280, 800),
            "1200x760+120+80",
        )
        # 2. Negative second-monitor X (left monitor) and Y (upper monitor) are kept when connected.
        self.assertEqual(
            model.resolve_window_geometry("1200x760+-1600+60", [primary, left_mon], 1280, 800),
            "1200x760+-1600+60",
        )
        self.assertEqual(
            model.resolve_window_geometry("1100x700+200+-900", [primary, above_mon], 1280, 800),
            "1100x700+200+-900",
        )
        # 3. Same left-monitor position once monitor is disconnected centres on primary.
        self.assertEqual(
            model.resolve_window_geometry("1200x760+-1600+60", [primary], 1280, 800),
            "1280x800+320+80",
        )
        # 4. Title bar off top/right/bottom/malformed centres on primary.
        for bad in ("1200x760+100+-200", "1200x760+3000+100", "1200x760+100+1035", "not-geometry", ""):
            self.assertEqual(
                model.resolve_window_geometry(bad, [primary], 1280, 800),
                "1280x800+320+80",
                msg=bad,
            )


if __name__ == "__main__":
    unittest.main()
