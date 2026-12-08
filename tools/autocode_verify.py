"""Model-free verification of a bug-fix candidate.

The runner, not a model, decides whether a fix is proven. Two properties are
checked by executing the project's own tests in scratch worktrees:

* Regression proof (fail-to-pass). The candidate's new or changed test files
  are run twice with identical test code: once over the base revision's source
  and once over the candidate's source. Because the only difference between the
  two trees is the non-test change, a flip is caused by the fix, not by the
  tests. With per-test results, a proof is a named test that ran and failed on
  base and ran and *passed* on the candidate; a module that merely fails to
  import on base, or a test that is skipped or deselected, proves nothing.
* No regressions (pass-to-pass). Every test that passed on base must still
  pass on the candidate: not fail, and not be skipped, deselected or missing.
  Without per-test results the exit code decides when base was green, and the
  outcome stays UNVERIFIED when it was not.

The builder's workspace is never executed in: runs happen in detached worktrees assembled from the
recorded diff, and the candidate snapshot is checked before and after, so a verdict belongs to exactly one
candidate. Commands from the Builder's own report never produce PASS; missing evidence is UNVERIFIED.
"""

from __future__ import annotations

try:
    from . import autocode_joint_inputs as joint_inputs
    from . import autocode_native_check_execution as native_checks
    from . import autocode_shell_syntax as shell_syntax
    from . import autocode_source_snapshot as source_snapshot
except ImportError:
    import autocode_joint_inputs as joint_inputs
    import autocode_native_check_execution as native_checks
    import autocode_shell_syntax as shell_syntax
    import autocode_source_snapshot as source_snapshot

import contextlib
import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlparse

try:
    from . import autocode_agent_env as agent_env
    from . import autocode_base_bound as base_bound
    from . import autocode_changed_tests as changed_tests
    from . import autocode_command_receipt as command_receipt
    from . import autocode_command_supervision as command_supervision
    from . import autocode_dependency_dirs as dependency_dirs
    from . import autocode_diff_coverage as diff_coverage
    from . import autocode_external_venv as external_venv
    from . import autocode_first_go_proof as first_go_proof
    from . import autocode_first_suite as first_suite
    from . import autocode_go_test_prerequisites as go_prerequisites
    from . import autocode_go_tests as go_tests
    from . import autocode_investigation_workspace as investigation_workspace
    from . import autocode_junit_first_suite as junit_first
    from . import autocode_junit_proof as junit_proof
    from . import autocode_junit_tests as junit_tests
    from . import autocode_named_reporters as reporters
    from . import autocode_node_tests as node_tests
    from . import autocode_package_scope as package_scope
    from . import autocode_product_diff_stats as product_stats
    from . import autocode_project_inventory as project_inventory
    from . import autocode_project_kinds as project_kinds
    from . import autocode_prompts as prompts
    from . import autocode_proof_git as proof_git
    from . import autocode_proof_seam as proof_seam
    from . import autocode_proof_stability as proof_stability
    from . import autocode_python_tests as python_tests
    from . import autocode_review_mutation as review_mutations
    from . import autocode_review_proof as review_proof
    from . import autocode_scratch_location as scratch_location
    from . import autocode_scratch_overlay as scratch_overlay
    from . import autocode_scratch_preparation as scratch_preparation
    from . import autocode_scratch_suites as scratch_suites
    from . import autocode_source_binding as source_binding
    from . import autocode_suite_boundary as suite_boundary
    from . import autocode_suite_definition_inputs as definition_inputs
    from . import autocode_suite_definition_scan as definition_scan
    from . import autocode_suite_flakes as suite_flakes
    from . import autocode_test_environment as test_env
    from . import autocode_test_results as test_results
    from . import autocode_test_role_inventory as role_inventory
    from . import autocode_test_root as test_roots
    from . import autocode_toolchain_suite as toolchain_suite
    from . import autocode_util as util
    from . import autocode_verification_preparation as preparation
    from . import autocode_verification_schedule as schedule
    from . import autocode_verify_judgment as judgment
    from . import autocode_verify_result as verify_result
    from . import autocode_vitest_tests as vitest_tests
    from . import autocode_workspace_links as workspace_links
    from .autocode_invocation_environment import without_call_markers
    from .autocode_suite_health import suite_health
    from .autocode_test_framework import Framework
    from .autocode_verification_commands import _go_test, command_framework, select_commands, unheld
    from .autocode_verification_commands import _mentions_tests as _mentions_tests
    from .autocode_verification_commands import regression_framework as _reg_fw
except ImportError:
    import autocode_agent_env as agent_env
    import autocode_base_bound as base_bound
    import autocode_changed_tests as changed_tests
    import autocode_command_receipt as command_receipt
    import autocode_command_supervision as command_supervision
    import autocode_dependency_dirs as dependency_dirs
    import autocode_diff_coverage as diff_coverage
    import autocode_external_venv as external_venv
    import autocode_first_go_proof as first_go_proof
    import autocode_first_suite as first_suite
    import autocode_go_test_prerequisites as go_prerequisites
    import autocode_go_tests as go_tests
    import autocode_investigation_workspace as investigation_workspace
    import autocode_junit_first_suite as junit_first
    import autocode_junit_proof as junit_proof
    import autocode_junit_tests as junit_tests
    import autocode_named_reporters as reporters
    import autocode_node_tests as node_tests
    import autocode_package_scope as package_scope
    import autocode_product_diff_stats as product_stats
    import autocode_project_inventory as project_inventory
    import autocode_project_kinds as project_kinds
    import autocode_prompts as prompts
    import autocode_proof_git as proof_git
    import autocode_proof_seam as proof_seam
    import autocode_proof_stability as proof_stability
    import autocode_python_tests as python_tests
    import autocode_review_mutation as review_mutations
    import autocode_review_proof as review_proof
    import autocode_scratch_location as scratch_location
    import autocode_scratch_overlay as scratch_overlay
    import autocode_scratch_preparation as scratch_preparation
    import autocode_scratch_suites as scratch_suites
    import autocode_source_binding as source_binding
    import autocode_suite_boundary as suite_boundary
    import autocode_suite_definition_inputs as definition_inputs
    import autocode_suite_definition_scan as definition_scan
    import autocode_suite_flakes as suite_flakes
    import autocode_test_environment as test_env
    import autocode_test_results as test_results
    import autocode_test_role_inventory as role_inventory
    import autocode_test_root as test_roots
    import autocode_toolchain_suite as toolchain_suite
    import autocode_util as util
    import autocode_verification_preparation as preparation
    import autocode_verification_schedule as schedule
    import autocode_verify_judgment as judgment
    import autocode_verify_result as verify_result
    import autocode_vitest_tests as vitest_tests
    import autocode_workspace_links as workspace_links
    from autocode_invocation_environment import without_call_markers
    from autocode_suite_health import suite_health
    from autocode_test_framework import Framework
    from autocode_verification_commands import _go_test, command_framework, select_commands, unheld
    from autocode_verification_commands import _mentions_tests as _mentions_tests
    from autocode_verification_commands import regression_framework as _reg_fw

PASS, FAIL, UNVERIFIED = "PASS", "FAIL", "UNVERIFIED"
# Which files are tests, and which are code, by name: one row per language in autocode_project_kinds.
TEST_DIRS = project_kinds.TEST_DIRS
ROOT_TEST_DIRS = project_kinds.ROOT_TEST_DIRS
TEST_NAME = project_kinds.TEST_ROLE
PYTHON_TEST_MODULE = python_tests.TEST_MODULE
CODE_SUFFIXES = project_kinds.CODE_SUFFIXES
DEPENDENCY_DIRS = dependency_dirs.NAMES
COLLECTION_ERROR = python_tests.COLLECTION_ERROR
UNITTEST_HEADER = python_tests.UNITTEST_HEADER
UNITTEST_STATUS = python_tests.UNITTEST_STATUS
UNITTEST_BARE_STATUS = python_tests.UNITTEST_BARE_STATUS
UNITTEST_FIXTURES = python_tests.UNITTEST_FIXTURES
TAIL_CHARS = 4000
DEFAULT_TIMEOUT = 900


# --- classification --------------------------------------------------------


is_test_path = test_results.is_test_path
is_code_path = test_results.is_code_path


_git, _read_git, _scratch_env = proof_git.command, proof_git.read, proof_git.scratch_env


def _document_only_base(workspace, base, *, dependencies_from=None, independent=None, ignored_inputs=None):
    """True when the base the proof runs holds no behavior: every entry of the pinned tree is a regular
    non-executable blob that is the root README.md or, when the candidate cannot have hidden ignored code
    (below), a Markdown document, a .gitignore, an empty file, or, if no nonempty file in the base is code or a
    test path, a project, dependency or license manifest (``first_suite.manifest``, #1783) or a plain text or
    data file the deliverable reads (``data_file``, #2036; ``plain_note``, #2259; ``test_harness``); and
    make_tree copies no git-ignored code into the proof trees (``generated_sources`` of ``dependencies_from``
    is empty, and so is the launch inventory of an in-place run, ``ignored_inputs``).

    Filename conventions cannot establish absence of existing behavior, so this inventory is deliberately
    narrow: other non-empty files, executable files, links and submodules need preservation. Ignored files
    are not versioned: copy_generated_sources puts ignored code beside tracked files into the base and
    candidate trees, so any such file counts as existing behavior. A checkout the candidate does not edit
    (a task worktree's original) is trusted for them; the workspace itself (an --in-place run, paths
    resolved) and a checkout an earlier Builder worked in (``independent=False``) are not, since the
    candidate can delete or un-ignore code before the proof reads it. There, or with no ``dependencies_from``,
    only the root README.md is accepted, unless the in-place run's launch record binds its ignored inputs
    (``ignored_inputs.recorded``, nothing ``unverified``): supply refuses a recorded file that changed or went
    missing. Third-party dependencies (node_modules, venvs, an ignored vendor/) count only where
    ``generated_sources`` lists a file (docs/bugs/2026-10-06-regression-proof-scaffold-base.md).
    """
    # An in-place run's launch record (autocode_launch_inputs.record, taken before any provider ran)
    # lists the ignored code the checkout held at launch, and supply refuses (unverified) once any of
    # it changed or went missing: the candidate cannot hide it, as in a separate checkout.
    launch_bound = bool(
        ignored_inputs is not None and getattr(ignored_inputs, "recorded", False) and not ignored_inputs.unverified
    )
    separate = independent is not False and (
        launch_bound or (bool(dependencies_from) and Path(dependencies_from).resolve() != Path(workspace).resolve())
    )
    regular = project_inventory.regular_entries(_read_git(workspace, "ls-tree", "-r", "-l", "-z", base))
    if regular is None:
        return False
    launched = ignored_inputs.generated if ignored_inputs is not None else {}
    # With no code or test file in the base, the suite had nothing to run, so a
    # manifest holds no behavior to preserve (#1783).
    source = first_suite.holds_source(regular, lambda path: is_code_path(path) or is_test_path(path))
    read = first_suite.blob_reader(workspace, base)
    accepted = [
        first_suite.inert_base_file(path, size, separate=separate, source=source, read=read) for path, size in regular
    ]
    return not generated_sources(dependencies_from) and not launched and all(accepted)


def _untested_base(workspace, base) -> bool:
    paths = project_inventory.regular_paths(_read_git(workspace, "ls-tree", "-r", "-l", "-z", base), executable=True)
    return paths is not None and not any(map(project_kinds.test_rule(paths), paths))


_package_scripts = suite_boundary.package_scripts
_suite_package_script = suite_boundary.suite_package_script


def _ignored(path: str) -> bool:
    # Top-level dependency links are runner-made (link_dependencies), never part of a fix.
    return (
        path.startswith((".autocode/", ".autocode-ui/"))
        or "/__pycache__/" in f"/{path}"
        or path.endswith(".pyc")
        or path in DEPENDENCY_DIRS
        or path.endswith("/node_modules")  # a nested package's link (link_dependencies)
    )


def _reachable(workspace, path) -> bool:
    """``path`` exists and is reached through real directories only, so Git can stage what is there."""
    return os.path.lexists(Path(workspace, path)) and not any(
        Path(workspace, parent).is_symlink() for parent in list(PurePosixPath(path).parents)[:-1]
    )


