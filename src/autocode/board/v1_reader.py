"""Read-only continuity loader for saved legacy v1 runs and unified v2/v1 run discovery.

Supports reading saved legacy ``tools/`` v1 ``state.json`` records alongside clean-core v2
``RunState`` records so ``autocode status``, ``autocode runs``, ``autocode board``, and
``autocode mcp`` never break on historical runs — while refusing to mutate or resume v1 runs.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from autocode.loop.lease import is_lease_owner_alive, read_lease
from autocode.loop.plan import serialize_concerns
from autocode.loop.state import RunStatus, StateStore, inspect_changes_command

BoardBucket = Literal["needs you", "working", "settled", "unreadable"]
SchemaEra = Literal["v2", "v1_readonly", "unreadable"]


@dataclass(frozen=True, slots=True)
class UnifiedRunSummary:
    """Normalized read-only status summary for a v2 or saved-v1 run directory."""

    run_dir: str
    run_id: str
    schema_era: SchemaEra
    status: RunStatus | Literal["UNREADABLE"]
    bucket: BoardBucket
    phase: str
    mode: str
    task: str
    project_root: str
    workspace: str
    branch_name: str
    plan_revision: int = 0
    plan_review_calls: int = 0
    needs_input_kind: str | None = None
    pending_approval_token: str | None = None
    pending_questions: tuple[str, ...] = ()
    open_concerns_count: int = 0
    last_reviewed_revision: int = 0
    open_concerns: tuple[dict[str, str], ...] = ()
    completed_milestones: tuple[str, ...] = ()
    repair_round: int = 0
    verified_tree_sha256: str | None = None
    delivered_commit_sha: str | None = None
    stop_reason: str | None = None
    stop_detail: str = ""
    primary_route: str = ""
    verifier_route: str = ""
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cached_tokens: int = 0
    total_cost_usd: float | None = None
    unpriced_calls: int = 0
    worker_alive: bool = False
    updated_at: float = 0.0
    next_command: str = ""
    error: str = ""
    usage_by_role: Mapping[str, Mapping[str, int | float | None]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _bucket_for_status(status: str) -> BoardBucket:
    if status == "NEEDS_INPUT":
        return "needs you"
    if status == "RUNNING":
        return "working"
    if status in ("DONE", "STOPPED"):
        return "settled"
    return "unreadable"


def _map_v1_status(raw_status: str) -> tuple[RunStatus, str | None, str | None] | None:
    """Map actual legacy v1 ``status`` strings cleanly into the 4 public states (read-only)."""
    norm = raw_status.strip().upper()
    if norm in ("TASK_COMPLETE", "PLAN_COMPLETE", "DONE", "COMPLETE", "COMPLETED"):
        return "DONE", None, None
    if norm in ("AWAITING_GOAL_APPROVAL", "AWAITING_PLAN_APPROVAL"):
        return "NEEDS_INPUT", "plan_approval", None
    if norm in ("WAITING_FOR_USER", "AWAITING_USER_INPUT", "AWAITING_ANSWERS", "NEEDS_INPUT"):
        return "NEEDS_INPUT", "ambiguity_questions", None
    if norm.startswith("PAUSED_") or norm in ("STOPPED", "FAILED", "CANCELLED", "CANCELED", "ABORTED"):
        reason = norm.lower()
        return "STOPPED", None, reason
    if norm in (
        "RUNNING",
        "IN_PROGRESS",
        "INIT",
        "DISCOVERING",
        "PLANNING",
        "BUILDING",
        "VERIFYING",
        "STARTING",
    ):
        return "RUNNING", None, None
    return None


def _next_command_v2(
    run_dir: Path,
    *,
    status: RunStatus,
    needs_kind: str | None,
    stop_reason: str | None,
    recovery_command: str,
) -> str:
    if status == "NEEDS_INPUT":
        if needs_kind in ("plan_approval", "plan_approval_at_cap"):
            return f"autocode approve --run-dir {run_dir} --token -"
        if needs_kind == "ambiguity_questions":
            return f"autocode answer --run-dir {run_dir} --answers ..."
    if status == "DONE":
        return f"autocode pr --run-dir {run_dir}"
    if status == "STOPPED":
        if recovery_command:
            return recovery_command
        if stop_reason == "repair_cap_reached":
            return inspect_changes_command(run_dir)
        return f"autocode resume --run-dir {run_dir}"
    return f"autocode status --run-dir {run_dir}"


def _extract_v1_questions(raw: Mapping[str, Any]) -> tuple[str, ...]:
    out: list[str] = []
    for key in ("pending_questions", "questions", "open_questions"):
        val = raw.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    out.append(item.strip())
                elif isinstance(item, Mapping):
                    q_txt = str(item.get("question") or item.get("text") or item.get("prompt") or "").strip()
                    if q_txt:
                        out.append(q_txt)
    return tuple(dict.fromkeys(out))


def _unreadable_summary(rdir: Path, error: str) -> UnifiedRunSummary:
    return UnifiedRunSummary(
        run_dir=str(rdir),
        run_id=rdir.name,
        schema_era="unreadable",
        status="UNREADABLE",
        bucket="unreadable",
        phase="UNKNOWN",
        mode="unknown",
        task="",
        project_root="",
        workspace="",
        branch_name="",
        error=error,
    )


def _read_v1_summary(rdir: Path, raw: Mapping[str, Any]) -> UnifiedRunSummary:
    raw_sv = raw.get("schema_version")
    if raw_sv is not None and raw_sv != 1:
        return _unreadable_summary(rdir, f"unsupported state schema_version: {raw_sv!r}")
    raw_status_val = raw.get("status") if "status" in raw else raw.get("state")
    if not isinstance(raw_status_val, str) or not raw_status_val.strip():
        return _unreadable_summary(rdir, "unrecognized state.json (missing string status field)")
    mapped = _map_v1_status(raw_status_val)
    if mapped is None:
        return _unreadable_summary(rdir, f"unrecognized legacy v1 status: {raw_status_val!r}")
    mapped_status, needs_kind, legacy_reason = mapped
    task = str(raw.get("task") or raw.get("brief") or raw.get("goal") or raw.get("prompt") or "").strip()
    run_id = str(raw.get("run_id") or rdir.name)
    project_root = str(raw.get("project_root") or raw.get("repo_root") or raw.get("workspace") or "")
    workspace = str(raw.get("workspace") or raw.get("worktree") or project_root)
    branch = str(raw.get("branch_name") or raw.get("branch") or "")
    plan_rev = 0
    raw_rev = raw.get("plan_revision") or raw.get("goal_revision") or 0
    if isinstance(raw_rev, int) and type(raw_rev) is not bool:
        plan_rev = max(0, raw_rev)
    stop_detail = str(raw.get("stop_detail") or raw.get("pause_reason") or raw.get("error") or "")
    if not stop_detail:
        stop_detail = f"Saved legacy v1 run (status={raw_status_val}; read-only continuity)."
    updated_raw = raw.get("updated_at")
    updated_at = float(updated_raw) if isinstance(updated_raw, (int, float)) and type(updated_raw) is not bool else 0.0
    if updated_at == 0.0:
        state_file = rdir / "state.json"
        if state_file.is_file() and not state_file.is_symlink():
            updated_at = state_file.stat().st_mtime

    raw_cost = raw.get("total_cost_usd") if "total_cost_usd" in raw else raw.get("cost_usd")
    cost = float(raw_cost) if isinstance(raw_cost, (int, float)) and type(raw_cost) is not bool else None
    questions = _extract_v1_questions(raw)

    return UnifiedRunSummary(
        run_dir=str(rdir),
        run_id=run_id,
        schema_era="v1_readonly",
        status=mapped_status,
        bucket=_bucket_for_status(mapped_status),
        phase=str(raw.get("stage") or raw.get("phase") or raw_status_val),
        mode=str(raw.get("mode") or raw.get("workflow") or "legacy_v1"),
        task=task,
        project_root=project_root,
        workspace=workspace,
        branch_name=branch,
        plan_revision=plan_rev,
        needs_input_kind=needs_kind,
        pending_questions=questions,
        stop_reason=legacy_reason,
        stop_detail=stop_detail,
        total_cost_usd=cost,
        updated_at=updated_at,
        next_command=f"autocode status --run-dir {rdir}  # read-only v1 run",
    )


def load_run_summary(run_dir: Path, *, include_sensitive_tokens: bool = False) -> UnifiedRunSummary:
    """Load a read-only ``UnifiedRunSummary`` for either a v2 clean-core run or a saved legacy v1 run."""
    raw_dir = Path(run_dir)
    if raw_dir.is_symlink():
        return _unreadable_summary(raw_dir, f"refusing symlinked run directory: {raw_dir}")
    rdir = raw_dir.resolve()
    state_path = rdir / "state.json"
    if state_path.is_symlink():
        return _unreadable_summary(rdir, f"refusing symlinked state.json in {rdir}")
    if not state_path.is_file():
        return _unreadable_summary(rdir, f"state.json not found in {rdir}")
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return _unreadable_summary(rdir, f"failed to parse state.json: {error}")
    if not isinstance(raw, Mapping):
        return _unreadable_summary(rdir, "state.json root is not a JSON object")

    schema_version = raw.get("schema_version")
    if schema_version != 2:
        return _read_v1_summary(rdir, raw)

    try:
        st = StateStore(rdir).load()
    except Exception as error:  # noqa: BLE001
        return _unreadable_summary(rdir, f"failed to decode v2 state.json: {error}")

    lease = read_lease(rdir)
    worker_alive = bool(lease is not None and is_lease_owner_alive(lease))
    in_tok = sum(u.input_tokens for u in st.usage_by_role.values())
    out_tok = sum(u.output_tokens for u in st.usage_by_role.values())
    cache_tok = sum(u.cached_tokens for u in st.usage_by_role.values())
    costs = [u.cost_usd for u in st.usage_by_role.values() if u.cost_usd is not None]
    unpriced = sum(u.unpriced_calls for u in st.usage_by_role.values())
    total_cost = round(sum(costs), 6) if costs and not unpriced else None
    primary = f"{st.primary_backend}/{st.primary_model}" if st.primary_backend else ""
    verifier = f"{st.verifier_backend}/{st.verifier_model}" if st.verifier_backend else ""
    return UnifiedRunSummary(
        run_dir=str(rdir),
        run_id=st.run_id,
        schema_era="v2",
        status=st.status,
        bucket=_bucket_for_status(st.status),
        phase=st.phase,
        mode=st.mode,
        task=st.task,
        project_root=st.project_root,
        workspace=st.workspace,
        branch_name=st.branch_name,
        plan_revision=st.plan_revision,
        plan_review_calls=st.plan_review_calls,
        needs_input_kind=st.needs_input_kind,
        pending_approval_token=st.pending_approval_token if include_sensitive_tokens else None,
        pending_questions=st.pending_questions,
        open_concerns_count=len(st.open_review_concerns),
        last_reviewed_revision=st.last_reviewed_revision,
        open_concerns=tuple(serialize_concerns(st.open_review_concerns)),
        completed_milestones=st.completed_milestones,
        repair_round=st.repair_round,
        verified_tree_sha256=st.verified_tree_sha256,
        delivered_commit_sha=st.delivered_commit_sha,
        stop_reason=st.stop_reason,
        stop_detail=st.stop_detail,
        primary_route=primary,
        verifier_route=verifier,
        total_input_tokens=in_tok,
        total_output_tokens=out_tok,
        total_cached_tokens=cache_tok,
        total_cost_usd=total_cost,
        unpriced_calls=unpriced,
        worker_alive=worker_alive,
        updated_at=st.updated_at or state_path.stat().st_mtime,
        next_command=_next_command_v2(
            rdir,
            status=st.status,
            needs_kind=st.needs_input_kind,
            stop_reason=st.stop_reason,
            recovery_command=st.recovery_command,
        ),
        usage_by_role={r: u.to_dict() for r, u in st.usage_by_role.items()},
    )


def _is_safe_real_dir(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_dir()
    except OSError:
        return False


def _has_real_state_file(path: Path) -> bool:
    try:
        st = path / "state.json"
        return not path.is_symlink() and not st.is_symlink() and st.is_file()
    except OSError:
        return False


def discover_run_dirs(roots: Sequence[Path]) -> list[Path]:
    """Find run directories containing non-symlink ``state.json`` without crossing symlinks or aborting on EACCES."""
    found: set[Path] = set()
    for raw_root in roots:
        cand_root = Path(raw_root)
        if not _is_safe_real_dir(cand_root):
            continue
        root = cand_root.resolve()
        if _has_real_state_file(root):
            found.add(root)
        scan_dirs: list[Path] = [root]
        dot_auto = root / ".autocode"
        if _is_safe_real_dir(dot_auto):
            dot_runs = dot_auto / "runs"
            if _is_safe_real_dir(dot_runs):
                scan_dirs.append(dot_runs)
        plain_runs = root / "runs"
        if _is_safe_real_dir(plain_runs):
            scan_dirs.append(plain_runs)
        for sub in scan_dirs:
            try:
                children = sorted(sub.iterdir())
            except OSError:
                continue
            for child in children:
                if _is_safe_real_dir(child) and _has_real_state_file(child):
                    found.add(child.resolve())
    return sorted(found)


def list_runs(roots: Sequence[Path]) -> list[UnifiedRunSummary]:
    """Load and sort all discovered runs (needs you -> working -> settled -> unreadable, newest first)."""
    bucket_rank: dict[BoardBucket, int] = {"needs you": 0, "working": 1, "settled": 2, "unreadable": 3}
    rows = [load_run_summary(d) for d in discover_run_dirs(roots)]
    rows.sort(key=lambda r: (bucket_rank[r.bucket], -r.updated_at, r.run_id))
    return rows
