"""Switch a stopped model's role to its next eligible route without asking the person.

On a quota, content-filter or output-limit stop,
AutoCode moves the stopped stage, report repair, workflow job or parallel Builder worker
to the next eligible model on its own (``autocode_route_pool``) — keeping cross-model
verifier independence across both configured routes and already-produced work — and pauses
to ask the person only when no eligible model remains or automatic recoveries are spent.
``--single-model`` and ``--no-auto-select`` opt out.

A context-window stop (``PAUSED_CONTEXT_WINDOW``) is never an automatic switch: the request
no longer fit the model's window, so AutoCode keeps the saved model and asks the person for a
larger window or a smaller task (``autocode_quota_route``, #1942 / #4093).

Every automatic move records the same ``route_assignment`` event (``actor="runner"``) that
a person's answer records, so route records, held recovery bindings and final reports read
the switch uniformly. Imports only lower-level modules; the runtime is passed in.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_model_identity as model_identity
    from . import autocode_output_cap_recovery as output_cap_recovery
    from . import autocode_quota_fallback as quota_fallback
    from . import autocode_quota_route as quota_route
    from . import autocode_quota_wait as quota_wait
    from . import autocode_role_transport as role_transport
    from . import autocode_roles as roles
    from . import autocode_route_backend as route_backend
    from . import autocode_route_pool as route_pool
    from . import autocode_run_status as run_status
    from . import autocode_support as support
    from . import autocode_verifier_independence as independence
    from . import autocode_worker_quota as worker_quota
except ImportError:
    import autocode_model_identity as model_identity
    import autocode_output_cap_recovery as output_cap_recovery
    import autocode_quota_fallback as quota_fallback
    import autocode_quota_route as quota_route
    import autocode_quota_wait as quota_wait
    import autocode_role_transport as role_transport
    import autocode_roles as roles
    import autocode_route_backend as route_backend
    import autocode_route_pool as route_pool
    import autocode_run_status as run_status
    import autocode_support as support
    import autocode_verifier_independence as independence
    import autocode_worker_quota as worker_quota

_PLANNING_STAGES = frozenset({"requirements_gather", "draft_plan", "review_plan", "revise_plan", "finalize_plan"})


def billing(selection, model):
    """How the saved permitted set says ``model`` bills, or None when it does not say."""
    wanted = model_identity.identity(model)
    for candidates in ((selection or {}).get("candidates") or {}).values():
        for candidate in candidates:
            if model_identity.identity(candidate.get("model")) == wanted and candidate.get("billing"):
                return candidate["billing"]
    return None


def _guard_recovery_budget(runtime, state: RunState, candidate: RunState) -> bool:
    guard = getattr(runtime, "timeout_recovery_guard", None)
    count = getattr(runtime, "count_automatic_recovery", None)
    try:
        if callable(guard):
            guard(state)
    except support.Paused:
        return False
    if callable(count):
        count(candidate)
    return True


def _apply_step(
    candidate: RunState,
    step: dict,
    *,
    at: str,
    attempt: dict,
    current: str | None = None,
    selection: dict,
    prior_routes: list[list[str]] | None = None,
    paired_with: str | None = None,
) -> tuple[dict, bool, str | None, str | None]:
    settings = candidate["settings"]
    role = step["role"]
    role_dict = settings["roles"][role]
    had_effort = "reasoning_effort" in role_dict
    old_effort = role_dict.get("reasoning_effort")
    sel_routes = (settings.get("route_selection") or {}).get("routes")
    had_sel = isinstance(sel_routes, dict) and role in sel_routes
    old_sel = copy.deepcopy(sel_routes[role]) if isinstance(sel_routes, dict) and role in sel_routes else None
    before_model = current or role_dict.get("model")

    if step.get("levels") is not None:
        settings.setdefault("declared_variants", {})[step["model"]] = list(step["levels"])

    quota_route.assign(
        candidate,
        role,
        step["model"],
        at=at,
        via="runner",
        attempt=attempt,
        current=current,
        actor="runner",
        tool=step.get("tool"),
    )
    event = candidate["user_events"][-1]
    if prior_routes is not None:
        event["prior_routes"] = prior_routes
    if paired_with is not None:
        event["paired_partner"] = True
        event["paired_with"] = paired_with

    was = billing(selection, before_model)
    now = step.get("billing") if selection.get("candidates") else None
    if now is None:
        now = billing(selection, step["model"])
    changed = bool(was and now and was != now)
    if changed and paired_with is None:
        event["billing"] = {"from": was, "to": now}

    if step.get("has_selector_effort"):
        role_dict["reasoning_effort"] = step.get("effort")

    if step.get("update_selection") and step.get("selection_route") is not None:
        settings["route_selection"]["routes"][role] = step["selection_route"]
        event["route_selection_before"] = {
            "present": had_sel,
            "from": old_sel,
            "to": copy.deepcopy(step["selection_route"]),
        }

    if (("reasoning_effort" in role_dict), role_dict.get("reasoning_effort")) != (had_effort, old_effort):
        event["runner_effort_before"] = {
            "present": had_effort,
            "from": old_effort,
            "to": role_dict.get("reasoning_effort"),
        }

    return event, changed, was, now


def _apply_plan(
    candidate: RunState,
    plan: dict,
    *,
    at: str,
    attempt: dict,
    dead: str,
    selection: dict,
) -> tuple[dict, bool, str | None, str | None]:
    prior = route_pool.routes_signature(candidate["settings"].get("roles") or {})
    primary = plan["primary"]
    primary_event, changed, was, now = _apply_step(
        candidate,
        primary,
        at=at,
        attempt=attempt,
        current=dead,
        selection=selection,
        prior_routes=prior,
    )
    partner_attempt = {
        "stage": attempt.get("stage"),
        "attempt_id": attempt.get("attempt_id"),
        "pause_status": attempt.get("pause_status"),
        "events": attempt.get("events"),
    }
    for partner in plan.get("partners") or ():
        _apply_step(
            candidate,
            partner,
            at=at,
            attempt=partner_attempt,
            selection=selection,
            paired_with=primary["role"],
        )
    if (attempt.get("pause_status") or quota_route.QUOTA_STATUS) == quota_route.QUOTA_STATUS:
        reset_iso = quota_wait.attempt_reset_at(
            attempt.get("events"),
            now=at or None,
            fallback_text=str(attempt.get("reason") or ""),
        )
        if reset_iso:
            primary_event["reset_at"] = reset_iso
    return primary_event, changed, was, now


def _propagate_tool_siblings(
    runtime,
    candidate: RunState,
    workspace,
    *,
    primary_role: str,
    exhausted_tool: str,
    at: str,
    attempt: dict,
    selection: dict,
    reset_at: str | None,
    offers_fn=None,
    stages_file=None,
    which=None,
    resolve=None,
    discover=None,
) -> list[str]:
    """Proactively move other unpinned roles bound to ``exhausted_tool`` so they do not launch into a dead account."""
    moved_roles: list[str] = []
    roles_map = candidate["settings"].get("roles") or {}
    scan = []
    for name in (*route_pool._ROLE_SCAN_ORDER, *list(roles_map)):
        if name != primary_role and name not in scan and isinstance(roles_map.get(name), dict):
            scan.append(name)
    sibling_attempt = {
        "stage": attempt.get("stage"),
        "attempt_id": attempt.get("attempt_id"),
        "pause_status": quota_route.QUOTA_STATUS,
        "events": attempt.get("events"),
    }
    for other_role in scan:
        if (
            other_role in quota_route.INHERITED_ROLES
            and not quota_route.derived_overridden(candidate, other_role)
            and quota_route.derived_parent(candidate["settings"], other_role)
        ):
            quota_route.sync_derived_role(candidate, other_role)
            continue
        if route_pool.person_pinned(candidate, other_role):
            continue
        if route_backend.provider(candidate["settings"], other_role) != exhausted_tool:
            continue
        other_model = (candidate["settings"]["roles"].get(other_role) or {}).get("model")
        if not isinstance(other_model, str) or not other_model:
            continue
        sib_plan = route_pool.choose(
            runtime,
            candidate,
            workspace,
            other_role,
            other_model,
            quota_route.QUOTA_STATUS,
            offers_fn=offers_fn,
            stages_file=stages_file,
            which=which,
            resolve=resolve,
            discover=discover,
            now=at or None,
        )
        if sib_plan is None:
            continue
        trial = copy.deepcopy(candidate)
        sib_event, _c, _w, _n = _apply_step(
            trial,
            sib_plan["primary"],
            at=at,
            attempt=sibling_attempt,
            current=other_model,
            selection=selection,
        )
        sib_event["proactive_sibling_of"] = primary_role
        if reset_at:
            sib_event["proactive_until"] = reset_at
        if independence.violations(trial["settings"]):
            continue
        cast(dict, candidate).clear()
        candidate.update(trial)
        moved_roles.append(other_role)
    return moved_roles


def sync_before_launch(
    runtime,
    state: RunState,
    run_dir,
    workspace,
    role: str,
    *,
    stage: str | None = None,
    offers_fn=None,
    stages_file=None,
    which=None,
    resolve=None,
    discover=None,
    now: str | None = None,
) -> bool:
    """Before launching ``role``, restore expired proactive moves or reroute off an actively exhausted subscription."""
    settings = state.get("settings") or {}
    if (
        getattr(runtime, "native_calls", None) is not None
        or settings.get("single_model_mode")
        or settings.get("auto_select_disabled")
        or settings.get("replay_recording")
    ):
        return False
    auth = state.get("job_retry_authorization") or {}
    if isinstance(auth, dict) and auth.get("consumed") is False and auth.get("token"):
        return False
    now_fn = getattr(runtime, "now", None)
    timestamp = now if now is not None else (now_fn() if callable(now_fn) else "")
    now_dt = quota_fallback._parse_iso(timestamp)
    target_role = role
    if (
        role in quota_route.INHERITED_ROLES
        and not quota_route.derived_overridden(state, role)
        and (parent := quota_route.derived_parent(settings, role))
    ):
        target_role = parent

    changed_any = False
    exhausted = route_pool.active_quota_exhausted_accounts(state, settings, now=now_dt)

    # Restore a proactive move once its stated reset time has passed.
    if now_dt is not None:
        role_events = [
            ev
            for ev in (state.get("user_events") or ())
            if isinstance(ev, dict) and ev.get("kind") == quota_route.KIND and ev.get("role") == target_role
        ]
        if role_events:
            last_ev = role_events[-1]
            until_dt = quota_fallback._parse_iso(last_ev.get("proactive_until"))
            cur_model = ((settings.get("roles") or {}).get(target_role) or {}).get("model")
            if (
                last_ev.get("proactive_sibling_of")
                and until_dt is not None
                and until_dt <= now_dt
                and cur_model == last_ev.get("to")
                and isinstance(last_ev.get("from"), str)
            ):
                from_tool = (
                    last_ev["tool"]["from"]
                    if isinstance(last_ev.get("tool"), dict) and last_ev["tool"].get("from")
                    else route_backend.provider(settings, target_role)
                )
                orig_bucket = route_pool.account_key(
                    last_ev["from"],
                    quota_route.engine(settings, target_role),
                    settings,
                    role=target_role,
                    backend=from_tool,
                )
                if orig_bucket not in exhausted:
                    trial = copy.deepcopy(state)
                    restored_settings = quota_route.unassigned({"user_events": [last_ev]}, trial["settings"])
                    if not independence.violations(restored_settings):
                        trial["settings"] = restored_settings
                        if target_role != role:
                            quota_route.sync_derived_role(trial, role, parent_role=target_role)
                        cast(dict, state).clear()
                        state.update(trial)
                        settings = state["settings"]
                        changed_any = True

    if route_pool.person_pinned(state, target_role):
        return changed_any
    cur_route = (settings.get("roles") or {}).get(target_role) or {}
    cur_model = cur_route.get("model")
    if not isinstance(cur_model, str) or not cur_model:
        return changed_any
    cur_bucket = route_pool.account_key(
        cur_model, quota_route.engine(settings, target_role), settings, role=target_role
    )
    if cur_bucket not in exhausted:
        return changed_any

    plan = route_pool.choose(
        runtime,
        state,
        workspace,
        target_role,
        cur_model,
        quota_route.QUOTA_STATUS,
        offers_fn=offers_fn,
        stages_file=stages_file,
        which=which,
        resolve=resolve,
        discover=discover,
        now=timestamp or None,
    )
    if plan is None:
        return changed_any
    source_ev = next(
        (
            ev
            for ev in reversed(state.get("user_events") or ())
            if isinstance(ev, dict)
            and ev.get("kind") == quota_route.KIND
            and ev.get("pause_status") == quota_route.QUOTA_STATUS
            and not ev.get("proactive_sibling_of")
        ),
        {},
    )
    trial = copy.deepcopy(state)
    selection = settings.get("route_selection") or {}
    ev, _c, _w, _n = _apply_plan(
        trial,
        plan,
        at=timestamp,
        attempt={"stage": stage or role, "pause_status": quota_route.QUOTA_STATUS},
        dead=cur_model,
        selection=selection,
    )
    ev["via"] = "proactive_quota"
    ev["proactive_sibling_of"] = source_ev.get("role") or target_role
    if source_ev.get("reset_at"):
        ev["proactive_until"] = source_ev["reset_at"]
    if target_role != role:
        quota_route.sync_derived_role(trial, role, parent_role=target_role)
    if independence.violations(trial["settings"]):
        return changed_any
    cast(dict, state).clear()
    state.update(trial)
    return True


def _recover_worker(
    runtime,
    state: RunState,
    run_dir,
    workspace,
    error,
    worker_stopped: dict,
    *,
    offers_fn=None,
    stages_file=None,
) -> bool:
    if not worker_quota.at_checkpoint(state):
        return False
    if state.get("pause_requested") or (Path(run_dir) / "pause-requested").exists():
        return False
    dead = worker_stopped.get("model")
    milestone = worker_stopped.get("milestone_id")
    if not dead or not milestone:
        return False
    failed = [
        event.get("from")
        for event in state.get("user_events", [])
        if event.get("kind") == quota_route.KIND
        and event.get("actor") == "runner"
        and event.get("milestone_id") == milestone
    ]
    plan = route_pool.choose(
        runtime,
        state,
        workspace,
        "builder",
        dead,
        error.status,
        worker=worker_stopped,
        failed_for_role=failed,
        offers_fn=offers_fn,
        stages_file=stages_file,
    )
    if plan is None:
        return False
    candidate = copy.deepcopy(state)
    row = next(
        (
            item
            for item in (candidate.get("orchestration_batch") or {}).get("workers", [])
            if item.get("milestone_id") == milestone
        ),
        None,
    )
    if row is None or not _guard_recovery_budget(runtime, state, candidate):
        return False
    selection = (state.get("settings") or {}).get("route_selection") or {}
    primary_event, changed, was, now = _apply_plan(
        candidate, plan, at=runtime.now(), attempt=worker_stopped, dead=dead, selection=selection
    )
    primary_event["milestone_id"] = milestone
    if independence.violations(candidate["settings"]):
        return False
    new_model = plan["primary"]["model"]
    new_effort = candidate["settings"]["roles"]["builder"].get("reasoning_effort")
    sync_effort = "runner_effort_before" in primary_event or "effort" in primary_event
    try:
        worker_quota.assign_child(
            row,
            worker_stopped,
            new_model,
            abandon=lambda child, directory, work, aid: runtime.abandon_stage(
                child, directory, work, aid, actor="runner"
            ),
            effort=new_effort,
            sync_effort=sync_effort,
        )
    except ValueError:
        return False
    run_status.running(candidate, state.get("phase") or "EXECUTING", next_stage="orchestrator")
    runtime.write_json(Path(run_dir) / "state.json", candidate)
    cast(dict, state).clear()
    state.update(candidate)
    account = plan["primary"].get("account") or "the run's tool"
    change = f"; it bills {now} where {dead} was {was}" if changed else ""
    print(
        f"Builder (milestone {milestone}): {dead} stopped ({error.status}); "
        f"switched to {new_model} on {account} without asking{change}",
        flush=True,
    )
    return True


def recover_job(
    runtime,
    launch,
    state: RunState,
    run_dir,
    workspace,
    *,
    reroute,
    offers_fn=None,
    stages_file=None,
    which=None,
    resolve=None,
    discover=None,
    clock=None,
    sleep=None,
) -> bool:
    """Switch a model-stopped workflow job and authorize its one exact retry on the new route."""
    owner_runtime = launch or runtime
    if getattr(owner_runtime, "native_calls", None) is not None:
        return False
    failure = state.get("job_failure") or {}
    pause_status = failure.get("pause_status")
    route_question = failure.get("route")
    if (
        pause_status not in quota_route.STATUSES
        or failure.get("unrestored")
        or not failure.get("source_identity")
        or not isinstance(route_question, dict)
    ):
        return False
    if state.get("pause_requested") or (Path(run_dir) / "pause-requested").exists():
        return False
    pause_intent = state.get("pause_intent") or {}
    if pause_intent and not pause_intent.get("acknowledged_at"):
        return False
    role = route_question.get("route_role")
    dead = route_question.get("stopped_model")
    if role not in quota_route.ROUTABLE or not dead:
        return False
    failed = [
        event.get("from")
        for event in state.get("user_events", [])
        if event.get("kind") == quota_route.KIND
        and event.get("role") == role
        and event.get("actor") == "runner"
        and not event.get("paired_partner")
        and not event.get("proactive_sibling_of")
    ]
    now_fn = clock or getattr(owner_runtime, "now", None) or getattr(runtime, "now", None)
    timestamp = now_fn() if callable(now_fn) else ""
    plan = route_pool.choose(
        owner_runtime,
        state,
        workspace,
        role,
        dead,
        pause_status,
        workflow_job=True,
        failed_for_role=failed,
        offers_fn=offers_fn,
        stages_file=stages_file,
        which=which,
        resolve=resolve,
        discover=discover,
        now=timestamp or None,
    )
    if plan is None:
        if pause_status == quota_route.QUOTA_STATUS:
            return quota_wait.recover_job(
                owner_runtime,
                state,
                run_dir,
                workspace,
                failure,
                role,
                dead,
                reroute=reroute,
                guard_recovery_budget=_guard_recovery_budget,
                clock=clock,
                sleep=sleep,
                which=which,
                resolve=resolve,
            )
        return False
    candidate = copy.deepcopy(state)
    if not _guard_recovery_budget(owner_runtime, state, candidate):
        return False
    attempt = {
        "role": role,
        "stage": failure.get("stage"),
        "attempt_id": failure.get("attempt_id"),
        "pause_status": pause_status,
        "events": (candidate.get("recovery_context") or {}).get("events"),
        "reason": failure.get("reason"),
    }
    selection = (state.get("settings") or {}).get("route_selection") or {}
    primary_event, changed, was, now = _apply_plan(
        candidate, plan, at=timestamp, attempt=attempt, dead=dead, selection=selection
    )
    if plan.get("tier") == quota_fallback.TIER and isinstance(primary_event.get("tool"), dict):
        exhausted_tool = primary_event["tool"].get("from")
        if exhausted_tool and exhausted_tool != (candidate["settings"].get("provider") or "opencode"):
            _propagate_tool_siblings(
                owner_runtime,
                candidate,
                workspace,
                primary_role=role,
                exhausted_tool=exhausted_tool,
                at=timestamp,
                attempt=attempt,
                selection=selection,
                reset_at=primary_event.get("reset_at"),
                offers_fn=offers_fn,
                stages_file=stages_file,
                which=which,
                resolve=resolve,
                discover=discover,
            )
    if independence.violations(candidate["settings"]):
        return False
    try:
        token = reroute(owner_runtime, candidate, run_dir, workspace, copy.deepcopy(primary_event))
    except ValueError:
        return False
    stage_name = candidate["job_failure"]["stage"]
    candidate["job_retry_authorization"] = {"token": token, "stage": stage_name, "consumed": False}
    run_status.running(candidate, "EXECUTING", next_stage=stage_name)
    cast(dict, state).clear()
    state.update(candidate)
    job = quota_route.roles.screen_name(stage_name, state)
    account = plan["primary"].get("account") or "the run's tool"
    change = f"; it bills {now} where {dead} was {was}" if changed else ""
    print(
        f"{job}: {dead} stopped ({pause_status}); switched to {plan['primary']['model']} on {account} without asking{change}",
        flush=True,
    )
    return True


def _recover_probe(
    runtime,
    state: RunState,
    run_dir,
    workspace,
    error,
    *,
    stages_file=None,
    which=None,
    resolve=None,
    discover=None,
    clock=None,
) -> bool:
    """Move each role a quota-stopped model access probe covers to the next signed-in tool, or as many as can move.

    The probe saves its record while the run is still RUNNING, so it is looked up on a paused copy, as run
    setup is about to record it. A tool is kept only when the role bound to it keeps every independence and
    verifier-history rule; a rejected candidate is skipped and the search continues. True when every covered
    role moved (including derived roles moved through their parent's assignment); some moved are saved and the
    pause stands (False); none moved changes and writes nothing.
    """
    stopped = quota_route.stopped_attempt({**state, "status": error.status}, failure_status=support.failure_status)
    if not stopped or stopped["kind"] != "preflight" or state.get("pause_requested"):
        return False
    if (Path(run_dir) / "pause-requested").exists():
        return False
    now_fn = clock or getattr(runtime, "now", None)
    timestamp = now_fn() if callable(now_fn) else ""
    candidate = copy.deepcopy(state)
    selection = (state.get("settings") or {}).get("route_selection") or {}
    moved = []
    ordered = [r for r in stopped["roles"] if r not in quota_route.INHERITED_ROLES] + [
        r for r in stopped["roles"] if r in quota_route.INHERITED_ROLES
    ]
    for role in ordered:
        parent = quota_route.derived_parent(candidate.get("settings") or {}, role)
        if (((candidate.get("settings") or {}).get("roles") or {}).get(role) or {}).get("model") != stopped[
            "model"
        ] or (
            role in quota_route.INHERITED_ROLES
            and parent in stopped["roles"]
            and not quota_route.derived_overridden(candidate, role)
        ):
            continue
        rejected: set[tuple[str | None, str]] = set()
        while role in quota_route.ROUTABLE:
            chosen = quota_fallback.choose(
                runtime,
                candidate,
                workspace,
                role,
                error.status,
                valid=lambda model, tool_name=None, _rejected=rejected: (tool_name, model) not in _rejected,
                dead_accounts=route_pool.active_quota_exhausted_accounts(candidate, now=timestamp or None),
                which=which,
                resolve=resolve,
                discover=discover,
                stages_file=stages_file,
                now=timestamp or None,
            )
            if chosen is None:
                break
            trial = copy.deepcopy(candidate["settings"])
            role_transport.rebind(trial, role, chosen["tool"], chosen["binding"]["identity"])
            if route_pool._valid_assignment(
                candidate, workspace, trial, {role: chosen["model"]}, route_pool._seen_signatures(candidate)
            ):
                levels = chosen.get("levels")
                item = {
                    "model": chosen["model"],
                    "account": chosen.get("account") or chosen["tool"],
                    "billing": "subscription",
                    "levels": levels,
                    "levels_listed": isinstance(levels, list),
                }
                step = route_pool._build_plan(role, item, [], selection, quota_fallback.TIER)["primary"]
                step["tool"] = {"provider": chosen["tool"], "identity": chosen["binding"]["identity"]}
                _apply_step(
                    candidate,
                    step,
                    at=timestamp,
                    attempt={**stopped, "role": role, "stage": role},
                    selection=selection,
                )
                moved.append(role)
                break
            rejected.add((chosen["tool"], chosen["model"]))
    if not moved or not _guard_recovery_budget(runtime, state, candidate):
        return False
    configured = (candidate.get("settings") or {}).get("roles") or {}
    complete = all((configured.get(role) or {}).get("model") != stopped["model"] for role in stopped["roles"])
    if complete:
        next_stage = state.get("next_stage")
        planning = isinstance(next_stage, str) and roles.base_stage(next_stage) in roles.ALL_PLANNING_STAGES
        run_status.running(candidate, "PLANNING" if planning else state.get("phase") or "IMPLEMENTING")
    runtime.write_json(Path(run_dir) / "state.json", candidate)
    cast(dict, state).clear()
    state.update(candidate)
    for role in moved:
        event = next(e for e in reversed(state["user_events"]) if e.get("role") == role)
        print(
            f"{roles.screen_name(role, state)}: {event['from']} stopped ({error.status}); "
            f"switched to {event['to']} on {event['tool']['to']} without asking",
            flush=True,
        )
    return complete


def recover(
    runtime,
    state: RunState,
    run_dir,
    workspace,
    error,
    *,
    offers_fn=None,
    stages_file=None,
    which=None,
    resolve=None,
    discover=None,
    clock=None,
    sleep=None,
) -> bool:
    """One quota-class stop, one automatic switch; False leaves the pause standing."""
    if getattr(runtime, "native_calls", None) is not None:
        return False
    if error.status not in quota_route.STATUSES:
        return False
    worker_stopped = worker_quota.stopped(state, error)
    if worker_stopped is not None:
        return _recover_worker(
            runtime,
            state,
            run_dir,
            workspace,
            error,
            worker_stopped,
            offers_fn=offers_fn,
            stages_file=stages_file,
        )
    if not state.get("active_stage") and state.get("status") == "RUNNING" and error.status == quota_route.QUOTA_STATUS:
        return _recover_probe(
            runtime,
            state,
            run_dir,
            workspace,
            error,
            stages_file=stages_file,
            which=which,
            resolve=resolve,
            discover=discover,
            clock=clock,
        )
    stopped = quota_route.stopped_attempt(state, failure_status=support.failure_status)
    if not stopped or not stopped.get("active") or stopped.get("workflow_job"):
        return False
    role = stopped.get("role")
    if role not in quota_route.ROLES:
        return False
    settings = state.get("settings") or {}
    if error.status == quota_route.OUTPUT_STATUS and (
        output_cap_recovery._reasoning_bound(state.get("active_stage") or {}) is not None
        or route_pool.role_pinned(settings, role)
    ):
        return False
    route = (settings.get("roles") or {}).get(role) or {}
    dead = stopped.get("model") or route.get("model")
    if not dead:
        return False
    failed = [
        event.get("from")
        for event in state.get("user_events", [])
        if event.get("kind") == quota_route.KIND
        and event.get("role") == role
        and event.get("actor") == "runner"
        and not event.get("paired_partner")
        and not event.get("proactive_sibling_of")
    ]
    now_fn = clock or getattr(runtime, "now", None)
    timestamp = now_fn() if callable(now_fn) else ""
    plan = route_pool.choose(
        runtime,
        state,
        workspace,
        role,
        dead,
        error.status,
        failed_for_role=failed,
        offers_fn=offers_fn,
        stages_file=stages_file,
        which=which,
        resolve=resolve,
        discover=discover,
        now=timestamp or None,
    )
    if plan is None:
        if error.status == quota_route.QUOTA_STATUS:
            return quota_wait.recover_stage(
                runtime,
                state,
                run_dir,
                workspace,
                stopped,
                dead,
                planning_stages=_PLANNING_STAGES,
                guard_recovery_budget=_guard_recovery_budget,
                clock=clock,
                sleep=sleep,
                which=which,
                resolve=resolve,
            )
        return False
    if state.get("pause_requested") or (Path(run_dir) / "pause-requested").exists():
        return False
    # Use the existing abandonment boundary: it proves the process stopped, accounts
    # usage, retains partial work and durably archives the failed attempt. Include
    # the replacement and failure history in that save, so a crash cannot retry an
    # exhausted route or discard its evidence. Work on a copy until it succeeds.
    candidate = copy.deepcopy(state)
    if not _guard_recovery_budget(runtime, state, candidate):
        return False
    selection = (state.get("settings") or {}).get("route_selection") or {}
    primary_event, changed, was, now = _apply_plan(
        candidate, plan, at=timestamp, attempt=stopped, dead=dead, selection=selection
    )
    if plan.get("tier") == quota_fallback.TIER and isinstance(primary_event.get("tool"), dict):
        exhausted_tool = primary_event["tool"].get("from")
        if exhausted_tool and exhausted_tool != (candidate["settings"].get("provider") or "opencode"):
            _propagate_tool_siblings(
                runtime,
                candidate,
                workspace,
                primary_role=role,
                exhausted_tool=exhausted_tool,
                at=timestamp,
                attempt=stopped,
                selection=selection,
                reset_at=primary_event.get("reset_at"),
                offers_fn=offers_fn,
                stages_file=stages_file,
                which=which,
                resolve=resolve,
                discover=discover,
            )
    if independence.violations(candidate["settings"]):
        return False
    runtime.abandon_stage(candidate, Path(run_dir), Path(workspace), stopped["attempt_id"], actor="runner")
    phase = state.get("phase") or "IMPLEMENTING"
    if phase == "REPORT_REPAIR" and "pending_report_repair" not in candidate:
        phase = "PLANNING" if candidate.get("next_stage") in _PLANNING_STAGES else "IMPLEMENTING"
    run_status.running(candidate, phase)
    runtime.write_json(Path(run_dir) / "state.json", candidate)
    cast(dict, state).clear()
    state.update(candidate)
    job = quota_route.roles.screen_name(stopped.get("stage") or role, state)
    switched = plan["primary"]
    account = switched.get("account") or "the run's tool"
    change = f"; it bills {now} where {dead} was {was}" if changed else ""
    paired_note = ""
    if plan.get("partners"):
        moved = ", ".join(
            f"{quota_route.roles.screen_name(item['role'], state)} -> {item['model']}" for item in plan["partners"]
        )
        paired_note = f" (paired swap: {moved})"
    print(
        f"{job}: {dead} stopped ({error.status}); switched to {switched['model']} on {account} without asking{change}{paired_note}",
        flush=True,
    )
    return True
