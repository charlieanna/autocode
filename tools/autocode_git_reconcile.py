"""Identify linear Builder commits from runner-observed source captures.

No source or ref writes and no model claims: every edge from the launch base to HEAD
must occur inside a successfully recorded Builder attempt for this plan.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contracts
    from . import autocode_util as util
except ImportError:
    import autocode_contract_identity as contracts
    import autocode_util as util


def builder_captures(state: RunState, *, include_approved_history: bool = False):
    """Runner-recorded Builder source captures (before, after) for this plan, in attempt order."""
    captures = []
    root = Path(state["run_dir"]).resolve()
    allowed = {cast(dict, state["goal_contract"])["hash"]}
    if include_approved_history:
        allowed.update(
            row["hash"]
            for row in state.get("contract_history") or []
            if isinstance(row, dict) and isinstance(row.get("hash"), str) and contracts.historical_approval(state, row)
        )
    for record in state.get("stages", []):
        if (
            record.get("stage") != "builder"
            or record.get("exit_code") != 0
            or any(record.get(key) for key in ("report_only", "rejected", "abandoned", "timed_out"))
            or record.get("contract_hash") not in allowed
        ):
            continue
        try:
            pair = []
            for key in ("before_ref", "after_ref"):
                path = Path(record[key])
                if path.is_symlink() or not path.resolve().is_relative_to(root):
                    raise ValueError("Builder capture lies outside the run directory")
                snapshot = util.read(path)
                if snapshot["revision"] != util.digest({"head": snapshot["head"], "files": snapshot["files"]}):
                    raise ValueError("Builder capture identity is not its recorded source")
                pair.append(snapshot)
            before, after = pair
            if record.get("source_revision") == after["revision"]:
                captures.append((before, after))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return captures


def _unclean_status(status_output: bytes, local_only: set[str]) -> bool:
    """Whether ``git status --porcelain -z --untracked-files=all`` names anything other than
    an unstaged local-only prior review report."""
    if not status_output:
        return False
    if not local_only:
        return True
    entries = status_output.split(b"\0")
    index = 0
    while index < len(entries):
        item = entries[index]
        index += 1
        if not item:
            continue
        if len(item) < 4:
            return True
        code = item[:2]
        name = os.fsdecode(item[3:])
        if code[:1] in (b"R", b"C"):
            index += 1
            return True
        if name not in local_only or code not in (b"??", b" M"):
            return True
    return False


def builder_commits(state: RunState, workspace, current, git, *, local_only=()):
    """Return witnessed commits, refusing dirty trees, merges and external moves."""
    base, head = state.get("base_commit"), current["head"]
    if base == head:
        return []
    reason = "Moved HEAD lacks a clean, runner-witnessed Builder commit chain; preserve Git state for reconciliation"
    if not base or _unclean_status(
        git(workspace, "status", "--porcelain", "-z", "--untracked-files=all"), set(local_only)
    ):
        raise ValueError(reason)
    if (
        state.get("task_branch")
        and git(workspace, "symbolic-ref", "--short", "HEAD").decode().strip() != state["task_branch"]
    ):
        raise ValueError(reason)
    rows = [
        line.split()
        for line in git(workspace, "rev-list", "--reverse", "--parents", base + ".." + head).decode().splitlines()
    ]
    chain = [base]
    for row in rows:
        if row[1:] != [chain[-1]]:
            raise ValueError(reason)
        chain.append(row[0])
    if chain[-1] != head:
        raise ValueError(reason)
    witnessed: set[int] = set()
    for before, after in builder_captures(state):
        try:
            start, stop = chain.index(before["head"]), chain.index(after["head"])
        except ValueError:
            continue
        witnessed.update(range(start + 1, stop + 1))
    if witnessed != set(range(1, len(chain))):
        raise ValueError(reason)
    return chain[1:]
