"""A stage that spent its whole output limit on reasoning runs again one level lower, without asking.

In a live run (2026-11-11) Requirements on MiMo 2.6 Pro at the saved level ``medium`` reasoned for
64,003 tokens in one request, wrote no visible output, and stopped at the 64k output limit
(PAUSED_OUTPUT_CAP). The run then asked the person to name another model: a question about
AutoCode's own machinery, and the model they had chosen was not at fault, its level was.

So, before that pause stands, ``recover`` checks the stopped attempt. When it is the original
stage (not a format repair, which has its own bound, #2836), it exited cleanly, it changed no
source, almost all of its output was reasoning, the level it ran at came from the stage choices
or the runner (a level typed as a flag stays exact), and the model offers a lower level, the
runner sets the attempt aside through the existing abandonment boundary and runs the stage again
on the same model at the highest level it offers below that one. The decision is recorded in
``reasoning_exhaustion_recoveries`` and, at the next launch, as the stage's ``effort_choice``
(``decide``, via autocode_review_effort.launch). It keeps applying to that stage on that model
for the rest of the run. Each (stage, model, level) is lowered once, so the scale bounds it.
A stage that exhausts its limit at the model's lowest level (or at a level already lowered from) is
set aside for the Investigator (``_investigate``, #3349), which may run it once more with guidance;
once it has looked at that stop, the pause and its model question stand as before.

The model is never changed here; that stays the person's (autocode_quota_route). Imports only
lower-level modules; the runtime is passed in, keeping this below the controller.

Whether the model offers a lower level is normally answered by the listing a launch records. A
run on a default route records none (``_list_review_ceilings`` reads only stage-choice routes,
#3316), so at the stop ``recover`` reads the tool's own listing for the stopped model once,
records it beside any other, and proceeds; a listing that still will not read leaves the pause
standing exactly as before.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_output_cap as output_cap
    from . import autocode_quota_route as quota_route
    from . import autocode_route_fit as route_fit
    from . import autocode_run_status as run_status
    from . import autocode_source_scope as source_scope
    from . import autocode_stuck_job as stuck_job
    from . import autocode_support as support
except ImportError:
    import autocode_output_cap as output_cap
    import autocode_quota_route as quota_route
    import autocode_route_fit as route_fit
    import autocode_run_status as run_status
    import autocode_source_scope as source_scope
    import autocode_stuck_job as stuck_job
    import autocode_support as support

KEY: Final = "reasoning_exhaustion_recoveries"
REASON = "output_cap_reasoning"
# The share of the attempt's output that was reasoning for the stop to count as reasoning-bound.
# A report that ran long is a different stop: a lower level would not shorten it.
REASONING_SHARE = 0.95


def lowered(state: RunState, stage, model) -> dict | None:
    """The latest recorded lowering for ``stage`` on ``model``, or None."""
    rows = [
        row
        for row in state.get(KEY) or []
        if isinstance(row, dict) and row.get("stage") == stage and row.get("model") == model
    ]
    return rows[-1] if rows else None


def decide(state: RunState, stage, configured, *, model=None) -> dict | None:
    """The level a launch of ``stage`` runs at after a reasoning-bound output stop, or None when none applies."""
    row = lowered(state, stage, model)
    if not row or configured not in route_fit.SCALE or row.get("to") not in route_fit.SCALE:
        return None
    if route_fit.SCALE.index(configured) <= route_fit.SCALE.index(row["to"]):
        return None
    return {
        "level": row["to"],
        "ceiling": configured,
        "lowered": True,
        "reason": REASON,
        "text": f"an attempt at {row['from']} spent its whole output limit on reasoning",
    }


def _provider_module(settings: dict):
    """The provider facade this run's own routes used, or None. Never a model request."""
    name = (settings or {}).get("provider") or (settings or {}).get("engine")
    if not isinstance(name, str) or not name:
        return None
    try:
        from . import autocode_providers as providers
    except ImportError:
        import autocode_providers as providers
    try:
        return providers.resolve(name)
    except Exception:  # noqa: BLE001 - an unresolvable provider leaves the pause standing
        return None


