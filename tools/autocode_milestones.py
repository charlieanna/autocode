"""Runner-owned milestone gates, evidence progress and bounded recovery.

This module never launches a provider or rewrites the approved product contract.
Old checkpoints opt in at a reconciled boundary; new runs enable it by default.
"""

from __future__ import annotations

try:
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_prompts as prompts


try:
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_source_scope as source_scope


import copy
import datetime as dt
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_carryforward as carryforward
    from . import autocode_milestone_replan as replan
    from . import autocode_progressive_state as progressive
    from . import autocode_review_gate as review_gate
    from . import autocode_run_status as run_status
    from . import autocode_status
    from . import autocode_unverified as unverified
    from . import autocode_util as s
    from . import autocode_visual_checkpoint as visual_checkpoint
    from .autocode_milestone_scope import fresh_validation, key, scope  # noqa: F401 (re-exported)
    from .autocode_stage_roles import attempt_route
except ImportError:
    import autocode_carryforward as carryforward
    import autocode_milestone_replan as replan
    import autocode_progressive_state as progressive
    import autocode_review_gate as review_gate
    import autocode_run_status as run_status
    import autocode_status
    import autocode_unverified as unverified
    import autocode_util as s
    import autocode_visual_checkpoint as visual_checkpoint
    from autocode_milestone_scope import fresh_validation, key, scope  # noqa: F401 (re-exported)
    from autocode_stage_roles import attempt_route


DEFAULTS = {"enabled": True, "max_seconds": 5400, "stalled_reviews": 3, "max_replans": 1}
POLICY = prompts.get("fragments/milestones/policy.md")
# Assignment, advancement and replan rules: only for the stages that decide them, never the Builder (#2136 B2).
ADVANCEMENT_POLICY = prompts.get("fragments/milestones/advancement.md")


def route_review_only_request(state: RunState, request, origin, *, visual_proof=None):
    """Turn a model's review permission into a runner gate or technical retry."""
    if not enabled(state) or not isinstance(origin, dict) or origin.get("stage") != "review_completion":
        return copy.deepcopy(request)
    output = origin.get("output")
    if not output or not Path(output).is_file():
        return copy.deepcopy(request)
    try:
        report = s.read(output)
        from . import autocode_findings as findings
        from . import autocode_goals as goals
    except ImportError:
        import autocode_findings as findings
        import autocode_goals as goals
    except (OSError, ValueError):
        return copy.deepcopy(request)
    required = set(scope(state)["acceptance_criteria"]).intersection(goals.missing_human_reviews(state))
    if not review_gate.review_only_permission(report, request, required) or not goals.approved(state):
        return copy.deepcopy(request)
    current = source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=s.snapshot)
    if visual_checkpoint.enabled(state) and _functional_evidence_ready(state, current):
        visual_checkpoint.require_current_ready(state, current, visual_proof)
    ready = evidence_ready(state, current, visual_proof=visual_proof)
    if not ready:
        fresh = fresh_validation(state, current)
        blockers = findings.blocking_for_milestone(state, scope(state))
        state["milestone_blocker"] = (
            "Current independent evidence is stale"
            if not fresh
            else "Current milestone still has open findings: " + ", ".join(row["id"] for row in blockers)
        )
        state.update(
            {
                "status": "RUNNING",
                "phase": "READY_TO_EXECUTE",
                "next_stage": "tester" if not fresh else "review_completion",
                "pending_questions": [],
            }
        )
        state.pop("user_request", None)
        if fresh:
            _recheck_tester_findings(state, current)
        return None
    return {
        "kind": "human_review",
        "criteria": sorted(required),
        "decision_needed": "Review the verified current milestone before it advances",
        "impact": "The approved contract requires your review of this validated artifact",
        "options": [],
        "discovered": "Independent evidence passed; human review remains",
        "proposed_delta": "",
    }


def recover_review_only_request(state: RunState, public, *, ask_user):
    """Retire an authenticated review-only permission and re-enter the real gate.

    ask_user is autocode_goal_lifecycle.wait_for_user, passed in because that module imports this one."""
    if not public or public.get("scope") != "permission":
        return False
    try:
        from . import autocode_resolver_human as human
    except ImportError:
        import autocode_resolver_human as human
    entry = cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(public["request_id"], {})
    origin = entry.get("identity", {}).get("proposal", {}).get("origin", {})
    request = public.get("request", {})
    if route_review_only_request_preview(state, request, origin) is False:
        return False
    if human.current(state) != public:
        return False
    entry.update(
        status="superseded",
        superseded_at=s.now(),
        superseded_reason="Review-only permission replaced by the runner's evidence gate",
    )
    state.pop(human.PUBLIC, None)
    state.pop("user_request", None)
    state["pending_questions"] = []
    ask_user(state, request, origin=origin, next_stage="review_completion")
    state.setdefault("user_events", []).append(
        {
            "kind": "review_request_rerouted",
            "actor": "runner",
            "at": s.now(),
            "old_request_id": public["request_id"],
            "milestone_id": scope(state)["id"],
        }
    )
    return True


def route_review_only_request_preview(state: RunState, request, origin):
    """Check report identity before retiring a published request."""
    output = origin.get("output")
    if origin.get("stage") != "review_completion" or not output or not Path(output).is_file():
        return False
    try:
        report = s.read(output)
    except (OSError, ValueError):
        return False
    required = {
        row["id"]
        for row in cast(dict, state.get("goal_contract", {})).get("body", {}).get("acceptance_criteria", [])
        if row.get("human_review") and row["id"] in scope(state)["acceptance_criteria"]
    }
    return review_gate.review_only_permission(report, request, required)


