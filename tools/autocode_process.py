"""POSIX provider-process supervision, including detached tool subprocesses."""

from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from typing import Any

try:
    from . import autocode_command_receipt as command_receipts
    from . import autocode_process_children as process_children
    from . import autocode_process_receipts as process_receipts
    from . import autocode_util as util
    from .autocode_activity import POLL_SAMPLED_MONOTONIC, idle_timeout_reason
except ImportError:
    import autocode_command_receipt as command_receipts
    import autocode_process_children as process_children
    import autocode_process_receipts as process_receipts
    import autocode_util as util
    from autocode_activity import POLL_SAMPLED_MONOTONIC, idle_timeout_reason

try:
    import psutil
except ImportError as missing:  # autocode.py loads this module for --version and doctor too (#67)
    psutil = util.MissingModule("psutil", missing)


class ProcessError(RuntimeError):
    # Set only by the original wait_for_stage supervisor during exceptional
    # unwind. This preserves accounting, never cleanup/recovery authority.
    stage_timeout: dict[str, str] | None = None


def retain_stage_timeout(error, activity):
    """Keep only this wait's original decision in existing caller accounting.

    The error still owns its fact when no activity monitor exists. A present
    monitor receives a copy; its old contents never establish a timeout or
    replace the original authentication/cleanup error.
    """
    decision = error.stage_timeout
    if decision is None:
        return False
    if activity is not None:
        activity.timeout = dict(decision)
    return True


class SessionScanIncomplete(ProcessError):
    """A changing PID frontier cannot yet certify an empty admitted SID."""


def _valid_birth(row) -> bool:
    return (
        isinstance(row, dict)
        and type(row.get("pid")) is int
        and row["pid"] > 0
        and type(row.get("birth_identity")) in (int, float)
        and row["birth_identity"] > 0
        and math.isfinite(row["birth_identity"])
    )


def _valid_process_identity(row) -> bool:
    if not isinstance(row, dict) or type(row.get("pid")) is not int or row["pid"] <= 0:
        return False
    if "birth_identity" in row:
        return _valid_birth(row)
    if "started" in row:
        started = row["started"]
        if not isinstance(started, str) or not started.strip():
            return False
        if "birth_time" in row:
            born = row["birth_time"]
            if type(born) not in (int, float) or born < 0 or not math.isfinite(born):
                return False
        return True
    if "birth_time" in row:
        born = row["birth_time"]
        return type(born) in (int, float) and born > 0 and math.isfinite(born)
    return False


def has_recorded_workers(record) -> bool:
    """Whether ``record`` names recorded worker processes or supervision metadata to inspect."""
    if not isinstance(record, dict):
        return False
    raw = record.get("processes")
    if raw is not None and (not isinstance(raw, list) or len(raw) > 0):
        return True
    supervision = record.get("supervision")
    if supervision is None:
        return False
    return not isinstance(supervision, dict) or any(supervision.get(k) is not None for k in ("provider", "keeper"))


def stage_stop_refusal(record):
    """Return why an attempt cannot be abandoned while its recorded process is live."""
    if has_recorded_workers(record):
        observed = recorded_worker_state(record)
        if observed["checked"] and observed["alive"]:
            return "Recorded provider commands are still alive"
        if not observed["checked"]:
            return "Cannot verify recorded provider commands have stopped"
        return None
    pid = record.get("pid") if isinstance(record, dict) else None
    if pid and record.get("exit_code") is None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            pass
        except PermissionError:
            return f"Cannot verify stage process {pid} has stopped"
        else:
            try:
                row = process_table({pid}).get(pid)
            except ProcessError:
                row = {"state": "unknown"}
            if row is not None and not row["state"].startswith("Z"):
                return f"Stage process {pid} still exists; wait for it"
    return None


def settled_sample(tree, *, initial=False, notify=True):
    """Give transient PID churn a bounded chance to produce the exact proof.

    Unknown ownership still raises; denied inspection and other failures never
    enter this retry. Independent keeper deadline and signalling threads keep
    running throughout the short settlement interval. At least one retry runs
    even when a single slow host scan exceeds the 0.5 s settlement window.
    """
    until = util.monotonic() + 0.5
    retried = False
    while True:
        try:
            return tree.sample(initial=initial, notify=notify)
        except SessionScanIncomplete:
            if util.monotonic() >= until and retried:
                raise
            retried = True
            util.sleep(0.01)


def process_ids():
    last_error = None
    for attempt in range(3):
        try:
            return psutil.pids()
        except (psutil.Error, OSError) as error:
            last_error = error
            if attempt < 2:
                util.sleep(0.05 * (attempt + 1))
    raise ProcessError("Cannot enumerate provider processes; refusing an unsafe launch or cleanup") from last_error


# A wall-clock birth identity (epoch seconds) is about 1.8e9; a start time since boot is far below it. A
# receipt written before #1117 holds the first on Linux, where the live identity is now the second.
EPOCH_SECONDS = 1e9
LEGACY_CLOCK_SLACK = 5.0  # seconds a receipt's wall-clock start may differ from the live one


def _birth_identity(process):
    # psutil (7.1 and later) takes _ident from the start time since boot on Linux and macOS: it does not move
    # when the wall clock is set. create_time() adds a boot_time() that is re-read from the wall clock, so a
    # clock step moved every live process's identity, made it look dead, and let the keeper exit as clean
    # (#1117). On macOS this is the raw kernel epoch timestamp, unlike create_time() with its import-time clock
    # adjustment.
    return process._ident[1] if psutil.OSX or psutil.LINUX else process.create_time()