def _listed_levels(provider_mod, workspace, model, *, engine=None) -> list | None:
    """The levels the tool's own listing declares for ``model``, read once; None when it has no
    readable listing (its own bound applies, #3313). Never a model request."""
    if provider_mod is None and engine != "codex":
        return None
    try:
        from . import autocode_route_discovery as discovery
    except ImportError:
        import autocode_route_discovery as discovery
    levels = discovery.listed_levels(provider_mod, workspace, {model}, engine=engine).get(model)
    if not isinstance(levels, list):
        return None
    return [level for level in levels if level in route_fit.SCALE] or None


def _reasoning_bound(record) -> dict | None:
    """The attempt's output and reasoning token counts when nearly all of its output was reasoning."""
    events = record.get("events")
    if not events or not Path(events).is_file():
        return None
    tokens = (support.event_metrics(events) or {}).get("provider_tokens") or {}
    output, reasoning = tokens.get("output_tokens"), tokens.get("reasoning_output_tokens")
    if not isinstance(output, int) or not isinstance(reasoning, int) or output <= 0:
        return None
    if reasoning < REASONING_SHARE * output:
        return None
    return {"output_tokens": output, "reasoning_tokens": reasoning}


def recover(runtime, state: RunState, run_dir, workspace, error) -> bool:
    """One reasoning-bound output stop, one lower level on the same model; False leaves the pause standing."""
    if getattr(runtime, "native_calls", None) is not None or error.status != output_cap.STATUS:
        return False
    record = state.get("active_stage") or {}
    stopped = quota_route.stopped_attempt(state, failure_status=support.failure_status)
    if not stopped or not stopped.get("active") or stopped.get("workflow_job") or record.get("report_only"):
        return False
    if record.get("exit_code") != 0 or record.get("timed_out") or record.get("interrupted"):
        return False
    role, stage, model = stopped.get("role"), stopped.get("stage"), stopped.get("model")
    settings = state.get("settings") or {}
    level = record.get("reasoning_effort")
    offered = route_fit.offered(settings, model)
    # A default route's run records no listing at launch (#3316); read the tool's own answer
    # for this one model now and keep it, so the rest of the run knows it too.
    settings_dict = state.get("settings")
    if not offered and isinstance(settings_dict, dict):
        engine = settings.get("engine")
        levels = (
            _listed_levels(None, workspace, model, engine="codex")
            if engine == "codex"
            else _listed_levels(_provider_module(settings), workspace, model)
        )
        if levels:
            settings_dict.setdefault(route_fit.DECLARED, {})[model] = levels
            offered = route_fit.offered(settings_dict, model)
    if level not in route_fit.SCALE or not offered:
        return False
    lower = [value for value in offered if route_fit.SCALE.index(value) < route_fit.SCALE.index(level)]
    # No lower level is left, or this one was lowered from already: the Investigator looks next (#3349).
    exhausted = not lower or any(
        row.get("from") == level
        for row in state.get(KEY) or []
        if row.get("stage") == stage and row.get("model") == model
    )
    tokens = _reasoning_bound(record)
    if tokens is None:
        return False
    before = record.get("before_ref")
    if not before or not Path(before).is_file():
        return False
    after = source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
    if json.loads(Path(before).read_text()).get("revision") != after.get("revision"):
        return False  # the attempt changed source; setting it aside is a person's call
    if state.get("pause_requested") or (Path(run_dir) / "pause-requested").exists():
        return False
    job = quota_route.roles.screen_name(stage or role or "", state)
    if exhausted:
        return _investigate(runtime, state, run_dir, workspace, error, stopped, job, model, level, tokens)
    runtime.timeout_recovery_guard(state)
    candidate = copy.deepcopy(state)
    candidate.setdefault(KEY, []).append(
        {
            "at": runtime.now(),
            "attempt_id": stopped["attempt_id"],
            "stage": stage,
            "role": role,
            "model": model,
            "from": level,
            "to": lower[-1],
            **tokens,
        }
    )
    runtime.count_automatic_recovery(candidate)
    runtime.abandon_stage(candidate, Path(run_dir), Path(workspace), stopped["attempt_id"], actor="runner")
    visible_tokens = max(0, tokens["output_tokens"] - tokens["reasoning_tokens"])
    candidate["recovery_context"] = {
        "kind": REASON,
        "attempt_id": stopped["attempt_id"],
        "stage": stage,
        "role": role,
        "model": model,
        "reasoning_tokens": tokens["reasoning_tokens"],
        "output_tokens": tokens["output_tokens"],
        "visible_output_tokens": visible_tokens,
        "from_effort": level,
        "to_effort": lower[-1],
        "instruction": (
            f"Your previous {stage} attempt on {model} at reasoning effort {level!r} hit the output token limit "
            f"after spending {tokens['reasoning_tokens']} of {tokens['output_tokens']} output tokens on reasoning "
            f"({visible_tokens} visible output tokens) without producing the required JSON report. "
            f"This retry runs at {lower[-1]!r} effort: keep reasoning brief, write the required JSON report "
            "directly without exhaustive enumeration, and return open_blocking_questions if requirements conflict."
        ),
    }
    run_status.running(candidate, state.get("phase") or "PLANNING", next_stage=stage)
    runtime.write_json(Path(run_dir) / "state.json", candidate)
    cast(dict, state).clear()
    state.update(candidate)
    print(
        f"{job}: {model} at {level} spent its whole output limit on reasoning "
        f"({tokens['reasoning_tokens']} of {tokens['output_tokens']} output tokens); "
        f"running it again at {lower[-1]} on the same model without asking",
        flush=True,
    )
    return True


