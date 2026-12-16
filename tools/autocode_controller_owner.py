"""The birth-bound owner of one CLI invocation and its saved exit boundary.

Only the holder of the existing run lock starts/finishes an owner. Status
inspects without writes; an advancing caller persists a projected lost-owner
pause under that lock. No process is signalled and unknown inspection is never
treated as absence. Deliberate user-action/unit exits retain a ready receipt.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import stat
import uuid
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_checkout_lock as checkout_lock
    from . import autocode_process as processes
    from . import autocode_run_status as run_status
    from . import autocode_supervision as supervision
    from . import autocode_util as util
except ImportError:
    import autocode_checkout_lock as checkout_lock
    import autocode_process as processes
    import autocode_run_status as run_status
    import autocode_supervision as supervision
    import autocode_util as util

FILE = "controller-owner.json"
STATUS = "PAUSED_CONTROLLER_EXIT"
COMPLETE = ("TASK_COMPLETE", "COMPLETE")
# What a deliberate ready handoff's receipt and its inspection say (#3883).
READY_REASON = "Saved user action or unit handoff is ready to advance"
HELD_REASON = "Checkpoint persistence outcome held"
REASON_LIMIT = 500
MAX_BYTES = 16384
# A launch marker also retains argv/context; its process identities use the same
# strict reader, but it is not a small controller receipt. Keep both bounds finite.
MAX_PROCESS_MARKER_BYTES = 1024 * 1024
_owners: dict[str, Owner] = {}
_MISSING = object()


def now():
    return dt.datetime.now(dt.UTC).isoformat()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Controller receipt has duplicate fields")
        result[key] = value
    return result


READ_ATTEMPTS = 4


def _read_json(path, *, max_bytes=MAX_BYTES):
    """One consistent read of the receipt, or ValueError.

    The controller replaces the receipt atomically, so a viewer's read can straddle a checkpoint:
    the file it opened is no longer the one at the path. That is a moment, not a lost owner;
    read again a bounded number of times before reporting the ownership as uninspectable (#2304).
    """
    for attempt in range(READ_ATTEMPTS):
        try:
            before = path.lstat()
        except FileNotFoundError:
            return _MISSING
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > max_bytes:
            raise ValueError("Controller receipt is not a bounded owned regular file")
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                opened = os.fstat(stream.fileno())
                data = stream.read(max_bytes + 1)
                finished = os.fstat(stream.fileno())
            after = path.lstat()
        except FileNotFoundError:
            if attempt + 1 == READ_ATTEMPTS:
                raise
            continue  # replaced between the stat and the open: read the new one
        fields = ("st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        if all(getattr(before, key) == getattr(value, key) for value in (opened, finished, after) for key in fields):
            break
        if attempt + 1 == READ_ATTEMPTS:
            raise ValueError("Controller receipt changed while inspected")
    if len(data) != before.st_size or len(data) > max_bytes:
        raise ValueError("Controller receipt was not read completely")
    value = json.loads(
        data,
        object_pairs_hook=_object,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Nonfinite controller receipt")),
    )
    return value


def _hex(value, length):
    return isinstance(value, str) and len(value) == length and all(char in "0123456789abcdef" for char in value)


def _timestamp(value):
    return isinstance(value, str) and dt.datetime.fromisoformat(value).utcoffset() is not None


def _read(run_dir):
    value = _read_json(Path(run_dir) / FILE)
    if value is _MISSING:
        return None
    identity = value.get("identity") if isinstance(value, dict) else None
    required = {
        "schema",
        "id",
        "identity",
        "started_at",
        "last_checkpoint_at",
        "last_stage",
        "checkpoint",
        "disposition",
        "exit_code",
        "exited_at",
        "reason",
    }
    if (
        not isinstance(value, dict)
        or not required <= value.keys()
        or type(value.get("schema")) is not int
        or value["schema"] != 1
        or not isinstance(identity, dict)
        or type(identity.get("pid")) is not int
        or identity["pid"] <= 0
        or type(identity.get("birth_identity")) not in (int, float)
        or identity["birth_identity"] <= 0
        or not math.isfinite(identity["birth_identity"])
        or value.get("disposition") not in ("running", "ready", "boundary", "unexpected")
        or ("can_interrupt" in value and type(value["can_interrupt"]) is not bool)
        or not _hex(value.get("id"), 32)
        or not _hex(value.get("checkpoint"), 64)
        or not _timestamp(value.get("started_at"))
        or not _timestamp(value.get("last_checkpoint_at"))
        or (value.get("last_stage") is not None and not isinstance(value["last_stage"], str))
        or (value.get("reason") is not None and not isinstance(value["reason"], str))
        or (value.get("exit_code") is not None and type(value["exit_code"]) is not int)
        or (value["disposition"] == "running" and (value["exit_code"] is not None or value["exited_at"] is not None))
        or (value["disposition"] != "running" and not _timestamp(value.get("exited_at")))
        or (value["disposition"] == "ready" and value["exit_code"] not in (0, 2))
    ):
        raise ValueError("Controller receipt has invalid ownership metadata")
    return value


def ready_for(state: RunState, run_dir) -> bool:
    """True when the last controller exited on purpose after saving this exact checkpoint (a user action
    or unit handoff): the run advances only when someone runs its next command (#2332). A read of the
    receipt alone, no process table, so run inventories can afford it; unreadable means False."""
    try:
        receipt = _read(run_dir)
    except (OSError, ValueError, TypeError):
        return False
    return bool(receipt and receipt["disposition"] == "ready" and receipt["checkpoint"] == util.digest(state))


@contextlib.contextmanager
def _free_lock(path):
    """Probe an existing kernel lock without creating or rewriting its file."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        yield True
        return
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Controller exclusion lock is not a regular file")
        try:
            util.lock_file(stream.fileno())
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            util.unlock_file(stream.fileno())


def workers_state(state: RunState, run_dir):
    """Distinguish positively live workers from absent or uninspectable ownership."""
    invalid = {"kind": "unknown", "reason": "Provider ownership metadata is invalid", "checked_workers": False}
    try:
        entries = []
        for record in (state.get("active_stage"), state.get("active_runner_check")):
            if record:
                if not isinstance(record, dict):
                    return invalid
                entries.append(record)
        batch = state.get("orchestration_batch")
        if batch is not None:
            if not isinstance(batch, dict) or not isinstance(batch.get("workers", []), list):
                return invalid
            for record in batch.get("workers", []):
                if not isinstance(record, dict):
                    return invalid
                if record.get("pid") or record.get("processes") or record.get("supervision"):
                    entries.append(record)
        receipt_states = []
        for record in list(entries):
            meta = record.get("supervision")
            if isinstance(meta, dict) and "receipt" in meta:
                rec_obs = supervision.receipt_state(meta)["processes"]
                if rec_obs is not None:
                    receipt_states.append(rec_obs)
        uncertain = False
        if run_dir is not None:
            marker = _read_json(Path(run_dir) / "active-processes.json", max_bytes=MAX_PROCESS_MARKER_BYTES)
            if marker is not _MISSING:
                if (
                    not isinstance(marker, dict)
                    or not isinstance(marker.get("processes"), list)
                    or not marker["processes"]
                ):
                    uncertain = True
                else:
                    entries.append({"processes": marker["processes"]})
        checked_workers = False
        observations = [
            (processes.recorded_worker_state(record), processes.has_recorded_workers(record)) for record in entries
        ] + [(obs, True) for obs in receipt_states]
        for observed, counts_as_worker in observations:
            if observed.get("checked") is True and observed.get("alive") is True:
                return {
                    "kind": "busy",
                    "reason": "Birth-bound provider workers are still alive",
                    "checked_workers": True,
                }
            if observed.get("checked") is not True or observed.get("alive") is not False:
                uncertain = True
            elif counts_as_worker:
                checked_workers = True
        if uncertain:
            return {
                "kind": "unknown",
                "reason": "Provider ownership cannot be verified absent",
                "checked_workers": False,
            }
        return {"kind": "absent", "reason": None, "checked_workers": checked_workers}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, processes.ProcessError) as error:
        return {
            "kind": "unknown",
            "reason": f"Provider ownership could not be inspected: {error}",
            "checked_workers": False,
        }


def clear_dead_worker_marker(run_dir) -> bool:
    """Remove stale active-processes.json only when every recorded process is freshly confirmed dead."""
    if run_dir is None:
        return False
    path = Path(run_dir) / "active-processes.json"
    try:
        marker = _read_json(path, max_bytes=MAX_PROCESS_MARKER_BYTES)
    except (OSError, ValueError, TypeError):
        return False
    if marker is _MISSING or not isinstance(marker, dict):
        return False
    rows = marker.get("processes")
    if not isinstance(rows, list) or not rows:
        return False
    observed = processes.recorded_worker_state({"processes": rows})
    if observed.get("checked") is not True or observed.get("alive") is not False:
        return False
    path.unlink(missing_ok=True)
    return True


def _worker_ownership(state: RunState, run_dir):
    """Distinguish positively live workers from absent or uninspectable ownership."""
    observed = workers_state(state, run_dir)
    return observed["kind"], observed["reason"]


def _completed_stage(state: RunState, run_dir):
    """A collected, accounted report may be rechecked; an uncertain attempt may not."""
    record = state.get("active_stage")
    if (
        not isinstance(record, dict)
        or record.get("accounted") is not True
        or type(record.get("exit_code")) is not int
        or record["exit_code"] != 0
        or record.get("timed_out")
        or not record.get("finished_at")
        or not _timestamp(record["finished_at"])
        or not isinstance(record.get("output"), str)
        or not isinstance(record.get("supervision"), dict)
    ):
        return False
    output = Path(record["output"])
    if output.is_symlink() or not output.is_file() or not output.resolve().is_relative_to(Path(run_dir).resolve()):
        return False
    observed = supervision.observe(record["supervision"])
    if not isinstance(observed, dict) or not isinstance(observed.get("receipt"), dict):
        return False
    receipt = observed["receipt"]
    return (
        receipt.get("phase") == "stopped"
        and receipt.get("cause") in ("provider_stopped", "controller_finished")
        and receipt.get("cleanup_error") is None
        and all(
            isinstance(observed.get(key), dict)
            and observed[key].get("checked") is True
            and observed[key].get("alive") is False
            for key in ("owner", "keeper", "provider")
        )
    )


# The saved statuses in which a run waits on the person's answer or plan approval.
PERSON_WAITS = ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL")


def unpublished_wait(state: RunState, human_projection, run_dir, workspace) -> bool:
    """A run waiting on a decision that reads as RESOLVER_PENDING with nothing to publish it.

    A newer controller reads a question its older writer bound to its own sources as RESOLVER_PENDING
    (``resolver_human.projection``), and an unpublished private proposal sits at RESOLVER_PENDING with
    ``needs_publication`` True. With no live controller, nothing republishes it, so the run waits on the
    person to continue it, not on itself (#4423, #4626). The run inventory, ``autocode wait`` and
    ``autocode events`` read this one answer, so none of them calls it working while the others call it waiting.
    """
    if (human_projection or {}).get("status") != "RESOLVER_PENDING":
        return False
    if state.get("status") not in PERSON_WAITS and not (human_projection or {}).get("needs_publication"):
        return False
    return inspect(state, run_dir, workspace).get("kind") not in ("running", "busy", "unknown")


def inspect(state: RunState, run_dir, workspace, *, run_locked=False, checkout_locked=False):
    """Fresh read-only controller inspection; no saved status substitutes for it."""
    result = {
        "kind": "unknown",
        "reason": "Controller inspection unavailable",
        "receipt": None,
        "persisted_status": state.get("status"),
        "checked": False,
        "alive": None,
        "completed_stage": False,
    }
    try:
        receipt = _read(run_dir)
        result["receipt"] = deepcopy(receipt)
        if not receipt and state.get("status") != "RUNNING":
            result.update(kind="boundary", reason="Saved task boundary has no legacy controller receipt")
            return result
        if receipt:
            table = processes.process_table({receipt["identity"]["pid"]})
            row = table.get(receipt["identity"]["pid"])
            alive = bool(
                row and processes.matches(receipt["identity"], row) and not row.get("state", "").startswith("Z")
            )
            result.update(checked=True, alive=alive)
            if alive and receipt["disposition"] == "running":
                result.update(kind="running", reason="Birth-bound controller is alive")
                return result
            if (
                receipt["disposition"] == "ready"
                and receipt["exit_code"] in (0, 2)
                and receipt["checkpoint"] == util.digest(state)
            ):
                result.update(kind="ready", reason=READY_REASON)
                return result
            if state.get("status") != "RUNNING":
                result.update(kind="boundary", reason="Controller reached the saved task boundary")
                return result
            if alive:
                result["reason"] = "Saved owner has not finished returning"
                return result
        run_probe = contextlib.nullcontext(True) if run_locked else _free_lock(Path(run_dir) / "writer.lock")
        with run_probe as free:
            if not free:
                result.update(kind="busy", reason="Another controller holds the run lock")
                return result
            checkout_probe = (
                contextlib.nullcontext(True)
                if run_locked and checkout_locked
                else _free_lock(checkout_lock.lock_path(workspace))
            )
            with checkout_probe as free:
                if not free:
                    result.update(kind="busy", reason="Another controller or provider holds the checkout lock")
                    return result
                ownership, reason = _worker_ownership(state, run_dir)
                if ownership != "absent":
                    result.update(kind=ownership, reason=reason)
                    return result
                # A disappeared birth or a legacy checkpoint with both free
                # exclusion locks can be recovered without guessing an exit code.
                result.update(
                    kind="ended",
                    reason="No controller or provider owns the saved running checkpoint",
                    completed_stage=_completed_stage(state, run_dir),
                )
                return result
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, processes.ProcessError) as error:
        result["reason"] = f"Controller ownership could not be inspected: {error}"
        return result


