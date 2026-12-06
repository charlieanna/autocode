"""What the full-screen chat shows beside the conversation, from the status view alone.

The terminal chat (autocode_chat_client) reads ``autocode --status`` and hands each
view to its renderer. This module turns a view into the side panel's sections (where
the run is, its requirements, its tasks and open problems), keeps a log of how the run
moved from one view to the next, and lists the ``/`` commands the chat offers. It is
pure: it reads only the view it is given, never a run's files, and it decides nothing
about the run. The commands that act are the client's, and each takes only an action
the view names: ``/pause`` is the view's pause offer, ``/diff`` a saved step's
``compare`` and ``/undo`` its ``restore`` (``view["code_checkpoints"]``).
"""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

try:
    from . import autocode_chat_changeset as changeset
    from . import autocode_chat_cost as cost
    from . import autocode_chat_meter as meter
    from . import autocode_chat_recoveries as recoveries
    from . import autocode_chat_spend as spend
    from . import autocode_chat_stage_policy as stage_policy
    from . import autocode_chat_verification as verification
    from . import autocode_progress_view as progress_view
    from . import autocode_roles as roles
except ImportError:
    import autocode_chat_changeset as changeset
    import autocode_chat_cost as cost
    import autocode_chat_meter as meter
    import autocode_chat_recoveries as recoveries
    import autocode_chat_spend as spend
    import autocode_chat_stage_policy as stage_policy
    import autocode_chat_verification as verification
    import autocode_progress_view as progress_view
    import autocode_roles as roles

LOG_LIMIT = 200
STAGE_ROWS = 4  # the newest stages the panel lists; /details has every attempt
NOTHING_NEEDED = "nothing needed from you"  # the progress view's needs_you when no one is waited on
TASK_MARKS = {"done": "✓", "working": "▸", "waiting": "·", "unknown": "·"}
REQUIREMENT_MARKS = {
    "checked": "✓",
    "checked_earlier": "✓",
    "reviewed": "✓",
    "failed": "✗",
    "awaiting_review": "?",
    "unchecked": "·",
}
ASCII_MARKS = {
    "✓": "+",
    "▸": ">",
    "·": "-",
    "✗": "x",
    "?": "?",
    "±": "~",
    "$": "$",
    "∴": ":",
    "»": ">",
    "●": "*",
    "↻": "~",
    "–": "-",
}
EVENT_MARKS = {"edit": "±", "tool": "·"}  # user-facing activity; internal command text stays hidden
EVENT_ROWS = 6  # how many of the newest events the panel lists
LIVE_MARKS = {
    "thinking": "[thinking]",
    "message": "[message]",
    "edit": "[edit]",
    "tool": "[tool]",
    "command": "[command]",
}
LIVE_KINDS = {"thinking": ("thinking",), "messages": ("message",), "tools": ("edit", "tool", "command")}
LIVE_LIMIT = 500  # entries the live log keeps


@dataclass(frozen=True)
class Row:
    """One line of a panel section: a state mark, its text, and the style it is drawn in."""

    mark: str
    text: str
    style: str = "plain"


@dataclass(frozen=True)
class Section:
    title: str
    summary: str
    rows: tuple[Row, ...] = ()


@dataclass(frozen=True)
class Command:
    name: str
    description: str


@dataclass(frozen=True)
class Confirm:
    """A client command that waits for the person's yes: what it will do, then the question."""

    text: str
    question: str
    then: Callable[[], str]


COMMANDS = (
    Command("/plan", "Show the plan's requirements and how each stands"),
    Command("/tasks", "Show the task list"),
    Command("/log", "Show how the run has moved so far"),
    Command("/details", "Why the run is where it is"),
    Command("/why", "What went wrong at each stage and what AutoCode did about it"),
    Command("/spend", "Where the money went, what was spent again, and what the checking bought"),
    Command("/live", "Show or hide the live agent log; /live NAME, thinking or tools filters it"),
    Command("/diff", "The saved code steps; /diff N shows what changed since step N"),
    Command("/undo", "Go back to a saved step on a new branch: /undo N"),
    Command("/changeset", "This run's change set: every run, and approving or checking them together"),
    Command("/runs", "Your chats in every project, open and finished; /open N opens one"),
    Command("/open", "Open chat N from /runs and carry on there"),
    Command("/new", "Start a new chat in a new tab (Ctrl-T)"),
    Command("/tab", "Switch to tab N; Ctrl-←/→ step through the tabs"),
    Command("/mode", "The mode new chats start in: /mode ID"),
    Command("/engine", "The engine new chats run on: /engine NAME"),
    Command("/connect", "Backends: check one, sign in, or use it for new chats"),
    Command("/stages", "Each stage's model and reasoning level for new chats"),
    Command("/repos", "Folders AutoCode can read; /repos PATH adds one"),
    Command("/attention", "Saved alerts: inspect, acknowledge or open (also F8)"),
    Command("/panel", "Show or hide the side panel"),
    Command("/pause", "Ask AutoCode to pause after the current step"),
    Command("/cap", "Set a session cost cap: /cap N stops the run with a warning at $N (0 removes it)"),
    Command("/help", "List these commands"),
    Command("/quit", "Leave the chat; the run stays as it is"),
)


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _rows(value) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


# The commands the chat client carries out: /diff and /undo through actions its fresh status view
# names, /runs, /open and /new through the run lists (`autocode runs --json`), /mode, /engine and
# /connect through `modes list --json` and `connections list --json` (autocode_chat_setup), /stages through
# `stages list --json` (autocode_chat_stages), /changeset
# through `changeset status --json` (autocode_chat_changeset).
CLIENT_COMMANDS = (
    "/repos",
    "/diff",
    "/undo",
    "/changeset",
    "/runs",
    "/open",
    "/new",
    "/tab",
    "/mode",
    "/engine",
    "/connect",
    "/stages",
    "/attention",
)
# Leaving a working run requires its current durable-detach capability.
SWITCHING_COMMANDS = ("/open", "/new", "/tab")


