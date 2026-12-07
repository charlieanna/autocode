"""Where a chat changes files: its worktree and branch, and the places a new chat may choose.

Two VS Code chats in one folder used to work on the same files and branch: every chat started
``--in-place``, so each changed the folder the person had open, on whatever branch was checked out
there, and a chat stopped when another one (or the person) changed the files it was reading. A chat
now says where it works, and a new chat chooses (owner request 2026-11-11):

- ``new_branch`` (the default): Requirements talks with the person in the folder, then the chat plans
  and builds in a worktree and branch of its own (``--build-in-worktree``, autocode_build_worktree).
- ``branch``: the same, on an existing local branch (``--worktree-branch NAME``), for example a
  finished chat's branch to carry on. A branch checked out anywhere else, or one another chat is about
  to take, is not offered: two chats never share one worktree or branch.
- ``folder``: the chat changes the folder's own files on its current branch (``--in-place``). Its
  ``warning`` says that this can conflict with the person's edits and names the other chats working
  there; a client shows it and asks the person to confirm before starting.

``where`` is the status view's ``worktree`` field, from the saved run alone (and the checkout's
``HEAD`` file for a run in the person's folder, read without starting Git). ``options`` and
``autocode worktrees list --json`` are what a client reads before a new chat starts; each place
names the ``start_args`` the client passes to the start unchanged.

Lower layer: files, Git and the run registry; never ``autocode`` or ``autopilot``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_controller_isolation as isolation
    from . import autocode_folder_adoption as folder_adoption
    from . import autocode_folder_checkouts as folder_checkouts
    from . import autocode_git_location as git_location
    from . import autocode_util as util
    from . import autocode_workspaces as workspaces
except ImportError:
    import autocode_controller_isolation as isolation
    import autocode_folder_adoption as folder_adoption
    import autocode_folder_checkouts as folder_checkouts
    import autocode_git_location as git_location
    import autocode_util as util
    import autocode_workspaces as workspaces

SCHEMA = 1
KEY = "build_worktree"  # autocode_build_worktree.KEY
PLANNING = "planning"  # autocode_build_worktree.PLANNING: started in the folder, moves before the Planner
NEW_BRANCH, BRANCH, FOLDER = "new_branch", "branch", "folder"
WORKTREE_FLAG, BRANCH_FLAG, IN_PLACE_FLAG = "--build-in-worktree", "--worktree-branch", "--in-place"
COMPLETE = ("TASK_COMPLETE", "COMPLETE")
# Branches a Builder worker makes for one batch, removed again once it is integrated: never a chat's.
WORKER_BRANCH = "autocode/builder-"
BRANCHES_SHOWN = 30
CHATS_NAMED = 3
TITLE_LIMIT = 60


def branch_of(checkout) -> str | None:
    """The branch checked out in ``checkout``, from its ``HEAD`` file; None when detached or unreadable."""
    marker = Path(checkout) / ".git"
    try:
        if marker.is_dir():
            git_dir = marker
        elif marker.is_file():
            line = marker.read_text().strip()
            if not line.startswith("gitdir:"):
                return None
            git_dir = Path(line[len("gitdir:") :].strip())
            git_dir = git_dir if git_dir.is_absolute() else Path(checkout) / git_dir
        else:
            return None
        head = (git_dir / "HEAD").read_text().strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    return head[len(prefix) :] if head.startswith(prefix) else None


def own_branch(state: RunState) -> str | None:
    """The branch of the run's own worktree (``task_branch`` of a run with a ``project_workspace``), else None.

    One reading for the status view's ``worktree`` and a runs row's ``branch``, so the two cannot disagree."""
    branch, project = state.get("task_branch"), state.get("project_workspace")
    if isinstance(branch, str) and branch and isinstance(project, str) and project:
        return branch
    return None


def where(state: RunState, workspace=None) -> dict | None:
    """Where this run changes files, as a person reads it: the status view's ``worktree`` (None before a workspace).

    ``kind`` is ``worktree`` (a worktree and branch of its own), ``moving`` (Requirements in the
    person's folder, then its own worktree from the Planner on), ``project`` (a project AutoCode made for
    this chat) or ``folder`` (the person's folder itself, shared with their edits and other chats)."""
    path = str(workspace) if workspace is not None else state.get("workspace")
    if not isinstance(path, str) or not path:
        return None
    saved = state.get(KEY)
    record: dict = saved if isinstance(saved, dict) else {}
    branch, project = own_branch(state), state.get("project_workspace")
    if branch and isinstance(project, str):
        existing = bool(record.get("existing_branch"))
        whose = "your branch" if existing else "its own branch"
        return _place(
            "worktree",
            path,
            branch,
            project,
            f"Own worktree · branch {branch}",
            f"This chat changes files only in a worktree of its own, on {whose}. Your folder and other chats "
            "are not changed; review and merge the branch when it is done.",
            existing_branch=existing,
        )
    here = branch_of(path)
    on = f"branch {here}" if here else "a detached HEAD"
    if record.get("state") == PLANNING:
        target = record.get("branch") if isinstance(record.get("branch"), str) else None
        later = f"your branch {target}" if target else "a new branch of its own"
        return _place(
            "moving",
            path,
            here,
            path,
            f"Your folder until planning · then {target or 'a new branch'}",
            "This chat reads your folder while it talks with you about the task. From planning on it works in a "
            f"worktree of its own on {later}, so your folder is not changed.",
            existing_branch=bool(target),
            moves_to_branch=target,
        )
    made = state.get("workspace_bootstrap")
    if made and not (isinstance(made, dict) and made.get("kept_files")):  # kept_files: the person's own folder
        return _place(
            "project",
            path,
            here,
            path,
            f"Own project · {on}",
            "AutoCode made this folder a project for this chat; it changes files there.",
        )
    return _place(
        "folder",
        path,
        here,
        path,
        f"Your folder · {on}",
        "This chat changes files directly in your folder, on the branch checked out there. Your own edits "
        "there and other chats working in this folder can conflict with it.",
    )


def _place(kind, path, branch, folder, label, sentence, *, existing_branch=False, moves_to_branch=None) -> dict:
    return {
        "kind": kind,
        "path": path,
        "branch": branch,
        "folder": folder,
        "existing_branch": existing_branch,
        "moves_to_branch": moves_to_branch,
        "label": label,
        "sentence": sentence,
    }


# ---- A new chat's choices ------------------------------------------------------------------------


def options(folder) -> dict:
    """The places a new chat in ``folder`` may work, with the chats already working there."""
    folder = Path(folder).resolve()
    controller = isolation.setup_view(folder, Path(isolation.__file__))
    root = git_location.root(folder)
    checkout = root == folder and git_location.has_ref(folder, "HEAD")
    uncommitted = checkout and workspaces.only_first_commit(folder)
    if not checkout or uncommitted:
        # Not the root of a checkout with a commit, or one where nothing is committed yet: the chat works where
        # it is, as every new chat there does (autocode_run_setup; a folder outside Git is made a project).
        place = {
            "id": FOLDER,
            "label": "This folder",
            "does": (
                "Nothing in this folder is committed yet, so the chat works here."
                if uncommitted
                else _outside_git(folder)
                if root is None
                else "This folder is not the top of a Git checkout with a commit, so the chat works here."
            ),
            "start_args": [WORKTREE_FLAG],
            "warning": None if root is not None else _parent_folder_warning(folder),
        }
        return {
            "schema": SCHEMA,
            "folder": str(folder),
            "branch": None,
            "default": FOLDER,
            "places": [place],
            "active": [],
            "controller": controller,
        }
    current = branch_of(folder)
    active = _active(folder)
    checked_out = _checked_out(folder)
    taken = {chat["moves_to_branch"]: chat for chat in active if chat.get("moves_to_branch")}
    new_branch = {
        "id": NEW_BRANCH,
        "label": "New worktree and branch",
        "does": (
            "The chat talks with you here, then plans and builds in a worktree of its own on a new branch named "
            "from the task, starting from your last commit. Your folder and other chats are not changed."
        ),
        "start_args": [WORKTREE_FLAG],
        "warning": None,
    }
    rows = []
    for name in _branches(folder):
        row: dict[str, Any] = {"name": name, "start_args": [WORKTREE_FLAG, BRANCH_FLAG, name], "unavailable": None}
        if name in checked_out:
            tree = checked_out[name]
            if tree == folder:
                row["unavailable"] = "It is checked out in your folder; choose This folder to work on it there."
            else:
                chat = next((chat for chat in active if chat["path"] == str(tree)), None)
                row["unavailable"] = f"It is checked out in {tree}" + (
                    f", where the chat “{chat['title']}” works." if chat else "."
                )
        elif name in taken:
            row["unavailable"] = f"The chat “{taken[name]['title']}” plans and builds on it."
        if row["unavailable"]:
            row["start_args"] = None
        rows.append(row)
    branch = {
        "id": BRANCH,
        "label": "Existing branch",
        "does": (
            "The chat talks with you here, then plans and builds in a worktree of its own on the branch you pick, "
            "starting from that branch's last commit. A branch another chat or worktree uses is not offered."
        ),
        "branches": rows,
    }
    here = [chat for chat in active if chat["path"] == str(folder)]
    on = f"branch {current}" if current else "a detached HEAD"
    warning = (
        f"This chat changes the files in {folder} directly, on {on}. Your own uncommitted edits there, and any "
        "other chat working in this folder, can conflict with it."
    )
    if here:
        named = ", ".join(f"“{chat['title']}”" for chat in here[:CHATS_NAMED])
        more = f" and {len(here) - CHATS_NAMED} more" if len(here) > CHATS_NAMED else ""
        count = "1 other chat works" if len(here) == 1 else f"{len(here)} other chats work"
        warning += f" {count} in this folder now: {named}{more}."
    in_folder = {
        "id": FOLDER,
        "label": f"This folder ({on})",
        "does": "The chat changes this folder's files on its current branch, as you have it open.",
        "start_args": [IN_PLACE_FLAG],
        "warning": warning,
    }
    places = [new_branch, branch, in_folder]
    if not controller["ready"] and controller["requirements_ready"]:
        places.append(
            {
                "id": "discuss",
                "label": "Discuss only in this folder",
                "does": (
                    "Answer a question in Requirements without changing this folder. If the request needs "
                    "file changes, select an isolated AutoCode CLI before building."
                ),
                "start_args": [IN_PLACE_FLAG, "--workflow", "discuss"],
                "warning": None,
            }
        )
    return {
        "schema": SCHEMA,
        "folder": str(folder),
        "branch": current,
        "default": NEW_BRANCH,
        "places": places,
        "active": active,
        "controller": controller,
    }


def _outside_git(folder: Path) -> str:
    """What a chat does in a folder outside Git (autocode_workspaces.bootstrap, autocode_folder_adoption)."""
    why = folder_adoption.reason(folder)
    if why == folder_adoption.EMPTY:
        return "This folder is not the top of a Git checkout with a commit, so the chat works here."
    if why == folder_adoption.PROJECT:
        return (
            "This folder is not a Git repository. AutoCode makes it one, commits none of your files, and the "
            "chat works on the files here."
        )
    return (
        f"This folder is not a Git repository and {folder_adoption.BECAUSE[why]}, so the chat builds in a "
        "private project of its own and puts a finished build in a new folder here."
    )


def _parent_folder_warning(folder: Path) -> str | None:
    """What a chat in a folder outside Git that holds Git checkouts does not do (#2066); None when it holds none.

    The chat works in a new, empty private project (autocode_workspaces.bootstrap), so a person who opened
    their folder of repositories to change one of them would otherwise find, after planning, that nothing
    of theirs was read or changed."""
    found = folder_checkouts.found(folder)
    if not found:
        return None
    one = len(found) == 1
    return (
        f"{folder} is not a Git checkout, but it holds {'the checkout' if one else 'the checkouts'} "
        f"{folder_checkouts.names(found)}. A chat here works in a new, empty private project, not in "
        f"{'it' if one else 'any of them'}. To change {'it' if one else 'one of them'}, open that checkout "
        "and start the chat there."
    )


def branch_problem(project, branch: str, run_dir=None) -> str | None:
    """Why a chat cannot plan and build on the existing ``branch`` of ``project``; None when it can.

    ``run_dir`` is the chat asking, when it is already saved: its own choice of the branch is not another's."""
    project = Path(project).resolve()
    try:
        util.git(project, "check-ref-format", "--branch", branch, timeout=30)
    except (OSError, ValueError):
        return f"There is no local branch {branch} in {project}."
    if not git_location.has_ref(project, f"refs/heads/{branch}"):
        return f"There is no local branch {branch} in {project}."
    tree = _checked_out(project).get(branch)
    if tree is not None:
        return f"The branch {branch} is checked out in {tree}; two chats never work on one branch."
    mine = str(Path(run_dir).resolve()) if run_dir is not None else None
    chat = next(
        (
            chat
            for chat in _active(project)
            if chat.get("moves_to_branch") == branch and str(Path(chat["run_dir"]).resolve()) != mine
        ),
        None,
    )
    if chat is not None:
        return f"The chat “{chat['title']}” plans and builds on {branch}; two chats never work on one branch."
    return None


def _branches(folder: Path) -> list[str]:
    """Local branches, most recently committed first, without Builder workers' batch branches."""
    listed = git_location.read(
        folder, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads"
    )
    names = [name for name in listed.splitlines() if name and not name.startswith(WORKER_BRANCH)]
    return names[:BRANCHES_SHOWN]


def _checked_out(folder: Path) -> dict[str, Path]:
    """Each branch checked out in a worktree of this repository, with that worktree's path."""
    listed = git_location.read(folder, "worktree", "list", "--porcelain")
    result: dict[str, Path] = {}
    tree = None
    for line in listed.splitlines():
        if line.startswith("worktree "):
            tree = Path(line[len("worktree ") :])
        elif line.startswith("branch refs/heads/") and tree is not None:
            try:
                result[line[len("branch refs/heads/") :]] = tree.resolve()
            except OSError:
                result[line[len("branch refs/heads/") :]] = tree
    return result


_ACTIVE_CACHE_VERSION = 1
_ACTIVE_CACHE_LIMIT = 2000
_SUMMARY_KEYS = ("status", "task", "workspace", "task_branch", "project_workspace", KEY, "workspace_bootstrap")


def _active_cache_path() -> Path:
    uid = getattr(os, "getuid", lambda: 0)()
    return Path(tempfile.gettempdir()) / f"autocode-{uid}" / f"worktree-active-v{_ACTIVE_CACHE_VERSION}.json"


def _load_active_cache(path: Path) -> dict[str, dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict) or raw.get("version") != _ACTIVE_CACHE_VERSION:
        return {}
    entries = raw.get("entries")
    return dict(entries) if isinstance(entries, dict) else {}


def _save_active_cache(path: Path, entries: dict[str, dict]) -> None:
    if len(entries) > _ACTIVE_CACHE_LIMIT:
        entries = dict(list(entries.items())[-_ACTIVE_CACHE_LIMIT:])
    with contextlib.suppress(OSError):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"version": _ACTIVE_CACHE_VERSION, "entries": entries}, handle)
            os.replace(temp, path)
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()


