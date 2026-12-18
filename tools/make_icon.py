"""Write ``src/compliance_agent/gui/icon.ico`` (16, 32, 48 px): a teal rounded square with a white tick.

# ported from legacy tools/make_icon.py (teal background differentiates v2 from v1's blue icon)
Pure Python – no third-party packages required.

Usage:
    python tools/make_icon.py
    python tools/make_icon.py --out path/to/icon.ico
"""

from __future__ import annotations

import argparse
import struct
from pathlib import Path

TEAL = (0x0F, 0x76, 0x6E)
WHITE = (0xFF, 0xFF, 0xFF)
DEFAULT_OUT = Path(__file__).resolve().parent.parent / "src" / "compliance_agent" / "gui" / "icon.ico"


def _seg(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    """Return the shortest distance from point (px, py) to line segment AB."""
    vx, vy, wx, wy = bx - ax, by - ay, px - ax, py - ay
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / (vx * vx + vy * vy)))
    return ((px - ax - t * vx) ** 2 + (py - ay - t * vy) ** 2) ** 0.5


def pixels(n: int) -> list[list[tuple[int, int, int, int]]]:
    """Return ``n`` x ``n`` rows top-to-bottom of ``(r, g, b, a)`` tuples."""
    r = n * 0.22  # corner radius
    tick = [(0.24, 0.52), (0.42, 0.70), (0.76, 0.32)]  # tick vertices as fractions of n
    w = max(1.6, n * 0.11)  # stroke half-width
    out: list[list[tuple[int, int, int, int]]] = []
    for y in range(n):
        row: list[tuple[int, int, int, int]] = []
        for x in range(n):
            cx, cy = x + 0.5, y + 0.5
            dx = max(r - cx, 0.0, cx - (n - r))
            dy = max(r - cy, 0.0, cy - (n - r))
            if dx * dx + dy * dy > r * r:
                row.append((0, 0, 0, 0))
                continue
            d = min(
                _seg(cx, cy, tick[i][0] * n, tick[i][1] * n, tick[i + 1][0] * n, tick[i + 1][1] * n)
                for i in range(2)
            )
            row.append((*WHITE, 255) if d <= w else (*TEAL, 255))
        out.append(row)
    return out


def bmp(n: int) -> bytes:
    """Build a 32-bit BGRA BMP-encoded icon image (without BMP file header)."""
    rows = pixels(n)
    xor = b"".join(bytes((b, g, r, a)) for row in reversed(rows) for (r, g, b, a) in row)
    mask_row = ((n + 31) // 32) * 4
    and_mask = bytes(mask_row * n)  # alpha channel handles transparency
    header = struct.pack("<IiiHHIIiiII", 40, n, n * 2, 1, 32, 0, len(xor) + len(and_mask), 0, 0, 0, 0)
    return header + xor + and_mask


def ico(sizes: tuple[int, ...] = (16, 32, 48)) -> bytes:
    """Return a multi-resolution Windows ``.ico`` payload."""
    images = [bmp(n) for n in sizes]
    head = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for n, data in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return head + entries + b"".join(images)


def write_icon(out: Path | None = None) -> Path:
    """Write the generated ``.ico`` file to ``out`` (or ``DEFAULT_OUT``) and return the path."""
    target = Path(out) if out is not None else DEFAULT_OUT
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(ico())
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the Compliance Agent desktop/window icon.")
    parser.add_argument("--out", type=Path, default=None, help="Output .ico file path.")
    args = parser.parse_args(argv)
    written = write_icon(args.out)
    print(f"written: {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
