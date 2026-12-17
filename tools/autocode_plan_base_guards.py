"""Check each guard's example against the original code before the person approves the plan.

A ``guard:`` criterion says that behavior already works today and names the test that shows it. The
regression proof checks that claim only after the Builder has run: the named test must pass on the original
code and with the change. When the claim is wrong the Builder cannot fix it, and the run spends a whole
repair loop finding that out. One way a guard is wrong can be seen on the original code before approval,
without a model: it names a test the original code already has, and that test fails there. The behavior does
not work yet, so the criterion is a ``test:``, not a guard. The tests are looked up in the original commit's
test files and run on an original tree, by the runner the proof uses, and read through the proof's own name
matching (``autocode_test_cases.match_cases``).

A guard whose existing test only skips here is found the same way (#4459): a test that needs a host this
one is not (a Linux systemd and SSH host, on a Mac) skips, a skipped test is no evidence, and the proof could
never pass for it. The Planner is told before approval, instead of the run finding out at the proof.

A guard naming a test the original code does not define is left alone: the Builder may write that test, and
it passes on the original code when the behavior already works.

``defect`` turns what it finds into one ``plan_defect`` question naming those criteria, so
``autocode_plan_defects`` has the Planner correct the plan before approval, as a tool the boundary refuses
is corrected (autocode_plan_tool_admission). The question carries what was observed, which the recorded
correction keeps as the decision's evidence. It never passes or fails anything itself: where it cannot
observe (no original commit, no recognized runner, a run that did not finish, a setup error) it says
nothing, and the regression proof decides as before.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_run_base as run_base
    from . import autocode_runner_check as runner_check
    from . import autocode_source_binding as source_binding
    from . import autocode_test_cases as test_cases
    from . import autocode_test_environment as test_environment
    from . import autocode_test_setup as test_setup
    from . import autocode_verification_schedule as schedule
    from . import autocode_verify as verify
except ImportError:
    import autocode_run_base as run_base
    import autocode_runner_check as runner_check
    import autocode_source_binding as source_binding
    import autocode_test_cases as test_cases
    import autocode_test_environment as test_environment
    import autocode_test_setup as test_setup
    import autocode_verification_schedule as schedule
    import autocode_verify as verify

QUESTION_ID = "plan-guard-base"
# A plan-time look at a few test files, not the proof: a slow suite is left to the proof.
TIMEOUT = 300
MAX_FILE_BYTES = 2_000_000
ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, UnicodeError)
# One answer per original commit, guards and files: install_draft runs on every draft.
_ANSWERS: dict[tuple, list[dict]] = {}


def guards(body) -> list[dict]:
    """The plan's guards that name an explicit test selector (not a command, not a free-text title)."""
    return [
        case
        for case in test_cases.plan_cases(body)
        if case.get("kind") == "preserve" and test_cases.source_target(case)[2]
    ]


def original_test_files(workspace, base, names=None) -> dict[str, str]:
    """Each test file of the original commit (or those mentioning ``names``), by path, with its text."""
    if names is not None:
        patterns = list(dict.fromkeys(str(name) for name in names if name))
        if not patterns:
            return {}
        grep_args = ["grep", "-I", "-l", "-z", "-F"]
        for pattern in patterns:
            grep_args.extend(["-e", pattern])
        grep_args.extend([base, "--"])
        matched = verify._read_git(workspace, *grep_args, check=False)
        prefix = f"{base}:"
        paths = [
            part.removeprefix(prefix)
            for part in matched.split("\0")
            if part and verify.is_test_path(part.removeprefix(prefix))
        ]
    else:
        listed = verify._read_git(workspace, "ls-tree", "-r", "-z", "--name-only", base, check=True)
        paths = [part for part in listed.split("\0") if part and verify.is_test_path(part)]
    files = {}
    for path in paths:
        size = verify._read_git(workspace, "cat-file", "-s", f"{base}:{path}", check=False).strip()
        if not size.isdigit() or int(size) > MAX_FILE_BYTES:
            continue
        files[path] = verify._read_git(workspace, "show", f"{base}:{path}", check=False)
    return files


def _run(state: RunState, workspace: Path, base: str, files: list[str]) -> dict | None:
    """Per-test results of ``files`` on the original commit, as the regression proof runs them, or None."""
    framework = verify.detect_framework(workspace, python=test_environment.run_python(state, workspace))
    if framework is None:
        return None
    command = framework.targeted(files)
    if not command:
        return None
    # The original tree is disposable; the run's output and its command-supervision receipts are not
    # (autocode_command_supervision keeps admission and final records beside retained output, and its keeper
    # finishes them after the command returns), so they stay in a directory of their own.
    evidence = Path(tempfile.mkdtemp(prefix="autocode-plan-guards-"))
    scratch = Path(tempfile.mkdtemp(prefix="autocode-plan-guards-tree-"))
    tree = scratch / "tree"
    try:
        dependencies = state.get("project_workspace") or str(workspace)
        verify.make_tree(workspace, base, tree, workspace, {}, dependencies_from=dependencies)
        command = verify.external_venv.tree_command(command, workspace, tree)
        receipt = source_binding.runner(verify.run_suite, workspace, run_dir=state.get("run_dir"))(
            framework, command, tree, evidence, "plan-guards", timeout=TIMEOUT
        )
    finally:
        if tree.exists():
            verify.remove_tree(workspace, tree)
        shutil.rmtree(scratch, ignore_errors=True)
    if framework.name in source_binding.FRAMEWORKS and source_binding.reasons({"run": receipt}):
        return None
    if receipt.get("error") or receipt.get("timed_out") or not schedule.complete_results(receipt):
        return None
    return {
        "framework": framework.name,
        "command": command,
        "results": receipt.get("results") or {},
        "output": str(receipt.get("output") or evidence),
    }


