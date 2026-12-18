"""Tests for Phase 8 release tools (icon generator, Desktop shortcut, and user docs)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHONW = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
ICON_FILE = REPO_ROOT / "src" / "compliance_agent" / "gui" / "icon.ico"


def _load_make_icon():
    spec = importlib.util.spec_from_file_location("make_icon", REPO_ROOT / "tools" / "make_icon.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestReleaseTools(unittest.TestCase):
    def test_icon_generator_and_committed_ico(self) -> None:
        make_icon = _load_make_icon()
        self.assertEqual(make_icon.TEAL, (0x0F, 0x76, 0x6E))
        self.assertEqual(make_icon.pixels(16)[2][8], (*make_icon.TEAL, 255))
        payload = make_icon.ico()
        # ICO header: reserved=0 (2B), type=1 (2B), image count=3 (2B).
        self.assertTrue(payload.startswith(b"\x00\x00\x01\x00\x03\x00"))
        self.assertGreater(len(payload), 1000)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "app.ico"
            written = make_icon.write_icon(out)
            self.assertEqual(written, out)
            self.assertTrue(out.is_file())
            self.assertEqual(out.read_bytes(), payload)

        self.assertTrue(ICON_FILE.is_file(), f"Missing committed icon: {ICON_FILE}")
        self.assertTrue(ICON_FILE.read_bytes().startswith(b"\x00\x00\x01\x00\x03\x00"))

    @unittest.skipUnless(
        sys.platform == "win32" and PYTHONW.is_file(),
        "Requires Windows and .venv\\Scripts\\pythonw.exe",
    )
    def test_make_shortcut_writes_valid_lnk_in_temp_dir(self) -> None:
        script = REPO_ROOT / "tools" / "make_shortcut.ps1"
        self.assertTrue(script.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script),
                    "-OutputDir",
                    str(out_dir),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            lnk = out_dir / "Compliance Agent v2.lnk"
            self.assertTrue(lnk.is_file(), msg=f"Expected shortcut not found: {lnk}")

            # Read back the .lnk metadata via WScript.Shell to verify its target and icon.
            ps_check = (
                "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:TEST_LNK); "
                "@{ TargetPath=$s.TargetPath; Arguments=$s.Arguments; "
                "WorkingDirectory=$s.WorkingDirectory; IconLocation=$s.IconLocation } | ConvertTo-Json"
            )
            env_vars = {**os.environ, "TEST_LNK": str(lnk)}
            inspect = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_check],
                capture_output=True,
                text=True,
                env=env_vars,
                check=False,
            )
            self.assertEqual(inspect.returncode, 0, msg=inspect.stderr or inspect.stdout)
            meta = json.loads(inspect.stdout)
            self.assertEqual(Path(meta["TargetPath"]).resolve(), PYTHONW.resolve())
            self.assertIn("Compliance Agent.pyw", meta["Arguments"])
            self.assertEqual(Path(meta["WorkingDirectory"]).resolve(), REPO_ROOT.resolve())
            self.assertTrue(meta["IconLocation"].lower().startswith(str(ICON_FILE.resolve()).lower()))

    def test_docs_and_help_menu_targets_exist(self) -> None:
        expected_docs = (
            "README.md",
            "docs/guides/setup.md",
            "docs/guides/how-it-works.md",
            "docs/guides/limitations.md",
            "docs/guides/commands.md",
            "docs/guides/developers.md",
        )
        for rel in expected_docs:
            self.assertTrue((REPO_ROOT / rel).is_file(), msg=f"Missing doc: {rel}")

        gui_main_text = (REPO_ROOT / "src" / "compliance_agent" / "gui" / "main.py").read_text(encoding="utf-8")
        for rel in ("README.md", "docs/guides/setup.md", "docs/guides/how-it-works.md", "docs/guides/limitations.md"):
            self.assertIn(f'"{rel}"', gui_main_text)

    def test_cr07_setup_script_writes_pth_without_bom(self) -> None:
        setup_ps1 = (REPO_ROOT / "tools" / "setup.ps1").read_text(encoding="utf-8")
        self.assertIn("UTF8Encoding($false)", setup_ps1)
        self.assertNotIn("Set-Content -Path $pthFile", setup_ps1)

        if sys.platform == "win32":
            with tempfile.TemporaryDirectory() as tmp:
                pth = Path(tmp) / "compliance_agent.pth"
                ps_cmd = (
                    '[System.IO.File]::WriteAllText('
                    '$env:TEST_PTH, "$env:TEST_SRC`r`n", '
                    '(New-Object System.Text.UTF8Encoding($false)))'
                )
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    env={**os.environ, "TEST_PTH": str(pth), "TEST_SRC": str(REPO_ROOT / "src")},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
                raw = pth.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                self.assertEqual(raw.decode("utf-8").strip(), str(REPO_ROOT / "src"))

    def test_ee08_benchmark_scale_smoke(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "benchmark_scale", REPO_ROOT / "tools" / "benchmark_scale.py"
        )
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        timings = mod.run_benchmark(num_products=6, num_attrs=10, num_reqs=6)
        self.assertEqual(len(timings), 6)
        self.assertTrue(all(elapsed >= 0.0 for _, elapsed in timings))