def process_table(pids=None):
    """Read native process metadata; never inspect command arguments."""
    selected = {pid for pid in (process_ids() if pids is None else set(pids)) if type(pid) is int and pid > 0}
    table = {}
    for pid in selected:
        try:
            process = psutil.Process(pid)
            with process.oneshot():
                born = process.create_time()
                birth_identity = _birth_identity(process)
                parent = process.ppid()
                status = process.status()
                group = os.getpgid(pid)
                session = os.getsid(pid)
                try:
                    # Linux comm is a mutable thread name (Node 24 uses
                    # MainThread); exe reads the kernel link without arguments.
                    # Darwin keeps the native backend name: public name() may
                    # query cmdline and raise SystemError. Optional metadata
                    # must not discard verified birth identity.
                    executable = process._proc.exe() if sys.platform == "linux" else process._proc.name()
                except (psutil.AccessDenied, psutil.ZombieProcess, OSError, SystemError, AttributeError):
                    executable = None
            table[pid] = {
                "pid": pid,
                "parent": parent,
                "group": group,
                "session": session,
                "started": " ".join(time.ctime(born).split()),
                "birth_time": born,
                "birth_identity": birth_identity,
                "state": "Z" if status == psutil.STATUS_ZOMBIE else status,
                "executable": executable,
            }
        except (psutil.NoSuchProcess, ProcessLookupError, FileNotFoundError):
            # Gone between listing and reading: psutil can surface the vanished /proc/<pid>
            # entry as FileNotFoundError, which a live run treated as fatal (2026-10-06).
            continue
        except (psutil.AccessDenied, PermissionError) as error:
            if pids is not None:
                raise ProcessError(
                    f"Cannot inspect owned process {pid}: access denied; workspace remains blocked"
                ) from error
        except (psutil.Error, OSError, SystemError) as error:
            raise ProcessError(
                f"Cannot inspect process {pid}: {type(error).__name__}; workspace remains blocked"
            ) from error
    return table


def preflight():
    """Check enumeration and native metadata without inspecting unrelated PIDs."""
    process_ids()
    pid = os.getpid()
    if pid not in process_table({pid}):
        raise ProcessError("Cannot inspect controller process; refusing an unsafe provider launch")


def identity(row):
    return {key: row[key] for key in ("pid", "started", "group", "birth_time", "birth_identity") if key in row}


def matches(saved, current):
    if not current or saved["pid"] != current["pid"]:
        return False
    if "birth_identity" in saved:
        born, live = saved["birth_identity"], current.get("birth_identity")
        if type(born) not in (int, float):
            return False
        if type(live) in (int, float) and born >= EPOCH_SECONDS > live:
            # A Linux receipt from before #1117: its wall-clock start against the live one, so a clock step of
            # a few seconds (an NTP sync, a resume from sleep) does not make the live process look dead.
            return abs(born - current["birth_time"]) <= LEGACY_CLOCK_SLACK
        return born == live
    # Old checkpoints have no stable identity; keep their stricter checks rather
    # than guessing whether a timestamp mismatch means clock drift or PID reuse.
    if "started" in saved:
        return saved["started"] == current.get("started") and (
            "birth_time" not in saved or saved["birth_time"] == current.get("birth_time")
        )
    return "birth_time" in saved and saved["birth_time"] == current.get("birth_time")


def boot_ended(saved, uptime=None) -> bool:
    """Whether every saved process started in an earlier boot of this host, so none of it can be alive.

    On Linux a birth identity is the process's start time in seconds since boot. A process that started
    later in its boot than this boot has existed belongs to an earlier boot. That ended it and every
    descendant, whatever the wall clock did. Unknown or wall-clock identities (macOS, receipts from before
    #1117) prove nothing, and an earlier boot that ended before this one's uptime caught up is not claimed.
    """
    if not sys.platform.startswith("linux"):
        return False
    rows = [row for row in saved or [] if isinstance(row, dict)]
    born = [row.get("birth_identity") for row in rows]
    starts = [float(value) for value in born if isinstance(value, (int, float)) and not isinstance(value, bool)]
    if not rows or len(starts) != len(born) or not all(0 < value < EPOCH_SECONDS for value in starts):
        return False
    if uptime is None:
        try:
            uptime = time.clock_gettime(time.CLOCK_BOOTTIME)
        except (AttributeError, OSError):
            return False
    return all(value > uptime for value in starts)


BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"


