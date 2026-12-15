"""4-state durable RunState and single atomic transition owner (``StateStore``).

Replaces legacy ``tools/autocode_run_state.py`` (260 keys, 126 ``PAUSED_*`` literals) with:
- Exactly 4 public states: ``RUNNING``, ``NEEDS_INPUT``, ``DONE``, ``STOPPED``.
- Strict monotonic invariants: ``plan_review_calls`` never decreases and never exceeds ``2``.
- Zero AutoCode machinery pauses: ``NEEDS_INPUT`` is restricted to genuine human product
  ambiguity questions or exact-token plan approvals (including cap-surfaced review notes).
- Atomic ``state.json`` writes guarded by active ``WorkerLease`` fencing plus an append-only
  ``events.jsonl`` audit trail and full multi-vendor token/cost tracking.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import shlex
import tempfile
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from autocode.providers import redact_secrets

from .lease import WorkerLease, run_dir_lock, verify_lease
from .plan import MAX_PLAN_REVIEW_CALLS, ReviewConcern, deserialize_concerns, serialize_concerns

RunStatus = Literal["RUNNING", "NEEDS_INPUT", "DONE", "STOPPED"]
RunMode = Literal["unattended", "plan_only", "verify_plan"]
RunPhase = Literal[
    "INIT",
    "PLANNING",
    "AWAITING_INPUT",
    "AWAITING_APPROVAL",
    "BUILDING",
    "VERIFYING",
    "COMPLETE",
    "STOPPED",
]
NeedsInputKind = Literal["ambiguity_questions", "plan_approval", "plan_approval_at_cap"]
StopReason = Literal[
    "quota_exhausted",
    "auth_failed",
    "repair_cap_reached",
    "budget_exceeded",
    "user_stopped",
    "worktree_error",
    "provider_error",
    "environment_error",
]

PUBLIC_STATES: frozenset[str] = frozenset({"RUNNING", "NEEDS_INPUT", "DONE", "STOPPED"})
MAX_REPAIR_ROUNDS = 3


class StateTransitionError(ValueError):
    """Raised when a state update violates a clean-core loop invariant."""


@dataclass(frozen=True, slots=True)
class RoleUsage:
    """Cumulative multi-vendor usage counters for one role across a run."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None
    unpriced_calls: int = 0

    def add(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        cost_usd: float | None = None,
    ) -> RoleUsage:
        next_cost: float | None = self.cost_usd
        unpriced = cost_usd is None or type(cost_usd) is bool or not math.isfinite(cost_usd) or cost_usd < 0
        if not unpriced and cost_usd is not None:
            next_cost = cost_usd if next_cost is None else round(next_cost + cost_usd, 6)
        return RoleUsage(
            calls=self.calls + 1,
            input_tokens=self.input_tokens + max(0, input_tokens),
            output_tokens=self.output_tokens + max(0, output_tokens),
            cached_tokens=self.cached_tokens + max(0, cached_tokens),
            cost_usd=next_cost,
            unpriced_calls=self.unpriced_calls + int(unpriced),
        )

    def to_dict(self) -> dict[str, int | float | None]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "cost_usd": self.cost_usd,
            "unpriced_calls": self.unpriced_calls,
        }


