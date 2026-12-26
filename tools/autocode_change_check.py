"""`autocode verify`: check a change you already made, with no plan.

    autocode verify [--workspace PATH] [--base REF] [--test-command CMD] [--timeout S]
                    [--producer TOOL] [--files PATH ...] [--goal TEXT] [--no-review] [--json]
    autocode verify [--workspace PATH] --show CHECK_ID [--json]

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
no test shows the change, and no review ran), ``requirements_unverified`` when a material requirement
is unknown, and ``nothing_to_check``; ``defects`` 0 alone never means
the change was checked. The second part is one read-only review of the diff and those
results by another vendor's model (autocode_change_review); its blocking findings count as defects
too, and a review that could not run or answered out of format is reported as not established. The
exit code is 1 when there is a defect, 0 otherwise, and 2 when the check could not run at all.

The report says what was checked (#4379): ``change`` (the ``base``, the Git tree id ``snapshot`` of the working
tree as the first observation saw it, its ``files`` and the evidence directory's name ``check_id``), the
separate ``test_outcome`` and ``review_outcome``, the ``gaps`` the check could not close, and ``next`` (#4522),
what the calling agent does next. The snapshot is taken before the tests and again after the review; a different
tree, a write to a changed path or a different change set in the proof engine adds "The checkout changed while
it was checked" to ``unverified``. ``--show CHECK_ID`` prints a saved report again without running anything.

Layer: runtime, over the proof engine and the project settings; imports nothing above them.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

try:
    from . import autocode_change_report as report_text
    from . import autocode_change_review as change_review
    from . import autocode_check_outcome as check_outcome
    from . import autocode_git_staging as git_staging
    from . import autocode_project_config as project_config
    from . import autocode_stage_guard as stage_guard
    from . import autocode_util as util
    from . import autocode_verify as proof
    from . import autocode_verify_judgment as judgment
    from . import autocode_verify_plan as verify_plan
except ImportError:
    import autocode_change_report as report_text
    import autocode_change_review as change_review
    import autocode_check_outcome as check_outcome
    import autocode_git_staging as git_staging
    import autocode_project_config as project_config
    import autocode_stage_guard as stage_guard
    import autocode_util as util
    import autocode_verify as proof
    import autocode_verify_judgment as judgment
    import autocode_verify_plan as verify_plan

EVIDENCE = Path(".autocode") / "verify"
REPORT = "report.json"
# The proof engine's receipts for the whole suite and for the change's own tests on the candidate.
SUITE_ON_CANDIDATE = "suite_on_candidate"
CHANGED_ON_CANDIDATE = "regression_on_candidate"
SHOWN = 20
TRACEBACK_LINE = re.compile(r'File "([^"]+)", line (\d+)|([\w./-]+):(\d+):')


class CheckError(Exception):
    """The check could not run: no Git checkout, an unknown base, an unreadable project setting."""


def positive_timeout(text: str) -> int:
    """`--timeout` for the check-like commands: a suite budget must leave time to run."""
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="autocode verify",
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    top.add_argument("--workspace", help="the Git checkout to check (default: the one this folder is in)")
    top.add_argument("--base", default=None, help="what the change is compared with (default: HEAD, or plan base)")
    top.add_argument(
        "--plan",
        metavar="RUN",
        help="accepted plan run directory (or its state.json): honors approved supersedes, guard: criteria, "
        "and shows the plan to the second-vendor reviewer",
    )
    top.add_argument(
        "--test-command",
        "--test-cmd",
        help="the command that runs the project's tests (default: the project's, or detected)",
    )
    top.add_argument(
        "--timeout",
        type=positive_timeout,
        default=proof.DEFAULT_TIMEOUT,
        help="seconds each test run may take (default: 900)",
    )
    top.add_argument(
        "--producer",
        choices=change_review.PRODUCERS,
        help="the tool that wrote the change, so another vendor reviews it, or person when you wrote it "
        "(default: the calling agent or the project's)",
    )
    top.add_argument(
        "--files",
        nargs="+",
        metavar="PATH",
        help="the paths you changed: the review reads only their diff (the tests still run whole); a path "
        "the change does not touch is refused",
    )
    top.add_argument("--goal", help="one line saying what the change is for, shown to the reviewer as the requirement")
    top.add_argument("--no-review", action="store_true", help="run the tests only, with no model review")
    top.add_argument("--show", metavar="CHECK_ID", help="print the saved check this id names again, running nothing")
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
    base_uncollected = set((base or {}).get("uncollected") or (base or {}).get("collection_errors") or [])
    base_known = set((base or {}).get("failed") or []) | base_uncollected
    already_failing = sorted(set((base or {}).get("failed") or []) - base_uncollected)
    failing = set((suite or {}).get("failed") or []) | set((suite or {}).get("collection_errors") or [])
    # The engine's verdict says whether its failures stand. When it cannot tell which source its runner read
    # (#4152), or when a changed test already failed to load on the base (#4516), the verdict is UNVERIFIED and
    # it attributes none of them, though the receipts still list them.
    verdict = result.get("verdict")
    failures = list(result.get("failures") or []) if verdict == proof.FAIL else []
    named = [row for row in result.get("named_failures") or [] if row["reason"] in failures]

    def tests(kind) -> set:
        return {test for row in named if row["kind"] == kind for test in row["tests"]}

    changed_failures = (
        tests(judgment.CHANGED_FAILED)
        if verdict is not None
        else (set((changed or {}).get("failed") or []) | set((changed or {}).get("collection_errors") or []))
    )
    failing_changed = sorted(changed_failures - base_passed - base_known)
    # A test that fails with the change and did not fail on the base: a regression, unless the change wrote it.
    suite_regressed = (failing & base_passed) if verdict != proof.UNVERIFIED else set()
    regressions = sorted(suite_regressed | (tests(judgment.REGRESSED) - set(failing_changed)))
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
    not_run = set(result.get("not_run_on_base") or [])
    coverage = result.get("diff_coverage")
    if proven and not_run and stats.get("source_files") and isinstance(coverage, dict):
        if judgment.ran_no_changed_lines(coverage):
            proven = [test for test in proven if test not in not_run]
        elif (
            (not coverage.get("collected") or coverage.get("unmeasured"))
            and _results(checks.get("regression_on_base")) is None
            and not any("which only the change adds" in str(note) for note in result.get("notes") or [])
        ):
            unmeasured_tests = [test for test in proven if test in not_run]
            if unmeasured_tests:
                proven = [test for test in proven if test not in not_run]
                unverified.append(
                    "The changed tests could not run on the base and line coverage did not measure the changed "
                    "files, so whether they exercise the change was not established"
                )
    omitted = list(result.get("omitted_generated") or [])
    if unverified and omitted:
        unverified.append(
            "Ignored generated sources in the checkout were left out of the scratch copies: " + ", ".join(omitted[:10])
        )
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
        "already_failing": already_failing,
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


def _replay(workspace, base_commit, evidence, proving: dict, supplied: dict, *, replaced=None, guards=()):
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
        replaced=replaced,
        guards=guards,
        **proving,
        **supplied,
    )
    return base_suite, result


def _first_line(error) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0]


SNAPSHOT_ERRORS = (RuntimeError, util.Paused, OSError, subprocess.CalledProcessError)


def _scope_key(files) -> tuple[str, ...] | None:
    return tuple(sorted({posixpath.normpath(entry) for entry in files})) if files else None


def _prior_failures(workspace: Path, base_commit: str, files) -> int:
    """Count consecutive prior failed checks in ``.autocode/verify/`` for the same base and ``--files`` scope."""
    root = workspace / EVIDENCE
    if not root.is_dir():
        return 0
    target = _scope_key(files)
    count = 0
    for entry in sorted(root.iterdir()):
        path = entry / REPORT
        if entry.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(saved, dict) or saved.get("base") != base_commit:
            continue
        raw_scope = saved.get("files_scope")
        if raw_scope is None and isinstance(saved.get("review"), dict):
            raw_scope = saved["review"].get("files")
        saved_scope = _scope_key(raw_scope) if isinstance(raw_scope, list) and raw_scope else None
        if saved_scope != target:
            continue
        saved_outcome = saved.get("outcome")
        if saved_outcome == "defects":
            count = min(report_text.MAX_FIX_ATTEMPTS, count + 1)
        elif saved_outcome in ("no_defects", "no_defects_tests_only"):
            count = 0
    return count


def _defect_locations(workspace: Path, changes: dict, scoped: list[str] | None, report: dict, result: dict | None):
    """Files and ``{file, lines}`` ranges implicated by regressions and blocking review findings (#4522)."""
    files_found: set[str] = set()
    ranges_found: list[tuple[str, int, int]] = []
    for row in (report.get("review") or {}).get("findings") or []:
        if row.get("severity") == "blocking" and row.get("file"):
            files_found.add(row["file"])
            span = row.get("lines")
            if isinstance(span, list) and len(span) == 2 and span[0] > 0:
                ranges_found.append((row["file"], int(span[0]), int(span[1])))
    if report.get("test_outcome") == report_text.DEFECTS:
        checks = (result or {}).get("checks") or {}
        for key in (SUITE_ON_CANDIDATE, CHANGED_ON_CANDIDATE):
            receipt = checks.get(key) or {}
            log_path = receipt.get("output") or receipt.get("log_path") or receipt.get("log")
            tree_root = receipt.get("execution_root")
            if not log_path or not Path(log_path).is_file():
                continue
            text = Path(log_path).read_text(encoding="utf-8", errors="replace")
            for match in TRACEBACK_LINE.finditer(text):
                raw_file = match.group(1) or match.group(3)
                line_no = int(match.group(2) or match.group(4))
                rel = raw_file
                if tree_root and raw_file.startswith(str(tree_root).rstrip("/") + "/"):
                    rel = raw_file[len(str(tree_root).rstrip("/")) + 1 :]
                elif Path(raw_file).is_absolute():
                    with contextlib.suppress(ValueError):
                        rel = Path(raw_file).resolve().relative_to(workspace.resolve()).as_posix()
                rel = posixpath.normpath(rel)
                if not rel.startswith((".", "/")) and (rel in changes or (workspace / rel).is_file()):
                    files_found.add(rel)
                    if line_no > 0:
                        ranges_found.append((rel, line_no, line_no))
        for test_id in [*(report["regressions"]), *(report["failing_changed_tests"]), *(report["lost_tests"])]:
            head = test_id.split("::", 1)[0]
            if head in changes or (workspace / head).is_file():
                files_found.add(head)
                continue
            parts = head.split(".")
            for idx in range(len(parts), 0, -1):
                candidate = "/".join(parts[:idx]) + ".py"
                if candidate in changes or (workspace / candidate).is_file():
                    files_found.add(candidate)
                    break
        active = scoped if scoped is not None else [path for path, st in changes.items() if st != "deleted"]
        files_found.update(active)
    ranges = [{"file": f, "lines": [start, end]} for f, start, end in dict.fromkeys(ranges_found)]
    return sorted(files_found), ranges


def check(
    workspace,
    *,
    base=None,
    test_command_given=None,
    timeout=proof.DEFAULT_TIMEOUT,
    now=None,
    review=True,
    producer=None,
    files=None,
    goal=None,
    plan=None,
    reviewer=change_review.review,
) -> dict:
    """Run the clean test replay of ``workspace``'s change against ``base``, then the review by another
    vendor's model unless ``review`` is False; save and return the report."""
    if refusal := stage_guard.refusal():
        raise CheckError(refusal)
    if goal is not None and len(goal.splitlines()) > 1:
        raise CheckError("--goal must be one line")
    plan_ctx = None
    if plan is not None:
        try:
            plan_ctx = verify_plan.load(plan)
        except ValueError as error:
            raise CheckError(str(error)) from None
    workspace = _toplevel(Path(workspace))
    if plan_ctx:
        saved_ws = plan_ctx.get("workspace")
        if isinstance(saved_ws, str) and saved_ws.strip():
            saved_ws_path = Path(saved_ws)
            if not saved_ws_path.is_dir():
                raise CheckError(f"approved plan workspace no longer exists: {saved_ws}")
            ws_common_proc = subprocess.run(
                ["git", "rev-parse", "--git-common-dir"],
                cwd=workspace,
                capture_output=True,
                text=True,
                check=False,
            )
            plan_common_proc = subprocess.run(
                ["git", "rev-parse", "--git-common-dir"],
                cwd=saved_ws_path,
                capture_output=True,
                text=True,
                check=False,
            )
            if ws_common_proc.returncode != 0 or plan_common_proc.returncode != 0:
                raise CheckError(
                    f"approved plan in {plan_ctx['source']} does not resolve to a valid Git repository ({saved_ws})"
                )
            ws_common = (workspace / ws_common_proc.stdout.strip()).resolve()
            plan_common = (saved_ws_path / plan_common_proc.stdout.strip()).resolve()
            if ws_common != plan_common:
                raise CheckError(
                    f"approved plan in {plan_ctx['source']} belongs to a different Git repository ({saved_ws})"
                )
    effective_base = base
    if plan_ctx and plan_ctx.get("base_commit"):
        saved_base = str(plan_ctx["base_commit"])
        try:
            saved_base_commit = _commit(workspace, saved_base)
        except CheckError as error:
            raise CheckError(
                f"approved plan base_commit {saved_base!r} does not exist in workspace {workspace}: {error}"
            ) from None
        if effective_base is not None:
            requested_commit = _commit(workspace, effective_base)
            if requested_commit != saved_base_commit:
                raise CheckError(
                    f"--base {effective_base!r} ({requested_commit[:12]}) does not match approved plan "
                    f"base_commit {saved_base_commit[:12]}"
                )
        effective_base = saved_base_commit
    elif effective_base is None:
        effective_base = "HEAD"
    base_commit = _commit(workspace, effective_base)
    with contextlib.suppress(OSError, subprocess.CalledProcessError):
        git_staging.ensure_git_excludes(workspace, ("/.autocode/",))
    try:
        first = proof.observe(workspace, base_commit, diff=True, files=files)
    except SNAPSHOT_ERRORS as error:
        raise CheckError(f"could not take a snapshot of the working tree: {_first_line(error)}") from error
    changes = first["changes"]
    all_guard_cmds = tuple(plan_ctx.get("guard_commands") or ()) if plan_ctx else ()
    named_guards = tuple(plan_ctx.get("guards") or ()) if plan_ctx else ()
    has_plan_guards = bool(plan_ctx and (all_guard_cmds or named_guards or plan_ctx.get("guard_only")))
    staged_only: dict[str, str] = {}
    if not changes and plan_ctx:
        staged_map = verify_plan.staged_index_changes(workspace, base_commit)
        if staged_map is None:
            raise CheckError(f"could not inspect staged Git index against base {base_commit[:12]}")
        staged_only = staged_map
    effective_changes = changes or staged_only
    initial_index_sig = verify_plan.staged_index_signature(workspace) if (plan_ctx and effective_changes) else None
    reviewed: list[str] = []
    for entry in files or ():
        path = posixpath.normpath(entry)
        matched = [name for name in effective_changes if path == "." or name == path or name.startswith(path + "/")]
        if not matched:
            raise CheckError(f"--files {entry}: the change does not touch it")
        reviewed += matched
    scoped = sorted(set(reviewed)) if files else None
    prior_failures = _prior_failures(workspace, base_commit, files)
    moment = now or dt.datetime.now(dt.UTC)
    while True:
        stamp = moment.strftime("%Y%m%dT%H%M%S%fZ")
        evidence = workspace / EVIDENCE / stamp
        if now is not None or not evidence.exists():
            break
        moment += dt.timedelta(microseconds=1)
    evidence.mkdir(parents=True, exist_ok=False)
    change = {
        "base": base_commit,
        "snapshot": first["tree"] if changes else (initial_index_sig or first["tree"]),
        **({"snapshot_kind": "working_tree" if changes else "staged_index"} if effective_changes else {}),
        **({"index_signature": initial_index_sig} if initial_index_sig is not None else {}),
        "files": report_text.files(effective_changes, first["untracked"]),
        "check_id": evidence.name,
    }
    result = None
    if not effective_changes:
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
        diff_text = (
            first["diff"] if changes else (verify_plan.staged_index_diff(workspace, base_commit, files=scoped) or "")
        )
        (evidence / change_review.DIFF_FILE).write_text(diff_text, encoding="utf-8")
        written = proof.stamps(workspace, first["changes"])
        diff_info = verify_plan.classify_diff(effective_changes)
        doc_only = diff_info["kind"] == "docs_only" and test_command_given is None
        with contextlib.ExitStack() as replay_stack:
            if not changes and staged_only:
                try:
                    replay_ws = replay_stack.enter_context(
                        verify_plan.staged_worktree(workspace, base_commit=base_commit)
                    )
                except ValueError as error:
                    raise CheckError(str(error)) from None
            else:
                replay_ws = workspace
            explicit_command, explicit_source = test_command(replay_ws, test_command_given, None)
            explicit_python = (
                (
                    proof.test_env.python_for_test_command(replay_ws, explicit_command)
                    or proof.test_env.python_for_test_command(workspace, explicit_command)
                )
                if explicit_command
                else None
            )
            python = explicit_python or proof.python_for(workspace)
            detect_in = lambda directory: proof.detect_framework(directory, python=python)  # noqa: E731
            framework = detect_in(replay_ws)
            active_paths = [path for path, st in effective_changes.items() if st != "deleted"]
            changed_test_paths = [path for path in active_paths if proof.is_test_path(path)]
            if changed_test_paths and (
                nested := proof.package_scope.for_tests(replay_ws, framework, changed_test_paths, detect_in)
            ):
                framework = nested
            elif framework is None and active_paths:
                framework = proof.package_scope.enclosing(replay_ws, active_paths, detect_in, runs=bool)
            command, source = (
                (explicit_command, explicit_source)
                if explicit_command
                else (framework.suite, f"detected:{framework.name}")
                if framework is not None and framework.suite
                else (None, "none")
            )
            if doc_only and command is None and not has_plan_guards:
                report = {
                    "base": base_commit,
                    "changed_files": sorted(effective_changes),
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
                    "nothing_to_check": False,
                    "doc_only": True,
                }
            else:
                if command is None and plan_ctx and all_guard_cmds:
                    # Route ALL plan guard commands through sanitized detached worktrees (never legacy make_tree).
                    command, source = all_guard_cmds[0], "plan guard"
                    refused = None
                    report = {
                        "base": base_commit,
                        "changed_files": sorted(effective_changes),
                        "test_command": command,
                        "test_command_source": source,
                        "regressions": [],
                        "failing_changed_tests": [],
                        "lost_tests": [],
                        "other_failures": [],
                        "proven_by": [],
                        "untested": True,
                        "already_failing": [],
                        "unverified": [],
                        "defects": 0,
                        "nothing_to_check": False,
                    }
                    cmd_preserved, cmd_missing = verify_plan.run_guard_commands(
                        workspace,
                        base_commit,
                        all_guard_cmds,
                        timeout=timeout,
                        link_dependencies=True,
                        stage_working_tree=bool(changes),
                        materialize_staged_index=not bool(changes),
                    )
                    named_missing = [
                        f"Approved guard test did not pass on both base and candidate: {guard_name}"
                        for guard_name in (plan_ctx.get("guards") or ())
                    ]
                    missing_guards = [*named_missing, *cmd_missing]
                    if missing_guards:
                        report["other_failures"].extend(missing_guards)
                        report["defects"] += len(missing_guards)
                    elif (
                        plan_ctx.get("guard_only")
                        and cmd_preserved
                        and report["defects"] == 0
                        and not report["unverified"]
                    ):
                        report["preserved_by"] = cmd_preserved
                        report["untested"] = False
                else:
                    proving = {"framework": framework, "suite_command": command, "timeout": timeout}
                    replay_plan = {
                        "replaced": plan_ctx["replaced"] if plan_ctx else None,
                        "guards": plan_ctx["guards"] if plan_ctx else (),
                    }
                    try:
                        base_suite, result = _replay(
                            replay_ws, base_commit, evidence, proving, _dependencies(workspace), **replay_plan
                        )
                        refused = None
                    except ValueError as error:
                        # The engine will not copy dependencies it cannot copy safely (a vendor directory that is a
                        # symlink). The replay then runs with none, as it did before it took any, and the report says so.
                        base_suite, result = _replay(replay_ws, base_commit, evidence, proving, {}, **replay_plan)
                        refused = str(error)
                    report = summarize(base_suite, result) | {"nothing_to_check": False}
                    if not report["changed_files"] and effective_changes:
                        report["changed_files"] = sorted(effective_changes)
                    if plan_ctx and (plan_ctx.get("guard_only") or plan_ctx.get("guards") or all_guard_cmds):
                        preserved, missing_guards = verify_plan.check_guards(
                            base_suite,
                            result,
                            plan_ctx["guards"],
                            suppress_suite_fallback=bool(all_guard_cmds),
                            framework=framework.name if framework else None,
                            guard_cases=plan_ctx.get("guard_cases"),
                        )
                        if all_guard_cmds:
                            cmd_preserved, cmd_missing = verify_plan.run_guard_commands(
                                workspace,
                                base_commit,
                                all_guard_cmds,
                                timeout=timeout,
                                link_dependencies=(refused is None),
                                stage_working_tree=bool(changes),
                                materialize_staged_index=not bool(changes),
                            )
                            preserved = sorted(dict.fromkeys([*preserved, *cmd_preserved]))
                            missing_guards.extend(cmd_missing)
                        if missing_guards:
                            report["other_failures"].extend(missing_guards)
                            report["defects"] += len(missing_guards)
                        elif (
                            plan_ctx.get("guard_only")
                            and preserved
                            and report["defects"] == 0
                            and not report["unverified"]
                        ):
                            report["preserved_by"] = preserved
                            report["untested"] = False
                if doc_only:
                    report["doc_only"] = True
                    if report["defects"] == 0 and not report.get("proven_by") and not report.get("preserved_by"):
                        report["untested"] = False
                if refused:
                    report["unverified"].append(
                        f"The checkout's installed dependencies were not given to the scratch copies ({refused}), "
                        "so tests that need them may not have run"
                    )
                if command and not report["test_command"]:
                    report["test_command"] = command
                report["test_command_source"] = source if command else None
            if plan_ctx:
                report["plan"] = {
                    "source": plan_ctx["source"],
                    "kind": plan_ctx["kind"],
                    "revision": plan_ctx["revision"],
                    "goal_hash": plan_ctx["goal_hash"],
                    "superseded": plan_ctx["superseded"],
                    "guard_only": plan_ctx["guard_only"],
                }
            effective_goal = goal or (
                plan_ctx["intended_outcome"] if plan_ctx and plan_ctx.get("intended_outcome") else None
            )
            if review:
                review_kwargs = {
                    **({"files": scoped} if scoped is not None else {}),
                    **({"goal": effective_goal} if effective_goal else {}),
                    **({"plan_context": plan_ctx["review_prompt_section"]} if plan_ctx else {}),
                }
                report["review"] = reviewer(
                    replay_ws,
                    base_commit,
                    report,
                    evidence,
                    producer_given=producer,
                    **review_kwargs,
                ) | {"requested": True}
                report["defects"] += report["review"]["blocking"]
            else:
                report["review"] = {
                    "requested": False,
                    "reason": report_text.SKIPPED_REASON,
                    "reviewer": None,
                    "findings": [],
                    "blocking": 0,
                    "unverified": [],
                    **({"files": scoped} if scoped is not None else {}),
                }
        report["unverified"] += _changed_since(
            workspace, base_commit, first, written, result.get("changes") if (result and changes) else None
        )
        if initial_index_sig is not None:
            after_index_sig = verify_plan.staged_index_signature(workspace)
            if after_index_sig != initial_index_sig and report_text.CHANGED_DURING not in report["unverified"]:
                report["unverified"].append(report_text.CHANGED_DURING)
    if files:
        report["files_scope"] = list(_scope_key(files) or ())
    report["change"] = change
    report["test_outcome"] = report_text.test_outcome(report)
    report["review_outcome"] = report_text.review_outcome(report.get("review"))
    report["gaps"] = report_text.gaps(report)
    report["review_ran"] = bool((report.get("review") or {}).get("verdict"))
    report["outcome"] = outcome(report)
    defect_files, defect_ranges = (
        _defect_locations(workspace, effective_changes, scoped, report, result)
        if report["outcome"] == "defects"
        else ([], [])
    )
    report["next"] = report_text.verify_next(
        report,
        workspace=str(workspace),
        base=str(effective_base),
        test_command_given=test_command_given,
        producer=producer,
        files=list(files) if files else None,
        goal=goal,
        review=review,
        prior_failures=prior_failures,
        defect_files=defect_files,
        defect_ranges=defect_ranges,
        plan=plan_ctx["source"] if plan_ctx else None,
    )
    report["evidence"] = str(evidence)
    util.atomic_json(evidence / REPORT, report)
    return report


def _changed_since(workspace, base_commit, first: dict, written: dict, engine_changes) -> list[str]:
    """The unverified items for the checkout's second look: it could not be read again, or it is not what the
    first look saw (a different tree, a changed path written to even if its bytes were put back, or another
    change set than the observed one in the proof engine)."""
    found: list[str] = []
    different = (isinstance(engine_changes, dict) and engine_changes != first["changes"]) or (
        proof.stamps(workspace, first["changes"]) != written
    )
    try:
        different = different or proof.worktree_tree(workspace, base_commit) != first["tree"]
    except SNAPSHOT_ERRORS as error:
        found.append(f"{report_text.SNAPSHOT_AGAIN}: {_first_line(error)}")
    if different:
        found.append(report_text.CHANGED_DURING)
    return found


def outcome(report: dict) -> str:
    """What the check can say about the change: never that it holds no defect when nothing looked."""
    if report.get("nothing_to_check"):
        return "nothing_to_check"
    if report["defects"]:
        return "defects"
    if report_text.unchecked(report):
        return "not_checked"
    if report.get("review_outcome") == report_text.UNVERIFIED:
        return report_text.UNVERIFIED
    review_ran = bool((report.get("review") or {}).get("verdict"))
    tests_show = (
        bool(report["test_command"])
        and not report["untested"]
        and not report["unverified"]
        and not (report.get("doc_only") and report.get("test_outcome") == report_text.NOT_APPLICABLE)
    )
    if review_ran:
        return "no_defects"
    if tests_show:
        return "no_defects_tests_only"
    return "not_checked"


def _names(names, limit=SHOWN) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def render_legacy(report: dict) -> str:
    """A report saved before it named its change: its original text, its original meaning."""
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
    elif report.get("preserved_by"):
        lines.append(f"Existing/guard tests preserved: {_names(report['preserved_by'])}")
    elif report.get("doc_only") and not report.get("test_command"):
        lines.append("Tests: skipped for documentation-only diff (routed to read-only review).")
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
        on = f" on {', '.join(reviewed['files'])}" if reviewed.get("files") else ""
        lines.append(f"Reviewed by {reviewed['reviewer']} ({reviewed['model']}{same}){on}.")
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


def render(report: dict) -> str:
    if "change" not in report:
        return render_legacy(report)
    if report.get("nothing_to_check"):
        return f"Nothing to check: the checkout matches {report['base'][:12]}."
    lines = [report_text.first_line(report), f"Evidence: {report['evidence']}"]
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
    elif report.get("preserved_by"):
        lines.append(f"Existing/guard tests preserved: {_names(report['preserved_by'])}")
    elif report.get("doc_only") and not report.get("test_command"):
        lines.append("Tests: skipped for documentation-only diff (routed to read-only review).")
    elif report["untested"]:
        lines.append("No test shows what the change does: no added or edited test fails without it.")
    if report["already_failing"]:
        lines.append(f"Already failing before the change: {_names(report['already_failing'])}")
    lines.extend(f"Not established: {reason}" for reason in report["unverified"])
    lines.extend(report_text.review_lines(report.get("review")))
    lines.append(report_text.last_line(report))
    return "\n".join(lines)


CHECK_ID = re.compile(r"\A\d{8}T\d{12}Z\Z")
_TEXT, _LIST, _FLAG = (str,), (list,), (bool,)
# What a saved check holds with its type, as check() writes it; ``None`` is allowed where a type has it.
SAVED_FIELDS = {
    "base": _TEXT,
    "outcome": _TEXT,
    "evidence": _TEXT,
    "changed_files": _LIST,
    "regressions": _LIST,
    "failing_changed_tests": _LIST,
    "lost_tests": _LIST,
    "other_failures": _LIST,
    "proven_by": _LIST,
    "already_failing": _LIST,
    "unverified": _LIST,
    "untested": _FLAG,
    "nothing_to_check": _FLAG,
    "review_ran": _FLAG,
    "test_command": (str, type(None)),
    "test_command_source": (str, type(None)),
}


def _saved_problem(saved, check_id: str) -> str | None:
    """Why ``saved`` is not a saved check (naming the first missing or mistyped field), or None."""
    if not isinstance(saved, dict):
        return "it is not a JSON object"
    for name, kinds in SAVED_FIELDS.items():
        if name not in saved:
            return f"{name} is missing"
        if not isinstance(saved[name], kinds):
            return f"{name} has the wrong type"
    if not isinstance(saved.get("defects"), int) or isinstance(saved.get("defects"), bool):
        return "defects is missing or not a number"
    if "change" not in saved:
        return None  # saved before the change was named
    change = saved["change"]
    if not isinstance(change, dict):
        return "change has the wrong type"
    for name, kind in (("base", str), ("snapshot", str), ("files", list), ("check_id", str)):
        if not isinstance(change.get(name), kind):
            return f"change.{name} is missing or has the wrong type"
    if change["check_id"] != check_id:
        return "change.check_id is not this check"
    for name, kinds in (("test_outcome", (str, type(None))), ("review_outcome", (str, type(None))), ("gaps", _LIST)):
        if name not in saved or not isinstance(saved[name], kinds):
            return f"{name} is missing or has the wrong type"
    if "next" in saved and (not isinstance(saved["next"], dict) or not isinstance(saved["next"].get("action"), str)):
        return "next has the wrong type"
    return None


def show(workspace: Path, check_id: str) -> tuple[str, dict]:
    """The saved check ``check_id`` in ``workspace`` as ``(its file text, its report)``; nothing is run.

    Refused (CheckError) unless it is a check this workspace holds: an id of the evidence stamp form, a real
    directory and report file under ``.autocode/verify`` that stay inside it, and a report of the shape
    check() saves."""
    top = _toplevel(workspace)
    missing = CheckError(f"{check_id} is not a check in {top}")
    if not isinstance(check_id, str) or not CHECK_ID.match(check_id):
        raise missing
    folder = top / EVIDENCE / check_id
    path = folder / REPORT
    if folder.is_symlink() or path.is_symlink() or not path.is_file():
        raise missing
    if path.resolve() != top.resolve() / EVIDENCE / check_id / REPORT:
        raise missing
    try:
        text = path.read_text(encoding="utf-8")
        saved = json.loads(text)
    except (OSError, ValueError) as error:
        raise CheckError(f"{check_id} is not a readable check in {top}: {_first_line(error)}") from error
    if (problem := _saved_problem(saved, check_id)) is not None:
        raise CheckError(f"{check_id} is not a readable check in {top}: {problem}")
    return text, saved


def cli(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.show is not None:
            text, report = show(Path(args.workspace) if args.workspace else Path.cwd(), args.show)
            print(text.rstrip("\n") if args.json else render(report))
            return 1 if report["defects"] else 0
        if refusal := stage_guard.refusal():
            raise CheckError(refusal)
        report = check(
            Path(args.workspace) if args.workspace else Path.cwd(),
            base=args.base,
            test_command_given=args.test_command,
            timeout=args.timeout,
            review=not args.no_review,
            producer=args.producer,
            files=args.files,
            goal=args.goal,
            plan=args.plan,
        )
    except CheckError as error:
        if args.json:
            print(json.dumps({"error": str(error)}))
        else:
            print(f"autocode verify: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 1 if report["defects"] else 0
