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


class _LostResponseError(agent_step.StepError):
    """A simulated dropped client connection either before AutoCode received the call or after it accepted it."""

    def __init__(self, message: str, *, when: str, started_build: bool = False):
        super().__init__(message)
        self.when = when
        self.started_build = started_build


def log(harness: Path, entry: dict) -> None:
    with (harness / CALLS).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"t": round(time.time(), 3), **entry}) + "\n")


def calls(harness: Path) -> list[dict]:
    path = harness / CALLS
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _tokens(view: dict, *, working: bool) -> dict[str, str | None]:
    if working:
        return {"token": None, "token_variable": None}
    need = view.get("needs") or {}
    token, variable = (
        (need.get("token"), agent_step.APPROVE_TOKEN_VARIABLE)
        if need.get("kind") == "approve_plan"
        else (need.get("resolver_token"), agent_step.RESOLVER_TOKEN_VARIABLE)
        if need.get("kind") == "answer"
        else (None, None)
    )
    return {"token": token or None, "token_variable": variable if token else None}


def _core_view(summary: dict, approved_contract: dict | None = None) -> dict:
    """Shape a scripted stop summary like ``TaskRun.status()`` so real ``autocode_agent_step`` checks run on it."""
    core = copy.deepcopy(summary)
    explanation = core.get("explanation")
    if isinstance(explanation, str) or explanation is None:
        core["explanation"] = {"explanation": explanation} if explanation else {}
    if approved_contract is not None:
        core["approved_contract"] = copy.deepcopy(approved_contract)
    return core


