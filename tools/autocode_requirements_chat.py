"""Requirements conversation policy and bounded assistant-text projection.

The existing task controller owns dispatch and sessions. Requirements is the first
stage of every run and follow-up turn that has it (#1860), and its report names the
job (#1846): a discussion with nothing to write is answered by Requirements itself and
ends the turn (``answer_now``), and any other job starts once nothing stands in front of
it (``start_named_job``). In a chat run
(spec-first) Requirements answers every message first, whatever it says; until
it finds work to do, the person's newest reply becomes the run's task, and a job
other than a question starts once the person approves what Requirements understood; a
chat report that names no job is then planned as a build.
This module also reads only the active stage's assistant reply, never tool
output or reasoning. A partial reply carries no planning authority.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_plan_chat as plan_chat
    from . import autocode_publish_turn as publish_turn
    from . import autocode_requirements_answer as requirements_answer
    from . import autocode_requirements_file as requirements_file
    from . import autocode_requirements_review as requirements_review
    from . import autocode_task_input as task_input
    from . import autocode_workflows as workflows
except ImportError:
    import autocode_discussion_scope as discussion_scope
    import autocode_plan_chat as plan_chat
    import autocode_publish_turn as publish_turn
    import autocode_requirements_answer as requirements_answer
    import autocode_requirements_file as requirements_file
    import autocode_requirements_review as requirements_review
    import autocode_task_input as task_input
    import autocode_workflows as workflows

STAGE = "requirements_gather"

# The runner's own question when a chat names nothing to do yet ("hi"). It keeps the conversation
# open for the person's next message; the chat shows Requirements' reply, not this wording.
OUTCOME_QUESTION = "What would you like me to help you build, change, fix, or review in this project?"
OUTCOME_PREFIX = "outcome-"


def holds_chat_open(question) -> bool:
    """Whether ``question`` is the runner's own requested-outcome question, not one Requirements asked."""
    return (
        isinstance(question, dict)
        and str(question.get("id") or "").startswith(OUTCOME_PREFIX)
        and question.get("question") == OUTCOME_QUESTION
    )


def enabled(state: RunState):
    return bool(
        (state.get("settings") or {}).get("spec_first")
        and (not requirements_review.current_turn_has_contract(state) or plan_chat.pending(state))
    )


def _first_conversation(state: RunState):
    return enabled(state) and not state.get("turns") and "workflow" in state


def gather_first(state: RunState):
    """Gather an unpinned chat brief. Every task goes through Requirements first (#3010),
    except when an outer-agent `--requirements-file` handoff starts directly at the Planner."""
    if not _first_conversation(state) or state.get("stages") or requirements_file.has_outer_handoff(state):
        return False
    intake = state.get("design_intake") or {}
    if intake.get("status") == "PENDING":
        intake["return_stage"] = STAGE
    else:
        state["next_stage"] = STAGE
    return True


def opener(state: RunState):
    """The message a chat run opened with, kept as task:0 after a later reply became the task."""
    if not (state.get("settings") or {}).get("spec_first"):
        return None
    tasks = [row for row in state.get("source_log") or [] if str(row.get("id", "")).startswith("task:")]
    if len(tasks) == 1 and tasks[0].get("kind") == "task" and tasks[0].get("text"):
        return str(tasks[0]["text"])
    return None


def adopt_reply(state: RunState):
    """Until Requirements finds work in the conversation, the person's newest reply becomes the task."""
    report = (state.get("requirements_handoff") or {}).get("report")
    if not _first_conversation(state) or not isinstance(report, dict) or _found_work(report):
        return False
    # Answering one of several questions waits for the rest, which stay with this report.
    if state.get("pending_questions"):
        return False
    events = state.get("user_events") or []
    event = events[-1] if events else {}
    if event.get("actor") != "user_cli" or event.get("kind") not in ("brief_feedback", "answer"):
        return False
    if str(event.get("question_id", "")).startswith(requirements_review.PREFIX):
        return False
    text = str(event.get("text") or "").strip()
    if not text or text == state.get("task"):
        return False
    # The source log keeps the opening message as task:0; the reply is saved there as its own source.
    task_input.assign(state, text)
    state.update({"next_stage": STAGE, "phase": "DISCOVERING"})
    return True


