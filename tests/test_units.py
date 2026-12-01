"""Real CLI unit boundaries with isolated workspaces and offline providers."""

import copy
import json
import os
import sys
import unittest
from pathlib import Path

import autocode as runner
import autocode_resolver_human as human
import autocode_support as support
import autopilot as orchestrator

from . import test_dispatch, test_goals, test_planning, test_subprocess


class UnitFlow(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    fixture = test_dispatch.DispatchCliTests.fixture
    new_run_engine_args = ("--engine", "codex")

    def select(self, name):
        script = Path(__file__).resolve().parents[1] / "tools" / (name + ".py")
        # A module without a script entry runs nothing and exits 0, so a test that launched one would pass its
        # exit-code check having run no flow at all.
        entry = 'if __name__ == "__main__"' in script.read_text(encoding="utf-8")
        self.assertTrue(entry, f"tools/{name}.py has no script entry; launch the CLI (autocode.py) instead")
        self.entry = [sys.executable, str(script)]

    def test_separate_units_plan_parallel_build_review_dependency_and_complete(self):
        self.fixture()
        self.select("autoplanner")
        self.launch(["Produce two outputs and combine", "--max-parallel-builders", "2", "--chat"], 0, answers="yes\n")
        run, state = self.saved()
        token = state["goal_contract"]["hash"]
        self.assertEqual(["draft_plan"], [r["stage"] for r in state["stages"]])
        self.assertEqual("autocode", orchestrator.pending_unit(state))
        self.assertFalse((self.project / "a.txt").exists())
        self.assertEqual("approved-plan", state["unit_handoffs"]["autoplanner"]["kind"])

        self.select("autocode_build")
        self.launch(["--run-dir", str(run), "--no-chat"], 0)
        state = self.saved()[1]
        self.assertEqual("tester", state["next_stage"])
        self.assertTrue((self.project / "a.txt").exists())
        self.assertTrue((self.project / "b.txt").exists())
        self.assertFalse((self.project / "combined.txt").exists())
        candidate = json.loads(Path(state["unit_handoffs"]["autocode"]["path"]).read_text())
        self.assertEqual(token, candidate["contract_hash"])
        self.assertEqual(state["implementation"]["source_revision"], candidate["source_revision"])
        self.assertEqual(["M1", "M2"], [w["milestone_id"] for w in state["orchestration_history"][0]["workers"]])

        self.select("autoreview")
        self.launch(["--run-dir", str(run), "--no-chat"], 0)
        state = self.saved()[1]
        self.assertEqual("orchestrator", state["next_stage"])
        self.assertFalse((self.project / "combined.txt").exists())
        self.assertEqual("review-result", state["unit_handoffs"]["autoreview"]["kind"])

        self.select("autocode_build")
        self.launch(["--run-dir", str(run), "--no-chat"], 0)
        self.assertEqual("tester", self.saved()[1]["next_stage"])
        self.select("autoreview")
        self.launch(["--run-dir", str(run), "--no-chat"], 0)
        state = self.saved()[1]
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertEqual(token, state["goal_contract"]["hash"])
        self.assertEqual({"autoplanner", "autocode", "autoreview"}, set(state["unit_handoffs"]))
        for handoff in state["unit_handoffs"].values():
            self.assertEqual(handoff["hash"], support.digest(json.loads(Path(handoff["path"]).read_text())))

    def test_build_cannot_create_or_approve_an_unplanned_task(self):
        self.select("autocode_build")
        result = self.launch(["Build anything", "--no-chat"], 2)
        self.assertIn("require an existing --run-dir", result.stderr)
        self.assertFalse((self.project / ".autocode/runs").exists())

    def test_unit_entrypoint_cannot_be_overridden(self):
        self.select("autoplanner")
        result = self.launch(["Idea", "--unit", "autocode"], 2)
        self.assertIn("runs only autoplanner", result.stderr)


class JointPlannerUnit(unittest.TestCase):
    setUp = UnitFlow.setUp
    launch = test_planning.JointFlow.launch
    saved = UnitFlow.saved
    select = UnitFlow.select
    new_run_engine_args = ()
    prepare = test_planning.JointFlow.prepare

    def test_joint_planner_stops_after_approval_without_a_builder(self):
        self.select("autoplanner")
        self.prepare()
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        run, state = self.saved()
        self.assertEqual("approved", state["goal_contract"]["approval_status"])
        self.assertFalse(any(r["stage"] in ("builder", "tester") for r in state["stages"]))
        self.assertTrue(all(orchestrator.unit_for(r["stage"]) == "autoplanner" for r in state["stages"]))
        self.assertEqual("autocode", orchestrator.pending_unit(state))
        plan = json.loads(Path(state["unit_handoffs"]["autoplanner"]["path"]).read_text())
        self.assertEqual(state["goal_contract"], plan["contract"])


class ResolverFlow(unittest.TestCase):
    def setUp(self):
        UnitFlow.setUp(self)
        # These tests exercise the Resolver unit; complete first repairs may bypass it.
        self.env["AUTOCODE_FIXTURE_INCOMPLETE_REWORK"] = "1"

    launch = UnitFlow.launch
    saved = UnitFlow.saved
    select = UnitFlow.select
    new_run_engine_args = ("--engine", "codex")

    def test_autopilot_controls_all_four_units_through_repair_and_completion(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "rework"
        # The CLI drives the controller (autopilot) through all four units; the controller is not a script (#4291).
        self.select("autocode")
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        run, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        stages = [r["stage"] for r in state["stages"]]
        self.assertEqual(
            [
                "draft_plan",
                "draft_plan",
                "plan_task",
                # A build that changes product code owes the runner's proof (#2474), recorded as its own stage.
                "builder",
                "regression_proof",
                # The unproven change goes back to the Builder once before any Tester.
                "builder",
                "regression_proof",
                # Its second failing proof goes to the Investigator, which names no cause here, so the Tester
                # reviews it after one fresh proof (autocode_proof_investigation).
                "investigate_stuck",
                "regression_proof",
                "tester",
                "review_completion",
                "resolve",
                "builder",
                "regression_proof",
                "tester",
                "review_completion",
            ],
            stages,
        )
        self.assertEqual(set(orchestrator.UNITS), set(state["unit_handoffs"]))
        self.assertEqual("PASS", state["validation"]["verdict"])
        self.assertEqual(1, len(state["resolution_history"]))
        self.assertEqual(1, sum(e["kind"] == "goal_approval" for e in state["user_events"]))

    def rejected_build(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "rework"
        self.select("autoplanner")
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        run, _ = self.saved()
        args = ["--run-dir", str(run), "--no-chat"]
        self.select("autocode_build")
        self.launch(args, 0)
        self.select("autoreview")
        self.launch(args, 0)
        # The unproven change goes back to the Builder once before any Tester; the second review is the Tester's.
        self.assertEqual("builder", self.saved()[1]["next_stage"])
        self.select("autocode_build")
        self.launch(args, 0)
        self.select("autoreview")
        self.launch(args, 0)
        self.investigate_then_review(args)
        self.assertEqual("resolve", self.saved()[1]["next_stage"])
        return run, args

    def investigate_then_review(self, args):
        # The second failing proof goes to the Investigator first; it names no cause, so the Tester reviews it.
        self.assertEqual("investigate_stuck", self.saved()[1]["next_stage"])
        self.select("autoresolver")
        self.launch(args, 0)
        self.assertEqual("tester", self.saved()[1]["next_stage"])
        self.select("autoreview")
        self.launch(args, 0)

    def test_resolution_is_read_only_and_hands_back_to_build_and_independent_review(self):
        run, args = self.rejected_build()
        before = support.snapshot(self.project)["revision"]
        original = self.saved()[1]
        self.select("autoresolver")
        self.launch(args, 0)
        state = self.saved()[1]
        self.assertEqual(before, support.snapshot(self.project)["revision"])
        self.assertEqual("autocode", orchestrator.pending_unit(state))
        self.assertEqual(original["goal_contract"], state["goal_contract"])
        self.assertEqual("FAIL", state["validation"]["verdict"])
        self.assertNotEqual(state["sessions"]["resolver"], state["sessions"]["task_planner"])
        self.assertNotEqual(state["sessions"]["resolver"], state["sessions"]["completion"])
        artifact = state["unit_handoffs"]["autoresolver"]
        plan = json.loads(Path(artifact["path"]).read_text())
        self.assertEqual("repair-plan", plan["kind"])
        self.assertEqual(1, len(plan["tasks"]))
        self.assertEqual([], plan["tasks"][0]["depends_on"])
        self.assertEqual(state["current_task"], {k: v for k, v in plan["tasks"][0].items() if k != "depends_on"})
        self.assertTrue(plan["tasks"][0]["validation_plan"])
        self.assertEqual(artifact["hash"], support.digest(plan))
        self.select("autocode_build")
        self.launch(args, 0)
        self.select("autoreview")
        self.launch(args, 0)
        state = self.saved()[1]
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertEqual(2, sum(r["stage"] == "tester" for r in state["stages"]))

    def test_changed_source_pauses_resolver_without_launching_a_writer(self):
        run, args = self.rejected_build()
        (self.project / "greet.py").write_text("# Changed after review\n")
        count = len(self.saved()[1]["stages"])
        self.select("autoresolver")
        self.launch(args, 2)
        state = self.saved()[1]
        self.assertEqual("PAUSED_STALE_HANDOFF", state["status"])
        self.assertEqual(count, len(state["stages"]))

    def test_explicit_resolver_retry_reaches_one_read_only_diagnosis(self):
        self.env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), self.env["PATH"]))
        probe = self.root / "provider-launches.jsonl"
        self.env["AUTOCODE_REGISTRY_LAUNCH_PROBE"] = str(probe)
        self.env["AUTOCODE_FIXTURE_MODE"] = "rework"
        self.select("autoplanner")
        self.launch(["Build greeting", "--no-chat"], 2)
        run, _ = self.saved()
        args = ["--run-dir", str(run), "--no-chat"]
        self.launch([*args, "--answer", "Q1=CLI"], 0)
        self.launch(args, 2)
        view = json.loads(self.launch([*args, "--status"], 0).stdout)["view"]
        self.launch([*args, "--approve-goal", view["needs"]["token"]], 0)
        # The unproven change goes back to the Builder once before any Tester; the second review is the Tester's.
        for _ in range(2):
            self.select("autocode_build")
            self.launch(args, 0)
            self.select("autoreview")
            self.launch(args, 0)
        self.investigate_then_review(args)
        _, state = self.saved()
        self.assertEqual("resolve", state["next_stage"])
        revision = support.snapshot(self.project)["revision"]
        for index in range(3):
            output = run / f"rejected-resolver-{index}.json"
            output.write_text('{"status":"REWORK"}')
            record = {
                "stage": "resolve",
                "iteration": state["iteration"],
                "role": "task_planner",
                "output": str(output),
                "source_revision": revision,
                "rejected": True,
            }
            runner.failures.record(state, record, ValueError("invalid report"), support.now())
            state["stages"].append(record)
        state.update(status="PAUSED_REPEATED_FAILURE", phase="PAUSED_OR_BLOCKED")
        support.atomic_json(run / "state.json", state)
        history = copy.deepcopy(state["failure_history"])
        self.select("autoresolver")

        def launches():
            return [json.loads(line) for line in probe.read_text().splitlines()]

        before = launches()

        # Start from the repeated-failure boundary. ResolverSafety separately
        # verifies that absent, stale and already-spent grants cannot prepare it.
        self.launch([*args, "--resume-paused", "--retry-failed-stage"], 0)
        retried = self.saved()[1]
        after = launches()
        attempts = after[len(before) :]
        self.assertEqual(["resolve"], [row["stage"] for row in attempts])
        self.assertEqual(revision, support.snapshot(self.project)["revision"])
        self.assertEqual(history, retried["failure_history"])
        self.assertEqual(state["goal_contract"], retried["goal_contract"])
        self.assertEqual("autocode", orchestrator.pending_unit(retried))
        # The completed diagnosis is handed to the Builder; relaunching this
        # unit cannot spend the saved authorization on another Resolver call.
        self.launch(args, 0)
        self.assertEqual(after, launches())

    def test_changed_evidence_pauses_resolution(self):
        run, args = self.rejected_build()
        evidence = next(iter(self.saved()[1]["resolution_request"]["evidence_hashes"]))
        Path(evidence).write_text("changed evidence")
        self.select("autoresolver")
        self.launch(args, 2)
        self.assertEqual("PAUSED_STALE_HANDOFF", self.saved()[1]["status"])


