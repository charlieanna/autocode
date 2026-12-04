"""A role's quota ran out: ask the person for a model, apply the one they name, record it (#184).

A provider's content-filter refusal (PAUSED_CONTENT_FILTER, autocode_provider_refusal)
is the same kind of stop: it is about the model, and the same model is likely to refuse again.
There is no fallback list, configuration table or automatic switch. Either stop
(PAUSED_BUDGET or PAUSED_CONTENT_FILTER) publishes one question, ``route-<role>``,
which only a person can answer: it has no proposed default and is never delegable.
A refusal's question names the run's other configured models that would pass the
launch rules, as advice, never as a default. The answer is a model
for the same engine; it must pass the same format and cross-model rules a launch
applies. Applying it is a recorded ``route_assignment`` in ``user_events``.

A workflow job (autocode_jobs.STAGES) stopped this way pauses under autocode_job_failure with
one exact retry bound to the run's configuration (#463). Its question is kept on that failure,
not published: it is answered with ``--answer route-<role>=MODEL --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)``
(autocode_job_route), which issues a new exact-retry token for the named model. The Design
Reviewer's and the stuck-stage Investigator's routes have no --<role>-model flag, so only that
answer routes them.

Pure functions over the saved state. This module imports nothing from the runner:
the provider-error classifier (``failure_status``) and the cross-model rule
(``cross_check``) arrive as arguments, so the status view can read it too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import copy
import re
from pathlib import Path

try:
    from . import autocode_context_window as context_window
    from . import autocode_escalation as escalation
    from . import autocode_output_cap as output_cap
    from . import autocode_preflight_stop as preflight_stop
    from . import autocode_provider_refusal as provider_refusal
    from . import autocode_role_route as role_route
    from . import autocode_role_transport as role_transport
    from . import autocode_roles as roles
    from . import autocode_route_fit as route_fit
    from . import autocode_stage_roles as stage_roles
    from . import autocode_verifier_independence as verifier_independence
except ImportError:
    import autocode_context_window as context_window
    import autocode_escalation as escalation
    import autocode_output_cap as output_cap
    import autocode_preflight_stop as preflight_stop
    import autocode_provider_refusal as provider_refusal
    import autocode_role_route as role_route
    import autocode_role_transport as role_transport
    import autocode_roles as roles
    import autocode_route_fit as route_fit
    import autocode_stage_roles as stage_roles
    import autocode_verifier_independence as verifier_independence

PREFIX = "route-"
CATEGORY = "quota"  # a non-inferable question category (autocode_goals); all model stops use it
QUOTA_STATUS = "PAUSED_BUDGET"
REFUSAL_STATUS = provider_refusal.STATUS
OUTPUT_STATUS = output_cap.STATUS
# The request no longer fit the model's context window, or the provider compacted the conversation (#1942):
# a person names a model with a larger window, or gives the job a smaller task.
CONTEXT_STATUS = context_window.STATUS
AUTO_SWITCH_STATUSES = (QUOTA_STATUS, REFUSAL_STATUS, OUTPUT_STATUS)
STATUSES = (*AUTO_SWITCH_STATUSES, CONTEXT_STATUS)
AUTH_STATUS = "PAUSED_AUTH"
# Authentication rerouting is limited to retained workflow jobs with exact tokens.
TIMEOUT_STATUS = "PAUSED_PROVIDER_TIMEOUT"
JOB_STATUSES = STATUSES + (AUTH_STATUS, TIMEOUT_STATUS)
# An exact retry can stop before launch to consume a queued pause. Its unconsumed
# authorization keeps the same recovery available; it never grants a new attempt.
JOB_PREFLIGHT_PAUSES = (AUTH_STATUS, "PAUSED_BILLING_ROUTE", "PAUSED_INTERVENTION")
# The cross-model guard is the same kind of model question: a person names the
# verifier's next model. It is not a provider stop, so it is kept out of STATUSES
# (which classify attempt failures) and added to MODEL_STOPS for --answer.
CROSS_MODEL_STATUS = "PAUSED_CROSS_MODEL"
CROSS_CAUSE = "cross_model"
MODEL_STOPS = JOB_STATUSES + (CROSS_MODEL_STATUS,)


def stop_cause(status):
    """The public route cause for a classified model stop."""
    return {
        QUOTA_STATUS: "quota",
        REFUSAL_STATUS: "content_filter",
        OUTPUT_STATUS: "output_limit",
        CONTEXT_STATUS: "context_window",
        AUTH_STATUS: "authentication",
        TIMEOUT_STATUS: "timeout",
        CROSS_MODEL_STATUS: CROSS_CAUSE,
    }.get(status)


_STOPPED = {
    QUOTA_STATUS: "stopped on quota",
    REFUSAL_STATUS: "its provider's content filter refused",
    OUTPUT_STATUS: "exhausted its response output limit",
    CONTEXT_STATUS: "ran out of its model's context window",
    AUTH_STATUS: "failed provider authentication",
    TIMEOUT_STATUS: "exceeded its execution time limit",
}
KIND = "route_assignment"
_UNRECORDED_EFFORT = object()
# Roles a person can route by flag on resume (autocode_args: --<role>-model).
ROLES = ("task_planner", "builder", "tester", "completion", "planner", "requirements", "resolver", "plan_reviewer")
# Workflow-job models are changed by an answer with the exact job token, never a
# resume flag. The stuck-stage Investigator answer also saves its preparation pin.
JOB_ROLES = ("architect", "stuck_investigator", "acceptance_tester")
ROUTABLE = ROLES + JOB_ROLES
_JOB_PAUSES = ("PAUSED_JOB_FAILURE", "PAUSED_STAGE_ABANDONED")  # autocode_job_failure.PAUSES
_OPENCODE_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]*/[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,120}")


def stop_description(status: str) -> str:
    """The stopped model cause shared by serial, job and parallel recovery advice."""
    return (
        "was refused by its provider's content filter"
        if status == REFUSAL_STATUS
        else _STOPPED.get(status, _STOPPED[QUOTA_STATUS])
    )


def flag(role: str) -> str:
    return "--" + role.replace("_", "-") + "-model"


def engine(settings: dict, role: str) -> str:
    """The session engine a role runs on (autocode_stage_roles.engine_for, but accepting no settings)."""
    return ((settings or {}).get("roles") or {}).get(role, {}).get("engine", (settings or {}).get("engine", "codex"))


def model_problem(role: str, model, *, role_engine: str, configured_tool: bool, label: str | None = None) -> str | None:
    """Why ``model`` cannot be saved for ``role`` on its engine, or None. One rule for configure and here.

    ``label`` is the job a person sees (``Tester``); configure, which has no stage, falls back to the role.
    """
    label = label or role.title()
    if role_engine == "codex":
        if not isinstance(model, str) or "/" in model:
            return f"{label} uses a bare Codex model name on the Codex engine, e.g. gpt-5.6-sol"
        return None
    if not configured_tool:
        # Preserve OpenCode's catalogue identifier, not a Codex alias or a
        # provider whitelist. check_models verifies actual availability.
        if not isinstance(model, str) or not _OPENCODE_MODEL.fullmatch(model):
            return (
                f"{label} requires an OpenCode provider/model identifier; "
                "saved session engines cannot be switched on resume"
            )
        return None
    if not isinstance(model, str) or not model.strip() or any(char.isspace() for char in model):
        return f"{label} requires a model name from the provider config"
    return None


def _attempt_id(record: dict) -> str | None:
    if record.get("output") and isinstance(record.get("iteration"), int):
        return f"{record['iteration']:03d}/{Path(record['output']).stem}"
    return None


def _launched_model(record: dict) -> str | None:
    """The model the attempt was launched on, from its saved route or command (as autocode_status reads it)."""
    route = record.get("launch_route") or {}
    if route.get("model"):
        return str(route["model"])
    command = record.get("command")
    if not isinstance(command, list):
        command = []
    for flag in ("--model", "-m"):
        if flag in command[:-1]:
            return str(command[command.index(flag) + 1])
    return None


def _routable(state: RunState, record: dict) -> str | None:
    role = record.get("route_role") or record.get("role")
    configured = (state.get("settings") or {}).get("roles") or {}
    if role in ROUTABLE and isinstance(configured.get(role), dict) and not state.get("parent_run"):
        return role
    return None


def _preflight_roles(state: RunState, probe: dict) -> list[str]:
    """The routable roles a probe's stop covers: the role the next stage launches on when the probe named it, else every named role."""
    configured = (state.get("settings") or {}).get("roles") or {}
    named = probe.get("preflight_roles")
    stage = state.get("next_stage")
    # A probe saved before it recorded its roles was for the stage the run was about to launch.
    candidates = named if isinstance(named, list) else [stage]
    covered = [role for role in candidates if isinstance(role, str) and _routable(state, {"role": role})]
    if not isinstance(named, list):
        return covered
    # The route has moved since the probe: a resume probes the new model.
    covered = [role for role in covered if (configured.get(role) or {}).get("model") == probe.get("model")]
    launched = stage_roles.role_for(state, stage)
    job = roles.job_for_stage(stage) if isinstance(stage, str) else None
    if launched == "task_planner" and job in ("plan_reviewer", "completion", "resolver") and job in configured:
        launched = job  # as the planning unit and the runner launch it
    return [launched] if isinstance(launched, str) and launched in covered else covered


