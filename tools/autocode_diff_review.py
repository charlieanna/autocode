"""Whether a Builder attempt read its own diff after its last edit, and the one send-back when it did not.

Owner decision 2026-12-03 (#4474, #4477): the Builder reads its own diff and strips what the approved
criteria do not need before the Tester runs. The instruction alone did not make that happen, so the
runner observes it in the attempt's own events: a ``git diff`` command that completed after the
attempt's last file edit. An attempt that edited files and read no diff afterwards goes back to the
Builder once per task, its work kept, with a note asking for the pass; each attempt with a visible edit,
and the attempt after a send-back, is recorded under ``builder_diff_reviews``. Nothing is refused: a second attempt that still reads no diff goes on to the
Tester, recorded. The rule needs the edits to show in the events (a ``file_change`` item), and applies
to runs started with it on (``settings.builder_diff_review``). Imports only lower-level modules.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_prompts as prompts
    from .autocode_evidence_events import events
except ImportError:
    import autocode_prompts as prompts
    from autocode_evidence_events import events

KEY: Final = "builder_diff_reviews"
SETTING: Final = "builder_diff_review"
NOTE: Final = prompts.get("fragments/support/diff-review-note.md")
# ``git diff``, ``git --no-pager diff --stat``, ``git -C dir diff HEAD``; not ``git difftool`` or a pipe's later part.
DIFF_COMMAND: Final = re.compile(r"(?:^|[\s;&|(])git(?:\s+(?:-C\s+\S+|-{1,2}[\w-]+(?:=\S+)?))*\s+diff(?![\w-])")


def _completed(row: dict, kind: str) -> dict | None:
    item = row.get("item") or {}
    return item if row.get("type") == "item.completed" and item.get("type") == kind else None


def diff_read(rows: list[dict]) -> str | None:
    """The id of a ``git diff`` that completed after the attempt's last file edit (anywhere, with no edit)."""
    edits = [index for index, row in enumerate(rows) if _completed(row, "file_change")]
    for row in rows[edits[-1] + 1 if edits else 0 :]:
        item = _completed(row, "command_execution")
        if item and item.get("exit_code") == 0 and DIFF_COMMAND.search(str(item.get("command") or "")):
            return str(item.get("id") or "event")
    return None


def check(state: RunState, record: dict) -> bool:
    """Record this Builder attempt's diff read; True when it goes back to the Builder for the pass.

    Recorded: an attempt whose events show an edit, and the attempt after a send-back."""
    if not (state.get("settings") or {}).get(SETTING):
        return False
    rows = events(record.get("events") or "")
    edited = bool(record.get("changed_files")) and any(_completed(row, "file_change") for row in rows)
    task = (state.get("current_task") or {}).get("id")
    reviews = state.setdefault(KEY, [])
    tasks = [row for row in reviews if row.get("task_id") == task]
    if not edited and not (tasks and tasks[-1].get("sent_back")):
        return False
    read = diff_read(rows)
    send = read is None and edited and not any(row.get("sent_back") for row in tasks)
    reviews.append(
        {
            "task_id": task,
            "output": record.get("output"),
            "changed_files": list(record.get("changed_files") or []),
            "diff_event": read,
            "sent_back": send,
        }
    )
    if send:
        state["next_stage"] = "builder"
    return send


def builder_note(state: RunState) -> str:
    """The Builder's prompt note after a send-back for this task; "" otherwise."""
    rows = state.get(KEY) or []
    task = (state.get("current_task") or {}).get("id")
    return NOTE if rows and rows[-1].get("task_id") == task and rows[-1].get("sent_back") else ""
