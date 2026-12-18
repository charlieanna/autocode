"""The runner-written and prior-turn documents a run recorded, and which still hold what it wrote.

Shared by the package-write check (autocode_package_writes, #711), follow-up turn handoff
(autocode_follow_up), atomic Git delivery / completion checks (autocode_git_delivery,
autocode_git_reconcile) and task-worktree / PR / project delivery (autocode_worktrees,
autocode_pull_request, autocode_project_delivery): an authenticated runner report or prior-turn
document whose exact content, unlinked regular-file type (never a symlink, hardlink or symlinked
parent) and file mode are unchanged is kept local on disk and excluded from delivery commits
unless the follow-up plan explicitly approves its path. A recorded file whose bytes, file type
or mode changed (or any file without verified provenance) stays refused. Files an earlier,
finished turn recorded by path only are not authenticated here (autocode_package_writes's
``_by_path``).

State read: ``review``, ``design_review``, ``design_check``, ``turns[].previous.review_artifacts``,
``stages``, ``contract_history``, ``goal_contract``, ``user_events``, ``validation``,
``validation_archive``, and ``run_dir``.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contracts
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_first_suite as first_suite
    from . import autocode_project_kinds as project_kinds
    from . import autocode_source_scope as source_scope
    from . import autocode_source_snapshot as source_snapshot
    from . import autocode_util as util
    from . import autocode_workflows as workflows
except ImportError:
    import autocode_contract_identity as contracts
    import autocode_discussion_scope as discussion_scope
    import autocode_first_suite as first_suite
    import autocode_project_kinds as project_kinds
    import autocode_source_scope as source_scope
    import autocode_source_snapshot as source_snapshot
    import autocode_util as util
    import autocode_workflows as workflows

# Runner-written files whose content the run recorded: (state key, path field, hash field).
# Each stays a non-executable, single-link regular file matching its pinned sha256.
REPORTS = (
    ("review", "report_path", "report_sha256"),
    ("design_review", "report_path", "report_sha256"),
    ("design_check", "blockers", "blockers_sha256"),
)
_HEX = frozenset("0123456789abcdef")


def _canonical_path(path: object) -> str | None:
    if not isinstance(path, str) or not path.strip():
        return None
    try:
        normalized = source_snapshot.literal_paths([path])
    except ValueError:
        return None
    return normalized[0] if normalized == [path] else None


def _valid_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in _HEX for char in value)


def _valid_mode(value: object) -> bool:
    return type(value) is int and 0 <= value <= 0o7777


def _in_scope(path: str, roots) -> bool:
    return any(path == root or path.startswith(root + "/") for root in roots)


def _inspect_regular_file(workspace, path: str) -> tuple[str, int] | None:
    """Return ``(sha256, POSIX permission mode)`` for an ordinary regular file inside ``workspace``, or None.

    Refuses symlinks, hardlinks (``st_nlink != 1``), symlinked parent directories, directories,
    FIFOs and any non-regular path. Reads bytes and stat metadata from the same ``O_NOFOLLOW`` fd.
    """
    canonical = _canonical_path(path)
    if canonical is None:
        return None
    root = Path(workspace)
    if source_snapshot.symlinked_parent(root, canonical):
        return None
    target = root / canonical
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError:
        return None
    try:
        stream = os.fdopen(fd, "rb")
    except OSError:
        os.close(fd)
        return None
    try:
        with stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            return digest.hexdigest(), stat.S_IMODE(info.st_mode)
    except OSError:
        return None


def _matched_artifact(workspace, path: str, expected_sha: str, expected_mode: int | None) -> dict | None:
    """Return the authenticated artifact record when ``path`` matches on disk, else None."""
    inspected = _inspect_regular_file(workspace, path)
    if inspected is None:
        return None
    actual_sha, actual_mode = inspected
    if actual_sha != expected_sha:
        return None
    if expected_mode is not None:
        if actual_mode != expected_mode:
            return None
    elif actual_mode & 0o111:
        return None
    return {"path": path, "sha256": actual_sha, "mode": actual_mode, "kind": "file"}


def _pinned_spec(row: object, path_field: str, hash_field: str) -> tuple[str, str] | None:
    if not isinstance(row, dict):
        return None
    path = _canonical_path(row.get(path_field))
    saved = row.get(hash_field)
    if not (path and _valid_sha256(saved)):
        return None
    return path, cast(str, saved)


def _load_snapshot(ref: object, raw_run_dir: Path, resolved_run_dir: Path) -> dict | None:
    """Read an authentic runner-captured snapshot JSON inside ``run_dir``, refusing symlinks and tampering."""
    if not isinstance(ref, str) or not ref:
        return None
    path = Path(ref)
    rel = None
    for root in (resolved_run_dir, raw_run_dir):
        try:
            rel = path.relative_to(root)
            break
        except ValueError:
            continue
    if rel is None or ".." in rel.parts or source_snapshot.symlinked_parent(resolved_run_dir, rel):
        return None
    target = resolved_run_dir / rel
    try:
        if (
            target.is_symlink()
            or not target.is_file()
            or not target.resolve(strict=True).is_relative_to(resolved_run_dir)
        ):
            return None
        snapshot = util.read(target)
    except (OSError, ValueError):
        return None
    if (
        not isinstance(snapshot, dict)
        or not isinstance(snapshot.get("head"), str)
        or not isinstance(snapshot.get("files"), dict)
        or snapshot.get("revision") != util.digest({"head": snapshot["head"], "files": snapshot["files"]})
    ):
        return None
    return snapshot


def _validated_turn_snapshots(state: RunState) -> tuple[dict, dict, list[str], dict[str, str]] | None:
    """Return ``(before, completed, approved_paths, provenance)`` for a completed, approved, validated turn, or None."""
    if not contracts.approved(state):
        return None
    approved_paths = source_scope.paths(state)
    run_dir = state.get("run_dir")
    if not approved_paths or not isinstance(run_dir, str) or not run_dir:
        return None
    contract = cast(dict, state["goal_contract"])
    validation = state.get("validation")
    if (
        not isinstance(validation, dict)
        or validation.get("verdict") != "PASS"
        or not isinstance(validation.get("source_revision"), str)
        or not validation["source_revision"]
        or validation.get("contract_hash") != contract.get("hash")
    ):
        return None
    turns = state.get("turns") or []
    start = turns[-1].get("stage_index") if turns else 0
    if not isinstance(start, int):
        return None
    stages = [row for row in (state.get("stages") or [])[start:] if isinstance(row, dict)]
    raw_run_dir = Path(run_dir)
    try:
        resolved_run_dir = raw_run_dir.resolve(strict=True)
    except OSError:
        return None
    first_ref = next((row.get("before_ref") for row in stages if row.get("before_ref")), None)
    before = _load_snapshot(first_ref, raw_run_dir, resolved_run_dir)
    if before is None or not isinstance(first_ref, str):
        return None
    validated_rev = validation["source_revision"]
    completed = None
    completed_ref = None
    for row in reversed(stages):
        if (
            row.get("exit_code") != 0
            or any(row.get(flag) for flag in ("rejected", "abandoned", "timed_out"))
            or row.get("contract_hash") != contract.get("hash")
        ):
            continue
        after_ref = row.get("after_ref")
        candidate = _load_snapshot(after_ref, raw_run_dir, resolved_run_dir)
        if candidate is not None and candidate.get("revision") == validated_rev and isinstance(after_ref, str):
            completed = candidate
            completed_ref = after_ref
            break
    if completed is None or completed_ref is None:
        return None
    provenance = {
        "source": "validated_turn",
        "contract_hash": cast(str, contract["hash"]),
        "source_revision": validated_rev,
        "before_ref": first_ref,
        "after_ref": completed_ref,
    }
    return before, completed, approved_paths, provenance


def _turn_document(workflow: str, path: str, identity: str) -> bool:
    """Keep review outputs, proposed designs and discussion notes separate from code and tests."""
    if workflow == "review":
        return True
    if identity.startswith("executable:") or project_kinds.is_test_path(path):
        return False
    markdown = path.lower().endswith(".md")
    if workflow == "design":
        return markdown and Path(path).name.lower() != "readme.md"
    return workflow == "discuss" and (markdown or first_suite.data_file(path) and not first_suite.manifest(path))


def capture_review_artifacts(state: RunState, workspace) -> list[dict]:
    """Authenticate regular-file documents produced by the finished turn now handing off.

    Called by ``autocode_follow_up.accept`` while ``state`` is ``TASK_COMPLETE``. Captures exact
    content digest, POSIX permission mode, regular-file kind and verifiable provenance so later
    turns can keep unchanged prior documents local on disk and exclude them from delivery
    commits unless explicitly approved. Never authenticates symlinks, hardlinks, symlinked
    parents, unapproved paths or files without provenance.
    """
    if state.get("status") != "TASK_COMPLETE":
        return []
    kind = workflows.kind(state)
    captured: dict[str, dict] = {}
    if kind == "review":
        if (spec := _pinned_spec(state.get("review"), "report_path", "report_sha256")) and (
            pinned := _matched_artifact(workspace, spec[0], spec[1], None)
        ):
            captured[pinned["path"]] = {**pinned, "provenance": {"source": "review"}}
    elif kind == "design":
        design = state.get("design_review")
        if (
            isinstance(design, dict)
            and design.get("mode") == "review"
            and (spec := _pinned_spec(design, "report_path", "report_sha256"))
            and (pinned := _matched_artifact(workspace, spec[0], spec[1], None))
        ):
            captured[pinned["path"]] = {**pinned, "provenance": {"source": "design_review"}}
    if isinstance(kind, str) and kind in workflows.NON_BUILD_WORKFLOWS:
        snaps = _validated_turn_snapshots(state)
        if snaps is not None:
            before, completed, approved_paths, provenance = snaps
            # Only the finished turn sees all its own clarifications without later requests.
            requested = (
                discussion_scope.requested_files(discussion_scope.user_texts(state)) if kind == "discuss" else None
            )
            for path, identity in sorted(completed["files"].items()):
                if (
                    before["files"].get(path) == identity
                    or util.inventory_excluded(path)
                    or not isinstance(identity, str)
                    or not _in_scope(path, approved_paths)
                    or (requested is not None and path not in requested)
                    or not _turn_document(kind, path, identity)
                ):
                    continue
                is_exec = identity.startswith("executable:")
                expected_sha = identity.removeprefix("executable:")
                if not _valid_sha256(expected_sha):
                    continue
                inspected = _inspect_regular_file(workspace, path)
                if inspected is None:
                    continue
                actual_sha, actual_mode = inspected
                if actual_sha == expected_sha and bool(actual_mode & 0o111) == is_exec:
                    captured[path] = {
                        "path": path,
                        "sha256": actual_sha,
                        "mode": actual_mode,
                        "kind": "file",
                        "provenance": dict(provenance),
                    }
    return [captured[path] for path in sorted(captured)]


def _verified_turn_entries(state: RunState) -> dict[str, tuple[str, int]]:
    """Re-verify prior turns' recorded documents against runner provenance in ``state``."""
    entries: dict[str, tuple[str, int]] = {}
    turns = state.get("turns") or []
    if not isinstance(turns, list):
        return entries
    stages = state.get("stages") or []
    all_contracts = [
        row for row in [*(state.get("contract_history") or []), state.get("goal_contract")] if isinstance(row, dict)
    ]
    all_validations = [
        row
        for row in [
            state.get("validation"),
            *(entry.get("validation") for entry in (state.get("validation_archive") or []) if isinstance(entry, dict)),
        ]
        if isinstance(row, dict)
    ]
    run_dir = state.get("run_dir")
    raw_run_dir = Path(run_dir) if isinstance(run_dir, str) and run_dir else None
    resolved_run_dir: Path | None = None
    if raw_run_dir is not None:
        try:
            resolved_run_dir = raw_run_dir.resolve(strict=True)
        except OSError:
            resolved_run_dir = None

    for turn_index, turn in enumerate(turns):
        if not isinstance(turn, dict):
            continue
        previous = turn.get("previous")
        if not isinstance(previous, dict):
            continue
        workflow = previous.get("workflow")
        if (
            not isinstance(workflow, str)
            or workflow not in workflows.NON_BUILD_WORKFLOWS
            or previous.get("status") != "TASK_COMPLETE"
        ):
            continue
        artifacts = previous.get("review_artifacts")
        if not isinstance(artifacts, list):
            continue
        prior_turn = turns[turn_index - 1] if turn_index > 0 else None
        stage_start = prior_turn.get("stage_index") if isinstance(prior_turn, dict) else 0
        stage_end = turn.get("stage_index")
        turn_stages = (
            [row for row in stages[stage_start:stage_end] if isinstance(row, dict)]
            if isinstance(stages, list)
            and isinstance(stage_start, int)
            and isinstance(stage_end, int)
            and 0 <= stage_start <= stage_end <= len(stages)
            else []
        )
        first_before_ref = next((row.get("before_ref") for row in turn_stages if row.get("before_ref")), None)

        for item in artifacts:
            if not isinstance(item, dict) or item.get("kind") != "file":
                continue
            path = _canonical_path(item.get("path"))
            saved = item.get("sha256")
            saved_mode = item.get("mode")
            prov = item.get("provenance")
            if not (path and _valid_sha256(saved) and _valid_mode(saved_mode) and isinstance(prov, dict)):
                continue
            source = prov.get("source")
            if source in ("review", "design_review"):
                expected_workflow = "review" if source == "review" else "design"
                row = state.get(source)
                if (
                    workflow == expected_workflow
                    and (source != "design_review" or (isinstance(row, dict) and row.get("mode") == "review"))
                    and _pinned_spec(row, "report_path", "report_sha256") == (path, saved)
                ):
                    entries[path] = (cast(str, saved), cast(int, saved_mode))
            elif source == "validated_turn":
                if raw_run_dir is None or resolved_run_dir is None or not turn_stages:
                    continue
                contract_hash = prov.get("contract_hash")
                source_revision = prov.get("source_revision")
                before_ref = prov.get("before_ref")
                after_ref = prov.get("after_ref")
                if not (
                    isinstance(contract_hash, str)
                    and contract_hash
                    and isinstance(source_revision, str)
                    and source_revision
                    and isinstance(before_ref, str)
                    and before_ref == first_before_ref
                    and isinstance(after_ref, str)
                    and after_ref
                ):
                    continue
                approved_contract = next(
                    (
                        c
                        for c in all_contracts
                        if c.get("hash") == contract_hash and contracts.historical_approval(state, c) is not None
                    ),
                    None,
                )
                if approved_contract is None:
                    continue
                try:
                    approved_paths = source_scope.declared_paths(approved_contract["body"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not _in_scope(path, approved_paths):
                    continue
                if not any(
                    v.get("verdict") == "PASS"
                    and v.get("contract_hash") == contract_hash
                    and v.get("source_revision") == source_revision
                    for v in all_validations
                ):
                    continue
                if not any(
                    row.get("exit_code") == 0
                    and not any(row.get(flag) for flag in ("rejected", "abandoned", "timed_out"))
                    and row.get("contract_hash") == contract_hash
                    and row.get("after_ref") == after_ref
                    for row in turn_stages
                ):
                    continue
                before = _load_snapshot(before_ref, raw_run_dir, resolved_run_dir)
                completed = _load_snapshot(after_ref, raw_run_dir, resolved_run_dir)
                if before is None or completed is None or completed.get("revision") != source_revision:
                    continue
                expected_identity = ("executable:" if cast(int, saved_mode) & 0o111 else "") + cast(str, saved)
                if (
                    before["files"].get(path) != expected_identity
                    and completed["files"].get(path) == expected_identity
                    and not util.inventory_excluded(path)
                    and _turn_document(workflow, path, expected_identity)
                ):
                    entries[path] = (cast(str, saved), cast(int, saved_mode))
    return entries


def runner_files(state: RunState, workspace) -> tuple[set[str], set[str]]:
    """(authenticated runner/prior-turn files recorded for this run, those still intact on disk)."""
    # Historical turns come before current-turn runner reports so a newer report at the same path wins,
    # while a legacy report carried with an identical digest retains its exact recorded file mode.
    entries: dict[str, tuple[str, int | None]] = dict(_verified_turn_entries(state))
    for key, path_field, hash_field in REPORTS:
        if spec := _pinned_spec(state.get(key), path_field, hash_field):
            path, saved = spec
            existing = entries.get(path)
            entries[path] = (saved, existing[1] if existing is not None and existing[0] == saved else None)
    recorded, unchanged = set(), set()
    for path, (expected_sha, expected_mode) in entries.items():
        recorded.add(path)
        if _matched_artifact(workspace, path, expected_sha, expected_mode) is not None:
            unchanged.add(path)
    return recorded, unchanged


def local_only(state: RunState, workspace, approved_paths) -> set[str]:
    """Authenticated unchanged runner/prior-turn files outside ``approved_paths`` to keep local."""
    _, unchanged = runner_files(state, workspace)
    return {name for name in unchanged if not _in_scope(name, approved_paths)}
