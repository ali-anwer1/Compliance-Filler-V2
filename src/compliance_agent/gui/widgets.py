"""Reusable Tkinter / ttk widgets: panels, scrollable pages, log pane, sortable/editable table, dialogs.

# ported from legacy gui/widgets.py
"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import Any, Callable, Sequence

from compliance_agent.gui import model
from compliance_agent.gui.model.ai import AiChoice

BG, PANEL, SIDE, LINE = "#f3f3f3", "#ffffff", "#e9e9e9", "#d0d0d0"
APP_NAME = "Compliance Agent"
BLUE, MUTED, TEXT = "#0b5cad", "#5c5c5c", "#1f1f1f"
FAIL_FG = "#a3221b"
CHANGED_BG = "#fff1b8"
SCALE = 1.0


def px(n: float) -> int:
    """Convert a 100%-DPI pixel size to scaled pixels on the active display."""
    return int(round(n * SCALE))


TAG_COLOURS: dict[str, tuple[str, str]] = {
    model.GOOD: ("#e3f2e6", "#1d6431"),
    model.WARN: ("#fff0d6", "#7a4300"),
    model.FAIL: ("#fde7e5", "#a3221b"),
    model.PLAIN: ("#ececec", "#333333"),
}


def tag(parent: tk.Misc, text: str, kind: str = model.PLAIN) -> tk.Label:
    bg, fg = TAG_COLOURS.get(kind, TAG_COLOURS[model.PLAIN])
    return tk.Label(parent, text=text, bg=bg, fg=fg, font=("Segoe UI", 9, "bold"), padx=8, pady=1)


def heading(parent: tk.Misc, text: str, size: int = 12, bg: str = PANEL) -> tk.Label:
    return tk.Label(parent, text=text, bg=bg, fg=TEXT, font=("Segoe UI", size, "bold"), anchor="w")


def muted(parent: tk.Misc, text: str, bg: str = PANEL, wrap: int = 0) -> tk.Label:
    return tk.Label(
        parent,
        text=text,
        bg=bg,
        fg=MUTED,
        font=("Segoe UI", 9),
        anchor="w",
        justify="left",
        wraplength=px(wrap),
    )


class Screen(tk.Frame):
    """Base class for every page hosted in the main window."""

    title: str = ""

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, bg=BG)
        self.app = app

    def refresh(self) -> None:
        pass

    def ask(self, question: str, **kw: Any) -> bool:
        return messagebox.askyesno(APP_NAME, question, parent=self, **kw)

    def warn(self, text: str, **kw: Any) -> None:
        messagebox.showwarning(APP_NAME, text, parent=self, **kw)

    def open_data_folder(self) -> None:
        """Open the external data folder in the system file manager."""
        self.app.open_path(self.app.paths.root)

    def need(self, row: dict | None, text: str = "Select a row first.") -> dict | None:
        if not row:
            self.app.info(text)
        return row


class Panel(tk.Frame):
    """White card container with a thin grey border."""

    def __init__(self, parent: tk.Misc, **kw: Any) -> None:
        super().__init__(
            parent,
            bg=PANEL,
            highlightbackground=LINE,
            highlightthickness=1,
            padx=14,
            pady=12,
            **kw,
        )


class ScrollPage(tk.Frame):
    """Vertically scrollable page container whose ``.body`` frame holds child widgets."""

    def __init__(self, parent: tk.Misc, bg: str = BG) -> None:
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _e: self._fit())
        self.canvas.bind("<Configure>", lambda _e: self._fit())

    def _fit(self) -> None:
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        full = max(h, self.body.winfo_reqheight())
        self.canvas.itemconfigure(self._win, width=w, height=full)
        self.canvas.configure(scrollregion=(0, 0, w, full))


# ---- Mouse wheel and touchpad scrolling (accumulates fine touchpad deltas per widget)
WHEEL_UNITS = {"Treeview": 1, "Listbox": 4, "Text": 4, "Canvas": 1}
_wheel_rest: dict[tuple[str, bool], int] = {}
_root: tk.Misc | None = None


def _call(w: Any, *args: Any) -> Any:
    assert _root is not None
    return _root.tk.call(str(w), *args)


def _class(w: Any) -> str:
    if not isinstance(w, str):
        return w.winfo_class()
    assert _root is not None
    return str(_root.tk.call("winfo", "class", w))


def _can_scroll(widget: Any, delta: int, horizontal: bool = False) -> bool:
    if isinstance(widget, str):
        assert _root is not None
        first, last = (float(x) for x in _root.tk.splitlist(_call(widget, "xview" if horizontal else "yview")))
    else:
        first, last = widget.xview() if horizontal else widget.yview()
    return first > 0 if delta > 0 else last < 1


def _wheel_scroll(widget: Any, delta: int, horizontal: bool = False) -> None:
    key = (str(widget), horizontal)
    total = _wheel_rest.get(key, 0) - int(delta) * WHEEL_UNITS.get(_class(widget), 1)
    n = abs(total) // 120 * (1 if total > 0 else -1)
    _wheel_rest[key] = total - n * 120
    if n:
        if isinstance(widget, str):
            _call(widget, "xview" if horizontal else "yview", "scroll", n, "units")
        else:
            (widget.xview_scroll if horizontal else widget.yview_scroll)(n, "units")


def _page_of(w: Any) -> ScrollPage | None:
    while w is not None and not isinstance(w, ScrollPage):
        w = getattr(w, "master", None)
    return w


def _under_pointer(e: Any) -> Any:
    try:
        name = (
            e.widget.tk.call("winfo", "containing", "-displayof", e.widget, e.x_root, e.y_root)
            if not isinstance(e.widget, str)
            else ""
        )
    except (AttributeError, tk.TclError):
        name = ""
    if not name:
        return e.widget
    try:
        return e.widget.nametowidget(str(name))
    except (KeyError, AttributeError, tk.TclError):
        return str(name)


def _on_wheel(e: Any, horizontal: bool = False) -> str | None:
    w = _under_pointer(e)
    try:
        cls = _class(w)
        if cls in ("Treeview", "Listbox", "Text") and _can_scroll(w, e.delta, horizontal):
            _wheel_scroll(w, e.delta, horizontal)
            return "break"
        page = None if horizontal else _page_of(w if not isinstance(w, str) else None)
        if page is not None and _can_scroll(page.canvas, e.delta):
            _wheel_scroll(page.canvas, e.delta)
    except tk.TclError:
        return None
    return "break"


def install_wheel(root: tk.Tk) -> None:
    """Bind mouse-wheel and touchpad scrolling across tables, lists, text boxes, and ScrollPages."""
    global _root
    _root = root
    for cls in ("Treeview", "Listbox", "Text", "TCombobox"):
        root.bind_class(cls, "<MouseWheel>", _on_wheel)
        root.bind_class(cls, "<Shift-MouseWheel>", lambda e: _on_wheel(e, True))
    root.bind_all("<MouseWheel>", _on_wheel, add="+")


class LogPane(tk.Frame):
    """Read-only scrolling monospace run log."""

    def __init__(self, parent: tk.Misc, height: int = 6) -> None:
        super().__init__(parent, bg=PANEL)
        self.text = tk.Text(
            self,
            height=height,
            wrap="word",
            font=("Consolas", 9),
            bg=PANEL,
            fg="#333333",
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=6,
            state="disabled",
        )
        sb = ttk.Scrollbar(self, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.text.tag_configure("error", foreground="#a3221b")
        self.text.tag_configure("note", foreground=BLUE)

    def add(self, text: str, end: str = "\n", style: str | None = None) -> None:
        at_bottom = self.text.yview()[1] >= 0.999
        self.text.configure(state="normal")
        self.text.insert("end", text + end, (style,) if style else ())
        lines = int(self.text.index("end-1c").split(".")[0])
        if lines > 5000:
            self.text.delete("1.0", f"{lines - 4000}.0")
        self.text.configure(state="disabled")
        if at_bottom:
            self.text.see("end")

    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")


TICK = "_tick"
TICKS = {True: "☑", False: "☐"}


def win32_monitor_work_area(x: int, y: int) -> tuple[int, int, int, int] | None:
    """Return ``(left, top, right, bottom)`` work area of the Windows monitor nearest ``(x, y)``."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", _RECT),
                ("rcWork", _RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.argtypes = [_POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL

        monitor = user32.MonitorFromPoint(_POINT(int(x), int(y)), 2)  # MONITOR_DEFAULTTONEAREST
        if not monitor:
            return None
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        rc = info.rcWork
        return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
    except Exception:
        return None


def win32_all_monitor_work_areas() -> list[tuple[int, int, int, int]]:
    """Return ``[(left, top, right, bottom), ...]`` work areas for all connected displays (primary first)."""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", _RECT),
                ("rcWork", _RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        user32 = ctypes.windll.user32
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        proc_t = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(_RECT),
            wintypes.LPARAM,
        )
        primary_first: list[tuple[int, int, int, int]] = []
        others: list[tuple[int, int, int, int]] = []

        @proc_t
        def _cb(hmon, _hdc, _lprc, _data):
            info = _MONITORINFO()
            info.cbSize = ctypes.sizeof(_MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                rc = info.rcWork
                box = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                if info.dwFlags & 1:
                    primary_first.append(box)
                else:
                    others.append(box)
            return True

        user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(_RECT), proc_t, wintypes.LPARAM]
        user32.EnumDisplayMonitors.restype = wintypes.BOOL
        if not user32.EnumDisplayMonitors(None, None, _cb, 0):
            return []
        return primary_first + others
    except Exception:
        return []


def _monitor_bounds(widget: tk.Misc, x: int, y: int) -> tuple[int, int, int, int]:
    """Return ``(left, top, right, bottom)`` bounds of the display containing ``(x, y)``."""
    win32_bounds = win32_monitor_work_area(x, y)
    if win32_bounds is not None:
        return win32_bounds
    try:
        vx = int(widget.winfo_vrootx())
        vy = int(widget.winfo_vrooty())
        vw = int(widget.winfo_vrootwidth() or widget.winfo_screenwidth())
        vh = int(widget.winfo_vrootheight() or widget.winfo_screenheight())
        return vx, vy, vx + vw, vy + vh
    except tk.TclError:
        sw = int(widget.winfo_screenwidth())
        sh = int(widget.winfo_screenheight())
        return 0, 0, sw, sh


class Tooltip:
    """Small hover tooltip attached to a widget."""

    def __init__(self, widget: tk.Misc, text: str = "") -> None:
        self.widget = widget
        self.text = text
        self.tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self.hide, add="+")

    def show(self, _event: Any = None) -> None:
        if not self.text or self.tip is not None:
            return
        ax = self.widget.winfo_rootx()
        ay = self.widget.winfo_rooty()
        ah = self.widget.winfo_height()
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        tk.Label(
            self.tip,
            text=self.text,
            bg="#ffffe1",
            fg=TEXT,
            relief="solid",
            borderwidth=1,
            padx=6,
            pady=3,
            font=("Segoe UI", 9),
            justify="left",
            wraplength=px(600),
        ).pack()
        self.tip.update_idletasks()
        bounds = _monitor_bounds(self.widget, ax, ay)
        tx, ty = model.place_tooltip(
            ax,
            ay,
            ah,
            self.tip.winfo_reqwidth(),
            self.tip.winfo_reqheight(),
            bounds,
        )
        self.tip.wm_geometry(f"+{tx}+{ty}")

    def hide(self, _event: Any = None) -> None:
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None


class Table(tk.Frame):
    """Sortable ttk.Treeview with optional tick boxes, inline cell editor, and double-click row form."""

    def __init__(
        self,
        parent: tk.Misc,
        columns: Sequence[tuple[str, str, int, str]],
        height: int = 6,
        sort_by: dict[str, str] | None = None,
        on_select: Callable[[dict | None], None] | None = None,
        on_open: Callable[[dict], None] | None = None,
        tags: dict[str, str] | None = None,
        stretch: str | None = None,
        on_toggle: Callable[[dict], None] | None = None,
        editors: dict[str, list[str] | None] | None = None,
        on_edit: Callable[[dict, str, str], None] | None = None,
        selectmode: str = "browse",
        filter_keys: Sequence[str] = (),
        tick_label: str = "✓",
        header_tips: dict[str, str] | None = None,
        on_edit_row: Callable[[dict], None] | None = None,
    ) -> None:
        super().__init__(parent, bg=PANEL)
        self.on_toggle = on_toggle
        self.editors = editors or {}
        self.on_edit = on_edit
        self.editor: tuple[tk.Widget, dict, str] | None = None
        self.filter_keys = set(filter_keys)
        self.on_edit_row = on_edit_row
        self.row_tag: Callable[[dict], str | None] | None = None
        self._pending: str | None = None

        cols = list(columns)
        if on_toggle:
            cols = [(TICK, tick_label, max(34, 9 * len(tick_label) + 14), "center")] + cols
        self.columns = cols
        self.sort_by = sort_by or {}
        self.on_select = on_select
        self.on_open = on_open
        self.rows: list[dict] = []
        self.sorted_on: tuple[str, bool] | None = None

        keys = [c[0] for c in cols]
        stretch_key = stretch or keys[-1]
        self.tree = ttk.Treeview(self, columns=keys, show="headings", height=height, selectmode=selectmode)
        for key, head, width, anchor in cols:
            self.tree.heading(key, text=head, anchor=anchor, command=lambda k=key: self.sort(k))
            self.tree.column(
                key,
                width=px(width),
                minwidth=px(width) if key != stretch_key else px(min(width, 120)),
                anchor=anchor,
                stretch=(key == stretch_key),
            )
        for name, colour in (tags or {}).items():
            self.tree.tag_configure(name, foreground=colour)
        self.tree.tag_configure(model.CHANGED, background=CHANGED_BG)

        sb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.xsb = ttk.Scrollbar(self, orient="horizontal", command=self._xview)
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=self._xset)
        self.xsb.pack(side="bottom", fill="x")
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._xshown = True

        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.on_select and self.on_select(self.selected()))
        self.tree.bind("<Double-1>", self._double)
        self.tree.bind(
            "<Return>",
            lambda _e: self.on_open and self.selected() and self.on_open(self.selected()),  # type: ignore[arg-type]
        )
        if on_toggle or self.editors:
            self.tree.bind("<Button-1>", self._click, add="+")
        if on_toggle:
            self.tree.bind("<space>", lambda _e: self._toggle(self.selected()))

        self.header_tips = dict(header_tips or {})
        if on_toggle and TICK not in self.header_tips:
            self.header_tips[TICK] = f"Tick = {tick_label}. Click the box, or select rows and press Space."
        self._htip: tuple[str, tk.Toplevel] | None = None
        if self.header_tips:
            self.tree.bind("<Motion>", self._heading_tip, add="+")
            self.tree.bind("<Leave>", lambda _e: self._hide_htip(), add="+")
        for ev in ("<MouseWheel>", "<Configure>"):
            self.tree.bind(ev, lambda _e: self.end_edit(), add="+")
        sb.configure(command=lambda *a: (self.end_edit(), self.tree.yview(*a)))

    def _cell(self, event: Any) -> tuple[dict | None, str | None]:
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None, None
        col = self.tree.identify_column(event.x)
        try:
            key = self.columns[int(str(col).lstrip("#")) - 1][0]
        except (ValueError, IndexError):
            return None, None
        iid = self.tree.identify_row(event.y)
        return next((r for r in self.rows if str(r["id"]) == iid), None), key

    def _click(self, event: Any) -> None:
        row, key = self._cell(event)
        if row is None or key is None:
            return
        if key == TICK and self.on_toggle:
            self._toggle(row)
        elif key in self.editors:
            if self.on_edit_row:
                self._cancel_pending()
                self._pending = self.after(330, lambda r=row, k=key: self.begin_edit(r, k))
            else:
                self.after_idle(lambda r=row, k=key: self.begin_edit(r, k))

    def _cancel_pending(self) -> None:
        p = self._pending
        self._pending = None
        if p:
            try:
                self.after_cancel(p)
            except (tk.TclError, ValueError):
                pass

    def _double(self, event: Any) -> None:
        row, key = self._cell(event)
        if key == TICK:
            return
        if self.on_edit_row and row is not None:
            self._cancel_pending()
            self.end_edit()
            self.after_idle(lambda r=row: self.on_edit_row(r))  # type: ignore[misc]
            return
        if key in self.editors:
            return
        sel = self.selected()
        if self.on_open and sel:
            self.on_open(sel)

    def _xview(self, *args: Any) -> None:
        self.end_edit()
        self.tree.xview(*args)

    def _xset(self, first: Any, last: Any) -> None:
        self.xsb.set(first, last)
        need = not (float(first) <= 0.0 and float(last) >= 1.0)
        if need != self._xshown:
            self._xshown = need
            if need:
                self.xsb.pack(side="bottom", fill="x", before=self.tree)
            else:
                self.xsb.pack_forget()

    def _heading_tip(self, event: Any) -> None:
        try:
            if self.tree.identify_region(event.x, event.y) != "heading":
                self._hide_htip()
                return
            key = self.columns[int(str(self.tree.identify_column(event.x)).lstrip("#")) - 1][0]
        except (ValueError, IndexError, tk.TclError):
            return
        text = self.header_tips.get(key, "")
        if self._htip and self._htip[0] == key:
            return
        self._hide_htip()
        if not text:
            return
        tip = tk.Toplevel(self.tree)
        tip.wm_overrideredirect(True)
        tk.Label(
            tip,
            text=text,
            bg="#ffffe1",
            fg=TEXT,
            relief="solid",
            borderwidth=1,
            padx=6,
            pady=3,
            font=("Segoe UI", 9),
            justify="left",
            wraplength=px(420),
        ).pack()
        tip.update_idletasks()
        cx = self.tree.winfo_rootx() + event.x + 12
        cy = self.tree.winfo_rooty() + event.y + 18
        bounds = _monitor_bounds(self.tree, cx, cy)
        tx, ty = model.place_tooltip(
            cx,
            cy,
            0,
            tip.winfo_reqwidth(),
            tip.winfo_reqheight(),
            bounds,
            gap=0,
        )
        tip.wm_geometry(f"+{tx}+{ty}")
        self._htip = (key, tip)

    def _hide_htip(self) -> None:
        if self._htip:
            try:
                self._htip[1].destroy()
            except tk.TclError:
                pass
            self._htip = None

    def begin_edit(self, row: dict, key: str) -> None:
        if row.get("_no_edit"):
            return
        self.end_edit()
        iid = str(row["id"])
        if not self.tree.exists(iid):
            return
        self.tree.see(iid)
        box = self.tree.bbox(iid, key)
        try:
            x, y, w, h = box  # type: ignore[misc]
        except (TypeError, ValueError):
            return
        choices = self.editors[key]
        current = "" if row.get(key) is None else str(row.get(key))
        if choices is not None:
            typed = key in self.filter_keys
            e: tk.Widget = ttk.Combobox(
                self.tree,
                values=list(choices),
                state="normal" if typed else "readonly",
                style=self._wide_style(choices, max(w, px(90))),
            )
            e.set(current)  # type: ignore[attr-defined]
            e.bind("<<ComboboxSelected>>", lambda _e: self._commit())
            if typed:
                e.select_range(0, "end")  # type: ignore[attr-defined]
                e.bind("<KeyRelease>", lambda ev, c=list(choices): self._narrow(ev, e, c))
                e.bind("<Return>", lambda _e: self._commit() or "break")
        else:
            e = ttk.Entry(self.tree)
            e.insert(0, current)  # type: ignore[attr-defined]
            e.select_range(0, "end")  # type: ignore[attr-defined]
            e.bind("<Return>", lambda _e: self._commit())
            e.bind("<FocusOut>", lambda _e: self._commit())
        e.bind("<Escape>", lambda _e: self.end_edit())
        e.place(x=x, y=y, width=max(w, px(90)), height=h)
        e.focus_set()
        self.editor = (e, row, key)

    def _wide_style(self, choices: Sequence[str], cell_width: int) -> str:
        try:
            f = tkfont.nametofont("TkDefaultFont")
            need = max((f.measure(str(c)) for c in choices), default=0) + px(36)
            style = ttk.Style(self)
            style.configure("Wide.TCombobox", postoffset=(0, 0, max(0, int(need) - int(cell_width)), 0))
            return "Wide.TCombobox"
        except (tk.TclError, TypeError, ValueError):
            return "TCombobox"

    def _narrow(self, event: Any, e: Any, choices: list[str]) -> None:
        if event.keysym in (
            "Up", "Down", "Return", "Escape", "Tab", "Left", "Right", "Home", "End",
            "Shift_L", "Shift_R", "Control_L", "Control_R",
        ):
            return
        left = model.filter_choices(choices, e.get())
        e.configure(values=left or choices)

    def _commit(self) -> None:
        if not self.editor:
            return
        e, row, key = self.editor
        value = e.get()  # type: ignore[attr-defined]
        if key in self.filter_keys:
            choices = self.editors.get(key) or []
            picked = model.pick_choice(list(choices), value)
            if picked is None:
                try:
                    self.bell()
                    e.event_generate("<Down>")
                except tk.TclError:
                    pass
                return
            value = picked
        self.end_edit()
        if self.on_edit and value != ("" if row.get(key) is None else str(row.get(key))):
            self.on_edit(row, key, value)

    def end_edit(self) -> None:
        if self.editor:
            e = self.editor[0]
            self.editor = None
            try:
                e.destroy()
            except tk.TclError:
                pass

    def update_row(self, row: dict) -> None:
        iid = str(row["id"])
        if self.tree.exists(iid):
            self.tree.item(iid, values=self._values(row))
            if self.row_tag is not None:
                t = self.row_tag(row)
                self.tree.item(iid, tags=(t,) if t else ())

    def refresh_all(self) -> None:
        for r in self.rows:
            self.update_row(r)

    def _toggle(self, row: dict | None) -> None:
        if row is None or not self.on_toggle or row.get("_tick_disabled"):
            return
        row[TICK] = not row.get(TICK)
        self.tree.set(str(row["id"]), TICK, TICKS[bool(row[TICK])])
        self.on_toggle(row)

    def refresh_ticks(self) -> None:
        for r in self.rows:
            if self.tree.exists(str(r["id"])):
                disp = "—" if r.get("_tick_disabled") else TICKS[bool(r.get(TICK))]
                self.tree.set(str(r["id"]), TICK, disp)

    def set_rows(self, rows: list[dict], row_tag: Callable[[dict], str | None] | None = None) -> None:
        keep = self.selected()
        self.rows, self.row_tag = list(rows), row_tag
        if self.sorted_on:
            self.rows = model.sort_rows(self.rows, self.sorted_on[0], self.sorted_on[1], self.sort_by)
        self._fill(keep["id"] if keep else None)

    def _values(self, r: dict) -> list[Any]:
        return [
            ("—" if r.get("_tick_disabled") else TICKS[bool(r.get(TICK))])
            if c[0] == TICK
            else ("" if r.get(c[0]) is None else r.get(c[0]))
            for c in self.columns
        ]

    def _fill(self, select_id: Any = None) -> None:
        self.end_edit()
        self.tree.delete(*self.tree.get_children())
        for r in self.rows:
            vals = self._values(r)
            t = self.row_tag(r) if self.row_tag is not None else None
            self.tree.insert("", "end", iid=str(r["id"]), values=vals, tags=(t,) if t else ())
        if select_id is not None and self.tree.exists(str(select_id)):
            self.tree.selection_set(str(select_id))
            self.tree.see(str(select_id))

    def set_heading(self, key: str, text: str) -> None:
        self.columns = [(k, text if k == key else h, w, a) for k, h, w, a in self.columns]
        self.tree.heading(key, text=text)

    def sort(self, key: str) -> None:
        desc = bool(self.sorted_on and self.sorted_on[0] == key and not self.sorted_on[1])
        self.sorted_on = (key, desc)
        self.rows = model.sort_rows(self.rows, key, desc, self.sort_by)
        for k, head, _, _anchor in self.columns:
            arrow = (" ▼" if desc else " ▲") if k == key else ""
            self.tree.heading(k, text=head + arrow)
        keep = self.selected()
        self._fill(keep["id"] if keep else None)

    def selected(self) -> dict | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return next((r for r in self.rows if str(r["id"]) == sel[0]), None)

    def selected_all(self) -> list[dict]:
        sel = set(self.tree.selection() or ())
        return [r for r in self.rows if str(r["id"]) in sel]

    def select_ids(self, ids: Sequence[Any]) -> None:
        valid = [str(i) for i in ids if self.tree.exists(str(i))]
        if valid:
            self.tree.selection_set(valid)


