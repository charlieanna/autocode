"""Controller-owned atomic local delivery, followed by fresh source verification.

Only a sealed approved ``git_delivery`` contract authorizes a write. Accidental
Builder commits are reconciled from runner evidence. The durable intent/receipt
makes a lost controller response recoverable without replaying a successful
commit. Existing hooks are honored.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_code_checkpoints as trees
    from . import autocode_contract_identity as contracts
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_git_reconcile as reconcile
    from . import autocode_grader_process as processes
    from . import autocode_review_only as review_only
    from . import autocode_source_scope as scope
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_util as util
    from .autocode_git_delivery_policy import delivery_refusal
    from .autocode_git_delivery_policy import requirement as requirement
    from .autocode_runner_files import local_only as local_runner_files
except ImportError:
    import autocode_code_checkpoints as trees
    import autocode_contract_identity as contracts
    import autocode_discussion_scope as discussion_scope
    import autocode_git_reconcile as reconcile
    import autocode_grader_process as processes
    import autocode_review_only as review_only
    import autocode_source_scope as scope
    import autocode_superseded_tests as superseded_tests
    import autocode_util as util
    from autocode_git_delivery_policy import delivery_refusal
    from autocode_git_delivery_policy import requirement as requirement
    from autocode_runner_files import local_only as local_runner_files


class GitTimeout(ValueError):
    """The supervised Git process tree stopped at the deadline."""

    prepared = False


def git(workspace, *args, env=None, data=None):
    """Bound Git plus its hooks to an owned process tree; preserve Git configuration."""
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors, tempfile.TemporaryFile() as source:
        source.write(data or b"")
        source.seek(0)
        child = subprocess.Popen(
            ["git", "-C", str(workspace), *args],
            stdin=source,
            stdout=output,
            stderr=errors,
            env=util.git_environment(env),
            start_new_session=True,
        )
        code, expired, _ = processes.wait(child, 60)
        if expired:
            raise GitTimeout(f"Git {args[0]} timed out after 60 seconds")
        if code:
            errors.seek(0)
            raise ValueError("Git delivery refused: " + errors.read().decode(errors="replace").strip())
        output.seek(0)
        return output.read()


def _commit_files(state: RunState, workspace, parent, current):
    """The tree entries the approved commit must hold, keeping unapproved authenticated prior reports local.

    Single source of truth shared across delivery commit construction, completion gate and subsequent
    integrity checks. Authenticated unchanged runner/prior-review files outside the approved plan's
    affected paths stay on disk locally and are excluded from the commit (keeping their ``parent``
    tree entry if tracked there, or staying untracked if absent from ``parent``). Explicitly approved
    reports are not in ``local_kept`` and are delivered in the commit normally.
    Tracked editor files outside the source inventory retain the parent entry.
    """
    files = trees.content_files(current)
    local_kept = local_runner_files(state, workspace, scope.paths(state))
    retained_editor = {
        name: blob
        for name, blob in trees.tree_files(workspace, parent, paths=[".vscode/"]).items()
        if name not in current["files"]
    }
    delivered = trees.delivery_files(workspace, parent, files, local_kept)
    return delivered | retained_editor, local_kept | retained_editor.keys()


def _delivered_intact(state: RunState, workspace, receipt, spec, current) -> bool:
    """Whether ``receipt`` is a committed delivery of ``spec`` in ``workspace`` whose commit, parent, tree,
    clean index and source contents still match ``current`` (``source_paths`` is scope metadata)."""
    delivered = receipt.get("delivered_source")
    if not (
        isinstance(delivered, dict)
        and receipt.get("phase") == "committed"
        and receipt.get("workspace") == str(Path(workspace).resolve())
        and receipt.get("spec") == spec
        and all(delivered.get(key) == current.get(key) for key in ("head", "files", "revision"))
        and receipt.get("commit") == current["head"]
        and git(workspace, "rev-parse", "HEAD^", "HEAD^{tree}").decode().splitlines()
        == [receipt["parent"], receipt["tree"]]
        and not git(workspace, "diff-index", "--cached", "--name-only", "-z", "HEAD")
    ):
        return False
    expected_tree, _ = _commit_files(state, workspace, receipt["parent"], current)
    return trees.tree_files(workspace, current["head"]) == expected_tree


def ready(state: RunState, current):
    """Completion needs the exact delivered commit, tree, plan and unchanged source."""
    try:
        spec = requirement((state.get("goal_contract") or {}).get("body") or {})
        if spec is None:
            return True
        saved = state.get("git_delivery") or {}
        path = Path(state["run_dir"]) / "git-delivery.json"
        if path.is_symlink() or saved.get("receipt_sha256") != util.file_hash(path):
            return False
        receipt = util.read(path)
        return bool(
            contracts.approved(state)
            and receipt.get("contract_hash") == cast(dict, state["goal_contract"])["hash"]
            and saved.get("commit") == receipt.get("commit")
            and _delivered_intact(state, state["workspace"], receipt, spec, current)
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _admitted_staged_deletions(
    workspace,
    deletions: list[str],
    files: dict[str, str],
    entries: dict[str, list[tuple[str, str, str]]],
    state: RunState,
    parent: str,
    current: dict,
    head_tree: dict[str, str],
) -> set[str]:
    """Staged deletions proven superseded by the approved plan, absent on disk/index, and owned by AutoCode."""
    if current.get("head") != parent:
        return set()
    proof = state.get("regression_proof") or {}
    if not isinstance(proof, dict):
        return set()
    proof_base = proof.get("base")
    if proof_base is not None:
        if proof_base not in (parent, state.get("base_commit")):
            return set()
        proof_tree = head_tree if proof_base == parent else trees.tree_files(workspace, proof_base)
    else:
        proof_tree = head_tree
    captures = reconcile.builder_captures(state, include_approved_history=True)
    chain, target, end = [], current, len(captures)
    while True:
        for order in range(end - 1, -1, -1):
            before, after = captures[order]
            if after.get("head") == target.get("head") and after.get("files") == target.get("files"):
                break
        else:
            break
        chain.append(before)
        end, target = order, before
    if not chain:
        return set()
    protected_files = ((state.get("settings") or {}).get("protected_tests") or {}).get("files")
    original_sha256: dict[str, str] = {}
    for name in deletions:
        if entries.get(name) or name in files:
            continue
        base_identity = head_tree.get(name)
        if not isinstance(base_identity, str) or base_identity.startswith("symlink:"):
            continue
        if proof_tree.get(name) != base_identity:
            continue
        sha = base_identity.removeprefix("executable:")
        if isinstance(protected_files, dict) and protected_files:
            protected = protected_files.get(name)
            if not isinstance(protected, dict) or "symlink" in protected or protected.get("sha256") != sha:
                continue
        if not any(
            before.get("head") == parent and trees.content_files(before).get(name) == base_identity for before in chain
        ):
            continue
        original_sha256[name] = sha
    if not original_sha256:
        return set()
    return superseded_tests.proven_deleted_files(state, workspace, current["revision"], original_sha256, retired=True)


def _benign_index(
    workspace,
    staged: list[tuple[str, str]],
    files: dict[str, str],
    state: RunState,
    parent: str,
    current: dict,
) -> bool:
    """A staged index passes only for delivered paths holding delivered bytes, or approved owned superseded deletions."""
    entries: dict[str, list[tuple[str, str, str]]] = {}
    for item in git(workspace, "ls-files", "--stage", "-z").split(b"\0"):
        if not item:
            continue
        meta, name = item.split(b"\t", 1)
        mode, oid, stage = meta.decode().split()
        entries.setdefault(os.fsdecode(name), []).append((mode, stage, oid))
    if any(stage != "0" for rows in entries.values() for _, stage, _ in rows):
        return False
    head_tree = trees.tree_files(workspace, current["head"])
    if any(name not in files and name not in head_tree for name in entries):
        return False
    if not staged:
        return True
    deletions = [name for status, name in staged if status == "D"]
    admitted_deletions = (
        _admitted_staged_deletions(workspace, deletions, files, entries, state, parent, current, head_tree)
        if deletions
        else set()
    )
    for status, name in staged:
        if status == "D":
            if name not in admitted_deletions:
                return False
            continue
        if status not in ("A", "M", "T"):
            return False
        rows = entries.get(name) or []
        if len(rows) != 1 or rows[0][1] != "0" or rows[0][0] not in ("100644", "100755", "120000"):
            return False
        identity = files.get(name)
        if identity is None:
            return False
        try:
            blob = git(workspace, "cat-file", "blob", rows[0][2])
        except ValueError:
            return False
        digest = hashlib.sha256(blob).hexdigest()
        expected = (
            "symlink:" + blob.decode(errors="replace")
            if rows[0][0] == "120000"
            else ("executable:" if rows[0][0] == "100755" else "") + digest
        )
        if identity != expected:
            return False
    return True


def commit(workspace, current, spec, path, intent):
    """Commit the checked scoped tree, holding the real index lock until publication."""
    state = intent["state_scope"]
    index = Path(os.fsdecode(git(workspace, "rev-parse", "--git-path", "index")).strip())
    if not index.is_absolute():
        index = Path(workspace) / index
    lock = index.with_name(index.name + ".lock")
    original_index = util.file_hash(index) if index.exists() else None
    prior = util.file_hash(path) if path.exists() else None
    for attempt in range(2):
        try:
            return _commit_once(workspace, current, spec, path, intent, index, lock)
        except GitTimeout as error:
            head = git(workspace, "rev-parse", "HEAD").decode().strip()
            unchanged = (util.file_hash(index) if index.exists() else None) == original_index
            receipt = util.file_hash(path) if path.exists() else None
            if (
                attempt
                or error.prepared
                or receipt != prior
                or not unchanged
                or lock.exists()
                or head != current["head"]
                or scope.snapshot(workspace, state) != current
            ):
                phase = util.read(path).get("phase") if receipt else "absent"
                raise ValueError(
                    f"{error}. HEAD={head}, expected={current['head']}, receipt={phase}, "
                    f"index unchanged={unchanged}, index lock={lock.exists()}. "
                    "Check git status and git log -1 before resuming delivery."
                ) from error


def _commit_once(workspace, current, spec, path, intent, index, lock):
    state = intent["state_scope"]
    prepared = False
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with (
            os.fdopen(descriptor, "wb") as locked,
            tempfile.TemporaryDirectory(prefix="git-delivery-", dir=path.parent) as tmp,
        ):
            checked_files = trees.content_files(current)
            commit_files, local_kept = _commit_files(state, workspace, intent["parent"], current)
            raw_staged = git(workspace, "diff", "--cached", "--name-status", "--no-renames", "-z").split(b"\0")
            staged = [
                (raw_staged[pos].decode(), os.fsdecode(raw_staged[pos + 1]))
                for pos in range(0, len(raw_staged) - 1, 2)
                if raw_staged[pos] and raw_staged[pos + 1]
            ]
            if not _benign_index(workspace, staged, commit_files, state, intent["parent"], current):
                raise ValueError("Staged work must be reconciled before atomic Git delivery")
            environment = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
            git(workspace, "read-tree", "--empty", env=environment)
            from_worktree = [name for name in commit_files if name not in local_kept]
            if from_worktree:
                # The verified inventory already names exact files. Git pathspec matching
                # takes too long when given a separate pathspec for each file.
                git(
                    workspace,
                    "update-index",
                    "--add",
                    "-z",
                    "--stdin",
                    env=environment,
                    data=b"\0".join(os.fsencode(name) for name in from_worktree) + b"\0",
                )
            from_parent = [name for name in commit_files if name in local_kept]
            if from_parent:
                listed = git(
                    workspace, "--literal-pathspecs", "ls-tree", "-r", "-z", intent["parent"], "--", *from_parent
                )
                if listed:
                    git(workspace, "update-index", "-z", "--index-info", env=environment, data=listed)
            tree = git(workspace, "write-tree", env=environment).decode().strip()
            if (
                trees.tree_files(workspace, tree) != commit_files
                or scope.snapshot(workspace, state) != current
                or _commit_files(state, workspace, intent["parent"], current) != (commit_files, local_kept)
            ):
                raise ValueError("Source changed during Git delivery or Git filters changed the checked bytes")
            durable = {key: value for key, value in intent.items() if key != "state_scope"}
            durable.update(tree=tree, phase="prepared")
            util.atomic_json(path, durable)
            prepared = True
            if git(workspace, "rev-parse", "HEAD").decode().strip() != current["head"]:
                raise ValueError("Git HEAD changed before atomic delivery")
            if intent["reconciled_commits"]:
                # Move only the ref, with compare-and-swap, under the index lock.
                # The checked files and both indexes retain their original bytes.
                git(workspace, "update-ref", "HEAD", intent["parent"], current["head"])
            try:
                git(workspace, "commit", "-m", spec["message"], env=environment)
            except GitTimeout:
                # A post-commit hook can outlive publication. Never run hooks twice.
                published = git(workspace, "log", "-1", "--format=%P%n%T%n%B").decode().strip()
                if (
                    published != f"{intent['parent']}\n{tree}\n{spec['message'].strip()}"
                    or util.read(path) != durable
                    or git(workspace, "write-tree", env=environment).decode().strip() != tree
                ):
                    raise
            except ValueError:
                if (
                    intent["reconciled_commits"]
                    and git(workspace, "rev-parse", "HEAD").decode().strip() == intent["parent"]
                ):
                    git(workspace, "update-ref", "HEAD", current["head"], intent["parent"])
                raise
            head = git(workspace, "rev-parse", "HEAD").decode().strip()
            actual = git(workspace, "rev-parse", "HEAD^", "HEAD^{tree}").decode().splitlines()
            if actual != [intent["parent"], tree]:
                raise ValueError("Git delivery changed unexpectedly; reconcile HEAD before continuing")
            # Git committed through the separate index. Publish that exact index
            # under the lock so the ordinary worktree is clean, not reverse-staged.
            locked.write(Path(environment["GIT_INDEX_FILE"]).read_bytes())
            locked.flush()
            os.fsync(locked.fileno())
            os.replace(lock, index)
            after = scope.snapshot(workspace, state)
            durable.update(phase="committed", commit=head, delivered_source=after)
            util.atomic_json(path, durable)
            if trees.content_files(after) != checked_files or _commit_files(
                state, workspace, intent["parent"], after
            ) != (commit_files, local_kept):
                raise ValueError("Source changed in a Git hook; fresh work requires reconciliation before completion")
            return durable
    except GitTimeout as error:
        error.prepared = prepared
        raise
    finally:
        lock.unlink(missing_ok=True)


def _changed_in_scope(state: RunState, workspace, baseline, files):
    """A non-empty delivered diff wholly inside the approved affected paths, or it is refused."""
    # A name the source inventory excludes (bytecode caches, run state) is not source and
    # leaves the delivered tree, so a tracked one is no delivery change whether or not a
    # run rebuilt it. An authenticated unchanged runner/prior-review report outside the
    # approved paths stays local on disk and out of the delivered diff (autocode_runner_files).
    selected = scope.paths(state)
    local_kept = local_runner_files(state, workspace, selected)
    changed = {
        name
        for name in baseline.keys() | files.keys()
        if baseline.get(name) != files.get(name)
        and (name in files or not util.inventory_excluded(name))
        and name not in local_kept
    }
    return bool(changed) and all(
        any(name == root or name.startswith(root + "/") for root in selected) for name in changed
    )


def _recorded_follow_up(state: RunState, workspace, receipt, current):
    """The commits of AutoCode's recorded Builder work since the delivery, or None when unwitnessed."""
    delivered = receipt.get("delivered_source")
    if not isinstance(delivered, dict) or delivered.get("head") != receipt.get("commit"):
        return None
    captures = reconcile.builder_captures(state)
    steps, walked, index = [], delivered, -1
    while walked.get("head") != current.get("head") or walked.get("files") != current.get("files"):
        for order in range(index + 1, len(captures)):
            before, after = captures[order]
            if before.get("head") == walked.get("head") and before.get("files") == walked.get("files"):
                break
        else:
            return None
        index = order
        steps.append(captures[order])
        walked = captures[order][1]
    if not steps or not _changed_in_scope(
        state, workspace, trees.tree_files(workspace, receipt["commit"]), trees.content_files(current)
    ):
        return None
    chain = [delivered["head"]]
    for row in (
        line.split()
        for line in git(workspace, "rev-list", "--reverse", "--parents", delivered["head"] + ".." + current["head"])
        .decode()
        .splitlines()
    ):
        if row[1:] != [chain[-1]]:
            return None
        chain.append(row[0])
    if chain[-1] != current.get("head"):
        return None
    witnessed: set[int] = set()
    for before, after in steps:
        try:
            start, stop = chain.index(before["head"]), chain.index(after["head"])
        except ValueError:
            return None
        if stop < start:
            return None
        witnessed.update(range(start + 1, stop + 1))
    return chain[1:] if witnessed == set(range(1, len(chain))) else None


