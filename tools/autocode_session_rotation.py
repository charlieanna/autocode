"""The one reported-input bound behind role-session rotation (#1939) and report-repair fresh starts (#4094).

A resumed provider request carries the whole conversation, so a session's reported input grows with
every attempt that resumes it: the original handoff and report, then each repair prompt, rejected
report and refusal. ``rotation_after_input_tokens`` is the run's bound on that growth.
``autocode.rotate_if_needed`` drops a role's saved session once its latest stage record reports that
much input, and a tools-off report launch (``autocode_format_correction``) starts fresh instead of
resuming a session that has reached the same bound. Both read this one threshold and one measurement
of a record's reported input, so a repeated report repair cannot overflow a context an ordinary
dispatch would already have rotated.

The measurement is the provider's own cumulative reported input (``metrics.provider_tokens.input_tokens``):
not a context-window measurement, and not a guess from the new prompt's bytes, which stay bounded
while the resumed conversation grows. A repair resumes one pinned thread, so its bound reads the
largest input reported on that thread — a fresh repair's own small request on another thread does not
shrink the conversation the next resume would carry.

That bound is the person's (``--rotate-after-input-tokens``, default 1,000,000) and knows nothing of
the session's own window, so a role that resumes one session round after round (Requirements in a
long conversation, whose every prompt carries the whole handoff again) grew past the point where the
provider summarizes it: on a live run Claude Code compacted the Requirements session at 384,080
tokens in round 13, the compacted answer was rightly refused, and the run asked the person to
abandon the stage or pick a larger model (#4279). So a session is also full when its next resume
would reach the limit the provider itself reported for it (``metrics.context_window``, from
autocode_event_metrics): the largest single request of the latest call on that thread, plus the
largest growth one resume of it has shown (or, after one call, that call's own size), at or past
``limit_tokens``. Both bounds read the same records, so a rotation, a report repair and a recovery
agree on when a session is full. Pure functions over the run state; imports nothing from the runner
or the controller.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_names as names
except ImportError:
    import autocode_names as names


def _reported_input(row) -> int | None:
    metrics = row.get("metrics") if isinstance(row, dict) else None
    tokens = metrics.get("provider_tokens") if isinstance(metrics, dict) else None
    value = tokens.get("input_tokens") if isinstance(tokens, dict) else None
    return value if type(value) is int and value > 0 else None


def _route(row) -> str:
    return row.get("route_role", row.get("role", names.stage_route(row.get("stage"))))


def _threads(row) -> set[str]:
    """The session ids a stage record's own evidence names: the thread it saved, the one it was asked
    to resume, and the sessions its provider events reported."""
    sessions = {row[key] for key in ("thread_id", "expected_session") if isinstance(row.get(key), str) and row[key]}
    metrics = row.get("metrics")
    reported = metrics.get("provider_sessions") if isinstance(metrics, dict) else None
    if isinstance(reported, list):
        sessions.update(value for value in reported if isinstance(value, str) and value)
    return sessions


def reported_input(state: RunState, role) -> int | None:
    """The role's latest stage record's cumulative reported input, or None when it reports none."""
    latest = next(
        (row for row in reversed(state.get("stages", [])) if isinstance(row, dict) and _route(row) == role),
        None,
    )
    return _reported_input(latest)


def session_input(state: RunState, thread: str) -> int | None:
    """The largest input reported on ``thread``: the conversation a resume of it would carry."""
    sizes = [
        size
        for row in state.get("stages", [])
        if isinstance(row, dict) and thread in _threads(row)
        if (size := _reported_input(row)) is not None
    ]
    return max(sizes, default=None)


def _window(row) -> dict:
    metrics = row.get("metrics") if isinstance(row, dict) else None
    window = metrics.get("context_window") if isinstance(metrics, dict) else None
    return window if isinstance(window, dict) else {}


def _positive(value) -> int | None:
    return value if type(value) is int and value > 0 else None


def context_projection(state: RunState, thread: str, role=None) -> dict | None:
    """How large the next resume of ``thread`` is expected to be, against the limit its provider reported.

    ``None`` when no call on the thread measured its requests or no limit was ever reported. The limit
    is the latest one reported on the thread, else the latest one the role's records reported (one
    model's window does not change between its calls)."""
    rows = [row for row in state.get("stages", []) if isinstance(row, dict) and thread in _threads(row)]
    peaks = [peak for row in rows if (peak := _positive(_window(row).get("peak_request_tokens"))) is not None]
    reported = [row for row in rows if _positive(_window(row).get("limit_tokens"))]
    if not reported and role is not None:
        reported = [
            row
            for row in state.get("stages", [])
            if isinstance(row, dict) and _route(row) == role and _positive(_window(row).get("limit_tokens"))
        ]
    if not peaks or not reported:
        return None
    window = _window(reported[-1])
    growth = max((after - before for before, after in zip(peaks, peaks[1:], strict=False)), default=0)
    growth = growth if growth > 0 else peaks[-1]
    return {
        "peak_request_tokens": peaks[-1],
        "growth_tokens": growth,
        "projected_tokens": peaks[-1] + growth,
        "limit_tokens": window["limit_tokens"],
        "limit_basis": window.get("basis"),
    }


def context_full(state: RunState, thread: str, role=None) -> dict | None:
    """The projection when the next resume of ``thread`` would reach its reported limit, else None."""
    projection = context_projection(state, thread, role)
    if projection is None or projection["projected_tokens"] < projection["limit_tokens"]:
        return None
    return projection


INPUT_REASON = "Previous stage cumulative reported input exceeded rotation threshold; not a context-window measurement"
CONTEXT_REASON = "The saved session's next resume would reach the context limit its provider reported"


def why(state: RunState, role) -> dict | None:
    """Why the role's saved session is retired before its next launch, with the numbers, or None."""
    thread = (state.get("sessions") or {}).get(role)
    full = context_full(state, thread, role) if isinstance(thread, str) and thread else None
    if full is not None:
        return {"reason": CONTEXT_REASON, **full}
    if _reached(state, reported_input(state, role)):
        return {"reason": INPUT_REASON}
    return None


def _reached(state: RunState, tokens: int | None) -> bool:
    limit = (state.get("settings") or {}).get("rotation_after_input_tokens")
    return bool(limit and tokens and tokens >= limit)


def reached(state: RunState, role) -> bool:
    """Whether the role's latest reported input has reached the rotation threshold (#1939), or its saved
    session's next resume would reach the context limit its provider reported (#4279)."""
    return why(state, role) is not None


def session_reached(state: RunState, thread: str) -> bool:
    """Whether resuming ``thread`` would carry reported input at or past the same threshold (#4094), or
    reach the context limit its provider reported (#4279)."""
    return _reached(state, session_input(state, thread)) or context_full(state, thread) is not None
