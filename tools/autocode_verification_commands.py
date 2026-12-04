"""Pure command recognition and selection for independent verification."""

import shlex
from pathlib import PurePosixPath

try:
    from . import autocode_cargo_tests as cargo_tests
    from . import autocode_go_tests as go_tests
    from . import autocode_jest_tests as jest_tests
    from . import autocode_junit_tests as junit_tests
    from . import autocode_minitest_tests as minitest_tests
    from . import autocode_mocha_tests as mocha_tests
    from . import autocode_node_tests as node_tests
    from . import autocode_project_kinds as project_kinds
    from . import autocode_python_tests as python_tests
    from . import autocode_vitest_tests as vitest_tests
    from .autocode_test_framework import Framework
except ImportError:
    import autocode_cargo_tests as cargo_tests
    import autocode_go_tests as go_tests
    import autocode_jest_tests as jest_tests
    import autocode_junit_tests as junit_tests
    import autocode_minitest_tests as minitest_tests
    import autocode_mocha_tests as mocha_tests
    import autocode_node_tests as node_tests
    import autocode_project_kinds as project_kinds
    import autocode_python_tests as python_tests
    import autocode_vitest_tests as vitest_tests
    from autocode_test_framework import Framework


def _go_test(command):
    """A plain `go test ...` command the runner can ask for per-test JSON events (not a shell pipeline)."""
    return go_tests.parse(command) is not None


def _mentions_tests(command, test_paths):
    """True when a shell word of ``command`` names a changed test file (or a pytest node in it)."""
    try:
        words = shlex.split(command, comments=True)
    except ValueError:
        words = command.split()
    for path in test_paths:
        module = str(PurePosixPath(path).with_suffix("")).replace("/", ".")
        for word in words:
            if word in (path, "./" + path, module) or word.startswith((path + "::", module + ".")):
                return True
    return False


def select_commands(framework, test_paths, *, suite_command=None, regression_command=None, reported=None):
    """Choose commands: explicit flags, then detection, then the builder's report.

    A builder-reported command is used only to give the Builder feedback: it
    can never make the verdict PASS, because the candidate would be judged by a
    check it chose. A builder regression command must also name a changed test.
    """
    reported = reported or {}
    notes = []
    suite, suite_source = suite_command, "explicit" if suite_command else None
    if not suite and framework:
        suite, suite_source = framework.suite, f"detected:{framework.name}"
    if not suite and str(reported.get("test_command", "")).strip():
        suite, suite_source = reported["test_command"].strip(), "builder"
    regression, regression_source = regression_command, "explicit" if regression_command else None
    if not regression and framework:
        roles = getattr(framework, "test_roles", None)
        derived = framework.targeted(roles.selectors(test_paths) if roles is not None else test_paths)
        if derived:
            regression, regression_source = derived, f"derived:{framework.name}"
    if not regression and suite and held_by_suite(framework, suite, test_paths):
        regression, regression_source = suite, f"suite:{framework.name}"
    builder_regression = str(reported.get("regression_command", "")).strip()
    if not regression and builder_regression:
        if _mentions_tests(builder_regression, test_paths):
            regression, regression_source = builder_regression, "builder"
        else:
            notes.append("Ignored the builder's regression command because it does not name a changed test file")
    return {
        "suite": suite,
        "suite_source": suite_source,
        "regression": regression,
        "regression_source": regression_source,
        "notes": notes,
    }


def held_by_suite(framework, suite, test_paths) -> bool:
    """True when the changed test files are all files that tests read, and the runner names each test.

    A golden file, a snapshot or a fixture (``tests/golden/report.txt``, ``__snapshots__/x.test.js.snap``,
    ``testdata/report.golden``) is no test a runner can be pointed at: the tests that read it are in files
    the change left alone. The framework's own suite runs them, so it is the regression command, and its
    per-test results say which tests fail on the original code with the changed files and pass with the
    change. A real run that updated only a golden file ended by asking the person for a regression command
    (2026-11-14). A changed test file that holds code is never left to this: no test of the suite may run it.
    """
    paths = list(test_paths)
    return bool(
        paths
        and framework is not None
        and suite == framework.suite
        and framework.per_test
        and all(PurePosixPath(path).suffix not in project_kinds.CODE_SUFFIXES for path in paths)
    )


