"""The typed shape of run state (#695, AGENTS.md rule 4).

Run state is still written as a plain dict; this module names every key it
uses so a reader can tell who writes a field and who reads it. Replacing the
dict in one module at a time is the next step; until then the dict stays the
runtime and this is the contract beside it. Consumers import ``RunState`` only
under ``TYPE_CHECKING`` with a relative import, so installed and flat imports
do not load this contract merely to resolve an annotation.

Prefer existing keys. If you must add one, add it here with its writer and
reader in the same change; ``tests/test_run_state.py`` fails on a key tools/
touches that is not named here.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict


class InteractionTiming(TypedDict):
    """The timing record written by interaction_timing and read by the view.

    Keep its shape beside RunState so the contract does not import a writer.
    The display maps carry the first display time of each shown plan token and
    question id, written only by interaction_timing at the presented boundary
    and read by the delivery timing record; their absence marks a record begun
    before per-request displays existed, whose human wait stays unknown.
    """

    launched_at: str
    first_question_at: str | None
    first_plan_at: str | None
    first_builder_at: str | None
    plan_displays: NotRequired[dict[str, str]]
    question_displays: NotRequired[dict[str, str]]


class RequirementsObservationSeal(TypedDict, total=False):
    """Local optional data cache, never portable proof or current execution authority.

    job_source's fresh Requirements or Planner launch marks pending; acceptance seals
    it through requirements_observations. Requirements report repair seals on its
    retained repair record, bound to the original pending marker and core repair
    history; original execution artifacts remain the data source. Planner seals
    hold suite observations for the approval view only.
    Legacy/replay/recovered records are not upgraded. Sealed paths are relative
    to the owned run's context directory and are omitted from replay projections.
    """

    status: Literal["pending", "sealed"]
    path: str
    sha256: str


class StageObservationMetadata(TypedDict, total=False):
    """Optional subset of the existing dictionary stage records, with ownership above."""

    requirements_observations: RequirementsObservationSeal
    # report_source writes a trailing-comma normalization receipt; response_text retains
    # its exact source. Ordinary schema/evidence admission still owns acceptance.
    syntax_corrections: dict
    # autoplanner.requirements_checks writes the mechanical ambiguity-audit ref-kind relabels it
    # applied before the gate (#3975); each names the dimension, the old/new status and its refs.
    audit_relabels: list
    repair_session_mode: str
    repair_fresh_reason: str


class FixtureState(TypedDict, total=False):
    """Test-only fixture sub-envelope owned by ``autocode_fixture_state`` (#3468)."""

    accepted: Any
    attempt: Any
    interventions: Any
    model_confirm_mode: Any
    model_reconcile_proposed: Any
    model_reconcile_reads: Any
    model_reconcile_role: Any
    monitor: Any
    pause_reconcile_reads: Any
    saved_diff: Any
    verification: Any


# Every key tools/ reads or writes on a run state dict.
# Generated from the source; add a new one here in the same change that introduces it.
# scope_exclusion_corrections (#2467): person-authorized exact rewords of authenticated
# peer exclusions. Written only by autocode_goal_lifecycle.install_draft (through
# autocode_scope_question.record_installed_corrections, which validates each declared
# reword independently of the revision guard: saved person basis, current authenticated
# assignment, exact current boundary text, same-peer replacement present in the installed
# body); read only by autocode_scope_question.effective_exclusions, which re-binds every
# receipt to the workspace-scope identity, the turn and the assignment-membership digest
# it was recorded under.
KEYS: frozenset[str] = frozenset(
    {
        "_authorized_bound_change",
        "_fixture",
        "scope_exclusion_corrections",
        "runner",
        "acceptance_criteria",
        "acceptance_tests",
        "active_runner_check",
        "active_seconds",
        "active_stage",
        "active_stage_workers",
        "affected_paths",
        "agent_request",
        "alive",
        "answer",
        "answers",
        "applied_interventions",
        "assignment_scope_corrections",
        "automatic_capacity_recoveries",
        "automatic_permission_recoveries",
        "automatic_rate_limit_recoveries",
        "automatic_recoveries_since_resume",
        "automatic_timeout_recoveries",
        "base_commit",
        "brief_feedback",
        "builder_diff_reviews",
        "builder_failure_hold",
        "builder_retries",
        "builder_retry_decisions",
        "builder_retry_key",
        "build_worktree",
        "changed_code_fallback",
        "changed_files",
        "changeset_approval",
        "checked",
        "checkpoint_continuation",
        "checkpoint_history",
        "checkpoint_restores",
        "clarification_episode",
        "code_checkpoints",
        "git_delivery",
        "completed_at",
        "completion_archive",
        "completion_actor",
        "completion_sent_back",
        "configuration_changes",
        "consecutive_timeout_recoveries",
        "consultation_reports",
        "continued",
        "contract",
        "contract_history",
        "conversation_handoff",
        "conversation_id",
        "created_at",
        "criteria_revision",
        "current_task",
        "decisions",
        "deferred_backlog",
        "deferred_obligations",
        "dependency_wait",
        "design_check",
        "design_constraint",
        "design_input_changes",
        "design_intake",
        "design_review",
        "diagnosis_request",
        "diff_ref",
        "direct_rework_assignments",
        "discovery_summary",
        "displayed_goal",
        "displayed_handoff",
        "displayed_review",
        "efficiency_observations",
        "engine",
        "error",
        "events",
        "evidence_export",
        "evidence_locations",
        "execution_checkpoints",
        "execution",
        "fail_first_corrections",
        "failure_history",
        "failure_retry_authorizations",
        "figma_file",
        "final_audit_request",
        "final_decision",
        "findings_ledger",
        "findings_seq",
        "finished_at",
        "generated_sources_at_start",
        "goal_base_check",
        "goal_contract",
        "history",
        "human_review_archive",
        "human_reviews",
        "implementation",
        "implementation_handoffs",
        "inherited_spend",
        "input",
        "intake_input_hash",
        "intervention_ack_pending",
        "interaction_timing",
        "intervention_capability",
        "investigation",
        "investigation_refresh",
        "implementation_discrepancies",
        "investigation_request",
        "iteration",
        "job_failure",
        "job_retry_authorization",
        "kept_code",
        "key",
        "kind",
        "lanes",
        "last_decision",
        "launch_sources",
        "machine_resolutions",
        "manifest_sha256",
        "metadata",
        "migration",
        "milestone_activation_requests",
        "milestone_blocker",
        "milestone_carry_forward",
        "milestone_progress",
        "missing_prerequisites",
        "models",
        "name",
        "needs",
        "next_action",
        "next_stage",
        "no_progress_batches",
        "no_progress_reports",
        "orchestration_batch",
        "orchestration_history",
        "output",
        "outputs",
        "package_outside_at_launch",
        "parent_batch",
        "parent_run",
        "pause",
        "pause_acknowledgements",
        "pause_intent",
        "pause_requested",
        "paused_at",
        "pending_builder_failure",
        "pending_context_metrics",
        "pending_planning_artifacts",
        "pending_planning_outputs",
        "pending_questions",
        "pending_report_repair",
        "permission_reuse_context",
        "permission_reuses",
        "phase",
        "plan",
        "plan_command_roles",
        "plan_source",
        "planned_check_reworks",
        "planning",
        "planning_artifact_history",
        "planning_artifact_reconciliation",
        "planning_artifacts",
        "planning_final",
        "planning_final_archive",
        "planning_history",
        "planning_iteration",
        "planning_migrations",
        "pre_goal_checkpoint",
        "private_source_exceptions",
        "progress",
        "progress_checkpoint",
        "progress_messages",
        "progress_sequence",
        "progressive",
        "project_memory",
        "project_notes",
        "project_worked_in_place",
        "project_workspace",
        "prompts_hash",
        "pull_request_request",
        "reasoning_escalations",
        "reasoning_exhaustion_recoveries",
        "reconciliation_notes",
        "recovery",
        "recovery_context",
        "recovery_context_archive",
        "recovery_grants",
        "regression_baseline",
        "regression_proof",
        "regression_proofs",
        "regression_settled_timeouts",
        "repair_plan",
        "report_repair_archive",
        "reported_check_reruns",
        "report_repair_history",
        "report_repair_lifetime_attempts",
        "reports",
        "replay_result",
        "requirements_artifact_token",
        "requirements_body",
        "requirements_handoff",
        "requirements_history",
        "requirements_overlap",
        "requirements_overlap_history",
        "requirements_triage",
        "resolution_history",
        "resolution_request",
        "resolve_repair_history",
        "resolve_repair_request",
        "resolver",
        "resolver_human_proposal",
        "resolver_human_request",
        "retained_candidate_handoffs",
        "review",
        "review_only",
        "run_dir",
        "runner_readiness",
        "session_rotations",
        "sessions",
        "settings",
        "setup_check_retries",
        "source_link_recovery",
        "source_log",
        "source_revision",
        "source_catalog_receipt",
        "source_snapshot",
        "stages",
        "stage_skips",
        "status",
        "stop_intent",
        "stop_reason",
        "stuck_investigation",
        "stuck_investigations",
        "superseded_corrections",
        "targeted_consultation",
        "task",
        "task_archive",
        "task_branch",
        "task_id",
        "task_preflight",
        "task_sha256",
        "tasks",
        "test_homes",
        "turns",
        "ui_run",
        "uncertain_artifacts",
        "unit_handoffs",
        "unresolved_findings",
        "user_events",
        "user_request",
        "validation",
        "validation_archive",
        "validation_only_rounds",
        "validator_rechecks",
        "verification_count",
        "verifications",
        "version",
        "visual_acceptance_receipts",
        "workflow",
        "workspace",
        "workspace_scope",
        "workspace_bootstrap",
    }
)


class RunState(TypedDict, total=False):
    """What a run state dict holds. total=False: most keys appear only sometimes.

    Writers and readers are named for the core keys; a stage-local key names its
    module. ``version`` is the state shape version (2 or 3).
    """

    # --- core (status view / most stages) ---
    version: int  # written at run start; read by every loader
    task: str  # the original request; read by goals, briefing
    task_sha256: str  # written by task_input.assign; run_view derives it from saved text, including legacy runs
    task_id: str  # current task id; written by goals
    workspace: str  # the project (or task worktree) root
    # workspace_scope_state.record owns external work. planning_scope owns its
    # optional pending_handoff/resumed_handoff; action_scope consumes the exact
    # completed report after authenticated assignment, without another model call.
    workspace_scope: dict
    changeset_approval: dict  # changeset_barrier.approve writes exact set/standalone grant; checkpoint publication and execution guard read it
    project_workspace: str  # the project a task worktree belongs to
    # The folder a launch selected that held no Git repository, and the project AutoCode created to
    # run in: {selected, project}, equal when an empty folder became the project itself, with
    # first_commit when the folder was a repository with no commit and nothing of the person's, and kept_files
    # when a folder of the person's code was made a repository where it is (autocode_folder_adoption). Written once
    # by autocode_run_setup when it bootstraps; read only by autocode_chat_history, which says so once
    # in the conversation instead of leaving a client to infer it from workspace (#1908).
    workspace_bootstrap: dict
    project_memory: dict  # project_memory_lifecycle owns launch input/tags/publication; Requirements reads context
    project_notes: dict  # project_notes_lifecycle owns the launch input and the completion path's notes; Requirements, Planner, Investigator read it
    run_dir: str  # this run's .autocode/runs/<id>
    status: str  # RUNNING / PAUSED_* / TASK_COMPLETE; written by the runner
    phase: str  # PLANNING / EXECUTING / ...; written by the runner
    stop_reason: str  # why a pause happened; read by explain/status
    paused_at: str  # pause/owner writers; read and cleared by run_setup on resume
    iteration: int  # the planning/execution iteration
    next_stage: str | None  # controller queues a stage; completion clears it
    sessions: dict  # provider session ids by role
    history: list  # finished stage records (autocode_run_view)
    # provider_launch freezes optional execution_identity per attempt; usage exposes
    # the bounded facts and qualify_routes records them without legacy backfill.
    stages: list  # runner's saved dict records; optional data metadata: StageObservationMetadata
    # Stages the runner itself passed over, one {stage, after, reason, covered_by} each: written only where the
    # Builder's exit hands its work to review_checkpoint (autocode_workflow.builder_review_stage), read only by
    # autocode_stage_decisions.view beside the skips it reconstructs. A run saved before it existed has none.
    stage_skips: list[dict]
    active_stage: dict | None  # the in-flight stage record
    # configure writes settings.allowed_models_by_backend: dict[str, list[str] | None],
    # the external backends' start-time allowed-model choices; route_pool reads them during recovery.
    settings: dict  # roles, budgets, engine, workflow mode; configure owns effort_origins (reviewer effort policy)
    prompts_hash: str  # written once by run_setup; read by run_view/evidence_export; launch prompt set
    acceptance_criteria: list  # the approved criteria; written by goals
    # Original tests the runner sent back to plan review as supersedes entries, once each; written and read only by
    # autocode_superseded_correction (#2748 follow-up).
    superseded_corrections: list
    # Out-of-scope Builder edits the runner sent back to plan review as widened milestone affected_paths, once per
    # path; written and read only by autocode_scope_correction (#4377).
    assignment_scope_corrections: list[dict]
    # Unrunnable check prerequisites recorded at check-could-not-start stops; written and cleared through
    # autocode_run_status, read by autocode_run_view (#4377).
    missing_prerequisites: list[dict]
    # Bug-fix milestones the regression proof could never accept, merged into one with a test: criterion at install,
    # or a saved approved plan sent back to planning, once per contract revision; written by
    # autocode_goal_lifecycle.install_draft and autocode_fail_first.send_back, read by send_back (#3962).
    fail_first_corrections: list
    # Builder rounds the runner queued because an approved plan check failed on the candidate, bounded per
    # command; written by autocode_planned_check_rework, read there and by autocode_resolver_recovery.
    planned_check_reworks: list
    # Reviewer stages the runner started again because a check the reviewer reported did not pass its clean
    # replay, once for each source; written and read only by autocode_reported_check_rerun.
    reported_check_reruns: list
    # A person's reports that the built code departs from the approved plan, each bound to that plan's token, the
    # task and the source revision (#3045); written only by autocode_implementation_discrepancy.record, read there
    # for the reviewers' context packet (autocode_stage_context) and the status view's implementation_discrepancy.
    implementation_discrepancies: list
    acceptance_tests: dict  # spec-first receipts/history, wrong_implementations study (#3977) and its redirect, contract-bound pending test names/evidence repair and bounded Tester rewrites; route pins, job qualifies receipts; read by job/check/run_view
    # autocode_acceptance_verification_retry owns nested verification_retry and verification_retries:
    # pinned completed reports, local retry counts and preserved failures; dispatch and public resume consume them.
    criteria_revision: str | None  # hash of the criteria; follow_up clears it before a fresh plan
    # The approved contract; written by goals. A revision loaded with --goal-file also names that file in
    # its record's plan_file (autocode_goal_file writes it, and reads it for the approval stop;
    # autocode_plan_file_origin reads it for run_view's approved_contract and the evidence report).
    goal_contract: dict | None
    current_task: dict | None  # the task the Builder is on
    user_events: list  # classification_recovery retains resumed repair boundary history; goals writes answers/approvals; gate_chat/plan_chat/run_messages write bound conversational intent/reply_after/forwarded receipts; technical_questions and timeouts append receipts
    answers: dict  # question id -> answer text
    pending_questions: list  # lifecycle writes questions; operational_change pins offered timeout settings
    user_request: dict | None  # a pending decision request
    validation: dict | None  # the latest independent validation (autoreview)
    validation_archive: list  # superseded validations
    # One {attempt, frontier, at} per admitted validation-only Validator round; appended and read only by
    # autocode_validation_rounds.admit (via its KEY constant, which the key scan in tests/test_run_state.py follows).
    validation_only_rounds: list[dict]
    findings_ledger: list  # open/closed findings (autocode_findings)
    implementation: dict | None  # the Builder build-candidate record
    # What the run a checkpoint continuation restored from spent: {usd, unpriced_stages, partial_stages}
    # (written by autocode_checkpoint_continuation.create; read by autocode_cost, so the money cap counts it).
    inherited_spend: dict
    base_commit: str  # the revision a bug fix is proven against
    # What a package run's checkout held outside the package at launch that base_commit cannot hold (an
    # untracked Git repository, a submodule's uncommitted work): {path: added or modified}, {} when nothing.
    # Written once by autocode_package_writes.at_launch, in every new package run once its base is saved
    # (autocode_run_setup, or autocode_regression.start for an in-place run and one that found its checkout
    # busy); read only by autocode_package_writes, whose check leaves out what it names while it is still a
    # Git repository. A package run started before the record existed has none: its check leaves out every
    # nested repository and submodule work it finds.
    package_outside_at_launch: dict[str, str]

    # --- recovery / diagnosis ---
    recovery_context: dict | None  # what the last pause knew (autocode_recovery)
    # Pending Resolver request; resolver_recovery.retain_diagnosis writes its
    # diagnosis_binding, read by autopilot.queue_resolution before reuse.
    resolution_request: dict | None
    resolve_repair_request: dict | None  # autocode_resolve_repair_job writes/pops active request
    resolve_repair_history: list  # autocode_resolve_repair_job appends outcomes; planning_calls reads
    stuck_investigation: dict  # stuck_job writes a request; removed when no investigation is active
    stuck_investigations: list  # history; planning_advice binds planning advice, never the spent retry identity
    # autocode_report_repair_queue.queue writes it for a rejected completed report (autocode.reject_completed_stage,
    # native PlanningCalls.reject), stage_recovery for truncated reviews and missing executed-event evidence;
    # execute_report_repair runs it, repaired_result, the resume and recovery archives and native
    # PlanningCalls.archive_rerouted_repair (its route changed) consume it;
    # stuck_job holds and restores it around an investigation.
    # Queue owns pinned original_error; repair prompts retain it beside the latest error.
    # Requirements chat reads original.events for provisional display during repair.
    pending_report_repair: dict
    uncertain_artifacts: list  # attempts whose cleanup is unverified
    job_failure: dict  # job_failure writes the classified failure; quota_route reads it
    failure_history: dict  # failure identity -> attempts (builder_failure)
    builder_retries: dict  # retry allowances by lane
    builder_diff_reviews: list[dict]  # autocode_diff_review: one row per Builder attempt with edits; read by its note
    no_progress_batches: int  # consecutive no-progress batches

    # --- human review / approvals ---
    human_reviews: dict  # criterion id -> the review binding
    brief_feedback: list  # user feedback on the brief
    # Append-only hashed log of human source texts (#595): run_setup seeds it from
    # the initial task; goals/follow_up append at the answer/feedback ledger
    # boundaries; autocode_brief_obligations.sources reads it (legacy runs: positional).
    source_log: list
    last_decision: dict | None  # the latest plan decision
    contract_history: list  # prior contract revisions; chat_history reads plans matched to approval receipts
    # Who resumed the run out of each pause (#722): {at, pause_status, provenance}, appended by
    # autocode_approval_provenance.acknowledge when, after an explicit resume, the build loop passes every check
    # that could hold the run at that pause and launches work; read by its view (the status view's ``approvals``,
    # the completion summary). Not user_events: every AutoResolver request binds those, and the deferred-approval
    # bound counts them as the person's input.
    pause_acknowledgements: list
    # Waits before a model-free setup check that only ran out of time runs again (one row per retry):
    # autocode_setup_check_retry alone writes and reads it, to bound consecutive retries for a stage.
    setup_check_retries: list

    # --- orchestration / progressive ---
    orchestration_batch: dict | None  # a parallel Builder batch
    parent_run: str | None  # the parent of a child run
    progressive: dict | None  # progressive-planning record
    milestone_progress: dict  # autocode_milestones writes; partial_work reads accepted scopes to retire pending source

    # --- others (see KEYS for the full set) ---
    workflow: dict  # workflows.begin/apply/pin write the recognition record; absent before recognition
    turns: list  # follow_up writes; chat_history reads previous.chat_response for retained completed-turn text
    replay_result: dict | None  # replay_checks owns archival obligation/result; view reads it, never current proof
    regression_proof: dict | None  # the bug-fix fail-before/pass-after proof
    changed_code_fallback: (
        dict | None
    )  # regression.record_unmeasured writes why changed code went unmeasured; evidence only
    active_runner_check: dict | None  # an in-flight runner-owned check
    evidence_export: dict | None  # written only by evidence_export.record; read by public view/TaskRun
    finished_at: str | None  # legacy completion time read by evidence_export; no new writer
    # publish_turn.finish writes it when Requirements names publish; pull_request.deliver_requested adds the
    # outcome; chat_history reads it for the turn's result (autocode_publish_turn)
    pull_request_request: dict | None

    _authorized_bound_change: Any
    # Test-only fixture hooks live in ``_fixture`` (owned by autocode_fixture_state, #3468).
    _fixture: FixtureState
    active_seconds: Any  # autocode_budget_state owns active_seconds (#3468)
    active_stage_workers: Any
    affected_paths: Any
    agent_request: Any
    alive: Any
    answer: Any
    applied_interventions: Any
    automatic_capacity_recoveries: Any
    automatic_permission_recoveries: Any
    automatic_rate_limit_recoveries: list[dict]
    automatic_recoveries_since_resume: int  # legacy name: recovery_accounting tracks failures since valid saved stage
    automatic_timeout_recoveries: list[dict]  # stage_recovery appends; recovery_accounting reads legacy spend
    builder_failure_hold: Any
    builder_retry_decisions: Any
    builder_retry_key: Any
    # Plan and build in a task worktree (#3077, #3081): written only by autocode_build_worktree
    # (request at launch, move before the first stage that writes); read there by due/resolve/moved
    # (the build loop, --run-dir loading, run listings), notice (autocode_chat_history), the
    # replay projection's moved_from (autocode_replay_view, #3085) and origin, where model preflight
    # reads the access the run proved before it moved (autocode_model_preflight, #3219).
    build_worktree: Any
    changed_files: Any
    checked: Any
    checkpoint_continuation: Any
    checkpoint_history: list[dict]
    checkpoint_restores: Any
    clarification_episode: Any
    code_checkpoints: Any
    completed_at: Any
    completion_archive: list[dict]
    completion_actor: Any  # who declared completion; autocode.py writes, pop clears it on rework/stop
    completion_sent_back: Any
    configuration_changes: Any
    consecutive_timeout_recoveries: int  # stage_recovery increments; recovery_accounting clears/reads
    consultation_reports: Any
    continued: Any
    contract: Any
    conversation_handoff: Any
    conversation_id: Any
    created_at: Any
    # Written only by autocode_interaction_timing; read by view/evidence, sweep timing
    # reports and the delivery timing record (autocode_delivery_timing).
    interaction_timing: InteractionTiming
    decisions: Any
    deferred_backlog: Any
    deferred_obligations: Any
    dependency_wait: Any
    design_check: Any
    design_constraint: Any
    design_input_changes: Any
    design_intake: Any
    design_review: Any
    diagnosis_request: Any
    diff_ref: Any
    direct_rework_assignments: Any
    discovery_summary: Any
    displayed_goal: Any
    displayed_handoff: Any
    displayed_review: Any
    efficiency_observations: (
        Any  # efficiency alone writes; phase_timing emits exclusive runner leaves; run_view/report read
    )
    engine: Any
    error: Any
    events: Any
    evidence_locations: Any
    execution_checkpoints: Any
    execution: dict  # worker_binding alone writes service launch/owner identity; status/view read it
    # Retry writers retain audit records; Resolver retries may include exact resolver_route_change
    # before/after provenance, read only by recovery binding normalization (never spending credit).
    failure_retry_authorizations: Any
    figma_file: Any
    final_audit_request: Any
    final_decision: Any
    findings_seq: int
    generated_sources_at_start: Any
    goal_base_check: Any
    human_review_archive: list[dict]
    implementation_handoffs: Any
    input: Any
    intake_input_hash: Any
    intervention_ack_pending: Any
    intervention_capability: Any
    investigation_refresh: dict  # saved by an earlier runtime's diagnosis refresh; nothing writes or reads it now
    investigation: Any  # an earlier runtime's bug-fix Investigator report; read by test_cases and current_behavior
    investigation_request: Any
    job_retry_authorization: Any
    # The run's newest kept code that no saved step names (#3945, #3933): a source capture, or a marker
    # naming the saved step the source equals; ``final`` fixes a completed run's delivery. Written only by
    # autocode_code_checkpoints.update; read by autocode_code_checkpoints.project (the view's
    # ``code_checkpoints.kept``) and autocode_checkpoint_cli.all_changes (where ``checkpoint --all`` ends).
    kept_code: dict | None
    key: Any
    kind: Any
    lanes: Any
    launch_sources: Any
    machine_resolutions: Any
    manifest_sha256: Any
    metadata: Any
    migration: Any
    milestone_activation_requests: Any
    milestone_blocker: Any
    milestone_carry_forward: Any
    models: Any
    name: Any
    next_action: Any
    no_progress_reports: Any
    orchestration_history: list[dict]
    output: Any
    outputs: Any
    parent_batch: Any
    pause: Any
    pause_intent: Any
    pause_requested: Any
    pending_builder_failure: Any
    pending_context_metrics: Any
    pending_planning_artifacts: Any
    pending_planning_outputs: Any
    permission_reuse_context: Any
    permission_reuses: Any
    plan: Any
    # Which of the approved plan's commands runs the project's tests, in a project with no runner AutoCode
    # reads: {version, base, contract, suite, regression, runs_tests, found, seen}, and, where no path
    # rule names a test, the files the plan's guard command was seen to run as tests: {probes, tests,
    # tests_command, existing_test}. Written only in autocode_plan_command_roles: by settle and find_tests,
    # from the regression proof, and by restore, which takes a recorded proof's answer in a replay. Read
    # there (adopted, runs_tests, suite, tests, tests_note, kept, unsettled), for the proof's commands, its
    # guards, its tests and its receipt, and for the gate of the original tests.
    plan_command_roles: dict
    plan_source: Any
    planning: Any
    planning_artifact_history: Any
    planning_artifact_reconciliation: Any
    planning_artifacts: Any
    planning_final: Any
    planning_final_archive: list[dict]
    planning_history: list[dict]
    planning_iteration: int
    planning_migrations: Any
    pre_goal_checkpoint: Any
    private_source_exceptions: Any
    progress: Any
    progress_checkpoint: Any
    progress_messages: Any
    progress_sequence: int
    project_worked_in_place: Any
    reasoning_escalations: list[dict]
    # autocode_output_cap_recovery appends one row per reasoning-bound output stop it lowered (stage, model,
    # from, to); its decide reads it at each launch through autocode_review_effort.launch.
    reasoning_exhaustion_recoveries: list[dict]
    reconciliation_notes: Any
    recovery: Any
    recovery_context_archive: list[dict]
    recovery_grants: list[dict]  # recovery_accounting appends issued grant receipts; recovery reads
    regression_baseline: Any
    regression_proofs: Any
    # Settled negative timeout receipts from early_baseline/regression._baseline so proof-01 does not repeat an
    # already-timed-out whole-suite baseline (#4457). Written by autocode_early_baseline / autocode_regression; read by autocode_regression.
    regression_settled_timeouts: dict[str, dict[str, str]]
    repair_plan: Any
    report_repair_archive: list[dict]
    report_repair_history: list[dict]
    report_repair_lifetime_attempts: int
    reports: Any
    requirements_artifact_token: Any
    requirements_body: Any
    requirements_handoff: Any
    requirements_history: list[dict]
    source_catalog_receipt: str  # content-addressed source inventory selected by catalog reconciliation
    # Retired triage pass record (#2940, #3652): preserved for loading and replaying saved runs
    # whose first Requirements pass recorded {pass, outcome, questions, at}.
    requirements_triage: Any
    # The retired chat reading-time overlap (#3233 part 1, removed 2026-11-19): a run saved while
    # its background full-Requirements pass ran holds {at, status running|adopting|kept|discarded,
    # reason, questions, assumed_answers_digest, attempt_nonce, speculative, record_output}.
    # requirements_overlap.recover, on resume, settles a persisted running record as discarded and
    # accounts its attempt once; no new run writes one. The settled attempt's own stage row carries
    # {speculative, outcome, reason} beside its observed usage.
    requirements_overlap: dict
    # Earlier overlap records of such a saved run; requirements_overlap.recover appends a
    # cleanup-pending record here when it settles, and the records stay as spend evidence.
    requirements_overlap_history: list[dict]
    resolution_history: list[dict]
    resolver: Any
    resolver_human_proposal: Any  # a Resolver proposal awaiting a human; goals writes, dependency pops
    resolver_human_request: Any
    # Autopilot records fresh-review handoffs, including accepted_test_writer provenance;
    # preservation_candidate consumes each writer/source once, recovery_history shows the decision.
    retained_candidate_handoffs: Any
    review: Any  # an earlier runtime's Code Reviewer saved outcome, report digest and source_revision; status inspects freshness
    # A Review only run's Builder attempts that changed a file outside review/ and were put back, and the latest
    # Builder's summary of review/findings.json; written and read by autocode_review_only, shown by the chat history.
    review_only: dict
    # The isolated test runner's readiness before the first Builder (#4238): status READY or BLOCKED, the
    # runner identity it was observed on, its errors and receipt. Written and read by autocode_runner_readiness.
    runner_readiness: dict
    session_rotations: list[dict]
    # Person-authorized exact rewords of authenticated peer exclusions (#2467):
    # appended only by autocode_scope_question.record_installed_corrections through
    # goals.install_draft; read only by autocode_scope_question, which re-binds each
    # receipt to the scope identity, turn and assignment digest it was recorded under.
    scope_exclusion_corrections: list[dict]
    source_link_recovery: str | None  # runner-owned pinned-link refusal; source recovery rechecks it
    source_revision: Any
    git_delivery: Any  # controller-owned commit + receipt pin; completion gate reads it
    source_snapshot: Any
    stop_intent: Any
    targeted_consultation: Any
    task_archive: list[dict]  # finished tasks; current_task moves here when replaced (never None)
    task_branch: str
    task_preflight: Any
    tasks: Any
    # Where the run's changed tests were found to load by running them: {version, files: {path: {project, from,
    # moved, command, suite}}}. Written only in autocode_test_homes: by settle, from the regression proof,
    # and by restore, which takes a recorded proof's homes in a replay. Read there (known, place), by the
    # proof for its receipt (moved) and by autocode_protected_oracles.replay (away), so the gate of the
    # original tests runs a test whose home is not the root where the proof ran it.
    test_homes: dict
    ui_run: Any
    unit_handoffs: Any
    unresolved_findings: Any
    validator_rechecks: Any
    verification_count: Any
    verifications: Any
    visual_acceptance_receipts: Any


__all__ = ["KEYS", "RunState"]
