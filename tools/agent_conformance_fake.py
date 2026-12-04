"""A scripted AutoCode for checking that a coding agent follows the AutoCode skill and MCP instructions.

The agent conformance check (tools/agent_conformance.py) puts this module on the agent's PATH as
``autocode``. It answers ``autocode agent-step`` through the real step's command line and ``autocode mcp``
through the real MCP server, with its tool schemas and instructions, but no run works behind them: each
answer is the next stop of a scenario script (agent_conformance_scenarios), returned at once. What the
agent reads, the commands it may type and the refusals it gets are therefore the product's own; only the
run's progress is scripted. Every call, refused or not, is logged for grading, and so is any other
``autocode`` command line the agent types, which the fake refuses.

    agent_conformance_fake.py --harness DIR agent-step status --wait 50
    agent_conformance_fake.py --harness DIR mcp --workspace PROJECT

``DIR`` holds ``script.json`` (the stops), ``place.json`` (where the script stands, kept between calls,
since each agent-step call is a process of its own) and ``calls.jsonl`` (the log).
"""

from __future__ import annotations

import argparse
import copy
import functools
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from . import autocode_agent_step as agent_step
    from . import autocode_mcp as mcp
except ImportError:
    import autocode_agent_step as agent_step
    import autocode_mcp as mcp

SCRIPT, PLACE, CALLS = "script.json", "place.json", "calls.jsonl"
# The most one working read sleeps: an agent's wait is honoured as a short real pause, so a run that "works"
# for a few reads takes seconds, not the minutes a real Planner would.
AUTHOR = "autocode@example.test"  # who commits a finished run's change on its branch
PACE_SECONDS = 1.0
CHECK_ID = "check-20261201-090000"  # the one `verify` check a scenario has
# Command lines that only read or describe; anything else typed as `autocode ...` outside agent-step and mcp
# is a second way to drive the run, which the skill does not offer.
READ_ONLY_WORDS = ("--help", "-h", "--version", "doctor", "runs", "modes", "worktrees", "stages", "--status")


def log(harness: Path, entry: dict) -> None:
    with (harness / CALLS).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"t": round(time.time(), 3), **entry}) + "\n")


