"""argus-mint's declared settings (``argus_mint.declared``): what is declared is what is read, from either place."""

import re
from dataclasses import fields
from pathlib import Path

import pytest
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


def _envvars(group) -> set[str]:
    out = set()
    for cmd in group.commands.values():
        out |= _envvars(cmd) if hasattr(cmd, "commands") else {p.envvar for p in cmd.params if p.envvar}
    return out


def test_only_declared_settings_are_read():
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        assert not re.search(r"os\.(environ|getenv)|import environ", text), f"{path.name}: read it through declared"
    assert {f.name.upper() for f in fields(Settings)} <= {n.removeprefix("ARGUS_MINT_") for n in NAMES}
    assert _envvars(typer.main.get_command(app)) == {s.name for s in declared.CLI_SETTINGS}


def test_the_declared_defaults_are_the_servers():
    assert Settings.from_env({}) == Settings() == Settings.from_env()


def test_what_holds_a_credential_is_secret():
    held = {s.name for s in declared.SETTINGS if s.name.endswith(("_TOKEN", "_KEY"))} | {"ARGUS_MINT_RPC_URL"}
    assert {s.name for s in declared.SETTINGS if s.secret} == held
    assert {"ARGUS_MINT_SIGNER_KEY", "ARGUS_MINT_WRITER_KEY", "ARGUS_MINT_MODERATOR_TOKEN"} <= held


def test_the_suite_file_sets_the_server_and_the_environment_wins(suite, monkeypatch):
    suite(f"ARGUS_MINT_READ_ONLY=1\nARGUS_MINT_MODERATOR_TOKEN=made-up\nARGUS_MINT_SIGNER_KEY={KEY}\n")
    cfg = Settings.from_env()
    assert cfg.read_only is True and cfg.moderator_token == "made-up"
    assert load_signer(None) is not None
    monkeypatch.setenv("ARGUS_MINT_READ_ONLY", "0")
    assert Settings.from_env().read_only is False
    suite("ARGUS_MINT_AUTO_MODERATE=enabled\n")
    with pytest.raises(ValueError, match="ARGUS_MINT_AUTO_MODERATE"):
        Settings.from_env()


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
