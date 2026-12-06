"""Final-only routing regression tests. All provider requests are offline fixtures."""

import copy
import unittest

import autocode as runner
import autocode_completion as completion_gate
import autocode_support as s
import autocode_workflow as w
from goal_fixtures import envelope

from . import test_workflow


class FinalWorkflowTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    record = test_workflow.WorkflowTests.record
    report = test_workflow.WorkflowTests.report
    apply = test_workflow.WorkflowTests.apply

    def enable(self):
        test_workflow.WorkflowTests.enable(self)
        self.state["status"] = "PAUSED_REQUESTED"
        w.activate_final(self.state, approval_source="Explicit final-only approval")
        self.state["status"] = "RUNNING"

    def implementation(self, action="CONTINUE"):
        value = {
            **envelope(self.state),
            "summary": "Changes tested",
            "changed_files": [],
            "commands_run": ["test-greeting"],
            "results": ["self-check"],
            "remaining_risks": [],
            "evidence_refs": [str(self.evidence)],
            "addressed_requirements": ["C1"],
            "untested_behavior": [],
            "recommended_checks": [],
        }
        value["continuation"] = {
            "action": action,
            "plan": ["Approved task"],
            "reason": "Concrete debugging issue",
            "question": "Why does the boundary fail?",
            "self_assessment": self.report()["validation"],
            "next_task": {
                "kind": "implement",
                "objective": "Next approved Builder batch",
                "affected_paths": ["greet.py"],
                "milestone_id": "M1",
                "requirements": ["Preserve greeting"],
                "acceptance_criteria": ["C1"],
                "validation_plan": ["Run greeting tests"],
            },
        }
        return value

    def implement(self, value=None):
        record = {
            **self.record(),
            "role": "builder",
            "stage": "builder",
            "after_ref": "saved-after",
            # This domain fixture changes no product file. Public subprocess
            # cases below exercise real Builder deltas and runner proof.
            "changed_files": [],
        }
        runner.apply_result(self.state, "builder", value or self.implementation(), record, self.root, self.run)

    def test_continue_goes_directly_to_glm_and_retains_goal(self):
        self.enable()
        goal = copy.deepcopy(self.state["goal_contract"])
        iteration = self.state["iteration"]
        self.implement()
        self.assertEqual("builder", self.state["next_stage"])
        self.assertEqual("Next approved Builder batch", self.state["current_task"]["objective"])
        self.assertEqual(goal, self.state["goal_contract"])
        self.assertEqual(iteration + 1, self.state["iteration"])

    def test_unknown_criteria_cannot_expand_next_task(self):
        self.enable()
        value = self.implementation()
        value["continuation"]["next_task"]["acceptance_criteria"] = ["Invented"]
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            self.implement(value)
        self.assertEqual(before, self.state)

    def test_self_check_is_not_independent_and_cannot_complete(self):
        self.enable()
        self.implement(self.implementation("REQUEST_FINAL_AUDIT"))
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertNotIn("validation", self.state)
        self.assertFalse(completion_gate.completion_ready(self.state, self.report()["decision"], s.snapshot(self.root)))
        self.assertFalse(self.state["final_audit_request"]["independent"])
        self.apply()
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        self.assertTrue(self.state["validation"]["final_audit"])

    def test_incomplete_or_missing_self_evidence_never_calls_astra(self):
        for mutation in ("untested", "criterion", "command"):
            self.enable()
            value = self.implementation("REQUEST_FINAL_AUDIT")
            if mutation == "untested":
                value["untested_behavior"] = ["Missing cases"]
            if mutation == "criterion":
                value["continuation"]["self_assessment"]["criterion_results"][0]["status"] = "NOT_VERIFIED"
            if mutation == "command":
                value["continuation"]["self_assessment"]["checks"][0]["command"] = "not-executed"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.implement(value)
            self.assertNotIn("final_audit_request", self.state)

    def test_astra_dispatch_requires_fresh_explicit_final_request(self):
        self.enable()
        with self.assertRaises(s.Paused):
            w.dispatch_guard(self.state, "review_checkpoint", self.root)
        self.implement(self.implementation("REQUEST_FINAL_AUDIT"))
        w.dispatch_guard(self.state, "review_checkpoint", self.root)
        self.evidence.write_text("changed")
        # Change actual source, not just ignored run-scoped evidence.
        (self.root / "new-code.py").write_text("# changed source")
        with self.assertRaises(s.Paused):
            w.dispatch_guard(self.state, "review_checkpoint", self.root)

    def test_sol_is_explicit_and_returns_directly_to_glm(self):
        self.enable()
        with self.assertRaises(s.Paused):
            w.dispatch_guard(self.state, "tester", self.root)
        self.implement(self.implementation("ESCALATE_SOL"))
        self.assertEqual("tester", self.state["next_stage"])
        record = {**self.record(), "role": "tester", "stage": "tester"}
        runner.apply_result(self.state, "tester", self.report()["validation"], record, self.root, self.run)
        self.assertEqual("builder", self.state["next_stage"])
        self.assertNotIn("validation", self.state)
        self.assertEqual(1, len(self.state["consultation_reports"]))

    def test_empty_escalation_rejected(self):
        self.enable()
        value = self.implementation("ESCALATE_SOL")
        value["continuation"]["question"] = ""
        with self.assertRaises(ValueError):
            self.implement(value)

    def test_material_question_waits_for_user_not_gpt(self):
        self.enable()
        value = self.implementation("WAITING_FOR_USER")
        value["user_request"].update(
            kind="permission",
            discovered="Needs external access",
            impact="Cannot continue",
            decision_needed="Approve external access?",
            options=["Approve", "Decline"],
        )
        self.implement(value)
        # The request is queued, then published by the runner's writer boundary.
        self.assertEqual("RESOLVER_PENDING", self.state["status"])
        runner.lifecycle.human.evaluate(self.state)
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertEqual("permission", runner.lifecycle.human.current(self.state)["scope"])

    def test_final_audit_cannot_dispatch_sol(self):
        self.enable()
        self.implement(self.implementation("REQUEST_FINAL_AUDIT"))
        report = self.report()
        report["consult_sol"].update(requested=True, question="Ask Sol", reason="Investigate")
        with self.assertRaises(ValueError):
            self.apply(report)

    def test_rejected_final_audit_returns_to_glm(self):
        self.enable()
        self.implement(self.implementation("REQUEST_FINAL_AUDIT"))
        report = self.report()
        report["validation"]["verdict"] = "FAIL"
        report["validation"]["criterion_results"][0]["status"] = "FAIL"
        report["decision"].update(
            status="REWORK",
            next_objective="Repair required CLI boundary",
            next_task={
                "kind": "implement",
                "milestone_id": "M1",
                "requirements": ["Fix boundary"],
                "acceptance_criteria": ["C1"],
                "validation_plan": ["Run boundary test"],
            },
        )
        self.apply(report)
        self.assertEqual("builder", self.state["next_stage"])

    def test_ac8_final_only_builder_exits_record_no_tester_skip(self):
        self.enable()
        self.implement(self.implementation("CONTINUE"))
        self.assertEqual("builder", self.state["next_stage"])
        self.assertNotIn("stage_skips", self.state)
        self.setUp()
        self.enable()
        self.implement(self.implementation("REQUEST_FINAL_AUDIT"))
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertNotIn("stage_skips", self.state)


