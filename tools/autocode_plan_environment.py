"""The environment the approved plan runs the project's tests in, applied to the suite AutoCode detected (#4327).

A plan may say its tests need an environment: a Go project whose tests patch machine code builds only for
``GOARCH=amd64``, so every Go command its validation plan names starts with ``env GOARCH=amd64``. The Builder
and the Validator run those commands as written. The regression proof, its run of the original code and the
original-test gate did not: when AutoCode detects a suite (``go test ./...``) it runs that, and the plan's
commands were read only when nothing was detected (autocode_plan_proof_command). On darwin/arm64 the detected
suite could not build, the proof was empty, and Completion asked the person four times to "configure the
runner", which nothing in an answer could do (run 20261130-225824-agent-0a91e4).

Nothing here is guessed. The environment is what the approved plan's own commands for the detected runner
set (``declared``): the ``env NAME=value`` assignments every one of them starts with, with the same value.
A command the plan gives for another program (``ginkgo``, ``grep``) is not the detected runner's and says
nothing about it. When the plan's commands for that runner disagree, or one sets nothing, no environment is
taken. The answer is read in one place (``for_run``) by every caller that runs the detected suite, and the
framework it returns carries it into every command it derives (autocode_test_framework.Framework.environment),
scoped to those commands' own processes: nothing is written to the person's machine (``go env -w``).

The environment decides how a check runs, never what passes: the proof still judges each command's results.
A suite the person typed (``--test-command``) says its own environment and is left as typed.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING

try:
    from . import autocode_command_environment as command_environment
    from . import autocode_plan_proof_command as plan_command
    from . import autocode_toolchain as toolchain
    from . import autocode_verification_commands as verification_commands
except ImportError:
    import autocode_command_environment as command_environment
    import autocode_plan_proof_command as plan_command
    import autocode_toolchain as toolchain
    import autocode_verification_commands as verification_commands

if TYPE_CHECKING:
    from .autocode_run_state import RunState


def _program(command) -> str | None:
    try:
        words = toolchain.program_words(command)
    except ValueError:
        return None
    return Path(words[0]).name if words else None


def _runs_with(framework, command) -> bool:
    """Whether ``command`` runs the detected runner: the same runner kind where a command's runner can be
    read (autocode_verification_commands.command_framework), otherwise the same program."""
    known = verification_commands.command_framework(framework.suite)
    if known is not None:
        found = verification_commands.command_framework(command)
        return found is not None and found.name == known.name
    program = _program(framework.suite)
    return program is not None and _program(command) == program


def declared(contract, framework) -> tuple[dict[str, str], str]:
    """(the environment, why) the approved plan gives the detected ``framework``'s commands.

    The environment is the assignments every plan command for that runner starts with, with one value each;
    empty when the plan has none for it, or when its commands disagree."""
    if framework is None or not framework.suite:
        return {}, ""
    commands = [command for command in plan_command.approved_test_commands(contract) if _runs_with(framework, command)]
    if not commands:
        return {}, ""
    found = [command_environment.assignments(command) for command in commands]
    if any(row is None for row in found):
        return {}, "the approved plan runs the suite's runner with an env option this proof does not read"
    common = dict(found[0] or {})
    for row in found[1:]:
        common = {name: value for name, value in common.items() if (row or {}).get(name) == value}
    if not common:
        set_somewhere = sorted({name for row in found for name in row or {}})
        return {}, (
            "the approved plan's commands for the suite's runner do not all set "
            + ", ".join(set_somewhere)
            + " to one value, so the detected suite runs without them"
            if set_somewhere
            else ""
        )
    shown = " ".join(f"{name}={value}" for name, value in sorted(common.items()))
    return common, (
        f"The detected {framework.name} suite runs with {shown}, the environment every approved plan command "
        f"for that runner sets ({len(commands)} command(s))"
    )


def apply(framework, environment, why=""):
    """A copy of ``framework`` whose suite and derived commands run with ``environment``."""
    if framework is None or not environment:
        return framework
    found = copy.copy(framework)
    found.environment = dict(environment)
    if getattr(framework, "inner", None) is not None:  # a package's suite derives its commands from the inner one
        found.inner = apply(framework.inner, environment)
    found.suite = command_environment.prefixed(framework.suite, environment)
    if why:
        found.note = f"{framework.note} {why}.".strip() if framework.note else why + "."
    return found


def for_run(state: RunState, framework, *, typed=None):
    """The detected ``framework`` with the approved plan's environment for it; unchanged when the person
    typed the suite (``typed``) or the plan sets none."""
    if typed or framework is None:
        return framework
    environment, why = declared((state or {}).get("goal_contract"), framework)
    if environment:
        return apply(framework, environment, why)
    if why:  # recorded with the suite, so a reviewer sees why the plan's environment was not taken
        found = copy.copy(framework)
        found.note = f"{framework.note} {why}.".strip() if framework.note else why[0].upper() + why[1:] + "."
        return found
    return framework
