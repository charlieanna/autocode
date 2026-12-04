"""Deterministically bind planned Python validation commands to the project's resolved interpreter (#4488).

When a project has a resolved virtualenv Python (in the workspace or its main checkout for a linked worktree),
AutoCode already runs its own proofs with ``autocode_test_environment.run_python``. Rewriting bare ``python`` /
``python3`` and worktree-missing ``.venv/bin/<prog>`` / ``venv/bin/<prog>`` commands at draft install gives
Planner, Plan Reviewer, tool admission and execution the same answer without asking the person or spending an
extra planning round.
"""

from __future__ import annotations

import copy
import os
import re
import shlex
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_brief_literals as brief_literals
    from . import autocode_brief_obligations as brief_obligations
    from . import autocode_plan_tool_admission as plan_tool_admission
    from . import autocode_test_environment as test_environment
    from . import autocode_tool_admission as tool_admission
    from . import autocode_toolchain as toolchain
    from . import autocode_util as util
    from . import autocode_verification_plan as verification_plan
except ImportError:
    import autocode_brief_literals as brief_literals
    import autocode_brief_obligations as brief_obligations
    import autocode_plan_tool_admission as plan_tool_admission
    import autocode_test_environment as test_environment
    import autocode_tool_admission as tool_admission
    import autocode_toolchain as toolchain
    import autocode_util as util
    import autocode_verification_plan as verification_plan

SETTLED_AS = "project_interpreter"
_CMD_LEAD = re.compile(r"^(\s*(?:(?:/usr/bin/env|/bin/env|env)\s+)?(?:[A-Za-z_][A-Za-z0-9_]*=[^$`\\\s]+\s+)*)")


def _path_python(name: str) -> str | None:
    env = tool_admission.environment()
    return shutil.which(name, path=env.get("PATH"))


def _admitted_if_contained(state: RunState, workspace: Path, original: str, candidate: str) -> bool:
    if not plan_tool_admission.contained(state.get("settings")):
        return True
    env = tool_admission.environment()
    try:
        toolchain.discover(workspace, [candidate], env)
        return True
    except plan_tool_admission.ERRORS:
        try:
            toolchain.discover(workspace, [original], env)
        except plan_tool_admission.ERRORS:
            return True  # original was already refused (e.g. missing .venv in worktree)
        return False


def _rewrite_command(
    state: RunState,
    workspace: Path,
    command: str,
    programs: dict[str, str],
    source_literals: set[str],
) -> str:
    try:
        words = toolchain.program_words(command)
    except ValueError:
        return command
    if not words:
        return command
    prog = words[0]
    lookup = prog.removeprefix("./")
    target: str | None = None
    if lookup in ("python", "python3"):
        candidate = programs.get(lookup)
        if (
            candidate
            and test_environment.is_virtualenv_python(candidate)
            and command not in source_literals
            and os.path.abspath(_path_python(lookup) or "") != os.path.abspath(candidate)
        ):
            target = candidate
    elif lookup.startswith((".venv/bin/", "venv/bin/")):
        candidate = programs.get(lookup)
        on_disk = workspace / prog
        if candidate and not (on_disk.is_file() and os.access(on_disk, os.X_OK)):
            target = candidate
    elif prog in programs and command not in source_literals:
        target = programs[prog]
    if not target:
        return command
    lead = _CMD_LEAD.match(command)
    pos = lead.end() if lead else 0
    if command[pos : pos + len(prog)] != prog or (
        pos + len(prog) < len(command) and not command[pos + len(prog)].isspace()
    ):
        return command
    rewritten = command[:pos] + shlex.quote(target) + command[pos + len(prog) :]
    if rewritten == command or not _admitted_if_contained(state, workspace, command, rewritten):
        return command
    return rewritten


