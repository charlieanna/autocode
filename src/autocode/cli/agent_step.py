"""Clean-core ``agent-step`` facade, route resolution, and ``plan --export`` renderer.

Serves BOTH CLI ``autocode agent-step`` and ``autocode mcp`` over ``LoopController``,
``verify_plan_workspace``, ``worktree``, and ``board`` — zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import tempfile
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
    BackendSpec,
    RouteSpec,
    StageChoice,
    account_bucket,
    default_registry,
    is_non_coding_media_model,
    is_router_model,
    load_stage_config,
    resolve_stage_routes,
    stages_config_path,
    vendor_for_route,
)
from autocode.worktree import (
    WorktreeError,
    diff_workspace_against_commit,
    verify_tree_pin,
)

APPROVE_TOKEN_ENV = "AUTOCODE_APPROVE_GOAL_TOKEN"
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def defaults_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Path to ``clean_defaults.json`` beside ``clean_stages.toml`` recording the clean-core backend pair (B3-18)."""
    return stages_config_path(env).with_name("clean_defaults.json")


def load_default_pair(env: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    """Load persisted ``(primary_backend, verifier_backend)`` from ``defaults.json`` if valid."""
    path = defaults_config_path(env)
    if not path.is_file() or path.is_symlink():
        return None, None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(raw, Mapping):
        return None, None
    p = raw.get("primary_backend")
    v = raw.get("verifier_backend")
    primary = p if isinstance(p, str) and p in APPROVED_BACKEND_SPECS else None
    verifier = v if isinstance(v, str) and v in APPROVED_BACKEND_SPECS else None
    return primary, verifier


def save_default_pair(
    primary_backend: str,
    verifier_backend: str,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Atomically persist the operator's chosen ``(primary_backend, verifier_backend)`` pair."""
    if primary_backend not in APPROVED_BACKEND_SPECS:
        raise ValueError(f"unknown primary backend {primary_backend!r}")
    if verifier_backend not in APPROVED_BACKEND_SPECS:
        raise ValueError(f"unknown verifier backend {verifier_backend!r}")
    path = defaults_config_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"primary_backend": primary_backend, "verifier_backend": verifier_backend}, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".defaults.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return path


def read_regular_file_text(path: Path, *, label: str) -> str:
    """Read a UTF-8 regular file without following symlinks (``O_NOFOLLOW`` + ``S_ISREG``)."""
    raw = Path(path)
    if raw.is_symlink():
        raise WorktreeError(f"refusing symlinked {label}: {raw}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(raw, flags)
    except OSError as error:
        raise WorktreeError(f"cannot read {label} {raw}: {error}") from error
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise WorktreeError(f"{label} is not a regular file: {raw}")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)


def _lexical_abspath(path: Path) -> Path:
    raw = str(path)
    if not os.path.isabs(raw):
        raw = os.path.join(os.getcwd(), raw)
    return Path(os.path.normpath(raw))


def _has_symlink_under_root(root: Path, raw_target: Path) -> bool:
    """Check whether any path component strictly below ``root`` along ``raw_target`` is a symlink.

    Handles OS/caller symlink ancestors strictly ABOVE ``root`` (such as macOS ``/var -> /private/var``)
    and ``..`` segments traversing into or through ``root`` without dereferencing interior symlinks.
    """
    try:
        root_resolved = root.resolve()
        raw_abs = raw_target if raw_target.is_absolute() else (Path.cwd() / raw_target)
        norm_abs = _lexical_abspath(raw_target)
        candidates = [norm_abs]
        if ".." in raw_target.parts:
            candidates.append(raw_abs)

        matched_any = False
        for cand in candidates:
            parts = cand.parts
            if not parts:
                continue
            cur = Path(parts[0])
            inside_root = False
            if cur.exists():
                with contextlib.suppress(OSError):
                    inside_root = cur.resolve() == root_resolved
            for part in parts[1:]:
                if part == ".":
                    continue
                if part == "..":
                    if inside_root and cur.is_symlink():
                        return True
                    cur = cur / part
                    if inside_root:
                        with contextlib.suppress(OSError):
                            res = cur.resolve()
                            inside_root = res == root_resolved or res.is_relative_to(root_resolved)
                    elif cur.exists():
                        with contextlib.suppress(OSError):
                            if cur.resolve() == root_resolved:
                                inside_root = True
                                matched_any = True
                    continue
                cur = cur / part
                if inside_root:
                    matched_any = True
                    if cur.is_symlink():
                        return True
                elif cur.exists():
                    with contextlib.suppress(OSError):
                        if cur.resolve() == root_resolved:
                            inside_root = True
                            matched_any = True
        if not matched_any:
            return raw_target.is_symlink() or norm_abs.is_symlink()
        return False
    except OSError:
        return True


def check_allowed_path(
    path: Path,
    allowed_roots: tuple[Path, ...] | None,
    *,
    label: str,
    allow_missing: bool = False,
) -> Path:
    """Validate that ``path`` is non-symlink and stays strictly inside ``allowed_roots`` when configured (B3-01)."""
    raw = Path(path)
    if raw.is_symlink():
        raise WorktreeError(f"refusing symlinked {label}: {raw}")
    if allow_missing and not raw.exists():
        resolved = raw.parent.resolve() / raw.name
    else:
        resolved = raw.resolve()
    if allowed_roots is None:
        return resolved
    matched_root = next((r for r in allowed_roots if resolved == r or resolved.is_relative_to(r)), None)
    if matched_root is None:
        raise WorktreeError(f"{label} escapes configured server workspace root(s): {resolved}")
    if _has_symlink_under_root(matched_root, raw):
        raise WorktreeError(f"refusing {label} traversing symlink inside root: {raw}")
    return resolved


def _default_effort_for_spec(spec: BackendSpec, role: str) -> str | None:
    if role in spec.default_efforts:
        raw = spec.default_efforts[role].strip().lower()
        return raw or None
    if not spec.effort_levels and not spec.subscription_gateway:
        return None
    return "medium"


def parse_route_spec(raw: str, *, role: str = "builder") -> RouteSpec:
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
    model = (
        parts[1].strip()
        if len(parts) >= 2 and parts[1].strip()
        else (spec.default_models.get(role) or spec.default_models.get("builder", ""))
    )
    if not model:
        raise ValueError(f"backend {backend!r} requires an explicit model (backend:model[:effort])")
    effort: str | None = (
        parts[2].strip().lower() if len(parts) == 3 and parts[2].strip() else _default_effort_for_spec(spec, role)
    )
    return RouteSpec(backend=backend, model=model, reasoning_effort=effort)


def _route_for_backend(backend: str, role: str, *, saved: Mapping[str, StageChoice]) -> RouteSpec:
    spec = next((s for k, s in APPROVED_BACKEND_SPECS.items() if k == backend), None)
    if spec is None:
        raise ValueError(f"unknown backend {backend!r}")
    defaults = {
        r: StageChoice(model=m, effort=_default_effort_for_spec(spec, r)) for r, m in spec.default_models.items()
    }
    resolved = resolve_stage_routes(spec.name, defaults, saved=saved)
    picked = resolved.get(role) or resolved.get("builder")
    if picked is not None:
        eff = picked.effort if picked.effort else _default_effort_for_spec(spec, role)
        return RouteSpec(backend=spec.name, model=picked.model, reasoning_effort=eff)
    fallback_model = spec.default_models.get(role) or next(iter(spec.default_models.values()), "")
    return RouteSpec(backend=spec.name, model=fallback_model, reasoning_effort=_default_effort_for_spec(spec, role))


def resolve_default_routes(
    *,
    primary_override: str | None = None,
    verifier_override: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[RouteSpec, RouteSpec]:
    """Resolve ``(primary_route, verifier_route)`` from CLI overrides, saved ``defaults.json`` + ``stages.toml``, or defaults."""
    env = os.environ if environ is None else environ
    cfg = load_stage_config(env=env)
    saved_primary_backend, saved_verifier_backend = load_default_pair(env=env)

    path_val = env.get("PATH")
    installed_order = [
        b
        for b in ("claude", "codex", "gemini", "agy")
        if path_val and shutil.which(APPROVED_BACKEND_SPECS[b].executable, path=path_val)
    ]

    if primary_override:
        primary = parse_route_spec(primary_override, role="builder")
    elif saved_primary_backend is not None:
        primary = _route_for_backend(saved_primary_backend, "builder", saved=cfg.for_backend(saved_primary_backend))
    else:
        primary_candidates = [
            b
            for b in ("agy", "codex", *sorted(cfg.choices))
            if b in cfg.choices and ("builder" in cfg.choices[b] or "architect" in cfg.choices[b])
        ]
        default_primary_backend = (
            primary_candidates[0] if primary_candidates else (installed_order[0] if installed_order else "agy")
        )
        primary = _route_for_backend(default_primary_backend, "builder", saved=cfg.for_backend(default_primary_backend))

    if verifier_override:
        return primary, parse_route_spec(verifier_override, role="verifier")

    p_vendor = vendor_for_route(primary.backend, primary.model)
    if saved_verifier_backend is not None:
        cand = _route_for_backend(saved_verifier_backend, "verifier", saved=cfg.for_backend(saved_verifier_backend))
        if cand.model and vendor_for_route(cand.backend, cand.model) != p_vendor:
            return primary, cand

    # Scan only saved backends that actually have verifier/plan_reviewer stage choices before falling back
    # to installed single-vendor CLIs in owner precedence order, then static defaults.
    saved_verifiers = [
        b
        for b in sorted(cfg.choices)
        if b in APPROVED_BACKEND_SPECS and ("verifier" in cfg.choices[b] or "plan_reviewer" in cfg.choices[b])
    ]
    for cand_backend in (*saved_verifiers, *installed_order, "codex", "agy", "claude"):
        if cand_backend not in APPROVED_BACKEND_SPECS:
            continue
        cand = _route_for_backend(cand_backend, "verifier", saved=cfg.for_backend(cand_backend))
        if cand.model and vendor_for_route(cand.backend, cand.model) != p_vendor:
            return primary, cand
    fallback_backend = "codex" if primary.backend != "codex" else "agy"
    return primary, _route_for_backend(fallback_backend, "verifier", saved=cfg.for_backend(fallback_backend))


def default_run_dir(project_root: Path, run_id: str) -> Path:
    return Path(project_root).resolve() / ".autocode" / "runs" / run_id


def export_plan_markdown(
    plan: CanonicalPlan,
    out_path: Path | None = None,
    *,
    force: bool = False,
) -> str:
    """Render a canonical plan into human-readable Markdown + embedded canonical JSON.

    When ``out_path`` is supplied, refuses symlinks and creates the file exclusively by default;
    pass ``force=True`` to atomically replace an existing regular file (B3-09).
    """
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
        raw_dest = Path(out_path)
        if raw_dest.is_symlink():
            raise PlanError(f"refusing to export plan through symlink: {raw_dest}")
        parent = raw_dest.parent.resolve()
        dest = parent / raw_dest.name
        if dest.is_symlink():
            raise PlanError(f"refusing to export plan through symlink: {dest}")
        if dest.is_dir():
            raise PlanError(f"plan export destination is a directory: {dest}")
        parent.mkdir(parents=True, exist_ok=True)
        if not force:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(dest, flags, 0o644)
            except FileExistsError as error:
                raise PlanError(
                    f"refusing to overwrite existing plan export {dest}; pass --force to replace"
                ) from error
            except OSError as error:
                raise PlanError(f"failed to create plan export {dest}: {error}") from error
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
        else:
            fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=f".{dest.name}.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(rendered)
                    handle.flush()
                    os.fsync(handle.fileno())
                if dest.is_symlink():
                    raise PlanError(f"refusing to replace symlinked plan export destination: {dest}")
                os.replace(tmp_name, dest)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise
    return rendered


def format_step_summary(run_dir: Path, *, include_plan: bool = True) -> dict[str, Any]:
    """Build the normalized ``agent-step`` / MCP summary dict for a v2 or saved-v1 run."""
    rdir = Path(run_dir).resolve()
    summary: UnifiedRunSummary = load_run_summary(rdir, include_sensitive_tokens=True)
    needs: dict[str, Any] | None = None
    if summary.status == "NEEDS_INPUT":
        if summary.needs_input_kind in ("plan_approval", "plan_approval_at_cap"):
            needs = {
                "kind": "approve_plan",
                "detail_kind": summary.needs_input_kind,
                "token": summary.pending_approval_token,
                "open_concerns_count": summary.open_concerns_count,
                "open_concerns": list(summary.open_concerns),
                "last_reviewed_revision": summary.last_reviewed_revision,
                "current_revision_reviewed": summary.last_reviewed_revision == summary.plan_revision,
                "actions": ["approve_plan", "revise_plan"],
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
            "unpriced_calls": summary.unpriced_calls,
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
    if receipt_path.is_file() and not receipt_path.is_symlink():
        with contextlib.suppress(OSError, ValueError, WorktreeError):
            parsed_receipt = json.loads(read_regular_file_text(receipt_path, label="pr-receipt.json"))
            if isinstance(parsed_receipt, dict):
                payload["pr_receipt"] = parsed_receipt
    return payload


class AgentStepService:
    """High-level clean-core orchestration service backing both ``agent-step`` CLI and ``mcp``."""

    def __init__(
        self,
        *,
        registry: BackendRegistry | None = None,
        config: LoopConfig | None = None,
        environ: Mapping[str, str] | None = None,
        allowed_roots: Sequence[Path] | None = None,
        enforce_route_policy: bool = False,
        explicit_verifier_override: bool = False,
    ) -> None:
        self.environ = dict(os.environ) if environ is None else dict(environ)
        self.registry = registry if registry is not None else default_registry(env=self.environ)
        self.allowed_roots: tuple[Path, ...] | None = (
            tuple(Path(r).resolve() for r in allowed_roots) if allowed_roots is not None else None
        )
        self.enforce_route_policy = enforce_route_policy
        self.explicit_verifier_override = explicit_verifier_override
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

    def _validate_path(self, path: Path, *, label: str, allow_missing: bool = False) -> Path:
        return check_allowed_path(path, self.allowed_roots, label=label, allow_missing=allow_missing)

    def _check_route_policy(self, state: RunState) -> None:
        if not self.enforce_route_policy:
            return
        cfg_p = self.config.primary_route
        cfg_v = self.config.verifier_route
        if state.primary_backend and (state.primary_backend != cfg_p.backend or state.primary_model != cfg_p.model):
            raise StateTransitionError(
                f"saved run primary route ({state.primary_backend}/{state.primary_model}) "
                f"does not match configured server policy ({cfg_p.backend}/{cfg_p.model})"
            )
        if state.verifier_backend and (state.verifier_backend != cfg_v.backend or state.verifier_model != cfg_v.model):
            # Permit legitimate cross-vendor failover when the configured verifier backend or gateway
            # account bucket is recorded as spent/dead and the active verifier stays strictly approved,
            # non-router, and cross-vendor.
            cfg_v_exhausted = (
                cfg_v.backend in state.spent_backends
                or account_bucket(cfg_v.backend, cfg_v.model) in state.dead_accounts
            )
            failover_ok = (
                cfg_v_exhausted
                and state.verifier_backend in APPROVED_BACKEND_SPECS
                and bool(state.verifier_model)
                and not is_router_model(state.verifier_model)
                and not is_non_coding_media_model(state.verifier_model)
                and vendor_for_route(state.verifier_backend, state.verifier_model)
                != vendor_for_route(cfg_p.backend, cfg_p.model)
            )
            if not failover_ok:
                raise StateTransitionError(
                    f"saved run verifier route ({state.verifier_backend}/{state.verifier_model}) "
                    f"does not match configured server policy ({cfg_v.backend}/{cfg_v.model})"
                )

    def _refuse_nested_stage(self) -> None:
        active_stage = (self.environ.get("AUTOCODE_STAGE") or "").strip()
        if active_stage:
            raise StateTransitionError(
                f"refusing nested AutoCode invocation inside active stage {active_stage!r} (AUTOCODE_STAGE is set)"
            )

    def _check_interior_symlink(self, root_str: str, raw_target: Path, *, label: str) -> None:
        if not root_str:
            return
        root_path = Path(root_str)
        if root_path.is_dir() and _has_symlink_under_root(root_path, raw_target):
            raise WorktreeError(f"refusing {label} traversing symlink inside workspace: {raw_target}")

    def _require_v2_run(
        self,
        run_dir: Path,
        *,
        check_routes: bool = False,
        check_workspace: bool = False,
    ) -> RunState:
        rdir = self._validate_path(run_dir, label="run_dir")
        summary = load_run_summary(rdir)
        if summary.schema_era == "v1_readonly":
            raise StateTransitionError(
                f"run {rdir} is a saved legacy v1 run (read-only continuity only; cannot mutate or resume under v2)"
            )
        if summary.schema_era != "v2":
            raise StateTransitionError(summary.error or f"unreadable run directory: {rdir}")
        state = StateStore(rdir).load()
        self._check_interior_symlink(state.project_root, run_dir, label="run_dir")
        if check_workspace:
            if state.project_root and state.workspace:
                self._check_interior_symlink(state.project_root, Path(state.workspace), label="saved workspace")
            if self.allowed_roots is not None:
                if state.project_root:
                    self._validate_path(Path(state.project_root), label="saved project_root")
                if state.workspace:
                    self._validate_path(Path(state.workspace), label="saved workspace")
        if check_routes:
            self._check_route_policy(state)
        return state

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
        self._refuse_nested_stage()
        root = self._validate_path(project_root, label="workspace")
        rid = f"run-{uuid.uuid4().hex[:12]}"
        raw_rdir = run_dir if run_dir is not None else default_run_dir(root, rid)
        if _has_symlink_under_root(root, raw_rdir):
            raise WorktreeError(f"refusing run_dir traversing symlink inside workspace: {raw_rdir}")
        rdir = self._validate_path(raw_rdir, label="run_dir", allow_missing=True)
        # Reject an already-initialized explicit run_dir BEFORE creating any lease artifacts (B3-15).
        state_file = rdir / "state.json"
        if state_file.exists() or state_file.is_symlink():
            raise StateTransitionError(
                f"run directory {rdir} already contains state.json; refusing to overwrite or touch lease artifacts"
            )
        handoff: RequirementsHandoff | None = None
        if requirements_file is not None:
            if _has_symlink_under_root(root, requirements_file):
                raise WorktreeError(
                    f"refusing requirements_file traversing symlink inside workspace: {requirements_file}"
                )
            req_path = self._validate_path(requirements_file, label="requirements_file")
            # Ensure requirements_file is a regular non-symlink file before loading.
            read_regular_file_text(req_path, label="requirements_file")
            handoff = load_requirements_handoff(req_path)
        raw_wt_root = worktrees_root if worktrees_root is not None else (root / ".autocode" / "worktrees")
        if _has_symlink_under_root(root, raw_wt_root):
            raise WorktreeError(f"refusing worktrees_root traversing symlink inside workspace: {raw_wt_root}")
        validated_wt_root = self._validate_path(raw_wt_root, label="worktrees_root", allow_missing=True)
        wt_root: Path | None = validated_wt_root if worktrees_root is not None else None
        ctrl = LoopController(run_dir=rdir, registry=self.registry, config=self.config)
        ctrl.start(
            project_root=root,
            task=task,
            mode=mode,
            base_ref=base_ref,
            requirements=handoff,
            run_id=rid,
            worktrees_root=wt_root,
        )
        return format_step_summary(rdir)

    def status(self, run_dir: Path, *, include_plan: bool = True) -> dict[str, Any]:
        rdir = self._validate_path(run_dir, label="run_dir")
        summary = load_run_summary(rdir)
        self._check_interior_symlink(summary.project_root, run_dir, label="run_dir")
        if summary.workspace:
            self._check_interior_symlink(summary.project_root, Path(summary.workspace), label="saved workspace")
        return format_step_summary(rdir, include_plan=include_plan)

    def respond(
        self,
        run_dir: Path,
        *,
        action: str,
        token: str | None = None,
        answers: Sequence[str] = (),
        detail: str = "",
    ) -> dict[str, Any]:
        act = action.strip().lower()
        rdir = self._validate_path(run_dir, label="run_dir")
        self._require_v2_run(run_dir, check_routes=(act not in ("stop", "stop_now", "pause")), check_workspace=True)
        ctrl = LoopController(run_dir=rdir, registry=self.registry, config=self.config)
        if act in ("approve_plan", "revise_plan"):
            tok = (token or "").strip()
            if tok == "-":
                raise PlanError(
                    f"{act} requires an explicit SHA-256 plan approval token "
                    "(dash '-' environment expansion is supported only by the direct CLI `autocode approve`)"
                )
            if not tok:
                raise PlanError(f"{act} requires an explicit SHA-256 plan approval token")
            ctrl.approve_plan(tok, revision_feedback=(detail or "") if act == "revise_plan" else None)
        elif act == "answer":
            if not answers:
                raise PlanError("answer requires at least one answer string")
            ctrl.answer_questions(answers)
        elif act in ("resume", "continue"):
            ctrl.resume()
        elif act in ("stop", "stop_now", "pause"):
            ctrl.stop(detail=detail or "Stopped by user.")
        else:
            raise ValueError(
                f"unsupported action {action!r}; expected approve_plan, revise_plan, answer, resume, or stop"
            )
        return format_step_summary(rdir)

    def changes(self, run_dir: Path) -> dict[str, Any]:
        rdir = self._validate_path(run_dir, label="run_dir")
        summary = load_run_summary(rdir)
        self._check_interior_symlink(summary.project_root, run_dir, label="run_dir")
        if not summary.workspace:
            raise WorktreeError(f"run workspace does not exist: {summary.workspace!r}")
        self._check_interior_symlink(summary.project_root, Path(summary.workspace), label="saved workspace")
        ws = self._validate_path(Path(summary.workspace), label="saved workspace")
        if not ws.is_dir():
            raise WorktreeError(f"run workspace does not exist: {summary.workspace!r}")
        base_commit = "HEAD"
        if summary.schema_era == "v2":
            st = StateStore(rdir).load()
            base_commit = st.base_commit
        diff = diff_workspace_against_commit(ws, base_commit)
        return {
            "run_dir": summary.run_dir,
            "workspace": str(ws),
            "base_commit": diff.base_commit,
            "added": list(diff.added),
            "modified": list(diff.modified),
            "deleted": list(diff.deleted),
            "unified_diff": diff.unified_diff,
        }

    def evidence(self, run_dir: Path) -> dict[str, Any]:
        rdir = self._validate_path(run_dir, label="run_dir")
        summary = load_run_summary(rdir)
        self._check_interior_symlink(summary.project_root, run_dir, label="run_dir")
        if summary.workspace:
            self._check_interior_symlink(summary.project_root, Path(summary.workspace), label="saved workspace")
        receipt_path = rdir / "pr-receipt.json"
        md_path = rdir / "pr-body.md"
        if not receipt_path.exists() and not receipt_path.is_symlink():
            vp_receipt = rdir / "verify-plan-receipt.json"
            vp_md = rdir / "verify-plan-body.md"
            if vp_receipt.exists() or vp_receipt.is_symlink():
                receipt_path = vp_receipt
                md_path = vp_md
        receipt_data: dict[str, Any] | None = None
        if receipt_path.exists() or receipt_path.is_symlink():
            raw_receipt = json.loads(read_regular_file_text(receipt_path, label="pr-receipt.json"))
            if not isinstance(raw_receipt, dict):
                raise WorktreeError(f"corrupt pr-receipt.json in {rdir}: root must be a JSON object")
            receipt_data = raw_receipt
        markdown = ""
        if md_path.exists() or md_path.is_symlink():
            markdown = read_regular_file_text(md_path, label="pr-body.md")
        pin_valid: bool | None = None
        if receipt_data is not None:
            expected = str(receipt_data.get("source_tree_sha256") or "").strip().lower()
            target_ws_raw = str(receipt_data.get("verified_workspace") or summary.workspace or "").strip()
            if _SHA256_HEX_RE.fullmatch(expected) and target_ws_raw:
                self._check_interior_symlink(summary.project_root, Path(target_ws_raw), label="verified_workspace")
                target_ws = self._validate_path(Path(target_ws_raw), label="verified_workspace", allow_missing=True)
                if target_ws.is_dir():
                    raw_snap_kind = receipt_data.get("snapshot_kind")
                    if raw_snap_kind in (None, "", "working_tree"):
                        pin_valid = verify_tree_pin(target_ws, expected, snapshot_kind="working_tree")
                    elif raw_snap_kind == "staged_index":
                        pin_valid = verify_tree_pin(target_ws, expected, snapshot_kind="staged_index")
                    else:
                        pin_valid = False
                else:
                    pin_valid = False
            else:
                pin_valid = False
        return {
            "run_dir": summary.run_dir,
            "run_id": summary.run_id,
            "status": summary.status,
            "schema_era": summary.schema_era,
            "pin_valid": pin_valid,
            "stage_history": StateStore(rdir).stage_history() if summary.schema_era == "v2" else [],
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
        validated_roots = [self._validate_path(Path(r), label="workspace") for r in roots]
        return board_snapshot(validated_roots, needs_only=needs_only, show_all=show_all)

    def verify(
        self,
        *,
        plan_run_dir: Path,
        workspace: Path,
        base_commit: str = "HEAD",
        branch_name: str = "",
    ) -> dict[str, Any]:
        self._refuse_nested_stage()
        rdir = self._validate_path(plan_run_dir, label="plan_run_dir")
        ws = self._validate_path(workspace, label="workspace")
        if _has_symlink_under_root(ws, plan_run_dir):
            raise WorktreeError(f"refusing plan_run_dir traversing symlink inside workspace: {plan_run_dir}")
        saved = self._require_v2_run(plan_run_dir, check_routes=True, check_workspace=True)
        self._check_interior_symlink(saved.project_root, workspace, label="workspace")
        if not (saved.approved_plan_token or "").strip():
            raise PlanError(f"plan run {rdir} has no recorded approved plan token; approve the plan before verifying")
        res = verify_plan_workspace(
            run_dir=rdir,
            workspace=ws,
            registry=self.registry,
            config=self.config,
            base_commit=base_commit,
            branch_name=branch_name,
            verifier_override=self.config.verifier_route if self.explicit_verifier_override else None,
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
            "proof_notes": list(res.proof_result.verdict.notes),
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
