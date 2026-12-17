"""Send a refused in-place test change back to plan review with the tests it replaces (#2748 follow-up).

A plan may name the original tests its fix replaces (autocode_superseded_tests). When the Planner leaves that
list empty and the Builder changes such a test where it stands, the original-test gate correctly refuses the
Tester's PASS. Before this module the run then paused, and the Investigator could only tell the person that a
plan revision was needed: a stop about AutoCode's own gate. Live Kilo runs with GLM 5.3 (tmp-superseded-mixed,
2026-11-05) stopped there twice, while the delivered code was correct.

Now the runner builds that revision itself, once, as the acceptance-tests correction does for a test: case
that already passes. It qualifies only when the refusal is exactly this conflict:

- the plan is approved and has a ``test:`` criterion, so the regression proof still requires a new test that
  fails on the original code and passes on the fix;
- the candidate suite passed, and the original suite ended on its own with complete per-test results,
  nothing uncollected and at least one failure;
- every failing original test is defined in exactly one original test file the change edited (or one left
  as it was beside a golden file or snapshot the change rewrote, superseded_tests.edited), and the approved
  plan does not list it already;
- the runner has not sent that test back before in this run.

The draft adds each failing test to the ``supersedes`` list of a ``test:`` criterion: the first whose named
test the changed file now defines (the replacement sits beside the old test), else the first ``test:``
criterion. The Plan Reviewer reviews the draft, the approval screen shows each entry as "Replaces existing
test", and approval binds to it as to any plan. Anything else, or a second refusal of the same test, keeps the
existing pause.

A guard the change itself alters is the same conflict seen earlier, by the regression proof (2026-11-14). A
plan may guard an existing test whose expected text the change must rewrite: a golden file the test reads, or
the assertion itself. With the change's test files that test fails on the original code, so the proof refuses
the guard ("describes behavior the fix restores"), and a real run then spent a Tester, a Completion Reviewer and
a Resolver to ask the person "How should AC5 be classified?". Whether a named test must fail first or pass
before and after is how the runner proves a criterion, not what the person agreed to (autocode_test_cases.proof),
so ``relabel_guards`` builds that revision too, once, before the review stage launches: the criterion becomes
``test:`` and supersedes the original test it names. It qualifies only when the plan is approved, the proof
failed for nothing but such guards, and each failing test is one that exactly one original test file defines
and the plan does not list. The Plan Reviewer and the approval screen see it as above.

Pure apart from reading the edited test files, except ``send_back`` and ``relabel_guards``, which install the
draft (the runner's rejection path, autocode.reject_completed_stage, calls the first; the review stages'
dispatch, autocode_completion_result.before_review, the second).
State: ``superseded_corrections`` (the tests sent back, with the contract revision and receipt).
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contracts
    from . import autocode_protected_store as store
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_test_cases as test_cases
except ImportError:
    import autocode_contract_identity as contracts
    import autocode_protected_store as store
    import autocode_superseded_tests as superseded_tests
    import autocode_test_cases as test_cases

# A runner-built draft (autocode_goal_lifecycle.UNAUTHORED_DRAFTS); plan review and approval still follow.
ORIGIN = "superseded_tests_correction"
KEY = "superseded_corrections"  # spelled out where the state is typed (autocode_run_state)


def _test_name(test_id: str, file: str) -> str:
    """The test's own name in a runner's id, as ``supersedes`` names it for ``file``."""
    test_id = superseded_tests.project_kinds.strip_test_parameters(test_id)
    if "::" in test_id:
        rest = test_id.split("::", 1)[1]
        return rest.split("/", 1)[0] if file.endswith(".go") else superseded_tests.own_names(rest)[0]
    return test_id.rsplit(".", 1)[-1]


def _entry(test_id: str, changed) -> dict | None:
    """The one changed original file and test name a failing id is, or None when it is not exactly one."""
    found = []
    for file in changed:
        name = _test_name(test_id, file)
        if name and superseded_tests.matches({"file": file, "test": name}, test_id):
            found.append({"file": file, "test": name})
    unique = {(row["file"], row["test"]) for row in found}
    return found[0] if len(unique) == 1 else None


def _sent(state: RunState) -> set[tuple[str, str]]:
    return {
        (str(row.get("file")), str(row.get("test")))
        for record in state.get("superseded_corrections") or []
        if isinstance(record, dict)
        for row in record.get("tests") or []
        if isinstance(row, dict)
    }


def _criterion(body: dict, file: str, workspace) -> str | None:
    """The ``test:`` criterion that takes an entry for ``file``: the first whose named test that file defines."""
    cases = [case for case in test_cases.plan_cases(body) if case.get("kind") != "preserve"]
    if not cases:
        return None
    try:
        text = (Path(workspace) / file).read_text(errors="replace")
    except OSError:
        text = ""
    for case in cases:
        name = case.get("test_name")
        if name and re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text):
            return case["id"]
    return cases[0]["id"]


def proposal(state: RunState, receipt, workspace) -> dict | None:
    """The corrected draft for a refused original gate, or None when the refusal is not that conflict.

    Returns ``body`` (the approved plan with the entries added), ``changes`` (declared for plan review) and
    ``tests`` (the entries, each with its criterion).
    """
    if not isinstance(receipt, dict) or receipt.get("verdict") != "FAIL" or not contracts.approved(state):
        return None
    candidate, original = receipt.get("candidate"), receipt.get("original")
    if (
        not isinstance(candidate, dict)
        or candidate.get("exit_code") != 0
        or candidate.get("error")
        or candidate.get("timed_out")
    ):
        return None
    changed = [str(name) for name in receipt.get("changed_tests") or []]
    failed = ((original or {}).get("results") or {}).get("failed") if isinstance(original, dict) else None
    if not changed or not isinstance(failed, list) or not failed:
        return None
    listed = superseded_tests.approved(state)
    entries = []
    for test_id in failed:
        if not isinstance(test_id, str) or any(superseded_tests.matches(row, test_id) for row in listed):
            continue
        entry = _entry(test_id, changed) or _reads_changed(state, test_id, changed)
        if entry is None:
            return None
        if entry not in entries:
            entries.append(entry)
    sent = _sent(state)
    if not entries or any((row["file"], row["test"]) in sent for row in entries):
        return None
    # Every failure must be one listed test in an edited file, the gate's own rule for accepting the run.
    if not superseded_tests.excused(original, [*listed, *entries], changed):
        return None
    body = copy.deepcopy((state.get("goal_contract") or {}).get("body") or {})
    rows = {row.get("id"): row for row in body.get("acceptance_criteria") or [] if isinstance(row, dict)}
    tests = []
    for entry in entries:
        criterion = _criterion(body, entry["file"], workspace)
        if criterion is None:
            return None
        rows[criterion].setdefault(superseded_tests.KEY, []).append(dict(entry))
        tests.append({"criterion": criterion, **entry})
    try:
        superseded_tests.validate(state, body.get("acceptance_criteria"))
    except (ValueError, OSError):
        return None
    changes = [
        {
            "item": row["criterion"],
            "change": "reworded",
            "basis": "runner_proof",
            "answer_id": "",
            "replacement": (
                f"supersedes {row['file']}::{row['test']} (the change edited this original test and the original "
                "gate saw it fail while the changed suite passed; review whether it asserts the behavior this "
                "criterion changes, and remove the entry if it does not)"
            ),
        }
        for row in tests
    ]
    return {"body": body, "changes": changes, "tests": tests}


def send_back(state: RunState, record, error) -> bool:
    """Install the corrected draft for an original-gate refusal of a Tester report and begin plan review.

    False, leaving the state as it was, for any other error, or when the draft cannot be installed.
    """
    if record.get("stage") not in ("tester", "review_checkpoint"):
        return False
    try:
        from . import autocode_goal_lifecycle as lifecycle
        from . import autocode_planning_cycle as planning_cycle
    except ImportError:
        import autocode_goal_lifecycle as lifecycle
        import autocode_planning_cycle as planning_cycle
    found = proposal(state, getattr(error, "receipt", None), state.get("workspace") or ".")
    if found is None:
        return False
    candidate = copy.deepcopy(state)
    candidate.pop("pending_report_repair", None)  # a revised plan, not a repaired report, settles this refusal
    candidate.setdefault("superseded_corrections", []).append(
        {
            "contract_revision": (state.get("goal_contract") or {}).get("revision"),
            "tests": found["tests"],
            "receipt": (error.receipt or {}).get("receipt"),
            "output": record.get("output"),
        }
    )
    try:
        lifecycle.install_draft(
            candidate, found["body"], origin=ORIGIN, changes=found["changes"], record=record, queue_human=False
        )
    except ValueError:
        return False
    planning_cycle.start(candidate)
    cast(dict, state).clear()
    state.update(candidate)
    return True


# The regression proof's words for a guard whose test fails on the original code (autocode_regression.CHANGED_GUARD).
_CHANGED_GUARD = "has a test that fails on the original code"
_REVIEWS = ("tester", "review_checkpoint", "review_completion")


def _original(test_id: str, files: dict, root) -> dict | None:
    """The one original test file that defines the test a runner's id names, with that name, or None."""
    found = []
    for file, value in files.items():
        name = _test_name(test_id, file) if "symlink" not in value else ""
        if not name or not superseded_tests.matches({"file": file, "test": name}, test_id):
            continue
        try:
            text = (root / file).read_text(errors="replace")
        except OSError:
            continue
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text):
            found.append({"file": file, "test": name})
    return found[0] if len(found) == 1 else None


