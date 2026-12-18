"""Read-only scope and direct completion for source-only discussions (#4240).

A ``discuss`` run either asks for a file deliverable (for example writing
``docs/decisions/metadata-cache.json`` or ``docs/notes/caches.json``) or asks a
source-only question with no files to change. File-writing discussions keep the
full planning, exact-plan approval, Builder, and Tester pipeline. Source-only
discussions:

- must declare an empty change set (``affected_paths: []`` on every milestone
  and ``initial_task``, and never an ``implement`` task) so inspected source
  and evidence files are never marked editable;
- verify literal evidence paths before presenting any plan; and
- finish directly with ``state["answer"]`` once sufficient verified evidence
  exists, without pausing at ``AWAITING_GOAL_APPROVAL`` for file-change
  authorization.

Pure over state and report dicts; imports only lower-level modules.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_code_citations as code_citations
    from . import autocode_conversation as conversation
    from . import autocode_discussion_answer as discussion_answer
    from . import autocode_requirements_review as requirements_review
    from . import autocode_run_status as run_status
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_code_citations as code_citations
    import autocode_conversation as conversation
    import autocode_discussion_answer as discussion_answer
    import autocode_requirements_review as requirements_review
    import autocode_run_status as run_status
    import autocode_source_scope as source_scope

PLANNER_RULE = (
    "\nREAD-ONLY DISCUSSION SCOPE\n"
    "This is a source-only discussion that changes no repository files.\n"
    "- Keep every milestone's affected_paths and initial_task.affected_paths strictly empty ([]).\n"
    "- Never mark source or evidence files as editable.\n"
    "- Set initial_task.kind to 'validate' (not 'implement') when no blocking question remains.\n"
    "- Cite exact literal repository-relative evidence file paths in code_refs (no globs or wildcards).\n"
)

_CLAUSE_NEGATION = re.compile(
    r"\b(?:do\s+not|don't|dont|never|without|avoid|refuse\s+to|must\s+not|should\s+not|cannot|can't)\b",
    re.IGNORECASE,
)
_CONTRAST_RESET = re.compile(r"\b(?:but|instead|however|yet|just|only)\b", re.IGNORECASE)
_OR_TAIL = re.compile(r"\b(?:or|nor)\s*$", re.IGNORECASE)
_OR_LIST_FOLLOWS = re.compile(r",\s*(?:or|nor)\b", re.IGNORECASE)
_AND_BREAK = re.compile(r"\band\b", re.IGNORECASE)
_POLITE_REQUEST = re.compile(r"\b(?:can|could|would|will|please)\s+you\b", re.IGNORECASE)
_HYPOTHETICAL_PREFIX = re.compile(
    r"\b(?:should\s+we|would\s+we|could\s+we|if\s+we|whether\s+(?:we|to)|"
    r"(?:explain|describe)\s+(?:how|why)|why\s+(?:does|do|did)|how\s+(?:does|do|did|to)|"
    r"does\s+[A-Za-z0-9_./-]+)\b",
    re.IGNORECASE,
)
_FILE_TARGET = (
    r"[`'\"]?(?P<path>"
    r"[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]*"
    r"|[A-Za-z0-9_.-]+\.[A-Za-z][A-Za-z0-9_-]*"
    r")[`'\"]?"
)
_WRITE_VERBS = (
    r"\b(?:"
    r"write|create|save|update|edit|modify|generate|record|store|emit|dump|output|persist|produce|add"
    r")\b"
)
# Match the destination, not a vocabulary of possible descriptions of the artifact.
# A source reference in "write a response about src/foo.py" is not a destination.
_WRITE_FILE_RE = re.compile(
    _WRITE_VERBS
    + r"(?:(?:\s+(?!"
    + _CLAUSE_NEGATION.pattern
    + r")[^,\s]+)*?\s+(?:to|in|into|at|under|as|is))??"
    + r"(?:\s+(?:the|a|an|only|file|report)){0,3}\s+"
    + _FILE_TARGET,
    re.IGNORECASE,
)
_NO_FILE_EDITS = re.compile(
    rf"(?:{_CLAUSE_NEGATION.pattern}\s+(?:change|edit|modify|create|write)\s+(?:any\s+)?files?"
    r"|\bno\s+file\s+(?:changes|edits))(?=\s*(?:[.!?;,]|$))",
    re.IGNORECASE,
)
_CLAUSE_SPLIT = re.compile(
    r"[;:\n]+|(?<=[.!?])\s+|,\s+(?=(?:and|then|but|however|while|so|instead|just)\b)",
    re.IGNORECASE,
)


def _is_negated(prefix: str, suffix: str = "") -> bool:
    neg = None
    neg_word = ""
    for match in _CLAUSE_NEGATION.finditer(prefix):
        neg = match.end()
        neg_word = match.group(0).lower()
    if neg is None:
        return False
    tail = prefix[neg:]
    if _CONTRAST_RESET.search(tail):
        return False
    if _OR_TAIL.search(tail):
        return True
    if neg_word != "without" and tail.rstrip().endswith(",") and _OR_LIST_FOLLOWS.search(suffix):
        return True
    if "," in tail or _AND_BREAK.search(tail):
        return False
    return len(tail.split()) <= 6


def _is_non_directive_question(clause: str, prefix: str) -> bool:
    if re.search(r"\b(?:the|an?)\s+$", prefix, re.IGNORECASE):  # "the update in ...", not an imperative
        return True
    if clause.rstrip().endswith("?") and not _POLITE_REQUEST.search(clause):
        return True
    hyp = None
    for match in _HYPOTHETICAL_PREFIX.finditer(prefix):
        hyp = match.end()
    if hyp is None:
        return False
    tail = prefix[hyp:]
    return "," not in tail and not _AND_BREAK.search(tail) and len(tail.split()) <= 6


def requested_files(texts: list[str] | tuple[str, ...]) -> set[str]:
    """Literal file destinations. A later instruction to leave files alone clears earlier requests."""
    outputs: set[str] = set()
    for raw in texts:
        text = str(raw or "").strip()
        if _NO_FILE_EDITS.search(text):
            outputs.clear()
            continue
        for clause in _CLAUSE_SPLIT.split(text):
            for match in _WRITE_FILE_RE.finditer(clause):
                prefix = clause[: match.start()]
                if _is_negated(prefix, clause[match.end() :]) or _is_non_directive_question(clause, prefix):
                    continue
                outputs.add(match["path"].removeprefix("./").rstrip("."))
    return outputs


def requests_workspace_write(texts: list[str] | tuple[str, ...]) -> bool:
    return bool(requested_files(texts))


_NON_USER_ANSWER_KINDS = frozenset({"delegated", "permission", "checkpoint_answer"})


def user_texts(state: RunState) -> list[str]:
    """Current-turn user-authored texts: the task or latest follow-up plus this turn's feedback and answers."""
    turns = state.get("turns") or []
    turn = turns[-1] if turns and isinstance(turns[-1], dict) else None
    feedback = [row for row in (state.get("brief_feedback") or []) if isinstance(row, dict)]
    answers = [
        row
        for row in (state.get("answers") or {}).values()
        if isinstance(row, dict) and row.get("kind") not in _NON_USER_ANSWER_KINDS
    ]
    if turn and isinstance(turn.get("say"), str) and turn["say"].strip():
        texts = [turn["say"].strip()]
        event_id = turn.get("event_id")
        if event_id:
            fb_start = next((i for i, row in enumerate(feedback) if row.get("id") == event_id), None)
            feedback = feedback[fb_start:] if fb_start is not None else []
            events = state.get("user_events") or []
            ev_start = next(
                (i for i, row in enumerate(events) if isinstance(row, dict) and row.get("id") == event_id),
                None,
            )
            if ev_start is not None:
                turn_events = events[ev_start:]
                answers = [row for row in answers if row in turn_events]
            else:
                answers = []
        else:
            feedback = []
            answers = []
    else:
        texts = []
        task = state.get("task")
        if isinstance(task, str) and task.strip():
            human = conversation.task_user_texts(task)
            if human is not None:
                texts.extend(text.strip() for text in human if isinstance(text, str) and text.strip())
            else:
                texts.append(task.strip())
    for event in feedback:
        text = event.get("text")
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())
    for answer in answers:
        text = answer.get("text")
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())
    return list(dict.fromkeys(texts))