def modal(win: tk.Toplevel) -> None:
    """Centre ``win`` over its parent (or screen if parent is hidden), focus it, and grab modal input."""
    try:
        top = win.master.winfo_toplevel()
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        if top.winfo_viewable():
            x = top.winfo_rootx() + max(0, (top.winfo_width() - w) // 2)
            y = top.winfo_rooty() + max(0, (top.winfo_height() - h) // 3)
        else:
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 3)
        win.geometry(f"+{x}+{y}")
        win.deiconify()
        win.lift()
        win.focus_force()
        win.wait_visibility()
        win.grab_set()
    except (tk.TclError, TypeError, ValueError):
        pass


def project_name_for(document: str) -> str:
    """Strip ``' - typed requirements'`` suffix when proposing a project name."""
    suffix = " - typed requirements"
    return document[: -len(suffix)] if document.endswith(suffix) else document


class ProjectOfferDialog(tk.Toplevel):
    """Offer to create a project from staged client requirements after Library review."""

    def __init__(self, parent: tk.Misc, docs: list[dict], prepared_by: str, on_create: Callable[[dict, str, str], None]) -> None:
        super().__init__(parent)
        self.title("Create a project from these requirements?")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)
        self.docs, self.on_create = docs, on_create
        heading(self, "The Library is reviewed – create a project?").pack(anchor="w")
        muted(
            self,
            "The client requirements you gave for this category can become a project now: one AI call "
            "(the top bar's model) maps them to the Library, as New project does. You can also do it later "
            "from New project.",
            wrap=520,
        ).pack(anchor="w", pady=(4, 10))
        g = tk.Frame(self, bg=PANEL)
        g.pack(fill="x")
        g.columnconfigure(1, weight=1)
        self.doc = tk.StringVar(value=docs[0]["name"] if docs else "")
        self.name = tk.StringVar(value=project_name_for(self.doc.get()))
        self.prepared = tk.StringVar(value=prepared_by or "")
        tk.Label(g, text="Requirements", bg=PANEL).grid(row=0, column=0, sticky="w", pady=3)
        box = ttk.Combobox(g, textvariable=self.doc, values=[d["name"] for d in docs], state="readonly", width=48)
        box.grid(row=0, column=1, sticky="we", padx=(8, 0), pady=3)
        box.bind("<<ComboboxSelected>>", lambda _e: self.name.set(project_name_for(self.doc.get())))
        tk.Label(g, text="Project name", bg=PANEL).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(g, textvariable=self.name, width=50).grid(row=1, column=1, sticky="we", padx=(8, 0), pady=3)
        tk.Label(g, text="Prepared by", bg=PANEL).grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(g, textvariable=self.prepared, width=50).grid(row=2, column=1, sticky="we", padx=(8, 0), pady=3)
        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(12, 0))
        ttk.Button(btns, text="Not now", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="Create project", command=self._create).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self.destroy())
        modal(self)

    def _create(self) -> None:
        doc = next((d for d in self.docs if d["name"] == self.doc.get()), None)
        if doc:
            self.on_create(doc, self.name.get().strip() or project_name_for(doc["name"]), self.prepared.get().strip())
        self.destroy()


