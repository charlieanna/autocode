"""Track A1 regression tests: hard 2-call planning cap and strict cross-vendor quota failover.

Covers the exact failure modes observed in the 2026-12-09 live simplification run
(docs/plans/simplification-architecture-plan.md):
1. finalize_plan raising plan_defect concerns at the 2-call cap surfaces the plan + open
   concerns directly at AWAITING_GOAL_APPROVAL instead of renewing the review cap or looping.
2. PAUSED_PLANNING_BUDGET and PAUSED_PLANNING_STALLED never invoke investigate_stuck or reset
   plan_review_calls.
3. Quota fallback for checking roles never silently downgrades onto the paired producer's vendor
   family (including agy/gemini -> gemini family, claude -> claude family, and subscription routes).
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_agent_step as agent_step
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_plan_defects as plan_defects
import autocode_plan_review_view as plan_review_view
import autocode_planning_cycle as planning_cycle
import autocode_quota_fallback as quota_fallback
import autocode_quota_route as quota_route
import autocode_resolver_human as human
import autocode_stuck_job as stuck_job
import autocode_util as util
import autopilot
from units import autoplanner as planning_unit


def _sample_contract(questions=(), *, include_initial_task=True):
    body = {
        "intended_user": "CLI users",
        "intended_outcome": "Add a greet helper that prints hello",
        "deliverables": ["greet.py", "test_greet.py"],
        "required_behaviors": ["greet() prints hello"],
        "important_failure_cases": ["empty name falls back to world"],
        "scope_exclusions": ["no network calls"],
        "constraints": ["stdlib only"],
        "permission_boundaries": ["workspace only"],
        "end_to_end_flow": ["call greet() -> prints hello"],
        "technical_approach": ["Add greet() to greet.py and test_greet.py"],
        "acceptance_criteria": [
            {
                "id": "AC1",
                "criterion": "greet() prints hello",
                "verification_method": "test: test_greet (python3 -m unittest test_greet.py)",
                "human_review": False,
                "current_behavior": "greet.py does not define greet()",
                "supersedes": [],
                "sources": [{"source_id": "task:0", "quote": "add a greet helper"}],
            }
        ],
        "milestones": [
            {
                "id": "M1",
                "objective": "Implement greet()",
                "acceptance_criteria": ["AC1"],
                "affected_paths": ["greet.py", "test_greet.py"],
                "depends_on": [],
            }
        ],
        "accepted_assumptions": [],
        "delegated_decisions": [],
        "open_blocking_questions": list(questions),
        "task_kind": "build",
        "git_delivery": None,
    }
    if include_initial_task:
        body["initial_task"] = {
            "milestone_id": "M1",
            "kind": "implement",
            "objective": "Implement greet()",
            "acceptance_criteria": ["AC1"],
            "affected_paths": ["greet.py", "test_greet.py"],
            "requirements": ["Add greet() returning hello"],
            "validation_plan": ["python3 -m unittest test_greet.py"],
        }
    return body


def _make_state(workspace: Path, *, review_calls: int = 2, review_limit: int = 2):
    return {
        "task_id": "track-a1-test",
        "task": "add a greet helper",
        "workspace": str(workspace),
        "status": "RUNNING",
        "phase": "PLANNING",
        "next_stage": "finalize_plan",
        "iteration": 1,
        "stages": [],
        "user_events": [],
        "answers": {},
        "pending_questions": [],
        "settings": {
            "joint_planning": True,
            "adaptive_planning": True,
            "planning_review_call_limit": review_limit,
            "roles": {
                "planner": {"engine": "opencode", "provider": "agy", "model": "gemini-4-carbon"},
                "plan_reviewer": {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-astra"},
                "builder": {"engine": "opencode", "provider": "agy", "model": "gemini-4-hydrogen"},
            },
        },
        "planning": {
            "plan_review_calls": review_calls,
            "review_call_limit": review_limit,
            "review_call_limit_origin": "runner_default",
            "reports": {
                "review_plan": {
                    "output": "plan-challenge-01.json",
                    "report": {
                        "summary": "1 concern",
                        "concerns": [
                            {
                                "id": "C1",
                                "concern": "Verify the review cap phrasing matches the runner log.",
                                "requested_change": "Clarify the 2-call default cap.",
                                "acceptance_test": "AC1 cites the 2-call cap.",
                                "blocking": True,
                            }
                        ],
                    },
                }
            },
            "final_token": None,
        },
    }


class HardPlanningCapTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(tempfile.mkdtemp(prefix="track-a1-cap-"))
        self.run_dir = Path(tempfile.mkdtemp(prefix="track-a1-run-"))
        self.addCleanup(shutil.rmtree, self.workspace, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.run_dir, ignore_errors=True)
        (self.workspace / "greet.py").write_text("# empty\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.workspace, check=True)
        subprocess.run(["git", "add", "greet.py"], cwd=self.workspace, check=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "init"],
            cwd=self.workspace,
            check=True,
        )

    def test_finalize_at_cap_with_plan_defect_surfaces_approval_with_open_concerns(self):
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        defect = {
            "id": "Q1",
            "kind": plan_defects.KIND,
            "category": "technical",
            "question": "Should AC1 clarify the 2-call review cap?",
            "why": "AC1 describes the review cap.",
            "options": [],
            "proposed_default": "",
        }
        finalize_value = {
            "summary": "One minor wording concern remains at the 2-call cap.",
            "contract": _sample_contract([defect], include_initial_task=True),
            "contract_changes": [],
            "requirement_trace": [],
            "decisions": [
                {
                    "concern_id": "C1",
                    "resolved": False,
                    "decision": "unresolved",
                    "rationale": "AC1 wording still says 2-call cap without noting override.",
                    "acceptance_test": "AC1 cites the 2-call cap.",
                }
            ],
        }
        events_file = self.run_dir / "plan-finalize-01.jsonl"
        output_file = self.run_dir / "plan-finalize-01.json"
        events_file.write_text('{"type":"turn.completed"}\n', encoding="utf-8")
        output_file.write_text("{}\n", encoding="utf-8")
        record = {
            "stage": "finalize_plan",
            "role": "plan_reviewer",
            "model": "gpt-6.2-astra",
            "reasoning_effort": "high",
            "output": str(output_file),
            "events": str(events_file),
            "source_revision": util.snapshot(self.workspace)["revision"],
        }
        state["stages"].append(record)

        autopilot.apply_planning(state, "finalize_plan", finalize_value, record)
        self.assertEqual("escalate", human.evaluate(state))

        # Must stop at AWAITING_GOAL_APPROVAL immediately — no bounce back to draft_plan, no cap bump.
        self.assertEqual("AWAITING_GOAL_APPROVAL", state["status"])
        self.assertEqual(2, state["planning"]["plan_review_calls"])
        self.assertEqual(2, state["planning"]["review_call_limit"])
        self.assertEqual([], state["goal_contract"]["body"]["open_blocking_questions"])
        expected_token = goals.token(state["goal_contract"])
        self.assertEqual(expected_token, state["planning"]["final_token"])

        # Open reviewer concerns must appear on both approval_screen and agent_step.person_plan.
        screen = lifecycle.approval_screen(state)
        self.assertIn("Open Plan Reviewer concerns", screen)
        self.assertIn("[C1]", screen)
        self.assertIn("AC1 wording still says 2-call cap", screen)

        projected_review = plan_review_view.project(state)
        self.assertEqual("unresolved", projected_review["verdict"])
        self.assertIn("C1", projected_review["blocking"])
        view = {
            "needs": {"kind": "approve_plan", "token": expected_token},
            "displayed_plan": {"token": expected_token, "review_markdown": "# Plan\nBody"},
            "plan_review": projected_review,
        }
        rendered_plan = agent_step.person_plan(view, SimpleNamespace(status=lambda: view))
        self.assertIn("Open Plan Reviewer concerns (review cap reached)", rendered_plan)
        self.assertIn("**[C1]**", rendered_plan)

        # Human can explicitly approve the displayed plan token as-is.
        lifecycle.present(state)
        lifecycle._approve(state, expected_token)
        self.assertTrue(goals.approved(state))

    def test_finalize_at_cap_with_only_plan_defect_and_resolved_decisions_still_surfaces_defect(self):
        """GLM 5.4 Track A1 audit: when decisions are all resolved and ONLY a plan_defect remains, the defect text MUST appear on both approval_screen and agent_step.person_plan."""
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        defect = {
            "id": "Q1",
            "kind": plan_defects.KIND,
            "category": "technical",
            "question": "AC1 contradicts M1 milestone output format.",
            "why": "AC1 requires JSON while M1 writes plain text.",
            "options": [],
            "proposed_default": "",
        }
        finalize_value = {
            "summary": "All prior concerns resolved except one plan defect.",
            "contract": _sample_contract([defect], include_initial_task=True),
            "contract_changes": [],
            "requirement_trace": [],
            "decisions": [
                {
                    "concern_id": "C1",
                    "resolved": True,
                    "decision": "resolved",
                    "rationale": "C1 was addressed.",
                    "acceptance_test": "AC1 passes.",
                }
            ],
        }
        events_file = self.run_dir / "pf-only-defect.jsonl"
        output_file = self.run_dir / "pf-only-defect.json"
        events_file.write_text('{"type":"turn.completed"}\n', encoding="utf-8")
        output_file.write_text("{}\n", encoding="utf-8")
        record = {
            "stage": "finalize_plan",
            "role": "plan_reviewer",
            "model": "gpt-6.2-astra",
            "reasoning_effort": "high",
            "output": str(output_file),
            "events": str(events_file),
            "source_revision": util.snapshot(self.workspace)["revision"],
        }
        state["stages"].append(record)

        autopilot.apply_planning(state, "finalize_plan", finalize_value, record)
        self.assertEqual("escalate", human.evaluate(state))
        self.assertEqual("AWAITING_GOAL_APPROVAL", state["status"])
        expected_token = goals.token(state["goal_contract"])

        screen = lifecycle.approval_screen(state)
        self.assertIn("Open Plan Reviewer concerns", screen)
        self.assertIn("[Q1]", screen)
        self.assertIn("AC1 contradicts M1 milestone output format.", screen)

        projected_review = plan_review_view.project(state)
        self.assertEqual("unresolved", projected_review["verdict"])
        self.assertIn("Q1", projected_review["blocking"])
        view = {
            "needs": {"kind": "approve_plan", "token": expected_token},
            "displayed_plan": {"token": expected_token, "review_markdown": "# Plan\nBody"},
            "plan_review": projected_review,
        }
        rendered_plan = agent_step.person_plan(view, SimpleNamespace(status=lambda: view))
        self.assertIn("Open Plan Reviewer concerns (review cap reached)", rendered_plan)
        self.assertIn("**[Q1]**", rendered_plan)
        self.assertIn("AC1 contradicts M1 milestone output format.", rendered_plan)

    def test_concrete_plan_body_at_cap_runs_tool_admission_and_base_guard_checks(self):
        """GLM 5.4 Track A1 audit: assembled plan body at cap must still pass plan_tool_admission and plan_base_guards."""
        from unittest import mock

        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        body = _sample_contract([], include_initial_task=True)
        fake_defect = {"id": "plan-tool-boundary", "kind": plan_defects.KIND, "question": "Disallowed command."}
        with mock.patch.object(lifecycle.plan_tool_admission, "defect", return_value=fake_defect):
            self.assertIsNone(lifecycle._concrete_plan_body_at_cap(state, body, origin="finalize_plan"))
        with mock.patch.object(lifecycle.plan_base_guards, "defect", return_value=fake_defect):
            self.assertIsNone(lifecycle._concrete_plan_body_at_cap(state, body, origin="finalize_plan"))

    def test_evidenced_technical_question_at_cap_stays_internal(self):
        technical = {
            "id": "Q1",
            "kind": "decision",
            "category": "technical",
            "question": "Which style?",
            "why": "Match the project",
            "options": ["Existing style", "Other"],
            "proposed_default": "Existing style",
            "convention_ref": "greet.py:1",
        }
        human_q = {**technical, "id": "Q2", "category": "requested_outcome", "question": "Which greeting?"}
        for extra in ([], [human_q]):
            with self.subTest(extra=extra):
                state = _make_state(self.workspace)
                with mock.patch.object(
                    lifecycle.technical_questions.assumption_ledger, "verifier", return_value=lambda ref: None
                ):
                    events = self.run_dir / "final.jsonl"
                    events.write_text('{"type":"turn.completed"}\n')
                    output = self.run_dir / "final.json"
                    output.write_text("{}")
                    record = {
                        "stage": "finalize_plan",
                        "source_revision": util.snapshot(self.workspace)["revision"],
                        "output": str(output),
                        "events": str(events),
                    }
                    state["stages"].append(record)
                    value = {
                        "summary": "Use the existing convention.",
                        "contract": _sample_contract([technical, *extra]),
                        "contract_changes": [],
                        "requirement_trace": [],
                        "decisions": [
                            {
                                "concern_id": "C1",
                                "resolved": False,
                                "decision": "unresolved",
                                "rationale": "Confirm style",
                                "acceptance_test": "Use existing style",
                            }
                        ],
                    }
                    autopilot.apply_planning(state, "finalize_plan", value, record)
                self.assertEqual(
                    ["Q1"], [e["question_id"] for e in state["user_events"] if e["kind"] == "technical_decision"]
                )
                self.assertEqual(extra, state["goal_contract"]["body"]["open_blocking_questions"])
                self.assertEqual(2, state["planning"]["plan_review_calls"])
                self.assertEqual("escalate", human.evaluate(state))
                self.assertEqual("WAITING_FOR_USER" if extra else "AWAITING_GOAL_APPROVAL", state["status"])

    def test_finalize_at_cap_with_genuine_human_question_queues_clarification_without_loop(self):
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        human_q = {
            "id": "Q1",
            "kind": "decision",
            "category": "requested_outcome",
            "question": "Should greet() default to 'world' or raise ValueError on empty input?",
            "why": "Behavior on empty name is unspecified.",
            "options": ["Default to 'world'", "Raise ValueError"],
            "proposed_default": "Default to 'world'",
        }
        finalize_value = {
            "summary": "Needs human choice on empty input.",
            "contract": _sample_contract([human_q], include_initial_task=True),
            "contract_changes": [],
            "requirement_trace": [],
            "decisions": [
                {
                    "concern_id": "C1",
                    "resolved": False,
                    "decision": "unresolved",
                    "rationale": "Empty input behavior requires product choice.",
                    "acceptance_test": "User chooses default.",
                }
            ],
        }
        events_file = self.run_dir / "pf.jsonl"
        output_file = self.run_dir / "pf.json"
        events_file.write_text('{"type":"turn.completed"}\n', encoding="utf-8")
        output_file.write_text("{}\n", encoding="utf-8")
        record = {
            "stage": "finalize_plan",
            "output": str(output_file),
            "events": str(events_file),
            "source_revision": util.snapshot(self.workspace)["revision"],
        }
        state["stages"].append(record)
        autopilot.apply_planning(state, "finalize_plan", finalize_value, record)
        self.assertEqual("escalate", human.evaluate(state))
        self.assertEqual("WAITING_FOR_USER", state["status"])
        self.assertEqual(2, state["planning"]["review_call_limit"])

    def test_finalize_at_cap_without_initial_task_stalls_cleanly_with_zero_stuck_investigation(self):
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        defect = {
            "id": "Q1",
            "kind": plan_defects.KIND,
            "category": "technical",
            "question": "Missing initial_task for AC1.",
            "why": "AC1 has no initial_task.",
            "options": [],
            "proposed_default": "",
        }
        lifecycle.install_draft(
            state,
            _sample_contract([defect], include_initial_task=False),
            origin="finalize_plan",
            defer_approval=True,
        )
        self.assertEqual("PAUSED_PLANNING_STALLED", state["status"])
        self.assertFalse(stuck_job.intercept(state, "PAUSED_PLANNING_STALLED", state.get("stop_reason") or "stalled"))
        self.assertFalse(stuck_job.intercept(state, "PAUSED_PLANNING_BUDGET", "2/2 calls used"))
        self.assertNotIn("stuck_investigation", state)

    def test_finalize_at_cap_with_kind_none_shell_adopts_revise_plan_concrete_task(self):
        # Exact reproduction of live run 20261209-185737-agent-502ab1: finalize_plan emits a
        # plan_defect alongside an empty shell (milestones=[], initial_task.kind="none").
        # Must adopt revise_plan's concrete milestones/initial_task so validate_initial_task
        # succeeds with zero REPORT_REPAIR and approval proceeds cleanly.
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        revised_contract = _sample_contract([], include_initial_task=True)
        state["planning"]["reports"]["revise_plan"] = {
            "report": {"summary": "Revised plan", "contract": revised_contract},
            "output": "revise.json",
        }
        defect = {
            "id": "Q1",
            "kind": plan_defects.KIND,
            "category": "technical",
            "question": "Temporary directory confinement in AC1.",
            "why": "AC1 uses Python tempfile defaults.",
            "options": [],
            "proposed_default": "",
        }
        shell_contract = _sample_contract([defect], include_initial_task=False)
        shell_contract["milestones"] = []
        shell_contract["technical_approach"] = []
        shell_contract["initial_task"] = {
            "kind": "none",
            "milestone_id": "",
            "objective": "",
            "affected_paths": [],
            "acceptance_criteria": [],
            "requirements": [],
            "validation_plan": [],
        }
        finalize_value = {
            "summary": "Review cap reached with one open defect.",
            "contract": shell_contract,
            "contract_changes": [],
            "requirement_trace": [],
            "decisions": [
                {
                    "concern_id": "C1",
                    "resolved": False,
                    "decision": "unresolved",
                    "rationale": "Tempdir confinement concern.",
                    "acceptance_test": "TMPDIR stays in scratch.",
                }
            ],
        }
        events_file = self.run_dir / "shell-pf.jsonl"
        output_file = self.run_dir / "shell-pf.json"
        events_file.write_text('{"type":"turn.completed"}\n', encoding="utf-8")
        output_file.write_text("{}\n", encoding="utf-8")
        record = {
            "stage": "finalize_plan",
            "role": "plan_reviewer",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "medium",
            "output": str(output_file),
            "events": str(events_file),
            "source_revision": util.snapshot(self.workspace)["revision"],
        }
        state["stages"].append(record)

        autopilot.apply_planning(state, "finalize_plan", finalize_value, record)
        self.assertEqual("escalate", human.evaluate(state))
        self.assertEqual("AWAITING_GOAL_APPROVAL", state["status"])
        # Crucially, draft_assignment's exact preflight check must pass without raising!
        lifecycle.validate_initial_task(state, state["goal_contract"]["body"])
        self.assertEqual("implement", state["goal_contract"]["body"]["initial_task"]["kind"])
        self.assertEqual("M1", state["goal_contract"]["body"]["initial_task"]["milestone_id"])
        self.assertTrue(state["goal_contract"]["body"]["milestones"])
        self.assertTrue(state["goal_contract"]["body"]["technical_approach"])
        # Approval must succeed cleanly without hitting Build brief is missing technical_approach or concrete next task.
        expected_token = goals.token(state["goal_contract"])
        lifecycle.present(state)
        lifecycle.approve(state, expected_token)
        self.assertTrue(goals.approved(state))

    def test_finalize_at_cap_with_kind_none_and_no_prior_task_stalls_instead_of_report_repair(self):
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        defect = {
            "id": "Q1",
            "kind": plan_defects.KIND,
            "category": "technical",
            "question": "Unresolved AC1 defect.",
            "why": "AC1 has no concrete task.",
            "options": [],
            "proposed_default": "",
        }
        shell_contract = _sample_contract([defect], include_initial_task=False)
        shell_contract["milestones"] = []
        shell_contract["technical_approach"] = []
        shell_contract["initial_task"] = {
            "kind": "none",
            "milestone_id": "",
            "objective": "",
            "affected_paths": [],
            "acceptance_criteria": [],
            "requirements": [],
            "validation_plan": [],
        }
        lifecycle.install_draft(state, shell_contract, origin="finalize_plan", defer_approval=True)
        self.assertEqual("PAUSED_PLANNING_STALLED", state["status"])

    def test_internal_restart_never_silently_renews_review_cap(self):
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        planning_cycle.internal_answer_restart(state)
        planning_cycle.new_cycle(state)
        self.assertEqual(2, state["planning"]["review_call_limit"])
        self.assertEqual(2, state["planning"]["plan_review_calls"])
        self.assertEqual(0, planning_cycle.remaining_reviews(state, state["planning"]))
        self.assertFalse(planning_unit.renew_for_revision(state, "finalize_plan", 2))

    def test_source_change_restart_in_same_turn_never_renews_review_cap(self):
        # F3: automatic SOURCE_MOVED recovery inside the same human turn must NOT reset
        # plan_review_calls back to 0 without explicit human input.
        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        state["turns"] = [{"event_id": "ev-1"}]
        state["planning"]["turn_event_id"] = "ev-1"
        planning_cycle.source_change_restart(state)
        planning_cycle.start(state)
        self.assertEqual(2, state["planning"]["plan_review_calls"])
        self.assertEqual(2, state["planning"]["review_call_limit"])
        self.assertEqual(0, planning_cycle.remaining_reviews(state, state["planning"]))
        self.assertNotIn("source_change_renewal", state["planning"])

    def test_issue_4612_default_planning_budget_recovery_does_not_extend_default_cap(self):
        """#4612-10: Default planning_review_call_limit (2) must NOT extend to 4 on accepted revision evidence."""
        import autocode_budget_recovery as budget_recovery

        from tests.test_budget_recovery import NOW, planning_fixture

        state = planning_fixture()
        self.assertFalse(budget_recovery.recover(state, kind=budget_recovery.PLANNING_KIND, now=NOW))
        self.assertNotIn("review_call_limit", state["planning"])
        self.assertEqual(2, state["planning"]["plan_review_calls"])
        # Explicit user limits remain honored when set directly.
        explicit_state = _make_state(self.workspace, review_calls=2, review_limit=4)
        explicit_state["planning"]["review_call_limit_origin"] = "user_explicit"
        self.assertEqual(2, planning_cycle.remaining_reviews(explicit_state, explicit_state["planning"]))

    def test_issue_4612_source_change_restart_at_exhausted_cap_pauses_deferred_without_machinery_flags(self):
        """#4612-11: Source change at 2/2 used pauses PAUSED_APPROVAL_DEFERRED with no --planning-review-call-limit instructions, keeps charges, and never approves stale plan."""
        import autocode_run_records as run_records

        state = _make_state(self.workspace, review_calls=2, review_limit=2)
        state["turns"] = [{"event_id": "ev-1"}]
        state["planning"]["turn_event_id"] = "ev-1"
        contract = {"task_id": "track-a1-test", "revision": 1, "body": _sample_contract([])}
        contract.update(hash=util.digest(contract), approval_status="draft")
        state["goal_contract"] = contract
        state["planning"]["final_token"] = goals.token(contract)

        # Trigger SOURCE_MOVED through normalize_human_boundary (real deferral boundary!).
        human.queue(
            state,
            "goal_approval",
            {"stage": "finalize_plan"},
            status="AWAITING_GOAL_APPROVAL",
            next_stage="plan_task",
        )
        with mock.patch.object(human, "_decision", return_value=("defer", human.SOURCE_MOVED)):
            run_records.normalize_human_boundary(state, self.run_dir)

        self.assertEqual("PAUSED_APPROVAL_DEFERRED", state["status"])
        self.assertNotIn("--planning-review-call-limit", state.get("stop_reason") or "")
        self.assertEqual(2, state["planning"]["plan_review_calls"])
        self.assertEqual(2, state["planning"]["review_call_limit"])
        self.assertIsNone(state["planning"].get("final_token"))
        self.assertFalse(goals.approved(state))

        # Attempting review admission directly at the exhausted cap must ALSO raise PAUSED_APPROVAL_DEFERRED
        # without internal flag instructions, without resetting charges, and without approving a stale plan.
        with self.assertRaises(util.Paused) as raised:
            planning_unit.charge(state, state["next_stage"])
        self.assertEqual("PAUSED_APPROVAL_DEFERRED", raised.exception.status)
        self.assertNotIn("--planning-review-call-limit", str(raised.exception))
        self.assertEqual(2, state["planning"]["plan_review_calls"])
        self.assertIsNone(state["planning"].get("final_token"))
        self.assertFalse(goals.approved(state))


