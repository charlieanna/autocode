"""Add AutoCode to the coding agents a person already works in: its skill and its MCP server (#4299).

Claude Code, Codex, Antigravity and Cursor know about AutoCode only once its skill is in a skills folder
they read or its MCP server is in their configuration. ``plan`` looks at this machine, read-only, and lists
each change that would add AutoCode to a detected agent, with its state:

- Claude Code: the skill in ``~/.claude/skills/autocode`` (``$CLAUDE_CONFIG_DIR/skills`` when set),
  and the MCP server at user scope, added by ``claude mcp add``;
- Codex: the skill in ``~/.agents/skills/autocode``, the user skills folder Codex and other agents
  read, and the MCP server, added by ``codex mcp add``;
- Antigravity: the skill in ``~/.gemini/config/skills/autocode``, and the MCP server in
  ``~/.gemini/config/mcp_config.json``, added by ``agy mcp add`` when ``agy`` is on ``PATH`` or merged
  directly otherwise;
- Cursor: the MCP server in ``~/.cursor/mcp.json``.

Claude Code also gets two permission rules in its user ``settings.json`` (#4359): ``Bash(autocode
agent-step:*)`` and ``mcp__autocode``. Without them it asked the person before every status poll, answer
and approval the skill ran, and "don't ask again" never held for a step that carries a new token each time.
They let the agent run AutoCode's steps; every decision still binds to the token the person was shown.

``autocode setup`` shows the list and asks once before ``apply`` writes anything; ``autocode doctor``
reports it. The skill written is the one this release ships (``agent_skill/SKILL.md``, the same
bytes as ``examples/agent-step/skills/autocode/SKILL.md``), so after an upgrade setup offers to
replace an older copy. A client's own command adds its MCP server where it has one, so AutoCode
never rewrites a file that client keeps; Cursor's ``mcp.json`` is merged, keeping every other
entry, and a file that is not a JSON object is reported and left alone.

Layer: interface helper. It imports only autocode_util, autocode_codex_settings and
autocode_captured_process; autocode_setup and autocode_doctor call it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

try:
    from . import autocode_captured_process as captured
    from . import autocode_codex_settings as codex_settings
    from . import autocode_util as util
except ImportError:
    import autocode_captured_process as captured
    import autocode_codex_settings as codex_settings
    import autocode_util as util

NAME = "autocode"
SKILL = Path(__file__).resolve().with_name("agent_skill") / "SKILL.md"
# Each change's state: what is there now.
MISSING, OUTDATED, PRESENT, UNREADABLE = "missing", "outdated", "present", "unreadable"
OFFERED = frozenset({MISSING, OUTDATED})
# Claude Code permission rules that let the agent run AutoCode's steps and MCP tools without a prompt each.
CLAUDE_RULES = ("Bash(autocode agent-step:*)", "mcp__autocode")
# The longest a client's own `mcp add` may take; it only writes its config file.
ADD_TIMEOUT = 60


@dataclass(frozen=True)
class Change:
    """One way AutoCode is added to one agent: its skill file or its MCP server entry."""

    client: str  # the agent, as a person names it
    kind: str  # "skill", "mcp" or "permissions"
    path: str  # the file this change writes, directly or through the client's command
    state: str  # MISSING, OUTDATED, PRESENT or UNREADABLE
    command: tuple[str, ...] = ()  # the client's own command that makes it; empty for a file AutoCode writes
    detail: str = ""

    @property
    def offered(self) -> bool:
        return self.state in OFFERED

    def describe(self) -> str:
        """What making this change does, as the question before it lists it."""
        if self.kind == "permissions":
            return f"{self.client}: allow AutoCode's steps without a prompt each ({', '.join(CLAUDE_RULES)} in {_short(self.path)})"
        what = "skill" if self.kind == "skill" else "MCP server"
        if self.command:
            return f"{self.client}: add the AutoCode {what} (runs `{' '.join(self.command)}`)"
        verb = "replace the older AutoCode skill in" if self.state == OUTDATED else "add the AutoCode " + what + " to"
        return f"{self.client}: {verb} {_short(self.path)}"

    def to_dict(self) -> dict:
        row = asdict(self)
        row["command"] = list(self.command)
        return row


def _short(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home) :] if path == home or path.startswith(home + os.sep) else path


def _skill_state(path: Path, shipped: bytes) -> str:
    try:
        return PRESENT if path.read_bytes() == shipped else OUTDATED
    except FileNotFoundError:
        return MISSING
    except OSError:
        return UNREADABLE


def _json_object(path: Path) -> dict | None:
    """The JSON object in ``path``; {} when there is no file or an empty one; None when it cannot be read as one."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _servers_state(servers) -> str:
    return PRESENT if isinstance(servers, dict) and NAME in servers else MISSING


