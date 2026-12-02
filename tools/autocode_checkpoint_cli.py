"""Public, locked checkpoint operations; never launches a provider.

This is the runtime owner of checkpoint restoration, exposed through TaskRun.
Clients and coordinators only invoke this CLI; they never clone private run state.
Each operation creates an explicit continuation in a new managed worktree. The
old run, index and branch are preserved. An intent precedes Git mutations and
idempotent replay reconciles only its exact owned path; it never resets files.
"""

from __future__ import annotations

try:
    from . import autocode_source_scope as source_scope
    from . import autocode_source_snapshot as source_snapshot
except ImportError:
    import autocode_source_scope as source_scope
    import autocode_source_snapshot as source_snapshot


import argparse
import difflib
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_checkout_lock as checkout_lock
    from . import autocode_checkpoint_continuation as continuation
    from . import autocode_code_checkpoints as checkpoints
    from . import autocode_legacy_process as legacy
    from . import autocode_registry as registry
    from . import autocode_status
    from . import autocode_util as util
    from . import autocode_workspaces as workspaces
    from .autocode_control_tokens import CHECKPOINT_TOKEN_ENV_VARS, resolve_placeholders
except ImportError:
    import autocode_checkout_lock as checkout_lock
    import autocode_checkpoint_continuation as continuation
    import autocode_code_checkpoints as checkpoints
    import autocode_legacy_process as legacy
    import autocode_registry as registry
    import autocode_status
    import autocode_util as util
    import autocode_workspaces as workspaces
    from autocode_control_tokens import CHECKPOINT_TOKEN_ENV_VARS, resolve_placeholders


def regular(path, root):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("Checkpoint artifact must be a regular file inside its run directory")
    return path


def target(workspace, run_dir):
    workspace = Path(workspace).resolve(strict=True)
    run_dir = Path(run_dir).resolve(strict=True)
    if not run_dir.is_relative_to(workspace / ".autocode/runs"):
        raise ValueError("Select the checkpoint run in its actual task workspace")
    state = util.read(regular(run_dir / "state.json", run_dir))
    if state.get("workspace") != str(workspace) or state.get("run_dir", str(run_dir)) != str(run_dir):
        raise ValueError("Run identity differs from the selected workspace")
    state["run_dir"] = str(run_dir)
    return workspace, run_dir, state


def receipt(state: RunState, run_dir, ident, *, current_plan=True):
    row = next((row for row in state.get("code_checkpoints", []) if row.get("id") == ident), None)
    if not row or not row.get("available"):
        raise ValueError("This step has no restorable source checkpoint; historical metadata cannot reconstruct files")
    path = regular(row["receipt"], run_dir)
    if util.file_hash(path) != row["receipt_sha256"]:
        raise ValueError("The saved code checkpoint receipt changed")
    saved = util.read(path)
    # A restore must match the approved plan now; a display of a prior turn's step need not (#1712).
    if (
        saved["id"] != ident
        or saved["commit"] != row["commit"]
        or saved["run_dir"] != str(run_dir)
        or (current_plan and saved["contract_hash"] != (state.get("goal_contract") or {}).get("hash"))
    ):
        raise ValueError("Checkpoint identity or approved plan changed")
    if checkpoints.tree_files(state["workspace"], saved["commit"]) != checkpoints.content_files(saved["source"]):
        raise ValueError("Saved Git checkpoint contents cannot be verified")
    return saved


def source_token(state: RunState, saved, source):
    # Restores are receipts, not changes to the paused execution frontier.
    bound = {key: value for key, value in state.items() if key != "checkpoint_restores"}
    return "checkpoint-v1:" + util.digest({"state": bound, "checkpoint": saved, "source": source})


