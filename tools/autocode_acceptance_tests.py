"""Spec-first runs (#1200): the Tester writes the acceptance tests before the Builder starts.

With ``settings.spec_first`` (autocode_requirements_review), the Builder never starts on approved cases
that nobody has written a test for. When an approved contract's next stage is the Builder or the
orchestrator and its due ``test:``/``guard:`` cases (autocode_test_cases.contract_cases) have no receipt,
``route`` sends the run to STAGE first (autocode_acceptance_tests_job): the Tester, on the Validator's
model with a session of its own, writes one test per case, and the runner requires each ``test:`` case
to fail and each ``guard:`` case to pass on today's code. The Builder then works with those files fixed:
an attempt that changes or deletes one is rejected and the file restored from the receipt's archive
(``check_untouched``). The final regression proof (autocode_regression) is unchanged.

A bug fix's cases are its Investigator's (autocode_test_cases.proof_cases): reproduction tests must
really fail and preserve tests pass, before the fix exists.

State key ``acceptance_tests``: receipts, receipt_history, redirected_from, pending_case_ids and optional
pending_test_bindings (contract hash + approved shared names, pinned when routing a new job). The job
writes receipts; ``route`` also pins pending_evidence_repair for a current independent missing-test review.
A qualified strengthening receipt fulfills that repair without resetting its existing rework allowance.
Read here and by the status view. Imports only the
shared helpers and the test-case policy, so the build loop, Autopilot and the job can all use it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import argparse
import contextlib
import difflib
import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    from . import autocode_acceptance_evidence_repair as evidence_repair
    from . import autocode_acceptance_test_repair as test_repair
    from . import autocode_project_kinds as project_kinds
    from . import autocode_protected_store as protected_store
    from . import autocode_test_cases as test_cases
    from . import autocode_util as util
    from .autocode_stray_writes import StrayWrites
except ImportError:
    import autocode_acceptance_evidence_repair as evidence_repair
    import autocode_acceptance_test_repair as test_repair
    import autocode_project_kinds as project_kinds
    import autocode_protected_store as protected_store
    import autocode_test_cases as test_cases
    import autocode_util as util
    from autocode_stray_writes import StrayWrites

STAGE = "write_acceptance_tests"
KEY: Final = "acceptance_tests"
CANDIDATE_FAIL_FIRST: Final = "passes candidate; fails original reference"
CANNOT_TEST_PREFIX: Final = (
    "Before any building, the Tester reported that the approved plan cannot be tested on this host: "
)
SETTING_BLIND: Final = "blind_tests"
BUILD_STAGES = ("builder", "orchestrator")


def verification_attempts(state: RunState) -> int:
    """Spent local checks, including archived ones; no model attempt or retry authority."""
    saved = state.get(KEY) or {}
    rows = [*(saved.get("verification_retries") or []), saved.get("verification_retry") or {}]
    return sum(
        row["attempts"]
        for row in rows
        if isinstance(row, dict) and type(row.get("attempts")) is int and row["attempts"] > 0
    )


def is_blind(state: RunState) -> bool:
    return bool((state.get("settings") or {}).get(SETTING_BLIND))


def enabled(state: RunState) -> bool:
    settings = state.get("settings") or {}
    return bool(settings.get("spec_first") or settings.get(SETTING_BLIND))


def add_argument(parser) -> None:
    parser.add_argument(
        "--blind-tests",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run Tester acceptance tests blindly (#702): tests are archived under the run directory and removed "
        "from the workspace so the Builder never sees them, then evaluated on candidate scratch trees; off by default",
    )


def new_run_setting(requested, joint: bool) -> bool:
    """Off unless asked for; requires joint planning so acceptance tests can be written for approved cases."""
    if requested is True and not joint:
        raise ValueError("--blind-tests needs joint planning")
    return requested is True


def resume_refused(saved_settings: dict, requested) -> bool:
    """A saved run keeps its choice; repeating its own choice is harmless, no flag changes nothing."""
    return requested is not None and bool(requested) != bool(saved_settings.get(SETTING_BLIND))


def _cases(state: RunState, *, all_due: bool = False) -> list[dict]:
    planned = test_cases.contract_cases(state, all_due=all_due)
    if not test_cases.bugfix(state):
        return planned
    # A bug fix's cases are its Investigator's reproduction and preserve cases (proof_cases) and the plan's
    # own test:/guard: cases: a live run (2026-10-14) whose plan added AC11/AC12 to the Tester's file stuck.
    found = test_cases.proof_cases(state, all_due=all_due)
    known = {case["id"] for case in found}
    return found + [case for case in planned if case["id"] not in known]


def all_cases(state: RunState) -> list[dict]:
    """Every approved ``test:`` / ``guard:`` case of the plan, due now or not (read by autocode_wrong_implementations)."""
    return _cases(state, all_due=True)


def _semantic(row: dict) -> dict:
    """A criterion as the Tester tested it: without citations, which a revision may add."""
    return {key: value for key, value in row.items() if key != "sources"}


def _intact(receipt: dict) -> bool:
    """Every file the receipt archived is still the file the Tester wrote."""
    try:
        return all(
            entry.get("sha256") and util.file_hash(entry["archive"]) == entry["sha256"]
            for entry in (receipt.get("files") or {}).values()
        )
    except (OSError, KeyError, TypeError):
        return False


def _ordering_key(value):
    """Only nonempty recorded strings supply ordering evidence, never receipt authority."""
    return value if isinstance(value, str) and value else None


def _ordered_receipts(state: RunState, rows) -> list[dict]:
    """Recorded generation order, never serialized batch hashes or case insertion order.

    Reapproval can inherit different cases from successive versions of one physical file. The latest
    qualified whole-file archive owns that path. A current-contract receipt still takes precedence;
    historical revisions also order legacy receipts whose stage rows are unavailable.
    """
    contract = state.get("goal_contract") or {}
    revisions = {
        key: row["revision"]
        for row in [*(state.get("contract_history") or []), contract]
        if isinstance(row, dict)
        and type(row.get("revision")) is int
        and (key := _ordering_key(row.get("hash"))) is not None
    }
    records = state.get("stages")
    stages = {
        key: index
        for index, row in enumerate(records if isinstance(records, list) else [])
        if isinstance(row, dict) and (key := _ordering_key(row.get("output"))) is not None
    }
    return sorted(
        rows,
        key=lambda row: (
            row.get("contract_hash") == contract.get("hash"),
            revisions.get(_ordering_key(row.get("contract_hash")), -1),
            stages.get(_ordering_key(row.get("output")), -1),
        ),
    )


def inherited(state: RunState) -> dict[str, dict]:
    """The cases an earlier approved contract's receipt still covers, {case id: receipt} (#2464).

    A reapproval or a follow-up installs a new contract hash, and a receipt is keyed by the hash it was
    written under; re-writing a test whose criterion did not change cost a model stage on every turn.
    A case is inherited when its criterion row is the same as in the receipt's contract apart from its
    sources, that contract is in the history with a saved approval event, the receipt's archive is intact, and
    the case is not one the current diagnosis reproduces (a bug's reproduction must fail again on the
    unfixed code). The Builder keeps an inherited file fixed as it keeps the Tester's own."""
    contract = state.get("goal_contract") or {}
    current = contract.get("hash")
    rows = {
        row["id"]: _semantic(row)
        for row in (contract.get("body") or {}).get("acceptance_criteria") or []
        if isinstance(row, dict) and row.get("id")
    }
    # The history copy of a revised contract carries no approval (feedback revokes it before the copy);
    # its saved goal_approval event, bound to its token, is the authority (autocode_contract_identity).
    tokens = {
        event.get("token")
        for event in state.get("user_events") or []
        if isinstance(event, dict) and event.get("kind") == "goal_approval"
    }
    approved = {
        old["hash"]: {
            row["id"]: _semantic(row)
            for row in (old.get("body") or {}).get("acceptance_criteria") or []
            if isinstance(row, dict) and row.get("id")
        }
        for old in state.get("contract_history") or []
        if isinstance(old, dict)
        and old.get("hash")
        and old.get("hash") != current
        and f"r{old.get('revision')}:{old['hash']}" in tokens
    }
    reproduced = {case.get("id") for case in test_cases.diagnosis_cases(state)}
    found: dict[str, dict] = {}
    for receipt in _ordered_receipts(state, receipts(state).values()):
        old = approved.get(receipt.get("contract_hash"))
        if old is None or not _intact(receipt):
            continue
        for cid in receipt.get("case_ids") or []:
            if cid in reproduced or cid not in rows or old.get(cid) != rows[cid]:
                continue
            found[cid] = receipt
    return found