class UnitRouting(unittest.TestCase):
    def test_pending_repair_is_owned_by_its_original_unit(self):
        state = {"next_stage": "builder", "pending_report_repair": {"original": {"stage": "tester"}}}
        self.assertEqual("autoreview", orchestrator.pending_unit(state))
        with self.assertRaisesRegex(ValueError, "No unit owns"):
            orchestrator.unit_for("unknown-stage")


class ResolverSafety(unittest.TestCase):
    setUp = test_goals.GoalTests.setUp
    draft = test_goals.GoalTests.draft
    approve = test_goals.GoalTests.approve
    decision = test_goals.GoalTests.decision

    def ready(self):
        self.approve()
        runner.apply_result(self.state, "plan_task", self.decision(), {"output": "plan"}, self.root, self.run)
        value = self.decision("REWORK")
        output = self.run / "review.json"
        output.write_text(json.dumps(value))
        record = {"output": str(output), "source_revision": support.snapshot(self.root)["revision"]}
        runner.apply_result(self.state, "review_completion", value, record, self.root, self.run)
        value["diagnosis"] = "Missing input validation"
        return value, record

    def rejected(self, value, record):
        before = copy.deepcopy(self.state)
        with self.assertRaises((ValueError, support.Paused)):
            runner.apply_result(self.state, "resolve", value, record, self.root, self.run)
        self.assertEqual(before, self.state)

    def test_cannot_self_approve_completion(self):
        value, record = self.ready()
        value["status"] = "COMPLETE"
        self.rejected(value, record)

    def test_cannot_change_approved_criteria(self):
        value, record = self.ready()
        value["acceptance_criteria"][0]["description"] = "Changed scope"
        # Change the actual criterion definition key, not a report-only field.
        value["acceptance_criteria"][0]["id"] = "UNAPPROVED"
        self.rejected(value, record)

    def test_a_blocked_question_survives_a_restated_criterion(self):
        value, record = self.ready()
        approved = copy.deepcopy(self.state["acceptance_criteria"])
        value["status"] = "BLOCKED"
        value["user_request"] = {
            "kind": "permission",
            "discovered": "The proof inherited PYTHONPATH",
            "impact": "The baseline stays broken until the proof environment is isolated",
            "decision_needed": "Clear inherited PYTHONPATH for this run proof?",
            "options": ["Clear it", "Keep paused"],
            "proposed_delta": "",
        }
        value["acceptance_criteria"][0]["criterion"] = approved[0]["criterion"] + " "
        runner.apply_result(self.state, "resolve", value, record, self.root, self.run)
        self.assertEqual(approved, self.state["acceptance_criteria"])
        self.assertEqual("RESOLVER_PENDING", self.state["status"])
        questions = human.internal_questions(self.state)
        self.assertEqual("Clear inherited PYTHONPATH for this run proof?", questions[0]["question"])

    def test_requires_diagnosis(self):
        value, record = self.ready()
        value["diagnosis"] = ""
        self.rejected(value, record)

    def test_authorized_retry_can_prepare_the_same_bound_resolver_handoff(self):
        self.ready()
        revision = support.snapshot(self.root)["revision"]
        for index in range(3):
            record = {
                "stage": "resolve",
                "iteration": 1,
                "output": str(self.run / f"failed-resolver-{index}.json"),
                "source_revision": revision,
                "rejected": True,
            }
            runner.failures.record(self.state, record, ValueError("invalid report"), support.now())
            self.state["stages"].append(record)
        self.state["status"] = "PAUSED_REPEATED_FAILURE"
        with self.assertRaises(support.Paused):
            runner.repeated_failure_resume_guard(self.state, self.root)
        authorization = runner.authorize_failure_retry(self.state, self.run, self.root)
        runner.repeated_failure_resume_guard(self.state, self.root, authorization=authorization)
        for denied in (
            None,
            {**authorization, "consumed": False},
            {**authorization, "_novelty_consumed": True},
            {**authorization, "failure_key": "different"},
            {**authorization, "identity": {**authorization["identity"], "stage": "builder"}},
            {**authorization, "count": authorization["count"] + 1},
            {**authorization, "count": True},
            {**authorization, "count": float(authorization["count"])},
            {**authorization, "source_revision": "different"},
        ):
            with self.subTest(authorization=denied), self.assertRaises(support.Paused):
                orchestrator.prepare_request(
                    self.state,
                    "resolve",
                    self.run / "state.json",
                    runner.SCHEMA_DIR,
                    retry_authorization=denied,
                )
        request = orchestrator.prepare_request(
            self.state,
            "resolve",
            self.run / "state.json",
            runner.SCHEMA_DIR,
            retry_authorization=authorization,
        )
        self.assertFalse(request.allow_write)
        self.assertEqual("resolver", request.route_role)
        self.assertEqual(["REWORK", "BLOCKED"], request.schema["properties"]["status"]["enum"])
        with self.assertRaises(support.Paused):
            runner.repeated_failure_resume_guard(self.state, self.root, authorization=authorization)

    def test_validation_repair_still_requires_defect_evidence(self):
        value, record = self.ready()
        value["next_task"]["kind"] = "validate"
        value["evidence"] = []
        self.rejected(value, record)

    def test_source_writes_are_rejected(self):
        value, record = self.ready()
        record["changed_files"] = ["greet.py"]
        self.rejected(value, record)

    def test_judging_stages_launch_operational_write_while_planning_stays_read_only(self):
        # The Validator/Completion Owner/checkpoint must write runner-owned capture
        # receipts and reports under .autocode/, which a read-only sandbox forbids;
        # their source contract stays enforced by the after-stage snapshot.
        from units import common

        for stage in ("tester", "review_completion", "review_checkpoint"):
            self.assertEqual("workspace-write", common.launch_sandbox(stage, False), stage)
        for stage in ("requirements_gather", "plan_task", "revise_plan", "draft_plan"):
            self.assertEqual("read-only", common.launch_sandbox(stage, False), stage)
        self.assertEqual("workspace-write", common.launch_sandbox("builder", True))


class UnitHandoffs(unittest.TestCase):
    setUp = test_goals.GoalTests.setUp
    draft = test_goals.GoalTests.draft
    approve = test_goals.GoalTests.approve

    def test_handoffs_are_immutable_and_cannot_authorize_a_draft(self):
        self.approve()
        exports = orchestrator.publish_handoffs(self.state, self.run)
        path = Path(exports["autoplanner"]["path"])
        plan = json.loads(path.read_text())
        self.assertEqual(self.state["goal_contract"], plan["contract"])
        path.write_text("{}")
        with self.assertRaisesRegex(ValueError, "handoff was modified"):
            orchestrator.publish_handoffs(self.state, self.run)
        self.state["goal_contract"]["approval_status"] = "draft"
        self.assertEqual({}, orchestrator.publish_handoffs(self.state, self.run))

    def test_handoff_publication_is_idempotent(self):
        self.approve()
        exports = orchestrator.publish_handoffs(self.state, self.run)
        path = Path(exports["autoplanner"]["path"])
        timestamp = path.stat().st_mtime_ns
        self.assertEqual(exports, orchestrator.publish_handoffs(self.state, self.run))
        self.assertEqual(timestamp, path.stat().st_mtime_ns)


if __name__ == "__main__":
    unittest.main()
