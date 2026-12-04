"""The agent step's long work, in a process of its own, so no agent call waits for a model (#3984).

An agent's tool call has a time limit (an MCP client's tool timeout, a shell tool's
command limit); a run's work to its next stop does not. autocode_agent_step therefore
saves a decision in the call itself and hands the work after it, starting a run or
advancing it to the next stop, to a detached process. The call returns at once, and
``status`` reports whether that process still works.

The process runs the agent step's own drive (``autocode_agent_step --background-drive
REQUEST``), which reaches the run only through the task-run interface. This module
holds no AutoCode logic: it writes the request, starts the process, and reads three
small files the step itself owns, under ``PROJECT/.autocode/agent-step``, where PROJECT is
``owning_project(workspace)``: the workspace itself, or for a task worktree
(``P/.autocode/worktrees/NAME``) the project P that owns it. A run keeps the workspace it was started
in; only where its launch records live is shared, so a read through the project or through the worktree
finds the same launch. A record already filed under the workspace's own ``.autocode/agent-step`` (an
older step, or a start made from a worktree) is read too, and the newer request wins:

    RUN.request.json  what to do, written before the process starts (the current launch_id)
    RUN.launch.json   the process id of that launch, written once it started
    RUN.result.json   how the launch ended, written by the process when it ends

A launch is ``working`` while its process lives and has written no result, ``stopped``
or ``failed`` once it has, and ``lost`` when its process is gone without a result. A
lost launch is reported, never repeated: the run's own status view says what follows.
Only the standard library is used.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

RECORDS = Path(".autocode") / "agent-step"
RUNS = Path(".autocode") / "runs"
# How often a waiting status call looks again.
POLL_SECONDS = 0.5
# How often a wait reports that the launch still works, for a caller that shows progress.
PROGRESS_SECONDS = 5.0

# Starts argv detached with env, its output in log; returns the process id (None when it already ended).
Spawn = Callable[[list[str], dict[str, str], Path], "int | None"]


def fresh_run_dir(workspace: Path) -> Path:
    """A new run's directory: an immediate child of the workspace's runs, as the task-run start requires."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    return workspace / RUNS / f"{stamp}-agent-{secrets.token_hex(3)}"


def owning_project(folder: Path) -> Path:
    """The project that owns ``folder``'s launch records: P for a task worktree ``P/.autocode/worktrees/NAME``
    of a project whose ``.autocode`` exists, else ``folder`` itself."""
    folder = Path(folder)
    worktrees = folder.parent
    if worktrees.name == "worktrees" and worktrees.parent.name == ".autocode" and worktrees.parent.is_dir():
        return worktrees.parent.parent
    return folder


def launch(workspace: Path, run_dir: Path, request: dict, argv: list[str], env: dict[str, str], spawn: Spawn) -> str:
    """Record ``request`` for ``run_dir`` and start ``argv`` plus the request's path; returns the launch id."""
    folder = _folder(workspace)
    launch_id = secrets.token_hex(8)
    request_path = _path(folder, run_dir, "request")
    _write(request_path, {**request, "launch_id": launch_id, "workspace": str(workspace), "run_dir": str(run_dir)})
    pid = spawn([*argv, str(request_path)], env, _path(folder, run_dir, "log"))
    if _read(_path(folder, run_dir, "result")).get("launch_id") != launch_id:
        _write(_path(folder, run_dir, "launch"), {"launch_id": launch_id, "pid": pid, "started_at": time.time()})
    return launch_id


# The launcher a detached process starts through: it starts argv in a session of its own, writing to the log,
# prints the process id and exits at once, so argv's parent is never the caller (see ``detached``).
_LAUNCHER = (
    "import json, subprocess, sys\n"
    "with open(sys.argv[1], 'ab') as log:\n"
    "    child = subprocess.Popen(json.loads(sys.argv[2]), stdin=subprocess.DEVNULL, stdout=log,\n"
    "                             stderr=subprocess.STDOUT, start_new_session=True)\n"
    "print(child.pid, flush=True)\n"
)


