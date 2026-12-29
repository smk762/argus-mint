"""Checks for rows of INVARIANTS.md (and CLAUDE.md's "Must never happen" gaps) that no behaviour test covers.

Each test names the rule it holds. If one fails, the rule was broken: fix the change, not the test.
"""

from __future__ import annotations

import ast
import functools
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
    return json.loads((ROOT / "src" / "argus_mint" / "abi" / f"{name}.json").read_text())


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
    # must say its mutability, so the check can't pass for an ABI written in another shape.
    callable_ = [x for x in _abi(contract) if x["type"] in ("function", "fallback", "receive", "constructor")]
    assert all("stateMutability" in x for x in callable_), f"{contract}: an entry without mutability"
    payable = sorted(f"{x['type']}:{x.get('name', '')}" for x in callable_ if x["stateMutability"] == "payable")
    assert payable == (["function:mint"] if contract == "Card" else [])


# An option whose name says it takes a secret: a key, a keystore's password, a recovery phrase.
SECRET_OPTION = re.compile(
    r"private|secret|mnemonic|seed.?phrase|key(.?file)?$|pass(word|phrase|wd)|pwd|^-*(pk|sk)$", re.IGNORECASE
)
# Short flags say nothing of what they take, so each is listed here with what it is: none yet.
SHORT_FLAGS: dict[str, str] = {}


def _takes_a_secret(opt: str) -> bool:
    return bool(SECRET_OPTION.search(opt)) or (re.fullmatch(r"-[^-]", opt) is not None and opt not in SHORT_FLAGS)


