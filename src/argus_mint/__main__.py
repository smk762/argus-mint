"""The `argus-mint` console script, and `python -m argus_mint ...`.

The script is installed with the base package, but the command line needs the `cli` extra: without it, say so."""

from __future__ import annotations

import sys


def main() -> None:
    try:
        import rich  # noqa: F401 - typer draws with it
        import typer  # noqa: F401
    except ModuleNotFoundError as e:
        sys.exit(f"argus-mint: the command line needs {e.name}: pip install 'argus-mint[cli]'")
    from argus_mint.cli import app

    app()


if __name__ == "__main__":
    main()
