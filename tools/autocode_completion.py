"""The completion gate: whether a Completion Owner's COMPLETE decision may end the run.

It reads the goal contract, the findings ledger and the regression proof, so it sits above them;
autocode_support, which those modules use, no longer imports them for it. See AGENTS.md.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_brief_evidence as brief_evidence
    from . import autocode_command_receipt as command_receipt
    from . import autocode_design_coverage as design_coverage
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_git_delivery as git_delivery
    from . import autocode_protected_oracles as protected_oracles
    from . import autocode_review_only as review_only
    from . import autocode_risk_evidence as risk_evidence
    from . import autocode_risk_findings as risk_findings
    from . import autocode_source_scope as source_scope
    from . import autocode_unverified as unverified
    from .autocode_progressive_completion import ready as progressive_ready
    from .autocode_util import Paused, criteria_definition, file_hash
except ImportError:
    import autocode_brief_evidence as brief_evidence
    import autocode_command_receipt as command_receipt
    import autocode_design_coverage as design_coverage
    import autocode_discussion_scope as discussion_scope
    import autocode_git_delivery as git_delivery
    import autocode_protected_oracles as protected_oracles
    import autocode_review_only as review_only
    import autocode_risk_evidence as risk_evidence
    import autocode_risk_findings as risk_findings
    import autocode_source_scope as source_scope
    import autocode_unverified as unverified
    from autocode_progressive_completion import ready as progressive_ready
    from autocode_util import Paused, criteria_definition, file_hash

REFUSED = "Completion rejected: missing, stale, failed or unverified independent evidence"


def ledger_rejection(state: RunState) -> str:
    """Why the findings ledger blocks completion, naming the first open blocking findings."""
    return (
        "Completion rejected: the findings ledger still lists open blocking findings; "
        "resolve or retract each one with evidence: " + risk_findings.blocking_summary(state)
    )


def rejection(state: RunState) -> str:
    """Why COMPLETE was refused, naming the criteria the latest validation did not pass.

    A live ladder-20 run (Claude models, 2026-09-30) reached the plain refusal twice: the last
    milestone's validation left out the accepted milestone's criteria, and the Completion Owner
    could not tell what was missing or how to ask for it."""
    if missing := discussion_scope.output_refusal(state):
        return missing
    if review_only.enabled(state):
        try:
            outside = review_only.rejection(state, source_scope.snapshot(state["workspace"], state))
        except (OSError, ValueError, KeyError) as error:
            outside = "Completion rejected: the Review only check could not read the workspace: " + str(error)
        if outside:
            return outside
    try:
        if git_delivery.requirement(
            (state.get("goal_contract") or {}).get("body") or {}
        ) is not None and not git_delivery.ready(state, source_scope.snapshot(state["workspace"], state)):
            return "Git delivery requires the approved scoped commit and fresh verification of its exact revision."
    except (OSError, ValueError, KeyError) as error:
        return "Git delivery required: " + str(error)
    design = design_coverage.readiness(state)
    if not design.ready:
        record = (state.get("settings") or {}).get("design_manifest") or {}
        try:
            inventory_blockers = design_coverage.manifest.delivery_blockers(record) if record else []
        except (ValueError, OSError, KeyError, TypeError) as error:
            return f"{REFUSED}. Design references are missing or changed: {error}."
        if inventory_blockers:
            return f"{REFUSED}. Figma inventory still has unavailable required fonts/assets: " + "; ".join(
                inventory_blockers
            )
        found = design.gaps if design.gaps is not None else design_coverage.gaps(state)
        missing = ", ".join(found) or "changed or unbound design evidence"
        return f"{REFUSED}. Design coverage needs fresh independent evidence for: {missing}."
    validation = state.get("validation") or {}
    results = {row["id"]: row for row in validation.get("criterion_results", [])}
    gaps = [
        row["id"]
        for row in state.get("acceptance_criteria", [])
        if results.get(row["id"], {}).get("status") != "PASS" or not results.get(row["id"], {}).get("evidence_refs")
    ]
    # A failed validation never ran the runner's observations (#451): name its failed criteria first.
    if not (gaps and validation.get("verdict") != "PASS"):
        if not brief_evidence.ready(state, validation.get("source_revision")):
            return f"{REFUSED}. Original-brief output observations need fresh, intact runner proof for every declared format."
        if not risk_evidence.ready(state, validation.get("source_revision")):
            reason = risk_evidence.failure_reason(state)
            if reason:
                return (
                    f"{REFUSED}. The runner's lifecycle observation failed on this source: {reason}. "
                    "The product needs correcting (REWORK), not another report."
                )
            return f"{REFUSED}. Source-declared lifecycle promises need fresh, intact runner process-recovery proof."
    if not gaps:
        flow = validation.get("end_to_end_result") or {}
        if (
            "end_to_end_flow" in ((state.get("goal_contract") or {}).get("body") or {})
            and not flow.get("pending_human_criteria")
            and (flow.get("status") != "PASS" or not flow.get("evidence_refs") or not flow.get("summary", "").strip())
        ):
            detail = str(flow.get("summary") or "No independent flow evidence was supplied.").strip()
            return (
                f"{REFUSED}. The approved end_to_end_flow is {flow.get('status') or 'missing'} "
                f"or lacks independent evidence: {detail} "
                "Revalidate the approved flow; if it incorrectly assigns a later coordinator-owned step to this "
                "member, revise the plan through the normal approval gate while retaining that joint obligation. "
                "Local criteria alone cannot discharge the approved flow."
            )
        causes = _validation_causes(state, validation)
        return f"{REFUSED}. " + " ".join(causes) if causes else REFUSED
    return (
        f"{REFUSED}. The latest validation has no passing result for {', '.join(gaps)}; completion needs one "
        "validation that passes every criterion on the current source with nonempty evidence_refs for each PASS. "
        "Request CONTINUE with a next_task of "
        "kind=validate that lists every criterion (in a milestone run, on the current milestone: a validate "
        "task may recheck accepted milestones' criteria)."
    )


def _validation_causes(state: RunState, validation) -> list[str]:
    """What still blocks completion in a validation that passes every criterion, in words (#4557): the
    bare refusal left the Completion Owner, and then the person, unable to tell what to fix."""
    causes = []
    ids = unverified.ids(validation, [row["id"] for row in state.get("acceptance_criteria", [])])
    if ids:
        causes.append(
            f"The latest validation lists {', '.join(ids)} as unverified although it passes them; request "
            "CONTINUE with a next_task of kind=validate that checks them again."
        )
    failed = [
        f"{' '.join(str(row.get('command') or 'a check').split())[:80]} exited {row.get('exit_code')}"
        for row in validation.get("checks") or []
        if isinstance(row, dict) and row.get("exit_code") != 0
    ]
    if failed:
        causes.append("Its checks did not all pass: " + "; ".join(failed[:5]) + ".")
    modern = state.get("version", 2) >= 3
    severe = [
        f"{row.get('severity')} finding: {row.get('finding') or row.get('title') or ''}".strip()
        for row in validation.get("findings") or []
        if isinstance(row, dict)
        and (row.get("severity") in ("critical", "high") or (modern and row.get("blocking", True)))
    ]
    if severe:
        causes.append("It reports a blocking " + "; ".join(severe[:5]) + ".")
    return causes


def stale_validation(state: RunState, current):
    """How the saved validation belongs to another source, goal revision or task than the current one, or None.

    Issue #302: after an operator edited a paused run's source, --accept-completion gave only the generic
    refusal, which did not say that the missing step was a fresh validation."""
    validation = state.get("validation") or {}
    checked = validation.get("source_revision")
    if checked and checked != current["revision"]:
        return f"it checked source {checked[:12]}, but the workspace is now at {current['revision'][:12]}"
    contract = state.get("goal_contract") or {}
    if validation.get("contract_hash") and validation["contract_hash"] != contract.get("hash"):
        return (
            f"it belongs to goal revision {validation.get('contract_revision')}, "
            f"but the approved goal is now revision {contract.get('revision')}"
        )
    task = (state.get("current_task") or {}).get("id")
    if validation.get("task_id") and task and validation["task_id"] != task:
        return f"it belongs to task {validation['task_id']}, but the current task is {task}"
    return None


def completion_ready(
    state: RunState, decision, current, *, require_human_reviews=True, require_independent=True, require_delivery=True
):
    if discussion_scope.output_refusal(state, current):
        return False
    if require_delivery and not git_delivery.ready(state, current):
        return False
    if not review_only.ready(state, current):  # a Review only run changed a file outside review/
        return False
    if (state.get("settings") or {}).get("replay_recording", {}).get("checks") == "recorded":
        return False
    # Design coverage is an independent-validation obligation (sol / checkpoint).
    # The final-audit self-check probe passes require_independent=False and must
    # not demand design_results from the builder's self-assessment.
    if require_independent and not protected_oracles.ready(state, current.get("revision")):
        return False
    if require_independent and not brief_evidence.ready(state, current.get("revision")):
        return False
    if require_independent and not risk_evidence.ready(state, current.get("revision")):
        return False
    if require_independent and not design_coverage.ready(state):
        return False
    if not progressive_ready(state, current):
        return False
    if require_independent:
        replay = (state.get("validation") or {}).get("check_replay") or {}
        if (
            not isinstance(replay, dict)
            or not isinstance(replay.get("checks", []), list)
            or any(not command_receipt.completed(row) for row in replay.get("checks", []))
        ):
            return False
    if not logical_completion_ready(
        state, decision, current, require_human_reviews=require_human_reviews, require_independent=require_independent
    ):
        return False
    sol = cast(dict, state.get("validation", {}))
    pins = sol.get("evidence_hashes", {})
    if not pins:
        return False
    try:
        from . import autocode_regression as regression
    except ImportError:
        import autocode_regression as regression
    if not regression.complete(
        state,
        current["revision"],
        all_due=True,
        require_changed_code=require_independent,
        include_changed_code=require_independent,
    ):
        return False  # a bug fix needs the runner's passing regression proof for this exact source
    return all(Path(p).is_file() and file_hash(p) == h for p, h in pins.items())


def logical_completion_ready(
    state: RunState, decision, current, *, require_human_reviews=True, require_independent=True
):
    """Shared semantic eligibility; this never claims physical or current proof.

    Ordinary completion additionally keeps all protected/progressive/current
    receipt and byte-pin guards. Recorded simulation supplies separate archival
    authentication and cannot pass completion_ready.
    """
    human_only_gap = False
    if (
        require_independent
        and state.get("settings", {}).get("milestone_checkpoints", {}).get("enabled")
        and cast(dict, state.get("validation", {})).get("reviewer_role") != "tester"
    ):
        return False
    if require_independent and state.get("settings", {}).get("workflow", {}).get("mode") == "glm_final_audit_v2":
        review = cast(dict, state.get("validation", {}))
        if review.get("reviewer_role") != "task_planner" or review.get("final_audit") is not True:
            return False
    if state.get("version", 2) >= 3:
        try:
            from . import autocode_goals as goals
        except ImportError:
            import autocode_goals as goals
        try:
            goals.execution_guard(state, decision)
        except Paused:
            return False
        contract = cast(dict, state["goal_contract"])
        validation = cast(dict, state.get("validation", {}))
        human_ids = [c["id"] for c in contract["body"]["acceptance_criteria"] if c["human_review"]]
        human_only_gap = bool(human_ids) and goals.human_only_pending_validation(state, validation, human_ids[0])
        if (
            validation.get("contract_revision") != contract["revision"]
            or validation.get("contract_hash") != contract["hash"]
            or (state.get("current_task") and validation.get("task_id") != cast(dict, state["current_task"])["id"])
            or (require_human_reviews and goals.missing_human_reviews(state))
            or any(f.get("blocking", True) for f in validation.get("findings", []))
            or any(f.get("blocking", True) for f in decision.get("findings", []))
        ):
            return False
        if "end_to_end_flow" in contract["body"]:
            flow = validation.get("end_to_end_result", {})
            # A flow that ends in the person's approval completes with that bound approval (#195).
            awaits_review = human_only_gap and flow.get("status") == "NOT_VERIFIED"
            if (
                (flow.get("status") != "PASS" and not awaits_review)
                or not flow.get("evidence_refs")
                or not flow.get("summary", "").strip()
            ):
                return False
    sol = cast(dict, state.get("validation", {}))
    if decision.get("status") not in ("COMPLETE", "TASK_COMPLETE"):
        return False
    if state.get("findings_ledger"):
        try:
            from . import autocode_findings as findings_ledger
        except ImportError:
            import autocode_findings as findings_ledger
        if findings_ledger.blocking_entries(state):
            return False
    criteria = state.get("acceptance_criteria", [])
    if not criteria or criteria_definition(decision.get("acceptance_criteria", [])) != criteria_definition(criteria):
        return False
    if any(c["status"] != "verified" or not c["evidence"].strip() for c in decision["acceptance_criteria"]):
        return False
    if (sol.get("verdict") != "PASS" and not human_only_gap) or sol.get("criteria_revision") != state.get(
        "criteria_revision"
    ):
        return False
    if sol.get("source_revision") != current["revision"] or not sol.get("checks"):
        return False
    outcomes = sol.get("criterion_results", [])
    if sorted(r["id"] for r in outcomes) != sorted(c["id"] for c in criteria):
        return False
    if not human_only_gap and any(r["status"] != "PASS" or not r["evidence_refs"] for r in outcomes):
        return False
    if any(c["exit_code"] != 0 for c in sol["checks"]) or (
        unverified.ids(sol, [c["id"] for c in criteria]) and not human_only_gap
    ):
        return False
    return not any(f["severity"] in ("critical", "high") for f in sol.get("findings", []))


def artifact_review_request(state: RunState, decision, current):
    """Offer human acceptance when a conservative owner asks to validate only that gap.

    The probe tests the existing completion gate; it never changes the saved report,
    validation or human events. A human criterion's automated evidence is sufficient
    to *present* review, but only a user's bound receipt can satisfy acceptance.
    """
    try:
        from . import autocode_goals as goals
    except ImportError:
        import autocode_goals as goals
    if decision.get("status") == "CONTINUE":
        if (decision.get("next_task") or {}).get("kind") != "validate":
            return None  # never suppress an implementation or correction task
    elif decision.get("status") not in ("COMPLETE", "TASK_COMPLETE"):
        return None
    missing = goals.missing_human_reviews(state)
    if not missing:
        return None
    validation = state.get("validation") or {}
    replay = validation.get("check_replay") or {}
    if replay.get("verdict") != "PASS" or replay.get("source_revision") != current["revision"]:
        return None
    human = {
        row["id"] for row in cast(dict, state["goal_contract"])["body"]["acceptance_criteria"] if row["human_review"]
    }
    # The owner may correctly leave human acceptance unverified. Keep that report
    # unchanged, while checking every technical guard through the normal gate.
    probe = {
        **decision,
        "status": "TASK_COMPLETE",
        "acceptance_criteria": [
            {**row, "status": "verified"} if row["id"] in human else row
            for row in decision.get("acceptance_criteria", [])
        ],
    }
    if not completion_ready(state, probe, current, require_human_reviews=False):
        # Missing human-row prose must be repaired, not turned into another validation
        # task. Test eligibility with the real Validator references in an ephemeral
        # probe; never accept this substitute as the owner's report or human approval.
        refs = {row["id"]: row.get("evidence_refs", []) for row in validation.get("criterion_results", [])}
        empty = {
            row["id"]
            for row in probe["acceptance_criteria"]
            if row["id"] in human and not row.get("evidence", "").strip()
        }
        repair_probe = {
            **probe,
            "acceptance_criteria": [
                {**row, "evidence": ", ".join(refs.get(row["id"], []))} if row["id"] in empty else row
                for row in probe["acceptance_criteria"]
            ],
        }
        if empty and completion_ready(state, repair_probe, current, require_human_reviews=False):
            raise ValueError(
                "Human-review decision lacks current validation evidence for "
                + ", ".join(sorted(empty))
                + ": cite the existing Validator evidence while leaving human acceptance unverified; "
                "do not invent a user approval or request another validation solely for human acceptance"
            )
        return None
    return {
        "kind": "human_review",
        "criteria": missing,
        "decision_needed": "Review the current artifact and explicitly approve the listed criteria",
        "impact": "Completion requires the declared human acceptance of this validated artifact",
        "options": [],
        "discovered": "Independent evidence passed; human review remains",
        "proposed_delta": "",
    }