# What needs a run to act on: none of these does anything before the first chat is open. ``/new``
# is not one: before a chat it says the person is already in a new chat (#1759).
RUN_COMMANDS = (
    "/plan",
    "/tasks",
    "/log",
    "/details",
    "/why",
    "/spend",
    "/live",
    "/diff",
    "/undo",
    "/changeset",
    "/tab",
    "/panel",
    "/pause",
)


def commands(
    *, asking: bool, client: bool = True, run: bool = True, detachable: bool = False, draft: bool = False
) -> list[Command]:
    """The commands that do something now. ``/pause`` only while AutoCode works: the client then
    takes the pause its fresh status view offers, or says there is none. ``/quit`` and ``/undo``
    only at a question: leaving while AutoCode works would leave it running unseen, and the view
    offers going back only at a pause; ``/open`` and ``/new`` too, as they leave this run. Without a
    client the client's commands are not offered, and before a chat is open (``run`` false) only those
    that work without one: opening a chat, /new (which says this already is one), choosing what a new
    one starts with, help and leaving. ``draft``: the client's tab that Ctrl-T opened, whose request is not
    sent yet; it has no run, but /tab still works there, as nothing is left running by leaving it (#1997)."""
    hidden = {"/pause"} if asking else {"/quit", "/undo", *SWITCHING_COMMANDS}
    if detachable:
        hidden.discard("/quit")
        hidden.difference_update(SWITCHING_COMMANDS)
    if not client:
        hidden.update(CLIENT_COMMANDS)
    if not run:
        hidden.update(RUN_COMMANDS)
        if draft:
            hidden.discard("/tab")
    return [command for command in COMMANDS if command.name not in hidden]


def matching(prefix: str, available: list[Command]) -> list[Command]:
    """The commands a typed ``/word`` could be, in menu order."""
    word = prefix.strip().lower()
    return [command for command in available if command.name.startswith(word)]


def needs_you(view: dict | None) -> str | None:
    """What the run waits on a person for. Nothing, while it continues on its own: its own words then
    name an internal step (AutoResolver reconciling an attempt), not a request."""
    view = view or {}
    needs = _mapping(view.get("progress")).get("needs_you")
    if not needs or needs == NOTHING_NEEDED or _mapping(view.get("needs")).get("kind") == "continue":
        return None
    return str(needs)


def events(view: dict | None) -> list[dict]:
    """The running attempt's user-facing edits and tool calls, oldest first (``chat.activity``)."""
    rows = _rows(_mapping(_mapping(view).get("chat")).get("activity"))
    return [row for row in rows if row.get("kind") in EVENT_MARKS and isinstance(row.get("text"), str)]


def event_row(event: dict) -> Row:
    failed = event.get("status") == "failed"
    style = "bad" if failed else "accent" if event.get("status") == "running" else "plain"
    return Row("✗" if failed else EVENT_MARKS[event["kind"]], event["text"], style)


def _planning(view: dict | None) -> bool:
    """The public phase still describes a proposed plan, not execution progress."""
    view = view or {}
    return view.get("status") not in ("COMPLETE", "TASK_COMPLETE") and (
        view.get("phase") in ("DISCOVERING", "PLANNING")
        or view.get("status") == "AWAITING_GOAL_APPROVAL"
        or _mapping(view.get("needs")).get("kind") == "approve_plan"
    )


def task_progress(view: dict | None, summary: dict | None) -> str | None:
    """Display the anchor's public coordination step, leaving member stages intact.

    This is presentation only: it never changes the view used for named actions.
    """
    view, summary = _mapping(view), _mapping(summary)
    if (
        not view.get("coordination")
        or summary.get("version") != 1
        or not summary.get("anchor")
        or summary.get("anchor") != view.get("run_dir")
    ):
        return None
    return {
        "continue": "Discovering repositories",
        "resolve": "Discovering repositories",
        "alias": "Discovering repositories",
        "repository": "Waiting for repository selection",
        "start": "Preparing repository work",
        "assign": "Preparing repository work",
        "advance": "Coordinating repository work",
        "watch": "Coordinating repository work",
        "joint_plan_start": "Preparing joint regression plan",
        "joint_plan_advance": "Preparing joint regression plan",
        "joint_advance": "Verifying joint regression",
        "verify": "Verifying joint regression",
        "joint_retry": "Verifying joint regression",
        "bind_candidates": "Preparing joint verification",
        "reconcile": "Reconciling saved coordination",
        "conversation": "Processing your message",
        "request_feedback": "Updating requirements",
        "sync_request": "Updating requirements",
        "refresh": "Refreshing repository observations",
        "rework": "Preparing repository revisions",
        "carry_approval": "Checking retained plan approval",
        "publish": "Publishing verified changes",
        "approval": "Waiting for plan approval",
        "input": "Waiting for clarification",
        "budget": "Coordination paused for budget review",
        "planning_budget": "Coordination paused for budget review",
        "coordination_resume": "Coordination paused; review recovery",
        "cancelled": "Coordination cancelled",
        "blocked": "Coordination blocked",
        "complete": "Coordination complete; see verification details",
    }.get(_mapping(summary.get("needs")).get("kind", ""), "Repository coordination; see details")


def current_line(view: dict | None) -> str | None:
    """The view's own progress line while the run works, such as "Builder working · 0 of 1 task done".
    The client says a progress line only when its stage or counts change (#1844), so a "Next: Builder"
    it said stays true in the transcript after the Builder starts; the status row reads this instead."""
    view = _mapping(view)
    line = _mapping(view.get("progress")).get("line")
    return line if view.get("status") == "RUNNING" and isinstance(line, str) and line.strip() else None