@contextlib.contextmanager
def _staged(workspace, base=None, *, keep=False, tracked=None):
    """(Git's environment with a scratch index holding the working tree as `git add -A` stages it,
    the untracked Git repositories it cannot stage, as ``dir/``).

    The index starts as a copy of the real one, so tracked files keep their stat cache; the real
    index, HEAD and the files are untouched. Untracked files count, ignored ones do not, except a
    file ``base`` holds that is still there. Run state and bytecode (_ignored) keep the real index's
    entries. Objects go to a scratch store that is dropped afterwards unless ``keep`` (a commit that
    must last). A ``tracked`` list is filled with the paths the copied index holds, before any update-index.

    Plumbing only, never `git add`: it refuses a pathspec that names an ignored path (a gitignored
    .autocode, AutoCode's own info/exclude rule) and `add -u -- .` an index with no files."""
    with tempfile.TemporaryDirectory(prefix="autocode-index-") as scratch:
        env = _scratch_env(workspace, scratch, keep_objects=keep)
        real = Path(workspace, _read_git(workspace, "rev-parse", "--git-path", "index").strip())
        if real.is_file():
            shutil.copy2(real, env["GIT_INDEX_FILE"])  # with its timestamp: a racily clean entry stays racy
        if tracked is not None:
            tracked.extend(filter(None, _read_git(workspace, "ls-files", "-z", "--cached", env=env).split("\0")))
        dirty = [
            path
            for path in _read_git(
                workspace, "-c", "core.fsmonitor=false", "diff-files", "--name-only", "-z", env=env
            ).split("\0")
            if path and not _ignored(path)
        ]
        others = [
            path
            for path in _read_git(workspace, "ls-files", "-z", "--others", "--exclude-standard", env=env).split("\0")
            if path and not _ignored(path)
        ]
        repositories = [path for path in others if path.endswith("/")]  # Git never stages inside one
        there = {path: _reachable(workspace, path) for path in dirty}
        gone = [path for path in dirty if not there[path]]
        add = [path for path in dirty if there[path]] + [path for path in others if not path.endswith("/")]
        if base:
            ignored = set(
                _read_git(
                    workspace,
                    "diff-index",
                    "--cached",
                    "--diff-filter=D",
                    "--name-only",
                    "-z",
                    "--no-renames",
                    base,
                    "--",
                    env=env,
                ).split("\0")
            ).difference(add, gone, [""])
            add += [
                path
                for path in sorted(ignored)
                if not _ignored(path)
                and _reachable(workspace, path)
                and (Path(workspace, path).is_symlink() or Path(workspace, path).is_file())
                and not path.startswith(tuple(repositories))
            ]
        for options, paths in ((("--force-remove",), gone), (("--add", "--remove", "--replace"), add)):
            if paths:
                _git(workspace, "update-index", *options, "-z", "--stdin", env=env, input="\0".join(paths) + "\0")
        yield env, repositories


def _changes(workspace, base, env, repositories, source_paths=()) -> dict[str, str]:
    tokens = _read_git(workspace, "diff-index", "--cached", "--name-status", "-z", "--no-renames", base, "--", env=env)
    tokens = tokens.split("\0")
    changes = {
        path: {"A": "added", "D": "deleted"}.get(status[:1], "modified")
        for status, path in zip(tokens[0::2], tokens[1::2], strict=False)
        if path
    }
    changes.update(dict.fromkeys(repositories, "added"))
    for path in _read_git(workspace, "diff-files", "--name-only", "-z", "--diff-filter=M", env=env).split("\0"):
        if path and Path(workspace, path).is_dir():  # a submodule with uncommitted work, as `git diff` shows it
            changes.setdefault(path, "modified")
    if source_paths:
        tracked = set(filter(None, _read_git(workspace, "ls-files", "-z", "--cached", env=env).split("\0")))
        selected = source_snapshot.snapshot(workspace, paths=source_paths)
        for path, identity in selected["files"].items():
            if identity.startswith(("submodule:", "uninitialized-submodule")):
                changes.pop(path, None)
        for path, identity in source_snapshot.inventory(workspace, paths=source_paths).items():
            if path not in tracked and identity != "deleted":
                changes[path] = "added"
    return {path: status for path, status in sorted(changes.items()) if not _ignored(path)}


def changed_files(workspace, base, *, source_paths=()) -> dict[str, str]:
    """Every path whose content differs from ``base``: committed, staged, dirty or untracked, compared
    through a staged copy of the working tree. An untracked Git repository is listed as ``dir/``, added."""
    with _staged(workspace, base) as (env, repositories):
        return _changes(workspace, base, env, repositories, source_paths)


def observe(workspace, base, *, diff=False, files=None) -> dict:
    """One look at the working tree through one scratch index: ``changes`` (as changed_files), the changed
    paths Git does not track (``untracked``, by the index copy as first read), the ``tree`` id and, with
    ``diff``, the unified ``diff`` against ``base``. Nothing is written to the checkout or its object store."""
    held: list[str] = []
    with _staged(workspace, base, tracked=held) as (env, repositories):
        changes = _changes(workspace, base, env, repositories)
        tree = _git(workspace, "write-tree", env=env).strip()
        text = None
        if diff:
            text = _read_git(
                workspace,
                "--literal-pathspecs",
                "diff",
                "--cached",
                "--no-color",
                "--no-ext-diff",
                base,
                "--",
                *(files or ["."]),
                env=env,
            )
    known = set(held)
    untracked = sorted(path for path, status in changes.items() if status != "deleted" and path not in known)
    return {"changes": changes, "untracked": untracked, "tree": tree, "diff": text}


def worktree_tree(workspace, base=None) -> str:
    """The Git tree id of the working tree as `git add -A` would stage it, through a scratch index."""
    with _staged(workspace, base) as (env, _):
        return _git(workspace, "write-tree", env=env).strip()


