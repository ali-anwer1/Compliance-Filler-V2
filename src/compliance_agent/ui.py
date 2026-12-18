"""How commands talk to the person: messages, y/N questions, progress, output files, and errors.

# ported from legacy ui.py

Commands never print, prompt, or exit directly. They call the module-level helpers
below, which delegate to the active UI object stored in a contextvars variable.
The CLI uses ConsoleUI (stdout/stdin); the GUI and tests swap in their own UI
implementation via ``with ui.use(my_ui):``.
"""

from __future__ import annotations

import contextlib
import contextvars
from pathlib import Path
from typing import Iterator, Protocol


class UserError(Exception):
    """Actionable stop the user can resolve (missing file, unreviewed Library, bad config).

    ``str(e)`` is written in plain language for direct display in the CLI or GUI.
    """


class UIProtocol(Protocol):
    """Interface every UI adapter (console, GUI runner, test capture) implements."""

    def message(self, text: str, end: str = "\n") -> None:
        """Display a line or fragment of output text."""

    def confirm(self, question: str) -> bool:
        """Ask a yes/no question and return True only for an explicit yes."""

    def progress(self, done: int, total: int, label: str = "") -> None:
        """Report progress across a multi-step operation."""

    def file(self, kind: str, path: Path) -> None:
        """Notify the UI that a file of ``kind`` was written at ``path``."""

    def cancelled(self) -> bool:
        """Return True when the user has requested cancellation."""


class ConsoleUI:
    """Command-line UI adapter: prints to stdout and reads y/N from stdin."""

    def message(self, text: str, end: str = "\n") -> None:
        print(text, end=end, flush=True)

    def confirm(self, question: str) -> bool:
        try:
            ans = input(question.rstrip() + " ")
        except EOFError:
            # Closed stdin (automated tests, non-interactive runs) defaults to No.
            print()
            return False
        return ans.strip().lower() in ("y", "yes")

    def progress(self, done: int, total: int, label: str = "") -> None:
        # Console commands already emit status lines via say().
        pass

    def file(self, kind: str, path: Path) -> None:
        # Console commands already print output file paths via say().
        pass

    def cancelled(self) -> bool:
        # Ctrl+C interrupts console runs with KeyboardInterrupt.
        return False


_current: contextvars.ContextVar[UIProtocol] = contextvars.ContextVar(
    "compliance_ui",
    default=ConsoleUI(),
)


def current() -> UIProtocol:
    """Return the active UI adapter for the current execution context."""
    return _current.get()


@contextlib.contextmanager
def use(ui_obj: UIProtocol) -> Iterator[UIProtocol]:
    """Temporarily bind ``ui_obj`` for the current context (thread / async task)."""
    token = _current.set(ui_obj)
    try:
        yield ui_obj
    finally:
        _current.reset(token)


def say(*parts: object, sep: str = " ", end: str = "\n", **_ignored: object) -> None:
    """``print()`` replacement that routes text through the active UI adapter."""
    current().message(sep.join(str(p) for p in parts), end=end)


def confirm(question: str) -> bool:
    """Ask a y/N question through the active UI adapter; True only on explicit yes."""
    return bool(current().confirm(question))


def progress(done: int, total: int, label: str = "") -> None:
    """Report step progress (``done`` of ``total``) to the active UI adapter."""
    current().progress(done, total, label)


def output_file(kind: str, path: Path | str) -> Path:
    """Notify the active UI adapter about a file written during a run."""
    resolved = Path(path)
    current().file(kind, resolved)
    return resolved


def cancelled() -> bool:
    """Return True if the active UI adapter has requested cancellation."""
    fn = getattr(current(), "cancelled", None)
    return bool(fn()) if callable(fn) else False