def command_framework(command, *, test_report=None):
    """Recognize a plain runner invocation, never infer coverage from similar text."""
    if test_report is not None:
        return junit_tests.JUnitFramework(command, test_report)
    # Execution adds unittest verbosity so it can retain named outcomes. Choose
    # that same collector before falling back to repository framework detection.
    invocation = python_tests.parse(python_tests.verbose_unittest(command))
    if invocation:
        return Framework(invocation.kind, command, python=invocation.python, invocation=invocation)
    invocation = node_tests.parse(command)
    if invocation:
        return Framework("node", command, invocation=invocation)
    invocation = go_tests.parse(command)
    if invocation and not invocation.compile_only:
        return Framework("go", command, invocation=invocation)
    if cargo_tests.command_words(command):
        return Framework("cargo", command)
    if vitest_tests.command_words(command):
        return Framework("vitest", command)
    if jest_tests.command_words(command):
        return Framework("jest", command)
    if mocha_tests.command_words(command):
        return Framework("mocha", command)
    if minitest_tests.command_words(command):
        return Framework("minitest", command)
    return None


def regression_framework(framework, commands, recognize_package=None):
    """The runner Framework for ``commands['regression']``, or ``framework`` when the suite or an opaque command runs.

    A project detected as ``pytest`` whose approved plan or settings run ``python -m unittest ...`` (or vice
    versa) must instrument, expect and parse per-test results from the regression command's own runner (#4517),
    while whole-suite fallback (``suite:...``) and ``--test-report`` bindings keep ``framework`` unchanged.
    """
    command = (commands or {}).get("regression") if isinstance(commands, dict) else None
    source = ((commands or {}).get("regression_source") or "") if isinstance(commands, dict) else ""
    if (
        framework is None
        or not isinstance(command, str)
        or not command.strip()
        or command == (commands or {}).get("suite")
        or source.startswith("suite:")
        or getattr(framework, "test_report", None) is not None
    ):
        return framework
    found = command_framework(command)
    if found is None and recognize_package is not None:
        found = recognize_package(command, command_framework)
    if found is None:
        return framework
    if found.name == framework.name and getattr(found, "directory", None) == getattr(framework, "directory", None):
        return framework
    if found.python is None:
        found.python = framework.python
    if found.setup is None:
        found.setup = framework.setup
    if found.test_root is None:
        found.test_root = framework.test_root
    if hasattr(framework, "test_roles") and not hasattr(found, "test_roles"):
        found.test_roles = framework.test_roles
    return found


def configured_targeted(settings, test_paths):
    """The saved ``--test-command`` narrowed to these test files, or None to use the detected suite (#2609).

    Only a plain runner invocation (``command_framework``) is narrowed; any other saved command
    leaves the files to the detected suite, never a guessed spelling.
    """
    command = ((settings or {}).get("regression") or {}).get("test_command")
    framework = command_framework(command) if isinstance(command, str) and command.strip() else None
    return framework.targeted(list(test_paths)) if framework else None


# Runners that choose test files by their kind (a Python module, a Node script, a Go package, an RSpec
# file). A suite of one of these that targets none of a change's tests cannot hold them (#2889).
TARGETING = frozenset({"pytest", "unittest", "node", "go", "jest", "vitest", "mocha", "rspec", "minitest"})


def cannot_run(framework, test_paths) -> bool:
    """True when ``framework`` chooses test files by kind and runs none of ``test_paths``.

    Its whole suite then never runs them, so it passing on the original code shows nothing about them.
    A runner that cannot be targeted (``make test``, an unrecognised command) or that always runs every
    test target (``cargo test``) may hold any test, so it is never said to exclude one.
    """
    paths = list(test_paths)
    return bool(paths) and framework is not None and framework.name in TARGETING and not framework.targeted(paths)


def unheld(framework, suite, test_paths) -> str | None:
    """Why the whole ``suite`` cannot show whether ``test_paths`` fail on the original code, or None.

    Only the framework's own suite is judged: a trusted command it does not describe may hold them.
    """
    if framework is None or suite != framework.suite or not cannot_run(framework, test_paths):
        return None
    return (
        "The proving tests are not in the suite that ran, so it cannot show whether they fail on the "
        f"original code: {', '.join(test_paths)} (the {framework.name} suite `{framework.suite}` cannot run them)"
    )


def untargeted(framework, test_paths) -> str:
    """Say which suite could not run these test files, so a wrong binding reads as one (#2609)."""
    found = f"the detected {framework.name} suite `{framework.suite}`" if framework else "no detected test suite"
    return f"no test command runs these files: {', '.join(test_paths)} ({found} cannot run them)"