def _rewrite_text(
    state: RunState,
    workspace: Path,
    text: str,
    programs: dict[str, str],
    source_literals: set[str],
    *,
    plain_command: bool,
) -> tuple[str, list[tuple[str, str]]]:
    changes: list[tuple[str, str]] = []
    if "`" in text:
        out: list[str] = []
        cursor = 0
        for match in re.finditer(r"`([^`]+)`", text):
            out.append(text[cursor : match.start()])
            raw = match.group(1)
            stripped = raw.strip()
            rewritten = (
                _rewrite_command(state, workspace, stripped, programs, source_literals)
                if verification_plan.executable(stripped)
                else stripped
            )
            if rewritten != stripped:
                changes.append((stripped, rewritten))
                out.append(f"`{rewritten}`")
            else:
                out.append(match.group(0))
            cursor = match.end()
        out.append(text[cursor:])
        return "".join(out), changes
    if not plain_command:
        return text, changes
    try:
        extracted = verification_plan.commands(text)
    except ValueError:
        return text, changes
    if len(extracted) != 1:
        return text, changes
    original = extracted[0]
    rewritten = _rewrite_command(state, workspace, original, programs, source_literals)
    if rewritten == original or original not in text:
        return text, changes
    changes.append((original, rewritten))
    return text.replace(original, rewritten, 1), changes


def rewrite_body(state: RunState, body: dict) -> tuple[dict, list[dict]]:
    """Return ``(rewritten_body, rewrites)`` for a draft contract body."""
    workspace_raw = state.get("workspace")
    if (
        not isinstance(body, dict)
        or not workspace_raw
        or not Path(workspace_raw).is_dir()
        or (state.get("progressive") or {}).get("candidate")
    ):
        return body, []
    workspace = Path(workspace_raw)
    programs = test_environment.resolved_command_programs(state, workspace)
    if not programs:
        return body, []
    source_literals = set(brief_literals.literals([row["text"] for row in brief_obligations.sources(state)]))
    updated = copy.deepcopy(body)
    rewrites: list[dict] = []
    for row in updated.get("acceptance_criteria") or []:
        if not isinstance(row, dict) or not isinstance(row.get("verification_method"), str):
            continue
        new_text, pairs = _rewrite_text(
            state, workspace, row["verification_method"], programs, source_literals, plain_command=True
        )
        if pairs:
            row["verification_method"] = new_text
            for before, after in pairs:
                rewrites.append({"where": f"acceptance_criteria.{row.get('id')}", "before": before, "after": after})
    first = updated.get("initial_task")
    if isinstance(first, dict):
        for field, plain in (("validation_plan", True), ("requirements", False)):
            items = first.get(field)
            if not isinstance(items, list):
                continue
            for idx, item in enumerate(items):
                if not isinstance(item, str):
                    continue
                new_text, pairs = _rewrite_text(state, workspace, item, programs, source_literals, plain_command=plain)
                if pairs:
                    items[idx] = new_text
                    for before, after in pairs:
                        rewrites.append({"where": f"initial_task.{field}[{idx}]", "before": before, "after": after})
    for milestone in updated.get("milestones") or []:
        if not isinstance(milestone, dict) or not isinstance(milestone.get("objective"), str):
            continue
        new_text, pairs = _rewrite_text(
            state, workspace, milestone["objective"], programs, source_literals, plain_command=False
        )
        if pairs:
            milestone["objective"] = new_text
            for before, after in pairs:
                rewrites.append({"where": f"milestones.{milestone.get('id')}", "before": before, "after": after})
    return (updated if rewrites else body), rewrites


def apply(state: RunState, body: dict, *, origin: str) -> dict:
    """Rewrite planned commands to the project's resolved interpreter and record one receipt when changed."""
    updated, rewrites = rewrite_body(state, body)
    if not rewrites:
        return body
    interpreter = test_environment.resolved_project_python(state, state.get("workspace")) or rewrites[0]["after"]
    state.setdefault("user_events", []).append(
        {
            "kind": "technical_decision",
            "actor": "autocode",
            "settled_as": SETTLED_AS,
            "at": util.now(),
            "origin": origin,
            "interpreter": interpreter,
            "rewrites": rewrites,
            "text": f"Run planned Python validation commands with the project's resolved interpreter `{interpreter}`.",
            "reason": "AutoCode resolved the project's dependency-ready interpreter and rewrote planned validation "
            "commands deterministically before plan review.",
        }
    )
    return updated
