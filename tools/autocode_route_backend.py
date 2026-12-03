"""Pure backend identity for saved roles and explicit new-run transport selections.

A role may use a different engine/provider from its run. Model menus, effort discovery,
quota recovery and independence must all read the same identity, never infer it from a model.
"""

from __future__ import annotations

try:
    from . import autocode_names as names
    from . import autocode_stage_roles as stage_roles
except ImportError:
    import autocode_names as names
    import autocode_stage_roles as stage_roles


def provider(settings, role=None):
    """The concrete backend for a role (or the run's default when no role is supplied)."""
    settings = settings or {}
    engine = stage_roles.engine_for(settings, role)
    if engine != "opencode":
        return engine
    named = ((settings.get("roles") or {}).get(role) or {}).get("provider")
    if named == "opencode" and role:
        bound = ((settings.get("transport_identities") or {}).get(f"role:{role}") or {}).get("provider")
        if bound == "opencode":
            return "opencode"
    if named not in (None, "openai", "opencode"):
        return named
    return settings.get("provider") or "opencode"


def requested(items):
    """Normalize --role-transport once, before saved choices or transport configuration."""
    parsed = {}
    for item in items or ():
        if not isinstance(item, str) or item.count("=") != 1:
            raise ValueError("--role-transport requires ROLE=PROVIDER")
        role, name = item.split("=", 1)
        role = names.current_route(role)
        if role in parsed:
            raise ValueError("--role-transport needs an existing role named exactly once")
        parsed[role] = name
    return parsed
