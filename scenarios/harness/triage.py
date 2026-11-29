"""A triage model that picks each later stage's model and level, for measuring it against the fixed routes.

The owner asked (2026-11-29) whether a model reading the task right after Requirements, or the plan after the
Planner, should choose the models the remaining stages run, and asked for it to be measured before AutoCode does
anything of the kind. This is the measuring half only, in the harness: a profile with a ``triage`` entry
(``scenarios/harness/profiles.py``) runs the same catalog task with the triage model's picks in place of the
profile's routes, and the run's oracle scores it like any other.

At the chosen moment the driver asks the triage model once, through the Claude Code CLI with no tools, which of
the allowed models and levels each remaining stage should run. Its answer is checked against the same rules the
fixed routes keep, so the experiment never measures a route AutoCode would refuse or the owner ruled out:

- a checker never runs the model it checks (the Plan Reviewer against the Planner, the Tester and the Completion
  Reviewer against the Builder), and never a weaker one (the owner's rule: no weaker model checks stronger work);
- only the models and levels in ``MODELS`` and ``LEVELS``.

An answer that breaks a rule, or no answer, keeps the profile's routes, and says why. The picks reach the run only
through the public CLI: ``--stage-model STAGE MODEL LEVEL`` for each changed route while the run is stopped
between stages, and the Investigator's run flag on the next launch. The driver's own flags are updated to match,
so a later launch never passes the old model back. Everything (the question, the answer, its cost, what was
applied and why) is written to ``triage.json`` in the evidence directory.

The two moments:

- ``requirements``: the first launch, and every launch until triage, passes ``--pause-after-stage``, so the run
  stops at the boundary after Requirements' handoff, before the Planner's first draft. The triage model reads the
  request and what Requirements understood (the status view's ``requirements``), and picks every stage after it.
- ``plan``: at the plan approval stop, before the approval, it reads the exported plan and picks every stage after
  planning.

Black box like the rest of the harness: only `autocode` commands and the status view, nothing from tools/.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

ENV = "SCENARIO_TRIAGE"  # the profile's triage entry as JSON, set by driver.live_setup
FILE = "triage.json"  # in the evidence directory
PAUSE = "--pause-after-stage"
FIRST_DRAFTS = ("planner_draft", "draft_plan")
REQUIREMENTS_REVIEW = "requirements-review-"  # Requirements' own confirmation, as driver.REQUIREMENTS_REVIEW

# Claude Code models, weakest first; a checker's model must come later in this list than its producer's.
MODELS = {
    "haiku": "claude-haiku-4-5-20251001",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
}
STRENGTH = list(MODELS)
LEVELS = ("low", "medium", "high")
PRICES = {"haiku": "$1 in / $5 out per million tokens", "sonnet": "$3 / $15", "opus": "$5 / $25"}

# The stages each moment picks, as AutoCode's --stage-model route names (the Investigator is a run flag).
STAGES = {
    "requirements": (
        "planner",
        "plan_reviewer",
        "builder",
        "tester",
        "completion",
        "task_planner",
        "investigator",
    ),
    "plan": ("builder", "tester", "completion", "task_planner", "investigator"),
}
JOBS = {
    "planner": "Planner: writes the plan (milestones, files, acceptance criteria)",
    "plan_reviewer": "Plan Reviewer: checks the Planner's plan before the person approves it",
    "builder": "Builder: writes the code and tests",
    "tester": "Tester: runs and judges the Builder's tests and evidence",
    "completion": "Completion Reviewer: decides whether the task is done",
    "task_planner": "Resolver: decides what to do when a stage fails or a finding stays open (runs only then)",
    "investigator": "Investigator: works out why a stage stopped converging (runs only when one is stuck)",
}
# Producer -> the stages that check its work (AutoCode's verifier pairs, autocode_verifier_independence.PAIRS).
CHECKS = {"planner": ("plan_reviewer",), "builder": ("tester", "completion")}
# The driver's run flags for each stage (scenarios/harness/profiles.py MODEL_FLAGS and EFFORT_FLAGS).
FLAGS = {
    "planner": ("--planner-model", "--planner-reasoning-effort"),
    "plan_reviewer": ("--plan-reviewer-model", "--plan-reviewer-reasoning-effort"),
    "builder": ("--builder-model", "--reasoning-effort"),
    "tester": ("--tester-model", "--tester-reasoning-effort"),
    "completion": ("--completion-model", "--completion-reasoning-effort"),
    "task_planner": ("--task-planner-model", "--task-planner-reasoning-effort"),
    "investigator": ("--investigator-model", "--investigator-reasoning-effort"),
}


def configured(env: dict) -> dict | None:
    """The triage settings a driver's environment carries, or None for a run without triage."""
    raw = env.get(ENV)
    if not raw:
        return None
    value = json.loads(raw)
    if value.get("at") not in STAGES:
        raise ValueError(f"{ENV}: 'at' must be one of {', '.join(STAGES)}")
    return value