class SaveBar(tk.Frame):
    """Unsaved-changes bar with yellow highlight, Discard, and Save buttons."""

    def __init__(
        self,
        parent: tk.Misc,
        save_text: str,
        on_save: Callable[[], None],
        on_discard: Callable[[], None],
        bg: str = PANEL,
    ) -> None:
        super().__init__(parent, bg=bg)
        self.label = tk.Label(self, text="", bg=bg, fg=MUTED, anchor="w", padx=8, pady=3)
        self.label.pack(side="left", fill="x", expand=True)
        self.save_btn = ttk.Button(self, text=save_text, command=on_save, state="disabled")
        self.save_btn.pack(side="right")
        self.discard_btn = ttk.Button(self, text="Discard changes", command=on_discard, state="disabled")
        self.discard_btn.pack(side="right", padx=(0, 6))
        self.bg = bg

    def set(self, n: int, text: str = "", can_save: bool | None = None) -> None:
        line = text or (f"{n} change(s) not saved" if n else "No changes")
        self.label.configure(
            text=line + ("  – yellow rows" if n else ""),
            bg=CHANGED_BG if n else self.bg,
            fg="#5c4a00" if n else MUTED,
        )
        self.save_btn.configure(state="normal" if (n if can_save is None else can_save) else "disabled")
        self.discard_btn.configure(state="normal" if n else "disabled")


