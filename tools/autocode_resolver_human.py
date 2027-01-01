"""AutoResolver's request-only authority; publication never grants execution."""

from __future__ import annotations

try:
    from . import autocode_milestone_scope as milestone_scope
    from . import autocode_permission_progress as permission_progress
    from . import autocode_roles as roles
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_milestone_scope as milestone_scope
    import autocode_permission_progress as permission_progress
    import autocode_roles as roles
    import autocode_source_scope as source_scope

import copy
import json
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contract_identity
    from . import autocode_member_stop as member_stop
    from . import autocode_operational_disposition as disposition
    from . import autocode_operational_information as information
    from . import autocode_pause_command as pause_command
    from . import autocode_recovery_limits as recovery_limits
    from . import autocode_requirements_review as requirements_review
    from . import autocode_resolver_recommendation as recommendation
    from . import autocode_rewording_question as rewording
    from . import autocode_run_status as run_status
    from . import autocode_saved_names as saved_names
    from . import autocode_support as support
    from . import autocode_util as util
    from .autocode_goals import RESOLVER_PROPOSAL_KEY, RESOLVER_REQUEST_KEY
except ImportError:
    import autocode_contract_identity as contract_identity
    import autocode_member_stop as member_stop
    import autocode_operational_disposition as disposition
    import autocode_operational_information as information
    import autocode_pause_command as pause_command
    import autocode_recovery_limits as recovery_limits
    import autocode_requirements_review as requirements_review
    import autocode_resolver_recommendation as recommendation
    import autocode_rewording_question as rewording
    import autocode_run_status as run_status
    import autocode_saved_names as saved_names
    import autocode_support as support
    import autocode_util as util
    from autocode_goals import RESOLVER_PROPOSAL_KEY, RESOLVER_REQUEST_KEY


VERSION = 1
SCOPES = frozenset(
    {
        "clarification",
        "goal_approval",
        "permission",
        "goal_change",
        "human_review",
        "blocker",
        "operational_exhaustion",
        "intake",
    }
)
# The goal-approval deferral when the checkout changed after the Plan Reviewer's final review: a pull,
# a commit or an edit in the workspace. Planning restarts to review the plan against the current source.
SOURCE_MOVED: Final = "Final planning evidence must match the current source before approval"
PRIVATE: Final = RESOLVER_PROPOSAL_KEY
PUBLIC: Final = RESOLVER_REQUEST_KEY


def _contract(state: RunState):
    return contract_identity.approval_identity(state)


def _observed_source(state: RunState):
    if not state.get("workspace"):
        return None
    try:
        return {
            "revision": source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=support.snapshot)[
                "revision"
            ]
        }
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        return {"unavailable": type(error).__name__ + ": " + str(error)}


def _binding_core(state: RunState):
    """All binding fields except ``observed_source``, which requires hashing the workspace."""
    runtime = Path(__file__).resolve().parent
    interruptions = pending_interruptions(state.get("run_dir"))
    milestone = milestone_scope.key(state)
    passed = state.get("milestone_progress", {}).get(milestone, {}).get("best_passed")
    return {
        # A repaired runner changes the cause even when task source is unchanged.
        # Expire the old response hold; ordinary approval/admission checks still run.
        "runtime_sources": util.runtime_source_digest(runtime),
        "task_id": state.get("task_id"),
        "workspace": state.get("workspace"),
        "run_dir": state.get("run_dir"),
        "conversation_id": state.get("conversation_id"),
        "intake_input_hash": state.get("intake_input_hash"),
        "next_stage": state.get("next_stage"),
        "task": state.get("task"),
        "contract": _contract(state),
        "current_task": support.digest(state.get("current_task")),
        "milestone_progress": [milestone, passed] if passed is not None else None,
        "settings": support.digest(state.get("settings", {})),
        "answers": support.digest(state.get("answers", {})),
        "user_events": support.digest(state.get("user_events", [])),
        "active_stage": support.digest(state.get("active_stage")),
        "uncertain_artifacts": support.digest(state.get("uncertain_artifacts")),
        "pending_report_repair": support.digest(state.get("pending_report_repair")),
        "interruptions": interruptions,
        "source_snapshot": state.get("source_snapshot"),
        "source_revision": state.get("source_revision"),
        "validation": support.digest(state.get("validation", {})),
        "human_reviews": support.digest(state.get("human_reviews", {})),
        "planning": support.digest(state.get("planning", {})),
        "failure_history": support.digest(state.get("failure_history", {})),
        "accounting": {
            key: copy.deepcopy(state.get(key))
            for key in (
                "iteration",
                "active_seconds",
                "milestone_active_seconds",
                "automatic_recoveries_since_resume",
                "consecutive_timeout_recoveries",
                "automatic_timeout_recoveries",
                "automatic_capacity_recoveries",
                "automatic_permission_recoveries",
                "no_progress_batches",
            )
        },
    }


def _binding(state: RunState):
    """Stable state frontier; excludes publication/response bookkeeping itself."""
    binding = _binding_core(state)
    binding["observed_source"] = _observed_source(state)
    return copy.deepcopy(binding)


_DEFAULT_BINDING = _binding


def _matches_binding(state: RunState, expected) -> bool:
    """True iff ``expected == _binding(state)``, checking cheap fields before hashing the workspace (#4305)."""
    if _binding is not _DEFAULT_BINDING:
        return expected == _binding(state)
    if not isinstance(expected, dict) or "observed_source" not in expected:
        return False
    core = _binding_core(state)
    if len(expected) != len(core) + 1:
        return False
    for key, value in core.items():
        if key not in expected or expected[key] != value:
            return False
    return expected["observed_source"] == _observed_source(state)


def pending_interruptions(run_dir):
    """Accepted input not yet applied (queued interventions, a requested pause), bound into every request.

    While any is pending evaluate() defers, so a request staged now could never be published: its
    receipt would be bound to an inbox that applying the input empties (#486).
    """
    interruptions = {"pending": [], "pause_requested": False}
    if run_dir and Path(run_dir).is_dir():
        try:
            try:
                from . import autocode_interventions as inbox
            except ImportError:
                import autocode_interventions as inbox
            interruptions["pending"] = inbox.pending(Path(run_dir))
            interruptions["pause_requested"] = (Path(run_dir) / "pause-requested").exists()
        except (OSError, RuntimeError, ValueError) as error:
            interruptions["error"] = type(error).__name__ + ": " + str(error)
    return interruptions