def covered(state: RunState) -> set[str]:
    """Case ids whose tests the Tester already wrote: under the current contract, or inherited unchanged."""
    current = (state.get("goal_contract") or {}).get("hash")
    return {
        cid
        for row in receipts(state).values()
        if row.get("contract_hash") == current
        for cid in row.get("case_ids") or []
    } | set(inherited(state))


def due(state: RunState, wave=None) -> list[dict]:
    """The approved cases the Tester writes tests for now, minus those it already wrote; [] when off.

    ``wave`` lists the milestones a parallel batch is about to build (autocode_dispatch.select): their cases
    are due together, beside the current milestone's and the accepted ones'. A later milestone's tests are
    written when it is reached, so tests for unbuilt milestones never fail an earlier milestone's checks."""
    contract = state.get("goal_contract") or {}
    if not enabled(state) or contract.get("approval_status") != "approved":
        return []
    cases = _cases(state)
    if wave:
        # autocode_dispatch.select returns the wave's milestone rows; an id list names the same milestones.
        ids = {member["id"] if isinstance(member, dict) else member for member in wave}
        members = {
            cid
            for row in (contract.get("body") or {}).get("milestones") or []
            if row.get("id") in ids
            for cid in row.get("acceptance_criteria") or []
        }
        known = {case["id"] for case in cases}
        cases += [case for case in _cases(state, all_due=True) if case["id"] in members and case["id"] not in known]
    done = covered(state)
    repair = evidence_repair.pending(state, cases)
    t_repair = test_repair.pending(state, cases, receipts_map=receipts(state))
    repaired_ids = set(repair["binding"]["case_ids"]) if repair else set()
    if t_repair:
        repaired_ids |= set(t_repair["binding"]["case_ids"])
    return [case for case in cases if case["id"] not in done or case["id"] in repaired_ids]


