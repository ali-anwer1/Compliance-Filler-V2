"""Placeholder screen for steps scheduled for later Phase 7 steps."""

from __future__ import annotations

import tkinter as tk
from typing import Any

from compliance_agent.gui import model
from compliance_agent.gui.widgets import BG, Panel, Screen, heading, muted


class PlaceholderScreen(Screen):
    """Informational panel shown for steps not built yet."""

    def __init__(self, parent: tk.Misc, app: Any, key: str) -> None:
        super().__init__(parent, app)
        self.title, body = model.placeholder_text(key)
        heading(self, self.title, 16, bg=BG).pack(anchor="w", pady=(0, 12))
        p = Panel(self)
        p.pack(fill="x")
        muted(p, body, wrap=760).pack(anchor="w")