def enabled(state: RunState):
    return state.get("settings", {}).get("milestone_checkpoints", {}).get("enabled") is True


def settings(state: RunState):
    return {**DEFAULTS, **state.get("settings", {}).get("milestone_checkpoints", {})}


def progress(state: RunState):
    task = state.get("current_task", {})
    if not task or task.get("contract_hash") != cast(dict, state.get("goal_contract", {})).get("hash"):
        return None
    milestone = scope(state)
    return state.setdefault("milestone_progress", {}).setdefault(
        key(state),
        {
            **copy.deepcopy(milestone),
            "contract_hash": task["contract_hash"],
            "seconds": 0,
            "seconds_by_role": {},
            "best_passed": [],
            "reviews_without_progress": 0,
            "replans": 0,
            "reviews": [],
            "accepted": False,
        },
    )


def _infrastructure_killed(record) -> bool:
    """Whether a stage attempt was stopped by host/keeper infrastructure rather than active work."""
    exit_code = record.get("exit_code")
    return bool(
        record.get("cleanup_error")
        or record.get("interrupted")
        or (type(exit_code) is int and exit_code < 0 and not record.get("timed_out"))
    )


def _repeated_source_check(state: RunState, record, role: str) -> bool:
    """Whether a read-only check stage already completed on this exact source revision (#4503)."""
    if role in WRITER_ROLES or record.get("changed_files") or acceptance_test_work(state, record):
        return False
    revision = record.get("source_revision")
    base = record.get("original_stage") or record.get("stage")
    if not isinstance(revision, str) or not revision or not isinstance(base, str) or not base:
        return False
    return any(
        prior is not record
        and isinstance(prior, dict)
        and prior.get("accounted") is True
        and not prior.get("runner_owned")
        and not prior.get("abandoned")
        and not prior.get("timed_out")
        and not _infrastructure_killed(prior)
        and (prior.get("original_stage") or prior.get("stage")) == base
        and prior.get("source_revision") == revision
        for prior in (state.get("stages") or ())
    )


def account(state: RunState, record):
    if not enabled(state):
        return
    row = progress(state)
    if row is None or record.get("task_id") != cast(dict, state.get("current_task", {})).get("id"):
        return
    seconds = record.get("duration_seconds", 0) or 0
    if _infrastructure_killed(record):
        row["interrupted_seconds"] = round(row.get("interrupted_seconds", 0.0) + seconds, 3)
        return
    role = attempt_route(record) or "unknown"
    if record.get("runner_owned") or role == "runner":
        row["runner_seconds"] = round(row.get("runner_seconds", 0.0) + seconds, 3)
        if record.get("repeated_source_check"):
            row["repeated_runner_seconds"] = round(row.get("repeated_runner_seconds", 0.0) + seconds, 3)
        return
    if building(row) and _repeated_source_check(state, record, role):
        row["repeated_check_seconds"] = round(row.get("repeated_check_seconds", 0.0) + seconds, 3)
        return
    row["seconds_by_role"][role] = row["seconds_by_role"].get(role, 0) + seconds
    if not building(row):
        # The budget bounds building the milestone. Planning, plan review and writing the wave's tests
        # before its first Builder launch are kept apart: on AutoCode's own repository they took
        # 11,824 s before any Builder ran, and the milestone stopped at its first writer launch.
        row["before_build_seconds"] = row.get("before_build_seconds", 0) + seconds
        return
    row["seconds"] += seconds
    if acceptance_test_work(state, record):
        # Writing a wave's tests first is not an attempt at the milestone (attempted_seconds).
        row["acceptance_test_seconds"] = row.get("acceptance_test_seconds", 0) + seconds


WRITER_ROLES = ("builder", "orchestrator")


def building(row) -> bool:
    """Whether the milestone's Builder has launched, so its time counts against the milestone budget.

    A row saved before ``build_started`` existed counts as building once it has a writer's time, so
    an in-flight run's count is never restarted, and a row that was counted whole keeps counting.
    """
    if row.get("build_started"):
        return True
    return any(row.get("seconds_by_role", {}).get(role) for role in WRITER_ROLES) or (
        "before_build_seconds" not in row and bool(row.get("seconds"))
    )


def start_building(row):
    """Mark the milestone's first writer launch: its time counts against the budget from here on."""
    row["build_started"] = True


def acceptance_test_work(state: RunState, record) -> bool:
    """A stage record spent getting the wave's tests written, not building the milestone.

    That is the Tester's own call, a repair of its report (``original_stage``), or the
    Investigator looking at why it stopped (the subject of ``stuck_investigation``, or of the
    latest ``stuck_investigations`` entry once the investigation is settled).
    """
    stage = record.get("original_stage") or record.get("stage")
    if stage == "investigate_stuck":
        history = state.get("stuck_investigations") or [{}]
        request = state.get("stuck_investigation") or history[-1]
        stage = request.get("stage") if isinstance(request, dict) else None
    return stage == "write_acceptance_tests"


def attempted_seconds(row) -> float:
    """Time spent building or checking a milestone, leaving out the Tester writing its tests first.

    The Orchestrator builds in parallel only milestones nobody has attempted yet
    (autocode_dispatch.select). On a spec-first run the Tester writes a wave's acceptance tests
    before that dispatch, and that time is charged to the current milestone like any other
    stage's. Counting it as an attempt sent every wave to one Builder, which then built the
    first member against the other members' unbuilt tests.
    """
    row = row or {}
    return max(0, (row.get("seconds") or 0) - (row.get("acceptance_test_seconds") or 0))


