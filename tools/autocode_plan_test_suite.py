"""The plan's test files and the suite the regression proof will run them with, checked when a plan is drafted (#2889).

A live bug fix in a polyglot repository (idlecampus, 2026-11-07: a Node suite in the root package.json, a Rails
backend/ with RSpec) approved a plan whose every test: and guard: criterion was an RSpec example under
backend/spec/. The suite the proof used could not run one of them, and that surfaced only after a full Builder and
Tester round. It is known when the plan is drafted: the plan names its test files (in a milestone's or the first
task's affected_paths), and the proof chooses its suite from the repository (autocode_regression.prove): the suite
detected at the root, or, when that runs none of the changed tests, the suite of the project around them all
(autocode_package_scope.for_tests).

Before the files exist a runner cannot be asked which of them it would run (a Node suite runs the scripts it
found), so a planned test file is judged by its kind: a Python test module, a Go test, an RSpec spec, or a
JavaScript or TypeScript .test/.spec file. Other files in a test directory (helpers, fixtures, conftest.py) are not
judged. ``problems`` names the planned tests of another kind than the suite the proof will use runs. ``check``
refuses such a draft when it is installed and when it is approved, so the Planner settles it before a Builder
runs. A run whose commands the person chose (--test-command, --regression-command), a --test-root run, a design
job and the user's own edit of the plan are not judged here.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

try:
    from . import autocode_command_guards as command_guards
    from . import autocode_command_looks as command_looks
    from . import autocode_external_venv as external_venv
    from . import autocode_missing_prerequisite as missing_prerequisite
    from . import autocode_named_reporters as reporters
    from . import autocode_native_test_names as native_test_names
    from . import autocode_package_scope as package_scope
    from . import autocode_plan_command_roles as plan_roles
    from . import autocode_plan_environment as plan_environment
    from . import autocode_project_kinds as project_kinds
    from . import autocode_python_tests as python_tests
    from . import autocode_run_base as run_base
    from . import autocode_shell_syntax as shell_syntax
    from . import autocode_test_cases as test_cases
    from . import autocode_test_environment as test_environment
    from . import autocode_test_homes as test_homes
    from . import autocode_test_parts as test_parts
    from . import autocode_test_results as test_results
    from . import autocode_verify as verify
except ImportError:
    import autocode_command_guards as command_guards
    import autocode_command_looks as command_looks
    import autocode_external_venv as external_venv
    import autocode_missing_prerequisite as missing_prerequisite
    import autocode_named_reporters as reporters
    import autocode_native_test_names as native_test_names
    import autocode_package_scope as package_scope
    import autocode_plan_command_roles as plan_roles
    import autocode_plan_environment as plan_environment
    import autocode_project_kinds as project_kinds
    import autocode_python_tests as python_tests
    import autocode_run_base as run_base
    import autocode_shell_syntax as shell_syntax
    import autocode_test_cases as test_cases
    import autocode_test_environment as test_environment
    import autocode_test_homes as test_homes
    import autocode_test_parts as test_parts
    import autocode_test_results as test_results
    import autocode_verify as verify

if TYPE_CHECKING:
    from .autocode_run_state import RunState

# The kind of test file each runner AutoCode targets runs (autocode_test_framework.Framework.targeted),
# from the languages' rows in autocode_project_kinds.
KINDS = project_kinds.COLLECTED
RUNNER_KIND = project_kinds.RUNNER_LANGUAGE
SHOWN = {language.name: language.shown for language in project_kinds.LANGUAGES if language.collected}


def kind(path) -> str | None:
    """The kind of test file ``path`` is by its name, or None when its name says no kind."""
    return project_kinds.collected_by(path)


def _plain(path) -> str | None:
    text = str(path).strip()
    text = text[2:] if text.startswith("./") else text
    parts = PurePosixPath(text).parts
    return text if parts and not PurePosixPath(text).is_absolute() and ".." not in parts else None


_JVM_TEST_SUFFIXES = frozenset({".java", ".kt", ".kts", ".scala", ".groovy"})


def planned_tests(body) -> list[str]:
    """The test files of a known kind the plan's milestones and first task name, in path order."""
    return [path for path in _planned(body) if kind(path)]


def suite_tests(body) -> list[str]:
    """Every test file the plan names, whether collected by file name or run by a whole-suite runner."""
    return [
        path
        for path in _planned(body)
        if kind(path)
        or project_kinds.is_test_file(path)
        or ("/src/test/" in f"/{path}" and PurePosixPath(path).suffix in _JVM_TEST_SUFFIXES)
        or path.endswith(".rs")
    ]


def problems(workspace, framework, tests, detect_in, *, scoped=False) -> list[str]:
    """The ``tests`` the proof will not run: those of another kind than ``framework`` runs, unless the project
    around them has a suite that runs their kind (never in a ``scoped`` run). That is the project around them
    all when none is of the framework's kind (autocode_package_scope.enclosing), and otherwise, for each, the
    project around it, whose own suite then proves its tests (autocode_companion_suites.test_suites): a change
    with tests in a Python package and in a Node package beside it is proven by both suites. A runner of no
    known kind (``make test``) may run any test, so none is named."""
    expected = RUNNER_KIND.get(framework.name) if framework is not None else None
    if expected is None:
        return []
    other = [test for test in tests if kind(test) != expected]
    if not other or scoped:
        return other
    holds = lambda found: all(kind(test) == RUNNER_KIND.get(found.name) for test in tests)  # noqa: E731
    if len(other) == len(tests) and package_scope.enclosing(workspace, tests, detect_in, runs=holds):
        return []
    return [test for test in other if not _own_suite(workspace, test, detect_in)]


