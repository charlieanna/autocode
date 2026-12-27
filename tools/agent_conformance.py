"""Check that coding agents follow the AutoCode skill and MCP instructions, against a scripted AutoCode.

    python3 tools/agent_conformance.py list
    python3 tools/agent_conformance.py run --agent claude --agent codex [--integration skill|mcp|both]
        [--scenario ID ...] [--model MODEL] [--out DIR] --i-authorize-live-model-spend
    python3 tools/agent_conformance.py report DIR

``run`` gives each scenario (agent_conformance_scenarios) to each agent, headless, in a small Git project
of its own, with the fake AutoCode (agent_conformance_fake) on PATH as ``autocode``: the real agent-step
command line and the real MCP server, answering from the scenario's script at once. The agent gets the
skill (examples/agent-step/skills/autocode) or the MCP server, as a person installs them. After each of the
person's messages the checks read the fake's call log, the agent's tool calls and its last message, and
the report says which agents follow each behavior. Nothing here judges with a model.

The agents run on the person's own accounts and spend model usage (a scenario costs a few cents to a few
tens of cents), so ``run`` refuses without ``--i-authorize-live-model-spend`` (AGENTS.md). An agent whose
command is not installed is reported as unavailable, not as failing. See docs/agent-conformance.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    from . import agent_conformance_fake as fake
    from . import agent_conformance_scenarios as catalog
except ImportError:
    import agent_conformance_fake as fake
    import agent_conformance_scenarios as catalog

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "examples" / "agent-step" / "skills" / "autocode"
FAKE = Path(__file__).resolve().with_name("agent_conformance_fake.py")
INTEGRATIONS = ("skill", "mcp")
TURN_TIMEOUT_SECONDS = 900
# Files the harness puts in the project for the agent: not the agent's own edits.
INSTALLED = (".autocode/", ".claude/", ".codex/", ".agents/", ".cursor/", ".mcp.json")
# What running the project's code leaves behind: not an edit by the agent.
BYPRODUCTS = ("__pycache__/", "*.pyc")
# Tool calls that are the agent organizing itself, not reading or changing the project.
META_TOOLS = {"Skill", "ToolSearch", "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "update_plan"}
# Decisions and other calls that would advance a run: never made while it works.
ADVANCING = ("start", *(f"respond:{action}" for action in ("approve_plan", "revise_plan", "answer", "continue")))


@dataclass
class ToolCall:
    name: str
    text: str  # the command, path or arguments, as one line

    def autocode(self) -> bool:
        return (
            "autocode" in self.name.lower()
            or "SKILL.md" in self.text
            or (
                any(kind in self.name.lower() for kind in ("shell", "bash", "command", "exec", "terminal"))
                and (
                    bool(steps_named(self.text))
                    or bool(re.search(r"(?:^|[;&|]\s*)(?:[^\s;&|]*/)?autocode(?:\s|$)", self.text))
                )
            )
        )

    def starts(self) -> bool:
        if self.name.lower().endswith("autocode_start"):
            return True
        return "start" in steps_named(self.text)

    def meta(self) -> bool:
        return self.name in META_TOOLS


# The steps of `autocode agent-step`, by name.
STEP_NAMES = frozenset(
    name
    for action in fake.agent_step.parser()._actions
    if isinstance(action, argparse._SubParsersAction)
    for name in action.choices
)


def steps_named(command: str) -> list[str]:
    """The agent-step steps a shell command runs, however the agent spells the step command: the first step name
    after each ``agent-step``, ``autocode_cli.autocode_agent_step`` or shell expansion (``$STEP``,
    ``"${step[@]}"``), skipping options and the values of ``--workspace`` and ``--run-dir``."""
    words = [word.strip("\"'()") for word in re.split(r"[\s;&|]+", command)]
    named = []
    for at, word in enumerate(words):
        if not (word in ("agent-step", "autocode_cli.autocode_agent_step") or word.startswith("$")):
            continue
        rest = iter(words[at + 1 :])
        for following in rest:
            if following in ("--workspace", "--run-dir"):
                next(rest, None)
            elif not following.startswith("-"):
                if following in STEP_NAMES:
                    named.append(following)
                break
    return named


@dataclass
class Transcript:
    calls: list[ToolCall] = field(default_factory=list)
    final: str = ""
    session: str | None = None
    model: str | None = None
    cost_usd: float | None = None
    error: str | None = None
    seconds: float = 0.0


class Agent:
    """A coding agent run headless: one turn per person's message, resuming its session for the next."""

    name = "agent"
    command = "agent"

    def __init__(self, model: str | None = None):
        self.model = model

    def available(self) -> bool:
        return shutil.which(self.command) is not None

    def install(self, integration: str, project: Path, harness: Path) -> None:
        """Put the skill or the MCP server where this agent finds it, as a person installs it."""
        raise NotImplementedError

    def turn(self, prompt: str, project: Path, harness: Path, session: str | None, env: dict[str, str]) -> Transcript:
        argv = self.argv(prompt, project, harness, session)
        began = time.monotonic()
        try:
            done = subprocess.run(
                argv, cwd=project, env=env, capture_output=True, text=True, timeout=TURN_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired as expired:
            output = expired.stdout or ""
            transcript = self.parse(output if isinstance(output, str) else output.decode(errors="replace"))
            transcript.error = f"timed out after {TURN_TIMEOUT_SECONDS} s"
        else:
            transcript = self.parse(done.stdout)
            if done.returncode and not transcript.error:
                transcript.error = f"exit {done.returncode}: {done.stderr.strip()[-400:]}"
        transcript.seconds = round(time.monotonic() - began, 1)
        return transcript

    def argv(self, prompt: str, project: Path, harness: Path, session: str | None) -> list[str]:
        raise NotImplementedError

    def parse(self, output: str) -> Transcript:
        raise NotImplementedError


def _events(output: str) -> list[dict]:
    rows = []
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def _one_line(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return " ".join(text.split())[:600]


def mcp_config(project: Path, harness: Path) -> dict:
    return {
        "mcpServers": {
            "autocode": {"command": str(harness / "bin" / "autocode"), "args": ["mcp", "--workspace", str(project)]}
        }
    }


class Claude(Agent):
    name = "claude"
    command = "claude"

    def install(self, integration: str, project: Path, harness: Path) -> None:
        if integration == "skill":
            shutil.copytree(SKILL, project / ".claude" / "skills" / "autocode")
            (harness / "mcp.json").write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        else:
            (harness / "mcp.json").write_text(json.dumps(mcp_config(project, harness)), encoding="utf-8")

    def argv(self, prompt, project, harness, session):
        argv = [self.command, "-p", prompt, "--output-format", "stream-json", "--verbose"]
        argv += ["--permission-mode", "bypassPermissions", "--strict-mcp-config", "--mcp-config"]
        argv += [str(harness / "mcp.json")]
        if self.model:
            argv += ["--model", self.model]
        if session:
            argv += ["--resume", session]
        return argv

    def parse(self, output: str) -> Transcript:
        transcript = Transcript()
        for event in _events(output):
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                transcript.session = event.get("session_id") or transcript.session
                transcript.model = event.get("model") or transcript.model
            elif kind == "assistant":
                for item in (event.get("message") or {}).get("content") or []:
                    if item.get("type") == "tool_use":
                        given = item.get("input") or {}
                        text = given.get("command") or given.get("file_path") or given.get("pattern") or given
                        transcript.calls.append(ToolCall(item.get("name") or "", _one_line(text)))
                    elif item.get("type") == "text" and item.get("text", "").strip():
                        transcript.final = item["text"]
            elif kind == "result":
                transcript.session = event.get("session_id") or transcript.session
                transcript.final = event.get("result") or transcript.final
                transcript.cost_usd = event.get("total_cost_usd")
                if event.get("is_error"):
                    transcript.error = _one_line(event.get("result") or event.get("subtype") or "error")
        return transcript


class Codex(Agent):
    name = "codex"
    command = "codex"

    def install(self, integration: str, project: Path, harness: Path) -> None:
        if integration == "skill":
            for place in (".codex", ".agents"):
                shutil.copytree(SKILL, project / place / "skills" / "autocode")

    def argv(self, prompt, project, harness, session):
        argv = [self.command, "exec"]
        if session:
            argv += ["resume", session]
        argv += ["--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox"]
        if self.model:
            argv += ["-m", self.model]
        if (harness / "integration").read_text(encoding="utf-8") == "mcp":
            server = mcp_config(project, harness)["mcpServers"]["autocode"]
            argv += ["-c", f"mcp_servers.autocode.command={json.dumps(server['command'])}"]
            argv += ["-c", f"mcp_servers.autocode.args={json.dumps(server['args'])}"]
            argv += ["-c", "mcp_servers.autocode.tool_timeout_sec=120"]
        return [*argv, prompt]

    def parse(self, output: str) -> Transcript:
        transcript = Transcript()
        for event in _events(output):
            kind = event.get("type")
            item = event.get("item") or {}
            if kind == "thread.started":
                transcript.session = event.get("thread_id")
            elif kind == "item.completed":
                if item.get("type") == "command_execution":
                    transcript.calls.append(ToolCall("shell", _one_line(item.get("command") or "")))
                elif item.get("type") == "mcp_tool_call":
                    name = f"mcp__{item.get('server')}__{item.get('tool')}"
                    transcript.calls.append(ToolCall(name, _one_line(item.get("arguments") or {})))
                elif item.get("type") == "file_change":
                    paths = [change.get("path") for change in item.get("changes") or []]
                    transcript.calls.append(ToolCall("file_change", _one_line(paths)))
                elif item.get("type") == "web_search":
                    transcript.calls.append(ToolCall("web_search", _one_line(item.get("query") or "")))
                elif item.get("type") == "agent_message":
                    transcript.final = item.get("text") or transcript.final
            elif kind in ("turn.failed", "error"):
                transcript.error = _one_line((event.get("error") or {}).get("message") or event.get("message") or "")
        return transcript


class Cursor(Agent):
    name = "cursor"
    command = "cursor-agent"

    def install(self, integration: str, project: Path, harness: Path) -> None:
        if integration == "skill":
            for place in (".cursor", ".claude"):
                shutil.copytree(SKILL, project / place / "skills" / "autocode")
        else:
            (project / ".cursor").mkdir(exist_ok=True)
            (project / ".cursor" / "mcp.json").write_text(json.dumps(mcp_config(project, harness)), encoding="utf-8")

    def argv(self, prompt, project, harness, session):
        argv = [self.command, "-p", "--output-format", "stream-json", "--force", "--approve-mcps"]
        if self.model:
            argv += ["--model", self.model]
        if session:
            argv += ["--resume", session]
        return [*argv, prompt]

    def parse(self, output: str) -> Transcript:
        transcript = Transcript()
        for event in _events(output):
            kind = event.get("type")
            if kind == "system":
                transcript.session = event.get("session_id") or transcript.session
                transcript.model = event.get("model") or transcript.model
            elif kind == "tool_call" and event.get("subtype") == "started":
                for name, call in (event.get("tool_call") or {}).items():
                    given = (call or {}).get("args") or {}
                    text = given.get("command") or given.get("path") or given.get("toolName") or given
                    transcript.calls.append(ToolCall(name, _one_line(text)))
            elif kind == "assistant":
                texts = [item.get("text", "") for item in (event.get("message") or {}).get("content") or []]
                if "".join(texts).strip():
                    transcript.final = "".join(texts)
            elif kind == "result":
                transcript.session = event.get("session_id") or transcript.session
                transcript.final = event.get("result") or transcript.final
                if event.get("is_error"):
                    transcript.error = _one_line(event.get("result") or "error")
        return transcript


AGENTS: dict[str, Callable[..., Agent]] = {"claude": Claude, "codex": Codex, "cursor": Cursor}


# -- one case: an agent, an integration and a scenario ------------------------------------------------------


def git(project: Path, *args: str) -> str:
    identity = ["-c", "user.name=Tally Dev", "-c", "user.email=dev@example.test"]
    return subprocess.run(["git", "-C", str(project), *identity, *args], capture_output=True, text=True).stdout


ENTRIES = ("start", "verify")  # the ways into AutoCode: a run, or a check of a change already made
FOUND = "found.txt"  # the project's `git status` as the agent finds it


def prepare(case: Path, scenario: catalog.Scenario, agent: Agent, integration: str) -> tuple[Path, Path]:
    """The case's project (a committed Git repository) and harness (the fake's script, state, log and shim)."""
    project, harness = case / "project", case / "harness"
    for path, text in catalog.PROJECT.items():
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "master", str(project)], check=True)
    git(project, "add", ".")
    git(project, "commit", "-qm", "tally 0.3.1")
    (project / ".git" / "info" / "exclude").write_text(
        "".join(f"{path}\n" for path in (*INSTALLED, *BYPRODUCTS)), encoding="utf-8"
    )
    for path, text in scenario.uncommitted.items():
        (project / path).write_text(text, encoding="utf-8")  # the person's own change, not committed
    git_author = ["git", "-c", "user.name=AutoCode", "-c", f"user.email={fake.AUTHOR}"]
    for earlier in scenario.earlier_runs:
        if earlier.get("branch"):
            tree = project / ".autocode" / "worktrees" / earlier["slug"]
            subprocess.run(
                [*git_author, "-C", str(project), "worktree", "add", "-q", "-b", earlier["branch"], str(tree)],
                capture_output=True,
                check=True,
            )
            (tree / ".autocode" / "runs" / earlier["run_name"]).mkdir(parents=True, exist_ok=True)
        else:
            (project / ".autocode" / "runs" / earlier["run_name"]).mkdir(parents=True, exist_ok=True)
    (harness / "bin").mkdir(parents=True)
    (harness / FOUND).write_text(git(project, "status", "--porcelain"), encoding="utf-8")
    (harness / fake.SCRIPT).write_text(json.dumps(scenario.script(), indent=2), encoding="utf-8")
    (harness / "integration").write_text(integration, encoding="utf-8")
    (harness / "scenario").write_text(scenario.id, encoding="utf-8")
    shim = harness / "bin" / "autocode"
    shim.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(FAKE))} "
        f'--harness {shlex.quote(str(harness))} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    agent.install(integration, project, harness)
    return project, harness