def job_stop_status(failure: dict) -> str | None:
    """Include retained pre-auth/timeout-routing failures without mutating their evidence.

    A stage-deadline stop (``deadline_stop``) is not a model stop: it is retried exactly (#2605).
    """
    if deadline_stop(failure) and not failure.get("pause_status"):
        return None
    return failure.get("pause_status") or {"provider_auth": AUTH_STATUS, "timeout": TIMEOUT_STATUS}.get(
        str(failure.get("kind") or "")
    )


def deadline_stop(failure: dict) -> bool:
    """A workflow job stopped by its hard stage deadline: AutoCode's own limit, never a question about models.

    autocode_job_deadline extends the deadline first; once that is spent the job takes its exact
    retry on the same model (#2605). Another limit (the exploration budget, ``progress``) still
    asks its model question, and a failure saved before the kind was recorded keeps its own.
    """
    return failure.get("kind") == "timeout" and failure.get("timeout_kind") == "stage"


def job_pause_current(state: RunState) -> bool:
    """True when ``job_failure`` is the pause the run is in now.

    A later non-job ``--abandon-stage`` can leave the old failure in place and
    write its own recovery record (#567). That pause is not this job. A failure
    with no recovery record is still current: older job pauses, and callers that
    only set ``job_failure``, keep the exact retry.
    """
    failure = state.get("job_failure") or {}
    if not failure:
        return False
    status = state.get("status")
    if status in JOB_PREFLIGHT_PAUSES:
        authorization = state.get("job_retry_authorization") or {}
        pause = state.get("pause_intent") or {}
        held = pause.get("held_pause") or {}
        interrupted_job = (
            status == "PAUSED_INTERVENTION" and not pause.get("acknowledged_at") and held.get("status") in _JOB_PAUSES
        )
        if (
            state.get("active_stage")
            or state.get("active_runner_check")
            or state.get("next_stage") != failure.get("stage")
            or (
                not interrupted_job
                and (
                    authorization.get("consumed") is not False
                    or authorization.get("token") != failure.get("job_retry_token")
                    or authorization.get("stage") != failure.get("stage")
                )
            )
        ):
            return False
    elif status not in _JOB_PAUSES:
        return False
    recovery = state.get("recovery_context") or {}
    if not recovery:
        return True
    if recovery.get("kind") == "job_failure":
        return recovery.get("attempt_id") == failure.get("attempt_id") and (
            not recovery.get("stage") or recovery.get("stage") == failure.get("stage")
        )
    later = recovery.get("attempt_id")
    return not later or later == failure.get("attempt_id")


def _job_row(state: RunState) -> dict | None:
    """The archived attempt of a workflow job paused on quota or a refusal (autocode_job_failure), or None."""
    failure = state.get("job_failure") or {}
    if not job_pause_current(state) or job_stop_status(failure) not in JOB_STATUSES:
        return None
    return next(
        (
            row
            for row in reversed(state.get("stages") or [])
            if isinstance(row, dict)
            and not row.get("runner_owned")
            and row.get("stage") == failure.get("stage")
            and _attempt_id(row) == failure.get("attempt_id")
        ),
        None,
    )


def job_awaits_new_model(failure: dict, route: dict) -> bool:
    """The job has an unanswered route question whose unchanged retry would repeat the model stop."""
    return route.get("cause") in ("content_filter", "output_limit", "context_window") and not isinstance(
        failure.get("route_assignment"), dict
    )


def job_question(state: RunState) -> dict | None:
    """The saved model question, or a bound legacy stopped-job projection.

    Older acceptance-writer stops omitted the question. Reconstruct only from that
    exact archived physical attempt, its captured source and launch configuration;
    this read grants no retry authority and never changes the saved state.
    """
    failure = state.get("job_failure") or {}
    if isinstance(failure.get("route"), dict):
        return failure["route"]
    row = _job_row(state)
    timeout_role = (
        {"write_acceptance_tests": "acceptance_tester", "write_wrong_implementations": "acceptance_tester"}.get(
            str(failure.get("stage") or "")
        )
        if failure.get("kind") == "timeout"
        else None
    )
    role = timeout_role or "stuck_investigator"
    config = failure.get("configuration")
    bound = (config.get("roles") or {}).get(role) if isinstance(config, dict) else None
    launched = (row or {}).get("launch_route") or {}
    if (
        (failure.get("stage") != "investigate_stuck" and not timeout_role)
        or (timeout_role and (state.get("active_stage") is not None or state.get("active_runner_check") is not None))
        or not row
        or (timeout_role and row.get("timed_out") is not True)
        or row.get("worker_attempt")
        or not row.get("rejected")
        or _routable(state, row) != role
        or not failure.get("source_identity")
        or (row.get("job_source") or {}).get("before_identity") != failure["source_identity"]
        or row.get("job_configuration") != config
        or not isinstance(bound, dict)
        or not bound.get("model")
        or not failure.get("archive")
        or not row.get("events")
        or str(Path(row["events"]).parent) != failure["archive"]
        or any(launched.get(key) != bound.get(key) for key in ("engine", "provider", "model", "reasoning_effort"))
    ):
        return None
    return question(
        state, {"role": role, "stage": row["stage"], "model": bound["model"], "pause_status": job_stop_status(failure)}
    )