def headline(view: dict | None) -> str | None:
    """The view's own headline, named by its stage ("Planner · Waiting for you"), when it has no progress
    line: the status row is the one place the full-screen chat says what is happening now."""
    progress = _mapping(_mapping(view).get("progress"))
    text, stage = progress.get("headline"), progress.get("stage")
    if not isinstance(text, str) or not text.strip():
        return None
    text = " ".join(text.split())
    if isinstance(stage, str) and stage.strip() and stage.strip() not in text:
        text = f"{stage.strip()} · {text}"
    return text


# Receipts that prove a stream is alive but say nothing about what the agent is doing.
OPAQUE_STEPS = ("stream activity received", "Partial thought received.", "Partial message received.")


def planning_step(view: dict | None) -> str | None:
    """What the working planning agent did last, from its own ``chat.log`` rows, for the status row.

    A plan review can run for many minutes; its headline alone ("Plan Reviewer working") read as
    stuck in a live run. Only the working stage's own rows count, and only while it works."""
    progress = _mapping(_mapping(view).get("progress"))
    stage, headline = progress.get("stage"), str(progress.get("headline") or "")
    if not isinstance(stage, str) or not stage or not headline.endswith("working"):
        return None
    for row in reversed(_rows(_mapping(_mapping(view).get("chat")).get("log"))):
        agent, text = str(row.get("agent") or ""), row.get("text")
        if agent != stage and not agent.startswith(stage + " ·"):
            continue
        if not isinstance(text, str) or not text.strip() or any(mark in text for mark in OPAQUE_STEPS):
            continue
        text = " ".join(text.removesuffix(" [partial]").removeprefix("…").split())
        return {"command": "Running ", "edit": "Editing: "}.get(str(row.get("kind")), "") + text
    return None


def doing(view: dict | None) -> str | None:
    """The newest event as a short phrase for the status row, or None when the view has none."""
    if _planning(view) and (headline := _mapping(_mapping(view).get("progress")).get("headline")):
        step = planning_step(view)
        return f"{headline} · {step}" if step else str(headline)
    activity_rows = _rows(_mapping(_mapping(view).get("chat")).get("activity"))
    if activity_rows and activity_rows[-1].get("kind") == "command":
        return None
    shown = events(view)
    if not shown:
        return None
    event = shown[-1]
    verb = {"command": "Running ", "edit": "Editing: ", "tool": "Using "}[event["kind"]]
    return verb + event["text"]


def _utc_now():
    return datetime.now(UTC)


def stage_section(view: dict | None, now=None) -> Section | None:
    """Each stage the run has launched: how it went, the model it ran on, its time, tokens and cost.
    Each takes a row for how it went and one for the model it ran on and the tokens it used."""
    ran = meter.stages(view, now or _utc_now())
    if not ran:
        return None
    rows: list[Row] = []
    if len(ran) > STAGE_ROWS:
        earlier = len(ran) - STAGE_ROWS
        rows.append(Row("·", f"{earlier} earlier stage{'' if earlier == 1 else 's'}: /details", "dim"))
    for row in ran[-STAGE_ROWS:]:
        head, detail, style = meter.stage_lines(row)
        mark, _, text = head.partition(" ")
        rows.append(Row(mark, text, style))
        if detail.strip():  # the model it ran on and what it used; a stage with no model has none
            rows.append(Row(" ", detail.strip(), "dim"))
    cap = _mapping(_mapping(view).get("cost")).get("cap_usd")
    summary = " · ".join(
        part
        for part in (meter.total_text(meter.run_total(view), cap), meter.worked_text(view, now or _utc_now()))
        if part
    )
    return Section("Stages", summary, tuple(rows))


# A working stage that has written nothing for this long is said to be quiet, where the person
# looks: the fact that tells a stalled stage from a busy one before it fails.
QUIET_SECONDS = 120


def last_output_age(view: dict | None, now: datetime | None = None) -> float | None:
    """Seconds since the running attempt last wrote to its event file (``chat.last_output_at``), or
    None when the view does not say. Never negative: a clock ahead of the core's reads as now."""
    stamp = _mapping(_mapping(view).get("chat")).get("last_output_at")
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        written = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if written.tzinfo is None:
        return None
    return max(0.0, ((now or _utc_now()) - written).total_seconds())


def quiet(view: dict | None, now: datetime | None = None) -> tuple[str, bool] | None:
    """What the status row says about the running attempt's last output, and whether it is a
    warning: ("last output 12s ago", False) while it keeps writing, ("no output for 4m05s", True)
    once it has been quiet for ``QUIET_SECONDS``. None when the view carries no such time."""
    age = last_output_age(view, now)
    if age is None:
        return None
    if age >= QUIET_SECONDS:
        return f"no output for {meter.duration(age)}", True
    return f"last output {meter.duration(age)} ago", False


