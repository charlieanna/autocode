"""Explicit new-run transport selection; immutable role facades, no controller imports.

configure writes only existing settings.roles[].engine/provider/model and
settings.transport_identities["role:<role>"]. validate/entry, configured, groups,
adapter, report_reader and session_adapter read those bindings. The existing
controller owns sessions per role; this module never writes a shared session.
No new top-level run-state key or alternative screen/role naming table is added.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import copy
import re

try:
    from . import autocode_providers as providers
    from . import autocode_route_backend as route_backend
    from . import autocode_tool_update as tool_update
    from . import autocode_transport_difference as difference
    from . import autocode_util as util
except ImportError:
    import autocode_providers as providers
    import autocode_route_backend as route_backend
    import autocode_tool_update as tool_update
    import autocode_transport_difference as difference
    import autocode_util as util


PREFIX = "role:"


def resume_session(state: RunState, role, stage, joint, report_only, supports, requested=None):
    """Only conversational Requirements may reuse a joint-planning session."""
    conversational = stage == "requirements_gather" and (state.get("settings") or {}).get("spec_first")
    if requested:
        return requested
    if not supports or report_only or (joint and not conversational):
        return None
    return (state.get("sessions") or {}).get(role)


DERIVED_ROLES: dict[str, tuple[str, ...]] = {
    "architect": ("plan_reviewer", "task_planner"),
    "acceptance_tester": ("tester",),
    "resolver": ("task_planner",),
    "repair_resolver": ("task_planner", "plan_reviewer"),
    "stuck_investigator": ("plan_reviewer", "task_planner"),
}


def inherit(settings, role, source_role=None):
    """Save an immutable tool identity for a derived role copied mid-run from a source role."""
    if not settings or not isinstance(settings, dict):
        return None
    identities = settings.get("transport_identities")
    if not identities or not isinstance(identities, dict):
        return None
    target_key = PREFIX + str(role)

    routes = settings.get("roles", {})
    route = routes.get(role, {})
    provider = route.get("provider")
    own = "codex" if settings.get("engine") == "codex" else settings.get("provider") or "opencode"
    if provider in (None, "openai", own) or (provider == "opencode" and own == "opencode"):
        # The role runs on the run's own tool, so there is no external identity to copy:
        # a copied one would contradict its route, and `_entry` refuses that pairing.
        identities.pop(target_key, None)
        return None

    sources = (source_role,) if source_role else DERIVED_ROLES.get(role, ())
    for src in sources:
        if not src:
            continue
        src_key = PREFIX + str(src)
        src_identity = identities.get(src_key)
        if src_identity is not None and isinstance(src_identity, dict) and src_identity.get("provider") == provider:
            inherited = copy.deepcopy(src_identity)
            identities[target_key] = inherited
            return inherited

    for k, v in identities.items():
        if k.startswith(PREFIX) and isinstance(v, dict) and v.get("provider") == provider:
            inherited = copy.deepcopy(v)
            identities[target_key] = inherited
            return inherited

    identities.pop(target_key, None)
    return None


def add_arguments(parser):
    """The two transport inputs; keep the provider flag's existing semantics."""
    parser.add_argument(
        "--provider",
        default=None,
        help="Tool that runs each role for a new run. Default: AUTOCODE_PROVIDER, then default_provider in "
        "~/.config/autocode/config.toml, then opencode. Other names load ~/.config/autocode/providers/<name>.toml",
    )
    parser.add_argument(
        "--role-transport",
        action="append",
        default=[],
        metavar="ROLE=PROVIDER",
        help="New runs only: select an external CLI tool for this role; other roles keep their saved model routes",
    )


# Built-in fixed-argv providers that run through the facade engine (#717, 2026-11-25, 2026-11-29).
FACADE_ENGINES = ("claude", "agy", "gemini")


