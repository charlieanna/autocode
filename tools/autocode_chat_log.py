"""The chat's live agent log: what each running agent thinks, says and does, from its own event file.

``view["chat"]["log"]`` is the terminal chat's live log (owner decision 2026-10-21): for the attempt
supervised now, and for each parallel Builder whose own attempt is supervised now, its reasoning,
its messages, and the commands, edits and tool calls ``chat.activity`` already names, each tagged with
the agent's screen name, and the Orchestrator's newest dispatch summary. Unlike ``chat.activity`` it copies reasoning and message prose, collapsed to
one line, bounded to its newest words and with credential-shaped text redacted; tool output is never
copied. It is display only: never proof that a command passed, a change is right or a requirement is
met, never a report and never authority to approve or retry. Only the tail of an event file inside
the attempt's own run directory is read, and an attempt that cannot be confirmed as supervised shows
nothing.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_attempt_ledger as attempt_ledger
    from . import autocode_chat_activity as activity
    from . import autocode_repair_effort as repair_effort
    from . import autocode_review_effort as review_effort
    from . import autocode_roles as roles
    from . import autocode_stage_backend as stage_backend
    from . import autocode_stage_choices as stage_choices
    from . import autocode_util as util
except ImportError:
    import autocode_attempt_ledger as attempt_ledger
    import autocode_chat_activity as activity
    import autocode_repair_effort as repair_effort
    import autocode_review_effort as review_effort
    import autocode_roles as roles
    import autocode_stage_backend as stage_backend
    import autocode_stage_choices as stage_choices
    import autocode_util as util

LIMIT = 40  # entries from one attempt
PROSE_LIMIT = 400
WORKER_LIMIT = 8  # parallel Builders read in one view
PROSE = {"reasoning": "thinking", "agent_message": "message", "text": "message"}  # an event's kind in the log
LIST_ITEM = re.compile(r"\s*(?:\d{1,2}[.)]|[-*•])\s")  # a line that is an item of a list
SENTENCE = re.compile(r"(?<![0-9])[.!?:] +(?=[A-Z`])")  # where a sentence ends; not "1. " in a list
REPEAT = 0.6  # a thought sharing this much of its words with the one before it repeats it
DOING = {"thinking": "thinking", "message": "writing", "command": "running a command", "edit": "editing files"}
CODEX_ROWS = ("item.started", "item.updated", "item.completed")


def _join_lines(text: str) -> str:
    """Lines as one, keeping a list's items apart: "files: 1. a; 2. b; Read them", not "1. a 2. b Read them"."""
    lines = text.split("\n")
    joined = lines[0]
    for before, line in zip(lines, lines[1:], strict=False):
        listed = LIST_ITEM.match(before) or LIST_ITEM.match(line)
        ended = not before.strip() or before.rstrip()[-1] in ".:;,!?"
        joined += ("; " if listed and not ended else " ") + line
    return joined


def _prose(value, *, streaming=False) -> str:
    """Model text as one line, bounded: control characters and runs of space collapsed, secrets
    redacted. Finished text keeps its first words and ends with an ellipsis where it was cut; text
    still streaming keeps its newest words behind one, and says ``[partial]``. The cut is at a word
    boundary where there is one; a bracketed notice in its place read as part of the thought (#2762).
    """
    text = " ".join("".join(char if char.isprintable() else " " for char in _join_lines(str(value or ""))).split())
    text = util.redact(text)
    suffix = " [partial]" if streaming and text else ""
    if len(text) + len(suffix) <= PROSE_LIMIT:
        return text + suffix
    if streaming:
        start = len(text) - (PROSE_LIMIT - len(suffix) - 1)
        # Begin at a sentence where the kept words hold one, so a thought does not open mid-sentence.
        sentence = SENTENCE.search(text, start)
        boundary = sentence.end() if sentence else text.find(" ", start) + 1
        if 0 < boundary < len(text) - 1:
            start = boundary
        return "…" + text[start:] + suffix
    end = PROSE_LIMIT - 1
    boundary = text.rfind(" ", 0, end + 1)
    if boundary > 0:
        end = boundary
    return text[:end].rstrip() + "…"


def _structured_response(text: str) -> bool:
    """Recognize a leading JSON object, including a streaming prefix, only for display."""
    text = text.strip()
    if text.startswith("```"):
        opening, _, text = text.partition("\n")
        if opening not in ("```", "```json"):
            return False
        text = text.strip()
    if not text.startswith("{"):
        return False
    rest = text[1:].lstrip()
    if rest and rest[0] not in ('"', "}"):
        return False
    try:
        _, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return True  # a partial report must not leak fragments before it finishes
    return text[end:].strip() in ("", "```")  # retain prose or a question after an example