def queue(
    state: RunState,
    scope,
    origin,
    *,
    request=None,
    questions=None,
    evidence=None,
    status="WAITING_FOR_USER",
    phase=None,
    next_stage=None,
):
    """Stage a nonpublic proposal. Only evaluate() may publish its controls."""
    if scope not in SCOPES or not isinstance(origin, dict) or not origin.get("stage"):
        raise ValueError("A human proposal needs a supported scope and runner-supplied origin")
    if status not in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL"):
        raise ValueError("Unsupported human publication status")
    proposal = {
        "version": VERSION,
        "scope": scope,
        "origin": copy.deepcopy(origin),
        "request": copy.deepcopy(request or {}),
        "questions": copy.deepcopy(questions or []),
        "evidence": copy.deepcopy(evidence or {}),
        "status": status,
        "phase": phase or status,
        "next_stage": next_stage,
        "previous_status": state.get("status"),
    }
    revision = proposal["request"].get("recommended_revision")
    if revision is not None:
        if scope != "blocker" or origin.get("stage") != "resolve":
            raise ValueError("Only a diagnosed Resolver blocker may propose a criterion revision")
        body = (state.get("goal_contract") or {}).get("body") or {}
        recommendation.compose(body, revision)
        before = {row["id"]: row["criterion"] for row in body["acceptance_criteria"]}
        lines = ["", "Recommended criterion corrections:"]
        for row in revision["acceptance_criteria"]:
            lines += [
                f"{row['id']} current: {json.dumps(before[row['id']])}",
                f"{row['id']} proposed: {json.dumps(row['criterion'])}",
            ]
        lines += [
            f"Reply exactly '{recommendation.ACCEPTANCE}' to install these corrections as a draft.",
            "The revised plan still needs review and its own approval token before building.",
        ]
        explanation = "\n".join(lines)
        request = proposal["request"]
        if not request["decision_needed"].endswith(explanation):
            request["decision_needed"] += explanation
        request["options"] = [
            recommendation.ACCEPTANCE,
            *[option for option in request.get("options", []) if option != recommendation.ACCEPTANCE],
        ]
        if len(proposal["questions"]) > 1:
            raise ValueError("A criterion revision must be presented as one explicit decision")
        if proposal["questions"]:
            proposal["questions"][0].update(
                question=request["decision_needed"], options=copy.deepcopy(request["options"])
            )
    if scope == "goal_approval" and status != "AWAITING_GOAL_APPROVAL":
        raise ValueError("Goal approval must keep its own approval boundary")
    if scope != "goal_approval" and not proposal["questions"] and not proposal["request"]:
        raise ValueError("A human proposal must retain its actual question or request")
    previous = state.get(PRIVATE)
    if previous is None:
        key = (state.get(PUBLIC) or {}).get("request_id")
        previous = (
            cast(dict, state.get("resolver", {}))
            .get("human_escalations", {})
            .get(key, {})
            .get("identity", {})
            .get("proposal")
        )
    if previous and {k: v for k, v in previous.items() if k != "previous_status"} == {
        k: v for k, v in proposal.items() if k != "previous_status"
    }:
        proposal["previous_status"] = previous["previous_status"]
    # Raw model issuer/receipt-shaped values remain data, never authority.
    state[PRIVATE] = proposal
    state.pop(PUBLIC, None)
    state.pop("user_request", None)
    state["pending_questions"] = []
    state.update({"status": "RESOLVER_PENDING", "phase": "RESOLVING"})
    if next_stage is not None:
        state["next_stage"] = next_stage
    return copy.deepcopy(proposal)


def internal_questions(state: RunState):
    proposal = state.get(PRIVATE) or {}
    return copy.deepcopy(proposal.get("questions", state.get("pending_questions", [])))


def _questions(proposal, key, reason):
    questions = copy.deepcopy(proposal["questions"])
    if not questions and proposal["scope"] != "goal_approval":
        request = proposal["request"]
        questions = [
            {
                "id": "resolver-" + key[:16],
                "question": request["decision_needed"],
                "why": request.get("impact", reason),
                "options": request.get("options", []),
                "proposed_default": "",
            }
        ]
    return questions


def _evidence_valid(proposal):
    try:
        evidence = proposal.get("evidence", {})
        if not isinstance(evidence, dict):
            return False
        pins = evidence.get("hashes", {})
        if not isinstance(pins, dict):
            return False
        return all(
            isinstance(path, str)
            and isinstance(digest, str)
            and Path(path).is_file()
            and support.file_hash(Path(path)) == digest
            for path, digest in pins.items()
        )
    except (OSError, ValueError, TypeError):
        return False


def _scope_proposal_refusal(state: RunState, proposal: dict) -> str | None:
    """Apply the shared runtime-limit and unrelated flaky-test refusal to a Resolver human proposal (#4626)."""
    try:
        from . import autocode_goals as goals
        from . import autocode_plan_defects as plan_defects
        from . import autocode_suite_flakes as suite_flakes
    except ImportError:
        import autocode_goals as goals
        import autocode_plan_defects as plan_defects
        import autocode_suite_flakes as suite_flakes
    req = proposal.get("request") or {}
    candidates = list(proposal.get("questions") or [])
    if req:
        candidates.append(
            {
                "id": str(proposal.get("scope") or "blocker"),
                "question": req.get("decision_needed") or "",
                "why": req.get("impact") or "",
                "options": req.get("options") or [],
            }
        )
    sources = goals.source_texts(state)
    flaky_tests = suite_flakes.observed_flaky_tests(state)
    for item in candidates:
        if isinstance(item, dict) and (refused := plan_defects.scope_question_refusal(item, sources, flaky_tests)):
            return refused
    return None