def boot_id():
    """This boot's identity on Linux, or None where the kernel names none."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        with open(BOOT_ID_PATH, encoding="ascii") as stream:
            value = stream.read().strip()
    except (OSError, ValueError):
        return None
    return value if _boot_identity(value) else None


def _boot_identity(value):
    return (
        isinstance(value, str)
        and len(value) == 36
        and all(part and all(c in "0123456789abcdef" for c in part) for part in value.split("-"))
        and [len(part) for part in value.split("-")] == [8, 4, 4, 4, 12]
    )


def host_restarted(metadata, *, current_boot=None, uptime=None) -> bool:
    """Whether the host restarted since this supervised launch, so none of its processes can be alive.

    The one answer for every reader of a launch's supervision (#3965). A launch records the boot it ran
    in (``boot_id``); a different boot now means the host restarted, however long ago. A launch saved
    before it recorded one is judged by its processes' birth identities (``boot_ended``). A launch in
    this boot, or one nothing identifies, is not claimed: its processes are checked as they always were.
    """
    if not isinstance(metadata, dict):
        return False
    recorded = metadata.get("boot_id")
    if recorded is not None:
        current = boot_id() if current_boot is None else current_boot
        return _boot_identity(recorded) and _boot_identity(current) and recorded != current
    return boot_ended([metadata.get(key) for key in ("owner", "keeper", "provider")], uptime)


def live_processes(saved, table=None):
    table = process_table({p["pid"] for p in saved}) if table is None else table
    return [
        table[p["pid"]]
        for p in saved
        if matches(p, table.get(p["pid"])) and not table[p["pid"]]["state"].startswith("Z")
    ]


def recorded_worker_state(record):
    """Report whether a saved attempt's recorded workers still exist.

    Read-only and never signals anything. Used by status so a checkpoint left
    behind by a dead runner or provider is not presented as current work.
    """
    unknown = {"checked": False, "alive": None, "live_pids": []}
    if not isinstance(record, dict):
        return unknown
    try:
        saved: list[dict] = []
        seen: set[tuple] = set()
        raw_processes = record.get("processes")
        if raw_processes is not None:
            if not isinstance(raw_processes, list):
                return unknown
            for row in raw_processes:
                if not _valid_process_identity(row):
                    return unknown
                key = (row["pid"], row.get("birth_identity"), row.get("started"), row.get("birth_time"))
                if key not in seen:
                    seen.add(key)
                    saved.append(row)
        supervision = record.get("supervision")
        if supervision is not None:
            if not isinstance(supervision, dict):
                return unknown
            for role in ("provider", "keeper"):
                if role in supervision and supervision[role] is not None:
                    row = supervision[role]
                    if not _valid_birth(row):
                        return unknown
                    key = (row["pid"], row["birth_identity"], row.get("started"), row.get("birth_time"))
                    if key not in seen:
                        seen.add(key)
                        saved.append(row)
        if saved:
            table = process_table({row["pid"] for row in saved})
            if any("birth_identity" not in row and row.get("birth_time") == 0 and row["pid"] in table for row in saved):
                return unknown
            live = live_processes(saved, table=table)
            return {"checked": True, "alive": bool(live), "live_pids": [row["pid"] for row in live]}
        # A collected direct-child exit remains authoritative for legacy records.
        # A bare PID or absent ownership cannot establish who is running.
        if type(record.get("exit_code")) is int:
            return {"checked": True, "alive": False, "live_pids": []}
    except ProcessLookupError:
        return {"checked": True, "alive": False, "live_pids": []}
    except PermissionError:
        return unknown
    except (ProcessError, psutil.Error, OSError, SystemError, KeyError, TypeError, ValueError, OverflowError):
        return unknown
    return unknown


MAX_RETIRED_KNOWN = 64


class ProcessTree:
    max_retired_known = MAX_RETIRED_KNOWN

    def __init__(self, pid, checkpoint, *, excluded=(), groups=(), sessions=(), session_admissions=()):
        self.pid = pid
        self.known = {}
        # Preserve completed receipts, but stop rereading their vanished PIDs
        # on every tick. A newly admitted birth at that PID is distinct.
        self._finished = {}
        self.checkpoint = checkpoint
        # A keeper beneath a CLI must not own itself. Exclude only the exact
        # supplied birth identity, before ancestry/group expansion.
        self.excluded = {row["pid"]: dict(row) for row in excluded}
        # Recorded group leaders whose groups stay owned after the leader is
        # gone; see _retained_groups.
        self.groups = {row["pid"]: dict(row) for row in groups}
        # Only pre-exec admission of a dedicated session enables this scope;
        # historical identities without a SID cannot authorize one.
        self.sessions = {
            row["pid"]: dict(row)
            for row in sessions
            if type(row.get("pid")) is int
            and row["pid"] > 0
            and type(row.get("session")) is int
            and row["session"] == row["pid"]
        }
        # The keeper authenticates these records before reconstruction. They
        # authorize prospective SID ownership, never assert setsid succeeded.
        self.session_admissions = {}
        if not isinstance(session_admissions, (list, tuple)):
            raise ProcessError("Pending session admissions must be a bounded record list")
        for record in session_admissions:
            self._restore_session(record)

    def _session_record(self, value):
        if not isinstance(value, dict) or value.get("kind") != "setsid_pending":
            raise ProcessError("Invalid pending session admission")
        creator = value.get("creator")
        sid = value.get("requested_session")
        if (
            not isinstance(creator, dict)
            or type(creator.get("pid")) is not int
            or creator["pid"] <= 0
            or type(creator.get("birth_identity")) not in (int, float)
            or not math.isfinite(creator["birth_identity"])
            or creator["birth_identity"] <= 0
            or type(creator.get("session")) is not int
            or creator["session"] <= 0
            or type(creator.get("group")) is not int
            or creator["group"] <= 0
            or not isinstance(creator.get("started"), str)
            or not creator["started"]
            or type(sid) is not int
            or sid != creator["pid"]
            or not self._included(creator)
        ):
            raise ProcessError("Pending session admission has no exact creator and prospective SID")
        return {
            "kind": "setsid_pending",
            "creator": {**identity(creator), "session": creator["session"]},
            "requested_session": sid,
        }

    def _restore_session(self, value):
        record = self._session_record(value)
        creator, sid = record["creator"], record["requested_session"]
        previous = self.session_admissions.get(sid)
        if previous is not None and previous != record:
            raise ProcessError("Conflicting pending session creator identities")
        prospective = {**self.session_admissions, sid: record}
        known = {**self.known, creator["pid"]: creator}
        if not command_receipts.within_reader_limit(
            {"processes": list(known.values()), "session_admissions": list(prospective.values())}
        ):
            raise ProcessError("Pending session ownership exceeds its receipt bound")
        self.session_admissions = prospective
        self.known = known
        self.sessions[sid] = {**creator, "session": sid}

    def admit_session(self, creator):
        """Retain exact prospective SID authority while setsid is kernel-blocked.

        The listener has already validated its notification and captured the
        creator TGID. The keeper durably publishes admitted_sessions() before
        allowing CONTINUE; no thread-ID or successful syscall result is guessed.
        Serialize this mutation with the tree's existing sampling owner.
        """
        record = self._session_record(
            {"kind": "setsid_pending", "creator": creator, "requested_session": creator.get("pid")}
            if isinstance(creator, dict)
            else None
        )
        current = process_table({record["creator"]["pid"]}).get(record["creator"]["pid"])
        if not matches(record["creator"], current) or not self._included(current):
            raise ProcessError("Session creator birth changed before admission")
        if current.get("session") not in self.sessions:
            raise ProcessError("Session creator is outside an admitted session")
        previous = self.session_admissions.get(record["requested_session"])
        if previous == record and current.get("session") == record["requested_session"]:
            # An enclosing keeper receives the original durable record again.
            # Fresh native membership can acknowledge that exact authority;
            # it does not change the record or report this syscall's result.
            return
        # Keep the captured old SID for a pending request that has not run yet.
        if current.get("session") != record["creator"]["session"]:
            raise ProcessError("Session creator membership changed before admission")
        if previous is not None and matches(previous["creator"], current):
            return  # another request cannot assert that the first setsid succeeded
        self._restore_session(record)

    def admitted_sessions(self):
        """Copies of retained prospective authority for the keeper's receipt."""
        return [{**record, "creator": dict(record["creator"])} for record in self.session_admissions.values()]

    def _included(self, row):
        return row["pid"] > 0 and not matches(self.excluded.get(row["pid"], {"pid": -1}), row)

    def _retained_groups(self, table):
        """Groups of recorded leaders, still owned after a leader is killed and reaped.

        A child started after the last sample is reparented when its leader
        dies, so ancestry cannot find it, but it keeps the leader's group. The
        kernel does not reuse a PID while a process group with that ID has
        members, zombies included. Ownership of a group therefore ends for good
        at the first sample that finds it empty or finds a different process at
        the leader's PID; only after that can the ID name an unrelated group.
        A group that empties and is re-created at a reused PID between two
        samples is not detected: that needs the PID space to wrap in between.
        """
        for pid, leader in list(self.groups.items()):
            if pid in table:
                if not matches(leader, table[pid]):
                    del self.groups[pid]
                continue
            try:
                os.killpg(pid, 0)  # signal 0 delivers nothing; it reports whether the group has members
            except ProcessLookupError:
                del self.groups[pid]
            except PermissionError:
                pass  # members exist that this process may not signal
        return set(self.groups)

    def _retained_sessions(self, table):
        for pid, leader in list(self.sessions.items()):
            current = table.get(pid)
            if current is not None and not matches(leader, current):
                del self.sessions[pid]
                self.session_admissions.pop(pid, None)
            elif current is not None and current.get("session") != pid:
                pending = self.session_admissions.get(pid)
                if pending is None or current.get("session") != pending["creator"]["session"]:
                    raise ProcessError("Admitted session leader has unavailable or changed session membership")
        return set(self.sessions)

    def _group_candidates(self, groups, table):
        """Native rows of unsampled members of owned process groups, from one whole-host PID scan."""
        candidates = set()
        for candidate in process_ids():
            try:
                if candidate > 0 and os.getpgid(candidate) in groups and candidate not in table:
                    candidates.add(candidate)
            except ProcessLookupError:
                pass
        return process_table(candidates)

    def _session_candidates(self, groups, sessions, *, pending=(), group_leaders=None, retire_empty=True):
        """Find members, retiring an empty SID only across a stable PID scan.

        Linux and macOS reserve a live session's ID against PID allocation.
        This retains the existing no-PID-wrap-between-samples assumption. SID
        has no atomic empty-group query: a fork during enumeration must not
        retire ownership and manufacture a clean receipt.
        """
        group_leaders = group_leaders or {pid: self.groups.get(pid, self.known.get(pid)) for pid in groups}
        refreshed = {}
        for _ in range(3):
            # A retry may cross leader exit and PID reuse. Revalidate the
            # retained SID and PGID authority against the same fresh births.
            leaders = process_table(groups | sessions)
            refreshed.update({pid: leaders.get(pid) for pid in groups | sessions})
            groups.difference_update(
                {pid for pid in groups if pid in leaders and not matches(group_leaders[pid], leaders[pid])}
            )
            self._retained_groups(leaders)
            sessions &= self._retained_sessions(leaders)
            before = {pid for pid in process_ids() if type(pid) is int and pid > 0}
            candidates = set()
            memberships = {}
            for pid in before:
                try:
                    sid = os.getsid(pid)
                    group = os.getpgid(pid)
                except ProcessLookupError:
                    continue
                except OSError as error:
                    raise ProcessError("Cannot inspect admitted session membership; cleanup remains unknown") from error
                memberships[pid] = sid
                if sid in sessions or group in groups:
                    candidates.add(pid)
            found = process_table(candidates)
            if not retire_empty:
                return found, sessions, refreshed
            observed = {row.get("session") for row in found.values()} & sessions
            # CONTINUE may have been sent without setsid running yet. A
            # same-birth creator still reserves its prospective numeric SID;
            # an empty scan cannot revoke that authority before the syscall.
            empty = sessions - observed - set(pending)
            after = {pid for pid in process_ids() if type(pid) is int and pid > 0} if empty else None
            if not empty or before == after or self._foreign_pid_changes(before, after, memberships, empty, groups):
                for sid in empty:
                    del self.sessions[sid]
                    self.session_admissions.pop(sid, None)
                return found, sessions - empty, refreshed
        raise SessionScanIncomplete(
            "Process set changed while checking an empty admitted session; cleanup remains unknown"
        )

    def _foreign_pid_changes(self, before, after, memberships, empty, groups):
        """Ignore churn only after proving its PIDs cannot extend a retiring SID.

        A removed PID whose native SID was never read may have forked an owned
        successor before exiting. Likewise, a new PID that vanishes before its
        birth and SID can be inspected remains unknown, never presumed foreign.
        Existing foreign sessions cannot join an admitted SID with setsid.
        """
        if any(memberships.get(pid) is None or memberships[pid] in empty for pid in before - after):
            return False
        added = after - before
        if added & (empty | groups):
            return False  # A prospective leader PID requires the next birth-checked scan.
        rows = process_table(added)
        if set(rows) != added:
            return False
        for pid, row in rows.items():
            if row.get("session") in empty or row.get("group") in groups:
                return False
            try:
                if os.getsid(pid) != row.get("session"):
                    return False
            except ProcessLookupError:
                return False
            except OSError as error:
                raise ProcessError("Cannot inspect changed session membership; cleanup remains unknown") from error
        return True

    def capture_root(self):
        """Record the root's birth identity before a concurrent poll can reap it.

        A fast-exiting provider can be reaped by an observer's child.poll()
        before sample() runs; an empty process receipt then blocks bounded
        startup recovery. This is only the root lookup — full descendant
        discovery still happens in sample() under live supervision.
        """
        if self.pid in self.known:
            return self.known[self.pid]
        table = process_table({self.pid})
        if self.pid not in table:
            return None
        self.known[self.pid] = identity(table[self.pid])
        self.checkpoint(list(self.known.values()))
        return self.known[self.pid]

    def _protected_pids(self) -> set[int]:
        return set()

    def active_inventory(self) -> list[dict]:
        """Known rows not yet confirmed exited, keeping signal/liveness sweeps O(live + leaders)."""
        return [row for pid, row in self.known.items() if self._finished.get(pid) != row]

    def _prune_retired(self) -> None:
        limit = self.max_retired_known
        if len(self._finished) <= limit:
            return
        protected = (
            {self.pid} | set(self.groups) | set(self.sessions) | set(self.session_admissions) | self._protected_pids()
        )
        evictable = [pid for pid, row in self._finished.items() if pid not in protected and self.known.get(pid) == row]
        excess = len(evictable) - limit
        if excess <= 0:
            return
        for pid in evictable[:excess]:
            self._finished.pop(pid, None)
            self.known.pop(pid, None)

    def sample(self, *, initial=False, notify=True, retire_empty=True):
        self.known = {pid: row for pid, row in self.known.items() if self._included(row)}
        self._finished = {pid: row for pid, row in self._finished.items() if pid in self.known and self._included(row)}
        # Bind a missing observation to the birth we actually queried, even if
        # another admission replaces that PID while the native read is pending.
        probes = {pid: dict(row) for pid, row in self.known.items() if self._finished.get(pid) != row}
        table = process_table(set(probes) | {self.pid} | set(self.groups) | set(self.sessions))
        # process_table raises on denied or uncertain reads; only an observed
        # disappearance retires a probe. Root/group/session leases stay fresh.
        self._finished.update(
            {pid: row for pid, row in probes.items() if pid not in table or not matches(row, table.get(pid))}
        )
        table = {pid: row for pid, row in table.items() if self._included(row)}
        retained = self._retained_groups(table)
        sessions = self._retained_sessions(table)
        pending = {pid for pid, record in self.session_admissions.items() if matches(record["creator"], table.get(pid))}
        if self.pid in table and self.pid not in self.known:
            self.known[self.pid] = identity(table[self.pid])
            probes[self.pid] = dict(self.known[self.pid])
        owned = {pid for pid, saved in probes.items() if matches(saved, table.get(pid))}
        covered = set()
        for pid in sorted(owned, key=lambda value: value != self.pid):
            if pid in covered or table[pid]["state"].startswith("Z"):
                continue
            try:
                parent = psutil.Process(pid)
                if _birth_identity(parent) != table[pid].get("birth_identity"):
                    continue
                descendants = process_children.descendants(parent)
                candidates = {child.pid: _birth_identity(child) for child in descendants}
            except psutil.NoSuchProcess:
                continue
            except (psutil.Error, OSError) as error:
                raise ProcessError(
                    f"Cannot inspect descendants of owned process {pid}: {type(error).__name__}"
                ) from error
            found = process_table(candidates)
            found = {
                child_pid: row
                for child_pid, row in found.items()
                if row["birth_identity"] == candidates[child_pid] and self._included(row)
            }
            table.update(found)
            owned.update(found)
            covered.update(found)
        groups = {table[pid]["group"] for pid in owned if table[pid]["group"] == pid} | retained
        if groups or sessions:
            if sessions:
                owned_births = {pid: table[pid] for pid in owned}
                found, sessions, refreshed = self._session_candidates(
                    groups,
                    sessions,
                    pending=pending,
                    group_leaders={pid: table.get(pid, self.groups.get(pid)) for pid in groups},
                    retire_empty=retire_empty,
                )
                retained &= groups
                for pid, row in refreshed.items():
                    if row is None:
                        table.pop(pid, None)
                    else:
                        table[pid] = row
                # A fresh leader read must replace the initial sampling row.
                # Otherwise ancestry/group expansion can resurrect revoked
                # authority from an old leader birth after its PID is reused.
                owned = {pid for pid in owned if matches(owned_births[pid], table.get(pid))}
            else:
                found = self._group_candidates(groups, table)
            found = {
                child_pid: row
                for child_pid, row in found.items()
                if (row["group"] in groups or row.get("session") in sessions) and self._included(row)
            }
            table.update(found)
            owned.update(found)
        while True:
            # A group is owned only while a recorded group leader has the same
            # process identity, or is a retained group not yet seen empty or
            # taken over at its leader's PID (_retained_groups). This avoids
            # signalling an unrelated reused PID.
            groups = {table[pid]["group"] for pid in owned if table[pid]["group"] == pid} | retained
            added = {
                pid
                for pid, row in table.items()
                if row["parent"] in owned or row["group"] in groups or row.get("session") in sessions
            } - owned
            if not added:
                break
            owned.update(added)
        for pid in owned:
            self._finished.pop(pid, None)
        updated = {**self.known, **{pid: identity(table[pid]) for pid in owned}}
        changed = updated != self.known
        self.known = updated
        self._prune_retired()
        if notify and (initial or changed):
            self.checkpoint(list(self.known.values()))
        return live_processes(self.active_inventory(), table)

    def signal(self, rows, sig):
        # Recheck birth identity immediately before a signalling batch.
        table = process_table({row["pid"] for row in rows if type(row["pid"]) is int and row["pid"] > 0})
        for row in rows:
            if row["pid"] <= 0 or row["pid"] in (os.getpid(), os.getppid()) or not matches(row, table.get(row["pid"])):
                continue
            try:
                os.kill(row["pid"], sig)
            except ProcessLookupError:
                pass
            except PermissionError as error:
                # A denied signal on a birth-verified owned process leaves cleanup
                # uncertain; fail closed with the typed error so no partial outcome
                # is published. The retired killpg path swallowed this class.
                raise ProcessError(f"Cannot signal owned process {row['pid']}: permission denied") from error

    def stop(self, child):
        # Freeze the verified tree before termination. Always resume anything
        # we may have stopped, even when an ancestry scan or signal fails.
        frozen = {}
        try:
            for _ in range(8):
                rows = settled_sample(self, notify=False)
                fresh = [r for r in rows if (r["pid"], r["started"]) not in frozen]
                if not fresh:
                    break
                frozen.update({(r["pid"], r["started"]): r for r in fresh})
                self.signal(fresh, signal.SIGSTOP)
            rows = settled_sample(self, notify=False)
            self.signal(rows, signal.SIGTERM)
            self.signal(rows, signal.SIGCONT)
            deadline = util.monotonic() + 2
            while util.monotonic() < deadline:
                child.poll()
                rows = settled_sample(self, notify=False)
                if not rows:
                    if child.poll() is None:
                        child.wait(timeout=1)
                    return
                util.sleep(0.05)
            self.signal(rows, signal.SIGKILL)
            deadline = util.monotonic() + 2
            while True:
                child.poll()
                rows = settled_sample(self, notify=False)
                if not rows:
                    if child.poll() is None:
                        child.wait(timeout=1)
                    return
                if util.monotonic() >= deadline:
                    break
                self.signal(rows, signal.SIGKILL)
                util.sleep(min(0.05, max(0, deadline - util.monotonic())))
            raise ProcessError("Provider commands remain alive after cleanup; the workspace remains blocked")
        except (ProcessError, subprocess.TimeoutExpired) as error:
            # A failed discovery or reap must not strand recorded workers (#553).
            # Retain every exact owned identity when cleanup remains uncertain.
            owned = list(self.known.values())
            try:
                self.signal(owned, signal.SIGKILL)
            except ProcessError as cleanup_error:
                cleanup_error.processes = owned
                raise
            if isinstance(error, subprocess.TimeoutExpired):
                failure = ProcessError(
                    f"Cannot verify child exit: provider command {child.pid} was not reaped after cleanup; "
                    "the workspace remains blocked"
                )
                failure.processes = owned
                raise failure from error
            error.processes = owned
            raise
        finally:
            self.signal(list(frozen.values()), signal.SIGCONT)