def engine_provider(args, parser) -> None:
    """Reconcile ``--engine`` with ``--provider`` before a run starts.

    Claude Code, Antigravity CLI (``agy``) and Gemini CLI (``gemini``) are built-in providers on the
    facade engine (#717). Codex is an engine, not a provider config: ``--provider codex`` used to fail
    only after the worktree was created, asking for a TOML file for a tool AutoCode already runs (#2330).
    """
    if args.engine in FACADE_ENGINES:
        if args.provider not in (None, args.engine):
            parser.error(
                f"engine {args.engine} runs the built-in {args.engine} provider; it cannot run --provider {args.provider}"
            )
        args.engine, args.provider = "opencode", args.engine
    elif args.provider == "codex":
        parser.error("codex is an engine, not a provider config: run with --engine codex and no --provider")


def guard(args, state: RunState):
    """Reject a saved binding change before the ordinary configure path mutates anything."""
    settings = state.get("settings")
    selected = getattr(args, "role_transport", None)
    if selected and (settings or state.get("sessions") or state.get("history")):
        raise ValueError(
            "--role-transport is only available when starting a new run; to move a started run's stage to "
            "another connected tool, use --stage-model STAGE TOOL:MODEL EFFORT between stages"
        )
    if selected and getattr(args, "replay_recording", None):
        raise ValueError("--role-transport cannot combine with recorded replay")
    if enabled(settings) and getattr(args, "accept_transport_change", False):
        raise ValueError("Mixed-role tool identities are immutable; start a new run after a transport change")


def enabled(settings):
    validate(settings)
    return any(key.startswith(PREFIX) for key in (settings or {}).get("transport_identities", {}))


def _entry(settings, role):
    settings = settings or {}
    identities = settings.get("transport_identities", {})
    route = settings.get("roles", {}).get(role, {})
    key = PREFIX + str(role)
    selected = identities.get(key)
    if selected is None:
        selected = inherit(settings, role)
    if selected is None:
        provider = route.get("provider")
        external_route = (route.get("engine") or settings.get("engine")) == "opencode" and (
            provider not in (None, "opencode", "openai", settings.get("provider"))
            or (provider == "opencode" and settings.get("engine") == "codex")
        )
        if key in identities or external_route:
            raise ValueError(f"Saved external role transport identity is missing for {role}; no fallback")
        return None
    if (
        not isinstance(selected, dict)
        or set(selected) != {"provider", "identity"}
        or not isinstance(selected["provider"], str)
        or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", selected["provider"])
        or selected["provider"] == "openai"
        or (
            selected["provider"] == "opencode"
            and settings.get("engine") != "codex"
            and (settings.get("provider") or "opencode") == "opencode"
        )
        or not valid_identity(selected["identity"], selected["provider"])
        or route.get("provider") != selected["provider"]
        or route.get("engine", settings.get("engine")) != "opencode"
    ):
        raise ValueError("Saved role transport does not match its immutable route")
    return selected