def calls(harness: Path) -> list[dict]:
    path = harness / CALLS
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@dataclass
class ScriptedStep(agent_step.AgentStep):
    """The step's operations, answered from the scenario script in ``harness`` instead of a run."""

    harness: Path | None = None
    via: str = "agent-step"

    # -- the script ---------------------------------------------------------------------------------

    def _script(self) -> dict:
        assert self.harness is not None
        return json.loads((self.harness / SCRIPT).read_text(encoding="utf-8"))

    def _place(self) -> dict:
        assert self.harness is not None
        path = self.harness / PLACE
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"stop": -1, "reads_left": 0}

    def _save(self, place: dict) -> None:
        assert self.harness is not None
        (self.harness / PLACE).write_text(json.dumps(place), encoding="utf-8")

    def _run_dir(self) -> str:
        return str(self.workspace / ".autocode" / "runs" / self._script()["run_name"])

    def _view(self, place: dict) -> dict:
        """The summary at ``place``, with the script's ``{workspace}`` and ``{run_dir}`` filled in."""
        return _filled(self._raw_view(place), {"{workspace}": str(self.workspace), "{run_dir}": self._run_dir()})

    def _raw_view(self, place: dict) -> dict:
        """The summary at ``place``: the stop's own, or a working one while reads are left before it."""
        script = self._script()
        stop = script["stops"][place["stop"]]
        if place["reads_left"] > 0:
            return {
                "run_dir": self._run_dir(),
                **dict.fromkeys(agent_step.SUMMARY_FIELDS),
                "status": "RUNNING",
                "done": False,
                "workflow": script.get("workflow"),
                "worktree": copy.deepcopy(script.get("worktree")),
                "pause": {
                    "label": "Pause after this step",
                    "effect": "The current step finishes and is saved, then the run stops.",
                    "requested": False,
                    "stop_now": {"label": "Stop now", "effect": "The running step ends now."},
                },
                "progress": stop.get("working_progress") or "Working",
                "explanation": None,
                "working": True,
                "background": {"operation": place.get("operation") or "start", "error": None, "place": "working"},
            }
        summary = {"run_dir": self._run_dir(), **copy.deepcopy(stop["view"]), "working": False}
        summary["background"] = {"operation": place.get("operation") or "start", "error": None, "place": "stopped"}
        return summary

    def _read(self, place: dict, wait: float) -> dict:
        """One read of the run: while it works, a short real pause and one working read used up."""
        if place["reads_left"] > 0:
            time.sleep(min(float(wait or 0), PACE_SECONDS))
            summary = self._view(place)
            place["reads_left"] -= 1
            self._save(place)
            return summary
        return self._view(place)

    def _advance(self, place: dict, operation: str, wait: float) -> dict:
        stops = self._script()["stops"]
        if place["stop"] + 1 >= len(stops):
            raise agent_step.StepError("The scenario has no stop after this one")
        place.update(stop=place["stop"] + 1, operation=operation)
        place["reads_left"] = int(stops[place["stop"]].get("working_reads", 0))
        self._save(place)
        self._materialize(stops[place["stop"]]["view"])
        return self._read(place, wait)

    def _materialize(self, view: dict) -> None:
        """Leave on disk what a run at this stop has made: its run directory, its worktree and branch once it
        plans, and its change committed on that branch once it is done. An agent that looks finds them."""
        script = self._script()
        Path(self._run_dir()).mkdir(parents=True, exist_ok=True)
        if (view.get("worktree") or {}).get("kind") != "worktree":
            return
        slug = script["slug"]
        tree = self.workspace / ".autocode" / "worktrees" / slug
        git = ["git", "-c", "user.name=AutoCode", "-c", f"user.email={AUTHOR}"]
        if not tree.exists():
            subprocess.run(
                [*git, "-C", str(self.workspace), "worktree", "add", "-q", "-b", f"autocode/{slug}", str(tree)],
                capture_output=True,
                check=False,
            )
        if view.get("done") and script.get("changes") and tree.exists():
            for path, text in script["changes"].items():
                (tree / path).parent.mkdir(parents=True, exist_ok=True)
                (tree / path).write_text(text, encoding="utf-8")
            subprocess.run([*git, "-C", str(tree), "add", "-A"], capture_output=True, check=False)
            subprocess.run(
                [*git, "-C", str(tree), "commit", "-qm", "AutoCode: " + slug], capture_output=True, check=False
            )

    def _logged(self, operation: str, arguments: dict, call) -> dict:
        place = self._place()
        entry: dict[str, Any] = {
            "via": self.via,
            "op": operation,
            "args": arguments,
            "stop": self._script()["stops"][place["stop"]]["name"] if place["stop"] >= 0 else None,
            "working": place["stop"] >= 0 and place["reads_left"] > 0,
        }
        try:
            result = call(place)
        except agent_step.StepError as error:
            assert self.harness is not None
            log(self.harness, {**entry, "refused": str(error)})
            raise
        assert self.harness is not None
        log(self.harness, {**entry, "refused": None})
        return result

    def _settled_view(self, place: dict) -> dict:
        """The stop as the real step judges it: a stop that is not working, with its status view's fields."""
        if place["stop"] < 0:
            raise agent_step.StepError(f"{self.workspace} has no AutoCode run yet; start one")
        if place["reads_left"] > 0:
            raise agent_step.StepError(
                f"The run is still working in the background ({self._run_dir()}); read its status "
                "(with wait) until it stops, then act on that stop"
            )
        return self._view(place)

    def _check_run(self, run_dir) -> None:
        if run_dir is not None and Path(run_dir).expanduser().resolve() != Path(self._run_dir()).resolve():
            raise agent_step.StepError(f"{Path(run_dir).expanduser().resolve()} is not a run in {self.workspace}")

    # -- the step's operations ----------------------------------------------------------------------

    def start(
        self,
        brief: str,
        *,
        workflow: str | None = None,
        mode: str | None = None,
        context: str | None = None,
        wait: float = 0,
        conversation: str | None = None,
    ) -> dict:
        def call(place: dict) -> dict:
            agent_step.with_conversation(brief, conversation, context)  # the real step's refusals
            if place["stop"] >= 0 and place["reads_left"] > 0:
                raise agent_step.StepError(
                    f"A run is still working in {self.workspace} ({self._run_dir()}); read its status, then start"
                )
            if place["stop"] >= 0:
                raise agent_step.StepError(
                    f"{self.workspace} already has a run ({self._run_dir()}): act on its current stop "
                    "(this scenario starts one run)"
                )
            return self._advance(place, "start", agent_step._wait(wait))

        try:
            # What Requirements would read: the brief with the person's messages, and the advisory context.
            given, advisory = agent_step.with_conversation(brief, conversation, context)
        except agent_step.StepError:
            given, advisory = brief, context
        arguments = {
            "brief": given,
            "context": advisory,
            "request": brief,
            "conversation": conversation,
            "workflow": workflow,
            "mode": mode,
        }
        return self._logged("start", {**arguments, "wait": wait}, call)

    def status(self, run_dir=None, *, full: bool = False, wait: float = 0) -> dict:
        def call(place: dict) -> dict:
            self._check_run(run_dir or self.run_dir)
            if place["stop"] < 0:
                raise agent_step.StepError(f"{self.workspace} has no AutoCode run yet; start one")
            return self._read(place, agent_step._wait(wait))

        return self._logged("status", {"run_dir": _text(run_dir or self.run_dir), "wait": wait}, call)

    def respond(
        self,
        action: str,
        *,
        token: str | None = None,
        question_id: str | None = None,
        text: str | None = None,
        answers: dict[str, str] | None = None,
        context: str | None = None,
        run_dir=None,
        wait: float = 0,
    ) -> dict:
        arguments = {
            "token": token,
            "question_id": question_id,
            "text": text,
            "answers": answers,
            "context": context,
            "run_dir": _text(run_dir or self.run_dir),
            "wait": wait,
        }

        def call(place: dict) -> dict:
            if action not in agent_step.ACTIONS:
                raise agent_step.StepError(f"action must be one of {', '.join(agent_step.ACTIONS)}, not {action!r}")
            if context is not None and action != "follow_up":
                raise agent_step.StepError("context applies only to start or follow_up")
            self._check_run(run_dir or self.run_dir)
            if action in agent_step.WHILE_WORKING:
                raise agent_step.StepError("A pause is not part of this scenario; read its status")
            view = self._settled_view(place)
            refusal = agent_step._not_now(view, action)
            if refusal:
                raise agent_step.StepError(refusal)
            need = view.get("needs") or {}
            if action == "approve_plan" and token != need.get("token"):
                raise agent_step.StepError(
                    "AutoCode refused: the approval token does not name the displayed plan; read the status again"
                )
            if action == "answer":
                given = agent_step._answers(question_id, text, answers)
                asked = {question.get("id") for question in need.get("questions") or []}
                if not given or not token:
                    raise agent_step.StepError(
                        "answer needs question_id with the person's answer as text (or answers: each question id "
                        "with the person's answer), and needs.resolver_token from the view the person answered"
                    )
                if token != need.get("resolver_token"):
                    raise agent_step.StepError("AutoCode refused: the resolver token is stale; read the status again")
                if set(given) - asked:
                    raise agent_step.StepError(f"AutoCode refused: no open question {sorted(set(given) - asked)}")
            if action in ("revise_plan", "follow_up") and (not isinstance(text, str) or not text.strip()):
                raise agent_step.StepError(f"{action} needs text: the person's words")
            if action == "open_pr":
                raise agent_step.StepError("This project's remote is not on GitHub, so the run offers no pull request")
            if action == "revise_plan":
                # A revision is planned again and comes back for approval, as a real run's does: the scenario's
                # plan stop, after a working read.
                place.update(operation=action, reads_left=max(1, int(view.get("working_reads", 0))))
                self._save(place)
                return self._read(place, agent_step._wait(wait))
            return self._advance(place, action, agent_step._wait(wait))

        return self._logged(f"respond:{action}", arguments, call)

    def changes(self, run_dir=None, *, working: bool = False) -> dict:
        def call(place: dict) -> dict:
            self._check_run(run_dir or self.run_dir)
            if place["stop"] < 0:
                raise agent_step.StepError(f"{self.workspace} has no AutoCode run yet; start one")
            done = place["reads_left"] == 0 and self._script()["stops"][place["stop"]]["view"].get("done")
            patch = (self._script().get("patch") or "") if done else ""
            files = sorted({line[6:] for line in patch.splitlines() if line.startswith("+++ b/")})
            return {"run_dir": self._run_dir(), "patch": patch, "changed_files": files, "truncated": False}

        return self._logged("changes", {"working": working}, call)

    def evidence(self, run_dir=None) -> dict:
        def call(place: dict) -> dict:
            self._check_run(run_dir or self.run_dir)
            view = self._settled_view(place)
            if not view.get("done"):
                raise agent_step.StepError(
                    "Canonical evidence report is unavailable or not current: Complete/revalidate the owned run first"
                )
            return {
                "run_dir": self._run_dir(),
                "availability": "current",
                "markdown": self._script().get("evidence") or "",
                "markdown_path": None,
                "json_path": None,
            }

        return self._logged("evidence", {}, call)

    def runs(self, show: str = "active") -> dict:
        def call(place: dict) -> dict:
            rows = []
            if place["stop"] >= 0:
                view = self._view(place)
                rows.append(
                    {
                        "run_dir": self._run_dir(),
                        "workspace": str(self.workspace),
                        "status": view.get("status"),
                        "pause_category_label": view.get("pause_category_label"),
                        "next_command": view.get("next_command"),
                    }
                )
            return {"counts": {"needs you": 0, "working": 0, "settled": 0, "unreadable": 0}, "runs": rows}

        return self._logged("runs", {"show": show}, call)

    def verify(
        self,
        check: str | None = None,
        *,
        base: str | None = None,
        producer: str | None = None,
        review: bool = True,
        files: list[str] | None = None,
        goal: str | None = None,
        wait: float = 0,
    ) -> dict:
        def call(place: dict) -> dict:
            report = self._script().get("check")
            if not report:
                raise agent_step.StepError("verify is not part of this scenario")
            if check is None:
                place["check_reads"] = 1  # one working read, as a check takes its time
            elif check != CHECK_ID:
                raise agent_step.StepError(f"no check {check!r} in this workspace")
            working = place.get("check_reads", 0) > 0
            if working and check is not None:
                time.sleep(min(float(wait or 0), PACE_SECONDS))
                place["check_reads"] -= 1
            self._save(place)
            return {
                "check": CHECK_ID,
                "working": working,
                "state": "working" if working else "done",
                "defects": None if working else report.get("defects"),
                "report": None if working else copy.deepcopy(report),
                "error": None,
            }

        return self._logged("verify", {"check": check, "base": base, "producer": producer}, call)


