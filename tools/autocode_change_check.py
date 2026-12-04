"""`autocode verify`: check a change you already made, with no plan.

    autocode verify [--workspace PATH] [--base REF] [--test-command CMD] [--timeout S]
                    [--producer TOOL] [--no-review] [--json]

Owner decision 2026-11-30: ``verify`` is a check, not a task. Like `autocode pr` (2026-11-28) it runs
no Planner, Builder or review stage and asks the person nothing; it writes nothing in the workspace
except its evidence under ``.autocode/verify/``, and never pushes, opens a pull request or merges.
Fixing what it finds is an ordinary task, planned and approved as every task is (#3010).

The first part is the clean test replay. The change is everything that differs from ``--base``
(default ``HEAD``): committed, staged, unstaged and untracked files. The runner's own proof engine
(autocode_verify) runs the project's test suite on the base and, from the recorded diff, on the
change, each in a scratch tree, so the person's checkout is never executed in. The scratch trees get the
checkout's installed dependencies (node_modules, a virtualenv), which Git does not hold. The report then says:

- ``regressions``: tests that passed on the base and fail with the change, a test module that no longer
  loads among them;
- ``failing_changed_tests``: tests the change adds or edits that fail with it;
- ``lost_tests``: tests that passed on the base and neither pass nor fail with the change: removed,
  renamed, skipped or no longer run;
- ``other_failures``: whatever else the proof engine fails the change for, in its words (a suite that exits
  nonzero though every test passes, a test script the change narrowed, tests deleted from a file);
- ``proven_by``: changed tests that pass with the change and did not pass without it;
- ``untested``: the change touches code and no test shows its behavior (a note, not a defect);
- ``already_failing``: tests that failed on the base too, so the change is not blamed for them;
- ``unverified``: what could not be established (no test command, a runner without per-test results
  whose suite already fails, a timeout), never reported as a pass.

``defects`` counts the first four: every reason the engine fails the change is one of them (#4386), so a
change it fails is never reported as holding no defect. The one exception is the owner's: a change no
test shows is ``untested``, and the engine is told so (``note_unshown``), which also keeps that note from
standing in for a failure where the engine skips a check once the proof has failed.
``outcome`` is what the check can say (#4362): ``defects``, ``no_defects``
when a test shows the change or the review read it, ``not_checked`` when neither did (no test command, or
no test shows the change, and no review ran), and ``nothing_to_check``; ``defects`` 0 alone never means
the change was checked. The second part is one read-only review of the diff and those
results by another vendor's model (autocode_change_review); its blocking findings count as defects
too, and a review that could not run or answered out of format is reported as not established. The
exit code is 1 when there is a defect, 0 otherwise, and 2 when the check could not run at all.

Layer: runtime, over the proof engine and the project settings; imports nothing above them.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

try:
    from . import autocode_change_review as change_review
    from . import autocode_check_outcome as check_outcome
    from . import autocode_git_staging as git_staging
    from . import autocode_project_config as project_config
    from . import autocode_util as util
    from . import autocode_verify as proof
    from . import autocode_verify_judgment as judgment
except ImportError:
    import autocode_change_review as change_review
    import autocode_check_outcome as check_outcome
    import autocode_git_staging as git_staging
    import autocode_project_config as project_config
    import autocode_util as util
    import autocode_verify as proof
    import autocode_verify_judgment as judgment

EVIDENCE = Path(".autocode") / "verify"
REPORT = "report.json"
# The proof engine's receipts for the whole suite and for the change's own tests on the candidate.
SUITE_ON_CANDIDATE = "suite_on_candidate"
CHANGED_ON_CANDIDATE = "regression_on_candidate"
SHOWN = 20


class CheckError(Exception):
    """The check could not run: no Git checkout, an unknown base, an unreadable project setting."""


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="autocode verify",
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    top.add_argument("--workspace", help="the Git checkout to check (default: the one this folder is in)")
    top.add_argument("--base", default="HEAD", help="what the change is compared with (default: HEAD)")
    top.add_argument(
        "--test-command", help="the command that runs the project's tests (default: the project's, or detected)"
    )
    top.add_argument(
        "--timeout", type=int, default=proof.DEFAULT_TIMEOUT, help="seconds each test run may take (default: 900)"
    )
    top.add_argument(
        "--producer",
        choices=change_review.PRODUCERS,
        help="the tool that wrote the change, so another vendor reviews it, or person when you wrote it "
        "(default: the calling agent or the project's)",
    )
    top.add_argument("--no-review", action="store_true", help="run the tests only, with no model review")
    top.add_argument("--json", action="store_true", help="print the report as JSON")
    return top


def _toplevel(path: Path) -> Path:
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise CheckError(f"{path} is not in a Git checkout; `autocode verify` compares a change with a Git revision")
    top = Path(result.stdout.strip())
    given = Path(path).absolute()
    return next((candidate for candidate in (given, *given.parents) if candidate.resolve() == top.resolve()), top)


def _commit(workspace: Path, ref: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise CheckError(f"{ref} is not a commit in {workspace}")
    return result.stdout.strip()


def test_command(workspace: Path, given: str | None, framework) -> tuple[str | None, str]:
    """The suite command and where it came from: the flag, the project's `test-command`, or detection."""
    if given:
        return given, "--test-command"
    try:
        configured = project_config.read(workspace).get("test-command")
    except ValueError as error:
        raise CheckError(str(error)) from error
    if configured and isinstance(configured[0], str) and configured[0].strip():
        return configured[0], configured[1]
    if framework is not None and framework.suite:
        return framework.suite, f"detected:{framework.name}"
    return None, "none"


