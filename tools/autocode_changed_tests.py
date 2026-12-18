"""Which named tests a change itself adds or edits, for runners whose original code cannot build with them.

A feature's new test usually calls something the original code lacks. In Go and Rust the whole test
package then fails to build there, so no test ran on the original code and every passing test looks
new (#2505). Only a test the change adds or edits can show the new behavior; the judgment keeps an
unchanged one that passed in the original suite (autocode_verify_judgment.judge_regression).
"""

from __future__ import annotations

import re
from pathlib import Path

try:
    from . import autocode_cargo_tests as cargo_tests
    from . import autocode_go_tests as go_tests
    from . import autocode_package_scope as package_scope
    from . import autocode_rust_inline_tests as rust_inline_tests
    from . import autocode_test_parts as test_parts
    from . import autocode_test_support as test_support
except ImportError:
    import autocode_cargo_tests as cargo_tests
    import autocode_go_tests as go_tests
    import autocode_package_scope as package_scope
    import autocode_rust_inline_tests as rust_inline_tests
    import autocode_test_parts as test_parts
    import autocode_test_support as test_support


def inline_tests(workspace, base, tests, sources, changes) -> tuple[list[str], list[str]]:
    """The changed test files and the code files whose tests written inside them changed (a doctest, a
    Rust doc example or ``#[cfg(test)]`` module; autocode_test_parts), with the product files."""
    return test_parts.partition(workspace, base, tests, sources, changes)


def proving(
    workspace, base, tests, sources, changes, test_side, is_code, *, ambiguous=(), base_suite=None, planned=False
) -> tuple[list[str], list[str], list[str]]:
    """(the changed test files that must fail first, the product files, the changed test support):
    ``inline_tests``, and where no rule names a changed test, the code files of ``test_side`` that were seen
    to be tests (autocode_plan_command_roles.find_tests). Those stay product files too, as a Rust file with
    inline tests does: their changed lines are still checked as code. Test support (a fixture, a helper,
    test data: autocode_test_support.support, where the approved plan changes test files only, ``planned``)
    is no test of the change: the project's own tests, unchanged, show its repair."""
    runnable, sources = inline_tests(workspace, base, tests, sources, changes)
    seen = [path for path in test_side if is_code(path) and changes.get(path, "deleted") != "deleted"]
    held = test_support.support(tests, sources, ambiguous, changes, base_suite, planned)
    return [path for path in runnable or seen if path not in held], sources, held


def inline_tests_kept(workspace, base, changes) -> bool:
    """Whether every changed Rust file keeps the tests written beside its code, unchanged. Removing a test
    module is no edit of a test file, and on code that did not build none of its tests ran to be missed.
    A module the change adds is the change's own test, as a new test file is."""
    return rust_inline_tests.kept(workspace, base, changes)


def seam_words(path: str, before: str, after: str, proof_seam) -> tuple[set[str], set[str]]:
    """Product identifiers added by ``path`` plus inline test identifiers for seam detection."""
    if path.endswith(".rs") and rust_inline_tests.test_modules(after.encode()):
        before_prod = (
            rust_inline_tests.product_bytes(before.encode()).decode("utf-8", errors="replace") if before else ""
        )
        after_prod = rust_inline_tests.product_bytes(after.encode()).decode("utf-8", errors="replace")
        test_text = rust_inline_tests.inline_test_text(after.encode())
        return proof_seam.added_names(path, before_prod, after_prod), proof_seam.words(test_text)
    return proof_seam.added_names(path, before, after), set()


def ruby_imports(run, receipt, read) -> dict[str, str]:
    """Map each uncollected Ruby test file to the added source its own require_relative could not load."""
    if not receipt.get("execution_root") or not receipt.get("output"):
        return {}
    root = Path(receipt["execution_root"])
    output = read(receipt["output"])
    package = package_scope.entered(receipt.get("command"))
    cwd = root / package[0] if package else root
    # RSpec prints the first frame after the LoadError. Ruby itself prints it on the same line.
    frame = r"(.+?\.rb):\d+:in [`'](?:Kernel#)?require_relative'"
    missing = r"cannot load such file -- (/[^\n]+)"
    errors = re.findall(r"^LoadError:\n +" + missing + r"\n# " + frame, output, re.M)
    errors.extend(
        (file, caller) for caller, file in re.findall("^" + frame + ": " + missing + r" \(LoadError\)$", output, re.M)
    )
    found = {}
    for file, caller in errors:
        source = Path(file if file.endswith(".rb") else file + ".rb")
        test = cwd / caller
        if not source.is_relative_to(root) or not test.is_relative_to(cwd):
            continue
        path, name = source.relative_to(root).as_posix(), test.relative_to(cwd).as_posix()
        if (
            name + "::[collection]" in receipt["results"]["collection_errors"]
            and test.relative_to(root).as_posix() in run.runnable_tests
            and run.changes.get(path) == "added"
            and run.roles.is_product(path)
            and not (run.workspace / path).is_symlink()
        ):
            found[name] = path
    return found


def changed_filter(run, git, *, first_go=None):
    """Whether a test id names a test the proof run's change adds or edits, or None to keep every test.

    ``run`` gives the proof's ``framework``, ``workspace``, ``base``, ``changes`` (path -> status) and
    ``runnable_tests`` (its changed test files); ``git(workspace, *args, check=False)`` returns Git's output.
    """
    name = run.framework.name if run.framework is not None else None

    def base_text(path):
        return git(run.workspace, "show", f"{run.base}:{path}", check=False)

    if name == "go":
        return go_tests.changed_filter(
            run.workspace, run.changes, base_text, execution_root=(first_go or {}).get("execution_root")
        )
    if name == "cargo":
        tests = {path: run.changes[path] for path in run.runnable_tests}
        return cargo_tests.changed_filter(run.workspace, tests, base_text)
    return None