def project(state: RunState, inspection):
    """A status projection only; callers explicitly persist at writer boundaries."""
    if (
        state.get("status") != "RUNNING"
        or (state.get("active_stage") and not (inspection or {}).get("completed_stage"))
        or state.get("active_runner_check")
        or not inspection
        or inspection["kind"] in ("running", "busy", "ready", "boundary")
    ):
        return state
    shown = deepcopy(state)
    receipt = inspection.get("receipt") or {}
    current_receipt = receipt.get("checkpoint") == util.digest(state)
    code = receipt.get("exit_code") if current_receipt else None
    detail = f"exit code {code}" if code is not None else "exit code unavailable"
    checkpoint = receipt.get("last_stage") if current_receipt else None
    reason = (
        (
            f"Controller ended ({detail}) after {checkpoint or 'the last saved checkpoint'}; "
            "saved work is retained. Use --resume-paused to continue."
        )
        if inspection["kind"] == "ended"
        else inspection["reason"]
    )
    run_status.pause(shown, STATUS if inspection["kind"] == "ended" else "PAUSED_PROCESS_CHECK", reason)
    return shown


def continuing(state: RunState, inspection):
    """A live controller holds a saved stop or closed attempt while applying its next transition.

    A closed provider record can still say RUNNING while its controller archives or validates it;
    a missing accepted report does not make that live controller absent (live VS Code, 2026-11-18).
    A resume or a raised limit can also be in flight (live VS Code
    test, 2026-11-18). The new controller owns the run from the moment it starts, but it saves RUNNING
    only after its checks (the provider's model listing took 60 to 100 seconds), and until then the
    saved stop still named its own resume. A person pressing it again was refused by the run lock.
    Nothing can be taken until that controller saves, so the view names no action meanwhile. A durable
    worker (``execution.mode`` ``durable_local``) is the exception: it stays alive at a saved stop and
    takes the action dispatched to it, so its stop keeps its action. So is this process itself: a
    controller reporting its own saved stop (``--json``) is not another one acting on it."""
    receipt = (inspection or {}).get("receipt") or {}
    closed_attempt = any(
        isinstance(record, dict)
        and isinstance(record.get("finished_at"), str)
        and bool(record["finished_at"])
        and type(record.get("exit_code")) is int
        for record in (state.get("active_stage"), state.get("active_runner_check"))
    )
    return (
        (inspection or {}).get("kind") == "running"
        and (receipt.get("identity") or {}).get("pid") != os.getpid()
        and state.get("status") not in COMPLETE
        and (state.get("status") != "RUNNING" or closed_attempt)
        and ((state.get("execution") or {}).get("mode") in (None, "owned"))
    )