def current(flags: list[str]) -> dict:
    """Each stage's model and level as the driver's flags name them (the profile's routes)."""
    by_id = {model: name for name, model in MODELS.items()}
    found = {}
    for stage, (model_flag, level_flag) in FLAGS.items():
        model = _value(flags, model_flag)
        level = _value(flags, level_flag) or ("high" if stage == "investigator" else None)
        found[stage] = {"model": by_id.get(model or "", model), "level": level}
    return found


def _value(flags: list[str], name: str) -> str | None:
    for index, word in enumerate(flags):
        if word == name and index + 1 < len(flags):
            return flags[index + 1]
        if word.startswith(name + "="):
            return word.partition("=")[2]
    return None


def lowered(pick: dict, route: dict) -> bool:
    """Whether ``pick`` runs a weaker model than ``route``, or the same model at a lower level."""
    if route.get("model") not in STRENGTH:
        return False
    have, want = STRENGTH.index(route["model"]), STRENGTH.index(pick["model"])
    if want != have:
        return want < have
    return route.get("level") in LEVELS and LEVELS.index(pick["level"]) < LEVELS.index(route["level"])


def problems(picks: dict, stages: tuple[str, ...], routes: dict, *, floor: bool = False) -> list[str]:
    """Why ``picks`` cannot run; empty when every stage has an allowed model and level and every checker is
    another, no weaker model than what it checks (a stage not picked keeps its route). With ``floor`` (raise-only
    triage) no stage may run below the route it has."""
    found = []
    for stage in stages:
        pick = picks.get(stage)
        if not isinstance(pick, dict):
            found.append(f"{stage}: no pick")
            continue
        if pick.get("model") not in MODELS:
            found.append(f"{stage}: model {pick.get('model')!r} is not one of {', '.join(MODELS)}")
        if pick.get("level") not in LEVELS:
            found.append(f"{stage}: level {pick.get('level')!r} is not one of {', '.join(LEVELS)}")
    if found:
        return found
    if floor:
        found += [
            f"{stage}: {picks[stage]['model']}/{picks[stage]['level']} is below its route "
            f"{routes[stage]['model']}/{routes[stage]['level']}"
            for stage in stages
            if stage in routes and lowered(picks[stage], routes[stage])
        ]
    final = {**routes, **{stage: picks[stage] for stage in stages}}
    for producer, checkers in CHECKS.items():
        made = final.get(producer, {}).get("model")
        for checker in checkers:
            checked = final.get(checker, {}).get("model")
            if made in STRENGTH and checked in STRENGTH and STRENGTH.index(checked) <= STRENGTH.index(made):
                found.append(f"{checker} on {checked} checks {producer} on {made}: a checker must be stronger")
    return found


