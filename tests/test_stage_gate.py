"""Deterministic 9-stage spine entry checks, boundary-persisted skips, and restart invariants (#4552)."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode as runner
import autocode_build_loop as build_loop
import autocode_compact_planning as compact_planning
import autocode_fast_lane as fast_lane
import autocode_follow_up as follow_up
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_planning_cycle as planning_cycle
import autocode_requirements_answer as requirements_answer
import autocode_resolver_human as human
import autocode_run_view as run_view
import autocode_stage_decisions as stage_decisions
import autocode_stage_gate as stage_gate
import autocode_stage_policy as stage_policy
import autocode_support as support
import autocode_workflow as workflow
from goal_fixtures import body

from tests import test_autocode, test_carryforward
from tests.test_taskrun import BRIEF, FIXTURE_OPTIONS, HERE


def _launched(*stages: str) -> list[dict]:
    return [{"stage": stage, "iteration": 1, "pid": 103} for stage in stages]


class SpineEntryMatrixTests(unittest.TestCase):
    """Pure RUN vs SKIP entry checks across all 9 spine stages and untouched auxiliary/v2 stages."""

    def test_spine_order_and_untouched_auxiliary_and_v2_stages(self):
        self.assertEqual(
            (
                "requirements_gather",
                "draft_plan",
                "review_plan",
                "revise_plan",
                "finalize_plan",
                "plan_task",
                "builder",
                "tester",
                "review_completion",
            ),
            stage_gate.SPINE,
        )
        for aux in (
            "orchestrator",
            "investigate_stuck",
            "resolve",
            "resolve_repair",
            "write_acceptance_tests",
            "write_wrong_implementations",
            "collect_design",
            "check_design",
            "requirements",
            "plan",
            "plan_review",
            "plan_revise",
            "plan_finalize",
        ):
            with self.subTest(stage=aux):
                self.assertEqual(stage_gate.RUN, stage_gate.enter({"status": "RUNNING"}, aux))
        v2_state = {
            "status": "RUNNING",
            "settings": {"planning_flow": "v2"},
            "planning": {"adaptive": {"approved_at": fast_lane.APPROVED_AT}},
        }
        for stage in ("draft_plan", "review_plan", "revise_plan", "finalize_plan"):
            self.assertEqual(stage_gate.RUN, stage_gate.enter(v2_state, stage))
        # A pending gate_message targeting finalize_plan runs finalize_plan even when approved_at skipped it earlier.
        chat_state = {
            "status": "RUNNING",
            "planning": {"adaptive": {"approved_at": "review_plan#1", "challenges": 1}},
            "user_events": [{"kind": "gate_message", "id": "gm-1", "stage": "finalize_plan", "text": "Why sys.argv?"}],
        }
        self.assertEqual(stage_gate.RUN, stage_gate.enter(chat_state, "finalize_plan"))
        chat_state["user_events"][0]["reply_after"] = "out.json"
        self.assertEqual("skip", stage_gate.enter(chat_state, "finalize_plan").kind)

    def test_stage_1_and_stage_2_run_and_skip_conditions(self):
        with_reqs = {"status": "RUNNING", "settings": {"roles": {"requirements": {"model": "m"}}}}
        self.assertEqual(stage_gate.RUN, stage_gate.enter(with_reqs, "requirements_gather"))
        without_reqs = {"status": "RUNNING", "settings": {"roles": {"planner": {"model": "m"}}}}
        dec1 = stage_gate.enter(without_reqs, "requirements_gather")
        self.assertEqual(("skip", "draft_plan", ("draft_plan",)), (dec1.kind, dec1.next_stage, dec1.covered_by))

        # Saved compact bug-fix draft omits draft_plan until fallback occurs.
        compact: dict = {"status": "RUNNING", "goal_contract": {"origin": compact_planning.ORIGIN}}
        stage_policy.record(
            compact,
            path="compact",
            reasons=[],
            basis={},
            decision="omitted",
            reason="the runner drafted from reproduced diagnosis",
        )
        dec2 = stage_gate.enter(compact, "draft_plan")
        self.assertEqual(
            ("skip", "review_plan", stage_policy.COVERED_BY),
            (dec2.kind, dec2.next_stage, dec2.covered_by),
        )
        compact_planning.fall_back(compact, "reviewer raised blocking concern")
        self.assertEqual(stage_gate.RUN, stage_gate.enter(compact, "draft_plan"))

    def test_stages_3_to_5_drain_fast_lane_and_adaptive_early_approval_and_queue_once(self):
        queued: list[tuple] = []
        state = {
            "status": "RUNNING",
            "next_stage": "review_plan",
            "goal_contract": {"task_id": "t1", "revision": 1, "body": body(), "hash": "h", "approval_status": "draft"},
            "planning": {
                "fast_lane": {"text": fast_lane.SKIP_TEXT},
                "adaptive": {"approved_at": fast_lane.APPROVED_AT, "challenges": 0},
            },
        }

        def fake_queue(cur, rec):
            queued.append((cur["next_stage"], rec))
            cur["status"] = "AWAITING_GOAL_APPROVAL"

        self.assertTrue(
            stage_gate.drain(state, after="draft_plan", record={"stage": "draft_plan"}, queue_approval=fake_queue)
        )
        self.assertEqual("AWAITING_GOAL_APPROVAL", state["status"])
        self.assertEqual("plan_task", state["next_stage"])
        self.assertEqual([("plan_task", {"stage": "draft_plan"})], queued)
        self.assertEqual(
            [
                ("review_plan", "draft_plan"),
                ("revise_plan", "review_plan"),
                ("finalize_plan", "revise_plan"),
            ],
            [(row["stage"], row["after"]) for row in state["stage_skips"]],
        )
        # Round-2 adaptive approval places finalize_plan after revise_plan so run order stays exact.
        round2 = {
            "status": "RUNNING",
            "next_stage": "revise_plan",
            "stages": _launched("requirements_gather", "draft_plan", "review_plan", "revise_plan", "review_plan"),
            "goal_contract": {"task_id": "t1", "revision": 2, "body": body(), "hash": "h2", "approval_status": "draft"},
            "planning": {"adaptive": {"approved_at": "review_plan#2", "challenges": 2}},
        }
        stage_gate.drain(round2, after="review_plan", record={"stage": "review_plan"}, queue_approval=fake_queue)
        self.assertEqual(
            [
                ("requirements_gather", "run"),
                ("draft_plan", "run"),
                ("review_plan", "run"),
                ("revise_plan", "run"),
                ("finalize_plan", "skip"),
            ],
            [(row["stage"], row["decision"]) for row in stage_decisions.view(round2)],
        )


class GuardedStage8RoutingTests(unittest.TestCase):
    """Owner review #1: Stage 8 reuses guarded workflow routing, consultation, final-only, and approval checks."""

    setUp = test_autocode.RetrofitTest.setUp

    def draft(self):
        lifecycle.migrate(self.state)
        lifecycle.install_draft(self.state, body(), origin="fixture")
        human.evaluate(self.state)
        lifecycle.present(self.state)
        return goals.token(self.state["goal_contract"])

    def test_combined_review_consultation_final_only_and_reopened_plan_guards(self):
        # 1. Ordinary combined review skips tester -> review_checkpoint.
        self.state["settings"]["review_routing"] = "combined"
        token = self.draft()
        lifecycle.approve(self.state, token)
        self.state.update(
            status="RUNNING",
            next_stage="tester",
            implementation={"source_revision": "rev-1"},
            current_task={"id": "task-1"},
        )
        self.assertTrue(
            stage_gate.drain(self.state, after="builder", review_stage=workflow.review_stage, from_builder=True)
        )
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertEqual(["tester"], [row["stage"] for row in self.state["stage_skips"]])

        # 2. Active checkpoint consultation tied to (task_id, contract_hash, source_revision) runs tester.
        self.state["targeted_consultation"] = {
            "requested": True,
            "question": "Verify edge case",
            "reason": "Ambiguous output",
            "task_id": "task-1",
            "contract_hash": self.state["goal_contract"]["hash"],
            "source_revision": "rev-1",
        }
        self.state["next_stage"] = "tester"
        self.assertEqual(stage_gate.RUN, stage_gate.enter(self.state, "tester", review_stage=workflow.review_stage))
        self.assertFalse(stage_gate.drain(self.state, review_stage=workflow.review_stage))
        self.assertEqual("tester", self.state["next_stage"])
        # Once tester launches on escalation, run supersedes skip in stage_decisions.
        self.state["stages"] = _launched("builder", "review_checkpoint", "tester")
        decisions = {row["stage"]: row for row in stage_decisions.view(self.state)}
        self.assertEqual(("run", 1), (decisions["tester"]["decision"], decisions["tester"]["launches"]))

        # A later Builder commit with a new source_revision expires the old consultation and skips tester again.
        self.state["stages"] = _launched("builder")
        self.state["implementation"] = {"source_revision": "rev-2"}
        self.state["next_stage"] = "tester"
        self.assertTrue(
            stage_gate.drain(self.state, after="builder", review_stage=workflow.review_stage, from_builder=True)
        )
        self.assertEqual("review_checkpoint", self.state["next_stage"])

        # 3. Reopened unapproved replacement draft raises PAUSED_WORKFLOW_APPROVAL and records no skip.
        self.state.pop("targeted_consultation", None)
        self.state.pop("stage_skips", None)
        self.draft()
        self.state.update(status="RUNNING", next_stage="tester", implementation={"source_revision": "rev-3"})
        with self.assertRaises(support.Paused) as paused:
            stage_gate.drain(self.state, after="builder", review_stage=workflow.review_stage, from_builder=True)
        self.assertEqual("PAUSED_WORKFLOW_APPROVAL", paused.exception.status)
        self.assertNotIn("stage_skips", self.state)

        # 4. Final-only mode returns builder from review_stage and records no tester skip.
        self.setUp()
        sep_token = self.draft()
        lifecycle.approve(self.state, sep_token)
        self.state["status"] = "PAUSED_REQUESTED"
        workflow.activate_final(self.state, approval_source="test")
        self.state.update(status="RUNNING", next_stage="tester", implementation={"source_revision": "rev-f"})
        self.assertEqual(stage_gate.RUN, stage_gate.enter(self.state, "tester", review_stage=workflow.review_stage))
        self.assertEqual("builder", workflow.builder_review_stage(self.state))
        self.assertNotIn("stage_skips", self.state)


