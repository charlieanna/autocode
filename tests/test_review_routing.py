"""Public combined-review selection remains bound to the exact approved plan."""

import argparse
import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_resolver_human as human
import autocode_support as support
import autocode_workflow as workflow
from goal_fixtures import approve_fixture, body

from . import test_autocode, test_subprocess

try:
    import autocode_review_routing as routing
except ImportError:
    routing = None


class RoutingConfigTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(routing, "the public review-routing policy is missing")

    def test_argument_and_new_run_choices(self):
        parser = argparse.ArgumentParser()
        routing.add_argument(parser)
        self.assertIsNone(parser.parse_args([]).review_routing)
        self.assertEqual("combined", parser.parse_args(["--review-routing", "combined"]).review_routing)
        self.assertEqual("separate", routing.configured({}, None, started=False))
        self.assertEqual("combined", routing.configured({}, "combined", started=False))
        with self.assertRaisesRegex(ValueError, "milestone checkpoints"):
            routing.configured({"milestone_checkpoints": {"enabled": True}}, "combined", started=False)

    def test_saved_choices_cannot_change_and_missing_means_separate(self):
        self.assertEqual("separate", routing.configured({}, None, started=True))
        saved = {"review_routing": "combined"}
        for selected in (None, "combined"):
            self.assertEqual("combined", routing.configured(saved, selected, started=True))
        for previous, selected in (({}, "combined"), (saved, "separate")):
            with self.assertRaisesRegex(ValueError, "new-run policy"):
                routing.configured(previous, selected, started=True)