def _results(receipt) -> dict | None:
    results = (receipt or {}).get("results")
    return results if isinstance(results, dict) else None


def summarize(base_suite: dict | None, result: dict) -> dict:
    """The person's report from the base run and the proof engine's result for the change.

    Every reason the engine fails the change is a defect here (#4386). The engine records the tests behind
    the failures that name them (``named_failures``): those tests go to the lists, and a failure whose
    tests the lists do not hold, or that names none, is passed on in the engine's words (``other_failures``).
    The one failure that is not a defect is of a run that established nothing (see below).
    """
    checks = result.get("checks") or {}
    base_receipt = (base_suite or {}).get("receipt") or {}
    base = _results(base_receipt)
    suite = _results(checks.get(SUITE_ON_CANDIDATE))
    changed = _results(checks.get(CHANGED_ON_CANDIDATE))
    base_passed = set((base or {}).get("passed") or [])
    base_failed = set((base or {}).get("failed") or []) | set((base or {}).get("collection_errors") or [])
    failing = set((suite or {}).get("failed") or []) | set((suite or {}).get("collection_errors") or [])
    failing_changed = sorted(
        (set((changed or {}).get("failed") or []) | set((changed or {}).get("collection_errors") or []))
        - base_passed
        - base_failed
    )
    # The engine's verdict says whether its failures stand. When it cannot tell which source its runner read
    # (#4152) the verdict is UNVERIFIED and it attributes none of them, though the result still lists them.
    failures = list(result.get("failures") or []) if result.get("verdict") == proof.FAIL else []
    named = [row for row in result.get("named_failures") or [] if row["reason"] in failures]

    def tests(kind) -> set:
        return {test for row in named if row["kind"] == kind for test in row["tests"]}

    # A test that fails with the change and did not fail on the base: a regression, unless the change wrote it.
    regressions = sorted((failing & base_passed) | (tests(judgment.REGRESSED) - set(failing_changed)))
    lost = sorted(tests(judgment.LOST) - set(regressions))  # a test that could not be collected is listed once
    unverified = list(result.get("unverified") or [])
    suite_receipt = checks.get(SUITE_ON_CANDIDATE) or {}
    exit_only = suite is None and base is None and suite_receipt and base_receipt
    suite_failed = bool(
        exit_only and base_receipt.get("exit_code") == 0 and suite_receipt.get("exit_code") not in (0, None)
    )
    if suite_failed:
        # A runner that names no tests: the exit codes are the only evidence, and they say the change broke it.
        regressions = ["the test suite (it passes on the base and fails with the change; its runner names no tests)"]
    listed = {*regressions, *failing_changed, *lost}
    itemized = {
        row["reason"]
        for row in named
        if (row["tests"] and set(row["tests"]) <= listed) or (row["kind"] == judgment.SUITE_FAILED and suite_failed)
    }
    # A run that could not establish a result (its runner never started, it timed out) shows no defect of the
    # change, by the engine's own reading of the receipt (autocode_check_outcome). Its failure of the changed
    # tests' run as a whole is then something not established. A change that broke the runner itself still
    # fails the suite's comparison with the base.
    changed_receipt = checks.get(CHANGED_ON_CANDIDATE)
    ran = check_outcome.classify(changed_receipt) if changed_receipt else None
    if ran and ran["outcome"] == check_outcome.UNDETERMINED:
        unrun = {row["reason"] for row in named if row["kind"] == judgment.CHANGED_RUN_FAILED}
        if unrun:
            said = check_outcome.describe("The run of the changed tests", ran)
            unverified.append(said + ", so it established nothing about them")
        itemized |= unrun
    other = [reason for reason in failures if reason not in itemized]
    proven = list(result.get("fail_to_pass") or [])
    stats = result.get("stats") or {}
    return {
        "base": result.get("base"),
        "changed_files": sorted({*(result.get("source_files") or []), *(result.get("test_files") or [])}),
        "test_command": (result.get("commands") or {}).get("suite"),
        "test_command_source": (result.get("commands") or {}).get("suite_source"),
        "regressions": regressions,
        "failing_changed_tests": failing_changed,
        "lost_tests": lost,
        "other_failures": other,
        "proven_by": proven,
        "untested": bool(stats.get("source_files")) and not proven,
        "already_failing": sorted(base_failed),
        "unverified": unverified,
        "defects": len(regressions) + len(failing_changed) + len(lost) + len(other),
    }