def _investigate(runtime, state: RunState, run_dir, workspace, error, stopped, job, model, level, tokens) -> bool:
    """At the lowest level, set the attempt aside for the Investigator rather than ask for a model (#3349).

    Live run, 2026-11-13: the Tester on MiMo v2.6 Pro spent 63,999 of 64,000 output tokens on
    reasoning at medium, ran again at low and did the same, and the run asked the person to name another
    model. The Investigator now looks first and may run the stage once more with its guidance; once it
    has looked at this stop (one look per stage and stop on a source revision), the pause and its model
    question stand as before. False, changing nothing, when the Investigator would not take it."""
    stage = stopped.get("stage")
    reason = (
        f"{job} on {model} spent its whole output limit on reasoning at {level} "
        f"({tokens['reasoning_tokens']} of {tokens['output_tokens']} output tokens), and no lower level is left "
        f"to run it at. {error}"
    )
    probe = copy.deepcopy(state)
    probe.pop("active_stage", None)
    probe["next_stage"] = stage
    if not stuck_job.intercept(probe, output_cap.STATUS, reason, routed=True):
        return False
    runtime.timeout_recovery_guard(state)
    candidate = copy.deepcopy(state)
    runtime.count_automatic_recovery(candidate)
    runtime.abandon_stage(candidate, Path(run_dir), Path(workspace), stopped["attempt_id"], actor="runner")
    run_status.running(candidate, state.get("phase") or "PLANNING", next_stage=stage)
    stuck_job.intercept(candidate, output_cap.STATUS, reason, routed=True)
    runtime.write_json(Path(run_dir) / "state.json", candidate)
    cast(dict, state).clear()
    state.update(candidate)
    print(
        f"{job}: {model} spent its whole output limit on reasoning at {level}, its lowest level; "
        "the Investigator looks before anyone is asked",
        flush=True,
    )
    return True