def observe(state: RunState, body) -> list[dict]:
    """Each guard whose existing test fails, skips, or matches multiple tests on the original code here:
    id, test name, the failing/skipped/ambiguous test ids and detail."""
    cases = guards(body)
    where = state.get("workspace")
    if not cases or not where or not Path(where).is_dir() or test_cases.non_build(state):
        return []
    workspace = Path(where)
    base = run_base.base_commit(state, workspace)
    if not base:
        return []
    base = str(base)
    key = (
        str(workspace),
        base,
        tuple((case["id"], case.get("test_name") or case.get("native_name") or case.get("title")) for case in cases),
    )
    if key not in _ANSWERS:
        runner_check.report_progress("Checking planned guard tests on base", phase="plan_base_guards")
        try:
            _ANSWERS[key] = _observe(state, workspace, base, cases)
        except ERRORS:
            _ANSWERS[key] = []  # nothing observed; the regression proof still decides
    return [dict(row) for row in _ANSWERS[key]]


def _observe(state: RunState, workspace: Path, base: str, cases: list[dict]) -> list[dict]:
    texts = original_test_files(workspace, base, names=[test_cases.source_target(case)[2] for case in cases])
    defined = {}
    for case in cases:
        files = sorted(path for path, text in texts.items() if test_cases.file_defines_case(case, path, text))
        if files:
            defined[case["id"]] = files
    if not defined:
        return []
    run = _run(state, workspace, base, sorted({path for files in defined.values() for path in files}))
    if run is None:
        return []
    results = run["results"]
    setup = test_setup.not_evidence(results, new_behavior=False)
    named = [case for case in cases if case["id"] in defined]
    passed_ids = list(results.get("passed") or [])
    failed_ids = list(results.get("failed") or [])
    skipped_ids = list(results.get("skipped") or [])
    passed_set, failed_set, skipped_set = set(passed_ids), set(failed_ids), set(skipped_ids)
    all_ids = [*passed_ids, *failed_ids, *skipped_ids]
    passed = test_cases.match_cases(named, passed_ids, framework=run["framework"])
    failed = test_cases.match_cases(named, failed_ids, framework=run["framework"])
    skipped = test_cases.match_cases(named, skipped_ids, framework=run["framework"])
    ambiguous = test_cases.ambiguous_cases(named, all_ids, framework=run["framework"])
    found = []
    for case in named:
        cid = case["id"]
        label = str(case.get("test_name") or case.get("native_name") or case.get("title") or "")
        if ambiguous[cid]:
            annotated = [
                f"{tid} (failed)" if tid in failed_set else f"{tid} (skipped)" if tid in skipped_set else tid
                for tid in ambiguous[cid]
            ]
            note = "" if any(tid in passed_set for tid in ambiguous[cid]) else " (none passed on the original code)"
            found.append(
                {
                    "id": cid,
                    "test": label,
                    "ambiguous": ambiguous[cid],
                    "detail": (
                        f"`{run['command']}` on the original code ({base[:12]}) matches multiple tests for `{label}`: "
                        f"{', '.join(annotated)}{note} (output {run['output']})"
                    ),
                }
            )
            continue
        if skipped[cid] and not passed[cid] and not failed[cid]:
            # #4459: a test this host skips (no systemd, no SSH server, another OS) can never pass here.
            found.append(
                {
                    "id": cid,
                    "test": label,
                    "skipped": skipped[cid],
                    "detail": f"`{run['command']}` on this host skips {', '.join(skipped[cid])} (output {run['output']})",
                }
            )
        if failed[cid] and not passed[cid] and not any(test in setup for test in failed[cid]):
            found.append(
                {
                    "id": cid,
                    "test": label,
                    "failed": failed[cid],
                    "detail": (
                        f"`{run['command']}` on the original code ({base[:12]}) fails {', '.join(failed[cid])} "
                        f"(output {run['output']})"
                    ),
                }
            )
    return found