def _reads_changed(state: RunState, test_id: str, changed) -> dict | None:
    """The original test a failing id names when the change edits not its file but a file it may read
    (superseded_tests.edited): a golden file or a snapshot rewritten for the new behavior, the test left as it was."""
    record = (state.get("settings") or {}).get("protected_tests") or {}
    files = record.get("files") or {}
    try:
        with store.opened(record, state.get("workspace") or ".") as root:
            entry = _original(test_id, files, root)
    except (ValueError, OSError, KeyError):
        return None
    return entry if entry is not None and superseded_tests.edited(entry, changed) else None


def guard_proposal(state: RunState) -> dict | None:
    """The corrected draft for a proof that failed only for guards the change alters, or None.

    Returns ``body`` (the approved plan with each such guard a ``test:`` criterion that supersedes its original
    test), ``changes`` (declared for plan review) and ``tests`` (the entries, each with its criterion).
    """
    proof = state.get("regression_proof") or {}
    guards = proof.get("changed_guards")
    failures = proof.get("failures") or []
    if (
        proof.get("verdict") != "FAIL"
        or proof.get("unverified")
        or not isinstance(guards, list)
        or not guards
        or len(failures) != len(guards)
        or not all(_CHANGED_GUARD in str(failure) for failure in failures)
    ):
        return None
    try:
        if not contracts.approved(state):
            return None
    except (KeyError, TypeError):
        return None  # a contract that was never sealed approves nothing
    record = (state.get("settings") or {}).get("protected_tests") or {}
    files = record.get("files") or {}
    if not files:
        return None
    body = copy.deepcopy((state.get("goal_contract") or {}).get("body") or {})
    rows = {row.get("id"): row for row in body.get("acceptance_criteria") or [] if isinstance(row, dict)}
    listed, sent, tests = superseded_tests.approved(state), _sent(state), []
    try:
        with store.opened(record, state.get("workspace") or ".") as root:
            for guard in guards:
                row = rows.get(guard.get("id"))
                method = str((row or {}).get("verification_method") or "").strip()
                if row is None or test_cases.mark(method) != test_cases.GUARD_MARK or not guard.get("tests"):
                    return None
                entries = [
                    entry for test_id in guard["tests"] if (entry := _original(str(test_id), files, root)) is not None
                ]
                if len(entries) != len(guard["tests"]):
                    return None
                row["verification_method"] = test_cases.MARK + method[len(test_cases.GUARD_MARK) :]
                for entry in entries:
                    if (entry["file"], entry["test"]) in sent or entry in listed:
                        return None
                    if entry not in row.setdefault(superseded_tests.KEY, []):
                        row[superseded_tests.KEY].append(dict(entry))
                        tests.append({"criterion": row["id"], **entry})
        superseded_tests.validate(state, body.get("acceptance_criteria"))
    except (ValueError, OSError):
        return None
    changes = [
        {
            "item": row["criterion"],
            "change": "reworded",
            "basis": "runner_proof",
            "answer_id": "",
            "replacement": (
                f"test: instead of guard:, superseding {row['file']}::{row['test']} (with the change's test files "
                "this original test fails on the original code and passes with the change, so the change alters "
                "what it expects; review whether this criterion's behavior is meant to change, and reword the "
                "criterion if it is not)"
            ),
        }
        for row in tests
    ]
    return {"body": body, "changes": changes, "tests": tests} if tests else None


