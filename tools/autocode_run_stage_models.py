"""Change the model and reasoning level a stage runs for one started run (owner request 2026-11-10).

A new task takes the person's saved stage choices (autocode_stage_choices); a task already running
keeps the routes it started with, so changing ``autocode stages`` never reaches a chat that has
started. This module lets the person change that chat's own routes, one stage at a time, between
stages:

- ``offer`` is the status view's ``stage_models``: whether the run's models can be changed now, why
  not, and the read-only command that lists them (``autocode stages list --run-dir RUN --json``);
- ``view`` is that list: the run's current route for each stage, the models its backend offers and
  the ``set`` argument array a client fills, ``--stage-model ROLE MODEL EFFORT`` on the run;
- ``refusal`` and ``effort`` are what the ``--stage-model`` action (autocode_action_stage_model)
  checks before it saves the route as a recorded ``route_assignment`` (autocode_quota_route.assign).

A stage may also move to another connected tool (#4445): the owner moved the default stage models from
Kilo to Claude Code and Codex and asked that runs in flight follow, and a saved run offered only its own
tool's models, so the only way was to drop 18 hours of work and start again. On a run on the facade
engine, the list offers each other signed-in tool's models too, spelled ``TOOL:MODEL`` (the quota answer's
form, ``autocode_role_transport.split_answer``), and ``--stage-model STAGE TOOL:MODEL EFFORT`` saves the
binding a launch's ``--role-transport`` would, checked by the same launch checks
(``autocode_route_tool.bind``). On Codex-engine runs, only stages already bound to a facade tool may move to another tool.

A change is saved only between stages: never while a stage attempt or runner check is open, and
never while the run is RUNNING (the run lock also refuses a second writer then). The next launch
of that stage uses the new route on a fresh session. Nothing here launches a model.

Layer: domain helper over saved run state and autocode_stage_choices. It never imports the runner.
"""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_attempt_ledger as attempt_ledger
    from . import autocode_route_backend as route_backend
    from . import autocode_stage_activity as stage_activity
except ImportError:
    import autocode_attempt_ledger as attempt_ledger
    import autocode_route_backend as route_backend
    import autocode_stage_activity as stage_activity

FLAG = "--stage-model"
VIA = "stage_models"
BUSY = "This chat's current work is unresolved. Its models cannot be changed yet."
WORKING = "A stage is working. Pause the chat, or wait until it asks you something, to change its models."
RETAINED = "The last stage attempt still needs recovery. Its models cannot be changed yet."
NO_ROUTES = "This run has no saved routes yet; its models are chosen when it starts."
CHECK_UNCERTAIN = "A previous check has not been confirmed stopped. Models cannot be changed while this run is paused."
CODEX_KEEPS = "A run on the Codex engine keeps its own tool; its stages can change model, not tool."


def _choices():
    try:
        from . import autocode_stage_choices as stage_choices
    except ImportError:
        import autocode_stage_choices as stage_choices
    return stage_choices


def _second_vendor():
    try:
        from . import autocode_second_vendor as second_vendor
    except ImportError:
        import autocode_second_vendor as second_vendor
    return second_vendor


def _role_transport():
    try:
        from . import autocode_role_transport as role_transport
    except ImportError:
        import autocode_role_transport as role_transport
    return role_transport


def _quota_route():
    try:
        from . import autocode_quota_route as quota_route
    except ImportError:
        import autocode_quota_route as quota_route
    return quota_route


def backend(settings: dict) -> str:
    """The stage-choice backend a started run runs on, as a new run's choices are keyed (native_invocation)."""
    return route_backend.provider(settings)


def routes(state: RunState) -> dict:
    """``{role: {"model", "effort"}}`` for each stage a person chooses that the run has a route for."""
    saved = (state.get("settings") or {}).get("roles") or {}
    found = {}
    for role in _choices().ORDER:
        route = saved.get(role)
        if isinstance(route, dict) and isinstance(route.get("model"), str) and route["model"]:
            found[role] = {"model": route["model"], "effort": route.get("reasoning_effort")}
    return found


def busy(state: RunState, *, liveness=None) -> str | None:
    """Why the run's models cannot be changed now, or None when it is between stages."""
    if not routes(state):
        return NO_ROUTES
    if state.get("status") == "PAUSED_VERIFICATION_UNCERTAIN" and state.get("active_runner_check"):
        return CHECK_UNCERTAIN
    if state.get("status") == "RUNNING" or state.get("active_stage") or state.get("active_runner_check"):
        active = state.get("active_stage")
        if isinstance(active, dict) and active and attempt_ledger.running_stage(state) is None:
            return RETAINED
        if stage_activity.working_stage(state, liveness) is not None:
            return WORKING
        return BUSY
    return None


def offer(state: RunState, *, run_dir=None, liveness=None) -> dict | None:
    """The status view's ``stage_models``; None for a view with no run directory or a run with no routes."""
    if run_dir is None or not routes(state):
        return None
    reason = busy(state, liveness=liveness)
    return {
        "changeable": reason is None,
        "reason": reason,
        "next_command": ["stages", "list", "--run-dir", str(run_dir), "--json"],
    }


