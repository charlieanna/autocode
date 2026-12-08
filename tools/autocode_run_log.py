"""The run's log for a person, RUN/run.log: what AutoCode is doing, in plain sentences.

``activity.jsonl`` records each event as JSON for tools. This writes the same events as
one timestamped sentence each ("Builder finished in 2m 05s, changed 3 files."), for a
person to follow with ``tail -f``. Each stage says what it is about to do when it starts,
and when it finishes its report's conclusions follow, indented: its summary, verdict or
decision and what it found. It leaves out the machinery: no flags, commands, process IDs
or internal codes, and a stop reason only as the sentences meant for a person
(``autocode_person_text.for_person``). Appending never fails the run.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from . import autocode_person_text as person_text
    from . import autocode_roles as roles
except ImportError:
    import autocode_person_text as person_text
    import autocode_roles as roles

LOG_NAME = "run.log"
TEXT_LIMIT = 300
LIST_LIMIT = 5

PHASES = {
    "DISCOVERING": "Gathering requirements.",
    "PLANNING": "Planning the work.",
    "AWAITING_GOAL_APPROVAL": "Waiting for you: the plan is ready for your approval.",
    "READY_TO_EXECUTE": "Plan approved, ready to build.",
    "EXECUTING": "Building.",
    "BUILDING": "Building.",
}
DOING = {
    "requirements": "working out what you are asking for",
    "planner": "writing the plan",
    "plan_reviewer": "checking the plan",
    "builder": "making the change",
    "tester": "testing the change independently",
    "completion": "deciding whether the task is done",
    "resolver": "deciding how to recover",
    "investigator": "finding out why the work is stuck",
    "orchestrator": "scheduling the tasks",
    "design_inventory": "collecting the design",
    "design_reviewer": "checking the design against the code",
}
# Report text fields, and lists whose items are strings or objects naming their text in one key.
TEXTS = (("summary", ""), ("diagnosis", "Diagnosis: "), ("verdict", "Verdict: "), ("status", "Decision: "))
AFTER = (("blocker", "Blocked: "), ("next_objective", "Next: "))
LISTS = (
    ("findings", "Found: "),
    ("concerns", "Concern: "),
    ("open_questions", "Question: "),
    ("remaining_risks", "Risk: "),
    ("unverified_criteria", "Not verified: "),
)
ITEM_TEXT = ("finding", "concern", "question", "statement")
STATUSES = {
    "AWAITING_GOAL_APPROVAL": "Waiting for you: the plan is ready for your approval.",
    "WAITING_FOR_USER": "Waiting for you: AutoCode has a question.",
    "COMPLETE": "Finished: the task is complete.",
    "TASK_COMPLETE": "Finished: the task is complete.",
}


def _flat(text) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= TEXT_LIMIT else text[: TEXT_LIMIT - 1] + "…"


def _words(code) -> str:
    return str(code or "").replace("_", " ").lower()


def _duration(seconds) -> str:
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _transition(entry: Mapping[str, Any]) -> str | None:
    changed = entry.get("changed") or []
    status = entry.get("status")
    if "status" in changed and status != "RUNNING":
        if status in STATUSES:
            return STATUSES[status]
        reason = person_text.for_person(entry.get("stop_reason"))
        if str(status).startswith("PAUSED"):
            return f"Paused: {reason}" if reason else f"Paused ({_words(status).removeprefix('paused ')})."
        return f"Stopped: {reason}" if reason else f"Stopped ({_words(status)})."
    if ("status" in changed or "phase" in changed) and entry.get("phase") in PHASES:
        return PHASES[entry["phase"]]
    if "task_id" in changed and entry.get("task_id"):
        return f"Working on task {entry['task_id']}."
    return None


def _started(entry: Mapping[str, Any], state: Mapping[str, Any]) -> str:
    text = f"{roles.screen_name(entry.get('stage') or entry.get('role'), state)} started"
    if entry.get("task_id"):
        text += f" on task {entry['task_id']}"
    tool = ", ".join(str(part) for part in (entry.get("backend"), entry.get("model")) if part)
    if tool:
        text += f" ({tool})"
    doing = DOING.get(roles.job_for_stage(entry.get("stage") or entry.get("role") or "", state))
    return f"{text}: {doing}." if doing else f"{text}."


def _finished(entry: Mapping[str, Any], state: Mapping[str, Any]) -> str:
    name = roles.screen_name(entry.get("stage") or entry.get("role"), state)
    if entry.get("timed_out"):
        return f"{name} ran out of time."
    seconds = entry.get("duration_seconds")
    took = f" in {_duration(seconds)}" if isinstance(seconds, int | float) else ""
    outcome = entry.get("outcome")
    if outcome == "rejected":
        return f"{name} finished{took}, but its report was not accepted."
    if outcome != "completed":
        return f"{name} ended{took} without a usable result."
    details = [f"{name} finished{took}"]
    files = entry.get("changed_files")
    if files:
        details.append(f"changed {files} file{'s' if files != 1 else ''}")
    if isinstance(entry.get("cost_usd"), int | float) and entry["cost_usd"] > 0:
        details.append(f"cost ${entry['cost_usd']:.2f}")
    return ", ".join(details) + "."


def line(entry: Mapping[str, Any], state: Mapping[str, Any]) -> str | None:
    """One activity-log entry as a sentence for a person, or None when it is only machinery."""
    event = entry.get("event")
    if event == "transition":
        return _transition(entry)
    if event == "stage_started":
        return _started(entry, state)
    if event == "stage_finished":
        return _finished(entry, state)
    if event == "findings":
        open_count = sum(n for key, n in (entry.get("counts") or {}).items() if key.startswith("open/"))
        return f"Open problems: {open_count}."
    if event == "plan_revision":
        return f"Plan revision {entry.get('revision')} written."
    if event == "plan_approval":
        return "Plan approved." if entry.get("status") == "approved" else f"Plan is {_words(entry.get('status'))}."
    if event == "human_review":
        return f"Your review of {entry.get('criterion')} was recorded."
    if event == "builders" and entry.get("workers"):
        return "Parallel builders: " + ", ".join(f"{m} {_words(s)}" for m, s in entry["workers"]) + "."
    return None


def details(report: Mapping[str, Any]) -> list[str]:
    """What a stage's report concluded and found, one short line each."""
    found = []
    for key, label in TEXTS:
        if isinstance(report.get(key), str) and report[key].strip():
            found.append(label + _flat(report[key] if label != "Decision: " else _words(report[key])))
    for key, label in LISTS:
        items = report.get(key) if isinstance(report.get(key), list) else []
        texts = [
            item if isinstance(item, str) else next((item[k] for k in ITEM_TEXT if item.get(k)), "")
            for item in items
            if isinstance(item, str | dict)
        ]
        texts = [text for text in texts if isinstance(text, str) and text.strip()]
        found += [label + _flat(text) for text in texts[:LIST_LIMIT]]
        if len(texts) > LIST_LIMIT:
            found.append(f"…and {len(texts) - LIST_LIMIT} more.")
    for key, label in AFTER:
        if isinstance(report.get(key), str) and report[key].strip():
            found.append(label + _flat(report[key]))
    return found


def _report(entry: Mapping[str, Any]) -> list[str]:
    if entry.get("event") != "stage_finished" or entry.get("outcome") != "completed" or not entry.get("report"):
        return []
    try:
        report = json.loads(Path(entry["report"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return details(report) if isinstance(report, dict) else []


def append(run_dir: Path, at: str, entries: list[dict], state: Mapping[str, Any]) -> None:
    """Append ``entries`` (activity-log events saved at ``at``) to the run's log as sentences.

    A finished stage's entry may name its report file as ``report``; its conclusions follow
    the stage's line, indented under the sentence.
    """
    stamp = dt.datetime.fromisoformat(at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    indent = " " * (len(stamp) + 4)
    lines = []
    for entry in entries:
        text = line(entry, state)
        if text:
            lines.append(f"{stamp}  {' '.join(text.split())}\n")
            lines += [f"{indent}{detail}\n" for detail in _report(entry)]
    if lines:
        with (Path(run_dir) / LOG_NAME).open("a", encoding="utf-8") as stream:
            stream.write("".join(lines))