def _own_suite(workspace, test, detect_in) -> bool:
    """Whether a directory around ``test`` has a suite that runs tests of its kind: the places the proof
    runs a test from when the root's suite does not run it (autocode_test_homes.places), with or without a
    manifest. Judged before the file exists, so by its kind and never by targeting or running it."""
    for project in test_homes.places(test):
        found = package_scope.detect(workspace, project, detect_in)
        if found is not None and RUNNER_KIND.get(found.name) == kind(test):
            return True
    return False


def _per_test_home(workspace, test, detect_in) -> bool:
    """Whether a directory around ``test`` (autocode_test_homes.places) has a suite that runs it and names tests."""
    for project in test_homes.places(test):
        found = package_scope.detect(workspace, project, detect_in)
        if found is not None and found.targeted([test]) and reporters.suite_reports(found, workspace):
            return True
    return False


def unnamed_cases(workspace, framework, tests, body, detect_in) -> str | None:
    """Why the plan's test: and guard: criteria could never be proven by name here, or None.

    The proof matches such a criterion to a test only from a runner's per-test results
    (autocode_regression.check_cases). A runner that reports only an exit code (``make test``,
    Ruby test files run one by one, a Mocha suite) leaves every such criterion
    unproven after a full Builder and Tester round, and the Resolver then asked the person how to prove
    it (a Ruby Minitest bug fix, 2026-11-13). It is known when the plan is drafted, so the Planner gets
    it instead: the same criterion is proven by the exit code of the command that runs its test file.
    A suite of the project around the planned tests that reports per-test results counts, as the proof
    uses it (autocode_package_scope.for_tests). A project with test code but no runner AutoCode detects
    is judged the same way: its proof runs the approved plan's command (autocode_plan_proof_command). A new
    project, before its first test exists, is not judged: the proof detects its suite on the changed code.
    """
    named = [case["id"] for case in test_cases.plan_cases(body)]
    if not named or reporters.suite_reports(framework, workspace):
        return None
    if framework is None and not _existing_tests(workspace):
        return None
    if tests and (
        package_scope.enclosing(
            workspace,
            tests,
            detect_in,
            runs=lambda found: bool(found.targeted(tests)) and reporters.suite_reports(found, workspace),
        )
        or all(_per_test_home(workspace, test, detect_in) for test in tests)
    ):
        return None
    if framework is None:
        # No list knows this project's runner: the plan gives the project's own test command, and the proof
        # runs it on the original code to see that it runs the tests (autocode_plan_command_roles).
        return (
            f"Criteria {', '.join(named)} name a test after test: or guard:, but this project's tests run with no "
            "runner AutoCode reads, so it could never match a test to these criteria. Write each of them without "
            "test: or guard:, as the command this project runs its tests with (the one its README, build file or "
            'CI uses) and what it shows, such as "run `./run_tests.sh`: it fails on the original code and passes '
            "with the fix\", and name the test file in its milestone's affected_paths. For behavior that already "
            'works and must keep working, write "guard: run `./run_tests.sh`" with that same command. The '
            "regression proof runs the command on the original code, there with the change's tests, and with the "
            "change, and judges its exit code"
        )
    return (
        f"Criteria {', '.join(named)} name a test after test: or guard:, but this project's tests run with the "
        f"{framework.name} suite `{framework.suite}`, "
        "which reports only whether the whole run passed, never which test passed, so the runner could never match "
        "a test to these criteria. Write each of them without test: or guard:, as the command that runs its test "
        'file and what it shows, such as "`ruby test/pager_test.rb` fails on the original code and passes with '
        "the fix\", and name the test file in its milestone's affected_paths. For behavior that already works and "
        'must keep working, write "guard: run `ruby test/pager_test.rb`", the command that runs its existing test '
        "file. The regression proof runs each command on the original code and with the change and judges its "
        "exit code"
    )


def _planned(body) -> list[str]:
    """Every plain path the plan's milestones and first task name."""
    paths = [path for row in body.get("milestones") or [] for path in row.get("affected_paths") or []]
    paths += (body.get("initial_task") or {}).get("affected_paths") or []
    return sorted({plain for path in paths if (plain := _plain(path))})


def _in_tests(path, is_test) -> bool:
    """A test file, or a directory that holds tests (``tests/``), which a plan may name instead."""
    return is_test(path) or is_test(path.rstrip("/") + "/_")


def untested_code(workspace, body) -> str | None:
    """Why the proof could find no test for the code this plan changes, or None.

    Every change to product code owes the regression proof a test (autocode_changed_code_trigger): one
    that fails on the original code and passes with the change, or, for a change that alters no
    behavior, a guard on tests the project already has. A project with no test code has neither, so a
    plan there that names code files and no test file cannot pass its proof. A live run asked to add an
    option to a script in such a project planned the script alone, with shell commands as its criteria:
    the proof failed twice with "No regression test was added or changed", the Resolver asked the person
    to allow a test file, and the run took 20 stages (2026-11-13). It is known when the plan is drafted.

    Only that certain case is judged: a project with no test code, and a plan that names at least one
    code file, names no test file or test directory, and has no test: or guard: criterion. A project
    that has tests may guard the change with them or already hold the failing test. ``check`` asks only
    for a build or a bug fix: a review or a discussion may name code it reads.
    """
    if _existing_tests(workspace):
        return None
    paths = _planned(body)
    is_test = project_kinds.test_rule(_workspace_files(workspace))
    code = [path for path in paths if test_results.is_code_path(path) and not _in_tests(path, is_test)]
    if not code or any(_in_tests(path, is_test) for path in paths):
        return None
    if test_cases.plan_cases(body) or command_guards.plan_guards(body):
        return None
    return (
        f"This plan changes code ({', '.join(code[:5])}) and plans no test, and the project has no tests yet. "
        "Every change to code needs a test that fails on the original code and passes with the change, so "
        "the regression proof would fail after a full Builder round, and nothing here can guard the change "
        "instead. Plan the test with the change: name a new test file in the affected_paths of the milestone "
        "that changes the code, write the criteria its tests show as test: criteria, and do not restrict the "
        "change to the code files alone"
    )


