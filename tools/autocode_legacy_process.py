"""Conservative legacy-worker checks scoped to a run path.

The owned process marker remains authoritative. Legacy ps command text is only
fallback evidence; path boundaries keep a relative suffix in another absolute
workspace path from being mistaken for this run. Ambiguous bare relative paths
remain blocking rather than risking a duplicate worker.
"""

import contextlib
import os
import re
import subprocess
import time
from pathlib import Path

try:
    from .autocode_subcommands import RUNS_NO_STAGE, STAGE_ACTIONS, SUBCOMMANDS
    from .autocode_util import Paused, read, redact
except ImportError:
    from autocode_subcommands import RUNS_NO_STAGE, STAGE_ACTIONS, SUBCOMMANDS
    from autocode_util import Paused, read, redact

try:
    import psutil
except ImportError:  # only the exact-argv refinements below need it; the ps scan stands alone
    psutil = None

# The scripts a stage-running AutoCode process executes: the source runner, the
# installed console script, the parallel Builder worker and the controller
# scripts. `autopilot.py` is no longer started as a script (the retired dashboard
# and macOS app ran it), but a worker an older version started may still hold a run.
OBSERVER_SCRIPTS = ("autocode.py", "autocode_entry.py", "autocode")
RUNNER_SCRIPTS = (*OBSERVER_SCRIPTS, "autocode_builder_worker.py", "autopilot.py", "autocode_orchestrator.py")
RUNNER_MODULES = ("autocode", "autocode_entry", "autocode_cli.autocode", "autocode_cli.autocode_entry")
RUNNER_MODULE_MARKER = re.compile(r"(?:^|\s)-m\s+(?:" + "|".join(map(re.escape, RUNNER_MODULES)) + r")(?:\s|$)")
PROVIDER_VERBS = {"codex": "exec", "opencode": "run", "opencode.exe": "run"}
# The client commands: each starts its own `autocode` child (or a detached drive) for every action on a
# run and runs no stage itself, so a process running one is a viewer of the run, whatever run it names.
# An agent polls `autocode agent-step status --run-dir RUN` a second after starting RUN; read as a runner,
# that poll refused the start it was waiting for (#4357).
CLIENT_COMMANDS = frozenset({"chat", "agent-step", "mcp"})
CLIENT_MODULES = frozenset(SUBCOMMANDS[command] for command in CLIENT_COMMANDS)
PROCESS_GONE = object()
# Interpreter switches that take no value, so the next argument is still the script.
PYTHON_FLAGS = re.compile(r"-[BbdEIiOPqRSsuv]+")


class LegacyProcessBusy(Paused):
    """A refusal with the evidence available to this very process-list scan."""

    def __init__(self, pid, argv, run_dir=None):
        # The run it works on, so the refusal says which one (#4452); its path is this run's own, never another's.
        owner = f" (it works on run {Path(run_dir).name})" if run_dir is not None else ""
        super().__init__("PAUSED_WORKSPACE_BUSY", f"Existing run process {pid} is active; leave it untouched{owner}")
        if argv is None:
            evidence, category = "unconfirmed", "unknown"
        elif os.path.basename(argv[0]) in PROVIDER_VERBS:
            evidence, category = "exact-arguments", "provider-command"
        else:
            evidence, category = "exact-arguments", "possible-runner"
        status = "unknown"
        if argv is not None:
            status = "present" if "--status" in (_entry_arguments(argv) or []) else "absent"
        # Fixed vocabulary only. The process list and argv may contain credentials or task text.
        self.diagnostic = f"Process check for PID {pid}: evidence={evidence} category={category} status-option={status}"


def cli_refusal_text(error):
    if isinstance(error, LegacyProcessBusy):
        return f"{error}\n{error.diagnostic}"
    return str(error)


def references_run(command, absolute, relative):
    return any(
        re.search(r"(?:^|[\s='\"(])" + re.escape(path) + r"(?=$|[/\s'\")])", command) for path in (absolute, relative)
    )


def _python_interpreter(path):
    return os.path.basename(path).lower().startswith("python")