def shared_test_names(state: RunState) -> dict[str, str]:
    """Names pinned for this generation job; legacy or different-contract jobs keep their old rule."""
    record = state.get(KEY) or {}
    binding = record.get("pending_test_bindings") or {}
    # Older in-flight jobs retain their original naming contract. A changed contract
    # cannot inherit another draft's bindings; normal routing pins its own next job.
    return (
        dict(binding.get("names") or {})
        if binding.get("contract_hash") == (state.get("goal_contract") or {}).get("hash")
        else {}
    )


def job_cases(state: RunState) -> list[dict]:
    """The cases ``route`` sent the Tester to write (route saved their ids), in plan order."""
    pending = set((state.get(KEY) or {}).get("pending_case_ids") or [])
    names = shared_test_names(state)
    return [
        {**case, **({"test_name": names[case["id"]]} if case["id"] in names else {})}
        for case in _cases(state, all_due=True)
        if case["id"] in pending
    ]


def batch_key(state: RunState, cases: list[dict]) -> str:
    contract = state.get("goal_contract") or {}
    return util.digest({"contract": contract.get("hash"), "cases": sorted(case["id"] for case in cases)})[:16]


def receipts(state: RunState) -> dict:
    return (state.get(KEY) or {}).get("receipts") or {}


_JVM_MANIFESTS = ("pom.xml", *project_kinds.GRADLE_FILES)


def _language_manifests(language: project_kinds.Language) -> tuple[str, ...]:
    if language.name == "python":
        return ()
    if language.manifests:
        return language.manifests
    if language.name in ("java", "kotlin", "scala"):
        return _JVM_MANIFESTS
    return ()


def _planned_paths(state: RunState) -> list[str]:
    body = (state.get("goal_contract") or {}).get("body") or {}
    if not isinstance(body, dict):
        return []
    paths: list[str] = []
    initial = body.get("initial_task")
    if isinstance(initial, dict):
        paths.extend(str(p) for p in initial.get("affected_paths") or [] if isinstance(p, str))
    for milestone in body.get("milestones") or []:
        if isinstance(milestone, dict):
            paths.extend(str(p) for p in milestone.get("affected_paths") or [] if isinstance(p, str))
    for item in body.get("deliverables") or []:
        if isinstance(item, str):
            for token in item.split():
                cleaned = token.strip("`\"'(),.;:")
                if "/" in cleaned or "." in cleaned:
                    paths.append(cleaned)
    return list(dict.fromkeys(p.removeprefix("./") for p in paths if p and not p.startswith("/")))


def _has_manifest(workspace: Path, planned_files: list[str], manifests: tuple[str, ...]) -> bool:
    if any((workspace / manifest).is_file() for manifest in manifests):
        return True
    for rel in planned_files:
        current = (workspace / rel).parent
        while True:
            try:
                current.relative_to(workspace)
            except ValueError:
                break
            if any((current / manifest).is_file() for manifest in manifests):
                return True
            if current == workspace:
                break
            current = current.parent
    return False


