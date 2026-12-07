"""Deterministic stage-entry skip checks across the 9-stage task spine (#4552).

Every task run walks one 9-stage spine on normal forward progress:

    1. requirements_gather
    2. draft_plan
    3. review_plan
    4. revise_plan
    5. finalize_plan
       --- Goal Approval Gate ---
    6. plan_task
    7. builder
    8. tester
    9. review_completion (or review_checkpoint under combined/final-only review)

Each forward boundary transition calls ``drain`` before persisting ``state.json`` so consecutive
skipped stages, their recorded ``stage_skips`` provenance, the actual next stage, and any goal
approval request publish atomically in a single save. ``autocode_build_loop`` also drains before
worktree migration, checkout locking, and model preflight so resumed states never lock a checkout
or probe a route for a skipped stage.

Bottom-domain module: pure over ``RunState`` and passed-in boundary callbacks; imports only
bottom-layer contract/policy modules and writes no ``status`` field directly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contract_identity
    from . import autocode_plan_only as plan_only
    from . import autocode_roles as roles
    from . import autocode_stage_policy as stage_policy
    from . import autocode_workflows as workflows
except ImportError:
    import autocode_contract_identity as contract_identity
    import autocode_plan_only as plan_only
    import autocode_roles as roles
    import autocode_stage_policy as stage_policy
    import autocode_workflows as workflows

SPINE: tuple[str, ...] = (
    "requirements_gather",
    "draft_plan",
    "review_plan",
    "revise_plan",
    "finalize_plan",
    "plan_task",
    "builder",
    "tester",
    "review_completion",
)
PLANNING_SKIP_STAGES = frozenset({"draft_plan", "review_plan", "revise_plan", "finalize_plan"})

APPROVAL = "person:approve_goal"
ANSWERED_BY = "requirements_gather"
FAST_LANE_APPROVED_AT = "draft_plan#fast_lane"
COMPACT_ORIGIN = "bugfix_compact_draft"

REQUIREMENTS_ANSWER_REASON = "Requirements answered the question from the code, and nothing was to be written"
PLAN_ONLY_REASON = "a plan-only run: you accepted the reviewed plan, and nothing was to be built"
FAST_LANE_DEFAULT_REASON = "fast lane: you chose the fast lane, so the plan went to you without a Plan Reviewer call"
COMBINED_TESTER_REASON = (
    "combined review: review_checkpoint does the Tester job in one call, so no separate Tester launch"
)


@dataclass(frozen=True)
class Decision:
    kind: Literal["run", "skip"]
    reason: str | None = None
    covered_by: tuple[str, ...] = ()
    next_stage: str | None = None


RUN = Decision("run")


def _skip(reason: str, covered_by: Sequence[str], next_stage: str | None) -> Decision:
    return Decision("skip", reason=reason, covered_by=tuple(covered_by), next_stage=next_stage)


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _answered_in_requirements(state: RunState) -> bool:
    return state.get("status") == "TASK_COMPLETE" and _mapping(state.get("answer")).get("answered_by") == ANSWERED_BY


def _pending_chat_for(state: RunState, stage: str) -> bool:
    return any(
        isinstance(event, dict)
        and event.get("kind") in ("gate_message", "plan_message")
        and "reply_after" not in event
        and (event.get("stage") or "requirements_gather") == stage
        for event in state.get("user_events") or []
    )


def _fast_lane_reason(state: RunState) -> str:
    return str(_mapping(_mapping(state.get("planning")).get("fast_lane")).get("text") or FAST_LANE_DEFAULT_REASON)


def _approved_at(state: RunState) -> str | None:
    value = _mapping(_mapping(state.get("planning")).get("adaptive")).get("approved_at")
    return value if isinstance(value, str) and value else None


def _compact_omission(state: RunState) -> dict | None:
    if _mapping(state.get("goal_contract")).get("origin") != COMPACT_ORIGIN:
        return None
    policy = stage_policy.current(state)
    if not policy or policy.get("fallback"):
        return None
    return next(
        (
            row
            for row in policy.get("decisions") or []
            if isinstance(row, dict) and row.get("stage") == "draft_plan" and row.get("decision") == "omitted"
        ),
        None,
    )


def _approval_dispatch(state: RunState) -> dict | None:
    if (
        not contract_identity.approved(state)
        or not _mapping(state.get("settings")).get("joint_planning")
        or state.get("checkpoint_continuation")
        or state.get("phase") not in ("READY_TO_EXECUTE", None)
    ):
        return None
    contract = _mapping(state.get("goal_contract"))
    info = contract.get("approval_dispatch")
    if not isinstance(info, dict):
        return None
    if info.get("mode") == "carried_milestone":
        if state.get("current_task"):
            return None
        contract_hash = contract.get("hash")
        if any(
            isinstance(row, dict)
            and row.get("stage") in ("plan_task", "builder", "tester", "review_checkpoint", "review_completion")
            and row.get("contract_hash") == contract_hash
            for row in state.get("stages") or []
        ):
            return None
        return info
    return info if state.get("current_task") else None


def _active_consultation(state: RunState) -> bool:
    consult = _mapping(state.get("targeted_consultation"))
    if not consult or consult.get("requested") is False:
        return False
    contract_hash = _mapping(state.get("goal_contract")).get("hash")
    expected_task_id = _mapping(state.get("current_task")).get("id") or state.get("task_id")
    if consult.get("contract_hash") != contract_hash or consult.get("task_id") != expected_task_id:
        return False
    impl_rev = _mapping(state.get("implementation")).get("source_revision")
    return not impl_rev or consult.get("source_revision") == impl_rev


def record_skip(state: RunState, *, stage: str, after: str, reason: str, covered_by: Sequence[str]) -> None:
    """Record one deterministic stage skip in ``state['stage_skips']``, deduplicated per stage."""
    state["stage_skips"] = [
        *(entry for entry in state.get("stage_skips") or [] if isinstance(entry, dict) and entry.get("stage") != stage),
        {"stage": stage, "after": after, "reason": reason, "covered_by": list(covered_by)},
    ]


def drop_skips(state: RunState, stages: Iterable[str]) -> None:
    """Remove superseded skip entries (for example on a new planning cycle, follow-up turn, or routing rollback)."""
    saved = state.get("stage_skips")
    if not isinstance(saved, list):
        state.pop("stage_skips", None)
        return
    removed = set(stages)
    kept = [entry for entry in saved if isinstance(entry, dict) and entry.get("stage") not in removed]
    if kept:
        state["stage_skips"] = kept
    else:
        state.pop("stage_skips", None)


def enter(
    state: RunState,
    stage: str,
    *,
    review_stage: Callable[[RunState], str] | None = None,
    from_builder: bool = False,
) -> Decision:
    """Pure deterministic entry check for ``stage`` on the 9-stage spine."""
    if stage in ("review_completion", "review_checkpoint"):
        if _answered_in_requirements(state):
            return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), None)
        if plan_only.owns(state):
            return _skip(PLAN_ONLY_REASON, (APPROVAL,), None)
        return RUN
    if stage not in SPINE:
        return RUN
    if _pending_chat_for(state, stage):
        return RUN
    if stage in PLANNING_SKIP_STAGES and roles.planning_flow(state) == "v2":
        return RUN

    if stage == "requirements_gather":
        if roles.planning_flow(state) != "v2" and not workflows.requirements_first(state):
            return _skip(
                "no Requirements role configured for this run; planned directly as a build",
                ("draft_plan",),
                "draft_plan",
            )
        return RUN

    if stage == "draft_plan":
        if _answered_in_requirements(state):
            return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), "review_plan")
        if omitted := _compact_omission(state):
            covered = tuple(str(item) for item in omitted.get("covered_by") or stage_policy.COVERED_BY)
            return _skip(str(omitted.get("reason") or ""), covered, "review_plan")
        return RUN

    approved_at = _approved_at(state)
    if stage == "review_plan":
        if _answered_in_requirements(state):
            return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), "revise_plan")
        if approved_at == FAST_LANE_APPROVED_AT:
            return _skip(_fast_lane_reason(state), ("draft_plan", APPROVAL), "revise_plan")
        return RUN

    if stage == "revise_plan":
        if _answered_in_requirements(state):
            return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), "finalize_plan")
        if approved_at == FAST_LANE_APPROVED_AT:
            return _skip(_fast_lane_reason(state), ("draft_plan", APPROVAL), "finalize_plan")
        if approved_at and approved_at.startswith("review_plan#"):
            return _skip(
                "no revision: the Plan Reviewer raised no blocking concern", ("review_plan", APPROVAL), "finalize_plan"
            )
        return RUN

    if stage == "finalize_plan":
        if _answered_in_requirements(state):
            return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), "plan_task")
        if approved_at == FAST_LANE_APPROVED_AT:
            return _skip(_fast_lane_reason(state), ("draft_plan", APPROVAL), "plan_task")
        if approved_at and approved_at.startswith("review_plan#"):
            number = approved_at.removeprefix("review_plan#")
            return _skip(
                f"no final review: the Plan Reviewer approved the plan at its review {number}",
                ("review_plan", APPROVAL),
                "plan_task",
            )
        return RUN

    if stage == "plan_task":
        if _answered_in_requirements(state):
            return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), "builder")
        if plan_only.owns(state):
            return _skip(PLAN_ONLY_REASON, (APPROVAL,), "builder")
        dispatch_info = _approval_dispatch(state)
        if dispatch_info is not None or (
            contract_identity.approved(state)
            and _mapping(state.get("settings")).get("joint_planning")
            and state.get("current_task")
        ):
            mode = (dispatch_info or {}).get("mode")
            target = (dispatch_info or {}).get("target_stage")
            if mode == "carried_milestone":
                return _skip(
                    "joint plan: the approved plan's initial milestone was carried forward", (APPROVAL,), "builder"
                )
            next_target = "orchestrator" if target == "orchestrator" else "builder"
            return _skip("joint plan: the approved plan already assigned the initial task", (APPROVAL,), next_target)
        return RUN

    if stage == "builder":
        if _answered_in_requirements(state):
            return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), "tester")
        if plan_only.owns(state):
            return _skip(PLAN_ONLY_REASON, (APPROVAL,), "tester")
        dispatch_info = _approval_dispatch(state) or {}
        if dispatch_info.get("mode") == "carried_milestone" and not state.get("current_task"):
            return _skip(
                "carried milestone: the initial milestone's implementation was carried forward from verified work",
                (APPROVAL,),
                "tester",
            )
        if (
            contract_identity.approved(state)
            and _mapping(state.get("settings")).get("joint_planning")
            and _mapping(state.get("current_task")).get("kind") == "validate"
            and not state.get("implementation")
        ):
            return _skip(
                "validation task: the assigned task validates existing code without a Builder edit",
                (APPROVAL,),
                "tester",
            )
        return RUN

    # stage == "tester"
    if _answered_in_requirements(state):
        return _skip(REQUIREMENTS_ANSWER_REASON, (ANSWERED_BY,), "review_completion")
    if plan_only.owns(state):
        return _skip(PLAN_ONLY_REASON, (APPROVAL,), "review_completion")
    dispatch_info = _approval_dispatch(state) or {}
    if dispatch_info.get("mode") == "carried_milestone" and not state.get("current_task"):
        return _skip(
            "carried milestone: the initial milestone's validation was carried forward from verified work",
            (APPROVAL,),
            "review_completion",
        )
    if _active_consultation(state):
        return RUN
    if review_stage is not None and (from_builder or state.get("implementation") is not None):
        target = review_stage(state)
        if target == "review_checkpoint":
            return _skip(COMBINED_TESTER_REASON, ("review_checkpoint", "runner:regression_proof"), "review_checkpoint")
    return RUN


def _default_predecessor(stage: str) -> str:
    if stage == "review_checkpoint":
        return "tester"
    if stage in SPINE:
        idx = SPINE.index(stage)
        return SPINE[idx - 1] if idx > 0 else ""
    return ""


def record_terminal_skips(state: RunState, *, from_stage: str) -> None:
    """Drain remaining spine stages into ``stage_skips`` at a terminal Q&A or plan-only boundary."""
    current: str | None = from_stage
    previous = _default_predecessor(from_stage)
    seen: set[str] = set()
    while isinstance(current, str) and current and current not in seen:
        seen.add(current)
        decision = enter(state, current)
        if decision.kind != "skip":
            break
        record_skip(state, stage=current, after=previous, reason=decision.reason or "", covered_by=decision.covered_by)
        previous = current
        current = decision.next_stage


def drain(
    state: RunState,
    *,
    after: str | None = None,
    record: dict | None = None,
    queue_approval: Callable[[RunState, dict | None], None] | None = None,
    review_stage: Callable[[RunState], str] | None = None,
    from_builder: bool = False,
) -> bool:
    """Advance ``state['next_stage']`` synchronously across consecutive ``SKIP`` stages.

    When forward progress crosses the Stage 5 -> Stage 6 boundary (reaching ``plan_task`` with an
    unapproved ``goal_contract``), ``queue_approval`` queues the exact-token approval request at
    that single gate before stopping. Returns True if ``next_stage`` or ``status`` changed.
    """
    if state.get("status") != "RUNNING":
        return False
    current = state.get("next_stage")
    if not isinstance(current, str) or not current:
        return False
    changed = False
    previous = after if after is not None else _default_predecessor(current)
    seen: set[str] = set()
    while state.get("status") == "RUNNING" and isinstance(current, str) and current and current not in seen:
        if (
            current == "plan_task"
            and ((after in PLANNING_SKIP_STAGES) or (changed and previous in PLANNING_SKIP_STAGES))
            and state.get("goal_contract")
            and not contract_identity.approved(state)
        ):
            if queue_approval is not None:
                queue_approval(state, record)
                return True
            break
        seen.add(current)
        decision = enter(
            state,
            current,
            review_stage=review_stage,
            from_builder=from_builder and current == "tester",
        )
        if decision.kind != "skip":
            break
        record_skip(
            state,
            stage=current,
            after=previous or _default_predecessor(current),
            reason=decision.reason or "",
            covered_by=decision.covered_by,
        )
        previous = current
        current = decision.next_stage
        state["next_stage"] = current
        changed = True
    return changed