def patch_text(state: RunState, commit, changed, before, after, *, new_commit=None):
    """The unified diff of `changed` paths from files at `commit` (or none) to the files on disk, or to
    the files at `new_commit` when it is given."""
    patch = ""
    for name in changed:
        old, new = before.get(name), after.get(name)
        patch += "diff --checkpoint " + name + "\n"
        path = Path(state["workspace"]) / name
        if any(str(value).startswith("symlink:") for value in (old, new)):
            patch += "Link before: " + str(old) + "\nLink now: " + str(new) + "\n"
            continue
        if (old or "").startswith("executable:") != (new or "").startswith("executable:"):
            patch += "Executable mode changed.\n"
        try:
            old_bytes = checkpoints.git(state["workspace"], "show", commit + ":" + name) if old else b""
            if not new:
                new_bytes = b""
            elif new_commit:
                new_bytes = checkpoints.git(state["workspace"], "show", new_commit + ":" + name)
            else:
                new_bytes = path.read_bytes()
            if max(len(old_bytes), len(new_bytes)) > 100000 or b"\0" in old_bytes + new_bytes:
                patch += "Binary or large file changed; inspect the saved checkpoint and current file.\n"
            else:
                try:
                    texts = old_bytes.decode(), new_bytes.decode()
                except UnicodeError:
                    # Text in another encoding (a Latin-1 source file), not a binary file: its changed
                    # lines are shown, with each byte that is not UTF-8 as U+FFFD. Display only.
                    texts = old_bytes.decode("utf-8", "replace"), new_bytes.decode("utf-8", "replace")
                    patch += "Not UTF-8 text; a byte outside UTF-8 is shown as \ufffd.\n"
                patch += "".join(
                    difflib.unified_diff(
                        texts[0].splitlines(True),
                        texts[1].splitlines(True),
                        "checkpoint/" + name if not new_commit else "before/" + name,
                        "current/" + name if not new_commit else "step/" + name,
                    )
                )
        except UnicodeError:
            patch += "Binary file changed.\n"
    return patch


def compare(state: RunState, run_dir, ident):
    saved = receipt(state, run_dir, ident)
    source = source_scope.snapshot(state["workspace"], state)
    changed = util.changed_paths(saved["source"], source)
    before = checkpoints.content_files(saved["source"])
    after = checkpoints.content_files(source)
    patch = patch_text(state, saved["commit"], changed, before, after)
    if source != source_scope.snapshot(state["workspace"], state):
        raise ValueError("Source changed while comparing; refresh the comparison")
    return {
        "version": 1,
        "checkpoint_id": ident,
        "checkpoint_commit": saved["commit"],
        "expected_token": source_token(state, saved, source),
        "changed_files": changed,
        "patch": patch[:200000],
        "truncated": len(patch) > 200000,
        "blocked_reason": checkpoints.blocked_reason(state),
        "source_revision": source["revision"],
        "compared_at": util.now(),
        "source_workspace": state["workspace"],
        "source_branch": state.get("task_branch")
        or checkpoints.git(state["workspace"], "branch", "--show-current").decode().strip(),
    }


def step(state: RunState, run_dir, ident):
    """What one saved step itself changed: its saved code against the step before it, or against the
    commit it was saved on for the first. Display only, like ``working``: no token, nothing restored.
    A finished run's newest step matches the files, so ``compare`` shows nothing; this shows its change."""
    saved = receipt(state, run_dir, ident, current_plan=False)
    rows = [row for row in state.get("code_checkpoints") or [] if row.get("available")]
    index = next(number for number, row in enumerate(rows) if row.get("id") == ident)
    after = checkpoints.content_files(saved["source"])
    if index:
        earlier = receipt(state, run_dir, rows[index - 1]["id"], current_plan=False)
        commit, before, since = earlier["commit"], checkpoints.content_files(earlier["source"]), earlier["id"]
        changed = util.changed_paths(earlier["source"], saved["source"])
    else:
        commit, since = saved["source"]["head"], None
        before, changed = since_start(state, commit, after, rows[:1])
    patch = patch_text(state, commit, changed, before, after, new_commit=saved["commit"])
    return {
        "version": 1,
        "checkpoint_id": ident,
        "since": since or "start",
        "changed_files": changed,
        "patch": patch[:200000],
        "truncated": len(patch) > 200000,
    }


def since_start(state: RunState, commit, after, rows):
    """The files at `commit` and the paths that differ from them in `after`. Only the run's own scope,
    as `working` reads it: a file present in `after`, or one a step in `rows` removed (in its record)."""
    before = checkpoints.tree_files(state["workspace"], commit)
    recorded = {name for row in rows for name in row.get("changed_files") or []}
    removed = [name for name in recorded if name in before and name not in after]
    return before, sorted({*(name for name in after if before.get(name) != after.get(name)), *removed})


def kept_receipt(state: RunState, run_dir, kept):
    """The verified receipt of the run's newest kept code capture (``kept_code``), like ``receipt``."""
    path = regular(kept["receipt"], run_dir)
    if util.file_hash(path) != kept["receipt_sha256"]:
        raise ValueError("The saved kept code receipt changed")
    saved = util.read(path)
    if saved["id"] != kept["id"] or saved["commit"] != kept["commit"] or saved["run_dir"] != str(run_dir):
        raise ValueError("Kept code identity changed")
    if checkpoints.tree_files(state["workspace"], saved["commit"]) != checkpoints.content_files(saved["source"]):
        raise ValueError("Saved kept code contents cannot be verified")
    return saved


