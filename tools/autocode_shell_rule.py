"""Which shell permission rule decides a command, and the sentence a refused model-free check says.

OpenCode and Kilo bash permissions are ordered wildcard patterns, and the last one that matches a command
decides it. A restricted stage keeps the operator's effective rules, with each ask turned into a deny
(``providers.kilocode_policy.intersect``). When one of AutoCode's model-free checks was refused under them,
the pause said only "Native tool permissions deny the model-free conformance probe", so a person whose Kilo
settings ask before every command could not tell which command was refused or which rule refused it (live
runs, 2026-11-28: the shell probe's ``: >`` first, then ``/opt/homebrew/bin/git status --short``). The
refusal now names both, read from the policy the stage was given, never from the provider's stderr.
"""

from __future__ import annotations

import json
import re

MAX_COMMAND = 120


def matches(value: str, pattern: str) -> bool:
    """Native Wildcard.match: literals, ``*`` and ``?``, and a trailing `` *`` that also matches nothing."""
    escaped = re.escape(pattern.replace("\\", "/")).replace(r"\*", ".*").replace(r"\?", ".").replace(r"\ ", " ")
    if escaped.endswith(" .*"):
        escaped = escaped[:-3] + "( .*)?"
    return re.fullmatch(escaped, value.replace("\\", "/"), re.DOTALL) is not None


def deciding(command: str, rules) -> tuple[str, str] | None:
    """The ``(pattern, action)`` that decides ``command`` under ordered ``rules``, or None when none matches."""
    if isinstance(rules, str):
        return ("*", rules)
    if not isinstance(rules, dict):
        return None
    found = None
    for pattern, action in rules.items():
        if isinstance(pattern, str) and isinstance(action, str) and matches(command, pattern):
            found = (pattern, action)
    return found


def probe_command(args) -> str | None:
    """The shell command a native ``debug agent ... --tool bash --params JSON`` call ran, if it names one."""
    args = list(args)
    if len(args) != 4 or args[:2] != ["--tool", "bash"] or args[2] != "--params":
        return None
    try:
        params = json.loads(args[3])
    except (TypeError, ValueError):
        return None
    command = params.get("command") if isinstance(params, dict) else None
    return command if isinstance(command, str) else None


def agent_bash_rules(child, agent):
    """The bash permission AutoCode gave ``agent`` in this launch's inline configuration, if it set one."""
    for variable in ("KILO_CONFIG_CONTENT", "OPENCODE_CONFIG_CONTENT"):
        try:
            config = json.loads(child.get(variable) or "{}")
        except (TypeError, ValueError):
            continue
        definition = config.get("agent", {}).get(agent) if isinstance(config.get("agent"), dict) else None
        permission = definition.get("permission") if isinstance(definition, dict) else None
        if isinstance(permission, dict) and "bash" in permission:
            return permission["bash"]
    return None


def _shown(command: str) -> str:
    line = " ".join(command.split())
    return line if len(line) <= MAX_COMMAND else line[: MAX_COMMAND - 1] + "…"


def refusal(command: str | None, rules) -> str:
    """What the refusal names: the command, and the rule that decided it when the stage's policy shows one."""
    if not command:
        return ""
    said = f" It refused `{_shown(command)}`"
    rule = deciding(command, rules)
    if rule is None:
        said += ", which no rule in the stage's bash permission allows"
    else:
        said += f" under the rule `{rule[0]}`: {rule[1]}"
    return said + (
        ". A restricted stage keeps your provider's shell rules and treats each ask as a deny, so allow this "
        "command in the bash permission the stage's agent resolves (docs/providers.md, \"Selecting the shell "
        'policy for a trusted task")'
    )