def discussion_requests_write(report: dict[str, Any] | None, *, user_texts: list[str] | tuple[str, ...] = ()) -> bool:
    """An explicit file instruction from the person takes precedence over suggested edits in a report."""
    texts = []
    if isinstance(report, dict):
        for key in ("required_behaviors", "acceptance_tests"):
            for item in report.get(key) or []:
                if isinstance(item, str) and item.strip():
                    texts.append(item.strip())
    return requests_workspace_write([*texts, *user_texts])


def output_refusal(state: RunState, current: dict | None = None) -> str:
    """Check the person's named outputs against the verified tree, never a model's claim or a link target."""
    if (state.get("workflow") or {}).get("kind") != "discuss":
        return ""
    outputs = requested_files(user_texts(state))
    if not outputs:
        return ""
    if current is None:
        current = source_scope.snapshot(state["workspace"], state)
    files = current.get("files") or {}
    missing = []
    for name in sorted(outputs):
        candidates = (
            (value for path, value in files.items() if path.startswith(name))
            if name.endswith("/")
            else (files.get(name, ""),)
        )
        if not any(re.fullmatch(r"(?:executable:)?[0-9a-f]{64}", value) for value in candidates):
            missing.append(name)
    if not missing:
        return ""
    return (
        "Completion rejected: the verified source is missing requested discussion files: "
        + ", ".join(missing)
        + ". Return REWORK to produce and verify the requested output."
    )