def _rebound(state: RunState, workspace, path, receipt, spec, current):
    """The committed receipt bound to a plan revised after delivery, when the revision kept the delivery,
    the delivered diff stays within the revised scope, and HEAD is still the delivered commit; else refusal."""
    try:
        files = trees.content_files(current)
        parents = {receipt["parent"], *([state["base_commit"]] if state.get("base_commit") else [])}
        same = _delivered_intact(state, workspace, receipt, spec, current) and all(
            _changed_in_scope(state, workspace, trees.tree_files(workspace, parent), files) for parent in parents
        )
    except (OSError, ValueError, KeyError, TypeError):
        same = False
    if not same:
        raise ValueError("The Git delivery plan changed; reconcile the saved receipt")
    rebound = {
        **receipt,
        "contract_hash": cast(dict, state["goal_contract"])["hash"],
        "delivered_source": current,
        "rebound_from": [*(receipt.get("rebound_from") or []), receipt.get("contract_hash")],
    }
    util.atomic_json(path, rebound)
    return rebound


def prepare(state: RunState, workspace, current):
    """Deliver once after passing evidence; True requests fresh independent validation."""
    body = (state.get("goal_contract") or {}).get("body") or {}
    spec = requirement(body)
    if spec is None:
        return False
    if not contracts.approved(state):
        raise ValueError("Git delivery needs the exact approved plan")
    if refused := delivery_refusal(
        body,
        workflow_kind=(state.get("workflow") or {}).get("kind"),
        review_only=review_only.enabled(state),
        read_only_discussion=discussion_scope.is_read_only_discussion(state),
        workflow_mode=((state.get("settings") or {}).get("workflow") or {}).get("mode"),
    ):
        raise ValueError(refused)
    if scope.snapshot(workspace, state) != current:
        raise ValueError("Source changed before Git delivery")
    path = Path(state["run_dir"]) / "git-delivery.json"
    if path.is_symlink():
        raise ValueError("Git delivery receipt must not be a symlink")
    if path.exists():
        receipt = util.read(path)
        contract_hash = cast(dict, state["goal_contract"])["hash"]
        rebound_now = receipt.get("contract_hash") != contract_hash or receipt.get("spec") != spec
        if rebound_now:
            receipt = _rebound(state, workspace, path, receipt, spec, current)
        if receipt.get("phase") != "committed":
            raise ValueError(
                f"Unconfirmed Git delivery. HEAD={current['head']}, parent={receipt.get('parent')}, "
                f"receipt={receipt.get('phase')}, tree={receipt.get('tree')}. "
                "Check git status and git log -1 before resuming delivery."
            )
        state["git_delivery"] = {"commit": receipt["commit"], "receipt_sha256": util.file_hash(path)}
        if ready(state, current):
            validation = state.get("validation") or {}
            return (
                rebound_now
                or validation.get("source_revision") != current["revision"]
                or validation.get("contract_hash", contract_hash) != contract_hash
            )
        reconciled = _recorded_follow_up(state, workspace, receipt, current)
        if reconciled is None:
            raise ValueError("Source, index or Git HEAD changed after delivery; reconcile before completion")
        redelivery = {
            "version": 1,
            "contract_hash": cast(dict, state["goal_contract"])["hash"],
            "workspace": str(Path(workspace).resolve()),
            "parent": receipt["commit"],
            "reconciled_commits": reconciled,
            "spec": spec,
            "tested_source": current,
            "state_scope": state,
            "superseded": receipt,
        }
        delivered = commit(workspace, current, spec, path, redelivery)
        state["git_delivery"] = {"commit": delivered["commit"], "receipt_sha256": util.file_hash(path)}
        return True
    local_kept = local_runner_files(state, workspace, scope.paths(state))
    reconciled = reconcile.builder_commits(state, workspace, current, git, local_only=local_kept)
    baseline = trees.tree_files(workspace, state["base_commit"])
    files = trees.content_files(current)
    if reconciled:
        commit_files = trees.delivery_files(workspace, state["base_commit"], files, local_kept)
        head_files = {
            name: value
            for name, value in trees.tree_files(workspace, current["head"]).items()
            if not util.inventory_excluded(name)
        }
        if head_files != commit_files and head_files != files:
            raise ValueError("Builder commit reconciliation requires the exact clean committed source")
    if not _changed_in_scope(state, workspace, baseline, files):
        raise ValueError("Atomic Git delivery requires changes wholly within the approved affected paths")
    intent = {
        "version": 1,
        "contract_hash": cast(dict, state["goal_contract"])["hash"],
        "workspace": str(Path(workspace).resolve()),
        "parent": state["base_commit"],
        "reconciled_commits": reconciled,
        "spec": spec,
        "tested_source": current,
        "state_scope": state,
    }
    receipt = commit(workspace, current, spec, path, intent)
    state["git_delivery"] = {"commit": receipt["commit"], "receipt_sha256": util.file_hash(path)}
    return True