def _decision(state: RunState, proposal):
    """Evaluate permitted recovery or established human-only authority."""
    scope = proposal["scope"]
    # Asking for intent/permission is valid before a workspace exists. Its
    # absence is bound in the receipt; artifact review and joint finalization
    # below still require actual current source evidence. Asking is not execution.
    contract = state.get("goal_contract") or {}
    body = contract.get("body") or state.get("requirements_body") or {}
    if scope == "goal_approval":
        try:
            from . import autocode_changeset_barrier as changeset_barrier
        except ImportError:
            import autocode_changeset_barrier as changeset_barrier
        if (proposal.get("origin") or {}).get("stage") == "changeset_reapproval" and changeset_barrier.held_approval(
            state, queued_from=proposal.get("previous_status")
        ):
            return "escalate", "Only the user can release this exact approved plan from its change-set hold"
        token = f"r{contract.get('revision')}:{contract.get('hash')}"
        planning = state.get("planning") or {}
        if not contract or body.get("open_blocking_questions"):
            return "defer", "Resolve the draft questions before requesting approval"
        if state.get("settings", {}).get("joint_planning") and planning.get("final_token") != token:
            return "defer", "Independent planning must finish before requesting approval"
        if state.get("settings", {}).get("joint_planning"):
            # An adaptive-planning review that approved the draft is that plan's final review.
            final_stage = (
                "plan_finalize"
                if roles.planning_flow(state) == "v2"
                else (planning.get("adaptive") or {}).get("final_stage") or "finalize_plan"
            )
            final = planning.get("reports", {}).get(final_stage, {})
            record = next(
                (
                    row
                    for row in reversed(state.get("stages", []))
                    if (row.get("original_stage") or row.get("stage")) == final_stage
                    and row.get("output") == final.get("output")
                    and not row.get("rejected")
                ),
                None,
            )
            source = _binding(state)["observed_source"] or {}
            if not record or not source.get("revision") or record.get("source_revision") != source["revision"]:
                return "defer", SOURCE_MOVED
        if contract.get("approval_status") != "draft":
            return "reject", "This contract does not require a new approval"
        return "escalate", "Only the user can approve this exact sealed plan"
    if scope == "clarification":
        questions = proposal["questions"]
        declared = body.get("open_blocking_questions") or []
        review = requirements_review.accepts(state, proposal)
        approved_wording = rewording.accepts(state, proposal)
        if not (review or approved_wording) and (not questions or any(q not in declared for q in questions)):
            return "reject", "Clarification must match the validated draft questions"
        for question in questions:
            answer = state.get("answers", {}).get(question.get("id"))
            if (
                answer
                and answer.get("actor") == "user_cli"
                and answer in state.get("user_events", [])
                and answer.get("question") == question
            ):
                return "defer", "An authenticated answer already exists; resolve it internally first"
        return "escalate", (
            "Only the user can confirm what Requirements understood before planning"
            if review
            else "Only the user can change wording they approved"
            if approved_wording
            else "The validated draft requires user intent absent from authenticated saved answers"
        )
    if scope in ("permission", "goal_change"):
        request = proposal["request"]
        if request.get("kind") != scope or not request.get("decision_needed") or not request.get("impact"):
            return "reject", "Material decisions need the exact structured request and impact"
        if scope == "goal_change" and (refused := _scope_proposal_refusal(state, proposal)):
            return "reject", refused
        return "escalate", "The requested change is outside autonomous permission or contract authority"
    if scope == "human_review":
        requested = set(proposal["request"].get("criteria") or [])
        required = {row["id"] for row in body.get("acceptance_criteria", []) if row.get("human_review")}
        if not requested or not requested <= required or not proposal["evidence"].get("review_token"):
            return "reject", "Human review requires declared criteria and their current artifact token"
        source = _binding(state)["observed_source"] or {}
        validation = state.get("validation") or {}
        try:
            from . import autocode_goals as goals
        except ImportError:
            import autocode_goals as goals
        technical_pass = validation.get("verdict") == "PASS" or all(
            goals.human_only_pending_validation(state, validation, cid) for cid in requested
        )
        if (
            not technical_pass
            or not source.get("revision")
            or validation.get("source_revision") != source["revision"]
            or not _evidence_valid({"evidence": {"hashes": validation.get("evidence_hashes", {})}})
        ):
            return "defer", "Current independent technical validation must precede human artifact review"
        return "escalate", "The approved acceptance boundary explicitly requires a human review"
    if scope == "intake":
        if (
            proposal["origin"].get("stage") != "resolver_intake"
            or not state.get("conversation_id")
            or not state.get("intake_input_hash")
        ):
            return "reject", "Only the resolver intake adapter can publish a project-free question"
        return "escalate", "The resolver needs user intent before a project or contract can be established"
    evidence = proposal["evidence"]
    if disposition.refused(state, proposal):
        return "hold", disposition.MESSAGE
    if scope == "blocker" and (refused := _scope_proposal_refusal(state, proposal)):
        return "reject", refused
    if scope != disposition.SCOPE and evidence.get("recovery_available"):
        return "recover", "A permitted bounded recovery remains; do not ask the user yet"
    # These references must be constructed from recorded runner evidence, not
    # copied from model output. Their concrete pins are rechecked by the caller.
    origin_stage = proposal["origin"].get("stage")
    if origin_stage in ("resolve", "resolve_repair") and evidence.get("diagnosis") and evidence.get("output"):
        resolved = next(
            (
                row
                for row in reversed(state.get("stages", []))
                if row.get("stage") == origin_stage
                and row.get("output") == evidence["output"]
                and row.get("exit_code") == 0
                and not row.get("rejected")
                and not row.get("changed_files")
            ),
            None,
        )
        if resolved:
            return "escalate", "The read-only AutoResolver diagnosed the blocker but could not resolve it"
    recorded = cast(dict, state.get("resolver", {})).get("operational_diagnostics", [])
    receipt = (
        cast(dict, state.get("resolver", {})).get("operational_receipts", {}).get(evidence.get("resolver_receipt_id"))
    )
    if (
        evidence.get("resolver_receipt_id") in recorded
        and isinstance(receipt, dict)
        and receipt.get("runner_owned")
        and receipt.get("stage") == "resolver"
        and receipt.get("decision", {}).get("action") == "hold"
        and receipt.get("receipt", {}).get("evaluation_binding") == _binding(state)
    ):
        return "escalate", "Recorded AutoResolver recovery is exhausted or has no safe permitted next action"
    return "defer", "This blocker needs internal AutoResolver investigation before any human request"


def evaluate(state: RunState):
    """Serialized writer boundary. Readers must use projection(), never this."""
    proposal = state.get(PRIVATE)
    if not proposal:
        return "none"
    if proposal.get("version") != VERSION or proposal.get("scope") not in SCOPES:
        raise ValueError("Malformed internal human proposal")
    if not _evidence_valid(proposal):
        raise ValueError("Resolver request evidence changed before publication")
    binding = _binding(state)
    if any(binding["interruptions"].values()):
        state.setdefault("resolver", {})["human_disposition"] = {
            "action": "defer",
            "reason": "Reconcile accepted input or the requested pause before asking for a decision",
        }
        return "defer"
    action, reason = _decision(state, proposal)
    if action != "escalate":
        state.setdefault("resolver", {})["human_disposition"] = {"action": action, "reason": reason}
        return action
    if proposal["scope"] == "permission":
        hold = permission_progress.exhausted(state.get("resolver") or {}, binding)
        if hold:
            state.pop(PRIVATE, None)
            state.pop(PUBLIC, None)
            state.pop("user_request", None)
            state["pending_questions"] = []
            state.setdefault("resolver", {})["human_disposition"] = {"action": "hold", **hold}
            run_status.pause(state, permission_progress.STATUS, hold["reason"])
            return "permission_loop"
    identity = {
        "version": VERSION,
        "issuer": "resolver",
        "binding": binding,
        "proposal": proposal,
        "action": action,
        "reason": reason,
    }
    key = support.digest(identity)
    ledger = state.setdefault("resolver", {}).setdefault("human_escalations", {})
    existing = ledger.get(key)
    if existing and existing.get("status") == "consumed":
        state.pop(PRIVATE, None)
        state.setdefault("resolver", {})["human_disposition"] = {
            "action": "hold",
            "reason": "This exact request was already answered; reevaluate the saved response internally",
        }
        return "consumed"
    _publish(state, identity)
    return action