_DELETED_PREFIX = "Existing test files were deleted: "
_REMOVED_PREFIX = "Existing tests were removed: "
_DISAPPEARED_PREFIX = (
    "Tests that pass on base did not pass on the candidate (skipped, deselected, renamed or missing): "
)
_PRESERVE_CASE_RE = re.compile(r"^Preserve case ([A-Za-z0-9_-]+):")


def _same_original_location(entry: dict[str, str], tid: str, disappeared: list[str]) -> bool:
    """Whether candidate test ``tid`` still lives in the removed original file/package ``entry``."""
    if tid in disappeared:
        return True
    entry_file = str(entry.get("file") or "")
    if entry_file.endswith(".go") and str(PurePosixPath(entry_file).parent) in ("", "."):
        orig_pkgs = {d.split("::", 1)[0] for d in disappeared if "::" in d and superseded_tests.matches(entry, d)}
        if not orig_pkgs or "::" not in tid:
            return True
        return tid.split("::", 1)[0] in orig_pkgs
    return superseded_tests.matches(entry, tid)


def _base_regression_results(proof: dict) -> dict | None:
    """Per-test results of ``regression_on_base`` from ``proof`` or its saved verification receipt."""
    check = (proof.get("checks") or {}).get("regression_on_base")
    if isinstance(check, dict) and isinstance(check.get("results"), dict):
        return check["results"]
    path = proof.get("path")
    if isinstance(path, str) and path:
        try:
            saved = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            return None
        saved_check = (saved.get("checks") or {}).get("regression_on_base")
        if isinstance(saved_check, dict) and isinstance(saved_check.get("results"), dict):
            return saved_check["results"]
    return None


