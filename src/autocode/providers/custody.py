"""POSIX process-group custody, descendant reaping, and operational sandbox containment.

Guarantees that every spawned backend subprocess:
1. Runs in its own session/process group (``start_new_session=True``).
2. Records verified process birth identities (PID + creation timestamp) so PID reuse
   can NEVER kill an unrelated process.
3. Reaps the entire process tree (SIGTERM -> grace -> SIGKILL) on timeout, error,
   or cancellation, leaving zero orphan grandchildren.
4. Enforces symlink/hardlink alias refusal on Codex sandbox operational paths
   (matching ``tools/providers/codex_sandbox.py`` invariants).

Zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import re
import signal
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from .protocol import BackendUnavailableError

CODEX_MIN_SANDBOX_VERSION: tuple[int, int, int] = (0, 160, 0)
_CODEX_VERSION_RE = re.compile(r"codex-cli (\d+)\.(\d+)\.(\d+)(?:[-+][\w.-]+)?")

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_CHILDREN: dict[int, tuple[int | None, float | None]] = {}


def _reap_all_active_children() -> None:
    with _ACTIVE_LOCK:
        snapshot = list(_ACTIVE_CHILDREN.items())
    for pid, (pgid, root_birth) in snapshot:
        with contextlib.suppress(Exception):
            terminate_process_tree(pid, pgid=pgid, root_birth=root_birth, grace_seconds=0.3)


atexit.register(_reap_all_active_children)


@dataclass(frozen=True, slots=True)
class ProcessBirth:
    """Verified OS process birth identity (PID + creation time)."""

    pid: int
    create_time: float


@dataclass(frozen=True, slots=True)
class ProcessReceipt:
    """Complete execution and process-custody receipt for a managed subprocess."""

    command: tuple[str, ...]
    cwd: str
    pid: int
    pgid: int | None
    exit_code: int | None
    timed_out: bool
    cancelled: bool
    duration_seconds: float
    stdout: str
    stderr: str
    reaped_pids: tuple[int, ...] = ()
    spawned_births: tuple[ProcessBirth, ...] = ()


def collect_verified_descendants(root_pid: int) -> list[psutil.Process]:
    """Return live descendants of ``root_pid`` verified by creation-time monotonicity."""
    try:
        root = psutil.Process(root_pid)
        root_birth = root.create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return []

    found: list[psutil.Process] = []
    seen: set[int] = {root_pid}
    stack: list[tuple[psutil.Process, float]] = [(root, root_birth)]

    while stack:
        parent, parent_birth = stack.pop()
        try:
            if not parent.is_running():
                continue
            children = parent.children(recursive=False)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        for child in children:
            if child.pid in seen:
                continue
            try:
                child_birth = child.create_time()
                if child.ppid() != parent.pid or child_birth < parent_birth:
                    continue
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            seen.add(child.pid)
            found.append(child)
            stack.append((child, child_birth))
    return found


def _safe_birth(proc: psutil.Process) -> ProcessBirth | None:
    try:
        return ProcessBirth(pid=proc.pid, create_time=proc.create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def _still_same_process(proc: psutil.Process, expected_birth: float) -> bool:
    try:
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE and proc.create_time() == expected_birth
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _pgid_alive(pgid: int | None) -> bool:
    if pgid is None or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_process_tree(
    root_pid: int,
    *,
    pgid: int | None = None,
    root_birth: float | None = None,
    grace_seconds: float = 0.5,
) -> tuple[int, ...]:
    """Terminate and reap ``root_pid``'s process group and every verified descendant.

    Uses SIGTERM followed by up to ``grace_seconds`` wait, then SIGKILL for survivors
    (including reparented orphans still residing in ``pgid``). Verifies process birth time
    before signaling individual PIDs so PID reuse can never signal an unrelated process.
    """
    # Fail closed: never signal an unverified PID or guess its descendants when neither pgid nor root_birth is verified.
    if pgid is None and root_birth is None:
        return ()
    targets: dict[int, tuple[psutil.Process, float]] = {}

    def _snapshot_targets() -> None:
        if root_birth is None:
            return
        try:
            root = psutil.Process(root_pid)
            r_birth = root.create_time()
            if r_birth != root_birth:
                return
            targets.setdefault(root_pid, (root, r_birth))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return
        for child in collect_verified_descendants(root_pid):
            birth = _safe_birth(child)
            if birth is not None:
                targets.setdefault(child.pid, (child, birth.create_time))

    _snapshot_targets()
    signaled: set[int] = set()

    # Step 1: SIGTERM process group and verified descendants.
    if pgid is not None and pgid > 0:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGTERM)

    for pid, (proc, birth) in list(targets.items()):
        if _still_same_process(proc, birth):
            try:
                proc.terminate()
                signaled.add(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    # Wait up to grace_seconds for clean exit (checking both tracked targets and pgid).
    deadline = time.monotonic() + max(grace_seconds, 0.0)
    while time.monotonic() < deadline:
        _snapshot_targets()
        alive = [(pid, proc, birth) for pid, (proc, birth) in targets.items() if _still_same_process(proc, birth)]
        if not alive and not _pgid_alive(pgid):
            break
        time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))

    # Step 2: SIGKILL any stubborn survivors (group + individual verified PIDs).
    _snapshot_targets()
    survivors = [(pid, proc, birth) for pid, (proc, birth) in targets.items() if _still_same_process(proc, birth)]
    if survivors or _pgid_alive(pgid):
        if pgid is not None and pgid > 0:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGKILL)
        for pid, proc, birth in survivors:
            if _still_same_process(proc, birth):
                try:
                    proc.kill()
                    signaled.add(pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        if survivors:
            psutil.wait_procs([proc for _pid, proc, _birth in survivors], timeout=0.5)

    return tuple(sorted(signaled))


def run_managed_command(
    command: Sequence[str],
    *,
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    stdin_text: str | None = None,
    timeout_seconds: float | None = None,
    grace_seconds: float = 0.5,
    on_receipt: Callable[[ProcessReceipt], None] | None = None,
) -> ProcessReceipt:
    """Execute ``command`` under strict session/process-group custody with guaranteed tree reaping."""
    cmd_tuple = tuple(str(arg) for arg in command)
    if not cmd_tuple:
        raise ValueError("command must be non-empty")
    cwd_str = str(cwd) if cwd is not None else os.getcwd()
    start = time.monotonic()

    proc = subprocess.Popen(
        cmd_tuple,
        cwd=cwd_str,
        env=dict(env) if env is not None else None,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )

    pgid: int | None
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = proc.pid

    root_birth: float | None = None
    births: dict[int, ProcessBirth] = {}
    try:
        ps_root = psutil.Process(proc.pid)
        root_birth = ps_root.create_time()
        births[proc.pid] = ProcessBirth(pid=proc.pid, create_time=root_birth)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass

    stdout = ""
    stderr = ""
    timed_out = False
    cancelled = False
    reaped: tuple[int, ...] = ()

    with _ACTIVE_LOCK:
        _ACTIVE_CHILDREN[proc.pid] = (pgid, root_birth)

    prior_sigterm: Any = None
    installed_sigterm = False
    if threading.current_thread() is threading.main_thread():
        try:
            prior_sigterm = signal.getsignal(signal.SIGTERM)

            def _on_sigterm(_signum: int, _frame: Any) -> None:
                raise SystemExit(143)

            signal.signal(signal.SIGTERM, _on_sigterm)
            installed_sigterm = True
        except (OSError, ValueError):
            installed_sigterm = False

    try:
        stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout_seconds)
        # Reap any lingering background grandchildren left behind after the leader exited.
        for child in collect_verified_descendants(proc.pid):
            birth = _safe_birth(child)
            if birth is not None:
                births.setdefault(birth.pid, birth)
        reaped = terminate_process_tree(proc.pid, pgid=pgid, root_birth=root_birth, grace_seconds=grace_seconds)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        for child in collect_verified_descendants(proc.pid):
            birth = _safe_birth(child)
            if birth is not None:
                births.setdefault(birth.pid, birth)
        reaped = terminate_process_tree(proc.pid, pgid=pgid, root_birth=root_birth, grace_seconds=grace_seconds)
        try:
            tail_out, tail_err = proc.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            tail_out, tail_err = "", ""
        raw_out = exc.stdout if isinstance(exc.stdout, str) else ""
        raw_err = exc.stderr if isinstance(exc.stderr, str) else ""
        stdout = raw_out + (tail_out or "")
        stderr = raw_err + (tail_err or "")
    except BaseException:
        cancelled = True
        terminate_process_tree(proc.pid, pgid=pgid, root_birth=root_birth, grace_seconds=grace_seconds)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=1.0)
        raise
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_CHILDREN.pop(proc.pid, None)
        if installed_sigterm:
            with contextlib.suppress(OSError, ValueError):
                signal.signal(signal.SIGTERM, prior_sigterm)

    duration = max(0.0, time.monotonic() - start)
    receipt = ProcessReceipt(
        command=cmd_tuple,
        cwd=cwd_str,
        pid=proc.pid,
        pgid=pgid,
        exit_code=proc.returncode,
        timed_out=timed_out,
        cancelled=cancelled,
        duration_seconds=duration,
        stdout=stdout,
        stderr=stderr,
        reaped_pids=reaped,
        spawned_births=tuple(sorted(births.values(), key=lambda b: b.pid)),
    )
    if on_receipt is not None:
        on_receipt(receipt)
    return receipt


def check_codex_sandbox_version(version_output: str) -> tuple[int, int, int]:
    """Verify Codex CLI version meets minimum sandbox requirement (>= 0.160.0)."""
    match = _CODEX_VERSION_RE.search((version_output or "").strip())
    if not match:
        raise BackendUnavailableError(
            f"codex_artifacts requires Codex CLI >= 0.160.0 (found {version_output!r}); no request was launched"
        )
    parsed = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if parsed < CODEX_MIN_SANDBOX_VERSION:
        raise BackendUnavailableError(
            f"codex_artifacts requires Codex CLI >= 0.160.0 (found {parsed[0]}.{parsed[1]}.{parsed[2]}); "
            "no request was launched"
        )
    return parsed


def check_safe_operational_path(root: Path, path: Path, *, expect_dir: bool = False) -> Path:
    """Reject path traversal, symlink components (including dangling), and hard-link aliases under ``root``."""
    if ".." in path.parts:
        raise ValueError(f"operational path {path} must not contain '..' traversal")
    root_resolved = root.resolve()
    raw_root = root.absolute()
    raw_path = path.absolute()
    relative: Path | None = None
    for base in (root_resolved, raw_root):
        try:
            relative = raw_path.relative_to(base)
            break
        except ValueError:
            continue
    if relative is None:
        raise ValueError(f"operational path {path} escapes root {root}")
    if not relative.parts or ".." in relative.parts:
        raise ValueError(f"operational path {path} must be a strict descendant of {root}")
    current = root_resolved
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"operational path contains a symlink: {current}")
    try:
        info = current.lstat()
    except FileNotFoundError:
        return current
    if expect_dir:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"operational directory is not a directory: {current}")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"operational file must be a regular non-hardlinked file: {current}")
    return current


def check_safe_report_path(workspace: Path, report_path: Path) -> Path:
    """Validate an assigned report path (inside or outside ``workspace``) against symlinks and hardlinks."""
    if ".." in report_path.parts:
        raise ValueError(f"assigned report path must not contain '..' traversal: {report_path}")
    ws_resolved = workspace.resolve()
    ws_raw = workspace.absolute()
    report_abs = report_path.absolute()
    if report_abs.is_relative_to(ws_resolved) or report_abs.is_relative_to(ws_raw):
        return check_safe_operational_path(workspace, report_abs, expect_dir=False)
    if report_abs.is_symlink():
        raise ValueError(f"assigned report must not be a symlink: {report_abs}")
    try:
        info = report_abs.lstat()
    except FileNotFoundError:
        return report_abs
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"assigned report must be a regular non-hardlinked file: {report_abs}")
    return report_abs


def codex_sandbox_args(
    *,
    readonly: bool,
    workspace: Path,
    report_path: Path | None = None,
) -> list[str]:
    """Build safe Codex CLI sandbox arguments, unconditionally rejecting symlinked/hardlinked report paths."""
    base = ["--ignore-user-config"]
    if report_path is not None:
        check_safe_report_path(workspace, report_path)
    if not readonly:
        return [*base, "--sandbox", "workspace-write"]
    return [*base, "--sandbox", "read-only"]
