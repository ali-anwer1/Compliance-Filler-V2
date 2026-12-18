"""Shared pure-Python GUI helpers: steps, sorting/filtering, formatting, state, and status tags.

# ported from legacy gui/model/common.py, gui/model/projects.py, and gui/model/new_project.py
ZERO tkinter imports so every function can be tested without a display.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Iterable, Sequence

from compliance_agent.paths import (
    ENV_DATA_DIR,
    DataPaths,
    atomic_write_text,
    read_saved_location,
    resolve_data_dir,
)
from compliance_agent.services.categories import CategoryStatus
from compliance_agent.validate.numbers import fmt_num

# (key, label in the step list, build step that brings it – None = built)
STEPS: tuple[tuple[str, str, str | None], ...] = (
    ("start", "Projects", None),
    ("project", "1  Project & requirements", None),
    ("products", "2  Products", None),
    ("review", "3  Review", None),
    ("rank", "4  Rank", None),
    ("library", "Library", None),
    ("advanced", "Advanced", None),
)
LOWER_STEPS: frozenset[str] = frozenset({"library", "advanced"})

COMING: dict[str, str] = {
    "start": "Browse categories and projects, open or delete projects, export redacted PDFs, and import legacy workbooks.",
    "project": "Start a project from a client's requirement PDF (redacted locally, then mapped) or requirements you type.",
    "products": "Choose products to compare – filter by brand, model, any Library attribute, or review status – and import datasheets.",
    "review": "Check rows the script could not confirm: product spec values (with verbatim quotes), client CHECK rows, and Library flags.",
    "rank": "Rank ticked products against the client's requirements, inspect reasons and overrides, and export Excel reports.",
    "library": "Review the category's Library: inspect flags, apply or keep suggested fixes, edit attributes, and mark reviewed.",
    "advanced": "Compare models, manage saved replies, run accuracy evals, inspect AI spend, back up SQLite, and run tests.",
}

GOOD, WARN, FAIL, PLAIN = "good", "warn", "fail", "plain"

NO_CHANGE = "No change needed"
NEW_CATEGORY = "New category…"
CHANGED = "changed"
CHANGED_NOTE = "Yellow = changed, not saved yet"

STATE_DEFAULT: dict[str, object] = {
    "category": "",
    "profile": "",
    "model": "",
    "unticked": {},
    "prepared_by": "",
    "show_mock": False,
    "task_models": {},
    "geometry": "",
    "sash_y": 0,
}


def placeholder_text(key: str) -> tuple[str, str]:
    """Return ``(title, body)`` for a sidebar step not built in this phase step yet."""
    label, step_num = next(((lb, st) for k, lb, st in STEPS if k == key), (key, None))
    title = label.split("  ", 1)[-1]
    when = f"Step {step_num}" if step_num else "an upcoming step"
    return (
        title,
        f"This screen is scheduled for Phase 7 ({when}).\n\n"
        f"{COMING.get(key, '')}\n\n"
        "Until then, you can run the corresponding command via `python -m compliance_agent <command>`.",
    )


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def fmt_time(value: dt.datetime | str | None) -> str:
    """Format a datetime or ISO timestamp string as ``17 Nov 2026, 11:02``."""
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            return value[:16].replace("T", " ")
    if not isinstance(value, dt.datetime):
        return ""
    return f"{value.day} {value.strftime('%b %Y, %H:%M')}"


def fmt_value(v: object) -> str:
    """Format a scalar cell value cleanly for display."""
    if v is None:
        return ""
    if isinstance(v, float):
        return fmt_num(v)
    if isinstance(v, (dt.datetime, dt.date)):
        return f"{v.day} {v.strftime('%b %Y')}"
    return str(v)


def duration_text(seconds: float) -> str:
    """Format seconds as ``1 h 2 min``, ``1 min 35 s``, or ``12 s``."""
    s = int(round(seconds or 0))
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60} min"
    if s >= 60:
        return f"{s // 60} min {s % 60} s"
    return f"{s} s"


def progress_text(done: int, total: int, label: str = "") -> str:
    if total:
        return f"{label} ({done} of {total})" if label else f"{done} of {total}"
    return label


def middle_ellipsis(text: str, limit: int = 36) -> str:
    """Shorten long text in the middle with an ellipsis."""
    text = text or ""
    if len(text) <= limit:
        return text
    keep = max(1, limit - 1)
    head = (keep + 1) // 2
    tail = keep - head
    suffix = text[len(text) - tail:].lstrip() if tail > 0 else ""
    return text[:head].rstrip() + "…" + suffix


def project_bar_text(label: str, limit: int = 28) -> str:
    """Format the top-bar active project label without starving left-side status badges (G-06)."""
    clean = (label or "").strip()
    if not clean:
        return "No project open"
    return "Project: " + middle_ellipsis(clean, limit)


def one_line(text: object, limit: int = 0) -> str:
    s = " ".join(str(text or "").split())
    return s if not limit or len(s) <= limit else s[: limit - 1] + "…"


def unsaved_text(counts: dict[str, int]) -> str:
    """Format non-zero tab unsaved counts as ``'Product specs: 3, Library: 1'``."""
    return ", ".join(f"{k}: {v}" for k, v in counts.items() if v)


def filter_rows(
    rows: list[dict],
    query: str,
    fields: tuple[str, ...] = ("name", "document", "project", "category", "stage", "prepared_by"),
) -> list[dict]:
    """Return rows containing every query word (any case) across ``fields``."""
    words = (query or "").casefold().split()
    if not words:
        return list(rows)
    out: list[dict] = []
    for row in rows:
        hay = " ".join(str(row.get(f) or "") for f in fields).casefold()
        if all(w in hay for w in words):
            out.append(row)
    return out


def _sortable(v: object) -> tuple[int, object]:
    if isinstance(v, bool):
        return (0, int(v))
    if isinstance(v, (int, float)):
        return (0, v)
    if isinstance(v, (dt.datetime, dt.date)):
        return (1, v.isoformat())
    if isinstance(v, Path):
        return (2, str(v).casefold())
    return (2, str(v).casefold())


def sort_rows(
    rows: list[dict],
    key: str,
    descending: bool = False,
    by: dict[str, str] | None = None,
) -> list[dict]:
    """Sort table rows by ``key``, keeping pinned baseline rows first and empty values last."""
    field = (by or {}).get(key, key)
    pinned = [r for r in rows if r.get("_pin_top")]
    rest = [r for r in rows if not r.get("_pin_top")]
    full = [r for r in rest if r.get(field) not in (None, "")]
    empty = [r for r in rest if r.get(field) in (None, "")]
    try:
        full.sort(key=lambda r: _sortable(r.get(field)), reverse=descending)
    except TypeError:
        full.sort(key=lambda r: str(r.get(field)).casefold(), reverse=descending)
    return pinned + full + empty


def filter_choices(choices: Iterable[str], text: str) -> list[str]:
    """Return dropdown labels containing every typed word (any case, any order)."""
    words = (text or "").casefold().split()
    return [c for c in choices if all(w in c.casefold() for w in words)]


def pick_choice(choices: Iterable[str], text: str) -> str | None:
    """Resolve typed dropdown text to an exact label or unique filtered match."""
    items = list(choices)
    t = (text or "").strip()
    exact = next((c for c in items if c.casefold() == t.casefold()), None)
    if exact or not t:
        return exact
    left = filter_choices(items, t)
    return left[0] if len(left) == 1 else None


def status_tags(st: CategoryStatus | None, error: str = "") -> list[tuple[str, str]]:
    """Build top-bar status tag ``(text, kind)`` pairs for the active category."""
    if error:
        return [(error, FAIL)]
    if st is None:
        return [("No category", WARN)]
    cat = st.category
    lib = (
        (f"Library reviewed ({st.active_attributes})", GOOD)
        if cat.is_reviewed
        else (f"Library NOT reviewed ({st.active_attributes})", FAIL)
    )
    return [
        lib,
        (plural(st.product_count, "product"), GOOD if st.product_count else WARN),
        (
            f"{st.pending_spec_rows} rows to review",
            WARN if st.pending_spec_rows else GOOD,
        ),
    ]


def load_state(path: Path) -> dict[str, object]:
    """Load ``gui_state.json`` from the data folder; unreadable files yield defaults."""
    out: dict[str, object] = {
        k: (dict(v) if isinstance(v, dict) else v) for k, v in STATE_DEFAULT.items()
    }
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if isinstance(data, dict):
        for k, default_val in out.items():
            if isinstance(data.get(k), type(default_val)):
                out[k] = data[k]
    raw_unticked = out.get("unticked")
    if isinstance(raw_unticked, dict):
        out["unticked"] = {
            str(c): [str(m) for m in ms]
            for c, ms in raw_unticked.items()
            if isinstance(ms, list)
        }
    else:
        out["unticked"] = {}
    raw_tm = out.get("task_models")
    if not isinstance(raw_tm, dict):
        out["task_models"] = {}
    return out


def save_state(path: Path, state: dict[str, object]) -> None:
    """Persist ``gui_state.json`` atomically; ignore OS errors (convenience state only)."""
    try:
        atomic_write_text(Path(path), json.dumps(state, indent=1, ensure_ascii=False))
    except OSError:
        pass


def _is_initialized_data_dir(folder: Path) -> bool:
    dp = DataPaths(root=folder)
    return dp.db.is_file() and dp.settings.is_file()


def needs_first_start(
    explicit: Path | str | None = None,
    *,
    location_file: Path | None = None,
) -> bool:
    """Return True when the GUI should ask the user to choose/initialize a data folder."""
    if explicit is not None:
        return not _is_initialized_data_dir(resolve_data_dir(explicit, location_file=location_file))
    env_val = os.environ.get(ENV_DATA_DIR, "").strip()
    if env_val:
        return not _is_initialized_data_dir(Path(env_val).expanduser().resolve())
    saved = read_saved_location(location_file)
    if saved is None:
        return True
    return not _is_initialized_data_dir(saved.resolve())


def is_onedrive_path(path: Path | str) -> bool:
    """Return True if any segment of ``path`` appears to be inside a OneDrive sync folder."""
    return any("onedrive" in part.casefold() for part in Path(path).parts)


def _rel_list(files: Iterable[Path | str], root: Path | str, limit: int = 8) -> str:
    names: list[str] = []
    root_path = Path(root)
    for f in files:
        fp = Path(f)
        try:
            names.append(str(fp.relative_to(root_path)))
        except ValueError:
            names.append(str(fp))
    more = f"\n  … and {len(names) - limit} more" if len(names) > limit else ""
    return "\n".join(f"  {n}" for n in names[:limit]) + more


def place_tooltip(
    anchor_x: int,
    anchor_y: int,
    anchor_h: int,
    tip_w: int,
    tip_h: int,
    bounds: tuple[int, int, int, int],
    *,
    margin: int = 8,
    gap: int = 2,
) -> tuple[int, int]:
    """Compute ``(x, y)`` for a hover tooltip inside monitor work-area ``(left, top, right, bottom)``.

    Supports secondary monitors with negative coordinates (left/above primary) or offsets beyond
    the primary screen width/height, and flips above the anchor if the bottom edge would clip.
    """
    left, top, right, bottom = bounds
    x = min(int(anchor_x), right - int(tip_w) - margin)
    x = max(left + margin, x)

    y = int(anchor_y) + int(anchor_h) + gap
    if y + int(tip_h) + margin > bottom:
        above_y = int(anchor_y) - int(tip_h) - gap
        if above_y >= top + margin:
            y = above_y
    max_y = max(top + margin, bottom - int(tip_h) - margin)
    y = min(max(top + margin, y), max_y)
    return int(x), int(y)


_GEOM_RE = re.compile(r"^\s*(\d+)x(\d+)\+?(-?\d+)\+?(-?\d+)\s*$")


def resolve_window_geometry(
    saved_geom: str,
    monitors: Sequence[tuple[int, int, int, int]],
    default_w: int,
    default_h: int,
    *,
    min_grab_w: int = 120,
    min_grab_h: int = 24,
) -> str:
    """Keep saved window geometry only when its title bar is reachable on a connected monitor (EE-05)."""
    primary = monitors[0] if monitors else (0, 0, default_w, default_h)
    pl, pt, pr, pb = primary
    pw = max(1, pr - pl)
    ph = max(1, pb - pt)
    cx = pl + max(0, (pw - default_w) // 2)
    cy = pt + max(0, (ph - default_h) // 3)
    centered = f"{default_w}x{default_h}+{cx}+{cy}"

    m = _GEOM_RE.match(saved_geom or "")
    if not m:
        return centered
    w, h, x, y = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if w < 200 or h < 150:
        return centered

    need_w = min(min_grab_w, w)
    bar_bottom = y + min_grab_h
    for ml, mt, mr, mb in monitors or (primary,):
        overlap_w = min(x + w, mr) - max(x, ml)
        if overlap_w >= need_w and y >= mt - 8 and bar_bottom <= mb:
            return f"{w}x{h}+{x}+{y}"
    return centered
