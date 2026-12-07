"""Stdlib-first CLI entry point that serves eligible read-only polls from the warm host (#3618)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

sys.dont_write_bytecode = True

try:
    from . import autocode_source_host as source_host
except ImportError:
    import autocode_source_host as source_host


def _import_sibling(name: str):
    if __package__:
        return importlib.import_module(f"{__package__}.{name}")
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    return importlib.import_module(name)


def _autocode_module():
    return _import_sibling("autocode")


def subcommand_fast_path(argv: list[str] | tuple[str, ...] | None = None) -> int | None:
    """Dispatch a subcommand or ``--version`` without importing ``autocode.py`` (~150 modules)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or "--owner-lifeline-fd" in args:
        return None
    subcommands = _import_sibling("autocode_subcommands")
    if args != ["--version"] and (args[0] not in subcommands.SUBCOMMANDS or args[0] in subcommands.SYS_ARGV_COMMANDS):
        return None
    capability_startup = _import_sibling("autocode_capability_startup")
    detached_output = _import_sibling("autocode_detached_output")
    capability_startup.prepare()
    source_host.install()
    saved_stdout, saved_stderr = sys.stdout, sys.stderr
    sys.stdout = detached_output.DetachedOutput(sys.stdout)
    sys.stderr = detached_output.DetachedOutput(sys.stderr)
    try:
        return subcommands.dispatch(args)
    except (RuntimeError, ValueError, OSError) as error:
        diagnostic = getattr(error, "diagnostic", None)
        text = f"{error}\n{diagnostic}" if diagnostic else str(error)
        print(f"autocode: {text}", file=sys.stderr)
        return 2
    finally:
        sys.stdout, sys.stderr = saved_stdout, saved_stderr


def exit_if_fast_path(argv: list[str] | None = None) -> None:
    """Fast exit hook for ``tools/autocode.py`` before heavy top-level imports."""
    source_host.drop_git_repository_variables()
    args = sys.argv[1:] if argv is None else argv
    served = source_host.cli_fast_path(args)
    if served is not None:
        raise SystemExit(served)
    handled = subcommand_fast_path(args)
    if handled is not None:
        raise SystemExit(handled)


def run_in_host() -> int:
    """Execute one CLI request inside the warm host without exiting the host process."""
    runner = _autocode_module()
    try:
        return runner.main()
    except (RuntimeError, ValueError, OSError) as error:
        print(f"autocode: {error}", file=sys.stderr)
        return 2


def cli(unit=None):
    source_host.drop_git_repository_variables()
    if unit is None:
        served = source_host.cli_fast_path(sys.argv[1:])
        if served is not None:
            return served
        handled = subcommand_fast_path(sys.argv[1:])
        if handled is not None:
            return handled
    return _autocode_module().cli(unit=unit)


if __name__ == "__main__":
    raise SystemExit(cli())