def _missing_project_manifests(state: RunState, cases: list[dict]) -> list[dict]:
    """Manifest-requiring non-Python languages planned without an existing workspace manifest (R2-2)."""
    if test_cases.bugfix(state) or any(case.get("kind") == "preserve" for case in cases):
        return []
    workspace_raw = state.get("workspace")
    if not workspace_raw:
        return []
    workspace = Path(workspace_raw)
    if not workspace.is_dir():
        return []
    planned = _planned_paths(state)
    if not planned:
        return []
    missing = []
    for language in project_kinds.LANGUAGES:
        manifests = _language_manifests(language)
        if not manifests:
            continue
        lang_files = [
            path for path in planned if Path(path).suffix.lower() in language.suffixes or Path(path).name in manifests
        ]
        if not lang_files:
            continue
        if not _has_manifest(workspace, lang_files, manifests):
            missing.append({"language": language.name, "manifests": list(manifests)})
    return missing


def route(state: RunState, wave=None) -> None:
    """Send a build that has unwritten acceptance tests to the Tester first; idempotent across resumes.

    ``wave()`` returns the milestones the orchestrator would build together (autocode_dispatch.select);
    it is called only when the orchestrator is next on a spec-first run."""
    if state.get("next_stage") not in BUILD_STAGES or not enabled(state):
        return
    members = wave() if wave and state["next_stage"] == "orchestrator" else None
    cases = due(state, members)
    if not cases:
        return
    contract_hash = (state.get("goal_contract") or {}).get("hash")
    existing_skip = (state.get(KEY) or {}).get("skipped_prebuild")
    if (
        isinstance(existing_skip, dict)
        and existing_skip.get("contract_hash") == contract_hash
        and {case["id"] for case in cases} <= set(existing_skip.get("case_ids") or ())
    ):
        return
    missing_manifests = _missing_project_manifests(state, cases)
    if missing_manifests:
        record = state.setdefault(KEY, {"receipts": {}})
        summary = ", ".join(f"{row['language']} ({'/'.join(row['manifests'])})" for row in missing_manifests)
        record["skipped_prebuild"] = {
            "contract_hash": contract_hash,
            "case_ids": [case["id"] for case in cases],
            "missing_manifests": missing_manifests,
            "reason": (
                f"Skipped pre-build write_acceptance_tests because no runnable project manifest exists yet for "
                f"{summary}; the Builder will create the manifest and post-build regression + Tester will verify."
            ),
        }
        return
    record = state.setdefault(KEY, {"receipts": {}})
    shared = test_cases.diagnosis_test_names(state)
    record.update(
        redirected_from=state["next_stage"],
        pending_case_ids=[case["id"] for case in cases],
        pending_test_bindings={
            "contract_hash": (state.get("goal_contract") or {}).get("hash"),
            "names": {case["id"]: shared[case["id"]] for case in cases if case["id"] in shared},
        },
    )
    repair = evidence_repair.pending(state, cases)
    t_repair = test_repair.pending(state, cases, receipts_map=receipts(state))
    if repair:
        record["pending_evidence_repair"] = repair
        state["next_action"] = "The independent Tester is strengthening selected tests for the reviewed evidence gaps."
        for row in reversed(state.get("regression_proofs") or []):
            if row.get("review_output") == repair["binding"]["review_output"]:
                row["test_owner"] = STAGE
                break
    else:
        record.pop("pending_evidence_repair", None)
    if t_repair:
        record[test_repair.PENDING_KEY] = t_repair
        state["next_action"] = "The independent Tester is repairing protected acceptance tests identified by review."
    else:
        record.pop(test_repair.PENDING_KEY, None)
    state["next_stage"] = STAGE


def resume_stage(state: RunState) -> str:
    """Where the run goes once the tests are accepted: the stage the build was routed away from."""
    return (state.get(KEY) or {}).get("redirected_from") or "builder"


def record_receipt(state: RunState, cases: list[dict], receipt: dict) -> None:
    record = state.setdefault(KEY, {"receipts": {}})
    kept = record.setdefault("receipts", {})
    key = batch_key(state, cases)
    previous = kept.get(key)
    repair = evidence_repair.packet(state)
    t_repair = test_repair.packet(state, receipts_map=kept)
    if previous and previous.get("output") and previous.get("output") == receipt.get("output"):
        ignored = {evidence_repair.FIELD, test_repair.RECEIPT_FIELD}
        if {k: v for k, v in previous.items() if k not in ignored} != receipt:
            raise ValueError("A qualified test receipt cannot change on reconciliation")
        return
    if previous and (repair or t_repair):
        record.setdefault("receipt_history", []).append(previous)
    if repair:
        receipt = {**receipt, evidence_repair.FIELD: repair["binding"]}
    if t_repair:
        receipt = {**receipt, test_repair.RECEIPT_FIELD: t_repair["binding"]}
    kept[key] = receipt
    record.pop("pending_evidence_repair", None)
    record.pop(test_repair.PENDING_KEY, None)
    cw = record.get("cannot_write")
    if isinstance(cw, dict) and set(cw.get("case_ids") or []) <= {case["id"] for case in cases}:
        record.pop("cannot_write", None)