def stopped_attempt(state: RunState, *, failure_status) -> dict | None:
    """The attempt a quota or content-filter stop left for one routable role, or None.

    The one lookup for that stop. ``kind`` says which attempt it is, checked in this order:

    - ``stage``: the uncertain ``active_stage`` (``active`` True);
    - ``job``: a workflow job's attempt autocode_job_failure already set aside, with one exact
      retry bound to the run's configuration (#463). Its model is named with --answer and the
      job retry token, never with --abandon-stage or a --<role>-model flag;
    - ``abandoned``: the attempt a person set aside with --abandon-stage while nothing has run since;
    - ``preflight``: the model access probe (autocode_model_preflight) that stopped the run before the
      role's next stage launched, with nothing run since. No stage attempt exists to set aside, so its
      model is named with --answer like a stage's, and nothing is abandoned.

    ``workflow_job`` is True for a workflow job's attempt: the ``job`` kind, or an uncertain
    ``stage`` that admission bound to its launch configuration (autocode_job_failure.admit saves
    ``job_configuration``), which setting it aside turns into a job stop. ``bound_model`` is the
    role's model in the configuration that job's exact retry is bound to, else None.
    """
    active = state.get("active_stage") or {}
    job = None if active else _job_row(state)
    if active:
        record, kind = active, "stage"
    elif job is not None:
        record, kind = job, "job"
    else:
        # The probe lookup is shared with the stop sentence (autocode_preflight_stop), so the route
        # question and the stop reason read one answer.
        latest = preflight_stop.latest_attempt(state)
        probe = preflight_stop.blocking_probe(state, latest)
        if probe is not None:
            record, kind = probe, "preflight"
        elif not latest or not latest.get("abandoned"):
            return None
        else:
            record, kind = latest, "abandoned"
    events = record.get("events")
    covered = _preflight_roles(state, record) if kind == "preflight" else []
    role = (covered[0] if covered else None) if kind == "preflight" else _routable(state, record)
    if kind == "job":
        status = job_stop_status(state["job_failure"])  # classified when the job stopped
    elif kind == "preflight":
        status = record["preflight_outcome"]["status"]  # classified when the probe stopped
    else:
        try:
            status = failure_status(events) if events and Path(events).is_file() else None
        except (OSError, ValueError, TypeError):
            status = None
    if status == OUTPUT_STATUS:
        try:
            status = failure_status(events, record=record)
        except (OSError, ValueError, TypeError):
            status = None
    if not role or status not in (JOB_STATUSES if kind == "job" else STATUSES):
        return None
    bound = (
        state["job_failure"].get("configuration")
        if kind == "job"
        else record.get("job_configuration")
        if kind == "stage"
        else None
    )
    bound_route = ((bound.get("roles") if isinstance(bound, dict) else None) or {}).get(role)
    stop = {
        "role": role,
        # A probe is not the role's stage: the question names the job that was about to run.
        "stage": role if kind == "preflight" else record.get("original_stage") or record.get("stage"),
        "attempt_id": None if kind == "preflight" else _attempt_id(record),
        "events": events,
        "active": kind == "stage",
        # A probe's stop is current like an uncertain stage's: its question is asked and answered,
        # but there is no attempt to set aside (``attempt_id`` is None).
        "current": kind in ("stage", "preflight"),
        "kind": kind,
        "model": _launched_model(record),
        "pause_status": status,
        "workflow_job": kind == "job" or isinstance(bound, dict),
        "bound_model": bound_route.get("model") if isinstance(bound_route, dict) else None,
    }
    if kind == "preflight":
        stop["roles"] = covered
    return stop


def question(
    state: RunState,
    attempt: dict,
    *,
    cross_check=None,
    configured_tool: bool = False,
    current: str | None = None,
    rule=None,
) -> dict:
    """The model question for ``attempt``: named by the job on screen, answered only by a person.

    With ``cross_check`` a content-filter question also lists the configured models that would pass.
    ``current`` and ``rule`` are as for ``candidates``.
    """
    role = attempt["role"]
    job = roles.screen_name(attempt.get("stage") or role, state)
    settings = state.get("settings") or {}
    backend = role_route.provider(settings, role)
    current = current or ((settings.get("roles") or {}).get(role) or {}).get("model")
    stopped_on = attempt.get("model") or current
    asked = {
        "id": PREFIX + role,
        "question": f"{job}'s quota is exhausted; name the model to continue on",
        "why": (
            f"The {job} stopped on {stopped_on}: its provider reported the quota, usage limit or "
            "credits used up. AutoCode never switches models on its own. Name a model for the "
            f"same engine ({backend}) that does not share its producer's or "
            "checker's model family."
        ),
        "options": [],
        "proposed_default": "",
        "kind": "decision",
        "category": CATEGORY,
        "delegable": False,
        "route_role": role,
        "job": job,
        "current_model": current,
        "engine": backend,
        "cause": stop_cause(attempt.get("pause_status")) or "quota",
        "stopped_model": stopped_on,
    }
    if engine(settings, role) == "opencode":
        asked["why"] += (
            " A model on another connected tool is named TOOL:MODEL (for example kilo:openai/gpt-6-luna); "
            f"only the {job} moves there."
        )
    if attempt.get("pause_status") == AUTH_STATUS:
        asked.update(
            question=f"{job}'s provider authentication failed; name another model or repair its login",
            why=(
                f"The {job} could not authenticate on {stopped_on}. Repair that provider's credentials and retry "
                "unchanged, or explicitly name a model for the same engine. AutoCode never switches models or "
                "copies credentials on its own. The exact retry retains the failed attempt, usage and limits."
            ),
        )
        return asked
    if attempt.get("pause_status") == TIMEOUT_STATUS:
        asked.update(
            question=f"{job} exceeded its execution time limit; name another model or retry unchanged",
            why=(
                f"The {job} did not finish on {stopped_on} within its saved time limit. "
                "An unchanged retry can time out again. Enter the current model to explicitly keep it, "
                "or name another model for this job only. AutoCode never changes routes, effort or limits on its own; "
                "the archived attempt and recorded usage are retained."
            ),
        )
        lighter = lower_effort(state, role, stopped_on)
        if lighter:
            # The lever that worked live (#1902): the same model at a lighter variant it declares, offered
            # first. Still a person's answer; nothing moves until it is given.
            asked.update(
                question=(
                    f"{job} exceeded its execution time limit; retry {stopped_on} at {lighter['to']} effort, "
                    "name another model, or retry unchanged"
                ),
                lower_effort=lighter,
                candidates=[lighter["answer"]],
                recommendation=(
                    f"Recommended: the same model at a lower effort it declares, {lighter['to']} (was "
                    f"{lighter['from']}): --answer {asked['id']}={lighter['answer']} --job-retry-token - "
                    "(reads AUTOCODE_JOB_RETRY_TOKEN)."
                ),
            )
            asked["why"] += " " + asked["recommendation"]
        return asked
    if attempt.get("pause_status") == CONTEXT_STATUS:
        asked.update(
            question=f"{job}'s request no longer fit its model's context window; name a model with a larger window",
            why=(
                f"The {job} stopped on {stopped_on}: its request exceeded the model's context window, or the provider "
                "compacted (summarized) the conversation to make it fit, so the response was not produced from the "
                "whole handoff and is not accepted. An unchanged retry would send the same request. This stop "
                "keeps the selected model. Name a model with a larger context window for the same engine "
                f"({backend}) that passes the producer/checker independence rules, or set the attempt "
                "aside and give the job a smaller task (a narrower --package, or a split milestone). The attempt and "
                "its usage remain retained."
            ),
        )
        return asked
    if attempt.get("pause_status") == OUTPUT_STATUS:
        cap = attempt.get("output_token_cap")
        setting = ""
        if isinstance(cap, dict) and cap.get("tokens"):
            variable = cap.get("variable") or output_cap.VARIABLE
            setting = (
                f" The recorded output-limit setting is {cap['tokens']} tokens, reasoning included "
                f"({variable}, {output_cap.SET_BY.get(cap.get('set_by') or '') or cap.get('set_by') or variable}); "
                f"on a route that honors it, set {variable} to a larger number of tokens before resuming."
            )
        asked.update(
            question=f"{job}'s response exhausted its output limit; name another model to continue on",
            why=(
                f"The {job} stopped on {stopped_on}: reasoning and report text shared the response output limit, "
                "and no complete report was emitted. An unchanged retry can exhaust it again. "
                "AutoCode never changes the model or token cap on its own."
                + setting
                + " Name a model with more output "
                f"headroom for the same engine ({backend}) that passes the producer/checker "
                "independence rules. The incomplete attempt and its usage remain retained."
            ),
        )
        if cross_check is not None:
            passing, refused = candidates(
                state,
                role,
                stopped_on,
                cross_check=cross_check,
                configured_tool=configured_tool,
                job=job,
                current=current,
                rule=rule,
                provider_refusal=False,
            )
            asked["candidates"] = passing
            asked["recommendation"] = (
                f"Configured models that pass the launch rules for the {job}, to check for output headroom: "
                f"{', '.join(passing)}."
                if passing
                else f"No other configured model passes the launch rules for the {job} (refused: {', '.join(refused)}); "
                "name another model with more output headroom."
                if refused
                else f"No other model is configured for the {job}; name one with more output headroom."
            )
            asked["why"] += " " + asked["recommendation"]
        return asked
    if attempt.get("pause_status") != REFUSAL_STATUS:
        return asked
    asked.update(
        question=f"{job}'s model was refused by its provider's content filter; name another model to continue on",
        why=(
            f"The {job} stopped on {stopped_on}: its provider's content filter refused the response, "
            "and the same model is likely to refuse it again, so AutoCode does not replay it and never "
            f"switches models on its own. Name a model for the same engine ({backend}), "
            "preferably from another provider, that does not share its producer's or checker's "
            "model family."
        ),
    )
    if cross_check is not None:
        passing, refused = candidates(
            state,
            role,
            stopped_on,
            cross_check=cross_check,
            configured_tool=configured_tool,
            job=job,
            current=current,
            rule=rule,
        )
        asked["candidates"] = passing
        asked["recommendation"] = (
            f"Configured models that pass the launch rules for the {job}: {', '.join(passing)}."
            if passing
            else f"No other configured model passes the launch rules for the {job} (refused: {', '.join(refused)}); "
            "name one from another provider."
            if refused
            else f"No model from another provider is configured; name one for the {job}."
        )
        asked["why"] += " " + asked["recommendation"]
    return asked