def _report_after_prose(text: str) -> int | None:
    """Where a fenced JSON report begins after readable prose (a Plan Reviewer's summary, then its
    report), or None. A fenced example followed by more prose or a question is not a report."""
    start = text.find("```")
    while start > 0:
        if _structured_response(text[start:]):
            return start
        start = text.find("```", start + 3)
    return None


def prose_event(row: dict) -> tuple[str, dict] | None:
    """A reasoning or message row (a Codex-style item, or an OpenCode or Kilo ``text`` or ``reasoning``
    part) as an event; a later snapshot of the same item has the same key."""
    item, part = row.get("item"), row.get("part")
    if row.get("type") in CODEX_ROWS and isinstance(item, dict):
        kind, identifier, text = PROSE.get(str(item.get("type"))), item.get("id"), item.get("text")
    elif row.get("type") in ("text", "reasoning") and isinstance(part, dict):
        kind, identifier, text = PROSE.get(str(row["type"])), part.get("id"), part.get("text")
    else:
        return None
    if kind is None or not isinstance(identifier, (str, int)) or not isinstance(text, str):
        return None
    if kind == "message" and (_structured_response(text) or (start := _report_after_prose(text)) is not None):
        partial = row.get("type") in ("item.started", "item.updated")
        shown = "Receiving a structured response. [partial]" if partial else "Structured response received."
        if not _structured_response(text) and (before := _prose(text[:start])):
            shown = f"{before} {shown}"
        return f"{kind}:{identifier}", {"kind": kind, "text": shown}
    shown = _prose(text)
    if shown and row.get("type") in ("item.started", "item.updated"):
        # Only the item's completion establishes a whole message. A turn may end
        # without a final snapshot; its retained fragment must still say partial.
        if len(text.split()) == 1:
            shown = "Partial thought received." if kind == "thinking" else "Partial message received."
        else:
            shown = _prose(text, streaming=True)
    return (f"{kind}:{identifier}", {"kind": kind, "text": shown}) if shown else None


def progress_event(row: dict) -> tuple[str, dict] | None:
    """A streaming receipt: the reasoning's newest words when the hook previewed them, otherwise an
    opaque line that proves activity, never the content of a response."""
    progress = row.get("progress")
    if row.get("type") != "autocode_progress" or not isinstance(progress, dict):
        return None
    kind, identifier, position = progress.get("kind"), progress.get("id"), progress.get("position")
    if (
        kind not in ("reasoning", "text")
        or not isinstance(identifier, (str, int))
        or isinstance(identifier, bool)
        or not str(identifier).strip()
        or not isinstance(position, int)
        or isinstance(position, bool)
        or position <= 0
        or progress.get("nonwhite") is not True
    ):
        return None
    name = "Reasoning" if kind == "reasoning" else "Response"
    shown = PROSE[kind]
    preview = progress.get("preview")
    final = progress.get("final") is True
    if kind == "reasoning" and isinstance(preview, str) and (text := _prose(preview, streaming=not final)):
        # The provider hook's newest reasoning words, bounded and redacted again here; once the part has
        # ended, its opening words, so a finished thought reads from its start and is not marked partial.
        # A response part (possibly the report) never carries a preview, so it stays an opaque receipt.
        if final and progress.get("cut") is True and not text.endswith("…"):
            text += "…"
        return f"{shown}:{identifier}", {"kind": shown, "text": text}
    return f"{shown}:{identifier}", {
        "kind": shown,
        "text": f"{name} stream activity received; text unavailable.",
        "status": "streaming",
    }


def _receipts(entries: dict[str, dict]) -> dict[str, dict]:
    """One line per kind of opaque streaming receipt, saying how many parts it stands for.

    A provider that streams no reasoning or reply text sends one receipt per part, and a run's worth of
    identical "text unavailable" lines buries the tool calls a person opens the live log to see (#1999).
    A lone receipt keeps the wording it has today, and the key of the first keeps its place in the list.
    """
    kept: dict[str, dict] = {}
    first: dict[str, str] = {}
    counts: dict[str, int] = {}
    for key, entry in entries.items():
        kind = str(entry["kind"]) if entry.get("status") == "streaming" else None
        if kind is None:
            kept[key] = entry
            continue
        counts[kind] = counts.get(kind, 0) + 1
        if kind not in first:
            first[kind] = key
            kept[key] = dict(entry)
    for kind, key in first.items():
        if counts[kind] > 1:
            kept[key]["text"] = f"{kept[key]['text']} ({counts[kind]} parts streamed)"
    return kept


def _words(text: str) -> set[str]:
    return {word.strip(".,:;`'\"()…").lower() for word in text.split()} - {""}


