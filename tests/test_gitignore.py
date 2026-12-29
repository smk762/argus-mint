"""Secret-file ignore patterns: `.env` variants and key material stay out of git."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _git_check_ignore(path: str) -> bool:
    res = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", path],
        cwd=ROOT,
        check=False,
    )
    return res.returncode == 0


def test_gitignore_covers_env_variants_and_key_files():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for pat in (
        ".env",
        ".env.*",
        "deploy.env",
        "deploy.env.*",
        "!.env.example",
        "!deploy.env.example",
        "*.pem",
        "*.key",
        "*.p12",
        "*.pfx",
        "*.jks",
        "keystore/",
        "*.keystore",
        "UTC--*",
        "mnemonic*",
        "seed*",
        "*.seed",
        "secrets/",
    ):
        assert pat in lines, pat

    # Negations must come after the broader globs they override.
    assert lines.index("!.env.example") > lines.index(".env.*")
    assert lines.index("!deploy.env.example") > lines.index("deploy.env.*")

    for secret_path in (
        ".env",
        ".env.local",
        "deploy.env",
        "deploy.env.prod",
        "wallet.pem",
        "signing.key",
        "bundle.p12",
        "bundle.pfx",
        "trust.jks",
        "keystore/account.json",
        "account.keystore",
        "UTC--2026-01-01T00-00-00.0Z--0000000000000000000000000000000000000000",
        "mnemonic.txt",
        "seed.txt",
        "wallet.seed",
        "secrets/token.txt",
    ):
        assert _git_check_ignore(secret_path), f"{secret_path} must be ignored"

    for allowed_path in (".env.example", "deploy.env.example"):
        assert not _git_check_ignore(allowed_path), f"{allowed_path} must not be ignored"