def _summarize_run_state(path: Path) -> dict | None:
    try:
        loaded = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict) or loaded.get("status") in COMPLETE:
        return None
    record = loaded.get(KEY)
    if isinstance(record, dict) and record.get("state") == "moved":
        return None  # its row is the run in its own worktree
    return {key: loaded[key] for key in _SUMMARY_KEYS if key in loaded}


def _active(folder: Path) -> list[dict]:
    """The chats working in this folder or its task worktrees: not finished, not archived, not moved."""
    try:
        from . import autocode_registry as registry
        from . import autocode_run_finder as run_finder
    except ImportError:
        import autocode_registry as registry
        import autocode_run_finder as run_finder
    try:
        archived = registry.archived_run_dirs(registry.project_storage(folder))
    except (OSError, registry.RegistryError):
        archived = set()
    chats = []
    cache_path = _active_cache_path()
    cache: dict[str, dict] | None = None
    dirty = False
    for checkout in (folder, *run_finder.task_worktrees(folder)):
        root = checkout / ".autocode" / "runs"
        try:
            children = sorted(root.iterdir()) if root.is_dir() and not root.is_symlink() else []
        except OSError:
            continue
        for run_dir in children:
            path = run_dir / "state.json"
            if run_dir.is_symlink() or path.is_symlink() or not path.is_file() or str(run_dir) in archived:
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            if cache is None:
                cache = _load_active_cache(cache_path)
            sig = [info.st_mtime_ns, info.st_size, info.st_ino]
            key = str(path)
            cached = cache.get(key)
            if isinstance(cached, dict) and cached.get("sig") == sig:
                loaded = cached.get("summary")
            else:
                loaded = _summarize_run_state(path)
                cache[key] = {"sig": sig, "summary": loaded}
                dirty = True
            if not isinstance(loaded, dict):
                continue
            state = cast("RunState", loaded)
            place = where(state, checkout) or {}
            chats.append(
                {
                    "title": _title(state.get("task")),
                    "run_dir": str(run_dir),
                    "path": str(checkout),
                    "kind": place.get("kind"),
                    "branch": place.get("branch"),
                    "moves_to_branch": place.get("moves_to_branch"),
                    "status": state.get("status"),
                }
            )
    if dirty and cache is not None:
        _save_active_cache(cache_path, cache)
    return chats