def sections(view: dict | None, *, launched: bool = False, task_total: dict | None = None) -> list[Section]:
    """The panel for one view: where the run is, what it is doing, then its requirements, tasks and open problems.

    ``launched``: the client has just started the run's next step, so a view that still waits on the
    person is the one read before the step saved its first state; it says so instead of asking again."""
    view = view or {}
    progress = _mapping(view.get("progress"))
    lines = activity(view)
    now = lines[0] if lines else progress.get("headline") or str(view.get("status") or "Starting").replace("_", " ")
    rows = [Row("·", line, "dim") for line in lines[1:]]
    if needs := needs_you(view):
        if launched:
            now, rows = "Starting the next step…", []
        else:
            rows.insert(0, Row("!", needs, "warn"))
    if view.get("status") in ("TASK_COMPLETE", "COMPLETE"):
        now = verification.cue(view)
    if trouble := meter.struggling(view, _utc_now()):
        rows.insert(0, Row("!", trouble, "warn"))
    result = [Section("Now", now, tuple(rows))]
    if task_total is not None:
        result.append(Section("Task usage", meter.total_text(task_total, show_pending=True)))
    if ran := stage_section(view):
        result.append(Section("Current work", ran.summary, ran.rows) if task_total is not None else ran)
    # What went wrong and what AutoCode did, newest first: a rejected answer, a Builder sent back, the
    # Investigator or the Resolver called (view.recoveries); /why has each one in full. AutoCode handled
    # each of them, so none is marked as needing the person: the newest is plain, the older ones dim.
    if went_wrong := recoveries.compact(view):
        summary, entries = went_wrong
        handled = tuple(Row(meter.RETRYING, line, "dim" if index else "plain") for index, line in enumerate(entries))
        result.append(Section("What went wrong", summary, handled))
    # Whether the delivery is verified means something once the run has finished; before then it
    # is always "not verified", and /details keeps the evidence either way.
    if verification.settled(view) and (proof := verification.compact(view)):
        summary, entries = proof
        result.append(Section(verification.title(view), summary, tuple(Row("·", line, "dim") for line in entries)))
    # Where the spend went, what was spent again and what the checking produced (view.run_metrics);
    # /spend has every job and the token split.
    if spent := spend.compact(view):
        summary, entries = spent
        result.append(Section("Spend", summary, tuple(Row("·", line, "dim") for line in entries)))
    # The Stages section already carries the run's spend, tokens and cap; /details the rest.
    if ran is None and (usage := cost.compact(view)):
        summary, entries = usage
        result.append(
            Section(
                "Current work" if task_total is not None else "Usage",
                summary,
                tuple(Row("·", line, "dim") for line in entries),
            )
        )
    if path := stage_policy.compact(view):  # which planning path a bug-fix run took and why (#1884 F2)
        summary, entries = path
        result.append(Section("Plan path", summary, tuple(Row("·", line, "dim") for line in entries)))
    coordinated = _mapping(view.get("coordination"))
    linked_rows = changeset.linked(view)
    if coordinated or (task_total is not None and linked_rows):
        count = len(_rows(coordinated.get("members"))) if coordinated else len(linked_rows) + 1
        result.append(
            Section(
                "Task",
                f"One task across {count} repositories" if count > 1 else "Finding the affected code",
                (Row("·", "/changeset shows repository details", "dim"),),
            )
        )
    elif linked := changeset.compact(view):  # manually linked runs retain their set display
        summary, entries = linked
        result.append(Section("Change set", summary, tuple(Row("·", line, "dim") for line in entries)))
    if recent := events(view):
        result.append(Section("Activity", "", tuple(event_row(event) for event in recent[-EVENT_ROWS:])))
    requirements = _mapping(progress.get("requirements"))
    if _rows(requirements.get("items")):
        result.append(
            Section(
                "Acceptance checks",
                str(requirements.get("label") or ""),
                tuple(
                    Row(
                        REQUIREMENT_MARKS.get(str(row.get("state")), "·"),
                        f"{row.get('id')} {row.get('label')}",
                        "bad"
                        if row.get("state") == "failed"
                        else "good"
                        if row.get("state") != "unchecked"
                        else "plain",
                    )
                    for row in _rows(requirements.get("items"))
                ),
            )
        )
    tasks = _mapping(progress.get("tasks"))
    if _rows(tasks.get("items")):
        result.append(
            Section(
                "Tasks",
                str(tasks.get("label") or ""),
                tuple(
                    Row(
                        TASK_MARKS.get(str(row.get("state")), "·"),
                        f"{row.get('number')}. {row.get('label')}",
                        "good"
                        if row.get("state") == "done"
                        else "accent"
                        if row.get("state") == "working"
                        else "plain",
                    )
                    for row in _rows(tasks.get("items"))
                ),
            )
        )
    problems = _mapping(progress.get("problems"))
    if type(problems.get("open")) is int and problems["open"]:
        result.append(
            Section(
                "Problems",
                f"{problems['open']} open",
                tuple(
                    Row("✗" if row.get("blocking", True) else "·", str(row.get("finding") or row.get("id")), "bad")
                    for row in _rows(problems.get("items"))
                ),
            )
        )
    return result