# A stage's cleanup defers every signal interruption_handler turns into an interrupt.
INTERRUPTS = tuple(getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name))
# The open interrupts_held scope, if any: the dispositions an interrupted stage replaced,
# and the signals absorbed after its interrupt.
_held: list[Any] = []
# The open interruption_handler scope, if any. A scope nested in it shares its one interrupt.
_handling: list[Any] = []


def _callers_own(handler):
    """A handler the caller installed, as opposed to a default or ignored disposition."""
    return callable(handler) and handler is not signal.default_int_handler


@contextmanager
def interrupts_held(*, until_exit=False):
    """Keep an interrupted stage's later signals absorbed until this scope ends.

    The stage's handler scope closes before its caller saves the pause and the CLI
    exits. A second signal there escaped as a bare KeyboardInterrupt or killed the
    controller by default, often leaving the run RUNNING (#454). Wrap one CLI
    invocation in it; a scope nested in another defers to that one. When it ends a
    caller's own handler comes back and receives each signal absorbed meanwhile, once.
    A default disposition comes back too, except with until_exit, for the CLI process
    that ends with this scope: the signal then stays ignored, so a late Ctrl-C or
    hangup cannot turn the saved pause into a death by signal.
    """
    if _held:
        yield
        return
    held = {"replaced": {}, "absorbed": [], "raised": []}
    _held.append(held)
    try:
        yield
    finally:
        _held.pop()
        for sig, handler in held["replaced"].items():
            signal.signal(sig, handler if _callers_own(handler) or not until_exit else signal.SIG_IGN)
        for sig in dict.fromkeys(held["absorbed"]):
            if _callers_own(held["replaced"].get(sig)):
                signal.raise_signal(sig)


