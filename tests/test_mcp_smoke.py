"""Spec 036, slice 4: the smoke script that CI runs on every system."""

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "mcp_smoke.py"


def test_serve_starts_with_empty_lists_and_lists_34_tools() -> None:
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, timeout=90
    )
    assert (done.returncode, done.stdout) == (0, "tools: 34\n"), done.stderr