def _to_look_at(workspace, body) -> dict[str, str]:
    """The code files of the workspace a look for tests tries for this plan, in order: the ones the plan
    names, then the ones beside a file the plan adds or in a directory it names (a new check goes where
    the checks are)."""
    root, found = Path(workspace), []
    for path in _planned(body):
        file = root / path
        if file.is_file():
            found.append(path)
        else:
            folder = file if file.is_dir() else file.parent
            beside = sorted(child for child in folder.iterdir() if child.is_file()) if folder.is_dir() else []
            found += [str(child.relative_to(root)) for child in beside]
    code = [path for path in dict.fromkeys(found) if test_results.is_code_path(path) and not (root / path).is_symlink()]
    return dict.fromkeys(code, plan_roles.ORIGINAL)


def seen_to_run_tests(state: RunState, workspace, body, commands) -> dict[str, str]:
    """{command: file}: the ``commands`` of this plan seen to run a file of the project as a test is run,
    among the files the plan is about (``_to_look_at``), with the first such file. The command passes on
    the code as it is, fails when the file cannot be loaded and passes when it is empty
    (autocode_plan_command_roles.leaves): it runs the file, and nothing else needs it. A project that
    keeps its checks in ``checks/`` and runs them with ``ruby run_checks.rb`` has tests, whatever
    ``untested_code`` reads from its paths.

    That is as true of a program's own entry file as of a test, so it never makes a file a test by
    itself: it checks what a plan says (a command guard), or tells the Planner what it may say. Looked at
    only in a run that has a place to look in. A replay runs nothing: it reads what the recording's proof
    found."""
    try:
        from . import autocode_replay_checks as recorded_checks
    except ImportError:
        import autocode_replay_checks as recorded_checks
    if recorded_checks.simulated(state.get("settings") or {}):
        recorded = recorded_checks.kept(state, "plan_command_roles") or {}
        runs = recorded.get("runs_tests") or []
        runs = [*runs, recorded.get("tests_command")]
        return {command: str(recorded.get("existing_test") or "") for command in commands if command in runs}
    run_dir, base = state.get("run_dir"), state.get("base_commit")
    files = _to_look_at(workspace, body)
    # The drafted plan's commands, read as an approved plan's are: a look is no approval.
    runnable = plan_roles.candidates({"body": body, "approval_status": "approved"}, workspace)
    wanted = [command for command in runnable if command in set(commands)][: plan_roles.MAX_COMMANDS]
    if not (run_dir and base and files and wanted):
        return {}
    look = command_looks.looker(state, workspace, run_dir, base, lambda *_, **__: None, limit=plan_roles.RUN_SECONDS)
    probe = lambda command, path, how, where: look(  # noqa: E731
        command, how, {}, {path: plan_roles.UNLOADABLE if how == plan_roles.UNLOADED else ""}, strict=True
    )
    found = {}
    for command in wanted:
        if look(command, plan_roles.ORIGINAL, {}, {}) != 0:
            continue
        for path in list(files)[: plan_roles.MAX_FILES]:
            if plan_roles.leaves(command, {path: plan_roles.ORIGINAL}, probe):
                found[command] = path
                break
    return found


def _how_to_say_so(state: RunState, workspace, body) -> str:
    """What the Planner is told with ``untested_code`` when one of the plan's commands is seen to run a
    file the plan is about as a test is run: how the plan says that this is the project's test command.
    AutoCode does not decide it from the look alone (``seen_to_run_tests``)."""
    try:
        from . import autocode_replay_checks as recorded_checks
    except ImportError:
        import autocode_replay_checks as recorded_checks
    if recorded_checks.simulated(state.get("settings") or {}):
        return ""
    commands = plan_roles.candidates({"body": body, "approval_status": "approved"}, workspace)
    seen = seen_to_run_tests(state, workspace, body, commands)
    if not seen:
        return ""
    command, path = next(iter(seen.items()))
    return (
        f". No rule says where this project's tests are, but `{command}` runs {path} as a test is run: it passes "
        f"on the code as it is, fails when {path} cannot be loaded and passes when {path} is empty. If `{command}` "
        "is the command this project runs its tests with, say so and put the change's check where it runs: write "
        f'the criterion the new check shows as "run `{command}`: it fails on the original code and passes with the '
        'fix", and name the file that gets the new check in the affected_paths of the milestone that changes the '
        "code. If that command runs the program itself, it is no test: plan a new test file"
    )


