"""Non-authoritative investigation context handed in by an outer coding agent.

When a person analyzes a bug or explores a repository in an outer coding session
(Antigravity, Cursor, Claude Code, Codex) and then asks AutoCode to take over,
the outer agent passes the person's own request and confirmed decisions in the
brief (``state["task"]``) and its own investigation findings, reproduction outputs,
stack traces and root-cause hypotheses here (``settings["agent_context"]``).

Keeping the two separate preserves human source provenance: ``brief_obligations``,
``source_log`` and ``requirement_cues`` read only genuine human sources, while
Requirements, the Planner and the Plan Reviewer (and, under the approved plan's rule, the
Builder, Tester and Completion Reviewer) still receive the outer session's findings as
advisory context (``outer_agent_context``) so they do not rediscover
everything from scratch or pause on an unreproduced bug whose reproduction was
already established in chat.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, TextIO

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_findings as findings
    from . import autocode_prompts as prompts
    from . import autocode_run_status as run_status
    from . import autocode_source_scope as source_scope
    from . import autocode_stop_kinds as stop_kinds
    from . import autocode_util as util
except ImportError:
    import autocode_findings as findings
    import autocode_prompts as prompts
    import autocode_run_status as run_status
    import autocode_source_scope as source_scope
    import autocode_stop_kinds as stop_kinds
    import autocode_util as util

SETTING: Final = "agent_context"
MAX_CHARS: Final = 32_000
RULE: Final = "\n" + prompts.get("fragments/agent-context/advisory.md")
EXECUTION_RULE: Final = "\n" + prompts.get("fragments/agent-context/execution.md")
PLANNING_STAGES: Final = frozenset(
    {
        "requirements_gather",
        "requirements",
        "draft_plan",
        "revise_plan",
        "review_plan",
        "finalize_plan",
        "plan",
        "plan_revise",
        "plan_review",
        "plan_finalize",
    }
)
EXECUTION_STAGES: Final = frozenset({"builder", "plan_task", "tester", "review_checkpoint", "review_completion"})


def normalize(text: str | None, *, flag: str = "--agent-context") -> str | None:
    """Validate optional UTF-8 outer-agent context without altering its literal bytes."""
    if text is None:
        return None
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{flag} must contain non-whitespace UTF-8 text")
    text.encode("utf-8")
    if len(text) > MAX_CHARS:
        raise ValueError(f"{flag} exceeds {MAX_CHARS} characters; summarize the relevant findings and reproduction")
    return text


def load(
    *,
    text: str | None,
    path: Path | None,
    stdin: TextIO | None = None,
    text_flag: str = "--agent-context",
    file_flag: str = "--agent-context-file",
) -> str | None:
    """Load outer-agent context from literal text, ``-`` (stdin), or a UTF-8 file."""
    if text is not None and path is not None:
        raise ValueError(f"{text_flag} and {file_flag} cannot be combined")
    if path is not None:
        return normalize(path.read_bytes().decode("utf-8"), flag=file_flag)
    if text == "-" and stdin is not None:
        stream = getattr(stdin, "buffer", stdin)
        raw = stream.read()
        decoded = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        return normalize(decoded, flag=text_flag)
    return normalize(text, flag=text_flag)


def add_arguments(parser) -> None:
    """Register --agent-context and --agent-context-file on the main CLI parser."""
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--agent-context",
        help="Non-authoritative investigation context from an outer coding agent; - reads UTF-8 text from stdin",
    )
    group.add_argument(
        "--agent-context-file", type=Path, help="Read outer-agent investigation context from this UTF-8 file"
    )


def validate_arguments(args, parser, *, resume_only: bool, new_run_inputs: tuple[str, ...], stdin: TextIO) -> None:
    """Validate and load --agent-context / --agent-context-file on the main CLI parser."""
    if args.agent_context is None and args.agent_context_file is None:
        return
    if args.brief == "-" and args.agent_context == "-":
        parser.error("--brief - and --agent-context - cannot both read standard input")
    starts_new = (
        args.task is not None
        or args.brief is not None
        or args.brief_file is not None
        or any(getattr(args, name, None) for name in new_run_inputs)
    )
    if resume_only or (args.run_dir and args.follow_up is None) or (not starts_new and args.follow_up is None):
        parser.error(
            "--agent-context and --agent-context-file apply only when starting a new run or sending --follow-up"
        )
    try:
        args.agent_context = load(text=args.agent_context, path=args.agent_context_file, stdin=stdin)
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(f"Cannot read agent context: {error}")


def configure_new_run(settings: dict, args) -> None:
    """Save a new run's outer-agent context when supplied."""
    value = getattr(args, "agent_context", None)
    if value is not None:
        settings[SETTING] = normalize(value)


