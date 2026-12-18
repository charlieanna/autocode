"""What happens to AutoCode's Git worktrees once their work is done.

Three pieces, each safe to repeat after a crash:

``deliver``
    When a run in a task worktree (``autocode_workspaces.create``) completes, commit
    the delivered source to its task branch ``autocode/<task>``. The commit is built
    from the worktree's files with a private index and only the branch ref moves:
    the worktree is detached at the commit it started from, so its HEAD, and with it
    the snapshot revision the completion evidence is pinned to
    (``autocode_support.snapshot``), do not change.

``retire_builders``
    Once a parallel Builder batch is integrated into its run (its combined patch is
    applied and saved), remove each worker's source checkout and its
    ``autocode/builder-*`` branch. The worker's run records (``.autocode/`` inside
    it) stay at the same paths, which the parent run's stages and batch history
    refer to. Failed, paused and superseded batches keep their worktrees for
    inspection.

``cli`` (``autocode clean-worktrees``)
    List the project's task worktrees and remove those whose runs are all complete
    and whose branch holds all their source. Run records are archived to
    ``.autocode/archive/<worktree>/`` first and the branch is kept for merging.
    Nothing is removed without ``--yes``. Program and component worktrees belong to
    their own commands and are never touched.

Lower layer only: Git, files and ``autocode_workspaces``; never ``autocode``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    from . import autocode_code_checkpoints as checkpoints
    from . import autocode_registry as registry
    from . import autocode_runner_files as runner_files
    from . import autocode_scratch_projects as scratch_projects
    from . import autocode_source_scope as source_scope
    from . import autocode_source_snapshot as source_snapshot
    from . import autocode_util as util
    from . import autocode_workspaces as workspaces
except ImportError:
    import autocode_code_checkpoints as checkpoints
    import autocode_registry as registry
    import autocode_runner_files as runner_files
    import autocode_scratch_projects as scratch_projects
    import autocode_source_scope as source_scope
    import autocode_source_snapshot as source_snapshot
    import autocode_util as util
    import autocode_workspaces as workspaces

IDENTITY = {
    "GIT_AUTHOR_NAME": "AutoCode",
    "GIT_AUTHOR_EMAIL": "autocode@localhost",
    "GIT_COMMITTER_NAME": "AutoCode",
    "GIT_COMMITTER_EMAIL": "autocode@localhost",
}
# The same exclusions autocode_support.snapshot applies: runner state and bytecode are not source.
# Git refuses `git add` when a pathspec names an ignored path (git >= 2.56), so these are
# dropped from the index after staging instead of being excluded from the pathspec.
SOURCE_EXCLUDES = [
    ".autocode",
    ".autocode-ui",
    ":(glob)**/__pycache__/**",
    ":(glob)**/*.pyc",
]
COMPLETE = "TASK_COMPLETE"


def _git(root, *args, env=None, check=True):
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, env=util.git_environment(env)
    )
    if check and result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def local_excludes(workspace, *, state: RunState | None = None, run_dir=None, states=None) -> set[str]:
    """Keep authenticated documents local until a completed build delivers them."""
    loaded: list[dict] = []
    if state is not None:
        loaded = [cast(dict, state)]
    elif states is not None:
        loaded = [row for row in states if isinstance(row, dict)]
    elif run_dir is not None:
        state_path = Path(run_dir) / "state.json"
        try:
            if not state_path.is_symlink() and state_path.is_file():
                data = json.loads(state_path.read_text())
                if isinstance(data, dict):
                    loaded = [data]
        except (OSError, ValueError):
            loaded = []
    if not loaded:
        return set()
    resolved_workspace = Path(workspace).resolve()
    matched = []
    for row in loaded:
        saved_ws = row.get("workspace")
        if isinstance(saved_ws, str) and saved_ws:
            try:
                if Path(saved_ws).resolve() != resolved_workspace:
                    continue
            except OSError:
                continue
        matched.append(row)
    if not matched:
        return set()
    approved: set[str] = set()
    unchanged: set[str] = set()
    for row in matched:
        typed = cast("RunState", row)
        current = source_scope.paths(typed)
        approved.update(current)
        recorded, intact = runner_files.runner_files(typed, workspace)
        unchanged.update(intact)
        # Delivery advances the branch without moving HEAD. Resetting a previously
        # delivered document to HEAD here would undo that delivery.
        candidates = sorted(name for name in recorded if not runner_files._in_scope(name, current))
        if not candidates:
            continue
        branch = _task_branch(workspace, state=typed)
        if not branch and scratch_projects.selected(typed.get("workspace_bootstrap"), workspace):
            branch = scratch_projects.DELIVERY_BRANCH
        if not branch:
            continue
        tip = _git(workspace, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False)
        if not tip or tip == _git(workspace, "rev-parse", "HEAD"):
            continue
        prior = checkpoints.tree_files(workspace, tip, paths=candidates)
        base = checkpoints.tree_files(workspace, "HEAD", paths=candidates)
        delivered = {name: blob for name, blob in prior.items() if base.get(name) != blob}
        if not delivered.keys() <= intact or source_snapshot.copied_files(workspace, delivered) != delivered:
            raise ValueError("A previously delivered document changed outside this turn's approved paths")
        approved.update(delivered)
    return {name for name in unchanged if not runner_files._in_scope(name, approved)}


def source_tree(worktree, *, state: RunState | None = None, run_dir=None, exclude=None) -> str:
    """The Git tree of the worktree's current source, built without touching its index.

    Authenticated unchanged local-only prior-review reports (``local_excludes``) are restored
    to their ``HEAD`` tree entry (omitted when untracked, retaining their ``HEAD`` blob when
    tracked) so they remain on disk without entering delivery commits or breaking clean checks.
    """
    excluded = set(exclude) if exclude is not None else local_excludes(worktree, state=state, run_dir=run_dir)
    with tempfile.TemporaryDirectory() as scratch:
        env = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
        _git(worktree, "read-tree", "HEAD", env=env)
        _git(worktree, "add", "-A", "--", ".", env=env)
        for pathspec in SOURCE_EXCLUDES:
            _git(worktree, "reset", "-q", "--", pathspec, env=env, check=False)
        for path in sorted(excluded):
            _git(worktree, "reset", "-q", "HEAD", "--", ":(literal)" + path, env=env, check=False)
        return _git(worktree, "write-tree", env=env)


def _task_branch(workspace, *, state: RunState | None = None, legacy=False):
    """The branch of a task worktree AutoCode created for one task, or None.

    ``legacy`` also accepts worktrees made before task worktrees recorded their kind;
    only clean-up does, and it checks program ownership separately. Delivery additionally
    requires the completed run's exact saved workspace, project and, when recorded, branch identity.
    """
    try:
        data = workspaces.metadata(workspace)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not data or not (data.get("kind") == "task" or legacy and "kind" not in data):
        return None
    if state is not None:
        saved_workspace = state.get("workspace")
        project = state.get("project_workspace")
        if not isinstance(saved_workspace, str) or not isinstance(project, str):
            return None
        if "task_branch" in state and state["task_branch"] != data["branch"]:
            return None
        try:
            matches = (
                Path(saved_workspace).resolve() == Path(workspace).resolve()
                and Path(project).resolve() == Path(data["project_workspace"]).resolve()
            )
        except (OSError, ValueError):
            return None
        if not matches:
            return None
    return data["branch"]


def deliver(state: RunState, workspace) -> str:
    """Commit a completed task worktree's source to its branch; the line to print, or ''."""
    branch = _task_branch(workspace, state=state) if state.get("status") == COMPLETE else None
    if not branch:
        return ""
    try:
        tip = _git(workspace, "rev-parse", "--verify", f"refs/heads/{branch}")
        tree = source_tree(workspace, state=state)
        if tree == _git(workspace, "rev-parse", f"{tip}^{{tree}}"):
            return f"\nDelivered on branch {branch} ({tip[:12]})."
        # Detach first, so moving the branch leaves this worktree's HEAD where it is.
        if _git(workspace, "symbolic-ref", "-q", "HEAD", check=False) == f"refs/heads/{branch}":
            _git(workspace, "checkout", "-q", "--detach")
        title = (state.get("task") or "AutoCode task").strip().splitlines()[0][:72]
        contract = state.get("goal_contract") or {}
        message = (
            f"{title}\n\nDelivered by AutoCode run {Path(state.get('run_dir', '')).name or 'unknown'}"
            f" (contract revision {contract.get('revision', '?')}).\n"
        )
        commit = subprocess.run(
            ["git", "-C", str(workspace), "commit-tree", tree, "-p", tip],
            input=message,
            capture_output=True,
            text=True,
            check=True,
            env=util.git_environment(IDENTITY),
        ).stdout.strip()
        _git(workspace, "update-ref", f"refs/heads/{branch}", commit, tip)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        return f"\nThe delivered source was not committed to {branch}: {error}"
    project = state["project_workspace"]
    return (
        f"\nDelivered on branch {branch} ({commit[:12]}). Merge it with "
        f"`autocode merge --workspace {project} {workspace}` (or `git merge {branch}` from your checkout), "
        f"then remove this worktree with `autocode clean-worktrees --workspace {project} --yes`."
    )