@dataclass(frozen=True, slots=True)
class RunState:
    """Slim, strictly typed durable state for one clean-core AutoCode run."""

    schema_version: int
    run_id: str
    task: str
    status: RunStatus
    phase: RunPhase
    mode: RunMode
    project_root: str
    workspace: str
    branch_name: str
    base_commit: str
    base_patch_sha256: str | None = None
    plan_revision: int = 0
    plan_review_calls: int = 0
    last_reviewed_revision: int = 0
    pending_plan_feedback: str = ""
    pending_approval_token: str | None = None
    approved_plan_token: str | None = None
    needs_input_kind: NeedsInputKind | None = None
    pending_questions: tuple[str, ...] = ()
    open_review_concerns: tuple[ReviewConcern, ...] = ()
    milestone_index: int = 0
    completed_milestones: tuple[str, ...] = ()
    repair_round: int = 0
    max_repair_rounds: int = 2
    pending_repair_feedback: str = ""
    verified_tree_sha256: str | None = None
    stopped_tree_sha256: str | None = None
    delivered_commit_sha: str | None = None
    stop_reason: StopReason | None = None
    stop_detail: str = ""
    recovery_command: str = ""
    primary_backend: str = ""
    primary_model: str = ""
    primary_effort: str = ""
    verifier_backend: str = ""
    verifier_model: str = ""
    verifier_effort: str = ""
    max_cost_usd: float | None = None
    spent_backends: tuple[str, ...] = ()
    dead_accounts: tuple[str, ...] = ()
    usage_by_role: Mapping[str, RoleUsage] = field(default_factory=dict)
    lease_epoch: int = 0
    created_at: float = 0.0
    updated_at: float = 0.0

    def validate(self, previous: RunState | None = None) -> None:
        if self.status not in PUBLIC_STATES:
            raise StateTransitionError(f"illegal public run status: {self.status!r}")
        if self.plan_review_calls < 0 or self.plan_review_calls > MAX_PLAN_REVIEW_CALLS:
            raise StateTransitionError(
                f"plan_review_calls={self.plan_review_calls} exceeds hard ceiling {MAX_PLAN_REVIEW_CALLS}"
            )
        if self.max_repair_rounds < 0 or self.max_repair_rounds > MAX_REPAIR_ROUNDS:
            raise StateTransitionError(f"max_repair_rounds must be in 0..{MAX_REPAIR_ROUNDS}")
        if self.status == "NEEDS_INPUT" and self.needs_input_kind is None:
            raise StateTransitionError("NEEDS_INPUT status requires an explicit needs_input_kind")
        if self.status == "STOPPED" and self.stop_reason is None:
            raise StateTransitionError("STOPPED status requires a structured stop_reason")
        if self.status == "DONE":
            if self.mode == "plan_only" and not self.approved_plan_token:
                raise StateTransitionError("plan_only DONE requires approved_plan_token")
            if self.mode != "plan_only" and not self.verified_tree_sha256:
                raise StateTransitionError(f"{self.mode} DONE requires verified_tree_sha256")
        if previous is not None:
            if previous.status == "DONE" and self.status != "DONE":
                raise StateTransitionError(f"completed DONE run cannot transition to {self.status!r}")
            if self.plan_review_calls < previous.plan_review_calls:
                raise StateTransitionError(
                    f"plan_review_calls cannot decrease or reset ({previous.plan_review_calls} -> {self.plan_review_calls})"
                )
            if self.lease_epoch < previous.lease_epoch:
                raise StateTransitionError(
                    f"lease_epoch cannot decrease ({previous.lease_epoch} -> {self.lease_epoch})"
                )

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["open_review_concerns"] = serialize_concerns(self.open_review_concerns)
        raw["usage_by_role"] = {role: u.to_dict() for role, u in self.usage_by_role.items()}
        return raw


def inspect_changes_command(run_dir: Path) -> str:
    return shlex.join(["autocode", "agent-step", "changes", "--run-dir", str(run_dir)])