def current(state: RunState) -> str | None:
    """The current turn's advisory outer-agent context, or None."""
    value = (state.get("settings") or {}).get(SETTING)
    return value if isinstance(value, str) and value.strip() else None


ASSISTANCE = "PAUSED_AGENT_ASSISTANCE"
ASSISTED_STAGES = ("builder", "tester", "review_checkpoint")


def offer_assistance(state: RunState, milestone_key: str, workspace) -> bool:
    """Offer process help before an already scheduled retry, never grant another one."""
    stage = state.get("next_stage")
    task = state.get("current_task") or {}
    if (
        not state["settings"].get("agent_integration")
        or state.get("parent_run")
        or state.get("status") != "RUNNING"
        or stage not in ASSISTED_STAGES
        or not task.get("id")
        or any(
            item.get("stage", "builder") == stage and item["milestone_key"] == milestone_key
            for item in state.get("agent_assistance", [])
        )
    ):
        return False
    if stage == "builder":
        decision: dict = next(
            (
                row
                for row in reversed(state.get("builder_retry_decisions", []))
                if row.get("milestone_key") == milestone_key
            ),
            {},
        )
        previous = any(
            row.get("stage") == "builder" and row.get("task_id") == task["id"] for row in state.get("stages", [])
        )
        problems = [
            row["finding"]
            for row in findings.blocking_entries(state)
            if row.get("assigned_task") == task["id"]
            or row.get("id") in task.get("findings", [])
            or (previous and not row.get("assigned_task"))
        ]
        if decision.get("action") not in ("retry", "escalate") and not problems:
            return False
        reason = "\n".join(problems) or decision["reason"]
    else:
        history = state.get("resolve_repair_history") or []
        if not history:
            return False
        retry = history[-1]
        if (
            retry.get("kind") != "missing_execution"
            or not retry.get("runner_owned")
            or retry.get("stage") != stage
            or retry.get("task_id") != task["id"]
            or retry.get("contract_hash") != (state.get("goal_contract") or {}).get("hash")
            or retry.get("error") != state.get("next_action")
        ):
            return False
        reason = retry["error"]
    revision = source_scope.snapshot(workspace, state)["revision"]
    if stage != "builder" and revision != retry["source_revision"]:
        return False
    state.setdefault("agent_assistance", []).append(
        {
            "milestone_key": milestone_key,
            "stage_count": len(state["stages"]),
            "plan_hash": (state.get("goal_contract") or {}).get("hash"),
            "task_id": task["id"],
            "source_revision": revision,
            "at": util.now(),
            "phase": state["phase"],
            "reason": reason,
            "stage": stage,
        }
    )
    role = "Builder" if stage == "builder" else "Tester"
    run_status.pause(state, ASSISTANCE, f"The outer agent can help before the next {role} attempt.")
    return True


# Two calls in a row on one connection (engine and provider) that ended before the provider's first
# event: no retry, report repair or Investigator call on it can settle that. Owner decision 2026-12-31,
# replacing #3798's end without asking for this case: before a third call the run asks the calling
# agent, which relays to the person when only they can fix it (network, VPN, sign-in); with no agent
# attached it asks the person. A live run made seven silent calls in fifty minutes, then ended.
CONNECTION: Final = "connection"
SILENT_CALLS: Final = 2


