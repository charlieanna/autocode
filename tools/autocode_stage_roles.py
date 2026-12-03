"""Which stages plan on a run, which role runs a stage, and which engine a role runs on.

Pure functions of a run's saved settings and attempt records. The planning unit (units/autoplanner) routes and prepares
its stages with them and re-exports them, so ``autocode_planning.role_for`` and the others are the
same functions as before. The stage context (autocode_stage_context) reads them from here: it used to
import the planning unit for them, and the planning unit imports the stage context, which closed an
import cycle. ``enabled`` is whether the run plans jointly (``settings.joint_planning``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_names as names
    from . import autocode_roles as role_names
except ImportError:
    import autocode_names as names
    import autocode_roles as role_names

STAGES = role_names.PLANNING_STAGES
V2_STAGES = role_names.PLANNING_V2_STAGES
V2_STAGE_ROLES = {
    "requirements": "requirements",
    "plan": "planner",
    "plan_revise": "planner",
    "plan_review": "plan_reviewer",
    "plan_finalize": "plan_reviewer",
}


def enabled(state: RunState):
    return bool(state.get("settings", {}).get("joint_planning"))


def is_planning(state: RunState, stage):
    stages = V2_STAGES if role_names.planning_flow(state) == "v2" else STAGES
    return enabled(state) and stage in stages


def role_for(state: RunState, stage):
    if role_names.planning_flow(state) == "v2" and stage in V2_STAGE_ROLES:
        return V2_STAGE_ROLES[stage]
    if is_planning(state, stage) and stage == "requirements_gather":
        return "requirements"
    if is_planning(state, stage) and stage in ("draft_plan", "revise_plan"):
        return "planner"
    return "task_planner" if names.task_planner_stage(stage) else stage


def engine_for(settings, role):
    return settings.get("roles", {}).get(role, {}).get("engine", settings.get("engine", "codex"))


def attempt_route(record) -> str:
    """The role that actually ran a recorded attempt, including before route_role was saved."""
    if not isinstance(record, dict):
        return ""
    identity = record.get("execution_identity")
    for value in (record.get("route_role"), identity.get("role") if isinstance(identity, dict) else None):
        if isinstance(value, str) and value:
            return value
    legacy = record.get("role")
    return names.route(legacy) if isinstance(legacy, str) and legacy else ""
