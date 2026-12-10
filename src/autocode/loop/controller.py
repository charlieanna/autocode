"""4-role, 4-state durable controller and shared ``verify --plan`` verification seam.

Serves BOTH unattended runs and interactive outer-agent workflows through one tiny core:
- Phase 1: ``Architect`` (single scan; optional ``--requirements-file`` skips redundant
  questions) + second-vendor ``Plan Reviewer`` hard-capped at 2 calls (zero
  ``stuck-investigation``, zero cap renewal; surfaces open concerns at ``NEEDS_INPUT``).
- Phase 2: Zero-JSON sequential ``Builder`` (advisory ``affected_paths``, never hard-reverted)
  + unified ``src/autocode/proof/`` deterministic proof (file-type-aware, ``_effective_base``
  + ``supersedes``, ``guard:`` pass-to-pass refactors, diff coverage, changed-line mutation)
  + strictly read-only second-vendor ``Verifier/QA`` fed ``SurvivingMutantMap``.
- Strict cross-vendor quota failover: tries another signed-in *different* vendor, otherwise
  transitions honestly to ``STOPPED`` (``quota_exhausted``).

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autocode.proof import (
    CommandReceipt,
    MutantRecord,
    ProofVerdict,
    SuiteResults,
    UncoveredHunk,
    build_replay_trees,
    classify_diff,
    diff_against_effective_base,
    diff_coverage,
    judge_proof,
    materialize_effective_base,
    mutation_check,
    proof_stability,
    verify,
)
from autocode.proof.baseline import remove_tree as remove_scratch_tree
from autocode.providers import (
    BackendRegistry,
    ProviderBackend,
    QuotaEvent,
    RouteSpec,
    RunnableBackend,
    RunRequest,
    RunResult,
    SubscriptionCandidate,
    choose_quota_failover,
    independence_clash,
    vendor_for_route,
)
from autocode.worktree import (
    DeliveryResult,
    GapWaiver,
    PRReceipt,
    ReceiptError,
    TaskWorktree,
    WorktreeError,
    build_pr_receipt,
    changed_paths_between,
    create_task_worktree,
    deliver_to_branch,
    diff_workspace_against_commit,
    snapshot_source_tree,
    write_pr_receipt,
)

from .lease import (
    WorkerLease,
    acquire_lease,
    clear_inflight_launch,
    heartbeat_lease,
    reconcile_inflight_launch,
    record_inflight_launch,
    release_lease,
)
from .plan import (
    MAX_PLAN_REVIEW_CALLS,
    CanonicalPlan,
    PlanError,
    PlanReviewVerdict,
    RequirementsHandoff,
    ReviewConcern,
    load_plan,
    save_plan,
    verify_approval_token,
)
from .roles import (
    ARCHITECT_SCHEMA,
    PLAN_REVIEWER_SCHEMA,
    VERIFIER_SCHEMA,
    ArchitectOutcome,
    VerifierOutcome,
    build_architect_prompt,
    build_builder_prompt,
    build_plan_reviewer_prompt,
    build_verifier_prompt,
    parse_architect_output,
    parse_plan_review_output,
    parse_verifier_output,
)
from .state import (
    MAX_REPAIR_ROUNDS,
    RoleUsage,
    RunMode,
    RunState,
    StateStore,
    StopReason,
)


@dataclass(frozen=True, slots=True)
class LoopConfig:
    """Execution routes and hard bounds for one clean-core controller instance."""

    primary_route: RouteSpec
    verifier_route: RouteSpec
    max_repair_rounds: int = 2
    stage_timeout_seconds: float = 300.0
    proof_timeout_seconds: float = 120.0
    max_mutants_per_file: int = 6
    which: Callable[[str], str | None] | None = None
    discover_subscriptions: Callable[[ProviderBackend, Path | None], Sequence[SubscriptionCandidate]] | None = None
    environ: Mapping[str, str] | None = None

    def validate(self) -> None:
        if self.max_repair_rounds < 0 or self.max_repair_rounds > MAX_REPAIR_ROUNDS:
            raise ValueError(f"max_repair_rounds must be in 0..{MAX_REPAIR_ROUNDS}")
        clash = independence_clash(self.primary_route.model, self.verifier_route.model)
        if clash is not None:
            raise ValueError(f"primary and verifier models must be independent: {clash}")
        p_vendor = vendor_for_route(self.primary_route.backend, self.primary_route.model)
        v_vendor = vendor_for_route(self.verifier_route.backend, self.verifier_route.model)
        if p_vendor == v_vendor:
            raise ValueError(
                f"cross-vendor independence required: primary ({self.primary_route.backend}/{self.primary_route.model}) "
                f"and verifier ({self.verifier_route.backend}/{self.verifier_route.model}) share vendor {p_vendor!r}"
            )


@dataclass(frozen=True, slots=True)
class UnifiedProofResult:
    """Complete deterministic proof outcome shared identically by ``run`` and ``verify --plan``."""

    source_tree_sha256: str
    changes: Mapping[str, str]
    verdict: ProofVerdict
    diff_unified: str
    framework_name: str | None


@dataclass(frozen=True, slots=True)
class VerifyPlanResult:
    """Result of interactive ``verify --plan`` (unified proof + read-only Verifier + PR receipt)."""

    passed: bool
    source_tree_sha256: str
    proof_result: UnifiedProofResult
    verifier_outcome: VerifierOutcome | None
    pr_receipt: PRReceipt | None
    unresolved_gaps: tuple[str, ...] = ()
    stop_reason: StopReason | None = None
    detail: str = ""


def _to_command_receipt(raw: Mapping[str, Any], command: str) -> CommandReceipt:
    raw_res = raw.get("results")
    suite: SuiteResults | None = None
    if isinstance(raw_res, Mapping):
        suite = SuiteResults(
            passed=tuple(str(x) for x in (raw_res.get("passed") or ())),
            failed=tuple(str(x) for x in (raw_res.get("failed") or ())),
            skipped=tuple(str(x) for x in (raw_res.get("skipped") or ())),
            collection_errors=tuple(str(x) for x in (raw_res.get("collection_errors") or ())),
            complete=bool(raw_res.get("complete", False)),
            aborted=bool(raw_res.get("aborted", False)),
        )
    raw_exit = raw.get("exit_code")
    exit_code = int(raw_exit) if isinstance(raw_exit, int) and type(raw_exit) is not bool else None
    return CommandReceipt(
        command=command,
        exit_code=exit_code,
        timed_out=bool(raw.get("timed_out", False)),
        error=str(raw.get("error") or ""),
        results=suite,
    )


def run_unified_proof(
    *,
    workspace: Path,
    plan: CanonicalPlan,
    base_commit: str,
    scratch_dir: Path | None = None,
    base_patch: bytes | None = None,
    base_patch_sha256: str | None = None,
    timeout_seconds: float = 120.0,
    max_mutants_per_file: int = 6,
) -> UnifiedProofResult:
    """Execute unified file-type-aware deterministic proof over ``workspace`` against effective base.

    Called identically by unattended ``LoopController`` and interactive ``verify_plan_workspace``.
    """
    ws = Path(workspace).resolve()
    snap = snapshot_source_tree(ws)
    diff_summary = diff_workspace_against_commit(ws, base_commit)

    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if scratch_dir is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="autocode-proof-")
        work_scratch = Path(temp_ctx.name)
    else:
        work_scratch = Path(scratch_dir).resolve()
    try:
        effective_base = materialize_effective_base(
            ws,
            base_commit,
            work_scratch / "base",
            base_patch=base_patch,
            base_patch_sha256=base_patch_sha256,
        )
        changes = diff_against_effective_base(effective_base, ws)
        diff_cls = classify_diff(changes, roots=effective_base.roots)

        candidate_blobs: dict[str, bytes] = {}
        for rel in changes:
            p = ws / rel
            if p.is_file() and not p.is_symlink():
                candidate_blobs[rel] = p.read_bytes()

        if diff_cls.kind in ("empty", "docs_only"):
            verdict = judge_proof(
                changes=changes,
                guard_only=plan.guard_only,
                allow_import_seam=plan.allow_import_seam,
                candidate_blobs=candidate_blobs,
                roots=effective_base.roots,
            )
            return UnifiedProofResult(
                source_tree_sha256=snap.sha256,
                changes=changes,
                verdict=verdict,
                diff_unified=diff_summary.unified_diff,
                framework_name=None,
            )

        replays = build_replay_trees(
            effective_base,
            work_scratch / "replays",
            candidate_workspace=ws,
            dependencies_from=ws,
        )
        ev_dir = work_scratch / "evidence"
        ev_dir.mkdir(parents=True, exist_ok=True)
        fw = verify.detect_framework(replays.candidate)

        cand_receipt: CommandReceipt | None = None
        base_with_cand_receipt: CommandReceipt | None = None
        eb_receipt: CommandReceipt | None = None
        cand_with_base_receipt: CommandReceipt | None = None
        guard_cmd_receipts: dict[str, tuple[CommandReceipt, CommandReceipt]] = {}
        mutants: list[MutantRecord] = []
        uncovered_hunks: list[UncoveredHunk] = []

        # Run explicit guard shell commands across effective_base and candidate.
        for g_idx, g in enumerate(plan.guards):
            if g.command:
                b_raw = verify.run_command(
                    g.command, replays.effective_base, ev_dir / f"guard-base-{g_idx}.log", timeout=timeout_seconds
                )
                c_raw = verify.run_command(
                    g.command, replays.candidate, ev_dir / f"guard-cand-{g_idx}.log", timeout=timeout_seconds
                )
                guard_cmd_receipts[g.command] = (
                    _to_command_receipt(b_raw, g.command),
                    _to_command_receipt(c_raw, g.command),
                )

        if fw is not None:
            cand_raw = verify.run_suite(fw, fw.suite, replays.candidate, ev_dir, "candidate", timeout=timeout_seconds)
            cand_receipt = _to_command_receipt(cand_raw, fw.suite)

            eb_raw = verify.run_suite(
                fw, fw.suite, replays.effective_base, ev_dir, "effective_base", timeout=timeout_seconds
            )
            eb_receipt = _to_command_receipt(eb_raw, fw.suite)

            cb_raw = verify.run_suite(
                fw,
                fw.suite,
                replays.candidate_with_base_tests,
                ev_dir,
                "candidate_with_base_tests",
                timeout=timeout_seconds,
            )
            cand_with_base_receipt = _to_command_receipt(cb_raw, fw.suite)

            if not plan.guard_only:
                bc_raw = verify.run_suite(
                    fw,
                    fw.suite,
                    replays.base_with_candidate_tests,
                    ev_dir,
                    "base_with_candidate_tests",
                    timeout=timeout_seconds,
                )
                base_with_cand_receipt = _to_command_receipt(bc_raw, fw.suite)

            # Diff coverage & bounded changed-line mutation strictly on product files (never mutate test files!).
            if cand_receipt.completed and cand_receipt.exit_code == 0 and diff_cls.product_files:
                file_hunks = [
                    item
                    for item in diff_coverage.hunks(diff_summary.unified_diff)
                    if item["path"] in diff_cls.product_files
                ]
                cov_spec = diff_coverage.prepare(fw, fw.suite, replays.candidate, ev_dir / "coverage")
                if cov_spec is not None and file_hunks:
                    cov_run = verify.run_command(
                        cov_spec["command"], replays.candidate, ev_dir / "coverage" / "run.log", timeout=timeout_seconds
                    )
                    if cov_run.get("exit_code") == 0:
                        if cov_spec.get("finalize"):
                            verify.run_command(
                                cov_spec["finalize"],
                                replays.candidate,
                                ev_dir / "coverage" / "finalize.log",
                                timeout=timeout_seconds,
                            )
                        cov_report = Path(cov_spec["report"])
                        if cov_report.is_file():
                            executed, missing = diff_coverage.parse(
                                cov_spec["tool"], cov_report.read_bytes(), replays.candidate
                            )
                            cov_res = diff_coverage.intersect(file_hunks, executed, missing)
                            for uncov in cov_res.get("uncovered") or ():
                                u_path = str(uncov["path"])
                                b_sha = hashlib.sha256(candidate_blobs.get(u_path, b"")).hexdigest()
                                uncovered_hunks.append(
                                    UncoveredHunk(
                                        path=u_path,
                                        start=int(uncov["start"]),
                                        end=int(uncov["end"]),
                                        uncovered_lines=tuple(int(x) for x in uncov.get("uncovered_lines") or ()),
                                        blob_sha256=b_sha,
                                    )
                                )

                # Narrow proving tests & run changed-line mutations on isolated candidate replay tree.
                proving_ids: list[str] = []
                if (
                    base_with_cand_receipt is not None
                    and base_with_cand_receipt.results is not None
                    and cand_receipt.results is not None
                ):
                    b_failed = set(base_with_cand_receipt.results.failed)
                    proving_ids = sorted(tid for tid in cand_receipt.results.passed if tid in b_failed)
                if not proving_ids and cand_receipt.results is not None:
                    proving_ids = sorted(cand_receipt.results.passed)
                narrowed = proof_stability.narrow(fw.name, fw.suite, proving_ids) if proving_ids else None
                mut_cmd = narrowed or fw.suite
                changed_lines_by_file: dict[str, list[int]] = {}
                for item in file_hunks:
                    lines = [ln for h in item["hunks"] for ln in range(int(h["start"]), int(h["end"]) + 1)]
                    if lines:
                        changed_lines_by_file[str(item["path"])] = lines
                if changed_lines_by_file and proving_ids:
                    mutants = mutation_check.run_mutations(
                        tree=replays.candidate,
                        framework_name=fw.name,
                        command=mut_cmd,
                        proving_tests=proving_ids,
                        changed_lines_by_file=changed_lines_by_file,
                        run_suite_fn=lambda cmd, lbl: verify.run_suite(
                            fw, cmd, replays.candidate, ev_dir / "mutants", lbl, timeout=min(timeout_seconds, 60.0)
                        ),
                        limit_per_file=max_mutants_per_file,
                    )
        elif plan.guard_only and guard_cmd_receipts:
            # Guard-only command refactor with no auto-detected suite framework: synthesize candidate receipt from guards.
            all_ok = all(c.completed and c.exit_code == 0 for _, c in guard_cmd_receipts.values())
            cand_receipt = CommandReceipt(command="guard-commands", exit_code=0 if all_ok else 1)

        effective_base_texts = {
            rel: effective_base.files[rel].decode("utf-8", errors="replace") for rel in effective_base.test_files
        }
        verdict = judge_proof(
            changes=changes,
            candidate_receipt=cand_receipt,
            base_with_candidate_tests_receipt=base_with_cand_receipt,
            effective_base_receipt=eb_receipt,
            candidate_with_base_tests_receipt=cand_with_base_receipt,
            superseded=plan.proof_supersedes(),
            guards=plan.proof_guards(),
            guard_command_receipts=guard_cmd_receipts or None,
            guard_only=plan.guard_only,
            allow_import_seam=plan.allow_import_seam,
            effective_base_texts=effective_base_texts,
            mutants=mutants,
            uncovered_hunks=uncovered_hunks,
            candidate_blobs=candidate_blobs,
            roots=effective_base.roots,
        )
        return UnifiedProofResult(
            source_tree_sha256=snap.sha256,
            changes=changes,
            verdict=verdict,
            diff_unified=diff_summary.unified_diff,
            framework_name=fw.name if fw is not None else None,
        )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()
        else:
            remove_scratch_tree(work_scratch / "base")
            remove_scratch_tree(work_scratch / "replays")


def _stage_schema_file(run_dir: Path, name: str, schema: Mapping[str, Any]) -> Path:
    schemas_dir = Path(run_dir).resolve() / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)
    path = schemas_dir / f"{name}.json"
    path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _record_role_usage(state: RunState, role: str, result: RunResult) -> dict[str, RoleUsage]:
    updated = dict(state.usage_by_role)
    prev = updated.get(role, RoleUsage())
    updated[role] = prev.add(
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cached_tokens=result.cached_tokens,
        cost_usd=result.cost_usd,
    )
    return updated


def _with_state(state: RunState, **updates: Any) -> RunState:
    fields = {slot: getattr(state, slot) for slot in RunState.__slots__}
    fields.update(updates)
    return RunState(**fields)


def _check_unresolved_gaps(verdict: ProofVerdict, waivers: Sequence[GapWaiver]) -> tuple[str, ...]:
    waiver_by_id = {w.gap_id: w for w in waivers if w.reason.strip()}
    unresolved: list[str] = []
    for gap in verdict.gap_map.gaps:
        w = waiver_by_id.get(gap.gap_id)
        if w is None or (gap.blob_sha256 and w.blob_sha256 != gap.blob_sha256):
            unresolved.append(f"{gap.gap_id} ({gap.path}:{gap.line} {gap.detail})")
    return tuple(unresolved)


class LoopController:
    """Durable 4-role, 4-state AutoCode controller with worker lease fencing & strict failover."""

    def __init__(
        self,
        *,
        run_dir: Path,
        registry: BackendRegistry,
        config: LoopConfig,
    ) -> None:
        config.validate()
        self.run_dir = Path(run_dir).resolve()
        self.registry = registry
        self.config = config
        self.store = StateStore(self.run_dir)

    def _run_role(
        self,
        state: RunState,
        lease: WorkerLease,
        *,
        role: str,
        route: RouteSpec,
        prompt: str,
        readonly: bool,
        schema: Mapping[str, Any] | None = None,
        report_name: str | None = None,
        allow_failover: bool = False,
    ) -> tuple[RunState, RouteSpec, RunResult]:
        """Execute one provider role under lease fencing, inflight journaling, read-only checks, and failover."""
        ws = Path(state.workspace).resolve()
        schema_path = _stage_schema_file(self.run_dir, role, schema) if schema is not None else None
        reports_dir = self.run_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        report_path = (reports_dir / f"{report_name}.json") if report_name else None

        active_route = route
        cur_state = state
        spent_set = set(cur_state.spent_backends)

        while True:
            heartbeat_lease(self.run_dir, lease)
            backend = self.registry.get(active_route.backend)
            if not isinstance(backend, RunnableBackend):
                raise RuntimeError(f"backend {active_route.backend!r} does not implement run()")
            before_snap = snapshot_source_tree(ws)
            record_inflight_launch(
                self.run_dir,
                lease,
                role=role,
                phase=cur_state.phase,
                backend=active_route.backend,
                model=active_route.model,
                readonly=readonly,
                workspace=ws,
                report_path=report_path,
            )
            req = RunRequest(
                role=role,
                route=active_route,
                workspace=ws,
                prompt=prompt,
                schema_path=schema_path,
                report_path=report_path,
                readonly=readonly,
                timeout_seconds=self.config.stage_timeout_seconds,
            )
            try:
                result = backend.run(req)
            except Exception as error:  # noqa: BLE001 - capture launch/auth errors cleanly in RunState
                clear_inflight_launch(self.run_dir, lease)
                result = RunResult(exit_code=1, error_message=str(error))
            else:
                clear_inflight_launch(self.run_dir, lease)

            # Enforce strict read-only invariant: a read-only role may NEVER mutate the workspace!
            if readonly:
                after_snap = snapshot_source_tree(ws)
                if after_snap.sha256 != before_snap.sha256:
                    dirty = changed_paths_between(before_snap, after_snap)
                    raise WorktreeError(
                        f"read-only role {role!r} ({active_route.backend}/{active_route.model}) mutated workspace: {dirty}"
                    )

            cur_state = self.store.save(
                _with_state(cur_state, usage_by_role=_record_role_usage(cur_state, role, result)),
                event=f"role_{role}_finished",
                detail={
                    "backend": active_route.backend,
                    "model": active_route.model,
                    "exit_code": result.exit_code,
                    "quota_exceeded": result.quota_exceeded,
                },
            )

            if not result.quota_exceeded:
                return cur_state, active_route, result

            # Quota exhausted: record spent backend and attempt STRICT different-vendor failover.
            spent_set.add(active_route.backend)
            cur_state = self.store.save(
                _with_state(cur_state, spent_backends=tuple(sorted(spent_set))),
                event="quota_exceeded",
                detail={"role": role, "backend": active_route.backend},
            )
            if not allow_failover:
                return cur_state, active_route, result

            roles_map = {
                "architect": self.config.primary_route,
                "builder": self.config.primary_route,
                "plan_reviewer": active_route if role == "plan_reviewer" else self.config.verifier_route,
                "verifier": active_route if role == "verifier" else self.config.verifier_route,
            }
            events = [QuotaEvent(from_backend=b) for b in sorted(spent_set)]
            decision = choose_quota_failover(
                run_backend=self.config.primary_route.backend,
                roles=roles_map,
                role=role,
                registry=self.registry,
                quota_events=events,
                which=self.config.which or shutil.which,
                discover=self.config.discover_subscriptions,
                workspace=ws,
                environ=self.config.environ if self.config.environ is not None else os.environ,
            )
            if decision.exhausted or decision.selected is None:
                return cur_state, active_route, result
            active_route = decision.selected
            cur_state = self.store.save(
                _with_state(
                    cur_state,
                    verifier_backend=active_route.backend,
                    verifier_model=active_route.model,
                ),
                event="cross_vendor_failover",
                detail={"role": role, "new_backend": active_route.backend, "new_model": active_route.model},
            )

    def _stop(
        self,
        state: RunState,
        reason: StopReason,
        detail: str,
        *,
        recovery_command: str = "",
    ) -> RunState:
        return self.store.save(
            _with_state(
                state,
                status="STOPPED",
                phase="STOPPED",
                stop_reason=reason,
                stop_detail=detail,
                recovery_command=recovery_command,
                needs_input_kind=None,
            ),
            event="run_stopped",
            detail={"stop_reason": reason, "stop_detail": detail},
        )

    def _run_phase1_planning(
        self,
        state: RunState,
        lease: WorkerLease,
        *,
        requirements: RequirementsHandoff | None = None,
        answers: Sequence[str] = (),
    ) -> RunState:
        """Phase 1: Architect draft + hard 2-call second-vendor Plan Reviewer cap."""
        cur = self.store.save(
            _with_state(
                state,
                status="RUNNING",
                phase="PLANNING",
                needs_input_kind=None,
                pending_questions=(),
                open_review_concerns=(),
            ),
            event="phase1_planning_started",
        )
        reviewer_route = RouteSpec(
            backend=cur.verifier_backend or self.config.verifier_route.backend,
            model=cur.verifier_model or self.config.verifier_route.model,
            reasoning_effort=self.config.verifier_route.reasoning_effort,
        )

        # Step 1: Architect initial draft (or gap check with --requirements-file / answers).
        next_rev = cur.plan_revision + 1
        arch_prompt = build_architect_prompt(
            cur.task,
            requirements=requirements,
            answers=answers,
            revision=next_rev,
        )
        cur, _, arch_res = self._run_role(
            cur,
            lease,
            role="architect",
            route=self.config.primary_route,
            prompt=arch_prompt,
            readonly=True,
            schema=ARCHITECT_SCHEMA,
            report_name=f"architect-r{next_rev}",
            allow_failover=False,
        )
        if arch_res.quota_exceeded:
            return self._stop(
                cur,
                "quota_exhausted",
                f"Primary Architect backend {self.config.primary_route.backend!r} hit quota.",
                recovery_command=f"autocode resume --run-dir {self.run_dir}",
            )
        if arch_res.exit_code != 0:
            return self._stop(cur, "provider_error", f"Architect failed: {arch_res.error_message}")
        try:
            arch_out: ArchitectOutcome = parse_architect_output(arch_res.final_text, revision=next_rev)
        except PlanError as error:
            return self._stop(cur, "provider_error", str(error))

        if arch_out.status == "needs_input":
            return self.store.save(
                _with_state(
                    cur,
                    status="NEEDS_INPUT",
                    phase="AWAITING_INPUT",
                    needs_input_kind="ambiguity_questions",
                    pending_questions=arch_out.questions,
                ),
                event="needs_user_answers",
                detail={"question_count": len(arch_out.questions)},
            )

        assert arch_out.plan is not None
        current_plan = arch_out.plan
        save_plan(self.run_dir, current_plan)
        cur = self.store.save(_with_state(cur, plan_revision=current_plan.revision), event="plan_drafted")

        # Step 2: Bounded second-vendor Plan Review (HARD CAP: max 2 calls total across the run!).
        prior_plan: CanonicalPlan | None = None
        prior_concerns: tuple[ReviewConcern, ...] = ()
        while cur.plan_review_calls < MAX_PLAN_REVIEW_CALLS:
            call_num = cur.plan_review_calls + 1
            rev_prompt = build_plan_reviewer_prompt(
                cur.task,
                current_plan,
                round_number=call_num,
                prior_plan=prior_plan,
                prior_concerns=prior_concerns,
            )
            cur, reviewer_route, rev_res = self._run_role(
                cur,
                lease,
                role="plan_reviewer",
                route=reviewer_route,
                prompt=rev_prompt,
                readonly=True,
                schema=PLAN_REVIEWER_SCHEMA,
                report_name=f"plan-review-{call_num}",
                allow_failover=True,
            )
            if rev_res.quota_exceeded:
                return self._stop(
                    cur,
                    "quota_exhausted",
                    "All independent second-vendor providers exhausted quota during Plan Review; "
                    "same-vendor self-approval is strictly forbidden.",
                    recovery_command=f"autocode resume --run-dir {self.run_dir}",
                )
            if rev_res.exit_code != 0:
                return self._stop(cur, "provider_error", f"Plan Reviewer failed: {rev_res.error_message}")
            try:
                verdict: PlanReviewVerdict = parse_plan_review_output(
                    rev_res.final_text,
                    round_number=call_num,
                    backend=reviewer_route.backend,
                    model=reviewer_route.model,
                )
            except PlanError as error:
                return self._stop(cur, "provider_error", str(error))

            cur = self.store.save(
                _with_state(
                    cur,
                    plan_review_calls=call_num,
                    verifier_backend=reviewer_route.backend,
                    verifier_model=reviewer_route.model,
                ),
                event="plan_review_completed",
                detail={"call": call_num, "approved": verdict.approved, "blocking": len(verdict.blocking_concerns())},
            )

            if verdict.approved:
                return self.store.save(
                    _with_state(
                        cur,
                        status="NEEDS_INPUT",
                        phase="AWAITING_APPROVAL",
                        needs_input_kind="plan_approval",
                        open_review_concerns=verdict.concerns,
                    ),
                    event="awaiting_plan_approval",
                    detail={"token": current_plan.approval_token()},
                )

            blocking = verdict.blocking_concerns()
            if cur.plan_review_calls >= MAX_PLAN_REVIEW_CALLS:
                # HARD CAP REACHED: zero stuck-investigation, zero cap renewal -> surface directly to human!
                return self.store.save(
                    _with_state(
                        cur,
                        status="NEEDS_INPUT",
                        phase="AWAITING_APPROVAL",
                        needs_input_kind="plan_approval_at_cap",
                        open_review_concerns=verdict.concerns,
                    ),
                    event="plan_review_cap_reached",
                    detail={"token": current_plan.approval_token(), "open_blocking": len(blocking)},
                )

            # Call 1 had blocking concerns -> Architect revises once (r2), then diff-locked Call 2 checks it.
            prior_plan = current_plan
            prior_concerns = blocking
            rev_next = current_plan.revision + 1
            revise_prompt = build_architect_prompt(
                cur.task,
                requirements=requirements,
                answers=answers,
                prior_plan=prior_plan,
                review_concerns=prior_concerns,
                revision=rev_next,
            )
            cur, _, rev_arch_res = self._run_role(
                cur,
                lease,
                role="architect",
                route=self.config.primary_route,
                prompt=revise_prompt,
                readonly=True,
                schema=ARCHITECT_SCHEMA,
                report_name=f"architect-r{rev_next}",
                allow_failover=False,
            )
            if rev_arch_res.quota_exceeded:
                return self._stop(
                    cur,
                    "quota_exhausted",
                    f"Primary Architect backend {self.config.primary_route.backend!r} hit quota during revision.",
                    recovery_command=f"autocode resume --run-dir {self.run_dir}",
                )
            if rev_arch_res.exit_code != 0:
                return self._stop(cur, "provider_error", f"Architect revision failed: {rev_arch_res.error_message}")
            try:
                revised_out = parse_architect_output(rev_arch_res.final_text, revision=rev_next)
            except PlanError as error:
                return self._stop(cur, "provider_error", str(error))
            if revised_out.status == "needs_input" or revised_out.plan is None:
                return self.store.save(
                    _with_state(
                        cur,
                        status="NEEDS_INPUT",
                        phase="AWAITING_INPUT",
                        needs_input_kind="ambiguity_questions",
                        pending_questions=revised_out.questions,
                    ),
                    event="needs_user_answers",
                )
            current_plan = revised_out.plan
            save_plan(self.run_dir, current_plan)
            cur = self.store.save(_with_state(cur, plan_revision=current_plan.revision), event="plan_revised")

        # Defensive fallback if resumed with review calls already at cap.
        return self.store.save(
            _with_state(
                cur,
                status="NEEDS_INPUT",
                phase="AWAITING_APPROVAL",
                needs_input_kind="plan_approval_at_cap",
            ),
            event="plan_review_cap_reached",
        )

    def _run_phase2_build_and_verify(
        self,
        state: RunState,
        lease: WorkerLease,
        plan: CanonicalPlan,
        *,
        skip_initial_build: bool = False,
        base_patch: bytes | None = None,
    ) -> RunState:
        """Phase 2: Zero-JSON sequential Builder + unified proof + strictly read-only Verifier/QA."""
        cur = state
        ws = Path(cur.workspace).resolve()
        verifier_route = RouteSpec(
            backend=cur.verifier_backend or self.config.verifier_route.backend,
            model=cur.verifier_model or self.config.verifier_route.model,
            reasoning_effort=self.config.verifier_route.reasoning_effort,
        )

        # Step 1: Sequential milestone build (zero JSON self-reports, advisory paths never hard-reverted!).
        if not skip_initial_build:
            cur = self.store.save(
                _with_state(cur, status="RUNNING", phase="BUILDING", needs_input_kind=None),
                event="phase2_building_started",
            )
            for idx in range(cur.milestone_index, len(plan.milestones)):
                ms = plan.milestones[idx]
                prompt = build_builder_prompt(cur.task, plan, ms)
                cur, _, build_res = self._run_role(
                    cur,
                    lease,
                    role="builder",
                    route=self.config.primary_route,
                    prompt=prompt,
                    readonly=False,
                    schema=None,
                    report_name=None,
                    allow_failover=False,
                )
                if build_res.quota_exceeded:
                    return self._stop(
                        cur,
                        "quota_exhausted",
                        f"Primary Builder backend {self.config.primary_route.backend!r} hit quota on {ms.id}.",
                        recovery_command=f"autocode resume --run-dir {self.run_dir}",
                    )
                if build_res.exit_code != 0:
                    return self._stop(cur, "provider_error", f"Builder failed on {ms.id}: {build_res.error_message}")
                cur = self.store.save(
                    _with_state(cur, milestone_index=idx + 1), event="milestone_built", detail={"milestone": ms.id}
                )

        # Step 2: Bounded Proof -> Read-Only Verifier/QA -> Builder Repair loop.
        while True:
            cur = self.store.save(_with_state(cur, status="RUNNING", phase="VERIFYING"), event="verification_started")
            proof_res = run_unified_proof(
                workspace=ws,
                plan=plan,
                base_commit=cur.base_commit,
                base_patch=base_patch,
                base_patch_sha256=cur.base_patch_sha256,
                timeout_seconds=self.config.proof_timeout_seconds,
                max_mutants_per_file=self.config.max_mutants_per_file,
            )
            verdict = proof_res.verdict
            self.store.append_event(
                "deterministic_proof_completed",
                {
                    "status": verdict.status,
                    "diff_kind": verdict.diff_kind,
                    "killed": verdict.gap_map.killed_count,
                    "survived": verdict.gap_map.survived_count,
                    "tree_sha": proof_res.source_tree_sha256,
                },
            )

            repair_items: list[str] = []
            if verdict.status not in ("PASS", "DOCS_ONLY"):
                repair_items.extend(verdict.failures)
                repair_items.extend(verdict.unverified)
            else:
                diff_summary = diff_workspace_against_commit(ws, cur.base_commit)
                v_prompt = build_verifier_prompt(cur.task, plan, diff_summary, verdict)
                try:
                    cur, verifier_route, v_res = self._run_role(
                        cur,
                        lease,
                        role="verifier",
                        route=verifier_route,
                        prompt=v_prompt,
                        readonly=True,
                        schema=VERIFIER_SCHEMA,
                        report_name=f"verifier-r{cur.repair_round}",
                        allow_failover=True,
                    )
                except WorktreeError as error:
                    return self._stop(cur, "worktree_error", str(error))

                if v_res.quota_exceeded:
                    return self._stop(
                        cur,
                        "quota_exhausted",
                        "All independent second-vendor providers exhausted quota during Verifier/QA; "
                        "same-vendor self-approval is strictly forbidden.",
                        recovery_command=f"autocode resume --run-dir {self.run_dir}",
                    )
                if v_res.exit_code != 0:
                    return self._stop(cur, "provider_error", f"Verifier/QA failed: {v_res.error_message}")
                try:
                    v_out: VerifierOutcome = parse_verifier_output(
                        v_res.final_text,
                        backend=verifier_route.backend,
                        model=verifier_route.model,
                    )
                except PlanError as error:
                    return self._stop(cur, "provider_error", str(error))

                unresolved = _check_unresolved_gaps(verdict, v_out.gap_waivers)
                if v_out.approved and not unresolved:
                    # Deliver verified source snapshot to task branch & write source-pinned PR receipt!
                    task_wt = TaskWorktree(
                        project_root=Path(cur.project_root),
                        worktree_path=ws,
                        branch_name=cur.branch_name,
                        base_commit=cur.base_commit,
                        slug=ws.name,
                    )
                    delivery: DeliveryResult = deliver_to_branch(
                        task_wt,
                        f"AutoCode verified: {cur.task[:72]}",
                        expected_tree_sha256=proof_res.source_tree_sha256,
                    )
                    receipt = build_pr_receipt(
                        workspace=ws,
                        mode="run",
                        run_id=cur.run_id,
                        plan_token=cur.approved_plan_token or plan.approval_token(),
                        base_commit=cur.base_commit,
                        head_commit=delivery.commit_sha,
                        branch_name=cur.branch_name,
                        source_tree_sha256=proof_res.source_tree_sha256,
                        proof_verdict=verdict,
                        verifier_backend=verifier_route.backend,
                        verifier_model=verifier_route.model,
                        verifier_approved=True,
                        changed_files=tuple(proof_res.changes.keys()),
                        waivers=v_out.gap_waivers,
                        usage_by_role={r: u.to_dict() for r, u in cur.usage_by_role.items()},
                    )
                    write_pr_receipt(receipt, self.run_dir, title=cur.task[:100], summary=v_out.summary)
                    return self.store.save(
                        _with_state(
                            cur,
                            status="DONE",
                            phase="COMPLETE",
                            verified_tree_sha256=proof_res.source_tree_sha256,
                            delivered_commit_sha=delivery.commit_sha,
                            verifier_backend=verifier_route.backend,
                            verifier_model=verifier_route.model,
                        ),
                        event="run_completed",
                        detail={"commit": delivery.commit_sha, "tree_sha": proof_res.source_tree_sha256},
                    )

                for finding in v_out.blocking_findings():
                    repair_items.append(
                        f"[{finding.id}] {finding.path}:{finding.line} {finding.detail}"
                        + (f" (failing_input: {finding.failing_input})" if finding.failing_input else "")
                    )
                for gap_msg in unresolved:
                    repair_items.append(f"Unresolved proof gap (add test or fix): {gap_msg}")
                if not repair_items:
                    repair_items.append(v_out.summary or "Verifier requested rework without approving.")

            # Bounded repair loop: max_repair_rounds (no AutoResolver, every repair re-runs proof!).
            if cur.repair_round >= cur.max_repair_rounds:
                return self._stop(
                    cur,
                    "repair_cap_reached",
                    f"Reached max_repair_rounds ({cur.max_repair_rounds}) with remaining issues: "
                    + "; ".join(repair_items[:5]),
                    recovery_command=f"autocode resume --run-dir {self.run_dir}",
                )

            next_round = cur.repair_round + 1
            cur = self.store.save(
                _with_state(cur, status="RUNNING", phase="BUILDING", repair_round=next_round),
                event="repair_round_started",
                detail={"round": next_round, "items": repair_items[:10]},
            )
            repair_prompt = build_builder_prompt(
                cur.task,
                plan,
                plan.milestones[-1],
                repair_feedback=repair_items,
            )
            cur, _, fix_res = self._run_role(
                cur,
                lease,
                role="builder",
                route=self.config.primary_route,
                prompt=repair_prompt,
                readonly=False,
                schema=None,
                report_name=None,
                allow_failover=False,
            )
            if fix_res.quota_exceeded:
                return self._stop(
                    cur,
                    "quota_exhausted",
                    f"Primary Builder backend {self.config.primary_route.backend!r} hit quota during repair round {next_round}.",
                    recovery_command=f"autocode resume --run-dir {self.run_dir}",
                )
            if fix_res.exit_code != 0:
                return self._stop(cur, "provider_error", f"Builder repair failed: {fix_res.error_message}")

    def start(
        self,
        *,
        project_root: Path,
        task: str,
        mode: RunMode = "unattended",
        base_ref: str = "HEAD",
        requirements: RequirementsHandoff | None = None,
        run_id: str | None = None,
        worktrees_root: Path | None = None,
        base_patch: bytes | None = None,
    ) -> RunState:
        """Start a fresh run in an isolated Git worktree and execute Phase 1 planning."""
        rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
        task_wt = create_task_worktree(
            project_root,
            task,
            base_ref=base_ref,
            worktrees_root=worktrees_root,
            suffix_seed=rid,
        )
        patch_sha = hashlib.sha256(base_patch).hexdigest() if base_patch is not None else None
        lease = acquire_lease(self.run_dir, rid)
        self.store.bind_lease(lease)
        try:
            init_state = RunState(
                schema_version=2,
                run_id=rid,
                task=task.strip(),
                status="RUNNING",
                phase="INIT",
                mode=mode,
                project_root=str(task_wt.project_root),
                workspace=str(task_wt.worktree_path),
                branch_name=task_wt.branch_name,
                base_commit=task_wt.base_commit,
                base_patch_sha256=patch_sha,
                max_repair_rounds=self.config.max_repair_rounds,
                primary_backend=self.config.primary_route.backend,
                primary_model=self.config.primary_route.model,
                verifier_backend=self.config.verifier_route.backend,
                verifier_model=self.config.verifier_route.model,
                lease_epoch=lease.lease_epoch,
            )
            saved = self.store.save(
                init_state, event="run_started", detail={"mode": mode, "branch": task_wt.branch_name}
            )
            return self._run_phase1_planning(saved, lease, requirements=requirements)
        finally:
            self.store.bind_lease(None)
            release_lease(self.run_dir, lease)

    def answer_questions(
        self,
        answers: Sequence[str],
        *,
        requirements: RequirementsHandoff | None = None,
    ) -> RunState:
        """Supply user answers to ``NEEDS_INPUT (ambiguity_questions)`` and resume Phase 1 planning."""
        cur = self.store.load()
        if cur.status != "NEEDS_INPUT" or cur.needs_input_kind != "ambiguity_questions":
            raise PlanError(f"run is not awaiting ambiguity answers (status={cur.status}, kind={cur.needs_input_kind})")
        lease = acquire_lease(self.run_dir, cur.run_id)
        self.store.bind_lease(lease)
        try:
            return self._run_phase1_planning(cur, lease, requirements=requirements, answers=answers)
        finally:
            self.store.bind_lease(None)
            release_lease(self.run_dir, lease)

    def approve_plan(
        self,
        submitted_token: str,
        *,
        base_patch: bytes | None = None,
    ) -> RunState:
        """Verify exact SHA-256 plan approval token and proceed (``DONE`` if ``plan_only``, else Phase 2)."""
        cur = self.store.load()
        if cur.status != "NEEDS_INPUT" or cur.needs_input_kind not in ("plan_approval", "plan_approval_at_cap"):
            raise PlanError(f"run is not awaiting plan approval (status={cur.status}, kind={cur.needs_input_kind})")
        plan = load_plan(self.run_dir, revision=cur.plan_revision)
        verified_token = verify_approval_token(plan, submitted_token)

        lease = acquire_lease(self.run_dir, cur.run_id)
        self.store.bind_lease(lease)
        try:
            save_plan(self.run_dir, plan, approved=True)
            approved_state = self.store.save(
                _with_state(
                    cur,
                    status="RUNNING",
                    approved_plan_token=verified_token,
                    needs_input_kind=None,
                ),
                event="plan_approved",
                detail={"token": verified_token},
            )
            if approved_state.mode == "plan_only":
                return self.store.save(
                    _with_state(approved_state, status="DONE", phase="COMPLETE"),
                    event="plan_only_completed",
                    detail={"token": verified_token},
                )
            return self._run_phase2_build_and_verify(approved_state, lease, plan, base_patch=base_patch)
        finally:
            self.store.bind_lease(None)
            release_lease(self.run_dir, lease)

    def resume(self, *, base_patch: bytes | None = None) -> RunState:
        """Crash-safe resume: reclaims dead lease, reconciles any interrupted launch, and continues cleanly."""
        cur = self.store.load()
        if cur.status in ("DONE", "NEEDS_INPUT"):
            return cur
        ws = Path(cur.workspace).resolve()
        lease = acquire_lease(self.run_dir, cur.run_id)
        self.store.bind_lease(lease)
        try:
            rec = reconcile_inflight_launch(self.run_dir, ws)
            skip_build = False
            if rec is not None:
                self.store.append_event(
                    "inflight_reconciled",
                    {"role": rec.launch.role, "action": rec.action, "detail": rec.detail},
                )
                clear_inflight_launch(self.run_dir, lease)
                if rec.action == "resume_verify" and rec.launch.role == "builder":
                    skip_build = True

            if cur.approved_plan_token:
                plan = load_plan(self.run_dir, approved=True)
                resumed = self.store.save(
                    _with_state(cur, status="RUNNING", stop_reason=None, stop_detail=""),
                    event="run_resumed",
                    detail={"skip_initial_build": skip_build},
                )
                return self._run_phase2_build_and_verify(
                    resumed,
                    lease,
                    plan,
                    skip_initial_build=skip_build,
                    base_patch=base_patch,
                )
            resumed = self.store.save(
                _with_state(cur, status="RUNNING", stop_reason=None, stop_detail=""),
                event="run_resumed",
            )
            return self._run_phase1_planning(resumed, lease)
        finally:
            self.store.bind_lease(None)
            release_lease(self.run_dir, lease)

    def stop(self, detail: str = "Stopped by user.") -> RunState:
        """Transition the run cleanly to ``STOPPED`` (``user_stopped``)."""
        cur = self.store.load()
        lease = acquire_lease(self.run_dir, cur.run_id)
        self.store.bind_lease(lease)
        try:
            return self._stop(cur, "user_stopped", detail)
        finally:
            self.store.bind_lease(None)
            release_lease(self.run_dir, lease)


def verify_plan_workspace(
    *,
    run_dir: Path,
    workspace: Path,
    registry: BackendRegistry,
    config: LoopConfig,
    base_commit: str = "HEAD",
    branch_name: str = "",
    base_patch: bytes | None = None,
    base_patch_sha256: str | None = None,
) -> VerifyPlanResult:
    """Interactive ``autocode verify --plan RUN`` sharing the exact proof & read-only Verifier seam as ``run``."""
    config.validate()
    rdir = Path(run_dir).resolve()
    ws = Path(workspace).resolve()
    plan = load_plan(rdir, approved=True)
    plan_token = plan.approval_token()
    run_id = rdir.name

    proof_res = run_unified_proof(
        workspace=ws,
        plan=plan,
        base_commit=base_commit,
        base_patch=base_patch,
        base_patch_sha256=base_patch_sha256,
        timeout_seconds=config.proof_timeout_seconds,
        max_mutants_per_file=config.max_mutants_per_file,
    )
    if proof_res.verdict.status not in ("PASS", "DOCS_ONLY"):
        detail = "; ".join([*proof_res.verdict.failures, *proof_res.verdict.unverified])
        return VerifyPlanResult(
            passed=False,
            source_tree_sha256=proof_res.source_tree_sha256,
            proof_result=proof_res,
            verifier_outcome=None,
            pr_receipt=None,
            detail=detail or f"deterministic proof returned {proof_res.verdict.status}",
        )

    # Strictly read-only second-vendor Verifier/QA with strict cross-vendor quota failover!
    diff_summary = diff_workspace_against_commit(ws, base_commit)
    v_prompt = build_verifier_prompt(plan.summary, plan, diff_summary, proof_res.verdict)
    schema_path = _stage_schema_file(rdir, "verify_plan_verifier", VERIFIER_SCHEMA)
    report_path = rdir / "reports" / "verify-plan-verifier.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)

    active_route = config.verifier_route
    spent: set[str] = set()
    usage_by_role: dict[str, dict[str, int | float | None]] = {}

    while True:
        before_snap = snapshot_source_tree(ws)
        backend = registry.get(active_route.backend)
        if not isinstance(backend, RunnableBackend):
            raise RuntimeError(f"backend {active_route.backend!r} does not implement run()")
        res = backend.run(
            RunRequest(
                role="verifier",
                route=active_route,
                workspace=ws,
                prompt=v_prompt,
                schema_path=schema_path,
                report_path=report_path,
                readonly=True,
                timeout_seconds=config.stage_timeout_seconds,
            )
        )
        after_snap = snapshot_source_tree(ws)
        if after_snap.sha256 != before_snap.sha256:
            return VerifyPlanResult(
                passed=False,
                source_tree_sha256=proof_res.source_tree_sha256,
                proof_result=proof_res,
                verifier_outcome=None,
                pr_receipt=None,
                stop_reason="worktree_error",
                detail=f"read-only Verifier mutated workspace: {changed_paths_between(before_snap, after_snap)}",
            )
        prev = usage_by_role.get("verifier")
        usage_by_role["verifier"] = {
            "calls": int(prev["calls"] or 0) + 1 if prev else 1,
            "input_tokens": int(prev["input_tokens"] or 0) + res.input_tokens if prev else res.input_tokens,
            "output_tokens": int(prev["output_tokens"] or 0) + res.output_tokens if prev else res.output_tokens,
            "cached_tokens": int(prev["cached_tokens"] or 0) + res.cached_tokens if prev else res.cached_tokens,
            "cost_usd": res.cost_usd,
        }
        if not res.quota_exceeded:
            break
        spent.add(active_route.backend)
        roles_map = {"builder": config.primary_route, "verifier": active_route}
        decision = choose_quota_failover(
            run_backend=config.primary_route.backend,
            roles=roles_map,
            role="verifier",
            registry=registry,
            quota_events=[QuotaEvent(from_backend=b) for b in sorted(spent)],
            which=config.which or shutil.which,
            discover=config.discover_subscriptions,
            workspace=ws,
            environ=config.environ if config.environ is not None else os.environ,
        )
        if decision.exhausted or decision.selected is None:
            return VerifyPlanResult(
                passed=False,
                source_tree_sha256=proof_res.source_tree_sha256,
                proof_result=proof_res,
                verifier_outcome=None,
                pr_receipt=None,
                stop_reason="quota_exhausted",
                detail="All independent second-vendor Verifier backends hit quota.",
            )
        active_route = decision.selected

    if res.exit_code != 0:
        return VerifyPlanResult(
            passed=False,
            source_tree_sha256=proof_res.source_tree_sha256,
            proof_result=proof_res,
            verifier_outcome=None,
            pr_receipt=None,
            stop_reason="provider_error",
            detail=res.error_message,
        )

    v_out = parse_verifier_output(res.final_text, backend=active_route.backend, model=active_route.model)
    unresolved = _check_unresolved_gaps(proof_res.verdict, v_out.gap_waivers)
    if not v_out.approved or unresolved:
        return VerifyPlanResult(
            passed=False,
            source_tree_sha256=proof_res.source_tree_sha256,
            proof_result=proof_res,
            verifier_outcome=v_out,
            pr_receipt=None,
            unresolved_gaps=unresolved,
            detail=v_out.summary or "Verifier did not approve or gaps remain unresolved.",
        )

    try:
        receipt = build_pr_receipt(
            workspace=ws,
            mode="verify_plan",
            run_id=run_id,
            plan_token=plan_token,
            base_commit=diff_summary.base_commit,
            head_commit="",
            branch_name=branch_name or "working-tree",
            source_tree_sha256=proof_res.source_tree_sha256,
            proof_verdict=proof_res.verdict,
            verifier_backend=active_route.backend,
            verifier_model=active_route.model,
            verifier_approved=True,
            changed_files=tuple(proof_res.changes.keys()),
            waivers=v_out.gap_waivers,
            usage_by_role=usage_by_role,
        )
    except ReceiptError as error:
        return VerifyPlanResult(
            passed=False,
            source_tree_sha256=proof_res.source_tree_sha256,
            proof_result=proof_res,
            verifier_outcome=v_out,
            pr_receipt=None,
            detail=str(error),
        )
    write_pr_receipt(receipt, rdir, title=plan.summary[:100], summary=v_out.summary)
    return VerifyPlanResult(
        passed=True,
        source_tree_sha256=proof_res.source_tree_sha256,
        proof_result=proof_res,
        verifier_outcome=v_out,
        pr_receipt=receipt,
        detail=v_out.summary,
    )
