"""Checks for rows of INVARIANTS.md (and CLAUDE.md's "Must never happen" gaps) that no behaviour test covers.

Each test names the rule it holds. If one fails, the rule was broken: fix the change, not the test.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

PURE_CORE = ("_codec", "templates", "metadata", "merkle", "vouchers", "siwe", "projects", "spoilers")
NETWORK_MODULES = (
    "httpx",
    "requests",
    "urllib3",
    "aiohttp",
    "websockets",
    "web3",
    *(f"argus_mint.{m}" for m in ("chain", "ledger", "indexer", "darkroom", "pin", "render", "bios", "gpu", "server")),
)


def test_the_pure_core_imports_no_network_client():
    """Hard rule 8: the pure core does no I/O, so it imports no HTTP, RPC or IPFS client."""
    code = (
        "import sys, json\n"
        + "".join(f"import argus_mint.{m}\n" for m in PURE_CORE)
        + f"print(json.dumps(sorted(m for m in {list(NETWORK_MODULES)!r} if m in sys.modules)))"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}  # this tree's code, whatever is installed
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env).stdout
    assert json.loads(out) == [], "a pure-core module pulled in a network client"


def _abi(name: str) -> list[dict]:
    doc = json.loads((ROOT / "src" / "argus_mint" / "abi" / f"{name}.json").read_text())
    return doc["abi"] if isinstance(doc, dict) else doc


PAYOUT_WORDS = re.compile(r"stake|reward|dividend|yield|claim|distribut|payout|share|interest|vest", re.IGNORECASE)
ERC20_ONLY = {"transfer", "decimals", "allowance", "increaseAllowance", "decreaseAllowance"}


@pytest.mark.parametrize("contract", ["Card", "Deed", "Ledger"])
def test_no_contract_pays_out(contract):
    """Hard rule 5: no fungible token, revenue share or staking. The only ETH in is a card's
    price (Card.mint); the only way out is the admin's withdraw of those proceeds."""
    fns = [x for x in _abi(contract) if x["type"] == "function"]
    names = {f["name"] for f in fns}
    assert not names & ERC20_ONLY, f"{contract} has an ERC-20 surface"
    assert not [n for n in names if PAYOUT_WORDS.search(n)], f"{contract} has a payout-shaped function"
    # Every entry, not just functions: a payable receive() or fallback() takes ETH too. Each callable entry
    # must say its mutability, so the check can't pass for an ABI written in another shape; an older ABI's
    # boolean `payable` counts too.
    callable_ = [x for x in _abi(contract) if x["type"] in ("function", "fallback", "receive", "constructor")]
    assert all("stateMutability" in x or "payable" in x for x in callable_), f"{contract}: an entry without mutability"
    payable = sorted(
        f"{x['type']}:{x.get('name', '')}"
        for x in callable_
        if x.get("stateMutability") == "payable" or x.get("payable") is True
    )
    assert payable == (["function:mint"] if contract == "Card" else [])


# An option whose name says it takes a secret: a key, a keystore's password, a recovery phrase.
SECRET_OPTION = re.compile(
    r"private|secret|mnemonic|seed.?phrase|signer.?key|pass(word|phrase|wd)|pwd|^-*(key|pk|sk)$", re.IGNORECASE
)
# Short flags say nothing of what they take, so each is listed here with what it is: none yet.
SHORT_FLAGS: dict[str, str] = {}


def _takes_a_secret(opt: str) -> bool:
    return bool(SECRET_OPTION.search(opt)) or (re.fullmatch(r"-[^-]", opt) is not None and opt not in SHORT_FLAGS)


@pytest.mark.parametrize(
    ("opt", "secret"),
    [("--private-key", True), ("--key", True), ("-k", True), ("--password", True), ("--passphrase", True),
     ("--keystore-pwd", True), ("--pk", True), ("--sk", True), ("--mnemonic", True), ("--seed-phrase", True),
     ("--account", False), ("--seed", False), ("--token-id", False), ("--keystore", False), ("--rpc-url", False)],
)  # fmt: skip
def test_the_secret_option_check_knows_a_secret_when_it_names_one(opt, secret):
    assert _takes_a_secret(opt) is secret


def test_no_cli_option_takes_a_key():
    """A signer key never goes on the command line: --account names a keystore, else $ARGUS_MINT_SIGNER_KEY."""
    pytest.importorskip("typer")
    import typer.main

    from argus_mint.cli import app

    found: list[str] = []

    def walk(cmd, path: str) -> None:
        for p in cmd.params:
            for opt in (p.name or "", *getattr(p, "opts", ()), *getattr(p, "secondary_opts", ())):
                if _takes_a_secret(opt):
                    found.append(f"{path} {opt}")
        for name, sub in getattr(cmd, "commands", {}).items():
            walk(sub, f"{path} {name}")

    walk(typer.main.get_command(app), "argus-mint")
    assert found == []