def _entry_arguments(argv, *, strict=False):
    """The common argument tail for supported source, module and console entries."""
    if not argv:
        return None
    index = 1
    if _python_interpreter(argv[0]):
        if any(character.isspace() for character in os.path.basename(argv[0])):
            return None
        while index < len(argv) and PYTHON_FLAGS.fullmatch(argv[index]):
            if strict and argv[index] not in ("-B", "-u"):
                return None
            index += 1
        if argv[index : index + 1] == ["-m"]:
            if index + 1 >= len(argv) or argv[index + 1] not in RUNNER_MODULES:
                return None
            index += 2
        elif index < len(argv) and os.path.basename(argv[index]) in OBSERVER_SCRIPTS:
            index += 1
        else:
            return None
    elif os.path.basename(argv[0]) != "autocode":
        return None
    return argv[index:]


def _readonly_runner_argv(argv):
    """Accept only a complete, non-mutating public observer argument vector."""
    args = _entry_arguments(argv, strict=True)
    if args is None:
        return False
    if args[:2] == ["coordinate", "status"]:
        reader, index = "coordinate-status", 2
    elif args[:2] == ["intervention", "inspect"]:
        reader, index = "inspect", 2
    else:
        reader, index = None, 0
    paths = {}
    inspected = False
    as_json = False
    while index < len(args):
        option, separator, value = args[index].partition("=")
        if option in ("--status", "--dry-run") and not separator:
            if reader is not None:
                return False
            reader = option
            index += 1
            continue
        if option == "--json" and not separator:
            if as_json:
                return False
            as_json = True
            index += 1
            continue
        if option == "--inspect-evidence" and not separator:
            if inspected:
                return False
            inspected = True
            index += 1
            continue
        if option not in ("--workspace", "--run-dir") or option in paths:
            return False
        if not separator:
            index += 1
            if index >= len(args):
                return False
            value = args[index]
        if not value or "\n" in value or "\r" in value or not Path(value).is_absolute():
            return False
        paths[option] = value
        index += 1
    if reader == "coordinate-status":
        return set(paths) == {"--run-dir"} and as_json and not inspected
    if reader not in ("--status", "--dry-run", "inspect"):
        return False
    return (
        set(paths) == {"--workspace", "--run-dir"}
        and (reader != "inspect" or as_json)
        and (reader == "--status" or not inspected)
        and (reader != "--dry-run" or not as_json)
    )


def _runner_marker(command):
    return bool(
        any(script in command for script in RUNNER_SCRIPTS if script != "autocode")
        or re.search(r"(?:^|\s)(?:\S*/)?autocode(?:\s|$)", command)
        or RUNNER_MODULE_MARKER.search(command)
    )


def _provider_marker(command):
    return any(
        re.search(r"(?:^|\s)(?:\S*/)?" + re.escape(name) + r"\s+" + re.escape(verb) + r"(?:\s|$)", command)
        for name, verb in PROVIDER_VERBS.items()
    )


def duplicate_runner_command(command):
    """Detect a possible runner from ps text, without granting reader authority.

    This coarse scan includes status readers. Only authenticated exact argv may
    exempt them; wrappers and helper apps are refined after the scan.
    """
    parts = command.split(None, 2)
    if len(parts) < 2:
        return False
    name = os.path.basename(parts[0])
    if name in PROVIDER_VERBS:
        return parts[1] == PROVIDER_VERBS[name]
    return (_python_interpreter(name) or name == "autocode") and (name == "autocode" or _runner_marker(command))


def _possible_runner_argv(argv, command):
    """Classify a possible runner using actual executable argument boundaries."""
    name = os.path.basename(argv[0])
    if name in PROVIDER_VERBS:
        return argv[1:2] == [PROVIDER_VERBS[name]]
    if name == "autocode":
        return True
    if not _python_interpreter(name):
        return False
    index = 1
    while index < len(argv) and PYTHON_FLAGS.fullmatch(argv[index]):
        index += 1
    if argv[index : index + 1] == ["-m"]:
        return (index + 1 < len(argv) and argv[index + 1] in RUNNER_MODULES) or _runner_marker(command)
    if index < len(argv) and any(runner in os.path.basename(argv[index]) for runner in RUNNER_SCRIPTS):
        return True
    return _runner_marker(command)


