"""Other open AutoCode work in this project that changes the files a plan will change.

Each task starts from the project's committed HEAD in a worktree and branch of its own
(autocode_workspaces.create), so work another task has not merged yet is not in this one: two
plans that change the same file each start from the same base and conflict when both merge. The
person approving a plan could not see that (2026-12-02 audit: "Add remove" and "Change quantity"
both edited ``shop/cart.py`` from ``main``). ``found`` names that work, read from Git alone, never
from another run's state: each other ``autocode/`` task branch not merged into this run's base, and
each other task worktree's uncommitted files. The approval screen and the status view's
``displayed_plan.other_open_work`` read this one answer. It informs; it blocks and asks nothing.

Lower layer: Git and ``autocode_workspaces``; imports nothing above them.
"""

from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath

try:
    from . import autocode_workspaces as workspaces
except ImportError:
    import autocode_workspaces as workspaces

PREFIX = "autocode/"
# Parallel Builder branches belong to their run (autocode_worktrees.retire_builders), not to another task.
BUILDER_PREFIX = "autocode/builder-"
SHOWN = 5


def _git(root, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=30
    ).stdout


def _names(text: str, separator: str = "\n") -> set[str]:
    return {name for name in text.split(separator) if name and not name.startswith(".autocode/")}


def _touches(changed: set[str], paths) -> list[str]:
    wanted = [str(PurePosixPath(path)).rstrip("/") for path in paths if str(path).strip()]
    return sorted(
        name for name in changed if any(name == path or name.startswith(path + "/") for path in wanted if path != ".")
    )


def plan_paths(body) -> list[str]:
    """The paths a plan body says it may change: its milestones' and its first task's ``affected_paths``."""
    if not isinstance(body, dict):
        return []
    rows = [row for row in body.get("milestones") or [] if isinstance(row, dict)]
    if isinstance(body.get("initial_task"), dict):
        rows.append(body["initial_task"])
    return sorted({str(path) for row in rows for path in row.get("affected_paths") or [] if isinstance(path, str)})


def found(workspace, paths) -> list[dict]:
    """``[{"branch", "worktree", "files"}]``: other open task work in this project that changes ``paths``."""
    if not paths:
        return []
    try:
        root = Path(_git(workspace, "rev-parse", "--show-toplevel").strip()).resolve()
        data = workspaces.metadata(root) or {}
        project = Path(data.get("project_workspace") or root)
        base = _git(root, "rev-parse", "HEAD").strip()
        own = data.get("branch")
        listed = _git(project, "worktree", "list", "--porcelain")
        refs = _git(project, "for-each-ref", "--format=%(refname:short)", "refs/heads/" + PREFIX).split()
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    trees: dict[str, Path] = {}
    current = None
    for line in listed.splitlines():
        if line.startswith("worktree "):
            current = Path(line[len("worktree ") :]).resolve()
        elif line.startswith("branch refs/heads/") and current is not None:
            trees[line[len("branch refs/heads/") :]] = current
    work: dict[str, dict] = {}
    for branch in refs:
        if branch == own or branch.startswith(BUILDER_PREFIX):
            continue
        try:
            start = _git(project, "merge-base", base, branch).strip()
            changed = _names(_git(project, "diff", "--name-only", start, branch))
        except subprocess.SubprocessError:
            continue
        work[branch] = {"branch": branch, "worktree": None, "changed": changed}
    parent = (project / ".autocode" / "worktrees").resolve()
    for tree in sorted({*trees.values(), *(p.resolve() for p in parent.glob("*") if p.is_dir())}):
        if tree == root or not tree.is_relative_to(parent):
            continue
        try:
            meta = workspaces.metadata(tree) or {}
            changed = _names(_git(tree, "diff", "--name-only", "-z", "HEAD"), "\0")
            changed |= _names(_git(tree, "ls-files", "--others", "--exclude-standard", "-z"), "\0")
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        branch = meta.get("branch") or next((name for name, path in trees.items() if path == tree), None)
        if branch == own:
            continue
        row = work.setdefault(str(branch or tree), {"branch": branch, "worktree": None, "changed": set()})
        row["worktree"] = str(tree)
        row["changed"] |= changed
    result = []
    for row in work.values():
        files = _touches(row["changed"], paths)
        if files:
            result.append({"branch": row["branch"], "worktree": row["worktree"], "files": files})
    return sorted(result, key=lambda row: (str(row["branch"]), str(row["worktree"])))


def note(rows) -> list[str]:
    """The lines a person reads beside the plan; [] when nothing else open changes its files."""
    if not rows:
        return []
    lines = ["Other open work changes the same files. This plan starts without it, so merging both may conflict:"]
    for row in rows[:SHOWN]:
        where = row["branch"] or row["worktree"]
        shown = ", ".join(row["files"][:SHOWN]) + (
            f" and {len(row['files']) - SHOWN} more" if len(row["files"]) > SHOWN else ""
        )
        lines.append(f"- {where}: {shown}")
    if len(rows) > SHOWN:
        lines.append(f"- and {len(rows) - SHOWN} more")
    return lines
