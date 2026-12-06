"""Evidence gates and recovery with isolated Git workspaces; no model calls."""

import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode as runner
import autocode_completion as completion_gate
import autocode_findings as findings
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_milestone_replan as replan
import autocode_milestones as m
import autocode_role_schema as role_schema
import autocode_stage_context as stage_context
import autocode_support as s
from goal_fixtures import body, envelope

from . import test_goals


class MilestoneCheckpointTests(unittest.TestCase):
    setUp = test_goals.GoalTests.setUp
    invoke = test_goals.GoalTests.invoke

    def start(self, human=False, dependent=False):
        draft = body(human=human)
        draft["acceptance_criteria"] += [
            {
                "id": "C2",
                "criterion": "Reject invalid input",
                "verification_method": "Execute empty input",
                "human_review": False,
            },
            {
                "id": "C3",
                "criterion": "Preserve Unicode",
                "verification_method": "Execute Unicode input",
                "human_review": human,
            },
        ]
        draft["milestones"][0]["acceptance_criteria"] = ["C1", "C2"]
        draft["milestones"].append(
            {
                "id": "M2",
                "objective": "Unicode flow",
                "acceptance_criteria": ["C3"],
                "depends_on": ["M1"] if dependent else [],
            }
        )
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.state["settings"]["milestone_checkpoints"] = copy.deepcopy(m.DEFAULTS)
        self.assign()

    def decision(self, milestone="M1", status="CONTINUE"):
        return {
            **envelope(self.state),
            "status": status,
            "acceptance_criteria": [
                {**c, "status": "unverified", "evidence": ""} for c in self.state["acceptance_criteria"]
            ],
            "next_objective": "Deliver " + milestone,
            "affected_paths": ["greet.py"],
            "plan": ["Complete the milestone"],
            "next_task": {
                "kind": "implement",
                "milestone_id": milestone,
                "requirements": ["Real learner flow"],
                "acceptance_criteria": ["C1", "C2"] if milestone == "M1" else ["C3"],
                "validation_plan": ["Execute valid and invalid input"],
            },
            "evidence": ["Independent failure receipt"],
            "blocker": "",
            "agreed_limitations": [],
        }

    def assign(self, milestone="M1", status="CONTINUE", **changes):
        decision = self.decision(milestone, status)
        decision.update(changes)
        output = self.run / f"astra-{len(self.state['stages'])}.json"
        output.write_text(json.dumps(decision))
        record = {"output": str(output), "source_revision": s.snapshot(self.root)["revision"]}
        runner.apply_result(self.state, "review_completion", decision, record, self.root, self.run)
        if status == "REWORK":
            self.assertEqual("resolve", self.state["next_stage"])
            runner.apply_result(
                self.state,
                "resolve",
                {**decision, "diagnosis": "Independent checks failed"},
                record,
                self.root,
                self.run,
            )

    def validate(
        self,
        statuses=None,
        verdict=None,
        flow_status=None,
        reported=(),
        dispositions=(),
        unverified=None,
        **record_extra,
    ):
        statuses = statuses or {"C1": "PASS", "C2": "PASS", "C3": "NOT_VERIFIED"}
        criterion_ids = m.scope(self.state)["acceptance_criteria"]
        passed = all(statuses.get(cid) == "PASS" for cid in criterion_ids)
        statuses = dict(statuses)
        human = [c["id"] for c in self.state["goal_contract"]["body"]["acceptance_criteria"] if c["human_review"]]
        n = sum(r.get("role") == "tester" for r in self.state["stages"])
        events = self.run / f"sol-{n}.jsonl"
        # A real command with the fixture's outcome: the runner re-runs PASS checks (autocode_check_replay).
        check = "true" if passed else "false"
        events.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "check",
                        "type": "command_execution",
                        "command": check,
                        "exit_code": 0 if passed else 1,
                        "aggregated_output": str(statuses),
                    },
                }
            )
        )
        value = {
            **envelope(self.state),
            "verdict": verdict or ("PASS" if passed else "FAIL"),
            "checks_run": [check],
            "checks": [{"command": check, "exit_code": 0 if passed else 1, "evidence_ref": "event:check"}],
            "findings": list(reported),
            "finding_dispositions": list(dispositions),
            "unverified_criteria": [cid for cid, status in statuses.items() if status == "NOT_VERIFIED"],
            "criterion_results": [
                {"id": cid, "status": status, "evidence_refs": ["event:check"]} for cid, status in statuses.items()
            ],
            "end_to_end_result": {
                "status": flow_status or ("PASS" if passed else "FAIL"),
                "summary": "Executed current outcome; later work may remain",
                "evidence_refs": ["event:check"],
            },
        }
        # An integrated batch's validation reports every member (autopilot.apply_review_result).
        if human and passed:
            # Automated PASS rows remain technical evidence; the structured
            # flow, not an uncertain technical finding, carries owner review.
            value["unverified_criteria"] = []
            value["end_to_end_result"].update(
                status="NOT_VERIFIED",
                technical_result={
                    "status": "PASS",
                    "summary": "Automated checks passed",
                    "evidence_refs": ["event:check"],
                },
                pending_human_criteria=human,
            )
        if unverified is not None:
            value["unverified_criteria"] = list(unverified)
        for member in m.scope(self.state).get("members", []):
            value.setdefault("milestone_results", []).append(
                {
                    "milestone_id": member["id"],
                    "evidence_refs": ["event:check"],
                    "summary": "Validated",
                    "status": "PASS"
                    if all(statuses.get(cid) == "PASS" for cid in member["acceptance_criteria"])
                    else "FAIL",
                }
            )
        record = {
            "role": "tester",
            "stage": "tester",
            "events": str(events),
            "output": str(events),
            "source_revision": s.snapshot(self.root)["revision"],
            **record_extra,
        }
        runner.apply_result(self.state, "tester", value, record, self.root, self.run)

    def test_a_failed_validation_is_rechecked_before_another_completion_review(self):
        self.start()
        self.validate(statuses={"C1": "PASS", "C2": "PASS", "C3": "NOT_VERIFIED"}, verdict="FAIL")
        self.state["validation"]["findings"] = [
            {"finding": "regression_proof is FAIL", "severity": "medium", "blocking": True, "evidence": "old proof"}
        ]
        self.assign("M2")
        self.assertEqual("tester", self.state["next_stage"])
        self.assertIn("independent passing evidence", self.state.get("milestone_blocker", ""))

    def test_dependent_milestone_waits_for_accepted_prerequisites(self):
        draft = body()
        draft["acceptance_criteria"] += [
            {
                "id": "C3",
                "criterion": "Preserve Unicode",
                "verification_method": "Execute Unicode input",
                "human_review": False,
            },
            {"id": "C4", "criterion": "Document usage", "verification_method": "Run --help", "human_review": False},
        ]
        draft["milestones"] = [
            {"id": "M1", "objective": "Greeting flow", "acceptance_criteria": ["C1"], "depends_on": []},
            {"id": "M2", "objective": "Unicode flow", "acceptance_criteria": ["C3"], "depends_on": ["M3"]},
            {"id": "M3", "objective": "Usage help", "acceptance_criteria": ["C4"], "depends_on": []},
        ]
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.state["settings"]["milestone_checkpoints"] = copy.deepcopy(m.DEFAULTS)

        def assign(milestone, criteria):
            decision = self.decision(milestone)
            decision["next_task"]["acceptance_criteria"] = criteria
            runner.apply_result(
                self.state, "review_completion", decision, {"output": "astra.json"}, self.root, self.run
            )

        assign("M1", ["C1"])
        self.validate({"C1": "PASS", "C3": "NOT_VERIFIED", "C4": "NOT_VERIFIED"})
        with self.assertRaisesRegex(ValueError, "M2 cannot start until its prerequisites are accepted: M3"):
            assign("M2", ["C3"])
        self.assertEqual("M1", self.state["current_task"]["milestone_id"])
        assign("M3", ["C4"])
        self.assertEqual("M3", self.state["current_task"]["milestone_id"])
        self.validate({"C1": "PASS", "C3": "NOT_VERIFIED", "C4": "PASS"})
        assign("M2", ["C3"])
        self.assertEqual("M2", self.state["current_task"]["milestone_id"])
        self.assertEqual(["M1", "M3"], m.summary(self.state)["accepted_milestones"])

    def test_cannot_advance_without_sol_even_when_astra_claims_success(self):
        self.start()
        task = copy.deepcopy(self.state["current_task"])
        self.assign("M2")
        self.assertEqual(task, self.state["current_task"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual("RUNNING", self.state["status"])

    def test_failed_criterion_blocks_advancement_despite_source_edits(self):
        self.start()
        (self.root / "greet.py").write_text("# many changed files are not passing evidence")
        self.validate({"C1": "PASS", "C2": "FAIL"})
        self.assign("M2")
        self.assertEqual("M1", self.state["current_task"]["milestone_id"])
        self.assertEqual("review_completion", self.state["next_stage"])

    def test_pass_advances_with_later_criteria_unverified_and_retains_receipt(self):
        self.start()
        self.validate(flow_status="NOT_VERIFIED")
        old_key = m.key(self.state)
        self.assign("M2")
        self.assertEqual("M2", self.state["current_task"]["milestone_id"])
        self.assertEqual("builder", self.state["next_stage"])
        self.assertTrue(self.state["milestone_progress"][old_key]["accepted"])
        self.assertEqual("tester", self.state["milestone_progress"][old_key]["accepted_validation"]["reviewer_role"])

    def test_an_unverified_entry_names_its_milestone_criterion_by_id_and_a_note_names_none(self):
        # The milestone, completion and human-review gates read one normalized unverified ID set (#4557).
        self.start()
        with self.assertRaisesRegex(ValueError, "C1"):
            self.validate(flow_status="NOT_VERIFIED", unverified=["C1: no device on this host"])
        for entry in ("C1: no device on this host", "Could not verify C1."):
            with self.subTest(blocking=entry):
                self.validate(
                    statuses={"C1": "NOT_VERIFIED", "C2": "PASS", "C3": "NOT_VERIFIED"},
                    verdict="BLOCKED",
                    flow_status="NOT_VERIFIED",
                    unverified=[entry],
                )
                self.assertFalse(m.evidence_ready(self.state, s.snapshot(self.root)))
        for entry in (
            "Browser checks could not run on this host",
            "C10: later milestone",
            "C1-extra: later milestone",
            "C1.1: unavailable",
        ):
            with self.subTest(nonblocking=entry):
                self.validate(flow_status="NOT_VERIFIED", unverified=[entry])
                self.assertTrue(m.evidence_ready(self.state, s.snapshot(self.root)))

    def test_one_report_across_milestones_completion_and_human_review_gates(self):
        import autocode_completion as completion_gate
        import autocode_goals as g
        import autocode_human_review_flow as review_flow
        from goal_fixtures import body

        draft = body(human=True)
        draft["acceptance_criteria"] = [
            {**draft["acceptance_criteria"][0], "id": "C1", "human_review": True},
            {**draft["acceptance_criteria"][0], "id": "C1.1", "human_review": False},
            {**draft["acceptance_criteria"][0], "id": "C1-extra", "human_review": False},
        ]
        draft["milestones"] = [
            {"id": "M1", "objective": "First", "acceptance_criteria": ["C1"], "depends_on": []},
            {"id": "M2", "objective": "Rest", "acceptance_criteria": ["C1.1", "C1-extra"], "depends_on": ["M1"]},
        ]
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.state["settings"]["milestone_checkpoints"] = copy.deepcopy(m.DEFAULTS)
        decision = self.decision("M1")
        decision["next_task"]["acceptance_criteria"] = ["C1"]
        out = self.run / "astra-0.json"
        out.write_text(json.dumps(decision))
        runner.apply_result(
            self.state,
            "review_completion",
            decision,
            {"output": str(out), "source_revision": s.snapshot(self.root)["revision"]},
            self.root,
            self.run,
        )
        contract_criteria = self.state["goal_contract"]["body"]["acceptance_criteria"]

        # 1. Conflicting arrival report (non-human C1.1 PASS while listed in unverified_criteria) is rejected.
        with self.assertRaisesRegex(ValueError, "C1.1"):
            self.validate(
                statuses={"C1": "PASS", "C1.1": "PASS", "C1-extra": "PASS"},
                unverified=["Still waiting for C1", "C1.1: missing"],
            )

        # 2. Rewording a tool note leaves milestones, completion, and human_review_flow unchanged.
        decisions = []
        for note in ("Integration linker warning on this host.", "Optional cgo binary unavailable here."):
            self.state["human_reviews"] = {}
            self.validate(
                statuses={"C1": "PASS", "C1.1": "PASS", "C1-extra": "PASS"},
                unverified=["Still waiting for C1", note],
            )
            current = s.snapshot(self.root)
            human_ok = review_flow.human_only_pending_validation(contract_criteria, self.state["validation"], "C1")
            lifecycle.wait_for_user(
                self.state,
                {
                    "kind": "human_review",
                    "criteria": ["C1"],
                    "decision_needed": "Review C1",
                    "impact": "Needs review",
                    "options": ["Approve", "Reject"],
                    "proposed_delta": "",
                },
            )
            lifecycle.human.evaluate(self.state)
            lifecycle.present(self.state)
            g.approve_review(self.state, "C1", g.review_token(self.state), current)
            milestone_ok = m.evidence_ready(self.state, current)
            complete_dec = {
                **self.decision("M1", status="COMPLETE"),
                "acceptance_criteria": [
                    {**c, "status": "verified", "evidence": self.state["validation"]["output"]}
                    for c in self.state["acceptance_criteria"]
                ],
                "next_task": {
                    "kind": "none",
                    "milestone_id": "M1",
                    "requirements": [],
                    "acceptance_criteria": [],
                    "validation_plan": [],
                },
            }
            completion_ok = completion_gate.completion_ready(self.state, complete_dec, current)
            decisions.append((human_ok, milestone_ok, completion_ok))
        self.assertEqual([(True, True, True), (True, True, True)], decisions)

        # 3. Marking C1.1 unverified identifies ONLY C1.1, lets M1 (C1 only) pass after human review, and blocks completion naming C1.1.
        self.state["human_reviews"] = {}
        self.validate(
            statuses={"C1": "PASS", "C1.1": "NOT_VERIFIED", "C1-extra": "PASS"},
            unverified=["C1.1: missing"],
        )
        current = s.snapshot(self.root)
        self.assertEqual(["C1.1"], completion_gate.unverified.ids(self.state["validation"], ["C1", "C1.1", "C1-extra"]))
        self.assertFalse(review_flow.human_only_pending_validation(contract_criteria, self.state["validation"], "C1"))
        self.state["human_reviews"] = {
            "C1": {
                "criterion": "C1",
                "contract_hash": self.state["goal_contract"]["hash"],
                "source_revision": current["revision"],
                "validation_output": self.state["validation"]["output"],
            }
        }
        self.assertTrue(m.evidence_ready(self.state, current))
        self.assertFalse(completion_gate.completion_ready(self.state, complete_dec, current))
        refusal = completion_gate.rejection(self.state)
        self.assertIn("C1.1", refusal)
        self.assertNotIn("C1-extra", refusal)
        self.assertNotIn("for C1,", refusal)

    def test_later_milestone_finding_does_not_deadlock_passing_prerequisite(self):
        self.start(dependent=True)
        m1_task = self.state["current_task"]
        self.state["current_task"] = {"id": "future-review", "milestone_id": "M2"}
        findings.record_decision(
            self.state,
            {
                "findings": [
                    {
                        "severity": "high",
                        "finding": "Unicode flow drops composed characters",
                        "evidence": "review:unicode",
                        "blocking": True,
                    }
                ]
            },
            {"output": "future-review.json"},
        )
        self.state["current_task"] = m1_task
        finding = findings.blocking_entries(self.state)[0]
        self.assertEqual({"milestone_id": "M2", "criteria": ["C3"]}, finding["scope"])

        self.validate(flow_status="NOT_VERIFIED")
        self.assertTrue(m.evidence_ready(self.state, s.snapshot(self.root)))
        m1_key = m.key(self.state)
        self.assign("M2")
        self.assertTrue(self.state["milestone_progress"][m1_key]["accepted"])
        self.assertEqual("M2", self.state["current_task"]["milestone_id"])
        self.assertEqual([finding["id"]], [row["id"] for row in findings.blocking_entries(self.state)])

        self.validate({"C1": "PASS", "C2": "PASS", "C3": "PASS"})
        self.assertFalse(m.evidence_ready(self.state, s.snapshot(self.root)))
        complete = self.decision(status="COMPLETE")
        complete["acceptance_criteria"] = [
            {**c, "status": "verified", "evidence": "event:check"} for c in self.state["acceptance_criteria"]
        ]
        self.assertFalse(completion_gate.completion_ready(self.state, complete, s.snapshot(self.root)))
        no_findings = copy.deepcopy(self.state)
        no_findings["findings_ledger"] = []
        self.assertTrue(completion_gate.completion_ready(no_findings, complete, s.snapshot(self.root)))

    def test_current_milestone_finding_blocks_with_specific_diagnostics(self):
        self.start()
        findings.record_decision(
            self.state,
            {
                "findings": [
                    {
                        "severity": "high",
                        "finding": "Greeting fails on empty input",
                        "evidence": "review:empty-input",
                        "blocking": True,
                    }
                ]
            },
            {"output": "m1-review.json"},
        )
        finding_id = findings.blocking_entries(self.state)[0]["id"]
        self.validate(flow_status="NOT_VERIFIED")
        self.assign("M2")
        self.assertEqual("M1", self.state["current_task"]["milestone_id"])
        self.assertIn(finding_id, self.state["milestone_blocker"])
        self.assertIn("M1: C1, C2", self.state["milestone_blocker"])

    def test_old_gate_permission_request_is_superseded_only_after_fresh_pass(self):
        self.start(dependent=True)
        self.validate(flow_status="NOT_VERIFIED")
        current = s.snapshot(self.root)
        self.state["milestone_blocker"] = "Current milestone needs independent passing evidence before advancement"
        request = {
            "kind": "permission",
            "decision_needed": "Authorize an operator/runner-owned registration of M1 as accepted",
            "impact": "M2 cannot start while M1 is unaccepted",
            "options": ["Mark M1 accepted"],
            "proposed_delta": "No change to the approved goal; runner-owned milestone-acceptance state: record M1 as accepted",
        }
        lifecycle.wait_for_user(
            self.state,
            request,
            origin={
                "stage": "review_completion",
                "task_id": self.state["current_task"]["id"],
                "source_revision": current["revision"],
            },
            next_stage="review_completion",
        )
        runner.normalize_human_boundary(self.state, self.run)
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual([], self.state["pending_questions"])
        self.assertFalse(m.progress(self.state)["accepted"])
        retired = [
            row
            for row in self.state["resolver"]["human_escalations"].values()
            if row["status"] == "superseded" and row["identity"]["proposal"]["request"] == request
        ]
        self.assertEqual(1, len(retired))
        self.assertEqual("runner", self.state["user_events"][-1]["actor"])
        self.assign("M2")
        self.assertTrue(self.state["milestone_progress"][f"{self.state['goal_contract']['hash']}:M1"]["accepted"])

    def test_unrelated_permission_request_stays_for_the_human(self):
        self.start()
        self.validate(flow_status="NOT_VERIFIED")
        request = {
            "kind": "permission",
            "decision_needed": "Allow deployment to staging?",
            "impact": "Deployment needs account access",
            "options": ["Allow", "Do not allow"],
            "proposed_delta": "Deploy to staging",
        }
        lifecycle.wait_for_user(
            self.state, request, origin={"stage": "review_completion"}, next_stage="review_completion"
        )
        runner.normalize_human_boundary(self.state, self.run)
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertEqual(request, self.state["user_request"])

    def test_unverified_whole_flow_cannot_complete_even_when_all_criteria_pass(self):
        self.start()
        self.validate({"C1": "PASS", "C2": "PASS", "C3": "PASS"}, flow_status="NOT_VERIFIED")
        decision = self.decision(status="COMPLETE")
        decision["acceptance_criteria"] = [
            {**c, "status": "verified", "evidence": "event:check"} for c in self.state["acceptance_criteria"]
        ]
        current = s.snapshot(self.root)
        self.assertTrue(m.evidence_ready(self.state, current))
        self.assertFalse(completion_gate.completion_ready(self.state, decision, current))
        self.state["validation"]["end_to_end_result"]["status"] = "PASS"
        self.assertTrue(completion_gate.completion_ready(self.state, decision, current))

    def test_final_validation_may_recheck_accepted_milestones(self):
        # Live ladder-20 (Claude models, 2026-09-30), twice: the last milestone's validation left out, or
        # did not pass, the accepted milestone's criteria, so completion was refused, and the Completion
        # Owner's request to validate every criterion was rejected as outside the milestone. Deadlock.
        self.start()
        self.validate(flow_status="NOT_VERIFIED")
        self.assign("M2")
        self.validate({"C3": "PASS"})
        complete = self.decision("M2", status="COMPLETE")
        complete["acceptance_criteria"] = [
            {**c, "status": "verified", "evidence": "event:check"} for c in self.state["acceptance_criteria"]
        ]
        with self.assertRaises(s.Paused) as refused:
            runner.apply_result(
                self.state, "review_completion", complete, {"output": "astra.json"}, self.root, self.run
            )
        self.assertIn("no passing result for C1, C2", str(refused.exception))
        self.assertIn("kind=validate", str(refused.exception))
        # A validation may include accepted milestones' criteria; an implementation may not.
        with self.assertRaisesRegex(ValueError, "Task must belong to an approved milestone"):
            self.assign("M2", next_task={**self.decision("M2")["next_task"], "acceptance_criteria": ["C1", "C3"]})
        final = self.decision("M2")
        self.assign(
            "M2", next_task={**final["next_task"], "kind": "validate", "acceptance_criteria": ["C1", "C2", "C3"]}
        )
        self.assertEqual(
            ("M2", ["C1", "C2", "C3"], "tester"),
            (
                self.state["current_task"]["milestone_id"],
                self.state["current_task"]["acceptance_criteria"],
                self.state["next_stage"],
            ),
        )
        self.validate({"C1": "PASS", "C2": "PASS", "C3": "PASS"})
        complete = {**self.decision("M2", status="COMPLETE"), "acceptance_criteria": complete["acceptance_criteria"]}
        runner.apply_result(self.state, "review_completion", complete, {"output": "astra.json"}, self.root, self.run)
        self.assertEqual("TASK_COMPLETE", self.state["status"])

    def test_combined_validation_scope_overrides_serial_model_notes_without_dropping_checks(self):
        self.start()
        task = self.state["current_task"]
        task.update(
            kind="validate",
            milestone_ids=["M1", "M2"],
            acceptance_criteria=["C1", "C2", "C3"],
            objective="Validate M1 first; validate M2 in a separate later task",
            requirements=["Validate only M1 now", "Keep the empty-input assertion"],
            validation_plan=["Execute empty input; Unicode review follows separately"],
        )
        before = copy.deepcopy(self.state)
        for stage in ("tester", "review_checkpoint", "review_completion"):
            with self.subTest(stage=stage):
                prompt, _ = stage_context.context_packet(self.state, stage, self.run / "state.json")
                instruction, raw = prompt.split("CURRENT HANDOFF DATA\n", 1)
                packet = json.loads(raw)
                self.assertEqual(["M1", "M2"], [row["id"] for row in packet["current_milestone"]["members"]])
                self.assertEqual(["C1", "C2", "C3"], packet["current_milestone"]["acceptance_criteria"])
                self.assertEqual(task, packet["current_task"])
                self.assertIn("scope overrides model-authored objective, requirements, validation_plan", instruction)
                self.assertIn("perform the missing checks for every current member now", instruction)
                self.assertIn("Retain every concrete check, constraint and required behavior", instruction)
                self.assertIn("cannot receive an overall PASS while any member is not PASS", instruction)
        self.assertEqual(before, self.state)

    def test_review_handoff_evaluates_current_gate_without_erasing_history(self):
        self.start()
        self.validate(flow_status="NOT_VERIFIED")
        self.state["milestone_blocker"] = "Previous evidence gate rejection"
        before = copy.deepcopy(self.state)
        prompt, _ = stage_context.context_packet(self.state, "review_completion", self.run / "state.json")
        packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertTrue(packet["milestone_checkpoint"]["current_evidence_ready"])
        self.assertEqual("Previous evidence gate rejection", packet["milestone_checkpoint"]["blocker"])
        self.assertEqual(before, self.state)
        self.state["validation"]["end_to_end_result"]["status"] = "FAIL"
        prompt, _ = stage_context.context_packet(self.state, "review_completion", self.run / "state.json")
        packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertFalse(packet["milestone_checkpoint"]["current_evidence_ready"])

    def test_explicit_checkpoint_answer_preserves_approval_and_requires_current_evidence(self):
        self.start()
        self.validate(flow_status="NOT_VERIFIED")
        choice = (
            "Reconcile M1 as accepted based on the existing current-revision Validator evidence, then resume at M2."
        )
        question = {
            "id": "decision-checkpoint",
            "question": "Reconcile the checkpoint?",
            "why": "The earlier gate rejected advancement",
            "options": [choice],
            "proposed_default": "",
        }
        self.state.update(
            status="WAITING_FOR_USER",
            phase="WAITING_FOR_USER",
            next_stage="review_completion",
            pending_questions=[question],
            user_request={
                "kind": "blocker",
                "proposed_delta": "",
                "discovered": "The milestone checkpoint remains unaccepted despite passing Validator evidence.",
                "options": [choice],
            },
        )
        before = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "explicit saved choice"):
            lifecycle.resolve_passing_checkpoint(self.state, question["id"], "Resume anyway")
        self.assertEqual(before, self.state)
        self.state["validation"]["end_to_end_result"]["status"] = "FAIL"
        with self.assertRaisesRegex(ValueError, "independent evidence"):
            lifecycle.resolve_passing_checkpoint(self.state, question["id"], choice)
        self.state["validation"]["end_to_end_result"]["status"] = "NOT_VERIFIED"
        lifecycle.resolve_passing_checkpoint(self.state, question["id"], choice)
        self.assertTrue(goals.approved(self.state))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertEqual("checkpoint_answer", self.state["answers"][question["id"]]["kind"])
        self.assertFalse(self.state["milestone_progress"][m.key(self.state)]["accepted"])

    def test_full_scope_and_known_flow_failure_still_require_passing_flow(self):
        self.start()
        self.validate(flow_status="FAIL")
        self.assign("M2")
        self.assertEqual("M1", self.state["current_task"]["milestone_id"])
        self.validate({"C1": "PASS", "C2": "PASS", "C3": "PASS"}, flow_status="NOT_VERIFIED")
        self.state["current_task"]["milestone_ids"] = ["M1", "M2"]
        self.state["validation"]["milestone_results"] = [
            {"milestone_id": mid, "status": "PASS", "summary": "Validated", "evidence_refs": ["event:check"]}
            for mid in ("M1", "M2")
        ]
        self.assertFalse(m.evidence_ready(self.state, s.snapshot(self.root)))
        self.state["validation"]["end_to_end_result"]["status"] = "PASS"
        self.assertTrue(m.evidence_ready(self.state, s.snapshot(self.root)))

    def test_entire_milestone_must_pass_even_if_last_task_only_covers_one_criterion(self):
        self.start()
        self.state["current_task"]["acceptance_criteria"] = ["C1"]
        self.validate({"C1": "PASS", "C2": "NOT_VERIFIED"}, verdict="FAIL")
        self.assign("M2")
        self.assertEqual("M1", self.state["current_task"]["milestone_id"])

    def test_tampered_evidence_stale_source_wrong_task_and_self_check_cannot_advance(self):
        for mode in ("evidence", "source", "task", "writer", "blocking"):
            with self.subTest(mode=mode):
                self.start()
                self.validate()
                val = self.state["validation"]
                if mode == "evidence":
                    Path(next(iter(val["evidence_hashes"]))).write_text("altered")
                if mode == "source":
                    (self.root / "change.py").write_text("changed")
                if mode == "task":
                    val["task_id"] = "different"
                if mode == "writer":
                    val["reviewer_role"] = "builder"
                if mode == "blocking":
                    val["findings"] = [{"severity": "medium", "blocking": True}]
                self.assign("M2")
                self.assertEqual("M1", self.state["current_task"]["milestone_id"])

    def test_repeated_failed_checks_allow_one_changed_replan_then_stop(self):
        self.start()
        for i in range(3):
            (self.root / "greet.py").write_text(f"# attempt {i}")
            self.validate({"C1": "FAIL", "C2": "FAIL"})
        self.assign(status="REWORK")  # Same approach does not reset the counter.
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertEqual(0, m.progress(self.state)["replans"])
        self.assign(status="REWORK", next_objective="Isolate empty input first with a smaller regression fixture")
        self.assertEqual("builder", self.state["next_stage"])
        self.assertEqual(1, m.progress(self.state)["replans"])
        for _ in range(3):
            self.validate({"C1": "FAIL", "C2": "FAIL"})
        self.assign(status="REWORK", next_objective="Another attempt")
        self.assertEqual("PAUSED_MILESTONE_STALLED", self.state["status"])

    def test_unbounded_replans_still_require_a_changed_approach(self):
        self.start()
        self.state["settings"]["milestone_checkpoints"]["max_replans"] = None
        for cycle in range(3):
            for _ in range(3):
                self.validate({"C1": "FAIL", "C2": "FAIL"})
            self.assign(status="REWORK", next_objective=f"Changed approach {cycle + 1}")
            self.assertEqual(cycle + 1, m.progress(self.state)["replans"])
            self.assertEqual("RUNNING", self.state["status"])

    def test_new_passing_criterion_counts_as_progress_but_oscillation_does_not(self):
        self.start()
        self.validate({"C1": "PASS", "C2": "FAIL"})
        self.validate({"C1": "FAIL", "C2": "PASS"})
        self.assertEqual(0, m.progress(self.state)["reviews_without_progress"])
        self.validate({"C1": "PASS", "C2": "FAIL"})
        self.assertEqual(1, m.progress(self.state)["reviews_without_progress"])
        m.observe_validation(self.state, s.snapshot(self.root))
        self.assertEqual(1, m.progress(self.state)["reviews_without_progress"])

    def test_budget_charges_rejected_attempts_once_and_allows_validation(self):
        self.start()
        record = {"role": "builder", "task_id": self.state["current_task"]["id"], "duration_seconds": 5401}
        runner.account_stage(self.state, record)
        runner.account_stage(self.state, record)
        self.assertEqual(5401, m.progress(self.state)["seconds"])
        with self.assertRaises(s.Paused):
            m.dispatch_guard(self.state, "builder")
        m.dispatch_guard(self.state, "tester")
        m.dispatch_guard(self.state, "review_completion")
        self.validate()
        self.assign("M2")
        self.assertEqual(0, m.progress(self.state)["seconds"])

    def test_milestone_and_run_time_follow_the_route_that_ran_each_attempt(self):
        self.start()
        previous = m.summary(self.state)["seconds_by_role"]
        task = self.state["current_task"]["id"]
        attempts = [
            {"role": "task_planner", "route_role": "plan_reviewer", "duration_seconds": 94.7},
            {"role": "task_planner", "execution_identity": {"role": "completion"}, "duration_seconds": 166.4},
            {"role": "task_planner", "duration_seconds": 5},
        ]
        for attempt in attempts:
            attempt["task_id"] = task
            runner.account_stage(self.state, attempt)
            self.state["stages"].append(attempt)
        self.state["active_stage"] = {"role": "task_planner", "route_role": "requirements"}
        view = m.summary(self.state)
        expected = {"plan_reviewer": 94.7, "completion": 166.4, "task_planner": 5}
        self.assertEqual({**previous, **expected}, view["seconds_by_role"])
        self.assertEqual(expected, view["current"]["seconds_by_role"])
        self.assertEqual("requirements", view["active_stage_role"])
        self.assertAlmostEqual(266.1, view["current"]["before_build_seconds"])
        self.assertEqual(0, view["current"]["seconds"])

    def test_the_budget_counts_from_the_milestones_first_builder_launch(self):
        # The #3233 rerun spent 11,824 s planning, reviewing and writing the wave's tests before any Builder
        # ran, and stopped at its first writer launch for a budget meant for building.
        self.start()
        task = self.state["current_task"]["id"]
        for role in ("tester", "task_planner", "planner"):
            runner.account_stage(self.state, {"role": role, "task_id": task, "duration_seconds": 4000})
        row = m.progress(self.state)
        self.assertEqual(0, row["seconds"])
        self.assertEqual(12000, row["before_build_seconds"])
        self.assertEqual(4000, row["seconds_by_role"]["tester"])
        m.dispatch_guard(self.state, "builder")
        self.assertTrue(row["build_started"])
        # From the first launch on, every stage counts, the Tester's too, and the budget stops the next writer.
        runner.account_stage(self.state, {"role": "builder", "task_id": task, "duration_seconds": 3000})
        runner.account_stage(self.state, {"role": "tester", "task_id": task, "duration_seconds": 2401})
        self.assertEqual(5401, row["seconds"])
        self.assertEqual(12000, row["before_build_seconds"])
        with self.assertRaises(s.Paused):
            m.dispatch_guard(self.state, "builder")

    def test_a_row_counted_whole_before_this_change_keeps_its_count(self):
        self.start()
        row = m.progress(self.state)
        row.update(seconds=6000, seconds_by_role={"tester": 6000})  # saved by a runner that counted everything
        runner.account_stage(
            self.state, {"role": "tester", "task_id": self.state["current_task"]["id"], "duration_seconds": 10}
        )
        self.assertEqual(6010, row["seconds"])
        self.assertNotIn("before_build_seconds", row)
        with self.assertRaises(s.Paused):
            m.dispatch_guard(self.state, "builder")

    def test_human_review_blocks_only_current_milestone_and_resumes_after_approval(self):
        self.start(human=True)
        self.validate()
        self.assign("M2")
        lifecycle.human.evaluate(self.state)  # the runner's writer boundary publishes the review request
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertEqual(["C1"], self.state["user_request"]["criteria"])
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        goals.approve_review(self.state, "C1", goals.review_token(self.state), s.snapshot(self.root))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertIn("C3", goals.missing_human_reviews(self.state))
        self.assign("M2")
        self.assertEqual("M2", self.state["current_task"]["milestone_id"])

    def test_review_only_permission_becomes_evidence_bound_review(self):
        self.start(human=True)
        self.validate()
        finding_record = {"stage": "review_completion", "output": str(self.run / "earlier-review.json")}
        findings.record_decision(
            self.state,
            {
                "status": "REWORK",
                "findings": [{"severity": "high", "finding": "M1 check was missing", "evidence": "earlier review"}],
                "finding_dispositions": [],
            },
            finding_record,
        )
        finding_id = findings.open_entries(self.state, "task_planner")[0]["id"]
        request = {
            "kind": "permission",
            "decision_needed": "Perform the C1 human review via the runner",
            "impact": "The approved milestone requires human review",
            "options": ["Review it"],
            "proposed_delta": "No change to the approved goal, scope or product behavior.",
        }
        decision = {
            **self.decision(status="BLOCKED"),
            "findings": [],
            "user_request": request,
            "finding_dispositions": [
                {"id": finding_id, "disposition": "resolved", "evidence": "Independent checks now pass"}
            ],
        }
        output = self.run / "review-only.json"
        output.write_text(json.dumps(decision))
        findings.record_decision(self.state, decision, {"stage": "review_completion", "output": str(output)})
        self.assertEqual([], findings.open_entries(self.state, "task_planner"))
        lifecycle.wait_for_user(self.state, request, origin={"stage": "review_completion", "output": str(output)})
        lifecycle.human.evaluate(self.state)
        self.assertEqual("human_review", lifecycle.human.current(self.state)["scope"])
        self.assertEqual(["C1"], self.state["user_request"]["criteria"])
        self.assertEqual({}, self.state["human_reviews"])

    def test_stale_validation_retries_before_requesting_human_review(self):
        self.start(human=True)
        self.validate()
        request = {
            "kind": "permission",
            "decision_needed": "Perform the C1 human review via the runner",
            "impact": "The approved milestone requires human review",
            "options": ["Review it"],
            "proposed_delta": "No change to the approved goal, scope or product behavior.",
        }
        decision = {**self.decision(status="BLOCKED"), "findings": [], "user_request": request}
        output = self.run / "stale-review.json"
        output.write_text(json.dumps(decision))
        stale = self.run / "state.json"
        stale.write_text("{}")
        self.state["validation"]["evidence_hashes"][str(stale)] = s.file_hash(stale)
        stale.write_text('{"updated":true}')
        lifecycle.wait_for_user(self.state, request, origin={"stage": "review_completion", "output": str(output)})
        self.assertEqual(("RUNNING", "tester"), (self.state["status"], self.state["next_stage"]))
        self.assertFalse(self.state.get("pending_questions"))

    def test_published_review_permission_recovers_without_user_answer(self):
        self.start(human=True)
        self.validate()
        request = {
            "kind": "permission",
            "decision_needed": "Perform the C1 human review via the runner",
            "impact": "The approved milestone requires human review",
            "options": ["Review it"],
            "proposed_delta": "No change to the approved goal, scope or product behavior.",
        }
        decision = {**self.decision(status="BLOCKED"), "findings": [], "user_request": request}
        output = self.run / "published-review.json"
        output.write_text(json.dumps(decision))
        stale = self.run / "state.json"
        stale.write_text("{}")
        self.state["validation"]["evidence_hashes"][str(stale)] = s.file_hash(stale)
        stale.write_text('{"updated":true}')
        self.state["run_dir"] = str(self.run.resolve())
        lifecycle.human.queue(
            self.state,
            "permission",
            {"stage": "review_completion", "output": str(output)},
            request=request,
            questions=[
                {
                    "id": "old",
                    "question": request["decision_needed"],
                    "why": request["impact"],
                    "options": request["options"],
                }
            ],
            next_stage="review_completion",
        )
        lifecycle.human.evaluate(self.state)
        old = lifecycle.human.current(self.state)["request_id"]
        self.assertTrue(
            m.route_review_only_request_preview(
                self.state, request, {"stage": "review_completion", "output": str(output)}
            )
        )
        self.assertFalse(m.fresh_validation(self.state, s.snapshot(self.root)))
        self.assertIn("C1", goals.missing_human_reviews(self.state))
        preview = copy.deepcopy(self.state)
        origin = preview["resolver"]["human_escalations"][old]["identity"]["proposal"]["origin"]
        self.assertIsNone(m.route_review_only_request(preview, request, origin))
        self.assertFalse(self.state.get("active_stage"))
        self.assertFalse(self.state.get("uncertain_artifacts"))
        runner.normalize_human_boundary(self.state, self.run)
        self.assertEqual(("RUNNING", "tester"), (self.state["status"], self.state["next_stage"]))
        self.assertEqual("superseded", self.state["resolver"]["human_escalations"][old]["status"])
        self.assertIsNone(lifecycle.human.current(self.state))
        self.assertFalse(self.state.get("answers"))

    def test_material_permission_remains_a_human_decision(self):
        self.start(human=True)
        self.validate()
        request = {
            "kind": "permission",
            "decision_needed": "Change the C1 acceptance criterion",
            "impact": "The approved product behavior would change",
            "options": ["Allow change"],
            "proposed_delta": "Change the approved goal and product behavior.",
        }
        decision = {**self.decision(status="BLOCKED"), "findings": [], "user_request": request}
        output = self.run / "material-permission.json"
        output.write_text(json.dumps(decision))
        lifecycle.wait_for_user(self.state, request, origin={"stage": "review_completion", "output": str(output)})
        lifecycle.human.evaluate(self.state)
        self.assertEqual("permission", lifecycle.human.current(self.state)["scope"])

    def test_operator_activation_preserves_contract_and_routes_existing_work_to_sol(self):
        self.start()
        self.state["settings"].pop("milestone_checkpoints")
        self.state["settings"]["workflow"] = {"mode": "glm_final_audit_v2"}
        self.state["status"] = "PAUSED_REQUESTED"
        contract = copy.deepcopy(self.state["goal_contract"])
        self.assertEqual(0, self.invoke("--milestone-checkpoints", "--show-goal"))
        self.assertTrue(m.enabled(self.state))
        self.assertNotIn("workflow", self.state["settings"])
        self.assertEqual(contract, self.state["goal_contract"])
        self.assertEqual("tester", self.state["next_stage"])

    def test_activation_refuses_uncertain_or_active_requests_and_status_is_read_only(self):
        self.start()
        before = copy.deepcopy(self.state)
        m.summary(self.state)
        self.assertEqual(before, self.state)
        for field in ("active_stage", "pending_report_repair", "uncertain_artifacts"):
            candidate = copy.deepcopy(self.state)
            candidate[field] = {"pending": True}
            with self.assertRaises(ValueError):
                m.activate(candidate)

    def test_queue_does_not_touch_active_state_and_activation_is_durable(self):
        self.start()
        self.state["settings"].pop("milestone_checkpoints")
        self.state["settings"]["workflow"] = {"mode": "glm_final_audit_v2"}
        s.atomic_json(self.run / "state.json", self.state)
        before = (self.run / "state.json").read_bytes()
        with s.workspace_lock(self.root):
            request = m.queue_activation(self.run, 7200)
            self.assertEqual(request, m.queue_activation(self.run, 7200))
        self.assertEqual(before, (self.run / "state.json").read_bytes())
        with self.assertRaises(ValueError):
            m.queue_activation(self.run, 1200)
        self.assertTrue(m.apply_queued_activation(self.state, self.run))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertFalse((self.run / "pause-requested").exists())
        self.assertEqual(7200, self.state["settings"]["milestone_checkpoints"]["max_seconds"])
        self.assertFalse(m.apply_queued_activation(self.state, self.run))
        self.assertEqual([request["id"]], self.state["milestone_activation_requests"])

    def test_preexisting_pause_survives_queued_activation(self):
        self.start()
        (self.run / "pause-requested").write_text("operator requested pause")
        m.queue_activation(self.run)
        m.apply_queued_activation(self.state, self.run)
        self.assertEqual("operator requested pause", (self.run / "pause-requested").read_text())

    def test_queued_activation_cannot_discard_an_unreconciled_request(self):
        self.start()
        m.queue_activation(self.run)
        self.state["active_stage"] = {"pid": 123}
        with self.assertRaises(ValueError):
            m.apply_queued_activation(self.state, self.run)
        self.assertTrue((self.run / "milestone-checkpoints-requested.json").exists())
        self.assertTrue((self.run / "pause-requested").exists())

    def test_queued_upgrade_defers_until_report_only_repair_is_complete(self):
        self.start()
        self.state["settings"].pop("milestone_checkpoints")
        m.queue_activation(self.run)
        self.state["pending_report_repair"] = {"original": {"stage": "builder"}}
        self.assertFalse(m.apply_queued_activation(self.state, self.run))
        self.assertFalse(m.enabled(self.state))
        self.assertTrue(m.owns_pause(self.run))
        self.state.pop("pending_report_repair")
        self.assertTrue(m.apply_queued_activation(self.state, self.run))
        self.assertTrue(m.enabled(self.state))

    def test_explicit_resume_repairs_old_report_then_continues_with_sol(self):
        self.start()
        self.state["settings"].pop("milestone_checkpoints")
        self.state.update(status="PAUSED_INVALID_OUTPUT", pending_report_repair={"original": {"stage": "builder"}})
        m.queue_activation(self.run)

        def repair(state, run_dir, workspace):
            state.pop("pending_report_repair")

        dispatched = []

        def stop_at_sol(**kwargs):
            dispatched.append(kwargs["role"])
            raise s.Paused("PAUSED_TEST", "fixture stop")

        with patch.object(runner, "execute_report_repair", side_effect=repair) as repaired:
            self.assertEqual(2, self.invoke("--resume-paused", role=stop_at_sol))
            repaired.assert_called_once()
        self.assertEqual(["tester"], dispatched)
        self.assertEqual("PAUSED_TEST", self.state["status"])
        self.assertEqual("tester", self.state["next_stage"])

    def test_final_only_routing_cannot_bypass_checkpoints(self):
        self.start()
        self.state["settings"]["workflow"] = {"mode": "glm_final_audit_v2"}
        with self.assertRaises(s.Paused):
            m.dispatch_guard(self.state, "builder")

    def test_repeating_validation_cannot_bypass_the_stalled_review_limit(self):
        self.start()
        for _ in range(3):
            self.validate({"C1": "FAIL", "C2": "FAIL"})
        task = self.decision()["next_task"]
        task["kind"] = "validate"
        for _ in range(3):
            self.assign(next_task=task)
        self.assertEqual("PAUSED_MILESTONE_REPLAN", self.state["status"])
        self.assertEqual("review_completion", self.state["next_stage"])

    def open_finding_after_repaired_pass(self):
        """A FAIL raises a Tester finding; a report-only repair of the passing report cannot close it (#3036)."""
        defect = {"finding": "Empty input crashes", "severity": "high", "blocking": True, "evidence": "event:check"}
        self.validate({"C1": "PASS", "C2": "FAIL"}, reported=[defect])
        finding_id = findings.open_entries(self.state, "tester")[0]["id"]
        closure = {"id": finding_id, "disposition": "resolved", "evidence": "event:check"}
        with self.assertRaisesRegex(ValueError, finding_id):
            # The malformed repair invents the closure the original report never made.
            self.validate(flow_status="NOT_VERIFIED", dispositions=[closure], report_repaired=True)
        self.validate(flow_status="NOT_VERIFIED", report_repaired=True)
        self.assertEqual("PASS", self.state["validation"]["verdict"])
        self.assertEqual([finding_id], [row["id"] for row in findings.open_entries(self.state, "tester")])
        return finding_id, closure

    def test_refused_advancement_sends_open_tester_findings_back_to_the_tester(self):
        self.start()
        finding_id, closure = self.open_finding_after_repaired_pass()
        self.assign("M2")
        self.assertEqual("M1", self.state["current_task"]["milestone_id"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertIn(finding_id, self.state["milestone_blocker"])
        self.assertIn("only the Tester can close", self.state["milestone_blocker"])
        self.assertEqual([finding_id], [row["id"] for row in findings.open_entries(self.state, "tester")])
        self.assertEqual(1, m.progress(self.state)["rejected_advances"])
        # The fresh Tester review settles its own finding, and the ordinary gate then advances.
        self.validate(flow_status="NOT_VERIFIED", dispositions=[closure])
        self.assertEqual([], findings.open_entries(self.state, "tester"))
        m1_key = m.key(self.state)
        self.assign("M2")
        self.assertTrue(self.state["milestone_progress"][m1_key]["accepted"])
        self.assertEqual("M2", self.state["current_task"]["milestone_id"])

    def test_tester_recheck_is_bounded_and_never_closes_the_finding(self):
        self.start()
        finding_id, _ = self.open_finding_after_repaired_pass()
        self.assign("M2")
        self.assertEqual("tester", self.state["next_stage"])
        # Another PASS receipt that again leaves the finding unsettled closes nothing, and the same
        # source and findings are not sent back twice: the review loop keeps its bounded counter.
        self.validate(flow_status="NOT_VERIFIED")
        self.assign("M2")
        self.assertEqual(
            ("M1", "review_completion"), (self.state["current_task"]["milestone_id"], self.state["next_stage"])
        )
        self.assertEqual([finding_id], [row["id"] for row in findings.open_entries(self.state, "tester")])
        self.assertEqual(2, m.progress(self.state)["rejected_advances"])
        self.assertEqual(1, len(self.state["validator_rechecks"]))

    def test_tester_findings_stay_with_the_reviewer_when_its_own_finding_or_a_failure_blocks(self):
        self.start()
        self.open_finding_after_repaired_pass()
        held = copy.deepcopy(self.state)
        # A blocking finding of the Completion Reviewer's own: that reviewer settles it first, and
        # cannot close the Tester's finding by naming it.
        findings.record_decision(
            self.state,
            {"findings": [{"severity": "high", "finding": "Usage text is wrong", "evidence": "review:usage"}]},
            {"output": "m1-review.json"},
        )
        self.assign("M2")
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertEqual(1, len(findings.open_entries(self.state, "tester")))
        # A Tester that reports the finding again in its passing report has given its current word.
        self.state = held
        tester_row = findings.open_entries(self.state, "tester")[0]
        self.state["validation"] = {**self.state["validation"], "output": tester_row["last_reported_in"]}
        self.assign("M2")
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertNotIn("validator_rechecks", self.state)

    def test_review_only_request_held_by_open_tester_findings_goes_to_the_tester(self):
        self.start(human=True)
        finding_id, _ = self.open_finding_after_repaired_pass()
        request = {
            "kind": "permission",
            "decision_needed": "Perform the C1 human review via the runner",
            "impact": "The approved milestone requires human review",
            "options": ["Review it"],
            "proposed_delta": "No change to the approved goal, scope or product behavior.",
        }
        decision = {**self.decision(status="BLOCKED"), "findings": [], "user_request": request}
        output = self.run / "review-only-held.json"
        output.write_text(json.dumps(decision))
        self.assertTrue(m.fresh_validation(self.state, s.snapshot(self.root)))
        held = m.route_review_only_request(self.state, request, {"stage": "review_completion", "output": str(output)})
        self.assertIsNone(held)
        self.assertEqual(("RUNNING", "tester"), (self.state["status"], self.state["next_stage"]))
        self.assertIn(finding_id, self.state["milestone_blocker"])
        self.assertEqual([finding_id], [row["id"] for row in findings.open_entries(self.state, "tester")])

    def test_failed_criterion_with_an_open_tester_finding_stays_with_the_reviewer(self):
        self.start()
        defect = {"finding": "Empty input crashes", "severity": "high", "blocking": True, "evidence": "event:check"}
        self.validate({"C1": "PASS", "C2": "FAIL"}, reported=[defect])
        self.assign("M2")
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertNotIn("validator_rechecks", self.state)

    def test_exhausted_budget_does_not_consume_a_replan_that_cannot_run(self):
        self.start()
        for _ in range(3):
            self.validate({"C1": "FAIL", "C2": "FAIL"})
        m.progress(self.state)["seconds"] = 5400
        self.assign(status="REWORK", next_objective="Smaller independent reproduction")
        self.assertEqual("PAUSED_MILESTONE_BUDGET", self.state["status"])
        self.assertEqual(0, m.progress(self.state)["replans"])


class PendingReplanThroughTheCLI(unittest.TestCase):
    """Issue #459: a stalled milestone's Completion Owner is told the gate it must pass.

    Live feature-stock-refusals run 8soi9a5s (2026-10-05): M1 stalled (needs_replan, replans 0 of 1),
    and the Plan Reviewer, following the general rule to answer CONTINUE with a validate task when
    work only needs revalidation, did so three times; the gate refused each one until the run paused
    PAUSED_MILESTONE_REPLAN. The fake provider below answers each dispatched stage from a script."""

    setUp = test_goals.GoalTests.setUp
    invoke = test_goals.GoalTests.invoke
    start = MilestoneCheckpointTests.start
    assign = MilestoneCheckpointTests.assign
    decision = MilestoneCheckpointTests.decision
    validate = MilestoneCheckpointTests.validate

    GENERAL_RULE = "with CONTINUE when existing work only needs Validator revalidation"

    def stall(self):
        self.start()
        for _ in range(3):
            self.validate({"C1": "FAIL", "C2": "FAIL"})
        self.assertEqual(("RUNNING", "review_completion"), (self.state["status"], self.state["next_stage"]))

    def revalidation(self, status):
        # The live proposal: no source edits, a changed capture, evidence cited.
        decision = self.decision(status=status)
        decision.update(next_objective="Revalidate M1 without source edits, capturing the flow without rm")
        decision["next_task"].update(
            kind="validate",
            requirements=["No source edits; capture the flow without rm"],
            validation_plan=["Capture valid and empty input with one python3 -c command"],
        )
        return decision

    def provider(self, script):
        """Record every dispatched prompt; answer from script[stage], and stop before any other stage."""
        prompts = []

        def answer(**request):
            state, stage = request["state"], request["state"]["next_stage"]
            prompts.append((stage, request["prompt"]))
            if not script.get(stage):
                raise s.Paused("PAUSED_TEST", f"fixture stops before {stage}")
            value = script[stage].pop(0)
            output = self.run / f"{stage}-{len(prompts)}.json"
            output.write_text(json.dumps(value))
            return value, {
                "role": request["role"],
                "stage": stage,
                "output": str(output),
                "exit_code": 0,
                "source_revision": s.snapshot(self.root)["revision"],
                "changed_files": [],
                "task_id": state["current_task"]["id"],
                "iteration": state["iteration"],
                "duration_seconds": 1,
            }

        return prompts, answer

    def checkpoint(self):
        self.assertEqual(0, self.invoke("--status"))
        return json.loads(self.stdout)["milestone_checkpoint"]["current"]

    def assert_states_the_gate(self, prompt):
        instruction = prompt.split("CURRENT HANDOFF DATA\n", 1)[0]
        self.assertIn("MILESTONE REPLAN REQUIRED", instruction)
        self.assertIn("only with status REWORK, nonempty evidence and a changed approach", instruction)
        self.assertIn("return REWORK with\nnext_task.kind=validate", instruction)
        self.assertIn("replan 1 of 1", instruction)
        self.assertNotIn(self.GENERAL_RULE, instruction.replace("\n", " "))

    def test_review_prompt_states_the_replan_gate_and_continue_validate_still_pauses(self):
        self.stall()
        prompts, answer = self.provider({"review_completion": [self.revalidation("CONTINUE") for _ in range(3)]})
        self.assertEqual(2, self.invoke("--no-chat", role=answer))
        # As live: three refused reviews, then the Resolver repair stage before the pause (stopped here by the fixture).
        self.assertEqual(["review_completion"] * 3 + ["resolve_repair"], [stage for stage, _ in prompts])
        for _, prompt in prompts[:3]:
            self.assert_states_the_gate(prompt)
        # The gate is unchanged: a CONTINUE is never accepted while the replan is required.
        self.assertEqual("PAUSED_MILESTONE_REPLAN", self.state["status"])
        current = self.checkpoint()
        self.assertEqual((True, 0, 3), (current["needs_replan"], current["replans"], current["rejected_advances"]))

    def test_evidence_backed_rework_with_a_changed_approach_is_accepted(self):
        self.stall()
        rework = self.revalidation("REWORK")
        diagnosis = {
            **rework,
            "diagnosis": "The flow is unverified because its capture was blocked; "
            "revalidate it with an rm-free capture.",
        }
        prompts, answer = self.provider({"review_completion": [rework], "resolve": [diagnosis]})
        self.assertEqual(2, self.invoke("--no-chat", role=answer))
        # The Resolver plans the repair from the same review prompt, so it is told the gate too.
        self.assertEqual(["review_completion", "resolve", "tester"], [stage for stage, _ in prompts])
        for _, prompt in prompts[:2]:
            self.assert_states_the_gate(prompt)
        self.assertNotIn("MILESTONE REPLAN REQUIRED", prompts[2][1])
        self.assertEqual(("PAUSED_TEST", "tester"), (self.state["status"], self.state["next_stage"]))
        self.assertEqual(
            ("validate", rework["next_objective"]),
            (self.state["current_task"]["kind"], self.state["current_task"]["objective"]),
        )
        current = self.checkpoint()
        self.assertEqual((False, 1), (current["needs_replan"], current["replans"]))

    def instruction(self, prompt):
        return prompt.split("CURRENT HANDOFF DATA\n", 1)[0]

    def spend_replans(self, failing):
        """Stall, spend replan 1 of 1 on a changed REWORK, then stall again."""
        for _ in range(3):
            self.validate(failing)
        self.assign(status="REWORK", next_objective="Isolate empty input first with a smaller regression fixture")
        for _ in range(3):
            self.validate(failing)

    def status(self):
        self.assertEqual(0, self.invoke("--status"))
        return json.loads(self.stdout)

    def paused_by(self):
        """The saved pause's cause in the public status view."""
        return self.status()["view"]["recovery"]["cause"]

    def test_spent_replans_prompt_says_any_task_pauses_and_it_does(self):
        # Replan 1 of 1 is used, then M1 stalls again. The policy still asked for a changed REWORK and the
        # general rule for CONTINUE/validate; the gate refuses both with PAUSED_MILESTONE_STALLED.
        self.start()
        self.spend_replans({"C1": "FAIL", "C2": "FAIL"})
        prompts, answer = self.provider({"review_completion": [self.revalidation("CONTINUE")]})
        self.assertEqual(2, self.invoke("--no-chat", role=answer))
        instruction = self.instruction(prompts[0][1])
        self.assertIn("MILESTONE REPLANS SPENT", instruction)
        self.assertIn(
            "3 validations without progress (limit 3) and its replans are spent (1 made, limit 1)", instruction
        )
        self.assertIn("a next task on M1 with any status, REWORK or CONTINUE", instruction)
        self.assertIn("PAUSED_MILESTONE_STALLED", instruction)
        self.assertIn("a CONTINUE on M1 pauses without the Resolver", instruction)
        self.assertIn("except on any milestone\nnamed in MILESTONE REPLANS SPENT below", instruction)
        self.assertNotIn("MILESTONE REPLAN REQUIRED", instruction)
        self.assertNotIn(replan.GENERAL_VALIDATE_RULE, instruction)  # only the qualified rule remains
        # What the prompt says is what the gate does: the review's task pauses the run at once, before any
        # Resolver rework or writer (the Resolver repair stage then triages the pause; the fixture stops it).
        self.assertEqual(["review_completion", "resolve_repair"], [stage for stage, _ in prompts])
        self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())
        current = self.checkpoint()
        self.assertEqual((True, 1), (current["needs_replan"], current["replans"]))

    def test_expanding_the_replan_limit_resumes_a_stalled_milestone(self):
        self.start()
        self.spend_replans({"C1": "FAIL", "C2": "FAIL"})
        prompts, answer = self.provider({"review_completion": [self.revalidation("CONTINUE")]})
        self.assertEqual(2, self.invoke("--no-chat", role=answer))
        self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())
        need = self.status()["view"]["needs"]
        self.assertEqual(
            0,
            self.invoke(
                "--no-chat",
                "--resolver-request",
                need["resolver_request_id"],
                "--resolver-token",
                need["resolver_token"],
                "--resolver-response",
                "provide_information",
                "--resolver-message",
                "The operator authorizes another changed replan.",
            ),
        )
        self.assertEqual(2, self.invoke("--no-chat", "--resume-paused"))
        self.assertIn("--max-milestone-replans", self.status()["view"]["needs"]["action"])
        self.assertEqual(2, self.invoke("--no-chat", "--resume-paused", "--max-stage-seconds", "1200"))
        self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())
        with self.assertRaisesRegex(ValueError, "must exceed the replans already used"):
            self.invoke("--no-chat", "--resume-paused", "--max-milestone-replans", "1")
        self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())

        rework = self.revalidation("REWORK")
        diagnosis = {**rework, "diagnosis": "Use one more replan for the changed validation capture."}
        resumed, answer = self.provider({"review_completion": [rework], "resolve": [diagnosis]})
        self.assertEqual(
            2,
            self.invoke("--no-chat", "--resume-paused", "--max-milestone-replans", "2", role=answer),
        )
        self.assertEqual(
            ["review_completion", "resolve", "tester"],
            [stage for stage, _ in resumed],
            self.stdout + self.stderr,
        )
        self.assertEqual(("PAUSED_TEST", "tester"), (self.state["status"], self.state["next_stage"]))
        self.assertEqual(2, self.state["settings"]["milestone_checkpoints"]["max_replans"])
        self.assertEqual(2, self.checkpoint()["replans"])
        for _ in range(3):
            self.validate({"C1": "FAIL", "C2": "FAIL"})
        _, answer = self.provider({"review_completion": [self.revalidation("CONTINUE")]})
        self.assertEqual(2, self.invoke("--no-chat", "--resume-paused", role=answer))
        self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())
        for resume in ((), ("--resume-paused",)):
            for limit in (2, 1):
                with self.subTest(resume=resume, exhausted_limit=limit):
                    with self.assertRaisesRegex(ValueError, "must exceed the replans already used"):
                        self.invoke("--no-chat", *resume, "--max-milestone-replans", str(limit))
                    self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())
                    self.assertEqual(2, self.state["settings"]["milestone_checkpoints"]["max_replans"])

    def test_spent_replans_prompt_names_the_blocked_reviews_that_call_the_resolver_first(self):
        # A BLOCKED review of most user_request kinds queues the Resolver before the run pauses, like a
        # REWORK; the prompt names which, so a reviewer that only needs the operator knows the cost.
        self.start()
        self.spend_replans({"C1": "FAIL", "C2": "FAIL"})
        spent = copy.deepcopy(self.state)
        kinds = [kind for kind in role_schema.USER_REQUEST["properties"]["kind"]["enum"] if kind != "none"]
        self.assertIn("blocker", kinds)
        for kind in kinds:
            with self.subTest(kind=kind):
                self.state = copy.deepcopy(spent)
                blocked = self.decision(status="BLOCKED")
                blocked.update(
                    next_objective="",
                    affected_paths=[],
                    plan=[],
                    next_task={
                        "kind": "none",
                        "milestone_id": "",
                        "requirements": [],
                        "acceptance_criteria": [],
                        "validation_plan": [],
                    },
                    user_request={
                        "kind": kind,
                        "discovered": "M1 still fails after its replan",
                        "impact": "M1 cannot pass",
                        "decision_needed": "How to proceed with M1",
                        "options": ["Narrow M1", "Stop"],
                        "proposed_delta": "",
                    },
                )
                # The Resolver plans another task on M1, which the gate refuses.
                resolved = {
                    **self.revalidation("REWORK"),
                    "diagnosis": "The replanned capture still fails on empty input.",
                }
                prompts, answer = self.provider({"review_completion": [blocked], "resolve": [resolved]})
                self.assertEqual(2, self.invoke("--no-chat", role=answer))
                self.assertIn(
                    "and for a BLOCKED whose user_request.kind is not permission or goal_change",
                    self.instruction(prompts[0][1]),
                )
                if kind in replan.ASKS_USER_DIRECTLY:
                    self.assertEqual(["review_completion"], [stage for stage, _ in prompts])
                    self.assertEqual("WAITING_FOR_USER", self.status()["status"])
                else:
                    self.assertEqual(
                        ["review_completion", "resolve", "resolve_repair"], [stage for stage, _ in prompts]
                    )
                    self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())

    def test_spent_replans_on_a_batch_name_the_members_the_gate_refuses(self):
        # An integrated batch's row id is batch:<digest>, which no next_task.milestone_id can take. The gate
        # refuses a task on any member, so the prompt names the members.
        self.start()
        self.state["current_task"].update(milestone_ids=["M1", "M2"], acceptance_criteria=["C1", "C2", "C3"])
        self.spend_replans({"C1": "FAIL", "C2": "FAIL", "C3": "FAIL"})
        member = self.revalidation("CONTINUE")
        member["next_task"].update(milestone_id="M2", acceptance_criteria=["C3"])
        prompts, answer = self.provider({"review_completion": [member]})
        self.assertEqual(2, self.invoke("--no-chat", role=answer))
        instruction = self.instruction(prompts[0][1])
        self.assertIn("A next task is on this batch when next_task.milestone_id is M1 or M2", instruction)
        self.assertIn("a next task on M1 or M2 with any status, REWORK or CONTINUE", instruction)
        self.assertNotIn("on batch:", instruction)
        self.assertEqual(["review_completion", "resolve_repair"], [stage for stage, _ in prompts])
        self.assertEqual("PAUSED_MILESTONE_STALLED", self.paused_by())

    def test_unbounded_replans_prompt_does_not_also_promise_a_single_replan(self):
        # --max-milestone-replans 0 and the continuous-v1 routes save max_replans None (unbounded).
        self.start()
        for _ in range(3):
            self.validate({"C1": "FAIL", "C2": "FAIL"})
        prompts, answer = self.provider({})
        self.assertEqual(2, self.invoke("--no-chat", "--max-milestone-replans", "0", role=answer))
        self.assertEqual("review_completion", prompts[0][0])
        instruction = self.instruction(prompts[0][1])
        self.assertIn("Replans are unbounded", instruction)
        self.assertIn("milestone_checkpoint.limits.max_replans bounds such replans (null: unbounded)", instruction)
        self.assertNotIn("allows one such automatic replan", instruction)

    def test_infrastructure_killed_attempts_are_excluded_from_milestone_budget(self):
        import autocode_milestones as milestones

        self.start()
        row = milestones.progress(self.state)
        milestones.start_building(row)
        task_id = self.state["current_task"]["id"]
        for record in (
            {"task_id": task_id, "role": "builder", "duration_seconds": 300.5, "cleanup_error": "keeper exited"},
            {"task_id": task_id, "role": "builder", "duration_seconds": 120.25, "interrupted": True, "exit_code": 0},
            {"task_id": task_id, "role": "builder", "duration_seconds": 80.0, "exit_code": -9, "timed_out": False},
        ):
            milestones.account(self.state, record)
        self.assertEqual(0, row["seconds"])
        self.assertAlmostEqual(500.75, row["interrupted_seconds"])
        # Real stage timeouts and normal runs still count against milestone budget.
        milestones.account(
            self.state,
            {"task_id": task_id, "role": "builder", "duration_seconds": 250, "exit_code": -15, "timed_out": True},
        )
        self.assertEqual(250, row["seconds"])

    def test_authority_step_auto_extends_paused_milestone_budget(self):
        from types import SimpleNamespace

        import autocode_action_authority as action_authority

        class Args(SimpleNamespace):
            def __getattr__(self, _name):
                return None

        state = {
            "status": "PAUSED_MILESTONE_BUDGET",
            "phase": "PAUSED",
            "stop_reason": "Milestone active-time budget exhausted",
            "next_stage": "builder",
            "settings": {},
        }
        called = []

        def recover(current, run_dir, workspace, kind):
            called.append(kind)
            return True

        written = []
        runner = SimpleNamespace(
            recover_default_budget=recover,
            write_json=lambda path, data: written.append(copy.deepcopy(data)),
        )
        args = Args(_explicit_budget_flags=set())
        decided = Args(decision=False)
        code = action_authority.settle(
            runner, args, None, state, Path("/tmp/state.json"), Path("/tmp"), Path("/tmp"), decided
        )
        self.assertIsNone(code)
        self.assertEqual(["milestone_max_seconds"], called)
        self.assertEqual("RUNNING", state["status"])
        self.assertTrue(written)

    def test_runner_checks_and_repeated_same_source_checks_do_not_consume_milestone_budget(self):
        self.start()
        task = self.state["current_task"]["id"]
        m.dispatch_guard(self.state, "builder")
        builder_rec = {
            "stage": "builder",
            "role": "builder",
            "task_id": task,
            "source_revision": "rev-a",
            "changed_files": ["greet.py"],
            "duration_seconds": 3000,
            "output": str(self.run / "b-1.json"),
        }
        runner.account_stage(self.state, builder_rec)
        self.state["stages"].append(builder_rec)

        proof_rec = {
            "stage": "regression_proof",
            "role": "runner",
            "runner_owned": True,
            "task_id": task,
            "source_revision": "rev-a",
            "repeated_source_check": True,
            "duration_seconds": 4000,
            "output": str(self.run / "proof-1.json"),
        }
        runner.account_stage(self.state, proof_rec)
        self.state["stages"].append(proof_rec)

        tester_first = {
            "stage": "tester",
            "role": "tester",
            "task_id": task,
            "source_revision": "rev-a",
            "duration_seconds": 1500,
            "output": str(self.run / "t-1.json"),
        }
        runner.account_stage(self.state, tester_first)
        self.state["stages"].append(tester_first)

        tester_repeat = {
            "stage": "tester",
            "role": "tester",
            "task_id": task,
            "source_revision": "rev-a",
            "duration_seconds": 1200,
            "output": str(self.run / "t-2.json"),
        }
        runner.account_stage(self.state, tester_repeat)
        self.state["stages"].append(tester_repeat)

        row = m.progress(self.state)
        self.assertEqual(4500, row["seconds"])
        self.assertEqual(4000, row["runner_seconds"])
        self.assertEqual(4000, row["repeated_runner_seconds"])
        self.assertEqual(1200, row["repeated_check_seconds"])
        m.dispatch_guard(self.state, "builder")

        info = m.summary(self.state)
        self.assertNotIn("runner", info["seconds_by_role"])
        self.assertEqual(4000, info["runner_seconds"])
        self.assertEqual(4000, info["repeated_runner_seconds"])
        self.assertIn("runner checks 1.11h", m.status_line(self.state))

        # A check on a new source revision still counts toward the milestone budget.
        tester_new_rev = {
            "stage": "tester",
            "role": "tester",
            "task_id": task,
            "source_revision": "rev-b",
            "duration_seconds": 1000,
            "output": str(self.run / "t-3.json"),
        }
        runner.account_stage(self.state, tester_new_rev)
        self.state["stages"].append(tester_new_rev)
        self.assertEqual(5500, row["seconds"])

    def test_continue_implement_assignment_extends_default_milestone_budget_once_and_assigns_task(self):
        self.start()
        self.state["stages"] = []
        self.state["no_progress_batches"] = 0
        m.dispatch_guard(self.state, "builder")
        task = self.state["current_task"]["id"]
        rev = s.snapshot(self.root)["revision"]
        b_out = self.run / "b-1.json"
        b_out.write_text("{}")
        b_rec = {
            "stage": "builder",
            "role": "builder",
            "task_id": task,
            "exit_code": 0,
            "changed_files": ["greet.py"],
            "source_revision": rev,
            "finished_at": "2026-01-01T00:00:00+00:00",
            "duration_seconds": 5100,
            "output": str(b_out),
            "metrics": {"provider_tokens": {"input_tokens": 100, "output_tokens": 50}},
        }
        runner.account_stage(self.state, b_rec)
        self.state["stages"].append(b_rec)

        decision = self.decision("M1", "CONTINUE")
        cr_out = self.run / "cr-continue.json"
        cr_out.write_text(json.dumps(decision))
        cr_rec = {
            "stage": "review_completion",
            "role": "task_planner",
            "task_id": task,
            "exit_code": 0,
            "source_revision": rev,
            "finished_at": runner.now(),
            "duration_seconds": 400,
            "output": str(cr_out),
            "metrics": {"provider_tokens": {"input_tokens": 200, "output_tokens": 80}},
        }
        runner.account_stage(self.state, cr_rec)
        self.state["settings"].setdefault("budget_origins", {})["milestone_max_seconds"] = "runner_default"
        runner.apply_result(self.state, "review_completion", decision, cr_rec, self.root, self.run)
        self.assertEqual("PAUSED_MILESTONE_BUDGET", self.state["status"])
        self.assertTrue(
            runner.autopilot.decision_routes.resume_extended_continue(runner, self.state, self.run, self.root)
        )
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("builder", self.state["next_stage"])
        self.assertEqual(10800, self.state["settings"]["milestone_checkpoints"]["max_seconds"])
        self.assertNotEqual(task, self.state["current_task"]["id"])
        self.assertEqual(
            "completion_review_continue",
            self.state["resolver"]["budget_extensions"][-1]["evidence"]["source"],
        )


if __name__ == "__main__":
    unittest.main()