def _claude_plugin(claude_dir: Path) -> bool:
    """Whether Claude Code has the autocode plugin, which carries the same skill."""
    installed = _json_object(claude_dir / "plugins" / "installed_plugins.json") or {}
    plugins = installed.get("plugins", installed)
    return isinstance(plugins, dict) and any(str(key).split("@")[0] == NAME for key in plugins)


def command(which=shutil.which) -> str:
    """The command an agent starts AutoCode's MCP server with: this machine's `autocode` by its full path,
    since an app opened from the desktop may not have the shell's PATH."""
    return which(NAME) or NAME


def plan(*, home: Path | None = None, environ=None, which=shutil.which, skill: Path = SKILL) -> list[Change]:
    """Each change that adds AutoCode to a coding agent found on this machine, with its state. Reads only."""
    home = Path.home() if home is None else Path(home)
    environ = os.environ if environ is None else environ
    shipped = skill.read_bytes()
    server = command(which)
    changes: list[Change] = []

    configured = environ.get("CLAUDE_CONFIG_DIR")
    claude_dir = Path(configured) if configured else home / ".claude"
    if which("claude") or claude_dir.is_dir():
        target = claude_dir / "skills" / NAME / "SKILL.md"
        if _claude_plugin(claude_dir):
            changes.append(Change("Claude Code", "skill", str(target), PRESENT, detail="from the autocode plugin"))
        else:
            changes.append(Change("Claude Code", "skill", str(target), _skill_state(target, shipped)))
        if which("claude"):
            config = (claude_dir if configured else home) / ".claude.json"
            found = _json_object(config)
            state = UNREADABLE if found is None else _servers_state(found.get("mcpServers"))
            add: tuple[str, ...] = ("claude", "mcp", "add", "--scope", "user", NAME, "--", server, "mcp")
            changes.append(Change("Claude Code", "mcp", str(config), state, add))
        settings = claude_dir / "settings.json"
        found = _json_object(settings)
        changes.append(
            Change("Claude Code", "permissions", str(settings), UNREADABLE if found is None else _rules_state(found))
        )

    codex_config = codex_settings.config_path({"CODEX_HOME": str(home / ".codex"), **environ})
    if which("codex") or codex_config.parent.is_dir():
        target = home / ".agents" / "skills" / NAME / "SKILL.md"
        changes.append(Change("Codex", "skill", str(target), _skill_state(target, shipped)))
        if which("codex"):
            try:
                servers = tomllib.loads(codex_config.read_text(encoding="utf-8")).get("mcp_servers")
                state = _servers_state(servers)
            except FileNotFoundError:
                state = MISSING
            except (OSError, ValueError):
                state = UNREADABLE
            add = ("codex", "mcp", "add", NAME, "--", server, "mcp")
            changes.append(Change("Codex", "mcp", str(codex_config), state, add))

    gemini_dir = home / ".gemini"
    agy_config = gemini_dir / "config"
    if which("agy") or any(
        (gemini_dir / name).is_dir() for name in ("antigravity", "antigravity-ide", "antigravity-cli", "config")
    ):
        target = agy_config / "skills" / NAME / "SKILL.md"
        if (agy_config / "plugins" / NAME / "skills" / NAME / "SKILL.md").is_file():
            changes.append(Change("Antigravity", "skill", str(target), PRESENT, detail="from the autocode plugin"))
        else:
            changes.append(Change("Antigravity", "skill", str(target), _skill_state(target, shipped)))
        config = agy_config / "mcp_config.json"
        found = _json_object(config)
        if which("agy"):
            state = UNREADABLE if found is None else _servers_state(found.get("mcpServers"))
            add = ("agy", "mcp", "add", NAME, "--", server, "mcp")
            changes.append(Change("Antigravity", "mcp", str(config), state, add))
        elif found is None:
            changes.append(Change("Antigravity", "mcp", str(config), UNREADABLE, detail="not a JSON object"))
        else:
            changes.append(Change("Antigravity", "mcp", str(config), _servers_state(found.get("mcpServers"))))

    cursor_dir = home / ".cursor"
    if cursor_dir.is_dir() or which("cursor") or which("cursor-agent"):
        config = cursor_dir / "mcp.json"
        found = _json_object(config)
        if found is None:
            changes.append(Change("Cursor", "mcp", str(config), UNREADABLE, detail="not a JSON object"))
        else:
            changes.append(Change("Cursor", "mcp", str(config), _servers_state(found.get("mcpServers"))))
    return changes


def _rules_state(settings: dict) -> str:
    allow = (settings.get("permissions") or {}).get("allow") if isinstance(settings.get("permissions"), dict) else None
    return PRESENT if isinstance(allow, list) and all(rule in allow for rule in CLAUDE_RULES) else MISSING