def view(state: RunState, run_dir, workspace, *, resolve=None, discover=None, which=None, environ=None) -> dict:
    """The run's stage list: autocode_stage_choices.run_view, with the run and whether it can change now.

    Each stage's options include the other signed-in tools' models (``others``), spelled ``TOOL:MODEL``.
    """
    settings = state.get("settings") or {}
    where = ["--run-dir", str(run_dir), "--workspace", str(workspace)]
    tools, tools_stop = others(settings, workspace, resolve=resolve, discover=discover, which=which, environ=environ)
    listed = _choices().run_view(
        backend(settings),
        routes(state),
        lambda role: [*where, FLAG, role, "MODEL", "EFFORT"],
        workspace,
        resolve=resolve,
        discover=discover,
        backends={role: route_backend.provider(state.get("settings"), role) for role in routes(state)},
        others=tools,
        facade_engine=tools_stop is None,
        facade_roles={role for role in routes(state) if _quota_route().engine(settings, role) == "opencode"},
    )
    if settings.get("engine") == "codex":
        for stage in listed["stages"]:
            if stage["tool"] != "codex":
                stage["options"] = [option for option in stage["options"] if option["tool"] != "codex"]
    reason = busy(state)
    return {**listed, "run_dir": str(run_dir), "changeable": reason is None, "reason": reason, "tools_stop": tools_stop}


def tool(settings: dict, role: str) -> str:
    """The tool ``role`` runs on now: its own binding, else the run's (``codex`` on the Codex engine)."""
    return route_backend.provider(settings, role)


def others(settings: dict, workspace, *, resolve=None, discover=None, which=None, environ=None):
    """``([(tool, label, options, stop)], tools_stop)``: each other installed tool a stage of this run may move to.

    Only stages on the facade engine move to another tool; ``tools_stop`` says why when none can.
    A tool that cannot list its models is listed with that reason as its ``stop`` and offers none. The
    test suites switch this off with the second vendor's switch: their fixture runs must never list a real
    tool signed in on the developer's machine.
    """
    if not any(
        _quota_route().engine(settings, role) == "opencode"
        for role in _choices().ORDER
        if role in (settings.get("roles") or {})
    ):
        return [], CODEX_KEEPS
    second_vendor = _second_vendor()
    if (os.environ if environ is None else environ).get(second_vendor.OFF_SWITCH, "").strip().lower() == "off":
        return [], None
    own = "codex" if settings.get("engine") == "codex" else settings.get("provider") or "opencode"
    found = []
    for name, executable in MOVABLE_TOOLS:
        if name == own or not (which or shutil.which)(executable):
            continue
        label = _choices().BACKEND_LABELS.get(name, name)
        try:
            options = _choices().offers(name, workspace, resolve=resolve, discover=discover, facade=True)
            stop = None
        except (RuntimeError, ValueError, OSError) as error:
            options, stop = [], str(error)
        found.append((name, label, options, stop))
    return found, None


# The tools a person may move a started run's stage to, each (provider, executable): the built-in
# signed-in tools a new run may bind with ``--role-transport``, in the second vendors' order.
MOVABLE_TOOLS = (
    ("claude", "claude"),
    ("codex", "codex"),
    ("agy", "agy"),
    ("gemini", "gemini"),
    ("opencode", "opencode"),
    ("kilocode", "kilo"),
)


def split(state: RunState, role: str, model: str) -> tuple[str | None, str]:
    """``(tool, model)`` for ``--stage-model``'s MODEL: ``tool`` only when ``TOOL:MODEL`` names another tool."""
    named, bare = _role_transport().split_answer(model)
    if named is None or named == tool(state.get("settings") or {}, role):
        return None, bare
    return named, bare


def refusal(state: RunState, role: str, model: str, effort: str) -> str | None:
    """Why ``--stage-model ROLE MODEL EFFORT`` cannot be saved on this run, or None.

    The launch rules (engine format, the backend's listing, a checker's independence) are checked by
    the action with the run's own provider; this is what the saved state alone decides.
    """
    current = routes(state)
    if role not in current:
        named = ", ".join(current) or "none"
        return f"This run has no {role} stage to change; its stages are {named}"
    reason = busy(state)
    if reason:
        return reason
    if not model or any(character.isspace() for character in model):
        return "Name the model without spaces"
    moving, model = split(state, role, model)
    if (
        moving is None
        and current[role]["model"] == model
        and current[role]["effort"] == effort_level(effort)
        and not _quota_route().has_stale_inherited_route(state, role)
    ):
        return f"The {_choices().LABELS[role]} already runs {model} at {effort}"
    return None


def effort_level(effort: str) -> str | None:
    """The saved level for a named one: None for the model's own default."""
    return None if effort == _choices().OWN_DEFAULT else effort


def label(role: str) -> str:
    return _choices().LABELS[role]
