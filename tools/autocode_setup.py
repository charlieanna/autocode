"""`autocode setup`: connect the backends AutoCode runs on, once, right after installing it (#2049).

AutoCode offers five backends (owner decisions 2026-10-30 and 2026-11-25): Claude Code (a Claude
subscription), Codex (a ChatGPT login) and Gemini CLI (a Google sign-in) as engines, and OpenCode and
Kilo for every other account and API key.
``setup`` checks each one with its own login listing, the check ``autocode connections check``
runs. In a terminal, when neither OpenCode nor Kilo is installed, it asks which of the two to install
with npm (OpenCode, the pinned containment-qualified release, is the first choice), or neither: the
one question it asks before changing the machine; ``--install opencode|kilocode`` installs that hub without asking. It then offers each
installed, signed-out backend's own sign-in, where a person connects ChatGPT, GLM, MiMo or an API
key. In a terminal it then lists the coding agents found on this machine (Claude Code, Codex, Cursor)
and asks once whether to add AutoCode's skill and MCP server to them (autocode_agent_clients, #4299), so
a person can ask for AutoCode by name in the agent they already use; nothing is written there without
that answer. It then says which backend new runs will use and, in a terminal, offers to choose the
model and reasoning level of each stage on it (owner decision 2026-10-30, autocode_stages_cli), which
every new task then takes. Finally it lists each stage's route, so the first task needs no flags.

It reads no credential and launches no model. ``--json`` and a non-terminal run ask nothing, install
only what ``--install`` names and add AutoCode to no agent; ``--json`` returns the same rows clients
read from ``autocode connections``, each with its named actions, each stage's route a new run takes as
``routes`` (so an agent can set AutoCode up and report its models without asking), and each agent change as
``agents``.

Layer: interface. It composes autocode_connections (the connection view and its login action),
autocode_connected_engine (which backend a run that names none takes), autocode_agent_clients (AutoCode
in the person's coding agents) and autocode_stages_cli (the per-stage choice); nothing imports it.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

try:
    from . import autocode_agent_clients as agent_clients
    from . import autocode_captured_process as captured
    from . import autocode_connected_engine as connected_engine
    from . import autocode_connections as connections
    from . import autocode_providers as providers
    from . import autocode_second_vendor as second_vendors
    from . import autocode_stage_choices as stage_choices
    from . import autocode_stages_cli as stages_cli
    from . import autocode_tool_containment as containment
except ImportError:
    import autocode_agent_clients as agent_clients
    import autocode_captured_process as captured
    import autocode_connected_engine as connected_engine
    import autocode_connections as connections
    import autocode_providers as providers
    import autocode_second_vendor as second_vendors
    import autocode_stage_choices as stage_choices
    import autocode_stages_cli as stages_cli
    import autocode_tool_containment as containment

# The Kilo release setup installs: the first one qualified for this host's sandbox (Linux's where none is).
KILO = (containment.kilo_versions() or containment.KILO_VERSIONS[containment.BUBBLEWRAP])[0]
# The backends, in the order setup shows them, with the install command for a missing one.
BACKENDS = (
    ("claude", "npm install -g @anthropic-ai/claude-code"),
    ("codex", "npm install -g @openai/codex"),
    ("opencode", "npm install -g opencode-ai@1.18.33"),
    ("kilocode", f"npm install -g @kilocode/cli@{KILO}"),
    ("agy", "curl -fsSL https://antigravity.google/cli/install.sh | bash"),
    ("gemini", "npm install -g @google/gemini-cli"),
)
INSTALL = dict(BACKENDS)
# The hubs a person connects every other account and API key in; setup installs one when neither is present.
HUBS = {"opencode": "OpenCode 1.18.33", "kilocode": f"Kilo {KILO}"}
# The backends that run tasks with no hub: a person signed in to one can start without OpenCode or Kilo.
ENGINES = ("claude", "codex", "agy", "gemini")
# The command a hub installs; npm puts it in its own global bin, which may not be on PATH.
EXECUTABLES = {"opencode": "opencode", "kilocode": "kilo"}
NODE = "https://nodejs.org"
# How to get npm, by platform; any other platform gets the Node.js download page alone.
GET_NODE = {"darwin": "with `brew install node`", "linux": "with `sudo apt install nodejs npm` on Debian or Ubuntu"}
CONNECTED = frozenset({"credentials_present"})
MARKS = {"credentials_present": "✔", "sign_in_required": "•", "not_checked": "•"}


def parser():
    result = argparse.ArgumentParser(prog="autocode setup", description=__doc__.split("\n\n")[0])
    result.add_argument("--json", action="store_true", help="Report the backends and their actions; ask nothing")
    result.add_argument(
        "--install",
        choices=sorted(HUBS),
        help="Install this hub with npm when it is missing, without asking (OpenCode or Kilo carry your accounts)",
    )
    return result


def rows(view=None):
    """Each backend's connection row, checked with its own login listing, plus its install command."""
    found = []
    for name, install in BACKENDS:
        row = dict((view or connections.connection_view)(name, check=True))
        if row.get("connection_status") == "unavailable" and "not on PATH" in str(row.get("detail")):
            row["install_command"] = install
        found.append(row)
    return found


