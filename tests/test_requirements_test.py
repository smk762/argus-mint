"""requirements-test.txt (a plain-pip test environment) pins what uv.lock pins."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def pins(requirements: str) -> list[Requirement]:
    """The file's requirements, a name listed twice (a pin per environment marker) included. Any other kind of line
    (``-r``, ``--hash``, a continuation) is an InvalidRequirement."""
    lines = (re.split(r"(?:^|\s)#", line)[0].strip() for line in requirements.splitlines())
    return [Requirement(line) for line in lines if line]


def stale_pins(lock: str, requirements: str) -> list[str]:
    """The requirements that aren't ``==`` a version uv.lock locks (a forked resolution locks one name at several)."""
    locked = {f"{canonicalize_name(p['name'])}=={p.get('version')}" for p in tomllib.loads(lock)["package"]}
    pinned = pins(requirements)
    assert pinned, "requirements-test.txt pins nothing"
    return [str(r) for r in pinned if f"{canonicalize_name(r.name)}{r.specifier}" not in locked]


def test_requirements_test_matches_the_lock():
    stale = stale_pins((ROOT / "uv.lock").read_text(), (ROOT / "requirements-test.txt").read_text())
    assert not stale, f"requirements-test.txt differs from uv.lock: {stale}"


def test_a_name_locked_twice_matches_either_version_and_nothing_else():
    lock = """
[[package]]
name = "numpy"
version = "2.2.6"
[[package]]
name = "numpy"
version = "2.3.1"
"""
    assert stale_pins(lock, "numpy==2.2.6") == []  # the earlier entry, which a dict by name would drop
    assert stale_pins(lock, "numpy==2.3.1") == []
    assert stale_pins(lock, "numpy==2.0.0") == ["numpy==2.0.0"]


def test_a_name_pinned_twice_has_each_pin_checked():
    lock = """
[[package]]
name = "numpy"
version = "2.2.6"
"""
    twice = 'numpy==2.0.0 ; python_version < "3.12"\nnumpy==2.2.6 ; python_version >= "3.12"\n'
    assert stale_pins(lock, twice) == ['numpy==2.0.0; python_version < "3.12"']  # the later line doesn't hide it
    assert stale_pins(lock, "numpy==2.2.6\nnumpy\n") == ["numpy"]  # nor an unpinned one


def test_requirements_test_covers_every_dependency():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    wanted = list(project["dependencies"])
    for extra in ("chain", "cli", "frames", "server", "dev"):
        wanted += [d for d in project["optional-dependencies"][extra] if not d.startswith("argus-mint")]
    names = {canonicalize_name(Requirement(d).name) for d in wanted}
    names -= {"ruff"}  # lint runs via uvx
    pinned = {canonicalize_name(r.name) for r in pins((ROOT / "requirements-test.txt").read_text())}
    assert names <= pinned, f"missing from requirements-test.txt: {sorted(names - pinned)}"