def _functional_evidence_ready(state: RunState, current):
    if not fresh_validation(state, current):
        return False
    val = cast(dict, state["validation"])
    required = set(scope(state)["acceptance_criteria"])
    results = {r["id"]: r for r in val.get("criterion_results", [])}
    flow = val.get("end_to_end_result", {})
    all_criteria = {c["id"] for c in cast(dict, state["goal_contract"])["body"]["acceptance_criteria"]}
    partial_scope = required < all_criteria
    flow_ready = bool(flow.get("status") == "PASS" and flow.get("summary", "").strip() and flow.get("evidence_refs"))
    # Partial acceptance unlocks downstream work, not whole-task completion.
    # A known flow failure still blocks; only unfinished verification may wait.
    if partial_scope and flow.get("status") == "NOT_VERIFIED" and flow.get("summary", "").strip():
        flow_ready = True
    members = cast(dict, state.get("current_task", {})).get("milestone_ids", [])
    if members:
        results_by_milestone = {r["milestone_id"]: r for r in val.get("milestone_results", [])}
        if set(results_by_milestone) != set(members) or any(
            r.get("status") != "PASS" or not r.get("summary", "").strip() or not r.get("evidence_refs")
            for r in results_by_milestone.values()
        ):
            return False
    try:
        from . import autocode_goals as goals
    except ImportError:
        import autocode_goals as goals
    human_ids = [
        c["id"] for c in cast(dict, state["goal_contract"])["body"]["acceptance_criteria"] if c["human_review"]
    ]
    human_only_gap = (
        bool(human_ids)
        and goals.human_only_pending_validation(state, val, human_ids[0])
        and not goals.missing_human_reviews(state)
    )
    try:
        from . import autocode_findings as findings_ledger

        ledger_blocking = findings_ledger.blocking_for_milestone(state, scope(state))
    except ImportError:
        import autocode_findings as findings_ledger

        ledger_blocking = findings_ledger.blocking_for_milestone(state, scope(state))
    return bool(
        required
        and (val.get("verdict") == "PASS" or human_only_gap)
        and val.get("checks")
        and all(c["exit_code"] == 0 for c in val["checks"])
        and not any(f.get("blocking", True) or f["severity"] in ("critical", "high") for f in val.get("findings", []))
        and not ledger_blocking
        and (not unverified.named(val.get("unverified_criteria"), sorted(required)) or human_only_gap)
        and all(
            (results.get(cid, {}).get("status") == "PASS" or (human_only_gap and cid == human_ids[0]))
            and results[cid].get("evidence_refs")
            for cid in required
        )
        and (flow_ready or (human_only_gap and flow.get("status") == "NOT_VERIFIED"))
    )


def evidence_ready(state: RunState, current, *, visual_proof=None):
    if not _functional_evidence_ready(state, current):
        return False
    try:
        return visual_checkpoint.current_ready(state, current, visual_proof)
    except s.Paused:
        # Readiness is a projection. Mutation boundaries retain the concrete
        # technical hold, rather than minting acceptance or looping reviewers.
        return False


def release_obsolete_gate_request(state: RunState, published, *, visual_proof=None):
    """Retire a former gate's permission question after the corrected gate passes.

    This does not accept the milestone. The Plan Reviewer must still request
    advancement, which invokes before_assignment and records normal provenance.
    """
    if (
        not isinstance(published, dict)
        or published.get("scope") != "permission"
        or state.get("status") != "WAITING_FOR_USER"
        or state.get("next_stage") != "review_completion"
        or state.get("active_stage")
        or len(state.get("pending_questions") or []) != 1
        or not str(state.get("milestone_blocker", "")).startswith(
            "Current milestone needs independent passing evidence before advancement"
        )
    ):
        return False
    request = published.get("request") or {}
    current_scope = scope(state)
    milestone_id = current_scope.get("id", "")
    question = state["pending_questions"][0]
    decision = str(request.get("decision_needed", "")).lower()
    delta = str(request.get("proposed_delta", "")).lower()
    if (
        not milestone_id
        or milestone_id.startswith("batch:")
        or request.get("kind") != "permission"
        or question.get("question") != request.get("decision_needed")
        or f"registration of {milestone_id.lower()}" not in decision
        or "operator/runner-owned" not in decision
        or "accepted" not in decision
        or "runner-owned milestone-acceptance state" not in delta
        or f"record {milestone_id.lower()}" not in delta
        or "as accepted" not in delta
    ):
        return False
    entry = cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(published.get("request_id"))
    origin = ((entry or {}).get("identity") or {}).get("proposal", {}).get("origin", {})
    task = state.get("current_task") or {}
    validation = state.get("validation") or {}
    if (
        not entry
        or entry.get("status") != "pending"
        or origin.get("stage") != "review_completion"
        or origin.get("task_id") != task.get("id")
        or origin.get("source_revision") != validation.get("source_revision")
    ):
        return False
    try:
        from . import autocode_goals as goals
    except ImportError:
        import autocode_goals as goals
    if not goals.approved(state):
        return False
    try:
        current = source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=s.snapshot)
    except (KeyError, OSError, RuntimeError, ValueError):
        return False
    if not evidence_ready(state, current, visual_proof=visual_proof) or set(
        current_scope["acceptance_criteria"]
    ).intersection(goals.missing_human_reviews(state)):
        return False
    reason = "The current milestone now has fresh independent passing evidence; runner acceptance needs no permission"
    entry.update(status="superseded", superseded_at=s.now(), superseded_reason=reason)
    state.setdefault("user_events", []).append(
        {
            "kind": "milestone_gate_request_superseded",
            "actor": "runner",
            "at": s.now(),
            "request_id": published["request_id"],
            "milestone_id": milestone_id,
            "contract_hash": cast(dict, state["goal_contract"])["hash"],
            "source_revision": current["revision"],
        }
    )
    state.pop("resolver_human_request", None)
    state.pop("user_request", None)
    state.pop("milestone_blocker", None)
    state.pop("stop_reason", None)
    state.update({"status": "RUNNING", "phase": "READY_TO_EXECUTE", "pending_questions": []})
    return True


