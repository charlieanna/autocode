"""Parse Python test declarations, literal commands and results without running them."""

import ast
import fnmatch
import hashlib
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

try:
    from . import autocode_project_kinds as project_kinds
    from . import autocode_shell_syntax as shell_syntax
    from . import autocode_test_setup as test_setup
except ImportError:
    import autocode_project_kinds as project_kinds
    import autocode_shell_syntax as shell_syntax
    import autocode_test_setup as test_setup

# The shell syntax that makes a command more than one Python invocation. Not the backslash: a Windows
# interpreter path holds one.
PYTHON_SHELL_SYNTAX = ";&|<>`$\n"

COLLECTION_ERROR = re.compile(r"unittest\.loader\.(_FailedTest|ModuleImportFailure)|^::")
# A test method, or a module unittest skipped at import: "pkg.mod (unittest.loader.ModuleSkipped.pkg.mod)" (#2944).
UNITTEST_HEADER = re.compile(r"^(\w+|[\w.]+(?= \(unittest\.loader\.ModuleSkipped\.)) \(([\w.-]+)\)")
UNITTEST_STATUS = re.compile(r"\.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)\b")
UNITTEST_BARE_STATUS = re.compile(r"(ok|FAIL|ERROR|expected failure|unexpected success)|skipped( .*)?")
UNITTEST_FIXTURES = frozenset({"setUpClass", "tearDownClass", "setUpModule", "tearDownModule"})

# The Python test modules a targeted unittest or pytest command is given.
TEST_MODULE = project_kinds.targets("unittest")


def discover_command(python, start, tests) -> str:
    """unittest discovery from ``start`` (`` -s DIR`` or ""), collecting ``tests``."""
    return f"{shlex.quote(python)} -m unittest discover -v{start}{discovery_pattern(tests)}"


def discovery_pattern(tests) -> str:
    """The ``-p`` option unittest discovery needs to collect ``tests``, or "" for its default ``test*.py``.

    A project whose test modules are all named ``*_test.py`` (colorama's ``ansi_test.py``) ran no test
    at all under the default, and its base suite was "broken" (setup sweep, docs/setup-sweep.md). A
    project with modules of both kinds keeps the default: a pattern collecting both would also import
    modules that are not tests.
    """
    names = [PurePosixPath(path).name for path in tests]
    if not names or any(fnmatch.fnmatch(name, "test*.py") for name in names):
        return ""
    return " -p '*_test.py'" if all(name.endswith("_test.py") for name in names) else ""


def empty_package_marker(path: str, source: str) -> bool:
    """Only a Python package marker with no executable AST can lack test coverage."""
    if Path(path).name != "__init__.py":
        return False
    try:
        return not ast.parse(source).body
    except (SyntaxError, ValueError):
        return False


def deleted_test_evidence(changes, tests, base_suite, replaced, read):
    """Keep deleted coverage, excluding proven empty Python package markers and plan-superseded test files."""
    results = ((base_suite or {}).get("receipt") or {}).get("results") if isinstance(base_suite, dict) else None
    kept = []
    identities = {}
    for path in tests:
        if changes[path] != "deleted":
            continue
        data = read(path)
        source = data.decode("utf-8", errors="replace")
        if Path(path).name == "__init__.py" and empty_package_marker(path, source):
            continue
        ids = project_kinds.original_file_tests(path, source, results)
        identities[path] = {"tests": ids, "sha256": hashlib.sha256(data).hexdigest()}
        if ids and replaced and all(replaced(tid, file=path) for tid in ids):
            continue
        kept.append(path)
    failures = ["Existing test files were deleted: " + ", ".join(kept)] if kept else []
    return identities, failures


def pytest_case_names(cases, tree):
    """Pair each report case with its owned identity, sharing module lookups."""
    classnames = {}
    for case in cases:
        classname = case.get("classname", "")
        if classname not in classnames:
            classnames[classname] = pytest_classname(classname, tree)
        yield f"{classnames[classname]}::{case.get('name', '')}", case