def question(at: str, stages: tuple[str, ...], context: str, *, floor: dict | None = None) -> str:
    rows = "\n".join(f"- {stage}: {JOBS[stage]}" for stage in stages)
    models = "\n".join(f"- {name} ({MODELS[name]}): {PRICES[name]}" for name in MODELS)
    moment = (
        "Requirements has just finished. You see the request and what Requirements understood; no plan exists yet."
        if at == "requirements"
        else "The Planner's plan is ready for approval. You see the plan."
    )
    shape = ", ".join(f'"{stage}": {{"model": "...", "level": "..."}}' for stage in stages)
    return f"""You choose which model and reasoning level each remaining stage of a coding task runs.

{moment} Pick for each stage below the cheapest model and level you expect to do that stage's job right first
time on this task. A wrong pick costs a rework round or a failed task; an over-strong pick costs money and time.

Stages:
{rows}

Models, weakest first:
{models}

Levels: {", ".join(LEVELS)}.

Rules (an answer that breaks one is discarded):
- The Plan Reviewer must run a stronger model than the Planner.
- The Tester and the Completion Reviewer must each run a stronger model than the Builder.
{_floor(floor, stages)}
Answer with one JSON object and nothing else:
{{{shape}, "reason": "one or two sentences"}}

The task:

{context}
"""


def _floor(routes: dict | None, stages: tuple[str, ...]) -> str:
    """The raise-only rule and each stage's present route, or nothing for an unrestricted triage."""
    if not routes:
        return ""
    now = "\n".join(f"  - {stage}: {routes[stage]['model']} at {routes[stage]['level']}" for stage in stages)
    return (
        "- No stage may run a weaker model, or the same model at a lower level, than it runs now. Keep a stage as\n"
        "  it is, or raise it where a stronger model or level is likely to save a rework round. Now:\n" + now + "\n"
    )