def approach(task):
    # Compare substantive task fields, not random task IDs, timestamps or prose
    # evidence references. Semantic adequacy remains the Plan Reviewer's responsibility.
    return s.digest(
        {field: task.get(field) for field in ("objective", "affected_paths", "requirements", "validation_plan")}
    )


def observe_validation(state: RunState, current, *, visual_proof=None):
    if visual_checkpoint.enabled(state):
        visual_checkpoint.check(state, current, visual_proof)
        if _functional_evidence_ready(state, current):
            visual_checkpoint.require_case_acceptance(state, current, visual_proof)
    if not enabled(state) or not fresh_validation(state, current):
        return
    row = progress(state)
    if row is None:
        return
    val = cast(dict, state["validation"])
    receipt = s.digest({field: val.get(field) for field in ("output", "source_revision", "task_id", "evidence_hashes")})
    if any(r["receipt"] == receipt for r in row["reviews"]):
        return
    required = set(row["acceptance_criteria"])
    passed = {
        r["id"]
        for r in val["criterion_results"]
        if r["id"] in required and r["status"] == "PASS" and r["evidence_refs"]
    }
    improved = bool(passed - set(row["best_passed"]))
    if progressive.enabled(state):
        # classify_validation disclaims pre-approval states (returns None);
        # an unclassified review must not count as progress.
        verdict = progressive.classify_validation(state, current)
        improved = bool(verdict) and verdict["kind"] == "progress"
    row["best_passed"] = sorted(set(row["best_passed"]) | passed)
    ready = evidence_ready(state, current, visual_proof=visual_proof)
    progresses = improved if progressive.armed(state) else improved or ready
    row["reviews_without_progress"] = 0 if progresses else row["reviews_without_progress"] + 1
    row["last_approach"] = approach(state["current_task"])
    row["reviews"].append(
        {
            "receipt": receipt,
            "output": val["output"],
            "source_revision": current["revision"],
            "passed": sorted(passed),
            "remaining": sorted(required - passed),
            "ready": ready,
        }
    )
    stalled_limit = settings(state)["stalled_reviews"]
    row["needs_replan"] = bool(stalled_limit and row["reviews_without_progress"] >= stalled_limit)


def before_assignment(state: RunState, decision, current, *, visual_proof=None):
    if visual_checkpoint.enabled(state):
        visual_checkpoint.require_assignment(state, current, visual_proof, decision)
        if not enabled(state):
            raise s.Paused("PAUSED_VISUAL_EVIDENCE", "Serial visual policy requires milestone checkpoints")
    if not enabled(state):
        if (
            state.get("current_task")
            and state.get("goal_contract")
            and state.get("milestone_progress")
            and state["milestone_progress"].get(key(state), {}).get("builder_reassessment")
        ):
            raise s.Paused(
                "PAUSED_MILESTONE_REPLAN", "Retained approach reassessment requires the existing milestone gate"
            )
        return
    spec = decision["next_task"]
    # A validate task writes nothing: assign_task gives it its milestone's paths, so it may have none
    # when its milestone owns none, as a final check may (#615).
    if not spec["milestone_id"].strip() or not (decision.get("affected_paths") or spec["kind"] == "validate"):
        raise ValueError(
            "Milestone tasks require a named milestone and explicit affected paths: an implement "
            "task (initial_task in a plan) must list in affected_paths the repository files or "
            "directories it writes, even when its milestone's affected_paths is []"
        )
    row = progress(state)
    if row is None:
        return
    if spec["milestone_id"] not in replan.members(row):  # the members the replan text names
        if visual_checkpoint.enabled(state):
            visual_checkpoint.require_acceptance(state, current, visual_proof)
        if not evidence_ready(state, current, visual_proof=visual_proof):
            try:
                from . import autocode_findings as findings_ledger
            except ImportError:
                import autocode_findings as findings_ledger
            blockers = findings_ledger.blocking_for_milestone(state, scope(state))
            labels = []
            for item in blockers:
                saved = item.get("scope")
                saved = saved if isinstance(saved, dict) else {}
                criteria = saved.get("criteria")
                criterion_label = (
                    ", ".join(criteria)
                    if isinstance(criteria, list) and all(isinstance(cid, str) for cid in criteria)
                    else "unspecified criteria"
                )
                labels.append(f"{item.get('id', '?')} ({saved.get('milestone_id') or 'unscoped'}: {criterion_label})")
            detail = "; blocking findings in current scope: " + ", ".join(labels) if labels else ""
            raise s.Paused(
                "PAUSED_MILESTONE_EVIDENCE",
                "Current milestone needs independent passing evidence before advancement" + detail,
            )
        try:
            from . import autocode_goals as goals
        except ImportError:
            import autocode_goals as goals
        if set(row["acceptance_criteria"]).intersection(goals.missing_human_reviews(state)):
            raise s.Paused(
                "PAUSED_MILESTONE_HUMAN_REVIEW", "Current milestone requires the recorded human artifact reviews"
            )
        accept(state, current, visual_proof=visual_proof)
        return
    allowed = set(row["acceptance_criteria"]) | (
        recheckable(state, current=current, visual_proof=visual_proof) if spec["kind"] == "validate" else set()
    )
    if not set(spec["acceptance_criteria"]) <= allowed:
        raise ValueError("A saved milestone cannot silently expand its criteria")
    if spec["kind"] == "implement":
        check_budget(state)
    # The Completion Owner's prompt states this same gate: autocode_milestone_replan.constraint.
    gate = replan.pending(row, settings(state))
    if gate == replan.EXHAUSTED:
        raise s.Paused(
            "PAUSED_MILESTONE_STALLED",
            "Milestone still fails after bounded replanning; inspect the saved failing evidence",
        )
    if gate == replan.REQUIRED:
        proposed = {**spec, "objective": decision["next_objective"], "affected_paths": decision["affected_paths"]}
        if (
            decision["status"] != "REWORK"
            or not decision.get("evidence")
            or approach(proposed)
            == (row.get("builder_reassessment") or {}).get("failed_approach", row.get("last_approach"))
        ):
            raise s.Paused(
                "PAUSED_MILESTONE_REPLAN",
                "Repeated failed criteria require an evidence-backed REWORK with a changed approach or smaller batch",
            )
        row["replans"] += 1
        row["reviews_without_progress"] = 0
        row["needs_replan"] = False
        row.pop("builder_reassessment", None)
        state["no_progress_batches"] = 0


