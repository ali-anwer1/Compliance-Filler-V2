"""Compliance Agent v2 – desktop GUI launcher (double-click or run with pythonw)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from compliance_agent.gui.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