def state_from_dict(data: Mapping[str, Any]) -> RunState:
    raw_usage = data.get("usage_by_role") or {}
    usage_map: dict[str, RoleUsage] = {}
    if isinstance(raw_usage, Mapping):
        for role, stats in raw_usage.items():
            if isinstance(stats, Mapping):
                raw_cost = stats.get("cost_usd")
                cost = float(raw_cost) if isinstance(raw_cost, (int, float)) and type(raw_cost) is not bool else None
                if cost is not None and (not math.isfinite(cost) or cost < 0):
                    cost = None
                usage_map[str(role)] = RoleUsage(
                    calls=int(stats.get("calls") or 0),
                    input_tokens=int(stats.get("input_tokens") or 0),
                    output_tokens=int(stats.get("output_tokens") or 0),
                    cached_tokens=int(stats.get("cached_tokens") or 0),
                    cost_usd=cost,
                    unpriced_calls=int(stats.get("unpriced_calls") or 0)
                    if cost is not None
                    else int(stats.get("calls") or 0),
                )
    raw_concerns = data.get("open_review_concerns") or ()
    concerns = deserialize_concerns(raw_concerns) if isinstance(raw_concerns, list) else ()
    raw_max_repairs = data.get("max_repair_rounds")
    max_repair_rounds = 2 if raw_max_repairs is None else int(raw_max_repairs)
    raw_max_cost = data.get("max_cost_usd")
    parsed_cost = (
        float(raw_max_cost) if isinstance(raw_max_cost, (int, float)) and type(raw_max_cost) is not bool else None
    )
    max_cost = None if (parsed_cost is not None and parsed_cost == 0.0) else parsed_cost
    return RunState(
        schema_version=int(data.get("schema_version") or 2),
        run_id=str(data["run_id"]),
        task=str(data["task"]),
        status=data["status"],
        phase=data["phase"],
        mode=data["mode"],
        project_root=str(data["project_root"]),
        workspace=str(data["workspace"]),
        branch_name=str(data["branch_name"]),
        base_commit=str(data["base_commit"]),
        base_patch_sha256=str(data["base_patch_sha256"]) if data.get("base_patch_sha256") else None,
        plan_revision=int(data.get("plan_revision") or 0),
        plan_review_calls=int(data.get("plan_review_calls") or 0),
        last_reviewed_revision=int(data.get("last_reviewed_revision") or 0),
        pending_plan_feedback=str(data.get("pending_plan_feedback") or ""),
        pending_approval_token=str(data["pending_approval_token"]) if data.get("pending_approval_token") else None,
        approved_plan_token=str(data["approved_plan_token"]) if data.get("approved_plan_token") else None,
        needs_input_kind=data.get("needs_input_kind"),
        pending_questions=tuple(str(q) for q in (data.get("pending_questions") or ())),
        open_review_concerns=concerns,
        milestone_index=int(data.get("milestone_index") or 0),
        completed_milestones=tuple(str(m) for m in (data.get("completed_milestones") or ())),
        repair_round=int(data.get("repair_round") or 0),
        max_repair_rounds=max_repair_rounds,
        pending_repair_feedback=str(data.get("pending_repair_feedback") or ""),
        verified_tree_sha256=str(data["verified_tree_sha256"]) if data.get("verified_tree_sha256") else None,
        stopped_tree_sha256=str(data["stopped_tree_sha256"]) if data.get("stopped_tree_sha256") else None,
        delivered_commit_sha=str(data["delivered_commit_sha"]) if data.get("delivered_commit_sha") else None,
        stop_reason=data.get("stop_reason"),
        stop_detail=str(data.get("stop_detail") or ""),
        recovery_command=str(data.get("recovery_command") or ""),
        primary_backend=str(data.get("primary_backend") or ""),
        primary_model=str(data.get("primary_model") or ""),
        primary_effort=str(data.get("primary_effort") or ""),
        verifier_backend=str(data.get("verifier_backend") or ""),
        verifier_model=str(data.get("verifier_model") or ""),
        verifier_effort=str(data.get("verifier_effort") or ""),
        max_cost_usd=max_cost,
        spent_backends=tuple(str(b) for b in (data.get("spent_backends") or ())),
        dead_accounts=tuple(str(a) for a in (data.get("dead_accounts") or ())),
        usage_by_role=usage_map,
        lease_epoch=int(data.get("lease_epoch") or 0),
        created_at=float(data.get("created_at") or 0.0),
        updated_at=float(data.get("updated_at") or 0.0),
    )