def _repeats(entries: dict[str, dict]) -> dict[str, dict]:
    """Without a thought that says again what the thought before it said.

    A model often restates its plan before each tool call ("Let me read these files", then "Let me
    look at these files more carefully"), and a log of near-identical thoughts hides the steps
    between them. A thought that shares most of its words with the previous one is left out; the
    first one stays, so an entry a client already shows keeps its place.
    """
    kept: dict[str, dict] = {}
    previous: set[str] = set()
    for key, entry in entries.items():
        if entry.get("kind") == "thinking" and entry.get("status") != "streaming":
            words = _words(str(entry.get("text") or ""))
            if len(words) >= 8 and previous and len(words & previous) / len(words | previous) >= REPEAT:
                continue
            previous = words
        kept[key] = entry
    return kept


def now(log: list[dict]) -> list[dict]:
    """``chat.now``: one line for each agent in the log saying what it is doing, from its newest entry."""
    newest: dict[str, dict] = {}
    for entry in log:
        if entry.get("agent") == "Orchestrator" or entry["id"].startswith("effort:"):
            continue  # a runner note, not the agent at work
        newest.pop(entry["agent"], None)
        newest[entry["agent"]] = entry
    found = []
    for agent, entry in newest.items():
        summary = entry.get("summary")
        doing = activity.DOING.get(summary) if isinstance(summary, str) else None
        if doing is None and isinstance(summary, str) and summary.startswith("Used "):
            doing = "using " + summary[len("Used ") :]
        found.append({"agent": agent, "text": doing or DOING.get(entry["kind"], "working")})
    return found


def read(path: Path, workspace=None) -> list[tuple[str, dict]]:
    """The newest entries in an attempt's event file, oldest first, each with its key in that file."""
    entries: dict[str, dict] = {}
    supplied_prose: set[str] = set()
    for row in activity.rows(path):
        found = prose_event(row)
        if found is not None:
            supplied_prose.add(found[0])
        else:
            found = progress_event(row)
            if found is not None and found[0] in supplied_prose:
                continue  # a late opaque receipt must not replace the provider's actual prose
            if found is None:
                found = (
                    activity.item_event(row, workspace)
                    if isinstance(row.get("item"), dict)
                    else activity.part_event(row, workspace)
                )
                if found is not None:
                    found = (f"{found[1]['kind']}:{found[0]}", found[1])
        if found is not None:
            entries[found[0]] = found[1]  # a later row for the same item replaces it in place
    return list(_repeats(_receipts(entries)).items())[-LIMIT:]


def _attempt(active, root: Path, workspace, agent: str) -> list[dict]:
    """One attempt's entries, each with an id that stays the same across views."""
    if not isinstance(active, dict) or not isinstance(active.get("events"), str):
        return []
    path = Path(active["events"]).resolve()
    if not path.is_relative_to(root.resolve()):
        return []
    tag = hashlib.sha256(str(path).encode()).hexdigest()[:10]  # item ids repeat across attempts
    return [{"id": f"{tag}:{key}", "agent": agent, **entry} for key, entry in read(path, workspace)]


def _agent(stage: str, state: RunState, milestone=None) -> str:
    name = roles.screen_name(stage, state) or "AutoCode"
    return f"{name} · task {milestone}" if milestone and roles.job_for_stage(stage, state) == "builder" else name


def _workers(state: RunState, workspace, supervised: Callable[[dict], bool]) -> list[dict]:
    """The parallel Builders working now, each from its own run's saved attempt."""
    batch = state.get("orchestration_batch")
    if not isinstance(batch, dict) or batch.get("status") != "BUILDING" or not workspace:
        return []
    home = Path(workspace).resolve()
    found: list[dict] = []
    running = [row for row in batch.get("workers") or [] if isinstance(row, dict) and row.get("status") == "RUNNING"]
    for row in running[:WORKER_LIMIT]:
        if not isinstance(row.get("run_dir"), str):
            continue
        run_dir = Path(row["run_dir"]).resolve()
        if not run_dir.is_relative_to(home):
            continue
        try:
            child = json.loads((run_dir / "state.json").read_text())
        except (OSError, ValueError):
            continue
        active = attempt_ledger.running_stage(child) if isinstance(child, dict) else None
        if not isinstance(active, dict) or not supervised(active):
            continue  # a Builder that cannot be confirmed as working shows nothing
        agent = _agent(str(active.get("stage") or "builder"), state, row.get("milestone_id"))
        found.extend(_attempt(active, run_dir, child.get("workspace") or row.get("workspace"), agent))
    return found