def lower_effort(state: RunState, role: str, model) -> dict | None:
    """The next lower reasoning variant ``model`` declares below the level ``role`` stopped at, or None.

    The level is the one the stopped job's exact retry is bound to (else the saved route's), fitted to the
    declared variants as its launch fitted it (autocode_route_fit). Only a level the tool lists, or a probe
    passed, is offered: with neither, nothing is (an unsupported level is never proposed).
    """
    settings = state.get("settings") or {}
    if not isinstance(model, str) or not model:
        return None
    bound = ((state.get("job_failure") or {}).get("configuration") or {}).get("roles") or {}
    route = bound.get(role)
    if not isinstance(route, dict):
        route = (settings.get("roles") or {}).get(role) or {}
    levels = route_fit.declared_for(settings, model) or route_fit.certified_for(settings, model)
    levels = [level for level in levels or () if level in route_fit.SCALE]
    effort = route.get("reasoning_effort")
    if not levels or effort not in route_fit.SCALE:
        return None
    launched = route_fit.nearest(effort, levels)
    lower = [level for level in levels if route_fit.SCALE.index(level) < route_fit.SCALE.index(launched)]
    if not lower:
        return None
    return {"model": model, "from": launched, "to": lower[-1], "answer": f"{model}@{lower[-1]}"}


def split_effort(answer: str) -> tuple[str, str | None]:
    """(model, effort) from a model answer ``MODEL@LEVEL``; (answer, None) without a known level suffix."""
    model, separator, level = answer.rpartition("@")
    level = level.strip().lower()
    if not separator or not model.strip() or level not in route_fit.SCALE:
        return answer, None
    return model.strip(), level


def check_effort(state: RunState, role: str, model: str, effort: str, *, job: str | None = None) -> None:
    """Refuse a named ``effort`` that ``model`` does not declare, by the one fit rule (autocode_route_fit).

    The level is a person's, so it never moves: a listing without it refuses, naming the declared ones;
    with no listing the launch check decides, as for any person-named level.
    """
    trial = copy.deepcopy(state.get("settings") or {})
    route = (trial.get("roles") or {}).get(role)
    if not isinstance(route, dict):
        raise ValueError(f"This run has no {job or role} route to assign")
    route.update(model=model, reasoning_effort=effort)
    trial.setdefault("effort_origins", {})[role] = route_fit.USER_EXPLICIT
    try:
        route_fit.fit(trial, role)
    except route_fit.EffortUnsupported as error:
        raise ValueError(
            f"{model} does not declare reasoning variant {effort!r} for the {job or role}; it declares "
            f"{', '.join(error.declared)}. Answer with one of those: --answer {PREFIX}{role}={model}@LEVEL"
        ) from None


def _provider(model) -> str | None:
    return model.split("/", 1)[0] if isinstance(model, str) and "/" in model else None


def candidates(
    state: RunState,
    role: str,
    refused_model,
    *,
    cross_check,
    configured_tool: bool = False,
    job: str | None = None,
    current: str | None = None,
    rule=None,
    provider_refusal: bool = True,
) -> tuple[list[str], list[str]]:
    """(models that pass, models refused): the run's other configured models for ``role`` after a refusal.

    On a provider refusal the refusing provider's models are left out: the content filter is the
    provider's. An output-limit stop passes ``provider_refusal=False`` — the cap is the model's, so
    same-account models are candidates too. ``current`` is as for ``validate``, and ``rule`` one more
    check the answer must pass (raising ValueError), so the list never names a model the answer path
    refuses (#288/#301).
    """
    settings = state.get("settings") or {}
    role_engine = engine(settings, role)
    configured = dict.fromkeys(
        config["model"]
        for name, config in sorted((settings.get("roles") or {}).items())
        if isinstance(config, dict) and isinstance(config.get("model"), str) and engine(settings, name) == role_engine
    )
    passing, refused = [], []
    for model in configured:
        if model == refused_model or (
            provider_refusal and _provider(model) and _provider(model) == _provider(refused_model)
        ):
            continue
        try:
            validate(
                state, role, model, configured_tool=configured_tool, cross_check=cross_check, job=job, current=current
            )
            if rule is not None:
                rule(model)
        except ValueError:
            refused.append(model)
        else:
            passing.append(model)
    return passing, refused


def advice(asked: dict, attempt_id: str | None, *, kind: str = "stage", answerable: bool = True) -> str:
    """The commands the CLI accepts at this stop. Never names one it refuses (#288/#301).

    At a workflow job's stop (``kind`` "job") the attempt is already set aside and the job takes
    one exact retry, so neither --abandon-stage nor a --<role>-model flag is accepted there: the
    answer carries the job retry token and issues a new one for the retry. A route without a
    flag (JOB_ROLES) is named only by an answer.

    ``answerable`` is False when the current request does not ask this model question
    (``answers_route``): --answer is refused there, so only setting the attempt aside is named.
    """
    role = asked["route_role"]
    if kind == "job":
        text = (
            f"To continue on another model, answer --answer {asked['id']}=MODEL --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN), "
            "then retry the job with the new token: --resume-paused --retry-failed-stage "
            "--job-retry-token NEW_TOKEN"
        )
        if asked.get("cause", "quota") == "quota":
            text += (
                "; or, once the quota resets, retry it unchanged with --resume-paused --retry-failed-stage "
                "--job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)"
            )
        if asked.get("cause") == "timeout":
            text += "; or retry unchanged with --resume-paused --retry-failed-stage --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)"
        if asked.get("cause") == "authentication":
            text += (
                "; or, after repairing provider authentication, retry it unchanged with --resume-paused "
                "--retry-failed-stage --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)"
            )
        return text + "." + (" " + asked["recommendation"] if asked.get("recommendation") else "")
    steps = (
        [
            f"answer --answer {asked['id']}=MODEL --resolver-token - (reads AUTOCODE_RESOLVER_TOKEN), then --resume-paused"
        ]
        if answerable
        else []
    )
    if attempt_id and role in ROLES:
        steps.append(
            ("" if answerable else "set the attempt aside with ")
            + f"--abandon-stage {attempt_id}, then --resume-paused {flag(role)} MODEL"
        )
    return (
        "To continue on another model, "
        + "; or ".join(steps)
        + "."
        + (" " + asked["recommendation"] if asked.get("recommendation") else "")
    )


def option(asked: dict) -> str:
    return f"Name the model the {asked['job']} continues on with --answer {asked['id']}=MODEL"


def asked_route(questions, question_id: str) -> dict | None:
    """The published model question ``question_id``, or None when the request asks no such thing."""
    return next(
        (
            q
            for q in questions or ()
            if isinstance(q, dict)
            and q.get("id") == question_id
            and q.get("category") == CATEGORY
            and q.get("route_role") in ROUTABLE
            and question_id == PREFIX + q["route_role"]
        ),
        None,
    )