def pytest_classname(classname: str, tree) -> str:
    """Remove only a proven physical scratch-root prefix from an existing module.

    Pytest may choose an ancestor's pyproject as rootdir even without pytest
    options there. Keep its configured collection unchanged; compare results
    relative to the owned project. Real project prefixes and ambiguous mappings
    stay intact rather than borrowing another module's identity.
    """
    if tree is None:
        return classname
    root = Path(tree).absolute()
    owned_root = root.resolve()

    def module_exists(name):
        parts = name.split(".")
        if any(not part or any(separator in part for separator in ("/", "\\", ":")) for part in parts):
            return False
        for end in range(len(parts), 0, -1):
            module = root.joinpath(*parts[:end]).with_suffix(".py")
            if module.is_file() and module.resolve().is_relative_to(owned_root):
                return True
        return False

    if module_exists(classname):
        return classname
    candidates = set()
    for physical in {root, owned_root}:
        for ancestor in physical.parents:
            prefix = physical.relative_to(ancestor).as_posix().replace("/", ".") + "."
            if classname.startswith(prefix):
                candidate = classname[len(prefix) :]
                if module_exists(candidate):
                    candidates.add(candidate)
    return next(iter(candidates)) if len(candidates) == 1 else classname


def prefers_pytest(sources: dict[str, str]) -> bool:
    """Declared pytest tests need pytest; explicit unittest load_tests hooks win.

    Only default pytest module names imply collection without configuration.
    Package markers are inspected for hooks, never treated as test modules.
    """
    found = False
    for path, source in sources.items():
        try:
            nodes = ast.parse(source).body
        except (SyntaxError, ValueError):
            continue  # Execution still has to establish complete collection.
        name = Path(path).name
        collectable = name.startswith("test_") or name.endswith("_test.py")
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name == "load_tests":
                    return False
                found |= collectable and node.name.startswith("test_")
            elif isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                (alias.asname or alias.name) == "load_tests" for alias in node.names
            ):
                return False
            elif collectable and isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                unittest_class = any(
                    isinstance(base, ast.Attribute)
                    and base.attr == "TestCase"
                    or isinstance(base, ast.Name)
                    and base.id == "TestCase"
                    for base in node.bases
                )
                found |= not unittest_class and any(
                    isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_")
                    for child in node.body
                )
    return found


def prefers_pytest_in(directory, files, read) -> bool:
    """Inspect only test modules and package collection hooks from the caller's inventory."""
    return prefers_pytest(
        {
            path: read(directory / path)
            for path in files
            if TEST_MODULE.match(Path(path).name) or Path(path).name == "__init__.py"
        }
    )


FAMILY_DIRS = ("components", "repos")
# Monorepo package folders (2026-11-06): each package runs its own tests from its own folder, and
# without a parent ``__init__.py`` a root ``unittest discover`` never enters the folder and finds
# none. A run then could not prove the existing tests and asked a person to add a marker file
# (docs/bugs/2026-11-02-retry-loops.md). Each package with tests runs as an isolated member of its
# folder instead, as the collector already runs components/ (autocode_component_tests).
PACKAGE_DIRS = ("packages", "apps", "services", "libs")


def family_inventory(files, read, root: Path):
    """One shared enumeration and dispatch policy for nested unittest suite families.

    Both families — ``components/`` and the joint integration layout ``repos/<member>/``
    (#2414) — enumerate test modules, package markers and member names through the same
    rules here, so the collector command and its semantics cannot drift between
    families. Binding keeps each family's established predicate: a ``components``
    parent package binds through its package markers as it always has, a ``repos``
    parent binds through ``repo_parent_package``. Pure: reads the tracked file list and
    each package ``__init__`` source only.
    """
    tests = [p for p in files if TEST_MODULE.match(PurePosixPath(p).name)]
    packages: dict[str, list[str]] = {family: [] for family in FAMILY_DIRS}
    for path in files:
        parts = PurePosixPath(path).parts
        if (
            path.endswith("/__init__.py")
            and len(parts) > 1
            and parts[0] in packages
            and unittest_package(read(root / path))
        ):
            packages[parts[0]].append(path)
    members = {
        family: sorted(
            {
                PurePosixPath(p).parts[1]
                for p in [*tests, *packages[family]]
                if len(PurePosixPath(p).parts) > 2 and PurePosixPath(p).parts[0] == family
            }
        )
        for family in FAMILY_DIRS
    }
    package_families = {
        folder: holding
        for folder in PACKAGE_DIRS
        if f"{folder}/__init__.py" not in files
        and (
            holding := sorted(
                {
                    PurePosixPath(p).parts[1]
                    for p in tests
                    if len(PurePosixPath(p).parts) > 2 and PurePosixPath(p).parts[0] == folder
                }
            )
        )
    }
    return FamilyInventory(
        tests=tests,
        package_families=package_families,
        components=members["components"],
        component_packages=packages["components"],
        repo_members=members["repos"],
        repo_packages=packages["repos"],
        repo_parent_package="repos/__init__.py" in packages["repos"],
    )


