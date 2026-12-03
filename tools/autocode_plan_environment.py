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
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

try:
    from . import autocode_command_environment as command_environment
    from . import autocode_node_tests as node_tests
    from . import autocode_npm_scripts as npm_scripts
    from . import autocode_plan_proof_command as plan_command
    from . import autocode_toolchain as toolchain
    from . import autocode_toolchain_requirements as toolchain_requirements
    from . import autocode_verification_commands as verification_commands
except ImportError:
    import autocode_command_environment as command_environment
    import autocode_node_tests as node_tests
    import autocode_npm_scripts as npm_scripts
    import autocode_plan_proof_command as plan_command
    import autocode_toolchain as toolchain
    import autocode_toolchain_requirements as toolchain_requirements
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


_JS_RUNNERS = frozenset({"vitest", "jest", "mocha"})
_JS_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".ts", ".mts", ".cts"})


def _planned_commands(state: RunState | None) -> list[str]:
    if not isinstance(state, dict):
        return []
    contract = state.get("goal_contract")
    if not isinstance(contract, dict) or contract.get("approval_status") not in (None, "approved"):
        return []
    body = contract.get("body") or {}
    task = state.get("current_task") or {}
    ids = set(task.get("acceptance_criteria") or [])
    entries = list(toolchain_requirements.initial_validation(state))
    entries += [
        row.get("verification_method") or ""
        for row in body.get("acceptance_criteria") or []
        if isinstance(row, dict) and not row.get("human_review") and (not ids or row.get("id") in ids)
    ]
    found: list[str] = []
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            continue
        try:
            found.extend(plan_command._commands(entry))
        except ValueError:
            continue
    return list(dict.fromkeys(found))


def planned_framework(state: RunState | None, tests=None):
    """The approved plan's recognized runner for ``tests`` (or the workspace when ``tests`` is None).

    File-specific approved commands matching ``tests`` win first; runner-level validation commands follow,
    without choosing an uninstalled JS runner (or overriding ``node:test``) when ``tests`` imports ``node:test``.
    """
    commands = _planned_commands(state)
    if not commands:
        return None
    test_paths = [str(p) for p in (tests or ())]
    ws = (state or {}).get("workspace") if isinstance(state, dict) else None
    ws_path = Path(ws) if isinstance(ws, (str, Path)) and str(ws) and Path(ws).is_dir() else None
    js_tests = [p for p in test_paths if PurePosixPath(p).suffix in _JS_SUFFIXES]
    node_imported = set(node_tests.test_files(ws_path, js_tests)) if ws_path is not None and js_tests else set()

    def usable(framework, *, file_specific: bool, require_installed_js: bool = False) -> bool:
        if framework is None:
            return False
        if test_paths and not framework.targeted(test_paths):
            return False
        if framework.name in _JS_RUNNERS:
            uninstalled = ws_path is not None and npm_scripts.find_local_bin(ws_path, framework.name) is None
            if require_installed_js and uninstalled:
                return False
            if node_imported:
                if uninstalled:
                    return False
                if not file_specific and set(js_tests) <= node_imported:
                    return False
        return True

    if test_paths:
        for command in commands:
            if verification_commands._mentions_tests(command, test_paths):
                framework = verification_commands.command_framework(command)
                if usable(framework, file_specific=True):
                    return framework
    for require_installed in (True, False):
        for command in commands:
            framework = verification_commands.command_framework(command)
            if usable(framework, file_specific=False, require_installed_js=require_installed):
                return framework
    return None


def planned_targeted(state: RunState | None, tests) -> str | None:
    """The approved plan's recognized runner command narrowed to ``tests``, or None."""
    test_paths = list(tests or ())
    if not test_paths:
        return None
    framework = planned_framework(state, test_paths)
    return framework.targeted(test_paths) if framework is not None else None


def scratch_targeted(state: RunState | None, tests) -> str | None:
    """Targeted command override for ``scratch_run``: keeps ``command=None`` for plain Python suites so
    ``scratch_run`` preserves ``python_for(workspace)`` and ``test_homes``, while routing Go/Node/JS and
    env-prefixed plan commands explicitly."""
    test_paths = list(tests or ())
    if not test_paths:
        return None
    framework = planned_framework(state, test_paths)
    if framework is None:
        return None
    if (
        framework.name in ("pytest", "unittest")
        and getattr(framework, "python", None) in (None, "python", "python3")
        and not command_environment.assignments(framework.suite or "")
    ):
        return None
    return framework.targeted(test_paths)