def new_runs_use(found, *, choose=None) -> dict | None:
    """The backend a new run that names none takes, as the runner chooses it, or None when none is ready.

    An explicit choice (``AUTOCODE_PROVIDER``, ``default_provider``) is reported as such; otherwise the
    backend ``connected_engine.choose`` takes, the one rule the runner and ``autocode connections list
    --new-runs`` read: a signed-in Claude Code, then Codex, before OpenCode (#4440). When it keeps the
    built-in OpenCode, that is what new runs use if OpenCode is signed in.
    """
    try:
        default, origin = providers.default_choice()
    except (OSError, ValueError) as error:
        return {"id": None, "label": None, "reason": f"your AutoCode config could not be read: {error}"}
    if origin != "built-in default":
        selected = next((row for row in found if row["id"] == default), None)
        if selected is None or selected.get("connection_status") not in CONNECTED:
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
                    else f"check {selected['label']} with `autocode connections check --provider {default}`"
                )
            return {
                "id": None,
                "label": None,
                "reason": f"{origin} selects {default}, but it is not connected; {next_step}",
                "configured_backend": default,
            }
        return {"id": default, "label": selected["label"], "reason": f"named by {origin}"}
    chosen = (choose or connected_engine.choose)()
    if chosen is None:
        status = {row["id"]: row.get("connection_status") for row in found}
        if status.get("opencode") in CONNECTED:
            return {"id": "opencode", "label": "OpenCode", "reason": "OpenCode is installed and signed in"}
        return None
    return {"id": chosen["id"], "label": chosen["label"], "reason": f"{chosen['label']} is connected"}


# Said when new runs use an engine that reaches one vendor's models: what checks the work, and the stronger option.
SAME_VENDOR_CHECKS = (
    "{label}'s own models check each other's work (a model never checks itself). For checks by a second "
    "vendor, see docs/models.md#checks-by-a-second-vendor."
)


def text(found, use, listed=None) -> str:
    lines = [
        "AutoCode runs on Claude Code, Codex, Antigravity CLI, Gemini CLI, OpenCode or Kilo. What this machine has:"
    ]
    for row in found:
        state = str(row.get("connection_status") or "unknown")
        if row.get("install_command"):
            lines.append(f"✘ {row['label']}: not installed. Install it with: {row['install_command']}")
            continue
        words = {"credentials_present": "signed in", "sign_in_required": "installed, not signed in"}
        lines.append(f"{MARKS.get(state, '✘')} {row['label']}: {words.get(state, state.replace('_', ' '))}")
        if state not in CONNECTED and row["id"] in SAY_WHY and row.get("detail"):
            # Gemini CLI's reason is the fix itself (an expired sign-in, a Workspace account's project).
            lines.append(f"    {row['detail']}")
        if state not in CONNECTED:
            for action in row.get("actions") or []:
                if action.get("id") == "login":
                    lines.append(f"    Sign in: autocode {' '.join(action['next_command'])}")
    if use is None:
        lines += [
            "",
            "Nothing is connected yet. Sign in to one of these, or install one and sign in, then run "
            "`autocode setup` again. API keys (Z.ai, MiMo, OpenAI, Anthropic) go in OpenCode or Kilo.",
        ]
    elif use.get("id") is None:
        lines += ["", f"New runs cannot start: {use['reason']}."]
    else:
        lines += ["", f'New runs use {use["label"]} ({use["reason"]}). Start a task with: autocode "your idea"']
        if use["id"] in ENGINES:
            checks = second_vendor(found, use["id"], use["label"], listed)
            lines.append(checks or SAME_VENDOR_CHECKS.format(label=use["label"]))
    return "\n".join(lines)


# The backends whose row says why it is not ready, not only how to sign in.
SAY_WHY = frozenset({"gemini", "agy"})


