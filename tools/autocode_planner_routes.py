"""Default continuous-conversation model profile.

This policy applies to conversations using this profile. It does not replace
AutoCode's global defaults or modify routes saved by unrelated task runs.
The module is pure domain logic and never imports the controller.
"""

from __future__ import annotations

from copy import deepcopy

SOL_PLANNER_MODEL = "openai/gpt-6-sol"
GLM_REVIEW_MODEL = "zai-coding-plan/glm-5.3"
ASTRA_VISUAL_MODEL = "openai/gpt-6-astra"


class PlannerRouteError(ValueError):
    """The configured routes are malformed."""


def _route(model, effort):
    return {"engine": "opencode", "provider": "opencode", "model": model, "reasoning_effort": effort}


# Historical public name retained for compatibility. These routes are defaults;
# explicit model and reasoning selections override them.
MANDATED_ROUTES = {
    "requirements_gatherer": _route(SOL_PLANNER_MODEL, "low"),
    "planner": _route(SOL_PLANNER_MODEL, "high"),
    "builder": _route(SOL_PLANNER_MODEL, "high"),
    "resolver": _route(SOL_PLANNER_MODEL, "max"),
    "architect": _route(GLM_REVIEW_MODEL, "high"),
    "plan_reviewer": _route(GLM_REVIEW_MODEL, "high"),
    "validation": _route(GLM_REVIEW_MODEL, "high"),
    "completion": _route(GLM_REVIEW_MODEL, "high"),
    "visual_review": _route(ASTRA_VISUAL_MODEL, "high"),
}

# Fresh runner-configuration boundary: runner role names mapped to their
# shared-policy roles.  Saved runs keep their persisted pins as immutable
# history; only newly constructed role settings (a new run or the fresh half
# of a joint configuration) pass through the fresh-configuration check, and
# custom providers keep their own catalogues.
RUNNER_POLICY_ROLES = {
    "requirements": "requirements_gatherer",
    "planner": "planner",
    "plan_reviewer": "plan_reviewer",
    "task_planner": "architect",
    "builder": "builder",
    "tester": "validation",
    "completion": "completion",
    "resolver": "resolver",
}


def enforce_fresh_runner_role_models(models, efforts=None, *, complete=False):
    """Validate fresh role names and model values without pinning model IDs."""
    models, efforts = models or {}, efforts or {}
    unknown = (set(models) | set(efforts)) - set(RUNNER_POLICY_ROLES) - {"visual_review"}
    if unknown:
        raise PlannerRouteError("Unknown fresh runner route(s): " + ", ".join(sorted(unknown)))
    if complete and set(RUNNER_POLICY_ROLES) - set(models):
        raise PlannerRouteError(
            "Missing fresh runner route(s): " + ", ".join(sorted(set(RUNNER_POLICY_ROLES) - set(models)))
        )
    for role, route in models.items():
        model = route.get("model") if isinstance(route, dict) else route
        _validate_model(model, role)
    return True


def _validate_model(model, role):
    if not isinstance(model, str) or not model or any(c.isspace() for c in model):
        raise PlannerRouteError(f"The {role} route needs a model without whitespace.")


def configure_runner_profile(settings, args):
    """Select the continuous profile for a new conversation handoff only.

    Explicit routes are checked before mutation. Existing runs never call this
    helper. Normal CLI tasks retain the provider defaults selected elsewhere.
    Explicit user budgets remain authoritative; this profile disables defaults.
    """
    if settings.get("engine") != "opencode" or settings.get("provider") != "opencode":
        raise PlannerRouteError("Continuous conversation handoff requires the built-in OpenCode provider.")
    models = {
        role: getattr(args, role + "_model", None)
        for role in RUNNER_POLICY_ROLES
        if getattr(args, role + "_model", None) is not None
    }
    efforts = {
        role: getattr(args, role + "_reasoning_effort", None)
        if getattr(args, role + "_reasoning_effort", None) is not None
        else getattr(args, "reasoning_effort", None)
        for role in RUNNER_POLICY_ROLES
        if getattr(args, role + "_reasoning_effort", None) is not None
        or getattr(args, "reasoning_effort", None) is not None
    }
    enforce_fresh_runner_role_models(models, efforts)
    strong = getattr(args, "builder_strong_model", None)
    if strong is not None:
        enforce_fresh_runner_role_models({"builder": strong})
    configured = deepcopy(settings)
    for role, policy_role in RUNNER_POLICY_ROLES.items():
        prior = configured.setdefault("roles", {}).get(role, {})
        selected = {**prior, **deepcopy(MANDATED_ROUTES[policy_role]), "provider": None}
        if role in models:
            model = models[role]
            selected["model"] = "openai/" + model if "/" not in model and model.startswith("gpt-") else model
        if role in efforts:
            selected["reasoning_effort"] = efforts[role]
        configured["roles"][role] = selected
    configured["roles"]["plan_reviewer"]["model_pinned"] = True
    configured["conversation_profile"] = "continuous-v1"
    configured.setdefault("builder_retry", {}).update(
        strong_model=strong or configured["roles"]["builder"]["model"],
        strong_reasoning_effort=configured["roles"]["builder"]["reasoning_effort"],
    )
    configured["builder_retry"]["strong_origin"] = "user_explicit" if strong is not None else "runner"
    limits = configured.setdefault("limits", {})
    for argument, field, value in (
        ("max_seconds", "max_seconds", 0),
        ("max_stage_seconds", "stage_timeout_seconds", 0),
        ("max_idle_seconds", "idle_timeout_seconds", 0),
        ("max_tool_seconds", "tool_timeout_seconds", 0),
        ("no_progress_limit", "no_progress_batches", 0),
    ):
        if getattr(args, argument, None) is None:
            limits[field] = value
    if getattr(args, "max_iterations", None) is None and getattr(args, "legacy_iteration_ceiling", None) is None:
        limits["iteration_ceiling"] = None
    checkpoints = configured.setdefault("milestone_checkpoints", {})
    if getattr(args, "max_milestone_seconds", None) is None:
        checkpoints["max_seconds"] = 0
    if getattr(args, "max_milestone_replans", None) is None:
        checkpoints["max_replans"] = None
    enforce_fresh_runner_role_models(configured["roles"], complete=True)
    settings.clear()
    settings.update(configured)
    return settings
