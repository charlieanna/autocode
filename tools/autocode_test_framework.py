"""Runner descriptions shared by proof adapters, without controller dependencies."""

from __future__ import annotations

import contextlib
import re
import shlex
from pathlib import Path, PurePosixPath

try:
    from . import autocode_command_environment as command_environment
    from . import autocode_go_tests as go_tests
    from . import autocode_project_kinds as project_kinds
    from . import autocode_python_tests as python_tests
except ImportError:
    import autocode_command_environment as command_environment
    import autocode_go_tests as go_tests
    import autocode_project_kinds as project_kinds
    import autocode_python_tests as python_tests

PYTHON_TEST_MODULE = python_tests.TEST_MODULE
# The test files each targeted runner is given, from its language's row (autocode_project_kinds).
GO_TEST = project_kinds.targets("go")
JS_TEST = project_kinds.targets("jest")
RSPEC_TEST = project_kinds.targets("rspec")
MINITEST_TEST = re.compile(r"^(?:.*_test|test_.*)\.rb$")
# The build tools whose own suite runs every test class, and the test source each one compiles and runs.
_JVM = frozenset({".java", ".kt", ".kts", ".scala", ".groovy"})
WHOLE_SUITE_SUFFIXES = {"maven": _JVM, "gradle": _JVM, "phpunit": frozenset({".php"})}
# What a glob or RSpec's comma-separated pattern would read as more than a file name.
_GLOB = re.compile(r"[*?\[\]{},\s\\]")


