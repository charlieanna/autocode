"""Provider-attributed non-JSON final-message rejection text and recognition.

Shared by provider facades (OpenCode, Kilo, Claude Code, Antigravity CLI, Gemini CLI)
and the report-repair / format-correction / stage-recovery modules so each provider
names its own tool while sharing one recovery predicate. Imports nothing from AutoCode.
"""

from __future__ import annotations

FORMAT_REJECTION_CLAUSES = (
    " final message is not a JSON report",
    " final message is not a JSON report; inspect the saved raw events",
)


def format_rejection(label: str = "OpenCode") -> str:
    """Provider-attributed non-JSON final-message rejection text."""
    name = str(label or "").strip() or "OpenCode"
    return f"{name}{FORMAT_REJECTION_CLAUSES[1]}"


def is_format_rejection(error, *, exact: bool = False, with_detail: bool = False) -> bool:
    """Whether ``error`` is a provider's non-JSON final-message rejection."""
    if not isinstance(error, str):
        return False
    clause = FORMAT_REJECTION_CLAUSES[1] if (exact or with_detail) else FORMAT_REJECTION_CLAUSES[0]
    head, sep, tail = error.partition(clause)
    if not sep or not head.strip() or "\n" in head:
        return False
    if exact:
        return tail == ""
    if with_detail:
        return tail == "" or tail.startswith(": ")
    return True
