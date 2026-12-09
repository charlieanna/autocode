"""Worker lease fencing and uncertain external-launch custody journal.

Guarantees:
1. Only one live controller worker may own a run directory at a time (``O_CREAT | O_EXCL``
   lock serialization + PID & ``psutil`` process birth-time liveness checks).
2. Dead/crashed worker leases are safely reclaimed with a strictly incrementing ``lease_epoch``.
3. Every state write verifies the caller still holds the active ``lease_epoch`` (fencing out
   any stalled zombie worker).
4. External provider launches are journaled atomically BEFORE spawning (``inflight_launch.json``)
   and reconciled deterministically on crash/restart using ``source_tree_sha256``.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import tempfile
import time
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import psutil

from autocode.worktree.tree_sha import snapshot_source_tree

ReconcileAction = Literal["consume_report", "resume_verify", "retry_stage"]


class LeaseError(RuntimeError):
    """Base error for worker lease fencing failures."""


class LeaseConflictError(LeaseError):
    """Raised when another live worker currently holds the run lease."""


class LeaseFencedError(LeaseError):
    """Raised when a worker attempts a mutation after its lease epoch was superseded."""


@dataclass(frozen=True, slots=True)
class WorkerLease:
    """Durable ownership record for one controller worker process."""

    run_id: str
    worker_id: str
    pid: int
    birth_time: float
    hostname: str
    lease_epoch: int
    acquired_at: float
    heartbeat_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class InflightLaunch:
    """Durable pre-launch journal entry written BEFORE spawning a provider subprocess."""

    launch_id: str
    role: str
    phase: str
    backend: str
    model: str
    readonly: bool
    started_at: float
    before_tree_sha256: str
    report_path: str | None
    lease_epoch: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class LaunchReconciliation:
    """Deterministic crash-recovery diagnosis for an interrupted external provider launch."""

    launch: InflightLaunch
    workspace_mutated: bool
    report_present: bool
    action: ReconcileAction
    detail: str


def _lease_path(run_dir: Path) -> Path:
    return Path(run_dir).resolve() / "lease.json"


def _lock_path(run_dir: Path) -> Path:
    return Path(run_dir).resolve() / ".lease.lock"


def _inflight_path(run_dir: Path) -> Path:
    return Path(run_dir).resolve() / "inflight_launch.json"


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _current_pid_birth(pid: int) -> float | None:
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return None
        return float(proc.create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None


def is_lease_owner_alive(lease: WorkerLease, *, stale_ttl_seconds: float | None = None) -> bool:
    """Return True iff the local process owning ``lease`` is still live with matching birth time."""
    if stale_ttl_seconds is not None and (time.time() - lease.heartbeat_at) > stale_ttl_seconds:
        return False
    if lease.hostname and lease.hostname != socket.gethostname():
        # Remote host lease cannot be verified via local PID; respect TTL when given, else treat as live.
        return True
    actual_birth = _current_pid_birth(lease.pid)
    if actual_birth is None:
        return False
    return abs(actual_birth - lease.birth_time) < 1e-3


def read_lease(run_dir: Path) -> WorkerLease | None:
    path = _lease_path(run_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, Mapping):
        return None
    try:
        return WorkerLease(
            run_id=str(data["run_id"]),
            worker_id=str(data["worker_id"]),
            pid=int(data["pid"]),
            birth_time=float(data["birth_time"]),
            hostname=str(data.get("hostname") or ""),
            lease_epoch=int(data["lease_epoch"]),
            acquired_at=float(data["acquired_at"]),
            heartbeat_at=float(data["heartbeat_at"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


@contextlib.contextmanager
def _exclusive_lock(run_dir: Path, *, timeout_seconds: float = 5.0) -> Iterator[None]:
    lock = _lock_path(run_dir)
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(timeout_seconds, 0.1)
    fd: int | None = None
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(fd, f"{os.getpid()}\n".encode())
            os.close(fd)
            fd = None
            break
        except FileExistsError:
            # Reclaim abandoned lock file if older than 10s.
            with contextlib.suppress(OSError):
                if (time.time() - lock.stat().st_mtime) > 10.0:
                    lock.unlink(missing_ok=True)
                    continue
            if time.monotonic() >= deadline:
                raise LeaseConflictError(f"timed out acquiring lease lock: {lock}") from None
            time.sleep(0.01)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink(missing_ok=True)


def acquire_lease(
    run_dir: Path,
    run_id: str,
    *,
    worker_id: str | None = None,
    stale_ttl_seconds: float | None = 3600.0,
) -> WorkerLease:
    """Atomically acquire or reclaim the worker lease for ``run_dir``."""
    pid = os.getpid()
    birth = _current_pid_birth(pid)
    if birth is None:
        raise LeaseError("unable to read current process birth time for lease ownership")
    now = time.time()
    host = socket.gethostname()
    wid = worker_id or f"worker-{pid}-{uuid.uuid4().hex[:8]}"

    with _exclusive_lock(run_dir):
        existing = read_lease(run_dir)
        next_epoch = 1
        if existing is not None:
            if is_lease_owner_alive(existing, stale_ttl_seconds=stale_ttl_seconds):
                raise LeaseConflictError(
                    f"run {run_id!r} is already owned by live worker {existing.worker_id!r} "
                    f"(pid={existing.pid}, epoch={existing.lease_epoch})"
                )
            next_epoch = existing.lease_epoch + 1
        lease = WorkerLease(
            run_id=run_id,
            worker_id=wid,
            pid=pid,
            birth_time=birth,
            hostname=host,
            lease_epoch=next_epoch,
            acquired_at=now,
            heartbeat_at=now,
        )
        _atomic_write_json(_lease_path(run_dir), lease.to_dict())
        return lease


def verify_lease(run_dir: Path, lease: WorkerLease) -> None:
    """Raise ``LeaseFencedError`` if ``lease`` is no longer the active epoch in ``run_dir``."""
    current = read_lease(run_dir)
    if (
        current is None
        or current.worker_id != lease.worker_id
        or current.lease_epoch != lease.lease_epoch
        or current.pid != lease.pid
    ):
        raise LeaseFencedError(
            f"worker {lease.worker_id!r} (epoch={lease.lease_epoch}) was fenced out by "
            f"{current.worker_id if current else 'none'!r} (epoch={current.lease_epoch if current else None})"
        )


def heartbeat_lease(run_dir: Path, lease: WorkerLease) -> WorkerLease:
    """Refresh ``heartbeat_at`` if and only if ``lease`` is still active."""
    with _exclusive_lock(run_dir):
        verify_lease(run_dir, lease)
        refreshed = WorkerLease(
            run_id=lease.run_id,
            worker_id=lease.worker_id,
            pid=lease.pid,
            birth_time=lease.birth_time,
            hostname=lease.hostname,
            lease_epoch=lease.lease_epoch,
            acquired_at=lease.acquired_at,
            heartbeat_at=time.time(),
        )
        _atomic_write_json(_lease_path(run_dir), refreshed.to_dict())
        return refreshed


def release_lease(run_dir: Path, lease: WorkerLease) -> None:
    """Release ``lease`` if and only if it is still the active owner."""
    with _exclusive_lock(run_dir):
        current = read_lease(run_dir)
        if current is None:
            return
        if current.worker_id != lease.worker_id or current.lease_epoch != lease.lease_epoch:
            raise LeaseFencedError(f"cannot release lease owned by {current.worker_id!r} (epoch={current.lease_epoch})")
        _lease_path(run_dir).unlink(missing_ok=True)


def record_inflight_launch(
    run_dir: Path,
    lease: WorkerLease,
    *,
    role: str,
    phase: str,
    backend: str,
    model: str,
    readonly: bool,
    workspace: Path,
    report_path: Path | None = None,
) -> InflightLaunch:
    """Write an atomic pre-launch journal record BEFORE launching an external provider CLI."""
    verify_lease(run_dir, lease)
    before_sha = snapshot_source_tree(workspace).sha256
    entry = InflightLaunch(
        launch_id=uuid.uuid4().hex[:16],
        role=role,
        phase=phase,
        backend=backend,
        model=model,
        readonly=readonly,
        started_at=time.time(),
        before_tree_sha256=before_sha,
        report_path=str(report_path) if report_path is not None else None,
        lease_epoch=lease.lease_epoch,
    )
    _atomic_write_json(_inflight_path(run_dir), entry.to_dict())
    return entry


def read_inflight_launch(run_dir: Path) -> InflightLaunch | None:
    path = _inflight_path(run_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, Mapping):
        return None
    try:
        return InflightLaunch(
            launch_id=str(data["launch_id"]),
            role=str(data["role"]),
            phase=str(data["phase"]),
            backend=str(data["backend"]),
            model=str(data["model"]),
            readonly=bool(data["readonly"]),
            started_at=float(data["started_at"]),
            before_tree_sha256=str(data["before_tree_sha256"]),
            report_path=str(data["report_path"]) if data.get("report_path") else None,
            lease_epoch=int(data["lease_epoch"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def clear_inflight_launch(run_dir: Path, lease: WorkerLease) -> None:
    """Clear the pre-launch journal once the provider subprocess finished and state advanced."""
    verify_lease(run_dir, lease)
    _inflight_path(run_dir).unlink(missing_ok=True)


def reconcile_inflight_launch(run_dir: Path, workspace: Path) -> LaunchReconciliation | None:
    """Diagnose an interrupted external launch after worker crash/restart without losing work."""
    entry = read_inflight_launch(run_dir)
    if entry is None:
        return None
    live_sha = snapshot_source_tree(workspace).sha256
    mutated = live_sha != entry.before_tree_sha256
    report_ok = bool(
        entry.report_path and Path(entry.report_path).is_file() and Path(entry.report_path).stat().st_size > 0
    )
    if not entry.readonly and mutated:
        return LaunchReconciliation(
            launch=entry,
            workspace_mutated=True,
            report_present=report_ok,
            action="resume_verify",
            detail=(
                f"interrupted {entry.role} ({entry.backend}/{entry.model}) left modified workspace; "
                "proceed directly to deterministic verification without discarding edits"
            ),
        )
    if entry.readonly and report_ok and not mutated:
        return LaunchReconciliation(
            launch=entry,
            workspace_mutated=False,
            report_present=True,
            action="consume_report",
            detail=f"interrupted {entry.role} already wrote a complete report file; consume without re-billing",
        )
    return LaunchReconciliation(
        launch=entry,
        workspace_mutated=mutated,
        report_present=report_ok,
        action="retry_stage",
        detail=f"interrupted {entry.role} ({entry.backend}/{entry.model}) left no completed output; safe to retry",
    )
