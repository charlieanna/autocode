"""A run's planning cycle: begin one, archive the one before it, and decide whether a Requirements handoff
renews it.

The cycle records ``turn_event_id`` from the human follow-up receipt; the small-brief
depth policy uses it to scope archived default charges, without resetting usage.
The cycle is the ``planning`` record: its Plan Reviewer charges, reports and final token. Pure steps over
the run state. The planning unit (units/autoplanner) re-exports them, so ``autocode_planning.start`` and the
others are the same functions as before. The goal lifecycle (autocode_goal_lifecycle) begins a cycle from
here when a drafted contract goes to plan review: it used to import the planning unit for that, and the
planning unit imports the goal lifecycle, which closed an import cycle.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_plan_defects as plan_defects
    from . import autocode_plan_revision_scope as revision_scope
    from . import autocode_roles as role_names
    from . import autocode_stage_gate as stage_gate
except ImportError:
    import autocode_plan_defects as plan_defects
    import autocode_plan_revision_scope as revision_scope
    import autocode_roles as role_names
    import autocode_stage_gate as stage_gate


def planning_inputs(state: RunState):
    """What may renew a v2 planning cycle, as sorted IDs: the user's answers and brief feedback (corrections,
    queued interventions and follow-ups). Model output adds none of them."""
    feedback = [row for row in state.get("brief_feedback") or [] if isinstance(row, dict) and row.get("id")]
    return sorted(
        ["answer:" + str(key) for key in state.get("answers") or {}]
        + ["feedback:" + str(row["id"]) for row in feedback]
    )


def draft_waits(state: RunState, body) -> bool:
    """Whether a draft just installed is waiting, with no planning cycle to record it in.

    Waiting on an answer (a blocking question the person or AutoCode holds), or on the Planner: install_draft
    settled a defect in the plan itself (a command the tool boundary refuses, a guard the original code
    contradicts, a plan that contradicts itself) and sent the Planner back with that correction, before any
    cycle began. Such a first draft has no planning record, so nothing may read ``state["planning"]``. A draft
    that already has a cycle is recorded in it as before, whatever install_draft decided."""
    try:
        from . import autocode_resolver_human as human
    except ImportError:
        import autocode_resolver_human as human
    return bool(
        human.internal_questions(state)
        or body["open_blocking_questions"]
        or ("planning" not in state and state.get("next_stage") in ("draft_plan", "requirements"))
    )


def internal_answer_restart(state: RunState):
    """Planning restarts because AutoCode settled a reviewer's technical question itself, not the person.

    Under the small-brief total (#1564) the next cycle would carry a spent allowance into a plan that still
    needs its review; ``new_cycle`` renews it once per run for this cause. Any other cycle that already holds
    the Plan Reviewer's first review carries that review and its charges into the next one (inherits_review)."""
    planning = state.get("planning")
    if isinstance(planning, dict):
        planning["internal_answer_restart"] = True


def source_change_restart(state: RunState):
    """Planning restarts because the checkout changed after the Plan Reviewer's final review, not the plan.

    The plan was reviewed against source that is no longer there (a pull or commit in the workspace), so
    the next cycle reviews the same plan against the current source. Under the small-brief total (#1564)
    the reviews spent on the old source would leave that re-check no allowance, and the run would ask the
    person to raise a limit for a review AutoCode itself required; ``new_cycle`` renews it for this cause.
    The deferred-approval restart bound (autocode_run_records) still limits how often it can recur."""
    planning = state.get("planning")
    if isinstance(planning, dict):
        planning["source_change_restart"] = True


# What an internal-answer restart carries from the archived cycle: the reviewer's first review and the Planner's
# answer to it, the allowance they were charged against and the depth decisions made for this plan.
INHERITED_REPORTS = ("review_plan", "revise_plan")
INHERITED_KEYS = (
    "review_call_limit",
    "review_call_limit_origin",
    "adaptive",
    "internal_answer_renewals",
    "internal_answer_renewal_round",
    "revision_review_renewals",
    "revision_review_renewal",
)


def new_feedback(state: RunState, archived) -> list[str]:
    """The person's feedback on an unapproved plan given since ``archived`` began, as sorted planning_inputs IDs.

    A change the person asks for while the plan waits for their approval is a new review round (#3094): under
    the small-brief total (#1564) the revised draft otherwise inherited the spent allowance and paused for a
    raise before anyone reviewed it. Only the person's recorded feedback counts; an answer, a retried report or
    any model output adds none, and an archived record saved without inputs grants nothing. A correction of an
    approved plan keeps its own bounded recovery (autocode_planning_correction_budget)."""
    before = archived.get("inputs") if isinstance(archived, dict) else None
    if not isinstance(before, list):
        return []
    approved = {
        row.get("token")
        for row in state.get("user_events") or []
        if isinstance(row, dict) and row.get("kind") == "goal_approval"
    }
    unapproved = {
        "feedback:" + str(row["id"])
        for row in state.get("brief_feedback") or []
        if isinstance(row, dict) and row.get("id") and row.get("contract_token") not in approved
    }
    return sorted((set(planning_inputs(state)) - set(before)) & unapproved)


def inherits_review(archived) -> bool:
    """Whether the cycle after ``archived`` continues its review instead of starting one.

    AutoCode settled a technical question with the Planner's proposed default (autocode_technical_questions.settle)
    after the Plan Reviewer had reviewed the draft. A live vague-brief run (2026-10-20) then redrafted under a
    fresh allowance and the reviewer, given nothing of its first review, reviewed the new draft cold and raised
    four new blocking concerns; the run reached its time cap with no plan. Model output never renews the
    allowance: the redraft is the Planner's answer to the saved review. The small-brief total (#1564) keeps its
    own one-time renewal, and the v2 flow has no legacy first review to carry."""
    return bool(
        archived
        and archived.get("internal_answer_restart")
        and not archived.get("review_depth_reduced")
        and ((archived.get("reports") or {}).get("review_plan") or {}).get("report")
    )


def review_limit(state: RunState, planning) -> int:
    """This cycle's review allowance, 0 for unlimited (units.autoplanner.review_call_limit validates it)."""
    limit = planning.get("review_call_limit", (state.get("settings") or {}).get("planning_review_call_limit", 2))
    return limit if type(limit) is int and limit >= 0 else 2


def remaining_reviews(state: RunState, planning):
    """Review calls left in this cycle; None when the allowance is unlimited."""
    limit = review_limit(state, planning)
    return None if limit == 0 else max(0, limit - planning.get("plan_review_calls", 0))


def _inherit_review(state: RunState, archived):
    planning = state["planning"]
    planning["reports"] = {
        stage: copy.deepcopy(archived["reports"][stage]) for stage in INHERITED_REPORTS if stage in archived["reports"]
    }
    planning["plan_review_calls"] = archived.get("plan_review_calls", 0)
    if archived.get("review_charges"):
        planning["review_charges"] = list(archived["review_charges"])
    for key in INHERITED_KEYS:
        if key in archived:
            planning[key] = copy.deepcopy(archived[key])
    planning["inherited_review"] = {
        "cycle": len(state.get("planning_history") or []) - 1,
        "plan_review_calls": planning["plan_review_calls"],
        "reports": sorted(planning["reports"]),
    }
    explicit = planning.get("review_call_limit_origin") == "user_explicit" or bool(
        (state.get("settings") or {}).get("planning_review_call_limit_origin")
    )
    round_ = person_rounds(state)
    renewed = planning.get("internal_answer_renewals") and planning.get("internal_answer_renewal_round", 0) >= round_
    if remaining_reviews(state, planning) == 0 and not renewed and not explicit:
        # The final review asked the question, so the allowance is spent: one more call, once per round of the
        # person's input, so the redraft gets its final review instead of a budget pause nobody can answer. Once
        # per run was not enough: after the person approved the corrected plan, the tool boundary refused one of
        # its commands, and that second correction paused asking the person to raise the review limit (#4015).
        # A round needs the person, so AutoCode never loops here. A limit the person chose (a flag or
        # config.toml) is never raised here.
        limit = review_limit(state, planning)
        planning.update(
            review_call_limit=limit + 1,
            review_call_limit_origin="runner_default",
            internal_answer_renewals=int(planning.get("internal_answer_renewals") or 0) + 1,
            internal_answer_renewal_round=round_,
        )
        planning["inherited_review"]["renewed"] = {"from": limit, "to": limit + 1}


def person_rounds(state: RunState) -> int:
    """How many rounds of the person's input the run has had: answers, feedback, goal edits and approvals."""
    return sum(
        1
        for event in state.get("user_events") or []
        if event.get("actor") == "user_cli" and event.get("kind") in plan_defects.USER_INPUT
    )


def new_cycle(state: RunState, *, new_turn=False):
    """Archive the planning record, with its reports and review charges, and begin a cycle under the configured
    review allowance. A v2 cycle records the inputs it began after (planning_inputs, read by admit_requirements).
    After an internal-answer restart the cycle inherits the archived review instead (inherits_review)."""
    archived = state.get("planning")
    if archived:
        state.setdefault("planning_history", []).append(copy.deepcopy(archived))
    stage_gate.drop_skips(state, stage_gate.PLANNING_SKIP_STAGES)
    state["planning"] = {"plan_review_calls": 0, "reports": {}, "final_token": None}
    settings = state.get("settings") or {}
    if (
        not archived
        and not state.get("planning_history")
        and not any(key in settings for key in ("planning_review_call_limit", "planning_review_call_limit_origin"))
    ):
        # Mark only a known original built-in allowance. Never reinterpret a
        # retained unmarked/configured cap as a default when a cycle restarts.
        state["planning"].update(review_call_limit=2, review_call_limit_origin="runner_default")
    if inherits_review(archived):
        _inherit_review(state, archived)
    # Scope default depth-policy history to this human turn, not the whole chat.
    # Internal replans keep the same event; model output cannot create one.
    turn = (state.get("turns") or [{}])[-1]
    if turn.get("event_id"):
        state["planning"]["turn_event_id"] = turn["event_id"]
    # Only a bound the person set during this run is explicit. The settings' origin names where a default
    # allowance came from (config.toml, #1565); that is the size of each cycle's allowance, not a total.
    explicit = bool(archived and archived.get("review_call_limit_origin") == "user_explicit")
    if archived and archived.get("review_depth_reduced") and (not new_turn or explicit):
        # A small clear brief pays one total allowance across cycles (#1564): the
        # revision restarts the record, not the counter.
        state["planning"]["review_depth_reduced"] = True
        state["planning"]["review_calls_before_policy"] = archived.get("review_calls_before_policy", 0)
        state["planning"]["plan_review_calls"] = archived.get("plan_review_calls", 0)
        renewals = archived.get("internal_answer_renewals", 0)
        state["planning"]["internal_answer_renewals"] = renewals
        if archived.get("revision_review_renewals"):  # once per run (#1815), as the internal-answer renewal
            state["planning"]["revision_review_renewals"] = archived["revision_review_renewals"]
        if archived.get("source_change_restart"):
            # The carried charges reviewed source that changed; the re-check of the same plan starts afresh.
            state["planning"].update(
                plan_review_calls=0, source_change_renewal={"from": archived.get("plan_review_calls", 0), "to": 0}
            )
        elif archived.get("internal_answer_restart") and not renewals:
            # AutoCode settled the reviewer's technical question itself and planning restarted, so the
            # redrafted plan needs a review the carried total had already spent: a live run dead-ended at
            # 2/2 with nobody to ask. One fresh allowance per run; a second internal restart still stops.
            state["planning"].update(plan_review_calls=0, internal_answer_renewals=1)
        if archived.get("review_call_limit_origin") in ("user_explicit", "runner_default"):
            # Carry the saved bound with the same-turn charges it limits. A
            # runner-default renewal is no new allowance on this restart; a new
            # human turn still gets its configured default rather than this one.
            state["planning"].update(
                review_call_limit=archived["review_call_limit"],
                review_call_limit_origin=archived["review_call_limit_origin"],
            )
        feedback = [] if explicit else new_feedback(state, archived)
        limit = review_limit(state, state["planning"])
        if feedback and limit:
            # The person asked for this revision (#3094): its draft gets a fresh allowance on top of the calls
            # already charged, at the same reduced depth, as a new request would. Usage is never erased, and a
            # total the person chose stays a total, as on a new turn.
            used = state["planning"]["plan_review_calls"]
            allowance = review_limit(state, {})
            renewed = max(limit, used + (allowance or 2))
        if feedback and limit and renewed > limit:
            state["planning"].update(
                review_call_limit=renewed,
                review_call_limit_origin="runner_default",
                feedback_renewal={"feedback": feedback, "calls_used": used, "from": limit, "to": renewed},
            )
    if new_turn and archived and explicit:
        state["planning"].update(plan_review_calls=archived.get("plan_review_calls", 0))
        if "review_call_limit" in archived:
            state["planning"].update(
                review_call_limit=archived["review_call_limit"], review_call_limit_origin="user_explicit"
            )
    saved_review_limit = state.get("settings", {}).get("planning_review_call_limit")
    if type(saved_review_limit) is int and saved_review_limit == 0:
        state["planning"].update(review_call_limit=0, review_call_limit_origin="user_explicit")
    # The first legacy correction draft must also be distinguishable from a
    # later machine-only restart in the same clarification episode.
    state["planning"]["inputs"] = planning_inputs(state)
    return state["planning"]


def admit_requirements(state: RunState, previous_token):
    """The planning record for the v2 Requirements handoff just accepted (#1252); ``previous_token`` is the
    requirements_artifact_token it replaced.

    A changed handoff after new input (planning_inputs: an answer, feedback or a follow-up)
    begins a new cycle, as each Planner draft does on the legacy flow: corrective feedback on a reviewed plan
    otherwise left the new plan's first review refused for the old cycle's charges. The same handoff admitted
    again, or a different one with no new input (a retried or repaired report), keeps the cycle and its spent
    reviews, so model output never renews the allowance. A record saved before this rule has no inputs: it is
    bound to the current ones and keeps its charges."""
    planning = state.get("planning")
    if not planning:
        return new_cycle(state)
    inputs = planning_inputs(state)
    if not isinstance(planning.get("inputs"), list):
        planning["inputs"] = inputs
        return planning
    if state.get("requirements_artifact_token") != previous_token and set(inputs) - set(planning["inputs"]):
        return new_cycle(state)
    return planning


def start(state: RunState):
    """Begin (or restart) planning: archive the previous planning record and route to plan review."""
    try:
        from . import autocode_resolver_human as human
    except ImportError:
        import autocode_resolver_human as human
    planning = new_cycle(state)
    revision_scope.record(state)
    state.pop(human.PRIVATE, None)
    state.pop(human.PUBLIC, None)
    state.pop("user_request", None)
    next_stage = "plan_review" if role_names.planning_flow(state) == "v2" else "review_plan"
    if next_stage == "review_plan" and planning.get("inherited_review"):
        remaining = remaining_reviews(state, planning)
        if remaining is not None and remaining <= 1:
            # The redraft answers the inherited review as a revision would: with one call left, the final review
            # decides on it (what it cannot settle returns as blocking questions, as after any revision). With
            # more, the Plan Reviewer re-reviews it with its earlier concerns in the packet (previous_review).
            next_stage = "finalize_plan"
        planning["inherited_review"]["next_stage"] = next_stage
    state.update({"status": "RUNNING", "phase": "PLANNING", "next_stage": next_stage, "pending_questions": []})
