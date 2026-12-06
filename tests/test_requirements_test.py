"""requirements-test.txt (a plain-pip test environment) pins what uv.lock pins."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def stale_pins(lock: str, requirements: str) -> dict[str, tuple[str, list[str]]]:
    """Each pin uv.lock doesn't lock at that version: name -> (pinned, every version locked).

    A forked resolution locks one name more than once (a version per marker), so a pin matches any.
    """
    locked: dict[str, set[str]] = {}
    for p in tomllib.loads(lock)["package"]:
        locked.setdefault(canonicalize_name(p["name"]), set()).add(p.get("version"))
    pins = {}
    for line in requirements.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, version = line.partition("==")
            pins[canonicalize_name(name.split("[", 1)[0])] = version
    assert pins, "requirements-test.txt pins nothing"
    return {n: (v, sorted(locked.get(n, ()))) for n, v in pins.items() if v not in locked.get(n, ())}


def test_requirements_test_matches_the_lock():
    stale = stale_pins((ROOT / "uv.lock").read_text(), (ROOT / "requirements-test.txt").read_text())
    assert not stale, f"requirements-test.txt differs from uv.lock (pinned, locked): {stale}"


def test_a_name_locked_twice_matches_either_version_and_nothing_else():
    lock = """
[[package]]
name = "numpy"
version = "2.2.6"
[[package]]
name = "numpy"
version = "2.3.1"
"""
    assert stale_pins(lock, "numpy==2.2.6") == {}  # the earlier entry, which a dict by name would drop
    assert stale_pins(lock, "numpy==2.3.1") == {}
    assert stale_pins(lock, "numpy==2.0.0") == {"numpy": ("2.0.0", ["2.2.6", "2.3.1"])}


def test_requirements_test_covers_every_dependency():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    wanted = list(project["dependencies"])
    for extra in ("chain", "cli", "frames", "server", "dev"):
        wanted += [d for d in project["optional-dependencies"][extra] if not d.startswith("argus-mint")]
    names = {canonicalize_name(re.split(r"[\[<>=!~ ]", d, maxsplit=1)[0]) for d in wanted}
    names -= {"ruff"}  # lint runs via uvx
    pinned = {
        canonicalize_name(re.split(r"[\[=]", line.strip(), maxsplit=1)[0])
        for line in (ROOT / "requirements-test.txt").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert names <= pinned, f"missing from requirements-test.txt: {sorted(names - pinned)}"
