"""Owned shell-command execution for verification and replay.

The actual command remains the caller's Popen child. An independent keeper
bounds its native process tree when the caller disappears. Admission and final
records live beside retained output, never inside a disposable scratch tree.
This module does not read or write run state; runner_check binds CHECKPOINT.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

import hashlib
import os
import subprocess
import time
import uuid
from contextvars import ContextVar
from pathlib import Path

try:
    from . import autocode_capped_output as capped
    from . import autocode_command_receipt as receipts
    from . import autocode_npm_scripts as npm_scripts
    from . import autocode_process as processes
    from . import autocode_read_boundary as read_boundary
    from . import autocode_supervision as supervision
    from . import autocode_util as util
except ImportError:
    import autocode_capped_output as capped
    import autocode_command_receipt as receipts
    import autocode_npm_scripts as npm_scripts
    import autocode_process as processes
    import autocode_read_boundary as read_boundary
    import autocode_supervision as supervision
    import autocode_util as util

CHECKPOINT: ContextVar[Callable[..., object] | None] = ContextVar("verification_command_checkpoint", default=None)
CANCELLATION: ContextVar[Callable[[], object] | None] = ContextVar("verification_command_cancellation", default=None)
TAIL_CHARS = 4000
BASH = "/bin/bash"
# For a host with no bash: set pipefail where /bin/sh has it. The subshell keeps a shell that rejects
# the option (dash exits on a bad `set` option) from dying before the command runs.
SH_PIPEFAIL = "(set -o pipefail) 2>/dev/null && set -o pipefail; "


class CheckCancelled(BaseException):
    """Unwind every proof fallback after an observed request, without granting proof authority."""

    def __init__(self, request):
        super().__init__("The running verification was stopped")
        self.request = request


def _wait(process, deadline, cancellation):
    """Poll only cancellable commands, preserving their original absolute deadline."""
    while True:
        if cancellation is not None and (request := cancellation()):
            raise CheckCancelled(request)
        remaining = None if deadline is None else max(0, deadline - time.monotonic())
        interval = (
            min(remaining, processes.STOP_CHECK_SECONDS) if remaining is not None else processes.STOP_CHECK_SECONDS
        )
        try:
            return process.wait(timeout=remaining if cancellation is None else interval)
        except subprocess.TimeoutExpired:
            if cancellation is None or (deadline is not None and time.monotonic() >= deadline):
                raise


def shell():
    """The shell a check runs under: bash when installed (Ubuntu's /bin/sh is dash, which has no pipefail)."""
    return BASH if os.access(BASH, os.X_OK) else "/bin/sh"


_READONLY_PROBE_PREFIX = (
    "/usr/bin/sandbox-exec",
    "-p",
    read_boundary.agent_sandbox.READONLY_PROBE_PROFILE,
    "/bin/sh",
    "-c",
)


def _unwrap_readonly_probe(command: str) -> str | None:
    """When ``command`` is ``builder_failure.readonly_probe``'s Seatbelt wrapper, return its inner shell string."""
    import shlex

    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if len(words) == 6 and tuple(words[:5]) == _READONLY_PROBE_PREFIX:
        return words[5]
    return None


def shell_argv(command):
    """argv that runs ``command`` with pipefail, so an output filter (``... | tail``) cannot hide a failing
    first stage behind its own exit code (#1110)."""
    if shell() == BASH:
        return [BASH, "-o", "pipefail", "-c", command]
    return ["/bin/sh", "-c", SH_PIPEFAIL + command]


def processes_absent(metadata):
    """Whether a readable receipt's recorded processes are all gone.

    An armed or stopping receipt is not a finished inventory, so it stays held
    unless its keeper was lost with it (#2718): nothing can ever finish that
    receipt, and the release still requires the owner, keeper, provider and
    every recorded row gone by birth, plus no live process in the provider's
    recorded session or group — a whole-host check that can only extend the
    hold (a reused PID or session number keeps it). Unreadable bytes, a live
    process, or denied inspection return false so the hold stays. Absence is
    not command evidence.
    """
    final = receipts.load(metadata)
    if not final or final.get("phase") not in ("stopped", "uncertain", "armed", "stopping"):
        return False
    rows = [metadata["provider"], metadata["keeper"], metadata["owner"], *final["processes"]]
    if processes.live_processes(rows):
        return False
    if final.get("phase") in ("stopped", "uncertain"):
        return True
    provider = metadata["provider"]
    wanted = {key: provider.get(key) for key in ("session", "group")}
    for pid in processes.process_ids():
        try:
            if (wanted["session"] is not None and os.getsid(pid) == wanted["session"]) or (
                wanted["group"] is not None and os.getpgid(pid) == wanted["group"]
            ):
                return False
        except (ProcessLookupError, PermissionError, OSError):
            continue
    return True


def reconcile(metadata):
    """Allow retry only after authenticated cleanup and fresh native absence.

    Owner death invalidates proof but a completed keeper cleanup permits a new
    command. Denied inspection or an unfinished/malformed receipt stays held.
    """
    final = receipts.load(metadata)
    if not receipts.cleanup_complete(metadata):
        receipt_path = metadata.get("receipt") if isinstance(metadata, dict) else None
        detail = f" ({receipt_path})" if isinstance(receipt_path, str) and receipt_path else ""
        raise receipts.OwnershipUncertain(
            f"Command cleanup has no authenticated terminal receipt; retain ownership evidence{detail}"
        )
    try:
        rows = [metadata["provider"], metadata["keeper"], *final["processes"]]
        if processes.live_processes(rows):
            raise receipts.OwnershipUncertain(
                "Owned verification processes are still alive; reconcile them before retrying"
            )
    except (processes.ProcessError, OSError, ValueError, KeyError, TypeError) as error:
        raise receipts.OwnershipUncertain("Cannot verify native command cleanup; retry remains blocked") from error
    return final


def _python_script(command, env, cwd=None):
    """Resolve a shell-string command to a Python script path, or None.

    The #704 seam executes fixture providers in-process; native binaries and
    shell syntax the parser cannot model fall back to the supervised spawn.
    """
    import shlex
    import shutil as shutil_module

    # Conservatively preserve shell semantics: even quoted metacharacters
    # may use the ordinary supervisor rather than this test-only shortcut.
    if any(character in command for character in "|&;<>()$`\n\r*?[]{}~#"):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words:
        return None
    search_path = (env or {}).get("PATH") if isinstance(env, dict) else None
    executable = words[0]
    if cwd is not None:
        directory = Path(cwd).resolve()
        if os.path.dirname(executable) and not os.path.isabs(executable):
            executable = str(directory / executable)
        # The shell resolves relative PATH entries after changing directory.
        if search_path is None:
            search_path = os.environ.get("PATH", os.defpath)
        search_path = os.pathsep.join(
            entry if os.path.isabs(entry) else str(directory / entry) for entry in search_path.split(os.pathsep)
        )
    resolved = shutil_module.which(executable, path=search_path)
    if resolved is None:
        return None
    try:
        with open(resolved, "rb") as handle:
            if handle.read(2) != b"#!":
                return None
            first_line = handle.readline().decode("utf-8", "replace")
    except OSError:
        return None
    return resolved if "python" in first_line else None


def _run_in_process(command, cwd, log_path, script, timeout, env):
    """#704 seam: execute a Python-shebang provider in-process (test hook).

    Produces the same result dict as the supervised path minus the keeper
    metadata: the timeout is documented as unenforced here (a test-only fake
    cannot be interrupted mid-runpy), and no admission receipt is written.
    """
    import shlex

    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    directory = log_path.parent / "command-supervision" / uuid.uuid4().hex
    directory.mkdir(parents=True)
    capture = log_path.with_name(f"{log_path.stem}-{directory.name}{log_path.suffix}")
    started = time.monotonic()
    words = shlex.split(command)
    executed = util.run_process([script, *words[1:]], env=env, cwd=str(cwd))
    # The handler's streams are text; a handler that returns bytes is decoded the same way (#931).
    data = "".join(
        stream.decode("utf-8", "replace") if isinstance(stream, bytes) else stream or ""
        for stream in (executed.stdout, executed.stderr)
    )
    capture.write_bytes(data.encode("utf-8", "replace"))
    return {
        "command": command,
        "exit_code": executed.returncode,
        "timed_out": False,
        "duration_seconds": round(time.monotonic() - started, 2),
        "output": str(capture),
        "output_sha256": hashlib.sha256(data.encode("utf-8", "replace")).hexdigest(),
        "tail": data[-TAIL_CHARS:],
        "in_process": True,
        "execution_environment_sha256": util.digest(env),
    }


def _tail(path):
    """The last TAIL_CHARS bytes of the output, read from the end."""
    with open(path, "rb") as stream:
        stream.seek(0, os.SEEK_END)
        stream.seek(max(0, stream.tell() - TAIL_CHARS))
        return stream.read().decode("utf-8", "replace")


# A launch the host refused, or whose keeper never armed, ran nothing: no keeper owned it and the command
# was never released (autocode_supervision.LaunchRefused, LaunchLimitExpired). During a host-wide stall that
# failure is transient (#4463: a check of a Tester report failed this way and the run charged it to the model's
# report repair). The launch is tried again after these pauses, within the command's own deadline.
PRE_ADMISSION_RETRY_SECONDS = (5, 30)


def run(command, cwd, log_path, *, timeout, env, held_launch=None, deadline_monotonic=None, **options):
    """``_run``, tried again when a launch ran nothing because supervision never admitted it (#4463).

    Only an ordinary launch is retried: a native held launch seals one exact output slot. The deadline of the
    first try bounds every later one; a failure that persists, or no time left, raises as before.
    """
    first = util.monotonic()  # the wrapper's own clock: a caller's patched one belongs to the launch
    deadline = first + timeout if timeout is not None else None
    if deadline_monotonic is not None:
        deadline = min(deadline, deadline_monotonic) if deadline is not None else deadline_monotonic
    bound = deadline_monotonic  # the first try keeps the caller's own; a retry is held to the first try's deadline
    for pause in (*PRE_ADMISSION_RETRY_SECONDS, None):
        try:
            return _run(
                command,
                cwd,
                log_path,
                timeout=timeout,
                env=env,
                held_launch=held_launch,
                deadline_monotonic=bound,
                **options,
            )
        except (supervision.LaunchRefused, supervision.LaunchLimitExpired):
            late = deadline is not None and util.monotonic() + pause >= deadline if pause is not None else True
            if held_launch is not None or late:
                raise
            util.sleep(pause)
            bound = deadline
    raise AssertionError("unreachable")


def _run(
    command,
    cwd,
    log_path,
    *,
    timeout,
    env,
    checkpoint=None,
    held_launch=None,
    activity=None,
    activity_checkpoint=None,
    deadline_monotonic=None,
):
    """Execute with durable ownership; return the exclusive capture path in output.

    A command run in a proof copy runs inside the read boundary where the host has one
    (autocode_read_boundary, #4152 phase 3), and its receipt records the boundary or why there is none."""
    # Capture before any watchdog starts: ContextVars do not follow its thread.
    cancellation = CANCELLATION.get()
    if cancellation is not None and (request := cancellation()):
        raise CheckCancelled(request)
    in_process_script = None
    # A test-only in-process seam cannot provide native ownership, deadline
    # enforcement or admission callbacks. Those calls retain supervision.
    if (
        os.environ.get("AUTOCODE_RUN_PROCESS")
        and held_launch is None
        and activity is None
        and activity_checkpoint is None
        and deadline_monotonic is None
        and checkpoint is None
        and CHECKPOINT.get() is None
        and cancellation is None
    ):
        in_process_script = _python_script(command, env, cwd)
    if in_process_script is not None:
        return _run_in_process(command, cwd, log_path, in_process_script, timeout, env)
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    directory = log_path.parent / "command-supervision" / uuid.uuid4().hex
    directory.mkdir(parents=True)
    # Native held launches already seal their exact fresh output slot.
    # Keep that slot exclusive; ordinary calls receive a retained sibling.
    capture = (
        log_path
        if held_launch is not None
        else log_path.with_name(f"{log_path.stem}-{directory.name}{log_path.suffix}")
    )
    inner_readonly = _unwrap_readonly_probe(command) if held_launch is None else None
    boundary = (
        read_boundary.for_command(cwd, outputs=[log_path.parent], deny_writes=inner_readonly is not None)
        if held_launch is None
        else None
    )
    executed_command = (
        inner_readonly
        if inner_readonly is not None and boundary is not None and boundary[1].get("backend") == "seatbelt"
        else command
    )
    if held_launch is None:
        executed_command = npm_scripts.resolve_no_install(
            executed_command, cwd, (env or {}).get("PATH") if isinstance(env, dict) else None
        )
    started = time.monotonic()
    deadline = started + timeout if timeout is not None else None
    if deadline_monotonic is not None:
        deadline = min(deadline, deadline_monotonic) if deadline is not None else deadline_monotonic
    process = metadata = watch = stats = None
    exit_code = None
    timed_out = False
    ownership_error = None
    interrupted = None
    observed_request = None

    def stop_requested():
        nonlocal observed_request
        observed_request = cancellation()
        return bool(observed_request)

    def admit(value):
        nonlocal metadata
        metadata = value
        util.atomic_json(
            directory / "admission.json",
            {
                "schema": 1,
                "command": command,
                "cwd": str(Path(cwd).resolve()),
                "output": str(capture.resolve()),
                "timeout_seconds": timeout,
                "deadline_monotonic": deadline,
                "supervision": value,
            },
        )
        callback = checkpoint if checkpoint is not None else CHECKPOINT.get()
        if callback is not None:
            callback(command, capture, value)

    try:
        with capture.open("xb") as output:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                timed_out = True
            else:
                options = dict(
                    cwd=cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=env,
                )
                watch = capped.Watch(output.fileno())
                watch.start()
                try:
                    if held_launch is None:
                        with supervision.launch_command(
                            [*boundary[0], *shell_argv(executed_command)],
                            receipt_path=directory / "supervision.json",
                            timeout=remaining,
                            checkpoint=admit,
                            **options,
                        ) as process:
                            remaining = None if deadline is None else max(0, deadline - time.monotonic())
                            try:
                                exit_code = (
                                    process.wait(timeout=remaining)
                                    if cancellation is None
                                    else _wait(process, deadline, cancellation)
                                )
                            except subprocess.TimeoutExpired:
                                timed_out = True
                                # The keeper owns deadline escalation. Reap only this actual
                                # child; never substitute its cleanup receipt for waitpid.
                                process.wait(timeout=8)
                            if deadline is not None and time.monotonic() >= deadline:
                                timed_out = True
                    else:
                        # This callback supplies transport, never native authority.
                        # The concrete original owner seals/releases its actual child
                        # through the sole ProcessTree's deadline/cleanup callback.
                        with held_launch(
                            receipt_path=directory / "supervision.json",
                            timeout=remaining,
                            checkpoint=admit,
                            options=options,
                        ) as (process, on_root):
                            remaining = None if deadline is None else max(0, deadline - time.monotonic())
                            if remaining is not None and remaining <= 0:
                                timed_out = True
                            else:
                                exit_code, timed_out = processes.wait_for_stage(
                                    process,
                                    remaining,
                                    lambda _rows: None,
                                    on_root=on_root,
                                    activity=activity,
                                    activity_checkpoint=activity_checkpoint,
                                    stop_requested=stop_requested if cancellation is not None else None,
                                )
                                if timed_out and observed_request:
                                    raise CheckCancelled(observed_request)
                            if deadline is not None and time.monotonic() >= deadline:
                                timed_out = True
                finally:
                    watch.stop()
                    stats = watch.finish()
    except BaseException as error:
        if metadata is not None:
            try:
                final = reconcile(metadata)
            except receipts.OwnershipUncertain as uncertain:
                if isinstance(error, CheckCancelled):
                    uncertain.check_cancelled = True
                raise
            if isinstance(error, CheckCancelled):
                interrupted = error
                timed_out = False
            elif final["cause"] == "stage_deadline" and isinstance(error, supervision.SupervisionError):
                timed_out = True
            elif isinstance(error, supervision.SupervisionError):
                ownership_error = str(error)
            else:
                raise
        else:
            # Admission was never acknowledged: the bootstrap was never released.
            # launch's finally still reaps its setup children before returning.
            raise
    if metadata is not None:
        final = reconcile(metadata)
        timed_out = timed_out or final["cause"] == "stage_deadline"
    if timed_out:
        exit_code = None
    result = {
        "command": command,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_seconds": round(time.monotonic() - started, 2),
        "output": str(capture),
        "output_sha256": util.file_hash(capture),
        "tail": _tail(capture),
        # The persisted receipt is the re-authenticatable form of what the
        # caller holds, so the environment binding is recorded here, before
        # persistence, from the exact env this launch uses (#3981).
        "execution_environment_sha256": util.digest(env),
    }
    if boundary is not None:
        result["read_boundary"] = boundary[1]
    if boundary is not None:
        result["read_boundary"] = boundary[1]
    if stats and stats["truncated"]:
        result.update(output_truncated=True, output_bytes=stats["total"], output_limit_bytes=stats["limit"])
    if metadata is not None:
        result.update(
            supervision=metadata,
            supervision_sha256=util.file_hash(metadata["receipt"]),
            supervision_errors=list(process.supervision_errors) if process is not None else [],
        )
    if ownership_error:
        result["error"] = ownership_error
        result["exit_code"] = None
    if interrupted is not None:
        result.update(interrupted=True, exit_code=None)
    util.atomic_json(directory / "result.json", result)
    if interrupted is not None:
        raise interrupted
    return result
