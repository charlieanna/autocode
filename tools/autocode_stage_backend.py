"""Which backend tool ran a stage, as a person knows it: one answer for the evidence, activity and chat (#4366).

A stage record's ``engine`` is the route family the runner launched through: ``codex``, or ``opencode`` for every
provider-adapter route, Claude Code, Kilo, Gemini CLI and Antigravity included. The tool that ran the stage is
its ``provider``. The evidence table and the activity log showed ``engine``, so a run on Claude Code reported
"opencode" for every stage, and an agent told the person their choice had been ignored.

``name`` reads the backend from the record, the first of its execution identity's provider, its own provider,
its launch route's provider, then its engine (a Codex or plain OpenCode route has no provider of its own).
``label`` is that name as the person chose it in setup. Imports nothing from AutoCode.
"""

from __future__ import annotations

LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "opencode": "OpenCode",
    "kilocode": "Kilo",
    "agy": "Antigravity CLI",
    "gemini": "Gemini CLI",
}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def name(record, *, default_provider: str | None = None) -> str | None:
    """The backend a stage record says ran it (``claude``, ``kilocode``...), or None when it names none.

    When a legacy or replayed ``opencode``-family record names no provider of its own, ``default_provider``
    (the run's saved ``settings.provider``) supplies the real tool instead of falling back to ``"opencode"`` (#4384).
    """
    record = _dict(record)
    engine = record.get("engine")
    for value in (
        _dict(record.get("execution_identity")).get("provider"),
        record.get("provider"),
        _dict(record.get("launch_route")).get("provider"),
        default_provider if engine == "opencode" else None,
        engine,
    ):
        if isinstance(value, str) and value:
            return value
    return None


def label(record, *, default_provider: str | None = None) -> str:
    """``name`` as a person knows it ("Claude Code"); a backend this table does not know keeps its own name."""
    found = name(record, default_provider=default_provider)
    return LABELS.get(found, found) if found else ""
