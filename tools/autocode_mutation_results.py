"""Selected-test mutation outcomes, including an explicit stop after failure."""

try:
    from . import autocode_go_tests as go_tests
    from . import autocode_named_reporters as named_reporters
    from . import autocode_package_scope as package_scope
    from . import autocode_python_tests as python_tests
    from . import autocode_runner_reports as runner_reports
    from . import autocode_verification_schedule as schedule
except ImportError:
    import autocode_go_tests as go_tests
    import autocode_named_reporters as named_reporters
    import autocode_package_scope as package_scope
    import autocode_python_tests as python_tests
    import autocode_runner_reports as runner_reports
    import autocode_verification_schedule as schedule

STOP_POLICY = "stop_after_selected_failure_v1"
# A mutant run again on a changed candidate with only the tests that killed it on the prior candidate
# (#4217). It is a selection rule like the affected-test ones: a kill it observes is a kill on this
# candidate by a subset of the selected tests, and a pass sends the mutant to its whole site selection.
PRIOR_KILL_RULE = "prior_kill"


def stop_command(command):
    """Keep collection and selectors, adding the runner's early-stop option first."""
    invocation = python_tests.parse(command, include_owned=True)
    arguments = list(invocation.arguments)
    if "--" in arguments:
        return command  # Do not reinterpret a positional argument as a runner option.
    if invocation.kind == "unittest":
        index = 1 if arguments[:1] == ["discover"] else 0
        arguments.insert(index, "-f")
    else:
        arguments = ["-x", *arguments, "--maxfail=1"]  # Override an earlier maxfail setting.
    return invocation.render(arguments=arguments)


def stops_after_failure(command):
    # A package's run enters its directory first (``cd PACKAGE && RUNNER``, autocode_package_scope.command):
    # the runner inside is the one that stops. Read as the whole command, it was no runner at all, so every
    # mutant a package's test caught counted as not run and each changed line there was left without evidence.
    if runner_reports.runner(package_scope.within(command)) in runner_reports.STOPS_AFTER_FAILURE:
        return True
    invocation = python_tests.parse(package_scope.within(command), include_owned=True)
    if invocation is None:
        return False
    arguments = list(invocation.arguments)
    if "--" in arguments:
        return False
    if invocation.kind == "unittest":
        if arguments[:1] == ["discover"]:
            arguments = arguments[1:]
        return arguments[:1] == ["-f"]
    # The runner appends its owned JUnit capture after the execution options.
    if arguments and arguments[-1].startswith("--junitxml="):
        arguments.pop()
    return invocation.kind == "pytest" and arguments[:1] == ["-x"] and arguments[-1:] == ["--maxfail=1"]


def selected(receipt, tests):
    """The receipt as if only ``tests`` had run, for a runner that selects tests by a name pattern (#3817).

    ``go test -run`` also runs a selected subtest's parent and matches across packages, and an unanchored
    ``--test-name-pattern`` can match a test beside the selected one. Those results are dropped, so
    ``outcome`` judges exactly the selected tests. A test beside them that failed while every selected
    test passed leaves the receipt as it was: its failure, not theirs, set the exit code, so the run
    proves nothing either way. Uncollected and collection-error entries are left as they were.
    """
    results = (receipt or {}).get("results")
    if (
        not isinstance(results, dict)
        or not all(isinstance(results.get(key), list) for key in ("passed", "failed"))
        or not schedule.complete_results(receipt)
    ):
        return receipt
    chosen = set(tests)
    if set(results["failed"]) - chosen and not set(results["failed"]) & chosen:
        return receipt
    kept = {
        key: [test for test in results[key] if test in chosen]
        for key in ("passed", "failed", "skipped")
        if isinstance(results.get(key), list)
    }
    total = sum(len(group) for group in kept.values())
    filtered = {**results, **kept, "total": total}
    crashed_packages = results.get("crashed_packages")
    if isinstance(crashed_packages, list):
        filtered["crashed_packages"] = [
            pkg
            for pkg in crashed_packages
            if isinstance(pkg, str) and any(test.startswith(f"{pkg}::") for test in kept["failed"])
        ]
        # A name selected in a different package may launch an extra test here.
        # Its goroutines can outlive it, so keep the conflicting evidence on a crash.
        for pkg in filtered["crashed_packages"]:
            for test in set().union(*(results[key] for key in kept)) - chosen:
                if test.startswith(f"{pkg}::") and not any(
                    name.startswith(test + "/") or test.startswith(name + "/") for name in chosen
                ):
                    return receipt
    return {**receipt, "results": filtered}


