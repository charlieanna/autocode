"""A Resolver's offer to raise a check's timeout is settled by AutoCode, not asked of the person (#4438).

Dogfooding run, 2026-12-02: the candidate regression suite took about 2200 s on this repository against an
1800 s proof timeout, so 11 of 15 criteria stayed unverified. The Resolver then asked the person a permission
question with operational options (``settings.regression.test_timeout`` up to 5400 s). The timeout of a check
AutoCode runs is its own machinery (AGENTS.md, "What a person is asked"): the observation that the suite needs
longer is in hand, and the person's own caps still bound what may run.

``settle`` takes such a request when every option only sets suite, tool or stage timeouts
(``autocode_operational_change.PATHS``). It applies the concrete option with the largest bound that stays within
the run's total time limit the person set (``settings.limits.max_seconds``; none when it is 0 or unset), records
the change as the runner's (``budget_origins`` ``runner``) and returns the receipt for the run's evidence. When
every concrete option would pass that limit, or AutoCode already settled ``MAX_SETTLED`` such offers in the
run, nothing is applied and the question stands, as before.

Pure over the run's settings; imports only autocode_operational_change.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_operational_change as operational_change
except ImportError:
    import autocode_operational_change as operational_change

KIND = "operational_change_settled"
# Each settle is followed by the check again; a run that needs more than this many raises asks the person.
MAX_SETTLED = 2


def _cap(settings: dict):
    total = (settings.get("limits") or {}).get("max_seconds")
    return total if type(total) is int and total > 0 else None


def choose(state: RunState, request) -> dict | None:
    """The concrete option AutoCode takes, or None when the request is not a timeout offer it may settle."""
    try:
        rows = operational_change.options(request)
    except ValueError:
        return None
    if not rows:
        return None
    if (
        sum(1 for event in state.get("user_events") or [] if isinstance(event, dict) and event.get("kind") == KIND)
        >= MAX_SETTLED
    ):
        return None
    cap = _cap(state.get("settings") or {})
    fitting = [
        row
        for row in rows
        if row["changes"] and (cap is None or all(value <= cap for value in row["changes"].values()))
    ]
    return max(fitting, key=lambda row: max(row["changes"].values()), default=None)


def settle(state: RunState, request, at) -> dict | None:
    """Apply the chosen option to the run's settings and return its evidence event; None changes nothing."""
    row = choose(state, request)
    if row is None:
        return None
    settings = copy.deepcopy(state.get("settings") or {})
    receipt = {}
    for path, value in row["changes"].items():
        _, group, key = path.split(".")
        values = settings.setdefault(group, {})
        receipt[path] = {"before": copy.deepcopy(values.get(key)), "after": value}
        values[key] = value
        if group == "limits":
            settings.setdefault("budget_origins", {})[key] = "runner"
    state["settings"] = settings
    cap = _cap(settings)
    event = {
        "kind": KIND,
        "actor": "runner",
        "at": at,
        "option": row["option"],
        "changes": receipt,
        "request": copy.deepcopy(request),
        "reason": (
            "A check AutoCode runs needed a longer timeout; AutoCode took the largest offered bound"
            + (f" within the run's {cap}-second limit" if cap else "")
            + " instead of asking the person"
        ),
    }
    state.setdefault("user_events", []).append(event)
    return event