def permission_hold(state: RunState):
    """An unchanged permission-loop pause cannot be bypassed with plain resume."""
    if state.get("status") != permission_progress.STATUS:
        return None
    return permission_progress.exhausted(state.get("resolver") or {}, _binding(state))


def _publish(state: RunState, identity):
    """Publish an evaluated identity as this run's one answerable request."""
    key = support.digest(identity)
    proposal = identity["proposal"]
    ledger = state["resolver"]["human_escalations"]
    existing = ledger.get(key)
    entry = {
        "identity": identity,
        "receipt_hash": support.digest(identity),
        "status": "pending",
        "issued_at": existing["issued_at"] if existing else support.now(),
    }
    ledger[key] = entry
    # Publication replaces any live request; a run has at most one answerable
    # request, and retired ones must not linger as pending forever.
    for other_key, other in ledger.items():
        if other_key != key and other.get("status") == "pending":
            other.update(
                status="superseded",
                superseded_at=support.now(),
                superseded_reason="AutoResolver published a newer request for this run",
            )
    questions = _questions(proposal, key, identity["reason"])
    public = {
        "version": VERSION,
        "issuer": "resolver",
        "request_id": key,
        "request_token": support.digest({"request_id": key, "binding": identity["binding"]}),
        "scope": proposal["scope"],
        "receipt_hash": entry["receipt_hash"],
        "questions": questions,
        "request": copy.deepcopy(proposal["request"]),
        "reason": identity["reason"],
    }
    state[PUBLIC] = public
    state["pending_questions"] = copy.deepcopy(questions)
    if proposal["request"]:
        state["user_request"] = copy.deepcopy(proposal["request"])
    else:
        state.pop("user_request", None)
    state.update({"status": proposal["status"], "phase": proposal["phase"]})
    if proposal.get("next_stage") is not None:
        state["next_stage"] = proposal["next_stage"]
    state.pop(PRIVATE, None)
    return copy.deepcopy(public)


def rebind_stale(state: RunState, request_id, request_token):
    """Re-publish a stranded request so an operator decision applies once.

    The operator displayed a request, the saved state then changed (for example
    a tree edit while paused), and their decision command now carries a token
    bound to the old frontier. The token is authentic for exactly that request,
    so the identical request is re-published under the current binding and the
    decision applies in the same invocation. A request already re-published
    with identical content by the writer boundary is accepted as the one the
    operator answered. Consumed, forged, diverged, interruption-shadowed or
    evidence-invalid requests are never re-bound.
    """
    ledger = cast(dict, state.get("resolver", {}) or {}).get("human_escalations") or {}
    entries = ([request_id] if request_id in ledger else []) + [key for key in ledger if key != request_id]
    for key in entries:
        entry = ledger.get(key) or {}
        identity = entry.get("identity") or {}
        if (
            identity.get("issuer") != "resolver"
            or support.digest(identity) != key
            or not request_token
            or support.digest({"request_id": key, "binding": identity.get("binding")}) != request_token
        ):
            continue
        if entry.get("status") == "consumed":
            return None
        if disposition.refused(state, identity.get("proposal")):
            return None
        live = current(state)
        proposal = identity["proposal"]
        if entry.get("status") == "superseded":
            live_entry = ledger.get((live or {}).get("request_id")) or {}
            live_proposal = (live_entry.get("identity") or {}).get("proposal") or {}
            # The operator answered the question text and request body; a
            # republication that preserves exactly those is the same ask.
            # Artifact review additionally pins its evidence identity.
            same = (
                live is not None
                and live_entry.get("status") == "pending"
                and live_proposal.get("scope") == proposal.get("scope")
                and live_proposal.get("request") == proposal.get("request")
                and live_proposal.get("questions") == proposal.get("questions")
                and (
                    proposal.get("scope") != "human_review" or live_proposal.get("evidence") == proposal.get("evidence")
                )
            )
            if same:
                return copy.deepcopy(live)
            if live is None and state.get("status") in (
                "WAITING_FOR_USER",
                "AWAITING_GOAL_APPROVAL",
                "RESOLVER_PENDING",
            ):
                pending_entry = pending_issued(state)
                pending_identity = (pending_entry or {}).get("identity") or {}
                candidate_proposal = pending_identity.get("proposal") or state.get(PRIVATE) or {}
                same_pending = (
                    isinstance(candidate_proposal, dict)
                    and candidate_proposal.get("scope") == proposal.get("scope")
                    and candidate_proposal.get("request") == proposal.get("request")
                    and candidate_proposal.get("questions") == proposal.get("questions")
                    and (
                        proposal.get("scope") != "human_review"
                        or candidate_proposal.get("evidence") == proposal.get("evidence")
                    )
                )
                binding = _binding(state)
                if (
                    same_pending
                    and proposal.get("status") in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL")
                    and not any(binding["interruptions"].values())
                    and _evidence_valid(candidate_proposal)
                ):
                    reborn = {
                        "version": VERSION,
                        "issuer": "resolver",
                        "binding": binding,
                        "proposal": candidate_proposal,
                        "action": pending_identity.get("action") or identity["action"],
                        "reason": pending_identity.get("reason") or identity["reason"],
                    }
                    if isinstance(pending_entry, dict):
                        pending_entry.update(
                            status="superseded",
                            superseded_at=support.now(),
                            superseded_reason="Re-bound to the current run state for the operator decision",
                        )
                    return _publish(state, reborn)
            return None
        if state.get("status") not in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL", "RESOLVER_PENDING"):
            return None
        if state.get("status") == "RESOLVER_PENDING" and proposal.get("status") not in (
            "WAITING_FOR_USER",
            "AWAITING_GOAL_APPROVAL",
        ):
            return None
        binding = _binding(state)
        if any(binding["interruptions"].values()) or not _evidence_valid(proposal):
            return None
        reborn = {
            "version": VERSION,
            "issuer": "resolver",
            "binding": binding,
            "proposal": proposal,
            "action": identity["action"],
            "reason": identity["reason"],
        }
        entry.update(
            status="superseded",
            superseded_at=support.now(),
            superseded_reason="Re-bound to the current run state for the operator decision",
        )
        return _publish(state, reborn)
    return None


