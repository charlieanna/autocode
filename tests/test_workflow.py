"""Builder-first routing uses fake providers; tests never contact subscription services."""

import copy
import json
import sys
import unittest
from unittest import mock

import autocode as runner
import autocode_checkpoint_shape as checkpoint_shape
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_report_check as report_check
import autocode_stage_context as stage_context
import autocode_support as s
import autocode_workflow as workflow
from goal_fixtures import approve_fixture, envelope

from . import test_autocode, test_subprocess
from . import test_changed_code_evidence_cli as changed_code_fixture


class WorkflowTests(unittest.TestCase):
    setUp = test_autocode.RetrofitTest.setUp

    def enable(self):
        self.state["settings"].pop("workflow", None)
        approve_fixture(self.state, goals)
        self.state["status"] = "PAUSED_REQUESTED"
        workflow.activate(self.state, approval_source="explicit user approval fixture")
        self.state["status"] = "RUNNING"

    def record(self):
        events = self.run / "validation.jsonl"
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
            + "\n"
        )
        return {
            "stage": "review_checkpoint",
            "role": "task_planner",
            "iteration": 5,
            "events": str(events),
            "source_revision": s.snapshot(self.root)["revision"],
            "changed_files": [],
            "output": str(self.run / "checkpoint.json"),
        }

    def report(self):
        common = envelope(self.state)
        validation = {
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
        }
        decision = {
            **common,
            "status": "COMPLETE",
            "acceptance_criteria": [
                {**c, "status": "verified", "evidence": "Independent event:check"}
                for c in self.state["acceptance_criteria"]
            ],
            "evidence": ["event:check"],
            "next_objective": "",
            "blocker": "",
            "plan": ["Done"],
            "affected_paths": [],
            "agreed_limitations": [],
            "next_task": {
                "kind": "none",
                "milestone_id": "",
                "requirements": [],
                "acceptance_criteria": [],
                "validation_plan": [],
            },
        }
        return {
            "validation": validation,
            "decision": decision,
            "consult_sol": {"requested": False, "question": "", "reason": ""},
        }

    def apply(self, report=None, record=None):
        runner.apply_result(
            self.state, "review_checkpoint", report or self.report(), record or self.record(), self.root, self.run
        )

    def test_activation_preserves_completed_work_contract_sessions_and_models(self):
        approve_fixture(self.state, goals)
        self.state.update(status="PAUSED_REQUESTED", next_stage="tester")
        before = copy.deepcopy(self.state)
        workflow.activate(self.state, approval_source="user said yes")
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        for key in ("goal_contract", "sessions", "stages", "history", "acceptance_criteria", "iteration"):
            self.assertEqual(before[key], self.state[key])
        self.assertEqual(before["settings"]["roles"], self.state["settings"]["roles"])
        self.assertFalse(self.state["settings"]["headroom"]["enabled"])

    def test_no_approval_or_changed_goal_rejects_policy(self):
        self.enable()
        self.state["user_events"].pop()
        with self.assertRaises(s.Paused):
            workflow.guard(self.state)
        self.enable()
        self.state["goal_contract"]["hash"] = "changed"
        with self.assertRaises(s.Paused):
            workflow.guard(self.state)

    def test_active_or_unreconciled_stage_cannot_migrate(self):
        for field in ("active_stage", "pending_report_repair", "uncertain_artifacts"):
            with self.subTest(field=field):
                self.enable()
                self.state["status"] = "PAUSED_REQUESTED"
                self.state[field] = {"pending": True}
                with self.assertRaises(ValueError):
                    workflow.activate(self.state, approval_source="yes")
                self.state.pop(field)

    def test_legacy_policy_unchanged(self):
        self.assertEqual("tester", workflow.review_stage(self.state))

    def test_rollback_preserves_work_but_requires_sol_revalidation(self):
        self.enable()
        self.apply()
        stages = copy.deepcopy(self.state["stages"])
        sessions = copy.deepcopy(self.state["sessions"])
        workflow.rollback(self.state)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])
        self.assertEqual(stages, self.state["stages"])
        self.assertEqual(sessions, self.state["sessions"])
        self.assertNotIn("validation", self.state)

    def test_rollback_cannot_interrupt_active_worker(self):
        self.enable()
        with self.assertRaises(ValueError):
            workflow.rollback(self.state)

    def test_independent_checkpoint_completes_with_one_receipt(self):
        self.enable()
        self.apply()
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        self.assertEqual("task_planner", self.state["validation"]["reviewer_role"])
        self.assertEqual(1, len(self.state["stages"]))
        self.assertEqual(1, len(self.state["history"]))

    def test_text_left_in_an_unrequested_escalation_is_dropped_not_refused(self):
        # A GLM-5.3 combined review's repair was refused as "Unused Validator escalation must be empty" (2026-12-01).
        self.enable()
        report = self.report()
        report["consult_sol"] = {"requested": False, "question": "None needed", "reason": "n/a"}
        self.apply(report)
        self.assertEqual("TASK_COMPLETE", self.state["status"])

    def test_halves_that_disagree_on_the_persons_decision_are_refused_and_named_by_report_check(self):
        self.enable()
        report = self.report()
        report["validation"]["user_request"] = {**report["validation"]["user_request"], "kind": "clarification"}
        with self.assertRaisesRegex(ValueError, "Validation and decision must agree on the pending user decision"):
            self.apply(report)
        spec = report_check.build_spec(stage="review_checkpoint", workspace=self.root, schema={})
        errors = report_check.check_report(json.dumps(report), spec=spec)
        self.assertTrue(any(e.startswith(checkpoint_shape.DISAGREE) for e in errors), errors)
        report = self.report()
        report["consult_sol"] = {"requested": True, "question": "Check it", "reason": "Unsure"}
        errors = report_check.check_report(json.dumps(report), spec=spec)
        self.assertIn(checkpoint_shape.ESCALATION, errors)
        report["consult_sol"] = {"requested": False, "question": "None needed", "reason": ""}
        self.assertFalse(
            [e for e in report_check.check_report(json.dumps(report), spec=spec) if "scalation" in e or "agree" in e]
        )

    def test_glm_first_v1_complete_is_refused_not_rework_without_the_runner_observation(self):
        # #451 open item: under glm_first_v1 the checkpoint report holds the validation
        # and the decision together, so its decision is written before the runner's
        # observation. A COMPLETE there is refused (fail closed), not turned into REWORK.
        self.enable()
        self.assertEqual(workflow.MODE, self.state["settings"]["workflow"]["mode"])
        # A disclosed CLI output format is a runner observation (brief_acceptance).
        # The contract has no sealed manifest, so the observation is not ready.
        self.state["task"] = (
            "Build a to-do CLI. `todo.py list` prints every to-do as `ID TEXT [open|done]` one per line and exits 0."
        )
        report, record = self.report(), self.record()
        self.assertEqual("COMPLETE", report["decision"]["status"])
        with self.assertRaises((s.Paused, ValueError)) as caught:
            self.apply(report, record)
        message = " ".join(str(arg) for arg in getattr(caught.exception, "args", ())) or str(caught.exception)
        status = getattr(caught.exception, "status", "")
        # Fail closed: either the completion gate or the runner's observation refuses
        # the COMPLETE claim. It is never rewritten into a REWORK task.
        self.assertTrue(
            status == "PAUSED_COMPLETION_GATE"
            or "original brief" in message.lower()
            or "observation" in message.lower(),
            message,
        )
        self.assertNotEqual("TASK_COMPLETE", self.state.get("status"))
        self.assertNotEqual("REWORK", self.state.get("status"))
        task = self.state.get("current_task") or {}
        self.assertNotEqual("REWORK", task.get("kind"))
        self.assertNotEqual("REWORK", task.get("next_objective") or task.get("objective") or "")
        # The decision the checkpoint wrote is still COMPLETE, not a correction.
        self.assertNotIn("REWORK", message)

    def test_missing_evidence_does_not_partially_accept_validation(self):
        self.enable()
        report = self.report()
        report["validation"]["checks"][0]["evidence_ref"] = "event:missing"
        report["validation"]["checks"][0]["command"] = "never-executed-command"
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            self.apply(report)
        self.assertEqual(before, self.state)

    def test_stale_code_unverified_criterion_and_failed_check_cannot_complete(self):
        for mode in ("stale", "unverified", "failed", "wrong-role"):
            self.enable()
            report = self.report()
            record = self.record()
            if mode == "stale":
                record["source_revision"] = "old"
            if mode == "unverified":
                report["validation"]["criterion_results"][0]["status"] = "NOT_VERIFIED"
            if mode == "failed":
                report["validation"]["checks"][0]["exit_code"] = 1
            if mode == "wrong-role":
                record["role"] = "builder"
            with self.subTest(mode=mode), self.assertRaises((s.Paused, ValueError)):
                self.apply(report, record)

    def test_blocking_findings_cannot_complete(self):
        self.enable()
        report = self.report()
        report["validation"]["findings"] = [
            {
                "severity": "high",
                "blocking": True,
                "finding": "Gap",
                "evidence": "event:check",
                "reproduction_steps": ["Run test"],
                "expected": "Good",
                "actual": "Bad",
                "why_it_matters": "Required",
                "suggested_correction": "Fix",
            }
        ]
        with self.assertRaises(s.Paused):
            self.apply(report)

    def open_findings(self):
        import autocode_findings as findings_ledger

        scope = findings_ledger.report_scope(self.state)
        self.state["findings_ledger"] = [
            {
                "id": fid,
                "source": source,
                "status": "open",
                "blocking": True,
                "severity": "high",
                "finding": fid,
                "evidence": "event:check",
                "scope": copy.deepcopy(scope),
                "times_reported": 1,
            }
            for fid, source in (("F-tester00001", "tester"), ("F-planner0001", "task_planner"))
        ]

    def test_one_combined_review_closes_its_findings_in_either_report(self):
        # Live fast-lane run, 2026-11-29: the combined review owns findings in both ledgers, the Tester's (from
        # its validation) and the Completion Reviewer's (from its decision). It resolved each defect in the other
        # report, which closed nothing, and completion paused for the person with both still open.
        self.enable()
        self.open_findings()
        report = self.report()
        resolved = lambda fid: {"id": fid, "disposition": "resolved", "evidence": "event:check passes"}  # noqa: E731
        report["validation"]["finding_dispositions"] = [resolved("F-planner0001")]
        report["decision"]["finding_dispositions"] = [resolved("F-tester00001"), resolved("F-planner0001")]
        self.apply(report)
        self.assertEqual(
            {"F-tester00001": "resolved", "F-planner0001": "resolved"},
            {row["id"]: row["status"] for row in self.state["findings_ledger"]},
        )
        self.assertEqual("TASK_COMPLETE", self.state["status"])

    def test_builder_user_request_under_combined_review_reaches_review_checkpoint_and_completes(self):
        self.enable()
        common = envelope(self.state)
        builder_report = {
            **common,
            "summary": "Implemented the fix; two unrelated sandbox socket tests failed.",
            "changed_files": ["README.md"],
            "checks_run": ["true"],
            "evidence_refs": ["README.md"],
            "risks": [],
            "user_request": {
                "kind": "contradiction",
                "discovered": "Unrelated socket test failed in Seatbelt",
                "decision_needed": "Accept sandbox-only socket failure",
                "impact": "Full suite check fails only inside Seatbelt",
                "options": ["Accept", "Require localhost bind"],
                "proposed_delta": "",
            },
        }
        builder_record = {
            "stage": "builder",
            "role": "builder",
            "iteration": 1,
            "events": self.record()["events"],
            "source_revision": s.snapshot(self.root)["revision"],
            "changed_files": ["README.md"],
            "output": str(self.run / "builder.json"),
        }
        runner.apply_result(self.state, "builder", builder_report, builder_record, self.root, self.run)
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertEqual("builder", self.state["agent_request"]["role"])
        self.assertTrue(any(row.get("stage") == "tester" for row in self.state.get("stage_skips", [])))
        self.apply()
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        self.assertNotIn("agent_request", self.state)
        self.assertEqual("PASS", self.state["validation"]["verdict"])

    def test_builder_user_request_under_combined_review_still_escalates_blocked_decision_to_review_checkpoint(self):
        self.enable()
        req = {
            "kind": "contradiction",
            "discovered": "Approved contract conflicts with existing behavior",
            "decision_needed": "Choose which behavior wins",
            "impact": "Determines the public return value",
            "options": ["Keep old behavior", "Use new behavior"],
            "proposed_delta": "",
        }
        common = envelope(self.state)
        builder_report = {
            **common,
            "summary": "Blocked by genuine contradiction",
            "changed_files": [],
            "checks_run": [],
            "evidence_refs": [],
            "risks": [],
            "user_request": req,
        }
        builder_record = {
            "stage": "builder",
            "role": "builder",
            "iteration": 1,
            "events": self.record()["events"],
            "source_revision": s.snapshot(self.root)["revision"],
            "changed_files": [],
            "output": str(self.run / "builder.json"),
        }
        runner.apply_result(self.state, "builder", builder_report, builder_record, self.root, self.run)
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        checkpoint = self.report()
        checkpoint["validation"].update(
            verdict="BLOCKED",
            checks=[],
            checks_run=[],
            criterion_results=[{"id": "C1", "status": "NOT_VERIFIED", "evidence_refs": []}],
            end_to_end_result={
                "status": "NOT_VERIFIED",
                "summary": "Blocked pending user decision",
                "evidence_refs": [],
            },
            user_request=req,
        )
        checkpoint["decision"].update(
            status="BLOCKED",
            blocker="Need user decision",
            acceptance_criteria=[
                {**c, "status": "blocked", "evidence": "Waiting on user"} for c in self.state["acceptance_criteria"]
            ],
            user_request=req,
        )
        self.apply(checkpoint)
        self.assertEqual("RESOLVER_PENDING", self.state["status"])
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertEqual("review_checkpoint", self.state["resolver_human_proposal"]["next_stage"])

    def test_builder_user_request_out_of_scope_under_combined_review_still_pauses_assignment_scope(self):
        self.enable()
        self.state["current_task"] = {
            "id": "t1",
            "affected_paths": ["README.md"],
            "contract_hash": self.state["goal_contract"]["hash"],
            "contract_revision": self.state["goal_contract"]["revision"],
        }
        common = envelope(self.state)
        builder_report = {
            **common,
            "summary": "Edited an out-of-scope file and asked a question",
            "changed_files": ["outside.py"],
            "checks_run": ["true"],
            "evidence_refs": ["README.md"],
            "risks": [],
            "user_request": {
                "kind": "contradiction",
                "discovered": "Unrelated failure",
                "decision_needed": "Accept it",
                "impact": "Scope check must still fail",
                "options": ["Accept"],
                "proposed_delta": "",
            },
        }
        builder_record = {
            "stage": "builder",
            "role": "builder",
            "iteration": 1,
            "events": self.record()["events"],
            "source_revision": s.snapshot(self.root)["revision"],
            "changed_files": ["outside.py"],
            "output": str(self.run / "builder.json"),
        }
        with self.assertRaises(s.Paused) as caught:
            runner.apply_result(self.state, "builder", builder_report, builder_record, self.root, self.run)
        self.assertEqual("PAUSED_ASSIGNMENT_SCOPE", caught.exception.status)
        self.assertNotIn("agent_request", self.state)

    def test_builder_user_request_under_combined_review_still_refuses_complete_with_open_blocking_finding(self):
        self.enable()
        self.open_findings()
        common = envelope(self.state)
        builder_report = {
            **common,
            "summary": "Submitted change with question",
            "changed_files": ["README.md"],
            "checks_run": ["true"],
            "evidence_refs": ["README.md"],
            "risks": [],
            "user_request": {
                "kind": "contradiction",
                "discovered": "Sandbox limitation",
                "decision_needed": "Confirm",
                "impact": "Check still requires valid completion proof",
                "options": ["Confirm"],
                "proposed_delta": "",
            },
        }
        builder_record = {
            "stage": "builder",
            "role": "builder",
            "iteration": 1,
            "events": self.record()["events"],
            "source_revision": s.snapshot(self.root)["revision"],
            "changed_files": ["README.md"],
            "output": str(self.run / "builder.json"),
        }
        runner.apply_result(self.state, "builder", builder_report, builder_record, self.root, self.run)
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        with self.assertRaises(s.Paused) as caught:
            self.apply()
        self.assertEqual("PAUSED_COMPLETION_GATE", caught.exception.status)
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])

    def test_normal_builder_round_clears_stale_agent_request_and_restores_builder_first(self):
        import autocode_completion_result as completion_result
        import autocode_proof_findings as proof_findings

        self.enable()
        (self.root / "README.md").write_text("hi\n")
        self.state["agent_request"] = {"role": "builder", "request": {"kind": "contradiction"}}
        common = envelope(self.state)
        builder_report = {
            **common,
            "summary": "Normal build round with no user_request",
            "changed_files": ["README.md"],
            "checks_run": ["true"],
            "evidence_refs": ["README.md"],
            "risks": [],
            "user_request": {
                "kind": "none",
                "discovered": "",
                "decision_needed": "",
                "impact": "",
                "options": [],
                "proposed_delta": "",
            },
        }
        rev = s.snapshot(self.root)["revision"]
        builder_record = {
            "stage": "builder",
            "role": "builder",
            "iteration": 2,
            "events": self.record()["events"],
            "source_revision": rev,
            "changed_files": ["README.md"],
            "after_ref": None,
            "diff_ref": None,
            "output": str(self.run / "builder-2.json"),
        }
        runner.apply_result(self.state, "builder", builder_report, builder_record, self.root, self.run)
        self.assertNotIn("agent_request", self.state)
        self.state["regression_proof"] = {
            "verdict": "FAIL",
            "failures": ["No regression test"],
            "source_revision": rev,
            "path": str(self.run / "verification.json"),
        }
        proof_findings.reconcile(self.state, rev, required=True, proved=False, reason="Completion rejected")
        self.assertTrue(completion_result._builder_first(self.state, rev, stage="review_checkpoint"))
        self.assertEqual("builder", self.state["next_stage"])

    def test_wait_for_user_permission_reuse_and_operational_settle_preserve_review_checkpoint(self):
        import autocode_operational_settle as operational_settle
        from units import autoresolver

        self.enable()
        # 1. Permission reuse honors next_stage="review_checkpoint"
        req = {
            "kind": "permission",
            "discovered": "Need tool access",
            "decision_needed": "Allow access",
            "impact": "Allows test run",
            "options": ["Allow", "Deny"],
            "proposed_delta": "",
        }
        ans_event = {
            "kind": "permission_answer",
            "actor": "user_cli",
            "contract_token": lifecycle.token(self.state["goal_contract"]),
            "request": req,
            "text": "Deny",
        }
        self.state.setdefault("user_events", []).append(ans_event)
        self.state.setdefault("answers", {})["ans-1"] = ans_event
        lifecycle.wait_for_user(self.state, req, origin={"stage": "review_completion"}, next_stage="review_checkpoint")
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("review_checkpoint", self.state["next_stage"])

        # 2. Operational timeout settle honors next_stage="review_checkpoint"
        timeout_req = {
            "kind": "permission",
            "discovered": "Verification timed out",
            "decision_needed": "Raise test timeout",
            "impact": "Lets suite finish",
            "options": ["Raise to 5400s", "Decline"],
            "proposed_delta": json.dumps(
                {
                    "operational_options": [
                        {"option": "Raise to 5400s", "changes": {"settings.regression.test_timeout": 5400}},
                        {"option": "Decline", "changes": {}},
                    ]
                }
            ),
        }
        self.state["next_stage"] = "builder"
        with mock.patch.object(operational_settle, "settle", return_value=True):
            lifecycle.wait_for_user(
                self.state, timeout_req, origin={"stage": "review_completion"}, next_stage="review_checkpoint"
            )
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("review_checkpoint", self.state["next_stage"])

        # 3. autoresolver.wait_on_existing_diagnosis preserves review_checkpoint under combined review
        diag_path = self.run / "resolver-diag.json"
        diag_path.write_text("{}")
        self.state["resolution_request"] = {"source_stage": "review_completion", "evidence_hashes": {}}
        autoresolver.wait_on_existing_diagnosis(
            self.state,
            {"user_request": {"kind": "none"}},
            {"output": str(self.run / "review.json"), "source_revision": s.snapshot(self.root)["revision"]},
            {"diagnosis": "Still blocked", "diagnosis_output": str(diag_path), "evidence_hashes": {}},
            source_stage="review_completion",
        )
        self.assertEqual("review_checkpoint", self.state["next_stage"])
        self.assertEqual("review_checkpoint", self.state["resolver_human_proposal"]["next_stage"])

    def test_a_combined_review_naming_its_new_finding_in_words_assigns_every_open_finding(self):
        # Live fast-lane run, 2026-11-29: a finding gets its id only when its report is recorded, so the combined
        # review wrote the new finding's description in next_task.findings; it was refused three times and the
        # run stopped. The runner assigns every open finding instead and records the correction.
        self.enable()
        report = self.report()
        report["validation"].update(verdict="FAIL")
        report["validation"]["criterion_results"][0]["status"] = "FAIL"
        report["validation"]["end_to_end_result"]["status"] = "FAIL"
        report["validation"]["findings"] = [
            {
                "severity": "high",
                "blocking": True,
                "finding": "The new test passes on the original code",
                "evidence": "event:check",
                "reproduction_steps": ["Run test"],
                "expected": "Fails on base",
                "actual": "Passes on base",
                "why_it_matters": "No regression proof",
                "suggested_correction": "Assert the reported case",
            }
        ]
        report["decision"].update(status="REWORK", next_objective="Make the test fail on the original code")
        report["decision"]["acceptance_criteria"] = [
            {**c, "status": "unverified", "evidence": ""} for c in self.state["acceptance_criteria"]
        ]
        report["decision"]["affected_paths"] = ["greet.py", "test_greeting.py"]
        report["decision"]["next_task"] = {
            **report["decision"]["next_task"],
            "kind": "implement",
            "milestone_id": "M1",
            "acceptance_criteria": [c["id"] for c in self.state["acceptance_criteria"]],
            "requirements": ["The test fails on the original code"],
            "validation_plan": ["true"],
            "findings": ["The new test passes on the original code, so it proves nothing"],
        }
        self.apply(report)
        opened = [row["id"] for row in self.state["findings_ledger"] if row["status"] == "open"]
        self.assertEqual(1, len(opened))
        self.assertEqual(opened, self.state["current_task"]["findings"])

    def test_the_combined_review_is_told_it_owns_both_reports_findings(self):
        self.enable()
        self.open_findings()
        prompt, _ = stage_context.context_packet(self.state, "review_checkpoint", self.run / "state.json")
        policy = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])["review_identity_policy"]
        self.assertEqual(["F-tester00001", "F-planner0001"], policy["own_open_finding_ids"])
        self.assertEqual(
            {"validation": ["F-tester00001"], "decision": ["F-planner0001"]}, policy["open_finding_ids_by_report"]
        )

    def test_human_review_still_required(self):
        self.enable()
        # Use native draft/approval so no test relies on an unsealed contract.
        body = copy.deepcopy(self.state["goal_contract"]["body"])
        body["acceptance_criteria"][0]["human_review"] = True
        lifecycle.install_draft(self.state, body, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, goals.token(self.state["goal_contract"]))
        self.state["settings"].pop("workflow")
        self.state["status"] = "PAUSED_REQUESTED"
        workflow.activate(self.state, approval_source="yes")
        self.state["status"] = "RUNNING"
        self.apply()
        lifecycle.human.evaluate(self.state)  # the runner's writer boundary publishes the review request
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertEqual("human_review", lifecycle.human.current(self.state)["scope"])

    def test_targeted_sol_consultation_preserves_task_and_cannot_complete(self):
        self.enable()
        report = self.report()
        report["consult_sol"] = {
            "requested": True,
            "question": "Check unusual boundary",
            "reason": "Unresolved ambiguity",
        }
        with self.assertRaises(ValueError):
            self.apply(report)
        report["decision"].update(status="CONTINUE", next_objective="Check boundary")
        report["decision"]["next_task"]["kind"] = "validate"
        current = copy.deepcopy(self.state.get("current_task"))
        self.apply(report)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual(current, self.state.get("current_task"))
        self.assertEqual("RUNNING", self.state["status"])

    def test_context_contains_approved_policy_actual_diff_and_exact_contract(self):
        self.enable()
        self.state["diff_ref"] = "exact.diff"
        prompt, _ = stage_context.context_packet(self.state, "review_checkpoint", self.run / "state.json")
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual("exact.diff", data["diff_ref"])
        self.assertEqual(self.state["goal_contract"], data["goal_contract"])
        self.assertIn("ONE call", prompt)
        self.assertNotIn("MILESTONE HANDOFF POLICY v1", prompt)


class WorkflowSubprocessTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def prepare(self, mode):
        self.env["AUTOCODE_FIXTURE_MODE"] = mode
        self.launch(["Build greeting", "--chat"], 2, answers="CLI\nno\n")
        run, state = self.saved()
        self.launch(["--run-dir", str(run), "--approve-goal", state["displayed_goal"], "--no-chat"], 0)
        self.launch(["--run-dir", str(run), "--pause-after-stage", "--no-chat"], 2)
        run, state = self.saved()
        self.assertEqual("builder", state["next_stage"])
        # This suite exercises preservation of a legacy opt-in workflow.
        state["settings"].pop("milestone_checkpoints", None)
        workflow.activate(state, approval_source="explicit test approval")
        s.atomic_json(run / "state.json", state)
        return run

    def test_same_run_implementation_review_completion_without_sol(self):
        run = self.prepare("no-human")
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 0)
        _, state = self.saved()
        self.assertEqual("COMPLETE", state["phase"])
        self.assertEqual(
            ["builder", "review_checkpoint"],
            [
                r["stage"]
                for r in state["stages"]
                if r["stage"] in ("builder", "tester", "review_completion", "review_checkpoint")
            ],
        )
        before = (run / "state.json").read_bytes()
        self.launch(["--run-dir", str(run), "--no-chat"], 0)
        self.assertEqual(before, (run / "state.json").read_bytes())

    def test_rework_returns_to_glm_then_independent_checkpoint(self):
        run = self.prepare("rework")
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 0)
        _, state = self.saved()
        stages = [
            r["stage"]
            for r in state["stages"]
            if r["stage"] in ("builder", "tester", "review_completion", "review_checkpoint")
        ]
        # The first source has no regression test, so its proof fails and goes straight back to the Builder
        # before the checkpoint, as it does before a Tester (#4211); the checkpoint then asks for rework.
        self.assertEqual(["builder", "builder", "review_checkpoint", "builder", "review_checkpoint"], stages)
        ledger = [
            row for row in state["findings_ledger"] if row.get("source") == "runner" and row.get("builder_rounds")
        ]
        self.assertEqual((1, "resolved"), (len(ledger[0]["builder_rounds"]), ledger[0]["status"]))

    def test_provider_quota_keeps_checkpoint_and_does_not_call_sol(self):
        run = self.prepare("no-human")
        self.env["AUTOCODE_FIXTURE_QUOTA_STAGE"] = "review_checkpoint"
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 2)
        _, state = self.saved()
        self.assertNotEqual("COMPLETE", state["phase"])
        self.assertEqual("review_checkpoint", state["next_stage"])
        self.assertNotIn("tester", [r["stage"] for r in state["stages"]])