def _title(task) -> str:
    line = (str(task or "").strip().splitlines() or ["Untitled chat"])[0].strip()
    return line if len(line) <= TITLE_LIMIT else line[: TITLE_LIMIT - 1].rstrip() + "…"


# ---- autocode worktrees ------------------------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="autocode worktrees",
        description="Where a new chat may work: a new worktree and branch, an existing branch, or this folder.",
    )
    result.add_argument("action", nargs="?", choices=("list",), default="list", help="What to do")
    result.add_argument("--workspace", type=Path, default=None, help="The folder the chat starts in (default: here)")
    result.add_argument("--json", action="store_true", help="Print the list as JSON, for a client")
    return result


def text(listing: dict) -> str:
    lines = [f"A new chat in {listing['folder']} can work in:"]
    if not listing["controller"]["ready"]:
        lines.append(listing["controller"]["detail"])
    for place in listing["places"]:
        mark = " (default)" if place["id"] == listing["default"] else ""
        lines.append(f"- {place['label']}{mark}: {place['does']}")
        if place.get("warning"):
            lines.append(f"  Warning: {place['warning']}")
        for row in place.get("branches") or []:
            lines.append(
                f"    {row['name']}" + (f" (not available: {row['unavailable']})" if row["unavailable"] else "")
            )
    return "\n".join(lines)


def cli(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    folder = args.workspace or Path.cwd()
    if not Path(folder).is_dir():
        print(f"autocode worktrees: {folder} is not a folder", file=sys.stderr)
        return 2
    try:
        listing = options(folder)
    except (OSError, ValueError) as error:
        print(f"autocode worktrees: {error}", file=sys.stderr)
        return 2
    print(json.dumps(listing, indent=2) if args.json else text(listing))
    return 0
