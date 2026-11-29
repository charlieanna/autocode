"""Tell a Claude Code stage why an out-of-workspace edit or package install is refused.

A stage that may write is launched with Edit and Write accepted inside its own directory only
(``providers/claude.WRITE_ALLOWED``). Claude Code's own refusal reads "Claude requested permissions to write
to PATH, but you haven't granted it yet". A parallel Builder (Haiku) that had edited the project by absolute
path instead of its worktree took that for a permission to ask for: it stopped, reported "Grant file edit
permissions", and the person was asked about it (a real run, 2026-11-14). And on ``humanize`` (2026-11-29), a
Builder ran ``pip install -e . -q`` and ``pip install freezegun`` into the runner's external virtualenv,
poisoning both its own proof and the next run's.

Claude Code runs this script as a ``PreToolUse`` hook (passed via ``--settings`` by ``providers/claude.launch``)
before ``Edit|Write|Bash`` on stages with Edit/Write tools and before ``Bash`` on read-only stages:

    python -I providers/claude_edit_scope.py [--read-only] STAGE_DIRECTORY

For an allowed call it prints nothing, and Claude Code decides as it would without it. For an edit outside
``STAGE_DIRECTORY`` or a package install targeting an interpreter/store outside ``STAGE_DIRECTORY`` (or any
package install when ``--read-only`` is set), it prints a refusal whose reason tells the stage not to ask for
permission and how to carry on inside ``STAGE_DIRECTORY``.

Standard library only (plus ``install_scope.py`` loaded beside this file); safe under ``python -I``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

try:
    from . import install_scope
except ImportError:
    _spec = importlib.util.spec_from_file_location("install_scope", Path(__file__).with_name("install_scope.py"))
    assert _spec is not None and _spec.loader is not None
    install_scope = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(install_scope)

MATCHER = "Edit|Write|Bash"
READ_ONLY_MATCHER = "Bash"


def inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError):
        return False
    return True


def own_copy(path: Path, root: Path) -> Path | None:
    """The path under ``root`` with the longest ending of ``path`` that is there, or None.

    ``PROJECT/packages/web/src/format.js`` asked of the worktree ``PROJECT/.autocode/builders/B/2`` is
    that worktree's ``packages/web/src/format.js``. A file that does not exist yet (a Write) is placed by
    its directory, which must be below the root: ``/etc/hosts`` is nobody's ``hosts``.
    """
    parts = path.parts[1:]
    for start in range(len(parts)):
        candidate = root.joinpath(*parts[start:])
        new_file = start < len(parts) - 1 and candidate.parent.is_dir()
        if (candidate.exists() or new_file) and inside(candidate, root):
            return candidate
    return None


def refusal(path: str, root: Path, current: Path | None = None) -> str | None:
    """Why an Edit or Write of ``path`` is refused for the stage working in ``root``; None when it is inside.

    A relative path is read from ``current``, the directory the session is in now (a command may have
    moved it below the root), as Claude Code reads it."""
    target = Path(os.path.normpath(path if os.path.isabs(path) else (current or root) / path))
    if inside(target, root):
        return None
    reason = (
        f"{path} is outside the directory this stage works in, {root}. Edit and Write work only inside that "
        "directory. This is not a permission anyone can grant, so do not ask for it and do not stop. "
    )
    own = own_copy(target, root)
    if own is not None:
        return reason + f"If you meant this stage's file, it is {own}: read and change that path instead, and carry on."
    return reason + f"Use a path inside {root} instead, and carry on."


def bash_refusal(
    command: str, root: Path, *, allow_write: bool = True, current: Path | None = None, env=None
) -> str | None:
    """Why a ``Bash`` command is refused for the stage working in ``root``; None when allowed."""
    return install_scope.reason(command, root, allow_write=allow_write, cwd=current or root, env=env)


def _parse_argv(argv: list[str]) -> tuple[Path, bool] | None:
    allow_write = True
    roots: list[str] = []
    for arg in argv:
        if arg == "--read-only":
            allow_write = False
        elif arg.startswith("-"):
            return None
        else:
            roots.append(arg)
    if len(roots) != 1:
        return None
    return Path(roots[0]).resolve(), allow_write


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        parsed = _parse_argv(argv)
        if parsed is None:
            return 0
        root, allow_write = parsed
        call = json.load(sys.stdin)
    except (OSError, ValueError):
        return 0
    if not isinstance(call, dict):
        return 0
    arguments = call.get("tool_input")
    if not isinstance(arguments, dict):
        return 0
    current = call.get("cwd")
    cwd = Path(current) if isinstance(current, str) and current else Path.cwd()
    tool_name = call.get("tool_name")
    reason: str | None = None
    if tool_name == "Bash":
        command = arguments.get("command")
        if isinstance(command, str) and command:
            reason = bash_refusal(command, root, allow_write=allow_write, current=cwd)
    else:
        path = arguments.get("file_path")
        if isinstance(path, str) and path:
            reason = refusal(path, root, cwd)
    if reason is not None:
        decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
        print(json.dumps({"hookSpecificOutput": decision}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