def display(state: RunState, inspection):
    """The one display rule for a saved checkpoint in the run inventory: its status and action (#3287).

    A positively lost controller displays the controller-exit pause exactly where project() above
    concludes it, with that pause's resume, as the run's own --status does. Everything else keeps the
    saved claim: unknown or busy ownership, a live controller, a mid-flight uncertain attempt or active
    runner check the projection will not settle, a saved non-RUNNING boundary, and a deliberate ready
    handoff (#2332). That handoff is not a lost controller: it keeps RUNNING with its continue action,
    as its --status view does, and ``ready_handoff`` marks it so the inventory lists it as Ready to
    continue. A client goes on through consecutive ready boundaries while the status view reads
    RUNNING, so showing the pause there would stop it after one. ``action_state`` is the state whose
    need and next command the viewer shows. Read-only: nothing here persists a projection.
    """
    saved = state.get("status")
    if saved == "RUNNING" and (inspection or {}).get("kind") == "ready":
        return {"status": saved, "action_state": state, "ready_handoff": True}
    if (
        saved == "RUNNING"
        and not (state.get("active_stage") and not (inspection or {}).get("completed_stage"))
        and not state.get("active_runner_check")
    ):
        projected = project(state, inspection)
        if projected is not state and projected.get("status") == STATUS:
            return {"status": STATUS, "action_state": projected, "ready_handoff": False}
    return {"status": saved, "action_state": state, "ready_handoff": False}