def external_interrupt() -> str | None:
    """The external termination signal (SIGTERM/SIGHUP) observed in the open ``interrupts_held`` scope, or None."""
    if not _held:
        return None
    held = _held[-1]
    external = {getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)}
    for sig in (*held.get("raised", ()), *held.get("absorbed", ())):
        if sig in external:
            return signal.Signals(sig).name
    return None


@contextmanager
def interruption_handler():
    """Turn SIGTERM, SIGHUP and Ctrl-C into one KeyboardInterrupt naming the signal.

    Only the first raises. A closed terminal sends SIGHUP twice (the kernel and the
    shell) and people press Ctrl-C again; a second raise while the first unwound
    skipped cleanup, misreported the pause or hung the controller in a leaked
    threading lock (#454). Inside interrupts_held, later signals stay absorbed
    after this scope too, until the held scope ends. A scope opened inside another
    on the main thread changes nothing: the enclosing one raises the one interrupt.
    """
    if threading.current_thread() is not threading.main_thread():
        # Only the main thread may install handlers. The controller's background
        # Requirements call (#3233) runs this same launch path off the main thread,
        # where the invocation's own held scope on the main thread keeps owning
        # interrupts, so this stage scope is a no-op there instead of a crash.
        yield
        return
    if _handling:
        yield
        return
    held = _held[-1] if _held else None

    def before(sig):  # the disposition before a stage of this invocation was interrupted
        return (held["replaced"] if held else {}).get(sig, signal.getsignal(sig))

    signals = [signal.SIGTERM]
    # A terminal hangup follows the same retained interrupt path. Respect nohup
    # and callers that explicitly inherited SIGHUP ignored.
    if hasattr(signal, "SIGHUP") and before(signal.SIGHUP) != signal.SIG_IGN:
        signals.append(signal.SIGHUP)
    # Likewise leave an ignored (background job) or caller-installed SIGINT alone.
    if before(signal.SIGINT) is signal.default_int_handler:
        signals.append(signal.SIGINT)
    raised = []

    def interrupt(signum, frame):
        if raised:
            if held is not None:
                held["absorbed"].append(signum)
            return  # the first interrupt's cleanup is under way
        raised.append(signum)
        if held is not None:
            held["raised"].append(signum)
        raise KeyboardInterrupt(signal.Signals(signum).name)

    previous = {sig: signal.signal(sig, interrupt) for sig in signals}
    _handling.append(raised)
    try:
        yield
    finally:
        _handling.pop()
        if raised and held is not None:
            for sig, handler in previous.items():
                held["replaced"].setdefault(sig, handler)  # this scope's handler goes on absorbing
        else:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def _sampling_instant(activity, before, after):
    """When an activity snapshot was sampled: the monitor's own instant (ActivityMonitor.sampled_at), taken
    after its lock and before event I/O, when it lies between the two readings of this clock around the
    poll; otherwise, as for a monitor that keeps none, the reading taken before the poll (#621)."""
    sampled = getattr(activity, "sampled_at", None)
    if isinstance(sampled, bool) or not isinstance(sampled, (int, float)) or not before <= sampled <= after:
        return before
    return sampled


