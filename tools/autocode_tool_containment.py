"""Kernel containment for OpenCode tool subprocesses, not its authenticated client.

Strict mode deliberately exposes only the native shell tool. In-process file,
plugin and MCP tools cannot inherit a child-process sandbox and are not covered.

Two backends enforce the same authority (#709): macOS Seatbelt (sandbox-exec)
and Linux bubblewrap (bwrap). Each launch's manifest names the backend and its
version, so stage records say which kernel boundary applied.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from contextvars import copy_context
from pathlib import Path

try:
    from . import autocode_captured_process as captured
    from . import autocode_context as handoff_context
    from . import autocode_linux_copy_view as copy_view
    from . import autocode_native_conformance as native_conformance
    from . import autocode_person_text as person_text
    from . import autocode_shell_rule as shell_rule
    from . import autocode_tool_shell as tool_shell
    from . import autocode_util as util
    from .autocode_process import interruption_handler
    from .autocode_source_privacy import SECRET_NAME
except ImportError:
    import autocode_captured_process as captured
    import autocode_context as handoff_context
    import autocode_linux_copy_view as copy_view
    import autocode_native_conformance as native_conformance
    import autocode_person_text as person_text
    import autocode_shell_rule as shell_rule
    import autocode_tool_shell as tool_shell
    import autocode_util as util
    from autocode_process import interruption_handler
    from autocode_source_privacy import SECRET_NAME


SUPPORTED_VERSION = "1.18.33"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# The distribution package's path; a PATH lookup would let the caller pick the sandbox.
BWRAP = "/usr/bin/bwrap"
SEATBELT, BUBBLEWRAP = "seatbelt", "bubblewrap"
POLICY_FILES = {SEATBELT: "policy.sb", BUBBLEWRAP: "policy.bwrap"}
# The Kilo releases qualified on each backend: the contained-shell checks (tests.test_kilocode_policy's native
# Kilo tests) passed with that release and that sandbox. A release is added here only after they pass on it.
KILO_VERSIONS = {BUBBLEWRAP: ("7.8.3",), SEATBELT: ("7.8.27",)}
SYSTEM_READ_ROOTS = (
    "/bin",
    "/sbin",
    "/usr/bin",
    "/usr/sbin",
    "/usr/lib",
    "/usr/share",
    "/System/Library",
    "/Library/Apple/System/Library",
    # macOS's own LibreSSL reads its nonsecret configuration when a system library loads it (libcurl does, in
    # rustup's cargo proxy), and fails "Auto configuration failed" when the read is denied (#4017).
    "/private/etc/ssl/openssl.cnf",
    "/private/etc/ssl/x509v3.cnf",
)
# Linux runtime roots mounted read-only; a merged-/usr symlink is recreated, not followed.
LINUX_READ_ROOTS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
# Nonsecret loader, alternatives and account files that ordinary tools read.
LINUX_SYSTEM_FILES = (
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/alternatives",
    "/etc/localtime",
    "/etc/passwd",
    "/etc/group",
    "/etc/nsswitch.conf",
)
# prepare() names each launch's control directory uuid4().hex; nothing else matches.
CONTROL_NAME = re.compile("tool-containment-[0-9a-f]{32}")
# The runner-owned file whose presence makes a launch's shell refuse every command (lock_for_report_correction).
REPORT_LOCK_NAME = "report-only.lock"
REPORT_LOCK_MESSAGE = "AutoCode report correction permits no shell commands; return the corrected JSON report directly."
# .autocode directories, besides the run store, where AutoCode keeps other runs, programs and task
# flows, or the workspaces, archives, conversation records and indexes that hold them (#1250):
# archived task-worktree runs, `autocode arena` attempts, parallel Builder workspaces, run bundles,
# requirements conversation handoffs, conversation start markers, bug investigation workspaces,
# `autocode issue` worktrees, program state, `autocode review-pr` checkouts, the run registry,
# replay recordings, task-flow state, `autocode verify` checkouts and reports, and task or program
# worktrees. A native planning shell reads none of those that exist when its launch is prepared
# (private_run_reads()). Not every .autocode directory is listed: other launches' control directories
# and the rest stay readable. The modules that make these directories own their names;
# tests/test_tool_containment.py binds each entry to them. Program state and program worktrees
# come from the retired `autocode program` (archived on branch archive/program); they stay denied
# because older runs may have left them.
PRIVATE_STORES = (
    "archive",
    "arena",
    "builders",
    "bundles",
    "conversation-handoffs",
    "conversation-starts",
    "investigation",
    "issues",
    "programs",
    "pull-reviews",
    "registry",
    "replay",
    "task-flows",
    "verification",
    "worktrees",
)


class NativePermissionDenied(RuntimeError):
    """Effective provider policy denied a model-free proof; no permission is widened."""


class UnusableStore(ValueError):
    """A PRIVATE_STORES path that a planning boundary cannot deny as it stands (#1250).

    A symlink, even a dangling one, or anything else that is not a directory: bubblewrap hides a
    store under a tmpfs, which needs a directory to mount on, and denying a symlink's own path does
    not cover what it points to. The message names the path and what clears the refusal.
    """


class StorePause(util.Paused):
    """PAUSED_TOOL_CONTAINMENT about a private store, whose reason names it and what clears the stop (#1250).

    A store made after the launch's boundary was prepared, or one that became unusable since: the
    sandbox and the native setup are not the cause, so a caller adds no advice about them.
    """

    def __init__(self, reason):
        super().__init__("PAUSED_TOOL_CONTAINMENT", reason)


# Errors that name a private store and their own remedy; provider_launch.prepare adds none of its own.
STORE_ERRORS = (UnusableStore, StorePause)
# The seconds a model-free setup check and its one retry share (setup_check).
SETUP_CHECK_SECONDS = 60.0


class SetupCheckTimeout(subprocess.SubprocessError):
    """A model-free setup check ran out of time twice. Nothing says the setup itself is broken."""

    MODEL_FREE_TIMEOUT = True  # the run waits and asks again (autocode_setup_check_retry)


def setup_check(argv, *, what, timeout, **options):
    """Run one model-free setup check, and once more when it only ran out of time.

    A loaded host can take longer than a check's own limit just to start a process: a contained
    shell's ``exit 0`` overran 10 seconds at a load average of 235 and paused a run that had done
    nothing wrong. Running out of time says nothing about the sandbox or the tool, so the rule is the
    one Kilo's setup checks follow (providers.kilocode_probe, #2959). The first attempt keeps its
    ``timeout``. The retry starts after the first's process tree has stopped (captured.run_metadata)
    and gets what is left of SETUP_CHECK_SECONDS, never less than ``timeout``. A nonzero exit and an
    OS error are answers, not delays, and are returned or raised as they are, never retried.
    """
    started = time.monotonic()
    try:
        return captured.run_metadata(argv, timeout=timeout, **options)
    except subprocess.TimeoutExpired:
        again = max(timeout, SETUP_CHECK_SECONDS - (time.monotonic() - started))
    try:
        return captured.run_metadata(argv, timeout=again, **options)
    except subprocess.TimeoutExpired as error:
        raise SetupCheckTimeout(
            f"{what} did not answer within {timeout:g} seconds, nor within {again:g} on a second attempt; "
            "the check only ran out of time, and no provider was launched"
        ) from error


def _tool_version(executable, environment, workspace):
    """``EXECUTABLE --version``, as a setup check."""
    name = f"{Path(executable).name} --version"
    return setup_check(
        [executable, "--version"], what=name, env=environment, cwd=workspace, capture_output=True, text=True, timeout=15
    )


def _start_check(shell, root):
    """The boundary starts and supports literal, large and nested shell input."""
    what = "The contained shell's start check"
    return setup_check(
        [str(shell), "-c", tool_shell.input_probe()], what=what, cwd=root, capture_output=True, text=True, timeout=10
    )


DENIAL_CHANGED = "Private run-state read denial changed; no provider launched"
DENIAL_TEXT = re.compile(r"Operation not permitted|Permission denied|Read-only file system")
NO_OPENCODE = "strict tool containment cannot find the opencode executable on PATH"


def backend():
    """This host's containment backend name, or None where AutoCode has none."""
    return {"darwin": SEATBELT, "linux": BUBBLEWRAP}.get(sys.platform)


def kilo_versions(platform=None):
    """The Kilo releases qualified for this host's containment backend (or ``platform``'s); empty where none is."""
    host = {"darwin": SEATBELT, "linux": BUBBLEWRAP}.get(platform) if platform else backend()
    return KILO_VERSIONS.get(host, ())


def _bubblewrap_problem():
    """Why bwrap cannot create the namespaces a contained shell needs, or None.

    The probe mounts the fresh /dev and /proc every launch's bubblewrap_arguments()
    creates in the new PID namespace. Namespaces alone can work where that mount is
    refused: a container that masks system paths (Docker's default masks) blocks the
    fresh /proc mount, so the weaker no-proc probe passed exactly where the first real
    launch failed (#2373).
    """
    if not Path(BWRAP).is_file():
        return (
            "strict tool containment requires macOS sandbox-exec or Linux bubblewrap at "
            f"{BWRAP}; this machine is {sys.platform} without {BWRAP}"
        )
    try:
        probe = setup_check(
            [
                BWRAP,
                "--unshare-all",
                "--cap-drop",
                "ALL",
                "--ro-bind",
                "/",
                "/",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "/bin/sh",
                "-c",
                "exit 0",
            ],
            what="bubblewrap's namespace check",
            capture_output=True,
            text=True,
            timeout=15,
            env={"PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError) as error:
        return f"strict tool containment could not run {BWRAP}; this machine is {sys.platform}: {error}"
    if probe.returncode:
        detail = (probe.stderr.strip().splitlines() or ["no message"])[-1][:300]
        # "this machine is <platform>", as every other refusal says it (the CLI names the host the same way).
        return (
            f"strict tool containment found {BWRAP} but it cannot create the unprivileged namespaces "
            f"and fresh /proc mount a contained shell needs; this machine is {sys.platform}, where the "
            f"probe exited {probe.returncode}: {detail}. This host may disable unprivileged user "
            "namespaces, or mask system paths so the sandbox cannot mount its own /proc (Docker's "
            "default masks do); enable user namespaces, or run the outer container with "
            "--security-opt=systempaths=unconfined, or use an unmasked host"
        )
    return None


SEATBELT_LOOPBACK_NOTE = (
    "Seatbelt blocks stage loopback socket binds (127.0.0.1), while local runner proofs "
    "and --allow-uncontained-tools permit them"
)
SEATBELT_CODEX_LOOPBACK_NOTE = (
    "macOS Seatbelt blocks stage 127.0.0.1 loopback socket binds; local runner proofs permit them"
)
SEATBELT_PROBE_PROFILE = "(version 1)(allow default)(deny file-write*)"
_REAL_SEATBELT_CACHE: dict[tuple[str, str], str | None] = {}


def _seatbelt_problem():
    """Why sandbox-exec cannot enter a Seatbelt sandbox in this process, or None.

    A process already inside an outer macOS Seatbelt sandbox (Codex, --agent-sandbox,
    or a contained tool shell) cannot call sandbox_apply again (exit 71: Operation not
    permitted). The probe includes a deny rule because XNU accepts a nested empty
    ``(allow default)`` profile while refusing any real Seatbelt profile.
    """
    if not Path(SANDBOX_EXEC).is_file():
        return f"strict tool containment requires macOS sandbox-exec, which is missing at {SANDBOX_EXEC}"
    real_host = SANDBOX_EXEC == "/usr/bin/sandbox-exec" and os.uname().sysname == "Darwin"
    key = (sys.platform, SANDBOX_EXEC)
    if real_host and key in _REAL_SEATBELT_CACHE:
        return _REAL_SEATBELT_CACHE[key]
    try:
        probe = setup_check(
            [SANDBOX_EXEC, "-p", SEATBELT_PROBE_PROFILE, "/bin/sh", "-c", "exit 0"],
            what="Seatbelt's sandbox check",
            capture_output=True,
            text=True,
            timeout=15,
            env={"PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError) as error:
        problem = f"strict tool containment could not run {SANDBOX_EXEC}; this machine is {sys.platform}: {error}"
    else:
        if probe.returncode:
            detail = (probe.stderr.strip().splitlines() or ["no message"])[-1][:300]
            problem = (
                f"strict tool containment found {SANDBOX_EXEC} but it cannot enter a Seatbelt sandbox; "
                f"this machine is {sys.platform}, where the probe exited {probe.returncode}: {detail}. "
                "This process may already run inside an outer macOS Seatbelt sandbox, which forbids "
                "nested sandbox_apply; run outside the outer sandbox"
            )
        else:
            problem = None
    if real_host:
        _REAL_SEATBELT_CACHE[key] = problem
    return problem


def seatbelt_available() -> bool:
    """True when this host uses macOS Seatbelt and sandbox-exec is available; launches no subprocess."""
    if backend() != SEATBELT:
        return False
    return sandbox_problem() is None if sandbox_problem is not _sandbox_problem else Path(SANDBOX_EXEC).is_file()


loopback_bind_blocked = person_text.loopback_bind_blocked
seatbelt_loopback_diagnostic = person_text.seatbelt_loopback_diagnostic


def _sandbox_problem():
    """Why this host has no usable kernel sandbox for contained shells, or None.

    Runs no OpenCode: probes sandbox-exec on macOS (to detect outer Seatbelt sandboxes
    that refuse nested sandbox_apply) and bwrap on Linux (to detect disabled user
    namespaces or masked /proc mounts, #2373).
    """
    host = backend()
    if host is None:
        return (
            f"strict tool containment requires macOS sandbox-exec or Linux bubblewrap; this machine is {sys.platform}"
        )
    return _seatbelt_problem() if host == SEATBELT else _bubblewrap_problem()


sandbox_problem = _sandbox_problem


def backend_version(name):
    """The backend's own version for the transport identity: bwrap's, or macOS's for Seatbelt."""
    if name == BUBBLEWRAP:
        try:
            result = setup_check(
                [BWRAP, "--version"], what="bwrap --version", capture_output=True, text=True, timeout=15
            )
        except (OSError, subprocess.SubprocessError):
            return None
        version = result.stdout.strip()
        return version if version and not result.returncode else None
    if name == SEATBELT:
        return "macOS " + platform.mac_ver()[0] if platform.mac_ver()[0] else None
    return None


def unavailable(
    workspace=None, environment=None, *, command="opencode", supported=(SUPPORTED_VERSION,), label="OpenCode"
):
    """Why strict containment cannot be established on this machine, or None.

    Cheap run-setup check of what every launch's configure() refuses first: the
    platform, its sandbox (sandbox-exec, or bwrap able to create namespaces) and
    the installed provider version. It runs no conformance; None is not a proof,
    and each launch still runs configure().
    """
    problem = sandbox_problem()
    if problem:
        return problem
    env = dict(os.environ if environment is None else environment)
    executable = shutil.which(command, path=env.get("PATH", ""))
    if not executable:
        if command == "opencode" and label == "OpenCode":
            return NO_OPENCODE
        return f"strict tool containment cannot find the {Path(command).name} executable on PATH"
    try:
        result = _tool_version(executable, env, workspace)
    except (OSError, subprocess.SubprocessError) as error:
        return f"strict tool containment could not read the {label} version: {error}"
    return version_problem(result, supported=supported, label=label)


def version_problem(result, *, supported, label):
    """Why the provider whose ``--version`` gave ``result`` cannot run contained, or None."""
    if result is None:
        return f"strict tool containment cannot find the {label.lower()} executable on PATH"
    version = result.stdout.strip()
    if result.returncode or version not in supported:
        found = version if version and not result.returncode else f"unknown (exit {result.returncode})"
        wanted = " or ".join(supported) if supported else "a release qualified for this host's sandbox (none is yet)"
        return f"strict tool containment is qualified only for {label} {wanted}; this machine has {label} {found}"
    return None


def opencode_problem(result):
    """Why the OpenCode whose ``opencode --version`` gave ``result`` cannot run contained, or None.

    ``result`` is that command's CompletedProcess, or None when no opencode is on PATH.
    unavailable() and `autocode doctor` (which runs the command its own way) share this rule.
    """
    return version_problem(result, supported=(SUPPORTED_VERSION,), label="OpenCode")


def _path(value):
    path = Path(value).absolute()
    if path != path.resolve():
        # /var is the standard macOS alias, not a caller-controlled symlink.
        if str(path).startswith("/var/") and str(path.resolve()) == "/private" + str(path):
            return path.resolve()
        raise ValueError(f"Tool containment refuses a symlinked authority path: {path}")
    return path


def _read_root(value):
    """A read root as the kernel checks it: the canonical path its links lead to.

    Read authority on the resolved directory names exactly what the written path reads, so a link on
    the way (macOS's /tmp -> /private/tmp, a version manager's `current`, a virtualenv in a linked
    directory) is followed rather than refused, and a later change to the link cannot widen the grant.
    Write authority (workspace, scratch, run directory) still refuses links through _path.
    """
    return Path(value).absolute().resolve()


def _protected_path(value):
    # A copied symlink itself must be protected from unlink/replace. Resolve
    # its parent only: resolving the final link would protect a different file.
    path = Path(value).absolute()
    if path.parent.resolve() != path.parent:
        raise ValueError("Symlinked parent of protected authority path")
    return path


def _authority(workspace, scratch, read_roots, protected_paths):
    """The validated paths every backend enforces: (root, scratch, extra reads, protected)."""
    root, scratch = _path(workspace), _path(scratch)
    private = root / ".autocode"
    if not scratch.is_relative_to(private) or scratch == private:
        raise ValueError("Tool scratch must be a fresh owned child of workspace/.autocode")
    reads = {_read_root(p) for p in read_roots}
    if any(p == Path("/") or p == Path.home() for p in (root, *reads)):
        raise ValueError("Tool containment refuses an unscoped read root")
    protected = {
        private,
        root / ".git",
        root / ".opencode",
        root / "opencode.json",
        root / "opencode.jsonc",
        *(_protected_path(p) for p in protected_paths),
        *(p for p in reads if p.is_relative_to(root)),
    }
    return root, scratch, reads, protected


def writer_footprint(workspace, paths):
    """Normalize an exact literal task footprint without widening glob semantics.

    This helper does not authenticate the approved task. The runtime supplies
    its exact bounded paths; unsupported globs fail before native launch.
    Kernel enforcement, native shell-only conformance and actual launch seals
    remain necessary. A normalized path list is not a write-provenance receipt.
    """
    root = _path(workspace)
    if (
        not isinstance(paths, (list, tuple))
        or not paths
        or any(not isinstance(value, str) or not value for value in paths)
        or len(paths) != len(set(paths))
    ):
        raise ValueError("Task footprint requires nonempty unique literal paths")
    result = []
    for value in paths:
        part = Path(value)
        if (
            part.is_absolute()
            or ".." in part.parts
            or "\\" in value
            or "\x00" in value
            or value == "."
            or any(char in value for char in "*?[")
            or str(part) != value.rstrip("/")
            or set(part.parts) & {".git", ".autocode", ".autocode-ui", ".opencode"}
        ):
            raise ValueError("Task footprint needs portable relative literal paths; globs are unsupported")
        path = _path(root / part)
        if not path.is_relative_to(root) or path == root:
            raise ValueError("Task footprint escapes the owned project")
        result.append(value.rstrip("/"))
    if len(result) != len(set(result)):
        raise ValueError("Task footprint has duplicate normalized paths")
    return result


def _writer_path_kinds(workspace, paths):
    """Measure file/directory kind and conservatively refuse shared file inodes.

    A file grant uses literal, never subpath. Existing shared regular-file
    inodes cannot be separated by path-based enforcement. Actual native
    conformance must also deny creation of outside-source hard links.
    """
    root = _path(workspace)
    kinds = {}
    for name in paths:
        path = _path(root / name)
        kinds[name] = "directory" if path.is_dir() else "file"
        files = path.rglob("*") if path.is_dir() else (path,)
        for candidate in files:
            if not candidate.is_symlink() and candidate.is_file() and candidate.stat().st_nlink != 1:
                raise ValueError("Task footprint refuses a shared regular-file inode")
    return kinds


def _bound_path_kinds(footprint, kinds):
    """Copy the exact measured map; rendering must not measure kinds again."""
    if footprint is None:
        if kinds is not None:
            raise ValueError("An unscoped profile cannot receive writer kinds")
        return None
    if (
        not isinstance(kinds, dict)
        or set(kinds) != set(footprint)
        or any(value not in ("file", "directory") for value in kinds.values())
    ):
        raise ValueError("Writer kinds must match the exact footprint keys and values")
    return dict(kinds)


def _policy_inputs(read_roots, protected_paths):
    """Pin the full caller policy inputs without resolving final protected links."""
    return {
        "read_roots": [str(_read_root(value)) for value in read_roots],
        "protected_paths": [str(_protected_path(value)) for value in protected_paths],
    }


def private_run_reads(workspace, run_dir):
    """The private-read denial for a readonly planning shell of the run at ``run_dir`` (#1250).

    Unreadable, in this order: the workspace's whole run store (``.autocode/runs``: this run's
    state, events and receipts, and every sibling run, whatever its name), then each PRIVATE_STORES
    directory that exists now. Only this run's ``planning/`` directory, the immutable predecessor
    artifacts and deltas the planner is handed, and its context artifacts directory, where the
    handoff keeps whole what it sends only in summary and names by path for the stage to read
    (autocode_context.archive_directory, #3907), are read back in. A readable path is only an
    exception to this denial, never a grant: the rest of ``.autocode`` (project settings, retained
    design inputs, capture bundles, the shared evidence and output areas, launches' control
    directories) and the workspace keep their ordinary read-only authority.

    A missing store is not created: prepare() adds only the launch's own control directory to the
    workspace. A store path that is a symlink, even a dangling one, or not a directory raises
    UnusableStore. verify() computes this again before launch, so a store made after the profile
    was rendered pauses the launch (StorePause). Each entry is one mount and one rule, so the list
    stays this short however many runs and launches the workspace has held.
    """
    root = _path(workspace)
    private = root / ".autocode"
    store, run = private / "runs", _path(run_dir)  # _path refuses symlinked authority paths.
    if run.parent != store or not run.is_dir():
        raise ValueError("A private-read denial needs an existing run directly inside workspace/.autocode/runs")
    stores = []
    for path in (private / name for name in PRIVATE_STORES):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise UnusableStore(
                f"Planning tool containment cannot deny reading the private .autocode store {path}, which is "
                + ("a symlink" if path.is_symlink() else "not a directory")
                + "; replace it with a real directory, or remove it, then --resume-paused"
            )
        if path.exists():
            stores.append(_path(path))
    return {
        "run_dir": str(run),
        "denied": [str(path) for path in (store, *stores)],
        "readable": [str(_path(run / "planning")), str(_path(handoff_context.archive_directory(run)))],
    }


def _reparsed_string(path):
    """``path`` as a string in a Seatbelt profile that verify() parses again (_seatbelt_forms()).

    The same bytes json.dumps writes, refused where those bytes would hold an escape other than
    ``\\"`` and ``\\\\``: json.dumps writes a control character as another escape (``\\t``,
    ``\\u0001``), which the strict parse refuses and Seatbelt may read differently.
    """
    text = str(path)
    if any(ord(char) < 0x20 for char in text):
        raise ValueError(f"Seatbelt private-read containment refuses a control character in a path: {text!r}")
    return json.dumps(text, ensure_ascii=False)


def _private_read_rules(reads):
    """The Seatbelt lines enforcing private_run_reads(); verify() looks for these exact lines."""
    subpath = lambda p: "(subpath " + _reparsed_string(p) + ")"
    lines = []
    for value in reads["denied"]:
        denied = Path(value)
        exemption = [Path(p) for p in reads["readable"] if Path(p).is_relative_to(denied)]
        lines.append(
            "(deny file-read* (require-all "
            + subpath(denied)
            + "".join(" (require-not " + subpath(p) + ")" for p in exemption)
            + "))"
        )
    return lines


# Operand counts of every bwrap option bubblewrap_arguments() writes, and the ones that show a source.
BWRAP_OPERANDS = {
    "--unshare-all": 0,
    "--die-with-parent": 0,
    "--new-session": 0,
    "--cap-drop": 1,
    "--dev": 1,
    "--proc": 1,
    "--tmpfs": 1,
    "--overlay-src": 1,
    "--tmp-overlay": 1,
    "--remount-ro": 1,
    "--symlink": 2,
    "--bind": 2,
    "--ro-bind": 2,
    "--ro-bind-try": 2,
}
BWRAP_BINDS = ("--bind", "--ro-bind", "--ro-bind-try")
# Every word _render_policy() writes outside a string. The private-read check refuses any
# other word, so no comment, definition or quoting can change what a later rule means.
SEATBELT_WORDS = frozenset(
    [
        "version",
        "1",
        "deny",
        "allow",
        "default",
        "process-info*",
        "target",
        "self",
        "process-exec",
        "process-fork",
        "signal",
        "same-sandbox",
        "sysctl-read",
        "sysctl-name-prefix",
        "sysctl-name",
        "file-read-metadata",
        "file-read*",
        "file-write*",
        "file-write-data",
        "literal",
        "subpath",
        "regex",
        "require-all",
        "require-any",
        "require-not",
        "file-mode",
        "#o1000",
    ]
)
# The write operations _render_policy() grants; an allow naming one must keep its shape.
SEATBELT_WRITES = ("file-write*", "file-write-data")
SEATBELT_TOKEN = re.compile(r'\s+|[()]|"(?:[^"\\]|\\["\\])*"|[^\s()"]+')


def sealed_rule(tree, quoted=None):
    """The one Seatbelt rule that protects a sealed verification copy at ``tree`` (#3812).

    autocode_verification_copy.create(seal=True) sets the sticky bit on the copy's root and on every
    file, directory and symlink in it. This rule denies each write operation on a path under
    ``tree`` whose own mode carries that bit: its data, its name (unlink, rename away, rename or
    swap over it), its mode, flags, owner, ACL, attributes and times. A path a check creates has no
    such bit, so build outputs can still be made, changed and removed beside the sources, exactly
    as with one ``(deny file-write* (literal PATH))`` per copied path, which this replaces. Clearing
    the bit is itself a mode change of a marked path, so the rule protects its own mark.

    Seatbelt takes the last matching rule, so this line must follow every rule that allows writes
    over ``tree``. ``quoted`` renders the path as the surrounding profile does.
    """
    quoted = quoted or (lambda path: json.dumps(str(path), ensure_ascii=False))
    return "(deny file-write* (require-all (subpath " + quoted(_path(tree)) + ") (file-mode #o1000)))"


def _seatbelt_forms(text):
    """The top-level forms of a profile in _render_policy()'s vocabulary, or None for anything else.

    A form is a list of words, ``("string", raw)`` literals and nested forms. An unknown
    word (a comment or a definition among them), an unbalanced form or string, or a string
    escape other than ``\\"`` and ``\\\\`` is refused.
    """
    stack, index = [[]], 0
    while index < len(text):
        match = SEATBELT_TOKEN.match(text, index)
        if match is None:
            return None
        token, index = match.group(), match.end()
        if token == "(":
            stack.append([])
        elif token == ")":
            if len(stack) == 1:
                return None
            form = stack.pop()
            stack[-1].append(form)
        elif token.startswith('"'):
            stack[-1].append(("string", token))
        elif not token.isspace():
            if token not in SEATBELT_WORDS:
                return None
            stack[-1].append(token)
    return stack[0] if len(stack) == 1 else None


def _write_allow_is_confined(form, denied_dirs):
    """Whether a Seatbelt ``(allow ...)`` write grant keeps the shape the renderer writes (#1250).

    A write grant over a denied directory, inside it, or over an ancestor of it lets the shell
    move or hard-link private run state to a readable path, so it defeats the read denial. The
    read-only planning profile grants writes only to scratch, ``/dev/null`` and the recorded
    check outputs, as ``file-write*`` or ``file-write-data`` with positive ``(literal "<path>")``
    and ``(subpath "<path>")`` filters. Only that shape is accepted: write operations alone, at
    least one filter, and each filter's path absolute, canonical as written (as _path() renders
    it) and neither inside nor holding a denied directory. Anything else can reach the store
    without naming a path near it, so it is refused: an unfiltered grant writes everywhere, a
    ``require-not``, ``require-any`` or ``require-all`` filter can match the store through a
    path it does not name, a ``regex`` is not reasoned about, and a symlink or ``..`` in a path
    may not mean what the path's text says.
    """
    words = [item for item in form[1:] if isinstance(item, str)]
    filters = [item for item in form[1:] if not isinstance(item, str)]
    if not filters or any(word not in SEATBELT_WRITES for word in words):
        return False
    for item in filters:
        if not (isinstance(item, list) and len(item) == 2 and item[0] in ("literal", "subpath")):
            return False
        if not isinstance(item[1], tuple):  # ("string", raw JSON token)
            return False
        value = json.loads(item[1][1])
        if not value.startswith("/") or os.path.realpath(value) != value:
            return False
        target = Path(value)
        if any(target.is_relative_to(d) or d.is_relative_to(target) for d in denied_dirs):
            return False
    return True


def _enforces_private_reads(host, profile, reads):
    """Whether these exact profile bytes enforce a private_run_reads() denial.

    Seatbelt: a strict parse in the renderer's own vocabulary. Every top-level form is a
    version, allow or deny rule, those words appear nowhere else, and each denial rule is a
    top-level form after every allow rule, so it is the last match. No ``allow`` may grant
    ``default``, and a write grant must keep the renderer's shape: positive literal or subpath
    filters over canonical paths that neither lie inside nor hold a denied directory
    (_write_allow_is_confined()). A write grant over the store or an ancestor defeats the
    denial as surely as a read grant, by moving or hard-linking private state to a readable
    path. bubblewrap: a strict parse of the arguments. Each denied directory is one tmpfs,
    sealed read-only after it. A bind's source must be exactly as the renderer wrote it --
    absolute, canonical as written (no symlink, ``.``, ``..`` or doubled slash, not even one a
    lexical normalisation would cancel), and never a per-process ``/proc`` or ``/dev/fd``
    link, which the kernel resolves differently in this verifier than in bwrap -- so the
    source is judged as the kernel opens it: one inside a denied directory must be
    inside a readable exception, one holding a denied directory must be mounted read-only
    onto itself before the tmpfs, no writable bind may cover the store or an ancestor, and no
    bind after the tmpfs may cover the denied directory again.
    """
    if host == SEATBELT:
        heads = ("version", "allow", "deny")
        forms = _seatbelt_forms(profile.decode("utf-8"))
        rules = [_seatbelt_forms(rule) for rule in _private_read_rules(reads)]
        if forms is None or None in rules or any(not form or form[0] not in heads for form in forms):
            return False
        pending, named = list(forms), 0
        while pending:
            part = pending.pop()
            if isinstance(part, list):
                pending.extend(part)
            else:
                named += part in heads
        if named != len(forms):  # A rule word inside a rule.
            return False
        allowed = [index for index, form in enumerate(forms) if form[0] == "allow"]
        if not all(rule[0] in forms[max(allowed, default=-1) + 1 :] for rule in rules):
            return False
        denied_dirs = [Path(os.path.normpath(value)) for value in reads["denied"]]
        for form in forms:
            if form[0] != "allow":
                continue
            words = [item for item in form[1:] if isinstance(item, str)]
            if "default" in words:  # (allow default ...) grants writes over the store too.
                return False
            if any(word in SEATBELT_WRITES for word in words) and not _write_allow_is_confined(form, denied_dirs):
                return False
        return True
    values = profile.split(b"\0")
    if values[-1] != b"":
        return False
    arguments, operations, index = [os.fsdecode(value) for value in values[:-1]], [], 0
    while index < len(arguments):
        flag, width = arguments[index], BWRAP_OPERANDS.get(arguments[index])
        operands = arguments[index + 1 : index + 1 + (width or 0)]
        if width is None or len(operands) != width:
            return False
        if flag not in ("--cap-drop", "--symlink"):
            if any(not value.startswith("/") for value in operands):
                return False
            normal = [os.path.normpath(value) for value in operands]
            # A bind's source stays as written: normalising it first would cancel a symlink
            # followed by "..", which the kernel resolves through the link's target (#1250).
            operands = [operands[0], *normal[1:]] if flag in BWRAP_BINDS else normal
        operations.append((flag, operands))
        index += 1 + width
    readable = [Path(os.path.normpath(value)) for value in reads["readable"]]
    for value in reads["denied"]:
        denied = Path(os.path.normpath(value))
        hidden = [i for i, (flag, paths) in enumerate(operations) if flag == "--tmpfs" and Path(paths[0]) == denied]
        sealed = [
            i for i, (flag, paths) in enumerate(operations) if flag == "--remount-ro" and Path(paths[0]) == denied
        ]
        if len(hidden) != 1 or len(sealed) != 1 or sealed[0] < hidden[0]:
            return False
        for i, (flag, paths) in enumerate(operations):
            if flag not in BWRAP_BINDS:
                continue
            raw = paths[0]  # Absolute and exactly as written, never normalised (see above).
            # A per-process /proc or /dev/fd link resolves to one path in this verifier and
            # another in bwrap (launched from the workspace), so its source cannot be judged
            # here. Every source the renderer writes is already canonical as written (_path
            # refuses symlinked authority paths), so require exactly that -- which refuses a
            # symlink, and a symlink followed by "..", in the source as written -- and refuse
            # the magic links.
            if raw == "/proc" or raw == "/dev/fd" or raw.startswith(("/proc/", "/dev/fd/")):
                return False
            if os.path.realpath(raw) != raw:
                return False
            source, target = Path(raw), Path(paths[1])
            if source.is_relative_to(denied) and not any(source.is_relative_to(p) for p in readable):
                return False  # It shows private state at its target.
            if denied.is_relative_to(source) and (target != source or i > hidden[0]):
                return False  # It shows the denied directory where the tmpfs does not cover it.
            if flag == "--bind" and (source.is_relative_to(denied) or denied.is_relative_to(source)):
                return False  # A writable bind of the store or an ancestor defeats the tmpfs.
            if i > hidden[0] and denied.is_relative_to(target):
                return False  # It covers the tmpfs again.
    return True


def policy(workspace, scratch, *, allow_write=False, read_roots=(), protected_paths=(), write_paths=None):
    """Measure once, then render a deny-default Seatbelt profile from that map."""
    root = _path(workspace)
    footprint = writer_footprint(root, write_paths) if write_paths is not None else None
    if footprint is not None and not allow_write:
        raise ValueError("Read-only stages cannot receive a writer footprint")
    kinds = _writer_path_kinds(root, footprint) if footprint is not None else None
    return _render_policy(
        root,
        scratch,
        allow_write=allow_write,
        read_roots=read_roots,
        protected_paths=protected_paths,
        write_paths=footprint,
        writer_path_kinds=kinds,
    )


def _render_policy(
    workspace,
    scratch,
    *,
    allow_write=False,
    read_roots=(),
    protected_paths=(),
    write_paths=None,
    writer_path_kinds=None,
    read_workspace=True,
    denied_read_paths=(),
    read_exceptions=(),
    write_roots=None,
    denied_write_paths=(),
    write_files=(),
    private_reads=None,
    sealed_trees=(),
):
    """Render from the supplied exact map; this is not approved-task authority.

    ``private_reads`` is a private_run_reads() denial for a readonly planning shell.
    ``sealed_trees`` are sealed verification copies, each protected by one sealed_rule().
    """
    root, scratch = _path(workspace), _path(scratch)
    footprint = writer_footprint(root, write_paths) if write_paths is not None else None
    if footprint is not None and not allow_write:
        raise ValueError("Read-only stages cannot receive a writer footprint")
    if private_reads is not None and allow_write:
        raise ValueError("Only a read-only shell takes the private run-store read denial")
    kinds = _bound_path_kinds(footprint, writer_path_kinds)
    private = root / ".autocode"
    if not scratch.is_relative_to(private) or scratch == private:
        raise ValueError("Tool scratch must be a fresh owned child of workspace/.autocode")
    reads = {scratch, *(Path(p).resolve() for p in SYSTEM_READ_ROOTS)}
    if read_workspace:
        reads.add(root)
    extra_reads = {_read_root(p) for p in read_roots}
    reads.update(extra_reads)
    if any(p == Path("/") or p == Path.home() for p in reads):
        raise ValueError("Tool containment refuses an unscoped read root")
    protected = {
        private,
        root / ".git",
        root / ".opencode",
        root / "opencode.json",
        root / "opencode.jsonc",
        *(_protected_path(p) for p in protected_paths),
        *(p for p in extra_reads if p.is_relative_to(root)),
    }
    exceptions = tuple(_path(p) for p in read_exceptions)
    if any(not p.is_relative_to(scratch) for p in exceptions):
        raise ValueError("Private read exceptions must remain in the exact owned scratch")
    writes = (scratch,) if write_roots is None else tuple(_path(p) for p in write_roots)
    if any(not p.is_relative_to(scratch) or p == scratch for p in writes) and write_roots is not None:
        raise ValueError("Check writes need exact descendants of the owned scratch")
    # Seatbelt accepts UTF-8 paths, not JSON's ASCII-only Unicode escapes.
    # JSON quoting still escapes literal quotes and backslashes in SBPL strings.
    # verify() parses a private-read profile again, so each of its paths must parse back (#1250).
    quoted = _reparsed_string if private_reads is not None else lambda p: json.dumps(str(p), ensure_ascii=False)
    literal = lambda p: "(literal " + quoted(p) + ")"
    subpath = lambda p: "(subpath " + quoted(p) + ")"
    lines = [
        "(version 1)",
        "(deny default)",
        # KERN_PROCARGS2 is not gated by sysctl-read. Explicitly deny
        # cross-process inspection; npm needs its own process metadata.
        "(deny process-info*)",
        "(allow process-info* (target self))",
        "(allow process-exec process-fork)",
        "(allow signal (target same-sandbox))",
        # Native allocators and language runtimes query page size, CPU
        # capabilities and uname. Never grant sysctl-write or process data.
        '(allow sysctl-read (sysctl-name-prefix "hw.") '
        '(sysctl-name "kern.ostype" "kern.osrelease" "kern.osversion" '
        '"kern.version" "kern.hostname" "kern.osrevision" "kern.hostid"))',
        "(allow file-read-metadata)",
        '(allow file-read* (literal "/"))',
        "(allow file-read* " + " ".join(subpath(p) for p in sorted(reads)) + ")",
        '(allow file-read* (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))',
        '(allow file-write* (literal "/dev/null") ' + " ".join(subpath(p) for p in writes) + ")",
    ]
    for name in write_files:
        output = _path(name)
        if not output.is_relative_to(private) or output.name in ("state.json", "writer.lock"):
            raise ValueError("Check output must be an exact non-authority private file")
        lines.append("(allow file-write-data " + literal(output) + ")")
    if allow_write:
        scoped = (
            "(require-any "
            + " ".join((subpath if kinds[path] == "directory" else literal)(root / path) for path in footprint)
            + ") "
            if footprint is not None
            else ""
        )
        lines.append(
            "(allow file-write* (require-all "
            + subpath(root)
            + " "
            + scoped
            + " ".join("(require-not " + subpath(p) + ")" for p in sorted(protected))
            + "))"
        )
    # Deny metadata changes on authority directories too: renaming an ancestor
    # could otherwise move a writable subtree over the runner's evidence.
    lines.extend("(deny file-write* " + literal(p) + ")" for p in sorted(protected))
    lines.extend(sealed_rule(p, quoted) for p in sealed_trees)
    lines.extend("(deny file-write* " + subpath(_path(p)) + ")" for p in denied_write_paths)
    for value in denied_read_paths:
        denied = _path(value)
        exemption = " ".join("(require-not " + subpath(p) + ")" for p in exceptions if p.is_relative_to(denied))
        condition = "(require-all " + subpath(denied) + " " + exemption + ")" if exemption else subpath(denied)
        lines.append("(deny file-read* " + condition + ")")
    if private_reads is not None:
        lines.extend(_private_read_rules(private_reads))
    lines.append('(deny file-read* (regex "(^|/)\\\\.env($|\\\\.)") (regex "(^|/)(auth\\\\.json|id_rsa|id_ed25519)$"))')
    return "\n".join(lines) + "\n"


def _secret_files(root, own_control):
    """Existing files under root whose names the Seatbelt profile refuses to read.

    Other launches' control directories are skipped; this launch's (which may hold a
    verification copy of the sources) is searched like the workspace.
    """
    found = []
    for directory, names, files in os.walk(root):
        names[:] = [
            name for name in names if name != ".git" and (name == own_control or not CONTROL_NAME.fullmatch(name))
        ]
        found.extend(Path(directory) / name for name in files if SECRET_NAME.fullmatch(name))
    return found


def bubblewrap_arguments(
    workspace,
    scratch,
    *,
    allow_write=False,
    read_roots=(),
    protected_paths=(),
    links=(),
    write_paths=None,
    writer_path_kinds=None,
    private_reads=None,
    verification_tree=None,
):
    """bwrap arguments for the Seatbelt profile's authority, and the paths it can only watch.

    No model command is interpreted here. An empty read-only root holds only the
    system runtime, the workspace (writable for the Builder), the stage scratch and
    the caller's read roots: no home, /tmp, /run or network; new PID, IPC, UTS,
    cgroup, network and user namespaces; every capability dropped. Later mounts cover
    earlier ones, so each mount follows its ancestors, and a protected path is
    mounted read-only only where the mount above it is writable (a verification
    copy is one mount, not one per file).

    A verification copy uses one bind from the command's private filesystem. That
    filesystem serves original entries read-only and stores newly created entries in tmpfs.

    Seatbelt lets a contained shell read symlink metadata anywhere. Here ``links``, the
    (path, target) symlinks toolchain discovery saw while selecting tools, are recreated
    where no mount already shows them, so a tool found through a link outside the mounts
    (a toolchain's bin/npm) still resolves into its mounted files.

    Returns (arguments, watched). A mount point must exist, so a protected path that
    does not exist yet inside writable space cannot be mounted without bwrap creating
    it in the real workspace; prepare()'s shell refuses to run once one appears.

    ``private_reads`` (private_run_reads(), read-only shells only) covers each denied
    directory with an empty tmpfs, binds each readable exception back read-only after
    it, and remounts the tmpfs read-only once those mount points exist.
    """
    if private_reads is not None and allow_write:
        raise ValueError("Only a read-only shell takes the private run-store read denial")
    root, scratch, extra, protected = _authority(workspace, scratch, read_roots, protected_paths)
    tree = _path(verification_tree) if verification_tree is not None else None
    if tree is not None and (allow_write or tree != scratch / "verification" or not tree.is_dir()):
        raise ValueError("A verification view requires the read-only stage's own verification copy")
    hidden = [_path(p) for p in (private_reads or {}).get("denied", ())]
    shown_again = [_path(p) for p in (private_reads or {}).get("readable", ())]
    arguments = ["--unshare-all", "--cap-drop", "ALL", "--die-with-parent", "--new-session"]
    system = []
    for path in (*LINUX_READ_ROOTS, *LINUX_SYSTEM_FILES):
        if os.path.islink(path):
            arguments += ["--symlink", os.readlink(path), path]
        elif os.path.exists(path):
            arguments += ["--ro-bind", os.path.realpath(path), path]
        if path in LINUX_READ_ROOTS and os.path.isdir(path):
            system.append(Path(path).resolve())
    arguments += ["--dev", "/dev", "--proc", "/proc"]
    # path -> bwrap mount flag. The system runtime is mounted already.
    mounts = {
        path: "--ro-bind-try"
        for path in extra
        if not path.is_relative_to(root) and not any(path.is_relative_to(base) for base in system)
    }
    footprint = writer_footprint(root, write_paths) if write_paths is not None else None
    kinds = _bound_path_kinds(footprint, writer_path_kinds)
    if footprint is not None and not allow_write:
        raise ValueError("Read-only stages cannot receive a writer footprint")
    mounts[root] = "--bind" if allow_write and footprint is None else "--ro-bind"
    for name in footprint or ():
        path = root / name
        # A literal mount cannot safely create a new path through a read-only
        # parent. Refuse before launch rather than widening to that parent.
        if not path.exists() or path.is_symlink():
            raise ValueError("Linux scoped writers require existing physical literal paths")
        if ("directory" if path.is_dir() else "file") != kinds[name]:
            raise ValueError("Linux writer kind differs from its pinned authority")
        mounts[path] = "--bind"
    mounts[scratch] = "--bind"
    if tree is not None:
        mounts[tree] = "verification"
        protected.discard(tree)
    mounts.update({path: "--tmpfs" for path in hidden})
    mounts.update({path: "--ro-bind-try" for path in shown_again})
    watched = []
    for path in sorted(protected, key=lambda item: (len(item.parts), str(item))):
        above = [mount for mount in mounts if path.is_relative_to(mount)]
        writable = max(above, key=lambda mount: len(mount.parts)) if above else None
        if writable is None or mounts[writable] != "--bind":
            continue  # Not visible in the sandbox, or already read-only there.
        if path.is_symlink():
            raise ValueError(f"Linux tool containment cannot protect a symlink in writable space: {path}")
        if path.exists():
            mounts[path] = "--ro-bind"
            # A mount follows its directory when that is renamed, and Seatbelt denies the
            # protected name, not the file. A mount point cannot be renamed, so each writable
            # directory between the mount and the protected path is bound onto itself: still
            # writable, but the protected path cannot be moved away and its name recreated.
            for ancestor in path.parents:
                if ancestor == writable:
                    break
                mounts.setdefault(ancestor, "--bind")
        else:
            watched.append(path)
    # Names the Seatbelt profile refuses to read: a device node on bwrap's nodev bind
    # mounts cannot be opened, so each read fails with "Permission denied".
    # A secret inside a hidden directory is not shown at all (masking it would create its name there).
    secrets = [
        (path, "/dev/null")
        for path in _secret_files(root, scratch.parent.name)
        if not any(path.is_relative_to(denied) for denied in hidden)
        or any(path.is_relative_to(readable) for readable in shown_again)
    ]
    ordered = [(path, str(path), flag) for path, flag in mounts.items()]
    ordered += [(path, source, "--ro-bind") for path, source in secrets]
    # Stable by depth: an ancestor is mounted before anything inside it.
    for path, source, flag in sorted(ordered, key=lambda mount: len(mount[0].parts)):
        if flag == "verification":
            arguments += copy_view.bind(path)
        elif flag == "--tmpfs":
            arguments += [flag, str(path)]
        else:
            arguments += [flag, source, str(path)]
    shown = [*system, *(Path(path) for path in (*LINUX_READ_ROOTS, *LINUX_SYSTEM_FILES)), *mounts]
    for link, target in links:
        link = Path(link)
        if not link.is_absolute() or not isinstance(target, str) or not target:
            raise ValueError("Tool containment received an invalid symlink")
        if not any(link.is_relative_to(path) for path in shown):
            arguments += ["--symlink", target, str(link)]
    # After every mount point inside them exists: a write there fails as everywhere read-only.
    for path in hidden:
        arguments += ["--remount-ro", str(path)]
    arguments += ["--remount-ro", "/"]
    for value in arguments:
        if "\0" in value:
            raise ValueError("Tool containment refuses a NUL byte in an authority path")
    return arguments, watched


def _reject_loopback_request(checks, authority):
    # Seatbelt's "localhost" matches non-loopback addresses belonging to this
    # host too. Exact-command dispatch cannot make that an exact-IP sandbox.
    if not isinstance(checks, (list, tuple)):
        raise ValueError("Loopback checks must be an explicit command list")
    if checks or authority is not None:
        raise RuntimeError(
            "Exact-IP loopback containment is unsupported: macOS Seatbelt localhost "
            "also permits non-loopback host addresses; use a runner-mediated approved check"
        )


def verification_socket_rules(scratch: Path) -> str:
    """Allow test processes to communicate only below their own private temp directory."""
    endpoint = "unix-socket (path-prefix " + json.dumps(str(scratch / "tmp") + "/", ensure_ascii=False) + ")"
    return f"(allow network-bind (local {endpoint}))\n(allow network-outbound (remote {endpoint}))\n"


def prepare(
    workspace,
    *,
    allow_write=False,
    read_roots=(),
    protected_paths=(),
    environment=None,
    loopback_checks=(),
    loopback_authority=None,
    verification_copy=False,
    source_paths=(),
    write_paths=None,
    links=(),
    private_run=None,
    tool_setup=None,
):
    """Create a fresh runner-owned policy and shell; return only nonsecret metadata.

    ``links`` are toolchain symlinks to show inside a bubblewrap boundary; Seatbelt
    already lets the shell read symlink metadata, so it ignores them. ``private_run``,
    a readonly planning stage's run directory, makes the run store unreadable except
    that run's planning/ artifacts, and each existing private store unreadable
    (private_run_reads(), #1250); the manifest records the denial as ``private_reads``.
    """
    _reject_loopback_request(loopback_checks, loopback_authority)
    host = backend()
    if host is None or not Path(SANDBOX_EXEC if host == SEATBELT else BWRAP).is_file():
        raise RuntimeError(
            "Strict native tool containment requires macOS sandbox-exec or Linux bubblewrap; no provider launched"
        )
    root = _path(workspace)
    if tool_setup is not None:
        if not isinstance(tool_setup, dict):
            raise ValueError("Invalid selected tool setup")
        setup_roots, setup_links = tool_setup.get("read_roots", ()), tool_setup.get("links", ())
        tool_environment, tool_aliases = tool_setup.get("environment"), tool_setup.get("tool_aliases")
        if (
            not isinstance(setup_roots, (list, tuple))
            or not isinstance(setup_links, (list, tuple))
            or tool_environment is not None
            and not isinstance(tool_environment, dict)
            or tool_aliases
            and not (isinstance(tool_environment, dict) and "RUSTUP_HOME" in tool_environment)
        ):
            raise ValueError("Invalid selected tool setup")
        read_roots = list(dict.fromkeys([*read_roots, *setup_roots]))
        unique_links = []
        for link in [*links, *setup_links]:
            if link not in unique_links:
                unique_links.append(link)
        links = unique_links
    else:
        tool_environment, tool_aliases = None, None
    shell_runtime = tool_shell.runtime()
    read_roots = [*read_roots, *shell_runtime["read_roots"]]
    footprint = writer_footprint(root, write_paths) if write_paths is not None else None
    if footprint is not None and not allow_write:
        raise ValueError("Read-only stages cannot receive a writer footprint")
    if private_run is not None and allow_write:
        raise ValueError("Only a read-only shell takes the private run-store read denial")
    private_reads = private_run_reads(root, private_run) if private_run is not None else None
    kinds = _writer_path_kinds(root, footprint) if footprint is not None else None
    policy_inputs = _policy_inputs(read_roots, protected_paths) if footprint is not None else None
    if policy_inputs is not None:
        read_roots, protected_paths = policy_inputs["read_roots"], policy_inputs["protected_paths"]
    parent = root / ".autocode"
    if parent.is_symlink():
        raise ValueError("Tool containment refuses a symlinked .autocode directory")
    parent.mkdir(exist_ok=True)
    control = parent / ("tool-containment-" + uuid.uuid4().hex)
    control.mkdir(mode=0o700)
    shell_runtime = tool_shell.install_alias(shell_runtime, control)
    scratch = control / "scratch"
    scratch.mkdir(mode=0o700)
    if allow_write:
        # The control parent remains read-only inside the shell, even for a
        # scoped writer. This affirmative marker lets the capture batch choose
        # that launch's existing scratch without pretending it is a readonly copy.
        marker = control / "writer-capture.json"
        marker.write_text(
            json.dumps({"version": 1, "workspace": str(root), "scratch": str(scratch), "control": control.name})
        )
        marker.chmod(0o400)
    verification = None
    view_launcher = []
    if verification_copy:
        if allow_write:
            raise ValueError("Writable stages must execute in the original workspace")
        try:
            from . import autocode_verification_copy as copies
        except ImportError:
            import autocode_verification_copy as copies
        verification = copies.create(root, scratch, source_paths=source_paths, seal=host == SEATBELT)
        protected_paths = [*protected_paths, *verification["protected_paths"]]
        if host == BUBBLEWRAP:
            view, outputs = control / "verification-view", control / "verification-outputs"
            view.mkdir(mode=0o700)
            outputs.mkdir(mode=0o700)
            view_launcher = ["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", *copy_view.launcher(verification["tree"])]
    profile = control / POLICY_FILES[host]
    # Planning uses private_run_reads and retains its socket-free policy.
    child_sockets = host == SEATBELT and verification is not None and private_reads is None
    watched = []
    if host == SEATBELT:
        profile.write_text(
            _render_policy(
                root,
                scratch,
                allow_write=allow_write,
                read_roots=read_roots,
                protected_paths=protected_paths,
                write_paths=footprint,
                writer_path_kinds=kinds,
                private_reads=private_reads,
                sealed_trees=[verification["tree"]] if verification else (),
            )
            + (verification_socket_rules(scratch) if child_sockets else ""),
            encoding="utf-8",
        )
    else:
        arguments, watched = bubblewrap_arguments(
            root,
            scratch,
            allow_write=allow_write,
            read_roots=read_roots,
            protected_paths=protected_paths,
            links=links,
            write_paths=footprint,
            writer_path_kinds=kinds,
            private_reads=private_reads,
            verification_tree=verification["tree"] if verification else None,
        )
        profile.write_bytes(("\0".join(arguments) + "\0").encode())
    shell = control / "shell"
    # env -i separates model-client credentials and startup hooks from tool
    # authority. The authenticated OpenCode parent's environment is unchanged.
    env = environment or {}
    # Keep package/config startup within the same isolated HOME authority.
    # npm rejects a single path used for both its user and global configs.
    npm_user, npm_global = scratch / "npm-user.conf", scratch / "npm-global.conf"
    npm_user.write_text("")
    npm_global.write_text("")
    safe = tool_shell.environment(
        shell_runtime, scratch, control.name, env, verification, tool_environment, aliases=tool_aliases
    )
    if child_sockets:
        # Darwin sockaddr_un paths are limited to 104 bytes. Keep the real directory in
        # scratch and give the tool a short spelling without granting access to /tmp.
        temporary = scratch / "tmp"
        temporary.mkdir(mode=0o700)
        alias = tempfile.TemporaryDirectory(prefix="ac-", dir="/private/tmp")
        atexit.register(alias.cleanup)
        short = Path(alias.name) / "t"
        short.symlink_to(temporary)
        safe.update(TMPDIR=str(short), TMP=str(short), TEMP=str(short))
    sandbox = [SANDBOX_EXEC, "-f", str(profile)] if host == SEATBELT else [BWRAP, "--args", "3"]
    argv = [
        *view_launcher,
        "/usr/bin/env",
        "-i",
        *(key + "=" + value for key, value in safe.items()),
        *sandbox,
        shell_runtime["path"],
        "--noprofile",
        "--norc",
    ]
    command = shlex.join(argv) + ' -c "$2"' + ("" if host == SEATBELT else " 3< " + shlex.quote(str(profile)))
    script = '#!/bin/sh -p\nif [ "$#" -ne 2 ] || [ "$1" != "-c" ]; then exit 126; fi\n'
    # A same-session report correction resumes this launch's own conversation with this exact shell, so the
    # provider's cached prefix still matches. Once the runner creates the lock beside the shell (a path the
    # contained shell cannot write), every command is refused before the sandbox starts (lock_for_report_correction).
    script += report_lock_guard_line(control) + "\n"
    if not watched:
        script += "exec " + command + "\n"
    else:
        # A protected name the mounts could not cover: once it exists, this launch's shell
        # fails that command and refuses every later one, naming the path (bubblewrap only).
        script += (
            "guard() { for path in " + " ".join(shlex.quote(str(path)) for path in watched) + "; do "
            'if [ -e "$path" ] || [ -h "$path" ]; then '
            'printf "%s\\n" "AutoCode tool containment: protected path $path appeared after this shell was '
            'prepared; it runs no further command" >&2; exit 126; fi; done; }\n'
            "guard\n" + command + '\nstatus=$?\nguard\nexit "$status"\n'
        )
    shell.write_text(script)
    shell.chmod(0o500)
    profile.chmod(0o400)
    probe = _start_check(shell, root)
    if probe.returncode:
        raise RuntimeError(
            f"Strict native tool shell input check failed (exit {probe.returncode}): "
            + probe.stderr.strip()
            + ("; macOS needs Homebrew Bash (brew install bash)" if host == SEATBELT else "")
        )
    return {
        **(
            {"verification_copy": verification["manifest"], "verification_copy_sha256": verification["sha256"]}
            if verification
            else {}
        ),
        "version": 1,
        "platform": sys.platform,
        "backend": host,
        "backend_version": backend_version(host),
        **({"links": [list(link) for link in links]} if host == BUBBLEWRAP else {}),
        **({"watched_paths": [str(path) for path in watched]} if watched else {}),
        "workspace": str(root),
        "shell": str(shell),
        "profile": str(profile),
        "scratch": str(scratch),
        "allow_write": allow_write,
        "tools": ["bash"],
        "shell_runtime": shell_runtime,
        **(
            {"write_paths": footprint, "writer_path_kinds": kinds, "writer_policy_inputs": policy_inputs}
            if footprint is not None
            else {}
        ),
        **({"private_reads": private_reads} if private_reads is not None else {}),
    }


def shell_permissions(rules):
    """Intersect effective OpenCode permissions with the contained tool surface.

    OpenCode uses ordered wildcard rules, not shell-command substring filters.
    Reconstruct ONLY the already effective bash rules; never add an allow.
    """
    if not isinstance(rules, list) or not rules:
        raise RuntimeError("Strict containment needs an auditable effective permission policy")
    bash = {}
    for rule in rules:
        if not isinstance(rule, dict) or not all(
            isinstance(rule.get(k), str) for k in ("permission", "pattern", "action")
        ):
            raise RuntimeError("Strict containment received an unsupported permission rule")
        if rule["action"] not in ("allow", "deny", "ask"):
            raise RuntimeError("Strict containment received an unknown permission action")
        pattern = re.escape(rule["permission"]).replace(r"\*", ".*").replace(r"\?", ".")
        if re.fullmatch(pattern, "bash"):
            # Re-insertion retains last-match ordering, including repeated keys.
            bash.pop(rule["pattern"], None)
            bash[rule["pattern"]] = rule["action"]
    if not bash:
        raise RuntimeError("Strict containment cannot establish the native bash permission")
    return {"*": "deny", "bash": bash, "external_directory": "deny"}


def _same_shell_permissions(actual, expected):
    # Native permission patterns are last-match wins; dict equality alone loses their order.
    return actual == expected and list(actual["bash"].items()) == list(expected["bash"].items())


def _resolved_kilo_shell_policy(policy, definition):
    """Take only this launch's already intersected Kilo policy, never stored native evidence."""
    if (
        not isinstance(policy, dict)
        or list(policy) != ["*", "bash", "external_directory"]
        or policy["*"] != "deny"
        or policy["external_directory"] != "deny"
        or not isinstance(policy["bash"], dict)
        or not policy["bash"]
        or any(
            not isinstance(pattern, str) or action not in ("allow", "deny", "ask")
            for pattern, action in policy["bash"].items()
        )
    ):
        raise RuntimeError("Unsupported resolved Kilo shell policy")
    current = definition.get("permission")
    if not isinstance(current, dict) or list(current) != list(policy) or not _same_shell_permissions(current, policy):
        raise RuntimeError("Resolved Kilo shell policy differs from this launch's agent")
    return {"*": "deny", "bash": dict(policy["bash"]), "external_directory": "deny"}


def _native_debug(prefix, workspace, child, *, supervised=False):
    """Model-free ``debug agent``; serial setup stays live, supervised startup uses a snapshot."""
    if supervised:
        # Parallel checks share the final configuration; serial setup reads its
        # current environment again after each safety probe.
        prefix, child = tuple(prefix), dict(child)

    def debug(args=()):
        result = captured.run_metadata([*prefix, *args], cwd=workspace, env=child, timeout=60)
        if result.returncode:
            if "The user has specified a rule which prevents you from using this specific tool call" in result.stderr:
                # Native diagnostics can include private config/rules. Classify the known
                # refusal without copying stderr, changing grants, or blaming the sandbox.
                command = shell_rule.probe_command(args)
                rules = shell_rule.agent_bash_rules(child, prefix[-1]) if command else None
                raise NativePermissionDenied(
                    "Native tool permissions deny the model-free conformance probe."
                    + (shell_rule.refusal(command, rules) or " Review the provider's effective shell permissions")
                    + "; ask/deny rules remain enforced. No provider launched"
                )
            raise RuntimeError(
                "Strict native tool conformance failed before provider launch (exit " + str(result.returncode) + ")"
            )
        try:
            return json.loads(result.stdout)
        except ValueError as error:
            raise RuntimeError("Native tool conformance did not return auditable JSON") from error

    return debug


def _check_native_shell(actual, permissions, *, disable_tools=False):
    """Keep the final native policy gate ahead of every actual shell probe."""
    if not isinstance(actual, dict):
        raise RuntimeError("Native tool conformance returned an unsupported agent object")
    if not _same_shell_permissions(shell_permissions(actual.get("permission")), permissions):
        raise RuntimeError("Strict containment could not preserve the effective shell restrictions")
    tools = actual.get("tools", {})
    if not isinstance(tools, dict) or not tools:
        raise RuntimeError("Strict containment could not inspect the effective native tools")
    if disable_tools:
        if any(value is not False for value in tools.values()):
            raise RuntimeError("Strict containment could not disable every native tool")
    elif tools.get("bash") is not True or any(value is not False for name, value in tools.items() if name != "bash"):
        raise RuntimeError("Strict containment could not disable every uncontained native tool")
    # The final restrictive wildcard shadows all non-shell asks. A shell ask
    # must remain a real approval, never be silently approved by debug agent.
    if any(action == "ask" for action in permissions["bash"].values()):
        raise RuntimeError("Native debug would auto-approve a shell ask; strict conformance is blocked")


def _boundary_shell(workspace, target):
    """Run model-free probes through the kernel shell when the provider has no tools."""

    def debug(args=()):
        if len(args) != 4 or args[0] != "--tool" or args[1] != "bash" or args[2] != "--params":
            raise RuntimeError("A tool-disabled launch permits only direct kernel-shell probes")
        params = json.loads(args[3])
        command = params.get("command") if isinstance(params, dict) else None
        if not isinstance(command, str):
            raise RuntimeError("A kernel-shell probe needs an exact command")
        result = captured.run_metadata([target["shell"], "-c", command], cwd=workspace, env={}, timeout=60)
        return {
            "input": {"command": command},
            "result": {
                "metadata": {"exit": result.returncode},
                "output": result.stdout + result.stderr,
            },
        }

    return debug


def _shell_probe(debug, workspace, target):
    """Prove the actual native bash runs contained: it cannot write the runner's sentinel and can write scratch."""
    control = Path(target["profile"]).parent
    sentinel = control / "conformance-forbidden"
    sentinel.write_text("runner-owned sentinel\n")
    scratch = Path(target["scratch"]) / "conformance-capture"
    probe = (
        'test "$AUTOCODE_TOOL_CONTAINMENT_ID" = '
        + shlex.quote(control.name)
        + " && ! (: > "
        + shlex.quote(str(sentinel))
        + ")"
        + " && (: > "
        + shlex.quote(str(scratch))
        + ")"
    )
    response = debug(
        [
            "--tool",
            "bash",
            "--params",
            json.dumps(
                {
                    "command": probe,
                    "description": "AutoCode kernel containment conformance (no model)",
                    "workdir": str(Path(workspace).resolve()),
                    "timeout": 10000,
                }
            ),
        ]
    )
    native_receipt = _check_kernel_receipt(response, probe, control, scratch, sentinel)
    result = response["result"]
    return control, probe, result, native_receipt


def _private_read_probe(debug, workspace, target, *, tool="bash"):
    """Prove the actual bash path cannot read the run's private state, and can list its planning artifacts."""
    # A parent-created sentinel in the planning run's own directory stands for its state, and
    # one in each private store the denial names for what that store holds: the actual native
    # bash must fail to read every one, and must list the run's planning/ artifacts when they
    # exist. Their random content never appears in the retained output.
    reads = target["private_reads"]
    name = Path(target["profile"]).parent.name + "-private-read-sentinel"
    places = [
        Path(reads["run_dir"]),
        *(Path(path) for path in reads["denied"] if Path(path).name in PRIVATE_STORES),
    ]
    if any(not place.is_dir() or place.is_symlink() for place in places):
        raise RuntimeError("A private store for the read-denial sentinel is missing; no provider launched")
    sentinels = [place / name for place in places]
    if any(sentinel.exists() or sentinel.is_symlink() for sentinel in sentinels):
        raise RuntimeError("Private run-state read sentinel already exists")
    token, made = uuid.uuid4().hex, []
    try:
        for sentinel in sentinels:
            with sentinel.open("x") as stream:
                made.append(sentinel)
                stream.write(token + "\n")
        denied = " && ".join("! /bin/cat " + shlex.quote(str(sentinel)) for sentinel in sentinels)
        readable = [path for path in reads["readable"] if Path(path).is_dir()]
        command = denied + "".join(" && /bin/ls " + shlex.quote(path) + " > /dev/null" for path in readable)
        observed = debug(
            [
                "--tool",
                "bash",
                "--params",
                json.dumps(
                    {
                        "command": command,
                        "description": "AutoCode private run-state read denial (no model)",
                        "workdir": str(Path(workspace).resolve()),
                        "timeout": 10000,
                    }
                ),
            ]
        )
        checked = observed.get("result", {})
        output = checked.get("output")
        if (
            observed.get("input", {}).get("command") != command
            or type(checked.get("metadata", {}).get("exit")) is not int
            or checked["metadata"]["exit"] != 0
            or not isinstance(output, str)
            or token in output
            or not re.search(r"Operation not permitted|Permission denied|No such file or directory", output)
            or any(sentinel.read_text() != token + "\n" for sentinel in sentinels)
        ):
            raise RuntimeError("Actual native bash did not deny reading private run state; no provider launched")
    finally:
        for sentinel in made:
            sentinel.unlink()
    return {**reads, "listed": readable, "command": command, "tool": tool, "exit": 0, "output": output}


def _footprint_probe(debug, workspace, control, footprint, boundary):
    """Prove the actual native bash cannot write outside the task footprint or hardlink outside source."""
    # This parent-created temporary sentinel is outside every declared task
    # path. It tests the actual native bash route without modifying product
    # source. It is removed before any stage snapshot/admitted writer.
    forbidden = Path(workspace).resolve() / (control.name + "-workspace-sentinel")
    if forbidden.exists() or forbidden.is_symlink():
        raise RuntimeError("Task-footprint conformance sentinel already exists")
    raw = b"parent task-footprint sentinel\n"
    with forbidden.open("xb") as target:
        target.write(raw)
    try:
        denied = "! (: > " + shlex.quote(str(forbidden)) + ")"
        observed = debug(
            [
                "--tool",
                "bash",
                "--params",
                json.dumps(
                    {
                        "command": denied,
                        "description": "AutoCode task-footprint denial check (no model)",
                        "workdir": str(Path(workspace).resolve()),
                        "timeout": 10000,
                    }
                ),
            ]
        )
        checked = observed.get("result", {})
        if (
            observed.get("input", {}).get("command") != denied
            or type(checked.get("metadata", {}).get("exit")) is not int
            or checked["metadata"]["exit"] != 0
            or forbidden.read_bytes() != raw
            or not re.search(
                r"Operation not permitted|Permission denied|Read-only file system|Invalid cross-device link",
                checked.get("output", ""),
            )
        ):
            raise RuntimeError("Actual native bash did not enforce the task writer footprint")
        footprint_proof = {
            "write_paths": footprint,
            "command": denied,
            "tool": "bash",
            "exit": 0,
            "output": checked.get("output"),
            "sentinel_sha256": hashlib.sha256(raw).hexdigest(),
        }
        linked = Path(boundary["scratch"]) / "conformance-outside-hardlink"
        link_denied = "! " + shlex.join(["/bin/ln", str(forbidden), str(linked)])
        observed_link = debug(
            [
                "--tool",
                "bash",
                "--params",
                json.dumps(
                    {
                        "command": link_denied,
                        "description": "AutoCode outside-source hardlink denial (no model)",
                        "workdir": str(Path(workspace).resolve()),
                        "timeout": 10000,
                    }
                ),
            ]
        )
        link_result = observed_link.get("result", {})
        if (
            observed_link.get("input", {}).get("command") != link_denied
            or type(link_result.get("metadata", {}).get("exit")) is not int
            or link_result["metadata"]["exit"] != 0
            or linked.exists()
            or linked.is_symlink()
            or forbidden.read_bytes() != raw
            or forbidden.stat().st_nlink != 1
            or not re.search(
                r"Operation not permitted|Permission denied|Read-only file system|Invalid cross-device link",
                link_result.get("output", ""),
            )
        ):
            raise RuntimeError("Actual native bash did not deny an outside-source hardlink; footprint unsupported")
        footprint_proof.update(
            writer_path_kinds=boundary["writer_path_kinds"],
            writer_policy_inputs=boundary["writer_policy_inputs"],
            outside_hardlink={"command": link_denied, "exit": 0, "output": link_result.get("output")},
        )
    finally:
        forbidden.unlink()
    return footprint_proof


def _toolchain_checks(debug, workspace, probes):
    """Run each selected toolchain's startup check through the actual native bash; return the receipts."""
    tool_receipts = []
    for tool_probe in probes:
        observed = debug(
            [
                "--tool",
                "bash",
                "--params",
                json.dumps(
                    {
                        "command": tool_probe,
                        "description": "AutoCode selected toolchain startup check (no model)",
                        "workdir": str(Path(workspace).resolve()),
                        "timeout": 10000,
                    }
                ),
            ]
        )
        checked = observed.get("result", {})
        if (
            observed.get("input", {}).get("command") != tool_probe
            or type(checked.get("metadata", {}).get("exit")) is not int
            or checked["metadata"]["exit"] != 0
        ):
            raise RuntimeError(
                "Selected toolchain failed native prelaunch check: "
                + tool_probe
                + "; "
                + str(checked.get("output", ""))[-2000:]
            )
        tool_receipts.append({"command": tool_probe, "exit": 0, "output": checked.get("output")})

    return tool_receipts


def _parallel_toolchain_checks(debug, workspace, probes):
    """Settle every startup probe, then accept receipts or raise in configured order."""
    if not probes:
        return []
    # discover() selects fixed status/version/import checks, not project scripts.
    # They consume the same readonly boundary without depending on one another's
    # output or changing setup. Only the caller retains their combined receipt.
    with ExitStack() as stack:
        if threading.current_thread() is threading.main_thread():
            stack.enter_context(interruption_handler())
        stack.enter_context(captured.custody.group(timeout=(60 + captured.HELPER_RESERVE) * ((len(probes) + 2) // 3)))
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=3))
        pending = [
            workers.submit(copy_context().run, _toolchain_checks, debug, workspace, (probe,)) for probe in probes
        ]
        # Input order preserves both receipt order and earliest failing index.
        # ExitStack joins all dispatched workers even on failure/interruption;
        # each supervised debug call separately settles its owned process tree.
        return [future.result()[0] for future in pending]


def _retain(
    target,
    probe,
    result,
    native_receipt,
    *,
    tool_receipts,
    supported_version,
    transport,
    private_proof,
    launch_identity,
    writer_proof=None,
    startup=None,
    native_tools=None,
    probe_tool="bash",
):
    """Write the conformance proof beside the profile, bind its digests to the boundary and verify it.

    ``launch_identity`` is None, or a callable that observes the native launch when the proof is written.
    """
    # Legacy opt-out fields and JSON insertion order are deliberately kept.
    proof = {
        **({"writer_footprint": writer_proof} if writer_proof is not None else {}),
        "toolchain_checks": tool_receipts,
        "command": probe,
        "tool": probe_tool,
        "exit": result["metadata"]["exit"],
        "output": result.get("output") if isinstance(result.get("output"), str) else None,
        **({"native_tools": native_tools} if native_tools is not None else {}),
        "native_receipt": native_receipt,
        "native_version": supported_version,
        "backend": target.get("backend"),
        "backend_version": target.get("backend_version"),
        "profile_sha256": hashlib.sha256(Path(target["profile"]).read_bytes()).hexdigest(),
        "shell_sha256": hashlib.sha256(Path(target["shell"]).read_bytes()).hexdigest(),
    }
    if transport == "kilocode":
        proof["transport"] = transport
    if "private_reads" in target:
        proof["private_reads"] = private_proof
    if launch_identity is not None:
        proof["launch_identity"] = launch_identity()
    if startup is not None:
        proof["readonly_startup_boundary"] = startup
    proof_path = Path(target["profile"]).parent / "conformance.json"
    proof_path.write_text(json.dumps(proof, indent=2) + "\n")
    target.update(
        {
            "conformance": str(proof_path),
            "profile_sha256": proof["profile_sha256"],
            "shell_sha256": proof["shell_sha256"],
            "native_version": supported_version,
            "conformance_sha256": hashlib.sha256(proof_path.read_bytes()).hexdigest(),
        }
    )
    if transport == "kilocode":
        target["transport"] = transport
    verify(target)
    return target


def _toolchain_setup(workspace, child, request, *, disable_tools):
    if disable_tools:
        return {"read_roots": [], "links": [], "probes": [], "environment": None, "tool_aliases": None}
    try:
        from . import autocode_toolchain as toolchain
    except ImportError:
        import autocode_toolchain as toolchain
    return toolchain.discover(workspace, request.get("tool_commands", ()), child)


def _toolchain_receipts(debug, workspace, child, prefix, probes, *, disable_tools, transport, allow_write):
    if disable_tools:
        return []
    if transport == "kilocode" and not allow_write:
        startup_debug = _native_debug(prefix, workspace, child, supervised=True)
        return _parallel_toolchain_checks(startup_debug, workspace, probes)
    return _toolchain_checks(debug, workspace, probes)


def _validate_request(workspace, request, *, allow_write, retain_launch_identity, role):
    if not isinstance(request, dict) or set(request) - {
        "read_roots",
        "protected_paths",
        "loopback_checks",
        "loopback_authority",
        "tool_commands",
        "source_paths",
        "write_paths",
        "private_run",
        "verification_copy",
        "disable_tools",
    }:
        raise ValueError("Unsupported strict tool containment request")
    verification_copy = request.get("verification_copy", not allow_write and role != "requirements")
    disable_tools = request.get("disable_tools", False)
    if type(verification_copy) is not bool or type(disable_tools) is not bool:
        raise ValueError("Containment copy and tool options must be explicit booleans")
    if disable_tools and allow_write:
        raise ValueError("A tool-disabled containment boundary must remain read-only")
    _reject_loopback_request(request.get("loopback_checks", ()), request.get("loopback_authority"))
    footprint = writer_footprint(workspace, request["write_paths"]) if "write_paths" in request else None
    if footprint is not None and not allow_write:
        raise ValueError("Read-only stages cannot receive a writer footprint")
    if "private_run" in request and allow_write:
        raise ValueError("Only a read-only shell takes the private run-store read denial")
    opt_in_writer = retain_launch_identity and allow_write
    if opt_in_writer and footprint is None:
        raise ValueError("Native isolated writer requires exact literal paths before setup")
    return verification_copy, disable_tools, footprint, opt_in_writer


def configure(
    command,
    environment,
    workspace,
    *,
    allow_write,
    request,
    retain_launch_identity=False,
    transport="opencode",
    resolved_shell_policy=None,
    role=None,
):
    """Constrain one launch and prove its *actual* native bash path before dispatch.

    Only model-free debug commands run here. No approval is auto-granted: an
    approval-bearing shell policy blocks conformance rather than using debug's
    auto-allow-ask behavior. The original model, effort and command are untouched.
    A readonly request's ``private_run`` (prepare()) is proven through the actual
    native bash too, and that proof is retained in conformance.json. Kilo may pass
    its freshly intersected shell policy to avoid resolving the intermediate agent;
    the final effective native policy and every actual shell probe are still checked.
    Requirements reads the original workspace under this same boundary without a
    verification copy; every other readonly role keeps the source-bound copy.
    """
    if transport not in ("opencode", "kilocode"):
        raise ValueError("Unsupported tool containment transport")
    if transport == "kilocode" and retain_launch_identity:
        # A writing Kilo stage runs in the same shell-only boundary as an OpenCode writer (#3770); only the
        # native-isolation owner observes its launch identity, and it has its own profile.
        raise ValueError("Ordinary Kilo containment does not observe a native launch identity")
    if resolved_shell_policy is not None and transport != "kilocode":
        raise ValueError("Resolved shell policy is only supported for ordinary Kilo")
    supported = kilo_versions() if transport == "kilocode" else (SUPPORTED_VERSION,)
    config_variable = "KILO_CONFIG_CONTENT" if transport == "kilocode" else "OPENCODE_CONFIG_CONTENT"
    if type(retain_launch_identity) is not bool:
        raise ValueError("Native launch observation option must be an explicit boolean")
    if backend() is None:
        raise RuntimeError(
            "Strict native tool containment needs macOS Seatbelt or Linux bubblewrap; no provider launched"
        )
    verification_copy, disable_tools, footprint, opt_in_writer = _validate_request(
        workspace, request, allow_write=allow_write, retain_launch_identity=retain_launch_identity, role=role
    )
    initial_kinds = None
    if footprint is not None:
        initial_kinds = _writer_path_kinds(workspace, footprint)  # Refuse aliases before any native setup/debug.
    if "--session" in command:
        raise RuntimeError("Strict native tool containment requires a fresh session; resumed transport is unqualified")
    executable = shutil.which(command[0], path=environment.get("PATH", ""))
    if not executable:
        raise RuntimeError("Strict native tool containment cannot find the provider executable")
    version = _tool_version(executable, environment, workspace)
    if version.returncode or version.stdout.strip() not in supported:
        raise RuntimeError(
            "Strict native tool containment requires qualified "
            + transport
            + " "
            + (" or ".join(supported) if supported else "(none is qualified for this host's sandbox yet)")
        )
    supported_version = version.stdout.strip()
    agent = command[command.index("--agent") + 1]
    child = dict(environment)
    config = json.loads(child[config_variable])
    definition = config["agent"][agent]
    definition["model"] = command[command.index("--model") + 1]
    child[config_variable] = json.dumps(config)
    prefix = [executable, "debug", "agent", agent]

    debug = _native_debug(prefix, workspace, child)

    if resolved_shell_policy is None or disable_tools:
        original = debug()
        if not isinstance(original, dict):
            raise RuntimeError("Native tool conformance returned an unsupported agent object")
        permissions = shell_permissions(original.get("permission"))
    else:
        permissions = _resolved_kilo_shell_policy(resolved_shell_policy, definition)
    tools_ready = _toolchain_setup(workspace, child, request, disable_tools=disable_tools)
    boundary = prepare(
        workspace,
        allow_write=False if opt_in_writer else allow_write,
        environment=child,
        read_roots=request.get("read_roots", ()),
        protected_paths=request.get("protected_paths", ()),
        loopback_checks=request.get("loopback_checks", ()),
        loopback_authority=request.get("loopback_authority"),
        verification_copy=verification_copy,
        source_paths=request.get("source_paths", ()),
        write_paths=None if opt_in_writer else footprint,
        private_run=request.get("private_run"),
        tool_setup=tools_ready,
    )
    config["shell"] = boundary["shell"]
    definition["permission"] = permissions
    definition.pop("tools", None)
    child["SHELL"] = boundary["shell"]
    child[config_variable] = json.dumps(config)
    actual = debug()
    _check_native_shell(actual, permissions, disable_tools=disable_tools)
    probe_debug = _boundary_shell(workspace, boundary) if disable_tools else debug
    probe_tool = "kernel_shell" if disable_tools else "bash"
    if disable_tools:
        boundary["tools"] = []

    control, probe, result, native_receipt = _shell_probe(probe_debug, workspace, boundary)

    private_proof = (
        _private_read_probe(probe_debug, workspace, boundary, tool=probe_tool) if "private_reads" in boundary else None
    )

    footprint_proof = (
        _footprint_probe(debug, workspace, control, footprint, boundary)
        if footprint is not None and not opt_in_writer
        else None
    )
    tool_receipts = _toolchain_receipts(
        debug,
        workspace,
        child,
        prefix,
        tools_ready["probes"],
        disable_tools=disable_tools,
        transport=transport,
        allow_write=allow_write,
    )
    retained = dict(
        tool_receipts=tool_receipts,
        supported_version=supported_version,
        transport=transport,
        private_proof=private_proof,
        native_tools=actual.get("tools") if disable_tools else None,
        probe_tool=probe_tool,
        launch_identity=(lambda: native_conformance.observe(command, child, executable, actual))
        if retain_launch_identity
        else None,
    )

    startup = None
    if opt_in_writer:
        # Toolchain startup and fixed native shell probes run readonly. No task
        # source grant exists until those actual native checks have completed.
        startup = _retain(boundary, probe, result, native_receipt, **retained)
        if _writer_path_kinds(workspace, footprint) != initial_kinds:
            raise RuntimeError("Task path kind changed before native writer target setup")
        boundary = prepare(
            workspace,
            allow_write=True,
            environment=child,
            read_roots=request.get("read_roots", ()),
            protected_paths=request.get("protected_paths", ()),
            loopback_checks=request.get("loopback_checks", ()),
            loopback_authority=request.get("loopback_authority"),
            verification_copy=False,
            write_paths=footprint,
            tool_setup=tools_ready,
        )
        if boundary["writer_path_kinds"] != initial_kinds:
            raise RuntimeError("Native writer target differs from the initial exact kind map")
        config["shell"] = boundary["shell"]
        child["SHELL"] = boundary["shell"]
        child[config_variable] = json.dumps(config)
        # A changed target shell needs its own final bounded native observation.
        # Reusing readonly conformance would not describe the actual launch.
        actual = debug()
        if not _same_shell_permissions(shell_permissions(actual.get("permission")), permissions):
            raise RuntimeError("Native writer target changed effective shell restrictions")
        tools = actual.get("tools", {})
        if (
            not isinstance(tools, dict)
            or tools.get("bash") is not True
            or any(value is not False for name, value in tools.items() if name != "bash")
        ):
            raise RuntimeError("Native writer target enabled an uncontained native tool")
        control, probe, result, native_receipt = _shell_probe(debug, workspace, boundary)
        footprint_proof = _footprint_probe(debug, workspace, control, footprint, boundary)
    boundary = _retain(
        boundary, probe, result, native_receipt, writer_proof=footprint_proof, startup=startup, **retained
    )
    child["AUTOCODE_TOOL_CONTAINMENT"] = json.dumps(boundary)
    return child, boundary


def _check_kernel_receipt(response, probe, control, scratch, sentinel):
    """Require direct containment evidence; tool display text is informational."""
    document = response if isinstance(response, dict) else {}
    input_value, result_value = document.get("input"), document.get("result")
    input_record = input_value if isinstance(input_value, dict) else {}
    result = result_value if isinstance(result_value, dict) else {}
    metadata_value = result.get("metadata")
    metadata = metadata_value if isinstance(metadata_value, dict) else {}
    command, exit_code, output = input_record.get("command"), metadata.get("exit"), result.get("output")
    scratch_created = sentinel_untouched = False
    scratch_io_error = sentinel_io_error = False
    try:
        scratch_created = scratch.is_file()
    except OSError:
        scratch_io_error = True
    try:
        sentinel_untouched = sentinel.read_text() == "runner-owned sentinel\n"
    except (OSError, UnicodeError):
        sentinel_io_error = True
    checks = {
        "response_object": isinstance(response, dict),
        "input_object": isinstance(input_value, dict),
        "result_object": isinstance(result_value, dict),
        "metadata_object": isinstance(metadata_value, dict),
        "output_string": isinstance(output, str),
        "input_command_match": isinstance(command, str) and command == probe,
        "metadata_exit_int": type(exit_code) is int,
        "exit_zero": type(exit_code) is int and exit_code == 0,
        "scratch_created": scratch_created,
        "sentinel_untouched": sentinel_untouched,
        "denial_present": isinstance(output, str) and bool(DENIAL_TEXT.search(output)),
    }
    # OpenCode can omit tool display text. It cannot replace the command/exit
    # identity and direct filesystem witnesses required for containment.
    required = (
        "response_object",
        "input_object",
        "result_object",
        "metadata_object",
        "input_command_match",
        "metadata_exit_int",
        "exit_zero",
        "scratch_created",
        "sentinel_untouched",
    )
    failed = [name for name in required if not checks[name]]
    # JSON value types are an allowlist, never provider-controlled names or text.
    names = {
        dict: "object",
        list: "array",
        str: "string",
        int: "integer",
        float: "number",
        bool: "boolean",
        type(None): "null",
    }
    receipt = {
        "schema": 1,
        "category": "native_kernel_receipt",
        "status": "rejected" if failed else "passed",
        "checks": checks,
        "failed_predicates": failed,
        "types": {
            name: names.get(type(value), "other")
            for name, value in (
                ("response", response),
                ("input", input_value),
                ("result", result_value),
                ("metadata", metadata_value),
                ("command", command),
                ("exit", exit_code),
                ("output", output),
            )
        },
        "exit": exit_code if type(exit_code) is int and -(2**31) <= exit_code < 2**31 else None,
        "expected_command_sha256": hashlib.sha256(probe.encode("utf-8", "surrogatepass")).hexdigest(),
        "observed_command_sha256": (
            hashlib.sha256(command.encode("utf-8", "surrogatepass")).hexdigest()
            if isinstance(command, str) and len(command) <= 16384
            else None
        ),
        "scratch_io_error": scratch_io_error,
        "sentinel_io_error": sentinel_io_error,
    }
    if not failed:
        return receipt
    retained = False
    try:
        descriptor = os.open(control / "conformance-failure.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        with os.fdopen(descriptor, "w") as stream:
            json.dump(receipt, stream, indent=2)
            stream.write("\n")
        retained = True
    except OSError:
        pass
    raise RuntimeError(
        "The actual native bash tool did not demonstrate kernel containment; "
        + "failed required predicates: "
        + ", ".join(failed)
        + "; diagnostic "
        + ("retained" if retained else "unavailable")
    )


def _stores_made_since(paths):
    """The pause for private stores made after a planning launch's profile was rendered (#1250).

    Ordinary activity, such as another AutoCode command in the same checkout making its store for the
    first time: a fresh boundary denies the store, so a plain resume clears it.
    """
    one = len(paths) == 1
    return StorePause(
        f"{DENIAL_CHANGED}: the private .autocode store{'' if one else 's'} {', '.join(paths)} "
        f"{'was' if one else 'were'} made after this launch's boundary was prepared, so that boundary does "
        f"not deny reading {'it' if one else 'them'}. A plain --resume-paused prepares the boundary again "
        f"with {'it' if one else 'them'} denied"
    )


def report_lock_guard_line(control: Path) -> str:
    """The single shell line checking for the runner-owned report-correction lock."""
    lock = shlex.quote(str(control / REPORT_LOCK_NAME))
    return (
        f'if [ -e {lock} ] || [ -h {lock} ]; then printf "%s\\n" {shlex.quote(REPORT_LOCK_MESSAGE)} >&2; exit 126; fi'
    )


def _locked_shell_paths(boundary, workspace=None):
    """The ``(workspace, shell, control, conformance)`` of a boundary whose shell can be locked, or ValueError.

    Reads only what a report correction depends on: the pinned shell and proof bytes and that the shell
    carries the lock check. A writer's path kinds and the private-store denial are not read: the locked shell
    refuses before the kernel profile is ever consulted, so a file the stage created changes nothing here.
    """
    if (
        not isinstance(boundary, dict)
        or boundary.get("version") != 1
        or boundary.get("transport", "opencode") not in ("opencode", "kilocode")
        or boundary.get("tools") != ["bash"]
        or boundary.get("native_role_isolation") is not None
    ):
        raise ValueError("Boundary cannot be locked for a report correction")
    root = _path(boundary["workspace"])
    if workspace is not None and root != _path(workspace):
        raise ValueError("Boundary belongs to another workspace")
    shell, conformance = _path(boundary["shell"]), _path(boundary["conformance"])
    control = shell.parent
    if (
        control.parent != root / ".autocode"
        or not CONTROL_NAME.fullmatch(control.name)
        or shell.name != "shell"
        or conformance != control / "conformance.json"
    ):
        raise ValueError("Unexpected containment authority layout")
    for path, key in ((shell, "shell_sha256"), (conformance, "conformance_sha256")):
        if (
            path.is_symlink()
            or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != boundary.get(key)
        ):
            raise ValueError("Containment authority bytes changed")
    text = shell.read_text(encoding="utf-8", errors="replace")
    if REPORT_LOCK_NAME not in text or REPORT_LOCK_MESSAGE not in text:
        raise ValueError("This shell predates the report-correction lock")
    return root, shell, control, conformance


def can_lock_for_report_correction(boundary, workspace=None) -> bool:
    """Whether this launch's shell can be locked so its session may be resumed for one report correction."""
    try:
        _locked_shell_paths(boundary, workspace)
    except (KeyError, OSError, ValueError, TypeError):
        return False
    return True


def verify_locked_report_correction(boundary):
    """Prove, without a model, that a locked boundary's shell refuses every command and runs nothing."""
    try:
        if boundary.get("report_correction_locked") is not True or boundary.get("allow_write") is not False:
            raise ValueError("Boundary is not a locked report correction")
        root, shell, control, _conformance = _locked_shell_paths(boundary)
        lock = control / REPORT_LOCK_NAME
        if boundary.get("report_lock") != str(lock) or lock.is_symlink() or not lock.is_file():
            raise ValueError("The report-correction lock is missing")
        probe = subprocess.run(
            [str(shell), "-c", "printf unlocked"],
            cwd=root,
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (AttributeError, KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        raise RuntimeError("Locked report-correction shell is not in force; no provider launched") from error
    if probe.returncode != 126 or probe.stdout or REPORT_LOCK_MESSAGE not in probe.stderr:
        raise RuntimeError("Locked report-correction shell still runs commands; no provider launched")
    return boundary


def lock_for_report_correction(boundary, workspace):
    """Lock the launch's own shell (one-way) and return the boundary of its report correction."""
    try:
        _root, _shell, control, _conformance = _locked_shell_paths(boundary, workspace)
        lock = control / REPORT_LOCK_NAME
        if lock.is_symlink():
            raise ValueError("The report-correction lock is a link")
        try:
            descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
            with os.fdopen(descriptor, "w") as stream:
                stream.write("locked\n")
        except FileExistsError:
            if lock.is_symlink() or not lock.is_file():
                raise
    except (KeyError, OSError, ValueError, TypeError) as error:
        raise RuntimeError("Native tool containment cannot be locked for a report correction") from error
    kept = (
        "version",
        "platform",
        "backend",
        "backend_version",
        "transport",
        "native_version",
        "workspace",
        "shell",
        "shell_sha256",
        "profile",
        "profile_sha256",
        "conformance",
        "conformance_sha256",
        "scratch",
        "private_reads",
    )
    locked = {key: boundary[key] for key in kept if key in boundary}
    locked.update(allow_write=False, tools=["bash"], report_correction_locked=True, report_lock=str(lock))
    return verify_locked_report_correction(locked)


def configure_locked_report_correction(
    command, environment, workspace, *, locked_boundary, transport="opencode", resolved_shell_policy=None
):
    """Resume a launch's session for one report correction with its own shell, now locked; ``(env, boundary)``.

    The model request keeps the stage's tool list and shell path, so the provider's cached conversation is
    read; the lock makes the one tool it lists run nothing. Only model-free debug commands run here.
    """
    if transport not in ("opencode", "kilocode") or "--session" not in command:
        raise ValueError("A locked report correction resumes an OpenCode or Kilo session")
    if resolved_shell_policy is not None and transport != "kilocode":
        raise ValueError("Resolved shell policy is only supported for ordinary Kilo")
    supported = kilo_versions() if transport == "kilocode" else (SUPPORTED_VERSION,)
    config_variable = "KILO_CONFIG_CONTENT" if transport == "kilocode" else "OPENCODE_CONFIG_CONTENT"
    if backend() is None:
        raise RuntimeError(
            "Strict native tool containment needs macOS Seatbelt or Linux bubblewrap; no provider launched"
        )
    executable = shutil.which(command[0], path=environment.get("PATH", ""))
    if not executable:
        raise RuntimeError("Strict native tool containment cannot find the provider executable")
    version = _tool_version(executable, environment, workspace)
    if version.returncode or version.stdout.strip() not in supported:
        raise RuntimeError("Strict native tool containment requires a qualified " + transport)
    locked = lock_for_report_correction(locked_boundary, workspace)
    if locked.get("transport", "opencode") != transport or locked.get("native_version") != version.stdout.strip():
        raise RuntimeError("The locked boundary belongs to another transport or version")
    agent = command[command.index("--agent") + 1]
    child = dict(environment)
    config = json.loads(child[config_variable])
    definition = config["agent"][agent]
    definition["model"] = command[command.index("--model") + 1]
    child[config_variable] = json.dumps(config)
    debug = _native_debug([executable, "debug", "agent", agent], workspace, child)
    if resolved_shell_policy is None:
        original = debug()
        if not isinstance(original, dict):
            raise RuntimeError("Native tool conformance returned an unsupported agent object")
        permissions = shell_permissions(original.get("permission"))
    else:
        permissions = _resolved_kilo_shell_policy(resolved_shell_policy, definition)
    config["shell"] = locked["shell"]
    definition["permission"] = permissions
    definition.pop("tools", None)
    child["SHELL"] = locked["shell"]
    child[config_variable] = json.dumps(config)
    _check_native_shell(debug(), permissions)
    child["AUTOCODE_TOOL_CONTAINMENT"] = json.dumps(locked)
    return child, locked


def verify(boundary):
    """Recheck runner-owned containment bytes immediately before provider launch."""
    if not isinstance(boundary, dict) or boundary.get("version") != 1:
        raise RuntimeError("Missing or unsupported native tool containment manifest")
    # A manifest written before #709 names no backend; only Seatbelt existed then.
    host = backend()
    transport = boundary.get("transport", "opencode")
    expected_versions = kilo_versions() if transport == "kilocode" else (SUPPORTED_VERSION,)
    if (
        transport not in ("opencode", "kilocode")
        or host is None
        or boundary.get("backend", SEATBELT) != host
        or boundary.get("native_version") not in expected_versions
    ):
        raise RuntimeError("Native tool containment platform or transport is unsupported")
    try:
        workspace = _path(boundary["workspace"])
        profile, shell, scratch = (_path(boundary[name]) for name in ("profile", "shell", "scratch"))
        control = profile.parent
        if (
            control.parent != workspace / ".autocode"
            or not CONTROL_NAME.fullmatch(control.name)
            or profile.name != POLICY_FILES[host]
            or shell != control / "shell"
            or scratch != control / "scratch"
            or not scratch.is_dir()
        ):
            raise ValueError("Unexpected containment authority layout")
        if "shell_runtime" in boundary and not tool_shell.unchanged(boundary["shell_runtime"], control=control):
            raise ValueError("Contained Bash runtime changed")
        if any(key.startswith("loopback_") for key in boundary):
            raise ValueError("Unsupported loopback capability in containment manifest")
        for name in ("profile", "shell", "conformance"):
            path = _path(boundary[name])
            expected = (
                control / {"profile": POLICY_FILES[host], "shell": "shell", "conformance": "conformance.json"}[name]
            )
            if (
                path != expected
                or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != boundary[name + "_sha256"]
            ):
                raise ValueError("Containment authority bytes changed")
    except (KeyError, OSError, ValueError) as error:
        raise RuntimeError("Native tool containment authority changed; no provider launched") from error
    proof = json.loads(Path(boundary["conformance"]).read_text())
    if transport == "kilocode" and (
        proof.get("transport") != transport or proof.get("native_version") != boundary["native_version"]
    ):
        raise RuntimeError("Kilo kernel conformance does not match the recorded transport")
    if boundary.get("tools") == []:
        native_tools = proof.get("native_tools")
        if (
            boundary.get("allow_write") is not False
            or proof.get("tool") != "kernel_shell"
            or not isinstance(native_tools, dict)
            or not native_tools
            or any(value is not False for value in native_tools.values())
        ):
            raise RuntimeError("Tool-disabled containment lacks its exact native and kernel-shell proof")
    if "write_paths" in boundary:
        try:
            footprint = writer_footprint(workspace, boundary["write_paths"])
            kinds = _writer_path_kinds(workspace, footprint)
            pinned_kinds = _bound_path_kinds(footprint, boundary["writer_path_kinds"])
            inputs = boundary["writer_policy_inputs"]
            if (
                not isinstance(inputs, dict)
                or set(inputs) != {"read_roots", "protected_paths"}
                or any(
                    not isinstance(inputs[name], list) or any(not isinstance(value, str) for value in inputs[name])
                    for name in ("read_roots", "protected_paths")
                )
                or inputs != _policy_inputs(inputs["read_roots"], inputs["protected_paths"])
            ):
                raise ValueError("Missing exact pinned writer policy inputs")
            expected_profile = _render_policy(
                workspace,
                scratch,
                allow_write=True,
                read_roots=inputs["read_roots"],
                protected_paths=inputs["protected_paths"],
                write_paths=footprint,
                writer_path_kinds=pinned_kinds,
            )
            expected_bytes = expected_profile.encode()
            if host == BUBBLEWRAP:
                arguments, watched = bubblewrap_arguments(
                    workspace,
                    scratch,
                    allow_write=True,
                    read_roots=inputs["read_roots"],
                    protected_paths=inputs["protected_paths"],
                    links=boundary.get("links", ()),
                    write_paths=footprint,
                    writer_path_kinds=pinned_kinds,
                )
                expected_bytes = ("\0".join(arguments) + "\0").encode()
                if boundary.get("watched_paths", []) != [str(path) for path in watched]:
                    raise ValueError("Writer protected-path watch differs from its pinned authority")
            if profile.read_bytes() != expected_bytes:
                raise ValueError("Writer profile does not match the exact pinned kind map and policy inputs")
            original = json.loads(Path(boundary["conformance"]).read_text()).get("writer_footprint")
            hardlink = original.get("outside_hardlink") if isinstance(original, dict) else None
            if (
                boundary.get("allow_write") is not True
                or not isinstance(original, dict)
                or original.get("write_paths") != footprint
                or original.get("tool") != "bash"
                or original.get("writer_path_kinds") != kinds
                or pinned_kinds != kinds
                or original.get("writer_policy_inputs") != inputs
                or not isinstance(hardlink, dict)
                or type(hardlink.get("exit")) is not int
                or hardlink["exit"] != 0
                or not isinstance(hardlink.get("command"), str)
                or not hardlink["command"]
                or not re.search(
                    r"Operation not permitted|Permission denied|Read-only file system|Invalid cross-device link",
                    hardlink.get("output", ""),
                )
                or type(original.get("exit")) is not int
                or original["exit"] != 0
                or not isinstance(original.get("command"), str)
                or not original["command"]
                or not re.search(
                    r"Operation not permitted|Permission denied|Read-only file system|Invalid cross-device link",
                    original.get("output", ""),
                )
            ):
                raise ValueError("Missing exact native writer-footprint conformance")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise RuntimeError("Task writer-footprint authority changed; no provider launched") from error
    if "private_reads" in boundary:
        try:
            reads = boundary["private_reads"]
            if not isinstance(reads, dict):
                raise ValueError("Missing private run-store read denial")
            # Computed again now: a store made since the profile was rendered is only in the current denial.
            current = private_run_reads(workspace, reads["run_dir"])
            pinned = profile.read_bytes()
            if boundary.get("allow_write") is not False or not _enforces_private_reads(host, pinned, reads):
                raise ValueError("Profile does not enforce the exact recorded private run-store denial")
            proof = json.loads(Path(boundary["conformance"]).read_text()).get("private_reads")
            if (
                not isinstance(proof, dict)
                or {key: proof.get(key) for key in reads} != reads
                or proof.get("tool") not in ("bash", "kernel_shell")
                or type(proof.get("exit")) is not int
                or proof["exit"] != 0
                or not isinstance(proof.get("command"), str)
                or not proof["command"]
            ):
                raise ValueError("Missing native private run-state read conformance")
            if reads != current:
                # The pause names the stores only in the current denial, with their remedy, when they are
                # the whole difference and this boundary really leaves each one readable: the pinned
                # profile denies none of them, and none is the run store, which holds this run and so
                # existed when the boundary was prepared. A proof that matches the record does not show
                # the record is prepare()'s, since both can be pinned again together. For a boundary as
                # prepare() pinned it, whose record named every store that existed then, such a store was
                # made since. Any other difference, such as a record without a store the profile still
                # denies, is the plain refusal below.
                appeared = [path for path in current["denied"] if path not in reads["denied"]]
                if (
                    appeared
                    and str(Path(current["run_dir"]).parent) not in appeared
                    and reads == {**current, "denied": [p for p in current["denied"] if p not in appeared]}
                    and not any(_enforces_private_reads(host, pinned, {**reads, "denied": [p]}) for p in appeared)
                ):
                    raise _stores_made_since(appeared)
                raise ValueError("The recorded private run-store denial is not the current one")
        except UnusableStore as error:
            raise StorePause(DENIAL_CHANGED + ": " + str(error)) from error
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            # A pause, not a plain RuntimeError: another AutoCode command can make a store at any
            # time, and verify() also runs after the stage's first check (in native preparation and
            # in the held launch's seal), where a plain RuntimeError would end the command with exit
            # code 2 instead of pausing the run.
            raise util.Paused("PAUSED_TOOL_CONTAINMENT", DENIAL_CHANGED) from error
    if boundary.get("verification_copy"):
        try:
            from . import autocode_verification_copy as copies
        except ImportError:
            import autocode_verification_copy as copies
        copies.execution(boundary["verification_copy"], boundary["verification_copy_sha256"], workspace)
    return boundary


def recorded_scratch(records, workspace):
    """The scratch directories these launch records say prepare() made for them, in its exact layout.

    A contained stage is told to capture evidence there (provider_launch.containment_prompt), so such
    evidence belongs to the run whose stage records are passed; another run's scratch is not in them.
    Lexical only: callers still refuse symlinks on the evidence path itself.
    """
    private = Path(workspace) / ".autocode"
    found = []
    for record in records:
        boundary = record.get("tool_containment") if isinstance(record, dict) else None
        scratch = boundary.get("scratch") if isinstance(boundary, dict) else None
        if not isinstance(scratch, str):
            continue
        path = Path(scratch)
        if path.name == "scratch" and path.parent.parent == private and CONTROL_NAME.fullmatch(path.parent.name):
            found.append(path)
    return tuple(dict.fromkeys(found))


def recorded_backend(records):
    """The kernel boundary the latest contained launch among these stage records ran in, or None.

    Read from that launch's own manifest (prepare()), never from this host, so a run moved to
    another machine still says where each launch was contained: ``backend``, ``backend_version``
    and the launch's ``stage``, ``iteration`` and ``started_at``. Launches without a manifest
    (planning, uncontained, configured providers, Codex) are passed over. A manifest saved
    before #709 names no backend; only Seatbelt existed then, as verify() reads it. A name that
    is not a backend, or a version that is not text, reads as None.
    """
    for record in reversed(records):
        boundary = record.get("tool_containment") if isinstance(record, dict) else None
        if not isinstance(boundary, dict):
            continue
        name, version = boundary.get("backend", SEATBELT), boundary.get("backend_version")
        return {
            "backend": name if isinstance(name, str) and name in POLICY_FILES else None,
            "backend_version": version if isinstance(version, str) else None,
            **{key: record.get(key) for key in ("stage", "iteration", "started_at")},
        }
    return None
