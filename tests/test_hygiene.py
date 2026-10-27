"""The repo itself must satisfy tools/hygiene.py and ruff (run: .venv/Scripts/python.exe tools/hygiene.py)."""

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import hygiene  # noqa: E402


def test_repo_passes_hygiene_quickly():
    start = time.monotonic()
    violations = hygiene.check_all()
    assert not violations, "\n" + "\n".join(violations)
    assert time.monotonic() - start < 5


def test_ruff_is_clean():
    r = subprocess.run([sys.executable, "-m", "ruff", "check", "."], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