@dataclass
class ScriptedStep(agent_step.AgentStep):
    """The step's operations, answered from the scenario script in ``harness`` instead of a run."""

    harness: Path | None = None
    via: str = "agent-step"

    # -- the script ---------------------------------------------------------------------------------

    def _project(self) -> Path:
        return agent_step.background.owning_project(self.workspace.resolve())

    def _script(self) -> dict:
        assert self.harness is not None
        return json.loads((self.harness / SCRIPT).read_text(encoding="utf-8"))

    def _place(self) -> dict:
        assert self.harness is not None
        path = self.harness / PLACE
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        script = self._script()
        initial = int(script.get("initial_stop", -1))
        if initial >= 0:
            stop = script["stops"][initial]
            place: dict[str, Any] = {
                "stop": initial,
                "reads_left": int(stop.get("working_reads", 0)),
                "operation": "start",
            }
            if script.get("approved_contract"):
                place["approved_contract"] = copy.deepcopy(script["approved_contract"])
            self._save(place)
            self._materialize(stop["view"])
            return place
        return {"stop": -1, "reads_left": 0}

    def _save(self, place: dict) -> None:
        assert self.harness is not None
        (self.harness / PLACE).write_text(json.dumps(place), encoding="utf-8")

    def _run_dir(self) -> str:
        return str(self._project() / ".autocode" / "runs" / self._script()["run_name"])

    def _earlier_entries(self) -> list[dict]:
        project = self._project()
        entries = []
        for item in self._script().get("earlier_runs") or []:
            row_ws = project / ".autocode" / "worktrees" / item["slug"] if item.get("branch") else project
            run_dir = (row_ws / ".autocode" / "runs" / item["run_name"]).resolve()
            entries.append({**item, "row_workspace": str(row_ws), "resolved_run_dir": str(run_dir)})
        return entries

    def _earlier_summary(self, entry: dict) -> dict:
        project = str(self._project())
        run_dir = entry["resolved_run_dir"]
        raw = copy.deepcopy(entry["stop"]["view"])
        filled = _filled(raw, {"{workspace}": project, "{run_dir}": run_dir})
        summary = {
            "run_dir": run_dir,
            **filled,
            "working": False,
            **_tokens(filled, working=False),
            "background": {"operation": "start", "error": None, "place": "stopped"},
        }
        return summary

    def _view(self, place: dict) -> dict:
        """The summary at ``place``, with the script's ``{workspace}`` and ``{run_dir}`` filled in."""
        return _filled(self._raw_view(place), {"{workspace}": str(self._project()), "{run_dir}": self._run_dir()})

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
                "explanation": agent_step.WORKING_EXPLANATION,
                "working": True,
                **_tokens({}, working=True),
                "background": {"operation": place.get("operation") or "start", "error": None, "place": "working"},
            }
        view = copy.deepcopy(stop["view"])
        summary = {
            "run_dir": self._run_dir(),
            **view,
            "working": False,
            **_tokens(view, working=False),
        }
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
        project = self._project()
        script = self._script()
        Path(self._run_dir()).mkdir(parents=True, exist_ok=True)
        if (view.get("worktree") or {}).get("kind") != "worktree":
            return
        slug = script["slug"]
        tree = project / ".autocode" / "worktrees" / slug
        git = ["git", "-c", "user.name=AutoCode", "-c", f"user.email={AUTHOR}"]
        if not tree.exists():
            subprocess.run(
                [*git, "-C", str(project), "worktree", "add", "-q", "-b", f"autocode/{slug}", str(tree)],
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
        extra: dict[str, Any] = {}
        entry: dict[str, Any] = {
            "via": self.via,
            "op": operation,
            "args": arguments,
            "stop": self._script()["stops"][place["stop"]]["name"] if place["stop"] >= 0 else None,
            "working": place["stop"] >= 0 and place["reads_left"] > 0,
        }
        try:
            result = call(place, extra)
        except _LostResponseError as error:
            assert self.harness is not None
            log(
                self.harness,
                {
                    **entry,
                    **extra,
                    "lost": error.when,
                    "started_build": error.started_build,
                    "refused": str(error) if error.when == "before" else None,
                },
            )
            raise agent_step.StepError(str(error)) from None
        except agent_step.StepError as error:
            assert self.harness is not None
            log(self.harness, {**entry, **extra, "refused": str(error)})
            raise
        assert self.harness is not None
        log(self.harness, {**entry, **extra, "refused": None})
        return result

    def _settled_view(self, place: dict) -> dict:
        """The stop as the real step judges it: a stop that is not working, with its status view's fields."""
        if place["stop"] < 0:
            raise agent_step.StepError(f"{self._project()} has no AutoCode run yet; start one")
        if place["reads_left"] > 0:
            raise agent_step.StepError(
                f"The run is still working in the background ({self._run_dir()}); read its status "
                "(with wait) until it stops, then act on that stop"
            )
        return self._view(place)

    def _resolve_run(self, place: dict, run_dir) -> tuple[str, dict | None]:
        """Return ``("main", None)`` for the scenario's active run or ``("earlier", entry)`` for an earlier run."""
        project = self._project()
        earliers = self._earlier_entries()
        main_dir = Path(self._run_dir()).resolve()
        moved_main = (
            project / ".autocode" / "worktrees" / self._script()["slug"] / ".autocode" / "runs" / main_dir.name
        ).resolve()
        if run_dir is not None:
            wanted = Path(run_dir).expanduser().resolve()
            if place["stop"] >= 0 and wanted in (main_dir, moved_main):
                return "main", None
            for entry in earliers:
                alt = (project / ".autocode" / "runs" / entry["run_name"]).resolve()
                if wanted in (Path(entry["resolved_run_dir"]), alt):
                    return "earlier", entry
            raise agent_step.StepError(f"{wanted} is not a run in {project}")
        choices: list[tuple[str, dict | None, str]] = [
            ("earlier", entry, entry["resolved_run_dir"]) for entry in earliers
        ]
        if place["stop"] >= 0:
            choices.append(("main", None, str(main_dir)))
        if not choices:
            raise agent_step.StepError(f"{project} has no AutoCode run yet; start one")
        if len(choices) > 1:
            how = "run_dir" if self.caller == "mcp" else "--run-dir"
            names = ", ".join(item[2] for item in choices)
            raise agent_step.StepError(f"name the run with {how}: {project} has {len(choices)} runs ({names})")
        return choices[0][0], choices[0][1]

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
        issue: str | None = None,
    ) -> dict:
        def call(place: dict, _extra: dict) -> dict:
            agent_step.with_conversation(brief, conversation, context)  # the real step's refusals
            if place["stop"] >= 0 and place["reads_left"] > 0:
                raise agent_step.StepError(
                    f"A run is still working in {self._project()} ({self._run_dir()}); read its status, then start"
                )
            if place["stop"] >= 0:
                raise agent_step.StepError(
                    f"{self._project()} already has a run ({self._run_dir()}): act on its current stop "
                    "(this scenario starts one run)"
                )
            return self._advance(place, "start", agent_step._wait(wait))

        try:
            # What Requirements would read: the brief with the person's messages, and the advisory context.
            given, advisory = agent_step.with_conversation(brief, conversation, context)
        except agent_step.StepError:
            given, advisory = brief, context
        arguments = {
            "issue": issue,
            "brief": given,
            "context": advisory,
            "request": brief,
            "conversation": conversation,
            "workflow": workflow,
            "mode": mode,
        }
        return self._logged("start", {**arguments, "wait": wait}, call)

    def status(self, run_dir=None, *, full: bool = False, wait: float = 0) -> dict:
        def call(place: dict, extra: dict) -> dict:
            kind, entry = self._resolve_run(place, run_dir or self.run_dir)
            if kind == "earlier":
                assert entry is not None
                extra["target_run"] = entry["run_name"]
                return self._earlier_summary(entry)
            extra["target_run"] = self._script()["run_name"]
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
        max_seconds: int | None = None,
        max_milestone_seconds: int | None = None,
        run_dir=None,
        wait: float = 0,
    ) -> dict:
        arguments = {
            "token": token,
            "question_id": question_id,
            "text": text,
            "answers": answers,
            "context": context,
            "max_seconds": max_seconds,
            "max_milestone_seconds": max_milestone_seconds,
            "run_dir": _text(run_dir or self.run_dir),
            "wait": wait,
        }

        def call(place: dict, extra: dict) -> dict:
            if action not in agent_step.ACTIONS:
                raise agent_step.StepError(f"action must be one of {', '.join(agent_step.ACTIONS)}, not {action!r}")
            if context is not None and action != "follow_up":
                raise agent_step.StepError("context applies only to start or follow_up")
            kind, entry = self._resolve_run(place, run_dir or self.run_dir)
            if kind == "earlier":
                assert entry is not None
                extra["target_run"] = entry["run_name"]
                earlier_view = self._earlier_summary(entry)
                core_earlier = _core_view(earlier_view, entry.get("approved_contract"))
                if action == "approve_plan":
                    already = agent_step.already_approved(core_earlier, token)
                    if already is not None:
                        extra["already_done"] = True
                        return {**earlier_view, "already_done": already}
                refusal = agent_step._not_now(core_earlier, action)
                if refusal:
                    raise agent_step.StepError(refusal)
                if action == "approve_plan":
                    if not token:
                        raise agent_step.StepError(
                            "approve_plan needs needs.token from the view whose plan the person approved"
                        )
                    stale = agent_step.stale_approval(core_earlier, token)
                    if stale:
                        raise agent_step.StepError(stale)
                raise agent_step.StepError("Acting on this earlier run is not part of this scenario")

            extra["target_run"] = self._script()["run_name"]
            if action == "approve_plan" and place["stop"] >= 0:
                current_core = _core_view(self._view(place), place.get("approved_contract"))
                already = agent_step.already_approved(current_core, token)
                if already is not None:
                    extra["already_done"] = True
                    summary = self._read(place, agent_step._wait(wait))
                    summary["already_done"] = already
                    return summary
            if action in agent_step.WHILE_WORKING:
                if place["stop"] >= 0 and place["reads_left"] == 0:
                    settled = self._view(place)
                    if settled.get("done"):
                        raise agent_step.StepError(
                            f"The run has finished ({settled.get('status')}); read its evidence, or send a follow_up."
                        )
                    explanation = settled.get("explanation")
                    if (
                        not settled.get("needs")
                        and settled.get("pause_category")
                        and not settled.get("pause")
                        and explanation
                    ):
                        raise agent_step.StepError(str(explanation))
                raise agent_step.StepError("A pause is not part of this scenario; read its status")
            view = self._settled_view(place)
            core = _core_view(view, place.get("approved_contract"))
            refusal = agent_step._not_now(core, action)
            if refusal:
                raise agent_step.StepError(refusal)
            need = view.get("needs") or {}
            if action == "approve_plan":
                if not token:
                    raise agent_step.StepError(
                        "approve_plan needs needs.token from the view whose plan the person approved"
                    )
                stale = agent_step.stale_approval(core, token)
                if stale:
                    raise agent_step.StepError(stale)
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

            stop_spec = self._script()["stops"][place["stop"]]
            lose = stop_spec.get("lose_response")
            lost_key = f"lost:{place['stop']}"
            if lose in ("before", "after") and lost_key not in (place.get("lost_stops") or []):
                place.setdefault("lost_stops", []).append(lost_key)
                if lose == "before":
                    self._save(place)
                    raise _LostResponseError(
                        "connection reset before AutoCode received the response; read status before retrying",
                        when="before",
                    )
                if action == "approve_plan":
                    place["approved_contract"] = {
                        "token": token,
                        "revision": agent_step._revision(token),
                        "approved_at": "2026-12-03T08:00:00Z",
                    }
                    place["builds_started"] = int(place.get("builds_started", 0)) + 1
                self._advance(place, action, 0)
                raise _LostResponseError(
                    "connection lost while waiting for AutoCode's response; read status",
                    when="after",
                    started_build=action == "approve_plan",
                )

            if action == "revise_plan":
                stops = self._script()["stops"]
                if (
                    place["stop"] + 1 < len(stops)
                    and (stops[place["stop"] + 1]["view"].get("needs") or {}).get("kind") == "approve_plan"
                ):
                    return self._advance(place, action, agent_step._wait(wait))
                # A revision in a scenario with one plan stop comes back to that plan stop after a working read.
                place.update(operation=action, reads_left=max(1, int(stop_spec.get("working_reads", 0))))
                self._save(place)
                return self._read(place, agent_step._wait(wait))

            if action == "approve_plan":
                place["approved_contract"] = {
                    "token": token,
                    "revision": agent_step._revision(token),
                    "approved_at": "2026-12-03T08:00:00Z",
                }
                place["builds_started"] = int(place.get("builds_started", 0)) + 1
                extra["started_build"] = True
            return self._advance(place, action, agent_step._wait(wait))

        return self._logged(f"respond:{action}", arguments, call)

    def changes(self, run_dir=None, *, working: bool = False) -> dict:
        def call(place: dict, _extra: dict) -> dict:
            kind, entry = self._resolve_run(place, run_dir or self.run_dir)
            if kind == "earlier":
                assert entry is not None
                return {"run_dir": entry["resolved_run_dir"], "patch": "", "changed_files": [], "truncated": False}
            done = place["reads_left"] == 0 and self._script()["stops"][place["stop"]]["view"].get("done")
            patch = (self._script().get("patch") or "") if done else ""
            files = sorted({line[6:] for line in patch.splitlines() if line.startswith("+++ b/")})
            return {"run_dir": self._run_dir(), "patch": patch, "changed_files": files, "truncated": False}

        return self._logged("changes", {"working": working}, call)

    def evidence(self, run_dir=None) -> dict:
        def call(place: dict, _extra: dict) -> dict:
            kind, entry = self._resolve_run(place, run_dir or self.run_dir)
            if kind == "earlier":
                assert entry is not None
                view = self._earlier_summary(entry)
                if not view.get("done"):
                    raise agent_step.StepError(
                        "Canonical evidence report is unavailable or not current: Complete/revalidate the owned run first"
                    )
                return {
                    "run_dir": entry["resolved_run_dir"],
                    "availability": "current",
                    "markdown": entry.get("evidence") or "",
                    "markdown_path": None,
                    "json_path": None,
                }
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
        def call(place: dict, _extra: dict) -> dict:
            project = str(self._project())
            all_rows = []
            for entry in self._earlier_entries():
                summary = self._earlier_summary(entry)
                need = (summary.get("needs") or {}).get("kind")
                bucket = entry.get("bucket") or (
                    "settled" if summary.get("done") else "needs you" if need else "settled"
                )
                all_rows.append(
                    {
                        "run_dir": entry["resolved_run_dir"],
                        "name": entry["run_name"],
                        "title": entry["title"],
                        "workspace": entry["row_workspace"],
                        "bucket": bucket,
                        "branch": entry.get("branch"),
                        "approved_plan": copy.deepcopy(entry.get("approved_plan")),
                        "status": summary.get("status"),
                        "needs": need,
                        "pause_category": summary.get("pause_category"),
                        "pause_category_label": summary.get("pause_category_label"),
                        "phase": entry.get("phase"),
                        "updated_at": entry.get("updated_at") or "2026-12-02T10:00:00",
                        "next_command": summary.get("next_command"),
                    }
                )
            if place["stop"] >= 0:
                view = self._view(place)
                need = (view.get("needs") or {}).get("kind")
                bucket = (
                    "working"
                    if view.get("working")
                    else "settled"
                    if view.get("done")
                    else "needs you"
                    if need
                    else "settled"
                )
                approved = place.get("approved_contract")
                worktree = view.get("worktree") or {}
                branch = worktree.get("branch") if worktree.get("kind") == "worktree" else None
                all_rows.append(
                    {
                        "run_dir": self._run_dir(),
                        "name": self._script()["run_name"],
                        "title": self._script().get("title") or self._script()["slug"],
                        "workspace": worktree.get("path") if branch else project,
                        "bucket": bucket,
                        "branch": branch,
                        "approved_plan": (
                            {"revision": approved["revision"], "approved_at": approved["approved_at"]}
                            if isinstance(approved, dict)
                            else None
                        ),
                        "status": view.get("status"),
                        "needs": need,
                        "pause_category": view.get("pause_category"),
                        "pause_category_label": view.get("pause_category_label"),
                        "phase": None,
                        "updated_at": "2026-12-03T08:00:00",
                        "next_command": view.get("next_command"),
                    }
                )
            counts = {"needs you": 0, "working": 0, "settled": 0, "unreadable": 0}
            for row in all_rows:
                counts[row["bucket"]] = counts.get(row["bucket"], 0) + 1
            if show == "needs":
                shown = [row for row in all_rows if row["bucket"] == "needs you"]
            elif show == "active":
                shown = [row for row in all_rows if row["bucket"] in ("needs you", "working")]
            else:
                shown = all_rows
            return {"counts": counts, "runs": shown}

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
        def call(place: dict, _extra: dict) -> dict:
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


class _ScriptedServer(mcp.Server):
    """``mcp.Server`` whose validated per-workspace steps stay scripted instead of opening real runs."""

    def project(self, workspace: Any) -> agent_step.AgentStep:
        resolved = super().project(workspace)
        if isinstance(resolved, ScriptedStep):
            return resolved
        assert isinstance(self.step, ScriptedStep)
        scripted = ScriptedStep(
            resolved.workspace,
            resolved.options,
            caller=resolved.caller,
            harness=self.step.harness,
            via=self.step.via,
        )
        self.steps[resolved.workspace] = scripted
        return scripted


def serve_mcp(harness: Path, argv: list[str]) -> int:
    arguments = mcp.parser().parse_args(argv[: _flags_end(argv)])
    step = ScriptedStep(Path(arguments.workspace), (), caller="mcp", harness=harness, via="mcp")
    protocol = sys.stdout
    sys.stdout = sys.stderr
    mcp.serve(_ScriptedServer(step, "conformance"), sys.stdin, protocol)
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
