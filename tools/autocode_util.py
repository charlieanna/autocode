"""Standard-library helpers every layer of AutoCode shares: the clock, hashing,
atomic JSON files, workspace and run locks, source snapshots and the small JSON
Schema subset used by reports.

The bottom layer (AGENTS.md): it imports nothing from AutoCode, so any module can
use it without creating an import cycle.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import copy
import datetime as dt
import errno
import hashlib
import importlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path

# Native Windows (#698, docs/windows.md). Read at call time, so a test can take either
# branch on any host.
_WINDOWS = sys.platform == "win32"

# The reasoning-effort ladder, lowest first (docs/models.md). One definition for the
# role/effort machinery: the planning unit steps a Plan Reviewer down it and
# units/common caps read-only routes along it, so no layer invents a second order.
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# Where git says the repository is (`git rev-parse --local-env-vars` minus GIT_CONFIG_COUNT),
# whatever directory `-C` or `cwd` names (#3504, #3505).
GIT_REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_GRAFT_FILE",
    "GIT_SHALLOW_FILE",
    "GIT_PREFIX",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
)


def positive_int(text: str) -> int:
    """An argparse type for a budget that must leave room to run: timeouts, advance caps."""
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def attempt_id(record):
    """Identify the iteration and output of a saved stage attempt."""
    return f"{record['iteration']:03d}/{Path(record['output']).stem}"


def drop_git_repository_variables(environ=None) -> list[str]:
    """Remove inherited repository-location variables in place; return the names removed."""
    target = os.environ if environ is None else environ
    return [name for name in GIT_REPOSITORY_VARIABLES if target.pop(name, None) is not None]


def git_environment(overrides=None, *, base=None) -> dict[str, str]:
    """``base`` (default ``os.environ``) without repository-location variables, plus ``overrides``."""
    source = os.environ if base is None else base
    environment = {key: value for key, value in source.items() if key not in GIT_REPOSITORY_VARIABLES}
    if overrides:
        environment.update(overrides)
    return environment


def now():
    return dt.datetime.now(dt.UTC).isoformat()


def aware_time(value) -> dt.datetime | None:
    """A saved ISO-8601 timestamp (``at``, ``started_at``, ``finished_at``) as a timezone-aware time, or None
    when it is missing, not text, unreadable or has no timezone. The one reading every recovery, budget and
    view rule uses, so none counts a saved time another ignores."""
    if not isinstance(value, str):
        return None
    try:
        moment = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def monotonic() -> float:
    """The one monotonic clock (#704). Every wait and deadline in tools/ reads time
    through here so a test can install a fake that advances on demand instead of
    sleeping; `sleep(seconds)` below is its matching wait."""
    return time.monotonic()


def sleep(seconds: float) -> None:
    """The one wait (#704). Pair with `monotonic()`: a fake clock advances its
    reading here, so watchdog loops run in milliseconds under tests."""
    time.sleep(seconds)


def positive_finite_float(text: str) -> float:
    """Argparse type for a bounded wait in seconds. A `<= 0` check alone lets
    nan through (every comparison is false) and inf sets a deadline that never
    arrives, so both turned a bounded wait into an unbounded one; omitting the
    flag is the unbounded spelling."""
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be a positive, finite number of seconds")
    return value


_RUN_PROCESS_HANDLERS: dict = {}


def run_process(cmd, *, input=None, env=None, cwd=None):
    """The one process spawn (#704 slice 3).

    Delegates to subprocess.run. When AUTOCODE_RUN_PROCESS names an importable
    module, that module's ``run_process(cmd, *, input=None, env=None)`` executes
    the command in-process instead — tests point it at a handler so a whole
    battery of grand-child interpreter startups collapses into imports. The
    handler must swallow SystemExit from scripted mains and return an object
    with ``returncode``, ``stdout`` and ``stderr``. When ``cwd`` is supplied,
    the handler must accept it and execute relative to that directory; omitted
    ``cwd`` retains the original handler call shape.
    """
    handler = os.environ.get("AUTOCODE_RUN_PROCESS")
    if handler:
        module = _RUN_PROCESS_HANDLERS.get(handler)
        if module is None:
            if os.sep in handler or handler.endswith(".py"):
                spec = importlib.util.spec_from_file_location("autocode_run_process_handler", handler)
                loaded = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(loaded)
            else:
                loaded = importlib.import_module(handler)
            _RUN_PROCESS_HANDLERS[handler] = module = loaded
        if cwd is not None:
            return module.run_process(cmd, input=input, env=env, cwd=cwd)
        return module.run_process(cmd, input=input, env=env)
    if cwd is not None:
        return subprocess.run(cmd, input=input, env=env, cwd=cwd)
    return subprocess.run(cmd, input=input, env=env)


def source_commit() -> str | None:
    """The AutoCode checkout's commit, with ``+modified`` when its tools/ has uncommitted changes.

    A commit is reported only when this module sits in a Git work tree whose top
    level is this project's root (AutoCode's ``pyproject.toml`` with the
    autocode-supervisor name and a version). An installed package inside some
    other repository (a venv under a user project) must report None, never that
    project's HEAD (#339). Moved from autocode_subcommands so the bottom-layer
    util can stamp run states (#980) without importing upward.

    The probe only observes: optional locks stay off whatever the caller's
    environment says, so a status read never refreshes and rewrites the
    checkout's index. Run from a sealed verification copy, that rewrite made
    every later capture refuse ``.git/index`` (#3039).
    """
    import subprocess as _sp

    env = git_environment({"GIT_OPTIONAL_LOCKS": "0"})

    def git(*args):
        try:
            return _sp.run(
                ["git", "-C", str(Path(__file__).resolve().parent), *args],
                capture_output=True,
                text=True,
                timeout=10,
                env=env,
            )
        except (OSError, _sp.TimeoutExpired):
            return None

    top = git("rev-parse", "--show-toplevel")
    if top is None or top.returncode != 0 or not top.stdout.strip():
        return None
    try:
        top_path = Path(top.stdout.strip()).resolve()
    except OSError:
        return None
    tools_dir = Path(__file__).resolve().parent
    if top_path != tools_dir.parent.resolve() or not _is_autocode_checkout(top_path):
        return None
    head = git("rev-parse", "--short", "HEAD")
    if head is None or head.returncode != 0 or not head.stdout.strip():
        return None
    dirty = git("status", "--porcelain", "--", str(tools_dir))
    return head.stdout.strip() + ("+modified" if dirty and dirty.stdout.strip() else "")


def _is_autocode_checkout(root: Path) -> bool:
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text()).get("project") or {}
    except (OSError, ValueError):
        return False
    return project.get("name") == "autocode-supervisor" and bool(project.get("version"))


_IDENTITY_CACHE: dict | None = None


def runner_identity(commit_source=None) -> dict:
    """Which autocode code is executing (#980): the runner's path and source commit.

    The commit is source_commit() above — the #339 guard applies (an installed
    package inside a foreign repository reports None, and ``+modified`` marks
    uncommitted changes). A run state stamped with this identity can be triaged
    when the architecture moves underneath it, instead of requiring two-tree
    forensics. Cached per process: the runner cannot change inside one process,
    and tests that patch subprocess must not see git probes on every persist."""
    if commit_source is not None:
        return {"path": str(Path(__file__).resolve().parent), "commit": commit_source()}
    global _IDENTITY_CACHE
    if _IDENTITY_CACHE is None:
        _IDENTITY_CACHE = {"path": str(Path(__file__).resolve().parent), "commit": source_commit()}
    return dict(_IDENTITY_CACHE)


def runner_changed(old, new) -> str | None:
    """The resume warning when the runner identity moved since the last save, or None."""
    if not old or not new:
        return None
    if old.get("commit") == new.get("commit"):
        return None
    old_commit = old.get("commit") or "unknown"
    new_commit = new.get("commit") or "unknown"
    return f"runner changed since the last save: {old_commit} -> {new_commit}; resuming under different autocode code"


def slug(task: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", task.lower()).strip("-")
    return (value or "task")[:48]


def _canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def digest_prefixes(values, *, observe_value=None):
    """Canonical list-prefix digests in order, serializing each value once."""
    if not isinstance(values, list):
        return
    stream = hashlib.sha256(b"[")
    for index in range(len(values) + 1):
        candidate = stream.copy()
        candidate.update(b"]")
        yield index, candidate.hexdigest()
        if index < len(values):
            if index:
                stream.update(b",")
            encoded = _canonical_json(values[index])
            if observe_value is not None:
                observe_value(index, encoded)
            stream.update(encoded)


def digest_prefix_length(values, expected):
    """Longest exact canonical-list prefix, serializing each value only once."""
    if not isinstance(values, list) or not isinstance(expected, str):
        return None
    matched = None
    for index, digest in digest_prefixes(values):
        if digest == expected:
            matched = index
    return matched


# Token shapes that must never leave the run directory in an export (#712).
# Raw captures stay untouched; this pass is applied where text is copied out.
# A word that starts `risk-` is not an `sk-` key: AutoCode's own `risk-<sha256>` declaration ids (#720).
# Only that word: a key after a letter is still masked, as after the `n` of a JSON-escaped newline.
_REDACTED = "[REDACTED]"
# Structured PEM private-key matcher (no `re.DOTALL` wildcard `.*?`), so a
# truncated key or bare `BEGIN` header never eats unrelated text or corrupts
# JSON up to a later `END` line and never scans quadratically when unclosed.
_PEM_EOL = r"(?:\\r\\n|\\n|\r?\n)"
_PEM_NL = rf"[ \t]*{_PEM_EOL}[ \t]*"
_PEM_HEADER = r"(?i:Proc-Type|DEK-Info):[ \t]*[A-Za-z0-9,._+/=-]{1,120}"
_PEM_B64_LINE = rf"{_PEM_NL}[A-Za-z0-9+/=]+(?=[ \t]*(?:\.\.\.|…)?(?:{_PEM_EOL}|\Z|[\"'`]))"
_PEM_SPACE_B64 = r"[ \t]+(?:[A-Za-z0-9+/=]{16,}|[A-Za-z0-9+/]+=+)(?=\s|\Z|[\"'`]|\.\.\.|…)"
_PEM_END = r"-----END [A-Z0-9 ]*PRIVATE KEY-----"
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r"(?:"
    # Newline-delimited PEM (literal LF/CRLF or JSON-escaped \n / \r\n):
    # optional OpenSSL headers (+ blank line), base64 body lines, optional END.
    rf"(?:{_PEM_NL}{_PEM_HEADER})+"
    rf"(?:[ \t]*{_PEM_EOL}(?={_PEM_B64_LINE}|{_PEM_NL}{_PEM_END}))?"
    rf"(?:{_PEM_B64_LINE})*(?:{_PEM_NL}{_PEM_END})?"
    rf"|(?:{_PEM_B64_LINE})+(?:{_PEM_NL}{_PEM_END})?"
    rf"|{_PEM_NL}{_PEM_END}"
    # Space-collapsed PEM (single-line chat/recovery summaries): optional
    # OpenSSL headers, then either base64 tokens through END or truncated
    # base64-shaped chunks.
    rf"|(?:[ \t]+{_PEM_HEADER})*(?:(?:[ \t]+[A-Za-z0-9+/=]+)*[ \t]+{_PEM_END}|(?:{_PEM_SPACE_B64})+)"
    rf"|(?:[ \t]+{_PEM_HEADER})+"
    r")?"
)
# Each pattern with its replacement; a captured group keeps the readable
# context (the assignment name, the auth scheme, the URL) and masks only
# the credential itself.
_SECRET_PATTERNS = (
    (_PEM_PRIVATE_KEY_RE, _REDACTED),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), _REDACTED),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), _REDACTED),
    (re.compile(r"glpat-[A-Za-z0-9_-]{20,}"), _REDACTED),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"), _REDACTED),
    (re.compile(r"(?<!\bri)sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"), _REDACTED),
    (re.compile(r"AKIA[0-9A-Z]{16}"), _REDACTED),
    (re.compile(r"AIza[0-9A-Za-z_-]{35}"), _REDACTED),
    (re.compile(r"xox[baprs]-[0-9A-Za-z-]{12,}"), _REDACTED),
    # Prefixed keys whose prefix names the service: Stripe secret/restricted
    # (not the public pk_ publishable key) and webhook signing secrets, npm,
    # Hugging Face, PyPI, SendGrid and DigitalOcean tokens.
    (re.compile(r"(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"), _REDACTED),
    (re.compile(r"whsec_[A-Za-z0-9]{16,}"), _REDACTED),
    (re.compile(r"npm_[A-Za-z0-9]{30,}"), _REDACTED),
    (re.compile(r"hf_[A-Za-z0-9]{30,}"), _REDACTED),
    (re.compile(r"pypi-[A-Za-z0-9_-]{20,}"), _REDACTED),
    (re.compile(r"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"), _REDACTED),
    (re.compile(r"dop_v1_[0-9a-fA-F]{32,}"), _REDACTED),
    # A JWT: the base64 header always opens with the `{"` these letters encode.
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), _REDACTED),
    (re.compile(r"(?i)(\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/-]{8,}={0,2}"), r"\1" + _REDACTED),
    # A password embedded in a URL, as in a clone remote someone pasted.
    (
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]{0,31}://[^/\s:@]{1,64}:)[^/\s@]{4,256}@"),
        r"\1" + _REDACTED + "@",
    ),
    # An assignment whose name carries the keyword as one segment, env-style
    # (`OPENAI_API_KEY=`, `aws_secret_access_key =`) or JSON (`"api_key":`).
    # Segmented, so `input_tokens=` and `secretary=` stay readable, and
    # AutoCode's own non-secret public identifiers (`contract_token`,
    # `token_variable`, `r<n>:<sha256>`) are preserved for evidence exports.
    # The segment counts are bounded so a long hyphenated run cannot make the
    # pattern backtrack through every partition of it.
    (
        re.compile(
            r"(?i)((?<![A-Za-z0-9_-])(?!(?:contract_token|token_variable)\b)"
            r"(?:[A-Za-z0-9]{1,32}[_-]){0,4}"
            r"(?:api[_-]?key|account[_-]?key|private[_-]?key|secret|token|password|passwd)(?:[_-][A-Za-z0-9]{1,32}){0,3}"
            r"[\"']?\s*[=:]\s*[\"']?)(?!r[1-9]\d*:[0-9a-f]{64}\b)[^\s'\"]{8,}"
        ),
        r"\1" + _REDACTED,
    ),
)


def redact(text: str, secret_values=()) -> str:
    """Replace credential-shaped runs and known secret values with a marker.

    Applied where text leaves the run directory (pull request bodies, exported
    reports, bundles). The raw capture in the run directory is never rewritten;
    evidence hashes keep covering the raw bytes (#712).
    """
    if not isinstance(text, str) or not text:
        return text
    for value in secret_values:
        if isinstance(value, str) and len(value) >= 8:
            text = text.replace(value, _REDACTED)
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


_RUNTIME_DIGESTS: dict = {}
_READ_CACHE: contextvars.ContextVar[dict | None] = contextvars.ContextVar("autocode_read_cache", default=None)


@contextlib.contextmanager
def read_cache():
    """Scoped read-only inventory cache for a single runs/registry listing (#4305).

    Shares workspace snapshots and runtime-source digests across rows inspected during one
    read-only listing without retaining stale values across calls or threads.
    """
    existing = _READ_CACHE.get()
    if existing is not None:
        yield existing
        return
    cache: dict = {"snapshots": {}, "scoped_snapshots": {}, "runtime_digests": {}}
    token = _READ_CACHE.set(cache)
    try:
        yield cache
    finally:
        _READ_CACHE.reset(token)


def current_read_cache() -> dict | None:
    """Return the active scoped read-only inventory cache, or None outside ``read_cache()``."""
    return _READ_CACHE.get()


def copy_snapshot(value: dict) -> dict:
    """Shallow-copy a source snapshot dict and its mutable collections so callers cannot mutate cached entries."""
    copied = {**value, "files": dict(value["files"])}
    if "source_paths" in value:
        copied["source_paths"] = list(value["source_paths"])
    return copied


def runtime_source_digest(root=None):
    """Identify the runtime's Python sources independently of its checkout path.

    The digest hashes every source file, about a second for ``tools/``, and one inventory asks for it once
    per run it lists (#4305). It is computed again only when a file's size or modification time, or the set
    of files, changed since the last call in this process, so a repaired runner still reads as changed.
    """
    root = Path(root) if root is not None else Path(__file__).resolve().parent
    key = str(root)
    scoped = _READ_CACHE.get()
    if scoped is not None and key in scoped["runtime_digests"]:
        return scoped["runtime_digests"][key]
    paths = sorted(root.rglob("*.py"))
    stamp = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            stamp = None
            break
        stamp.append((str(path.relative_to(root)), stat.st_size, stat.st_mtime_ns))
    cached = _RUNTIME_DIGESTS.get(key)
    if stamp is not None and cached is not None and cached[0] == stamp:
        if scoped is not None:
            scoped["runtime_digests"][key] = cached[1]
        return cached[1]
    value = digest({str(path.relative_to(root)): file_hash(path) for path in paths})
    if stamp is not None:
        _RUNTIME_DIGESTS[key] = (stamp, value)
    if scoped is not None:
        scoped["runtime_digests"][key] = value
    return value


class JSONCommitUncertain(OSError):
    """An observed parent write reached replacement; ordinary rollback is unsafe.

    ``candidate`` is the exact normalized value offered to the original sink,
    not a read of a saved run or an assertion that directory fsync succeeded.
    Only callers opting into before_commit receive this failure disposition.
    """

    def __init__(self, error, *, candidate, replaced, durable):
        super().__init__(str(error))
        self.candidate = candidate
        self.replaced = replaced
        self.durable = durable


def atomic_json(path, value, *, before_commit=None, after_commit=None):
    """Save atomically; an opt-in observer sees the exact durable sink only.

    The observer runs after file fsync, atomic replacement and directory
    fsync. Its receipt is not a transaction or application approval; the
    caller must finish its own boundary before publishing any authority.
    Observer failure occurs after persistence and must not imply rollback.
    """
    for name, callback in (("before_commit", before_commit), ("after_commit", after_commit)):
        if callback is not None and not callable(callback):
            raise TypeError(name + " must be callable")
    observed = before_commit is not None or after_commit is not None
    serialized = (
        (json.dumps(value, indent=2, sort_keys=True, allow_nan=before_commit is None) + "\n").encode("utf-8")
        if observed
        else None
    )
    if before_commit is not None:
        before_commit(value=json.loads(serialized), serialized_bytes=serialized)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".checkpoint-", dir=path.parent)
    replace_attempted = replaced = durable = False
    try:
        with os.fdopen(fd, "w") as stream:
            if serialized is None:
                json.dump(value, stream, indent=2, sort_keys=True)
                stream.write("\n")
            else:
                stream.write(serialized.decode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
            written = os.fstat(stream.fileno()) if after_commit is not None else None
        replace_attempted = True
        os.replace(tmp, path)
        replaced = True
        # Make the rename durable where the platform allows it. Windows cannot open a directory
        # with os.open (PermissionError), so every JSON write failed there (#698); the file's own
        # data is already synced above.
        if not _WINDOWS:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
                durable = True
            finally:
                os.close(directory)
        if after_commit is not None:
            committed = os.stat(path, follow_symlinks=False)
            if (
                (committed.st_dev, committed.st_ino) != (written.st_dev, written.st_ino)
                or committed.st_size != len(serialized)
                or committed.st_nlink != 1
            ):
                raise OSError("Committed JSON sink identity changed")
            after_commit(
                value=json.loads(serialized),
                serialized_bytes=serialized,
                sink_identity={
                    "path": str(path.absolute()),
                    "device": committed.st_dev,
                    "inode": committed.st_ino,
                    "bytes": committed.st_size,
                    "mode": committed.st_mode & 0o7777,
                },
            )
    except Exception as error:
        if before_commit is not None and replace_attempted:
            raise JSONCommitUncertain(
                error, candidate=json.loads(serialized), replaced=replaced, durable=durable
            ) from error
        raise
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def replace_text(path, text: str) -> None:
    """Write ``text`` to ``path`` so a concurrent reader sees the old file or the new one, never
    a truncated or half-written one (atomic_json's guarantee, for plain text: a project's saved
    chat choices and reply history, which more than one chat session may read while one saves)."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def read(path):
    return json.loads(Path(path).read_text())


def read_object(path):
    """A stage's JSON report file, which must hold one object."""
    try:
        value = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Agent did not produce valid JSON at {path}: {error}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected an object in {path}")
    return value


class Paused(RuntimeError):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status


class PinnedSourceLinkRefusal(Paused):
    """A runner-owned source pin cannot bind a link under the recorded policy."""

    def __init__(self, status, reason, *, policy):
        if status != "PAUSED_SOURCE_UNAVAILABLE" or policy not in ("strict", "protected"):
            raise ValueError("Invalid pinned source link refusal")
        super().__init__(status, reason)
        self.policy = policy


def source_unavailable(error) -> bool:
    """A source observation is deferred; it makes no claim about a model report."""
    return isinstance(error, Paused) and error.status == "PAUSED_SOURCE_UNAVAILABLE"


class ExecutionEvidenceRequired(ValueError):
    """A claimed report needs an execution or file read that report-only repair cannot supply.

    Repair may edit prose and reuse evidence an attempt already produced; it may not rerun
    a command, read a new file or change an exit code, so the caller's stage runs again (#1852).
    """


def boundary_pause(error) -> bool:
    """A pause after a report was accepted, not a rejected output.

    The completion gate runs once the report passed its own checks; it says the run
    still lacks evidence, so recording that report as a failed output would hide the
    gate's reason behind an Investigator (#1851). The runner sets the attempt aside
    under the gate's own status instead (autocode_run_records.set_aside_at_completion_gate).
    A pause whose class sets ``sets_attempt_aside`` (autocode_check_outcome.CheckUndetermined: a
    check that could not establish a result) is the same kind of boundary.
    Output-shaped pauses such as PAUSED_ASSIGNMENT_SCOPE stay ordinary rejections.
    """
    return isinstance(error, Paused) and (
        error.status == "PAUSED_COMPLETION_GATE" or getattr(type(error), "sets_attempt_aside", False) is True
    )


class MissingModule:
    """Stands in for a dependency that failed to import, so a module that needs it only
    at call time still loads: `autocode --version` and `autocode doctor` work without
    psutil (#67). Using it raises ModuleNotFoundError naming the fix."""

    def __init__(self, name, error):
        self._name, self._error = name, error

    def __getattr__(self, attribute):
        if attribute.startswith("__"):  # hasattr, copy and pickle probe dunders; keep those ordinary
            raise AttributeError(attribute)
        raise ModuleNotFoundError(
            f"{self._name} cannot be imported ({self._error}); reinstall AutoCode "
            "(docs/install.md) and run `autocode doctor`",
            name=self._name,
        )


# Native Windows has no fcntl (#698): the file locks below go through lock_file/unlock_file,
# which use msvcrt there.
# msvcrt locks byte ranges, and a Windows byte-range lock is mandatory: other processes cannot
# read a locked byte. Lock one byte far past any content instead of byte 0, so a lock file that
# also records its holder stays readable. Locking past the end of a file is allowed on Windows.
_WINDOWS_LOCK_OFFSET = 1 << 30
# Errors msvcrt.locking raises when another handle holds the range.
_WINDOWS_LOCK_BUSY = frozenset({errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)})
# How often a blocking lock retries on Windows, where msvcrt has no wait-forever mode.
WINDOWS_LOCK_RETRY_SECONDS = 0.05


def _fileno(handle):
    return handle if isinstance(handle, int) else handle.fileno()


def _windows_locking(fd, mode):
    """Apply one msvcrt.locking call to the lock byte, keeping the caller's file position."""
    msvcrt = importlib.import_module("msvcrt")
    position = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
    try:
        msvcrt.locking(fd, getattr(msvcrt, mode), 1)
    finally:
        os.lseek(fd, position, os.SEEK_SET)


def lock_file(handle, *, blocking=False):
    """Take an exclusive advisory lock on an open file (or file descriptor).

    POSIX uses ``fcntl.flock``; native Windows uses ``msvcrt.locking`` on one byte (#698).
    Without ``blocking``, a lock another handle holds raises BlockingIOError on both, which
    callers turn into their own busy pause. With ``blocking`` it waits for the holder.
    """
    if not _WINDOWS:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return
    fd = _fileno(handle)
    while True:
        try:
            _windows_locking(fd, "LK_NBLCK")
            return
        except OSError as error:
            if error.errno not in _WINDOWS_LOCK_BUSY:
                raise
            if not blocking:
                raise BlockingIOError(errno.EAGAIN, "Another handle holds this file lock") from error
        sleep(WINDOWS_LOCK_RETRY_SECONDS)


def unlock_file(handle):
    """Release a lock taken with lock_file."""
    if not _WINDOWS:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_UN)
        return
    _windows_locking(_fileno(handle), "LK_UNLCK")


@contextlib.contextmanager
def store_lock(path):
    """Hold an exclusive lock on the store at ``path`` until the block ends (#3858).

    The lock is a sidecar file beside the store (``stages.toml.lock``), so the store itself can still be
    replaced atomically. A caller reads, changes and writes the store inside the block; a second writer
    waits for the first, then reads what it wrote, so no successful update is lost.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.with_name(target.name + ".lock").open("a+") as handle:
        lock_file(handle, blocking=True)
        try:
            yield
        finally:
            unlock_file(handle)


@contextlib.contextmanager
def workspace_lock(workspace):
    path = Path(workspace) / ".autocode" / "writer.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            lock_file(handle)
        except BlockingIOError:
            raise Paused("PAUSED_WORKSPACE_BUSY", "Another autocode runner holds this workspace lock") from None
        try:
            yield
        finally:
            unlock_file(handle)


@contextlib.contextmanager
def run_lock(run_dir):
    """Serialize mutations for one run without blocking independent runs."""
    path = Path(run_dir) / "writer.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            lock_file(handle)
        except BlockingIOError:
            raise Paused("PAUSED_RUN_BUSY", "Another autocode runner holds this run lock") from None
        try:
            yield handle
        finally:
            unlock_file(handle)


GIT_TIMEOUT = 600  # seconds; a checkout of a large repository can take minutes, a hung hook never ends


def git(root, *args, timeout=None, env=None, input=None, check=True):
    """Run ``git -C root args`` and return its stripped stdout.

    The user's own hooks are off (``core.hooksPath``), so a post-checkout or pre-commit hook cannot run inside
    AutoCode's internal Git operations, and the call is bounded by ``timeout`` (``GIT_TIMEOUT`` when None).
    A failure raises ValueError with Git's message; with ``check`` False it returns whatever stdout there was.
    """
    seconds = GIT_TIMEOUT if timeout is None else timeout
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(root), *map(str, args)]
    environment = git_environment() if env is None else env
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=seconds, env=environment, input=input)
    except subprocess.TimeoutExpired:
        raise ValueError(f"git {' '.join(map(str, args[:2]))} did not finish in {seconds} seconds") from None
    if check and result.returncode:
        raise ValueError(result.stderr.strip() or "Git command failed")
    return result.stdout.strip()


def git_names(output):
    """File names in NUL-separated Git output, decoded the way the file system does (surrogateescape).

    A name that is not UTF-8 stays one usable name; a strict decode raised on it and stopped every snapshot,
    so the run could not resume until a person renamed the file (#1116).
    """
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


class ContentHashes:
    """A source file's sha256, remembered while the file system's identity for it holds (#711).

    Every snapshot read every file: seconds for 100,000 files, and a run takes
    dozens of snapshots. The identity is device, inode, size, modification time and
    status-change time. Any write sets the status-change time to the current time,
    and no ordinary process can set it back, so an unchanged identity means
    unchanged bytes, with two exceptions this class refuses, as Git does for its index:

    - Two writes in one timestamp tick leave equal times. A hash is kept only for a
      file whose times are at least ``SETTLE_NS`` older than the snapshot's start,
      so a later write cannot share its tick.
    - A wall clock that jumps can stamp a later write with an earlier time. When the
      wall clock drifts from the monotonic clock by ``CLOCK_TOLERANCE_NS``, every
      hash is forgotten, including those of a snapshot still in progress (a
      workspace's own, while a nested repository's snapshot finds the jump).

    On Windows ``st_ctime`` is the creation time and any writer can set a file's
    times back, so nothing there proves the bytes unchanged: ``REUSE`` is off and
    every snapshot reads every file.

    Hashes stay in this process for the last ``ROOTS`` workspaces snapshotted, and for
    older ones too while all of them fit in ``ENTRY_BUDGET``; beyond both, they are dropped
    a workspace at a time oldest first. A file on disk would let any process that can write
    the workspace change what a snapshot reports. Hash values are unchanged: sha256 of the bytes.
    """

    SETTLE_NS = 10 * 10**9
    CLOCK_TOLERANCE_NS = 10**9
    # The last ROOTS workspaces are always kept, as before. A machine running a dozen jobs passes
    # that count, and then the workspace a chat polls every few seconds is read from disk again for
    # every status view (#3308), so older workspaces are kept too while every remembered hash fits
    # in ENTRY_BUDGET (about 300 bytes an entry, roughly 60 MB). The budget only ever adds
    # workspaces: two large worktrees that together exceed it still both stay warm.
    ROOTS = 8
    ENTRY_BUDGET = 200_000
    REUSE = os.name != "nt"

    def __init__(self, wall_ns=time.time_ns, monotonic_ns=time.monotonic_ns):
        self._wall_ns, self._monotonic_ns = wall_ns, monotonic_ns
        self._lock = threading.Lock()
        self._anchor = None
        self._epoch = 0  # counts the times every hash was forgotten
        self._roots = {}  # workspace -> {identity: sha256}, least recently snapshotted first

    def begin(self, root):
        """The hashes kept from ``root``'s last snapshot, the time before which a file is settled, and the epoch."""
        wall, monotonic = self._wall_ns(), self._monotonic_ns()
        with self._lock:
            anchor = self._anchor
            if anchor is None or abs((wall - anchor[0]) - (monotonic - anchor[1])) > self.CLOCK_TOLERANCE_NS:
                self._roots.clear()
                self._anchor = (wall, monotonic)
                self._epoch += 1
            if not self.REUSE:
                return {}, float("-inf"), self._epoch  # no file is ever settled
            return self._roots.pop(root, {}), wall - self.SETTLE_NS, self._epoch

    def finish(self, root, kept, epoch):
        """Keep the hashes this snapshot of ``root`` used or settled, and nothing older."""
        with self._lock:
            self._roots.pop(root, None)
            if epoch != self._epoch:
                return  # the clock jumped after this snapshot began: keep nothing from it
            self._roots[root] = kept
            # Past the last ROOTS workspaces, keep older ones only while every hash fits the budget.
            while len(self._roots) > self.ROOTS and sum(map(len, self._roots.values())) > self.ENTRY_BUDGET:
                self._roots.pop(next(iter(self._roots)))

    @staticmethod
    def content(path, info, known, kept, settled_before):
        """sha256 of the regular file at ``path``, whose ``os.lstat`` is ``info``."""
        identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        value = known.get(identity)
        if value is None:
            h = hashlib.sha256()
            with open(path, "rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(chunk)
                after = os.fstat(stream.fileno())
            value = h.hexdigest()
            read = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            if read != identity or max(info.st_mtime_ns, info.st_ctime_ns) >= settled_before:
                return value  # changed while it was read, or too recent to trust its times
        kept[identity] = value
        return value


_CONTENT_HASHES = ContentHashes()


def _other_entry(path, unborn_ok=True, withhold=None):
    """A listed name that is neither a file nor a link: a nested repository, gone, or left out."""
    if path.is_dir():
        return (
            "submodule:" + snapshot(path, nested=True, unborn_ok=unborn_ok, withhold=withhold)["revision"]
            if (path / ".git").exists()
            else "uninitialized-submodule"
        )
    if not path.exists():
        return "deleted"
    return None


def source_git(root, *args, text=False, env=None, check=True, executable="git", timeout=None, stdout=None):
    """Read required Git source facts without turning an I/O failure into a bad model report.

    Callers opt into this classification for source queries, never Git writes.
    ``check=False`` retains a caller's existing optional/missing-object behavior.
    Explicit scratch-index environments remain bound to the caller's observation.
    ``stdout`` streams a required read to its existing artifact without buffering it.
    """
    options = {
        "cwd": root,
        "text": text,
        "errors": "replace" if text else None,
        "stderr": subprocess.PIPE,
        "env": git_environment() if env is None else env,
        "timeout": timeout,
    }
    command = [str(executable), *args]
    try:
        if stdout is not None:
            return subprocess.run(command, stdout=stdout, check=True, **options).stdout
        return subprocess.check_output(command, **options)
    except (subprocess.CalledProcessError, OSError) as error:
        if not check and isinstance(error, subprocess.CalledProcessError):
            return error.output
        detail = getattr(error, "stderr", None) or str(error)
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        raise Paused(
            "PAUSED_SOURCE_UNAVAILABLE",
            f"Cannot snapshot source in {root}: git {' '.join(args)} failed: {detail.strip()[:2000]}. "
            "No source snapshot was accepted. AutoCode will recheck source access before continuing.",
        ) from error


_snapshot_git = source_git


def _unborn(root):
    """Whether ``root`` is a Git repository with no commit yet (``git init`` and nothing more)."""
    try:
        found = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=root, capture_output=True, env=git_environment()
        )
    except OSError:
        return False
    return found.returncode == 1 and not found.stdout and not found.stderr


_SNAPSHOT_SERVICE = None


def use_snapshot_service(service) -> None:
    """Ask ``service(workspace, nested)`` first; None from it means take the snapshot here (#1707)."""
    global _SNAPSHOT_SERVICE
    _SNAPSHOT_SERVICE = service


def inventory_excluded(name: str) -> bool:
    """Whether a workspace name is outside the checked source inventory: run state and Python bytecode caches."""
    return (
        name.startswith((".autocode/", ".autocode-ui/", ".vscode/"))
        or "/__pycache__/" in f"/{name}"
        or name.endswith(".pyc")
    )


def snapshot(workspace, nested=False, unborn_ok=True, withhold=None):
    """Hash current source content, executable modes and nested Git worktrees.

    A nested repository with no commit yet (a scratch ``git init`` inside the project) has
    head "unborn" rather than stopping the run; the workspace itself still needs a HEAD.
    ``unborn_ok=False`` keeps the refusal for callers that bind an identity to the whole tree.
    ``withhold(name)`` names files whose bytes are not read: a present one has the identity
    "withheld", whatever its type, so a sandbox that refuses or masks them sees the same tree.
    """
    scoped = _READ_CACHE.get()
    cache_key = (
        (os.path.realpath(workspace), bool(nested), bool(unborn_ok))
        if scoped is not None and withhold is None
        else None
    )
    if cache_key is not None and cache_key in scoped["snapshots"]:
        return copy_snapshot(scoped["snapshots"][cache_key])
    if (
        _SNAPSHOT_SERVICE is not None
        and unborn_ok
        and withhold is None
        and (served := _SNAPSHOT_SERVICE(workspace, nested)) is not None
    ):
        if cache_key is not None:
            scoped["snapshots"][cache_key] = copy_snapshot(served)
        return served
    root = Path(workspace)
    names = git_names(_snapshot_git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"))
    hashes = _CONTENT_HASHES
    key = os.path.abspath(root)
    known, settled_before, epoch = hashes.begin(key)
    kept = {}
    files = {}
    for name in sorted(set(names)):
        if inventory_excluded(name):
            continue
        # One lstat on a plain string: building a Path and stating it three times cost more than hashing.
        # Git lists an embedded repository as "name/"; Path dropped that slash, so lstat must not follow it.
        full = os.path.join(root, name.rstrip("/"))
        try:
            info = os.lstat(full)
        except OSError:
            info = None  # missing or unreadable: _other_entry decides, as the path checks always have
        if withhold is not None and not name.endswith("/") and withhold(name) and os.path.lexists(full):
            files[name] = "withheld"
        elif info is not None and stat.S_ISLNK(info.st_mode):
            files[name] = "symlink:" + os.readlink(full)
        elif info is not None and stat.S_ISREG(info.st_mode):
            content = hashes.content(full, info, known, kept, settled_before)
            files[name] = ("executable:" if info.st_mode & 0o111 else "") + content
        elif (entry := _other_entry(root / name, unborn_ok, withhold)) is not None:
            files[name] = entry
    head = (
        "unborn"
        if nested and unborn_ok and _unborn(root)
        else _snapshot_git(root, "rev-parse", "HEAD", text=True).strip()
    )
    hashes.finish(key, kept, epoch)
    result = {"head": head, "files": files, "revision": digest({"head": head, "files": files})}
    if cache_key is not None:
        scoped["snapshots"][cache_key] = copy_snapshot(result)
    return result


def changed_paths(before, after):
    return sorted(
        p for p in before["files"].keys() | after["files"].keys() if before["files"].get(p) != after["files"].get(p)
    )


# OpenAI Structured Outputs (and LiteLLM fronts that mirror it, including gocode)
# reject ``uniqueItems`` on the wire. Keep it on Autocode's saved / validation
# schemas; strip only the copy sent as --output-schema. Uniqueness is enforced
# after the reply (brief_acceptance.normalized_proposal, risk_acceptance._proposal).
# Do not strip minItems/maxItems/pattern: those stay in the wire schema and in
# Autocode validation of the same file (record["schema"]).
_MODEL_OUTPUT_UNSUPPORTED = frozenset({"uniqueItems"})


def model_output_schema(schema):
    """Strict generation schema; retain permissive schemas for saved reports.

    Codex structured output requires every object property to be required.
    Requiring fields in new responses must not invalidate sealed old contracts
    or mutate shared schema constants (e.g. legacy optional milestone ownership).
    Providers that forward the schema to OpenAI-compatible structured outputs also
    reject ``uniqueItems``; strip that keyword here and keep enforcing uniqueness
    in Autocode validators after the model replies.
    """
    result = copy.deepcopy(schema)

    def visit(node):
        if isinstance(node, dict):
            for key in _MODEL_OUTPUT_UNSUPPORTED:
                node.pop(key, None)
            if node.get("type") == "object":
                node["required"] = list(node.get("properties", {}))
                node["additionalProperties"] = False
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(result)
    return result


def is_model_output_schema(schema) -> bool:
    """True when ``schema`` is a strict generation wire schema (even if ``atomic_json`` sorted ``properties``
    after an older run built ``required`` in dict insertion order)."""

    def check(node) -> bool:
        if isinstance(node, dict):
            if any(key in node for key in _MODEL_OUTPUT_UNSUPPORTED):
                return False
            if node.get("type") == "object":
                props = node.get("properties", {})
                req = node.get("required")
                if (
                    node.get("additionalProperties") is not False
                    or not isinstance(props, dict)
                    or not isinstance(req, list)
                    or len(req) != len(props)
                    or set(req) != set(props)
                ):
                    return False
            return all(check(child) for key, child in node.items() if key != "x-autocode-repair-edits")
        if isinstance(node, list):
            return all(check(child) for child in node)
        return True

    return isinstance(schema, dict) and check(schema)


SCHEMA_ERROR_LIMIT = 20


def validate_schema(value, schema, where="$"):
    """The small, strict JSON Schema subset used by our checked-in verdicts.

    Raises one ValueError naming every violation found, in document order and joined by "; ", so a
    report repair can fix them all in one attempt instead of discovering them one repair at a time.
    The first violation is the one earlier versions reported alone.
    """
    errors: list[str] = []
    _schema_errors(value, schema, where, errors)
    if errors:
        shown = errors[:SCHEMA_ERROR_LIMIT]
        more = len(errors) - len(shown)
        raise ValueError("; ".join(shown) + (f"; and {more} more" if more else ""))


def _schema_errors(value, schema, where, errors):
    kind = schema.get("type")
    types = {
        "object": dict,
        "array": list,
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "null": type(None),
    }
    kinds = kind if isinstance(kind, list) else [kind] if kind else []  # ["object", "null"]: an object or null
    if kinds and not any(
        isinstance(value, types[k]) and not (k in ("integer", "number") and isinstance(value, bool)) for k in kinds
    ):
        errors.append(f"{where}: expected {' or '.join(kinds)}")
        return
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: invalid enum")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{where}: missing {key}")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False and value.keys() - props.keys():
            errors.append(f"{where}: unexpected fields: {', '.join(sorted(value.keys() - props.keys()))}")
        for key, child in value.items():
            if key in props:
                _schema_errors(child, props[key], f"{where}.{key}", errors)
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{where}: too few items")
        if len(value) > schema.get("maxItems", len(value)):
            errors.append(f"{where}: too many items")
        for index, child in enumerate(value):
            _schema_errors(child, schema.get("items", {}), f"{where}[{index}]", errors)


def criteria_definition(criteria):
    """The id and wording of each acceptance criterion, as stages are shown them."""
    return [{"id": c["id"], "criterion": c["criterion"]} for c in criteria]