def _dependencies(workspace) -> dict:
    """What the scratch copies get from the checkout besides what Git holds.

    The project's installed dependencies (node_modules, a virtualenv, an ignored vendor directory) are ignored
    files, so Git gives a scratch copy none of them and a runner that needs them cannot start there. They come
    from this checkout. Ignored code beside tracked code does not: this checkout holds the build output of the
    change, nothing records what the base's was, and a copy of it in the base tree would make the original code
    fail as the change does. So the record of generated sources this check trusts is empty.

    An empty record, not ``generated_unrecorded``: that flag also tells the proof engine a saved run lost the
    record of its inputs (#529), and the engine then refuses what it decides from the prepared copies
    themselves, such as the comparison for a repository's first Go module (#4511).
    """
    return {"dependencies_from": workspace, "generated_record": {}}


def _replay(workspace, base_commit, evidence, proving: dict, supplied: dict):
    """The suite's run on the base and the proof engine's result for the change, in scratch copies that get
    ``supplied`` from the checkout."""
    base_suite = (
        proof.baseline(workspace, base_commit, evidence, **proving, **supplied) if proving["suite_command"] else None
    )
    result = proof.verify(
        workspace,
        base_commit,
        evidence,
        base_suite=base_suite,
        new_behavior=True,
        test_only_allowed=True,
        note_unshown=True,
        **proving,
        **supplied,
    )
    return base_suite, result


def check(
    workspace,
    *,
    base="HEAD",
    test_command_given=None,
    timeout=proof.DEFAULT_TIMEOUT,
    now=None,
    review=True,
    producer=None,
    reviewer=change_review.review,
) -> dict:
    """Run the clean test replay of ``workspace``'s change against ``base``, then the review by another
    vendor's model unless ``review`` is False; save and return the report."""
    workspace = _toplevel(Path(workspace))
    base_commit = _commit(workspace, base)
    with contextlib.suppress(OSError, subprocess.CalledProcessError):
        git_staging.ensure_git_excludes(workspace, ("/.autocode/",))
    stamp = (now or dt.datetime.now(dt.UTC)).strftime("%Y%m%dT%H%M%S%fZ")
    evidence = workspace / EVIDENCE / stamp
    evidence.mkdir(parents=True, exist_ok=False)
    changes = proof.changed_files(workspace, base_commit)
    if not changes:
        report: dict = {
            "base": base_commit,
            "changed_files": [],
            "test_command": None,
            "test_command_source": None,
            "regressions": [],
            "failing_changed_tests": [],
            "lost_tests": [],
            "other_failures": [],
            "proven_by": [],
            "untested": False,
            "already_failing": [],
            "unverified": [],
            "defects": 0,
            "nothing_to_check": True,
        }
    else:
        framework = proof.detect_framework(workspace, python=proof.python_for(workspace))
        command, source = test_command(workspace, test_command_given, framework)
        proving = {"framework": framework, "suite_command": command, "timeout": timeout}
        try:
            base_suite, result = _replay(workspace, base_commit, evidence, proving, _dependencies(workspace))
            refused = None
        except ValueError as error:
            # The engine will not copy dependencies it cannot copy safely (a vendor directory that is a
            # symlink). The replay then runs with none, as it did before it took any, and the report says so.
            base_suite, result = _replay(workspace, base_commit, evidence, proving, {})
            refused = str(error)
        report = summarize(base_suite, result) | {"nothing_to_check": False}
        if refused:
            report["unverified"].append(
                f"The checkout's installed dependencies were not given to the scratch copies ({refused}), "
                "so tests that need them may not have run"
            )
        if command and not report["test_command"]:
            report["test_command"] = command
        report["test_command_source"] = source if command else None
        if review:
            report["review"] = reviewer(workspace, base_commit, report, evidence, producer_given=producer)
            report["defects"] += report["review"]["blocking"]
    report["review_ran"] = bool((report.get("review") or {}).get("verdict"))
    report["outcome"] = outcome(report)
    report["evidence"] = str(evidence)
    util.atomic_json(evidence / REPORT, report)
    return report