def not_a_runner(argv):
    """True when a process's exact argument vector shows it runs no stage itself.

    Two cases, both settled from argument boundaries that ps text loses:
    a Python program other than AutoCode whose arguments merely carry a runner
    command line (a launcher, a terminal holder, a test harness), and a client
    command (CLIENT_COMMANDS: `autocode chat`, `agent-step`, `mcp`), which starts
    its own `autocode` child for every action and so is a viewer of the run, or a subcommand that only
    reads, lists or dispatches runs (autocode_subcommands.RUNS_NO_STAGE, such as `worker launches`).
    Anything else, including `python -c`, `python -m` and an unknown interpreter switch, is left to the ps verdict.
    """
    if not argv:
        return False
    args = _entry_arguments(argv)
    if args is not None:
        return _runs_no_stage(args) or _readonly_runner_argv(argv)
    name = os.path.basename(argv[0])
    index = 1
    if _python_interpreter(name):
        if any(character.isspace() for character in name):
            return False
        while index < len(argv) and PYTHON_FLAGS.fullmatch(argv[index]):
            index += 1
        if argv[index : index + 1] == ["-m"] and index + 1 < len(argv):
            return argv[index + 1].removeprefix("autocode_cli.") in CLIENT_MODULES
        if index >= len(argv) or argv[index].startswith("-"):
            return False
        script = os.path.basename(argv[index])
        if script.removesuffix(".py") in CLIENT_MODULES:
            return True
        if script not in RUNNER_SCRIPTS:
            return not any(runner in script for runner in RUNNER_SCRIPTS)
    return False


def _runs_no_stage(args):
    """A client command, or a subcommand that only reads, lists or dispatches runs (RUNS_NO_STAGE)."""
    if not args:
        return False
    if args[0] in CLIENT_COMMANDS:
        return True
    return args[0] in RUNS_NO_STAGE and not (args[1:2] and args[1] in STAGE_ACTIONS.get(args[0], ()))


def _exact_argv(pid, command):
    """The argument vector of ``pid``, only while it is still the process ps listed as ``command``.

    PROCESS_GONE only when the listed process has already exited; None when it
    cannot be read or matched, so the conservative ps verdict stands. A zombie has
    exited too: it runs nothing and holds no lock, only an exit status its parent
    has not collected yet, so it is gone, as ``autocode_process.live_processes``
    counts it (#4083). A client that polls ``--status`` while it launches its next
    action left such a reader behind for an instant, and ps still listed its old
    command line, which refused the launch as a duplicate runner.
    """
    if psutil is None:
        return None
    try:
        process = psutil.Process(pid)
        argv = process.cmdline()
        if argv and " ".join(argv) == command:
            return argv
        # Linux reads a zombie's arguments as empty rather than refusing them.
        return PROCESS_GONE if process.status() == psutil.STATUS_ZOMBIE else None
    except psutil.NoSuchProcess:  # ZombieProcess included
        return PROCESS_GONE
    except (psutil.Error, OSError):
        return None


def own_lineage():
    """This process and every process it descends from.

    None of them is a competing runner: the shell, launcher or chat that started
    this command is waiting on it, and a writer elsewhere still meets the
    per-workspace lock. Without psutil only the parent is known.
    """
    pids = {os.getpid(), os.getppid()}
    if psutil is not None:
        with contextlib.suppress(psutil.Error, OSError):
            pids.update(parent.pid for parent in psutil.Process(os.getpid()).parents())
    return pids


def _process_commands(output):
    """Keep argument continuations attached to their numeric ps PID row.

    Dropping an unframed continuation could hide a mutation after a seemingly
    canonical --status command. Preserve its newline so the reader grammar
    refuses that ambiguous entry. Never expose malformed process text.
    """
    entry = None
    for line in output.splitlines():
        parts = line.lstrip().split(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[0-9]+", parts[0]):
            if entry is not None:
                yield entry
            entry = (int(parts[0]), parts[1])
        elif entry is not None:
            entry = (entry[0], entry[1] + "\n" + line)
        elif line.strip():
            raise Paused("PAUSED_PROCESS_CHECK", "Cannot parse legacy workers; refuse possible duplicate launch")
    if entry is not None:
        yield entry


INSPECTION_SECONDS = 30
# How long a listed process whose arguments could not confirm it is watched for its exit before it is refused.
# 2 s missed a process that was gone a few seconds later (#4452).
EXIT_OBSERVATION_SECONDS = 5.0


def _exits_now(pid):
    """True when ``pid`` finishes exiting within EXIT_OBSERVATION_SECONDS: gone, or a zombie.

    A process ps listed can be part way through exiting when its arguments are read: macOS
    then refuses them (EINVAL, which psutil reports as AccessDenied) and Linux reads them
    empty, a moment before it is a zombie (#4083). A client polling ``--status`` while it
    launches its next action left exactly such a reader, and its stale listing refused the
    launch. This is observed, not assumed: a process still alive at the end is refused.
    """
    if psutil is None:
        return False
    deadline = time.monotonic() + EXIT_OBSERVATION_SECONDS
    try:
        process = psutil.Process(pid)
        while process.status() != psutil.STATUS_ZOMBIE:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError):
        return False
    return True