def stamps(workspace, paths) -> dict:
    """Per path its lstat identity, or when absent that of its nearest existing parent: a write to the path,
    even one undone, changes it."""

    def identity(path):
        info = os.lstat(path)
        return [info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

    found = {}
    for path in paths:
        place = Path(workspace, path)
        while not os.path.lexists(place) and place != Path(workspace):
            place = place.parent
        found[path] = [str(place.relative_to(workspace)), identity(place)]
    return found


def commit_worktree(workspace):
    """HEAD when the checkout matches it, else a new child commit of HEAD holding the working tree as
    changed_files sees it, uncommitted and untracked files included (an untracked Git repository
    cannot be). No ref, index or file changes; None without a HEAD."""
    head = _read_git(workspace, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
    if not head:
        return None
    with _staged(workspace, keep=True) as (env, _):
        tree = _git(workspace, "write-tree", env=env).strip()
    if tree == _read_git(workspace, "rev-parse", "HEAD^{tree}").strip():
        return head
    return _git(
        workspace,
        "-c",
        "user.name=AutoCode",
        "-c",
        "user.email=autocode@localhost",
        "commit-tree",
        "--no-gpg-sign",
        tree,
        "-p",
        head,
        "-m",
        "AutoCode: the checkout as a run started",
    ).strip()


BINARY_LINES = 1000  # a binary change is never "tiny"


def diff_stats(workspace, base, changes, *, roles=None, allow_ambiguous=False) -> dict:
    roles = roles or role_inventory.from_git(workspace, base, is_test_path, changes=changes)
    return product_stats.summarize(
        workspace,
        base,
        changes,
        roles,
        staged=_staged,
        git=_git,
        is_code=is_code_path,
        binary_lines=BINARY_LINES,
        allow_ambiguous=allow_ambiguous,
    )


def removed_python_tests(workspace, base, changes, *, roles=None, replaced=None) -> list[str]:
    """Names of ``def test*`` functions deleted from modified Python test files, except the tests the approved
    plan replaces (``replaced``, a test of an id)."""
    return test_results.removed_python_tests(workspace, base, changes, git=_git, roles=roles, replaced=replaced)


# --- project test frameworks -----------------------------------------------


def python_for(project) -> str:
    return test_env.python_for(project)


def _read(path):
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return ""


def _python_can_import(python, module):
    try:
        return subprocess.run([python, "-c", f"import {module}"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def detect_framework(root, *, python=None, test_root=None, base=None, package=None) -> Framework | None:
    """Detect the project suite, a caller-scoped Python suite with pinned base policy, or a package's suite."""
    if package is not None:  # its directory as the project root; its commands enter that directory
        return package_scope.detect(root, package, lambda directory: detect_framework(directory, python=python))
    root = Path(root)
    # Untracked files count: AutoCode never commits, so in a new project every file the Builder wrote,
    # tests included, is untracked (a live greenfield run found no test command and could not prove its
    # tests, 2026-09-29). Ignored files, such as .autocode/, do not.
    files = [
        p
        for p in _read_git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False).split(
            "\0"
        )
        if p
    ]
    if test_root is not None:
        return _rooted_python(root, test_roots.normalize(test_root), files, python, base=base)
    if any(p.endswith(".py") for p in files):
        # A stray Python helper must not hide a Go, Rust or Node project's own suite (#2604).
        if toolchain_suite.python_is_secondary(files) and (found := toolchain_suite.detect(root, files, is_test_path)):
            return found
        if found := _python_framework(root, files, python, base):
            return found
    return toolchain_suite.detect(root, files, is_test_path)


def _python_framework(root, files, python, base) -> Framework | None:
    python = python or python_for(root)
    configured = _pytest_configured(root, files)
    style = python_tests.prefers_pytest_in(root, files, _read)
    if style or (configured and _python_can_import(python, "pytest")):
        return Framework(
            "pytest",
            f"{shlex.quote(python)} -m pytest -q -p no:cacheprovider --continue-on-collection-errors",
            python=python,
        )
    # One family inventory (autocode_python_tests.family_inventory) drives both nested
    # layouts: components/ and the joint repos/<member>/ workspace (#2414), where no
    # root discovery shape collects the members and a later markerless root tests/
    # directory must not drop them either.
    families = python_tests.family_inventory(files, _read, root)
    tests = families.tests
    if families.any_family():
        note = f"pytest is configured but {python} cannot import it; using unittest" if configured else ""
        plain_start = None
        if base:
            pinned_files = _read_git(root, "ls-tree", "-rz", "--name-only", base).split("\0")
            pinned_tests = [p for p in pinned_files if PYTHON_TEST_MODULE.match(PurePosixPath(p).name)]
            plain_start = test_roots.added_empty_marker_start(root, tests, pinned_tests, pinned_files)
        if plain_start:
            start = " -s " + plain_start
        elif (
            any("/" not in p for p in tests)
            or (root / "tests" / "__init__.py").is_file()
            or (root / "test" / "__init__.py").is_file()
        ):
            start = ""
        elif (root / "tests").is_dir():
            start = " -s tests"
        elif (root / "test").is_dir():
            start = " -s test"
        else:
            start = ""
        runner = str(Path(__file__).with_name("autocode_component_tests.py"))
        if families.collected_by_runner():
            # One command for the whole suite, with bounded derived relative member
            # paths per family: the collector runs the selected root suite once plus
            # each family through the one shared family algorithm (parent hooks own
            # collection; otherwise parent TestCases once and every member isolated),
            # so baseline originals are never hidden by later root joint tests (#2414).
            command = shlex.join(
                [
                    python,
                    runner,
                    "-v",
                    "--root",
                    start.removeprefix(" -s ") or ".",
                    *families.collector_arguments(),
                ]
            )
            return Framework("unittest", command, python=python, note=note)
        return Framework("unittest", python_tests.discover_command(python, start, tests), python=python, note=note)
    return None


# Native pytest policy names are configurations even when empty. Other project
# configuration files require pytest sections or dependency declarations.
_PYTEST_NATIVE_CONFIGS = toolchain_suite.PYTEST_NATIVE_CONFIGS


def _pytest_configured(directory, files, *, read=None) -> bool:
    read = read or _read
    names = {PurePosixPath(p).name for p in files}
    pyproject, setup_cfg, tox = (
        read(directory / "pyproject.toml"),
        read(directory / "setup.cfg"),
        read(directory / "tox.ini"),
    )
    requirements = " ".join(read(directory / p) for p in files if re.match(r"(.*/)?requirements.*\.(txt|in)$", p))
    return bool(
        names.intersection(_PYTEST_NATIVE_CONFIGS)
        or "conftest.py" in names
        or "[tool.pytest" in pyproject
        or "[tool:pytest]" in setup_cfg
        or "[pytest]" in tox
        or re.search(r"\bpytest\b", requirements + pyproject)
    )


def _rooted_python(workspace, test_root, files, python, *, base=None) -> Framework | None:
    """Honor current/ancestor and pinned pytest policy without narrowing collection.

    Removing a policy or its dependency must never replace pytest with unittest.
    """
    directory = workspace / test_root
    entries = {}
    if base:
        for record in _read_git(workspace, "ls-tree", "-r", "-t", "-z", base).split("\0"):
            if record:
                metadata, path = record.split("\t", 1)
                entries[path] = metadata.split()
    base_files = [path for path, entry in entries.items() if entry[1] != "tree"]
    configured = False
    policies = [(files, lambda path: test_roots.read_policy(workspace, path))]
    if base:
        policies.append(
            (base_files, lambda path: test_roots.pinned_policy(workspace, path.relative_to(workspace), entries))
        )
    relative_root = PurePosixPath(test_root)
    for relative_dir in (relative_root, *relative_root.parents):
        policy_dir, prefix = workspace / relative_dir, relative_dir.as_posix()
        for inventory, read in policies:
            relative = inventory if prefix == "." else test_roots.inside(prefix, inventory)
            if policy_dir != directory:
                relative = [path for path in relative if "/" not in path]
            try:
                for path in relative:
                    if PurePosixPath(path).name in _PYTEST_NATIVE_CONFIGS or PurePosixPath(path).name == "conftest.py":
                        read(policy_dir / path)
                configured |= _pytest_configured(policy_dir, relative, read=read)
                if policy_dir == directory:
                    configured |= python_tests.prefers_pytest_in(policy_dir, relative, read)
            except util.Paused:
                raise
            except (OSError, ValueError, RuntimeError):
                return None  # Unknown policy cannot authorize a smaller or first suite.
    files = test_roots.inside(test_root, files)
    if not any(p.endswith(".py") for p in files):
        return None
    python = python or python_for(workspace)
    if configured:
        return Framework(
            "pytest",
            f"{shlex.quote(python)} -m pytest -q -p no:cacheprovider "
            f"--continue-on-collection-errors {shlex.quote(test_root)}",
            python=python,
            test_root=test_root,
        )
    tests = [p for p in files if PYTHON_TEST_MODULE.match(PurePosixPath(p).name)]
    if not tests:
        return None
    package = (directory / "__init__.py").is_file() or f"{test_root}/__init__.py" in base_files
    # Explicit top level visits the start package's load_tests and preserves relative
    # imports even when components/ is a namespace rather than a regular package.
    start = test_root if package else test_roots.unittest_start(test_root, directory, tests)
    top = " -t ." if package else ""
    return Framework(
        "unittest",
        f"{shlex.quote(python)} -m unittest discover -v -s {shlex.quote(start)}{top}",
        python=python,
        test_root=test_root,
    )


# --- execution --------------------------------------------------------------


def _proof_pythonpath(tree, inherited):
    """Path entries inherited from the runner, minus a parent ``tests`` package.

    The tree is already first. A later regular ``tests`` package still captures
    a fixture ``tests/`` directory that has no ``__init__.py``, so the checkout
    that launched the proof must not stay on the path.
    """
    tree_root = Path(tree).resolve()
    kept = []
    for entry in inherited.split(os.pathsep):
        if not entry:
            continue
        root = Path(entry)
        try:
            same_tree = root.resolve() == tree_root
        except OSError:
            same_tree = False
        if not same_tree and (root / "tests" / "__init__.py").is_file():
            continue
        kept.append(entry)
    return kept


def test_environment(tree, env=None):
    """Environment for a command run in ``tree``.

    The tree (and its ``src/``) goes first on PYTHONPATH so an editable install
    of the user's checkout (a ``.pth`` file in a linked venv) cannot shadow the
    code being tested, mapped package names included (#2988). A parent checkout
    whose regular ``tests`` package would capture this tree's ``tests/``
    directory is left off the path. Credentials and launcher call markers are withheld.
    """
    environment = dict(
        agent_env.scrubbed(os.environ if env is None else env),
        PYTHONDONTWRITEBYTECODE="1",
        CI="1",
        npm_config_offline="true",
    )
    environment = without_call_markers(environment)
    roots = [str(Path(tree) / "src")] if (Path(tree) / "src").is_dir() else []
    roots.append(str(tree))
    roots.extend(test_env.scratch_import_roots(tree))
    roots.extend(_proof_pythonpath(tree, environment.get("PYTHONPATH", "")))
    environment["PYTHONPATH"] = os.pathsep.join(roots)
    python = test_env.virtualenv_python(tree)
    if python:
        # Test fixtures often launch `python3` rather than sys.executable.
        # They must inherit the same dependencies as the parent test process.
        environment["PATH"] = str(Path(python).parent) + os.pathsep + environment.get("PATH", "")
        environment["VIRTUAL_ENV"] = str(Path(python).parent.parent)
    else:
        path_value = environment.get("PATH", "")
        if not shutil.which("python", path=path_value):
            resolved_python = shutil.which("python3", path=path_value) or test_env.python_for(tree)
            if resolved_python:
                shim_dir = test_env.ensure_python_shim(resolved_python)
                if shim_dir:
                    environment["PATH"] = f"{shim_dir}{os.pathsep}{path_value}" if path_value else shim_dir
    return environment


def run_command(
    command, cwd, log_path, *, timeout=DEFAULT_TIMEOUT, env=None, checkpoint=None, native_execution=None
) -> dict:
    """Run one owned shell command and return its collected execution receipt."""
    if native_execution is not None:
        if type(native_execution) is not native_checks.NativeCheckExecution:
            raise util.Paused("PAUSED_VISUAL_EVIDENCE", "Original concrete native check owner required")
        return native_execution.run_command(command, cwd, log_path, timeout=timeout, env=env, checkpoint=checkpoint)
    with test_env.own_bytecode_cache(test_environment(cwd, env), cwd) as environment:
        # The supervisor persists the exact receipt it returns, including the
        # execution-environment binding; nothing is appended after persistence.
        return command_supervision.run(command, cwd, log_path, timeout=timeout, env=environment, checkpoint=checkpoint)


with_results = test_results.with_results
_with_results = test_results.with_results
expects_results = test_results.expects_results

_go_results = go_tests.results

_unittest_id = python_tests._unittest_id
_unittest_results = python_tests.unittest_results


def per_test_results(framework, receipt, xml_path, *, tree=None) -> dict | None:
    """Passed, failed and skipped test ids, or None when the run produced no parseable results."""
    return test_results.per_test_results(
        framework,
        receipt,
        xml_path,
        tree=tree,
        go_results=_go_results,
        unittest_results=_unittest_results,
    )


# --- scratch trees ----------------------------------------------------------


def vendored_files(source_root):
    """The ignored, untracked files under ``vendor/`` a scratch tree receives, relative to ``source_root``.

    Only those files: a new tracked vendor tree must not bring candidate code into the base.
    A symlink is followed to the file it names inside ``source_root``; a symlinked root or
    directory, or one that leaves the checkout, raises ValueError."""
    source_root = Path(source_root).resolve()
    source = source_root / "vendor"
    if source.is_symlink():
        raise ValueError("Vendored dependencies must not use a symlinked root")
    if not source.is_dir():
        return []
    included = set()
    for name in filter(
        None,
        _read_git(source_root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", "vendor").split(
            "\0"
        ),
    ):
        path = Path(name)
        included.update((path, *path.parents))
    files = []
    for directory, dirs, names in os.walk(source):
        relative = Path(directory).relative_to(source_root)
        omitted = {name for name in dirs + names if relative / name not in included}
        omitted |= investigation_workspace.ignored_entries(source_root, directory, set(dirs + names) - omitted)
        dirs[:] = sorted(name for name in dirs if name not in omitted)
        files += [str(relative / name) for name in sorted(names) if name not in omitted]
    return files


def copy_vendored_dependencies(source_root, tree):
    """Make ignored vendored dependencies available without sharing writable source files."""
    if not source_root:
        return
    source_root = Path(source_root).resolve()
    target = Path(tree) / "vendor"
    if (source_root / "vendor").is_symlink() or target.is_symlink():
        raise ValueError("Vendored dependencies must not use a symlinked root")
    if target.exists():
        return  # Tracked dependencies already come from the selected Git base and overlay.
    for relative in vendored_files(source_root):
        destination = Path(tree) / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_root / relative, destination)


def link_dependencies(source_root, tree):
    """Expose ignored dependency directories (node_modules, venvs) to a scratch tree."""
    if not source_root:
        return
    roots = test_env.dependency_roots(source_root)
    for name in DEPENDENCY_DIRS:
        target = Path(tree) / name
        # Sharing a virtualenv is supported; other dependencies keep their
        # existing task-local lookup to avoid changing package-manager behavior.
        sources = roots if name in (".venv", "venv") else roots[:1]
        for root in sources:
            source = root / name
            if source.is_dir():
                if not target.exists() and not target.is_symlink():
                    view = dependency_dirs.view_in(tree, name=name)
                    dependency_dirs.expose(source.resolve(), target, view, live=roots, tree=tree)
                break
    package_scope.link_node_modules(tree, roots)  # a package inside the repository has its own


GENERATED_SOURCE_LIMIT = 1_000_000


def generated_sources(source_root):
    """Eligible ignored build inputs, shared by scratch copies, receipt identity and
    autocode_launch_inputs."""
    if not source_root:
        return []
    source_root = Path(source_root)
    ignored = _read_git(
        source_root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", check=False
    ).split("\0")
    tracked_dirs = {
        str(PurePosixPath(p).parent) for p in _read_git(source_root, "ls-files", "-z", check=False).split("\0") if p
    }
    selected = []
    for relative in ignored:
        path = PurePosixPath(relative)
        if (
            not relative
            or relative.endswith("/")
            or path.suffix not in CODE_SUFFIXES
            or str(path.parent) not in tracked_dirs
            or any(part in DEPENDENCY_DIRS for part in path.parts)
        ):
            continue
        source = source_root / relative
        if source.is_file() and not source.is_symlink() and source.stat().st_size <= GENERATED_SOURCE_LIMIT:
            selected.append(relative)
    return selected


def generated_source_record(source_root):
    """Byte identity of the ignored generated sources ``source_root`` holds right now.

    The optional record-based copy policy admits a file only while its bytes
    match. In-place launch-bound proofs use ``autocode_launch_inputs`` instead.
    """
    if not source_root:
        return {}
    root = Path(source_root)
    return {path: util.file_hash(root / path) for path in generated_sources(root)}


def classify_generated_sources(source_root, record=None, *, unrecorded=False):
    """Trusted copy paths, proof notes, and paths left out.

    ``record is None`` without ``unrecorded`` trusts every eligible file: a
    separate project checkout, or a direct call. A dict trusts only paths whose
    bytes still match. ``unrecorded`` trusts nothing, because a saved run has no
    start record (#529). The omitted list is None when the filter is off, so
    receipt identity stays as it was.
    """
    current = generated_source_record(source_root)
    if record is None and not unrecorded:
        return list(current), [], None
    saved = record if isinstance(record, dict) else {}
    trusted, added, changed = [], [], []
    for path, digest in current.items():
        if unrecorded or path not in saved:
            added.append(path)
        elif saved[path] == digest:
            trusted.append(path)
        else:
            changed.append(path)
    notes = []
    if added and unrecorded:
        notes.append(
            "Ignored generated sources were left out of the proof because this run has no record "
            "of them from when it started: " + ", ".join(added)
        )
    elif added:
        notes.append("Ignored generated sources added during the run were left out of the proof: " + ", ".join(added))
    if changed:
        notes.append(
            "Ignored generated sources changed during the run were left out of the proof: " + ", ".join(changed)
        )
    return trusted, notes, sorted(set(current) - set(trusted))


def _copied_generated(source_root, record, unrecorded, ignored_inputs):
    """The ignored generated sources make_tree copies into every proof tree."""
    if ignored_inputs is not None:
        return sorted(ignored_inputs.generated)
    return classify_generated_sources(source_root, record, unrecorded=unrecorded)[0]


def copy_generated_sources(source_root, tree, *, record=None, unrecorded=False):
    """Copy build-generated source files (git-ignored code next to tracked code,
    such as a setuptools-scm or hatch-vcs ``_version.py``) into a scratch tree.
    A fresh worktree lacks them, so the package would not import there. Base and
    candidate trees receive the same files, so the comparison stays fair.

    ``record`` and ``unrecorded`` limit that copy to sources the run already
    held; see ``classify_generated_sources``.
    """
    copied = []
    for relative in classify_generated_sources(source_root, record, unrecorded=unrecorded)[0]:
        source, target = Path(source_root) / relative, Path(tree) / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            copied.append(relative)
    return copied


def _clear(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def make_tree(
    repo,
    base,
    destination,
    overlay_root,
    changes,
    *,
    dependencies_from=None,
    patch=None,
    generated_record=None,
    generated_unrecorded=False,
    ignored_inputs=None,
):
    """A detached worktree of ``base`` with ``changes`` copied from ``overlay_root``.

    ``patch`` (a patch file) is applied to ``base`` before the changes are copied in: the
    base a review follow-up is proven against is the change the review judged.
    ``ignored_inputs`` (autocode_launch_inputs.Supply), when given, supplies the ignored
    vendored and generated files instead of copies from ``dependencies_from``.
    Otherwise ``generated_record`` and ``generated_unrecorded`` retain the optional
    generated-file filter used by direct callers."""
    destination = Path(destination)
    if destination.exists():
        remove_tree(repo, destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "--detach", str(destination), base)
    try:
        if patch:
            applied = subprocess.run(
                ["git", "-C", str(destination), "apply", str(patch)],
                capture_output=True,
                text=True,
                env=util.git_environment(),
            )
            if applied.returncode:
                raise ValueError(f"git apply {patch} failed: {(applied.stderr or applied.stdout).strip()[-300:]}")
        ordered = sorted(changes.items(), key=lambda item: item[1] != "deleted")  # deletions first
        for path, status in ordered:
            target = destination / path
            if status == "deleted":
                if target.is_symlink() or target.is_file():
                    target.unlink()
                continue
            source = Path(overlay_root) / path
            for parent in reversed(target.relative_to(destination).parents[:-1]):
                if (destination / parent).is_symlink() or (destination / parent).is_file():
                    (destination / parent).unlink()  # a file that became a directory
            target.parent.mkdir(parents=True, exist_ok=True)
            _clear(target)  # includes a directory that became a file
            if source.is_symlink():
                target.symlink_to(os.readlink(source))
            elif source.is_file():
                shutil.copy2(source, target)
        workspace_links.carry(repo, destination)
        link_dependencies(dependencies_from, destination)
        if ignored_inputs is None:
            copy_vendored_dependencies(dependencies_from, destination)
            copy_generated_sources(
                dependencies_from, destination, record=generated_record, unrecorded=generated_unrecorded
            )
        else:
            ignored_inputs.copy_into(destination)
    except BaseException:
        remove_tree(repo, destination)
        raise
    return destination


def patch_applies(repo, base, patch) -> str:
    """ "" when ``patch`` applies cleanly to ``base``, else why not. Uses a scratch index, no worktree."""
    with tempfile.TemporaryDirectory() as scratch:
        env = _scratch_env(repo, scratch, keep_objects=True)
        read = subprocess.run(["git", "-C", str(repo), "read-tree", base], capture_output=True, text=True, env=env)
        check = (
            read
            if read.returncode
            else subprocess.run(
                ["git", "-C", str(repo), "apply", "--check", "--cached", str(patch)],
                capture_output=True,
                text=True,
                env=env,
            )
        )
    return "" if check.returncode == 0 else (check.stderr or check.stdout).strip()[-300:] or "git apply --check failed"


def remove_tree(repo, destination):
    """Remove a scratch worktree, including read-only caches created by probes."""
    destination = Path(destination)
    if not destination.is_symlink():
        _git(repo, "worktree", "remove", "--force", str(destination), check=False)
    scratch_location.remove_dir(destination)
    _git(repo, "worktree", "prune", check=False)


# --- the base suite definition (#587) ----------------------------------------

# Compatibility names and the controller's patchable lookups stay here.
# Helpers' own globals belong to definition_scan.
_MANIFEST_BASENAMES = definition_scan._MANIFEST_BASENAMES
_RUNNER_CONFIG_BASENAMES = definition_scan._RUNNER_CONFIG_BASENAMES
DEFINITION_FILE_BASENAMES = definition_scan.DEFINITION_FILE_BASENAMES
_JS_MODULE_CALL = definition_scan._JS_MODULE_CALL
_JS_EXEC_CALL = definition_scan._JS_EXEC_CALL
_JS_READ_CALL = definition_scan._JS_READ_CALL
_SHELL_INTERPRETERS = definition_scan._SHELL_INTERPRETERS
_definition_file = definition_scan._definition_file
_CODE_TOKEN = definition_scan._CODE_TOKEN
_QUOTED = definition_scan._QUOTED
_TEMPLATE_CHUNK = definition_scan._TEMPLATE_CHUNK
_ESCAPE = definition_scan._ESCAPE
_js_scan = definition_scan._js_scan
_argument_span = definition_scan._argument_span
_import_sites = definition_scan._import_sites
_shell_script = definition_scan._shell_script
_first_argument_end = definition_scan._first_argument_end
_static_path = definition_scan._static_path
_specifier_between = definition_scan._specifier_between
_read_paths = definition_scan._read_paths
_exec_command_literals = definition_scan._exec_command_literals


@contextlib.contextmanager
def _effective_base(workspace, base, patch=None):
    """(entries, read, patched paths) for ``base`` with ``patch`` applied.

    This is the tree the baseline executed — the base revision with the review's
    base_patch, never the raw base alone — so a runner or selector the patch
    introduces is part of the definition closure. The index and object store live
    in a scratch directory that vanishes afterwards; ``read`` is valid only inside
    the context. Tracked files only, never node_modules or other ignored trees.
    """
    workspace = Path(workspace)
    with tempfile.TemporaryDirectory(prefix="autocode-base-definition-") as scratch:
        env = _scratch_env(workspace, scratch)
        if subprocess.run(
            ["git", "-C", str(workspace), "read-tree", str(base)], capture_output=True, env=env
        ).returncode:
            raise RuntimeError(f"git read-tree {base} failed")
        if (
            patch
            and subprocess.run(
                ["git", "-C", str(workspace), "apply", "--cached", str(patch)], capture_output=True, text=True, env=env
            ).returncode
        ):
            raise ValueError(f"git apply --cached {patch} failed")
        patched = set()
        if patch:
            patched = set(
                filter(
                    None,
                    _read_git(
                        workspace, "diff-index", "--cached", "--name-only", "-z", "--no-renames", base, env=env
                    ).split("\0"),
                )
            )
        entries = {}
        listing = subprocess.run(
            ["git", "-C", str(workspace), "ls-files", "-s", "-z"], capture_output=True, env=env
        ).stdout.decode("utf-8", "replace")
        for entry in listing.split("\0"):
            fields = entry.split("\t", 1)
            metadata = fields[0].split()  # <mode> <object> <stage>
            if len(fields) == 2 and len(metadata) == 3:
                entries[fields[1]] = (metadata[0], metadata[1])

        with definition_inputs.blob_reader(workspace, entries, env) as read:
            yield entries, read, patched


def _base_suite_definition(workspace, base, suite_command, *, base_patch=None, changes=None, junit=False, roles=None):
    """Retained inputs, boundary status and candidate manifest overlays for the suite: manifests, lockfiles,
    runner configs, every test path, and path literals reachable from suite scripts, tokens, shell scripts,
    exec/spawn/fork and fs reads. Product code imported by base tests is never pinned; any other or computed
    import leaves the boundary unestablished."""
    with _effective_base(workspace, base, base_patch) as (entries, read, patched):
        roles = roles or role_inventory.from_entries(workspace, entries, read, is_test_path)
        is_test = lambda path: roles.test_path(path) and roles.protected(path)
        if junit:
            return junit_proof.definition(workspace, suite_command, entries, read, patched, changes, is_test=is_test)
        return suite_boundary.analyze(
            workspace,
            entries,
            read,
            patched,
            suite_command,
            changes=changes,
            is_test=is_test,
            read_paths=_read_paths,
        )


# --- verification -----------------------------------------------------------


def run_suite(
    framework,
    command,
    tree,
    evidence_dir,
    label,
    *,
    timeout,
    native_execution=None,
    source_workspace=None,
    source_run_dir=None,
):
    if framework is not None and framework.name == "junit":
        if native_execution is not None:
            raise util.Paused("PAUSED_VISUAL_EVIDENCE", "Native JUnit report capture is not admitted")
        Path(evidence_dir).mkdir(parents=True, exist_ok=True)
        return junit_tests.run_suite(
            framework,
            command,
            tree,
            evidence_dir,
            label,
            timeout=timeout,
            execute=run_command,
            is_tracked=lambda path: bool(_read_git(tree, "--literal-pathspecs", "ls-files", "-z", "--", path)),
            source_workspace=source_workspace,
            source_run_dir=source_run_dir,
        )
    package, command = package_scope.split(framework, command)  # a package's suite runs from its directory
    root = Path(tree) / package if package else tree
    workspace = source_workspace if source_workspace is not None else tree
    scripts = native_execution is None  # a native check runs exactly the command it planned
    if scripts:
        command = external_venv.command_in_tree(
            command, tree, root=root, workspace=workspace, search_path=test_environment(root).get("PATH")
        )
    extension = reporters.extension(command, root if scripts else None, root) or (
        "vitest.json" if vitest_tests.command_words(command, root) else "junit.xml"
    )
    xml = Path(evidence_dir) / f"{label}.{extension}"
    if native_execution is not None:
        if type(native_execution) is not native_checks.NativeCheckExecution:
            raise util.Paused("PAUSED_VISUAL_EVIDENCE", "Original concrete native check owner required")
        xml = native_execution.result_path(tree, xml)
    xml.unlink(missing_ok=True)  # never parse a previous run's results
    source_plan = source_binding.plan(
        framework, command, tree, root, label, workspace=workspace, evidence_dir=evidence_dir
    )
    actual = _with_results(framework, command, xml, root, scripts=scripts)
    if native_execution is not None:
        planned = native_execution.instrument(framework.name if framework else None, command, xml, tree)
        if planned != actual:
            raise util.Paused("PAUSED_VISUAL_EVIDENCE", "Native suite instrumentation differs from the runner")
    if native_execution is None:  # a native check runs exactly the command it planned
        actual = node_tests.build_first(getattr(framework, "setup", None), command, actual)
    actual = package_scope.command(package, actual) if package else actual
    receipt = run_command(
        actual, tree, Path(evidence_dir) / f"{label}.log", timeout=timeout, native_execution=native_execution
    )
    receipt["execution_root"] = str(Path(tree).resolve())
    receipt["results"] = per_test_results(framework, receipt, xml, tree=root)
    receipt["results_expected"] = expects_results(framework, command, root, scripts=scripts)
    source_binding.attach_execution(
        receipt,
        framework,
        command,
        tree,
        root,
        evidence_dir,
        label,
        workspace=workspace,
        execute=run_command,
        timeout=timeout,
        classification=source_plan,
        native=native_execution is not None,
        run_dir=source_run_dir,
    )
    schedule.record_result_capture(receipt, xml, actual, retain=native_execution is None)
    test_results.retain_report(receipt, xml, extension, command=actual, retain_node=native_execution is None)
    if native_execution is not None:
        native_execution.retain_results(receipt)
    return receipt


def execution_identity(
    workspace,
    *,
    command=None,
    dependencies_from=None,
    full=True,
    source_paths=(),
    generated_record=None,
    generated_unrecorded=False,
    ignored_inputs=None,
):
    """Conservative observable source/runtime/environment identity for receipts.

    Full dependency bytes are included, not only manifests or changed paths.
    Unknown runtimes cannot reuse clean replay evidence. This does not attest a
    remote service, wall clock or provider sandbox; those remain fresh checks.
    ``ignored_inputs`` is make_tree's: what it supplies is bound in place of the
    generated sources and ``vendor`` tree of ``dependencies_from``.
    """
    workspace = Path(workspace)
    source_snapshot_value = source_snapshot.snapshot(workspace, paths=source_paths)
    source_symlinks = source_snapshot.unbound_symlinks(
        workspace, source_snapshot_value["files"], lambda: _read_git(workspace, "ls-files", "-z").split("\0")
    )
    source_metadata = source_snapshot.metadata(workspace, source_snapshot_value.get("files", {}))
    environment = {**test_environment(workspace), **test_env.bytecode_cache_environment()}
    # The command executes in the workspace, or the package ``cd PACKAGE && RUNNER``
    # enters: resolve its relative paths there, never in the controller cwd (#2982).
    package = package_scope.entered(command)
    command_root = workspace.resolve() / package[0] if package else workspace.resolve()
    inner_command = package[1] if package else command
    invocation = python_tests.parse(inner_command)
    if invocation and invocation.prefix:
        environment.update(word.split("=", 1) for word in invocation.prefix[1:])
    relative_pythonpath = [
        p
        for p in environment.get("PYTHONPATH", "").split(os.pathsep)
        if p and not Path(p).is_absolute() and not (command_root / p).resolve().is_relative_to(workspace.resolve())
    ]
    try:
        words = shlex.split(command or "")
    except ValueError:
        words = []
    python_command = bool(
        (invocation is not None or (words and re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(words[0]).name)))
        and not shell_syntax.outside_quotes(command, ";&|<>`$\n")
    )
    python = (
        invocation.python if invocation else words[0] if python_command else python_for(dependencies_from or workspace)
    )
    node_invocation = node_tests.parse(inner_command)
    runtime = node_invocation.node if node_invocation else python
    if os.path.dirname(runtime) and not Path(runtime).is_absolute():
        runtime = str(command_root / runtime)
    # Relative and empty PATH entries are rooted the same way; absolute runtimes are unchanged.
    search_path = os.pathsep.join(
        str(Path(entry) if Path(entry).is_absolute() else command_root / entry)
        for entry in environment.get("PATH", "").split(os.pathsep)
    )
    executable = shutil.which(runtime, path=search_path)
    venv_config = Path(executable).parent.parent / "pyvenv.cfg" if executable else None
    try:
        isolated_runtime = (
            venv_config is not None
            and venv_config.is_file()
            and not re.search(r"^\s*include-system-site-packages\s*=\s*true\s*$", venv_config.read_text(), re.I | re.M)
        )
    except (OSError, UnicodeError):
        isolated_runtime = False
    # An unrestricted global interpreter has mutable, unrelated packages and
    # potentially enormous inventories. Fresh checks remain valid; they are
    # deliberately not cross-invocation cache candidates. No partial hash is
    # advertised as a complete dependency identity.
    full = bool(full and python_command and isolated_runtime and not source_symlinks and not relative_pythonpath)
    # Identity collection must not import a candidate's sitecustomize from the
    # workspace. Explicit PYTHONPATH roots are hashed below, not executed here.
    paths = []
    if full:
        probe = subprocess.run(
            [executable, "-I", "-B", "-c", "import json,sys; print(json.dumps(sys.path))"],
            cwd=workspace,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if probe.returncode:
            raise ValueError("Verification runtime identity could not be collected")
        paths = json.loads(probe.stdout) + environment.get("PYTHONPATH", "").split(os.pathsep)
    paths = [(Path(p) if Path(p).is_absolute() else workspace / p).resolve() for p in paths if p]
    roots = test_env.external_roots(paths, workspace)
    editable_sources, unbound_editables = {}, []
    own_roots = {Path(r).resolve() for r in (workspace, *test_env.dependency_roots(dependencies_from or workspace))}
    controller_root = Path(__file__).resolve().parent.parent
    for site in set(paths):
        for metadata in site.glob("*.dist-info/direct_url.json"):
            try:
                direct = json.loads(metadata.read_text())
                if not direct.get("dir_info", {}).get("editable"):
                    continue
                url = urlparse(direct["url"])
                target = Path(unquote(url.path)).resolve()
                # Our own editable controller is bound in addition to installed
                # dependency bytes. Other editable checkouts are not isolated
                # fixtures and must execute fresh, never use an incomplete key.
                if (
                    url.scheme != "file"
                    or url.netloc not in ("", "localhost")
                    or target not in (*own_roots, controller_root)
                ):
                    unbound_editables.append(str(metadata))
                    continue
                if target not in own_roots:
                    # The install exposes only the package directory (pyproject maps autocode_cli to tools/). The
                    # rest of the checkout (tests, docs, run output) is not importable through it, and binding it
                    # let a file another process wrote there change the identity mid-proof (#665).
                    package = Path(__file__).resolve().parent.relative_to(target).as_posix()
                    if (target / ".git").exists():
                        # Scope Git's inventory before reading files: an unrelated test can create an
                        # empty nested repository or remove a fixture while a whole-checkout scan runs.
                        files = util.snapshot(target / package, unborn_ok=False)["files"]
                        editable_sources[str(target)] = util.digest(
                            {package + "/" + name: value for name, value in files.items()}
                        )
                    else:
                        editable_sources[str(target)] = schedule.tree_identity(
                            target / package,
                            excluded={
                                ".git",
                                ".autocode",
                                ".autocode-ui",
                                ".scenario-runs",
                                ".venv",
                                "venv",
                                "node_modules",
                                "__pycache__",
                                ".pytest_cache",
                                ".mypy_cache",
                                ".ruff_cache",
                                ".DS_Store",
                            },
                        )
            except Exception as error:
                if not schedule.optional_editable_unavailable(error):
                    raise
                unbound_editables.append(str(metadata))
    full = full and not unbound_editables
    dependency_roots = test_env.dependency_roots(dependencies_from or workspace) if full else []
    for name in DEPENDENCY_DIRS if full else ():
        candidates = dependency_roots if name in (".venv", "venv") else dependency_roots[:1]
        source = next((root / name for root in candidates if (root / name).exists()), None)
        if source:
            roots.add(source.resolve())
    if dependency_roots and (dependency_roots[0] / "vendor").exists() and ignored_inputs is None:
        roots.add((dependency_roots[0] / "vendor").resolve())
    roots = {root for root in roots if not any(parent in roots for parent in root.parents)}
    runtime_root = Path(__file__).parent
    runtime = {
        str(p.relative_to(runtime_root)): util.file_hash(p)
        for pattern in ("*.py", "*.json")
        for p in runtime_root.rglob(pattern)
        if not _ignored(str(p.relative_to(runtime_root))) and "node_modules" not in p.parts
    }
    runtime.update({"prompts/" + name: hashlib.sha256(data).hexdigest() for name, data in prompts.CONTENTS.items()})
    generated = {
        p: schedule.tree_identity(workspace / p)
        for p in _read_git(
            workspace, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"
        ).split("\0")
        if p
        and not p.endswith("/")
        and PurePosixPath(p).suffix in CODE_SUFFIXES
        and not _ignored(p)
        and not any(part in DEPENDENCY_DIRS for part in PurePosixPath(p).parts)
    }
    if ignored_inputs is None:
        trusted, _notes, omitted_generated = classify_generated_sources(
            dependencies_from or workspace, generated_record, unrecorded=generated_unrecorded
        )
        copied_inputs = {p: schedule.tree_identity(Path(dependencies_from or workspace) / p) for p in trusted}
    else:
        copied_inputs, omitted_generated = ignored_inputs.identity, None
    identity = {
        "joint_inputs": joint_inputs.inventory(workspace),
        "source_revision": source_snapshot_value["revision"],
        "source_metadata": util.digest(source_metadata),
        "unbound_source_symlinks": source_symlinks,
        "reuse_supported": python_command and full,
        "cache_binding_complete": full,
        "cache_policy": "isolated_python_full_contents" if full else "fresh_execution_only",
        "environment_hash": util.digest(environment),
        "runtime_sources": util.digest(runtime),
        "interpreter": schedule.tree_identity(executable) if executable else None,
        "shell": schedule.tree_identity(command_supervision.shell()),
        "dependencies": [schedule.tree_identity(p) for p in sorted(roots)] if full else None,
        "editable_sources": editable_sources,
        "unbound_editables": unbound_editables,
        "unbound_relative_pythonpath": relative_pythonpath,
        "generated_sources": generated,
        # make_tree receives these from the dependency checkout, which may
        # differ from the candidate. They also affect the base suite: keep
        # this binding when baseline_identity drops candidate source fields.
        "generated_dependency_sources": copied_inputs,
        "platform": [sys.platform, os.uname().release, os.uname().machine],
    }
    if omitted_generated is not None:
        # The optional filter changes receipt identity even when it omits no files.
        identity["omitted_generated_sources"] = omitted_generated
    return identity


# Candidate-tree fields: they change with every Builder edit and therefore must
# not key a cache of the base suite, which always runs on the base commit (#426).
_SOURCE_IDENTITY_KEYS = ("source_revision", "source_metadata", "generated_sources", "unbound_source_symlinks")


def runtime_binding(
    workspace,
    *,
    command=None,
    dependencies_from=None,
    generated_record=None,
    generated_unrecorded=False,
    ignored_inputs=None,
    framework=None,
    identity=None,
):
    """The one runtime/dependency binding of a base-suite run, never the candidate tree.

    Source revision, per-file metadata and generated sources are omitted; dependency trees,
    interpreter, environment and platform stay. Reuse needs a binding complete enough to notice a
    runtime change; an isolated virtualenv is not required, and Direct Node tests and a JUnit suite
    (``framework``) execute fresh. Both caches that decide whether a saved result may run again read
    this one answer: the base-suite cache (``baseline_identity``) and the proof-reuse gate (#4381).
    """
    if identity is None:  # not supplied: compute it for these same inputs
        identity = execution_identity(
            workspace,
            command=command,
            dependencies_from=dependencies_from,
            generated_record=generated_record,
            generated_unrecorded=generated_unrecorded,
            ignored_inputs=ignored_inputs,
        )
    environment = {**test_environment(workspace), **test_env.bytecode_cache_environment()}
    roots = test_env.dependency_roots(dependencies_from or workspace)
    dependencies = []
    for name in DEPENDENCY_DIRS:
        source = next((root / name for root in roots if (root / name).exists()), None)
        if source:
            dependencies.append(schedule.tree_identity(source.resolve()))
    if roots and (roots[0] / "vendor").exists() and ignored_inputs is None:
        dependencies.append(schedule.tree_identity((roots[0] / "vendor").resolve()))
    bound = {k: v for k, v in identity.items() if k not in _SOURCE_IDENTITY_KEYS}
    bound["dependencies"] = sorted(dependencies, key=lambda row: row["path"]) or identity.get("dependencies")
    bound["environment_hash"] = util.digest(environment)
    node_command = node_tests.parse(package_scope.within(command)) is not None  # a package's runs fresh too
    bound["cache_policy"] = "fresh_execution_only" if node_command else "baseline_runtime_identity"
    bound["cache_binding_complete"] = not (
        node_command or identity.get("unbound_editables") or identity.get("unbound_relative_pythonpath")
    )
    bound["reuse_supported"] = bool(
        bound["cache_binding_complete"]
        and (
            bound["dependencies"] is not None
            or not any((root / name).exists() for name in DEPENDENCY_DIRS for root in roots)
        )
    )
    if framework is not None and getattr(framework, "name", None) == "junit":
        bound["reuse_supported"] = False
        bound["cache_policy"] = "fresh_junit_runtime_execution"
    return bound


# The base-suite cache's name for the one rule: both it and the proof-reuse gate read this answer.
baseline_identity = runtime_binding


ScratchPatchError = scratch_preparation.ScratchPatchError


def prepare_scratch_tree(workspace, run_dir, **parameters):
    return scratch_preparation.prepare(
        workspace,
        run_dir,
        **parameters,
        make_tree=make_tree,
        changed_files=changed_files,
        remove_tree=remove_tree,
        git=_git,
    )


def scratch_run(
    workspace,
    run_dir,
    *,
    patch=None,
    tests=(),
    command=None,
    timeout=DEFAULT_TIMEOUT,
    files=None,
    links=None,
    source_paths=(),
    dependencies_from=None,
    generated_record=None,
    generated_unrecorded=False,
    ignored_inputs=None,
    native_execution=None,
    review_mutation=False,
    review_mutation_deadline=None,
    review_source=None,
    acceptance_preflight=False,
    python=None,
    expected_source_revision=None,
    protected_test_snapshot_links=False,
    protected_data_links=(),
    check_kind="command",
    source_run_dir=None,
) -> dict:
    """Execute in a copy of HEAD plus current changes and an optional reviewed patch.
    File/link overlays preserve cited inputs. Review mutation returns a typed
    observation; it never fabricates a receipt for an absent project command.
    ``python`` is the run's recorded interpreter (autocode_test_environment.recorded_python); without it
    the suite is detected with ``python_for``.
    """
    scratch_suites.validate_intent(
        check_kind,
        command=command,
        tests=tests,
        acceptance_preflight=acceptance_preflight,
        review_mutation=review_mutation,
    )
    scratch_preparation.validate_protected_policy(
        protected_test_snapshot_links, expected_source_revision, review_mutation, acceptance_preflight
    )
    workspace, run_dir = Path(workspace), Path(run_dir)
    link_guard = scratch_preparation.DependencyGuard()
    native_scope = None
    ownership_uncertain = False
    if native_execution is not None:
        review_inputs = (review_mutation, review_mutation_deadline, review_source)
        native_checks.validate_scratch_owner(
            native_execution, review_inputs, preparation.active, protected_test_snapshot_links, protected_data_links
        )
        native_scope = native_execution.copy(
            workspace,
            run_dir,
            command=command,
            patch=patch,
            tests=tests,
            files=files,
            links=links,
            source_paths=source_paths,
            dependencies_from=dependencies_from,
            generated_record=generated_record,
            generated_unrecorded=generated_unrecorded,
            ignored_inputs=ignored_inputs,
            expected_source_revision=expected_source_revision,
        )
        # All unsupported native inputs are checked before the ordinary Git,
        # dependency, patch or framework probing path can run.
        tree = native_scope.__enter__()
    else:
        parameters = preparation.scratch_parameters(
            patch, files, links, source_paths, dependencies_from, generated_record, generated_unrecorded, ignored_inputs
        )
        scratch_preparation.source_parameters(
            parameters, expected_source_revision, review_source, protected_test_snapshot_links, protected_data_links
        )
        if preparation.active():
            answer = preparation.execute(
                workspace,
                run_dir,
                parameters,
                tests=tests,
                command=command,
                timeout=timeout,
                review_mutation=review_mutation,
                review_mutation_deadline=review_mutation_deadline,
                acceptance_preflight=acceptance_preflight,
                python=python,
                check_kind=check_kind,
            )
            if review_mutation:
                review_mutations.validate(answer.get("review_mutation"), run_dir)
            return answer
        if review_mutation:
            if scratch_preparation.invalid_review_inputs(
                review_mutation, tests, command, files, links, expected_source_revision
            ):
                raise ValueError("Review mutation uses only the explicit patch and its selected tests")
            envelope = review_mutations.run_scratch(
                workspace,
                run_dir,
                patch=patch,
                deadline=review_mutation_deadline,
                prepare=lambda captured, before: prepare_scratch_tree(
                    workspace, run_dir, **{**parameters, "patch": captured}, _before_patch=before
                ),
                detect=lambda tree: detect_framework(tree, python=python or python_for(workspace)),
                execute=source_binding.runner(run_suite, workspace, run_dir=source_run_dir or run_dir),
                remove=remove_tree,
                is_test=is_test_path,
            )
            return {"review_mutation": envelope}
        try:
            parameters["_on_prepared"] = link_guard.capture
            tree = prepare_scratch_tree(workspace, run_dir, **parameters)
        except ScratchPatchError as error:
            return {"error": str(error), "results": None}
    review_snapshot = None
    try:
        review_snapshot = source_snapshot.snapshot(tree, paths=source_paths) if review_source else None
        review_locations = review_proof.source_locations(tree, review_source) if review_source else None
        suite = source_binding.runner(run_suite, workspace, run_dir=source_run_dir or run_dir)
        if command is None:
            python = python or python_for(workspace)
            framework = detect_framework(tree, python=python)
            if framework is None and all(str(test).endswith(".py") for test in tests):
                # A project with no suite of its own: standard unittest files still run.
                framework = Framework("unittest", f"{shlex.quote(python)} -m unittest discover -v", python=python)
            detect = lambda directory: detect_framework(directory, python=python)  # noqa: E731
            receipt = scratch_suites.run_tests(  # one suite per project the tests are in, where they load
                tree,
                framework,
                tests,
                detect,
                lambda found, command, label: suite(
                    found, command, tree, run_dir, label, timeout=timeout, native_execution=native_execution
                ),
                acceptance_preflight=acceptance_preflight,
            )
        else:
            receipt = check_in_tree(
                workspace,
                tree,
                run_dir,
                command,
                tests=tests,
                timeout=timeout,
                python=python,
                check_kind=check_kind,
                acceptance_preflight=acceptance_preflight,
                native_execution=native_execution,
                source_run_dir=source_run_dir or run_dir,
            )
        return {
            **receipt,
            "error": receipt.get("error") or "",
            **({"review_locations": review_locations} if review_source else {}),
        }
    except command_receipt.OwnershipUncertain:
        ownership_uncertain = True
        raise
    finally:
        if native_scope is not None:
            native_scope.__exit__(*sys.exc_info())
        elif not ownership_uncertain:
            try:
                changed_review_source = scratch_preparation.finished(tree, review_snapshot, source_paths, link_guard)
            finally:
                remove_tree(workspace, tree)
            if changed_review_source:
                raise ValueError("Review probes changed their source or delivered tests during execution")


def check_in_tree(
    workspace,
    tree,
    run_dir,
    command,
    *,
    timeout,
    tests=(),
    python=None,
    check_kind="command",
    acceptance_preflight=False,
    native_execution=None,
    source_run_dir=None,
) -> dict:
    """``command``'s receipt in the prepared copy ``tree``, run as every scratch check runs it: a recognized
    runner instrumented to name its tests. A base copy's run (autocode_base_command) is this same run, so
    its receipt names the tests the candidate's does and the two can be compared test by test."""
    workspace, run_dir = Path(workspace), Path(run_dir)
    suite = source_binding.runner(run_suite, workspace, run_dir=source_run_dir or run_dir)
    # A command naming the workspace's absolute path runs against the copy, never the workspace.
    command = external_venv.tree_command(command, workspace, tree)
    framework = command_framework(command) or package_scope.recognize(command, command_framework)
    if framework is None and check_kind in ("full_suite", "named_regression", "named_guard"):
        # The project's runner holds the check to per-test results only when, run this way, it
        # reports them. Maven, Gradle, make and the other runners that name no test are judged by
        # their exit code, as the regression proof judges them (autocode_runner_reports).
        detected = detect_framework(tree, python=python or python_for(workspace))
        if detected is not None and expects_results(detected, command, tree, scripts=native_execution is None):
            framework = detected
    framework = toolchain_suite.with_project_build(
        framework, lambda root: detect_framework(root, python=python or python_for(workspace)), tree
    )
    return scratch_suites.command_check(
        tree,
        tests,
        framework,
        command,
        lambda found, selected, label: suite(
            found, selected, tree, run_dir, label, timeout=timeout, native_execution=native_execution
        ),
        lambda selected: run_command(
            selected, tree, run_dir / "scratch-command.log", timeout=timeout, native_execution=native_execution
        ),
        expects_results,
        schedule.complete_results,
        check_kind=check_kind,
        acceptance_preflight=acceptance_preflight,
        native=native_execution is not None,
    )


def baseline(
    workspace,
    base,
    run_dir,
    *,
    framework,
    suite_command,
    timeout=DEFAULT_TIMEOUT,
    dependencies_from=None,
    base_patch=None,
    generated_record=None,
    generated_unrecorded=False,
    ignored_inputs=None,
    source_run_dir=None,
) -> dict:
    """Run the suite once on the pristine base revision, with ``base_patch`` applied (cached by the caller)."""
    evidence = Path(run_dir) / "baseline"
    tree = make_tree(
        workspace,
        base,
        scratch_location.scratch_root(run_dir) / "baseline",
        workspace,
        {},
        dependencies_from=dependencies_from,
        patch=base_patch,
        generated_record=generated_record,
        generated_unrecorded=generated_unrecorded,
        ignored_inputs=ignored_inputs,
    )
    try:
        receipt = source_binding.runner(run_suite, workspace, run_dir=source_run_dir or run_dir)(
            framework, suite_command, tree, evidence, "suite-on-base", timeout=timeout
        )
    finally:
        remove_tree(workspace, tree)
    return {"base": base, "command": suite_command, "receipt": receipt, "health": suite_health(receipt)}


def _run_suite_base_definition(
    framework,
    suite_command,
    workspace,
    base,
    changes,
    run_dir,
    checks,
    *,
    timeout,
    dependencies_from=None,
    base_patch=None,
    generated_record=None,
    generated_unrecorded=False,
    ignored_inputs=None,
    keep_tests=False,
    sourced=False,
    listing=(),
    source_run_dir=None,
):
    """Execute the base suite definition over the candidate's product code (#587).

    The tree is the effective base the baseline executed — ``base`` with ``base_patch``,
    through make_tree with the other proof trees' parameters — overlaid with only the
    candidate changes that are not suite-definition paths by rule: product code stays the
    candidate's, definition files stay the base's, a deleted definition file stays, and a
    candidate-added definition file never enters. Returns {"run", "boundary"}: the receipt
    when the definition ran, or why the boundary could not be established (never a PASS).
    ``keep_tests`` (#2966) keeps the candidate's tests too, and runs only when a retained runner input changed.
    ``sourced`` takes the files the base's shell tests source as product code (an exit-code repair's run).
    ``listing`` files were seen to list the change's tests (autocode_listed_tests): they stay the base's too.
    """
    # An exit-code repair of a Maven or Gradle suite is held to the build-system definition a JUnit proof
    # of the same command is: the generic scan below reads no build file.
    junit = framework is not None and (
        framework.name == "junit" or (sourced and framework.name in first_suite.BUILD_TOOL_RUNNERS)
    )
    try:
        found = _base_suite_definition(
            workspace,
            base,
            suite_command,
            base_patch=base_patch,
            changes=changes,
            junit=junit,
            roles=getattr(framework, "test_roles", None),
        )
    except util.Paused:
        raise
    except (OSError, RuntimeError, ValueError) as error:
        return {"run": None, "boundary": f"the effective base could not be read ({error})"}
    definition, patched, roles = found.paths, found.patched, getattr(framework, "test_roles", None)
    definition = (definition - found.sourced if sourced else definition) | set(listing)
    test = roles.is_test if roles else is_test_path
    reviewed = definition_inputs.reviewed_changes(workspace, changes, patched)

    def retained(path):  # held at the base, as tests are unless keep_tests
        family = junit and junit_first.family(suite_command)
        return path in definition or _definition_file(path) or (junit and junit_first.definition_file(path, family))

    if keep_tests and not any(retained(path) and not test(path) for path in reviewed):
        return {"run": None, "boundary": ""}
    if found.boundary:
        return {"run": None, "boundary": found.boundary}
    overlay = {
        path: status
        for path, status in reviewed.items()
        if (keep_tests and test(path)) or not (retained(path) or test(path))
    }
    try:
        definition_inputs.check_parents(overlay, definition)
        if not found.changed and not set(listing) & set(reviewed):
            return {"run": None, "boundary": ""}
        with definition_inputs.isolated_folder(workspace) as holder:
            tree = make_tree(
                workspace,
                base,
                holder / "base-definition",
                workspace,
                overlay,
                dependencies_from=dependencies_from,
                patch=base_patch,
                generated_record=generated_record,
                generated_unrecorded=generated_unrecorded,
                ignored_inputs=ignored_inputs,
            )
            try:
                staged_manifests = {}
                for path, text in found.manifests.items():
                    staged = holder / "manifests" / path
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    staged.write_text(text)
                    staged_manifests[path] = staged
                scratch_overlay.apply(tree, staged_manifests, None)
                receipt = source_binding.runner(run_suite, workspace, run_dir=source_run_dir)(
                    framework, suite_command, tree, run_dir, "suite-base-definition", timeout=timeout
                )
            finally:
                remove_tree(workspace, tree)
    except ValueError as error:
        return {"run": None, "boundary": str(error)}
    checks["suite_base_definition_on_candidate"] = receipt
    return {"run": receipt, "boundary": ""}


_Run = schedule.RunInputs


def _prove_regression(run: _Run, trees, test_changes, *, no_go_project, no_junit_project):
    """Regression proof with a targeted command: identical tests, base source versus candidate source.

    The proving tests run on the candidate and, where a base tree with the tests exists, on the base; they
    repeat for stability, run once under the project's coverage tool, and _judge_regression decides.
    """
    workspace, base, run_dir, framework, commands = run.workspace, run.base, run.run_dir, run.framework, run.commands
    changes, cases, timeout = run.changes, run.cases, run.timeout
    base_suite, new_behavior, preserve, fail = run.base_suite, run.new_behavior, run.preserve, run.fail
    unverified, notes, review_reasons, checks = run.unverified, run.notes, run.review_reasons, run.checks
    proof, reg_fw, on_base = run.proof, _reg_fw(framework, commands, package_scope.recognize), None
    suite = source_binding.runner(run_suite, workspace, run_dir=run.source_run_dir)
    on_candidate, took = base_bound.timed(
        lambda: suite(
            reg_fw, commands["regression"], trees["candidate"], run_dir, "regression-on-candidate", timeout=timeout
        )
    )
    checks["regression_on_candidate"] = on_candidate
    if reasons := source_binding.reasons({"candidate": on_candidate}):
        unverified.extend("Runner source resolution is not established — " + reason for reason in reasons)
        return
    first_go, first_go_proved = first_go_proof.qualify(run, trees, on_candidate, no_go_project, test_changes)
    if "base_with_tests" in trees and not first_go:
        if run.progress:
            run.progress(
                "Comparing regression tests against the original code",
                command=commands["regression"],
                output=run_dir,
                phase="baseline",
            )
        # A test that never finishes on the original code is stopped there, not waited for (autocode_base_bound).
        allowed = base_bound.limit(on_candidate, took, timeout)
        on_base = suite(
            reg_fw, commands["regression"], trees["base_with_tests"], run_dir, "regression-on-base", timeout=allowed
        )
        checks["regression_on_base"] = on_base
        if said := base_bound.stopped(on_base, took, allowed, timeout):
            unverified.append(said)
    if reasons := source_binding.reasons({"candidate": on_candidate, "base": on_base or {}}):
        unverified.extend("Runner source resolution is not established — " + reason for reason in reasons)
        return
    unstable, stability = proof_stability.repeat(
        reg_fw.name if reg_fw else None,
        commands["regression"],
        cases,
        on_candidate,
        on_base,
        proof_stability.runner(run, trees, reg_fw, run_suite, timeout),
        base_tree="base_with_tests" in trees,
        directory=getattr(reg_fw, "directory", None),
    )
    if unstable:
        fail.append(proof_stability.failure_text(unstable))
    proof["proof_stability"], proof["unstable"] = stability, unstable or None
    if run.progress:
        run.progress(
            "Measuring changed-line diff coverage",
            command=commands["regression"],
            output=Path(run_dir) / "diff-coverage",
            phase="diff_coverage",
        )
    proof["diff_coverage"] = diff_coverage.collect(
        reg_fw,
        commands["regression"],
        trees["candidate"],
        Path(run_dir) / "diff-coverage",
        lambda: product_diff(workspace, base, product_files(changes, roles=run.roles)),
        lambda command, log: run_command(command, trees["candidate"], log, timeout=timeout),
        workspace=workspace,
    )
    _judge_regression(
        proof_stability.without(on_candidate, unstable),
        proof_stability.without(on_base, unstable),
        fail,
        unverified,
        notes,
        proof,
        review_reasons,
        new_behavior=new_behavior,
        compiled_framework=framework.name if framework is not None else None,
        absent_first_suite=judgment.first_suite_absent(
            base_suite,
            base,
            commands["suite"],
            document_only=lambda: first_suite.pristine_document_only(run, _document_only_base),
        ),
        preserve_only=preserve,
        absent_first_go=first_go_proved,
        absent_junit_base=no_junit_project
        and junit_first.reported_absence(on_base or {}, junit_first.family(commands["suite"])),
        known_failures=lambda: _pre_existing(run, on_candidate),
        seam_names=lambda receipt: _seam_names(workspace, base, changes, receipt, roles=run.roles),
        changed_tests=changed_tests.changed_filter(run, _git, first_go=first_go_proved and on_candidate)
        if new_behavior
        else None,
        base_suite_passed=lambda: first_suite.passed_on(base_suite, base),
        reloaded=lambda: first_suite.reloads(run, trees, run_suite),
        covered_tests=first_go_proof.covered_filter(
            first_go_proved,
            run,
            trees,
            lambda command, log: run_command(command, trees["candidate"], log, timeout=timeout),
            lambda: product_diff(workspace, base, product_files(changes, roles=run.roles)),
        ),
        found=proof.setdefault("named_failures", []),
        unshown=run.unshown,
    )


def _preserve_suite(run: _Run, trees, *, no_go_project, no_junit_project) -> list[str]:
    """No regressions: the suite on the candidate, compared with the base; returns the ignored test files.

    The ignored test files make_tree copied into both trees are returned, since a guard cannot rest on them.
    """
    workspace, base, run_dir, framework, commands = run.workspace, run.base, run.run_dir, run.framework, run.commands
    changes, timeout, base_suite, base_patch = run.changes, run.timeout, run.base_suite, run.base_patch
    dependencies_from, test_root, guards = run.dependencies_from, run.test_root, run.guards
    generated_record, generated_unrecorded = run.generated_record, run.generated_unrecorded
    ignored_inputs, new_behavior, preserve = run.ignored_inputs, run.new_behavior, run.preserve
    existing_failures, fail, unverified, notes = run.existing_failures, run.fail, run.unverified, run.notes
    checks, proof, existing_guards = run.checks, run.proof, run.existing_guards
    suite = source_binding.runner(run_suite, workspace, run_dir=run.source_run_dir)
    on_candidate = first_suite.suite_on_candidate(run, trees, suite)
    comparable = base_suite if base_suite and base_suite.get("command") == commands["suite"] else None
    if source_reasons := source_binding.reasons(
        {"candidate": on_candidate, "base": (comparable or {}).get("receipt") or {}}
    ):
        unverified.extend("Runner source resolution is not established — " + reason for reason in source_reasons)
        return []
    first_suite.flip(run, on_candidate)
    if framework is not None and framework.name == "junit" and comparable:
        checks["suite_on_base"] = comparable["receipt"]
    # A positively identified document-only project (a root README.md,
    # plus .gitignore files and empty files when the ignored code is read
    # from a checkout the candidate does not edit, all regular and
    # non-executable, and no ignored code copied into the trees) may
    # introduce its first source and suite. Filename heuristics cannot
    # rule out old behavior: empty collection can hide a filtered
    # existing program, so any other base file or copied ignored code
    # still counts.
    allow_empty_base = bool(
        new_behavior
        and not preserve
        and comparable
        and comparable.get("base") == base
        and (framework is None or framework.name != "go" or no_go_project)
        and first_suite.pristine_document_only(run, _document_only_base)
    )
    # The pristine receipt can establish absence of a Go suite only when
    # the pinned base has no Go project. Inspect the command inside package scope.
    suite_go = _go_test(package_scope.split(framework, commands["suite"] or "")[1])
    allow_absent_go = bool(no_go_project and comparable and comparable.get("base") == base and suite_go)
    # The base's own suite definition, executed over the candidate's product code, decides
    # preservation for an exit-code-only script-driven suite (#587). The trigger is evidential:
    # passing base, completed exit-0 candidate suite, no per-test results, and no already-established
    # regression failure. The definition planner skips the extra run only when its retained inputs did
    # not change. Opaque commands need the proof regardless of their language; a custom Python command
    # can hide edited tests. Named results miss a child suite a test launches, so a typed suite runs its
    # candidate tests over the base's runner inputs (#2966).
    base_definition, untyped = None, on_candidate.get("results") is None
    exit_zero = (
        comparable is not None
        and not allow_empty_base
        and command_receipt.completed(on_candidate)
        and not on_candidate["timed_out"]
        and on_candidate["exit_code"] == 0
    )
    if (
        exit_zero
        and ((comparable or {}).get("health") == "passing" or run.existing_exit)  # or its own repair
        and not fail
        and (untyped or framework is None or framework.name != "junit")
    ):
        base_definition = _run_suite_base_definition(
            framework,
            commands["suite"],
            workspace,
            base,
            changes,
            run_dir,
            checks,
            timeout=timeout,
            dependencies_from=dependencies_from,
            base_patch=base_patch,
            generated_record=generated_record,
            generated_unrecorded=generated_unrecorded,
            ignored_inputs=ignored_inputs,
            keep_tests=not untyped,
            sourced=run.existing_exit,
            listing=run.test_side,
            source_run_dir=run.source_run_dir,
        )
    elif exit_zero and untyped and (comparable or {}).get("health") != "passing":
        # G1 (#652): a base suite that is not green cannot anchor preservation.
        # Its own definition fails, so a candidate that narrows the script to
        # hide a broken function shows exit 0 with nothing contradicted. A
        # passing exit-code-only candidate suite over a red base is missing
        # evidence, and missing evidence is UNVERIFIED, never PASS.
        unverified.append(
            "The base suite is not green, so the candidate's exit-code-only suite "
            "cannot prove the base definition still passes over the new code"
        )
    if base_definition and (reasons := source_binding.reasons({"base definition": (base_definition.get("run") or {})})):
        unverified.extend("Runner source resolution is not established — " + reason for reason in reasons)
        base_definition = None
    first_suite.exit_repair(run, base_definition, command_receipt.completed)
    empty_root = None
    if (
        test_root is not None
        and new_behavior
        and not preserve
        and not base_patch
        and run.suite_command is None
        and run.regression_command is None
        and framework is not None
        and comparable
        and comparable.get("base") == base
        and test_roots.empty_on_base(workspace, base, test_root)
    ):
        # Public Framework fields and detected:* labels are not provenance.
        canonical = detect_framework(workspace, python=framework.python, test_root=test_root, base=base)
        if (
            canonical is not None
            and canonical.test_root == test_root
            and (framework.name, framework.python, commands["suite"])
            == (canonical.name, canonical.python, canonical.suite)
        ):
            empty_root = test_root
    if test_root is not None and not (
        empty_root is not None
        and test_roots.first_suite((comparable or {}).get("receipt") or {}, on_candidate)
        and schedule.complete_results(on_candidate)
    ):
        receipt = (comparable or {}).get("receipt") or {}
        results, collector = receipt.get("results"), schedule.collection_kind(commands["suite"])
        typed = (
            schedule.complete_results(receipt)
            and bool((results or {}).get("passed"))
            and (not collector or schedule.complete_results(on_candidate))
        )
        # A known collector without parsed results is not an untyped
        # script merely because the supplied Framework mislabels it.
        untyped = (
            results is None and not receipt.get("results_expected") and not collector and receipt.get("exit_code") == 0
        )
        baseline_evidence = (
            comparable is not None
            and comparable.get("base") == base
            and command_receipt.completed(receipt)
            and receipt.get("timed_out") is False
            and (typed or untyped)
        )
        if not baseline_evidence:
            unverified.append(
                "The scoped suite has no comparable executed baseline evidence or canonical "
                "first-root authority; preservation of existing behavior is unproven"
            )
    if framework is not None and framework.name == "junit" and comparable and not no_junit_project:
        retained = _run_suite_base_definition(
            framework,
            commands["suite"],
            workspace,
            base,
            changes,
            run_dir,
            checks,
            timeout=timeout,
            dependencies_from=dependencies_from,
            base_patch=base_patch,
            generated_record=generated_record,
            generated_unrecorded=generated_unrecorded,
            ignored_inputs=ignored_inputs,
            source_run_dir=run.source_run_dir,
        )
        junit_proof.judge_definition(retained, comparable, fail, unverified, notes, judge=_judge_suite)
    _judge_suite(
        on_candidate,
        comparable,
        fail,
        unverified,
        notes,
        allow_empty_base=allow_empty_base,
        allow_absent_go=allow_absent_go,
        allow_absent_junit=no_junit_project and comparable is not None and comparable.get("base") == base,
        base_definition=base_definition if untyped else None,
        empty_root=empty_root,
        kept_tests=proof.get("pass_to_pass") or (),
        untested=bool(base) and _untested_base(workspace, base),
        repaired=first_suite.repaired_evidence(proof, existing_failures, comparable, checks, on_candidate, run),
        quarantined=suite_flakes.for_proof(run, trees, on_candidate, comparable, (make_tree, suite, remove_tree)),
        replaced=run.replaced,
        found=proof.setdefault("named_failures", []),
        proof=proof,
    )
    judgment.judge_retained_runner(None if untyped else base_definition, comparable, fail, unverified)
    # make_tree copies ignored test files into both trees, so a guard could rest on a test base never held.
    hidden = [
        path
        for path in _copied_generated(dependencies_from, generated_record, generated_unrecorded, ignored_inputs)
        if is_test_path(path)
    ]
    if hidden and existing_guards:
        unverified.append(
            "Ignored test files are copied into the proof trees, so the guards cannot "
            "be shown to rest on tests the base revision holds: " + ", ".join(hidden[:5])
        )
    with_tests = None
    if guards and "base_with_tests" in trees and not hidden and not no_go_project:
        # Without a targeted command the whole suite already ran there; tests that timed out there are in it too.
        with_tests = base_bound.ran_with_tests(checks, commands["regression"])
        if with_tests is None:
            label = "suite_on_base_with_tests" if commands["regression"] else "regression_on_base"
            with_tests = checks[label] = suite(
                framework,
                commands["suite"],
                trees["base_with_tests"],
                run_dir,
                "suite-on-base-with-tests",
                timeout=timeout,
            )
    first_suite.suite_guards(on_candidate, comparable, proof, unchanged=existing_guards, with_tests=with_tests)
    return hidden


_incomplete_receipts = schedule.incomplete_receipts


def _file_kind_reasons(stats) -> list[str]:
    """The kinds of changed file a reviewer should look at: binary files and files that are not code."""
    return [
        f"{kind} files changed: " + ", ".join(stats[key][:5])
        for kind, key in (("binary", "binary_files"), ("non-code", "non_code_files"))
        if stats[key]
    ]


def verify(
    workspace,
    base,
    run_dir,
    *,
    framework=None,
    suite_command=None,
    regression_command=None,
    reported=None,
    base_suite=None,
    timeout=DEFAULT_TIMEOUT,
    dependencies_from=None,
    independent_dependencies=None,
    allow_no_test=False,
    new_behavior=False,
    preserve_only=False,
    base_patch=None,
    source_paths=(),
    test_only_allowed=False,
    suite_repair=False,
    generated_record=None,
    generated_unrecorded=False,
    ignored_inputs=None,
    guards=(),
    test_root=None,
    cases=(),
    candidate_tree=None,
    package=None,
    package_exempt=(),
    withheld=(),
    roles=None,
    replaced=None,
    test_side=(),
    support_from=None,
    progress=None,
    note_unshown=False,
    source_run_dir=None,
) -> dict:
    """Verify the candidate in ``workspace`` against ``base``; see module docstring.

    ``cases`` are the due test cases (autocode_test_cases). Their proving tests run three times in
    all on the candidate, and a ``test:`` case's also on the original code; a test whose runs disagree
    is ``unstable`` and fails the proof (autocode_proof_stability). The same proving-test command
    runs once more under the project's own coverage tool, if it has one, to report the changed
    product hunks no proving test executed (autocode_diff_coverage); that never changes the verdict.
    A ``candidate_tree`` (where the candidate is built) is left for the caller's mutation check (#699).

    ``base_patch`` is a patch file applied to ``base`` wherever the proof runs "the original
    code": a follow-up that fixes a reviewed change is proven against that change, where the
    review's findings exist, not against the code before it.

    ``new_behavior`` is for a feature rather than a bug fix: a new test proves the change
    when it passes on the candidate and did not pass on base, which includes failing to
    import there because the code it tests does not exist yet. A bug fix's test must run
    and fail on base (an import error is not a reproduction).

    ``preserve_only`` is coverage of behavior the product already implements: the diff may
    be test files alone, and each new test must pass on the base and on the candidate. It
    may also change no test at all, when the tests the cases name already exist; the diff may
    then be empty (a validation-only re-check). The suite runs on the
    candidate (first_suite.suite_guards).

    ``guards`` are the exact test names the plan's guards give. A guard may name a test the
    project already had in a file the change leaves alone, which the targeted run never sees: the
    whole suite then also runs on the base with the change's test files (base_with_tests), so each
    test runs with the content the candidate has, and its tests that pass there and on the candidate
    are kept as ``suite_pass_to_pass``, with the candidate's failures as ``failed_on_candidate``
    (autocode_regression.check_cases decides which guard may use them).

    ``dependencies_from`` is the checkout make_tree copies dependencies and ignored code
    from. ``independent_dependencies=False`` says an earlier Builder of this run worked in
    it, so it may no longer show the ignored code the base had; None compares it with
    ``workspace`` (see _document_only_base, the only reader).

    ``test_only_allowed`` covers a contract whose criteria are all test criteria without
    saying whether product code must change (a coverage or characterization build): when
    the diff turns out to be test files alone, the proof runs in that same preserve mode
    instead of failing "a fix must change product code". A test that does not pass on the
    base then still blocks it, as a mis-tagged case or a failing regression.

    ``suite_repair`` (first_suite.exit_repair_suite): a repair that changes code alone, no test, may be
    shown by the exit-code-only suite failing on the base and passing on the candidate (exit_flip).

    ``ignored_inputs`` is make_tree's, for every scratch tree; its launch record also tells
    _document_only_base what ignored code an in-place checkout held at launch.

    ``test_root`` is caller-selected at launch; changes outside it, or outside a run's ``package``
    (autocode_package_scope), remain unverified. Only its independently canonical detected suite may
    establish a first suite. ``package_exempt``: paths outside it that are not the change (package_writes).
    ``withheld`` test files stay out of the change (autocode_pending_tests); the base run holds ``test_side``
    (autocode_listed_tests). ``support_from``: {"base_suite", "planned"} (autocode_test_support)."""
    workspace, run_dir = Path(workspace), Path(run_dir)
    test_root = test_roots.normalize(test_root) if test_root is not None else None
    run_dir.mkdir(parents=True, exist_ok=True)
    configured = node_tests.parse(suite_command)
    if configured and not (framework is not None and framework.name == "junit"):
        framework = Framework("node", suite_command, invocation=configured)
    go_suite = go_tests.parse(suite_command) if suite_command else None
    if go_suite and not go_suite.compile_only and (framework is None or framework.name == "go"):
        # Keep the explicit suite's env prefix in every derived command (#3091).
        framework = Framework("go", suite_command, invocation=go_suite, root=workspace)
    before = source_snapshot.snapshot(workspace, paths=source_paths)["revision"]
    changes = changed_files(workspace, base, source_paths=source_paths)
    changes = {path: changes[path] for path in changes if path not in withheld}
    if roles is None or not role_inventory.matches(roles, workspace, changes):
        roles = role_inventory.from_git(workspace, base, is_test_path, changes=changes)
    tests, sources, ambiguous = roles.partition(changes)
    runnable_tests, sources, support = changed_tests.proving(
        workspace, base, tests, sources, changes, test_side, is_code_path, ambiguous=ambiguous, **(support_from or {})
    )
    if framework is not None:
        framework = copy.copy(framework)
        framework.test_roles = roles
    preserve = preserve_only or (test_only_allowed and not sources)
    test_changes = {p: changes[p] for p in (*tests, *test_side) if p in changes}
    fail: list[Any] = []
    unverified: list[Any] = []
    if ambiguous:
        unverified.append(
            "Product/test ownership is ambiguous; no proof commands were started for: " + ", ".join(ambiguous)
        )
    settlement = roles.settlement_note(changes)
    notes: list[Any] = [settlement] if settlement else []
    review_reasons: list[Any] = []
    checks: dict[str, dict] = {}  # command receipts only
    proof: dict = {}
    commands = select_commands(
        framework,
        runnable_tests,
        suite_command=suite_command,
        regression_command=regression_command,
        reported=reported,
    )
    notes += commands["notes"]
    # Coverage the source already has: no test changed, so nothing can flip; the guards must hold.
    if ignored_inputs is None:
        _, gen_notes, proof["omitted_generated"] = classify_generated_sources(
            dependencies_from or workspace, generated_record, unrecorded=generated_unrecorded
        )
        notes += gen_notes
    existing_guards = preserve_only and not runnable_tests
    # A repair whose regression test the project already had (first_suite.existing_repair): the suite on
    # the candidate decides below whether the base's failing tests, or its failing exit code, pass now.
    existing_failures, existing_exit = (
        first_suite.existing_repair(
            base_suite, commands["suite"], suite_repair and all(map(is_code_path, changes)), tests
        )
        if not runnable_tests and (sources or support) and not preserve
        else ([], False)
    )
    if not changes and not preserve_only:
        fail.append("No change: the candidate is identical to the base revision")
    elif not (sources or support or preserve or ambiguous):
        fail.append("Only test files changed; a fix must change product code")
    proof["deleted_test_ids"], deletion_failures = python_tests.deleted_test_evidence(
        changes, tests, base_suite, replaced, lambda path: util.source_git(workspace, "show", f"{base}:{path}")
    )
    fail.extend(deletion_failures)
    removed = removed_python_tests(workspace, base, changes, roles=roles, replaced=replaced)
    if removed:
        fail.append("Existing tests were removed: " + ", ".join(removed[:20]))
    stray = test_roots.outside(test_root, changes) if test_root is not None else []
    if stray:
        unverified.append(
            f"Files outside the test root {test_root}/ changed, and no test there covers them: " + ", ".join(stray[:10])
        )
    if package is not None and (uncovered := package_scope.uncovered(package, changes, package_exempt)):
        unverified.append(uncovered)
    unverified += verify_result.builder_command_warnings(commands)

    run = _Run(
        workspace=workspace,
        base=base,
        run_dir=run_dir,
        framework=framework,
        commands=commands,
        changes=changes,
        runnable_tests=runnable_tests,
        cases=cases,
        timeout=timeout,
        base_suite=base_suite,
        base_patch=base_patch,
        dependencies_from=dependencies_from,
        generated_record=generated_record,
        generated_unrecorded=generated_unrecorded,
        ignored_inputs=ignored_inputs,
        new_behavior=new_behavior,
        preserve=preserve,
        fail=fail,
        unverified=unverified,
        notes=notes,
        review_reasons=review_reasons,
        checks=checks,
        proof=proof,
        independent_dependencies=independent_dependencies,
        allow_no_test=allow_no_test,
        test_root=test_root,
        suite_command=suite_command,
        regression_command=regression_command,
        guards=guards,
        existing_guards=existing_guards,
        existing_failures=existing_failures,
        existing_exit=existing_exit,
        roles=roles,
        replaced=replaced,
        test_side=test_side,
        progress=progress,
        note_unshown=note_unshown,
        source_run_dir=source_run_dir or run_dir,
    )
    if not runnable_tests and not (existing_guards or existing_failures or existing_exit) and not ambiguous:
        (unverified if allow_no_test else run.unshown).append(
            "No regression test was added or changed, so the bug is not shown to be reproduced"
        )
    trees, hidden = {}, []
    suite = source_binding.runner(run_suite, workspace, run_dir=run.source_run_dir)
    baseline_timed_out = bool(base_suite and (base_suite.get("receipt") or {}).get("timed_out") is True)
    # Retain the timeout receipt without spending command budget on an unprovable attempt.
    if baseline_timed_out:
        checks["suite_on_base"] = base_suite["receipt"]
        unverified.append("The original project suite timed out; candidate checks were not started")
    copied_gen = _copied_generated(dependencies_from, generated_record, generated_unrecorded, ignored_inputs)
    no_go_project = bool(
        test_root is None
        and new_behavior
        and not preserve
        and not base_patch
        and framework is not None
        and framework.name == "go"
        and first_suite.no_go_project(_read_git(workspace, "ls-tree", "-r", "-l", "-z", base), copied_gen)
    )
    try:
        if (
            not baseline_timed_out
            and not ambiguous
            and (changes or existing_guards)
            and (commands["regression"] or commands["suite"])
        ):
            trees["candidate"] = make_tree(
                workspace,
                base,
                candidate_tree or scratch_location.scratch_root(run_dir) / "candidate",
                workspace,
                changes,
                dependencies_from=dependencies_from,
                generated_record=generated_record,
                generated_unrecorded=generated_unrecorded,
                ignored_inputs=ignored_inputs,
            )
        if trees and runnable_tests and (sources or preserve):
            trees["base_with_tests"], proof["test_prerequisites"] = go_prerequisites.prepare_base(
                make_tree,
                workspace,
                base,
                run_dir,
                trees["candidate"],
                test_changes,
                changes,
                notes,
                run_command,
                dependencies_from=None if no_go_project else dependencies_from,
                patch=base_patch,
                generated_record=generated_record,
                generated_unrecorded=generated_unrecorded,
                ignored_inputs=ignored_inputs,
            )
        no_junit_project = bool(
            framework is not None
            and framework.name == "junit"
            and new_behavior
            and not preserve
            and not base_patch
            and junit_proof.no_project(
                commands["suite"], _read_git(workspace, "ls-tree", "-r", "-l", "-z", base), copied_gen
            )
        )
        # Regression proof: identical tests, base source versus candidate source.
        if trees and runnable_tests and commands["regression"]:
            _prove_regression(run, trees, test_changes, no_go_project=no_go_project, no_junit_project=no_junit_project)
        elif "base_with_tests" in trees and commands["suite"] and not no_go_project:
            # No targeted command: the whole suite proves the flip when base was green, if it holds the tests.
            if reason := unheld(framework, commands["suite"], runnable_tests):
                unverified.append(reason)
            elif base_suite is None or base_suite["health"] != "passing":
                unverified.append(
                    "No targeted regression command, and the base suite is not green, "
                    "so a fail-to-pass flip cannot be attributed to the new tests"
                )
            else:
                on_base = suite(
                    framework,
                    commands["suite"],
                    trees["base_with_tests"],
                    run_dir,
                    "suite-on-base-with-tests",
                    timeout=timeout,
                )
                checks["regression_on_base"] = on_base
                if reasons := source_binding.reasons({"base with tests": on_base}):
                    unverified.extend("Runner source resolution is not established — " + reason for reason in reasons)
                else:
                    review_reasons.append("the regression proof rests on the whole suite's exit code")
                    if on_base["exit_code"] == 0 and not preserve:
                        run.unshown.append(judgment.PASSES_ON_BASE)
        elif runnable_tests and sources and not baseline_timed_out and not ambiguous:
            unverified.append("No command to run the regression tests; pass --regression-command")

        # No regressions: the suite on the candidate, compared with base.
        if "candidate" in trees and (sources or support or preserve) and commands["suite"]:
            hidden = _preserve_suite(run, trees, no_go_project=no_go_project, no_junit_project=no_junit_project)
        elif (sources or support or preserve) and not baseline_timed_out and not ambiguous:
            unverified.append(
                "No project test command was found; existing behavior was not checked (pass --test-command)"
            )
    finally:
        for tree in [tree for name, tree in trees.items() if not (candidate_tree and name == "candidate")]:
            remove_tree(workspace, tree)
    after = source_snapshot.snapshot(workspace, paths=source_paths)["revision"]
    if after != before:
        unverified.append("The candidate changed while it was being verified; verify again")
    unverified += _incomplete_receipts(checks)
    stats = diff_stats(workspace, base, changes, roles=roles, allow_ambiguous=bool(ambiguous))
    review_reasons += _file_kind_reasons(stats)
    verdict, run.fail = verify_result.classified(fail, unverified)
    return verify_result.assemble(
        run,
        verdict=verdict,
        source_revision=before,
        test_files=tests,
        source_files=sources,
        stats=stats,
        ignored_test_files=hidden,
    )


product_files = test_results.product_files


def product_diff(workspace, base, files) -> str:
    """diff_coverage.product_diff of the staged tree changed_files compares (an untracked file is no deletion)."""
    with _staged(workspace, base) as (env, _):
        return diff_coverage.product_diff(workspace, base, files, env=env)


_judge_regression = judgment.judge_regression  # moved to autocode_verify_judgment (#2753)


def _seam_names(workspace, base, changes, receipt, *, roles=None):
    """Names the unfixed run reports missing that the candidate's source change adds and its tests use."""
    added, test_words = set(), set()
    for path, status in changes.items():
        file = Path(workspace) / path
        if status == "deleted" or not is_code_path(path) or not file.is_file() or file.is_symlink():
            continue
        after = _read(file)
        if roles.is_test(path) if roles else is_test_path(path):
            test_words |= proof_seam.words(after)
        else:
            before = "" if status == "added" else _read_git(workspace, "show", f"{base}:{path}", check=False)
            src_added, inline_words = changed_tests.seam_words(path, before, after, proof_seam)
            added, test_words = added | src_added, test_words | inline_words
    return proof_seam.used(_read(receipt.get("output") or ""), added, test_words)


def _pre_existing(run: _Run, on_candidate):
    """Authenticated failures of existing tests on the pristine base, by test id (#4518)."""
    suite_failed = judgment.pristine_base_failures(run.base_suite, run.base)
    cand_failed = set(((on_candidate.get("results") or {}).get("failed")) or ())
    if cand_failed and cand_failed <= judgment.python_test_aliases(suite_failed):
        return suite_failed
    framework = run.framework
    if not framework or not framework.per_test or run.commands["regression_source"] == "builder":
        return suite_failed or None
    existing = judgment.existing_regression_targets(
        run.changes,
        run.runnable_tests,
        run.commands["regression"],
        lambda path: bool(_read_git(run.workspace, "cat-file", "-t", f"{run.base}:{path}", check=False)),
    )
    command = framework.targeted(existing)
    if not command:
        return suite_failed
    tree = make_tree(
        run.workspace,
        run.base,
        scratch_location.scratch_root(run.run_dir) / "base",
        run.workspace,
        {},
        dependencies_from=run.dependencies_from,
        patch=run.base_patch,
        generated_record=run.generated_record,
        generated_unrecorded=run.generated_unrecorded,
        ignored_inputs=run.ignored_inputs,
    )
    try:
        receipt = source_binding.runner(run_suite, run.workspace, run_dir=run.source_run_dir)(
            framework, command, tree, run.run_dir, "regression-files-on-base", timeout=run.timeout
        )
    finally:
        remove_tree(run.workspace, tree)
    run.checks["regression_files_on_base"] = receipt
    if command_receipt.completed(receipt) and receipt.get("results"):
        return suite_failed | set(receipt["results"]["failed"])
    return suite_failed or None


_judge_suite = judgment.judge_suite  # moved to autocode_verify_judgment (#2753)


feedback = verify_result.feedback  # moved to autocode_verify_result