def record_cannot_write(state: RunState, cases: list[dict], rows: list[dict], stage_record: dict) -> None:
    """Record host/testability limitations reported by ``write_acceptance_tests`` (#3350)."""
    record = state.setdefault(KEY, {"receipts": {}})
    kept = record.setdefault("receipts", {})
    t_repair = test_repair.packet(state, receipts_map=kept)
    key = batch_key(state, cases)
    if t_repair and key in kept:
        previous = kept.pop(key)
        record.setdefault("receipt_history", []).append({**previous, "superseded_by": "cannot_write"})
    contract_hash = (state.get("goal_contract") or {}).get("hash")
    entry = {
        "contract_hash": contract_hash,
        "case_ids": [case["id"] for case in cases],
        "cases": [{"case_id": str(row["case_id"]), "reason": str(row["reason"])} for row in rows],
        "output": stage_record.get("output"),
        "source_revision": stage_record.get("source_revision"),
        **({test_repair.RECEIPT_FIELD: t_repair["binding"]} if t_repair else {}),
    }
    record["cannot_write"] = entry
    record.pop(test_repair.PENDING_KEY, None)


def cannot_write_pending(state: RunState) -> bool:
    """True when ``PAUSED_ACCEPTANCE_TESTS`` stands on the latest writer's ``cannot_write`` report."""
    if state.get("status") != "PAUSED_ACCEPTANCE_TESTS" or state.get("next_stage") != STAGE:
        return False
    reason = str(state.get("stop_reason") or "")
    if not reason.startswith(CANNOT_TEST_PREFIX):
        return False
    cw = ((state.get(KEY) or {}).get("cannot_write")) or {}
    contract_hash = (state.get("goal_contract") or {}).get("hash")
    if not isinstance(cw, dict) or not cw.get("cases") or cw.get("contract_hash") != contract_hash:
        return False
    latest = next(
        (
            row
            for row in reversed(state.get("stages") or [])
            if isinstance(row, dict)
            and (row.get("original_stage") or str(row.get("stage") or "").removesuffix("_report_repair")) == STAGE
        ),
        None,
    )
    return bool(latest is None or (cw.get("output") and latest.get("output") == cw.get("output")))


def sent_back(state: RunState) -> set[str]:
    """Case ids already sent back to plan review once; a second disagreement pauses for the user."""
    return {cid for row in (state.get(KEY) or {}).get("send_backs") or [] for cid in row.get("case_ids") or []}


def record_send_back(state: RunState, case_ids: list[str], output) -> None:
    record = state.setdefault(KEY, {"receipts": {}})
    contract = state.get("goal_contract") or {}
    record.setdefault("send_backs", []).append(
        {"case_ids": list(case_ids), "contract_hash": contract.get("hash"), "output": output}
    )


def _current_and_inherited(state: RunState) -> list[dict]:
    """Receipts in force, ordered once for both protected file custody and its public view."""
    current = (state.get("goal_contract") or {}).get("hash")
    kept = list({id(receipt): receipt for receipt in inherited(state).values()}.values())
    return _ordered_receipts(
        state, kept + [receipt for receipt in receipts(state).values() if receipt.get("contract_hash") == current]
    )


def all_files(state: RunState) -> dict[str, dict]:
    """The Tester's files under the current contract, and inherited ones: {path: {"sha256", "archive"}}."""
    files: dict[str, dict] = {}
    for receipt in _current_and_inherited(state):
        files.update(receipt.get("files") or {})
    return files


def protected(state: RunState) -> dict[str, dict]:
    """Fixed Tester files; blind tests hide source, but their loading metadata stays fixed."""
    if is_blind(state):
        return {
            path: entry
            for path, entry in all_files(state).items()
            if Path(path).name in project_kinds.ALL_TEST_PREREQUISITES
        }
    return all_files(state)


