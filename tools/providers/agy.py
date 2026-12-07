"""Antigravity CLI (``agy``) as a built-in provider: every stage is one headless ``agy`` call.

``--provider agy`` selects this facade on the OpenCode engine, as a configured tool: bare model ids
(``gemini-4-neon``, ``gemini-4-carbon``, ``gemini-4-hydrogen``, etc.) from the signed-in account's
``agy models`` listing, paired with native ``--effort`` reasoning levels. It also runs single roles of
another run (``--role-transport tester=agy``) and acts as a second-vendor checker for Claude Code and
Codex runs. Each stage runs

    python -I providers/agy_stream.py --schema SCHEMA --raw RUN/...agy.jsonl --report REPORT -- \\
        agy --model M --effort E --input-format stream-json --output-format stream-json ...

with the stage prompt on standard input. The translator (``agy_stream``) wraps the prompt as a single
``stream-json`` user event, sanitizes empty-string ``enum`` entries in ``--json-schema`` for Gemini's
function-declaration validator, and writes Codex-shaped events so the stage's thread, usage, command
evidence and terminal row are read like a Codex stage's (``OUTPUT = "codex_events"``).

- Sessions: every stage starts a fresh Antigravity conversation (``SUPPORTS_SESSIONS = False``), so usage
  counts are strictly per-stage and the translator writes the report file atomically once the turn ends.
- Tools: ``--dangerously-skip-permissions`` so headless calls run, layered with a per-stage ``--settings``
  JSON policy written to the run directory: every stage denies MCP servers, git history commands, GitHub
  publishing commands (``autocode_publish_guard``) and global package installs; non-write stages also deny
  project package installs; read-only stages deny ``write_file(*)``; report-recovery stages deny all shell,
  file-write, web and MCP actions. Antigravity's permission engine evaluates ``Deny > Ask > Allow`` across
  all modes, including ``--dangerously-skip-permissions``.
- Login: signed-in Antigravity account (personal Google account or Google Cloud / Gemini Enterprise SSO).
  ``modelProvider = "gemini"`` (direct ``GEMINI_API_KEY`` billing) is refused because AutoCode withholds
  API keys from agents and runs built-in providers on signed-in accounts. ``login_check`` checks
  ``agy --version`` and ``agy models``, which verifies credentials without launching a model call.
- Models & reasoning effort: ``agy models`` publishes effort-suffixed slugs (``gemini-4-neon-high``).
  AutoCode normalizes them to base model names (``gemini-4-neon``) with per-model effort lists
  (``model_levels``), passing ``--model BASE --effort LEVEL`` at launch so stage choices, review effort
  ceilings, hard-plan escalation and verifier independence all operate on canonical model identities.
- Identity: the launch policy below (hashed), the resolved executable and ``agy --version``. A change
  pauses a saved run (``PAUSED_TRANSPORT_CHANGED``). Reviewer rule: a change to what the translator's
  rows mean bumps ``ADAPTER``.

Imports only lower-level helpers, never ``autocode_providers`` or anything above it.
"""

from __future__ import annotations

try:
    from .. import autocode_agent_env as agent_env
    from .. import autocode_prompts as prompts
    from .. import autocode_publish_guard as publish_guard
    from .. import autocode_tool_handoff as tool_handoff
except ImportError:
    import autocode_agent_env as agent_env
    import autocode_prompts as prompts
    import autocode_publish_guard as publish_guard
    import autocode_tool_handoff as tool_handoff

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

try:
    from . import agy_stream, env_prep, install_scope
except ImportError:  # Script-style execution from tools/.
    from providers import agy_stream, env_prep, install_scope