def _sha256_field(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def valid_identity(identity, provider):
    """A facade's own identity contract, not model authority.

    Every facade records ``engine`` (its name), an integer ``identity_version``, its executable and an
    optional version string. Version 1 (a configured command tool, the direct connection) carries its
    config's ``config_sha256``, and a command tool its ``config_path``; version 2 (the built-in claude
    provider) carries ``launch_policy_sha256``, or for ``opencode`` its configuration hash maps. Any other
    shape is refused: a saved binding never falls back to another tool.
    """
    if not isinstance(identity, dict) or identity.get("engine") != provider:
        return False
    version = identity.get("identity_version")
    if type(version) is not int or version not in (1, 2):
        return False
    if not isinstance(identity.get("executable"), str) or not identity["executable"]:
        return False
    if identity.get("version") is not None and not isinstance(identity["version"], str):
        return False
    if version == 1:
        if "config_path" in identity and (not isinstance(identity["config_path"], str) or not identity["config_path"]):
            return False
        return _sha256_field(identity.get("config_sha256"))
    if provider == "opencode":
        return isinstance(identity.get("config_hashes"), dict) and isinstance(
            identity.get("environment_config_hashes"), dict
        )
    return _sha256_field(identity.get("launch_policy_sha256"))


def validate(settings):
    if settings is None:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError("Saved role transport settings are malformed")
    identities = settings.get("transport_identities", {})
    routes = settings.get("roles", {})
    if not isinstance(identities, dict) or not isinstance(routes, dict):
        raise ValueError("Saved role transport record is malformed")
    for key in identities:
        if not isinstance(key, str):
            raise ValueError("Saved role transport identity name is malformed")
        if key.startswith(PREFIX) and key[len(PREFIX) :] not in routes:
            raise ValueError("Saved role transport names an unknown role")
    for role, route in routes.items():
        if not isinstance(route, dict):
            raise ValueError("Saved role route is malformed")
        _entry(settings, role)


def entry(settings, role):
    # Validate every selection before choosing one, even when its own marker is absent.
    validate(settings)
    return _entry(settings, role)


def configured(settings, role, fallback=False):
    """Recognize role overrides and the saved whole-run provider without loading a live facade."""
    selected = entry(settings, role)
    if selected is not None:
        return selected["provider"] != "opencode"
    if fallback:
        return True
    settings = settings or {}
    route = settings.get("roles", {}).get(role, {})
    provider = route.get("provider") or settings.get("provider")
    identity = settings.get("transport_identities", {}).get("opencode", settings.get("transport_identity"))
    return (
        route.get("engine", settings.get("engine")) == "opencode"
        and provider not in (None, "opencode", "openai")
        and valid_identity(identity, provider)
    )


def configure(settings, args, workspace):
    requested = getattr(args, "role_transport", None) or ()
    if not requested:
        return
    if settings.get("engine") not in ("opencode", "codex"):
        raise ValueError("--role-transport binds roles of an OpenCode-engine or Codex-engine run")
    # A Codex-engine run's own tool is Codex: its other roles keep Codex's native transport, and a bound role
    # runs on the facade engine through its own tool, as in an OpenCode-engine run.
    base = "codex" if settings.get("engine") == "codex" else settings.get("provider") or "opencode"
    if settings.get("replay_recording") or getattr(args, "single_model", None):
        raise ValueError("--role-transport cannot combine with replay or --single-model")
    parsed = route_backend.requested(requested)
    for role, name in parsed.items():
        if role not in settings["roles"]:
            raise ValueError("--role-transport needs an existing role named exactly once")
        if name == base:
            raise ValueError(f"--role-transport {role}={name} names the run's own tool; every role runs there already")
        if not getattr(args, f"{role}_model", None):
            raise ValueError(f"--role-transport {role} requires an explicit --{role.replace('_', '-')}-model")
    # Validate all selections before changing any route. Never infer a provider from a model name.
    bindings = {}
    for role, name in parsed.items():
        facade = providers.resolve(name)
        if not getattr(facade, "CONFIGURED", False):
            raise ValueError("--role-transport selects a tool with its own identity; OpenCode roles keep their route")
        existing = entry(settings, role)
        if existing is not None:
            if existing["provider"] != name:
                raise ValueError("Role transport is already bound")
            continue
        explicit_model = getattr(args, f"{role}_model")
        route = {**settings["roles"][role], "engine": "opencode", "provider": name, "model": explicit_model}
        facade.check_models({role: route}, workspace)
        facade.check_subscription_routes({role: route}, workspace)
        bindings[role] = (route, {"provider": name, "identity": copy.deepcopy(facade.local_settings(workspace))})
    for role, (route, binding) in bindings.items():
        settings["roles"][role].update(engine="opencode", provider=binding["provider"], model=route["model"])
        settings.setdefault("transport_identities", {})[PREFIX + role] = binding


TOOL_ANSWER = re.compile(r"([a-z][a-z0-9_]{0,62}):(\S+)")


def split_answer(model):
    """(tool, model) from a model question's answer ``TOOL:MODEL``, or (None, model).

    A tool name has no ``/`` and no ``:``, so OpenCode identifiers (``openrouter/x:free``) and Codex's
    bare names are never read as one. Whether the tool is connected is checked when it is resolved.
    """
    found = TOOL_ANSWER.fullmatch(model) if isinstance(model, str) else None
    return (found.group(1), found.group(2)) if found else (None, model)


def rebind(settings, role, provider, identity):
    """Move one saved role to ``provider`` (owner decision 2026-11-16; #4445).

    The run's tools are otherwise fixed once it starts (``guard``). Here a quota stop moved the role, or the
    person named a model on another connected tool for it between stages (``--stage-model STAGE
    TOOL:MODEL EFFORT``), so this writes the same binding ``configure``
    writes at launch: the role's route on the facade engine and its tool identity, or neither when the
    role returns to the run's own tool. No other role's binding changes.
    """
    route = settings["roles"][role]
    key = PREFIX + str(role)
    identities = settings.setdefault("transport_identities", {})
    if provider == ("codex" if settings.get("engine") == "codex" else settings.get("provider") or "opencode"):
        if settings.get("provider"):
            route["provider"] = settings["provider"]
        else:
            route.pop("provider", None)
        identities.pop(key, None)
    else:
        route.update(engine="opencode", provider=provider)
        identities[key] = {"provider": provider, "identity": copy.deepcopy(identity)}
    validate(settings)


def adapter(settings, role, fallback, workspace=None):
    selected = entry(settings, role)
    if selected is None:
        return fallback
    facade = providers.resolve(selected["provider"])
    if not getattr(facade, "CONFIGURED", False) and selected["provider"] != "opencode":
        raise ValueError("Saved role transport requires its configured tool; no fallback")
    if workspace is not None:
        current = facade.local_settings(workspace)
        if facade.transport_drift(current, selected["identity"]) and not tool_update.adopt(
            settings, selected["identity"], current, binding=PREFIX + str(role)
        ):
            base = f"The saved {role} tool identity changed; no fallback"
            raise util.Paused("PAUSED_TRANSPORT_CHANGED", difference.reason(base, current, selected["identity"]))
    return facade


def groups(settings, fallback, workspace=None):
    """Yield separate role sets; an external catalogue never chooses an OpenCode role."""
    validate(settings)
    default_roles = {}
    for role, route in settings.get("roles", {}).items():
        if route.get("engine", settings.get("engine")) != "opencode":
            continue
        selected = entry(settings, role)
        if selected is None:
            default_roles[role] = route
        else:
            yield adapter(settings, role, fallback, workspace), {role: route}, selected["identity"]
    if default_roles:
        identities = settings.get("transport_identities", {})
        yield fallback, default_roles, identities.get("opencode", settings.get("transport_identity"))


def check_models(settings, fallback, workspace, inventory=None):
    """Validate admission in each concrete catalogue; the invocation cache owns only its default."""
    for facade, routes, _identity in groups(settings, fallback, workspace):
        if inventory is not None and facade is fallback:
            inventory.check_models(routes)
        else:
            facade.check_models(routes, workspace)


def check_subscription_routes(settings, fallback, workspace):
    """Check each concrete tool's auth route without widening its model authority."""
    for facade, routes, _identity in groups(settings, fallback, workspace):
        facade.check_subscription_routes(routes, workspace)


def report_reader(state: RunState | None, record, fallback, workspace):
    """Use the completed stage's saved role, including during public reconciliation."""
    settings = (state or {}).get("settings")
    role = record.get("route_role", record.get("role"))
    return adapter(settings, role, fallback, workspace).final_report


def session_adapter(state: RunState, role, fallback, workspace):
    """Resolve the immutable stage facade and its own session capability together."""
    facade = adapter(state["settings"], role, fallback, workspace)
    return facade, getattr(facade, "SUPPORTS_SESSIONS", True)