def retained(state: RunState):
    """Authenticate the saved publication only; grants no current answer authority.

    Recovery may retire an obsolete internal request after checking its current
    cause itself. Readers and answer admission still use ``current`` below.
    This check is pure: neither source files nor the current runtime are read.
    """
    public = state.get(PUBLIC)
    if not isinstance(public, dict) or public.get("version") != VERSION or public.get("issuer") != "resolver":
        return None
    try:
        entry = cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(public.get("request_id"))
    except (AttributeError, TypeError):
        return None
    if not isinstance(entry, dict) or entry.get("status") != "pending":
        return None
    try:
        identity = entry["identity"]
        key = support.digest(identity)
        if (
            identity.get("issuer") != "resolver"
            or identity.get("action") != "escalate"
            or key != public["request_id"]
            or entry["receipt_hash"] != key
            or state.get("status") != identity["proposal"]["status"]
            or public["receipt_hash"] != key
            or public["request_token"] != support.digest({"request_id": key, "binding": identity["binding"]})
            or public["scope"] != identity["proposal"]["scope"]
            or public["reason"] != identity["reason"]
            or public["request"] != identity["proposal"]["request"]
            or public["questions"] != _questions(identity["proposal"], key, identity["reason"])
            or public["questions"] != state.get("pending_questions", [])
            or public["request"] != state.get("user_request", {})
        ):
            return None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return copy.deepcopy(public)


def _fresh_retained(state: RunState, *, recovery=False):
    """One saved publication/frontier answer for public and Core-only readers."""
    public = retained(state)
    if public:
        try:
            identity = state["resolver"]["human_escalations"][public["request_id"]]["identity"]
            proposal = identity["proposal"]
            allowed = (
                public["scope"] == disposition.SCOPE and disposition.saved_disposition(state, proposal) == "machinery"
                if recovery
                else not disposition.refused(state, proposal)
            )
            if allowed and _matches_binding(state, identity["binding"]) and _evidence_valid(proposal):
                return public
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
    return None


def current(state: RunState):
    """Read-only receipt and fresh frontier verification for answer authority."""
    return _fresh_retained(state)


def recovery_request(state: RunState):
    """Core may inspect an authentic old machinery ask without republishing it."""
    return _fresh_retained(state, recovery=True)


def queued_operational(state: RunState):
    """Authenticated runner-held operational_exhaustion proposal still queued at RESOLVER_PENDING."""
    if state.get("status") != "RESOLVER_PENDING" or current(state) is not None:
        return None
    proposal = state.get(PRIVATE)
    if not isinstance(proposal, dict) or proposal.get("scope") != "operational_exhaustion":
        return None
    if not _evidence_valid(proposal):
        return None
    evidence = proposal.get("evidence")
    receipt_id = evidence.get("resolver_receipt_id") if isinstance(evidence, dict) else None
    if not isinstance(receipt_id, str) or not receipt_id:
        return None
    receipt = (cast(dict, state.get("resolver", {})).get("operational_receipts") or {}).get(receipt_id)
    if not (
        isinstance(receipt, dict)
        and receipt.get("runner_owned")
        and receipt.get("stage") == "resolver"
        and (receipt.get("decision") or {}).get("action") == "hold"
        and _matches_binding(state, (receipt.get("receipt") or {}).get("evaluation_binding"))
    ):
        return None
    return copy.deepcopy(proposal)


def cli_token(state: RunState, token, request_id=None):
    """Read the CLI's ``-`` token selector back out of the run it names (#2958).

    The token is the digest of this run's own saved request identity, so naming the run already
    names its value: the secret never has to appear in a shown command, a terminal, a log or a
    relayed channel message. The option still has to be present to ask, which is what keeps an
    ambient value from authorizing anything, and reading it back grants nothing the saved run
    does not already hold. A named request resolves only from an authentic ledger entry;
    anything else leaves the selector untouched so the caller's own refusal still names the gap.
    """
    if token != "-":
        return token
    if request_id:
        entry = (cast(dict, state.get("resolver", {}) or {}).get("human_escalations") or {}).get(request_id) or {}
        identity = entry.get("identity") or {}
        if identity.get("issuer") == "resolver" and support.digest(identity) == request_id:
            return support.digest({"request_id": request_id, "binding": identity["binding"]})
        return token
    public = current(state)
    if public:
        return public["request_token"]
    entry = pending_issued(state)
    if entry:
        identity = entry.get("identity") or {}
        proposal = identity.get("proposal") or {}
        if (
            identity.get("issuer") == "resolver"
            and proposal.get("status") in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL")
            and not disposition.refused(state, proposal)
        ):
            key = support.digest(identity)
            return support.digest({"request_id": key, "binding": identity.get("binding")})
    return token


def projection(state: RunState):
    public = current(state)
    saved_status = state.get("status")
    status = (
        "RESOLVER_PENDING"
        if not public and saved_status in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL")
        else saved_status
    )
    result = {
        "status": status,
        "saved_status": saved_status,
        "human_request_authorized": public is not None,
        "human_escalation": public,
        "pending_questions": public["questions"] if public else [],
        "user_request": public["request"] if public else None,
    }
    result["needs_publication"] = needs_publication(state, result)
    return result


def needs_publication(state: RunState, public=None) -> bool:
    """A genuine decision needs publishing; a settled machinery disposition does not."""
    public = projection(state) if public is None else public
    if (
        state.get(PUBLIC)
        and public.get("status") == "RESOLVER_PENDING"
        and public.get("saved_status") in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL")
    ):
        return True
    proposal = state.get(PRIVATE) or {}
    return bool(
        state.get("status") == "RESOLVER_PENDING"
        and proposal
        and ((state.get("resolver") or {}).get("human_disposition") or {}).get("action")
        not in ("defer", "recover", "hold")
        and proposal.get("scope") != "operational_exhaustion"
        and not (proposal.get("evidence") or {}).get("resolver_receipt_id")
    )


