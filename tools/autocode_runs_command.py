"""`autocode runs`: which of this project's runs need you, and the command that answers.

One read-only table over several task runs. Each row shows what that run's own
status view says about it: its status, what it needs, and the exact command the
run accepts next. Nothing here starts, resumes or changes a run, and a run whose
checkpoint cannot be read is shown with the reason rather than dropped.

Discovery has two scopes. By default the current project's
``<workspace>/.autocode/runs`` is listed, which covers a run before it is
registered and a crashed run whose pointer is stale. ``--all`` walks the per-user
registry instead, so every project the person has run appears.

A row projects, read-only, the controller-exit pause the run's own ``--status``
shows (#3287): a controller positively gone reads as that pause with its resume.
A deliberate ready handoff keeps RUNNING and reads as ``Ready to continue``.
Ownership the inventory cannot settle (unknown or busy) keeps the saved claim,
where ``--status`` may show a process-check pause: use ``--status`` on one run
for its full detail.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_attention as attention
    from . import autocode_attention_status as attention_status
    from . import autocode_build_worktree as build_worktree
    from . import autocode_changeset_store as changeset_store
    from . import autocode_chat_view as chat_view
    from . import autocode_controller_owner as controller_owner
    from . import autocode_launch_record as launch_record
    from . import autocode_registry as registry
    from . import autocode_replay_view as replay_view
    from . import autocode_resolver_human as resolver_human
    from . import autocode_run_finder as run_finder
    from . import autocode_run_view as run_view
    from . import autocode_status_label as status_label
    from . import autocode_util as util
    from . import autocode_worktree_choice as worktree_choice
except ImportError:
    import autocode_attention as attention
    import autocode_attention_status as attention_status
    import autocode_build_worktree as build_worktree
    import autocode_changeset_store as changeset_store
    import autocode_chat_view as chat_view
    import autocode_controller_owner as controller_owner
    import autocode_launch_record as launch_record
    import autocode_registry as registry
    import autocode_replay_view as replay_view
    import autocode_resolver_human as resolver_human
    import autocode_run_finder as run_finder
    import autocode_run_view as run_view
    import autocode_status_label as status_label
    import autocode_util as util
    import autocode_worktree_choice as worktree_choice

SCHEMA = 1
# Buckets in display order; what a run needs decides which one it is in.
NEEDS = "needs you"
WORKING = "working"
SETTLED = "settled"
UNREADABLE = "unreadable"
BUCKETS = (NEEDS, WORKING, SETTLED, UNREADABLE)
# A controller is doing work in these statuses; they need no person yet.
WORKING_STATUSES = ("RUNNING", "DISCOVERING", "WAITING_FOR_USER", "RESOLVER_PENDING")
NAME_WIDTH = 52
TITLE_LIMIT = registry.TITLE_LIMIT  # a row's title: the first line of its task
STAMP = "%Y-%m-%dT%H:%M:%S"


def _stamp(seconds: float) -> str:
    return time.strftime(STAMP, time.localtime(seconds))


def _age(stamped: str | None, now: float) -> str:
    """How long since the checkpoint was written, as the person reads it."""
    if not stamped:
        return ""
    try:
        written = time.mktime(time.strptime(stamped, STAMP))
    except ValueError:
        return ""
    seconds = max(0.0, now - written)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return f"{int(seconds)}s"


def _bucket(need: str | None, status: str | None, *, new_run_required: bool = False) -> str:
    if new_run_required:
        # Permanently uncontinuable (for example, a checkpoint saved at a retired stage): never active.
        return SETTLED
    if need and need != "continue":
        return NEEDS
    if need == "continue" and status not in WORKING_STATUSES:
        # A paused run whose next step is AutoCode's own, such as resuming after its process was stopped
        # (#4358): nothing takes that step until someone continues it, so it is not settled.
        return NEEDS
    return WORKING if status in WORKING_STATUSES else SETTLED


def unreadable(run_dir: Path, workspace: Path, reason: str) -> dict:
    return {
        "run_dir": str(run_dir),
        "name": run_dir.name,
        "workspace": str(workspace),
        "bucket": UNREADABLE,
        "availability": "unreadable",
        "reason": reason,
        "branch": None,
        "approved_plan": None,
    }


def _approved_plan(state: RunState) -> dict | None:
    """``{revision, approved_at}`` of the plan in force (the status view's ``approved_contract``), or None."""
    approved = run_view.approved_contract(state)
    if not approved:
        return None
    return {"revision": approved.get("revision"), "approved_at": approved.get("approved_at")}


def title(task) -> str | None:
    """The first line of what the run was asked to do, bounded: how a client names the chat."""
    return registry.title(task)


def row(workspace: Path, run_dir: Path, now: float, changesets: dict[str, str] | None = None) -> dict:
    """Project one run directory onto a display row, reading only its checkpoint. ``changesets`` maps a
    linked run directory to its change set (autocode_changeset_store.memberships)."""
    return _row(workspace, run_dir, now, changesets, checkpoint=None)


def _row(workspace: Path, run_dir: Path, now: float, changesets, *, checkpoint) -> dict:
    """Project a checkpoint just read by this request, or read it when discovery could not.

    Global discovery invokes this synchronously at each validated checkpoint read;
    there is no cache or delay until the other runs have been discovered. A row is
    one saved observation, not a cross-run atomic snapshot or action authority.
    """
    state_path = run_dir / "state.json"
    try:
        updated_at = _stamp(state_path.stat().st_mtime)
    except OSError:
        updated_at = None
    availability, payload = checkpoint if checkpoint is not None else registry.read_checkpoint(state_path, workspace)
    if availability != "available":
        starting = (
            launch_record.read(run_dir)
            if availability == "checkpoint_missing" and not os.path.lexists(state_path)
            else None
        )
        if (
            starting
            and starting.get("owner_alive") is True
            and starting.get("workspace") == str(workspace.resolve())
            and starting.get("run_dir") == str(run_dir.resolve())
        ):
            return {
                "run_dir": str(run_dir),
                "name": run_dir.name,
                "workspace": str(workspace),
                "bucket": WORKING,
                "availability": "starting",
                "status": "STARTING",
                "reason": starting["label"],
                "updated_at": starting.get("at"),
                "ready_to_continue": False,
                "next_command": None,
                "branch": None,
                "approved_plan": None,
            }
        reason = payload.get("message") or availability
        if not os.path.lexists(run_dir):
            # A registered run whose directory is gone: only its pointer is left, and the registry
            # drops it on request. Without the command here the row sat there for good (#2321).
            forget = [
                "autocode",
                "registry",
                "forget-deleted",
                "--workspace",
                str(workspace),
                "--run-dir",
                str(run_dir),
            ]
            reason = f"run directory no longer exists; drop its entry with: {shlex.join(forget)}"
        return {
            **unreadable(run_dir, workspace, reason),
            "availability": availability,
            "updated_at": updated_at,
        }
    state = payload["state"]
    if build_worktree.moved(state):
        # Planned here and moved to its own task worktree to build: its row is that worktree's run.
        return {"run_dir": str(run_dir), "moved": True}
    shown_status, action_state, handoff = state.get("status"), state, False
    if state.get("status") == "RUNNING":
        # One shared display rule over a read-only controller inspection (#3287): a positively lost
        # controller displays the controller-exit pause and its resume; a deliberate ready handoff
        # keeps RUNNING and its continue action. Unknown, busy, live or mid-flight ownership keeps
        # the saved claim. Nothing here writes, signals or reconciles a run.
        displayed = controller_owner.display(state, controller_owner.inspect(state, run_dir, workspace))
        shown_status, action_state, handoff = displayed["status"], displayed["action_state"], displayed["ready_handoff"]
    try:
        human_projection = resolver_human.projection(state)
        shown_status = resolver_human.decision_state(action_state, human_projection).get("status")
        shown = run_view.action(action_state, run_dir=run_dir, workspace=workspace, human_projection=human_projection)
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        # A checkpoint another version wrote: the row still has to be shown.
        return {
            **unreadable(run_dir, workspace, f"status view could not read it: {error}"),
            "availability": availability,
            "status": state.get("status"),
            "updated_at": updated_at,
        }
    need = shown["needs"] or {}
    public = {
        **shown,
        "status": shown_status,
        "done": state.get("status") in run_view.COMPLETE and replay_view.completion_policy(state)["completion_allowed"],
    }
    projected = attention.project(
        state, public, workspace=workspace, run_dir=run_dir, context=chat_view.context(state, public)
    )
    command = shown["next_command"]
    reason = None
    bucket = _bucket(need.get("kind"), shown_status, new_run_required=bool(need.get("new_run_required")))
    ready = False
    if bucket == WORKING and controller_owner.unpublished_wait(state, human_projection, run_dir, workspace):
        # Saved waiting on the person, and its question or plan only needs its writer to publish it again
        # (RESOLVER_PENDING, e.g. read by a newer controller): nothing runs it, so it is not working and must
        # not hold the workspace against a new start (#4423).
        bucket, ready = NEEDS, True
    if bucket == WORKING and command and handoff:
        # Saved by an answer, approval or follow-up and left for the person to continue: nothing runs
        # it, so it needs them, not patience (#2332).
        bucket, ready = NEEDS, True
    if need.get("abandon_stage"):
        # Only the run itself can tell an uncertain attempt from one whose retained
        # report just needs repair, and only the first may be set aside. Point the
        # row at its own status rather than offering a command that can discard work.
        command = f"autocode --run-dir {shlex.quote(str(run_dir))} --workspace {shlex.quote(str(workspace))} --status"
        reason = f"uncertain attempt {need['abandon_stage']}; its own status names the recovery"
    return {
        "run_dir": str(run_dir),
        "name": run_dir.name,
        "title": title(state.get("task")),
        "workspace": str(workspace),
        "bucket": bucket,
        "ready_to_continue": ready,
        "availability": availability,
        "status": shown_status,
        # The person's words for the status and the next stage, as `registry list` gives them.
        "status_label": status_label.label(shown_status),
        "next_stage_label": registry._stage_label(state),
        "needs": need.get("kind"),
        "attention": attention_status.observed(projected),
        "needs_reason": need.get("reason"),
        "pause_category": shown["pause_category"],
        "pause_category_label": shown["pause_category_label"],
        "phase": state.get("phase"),
        "next_stage": state.get("next_stage"),
        "iteration": state.get("iteration"),
        "next_command": command,
        "reason": reason,
        "updated_at": updated_at,
        "changeset": (changesets or {}).get(str(run_dir.resolve())),
        # The run's own worktree branch, and the plan in force ({revision, approved_at}): what a later
        # conversation needs to tell the person which task this is and what they agreed to (#4378).
        "branch": worktree_choice.own_branch(state),
        "approved_plan": _approved_plan(state),
    }


ISSUE_WORKTREES = Path(".autocode") / "issues"  # autocode_issue.STORE: one Git worktree per GitHub issue


def _local(workspace: Path) -> list[tuple[Path, Path]]:
    runs = Path(workspace) / ".autocode" / "runs"
    if not runs.is_dir():
        return []
    return [(run_dir, Path(workspace)) for run_dir in sorted(p for p in runs.iterdir() if p.is_dir())]


def _pairs(workspace: Path) -> list[tuple[Path, Path]]:
    """(run directory, its workspace) for one project.

    A project's own runs include those of its autocode issue worktrees, so its chat can open them (#1731),
    and those of its task worktrees (a task started without ``--in-place``), the lanes ``--status`` and
    ``resume`` already find."""
    issues = Path(workspace) / ISSUE_WORKTREES
    worktrees = sorted(p for p in issues.iterdir() if p.is_dir()) if issues.is_dir() else []
    worktrees += run_finder.task_worktrees(Path(workspace).resolve())
    return _local(workspace) + [pair for worktree in worktrees for pair in _local(worktree)]


def rows(workspace: Path, *, all_workspaces: bool = False, now: float | None = None) -> list[dict]:
    """Every run in scope: needing-runs first, then working, settled and unreadable, each by start time."""
    clock = time.time() if now is None else now
    changesets = changeset_store.memberships()
    with util.read_cache():
        if all_workspaces:
            entries = []

            def visit(record, checkpoint):
                if isinstance(record.get("run_dir"), str) and isinstance(record.get("workspace"), str):
                    entries.append(
                        _row(
                            Path(record["workspace"]),
                            Path(record["run_dir"]),
                            clock,
                            changesets,
                            checkpoint=checkpoint,
                        )
                    )

            registry._listing(
                also=registry.project_storage(workspace), visit_run=visit, others=registry.other_project_storage()
            )
        else:
            entries = [
                row(one_workspace, run_dir, clock, changesets) for run_dir, one_workspace in _pairs(Path(workspace))
            ]
    return sorted(
        (entry for entry in entries if not entry.get("moved")),
        key=lambda item: (BUCKETS.index(item["bucket"]), item.get("run_dir") or ""),
    )


def select(entries: list[dict], *, needs: bool = False, active: bool = False) -> list[dict]:
    """The rows a listing shows: all of them, those waiting on a person, or those not yet settled."""
    if needs:
        return [item for item in entries if item["bucket"] == NEEDS]
    if active:
        return [item for item in entries if item["bucket"] in (NEEDS, WORKING)]
    return entries


def counts(entries: list[dict]) -> dict:
    """How many runs sit in each bucket, empty buckets included."""
    return {
        "total": len(entries),
        **{bucket: sum(1 for item in entries if item["bucket"] == bucket) for bucket in BUCKETS},
    }


def _detail(item: dict) -> str:
    if item.get("reason"):
        return str(item["reason"])
    stage = item.get("phase") or item.get("next_stage")
    if item["bucket"] != WORKING:
        stage = None
    iteration = f"iteration {item['iteration']}" if item.get("iteration") else None
    return " · ".join(str(value) for value in (stage, iteration) if value)


def render(entries: list[dict], scope: str, *, now: float | None = None, name_workspace: bool = False) -> str:
    """Group rows by bucket, each needing run followed by the command that answers it.

    ``name_workspace`` adds each run's workspace to its row: `--all` lists every registered project's
    runs, and a run's name alone does not say which project it belongs to (#2379).
    """
    clock = time.time() if now is None else now
    summary = counts(entries)
    lines = [f"{scope}: {summary['total']} run(s), {summary[NEEDS]} need you"]
    for bucket in BUCKETS:
        group = [item for item in entries if item["bucket"] == bucket]
        if not group:
            continue
        lines += ["", f"  {bucket} ({len(group)})"]
        for item in group:
            label = item.get("pause_category_label") or item.get("pause_category")
            if not label and item.get("ready_to_continue"):
                label = "Ready to continue"
            label = label or item.get("status") or "unreadable"
            head = (
                f"    {_age(item.get('updated_at'), clock):>5}  {item['name'][:NAME_WIDTH]:<{NAME_WIDTH}} {label:<26}"
            )
            lines.append(f"{head} {_detail(item)}".rstrip())
            if name_workspace and item.get("workspace"):
                lines.append(f"{'':11}in {item['workspace']}")
            if item.get("next_command"):
                lines.append(f"{'':11}-> {item['next_command']}")
    return "\n".join(lines)


def parser() -> argparse.ArgumentParser:
    """The arguments `autocode runs` reads; `autocode completion` reads them too."""
    result = argparse.ArgumentParser(
        prog="autocode runs", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    result.add_argument("--workspace", default=".", help="project whose runs to list; refuse it with --all")
    result.add_argument("--all", action="store_true", help="list every registered run, not just this project's")
    only = result.add_mutually_exclusive_group()
    only.add_argument("--needs", action="store_true", help="show only the runs waiting on a person")
    only.add_argument("--active", action="store_true", help="show only the runs waiting on a person or still working")
    result.add_argument("--json", action="store_true", help="print the rows as JSON")
    return result


def cli(argv: list[str] | None = None) -> int:
    arguments = parser()
    args = arguments.parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    if args.all and str(workspace) != str(Path.cwd()):
        arguments.error("--all already covers every registered project; drop --workspace")
    entries = rows(workspace, all_workspaces=args.all)
    scope = "all registered projects" if args.all else str(workspace)
    if not entries and not args.json:
        print(f"No runs found for {scope}.", file=sys.stderr)
        return 2
    selected = select(entries, needs=args.needs, active=args.active)
    if args.json:
        print(
            json.dumps(
                {
                    "schema": SCHEMA,
                    "scope": "registry" if args.all else "workspace",
                    "workspace": None if args.all else str(workspace),
                    "counts": counts(entries),
                    "runs": selected,
                },
                indent=2,
            )
        )
        return 0
    if not selected:
        what = "no run needs you or is working" if args.active else "no run needs you"
        print(f"{scope}: {what} ({len(entries)} run(s) listed).")
        return 0
    print(render(selected, scope, name_workspace=args.all))
    if not args.needs:
        print("\nRead-only: nothing here starts, resumes or changes a run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
