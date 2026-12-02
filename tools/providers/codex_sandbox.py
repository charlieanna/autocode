"""Explicit Codex artifact access for registered command providers.

This opt-in adapter owns only argv construction and run-owned artifact paths.
It does not change global configuration, authentication, source-write policy,
report verification, or the provider's selected models.
"""

import contextlib
import json
import os
import re
import stat
import tomllib
from pathlib import Path

ADAPTER = "codex_artifacts"
TOKEN = "{sandbox_args}"
# The report a standalone call writes in its own call directory (provider_conformance_transport.execute).
STANDALONE_REPORT = "events.json"
_PROTECTED_KEYS = {
    "sandbox_mode",
    "sandbox_workspace_write",
    "default_permissions",
    "permissions",
    "projects",
    "profile",
    "profiles",
}
_CONFLICT = "codex_artifacts cannot combine its policy with sandbox, profile, workspace or project-trust overrides"


def _config_key(override):
    key, separator, _ = override.partition("=")
    table = {}
    if separator and "\r" not in key and "\n" not in key:
        with contextlib.suppress(tomllib.TOMLDecodeError):
            table = tomllib.loads(key.strip() + " = 0")
    if len(table) != 1:
        raise ValueError("codex_artifacts requires config overrides in key=value form with a valid TOML key")
    # A quoted literal dotted key is also refused when it names policy data.
    return next(iter(table)).split(".", 1)[0]


def _validate_policy_arguments(command):
    conflicts = {
        "--sandbox",
        "-s",
        "--add-dir",
        "--profile",
        "-p",
        "--full-auto",
        "--approve-for-me",
        "--dangerously-bypass-approvals-and-sandbox",
        "--yolo",
        "--not-so-yolo",
        "--worktree",
        "--cwd",
    }
    index = 0
    while index < len(command):
        part = command[index]
        legacy_key = part.split("=", 1)[0].strip().split(".", 1)[0].strip("\"'")
        if (
            part == "{sandbox}"
            or part.split("=", 1)[0] in conflicts
            or any(part.startswith(flag) and part != flag for flag in ("-s", "-p"))
            or legacy_key in _PROTECTED_KEYS
        ):
            raise ValueError(_CONFLICT)
        if part in ("--cd", "-C"):
            index += 1
            destination = command[index] if index < len(command) else None
            if destination != "{workspace}":
                raise ValueError(_CONFLICT)
        elif part.startswith("--cd=") or part.startswith("-C"):
            destination = part[len("--cd=") :] if part.startswith("--cd=") else part[2:].removeprefix("=")
            if destination != "{workspace}":
                raise ValueError(_CONFLICT)
        else:
            override = None
            if part in ("-c", "--config"):
                index += 1
                override = command[index] if index < len(command) else ""
            elif part.startswith("--config="):
                override = part[len("--config=") :]
            elif part.startswith("-c"):
                override = part[2:].removeprefix("=")
            if override is not None and _config_key(override) in _PROTECTED_KEYS:
                raise ValueError(_CONFLICT)
        index += 1


def persists_final_message(command):
    """True when the argv asks Codex to persist the model's final message at {report}.

    Tools that put ``-o {report}`` (or ``--output-last-message {report}``, with or
    without the ``=`` separator) in the command list deliver the JSON report
    without a shell write. The prompt must then ask for a final response, not
    for a tool write into a read-only sandbox.
    """
    two_token = any(
        command[i] in ("-o", "--output-last-message") and command[i + 1] == "{report}" for i in range(len(command) - 1)
    )
    return two_token or any(part in ("-o={report}", "--output-last-message={report}") for part in command)


_SHELL_BASENAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_CODEX_IN_SHELL = re.compile(r"(?<![A-Za-z0-9_.-])codex(?:\.exe)?\b", re.IGNORECASE)


def _basename(token: str) -> str:
    return token.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")


def uses_codex(config) -> bool:
    """True when a command provider's configuration appears to invoke Codex CLI (directly or via a shell wrapper)."""
    command = [str(part) for part in (config.get("command") or ())]
    if any(_basename(part) == "codex" for part in command):
        return True
    version_command = [str(part) for part in (config.get("version_command") or ())]
    if version_command and _basename(version_command[0]) == "codex":
        return True
    for i, part in enumerate(command[:-1]):
        if _basename(part) in _SHELL_BASENAMES:
            # Scan shell -c/-lc script argument for a codex invocation.
            for j in range(i + 1, min(len(command) - 1, i + 4)):
                if command[j] in ("-c", "-lc") and _CODEX_IN_SHELL.search(command[j + 1]):
                    return True
    has_output_schema = any(
        (command[i] == "--output-schema" and i + 1 < len(command) and command[i + 1] == "{schema}")
        or part == "--output-schema={schema}"
        for i, part in enumerate(command)
    )
    return has_output_schema