def accepted_ids(state: RunState, *, current=None, visual_proof=None):
    if visual_checkpoint.enabled(state):
        return visual_checkpoint.eligible_ids(state, current, visual_proof)
    contract_hash = cast(dict, state.get("goal_contract", {})).get("hash")
    accepted = {
        mid
        for r in state.get("milestone_progress", {}).values()
        if r.get("accepted") and r.get("contract_hash") == contract_hash
        for mid in r.get("milestone_ids", [r["id"]])
    }
    return carryforward.current_ids(state, accepted)


def recheckable(state: RunState, *, current=None, visual_proof=None):
    """Criteria of milestones accepted under the current contract. A validate task may check them again:
    final completion needs one validation passing every criterion, and validating changes no code."""
    if visual_checkpoint.enabled(state):
        if state.get("current_task") is None and type(visual_proof) is visual_checkpoint.VerifiedInitialAssignment:
            visual_checkpoint.binding(state, current, initial=True)
            return set()
        return visual_checkpoint.recheckable(state, current, visual_proof)
    milestones = {m["id"]: m for m in cast(dict, state.get("goal_contract", {})).get("body", {}).get("milestones", [])}
    return {c for mid in accepted_ids(state) for c in milestones.get(mid, {}).get("acceptance_criteria", [])}


def require_prerequisites(state: RunState, milestone_id, *, current=None, visual_proof=None, decision=None):
    """Require current acceptance, including explicitly proven carry-forward."""
    if visual_checkpoint.enabled(state):
        if state.get("current_task") is None:
            visual_checkpoint.require_initial_assignment(state, current, visual_proof, decision)
        else:
            visual_checkpoint.check(state, current, visual_proof)
    if not enabled(state):
        return
    milestones = {m["id"]: m for m in cast(dict, state.get("goal_contract", {})).get("body", {}).get("milestones", [])}
    if visual_checkpoint.enabled(state):
        if milestone_id not in milestones:
            raise s.Paused("PAUSED_VISUAL_EVIDENCE", "Unknown visual milestone prerequisite")
        if state.get("current_task") is None:
            if decision is None or decision.get("next_task", {}).get("milestone_id") != milestone_id:
                raise s.Paused("PAUSED_VISUAL_EVIDENCE", "Initial prerequisite lacks its exact approved assignment")
            visual_checkpoint.require_initial_assignment(state, current, visual_proof, decision)
            return
        visual_checkpoint.check(state, current, visual_proof)
        task = state.get("current_task") or {}
        spec = (decision or {}).get("next_task") or {}
        if (
            decision is not None
            and milestone_id == task.get("milestone_id") == spec.get("milestone_id")
            and (
                spec.get("kind") == "validate"
                or (spec.get("kind") == "implement" and decision.get("status") == "REWORK")
            )
        ):
            # The runtime authenticated the exact historical recheck or
            # original causal admission. This does not release a new owner.
            visual_checkpoint.require_assignment(state, current, visual_proof, decision)
            return
    missing = set(milestones.get(milestone_id, {}).get("depends_on", [])) - accepted_ids(
        state, current=current, visual_proof=visual_proof
    )
    if missing:
        raise ValueError(
            f"Milestone {milestone_id} cannot start until its prerequisites are accepted: " + ", ".join(sorted(missing))
        )