def vpane(parent: tk.Misc) -> ttk.PanedWindow:
    return ttk.PanedWindow(parent, orient="vertical")


def table_pane(parent: tk.Misc) -> tuple[tk.Frame, tk.Label]:
    """Return ``(table_frame, details_label)`` separated by a draggable vertical sash."""
    pane = vpane(parent)
    pane.pack(fill="both", expand=True)
    top, low = tk.Frame(pane, bg=PANEL), tk.Frame(pane, bg=PANEL)
    detail = muted(low, "", wrap=900)
    detail.configure(height=4, anchor="nw")
    detail.pack(fill="both", expand=True, pady=(6, 0))
    pane.add(top, weight=4)
    pane.add(low, weight=1)
    return top, detail


class EditRowDialog(tk.Toplevel):
    """Modal double-click form for editing one table row before saving."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        note: str,
        fields: list[dict[str, Any]],
        on_ok: Callable[[dict[str, str]], None],
        ok_text: str = "OK",
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)
        self.fields, self.on_ok = fields, on_ok
        self.vars: dict[str, tk.StringVar] = {}
        if note:
            tk.Label(
                self,
                text=note,
                bg="#f7f9fc",
                fg=TEXT,
                anchor="w",
                justify="left",
                wraplength=px(560),
                padx=10,
                pady=8,
                highlightbackground=LINE,
                highlightthickness=1,
            ).pack(fill="x", pady=(0, 10))
        g = tk.Frame(self, bg=PANEL)
        g.pack(fill="x")
        g.columnconfigure(1, weight=1)
        first: tk.Misc | None = None
        for i, f in enumerate(fields):
            tk.Label(g, text=f["label"], bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
                row=2 * i, column=0, sticky="nw", pady=(6, 0)
            )
            var = tk.StringVar(value="" if f.get("value") is None else str(f.get("value")))
            self.vars[f["key"]] = var
            w: tk.Misc
            if f.get("readonly"):
                w = tk.Label(g, textvariable=var, bg=PANEL, anchor="w")
            elif f.get("choices") is not None:
                typed = bool(f.get("filter"))
                w = ttk.Combobox(
                    g,
                    textvariable=var,
                    values=list(f["choices"]),
                    width=56,
                    state="normal" if typed else "readonly",
                )
                if typed:
                    w.bind("<KeyRelease>", lambda ev, box=w, c=list(f["choices"]): self._narrow(ev, box, c))
            else:
                w = ttk.Entry(g, textvariable=var, width=58)
            w.grid(row=2 * i, column=1, sticky="we", padx=(10, 0), pady=(6, 0))
            if first is None and not f.get("readonly"):
                first = w
            if f.get("hint"):
                muted(g, f["hint"], wrap=470).grid(row=2 * i + 1, column=1, sticky="w", padx=(10, 0))
        self.msg = tk.Label(self, text="", bg=PANEL, fg=FAIL_FG, anchor="w", justify="left", wraplength=px(560))
        self.msg.pack(fill="x", pady=(8, 0))
        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(8, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text=ok_text, command=self._ok).pack(side="right", padx=(0, 8))
        muted(btns, "Not saved yet – the tab's Save button writes it.").pack(side="left")
        self.bind("<Escape>", lambda _e: self.destroy())
        if first is not None:
            try:
                first.focus_set()
            except tk.TclError:
                pass
        modal(self)

    def _narrow(self, event: Any, w: ttk.Combobox, choices: list[str]) -> None:
        if event.keysym in ("Up", "Down", "Return", "Escape", "Tab"):
            return
        w.configure(values=model.filter_choices(choices, w.get()) or choices)

    def values(self) -> dict[str, str]:
        return {k: v.get() for k, v in self.vars.items()}

    def _ok(self) -> None:
        out: dict[str, str] = {}
        bad: list[str] = []
        for f in self.fields:
            if f.get("readonly"):
                continue
            v = self.vars[f["key"]].get().strip()
            if f.get("filter") and v:
                picked = model.pick_choice(list(f["choices"]), v)
                if picked is None:
                    bad.append(f"{f['label']}: pick one entry of the list (type a few letters to narrow it).")
                    continue
                v = picked
            if v != ("" if f.get("value") is None else str(f.get("value")).strip()):
                out[f["key"]] = v
        if bad:
            self.msg.configure(text="\n".join(bad))
            return
        self.destroy()
        self.on_ok(out)


class TaskModelsDialog(tk.Toplevel):
    """Per-task AI model picker (Settings -> AI model per task...)."""

    def __init__(
        self,
        parent: tk.Misc,
        choices: Sequence[AiChoice],
        overrides: dict[str, dict[str, str]],
        on_ok: Callable[[dict[str, dict[str, str] | None]], None],
    ) -> None:
        super().__init__(parent)
        self.title("AI model per task")
        self.transient(parent)
        self.configure(bg=PANEL, padx=16, pady=14)
        self.choices = list(choices)
        self.on_ok = on_ok
        self.vars: dict[str, tk.StringVar] = {}
        heading(self, "AI model per task").pack(anchor="w")
        muted(
            self,
            "Leave a task on \"Same as the top bar\" unless it needs another model – e.g. a cloud model for "
            "client requirements and a local one for datasheets. Local models are not validated.",
            wrap=560,
        ).pack(anchor="w", pady=(4, 10))
        g = tk.Frame(self, bg=PANEL)
        g.pack(fill="x")
        g.columnconfigure(1, weight=1)
        for i, (task, name, what) in enumerate(model.TASKS):
            tk.Label(g, text=name, bg=PANEL, font=("Segoe UI", 9, "bold")).grid(
                row=2 * i, column=0, sticky="w", pady=(6, 0)
            )
            var = tk.StringVar(value=model.task_label_for(task, overrides, self.choices))
            self.vars[task] = var
            ttk.Combobox(
                g,
                textvariable=var,
                values=model.task_labels(task, self.choices),
                state="readonly",
                width=52,
            ).grid(row=2 * i, column=1, sticky="we", padx=(10, 0), pady=(6, 0))
            muted(g, what, wrap=430).grid(row=2 * i + 1, column=1, sticky="w", padx=(10, 0))
        btns = tk.Frame(self, bg=PANEL)
        btns.pack(fill="x", pady=(12, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="OK", command=self._ok).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self.destroy())
        modal(self)

    def result(self) -> dict[str, dict[str, str] | None]:
        out: dict[str, dict[str, str] | None] = {}
        for task, var in self.vars.items():
            c = next((c for c in self.choices if c.label == var.get()), None)
            out[task] = {"profile": c.profile, "model": c.model} if c is not None else None
        return out

    def _ok(self) -> None:
        r = self.result()
        self.destroy()
        self.on_ok(r)
