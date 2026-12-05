"""`autocode doctor`: check this machine and a workspace before the first task.

Each check reports ok, missing (a required piece is absent), or warn (worth
knowing, not blocking), and the fix for anything not ok. It runs the same
commands AutoCode itself relies on: ``opencode --version`` (1.x or 2.x, as
providers/opencode.py enforces), ``codex login status`` (autocode_support),
``git``, for a configured default provider the check a run makes before
launching it, and the model list a new run checks its default routes against
(``opencode models``, as `autocode models` does; it can take up to a minute).
It never reads credentials. OpenCode 1.x and 2.x both count as a ready engine;
strict tool containment stays qualified only for OpenCode 1.18.33. ``--json``
prints the same checks as data for a client or coding agent.

Doctor passes only when the engine a new run uses is ready, resolved as the
runner resolves it (autocode_configure): ``--engine codex`` runs Codex; without
--engine, the ``engine`` the project's files set (#707) counts as that flag;
otherwise (no engine, or --engine opencode) the OpenCode engine runs the
provider AUTOCODE_PROVIDER or default_provider in ~/.config/autocode/config.toml
names, else the built-in OpenCode adapter. That provider must answer and offer every
role's default model. A ready Codex does not pass for a default that is not
ready; doctor names ``--engine codex``, the single-login route, as the
alternative (issue #67). ``--engine claude``, or a ``claude`` default provider, runs
Claude Code (the built-in claude provider, #717): ``claude`` must be on PATH and logged in
to a Claude subscription in the environment AutoCode gives its agents
(``claude auth status --json``; an API key, Bedrock or Vertex is refused, by the same
check a run makes, which also reads the project's ``.claude/settings.json``). Doctor checks
Claude Code only then, and never prints the account's email or organization.

When a new run launches built-in OpenCode stages (no engine, or --engine opencode, with the
built-in opencode provider), the ``containment`` check (#709) names the kernel boundary its
stages other than planning get on this machine, by the check run setup makes
(autocode_tool_containment.unavailable, ``opencode --version`` run in the workspace):
macOS Seatbelt or Linux bubblewrap and its version, then OpenCode exactly 1.18.33. Without
both, such a run is refused at setup unless it is started with --allow-uncontained-tools, so
the check warns; it never fails doctor. ``opencode --version`` runs once per doctor.

The ``session`` check fails when this host refuses every supervised stage, by the check each Linux
stage launch makes (autocode_session_boundary), after CLI startup attempts its capability drop.
If CAP_SYS_ADMIN or CAP_SYS_PTRACE remains available, it names the ordinary-user or manual-drop fallback.

The ``path`` check (#1761) warns, without failing doctor, when ``autocode`` is not on PATH, so
a new shell would answer ``command not found``, and names the virtual environment's ``bin``
directory to add or the ``pipx`` install that puts it there.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import asdict, dataclass
from pathlib import Path

try:
    from . import autocode_agent_clients as agent_clients
    from . import autocode_capability_startup as capability_startup
    from . import autocode_captured_process as captured
    from . import autocode_connected_engine as connected_engine
    from . import autocode_folder_adoption as folder_adoption
    from . import autocode_install_drift
    from . import autocode_scratch_projects as scratch_projects
    from . import autocode_second_vendor as second_vendor
    from . import autocode_session_boundary as session_boundary
    from . import autocode_storage_budget as storage_budget
    from . import autocode_tool_containment as tool_containment
    from . import autocode_util as util
except ImportError:  # direct-script mode has no package parent
    import autocode_agent_clients as agent_clients
    import autocode_capability_startup as capability_startup
    import autocode_captured_process as captured
    import autocode_connected_engine as connected_engine
    import autocode_folder_adoption as folder_adoption
    import autocode_install_drift
    import autocode_scratch_projects as scratch_projects
    import autocode_second_vendor as second_vendor
    import autocode_session_boundary as session_boundary
    import autocode_storage_budget as storage_budget
    import autocode_tool_containment as tool_containment
    import autocode_util as util

try:
    from . import autocode_providers, model_catalogue
    from .providers import codex_sandbox
    from .providers import command as command_provider
    from .providers import opencode as opencode_provider
except ImportError:
    import autocode_providers
    import model_catalogue
    from providers import codex_sandbox
    from providers import command as command_provider
    from providers import opencode as opencode_provider

OK, MISSING, WARN = "ok", "missing", "warn"

# How a person stops typing --engine on every task: the project's settings file, or, for Claude Code, the
# user's default provider (docs/cli.md, Project settings; docs/providers.md).
PROJECT_ENGINE = ', or once with engine = "codex" in the project\'s .autocode/config.toml'
CLAUDE_DEFAULT = (
    ', or once with engine = "claude" in the project\'s .autocode/config.toml '
    '(or default_provider = "claude" in ~/.config/autocode/config.toml for every project)'
)
ENGINES = ("opencode", "codex", "claude", "agy", "gemini")


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    try:
        return captured.run_metadata(cmd, cwd=cwd, timeout=20)
    except ModuleNotFoundError as error:
        if error.name != "psutil":
            raise
        return subprocess.CompletedProcess(cmd, 127, "", "psutil is unavailable; this check cannot run safely")
    except FileNotFoundError as error:
        return subprocess.CompletedProcess(cmd, 127, "", str(error))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, -1, "", f"{cmd[0]} did not answer within 20 s")


def python_check(version=sys.version_info) -> Check:
    found = f"{version[0]}.{version[1]}.{version[2]}"
    if tuple(version[:2]) >= (3, 11):
        return Check("python", OK, f"Python {found}")
    return Check(
        "python",
        MISSING,
        f"Python {found}; AutoCode needs 3.11 or newer",
        "install Python 3.11+ and reinstall AutoCode with it (pipx install --python python3.11 ...)",
    )


def psutil_check(runner=run) -> Check:
    try:
        import psutil  # noqa: F401
    except ImportError:
        return Check(
            "psutil",
            MISSING,
            "the psutil package is not importable from this Python",
            "reinstall AutoCode with pipx, or run it with the project's .venv/bin/python",
        )
    # The keeper ignores PYTHON* variables with -E. The -I bootstrap uses only
    # the standard library, so it does not need a separate psutil probe.
    try:
        probe = runner([sys.executable, "-E", "-c", "import psutil"], cwd=Path(__file__).resolve().parent)
    except (OSError, subprocess.TimeoutExpired):
        probe = None
    if probe is None or probe.returncode != 0:
        return Check(
            "psutil",
            MISSING,
            "psutil is not available to the process keeper's -E interpreter",
            "install psutil into a virtualenv's site-packages and use that interpreter, rather than relying on PYTHONPATH; "
            "reinstall AutoCode with pipx or use the project's .venv/bin/python",
        )
    return Check("psutil", OK, "psutil importable by the controller and the -E process keeper")


def git_check(which=shutil.which, runner=run) -> Check:
    if not which("git"):
        return Check("git", MISSING, "git is not on PATH", "install Git")
    return Check("git", OK, runner(["git", "--version"]).stdout.strip() or "git found")


def conformance_check(engine: str, version: str) -> Check:
    """The published conformance row for this installed version (#706), or untested."""
    try:
        from . import provider_matrix
    except ImportError:
        import provider_matrix
    try:
        row = provider_matrix.status_for(engine, version)
    except (OSError, ValueError) as error:
        return Check(
            f"conformance:{engine}",
            WARN,
            f"cannot read the conformance matrix: {error}",
            "see docs/providers.md#conformance-matrix",
        )
    if row is None:
        return Check(
            f"conformance:{engine}",
            WARN,
            f"{engine} {version} is untested against the offline conformance suite",
            "the tested versions are listed in docs/providers.md#conformance-matrix; a maintainer adds this one with "
            "tools/provider_conformance.py --fake",
        )
    return Check(
        f"conformance:{engine}",
        OK if row["result"] == "known-good" else WARN,
        f"{engine} {version}: {row['result']} (containment {row['containment']}, "
        f"visual {row['visual_profile']}, {row['date']})",
        "" if row["result"] == "known-good" else row["note"] or "",
    )


ALL_ENGINE_NAMES = ("opencode", "codex", "agy", "gemini")


def _run_parallel(tasks, *, concurrent: bool) -> list:
    if not concurrent or len(tasks) < 2:
        return [task() for task in tasks]
    allowance = 180 + captured.HELPER_RESERVE
    with captured.custody.group(timeout=allowance), ThreadPoolExecutor(max_workers=min(8, len(tasks))) as pool:
        pending = [pool.submit(copy_context().run, task) for task in tasks]
        return [future.result() for future in pending]


def engine_checks(
    which=shutil.which, runner=run, opencode_version=None, *, engines=None, concurrent: bool = False
) -> list[Check]:
    """``opencode_version`` is ``opencode --version``'s result when the caller already ran it."""
    selected = set(ALL_ENGINE_NAMES) if engines is None else set(engines)

    def _opencode() -> list[Check]:
        if "opencode" not in selected:
            return []
        if which("opencode"):
            version = (opencode_version or runner(["opencode", "--version"])).stdout.strip()
            parsed = opencode_provider.parse_opencode_version(version)
            rows = [
                Check("engine:opencode", OK, f"OpenCode {parsed}")
                if parsed
                else Check(
                    "engine:opencode",
                    MISSING,
                    f"OpenCode {version or '(no version)'}; AutoCode requires OpenCode 1.x or 2.x",
                    "install OpenCode 1.x or 2.x, then log in (docs/install.md)",
                )
            ]
            rows.append(conformance_check("opencode", parsed or version or "unknown"))
            return rows
        return [
            Check(
                "engine:opencode",
                MISSING,
                "opencode is not on PATH",
                "npm install -g opencode-ai@1, then log in (docs/install.md)",
            )
        ]

    def _codex() -> list[Check]:
        if "codex" not in selected:
            return []
        if which("codex"):
            login = runner(["codex", "login", "status"])
            codex_detail = "Codex, logged in"
            if login.returncode == 0 and tool_containment.seatbelt_available():
                codex_detail += f" ({tool_containment.SEATBELT_CODEX_LOOPBACK_NOTE})"
            return [
                Check("engine:codex", OK, codex_detail)
                if login.returncode == 0
                else Check("engine:codex", MISSING, "Codex found but not logged in", "run `codex login`"),
                codex_billing_check(),
            ]
        return [
            Check(
                "engine:codex",
                MISSING,
                "codex is not on PATH",
                "only for --engine codex: npm install -g @openai/codex, then `codex login`",
            )
        ]

    def _agy() -> list[Check]:
        if "agy" not in selected or not which("agy"):
            return []
        # Optional, so a missing Antigravity CLI adds no row; an installed one says whether it can run stages.
        return [agy_check(runner)]

    def _gemini() -> list[Check]:
        if "gemini" not in selected or not which("gemini"):
            return []
        # Optional, so a missing Gemini CLI adds no row; an installed one says whether it can run stages.
        return [gemini_check(runner)]

    checks: list[Check] = []
    for batch in _run_parallel([_opencode, _codex, _agy, _gemini], concurrent=concurrent):
        checks.extend(batch)
    return checks


AGY_FIX = "run `agy` in a terminal to sign in; docs/providers.md#antigravity-cli-provider"


def agy_check(runner=run) -> Check:
    """Antigravity CLI signed in, verified by ``agy models`` (no model call): a run on it, or a role moved
    to it with --role-transport, needs this."""
    try:
        account = autocode_providers.resolve("agy").login_check(None, run=None if runner is run else runner)
    except captured.ProcessError:
        raise
    except (OSError, RuntimeError, ValueError) as error:
        return Check("engine:agy", WARN, str(error), AGY_FIX)
    return Check("engine:agy", OK, f"Antigravity CLI {account['version']}, signed in")


GEMINI_FIX = "run `gemini` in a terminal and choose Sign in with Google; docs/providers.md#gemini-cli-provider"


def gemini_check(runner=run) -> Check:
    """Gemini CLI signed in with Google, by its own model listing (no model call): a run on it, or a role
    moved to it with --role-transport, needs this. A Workspace account without GOOGLE_CLOUD_PROJECT is named
    with the line that fixes it."""
    try:
        account = autocode_providers.resolve("gemini").login_check(None, run=None if runner is run else runner)
    except captured.ProcessError:
        raise
    except (OSError, RuntimeError, ValueError) as error:
        reason = str(error)
        fix = (
            'add `export GOOGLE_CLOUD_PROJECT="your-project-id"` to your shell profile, open a new terminal and run '
            "`gemini` once; docs/providers.md#gemini-cli-provider"
            if "GOOGLE_CLOUD_PROJECT" in reason
            else GEMINI_FIX
        )
        return Check("engine:gemini", WARN, reason, fix)
    return Check("engine:gemini", OK, f"Gemini CLI {account['version']}, signed in with Google")


def codex_billing_check(*, environ=None, config_path=None) -> Check:
    """The billing-route gate a Codex joint-planning run applies before any launch (#2055): ambient
    API-key or endpoint overrides, or another provider named in Codex's own config, pause with
    PAUSED_BILLING_ROUTE. Doctor names the exact command instead of letting the run discover it."""
    environ = os.environ if environ is None else environ
    if config_path is None:
        config_path = Path(environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "config.toml"
    ambient = [name for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL") if name in environ]
    overrides = []
    if config_path.is_file():
        try:
            config = tomllib.loads(config_path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            config = {}
        if config.get("model_provider") not in (None, "openai"):
            overrides.append(f"model_provider = {config['model_provider']!r}")
        if config.get("openai_base_url"):
            overrides.append(f"openai_base_url = {config['openai_base_url']!r}")
    if not ambient and not overrides:
        return Check("billing:codex", OK, "no API-key or endpoint override would reach a Codex run")
    gaps, fixes = [], []
    if ambient:
        gaps.append("this shell exports " + ", ".join(ambient))
        fixes.append("unset " + " ".join(ambient) + " (also remove them from the shell profile that sets them)")
    if overrides:
        gaps.append(f"{config_path} sets " + " and ".join(overrides))
        fixes.append(f"remove those lines from {config_path}")
    return Check(
        "billing:codex",
        MISSING,
        "; ".join(gaps) + "; a Codex joint-planning run pauses (PAUSED_BILLING_ROUTE) rather than bill another route",
        "; ".join(fixes)
        + "; to run on API keys instead, add them in OpenCode (`opencode auth login`) or Kilo (`kilo auth login`)",
    )


def codex_only(check: Check) -> Check:
    """``check`` as it stands for a new run that does not use the Codex engine (#4304).

    The billing route gate pauses only a run on Codex (autocode_configure.check_subscription), and a
    second-vendor stage never takes a Codex login the gate refuses (autocode_connections). For any other
    run the override is worth knowing, not a reason to call the host not ready: it is a warning, as a
    missing spare engine is not a failure (``passed``)."""
    if check.name != "billing:codex" or check.status != MISSING:
        return check
    return Check(
        check.name,
        WARN,
        check.detail.replace("a Codex joint-planning run pauses", "only a run on the Codex engine pauses", 1)
        + "; a new run here does not use Codex",
        check.fix,
    )


def default_provider() -> str:
    """The provider the OpenCode engine runs when no --provider is given (``autocode`` or
    ``autocode --engine opencode``): AUTOCODE_PROVIDER, then default_provider in
    ~/.config/autocode/config.toml, then the built-in ``opencode``. Any other name, ``codex``
    included, is a provider config, never the Codex engine. Raises ValueError or OSError
    when that setting cannot be read, as a run would.
    """
    return autocode_providers.default_name()


def provider_check(name: str, resolve=autocode_providers.resolve) -> Check:
    """A default provider other than the built-in OpenCode (docs/providers.md#add-a-tool) is
    ready when its config loads and its command answers: the check a run makes before launching it."""
    if name == autocode_providers.ENGINE_ONLY:
        # The bundled codex config runs single roles of another tool's run; a run refuses it as its provider.
        return Check(f"provider:{name}", MISSING, autocode_providers.CODEX_ENGINE, "use --engine codex for Codex")
    try:
        facade = resolve(name)
        settings = facade.local_settings()
        if name in ("gemini", "agy"):
            # Built in like claude, but a run on it needs its sign-in before the first stage.
            facade.login_check(None)
    except captured.ProcessError:
        raise
    except (OSError, RuntimeError, ValueError) as error:
        fix = GEMINI_FIX if name == "gemini" else AGY_FIX if name == "agy" else "see docs/providers.md#add-a-tool"
        return Check(f"provider:{name}", MISSING, str(error), fix)
    if not settings.get("config_path"):
        return Check(f"provider:{name}", OK, f"provider {name} is built in")
    return Check(f"provider:{name}", OK, f"provider {name} answers (configured in {settings.get('config_path')})")


# What connects a default OpenCode route's model, by its provider prefix (docs/install.md).
LOGINS = {
    "openai/": "connect OpenAI with a ChatGPT login or an API key (`opencode auth login`, choose OpenAI)",
    "zai-coding-plan/": "connect the Z.AI Coding Plan (`opencode auth login`, choose Z.AI Coding Plan, "
    "not the pay-per-token Z.AI)",
}


def route_check(name: str, workspace: Path | None, resolve=autocode_providers.resolve) -> Check:
    """Every route a new run takes must be in the provider's model list: the routes the person chose
    (the project's file and the saved stage choices), then the profile's own defaults or the routes
    automatic selection replaces them with (model_catalogue.route_advice). A list that cannot be read
    only warns, since a run then starts anyway."""
    try:
        provider = resolve(name)
        available = provider.available_models(workspace)
    except captured.ProcessError:
        raise
    except (OSError, RuntimeError, ValueError) as error:
        return Check(
            "routes",
            WARN,
            f"cannot list {name}'s models: {error}",
            "run `autocode models`; a new run checks again before its first model call",
        )
    if available is None:
        return Check("routes", OK, f"provider {name} does not list its models; its routes are not checked")
    try:
        routes = model_catalogue.route_advice(provider, available, workspace, backend=name)
    except captured.ProcessError:
        raise
    except (OSError, ValueError) as error:
        # The saved stage choices could not be read; a new run stops on the same file.
        return Check(
            "routes", WARN, f"cannot read the routes you chose: {error}", "`autocode stages` rewrites the file"
        )
    missing = routes["missing"]
    chose = ", ".join(model_catalogue.ROLES[role][0] for role in routes["chosen"])
    if not missing:
        if routes["source"] == "choices":
            return Check("routes", OK, f"{name} offers every route a new run takes: the ones you chose")
        if routes["source"] != "selection":
            if chose:
                return Check(
                    "routes", OK, f"{name} offers the routes you chose ({chose}) and every other default model"
                )
            return Check("routes", OK, f"{name} offers every role's default model")
        moved = "; ".join(
            f"{model_catalogue.ROLES[role][0]}: {seed} -> {taken}" for role, (seed, taken) in routes["replaced"].items()
        )
        return Check(
            "routes",
            OK,
            f"{name} offers every route a new run takes"
            + (f"; you chose {chose}" if chose else "")
            + (
                f"; automatic selection replaces the profile's fallback for {moved}"
                if moved
                else "; the profile's own routes are only that fallback"
            ),
        )
    by_model: dict[str, list[str]] = {}
    for role, model in missing.items():
        by_model.setdefault(model, []).append(model_catalogue.ROLES[role][0])
    fixes = [
        login
        for prefix, login in LOGINS.items()
        if name == "opencode" and any(model.startswith(prefix) for model in by_model)
    ]
    gap = f"{name} does not offer: " + "; ".join(f"{model} ({', '.join(labels)})" for model, labels in by_model.items())
    if routes["reason"]:
        gap += f", and automatic selection cannot cover it ({routes['reason']})"
    if any(role in routes["chosen"] for role in missing):
        # Selection never replaces a route the person chose, so the fix is where it was chosen.
        fixes.append("`autocode stages` changes a stage you chose")
    return Check(
        "routes",
        MISSING,
        gap,
        "; ".join([*fixes, "`autocode models` lists what your plans offer and suggests replacements"]),
    )


SANDBOXES = {
    tool_containment.SEATBELT: f"macOS Seatbelt ({tool_containment.SANDBOX_EXEC})",
    tool_containment.BUBBLEWRAP: f"Linux bubblewrap ({tool_containment.BWRAP})",
}


def containment_status(opencode_version) -> dict:
    """#709: the kernel boundary a new built-in OpenCode run gets here, by run setup's two refusals
    (tool_containment.unavailable): this host's sandbox, then the OpenCode version.
    ``opencode_version`` is ``opencode --version``'s result, run in the workspace as run setup runs
    it, or None when opencode is not on PATH. ``backend`` and ``backend_version`` name the sandbox
    when it works; ``problem`` is why a new run would get no boundary, or None."""
    problem = tool_containment.sandbox_problem()
    name = None if problem else tool_containment.backend()
    if name:
        problem = tool_containment.opencode_problem(opencode_version)
    return {
        "backend": name,
        "backend_version": tool_containment.backend_version(name) if name else None,
        "problem": problem,
    }


def containment_check(status: dict) -> Check:
    """A warning, never missing: a run without the boundary can still be started with
    --allow-uncontained-tools. Shown only for runs that launch built-in OpenCode stages."""
    name, problem = status["backend"], status["problem"]
    sandbox = f"{SANDBOXES[name]}, {status['backend_version'] or 'version unknown'}" if name else None
    if not problem:
        detail = f"{sandbox}: built-in OpenCode stages other than planning run their shell inside it"
        if name == tool_containment.SEATBELT:
            detail += f"; {tool_containment.SEATBELT_LOOPBACK_NOTE}"
        return Check("containment", OK, detail)
    if problem == tool_containment.NO_OPENCODE:
        # engine:opencode already says how to install it; no run starts without it, flag or not.
        return Check(
            "containment",
            WARN,
            f"{sandbox} works; no opencode is on PATH to run inside it",
            f"see engine:opencode above; strict tool containment needs OpenCode {tool_containment.SUPPORTED_VERSION}",
        )
    # Linux without bwrap installed: the package to install comes first (it is one command).
    missing_bwrap = not name and f"without {tool_containment.BWRAP}" in problem
    return Check(
        "containment",
        WARN,
        (f"{sandbox} works, but " if sandbox else "no kernel boundary: ")
        + problem
        + "; a new built-in OpenCode run is refused at setup without --allow-uncontained-tools",
        (
            "install bubblewrap (`sudo apt install bubblewrap` or `sudo dnf install bubblewrap`); "
            if missing_bwrap
            else ""
        )
        + f"for built-in OpenCode runs: macOS sandbox-exec or Linux bubblewrap ({tool_containment.BWRAP}) with "
        f"OpenCode {tool_containment.SUPPORTED_VERSION} (docs/execution.md#native-tool-containment); or start "
        "the run with --allow-uncontained-tools for OpenCode's own permission checks only",
    )


def engine_verdict(
    checks: list[Check],
    wanted: str | None = None,
    provider: str = "opencode",
    origin: str | None = None,
    claude_on_path: bool = False,
) -> Check:
    """Codex must be ready for ``--engine codex``. Otherwise the OpenCode engine runs ``provider``
    (default_provider()), which must answer and must not be missing a default route. When that is not
    ready, the verdict names the other engines this host already has: a ready Codex, and a ``claude``
    on PATH (``claude_on_path``; its login is checked by ``doctor --engine claude``), so a person with
    only Claude Code installed is not sent to install OpenCode first."""
    status = {c.name: c.status for c in checks}
    if wanted == "codex":
        ok = status.get("engine:codex") == OK
        what = f"engine codex ({_where(origin)})" if origin else "--engine codex"
        return Check(
            "engine",
            OK if ok else MISSING,
            f"{what} is {'ready' if ok else 'not ready'}",
            "" if ok else "fix engine:codex above",
        )
    tool = "engine:opencode" if provider == "opencode" else f"provider:{provider}"
    what = ("OpenCode" if provider == "opencode" else f"provider {provider}") + (
        f" ({origin})" if origin else " (what --engine opencode runs)" if wanted else " (the default for a new run)"
    )
    if status.get(tool) == OK and status.get("routes") != MISSING:
        return Check("engine", OK, f"{what} is ready")
    fix = f"fix {tool if status.get(tool) != OK else 'routes'} above"
    if provider == "codex":
        fix += (
            "; AUTOCODE_PROVIDER or default_provider names a provider config called codex, not the Codex "
            "engine: remove that setting and pass --engine codex"
        )
    elif provider != "opencode":
        fix += "; AUTOCODE_PROVIDER or default_provider in ~/.config/autocode/config.toml selects it"
    codex_ready = status.get("engine:codex") == OK
    if codex_ready and provider != "codex":
        fix += "; or pass --engine codex (the single-login route) to doctor and to every task" + PROJECT_ENGINE
    if claude_on_path and provider != "claude":
        fix += "; or pass --engine claude (Claude Code is on PATH) to doctor and to every task" + CLAUDE_DEFAULT
    found = [
        name for name, ready in (("Codex is ready", codex_ready), ("Claude Code is on PATH", claude_on_path)) if ready
    ]
    return Check("engine", MISSING, "; ".join([f"{what} is not ready", *found]), fix)


# What AutoCode writes into the project itself (learned records, verify evidence, run state, UI state):
# never the person's uncommitted work (#2350, #4410).
OWN_RECORDS = frozenset({".autocode/project.json"})
OWN_DIRS = frozenset({".autocode", ".autocode-ui"})
OWN_PREFIXES = (".autocode/", ".autocode-ui/")


def _is_own_path(porcelain_line: str) -> bool:
    path = porcelain_line[3:].strip().strip('"').rstrip("/")
    return path in OWN_RECORDS or path in OWN_DIRS or path.startswith(OWN_PREFIXES)


def _workspace_location(workspace: Path, runner=run):
    if not workspace.is_dir():
        return None, None
    top = runner(["git", "rev-parse", "--show-toplevel"], cwd=workspace)
    if top.returncode != 0 and not (workspace / ".git").exists():
        return top, folder_adoption.reason(workspace)
    return top, None


def workspace_check(workspace: Path, runner=run, *, location=None) -> list[Check]:
    top, why = location or _workspace_location(workspace, runner)
    if top is None:
        return [Check("workspace", MISSING, f"{workspace} is not a directory", "pass --workspace PATH")]
    if why is not None:
        # Nothing for the person to do: a task there sets the folder up itself (workspaces.bootstrap).
        does = {
            folder_adoption.EMPTY: "a task makes it one and works there",
            folder_adoption.PROJECT: "a task makes it one, commits none of your files and works on the files there",
        }.get(why) or f"it {folder_adoption.BECAUSE[why]}, so a task builds in a private project of its own"
        return [Check("workspace", OK, f"{workspace} is not a Git repository; {does}")]
    if top.returncode != 0:
        return [
            Check(
                "workspace",
                MISSING,
                f"{workspace} is not a Git repository",
                f"git -C {workspace} init && git -C {workspace} commit --allow-empty -m 'Start'",
            )
        ]
    if runner(["git", "rev-parse", "--verify", "HEAD"], cwd=workspace).returncode != 0:
        # Nothing for the person to do: a task there makes the empty first commit itself (workspaces.first_commit).
        return [
            Check("workspace", OK, f"Git repository at {top.stdout.strip()}, no commit yet; a task makes the first")
        ]
    checks = [Check("workspace", OK, f"Git repository at {top.stdout.strip()}")]
    dirty = [
        line
        for line in runner(["git", "status", "--porcelain", "--untracked-files=all"], cwd=workspace).stdout.splitlines()
        if line.strip() and not _is_own_path(line)
    ]
    if dirty:
        count = len(dirty)
        checks.append(
            Check(
                "workspace:clean",
                WARN,
                f"{count} uncommitted change(s); a task's review cannot tell them apart from AutoCode's own",
                "commit or stash them before starting a task",
            )
        )
    return checks


def connected_choice(workspace: Path, engine, which, runner, resolve) -> dict | None:
    """What autocode_connected_engine.choose picks for a new run here, with doctor's injected commands,
    or None: an engine is already named, the user's config names a provider, or nothing applies."""
    if engine is not None:
        return None
    try:
        if autocode_providers.default_choice()[1] != "built-in default":
            return None
    except (OSError, ValueError):
        return None  # the engine verdict reports the unreadable setting
    return connected_engine.choose(
        which=which, runner=runner, workspace=workspace if workspace.is_dir() else None, resolve=resolve
    )


def connected_origin(connected: dict) -> str:
    return f"chosen from your connected accounts: {connected['label']} is connected and OpenCode is not installed"


def _where(origin: str) -> str:
    # An origin is a file the engine was set in, or the connected-account choice above.
    return origin if origin.startswith("chosen from") else f"set in {origin}"


def opencode_checks(
    checks: list[Check],
    workspace: Path,
    wanted: str | None,
    resolve,
    which=shutil.which,
    runner=run,
    provider: str | None = None,
    origin: str | None = None,
) -> Check:
    """The OpenCode engine's provider, as the runner picks it, and its default routes: appended to
    ``checks``; returns the verdict. ``provider`` names one chosen from the connected accounts
    (``origin`` says so) instead of the configured default."""
    try:
        provider = provider or default_provider()
    except (OSError, ValueError) as error:  # no run can start either
        return Check(
            "engine",
            MISSING,
            f"cannot tell which provider a new run uses: {error}",
            "make that setting valid and its file readable, or pass --engine codex",
        )
    if provider == "claude":
        return claude_checks(checks, workspace, wanted, which, runner, resolve)
    if provider != "opencode":
        checks.append(provider_check(provider, resolve))
    tool = "engine:opencode" if provider == "opencode" else f"provider:{provider}"
    if any(c.name == tool and c.status == OK for c in checks):
        checks.append(route_check(provider, workspace if workspace.is_dir() else None, resolve))
    return engine_verdict(checks, wanted, provider, origin=origin, claude_on_path=bool(which("claude")))


def claude_checks(
    checks: list[Check], workspace: Path, wanted: str | None, which, runner, resolve, origin: str | None = None
) -> Check:
    """Claude Code (the built-in claude provider, #717): on PATH, logged in to a Claude subscription in
    the environment AutoCode gives its agents, and its conformance row. Appended to ``checks``; returns
    the verdict. An injected ``runner`` (tests) is the only thing that runs: no host ``claude`` is executed.
    ``origin`` names where the engine came from when no flag gave it (the project's file)."""
    ws = workspace if workspace.is_dir() else None
    shadow = autocode_providers.ignored_user_config("claude")
    if shadow:
        checks.append(
            Check(
                "provider-config:claude",
                WARN,
                f"{shadow} is ignored: claude is built in",
                "remove it; to keep that tool, rename the file and its name = (for example claude_example); "
                "runs saved with it resume only after --accept-transport-change",
            )
        )
    if not which("claude"):
        checks.append(
            Check(
                "engine:claude",
                MISSING,
                "claude is not on PATH",
                "install Claude Code (docs/install.md), then `claude auth login`",
            )
        )
    else:
        try:
            provider = resolve("claude")
            # The billing gate a run applies first: `auth status` does not report every route it refuses
            # (ANTHROPIC_AUTH_TOKEN passed through, a project's .claude/settings.json).
            provider.check_forbidden_environment(workspace=ws)
            account = provider.login_check(ws, run=None if runner is run else runner)
        except captured.ProcessError:
            raise
        except (OSError, RuntimeError, ValueError) as error:
            if "billing routes" in str(error):
                fix = (
                    "keep API keys, Bedrock and Vertex away from Claude Code (AUTOCODE_PASS_ENV, the project's "
                    ".claude/settings.json)"
                )
            elif ".claude/settings.json" in str(error):
                fix = "fix or remove the project's .claude/settings.json"
            else:
                fix = "run `claude auth login` with a Claude subscription"
            checks.append(Check("engine:claude", MISSING, str(error), fix + "; docs/providers.md#claude-code-provider"))
        else:
            checks.append(
                Check(
                    "engine:claude",
                    OK,
                    f"Claude Code {account['version']}, logged in ({account['authMethod']}, {account['apiProvider']})",
                )
            )
            checks.append(conformance_check("claude", account["version"]))
            checks.append(route_check("claude", ws, resolve))
    status = {c.name: c.status for c in checks}
    ok = status.get("engine:claude") == OK and status.get("routes") != MISSING
    if origin:
        what = f"engine claude ({_where(origin)})"
    else:
        what = "--engine claude" if wanted == "claude" else "provider claude (the default for a new run)"
    fix = "" if ok else "fix engine:claude above"
    if not ok and status.get("engine:codex") == OK:
        fix += "; or pass --engine codex (the single-login route) to doctor and to every task" + PROJECT_ENGINE
    return Check("engine", OK if ok else MISSING, f"{what} is {'ready' if ok else 'not ready'}", fix)


# What a root shell in a container or VM should do instead: the bounding-set drop docs/testing.md documents.
UNPRIVILEGED = "setpriv --bounding-set=-sys_admin,-sys_ptrace"


def session_check(require=session_boundary.require_supported) -> Check:
    """Whether this host admits supervised stages at all, by the check every Linux stage launch makes.

    The CLI first attempts to drop CAP_SYS_ADMIN and CAP_SYS_PTRACE. If either remains available,
    every stage is still refused with PAUSED_PROCESS_CLEANUP. Report observed admission, never a
    prediction that a drop might succeed. macOS runs under portable supervision and passes."""
    try:
        require()
    except session_boundary.PortableHost:
        return Check("session", OK, "macOS: stages run under portable supervision")
    except session_boundary.UnsupportedBoundary as error:
        fix = "run AutoCode on a supported Linux x86_64 or aarch64 host (docs/install.md)"
        if "CAP_SYS" in str(error):
            fix = (
                "run AutoCode as an ordinary user rather than root, or drop the two capabilities for it: "
                f"{UNPRIVILEGED} autocode ..."
            )
        return Check(
            "session",
            MISSING,
            f"{error}: every stage, the offline demo included, is refused before it starts (PAUSED_PROCESS_CLEANUP)",
            fix,
        )
    detail = "stages can run under supervised session ownership"
    if capability_startup.DROPPED:
        detail += "; automatically dropped CAP_SYS_PTRACE and CAP_SYS_ADMIN at CLI startup"
    return Check("session", OK, detail)


def shared_host_check(passwd_lines=None, uid=None) -> Check:
    """#818: on a shared machine, other local accounts can read /proc/<pid>/cmdline
    (world-readable) while /proc/<pid>/environ is owner-only — so authorization
    tokens passed as argv values are exposed to co-tenants. Advisory only: the
    env channel (`--resolver-token -` with AUTOCODE_RESOLVER_TOKEN set) is not
    affected. Non-POSIX hosts (no /etc/passwd) skip the advisory."""
    if uid is None and hasattr(os, "getuid"):
        uid = os.getuid()
    if passwd_lines is None:
        try:
            with open("/etc/passwd", encoding="utf-8") as handle:
                passwd_lines = handle.readlines()
        except OSError:
            return Check("shared-host", OK, "no local account database readable; shared-host advisory skipped")
    others = set()
    for line in passwd_lines:
        fields = line.strip().split(":")
        if len(fields) < 7:
            continue
        try:
            account_uid = int(fields[2])
        except ValueError:
            continue
        if account_uid < 1000 or account_uid == uid:
            continue
        if fields[6] in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false"):
            continue
        others.add(fields[0])
    if not others:
        return Check("shared-host", OK, "no other interactive local accounts; argv tokens are not co-tenant readable")
    return Check(
        "shared-host",
        WARN,
        f"shared host: {len(others)} other interactive local account(s) can read /proc/<pid>/cmdline; "
        "tokens passed as argv values are visible to them",
        "pass tokens by environment instead: set the AUTOCODE_* variable and use the `-` value "
        "(e.g. --resolver-token -); see docs/cli.md, Keeping authorization tokens out of argv",
    )


def path_check(which=shutil.which, scripts: str | None = None, environ=None) -> Check:
    """#1761: whether typing ``autocode`` in a new shell finds this install. A virtual environment's
    ``bin`` is on PATH only while it is activated, so ``.venv/bin/autocode doctor`` and a later shell
    can disagree; name the directory to put on PATH, or the pipx install that does it once."""
    environ = os.environ if environ is None else environ
    scripts = scripts if scripts is not None else sysconfig.get_path("scripts")
    found = which("autocode")
    if found is None:
        installed = Path(scripts) / "autocode"
        pipx = "pipx install autocode-supervisor puts it on PATH once"
        fix = pipx
        if installed.exists():
            activate = shlex.join(["source", str(Path(scripts) / "activate")])
            fix = f'{activate} in each new shell, or add export PATH="{scripts}:$PATH" to your shell profile; or {pipx}'
        return Check("path", WARN, "autocode is not on PATH: a new shell answers `command not found`", fix)
    venv = environ.get("VIRTUAL_ENV")
    if venv and Path(found).resolve().parent == (Path(venv) / "bin").resolve():
        return Check(
            "path",
            OK,
            f"{found}, through the activated virtual environment {venv}; a new shell finds it only after "
            f"{shlex.join(['source', str(Path(venv) / 'bin' / 'activate')])} (pipx install autocode-supervisor puts "
            "it on PATH for good)",
        )
    return Check("path", OK, found)


def installed_release():
    """The installed autocode-supervisor version, or None when this code is not an installed distribution."""
    try:
        return importlib.metadata.version("autocode-supervisor")
    except importlib.metadata.PackageNotFoundError:
        return None


def runner_check(commit_source=None, release=installed_release) -> Check:
    """#980: report the autocode code that would execute runs from this machine.

    A released install has no source commit by design; it is not told to run from a checkout instead."""
    identity = util.runner_identity(commit_source)
    if identity["commit"] is None and (version := release()):
        return Check(
            "runner",
            OK,
            f"installed release autocode-supervisor {version} at {identity['path']} (no source commit; run "
            "states record this path)",
        )
    if identity["commit"] is None:
        return Check(
            "runner",
            WARN,
            f"unversioned runner at {identity['path']} — run states will not identify their producer",
            "run autocode from a git checkout so state.json records the runner commit",
        )
    return Check("runner", OK, f"{identity['path']} @ {identity['commit']}")


def _workspace_runner_check(workspace: Path, executing: Path) -> Check | None:
    comparison = autocode_install_drift.compare(workspace, executing)
    if comparison is None:
        return None
    commit = util.runner_identity()["commit"] or "unknown (installed package)"
    detail = (
        f"executing AutoCode at {executing} (commit {commit}); checkout {comparison.checkout} @ {comparison.commit}"
    )
    source = shlex.join([sys.executable, str(comparison.checkout / "tools/autocode.py")])
    reinstall = shlex.join(
        [sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall", str(comparison.checkout)]
    )
    fix = f"run the checkout directly: {source}; or reinstall deliberately: {reinstall}"
    if comparison.error:
        return Check("install-drift", WARN, detail + "; payload comparison unavailable: " + comparison.error, fix)
    pieces = []
    for label, names in (("differ", comparison.changed), ("missing", comparison.missing), ("extra", comparison.extra)):
        if names:
            pieces.append(f"{len(names)} {label}: {', '.join(names[:5])}")
    if pieces:
        return Check("install-drift", WARN, detail + "; payload drift: " + "; ".join(pieces), fix)
    return Check("install-drift", OK, detail + "; application payload matches")


def install_drift_check(checkout=None, installed=None, workspace: Path | None = None) -> Check:
    """#972: a separately-installed autocode_cli can silently diverge from the
    tree a maintainer edits — reinstalling reverts installed-copy patches, and a
    stale second copy beside a live one is the mid-rewrite hazard.

    Only compares what is honestly discoverable: the executing tree against a
    *separate* physical copy reachable by the same interpreter. The editable
    mapping (the healthy linked configuration) and the single-copy cases are OK,
    never warnings. Drift while executing from the installed copy itself stays
    detectable only when workspace names a verified AutoCode source checkout;
    its commit is a comparison target, never the installed runner commit."""
    import hashlib

    reference = Path(checkout) if checkout else Path(util.__file__).resolve().parent
    workspace_check = _workspace_runner_check(workspace, reference) if workspace is not None else None
    if installed is None:
        spec = importlib.util.find_spec("autocode_cli")
        locations = getattr(spec, "submodule_search_locations", None) if spec else None
        installed = Path(next(iter(locations))).resolve() if locations else None
    if installed is None:
        return workspace_check or Check(
            "install-drift", OK, "no separately-installed autocode_cli for this interpreter"
        )
    installed = Path(installed).resolve()
    if installed == reference.resolve():
        return workspace_check or Check(
            "install-drift", OK, f"{installed} is the copy executing now; no second installed copy to drift from"
        )

    def digest(path):
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None

    def inventory(root):
        return {
            str(path.relative_to(root)): digest(path)
            for path in root.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
        }

    reference_files = inventory(reference)
    installed_files = inventory(installed)
    drifted = sorted(
        name for name in set(reference_files) & set(installed_files) if reference_files[name] != installed_files[name]
    )
    only_reference = sorted(set(reference_files) - set(installed_files))
    only_installed = sorted(set(installed_files) - set(reference_files))
    if not drifted and not only_reference and not only_installed:
        return workspace_check or Check("install-drift", OK, f"{installed} matches {reference}")
    pieces = []
    if drifted:
        pieces.append(f"{len(drifted)} file(s) differ: {', '.join(drifted[:5])}")
    if only_reference:
        pieces.append(f"{len(only_reference)} missing from the install: {', '.join(only_reference[:5])}")
    if only_installed:
        pieces.append(f"{len(only_installed)} extra in the install: {', '.join(only_installed[:3])}")
    return Check(
        "install-drift",
        WARN,
        f"installed copy diverges from {reference}: " + "; ".join(pieces),
        "a reinstall from the checkout reverts these differences — keep patches in the checkout, "
        "and reinstall deliberately rather than at run startup (#972)",
    )


STORAGE_SCAN_LIMIT = 4096  # directory entries, including installed dependencies and Git worktree registrations


def storage_check(
    workspace: Path, *, multiplier=storage_budget.SNAPSHOT_MULTIPLIER, disk_usage=shutil.disk_usage, location=None
) -> Check:
    """Check the filesystem a new task will use, without creating its project or doing a full admission scan."""
    fix = "free disk space on this filesystem, or move the workspace to a larger disk"
    try:
        _, why = location or _workspace_location(workspace)
        private = why in folder_adoption.BECAUSE
        destination = scratch_projects.root(workspace) if private else workspace
        while destination != workspace and not destination.exists():
            destination = destination.parent
        usage = disk_usage(destination)
        if not usage.free:
            return Check("storage", MISSING, f"no free disk space at {destination}", fix)
        if private:
            return Check(
                "storage",
                OK,
                f"a new private project starts empty; {storage_budget.human(usage.free)} free at {destination}",
            )
        size, complete = storage_budget.measure_workspace(workspace, max_entries=STORAGE_SCAN_LIMIT)
        budget = storage_budget.copy_projection(size, usage, multiplier)
    except OSError as error:
        return Check("storage", WARN, f"cannot measure the workspace: {error}")
    limit = "" if complete else "; copy sizes are lower bounds from a partial scan; the build checks in full"
    reason = storage_budget.refusal(budget)
    if reason:
        return Check("storage", MISSING, reason + limit, fix)
    note = storage_budget.warning(budget)
    if note:
        return Check("storage", WARN, note + limit, "prune or move the workspace before a long run")
    return Check(
        "storage",
        OK if complete else WARN,
        f"workspace {storage_budget.human(budget['workspace_bytes'])} projects "
        f"{storage_budget.human(budget['projected_bytes'])} of run copies; "
        f"{storage_budget.human(budget['free_bytes'])} free{limit}",
    )


def builtin_opencode(engine: str | None) -> bool:
    """Whether a new run with this resolved engine launches built-in OpenCode stages, the ones kernel
    containment covers: not Codex or Claude Code, and the default provider is the built-in opencode."""
    if engine in ("codex", "claude", "agy", "gemini"):
        return False
    try:
        return default_provider() == "opencode"
    except (OSError, ValueError):  # the engine verdict reports it
        return False


def command_provider_persistence_checks() -> list[Check]:
    """Warn about Codex-backed command providers that lack top-level ``-o {report}`` persistence (#4309).

    A read-only stage cannot write its report file with a tool. Exposing ``-o {report}`` (or
    ``--output-last-message {report}``) as top-level command arguments lets Codex persist the
    model's final JSON response directly and lets AutoCode verify that persistence.
    """
    root = command_provider.user_config_path("discovery").parent
    if not root.is_dir():
        return []
    found: list[Check] = []
    for path in sorted(root.glob("*.toml")):
        name = path.stem
        if name in autocode_providers.BUILT_IN or not command_provider._NAME.fullmatch(name):
            continue
        try:
            config = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if not isinstance(config, dict):
            continue
        if codex_sandbox.missing_final_message_persistence(config):
            found.append(
                Check(
                    f"provider-config:{name}",
                    WARN,
                    f"{path} invokes Codex without top-level -o {{report}} final-message persistence; "
                    "read-only stages cannot write the report file with a tool",
                    'expose "-o", "{report}" (or "--output-last-message", "{report}") as top-level command '
                    'arguments, or use sandbox_adapter = "codex_artifacts" (docs/providers.md#gocode)',
                )
            )
    return found


def all_checks(
    workspace: Path,
    engine: str | None = None,
    which=shutil.which,
    runner=run,
    resolve=autocode_providers.resolve,
    found: dict | None = None,
    *,
    check_all: bool = False,
) -> list[Check]:
    """``found``, when given, receives ``containment``: the containment_status() the checks show, or
    None when the run launches no built-in OpenCode stage (Codex, Claude Code, a configured provider),
    which then has no containment row."""
    dependency = psutil_check(runner)
    if dependency.status != OK:
        # Provider, workspace and sandbox checks all launch owned commands.
        # Diagnose their prerequisite before any of them can run.
        if found is not None:
            found.update(connected=None, containment=None)
        return [
            python_check(),
            dependency,
            Check(
                "engine",
                MISSING,
                "Startup checks were skipped because safe process supervision is unavailable",
                dependency.fix,
            ),
        ]
    # Resolve what a new run uses BEFORE probing spare engines so unneeded engines do not add
    # tens of seconds of sequential timeouts (#4411).
    origin = None
    if engine is None:
        engine, origin = project_engine(workspace)
    connected = connected_choice(workspace, engine, which, runner, resolve)
    if connected:
        engine, origin = connected["id"], connected_origin(connected)
    if found is not None:
        found["connected"] = connected
    active: str | None = engine
    if active in (None, "opencode"):
        try:
            active = default_provider()
        except (OSError, ValueError):
            active = None
    if check_all or active is None:
        needed = set(ALL_ENGINE_NAMES)
    else:
        needed = {active} if active in ALL_ENGINE_NAMES else set()
        if engine != "codex" and active == "codex":
            # AUTOCODE_PROVIDER=codex names a broken provider config, not --engine codex.
            needed.discard("codex")
        else:
            needed.update(name for name, _ in second_vendor.SECOND_VENDORS.get(active, ()) if name in ALL_ENGINE_NAMES)

    concurrent = runner is run
    ws_cwd = workspace if workspace.is_dir() else None

    def _run_engines():
        oc_ver = runner(["opencode", "--version"], cwd=ws_cwd) if ("opencode" in needed and which("opencode")) else None
        rows = engine_checks(which, runner, oc_ver, engines=needed, concurrent=concurrent)
        return oc_ver, rows

    def _run_workspace_and_storage():
        loc = _workspace_location(workspace, runner)
        return workspace_check(workspace, runner, location=loc), storage_check(workspace, location=loc)

    def _run_provider_target():
        # Custom/configured providers independent of built-in engine_checks can probe concurrently too.
        if engine == "codex" or active in (None, "opencode", "claude"):
            return None
        local_checks: list[Check] = []
        if engine in ("agy", "gemini") or connected:
            v = opencode_checks(
                local_checks, workspace, None, resolve, which=which, runner=runner, provider=engine, origin=origin
            )
        else:
            v = opencode_checks(
                local_checks, workspace, None if origin else engine, resolve, which=which, runner=runner
            )
        return local_checks, v

    (
        (opencode_version, checks),
        git_row,
        (ws_rows, storage_row),
        compose_rows,
        drift_row,
        agents_row,
        target_result,
    ) = _run_parallel(
        [
            _run_engines,
            lambda: git_check(which, runner),
            _run_workspace_and_storage,
            lambda: local_compose_checks(which, runner),
            lambda: install_drift_check(workspace=workspace),
            lambda: agents_check(which),
            _run_provider_target,
        ],
        concurrent=concurrent,
    )

    if engine != "codex":
        checks = [codex_only(check) for check in checks]
    if target_result is not None:
        extra_target, verdict = target_result
        checks.extend(extra_target)
    elif engine == "codex":
        verdict = engine_verdict(checks, engine, origin=origin)
    elif engine == "claude":
        verdict = claude_checks(checks, workspace, engine, which, runner, resolve, origin)
    elif engine in ("agy", "gemini") or connected:
        verdict = opencode_checks(
            checks, workspace, None, resolve, which=which, runner=runner, provider=engine, origin=origin
        )
    else:
        verdict = opencode_checks(checks, workspace, None if origin else engine, resolve, which=which, runner=runner)

    # When the active target is not ready, also inspect spare engines so engine_verdict names ready alternatives.
    if verdict.status != OK and not check_all:
        remaining = set(ALL_ENGINE_NAMES) - needed
        if remaining:
            if "opencode" in remaining and opencode_version is None and which("opencode"):
                opencode_version = runner(["opencode", "--version"], cwd=ws_cwd)
            extra = engine_checks(which, runner, opencode_version, engines=remaining, concurrent=concurrent)
            if engine != "codex":
                extra = [codex_only(check) for check in extra]
            checks = [*extra, *checks]
            if engine != "codex" and active is not None and active != "claude":
                target_provider = engine if engine and (engine in ("agy", "gemini") or connected) else active
                verdict = engine_verdict(
                    checks,
                    None if (engine in ("agy", "gemini") or connected or origin) else engine,
                    target_provider,
                    origin=origin,
                    claude_on_path=bool(which("claude")),
                )

    containment = containment_status(opencode_version) if builtin_opencode(engine) else None
    if found is not None:
        found["containment"] = containment
    return [
        python_check(),
        dependency,
        git_row,
        *checks,
        *command_provider_persistence_checks(),
        verdict,
        *([containment_check(containment)] if containment else []),
        *ws_rows,
        *compose_rows,
        session_check(),
        shared_host_check(),
        path_check(which),
        runner_check(),
        drift_row,
        storage_row,
        project_settings(workspace)[0],
        user_settings_check(),
        project_memory_check(workspace),
        agents_row,
    ]


def agents_check(which=shutil.which, plan=None) -> Check:
    """Whether the coding agents found here (Claude Code, Codex, Antigravity, Cursor) have AutoCode's skill and MCP
    server (#4299). A missing one is a warning, never a failure: AutoCode runs without them, and only
    `autocode setup` adds them, after asking."""
    try:
        changes = (plan or agent_clients.plan)(which=which)
    except OSError as error:
        return Check("agents", WARN, f"the coding agents on this machine could not be checked: {error}")
    if not changes:
        return Check("agents", OK, "no Claude Code, Codex, Antigravity or Cursor found; nothing to add AutoCode to")
    detail = "; ".join(line[2:] for line in agent_clients.summary(changes).splitlines())
    if all(change.state == agent_clients.PRESENT for change in changes):
        return Check("agents", OK, detail)
    return Check("agents", WARN, detail, "run `autocode setup` to add AutoCode to them (it asks first)")


def user_settings_check() -> Check:
    """The user's ~/.config/autocode/config.toml: the keys it sets, or a warning for each key the file does
    not take (#2400). `engine = "codex"` there was silently ignored, while doctor's own fix line names the
    project's .autocode/config.toml for it; a run reads only autocode_providers.USER_KEYS from the user file."""
    try:
        from . import autocode_project_config as project_config
    except ImportError:
        import autocode_project_config as project_config
    path = autocode_providers.user_config_path()
    if not path.is_file():
        return Check("user settings", OK, f"none ({path} does not exist)")
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        return Check("user settings", MISSING, f"{path} cannot be read as TOML: {error}", "correct the file")
    known = ", ".join(autocode_providers.USER_KEYS)
    unknown = [str(key) for key in table if key not in autocode_providers.USER_KEYS]
    if not unknown:
        return Check("user settings", OK, f"{path}: {', '.join(str(key) for key in table) or 'no keys'}")
    project_keys = [key for key in unknown if key in project_config.KEYS or key in project_config.FILE_ONLY]
    detail = f"{path} sets {', '.join(repr(key) for key in unknown)}, which a run never reads from the user file"
    fix = f"the user file takes only {known}"
    if project_keys:
        fix += f"; {', '.join(project_keys)} belong{'s' if len(project_keys) == 1 else ''} in the project's .autocode/config.toml"
    return Check("user settings", WARN, detail, fix)


def project_memory_snapshot(workspace):
    try:
        from . import autocode_project_memory_interface as memory
    except ImportError:
        import autocode_project_memory_interface as memory
    return memory.load(workspace)


def project_memory_check(workspace):
    snapshot = project_memory_snapshot(workspace)
    if snapshot["status"] == "invalid":
        return Check(
            "project memory", WARN, snapshot["note"], "inspect or use autocode forget; learned defaults are ignored"
        )
    record = snapshot.get("record") or {}
    detail = (
        f"{len(record.get('conventions', []))} historical human conventions; "
        f"framework {record.get('framework') or 'unknown'}; .autocode/project.json"
        if record
        else "none; future completed runs can record shareable project conventions"
    )
    return Check("project memory", OK, detail)


def project_engine(workspace: Path) -> tuple[str | None, str | None]:
    """The engine a new run in ``workspace`` takes from its project's files (#707) and the file that sets
    it, or (None, None); a file a run would refuse is reported by the project settings check instead."""
    try:
        from . import autocode_project_config as project_config
    except ImportError:
        import autocode_project_config as project_config
    try:
        value, source = project_config.read(workspace).get("engine", (None, None))
    except ValueError:
        return None, None
    return (value, str(source)) if value in ENGINES else (None, None)


def project_settings(workspace: Path, connected: dict | None = None) -> tuple[Check, list[dict]]:
    """Where a new run in ``workspace`` takes each setting from, when no flag gives it (#707): the
    project's files (autocode_project_config), the user's provider choice, or the built-in default.
    A project file a run would refuse is missing; the rows then hold only the provider."""
    try:
        from . import autocode_args
        from . import autocode_project_config as project_config
    except ImportError:
        import autocode_args
        import autocode_project_config as project_config
    parser = autocode_args.build_parser(None, opencode_provider.DEFAULT_MODELS)
    actions, args = parser._option_string_actions, parser.parse_args([])
    rows = []
    try:
        applied = project_config.apply(actions, args, set(), workspace)
        check = Check(
            "project settings",
            OK,
            f"{len(applied)} from {', '.join(sorted(set(applied.values())))}"
            if applied
            else "none; a new run uses its flags and the built-in defaults",
        )
        for key in project_config.KEYS:
            value = getattr(args, actions["--" + key].dest) if key in applied else None
            rows.append({"key": key, "value": value, "source": applied.get(key, "built-in default")})
        for key in project_config.FILE_ONLY:  # no flag; the value apply saved on args (require-approver)
            value = getattr(args, key.replace("-", "_")) if key in applied else None
            rows.append({"key": key, "value": value, "source": applied.get(key, "built-in default")})
    except ValueError as error:
        check = Check("project settings", MISSING, str(error), "correct the file: a new run refuses it")
    engine = next((row for row in rows if row["key"] == "engine" and row["value"] == "claude"), None)
    if engine is not None:  # engine = "claude" is the built-in claude provider (#717)
        rows.append({"key": "provider", "value": "claude", "source": engine["source"]})
        return check, rows
    try:
        name, source = autocode_providers.default_choice()
    except (OSError, ValueError):
        return check, rows  # the provider check reports it
    if connected and source == "built-in default":
        # The run's own choice from the connected accounts (autocode_connected_engine), shown as a run makes it.
        source = "connected accounts"
        for row in rows:
            if row["key"] == "engine" and row["value"] is None:
                row.update(value="codex" if connected["engine"] == "codex" else connected["id"], source=source)
        name = connected["provider"] or "opencode"
    rows.append({"key": "provider", "value": name, "source": source})
    return check, rows


def local_compose_checks(which=shutil.which, runner=run) -> list[Check]:
    """Docker is optional: missing or unsupported local setup only warns."""
    try:
        from . import autocode_local_run as local_run
    except ImportError:
        import autocode_local_run as local_run
    fix = "only for components --run-local: install/start Docker with a supported Compose plugin and a local context"
    if not which("docker"):
        return [Check("docker", WARN, "Docker is not on PATH; optional for local component smoke checks", fix)]
    checks = [Check("docker", OK, "Docker found on PATH (optional)")]
    for row in local_run.docker_checks(lambda argv, timeout: runner(argv)):
        checks.append(Check(row["name"], OK if row["ok"] else WARN, row["detail"], "" if row["ok"] else fix))
    return checks


def passed(checks: list[Check]) -> bool:
    """Missing engines are fine as long as the engine verdict is ok; everything else, the provider
    and routes the run would use included, must not be missing."""
    return all(c.status != MISSING for c in checks if not c.name.startswith("engine:"))


def check_lines(checks: list[Check]) -> list[str]:
    """The checks as a person reads them: a mark, the name, the detail and its fix.

    Once the engine verdict is ready, a backend that is missing but not the one a new run uses is not
    a failure (``passed`` already ignores it): it is shown with "–" and "not needed", never a red ✖
    beside "ready for a first task". ``--json`` keeps its status as it is.
    """
    marks = {OK: "✔", MISSING: "✖", WARN: "!"}
    ready = any(c.name == "engine" and c.status == OK for c in checks)
    lines = []
    for check in checks:
        spare = ready and check.name.startswith("engine:") and check.status == MISSING
        detail = f"{check.detail}; not needed for a new run here" if spare else check.detail
        lines.append(f"{'–' if spare else marks[check.status]} {check.name:<16} {detail}")
        if check.fix:
            lines.append(f"  {'':<16} {'to use it' if spare else 'fix'}: {check.fix}")
    return lines


def parser() -> argparse.ArgumentParser:
    """The arguments `autocode doctor` reads; `autocode completion` reads them too."""
    result = argparse.ArgumentParser(
        prog="autocode doctor", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    result.add_argument("--workspace", type=Path, default=Path.cwd(), help="project to check (default: cwd)")
    result.add_argument(
        "--engine",
        choices=ENGINES,
        help="check what a run with this --engine uses: codex is Codex; claude is Claude Code "
        "(the built-in claude provider); opencode, like no flag, is the default provider",
    )
    result.add_argument(
        "--all",
        action="store_true",
        help="also probe installed engines not needed for a new run here",
    )
    result.add_argument("--json", action="store_true", help="print the checks as JSON")
    return result


def cli(argv: list[str] | None = None) -> int:
    arguments = parser()
    args = arguments.parse_args(argv)
    found: dict = {}
    checks = all_checks(args.workspace.resolve(), args.engine, found=found, check_all=args.all)
    ok = passed(checks)
    settings = project_settings(args.workspace.resolve(), found.get("connected"))[1]
    memory = project_memory_snapshot(args.workspace.resolve())
    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "checks": [asdict(c) for c in checks],
                    "containment": found.get("containment"),
                    "settings": settings,
                    "project_memory": memory,
                },
                indent=2,
            )
        )
    else:
        for line in check_lines(checks):
            print(line)
        chosen = [row for row in settings if row["source"] != "built-in default" or row["key"] == "provider"]
        print("Settings for a new run when no flag gives them:")
        for row in chosen:
            print(f"  {row['key']:<30} {row['value']}  ({row['source']})")
        print("  every other setting: its built-in default (a flag on the command line always wins)")
        remembered = memory.get("record") or {}
        if remembered:
            print("Project memory (historical preferences; current task and configuration take precedence):")
            for row in remembered.get("conventions", []):
                print(
                    "  "
                    + json.dumps(row["question"], ensure_ascii=True)
                    + " -> "
                    + json.dumps(row["answer"], ensure_ascii=True)
                )
            for row in remembered.get("routes", []):
                print("  observed route " + json.dumps(row, ensure_ascii=True, sort_keys=True))
            if remembered.get("human_pause_states"):
                print("  human pause states: " + ", ".join(remembered["human_pause_states"]))
        print("ready for a first task" if ok else "not ready: fix the ✖ items above")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(cli())