def _relabelable_moved_tests(proof: dict, *, preserve_only: bool) -> set[str]:
    """Tests proven to fail-to-pass (or, on a preserve-only plan, uncollected on base and not skipped)."""
    eligible = set(proof.get("fail_to_pass") or ())
    if not preserve_only:
        return eligible
    base_results = _base_regression_results(proof)
    if not isinstance(base_results, dict) or not base_results.get("collection_errors"):
        return eligible
    observed = (
        set(base_results.get("passed") or ())
        | set(base_results.get("failed") or ())
        | set(base_results.get("skipped") or ())
    )
    return eligible | (set(proof.get("not_run_on_base") or ()) - observed)


def _removed_tests_proposal(state: RunState) -> dict | None:
    """Build a ``supersedes`` draft when a proof failed only because the change removed original tests the plan
    does not list: a deleted or moved test file, or a test taken out of a file that stays (#4601).

    A test counts as removed only when the one original file that defined it no longer defines it, or is gone;
    a test still defined there but skipped or deselected keeps the proof's failure.
    """
    proof = state.get("regression_proof") or {}
    failures = [str(f) for f in (proof.get("failures") or [])]
    if proof.get("verdict") != "FAIL" or proof.get("unverified") or not failures:
        return None
    try:
        if not contracts.approved(state):
            return None
    except (KeyError, TypeError):
        return None
    record = (state.get("settings") or {}).get("protected_tests") or {}
    files = record.get("files") or {}
    workspace = Path(state.get("workspace") or ".")
    if not files:
        return None
    deleted_paths: list[str] = []
    disappeared: list[str] = []
    removed: list[str] = []
    relabel_ids: list[str] = []
    for failure in failures:
        if failure.startswith(_DELETED_PREFIX):
            deleted_paths.extend(p.strip() for p in failure[len(_DELETED_PREFIX) :].split(",") if p.strip())
        elif failure.startswith(_REMOVED_PREFIX):
            removed.extend(t.strip() for t in failure[len(_REMOVED_PREFIX) :].split(",") if t.strip())
        elif failure.startswith(_DISAPPEARED_PREFIX):
            disappeared.extend(t.strip() for t in failure[len(_DISAPPEARED_PREFIX) :].split(",") if t.strip())
        elif m := _PRESERVE_CASE_RE.match(failure):
            relabel_ids.append(m.group(1))
        else:
            return None
    if not (deleted_paths or disappeared) or any(
        p not in files or "symlink" in files[p] or (workspace / p).exists() for p in deleted_paths
    ):
        return None
    body = copy.deepcopy((state.get("goal_contract") or {}).get("body") or {})
    rows = {row.get("id"): row for row in body.get("acceptance_criteria") or [] if isinstance(row, dict)}
    listed, sent = superseded_tests.approved(state, retired=True), _sent(state)
    entries: list[dict[str, str]] = []
    try:
        for path in deleted_paths:
            evidence = (proof.get("deleted_test_ids") or {}).get(path) or {}
            if evidence.get("sha256") != files[path].get("sha256"):
                return None
            names = dict.fromkeys(_test_name(tid, path) for tid in evidence.get("tests") or [])
            if not names:
                return None
            for name in names:
                entry = {"file": path, "test": name}
                if any(row["file"] == path and row["test"] == name for row in listed):
                    continue
                if (path, name) in sent:
                    return None
                if entry not in entries:
                    entries.append(entry)

        def explained(test_id):
            return any(superseded_tests.matches(entry, test_id) for entry in [*listed, *entries])

        if unexplained := [tid for tid in disappeared if not explained(tid)]:
            with store.opened(record, workspace) as root:
                for test_id in unexplained:
                    original = _original(test_id, files, root)
                    if original is None or (original["file"], original["test"]) in sent:
                        return None
                    current = workspace / original["file"]
                    if current.is_file() and original["test"] in superseded_tests.declared_names(
                        original["file"], current.read_text(errors="replace")
                    ):
                        return None  # still defined: skipped or deselected, not removed
                    if not explained(test_id) and original not in entries:
                        entries.append(original)
        if not entries or any(not explained(test_id) for test_id in [*disappeared, *removed]):
            return None

        # A moved test that kept its function name in a new file or package can still sit on a guard:
        # criterion because autocode_regression matched it at its new location via not_run_on_base without
        # emitting a "Preserve case" failure. Relabel those moved guards from the proof's own observations
        # before kept_and_replaced validation.
        relabel_ids = list(dict.fromkeys(relabel_ids))
        planned_cases = test_cases.plan_cases(body)
        preserve_only = not any(case.get("kind") != "preserve" for case in planned_cases)
        case_tests = proof.get("case_tests") or {}
        relabelable = _relabelable_moved_tests(proof, preserve_only=preserve_only)
        entry_owners: dict[tuple[str, str], str] = {}
        for case in planned_cases:
            if case.get("kind") != "preserve":
                continue
            cid = str(case.get("id") or "")
            guard_names = [str(n) for n in (case.get("test_name"), case.get("native_name"), case.get("title")) if n]
            colliding = [
                entry
                for entry in entries
                if any(superseded_tests._names_the_test(g, entry["test"]) for g in guard_names)
            ]
            if not colliding:
                continue
            if cid in relabel_ids:
                for entry in colliding:
                    entry_owners.setdefault((entry["file"], entry["test"]), cid)
                continue
            matched = [str(tid) for tid in (case_tests.get(cid) or []) if isinstance(tid, str)]
            if not matched or any(_same_original_location(e, tid, disappeared) for e in colliding for tid in matched):
                continue
            if all(tid in relabelable for tid in matched):
                relabel_ids.append(cid)
                for entry in colliding:
                    entry_owners.setdefault((entry["file"], entry["test"]), cid)

        if body.get("task_kind") == "bugfix" and relabel_ids:
            return None  # A bugfix guard must not be silently turned into a new-behavior test without changed_guards.
        for cid in relabel_ids:
            row = rows.get(cid)
            method = str((row or {}).get("verification_method") or "").strip()
            if row is None or test_cases.mark(method) != test_cases.GUARD_MARK:
                return None
            row["verification_method"] = test_cases.MARK + method[len(test_cases.GUARD_MARK) :]

        target_cases = [case for case in test_cases.plan_cases(body) if case.get("kind") != "preserve"]
        # A plan with no test: criterion changes no behavior; its first criterion takes the entries (may_supersede).
        target_id = target_cases[0]["id"] if target_cases else next(iter(rows), None)
        if target_id is None:
            return None
        tests = []
        for entry in entries:
            owner_id = entry_owners.get((entry["file"], entry["test"])) or target_id
            if entry not in rows[owner_id].setdefault(superseded_tests.KEY, []):
                rows[owner_id][superseded_tests.KEY].append(dict(entry))
                tests.append({"criterion": owner_id, **entry})
        superseded_tests.validate(state, body.get("acceptance_criteria"))
    except (ValueError, OSError):
        return None
    if not tests:
        return None
    changes = [
        {
            "item": cid,
            "change": "reworded",
            "basis": "runner_proof",
            "answer_id": "",
            "replacement": "test: instead of guard: for the moved or replacement test criterion",
        }
        for cid in relabel_ids
    ] + [
        {
            "item": row["criterion"],
            "change": "reworded",
            "basis": "runner_proof",
            "answer_id": "",
            "replacement": (
                f"supersedes {row['file']}::{row['test']} (the change removed this original test, or moved or "
                f"deleted {row['file']}; review whether this criterion replaces that original test)"
            ),
        }
        for row in tests
    ]
    return {"body": body, "changes": changes, "tests": tests}