def question(found) -> dict:
    failed_rows = [row for row in found if row.get("failed")]
    ambiguous_rows = [row for row in found if row.get("ambiguous")]
    skipped_rows = [row for row in found if row.get("skipped")]
    present = sum(bool(rows) for rows in (failed_rows, ambiguous_rows, skipped_rows))
    if present > 1:
        ids = list(dict.fromkeys(row["id"] for row in found))
        clauses = []
        if failed_rows:
            failed_named = ", ".join(f"{row['id']} (guard: {row['test']})" for row in failed_rows)
            clauses.append(
                f"{failed_named} {'names a test that fails' if len(failed_rows) == 1 else 'name tests that fail'} "
                "on the original code"
            )
        if ambiguous_rows:
            ambig_named = ", ".join(f"{row['id']} (guard: {row['test']})" for row in ambiguous_rows)
            clauses.append(
                f"{ambig_named} {'matches' if len(ambiguous_rows) == 1 else 'match'} more than one existing test"
            )
        if skipped_rows:
            skip_named = ", ".join(f"{row['id']} (guard: {row['test']})" for row in skipped_rows)
            clauses.append(
                f"{skip_named} {'names a test that this host skips' if len(skipped_rows) == 1 else 'name tests that this host skips'}"
            )
        return {
            "id": QUESTION_ID,
            "kind": "plan_defect",
            "category": "technical",
            "delegable": True,
            "convention_ref": "",
            "question": (
                "; ".join(clauses)
                + f". Should {', '.join(ids)} be updated so every guard names one existing test that passes on the "
                "original code (relabeling failing guards as test:, qualifying ambiguous guards, or replacing skipped guards)?"
            ),
            "why": (
                "AutoCode ran each guard's existing test on the original code before approval: "
                + "; ".join(row["detail"] for row in found)
                + ". The regression proof requires each guard to bind unambiguously to one test that passes on the "
                "original code."
            ),
            "options": [
                "Update each guard to bind unambiguously to a passing test (or test: for failing behavior)",
                "Replace each affected guard with an unambiguous test that runs and passes here",
            ],
            "proposed_default": "Update each guard to bind unambiguously to a passing test (or test: for failing behavior)",
        }
    if failed_rows:
        ids = list(dict.fromkeys(row["id"] for row in failed_rows))
        named = ", ".join(f"{row['id']} (guard: {row['test']})" for row in failed_rows)
        return {
            "id": QUESTION_ID,
            "kind": "plan_defect",
            "category": "technical",
            "delegable": True,
            "convention_ref": "",
            "question": (
                f"{named} {'names a test that fails' if len(failed_rows) == 1 else 'name tests that fail'} on the original "
                f"code, so the behavior does not work yet. Should {', '.join(ids)} be a test: criterion for behavior "
                "the change adds, or guard a test that passes on the original code?"
            ),
            "why": (
                "AutoCode ran each guard's existing test on the original code before approval: "
                + "; ".join(row["detail"] for row in failed_rows)
                + ". The regression proof requires a guard's test to pass on the original code, so the plan as "
                "written cannot be proven."
            ),
            "options": [
                "Make it a test: criterion for behavior the change adds",
                "Guard a test that passes on the original code",
            ],
            "proposed_default": "Make it a test: criterion for behavior the change adds",
        }
    if ambiguous_rows:
        ids = list(dict.fromkeys(row["id"] for row in ambiguous_rows))
        named = ", ".join(f"{row['id']} (guard: {row['test']})" for row in ambiguous_rows)
        return {
            "id": QUESTION_ID,
            "kind": "plan_defect",
            "category": "technical",
            "delegable": True,
            "convention_ref": "",
            "question": (
                f"{named} {'matches' if len(ambiguous_rows) == 1 else 'match'} more than one existing test on the "
                f"original code, so the proof cannot bind {'it' if len(ambiguous_rows) == 1 else 'them'} unambiguously. "
                f"Should {', '.join(ids)} qualify each guard with its exact passing test path?"
            ),
            "why": (
                "AutoCode ran each guard's existing test on the original code before approval: "
                + "; ".join(row["detail"] for row in ambiguous_rows)
                + ". An ambiguous bare guard name cannot bind to one test in the regression proof, so qualify it "
                "with a passing test ID above (or use test: if none pass on the original code)."
            ),
            "options": [
                "Qualify each guard with its exact passing test path",
                "Guard a different unambiguous test",
            ],
            "proposed_default": "Qualify each guard with its exact passing test path",
        }
    ids = list(dict.fromkeys(row["id"] for row in found))
    named = ", ".join(f"{row['id']} (guard: {row['test']})" for row in found)
    return {
        "id": QUESTION_ID,
        "kind": "plan_defect",
        "category": "technical",
        "delegable": True,
        "convention_ref": "",
        "question": (
            f"{named} {'names a test that this host skips' if len(found) == 1 else 'name tests that this host skips'}, "
            f"so the proof cannot show it here. Should {', '.join(ids)} guard a test that runs on this host, or "
            "should the plan say the behavior cannot be proven on this host?"
        ),
        "why": (
            "AutoCode ran each guard's existing test on the original code before approval: "
            + "; ".join(row["detail"] for row in found)
            + ". A skipped test is no evidence, so the regression proof cannot pass for it on this host."
        ),
        "options": [
            "Guard a test that runs on this host",
            "Say in the plan that this host cannot prove it",
        ],
        "proposed_default": "Guard a test that runs on this host",
    }


def defect(state: RunState, body):
    """The plan-defect question for guards the original code contradicts, or None."""
    found = observe(state, body)
    return question(found) if found else None


def clear() -> None:
    """Forget cached observations (tests)."""
    _ANSWERS.clear()