_PATTERN_CAPTURE_EXTENSIONS = tuple(
    "." + ext
    for ext in (
        *(ext for ext, _ in named_reporters.REPORTERS),
        named_reporters.JEST,
        named_reporters.MOCHA,
        named_reporters.VITEST,
    )
)


def _pattern_selected(receipt) -> bool:
    """True for receipts from non-Python pattern-selected or whole-suite runners whose runs may
    report parent/sibling tests beside the selected IDs (#3817)."""
    capture = (receipt or {}).get("results_capture")
    if (
        isinstance(capture, dict)
        and isinstance(capture.get("path"), str)
        and capture["path"].endswith(_PATTERN_CAPTURE_EXTENSIONS)
    ):
        return True
    inner = package_scope.within((receipt or {}).get("command") or "")
    if not inner:
        return False
    return bool(
        go_tests.parse(inner) is not None
        or named_reporters.cargo_tests.command_words(inner, include_owned=True) is not None
        or named_reporters.minitest_tests.command_words(inner) is not None
        or runner_reports.runner(inner) is not None
        or named_reporters.reports(inner)
        or named_reporters.vitest_tests.command_words(inner) is not None
    )


def for_command(receipt, tests):
    """Filter sibling/parent tests for pattern-selected non-Python runners while keeping Python exact."""
    return selected(receipt, tests) if _pattern_selected(receipt) else receipt


def outcome(receipt, selected, *, stopped=False):
    """Require a complete reference/survivor; a selected failure can end a mutant.

    ``stopped`` is granted only to the collector's explicit early-stop command.
    ``crashed_packages`` is recorded by a parser when a package test binary aborted on a runtime
    panic/fatal error after attributing the failing test, preventing later tests in that package
    from running. Its completed observed results must be a subset of the reference's exact
    passing selection, and every unrun selected test must belong to a crashed package.
    Missing results alone never prove a kill or a survivor.
    The caller separately authenticates capture ownership when enforcing proof.
    """
    if not receipt or receipt.get("error") or receipt.get("interrupted"):
        return "not_run", []
    if receipt.get("timed_out"):
        return "timeout", []
    results = receipt.get("results") or {}
    if not schedule.complete_results(receipt) or any(
        results.get(key) for key in ("setup_errors", "skipped", "collection_errors", "uncollected")
    ):
        return "not_run", []
    passed, failed = set(results["passed"]), set(results["failed"])
    seen, expected = passed | failed, set(selected)
    missing = expected - seen
    crashed = results.get("crashed_packages")
    crash_stopped = (
        isinstance(crashed, list)
        and bool(crashed)
        and all(isinstance(pkg, str) for pkg in crashed)
        and any(test.startswith(f"{pkg}::") for pkg in crashed for test in failed)
        and all(any(test.startswith(f"{pkg}::") for pkg in crashed) for test in missing)
    )
    if seen != expected and not ((stopped or crash_stopped) and failed and seen <= expected):
        return "not_run", []
    if failed and type(receipt.get("exit_code")) is int and receipt["exit_code"] != 0:
        return "killed", sorted(failed)
    if not failed and receipt.get("exit_code") == 0:
        return "survived", sorted(passed)
    return "not_run", []
