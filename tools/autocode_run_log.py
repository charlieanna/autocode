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
import re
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
MAX_REPORT_BYTES = 2 * 1024 * 1024

# Runner-owned preflight probes are machinery, not person-facing stages.
SKIP_STAGES = frozenset({"model_preflight"})
# Within one checkpoint save, log what finished before the transition or next stage it triggered.
_EVENT_ORDER = {
    "stage_finished": 0,
    "plan_revision": 1,
    "findings": 2,
    "plan_approval": 3,
    "human_review": 4,
    "builders": 5,
    "transition": 6,
    "stage_started": 7,
}
_RUN_PATH = re.compile(r"\S*\.autocode/(?:runs|worktrees)/\S+")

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


def _flat(text: object) -> str:
    collapsed = " ".join(str(text).split())
    return collapsed if len(collapsed) <= TEXT_LIMIT else collapsed[: TEXT_LIMIT - 1] + "…"


def _clean(text: object) -> str:
    plain = person_text.for_person(text)
    if not plain:
        return ""
    stripped = _RUN_PATH.sub("", plain)
    stripped = re.sub(r"\s+([.,;:])", r"\1", stripped).strip(" ;:")
    return _flat(stripped) if stripped else ""


def _words(code: object) -> str:
    return str(code or "").replace("_", " ").lower()


