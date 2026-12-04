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
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_prompts as prompts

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


def for_stage(state: RunState, stage: str) -> str | None:
    """Outer-agent context is supplied to planning and execution stages; execution rules keep the approved plan first."""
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
