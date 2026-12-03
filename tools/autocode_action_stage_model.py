"""``--stage-model ROLE MODEL EFFORT``: change one stage's route on a started run (a step of autocode_run_actions.handle).

The status view's ``stage_models`` names the list a client shows (autocode_run_stage_models) and each
stage's ``set`` array names this flag. The model must pass the launch rules a resumed run's model
flag gets: the engine's format, the backend's own listing, a checker's independence from the stage
it checks, and a level the model declares. An accepted change is saved as a recorded
``route_assignment`` (via ``stage_models``) and drops the stage's session, so its next launch runs
the new route fresh. It saves without launching anything and never changes the run's status.

Like every step of autocode_run_actions.handle, it takes the invocation's arguments and ``decided``,
returns an exit code to stop or None to go on, and calls the runner's own functions as runner.X.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_quota_route as quota_route
    from . import autocode_role_transport as role_transport
    from . import autocode_route_discovery as route_discovery
    from . import autocode_route_fit as route_fit
    from . import autocode_run_stage_models as stage_models
    from . import autocode_verifier_independence as verifier_independence
except ImportError:
    import autocode_quota_route as quota_route
    import autocode_role_transport as role_transport
    import autocode_route_discovery as route_discovery
    import autocode_route_fit as route_fit
    import autocode_run_stage_models as stage_models
    import autocode_verifier_independence as verifier_independence


def _normalize_picks(picked) -> list[tuple[str, str, str]]:
    """Accept either a single ``(role, model, effort)`` triple or a list of triples."""
    if isinstance(picked, (list, tuple)) and len(picked) == 3 and all(isinstance(item, str) for item in picked):
        return [(picked[0], picked[1], picked[2])]
    entries: list[tuple[str, str, str]] = []
    for item in picked:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            raise ValueError("Each --stage-model requires STAGE MODEL EFFORT")
        entries.append((item[0], item[1], item[2]))
    return entries


def apply(runner, args, parser, state: RunState, state_path, run_dir, workspace, decided):
    """Save one or more ``--stage-model ROLE MODEL EFFORT`` changes atomically, or refuse; None when absent."""
    picked = getattr(args, "stage_model", None)
    if not picked:
        return None
    candidate = copy.deepcopy(state)
    try:
        entries = _normalize_picks(picked)
        seen_roles: set[str] = set()
        validated: list[tuple[str, str, str, str | None]] = []
        for role, model, effort in entries:
            if role in seen_roles:
                raise ValueError(f"Duplicate --stage-model for stage {role!r}; specify each stage once per command")
            seen_roles.add(role)
            problem = stage_models.refusal(candidate, role, model, effort)
            if problem:
                raise ValueError(problem)
            level = stage_models.effort_level(effort)
            _bind_provider_variant(candidate, runner, role, model, level, workspace)
            _check_level(candidate, role, model, effort, level)
            quota_route.validate(
                candidate,
                role,
                model,
                configured_tool=getattr(runner.opencode, "CONFIGURED", False),
                cross_check=None,
                job=stage_models.label(role),
                allow_unchanged=True,
            )
            if quota_route.engine(candidate["settings"], role) == "opencode":
                try:
                    facade = role_transport.adapter(candidate["settings"], role, runner.opencode, workspace)
                    facade.check_models({role: {"model": model}}, workspace)
                except RuntimeError as error:
                    raise ValueError(str(error)) from None
            validated.append((role, model, effort, level))
        if runner.interventions.pending(run_dir):
            raise ValueError("Apply the queued intervention before changing a stage's model")
        # Apply explicitly requested derived roles before parents so parent inheritance skips them,
        # while recording exact per-role settings_change provenance for quota_route.unassigned().
        ordered = sorted(validated, key=lambda item: item[0] not in quota_route.INHERITED_ROLES)
        records: dict[str, dict] = {}
        for role, model, _effort, level in ordered:
            previous_settings = copy.deepcopy(candidate["settings"])
            before = candidate["settings"]["roles"][role].get("reasoning_effort")
            record = quota_route.assign(
                candidate,
                role,
                model,
                at=runner.now(),
                via=stage_models.VIA,
                attempt={"pause_status": candidate.get("status"), "role": role},
                effort=level,
            )
            event = candidate["user_events"][-1]
            candidate["settings"].setdefault("route_origins", {})[role] = route_fit.USER_EXPLICIT
            if level is None:
                # The model's own level, sent as no level at all: the person's choice, never refitted.
                candidate["settings"]["roles"][role]["reasoning_effort"] = None
                candidate["settings"].setdefault("effort_origins", {})[role] = route_fit.USER_EXPLICIT
                (candidate["settings"].get("effort_fits") or {}).pop(role, None)
                if candidate["settings"].get("effort_fits") == {}:
                    candidate["settings"].pop("effort_fits")
                event["effort"] = {"from": before, "to": None, "named": True}
                for child_role, extra in quota_route.sync_inherited_routes(candidate, role).items():
                    inherited = event.setdefault("inherited_routes", {})
                    if child_role in inherited:
                        inherited[child_role]["to"] = extra["to"]
                    else:
                        inherited[child_role] = extra
            settings_change = quota_route._flag_provenance(previous_settings, candidate["settings"], role)
            if settings_change:
                event["settings_change"] = settings_change
            records[role] = record
        applied = [(role, model, effort, records[role]) for role, model, effort, _level in validated]
        # Validate verifier independence against the prospective final route table (#4398).
        clashes = [
            f"{row['label']}: {row['problem']}"
            for row in verifier_independence.clashes(candidate["settings"])
            if row["producer"] in seen_roles or row["verifier"] in seen_roles
        ]
        if clashes:
            raise ValueError(
                "; ".join(clashes)
                + ". Pass multiple --stage-model STAGE MODEL EFFORT flags in one command to swap coupled stages atomically."
            )
        runner.commit_user_action(state, candidate, run_dir)
    except (ValueError, KeyError) as error:
        return runner.status_command.reject_input(runner, state, workspace, run_dir, error)
    for role, model, effort, record in applied:
        print(
            f"The {stage_models.label(role)} now runs {model} at {effort} in this run (was {record['from']}); "
            "its next launch uses it. Saved; no agent launched."
        )
    return 0


def _bind_provider_variant(state: RunState, runner, role: str, model: str, level: str | None, workspace) -> None:
    """For an off-scale choice, bind the selected model's own listing before saving it."""
    if level is None or level in route_fit.SCALE:
        return
    if not route_fit.valid_variant(level):
        raise ValueError(f"{level} is not a reasoning level")
    settings = state["settings"]
    listed = route_fit.declared_for(settings, model)
    if level not in (listed or ()):
        engine = quota_route.engine(settings, role)
        facade = role_transport.adapter(settings, role, runner.opencode, workspace) if engine == "opencode" else None
        listed = route_discovery.listed_levels(facade, workspace, {model}, engine=engine).get(model)
        if listed is None or level not in listed:
            raise ValueError(f"{level} is not a reasoning level declared for {model}")
        settings.setdefault(route_fit.DECLARED, {})[model] = list(listed)


def _check_level(state: RunState, role: str, model: str, effort: str, level: str | None) -> None:
    """Refuse an invalid or unsupported level for the selected model."""
    if level is None:
        return
    if not route_fit.valid_variant(level):
        raise ValueError(f"{effort} is not a reasoning level")
    trial = copy.deepcopy(state.get("settings") or {})
    trial["roles"][role].update(model=model, reasoning_effort=level)
    trial.setdefault("effort_origins", {})[role] = route_fit.USER_EXPLICIT
    try:
        route_fit.fit(trial, role)
    except route_fit.EffortUnsupported as error:
        raise ValueError(f"{model} takes {', '.join(error.declared)}, not {effort}") from None