def accept(state: RunState, current, *, visual_proof=None):
    if visual_checkpoint.enabled(state):
        visual_checkpoint.require_acceptance(state, current, visual_proof)
        if not _functional_evidence_ready(state, current):
            raise s.Paused("PAUSED_MILESTONE_EVIDENCE", "Current milestone lacks fresh independent functional evidence")
    row = progress(state)
    if row is not None:
        if visual_checkpoint.enabled(state):
            # Keep original rows; this policy never authorizes visual reuse
            # across a contract revision through a functional carry manifest.
            manifest, reason = None, "Serial visual scheduling is not carried across contract revisions"
        else:
            manifest, reason = (
                carryforward.capture(state, row, current)
                if evidence_ready(state, current)
                else (None, "No fresh acceptance evidence")
            )
        row.update(
            accepted=True,
            accepted_at=s.now(),
            accepted_source_revision=current["revision"],
            accepted_validation=copy.deepcopy(state["validation"]),
        )
        if manifest:
            row["reuse_manifest"] = manifest
            row.pop("carry_forward_unavailable", None)
        else:
            row.pop("reuse_manifest", None)
            row["carry_forward_unavailable"] = reason
        for member in row.get("members", []):
            member_key = f"{row['contract_hash']}:{member['id']}"
            saved = state["milestone_progress"].setdefault(member_key, copy.deepcopy(member))
            saved.update(
                contract_hash=row["contract_hash"],
                accepted=True,
                accepted_at=row["accepted_at"],
                accepted_source_revision=current["revision"],
                accepted_batch=row["id"],
                accepted_validation=copy.deepcopy(state["validation"]),
            )


def check_budget(state: RunState):
    # Pre-approval, check_local_budget disclaims the run; the ordinary
    # milestone budget must keep applying until progressive authority exists.
    if progressive.armed(state):
        progressive.check_local_budget(state)
        return
    row = progress(state)
    limit = settings(state)["max_seconds"]
    if row and limit and row["seconds"] >= limit:
        raise s.Paused(
            "PAUSED_MILESTONE_BUDGET",
            "Milestone active-time budget exhausted; verify existing work or explicitly raise --max-milestone-seconds",
        )


def dispatch_guard(state: RunState, stage, *, current=None, visual_proof=None):
    if visual_checkpoint.enabled(state) and stage in ("builder", "orchestrator"):
        if stage == "orchestrator":
            raise s.Paused(
                "PAUSED_VISUAL_EVIDENCE", "Serial visual policy requires one supported writer launch identity"
            )
        visual_checkpoint.require_launch(state, current, visual_proof)
    if not enabled(state):
        if (
            state.get("current_task")
            and state.get("goal_contract")
            and state.get("milestone_progress")
            and state["milestone_progress"].get(key(state), {}).get("builder_reassessment")
        ):
            raise s.Paused(
                "PAUSED_MILESTONE_REPLAN", "Retained approach reassessment requires the existing milestone gate"
            )
        return
    if state.get("settings", {}).get("workflow"):
        raise s.Paused(
            "PAUSED_WORKFLOW_CONFLICT", "Milestone checkpoints require Builder → Validator → Plan Reviewer routing"
        )
    if stage in WRITER_ROLES:
        row = progress(state)
        if row is None:
            raise s.Paused(
                "PAUSED_MILESTONE_TASK", "The Plan Reviewer must assign a bounded milestone task before implementation"
            )
        check_budget(state)
        start_building(row)
        if replan.pending(row, settings(state)):
            raise s.Paused(
                "PAUSED_MILESTONE_REPLAN",
                "The Plan Reviewer must reassess repeated failed checks before another writer attempt",
            )


def request_builder_reassessment(state: RunState, evidence):
    """A genuine approach diagnosis requests bounded REWORK, not validation authority.

    Sole writer of progress.builder_reassessment; the shared replan prompt/gate
    read it, and before_assignment consumes it after accepting changed REWORK.
    """
    row = progress(state) if enabled(state) else None
    if row is None or not evidence.get("failure_id") or not evidence.get("evidence_refs"):
        run_status.pause(
            state,
            "PAUSED_MILESTONE_REPLAN",
            "Approach failure requires an existing bounded milestone assignment",
            next_stage="review_completion",
        )
        return
    row["builder_reassessment"] = {key: copy.deepcopy(evidence[key]) for key in ("failure_id", "evidence_refs")}
    row["builder_reassessment"].update(
        diagnosis=copy.deepcopy(evidence.get("diagnosis")),
        failed_approach=approach(state["current_task"]),
        source_output=evidence["record"].get("output"),
        source_revision=evidence["record"].get("source_revision"),
    )
    if replan.pending(row, settings(state)) == replan.EXHAUSTED:
        run_status.pause(
            state,
            "PAUSED_MILESTONE_STALLED",
            "Builder approach reassessment exhausted the existing replan limit",
            next_stage="review_completion",
        )
        return
    state.update({"status": "RUNNING", "phase": "REVIEWING", "next_stage": "review_completion"})