def _found_work(report: dict) -> bool:
    """Requirements found work in the request: it named a job or stated a requirement.

    While it asks which reading the person means (#4367), its requirements are still empty, but it has
    named the job; a reply then answers its question about the request and never replaces the request.
    A greeting or small talk is ``job: none`` with nothing gathered."""
    return bool(report.get("requirements")) or str(report.get("job") or "none") != "none"


def after_answers(state: RunState, *, queue) -> None:
    """Apply the same Requirements transition after flag, inline and delegated answers.

    Answers are new Requirements input. A confirmation starts only the exact
    understanding it approved; neither path grants plan approval.
    """
    requirements_review.after_answers(state, queue=queue)
    start_after_approval(state)


def start_after_approval(state: RunState):
    """Once the person approves what Requirements understood, start the job it named, a build when it named none.

    The job keeps ``workflow.then`` as the build pipeline's entry, so a later request is gathered
    again; ``requirements_approved`` tells workflows._start that this one already was.
    """
    # Every turn of a chat begins at Requirements (#1860), so a follow-up's approval starts its job too.
    # The default flow asks the same question when the person has assumptions to confirm (#3603).
    handoff = requirements_review.current_turn_handoff(state)
    if not handoff or "workflow" not in state or state.get("pending_questions"):
        return False
    if state.get("next_stage") != requirements_review.NEXT:
        return False
    review_id = requirements_review.review_question(state)["id"]
    if not (
        enabled(state)
        or (
            not requirements_review.current_turn_has_contract(state)
            and (
                requirements_review.approved_by_review(state, review_id)
                or requirements_review.awaits_confirmation(state)
            )
        )
    ):
        return False
    answer = (state.get("answers") or {}).get(review_id) or {}
    if not requirements_review.approves(state, answer):
        return False
    kind = state["workflow"].get("kind")
    if kind is None:
        # Requirements named the job the person just approved (#1846), or none, which plans as a build.
        state["workflow"]["requirements_approved"] = True
        workflows.from_requirements(state, handoff.get("report") or {}, {"output": handoff.get("output")})
    elif not state["workflow"].get("requirements_approved"):
        # Already pinned but not yet approved (#3010): mark approved; the full pipeline is set up.
        state["workflow"]["requirements_approved"] = True
    else:
        return False
    return True


def answer_now(state: RunState, record: dict) -> bool:
    """Requirements answers a discussion itself and the turn ends there (owner request, 2026-11-09).

    Every task that changes something goes through the full pipeline (#3010). A discussion changes
    nothing: a question, a tradeoff, "why does this happen", with no file to write
    (requirements_answer.conversational). Planning, approving and building it spent a plan, a Builder and two
    reviews on a reply, so Requirements' own reply is recorded as the answer
    (requirements_answer.answer_from_requirements) and the run finishes the turn; the person's next message is
    a follow-up turn that starts at Requirements again, and may ask for a change. Unanswered open
    questions still stop the run first, and a discussion whose answer is to be written down is planned
    like any other change."""
    if "workflow" not in state:
        return False
    report = requirements_review.current_turn_handoff(state).get("report") or {}
    known = (state.get("workflow") or {}).get("kind")
    if known is None and publish_turn.named(report):
        # "Create a PR" after a finished task: nothing to plan; the runner opens it once the turn is saved.
        if any(row.get("id") not in (state.get("answers") or {}) for row in report.get("open_questions") or []):
            return False
        publish_turn.finish(state, report, record)
        return True
    if not requirements_answer.answers_itself(
        report,
        known_kind=known,
        answered=state.get("answers") or {},
        user_texts=discussion_scope.user_texts(state),
    ):
        return False
    if known is None:
        workflows.from_requirements(state, report, record)
    requirements_answer.answer_from_requirements(state, report, record)
    return True