class Framework:
    """How to run the whole suite and a targeted subset for one project."""

    test_roles: object

    def __init__(
        self,
        name,
        suite,
        *,
        python=None,
        runner=None,
        note="",
        node_files=(),
        invocation=None,
        test_root=None,
        setup=None,
        root=None,
    ):
        self.name, self.suite, self.python, self.runner, self.note = name, suite, python, runner, note
        # The project directory its test paths are relative to, where a targeted command reads them (Go build tags).
        self.root = root
        # The project's own build steps a targeted test command needs first (autocode_node_tests.script_steps);
        # run_suite runs them before it, never before the whole suite, whose own command builds.
        self.setup = setup
        self.node_files = frozenset(node_files)
        self.invocation = invocation
        # A scope descriptor, not authority for the first-root exception in verify().
        self.test_root = test_root
        # NAME=value the approved plan runs this runner with (autocode_plan_environment, #4327): every command
        # derived here starts with it, as the suite does.
        self.environment: dict[str, str] = {}

    @property
    def per_test(self):
        return self.name in project_kinds.PER_TEST_RUNNERS

    def targeted(self, test_paths):
        """The command that runs ``test_paths`` alone, or None when this runner cannot be given them."""
        return command_environment.prefixed(self._targeted(test_paths), self.environment) or None

    def _targeted(self, test_paths):
        files = sorted(test_paths)
        if self.name == "cargo":
            # Cargo builds every test target of the package together, so its changed test files run in
            # the suite itself; the proof reads that run's results per test (autocode_cargo_tests).
            return self.suite if any(p.endswith(".rs") for p in files) else None
        if self.name in WHOLE_SUITE_SUFFIXES:
            # Maven, Gradle and PHPUnit choose the tests they run by class, not by file, and their own suite
            # runs every test class of the project: a changed test file of theirs runs in the suite, and the
            # JUnit reports it writes name each test (autocode_named_reporters, #4364). Before, they could
            # not be given a test file, and the acceptance proof asked the person for a test command.
            suffixes = WHOLE_SUITE_SUFFIXES[self.name]
            return self.suite if any(PurePosixPath(p).suffix in suffixes for p in files) else None
        if self.name == "unittest" and "autocode_component_tests.py" in self.suite:
            # Targeting files directly would bypass package load_tests hooks.
            return self.suite if any(PYTHON_TEST_MODULE.match(PurePosixPath(p).name) for p in files) else None
        if self.name == "node":
            if self.invocation:
                scripts = [
                    p for p in files if PurePosixPath(p).suffix in (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")
                ]
                return self.invocation.targeted(scripts) if scripts else None
            scripts = [p for p in files if p in self.node_files]
            return "node --test " + " ".join(map(shlex.quote, scripts)) if scripts else None
        if self.name == "go":
            go_files = [p for p in files if GO_TEST.match(PurePosixPath(p).name)]
            packages = sorted(
                {"./" + str(PurePosixPath(p).parent) if str(PurePosixPath(p).parent) != "." else "." for p in go_files}
            )
            if not packages:
                return None
            # Keep the approved command's env prefix (#3091) and build tags; parse() reads them, no second parser.
            prefix = list(self.invocation.prefix) if self.invocation else []
            tags = set(self.invocation.tags) if self.invocation else set()
            if self.root is not None:
                # A file behind a //go:build tag compiles only with that tag; without it its tests never run (#4597).
                for path in go_files:
                    with contextlib.suppress(OSError):  # a deleted test file has no constraint to read
                        tags |= go_tests.build_tags(Path(self.root, path).read_text(errors="replace"))
            flags = ["-tags=" + ",".join(sorted(tags))] if tags else []
            return shlex.join([*prefix, "go", "test", *flags, *packages])
        if self.invocation:
            modules = [p for p in files if PYTHON_TEST_MODULE.match(PurePosixPath(p).name)]
            return self.invocation.targeted(modules) if modules else None
        if self.name == "pytest":
            modules = [p for p in files if PYTHON_TEST_MODULE.match(PurePosixPath(p).name)]
            return (
                (f"{shlex.quote(self.python)} -m pytest -q -p no:cacheprovider " + " ".join(map(shlex.quote, modules)))
                if modules
                else None
            )
        if self.name == "unittest":
            modules = [p for p in files if PYTHON_TEST_MODULE.match(PurePosixPath(p).name)]
            return (
                (f"{shlex.quote(self.python)} -m unittest -v " + " ".join(map(shlex.quote, modules)))
                if modules
                else None
            )
        if self.name in ("jest", "vitest", "mocha"):
            scripts = [p for p in files if JS_TEST.match(PurePosixPath(p).name) or p.endswith((".js", ".ts"))]
            if not scripts:
                return None
            verb = {"jest": "jest", "vitest": "vitest run", "mocha": "mocha"}[self.name]
            return f"npx --no-install {verb} " + " ".join(map(shlex.quote, scripts))
        if self.name == "rspec":
            specs = [p for p in files if RSPEC_TEST.match(PurePosixPath(p).name)]
            return (f"{self.runner} " + " ".join(map(shlex.quote, specs))) if specs else None
        if self.name == "minitest":
            scripts = [
                p
                for p in files
                if MINITEST_TEST.match(PurePosixPath(p).name) and PurePosixPath(p).name != "test_helper.rb"
            ]
            if not scripts:
                return None
            prefix = ["bundle", "exec"] if str(self.suite or "").startswith("bundle exec ") else []
            if len(scripts) == 1:
                return shlex.join([*prefix, "ruby", "-Ilib", "-Itest", scripts[0]])
            requires = [arg for script in scripts for arg in ("-r", "./" + script.lstrip("./"))]
            return shlex.join([*prefix, "ruby", "-Ilib", "-Itest", *requires, "-e", ""])
        return None

    def without(self, left_out, remaining):
        return command_environment.prefixed(self._without(left_out, remaining), self.environment) or None

    def _without(self, left_out, remaining):
        """The suite without the test files ``left_out``; ``remaining`` are the project's other test files.

        RSpec and pytest have an option for it, which keeps the suite's own discovery and a short command
        however large the suite is. Every other runner is given the remaining files by name, as
        ``targeted`` gives it any files. None when the runner cannot be given files, as for ``targeted``.
        """
        files, names = sorted(left_out), [PurePosixPath(p).name for p in left_out]
        specs = self.name == "rspec" and all(map(RSPEC_TEST.match, names)) and not any(map(_GLOB.search, files))
        if files and specs:
            # RSpec reads the pattern as a comma-separated list of globs, relative to where it runs.
            return f"{self.runner} --exclude-pattern {shlex.quote(','.join(files))}"
        modules = self.name == "pytest" and not self.invocation and all(map(PYTHON_TEST_MODULE.match, names))
        if files and modules and " -m pytest " in f"{self.suite} ":
            return self.suite + "".join(f" --ignore={shlex.quote(p)}" for p in files)
        return self.targeted(remaining)

    def to_dict(self):
        shown = {"name": self.name, "suite": self.suite, "python": self.python, "note": self.note}
        return {**shown, "setup": self.setup} if self.setup else shown
