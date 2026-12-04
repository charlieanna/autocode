"""The runners whose own machine-readable reporter the proof adds to a command: node:test, RSpec and Jest.

Each reporter writes per-test results to a file in the proof's evidence, named with its extension, and
``results`` reads that file back. Cargo needs no reporter: the test harness names every test in the
command's own output, which ``reader`` reads from the run's receipt (autocode_cargo_tests). Kept here,
below autocode_verify, so a runner is added in one place.

Jest's report names each test file by its full path, and an ``npm test`` is Jest only by the package's
script, so its functions also take ``root``, the directory the command runs in. Its command is kept as
written with two options added, so ``root`` is given whether or not ``tree`` is.
"""

from __future__ import annotations

from pathlib import Path

try:
    from . import autocode_cargo_build_evidence as cargo_build
    from . import autocode_cargo_tests as cargo_tests
    from . import autocode_command_receipt as command_receipt
    from . import autocode_jest_tests as jest_tests
    from . import autocode_minitest_tests as minitest_tests
    from . import autocode_mocha_tests as mocha_tests
    from . import autocode_node_tests as node_tests
    from . import autocode_npm_scripts as npm_scripts
    from . import autocode_package_scope as package_scope
    from . import autocode_rspec_tests as rspec_tests
    from . import autocode_runner_reports as runner_reports
    from . import autocode_vitest_tests as vitest_tests
except ImportError:
    import autocode_cargo_build_evidence as cargo_build
    import autocode_cargo_tests as cargo_tests
    import autocode_command_receipt as command_receipt
    import autocode_jest_tests as jest_tests
    import autocode_minitest_tests as minitest_tests
    import autocode_mocha_tests as mocha_tests
    import autocode_node_tests as node_tests
    import autocode_npm_scripts as npm_scripts
    import autocode_package_scope as package_scope
    import autocode_rspec_tests as rspec_tests
    import autocode_runner_reports as runner_reports
    import autocode_vitest_tests as vitest_tests

NODE = "node.jsonl"
JEST = "jest.json"
MOCHA = "mocha.json"
VITEST = "vitest.json"
REPORTERS = ((NODE, node_tests), ("rspec.json", rspec_tests))
# Build tools that print no line naming a test but write JUnit XML that does (autocode_runner_reports): their
# suite runs every test of the project, and the reports it writes say which ran and how each ended (#4364).
JUNIT_RUNNERS = frozenset({"maven", "gradle", "phpunit"})
_CHAIN_RUNNERS = ((JEST, jest_tests), (VITEST, vitest_tests), (MOCHA, mocha_tests), (NODE, node_tests))


def _chain_step_words(runner, step, tree):
    if runner is mocha_tests:
        return runner.command_words(step, tree, from_script=True)
    return runner.command_words(step, tree)


def _instrument_chain_step(runner, step, result_path, tree) -> str:
    if runner is mocha_tests:
        return runner.instrument(step, result_path, tree, from_script=True)
    return runner.instrument(step, result_path, tree)


def _npm_chain(command, tree):
    """When ``command`` is a composite ``&&`` ``npm test`` with one supported JS runner step, return it."""
    steps = npm_scripts.safe_root_script(command, tree)
    if not steps:
        return None
    matches = []
    for idx, step in enumerate(steps):
        for ext, runner in _CHAIN_RUNNERS:
            if _chain_step_words(runner, step, tree):
                matches.append((ext, steps, idx, runner))
    if len(matches) != 1:
        return None
    _, _, idx, runner = matches[0]
    script_info = npm_scripts.test_script(command, tree)
    scripts = script_info[0] if script_info else None
    if runner is node_tests and not all(
        npm_scripts.is_static_check_step(other, scripts, allow_typecheck_project=i > idx)
        for i, other in enumerate(steps)
        if i != idx
    ):
        # Arbitrary post-steps on node:test (e.g. `node --test && node -e 0`) may run unnamed checks,
        # so they remain opaque; `BUILD && node --test` is already owned by `node_tests.npm_test`.
        return None
    return matches[0]


def extension(command, tree=None, root=None) -> str | None:
    """The result file extension of the reporter ``command`` runs with, or None for another command."""
    found = next((found for found, runner in REPORTERS if runner.command_words(command)), None)
    if found or (tree is not None and node_tests.npm_test(command, tree)):
        return found or NODE
    if jest_tests.command_words(command, root):
        return JEST
    if mocha_tests.command_words(command, root):
        return MOCHA
    if tree is not None and (chain := _npm_chain(command, tree)):
        return chain[0]
    return None