def pipeline_section(view: dict | None) -> Section | None:
    """The stage pipeline: each stage's job, model and status (#3070).

    Shows the standard pipeline (Requirements → Planner → Plan Reviewer → Builder →
    Tester → Completion Reviewer) with the model each stage runs and a status mark
    (● working, ! needs you, ✓ ran, – skipped, · waiting). What ran or was skipped is the
    view's ``stage_decisions``; a job is skipped only when none of its stages ran. Returns
    None when no route data."""
    view = view or {}
    routes = _mapping(view.get("routes"))
    if not routes:
        return None
    progress = _mapping(view.get("progress"))
    current_stage = progress.get("stage") or ""
    # Where each job stands is the view's pipeline projection, which names no next job before
    # the run chooses its first stage; raw next_stage still holds the creation default then.
    standing = {str(row.get("job")): row.get("state") for row in _rows(view.get("pipeline"))}
    status = view.get("status") or ""
    decisions = _rows(view.get("stage_decisions"))
    ran_jobs = {str(row.get("job")) for row in decisions if row.get("decision") == "run"}
    skipped_jobs = {str(row.get("job")) for row in decisions if row.get("decision") == "skip"} - ran_jobs
    # The level a job last ran at, which AutoCode may set below or above the saved one
    # (autocode_review_effort, autocode_plan_difficulty); before it runs, its route's level.
    ran_levels = {
        str(row.get("job")): str(_mapping(row.get("effort_choice")).get("level"))
        for row in decisions
        if row.get("decision") == "run" and _mapping(row.get("effort_choice")).get("level")
    }

    rows: list[Row] = []
    # Per-job cost from the breakdown.
    breakdown = _mapping(_mapping(_mapping(view.get("cost")).get("breakdown")))
    by_job = {str(r.get("job")): r for r in _rows(breakdown.get("by_stage"))}

    for job in roles.PIPELINE:
        route = _mapping(routes.get(roles.route_for_job(job, routes)))
        model = str(route.get("model") or "?")
        short_model = model.rsplit("/", 1)[-1] if "/" in model else model
        screen_name = roles.SCREEN[job]
        level = ran_levels.get(job) or route.get("reasoning_effort")
        level_text = f" · {level}" if level else ""

        skipped = False
        if standing.get(job) in ("working", "next"):
            if status in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL") and _needs_this_job(job, progress):
                mark, style = "!", "panel-warn"
            else:
                mark, style = "●", "panel-now"
        elif job in ran_jobs:
            mark, style = "✓", "panel-good"
        elif job in skipped_jobs and standing.get(job) in (None, "skipped"):
            # Skipped as the pipeline rows read it: no rows (a view without ``pipeline``) keeps today's reading,
            # and a job they read ``pending``, ``next`` or ``working`` keeps its plain mark.
            mark, style, skipped = "–", "dim", True
        else:
            mark, style = "·", "dim"

        # One row per stage: mark, name, model, reasoning level, cost — compact for the panel.
        cost_text = ""
        job_cost = by_job.get(screen_name)
        if job_cost:
            spent = job_cost.get("spent_usd")
            if spent is not None and spent > 0:
                cost_text = f" · ${spent:.2f}"
        rows.append(
            Row(
                mark,
                f"{screen_name} · skipped" if skipped else f"{screen_name} · {short_model}{level_text}{cost_text}",
                style,
            )
        )

    summary = ""
    if status == "TASK_COMPLETE":
        summary = "All stages done"
    elif current_stage:
        summary = f"Running: {roles.screen_name(current_stage)}"
    # Total cost and tokens in the summary line.
    cost = _mapping(view.get("cost"))
    usage = _mapping(view.get("usage"))
    tokens = _mapping(usage.get("tokens"))
    spent = cost.get("spent_usd")
    inp = tokens.get("input_tokens")
    parts = []
    if spent is not None and spent > 0:
        parts.append(f"${spent:.2f}")
    if inp and inp > 0:
        parts.append(f"{inp / 1e6:.1f}M in")
    out = tokens.get("output_tokens")
    if out and out > 0:
        parts.append(f"{out / 1e3:.0f}K out")
    if parts:
        summary = " · ".join(filter(None, [summary, *parts]))
    return Section("Pipeline", summary, tuple(rows))


def _needs_this_job(job: str, progress: dict) -> bool:
    """Whether the person is waited on for this job."""
    return bool(progress.get("needs_you"))


def compact_sections(view: dict | None, *, launched: bool = False, task_total: dict | None = None) -> list[Section]:
    """Fixed sidebar summaries, with decisions visible and detailed history available through commands."""
    result = []
    # The pipeline section goes first: the stage overview is the panel's anchor (#3070).
    pipeline = pipeline_section(view)
    if pipeline:
        result.append(pipeline)
    for section in sections(view, launched=launched, task_total=task_total):
        if section.title in ("Activity", "Plan path", "Current work", "What went wrong", "Change set"):
            continue
        if _planning(view) and section.title in ("Acceptance checks", "Tasks"):
            continue
        if section.title == "Now":
            rows = tuple(row for row in section.rows if row.style in ("warn", "bad"))
            result.append(Section(section.title, section.summary, rows))
            stage = _mapping(_mapping(view).get("progress")).get("stage")
            if isinstance(stage, str) and stage.strip():
                result.append(Section("Stage", stage.strip()))
        elif section.summary:
            rows = section.rows[:1] if section.title == "Usage" else ()
            result.append(Section("Usage" if section.title == "Stages" else section.title, section.summary, rows))
    return result


def activity(view: dict | None) -> list[str]:
    """What the run is doing, as the view's ``chat.progress`` lines say: the current step, then its
    recent attempts. The task and requirement counts it repeats are left to their own sections."""
    view = view or {}
    lines = [str(line) for line in _mapping(view.get("chat")).get("progress") or [] if line]
    progress = _mapping(view.get("progress"))
    counts = " · ".join(
        str(row.get("label"))
        for row in (_mapping(progress.get("tasks")), _mapping(progress.get("requirements")))
        if row.get("total") and row.get("label")
    )
    return [line for number, line in enumerate(lines) if number == 0 or line != counts]


def newest(lines: list[str]) -> str | None:
    """The latest attempt the activity lines name: the last of "Recent steps: A · B · C"."""
    if not lines:
        return None
    last = lines[-1].rsplit(" · ", 1)[-1]
    return last.split(": ", 1)[-1] or None


def steps(view: dict | None) -> list[dict]:
    """The run's saved code steps, in order; ``/diff N`` and ``/undo N`` count from 1."""
    return _rows(_mapping((view or {}).get("code_checkpoints")).get("rows"))