def is_read_only_discussion(state: RunState) -> bool:
    """One shared predicate: True iff this run is a source-only ``discuss`` run with no file deliverable."""
    workflow = state.get("workflow") or {}
    if workflow.get("kind") != "discuss":
        return False
    handoff = requirements_review.current_turn_handoff(state).get("report") or {}
    return not discussion_requests_write(handoff if isinstance(handoff, dict) else None, user_texts=user_texts(state))


def instruction(state: RunState) -> str:
    """Planner prompt guidance for read-only discussions, empty for every other workflow."""
    return PLANNER_RULE if is_read_only_discussion(state) else ""


def empty_change_set_refusal(body: dict[str, Any], *, read_only: bool) -> str | None:
    """Return why a read-only discussion contract is not read-only, or None (#4240).

    Used identically by ``autocode_goal_lifecycle.validate_body`` and ``autocode_report_check``.
    """
    if not read_only or not isinstance(body, dict):
        return None
    editable: list[str] = []
    for milestone in body.get("milestones") or []:
        if isinstance(milestone, dict):
            editable.extend(str(p).strip() for p in (milestone.get("affected_paths") or []) if str(p).strip())
    first = body.get("initial_task")
    if isinstance(first, dict):
        editable.extend(str(p).strip() for p in (first.get("affected_paths") or []) if str(p).strip())
    if editable:
        unique = ", ".join(dict.fromkeys(editable))
        return (
            "Read-only discussions require an empty change set (affected_paths: []); "
            f"do not mark source or evidence files as editable: {unique}"
        )
    if isinstance(first, dict) and first.get("kind") == "implement":
        return (
            "Read-only discussions cannot assign an implement task; "
            "use initial_task.kind = 'validate' with affected_paths: []"
        )
    return None


