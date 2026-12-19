"""A triage model that picks each later stage's model and level, for measuring it against the fixed routes.

The owner asked (2026-11-29) whether a model reading the task right after Requirements, or the plan after the
Planner, should choose the models the remaining stages run, and asked for it to be measured before AutoCode does
anything of the kind. This is the measuring half only, in the harness: a profile with a ``triage`` entry
(``scenarios/harness/profiles.py``) runs the same catalog task with the triage model's picks in place of the
profile's routes, and the run's oracle scores it like any other.

At the chosen moment the driver asks the triage model once (Claude Code with no tools, or Kilo), which of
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
from dataclasses import dataclass
from pathlib import Path

ENV = "SCENARIO_TRIAGE"  # the profile's triage entry as JSON, set by driver.live_setup
FILE = "triage.json"  # in the evidence directory
PAUSE = "--pause-after-stage"
FIRST_DRAFTS = ("planner_draft", "draft_plan")
REQUIREMENTS_REVIEW = "requirements-review-"  # Requirements' own confirmation, as driver.REQUIREMENTS_REVIEW


# The models a triage may pick from, per tool. A checker never runs its producer's model or family, and never a
# weaker tier (the owner's rule: no weaker model checks stronger work).
@dataclass(frozen=True)
class Family:
    name: str
    models: dict  # short name -> model id, weakest first
    tiers: dict  # short name -> strength; equal numbers are equal strength
    levels: dict  # short name -> the levels that model takes
    notes: dict  # short name -> what the triage model is told about it
    lineage: dict  # short name -> the family AutoCode compares for a checker (the model itself by default)
    strict: bool  # a checker must run a stronger tier (True) or only another lineage at no weaker tier
    ask_model: str  # the model that asks the triage question


# Claude Code models, each stronger than the one before; a checker must run a stronger one.
CLAUDE = Family(
    name="claude",
    models={"haiku": "claude-haiku-4-5-20251001", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"},
    tiers={"haiku": 0, "sonnet": 1, "opus": 2},
    levels={name: ("low", "medium", "high") for name in ("haiku", "sonnet", "opus")},
    notes={"haiku": "$1 in / $5 out per million tokens", "sonnet": "$3 / $15", "opus": "$5 / $25"},
    lineage={},
    strict=True,
    ask_model="claude-sonnet-5-5",
)
# Kilo on a ChatGPT login and the Z.AI Coding Plan, both subscriptions. The tiers are AutoCode's own
# (model_catalogue.TIERS: GLM-5.3 and GPT-5.6 Terra cheap workers, GPT-5.6 Sol a strong judge, GPT-6 Astra the
# Resolver tier); a checker runs another lineage (GLM against GPT, each GPT model its own, as
# autocode_verifier_independence checks) at no weaker tier. GLM-5.3 on Kilo has no medium level.
KILO = Family(
    name="kilo",
    models={
        "glm": "zai-coding-plan/glm-5.3",
        "terra": "openai/gpt-5.6-terra",
        "sol": "openai/gpt-5.6-sol",
        "astra": "openai/gpt-6-astra",
    },
    tiers={"glm": 0, "terra": 0, "sol": 1, "astra": 2},
    levels={
        "glm": ("low", "high"),
        "terra": ("low", "medium", "high"),
        "sol": ("low", "medium", "high"),
        "astra": ("low", "medium", "high"),
    },
    notes={
        "glm": "GLM-5.3, a cheap worker (Z.AI Coding Plan subscription); levels low or high only",
        "terra": "GPT-5.6 Terra, a cheap worker (ChatGPT subscription)",
        "sol": "GPT-5.6 Sol, a strong judge (ChatGPT subscription)",
        "astra": "GPT-6 Astra, the strongest and slowest (ChatGPT subscription)",
    },
    lineage={"glm": "glm"},
    strict=False,
    ask_model="openai/gpt-5.6-sol",
)
# Antigravity CLI (agy) on a signed-in Google account, a subscription; Gemini models only (the owner ruled out
# Claude for these runs, though agy also serves Claude). The tiers are AutoCode's own (providers/agy.py
# _TIER_RANK: Flash < Hydrogen < Argon < Carbon < Neon); all are one family, so a checker runs a stronger tier, as
# AutoCode's agy routes do (Hydrogen drafts and builds, Neon reviews, tests and completes).
AGY = Family(
    name="agy",
    models={
        "flash": "gemini-3.8-flash",
        "hydrogen": "gemini-4-hydrogen",
        "argon": "gemini-4-argon",
        "carbon": "gemini-4-carbon",
        "neon": "gemini-4-neon",
    },
    tiers={"flash": 0, "hydrogen": 1, "argon": 2, "carbon": 3, "neon": 4},
    levels={
        "flash": ("low", "medium", "high"),
        "hydrogen": ("low", "medium", "high", "xhigh"),
        "argon": ("low", "medium", "high"),
        "carbon": ("low", "medium", "high"),
        "neon": ("low", "medium", "high", "xhigh"),
    },
    notes={
        "flash": "Gemini 3.8 Flash, the fastest and cheapest",
        "hydrogen": "Gemini 4 Hydrogen, a worker (AutoCode's default Planner and Builder on agy); also xhigh",
        "argon": "Gemini 4 Argon, stronger than Hydrogen",
        "carbon": "Gemini 4 Carbon, stronger again",
        "neon": "Gemini 4 Neon, the strongest (AutoCode's default reviewer on agy); also xhigh",
    },
    lineage={},
    strict=True,
    ask_model="gemini-4-neon",
)
FAMILIES = {family.name: family for family in (CLAUDE, KILO, AGY)}
MODELS = CLAUDE.models  # the Claude family, as the harness's first triage profiles use it
STRENGTH = list(MODELS)
LEVELS = ("low", "medium", "high")
ORDER = ("low", "medium", "high", "xhigh", "max")  # every level a family may offer, lowest first
PRICES = CLAUDE.notes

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


def family_of(settings: dict) -> Family:
    """The model family a triage entry names (``family``), Claude Code unless it says otherwise."""
    name = settings.get("family", "claude")
    if name not in FAMILIES:
        raise ValueError(f"{ENV}: 'family' must be one of {', '.join(FAMILIES)}")
    return FAMILIES[name]


def current(flags: list[str], family: Family = CLAUDE) -> dict:
    """Each stage's model and level as the driver's flags name them (the profile's routes)."""
    by_id = {model: name for name, model in family.models.items()}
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


def lowered(pick: dict, route: dict, family: Family = CLAUDE) -> bool:
    """Whether ``pick`` runs a weaker tier than ``route``, or the same model at a lower level."""
    if route.get("model") not in family.tiers:
        return False
    have, want = family.tiers[route["model"]], family.tiers[pick["model"]]
    if pick["model"] != route["model"]:
        return want < have
    return route.get("level") in ORDER and ORDER.index(pick["level"]) < ORDER.index(route["level"])


def problems(
    picks: dict, stages: tuple[str, ...], routes: dict, *, floor: bool = False, family: Family = CLAUDE
) -> list[str]:
    """Why ``picks`` cannot run; empty when every stage has an allowed model and level and every checker keeps the
    family's rule against what it checks (a stage not picked keeps its route). With ``floor`` (raise-only triage)
    no stage may run below the route it has."""
    found = []
    for stage in stages:
        pick = picks.get(stage)
        if not isinstance(pick, dict):
            found.append(f"{stage}: no pick")
            continue
        model = pick.get("model")
        if model not in family.models:
            found.append(f"{stage}: model {model!r} is not one of {', '.join(family.models)}")
            continue
        if pick.get("level") not in family.levels[model]:
            found.append(f"{stage}: level {pick.get('level')!r} is not one of {', '.join(family.levels[model])}")
    if found:
        return found
    if floor:
        found += [
            f"{stage}: {picks[stage]['model']}/{picks[stage]['level']} is below its route "
            f"{routes[stage]['model']}/{routes[stage]['level']}"
            for stage in stages
            if stage in routes and lowered(picks[stage], routes[stage], family)
        ]
    final = {**routes, **{stage: picks[stage] for stage in stages}}
    for producer, checkers in CHECKS.items():
        made = final.get(producer, {}).get("model")
        for checker in checkers:
            checked = final.get(checker, {}).get("model")
            if made not in family.tiers or checked not in family.tiers:
                continue
            if family.strict and family.tiers[checked] <= family.tiers[made]:
                found.append(f"{checker} on {checked} checks {producer} on {made}: a checker must be stronger")
            elif not family.strict and (
                family.lineage.get(checked, checked) == family.lineage.get(made, made)
                or family.tiers[checked] < family.tiers[made]
            ):
                found.append(
                    f"{checker} on {checked} checks {producer} on {made}: a checker must be another model family, "
                    "no weaker"
                )
    return found


def question(
    at: str, stages: tuple[str, ...], context: str, *, floor: dict | None = None, family: Family = CLAUDE
) -> str:
    rows = "\n".join(f"- {stage}: {JOBS[stage]}" for stage in stages)
    models = "\n".join(f"- {name} ({family.models[name]}): {family.notes[name]}" for name in family.models)
    moment = (
        "Requirements has just finished. You see the request and what Requirements understood; no plan exists yet."
        if at == "requirements"
        else "The Planner's plan is ready for approval. You see the plan."
    )
    checker = (
        "a stronger model than"
        if family.strict
        else "a model of another family (GLM and GPT are different families; each GPT model is its own), no weaker than"
    )
    shape = ", ".join(f'"{stage}": {{"model": "...", "level": "..."}}' for stage in stages)
    return f"""You choose which model and reasoning level each remaining stage of a coding task runs.

{moment} Pick for each stage below the cheapest model and level you expect to do that stage's job right first
time on this task. A wrong pick costs a rework round or a failed task; an over-strong pick costs money and time.

Stages:
{rows}

Models, weakest first:
{models}

Levels: {", ".join(LEVELS)}, unless a model above says otherwise.

Rules (an answer that breaks one is discarded):
- The Plan Reviewer must run {checker} the Planner.
- The Tester and the Completion Reviewer must each run {checker} the Builder.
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


def _answer(text: str):
    match = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        return None


def ask(model: str, prompt: str, *, timeout: int = 300, family: Family = CLAUDE) -> dict:
    """One call with no repository to work in: Claude Code with no tools for a Claude model, agy for the agy family,
    else Kilo; the reply text, its parsed JSON object (or None) and its cost where the tool reports one."""
    if family is AGY:
        return ask_agy(model, prompt, timeout=timeout)
    env = {key: value for key, value in os.environ.items() if key not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
    claude = model.startswith("claude-")
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as empty:
        command = (
            ["claude", "-p", "--model", model, "--output-format", "json", "--tools", ""]
            if claude
            else ["kilo", "run", "--dir", empty, "--model", model, "--format", "json"]
        )
        done = subprocess.run(
            command, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=empty, env=env
        )
    record = {"exit": done.returncode, "seconds": round(time.monotonic() - started, 1), "stderr": done.stderr[-500:]}
    if not claude:
        text = kilo_text(done.stdout)
        return {**record, "text": text[-4000:], "answer": _answer(text), "cost_usd": None}
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError:
        return {**record, "text": done.stdout[-2000:], "answer": None, "cost_usd": None}
    text = str(reply.get("result") or "")
    return {**record, "text": text, "answer": _answer(text), "cost_usd": reply.get("total_cost_usd")}


def ask_agy(model: str, prompt: str, *, timeout: int = 300, level: str = "high") -> dict:
    """One headless ``agy`` turn in an empty directory, with no tool approved (print mode's ``request-review``)."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as empty:
        command = ["agy", "-p", prompt, "--model", model, "--effort", level, "--output-format", "stream-json"]
        command += ["--print-timeout", f"{timeout}s"]
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout + 30, cwd=empty)
    record = {"exit": done.returncode, "seconds": round(time.monotonic() - started, 1), "stderr": done.stderr[-500:]}
    text = agy_text(done.stdout)
    return {**record, "text": text[-4000:], "answer": _answer(text), "cost_usd": None}


def agy_text(stdout: str) -> str:
    """The reply from ``agy --output-format stream-json``: the ``result`` event's response, else the text deltas."""
    deltas = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        result = event.get("result")
        if event.get("event") == "result" and isinstance(result, dict) and isinstance(result.get("response"), str):
            return result["response"]
        step = event.get("step_update")
        if isinstance(step, dict) and step.get("step_type") == "agent_response":
            deltas.append(str(step.get("text_delta") or ""))
    return "".join(deltas)


def kilo_text(stdout: str) -> str:
    """The assistant's text from ``kilo run --format json`` events (OpenCode's format: one JSON event a line)."""
    parts = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = event.get("part") if isinstance(event, dict) else None
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            parts.append(part["text"])
    return "".join(parts)


class Triage:
    def __init__(self, settings: dict, root: Path):
        self.at = settings["at"]
        self.family = family_of(settings)
        self.model = settings.get("model", self.family.ask_model)
        self.root = Path(root)
        self.done = False
        self.investigator_flags: list[str] = []
        self.paused = False  # a launch passed --pause-after-stage, so a requested pause is the harness's own
        # A scripted answer in place of the model call, for the harness's own tests (no model is asked).
        self.scripted = settings.get("answer")
        # Raise-only triage: no stage below the route it runs now (owner choice 2026-11-29, after a free triage
        # moved most Planners to Haiku and lost: docs/bugs/triage-model-paired-runs.md).
        self.floor = bool(settings.get("floor"))
        self.record: dict = {"at": self.at, "family": self.family.name, "model": self.model, "floor": self.floor}

    def launch_flags(self, flags: list[str]) -> list[str]:
        """The flags the driver's next launch takes: a pause after the stage until triage after Requirements."""
        if self.at == "requirements" and not self.done and PAUSE not in flags:
            self.paused = True
            return [*flags, PAUSE]
        if self.investigator_flags:
            flags = [*flags, *self.investigator_flags]
            self.investigator_flags = []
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
        routes = current(driver.flags, self.family)
        prompt = question(self.at, stages, context, floor=routes if self.floor else None, family=self.family)
        reply = (
            {"answer": self.scripted, "scripted": True}
            if self.scripted is not None
            else ask(self.model, prompt, family=self.family)
        )
        answer = reply.get("answer")
        picks: dict = answer if isinstance(answer, dict) else {}
        refused = problems(picks, stages, routes, floor=self.floor, family=self.family)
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
        """Apply each changed route through the CLI. Only the Investigator needs flags on the next launch.
        The CLI checks each change against the routes as they stand, so a change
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
                model_id = self.family.models[pick["model"]]
                model_flag, level_flag = FLAGS[stage]
                if stage == "investigator":
                    self.investigator_flags = [model_flag, model_id, level_flag, pick["level"]]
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
