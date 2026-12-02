"""Literal environment assignments at the front of a test command, read and added the one way (#4327).

Pure helpers over command text, below the frameworks that derive commands (autocode_test_framework) and the
approved plan's environment (autocode_plan_environment). They run nothing.
"""

from __future__ import annotations

import shlex

try:
    from . import autocode_toolchain as toolchain
except ImportError:
    import autocode_toolchain as toolchain


def assignments(command) -> dict[str, str] | None:
    """The literal ``NAME=value`` assignments a command starts with (behind ``env`` or bare), or None when it
    cannot be read as words or ``env`` is given an option (``env -u NAME``), whose effect is not an assignment."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if words and words[0] in toolchain.ENV_WORDS:
        words = words[1:]
        if words and words[0].startswith("-"):
            return None
    found: dict[str, str] = {}
    while words and toolchain.ASSIGNMENT.fullmatch(words[0]):
        name, _, value = words.pop(0).partition("=")
        found[name] = value
    return found


def prefixed(command, environment) -> str:
    """``command`` run with ``environment``: ``env NAME=value ...`` in front of its runner, inside a package's
    ``cd PACKAGE &&``; a command that already sets them is left as it is."""
    if not environment or not command:
        return command
    # A package's suite is written `cd PACKAGE && RUNNER` (autocode_package_scope.command); the runner is after it.
    directory, separator, rest = command[3:].partition(" && ") if command.startswith("cd ") else ("", "", "")
    head, inner = (command[: len(command) - len(rest)], rest) if separator and directory.strip() else ("", command)
    present = assignments(inner) or {}
    if all(present.get(name) == value for name, value in environment.items()):
        return command
    words = ["env", *(f"{name}={value}" for name, value in environment.items() if present.get(name) != value)]
    return head + shlex.join(words) + " " + inner
