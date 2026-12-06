"""A change set's completed peers whose checkouts a member's proof may load (#4561).

A consumer and its producer in two repositories are two runs of one change set (autocode_changeset_store).
Until the producer is released, the consumer builds against the producer's checkout (a Go ``replace``, an
npm ``file:`` dependency, an editable install). Its proof then loads that checkout's source, which lies outside
the copy the proof checks, and the source binding held it as an escape: a live consumer run with correct code
waited on a question about AutoCode's own machinery, and the set's joint check never ran.

The set already names that checkout. A peer is admitted when its run is complete and its checkout still holds
exactly the source its own independent checks passed on: the public view's ``verification.source_revision``
equals the checkout's current snapshot. Peers are read only through their public status views, by the same
``--status`` command autocode_taskrun runs, never their saved state; this module does not import taskrun, which
would close an import cycle through the proof. Any other outside path is still held (autocode_source_binding).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

try:
    from . import autocode_changeset_store as store
    from . import autocode_util as util
except ImportError:
    import autocode_changeset_store as store
    import autocode_util as util

COMPLETE = "TASK_COMPLETE"
AUTOCODE = (sys.executable, str(Path(__file__).resolve().parent / "autocode.py"))
STATUS_TIMEOUT_SECONDS = 60


def status_view(workspace, run_dir) -> dict | None:
    """A peer run's public status view, or None when it cannot be read."""
    command = [*AUTOCODE, "--status", "--workspace", str(workspace), "--run-dir", str(run_dir)]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=STATUS_TIMEOUT_SECONDS)
        view = json.loads(completed.stdout)["view"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None
    return view if isinstance(view, dict) else None


def _checked_revision(row: dict) -> str | None:
    """The source revision the peer's own checks passed on, when its run is complete."""
    view = status_view(row["workspace"], row["run_dir"])
    if view is None or view.get("status") != COMPLETE:
        return None
    revision = (view.get("verification") or {}).get("source_revision")
    return revision if isinstance(revision, str) and revision else None


def admitted_for_run(run_dir) -> list[dict]:
    """The completed peers of ``run_dir``'s change set whose checkouts are unchanged since their checks:
    target, workspace, run_dir and the checked source_revision. [] otherwise."""
    try:
        peers = store.linked_for(run_dir) if run_dir else []
    except (store.ChangesetError, OSError):
        return []
    result = []
    for row in peers:
        if not row.get("run_dir") or not row.get("workspace"):
            continue
        revision = _checked_revision(row)
        try:
            current = util.snapshot(row["workspace"])["revision"] if revision else None
        except (OSError, ValueError, RuntimeError):
            current = None
        if revision and current == revision:
            result.append(
                {
                    "target": row["target"],
                    "workspace": str(Path(row["workspace"]).resolve()),
                    "run_dir": str(Path(row["run_dir"]).resolve()),
                    "source_revision": revision,
                }
            )
    return result


def intact(run_dir, linked) -> bool:
    """Whether ``run_dir``'s change set still admits every recorded producer at its verified revision."""
    if not isinstance(run_dir, str) or not run_dir or not isinstance(linked, list) or not linked:
        return False
    current = admitted_for_run(run_dir)
    return all(isinstance(row, dict) and row in current for row in linked)