CONFIGURED = True
NAME = "agy"
LABEL = "Antigravity CLI"
OUTPUT = "codex_events"
SUPPORTS_SESSIONS = False
RESUME_ACROSS_STAGES = False
PROMPT_MODE = "stdin"
SUPPORTS_REPORT_RECOVERY = True
ADAPTER = "agy-stream-1"
NEON, CARBON, HYDROGEN = "gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"
LISTED_MODELS = [NEON, CARBON, HYDROGEN]
EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
_EFFORT_RANK = {level: index for index, level in enumerate(EFFORTS)}
DEFAULT_LEVELS: dict[str, list[str]] = {
    NEON: ["low", "medium", "high", "xhigh"],
    CARBON: ["low", "medium", "high"],
    HYDROGEN: ["low", "medium", "high", "xhigh"],
}
# Verifiers differ from producers: Hydrogen drafts and builds, Neon reviews, tests and completes.
DEFAULT_MODELS = {
    "requirements": HYDROGEN,
    "planner": HYDROGEN,
    "plan_reviewer": NEON,
    "builder": HYDROGEN,
    "tester": NEON,
    "completion": NEON,
    "task_planner": NEON,
}
DEFAULT_REASONING_EFFORTS = {role: "medium" for role in DEFAULT_MODELS}
BUILDER_RETRY = {"strong_model": CARBON, "strong_effort": "high", "checker_model": NEON}
CHECKING_ROLES = ("plan_reviewer", "tester", "completion")
# Multi-model routers/orchestrators switch models within one turn, so verifier independence cannot verify them.
_EXCLUDED_PREFIXES = ("gemini-pro-orchestrator", "auto")
_GEMINI_MODEL = re.compile(r"^gemini-(\d+(?:\.\d+)*)-([a-z0-9._-]+)$")
_TIER_RANK = {"neon": 5, "ultra": 4, "carbon": 4, "pro": 3, "argon": 3, "hydrogen": 2, "flash": 1, "lite": 0}
DENY_GIT = (
    "git commit",
    "git push",
    "git checkout",
    "git reset",
    "git stash",
    "git branch",
    "git rebase",
    "git merge",
)
DENY_INSTALL_GLOBAL = (
    "pip install --user",
    "pip3 install --user",
    "uv tool install",
    "pipx install",
    "npm install -g",
    "npm i -g",
    "pnpm add -g",
    "yarn global add",
    "bun add -g",
)
DENY_INSTALL_READONLY = (
    "pip install",
    "pip3 install",
    "python -m pip install",
    "python3 -m pip install",
    "uv pip install",
    "uv sync",
    "uv add",
    "poetry install",
    "poetry add",
    "conda install",
    "npm install",
    "npm ci",
    "pnpm install",
    "pnpm add",
    "yarn add",
    "cargo install",
    "gem install",
    "go install",
)
BASE_FLAGS = (
    "--disable-slash-commands",
    "--dangerously-skip-permissions",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
)
REMOVED_ENV = ("AGY_LOG_FILE",)
POLICY = {
    "base_flags": BASE_FLAGS,
    "deny_git": DENY_GIT,
    "deny_publish": publish_guard.COMMANDS,
    "deny_install_global": DENY_INSTALL_GLOBAL,
    "deny_install_readonly": DENY_INSTALL_READONLY,
    "deny_mcp": "mcp(*)",
    "install_scope": "install-scope-1",
    "removed_env": REMOVED_ENV,
}
STREAM = Path(__file__).with_name("agy_stream.py")
# Shared recovery modules match `<LABEL> final message is not a JSON report; inspect the saved raw events`
# via autocode_util.is_format_rejection.
FORMAT_REJECTION = f"{LABEL} final message is not a JSON report; inspect the saved raw events"
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_VERSION = re.compile(r"\s*(\d+\.\d+\.\d+)\b")
_EFFORT_SUFFIX = re.compile(r"^(.+)-(low|medium|high|xhigh|max)$")
_SIGN_IN = re.compile(r"(?i)please sign in|authentication required|not authenticated|unauthenticated")
_LOGIN = "run `agy` in a terminal to sign in"
INSTALL_COMMAND = "curl -fsSL https://antigravity.google/cli/install.sh | bash"
NOT_ON_PATH = (
    f"agy is not on PATH; no provider request was launched. Install Antigravity CLI with `{INSTALL_COMMAND}`, "
    "then run `agy` once to sign in"
)


def parse_version(text: str) -> str | None:
    match = _VERSION.match(text) if isinstance(text, str) else None
    return match.group(1) if match else None