def all_changes(state: RunState, run_dir):
    """Everything the run kept: its newest kept code (or, for a completed run, its delivery), or the newest
    saved step when that is newer, against the commit the run started from (#3945, #3933).

    Display only, like ``step``: both sides are saved code, never the files on disk; no token, nothing
    restored. This is the run's result, which a person reads instead of stepping through each step.
    ``complete`` says whether the files now equal the saved code it ends at; when they do not, ``note``
    says where it ends and that later changes are not included, rather than presenting an older cutoff
    as the whole change."""
    rows = [row for row in state.get("code_checkpoints") or [] if row.get("available")]
    kept = state.get("kept_code") or {}
    unread = ""
    last = None
    if checkpoints.kept_end(state)[0] == "kept":
        try:
            last = kept_receipt(state, run_dir, kept)
        except (ValueError, OSError, KeyError) as error:
            if not rows:
                raise
            unread = " The newest kept code could not be read: " + str(error)
    if last is None and not rows:
        raise ValueError("No code change has been saved yet")
    first = receipt(state, run_dir, rows[0]["id"], current_plan=False) if rows else None
    if last is None:
        last = first if len(rows) == 1 else receipt(state, run_dir, rows[-1]["id"], current_plan=False)
    if last is None:
        raise ValueError("No code change has been saved yet")
    commit = first["source"]["head"] if first else last["start"]
    after = checkpoints.content_files(last["source"])
    # A file kept work removed is named by no saved step; its carried name lists it as removed.
    before, changed = since_start(state, commit, after, [*rows, {"changed_files": kept.get("removed") or []}])
    patch = patch_text(state, commit, changed, before, after, new_commit=last["commit"])
    complete = checkpoints.content_files(source_scope.snapshot(state["workspace"], state)) == after
    note = None
    if not complete:
        note = "Ends at saved code " + last["id"] + "; changes made after it are not included."
        if kept and kept.get("available") is False:
            note += " The newest kept code could not be saved: " + str(kept.get("reason"))
        note += unread
    return {
        "version": 1,
        "since": "start",
        "until": last["id"],
        "changed_files": changed,
        "patch": patch[:200000],
        "truncated": len(patch) > 200000,
        "complete": complete,
        "note": note,
    }


def working(state: RunState, run_dir):
    """What the files hold now against the newest saved step, or the checked-out commit before any.

    Display only: it carries no token and restores nothing. It reads the workspace while the
    Builder may still be writing, so a file changing mid-read refuses and the caller asks again.
    """
    workspace = state["workspace"]
    saved = [row for row in state.get("code_checkpoints") or [] if row.get("available")]
    source = source_scope.snapshot(workspace, state)
    after = checkpoints.content_files(source)
    if saved:
        base = receipt(state, run_dir, saved[-1]["id"], current_plan=False)
        commit, before = base["commit"], checkpoints.content_files(base["source"])
        changed = util.changed_paths(base["source"], source)
        since = saved[-1]["id"]
    else:
        commit, since = "HEAD", None
        before = checkpoints.tree_files(workspace, commit)
        # Only the run's own scope: tracked files outside it are neither listed nor diffed.
        changed = sorted(name for name in source["files"] if before.get(name) != after.get(name))
    patch = patch_text(state, commit, changed, before, after)
    if source != source_scope.snapshot(workspace, state):
        raise ValueError("Source changed while comparing; ask again")
    return {
        "version": 1,
        "since": since or "start",
        "changed_files": changed,
        "patch": patch[:200000],
        "truncated": len(patch) > 200000,
        "compared_at": util.now(),
    }


@contextmanager
def inbox_boundary(run_dir, state: RunState):
    path = run_dir / "interventions.lock"
    if path.is_symlink():
        raise ValueError("Intervention lock must not be a symlink")
    with path.open("a+") as handle:
        try:
            util.lock_file(handle)
        except BlockingIOError:
            raise ValueError("An intervention is being submitted; retry after it is reconciled") from None
        inbox = run_dir / "interventions.json"
        if inbox.exists():
            requests = util.read(regular(inbox, run_dir))["requests"]
            applied = {row.get("id") for row in state.get("applied_interventions", [])}
            if any(row.get("id") not in applied for row in requests):
                raise ValueError("Reconcile the pending intervention before restoring a checkpoint")
        yield


def _same_files(workspace, saved):
    return checkpoints.content_files(
        source_snapshot.snapshot(workspace, paths=saved["source"].get("source_paths", ()))
    ) == checkpoints.content_files(saved["source"])