@dataclass(frozen=True)
class FamilyInventory:
    tests: list
    components: list
    component_packages: list
    repo_members: list
    repo_packages: list
    repo_parent_package: bool
    # Unmarked monorepo package folders (PACKAGE_DIRS) and the members that hold tests.
    package_families: dict = field(default_factory=dict)

    def any_family(self):
        """Whether any nested family (or family-shaped test tree) selects Python unittest."""
        return bool(self.tests or self.component_packages or self.repo_packages or self.repo_parent_package)

    def has_components(self):
        return bool(self.components or self.component_packages)

    def has_repos(self):
        return bool(self.repo_members or self.repo_parent_package)

    def collected_by_runner(self):
        """Whether the isolated collector must run this tree instead of a root discovery."""
        return self.has_components() or self.has_repos() or bool(self.package_families)

    def collector_arguments(self):
        """The collector's family arguments: components, repos, then each package folder in order."""
        return [
            *(["--components", *self.components] if self.has_components() else []),
            *(["--repos", *self.repo_members] if self.has_repos() else []),
            *(
                word
                for folder, members in self.package_families.items()
                for word in ("--package-family", folder, *members)
            ),
        ]


def unittest_package(source: str) -> bool:
    """A package marker alone is not a suite; only declared tests/hooks select Python."""
    try:
        nodes = ast.parse(source).body
    except (SyntaxError, ValueError):
        return False
    for node in nodes:
        if isinstance(node, ast.FunctionDef) and node.name == "load_tests":
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
            (alias.asname or alias.name) == "load_tests" for alias in node.names
        ):
            return True
        if isinstance(node, ast.ClassDef) and any(
            (isinstance(base, ast.Attribute) and base.attr == "TestCase")
            or (isinstance(base, ast.Name) and base.id == "TestCase")
            for base in node.bases
        ):
            return True
    return False