class BoundaryPersistenceAndTerminalExitTests(unittest.TestCase):
    """Owner reviews #2 and #3: first-save fast-lane boundary crash test, Q&A, plan-only, and follow-up resets."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="stage-gate-cli-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.workspace = root / "project"
        self.workspace.mkdir()
        git = ["git", "-C", str(self.workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        (self.workspace / "README.md").write_text("Greeting project.\n", encoding="utf-8")
        subprocess.run([*git, "add", "README.md"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
        bindir = root / "bin"
        bindir.mkdir()
        shutil.copy2(HERE / "live_fixture_provider.py", bindir / "codex")
        (bindir / "codex").chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "AUTOCODE_HOME": str(root / "registry"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LIVE_FIXTURE_CLARITY": "clear",
        }
        for key in ("AUTOCODE_STAGE", "AUTOCODE_CALLER"):
            self.env.pop(key, None)

    def cli(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
        merged = {**self.env, **(env or {})}
        return subprocess.run(
            [sys.executable, str(HERE.parent / "tools/autocode.py"), *args],
            cwd=self.workspace,
            env=merged,
            capture_output=True,
            text=True,
            timeout=180,
        )

    def test_fast_lane_first_save_publishes_approval_and_skips_atomically_across_double_resume(self):
        # Owner review #2: stop immediately after commit_stage_result's first save of draft_plan, read public
        # status, and resume twice. Never advertise review_plan; same token works once with zero reviewer calls.
        started = self.cli("--brief", BRIEF, *FIXTURE_OPTIONS, "--in-place", "--fast-lane", "--pause-after-stage")
        self.assertEqual(2, started.returncode, started.stdout + started.stderr)
        run_dir = next((self.workspace / ".autocode/runs").iterdir())
        state_path = run_dir / "state.json"
        state = json.loads(state_path.read_text())
        self.assertEqual(["requirements_gather"], [r["stage"] for r in state["stages"]])
        crash_save = run_dir / "first-draft-save.json"
        driver = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "from unittest import mock\n"
            f"sys.path.insert(0, {str(HERE.parent / 'tools')!r})\n"
            "import autocode as runner\n"
            f"run_dir = Path({str(run_dir)!r})\n"
            f"crash_save = Path({str(crash_save)!r})\n"
            "real_commit = runner.commit_stage_result\n"
            "def stop_after_commit(cur, stage, *rest, **kw):\n"
            "    out = real_commit(cur, stage, *rest, **kw)\n"
            "    if stage == 'draft_plan':\n"
            "        crash_save.write_text((run_dir / 'state.json').read_text())\n"
            "        raise runner.orchestrator.LoopExit(2)\n"
            "    return out\n"
            "with mock.patch.object(runner, 'commit_stage_result', side_effect=stop_after_commit):\n"
            "    sys.exit(runner.main())\n"
        )
        crashed = subprocess.run(
            [sys.executable, "-c", driver, "--run-dir", str(run_dir), "--resume-paused", "--no-chat", *FIXTURE_OPTIONS],
            cwd=self.workspace,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(2, crashed.returncode, crashed.stdout + crashed.stderr)
        self.assertTrue(crash_save.is_file())
        first_saved = json.loads(crash_save.read_text())
        self.assertEqual("AWAITING_GOAL_APPROVAL", first_saved["status"])
        self.assertEqual("plan_task", first_saved["next_stage"])
        self.assertEqual(
            ["review_plan", "revise_plan", "finalize_plan"],
            [row["stage"] for row in first_saved.get("stage_skips") or []],
        )

        # Public status immediately after that crashed save already has AWAITING_GOAL_APPROVAL and all 3 skips
        # (never advertising review_plan); before CLI present() runs, needs is "continue" to display the plan.
        status_1 = json.loads(self.cli("--run-dir", str(run_dir), "--status").stdout)["view"]
        self.assertEqual("AWAITING_GOAL_APPROVAL", status_1["status"])
        self.assertEqual(
            [
                ("requirements_gather", "run"),
                ("draft_plan", "run"),
                ("review_plan", "skip"),
                ("revise_plan", "skip"),
                ("finalize_plan", "skip"),
            ],
            [(row["stage"], row["decision"]) for row in status_1["stage_decisions"]],
        )

        # Resume twice without approving: zero Plan Reviewer launches, one approval request, identical token.
        tokens: list[str] = []
        for _ in range(2):
            resumed = self.cli("--run-dir", str(run_dir), "--no-chat", *FIXTURE_OPTIONS)
            self.assertEqual(2, resumed.returncode, resumed.stdout + resumed.stderr)
            again = json.loads(self.cli("--run-dir", str(run_dir), "--status").stdout)["view"]
            self.assertEqual("approve_plan", again["needs"]["kind"])
            tokens.append(again["needs"]["token"])
            on_disk = json.loads(state_path.read_text())
            self.assertEqual(["requirements_gather", "draft_plan"], [r["stage"] for r in on_disk["stages"]])
            self.assertEqual(1, len(on_disk.get("resolver", {}).get("human_escalations") or {}))
        self.assertEqual(tokens[0], tokens[1])
        token = tokens[0]

        # The displayed token works once and is refused if replayed.
        ok = self.cli(
            "--run-dir",
            str(run_dir),
            "--approve-goal",
            "-",
            env={"AUTOCODE_APPROVE_GOAL_TOKEN": token},
        )
        self.assertEqual(0, ok.returncode, ok.stdout + ok.stderr)
        replay = self.cli(
            "--run-dir",
            str(run_dir),
            "--approve-goal",
            "-",
            env={"AUTOCODE_APPROVE_GOAL_TOKEN": token},
        )
        self.assertNotEqual(0, replay.returncode)

    def test_qa_completion_credits_requirements_only_and_followup_or_replan_clears_stale_skips(self):
        # Owner review #3: Q&A completes at Requirements, records stages 2..9 as skipped crediting only
        # requirements_gather (never person:approve_goal or runner:regression_proof), and clears on follow-up.
        qa_state: dict = {
            "version": 3,
            "status": "RUNNING",
            "phase": "DISCOVERING",
            "task": "Where is review routing selected?",
            "workspace": str(self.workspace),
            "stages": _launched("requirements_gather"),
            "workflow": {"kind": "discuss"},
            "settings": {"roles": {"requirements": {"model": "m"}}},
        }
        report = {
            "job": "discuss",
            "summary": "Selected in tools/autocode_review_routing.py.",
            "assistant_reply": "Review routing is selected in tools/autocode_review_routing.py.",
            "source_refs": ["README.md"],
            "discussion_findings": [
                {
                    "kind": "verified_fact",
                    "statement": "README documents the project.",
                    "evidence": ["README.md"],
                }
            ],
        }
        requirements_answer.answer_from_requirements(qa_state, report, {"output": "req-01.json"})
        self.assertEqual(("TASK_COMPLETE", None), (qa_state["status"], qa_state["next_stage"]))
        self.assertEqual("README.md", qa_state["answer"]["evidence"][0]["source"])
        expected_qa_stages = [
            "draft_plan",
            "review_plan",
            "revise_plan",
            "finalize_plan",
            "plan_task",
            "builder",
            "tester",
            "review_completion",
        ]
        self.assertEqual(expected_qa_stages, [row["stage"] for row in qa_state["stage_skips"]])
        for row in qa_state["stage_skips"]:
            self.assertEqual(["requirements_gather"], row["covered_by"])
            self.assertEqual(stage_gate.REQUIREMENTS_ANSWER_REASON, row["reason"])
        shown = run_view.view(qa_state)
        self.assertEqual(
            [("requirements_gather", "run"), *((s, "skip") for s in expected_qa_stages)],
            [(r["stage"], r["decision"]) for r in shown["stage_decisions"]],
        )

        # Follow-up turn clears Turn 1's terminal stage_skips so Turn 2 does not mark upcoming stages skipped.
        follow_up.accept(qa_state, "Now add greet.py.", self.workspace, "2026-12-06T00:00:00Z")
        self.assertNotIn("stage_skips", qa_state)
        qa_state["stages"].append({"stage": "draft_plan", "iteration": 1, "pid": 104})
        self.assertEqual(
            [("requirements_gather", "run"), ("draft_plan", "run")],
            [(r["stage"], r["decision"]) for r in stage_decisions.view(qa_state)],
        )

        # Starting a new planning cycle clears planning skips while preserving non-planning skips if any.
        cycle_state: dict = {
            "planning": {"adaptive": {"approved_at": fast_lane.APPROVED_AT}},
            "stage_skips": [
                {"stage": "review_plan", "after": "draft_plan", "reason": "fast", "covered_by": ["draft_plan"]},
                {"stage": "revise_plan", "after": "review_plan", "reason": "fast", "covered_by": ["draft_plan"]},
                {"stage": "finalize_plan", "after": "revise_plan", "reason": "fast", "covered_by": ["draft_plan"]},
            ],
        }
        planning_cycle.new_cycle(cycle_state)
        self.assertNotIn("stage_skips", cycle_state)


class ApprovalAssignmentAndPreflightInvariantTests(unittest.TestCase):
    """Owner review #4 & Hard Invariant #1: carried milestones, validation-first tasks, and preflight skip safety."""

    setUp = test_carryforward.CarryForwardTests.setUp
    start = test_carryforward.CarryForwardTests.start
    decision = test_carryforward.CarryForwardTests.decision
    assign = test_carryforward.CarryForwardTests.assign
    validate = test_carryforward.CarryForwardTests.validate
    accept_fixture = test_carryforward.CarryForwardTests.accept_fixture
    revise = test_carryforward.CarryForwardTests.revise

    def _prepare_joint_approval(self, draft: dict, *, kind: str = "implement", paths: list[str] | None = None) -> str:
        draft = copy.deepcopy(draft)
        for ms in draft.get("milestones") or []:
            ms.setdefault("depends_on", [])
        draft.setdefault(
            "initial_task",
            {
                "kind": kind,
                "milestone_id": draft["milestones"][0]["id"],
                "objective": draft["milestones"][0]["objective"],
                "affected_paths": ["greet.py"] if paths is None else paths,
                "requirements": ["Deliver greeting"],
                "acceptance_criteria": list(draft["milestones"][0]["acceptance_criteria"]),
                "validation_plan": ["true"],
            },
        )
        rev = support.snapshot(self.root)["revision"]
        out = str(self.run / "final-plan.json")
        Path(out).write_text("{}", encoding="utf-8")
        record = {"stage": "finalize_plan", "output": out, "source_revision": rev, "exit_code": 0}
        self.state["settings"]["joint_planning"] = True
        self.state.setdefault("stages", []).append(record)
        lifecycle.install_draft(self.state, draft, origin="finalize_plan", record=record)
        self.state["planning"] = {
            "plan_review_calls": 2,
            "reports": {"finalize_plan": {"report": {}, "output": out}},
            "final_token": goals.token(self.state["goal_contract"]),
        }
        human.evaluate(self.state)
        lifecycle.present(self.state)
        return self.state["displayed_goal"]

    def test_carried_first_milestone_and_validation_first_assignment_survive_restart_without_extra_launches(self):
        # 1. Carried first milestone goes straight to review_completion and skips plan_task, builder, tester.
        self.start()
        self.accept_fixture()
        draft = copy.deepcopy(self.state["goal_contract"]["body"])
        # Refine M2 while keeping global_scope and M1 unchanged so M1 is carried forward at approval.
        draft["milestones"][1]["objective"] = "Unicode flow (refined)"
        token = self._prepare_joint_approval(draft)
        lifecycle.approve(self.state, token)

        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertEqual(
            {"target_stage": "review_completion", "mode": "carried_milestone"},
            self.state["goal_contract"]["approval_dispatch"],
        )
        self.assertEqual(
            ["plan_task", "builder", "tester"],
            [row["stage"] for row in self.state.get("stage_skips") or []],
        )

        # Simulate restart from plan_task with saved approval_dispatch: drains back to review_completion without
        # launching plan_task or builder or probing task_planner.
        restarted = copy.deepcopy(self.state)
        restarted["next_stage"] = "plan_task"
        self.assertTrue(stage_gate.drain(restarted, after="finalize_plan"))
        self.assertEqual("review_completion", restarted["next_stage"])

        # Once review_completion runs (entering EXECUTING) or a checkpoint continuation restores to plan_task,
        # approval_dispatch no longer skips later plan_task / builder / tester turns.
        after_first_review = copy.deepcopy(self.state)
        after_first_review.update(phase="EXECUTING", next_stage="plan_task")
        after_first_review["stages"].append(
            {"stage": "review_completion", "contract_hash": after_first_review["goal_contract"]["hash"], "exit_code": 0}
        )
        self.assertEqual(stage_gate.RUN, stage_gate.enter(after_first_review, "plan_task"))
        self.assertFalse(stage_gate.drain(after_first_review))

        restored_branch = copy.deepcopy(self.state)
        restored_branch.update(next_stage="plan_task", checkpoint_continuation={"version": 1})
        self.assertEqual(stage_gate.RUN, stage_gate.enter(restored_branch, "plan_task"))
        self.assertFalse(stage_gate.drain(restored_branch))

        # 2. Validation-first joint assignment goes straight to tester and skips plan_task and builder.
        self.setUp()
        val_token = self._prepare_joint_approval(body(), kind="validate", paths=[])
        lifecycle.approve(self.state, val_token)

        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual(
            {"target_stage": "tester", "mode": "validate"},
            self.state["goal_contract"]["approval_dispatch"],
        )
        self.assertEqual(
            ["plan_task", "builder"],
            [row["stage"] for row in self.state.get("stage_skips") or []],
        )
        restarted_val = copy.deepcopy(self.state)
        restarted_val["next_stage"] = "plan_task"
        self.assertTrue(stage_gate.drain(restarted_val, after="finalize_plan"))
        self.assertEqual("tester", restarted_val["next_stage"])

        between_milestones = copy.deepcopy(self.state)
        between_milestones.pop("current_task", None)
        between_milestones.update(phase="EXECUTING", next_stage="plan_task")
        self.assertEqual(stage_gate.RUN, stage_gate.enter(between_milestones, "plan_task"))
        self.assertFalse(stage_gate.drain(between_milestones))

        # 3. A state already positioned at plan_task with an unapproved draft (not crossing out of planning)
        # neither queues goal_approval nor alters next_stage, leaving deferred preflight and execution_guard intact.
        unapproved_at_plan_task = copy.deepcopy(self.state)
        unapproved_at_plan_task["goal_contract"]["approval_status"] = "draft"
        unapproved_at_plan_task["goal_contract"]["approval_event"] = None
        unapproved_at_plan_task.update(status="RUNNING", phase="EXECUTING", next_stage="plan_task")
        queued: list[bool] = []
        self.assertFalse(stage_gate.drain(unapproved_at_plan_task, queue_approval=lambda *_a: queued.append(True)))
        self.assertEqual([], queued)
        self.assertEqual("plan_task", unapproved_at_plan_task["next_stage"])

    def test_build_loop_drains_entry_skips_before_checkout_lock_model_preflight_or_iteration_increment(self):
        # Hard Invariant #1: an un-drained fast-lane state entering build_loop.run drains 3..5 -> AWAITING_GOAL_APPROVAL
        # before check_tools, model_preflight.check, checkout_lock.exclusive, or iteration increments.
        state_path = self.run / "state.json"
        rev = support.snapshot(self.root)["revision"]
        draft_out = str(self.run / "draft-01.json")
        Path(draft_out).write_text("{}", encoding="utf-8")
        draft_record = {
            "stage": "draft_plan",
            "iteration": 1,
            "pid": 103,
            "output": draft_out,
            "source_revision": rev,
            "exit_code": 0,
        }
        self.state["settings"]["joint_planning"] = True
        self.state["settings"]["fast_lane"] = True
        lifecycle.install_draft(self.state, body(), origin="planner_draft", record=draft_record)
        self.state["planning"]["reports"]["draft_plan"] = {"report": {}, "output": draft_out}
        self.state["planning"]["adaptive"] = {
            "approved_at": fast_lane.APPROVED_AT,
            "final_stage": "draft_plan",
            "challenges": 0,
        }
        self.state["planning"]["fast_lane"] = {"text": fast_lane.SKIP_TEXT}
        self.state["stages"] = [
            *_launched("requirements_gather"),
            draft_record,
        ]
        self.state.update(status="RUNNING", next_stage="review_plan", iteration=1)
        runner.write_json(state_path, self.state)

        args = mock.MagicMock(
            _local_requirements_only=False,
            _resumed_pause=None,
            chat=False,
            pause_after_stage=False,
            unit=None,
            resume_paused=False,
        )
        with (
            mock.patch.object(build_loop.checkout_lock, "exclusive") as lock_mock,
            mock.patch.object(build_loop.model_preflight, "check") as preflight_mock,
            mock.patch.object(build_loop.tool_admission, "selected_tools") as tools_mock,
            mock.patch.object(runner, "run_role") as run_role_mock,
        ):
            code = build_loop.run(runner, args, self.state, state_path, self.run, self.root)

        self.assertIsNone(code)
        lock_mock.assert_not_called()
        preflight_mock.assert_not_called()
        tools_mock.assert_not_called()
        run_role_mock.assert_not_called()
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        self.assertEqual("plan_task", self.state["next_stage"])
        self.assertEqual(1, self.state["iteration"])
        self.assertEqual(
            ["review_plan", "revise_plan", "finalize_plan"],
            [row["stage"] for row in self.state["stage_skips"]],
        )


if __name__ == "__main__":
    unittest.main()