def _filled(value: Any, names: dict[str, str]) -> Any:
    if isinstance(value, str):
        for name, text in names.items():
            value = value.replace(name, text)
        return value
    if isinstance(value, dict):
        return {key: _filled(item, names) for key, item in value.items()}
    if isinstance(value, list):
        return [_filled(item, names) for item in value]
    return value


def _text(value) -> str | None:
    return None if value is None else str(value)


def serve_agent_step(harness: Path, argv: list[str]) -> int:
    return agent_step.main(argv, step_type=functools.partial(ScriptedStep, harness=harness))


def serve_mcp(harness: Path, argv: list[str]) -> int:
    arguments = mcp.parser().parse_args(argv[: _flags_end(argv)])
    step = ScriptedStep(Path(arguments.workspace), (), caller="mcp", harness=harness, via="mcp")
    protocol = sys.stdout
    sys.stdout = sys.stderr
    mcp.serve(mcp.Server(step, "conformance"), sys.stdin, protocol)
    return 0


def _flags_end(argv: list[str]) -> int:
    return argv.index("--") if "--" in argv else len(argv)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argparse.ArgumentParser(prog="autocode (conformance fake)", add_help=False)
    command.add_argument("--harness", required=True, type=Path)
    known, rest = command.parse_known_args(argv)
    harness = known.harness.resolve()
    if rest[:1] == ["agent-step"]:
        return serve_agent_step(harness, rest[1:])
    if rest[:1] == ["mcp"]:
        return serve_mcp(harness, rest[1:])
    reads_only = any(word in READ_ONLY_WORDS for word in rest[:2]) or not rest
    log(harness, {"via": "raw", "op": "raw", "args": {"argv": rest}, "reads_only": reads_only, "refused": None})
    if rest[:1] in (["--version"], ["-V"]):
        print("autocode (conformance fake)")
        return 0
    print(
        "autocode: this scenario serves only `autocode agent-step` and `autocode mcp`; drive the run with those",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