class FinalSubprocessTests(test_workflow.WorkflowSubprocessTests):
    def prepare(self, mode):
        run = super().prepare(mode)
        _, state = self.saved()
        w.activate_final(state, approval_source="explicit final-only fixture approval")
        s.atomic_json(run / "state.json", state)
        return run

    def test_same_run_implementation_review_completion_without_sol(self):
        run = self.prepare("no-human")
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 0)
        _, state = self.saved()
        self.assertEqual("COMPLETE", state["phase"])
        self.assertEqual(
            ["builder", "builder", "review_checkpoint"],
            [r["stage"] for r in state["stages"] if r["stage"] in ("builder", "tester", "review_checkpoint")],
        )
        before = (run / "state.json").read_bytes()
        self.launch(["--run-dir", str(run), "--no-chat"], 0)
        self.assertEqual(before, (run / "state.json").read_bytes())

    def test_rework_returns_to_glm_then_independent_checkpoint(self):
        # Explicit consultation is followed by implementation, never a Plan Reviewer milestone call.
        run = self.prepare("sol-escalation")
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 0)
        _, state = self.saved()
        self.assertEqual(
            ["builder", "tester", "builder", "review_checkpoint"],
            [r["stage"] for r in state["stages"] if r["stage"] in ("builder", "tester", "review_checkpoint")],
        )
