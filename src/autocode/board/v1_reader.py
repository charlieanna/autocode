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
from autocode.loop.state import RunStatus, StateStore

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


def _map_v1_status(raw_status: str) -> tuple[RunStatus, str | None, str | None]:
    """Map legacy v1 ``status`` strings cleanly into the 4 public states (read-only)."""
    norm = raw_status.strip().upper()
    if norm in ("TASK_COMPLETE", "PLAN_COMPLETE", "DONE", "COMPLETE", "COMPLETED"):
        return "DONE", None, None
    if norm in ("AWAITING_GOAL_APPROVAL", "AWAITING_PLAN_APPROVAL"):
        return "NEEDS_INPUT", "plan_approval", None
    if norm in ("AWAITING_USER_INPUT", "AWAITING_ANSWERS", "NEEDS_INPUT"):
        return "NEEDS_INPUT", "ambiguity_questions", None
    if norm.startswith("PAUSED_") or norm in ("STOPPED", "FAILED", "CANCELLED", "CANCELED", "ABORTED"):
        reason = norm.lower()
        return "STOPPED", None, reason
    if norm in ("RUNNING", "IN_PROGRESS", "INIT", "PLANNING", "BUILDING", "VERIFYING", "STARTING"):
        return "RUNNING", None, None
    return "STOPPED", None, f"legacy_{norm.lower() or 'unknown'}"


def _next_command_v2(
    run_dir: Path,
    *,
    status: RunStatus,
    needs_kind: str | None,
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
        return recovery_command or f"autocode resume --run-dir {run_dir}"
    return f"autocode status --run-dir {run_dir}"


def _read_v1_summary(rdir: Path, raw: Mapping[str, Any]) -> UnifiedRunSummary:
    raw_status = str(raw.get("status") or raw.get("state") or "STOPPED")
    mapped_status, needs_kind, legacy_reason = _map_v1_status(raw_status)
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
    if not stop_detail and raw_status:
        stop_detail = f"Saved legacy v1 run (status={raw_status}; read-only continuity)."
    updated_raw = raw.get("updated_at")
    updated_at = float(updated_raw) if isinstance(updated_raw, (int, float)) and type(updated_raw) is not bool else 0.0
    if updated_at == 0.0:
        state_file = rdir / "state.json"
        if state_file.is_file():
            updated_at = state_file.stat().st_mtime

    raw_cost = raw.get("total_cost_usd") if "total_cost_usd" in raw else raw.get("cost_usd")
    cost = float(raw_cost) if isinstance(raw_cost, (int, float)) and type(raw_cost) is not bool else None

    return UnifiedRunSummary(
        run_dir=str(rdir),
        run_id=run_id,
        schema_era="v1_readonly",
        status=mapped_status,
        bucket=_bucket_for_status(mapped_status),
        phase=str(raw.get("stage") or raw.get("phase") or raw_status),
        mode=str(raw.get("mode") or raw.get("workflow") or "legacy_v1"),
        task=task,
        project_root=project_root,
        workspace=workspace,
        branch_name=branch,
        plan_revision=plan_rev,
        needs_input_kind=needs_kind,
        stop_reason=legacy_reason,
        stop_detail=stop_detail,
        total_cost_usd=cost,
        updated_at=updated_at,
        next_command=f"autocode status --run-dir {rdir}  # read-only v1 run",
    )


def load_run_summary(run_dir: Path) -> UnifiedRunSummary:
    """Load a read-only ``UnifiedRunSummary`` for either a v2 clean-core run or a saved legacy v1 run."""
    rdir = Path(run_dir).resolve()
    state_path = rdir / "state.json"
    if not state_path.is_file():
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
            error=f"state.json not found in {rdir}",
        )
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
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
            error=f"failed to parse state.json: {error}",
        )
    if not isinstance(raw, Mapping):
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
            error="state.json root is not a JSON object",
        )

    schema_version = raw.get("schema_version")
    if schema_version != 2:
        return _read_v1_summary(rdir, raw)

    try:
        st = StateStore(rdir).load()
    except Exception as error:  # noqa: BLE001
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
            error=f"failed to decode v2 state.json: {error}",
        )

    lease = read_lease(rdir)
    worker_alive = bool(lease is not None and is_lease_owner_alive(lease))
    in_tok = sum(u.input_tokens for u in st.usage_by_role.values())
    out_tok = sum(u.output_tokens for u in st.usage_by_role.values())
    cache_tok = sum(u.cached_tokens for u in st.usage_by_role.values())
    costs = [u.cost_usd for u in st.usage_by_role.values() if u.cost_usd is not None]
    total_cost = round(sum(costs), 6) if costs else None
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
        pending_approval_token=st.pending_approval_token,
        pending_questions=st.pending_questions,
        open_concerns_count=len(st.open_review_concerns),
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
        worker_alive=worker_alive,
        updated_at=st.updated_at or state_path.stat().st_mtime,
        next_command=_next_command_v2(
            rdir,
            status=st.status,
            needs_kind=st.needs_input_kind,
            recovery_command=st.recovery_command,
        ),
        usage_by_role={r: u.to_dict() for r, u in st.usage_by_role.items()},
    )


def discover_run_dirs(roots: Sequence[Path]) -> list[Path]:
    """Find run directories containing ``state.json`` under standard ``.autocode/runs`` or direct roots."""
    found: set[Path] = set()
    for raw_root in roots:
        root = Path(raw_root).resolve()
        if not root.is_dir():
            continue
        if (root / "state.json").is_file():
            found.add(root)
        for sub in (root / ".autocode" / "runs", root / "runs", root):
            if not sub.is_dir():
                continue
            for child in sorted(sub.iterdir()):
                if child.is_dir() and not child.is_symlink() and (child / "state.json").is_file():
                    found.add(child.resolve())
    return sorted(found)


def list_runs(roots: Sequence[Path]) -> list[UnifiedRunSummary]:
    """Load and sort all discovered runs (needs you -> working -> settled -> unreadable, newest first)."""
    bucket_rank: dict[BoardBucket, int] = {"needs you": 0, "working": 1, "settled": 2, "unreadable": 3}
    rows = [load_run_summary(d) for d in discover_run_dirs(roots)]
    rows.sort(key=lambda r: (bucket_rank[r.bucket], -r.updated_at, r.run_id))
    return rows
