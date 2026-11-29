"""Refuse package-manager installs targeting an interpreter or store outside the stage's workspace.

A Builder on ``humanize`` ran ``pip install -e . -q`` and ``pip install freezegun`` while ``pip`` on PATH belonged
to the runner's external virtualenv (``/home/user/autocode/.venv``), poisoning both its own regression proof and the
next run's (``docs/bugs/2026-11-29-real-repo-sweep.md``). Read-only and judging stages may not install or remove
packages anywhere; writable stages may install only into an environment or target directory inside ``workspace``.

Shared by:
- Claude Code's ``PreToolUse`` Bash hook (``providers/claude_edit_scope.py``), before a shell command runs;
- per-stage installer shims on ``PATH`` (``shim_environment``), for Gemini CLI, Codex without a kernel write
  sandbox, uncontained OpenCode/command launches, and nested Makefiles or shell scripts.

Standard library only; safe under ``python -I`` with no AutoCode package on ``sys.path``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

SHIM_COMMANDS = (
    "pip",
    "pip3",
    "uv",
    "pipx",
    "conda",
    "mamba",
    "micromamba",
    "poetry",
    "pdm",
    "pipenv",
)

_PYTHON_NAME = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_PIP_NAME = re.compile(r"^pip(?:\d+(?:\.\d+)*)?$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "(", ")", "{", "}"})


def _inside(path: Path, root: Path) -> bool:
    try:
        resolved = path.resolve()
        workspace = root.resolve()
        if not resolved.is_relative_to(workspace):
            return False
        relative = resolved.relative_to(workspace)
        return not (relative.parts and relative.parts[0] in (".autocode", ".autocode-ui"))
    except (OSError, RuntimeError, ValueError):
        return False


def _is_shim_dir(directory: Path) -> bool:
    try:
        return (
            directory.parent.name == "install-guard" or directory.parent.name.startswith("autocode-install-shims-")
        ) and (directory / "guard.json").is_file()
    except OSError:
        return False


def _lexical_target(raw: str | Path, cwd: Path) -> Path:
    text = os.path.expanduser(str(raw))
    return Path(os.path.abspath(text if os.path.isabs(text) else os.path.join(cwd, text)))


def _resolved_dir(raw: str | Path, cwd: Path) -> Path:
    target = _lexical_target(raw, cwd)
    with contextlib.suppress(OSError, RuntimeError):
        return target.resolve()
    return target


def _resolve_executable(name: str, cwd: Path, env: Mapping[str, str]) -> Path | None:
    if os.path.dirname(name):
        candidate = _lexical_target(name, cwd)
        if candidate.is_file() and os.access(candidate, os.X_OK) and not _is_shim_dir(candidate.parent):
            return candidate
        return None
    raw_path = env.get("PATH")
    if raw_path is None:
        return None
    entries: list[str] = []
    for part in raw_path.split(os.pathsep):
        resolved_part = _lexical_target(part or ".", cwd)
        if not _is_shim_dir(resolved_part):
            entries.append(str(resolved_part))
    if not entries:
        return None
    found = shutil.which(name, path=os.pathsep.join(entries))
    return Path(os.path.abspath(found)) if found else None


def _executable_prefix(executable: Path) -> Path:
    """Environment root of ``executable`` without dereferencing a ``bin/python`` symlink to the host Python.

    In a workspace virtualenv ``workspace/.venv/bin/python`` is a symlink to ``/usr/bin/python3``, while
    ``workspace/.venv/bin`` is a real directory inside ``workspace``. Conversely, when ``workspace/.venv`` is a
    symlink to an external shared checkout's ``.venv``, resolving ``lexical.parent`` follows that directory link
    to the external environment so mutating it is refused.
    """
    lexical = Path(os.path.abspath(executable))
    try:
        bin_dir = lexical.parent.resolve()
    except (OSError, RuntimeError):
        bin_dir = lexical.parent
    if bin_dir.name in ("bin", "Scripts"):
        return bin_dir.parent
    return bin_dir


def _python_prefix(spec: str, cwd: Path, env: Mapping[str, str]) -> Path | None:
    resolved = _resolve_executable(spec, cwd, env)
    if resolved is not None:
        return _executable_prefix(resolved)
    candidate = _lexical_target(spec, cwd)
    if (candidate / "pyvenv.cfg").is_file() or (candidate / "conda-meta").is_dir():
        return _resolved_dir(spec, cwd)
    return None


def _read_only_refusal(rendered: str, workspace: Path) -> str:
    return (
        f"`{rendered}` installs or modifies packages, and this stage is read-only (working in {workspace}). "
        "AutoCode stages that gather requirements, plan, or judge never modify project or host environments. "
        "This is by design, not a permission anyone can grant; do not ask for it and do not stop. "
        "Run checks with the existing environment and report what you observed."
    )


def _external_refusal(rendered: str, target: Path | str, workspace: Path) -> str:
    return (
        f"`{rendered}` targets {target}, which is outside this stage's workspace ({workspace}). "
        "AutoCode stages never install or remove packages in a shared, user, or host interpreter environment. "
        "This is not a permission anyone can grant, so do not ask for it and do not stop. "
        f"Run checks with the existing interpreter as-is, or create and use an environment inside {workspace} "
        f"(such as `{workspace / '.venv'}`) when the task requires one."
    )


def _option_value(args: Sequence[str], names: Sequence[str]) -> tuple[bool, str | None]:
    """Return ``(present, value)`` for the last matching flag in ``args``."""
    found = False
    value: str | None = None
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        if word in names:
            found = True
            if index + 1 < len(args):
                value = args[index + 1]
                index += 2
                continue
        else:
            for name in names:
                if name.startswith("-") and word.startswith(name + "="):
                    found = True
                    value = word.split("=", 1)[1]
                    break
        index += 1
    return found, value


def _has_flag(args: Sequence[str], names: Sequence[str]) -> bool:
    for word in args:
        if word == "--":
            break
        if word in names:
            return True
    return False


def _first_subcommand(args: Sequence[str], value_flags: Sequence[str] = ()) -> tuple[str | None, list[str]]:
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            return None, []
        if word in value_flags:
            index += 2
            continue
        if any(word.startswith(flag + "=") for flag in value_flags):
            index += 1
            continue
        if word.startswith("-"):
            index += 1
            continue
        return word, list(args[index + 1 :])
    return None, []


def _pip_decision(
    rendered: str,
    executable: str,
    pip_args: Sequence[str],
    workspace: Path,
    *,
    allow_write: bool,
    cwd: Path,
    env: Mapping[str, str],
) -> str | None:
    subcommand, rest = _first_subcommand(
        pip_args,
        ("--python", "--log", "--proxy", "--retries", "--timeout", "--exists-action", "--trusted-host", "--cert"),
    )
    if subcommand not in ("install", "uninstall"):
        return None
    if _has_flag(rest, ("--dry-run", "--help", "-h")):
        return None
    if not allow_write:
        return _read_only_refusal(rendered, workspace)
    for flags in (("-t", "--target"), ("--prefix",), ("--root",)):
        present, raw = _option_value(rest, flags)
        if present:
            if not raw:
                return _external_refusal(rendered, "an unspecified install path", workspace)
            target = _resolved_dir(raw, cwd)
            return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)
    if _has_flag(rest, ("--user",)) or env.get("PIP_USER", "").strip().lower() in _TRUTHY:
        user_base = _resolved_dir(env.get("PYTHONUSERBASE") or (Path.home() / ".local"), cwd)
        return None if _inside(user_base, workspace) else _external_refusal(rendered, user_base, workspace)
    has_python, py_spec = _option_value(pip_args, ("--python",))
    if has_python:
        target_prefix = _python_prefix(py_spec, cwd, env) if py_spec else None
        if target_prefix is None or not _inside(target_prefix, workspace):
            return _external_refusal(rendered, target_prefix or (py_spec or "external python"), workspace)
        return None
    resolved = _resolve_executable(executable, cwd, env)
    if resolved is None:
        return _external_refusal(rendered, f"unresolved `{executable}` outside {workspace}", workspace)
    prefix = _executable_prefix(resolved)
    return None if _inside(prefix, workspace) else _external_refusal(rendered, prefix, workspace)


def _uv_decision(
    rendered: str,
    uv_args: Sequence[str],
    workspace: Path,
    *,
    allow_write: bool,
    cwd: Path,
    env: Mapping[str, str],
) -> str | None:
    value_flags = ("--directory", "--project", "--config-file", "--cache-dir", "--python-preference")
    has_dir, custom_dir = _option_value(uv_args, ("--directory", "--project"))
    effective_cwd = _resolved_dir(custom_dir, cwd) if has_dir and custom_dir else cwd
    subcommand, rest = _first_subcommand(uv_args, value_flags)
    if subcommand == "tool":
        action, tool_rest = _first_subcommand(rest)
        if action not in ("install", "uninstall", "upgrade"):
            return None
        if _has_flag(tool_rest, ("--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        tool_dir = _resolved_dir(env.get("UV_TOOL_DIR") or (Path.home() / ".local/share/uv/tools"), effective_cwd)
        return None if _inside(tool_dir, workspace) else _external_refusal(rendered, tool_dir, workspace)
    if subcommand in ("sync", "add", "remove"):
        if _has_flag(rest, ("--dry-run", "--check", "--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        env_dir = env.get("UV_PROJECT_ENVIRONMENT")
        target = _resolved_dir(env_dir, effective_cwd) if env_dir else _resolved_dir(".venv", effective_cwd)
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)
    if subcommand != "pip":
        return None
    pip_action, pip_rest = _first_subcommand(rest, ("--python", "-p", "--target", "--prefix", "--root"))
    if pip_action not in ("install", "uninstall", "sync"):
        return None
    if _has_flag(pip_rest, ("--dry-run", "--help", "-h")):
        return None
    if not allow_write:
        return _read_only_refusal(rendered, workspace)
    for flags in (("--target", "-t"), ("--prefix",), ("--root",)):
        present, raw = _option_value(rest, flags)
        if present:
            if not raw:
                return _external_refusal(rendered, "an unspecified install path", workspace)
            target = _resolved_dir(raw, effective_cwd)
            return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)
    if _has_flag(rest, ("--system",)) or env.get("UV_SYSTEM_PYTHON", "").strip().lower() in _TRUTHY:
        return _external_refusal(rendered, "the system Python environment", workspace)
    has_py, py_spec = _option_value(rest, ("--python", "-p"))
    if has_py:
        prefix = _python_prefix(py_spec, effective_cwd, env) if py_spec else None
        if prefix is None or not _inside(prefix, workspace):
            return _external_refusal(rendered, prefix or (py_spec or "external python"), workspace)
        return None
    active = env.get("VIRTUAL_ENV") or env.get("CONDA_PREFIX")
    target = _resolved_dir(active, effective_cwd) if active else _resolved_dir(".venv", effective_cwd)
    return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)


def _manager_decision(
    rendered: str,
    manager: str,
    args: Sequence[str],
    workspace: Path,
    *,
    allow_write: bool,
    cwd: Path,
    env: Mapping[str, str],
) -> str | None:
    if manager == "pipx":
        action, rest = _first_subcommand(args)
        if action not in ("install", "inject", "uninstall", "uninstall-all", "upgrade", "upgrade-all"):
            return None
        if _has_flag(rest, ("--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        target = _resolved_dir(env.get("PIPX_HOME") or (Path.home() / ".local/pipx"), cwd)
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    if manager in ("conda", "mamba", "micromamba"):
        action, rest = _first_subcommand(args, ("-n", "--name", "-p", "--prefix", "-c", "--channel"))
        if action not in ("install", "remove", "uninstall", "update", "upgrade", "create"):
            return None
        if _has_flag(rest, ("--dry-run", "-d", "--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        has_prefix, raw_prefix = _option_value(args, ("-p", "--prefix"))
        if has_prefix and raw_prefix:
            target = _resolved_dir(raw_prefix, cwd)
            return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)
        has_name, env_name = _option_value(args, ("-n", "--name"))
        if has_name:
            return _external_refusal(rendered, f"named conda environment `{env_name or ''}`", workspace)
        active = env.get("CONDA_PREFIX")
        target = _resolved_dir(active, cwd) if active else Path("/opt/conda")
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    if manager == "poetry":
        has_dir, custom_dir = _option_value(args, ("-C", "--directory"))
        effective_cwd = _resolved_dir(custom_dir, cwd) if has_dir and custom_dir else cwd
        action, rest = _first_subcommand(args, ("-C", "--directory"))
        if action not in ("install", "add", "remove", "update"):
            return None
        if _has_flag(rest, ("--dry-run", "--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        if env.get("VIRTUAL_ENV"):
            target = _resolved_dir(env["VIRTUAL_ENV"], effective_cwd)
        elif (effective_cwd / ".venv").exists() or env.get(
            "POETRY_VIRTUALENVS_IN_PROJECT", ""
        ).strip().lower() in _TRUTHY:
            target = _resolved_dir(".venv", effective_cwd)
        else:
            target = _resolved_dir(
                env.get("POETRY_VIRTUALENVS_PATH") or (Path.home() / ".cache/pypoetry/virtualenvs"), effective_cwd
            )
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    if manager == "pdm":
        has_dir, custom_dir = _option_value(args, ("-p", "--project"))
        effective_cwd = _resolved_dir(custom_dir, cwd) if has_dir and custom_dir else cwd
        action, rest = _first_subcommand(args, ("-p", "--project", "--venv"))
        if action not in ("install", "add", "remove", "update", "sync"):
            return None
        if _has_flag(rest, ("--dry-run", "--check", "--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        if env.get("VIRTUAL_ENV") and env.get("PDM_IGNORE_ACTIVE_VENV", "").strip().lower() not in _TRUTHY:
            target = _resolved_dir(env["VIRTUAL_ENV"], effective_cwd)
        else:
            target = _resolved_dir(".venv", effective_cwd)
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    if manager == "pipenv":
        action, rest = _first_subcommand(args, ("--python",))
        if action not in ("install", "uninstall", "sync", "update"):
            return None
        if _has_flag(rest, ("--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        if env.get("VIRTUAL_ENV"):
            target = _resolved_dir(env["VIRTUAL_ENV"], cwd)
        elif (cwd / ".venv").exists() or env.get("PIPENV_VENV_IN_PROJECT", "").strip().lower() in _TRUTHY:
            target = _resolved_dir(".venv", cwd)
        else:
            target = _resolved_dir(env.get("WORKON_HOME") or (Path.home() / ".local/share/virtualenvs"), cwd)
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    if manager in ("npm", "pnpm", "yarn", "bun"):
        return _node_decision(rendered, manager, args, workspace, allow_write=allow_write, cwd=cwd, env=env)

    if manager == "cargo":
        action, rest = _first_subcommand(args, ("--root", "--target-dir"))
        if action not in ("install", "uninstall"):
            return None
        if _has_flag(rest, ("--list", "--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        has_root, raw_root = _option_value(args, ("--root",))
        target = _resolved_dir(
            raw_root
            if has_root and raw_root
            else env.get("CARGO_INSTALL_ROOT") or env.get("CARGO_HOME") or (Path.home() / ".cargo"),
            cwd,
        )
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    if manager == "gem":
        action, rest = _first_subcommand(args, ("-i", "--install-dir", "-n", "--bindir"))
        if action not in ("install", "uninstall"):
            return None
        if _has_flag(rest, ("--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        has_dir, raw_dir = _option_value(args, ("-i", "--install-dir"))
        target = _resolved_dir(raw_dir if has_dir and raw_dir else env.get("GEM_HOME") or "/usr/lib/ruby/gems", cwd)
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    if manager == "go":
        action, rest = _first_subcommand(args)
        if action != "install" or _has_flag(rest, ("-n", "--help", "-h")):
            return None
        if not allow_write:
            return _read_only_refusal(rendered, workspace)
        gobin = env.get("GOBIN")
        gopath = (env.get("GOPATH") or "").split(os.pathsep)[0]
        target = _resolved_dir(gobin or gopath or (Path.home() / "go"), cwd)
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)

    return None


def _node_decision(
    rendered: str,
    manager: str,
    args: Sequence[str],
    workspace: Path,
    *,
    allow_write: bool,
    cwd: Path,
    env: Mapping[str, str],
) -> str | None:
    if _has_flag(args, ("--dry-run", "--help", "-h", "-v", "--version")):
        return None
    value_flags = ("--prefix", "-C", "--dir", "--cwd", "--location")
    action, rest = _first_subcommand(args, value_flags)
    is_yarn_global = manager == "yarn" and action == "global"
    if is_yarn_global:
        sub, _ = _first_subcommand(rest, value_flags)
        mutating = sub in ("add", "remove", "upgrade")
    elif manager == "yarn" and action is None:
        mutating = True  # bare `yarn` runs `yarn install`
    else:
        mutating = action in (
            "install",
            "i",
            "add",
            "ci",
            "clean-install",
            "uninstall",
            "remove",
            "rm",
            "un",
            "unlink",
            "link",
            "update",
            "up",
        )
    if not mutating:
        return None
    if not allow_write:
        return _read_only_refusal(rendered, workspace)
    _, location = _option_value(args, ("--location",))
    if (
        is_yarn_global
        or _has_flag(args, ("-g", "--global"))
        or location == "global"
        or env.get("npm_config_global", "").strip().lower() in _TRUTHY
        or env.get("NPM_CONFIG_GLOBAL", "").strip().lower() in _TRUTHY
    ):
        prefix_raw = (
            env.get("NPM_CONFIG_PREFIX")
            or env.get("npm_config_prefix")
            or (env.get("BUN_INSTALL") if manager == "bun" else None)
            or "/usr/local"
        )
        target = _resolved_dir(prefix_raw, cwd)
        return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)
    has_dir, raw_dir = _option_value(args, ("--prefix", "-C", "--dir", "--cwd"))
    target = _resolved_dir(raw_dir, cwd) if has_dir and raw_dir else cwd.resolve()
    return None if _inside(target, workspace) else _external_refusal(rendered, target, workspace)


def _unwrap_wrappers(words: Sequence[str], env: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
    """Strip leading ``VAR=val``, ``env``, ``command``, ``nohup``, ``nice`` and ``timeout`` prefixes."""
    effective_env = dict(env)
    index = 0
    while index < len(words):
        word = words[index]
        if _ASSIGNMENT.match(word):
            key, value = word.split("=", 1)
            effective_env[key] = value
            index += 1
            continue
        name = Path(word).name
        if name == "env":
            index += 1
            while index < len(words):
                opt = words[index]
                if opt == "--":
                    index += 1
                    break
                if opt in ("-i", "--ignore-environment", "-0", "--null"):
                    if opt in ("-i", "--ignore-environment"):
                        effective_env = {"PATH": effective_env.get("PATH", "")}
                    index += 1
                    continue
                if opt in ("-u", "--unset", "-C", "--chdir", "-S", "--split-string") and index + 1 < len(words):
                    if opt in ("-u", "--unset"):
                        effective_env.pop(words[index + 1], None)
                    index += 2
                    continue
                if _ASSIGNMENT.match(opt):
                    key, value = opt.split("=", 1)
                    effective_env[key] = value
                    index += 1
                    continue
                if opt.startswith("-"):
                    index += 1
                    continue
                break
            continue
        if name in ("command", "nohup", "time"):
            index += 1
            while index < len(words) and words[index].startswith("-"):
                if name == "command" and words[index] in ("-v", "-V"):
                    return [], effective_env  # `command -v pip` only inspects PATH
                index += 1
            continue
        if name == "nice":
            index += 1
            if index < len(words) and words[index] in ("-n", "--adjustment") and index + 1 < len(words):
                index += 2
            elif index < len(words) and words[index].startswith("-"):
                index += 1
            continue
        if name == "timeout":
            index += 1
            while index < len(words) and words[index].startswith("-"):
                if words[index] in ("-k", "--kill-after", "-s", "--signal") and index + 1 < len(words):
                    index += 2
                else:
                    index += 1
            if index < len(words):
                index += 1  # duration
            continue
        break
    return list(words[index:]), effective_env


def argv_reason(
    argv: Sequence[str],
    workspace: str | Path,
    *,
    allow_write: bool,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    _depth: int = 0,
) -> str | None:
    """Why ``argv`` is refused for a stage working in ``workspace``; ``None`` when permitted."""
    if not argv or _depth > 4:
        return None
    root = Path(workspace).resolve()
    current_cwd = Path(cwd).resolve() if cwd is not None else root
    base_env = os.environ if env is None else env
    words, effective_env = _unwrap_wrappers(argv, base_env)
    if not words:
        return None
    rendered = shlex.join(words)
    prog = words[0]
    name = Path(prog).name
    rest = words[1:]

    if name in _SHELLS:
        index = 0
        while index < len(rest):
            opt = rest[index]
            if opt == "--":
                break
            if opt == "-c" or (opt.startswith("-") and not opt.startswith("--") and "c" in opt[1:]):
                if index + 1 < len(rest):
                    return reason(
                        rest[index + 1],
                        root,
                        allow_write=allow_write,
                        cwd=current_cwd,
                        env=effective_env,
                        _depth=_depth + 1,
                    )
                return None
            index += 1
        return None

    if _PIP_NAME.match(name):
        return _pip_decision(rendered, prog, rest, root, allow_write=allow_write, cwd=current_cwd, env=effective_env)

    if _PYTHON_NAME.match(name):
        # Scan Python interpreter flags up to `-m <module>`, `-c <code>`, or `<script.py>`.
        py_index = 0
        while py_index < len(rest):
            token = rest[py_index]
            if token == "-m" and py_index + 1 < len(rest):
                module = rest[py_index + 1]
                mod_args = rest[py_index + 2 :]
                if module == "pip" or module.startswith("pip."):
                    return _pip_decision(
                        rendered, prog, mod_args, root, allow_write=allow_write, cwd=current_cwd, env=effective_env
                    )
                if module == "uv":
                    return _uv_decision(
                        rendered, mod_args, root, allow_write=allow_write, cwd=current_cwd, env=effective_env
                    )
                if module in ("pipx", "poetry", "pdm", "pipenv"):
                    return _manager_decision(
                        rendered, module, mod_args, root, allow_write=allow_write, cwd=current_cwd, env=effective_env
                    )
                return None
            if token.startswith("-m") and len(token) > 2:
                module = token[2:]
                if module == "pip" or module.startswith("pip."):
                    return _pip_decision(
                        rendered,
                        prog,
                        rest[py_index + 1 :],
                        root,
                        allow_write=allow_write,
                        cwd=current_cwd,
                        env=effective_env,
                    )
                return None
            if token in ("-c", "-"):
                return None
            if token in ("-W", "-X", "--check-hash-based-pycs") and py_index + 1 < len(rest):
                py_index += 2
                continue
            if token.startswith("-"):
                py_index += 1
                continue
            # Script invocation: check `python setup.py install|develop`.
            if Path(token).name == "setup.py":
                setup_cmd, setup_rest = _first_subcommand(rest[py_index + 1 :])
                if setup_cmd in ("install", "develop") and not _has_flag(setup_rest, ("--dry-run", "-n", "--help")):
                    return _pip_decision(
                        rendered,
                        prog,
                        ["install", *rest[py_index + 1 :]],
                        root,
                        allow_write=allow_write,
                        cwd=current_cwd,
                        env=effective_env,
                    )
            return None
        return None

    if name == "uv":
        return _uv_decision(rendered, rest, root, allow_write=allow_write, cwd=current_cwd, env=effective_env)

    if name in (
        "pipx",
        "conda",
        "mamba",
        "micromamba",
        "poetry",
        "pdm",
        "pipenv",
        "npm",
        "pnpm",
        "yarn",
        "bun",
        "cargo",
        "gem",
        "go",
    ):
        return _manager_decision(
            rendered, name, rest, root, allow_write=allow_write, cwd=current_cwd, env=effective_env
        )

    return None


def _strip_comments_and_newlines(command: str) -> str:
    out: list[str] = []
    quote: str | None = None
    in_comment = False
    escaped = False
    for char in command:
        if in_comment:
            if char == "\n":
                in_comment = False
                out.append(" ; ")
            continue
        if escaped:
            out.append(char)
            escaped = False
            continue
        if char == "\\" and quote != "'":
            out.append(char)
            escaped = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            out.append(char)
            continue
        if char in ("'", '"'):
            quote = char
            out.append(char)
            continue
        if char == "#" and (not out or out[-1].isspace() or out[-1] in ";&|()"):
            in_comment = True
            continue
        if char == "\n":
            out.append(" ; ")
            continue
        out.append(char)
    return "".join(out)


def _split_segments(command: str) -> list[tuple[list[str], str]]:
    normalized = _strip_comments_and_newlines(command)
    lexer = shlex.shlex(normalized, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    segments: list[tuple[list[str], str]] = []
    current: list[str] = []
    for token in lexer:
        if set(token) <= set(";&|()"):
            if current:
                segments.append((current, token))
                current = []
            continue
        if token in ("then", "do", "else", "elif", "fi", "done", "{", "}") and not current:
            continue
        if re.match(r"^\d*(?:>>?|<<?|[<>]&).*$", token):
            continue
        current.append(token)
    if current:
        segments.append((current, ""))
    return segments


def reason(
    command: str,
    workspace: str | Path,
    *,
    allow_write: bool,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    _depth: int = 0,
) -> str | None:
    """Why shell ``command`` is refused for a stage working in ``workspace``; ``None`` when permitted."""
    if not isinstance(command, str) or not command.strip() or _depth > 4:
        return None
    root = Path(workspace).resolve()
    current_cwd = Path(cwd).resolve() if cwd is not None else root
    current_env = dict(os.environ if env is None else env)
    try:
        segments = _split_segments(command)
    except ValueError:
        return None

    for words, separator in segments:
        if not words:
            continue
        # Track standalone shell assignments (`VIRTUAL_ENV=...` or `export VIRTUAL_ENV=...`).
        if all(_ASSIGNMENT.match(word) for word in words):
            for word in words:
                key, value = word.split("=", 1)
                current_env[key] = value
            continue
        if words[0] == "export" and len(words) > 1:
            for word in words[1:]:
                if _ASSIGNMENT.match(word):
                    key, value = word.split("=", 1)
                    current_env[key] = value
            continue
        if words[0] == "cd" and "|" not in separator:
            target_arg = next((w for w in words[1:] if not w.startswith("-")), None)
            if target_arg:
                current_cwd = _resolved_dir(target_arg, current_cwd)
            continue
        if words[0] in ("source", ".") and len(words) >= 2 and "|" not in separator:
            activate = _lexical_target(words[1], current_cwd)
            if activate.name == "activate" and activate.parent.name in ("bin", "Scripts"):
                venv_dir = _executable_prefix(activate)
                current_env["VIRTUAL_ENV"] = str(venv_dir)
                current_env["PATH"] = f"{venv_dir / activate.parent.name}{os.pathsep}{current_env.get('PATH', '')}"
            continue
        refusal = argv_reason(words, root, allow_write=allow_write, cwd=current_cwd, env=current_env, _depth=_depth)
        if refusal is not None:
            return refusal
    return None


def _owned_private_dir(path: Path) -> bool:
    try:
        path.mkdir(mode=0o700, exist_ok=True)
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            return False
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            return False
        if (info.st_mode & 0o777) != 0o700:
            path.chmod(0o700)
        return True
    except OSError:
        return False


def ensure_shim_dir(
    run_dir: str | Path | None, workspace: str | Path, *, allow_write: bool, root: str | Path | None = None
) -> Path | None:
    """Create a private user-owned directory of installer shims bound to ``workspace`` and ``allow_write``."""
    del run_dir
    resolved_workspace = str(Path(workspace).resolve())
    mode = "write" if allow_write else "read-only"
    spec = {"workspace": resolved_workspace, "allow_write": bool(allow_write), "script": str(Path(__file__).resolve())}
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    base = Path(root) if root is not None else Path(tempfile.gettempdir()) / f"autocode-install-shims-{uid}"
    folder = base / f"{mode}-{digest}"
    if not (_owned_private_dir(base) and _owned_private_dir(folder)):
        return None
    guard_path = folder / "guard.json"
    encoded = json.dumps(spec, separators=(",", ":"))
    if not guard_path.is_file() or guard_path.read_text(encoding="utf-8") != encoded:
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".guard-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
            os.replace(tmp, guard_path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    wrapper = (
        f"#!{sys.executable} -I\n"
        "import importlib.util, json, os, pathlib, sys\n"
        "here = pathlib.Path(__file__).resolve().parent\n"
        "cfg = json.loads((here / 'guard.json').read_text(encoding='utf-8'))\n"
        "spec = importlib.util.spec_from_file_location('install_scope', cfg['script'])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "raise SystemExit(mod.run_shim(here, pathlib.Path(sys.argv[0]).name, sys.argv[1:], cfg))\n"
    )
    for command_name in SHIM_COMMANDS:
        shim = folder / command_name
        if not shim.is_file() or shim.read_text(encoding="utf-8") != wrapper:
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{command_name}-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(wrapper)
                os.chmod(tmp, 0o755)
                os.replace(tmp, shim)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
    return folder


def shim_environment(
    env: Mapping[str, str], run_dir: str | Path | None, workspace: str | Path, *, allow_write: bool
) -> dict[str, str]:
    """Return a copy of ``env`` with the stage's installer guard prepended to ``PATH``."""
    result = dict(env)
    folder = ensure_shim_dir(run_dir, workspace, allow_write=allow_write)
    if folder is None:
        return result
    shim_dir = str(folder)
    entries = [part for part in result.get("PATH", "").split(os.pathsep) if part and part != shim_dir]
    result["PATH"] = os.pathsep.join([shim_dir, *entries]) if entries else shim_dir
    return result


def run_shim(shim_dir: Path, prog: str, args: Sequence[str], cfg: Mapping[str, object]) -> int:
    """Execute or refuse a bare installer call intercepted on ``PATH``."""
    clean_env = dict(os.environ)
    shim_resolved = shim_dir.resolve()
    kept_paths: list[str] = []
    for entry in clean_env.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        with contextlib.suppress(OSError, RuntimeError):
            if Path(entry).resolve() == shim_resolved:
                continue
        kept_paths.append(entry)
    clean_env["PATH"] = os.pathsep.join(kept_paths)
    workspace = str(cfg.get("workspace") or "")
    allow_write = bool(cfg.get("allow_write"))
    cwd = Path.cwd()
    refusal = argv_reason([prog, *args], workspace, allow_write=allow_write, cwd=cwd, env=clean_env)
    if refusal is not None:
        sys.stderr.write(refusal + "\n")
        return 2
    target = _resolve_executable(prog, cwd, clean_env)
    if target is None:
        sys.stderr.write(f"{prog}: command not found\n")
        return 127
    os.execve(str(target), [str(target), *args], clean_env)
    return 127