@pytest.mark.parametrize(
    ("opt", "secret"),
    [("--private-key", True), ("--key", True), ("-k", True), ("--password", True), ("--passphrase", True),
     ("--keystore-pwd", True), ("--pk", True), ("--sk", True), ("--mnemonic", True), ("--seed-phrase", True),
     ("--signing-key", True), ("--wallet-key", True), ("--key-file", True),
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
    assert tree, "contracts/lib/openzeppelin-contracts is gone: move this pin with it"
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
    case, indented or not and with any whitespace after them, backslash continuations joined (one on the
    last line included), comment and blank lines dropped."""
    out: list[str] = []
    buf = ""
    for line in dockerfile.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        out.append(buf + s)
        buf = ""
    if buf.strip():  # the file ended on a continuation: Docker runs what it has
        out.append(buf)
    return [(words[0].upper(), " ".join(words[1:])) for words in map(str.split, out)]


def _final_stage(dockerfile: str) -> list[tuple[str, str]]:
    """The instructions of the image that ships: the last ``FROM`` stage. A chown or USER in an earlier
    (builder) stage says nothing about it."""
    ins = _instructions(dockerfile)
    starts = [i for i, (k, _) in enumerate(ins) if k == "FROM"]
    return ins[starts[-1] :] if starts else ins


def _users(dockerfile: str) -> list[str]:
    return [args.split()[0] for keyword, args in _final_stage(dockerfile) if keyword == "USER" and args]


WRITABLE = ("/app/templates", "/app/frames", "/app/bios", "/app/projects", "/app/library")


def _is_mint(owner: str) -> bool:
    return owner.split(":")[0] in ("mint", "1000")


def _copy_parts(args: str) -> tuple[dict[str, str], list[str]]:
    """``({flag: value}, [sources..., destination])`` of a COPY/ADD, in shell or JSON form."""
    words = args.split()
    flags = {}
    while words and words[0].startswith("--"):
        name, _, value = words.pop(0)[2:].partition("=")
        flags[name] = value
    rest = " ".join(words)
    paths = json.loads(rest) if rest.startswith("[") else words
    return flags, paths


def _image_path(workdir: str, p: str) -> str:
    """``p`` as a path in the image, relative ones against ``workdir``; /app/, /app/. and /app/* are /app."""
    return posixpath.normpath(posixpath.join(workdir, re.sub(r"/\*$", "", p)))


def _under(p: str, parent: str) -> bool:
    return posixpath.commonpath((p, parent)) == parent


def _unprivileged_problems(dockerfile: str) -> list[str]:  # nosemgrep: dockerfile-user-copy local uid/gid/home check
    """Why an image built from ``dockerfile`` would run as root, or its user couldn't write what the
    service writes (the reviewed files, library/ under /app, and /data), or could write
    more (/app itself, where the code and gpu-tenant.yaml are). Only the final build stage counts.
    Ownership comes from ``chown`` in a RUN (each command of a ``&&``, ``||``, ``;`` or ``|`` chain)
    and from ``COPY/ADD --chown``; relative paths resolve against the WORKDIR in force."""
    ins = _final_stage(dockerfile)
    keywords = [k for k, _ in ins]
    users = _users(dockerfile)
    if not users:
        return ["the Dockerfile sets no USER, so the service runs as root"]
    problems = []
    if users[-1] != "mint":
        problems.append(f"the Dockerfile ends on USER {users[-1]}, not mint")
    runs = [(i, a) for i, (k, a) in enumerate(ins) if k == "RUN"]
    # nosemgrep: dockerfile-user-copy local uid/gid/home check alongside chown invariants
    if not any(re.search(r"useradd --uid 1000 --gid 1000 .*--home-dir /home/mint(\s|$)", a) for _, a in runs):
        problems.append("no useradd of mint as uid 1000 with /home/mint")
    owned: dict[str, int] = {}  # path -> the last instruction that gives it to mint
    copies = []  # instructions that copy files in as root
    workdir = "/"
    for i, (k, a) in enumerate(ins):
        path = functools.partial(_image_path, workdir)
        if k == "WORKDIR":
            workdir = path(a)
        elif k == "RUN":
            if a.startswith("["):
                problems.append(f"RUN {a}: write it in shell form, so its chowns are read here")
            for cmd in re.split(r"&&|\|\|?|;", a):
                words = cmd.split()
                if words[:1] == ["chown"]:
                    args = [w for w in words[1:] if not w.startswith("-")]
                    paths = [path(p) for p in args[1:]]
                    if args and _is_mint(args[0]):
                        owned |= dict.fromkeys(paths, i)
                    else:  # taken back from mint, with what is under it
                        owned = {o: n for o, n in owned.items() if not any(_under(o, p) for p in paths)}
        elif k in ("COPY", "ADD"):
            flags, paths = _copy_parts(a)
            if paths and _is_mint(flags.get("chown", "")):
                owned[path(paths[-1])] = i
            elif "from" not in flags or any(_under(d, path(paths[-1])) or _under(path(paths[-1]), d) for d in WRITABLE):
                copies.append(i)
    for p in owned:
        if p == "/app" or "/app".startswith(p.rstrip("/") + "/"):
            problems.append("mint owns /app itself, so it could replace the code or gpu-tenant.yaml beside it")
        elif p.startswith("/app/") and not any(p == d or p.startswith(d + "/") for d in WRITABLE):
            problems.append(f"mint owns {p}, under /app but outside the dirs the service writes")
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
    """The service image ends on a non-root USER, and that user owns what the service writes:
    the reviewed files under /app (reviews and guard verdicts go into them), its
    library/, and /data; never /app itself."""
    assert _unprivileged_problems((ROOT / "Dockerfile").read_text()) == []


def _copy_from_unpinned(text: str) -> list[str]:
    """COPY/ADD --from values that name an external image without an @sha256 digest.

    A stage index (``--from=0``) and a stage name (Docker names are case-insensitive) are internal.
    """
    ins = _instructions(text)
    stages = {a.split()[-1].lower() for k, a in ins if k == "FROM" and " AS " in a.upper()}
    bad = []
    for k, a in ins:
        if k not in ("COPY", "ADD"):
            continue
        flags, _ = _copy_parts(a)
        src = flags.get("from")
        if not src or src.isdigit() or src.lower() in stages:
            continue
        if not re.search(r"@sha256:[0-9a-f]{64}$", src):
            bad.append(f"unpinned external image in {k} --from={src}")
    return bad


def test_dockerfile_copy_from_images_are_digest_pinned():
    """External images pulled by COPY --from=<image> are pinned by immutable @sha256 digest."""
    assert _copy_from_unpinned((ROOT / "Dockerfile").read_text()) == []


def test_copy_from_stage_index_and_name_are_internal(monkeypatch, tmp_path):
    """`--from=0` and a stage name in another case are earlier stages, not unpinned images."""
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.12-slim AS Builder\n"
        "COPY --from=0 /uv /uv\n"
        "COPY --from=builder /uvx /uvx\n"
        "FROM python:3.12-slim\n"
        "COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:"
        "32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/\n"
    )
    monkeypatch.setattr("tests.test_must_never.ROOT", tmp_path)
    test_dockerfile_copy_from_images_are_digest_pinned()


GOOD = """FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/
WORKDIR /app
COPY . .
RUN useradd --uid 1000 --gid 1000 --create-home --home-dir /home/mint mint \\
    && mkdir -p /data && chown mint:mint /data \\
    && chown -R mint:mint /app/templates /app/frames /app/bios \\
       /app/projects /app/library
USER mint
VOLUME /data
CMD ["argus-mint", "serve"]
"""


@pytest.mark.parametrize(
    ("dockerfile", "problem"),
    [
        (GOOD + "user root\n", "ends on USER root"),  # Docker reads keywords in any case
        (GOOD + "  USER 0\n", "ends on USER 0"),  # and indented
        (GOOD + "USER\troot\n", "ends on USER root"),  # and with a tab after them
        (GOOD + "USER root \\\n", "ends on USER root"),  # and a last line that ends in a continuation
        (GOOD.replace("USER mint\n", ""), "sets no USER"),
        (GOOD.replace("COPY . .\n", "") + "COPY . .\n", "chowned before the last COPY/ADD"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app /data"), "mint owns /app itself"),
        (GOOD.replace("--home-dir /home/mint", "--home-dir /home/mint2"), "no useradd of mint as uid 1000"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app/. /data"), "mint owns /app itself"),
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /app/* /data"), "mint owns /app itself"),
        (GOOD.replace(" \\\n       /app/projects", ""), "/app/projects isn't chowned"),
        # COPY/ADD --chown hands mint what it copies, /app included
        (GOOD.replace("COPY . .", "COPY --chown=mint:mint . ."), "mint owns /app itself"),
        (GOOD.replace("COPY . .", "ADD --chown=1000:1000 . /app"), "mint owns /app itself"),
        (GOOD + "COPY --chown=mint src /app/src\n", "mint owns /app/src"),
        # a parent of /app is /app too
        (GOOD.replace("chown mint:mint /data", "chown -R mint / /data"), "mint owns /app itself"),
        (GOOD.replace("chown mint:mint /data", "chown -R mint /app/.. /data"), "mint owns /app itself"),
        (GOOD.replace("chown mint:mint /data", "chown -R mint:mint . /data"), "mint owns /app itself"),
        # what is handed to mint can be taken back later
        (GOOD + "RUN chown -R root:root /app/templates\n", "/app/templates isn't chowned"),
        (GOOD + "COPY --from=build /t /app/templates\n", "chowned before the last COPY/ADD"),
        (GOOD + 'RUN ["chown", "-R", "mint", "/app"]\n', "write it in shell form"),
        # each command of a ; or || chain is read on its own
        (GOOD.replace("chown mint:mint /data", "chown mint:mint /data; chown -R mint /app"), "mint owns /app"),
        (GOOD.replace("chown mint:mint /data", "true || chown mint /app"), "mint owns /app itself"),
        # only the final stage ships: a builder stage's chown and USER don't count
        (
            "FROM python:3.12-slim AS build\nRUN chown -R mint:mint /app/templates /app/frames /app/bios "
            "/app/projects /app/library /data\nUSER mint\n"
            + GOOD.replace("chown -R mint:mint /app/templates", "chown -R root /app/templates"),
            "/app/templates isn't chowned",
        ),
        (
            "FROM python:3.12-slim AS build\nUSER mint\n" + GOOD.replace("USER mint\n", ""),
            "sets no USER",
        ),
        # trailing continuation at EOF is still executed by Docker
        (GOOD + "RUN chown -R mint /app \\", "mint owns /app itself"),
    ],
)
def test_the_unprivileged_check_catches_each_way_back_to_root(dockerfile, problem):
    assert _unprivileged_problems(GOOD) == []  # continuation lines are read as one instruction
    assert any(problem in p for p in _unprivileged_problems(dockerfile)), _unprivileged_problems(dockerfile)


@pytest.mark.parametrize(
    "dockerfile",
    [
        # COPY --chown=mint into a writable dir after the last root COPY is a valid way to give it to mint
        GOOD.replace(" \\\n       /app/projects", "") + "COPY --chown=mint:mint projects /app/projects\n",
        # a builder stage before the shipped one changes nothing
        "FROM python:3.12-slim AS build\nRUN chown -R root /app\nUSER root\n" + GOOD,
        # a later command in the chain doesn't join the chown's paths
        GOOD.replace("chown mint:mint /data", "chown mint:mint /data || true"),
    ],
)
def test_the_unprivileged_check_passes_each_valid_variant(dockerfile):
    assert _unprivileged_problems(dockerfile) == []


def test_compose_runs_mint_as_the_image_user():
    """compose doesn't override the image's user back to root, and with no user of its own it builds
    this Dockerfile, whose USER (checked above) is then the one that runs."""
    mint = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["mint"]
    build = mint.get("build")
    assert build in (".", {"context": "."}), f"compose builds mint from {build!r}, not this Dockerfile"
    assert "user" not in mint, f"compose runs mint as {mint['user']!r}, not the image's user"


SECRETS = (
    ".git",
    "**/.env",
    "**/.env.*",
    "**/deploy.env",
    "**/deploy.env.*",
    "**/secrets",
    "**/*.key",
    "**/*.pem",
    "**/keystore*",
    "**/keystores",
    "**/*.p12",
    "**/*.pfx",
    "**/*.jks",
    "**/*.keystore",
    "**/id_rsa*",
    "**/id_ecdsa*",
    "**/id_ed25519*",
    "**/*.seed",
    "**/*mnemonic*",
    "**/.npmrc",
    "**/.netrc",
    ".claude",
)


def test_the_image_build_context_leaves_secrets_out():
    """`COPY . .` takes the build context: .dockerignore keeps env files, keys and keystores out of the
    image (a file deleted in a later layer is still in the image's history)."""
    lines = [ln.strip() for ln in (ROOT / ".dockerignore").read_text().splitlines()]
    patterns = [ln for ln in lines if ln and not ln.startswith("#")]
    assert [p for p in SECRETS if p not in patterns] == []
    assert [p for p in patterns if p.startswith("!")] == [], "a re-include could bring a secret back"


def test_only_example_teasers_is_tracked_under_projects():
    """Real teaser projects, consent records, training runs and anchors live outside the repo;
    only the neutral `projects/example-teasers` is committed."""
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "projects"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    tracked = [line for line in out.splitlines() if line]
    assert tracked, "projects/example-teasers is gone"
    stray = [p for p in tracked if not p.startswith("projects/example-teasers/")]
    assert stray == [], f"non-example files tracked under projects/: {stray}"


# Game-domain words that argus-mint must never name in its code or contracts (CLAUDE.md).
# "hex" is also checked, with a short allowlist for hexadecimal encoding and colour helpers.
GAME_WORDS = frozenset({"battle", "battles", "coin", "coins", "unit", "units", "hexes"})
CRYPTO_HEX_IDENTIFIERS = frozenset(
    {"hex", "hex0x", "_HEX", "sha256_hex", "token_hex", "hex_colour", "hexdigest", "fromhex"}
)
_IDENT_PARTS = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+")
_SOL_STRIP = re.compile(r'//.*?$|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.MULTILINE | re.DOTALL)


def _is_game_identifier(name: str) -> bool:
    parts = [p.lower() for p in _IDENT_PARTS.findall(name)]
    if any(p in GAME_WORDS for p in parts):
        return True
    return "hex" in parts and name not in CRYPTO_HEX_IDENTIFIERS


def _python_game_identifiers(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        pairs: list[tuple[int, str]] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pairs.append((node.lineno, node.name))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                for a in args:
                    pairs.append((a.lineno, a.arg))
                for extra in (node.args.vararg, node.args.kwarg):
                    if extra is not None:
                        pairs.append((extra.lineno, extra.arg))
        elif isinstance(node, ast.Name):
            pairs.append((node.lineno, node.id))
        elif isinstance(node, ast.Attribute):
            pairs.append((node.lineno, node.attr))
        elif isinstance(node, ast.alias):
            for part in node.name.split("."):
                pairs.append((node.lineno, part))
            if node.asname is not None:
                pairs.append((node.lineno, node.asname))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                for part in node.module.split("."):
                    pairs.append((node.lineno, part))
        elif isinstance(node, ast.keyword):
            if node.arg is not None:
                pairs.append((node.lineno, node.arg))
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for n in node.names:
                pairs.append((node.lineno, n))
        for lineno, name in pairs:
            if _is_game_identifier(name):
                hits.append((lineno, name))
    return sorted(set(hits))


def _solidity_game_identifiers(source: str) -> list[str]:
    stripped = _SOL_STRIP.sub(" ", source)
    return sorted(
        {m.group(0) for m in re.finditer(r"\b[A-Za-z_][A-Za-z0-9_]*\b", stripped) if _is_game_identifier(m.group(0))}
    )


def test_no_game_words_in_src_or_contract_identifiers():
    """argus-mint has no game in it, not even in names: no game words in identifiers under src/ or contracts/src/."""
    found: list[str] = []
    for p in sorted((ROOT / "src").rglob("*.py")):
        for lineno, name in _python_game_identifiers(p.read_text(encoding="utf-8")):
            found.append(f"{p.relative_to(ROOT)}:{lineno} {name}")
    for p in sorted((ROOT / "contracts" / "src").rglob("*.sol")):
        for name in _solidity_game_identifiers(p.read_text(encoding="utf-8")):
            found.append(f"{p.relative_to(ROOT)} {name}")
    assert found == [], f"game words in identifiers: {found}"


@pytest.mark.parametrize(
    ("name", "banned"),
    [
        ("battle_id", True),
        ("BattleResult", True),
        ("coinBalance", True),
        ("unit_class", True),
        ("UnitStats", True),
        ("hex_tile", True),
        ("hexGrid", True),
        ("hexes", True),
        ("sha256_hex", False),
        ("token_hex", False),
        ("hex0x", False),
        ("hex_colour", False),
        ("merkle_root", False),
    ],
)
def test_the_game_word_check_knows_game_identifiers(name, banned):
    assert _is_game_identifier(name) is banned
    assert _python_game_identifiers("# battles, coins, hexes and units in a comment\nx = sha256_hex(b'a')\n") == []
    assert _solidity_game_identifiers("// battles, coins, hexes and units\ncontract Ledger { bytes32 root; }\n") == []


def test_python_game_identifiers_checks_kwargs_imports_and_scopes():
    src = (
        "from battle_pkg.sub import ok\n"
        "def f():\n"
        "    global unit_count\n"
        "    def g():\n"
        "        nonlocal coin_total\n"
        "        return make(hex_tile=1)\n"
    )
    found = {name for _, name in _python_game_identifiers(src)}
    assert {"battle_pkg", "unit_count", "coin_total", "hex_tile"} <= found
