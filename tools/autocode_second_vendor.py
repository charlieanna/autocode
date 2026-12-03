"""Checks by a second vendor, chosen at launch from the tools this machine has signed in.

On a run whose every stage would run on one vendor's tool (Claude Code, or Gemini CLI), a model checks
work from its own family: Opus reviews what Sonnet planned, Pro tests what Flash built. When another
vendor's tool is signed in here too, a new run moves its checking stages (the Plan Reviewer, the
Tester and the Completion Reviewer) onto that tool, exactly as ``--role-transport ROLE=TOOL
--ROLE-model MODEL`` would, so a second vendor checks the work without the person learning those flags.

``apply`` decides this once, for a new run, before the run's settings are configured, and records the
decision on ``args._second_vendor``; configuration saves it as ``settings["second_vendor"]``, where the
run's evidence and its report show it. It is decided, never asked:

- a stage keeps its own route when the person chose one: a typed ``--ROLE-model`` or
  ``--ROLE-provider``, a saved stage choice for that backend (``autocode stages``), any
  ``--role-transport``, ``--single-model`` or a replay;
- the second tool must pass its own sign-in check (no model call); when it is installed but cannot
  sign in, one line says why and the run keeps its own vendor for every stage;
- each moved stage takes the second tool's own default model for it, or, where the tool reads its account's
  listing (``checker_models``), the newest checking model that account offers;
- a second tool never replaces a final review with an older model than its own tool builds with: when its
  checking model is behind its own drafting model (``older_than_builder``: Gemini's 2.5 Pro beside its 3.5
  Flash), the Plan Reviewer and the Completion Reviewer stay on the run's own tool and only the Tester moves.
  ``taken`` is that one answer; the launch and ``autocode setup`` both read it.

The hook for another tool: a CONFIGURED provider facade that ``--role-transport`` accepts, with
``DEFAULT_MODELS`` for the checking roles, added to ``SECOND_VENDORS`` under the run tools it may check.
Its sign-in is checked by its own ``login_check(workspace)``, or, for a provider config such as the bundled
``codex.toml``, by the same checks ``--role-transport`` runs before a launch: its version and its billing
route for the moved roles' models. Codex checks a Claude Code or Gemini CLI run through that config. A run
on Codex (``--engine codex``) gets none until ``--role-transport`` binds roles of a Codex-engine run.

Layer: runtime helper over the provider facades; imports nothing above them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from typing import Any

try:
    from . import autocode_providers as providers
    from . import autocode_route_backend as route_backend
    from . import autocode_stage_backend as stage_backend
except ImportError:
    import autocode_providers as providers
    import autocode_route_backend as route_backend
    import autocode_stage_backend as stage_backend

# The stages that check work: each runs on a route role of this name.
CHECKERS = ("plan_reviewer", "tester", "completion")
# The run's own tool -> the tools that may check it, first signed-in one taken, each (provider, executable).
# A Claude Code run is checked by GPT-6.2 Sol on Codex first (owner decision 2026-12-02), then by Google's tools.
SECOND_VENDORS: dict[str, tuple[tuple[str, str], ...]] = {
    "claude": (("codex", "codex"), ("agy", "agy"), ("gemini", "gemini")),
    "agy": (("claude", "claude"), ("codex", "codex")),
    "gemini": (("claude", "claude"), ("codex", "codex")),
    "codex": (("claude", "claude"), ("agy", "agy"), ("gemini", "gemini")),
}
LABELS = {"plan_reviewer": "Plan Reviewer", "tester": "Tester", "completion": "Completion Reviewer"}
# The reviews that approve a plan and a finished task. An older model never takes one from the run's own tool.
FINAL_REVIEWS = ("plan_reviewer", "completion")
# ``off`` keeps every run on its own tool on this host. The test suites set it (tests/__init__.py, the scenario
# driver's fake runs): their fixture tools stand in for the run's own tool, and a real Claude Code, Codex or
# Gemini CLI signed in on the developer's machine must never be handed a fixture run's checks.
OFF_SWITCH = "AUTOCODE_SECOND_VENDOR"


def kept_roles(args, stage_choices_taken=()) -> list[str]:
    """The checking roles whose route the person chose, which a second vendor never takes."""
    pinned = set(getattr(args, "pin_model_role", None) or ())
    kept = []
    for role in CHECKERS:
        if (
            role in stage_choices_taken
            or role in pinned
            or getattr(args, f"{role}_model", None)
            or getattr(args, f"{role}_provider", None)
        ):
            kept.append(role)
    return kept


def taken(facade, moving, listed=None) -> tuple[dict[str, str], dict[str, str]]:
    """The model of each of ``moving`` that ``facade`` takes on an account listing ``listed``, and those it leaves.

    A role is left on the run's own tool, with the model that was refused it, when it is a final review and the
    tool's model for it is older than the model that tool builds with: a weaker reviewer must not replace a
    stronger one. A tool without the two hooks takes every role with its default model, as before.
    """
    models = dict(facade.DEFAULT_MODELS)
    newest = getattr(facade, "checker_models", None)
    if callable(newest):
        models.update(newest(listed))
    roles = {role: models[role] for role in moving if models.get(role)}
    older = getattr(facade, "older_than_builder", None)
    left = {role: roles[role] for role in roles if role in FINAL_REVIEWS and callable(older) and older(roles[role])}
    return {role: model for role, model in roles.items() if role not in left}, left


def decide(
    args,
    run_tool: str | None,
    *,
    stage_choices_taken=(),
    workspace=None,
    which: Callable[[str], str | None] = shutil.which,
    resolve=providers.resolve,
    environ: Mapping[str, str] | None = None,
) -> dict | None:
    """What a new run on ``run_tool`` moves to a second vendor, or None to keep every stage on its own.

    Returns ``{"provider", "label", "roles": {role: model}, "kept", "own", "reason"}`` for the first installed
    tool that signs in and takes a stage (``own``: the final reviews left on the run's tool because the second
    tool's model for them is older than its own builder's), or ``{"provider", "label", "roles": {},
    "unavailable": reason}`` for the first installed one whose sign-in check failed when none signs in.
    Launches no model.
    """
    candidates = SECOND_VENDORS.get(run_tool or "")
    if not candidates or getattr(args, "role_transport", None):
        return None
    if getattr(args, "single_model", None) or getattr(args, "replay_recording", None):
        return None
    if (os.environ if environ is None else environ).get(OFF_SWITCH, "").strip().lower() == "off":
        return None
    kept = kept_roles(args, stage_choices_taken)
    # A Codex run plans jointly only when asked (--joint-planning); without it, it has no Plan Reviewer to move.
    present = [role for role in CHECKERS if role != "plan_reviewer" or run_tool != "codex" or joint(args)]
    moving = [role for role in present if role not in kept]
    if not moving:
        return None
    unavailable: dict[str, Any] | None = None
    attempts: list[dict[str, Any]] = []
    for name, executable in candidates:
        if not which(executable):
            attempts.append({"provider": name, "label": name, "reason": "not installed", "not_installed": True})
            continue
        facade = resolve(name)
        label = getattr(facade, "LABEL", name)
        roles = {role: facade.DEFAULT_MODELS[role] for role in moving if facade.DEFAULT_MODELS.get(role)}
        if not roles:
            continue
        try:
            account = signed_in(facade, roles, workspace)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            reason = str(error).splitlines()[0] if str(error) else type(error).__name__
            timed_out = isinstance(error, subprocess.TimeoutExpired) or "timed out" in reason.lower()
            attempts.append({"provider": name, "label": label, "reason": reason, "timed_out": timed_out})
            unavailable = unavailable or {"provider": name, "label": label, "roles": {}, "unavailable": reason}
            continue
        roles, left = taken(facade, moving, account.get("models"))
        if not roles:
            continue
        own = getattr(resolve(run_tool), "LABEL", run_tool)
        reason = f"{label} is signed in, so a second vendor checks what {own} plans and builds"
        if left:
            stays = " and ".join(LABELS[role] for role in left)
            reason += (
                f"; the {stays} {'stay' if len(left) > 1 else 'stays'} on {own}, because "
                f"{' and '.join(sorted(set(left.values())))} is older than the model {label} builds with"
            )
        return {"provider": name, "label": label, "roles": roles, "kept": kept, "own": list(left), "reason": reason}
    if unavailable is not None:
        unavailable["attempts"] = attempts
    return unavailable


def joint(args) -> bool:
    """Whether a new Codex run plans jointly, as autocode_configure decides it for a new run on that engine."""
    return bool(getattr(args, "joint_planning", False) or getattr(args, "single_model", None))


def signed_in(facade, roles, workspace) -> dict:
    """Raise unless ``facade`` can run ``roles`` here; no model call. Returns what its sign-in check reported.

    A built-in tool has its own ``login_check``, which may report the account's ``models``. A provider config
    is checked as ``--role-transport`` checks it before a launch: its executable and version
    (``local_settings``) and the billing route of each model.
    """
    check = getattr(facade, "login_check", None)
    if callable(check):
        account = check(workspace)
        return account if isinstance(account, dict) else {}
    facade.local_settings(workspace)
    facade.check_subscription_routes({role: {"model": model} for role, model in roles.items()}, workspace)
    return {}


def summary_line(decision: Mapping[str, Any]) -> str:
    """One human-readable line naming the second-vendor checking tool, stages, models and reason (#4383)."""
    provider = str(decision.get("provider") or "")
    tool_label = str(decision.get("label") or stage_backend.LABELS.get(provider, provider))
    raw_roles = decision.get("roles")
    roles: Mapping[str, Any] = raw_roles if isinstance(raw_roles, Mapping) else {}
    stages = ", ".join(f"{LABELS.get(role, role)} ({model})" for role, model in roles.items())
    reason = str(decision.get("reason") or "").strip().rstrip(".")
    base = f"Checks by a second vendor: {tool_label} runs the {stages}."
    return f"{base} {reason}." if reason else base


def project(settings: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Read-only status-view projection of ``settings['second_vendor']``; None when none remains (#4383, #4469)."""
    if not isinstance(settings, Mapping):
        return None
    raw = settings.get("second_vendor")
    if not isinstance(raw, Mapping):
        return None
    provider = raw.get("provider")
    roles = raw.get("roles")
    if not isinstance(provider, str) or not provider or not isinstance(roles, Mapping) or not roles:
        return None
    normalized_roles = {str(role): str(model) for role, model in roles.items() if isinstance(role, str) and model}
    current_roles = settings.get("roles")
    if isinstance(current_roles, Mapping) and current_roles:
        active_roles: dict[str, str] = {}
        for role, model in normalized_roles.items():
            route = current_roles.get(role)
            if isinstance(route, Mapping) and route_backend.provider(settings, role) == provider:
                active_roles[role] = str(route.get("model") or model)
        normalized_roles = active_roles
    if not normalized_roles:
        return None
    tool_label = stage_backend.LABELS.get(provider, provider)
    reason = str(raw.get("reason") or "")
    kept = [str(role) for role in raw.get("kept") or () if isinstance(role, str)]
    own = [str(role) for role in raw.get("own") or () if isinstance(role, str)]
    projected: dict[str, Any] = {
        "provider": provider,
        "label": tool_label,
        "roles": normalized_roles,
        "kept": kept,
        "reason": reason,
        "line": summary_line({"provider": provider, "label": tool_label, "roles": normalized_roles, "reason": reason}),
    }
    if own:
        projected["own"] = own
    return projected


def apply(args, run_tool, *, stage_choices_taken=(), workspace=None, say=None, **checks) -> dict | None:
    """Give a new run its second-vendor checks, in place on ``args``, and say so in one line."""
    if getattr(args, "_second_vendor", None) is not None:
        return args._second_vendor
    decision = decide(args, run_tool, stage_choices_taken=stage_choices_taken, workspace=workspace, **checks)
    if decision is None:
        return None
    if decision.get("unavailable"):
        if say is not None:
            say(f"{decision['label']} is installed but cannot check this run: {decision['unavailable']}")
        return None
    args.role_transport = [f"{role}={decision['provider']}" for role in decision["roles"]]
    for role, model in decision["roles"].items():
        setattr(args, f"{role}_model", model)
    args._second_vendor = decision
    if say is not None:
        say(summary_line(decision))
    return decision