def relabel_guards(state: RunState, stage, revision) -> bool:
    """Install the corrected draft for a proof that refused only guards the change alters, and begin plan review.

    Called before a review stage launches, after its proof ran; ``revision()`` is the current source's, which
    the proof must be of. False, leaving the state as it was, when the proof is not that conflict or the draft
    cannot be installed.
    """
    if stage not in _REVIEWS:
        return False
    try:
        from . import autocode_goal_lifecycle as lifecycle
        from . import autocode_planning_cycle as planning_cycle
    except ImportError:
        import autocode_goal_lifecycle as lifecycle
        import autocode_planning_cycle as planning_cycle
    found = guard_proposal(state) or _removed_tests_proposal(state)
    if found is None or (state.get("regression_proof") or {}).get("source_revision") != revision():
        return False
    candidate = copy.deepcopy(state)
    candidate.setdefault("superseded_corrections", []).append(
        {
            "contract_revision": (state.get("goal_contract") or {}).get("revision"),
            "tests": found["tests"],
            "receipt": (state.get("regression_proof") or {}).get("path"),
            "output": None,
        }
    )
    try:
        lifecycle.install_draft(
            candidate, found["body"], origin=ORIGIN, changes=found["changes"], record=None, queue_human=False
        )
    except ValueError:
        return False
    planning_cycle.start(candidate)
    cast(dict, state).clear()
    state.update(candidate)
    return True