def vendor_checks(found, engine, listed=None, kept=()) -> dict | None:
    """The second vendor that checks new runs on ``engine``, as a launch moves the checks there, or None.

    The first signed-in tool in ``autocode_second_vendor.SECOND_VENDORS`` order that takes a checking stage
    (``second_vendors.taken``): ``{"provider", "label", "roles": {role: model}, "own": {role: model}}``, ``own``
    being the final reviews left on the run's tool. A stage in ``kept`` (the person chose its model) keeps it, a
    Codex run plans jointly only when asked so it has no Plan Reviewer to move, and ``AUTOCODE_SECOND_VENDOR=off``
    moves none, as at launch. ``listed`` gives a tool's account listing by name; without it the tool's own
    catalogue is read."""
    if os.environ.get(second_vendors.OFF_SWITCH, "").strip().lower() == "off":
        return None
    connected = {row["id"]: row for row in found if row.get("connection_status") in CONNECTED}
    moving = [
        role for role in second_vendors.CHECKERS if (engine != "codex" or role != "plan_reviewer") and role not in kept
    ]
    if not moving:
        return None
    for name, _executable in second_vendors.SECOND_VENDORS.get(engine, ()):
        if name not in connected:
            continue
        roles, left = second_vendors.taken(providers.resolve(name), moving, listed(name) if listed else None)
        if roles:
            return {"provider": name, "label": connected[name]["label"], "roles": roles, "own": left}
    return None


# A signed-in one-vendor backend that can check another's work, with the stage flags that move the Tester there.
def second_vendor(found, engine, own=None, listed=None) -> str | None:
    """What a signed-in second vendor does for new runs on ``engine`` (shown as ``own``), or None
    (``vendor_checks``, the stages a launch would move)."""
    checks = vendor_checks(found, engine, listed)
    if checks is None:
        return None
    own = own or next((row["label"] for row in found if row["id"] == engine), engine)
    label = checks["label"]
    stages = ", ".join(second_vendors.LABELS[role] for role in checks["roles"])
    stay = ""
    if checks["own"]:
        names = " and ".join(second_vendors.LABELS[role] for role in checks["own"])
        stay = (
            f"; the {names} {'stay' if len(checks['own']) > 1 else 'stays'} on {own} until your account lists a "
            f"{label} model for it as new as the one {label} builds with"
        )
    return (
        f"{label} is signed in too, so it checks the work of new runs on {own} ({stages}){stay}; "
        "a stage you choose a model for keeps it"
    )


def routes(found, use, listed=None, *, load=None) -> dict | None:
    """Each stage's tool, model and level for a new run on the backend new runs use, or None when none is ready.

    One answer for an agent or a person setting AutoCode up, read without a model call: a stage the person chose
    (``autocode stages``) keeps it (``source`` ``chosen``); a checking stage a signed-in second vendor takes runs
    that tool's model for it (``second_vendor``, ``vendor_checks``); every other stage runs the backend's default
    (``default``, the owner's default stage models). On OpenCode or Kilo automatic selection may replace a default
    at launch (``selected_at_launch``; ``autocode models --selection`` lists it). ``stop`` says why the saved
    choices could not be read. Returns ``{"backend", "label", "stages": [...], "second_vendor", "selected_at_launch",
    "stop"}``.
    """
    if not use or not use.get("id"):
        return None
    backend = use["id"]
    result = {
        "backend": backend,
        "label": use.get("label") or backend,
        "stages": [],
        "second_vendor": None,
        "selected_at_launch": backend in LISTED,
        "stop": None,
    }
    try:
        saved = (load or stage_choices.load)().get(backend) or {}
    except ValueError as error:
        result["stop"] = f"Your stage choices cannot be read: {error}"
        return result
    checks = vendor_checks(found, backend, listed, kept=tuple(saved)) if backend in ENGINES else None
    if checks is not None:
        result["second_vendor"] = {key: checks[key] for key in ("provider", "label", "roles")}
    fallback = stage_choices.defaults(backend)
    for role in stage_choices.ORDER:
        stage = {"id": role, "label": stage_choices.LABELS[role], "tool": backend}
        if role in saved:
            stage.update(model=saved[role].get("model"), effort=saved[role].get("effort"), source="chosen")
        elif checks is not None and role in checks["roles"]:
            efforts = getattr(providers.resolve(checks["provider"]), "DEFAULT_REASONING_EFFORTS", None) or {}
            stage.update(
                tool=checks["provider"],
                model=checks["roles"][role],
                effort=efforts.get(role) or None,
                source="second_vendor",
            )
        else:
            stage.update(model=fallback[role]["model"], effort=fallback[role]["effort"] or None, source="default")
        result["stages"].append(stage)
    return result