def decision_state(state: RunState, public=None) -> RunState:
    """Read-only presentation of a published decision at its current authorization frontier.

    Readers cannot republish a stale request. They name the ordinary continuation
    that lets the writer re-evaluate it instead of offering an expired answer or
    approval. Legacy questions without a Resolver publication keep their contract.
    The original checkpoint still owns controller observations and action tokens.
    """
    if not state.get(PUBLIC) or state.get("status") not in (
        "WAITING_FOR_USER",
        "AWAITING_GOAL_APPROVAL",
        "RESOLVER_PENDING",
    ):
        return state
    public = projection(state) if public is None else public
    return cast(
        "RunState",
        {
            **state,
            **{key: public[key] for key in ("status", "pending_questions", "user_request") if key in public},
            PUBLIC: public.get("human_escalation"),
        },
    )


def pending_issued(state: RunState):
    """The published receipt's pending ledger entry, including one a settings write left stale."""
    public = state.get(PUBLIC) or {}
    entry = ((state.get("resolver") or {}).get("human_escalations") or {}).get(public.get("request_id"))
    if (
        isinstance(entry, dict)
        and entry.get("status") == "pending"
        and support.digest(entry.get("identity") or {}) == public.get("request_id")
    ):
        return entry
    return None


def _consumed_proposal(state: RunState, proposal):
    """Recognize an answered proposal without rebinding it to changed accounting."""
    resolver = state.get("resolver") or {}
    ledger = resolver.get("human_escalations") or {}
    if not isinstance(ledger, dict):
        return False
    contract = _contract(state)
    task = support.digest(state.get("current_task"))
    for key, entry in ledger.items():
        if not isinstance(entry, dict) or entry.get("status") != "consumed":
            continue
        identity = entry.get("identity") or {}
        if not isinstance(identity, dict):
            continue
        binding = identity.get("binding") or {}
        response = entry.get("response") or {}
        if not isinstance(binding, dict) or not isinstance(response, dict):
            continue
        if (
            identity.get("issuer") == "resolver"
            and identity.get("action") == "escalate"
            and support.digest(identity) == key
            and entry.get("receipt_hash") == key
            and binding.get("contract") == contract
            and binding.get("current_task") == task
            and identity.get("proposal") == proposal
            and response.get("actor") == "user_cli"
            and response.get("request_id") == key
            and response.get("request_token") == support.digest({"request_id": key, "binding": binding})
            and response.get("action") in ("provide_information", "leave_paused")
            and response in resolver.get("human_responses", [])
        ):
            return True
    return False


def restage_pending(state: RunState):
    """Retain an unanswered request when a valid duplicate review is accepted.

    Restaging preserves its questions, origin and evidence. evaluate() remains
    the only publisher and verifies the current frontier; neither a marker nor
    a consumed response authorizes another question or execution.
    """
    proposal = state.get(PRIVATE)
    if proposal is not None and _consumed_proposal(state, proposal):
        return False
    if proposal is None:
        entry = pending_issued(state)
        if entry is None:
            return False
        public = state[PUBLIC]
        identity = entry["identity"]
        key = public["request_id"]
        binding = identity.get("binding") or {}
        if (
            identity.get("issuer") != "resolver"
            or identity.get("action") != "escalate"
            or public.get("version") != VERSION
            or public.get("issuer") != "resolver"
            or entry.get("receipt_hash") != key
            or public.get("receipt_hash") != key
            or public.get("request_token") != support.digest({"request_id": key, "binding": binding})
            or binding.get("contract") != _contract(state)
            or binding.get("current_task") != support.digest(state.get("current_task"))
        ):
            return False
        proposal = identity["proposal"]
    if disposition.refused(state, proposal):
        return False
    if (
        not isinstance(proposal, dict)
        or proposal.get("version") != VERSION
        or proposal.get("scope") not in SCOPES
        or not _evidence_valid(proposal)
    ):
        raise ValueError("Pending Resolver request has invalid proposal or evidence")
    # A request saved before the code-name rename names its stage the old way; it is queued again
    # under the job name the run now has (autocode_saved_names), with its questions and evidence as saved.
    queue(
        state,
        proposal["scope"],
        saved_names.renamed(proposal["origin"]),
        request=proposal["request"],
        questions=proposal["questions"],
        evidence=proposal["evidence"],
        status=proposal["status"],
        phase=proposal["phase"],
        next_stage=saved_names.rename(proposal["next_stage"]),
    )
    return True


def refresh_stranded(state: RunState, *, scope_question: bool = False):
    """Reissue an authentic published request stranded solely by a runtime repair.

    A request is bound to AutoCode's own code (``runtime_sources``), so updating AutoCode expires every
    question it left waiting; a refresh that reissued only workspace-scope questions left a provider's
    budget question expired for good, and the view offered a refresh that changed nothing (2026-12-31).
    No source, contract, settings, accounting or other frontier change is accepted, nor a request the
    disposition retires (an old machinery question is evidence, never reissued). Publication grants
    no answer, plan approval or execution authority. With ``scope_question`` only a core-assigned
    workspace-scope question qualifies, as before, also from the refused action's PAUSED_INVALID_OUTPUT;
    its caller still validates the exact repository assignment. Otherwise the request (a question or
    a limit's request-only ask) is reissued only at its own pause and only after AutoCode's code changed.
    """
    live = current(state)
    if live:
        return live
    entry = pending_issued(state)
    if not entry:
        return None
    identity = entry["identity"]
    proposal = identity.get("proposal") or {}
    questions = proposal.get("questions") or []
    previous = identity.get("binding") or {}
    if scope_question:
        if (
            not questions
            or proposal.get("scope") not in ("clarification", "intake")
            or any(not str(row.get("id", "")).startswith("workspace-scope-") for row in questions)
            or state.get("status") not in (proposal.get("status"), "PAUSED_INVALID_OUTPUT")
        ):
            return None
    elif state.get("status") != proposal.get("status") or disposition.refused(state, proposal):
        return None
    try:
        binding = _binding(state)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None  # an unreadable frontier (an unsealed contract) refreshes nothing, as in current()
    if (not scope_question and binding["runtime_sources"] == previous.get("runtime_sources")) or (
        {key: value for key, value in binding.items() if key != "runtime_sources"}
        != {key: value for key, value in previous.items() if key != "runtime_sources"}
        or any(binding["interruptions"].values())
        or not _evidence_valid(proposal)
    ):
        return None
    # Reconstruct the old publication from its digest-authenticated ledger entry.
    # Comparing the entire public body also rejects edited questions or tokens.
    checked = copy.deepcopy(state)
    expected = _publish(checked, identity)
    if state.get(PUBLIC) != expected or state.get("pending_questions") != checked["pending_questions"]:
        return None
    if entry.get("receipt_hash") != expected["receipt_hash"]:
        return None
    return _publish(state, {**identity, "binding": binding})


