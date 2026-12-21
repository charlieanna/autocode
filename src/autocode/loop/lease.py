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
import errno
import fcntl
import json
import os
import socket
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import psutil

from autocode.providers import redact_secrets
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
    milestone_id: str = ""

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


def _epoch_path(run_dir: Path) -> Path:
    return Path(run_dir).resolve() / "lease-epoch.json"


def _lock_path(run_dir: Path) -> Path:
    return Path(run_dir).resolve() / ".lease.flock"


def _inflight_path(run_dir: Path) -> Path:
    return Path(run_dir).resolve() / "inflight_launch.json"


def _read_durable_epoch(run_dir: Path) -> int:
    path = _epoch_path(run_dir)
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if isinstance(data, Mapping):
        raw = data.get("epoch")
        if isinstance(raw, int) and type(raw) is not bool and raw >= 0:
            return raw
    return 0


def _write_durable_epoch(run_dir: Path, epoch: int) -> None:
    _atomic_write_json(_epoch_path(run_dir), {"epoch": epoch})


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


def _probe_pid_birth(pid: int) -> tuple[str, float | None]:
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return ("dead", None)
        return ("alive", float(proc.create_time()))
    except psutil.AccessDenied:
        return ("access_denied", None)
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return ("dead", None)


def _current_pid_birth(pid: int) -> float | None:
    _state, birth = _probe_pid_birth(pid)
    return birth