def routes_text(planned) -> str:
    """The per-stage lines of ``routes``: one stage a line, its model, level and tool."""
    lines = []
    for stage in planned["stages"]:
        level = f" at {stage['effort']}" if stage.get("effort") else ""
        where = "" if stage["tool"] == planned["backend"] else f" on {planned['second_vendor']['label']}"
        lines.append(f"  {stage['label']}: {stage['model']}{level}{where}")
    return "\n".join(lines)


def account_models(name):
    """The models a second vendor's account lists, for a tool whose checking model follows that listing; else None."""
    facade = providers.resolve(name)
    if not callable(getattr(facade, "checker_models", None)):
        return None
    try:
        return sorted(facade.available_models())
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return None  # the tool's own catalogue is read instead


# A hub's sign-in connects one of many accounts, in the hub's own picker; the offer says which, so
# "sign in to Kilo" is not read as the Kilo Gateway alone.
HUB_ACCOUNTS = {
    "opencode": "ChatGPT, Z.ai, MiMo or an API key",
    "kilocode": "ChatGPT, Z.ai, an API key or Kilo Gateway",
}


# What to do in a backend's own sign-in when it is the tool's ordinary start rather than a login command.
SIGN_IN_HINTS = {
    "gemini": " (choose Sign in with Google, then type /quit)",
    "agy": " (finish signing in in the browser, then type /exit)",
}


def _sign_in(found, *, ask=input, login=None, out=print, installed=None) -> bool:
    """Offer each installed, signed-out backend's own sign-in; True when one was attempted.

    The hub setup has just ``installed`` was chosen to be signed in to, so its offer takes Enter as
    yes; every other backend's offer takes Enter as no.
    """
    tried = False
    for row in found:
        if row.get("connection_status") != "sign_in_required":
            continue
        if not any(action.get("id") == "login" for action in row.get("actions") or []):
            continue
        fresh = row["id"] == installed
        offer = (
            f"Connect an account in {row['label']} now ({HUB_ACCOUNTS[row['id']]})?"
            if row["id"] in HUB_ACCOUNTS
            else f"Sign in to {row['label']} now{SIGN_IN_HINTS.get(row['id'], '')}?"
        )
        answer = ask(f"{offer} {'[Y/n]' if fresh else '[y/N]'} ").strip().lower()
        if answer not in (("", "y", "yes") if fresh else ("y", "yes")):
            continue
        tried = True
        code = (login or connections.cli)(["login", "--provider", row["id"]])
        if code != 0:
            out(f"{row['label']} sign-in did not finish (exit {code}); run `autocode setup` again to retry.")
    return tried


def _install(found, *, wanted=None, ask=None, which=shutil.which, run=None, out=print, npm_bin=None) -> str | None:
    """Install a missing hub with npm; the hub's id when an install finished and it is on PATH, else None.

    ``wanted`` (``--install``) installs that hub without asking. Otherwise, only when ``ask`` is given
    (an interactive terminal) and neither hub is installed, the person chooses OpenCode, Kilo or
    neither (``_choose_hub``); without npm nothing is offered, and the person is told how to get
    Node.js instead. An install that lands in an
    npm global bin outside PATH says the line that puts it there, instead of "installed" followed by
    "not installed".
    """
    missing = {row["id"] for row in found if row.get("install_command")}
    if wanted is not None:
        if wanted not in missing:
            return None
        name = wanted
    else:
        if ask is None or not HUBS.keys() <= missing:
            return None
        if not which("npm"):
            out(
                f"OpenCode and Kilo install with npm, which is not on PATH. {_get_node()}, then run `autocode setup` again."
            )
            return None
        engine = next(
            (row["label"] for row in found if row["id"] in ENGINES and row.get("connection_status") in CONNECTED), None
        )
        name = _choose_hub(ask, out, engine=engine)
        if name is None:
            return None
    if not which("npm"):
        out(f"npm is not on PATH. {_get_node()}, then run: {INSTALL[name]}")
        return None
    # npm's own output goes to stderr, so --json stays one JSON document.
    code = (run or _run)(INSTALL[name].split())
    if code != 0:
        out(f"npm could not install {HUBS[name]} (exit {code}). Run it yourself: {INSTALL[name]}")
        return None
    if not which(EXECUTABLES[name]):
        folder = (npm_bin or _npm_bin)()
        where = f"in {folder}, " if folder else ""
        add = f'export PATH="{folder}:$PATH"' if folder else "add npm's global bin folder (`npm prefix -g`, then /bin)"
        out(
            f"Installed {HUBS[name]} {where}which is not on your PATH, so AutoCode cannot run it yet. "
            f"Add it to PATH ({add}, and the same line in your shell profile), then run `autocode setup` again."
        )
        return None
    out(f"Installed {HUBS[name]}.")
    return name


