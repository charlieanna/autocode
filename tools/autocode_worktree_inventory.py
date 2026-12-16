"""Detect and recover from approved file-inventory checks broken by linked-worktree `.git` files (#4627).

AutoCode runs tasks and independent clean replays in linked Git worktrees, where `.git` at the repository
root is a regular file (`gitdir: ...`) rather than a directory. Static plan validation refuses common
worktree-unsafe patterns before approval (`autocode_verification_plan.worktree_git_file_problem`). For an
already-approved plan or a check that slips past static analysis, this module observes whether the failing
prescribed command passes when `.git` is a directory and fails only when `.git` is a linked-worktree file,
then reopens the plan once via `autocode_plan_defects` without silently rewriting the approved contract or
asking the person about internal replay setup.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contract_identity
    from . import autocode_goals as goals
    from . import autocode_plan_defects as plan_defects
    from . import autocode_planning_cycle as planning_cycle
    from . import autocode_resolver_human as human
    from . import autocode_roles as roles
    from . import autocode_run_status as run_status
    from . import autocode_task_archive as task_archive
    from . import autocode_verification_plan as verification_plan
    from . import autocode_verify as verify
except ImportError:
    import autocode_contract_identity as contract_identity
    import autocode_goals as goals
    import autocode_plan_defects as plan_defects
    import autocode_planning_cycle as planning_cycle
    import autocode_resolver_human as human
    import autocode_roles as roles
    import autocode_run_status as run_status
    import autocode_task_archive as task_archive
    import autocode_verification_plan as verification_plan
    import autocode_verify as verify

QUESTION_ID = "plan-worktree-git-inventory"
_REPLAY_MACHINERY_RE = re.compile(
    r"\b(?:replay\s+(?:setup|environment|worktree|copy)|"
    r"clean\s+replay|scratch\s+(?:worktree|copy|tree)|check[\s_-]*replay)\b",
    re.IGNORECASE,
)
_AUTOCODE_GIT_CONTEXT_RE = re.compile(
    r"(?:\.git\b|gitdir:|scratch\s+worktree|linked\s+worktree|worktree\s+metadata|"
    r"check[\s_-]*replay|\bautocode\b|\bno\s+product\s+change\b)",
    re.IGNORECASE,
)
_WORKTREE_GIT_RE = re.compile(
    r"(?:linked\s+worktree|worktree\s+metadata|worktree\s+pointer|\.git\b|gitdir:)",
    re.IGNORECASE,
)


def _request_text(request: dict | None) -> str:
    if not isinstance(request, dict):
        return ""
    parts = [str(request.get(key) or "") for key in ("discovered", "impact", "decision_needed", "proposed_delta")]
    parts.extend(str(opt) for opt in (request.get("options") or []))
    return "\n".join(parts)


def is_internal_replay_setup_request(request: dict | None, state: RunState | None = None) -> bool:
    """Whether ``request`` asks the person to change AutoCode's clean-replay or scratch-worktree setup.

    Requires AutoCode replay/worktree verification context so genuine product questions (for example about an
    event-replay service, replay harness flags, or a git-analyzer tool) are never intercepted.
    """
    if not isinstance(request, dict) or request.get("kind") not in ("permission", "blocker"):
        return False
    text = _request_text(request)
    if not text.strip():
        return False
    replay = (
        ((state.get("validation") or {}).get("check_replay") or {})
        if isinstance(state, dict) and isinstance(state.get("validation"), dict)
        else {}
    )
    if isinstance(replay, dict) and replay.get("worktree_git_file_defect"):
        return bool(_REPLAY_MACHINERY_RE.search(text) or _WORKTREE_GIT_RE.search(text))
    return bool(_REPLAY_MACHINERY_RE.search(text) and _AUTOCODE_GIT_CONTEXT_RE.search(text))


def _validation_mentions_worktree_git(state: RunState) -> bool:
    parts: list[str] = []
    validation = state.get("validation") or {}
    if isinstance(validation, dict):
        replay = validation.get("check_replay") or {}
        if isinstance(replay, dict) and replay.get("worktree_git_file_defect"):
            return True
        parts.append(str(validation.get("summary") or ""))
        for finding in validation.get("findings") or []:
            if isinstance(finding, dict):
                parts.extend(str(finding.get(k) or "") for k in ("finding", "actual", "why_it_matters"))
        for row in (replay.get("checks") or []) if isinstance(replay, dict) else []:
            if isinstance(row, dict):
                parts.append(str(row.get("tail") or ""))
    return bool(_WORKTREE_GIT_RE.search("\n".join(parts)))


def _parse_gitdir(tree: Path, pointer_bytes: bytes) -> Path | None:
    line = pointer_bytes.decode("utf-8", errors="replace").splitlines()[0].strip() if pointer_bytes else ""
    if not line.lower().startswith("gitdir:"):
        return None
    raw = line.split(":", 1)[1].strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_absolute() else (tree / path).resolve()


def _materialize_git_dir(gitdir: Path, dest: Path) -> bool:
    """Build a faithful regular-checkout `.git/` directory representing the exact Git state of ``gitdir``.

    Uses read-only object alternates to the common object store plus copies of ``HEAD``, ``index``, ``refs``,
    ``packed-refs``, ``info``, ``shallow``, and ``config`` (with ``core.worktree`` unset and ``core.bare=false``)
    so ``git rev-parse``, ``git diff``, and ``git ls-files`` match the linked worktree identically while `.git`
    is a real directory.
    """
    commondir = gitdir.resolve()
    commondir_file = gitdir / "commondir"
    if commondir_file.is_file():
        raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
        if raw:
            cand = Path(raw)
            commondir = cand if cand.is_absolute() else (gitdir / cand).resolve()
    objects = commondir / "objects"
    if not objects.is_dir():
        return False
    dest.mkdir()
    (dest / "objects" / "info").mkdir(parents=True)
    (dest / "objects" / "info" / "alternates").write_text(str(objects.resolve()) + "\n", encoding="utf-8")
    for subdir in ("refs", "info"):
        src = commondir / subdir
        if src.is_dir():
            shutil.copytree(src, dest / subdir, dirs_exist_ok=True)
        wt_src = gitdir / subdir
        if wt_src.is_dir():
            shutil.copytree(wt_src, dest / subdir, dirs_exist_ok=True)
    for name in ("packed-refs", "shallow"):
        src = commondir / name
        if src.is_file():
            shutil.copy2(src, dest / name)
    for name in ("HEAD", "index", "config.worktree"):
        src = gitdir / name
        if src.is_file():
            shutil.copy2(src, dest / name)
    if not (dest / "HEAD").is_file():
        return False
    cfg_src = commondir / "config"
    cfg_dst = dest / "config"
    if cfg_src.is_file():
        shutil.copy2(cfg_src, cfg_dst)
    else:
        cfg_dst.write_text(
            "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n", encoding="utf-8"
        )
    subprocess.run(
        ["git", "config", "--file", str(cfg_dst), "--unset-all", "core.worktree"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    bare = subprocess.run(
        ["git", "config", "--file", str(cfg_dst), "core.bare", "false"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return bare.returncode == 0


def diagnose_command(command: str, workspace, *, tail: str = "", timeout: int = 30) -> dict | None:
    """Observational proof that ``command`` passes with a `.git/` directory and fails with a linked-worktree `.git` file.

    Runs on a disposable clean copy of ``workspace`` with identical deliverables, identical Git repository state
    (materialized regular `.git/` directory backed by object alternates), and identical inherited `.venv`
    environment—varying only whether `.git` is a regular directory vs a linked-worktree pointer file. Returns None
    whenever the command still fails with a `.git/` directory (e.g. a genuine extra file, changed `.gitignore`,
    failing `git diff`, or missing deliverable) or does not reproduce the failure with the `.git` file restored.
    """
    if not command or not str(command).strip() or not workspace:
        return None
    root = Path(workspace)
    if not root.is_dir() or not (root / ".git").exists():
        return None
    probe_timeout = max(5, min(int(timeout or 30), 30))
    tmp = Path(tempfile.mkdtemp(prefix="autocode-wt-diag-"))
    trees: list[Path] = []
    try:
        dir_run = tmp / "run-dir"
        dir_run.mkdir()
        tree_dir = verify.prepare_scratch_tree(root, dir_run)
        trees.append(tree_dir)
        dot_git = tree_dir / ".git"
        if not dot_git.is_file():
            return None
        gitdir = _parse_gitdir(tree_dir, dot_git.read_bytes())
        if gitdir is None or not gitdir.is_dir():
            return None
        # Compute the command's test environment while `.git` is still the linked-worktree pointer so main-checkout
        # `.venv` and import roots are inherited identically in both runs.
        dir_env = verify.test_environment(tree_dir)
        mat_git = tmp / "materialized-git"
        if not _materialize_git_dir(gitdir, mat_git):
            return None
        dot_git.unlink()
        shutil.move(str(mat_git), str(dot_git))
        with_dir = verify.run_command(
            command,
            tree_dir,
            tmp / "with-git-dir.log",
            timeout=probe_timeout,
            env=dir_env,
            checkpoint=lambda *_args: None,
        )
        if with_dir.get("exit_code") != 0 or with_dir.get("timed_out") or with_dir.get("error"):
            return None
        # Run the linked-worktree probe on a fresh clean tree so side effects from `with_dir` cannot pollute it.
        file_run = tmp / "run-file"
        file_run.mkdir()
        tree_file = verify.prepare_scratch_tree(root, file_run)
        trees.append(tree_file)
        if not (tree_file / ".git").is_file():
            return None
        with_file = verify.run_command(
            command,
            tree_file,
            tmp / "with-git-file.log",
            timeout=probe_timeout,
            checkpoint=lambda *_args: None,
        )
        if with_file.get("exit_code") in (None, 0) or with_file.get("timed_out") or with_file.get("error"):
            return None
        return {
            "command": command,
            "git_dir_exit_code": 0,
            "git_file_exit_code": with_file["exit_code"],
            "git_file_tail": str(with_file.get("tail") or tail or "")[-300:],
        }
    except Exception:
        return None
    finally:
        for tree in trees:
            with contextlib.suppress(Exception):
                verify.remove_tree(root, tree)
        shutil.rmtree(tmp, ignore_errors=True)


def _prescribed_entries(state: RunState) -> list[tuple[str, str]]:
    body = (state.get("goal_contract") or {}).get("body") or {}
    entries: list[tuple[str, str]] = []
    for row in body.get("acceptance_criteria") or []:
        if not isinstance(row, dict) or row.get("human_review"):
            continue
        try:
            for cmd in verification_plan.commands(row.get("verification_method") or ""):
                entries.append((str(row.get("id") or "acceptance_criteria"), cmd))
        except ValueError:
            continue
    for task in (body.get("initial_task"), state.get("current_task")):
        if not isinstance(task, dict):
            continue
        part = str(task.get("milestone_id") or "initial_task")
        for step in task.get("validation_plan") or []:
            try:
                for cmd in verification_plan.commands(step):
                    entries.append((part, cmd))
            except ValueError:
                continue
    return entries


def approved_defect(
    state: RunState, *, command: str | None = None, tail: str = "", observe: bool = False, diagnosed: bool = False
) -> dict | None:
    """Return a technical ``plan_defect`` question when an approved check fails on a linked-worktree `.git` file."""
    contract = state.get("goal_contract") or {}
    body = contract.get("body") or {}
    if contract.get("approval_status") != "approved" or not body:
        return None
    matches = verification_plan.worktree_git_inventory_problems(body, task=state.get("current_task"))
    if command is not None:
        matches = [row for row in matches if row[1] == command]
    if not matches:
        prescribed = _prescribed_entries(state)
        if command is not None:
            targeted = [(part, cmd) for part, cmd in prescribed if cmd == command]
            if targeted and (diagnosed or diagnose_command(command, state.get("workspace"), tail=tail) is not None):
                matches = [
                    (part, cmd, "passes when `.git` is a directory but fails on linked-worktree `.git` file")
                    for part, cmd in targeted
                ]
        elif observe and state.get("workspace"):
            by_cmd: dict[str, list[str]] = {}
            for part, cmd in prescribed:
                by_cmd.setdefault(cmd, []).append(part)
            for cmd, parts in by_cmd.items():
                if diagnose_command(cmd, state.get("workspace"), tail=tail) is not None:
                    for part in dict.fromkeys(parts):
                        matches.append(
                            (part, cmd, "passes when `.git` is a directory but fails on linked-worktree `.git` file")
                        )
    if not matches:
        return None
    ids = list(dict.fromkeys(part for part, _cmd, _reason in matches if part))
    cmds = list(dict.fromkeys(cmd for _part, cmd, _reason in matches))
    return {
        "id": QUESTION_ID,
        "kind": plan_defects.KIND,
        "category": "technical",
        "delegable": False,
        "convention_ref": "",
        "question": (
            f"{', '.join(ids)} {'runs' if len(ids) == 1 else 'run'} a file-inventory check that counts a linked "
            "worktree's `.git` metadata file as a deliverable. Update the check command so it excludes exact "
            "`.git` whether `.git` is a directory or a file."
        ),
        "why": (
            "AutoCode runs tasks and independent clean replays in linked Git worktrees where `.git` at the "
            "repository root is a regular file (`gitdir: ...`), not a directory. "
            + verification_plan.WORKTREE_GIT_METADATA_RULE
            + (f" Failing command: `{cmds[0][:240]}`." if cmds else "")
        ),
        "options": [],
        "proposed_default": "",
    }


def reopen(
    state: RunState, *, command: str | None = None, tail: str = "", observe: bool = False, diagnosed: bool = False
) -> bool:
    """Return an approved plan with a worktree-unsafe `.git` inventory check to planning (or pause stalled if exhausted).

    Preserves all candidate workspace files, never silently rewrites the stored approved contract, and requires
    fresh exact approval once the Planner fixes the check command.
    """
    found = approved_defect(state, command=command, tail=tail, observe=observe, diagnosed=diagnosed)
    if found is None:
        return False
    contract = state.get("goal_contract")
    if not isinstance(contract, dict) or not isinstance(contract.get("body"), dict):
        return False
    body = contract["body"]
    plan_defects.settle(state, [found], body, contract_identity.token(contract))
    state.pop("user_request", None)
    state.pop(human.PRIVATE, None)
    state.pop(human.PUBLIC, None)
    if state.get("status") == plan_defects.STALLED_STATUS:
        return True
    contract.update(approval_status="draft", approval_event=None)
    goals.invalidate(state, "Approved inventory check counts linked worktree .git metadata as a deliverable (#4627)")
    task_archive.archive_current(state)
    planning_cycle.internal_answer_restart(state)
    next_stage = (
        "plan"
        if roles.planning_flow(state) == "v2" and state.get("requirements_body")
        else "requirements"
        if roles.planning_flow(state) == "v2"
        else "draft_plan"
    )
    run_status.running(state, "DISCOVERING", next_stage=next_stage, pending_questions=[])
    return True


def send_back(state: RunState, record, error) -> bool:
    """Route a clean-replay `PlannedCheckFailure` caused by a linked-worktree `.git` file back to planning."""
    del record
    if not (isinstance(error, verification_plan.PlannedCheckFailure) and getattr(error, "worktree_git_file", False)):
        return False
    return reopen(state, command=error.command, tail=error.tail, diagnosed=True)


def intercept_user_request(state: RunState, request: dict) -> bool:
    """Prevent internal replay/worktree-setup questions from becoming proposed user answers or permission loops.

    Returns True when the approved check was deterministically diagnosed and reopened (or paused cleanly as
    stalled). Raises ValueError when a stage asks the person to alter AutoCode's internal replay setup even
    though the check failure is not a linked-worktree `.git` defect.
    """
    if not isinstance(request, dict) or request.get("kind") not in ("permission", "blocker"):
        return False
    replay_setup = is_internal_replay_setup_request(request, state)
    if not (replay_setup or _validation_mentions_worktree_git(state)):
        return False
    if reopen(state, observe=True):
        return True
    if replay_setup:
        raise ValueError(
            "Internal clean-replay or linked-worktree setup is AutoCode machinery, not a user permission decision. "
            "Inspect the failing deliverable or check output directly, return REWORK for a genuine product defect, "
            "or fix the verification command."
        )
    return False
