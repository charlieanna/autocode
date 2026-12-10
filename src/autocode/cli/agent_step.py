"""Clean-core ``agent-step`` facade, route resolution, and ``plan --export`` renderer.

Serves BOTH CLI ``autocode agent-step`` and ``autocode mcp`` over ``LoopController``,
``verify_plan_workspace``, ``worktree``, and ``board`` — zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from autocode.board import (
    UnifiedRunSummary,
    board_snapshot,
    list_runs,
    load_run_summary,
)
from autocode.loop import (
    CanonicalPlan,
    LoopConfig,
    LoopController,
    PlanError,
    RequirementsHandoff,
    RunMode,
    RunState,
    StateStore,
    StateTransitionError,
    load_plan,
    load_requirements_handoff,
    verify_plan_workspace,
)
from autocode.providers import (
    APPROVED_BACKEND_SPECS,
    BackendRegistry,
    RouteSpec,
    StageChoice,
    default_registry,
    load_stage_config,
    resolve_stage_routes,
    vendor_for_route,
)
from autocode.worktree import (
    WorktreeError,
    diff_workspace_against_commit,
    verify_tree_pin,
)

APPROVE_TOKEN_ENV = "AUTOCODE_APPROVE_GOAL_TOKEN"


def parse_route_spec(raw: str) -> RouteSpec:
    """Parse ``backend[:model[:effort]]`` into a validated ``RouteSpec``."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("route specification must be non-empty (expected backend[:model[:effort]])")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"invalid route specification {raw!r}; expected backend[:model[:effort]]")
    backend = parts[0].strip().lower()
    if backend not in APPROVED_BACKEND_SPECS:
        raise ValueError(
            f"unknown or retired backend {backend!r}; approved: {', '.join(sorted(APPROVED_BACKEND_SPECS))}"
        )
    spec = APPROVED_BACKEND_SPECS[backend]
    model = parts[1].strip() if len(parts) >= 2 and parts[1].strip() else spec.default_models.get("builder", "")
    if not model:
        raise ValueError(f"backend {backend!r} requires an explicit model (backend:model[:effort])")
    effort = (
        parts[2].strip().lower()
        if len(parts) == 3 and parts[2].strip()
        else spec.default_efforts.get("builder", "medium")
    )
    return RouteSpec(backend=backend, model=model, reasoning_effort=effort)


def _route_for_backend(backend: str, role: str, *, saved: Mapping[str, StageChoice]) -> RouteSpec:
    spec = next((s for k, s in APPROVED_BACKEND_SPECS.items() if k == backend), None)
    if spec is None:
        raise ValueError(f"unknown backend {backend!r}")
    defaults = {r: StageChoice(model=m, effort=spec.default_efforts.get(r)) for r, m in spec.default_models.items()}
    resolved = resolve_stage_routes(spec.name, defaults, saved=saved)
    picked = resolved.get(role) or resolved.get("builder")
    if picked is not None:
        return RouteSpec(backend=spec.name, model=picked.model, reasoning_effort=picked.effort or "medium")
    fallback_model = spec.default_models.get(role) or next(iter(spec.default_models.values()), "")
    return RouteSpec(backend=spec.name, model=fallback_model, reasoning_effort="medium")