def ask_for_connection(state: RunState, record) -> str | None:
    """Pause with a help request when ``record``'s connection did not answer its last calls; its reason, else None.

    Only calls after the previous request count, so the answer lets the next call launch and only two
    new silent calls ask again. A person's stop or the cost cap ending a call is not the provider's
    silence (autocode_stop_kinds). A parallel Builder's own run has no one to ask; its parent does."""
    connection = (record.get("engine"), record.get("provider"))
    stages = state.get("stages") or []
    asked = [
        row
        for row in state.get("agent_assistance") or []
        if row.get("kind") == CONNECTION and row.get("connection") == list(connection)
    ]
    since = asked[-1]["stage_count"] if asked else 0
    calls = [
        row
        for row in stages[since:]
        if isinstance(row, dict)
        and row.get("finished_at")
        and (row.get("engine"), row.get("provider")) == connection
        and not stop_kinds.unfailed(row.get("timeout_kind"))
    ][-SILENT_CALLS:]
    if (
        not connection[0]
        or state.get("parent_run")
        or len(calls) < SILENT_CALLS
        or any(row.get("stall_phase") != "before_first_event" for row in calls)
    ):
        return None
    reason = (
        f"AutoCode cannot reach the model provider {connection[1] or connection[0]}: its last {SILENT_CALLS} "
        "calls got no response. Check the network, VPN or sign-in it needs, then answer to try again."
    )
    request = {
        "kind": CONNECTION,
        "milestone_key": None,
        "stage": state.get("next_stage"),
        "connection": list(connection),
        "stage_count": len(stages),
        "at": util.now(),
        "phase": state.get("phase"),
        "reason": reason,
    }
    if not (state.get("settings") or {}).get("agent_integration"):
        request["question"] = reason
    state.setdefault("agent_assistance", []).append(request)
    run_status.pause(state, ASSISTANCE, reason)
    return reason


def assistance_need(state: RunState) -> dict:
    request = state["agent_assistance"][-1]
    if request.get("kind") == CONNECTION:
        human = bool(request.get("question"))
        return {
            "kind": "answer",
            "request_kind": CONNECTION,
            "stage": request["stage"],
            "audience": "human" if human else "outer_agent",
            "resolver_token": util.digest([state.get("workspace"), request]),
            "questions": [
                {
                    "id": "clarification" if human else "assist",
                    "question": request.get("question")
                    or (
                        request["reason"] + " Reply 'retry' once it should work, or 'ask-human: QUESTION' "
                        "when only the person can fix it."
                    ),
                }
            ],
            "reason": request["reason"],
        }
    task = state["current_task"] or {}
    question = request.get("question")
    stage = request.get("stage", "builder")
    if stage != "builder":
        question = (
            "Give the Tester procedural advice for rerunning the rejected check independently. "
            "Do not supply results, evidence, or a verdict. Do not ask the person about execution."
        )
    return {
        "kind": "answer",
        "request_kind": "assistance",
        "stage": stage,
        "audience": "human" if request.get("question") else "outer_agent",
        "resolver_token": util.digest([state["workspace"], state["goal_contract"], task, request]),
        "questions": [
            {
                "id": "clarification" if request.get("question") else "assist",
                "question": question
                or (
                    "Inspect this failed attempt. Give the Builder a bounded correction within the approved plan, "
                    "or reply 'ask-human: QUESTION' only for a decision about requirements or scope."
                ),
            }
        ],
        "reason": request["reason"],
        "objective": task.get("objective"),
        "affected_paths": task.get("affected_paths"),
        "criteria": task.get("acceptance_criteria"),
        "source_revision": request["source_revision"],
    }