def finished_text(view: dict | None) -> str:
    """A finished run's closing line: the files its saved steps changed, the files its acceptance tests
    are in, and where to see the change. Empty when the view names no file, so nothing is claimed it
    does not name."""
    files: list[str] = []
    for path in (path for row in steps(view) for path in row.get("changed_files") or []):
        if str(path) not in files:
            files.append(str(path))
    # The acceptance tests' files are where those tests live: the Tester may have written them or
    # bound a test that was already there, so they are named apart and never counted as changed.
    tests = [
        str(path)
        for path in _mapping(_mapping(view).get("acceptance_tests")).get("files") or []
        if str(path) not in files
    ]
    said = []
    if files:
        said.append(f"Changed {len(files)} file{'' if len(files) == 1 else 's'}: {_named(files)}.")
    if tests:
        said.append(f"Acceptance tests in {_named(tests)}.")
    if not said:
        return ""
    return " ".join([*said, "/diff shows what changed."])


def _named(files: list[str]) -> str:
    return ", ".join(files[:6]) + (f" and {len(files) - 6} more" if len(files) > 6 else "")


def steps_text(view: dict | None, command: str) -> str:
    """The saved steps a bare ``/diff`` or ``/undo`` lists."""
    rows = steps(view)
    if not rows:
        return "There are no saved code steps yet. AutoCode saves one each time the Builder changes code." + (
            " Type /diff now to see what the Builder has changed so far."
            if command == "/diff" and working_offered(view)
            else ""
        )
    lines = []
    for number, row in enumerate(rows, 1):
        files = [str(path) for path in row.get("changed_files") or []]
        named = {action.get("id") for action in _rows(row.get("actions"))}
        note = "" if "compare" in named else f" (unavailable: {row.get('reason') or 'not saved'})"
        lines.append(f"{number}. {row.get('label') or row.get('id')}{note}")
        if files:
            lines.append("   " + ", ".join(files[:6]) + (f" and {len(files) - 6} more" if len(files) > 6 else ""))
    blocked = _mapping((view or {}).get("code_checkpoints")).get("blocked_reason")
    if command == "/undo":
        lines.append("Type /undo N to go back to step N." if not blocked else blocked_text(view, blocked))
    else:
        lines.append("Type /diff N to see what changed since step N.")
        if working_offered(view):
            lines.append("Type /diff now to see what the Builder has changed so far.")
    return "\n".join(lines)


def blocked_text(view: dict | None, reason: str) -> str:
    """Why going back is not offered. A finished run is not waiting on a pause, whatever the reason says."""
    if (view or {}).get("done"):
        return "Going back is offered only at a pause, and this run has finished."
    return f"Going back is not possible now: {reason}"


def working_offered(view: dict | None) -> bool:
    """Whether the view names the display-only diff of what the running Builder has changed so far."""
    return bool(_mapping(_mapping((view or {}).get("code_checkpoints")).get("working")).get("next_command"))


def comparison_text(
    comparison: dict, number: int | str = "that", *, limit: int = 400, since: str | None = None, working: bool = False
) -> str:
    """What a ``compare`` (or the running Builder's ``working``) returned: the files that differ, then the diff."""
    files = [str(path) for path in comparison.get("changed_files") or []]
    since = since or (f"step {number}" if str(number).isdigit() else "that step")
    if not files and working:
        return f"The Builder has not changed any files since {since}."
    if not files:
        return f"Nothing has changed since {since}: the files match it. /diff lists what each step changed."
    lines = [f"{len(files)} file{'' if len(files) == 1 else 's'} changed since {since}:"]
    lines.extend(f"  {path}" for path in files)
    patch = str(comparison.get("patch") or "").splitlines()
    if patch:
        lines.append("")
        lines.extend(patch[:limit])
    if len(patch) > limit or comparison.get("truncated"):
        lines.append("(The diff is longer than this; the full changes are in the run's branch.)")
    return "\n".join(lines)


def step_text(change: dict, number: int, *, limit: int = 400) -> str:
    """What a step's ``step`` action returned, for ``/diff N`` when nothing has changed since step N."""
    files = [str(path) for path in change.get("changed_files") or []]
    head = f"Nothing has changed since step {number}."
    if not files:
        return f"{head} Step {number} itself changed no files."
    lines = [f"{head} Step {number} itself changed {len(files)} file{'' if len(files) == 1 else 's'}:"]
    lines.extend(f"  {path}" for path in files)
    patch = str(change.get("patch") or "").splitlines()
    if patch:
        lines.append("")
        lines.extend(patch[:limit])
    if len(patch) > limit or change.get("truncated"):
        lines.append("(The diff is longer than this; the full changes are in the run's branch.)")
    return "\n".join(lines)


def text(name: str, view: dict | None, log: StageLog, available: list[Command] | None = None) -> str:
    """What ``/plan``, ``/tasks``, ``/log``, ``/details``, ``/why``, ``/spend`` and ``/help`` print into the conversation."""
    view = view or {}
    if name == "/help":
        commands = available if available is not None else COMMANDS
        lines = [f"{command.name:<9} {command.description}" for command in commands]
        lines.append("")
        lines.append("Tab marks: ● working · ! needs you · ✓ done")
        return "\n".join(lines)
    if name == "/log":
        return "\n".join(log.lines) or "Nothing has happened yet."
    if name == "/why":
        return recoveries.why(view)
    if name == "/spend":
        return spend.details(view)
    if name == "/details":
        explanation = _mapping(view.get("explanation")).get("explanation")
        said = str(explanation or (view.get("progress") or {}).get("line") or "AutoCode has said nothing more yet.")
        more = "\n\n".join(
            filter(
                None,
                (
                    recoveries.details(view),
                    verification.details(view),
                    cost.details(view),
                    stage_policy.details(view),
                    stage_policy.decisions(view),
                ),
            )
        )
        return said + ("\n\n" + more if more else "")
    wanted = {"/plan": "Acceptance checks", "/tasks": "Tasks"}[name]
    for section in sections(view):
        if section.title == wanted:
            return "\n".join([section.summary, *(f"{row.mark} {row.text}" for row in section.rows)])
    return "There is no plan yet." if name == "/plan" else "There is no task list yet."