def is_lease_owner_alive(lease: WorkerLease, *, stale_ttl_seconds: float | None = None) -> bool:
    """Return True iff the process owning ``lease`` is still live.

    On the local host, a live PID with matching ``psutil`` birth time is authoritative (so a
    long stage never loses its lease solely because a heartbeat was delayed). If probing a local
    PID fails with ``AccessDenied``, or for remote host leases whose PID cannot be probed locally,
    ``stale_ttl_seconds`` governs expiration so a live worker is never misclassified as dead.
    """
    if lease.hostname and lease.hostname != socket.gethostname():
        return not (stale_ttl_seconds is not None and (time.time() - lease.heartbeat_at) > stale_ttl_seconds)
    probe_state, actual_birth = _probe_pid_birth(lease.pid)
    if probe_state == "access_denied":
        return not (stale_ttl_seconds is not None and (time.time() - lease.heartbeat_at) > stale_ttl_seconds)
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
def run_dir_lock(run_dir: Path, *, timeout_seconds: float = 5.0) -> Iterator[None]:
    """Serialize mutations using flock, or exclusive creation where flock is unsupported."""
    lock = _lock_path(run_dir)
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(timeout_seconds, 0.1)
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR, 0o600), "r+") as handle:
        fallback = lock.with_suffix(".exclusive")
        exclusive = False
        while True:
            try:
                if exclusive:
                    os.close(os.open(fallback, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if not exclusive and error.errno in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP):
                    exclusive = True
                    continue
                if not isinstance(error, FileExistsError if exclusive else BlockingIOError):
                    raise
                if time.monotonic() >= deadline:
                    raise LeaseConflictError(f"timed out acquiring run_dir lock: {lock}") from None
                time.sleep(0.01)
        try:
            yield
        finally:
            if exclusive:
                fallback.unlink()


class LeaseKeeper:
    """Background heartbeat keeper refreshing ``WorkerLease`` throughout long stages/proofs."""

    def __init__(self, run_dir: Path, lease: WorkerLease, *, interval_seconds: float = 30.0) -> None:
        self._run_dir = Path(run_dir).resolve()
        self._lease = lease
        self._interval = max(0.05, interval_seconds)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.fenced_error: LeaseFencedError | None = None

    @property
    def lease(self) -> WorkerLease:
        return self._lease

    def _beat(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._lease = heartbeat_lease(self._run_dir, self._lease)
            except LeaseFencedError as err:
                self.fenced_error = err
                return
            except OSError:
                return

    def __enter__(self) -> LeaseKeeper:
        self._thread = threading.Thread(target=self._beat, name="autocode-lease-heartbeat", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        del exc_type, exc, tb
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def acquire_lease(
    run_dir: Path,
    run_id: str,
    *,
    worker_id: str | None = None,
    stale_ttl_seconds: float | None = 3600.0,
) -> WorkerLease:
    """Atomically acquire or reclaim the worker lease for ``run_dir`` with monotonic epoch."""
    pid = os.getpid()
    birth = _current_pid_birth(pid)
    if birth is None:
        raise LeaseError("unable to read current process birth time for lease ownership")
    now = time.time()
    host = socket.gethostname()
    wid = worker_id or f"worker-{pid}-{uuid.uuid4().hex[:8]}"

    with run_dir_lock(run_dir):
        existing = read_lease(run_dir)
        durable_epoch = _read_durable_epoch(run_dir)
        next_epoch = durable_epoch + 1
        if existing is not None:
            if is_lease_owner_alive(existing, stale_ttl_seconds=stale_ttl_seconds):
                raise LeaseConflictError(
                    f"run {run_id!r} is already owned by live worker {existing.worker_id!r} "
                    f"(pid={existing.pid}, epoch={existing.lease_epoch})"
                )
            next_epoch = max(next_epoch, existing.lease_epoch + 1)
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
        _write_durable_epoch(run_dir, next_epoch)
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
    with run_dir_lock(run_dir):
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
    """Release ``lease`` if and only if it is still the active owner (preserving durable epoch)."""
    with run_dir_lock(run_dir):
        current = read_lease(run_dir)
        if current is None:
            return
        if current.worker_id != lease.worker_id or current.lease_epoch != lease.lease_epoch:
            raise LeaseFencedError(f"cannot release lease owned by {current.worker_id!r} (epoch={current.lease_epoch})")
        _lease_path(run_dir).unlink(missing_ok=True)


def _stop_request_path(run_dir: Path) -> Path:
    return Path(run_dir).resolve() / "stop-requested.json"


def request_stop(run_dir: Path, detail: str = "Stopped by user.") -> dict[str, Any]:
    """Record a durable cooperative stop request for a live run (redacting any secret values)."""
    cleaned_detail = redact_secrets(str(detail or "Stopped by user."), env=os.environ)
    payload: dict[str, Any] = {"detail": cleaned_detail, "requested_at": time.time()}
    _atomic_write_json(_stop_request_path(run_dir), payload)
    return payload


def read_stop_request(run_dir: Path) -> dict[str, Any] | None:
    """Return the pending stop request payload if present, else ``None``."""
    p = _stop_request_path(run_dir)
    if not p.is_file() or p.is_symlink():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def clear_stop_request(run_dir: Path) -> None:
    """Remove any pending stop request marker."""
    _stop_request_path(run_dir).unlink(missing_ok=True)


def signal_live_lease_owner(run_dir: Path) -> bool:
    """Send ``SIGTERM`` to the verified live lease owner PID (checking birth time against PID reuse)."""
    existing = read_lease(run_dir)
    if existing is None or existing.pid == os.getpid():
        return False
    if not is_lease_owner_alive(existing):
        return False
    try:
        proc = psutil.Process(existing.pid)
        if abs(proc.create_time() - existing.birth_time) > 2.0:
            return False
        proc.terminate()
        return True
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return False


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
    milestone_id: str = "",
) -> InflightLaunch:
    """Write an atomic pre-launch journal record BEFORE launching an external provider CLI."""
    before_sha = snapshot_source_tree(workspace).sha256
    with run_dir_lock(run_dir):
        verify_lease(run_dir, lease)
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
            milestone_id=milestone_id,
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
            milestone_id=str(data.get("milestone_id") or ""),
        )
    except (KeyError, TypeError, ValueError):
        return None


def clear_inflight_launch(run_dir: Path, lease: WorkerLease) -> None:
    """Clear the pre-launch journal once the provider subprocess finished and state advanced."""
    with run_dir_lock(run_dir):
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