def record_restore(state: RunState, run_dir, result):
    """Repair a receipt-before-status crash without repeating the Git operation."""
    if not any(row.get("operation") == result["operation"] for row in state.get("checkpoint_restores", [])):
        state.setdefault("checkpoint_restores", []).append(result)
        autocode_status.persist(run_dir / "state.json", state)


def candidate_storage(workspace, child_dir):
    """Refuse redirected partial storage before opening or creating lock files."""
    paths = [
        workspace / ".autocode",
        workspace / ".autocode/runs",
        child_dir,
        workspace / ".autocode/writer.lock",
        child_dir / "writer.lock",
    ]
    if any(path.is_symlink() or not path.resolve().is_relative_to(workspace) for path in paths):
        raise ValueError("Partial candidate operational storage changed; preserved it")


def restore(state: RunState, run_dir, ident, expected, operation):
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", operation or ""):
        raise ValueError("Restore requires a stable request id (8–100 letters, digits, underscores or hyphens)")
    root = run_dir / "checkpoint-restores"
    if root.is_symlink():
        raise ValueError("Restoration receipts must not be symlinks")
    root.mkdir(exist_ok=True)
    path = root / (operation + ".json")
    binding = {"checkpoint_id": ident, "expected_token": expected, "operation": operation}
    prior = util.read(regular(path, run_dir)) if path.exists() else None
    if prior and prior["binding"] != binding:
        raise ValueError("This request id already belongs to a different checkpoint confirmation")
    if prior and prior.get("result"):
        record_restore(state, run_dir, prior["result"])
        return {
            **prior["result"],
            "replayed": True,
            "message": "Restore already completed. Open the candidate for its current status.",
        }
    reason = checkpoints.blocked_reason(state)
    if reason:
        raise ValueError(reason)
    saved = receipt(state, run_dir, ident)
    if not expected or expected != source_token(state, saved, source_scope.snapshot(state["workspace"], state)):
        raise ValueError("The paused task or source changed. Compare again before restoring.")
    legacy.assert_no_legacy_process(run_dir, state["workspace"])
    project = Path(state.get("project_workspace") or state["workspace"]).resolve()
    meta = workspaces.metadata(Path(state["workspace"]))
    if meta:
        project = Path(meta["project_workspace"])
    elif project != Path(state["workspace"]):
        raise ValueError("Original project ownership cannot be verified without managed worktree metadata")
    parent = workspaces.keep_out_of_git(project) / "worktrees"
    parent.mkdir(exist_ok=True)
    if parent.is_symlink() or not parent.resolve().is_relative_to(project):
        raise ValueError("Restoration worktree storage must remain inside the project")
    name = "checkpoint-" + util.digest([str(run_dir), operation])[:20]
    workspace, branch = parent / name, "autocode/" + name
    child_dir = workspace / ".autocode/runs" / name
    if prior is None:
        if workspace.exists():
            raise ValueError("Restoration target already exists; its files were preserved")
        intent = {"binding": binding, "workspace": str(workspace), "branch": branch, "created_at": util.now()}
        util.atomic_json(path, intent)
        workspace.mkdir(mode=0o700)
        stat = workspace.stat()
        intent["directory_identity"] = [stat.st_dev, stat.st_ino]
        util.atomic_json(path, intent)
    else:
        intent = prior
    stat = workspace.stat()
    if (
        workspace.is_symlink()
        or intent.get("directory_identity") != [stat.st_dev, stat.st_ino]
        or intent["workspace"] != str(workspace)
        or intent["branch"] != branch
    ):
        raise ValueError("Partial restore ownership cannot be verified; all partial files were retained")
    if not (workspace / ".git").exists():
        if any(workspace.iterdir()):
            raise ValueError("Partial restore contains files; inspect them before any recovery")
        # Git serializes ref creation. An existing branch is a conflict, never force-reset.
        checkpoints.git(project, "worktree", "add", "-b", branch, str(workspace), saved["commit"])
    candidate_storage(workspace, child_dir)
    with util.run_lock(child_dir), checkout_lock.exclusive(workspace, child_dir):
        if (
            checkpoints.git(workspace, "rev-parse", "HEAD").decode().strip() != saved["commit"]
            or checkpoints.git(workspace, "branch", "--show-current").decode().strip() != branch
            or checkpoints.git(workspace, "write-tree").strip()
            != checkpoints.git(workspace, "rev-parse", "HEAD^{tree}").strip()
            or not _same_files(workspace, saved)
        ):
            raise ValueError("Partial restore source changed; preserved it without overwriting")
        workspaces.keep_out_of_git(workspace)
        metadata = {
            "version": 1,
            "kind": "task",
            "project_workspace": str(project),
            "workspace": str(workspace),
            "branch": branch,
            "base_commit": state.get("base_commit") or saved["source"]["head"],
        }
        metadata_path = workspace / ".autocode/task-workspace.json"
        if metadata_path.exists() and util.read(regular(metadata_path, workspace)) != metadata:
            raise ValueError("Partial restore workspace metadata changed")
        util.atomic_json(metadata_path, metadata)
        child_dir.mkdir(parents=True, exist_ok=True)
        child = continuation.create(
            state, saved, workspace, child_dir, branch, project, operation, at=intent["created_at"]
        )
        if expected != source_token(state, saved, source_scope.snapshot(state["workspace"], state)):
            raise ValueError("Original source changed during restoration; partial candidate retained")
        expected_child = util.digest(child)
        if intent.get("child_digest") and intent["child_digest"] != expected_child:
            raise ValueError("Partial continuation inputs changed; inspect retained history")
        intent["child_digest"] = expected_child
        util.atomic_json(path, intent)
        child_path = child_dir / "state.json"
        if child_path.exists():
            child = util.read(regular(child_path, child_dir))
            if util.digest(child) != expected_child:
                raise ValueError("Partial continuation has changed; preserved it without replaying the restore")
        else:
            util.atomic_json(child_dir / "restoration-history.json", state)
            # History lives with both branches. No mutation of the original journal.
            journal = run_dir / "conversation-journal.json"
            if journal.exists():
                journal_copy = util.read(regular(journal, run_dir))
                journal_copy["restored_from_conversation"] = journal_copy["conversation_id"]
                journal_copy["conversation_id"] = util.digest([str(run_dir), operation, "conversation"])[:32]
                journal_copy["conversation"]["id"] = journal_copy["conversation_id"]
                util.atomic_json(child_dir / journal.name, journal_copy)
            util.atomic_json(child_path, child)
        registry.configure_workspace_storage(state["workspace"])
        registry.register_run(workspace, child_dir, child)
    result = {
        "version": 1,
        "operation": operation,
        "checkpoint_id": ident,
        "workspace": str(workspace),
        "run_dir": str(child_dir),
        "branch": branch,
        "preserved_workspace": state["workspace"],
        "preserved_run": str(run_dir),
        "preserved_branch": state.get("task_branch")
        or checkpoints.git(state["workspace"], "branch", "--show-current").decode().strip(),
        "status": child["status"],
        "next_stage": child["next_stage"],
        "message": "Original branch and later work preserved. New candidate is paused; fresh checks are required.",
    }
    intent["result"] = result
    util.atomic_json(path, intent)
    record_restore(state, run_dir, result)
    return result