@unittest.skipUnless(sys.platform.startswith("linux"), "supervised fake-provider workflow requires supported Linux")
class ChangedCodeSavedWorkflowTests(unittest.TestCase):
    """Legacy saved-mode integration, not a public workflow-activation API."""

    start = changed_code_fixture.ChangedCodeEvidenceCliTests.start
    attempts = changed_code_fixture.ChangedCodeEvidenceCliTests.attempts
    diagnostic = changed_code_fixture.ChangedCodeEvidenceCliTests.diagnostic
    export = changed_code_fixture.ChangedCodeEvidenceCliTests.export

    def configure_execution_fixture(self):
        # As in WorkflowSubprocessTests.prepare, construct the legacy opt-in
        # record only at this fixture's approved, inactive execution boundary.
        path = self.run.run_dir / "state.json"
        state = s.read(path)
        self.assertFalse(state.get("active_stage"))
        state["status"] = "PAUSED_REQUESTED"
        state["stop_reason"] = "Explicit legacy saved-mode fixture boundary"
        state["settings"].pop("milestone_checkpoints", None)
        # The modern approval queued orchestration for this already assigned
        # single task. A legacy saved workflow dispatches that assignment directly.
        self.assertEqual("implement", state["current_task"]["kind"])
        self.assertEqual("orchestrator", state["next_stage"])
        state["next_stage"] = "builder"
        workflow.activate(state, approval_source="explicit legacy saved-mode fixture approval")
        s.atomic_json(path, state)
        self.run.resume_paused()

    def test_checkpoint_rework_precedes_completion_and_nested_reason_binds_current_proof(self):
        view = self.start(checkpoint=True)
        self.assertEqual("TASK_COMPLETE", view["status"], self.diagnostic())
        self.assertEqual(self.approved_token, view["approved_contract"]["token"])
        attempts = self.attempts()
        execution = [
            row for row in attempts if row["stage"] in ("builder", "tester", "review_checkpoint", "review_completion")
        ]
        self.assertEqual(
            ["builder", "review_checkpoint", "builder", "review_checkpoint"], [row["stage"] for row in execution]
        )
        first, final = [row for row in execution if row["stage"] == "review_checkpoint"]
        self.assertEqual(
            "COMPLETE", first["report"]["decision"]["status"], "The first completion claim cannot overwrite rework"
        )
        first_proof = first["handoff"]["regression_proof"]["changed_code_evidence"]
        final_proof = final["handoff"]["regression_proof"]["changed_code_evidence"]
        self.assertTrue(
            any(
                row["path"] == "calc.py" and row["line"] == 5 and row["status"] == "reason_required"
                for row in first_proof["obligations"]
            )
        )
        first_decision = first["report"]["validation"]["changed_code_exceptions"][0]
        final_decision = final["report"]["validation"]["changed_code_exceptions"][0]
        self.assertNotEqual(first_decision["gap_id"], final_decision["gap_id"])
        self.assertNotEqual(first_proof["source_revision"], final_proof["source_revision"])
        changed = view["verification"]["changed_code_evidence"]
        self.assertEqual("PASS", changed["status"], changed)
        accepted = next(row for row in changed["obligations"] if row["line"] == 4)
        self.assertEqual(("excepted", final_decision["gap_id"]), (accepted["status"], accepted["gap_id"]))
        self.assertEqual(final_decision["reason"], accepted["exception"]["reason"])
        self.assertEqual(final_proof["source_revision"], changed["source_revision"])
        self.assertEqual("PASS", view["evidence"]["check_replay"]["verdict"])
        self.assertFalse(any(row["repair"] for row in attempts), self.diagnostic())