class PlanApprovalTests(unittest.TestCase):
    setUp = test_autocode.RetrofitTest.setUp

    def draft(self):
        lifecycle.migrate(self.state)
        lifecycle.install_draft(self.state, body(), origin="fixture")
        human.evaluate(self.state)
        lifecycle.present(self.state)
        return goals.token(self.state["goal_contract"])

    def test_selection_is_shown_hashed_and_activated_only_by_exact_plan_approval(self):
        self.assertIsNotNone(routing, "the public review-routing policy is missing")
        self.state["settings"]["review_routing"] = "combined"
        selected = self.draft()
        self.assertIn(routing.POLICY, self.state["goal_contract"]["body"]["constraints"])
        self.assertIn(routing.POLICY, lifecycle.render(self.state))
        self.assertIn(routing.POLICY, lifecycle.approval_screen(self.state))
        self.assertIn(routing.POLICY, "\n".join(lifecycle.approval_summary(self.state)))
        self.assertFalse(workflow.enabled(self.state))
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            lifecycle.approve(self.state, "stale-token")
        self.assertEqual(before, self.state)
        lifecycle.approve(self.state, selected, source="agent review under owner delegation 2026-10-29")
        provenance.stamp(before, self.state, {"command": "autocode --approve-goal", "claimed_as": "delegated agent"})
        self.assertEqual("review_checkpoint", workflow.review_stage(self.state))
        self.assertEqual(before["settings"]["roles"], self.state["settings"]["roles"])
        event = self.state["goal_contract"]["approval_event"]
        self.assertEqual(event, self.state["settings"]["workflow"]["approval_event"])
        self.assertEqual("agent review under owner delegation 2026-10-29", event["source"])
        self.state["user_events"].remove(event)
        with self.assertRaises(support.Paused):
            workflow.guard(self.state)

    def test_reapproval_rebinds_the_policy_and_a_new_draft_cannot_reuse_old_approval(self):
        self.assertIsNotNone(routing, "the public review-routing policy is missing")
        self.state["settings"]["review_routing"] = "combined"
        first = self.draft()
        lifecycle.approve(self.state, first)
        second = self.draft()
        self.assertNotEqual(first, second)
        with self.assertRaises(support.Paused):
            workflow.guard(self.state)
        lifecycle.approve(self.state, second)
        self.assertEqual("review_checkpoint", workflow.review_stage(self.state))
        self.state["settings"]["review_routing"] = "separate"
        with self.assertRaises(support.Paused):
            workflow.guard(self.state)

    def test_a_policy_absent_from_the_reviewed_contract_cannot_be_activated(self):
        self.assertIsNotNone(routing, "the public review-routing policy is missing")
        selected = self.draft()
        self.state["settings"]["review_routing"] = "combined"
        with self.assertRaisesRegex(ValueError, "displayed plan"):
            lifecycle.approve(self.state, selected)
        self.assertFalse(goals.approved(self.state))

    def test_separate_review_keeps_the_existing_plan_and_approval_behavior(self):
        self.assertIsNotNone(routing, "the public review-routing policy is missing")
        original = body()
        self.assertEqual(original, routing.contract_body(self.state, original))
        approve_fixture(self.state, goals)
        self.assertEqual("tester", workflow.review_stage(self.state))
        self.assertNotIn("workflow", self.state["settings"])

    def test_legacy_workflow_approvals_still_require_their_exact_policy(self):
        approve_fixture(self.state, goals)
        self.state["status"] = "PAUSED_REQUESTED"
        workflow.activate(self.state, approval_source="legacy explicit operator choice")
        self.assertEqual("review_checkpoint", workflow.review_stage(self.state))
        with mock.patch.object(workflow, "APPROVAL_TEXT", "different policy"):
            with self.assertRaises(support.Paused):
                workflow.guard(self.state)

    def test_reopened_or_replanned_combined_review_allows_planning_stages_and_blocks_execution_until_reapproved(self):
        import autocode_resolve_repair_job as resolve_repair_job
        import autocode_stage_context as stage_context

        workspace = Path(self.state["workspace"])
        self.state["settings"]["review_routing"] = "combined"
        first = self.draft()
        lifecycle.approve(self.state, first)
        first_event = self.state["settings"]["workflow"]["approval_event"]

        resolve_repair_job._apply_replan(
            self.state,
            {"stage": "builder"},
            {"guidance": "Redraft plan around observed API"},
            {"output": "rr.json"},
        )
        self.assertFalse(goals.approved(self.state))
        self.assertEqual("draft_plan", self.state["next_stage"])

        for stage in (
            "requirements_gather",
            "draft_plan",
            "review_plan",
            "revise_plan",
            "finalize_plan",
            "draft_plan_report_repair",
            "collect_design",
            "check_design",
        ):
            with self.subTest(planning_stage=stage):
                self.assertFalse(workflow.requires_approved_plan(self.state, stage))
                workflow.stage_guard(self.state, stage)
                workflow.dispatch_guard(self.state, stage, workspace)

        self.state["stuck_investigation"] = {"stage": "draft_plan"}
        self.assertFalse(workflow.requires_approved_plan(self.state, "investigate_stuck"))
        workflow.stage_guard(self.state, "investigate_stuck")
        self.state["resolve_repair_request"] = {"stage": "draft_plan"}
        self.assertFalse(workflow.requires_approved_plan(self.state, "resolve_repair"))
        workflow.stage_guard(self.state, "resolve_repair")
        stage_context.context_packet(self.state, "check_design", workspace / ".autocode" / "state.json")

        for stage in (
            "plan_task",
            "orchestrator",
            "write_acceptance_tests",
            "builder",
            "tester",
            "review_checkpoint",
            "review_completion",
            "resolve",
            "",
        ):
            with self.subTest(execution_stage=stage):
                self.assertTrue(workflow.requires_approved_plan(self.state, stage))
                with self.assertRaises(support.Paused) as paused:
                    workflow.dispatch_guard(self.state, stage, workspace)
                self.assertEqual("PAUSED_WORKFLOW_APPROVAL", paused.exception.status)

        self.state["phase"] = "EXECUTING"
        self.state["stuck_investigation"] = {"stage": "builder"}
        with self.assertRaises(support.Paused) as paused:
            workflow.stage_guard(self.state, "investigate_stuck")
        self.assertEqual("PAUSED_WORKFLOW_APPROVAL", paused.exception.status)
        self.state["resolve_repair_request"] = {"stage": "builder"}
        with self.assertRaises(support.Paused) as paused:
            workflow.stage_guard(self.state, "resolve_repair")
        self.assertEqual("PAUSED_WORKFLOW_APPROVAL", paused.exception.status)

        self.state["settings"]["milestone_checkpoints"] = {"enabled": True}
        with self.assertRaises(support.Paused) as conflict:
            workflow.dispatch_guard(self.state, "draft_plan", workspace)
        self.assertEqual("PAUSED_WORKFLOW_CONFLICT", conflict.exception.status)
        self.state["settings"]["milestone_checkpoints"] = {"enabled": False}

        second = self.draft()
        lifecycle.approve(self.state, second)
        self.assertNotEqual(first_event, self.state["settings"]["workflow"]["approval_event"])
        self.assertEqual(
            self.state["goal_contract"]["approval_event"], self.state["settings"]["workflow"]["approval_event"]
        )
        workflow.stage_guard(self.state, "builder")
        workflow.guard(self.state)

    def test_contract_body_deduplicates_existing_combined_review_disclosure(self):
        self.state["settings"]["review_routing"] = "combined"
        draft = body()
        draft["constraints"] = [
            "Keep Python stdlib only",
            "Combined review: the configured Completion Reviewer independently tests Builder work in one call.",
            routing.POLICY,
        ]
        normalized = routing.contract_body(self.state, draft)
        disclosures = [c for c in normalized["constraints"] if c.startswith(routing.POLICY_PREFIX)]
        self.assertEqual([routing.POLICY], disclosures)

    def _apply_builder_change(self, state, *, content="print('hello')\n", tag="b1"):
        import json

        import autocode as runner
        import autopilot

        before = support.snapshot(self.root)
        before_ref = str(self.run / f"{tag}.before.json")
        support.atomic_json(before_ref, before)
        (self.root / "greet.py").write_text(content, encoding="utf-8")
        after = support.snapshot(self.root)
        after_ref = str(self.run / f"{tag}.after.json")
        support.atomic_json(after_ref, after)
        events = self.run / f"{tag}.jsonl"
        events.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "id": "cmd1",
                        "command": "true",
                        "exit_code": 0,
                        "aggregated_output": "ok",
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        out = self.run / f"{tag}.json"
        out.write_text("{}", encoding="utf-8")
        contract = state["goal_contract"]
        if not state.get("current_task"):
            state["current_task"] = {
                "id": "task-1",
                "kind": "implement",
                "milestone_id": "M1",
                "affected_paths": ["greet.py", "test_greeting.py"],
                "acceptance_criteria": ["C1"],
                "contract_hash": contract["hash"],
                "contract_revision": contract["revision"],
                "source_revision": before["revision"],
            }
        record = {
            "stage": "builder",
            "role": "builder",
            "iteration": 1,
            "pid": 103,
            "output": str(out),
            "events": str(events),
            "changed_files": ["greet.py"],
            "before_ref": before_ref,
            "after_ref": after_ref,
            "source_revision": after["revision"],
            "contract_hash": contract["hash"],
            "contract_revision": contract["revision"],
            "task_id": state["current_task"]["id"],
            "exit_code": 0,
            "accounted": True,
        }
        value = {
            "summary": "Implemented greeting",
            "changed_files": ["greet.py"],
            "commands_run": ["true"],
            "evidence_refs": ["event:cmd1"],
            "addressed_requirements": ["C1"],
            "untested_behavior": [],
            "recommended_checks": [],
            "contract_revision": contract["revision"],
            "contract_hash": contract["hash"],
            "task_id": state["current_task"]["id"],
            "deferred_backlog": [],
            "user_request": {
                "kind": "none",
                "discovered": "",
                "impact": "",
                "decision_needed": "",
                "options": [],
                "proposed_delta": "",
            },
        }
        autopilot.apply_build_result(runner, state, value, record, self.root, self.run)
        return record

    def test_ac2_the_builder_exit_records_the_tester_skip_once_under_combined_review_only(self):
        expected_skip = [
            {
                "stage": "tester",
                "after": "builder",
                "reason": "combined review: review_checkpoint does the Tester job in one call, so no separate Tester launch",
                "covered_by": ["review_checkpoint", "runner:regression_proof"],
            }
        ]
        # Approved combined-review run records the skip once, even across two Builder reports.
        self.state["settings"]["review_routing"] = "combined"
        token = self.draft()
        self.assertIn(routing.POLICY, self.state["goal_contract"]["body"]["constraints"])
        lifecycle.approve(self.state, token)
        self._apply_builder_change(self.state, content="print('v1')\n", tag="b1")
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertEqual(expected_skip, self.state.get("stage_skips"))
        self._apply_builder_change(self.state, content="print('v2')\n", tag="b2")
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertEqual(expected_skip, self.state.get("stage_skips"))

        # Reopened combined run (unapproved replacement draft) stops at PAUSED_WORKFLOW_APPROVAL with no skip.
        self.state.pop("stage_skips", None)
        self.draft()
        with self.assertRaises(support.Paused) as paused:
            self._apply_builder_change(self.state, content="print('v3')\n", tag="b3")
        self.assertEqual("PAUSED_WORKFLOW_APPROVAL", paused.exception.status)
        self.assertNotIn("stage_skips", self.state)

        # Approved separate-review run routes to tester and writes no stage_skips key.
        self.setUp()
        self.state["settings"]["review_routing"] = "separate"
        sep_token = self.draft()
        lifecycle.approve(self.state, sep_token)
        self._apply_builder_change(self.state, content="print('sep')\n", tag="b_sep")
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotIn("stage_skips", self.state)

    def test_ac4_a_real_tester_launch_supersedes_the_recorded_skip(self):
        import json

        import autocode as runner
        import autocode_run_view as run_view
        from goal_fixtures import envelope

        expected_skip = [
            {
                "stage": "tester",
                "after": "builder",
                "reason": "combined review: review_checkpoint does the Tester job in one call, so no separate Tester launch",
                "covered_by": ["review_checkpoint", "runner:regression_proof"],
            }
        ]
        self.state["settings"]["review_routing"] = "combined"
        token = self.draft()
        lifecycle.approve(self.state, token)
        self._apply_builder_change(self.state, content="print('hello')\n", tag="b1")
        self.assertEqual(expected_skip, self.state.get("stage_skips"))

        events = self.run / "checkpoint.jsonl"
        events.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "id": "check",
                        "command": "true",
                        "exit_code": 0,
                        "aggregated_output": "passed",
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        checkpoint_record = {
            "stage": "review_checkpoint",
            "role": "task_planner",
            "iteration": 1,
            "pid": 103,
            "events": str(events),
            "source_revision": support.snapshot(self.root)["revision"],
            "changed_files": [],
            "output": str(self.run / "checkpoint.json"),
        }
        common = envelope(self.state)
        report = {
            "validation": {
                **common,
                "verdict": "PASS",
                "findings": [],
                "checks_run": ["true"],
                "unverified_criteria": [],
                "checks": [{"command": "true", "exit_code": 0, "evidence_ref": "event:check"}],
                "end_to_end_result": {
                    "status": "PASS",
                    "summary": "Independent execution",
                    "evidence_refs": ["event:check"],
                },
                "criterion_results": [{"id": "C1", "status": "PASS", "evidence_refs": ["event:check"]}],
            },
            "decision": {
                **common,
                "status": "CONTINUE",
                "acceptance_criteria": [
                    {**c, "status": "verified", "evidence": "Independent event:check"}
                    for c in self.state["acceptance_criteria"]
                ],
                "evidence": ["event:check"],
                "next_objective": "Consult Tester on boundary",
                "blocker": "",
                "plan": ["Consult Tester"],
                "affected_paths": [],
                "agreed_limitations": [],
                "next_task": {
                    "kind": "validate",
                    "milestone_id": "M1",
                    "requirements": ["Print Hello, NAME"],
                    "acceptance_criteria": ["C1"],
                    "validation_plan": ["Run true"],
                },
            },
            "consult_sol": {
                "requested": True,
                "question": "Check edge case",
                "reason": "Need standalone Tester check",
            },
        }
        runner.apply_result(self.state, "review_checkpoint", report, checkpoint_record, self.root, self.run)
        self.assertTrue(self.state.get("targeted_consultation"))
        self.assertEqual("tester", self.state["next_stage"])

        self.state["stages"].append({"stage": "tester", "iteration": 2, "pid": 103})
        self.state["next_stage"] = "review_completion"
        shown = run_view.view(self.state)
        decisions = shown["stage_decisions"]
        tester_rows = [row for row in decisions if row["stage"] == "tester"]
        self.assertEqual(1, len(tester_rows))
        self.assertEqual("run", tester_rows[0]["decision"])
        self.assertEqual(1, tester_rows[0]["launches"])
        self.assertFalse(any(row["decision"] == "skip" for row in decisions))
        self.assertEqual(expected_skip, self.state["stage_skips"])
        tester_pipe = next(row for row in shown["pipeline"] if row["job"] == "tester")
        self.assertEqual("ran", tester_pipe["state"])
        self.assertIsNone(tester_pipe["reason"])

    def test_ac5_a_resumed_run_keeps_its_planning_skips_and_gains_the_tester_skip(self):
        import autocode_fast_lane as fast_lane
        import autocode_run_view as run_view

        expected_reason = (
            "combined review: review_checkpoint does the Tester job in one call, so no separate Tester launch"
        )
        self.state["settings"]["review_routing"] = "combined"
        token = self.draft()
        lifecycle.approve(self.state, token)
        self.state.pop("stage_skips", None)
        self.state["planning"] = {"adaptive": {"approved_at": "draft_plan#fast_lane", "challenges": 0}}
        self.state["stages"] = [
            {"stage": stage, "iteration": 1, "pid": 103} for stage in ("requirements_gather", "draft_plan", "builder")
        ]
        self._apply_builder_change(self.state, content="print('resumed')\n", tag="b_resumed")
        self.state["stages"].append({"stage": "review_checkpoint", "iteration": 1, "pid": 103})
        decisions = run_view.view(self.state)["stage_decisions"]
        self.assertEqual(
            [
                ("requirements_gather", "run"),
                ("draft_plan", "run"),
                ("review_plan", "skip"),
                ("revise_plan", "skip"),
                ("finalize_plan", "skip"),
                ("builder", "run"),
                ("tester", "skip"),
                ("review_checkpoint", "run"),
            ],
            [(row["stage"], row["decision"]) for row in decisions],
        )
        for row in decisions[2:5]:
            self.assertEqual(fast_lane.SKIP_TEXT, row["reason"])
            self.assertEqual(["draft_plan", "person:approve_goal"], row["covered_by"])
        tester_row = decisions[6]
        self.assertEqual(expected_reason, tester_row["reason"])
        self.assertEqual(["review_checkpoint", "runner:regression_proof"], tester_row["covered_by"])

    def test_ac20_a_combined_review_run_finishes_with_the_tester_skip_row_in_its_status_view(self):
        import os
        import shutil
        import subprocess
        import tempfile

        import autocode_taskrun as taskrun
        import autocode_util as util

        from tests.test_taskrun import BRIEF, FIXTURE_OPTIONS, HERE

        temp = tempfile.TemporaryDirectory(prefix="combined-review-e2e-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        workspace = root / "project"
        workspace.mkdir()
        git = ["git", "-C", str(workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "init", "-q", str(workspace)], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        bindir = root / "bin"
        bindir.mkdir()
        shutil.copy2(HERE / "live_fixture_provider.py", bindir / "codex")
        (bindir / "codex").chmod(0o755)
        env = {
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "AUTOCODE_HOME": str(root / "registry"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        run = taskrun.TaskRun.start(
            workspace, BRIEF, options=(*FIXTURE_OPTIONS, "--review-routing", "combined"), env=env, timeout=300
        )
        view = run.status()
        need = view["needs"] or {}
        self.assertEqual("approve_plan", need.get("kind"), view["stop_reason"])
        run.approve_plan(need["token"])
        done = run.advance_until_input()
        self.assertEqual("TASK_COMPLETE", done["status"], done.get("stop_reason"))
        decisions = done["stage_decisions"]
        review_runs = [
            row["stage"]
            for row in decisions
            if row["decision"] == "run" and row["stage"] in ("tester", "review_checkpoint", "review_completion")
        ]
        self.assertEqual(["review_checkpoint"], review_runs)
        expected_tester = {
            "stage": "tester",
            "job": "tester",
            "label": "Tester",
            "decision": "skip",
            "reason": "combined review: review_checkpoint does the Tester job in one call, so no separate Tester launch",
            "covered_by": ["review_checkpoint", "runner:regression_proof"],
            "launches": 0,
            "effort_choice": None,
        }
        stages = [row["stage"] for row in decisions]
        self.assertIn("tester", stages)
        tester_idx = stages.index("tester")
        self.assertEqual(expected_tester, decisions[tester_idx])
        self.assertLess(stages.index("builder"), tester_idx)
        self.assertLess(tester_idx, stages.index("review_checkpoint"))
        tester_pipe = next(row for row in done["pipeline"] if row["job"] == "tester")
        self.assertEqual("ran", tester_pipe["state"])
        saved = util.read(Path(done["run_dir"]) / "state.json")
        self.assertEqual("PASS", saved["validation"]["verdict"])


@unittest.skipUnless(sys.platform.startswith("linux"), "supervised fake-provider flow requires supported Linux")
class PublicCombinedRoutingTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def test_cli_approves_and_completes_with_one_combined_review_without_private_state_edits(self):
        import json

        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        started = self.launch(["Build greeting", "--review-routing", "combined", "--chat"], 2, answers="CLI\nno\n")
        self.assertNotIn("unrecognized arguments", started.stderr)
        run, state = self.saved()
        self.assertEqual("AWAITING_GOAL_APPROVAL", state["status"])
        self.assertIn(routing.POLICY, state["goal_contract"]["body"]["constraints"])
        self.launch(["--run-dir", str(run), "--approve-goal", state["displayed_goal"], "--no-chat"], 0)
        self.launch(["--run-dir", str(run), "--no-chat"], 0)
        _, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        reviews = [
            row["stage"]
            for row in state["stages"]
            if row["stage"] in ("tester", "review_completion", "review_checkpoint")
        ]
        self.assertEqual(["review_checkpoint"], reviews)
        self.assertEqual("PASS", state["validation"]["verdict"])
        status_view = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        tester_skips = [
            row for row in status_view["stage_decisions"] if row["stage"] == "tester" and row["decision"] == "skip"
        ]
        self.assertEqual(
            [
                {
                    "stage": "tester",
                    "job": "tester",
                    "label": "Tester",
                    "decision": "skip",
                    "reason": "combined review: review_checkpoint does the Tester job in one call, so no separate Tester launch",
                    "covered_by": ["review_checkpoint", "runner:regression_proof"],
                    "launches": 0,
                    "effort_choice": None,
                }
            ],
            tester_skips,
        )
        tester_pipe = next(row for row in status_view["pipeline"] if row["job"] == "tester")
        self.assertEqual("ran", tester_pipe["state"])


import autocode_approval_provenance as provenance