def handle_gate(state: RunState, error, current, *, ask_user, origin=None):
    """Keep a rejected advancement in the review loop; never replay the Builder.

    ask_user is autocode_goal_lifecycle.wait_for_user, passed in because that module imports this one."""
    if error.status in ("PAUSED_MILESTONE_STALLED", "PAUSED_MILESTONE_BUDGET"):
        run_status.pause(state, error.status, str(error), next_stage="review_completion")
        return
    if error.status not in ("PAUSED_MILESTONE_EVIDENCE", "PAUSED_MILESTONE_HUMAN_REVIEW", "PAUSED_MILESTONE_REPLAN"):
        raise error
    state["milestone_blocker"] = str(error)
    if error.status == "PAUSED_MILESTONE_HUMAN_REVIEW":
        try:
            from . import autocode_goals as goals
        except ImportError:
            import autocode_goals as goals
        required = set(scope(state)["acceptance_criteria"])
        ask_user(
            state,
            {
                "kind": "human_review",
                "criteria": sorted(required.intersection(goals.missing_human_reviews(state))),
                "decision_needed": "Review the current milestone artifact before advancing",
                "impact": "Advancement requires the declared human acceptance of this validated milestone",
                "options": [],
                "discovered": str(error),
                "proposed_delta": "",
            },
            origin=origin or {"stage": "milestone_gate", "source_revision": current["revision"]},
            next_stage="review_completion",
        )
        return
    row = progress(state)
    row["rejected_advances"] = row.get("rejected_advances", 0) + 1
    if settings(state)["stalled_reviews"] and row["rejected_advances"] >= settings(state)["stalled_reviews"]:
        run_status.pause(state, "PAUSED_MILESTONE_REPLAN", str(error))
    # A fresh FAIL whose milestone criteria already passed is the runner's proof, not a
    # review decision. The Validator re-checks. A failed criterion stays with the reviewer.
    fresh = fresh_validation(state, current)
    validation = state.get("validation") or {}
    required = set(scope(state)["acceptance_criteria"])
    results = {row["id"]: row for row in validation.get("criterion_results") or []}
    criteria_passed = bool(required) and all(results.get(cid, {}).get("status") == "PASS" for cid in required)
    proof_disagrees = validation.get("verdict") != "PASS" and criteria_passed
    state["next_stage"] = "review_completion" if fresh and not proof_disagrees else "tester"
    if state["next_stage"] == "review_completion":
        _recheck_tester_findings(state, current)


def _recheck_tester_findings(state: RunState, current):
    """Send an evidence hold held only by the Tester's open findings back to the Tester (#3036).

    The Completion Reviewer cannot close them; findings_ledger.milestone_recheck_by_tester decides,
    and the blocker records the decision for the reviewers and the report."""
    try:
        from . import autocode_findings as findings_ledger
    except ImportError:
        import autocode_findings as findings_ledger
    rows = findings_ledger.milestone_recheck_by_tester(
        state, findings_ledger.blocking_for_milestone(state, scope(state)), current["revision"]
    )
    if rows:
        state["next_stage"] = "tester"
        state["milestone_blocker"] = (
            f"{state.get('milestone_blocker') or 'Current milestone still has open findings'}. "
            "The Tester's latest report passed but did not settle its open findings "
            + ", ".join(row["id"] for row in rows)
            + ", which only the Tester can close, so the Tester reviews the current source again"
        )


def activate(state: RunState):
    """Explicit operator opt-in after the runner reconciles and locks the run."""
    if any(state.get(k) for k in ("active_stage", "pending_report_repair", "uncertain_artifacts")):
        raise ValueError("Reconcile the in-flight stage before enabling milestone checkpoints")
    if enabled(state):
        return
    previous = state["settings"].pop("workflow", None)
    state["settings"]["milestone_checkpoints"] = copy.deepcopy(DEFAULTS)
    state.setdefault("user_events", []).append(
        {"kind": "milestone_checkpoints_enabled", "actor": "user_cli", "at": s.now(), "previous_workflow": previous}
    )
    state.pop("targeted_consultation", None)
    state.pop("final_audit_request", None)
    if state.get("current_task"):
        progress(state)
    if (
        cast(dict, state.get("goal_contract", {})).get("approval_status") == "approved"
        and state["status"] != "TASK_COMPLETE"
    ):
        state["next_stage"] = "tester" if state.get("current_task") else "plan_task"


@contextmanager
def request_lock(run_dir):
    with (run_dir / "milestone-request.lock").open("a+") as handle:
        try:
            s.lock_file(handle)
        except BlockingIOError:
            raise ValueError("Another milestone request is being saved; retry") from None
        try:
            yield
        finally:
            s.unlock_file(handle)


def queue_activation(run_dir, max_seconds=None):
    """Opt-in mailbox usable while another process owns the workspace lock."""
    with request_lock(run_dir):
        request_path = run_dir / "milestone-checkpoints-requested.json"
        if request_path.exists():
            request = s.read(request_path)
            if max_seconds is not None and request["max_seconds"] != max_seconds:
                raise ValueError("A different milestone budget is already queued")
        else:
            request = {
                "version": 1,
                "id": uuid.uuid4().hex,
                "actor": "user_cli",
                "requested_at": s.now(),
                "max_seconds": DEFAULTS["max_seconds"] if max_seconds is None else max_seconds,
            }
            s.atomic_json(request_path, request)
        # Preserve a preexisting operator pause. Only our owned marker is removed
        # after durable activation; a crash between writes is recoverable by retry.
        try:
            with (run_dir / "pause-requested").open("x") as handle:
                handle.write("milestone-checkpoints:" + request["id"])
        except FileExistsError:
            pass
        return request