# The hub choice setup offers when neither is installed, in its order; Enter takes the first.
HUB_CHOICES = (
    ("opencode", "the default, the version AutoCode is tested with"),
    ("kilocode", "if you already use Kilo, or want Kilo Gateway models"),
)


def _choose_hub(ask, out=print, *, engine: str | None = None) -> str | None:
    """Which hub to install, as the person answers: its id, or None for neither.

    The answer is the option's number, or its name ("opencode", "kilo"); "3", "n" or "no" installs
    nothing. Enter takes OpenCode when nothing is connected yet. When ``engine`` (Claude Code or
    Codex) is already signed in, tasks can start without a hub, so a hub is offered as the optional
    second vendor for checks and Enter installs nothing: pressing Enter through setup must not install
    OpenCode and open its sign-in for a person who only needs the account they have. Anything else
    installs nothing and says so, so a typo never installs a hub the person did not pick.
    """
    if engine:
        lines = [
            f"{engine} is signed in, so you can start a task now. Optionally, OpenCode or Kilo connects other "
            "accounts (ChatGPT, GLM, MiMo or an API key), so another vendor's models can check the work:"
        ]
    else:
        lines = [
            "Neither OpenCode nor Kilo is installed. Either one connects your other accounts "
            "(ChatGPT, GLM, MiMo or an API key):"
        ]
    for number, (hub, note) in enumerate(HUB_CHOICES, 1):
        lines.append(f"  {number}. {HUBS[hub]}: {note} ({INSTALL[hub]})")
    neither = len(HUB_CHOICES) + 1
    lines.append(f"  {neither}. Neither: " + (f"use {engine} only" if engine else "I will use Claude Code or Codex"))
    out("\n".join(lines))
    answer = ask(f"Install which? [1-{neither}, Enter for {neither if engine else 1}] ").strip().lower()
    names = {"opencode": "opencode", "kilo": "kilocode", "kilocode": "kilocode"}
    if answer == "" and engine:
        return None
    if answer in ("", "y", "yes"):
        return HUB_CHOICES[0][0]
    try:
        number = int(answer) if answer.isdigit() else 0
    except ValueError:
        number = 0
    if 1 <= number <= len(HUB_CHOICES):
        return HUB_CHOICES[number - 1][0]
    if answer in names:
        return names[answer]
    if answer not in (str(neither), "n", "no", "neither"):
        out(f"{answer!r} is not one of the choices; nothing was installed. Run `autocode setup` again to choose.")
    return None


def _get_node() -> str:
    """How to install Node.js and npm on this platform."""
    how = GET_NODE.get(sys.platform)
    return f"Install Node.js {how} or from {NODE}" if how else f"Install Node.js ({NODE})"


