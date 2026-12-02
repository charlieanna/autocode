"""`autocode verify` for a coding agent, in a process of its own, so no agent call waits for it (#3984).

A check replays the project's tests twice and asks another vendor's model for a review: seconds on a
small project, many minutes on a large one, longer than an agent's tool time limit. The agent step
(autocode_agent_step ``verify``) therefore starts ``autocode verify --json`` here in a detached process
and returns at once with the check's id; a later call with that id reads how it ended.

This module holds no AutoCode logic: it records the command, starts it, and reads four small files it
owns, under ``workspace/.autocode/agent-step/verify``:

    CHECK.request.json  the command, written before the process starts
    CHECK.launch.json   the process id, written once it started
    CHECK.result.json   its exit code and the report it printed, written by the process when it ends
    CHECK.log           what it printed on standard error

A check is ``working`` while its process lives and has written no result, ``done`` once it has written
the report (``autocode verify`` exits 0 with no defect and 1 with one), ``failed`` when the command could
not check (exit 2, or no report), and ``lost`` when its process is gone without a result. A lost check
is reported, never repeated: the agent starts a new one if the person still wants it.

The report itself is the check's own (``.autocode/verify/<stamp>/report.json``, autocode_change_check);
the result here only carries it to the agent. Only the standard library is used.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

RECORDS = Path(".autocode") / "agent-step" / "verify"
# A check id as start() makes it; anything else an agent passes is refused before it names a file.
CHECK_ID = re.compile(r"\A\d{8}T\d{6}Z-[0-9a-f]{6}\Z")
POLL_SECONDS = 0.5
PROGRESS_SECONDS = 5.0
# What the process keeps of standard error when the command printed no report.
ERROR_LINES = 5
# Starts argv detached with env, its output in log; returns the process id (None when it already ended).
Spawn = Callable[[list[str], dict[str, str], Path], "int | None"]


class CheckError(ValueError):
    """No such check in this workspace."""


def _exclude_autocode(workspace: Path) -> None:
    """Best-effort local Git exclude for ``/.autocode/`` so verify metadata never dirties ``git status``."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return
        path = Path(proc.stdout.strip())
        existing = path.read_text(errors="surrogateescape") if path.is_file() else ""
        if "/.autocode/" not in existing.splitlines():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", errors="surrogateescape") as sink:
                sink.write(("\n" if existing and not existing.endswith("\n") else "") + "/.autocode/\n")
    except OSError:
        return


def start(workspace: Path, command: list[str], env: dict[str, str], spawn: Spawn) -> str:
    """Record ``command`` and start it in a process of its own; returns the check's id."""
    _exclude_autocode(workspace)
    folder = workspace / RECORDS
    folder.mkdir(parents=True, exist_ok=True)
    check = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(3)}"
    request = _path(workspace, check, "request")
    _write(request, {"check": check, "workspace": str(workspace), "command": list(command)})
    pid = spawn([sys.executable, str(Path(__file__).resolve()), str(request)], env, _path(workspace, check, "log"))
    if not _read(_path(workspace, check, "result")):
        _write(_path(workspace, check, "launch"), {"pid": pid, "started_at": time.time()})
    return check


def run(request_path: Path) -> int:
    """The check's own process: run the command, and record its exit code and the report it printed."""
    request = _read(request_path)
    workspace, check = Path(request["workspace"]), request["check"]
    try:
        proc = subprocess.run(request["command"], capture_output=True, text=True, cwd=workspace, check=False)
    except OSError as error:
        outcome: dict = {"exit_code": None, "report": None, "error": f"{type(error).__name__}: {error}"}
    else:
        sys.stderr.write(proc.stderr)
        try:
            report = json.loads(proc.stdout)
        except ValueError:
            report = None
        if not isinstance(report, dict):
            report = None
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()[-ERROR_LINES:]
        reason = (report or {}).get("error") or ("\n".join(lines) or f"exit {proc.returncode}")
        outcome = {"exit_code": proc.returncode, "report": report if proc.returncode in (0, 1) else None}
        outcome["error"] = None if outcome["report"] is not None else reason
    _write(_path(workspace, check, "result"), {**outcome, "finished_at": time.time()})
    return 0 if outcome["report"] is not None else 1


def state(workspace: Path, check: str) -> dict:
    """``{check, state, exit_code, report, error}`` for the check ``check`` names in ``workspace``."""
    if not isinstance(check, str) or not CHECK_ID.match(check) or not _path(workspace, check, "request").is_file():
        raise CheckError(f"{check!r} is not a check started in {workspace}")
    found = {"check": check, "exit_code": None, "report": None, "error": None}
    result = _read(_path(workspace, check, "result"))
    if result:
        done = result.get("report") is not None
        return {
            **found,
            **{key: result.get(key) for key in found if key != "check"},
            "state": "done" if done else "failed",
        }
    started = _read(_path(workspace, check, "launch"))
    if not started or _alive(started.get("pid")):
        return {**found, "state": "working"}  # not yet recorded means its start is still returning
    if _read(_path(workspace, check, "result")):  # it ended as we looked
        return state(workspace, check)
    return {**found, "state": "lost", "error": "the check's process ended without recording how"}


def wait(
    workspace: Path,
    check: str,
    seconds: float,
    *,
    tick: Callable[[], None] | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
) -> dict:
    """``state``, after waiting up to ``seconds`` for a working check to end; ``tick`` every few seconds."""
    deadline = clock() + max(0.0, seconds)
    due = clock() + PROGRESS_SECONDS
    current = state(workspace, check)
    while current["state"] == "working" and clock() < deadline:
        sleep(min(POLL_SECONDS, max(0.0, deadline - clock())))
        current = state(workspace, check)
        if tick is not None and current["state"] == "working" and clock() >= due:
            tick()
            due = clock() + PROGRESS_SECONDS
    return current


def _alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _path(workspace: Path, check: str, kind: str) -> Path:
    return workspace / RECORDS / (f"{check}.log" if kind == "log" else f"{check}.{kind}.json")


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(path: Path, value: dict) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary, path)


if __name__ == "__main__":
    raise SystemExit(run(Path(sys.argv[1])))
