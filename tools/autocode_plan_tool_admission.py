"""Admit the plan's commands to the tool boundary before the person approves the plan (#4015).

A contained stage (a Kilo or OpenCode Builder, Tester or other code stage in the kernel tool boundary)
admits the plan's commands when it launches: ``autocode_toolchain.discover`` selects a read-only runtime
for each command's program (past a leading ``env`` and ``NAME=value`` assignments) and refuses a program
it has no rule for (``uv``, ``make``, ``bundle``), cannot find or cannot qualify. That launch came only
after approval, so a plan that ran ``uv run pytest`` was approved and
then paused ``PAUSED_TOOL_CONTAINMENT`` before its first stage, and resuming paused again: the approved
commands could not change.

The same decision is taken here, without a model and before the plan is shown for approval: ``defect``
runs ``discover`` over each criterion's commands, as the launch takes them
(``autocode_verification_plan.commands``), and turns a refusal into a ``plan_defect`` question naming
those criteria. ``autocode_plan_defects`` then asks the Planner to correct the plan, once per round of
the person's input, and only a repeated refusal reaches the person, where the test environment is
theirs to decide. The launch still rediscovers its tools; this grants no boundary.

A plan approved before this check existed, or one whose admission changed after approval, is reopened the
same way when the run next reaches a stage (``reopen``, from autocode_completion_result.before_review,
which both dispatch paths call before a launch): AutoCode records the same correction, the approval
returns to draft as plan feedback would return it, and the Planner corrects the plan, which the person
then approves. A second refusal in the same round leaves the launch's pause, which names the program.

A run with no contained code stage (Claude Code, Codex, a configured command tool, or the person's saved
``--allow-uncontained-tools``) is not checked, and neither is a boundary that refuses even with no plan
command: that is the host's setup, not the plan's, and the launch reports it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contract_identity
    from . import autocode_plan_defects as plan_defects
    from . import autocode_planning_cycle as planning_cycle
    from . import autocode_role_transport as role_transport
    from . import autocode_roles as roles
    from . import autocode_run_status as run_status
    from . import autocode_runner_check as runner_check
    from . import autocode_stage_roles as stage_roles
    from . import autocode_test_environment as test_environment
    from . import autocode_tool_admission as tool_admission
    from . import autocode_toolchain as toolchain
    from . import autocode_verification_plan as verification_plan
except ImportError:
    import autocode_contract_identity as contract_identity
    import autocode_plan_defects as plan_defects
    import autocode_planning_cycle as planning_cycle
    import autocode_role_transport as role_transport
    import autocode_roles as roles
    import autocode_run_status as run_status
    import autocode_runner_check as runner_check
    import autocode_stage_roles as stage_roles
    import autocode_test_environment as test_environment
    import autocode_tool_admission as tool_admission
    import autocode_toolchain as toolchain
    import autocode_verification_plan as verification_plan

QUESTION_ID = "plan-tool-boundary"
# The stages that run the plan's commands after approval; the Builder writes, the others read.
CODE_ROLES = {"builder": True, "tester": False, "acceptance_tester": True, "completion": False}
ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)
# Discovery reads each runtime's loader files (seconds on macOS) and ``reopen`` asks before every launch: one
# answer per workspace, commands and PATH for this process. The launch itself still discovers afresh.
_ANSWERS: dict[tuple, list[tuple[str, str, str]]] = {}


def contained(settings) -> bool:
    """Whether a code stage of this run launches in the kernel tool boundary, by the launch's own rule."""
    settings = settings or {}
    for role, allow_write in CODE_ROLES.items():
        engine = stage_roles.engine_for(settings, role)
        if engine != "opencode":
            continue
        try:
            # None is the run's default OpenCode or Kilo tool: both launch a code stage in the boundary.
            adapter = role_transport.adapter(settings, role, None)
        except ERRORS:
            continue  # a saved transport the launch itself refuses; not this check's to report
        policy = tool_admission.shell_policy(
            engine=engine, adapter=adapter, planning=False, allow_write=allow_write, settings=settings
        )
        if policy.kernel_shell:
            return True
    return False


def refusals(workspace, body, environment=None) -> list[tuple[str, str, str]]:
    """(criterion id, command, refusal) for each criterion command the boundary does not admit."""
    environment = tool_admission.environment() if environment is None else environment
    rows = _criterion_commands(body)
    key = (str(workspace), tuple(rows), environment.get("PATH", ""))
    if key not in _ANSWERS:
        runner_check.report_progress("Checking planned tool commands", phase="plan_tool_admission")
        _ANSWERS[key] = _refused(workspace, rows, environment)
    return list(_ANSWERS[key])


def _refused(workspace, rows, environment):
    try:
        # One discovery of every command, as the launch makes it; only a refusal needs each command alone.
        toolchain.discover(workspace, [command for _ident, command in rows], environment)
        return []
    except ERRORS:
        pass
    try:
        toolchain.discover(workspace, (), environment)
    except ERRORS:
        return []  # the boundary refuses with no plan command: the host's setup, reported at launch
    # The boundary admits no command at all, so a command it refuses alone is refused for its own program,
    # whichever rule refuses it: an unsupported or missing program, or one it cannot qualify (a pytest
    # launcher not paired with its interpreter). Observed, not listed.
    found = []
    for ident, command in rows:
        try:
            toolchain.discover(workspace, [command], environment)
        except ERRORS as error:
            found.append((ident, command, str(error)))
    return found