# OpenZeppelin v5.4.0. OZ >= 5.5 emits `clz`, which needs Osaka; bump this, the submodule and
# evm_version together, and only after checking Base runs Osaka (docs/adr/0011).
OZ_V5_4_0 = "c64a1edb67b6e3f4a15cca8909c9482ad33a02b0"


def test_openzeppelin_and_evm_version_move_together():
    foundry = tomllib.loads((ROOT / "contracts" / "foundry.toml").read_text())
    assert foundry["profile"]["default"]["evm_version"] == "cancun"
    try:
        tree = subprocess.run(
            ["git", "-C", str(ROOT), "ls-tree", "HEAD", "contracts/lib/openzeppelin-contracts"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    if not tree:
        pytest.skip("not a git checkout")
    assert tree[2] == OZ_V5_4_0, "OpenZeppelin moved: move evm_version with it (and this pin)"


def _container_ports(mapping: str) -> range:
    """The container ports a short-syntax mapping publishes: its last ``:`` field, a port or a range."""
    lo, _, hi = mapping.split("/")[0].rsplit(":", 1)[-1].partition("-")
    try:
        return range(int(lo), int(hi or lo) + 1)
    except ValueError:  # not a number (an unexpanded variable): can't tell, so take it as the RPC's
        return range(5001, 5002)


def _rpc_problems(ports: list) -> list[str]:
    """Each kubo port mapping that could publish the RPC (5001) beyond loopback."""
    bad = []
    for p in ports:
        if isinstance(p, dict):  # long syntax
            if int(p.get("target", 0)) == 5001 and p.get("host_ip") != "127.0.0.1":
                bad.append(str(p))
        elif 5001 in _container_ports(str(p)) and not re.fullmatch(
            r"127\.0\.0\.1:(\$\{[A-Z_]+:-\d+\}|\d+):5001(/tcp)?", str(p)
        ):
            bad.append(str(p))
    return bad


def test_kubo_rpc_is_published_on_localhost_only():
    """The Kubo RPC (5001) is admin-level: compose publishes it on 127.0.0.1, and the environment can
    move only its port, never its address."""
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    ports = compose["services"]["kubo"]["ports"]
    assert any(str(p).endswith(":5001") for p in ports), "kubo's RPC isn't published at all"
    assert _rpc_problems(ports) == []
    # what the check refuses: an address from the environment, all interfaces, the long syntax without one,
    # and a port range that takes 5001 in
    assert _rpc_problems(["${IPFS_API_PUBLISH:-127.0.0.1:5001}:5001", "0.0.0.0:5001:5001", "5001:5001", "5001",
                          {"target": 5001, "published": 5001}, "0.0.0.0:5000-5002:5000-5002",
                          "5000-5002:5000-5002/tcp", "4001-5001"]) == [  # fmt: skip
        "${IPFS_API_PUBLISH:-127.0.0.1:5001}:5001", "0.0.0.0:5001:5001", "5001:5001", "5001",
        "{'target': 5001, 'published': 5001}", "0.0.0.0:5000-5002:5000-5002", "5000-5002:5000-5002/tcp",
        "4001-5001",
    ]  # fmt: skip
    assert _rpc_problems(["4001:4001", "0.0.0.0:8080:8080", "5002-5010:5002-5010"]) == []


def _instructions(dockerfile: str) -> list[tuple[str, str]]:
    """``(KEYWORD, arguments)`` for each Dockerfile instruction, as Docker reads them: keywords in any
    case and indented or not, backslash continuations joined, comment and blank lines dropped."""
    out: list[tuple[str, str]] = []
    buf = ""
    for line in dockerfile.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        keyword, _, args = (buf + s).partition(" ")
        out.append((keyword.upper(), " ".join(args.split())))
        buf = ""
    return out


def _users(dockerfile: str) -> list[str]:
    return [args.split()[0] for keyword, args in _instructions(dockerfile) if keyword == "USER" and args]


WRITABLE = ("/app/templates", "/app/frames", "/app/bios", "/app/projects", "/app/library", "/app/training")


def _unprivileged_problems(dockerfile: str) -> list[str]:
    """Why an image built from ``dockerfile`` would run as root, or its user couldn't write what the
    service writes (the reviewed files, library/ and training/ under /app, and /data), or could write
    more (/app itself, where the code and gpu-tenant.yaml are)."""
    ins = _instructions(dockerfile)
    keywords = [k for k, _ in ins]
    users = _users(dockerfile)
    if not users:
        return ["the Dockerfile sets no USER, so the service runs as root"]
    problems = []
    if users[-1] != "mint":
        problems.append(f"the Dockerfile ends on USER {users[-1]}, not mint")
    last_user = max(i for i, k in enumerate(keywords) if k == "USER")
    if "CMD" not in keywords or last_user > keywords.index("CMD"):
        problems.append("USER must come before CMD")
    runs = [(i, a) for i, (k, a) in enumerate(ins) if k == "RUN"]
    if not any(re.search(r"useradd --uid 1000 --gid 1000 .*--home-dir /home/mint", a) for _, a in runs):
        problems.append("no useradd of mint as uid 1000 with /home/mint")
    owned: dict[str, int] = {}  # path -> the instruction that chowns it to mint
    for i, a in runs:
        for cmd in a.split("&&"):
            words = cmd.split()
            if words[:1] == ["chown"]:
                args = [w for w in words[1:] if not w.startswith("-")]
                if args and args[0] in ("mint:mint", "mint", "1000:1000"):
                    # /app/, /app/. and /app/* are /app
                    owned |= dict.fromkeys((posixpath.normpath(re.sub(r"/\*$", "", a)) for a in args[1:]), i)
    if "/app" in owned:
        problems.append("mint owns /app itself, so it could replace the code or gpu-tenant.yaml beside it")
    copies = [i for i, (k, a) in enumerate(ins) if k in ("COPY", "ADD") and not a.startswith("--from")]
    for d in WRITABLE:
        if d not in owned:
            problems.append(f"{d} isn't chowned to mint")
        elif copies and owned[d] < max(copies):
            problems.append(f"{d} is chowned before the last COPY/ADD, so the copied files stay root's")
    if "/data" not in owned:
        problems.append("/data isn't chowned to mint")
    elif "VOLUME" in keywords and owned["/data"] > keywords.index("VOLUME"):
        problems.append("chown /data before VOLUME, or a new volume starts root-owned")
    return problems


def test_the_image_runs_unprivileged():
    """The service image ends on a non-root USER, set before the CMD, and that user owns what the
    service writes: the reviewed files under /app (reviews and guard verdicts go into them), its
    library/ and training/, and /data; never /app itself."""
    assert _unprivileged_problems((ROOT / "Dockerfile").read_text()) == []


GOOD = """FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /bin/
WORKDIR /app
COPY . .
RUN useradd --uid 1000 --gid 1000 --create-home --home-dir /home/mint mint \\
    && mkdir -p /data && chown mint:mint /data \\
    && chown -R mint:mint /app/templates /app/frames /app/bios \\
       /app/projects /app/library /app/training
USER mint
VOLUME /data
CMD ["argus-mint", "serve"]
"""


@pytest.mark.parametrize(
    ("dockerfile", "problem"),
    [
        (GOOD + "user root\n", "ends on USER root"),  # Docker reads keywords in any case
        (GOOD + "  USER 0\n", "ends on USER 0"),  # and indented
        (GOOD.replace("USER mint\n", ""), "sets no USER"),
        (GOOD.replace("COPY . .\n", "") + "COPY . .\n", "chowned before the last COPY/ADD"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app /data"), "mint owns /app itself"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app/. /data"), "mint owns /app itself"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app// /data"), "mint owns /app itself"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app/./ /data"), "mint owns /app itself"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app/* /data"), "mint owns /app itself"),
        (GOOD.replace(" \\\n       /app/projects", ""), "/app/projects isn't chowned"),
    ],
)
def test_the_unprivileged_check_catches_each_way_back_to_root(dockerfile, problem):
    assert _unprivileged_problems(GOOD) == []  # continuation lines are read as one instruction
    assert any(problem in p for p in _unprivileged_problems(dockerfile)), _unprivileged_problems(dockerfile)


def test_compose_runs_mint_as_the_image_user():
    """compose doesn't override the image's user back to root, and with no user of its own it builds
    this Dockerfile, whose USER (checked above) is then the one that runs."""
    mint = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["mint"]
    build = mint.get("build")
    assert build in (".", {"context": "."}), f"compose builds mint from {build!r}, not this Dockerfile"
    users = _users((ROOT / "Dockerfile").read_text())
    user = str(mint.get("user") or (users[-1] if users else "root"))
    assert user.split(":")[0] not in ("root", "0"), f"compose runs mint as {user}"


SECRETS = (
    ".git",
    "**/.env",
    "**/.env.*",
    "**/secrets",
    "**/*.key",
    "**/*.pem",
    "**/keystore*",
    "**/keystores",
    ".claude",
)


def test_the_image_build_context_leaves_secrets_out():
    """`COPY . .` takes the build context: .dockerignore keeps env files, keys and keystores out of the
    image (a file deleted in a later layer is still in the image's history)."""
    lines = [ln.strip() for ln in (ROOT / ".dockerignore").read_text().splitlines()]
    patterns = [ln for ln in lines if ln and not ln.startswith("#")]
    assert [p for p in SECRETS if p not in patterns] == []
    assert [p for p in patterns if p.startswith("!")] == [], "a re-include could bring a secret back"