def remove_checkout(repo, tree) -> None:
    """Remove a worktree's checkout and registration, keeping its ``.autocode/`` records in place.

    The records are moved aside while Git removes the directory and moved back after,
    so every saved path into them still resolves. A crash in between leaves them in
    the sibling ``.<name>-records`` directory, which the next call puts back.
    """
    tree = Path(tree)
    aside = tree.parent / f".{tree.name}-records"
    if (tree / ".git").exists():
        if (tree / ".autocode").is_dir() and not aside.exists():
            os.replace(tree / ".autocode", aside)
        _git(repo, "worktree", "remove", "--force", str(tree))
    if aside.is_dir() and not (tree / ".autocode").exists():
        tree.mkdir(parents=True, exist_ok=True)
        os.replace(aside, tree / ".autocode")


def retire_builders(batch, workspace) -> None:
    """Remove an integrated batch's worker checkouts and branches; their run records stay."""
    for row in batch["workers"]:
        remove_checkout(workspace, row["workspace"])
        if _git(workspace, "branch", "--list", row["branch"]):
            _git(workspace, "branch", "-D", row["branch"])
        row["worktree_removed"] = True
    _git(workspace, "worktree", "prune", check=False)


@contextlib.contextmanager
def _locked(paths):
    """Hold every runner lock under ``paths`` (non-blocking), or raise BlockingIOError."""
    handles = []
    try:
        for path in paths:
            handle = path.open("a+")
            handles.append(handle)
            util.lock_file(handle)
        yield
    finally:
        for handle in handles:
            handle.close()