def _guard_problem(state: RunState, workspace, body, framework) -> str | None:
    """Why the plan's command guards could never be proven, or None (autocode_command_guards.problem).
    Where no rule names a test of this project, a guard's command is usable when it is seen to run one
    (``seen_to_run_tests``): the plan says it is the test command, and the look checks that."""
    per_test = bool(framework is not None and framework.per_test and reporters.suite_reports(framework, workspace))
    guards = command_guards.plan_guards(body, include_suite=not per_test)
    paths, files = _test_paths(workspace), _workspace_files(workspace)
    # A guard that names a file of examples (``python -m doctest textutil.py``) runs existing tests.
    paths += test_parts.named_holding(
        [guard["command"] for guard in guards], [path for path in files if path not in paths], _reader(workspace)
    )
    judge = lambda observed=(): command_guards.problem(  # noqa: E731
        guards,
        framework,
        paths,
        per_test=per_test,
        is_test=project_kinds.test_rule(files),
        observed=observed,
    )
    unusable = judge()
    if not unusable or framework is not None:
        return unusable
    seen = seen_to_run_tests(state, workspace, body, [guard["command"] for guard in guards])
    unusable = judge(tuple(seen))
    return unusable and (
        f"{unusable}. No rule names a test file in this project, so AutoCode ran each guard's command to see "
        "whether it runs one: the command must pass on the code as it is, fail when a file this plan names (or "
        "one beside a file it adds) cannot be loaded, and pass when that file is empty. Name the file that "
        "gets the change's check in the affected_paths of the milestone that changes the code"
    )


def _workspace_files(workspace) -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(workspace), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
    )
    return [name for name in listed.stdout.split("\0") if name] if listed.returncode == 0 else []


def _reader(workspace):
    """Read a workspace file's bytes, or None where it is not a plain file."""
    root = Path(workspace)
    return lambda path: (
        (root / path).read_bytes() if (root / path).is_file() and not (root / path).is_symlink() else None
    )


def _test_paths(workspace) -> list[str]:
    """The workspace's test paths, tracked or not."""
    files = _workspace_files(workspace)
    return list(filter(project_kinds.test_rule(files), files))


def _existing_tests(workspace) -> bool:
    """Whether the workspace already holds test code, tracked or not: a test path, or tests written inside
    a code file (a doctest, a Rust doc example or test module; autocode_test_parts)."""
    files = _workspace_files(workspace)
    if any(test_results.is_code_path(name) for name in filter(project_kinds.test_rule(files), files)):
        return True
    root = Path(workspace)
    for name in files:
        if name.endswith(test_parts.SUFFIXES):
            path = root / name
            if path.is_file() and not path.is_symlink() and test_parts.holds_tests(name, path.read_bytes()):
                return True
    return False


def check(state: RunState, body, *, origin=None) -> None:
    """Refuse a plan whose test files the regression proof would never run (see the module docstring)."""
    options = (state.get("settings") or {}).get("regression") or {}
    if origin == native_test_names.USER_EDIT or test_cases.non_build(state):
        return
    tests, workspace = planned_tests(body), state.get("workspace")
    if not workspace or not Path(workspace).is_dir():
        return
    if any(options.get(key) for key in ("test_command", "regression_command", "test_root")):
        tc = str(options.get("test_command") or "").strip()
        if tc and not options.get("regression_command"):
            configured = verify.command_framework(
                tc, test_report=options.get("test_report")
            ) or package_scope.recognize(tc, verify.command_framework)
            if configured is not None and configured.per_test:
                if unusable := _guard_problem(state, workspace, body, configured):
                    raise ValueError(unusable)
            elif configured is None and not reporters.reports(tc, workspace, workspace):
                python = options.get("python") or test_environment.run_python(state, workspace)
                detected = verify.detect_framework(
                    workspace, python=python, **package_scope.detection(state.get("settings"))
                )
                effective = (
                    detected if (detected is not None and not reporters.suite_reports(detected, workspace)) else None
                )
                if unnamed := unnamed_cases(workspace, effective, [], body, lambda _d: None):
                    raise ValueError(unnamed)
        return
    python = options.get("python") or test_environment.run_python(state, workspace)
    settings = state.get("settings")
    framework = verify.detect_framework(workspace, python=python, **package_scope.detection(settings))
    detect = lambda directory: verify.detect_framework(directory, python=python)  # noqa: E731
    if unnamed := unnamed_cases(workspace, framework, suite_tests(body), body, detect):
        raise ValueError(unnamed)
    # A guard that is a command runs tests the project already has, where no runner names them.
    if unusable := _guard_problem(state, workspace, body, framework):
        raise ValueError(unusable)
    builds = (state.get("workflow") or {}).get("kind") in (None, "build", "bugfix")
    # No path rule finds a test here. A plan that says which command runs the project's tests, where that
    # command is seen to run a file the plan is about as a test is run, has planned its test.
    untested = untested_code(workspace, body) if builds else None
    if untested and not seen_to_run_tests(state, workspace, body, plan_roles.declared(body, workspace)):
        raise ValueError(untested + _how_to_say_so(state, workspace, body))
    if not tests:
        return
    unrun = problems(workspace, framework, tests, detect, scoped=package_scope.of(settings) is not None)
    if unrun and framework is not None:  # problems() names none without a framework
        runs = SHOWN[RUNNER_KIND[framework.name]]
        raise ValueError(
            f"The regression proof would never run the plan's tests {', '.join(unrun)}: it runs the plan's tests "
            f"with the {framework.name} suite `{framework.suite}`, which runs {runs} tests, and a test of another "
            "kind with the suite of the project directory around it, and no such directory has a suite that runs "
            f"these. Put every new or changed test where a suite runs it: {runs} tests for `{framework.suite}`, "
            "and a test of another kind inside a project directory that already has its own manifest and a suite "
            "for that kind (a Gemfile, package.json, go.mod or pyproject.toml there), which the proof then runs "
            "for the tests there. Name each test file in the affected_paths of its milestone"
        )