def repaired_protected(state: RunState) -> dict[str, dict]:
    """Protected Tester files written by an independent post-build ``test_repair`` under the current contract (#3350)."""
    current = (state.get("goal_contract") or {}).get("hash")
    if not current:
        return {}
    files: dict[str, dict] = {}
    for receipt in receipts(state).values():
        if receipt.get("contract_hash") != current or not isinstance(receipt.get(test_repair.RECEIPT_FIELD), dict):
            continue
        files.update(receipt.get("files") or {})
    if is_blind(state):
        return {path: entry for path, entry in files.items() if Path(path).name in project_kinds.ALL_TEST_PREREQUISITES}
    return files


def blind_files(state: RunState) -> dict[str, dict]:
    """Archived blind test files under the current contract; {} when not blind."""
    if not is_blind(state):
        return {}
    return all_files(state)


def sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def kept(archived: bytes, current: bytes | None) -> bool:
    """Whether every line the Tester wrote is still there, in order: additions are allowed.

    A Builder may add tests (a plan can name further tests in the same file). An inserted skip or early
    return still fails the final regression proof, which needs each case's test to fail without the
    change; a changed or deleted line is refused here."""
    if current is None:
        return False
    lines = iter(current.splitlines())
    return all(any(line == other for other in lines) for line in archived.splitlines())


def _written(state: RunState, workspace) -> dict[str, bytes | None]:
    """The lines of each protected Tester file the Tester wrote, {path: lines}, without a file it left as it was;
    None for a file the project did not have, all of whose lines are the Tester's.

    A ``guard:`` case may name a test the project already has, and its receipt then archives the project's own
    file (#4607). Its original lines are not the Tester's: the original-test gate and the regression proof hold
    them (autocode_protected_oracles), and a plan may remove or rename one of them (autocode_superseded_tests).
    Only what the Tester added to, or changed in, the original file is fixed for the Builder.
    """
    files = protected(state)
    record = (state.get("settings") or {}).get("protected_tests") or {}
    originals = {
        path
        for path, value in (record.get("files") or {}).items()
        if path in files and isinstance(value, dict) and "symlink" not in value
    }
    found: dict[str, bytes | None] = {}
    with protected_store.opened(record, workspace) if originals else contextlib.nullcontext(Path(".")) as root:
        for path, entry in files.items():
            if path not in originals or Path(path).name in project_kinds.ALL_TEST_PREREQUISITES:
                found[path] = None
                continue
            old, new = (root / path).read_bytes().splitlines(), Path(entry["archive"]).read_bytes().splitlines()
            opcodes = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
            lines = [line for tag, _, _, j1, j2 in opcodes if tag in ("insert", "replace") for line in new[j1:j2]]
            if lines:
                found[path] = b"\n".join(lines)
    return found


def edited(state: RunState, patch: bytes) -> list[str]:
    """The Tester's files a parallel batch's patch would change other than by adding lines, sorted.

    Each such file is checked as ``check_untouched`` checks it, on a copy of the workspace's file with the
    patch applied: a test the patch removes beside the Tester's lines is the project's, not the Tester's. A
    test prerequisite (Go metadata) is fixed byte for byte, so any line the patch changes in one counts.
    """
    workspace = Path(state.get("workspace") or ".")
    written, files, touched, refused = _written(state, workspace), protected(state), set(), set()
    current = None
    for line in (patch or b"").splitlines():
        if line.startswith(b"diff --git a/"):
            old, new = line[len(b"diff --git a/") :].decode(errors="replace").split(" b/", 1)
            touched |= {path for path in (old, new) if path in written}
            current = new
        elif (
            current in written
            and Path(current).name in project_kinds.ALL_TEST_PREREQUISITES
            and line.startswith((b"+", b"-"))
            and not line.startswith((b"+++", b"---"))
        ):
            refused.add(current)
    for path in sorted(touched - refused):
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if (workspace / path).is_file():
                shutil.copyfile(workspace / path, target)
            applied = subprocess.run(
                ["git", "apply", "--binary", f"--include={path}", "-"], cwd=scratch, input=patch, capture_output=True
            )
            after = target.read_bytes() if applied.returncode == 0 and target.is_file() else None
        archived = Path(files[path]["archive"]).read_bytes()
        if Path(path).name in project_kinds.ALL_TEST_PREREQUISITES:
            if after != archived:
                refused.add(path)
        elif not kept(written[path] or archived, after):
            refused.add(path)
    return sorted(refused)


# Builder attempts that changed a Tester's file and were sent straight back, per contract, before the
# runner rejects one through its ordinary invalid-output path instead.
DIRECT_RETRIES = 2