def resolve_default_routes(
    *,
    primary_override: str | None = None,
    verifier_override: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[RouteSpec, RouteSpec]:
    """Resolve ``(primary_route, verifier_route)`` from CLI overrides, saved ``stages.toml``, or defaults."""
    env = os.environ if environ is None else environ
    cfg = load_stage_config(env=env)
    # Pick primary backend from saved stages.toml (builder/architect) or default 'agy' / 'codex'.
    default_primary_backend = "agy" if "agy" in cfg.choices else ("codex" if "codex" in cfg.choices else "agy")
    primary = (
        parse_route_spec(primary_override)
        if primary_override
        else _route_for_backend(default_primary_backend, "builder", saved=cfg.for_backend(default_primary_backend))
    )
    if verifier_override:
        return primary, parse_route_spec(verifier_override)
    p_vendor = vendor_for_route(primary.backend, primary.model)
    # Prefer saved verifier backend from a strictly different vendor; otherwise standard cross-vendor pair.
    for cand_backend in (*sorted(cfg.choices), "codex", "agy", "claude"):
        if cand_backend not in APPROVED_BACKEND_SPECS:
            continue
        cand = _route_for_backend(cand_backend, "verifier", saved=cfg.for_backend(cand_backend))
        if cand.model and vendor_for_route(cand.backend, cand.model) != p_vendor:
            return primary, cand
    fallback_backend = "codex" if primary.backend != "codex" else "agy"
    return primary, _route_for_backend(fallback_backend, "verifier", saved=cfg.for_backend(fallback_backend))


def default_run_dir(project_root: Path, run_id: str) -> Path:
    return Path(project_root).resolve() / ".autocode" / "runs" / run_id


def export_plan_markdown(plan: CanonicalPlan, out_path: Path | None = None) -> str:
    """Render a canonical plan into human-readable Markdown + embedded canonical JSON."""
    token = plan.approval_token()
    lines: list[str] = [
        f"# AutoCode Plan (r{plan.revision})",
        "",
        f"- **Approval Token:** `{token}`",
        f"- **Guard-Only Refactor:** `{plan.guard_only}`",
        f"- **Allow Import Seam:** `{plan.allow_import_seam}`",
        "",
        "## Full plan",
        "",
        plan.summary,
        "",
        "### Milestones",
        "",
    ]
    for ms in plan.milestones:
        lines.append(f"#### [{ms.id}] {ms.title}")
        lines.append("")
        lines.append(ms.description)
        if ms.advisory_paths:
            lines.append("")
            lines.append("**Advisory Paths:** " + ", ".join(f"`{p}`" for p in ms.advisory_paths))
        if ms.acceptance_criteria:
            lines.append("")
            lines.append("**Acceptance Criteria:**")
            lines.extend(f"- {c}" for c in ms.acceptance_criteria)
        lines.append("")

    if plan.guards:
        lines.append("### Regression Guards")
        lines.append("")
        for g in plan.guards:
            target = g.test_name or g.command or ""
            lines.append(f"- `{g.criterion_id}`: `{target}`")
        lines.append("")

    if plan.supersedes:
        lines.append("### Approved Superseded Tests")
        lines.append("")
        for s in plan.supersedes:
            lines.append(f"- `{s.file}::{s.test}` ({s.criterion_id}): {s.reason}")
        lines.append("")

    if plan.constraints:
        lines.append("### Constraints")
        lines.append("")
        lines.extend(f"- {c}" for c in plan.constraints)
        lines.append("")

    if plan.exclusions:
        lines.append("### Scope Exclusions")
        lines.append("")
        lines.extend(f"- {e}" for e in plan.exclusions)
        lines.append("")

    lines.extend(
        [
            "## Export details",
            "",
            "```json",
            json.dumps({"approval_token": token, "plan": plan.to_dict()}, indent=2, sort_keys=True),
            "```",
            "",
        ]
    )
    rendered = "\n".join(lines)
    if out_path is not None:
        dest = Path(out_path).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rendered, encoding="utf-8")
    return rendered