def detached(argv: list[str], env: dict[str, str], log: Path) -> int:
    """Start ``argv`` so that nothing the caller's caller does to its own processes ends it.

    A session of its own was not enough: an agent ends a tool call it interrupts (Esc, a time limit, a closed
    terminal) by killing the call's process and every descendant it finds, and the run's drive was still a
    child of the ``agent-step`` call that waited for it, so the run died with the call (#4358). argv is
    therefore started by a short-lived launcher that exits at once: its child, the drive, is handed to init
    (or the host's subreaper) and is no one's descendant from then on.
    """
    launched = subprocess.run(
        [sys.executable, "-I", "-c", _LAUNCHER, str(log), json.dumps(argv)],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    pid = launched.stdout.strip()
    if launched.returncode or not pid.isdigit():
        raise OSError(f"could not start {argv[0]} in the background: {(launched.stderr or launched.stdout).strip()}")
    return int(pid)


def read_request(path: Path) -> dict:
    request = _read(path)
    if not request.get("launch_id"):
        raise ValueError(f"{path} holds no agent-step request")
    return {**request, "records": str(path.parent)}


def finish(request: dict, outcome: dict) -> None:
    """The launch's own process records how it ended."""
    folder = Path(request["records"]) if request.get("records") else _folder(Path(request["workspace"]))
    _write(
        _path(folder, Path(request["run_dir"]), "result"),
        {**outcome, "launch_id": request["launch_id"], "finished_at": time.time()},
    )


def _in_workspace_runs(workspace: Path, run_dir: Path) -> bool:
    """Whether ``run_dir`` is under ``workspace/.autocode/runs`` or a task/issue worktree of ``workspace``."""
    if run_dir.parent == workspace / RUNS:
        return True
    if run_dir.parent.name != "runs" or run_dir.parent.parent.name != ".autocode":
        return False
    tree = run_dir.parent.parent.parent
    return tree.parent in (workspace / ".autocode" / "worktrees", workspace / ".autocode" / "issues")


def _same_workspace_run(workspace: Path, recorded: object, run_dir: Path) -> bool:
    """Whether ``recorded`` is ``run_dir``, or the same run id before/after moving into a worktree of ``workspace``."""
    if not isinstance(recorded, str) or not recorded:
        return False
    if recorded == str(run_dir):
        return True
    recorded_path = Path(recorded)
    if recorded_path.name != run_dir.name:
        return False
    return _in_workspace_runs(workspace, recorded_path) and _in_workspace_runs(workspace, run_dir)


def _folders(workspace: Path) -> list[Path]:
    """The folders ``workspace``'s launch records are read from: its owning project's, then its own."""
    return list(dict.fromkeys([owning_project(workspace) / RECORDS, workspace / RECORDS]))


def _same_project(workspace: Path, recorded: object) -> bool:
    return isinstance(recorded, str) and bool(recorded) and owning_project(Path(recorded)) == owning_project(workspace)


def _find(workspace: Path, run_dir: Path, *, seen: set[Path] | None = None) -> tuple[Path, dict] | None:
    """The records folder and request of the newest launch for ``run_dir`` that belongs to ``workspace``'s project."""
    owner = owning_project(workspace)
    best: tuple[float, Path, dict] | None = None
    for folder in _folders(workspace):
        resolved_folder = folder.resolve()
        if seen is not None:
            if resolved_folder in seen:
                continue
            seen.add(resolved_folder)
        path = _path(folder, run_dir, "request")
        request = _read(path)
        if (
            not request.get("launch_id")
            or not _same_project(workspace, request.get("workspace"))
            or not _same_workspace_run(owner, request.get("run_dir"), run_dir)
        ):
            continue
        try:
            when = path.stat().st_mtime
        except OSError:
            continue
        if best is None or when > best[0]:
            best = (when, folder, request)
    return None if best is None else (best[1], best[2])


def requested_at(workspace: Path, run_dir: Path) -> float | None:
    """When the newest launch for ``run_dir`` was requested, or None when the step launched none."""
    found = _find(workspace, run_dir)
    if found is None:
        return None
    try:
        return _path(found[0], run_dir, "request").stat().st_mtime
    except OSError:
        return None


def state(workspace: Path, run_dir: Path, *, _seen: set[Path] | None = None) -> dict | None:
    """The latest launch for ``run_dir``: ``{state, operation, error}``, or None when the step launched none."""
    found_request = _find(workspace, run_dir, seen=_seen)
    if found_request is None:
        return None
    folder, request = found_request
    launch_id = request.get("launch_id")
    found = {"operation": request.get("operation"), "error": None}
    result = _read(_path(folder, run_dir, "result"))
    if result.get("launch_id") == launch_id:
        return {**found, "state": result.get("state") or "failed", "error": result.get("error")}
    started = _read(_path(folder, run_dir, "launch"))
    if started.get("launch_id") != launch_id or _alive(started.get("pid")):
        return {**found, "state": "working"}  # not yet recorded means its launch call is still returning
    if _read(_path(folder, run_dir, "result")).get("launch_id") == launch_id:  # it ended as we looked
        return state(workspace, run_dir)
    return {
        **found,
        "state": "lost",
        "error": "the background process ended without recording how; the run's status says what follows",
    }


def wait(
    workspace: Path,
    run_dir: Path,
    seconds: float,
    *,
    tick: Callable[[], None] | None = None,
    every: float = PROGRESS_SECONDS,
    sleep=time.sleep,
    clock=time.monotonic,
) -> dict | None:
    """``state``, after waiting up to ``seconds`` for a working launch to end.

    ``tick`` is called every ``every`` seconds while the launch still works, so a caller can report progress.
    """
    deadline = clock() + max(0.0, seconds)
    due = clock() + every
    current = state(workspace, run_dir)
    while current and current["state"] == "working" and clock() < deadline:
        sleep(min(POLL_SECONDS, max(0.0, deadline - clock())))
        current = state(workspace, run_dir)
        if tick is not None and current and current["state"] == "working" and clock() >= due:
            tick()
            due = clock() + every
    return current


def launched_runs(workspace: Path) -> list[Path]:
    """The run directories this step launched work for, including a start whose run is not saved yet."""
    paths = sorted(
        (path for folder in _folders(workspace) if folder.is_dir() for path in folder.glob("*.request.json")),
        key=lambda path: path.name,
    )
    named = (
        request.get("run_dir")
        for request in map(_read, paths)
        if request.get("workspace") == str(workspace) or request.get("workspace") is None
    )
    return list(dict.fromkeys(Path(run_dir) for run_dir in named if run_dir))


def working(workspace: Path) -> list[Path]:
    return [
        run_dir for run_dir in launched_runs(workspace) if (state(workspace, run_dir) or {}).get("state") == "working"
    ]


def _candidate_roots(workspace: Path | str | None, run_dir: Path | str) -> list[Path]:
    roots: list[Path] = []

    def add(candidate: Path) -> None:
        resolved = candidate.resolve()
        if resolved not in roots:
            roots.append(resolved)
        if (
            len(resolved.parents) >= 3
            and resolved.parent.name in ("worktrees", "issues")
            and resolved.parents[1].name == ".autocode"
        ):
            outer = resolved.parents[2]
            if outer not in roots:
                roots.append(outer)

    if workspace is not None:
        add(Path(workspace))
    target = Path(run_dir).resolve()
    if len(target.parents) >= 3 and target.parent.name == "runs" and target.parents[1].name == ".autocode":
        add(target.parents[2])
    return roots


def lost(workspace: Path | str | None, run_dir: Path | str | None) -> bool:
    """Whether ``agent-step``'s latest background process for ``run_dir`` ended without recording a result."""
    if not run_dir:
        return False
    target = Path(run_dir).resolve()
    seen: set[Path] = set()
    return any(
        (state(root, target, _seen=seen) or {}).get("state") == "lost" for root in _candidate_roots(workspace, target)
    )


def _alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return not _zombie(pid)


def _zombie(pid: int) -> bool:
    """Whether ``pid`` ended and waits to be reaped. A detached drive's parent is init (see ``detached``), and a
    container's first process does not always reap, so an ended drive can stay in the table as a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        try:
            proc = subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        except OSError:
            return False
        return proc.stdout.strip().startswith("Z")
    return stat[stat.rfind(")") + 2 : stat.rfind(")") + 3] == "Z"


def _folder(workspace: Path) -> Path:
    folder = owning_project(workspace) / RECORDS
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _path(folder: Path, run_dir: Path, kind: str) -> Path:
    return folder / f"{run_dir.name}.{kind}.json" if kind != "log" else folder / f"{run_dir.name}.log"


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(path: Path, value: dict) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # the request holds the brief
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(value, handle)
    os.replace(temporary, path)
