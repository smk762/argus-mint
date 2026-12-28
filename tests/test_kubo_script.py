"""scripts/kubo-vps.sh, run against stand-ins for everything it would change on the host."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "kubo-vps.sh"
# like Kubo: `init` makes the repo's config, and `config` fails without one. The daemon's `api` file is there at once.
IPFS = """#!/bin/sh
echo "$*" >> "$LOG"
case $1 in
  init) mkdir -p "$IPFS_PATH" && touch "$IPFS_PATH/config" "$IPFS_PATH/api" ;;
  config) [ -f "$IPFS_PATH/config" ] || { echo "no IPFS repo found" >&2; exit 1; } ;;
esac
"""


@pytest.mark.parametrize("state", ["absent", "empty", "initialised"])
def test_the_repo_is_initialised_unless_it_already_is(tmp_path, state):
    fakes, repo, log = tmp_path / "bin", tmp_path / "ipfs", tmp_path / "log"
    fakes.mkdir()
    for name, text in {"ipfs": IPFS, "sudo": "#!/bin/sh\ncat > /dev/null\n", "curl": "#!/bin/sh\nexit 9\n"}.items():
        (fakes / name).write_text(text)
        (fakes / name).chmod(0o755)
    if state != "absent":
        repo.mkdir()
    if state == "initialised":
        (repo / "config").touch()
        (repo / "api").touch()
    env = {"PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path), "IPFS_PATH": str(repo)}
    done = subprocess.run(
        ["bash", str(SCRIPT)], env=env | {"LOG": str(log), "KUBO_BIN": str(fakes / "ipfs")},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert ("init --profile server" in log.read_text().splitlines()) is (state != "initialised")