def _load_report(record: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(record, dict):
        return {}
    output = record.get("output")
    if not output:
        return {}
    path = Path(str(output))
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _verified_literal_refs(workspace: str, refs: list[str], *, asked: set[str]) -> list[str]:
    if not workspace:
        return []
    verified: list[str] = []
    seen: set[str] = set()
    for raw in refs:
        ref = str(raw or "").strip()
        if not ref or ref in asked or ref.startswith(("http://", "https://")) or ref in seen:
            continue
        if code_citations.citation_problem(workspace, ref, "code_refs") is not None:
            continue
        seen.add(ref)
        verified.append(ref)
    return verified


def _answer_text(body: dict[str, Any], report: dict[str, Any], handoff: dict[str, Any]) -> str:
    parts: list[str] = []
    summary = str(report.get("summary") or "").strip()
    outcome = str(body.get("intended_outcome") or "").strip()
    reply = str(handoff.get("assistant_reply") or "").strip()
    if summary:
        parts.append(summary)
    elif reply:
        parts.append(reply)
    elif outcome:
        parts.append(outcome)
    findings = discussion_answer.lines(handoff) if isinstance(handoff, dict) else []
    if findings:
        parts.append("\n".join(findings))
    else:
        approach = [str(item).strip() for item in (body.get("technical_approach") or []) if str(item).strip()]
        behaviors = [str(item).strip() for item in (body.get("required_behaviors") or []) if str(item).strip()]
        bullets = approach or behaviors
        if bullets:
            parts.append("\n".join(f"- {item}" for item in bullets))
    return "\n\n".join(part for part in parts if part).strip()


def complete_evidenced_draft(
    state: RunState, body: dict[str, Any], record: dict[str, Any] | None = None, *, origin: str = ""
) -> bool:
    """Finish a fully evidenced read-only discussion without requesting change approval (#4240).

    Returns True only when:
    1. the run is a read-only ``discuss`` workflow (never build/bugfix/design/review or file-writing discuss);
    2. the contract declares an empty change set (``affected_paths: []``, no ``implement`` task) with zero
       ``open_blocking_questions``; and
    3. at least one literal repository evidence file citation is verified against the workspace alongside
       substantive answer content (or verified ``requirements_handoff`` findings).
    """
    if not is_read_only_discussion(state):
        return False
    if body.get("open_blocking_questions"):
        return False
    if source_scope.path_refusal(body) is not None or empty_change_set_refusal(body, read_only=True) is not None:
        return False
    if source_scope.declared_paths(body):
        return False

    workspace = str(state.get("workspace") or "")
    report = _load_report(record)
    handoff = requirements_review.current_turn_handoff(state).get("report") or {}
    if not isinstance(handoff, dict):
        handoff = {}
    asked = {"task", *(state.get("answers") or {})}
    asked.update(str(event.get("id")) for event in state.get("user_events") or [] if event.get("id"))

    raw_refs: list[str] = []
    for source_dict in (report, handoff):
        for key in ("code_refs", "source_refs"):
            for item in source_dict.get(key) or []:
                if isinstance(item, str) and item.strip():
                    raw_refs.append(item.strip())
    for row in ((state.get("planning") or {}).get("reports") or {}).values():
        if isinstance(row, dict) and isinstance(row.get("report"), dict):
            for item in row["report"].get("code_refs") or []:
                if isinstance(item, str) and item.strip():
                    raw_refs.append(item.strip())

    verified_refs = _verified_literal_refs(workspace, raw_refs, asked=asked)
    if not verified_refs:
        return False

    text = _answer_text(body, report, handoff)
    if not text:
        return False

    evidence: list[dict[str, str]] = []
    for row in discussion_answer.rows(handoff):
        claim = str(row.get("statement") or "").strip()
        if row.get("kind") == "evidence_gap" and not claim.lower().startswith("not settled"):
            claim = "Not settled: " + claim
        for ref in row.get("evidence") or []:
            cleaned = str(ref or "").strip()
            if cleaned in verified_refs or discussion_answer.ref_path(cleaned) in {
                discussion_answer.ref_path(v) for v in verified_refs
            }:
                evidence.append({"claim": claim, "source": cleaned, "example": "", "probe": ""})
    cited = {discussion_answer.ref_path(row["source"]) for row in evidence}
    evidence.extend(
        {"claim": "Verified source evidence", "source": ref, "example": "", "probe": ""}
        for ref in verified_refs
        if discussion_answer.ref_path(ref) not in cited
    )
    record_dict = record if isinstance(record, dict) else {}
    state["answer"] = {
        "answer": text,
        "evidence": evidence,
        "questions": [],
        "note_path": "",
        "output": record_dict.get("output"),
        "probes": [],
        "answered_by": str(record_dict.get("stage") or origin or "draft_plan"),
    }
    run_status.complete(state, completed_at=dt.datetime.now(dt.UTC).isoformat())
    return True