def ask(model: str, prompt: str, *, timeout: int = 300) -> dict:
    """One Claude Code call with no tools; the reply text, its parsed JSON object (or None) and its cost."""
    env = {key: value for key, value in os.environ.items() if key not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as empty:
        done = subprocess.run(
            ["claude", "-p", "--model", model, "--output-format", "json", "--tools", ""],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=empty,
            env=env,
        )
    record = {"exit": done.returncode, "seconds": round(time.monotonic() - started, 1), "stderr": done.stderr[-500:]}
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError:
        return {**record, "text": done.stdout[-2000:], "answer": None, "cost_usd": None}
    text = str(reply.get("result") or "")
    match = re.search(r"\{.*\}", text, re.S)
    try:
        answer = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        answer = None
    return {**record, "text": text, "answer": answer, "cost_usd": reply.get("total_cost_usd")}


class Triage:
    def __init__(self, settings: dict, root: Path):
        self.at = settings["at"]
        self.model = settings.get("model", MODELS["sonnet"])
        self.root = Path(root)
        self.done = False
        self.paused = False  # a launch passed --pause-after-stage, so a requested pause is the harness's own
        # A scripted answer in place of the model call, for the harness's own tests (no model is asked).
        self.scripted = settings.get("answer")
        # Raise-only triage: no stage below the route it runs now (owner choice 2026-11-29, after a free triage
        # moved most Planners to Haiku and lost: docs/bugs/triage-model-paired-runs.md).
        self.floor = bool(settings.get("floor"))
        self.record: dict = {"at": self.at, "model": self.model, "floor": self.floor}

    def launch_flags(self, flags: list[str]) -> list[str]:
        """The flags the driver's next launch takes: a pause after the stage until triage after Requirements."""
        if self.at == "requirements" and not self.done and PAUSE not in flags:
            self.paused = True
            return [*flags, PAUSE]
        return flags

    def ours(self, view: dict) -> bool:
        """Whether ``view`` stops at a pause the harness asked for, which it resumes itself."""
        return self.paused and view.get("status") == "PAUSED_REQUESTED" and not view.get("done")

    def due(self, view: dict, moment: str) -> bool:
        if self.done or moment != self.at or view.get("done"):
            return False
        if moment == "requirements":
            return (
                view.get("next_stage") in FIRST_DRAFTS
                and view.get("status") != "RUNNING"
                and not open_questions(view.get("needs"))
            )
        return True

    def run(self, driver, view: dict, context: str) -> None:
        """Ask once, check the answer, apply it through the CLI, and write the record."""
        self.done = True
        stages = STAGES[self.at]
        routes = current(driver.flags)
        prompt = question(self.at, stages, context, floor=routes if self.floor else None)
        reply = {"answer": self.scripted, "scripted": True} if self.scripted is not None else ask(self.model, prompt)
        answer = reply.get("answer")
        picks: dict = answer if isinstance(answer, dict) else {}
        refused = problems(picks, stages, routes, floor=self.floor)
        self.record.update(
            {
                "next_stage": view.get("next_stage"),
                "routes_before": routes,
                "prompt_chars": len(prompt),
                "reply": reply,
                "problems": refused,
            }
        )
        applied = []
        if not refused:
            applied = self.apply(driver, picks, stages, routes)
        self.record["applied"] = applied
        self.record["kept_routes"] = bool(refused)
        self.write()

    def apply(self, driver, picks: dict, stages: tuple[str, ...], routes: dict) -> list[dict]:
        """Change each picked route that differs, through the CLI, then match the driver's flags so later launches
        pass the routes the run now has. The CLI checks each change against the routes as they stand, so a change
        that is refused only because its producer or checker has not moved yet (a weaker Planner before a weaker
        Plan Reviewer) is tried again after the others; one still refused when no change goes through is recorded
        with its reason and leaves that stage's route and flags as they were."""
        where = ["--workspace", str(driver.project), "--run-dir", str(driver.run_dir)]
        applied: list[dict] = []
        given: list[str] = []
        pending = [
            stage
            for stage in stages
            if routes.get(stage) != {"model": picks[stage]["model"], "level": picks[stage]["level"]}
        ]
        refused: dict[str, dict] = {}
        while pending:
            progress = False
            for stage in list(pending):
                pick = picks[stage]
                model_id = MODELS[pick["model"]]
                model_flag, level_flag = FLAGS[stage]
                if stage == "investigator":
                    row = {"stage": stage, "via": "flag", **pick}
                else:
                    done = driver.call(
                        "triage", *where, "--stage-model", stage, model_id, pick["level"], "--json", bare=True
                    )
                    row = {"stage": stage, "via": "--stage-model", "exit": done.returncode, **pick}
                    if done.returncode != 0:
                        refused[stage] = {**row, "refused": (done.stderr or done.stdout).strip()[-500:]}
                        continue
                applied.append(row)
                refused.pop(stage, None)
                pending.remove(stage)
                given += [model_flag, model_id, level_flag, pick["level"]]
                progress = True
            if not progress:
                break
        applied += [refused[stage] for stage in pending]
        driver.flags = _set(driver.flags, given)
        return applied

    def write(self) -> None:
        (self.root / FILE).write_text(json.dumps(self.record, indent=2) + "\n", encoding="utf-8")


def open_questions(need: dict | None) -> list[str]:
    """The questions ``need`` still asks of the person, leaving out Requirements' own "does this match" check.

    Requirements can name the first draft as its next stage while its question waits; the triage then
    reads a request the answer may still change, so it waits for the answer and Requirements' next pass.
    """
    if not need or need.get("kind") != "answer":
        return []
    return [
        str(question.get("id"))
        for question in need.get("questions") or []
        if not str(question.get("id") or "").startswith(REQUIREMENTS_REVIEW)
    ]


def _set(flags: list[str], given: list[str]) -> list[str]:
    """``flags`` with each ``--name value`` pair in ``given`` replacing the one it names, or added."""
    updated = list(flags)
    for index in range(0, len(given), 2):
        name, value = given[index], given[index + 1]
        if name in updated[:-1]:
            updated[updated.index(name) + 1] = value
        else:
            updated += [name, value]
    return updated
