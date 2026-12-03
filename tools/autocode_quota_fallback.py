"""At a quota stop, move the stopped stage to another signed-in tool by itself (#4465, #4444).

A run's tools are chosen when it starts. When a stage's tool runs out of quota (Codex's "You've hit your
usage limit", a Claude subscription's weekly cap) and no other model on that tool can take the stage
(``autocode_route_pool`` tiers 1 to 3, which share the dead account), the run used to stop and ask the
person to type ``TOOL:MODEL``. That is routing, AutoCode's own machinery (AGENTS.md, "What a person is
asked"), and the answer is already decided: the owner's default stage models (2026-12-02) name the order in
which signed-in tools check a run (``autocode_second_vendor.SECOND_VENDORS``), and each tool's own default
model for the stage (``DEFAULT_MODELS``).

``candidates`` lists, for the stopped role, the other tools in that order: for a checking stage (Plan
Reviewer, Tester, Completion Reviewer) the run's second vendors and then the run's own tool, for any other
stage the run's own tool and then its second vendors. A tool is taken only when it is installed, passes the
same sign-in and billing checks a launch runs (``autocode_route_tool.bind``, no model call), has a model for
the stage, and keeps every independence rule (``route_pool``'s assignment check). The first that does is
returned as a route-pool plan whose step carries the tool binding; ``autocode_route_recovery`` applies it
through ``quota_route.assign`` with ``actor="runner"``, so the switch is the same ``route_assignment`` record
a person's answer makes, and the report shows it.

Only a quota stop moves a stage to another tool, as the person's own answer may; a tool that already ran out
in this run is not taken again. ``--single-model`` and ``--no-auto-select`` still keep every stage where it is.

Layer: runtime helper over the provider facades; imports no controller module.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_providers as providers
    from . import autocode_quota_route as quota_route
    from . import autocode_route_tool as route_tool
    from . import autocode_second_vendor as second_vendor
except ImportError:
    import autocode_providers as providers
    import autocode_quota_route as quota_route
    import autocode_route_tool as route_tool
    import autocode_second_vendor as second_vendor

TIER = "other_signed_in_tool"


def _order(run_tool: str, role: str) -> list[str]:
    """The tools that may take ``role`` of a run on ``run_tool``, most preferred first."""
    vendors = [name for name, _executable in second_vendor.SECOND_VENDORS.get(run_tool, ())]
    ordered = [*vendors, run_tool] if role in second_vendor.CHECKERS else [run_tool, *vendors]
    seen: list[str] = []
    for name in ordered:
        if name and name not in seen:
            seen.append(name)
    return seen


def _executable(name: str) -> str:
    for run_tool_vendors in second_vendor.SECOND_VENDORS.values():
        for vendor, executable in run_tool_vendors:
            if vendor == name:
                return executable
    return name


def spent_tools(state: RunState, role_tool: str) -> set[str]:
    """Tools a quota stop already moved a stage away from in this run, and the stopped role's own tool."""
    spent = {role_tool}
    for event in state.get("user_events") or []:
        if (
            isinstance(event, dict)
            and event.get("kind") == quota_route.KIND
            and event.get("pause_status") == quota_route.QUOTA_STATUS
            and isinstance(event.get("tool"), dict)
            and event["tool"].get("from")
        ):
            spent.add(event["tool"]["from"])
    return spent


def candidates(
    settings: dict,
    role: str,
    *,
    spent: set[str],
    which: Callable[[str], str | None] | None = None,
    resolve=None,
) -> list[dict]:
    """``{"tool", "model", "facade"}`` for each tool that could take ``role``, in the decided order.

    Pure but for ``which`` and ``resolve``: it checks installation and the tool's model for the stage,
    not its sign-in (``choose`` does, with the launch's own checks).
    """
    which = which or shutil.which
    resolve = resolve or providers.resolve
    if settings.get("engine") != "opencode":
        return []  # Only a run on the facade engine binds stages to tools; Codex-engine runs keep theirs.
    run_tool = settings.get("provider") or "opencode"
    rows = []
    for name in _order(run_tool, role):
        if name in spent or not which(_executable(name)):
            continue
        try:
            facade = resolve(name)
        except (ValueError, RuntimeError, OSError):
            continue
        if not getattr(facade, "CONFIGURED", False) and name != run_tool:
            continue
        lookup = "task_planner" if role in ("resolver", "stuck_investigator") else role
        model = (getattr(facade, "DEFAULT_MODELS", None) or {}).get(lookup)
        if not model:
            continue
        rows.append({"tool": name, "model": model, "facade": facade})
    return rows


def choose(
    runtime,
    state: RunState,
    workspace,
    role: str,
    pause_status: str,
    *,
    valid: Callable[[str], bool],
    which: Callable[[str], str | None] | None = None,
    resolve=None,
) -> dict | None:
    """The first signed-in tool that can take the quota-stopped ``role``: ``{"tool", "model", "binding"}``.

    ``valid(model)`` is the route pool's own independence and history check for the role on that model.
    """
    if pause_status != quota_route.QUOTA_STATUS:
        return None
    settings = state.get("settings") or {}
    if settings.get("single_model_mode") or settings.get("auto_select_disabled"):
        return None
    # The test suites' fixture tools stand in for the run's own tool: a real tool signed in on the
    # developer's machine must never take a fixture run's stage (as for the second vendor).
    if os.environ.get(second_vendor.OFF_SWITCH, "").strip().lower() == "off":
        return None
    if role not in (settings.get("roles") or {}):
        return None
    resolve = resolve or providers.resolve
    own = route_tool.current_tool(settings, role)
    fallback = getattr(runtime, "opencode", None)
    for row in candidates(settings, role, spent=spent_tools(state, own), which=which, resolve=resolve):
        if not valid(row["model"]):
            continue
        try:
            if row["tool"] != (settings.get("provider") or "opencode"):
                second_vendor.signed_in(row["facade"], {role: row["model"]}, workspace)
            moved = route_tool.bind(
                settings, role, settings["roles"][role], row["tool"], row["model"], fallback, workspace, resolve=resolve
            )
        except Exception:  # noqa: BLE001 - any refusal of a launch check means this tool cannot take it
            continue
        return {"tool": row["tool"], "model": row["model"], "binding": moved["binding"]}
    return None
