"""Where signing keys come from: a Foundry keystore account, or a raw key in the environment.

A keystore is the encrypted JSON that ``cast wallet new <name>`` / ``cast wallet import``
write to ``~/.foundry/keystores/<name>`` (standard Web3 Secret Storage v3). Its password
comes from a file named by ``$ARGUS_MINT_KEYSTORE_PASSWORD_FILE`` (unattended servers: a
secret mount, mode 600) or, failing that, a hidden prompt on the terminal. The fallback is
``$ARGUS_MINT_SIGNER_KEY`` (a raw 0x key), for hosts whose secret store hands out env vars.

A key is never read from a command-line argument (that would leak into shell history and
``ps``).
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import string
from collections.abc import Callable, Mapping
from pathlib import Path

from eth_account import Account
from eth_account.signers.local import LocalAccount

from argus_mint import declared

__all__ = [
    "KEY_ENV",
    "KEYSTORE_DIR_ENV",
    "PASSWORD_FILE_ENV",
    "KeyLoadError",
    "keystore_path",
    "load_keystore",
    "load_signer",
]

KEY_ENV = declared.SIGNER_KEY.name
PASSWORD_FILE_ENV = declared.KEYSTORE_PASSWORD_FILE.name
KEYSTORE_DIR_ENV = declared.KEYSTORE_DIR.name


class KeyLoadError(Exception):
    """A key could not be loaded (missing keystore, wrong password, malformed key)."""


def keystore_path(account: str, env: Mapping[str, str] | None = None) -> Path:
    """``account`` as a path if it names a file, else ``<keystore dir>/<account>``.

    The keystore dir is ``$ARGUS_MINT_KEYSTORE_DIR`` or Foundry's ``~/.foundry/keystores``. With ``env``, settings
    are read from that mapping alone.
    """
    p = Path(account).expanduser()
    if os.sep in account or p.is_file():
        return p
    return Path(declared.read(declared.KEYSTORE_DIR, env)).expanduser() / account


def load_keystore(path: Path, password: str) -> LocalAccount:
    keyfile = None
    try:
        keyfile = json.loads(path.read_text())
    except OSError as e:
        raise KeyLoadError(f"cannot read keystore {path}: {e}") from e
    except ValueError:
        pass  # raised below, out of this block: the error holds the whole file, which may be a raw key
    if not isinstance(keyfile, dict):  # a string would be parsed again, and its error hold it
        raise KeyLoadError(f"{path} is not a v3 keystore")
    if any("\ud800" <= c <= "\udfff" for c in password):  # the encoder's own error would hold the password
        raise KeyLoadError("the keystore password is not valid UTF-8 text")
    try:
        return Account.from_key(Account.decrypt(keyfile, password))
    except (KeyError, TypeError, NotImplementedError) as e:
        raise KeyLoadError(f"{path} is not a v3 keystore") from e
    except ValueError as e:  # eth-account reports a wrong password as "MAC mismatch"
        raise KeyLoadError(f"cannot decrypt keystore {path}: wrong password?") from e


def _may_be_a_secret(account: str) -> bool:
    """Whether ``account`` could be a private key (whole, mistyped or broken up) or a seed phrase.

    An address, which keystores are often named after, has 41 hex digits with its ``0x``.
    """
    digits = max(sum(c in string.hexdigits for c in part) for part in account.split(os.sep))
    return digits >= 48 or len(account.split()) >= 12


def load_signer(
    account: str | None,
    env: Mapping[str, str] | None = None,
    prompt: Callable[[str], str] = getpass.getpass,
) -> LocalAccount | None:
    """The account to sign with: the keystore ``account`` if given, else ``$ARGUS_MINT_SIGNER_KEY``.

    Returns None when neither is set. ``prompt`` asks for the keystore password when no
    password file is configured (``getpass`` writes to the terminal, not stdout).
    """
    if account and account.strip():
        path, found, reason = Path(account), False, "no keystore"
        try:
            path = keystore_path(account, env)
            found = path.is_file()
        except (OSError, RuntimeError) as e:  # an unsearchable directory, a name too long, an unknown ~user
            reason = f"cannot look for a keystore ({getattr(e, 'strerror', None) or type(e).__name__})"
        if not found:  # raised out of the except block: the OS error holds the path, so whatever was given
            if _may_be_a_secret(account):
                raise KeyLoadError(
                    f"{reason} at the account given (not repeated here: it may be a key). The account is a keystore's "
                    f"name or path; a raw key goes in ${KEY_ENV}"
                )
            raise KeyLoadError(f"{reason} at {path} (create one with `cast wallet new {account}`)")
        if pw_file := declared.read(declared.KEYSTORE_PASSWORD_FILE, env):
            password, reason = None, "it names a file that is not UTF-8 text"
            try:
                password = Path(pw_file).expanduser().read_text().rstrip("\r\n")
            except UnicodeDecodeError:
                pass
            except (OSError, RuntimeError) as e:
                reason = getattr(e, "strerror", None) or type(e).__name__
            if password is None:  # raised out of the except blocks: the errors hold the password, or what was
                # given as the file's path, which may be the password itself
                raise KeyLoadError(f"cannot read the file ${PASSWORD_FILE_ENV} names: {reason}")
        else:
            password = None
            with contextlib.suppress(UnicodeDecodeError):  # raised below: the codec's error holds what was typed
                password = prompt(f"password for keystore {path.name}: ")
            if password is None:
                raise KeyLoadError("the keystore password is not valid UTF-8 text")
        return load_keystore(path, password)
    if key := declared.read(declared.SIGNER_KEY, env):
        try:
            return Account.from_key(key)
        except (ValueError, TypeError):
            pass  # raised below, out of this block: the parser's error can hold the key, so it is not chained
        raise KeyLoadError(f"${KEY_ENV} is not a valid private key")
    return None
