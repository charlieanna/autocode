"""The engine a new run takes from the accounts this machine has connected (#2049).

A person may hold any mix of subscriptions and API keys: a Claude subscription in
Claude Code, a ChatGPT login in Codex, a Google sign-in in Gemini CLI, and every other account or
API key (Z.ai, MiMo, OpenAI, Anthropic) in OpenCode or Kilo. Those five are the backends AutoCode
offers (owner decisions 2026-10-30 and 2026-11-25); the AutoCode direct API-key connection is retired and is never chosen
here, though a run that names ``--provider autocode`` still runs on it. Without this module a run that names no engine runs OpenCode, and on a
machine without OpenCode it stops at "opencode is not on PATH" while a ready Claude
Code sits beside it; the person then has to learn ``--engine claude`` and type it on
every command.

``choose`` fills that one gap and nothing more: when no explicit choice exists, a signed-in
Claude Code, else a signed-in Codex, takes the run even beside an OpenCode with accounts (owner
decision 2026-12-02: the default stages run Opus and Sonnet, with GPT-6.2 Sol checking); without
either, OpenCode keeps the run when it is installed with an account, and otherwise the first
connected backend in ORDER takes it. It says why.
It never overrides a choice (a flag, ``AUTOCODE_PROVIDER``, ``default_provider`` in the
user's config, the project's ``engine``), never touches a saved run, launches no model
and reads no credential: each check is the backend's own login listing, the one
``autocode connections check`` runs. The order is the proposed answer to the
"default engine when several are logged in" row of #2054; a decision there changes
ORDER, not callers.

Layer: runtime helper over the provider facades. It imports nothing from the
controller, the CLI or the configuration module that calls it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_captured_process as captured
    from . import autocode_codex_settings as codex_settings
    from . import autocode_project_config as project_config
    from . import autocode_providers as providers
    from . import autocode_route_discovery as route_discovery
    from .providers import env_prep
except ImportError:
    import autocode_captured_process as captured
    import autocode_codex_settings as codex_settings
    import autocode_project_config as project_config
    import autocode_providers as providers
    import autocode_route_discovery as route_discovery
    from providers import env_prep

# (connection id, engine, provider, label) in the order a connected one is taken. Codex is
# an engine; the others run on the OpenCode facade engine as providers (#717, #2330).
ORDER = (
    ("claude", "opencode", "claude", "Claude Code"),
    ("codex", "codex", None, "Codex"),
    ("kilocode", "opencode", "kilocode", "Kilo"),
    ("agy", "opencode", "agy", "Antigravity CLI"),
    ("gemini", "opencode", "gemini", "Gemini CLI"),
)
LABELS = {"opencode": "OpenCode", **{name: label for name, _engine, _provider, label in ORDER}}
ENGINES = ("claude", "codex", "opencode", "kilocode", "agy", "gemini")
CONNECTED = frozenset({"credentials_present"})
EXECUTABLES = {"claude": "claude", "codex": "codex", "kilocode": "kilo", "agy": "agy", "gemini": "gemini"}
# The subscriptions a new run takes before an installed OpenCode (owner decision 2026-12-02), in this order.
SUBSCRIPTIONS_FIRST = ("claude", "codex")
# ``off`` keeps an installed OpenCode ahead of them on this host. The test suites set it (tests/__init__.py, the
# scenario driver's fake runs): their fixture OpenCode stands in for the run's tool, and a real Claude Code or
# Codex signed in on the developer's machine must never be handed a fixture run.
OFF_SWITCH = "AUTOCODE_SUBSCRIPTION_FIRST"
_ANOTHER = "pass --engine or --provider, or set default_provider in ~/.config/autocode/config.toml, to choose another"


CHECK_TIMEOUT = env_prep.CONNECTION_TIMEOUT_SECONDS


def _run(command, cwd=None):
    try:
        return captured.run_metadata(command, cwd=cwd, timeout=CHECK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return captured.run_metadata(command, cwd=cwd, timeout=CHECK_TIMEOUT * env_prep.LISTING_RETRY_FACTOR)


def explicit_choice(args) -> bool:
    """Whether the command line or the user's config already names the engine or provider.

    A ``--engine claude`` arrives as engine ``opencode`` + provider ``claude`` (role_transport
    .engine_provider), and a project's ``engine`` is applied to ``args`` before configuration,
    so a None engine and a None provider mean nobody chose.
    """
    if getattr(args, "engine", None) or getattr(args, "provider", None):
        return True
    try:
        return providers.default_choice()[1] != "built-in default"
    except (OSError, ValueError):
        # An unreadable user config is reported by the run itself; it is still a choice.
        return True


def apply(args, state: RunState, workspace=None, *, say=None) -> dict | None:
    """Route a new run that nobody routed, in place on ``args``, and say so once.

    For a run with saved settings, sessions or history nothing changes: it keeps its engine.
    Otherwise, when ``explicit_choice`` is false and ``choose`` names a backend, ``args.engine``
    and ``args.provider`` take that backend exactly as ``--engine``/``--provider`` would have set
    them, the choice is kept on ``args._connected_engine``, and one line names it.
    """
    started = bool(state.get("settings") or state.get("sessions") or state.get("history"))
    if started or getattr(args, "_connected_engine", None) is not None or explicit_choice(args):
        return getattr(args, "_connected_engine", None)
    chosen = choose(workspace=workspace)
    if chosen is None:
        return None
    args.engine, args.provider, args._connected_engine = chosen["engine"], chosen["provider"], chosen
    # A notice, not a result: stderr, so --json output and captured reports stay what they were.
    (say or _say)(f"Engine for this run: {chosen['label']}. {chosen['reason']}.")
    return chosen


def _say(line):
    print(line, file=sys.stderr, flush=True)


def choose(*, which=shutil.which, runner=_run, workspace=None, resolve=providers.resolve) -> dict | None:
    """The connected backend a new run takes when nothing chose one, or None to keep OpenCode.

    A signed-in Claude Code, then Codex (``SUBSCRIPTIONS_FIRST``), comes before an installed OpenCode;
    ``OFF_SWITCH`` set to ``off`` keeps OpenCode first.

    Returns ``{"id", "engine", "provider", "label", "reason", "skipped"}``: ``engine`` and
    ``provider`` as configuration takes them, ``reason`` one sentence for the person,
    ``skipped`` the backends looked at first and why each was passed over. None means the
    default stands: OpenCode is installed (its own checks then apply), or nothing is connected
    (the run's existing OpenCode refusal names what to install). An injected ``which`` and
    ``runner`` (doctor, tests) are the only things consulted; no host command runs then.
    """
    skipped: list[dict] = []
    checked: dict[str, str | None] = {}
    # "no engine is configured" read as a failure to agents and people who had run setup, which records
    # stage models but no default backend; this is a choice, not a fault (#4357).
    another = (
        "pass --engine or --provider, or set default_provider in ~/.config/autocode/config.toml, to choose another"
    )
    if os.environ.get(OFF_SWITCH, "").strip().lower() != "off":
        for name, engine, provider, label in ORDER:
            if name not in SUBSCRIPTIONS_FIRST:
                continue
            why = checked[name] = _not_connected(name, which, runner, workspace, resolve)
            if why is None:
                reason = f"{label} is connected and is used when no default_provider is set ("
                reason += (
                    "a Claude or ChatGPT subscription runs a new task before OpenCode"
                    if which("opencode")
                    else "OpenCode is not installed"
                )
                reason += f"); {another}"
                return {
                    "id": name,
                    "engine": engine,
                    "provider": provider,
                    "label": label,
                    "reason": reason,
                    "skipped": skipped,
                }
            skipped.append({"id": name, "label": label, "why": why})
    if which("opencode"):
        if not _opencode_has_no_account(runner):
            return None
        skipped.append(
            {"id": "opencode", "label": "OpenCode", "why": "opencode has no connected account (opencode auth login)"}
        )
    absent = "OpenCode has no connected account" if which("opencode") else "OpenCode is not installed"
    for name, engine, provider, label in ORDER:
        if name in checked:
            continue
        why = _not_connected(name, which, runner, workspace, resolve)
        if why is None:
            return {
                "id": name,
                "engine": engine,
                "provider": provider,
                "label": label,
                "reason": f"{label} is connected and is used when no default_provider is set ({absent}); {another}",
                "skipped": skipped,
            }
        skipped.append({"id": name, "label": label, "why": why})
    return None


def _opencode_has_no_account(runner) -> bool:
    """True only when ``opencode auth list`` answers, says ``0 credentials`` and lists no row at all.

    Any listed credential, an environment-variable row included, or a listing that fails or reads
    otherwise keeps OpenCode the default: passing it over is only for the plainly empty case (#2049).
    """
    try:
        result = runner(["opencode", "auth", "list"])
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", (result.stdout or "") + (result.stderr or ""))
    empty = re.search(r"\b0 credentials\b", output) is not None
    return empty and not re.search(r"^\s*[●•]\s+\S", output, re.MULTILINE)


def _not_connected(name, which, runner, workspace, resolve) -> str | None:
    """None when ``name`` is installed and signed in, else one short reason."""
    executable = EXECUTABLES.get(name)
    if executable and not which(executable):
        return f"{executable} is not on PATH"
    try:
        if name == "claude":
            facade = resolve("claude")
            facade.check_forbidden_environment(workspace=workspace)
            facade.login_check(workspace, run=None if runner is _run else runner)
            return None
        if name == "codex":
            status = runner(["codex", "login", "status"])
            if status.returncode != 0:
                return "codex is not logged in"
            # The run's own billing gate: a login it refuses is not a backend to choose.
            refusal = codex_settings.login_refusal((status.stdout or "") + (status.stderr or ""))
            return "codex is signed in on a route a run refuses" if refusal else None
        if name == "agy":
            facade = resolve("agy")
            facade.login_check(workspace, run=None if runner is _run else runner)
            return None
        if name == "gemini":
            facade = resolve("gemini")
            facade.login_check(workspace, run=None if runner is _run else runner)
            return None
        if name == "kilocode":
            facade = resolve("kilocode")
            if route_discovery.connected_accounts(facade, workspace, runner=None if runner is _run else runner):
                return None
            return "kilo has no connected account (kilo auth login)"
    except captured.ProcessError:
        raise
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        return str(error).splitlines()[0]
    return f"{name} is not a connected backend"


def _explicit_backend(target: str, origin: str, rows, *, named_reason: str) -> dict:
    if rows is None:
        return {"id": target, "label": LABELS.get(target, target), "reason": named_reason}
    selected = next((row for row in rows if row["id"] == target), None)
    if selected is not None and selected.get("connection_status") in CONNECTED:
        return {"id": target, "label": selected.get("label") or LABELS.get(target, target), "reason": named_reason}
    if selected is None:
        next_step = f"check the configured provider name in {origin}"
    elif selected.get("install_command"):
        next_step = f"install it with `{selected['install_command']}`, then sign in"
    else:
        login = next(
            (action["next_command"] for action in selected.get("actions", []) if action.get("id") == "login"),
            None,
        )
        next_step = (
            f"sign in with `autocode {' '.join(login)}`"
            if login
            else f"check {selected['label']} with `autocode connections check --provider {target}`"
        )
    return {
        "id": None,
        "label": None,
        "reason": f"{origin} selects {target}, but it is not connected; {next_step}",
        "configured_backend": target,
    }


def _choose_from_rows(rows) -> dict | None:
    by_id = {row["id"]: row for row in rows}
    opencode_row = by_id.get("opencode") or {}
    opencode_installed = opencode_row.get("connection_status") not in (None, "unavailable")
    if os.environ.get(OFF_SWITCH, "").strip().lower() != "off":
        for name, _engine, _provider, label in ORDER:
            if name not in SUBSCRIPTIONS_FIRST:
                continue
            if (by_id.get(name) or {}).get("connection_status") in CONNECTED:
                where = (
                    "a Claude or ChatGPT subscription runs a new task before OpenCode"
                    if opencode_installed
                    else "OpenCode is not installed"
                )
                return {
                    "id": name,
                    "label": by_id[name].get("label") or label,
                    "reason": f"{label} is connected and is used when no default_provider is set ({where}); {_ANOTHER}",
                }
    if opencode_row.get("connection_status") in CONNECTED:
        return {
            "id": "opencode",
            "label": opencode_row.get("label") or "OpenCode",
            "reason": "OpenCode is installed and signed in",
        }
    absent = "OpenCode has no connected account" if opencode_installed else "OpenCode is not installed"
    for name, _engine, _provider, label in ORDER:
        if (by_id.get(name) or {}).get("connection_status") in CONNECTED:
            return {
                "id": name,
                "label": by_id[name].get("label") or label,
                "reason": f"{label} is connected and is used when no default_provider is set ({absent}); {_ANOTHER}",
            }
    return None


def new_runs(workspace=".", *, rows=None, choose=None, raise_config_error=False) -> dict | None:
    """The backend a new run in ``workspace`` that names none takes, or None when none is connected (#4440).

    Evaluates in the runner's order:
    1. ``project_config.read(workspace)`` ``engine`` across ``ENGINES``;
    2. ``providers.default_choice()`` (``AUTOCODE_PROVIDER`` or ``default_provider`` in user config);
    3. ``SUBSCRIPTIONS_FIRST`` -> ``opencode`` -> remaining ``ORDER``, reusing already-probed ``rows`` when
       given (or ``choose`` when overridden) so ``setup`` and ``connections`` agree without probing twice.
    """
    if workspace is not None:
        try:
            engine = project_config.read(workspace).get("engine", (None, None))[0]
        except (OSError, ValueError):
            engine = None
        if isinstance(engine, str) and engine in ENGINES:
            return _explicit_backend(
                engine,
                "the project's engine setting",
                rows,
                named_reason="the project's engine setting names it",
            )
    try:
        default, origin = providers.default_choice()
    except (OSError, ValueError) as error:
        if raise_config_error:
            raise
        return {"id": None, "label": None, "reason": f"your AutoCode config could not be read: {error}"}
    if origin != "built-in default":
        return _explicit_backend(default, origin, rows, named_reason=f"named by {origin}")
    if rows is not None:
        return _choose_from_rows(rows)
    chosen = choose() if choose is not None else globals()["choose"](workspace=workspace)
    if chosen is None:
        return None
    label = chosen.get("label") or LABELS.get(chosen["id"], chosen["id"])
    return {"id": chosen["id"], "label": label, "reason": chosen.get("reason", "")}