def supersede_assigned_scope(state: RunState, published, remaining, receipt):
    """Retire an exact core-assigned scope question without fabricating a user answer."""
    if current(state) != published or published.get("scope") not in ("clarification", "intake"):
        raise ValueError("Repository assignment no longer matches the pending request")
    entry = state["resolver"]["human_escalations"][published["request_id"]]
    proposal = entry["identity"]["proposal"]
    entry.update(status="superseded", superseded_at=support.now(), assignment=copy.deepcopy(receipt))
    state.pop(PUBLIC, None)
    state.pop(PRIVATE, None)
    state.pop("user_request", None)
    state["pending_questions"] = remaining
    if remaining:
        queue(
            state,
            proposal["scope"],
            proposal["origin"],
            questions=remaining,
            evidence=proposal.get("evidence"),
            status=proposal["status"],
            phase=proposal.get("phase"),
            next_stage=proposal.get("next_stage"),
        )


def withdrawn(state: RunState):
    """The last active operational proposal if withdrawn and no other request is open.

    Re-publishing an identity keeps its first issued_at, so its latest withdrawal or response
    identifies the current frontier. A consumed response is never a withdrawn request.
    """
    ledger = (state.get("resolver") or {}).get("human_escalations") or {}
    entries = (
        [(key, entry) for key, entry in ledger.items() if isinstance(entry, dict)] if isinstance(ledger, dict) else []
    )
    if state.get(PUBLIC) or state.get(PRIVATE) or not entries:
        return None

    def activity(item):
        entry = item[1]
        response = entry.get("response")
        return max(
            str(entry.get("issued_at") or ""),
            str(entry.get("superseded_at") or ""),
            str(response.get("at") or "") if isinstance(response, dict) else "",
        )

    key, entry = max(entries, key=activity)
    identity = entry.get("identity") or {}
    if entry.get("status") != "superseded" or identity.get("issuer") != "resolver" or support.digest(identity) != key:
        return None
    proposal = identity.get("proposal") or {}
    return copy.deepcopy(proposal) if proposal.get("scope") == "operational_exhaustion" else None


def stale_request_message(state: RunState):
    """How to answer after the displayed request stopped being current."""
    live = current(state)
    if live:
        return (
            "This request is out of date; a newer AutoResolver request is active. "
            "Answer request " + live["request_id"] + " with its own token."
        )
    step = member_stop.next_step(state)  # A relaunch asks nothing at an answered member's stop (#541).
    if step:
        return "This request was already answered and no question is open. " + step
    parts = ["autocode"]
    if state.get("workspace"):
        parts.append("--workspace " + shlex.quote(str(state["workspace"])))
    if state.get("run_dir"):
        parts.append("--run-dir " + shlex.quote(str(state["run_dir"])))
    parts.append("--no-chat")
    return (
        "This request is out of date (the run or AutoCode changed since it was shown). "
        "Run `" + " ".join(parts) + "` to publish a fresh request, then answer with its token."
    )


def require_response(state: RunState, request_id, request_token):
    public = current(state)
    if public and public["request_id"] == request_id and public["request_token"] == request_token:
        return public
    # A saved request whose token the caller reproduced exactly is stale, not
    # forged: the frontier moved after it was displayed, or a newer request
    # superseded it.
    entry = cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(request_id) or {}
    identity = entry.get("identity") or {}
    if disposition.refused(state, identity.get("proposal")):
        raise ValueError(disposition.MESSAGE)
    if (
        entry.get("status") in ("pending", "superseded")
        and identity.get("issuer") == "resolver"
        and support.digest({"request_id": request_id, "binding": identity.get("binding")}) == request_token
    ):
        raise ValueError(stale_request_message(state))
    raise ValueError("Human response requires the exact current AutoResolver request and token")


def supersede_operational(state: RunState, reason):
    """Withdraw only a resolver-issued or queued operational request after explicit repair."""
    public = state.get(PUBLIC) or {}
    key = public.get("request_id")
    entry = cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(key)
    if not isinstance(entry, dict) or entry.get("status") != "pending":
        queued = queued_operational(state)
        if not queued:
            return False
        state.pop(PRIVATE, None)
        if state.get("status") == "RESOLVER_PENDING" and not state.get("pending_questions"):
            origin = queued.get("origin") if isinstance(queued.get("origin"), dict) else {}
            previous = origin.get("pause_status") or queued.get("previous_status")
            run_status.pause(
                state,
                cast(str, previous) if str(previous).startswith("PAUSED_") else "PAUSED_RESOLVER",
                state.get("stop_reason") or queued.get("summary") or reason,
            )
        return True
    identity = entry.get("identity") or {}
    proposal = identity.get("proposal") or {}
    if (
        support.digest(identity) != key
        or identity.get("issuer") != "resolver"
        or proposal.get("scope") not in ("operational_exhaustion", "blocker")
    ):
        return False
    issued = _questions(proposal, key, identity["reason"])
    state["pending_questions"] = [q for q in state.get("pending_questions", []) if q not in issued]
    if state.get("user_request") == proposal["request"]:
        state.pop("user_request", None)
    entry.update(status="superseded", superseded_at=support.now(), superseded_reason=reason)
    state.pop(PUBLIC, None)
    if state.get("status") == "WAITING_FOR_USER" and not state["pending_questions"]:
        previous = proposal["origin"].get("pause_status") or proposal.get("previous_status")
        run_status.pause(state, cast(str, previous) if str(previous).startswith("PAUSED_") else "PAUSED_RESOLVER")
    return True


def withdraw_queued_operational(state: RunState, stage) -> bool:
    """Withdraw the operational request queued, not yet published, for a stop at ``stage``; True if it did.

    ``supersede_operational`` withdraws the published one. A request AutoResolver deferred stays queued
    in RESOLVER_PENDING, and ``release_stranded_operational`` would return it to its pause later. Once a
    person sets the stopped attempt aside, the request asks about an attempt that no longer exists, so it
    is withdrawn too (#3159). The abandonment's own ``stage_abandoned`` event records why.
    """
    proposal = state.get(PRIVATE) or {}
    if (
        proposal.get("scope") not in ("operational_exhaustion", "blocker")
        or (proposal.get("origin") or {}).get("stage") != stage
    ):
        return False
    state.pop(PRIVATE, None)
    return True


RESPONSE_RECEIVED = (
    "AutoResolver received the human response; no execution, approval or additional allowance was authorized."
)