def check_untouched(state: RunState, workspace) -> bool:
    """Put back any Tester file a Builder attempt changed or deleted.

    Returns True when the Builder goes again at once (its product work kept, the restored files named in
    its next prompt); after DIRECT_RETRIES such attempts under one contract it rejects the attempt
    (StrayWrites). False when nothing was touched."""
    changed, written = [], _written(state, workspace)
    for path, entry in sorted(protected(state).items()):
        target, archived = Path(workspace) / path, Path(entry["archive"]).read_bytes()
        if (
            path not in written
            or sha256(target) == entry["sha256"]
            or (
                Path(path).name not in project_kinds.ALL_TEST_PREREQUISITES
                and kept(written[path] or archived, target.read_bytes() if target.is_file() else None)
            )
        ):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archived)
        changed.append(path)
    record = state.setdefault(KEY, {"receipts": {}})
    if not changed:
        for row in record.get("builder_edits") or []:
            row["resolved"] = True  # a clean attempt: the Builder's prompt stops naming the old edit
        return False
    current = (state.get("goal_contract") or {}).get("hash")
    retries = [row for row in record.get("builder_edits") or [] if row.get("contract_hash") == current]
    if len(retries) < DIRECT_RETRIES:
        record.setdefault("builder_edits", []).append({"contract_hash": current, "paths": changed})
        state["next_stage"] = "builder"
        return True
    # paths=[]: the runner's snapshot restore must not touch these; they are already restored.
    raise StrayWrites(
        "The acceptance tests are fixed for the Builder; this attempt changed "
        + ", ".join(changed)
        + " (restored). Make the product pass them; you may add tests, never change or remove the Tester's lines.",
        [],
    )


def builder_note(state: RunState) -> str:
    """The Builder's prompt line naming the fixed test files; "" when there are none."""
    files = sorted(_written(state, state.get("workspace") or "."))
    if not files:
        return ""
    edits = (state.get(KEY) or {}).get("builder_edits") or []
    current = (state.get("goal_contract") or {}).get("hash")
    last = (
        edits[-1]["paths"]
        if edits and edits[-1].get("contract_hash") == current and not edits[-1].get("resolved")
        else []
    )
    restored = (
        "\nYour previous attempt changed the Tester's lines in " + ", ".join(last) + "; the runner put them back. "
        "Change the product so they pass instead.\n"
        if last
        else ""
    )
    return (
        restored
        + (
            "\nThe tests for the cases above are already written, by the Tester, before you started (spec-first "
            "run): "
            + ", ".join(files)
            + ". Do not write them again. They fail on the code as it was and must pass when you finish. You may add "
            "tests to these files, but never change, move or delete a line the Tester wrote; the runner puts such a "
            "file back. Implement only the approved goal_contract: never add unapproved fallback or error behavior "
            "to satisfy a test that contradicts an approved criterion, and if a fixed test has a fixture bug or "
            "contradicts the approved case, keep the approved product behavior and report the test defect for "
            "independent review.\n"
        )
        + (
            "Go prerequisite files are fixed byte-for-byte, including against additions; keep the reviewed metadata unchanged.\n"
            if any(Path(path).name in project_kinds.ALL_TEST_PREREQUISITES for path in files)
            else ""
        )
    )


def view(state: RunState) -> dict | None:
    """Current-contract tests, inherited ones included, and recorded host limitations, or None."""
    rows = _current_and_inherited(state)
    current_hash = (state.get("goal_contract") or {}).get("hash")
    cw = ((state.get(KEY) or {}).get("cannot_write")) or {}
    active_cw = (
        list(cw.get("cases") or [])
        if isinstance(cw, dict) and cw.get("cases") and cw.get("contract_hash") == current_hash
        else []
    )
    if not rows and not active_cw:
        return None
    if rows:
        last = rows[-1]
        payload = {
            "files": sorted(all_files(state)),
            "case_ids": list(last.get("case_ids") or []),
            "results": dict(last.get("results") or {}),
            "output": last.get("output"),
        }
    else:
        payload = {
            "files": [],
            "case_ids": list(cw.get("case_ids") or []),
            "results": {},
            "output": cw.get("output"),
        }
    if active_cw:
        payload["cannot_write"] = active_cw
    if is_blind(state):
        payload["blind"] = True
    study = (state.get(KEY) or {}).get("wrong_implementations")
    if isinstance(study, dict) and study.get("contract_hash") == current_hash:
        # The report-only study of wrong implementations (autocode_wrong_implementations, #3977): its counts and
        # the variants the acceptance tests still accept, without their patches.
        payload["wrong_implementations"] = {
            "counts": dict(study.get("counts") or {}),
            "survivors": [
                {key: row.get(key) for key in ("case_id", "mistake", "category")}
                for row in study.get("survivors") or []
            ],
            **({"skipped_reason": study["skipped_reason"]} if study.get("skipped_reason") else {}),
        }
    return payload