def apply_queued_activation(state: RunState, run_dir):
    """Caller owns the workspace lock and has reconciled terminal artifacts."""
    path = run_dir / "milestone-checkpoints-requested.json"
    if not path.exists():
        return False
    if state.get("pending_report_repair"):
        # Complete the bounded, read-only repair under its original role/schema
        # before changing routing. The request and pause marker stay durable.
        return False
    with request_lock(run_dir):
        if not path.exists():
            return False
        request = s.read(path)
        if (
            request.get("version") != 1
            or request.get("actor") != "user_cli"
            or not isinstance(request.get("id"), str)
            or not request["id"]
            or type(request.get("max_seconds")) is not int
            or request["max_seconds"] < 0
        ):
            raise ValueError("Invalid queued milestone configuration")
        applied = state.setdefault("milestone_activation_requests", [])
        if request["id"] not in applied:
            activate(state)
            state["settings"]["milestone_checkpoints"]["max_seconds"] = request["max_seconds"]
            applied.append(request["id"])
            # This is already a safe stage boundary: terminal artifacts were
            # reconciled, the new settings are durably checkpointed below, and
            # the caller still owns the single-writer lock.  Preserve a real
            # user/goal pause, but do not manufacture a second manual-resume
            # gate for an otherwise running orchestration loop.
            if state.get("status") == "RUNNING":
                state["phase"] = "EXECUTING"
                state.pop("stop_reason", None)
            autocode_status.persist(run_dir / "state.json", state)
        pause = run_dir / "pause-requested"
        if pause.exists() and pause.read_text() == "milestone-checkpoints:" + request["id"]:
            pause.unlink()
        path.unlink()
        return True


def owns_pause(run_dir):
    request = run_dir / "milestone-checkpoints-requested.json"
    pause = run_dir / "pause-requested"
    return bool(
        request.exists()
        and pause.exists()
        and pause.read_text() == "milestone-checkpoints:" + s.read(request).get("id", "")
    )


def summary(state: RunState, *, current=None, visual_proof=None):
    """Read-only status; durations are provider-stage elapsed time, not billing."""
    roles: dict = {}
    runner_seconds = 0.0
    repeated_runner_seconds = 0.0
    seen = set()
    for record in state.get("stages", []):
        identity = record.get("output")
        if identity and identity in seen:
            continue
        if identity:
            seen.add(identity)
        duration = record.get("duration_seconds") or 0
        role = attempt_route(record) or "unknown"
        if record.get("runner_owned") or role == "runner":
            runner_seconds += duration
            if record.get("repeated_source_check"):
                repeated_runner_seconds += duration
            continue
        roles[role] = roles.get(role, 0) + duration
    active = state.get("active_stage") or {}
    active_seconds: float | None = 0
    if active.get("output") not in seen and active.get("started_at"):
        try:
            active_seconds = active.get("duration_seconds")
            if active_seconds is None:
                started = dt.datetime.fromisoformat(active["started_at"])
                active_seconds = max(0, (dt.datetime.now(dt.UTC) - started).total_seconds())
        except (TypeError, ValueError):
            active_seconds = 0
    row = state.get("milestone_progress", {}).get(key(state))
    visual = None
    checkpoint_enabled = False
    configuration_error = None
    try:
        checkpoint_enabled = enabled(state)
    except (AttributeError, TypeError) as error:
        configuration_error = str(error)
    try:
        if configuration_error is not None:
            raise s.Paused("PAUSED_VISUAL_EVIDENCE", "Invalid checkpoint settings: " + configuration_error)
        accepted = sorted(accepted_ids(state, current=current, visual_proof=visual_proof))
        if visual_checkpoint.enabled(state):
            visual = {
                "status": "VERIFIED",
                "current_scope_accepted": visual_proof.current_scope_accepted,
                "historical_milestones": list(visual_proof.historical_milestone_ids),
                "eligible_milestones": accepted,
                "reason": visual_proof.reason,
            }
    except s.Paused as error:
        accepted = []
        visual = {
            "status": "UNKNOWN",
            "current_scope_accepted": False,
            "historical_milestones": None,
            "eligible_milestones": None,
            "reason": str(error),
        }
    return {
        "enabled": checkpoint_enabled,
        "seconds_by_role": roles,
        "hours_by_role": {r: round(t / 3600, 3) for r, t in roles.items()},
        "runner_seconds": round(runner_seconds, 3),
        "repeated_runner_seconds": round(repeated_runner_seconds, 3),
        "current": copy.deepcopy(
            {k: v for k, v in row.items() if k not in ("accepted_validation", "reviews", "reuse_manifest")}
            if row
            else None
        ),
        "carry_forward": copy.deepcopy(
            next(
                (
                    audit
                    for audit in reversed(state.get("milestone_carry_forward", []))
                    if audit["to_contract_hash"] == cast(dict, state.get("goal_contract", {})).get("hash")
                ),
                None,
            )
        ),
        "limits": settings(state) if checkpoint_enabled else None,
        "blocker": state.get("milestone_blocker"),
        "active_stage_role": attempt_route(active) or None,
        "active_stage_elapsed_seconds": active_seconds,
        "accepted_milestones": accepted,
        **({"visual_checkpoint": visual} if visual is not None else {}),
    }


def status_line(state: RunState):
    info = summary(state)
    row = info["current"]
    if not info["enabled"] or row is None:
        return ""
    durations = ", ".join(f"{role} {seconds / 3600:.2f}h" for role, seconds in info["seconds_by_role"].items())
    runner_note = f"; runner checks {info['runner_seconds'] / 3600:.2f}h" if info.get("runner_seconds") else ""
    limit = info["limits"]["max_seconds"]
    budget = f"{limit / 3600:.2f}h" if limit else "unlimited"
    return (
        f"Milestone {row['id']}: {row['seconds'] / 3600:.2f}h / {budget}; "
        f"reviews without progress {row['reviews_without_progress']}; replans {row['replans']}. "
        f"Recorded stage time: {durations}{runner_note}"
    )
