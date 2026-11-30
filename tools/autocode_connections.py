"""Public connection discovery and delegated login; never launches inference.

Credentials stay with the backend. Status subprocess output is deliberately not
returned: company helpers can print tokens, account names or environment exports.
Only user-level registered providers are discovered, never workspace TOML files.
`list --routes` and the end of `setup` read the connected tool's own model listing to
say which route each role would use (#2057); that is a listing, never a model call.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys

try:
    from . import autocode_captured_process as captured
    from . import autocode_codex_settings as codex_settings
    from . import autocode_connected_engine as connected_engine
    from . import autocode_direct_config as direct
    from . import autocode_project_config as project_config
    from . import autocode_providers as providers
    from . import autocode_tool_containment as tool_containment
    from .providers import agy, claude, command, env_prep, gemini
except ImportError:
    import autocode_captured_process as captured
    import autocode_codex_settings as codex_settings
    import autocode_connected_engine as connected_engine
    import autocode_direct_config as direct
    import autocode_project_config as project_config
    import autocode_providers as providers
    import autocode_tool_containment as tool_containment
    from providers import agy, claude, command, env_prep, gemini

BUILTINS = {
    # Codex is an engine (--engine codex), not a provider config; its row lets a client say it is installed
    # and signed in. `codex login status` exits 0 signed in, 1 not, as the registered contract (#2357).
    "codex": ("Codex", "codex", ["codex", "login"], ["codex", "login", "status"]),
    "kilocode": ("Kilo", "kilo", ["kilo", "auth", "login"], ["kilo", "auth", "list"]),
    "opencode": ("OpenCode", "opencode", ["opencode", "auth", "login"], ["opencode", "auth", "list"]),
    "claude": ("Claude Code", "claude", ["claude", "auth", "login"], ["claude", "auth", "status", "--json"]),
    # Gemini CLI has no login subcommand: `gemini` itself offers Sign in with Google on its first start, and
    # its check is providers.gemini.login_check (the sign-in it is set to, then its own model listing).
    "gemini": ("Gemini CLI", "gemini", ["gemini"], ["gemini", "models", "list", "--output-format", "json"]),
    # Antigravity CLI signs in interactively on first launch; providers.agy.login_check verifies credentials
    # via `agy models` without running inference.
    "agy": ("Antigravity CLI", "agy", ["agy"], ["agy", "models"]),
}


def parser():
    result = argparse.ArgumentParser(prog="autocode connections", description=__doc__)
    actions = result.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="Discover installed and registered backends without checking login")
    listing.add_argument("--json", action="store_true", help="Return the public connection view")
    listing.add_argument(
        "--routes",
        action="store_true",
        help="Also choose the route each role would use, from the connected tool's own model listing (#2057)",
    )
    listing.add_argument(
        "--new-runs",
        action="store_true",
        help="Also check which backend a new run that names none takes, as the runner chooses it",
    )
    check = actions.add_parser("check", help="Check backend credentials without launching a model")
    check.add_argument("--provider", required=True, help="Connection to check (an ID from `connections list`)")
    check.add_argument("--json", action="store_true", help="Return the public connection view")
    login = actions.add_parser("login", help="Run the backend's own interactive sign-in in this terminal")
    login.add_argument("--provider", required=True, help="Connection to sign in to (an ID from `connections list`)")
    actions.add_parser(
        "setup", help="Retired: configure AutoCode's own API-key connection (use OpenCode or Kilo for API keys)"
    )
    add = actions.add_parser("add", help="Retired: add or rotate a key on AutoCode's own API-key connection")
    add.add_argument("provider", nargs="?", help="mimo, zai, openai, openrouter, claude or compatible")
    return result


def _definition(name):
    # locate() validates names before constructing a path. Builtins have no
    # project-controlled overrides; registered login commands are explicit opt-in.
    if name in BUILTINS:
        label, executable, login, status = BUILTINS[name]
        return label, executable, login, status, None
    provider = command.load(name)
    config = provider._config
    connection = config.get("connection", {})
    version = config.get("version_command") or config["command"]
    return name, version[0], connection.get("login_command"), connection.get("status_command"), provider


def _seatbelt_connection_note(name: str) -> str:
    """Plain-language macOS Seatbelt loopback note for Connections cards (no CLI flags)."""
    if not tool_containment.seatbelt_available():
        return ""
    if name == "codex":
        return (
            " On macOS, Codex stages run inside Seatbelt, which blocks 127.0.0.1 loopback socket binds "
            "while local runner checks permit them."
        )
    if name == "opencode":
        return (
            " On macOS, contained OpenCode stages run inside Seatbelt, which blocks 127.0.0.1 loopback socket binds "
            "while local runner checks permit them."
        )
    if name == "kilocode":
        return (
            " On macOS, Kilo stages run inside Seatbelt, which blocks 127.0.0.1 loopback socket binds "
            "while local runner checks permit them."
        )
    return ""


def connection_view(name, *, check=False):
    """One additive, JSON-safe connection view with core-owned action argv."""
    if name == "autocode":
        return direct.describe(check=check)
    row = {
        "id": name,
        "label": name,
        "connection_status": "unavailable",
        "detail": "Backend unavailable",
        "actions": [],
    }
    try:
        label, executable, login, status, provider = _definition(name)
        row["label"] = label
        if not shutil.which(executable):
            row["detail"] = "Backend executable is not on PATH. Install it in the AutoCode CLI environment."
            return row
        blocked = captured.custody.status()
        if blocked:
            row.update(connection_status="check_failed", detail=blocked)
            return row
        seatbelt_note = _seatbelt_connection_note(name)
        row.update(
            connection_status="not_checked",
            detail="Installed. Login has not been checked; model access is verified when a run starts." + seatbelt_note,
        )
        row["actions"].append(
            {
                "id": "check",
                "label": "Check connection",
                "next_command": ["connections", "check", "--provider", name, "--json"],
            }
        )
        if login:
            row["actions"].append(
                {
                    "id": "login",
                    "label": "Sign in / Reconnect",
                    "next_command": ["connections", "login", "--provider", name],
                }
            )
        if not status:
            row["detail"] = (
                "Login is managed by this backend. Configure [connection] status_command and login_command to enable connection checks and sign-in."
            )
            return row
        if not check:
            return row
        if name == "gemini":
            return _gemini_checked(row)
        if name == "agy":
            return _agy_checked(row)
        try:
            result = captured.run_metadata(status, timeout=connected_engine.CHECK_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            row.update(
                connection_status="check_failed",
                detail="The connection check did not finish within its limit.",
            )
            return row
        refusal = None
        auth_list = name in ("kilocode", "opencode")
        if name == "claude":
            try:
                status_json = json.loads(result.stdout)
                logged_in = status_json.get("loggedIn") is True
            except (ValueError, AttributeError):
                logged_in = False
            ready = result.returncode == 0 and logged_in
            # A login a run would refuse with PAUSED_BILLING_ROUTE is not ready either; say why without
            # echoing the account details the status carries.
            refusal = claude.billing_refusal(status_json) if ready else None
            ready = ready and not refusal
        elif auth_list:
            # Their auth-list command succeeds even with no saved credentials.
            # Do not mistake an empty list for a signed-in account, or echo it.
            output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", result.stdout + result.stderr)
            ready = result.returncode == 0 and bool(
                re.search(r"^\s*[●•]\s+.+\s+(?:api|oauth)\s*$", output, re.MULTILINE)
            )
        else:
            # Registered status_command contract: 0 credentials present, 1 no
            # login, other exits operational failure. No model call is allowed.
            ready = result.returncode == 0
            if name == "codex" and ready:
                # A login every Codex run refuses (an API key, another endpoint) is not ready: the
                # check reads the run's own answer, never echoing the status output.
                refusal = codex_settings.login_refusal(result.stdout + result.stderr)
                ready = not refusal
        # An auth-list command reports an empty login set with exit 0. Every
        # nonzero exit is an operational failure, including startup errors.
        if result.returncode != 0 and (auth_list or result.returncode != 1):
            row.update(
                connection_status="check_failed",
                detail="The backend could not complete its connection check.",
            )
        elif ready:
            row.update(
                connection_status="credentials_present",
                detail=(
                    "Saved credentials found; they are not tested here. An expired or revoked key, model access "
                    "and billing show up when a run starts." + seatbelt_note
                ),
            )
        elif refusal and name == "codex":
            row.update(connection_status="sign_in_required", detail=f"Signed in, but a run would refuse it. {refusal}")
        elif refusal:
            row.update(
                connection_status="sign_in_required",
                detail=f"Signed in, but not on a route a run accepts: {refusal}. Sign in with a Claude "
                "subscription and remove any apiKeyHelper or API-key setting, then check again.",
            )
        else:
            row.update(
                connection_status="sign_in_required",
                detail="No saved login was confirmed. Sign in with the backend, then check again.",
            )
    except captured.ProcessError:
        raise
    except (OSError, ValueError, RuntimeError):
        row["detail"] = "Provider configuration could not be loaded. Check its user-level TOML configuration."
    return row


GEMINI_SIGN_IN = (
    "Run `gemini` in a terminal, choose Sign in with Google and finish in the browser, then type /quit and check again."
)


def _gemini_checked(row):
    """The Gemini CLI row after its own check: the sign-in it is set to, then its model listing (no model call).

    The reason is Gemini CLI's own or AutoCode's plain sentence for it, such as the Workspace account that needs
    ``GOOGLE_CLOUD_PROJECT``; never the account's email or project.
    """
    try:
        gemini.login_check(None)
    except captured.ProcessError:
        raise
    except subprocess.TimeoutExpired:
        row.update(connection_status="check_failed", detail="The connection check did not finish within its limit.")
        return row
    except (OSError, RuntimeError) as error:
        reason = str(error).replace(" No provider request was launched.", "").replace("; no agent was launched", "")
        if any(words in reason for words in ("version check", "model listing", "cannot list")):
            row.update(connection_status="check_failed", detail=reason)
        elif "not signed in" in reason or "no saved Google sign-in" in reason:
            row.update(connection_status="sign_in_required", detail=f"Not signed in. {GEMINI_SIGN_IN}")
        elif "bills per token" in reason:
            row.update(connection_status="sign_in_required", detail=f"Signed in, but a run would refuse it. {reason}")
        else:
            row.update(connection_status="sign_in_required", detail=reason)
        return row
    row.update(
        connection_status="credentials_present",
        detail="Signed in with Google. Model access shows up when a run starts.",
    )
    return row


AGY_SIGN_IN = "Run `agy` in a terminal, finish signing in in the browser, then type /exit and check again."


def _agy_checked(row):
    """The Antigravity CLI row after its own check: version, billing mode and ``agy models`` (no model call)."""
    try:
        agy.login_check(None)
    except captured.ProcessError:
        raise
    except subprocess.TimeoutExpired:
        row.update(connection_status="check_failed", detail="The connection check did not finish within its limit.")
        return row
    except (OSError, RuntimeError) as error:
        reason = str(error).replace(" No provider request was launched.", "").replace("; no agent was launched", "")
        if any(words in reason for words in ("version check", "model listing", "cannot list", "no usable models")):
            row.update(connection_status="check_failed", detail=reason)
        elif "not signed in" in reason:
            row.update(connection_status="sign_in_required", detail=f"Not signed in. {AGY_SIGN_IN}")
        elif "bills a GEMINI_API_KEY" in reason:
            row.update(connection_status="sign_in_required", detail=f"Signed in, but a run would refuse it. {reason}")
        else:
            row.update(connection_status="sign_in_required", detail=reason)
        return row
    row.update(
        connection_status="credentials_present",
        detail="Signed in to Antigravity. Model access shows up when a run starts.",
    )
    return row


RETIRED = (
    "The AutoCode direct API-key connection is retired (owner decision 2026-10-30, #2049) and is removed "
    "in the next release. Add your API keys in OpenCode (`opencode auth login`) or Kilo (`kilo auth login`), "
    "or sign in to Claude Code or Codex; `autocode connections list` shows what is connected."
)


def view():
    """Discover connection metadata only; no backend subprocesses or model calls.

    The retired direct connection (``autocode``) is listed only once it is configured, so a person who
    set it up can still check and rotate it while nobody new is offered it (#2049).
    """
    names = set(BUILTINS)
    root = command.user_config_path("discovery").parent
    names.update(path.stem for path in root.glob("*.toml") if command._NAME.fullmatch(path.stem))
    rows = [connection_view(name) for name in sorted(names)]
    direct_row = connection_view("autocode")
    if direct_row.get("connection_status") != "setup_required":
        rows = sorted([*rows, direct_row], key=lambda row: row["id"])
    # The provider new runs use without --provider (AUTOCODE_PROVIDER, then default_provider in the
    # user's config, then OpenCode): display only, so a client can say what a new chat runs on.
    try:
        default = providers.default_name()
    except (OSError, ValueError):
        default = None
    for row in rows:
        if row["id"] == default:
            row["default"] = True
    return {"version": 1, "connections": rows}


def new_runs(workspace=".", *, choose=None) -> dict:
    """The backend a new run in ``workspace`` that names none takes, as the runner resolves it (#2049).

    The project's ``engine``, else ``AUTOCODE_PROVIDER`` or ``default_provider``, else the first connected
    backend (``autocode_connected_engine.choose``, which runs each backend's own login listing), else the
    built-in OpenCode; the rule ``autocode_stages_cli.current_backend`` applies too. ``reason`` is one
    sentence for the person. The plain listing's ``default`` names only the configured choice, which is
    OpenCode on a machine where a run would take Claude Code instead.
    """
    labels = {name: entry[0] for name, entry in BUILTINS.items()}
    try:
        engine = project_config.read(workspace).get("engine", (None, None))[0]
    except (OSError, ValueError):
        engine = None
    if engine in ("codex", "claude"):
        return {"id": engine, "label": labels[engine], "reason": "the project's engine setting names it"}
    try:
        default, origin = providers.default_choice()
    except (OSError, ValueError) as error:
        return {"id": None, "label": None, "reason": f"your AutoCode config could not be read: {error}"}
    if origin != "built-in default":
        return {"id": default, "label": labels.get(default, default), "reason": f"named by {origin}"}
    chosen = (choose or connected_engine.choose)()
    if chosen is None:
        return {"id": "opencode", "label": "OpenCode", "reason": "the built-in default"}
    return {"id": chosen["id"], "label": chosen["label"], "reason": chosen["reason"]}


def routes(provider=None):
    """The route each role would run on, from the connected tool's own local listing (#2057).

    ``provider`` names the tool to list (``autocode setup`` passes the one new runs use); by default
    it is the configured default provider.

    Listing only: it reads the tool's model and login lists, launches no model and returns no
    credential. A tool that cannot list its models, or whose accounts cannot field an
    independent checker, carries ``routes_stop`` instead of failing the connection view.
    """
    try:
        from . import model_catalogue
    except ImportError:
        import model_catalogue
    try:
        with env_prep.reuse_workspace_checks("."):
            found = model_catalogue.preview(provider=provider)
    except captured.ProcessError:
        raise
    except (RuntimeError, ValueError, OSError) as error:
        return {"tool": None, "routes": [], "routes_lines": [], "routes_stop": str(error)}
    return {
        "tool": found.get("tool"),
        "routes": model_catalogue.route_rows(found),
        "routes_lines": model_catalogue.route_lines(found),
        "routes_stop": found.get("stop"),
    }


def say_routes(stream=None, provider=None):
    """Print one line per role after setup: the choice a person no longer has to make (#2057)."""
    stream = stream or sys.stdout
    found = routes(provider)
    if found["routes_stop"] or not found["routes"]:
        print(
            "Routes for a new run are not chosen yet: " + (found["routes_stop"] or "no qualified route was found"),
            file=stream,
        )
        return
    print(f"Routes for a new run, from {found['tool']}'s local listing:", file=stream)
    for line in found["routes_lines"]:
        print("  " + line, file=stream)


def text(result) -> str:
    """The connection view for a person at the terminal: one line per connection with its state and the
    actions it offers, as `autocode CONNECTION ...` commands. `--json` returns the view the clients read."""
    rows = result.get("connections") if "connections" in result else [result]
    lines = []
    for row in rows:
        marks = {"ok": "✔", "credentials_present": "✔", "unavailable": "✘", "setup_required": "✘", "check_failed": "✘"}
        state = str(row.get("connection_status") or "unknown")
        default = " (new runs use this)" if row.get("default") else ""
        lines.append(f"{marks.get(state, '•')} {row.get('label') or row.get('id')}: {state.replace('_', ' ')}{default}")
        if row.get("detail"):
            lines.append(f"    {row['detail']}")
        for action in row.get("actions") or []:
            argv = [str(part) for part in action.get("next_command") or [] if str(part) != "--json"]
            if argv:
                lines.append(f"    {action.get('label') or action.get('id')}: autocode {' '.join(argv)}")
    if "routes_lines" in result:
        lines += [""] + (
            [f"Routes for a new run, from {result['tool']}'s local listing:"]
            + ["  " + line for line in result["routes_lines"]]
            if result.get("routes")
            else [
                "Routes for a new run are not chosen yet: "
                + (result.get("routes_stop") or "no qualified route was found")
            ]
        )
    elif result.get("routes_next_command"):
        lines += ["", "The route each role would use: autocode connections list --routes"]
    if result.get("new_runs"):
        use = result["new_runs"]
        lines += [
            "",
            f"New runs use {use['label']} ({use['reason']})."
            if use.get("id")
            else f"New runs cannot start: {use['reason']}.",
        ]
    elif result.get("new_runs_next_command"):
        lines.append("The backend a new run takes: autocode connections list --new-runs")
    return "\n".join(lines)


def cli(argv):
    args = parser().parse_args(argv)
    if args.action in ("setup", "add"):
        # A notice, not a refusal, until the next release deletes it: stderr keeps --json and captured output.
        print(RETIRED, file=sys.stderr, flush=True)
        try:
            code = direct.setup() if args.action == "setup" else direct.add(args.provider)
        except (KeyboardInterrupt, EOFError):
            print("\nAutoCode setup cancelled.")
            return 130
        if code == 0 and args.action == "setup":
            say_routes()
        return code
    if args.action == "list":
        result = view()
        if args.routes:
            result.update(routes())
        else:
            result["routes"] = None
            result["routes_next_command"] = ["connections", "list", "--routes", "--json"]
        if args.new_runs:
            # Checked: the row a new run takes is the one marked, so a client's "new chats use" agrees with it.
            result["new_runs"] = new_runs()
            for row in result["connections"]:
                row.pop("default", None)
                if row["id"] == result["new_runs"]["id"]:
                    row["default"] = True
        else:
            result["new_runs"] = None
            result["new_runs_next_command"] = ["connections", "list", "--new-runs", "--json"]
    elif args.action == "check":
        try:
            result = connection_view(args.provider, check=True)
        except captured.custody.MetadataAdmissionBusy:
            result = connection_view(args.provider, check=False)
            # A newly observed custody refusal is stronger than this attempt's
            # unadmitted check. Contention itself authenticates no owner.
            if result.get("detail") != captured.custody.BLOCKED:
                result.update(connection_status="check_failed", detail=captured.custody.BUSY, actions=[])
        except captured.ProcessError:
            # A single explicit check can report failure. Batch discovery must
            # retain the exception and stop before checking another backend.
            result = connection_view(args.provider, check=False)
            result.update(
                connection_status="check_failed", detail="Connection check could not finish safely.", actions=[]
            )
    else:
        # Resolve again at execution time. The client cannot supply arbitrary
        # executables or credential material in this public action.
        try:
            if blocked := captured.custody.status():
                print(blocked)
                return 2
            _, executable, login, _, _ = _definition(args.provider)
            if not login or not shutil.which(executable):
                print("Backend login is unavailable; configure its login_command or install the backend.")
                return 2
            return subprocess.call(login, shell=False)
        except (OSError, ValueError, RuntimeError):
            print("Backend login could not start; check its user-level configuration.")
            return 2
    print(json.dumps(result) if args.json else text(result))
    return 0
