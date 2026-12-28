"""argus-mint's declared settings (``argus_mint.declared``): what is declared is what is read, from either place."""

import ast
from dataclasses import fields
from pathlib import Path

import pytest
import typer
import typer.main
from typer.testing import CliRunner

from argus_mint import declared
from argus_mint.cli import app
from argus_mint.keys import load_signer
from argus_mint.server import Settings

SRC = Path(__file__).parents[1] / "src" / "argus_mint"
NAMES = {s.name for s in declared.SETTINGS}
KEY = "0x" + "11" * 32


@pytest.fixture
def suite(tmp_path, monkeypatch):
    path = tmp_path / "suite.env"
    monkeypatch.setenv("ARGUS_ENV_FILE", str(path))

    def write(text: str) -> None:
        path.write_text(text)
        path.chmod(0o600)

    return write


def _envvars(cmd) -> set[str]:
    """The variables ``cmd`` reads: its own options' (a group has some too) and its subcommands'."""
    out = {p.envvar for p in cmd.params if p.envvar}
    for sub in getattr(cmd, "commands", {}).values():
        out |= _envvars(sub)
    return out


ENV_READERS = {"environ", "environb", "getenv", "getenvb"}


def _env_reads(source: str) -> list[int]:
    """The lines of ``source`` that take the environment from ``os``, whatever name they give it."""
    nodes = list(ast.walk(ast.parse(source)))
    imports = [a for n in nodes if isinstance(n, ast.Import) for a in n.names]
    modules = {a.asname or a.name for a in imports if a.name == "os"} | {"os"}
    lines = []
    for n in nodes:
        if isinstance(n, ast.ImportFrom):
            taken = n.module == "os" and not n.level and any(a.name in ENV_READERS | {"*"} for a in n.names)
        else:
            taken = (
                isinstance(n, ast.Attribute)
                and n.attr in ENV_READERS
                and isinstance(n.value, ast.Name)
                and n.value.id in modules
            )
        if taken:
            lines.append(n.lineno)
    return sorted(lines)


@pytest.mark.parametrize(
    ("source", "read"),
    [
        ("import os\nos.environ['A']", True),
        ("import os\nos.getenv('A')", True),
        ("from os import environ", True),
        ("from os import path, getenv as g", True),
        ("from os import *", True),
        ("import os as o\no.environ.get('A')", True),
        ("import os\nos.path.join('a')", False),
        ("import environment", False),
        ("from .os import environ", False),
        ("'os.environ in a docstring'", False),
    ],
)
def test_the_environment_check_sees_every_way_to_read_it(source, read):
    assert bool(_env_reads(source)) is read


def test_the_envvar_check_sees_a_groups_own_options():
    cli, sub = typer.Typer(), typer.Typer()
    cli.add_typer(sub, name="sub")

    @cli.callback()
    def top(a: str = typer.Option("", envvar="ON_THE_APP")): ...

    @sub.callback()
    def group(b: str = typer.Option("", envvar="ON_A_GROUP")): ...

    @sub.command()
    def cmd(c: str = typer.Option("", envvar="ON_A_COMMAND")): ...

    assert _envvars(typer.main.get_command(cli)) == {"ON_THE_APP", "ON_A_GROUP", "ON_A_COMMAND"}


def test_only_declared_settings_are_read():
    for path in SRC.rglob("*.py"):
        if path.name != "declared.py":  # its EnvOnly settings skip the suite file
            assert _env_reads(path.read_text()) == [], f"{path.name}: read it through declared"
    assert {f.name.upper() for f in fields(Settings)} <= {n.removeprefix("ARGUS_MINT_") for n in NAMES}
    assert _envvars(typer.main.get_command(app)) == {s.name for s in declared.CLI_SETTINGS}


def test_the_declared_defaults_are_the_servers():
    assert Settings.from_env({}) == Settings() == Settings.from_env()


def test_what_holds_a_credential_is_secret():
    held = {s.name for s in declared.SETTINGS if s.name.endswith(("_TOKEN", "_KEY"))} | {"ARGUS_MINT_RPC_URL"}
    assert {s.name for s in declared.SETTINGS if s.secret} == held
    assert {"ARGUS_MINT_SIGNER_KEY", "ARGUS_MINT_WRITER_KEY", "ARGUS_MINT_MODERATOR_TOKEN"} <= held


def test_the_suite_file_sets_the_server_and_the_environment_wins(suite, monkeypatch):
    suite("ARGUS_MINT_READ_ONLY=1\nARGUS_MINT_MODERATOR_TOKEN=made-up\n")
    cfg = Settings.from_env()
    assert cfg.read_only is True and cfg.moderator_token == "made-up"
    monkeypatch.setenv("ARGUS_MINT_READ_ONLY", "0")
    assert Settings.from_env().read_only is False
    suite("ARGUS_MINT_AUTO_MODERATE=enabled\n")
    with pytest.raises(ValueError, match="ARGUS_MINT_AUTO_MODERATE"):
        Settings.from_env()


def test_the_signing_key_never_comes_from_the_suite_file(suite, monkeypatch, tmp_path):
    signing = {declared.ACCOUNT, declared.KEYSTORE_DIR, declared.KEYSTORE_PASSWORD_FILE, declared.SIGNER_KEY}
    assert {s for s in declared.SETTINGS if isinstance(s, declared.EnvOnly)} == signing
    for s in signing:
        monkeypatch.delenv(s.name, raising=False)
    suite("".join(f"{s.name}={KEY if s.secret else tmp_path}\n" for s in signing))
    assert Settings.from_env().account == Settings().account
    assert load_signer(None) is None
    for s in signing:
        assert (s.get(), s.source()) == (s.default, "default" if s.default else None)
    # The CLI copies the file's values into the environment for its options: not this one.
    CliRunner().invoke(app, ["publish", str(tmp_path), "--card", "0x" + "11" * 20, "--dry-run"])
    assert declared.ACCOUNT.get() is None
    monkeypatch.setenv("ARGUS_MINT_SIGNER_KEY", KEY)
    assert load_signer(Settings.from_env().account or None) is not None  # not beaten by the file's account
    assert declared.SIGNER_KEY.source() == "env:ARGUS_MINT_SIGNER_KEY"


def test_the_suite_file_sets_a_cli_option_and_the_environment_wins(suite, monkeypatch, tmp_path):
    def publish() -> str:
        # set, then blank: monkeypatch puts back what the CLI copies into the environment
        monkeypatch.setenv("ARGUS_MINT_VOUCHER_TTL", ttl)
        return CliRunner().invoke(app, ["publish", str(tmp_path), "--card", "0x" + "11" * 20, "--dry-run"]).output

    suite("ARGUS_MINT_VOUCHER_TTL=soon\n")
    ttl = ""
    assert "soon" in publish()
    ttl = "60"
    assert "soon" not in publish()