def uses_readonly_sandbox(config) -> bool:
    """True when a command provider runs read-only stages under a sandbox that forbids file writes."""
    if config.get("sandbox_adapter") == ADAPTER:
        return True
    command = [str(part) for part in (config.get("command") or ())]
    if any(part == "--sandbox" or part.startswith("--sandbox=") or "{sandbox}" in part for part in command):
        return True
    return uses_codex(config)


def missing_final_message_persistence(config) -> bool:
    """True when a Codex-backed report_file command provider lacks top-level ``-o {report}`` persistence (#4309)."""
    if config.get("output", "report_file") != "report_file":
        return False
    if config.get("sandbox_adapter") == ADAPTER:
        return False
    if not uses_codex(config):
        return False
    return not persists_final_message(config.get("command") or ())


def validate(config):
    adapter = config.get("sandbox_adapter")
    slots = config.get("command", []).count(TOKEN)
    if adapter is None:
        if slots:
            raise ValueError('{sandbox_args} requires sandbox_adapter = "codex_artifacts"')
        return
    if adapter != ADAPTER:
        raise ValueError('sandbox_adapter must be "codex_artifacts"')
    if slots != 1 or config.get("output", "report_file") != "report_file":
        raise ValueError("codex_artifacts requires report_file output and one standalone {sandbox_args}")
    if not config.get("version_command"):
        raise ValueError("codex_artifacts requires version_command for the underlying Codex CLI")
    command = config["command"]
    if not persists_final_message(command):
        raise ValueError("codex_artifacts requires Codex final-message persistence: -o {report}")
    _validate_policy_arguments(command)


def check_version(version):
    match = re.fullmatch(r"codex-cli (\d+)\.(\d+)\.(\d+)(?:[-+][\w.-]+)?", version or "")
    if not match or tuple(map(int, match.groups())) < (0, 160, 0):
        raise RuntimeError("codex_artifacts requires Codex CLI 0.160.0 or newer; no provider request was launched")


def _descendant(root, path, *, directory=False):
    """Reject aliases before authorizing a write; never canonicalize an escape."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise ValueError("Operational path must stay under its runner-owned root") from None
    if not relative.parts or ".." in relative.parts:
        raise ValueError("Operational path must be a strict descendant without traversal")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Operational write path contains a symlink: " + str(current))
    if path.exists():
        info = path.stat()
        if directory:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("Operational directory is not a directory: " + str(path))
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Assigned report must be a regular file without hard links")
    return path


def _artifact_tree(root):
    # A pre-existing hard link inside a writable directory can bypass a
    # path-based sandbox's source boundary. Reject aliases; never remove them.
    if not root.exists():
        return
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Operational directory contains an alias or special file: " + entry.path)


def arguments(sandbox, workspace, run_dir, report):
    # The provider author selects this adapter explicitly. Ignoring user config
    # prevents legacy sandbox_mode from silently overriding the named profile;
    # saved login state and administrator-enforced requirements still apply.
    isolated = ["--ignore-user-config"]
    if sandbox == "workspace-write":
        return [*isolated, "--sandbox", sandbox]
    if sandbox != "read-only":
        raise ValueError("codex_artifacts supports read-only or workspace-write source policy")
    workspace, run_dir = Path(workspace).resolve(), Path(run_dir).absolute()
    _descendant(Path(run_dir.anchor), run_dir, directory=True)
    if report is None:
        raise ValueError("codex_artifacts requires the assigned report path")
    report = Path(report).absolute()
    # Only stage reports qualify. Never authorize state.json or the run root. A standalone call (the model access
    # preflight, a conformance check: provider_conformance_transport.execute) passes its own fresh call directory
    # as the run directory, which holds no run state, and its report is that directory's events.json.
    try:
        relative = report.relative_to(run_dir)
    except ValueError:
        raise ValueError("Assigned report must be inside the run directory") from None
    standalone = relative.parts == (STANDALONE_REPORT,) and not (run_dir / "state.json").exists()
    if not standalone and (len(relative.parts) < 3 or relative.parts[0] != "iterations" or report.suffix != ".json"):
        raise ValueError("Assigned report must be a stage JSON file under run/iterations")
    if run_dir.is_relative_to(workspace):
        _descendant(workspace, report)
    report = _descendant(run_dir, report)
    directories = [
        _descendant(workspace, workspace / ".autocode" / name, directory=True) for name in ("evidence", "output")
    ]
    for path in directories:
        _artifact_tree(path)
    for path in directories:
        path.mkdir(parents=True, exist_ok=True)
    # -o persists the validated report outside the tool sandbox. Codex's Linux
    # sandbox treats write roots as directories, so granting the report file
    # itself fails mount setup (and granting its parent would expose reports).
    rules = ",".join(json.dumps(str(path)) + '="write"' for path in directories)
    profile = '{extends=":read-only",filesystem={' + rules + "}}"
    return [
        *isolated,
        "-c",
        'default_permissions="autocode_artifacts"',
        "-c",
        "permissions.autocode_artifacts=" + profile,
    ]