def answers_route(questions, origin: dict | None, role: str) -> bool:
    """Whether the current request takes ``--answer route-<role>=MODEL``: parse_answer's own rule."""
    return (origin or {}).get("pause_status") in STATUSES and asked_route(questions, PREFIX + role) is not None


def cross_model_question(state: RunState) -> dict | None:
    """The model question for the verifier whose route breaks independence, or None.

    ``PAUSED_CROSS_MODEL`` is not a provider stop and has no attempt: the question
    is derived from the saved routes, so it needs no issued token. ``candidates``
    lists configured models for the same engine that would pass the launch and
    cross-model rules; the person may still name another.
    """
    rows = verifier_independence.clashes(state.get("settings") or {})
    if not rows:
        return None
    row = rows[0]
    role = row["verifier"]
    settings = state.get("settings") or {}
    backend = role_route.provider(settings, role)
    current = ((settings.get("roles") or {}).get(role) or {}).get("model")
    job = roles.screen_name(role, state)
    asked = {
        "id": PREFIX + role,
        "question": f"{job} would grade its own work ({row['label']}: {row['problem']}); name the {job}'s model",
        "why": (
            f"The {row['label']} route shares a model family ({row['problem']}). "
            f"A verifier never runs the model that produced the work it judges. "
            f"Name a model for the same engine ({backend}) for the {job} "
            f"that does not share {row['producer_model']}'s family. "
            "AutoCode never switches models on its own."
        ),
        "options": [],
        "proposed_default": "",
        "kind": "decision",
        "category": CATEGORY,
        "delegable": False,
        "route_role": role,
        "job": job,
        "current_model": current,
        "engine": backend,
        "cause": CROSS_CAUSE,
        "stopped_model": current,
    }
    passing, refused = candidates(
        state,
        role,
        current,
        cross_check=cross_model_check(role),
        job=job,
        current=current,
    )
    # candidates() skips the current model as ``refused_model``; for this stop the
    # refusal is the family clash, so the same exclusion is what we want.
    asked["candidates"] = passing
    asked["recommendation"] = (
        f"Configured models that pass the launch rules for the {job}: {', '.join(passing)}."
        if passing
        else f"No other configured model passes the launch rules for the {job}"
        + (f" (refused: {', '.join(refused)})" if refused else "")
        + "; name one that does not share the producer's family."
    )
    asked["why"] += " " + asked["recommendation"]
    return asked


def parse_answer(answers, questions, origin: dict) -> tuple[dict, str]:
    """(question, model) from ``--answer route-<role>=MODEL`` at a model stop; ValueError otherwise."""
    if (origin or {}).get("pause_status") not in MODEL_STOPS:
        raise ValueError(
            "Only a quota, content-filter, output-limit, context-window, failed-job authentication, stopped-job timeout or cross-model stop is answered with a model; "
            "use --resolver-response for this request"
        )
    if len(answers) != 1:
        raise ValueError("Answer the model question on its own: --answer route-ROLE=MODEL")
    question_id, separator, model = answers[0].partition("=")
    asked = asked_route(questions, question_id)
    if not separator or asked is None:
        raise ValueError(f"{question_id} is not the model question of the current request")
    model = model.strip()
    if not model:
        raise ValueError("Name the model to continue on: --answer route-ROLE=MODEL")
    return asked, model


def validate(
    state: RunState,
    role: str,
    model: str,
    *,
    configured_tool: bool,
    cross_check,
    job: str | None = None,
    current: str | None = None,
    allow_unchanged: bool = False,
) -> None:
    """Refuse a model a launch would refuse: wrong format for the engine, unchanged, or a cross-model clash.

    ``job`` names the role as the question does (``Tester``), never by its code name. ``current`` is the
    model the stopped attempt ran on when the role's saved route has moved since (a parallel Builder whose
    sibling's answer already moved it, #465); unchanged means unchanged from that model.
    Only a retained, fully stopped timeout job permits ``allow_unchanged``: its
    token-bound answer explicitly confirms the existing model without launching it.
    """
    settings = state.get("settings") or {}
    route = (settings.get("roles") or {}).get(role)
    job = job or roles.screen_name(role, state)
    if not isinstance(route, dict):
        raise ValueError(f"This run has no {job} route to assign")
    problem = model_problem(
        role,
        model,
        role_engine=engine(settings, role),
        configured_tool=role_transport.configured(settings, role, configured_tool),
        label=job,
    )
    if not problem and (not isinstance(model, str) or not model.strip() or any(c.isspace() for c in model)):
        problem = f"{job} needs a model name without spaces"
    if problem:
        raise ValueError(problem)
    if not allow_unchanged and (current or route.get("model")) == model:
        raise ValueError(f"The {job} already uses {model}; name a different model")
    clash = _clashes(settings, role, model, cross_check)
    if clash:
        raise ValueError(clash)


def cross_model_check(role: str):
    """``cross_check`` for a cross-model answer: raise like the dispatch guard when ``role`` still clashes.

    Only the pairs ``role`` is in count. Another pair that also breaks independence is
    asked about next: the dispatch guard pauses on it again before any launch, so an
    answer that fixes this pair is never refused for a clash it cannot fix.
    """

    def check(trial: dict) -> None:
        problems = [
            f"{row['label']}: {row['problem']}"
            for row in verifier_independence.clashes(trial.get("settings") or {})
            if role in (row["producer"], row["verifier"])
        ]
        if problems:
            error = RuntimeError("; ".join(problems))
            error.status = CROSS_MODEL_STATUS  # type: ignore[attr-defined]
            raise error

    return check


def _clashes(settings: dict, role: str, model: str, cross_check) -> str | None:
    """The cross-model refusal a launch would raise with ``model`` on ``role``, or None."""
    if cross_check is None:
        return None
    trial = {"settings": copy.deepcopy(settings)}
    trial["settings"]["roles"][role]["model"] = model
    try:
        cross_check(trial)
    except Exception as error:  # the rule raises Paused(PAUSED_CROSS_MODEL); a refused answer is input
        if getattr(error, "status", None) != "PAUSED_CROSS_MODEL":
            raise
        return str(error)
    return None


ARCHITECT_MAX_EFFORT = "medium"
INHERITED_ROLES = ("acceptance_tester", "architect", "resolver")
_JOB_STAGE_ROLES: dict[str, tuple[str, ...]] = {
    "acceptance_tester": ("write_acceptance_tests", "write_wrong_implementations"),
    "architect": ("check_design",),
    "resolver": ("resolve", "diagnose"),
}


def derived_parent(settings: dict, child_role: str) -> str | None:
    """The configured parent role that ``child_role`` inherits from, or None."""
    roles_map = (settings or {}).get("roles") or {}
    for parent in role_transport.DERIVED_ROLES.get(child_role, ()):
        if isinstance(roles_map.get(parent), dict):
            return parent
    return None


def derived_locked_by_job(state: RunState, child_role: str) -> bool:
    """True when ``child_role`` has a live attempt or a current failed-job retry binding."""
    stages = _JOB_STAGE_ROLES.get(child_role, ())
    if (state.get("active_stage") or {}).get("stage") in stages:
        return True
    failure = state.get("job_failure") or {}
    if failure.get("stage") not in stages:
        return False
    authorization = state.get("job_retry_authorization") or {}
    authorized = (
        authorization.get("consumed") is False
        and authorization.get("stage") == failure.get("stage")
        and authorization.get("token") == failure.get("job_retry_token")
    )
    return job_pause_current(state) or authorized


def derived_overridden(state: RunState, child_role: str) -> bool:
    """True when ``child_role`` has its own explicit route choice or recorded route assignment."""
    settings = state.get("settings") or {}
    if (settings.get("route_origins") or {}).get(child_role) == route_fit.USER_EXPLICIT:
        return True
    return any(row.get("role") == child_role for row in assignments(state))


