"""Which pause holds a run, and whether a budget flag is that pause's own authority.

A protected operational pause is released only by the operator's authority for that pause
(#379, #486): an explicit change to the bound it exhausted, or a recovery action that checks its
request itself (--grant-recovery, --retry-failed-stage, --abandon-stage, a route answer, a
resolver response). A budget flag for any other bound is a settings write, not that authority,
and neither is a pause intervention, queued feedback, a requested pause or enabling joint
planning (autocode_stop records the pause an intervention interrupted). A correction (brief
feedback, an edited goal, a design reference revision) is a pause's own authority only where
that pause offers feedback (feedback_acknowledges): the exhausted plan-review budget, the
validation-only stop, whose request names --feedback, and the hold an answered semantic blocker
keeps while its contract decision is untaken (answered_blocker_decision). Elsewhere it would put
a human gate in place of the pause, which an answer or approval with --resume-paused then
dispatches past at once (#509).

held_origin() names the pause from the run's own records: its live or queued operational
request, the request its answer consumed, else its saved status. interrupted() is the pause an
unresumed pause intervention interrupted. held_cause() is the saved stop reason without the advice
an operational request appended to it. changes_held_bound() says whether explicit budget flags
change that pause's bound. operational() says whether a pause is one AutoResolver asks an
operational request for (OPERATIONAL_PAUSES); correction_refusal() and feedback_refusal() say
why a correction may not restart planning past the pause holding the run.

Domain layer: it reads saved state only and at runtime imports nothing but autocode_goals (the
request keys) and autocode_provider_refusal (its status name); never the runner, autopilot or a
module that imports them. RunState is imported for type checking only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_planning_feedback as planning_feedback
    from . import autocode_provider_refusal as provider_refusal
    from .autocode_goals import RESOLVER_PROPOSAL_KEY, RESOLVER_REQUEST_KEY
except ImportError:
    import autocode_planning_feedback as planning_feedback
    import autocode_provider_refusal as provider_refusal
    from autocode_goals import RESOLVER_PROPOSAL_KEY, RESOLVER_REQUEST_KEY

planning_incident_acknowledges = planning_feedback.planning_incident_acknowledges

# Every pause AutoResolver publishes an operational_exhaustion request for
# (autocode_resolver_runtime.record_operational_exhaustion asks for these only).
# PAUSED_RATE_LIMIT is intentionally excluded (#4391): after bounded automatic
# retries with backoff, a persistent provider 429 pauses resumably so the
# operator can resume with --resume-paused once the limit window clears.
OPERATIONAL_PAUSES = (
    "PAUSED_RESOLVER_OPERATIONAL",
    "PAUSED_TIMEOUT_RECOVERY",
    "PAUSED_PROVIDER_CAPACITY",
    "PAUSED_PLANNING_BUDGET",
    "PAUSED_TIME_LIMIT",
    "PAUSED_COST_LIMIT",
    "PAUSED_ITERATION_LIMIT",
    "PAUSED_BUDGET",
    "PAUSED_OUTPUT_CAP",
    "PAUSED_CONTEXT_WINDOW",
    "PAUSED_REPORT_REPAIR_LIMIT",
    "PAUSED_REPEATED_FAILURE",
    "PAUSED_RESOLVER",
    "PAUSED_ORCHESTRATOR_WORKER",
    "PAUSED_BUILDER_RETRY_LIMIT",
    "PAUSED_MILESTONE_STALLED",
    "PAUSED_MILESTONE_BUDGET",
    "PAUSED_MILESTONE_TIME_LIMIT",
    "PAUSED_PROVIDER_UNCERTAIN",
    "PAUSED_UNCERTAIN_STAGE",
    "PAUSED_WORKSPACE_BUSY",
    "PAUSED_NO_PROGRESS",
    provider_refusal.STATUS,
)
# The status a pause intervention applies (autocode_stop.STOP_STATUS; that module imports this one).
INTERVENTION_STATUS = "PAUSED_INTERVENTION"
# The operational pauses whose own authority includes brief feedback: an exhausted plan-review
# budget is answered with plan feedback or a new review-call limit (docs/task-run.md). A request
# can offer it too (feedback_acknowledges).
FEEDBACK_ACKNOWLEDGES = ("PAUSED_PLANNING_BUDGET",)

# The bound each budget pause exhausted, when its request does not name one.
PAUSE_BUDGET_KIND = {
    "PAUSED_TIME_LIMIT": "max_seconds",
    "PAUSED_COST_LIMIT": "max_cost_usd",
    "PAUSED_ITERATION_LIMIT": "iteration_ceiling",
    "PAUSED_MILESTONE_TIME_LIMIT": "milestone_max_seconds",
    "PAUSED_MILESTONE_BUDGET": "milestone_max_seconds",
    "PAUSED_MILESTONE_STALLED": "milestone_max_replans",
    "PAUSED_NO_PROGRESS": "no_progress_batches",
    "PAUSED_PLANNING_CALL_LIMIT": "planning_calls",
}
# The explicit flags that change each exhaustible bound (a subset of autocode_configure.BUDGET_ARGUMENTS).
BUDGET_FLAGS = {
    "max_seconds": ("max_seconds",),
    "max_cost_usd": ("max_cost_usd",),
    "iteration_ceiling": ("max_iterations", "legacy_iteration_ceiling", "unlimited_iterations"),
    "milestone_max_seconds": ("max_milestone_seconds",),
    "milestone_max_replans": ("max_milestone_replans",),
    "no_progress_batches": ("no_progress_limit",),
    "planning_calls": ("max_planning_calls",),
}
# The one semantic checkpoint an answered blocker's contract decision may hold (#2434): the
# Resolver's own pause. Every other pause a blocker can arise at — budget, output, context,
# rate, report-repair, repeated-failure, builder-retry, refusal and uncertainty holds — keeps
# its own authority; an allow-list names the exception, not an incomplete deny-list of theirs.
# PAUSED_PLANNING_BUDGET's existing feedback authority (FEEDBACK_ACKNOWLEDGES) is untouched.
DECISION_PAUSE = "PAUSED_RESOLVER"


def _entry_proposal(entry):
    return ((entry or {}).get("identity") or {}).get("proposal") or {}


def _proposal(state: RunState, request_id):
    return _entry_proposal(((state.get("resolver") or {}).get("human_escalations") or {}).get(request_id))


def _held_proposal(state: RunState):
    """The operational proposal behind the pause holding the run: live, queued or consumed; else {}."""
    queued = state.get(RESOLVER_PROPOSAL_KEY) or {}
    if queued.get("scope") == "operational_exhaustion" and queued.get("origin"):
        return queued
    published = state.get(RESOLVER_REQUEST_KEY) or {}
    if published.get("scope") == "operational_exhaustion":
        proposal = _proposal(state, published.get("request_id"))
        if proposal.get("origin"):
            return proposal
    status = state.get("status")
    answered = (state.get("resolver") or {}).get("human_response_frontier") or {}
    if answered.get("pause_status") == status:
        proposal = _proposal(state, answered.get("request_id"))
        if (proposal.get("origin") or {}).get("pause_status") == status:
            return proposal
    return {}


def answered_cause(state: RunState) -> str:
    """The cause a pause still holds for after a person answered its request, or ''.

    respond_operational replaces the stop reason with its receipt note ("AutoResolver received the
    human response; ..."), so an explanation read from the stop reason alone would no longer say why
    the run is paused. The consumed request's own discovered cause says it.
    """
    reason = str(state.get("stop_reason") or "")
    cause = str((_held_proposal(state).get("request") or {}).get("discovered") or "").strip()
    if not cause or reason.startswith(cause):
        return ""
    return cause


def held_origin(state: RunState):
    """The origin of the pause holding the run: its pause_status and, for a budget, the bound's kind."""
    return _held_proposal(state).get("origin") or {"pause_status": state.get("status")}


def interrupted(state: RunState):
    """The pause an applied pause intervention interrupted, until --resume-paused acknowledges it; else None.

    autocode_stop records it as ``pause_intent.held_pause``; a later intervention keeps it.
    """
    intent = state.get("pause_intent") or {}
    held = intent.get("held_pause") or {}
    if state.get("status") == INTERVENTION_STATUS and not intent.get("acknowledged_at") and held.get("status"):
        return dict(held)
    return None


def requested_only(state: RunState) -> bool:
    """A plain requested pause, with no retained failure, recovery work or terminal stop.

    This suppresses a duplicate client confirmation only; Resume still requires
    a person's action and the CLI rechecks the saved pause before continuing.
    """
    status = state.get("status")
    intent = state.get("pause_intent") or {}
    return bool(
        status in ("PAUSED_REQUESTED", INTERVENTION_STATUS)
        and not (intent.get("held_pause") and not intent.get("acknowledged_at"))
        and held_origin(state).get("pause_status") == status
        and not any(
            state.get(key)
            for key in (
                "active_stage",
                "active_runner_check",
                "uncertain_artifacts",
                "pending_report_repair",
                "job_failure",
                "stop_intent",
            )
        )
        and not any(
            isinstance(row, dict) and row.get("kind") == "stop" for row in state.get("applied_interventions") or []
        )
    )


def requested_feedback(state: RunState) -> bool:
    """A clean requested checkpoint may save a correction while retaining its pause.

    Archived recovery evidence is not a live gate. Current requests, uncertain
    ownership and interrupted operational holds keep their existing authority.
    """
    return requested_only(state) and not any(
        state.get(key) for key in ("pending_questions", "user_request", RESOLVER_PROPOSAL_KEY)
    )


def answered_blocker_decision(state: RunState) -> bool:
    """Whether the pause holding ``state`` is an answered semantic blocker waiting for its decision.

    A blocker is the Resolver's semantic diagnosis asking a person; ``provide_information`` on it is
    retained, never applied to the contract, and the hold that remains exists to take the contract
    decision the request asked about (``contract_decision_advice`` names its paths, #675). Only the
    current authenticated answer qualifies: the response frontier holds this pause and this
    contract (or the response still waits for that review and the run still sits at the pause it
    left), the ledger entry it names is consumed with matching request, actor and action, its scope
    is ``blocker``, and the contract the decision revises is still approved. A pending or queued
    request of any kind, a ``leave_paused`` reply, a bound, refusal or uncertain-call pause (their
    own authorities), an interrupted pause, and a contract already changed by the taken decision
    all keep the ordinary refusal.
    """
    resolver = state.get("resolver")
    status = state.get("status")
    if not isinstance(resolver, dict) or not isinstance(status, str):
        return False
    if status != DECISION_PAUSE:
        # The decision holds the Resolver's own semantic pause and nothing else; a blocker
        # answered at any protected operational hold leaves that hold its own authority.
        return False
    contract = state.get("goal_contract") or {}
    if contract.get("approval_status") != "approved":
        # The decision revises an approved contract; once feedback or an edited goal made it a
        # draft, the decision was taken and the ordinary approval flow owns what happens next.
        return False
    # A newer decision owns the run: with a live published request or a queued proposal, the
    # answered blocker no longer holds the frontier, whatever its ledger entry still records.
    if isinstance(state.get(RESOLVER_REQUEST_KEY), dict) or isinstance(state.get(RESOLVER_PROPOSAL_KEY), dict):
        return False
    frontier = resolver.get("human_response_frontier")
    pending_event = None
    if isinstance(frontier, dict) and frontier.get("pause_status") == status:
        source = frontier.get("request_id")
        if not isinstance(source, str) or not source:
            return False
        bound = (frontier.get("binding") or {}).get("contract") or {}
        if bound.get("hash") != contract.get("hash") or bound.get("revision") != contract.get("revision"):
            return False  # the frontier the response holds is not this contract's
    else:
        pending_event = resolver.get("pending_human_response")
        if not (
            isinstance(pending_event, dict)
            and pending_event.get("actor") == "user_cli"
            and pending_event.get("action") == "provide_information"
        ):
            return False
        source = pending_event.get("request_id")
    if not isinstance(source, str) or not source:
        return False
    entry = (resolver.get("human_escalations") or {}).get(source)
    if not isinstance(entry, dict) or entry.get("status") != "consumed":
        return False
    proposal = _entry_proposal(entry)
    response = entry.get("response") or {}
    if pending_event is not None and response != pending_event:
        # The response awaiting review must be exactly the consumed entry's own record,
        # not a stale or mismatched one naming the same request.
        return False
    asked = ((entry.get("identity") or {}).get("binding") or {}).get("contract") or {}
    if asked.get("hash") != contract.get("hash") or asked.get("revision") != contract.get("revision"):
        return False  # the request asked about a different contract than the one now approved
    previous = (proposal.get("origin") or {}).get("pause_status") or proposal.get("previous_status")
    # The pause respond_operational left the run at; anything else holding now is not this decision.
    left = previous if isinstance(previous, str) and previous.startswith("PAUSED_") else "PAUSED_RESOLVER"
    return (
        proposal.get("scope") == "blocker"
        and status == left == DECISION_PAUSE
        and response.get("request_id") == source
        and response.get("actor") == "user_cli"
        and response.get("action") == "provide_information"
    )


def feedback_acknowledges(state: RunState, pause_status):
    """Whether brief feedback is ``pause_status``'s own authority.

    It is for the exhausted plan-review budget, and where the request asked for that pause offers
    it: the validation-only stop (autocode_validation_rounds) names --feedback as the way to
    continue, and it alone carries ``finding_ids``. The request is the one holding the run, else
    the latest asked for that pause (a withdrawn one, while queued input is applied under it).
    It also is for the hold an answered semantic blocker keeps while its contract decision is
    untaken: the person's explicit correction is that decision, so it restarts planning toward a
    fresh approval instead of queueing under the pause (#2434).
    """
    if pause_status in FEEDBACK_ACKNOWLEDGES:
        return True
    if planning_feedback.planning_report_stop(state, pause_status):
        return True
    if pause_status == state.get("status") and answered_blocker_decision(state):
        return True
    proposal = _held_proposal(state)
    if (proposal.get("origin") or {}).get("pause_status") != pause_status:
        asked = [
            entry
            for entry in ((state.get("resolver") or {}).get("human_escalations") or {}).values()
            if isinstance(entry, dict)
            and (_entry_proposal(entry).get("origin") or {}).get("pause_status") == pause_status
            and _entry_proposal(entry).get("scope") == "operational_exhaustion"
        ]
        latest = max(asked, key=lambda entry: str(entry.get("issued_at") or ""), default={})
        proposal = _entry_proposal(latest)
    return bool((proposal.get("request") or {}).get("finding_ids"))


def held_cause(state: RunState, pause_status):
    """The saved stop reason without the advice an operational request for ``pause_status`` appended.

    record_operational_exhaustion stops with the request's cause followed by its advice. Asking
    again from that whole reason would repeat the advice (#486 review), so a reason that starts with
    such a request's own cause yields that cause (the longest, the request that wrote the reason).
    """
    reason = state.get("stop_reason")
    if not isinstance(reason, str):
        return reason
    entries = ((state.get("resolver") or {}).get("human_escalations") or {}).values()
    proposals = [state.get(RESOLVER_PROPOSAL_KEY) or {}, *(_entry_proposal(entry) for entry in entries)]
    causes = [
        str(cause).strip()
        for proposal in proposals
        if proposal.get("scope") == "operational_exhaustion"
        and (proposal.get("origin") or {}).get("pause_status") == pause_status
        and (cause := (proposal.get("request") or {}).get("discovered"))
        and str(cause).strip()
        and reason.startswith(str(cause).strip())
    ]
    return max(causes, key=len) if causes else reason


def operational(status):
    """Whether ``status`` is a pause only its own operational authority releases."""
    return status in OPERATIONAL_PAUSES


def _has_published_request(state: RunState) -> bool:
    """Whether a live AutoResolver human request is currently published for the person."""
    if state.get("status") != "WAITING_FOR_USER":
        return False
    published = state.get(RESOLVER_REQUEST_KEY)
    if not isinstance(published, dict) or not published.get("request_id"):
        return False
    entry = ((state.get("resolver") or {}).get("human_escalations") or {}).get(published["request_id"])
    return isinstance(entry, dict) and entry.get("status") == "asked"


def correction_refusal(state: RunState, correction):
    """Why ``correction`` (feedback, an edited goal, a design revision) may not restart planning past the held pause.

    None when it may. A correction asks for a fresh approval in place of the pause, and an approval
    with --resume-paused dispatches the Planner at once (#509), so it is refused at an operational
    pause that does not offer feedback, including one a pause intervention interrupted.
    """
    pause = (interrupted(state) or {}).get("status") or held_origin(state).get("pause_status")
    if operational(pause) and not feedback_acknowledges(state, pause):
        suffix = " (AutoResolver's request names how)" if _has_published_request(state) else ""
        return f"{correction} does not acknowledge {pause}; resolve that pause first{suffix}."
    return None


def feedback_refusal(state: RunState):
    """Why brief feedback may not restart planning past the pause holding ``state``; None when it may."""
    refusal = correction_refusal(state, "Brief feedback")
    return refusal and refusal + " Queued feedback is applied under the pause."


def changes_held_bound(explicit_flags, origin):
    """Whether ``explicit_flags`` (the budget flags typed on this command) change the bound ``origin`` exhausted."""
    kind = (origin.get("budget") or {}).get("kind") or PAUSE_BUDGET_KIND.get(origin.get("pause_status"))
    return any(flag in (explicit_flags or ()) for flag in BUDGET_FLAGS.get(kind, ()))


def held_pause(state: RunState, *, own_status):
    """The pause already holding the run, for an intervention landing on it; None when it was running.

    ``own_status`` is the intervention's own pause status, which interrupts nothing. A run waiting on
    an operational request is held at that request's pause, not at the request.
    """
    status = str(state.get("status") or "")
    if status in ("WAITING_FOR_USER", "RESOLVER_PENDING"):
        status = str(held_origin(state).get("pause_status") or "")
    if not status.startswith("PAUSED_") or status == own_status:
        return None
    # feedback: whether queued feedback is that pause's own authority (read by autocode_stop).
    return {
        "status": status,
        "stop_reason": held_cause(state, status),
        "feedback": feedback_acknowledges(state, status),
    }
