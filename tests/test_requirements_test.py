"""requirements-test.txt (a plain-pip test environment) pins what uv.lock pins."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def pins(requirements: str) -> dict[str, tuple[str, ...]]:
    """Each requirement's name -> the version each of its lines pins with ``==`` ("" for one that pins none).

    A name listed more than once (a pin per environment marker) keeps every pin, so none is shadowed.

    As pip reads the file: a trailing ``\\`` continues the line, ``#`` starts a comment, a line of its
    own options (``-r``, ``--hash=…``) names no package, and a requirement's own ``--hash`` options and
    environment marker (``; python_version < "3.12"``) aren't part of its version.
    """
    out: dict[str, tuple[str, ...]] = {}
    for line in re.sub(r"\\\n", " ", requirements).splitlines():
        line = re.split(r"(^|\s)#", line, maxsplit=1)[0].strip()
        line = re.split(r"\s--?\w", " " + line, maxsplit=1)[0].strip()  # its options, --hash among them
        if not line:
            continue
        req = Requirement(line)
        exact = [s.version for s in req.specifier if s.operator == "=="]
        name = canonicalize_name(req.name)
        out[name] = (*out.get(name, ()), exact[0] if len(exact) == 1 else "")
    return out


def stale_pins(lock: str, requirements: str) -> dict[str, tuple[str, list[str]]]:
    """Each name with a pin uv.lock doesn't lock at that version: name -> (its stale pins, every version
    locked).

    A forked resolution locks one name more than once (a version per marker), so a pin matches any.
    """
    locked: dict[str, set[str]] = {}
    for p in tomllib.loads(lock)["package"]:
        locked.setdefault(canonicalize_name(p["name"]), set()).add(p.get("version"))
    pinned = pins(requirements)
    assert pinned, "requirements-test.txt pins nothing"
    stale = {n: [v for v in vs if v not in locked.get(n, ())] for n, vs in pinned.items()}
    return {n: (", ".join(vs), sorted(locked.get(n, ()))) for n, vs in stale.items() if vs}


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


def test_a_name_pinned_twice_has_each_pin_checked():
    lock = """
[[package]]
name = "numpy"
version = "2.2.6"
"""
    twice = 'numpy==2.0.0 ; python_version < "3.12"\nnumpy==2.2.6 ; python_version >= "3.12"\n'
    assert pins(twice) == {"numpy": ("2.0.0", "2.2.6")}
    assert stale_pins(lock, twice) == {"numpy": ("2.0.0", ["2.2.6"])}  # the later line doesn't hide the earlier
    assert stale_pins(lock, "numpy==2.2.6\nnumpy\n") == {"numpy": ("", ["2.2.6"])}  # nor an unpinned one


def test_requirements_test_covers_every_dependency():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    wanted = list(project["dependencies"])
    for extra in ("chain", "cli", "frames", "server", "dev"):
        wanted += [d for d in project["optional-dependencies"][extra] if not d.startswith("argus-mint")]
    names = {canonicalize_name(re.split(r"[\[<>=!~ ]", d, maxsplit=1)[0]) for d in wanted}
    names -= {"ruff"}  # lint runs via uvx
    pinned = set(pins((ROOT / "requirements-test.txt").read_text()))
    assert names <= pinned, f"missing from requirements-test.txt: {sorted(names - pinned)}"


def test_markers_hashes_and_continuations_are_not_part_of_a_pin():
    lock = """
[[package]]
name = "numpy"
version = "2.2.6"
[[package]]
name = "pydantic-core"
version = "2.33.2"
[[package]]
name = "uvicorn"
version = "0.34.0"
"""
    requirements = """\
numpy==2.2.6 ; python_version < "3.12"   # a marker
pydantic_core==2.33.2 \\
    --hash=sha256:aaaa \\
    --hash=sha256:bbbb
uvicorn[standard]==0.34.0 --hash=sha256:cccc
-r other.txt
"""
    assert pins(requirements) == {"numpy": ("2.2.6",), "pydantic-core": ("2.33.2",), "uvicorn": ("0.34.0",)}
    assert stale_pins(lock, requirements) == {}
    assert stale_pins(lock, "numpy==2.0.0 ; python_version < '3.12'") == {"numpy": ("2.0.0", ["2.2.6"])}