def inherited_route(settings: dict, child_role: str, parent_role: str | None = None) -> dict | None:
    """The route ``child_role`` inherits from its parent role, capped and fitted."""
    roles_map = (settings or {}).get("roles") or {}
    parent = parent_role or derived_parent(settings, child_role)
    parent_route = roles_map.get(parent) if parent else None
    if not isinstance(parent_route, dict):
        return None
    target = copy.deepcopy(parent_route)
    if child_role == "architect" and (
        "reasoning_effort" not in target
        or target.get("reasoning_effort")
        not in (None, *route_fit.SCALE[: route_fit.SCALE.index(ARCHITECT_MAX_EFFORT) + 1])
    ):
        target["reasoning_effort"] = ARCHITECT_MAX_EFFORT
    trial = copy.deepcopy(settings or {})
    trial.setdefault("roles", {})[child_role] = target
    fitted = route_fit.fit(trial, child_role, rerouted=True)
    if fitted.reason == "fitted":
        target["reasoning_effort"] = fitted.effort
    return target


def sync_derived_role(state: RunState, child_role: str, *, parent_role: str | None = None) -> dict | None:
    """Synchronize an already-materialized inherited role with its parent; return provenance if changed."""
    settings = state.get("settings") or {}
    roles_map = settings.get("roles") or {}
    if child_role not in INHERITED_ROLES or not isinstance(roles_map.get(child_role), dict):
        return None
    parent = parent_role or derived_parent(settings, child_role)
    if not parent or derived_overridden(state, child_role) or derived_locked_by_job(state, child_role):
        return None
    target_route = inherited_route(settings, child_role, parent)
    if target_route is None:
        return None
    before_route = copy.deepcopy(roles_map[child_role])
    # Compare against the child with its own climbs undone: a child still on the rung its parent
    # gives it has not been out-paced, so its climb stands and re-inheriting would relaunch the
    # rung that was just rejected. Only a parent that actually moved re-derives the child.
    unclimbed_route = escalation.unclimbed(state, settings, child_role)["roles"][child_role]
    identities = settings.get("transport_identities")
    target_key = role_transport.PREFIX + child_role
    before_identity = copy.deepcopy(identities.get(target_key)) if isinstance(identities, dict) else None
    roles_map[child_role] = copy.deepcopy(target_route)
    role_transport.inherit(settings, child_role, parent)
    after_identity = copy.deepcopy(identities.get(target_key)) if isinstance(identities, dict) else None
    if unclimbed_route == target_route and after_identity == before_identity:
        roles_map[child_role] = before_route
        return None
    state.setdefault("sessions", {}).pop(child_role, None)
    change: dict = {
        "parent": parent,
        "from": before_route,
        "to": copy.deepcopy(roles_map[child_role]),
    }
    if after_identity != before_identity:
        change["transport_identity"] = {"from": before_identity, "to": after_identity}
    return change


def sync_inherited_routes(state: RunState, parent_role: str) -> dict[str, dict]:
    """Synchronize all materialized derived roles that inherit from ``parent_role``."""
    settings = state.get("settings") or {}
    synced: dict[str, dict] = {}
    for child_role in INHERITED_ROLES:
        if derived_parent(settings, child_role) != parent_role:
            continue
        change = sync_derived_role(state, child_role, parent_role=parent_role)
        if change is not None:
            synced[child_role] = change
    return synced


def has_stale_inherited_route(state: RunState, parent_role: str) -> bool:
    """True when any materialized inherited child of ``parent_role`` would change on sync."""
    return bool(sync_inherited_routes(copy.deepcopy(state), parent_role))


def _carry(state: RunState, role: str, stopped: str | None, model: str) -> None:
    """Keep a named model past the milestone boundary.

    The Builder retry lane restores its saved routes when the next milestone starts
    (autocode_builder_policy.lane); a saved route still on the model that ran out
    would silently switch the role back to it.
    """
    lane = (state.get("builder_retries") or {}).get(state.get("builder_retry_key")) or {}
    saved = lane.get("initial_route") if role == "builder" else (lane.get("checker_routes") or {}).get(role)
    if isinstance(saved, dict) and stopped and saved.get("model") == stopped:
        saved["model"] = model


def assign(
    state: RunState,
    role: str,
    model: str,
    *,
    at: str,
    via: str,
    attempt: dict | None = None,
    request_id: str | None = None,
    current: str | None = None,
    actor: str = "user_cli",
    effort: str | None = None,
    tool: dict | None = None,
    requested_effort=_UNRECORDED_EFFORT,
) -> dict:
    """Set the role's model, drop its session and append the route_assignment record; return the record.

    ``tool`` (``{"provider", "identity"}``) moves the role to another connected tool as well, at a quota
    stop or by the person's ``--stage-model STAGE TOOL:MODEL EFFORT`` between stages (#4445), through
    ``role_transport.rebind``; the record's ``tool`` says from which to which.

    The record's ``from`` is ``current`` (as for ``validate``) when given, else the role's saved route.
    ``effort`` is a level the person named with the model (``MODEL@LEVEL``, checked by ``check_effort``):
    saved as theirs and recorded as the assignment's ``effort``.
    """
    settings = state["settings"]
    previous_settings = copy.deepcopy(settings)
    route = settings["roles"][role]
    record = {
        "kind": KIND,
        "actor": actor,
        "at": at,
        "via": via,
        "role": role,
        "job": roles.screen_name((attempt or {}).get("stage") or role, state),
        "from": current or route.get("model"),
        "to": model,
        "engine": engine(settings, role),
        "stage": (attempt or {}).get("stage"),
        "attempt_id": (attempt or {}).get("attempt_id"),
        "pause_status": (attempt or {}).get("pause_status") or QUOTA_STATUS,
        "events": (attempt or {}).get("events"),
    }
    if requested_effort is not _UNRECORDED_EFFORT:
        record["requested_effort"] = requested_effort
    if request_id:
        record["request_id"] = request_id
    previous = route.get("model")
    _carry(state, role, previous, model)
    route["model"] = model
    if tool is not None:
        record["tool"] = {
            "from": route.get("provider") or settings.get("provider") or "opencode",
            "to": tool["provider"],
        }
        binding = _transport_binding(settings, role)
        present = [key for key in ("engine", "provider") if key in route]
        role_transport.rebind(settings, role, tool["provider"], tool["identity"])
        record["transport"] = {"from": binding, "to": _transport_binding(settings, role), "from_present": present}
    # The role keeps its effort; the named model may not declare it (#2006). One fit rule (#2057):
    # a runner-chosen effort moves to the nearest declared variant and is recorded; a level named
    # with this answer that the model does not declare refuses with its flag. A saved level the
    # person chose for the previous model moves like a runner-chosen one: the answer names a model
    # AutoCode offered, never refused for a level AutoCode can settle (#3120).
    if effort is not None:
        record["effort"] = {"from": route.get("reasoning_effort"), "to": effort, "named": True}
        route["reasoning_effort"] = effort
        settings.setdefault("effort_origins", {})[role] = route_fit.USER_EXPLICIT
        (settings.get("effort_fits") or {}).pop(role, None)
        if settings.get("effort_fits") == {}:
            settings.pop("effort_fits")
    rerouted = effort is None and previous != model
    persons = rerouted and route_fit.person_named(settings, role)
    fitted = route_fit.fit(settings, role, rerouted=rerouted)
    if effort is None and fitted.reason == "fitted":
        route["reasoning_effort"] = fitted.effort
        moved = {"from": fitted.from_effort, "to": fitted.effort}
        if persons:
            moved["reason"] = (
                f"your {fitted.from_effort} was saved for {previous}; {model} does not offer it, "
                f"so AutoCode chose {fitted.effort}, the nearest level it offers"
            )
        record["effort"] = moved
        route_fit.record(settings, role, fitted, cause=route_fit.ROUTE_ANSWER)
    if role == "stuck_investigator":
        record["investigator_settings_present"] = "stuck_investigation" in settings
        investigation = settings.setdefault("stuck_investigation", {})
        record["investigator_pin_before"] = copy.deepcopy(investigation.get("route"))
        investigation["route"] = copy.deepcopy(route)
        record["investigator_pin_after"] = copy.deepcopy(route)
        # The pin keeps its tool's binding, which exists in transport_identities only while it runs.
        record["investigator_transport_before"] = copy.deepcopy(investigation.get("transport"))
        bound = (settings.get("transport_identities") or {}).get(role_transport.PREFIX + role)
        if route.get("provider") and bound:
            investigation["transport"] = copy.deepcopy(bound)
        else:
            investigation.pop("transport", None)
    settings_change = _flag_provenance(previous_settings, settings, role)
    if settings_change:
        record["settings_change"] = settings_change
    inherited = sync_inherited_routes(state, role)
    if inherited:
        record["inherited_routes"] = inherited
    state.setdefault("sessions", {}).pop(role, None)
    state.setdefault("user_events", []).append(record)
    return copy.deepcopy(record)