def answer_assistance(state: RunState, answers, token, revision):
    """An agent contributes advice only. A person changing scope goes back through planning."""
    need = assistance_need(state)
    request = state["agent_assistance"][-1]
    key, _, text = answers[0].partition("=") if answers else ("", "", "")
    if token == "-":
        # The command shown to a person reads the token back from the run it names, as
        # autocode_resolver_human.cli_token does for its requests; it grants nothing the run does not hold.
        token = need["resolver_token"]
    if request.get("kind") == CONNECTION:
        # Nothing in the source binds a connection, so a person's edits while it waits do not refuse the answer.
        if (
            not answers
            or len(answers) != 1
            or state.get("status") != ASSISTANCE
            or request.get("answered_at")
            or key != need["questions"][0]["id"]
            or token != need["resolver_token"]
        ):
            raise ValueError("Stale or mismatched assistance request. Inspect the current status.")
        text = text.strip()
        normalize(text, flag="Assistance")
        if need["audience"] == "outer_agent" and text.startswith("ask-human:"):
            question = text.removeprefix("ask-human:").strip()
            normalize(question, flag="Clarification")
            request.update(question=question, asked_at=util.now())
            run_status.pause(state, ASSISTANCE, request["reason"])
        else:
            request.update(answer=text, answered_at=util.now())
            run_status.running(state, request["phase"])
        return None
    if (
        not answers
        or len(answers) != 1
        or state.get("status") != ASSISTANCE
        or request.get("answered_at")
        or key != need["questions"][0]["id"]
        or token != need["resolver_token"]
        or revision != request["source_revision"]
        or state["next_stage"] != need["stage"]
        or request["task_id"] != (state["current_task"] or {}).get("id")
    ):
        raise ValueError("Stale or mismatched assistance request. Inspect the current task and source.")
    text = text.strip()
    normalize(text, flag="Assistance")
    if need["audience"] == "human":
        request.update(answer=text, answered_at=util.now())
        return f"Outer agent question: {request['question']}\nPerson's answer: {text}"
    if text.startswith("ask-human:"):
        if need["stage"] != "builder":
            raise ValueError("Tester execution requires procedural advice from the outer agent.")
        question = text.removeprefix("ask-human:").strip()
        normalize(question, flag="Clarification")
        request.update(question=question, asked_at=util.now())
        run_status.pause(state, ASSISTANCE, "The outer agent needs a requirements decision.")
    else:
        request.update(advice=text, answered_at=util.now())
        run_status.running(state, request["phase"])
    return None


def for_stage(state: RunState, stage: str) -> str | None:
    """Outer-agent context is supplied to planning and execution stages; execution rules keep the approved plan first."""
    advised = [row for row in state.get("agent_assistance") or [] if row.get("kind") != CONNECTION]
    if stage in ASSISTED_STAGES and advised:
        # A help request for a silent provider launched nothing, so the advice before it still applies.
        request = advised[-1]
        task = state.get("current_task") or {}
        if (
            request.get("advice")
            and request.get("stage", "builder") == stage
            and request["plan_hash"] == (state.get("goal_contract") or {}).get("hash")
            and len(state["stages"]) == request["stage_count"]
            and request["task_id"] == task.get("id")
        ):
            return "\n".join(filter(None, (current(state), request["advice"])))
    return current(state) if stage in PLANNING_STAGES or stage in EXECUTION_STAGES else None


def advance_turn(state: RunState, previous: dict, new_context: str | None) -> None:
    """Archive the finished turn's outer-agent context and install (or clear) the new turn's."""
    existing = current(state)
    if existing is not None:
        previous["agent_context"] = existing
    settings = state.setdefault("settings", {})
    normalized = normalize(new_context)
    if normalized is not None:
        settings[SETTING] = normalized
    else:
        settings.pop(SETTING, None)


def inventory_query(task: str, state: RunState) -> str:
    """Include current outer-agent context when ranking relevant workspace files for planning."""
    outer = current(state)
    return f"{task}\n{outer}" if outer else task