class _FakeFacade(SimpleNamespace):
    CONFIGURED = True

    def login_check(self, workspace):
        if self.refuse:
            raise RuntimeError(f"{self.name} not signed in")
        return {}

    def check_models(self, routes, workspace):
        return None

    def check_subscription_routes(self, routes, workspace):
        return None

    def local_settings(self, workspace):
        return {
            "engine": self.name,
            "identity_version": 1,
            "executable": f"/usr/bin/{self.name}",
            "config_sha256": "a" * 64,
        }


class StrictCrossVendorFailoverTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tools = {
            "claude": _FakeFacade(
                name="claude",
                DEFAULT_MODELS={"planner": "claude-opus-5-5", "plan_reviewer": "claude-fable-5-2"},
                refuse=False,
            ),
            "codex": _FakeFacade(
                name="codex",
                DEFAULT_MODELS={"plan_reviewer": "gpt-6.2-astra", "builder": "gpt-6.1-terra"},
                refuse=False,
            ),
            "agy": _FakeFacade(
                name="agy",
                DEFAULT_MODELS={"planner": "gemini-4-carbon", "plan_reviewer": "gemini-4-neon"},
                refuse=False,
            ),
            "gemini": _FakeFacade(
                name="gemini",
                DEFAULT_MODELS={"plan_reviewer": "gemini-3.5-pro"},
                refuse=False,
            ),
        }
        self.installed = {"claude", "codex", "agy", "gemini"}
        self.runtime = SimpleNamespace(opencode=self.tools["agy"])

    def _agy_run_state(self):
        return {
            "settings": {
                "engine": "opencode",
                "provider": "agy",
                "roles": {
                    "planner": {"engine": "opencode", "provider": "agy", "model": "gemini-4-carbon"},
                    "plan_reviewer": {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-astra"},
                },
                "transport_identities": {
                    "role:plan_reviewer": {"provider": "codex", "identity": self.tools["codex"].local_settings(None)}
                },
            },
            "user_events": [],
        }

    def _choose(self, state, role="plan_reviewer", *, discover=None):
        return quota_fallback.choose(
            self.runtime,
            state,
            None,
            role,
            quota_route.QUOTA_STATUS,
            valid=lambda model, *_a: True,
            which=lambda exe: f"/usr/bin/{exe}" if exe in self.installed else None,
            resolve=lambda name: self.tools[name],
            discover=discover,
        )

    def test_agy_planner_codex_quota_moves_to_claude_when_signed_in(self):
        moved = self._choose(self._agy_run_state())
        self.assertIsNotNone(moved)
        self.assertEqual(("claude", "claude-fable-5-2"), (moved["tool"], moved["model"]))

    def test_agy_planner_codex_quota_refuses_agy_and_gemini_when_claude_unavailable(self):
        # Exact reproduction of 2026-12-09 bug: codex exhausted, claude unavailable -> must NOT
        # silently fall back to agy/gemini-4-neon or gemini/gemini-3.5-pro (same Google family).
        self.tools["claude"].refuse = True
        moved = self._choose(self._agy_run_state())
        self.assertIsNone(moved)

    def test_subscription_fallback_skips_same_vendor_family_and_picks_different_vendor(self):
        self.installed = {"codex", "agy", "gemini", "opencode"}
        self.tools["claude"].refuse = True
        self.tools["opencode"] = _FakeFacade(name="opencode", DEFAULT_MODELS={}, refuse=False)
        self.tools["opencode"].CONFIGURED = False

        def fake_discover(_facade, _workspace=None):
            return {
                "tool": "opencode",
                "candidates": [
                    {
                        "model": "google/gemini-3.5-pro",
                        "tool": "opencode",
                        "account": "Google",
                        "billing": "subscription",
                    },
                    {
                        "model": "zai-coding-plan/glm-5.3",
                        "tool": "opencode",
                        "account": "Z.AI Coding Plan",
                        "billing": "subscription",
                    },
                ],
            }

        moved = self._choose(self._agy_run_state(), discover=fake_discover)
        self.assertIsNotNone(moved)
        self.assertEqual(("opencode", "zai-coding-plan/glm-5.3"), (moved["tool"], moved["model"]))

    def test_cross_tool_override_checks_paired_producer_vendor_not_just_run_tool(self):
        # Run provider is claude, but planner was overridden to agy and plan_reviewer to codex.
        # When codex hits quota, claude IS a different vendor from planner (agy), while agy/gemini are forbidden.
        state = {
            "settings": {
                "engine": "opencode",
                "provider": "claude",
                "roles": {
                    "planner": {"engine": "opencode", "provider": "agy", "model": "gemini-4-carbon"},
                    "plan_reviewer": {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-astra"},
                },
                "transport_identities": {
                    "role:planner": {"provider": "agy", "identity": self.tools["agy"].local_settings(None)},
                    "role:plan_reviewer": {"provider": "codex", "identity": self.tools["codex"].local_settings(None)},
                },
            },
            "user_events": [],
        }
        self.runtime = SimpleNamespace(opencode=self.tools["claude"])
        moved = self._choose(state)
        self.assertIsNotNone(moved)
        self.assertEqual(("claude", "claude-fable-5-2"), (moved["tool"], moved["model"]))


if __name__ == "__main__":
    unittest.main()