def _npm_bin() -> str | None:
    """npm's global bin folder (``npm prefix -g`` + /bin), or None when npm cannot say."""
    try:
        prefix = captured.run_metadata(
            ["npm", "prefix", "-g"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return f"{prefix}/bin" if prefix else None


def _run(argv) -> int:
    return subprocess.call(argv, stdout=sys.stderr, shell=False)


# Tools whose own model and login listings automatic selection reads; the engines run their defaults.
LISTED = frozenset({"opencode", "kilocode"})


def offer_stages(use, *, ask=input, choose=None, load=None, out=print) -> bool:
    """Offer once to choose each stage's model and level on the backend new runs use; True when saved.

    The first time the answer defaults to yes; once choices are saved it defaults to keeping them.
    """
    try:
        saved = (load or stage_choices.load)().get(use["id"])
    except ValueError as error:
        out(f"Your stage choices cannot be read: {error}")
        return False
    if saved:
        wanted = ask("Change the models AutoCode may use, or each stage's model and level? [y/N] ").strip().lower() in (
            "y",
            "yes",
        )
    else:
        wanted = ask(
            "Choose the models AutoCode may use and each stage's model and level now? [Y/n] "
        ).strip().lower() in (
            "",
            "y",
            "yes",
        )
    return wanted and (choose or stages_cli.choose)(use["id"])


def say_routes(use, *, stream=None, load=None, view=None, found=None, listed=None):
    """Each stage's saved choice on the backend new runs use; without one, the route each role takes,
    or where that backend's defaults are, with each stage's model (``routes``)."""
    stream = stream or sys.stdout
    try:
        saved = (load or stage_choices.load)().get(use["id"])
    except ValueError as error:
        print(f"Your stage choices cannot be read: {error}", file=stream)
        return
    if saved:
        print(stages_cli.text((view or stage_choices.view)(use["id"])), file=stream)
        return
    print("Choose each stage's model and reasoning level any time with: autocode stages choose", file=stream)
    if use["id"] in LISTED:
        connections.say_routes(stream, provider=use["id"])
        return
    print(f"Each role runs {use['label']}'s default model for it (docs/models.md#default-models):", file=stream)
    planned = routes(found or [], use, listed, load=lambda: {})
    if planned and planned["stages"]:
        print(routes_text(planned), file=stream)


def hub_note(installed, found, use) -> str | None:
    """What to say when new runs will not use the hub the person just chose to install, or None.

    The engine order is the runner's (``new_runs_use``), not setup's to change, so this only says why
    another backend comes first and the one step that runs on the new hub instead.
    """
    if not installed or use is None or use.get("id") == installed:
        return None
    label = next((row["label"] for row in found if row["id"] == installed), installed)
    status = next((row.get("connection_status") for row in found if row["id"] == installed), None)
    if status not in CONNECTED:
        return (
            f"{label} is installed but has no account connected, so new runs cannot use it yet. "
            f"Connect one with: autocode connections login --provider {installed}"
        )
    why = (
        f"{use['label']} is {use['reason']}"
        if use.get("reason", "").startswith("named by")
        else f"{use['label']} comes first when several backends are connected"
    )
    return (
        f"New runs use {use['label']}, not {label}: {why}. To run on {label}, pass `--provider {installed}` "
        f'for one task, or add `default_provider = "{installed}"` to ~/.config/autocode/config.toml for every task.'
    )


def _agents() -> list:
    """The changes that add AutoCode to the coding agents found here; none when they cannot be read."""
    try:
        return agent_clients.plan()
    except OSError as error:
        print(f"The coding agents on this machine could not be checked: {error}", file=sys.stderr)
        return []


def offer_agents(*, ask, out=print) -> bool:
    """Say whether each coding agent found here has AutoCode, and offer once to add it; True when added."""
    changes = _agents()
    if not changes:
        return False
    out("")
    out(agent_clients.summary(changes))
    return agent_clients.offer(changes, ask=ask, out=out)


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def cli(argv=None) -> int:
    args = parser().parse_args(argv)
    found = rows()
    if args.json or not _interactive():
        notes = sys.stderr if args.json else sys.stdout
        if _install(found, wanted=args.install, out=lambda line: print(line, file=notes)):
            found = rows()
        use = new_runs_use(found)
        if args.json:
            agents = [change.to_dict() for change in _agents()]
            planned = routes(found, use, account_models)
            print(
                json.dumps({"version": 1, "backends": found, "new_runs_use": use, "routes": planned, "agents": agents})
            )
        else:
            print(text(found, use, account_models))
            changes = _agents()
            if changes:
                print()
                print(agent_clients.summary(changes))
                if any(change.offered for change in changes):
                    print("Run `autocode setup` in a terminal to add AutoCode to them.")
    else:
        print(text(found, new_runs_use(found), account_models))
        try:
            changed = False
            installed = _install(found, wanted=args.install, ask=input)
            if installed:
                found, changed = rows(), True
            if _sign_in(found, ask=input, installed=installed):
                found, changed = rows(), True
            offer_agents(ask=input)
        except (KeyboardInterrupt, EOFError):
            print("\nAutoCode setup stopped; nothing else was changed.")
            return 130
        use = new_runs_use(found)
        if changed:
            print()
            print(text(found, use, account_models))
        note = hub_note(installed, found, use)
        if note:
            print(note)
        try:
            chosen = use is not None and use.get("id") is not None and offer_stages(use)
        except (KeyboardInterrupt, EOFError):
            print("\nNo stage choice was saved.")
            return 130
        if chosen:
            # The picker ends by listing every stage; nothing more to say.
            return 0
    if use is not None and use.get("id") is not None and not args.json:
        say_routes(use, found=found, listed=account_models)
    return 0 if use is not None and use.get("id") is not None else 1
