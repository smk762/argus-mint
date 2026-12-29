"""Signing-key sources: Foundry keystores (password file or prompt) and the raw-key env var."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from eth_account import Account

from argus_mint.keys import (
    KEY_ENV,
    KEYSTORE_DIR_ENV,
    PASSWORD_FILE_ENV,
    KeyLoadError,
    keystore_path,
    load_signer,
)

KEY = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"
ADDRESS = Account.from_key(KEY).address


def _no_prompt(_: str) -> str:
    raise AssertionError("prompted for a password")


@pytest.fixture
def keystores(tmp_path):
    d = tmp_path / "keystores"
    d.mkdir()
    (d / "deployer").write_text(json.dumps(Account.encrypt(KEY, "hunter2", iterations=2)))
    return d


def test_keystore_by_name_with_password_file(keystores, tmp_path):
    pw = tmp_path / "pw"
    pw.write_text("hunter2\n")  # a trailing newline (echo > file) is not part of the password
    env = {KEYSTORE_DIR_ENV: str(keystores), PASSWORD_FILE_ENV: str(pw)}
    assert load_signer("deployer", env, prompt=_no_prompt).address == ADDRESS


def test_keystore_by_path_with_prompt(keystores):
    asked = []
    acct = load_signer(str(keystores / "deployer"), {}, prompt=lambda msg: asked.append(msg) or "hunter2")
    assert acct.address == ADDRESS
    assert asked == ["password for keystore deployer: "]


def test_keystore_beats_env_key(keystores):
    other = Account.create().key.hex()
    env = {KEYSTORE_DIR_ENV: str(keystores), KEY_ENV: other}
    assert load_signer("deployer", env, prompt=lambda _: "hunter2").address == ADDRESS


def test_wrong_password(keystores):
    with pytest.raises(KeyLoadError, match="wrong password"):
        load_signer("deployer", {KEYSTORE_DIR_ENV: str(keystores)}, prompt=lambda _: "nope")


def test_missing_keystore(keystores):
    with pytest.raises(KeyLoadError, match="no keystore.*cast wallet new") as e:
        load_signer("ghost", {KEYSTORE_DIR_ENV: str(keystores)}, prompt=_no_prompt)
    assert KEYSTORE_DIR_ENV in str(e.value) and KEY_ENV in str(e.value)  # which settings to look at


@pytest.mark.parametrize("doc", ["{}", "[]", '{"version": 3}', '{"version": 3, "crypto": {}}', '{"version": 2}'])
def test_a_json_file_that_is_not_a_keystore(tmp_path, doc):
    path = tmp_path / "wrong.json"
    path.write_text(doc)
    with pytest.raises(KeyLoadError, match="not a v3 keystore"):
        load_signer(str(path), {}, prompt=lambda _: "pw")


@pytest.mark.parametrize("text", [KEY, KEY.removeprefix("0x"), f'"{KEY}"'])
def test_a_raw_key_given_as_the_keystore_is_not_chained_to_the_error(tmp_path, text):
    path = tmp_path / "raw"
    path.write_text(text)
    with pytest.raises(KeyLoadError, match="not a v3 keystore") as e:
        load_signer(str(path), {}, prompt=lambda _: "pw")
    assert e.value.__cause__ is None and e.value.__context__ is None and KEY[2:] not in str(e.value)


def test_unreadable_password_file(keystores, tmp_path):
    (tmp_path / "utf16").write_bytes(b"\xff\xfeh\x00")
    for name in ("absent", "utf16"):
        env = {KEYSTORE_DIR_ENV: str(keystores), PASSWORD_FILE_ENV: str(tmp_path / name)}
        with pytest.raises(KeyLoadError, match=PASSWORD_FILE_ENV) as e:
            load_signer("deployer", env, prompt=_no_prompt)
        assert "0xff" not in str(e.value)  # a byte of the password
    assert e.value.__cause__ is None and e.value.__context__ is None  # the decode error holds all of it


def test_a_blank_setting_is_unset(keystores):
    env = {KEYSTORE_DIR_ENV: str(keystores), PASSWORD_FILE_ENV: " "}
    assert load_signer("deployer", env, prompt=lambda _: "hunter2").address == ADDRESS
    assert load_signer(" ", {KEY_ENV: KEY}).address == ADDRESS


def test_env_key_and_none():
    assert load_signer(None, {KEY_ENV: KEY}).address == ADDRESS
    assert load_signer(None, {}) is None
    with pytest.raises(KeyLoadError, match="not a valid"):
        load_signer(None, {KEY_ENV: "0x1234"})


@pytest.mark.parametrize("bad", ["\u201c{}\u201d", "{}\u2019", "{}zz", "{}ab"])
def test_a_malformed_key_is_not_chained_to_the_error(bad):
    """The parser's UnicodeEncodeError holds the whole key (`object`) and quotes a character of it."""
    with pytest.raises(KeyLoadError, match="not a valid private key") as e:
        load_signer(None, {KEY_ENV: bad.format(KEY)})
    assert e.value.__cause__ is None and e.value.__context__ is None