# How often the supervisor asks whether the person stopped the step (#3263), and what it records then.
STOP_CHECK_SECONDS = 1.0
PERSON_STOP_REASON = "Stopped by you"
# Why the supervisor itself ended a provider, saved as the launch's `timeout_kind`. The usage report
# gives each kind its class (`autocode_rejection_classes.KIND_CLASSES`); a new kind needs one there.
STOP_KINDS = ("stage", "idle", "tool", "progress", "person", "cost")
# How often the supervisor asks whether the running stage has taken the run to its cost cap. Reading the
# stage's usage so far reads its event file, so this is slower than the person's stop check.
COST_CHECK_SECONDS = 15.0


def wait_for_stage(
    child,
    timeout,
    checkpoint,
    *,
    activity=None,
    activity_checkpoint=None,
    startup_grace=0,
    on_root=None,
    stop_requested=None,
    cost_reached=None,
):
    """Wait for a provider stage under its deadlines; returns (exit code, whether the supervisor stopped it).

    ``stop_requested`` (no arguments) is asked about once a second while the supervisor owns the
    stage; when it answers true the stage is ended as at a deadline, with kind ``person`` (#3263).
    ``cost_reached`` (no arguments) is asked every COST_CHECK_SECONDS; when it returns a reason, the run's
    spend with this stage's so far has reached the person's cost cap, and the stage is ended the same way,
    with kind ``cost`` (autocode_cost_watch)."""
    receipts = process_receipts.ReceiptWorker()
    tree = ProcessTree(child.pid, receipts.record)
    deadline = util.monotonic() + timeout if timeout else None
    startup_deadline = util.monotonic() + max(0, float(startup_grace))
    stopped = threading.Event()
    watchdog_fired = threading.Event()
    root_captured = threading.Event()
    firing = threading.Lock()
    # Process ownership is maintained independently of controller persistence.
    # Only this calling thread invokes checkpoint callbacks; the worker owns
    # discovery/cleanup and publishes whole receipts, even while a save stalls.
    live = []
    latest_activity = None
    latest_observation = (
        util.monotonic(),
        {
            "idle_seconds": 0,
            "tool_elapsed_seconds": None,
            "idle_limit_seconds": (
                activity.active_idle_limit()
                if callable(getattr(activity, "active_idle_limit", None))
                else getattr(activity, "idle_limit", 0)
            ),
            "tool_limit_seconds": getattr(activity, "tool_limit", 0),
        },
    )
    watchdog_errors = []
    last_publish = 0
    last_activity_key = None
    escalation_timer = None
    timeout_decision = None
    escaping_error = None

    def signal_provider(sig):
        if child.poll() is not None:
            return
        try:
            # Providers are launched with start_new_session=True, so their pid
            # is a private process-group leader.  Recheck that invariant before
            # signalling a group; a mock or non-conforming child only receives
            # a direct signal.
            if os.getpgid(child.pid) == child.pid:
                os.killpg(child.pid, sig)
            else:
                os.kill(child.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    def stop_at_deadline(reason):
        nonlocal latest_activity, escalation_timer, timeout_decision
        with firing:
            if stopped.is_set() or watchdog_fired.is_set() or child.poll() is not None:
                return
            if reason["kind"] in STOP_KINDS:
                timeout_decision = dict(reason)
            if activity is not None:
                activity.timeout = reason
                # Never acquire the monitor's lock on the termination path: a
                # blocked log read must not prevent the independent hard cap.
                latest_activity = {
                    **(latest_activity or {}),
                    "activity": "stalled" if reason["kind"] == "idle" else "timed_out",
                    "timeout_kind": reason["kind"],
                    "timeout_reason": reason["reason"],
                }
            watchdog_fired.set()
        escalation_timer = threading.Timer(2, signal_provider, args=(signal.SIGKILL,))
        escalation_timer.daemon = True
        escalation_timer.start()
        signal_provider(signal.SIGTERM)

    def observe():
        nonlocal latest_activity, latest_observation
        try:
            # Read queued events while root capture is inspecting the native
            # tree; ordinary polling cannot reap a fast exit before capture (#621).
            while not stopped.is_set() and not watchdog_fired.is_set():
                # Event observation may run during native inspection, but an
                # ordinary poll must not reap the root before capture.
                if root_captured.is_set() and child.poll() is not None:
                    return
                observed_at = util.monotonic()
                observed = dict(activity.poll(processes=live, root_pid=child.pid))
                returned_at = util.monotonic()
                if POLL_SAMPLED_MONOTONIC in observed:
                    sampled_at = observed.pop(POLL_SAMPLED_MONOTONIC)
                    if (
                        type(sampled_at) not in (int, float)
                        or not math.isfinite(sampled_at)
                        or not observed_at <= sampled_at <= returned_at
                    ):
                        raise ProcessError("Invalid activity sampling instant")
                    # Do not add a lock wait to elapsed values that already
                    # include it, or forgive I/O time after the sample. Legacy
                    # monitors retain the conservative invocation-time binding.
                    observed_at = sampled_at
                else:
                    # Older monitors expose only sampled_at. Bind that instant
                    # conservatively without weakening the exact returned marker.
                    observed_at = _sampling_instant(activity, observed_at, returned_at)
                with firing:
                    if stopped.is_set() or watchdog_fired.is_set():
                        return
                    latest_activity = observed
                    latest_observation = (observed_at, observed)
                if stopped.wait(0.05):
                    return
        except Exception as error:
            # A monitor failure cannot leave a worker running without supervision. Stopping polls the
            # child, so it waits for the root's identity to be captured first, as every poll here does.
            watchdog_errors.append(error)
            while not root_captured.wait(0.05):
                if stopped.is_set():
                    return
            stop_at_deadline({"kind": "monitor", "reason": "Activity supervision failed"})

    def person_stopped():
        try:
            return bool(stop_requested())
        except Exception:  # an unreadable request is no request; the deadlines still bound the stage
            return False

    def cost_stop():
        try:
            return cost_reached()
        except Exception:  # an unreadable usage file is no answer; the boundary check still holds the cap
            return None

    def supervise():
        next_stop_check = util.monotonic()
        next_cost_check = util.monotonic() + COST_CHECK_SECONDS
        while not stopped.is_set() and not watchdog_fired.is_set():
            # Routine polling must not reap a fast exit before identity capture.
            # Deadline termination remains active while inspection or writes stall.
            if root_captured.is_set() and child.poll() is not None:
                return
            current = util.monotonic()
            if deadline is not None and current >= deadline:
                stop_at_deadline(
                    {"kind": "stage", "reason": f"Stage exceeded its {timeout:g}-second hard runtime limit"}
                )
                return
            if stop_requested is not None and current >= next_stop_check:
                next_stop_check = current + STOP_CHECK_SECONDS
                if person_stopped():
                    stop_at_deadline({"kind": "person", "reason": PERSON_STOP_REASON})
                    return
            if cost_reached is not None and current >= next_cost_check:
                next_cost_check = current + COST_CHECK_SECONDS
                if reason := cost_stop():
                    stop_at_deadline({"kind": "cost", "reason": reason})
                    return
            # Event-driven, not time-driven: completed tool calls already seen, so no startup grace.
            if activity is not None and latest_observation[1].get("progress_stop"):
                stop_at_deadline({"kind": "progress", "reason": latest_observation[1]["progress_stop"]})
                return
            if current < startup_deadline:
                if stopped.wait(0.05):
                    return
                continue
            observed_at, snapshot = latest_observation
            lag = max(0, current - observed_at)
            tool_elapsed = snapshot.get("tool_elapsed_seconds")
            kind = "tool" if tool_elapsed is not None else "idle"
            elapsed = tool_elapsed if kind == "tool" else snapshot.get("idle_seconds", 0)
            limit = snapshot.get(kind + "_limit_seconds", 0)
            if limit and elapsed + lag >= limit:
                reason = (
                    f"Tool execution exceeded its fixed time limit ({limit:g} seconds)"
                    if kind == "tool"
                    else getattr(activity, "idle_reason", idle_timeout_reason)(limit)
                )
                stop_at_deadline({"kind": kind, "reason": reason})
                return
            if stopped.wait(0.05):
                return

    def release_writer_token(fd, token):
        # Native fsync/authentication runs outside this lock. Only this bounded
        # nonblocking write is synchronized with the original timeout decision.
        if (
            type(fd) is not int
            or fd < 3
            or not isinstance(token, bytes)
            or not 0 < len(token) <= 512
            or os.get_blocking(fd)
            or len(token) > os.fpathconf(fd, "PC_PIPE_BUF")
        ):
            raise ProcessError("Invalid blocked writer release transport")
        reason = None
        with firing:
            current = util.monotonic()
            if stopped.is_set() or watchdog_fired.is_set():
                raise ProcessError("Writer admission ended before release")
            if deadline is not None and current >= deadline:
                reason = {"kind": "stage", "reason": f"Stage exceeded its {timeout:g}-second hard runtime limit"}
            elif activity is not None and current >= startup_deadline:
                observed_at, snapshot = latest_observation
                lag = max(0, current - observed_at)
                tool_elapsed = snapshot.get("tool_elapsed_seconds")
                kind = "tool" if tool_elapsed is not None else "idle"
                elapsed = tool_elapsed if kind == "tool" else snapshot.get("idle_seconds", 0)
                limit = snapshot.get(kind + "_limit_seconds", 0)
                if limit and elapsed + lag >= limit:
                    reason = {"kind": kind, "reason": "Writer admission exceeded its existing activity deadline"}
            if reason is None:
                return os.write(fd, token)
        # Do not reacquire firing recursively or hold it across signaling and
        # cleanup. There was no write; use the existing deadline path exactly.
        stop_at_deadline(reason)
        raise ProcessError("Writer admission deadline expired before release")

    def publish_activity(*, force=False):
        nonlocal last_publish, last_activity_key
        snapshot = latest_activity
        if snapshot is None or activity_checkpoint is None:
            return
        key = (snapshot.get("activity"), snapshot.get("detail"), snapshot.get("timeout_kind"))
        current = util.monotonic()
        if force or key != last_activity_key or current - last_publish >= 1:
            activity_checkpoint(dict(snapshot))
            last_publish, last_activity_key = current, key

    def cleanup_owned():
        try:
            tree.stop(child)
        except ProcessError as error:
            error.processes = list(tree.known.values())
            if child.poll() is None:
                child.kill()
                child.wait(timeout=2)
            raise
        finally:
            if tree.known:
                receipts.record(list(tree.known.values()))

    def own_processes():
        nonlocal live
        try:
            live = tree.sample(initial=True)
            while not receipts.cancel.is_set() and child.poll() is None:
                live = tree.sample()
                if watchdog_fired.is_set():
                    break
                with suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=min(0.2, max(0.001, deadline - util.monotonic())) if deadline else 0.2)
        finally:
            # Includes normal exits. A blocked controller save cannot defer
            # stopping detached writers beyond the supervision result.
            cleanup_owned()

    # The hard limit never depends on event parsing, process sampling or writes.
    hard_timer = (
        threading.Timer(
            timeout,
            stop_at_deadline,
            args=({"kind": "stage", "reason": f"Stage exceeded its {timeout:g}-second hard runtime limit"},),
        )
        if timeout
        else None
    )
    watchdog = (
        threading.Thread(target=supervise, daemon=True)
        if activity is not None or stop_requested is not None or cost_reached is not None
        else None
    )
    observer = threading.Thread(target=observe, daemon=True) if activity is not None else None
    try:
        if hard_timer:
            hard_timer.daemon = True
            hard_timer.start()
        if watchdog:
            watchdog.start()
        if observer:
            observer.start()
        # Observe queued provider activity while native inspection runs, with
        # independent deadline enforcement and ordinary reaping still gated.
        # Root capture publishes in memory, without I/O.
        tree.capture_root()
        if on_root is not None:
            # This callback uses the original ProcessTree and existing
            # deadline/cleanup scope. It may seal and release a blocked
            # trusted root; it supplies no independent launch permission.
            on_root(tree, release_writer_token)
        root_captured.set()
        receipts.start(own_processes)
        while not receipts.done.is_set():
            receipts.flush(checkpoint)
            publish_activity()
            receipts.done.wait(0.05)
        receipts.flush(checkpoint)
        publish_activity(force=True)
    except BaseException as error:
        escaping_error = error
        raise
    finally:
        # Interruption or a failed save must not let the process worker escape
        # this call. Callbacks stay serialized on the controller thread. A signal
        # meanwhile is deferred, not ignored: ignoring lost the hangup that came
        # as a provider ended, and the run went on (#454).
        deferred = []
        # A non-main-thread caller (the controller's background Requirements call,
        # #3233) cannot install the deferral handlers; nothing is deferred there and
        # the main thread's own scopes keep owning interrupts.
        handlers = (
            {sig: signal.signal(sig, lambda signum, frame: deferred.append(signum)) for sig in INTERRUPTS}
            if threading.current_thread() is threading.main_thread()
            else {}
        )
        try:
            receipts.cancel.set()
            if receipts.started:
                receipts.join()
            else:
                cleanup_owned()
            if receipts.error is not None:
                raise receipts.error
            # An interrupt can precede the controller's next flush. Preserve
            # all discovered identities before propagating it, but do not
            # replay an already failed write or mask uncertain cleanup.
            if not receipts.checkpoint_failed:
                receipts.flush(checkpoint)
        except BaseException as error:
            # Cleanup may supersede the body error, including with another
            # exception type. Track only the exception this wait propagates.
            escaping_error = error
            raise
        finally:
            stopped.set()
            if hard_timer:
                hard_timer.cancel()
            if watchdog and watchdog.is_alive():
                watchdog.join(timeout=1)
            if observer and observer.is_alive():
                observer.join(timeout=1)
            if escalation_timer:
                escalation_timer.cancel()
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
            # on_root or cleanup can raise after this supervisor has already
            # stopped the held child. Preserve that original decision on the
            # SAME error without replacing its authentication/cleanup failure.
            if isinstance(escaping_error, ProcessError):
                escaping_error.stage_timeout = dict(timeout_decision) if timeout_decision is not None else None
    if watchdog_errors:
        raise ProcessError("Activity supervision failed; tracked workers have been stopped") from watchdog_errors[0]
    result = child.wait(timeout=1), watchdog_fired.is_set()
    # Only now, with the provider collected, does a deferred signal reach the caller's
    # own handler (the stage's interrupt, or an ignore under nohup). Behind an error
    # already propagating it is dropped: that error ends the stage.
    for sig in dict.fromkeys(deferred):
        signal.raise_signal(sig)
    return result