def parse_models(text: str) -> dict[str, list[str]]:
    """Parse ``agy models`` stdout into ``{base_model: [ordered_efforts]}``.

    Effort-suffixed slugs (``gemini-4-neon-high``) collapse into their canonical base model
    (``gemini-4-neon``) with the account's offered effort list. Multi-model orchestrators/routers
    are omitted because verifier independence requires knowing which model ran.
    """
    grouped: dict[str, set[str]] = {}
    for raw_line in _ANSI.sub("", text or "").splitlines():
        # Strip spinner frames written with carriage returns before the first real model row.
        line = raw_line.rsplit("\r", 1)[-1].strip()
        if not line or line.startswith(("Error:", "Fetching ", "Usage:")):
            continue
        slug = line.split(None, 1)[0]
        if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]*$", slug):
            continue
        if slug.startswith(_EXCLUDED_PREFIXES):
            continue
        match = _EFFORT_SUFFIX.match(slug)
        if match:
            base, level = match.group(1), match.group(2)
            grouped.setdefault(base, set()).add(level)
        else:
            grouped.setdefault(slug, set())
    return {
        model: sorted(levels, key=lambda level: _EFFORT_RANK.get(level, len(EFFORTS)))
        for model, levels in grouped.items()
    }


def child_environment(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment Antigravity CLI runs in: the scrubbed agent environment."""
    base = agent_env.scrubbed(env_prep.snapshot_environment()) if env is None else dict(env)
    return {name: value for name, value in base.items() if name not in REMOVED_ENV}


def agy_home(env: Mapping[str, str]) -> Path:
    """Where Antigravity CLI keeps its settings: ``~/.gemini/antigravity-cli``."""
    root = env.get("HOME") or str(Path.home())
    return Path(root) / ".gemini" / "antigravity-cli"


def configured_model_provider(env: Mapping[str, str]) -> str | None:
    """The ``modelProvider`` in ``~/.gemini/antigravity-cli/settings.json``, or None."""
    settings = agy_home(env) / "settings.json"
    try:
        value = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    provider = value.get("modelProvider") if isinstance(value, dict) else None
    return provider.strip() if isinstance(provider, str) and provider.strip() else None


def check_forbidden_environment(env: Mapping[str, str] | None = None, *, workspace=None) -> None:
    """Refuse ``modelProvider = "gemini"`` (direct API-key billing) in Antigravity CLI's settings."""
    effective = child_environment(env)
    mode = configured_model_provider(effective)
    if mode == "gemini":
        raise RuntimeError(
            "Antigravity CLI is set to modelProvider='gemini', which bills a GEMINI_API_KEY per token; "
            "AutoCode runs Antigravity on your signed-in account. Remove modelProvider from "
            "~/.gemini/antigravity-cli/settings.json and run `agy` to sign in. No provider request was launched."
        )
    return None


def _probe(workspace, env) -> tuple[str, Callable[..., Any], dict[str, str], str | None]:
    cwd = str(workspace) if workspace is not None and Path(workspace).is_dir() else None
    effective = child_environment(env)
    executable = env_prep.resolve_executable("agy", effective, cwd=cwd, allow_default_path=env is None)
    if not executable:
        raise RuntimeError(NOT_ON_PATH)

    def call(command: list[str], timeout: int = 30, *, fresh: bool = False) -> Any:
        return env_prep.preflight_listing(
            command,
            effective,
            require_executable=env is not None,
            cwd=cwd,
            capture_output=True,
            text=True,
            fresh=fresh,
            timeout=timeout,
        )

    return executable, call, effective, cwd


def _version(executable: str, call: Callable[..., Any]) -> str:
    timeout = 15
    try:
        result = call([executable, "--version"], timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"agy version check timed out after {env_prep.listing_bounds(timeout)}; no agent was launched"
        ) from error
    except OSError as error:
        raise RuntimeError(f"agy version check cannot start: {error}; no agent was launched") from error
    if result.returncode:
        raise RuntimeError(f"agy version check failed (exit {result.returncode}); no agent was launched")
    text = ((result.stdout or "") or (result.stderr or "")).strip()
    return parse_version(text) or text


def _listing(executable: str, call: Callable[..., Any], *, fresh: bool = False) -> dict[str, list[str]]:
    """The account's available models and per-model effort levels from ``agy models``."""
    timeout = 30
    try:
        result = (
            call([executable, "models"], timeout=timeout, fresh=fresh)
            if fresh
            else call([executable, "models"], timeout=timeout)
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"agy model listing timed out after {env_prep.listing_bounds(timeout)}; no agent was launched"
        ) from error
    except OSError as error:
        raise RuntimeError(f"agy model listing cannot start: {error}; no agent was launched") from error
    combined = ((result.stderr or "") + "\n" + (result.stdout or "")).strip()
    if result.returncode:
        said = agy_stream.stderr_reason(combined)
        if _SIGN_IN.search(said):
            raise RuntimeError(
                f"Antigravity CLI is not signed in; {_LOGIN}, then resume. No provider request was launched."
            )
        raise RuntimeError(f"cannot list Antigravity models (exit {result.returncode}): {said or 'no reason given'}")
    models = parse_models(result.stdout or "")
    if not models:
        said = agy_stream.stderr_reason(combined)
        if _SIGN_IN.search(said):
            raise RuntimeError(
                f"Antigravity CLI is not signed in; {_LOGIN}, then resume. No provider request was launched."
            )
        raise RuntimeError("Antigravity CLI listed no usable models; no agent was launched")
    return models


def login_check(workspace=None, *, env: Mapping[str, str] | None = None, run=None) -> dict:
    """Antigravity CLI installed and signed in, verified via ``agy models`` without launching a model call.

    ``run`` is doctor's injected command runner (tests): when given, it is the only command runner called.
    Returns version, model names and per-model effort levels; never account email or project ids.
    """
    if run is None:
        executable, call, effective, _ = _probe(workspace, env)
    else:
        executable, effective = "agy", child_environment(env)

        def call(command, timeout=30):
            return run(command)

    version = _version(executable, call)
    check_forbidden_environment(effective, workspace=workspace)
    levels = _listing(executable, call)
    return {
        "executable": executable,
        "version": version,
        "loggedIn": True,
        "models": sorted(levels),
        "levels": levels,
    }


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def local_settings(workspace=None, *, env: Mapping[str, str] | None = None) -> dict:
    """The transport identity a saved run is checked against before every stage."""
    check_forbidden_environment(env, workspace=workspace)
    executable, call, _, _ = _probe(workspace, env)
    version = _version(executable, call)
    policy = json.dumps(POLICY, sort_keys=True, separators=(",", ":")).encode()
    return {
        "engine": NAME,
        "identity_version": 2,
        "adapter": ADAPTER,
        "launch_policy_sha256": _sha256(policy),
        "executable": executable,
        "version": version,
    }


def transport_drift(current, checkpoint) -> bool:
    return current != checkpoint


def model_levels(workspace=None, *, env=None, fresh: bool = False) -> dict[str, list[str]]:
    """``{model: [efforts]}`` offered by this Antigravity account, falling back to the catalogue defaults."""
    try:
        executable, call, _, _ = _probe(workspace, env)
        return _listing(executable, call, fresh=fresh)
    except RuntimeError:
        return {model: list(levels) for model, levels in DEFAULT_LEVELS.items()}


def available_models(workspace=None, *, env=None) -> set[str]:
    return set(model_levels(workspace, env=env))


def list_models(workspace=None, *, env=None) -> list[str]:
    return sorted(available_models(workspace, env=env))


def generation(model) -> tuple[int, ...] | None:
    """The generation a Gemini model's id names (``gemini-4-neon`` is (4,)), or None when it names none."""
    found = _GEMINI_MODEL.match(model if isinstance(model, str) else "")
    return tuple(int(part) for part in found.group(1).split(".")) if found else None


def _checker_rank(model: str) -> tuple[tuple[int, ...], int, bool]:
    found = _GEMINI_MODEL.match(model)
    if not found:
        return ((), -1, False)
    gen = tuple(int(part) for part in found.group(1).split("."))
    tail = found.group(2)
    tier_word = tail.split("-", 1)[0]
    tier = _TIER_RANK.get(tier_word, 1)
    return (gen, tier, "-preview" not in tail)


def checker_models(listed=None) -> dict[str, str]:
    """The Gemini checking model for second-vendor checks on an account listing ``listed``.

    Chooses only a Gemini model (never a partner Claude/GPT model on Antigravity) so second-vendor
    checks on Claude Code or Codex stay cross-vendor. Prefers the newest generation and strongest
    tier (``gemini-4-neon`` > ``gemini-4-carbon`` > ``gemini-4-hydrogen``).
    """
    candidates = [
        model
        for model in listed or ()
        if isinstance(model, str)
        and not model.startswith(_EXCLUDED_PREFIXES)
        and _GEMINI_MODEL.match(model)
        and "-tts" not in model
    ]
    if not candidates:
        return dict.fromkeys(CHECKING_ROLES, NEON)
    best = max(candidates, key=_checker_rank)
    return dict.fromkeys(CHECKING_ROLES, best)


def older_than_builder(model) -> bool:
    """Whether ``model`` is an older generation than the model Antigravity builds with by default."""
    mine, builder = generation(model), generation(DEFAULT_MODELS["builder"])
    return mine is not None and builder is not None and mine < builder


def _validate_entries(roles, available, levels_map) -> tuple[list[str], list[str]]:
    missing: list[str] = []
    bad_efforts: list[str] = []
    for entry in roles.values():
        model = entry["model"]
        if model not in available:
            hint = _EFFORT_SUFFIX.match(model)
            if hint and hint.group(1) in available:
                missing.append(f"{model} (use {hint.group(1)} with reasoning effort {hint.group(2)})")
            else:
                missing.append(model)
            continue
        effort = entry.get("reasoning_effort")
        if effort:
            allowed = levels_map.get(model) if levels_map is not None else EFFORTS
            if allowed is not None and allowed and effort not in allowed:
                bad_efforts.append(f"{model} takes {', '.join(allowed)}, not {effort}")
            elif effort not in EFFORTS:
                bad_efforts.append(f"{model} effort must be one of {', '.join(EFFORTS)}, not {effort}")
    return missing, bad_efforts


def check_models(roles, workspace=None, *, env=None, inventory=None) -> None:
    levels_map = None if inventory is not None else model_levels(workspace, env=env)
    available = inventory if inventory is not None else set(levels_map or ())
    for entry in roles.values():
        model = entry.get("model")
        if not isinstance(model, str) or not model.strip() or any(char.isspace() for char in model):
            raise RuntimeError("agy model names must be non-empty and contain no whitespace")
    missing, bad_efforts = _validate_entries(roles, available, levels_map)
    if missing and inventory is None:
        levels_map = model_levels(workspace, env=env, fresh=True)
        available = set(levels_map or ())
        missing, bad_efforts = _validate_entries(roles, available, levels_map)
        if missing:
            cwd = str(workspace) if workspace is not None and Path(workspace).is_dir() else None
            effective = child_environment(env)
            executable = env_prep.resolve_executable("agy", effective, cwd=cwd, allow_default_path=env is None)
            if executable:
                env_prep.forget([executable, "models"], effective, cwd=cwd, capture_output=True, text=True)
    if missing:
        raise RuntimeError(
            "Models unavailable in agy: "
            + ", ".join(sorted(set(missing)))
            + "; `autocode models --provider agy` lists what your Antigravity account offers"
        )
    if bad_efforts:
        raise RuntimeError("Unsupported agy reasoning effort: " + "; ".join(sorted(set(bad_efforts))))


def check_subscription_routes(roles, workspace=None, *, env=None) -> dict:
    """Every Antigravity role runs on the signed-in Antigravity account: check it."""
    check_forbidden_environment(env, workspace=workspace)
    return login_check(workspace, env=env)


def policy_settings(read_only: bool, *, allow_write: bool | None = None, report_recovery: bool = False) -> dict:
    """The per-session ``--settings`` object enforcing AutoCode's stage boundaries under ``agy``."""
    if allow_write is None:
        allow_write = not read_only
    if report_recovery:
        deny = ["write_file(*)", "command(*)", "mcp(*)", "read_url(*)", "execute_url(*)", "download_url(*)"]
    else:
        commands = [*DENY_GIT, *publish_guard.COMMANDS, *DENY_INSTALL_GLOBAL]
        if not allow_write:
            commands += list(DENY_INSTALL_READONLY)
        deny = ["mcp(*)", *(f"command({cmd})" for cmd in commands)]
        if read_only:
            deny.append("write_file(*)")
    return {
        "toolPermission": "always-proceed",
        "disableSlashCommands": True,
        "permissions": {"deny": deny},
    }


def _policy_file(run_dir, read_only: bool, *, allow_write: bool | None = None, report_recovery: bool = False) -> Path:
    if allow_write is None:
        allow_write = not read_only
    text = (
        json.dumps(
            policy_settings(read_only, allow_write=allow_write, report_recovery=report_recovery),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    folder = Path(run_dir) / "agy-policy"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    kind = (
        "report-recovery" if report_recovery else ("read-only" if read_only else ("write" if allow_write else "judge"))
    )
    path = folder / f"{kind}-{_sha256(text.encode())[:12]}.json"
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        handle, temporary = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(text)
            os.replace(temporary, path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise
    return path


def launch(
    role,
    workspace,
    run_dir,
    session,
    model,
    effort,
    allow_write,
    *,
    planning=False,
    report=None,
    schema=None,
    prompt_file=None,
    sandbox=None,
    env=None,
    report_recovery=False,
) -> tuple[list[str], dict, dict]:
    """The stage's argv (the translator wrapping ``agy``), its environment and its launch facts."""
    if not model:
        raise ValueError("agy needs a model; no provider request was launched")
    if effort and effort not in EFFORTS:
        raise ValueError(f"agy reasoning effort must be one of {', '.join(EFFORTS)}")
    sandbox = sandbox or ("workspace-write" if allow_write and not planning else "read-only")
    if report_recovery and (allow_write or sandbox != "read-only"):
        raise ValueError("agy report recovery requires a read-only stage")
    child = child_environment(env)
    executable = env_prep.resolve_executable("agy", child, cwd=str(workspace))
    if not executable:
        raise RuntimeError(NOT_ON_PATH)
    if not report_recovery:
        child = install_scope.shim_environment(child, run_dir, workspace, allow_write=bool(allow_write))
    policy = _policy_file(
        run_dir, sandbox == "read-only", allow_write=bool(allow_write), report_recovery=bool(report_recovery)
    )
    argv = [
        sys.executable,
        "-I",
        str(STREAM),
        *(["--schema", str(schema)] if schema else []),
        *(["--raw", str(Path(report).with_suffix(".agy.jsonl"))] if report else []),
        *(["--report", str(report)] if report else []),
        "--",
        executable,
        "--model",
        model,
        *(["--effort", effort] if effort else []),
        *BASE_FLAGS,
        "--settings",
        str(policy),
    ]
    return argv, child, {"provider": NAME, "sandbox": sandbox, "report": str(report or "")}


def prompt_for_schema(prompt, schema, events, *, sandbox=None) -> str:
    """The stage prompt with Antigravity's output contract before the handoff data; the schema is attached."""
    prompt = tool_handoff.with_capture_command(prompt)
    prompt = tool_handoff.with_stage_events_log(prompt, events)
    del schema
    contract = prompts.get("fragments/provider-agy/prompt-for-schema.md")
    if sandbox == "read-only":
        contract += "This stage runs read-only: do not create, edit, or patch repository or scratch files.\n"
    return prompt.replace("\nCURRENT HANDOFF DATA\n", "\n" + contract + "\nCURRENT HANDOFF DATA\n", 1)


def raw_events(path) -> list[dict]:
    rows: list[dict] = []
    file = Path(path)
    if not file.exists():
        return rows
    for line in file.read_text(errors="replace").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def normalized_events(rows) -> list[dict]:
    return [row for row in rows if isinstance(row, dict)]


def final_report(path, *, recover_wrapped=False, response_path=None) -> dict:
    """The JSON object Antigravity ended its stage with, from the ``structured_output`` item."""
    rows = raw_events(path)
    terminal = [row for row in rows if row.get("type") in ("turn.completed", "turn.failed")]
    if not terminal or terminal[-1].get("type") != "turn.completed":
        raise RuntimeError(
            "Antigravity CLI turn has no successful terminal result; preserve it without automatic retry"
        )
    texts = {
        str(row["item"].get("id")): row["item"]["text"]
        for row in rows
        if row.get("type") == "item.completed"
        and isinstance(row.get("item"), dict)
        and row["item"].get("type") == "agent_message"
        and isinstance(row["item"].get("text"), str)
    }
    text = texts.get(agy_stream.REPORT_ITEM) or texts.get(agy_stream.RESULT_TEXT_ITEM) or ""
    if response_path is not None:
        Path(response_path).write_text(text)
    if agy_stream.REPORT_ITEM in texts:
        try:
            value = json.loads(texts[agy_stream.REPORT_ITEM])
        except ValueError as error:
            raise RuntimeError(FORMAT_REJECTION) from error
        if isinstance(value, dict):
            return value
    raise RuntimeError(FORMAT_REJECTION)


def incomplete_response(path) -> str | None:
    """Antigravity CLI reports no separate partial output-limit payload to retain."""
    return None