def start_named_job(state: RunState, record: dict) -> bool:
    """Start the job Requirements named once no question stands in front of it (#1860).

    A plain CLI run with nothing for the person to answer or confirm has no confirmation stop, and
    neither has a turn whose own plan already stands (requirements_review.current_turn_has_contract);
    a chat's handoff, or one with assumptions to confirm, waits for the person's approval instead
    (start_after_approval). A report that names no job plans as a build. A job already known
    (pinned with --workflow) keeps the stage the handoff chose."""
    if (state.get("workflow") or {}).get("kind") is not None or "workflow" not in state:
        return False
    workflows.from_requirements(state, (state.get("requirements_handoff") or {}).get("report") or {}, record)
    return True


# Moved to requirements_review, which also shows the reply beside a run's questions (understood).
without_classification = requirements_review.without_classification


def reply(state: RunState):
    report = requirements_review.current_turn_handoff(state).get("report") or {}
    text = report.get("assistant_reply")
    return without_classification(text.strip()) if isinstance(text, str) else ""


def retain_reply(state: RunState, event):
    """Keep the assistant side of a requirements exchange beside its saved reply."""
    if enabled(state) and event.get("actor") == "user_cli":
        spoken = reply(state) or "\n\n".join(q["question"] for q in state.get("pending_questions", []))
        if spoken:
            event["assistant_reply"] = spoken


def partial_string(text):
    """Decode only the JSON assistant_reply string, including a truncated suffix."""
    match = re.search(r'"assistant_reply"\s*:\s*"', text)
    if not match:
        return ""
    start = match.end()
    escaped = False
    end = len(text)
    for index in range(start, len(text)):
        char = text[index]
        if char == '"' and not escaped:
            end = index
            break
        escaped = char == "\\" and not escaped
    fragment = text[start:end]
    # A stream can end inside a backslash or a six-character Unicode escape.
    for trim in range(min(6, len(fragment)) + 1):
        try:
            return json.loads('"' + (fragment[:-trim] if trim else fragment) + '"')[:12000]
        except (ValueError, TypeError):
            continue
    return ""


def streaming_reply(state: RunState, run_dir):
    active = state.get("active_stage") or {}
    if not isinstance(active, dict):
        return ""
    if active.get("stage") == STAGE + "_report_repair":
        # Keep the already displayed reply provisional while its structured
        # report is repaired. This grants no approval or report authority.
        active = (state.get("pending_report_repair") or {}).get("original") or {}
    if (
        not isinstance(active, dict)
        or not enabled(state)
        or active.get("stage") != STAGE
        or not run_dir
        or not active.get("events")
    ):
        return ""
    root = Path(run_dir).resolve()
    path = Path(active["events"]).resolve()
    if not path.is_relative_to(root):
        return ""
    try:
        with path.open("rb") as source:
            source.seek(0, 2)
            source.seek(max(0, source.tell() - 262144))
            lines = source.read(262144).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    texts: dict[str, str] = {}
    live = ""
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") == "autocode_chat_reply" and isinstance(row.get("reply"), str):
            live = row["reply"][:12000]
        part_value = row.get("part")
        part: dict[str, object] = part_value if isinstance(part_value, dict) else {}
        part_text = part.get("text")
        if row.get("type") == "text" and isinstance(part_text, str):
            texts[str(part.get("id", len(texts)))] = part_text
        item_value = row.get("item")
        item: dict[str, object] = item_value if isinstance(item_value, dict) else {}
        if row.get("type") in ("item.updated", "item.completed") and item.get("type") == "agent_message":
            item_text = item.get("text", "")
            texts[str(item.get("id", len(texts)))] = item_text if isinstance(item_text, str) else ""
    if live:
        return without_classification(live)
    # Later messages replace earlier ones, so a short intermediate reply is shown
    # only until the next one (or the final report) lands. Growing item.updated
    # text is the same story: the newest extract wins.
    reply = ""
    for text in texts.values():
        extracted = partial_string(text)
        if extracted:
            reply = extracted
    return without_classification(reply[:12000])