def _write_rules(path: Path) -> None:
    """Add ``CLAUDE_RULES`` to Claude Code's ``permissions.allow``, keeping everything else in the file."""
    found = _json_object(path)
    if found is None:
        raise ValueError(f"{_short(str(path))} is not a JSON object; it was left as it is")
    permissions = found.setdefault("permissions", {})
    allow = permissions.setdefault("allow", []) if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        raise ValueError(f'"permissions.allow" in {_short(str(path))} is not a list; it was left as it is')
    allow.extend(rule for rule in CLAUDE_RULES if rule not in allow)
    path.parent.mkdir(parents=True, exist_ok=True)
    util.replace_text(path, json.dumps(found, indent=2) + "\n")


def _write_mcp_servers(path: Path, server: str) -> None:
    found = _json_object(path)
    if found is None:
        raise ValueError(f"{_short(str(path))} is not a JSON object; it was left as it is")
    servers = found.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f'"mcpServers" in {_short(str(path))} is not an object; it was left as it is')
    servers[NAME] = {"command": server, "args": ["mcp"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    util.replace_text(path, json.dumps(found, indent=2) + "\n")


def _run(argv) -> tuple[int, str]:
    try:
        done = captured.run_metadata(
            list(argv), capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=ADD_TIMEOUT
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    return done.returncode, (done.stderr or done.stdout or "").strip()


def apply(changes, *, which=shutil.which, run=_run, skill: Path = SKILL) -> list[str]:
    """Make each offered change; one line per change saying what happened."""
    lines = []
    shipped = skill.read_text(encoding="utf-8")
    for change in changes:
        if not change.offered:
            continue
        name = change.describe().split(": ", 1)[1]
        try:
            if change.kind == "skill":
                target = Path(change.path)
                target.parent.mkdir(parents=True, exist_ok=True)
                util.replace_text(target, shipped)
            elif change.kind == "permissions":
                _write_rules(Path(change.path))
            elif change.command:
                code, said = run(change.command)
                if code != 0:
                    lines.append(f"✘ {change.client}: could not {name} (exit {code}): {said}")
                    continue
            else:
                _write_mcp_servers(Path(change.path), command(which))
        except (OSError, ValueError) as error:
            lines.append(f"✘ {change.client}: could not {name}: {error}")
            continue
        if change.kind == "permissions":
            lines.append(f"✔ {change.client}: allowed AutoCode's steps ({', '.join(CLAUDE_RULES)})")
            continue
        lines.append(
            f"✔ {change.client}: {'replaced' if change.state == OUTDATED else 'added'} the AutoCode "
            f"{'skill' if change.kind == 'skill' else 'MCP server'}"
        )
    return lines


def clients(changes) -> list[str]:
    """The agents ``changes`` name, in order, each once."""
    return list(dict.fromkeys(change.client for change in changes))


def summary(changes) -> str:
    """One line for each agent: whether it has AutoCode, and what is missing."""
    lines = []
    for client in clients(changes):
        mine = [change for change in changes if change.client == client]
        parts = []
        for change in mine:
            what = {"skill": "skill", "mcp": "MCP server", "permissions": "permission rules"}[change.kind]
            state = {PRESENT: "added", MISSING: "not added", OUTDATED: "older than this AutoCode"}.get(
                change.state, f"{_short(change.path)} could not be read"
            )
            parts.append(f"{what} {state}" + (f" ({change.detail})" if change.detail else ""))
        mark = "✔" if all(change.state == PRESENT for change in mine) else "•"
        lines.append(f"{mark} {client}: {', '.join(parts)}")
    return "\n".join(lines)


def offer(changes, *, ask, out=print, which=shutil.which, run=_run) -> bool:
    """Ask once whether to make the offered changes, listing each; make them on yes. True when any was made.

    Nothing outside the project is written without this question: ``--json`` and a run that is not in a
    terminal never call it.
    """
    wanted = [change for change in changes if change.offered]
    if not wanted:
        return False
    out(
        "Add AutoCode to verify changes in your coding agent. It can offer a check when it sees a risk.\n"
        + "\n".join(f"  - {change.describe()}" for change in wanted)
    )
    names = clients(wanted)
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    answer = ask(f"Add AutoCode to {listed}? [Y/n] ").strip().lower()
    if answer not in ("", "y", "yes"):
        out("Nothing was added. Run `autocode setup` again any time to add it.")
        return False
    lines = apply(wanted, which=which, run=run)
    out("\n".join(lines))
    if any(line.startswith("✔") for line in lines):
        out(
            'Restart your agent. In a Git repository, ask "Use AutoCode to verify this change." '
            "Your agent can offer a check for a specific risk. It uses your model account only when you ask "
            "for AutoCode or accept that offer."
        )
    return any(line.startswith("✔") for line in lines)