def log_entries(view: dict | None) -> list[dict]:
    """Validated display entries from the running agents' public ``chat.log``."""
    rows = _rows(_mapping(_mapping(view).get("chat")).get("log"))
    return [
        row
        for row in rows
        if row.get("kind") in LIVE_MARKS
        and isinstance(row.get("id"), str)
        and isinstance(row.get("text"), str)
        and isinstance(row.get("agent"), str)
    ]


_THOUGHT = re.compile(r"thinking ~(\d+) tokens")
_WRITING = re.compile(r"writing (\S+) input: (\d+) chars")
# An opaque streaming receipt (autocode_chat_log.progress_event) proves activity in /live; as a
# stage's latest update it tells a person nothing.
_RECEIPT = re.compile(
    r"(?:Reasoning|Response) stream activity received; text unavailable\.(?: \(\d+ parts streamed\))?"
)


def live_text(text: str) -> str:
    """Keep readable prose; transport counters are activity receipts, not progress messages."""
    text = text.replace("’", "'").replace("‘", "'")
    partial = text.endswith(" [partial]")
    parts = [part.strip() for part in text.removesuffix(" [partial]").split(";")]
    if not any(_THOUGHT.fullmatch(part) or _WRITING.fullmatch(part) for part in parts):
        return text
    shown = []
    for number, part in enumerate(parts):
        if not part or _THOUGHT.fullmatch(part) or _WRITING.fullmatch(part):
            continue
        if not (number == 0 and part.startswith("…")):
            shown.append(part)
    return "; ".join(shown) + (" [partial]" if partial and shown else "")


def recent_notes(view: dict | None, limit: int = 2) -> list[str]:
    """The working stage's latest progress messages, without tool or reasoning details."""
    view = view or {}
    stage = _mapping(view.get("progress")).get("stage")
    if view.get("status") != "RUNNING" or not isinstance(stage, str) or not stage.strip() or limit < 1:
        return []
    notes: list[str] = []
    for row in log_entries(view):
        if row["kind"] != "message" or row["agent"] != stage:
            continue
        text = live_text(row["text"]).strip()
        if (
            not text
            or text == "Structured response received."
            or _RECEIPT.fullmatch(text)
            or (notes and notes[-1] == text)
        ):
            continue
        notes.append(text)
    return notes[-limit:]


@dataclass
class LiveLog:
    """What each agent has thought, said and done, kept across views: the view holds only the newest
    entries, so each is kept by its id, and a later view of the same entry updates it in place."""

    entries: dict[str, dict] = field(default_factory=dict)
    filter: str = ""

    def observe(self, view: dict | None) -> bool:
        """Add the view's new entries and update changed ones; True when anything changed."""
        changed = False
        for row in log_entries(view):
            entry = {key: row.get(key) for key in ("agent", "kind", "text", "status")}
            if self.entries.get(row["id"]) != entry:
                self.entries[row["id"]] = entry
                changed = True
        for key in list(self.entries)[:-LIVE_LIMIT]:
            del self.entries[key]
        return changed

    def agents(self) -> list[str]:
        return list(dict.fromkeys(entry["agent"] for entry in self.entries.values()))

    def shown(self) -> list[dict]:
        """Readable thinking and messages by default; tool details require their explicit filter."""
        entries = [entry for entry in self.entries.values() if live_text(entry["text"])]
        wanted = self.filter.strip().casefold()
        if wanted in LIVE_KINDS:
            return [entry for entry in entries if entry["kind"] in LIVE_KINDS[wanted]]
        if wanted:
            entries = [entry for entry in entries if wanted in entry["agent"].casefold()]
        return [entry for entry in entries if entry["kind"] in ("thinking", "message")]

    def title(self) -> str:
        return "LIVE · " + (self.filter.strip() or "all agents")

    def text(self, limit: int = 60) -> str:
        """The newest entries as plain lines, for where the pane does not fit."""
        lines = [
            f"{entry['agent']} {LIVE_MARKS[entry['kind']]} {live_text(entry['text'])}"
            for entry in self.shown()[-limit:]
        ]
        return "\n".join(lines) or (
            "No readable updates in this view." if self.entries else "No agent is working right now."
        )


def ascii_mark(mark: str) -> str:
    return ASCII_MARKS.get(mark, mark)