def format_step_summary(run_dir: Path, *, include_plan: bool = True) -> dict[str, Any]:
    """Build the normalized ``agent-step`` / MCP summary dict for a v2 or saved-v1 run."""
    rdir = Path(run_dir).resolve()
    summary: UnifiedRunSummary = load_run_summary(rdir)
    needs: dict[str, Any] | None = None
    if summary.status == "NEEDS_INPUT":
        if summary.needs_input_kind in ("plan_approval", "plan_approval_at_cap"):
            needs = {
                "kind": "approve_plan",
                "detail_kind": summary.needs_input_kind,
                "token": summary.pending_approval_token,
                "open_concerns_count": summary.open_concerns_count,
            }
        elif summary.needs_input_kind == "ambiguity_questions":
            needs = {
                "kind": "answer",
                "questions": list(summary.pending_questions),
            }

    payload: dict[str, Any] = {
        "run_dir": summary.run_dir,
        "run_id": summary.run_id,
        "schema_era": summary.schema_era,
        "status": summary.status,
        "done": summary.status == "DONE",
        "phase": summary.phase,
        "mode": summary.mode,
        "task": summary.task,
        "worktree": {
            "project_root": summary.project_root,
            "workspace": summary.workspace,
            "branch": summary.branch_name,
        },
        "needs": needs,
        "next_command": summary.next_command,
        "stop_reason": summary.stop_reason,
        "stop_detail": summary.stop_detail,
        "plan_revision": summary.plan_revision,
        "plan_review_calls": summary.plan_review_calls,
        "completed_milestones": list(summary.completed_milestones),
        "repair_round": summary.repair_round,
        "verified_tree_sha256": summary.verified_tree_sha256,
        "delivered_commit_sha": summary.delivered_commit_sha,
        "second_vendor": {
            "primary": summary.primary_route,
            "verifier": summary.verifier_route,
        },
        "usage": {
            "input_tokens": summary.total_input_tokens,
            "output_tokens": summary.total_output_tokens,
            "cached_tokens": summary.total_cached_tokens,
            "cost_usd": summary.total_cost_usd,
            "by_role": dict(summary.usage_by_role),
        },
    }
    if summary.error:
        payload["error"] = summary.error

    if include_plan and summary.schema_era == "v2" and summary.plan_revision > 0:
        with contextlib.suppress(PlanError):
            plan = load_plan(rdir, revision=summary.plan_revision)
            payload["plan"] = plan.to_dict()
            payload["plan_markdown"] = export_plan_markdown(plan)

    receipt_path = rdir / "pr-receipt.json"
    if receipt_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            payload["pr_receipt"] = json.loads(receipt_path.read_text(encoding="utf-8"))
    return payload