def main_checkout_programs(workspace, found) -> dict[str, str]:
    """Each refused relative program the task's main checkout has, as the absolute path the boundary admits.

    A linked task worktree has no ignored ``.venv``, ``venv`` or ``node_modules``, so ``.venv/bin/python`` is
    unavailable there, while the same program in the main checkout is admitted by its absolute path. The
    regression proof reads that answer (``autocode_test_environment.dependency_roots``); the Planner, who
    cannot see the main checkout from the worktree, is told it, so its correction can name a program that
    exists. This only names the path: the boundary still admits or refuses it as it does any other.
    """
    roots = test_environment.dependency_roots(workspace)[1:]
    names: dict[str, str] = {}
    for _ident, command, _error in found:
        try:
            words = toolchain.program_words(command)
        except ValueError:
            continue
        name = words[0] if words else ""
        if not name or Path(name).is_absolute() or "/" not in name or name in names:
            continue
        for root in roots:
            candidate = root / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                names[name] = str(candidate)
                break
    return names


def question(found, workspace=None) -> dict:
    ids = list(dict.fromkeys(ident for ident, _command, _error in found))
    commands = list(dict.fromkeys(f"`{command}`" for _ident, command, _error in found))
    errors = list(dict.fromkeys(error for _ident, _command, error in found))
    programs = main_checkout_programs(workspace, found) if workspace else {}
    where = "".join(
        f" `{name}` is not in this task's worktree, which has no ignored installed environment; the project's own "
        f"is `{path}`, which the boundary admits by that absolute path."
        for name, path in programs.items()
    )
    missing = all("does not exist in this run's workspace" in error for _ident, _command, error in found)
    return {
        "id": QUESTION_ID,
        "kind": "plan_defect",
        "category": "permission",
        "delegable": False,
        "convention_ref": "",
        "question": (
            f"{', '.join(ids)} {'runs' if len(ids) == 1 else 'run'} {', '.join(commands)}, whose program is not in "
            f"this run's workspace.{where} Which command runs these checks with a program that exists there?"
            if missing
            else f"{', '.join(ids)} {'runs' if len(ids) == 1 else 'run'} {', '.join(commands)}, which this run's "
            f"tool boundary does not admit.{where} Which command runs these checks with a program it admits?"
        ),
        "why": (
            " ".join(errors) + " AutoCode checked this before approval with the same admission the contained "
            "Builder and Tester apply at launch, so the plan as written would pause before its first stage."
        ),
        "options": [
            "Run these checks with a program the tool boundary admits",
            "Prepare the project's test environment so its tests run with an admitted program",
        ],
        "proposed_default": "Run these checks with a program the tool boundary admits",
    }


def _criterion_commands(body) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for row in (body or {}).get("acceptance_criteria") or []:
        if not isinstance(row, dict) or row.get("human_review"):
            continue
        try:
            rows.extend(
                (str(row.get("id", "")), command)
                for command in verification_plan.commands(row.get("verification_method", ""))
            )
        except ValueError:
            continue  # the plan check owns a method it cannot read
    return rows


def missing_programs(workspace, body) -> list[tuple[str, str, str]]:
    """(criterion id, command, reason) for each relative program the main checkout has and ``workspace`` lacks.

    Every engine runs the plan's commands in the run's own workspace, contained or not. A task worktree is a
    fresh checkout without the person's ignored environment, so ``.venv/bin/python`` the person's folder has is
    not there, and every stage that runs it fails (#4424). Observed, not guessed: the program is an executable
    in the main checkout (``main_checkout_programs``) and is not one in the workspace the stages run in. A
    program the plan itself adds (``./scripts/check.sh``) is in neither before the Builder, so it is never
    questioned. The Planner is told the main checkout's path and corrects the plan.
    """
    root = Path(workspace)
    rows = []
    for ident, command in _criterion_commands(body):
        try:
            words = toolchain.program_words(command)
        except ValueError:
            continue
        name = words[0] if words else ""
        if not name or "/" not in name or Path(name).is_absolute():
            continue
        candidate = root / name
        if not (candidate.is_file() and os.access(candidate, os.X_OK)):
            rows.append((ident, command, f"`{name}` does not exist in this run's workspace {root}"))
    if not rows:
        return []
    elsewhere = main_checkout_programs(workspace, rows)
    return [row for row in rows if toolchain.program_words(row[1])[0] in elsewhere]


def defect(state: RunState, body):
    """The plan-defect question for criterion commands the run's stages could not start, or None.

    A contained run checks every command with the boundary's own admission. Any other run checks what it can
    observe without one: a relative program that is not in the run's workspace (#4424).
    """
    workspace = state.get("workspace")
    if not workspace or not Path(workspace).is_dir():
        return None
    found = refusals(workspace, body) if contained(state.get("settings")) else missing_programs(workspace, body)
    return question(found, workspace) if found else None


def reopen(state: RunState) -> bool:
    """Return an approved plan whose commands the boundary refuses to the Planner; True when it was reopened.

    False, changing nothing, when the plan is not approved, the run has no contained code stage, every
    command is admitted, or AutoCode already asked the Planner to correct a plan this round: the launch
    then pauses, naming the program (autocode_tool_admission.failure).
    """
    contract = state.get("goal_contract") or {}
    body = contract.get("body") or {}
    if contract.get("approval_status") != "approved" or not body:
        return False
    found = defect(state, body)
    if found is None or plan_defects.named_parts(found, body) == []:
        return False
    if plan_defects.settle(state, [found], body, contract_identity.token(contract)):
        return False  # not settled this round: the launch's own pause stands
    try:
        from . import autocode_goals as goals
    except ImportError:
        import autocode_goals as goals
    contract.update(approval_status="draft", approval_event=None)
    goals.invalidate(state, "The approved plan runs a program its stages cannot start (#4015, #4424)")
    planning_cycle.internal_answer_restart(state)
    run_status.running(
        state,
        "DISCOVERING",
        next_stage="requirements" if roles.planning_flow(state) == "v2" else "draft_plan",
        pending_questions=[],
    )
    return True