def parser() -> argparse.ArgumentParser:
    """The arguments `autocode checkpoint` reads; `autocode completion` reads them too."""
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--workspace", required=True, type=Path, help="Project directory")
    result.add_argument("--run-dir", required=True, type=Path, help="The saved run")
    action = result.add_mutually_exclusive_group(required=True)
    action.add_argument("--compare", metavar="CHECKPOINT", help="Show what a saved code step changed")
    action.add_argument("--restore", metavar="CHECKPOINT", help="Restore the code of a saved step; needs its token")
    action.add_argument("--working", action="store_true", help="Show what changed since the newest saved step")
    action.add_argument("--step", metavar="CHECKPOINT", help="Show what a saved step itself changed (display only)")
    action.add_argument("--all", action="store_true", help="Show everything the run kept (display only)")
    result.add_argument("--expected-token", help="The exact token the comparison showed, for --restore")
    result.add_argument("--request-id", help="Stable ID of this action, so a repeat is recognized")
    result.add_argument("--json", action="store_true", help="Format output as JSON (default)")
    return result


def cli(argv):
    arguments = parser()
    args = arguments.parse_args(argv)
    resolve_placeholders(args, arguments, os.environ, fields=CHECKPOINT_TOKEN_ENV_VARS)
    try:
        workspace, run_dir, state = target(args.workspace, args.run_dir)
        if args.compare:
            result = compare(state, run_dir, args.compare)
        elif args.working:
            result = working(state, run_dir)
        elif args.step:
            result = step(state, run_dir, args.step)
        elif args.all:
            result = all_changes(state, run_dir)
        else:
            with util.run_lock(run_dir), checkout_lock.exclusive(workspace, run_dir):
                workspace, run_dir, state = target(workspace, run_dir)
                with inbox_boundary(run_dir, state):
                    result = restore(state, run_dir, args.restore, args.expected_token, args.request_id)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError, KeyError) as error:
        print(json.dumps({"error": {"code": "checkpoint_refused", "message": str(error)}}))
        print("Input rejected: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(cli(sys.argv[1:]))