def reconcile(state: RunState, run_dir, workspace, persist, *, checkout_locked=False):
    """Called only by an advancing CLI holding its existing run lock."""
    observed = inspect(state, run_dir, workspace, run_locked=True, checkout_locked=checkout_locked)
    shown = project(state, observed)
    if shown is not state:
        cast(dict, state).clear()
        state.update(shown)
        state["paused_at"] = now()
        persist(Path(run_dir) / "state.json", state)
    return observed


def checkpoint(path, state: RunState):
    """Refresh only the current locked invocation after a durable state save."""
    if Path(path).name != "state.json":
        return
    owner = _owners.get(str(Path(path).parent.resolve()))
    if owner is not None:
        owner.checkpoint(state)


def interruptible(inspection):
    """Only the inspected live invocation can attest that it consumes an immediate request."""
    if (
        not isinstance(inspection, dict)
        or inspection.get("kind") != "running"
        or inspection.get("checked") is not True
        or inspection.get("alive") is not True
    ):
        return False
    receipt = inspection.get("receipt")
    return isinstance(receipt, dict) and receipt.get("can_interrupt") is True


class Owner:
    def __init__(self, state: RunState, run_dir, persist, *, can_interrupt: bool = False):
        self.state, self.run_dir, self.persist = state, Path(run_dir), persist
        pid = os.getpid()
        row = processes.process_table({pid}).get(pid)
        if row is None:
            raise processes.ProcessError("Cannot capture controller birth identity")
        self.receipt = {
            "schema": 1,
            "id": uuid.uuid4().hex,
            "identity": processes.identity(row),
            "started_at": now(),
            "last_checkpoint_at": now(),
            "last_stage": None,
            "checkpoint": util.digest(state),
            "disposition": "running",
            "exit_code": None,
            "exited_at": None,
            "reason": None,
        }
        if can_interrupt:
            self.receipt["can_interrupt"] = True
        self.code, self.ready, self.exit_reason = None, False, None
        self._persistence_held = False

    def _save(self):
        util.atomic_json(self.run_dir / "controller-owners" / (self.receipt["id"] + ".json"), self.receipt)
        util.atomic_json(self.run_dir / FILE, self.receipt)

    def checkpoint(self, state: RunState):
        rows = state.get("stages") or []
        self.receipt.update(
            checkpoint=util.digest(state), last_checkpoint_at=now(), last_stage=rows[-1].get("stage") if rows else None
        )
        self._save()

    def hold_persistence(self):
        """Account for this exit without rewriting an uncertain checkpoint."""
        self._persistence_held = True
        self.ready = False

    def result(self, code, *, ready=False, reason=None):
        """Record this exit. ``reason`` is a message the exit has but has not saved as its stop_reason
        (a checkout-lock refusal); an exit whose reason is the saved stop_reason passes none."""
        self.code, self.ready = code, bool(ready and code in (0, 2) and not self._persistence_held)
        self.exit_reason = str(reason) if reason else None
        return code

    def _reason(self, error, saved: RunState, ready):
        """The one rule for the receipt and controller_exit reason, bounded (#3883)."""
        if self._persistence_held:
            return HELD_REASON
        if error is not None:
            return type(error).__name__
        if self.exit_reason:
            reason = self.exit_reason
        elif ready:
            reason = READY_REASON
        else:
            reason = saved.get("stop_reason") or "Saved task boundary"
        return str(reason)[:REASON_LIMIT]

    def __enter__(self):
        key = str(self.run_dir.resolve())
        if key in _owners:
            raise processes.ProcessError("A controller already owns this run in this process")
        # Configuration/validation may hold an unsaved in-memory preview. The
        # owner records the durable checkpoint, which status will inspect.
        self.checkpoint(util.read(self.run_dir / "state.json"))
        _owners[key] = self
        return self

    def __exit__(self, kind, error, traceback):
        try:
            if isinstance(error, util.JSONCommitUncertain):
                self.hold_persistence()
            ready = self.ready and error is None and not self._persistence_held
            if kind is SystemExit and type(error.code) is int:
                self.code = error.code
            elif error is not None:
                self.code = None
            self.receipt.update(
                exit_code=self.code,
                exited_at=now(),
                disposition="ready" if ready else "boundary" if self.state.get("status") != "RUNNING" else "unexpected",
                reason=self._reason(error, self.state, ready),
            )
            if (
                self.state.get("status") == "RUNNING"
                and not self.state.get("active_stage")
                and not self.state.get("active_runner_check")
                and not ready
                and not self._persistence_held
            ):
                code = f"exit code {self.code}" if self.code is not None else "exit code unavailable"
                run_status.pause(
                    self.state,
                    STATUS,
                    f"Controller ended ({code}); saved work is retained. Use --resume-paused to continue.",
                    paused_at=now(),
                )
                self.persist(self.run_dir / "state.json", self.state)
            durable = util.read(self.run_dir / "state.json")
            ready = ready and durable.get("status") == "RUNNING"
            self.receipt.update(
                disposition=(
                    "ready" if ready else "unexpected" if durable.get("status") in ("RUNNING", STATUS) else "boundary"
                ),
                reason=self._reason(error, durable, ready),
            )
            self.checkpoint(durable)
            # Receipt metadata, never prompt/argv/environment/model content.
            try:
                with (self.run_dir / "activity.jsonl").open("a") as stream:
                    stream.write(
                        json.dumps(
                            {
                                "event": "controller_exit",
                                "at": self.receipt["exited_at"],
                                "pid": self.receipt["identity"]["pid"],
                                "exit_code": self.code,
                                "disposition": self.receipt["disposition"],
                                "reason": self.receipt["reason"],
                            }
                        )
                        + "\n"
                    )
            except OSError:
                pass  # Existing activity publication is best effort; the receipt is durable.
        finally:
            _owners.pop(str(self.run_dir.resolve()), None)
        return False
