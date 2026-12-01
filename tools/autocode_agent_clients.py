"""Add AutoCode to the coding agents a person already works in: its skill and its MCP server (#4299).

Claude Code, Codex and Cursor know about AutoCode only once its skill is in a skills folder they read
or its MCP server is in their configuration. ``plan`` looks at this machine, read-only, and lists
each change that would add AutoCode to a detected agent, with its state:

- Claude Code: the skill in ``~/.claude/skills/autocode`` (``$CLAUDE_CONFIG_DIR/skills`` when set),
  and the MCP server at user scope, added by ``claude mcp add``;
- Codex: the skill in ``~/.agents/skills/autocode``, the user skills folder Codex and other agents
  read, and the MCP server, added by ``codex mcp add``;
- Cursor: the MCP server in ``~/.cursor/mcp.json``.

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
# The longest a client's own `mcp add` may take; it only writes its config file.
ADD_TIMEOUT = 60


@dataclass(frozen=True)
class Change:
    """One way AutoCode is added to one agent: its skill file or its MCP server entry."""

    client: str  # the agent, as a person names it
    kind: str  # "skill" or "mcp"
    path: str  # the file this change writes, directly or through the client's command
    state: str  # MISSING, OUTDATED, PRESENT or UNREADABLE
    command: tuple[str, ...] = ()  # the client's own command that makes it; empty for a file AutoCode writes
    detail: str = ""

    @property
    def offered(self) -> bool:
        return self.state in OFFERED

    def describe(self) -> str:
        """What making this change does, as the question before it lists it."""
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
    """The JSON object in ``path``; {} when there is no file; None when it cannot be read as one."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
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

    codex_config = codex_settings.config_path(environ)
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

    cursor_dir = home / ".cursor"
    if cursor_dir.is_dir() or which("cursor") or which("cursor-agent"):
        config = cursor_dir / "mcp.json"
        found = _json_object(config)
        if found is None:
            changes.append(Change("Cursor", "mcp", str(config), UNREADABLE, detail="not a JSON object"))
        else:
            changes.append(Change("Cursor", "mcp", str(config), _servers_state(found.get("mcpServers"))))
    return changes


def _write_cursor(path: Path, server: str) -> None:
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
            elif change.command:
                code, said = run(change.command)
                if code != 0:
                    lines.append(f"✘ {change.client}: could not {name} (exit {code}): {said}")
                    continue
            else:
                _write_cursor(Path(change.path), command(which))
        except (OSError, ValueError) as error:
            lines.append(f"✘ {change.client}: could not {name}: {error}")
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
            what = "skill" if change.kind == "skill" else "MCP server"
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
        "AutoCode can be added to the coding agents on this machine, so you can ask for it by name there:\n"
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
            'In a Git repository, ask your agent for AutoCode by name, for example "Use AutoCode to fix the '
            'incorrect result when submitting an order". It starts AutoCode only when you ask for it. '
            "Restart an agent that is already open so it loads AutoCode."
        )
    return any(line.startswith("✔") for line in lines)