def release_stranded_operational(state: RunState):
    """Return a queued operational request that can never be published to its pause; True if it did.

    Its resolver receipt is bound to a frontier that has since moved (an earlier version staged it
    while input was pending, #486), so evaluate() defers it for good and the run would sit in
    RESOLVER_PENDING, which a plain resume admits. Back at its pause, it is asked again under a fresh
    receipt. A scheduled internal diagnosis, or input still pending, leaves it alone.
    """
    proposal = state.get(PRIVATE) or {}
    if disposition.refused(state, proposal):
        return False
    pause = str((proposal.get("origin") or {}).get("pause_status") or "")
    if (
        proposal.get("scope") != "operational_exhaustion"
        or state.get("status") != "RESOLVER_PENDING"
        or not pause.startswith("PAUSED_")
        or (state.get("next_stage") == "resolve" and state.get("resolution_request"))
    ):
        return False
    binding = _binding(state)
    if any(binding["interruptions"].values()):
        return False
    resolver = state.get("resolver") or {}
    receipt = resolver.get("operational_receipts", {}).get((proposal.get("evidence") or {}).get("resolver_receipt_id"))
    if isinstance(receipt, dict) and receipt.get("receipt", {}).get("evaluation_binding") == binding:
        return False
    state.pop(PRIVATE, None)
    run_status.pause(state, pause)
    return True


def respond_operational(state: RunState, request_id, request_token, action, text=""):
    """Store human input for the resolver; this is not retry or approval consent."""
    old = cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(request_id, {})
    if disposition.refused(state, (old.get("identity") or {}).get("proposal")):
        raise ValueError(disposition.MESSAGE)
    if old.get("status") == "consumed":
        response = old.get("response") or {}
        if (
            response.get("request_token") == request_token
            and response.get("action") == action
            and response.get("text") == text
            and response.get("actor") == "user_cli"
        ):
            return copy.deepcopy(response)
        raise ValueError("This AutoResolver request was already answered with a different response")
    public = require_response(state, request_id, request_token)
    if public["scope"] not in ("operational_exhaustion", "blocker"):
        # #909: name the exact accepted action with the live token instead of
        # three categories the operator has to guess between.
        raise ValueError(
            "Use the existing exact plan, permission or artifact-review action for this decision"
            + pause_command.recovery(state.get("needs"))
        )
    if action not in ("provide_information", "leave_paused") or (action == "provide_information" and not text.strip()):
        raise ValueError("Operational response must supply corrective information or leave the run paused")
    entry = state["resolver"]["human_escalations"][request_id]
    event = {
        "actor": "user_cli",
        "request_id": request_id,
        "request_token": request_token,
        "action": action,
        "text": text,
        "at": support.now(),
    }
    entry.update(status="consumed", response=copy.deepcopy(event))
    state["resolver"].setdefault("human_responses", []).append(event)
    state["resolver"]["pending_human_response"] = copy.deepcopy(event)
    state.pop(PUBLIC, None)
    state.pop("user_request", None)
    state["pending_questions"] = []
    proposal = entry["identity"]["proposal"]
    previous = proposal["origin"].get("pause_status") or proposal["previous_status"]
    run_status.pause(
        state,
        previous if str(previous).startswith("PAUSED_") else "PAUSED_RESOLVER",
        RESPONSE_RECEIVED + contract_decision_advice(public["scope"], action),
    )
    return copy.deepcopy(event)


def contract_decision_advice(scope, action="provide_information") -> str:
    """The sentence a blocker's retained information needs, or '' (#675).

    A blocker is the Resolver's diagnosis asking a person, and its answer is often a decision
    about the approved contract (a criterion the Resolver proved contradictory). Information is
    retained, never applied to the contract, so the hold says what does apply it. An exhausted
    operational recovery is re-evaluated by autocode_operational_information instead, and
    leave_paused asks for nothing.
    """
    if scope != "blocker" or action != "provide_information":
        return ""
    return " " + recovery_limits.CONTRACT_DECISION_ADVICE


def held_response_scope(state: RunState):
    """The scope of the consumed request whose response holds the run at this frontier, or None."""
    resolver = state.get("resolver") or {}
    frontier = resolver.get("human_response_frontier") or {}
    entry = (resolver.get("human_escalations") or {}).get(frontier.get("request_id"))
    if not isinstance(entry, dict):
        return None
    return ((entry.get("identity") or {}).get("proposal") or {}).get("scope")


def review_operational_response(state: RunState):
    """Consume information without manufacturing authority for another attempt.

    The response itself stays a hold. Corrective information on an operational_exhaustion
    request is also scheduled for one AutoResolver re-evaluation at the next resume (#486,
    autocode_operational_information); leave_paused is final. At a parallel Builder member's
    model stop the stop reason names that member's one control (autocode_member_stop, #541).
    """
    resolver = state.get("resolver") or {}
    event = resolver.get("pending_human_response")
    if not event:
        return None
    entry = resolver.get("human_escalations", {}).get(event.get("request_id"), {})
    if entry.get("status") != "consumed" or entry.get("response") != event or event.get("actor") != "user_cli":
        raise ValueError("Operational guidance lacks its consumed AutoResolver request")
    if disposition.refused(state, (entry.get("identity") or {}).get("proposal")):
        return None
    resolution = {
        "request_id": event["request_id"],
        "at": support.now(),
        "action": "hold",
        "reason": "Corrective information is retained; this response did not authorize another attempt or new limits.",
        "response": copy.deepcopy(event),
    }
    resolver.setdefault("human_response_resolutions", {})[event["request_id"]] = resolution
    cast(dict, state.setdefault("recovery_context", {}))["human_information"] = copy.deepcopy(event)
    resolver.pop("pending_human_response", None)
    resolver["human_response_frontier"] = {
        "binding": _binding(state),
        "pause_status": state["status"],
        "request_id": event["request_id"],
    }
    if information.schedule(state, event, entry, resolver["human_response_frontier"]):
        resolution["reason"] = (
            "Corrective information is retained for one AutoResolver re-evaluation at the next "
            "resume; this response did not authorize another attempt or new limits."
        )
    step = member_stop.next_step(state)  # A parallel member's model stop names its one control (#541).
    if step:
        state["stop_reason"] = f"{state.get('stop_reason') or ''} {step}".strip()
    return copy.deepcopy(resolution)


def response_holds_current_frontier(state: RunState):
    frontier = cast(dict, state.get("resolver", {})).get("human_response_frontier") or {}
    return frontier.get("pause_status") == state.get("status") and frontier.get("binding") == _binding(state)
