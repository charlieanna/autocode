"""What a linked run's stages are told about the other runs of its change set (#4561).

A person links runs in several repositories into one change set (autocode_changeset_store) and approves
their plans together. Each run plans and builds alone, and nothing told its stages about the others: a live
consumer run asked the person which version of its producer would supply the new code, then whether to wait
until it existed, while the linked producer run was building exactly that. The stages now receive the set's
other runs (what each owns, its checkout, and whether it is complete and unchanged since its own checks,
autocode_linked_inputs), with the rule that settles those questions. An automatic coordinated set has its
own context (autocode_coordination_context). This grants no plan approval or other authority.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_changeset_store as store
    from . import autocode_linked_inputs as linked_inputs
except ImportError:
    import autocode_changeset_store as store
    import autocode_linked_inputs as linked_inputs

INSTRUCTION = (
    "This run delivers one repository's part of a change set: the linked runs listed in peers deliver the other "
    "parts of the same request, each in its own repository and checkout. Plan, build and check only this "
    "repository's part, against the contract the parts share. Do not ask the person which version or commit "
    "supplies a peer's part, whether to wait for it, or whether its checkout may be read: a peer's work is in its "
    "checkout, and the set's plans are approved together before any Builder runs. Until a peer's part is "
    "released, this repository may build against the peer's checkout (for example a Go replace directive, an npm "
    "file: dependency or an editable install) by the absolute path its peers entry gives, recording that the "
    "released version replaces it before merge; a path relative to this checkout does not resolve from the copies "
    "AutoCode checks. "
    "A peer marked complete passed its own checks on exactly the code now in its checkout, and the proof admits "
    "that checkout as source; an incomplete peer's checkout may still change. The set's joint check runs the "
    "repositories together. Ask the person only about a genuine disagreement in the shared contract."
)
SOURCE_PART = "the rest of the original request, in the repository where it was made"


def _membership(run_dir: str, workspace: str | None):
    """This run's change set and its row in it. ``changeset link`` binds a member's run directory only after
    the run has started, so a starting run is matched by the one reserved, unbound member in its checkout."""
    record = store.find(run_dir)
    if record is not None:
        return record, next((row for row in store.members(record) if row.get("run_dir") == run_dir), None)
    if not workspace:
        return None, None
    here = Path(workspace).resolve()
    starting = [
        (found, row)
        for found in store.records()
        for row in store.members(found)
        if row.get("role") == "member" and not row.get("run_dir") and Path(row["workspace"]).resolve() == here
    ]
    return starting[0] if len(starting) == 1 else (None, None)


def context(state: RunState) -> dict | None:
    """This run's repository and its change set's other runs, or None outside a manual change set."""
    if not state.get("run_dir"):
        return None
    run_dir = str(Path(state["run_dir"]).resolve())
    try:
        record, me = _membership(run_dir, state.get("project_workspace") or state.get("workspace"))
    except (store.ChangesetError, OSError, ValueError):
        return None
    if not record or me is None or record.get("automatic_anchor"):
        return None
    rows = [row for row in store.members(record) if row.get("role") in ("source", "member")]
    briefs = {row["target"]: row.get("brief") or "" for row in record.get("members") or []}
    complete = {row["run_dir"] for row in linked_inputs.admitted_for_run(run_dir)}
    peers = [
        {
            "target": row["target"],
            "role": row["role"],
            "owns": SOURCE_PART if row["role"] == "source" else briefs.get(row["target"], ""),
            "workspace": row["workspace"],
            "complete": bool(row.get("run_dir")) and row["run_dir"] in complete,
        }
        for row in rows
        if row["target"] != me["target"]
    ]
    return {"repository": me["target"], "peers": peers, "instruction": INSTRUCTION}
