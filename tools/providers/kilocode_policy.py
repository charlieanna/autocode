"""Intersect ordinary Kilo stages with the operator's effective tool permissions.

Only model-free native debug commands resolve policy. Read-only verification uses
our qualified kernel shell, and so does planning (owner decision 2026-10-21); planning
report recovery has no tools. Unknown tools stay denied.
"""

import json
import re
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

from . import env_prep, kilocode_probe

try:
    from .. import autocode_captured_process as captured
    from .. import autocode_publish_guard as publish_guard
    from .. import autocode_shell_rule as shell_rule
    from .. import autocode_tool_containment as containment
    from .. import autocode_tool_handoff as tool_handoff
    from .. import autocode_workspace_links as workspace_links
except ImportError:
    import autocode_captured_process as captured
    import autocode_publish_guard as publish_guard
    import autocode_shell_rule as shell_rule
    import autocode_tool_containment as containment
    import autocode_tool_handoff as tool_handoff
    import autocode_workspace_links as workspace_links

READ_TOOLS = ("read", "glob", "grep", "list")
# Writable stage work stays in the one session whose commands/reports the core
# can authenticate. Delegation, interactive gates and unknown tools stay denied.
WRITE_TOOLS = (*READ_TOOLS, "bash", "edit", "todowrite", "todoread", "lsp", "webfetch", "websearch", "codesearch")
# Stock Kilo resolves bash and edit to ask, expecting `kilo run --auto` to answer them while
# enforcing explicit denies. AutoCode confines stages with its kernel shell, publish_guard and
# workspace-link rules, so bash/edit asks become allow while explicit denies and read asks (such
# as *.env) stay denied.
GRANT_ASK_TOOLS = ("bash", "edit")


def intersect(rules, tools):
    """Restrict an ordered effective native policy, granting bash/edit asks as --auto does while keeping denies."""
    if not isinstance(rules, list) or not rules:
        raise ValueError("Kilo readonly launch requires effective native permission rules")
    result = {"*": "deny"}
    for tool in tools:
        patterns = {}
        ask_action = "allow" if tool in GRANT_ASK_TOOLS else "deny"
        for row in rules:
            if (
                not isinstance(row, dict)
                or any(not isinstance(row.get(key), str) for key in ("permission", "pattern", "action"))
                or row["action"] not in ("allow", "ask", "deny")
            ):
                raise ValueError("Kilo returned an unsupported native permission rule")
            pattern = re.escape(row["permission"]).replace(r"\*", ".*").replace(r"\?", ".")
            if re.fullmatch(pattern, tool):
                patterns.pop(row["pattern"], None)
                patterns[row["pattern"]] = ask_action if row["action"] == "ask" else row["action"]
        result[tool] = patterns or {"*": "deny"}
    result["external_directory"] = "deny"
    return result


def _policy_answer(stdout) -> bool:
    """Whether a debug command's answer is a whole JSON object, the only answer worth keeping."""
    try:
        return isinstance(json.loads(stdout), dict)
    except (TypeError, ValueError):
        return False


def effective_agent(argv, child, workspace, *, cache=None):
    """Resolve this local launch's actual agent; an optional cache lasts one readiness call only."""
    # A remote server or inherited session could apply different tool grants.
    if any(arg in ("--attach", "--continue", "-c") or arg.startswith("--attach=") for arg in argv):
        raise ValueError("Restricted Kilo stages require a fresh local provider, not attach/continue")
    argv = list(argv)
    for option in ("--agent", "--session", "--model"):
        for index, argument in enumerate(argv):
            if argument.startswith(option + "="):
                argv[index : index + 1] = [option, argument[len(option) + 1 :]]
                break
        if argv.count(option) > 1 or option in argv and argv.index(option) + 1 >= len(argv):
            raise ValueError("Restricted Kilo launch has an ambiguous " + option)
    executable = shutil.which(argv[0], path=child.get("PATH", ""))
    if not executable:
        raise RuntimeError("Kilo readonly launch cannot find the configured executable")
    selected = argv[argv.index("--agent") + 1] if "--agent" in argv else None
    key = (str(Path(executable).resolve()), selected, tuple(sorted(child.items())), str(Path(workspace).resolve()))
    allowance = kilocode_probe.PROBE_SECONDS * (1 if selected is not None else 2)
    with captured.custody.group(timeout=allowance):
        if cache is not None and key in cache:
            return argv, cache[key]

        observe = kilocode_probe.observer()

        def debug(*args):
            words = [executable, "debug", *args]
            # Asked through the kept checks (env_prep), keyed by the executable, the environment (which carries
            # any KILO_CONFIG_CONTENT), the folder and Kilo's settings and agent definitions there and in its
            # config folder: a changed default or permission is asked again, an unchanged one costs no Kilo start.
            result = kilocode_probe.probe(
                words,
                lambda seconds: env_prep.preflight_run(
                    words,
                    child,
                    complete=_policy_answer,
                    cwd=workspace,
                    capture_output=True,
                    text=True,
                    timeout=seconds,
                ),
                observe=observe,
            )
            if result.returncode:
                raise RuntimeError("Kilo readonly policy could not be resolved before launch")
            value = json.loads(result.stdout)
            if not isinstance(value, dict):
                raise ValueError("Kilo debug policy must be a JSON object")
            return value

        if selected is not None:
            original = debug("agent", selected)
        else:
            # Each debug command is a Kilo start, and `probe` bounds the whole set of attempts rather than each
            # one. The usual default agent's policy is read alongside the config; it is used only when the config
            # names that agent. Both are kept answers only while nothing they depend on changed (above).
            with ThreadPoolExecutor(max_workers=2) as pool:
                usual = pool.submit(copy_context().run, debug, "agent", "code")
                selected = debug("config").get("default_agent") or "code"
                if selected != "code":
                    usual.cancel()
                original = usual.result() if selected == "code" else debug("agent", selected)
        if cache is not None:
            cache[key] = original
        return argv, original


