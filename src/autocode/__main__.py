"""Module entrypoint for ``python -m autocode`` (clean-core Track B CLI)."""

from __future__ import annotations

from autocode.cli import cli

if __name__ == "__main__":
    raise SystemExit(cli())