def _registered(project):
    """Registered worktrees of ``project``'s repository: {path: branch or None}."""
    found, path = {}, None
    for line in _git(project, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree ") :]).resolve()
            found[path] = None
        elif line.startswith("branch refs/heads/") and path:
            found[path] = line[len("branch refs/heads/") :]
    return found


def _program_owned(project):
    """Worktree paths any program under ``project`` recorded. ``autocode program`` is archived on branch
    archive/program; a program an older checkout ran still owns its worktrees, so clean-up keeps them."""
    owned = set()
    for state in (project / ".autocode" / "programs").glob("*/state.json"):
        try:
            owned.update(Path(text) for text in _strings(json.loads(state.read_text())))
        except (OSError, ValueError):
            continue
    return {path.resolve() for path in owned if path.is_absolute()}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def assess(project, tree, branch, registered):
    """(removable, reason) for one task worktree."""
    runs = sorted((tree / ".autocode" / "runs").glob("*/state.json"))
    if not runs:
        return False, "no AutoCode run here"
    states = []
    for path in runs:
        try:
            loaded_state = json.loads(path.read_text())
            status = loaded_state.get("status") if isinstance(loaded_state, dict) else None
        except (OSError, ValueError):
            return False, f"{path.parent.name}: unreadable state"
        if status != COMPLETE:
            # No command abandons a run (#2365): name the steps that work, not a verb that does not.
            forget = (
                f"; then autocode registry forget-deleted --workspace {tree} --run-dir {path.parent}"
                if registry.registry_path().is_file()
                else ""
            )
            return False, (
                f"{path.parent.name} is {status}; finish it, or drop it yourself with "
                f"git -C {project} worktree remove --force {tree} (its run records go with it){forget}"
            )
        states.append(loaded_state)
    if not branch:
        return False, "no branch; commit its work to a branch first"
    try:
        if source_tree(tree, exclude=local_excludes(tree, states=states)) != _git(
            project, "rev-parse", f"refs/heads/{branch}^{{tree}}"
        ):
            return False, f"source differs from {branch}; commit it to the branch first"
    except ValueError as error:
        return False, str(error)
    nested = [p for p in registered if p != tree and p.is_relative_to(tree)]
    return True, f"complete; {branch} holds its source" + (
        f"; {len(nested)} Builder worktree(s) inside" if nested else ""
    )


def remove(project, tree, registered):
    """Archive the run records, then remove the worktree and any worktrees nested in it."""
    locks = [
        tree / ".autocode" / "writer.lock",
        *(p.parent / "writer.lock" for p in (tree / ".autocode" / "runs").glob("*/state.json")),
    ]
    with _locked(locks):
        # Builder worktrees nested in it (from runs before retire_builders existed) go first,
        # so the archive holds their records but no Git checkout.
        for nested, branch in registered.items():
            if nested != tree and nested.is_relative_to(tree):
                remove_checkout(project, nested)
                if branch and branch.startswith("autocode/builder-"):
                    _git(project, "branch", "-D", branch, check=False)
        archive = workspaces.keep_out_of_git(project) / "archive" / tree.name
        shutil.copytree(
            tree / ".autocode", archive, symlinks=True, dirs_exist_ok=True, ignore=shutil.ignore_patterns("writer.lock")
        )
        runs = sorted(p.parent for p in (tree / ".autocode" / "runs").glob("*/state.json"))
        # --force: the worktree is detached with the delivered source uncommitted relative to
        # HEAD; assess() has just shown the branch holds exactly that source.
        _git(project, "worktree", "remove", "--force", str(tree))
    _git(project, "worktree", "prune", check=False)
    _forget_runs(tree, runs)
    return archive


def _forget_runs(tree, runs):
    """Drop the removed worktree's runs from the shared registry, or `runs --all` lists each of them as
    unreadable for good (#2319). A registry kept inside the worktree went with it: never recreate one."""
    if not runs or not registry.registry_path().is_file():
        return
    for run in runs:
        try:
            registry.forget_deleted(tree, run)
        except registry.RegistryError:
            continue  # the records are archived either way; the pointer is only a listing


def parser() -> argparse.ArgumentParser:
    """The arguments `autocode clean-worktrees` reads; `autocode completion` reads them too."""
    result = argparse.ArgumentParser(
        prog="autocode clean-worktrees",
        description="Remove task worktrees whose runs are complete and whose branch holds their work. "
        "Lists what it would do unless --yes is given; branches are kept for merging.",
    )
    result.add_argument("--workspace", type=Path, default=Path.cwd(), help="The project (or one of its task worktrees)")
    result.add_argument("--yes", action="store_true", help="Remove the worktrees listed as removable")
    result.add_argument("--json", action="store_true", help="Format output as JSON")
    return result


def cli(argv) -> int:
    arguments = parser()
    args = arguments.parse_args(argv)
    try:
        project = Path(_git(args.workspace, "rev-parse", "--show-toplevel")).resolve()
        data = workspaces.metadata(project)
        if data:
            project = Path(data["project_workspace"]).resolve()
        registered = _registered(project)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        arguments.error(str(error))
    parent = (project / ".autocode" / "worktrees").resolve()
    programs = _program_owned(project)
    trees = sorted(p for p in registered if p.parent == parent)
    if not trees:
        if args.json:
            print(
                json.dumps({"project": str(project), "parent": str(parent), "worktrees": [], "failed": False}, indent=2)
            )
        else:
            print(f"No task worktrees under {parent}.")
        return 0
    failed = False
    json_worktrees: list[dict[str, object]] = []
    for tree in trees:
        if tree in programs:
            if args.json:
                json_worktrees.append(
                    {"worktree": str(tree), "action": "keep", "reason": "owned by an `autocode program`"}
                )
            else:
                print(f"keep    {tree}: owned by an `autocode program`")
            continue
        # A delivered worktree is detached, so its branch comes from its own metadata.
        branch = _task_branch(tree, legacy=True) or registered[tree]
        removable, reason = assess(project, tree, branch, registered)
        if not removable:
            if args.json:
                json_worktrees.append({"worktree": str(tree), "action": "keep", "reason": reason, "branch": branch})
            else:
                print(f"keep    {tree}: {reason}")
        elif not args.yes:
            if args.json:
                json_worktrees.append(
                    {
                        "worktree": str(tree),
                        "action": "remove",
                        "reason": reason,
                        "branch": branch,
                        "dry_run": True,
                    }
                )
            else:
                print(f"remove  {tree}: {reason} (dry run; add --yes)")
        else:
            try:
                archive = remove(project, tree, registered)
                if args.json:
                    json_worktrees.append(
                        {
                            "worktree": str(tree),
                            "action": "removed",
                            "reason": reason,
                            "branch": branch,
                            "archive": str(archive),
                        }
                    )
                else:
                    print(f"removed {tree}: branch {branch} kept; run records in {archive}")
            except BlockingIOError:
                if args.json:
                    json_worktrees.append(
                        {
                            "worktree": str(tree),
                            "action": "keep",
                            "reason": "a runner holds its lock",
                            "branch": branch,
                        }
                    )
                else:
                    print(f"keep    {tree}: a runner holds its lock")
            except (OSError, ValueError) as error:
                failed = True
                if args.json:
                    json_worktrees.append(
                        {"worktree": str(tree), "action": "error", "error": str(error), "branch": branch}
                    )
                else:
                    print(f"error   {tree}: {error}")
    if args.json:
        print(
            json.dumps(
                {"project": str(project), "parent": str(parent), "worktrees": json_worktrees, "failed": failed},
                indent=2,
            )
        )
    return 1 if failed else 0
