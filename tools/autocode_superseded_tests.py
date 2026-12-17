"""Original tests an approved plan replaces because they assert the behavior being fixed (#2748).

A bug fix often meets an existing test that pins the bug (``shipping_fee(5000) == 499``). The original-test
gate (autocode_protected_oracles.replay) re-runs the changed original tests against the fix, so that one assertion
can never pass, and the run used to stop and ask the person for a hand-built gate revision.

An approved criterion may now name the original tests it replaces in ``supersedes``: each entry is the
protected test file and the test's own name (``{"file": "tests/test_shipping.py", "test":
"test_fifty_dollar_order_pays_standard_fee"}``). The plan approval covers that list, the approval screen shows
it, and only a ``test:`` criterion may carry one, so the regression proof still requires its new test to fail
on the original code and pass on the fix; a plan with no ``test:`` criterion may list tests it only removes or
renames (``may_supersede``). The changed original tests still all run: the result is accepted only when
the run reported complete per-test results and every failure is one of the listed tests in a file the change
edited, or beside a golden file or snapshot it rewrote (``edited``). Any other failing original test, a crash, a
timeout or an unattributed runner keeps the gate closed.

Pure functions over run state and runner receipts. Depends only on lower-level helpers.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contracts
    from . import autocode_project_kinds as project_kinds
    from . import autocode_protected_store as store
    from . import autocode_test_cases as test_cases
    from . import autocode_util as util
except ImportError:
    import autocode_contract_identity as contracts
    import autocode_project_kinds as project_kinds
    import autocode_protected_store as store
    import autocode_test_cases as test_cases
    import autocode_util as util

KEY = "supersedes"


def _proven_by_test(row) -> bool:
    return isinstance(row, dict) and test_cases.mark(row.get("verification_method")) == test_cases.MARK


def may_supersede(row, criteria) -> bool:
    """Whether a criterion may list original tests in ``supersedes``.

    A ``test:`` criterion may: its new test fails on the original code and passes with the change. So may any
    criterion of a plan with no ``test:`` criterion (#4601): that plan changes no behavior, so a test it lists
    is only removed or renamed, and its original still has to pass against the change (``approved``).
    """
    return _proven_by_test(row) or not any(_proven_by_test(other) for other in criteria or [])


def _entries(body, retired=True) -> list[dict]:
    rows = body.get("acceptance_criteria") if isinstance(body, dict) else None
    found = []
    for row in rows or []:
        if not isinstance(row, dict) or not (retired or _proven_by_test(row)):
            continue
        for entry in row.get(KEY) or []:
            if isinstance(entry, dict):
                found.append({"criterion": row.get("id"), "file": entry.get("file"), "test": entry.get("test")})
    return found


def approved(state: RunState, *, retired: bool = False) -> list[dict]:
    """The superseded original tests of the approved plan; none before approval.

    These are the tests on ``test:`` criteria, whose assertions the change may alter, so the original-test
    gate may see them fail. ``retired`` adds the tests a plan without one only removes or renames.
    """
    if not contracts.approved(state):
        return []
    return _entries((state.get("goal_contract") or {}).get("body"), retired)


def _defines(text: str, name: str) -> bool:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text) is not None
    return name in text  # a node:test or Vitest name is a string, such as 'fifty dollars ships free'


def _twice(name: str, test: str) -> str:
    """The one refusal text for an original test listed on more than one criterion (#4220)."""
    return f"{name}::{test} is superseded twice; list it on one criterion"


def superseded_twice(criteria) -> str | None:
    """The first original test listed on more than one criterion, as ``validate`` refuses it (#4220).

    A pure function of the plan's criteria, so ``autocode report-check`` catches the listing error before the
    draft is submitted and the runner pays a full re-draft. ``validate`` reads the same refusal text; its file
    and test-name checks need the run's protected-test inventory, which a pre-submit draft does not carry, so
    only this listing rule is projected here.
    """
    seen: set[tuple[str, str]] = set()
    for row in criteria or []:
        if not isinstance(row, dict):
            continue
        for entry in row.get(KEY) or []:
            if not isinstance(entry, dict):
                continue
            name, test = str(entry.get("file") or ""), str(entry.get("test") or "")
            if (name, test) in seen:
                return _twice(name, test)
            seen.add((name, test))
    return None


def _names_the_test(name: str, test: str) -> bool:
    """A guard's test name or title names ``test`` itself or by a path that ends with it."""
    return name == test or any(name.endswith(mark + test) for mark in ("::", ".", "/", " ", "#"))


def guard_targets_entry(entry: dict, guard_name: str) -> bool:
    """Whether a guard declaration ``guard_name`` conflicts with superseded original test ``entry``.

    An unqualified name (or class-only prefix) conflicts whenever it names ``entry['test']``. When
    ``guard_name`` explicitly names a file or Go package via ``::``, it conflicts only when it matches
    ``entry``, so a guard pinned to a test's new file or package does not conflict with retiring the old one.
    """
    test = str(entry.get("test") or "").strip()
    name = project_kinds.strip_test_parameters(str(guard_name or "").strip())
    if not test or not name or not _names_the_test(name, test):
        return False
    if "::" in name:
        container = name.split("::", 1)[0].strip()
        entry_file = str(entry.get("file") or "")
        if (
            "/" in container
            or PurePosixPath(container).suffix in project_kinds.CODE_SUFFIXES
            or (entry_file.endswith(".go") and bool(container))
        ):
            return matches(entry, name)
    return True


def kept_and_replaced(criteria) -> str | None:
    """The first original test one criterion replaces (``supersedes``) while a ``guard:`` keeps it (#4363).

    The plan both lets the Builder rewrite or remove the test and asks the proof to show it still passes
    unchanged; a Plan Reviewer named this as a non-blocking note, and the plan went to the person with
    "Replaces existing test" on two tests it also guarded. The fix is the Planner's, so this is a refusal of
    the draft, never a question. Pure, so ``autocode report-check`` catches it before the draft is submitted.
    """
    rows = [row for row in criteria or [] if isinstance(row, dict)]
    guards = [
        (case["id"], name)
        for case in test_cases.plan_cases({"acceptance_criteria": rows})
        if case.get("kind") == "preserve"
        for name in (case.get("test_name"), case.get("native_name"), case.get("title"))
        if name
    ]
    for row in rows:
        for entry in row.get(KEY) or []:
            if not isinstance(entry, dict):
                continue
            test = str(entry.get("test") or "").strip()
            for guard, name in guards:
                if test and guard_targets_entry(entry, str(name)):
                    return (
                        f"Criterion {row.get('id')} supersedes {entry.get('file')}::{test}, but guard {guard} keeps it "
                        f"passing unchanged; a test the plan keeps is not replaced: drop it from {row.get('id')}'s "
                        f"supersedes, or drop guard {guard} if the test's assertion must change"
                    )
    return None


def validate(state: RunState, criteria) -> None:
    """Refuse a draft whose ``supersedes`` cannot name exactly one original test.

    Each entry sits on a ``test:`` criterion, names a regular file of this run's original-test binding, and a
    test name that file's original bytes define. A name another original file in the same directory defines
    too is refused: a Go package's results name the package, not the file, so it could not be told apart.
    """
    rows = [row for row in criteria or [] if isinstance(row, dict) and row.get(KEY)]
    if not rows:
        return
    if refused := kept_and_replaced(criteria):
        raise ValueError(refused)
    record = (state.get("settings") or {}).get("protected_tests") or {}
    files = record.get("files") or {}
    if not files:
        raise ValueError(
            "supersedes names original tests, but this run has no original-test gate to supersede; leave it empty"
        )
    seen = set()
    wanted = []
    for row in rows:
        if not may_supersede(row, criteria):
            test_ids = [str(other["id"]) for other in criteria if _proven_by_test(other) and other.get("id")]
            raise ValueError(
                f"Criterion {row.get('id')} supersedes an original test but is not proven by a test: criterion; "
                "only a new test that fails on the original code and passes with the change may replace one; "
                f"move its `supersedes` entries onto `test:` criterion {', '.join(test_ids)} and leave "
                f"`supersedes: []` on {row.get('id')}"
            )
        for entry in row[KEY]:
            name, test = str(entry.get("file") or ""), str(entry.get("test") or "")
            if not test.strip() or "\n" in test or test != test.strip():
                raise ValueError(f"Criterion {row.get('id')} supersedes a test without a single-line test name")
            value = files.get(name)
            if not isinstance(value, dict) or "symlink" in value:
                raise ValueError(
                    f"Criterion {row.get('id')} supersedes {name}::{test}, but {name!r} is not an original test file "
                    "of this run; name the file exactly as the protected-test inventory lists it"
                )
            if (name, test) in seen:
                raise ValueError(_twice(name, test))
            seen.add((name, test))
            wanted.append((row.get("id"), name, test))
    with store.opened(record, state.get("workspace") or ".") as root:
        for criterion, name, test in wanted:
            if not _defines((root / name).read_text(errors="replace"), test):
                raise ValueError(
                    f"Criterion {criterion} supersedes {name}::{test}, but the original {name} does not define {test!r}"
                )
            directory = PurePosixPath(name).parent
            for other, value in files.items():
                if (
                    other != name
                    and "symlink" not in value
                    and PurePosixPath(other).parent == directory
                    and _defines((root / other).read_text(errors="replace"), test)
                ):
                    raise ValueError(
                        f"Criterion {criterion} supersedes {name}::{test}, but the original {other} defines "
                        f"{test!r} too, so its results could not be told apart"
                    )


def _same_file(container: str, name: str) -> bool:
    """A runner's file container (relative to the project or to a package run's directory) is ``name``."""
    container = container.strip().removeprefix("./")
    return bool(container) and (container == name or name.endswith("/" + container))


def own_names(rest: str) -> tuple[str, ...]:
    """The names a test may have by itself in the part of a runner's id after its file: the last of
    ``suite::title`` (pytest, node:test, Minitest) and of ``group > title`` (Vitest, Jest, Mocha)."""
    last = rest.rsplit("::", 1)[-1]
    names = [last.rsplit(" > ", 1)[-1], last]
    if spec := re.match(r"^test_\d+_(.+)$", last):
        names.insert(0, spec.group(1))
    return tuple(dict.fromkeys(names))


def _dotted(container: str) -> bool:
    """A runner's container that is a dotted module name (``tests.test_shipping.Shipping``), not a file path."""
    return not container.endswith(".py") and re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", container) is not None


def matches(entry: dict, test_id: str) -> bool:
    """Whether a runner's test id is the superseded test, or one of its parameter sets or Go subtests.

    An RSpec id is the file and the example's full description, its groups' descriptions and then its own
    (autocode_rspec_tests), so the test's name is that description or its last words."""
    name, test = str(entry.get("file") or ""), str(entry.get("test") or "")
    if not name or not test:
        return False
    test_id = project_kinds.strip_test_parameters(test_id)
    if "::" in test_id and name.endswith(".py") and _dotted(test_id.split("::", 1)[0]):
        # pytest's JUnit report names a case by its dotted classname (autocode_python_tests.pytest_case_names):
        # tests.test_shipping.Shipping::test_x is the unittest id tests.test_shipping.Shipping.test_x.
        test_id = test_id.replace("::", ".")
    if "::" in test_id:
        container, rest = test_id.split("::", 1)
        if name.endswith(".go"):
            # Go names the package (an import path); the file's directory is its tail.
            directory = str(PurePosixPath(name).parent)
            package_ok = directory in ("", ".") or container == directory or container.endswith("/" + directory)
            return package_ok and (rest == test or rest.startswith(test + "/"))
        if _same_file(container, name):
            return test in own_names(rest) or (name.endswith(".rb") and rest.endswith(" " + test))
        if not name.endswith(".py") or "/" in container or container.endswith(".py"):
            return False
        # pytest names a test in a unittest class by its module and class, ``pkg.module.Class::test``
        # (its JUnit classname), not by its file: the same test as unittest's ``pkg.module.Class.test``.
        test_id = container + "." + rest.replace("::", ".")
    # unittest / pytest JUnit: package.module.Class.test_name or module.test_name
    if not name.endswith(".py") or not test_id.endswith("." + test):
        return False
    return project_kinds.python_module_matches(test_id[: -len(test) - 1], name)


def replaced(state: RunState, *, retired: bool = True):
    """Whether a runner's test id is a test the approved plan replaces, as a function of the id; None when
    the plan replaces none.

    Such a test may be renamed or removed with the change (owner decision, 2026-11-13): the regression proof
    does not count it among the tests that disappeared (autocode_verify_judgment.judge_suite). Every other
    original test must still be there and pass, and the original tests still run against the change, where
    only the tests of ``approved`` may fail (``excused``). Without ``retired``, only those.
    """
    try:
        entries = approved(state, retired=retired)
    except (KeyError, TypeError):
        return None  # a contract that was never sealed approves nothing

    def matches_approved(test_id, *, file=None):
        return any((file is None or entry["file"] == file) and matches(entry, test_id) for entry in entries)

    return matches_approved if entries else None


declared_names = project_kinds.declared_test_names
declared_ids = project_kinds.declared_test_ids


def edited(entry, changed) -> bool:
    """Whether the change edits a superseded test: its file, or a test file that holds no code.

    A test's expected text may live in a file it reads (a golden file, a snapshot, a fixture), and a change
    of behavior may then rewrite that file alone: ``tests/golden/report.txt`` for a test in
    ``tests/test_report.py``, ``src/__snapshots__/x.test.js.snap`` for one in ``src/x.test.js``. The original
    tests run with the original of every changed test file, so such a test fails there as one whose own file
    changed does. A real run that updated only a golden file stopped for the person (2026-11-14).
    ``changed`` names the changed files of the original-test inventory.
    """
    names = set(changed or ())
    return str(entry.get("file") or "") in names or any(
        PurePosixPath(name).suffix not in project_kinds.CODE_SUFFIXES for name in names
    )


def excused(row, entries, changed) -> list[str] | None:
    """The original run's failing test ids when each is a superseded test the change edits, else None.

    The run must have ended on its own with complete per-test results, nothing uncollected and at least one
    failure. A superseded test the change left alone (``edited``) is not excused: there it is not replaced.
    """
    entries = [entry for entry in entries or [] if edited(entry, changed)]
    if not entries or not isinstance(row, dict) or row.get("timed_out") or row.get("error"):
        return None
    if type(row.get("exit_code")) is not int or row["exit_code"] == 0:
        return None
    results = row.get("results")
    if not isinstance(results, dict) or results.get("complete") is not True:
        return None
    failed = results.get("failed")
    if (
        not isinstance(failed, list)
        or not failed
        or results.get("uncollected", results.get("collection_errors"))
        or type(results.get("total")) is not int
        or results["total"] <= 0
    ):
        return None
    if all(isinstance(test, str) and any(matches(entry, test) for entry in entries) for test in failed):
        return sorted(failed)
    return None


def proven_deleted_files(
    state: RunState,
    workspace: str | os.PathLike[str],
    revision: str,
    original_sha256: dict[str, str],
    *,
    retired: bool = True,
) -> set[str]:
    """Deleted test files whose removal passed proof on ``revision`` and is fully superseded by the approved plan."""
    proof = state.get("regression_proof") or {}
    if not isinstance(proof, dict) or proof.get("verdict") != "PASS" or proof.get("source_revision") != revision:
        return set()
    context = proof.get("execution_context")
    if (
        isinstance(context, dict)
        and "contract_identity" in context
        and context.get("contract_identity") != util.digest(state.get("goal_contract"))
    ):
        return set()
    replaced_fn = replaced(state, retired=retired)
    if not replaced_fn:
        return set()
    root = Path(workspace)
    return {
        name
        for name, evidence in (proof.get("deleted_test_ids") or {}).items()
        if isinstance(evidence, dict)
        and name in original_sha256
        and isinstance(evidence.get("sha256"), str)
        and evidence["sha256"] == original_sha256[name]
        and isinstance(evidence.get("tests"), list)
        and bool(evidence["tests"])
        and all(isinstance(tid, str) and replaced_fn(tid, file=name) for tid in evidence["tests"])
        and not os.path.lexists(root / name)
    }