_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_PYTHON_NAME_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?(?:\.exe)?$", re.I)
_PYTEST_PLUGIN_KINDS = frozenset({"pytest fixture", "pytest plugin option", "pytest marker"})
_NON_PACKAGE_DIRS = frozenset(
    {
        ".git",
        ".autocode",
        ".autocode-ui",
        ".venv",
        "venv",
        "env",
        ".env",
        "node_modules",
        "build",
        "dist",
        "docs",
        "doc",
        "examples",
        "scripts",
        "benchmarks",
        "vendor",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)
_UNITTEST_PROBE = (
    "import sys, traceback, unittest\n"
    "args = sys.argv[1:]\n"
    "loader = unittest.TestLoader()\n"
    "failed = 0\n"
    "if not args or args[0] == 'discover':\n"
    "    rest = args[1:] if args and args[0] == 'discover' else args\n"
    "    start, pattern, top, i = '.', 'test*.py', None, 0\n"
    "    while i < len(rest):\n"
    "        w = rest[i]\n"
    "        if w in ('-s', '--start-directory') and i + 1 < len(rest):\n"
    "            start = rest[i + 1]; i += 2\n"
    "        elif w.startswith('--start-directory='):\n"
    "            start = w.split('=', 1)[1]; i += 1\n"
    "        elif w in ('-p', '--pattern') and i + 1 < len(rest):\n"
    "            pattern = rest[i + 1]; i += 2\n"
    "        elif w.startswith('--pattern='):\n"
    "            pattern = w.split('=', 1)[1]; i += 1\n"
    "        elif w in ('-t', '--top-level-directory') and i + 1 < len(rest):\n"
    "            top = rest[i + 1]; i += 2\n"
    "        elif w.startswith('--top-level-directory='):\n"
    "            top = w.split('=', 1)[1]; i += 1\n"
    "        else:\n"
    "            i += 1\n"
    "    loader.discover(start, pattern=pattern, top_level_dir=top)\n"
    "else:\n"
    "    names, skip = [], False\n"
    "    for w in args:\n"
    "        if skip:\n"
    "            skip = False; continue\n"
    "        if w in ('-k', '--durations'):\n"
    "            skip = True; continue\n"
    "        if w.startswith('-'):\n"
    "            continue\n"
    "        if w.endswith('.py'):\n"
    "            w = w[:-3].replace('/', '.').replace('\\\\', '.')\n"
    "        names.append(w)\n"
    "    if names:\n"
    "        for name in names:\n"
    "            try:\n"
    "                loader.loadTestsFromName(name)\n"
    "            except Exception:\n"
    "                traceback.print_exc()\n"
    "                failed += 1\n"
    "    else:\n"
    "        loader.discover('.')\n"
    "for err in loader.errors:\n"
    "    print(err, file=sys.stderr)\n"
    "sys.exit(1 if (failed or loader.errors) else 0)\n"
)


def _parse_python_suite(command: str) -> tuple[tuple[str, ...], str, str, tuple[str, ...], bool] | None:
    """Return ``(prefix, executable, kind, arguments, bare_pytest)`` for a Python pytest/unittest suite."""
    invocation = python_tests.parse(python_tests.verbose_unittest(command))
    if invocation is not None and not invocation.script:
        return invocation.prefix, invocation.python, invocation.kind, invocation.arguments, False
    if not isinstance(command, str) or shell_syntax.outside_quotes(command, python_tests.PYTHON_SHELL_SYNTAX):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    offset = shell_syntax.literal_prefix(words)
    tail = words[offset:]
    if tail and Path(tail[0]).name in ("pytest", "pytest.exe", "py.test"):
        return tuple(words[:offset]), tail[0], "pytest", tuple(tail[1:]), True
    return None


def _missing_declared_pytest_plugins(
    roots: tuple[Path, ...], interpreter: str | None, env: dict[str, str], timeout: int
) -> list[str]:
    """Declared ``pytest-*`` distributions in ``pyproject.toml`` that are not installed in ``interpreter``."""
    if not interpreter:
        return []
    declared: list[str] = []
    seen: set[str] = set()
    for root in dict.fromkeys(roots):
        try:
            data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        specs: list[str] = []
        project = data.get("project")
        if isinstance(project, dict):
            deps = project.get("dependencies")
            if isinstance(deps, list):
                specs.extend(item for item in deps if isinstance(item, str))
            opt = project.get("optional-dependencies")
            if isinstance(opt, dict):
                for group in opt.values():
                    if isinstance(group, list):
                        specs.extend(item for item in group if isinstance(item, str))
        groups = data.get("dependency-groups")
        if isinstance(groups, dict):
            for group in groups.values():
                if isinstance(group, list):
                    specs.extend(item for item in group if isinstance(item, str))
        poetry = (data.get("tool") or {}).get("poetry") if isinstance(data.get("tool"), dict) else None
        if isinstance(poetry, dict):
            for key in ("dependencies", "dev-dependencies"):
                section = poetry.get(key)
                if isinstance(section, dict):
                    specs.extend(str(k) for k in section)
            p_groups = poetry.get("group")
            if isinstance(p_groups, dict):
                for group in p_groups.values():
                    section = group.get("dependencies") if isinstance(group, dict) else None
                    if isinstance(section, dict):
                        specs.extend(str(k) for k in section)
        for spec in specs:
            match = _REQ_NAME_RE.match(spec)
            if not match:
                continue
            name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
            if name.startswith("pytest-") and name not in seen:
                seen.add(name)
                declared.append(name)
    if not declared:
        return []
    script = (
        "import importlib.metadata, json, sys\n"
        "missing = []\n"
        "for name in sys.argv[1:]:\n"
        "    try:\n"
        "        importlib.metadata.distribution(name)\n"
        "    except importlib.metadata.PackageNotFoundError:\n"
        "        missing.append(name)\n"
        "print(json.dumps(missing))\n"
    )
    try:
        proc = subprocess.run(
            [interpreter, "-c", script, *declared],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=min(timeout, 15),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    return [str(name) for name in parsed if isinstance(name, str)] if isinstance(parsed, list) else []


def _resolvable_base_tree(workspace: Path, base: str | None) -> bool:
    """Whether ``base`` resolves to an existing Git tree object in ``workspace``."""
    if not base or not str(base).strip():
        return False
    try:
        proc = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "--verify", "--quiet", f"{base}^{{tree}}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            env=verify.util.git_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def missing_suite_prerequisites(
    workspace,
    command: str | None,
    *,
    framework=None,
    base: str | None = None,
    dependencies_from=None,
    timeout: int = 60,
) -> list[dict]:
    """Check a Python test suite's collection and fixture prerequisites without executing tests (#4624).

    Runs at the selected working directory and interpreter (on a disposable scratch copy of ``base`` when given,
    never modifying the workspace or installing packages). Returns [] when the suite is not Python, loads
    cleanly, or fails only on workspace-owned imports / syntax errors.
    """
    ws_path = Path(workspace).resolve()
    if base is not None and not _resolvable_base_tree(ws_path, base):
        return []
    if command is None:
        if framework is None:
            detect_kwargs = {"base": base} if base else {}
            framework = verify.detect_framework(ws_path, python=test_environment.python_for(ws_path), **detect_kwargs)
        command = framework.suite if framework is not None else None
    if not command or not str(command).strip():
        return []
    command_text = str(command).strip()
    package, inner = package_scope.split(framework, command_text)
    if package is None and (entered := package_scope.entered(command_text)) is not None:
        package, inner = entered
    parsed = _parse_python_suite(inner)
    if parsed is None:
        return []
    prefix, executable, runner_kind, arguments, bare_pytest = parsed
    working_dir = str((ws_path / package).resolve()) if package else str(ws_path)

    with contextlib.ExitStack() as stack:
        if base:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="autocode-suite-env-")))
            tree = tmp / "tree"
            try:
                verify.make_tree(ws_path, base, tree, ws_path, {}, dependencies_from=dependencies_from or ws_path)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return []
            stack.callback(verify.remove_tree, ws_path, tree)
        else:
            tree = ws_path

        cwd = package_scope.directory_in(tree, package) if package else tree
        if cwd is None or not cwd.is_dir():
            return []
        env = verify.test_environment(cwd)
        if base and not bare_pytest:
            rewritten = external_venv.command_in_tree(
                inner,
                tree,
                root=cwd,
                workspace=dependencies_from or ws_path,
                search_path=env.get("PATH"),
            )
            if rewritten:
                reparsed = _parse_python_suite(rewritten)
                if reparsed is not None:
                    prefix, executable, runner_kind, arguments, bare_pytest = reparsed
        for token in prefix:
            if "=" in token:
                key, value = token.split("=", 1)
                env[key] = value
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        if Path(executable).is_absolute() or os.sep in executable:
            resolved = executable if (Path(executable).is_file() and os.access(executable, os.X_OK)) else None
        else:
            resolved = shutil.which(executable, path=env.get("PATH"))
        if resolved is None:
            return [
                {
                    "prerequisite": executable,
                    "kind": "command",
                    "evidence": f"{executable}: command not found",
                    "command": command_text,
                    "criteria": [],
                    "working_dir": working_dir,
                    "interpreter": executable,
                }
            ]

        if runner_kind == "pytest":
            probe_args: list[str] = []
            skip_next = False
            for word in arguments:
                if skip_next:
                    skip_next = False
                    continue
                if word in ("--maxfail", "--junitxml", "--junit-xml"):
                    skip_next = True
                    continue
                if word.startswith(("--maxfail=", "--junitxml=", "--junit-xml=")):
                    continue
                if word in (
                    "-x",
                    "--exitfirst",
                    "--collect-only",
                    "--co",
                    "--setup-plan",
                    "--setup-only",
                    "--setup-show",
                ):
                    continue
                probe_args.append(word)
            base_cmd = [resolved] if bare_pytest else [resolved, "-m", "pytest"]
            argv = [
                *base_cmd,
                "--setup-plan",
                "-q",
                "-p",
                "no:cacheprovider",
                "--continue-on-collection-errors",
                *probe_args,
            ]
        else:
            argv = [resolved, "-c", _UNITTEST_PROBE, *arguments]

        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            return []

        if proc.returncode == 0 or (runner_kind == "pytest" and proc.returncode == 5):
            return []

        combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
        raw_missing = missing_prerequisite.missing_all(
            combined, proc.returncode, include_pytest_session=(runner_kind == "pytest")
        )
        if not raw_missing:
            return []

        # Never misclassify broken workspace-owned imports (packages, root .py modules, PEP 420 namespaces,
        # mapped package-dir roots, or test helpers) as missing external packages.
        owned: set[str] = set()
        for root in dict.fromkeys((cwd, tree)):
            for pkg_name in external_venv.package_dirs(root):
                top = pkg_name.split(".", 1)[0].strip()
                if top:
                    owned.add(top)
            for base_dir in (root, root / "src"):
                if not base_dir.is_dir():
                    continue
                with contextlib.suppress(OSError):
                    for child in base_dir.iterdir():
                        if (
                            child.name.startswith(".")
                            or child.name in _NON_PACKAGE_DIRS
                            or child.name.endswith(".egg-info")
                        ):
                            continue
                        if (
                            child.is_file()
                            and child.suffix == ".py"
                            and child.stem not in ("__init__", "setup", "conftest")
                        ):
                            owned.add(child.stem)
                        elif child.is_dir():
                            if (child / "__init__.py").is_file():
                                owned.add(child.name)
                            else:
                                for _dirpath, dirnames, filenames in os.walk(child, followlinks=False):
                                    dirnames[:] = [
                                        d for d in dirnames if not d.startswith(".") and d not in _NON_PACKAGE_DIRS
                                    ]
                                    if any(name.endswith(".py") for name in filenames):
                                        owned.add(child.name)
                                        break
            for folder in (root / "tests", root / "test"):
                if folder.is_dir():
                    with contextlib.suppress(OSError):
                        for child in folder.iterdir():
                            if child.is_file() and child.suffix == ".py" and child.stem not in ("__init__", "conftest"):
                                owned.add(child.stem)
                            elif child.is_dir() and (child / "__init__.py").is_file():
                                owned.add(child.name)
        owned.discard("pytest")

        entries: list[dict] = []
        plugin_trigger = ""
        for item in raw_missing:
            prereq = str(item.get("prerequisite") or "").strip()
            item_kind = item.get("kind")
            if not prereq:
                continue
            if item_kind == "python module" and prereq.split(".", 1)[0] in owned:
                continue
            if item_kind in _PYTEST_PLUGIN_KINDS and not plugin_trigger:
                plugin_trigger = str(item.get("summary") or item.get("evidence") or prereq)
            entries.append(
                {
                    "prerequisite": prereq,
                    "kind": item_kind,
                    "evidence": str(item.get("evidence") or ""),
                    "command": command_text,
                    "criteria": [],
                    "working_dir": working_dir,
                    "interpreter": resolved,
                }
            )

        if runner_kind == "pytest" and plugin_trigger:
            meta_python: str | None = resolved
            if bare_pytest:
                meta_python = None
                with contextlib.suppress(OSError, UnicodeDecodeError, ValueError):
                    lines = Path(resolved).read_text(encoding="utf-8", errors="ignore").splitlines()
                    if lines and lines[0].startswith("#!"):
                        shebang = shlex.split(lines[0][2:].strip())
                        if shebang:
                            cand = shebang[-1] if Path(shebang[0]).name == "env" else shebang[0]
                            if _PYTHON_NAME_RE.match(Path(cand).name):
                                meta_python = shutil.which(cand, path=env.get("PATH")) if os.sep not in cand else cand
                if not meta_python:
                    for name in ("python", "python3"):
                        sibling = Path(resolved).parent / name
                        if sibling.is_file() and os.access(sibling, os.X_OK):
                            meta_python = str(sibling)
                            break
            existing = {row["prerequisite"] for row in entries}
            for pkg in _missing_declared_pytest_plugins((cwd, tree), meta_python, env, timeout):
                if pkg not in existing:
                    entries.append(
                        {
                            "prerequisite": pkg,
                            "kind": "python package",
                            "evidence": f"Declared pytest plugin '{pkg}' is not installed ({plugin_trigger})",
                            "command": command_text,
                            "criteria": [],
                            "working_dir": working_dir,
                            "interpreter": resolved,
                        }
                    )
        return entries