def reports(command, tree=None, root=None) -> bool:
    """True when ``command`` must yield per-test results: a reporter's file, Cargo, or Minitest."""
    return (
        extension(command, tree, root) is not None
        or cargo_tests.command_words(command) is not None
        or minitest_tests.command_words(command) is not None
    )


def suite_reports(framework, workspace=None) -> bool:
    """Whether ``framework``'s suite actually yields per-test results in ``workspace`` (not an opaque script)."""
    if framework is None:
        return False
    inner = getattr(framework, "inner", framework)
    if inner.name in JUNIT_RUNNERS:
        return True
    if not framework.per_test:
        return False
    package = getattr(framework, "directory", None)
    root = Path(workspace) / package if workspace and package else workspace
    if root is None or inner.name not in ("jest", "vitest", "mocha", "node"):
        return True
    if npm_scripts.test_script(inner.suite, root) is None:
        return True
    return reports(inner.suite, root, root) or bool(vitest_tests.command_words(inner.suite, root))


def instrument(command, result_path, tree=None, root=None) -> str | None:
    """``command`` writing its reporter's results to ``result_path``, or None for another command."""
    runner = next((runner for _, runner in REPORTERS if runner.command_words(command)), None)
    if runner:
        return runner.instrument(command, result_path)
    if tree is not None and (actual := node_tests.instrument_npm(command, result_path, tree)):
        return actual
    if jest_tests.command_words(command, root):
        return jest_tests.instrument(command, result_path, root)
    if mocha_tests.command_words(command, root):
        return mocha_tests.instrument(command, result_path, root)
    if tree is not None and (chain := _npm_chain(command, tree)):
        _, steps, idx, chain_runner = chain
        updated = [*steps[:idx], _instrument_chain_step(chain_runner, steps[idx], result_path, tree), *steps[idx + 1 :]]
        return npm_scripts.npm_exec_call(updated)
    if cargo_tests.command_words(command):
        return cargo_tests.instrument(command, targets=tree is not None)
    if minitest_tests.command_words(command):
        return minitest_tests.instrument(command, result_path)
    if (where := root if root is not None else tree) is not None and runner_reports.runner(command) in JUNIT_RUNNERS:
        # Maven, Gradle and PHPUnit name each test only in the JUnit XML they write (#4364).
        return runner_reports.prepare(command, where, result_path)
    return None


def reader(result_path, receipt=None, root=None):
    """The function that reads ``result_path``'s per-test results, or None when no reporter wrote it."""
    if str(result_path).endswith("." + JEST):
        return lambda path: jest_tests.results(path, root)
    if str(result_path).endswith("." + MOCHA):
        return lambda path: mocha_tests.results(path, root, (receipt or {}).get("output"))
    if str(result_path).endswith("." + VITEST):
        return lambda path: vitest_tests.results(path, root)
    found = next((runner.results for found, runner in REPORTERS if str(result_path).endswith("." + found)), None)
    if found:
        return found
    within = package_scope.within((receipt or {}).get("command") or "")
    if words := cargo_tests.command_words(within, include_owned=True):
        return lambda path: _cargo_results(
            receipt, root, Path(path).parent, structured="--message-format=json" in words
        )
    if minitest_tests.command_words(within):
        return lambda _path: _minitest_results(receipt.get("output"), root)
    if root is not None and runner_reports.runner(within) in JUNIT_RUNNERS:
        return lambda path: runner_reports.results(within, root, path)
    return None


def _cargo_results(receipt, cwd, evidence, *, structured):
    output = receipt.get("output")
    if not structured:
        return (
            cargo_tests.results(Path(output).read_text(errors="replace")) if output and Path(output).is_file() else None
        )
    if (
        cwd is None
        or receipt.get("output_truncated")
        or not all(name in receipt for name in command_receipt.OWNERSHIP_FIELDS)
        or not command_receipt.completed(receipt, root=evidence)
    ):
        return None
    try:
        capture = command_receipt.pinned_bytes(output, receipt.get("output_sha256"), evidence, limit=64 * 1024 * 1024)
    except (OSError, ValueError):
        return None
    text = capture.decode(errors="replace")
    return cargo_tests.results(text, build=cargo_build.emitted(text, cwd))


def _minitest_results(output, root):
    return (
        minitest_tests.results(Path(output).read_text(errors="replace"), root)
        if output and Path(output).is_file()
        else None
    )