def _dispatch_note(state: RunState) -> list[dict]:
    """The Orchestrator's newest decision since the person's last turn, as one message. It runs no
    model and finishes at once, so without this note the log never shows that it ran."""
    turns = state.get("turns") or []
    since = turns[-1].get("at") if turns and isinstance(turns[-1], dict) else None
    for record in reversed(state.get("stages") or []):
        if not isinstance(record, dict) or record.get("stage") != "orchestrator":
            continue
        at, summary = record.get("finished_at"), record.get("summary")
        if not record.get("runner_owned") or not isinstance(at, str) or not isinstance(summary, str):
            return []
        if isinstance(since, str) and at <= since:
            return []
        text = _prose(summary)
        return [{"id": f"orchestrator:{at}", "agent": _agent("orchestrator", state), "kind": "message", "text": text}]
    return []


def _clock() -> datetime:
    return datetime.now(UTC)


def _launch_names(active: dict, *, default_provider: str | None = None) -> tuple[str, str]:
    """The backend tool and the model an attempt runs, as a person knows them ("Kilo", "glm-5.3").

    A stage record keeps its model in ``launch_route`` and its backend in ``provider`` (Kilo, Claude
    Code on the OpenCode facade) or ``engine`` (Codex, OpenCode); it has no top-level ``model``, so
    reading one named every live attempt "the model" (2026-11-18)."""
    launch = active.get("launch_route")
    route: dict = launch if isinstance(launch, dict) else {}
    model = str(route.get("model") or active.get("model") or "").strip()
    backend = stage_backend.name(active, default_provider=default_provider) or ""
    return stage_choices.BACKEND_LABELS.get(backend, ""), model


def _start_note(active: dict, agent: str, *, started: bool, default_provider: str | None = None) -> list[dict]:
    """One message saying what runs before the stage's first reply, and how long it has taken so far.

    Before the provider writes its first event the log was empty and the chat showed only "Requirements
    working": a Kilo launch on macOS spent 27 s starting before glm-5.3 answered "hi" in 3 s (2026-11-15).
    AutoCode's own preparation is done by then (0.2 to 1 s of the wait in 20 Requirements launches); the
    rest is the backend tool starting and the model reading the request before it writes a word, so the
    note names both. The entry keeps its id, so once the model answers it reads as started rather than
    as still waiting."""
    at = active.get("started_at")
    if not isinstance(at, str):
        return []
    backend, model = _launch_names(active, default_provider=default_provider)
    who = model or "the model"
    if started:
        text = f"{backend or 'The backend'} started; {who} is replying."
    else:
        try:
            began = datetime.fromisoformat(at.replace("Z", "+00:00"))
            seconds = max(0, int((_clock() - began).total_seconds())) if began.tzinfo else None
        except ValueError:
            seconds = None
        waited = f" ({seconds} s so far)" if seconds is not None else ""
        text = f"{backend or 'The backend'} is starting and {who} is reading the request; its first reply shows here{waited}."
    return [{"id": f"start:{at}", "agent": agent, "kind": "message", "text": text}]


def _effort_note(active: dict, agent: str) -> list[dict]:
    """One message when the running review works one level below the person's saved level, saying why
    (autocode_review_effort); the attempt's own entries follow it.

    Format-only report repairs (autocode_repair_effort) are quiet internal machinery, never announced
    in the live chat log; their level choice remains in Run details / Attempts.
    """
    choice = active.get("effort_choice")
    if (
        active.get("report_only")
        or str(active.get("stage") or "").endswith("_report_repair")
        or (isinstance(choice, dict) and choice.get("reason") == repair_effort.REASON)
    ):
        return []
    text, started = review_effort.note(choice), active.get("started_at")
    if not text or not isinstance(started, str):
        return []
    return [{"id": f"effort:{started}", "agent": agent, "kind": "message", "text": text}]


def project(
    state: RunState,
    public,
    run_dir,
    *,
    supervised: Callable[[dict], bool],
    finished=False,
    stopped=False,
) -> list[dict]:
    """What the running agents think and do now, or none unless the run works on its own.

    ``supervised(active_stage)`` says whether a parallel Builder's own attempt is supervised now; the
    run's own attempt is confirmed by the view's ``liveness``, as ``chat.activity`` is."""
    if public.get("status") != "RUNNING" or (public.get("needs") or {}).get("kind") != "continue" or stopped:
        return []
    workspace = state.get("workspace") or public.get("workspace")
    found: list[dict] = _dispatch_note(state)
    active = attempt_ledger.running_stage(state)
    if (
        isinstance(active, dict)
        and not finished
        and run_dir is not None
        and (public.get("liveness") or {}).get("kind") == "supervised"
    ):
        milestone = (state.get("current_task") or {}).get("milestone_id")
        agent = _agent(str(active.get("stage") or ""), state, milestone)
        found.extend(_effort_note(active, agent))
        entries = _attempt(active, Path(run_dir), workspace, agent)
        found.extend(
            _start_note(
                active,
                agent,
                started=bool(entries),
                default_provider=(state.get("settings") or {}).get("provider"),
            )
        )
        found.extend(entries)
    return found + _workers(state, workspace, supervised)