def open_row(state: RunState):
    """The open finding about blind acceptance tests, or None."""
    try:
        from . import autocode_findings as findings_ledger
    except ImportError:
        import autocode_findings as findings_ledger
    return next((row for row in findings_ledger.open_entries(state, "runner") if row.get("blind_tests")), None)


def reconcile_candidate(state: RunState, receipt: dict, revision: str):
    """Open, refresh, or resolve runner findings for blind acceptance tests."""
    try:
        from . import autocode_findings as findings_ledger
    except ImportError:
        import autocode_findings as findings_ledger

    failed_names = []
    results = receipt.get("results")
    if isinstance(results, dict):
        failed_names = list(results.get("failed") or [])
    timed_out = bool(receipt.get("timed_out"))
    error = receipt.get("error")
    exit_code = receipt.get("exit_code", 0)

    is_failing = bool(exit_code != 0 or timed_out or error or failed_names)
    row = open_row(state)
    at = util.now()
    checked = f"Runner check of source {str(revision)[:12]}"

    if not is_failing:
        if row is not None:
            findings_ledger.settle(
                row,
                "resolved",
                resolved_at=at,
                resolved_in=checked,
                resolution_evidence=f"{checked}: blind acceptance tests passed",
            )
        return None

    failure_details = []
    if failed_names:
        failure_details.append(f"failed tests: {', '.join(failed_names)}")
    if timed_out:
        failure_details.append("timed out")
    if error:
        failure_details.append(str(error))
    if exit_code != 0 and not failure_details:
        failure_details.append(f"exit code {exit_code}")
    detail_str = "; ".join(failure_details)
    finding_text = (
        f"Blind acceptance tests failed on candidate source {str(revision)[:12]} ({detail_str}). "
        "The change must satisfy the requirements and pass all acceptance tests."
    )
    evidence_text = f"{checked}: {detail_str}"

    if row is None:
        row = {
            "id": findings_ledger.allocate_id(state),
            "source": "runner",
            "severity": "high",
            "finding": finding_text,
            "evidence": evidence_text,
            "blocking": True,
            "status": "open",
            "opened_at": at,
            "opened_in": checked,
            "scope": None,
            "times_reported": 1,
            "last_reported_at": at,
            "last_reported_in": checked,
            "assigned_task": None,
            "blind_tests": True,
            "source_revision": revision,
            "failed_tests": failed_names,
        }
        findings_ledger.ledger(state).append(row)
    else:
        row.update(
            finding=finding_text,
            evidence=evidence_text,
            times_reported=row.get("times_reported", 1) + 1,
            last_reported_at=at,
            last_reported_in=checked,
            source_revision=revision,
            failed_tests=failed_names,
        )
    return row


def check_candidate(state: RunState, workspace, run_dir=None, scratch_run=None, timeout=60):
    """Run archived blind acceptance tests in a candidate scratch tree and reconcile findings."""
    if not is_blind(state):
        return None
    files = blind_files(state)
    if not files:
        return None

    try:
        from . import autocode_source_scope as source_scope
        from . import autocode_verify as verify
    except ImportError:
        import autocode_source_scope as source_scope
        import autocode_verify as verify

    try:
        revision = source_scope.snapshot(workspace, state)["revision"]
    except Exception:
        revision = util.digest(sorted(files))
    runner_scratch = scratch_run or verify.scratch_run
    run_dir = run_dir or state.get("run_dir") or workspace
    scratch_dir = Path(run_dir) / "blind-tests" / util.digest({"revision": revision, "files": sorted(files)})

    overlay_files = {path: entry["archive"] for path, entry in files.items()}
    last_receipt = None
    for receipt in _current_and_inherited(state):
        last_receipt = receipt
    cmd = (last_receipt or {}).get("command") or None

    receipt = runner_scratch(
        workspace,
        scratch_dir,
        files=overlay_files,
        command=cmd,
        tests=list(files.keys()),
        timeout=timeout,
    )
    return reconcile_candidate(state, receipt, revision)


def refuse(state: RunState, workspace, run_dir=None, scratch_run=None) -> None:
    """Raise ValueError while blind acceptance tests fail."""
    if not is_blind(state) or not blind_files(state):
        return
    row = check_candidate(state, workspace, run_dir=run_dir, scratch_run=scratch_run)
    if row is not None:
        raise ValueError("Completion acceptance requires blind acceptance tests to pass. " + row["finding"])
