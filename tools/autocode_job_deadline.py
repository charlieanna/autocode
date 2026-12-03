"""A workflow job stopped by its hard stage deadline retries itself with a longer one (#2605).

A hard stage limit is AutoCode's own machinery: the model was working, and nothing about its
route needs deciding. So instead of pausing on a person question about models, the stopped job
(the Investigator of a stuck stage, the Design Reviewer, ...) is retried once more on the same route with its stage
deadline doubled, never past the run's remaining total time, at most ``MAX_EXTENSIONS`` times for
that job in a run. The run's money cap still applies before every launch. Each extension is
recorded as a runner ``user_events`` entry (``EVENT``) with its reason, so the report and the
verification view show the decision.

The longer deadline belongs to that job's exact retry, not to the run (#2823): it is saved as the
failure's ``retry_stage_timeout_seconds`` and ``launch_limit`` gives it only to the authorized retry
of that job. The run's own ``stage_timeout_seconds`` stays as the person set it, so every other
stage, and the job's next run after it completes, keep their deadline.

``plan`` and ``launch_limit`` are pure; autocode_job_failure applies them. Imports nothing from AutoCode.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_budget_state as budget_state
    from . import autocode_roles as roles
except ImportError:
    import autocode_budget_state as budget_state
    import autocode_roles as roles

MAX_EXTENSIONS = 2
EVENT = "automatic_job_stage_deadline_extended"
PLANNING_INVESTIGATION_TIMEOUT = 600
_REPORT_FAULT_STATUSES = frozenset(
    {"PAUSED_INVALID_OUTPUT", "PAUSED_REPORT_REPAIR_LIMIT", "PAUSED_REPORT_REPAIR_INPUT"}
)


def is_planning_report_fault_investigation(state: RunState, stage: str | None) -> bool:
    """Whether ``stage`` is an Investigator call diagnosing a planning-stage report fault (#4413)."""
    if stage != "investigate_stuck":
        return False
    req = state.get("stuck_investigation")
    if not isinstance(req, dict) or req.get("in_force") or req.get("mode") == "builder_failure":
        return False
    if str(req.get("stage") or "") not in roles.ALL_PLANNING_STAGES:
        return False
    if req.get("status") in _REPORT_FAULT_STATUSES:
        return True
    if req.get("status") == "PAUSED_REPEATED_FAILURE":
        latest = next(
            (
                row
                for row in reversed(state.get("stuck_investigations") or [])
                if isinstance(row, dict) and row.get("identity") == req.get("identity")
            ),
            None,
        )
        if isinstance(latest, dict) and latest.get("trigger") == "rejected_output":
            return True
        return "report repair" in str(req.get("reason") or "").lower()
    return False


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def used(state: RunState, stage) -> int:
    """Automatic deadline extensions already spent on ``stage`` in this run."""
    return sum(
        1
        for event in state.get("user_events") or []
        if isinstance(event, dict) and event.get("kind") == EVENT and event.get("stage") == stage
    )


def _seconds(value):
    return value if type(value) is int and value > 0 else None


# How close to its hard limit a signalled stop must come to count as that limit's stop: the larger of
# this many seconds (the supervision receipts' own suspension tolerance) and one percent of the limit.
DEADLINE_TOLERANCE_SECONDS = 30


def reached_deadline(record: dict) -> bool:
    """Whether a stopped attempt not recorded as timed out ran out its hard stage limit (#4422).

    A stage stopped at its limit can be finished on another path than the deadline's own: the
    keeper's cleanup outran its bound and the run paused at process cleanup, and the attempt was
    then reconciled as interrupted, ``exit -15 without a terminal report``. Its recorded duration
    against the limit it ran under shows what stopped it, so the recovery that follows is the
    deadline's (a longer deadline, #2605), not a retry on the same hour. Observed, not guessed: the
    provider ended on a signal, and it ran within the tolerance of its whole limit.
    """
    if record.get("timed_out") or record.get("abandoned"):
        return False
    limit = _seconds(record.get("stage_timeout_seconds"))
    duration = _number(record.get("duration_seconds"))
    exit_code = record.get("exit_code")
    if limit is None or duration is None or not (exit_code is None or (type(exit_code) is int and exit_code < 0)):
        return False
    return duration >= limit - max(DEADLINE_TOLERANCE_SECONDS, limit / 100)


def mark_deadline(record: dict) -> bool:
    """Record a stop ``reached_deadline`` recognizes as the hard-deadline stop it was; True when it did."""
    if not reached_deadline(record):
        return False
    limit = record["stage_timeout_seconds"]
    record.update(
        timed_out=True,
        timeout_kind="stage",
        timeout_reason=(
            f"Stage reached its {limit}-second hard runtime limit "
            f"(stopped after {record['duration_seconds']:.0f} seconds on signal {record.get('exit_code')})"
        ),
        timeout_evidence="duration",
    )
    return True


def plan(state: RunState, failure: dict, recovery: dict, *, abandoned: bool, deadline=None) -> dict | None:
    """The extension to apply for this stopped job, or None when the stop is not one AutoCode settles.

    Only an authenticated hard stage-deadline stop qualifies: not a person setting the attempt
    aside, not another limit (an idle or exploration-budget stop), not a stage whose deadline is
    unset or already at the run's remaining time, and not a job that spent its extensions.
    ``deadline`` is the deadline the stopped attempt ran under (a retry may already have run on an
    extended one); without it, the run's saved stage limit.
    """
    if (
        abandoned
        or is_planning_report_fault_investigation(state, failure.get("stage"))
        or failure.get("kind") != "timeout"
        or recovery.get("timeout_kind") != "stage"
        or recovery.get("attempt_id") != failure.get("attempt_id")
    ):
        return None
    limits = (state.get("settings") or {}).get("limits") or {}
    old = _seconds(limits.get("stage_timeout_seconds") if deadline is None else deadline)
    if old is None:
        return None
    spent = used(state, failure.get("stage"))
    if spent >= MAX_EXTENSIONS:
        return None
    new = old * 2
    total = _number(limits.get("max_seconds"))
    if total is not None and total > 0:
        new = min(new, int(total - (_number(budget_state.raw_active_seconds(state)) or 0)))
    if new <= old:
        return None
    return {"from": old, "to": new, "extension": spent + 1, "of": MAX_EXTENSIONS}


def authorized_retry(state: RunState, stage, *, report_only=False) -> bool:
    """Whether this launch is the exact job retry whose authorization is still unconsumed.

    The hard deadline and startup policy read this same binding before admission; admission still
    checks the source and configuration before consuming it or starting a provider.
    """
    failure = state.get("job_failure") or {}
    authorization = state.get("job_retry_authorization") or {}
    return bool(
        not report_only
        and failure.get("stage") == stage
        and authorization.get("stage") == stage
        and authorization.get("consumed") is False
        and failure.get("job_retry_token")
        and authorization.get("token") == failure["job_retry_token"]
    )


def launch_limit(state: RunState, stage, configured, *, report_only=False):
    """The authorized retry keeps its saved hard deadline; every other launch keeps ``configured``."""
    retry = _seconds((state.get("job_failure") or {}).get("retry_stage_timeout_seconds"))
    return retry if retry is not None and authorized_retry(state, stage, report_only=report_only) else configured


def reason(job: str, extension: dict) -> str:
    """What AutoCode decided, for the stop record and the report."""
    return (
        f"{job} reached its {extension['from']}-second stage deadline while working. AutoCode retries it on the "
        f"same model with a {extension['to']}-second deadline (extension {extension['extension']} of "
        f"{extension['of']}), within the run's time and cost caps."
    )


def exhausted(job: str, spent: int) -> str:
    """Why a timed-out job paused after AutoCode's own extensions: the retry is all that is left."""
    return (
        f"AutoCode already retried the {job} on {spent} longer deadline{'s' if spent != 1 else ''} on the same "
        "model, so it now waits for its exact retry; no other model is needed"
    )
