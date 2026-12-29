"""Secret-file ignore patterns: `.env` variants and key material stay out of git."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_gitignore_covers_env_variants_and_key_files():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for pat in (
        ".env",
        ".env.*",
        "deploy.env",
        "deploy.env.*",
        "!.env.example",
        "*.pem",
        "*.key",
        "keystore/",
        "*.keystore",
    ):
        assert pat in lines, pat