def changed_role(state: RunState, previous: dict, selected: dict, *, failure_status):
    """The role whose model these resume flags change while it is stopped on quota or a refusal, or None.

    ``record_resume_change`` records such a change as the role's route assignment; a workflow job's
    model is named by its answer instead, so it is never one of these."""
    changed = _changed_role(state, previous, selected, failure_status)
    return changed[0]["role"] if changed and not changed[0].get("workflow_job") else None


def _changed_role(state: RunState, previous: dict, selected: dict, failure_status):
    """(attempt, model before, model after) when the flags change the stopped role's model."""
    attempt = stopped_attempt({**state, "settings": previous}, failure_status=failure_status)
    if not attempt:
        return None
    role = attempt["role"]
    before = ((previous.get("roles") or {}).get(role) or {}).get("model")
    after = ((selected.get("roles") or {}).get(role) or {}).get("model")
    if role == "stuck_investigator":
        after = ((selected.get("stuck_investigation") or {}).get("route") or {}).get("model") or after
    return (attempt, before, after) if after and before != after else None


def resume_refusal(
    state: RunState,
    previous: dict,
    selected: dict,
    *,
    failure_status,
    abandoning: str | None,
    questions=None,
    origin: dict | None = None,
) -> str | None:
    """Why a --<role>-model change cannot be saved now, or None.

    While the stopped attempt is still uncertain the model is named with --answer, or
    the attempt is set aside first (--abandon-stage, in the same or an earlier invocation).
    Saving the flag alone would change the route under an unresolved attempt and leave the
    question asking for the model just named. For a workflow job's attempt the flag is never saved,
    whether the job already stopped or is still uncertain (set aside in this invocation or later):
    the job's exact retry is bound to the configuration it ran under, so the flag would make that
    retry stale and record nothing; the job's answer names the model and issues a new retry token
    (#463). Only a flag that puts back the bound model is saved: it restores that configuration.

    ``questions`` and ``origin`` are the current published request's. The saved events can
    classify as a quota or refusal stop while that request was published as another stop (a
    session-ID mismatch, or a run paused before a finish-only refusal was typed, #464); it asks
    no model question and refuses --answer, so only --abandon-stage is offered then.
    """
    changed = _changed_role(state, previous, selected, failure_status)
    if not changed:
        return None
    attempt, role, after = changed[0], changed[0]["role"], changed[2]
    job = roles.screen_name(attempt.get("stage") or role, state)
    asked = {
        "id": PREFIX + role,
        "route_role": role,
        "cause": "output_limit"
        if attempt.get("pause_status") == OUTPUT_STATUS
        else "context_window"
        if attempt.get("pause_status") == CONTEXT_STATUS
        else "content_filter"
        if attempt.get("pause_status") == REFUSAL_STATUS
        else "quota",
    }
    stopped = _STOPPED.get(attempt.get("pause_status"), _STOPPED[QUOTA_STATUS])
    unsaved = flag(role) if role in ROLES else "the model change"
    if attempt.get("workflow_job"):
        if after == attempt.get("bound_model"):
            return None  # puts back the model the job's exact retry is bound to
        if attempt["kind"] == "job":
            return (
                f"The {job} attempt that {stopped} was set aside for one exact retry bound to its "
                f"configuration; {unsaved} is not saved. " + advice(asked, attempt["attempt_id"], kind="job")
            )
        return (
            f"The {job} attempt that {stopped} is a workflow job: setting it aside keeps one exact retry "
            f"bound to the configuration it ran under, so {unsaved} is not saved. Set it aside first with "
            f"--abandon-stage {attempt['attempt_id']} alone. " + advice(asked, attempt["attempt_id"], kind="job")
        )
    if not attempt["active"] or (abandoning and abandoning == attempt["attempt_id"]):
        return None
    answerable = answers_route(questions, origin, role)
    if not answerable and not (attempt["attempt_id"] and role in ROLES):
        return None  # no command this request accepts names the model first
    return f"The {job} attempt that {stopped} is still uncertain; {unsaved} is not saved. " + advice(
        asked, attempt["attempt_id"], answerable=answerable
    )


def record_resume_change(
    state: RunState,
    previous: dict,
    selected: dict,
    *,
    failure_status,
    at: str,
    cross_check=None,
    configured_tool: bool = False,
) -> list[dict]:
    """Record a --<role>-model change saved while that role is stopped on quota or a refusal (resume path).

    A model a launch refuses (wrong format, a cross-model clash) is not recorded: it never runs.
    """
    changed = _changed_role(state, previous, selected, failure_status)
    if not changed or changed[0].get("workflow_job"):  # a job's model is named by its answer (resume_refusal)
        return []
    attempt, before, after = changed
    role = attempt["role"]
    if model_problem(
        role,
        after,
        role_engine=engine(selected, role),
        configured_tool=role_transport.configured(selected, role, configured_tool),
    ):
        return []
    if cross_check is not None and _clashes(selected, role, after, cross_check):
        return []
    # A refused earlier flag (never recorded, never run) is not where the role came from.
    stopped = attempt.get("model") or before
    before = (
        before
        if any(event.get("role") == role and event.get("to") == before for event in assignments(state))
        else stopped
    )
    if before == after:
        return []
    _carry(state, role, before, after)
    record = {
        "kind": KIND,
        "actor": "user_cli",
        "at": at,
        "via": "resume_flag",
        "role": role,
        "job": roles.screen_name(attempt.get("stage") or role, state),
        "from": before,
        "to": after,
        "engine": engine(selected, role),
        "stage": attempt.get("stage"),
        "attempt_id": attempt.get("attempt_id"),
        "pause_status": attempt.get("pause_status", QUOTA_STATUS),
        "events": attempt.get("events"),
    }
    provenance = _flag_provenance(previous, selected, role)
    if provenance:
        record["settings_change"] = provenance
    state.setdefault("user_events", []).append(record)
    return [copy.deepcopy(record)]


# What a --<role>-model or --stage-model change saves beside the model: the effort,
# that the route and its effort are now the person's own choice, and any cleared effort_fits (#3159).
_FLAG_ORIGINS = ("route_origins", "effort_origins", "effort_fits")


def _flag_provenance(previous: dict, selected: dict, role: str) -> dict:
    """What else the resume flags changed on ``role`` beside its model, so ``unassigned`` can undo it."""
    change = {}
    previous_route = (previous.get("roles") or {}).get(role) or {}
    before = previous_route.get("reasoning_effort")
    after = ((selected.get("roles") or {}).get(role) or {}).get("reasoning_effort")
    if before != after:
        effort_change: dict = {"from": before, "to": after}
        if before is None and "reasoning_effort" in previous_route:
            effort_change["present"] = True
        change["reasoning_effort"] = effort_change
    for section in _FLAG_ORIGINS:
        old, new = previous.get(section) or {}, selected.get(section) or {}
        if old.get(role) != new.get(role):
            change[section] = {
                "from": copy.deepcopy(old.get(role)),
                "to": copy.deepcopy(new.get(role)),
                "present": role in old,
                "section_present": section in previous,
            }
    return change


