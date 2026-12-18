"""Apply terminal completion evidence and project its state in the original order.

The controller supplies its gates and persistence callbacks. This module owns
only completion-result application, not the workflow loop or current proof.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState


def before_review(state: RunState, stage, workspace, run_dir):
    """A passing runner regression proof can deliver before the judge inspects Git.

    This avoids requiring a judge to claim that an undelivered commit exists.
    The changed HEAD receives fresh runner proof and ordinary independent review.
    Plans without executable regression cases retain the final completion gate.

    True when the stage must wait for another progressing local verification step,
    its proof sent changed guards back to plan review, or, before the Tester, the
    proof of this source sent the run to the wrong-implementations study first, or a proof of it that does not pass
    went back to the Builder (autocode_proof_findings.builder_round) or, its round spent, to the failure
    Investigator (autocode_proof_investigation); or, before any launch, the
    approved plan runs a program the tool boundary refuses and went back to the Planner (#4015), or an approved
    bug-fix plan with a milestone the proof can never accept went back to planning (#3962).
    """
    try:
        from . import autocode_plan_tool_admission as plan_tool_admission
        from . import autocode_worktree_inventory as worktree_inventory
    except ImportError:
        import autocode_plan_tool_admission as plan_tool_admission
        import autocode_worktree_inventory as worktree_inventory
    # First, so no proof is spent on a launch the boundary would refuse or on a known worktree-unsafe inventory.
    if plan_tool_admission.reopen(state) or worktree_inventory.reopen(state):
        return True
    if _before_review(state, stage, workspace, run_dir) is True:
        return True
    if stage not in ("tester", "review_checkpoint"):
        return False
    try:
        from . import autocode_source_scope as source_scope
        from . import autocode_wrong_implementations as wrong_implementations
    except ImportError:
        import autocode_source_scope as source_scope
        import autocode_wrong_implementations as wrong_implementations
    # Only here does the Tester's proof of the current source exist: it was made just above (#3977).
    revision = source_scope.snapshot(workspace, state)["revision"]
    if _builder_first(state, revision, stage):
        return True
    return stage == "tester" and wrong_implementations.route(state, revision)


def _builder_first(state: RunState, revision, stage="tester") -> bool:
    """A proof of ``revision`` that does not pass goes to the Builder before any Tester (autocode_proof_findings),
    and, once that round is spent, to the failure Investigator (autocode_proof_investigation).

    Not when the Tester wrote the tests (spec-first: the Builder may not change them), or when the proof judged
    nothing because what it ran on changed while it ran (autocode_proof_infrastructure.disturbed), which it
    proves again itself."""
    try:
        from . import autocode_acceptance_tests as acceptance_tests
        from . import autocode_proof_findings as proof_findings
        from . import autocode_proof_infrastructure as infrastructure
    except ImportError:
        import autocode_acceptance_tests as acceptance_tests
        import autocode_proof_findings as proof_findings
        import autocode_proof_infrastructure as infrastructure
    agent_request = state.get("agent_request")
    active_request = (
        isinstance(agent_request, dict)
        and isinstance(agent_request.get("request"), dict)
        and agent_request["request"].get("kind") not in (None, "", "none")
    )
    if not _proof_routing(state) or acceptance_tests.enabled(state) or active_request:
        return False
    if infrastructure.disturbed(state.get("regression_proof")):
        return False
    if proof_findings.builder_round(state, revision):
        return True
    try:
        from . import autocode_proof_investigation as proof_investigation
    except ImportError:
        import autocode_proof_investigation as proof_investigation
    # The Builder's direct round is spent and its source fails too: the Investigator classifies it next.
    return proof_investigation.route(state, revision, stage)


def _before_review(state: RunState, stage, workspace, run_dir):
    try:
        from . import autocode_git_delivery as delivery
        from . import autocode_regression as regression
        from . import autocode_source_scope as source_scope
        from . import autocode_superseded_correction as replanned
        from .autocode_util import Paused
    except ImportError:
        import autocode_git_delivery as delivery
        import autocode_regression as regression
        import autocode_source_scope as source_scope
        import autocode_superseded_correction as replanned
        from autocode_util import Paused
    if _send_back_unprovable(state, stage):
        return True
    if regression.before_review(state, stage, workspace, run_dir) is True:
        return True
    if stage not in ("tester", "review_checkpoint", "review_completion"):
        return False
    if replanned.relabel_guards(state, stage, lambda: source_scope.snapshot(workspace, state)["revision"]):
        return True
    _reconcile_proof_finding(state, workspace)
    if stage == "review_completion":
        _reconcile_preservation_review(state, workspace, run_dir)
    try:
        if delivery.requirement((state.get("goal_contract") or {}).get("body") or {}) is None:
            return False
        current = source_scope.snapshot(workspace, state)
        if (
            regression.required(state, all_due=True)
            and regression.complete(state, current["revision"], all_due=True, require_changed_code=False)
            and delivery.prepare(state, workspace, current)
        ):
            regression.before_review(state, stage, workspace, run_dir)
    except (OSError, ValueError) as error:
        raise Paused("PAUSED_COMPLETION_GATE", "Git delivery required: " + str(error)) from error
    return False


def _send_back_unprovable(state: RunState, stage) -> bool:
    """Before a stage that is not Requirements, the Planner or the Plan Reviewer launches: an approved bug-fix
    plan whose milestone checkpoint the regression proof can never accept goes back to planning, corrected or
    with the correction for the Planner, and never to the person (autocode_fail_first.send_back)."""
    try:
        from . import autocode_fail_first as fail_first
        from . import autocode_goal_lifecycle as lifecycle
        from . import autocode_roles as roles
    except ImportError:
        import autocode_fail_first as fail_first
        import autocode_goal_lifecycle as lifecycle
        import autocode_roles as roles
    if roles.base_stage(stage) in roles.ALL_PLANNING_STAGES:
        return False
    return fail_first.send_back(state, lifecycle.install_draft)


def _reconcile_preservation_review(state: RunState, workspace, run_dir):
    """Retain an obsolete private proof blocker and let the independent review run.

    This grants no completion: the fresh runner receipt and the independent
    review remain required. Published questions and all other blocker causes stay.
    """
    import copy
    from datetime import datetime
    from pathlib import Path

    try:
        from . import autocode_goals as goals
        from . import autocode_regression as regression
        from . import autocode_resolver_human as human
        from . import autocode_source_scope as source_scope
        from . import autocode_util as util
    except ImportError:
        import autocode_goals as goals
        import autocode_regression as regression
        import autocode_resolver_human as human
        import autocode_source_scope as source_scope
        import autocode_util as util
    proposal = state.get(human.PRIVATE) or {}
    origin = proposal.get("origin") or {}
    proof = state.get("regression_proof") or {}
    task = state.get("current_task") or {}
    contract = state.get("goal_contract") or {}
    if (
        state.get("status") != "RUNNING"
        or state.get("next_stage") != "review_completion"
        or state.get(human.PUBLIC)
        or state.get("pending_questions")
        or proposal.get("scope") != "blocker"
        or origin.get("stage") != "review_completion"
        or not goals.approved(state)
        or not regression.preserve_only(state)
        or not task.get("id")
        or task.get("contract_hash") != contract.get("hash")
        or (proof.get("execution_context") or {}).get("contract_identity") != util.digest(contract)
        or proof.get("verdict") != "PASS"
        or proof.get("source_files") != []
        or any(
            state.get(k)
            for k in ("active_stage", "active_runner_check", "pending_report_repair", "uncertain_artifacts")
        )
    ):
        return False
    revision = source_scope.snapshot(workspace, state)["revision"]
    review = next(
        (
            row
            for row in reversed(state.get("stages", []))
            if (
                row.get("stage") == "review_completion"
                and row.get("output") == origin.get("output")
                and row.get("task_id") == task.get("id")
                and row.get("contract_hash") == contract.get("hash")
                and row.get("source_revision") == revision
                and not row.get("rejected")
            )
        ),
        None,
    )
    review_finished_at = review.get("finished_at") if isinstance(review, dict) else None
    if not isinstance(review_finished_at, str):
        return False
    try:
        newer = datetime.fromisoformat(proof["proved_at"]) > datetime.fromisoformat(review_finished_at)
    except (KeyError, TypeError, ValueError):
        return False
    if not newer or not regression.complete(state, revision, all_due=False, require_changed_code=False):
        return False
    previous = None
    root = (Path(run_dir) / "regression").resolve()
    for row in reversed(state.get("regression_proofs", [])):
        if row.get("verdict") != "FAIL" or not row.get("path") or not row.get("source_revision"):
            continue
        path = Path(row["path"]).absolute()
        try:
            if not path.resolve().is_relative_to(root) or not path.is_file() or path.stat().st_nlink != 1:
                continue
            if any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
                continue
            captured = any(
                s.get("stage") == "regression_proof"
                and s.get("runner_owned")
                and s.get("output") == str(path)
                and datetime.fromisoformat(s["finished_at"]) < datetime.fromisoformat(review_finished_at)
                for s in state.get("stages", [])
            )
            receipt = util.read(path) if captured else {}
            if (
                isinstance(receipt, dict)
                and receipt.get("verdict") == "FAIL"
                and receipt.get("source_revision") == row["source_revision"]
                and receipt.get("failures") == ["Only test files changed; a fix must change product code"]
            ):
                previous = {"history": copy.deepcopy(row), "receipt": receipt}
                break
        except (OSError, KeyError, TypeError, ValueError):
            continue
    if previous is None:
        return False
    state.setdefault("validation_archive", []).append(
        {
            "at": util.now(),
            "reason": "Fresh authenticated preservation proof supersedes the private product-code-only blocker",
            "resolver_proposal": copy.deepcopy(proposal),
            "regression_proof": copy.deepcopy(previous),
            "validation": copy.deepcopy(state.get("validation", {})),
        }
    )
    state.pop(human.PRIVATE)
    if state.get("user_request") == proposal.get("request"):
        state.pop("user_request", None)
    return True


def _proof_routing(state: RunState) -> bool:
    """Runs whose unproven regression is carried by a runner finding (autocode_proof_findings).

    The combined review (``--review-routing combined``, the fast lane) is one of them: its checkpoint stands in
    for the Tester, so a proof that does not pass goes to the Builder before it as before a Tester (#4211). It was
    left out, and a fast-lane run's failing proof waited for the combined review to relay it (2026-12-01).
    """
    return state.get("version", 2) >= 3


def _reconcile_proof_finding(state: RunState, workspace):
    try:
        from . import autocode_proof_findings as proof_findings
        from . import autocode_proof_infrastructure as infrastructure
        from . import autocode_proof_recognition as recognition
        from . import autocode_regression as regression
        from . import autocode_source_scope as source_scope
    except ImportError:
        import autocode_proof_findings as proof_findings
        import autocode_proof_infrastructure as infrastructure
        import autocode_proof_recognition as recognition
        import autocode_regression as regression
        import autocode_source_scope as source_scope
    if not _proof_routing(state):
        return
    revision = source_scope.snapshot(workspace, state)["revision"]
    required = regression.required(state, all_due=False)
    current_milestone = (state.get("current_task") or {}).get("milestone_id")
    settle_same_revision_ids = [
        row["id"]
        for row in proof_findings.open_rows(state)
        if current_milestone
        and (row.get("scope") or {}).get("milestone_id") == current_milestone
        and revision in (row.get("failed_revisions") or [])
        and regression.MISSING_CASES_REASON in row.get("finding", "")
    ]
    # The runner's own proof only: an equivalent-mutant or unreachable-line reason is the independent
    # reviewer's to give in the review this precedes (#2474), and a missing one has its own Builder route
    # (autocode_changed_code_rework), so it must not open a proof finding the Builder cannot clear.
    proved = required and regression.complete(state, revision, all_due=False, require_changed_code=False)
    settle_evidence = {}
    reason = "" if proved or not required else regression.rejection(state, all_due=False)
    if proved:
        settle_same_revision_ids.extend(
            row["id"]
            for row in proof_findings.open_rows(state)
            if current_milestone
            and (row.get("scope") or {}).get("milestone_id") == current_milestone
            and infrastructure.disk_collection_failure(state, row, revision)
        )
        # A refusal only because what the proof ran on changed while it ran: it judged nothing.
        settle_same_revision_ids.extend(
            row["id"]
            for row in proof_findings.open_rows(state)
            if row["id"] not in settle_same_revision_ids and infrastructure.disturbed_refusal(state, row, revision)
        )
        # A pre-existing suite test that failed once, then passed every rerun and this proof (#2942).
        for row in proof_findings.open_rows(state):
            if row["id"] not in settle_same_revision_ids and (
                flake := proof_findings.flake_settled(row, revision, state.get("regression_proof") or {})
            ):
                settle_same_revision_ids.append(row["id"])
                settle_evidence[row["id"]] = flake
        # A refusal only because the old collector missed a passing unittest suite (#3037): settled
        # with the superseded receipts named beside the fresh one, never by a report's claim.
        for row in proof_findings.open_rows(state):
            superseded = (
                current_milestone
                and (row.get("scope") or {}).get("milestone_id") == current_milestone
                and row["id"] not in settle_same_revision_ids
                and recognition.recognition_only(state, row, revision)
            )
            if superseded:
                settle_same_revision_ids.append(row["id"])
                settle_evidence[row["id"]] = (
                    f"Runner regression proof passes on source {str(revision)[:12]}; it supersedes "
                    + ", ".join(superseded)
                    + ", which refused only because the collector did not recognize the passing unittest suite"
                )
    proof_findings.reconcile(
        state,
        revision,
        required=required,
        proved=proved,
        reason=reason,
        settle_same_revision_ids=settle_same_revision_ids,
        settle_evidence=settle_evidence,
    )


def _send_back_unproven(state: RunState, current, record, regression_complete):
    """Return an unsupported completion to the reviewer with the runner's evidence, once per source."""
    try:
        from . import autocode_discussion_scope as discussion_scope
        from . import autocode_proof_findings as proof_findings
    except ImportError:
        import autocode_discussion_scope as discussion_scope
        import autocode_proof_findings as proof_findings
    stage = record.get("stage")
    if stage not in ("review_completion", "review_checkpoint") or not _proof_routing(state):
        return None
    missing = discussion_scope.output_refusal(state, current)
    note = missing
    if not missing:
        if stage != "review_completion" or not proof_findings.open_rows(state):
            return None
        note = proof_findings.SEND_BACK_NOTE
        if regression_complete(state, current["revision"], all_due=False):
            # A pass after a failure on the same source leaves the finding open; send it back, never stop (#2942).
            if not proof_findings.intermittent(state, current["revision"]):
                return None
            note = proof_findings.INTERMITTENT_NOTE
    return {
        "next_stage": stage,
        "iteration": state.get("iteration", 0) + 1,
        **proof_findings.send_back(state, current["revision"], note),
        **({"stop_reason": missing} if missing else {}),
    }


def check_source_verdict(decision):
    """Refuse a completion the Completion Reviewer's own source verdict contradicts (#1909).

    On a traced contract the reviewer records ``source_verdict`` beside its decision (#595), and
    its prompt says a FAIL without a real gap only costs a repair. A COMPLETE decision whose
    verdict is FAIL, or names an uncovered sentence, is therefore an invalid report: the bounded
    report repair asks for one consistent answer. The runner's mechanical trace check stays the gate.
    """
    verdict = decision.get("source_verdict")
    if not isinstance(verdict, dict):
        return
    uncovered = [str(sentence) for sentence in verdict.get("uncovered") or []]
    if verdict.get("verdict") != "FAIL" and not uncovered:
        return
    named = "; ".join(f'"{sentence}"' for sentence in uncovered) or "none named"
    raise ValueError(
        f"source_verdict is {verdict.get('verdict')} with uncovered source sentences ({named}) but status is "
        f"{decision.get('status')}: record PASS with no uncovered sentence if the delivery honors every source "
        "sentence, or return REWORK with a next_task that covers them"
    )


def apply(
    state: RunState,
    current,
    record,
    decision,
    workspace,
    *,
    modern,
    native_calls,
    logical_completion_ready,
    regression_required,
    require_visual_completion,
    prepare_progressive_completion,
    blocking_entries,
    ledger_rejection,
    missing_human_reviews,
    completion_ready,
    regression_complete,
    regression_rejection,
    completion_rejection,
    milestones_enabled,
    accept_milestone,
    commit_fields,
    now,
    record_decision,
    save_record,
    paused,
):
    """Return whether archival completion already recorded and saved the result.

    Current completion leaves the controller's common decision recording and
    save path in place. Native publication still follows acceptance and precedes
    that path; simulated completion never acquires current proof or publication.
    """
    check_source_verdict(decision)
    try:
        from . import autocode_replay_checks as recorded_checks
    except ImportError:
        import autocode_replay_checks as recorded_checks
    if recorded_checks.simulated(state.get("settings")):
        recorded_checks.finish_decision(
            state,
            current,
            record,
            decision,
            workspace,
            native=native_calls(),
            completion_ready=logical_completion_ready,
            regression_required=lambda value: regression_required(value, all_due=True),
        )
        commit_fields({"final_decision": decision, "completed_at": now()})
        if modern:
            state["phase"] = "COMPLETE"
        record_decision(state, decision)
        save_record(state, record)
        return True
    native = native_calls()
    prepared_completion = native.completion(state, current, record, decision) if native is not None else None
    require_visual_completion(
        state,
        current_snapshot=current,
        **({"scope_authority": prepared_completion.scope_authority} if prepared_completion is not None else {}),
    )
    prepare_progressive_completion(state, current, record, product_findings=blocking_entries(state))
    if modern and (sent_back := _send_back_unproven(state, current, record, regression_complete)):
        commit_fields(sent_back)
        record_decision(state, decision)
        save_record(state, record)
        return True
    if modern and blocking_entries(state):
        raise paused("PAUSED_COMPLETION_GATE", ledger_rejection(state))
    if modern and missing_human_reviews(state):
        raise paused("PAUSED_COMPLETION_GATE", "Artifact review requires current passing independent evidence first")
    if not completion_ready(state, decision, current):
        if not regression_complete(state, current["revision"], all_due=True):
            raise paused("PAUSED_COMPLETION_GATE", regression_rejection(state))
        raise paused("PAUSED_COMPLETION_GATE", completion_rejection(state))
    try:
        from . import autocode_git_delivery as delivery
        from . import autocode_workflow as workflow
    except ImportError:
        import autocode_git_delivery as delivery
        import autocode_workflow as workflow
    try:
        delivered = delivery.prepare(state, workspace, current)
    except (OSError, ValueError) as error:
        raise paused("PAUSED_COMPLETION_GATE", "Git delivery required: " + str(error)) from error
    if delivered:
        commit_fields(
            {
                "status": "RUNNING",
                "next_stage": workflow.review_stage(state),
                "phase": "EXECUTING",
                "iteration": state.get("iteration", 0) + 1,
            }
        )
        record_decision(state, decision)
        save_record(state, record)
        return True
    commit_fields({"status": "TASK_COMPLETE", "completed_at": now(), "final_decision": decision, "next_stage": None})
    if milestones_enabled(state):
        accept_milestone(
            state,
            current,
            **({"visual_proof": prepared_completion.proof} if prepared_completion is not None else {}),
        )
    if modern:
        state["phase"] = "COMPLETE"
    if prepared_completion is not None:
        prepared_completion.publication(state)
    return False