def _redact_nested(value: Any, *, env: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        return redact_secrets(value, env=env)
    if isinstance(value, dict):
        return {k: _redact_nested(v, env=env) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_nested(v, env=env) for v in value]
    if isinstance(value, tuple):
        return [_redact_nested(v, env=env) for v in value]
    return value


def _redact_concerns(concerns: tuple[ReviewConcern, ...], *, env: Mapping[str, str]) -> tuple[ReviewConcern, ...]:
    return tuple(
        ReviewConcern(
            id=c.id,
            severity=c.severity,
            summary=redact_secrets(c.summary, env=env) if c.summary else "",
            file_ref=redact_secrets(c.file_ref, env=env) if c.file_ref else "",
            requested_change=redact_secrets(c.requested_change, env=env) if c.requested_change else "",
        )
        for c in concerns
    )


def _redact_repair_feedback_json(raw: str, *, env: Mapping[str, str]) -> str:
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
    except ValueError:
        return redact_secrets(raw, env=env)
    if isinstance(parsed, (list, dict)):
        return json.dumps(_redact_nested(parsed, env=env))
    return redact_secrets(raw, env=env)


class StateStore:
    """Single durable transition owner for ``run_dir/state.json`` and ``run_dir/events.jsonl``."""

    def __init__(self, run_dir: Path, *, lease: WorkerLease | None = None) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.state_path = self.run_dir / "state.json"
        self.events_path = self.run_dir / "events.jsonl"
        self._lease = lease

    def bind_lease(self, lease: WorkerLease | None) -> None:
        self._lease = lease

    def exists(self) -> bool:
        return self.state_path.is_file()

    def load(self) -> RunState:
        if not self.state_path.is_file():
            raise FileNotFoundError(f"run state does not exist: {self.state_path}")
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        return state_from_dict(raw)

    def save(self, state: RunState, *, event: str, detail: Mapping[str, Any] | None = None) -> RunState:
        """Atomically persist ``state`` serialized under ``run_dir_lock`` with lease fencing."""
        with run_dir_lock(self.run_dir):
            if self._lease is not None:
                verify_lease(self.run_dir, self._lease)
            previous = self.load() if self.exists() else None
            now = time.time()
            stamped = RunState(
                **{
                    **{k: getattr(state, k) for k in RunState.__slots__},
                    "task": redact_secrets(state.task, env=os.environ) if state.task else "",
                    "pending_repair_feedback": _redact_repair_feedback_json(
                        state.pending_repair_feedback, env=os.environ
                    ),
                    "pending_plan_feedback": redact_secrets(state.pending_plan_feedback, env=os.environ),
                    "pending_questions": tuple(redact_secrets(q, env=os.environ) for q in state.pending_questions),
                    "open_review_concerns": _redact_concerns(state.open_review_concerns, env=os.environ),
                    "stop_detail": redact_secrets(state.stop_detail, env=os.environ) if state.stop_detail else "",
                    "created_at": state.created_at or (previous.created_at if previous else now),
                    "updated_at": now,
                    "lease_epoch": self._lease.lease_epoch if self._lease is not None else state.lease_epoch,
                }
            )
            stamped.validate(previous=previous)

            self.run_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=self.run_dir, prefix=".state.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps(stamped.to_dict(), indent=2, sort_keys=True) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.state_path)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise

            self.append_event(
                event,
                {
                    "status": stamped.status,
                    "phase": stamped.phase,
                    "lease_epoch": stamped.lease_epoch,
                    **(dict(detail) if detail else {}),
                },
            )
            return stamped

    def record_role_usage(
        self,
        role: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        cost_usd: float | None = None,
        event: str = "usage_recorded",
    ) -> RunState:
        """Atomically accumulate role usage into ``state.json`` under one ``run_dir_lock``."""
        with run_dir_lock(self.run_dir):
            if self._lease is not None:
                verify_lease(self.run_dir, self._lease)
            previous = self.load()
            updated_usage = dict(previous.usage_by_role)
            prev_role = updated_usage.get(role, RoleUsage())
            updated_usage[role] = prev_role.add(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                cost_usd=cost_usd,
            )
            now = time.time()
            stamped = RunState(
                **{
                    **{k: getattr(previous, k) for k in RunState.__slots__},
                    "usage_by_role": updated_usage,
                    "updated_at": now,
                }
            )
            stamped.validate(previous=previous)
            fd, tmp_name = tempfile.mkstemp(dir=self.run_dir, prefix=".state.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps(stamped.to_dict(), indent=2, sort_keys=True) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.state_path)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise
            self.append_event(
                event,
                {
                    "status": stamped.status,
                    "phase": stamped.phase,
                    "lease_epoch": stamped.lease_epoch,
                    "role": role,
                    "cost_usd": cost_usd,
                },
            )
            return stamped

    def append_event(self, event: str, data: Mapping[str, Any] | None = None) -> None:
        """Append one structured JSONL audit row to ``events.jsonl`` with pre-serialization secret redaction."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        row: dict[str, Any] = {"ts": time.time(), "event": event}
        if data:
            row.update(_redact_nested(dict(data), env=os.environ))
        serialized = json.dumps(row, sort_keys=True, separators=(",", ":"))
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(serialized + "\n")
            handle.flush()

    def stage_history(self) -> list[str]:
        """Logical stages observed, in order. A recorded attempt does not imply success."""
        stages = {
            "run_started": "requirements_gather",
            "plan_drafted": "draft_plan",
            "plan_review_completed": "review_plan",
            "plan_revised": "revise_plan",
            "milestone_selected": "plan_task",
            "role_builder_finished": "builder",
            "deterministic_proof_completed": "tester",
            "role_verifier_finished": "review_completion",
            "verify_plan_usage_recorded": "review_completion",
        }
        history: list[str] = []
        for row in self.read_events():
            stage = stages.get(str(row.get("event")))
            if stage:
                if stage == "review_plan" and "revise_plan" in history:
                    stage = "finalize_plan"
                history.append(stage)
        return history

    def read_events(self) -> list[dict[str, Any]]:
        if not self.events_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.events_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                rows.append(parsed)
        return rows