def test_default_dir_is_foundrys():
    assert keystore_path("deployer", {}) == Path.home() / ".foundry" / "keystores" / "deployer"


def test_reads_a_keystore_written_by_cast(tmp_path):
    cast = shutil.which("cast") or str(Path.home() / ".foundry" / "bin" / "cast")
    if not Path(cast).exists():
        pytest.skip("cast not installed")
    subprocess.run(
        [cast, "wallet", "import", "made-by-cast", "--private-key", KEY, "--keystore-dir", str(tmp_path),
         "--unsafe-password", "pw"],
        check=True, capture_output=True,
    )  # fmt: skip
    assert load_signer(str(tmp_path / "made-by-cast"), {}, prompt=lambda _: "pw").address == ADDRESS


HEX = KEY[2:]
SECRETS = [
    *(HEX, f"0x{HEX}", f" 0X{HEX} ", f"\u201c0x{HEX}\u201d", f"{HEX}ab", f"keys/{HEX}"),
    *(f"{HEX[:30]}z{HEX[31:]}", f"{HEX[:32]} {HEX[32:]}", f"{HEX[:32]}\n{HEX[32:]}", bytes.fromhex(HEX).hex(":")),
    *("test " * 11 + "junk", "test," * 11 + "junk", f"{HEX[:32]}/{HEX[32:]}", HEX[:40], "junk-password"),
    HEX * 5,  # longer than a file's name can be
]


@pytest.mark.parametrize("setting", ["account", "keystore dir"])
@pytest.mark.parametrize("given", SECRETS)
def test_a_secret_given_as_the_account_or_keystore_directory_is_not_repeated(keystores, given, setting):
    account, directory = (given, str(keystores)) if setting == "account" else ("deployer", given)
    with pytest.raises(KeyLoadError, match="keystore") as e:
        load_signer(account, {KEYSTORE_DIR_ENV: directory}, prompt=_no_prompt)
    assert given.strip() not in str(e.value) and HEX[:20] not in str(e.value) and "junk" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__context__ is None


@pytest.mark.parametrize("account", [HEX, "deployer"])
def test_a_keystore_directory_that_cannot_be_searched(keystores, monkeypatch, account):
    """Python 3.12 and 3.13 raise the OS error from `is_file`, with the whole path in it; 3.14 answers False."""

    def refused(self):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "is_file", refused)
    with pytest.raises(KeyLoadError, match="Permission denied") as e:
        load_signer(account, {KEYSTORE_DIR_ENV: str(keystores)}, prompt=_no_prompt)
    assert HEX not in str(e.value) and e.value.__cause__ is None and e.value.__context__ is None


@pytest.mark.parametrize("password", ["hunter2-pass", "~hunter2-pass", "hunter2-pass" * 30])
def test_a_password_given_as_the_password_file_is_not_repeated(keystores, password):
    env = {KEYSTORE_DIR_ENV: str(keystores), PASSWORD_FILE_ENV: password}
    with pytest.raises(KeyLoadError, match=PASSWORD_FILE_ENV) as e:
        load_signer("deployer", env, prompt=_no_prompt)
    assert "hunter2" not in str(e.value) and e.value.__cause__ is None and e.value.__context__ is None


def test_a_typed_password_that_is_not_text_is_not_chained_to_the_error(keystores):
    """The codec's error holds the whole password (`object`), whether the prompt or the keystore raises it."""

    def strict(_: str) -> str:
        return b"hunter2\xff".decode()

    for prompt in (strict, lambda _: "hunter2\udcff"):
        with pytest.raises(KeyLoadError, match="password is not valid UTF-8") as e:
            load_signer("deployer", {KEYSTORE_DIR_ENV: str(keystores)}, prompt=prompt)
        assert e.value.__cause__ is None and e.value.__context__ is None and "hunter2" not in str(e.value)