def _permission_match(value, pattern):
    """Native Wildcard.match semantics (autocode_shell_rule.matches)."""
    return shell_rule.matches(value, pattern)


def require_capture(policy, *, role, capture_command):
    """Check only the required capture prefix; this grants no future shell-command permission."""
    if not isinstance(capture_command, str) or not capture_command.strip():
        raise ValueError("Kilo tool readiness requires the runner's capture command")
    rule = shell_rule.deciding(capture_command, policy["bash"])
    if rule is None or rule[1] != "allow":
        raise containment.NativePermissionDenied(
            f"Kilo {role}: Native tool permissions deny the required capture command; "
            "configure the selected Kilo agent to allow AutoCode capture in its bash permissions. "
            "Explicit operator deny permissions remain unchanged; no provider request was launched"
        )


def _deny_outside_links(policy, workspace):
    """Deny the file tools every workspace link that leads outside the workspace.

    Kilo's ``external_directory`` judges the path as written, so its ``edit`` wrote through a tracked
    link into a sibling directory while its ``read`` of the same path was refused (live run 2026-11-17).
    A deny is the last matching pattern, so it holds over an operator's allow; it never grants anything.
    The shell stays under the operator's bash rules, which a path pattern cannot narrow.
    """
    for name, directory in workspace_links.outside(workspace):
        for tool in ("read", "edit"):
            rules = policy.get(tool)
            if not isinstance(rules, dict):
                continue
            for pattern in workspace_links.patterns(workspace, name, directory):
                rules.pop(pattern, None)
                rules[pattern] = "deny"


def restrict(
    argv, child, workspace, *, role, request=None, report_recovery=False, write_stage=False, locked_boundary=None
):
    if write_stage and report_recovery:
        raise ValueError("A writable Kilo stage cannot use a read-only tool boundary")
    if locked_boundary is not None and (
        write_stage or report_recovery or request is not None or "--session" not in argv
    ):
        raise ValueError("A locked report correction resumes the session of its own read-only contained stage")
    argv, original = effective_agent(argv, child, workspace)
    prompt = original.get("prompt")
    if prompt is not None and not isinstance(prompt, str):
        raise ValueError("Kilo effective agent prompt must be a string")
    steps = original.get("steps")
    if steps is not None and (type(steps) is not int or steps < 1):
        raise ValueError("Kilo effective agent steps must be a positive integer")
    if report_recovery and request is not None and request.get("disable_tools") is not True:
        raise ValueError("Report recovery cannot grant a verification shell")
    # A kernel request narrows any stage to its contained shell (#3770): a writer then edits through that shell,
    # whose writes the kernel confines to the workspace, as an OpenCode writer does.
    permitted = (
        ()
        if report_recovery
        else ("bash",)
        if request is not None or locked_boundary is not None
        else WRITE_TOOLS
        if write_stage
        else READ_TOOLS
    )
    policy = intersect(original.get("permission"), permitted)
    if "bash" in policy:
        # No stage changes GitHub or pushes, whatever the operator's shell allows (autocode_publish_guard).
        policy["bash"] = publish_guard.bash_permission(policy["bash"])
        require_capture(
            policy, role=role, capture_command=tool_handoff.capture_command(child.get("AUTOCODE_OUTPUT_MODE"))
        )
    if write_stage and request is None:
        # Kilo's action-only permissions reject pattern objects (and can discard
        # the entire inline config). Collapse only an unconditional rule; a
        # patterned rule cannot be represented here, so it remains denied.
        for tool in ("todowrite", "todoread", "webfetch", "websearch"):
            rules = policy[tool]
            policy[tool] = rules["*"] if set(rules) == {"*"} else "deny"
        _deny_outside_links(policy, workspace)
    config = json.loads(child["KILO_CONFIG_CONTENT"])
    agents = config.get("agent", {})
    if not isinstance(agents, dict):
        raise ValueError("Kilo inline agents must be an object")
    name = "autocode_" + role + "_" + uuid.uuid4().hex
    config["agent"] = {
        **agents,
        name: {
            "description": "AutoCode restricted " + role,
            "mode": "primary",
            "permission": policy,
            "model": argv[argv.index("--model") + 1],
            **({"prompt": prompt} if prompt is not None else {}),
            **({"steps": steps} if steps is not None else {}),
        },
    }
    child["KILO_CONFIG_CONTENT"] = json.dumps(config)
    argv = list(argv)
    if "--agent" in argv:
        index = argv.index("--agent")
        del argv[index : index + 2]
    argv += ["--agent", name]
    # Session permissions can override an agent's restrictions. Never reuse a
    # previous unrestricted session across this boundary. The one exception is a report correction of a
    # contained stage: its own session, resumed with its own tools and a shell locked to run nothing.
    if locked_boundary is not None:
        child, _ = containment.configure_locked_report_correction(
            argv,
            child,
            workspace,
            locked_boundary=locked_boundary,
            transport="kilocode",
            resolved_shell_policy=policy,
        )
        return argv, child
    if "--session" in argv:
        index = argv.index("--session")
        del argv[index : index + 2]
    if request is not None:
        child, _ = containment.configure(
            argv,
            child,
            workspace,
            allow_write=write_stage,
            request=request,
            role=role,
            transport="kilocode",
            resolved_shell_policy=policy,
        )
    return argv, child
