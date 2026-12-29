"""Regression checks for scripts/kubo-vps.sh."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "kubo-vps.sh"


def test_kubo_vps_script_syntax_is_valid():
    res = subprocess.run(["bash", "-n", str(SCRIPT)], check=False, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_kubo_vps_restarts_daemon_on_rerun():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "systemctl enable --now ipfs" not in text
    assert "systemctl enable ipfs" in text
    assert "systemctl restart ipfs" in text