@dataclass(frozen=True)
class Invocation:
    prefix: tuple[str, ...]
    python: str
    kind: str
    arguments: tuple[str, ...]
    script: str | None = None

    @property
    def entrypoint(self):
        return (self.script,) if self.script else ("-m", self.kind)

    @property
    def discovers(self):
        return bool(self.script) or self.arguments[:1] == ("discover",)

    def render(self, *, arguments=None, prefix=None):
        return shlex.join(
            [
                *(self.prefix if prefix is None else prefix),
                self.python,
                *self.entrypoint,
                *(self.arguments if arguments is None else arguments),
            ]
        )

    def targeted(self, files):
        """Keep environment and collection options when replacing suite paths.

        Unknown option arity cannot safely be guessed. In that case execute the
        original suite, which still supplies named base/candidate results.
        """
        if self.script:
            # Named-test filtering is supported; selecting files would bypass hooks
            # or pretend the whole suite establishes where an individual file loads.
            return None
        if self.kind != "pytest":
            return self._targeted_unittest(files)
        values = {
            "-p",
            "-o",
            "-c",
            "-k",
            "-m",
            "--override-ini",
            "--rootdir",
            "--confcutdir",
            "--import-mode",
            "--tb",
            "--assert",
            "--maxfail",
            "--ignore",
            "--ignore-glob",
            "--deselect",
            "--color",
            "--capture",
        }
        flags = {
            "-q",
            "-v",
            "-vv",
            "-s",
            "-x",
            "--verbose",
            "--quiet",
            "--disable-warnings",
            "--strict-markers",
            "--strict-config",
            "--pyargs",
            "--continue-on-collection-errors",
        }
        kept, index = [], 0
        while index < len(self.arguments):
            word = self.arguments[index]
            if word in values:
                if index + 1 == len(self.arguments):
                    return None
                kept.extend(self.arguments[index : index + 2])
                index += 2
                continue
            if word in flags or ("=" in word and word.split("=", 1)[0] in values):
                kept.append(word)
            elif word.startswith("-"):
                return shlex.join([*self.prefix, self.python, "-m", self.kind, *self.arguments])
            index += 1
        return shlex.join([*self.prefix, self.python, "-m", "pytest", *kept, *files])

    def _targeted_unittest(self, files):
        original = shlex.join([*self.prefix, self.python, "-m", self.kind, *self.arguments])
        discovery = {"-s", "--start-directory", "-p", "--pattern", "-t", "--top-level-directory"}
        flags = {"-b", "--buffer", "-c", "--catch", "-f", "--failfast", "--locals"}
        kept, index = [], 0
        while index < len(self.arguments):
            word = self.arguments[index]
            if word in discovery | {"-k", "--durations"}:
                if index + 1 == len(self.arguments):
                    return original
                if word not in discovery:
                    kept.extend(self.arguments[index : index + 2])
                index += 2
                continue
            if word in flags or word.startswith(("-k", "--durations=")):
                kept.append(word)
            elif word.startswith("--") and word.split("=", 1)[0] in discovery:
                pass
            elif word.startswith("-") and word not in {"-v", "--verbose", "-q", "--quiet"}:
                return original
            index += 1
        return shlex.join([*self.prefix, self.python, "-m", "unittest", "-v", *kept, *files])


def parse(command, *, include_owned=False, owned_directory=None):
    """Parse module invocations; selection-aware consumers may opt into owned collectors.

    File discovery, widening and rewrite consumers retain their module-only contract.
    Recognizing a script for named selection does not give it those capabilities.
    """
    """Accept Python directly or behind env with literal NAME=value assignments."""
    if not isinstance(command, str) or shell_syntax.outside_quotes(command, PYTHON_SHELL_SYNTAX):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    offset = 0
    if words and words[0] in ("env", "/usr/bin/env", "/bin/env"):
        offset = 1
        while offset < len(words) and re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", words[offset]):
            offset += 1
    tail = words[offset:]
    if (
        include_owned
        and len(tail) >= 2
        and re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(tail[0]).name)
        and Path(tail[1]).is_absolute()
        and Path(tail[1]).resolve()
        == (Path(owned_directory) if owned_directory else Path(__file__).parent) / "autocode_component_tests.py"
    ):
        return Invocation(tuple(words[:offset]), tail[0], "unittest", tuple(tail[2:]), script=tail[1])
    if (
        len(tail) < 3
        or not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(tail[0]).name)
        or tail[1] != "-m"
        or tail[2] not in ("pytest", "unittest")
    ):
        return None
    if tail[2] == "unittest" and not {"-v", "--verbose"} & set(tail[3:]):
        return None
    return Invocation(tuple(words[:offset]), tail[0], tail[2], tuple(tail[3:]))


def verbose_unittest(command):
    """A plain unittest command that names every test, or ``command`` unchanged.

    ``-q`` and the default dot reporter print a count, not test names, so a
    passing run cannot show which tests the base ran. ``-v`` only changes that
    report. ``discover`` has to stay the first argument. A shell program is
    left alone: its text is not a single unittest invocation.
    """
    if not isinstance(command, str) or shell_syntax.outside_quotes(command, PYTHON_SHELL_SYNTAX):
        return command
    try:
        words = shlex.split(command)
    except ValueError:
        return command
    offset = 0
    if words and words[0] in ("env", "/usr/bin/env", "/bin/env"):
        offset = 1
        while offset < len(words) and re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", words[offset]):
            offset += 1
    tail = words[offset:]
    if (
        len(tail) < 3
        or not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(tail[0]).name)
        or tail[1] != "-m"
        or tail[2] != "unittest"
    ):
        return command
    args = [word for word in tail[3:] if word not in ("-q", "--quiet")]
    if not {"-v", "--verbose"} & set(args):
        if args and args[0] == "discover":
            args = ["discover", "-v", *args[1:]]
        else:
            args = ["-v", *args]
    rewritten = [*words[:offset], tail[0], "-m", "unittest", *args]
    if rewritten == words:
        return command
    return shlex.join(rewritten)