def _readable_argv(pid, listed_at=None):
    """``pid``'s arguments as they read now, after it outlived the exit watch; None when they still cannot be read.

    ps lists a command line that can differ from the process's current arguments (an exec since the listing, or
    text ps renders differently), and macOS refuses the arguments of a process part way through starting or
    exiting. Read again once it has settled, the arguments decide as exact ones do (#4452).
    """
    if psutil is None:
        return None
    try:
        process = psutil.Process(pid)
        if listed_at is not None and process.create_time() > listed_at:
            return None  # a new process took the pid after the listing: it says nothing about the listed one
        argv = process.cmdline()
    except (psutil.Error, OSError):
        return None
    return argv or None


def _cannot_inspect(cause):
    """The refusal when the process listing fails, naming how it failed (#1059): ps could not start, did
    not finish, or exited with an error (its first stderr line, bounded and redacted). The listing
    itself, other tasks' commands and the environment are never shown."""
    return Paused("PAUSED_PROCESS_CHECK", f"Cannot inspect legacy workers ({cause}); refuse possible duplicate launch")


def assert_no_legacy_process(run_dir, workspace):
    """Read process metadata internally; never print unrelated command arguments."""
    marker_path = Path(run_dir) / "active-processes.json"
    if marker_path.exists():
        try:
            from . import autocode_process as processes
        except ImportError:
            import autocode_process as processes
        marker = read(marker_path)
        owned = marker.get("processes", [])
        if not owned or processes.live_processes(owned):
            raise Paused(
                "PAUSED_WORKSPACE_BUSY",
                "Provider commands from an earlier stage may still be alive; inspect its checkpoint",
            )
    listed_at = time.time()
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=INSPECTION_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        if isinstance(error, OSError) and "operation not permitted" in str(error).lower():
            # The per-workspace flock still serializes writers when process listing is blocked.
            return
        raise _cannot_inspect(
            f"ps did not finish within {INSPECTION_SECONDS} s"
            if isinstance(error, subprocess.TimeoutExpired)
            else f"ps could not start: {error.strerror or type(error).__name__}"
        ) from error
    if result.returncode and "operation not permitted" in (result.stderr or "").lower():
        # The per-workspace flock above still serializes writers for this
        # workspace. Sandboxed hosts may deny a machine-wide process listing,
        # which must not prevent an independent workspace from running.
        return
    if result.returncode:
        detail = next((line.strip() for line in (result.stderr or "").splitlines() if line.strip()), "")
        raise _cannot_inspect(f"ps exited {result.returncode}" + (f": {redact(detail)[:200]}" if detail else ""))
    marker = str(Path(run_dir).resolve())
    relative = os.path.relpath(marker, Path(workspace).resolve())
    # Skip the runner and everything that launched it: a shell running our own
    # command text (e.g. zsh -lc '... autocode.py ...'), a Python launcher or the
    # chat that started this command is not a duplicate runner.
    lineage = own_lineage()
    for pid, command in _process_commands(result.stdout):
        if pid in lineage:
            continue
        # Also catches an orphaned Codex child with an output path in this run.
        if not references_run(command, marker, relative):
            continue
        argv = _exact_argv(pid, command)
        if argv is PROCESS_GONE:
            continue
        if argv is not None:
            possible = _possible_runner_argv(argv, command) and not not_a_runner(argv)
        else:
            # Text can identify a possible runner, but cannot exempt an observer.
            possible = duplicate_runner_command(command) or _runner_marker(command) or _provider_marker(command)
        if possible and argv is None:
            if _exits_now(pid):
                continue
            settled = _readable_argv(pid, listed_at)
            if (
                settled is not None
                and references_run(" ".join(settled), marker, relative)
                and not (_possible_runner_argv(settled, " ".join(settled)) and not not_a_runner(settled))
            ):
                # Its own arguments, read once it settled, still name this run and show an observer. Arguments
                # that no longer name the run say nothing the listing did not, so ps's verdict stands.
                continue
        if possible:
            raise LegacyProcessBusy(pid, argv, run_dir)