@dataclass
class StageLog:
    """How the run moved: one timestamped line each time a view says something new."""

    lines: list[str] = field(default_factory=list)
    _last: dict = field(default_factory=dict)
    _seen: Counter = field(default_factory=Counter)  # how many times each (kind, text, status) has been in view
    _pending: str | None = None  # a stop claim waiting for a second reading that says the same
    _logged: str | None = None  # the stop claim already kept as history, so it is written once

    def _events(self, view: dict | None) -> list[str]:
        """A line for each new user-facing event; command text is never included."""
        now = Counter((event["kind"], event["text"], event.get("status")) for event in events(view))
        said = []
        for (kind, text, status), count in now.items():
            earlier = sum(n for (k, t, _), n in self._seen.items() if (k, t) == (kind, text))
            if sum(n for (k, t, _), n in now.items() if (k, t) == (kind, text)) > earlier:
                said.append({"command": "Ran", "edit": "Edited", "tool": "Used"}[kind] + f": {text}")
            if status == "failed" and count > self._seen[(kind, text, status)]:
                said.append(f"Failed: {text}")
        if now:
            self._seen = now
        return said

    def observe(self, view: dict | None, now: float | None = None) -> bool:
        """Add what changed since the last view; True when a line was added."""
        progress = _mapping((view or {}).get("progress"))
        if not progress:
            return False
        lines = activity(view)
        facts = {
            "headline": lines[0] if lines else progress.get("headline"),
            "recent": newest(lines[1:]),
            "needs": needs_you(view),
            **{
                f"task {row.get('number')}": row.get("state")
                for row in _rows(_mapping(progress.get("tasks")).get("items"))
            },
            **{
                f"requirement {row.get('id')}": row.get("state")
                for row in _rows(_mapping(progress.get("requirements")).get("items"))
            },
            "problems": _mapping(progress.get("problems")).get("open"),
        }
        said = []
        headline = facts["headline"]
        held = progress_view.claims_a_stop(headline)
        if held:
            # One reading of a stop can be a clean finish caught between the worker exiting and its
            # report landing, so a stop claim waits for a second reading that says the same before it
            # becomes the run's history; every other headline is written as it changes.
            if headline == self._pending and headline != self._logged:
                said.append(str(headline))
                self._logged = headline
            self._pending = None if headline == self._logged else headline
        else:
            self._pending = None
        for key, value in facts.items():
            if key == "headline" and held:
                continue
            if self._last.get(key) == value or value in (None, ""):
                continue
            if key in ("headline", "recent"):
                said.append(str(value))
            elif key == "needs":
                said.append(f"Needs you: {value}")
            elif key == "problems" and (value or key in self._last):
                said.append(f"{value} open problem{'' if value == 1 else 's'}")
            elif key.startswith("task ") and value in ("working", "done"):
                said.append(f"Task {key[5:]} {'started' if value == 'working' else 'done'}")
            elif key.startswith("requirement ") and value != "unchecked":
                said.append(f"{key[12:]} {str(value).replace('_', ' ')}")
        said.extend(self._events(view))
        self._last = facts
        stamp = time.strftime("%H:%M:%S", time.localtime(now))
        self.lines.extend(f"{stamp} {line}" for line in said)
        del self.lines[:-LOG_LIMIT]
        return bool(said)


RUN_STATES = {"TASK_COMPLETE": "complete", "COMPLETE": "complete", "COMPLETED": "complete"}


def _readable(row: dict) -> bool:
    return row.get("availability") in (None, "available")


def run_rows(listed: list[dict], here=None) -> list[dict]:
    """The chats /runs numbers, grouped by project: this project first, then the others by their
    latest activity; newest first within each. Another project's chat that cannot be read (its run
    was deleted) is left out; ``hidden`` counts those."""
    seen: set[str] = set()
    groups: dict[str, list[dict]] = {}
    for row in listed:
        if not isinstance(row, dict) or not row.get("run_dir") or str(row["run_dir"]) in seen:
            continue
        seen.add(str(row["run_dir"]))
        workspace = str(row.get("workspace") or "")
        if here is not None and workspace != str(here) and not _readable(row):
            continue
        groups.setdefault(workspace, []).append(row)

    def newest(row: dict) -> tuple[str, str]:
        return (str(row.get("updated_at") or ""), str(row.get("run_dir")))

    for rows in groups.values():
        rows.sort(key=newest, reverse=True)
    order = [str(here)] * (str(here) in groups) + sorted(
        (workspace for workspace in groups if workspace != str(here)),
        key=lambda workspace: newest(groups[workspace][0]),
        reverse=True,
    )
    return [row for workspace in order for row in groups[workspace]]


def hidden(listed: list[dict], here) -> int:
    """How many of another project's chats /runs leaves out because they cannot be read."""
    return sum(
        1
        for row in listed
        if isinstance(row, dict) and str(row.get("workspace") or "") != str(here) and not _readable(row)
    )


def run_state(row: dict) -> str:
    """A chat's state in a few words: complete, what it needs you for, working, or unreadable."""
    if row.get("availability") not in (None, "available"):
        return "cannot be read"
    if done := RUN_STATES.get(str(row.get("status") or "")):
        return done
    if row.get("bucket") == "needs you":
        return f"needs you: {row.get('pause_category_label') or row.get('needs') or 'a decision'}"
    return str(row.get("bucket") or row.get("status") or "unknown")


def project_name(workspace: str, here=None) -> str:
    """A project's heading in /runs: its folder name, where it is, and whether it is this one."""
    path = workspace.replace(str(Path.home()), "~", 1) if workspace else "(unknown project)"
    name = Path(workspace).name if workspace else "Other"
    return f"{name}  {path}" + ("  (this project)" if here is not None and workspace == str(here) else "")


def runs_text(rows: list[dict], current=None, *, here=None, left_out: int = 0) -> str:
    """What /runs prints: each chat's number, request, state and when it last moved, under its project."""
    if not rows:
        return "No chats yet. Type a request to start one."
    lines: list[str] = []
    grouped = here is not None or len({str(row.get("workspace") or "") for row in rows}) > 1
    project = None
    for number, row in enumerate(rows, 1):
        workspace = str(row.get("workspace") or "")
        if grouped and workspace != project:
            project = workspace
            if lines:
                lines.append("")
            lines.append(project_name(workspace, here))
        title = row.get("title") or row.get("name") or row.get("run_dir")
        mark = "  (this chat)" if current is not None and str(row.get("run_dir")) == str(current) else ""
        when = str(row.get("updated_at") or "").replace("T", " ")[:16]
        lines.append(f"{number:>3}. {title}{mark}")
        linked = " · change set" if row.get("changeset") else ""
        lines.append(f"     {run_state(row)}" + (f" · {when}" if when else "") + linked)
    if sets := changeset.groups(rows):
        lines.extend(["", *sets])
    if left_out:
        lines.append(f"({left_out} more in other projects cannot be opened: their runs were removed.)")
    lines.append("Type /open N to open one, or /new to start another.")
    return "\n".join(lines)