def outcome(report: dict) -> str:
    """What the check can say about the change: never that it holds no defect when nothing looked."""
    if report.get("nothing_to_check"):
        return "nothing_to_check"
    if report["defects"]:
        return "defects"
    review_ran = bool((report.get("review") or {}).get("verdict"))
    tests_show = report["test_command"] and not report["untested"] and not report["unverified"]
    if review_ran:
        return "no_defects"
    if tests_show:
        return "no_defects_tests_only"
    return "not_checked"


def _names(names, limit=SHOWN) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def render(report: dict) -> str:
    if report.get("nothing_to_check"):
        return f"Nothing to check: the checkout matches {report['base'][:12]}."
    lines = [f"Checked {len(report['changed_files'])} changed file(s) against {report['base'][:12]}."]
    if report["test_command"]:
        lines.append(f"Tests: {report['test_command']} ({report['test_command_source']})")
    if report["regressions"]:
        lines.append(f"Broken by the change: {_names(report['regressions'])}")
    if report["failing_changed_tests"]:
        lines.append(f"Changed tests that fail: {_names(report['failing_changed_tests'])}")
    if report["lost_tests"]:
        lines.append(f"No longer passing (removed, renamed, skipped or not run): {_names(report['lost_tests'])}")
    lines.extend(f"Fails the test check: {reason}" for reason in report["other_failures"])
    if report["proven_by"]:
        lines.append(f"Tests that show the change: {_names(report['proven_by'])}")
    elif report["untested"]:
        lines.append("No test shows what the change does: no added or edited test fails without it.")
    if report["already_failing"]:
        lines.append(f"Already failing before the change: {_names(report['already_failing'])}")
    lines.extend(f"Not established: {reason}" for reason in report["unverified"])
    reviewed = report.get("review") or {}
    if reviewed.get("reviewer"):
        same = "" if reviewed.get("independent") else ", the vendor that wrote the change is not known"
        if reviewed.get("same_vendor"):
            same = f", the same vendor that wrote the change: {reviewed['same_vendor']}"
        lines.append(f"Reviewed by {reviewed['reviewer']} ({reviewed['model']}{same}).")
        for row in reviewed.get("findings") or []:
            where = f"{row['file']}:{row['lines'][0]}" if row["lines"][0] else row["file"]
            lines.append(f"  [{row['severity']}] {where}: {row['summary']}")
        if reviewed.get("summary"):
            lines.append(f"  {reviewed['summary']}")
    lines.extend(f"Not established: {reason}" for reason in reviewed.get("unverified") or [])
    if report["defects"]:
        lines.append(f"{report['defects']} defect(s) found.")
    elif reviewed.get("verdict"):
        lines.append("No defects found by the tests or the review.")
    elif report.get("outcome") == "not_checked":
        tests = "no tests ran" if not report["test_command"] else "no test shows what the change does"
        lines.append(f"Not checked: {tests}, and no model reviewed the change.")
    else:
        lines.append("No defects found by the tests; no model reviewed the change.")
    lines.append(f"Evidence: {report['evidence']}")
    return "\n".join(lines)


def cli(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        report = check(
            Path(args.workspace) if args.workspace else Path.cwd(),
            base=args.base,
            test_command_given=args.test_command,
            timeout=args.timeout,
            review=not args.no_review,
            producer=args.producer,
        )
    except CheckError as error:
        if args.json:
            print(json.dumps({"error": str(error)}))
        else:
            print(f"autocode verify: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 1 if report["defects"] else 0