def _unittest_id(name, owner):
    return owner if owner.endswith("." + name) else f"{owner}::{name}"


def unittest_results(
    text: str, *, component: bool = False, classify_setup: Callable[[str], str | None] | None = None
) -> dict | None:
    """Read named unittest outcomes from text without executing commands or reading files.

    Component suites combine the counts of their separate unittest summaries.
    The caller may classify each failure's isolated traceback as a setup error.
    """
    passed: set[str] = set()
    failed: set[str] = set()
    skipped: set[str] = set()
    collection: set[str] = set()
    setup_errors = {}
    ran = re.findall(r"^Ran (\d+) tests? in ", text, re.M)
    if not ran:
        return None
    total = sum(map(int, ran)) if component else int(ran[-1])
    lines = text.splitlines()
    current = None
    for index, line in enumerate(lines):
        next_line = lines[index + 1] if index + 1 < len(lines) else ""
        if (
            (line == "=" * 70 and next_line.startswith(("FAIL: ", "ERROR: ")))
            or (line == "-" * 70 and re.match(r"^Ran \d+ tests? in ", next_line) is not None)
            or re.match(r"^Ran \d+ tests? in ", line) is not None
        ):
            current = None  # unittest's failure details or summary footer follows
            continue
        match = UNITTEST_HEADER.match(line)
        if match:
            current, rest = _unittest_id(*match.groups()), line[match.end() :]
        elif current is None:
            continue
        else:
            rest = line
        # "name (id) ... ok", a docstring line ending "... ok", or the word alone after test output
        found = UNITTEST_STATUS.search(rest)
        word = found.group(1) if found else None
        if word is None and not match:
            bare = UNITTEST_BARE_STATUS.fullmatch(rest.strip())
            word = bare and ("skipped" if bare.group(0).startswith("skipped") else bare.group(1))
        if word:
            (passed if word == "ok" else skipped if word in ("skipped", "expected failure") else failed).add(current)
            current = None
    for name, owner, detail in test_setup.failure_details(text):
        test = _unittest_id(name, owner)
        failed.add(test)
        reason = classify_setup(detail) if classify_setup is not None else None
        if reason:
            setup_errors[test] = reason
    passed -= failed
    # "setUpClass (m.C) ... skipped" or ERROR (also setUpModule, tearDown*) is outside "Ran N": a
    # skipped fixture names no test (its tests are absent from N); an error is one more failure, but
    # never a test: "Ran 0" with only fixture errors stays zero tests, so it proves nothing.
    fixtures = {test for test in skipped | failed if test.rpartition("::")[2] in UNITTEST_FIXTURES}
    skipped -= fixtures
    total += len(fixtures & failed) if total else 0
    collection = {test for test in failed if COLLECTION_ERROR.search(test)}
    # A parallel module can stop before unittest prints its summary. Its zero
    # count is absent from the aggregate total, so other modules' named results
    # cannot establish completeness. A child timeout remains incomplete even
    # when it printed a summary before it stopped.
    unfinished = any(
        count == "0" or timeout
        for count, timeout in re.findall(r"^FAIL +[0-9.]+s +\S+ \((\d+) tests(, timed out)?\)$", text, re.M)
    )
    complete = not unfinished and len(passed) + len(skipped) + len(failed) >= total

    results = {
        "passed": sorted(passed),
        "failed": sorted(failed),
        "skipped": sorted(skipped),
        "collection_errors": sorted(collection),
        "uncollected": sorted(collection),
        "total": total,
        "complete": complete,
    }
    if setup_errors:
        results["setup_errors"] = setup_errors
    return results