def environment_prerequisites(state: RunState, body=None) -> list[dict]:
    """Missing suite prerequisites for the suite ``state`` will approve and prove (#4624)."""
    try:
        from . import autocode_replay_checks as recorded_checks
    except ImportError:
        import autocode_replay_checks as recorded_checks
    settings = state.get("settings") or {}
    if recorded_checks.simulated(settings) or test_cases.non_build(state):
        return []
    workspace = state.get("workspace")
    if not workspace or not Path(workspace).is_dir():
        return []
    ws_path = Path(workspace)
    base = run_base.base_commit(state, ws_path)
    if not base or not _resolvable_base_tree(ws_path, base):
        return []
    options = settings.get("regression") or {}
    command = str(options.get("test_command") or "").strip() or None
    regression_command = str(options.get("regression_command") or "").strip() or None
    framework = (
        verify.command_framework(command, test_report=options.get("test_report"))
        or package_scope.own(settings, command, verify.command_framework)
        or package_scope.recognize(command, verify.command_framework)
        if command
        else None
    )
    python = (
        (framework.python if framework and framework.name in ("pytest", "unittest") else None)
        or (test_environment.python_for_test_command(ws_path, command) if command else None)
        or (test_environment.python_for_test_command(ws_path, regression_command) if regression_command else None)
        or options.get("python")
        or test_environment.run_python(state, ws_path)
    )
    plan_body = (
        body
        if isinstance(body, dict)
        else ((state.get("goal_contract") or {}).get("body") if isinstance(state.get("goal_contract"), dict) else None)
    )
    extra_frameworks: list[Any] = []
    if framework is None and not command:
        detection: dict[str, Any] = {"base": base}
        if "package" in settings:
            detection.update(package_scope.detection(settings))
        if options.get("test_root"):
            detection["test_root"] = options["test_root"]
        framework = verify.detect_framework(ws_path, python=python, **detection)
        if (
            not package_scope.of(settings)
            and not options.get("test_root")
            and not regression_command
            and isinstance(plan_body, dict)
        ):
            detect = lambda directory: verify.detect_framework(directory, python=python)  # noqa: E731

            def _runs_test(found, path: str) -> bool:
                if found is None:
                    return False
                directory = getattr(found, "directory", None)
                if directory and not package_scope.contains(directory, path):
                    return False
                if found.targeted([path]):
                    return True
                file_kind = kind(path)
                return file_kind is not None and file_kind == RUNNER_KIND.get(found.name)

            tests = suite_tests(plan_body)
            if tests:
                root_framework = framework
                runs_any = lambda found, items=tests: any(_runs_test(found, path) for path in items)  # noqa: E731
                chosen = (
                    package_scope.for_tests(ws_path, root_framework, tests, detect, runs=runs_any) or root_framework
                )
                held = [path for path in tests if _runs_test(chosen, path)]
                stray = [path for path in tests if not _runs_test(chosen, path)]
                if stray:
                    grouped: dict[str, list[str]] = {}
                    for path in stray:
                        projects = package_scope.projects_around(ws_path, str(PurePosixPath(path).parent))
                        grouped.setdefault(projects[0] if projects else "", []).append(path)
                    companions = []
                    for project, group in sorted(grouped.items()):
                        companion_fw = root_framework if not project else package_scope.detect(ws_path, project, detect)
                        if companion_fw is not None and any(_runs_test(companion_fw, path) for path in group):
                            companions.append(companion_fw)
                    if held:
                        runs_held = lambda found, items=held: any(_runs_test(found, path) for path in items)  # noqa: E731
                        chosen = (
                            package_scope.for_tests(ws_path, root_framework, held, detect, runs=runs_held)
                            or root_framework
                        )
                    elif companions:
                        chosen = companions.pop(0)
                    own = getattr(chosen, "directory", None) or ""
                    extra_frameworks = [fw for fw in companions if (getattr(fw, "directory", None) or "") != own]
                framework = chosen
            elif framework is None or not package_scope.is_project(ws_path):
                paths = _planned(plan_body)
                code_paths = [path for path in paths if test_results.is_code_path(path)] or paths
                if code_paths:
                    nested = package_scope.enclosing(ws_path, code_paths, detect, runs=bool)
                    if nested is not None:
                        framework = nested
    if framework is not None and not command:
        contract = (
            {"body": body, "approval_status": "approved"} if isinstance(body, dict) else state.get("goal_contract")
        )
        env_vars, _ = plan_environment.declared(contract, framework)
        if env_vars:
            framework = plan_environment.apply(framework, env_vars)
        applied_extras: list[Any] = []
        for extra_fw in extra_frameworks:
            extra_env, _ = plan_environment.declared(contract, extra_fw)
            applied_extras.append(plan_environment.apply(extra_fw, extra_env) if extra_env else extra_fw)
        extra_frameworks = applied_extras
    suite = command or (framework.suite if framework is not None else None)
    dependencies = state.get("project_workspace") or str(ws_path)
    candidates: dict[str, Any] = {}
    if suite:
        candidates[suite] = framework
    for extra_fw in extra_frameworks:
        if extra_fw.suite:
            candidates.setdefault(extra_fw.suite, extra_fw)
    if regression_command and regression_command not in candidates:
        candidates[regression_command] = verify.command_framework(
            regression_command, test_report=options.get("test_report")
        ) or package_scope.recognize(regression_command, verify.command_framework)
    # A focused proof can pass while a separate suite required by the plan cannot collect.
    # Admit only literal Python suites the existing setup probe understands, never shell text.
    criteria: dict[str, list[str]] = {}
    for row in (plan_body or {}).get("acceptance_criteria") or []:
        method = str(row.get("verification_method") or "").strip()
        if row.get("human_review") or not method.lower().startswith("suite:"):
            continue
        planned = test_cases.guard_command(method)
        if planned and _parse_python_suite(package_scope.within(planned)):
            candidates.setdefault(planned, None)
            criteria.setdefault(planned, []).append(row["id"])
    for candidate_cmd, candidate_fw in candidates.items():
        found = missing_suite_prerequisites(
            ws_path, candidate_cmd, framework=candidate_fw, base=base, dependencies_from=dependencies
        )
        if found:
            if candidate_cmd in criteria:
                for entry in found:
                    entry["criteria"] = criteria[candidate_cmd]
            return found
    return []


def format_missing_prerequisites(entries: list[dict]) -> str:
    """Render a pre-approval stop message naming every missing prerequisite, cwd, interpreter and command."""
    names = ", ".join(
        f"{row['prerequisite']} ({row['kind']})" if row.get("kind") else str(row["prerequisite"])
        for row in entries
        if row.get("prerequisite")
    )
    first = entries[0] if entries else {}
    details = []
    if first.get("working_dir"):
        details.append(f"working directory `{first['working_dir']}`")
    if first.get("interpreter"):
        details.append(f"interpreter `{first['interpreter']}`")
    if first.get("command"):
        details.append(f"command `{first['command']}`")
    where = " at " + ", ".join(details) if details else ""
    evidences = [str(row.get("evidence") or "").strip() for row in entries if str(row.get("evidence") or "").strip()]
    observed = f" Observed: {'; '.join(dict.fromkeys(evidences))}" if evidences else ""
    return (
        f"Test suite prerequisites are missing{where}: {names}.{observed} "
        "Provide an isolated environment or interpreter with these declared test dependencies before approving this proof."
    )