def _duration(seconds: int | float) -> str:
    total = round(seconds)
    if total < 60:
        return f"{total}s"
    minutes, rem = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {rem:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _transition(entry: Mapping[str, Any], state: Mapping[str, Any]) -> str | None:
    changed = entry.get("changed") or []
    status = entry.get("status")
    if "status" in changed and status != "RUNNING":
        if status in STATUSES:
            return STATUSES[status]
        raw_reason = str(entry.get("stop_reason") or "")
        worktree = state.get("build_worktree")
        if (isinstance(worktree, Mapping) and worktree.get("state") == "moved") or raw_reason.startswith(
            "Moved to its own worktree"
        ):
            return "Moved to its own worktree to continue."
        reason = _clean(raw_reason)
        if str(status).startswith("PAUSED"):
            return f"Paused: {reason}" if reason else f"Paused ({_words(status).removeprefix('paused ')})."
        return f"Stopped: {reason}" if reason else f"Stopped ({_words(status)})."
    if ("status" in changed or "phase" in changed) and entry.get("phase") in PHASES:
        return PHASES[entry["phase"]]
    if "task_id" in changed and entry.get("task_id"):
        return f"Working on task {entry['task_id']}."
    return None


def _stage_key(entry: Mapping[str, Any]) -> str:
    return str(entry.get("stage") or entry.get("role") or "")


def _doing(stage_key: str, state: Mapping[str, Any]) -> str | None:
    if stage_key.endswith("_report_repair"):
        return "repairing its report"
    if stage_key == "write_acceptance_tests":
        return "writing acceptance tests"
    job = roles.job_for_stage(stage_key, state)
    return DOING.get(job) if job is not None else None


def _started(entry: Mapping[str, Any], state: Mapping[str, Any]) -> str | None:
    stage_key = _stage_key(entry)
    if stage_key in SKIP_STAGES:
        return None
    text = f"{roles.screen_name(stage_key, state)} started"
    if entry.get("task_id"):
        text += f" on task {entry['task_id']}"
    tool = ", ".join(str(part) for part in (entry.get("backend"), entry.get("model")) if part)
    if tool:
        text += f" ({tool})"
    doing = _doing(stage_key, state)
    return f"{text}: {doing}." if doing else f"{text}."


def _finished(entry: Mapping[str, Any], state: Mapping[str, Any]) -> str | None:
    stage_key = _stage_key(entry)
    if stage_key in SKIP_STAGES:
        return None
    name = roles.screen_name(stage_key, state)
    if entry.get("timed_out"):
        return f"{name} ran out of time."
    seconds = entry.get("duration_seconds")
    took = f" in {_duration(seconds)}" if isinstance(seconds, int | float) else ""
    outcome = entry.get("outcome")
    if outcome == "rejected":
        return f"{name} finished{took}, but its report was not accepted."
    if outcome != "completed":
        return f"{name} ended{took} without a usable result."
    parts = [f"{name} finished{took}"]
    files = entry.get("changed_files")
    if files:
        parts.append(f"changed {files} file{'s' if files != 1 else ''}")
    if isinstance(entry.get("cost_usd"), int | float) and entry["cost_usd"] > 0:
        parts.append(f"cost ${entry['cost_usd']:.2f}")
    return ", ".join(parts) + "."


def line(entry: Mapping[str, Any], state: Mapping[str, Any]) -> str | None:
    """One activity-log entry as a sentence for a person, or None when it is only machinery."""
    event = entry.get("event")
    if event == "transition":
        return _transition(entry, state)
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
        approval = entry.get("status")
        if approval == "approved":
            return "Plan approved."
        if approval in (None, "", "draft"):
            return None
        return f"Plan is {_words(approval)}."
    if event == "human_review":
        return f"Your review of {entry.get('criterion')} was recorded."
    if event == "builders" and entry.get("workers"):
        return "Parallel builders: " + ", ".join(f"{m} {_words(s)}" for m, s in entry["workers"]) + "."
    return None


def details(report: Mapping[str, Any]) -> list[str]:
    """What a stage's report concluded and found, one short line each."""
    found: list[str] = []
    for key, label in TEXTS:
        value = report.get(key)
        if isinstance(value, str) and value.strip():
            cleaned = _words(value) if label == "Decision: " else _clean(value)
            if cleaned:
                found.append(label + cleaned)
    for key, label in LISTS:
        raw = report.get(key)
        items = raw if isinstance(raw, list) else []
        texts = [
            item if isinstance(item, str) else next((item[k] for k in ITEM_TEXT if item.get(k)), "")
            for item in items
            if isinstance(item, str | dict)
        ]
        cleaned_items = [cleaned for text in texts if isinstance(text, str) and (cleaned := _clean(text))]
        found += [label + text for text in cleaned_items[:LIST_LIMIT]]
        if len(cleaned_items) > LIST_LIMIT:
            found.append(f"…and {len(cleaned_items) - LIST_LIMIT} more.")
    for key, label in AFTER:
        value = report.get(key)
        if isinstance(value, str) and value.strip():
            cleaned = _clean(value)
            if cleaned:
                found.append(label + cleaned)
    return found


def _report(entry: Mapping[str, Any], run_dir: Path, report_path: str | None) -> list[str]:
    if entry.get("event") != "stage_finished" or entry.get("outcome") != "completed" or not report_path:
        return []
    try:
        path = Path(report_path)
        if path.is_symlink() or not path.is_file():
            return []
        if not path.resolve().is_relative_to(Path(run_dir).resolve()):
            return []
        if path.stat().st_size > MAX_REPORT_BYTES:
            return []
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return details(report) if isinstance(report, dict) else []


def append(
    run_dir: Path,
    at: str,
    entries: list[dict[str, Any]],
    state: Mapping[str, Any],
    *,
    reports: Mapping[int, str] | None = None,
) -> None:
    """Append ``entries`` (activity-log events saved at ``at``) to the run's log as sentences.

    A finished stage's report path may be passed in ``reports`` keyed by ``id(entry)``;
    its conclusions follow the stage's line, indented under the sentence.
    """
    stamp = dt.datetime.fromisoformat(at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    indent = " " * (len(stamp) + 4)
    ordered = sorted(entries, key=lambda item: _EVENT_ORDER.get(str(item.get("event") or ""), 6))
    rendered: list[tuple[str, list[str]]] = []
    for entry in ordered:
        text = line(entry, state)
        if not text:
            continue
        report_path = reports.get(id(entry)) if reports is not None else entry.get("report")
        rendered.append((text, _report(entry, run_dir, report_path if isinstance(report_path, str) else None)))
    has_ready_to_build = any(text == PHASES["READY_TO_EXECUTE"] for text, _ in rendered)
    lines: list[str] = []
    for text, extra in rendered:
        if has_ready_to_build and text == "Plan approved.":
            continue
        lines.append(f"{stamp}  {' '.join(text.split())}\n")
        lines += [f"{indent}{detail}\n" for detail in extra]
    if lines:
        with (Path(run_dir) / LOG_NAME).open("a", encoding="utf-8") as stream:
            stream.write("".join(lines))