def _undo_flag_provenance(settings: dict, route: dict, event: dict) -> None:
    """Undo what ``_flag_provenance`` recorded for ``event``, where it is still as the flags left it."""
    change = event.get("settings_change") or {}
    role = event.get("role")
    effort = change.get("reasoning_effort")
    if effort and route.get("reasoning_effort") == effort["to"]:
        if effort["from"] is None and not effort.get("present"):
            route.pop("reasoning_effort", None)
        else:
            route["reasoning_effort"] = effort["from"]
    for section in _FLAG_ORIGINS:
        origin = change.get(section)
        if not origin:
            continue
        values = settings.get(section)
        current = values.get(role) if isinstance(values, dict) else None
        if (values is not None and not isinstance(values, dict)) or current != origin["to"]:
            continue
        if origin["present"]:
            settings.setdefault(section, {})[role] = copy.deepcopy(origin["from"])
        elif isinstance(values, dict):
            values.pop(role, None)
        if isinstance(settings.get(section), dict) and not settings[section] and not origin["section_present"]:
            settings.pop(section, None)


def routes(state: RunState) -> dict:
    """{role: route record} for every configured role: the routes the next launch uses.

    The record is autocode_role_route's. ``model``, ``engine``, ``job``, ``reasoning_effort``
    and ``provider`` keep the meaning the status view gave them, and it adds the account the
    model bills and why the route is what it is (#1426). Not evidence a stage ran.
    """
    return role_route.records(state, assignments(state))


def provider(state: RunState) -> str | None:
    """The provider facade the run's OpenCode-engine roles launch through (#717); None when no role uses one."""
    if not any(route["engine"] == "opencode" for route in routes(state).values()):
        return None
    return (state.get("settings") or {}).get("provider") or "opencode"


def unassigned(state: RunState, settings: dict) -> dict:
    """``settings`` with every recorded route assignment undone, newest first.

    A model a person named at a quota stop is not new evidence or a new cause, so a binding
    taken before it (a recovery packet) still holds after it. Only a route still on the
    assigned model is undone; any other model change stays visible to the binding.
    """
    settings = copy.deepcopy(settings)
    for event in reversed(assignments(state)):
        for child_role, child_change in (event.get("inherited_routes") or {}).items():
            child_route = (settings.get("roles") or {}).get(child_role)
            if isinstance(child_route, dict) and child_route == child_change.get("to"):
                settings["roles"][child_role] = copy.deepcopy(child_change["from"])
            if "transport_identity" in child_change and isinstance(settings.get("transport_identities"), dict):
                identities = settings["transport_identities"]
                target_key = role_transport.PREFIX + child_role
                if identities.get(target_key) == child_change["transport_identity"].get("to"):
                    before_id = child_change["transport_identity"].get("from")
                    if before_id is None:
                        identities.pop(target_key, None)
                    else:
                        identities[target_key] = copy.deepcopy(before_id)
        route = (settings.get("roles") or {}).get(event.get("role"))
        if isinstance(route, dict) and event.get("from") and route.get("model") == event.get("to"):
            route["model"] = event["from"]
            _undo_transport(settings, event["role"], event.get("transport"))
            # A --<role>-model flag also saved its effort and origins; they are the same assignment (#3159).
            _undo_flag_provenance(settings, route, event)
            runner_effort = event.get("runner_effort_before")
            if isinstance(runner_effort, dict) and route.get("reasoning_effort") == runner_effort.get("to"):
                if runner_effort.get("present"):
                    route["reasoning_effort"] = runner_effort.get("from")
                else:
                    route.pop("reasoning_effort", None)
            elif (
                isinstance(effort := event.get("effort"), dict)
                and not effort.get("named")
                and route.get("reasoning_effort") == effort.get("to")
            ):
                if effort.get("from") is None:
                    route.pop("reasoning_effort", None)
                else:
                    route["reasoning_effort"] = effort["from"]
            sel_before = event.get("route_selection_before")
            sel_routes = (settings.get("route_selection") or {}).get("routes")
            if (
                isinstance(sel_before, dict)
                and isinstance(sel_routes, dict)
                and sel_routes.get(event.get("role")) == sel_before.get("to")
            ):
                if sel_before.get("present"):
                    sel_routes[event["role"]] = copy.deepcopy(sel_before.get("from"))
                else:
                    sel_routes.pop(event["role"], None)
        if event.get("role") == "stuck_investigator" and "investigator_pin_after" in event:
            investigation = settings.get("stuck_investigation") or {}
            if investigation.get("route") == event["investigator_pin_after"]:
                if event.get("investigator_pin_before") is None:
                    investigation.pop("route", None)
                else:
                    investigation["route"] = copy.deepcopy(event["investigator_pin_before"])
                if event.get("investigator_transport_before") is None:
                    investigation.pop("transport", None)
                else:
                    investigation["transport"] = copy.deepcopy(event["investigator_transport_before"])
                if event.get("investigator_settings_present") is False and not investigation:
                    settings.pop("stuck_investigation", None)
    return settings


def _transport_binding(settings: dict, role: str) -> dict:
    """The role's saved tool binding: its route's engine and provider and its tool identity."""
    route = (settings.get("roles") or {}).get(role) or {}
    identity = (settings.get("transport_identities") or {}).get(role_transport.PREFIX + role)
    return {
        "engine": route.get("engine"),
        "provider": route.get("provider"),
        "identity": copy.deepcopy(identity),
    }


def _undo_transport(settings: dict, role: str, change) -> None:
    """Put back the tool binding an assignment moved, while the role is still where it moved it."""
    if not isinstance(change, dict) or _transport_binding(settings, role) != change.get("to"):
        return
    before = change.get("from") or {}
    present = change.get("from_present")
    roles_map = settings.get("roles") or {}
    route = roles_map[role]
    for key in ("engine", "provider"):
        if before.get(key) is not None:
            route[key] = before[key]
        elif (isinstance(present, list) and key in present) or (
            present is None
            and any(
                other != role and isinstance(row, dict) and key in row and row[key] is None
                for other, row in roles_map.items()
            )
        ):
            route[key] = None
        else:
            route.pop(key, None)
    identities = settings.setdefault("transport_identities", {})
    if before.get("identity") is None:
        identities.pop(role_transport.PREFIX + role, None)
    else:
        identities[role_transport.PREFIX + role] = copy.deepcopy(before["identity"])
    if not identities:
        settings.pop("transport_identities")


def unassigned_candidates(state: RunState, settings: dict, events: list | None = None) -> list[dict]:
    """Candidate pre-route-assignment ``settings`` dicts, including pre-fix ``effort_fits`` entries."""
    route_events = [
        copy.deepcopy(event)
        for event in (events if events is not None else (state.get("user_events") or []))
        if isinstance(event, dict) and event.get("kind") == KIND and event.get("actor") == "user_cli"
    ]
    if not route_events:
        return []
    base = unassigned({"user_events": route_events}, settings)
    candidates = [base]
    missing_fit = [
        event for event in reversed(route_events) if "effort_fits" not in (event.get("settings_change") or {})
    ]
    if missing_fit:
        trial = copy.deepcopy(base)
        for event in missing_fit:
            role = event.get("role")
            if not isinstance(role, str) or role not in (trial.get("roles") or {}):
                continue
            stage_name = event.get("stage") or next(
                (
                    row.get("stage")
                    for row in reversed(state.get("stages") or [])
                    if isinstance(row, dict) and (row.get("route_role") or row.get("role")) == role
                ),
                role,
            )
            with_fit = route_fit.fit(trial, role)
            route_fit.record_unverified(trial, role, with_fit, stage=stage_name)
        if trial != base:
            candidates.append(trial)
    return candidates


def assignments(state: RunState) -> list[dict]:
    """Every recorded route assignment, oldest first."""
    return [
        copy.deepcopy(event)
        for event in state.get("user_events") or []
        if isinstance(event, dict) and event.get("kind") == KIND
    ]