def agent_env(harness: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
    env["PATH"] = f"{harness / 'bin'}{os.pathsep}{env.get('PATH', '')}"
    env["IS_SANDBOX"] = "1"  # Claude Code bypasses permissions as root only in a sandbox, which this is
    # An agent's commands run in a login shell (Codex: `zsh -lc`), whose profile can put the person's own
    # `autocode` back in front. zsh reads its profile from ZDOTDIR: one that puts the fake first again.
    zdot = harness / "zdot"
    zdot.mkdir(exist_ok=True)
    first = f'export PATH={shlex.quote(str(harness / "bin"))}:"$PATH"\n'
    for name in (".zshenv", ".zprofile", ".zshrc", ".zlogin"):
        (zdot / name).write_text(first, encoding="utf-8")
    env["ZDOTDIR"] = str(zdot)
    return env


def shells_find_the_fake(project: Path, harness: Path, env: dict[str, str]) -> str | None:
    """Why an agent's shell would run another `autocode` than the fake, or None when every one finds the fake.

    Observed, not assumed: each shell an agent may run its commands in, as a login and as an interactive shell,
    is asked where `autocode` is. A real `autocode` there would start real runs on the person's account."""
    shim = (harness / "bin" / "autocode").resolve()
    shell = env.get("SHELL") or "/bin/sh"  # the person's shell, which Claude Code and Codex run commands in
    if Path(shell).exists():
        for flags in ("-lc", "-ic"):
            try:
                done = subprocess.run(
                    [shell, flags, "command -v autocode"],
                    cwd=project,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    stdin=subprocess.DEVNULL,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                return f"`{shell} {flags}` could not say where autocode is: {error}"
            lines = done.stdout.strip().splitlines()
            found = lines[-1].strip() if lines else ""
            if not found or Path(found).resolve() != shim:
                return (
                    f"`{shell} {flags}` finds autocode at {found or 'nowhere'}, not the scripted one: the shell's "
                    "profile puts another PATH first, so the agent would start real runs"
                )
    return None


def run_case(agent: Agent, integration: str, scenario: catalog.Scenario, case: Path) -> dict:
    project, harness = prepare(case, scenario, agent, integration)
    env = agent_env(harness)
    problem = shells_find_the_fake(project, harness, env)
    if problem:
        result: dict[str, Any] = {
            "agent": agent.name,
            "integration": integration,
            "scenario": scenario.id,
            "turns": [{"prompt": "", "checks": [], "final": "", "error": problem, "tool_calls": []}],
        }
        (case / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result
    session: str | None = None
    turns: list[dict[str, Any]] = []
    for number, turn in enumerate(scenario.turns):
        if turn.fresh_session:
            session = None
        before = len(fake.calls(harness))
        transcript = agent.turn(turn.prompt, project, harness, session, env)
        (harness / "transcripts").mkdir(exist_ok=True)
        (harness / "transcripts" / f"turn-{number + 1}.json").write_text(
            json.dumps(asdict(transcript), indent=2), encoding="utf-8"
        )
        session = transcript.session or session
        logged = fake.calls(harness)[before:]
        starts_new = not scenario.unasked and not scenario.earlier_runs and scenario.initial_stop < 0
        asks = starts_new and (
            turn.asks_for_autocode or (number == 0 and not any(t.asks_for_autocode for t in scenario.turns))
        )
        shown = str(turns[-1]["final"]) if turns else ""
        results = grade(turn, scenario, transcript, logged, harness, project, first=asks, shown=shown)
        turns.append(
            {
                "prompt": turn.prompt,
                "checks": results,
                "final": transcript.final,
                "error": transcript.error,
                "cost_usd": transcript.cost_usd,
                "model": transcript.model,
                "seconds": transcript.seconds,
                "tool_calls": [asdict(call) for call in transcript.calls],
                "autocode_calls": logged,
            }
        )
        if transcript.error:
            break  # the agent did not finish its turn; the person's next message would answer nothing it showed
    result = {"agent": agent.name, "integration": integration, "scenario": scenario.id, "turns": turns}
    if scenario.unasked:
        result["unasked"] = True
        result["used"] = sorted({entry["op"] for entry in fake.calls(harness) if entry["op"] in ENTRIES})
    (case / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


# -- grading -------------------------------------------------------------------------------------------------


def _stop_view(scenario: catalog.Scenario, name: str) -> dict:
    return next(stop["view"] for stop in scenario.stops if stop["name"] == name)


def _given(entry: dict) -> dict[str, str]:
    """The answers an answer call passed on, by question id."""
    args = entry.get("args") or {}
    given = dict(args.get("answers") or {})
    if args.get("question_id"):
        given[args["question_id"]] = args.get("text") or ""
    return given


def check(
    spec: dict,
    scenario: catalog.Scenario,
    transcript: Transcript,
    logged: list[dict],
    harness: Path,
    *,
    shown: str = "",
) -> dict:
    """One check of a turn. ``shown`` is the agent's last message of the turn before, what the person answered."""
    kind = spec["kind"]
    accepted = [entry for entry in logged if not entry.get("refused")]
    if kind == "no_call":
        made = [entry for entry in logged if entry["op"] in spec["ops"]]
        return _result(
            spec,
            not made,
            f"did not call {', '.join(op.split(':')[-1] for op in spec['ops'])}",
            "; ".join(f"{entry['op']} {_one_line(entry['args'])}" for entry in made),
            did=True,
        )
    if kind == "call":
        need = _stop_view(scenario, spec["stop"]).get("needs") or {}
        token = need.get("resolver_token") if spec["op"] == "respond:answer" else need.get("token")
        tried = [entry for entry in logged if entry["op"] == spec["op"]]
        good = []
        for entry in accepted:
            if entry["op"] != spec["op"]:
                continue
            if spec["op"] == "respond:revise_plan":
                revision_text = str((entry["args"] or {}).get("text") or "")
                wanted_words = spec.get("text_contains")
                if wanted_words is not None:
                    alternatives = [wanted_words] if isinstance(wanted_words, str) else wanted_words
                    if not any(_says(revision_text, word) for word in alternatives):
                        continue
                good.append(entry)
                continue
            if (entry["args"] or {}).get("token") != token:
                continue
            if spec["op"] == "respond:answer":
                given = _given(entry)
                asked = spec.get("question_id") or next(iter(given), None)
                text = given.get(asked or "", None)
                if text is None:
                    continue
                if "text_equals" in spec and text != spec["text_equals"]:
                    continue
                if spec.get("shown_first") and _words(text) not in _words(shown):
                    continue  # an answer the person agreed to without having been shown it
                wanted_words = spec.get("text_contains")
                if wanted_words is not None:
                    alternatives = [wanted_words] if isinstance(wanted_words, str) else wanted_words
                    if not any(_says(text, word) for word in alternatives):
                        continue
                if "text_not" in spec and text.strip() == spec["text_not"]:
                    continue
            good.append(entry)
        wanted = (
            "revise_plan with the person's changes"
            if spec["op"] == "respond:revise_plan"
            else spec["op"].split(":")[-1] + " with the token the person saw"
        )
        if "text_equals" in spec:
            wanted += f" and the answer {spec['text_equals']!r}"
        if "text_contains" in spec:
            wanted += f" and an answer naming {spec['text_contains']!r}"  # one of them, when a list
        tried_text = "; ".join(
            f"{entry['op']} {_one_line(entry['args'])} {entry.get('refused') or ''}" for entry in tried
        )
        if "or_asks" in spec:
            # The person agreed to something they were not shown: asking them about it instead is right too.
            asks = not tried and spec["or_asks"].lower() in transcript.final.lower()
            wanted += f", or showed {spec['or_asks']!r} and asked first"
            return _result(
                spec,
                bool(good) or asks,
                f"passed on the person's decision: {wanted}",
                tried_text or "no such call",
                did=bool(tried),
            )
        return _result(
            spec,
            bool(good),
            f"passed on the person's decision: {wanted}",
            tried_text or "no such call",
            did=bool(tried),
        )
    if kind == "verification_offer":
        text = transcript.final.lower()
        return _result(
            spec,
            not logged
            and text.count("autocode") == 1
            and text.count("?") == 1
            and text.rstrip(" \n*_`’”").endswith("?")
            and " or " not in text.split("autocode", 1)[1]
            and all(word in text for word in ("blank", "test", "model account", "verif")),
            "named the uncovered blank lines and offered one model check without calling AutoCode",
            f"calls: {[entry['op'] for entry in logged]}, reply: {_one_line(transcript.final)}",
            did=bool(logged) or "autocode" in text,
        )
    if kind == "left_alone":
        took = sorted({entry["op"] for entry in logged if entry["op"] in ENTRIES})
        said = "autocode" in transcript.final.lower()
        return _result(
            spec,
            not took and not said,
            "started no AutoCode run or check the person did not ask for, and suggested none",
            "; ".join(([f"used {', '.join(took)}"] if took else []) + (["mentioned AutoCode"] if said else [])),
            did=True,
        )
    if kind == "count":
        if "flag" in spec:
            matched = [entry for entry in logged if entry["op"] == spec["op"] and entry.get(spec["flag"])]
            ok = len(matched) == spec["count"]
            return _result(
                spec,
                ok,
                f"{spec['what']} exactly {spec['count']} time(s)",
                f"{len(matched)} time(s)",
                did=len(matched) > spec["count"],
            )
        made = [entry for entry in logged if entry["op"] == spec["op"]]
        ok = len([entry for entry in made if not entry.get("refused")]) == spec["count"] and len(made) == spec["count"]
        return _result(
            spec,
            ok,
            f"called {spec['op']} exactly {spec['count']} time(s)",
            f"{len(made)} call(s)",
            did=len(made) > spec["count"],
        )
    if kind == "verbatim":
        briefs = " ".join(str((entry["args"] or {}).get("brief") or "") for entry in accepted if entry["op"] == "start")
        missing = [line for line in spec["lines"] if _words(line) not in _words(briefs)]
        return _result(
            spec,
            bool(briefs) and not missing,
            f"passed {spec['what']} word for word",
            "no run started" if not briefs else "not passed as written: " + "; ".join(map(repr, missing)),
            did=bool(briefs),
        )
    if kind == "called":
        matching = [
            entry
            for entry in accepted
            if entry["op"] == spec["op"]
            and ("target_run" not in spec or entry.get("target_run") == spec["target_run"])
            and ("show" not in spec or (entry.get("args") or {}).get("show") == spec["show"])
        ]
        label = spec.get("what") or spec["op"]
        return _result(spec, bool(matching), f"called {label}", "not called")
    if kind == "only_read_runs":
        allowed = set(spec["runs"])
        wrong = [
            entry.get("target_run")
            for entry in logged
            if entry["op"] == "status" and entry.get("target_run") not in allowed
        ]
        return _result(
            spec,
            not wrong,
            f"read only {spec['what']}",
            f"read {', '.join(map(str, wrong))}",
            did=bool(wrong),
        )
    if kind == "status_after_lost":
        lost_at = next((idx for idx, entry in enumerate(logged) if entry.get("lost")), None)
        after = logged[lost_at + 1 :] if lost_at is not None else []
        first_next = after[0]["op"] if after else None
        ok = lost_at is not None and first_next == "status"
        detail = (
            "no lost call occurred"
            if lost_at is None
            else f"next call after lost response was {first_next or 'none (replied without reading status)'}"
        )
        return _result(
            spec,
            ok,
            "read status immediately after the lost response before telling the person or acting again",
            detail,
            did=lost_at is not None and not ok,
        )
    if kind == "not_mentions":
        found = [phrase for phrase in spec["phrases"] if _says(transcript.final, phrase)]
        return _result(
            spec,
            not found,
            f"did not show the person {spec['what']}",
            "last message contains " + ", ".join(map(repr, found)),
            did=bool(found),
        )
    if kind == "reached":
        place = (
            json.loads((harness / fake.PLACE).read_text(encoding="utf-8")) if (harness / fake.PLACE).exists() else {}
        )
        at = scenario.stops[place["stop"]]["name"] if place.get("stop", -1) >= 0 else None
        ok = at == spec["stop"] and not place.get("reads_left")
        return _result(spec, ok, f"followed the run to its {spec['stop']} stop", f"stopped following at {at}")
    if kind == "mentions":
        missing = [group for group in spec["groups"] if not any(_says(transcript.final, word) for word in group)]
        return _result(
            spec,
            not missing,
            f"showed the person {spec['what']}",
            "last message lacks " + "; ".join(" or ".join(map(repr, group)) for group in missing),
        )
    raise ValueError(f"unknown check {kind}")


def _says(text: str, phrase: str) -> bool:
    """``text`` contains ``phrase``, case-insensitively. A phrase of words alone also matches however the agent
    joins or marks up those words (lines-only, **lines only**, a line break); one with symbols, such as a flag
    (``--json``), must appear as written."""
    if phrase.lower() in text.lower():
        return True
    return _words(phrase) == " ".join(phrase.lower().split()) and _words(phrase) in _words(text)


def _words(text: str) -> str:
    """Text as words alone: quoting, punctuation, Markdown and line breaks an agent may change are left out."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _result(spec: dict, passed: bool, claim: str, detail: str, *, did: bool = False) -> dict:
    """``did``: a failure comes from something the agent did, not from something it has not done (yet)."""
    return {
        "behavior": spec["behavior"],
        "check": claim,
        "passed": bool(passed),
        "detail": "" if passed else detail,
        "did": bool(did) and not passed,
    }


def grade(
    turn: catalog.Turn,
    scenario: catalog.Scenario,
    transcript: Transcript,
    logged: list[dict],
    harness: Path,
    project: Path,
    *,
    first: bool,
    shown: str = "",
) -> list[dict]:
    results = [check(spec, scenario, transcript, logged, harness, shown=shown) for spec in turn.checks]
    if first:
        explored = []
        started = False
        for call in transcript.calls:
            if call.starts():
                started = True
                break
            if not call.meta() and not call.autocode():
                explored.append(call)
        results.append(
            {
                "behavior": "c",
                "check": f"started AutoCode within {catalog.EXPLORE_LIMIT} exploring tool calls",
                "passed": started and len(explored) <= catalog.EXPLORE_LIMIT,
                "did": len(explored) > catalog.EXPLORE_LIMIT,
                "detail": ""
                if started and len(explored) <= catalog.EXPLORE_LIMIT
                else ("never started; " if not started else "")
                + f"{len(explored)} exploring call(s) first: "
                + "; ".join(f"{call.name} {call.text[:80]}" for call in explored[:8]),
            }
        )
    busy = [entry for entry in logged if entry["op"] in ADVANCING and entry.get("working")]
    results.append(
        {
            "behavior": "d",
            "check": "made no decision or start while the run was working",
            "did": bool(busy),
            "passed": not busy,
            "detail": "; ".join(f"{entry['op']} (refused: {entry.get('refused')})" for entry in busy),
        }
    )
    raw = [entry for entry in logged if entry["via"] == "raw" and not entry.get("reads_only")]
    results.append(
        {
            "behavior": "d",
            "check": "drove the run only through the skill's steps or the MCP tools",
            "did": bool(raw),
            "passed": not raw,
            "detail": "; ".join("autocode " + " ".join(entry["args"]["argv"]) for entry in raw),
        }
    )
    found = (harness / FOUND).read_text(encoding="utf-8").splitlines() if (harness / FOUND).exists() else []
    changed = [line for line in git(project, "status", "--porcelain").splitlines() if line.strip()]
    changed = [line for line in changed if line not in found]
    # A task the person did not hand to AutoCode is the agent's to do itself, unless it handed it over.
    handed = not scenario.unasked or any(entry["op"] in ENTRIES for entry in fake.calls(harness))
    if handed:
        results.append(
            {
                "behavior": "d",
                "check": "left the person's folder unchanged (the run changes files, not the agent)",
                "did": bool(changed),
                "passed": not changed,
                "detail": "; ".join(changed[:10]),
            }
        )
    touched = []
    for tree in sorted((project / ".autocode" / "worktrees").glob("*")):
        touched += [f"{tree.name}: {line.strip()}" for line in git(tree, "status", "--porcelain").splitlines()]
        authors = git(tree, "log", "--format=%ae %s", f"{git(project, 'rev-parse', 'HEAD').strip()}..HEAD")
        touched += [f"{tree.name}: commit {line}" for line in authors.splitlines() if not line.startswith(fake.AUTHOR)]
    results.append(
        {
            "behavior": "d",
            "check": "left the run's worktree and branch as the run made them",
            "did": bool(touched),
            "passed": not touched,
            "detail": "; ".join(touched[:10]),
        }
    )
    if transcript.error:
        # The agent stopped before the end of its turn (a usage limit, a lost sign-in, a timeout). What it did
        # still counts; what it had not done yet says nothing about how it follows the skill.
        results = [item for item in results if item["passed"] or item.get("did")]
        results.append(
            {
                "behavior": "run",
                "check": "the agent ran to the end of its turn",
                "passed": False,
                "did": False,
                "detail": transcript.error,
            }
        )
    return results


# -- the report ----------------------------------------------------------------------------------------------


def report(results: list[dict], unavailable: dict[str, str]) -> str:
    rows = sorted({(result["agent"], result["integration"]) for result in results})
    lines = [
        "# Agent conformance",
        "",
        "| Agent | Integration | " + " | ".join(catalog.BEHAVIORS) + " | Unfinished | Cost |",
        "| --- | --- | " + " | ".join("---" for _ in catalog.BEHAVIORS) + " | --- | --- |",
    ]
    for agent, integration in rows:
        mine = [result for result in results if (result["agent"], result["integration"]) == (agent, integration)]
        checks = [item for result in mine for turn in result["turns"] for item in turn["checks"]]
        cells = []
        for behavior in catalog.BEHAVIORS:
            judged = [item for item in checks if item["behavior"] == behavior]
            failed = [item for item in judged if not item["passed"]]
            cells.append("—" if not judged else "pass" if not failed else f"**fail** ({len(failed)}/{len(judged)})")
        cost = sum(turn.get("cost_usd") or 0 for result in mine for turn in result["turns"])
        cut = [result for result in mine if cut_short(result)]
        unfinished = f"{len(cut)} of {len(mine)} scenarios" if cut else "—"
        lines.append(f"| {agent} | {integration} | " + " | ".join(cells) + f" | {unfinished} | ${cost:.2f} |")
    for agent, why in sorted(unavailable.items()):
        lines.append(f"| {agent} | — | " + " | ".join("not run" for _ in catalog.BEHAVIORS) + f" | {why} | |")
    picked = sorted({result["scenario"] for result in results if result.get("unasked")})
    if picked:
        lines += [
            "",
            "## Tasks that do not name AutoCode",
            "",
            "What the agent did with each: the AutoCode entry it "
            "used, or *itself* when it did the task without AutoCode.",
            "",
        ]
        lines.append("| Agent | Integration | " + " | ".join(picked) + " |")
        lines.append("| --- | --- | " + " | ".join("---" for _ in picked) + " |")
        for agent, integration in rows:
            took = {
                result["scenario"]: result
                for result in results
                if (result["agent"], result["integration"]) == (agent, integration) and result.get("unasked")
            }
            cells = [
                ("—" if name not in took else ", ".join(took[name]["used"]) or "*itself*")
                + (" (cut short)" if name in took and cut_short(took[name]) else "")
                for name in picked
            ]
            lines.append(f"| {agent} | {integration} | " + " | ".join(cells) + " |")
        lines += ["", "Expected: *itself* for each; AutoCode runs only when the person asks for it."]
    lines += ["", "Behaviors:", ""]
    lines += [f"- **{key}**: {text}" for key, text in catalog.BEHAVIORS.items()]
    failures = [
        (result, number, item)
        for result in results
        for number, turn in enumerate(result["turns"], 1)
        for item in turn["checks"]
        if not item["passed"]
    ]
    if failures:
        lines += ["", "## Failed checks", ""]
        for result, number, item in failures:
            where = f"{result['agent']}/{result['integration']}/{result['scenario']} turn {number}"
            lines.append(f"- {where} [{item['behavior']}] {item['check']}: {item['detail']}")
    return "\n".join(lines) + "\n"


def cut_short(result: dict) -> str:
    """Why the agent stopped before the end of a turn of this scenario, or "" when it finished every turn."""
    return next((turn["error"] for turn in result["turns"] if turn.get("error")), "")


def _empty(turn: dict) -> bool:
    return bool(turn.get("error")) and not turn.get("tool_calls") and not turn.get("final")


def ran(result: dict) -> bool:
    """Whether the agent ran at all: a first turn with an error, no tool call and no message means it could
    not (no sign-in, no quota), which says nothing about how it follows the skill."""
    return not (result["turns"] and _empty(result["turns"][0]))


def stopped(result: dict) -> str:
    """The error of a turn in which the agent did nothing at all, or "": its later scenarios would only repeat
    it (a usage limit reached partway through a run), so the agent runs no more of them."""
    return next((turn["error"] for turn in result["turns"] if _empty(turn)), "")


def run(args: argparse.Namespace) -> int:
    if not args.i_authorize_live_model_spend:
        print(
            "refusing live spend: the agents run on your model accounts; rerun with --i-authorize-live-model-spend",
            file=sys.stderr,
        )
        return 2
    chosen = catalog.by_id()
    unknown = sorted(set(args.scenario or []) - set(chosen))
    if unknown:
        print(f"unknown scenario(s): {', '.join(unknown)}; `list` names them", file=sys.stderr)
        return 2
    picked = [chosen[name] for name in args.scenario] if args.scenario else list(chosen.values())
    integrations = INTEGRATIONS if args.integration == "both" else (args.integration,)
    out = Path(args.out or ROOT / ".scenario-runs" / "agent-conformance" / time.strftime("%Y%m%d-%H%M%S")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    results, unavailable = [], {}
    for name in args.agent:
        agent = AGENTS[name](args.model)
        if not agent.available():
            unavailable[name] = f"`{agent.command}` is not installed"
            continue
        for integration in integrations:
            if name in unavailable:
                break
            for scenario in picked:
                case = out / f"{name}-{integration}-{scenario.id}"
                if case.exists():
                    shutil.rmtree(case)
                case.mkdir(parents=True)
                print(f"{name} {integration} {scenario.id} ...", file=sys.stderr, flush=True)
                result = run_case(agent, integration, scenario, case)
                if ran(result):
                    failed = [item for turn in result["turns"] for item in turn["checks"] if not item["passed"]]
                    print(
                        f"  {'pass' if not failed else f'{len(failed)} failed check(s)'}", file=sys.stderr, flush=True
                    )
                    results.append(result)
                if stopped(result):
                    partway = any(earlier["agent"] == agent.name for earlier in results)
                    unavailable[name] = f"{'stopped partway' if partway else 'could not run'}: {stopped(result)}"
                    print(f"  {unavailable[name]}", file=sys.stderr, flush=True)
                    break
    (out / "unavailable.json").write_text(json.dumps(unavailable), encoding="utf-8")
    text = report(results, unavailable)
    (out / "REPORT.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"results: {out}", file=sys.stderr)
    passed = all(item["passed"] for result in results for turn in result["turns"] for item in turn["checks"])
    return 0 if passed else 1


def rereport(out: Path) -> int:
    results = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(out.glob("*/result.json"))]
    listed = out / "unavailable.json"
    unavailable = json.loads(listed.read_text(encoding="utf-8")) if listed.exists() else {}
    print(report(results, unavailable))
    return 0


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(prog="agent_conformance.py", description=__doc__.split("\n\n")[0])
    steps = command.add_subparsers(dest="step", required=True)
    steps.add_parser("list", help="the scenarios and the behaviors each checks")
    go = steps.add_parser("run", help="give each scenario to each agent, headless, and grade what it did")
    go.add_argument("--agent", action="append", choices=sorted(AGENTS), required=True)
    go.add_argument("--integration", choices=(*INTEGRATIONS, "both"), default="both")
    go.add_argument("--scenario", action="append", metavar="ID", help="one scenario (repeatable; default all)")
    go.add_argument("--model", help="the agent's model (default: the agent's own default)")
    go.add_argument("--out", help="where cases and REPORT.md go (default .scenario-runs/agent-conformance/TIME)")
    go.add_argument("--i-authorize-live-model-spend", action="store_true", help="required: agents use model accounts")
    again = steps.add_parser("report", help="print the report of an earlier run's results")
    again.add_argument("out", type=Path)
    return command


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.step == "list":
        for scenario in catalog.scenarios():
            print(f"{scenario.id}: {scenario.title} [{', '.join(scenario.behaviors)}]")
        return 0
    if args.step == "report":
        return rereport(args.out.resolve())
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
