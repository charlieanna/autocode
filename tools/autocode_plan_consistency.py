"""Pre-approval plan consistency, install-boundary, and script-viability checks (#4418).

Catches contradictions before a plan reaches human approval (especially on the fast lane,
where no Plan Reviewer runs):

1. Self-granted package/tool installation commands (``npm install``, ``pip install``, ``uv sync``, ...)
   in verification steps or non-negated clauses of ``permission_boundaries``, ``constraints``,
   ``technical_approach``, or ``accepted_assumptions`` when the user never authorized installation.
2. Internal command-viability contradictions where ``required_behaviors`` or ``constraints``
   requires a command (such as ``npm test``) to pass while ``acceptance_criteria``, ``constraints``,
   or ``permission_boundaries`` states that same command cannot run or is unavailable.
3. Unrunnable ``package.json`` scripts planned as verification commands when the script's
   required subcommand binaries (e.g. ``tsc``, ``vitest``) are absent from ``PATH`` and
   ``node_modules/.bin`` across ``autocode_test_environment.dependency_roots``.
4. Suite and compile checks incorrectly assigned to a human reviewer.

Lower-level domain module: imports stdlib and lower-layer helpers only; never imports
``autocode``, ``autopilot``, ``autocode_goal_lifecycle``, or ``units``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_test_environment as test_environment
    from . import autocode_toolchain as toolchain
    from . import autocode_verification_plan as verification_plan
except ImportError:
    import autocode_test_environment as test_environment
    import autocode_toolchain as toolchain
    import autocode_verification_plan as verification_plan

MODEL_PLAN_ORIGINS = frozenset(
    {"planner_draft", "draft_plan", "revise_plan", "finalize_plan", "plan", "plan_revise", "plan_finalize"}
)

_INSTALL_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(?:"
    r"npm\s+(?:install|ci)"
    r"|pnpm\s+install"
    r"|yarn\s+install"
    r"|bun\s+install"
    r"|pip3?\s+install"
    r"|python(?:\d+(?:\.\d+)*)?\s+-m\s+pip\s+install"
    r"|uv\s+(?:sync|pip\s+install)"
    r"|poetry\s+install"
    r"|bundle\s+install"
    r"|cargo\s+install"
    r"|go\s+install"
    r"|brew\s+install"
    r"|apt(?:-get)?\s+install"
    r")\b",
    re.IGNORECASE,
)

_NEGATION_RE = re.compile(
    r"\b(?:"
    r"no|not|never|nothing|neither|without"
    r"|forbid\w*|prohibit\w*|disallow\w*|ban|banned|bars?|barred"
    r"|cannot|can't|may\s+not|must\s+not|do\s+not|don't|should\s+not|shouldn't|will\s+not|won't"
    r"|avoid\w*|refuse\w*|block\w*|exclude\w*|out\s+of\s+scope"
    r")\b",
    re.IGNORECASE,
)

_CLAUSE_SPLIT_RE = re.compile(r"[;\n]+|(?<=[A-Za-z0-9`'\"])\.\s+(?=[A-Z`])")

_CMD_TOKEN_RE = re.compile(
    r"`([^`\n]+)`|\b("
    r"npm\s+(?:test|run\s+[\w:.-]+)"
    r"|pnpm\s+(?:test|run\s+[\w:.-]+)"
    r"|yarn\s+(?:test|run\s+[\w:.-]+)"
    r"|bun\s+test"
    r"|vitest(?:\s+run)?"
    r"|pytest"
    r"|cargo\s+test"
    r"|go\s+test(?:\s+\./\.\.\.)?"
    r"|make\s+test"
    r")\b",
    re.IGNORECASE,
)

_PASSES_RE = re.compile(
    r"\b(?:pass(?:es)?|succeed(?:s)?|runs?\s+cleanly|tests?\s+run\s+(?:via|with)|all\s+tests\s+pass)\b",
    re.IGNORECASE,
)
_CANNOT_RUN_RE = re.compile(
    r"\b(?:"
    r"cannot\s+(?:be\s+)?(?:run|execute\w*)"
    r"|can't\s+(?:be\s+)?(?:run|execute\w*)"
    r"|is\s+(?:not\s+available|unavailable|unrunnable)"
    r"|unable\s+to\s+(?:run|execute)"
    r"|will\s+not\s+run|won't\s+run"
    r")\b",
    re.IGNORECASE,
)

_SHELL_BUILTINS = frozenset(
    {
        "true",
        "false",
        "echo",
        "printf",
        "test",
        "[",
        "cd",
        "pwd",
        "export",
        "unset",
        "set",
        "exit",
        "return",
        "sh",
        "bash",
        "env",
    }
)
_SCRIPT_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")


def authorized_texts(state: RunState | None) -> list[str]:
    """Collect explicit human request/answer/feedback texts that could authorize package installation."""
    if not isinstance(state, dict):
        return []
    texts: list[str] = []
    task = state.get("task")
    if isinstance(task, str) and task.strip():
        texts.append(task)
    for event in state.get("user_events") or []:
        if not isinstance(event, dict):
            continue
        if event.get("actor") in ("user", "user_cli") or event.get("kind") in (
            "task",
            "brief_feedback",
            "answer",
            "permission_answer",
            "goal_edit",
        ):
            val = event.get("text")
            if isinstance(val, str) and val.strip():
                texts.append(val)
    for ans in (state.get("answers") or {}).values():
        if isinstance(ans, dict):
            val = ans.get("text")
            if isinstance(val, str) and val.strip():
                texts.append(val)
    return texts


def _affirmative_install_match(text: str) -> str | None:
    for clause in _CLAUSE_SPLIT_RE.split(str(text or "")):
        match = _INSTALL_RE.search(clause)
        if match and not _NEGATION_RE.search(clause):
            return match.group(0).strip()
    return None


def _canonical_cmd(raw: str) -> str | None:
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return None
    lower = cleaned.lower()
    for prefix in (
        "npm test",
        "pnpm test",
        "yarn test",
        "bun test",
        "vitest",
        "pytest",
        "cargo test",
        "go test",
        "make test",
    ):
        if lower == prefix or lower.startswith(prefix + " "):
            return prefix
    m = re.match(r"^(npm|pnpm|yarn)\s+run\s+([\w:.-]+)(?:\s|$)", lower)
    if m:
        return f"{m.group(1)} run {m.group(2)}"
    return None


def _extract_cmds_in_clause(clause: str) -> set[str]:
    found: set[str] = set()
    for match in _CMD_TOKEN_RE.finditer(clause):
        token = match.group(1) or match.group(2) or ""
        canon = _canonical_cmd(token)
        if canon:
            found.add(canon)
    return found


def _planned_methods(body: dict[str, Any]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for crit in body.get("acceptance_criteria") or ():
        if isinstance(crit, dict) and not crit.get("human_review"):
            method = str(crit.get("verification_method") or "")
            if method:
                rows.append((f"acceptance_criteria[{crit.get('id', '?')}].verification_method", method))
    first = body.get("initial_task")
    if isinstance(first, dict) and not (first.get("kind") == "none" and body.get("open_blocking_questions")):
        for step in first.get("validation_plan") or ():
            if isinstance(step, str) and step:
                rows.append(("initial_task.validation_plan", step))
    for step in body.get("end_to_end_verification") or ():
        if isinstance(step, str) and step:
            rows.append(("end_to_end_verification", step))
    return rows


def _planned_affected_paths(body: dict[str, Any]) -> set[str]:
    paths: set[str] = set()
    first = body.get("initial_task")
    if isinstance(first, dict):
        for p in first.get("affected_paths") or ():
            if isinstance(p, str) and p.strip():
                paths.add(p.strip().lstrip("./").rstrip("/"))
    for milestone in body.get("milestones") or ():
        if isinstance(milestone, dict):
            for p in milestone.get("affected_paths") or ():
                if isinstance(p, str) and p.strip():
                    paths.add(p.strip().lstrip("./").rstrip("/"))
    return paths


def _created_by_plan(rel_path: str, affected_paths: set[str]) -> bool:
    norm = rel_path.strip().lstrip("./").rstrip("/")
    return any(norm == root or norm.startswith(root + "/") for root in affected_paths if root)


def _parse_pkg_script_invocation(command: str, workspace: Path) -> tuple[Path, str] | None:
    """Return ``(pkg_dir, script_name)`` if ``command`` invokes an npm/pnpm/yarn package.json script."""
    pkg_dir = workspace
    rest = command.strip()
    cd_match = re.match(r"^cd\s+([^\s;&|]+)\s*&&\s*(.+)$", rest)
    if cd_match:
        sub = PurePosixPath(cd_match.group(1).strip("'\""))
        if sub.is_absolute() or ".." in sub.parts:
            return None
        pkg_dir = workspace / Path(*sub.parts)
        rest = cd_match.group(2).strip()
    try:
        words = toolchain.program_words(shlex.split(rest))
    except ValueError:
        return None
    if not words:
        return None
    mgr = PurePosixPath(words[0]).name
    if mgr not in ("npm", "pnpm", "yarn"):
        return None
    args = [w for w in words[1:] if not w.startswith("-")]
    if not args:
        return None
    if args[0] in ("test", "t", "tst"):
        return pkg_dir, "test"
    if args[0] == "run" and len(args) >= 2:
        return pkg_dir, args[1]
    if mgr in ("pnpm", "yarn") and args[0] not in ("install", "add", "remove", "dlx", "exec", "init", " why"):
        return pkg_dir, args[0]
    return None


def _binary_available(prog: str, pkg_dir: Path, workspace: Path, affected: set[str]) -> bool:
    if prog in _SHELL_BUILTINS:
        return True
    if "/" in prog:
        candidate = (pkg_dir / prog).resolve() if not Path(prog).is_absolute() else Path(prog)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return True
        try:
            rel = str(candidate.relative_to(workspace.resolve())).replace("\\", "/")
            if _created_by_plan(rel, affected):
                return True
        except ValueError:
            pass
        return False
    if shutil.which(prog):
        return True
    try:
        rel_pkg = pkg_dir.resolve().relative_to(workspace.resolve())
    except ValueError:
        rel_pkg = Path(".")
    for root in test_environment.dependency_roots(workspace):
        for base in (root / rel_pkg, root):
            bin_path = base / "node_modules" / ".bin" / prog
            if bin_path.is_file() and os.access(bin_path, os.X_OK):
                return True
    return False


def _script_missing_binaries(
    script: str,
    pkg_dir: Path,
    workspace: Path,
    affected: set[str],
    _seen_scripts: set[str],
    scripts_map: dict[str, Any],
) -> list[str]:
    missing: list[str] = []
    for segment in _SCRIPT_SPLIT_RE.split(script):
        segment = segment.strip()
        if not segment:
            continue
        try:
            words = toolchain.program_words(shlex.split(segment))
        except ValueError:
            continue
        if not words:
            continue
        prog = words[0]
        # Follow recursive `npm run <sub>` / `pnpm run <sub>` / `yarn <sub>` inside package.json scripts.
        nested = _parse_pkg_script_invocation(segment, pkg_dir)
        if nested is not None and nested[1] in scripts_map and nested[1] not in _seen_scripts:
            sub_script = scripts_map.get(nested[1])
            if isinstance(sub_script, str):
                missing.extend(
                    _script_missing_binaries(
                        sub_script, pkg_dir, workspace, affected, _seen_scripts | {nested[1]}, scripts_map
                    )
                )
            continue
        if PurePosixPath(prog).name == "npx":
            npx_args = [w for w in words[1:] if not w.startswith("-")]
            if npx_args:
                prog = npx_args[0]
        if not _binary_available(prog, pkg_dir, workspace, affected) and prog not in missing:
            missing.append(prog)
    return missing


def faults(
    body: dict[str, Any],
    *,
    workspace: str | Path | None = None,
    authorized_texts: list[str] | tuple[str, ...] = (),
    check_script_binaries: bool = True,
) -> list[str]:
    """Return pre-approval consistency and command-viability refusals for ``body`` (#4418)."""
    if not isinstance(body, dict):
        return []
    errors: list[str] = []
    install_authorized = any(_affirmative_install_match(text) is not None for text in authorized_texts)

    for row in body.get("acceptance_criteria") or ():
        if not isinstance(row, dict) or not row.get("human_review"):
            continue
        method = str(row.get("verification_method") or "").strip().lower()
        if method.startswith(("suite:", "compile:")):
            errors.append(
                f"Criterion {row.get('id', '?')} assigns an automated check to human_review. "
                "Use human_review=false and the full required command. Keep any subjective decision "
                "in a separate human review criterion."
            )

    methods = _planned_methods(body)
    if not install_authorized:
        for where, method in methods:
            try:
                cmds = verification_plan.commands(method)
            except ValueError:
                cmds = []
            for cmd in cmds:
                if match := _INSTALL_RE.search(cmd):
                    errors.append(
                        f"{where} plans `{match.group(0).strip()}` without user permission to install packages"
                    )
                    break
        prose_sections: list[tuple[str, str]] = []
        for field in ("permission_boundaries", "constraints", "technical_approach"):
            for item in body.get(field) or ():
                if isinstance(item, str):
                    prose_sections.append((field, item))
        for item in body.get("accepted_assumptions") or ():
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                prose_sections.append(("accepted_assumptions", item["text"]))
        for field, text in prose_sections:
            if match_str := _affirmative_install_match(text):
                errors.append(
                    f"{field} grants `{match_str}` without user permission; never self-authorize package installation"
                )
                break

    # Internal command-viability contradiction check.
    promised: set[str] = set()
    for field in ("required_behaviors", "constraints"):
        for item in body.get(field) or ():
            if not isinstance(item, str):
                continue
            for clause in _CLAUSE_SPLIT_RE.split(item):
                if _PASSES_RE.search(clause) and not _NEGATION_RE.search(clause):
                    promised.update(_extract_cmds_in_clause(clause))
    if promised:
        impossible: set[str] = set()
        neg_texts: list[str] = []
        for crit in body.get("acceptance_criteria") or ():
            if isinstance(crit, dict):
                neg_texts.append(str(crit.get("criterion") or ""))
                neg_texts.append(str(crit.get("verification_method") or ""))
        for field in ("constraints", "permission_boundaries", "important_failure_cases"):
            for item in body.get(field) or ():
                if isinstance(item, str):
                    neg_texts.append(item)
        for text in neg_texts:
            for clause in _CLAUSE_SPLIT_RE.split(text):
                if _CANNOT_RUN_RE.search(clause):
                    impossible.update(_extract_cmds_in_clause(clause))
        for cmd in sorted(promised & impossible):
            errors.append(
                f"Plan contradicts itself on `{cmd}`: required_behaviors/constraints require `{cmd}` to pass "
                f"while criteria/boundaries state `{cmd}` cannot run"
            )

    # Pre-approval package.json script binary check.
    ws_path = Path(workspace) if workspace else None
    if check_script_binaries and ws_path is not None and ws_path.is_dir():
        affected = _planned_affected_paths(body)
        checked_cmds: set[str] = set()
        for where, method in methods:
            try:
                cmds = verification_plan.commands(method)
            except ValueError:
                cmds = []
            for cmd in cmds:
                if cmd in checked_cmds:
                    continue
                checked_cmds.add(cmd)
                parsed = _parse_pkg_script_invocation(cmd, ws_path)
                if parsed is None:
                    continue
                pkg_dir, script_name = parsed
                pkg_json = pkg_dir / "package.json"
                if not pkg_json.is_file():
                    continue
                try:
                    manifest = json.loads(pkg_json.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                scripts = manifest.get("scripts") if isinstance(manifest, dict) else None
                if not isinstance(scripts, dict):
                    continue
                script_body = scripts.get(script_name)
                if not isinstance(script_body, str) or not script_body.strip():
                    continue
                missing = _script_missing_binaries(script_body, pkg_dir, ws_path, affected, {script_name}, scripts)
                if missing:
                    bins = ", ".join(f"`{b}`" for b in missing)
                    errors.append(
                        f"{where} plans `{cmd}`, which runs package.json script {script_name!r} (`{script_body}`), "
                        f"but required binary {bins} is not installed on PATH or in node_modules/.bin"
                    )

    return list(dict.fromkeys(errors))


def refusal(
    body: dict[str, Any],
    *,
    workspace: str | Path | None = None,
    authorized_texts: list[str] | tuple[str, ...] = (),
    check_script_binaries: bool = True,
) -> str | None:
    found = faults(
        body,
        workspace=workspace,
        authorized_texts=authorized_texts,
        check_script_binaries=check_script_binaries,
    )
    return "; ".join(found) if found else None
