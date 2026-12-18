"""Background command runner and ``TkUI`` bridge (zero tkinter imports).

# ported from legacy gui/runner.py

The worker thread never touches Tk widgets: messages, progress updates,
output files, yes/no prompts, and errors flow through a queue drained on the
main thread by ``Runner.poll()``. Because ``Runner`` accepts an injected
``schedule`` callable and a ``view`` object, it can be tested without a display.
"""

from __future__ import annotations

import queue
import re
import threading
import traceback
from typing import Any, Callable, Protocol

from compliance_agent import ui as ui_mod
from compliance_agent.ui import UserError

POLL_MS = 100
MAX_PER_POLL = 300

_CLI_CONFIRM_SUFFIX_RE = re.compile(r"\s*\[[yYnN]/[yYnN]\]\s*$")


def _gui_confirm_question(question: str) -> str:
    """Strip trailing CLI ``[y/N]`` / ``[Y/n]`` hints before showing a GUI Yes/No dialog."""
    return _CLI_CONFIRM_SUFFIX_RE.sub("", str(question)).rstrip()

_RETRYABLE_FRAGMENTS = (
    "open in excel",
    "lock file",
    "close it",
    "the database is in use",
)


def is_retryable_error(message: str) -> bool:
    """Return True when ``message`` describes a temporary Excel or SQLite lock."""
    lowered = (message or "").casefold()
    return any(fragment in lowered for fragment in _RETRYABLE_FRAGMENTS)


class RunnerView(Protocol):
    """Interface implemented by the main window (or a fake view in tests)."""

    def log(self, text: str, end: str = "\n", style: str | None = None) -> None: ...
    def progress(self, done: int, total: int, label: str = "") -> None: ...
    def file(self, kind: str, path: Any) -> None: ...
    def busy(self, on: bool, label: str) -> None: ...
    def ask_yes_no(self, question: str) -> bool: ...
    def user_error(self, message: str, can_retry: bool) -> bool: ...
    def error(self, summary: str, details: str) -> None: ...


class TkUI:
    """``UIProtocol`` adapter that forwards worker-thread UI calls to ``Runner``."""

    def __init__(self, runner: Runner) -> None:
        self.runner = runner

    def message(self, text: str, end: str = "\n") -> None:
        self.runner.post("log", str(text), end)

    def confirm(self, question: str) -> bool:
        done = threading.Event()
        answer: dict[str, bool] = {}
        self.runner.post("ask", _gui_confirm_question(question), done, answer)
        done.wait()
        return bool(answer.get("yes"))

    def progress(self, done: int, total: int, label: str = "") -> None:
        self.runner.post("progress", done, total, label)

    def file(self, kind: str, path: Any) -> None:
        self.runner.post("file", kind, path)

    def cancelled(self) -> bool:
        return self.runner.stop_requested()


class Runner:
    """Runs one background task at a time and dispatches callbacks on the UI thread."""

    def __init__(self, schedule: Callable[[int, Callable[[], None]], Any], view: RunnerView) -> None:
        self.schedule = schedule
        self.view = view
        self.q: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self.busy = False
        self.label = ""
        self._stop = threading.Event()
        self._polling = False

    def start(
        self,
        label: str,
        fn: Callable[[TkUI], Any],
        on_done: Callable[[Any], None] | None = None,
        *,
        can_retry: bool = True,
        quiet: bool = False,
    ) -> bool:
        """Run ``fn(tkui)`` on a daemon worker thread. Returns False if already busy."""
        if self.busy:
            return False
        self.busy = True
        self.label = label
        self._stop.clear()
        if not quiet:
            self.view.busy(True, label)
        threading.Thread(
            target=self._work,
            args=(label, fn, on_done, can_retry, quiet),
            daemon=True,
        ).start()
        self._ensure_polling()
        return True

    def stop(self) -> None:
        """Request cooperative cancellation (commands check ``ui.cancelled()``)."""
        if self.busy:
            self._stop.set()

    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def _ensure_polling(self) -> None:
        if not self._polling:
            self._polling = True
            self.schedule(POLL_MS, self.poll)

    def poll(self) -> None:
        """Drain queued worker events on the UI thread and reschedule if active."""
        self._polling = False
        for _ in range(MAX_PER_POLL):
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            self._dispatch(*item)
        if self.busy or not self.q.empty():
            self._ensure_polling()

    def _dispatch(self, kind: str, *args: Any) -> None:
        v = self.view
        if kind == "log":
            v.log(args[0], args[1])
        elif kind == "progress":
            v.progress(*args)
        elif kind == "file":
            v.file(*args)
        elif kind == "ask":
            question, done, answer = args
            try:
                answer["yes"] = bool(v.ask_yes_no(question))
            finally:
                done.set()
        elif kind == "done":
            label, value, on_done, quiet = args
            self._finish(quiet)
            if on_done is not None:
                try:
                    on_done(value)
                except Exception:
                    v.error(f"{label}: showing the result failed.", traceback.format_exc())
        elif kind == "user_error":
            label, fn, on_done, can_retry, quiet, message = args
            self._finish(quiet)
            if v.user_error(message, can_retry) and can_retry:
                self.start(label, fn, on_done, can_retry=can_retry, quiet=quiet)
        elif kind == "error":
            label, details, quiet = args
            self._finish(quiet)
            v.error(f"{label} stopped with an unexpected error.", details)

    def _finish(self, quiet: bool) -> None:
        self.busy = False
        if not quiet:
            self.view.busy(False, self.label)

    def post(self, *item: Any) -> None:
        self.q.put(item)

    def _work(
        self,
        label: str,
        fn: Callable[[TkUI], Any],
        on_done: Callable[[Any], None] | None,
        can_retry: bool,
        quiet: bool,
    ) -> None:
        tkui = TkUI(self)
        try:
            with ui_mod.use(tkui):
                value = fn(tkui)
        except UserError as exc:
            self.post("user_error", label, fn, on_done, can_retry, quiet, str(exc))
        except Exception:
            self.post("error", label, traceback.format_exc(), quiet)
        else:
            self.post("done", label, value, on_done, quiet)