class AgentStepService:
    """High-level clean-core orchestration service backing both ``agent-step`` CLI and ``mcp``."""

    def __init__(
        self,
        *,
        registry: BackendRegistry | None = None,
        config: LoopConfig | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.environ = dict(os.environ) if environ is None else dict(environ)
        self.registry = registry if registry is not None else default_registry(env=self.environ)
        if config is not None:
            config.validate()
            self.config = config
        else:
            primary, verifier = resolve_default_routes(environ=self.environ)
            self.config = LoopConfig(
                primary_route=primary,
                verifier_route=verifier,
                environ=self.environ,
            )

    def _require_v2_run(self, run_dir: Path) -> RunState:
        rdir = Path(run_dir).resolve()
        summary = load_run_summary(rdir)
        if summary.schema_era == "v1_readonly":
            raise StateTransitionError(
                f"run {rdir} is a saved legacy v1 run (read-only continuity only; cannot mutate or resume under v2)"
            )
        if summary.schema_era != "v2":
            raise StateTransitionError(summary.error or f"unreadable run directory: {rdir}")
        return StateStore(rdir).load()

    def start(
        self,
        *,
        project_root: Path,
        task: str,
        mode: RunMode = "unattended",
        requirements_file: Path | None = None,
        run_dir: Path | None = None,
        base_ref: str = "HEAD",
        worktrees_root: Path | None = None,
    ) -> dict[str, Any]:
        root = Path(project_root).resolve()
        rid = f"run-{uuid.uuid4().hex[:12]}"
        rdir = Path(run_dir).resolve() if run_dir is not None else default_run_dir(root, rid)
        handoff: RequirementsHandoff | None = None
        if requirements_file is not None:
            handoff = load_requirements_handoff(Path(requirements_file).resolve())
        ctrl = LoopController(run_dir=rdir, registry=self.registry, config=self.config)
        ctrl.start(
            project_root=root,
            task=task,
            mode=mode,
            base_ref=base_ref,
            requirements=handoff,
            run_id=rid,
            worktrees_root=worktrees_root,
        )
        return format_step_summary(rdir)

    def status(self, run_dir: Path, *, include_plan: bool = True) -> dict[str, Any]:
        return format_step_summary(run_dir, include_plan=include_plan)

    def respond(
        self,
        run_dir: Path,
        *,
        action: str,
        token: str | None = None,
        answers: Sequence[str] = (),
        detail: str = "",
    ) -> dict[str, Any]:
        rdir = Path(run_dir).resolve()
        self._require_v2_run(rdir)
        ctrl = LoopController(run_dir=rdir, registry=self.registry, config=self.config)
        act = action.strip().lower()
        if act == "approve_plan":
            tok = (token or "").strip()
            if tok == "-":
                tok = self.environ.get(APPROVE_TOKEN_ENV, "").strip()
            if not tok:
                raise PlanError("approve_plan requires an explicit SHA-256 plan approval token")
            ctrl.approve_plan(tok)
        elif act == "answer":
            if not answers:
                raise PlanError("answer requires at least one answer string")
            ctrl.answer_questions(answers)
        elif act in ("resume", "continue"):
            ctrl.resume()
        elif act in ("stop", "stop_now", "pause"):
            ctrl.stop(detail=detail or "Stopped by user.")
        else:
            raise ValueError(f"unsupported action {action!r}; expected approve_plan, answer, resume, or stop")
        return format_step_summary(rdir)

    def changes(self, run_dir: Path) -> dict[str, Any]:
        rdir = Path(run_dir).resolve()
        summary = load_run_summary(rdir)
        if not summary.workspace or not Path(summary.workspace).is_dir():
            raise WorktreeError(f"run workspace does not exist: {summary.workspace!r}")
        base_commit = "HEAD"
        if summary.schema_era == "v2":
            st = StateStore(rdir).load()
            base_commit = st.base_commit
        diff = diff_workspace_against_commit(Path(summary.workspace), base_commit)
        return {
            "run_dir": summary.run_dir,
            "workspace": summary.workspace,
            "base_commit": diff.base_commit,
            "added": list(diff.added),
            "modified": list(diff.modified),
            "deleted": list(diff.deleted),
            "unified_diff": diff.unified_diff,
        }

    def evidence(self, run_dir: Path) -> dict[str, Any]:
        rdir = Path(run_dir).resolve()
        summary = load_run_summary(rdir)
        receipt_path = rdir / "pr-receipt.json"
        md_path = rdir / "pr-body.md"
        receipt_data: dict[str, Any] | None = None
        if receipt_path.is_file():
            receipt_data = json.loads(receipt_path.read_text(encoding="utf-8"))
        markdown = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
        pin_valid: bool | None = None
        if receipt_data and summary.workspace and Path(summary.workspace).is_dir():
            expected = str(receipt_data.get("source_tree_sha256") or "")
            if expected:
                pin_valid = verify_tree_pin(Path(summary.workspace), expected)
        return {
            "run_dir": summary.run_dir,
            "run_id": summary.run_id,
            "status": summary.status,
            "schema_era": summary.schema_era,
            "pin_valid": pin_valid,
            "pr_receipt": receipt_data,
            "pr_markdown": markdown,
        }

    def runs(
        self,
        roots: Sequence[Path],
        *,
        needs_only: bool = False,
        show_all: bool = True,
    ) -> dict[str, Any]:
        return board_snapshot(roots, needs_only=needs_only, show_all=show_all)

    def verify(
        self,
        *,
        plan_run_dir: Path,
        workspace: Path,
        base_commit: str = "HEAD",
        branch_name: str = "",
    ) -> dict[str, Any]:
        rdir = Path(plan_run_dir).resolve()
        ws = Path(workspace).resolve()
        res = verify_plan_workspace(
            run_dir=rdir,
            workspace=ws,
            registry=self.registry,
            config=self.config,
            base_commit=base_commit,
            branch_name=branch_name,
        )
        return {
            "passed": res.passed,
            "source_tree_sha256": res.source_tree_sha256,
            "proof_status": res.proof_result.verdict.status,
            "diff_kind": res.proof_result.verdict.diff_kind,
            "coverage_status": res.proof_result.coverage_status,
            "mutation_status": res.proof_result.mutation_status,
            "mutants_killed": res.proof_result.verdict.gap_map.killed_count,
            "mutants_survived": res.proof_result.verdict.gap_map.survived_count,
            "unresolved_gaps": list(res.unresolved_gaps),
            "stop_reason": res.stop_reason,
            "detail": res.detail,
            "pr_receipt": res.pr_receipt.to_dict() if res.pr_receipt is not None else None,
        }


def find_latest_run(project_root: Path) -> Path | None:
    rows = list_runs([project_root])
    return Path(rows[0].run_dir) if rows else None


def which_binary(name: str, env: Mapping[str, str] | None = None) -> str | None:
    path_val = (env or os.environ).get("PATH")
    return shutil.which(name, path=path_val)
