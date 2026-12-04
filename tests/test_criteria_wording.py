"""A stage's copy of an approved criterion one string-escaping level apart is the approved criterion (#4324 follow-up).

A GLM-5.3 combined review copied an expected-output criterion with real newlines where the approved wording
had the two characters backslash and n. The runner refused the whole decision as a change of criteria
("The Plan Reviewer proposed a criteria change") after a 1055-second attempt, and report-check had passed it.
"""

import copy
import json
import unittest

import autocode_criteria_wording as wording
import autocode_goal_lifecycle as lifecycle
import autocode_report_check as report_check
from goal_fixtures import body as draft

from . import test_findings_controller as controller

runner, support = controller.runner, controller.support

APPROVED = 'report prints "2025-W01    29.50h\\ntotal       29.50h\\n"'
UNESCAPED = 'report prints "2025-W01    29.50h\ntotal       29.50h\n"'
CHANGED = 'report prints "2025-W01    29.50h"'


class WordingTests(unittest.TestCase):
    def test_one_escape_level_either_way_is_the_same_wording(self):
        self.assertTrue(wording.same(UNESCAPED, APPROVED))
        self.assertTrue(wording.same(APPROVED, UNESCAPED))
        self.assertTrue(wording.same('says \\"hi\\" and \\t tabs', 'says "hi" and \t tabs'))
        self.assertFalse(wording.same(CHANGED, APPROVED))
        self.assertFalse(wording.same(UNESCAPED.replace("29.50", "29.5"), APPROVED))

    def test_a_combined_reviews_decision_is_read_with_the_approved_wording(self):
        approved = [{"id": "AC1", "criterion": APPROVED}, {"id": "AC2", "criterion": "exits 0"}]
        rows = [
            {"id": "AC1", "criterion": UNESCAPED, "status": "verified", "evidence": "check:1"},
            {"id": "AC2", "criterion": "exits 0", "status": "verified", "evidence": "check:2"},
        ]
        value, kept = wording.admit("review_checkpoint", {"decision": {"acceptance_criteria": rows}}, approved)
        self.assertEqual(["AC1"], kept)
        self.assertEqual([APPROVED, "exits 0"], [row["criterion"] for row in value["decision"]["acceptance_criteria"]])
        self.assertEqual("check:1", value["decision"]["acceptance_criteria"][0]["evidence"])
        self.assertEqual(UNESCAPED, rows[0]["criterion"], "the model's report is not modified in place")

    def test_a_real_change_another_stage_or_no_approved_criteria_is_left_alone(self):
        approved = [{"id": "AC1", "criterion": APPROVED}]
        changed = {"acceptance_criteria": [{"id": "AC1", "criterion": CHANGED}]}
        self.assertEqual((changed, []), wording.admit("review_completion", changed, approved))
        copied = {"acceptance_criteria": [{"id": "AC1", "criterion": UNESCAPED}]}
        self.assertEqual((copied, []), wording.admit("draft_plan", copied, approved))
        self.assertEqual((copied, []), wording.admit("review_completion", copied, []))
        self.assertEqual(["AC1"], wording.admit("plan_task_report_repair", copied, approved)[1])


class ControllerTests(unittest.TestCase):
    """The decision through the runner's own application, as the combined review's decision reaches it."""

    setUp = controller.ControllerFindingsTests.setUp
    astra_decision = controller.ControllerFindingsTests.astra_decision

    def apply(self, criterion, task_criteria=("C1",)):
        self.state["acceptance_criteria"][0]["criterion"] = APPROVED
        decision = self.astra_decision("CONTINUE")
        decision["next_task"] = {
            "kind": "implement",
            "milestone_id": "M1",
            "requirements": ["Greet names"],
            "acceptance_criteria": list(task_criteria),
            "validation_plan": ["Run both cases"],
            "findings": [],
        }
        decision["next_objective"] = "Implement greeting"
        decision["acceptance_criteria"][0]["criterion"] = criterion
        (self.run / "review-01.json").write_text("{}")
        record = {
            "output": str(self.run / "review-01.json"),
            "source_revision": support.snapshot(self.root)["revision"],
        }
        runner.apply_result(self.state, "review_completion", decision, record, self.root, self.run)
        return record

    def test_a_decision_copying_a_criterion_one_escape_level_apart_is_applied_with_the_approved_wording(self):
        record = self.apply(UNESCAPED)
        self.assertEqual("builder", self.state["next_stage"])
        self.assertEqual(APPROVED, self.state["acceptance_criteria"][0]["criterion"])
        self.assertEqual(["C1"], record["approved_wording_kept"])

    def test_a_decision_that_changes_a_criterion_is_still_refused_and_names_its_stage(self):
        before = copy.deepcopy(self.state)
        with self.assertRaises(support.Paused) as paused:
            self.apply(CHANGED)
        self.assertEqual("PAUSED_CRITERIA_CHANGE", paused.exception.status)
        self.assertIn("The Completion Reviewer changed the approved acceptance criteria", str(paused.exception))
        before["acceptance_criteria"][0]["criterion"] = APPROVED
        self.assertEqual(before, self.state)

    def test_a_next_task_listing_a_criterion_by_its_wording_is_assigned_with_its_id(self):
        record = self.apply(APPROVED, task_criteria=[UNESCAPED])
        self.assertEqual("builder", self.state["next_stage"])
        self.assertEqual(["C1"], self.state["current_task"]["acceptance_criteria"])
        self.assertEqual(["C1"], record["task_criteria_named"])

    def test_a_next_task_listing_no_approved_criterion_is_refused_with_the_ids_to_list(self):
        with self.assertRaises(ValueError) as refused:
            self.apply(APPROVED, task_criteria=["the report is right"])
        self.assertIn(
            "next_task.acceptance_criteria lists 'the report is right', which is not an approved criterion id; "
            "list each criterion by its id (C1",
            str(refused.exception),
        )

    def test_report_check_names_a_changed_criterion_before_the_stage_finishes(self):
        self.state["acceptance_criteria"][0]["criterion"] = APPROVED
        for stage in ("review_completion", "review_checkpoint"):
            spec = report_check.build_spec(stage=stage, workspace=self.root, schema={}, state=self.state)
            self.assertEqual([{"id": "C1", "criterion": APPROVED}], spec["approved_criteria"])
            for criterion, refused in ((UNESCAPED, False), (APPROVED, False), (CHANGED, True)):
                rows = [{"id": "C1", "criterion": criterion, "status": "verified", "evidence": "check:1"}]
                report = (
                    {"decision": {"acceptance_criteria": rows}}
                    if stage == "review_checkpoint"
                    else {"acceptance_criteria": rows}
                )
                errors = report_check.check_report(json.dumps(report), spec=spec)
                message = "C1's criterion differs from its approved wording"
                with self.subTest(stage=stage, refused=refused):
                    self.assertEqual(refused, any(message in error for error in errors), errors)


# ladder-06's AC5 as approved, with the two characters backslash-r and backslash-n, and the brief around it.
AC5 = (
    "Given a generator of dicts and a list of records including one with 'Doe, Jane', when export is called, then "
    "a generator input is accepted, output ends with '\\r\\n' after the last record, and the list's dicts equal "
    "deep copies taken before the call."
)
BRIEF = [{"id": "AC1", "criterion": "export([]) returns the header"}, {"id": "AC5", "criterion": AC5}]


class TaskCriteriaTests(unittest.TestCase):
    """A task listing a criterion by its wording where its id belongs (2026-12-01, stage ablation, ladder-06).

    Both report repairs of a GLM-5.3 combined review wrote AC5's full wording in
    ``decision.next_task.acceptance_criteria``; the runner refused each with "Task criteria must reference the
    approved brief", which did not say what to list instead, and the run paused.
    """

    def decision(self, *entries):
        return {
            "decision": {"status": "REWORK", "next_task": {"kind": "implement", "acceptance_criteria": list(entries)}}
        }

    def test_a_criterion_listed_by_its_approved_wording_is_listed_by_its_id(self):
        for copied in (AC5, AC5.replace("\\r\\n", "\r\n"), f"  {AC5} "):
            with self.subTest(copied=copied):
                value, named = wording.name_tasks("review_checkpoint", self.decision("AC1", copied), BRIEF)
                self.assertEqual(["AC5"], named)
                self.assertEqual(["AC1", "AC5"], value["decision"]["next_task"]["acceptance_criteria"])
        value, named = wording.name_tasks("review_completion", {"next_task": {"acceptance_criteria": [AC5]}}, BRIEF)
        self.assertEqual((["AC5"], ["AC5"]), (value["next_task"]["acceptance_criteria"], named))

    def test_other_entries_are_left_for_a_refusal_that_names_the_ids_to_list(self):
        for entry in ("AC9", "export([]) returns the header and more"):
            value = self.decision("AC1", entry)
            self.assertEqual((value, []), wording.name_tasks("review_checkpoint", value, BRIEF))
        self.assertEqual((self.decision(AC5), []), wording.name_tasks("tester", self.decision(AC5), BRIEF))
        refused = wording.refusal("next_task.acceptance_criteria", ["AC1", "AC9"], BRIEF)
        self.assertEqual(
            "Task criteria must reference the approved brief: next_task.acceptance_criteria lists 'AC9', which is "
            "not an approved criterion id; list each criterion by its id (AC1, AC5)",
            refused,
        )

    def test_a_draft_first_task_listing_its_own_criterion_by_wording_lists_it_by_id(self):
        body = {"acceptance_criteria": BRIEF, "initial_task": {"kind": "implement", "acceptance_criteria": [AC5]}}
        named, ids = wording.name_initial_task(body)
        self.assertEqual((["AC5"], ["AC5"]), (named["initial_task"]["acceptance_criteria"], ids))
        self.assertEqual([AC5], body["initial_task"]["acceptance_criteria"], "the draft is not modified in place")

    def test_the_planners_draft_is_installed_with_ids_and_an_unknown_entry_is_refused_before_it_finishes(self):
        plan = draft()
        wording_c1 = plan["acceptance_criteria"][0]["criterion"]
        plan["initial_task"] = {
            "objective": "Greet names",
            "affected_paths": ["greet.py"],
            "kind": "implement",
            "milestone_id": "M1",
            "requirements": ["Greet names"],
            "acceptance_criteria": [wording_c1],
            "validation_plan": ["python3 -m unittest"],
        }
        state = {"task_id": "t", "answers": {}, "user_events": []}
        lifecycle.install_draft(state, plan, origin="plan")
        self.assertEqual(["C1"], state["goal_contract"]["body"]["initial_task"]["acceptance_criteria"])
        spec = report_check.build_spec(stage="draft_plan", workspace=".", schema={})
        self.assertFalse(
            [e for e in report_check.check_report(json.dumps({"contract": plan}), spec=spec) if "approved brief" in e]
        )
        plan["initial_task"]["acceptance_criteria"] = ["C1", "greets nobody"]
        errors = report_check.check_report(json.dumps({"contract": plan}), spec=spec)
        self.assertIn(
            "Task criteria must reference the approved brief: initial_task.acceptance_criteria lists 'greets "
            "nobody', which is not an approved criterion id; list each criterion by its id (C1)",
            errors,
        )
        with self.assertRaises(ValueError) as refused:
            lifecycle.install_draft(dict(state, goal_contract=None), plan, origin="plan")
        self.assertIn("initial_task.acceptance_criteria lists 'greets nobody'", str(refused.exception))

    def test_report_check_names_an_unknown_entry_and_accepts_a_wording_before_the_stage_finishes(self):
        spec = {"stage": "review_checkpoint", "approved_criteria": BRIEF}
        self.assertEqual([], wording.task_problems("review_checkpoint", self.decision("AC1", AC5), BRIEF))
        problems = wording.task_problems("review_checkpoint", self.decision("AC1", "the CSV is right"), BRIEF)
        self.assertEqual(1, len(problems))
        self.assertIn("decision.next_task.acceptance_criteria lists 'the CSV is right'", problems[0])
        errors = report_check.check_report(json.dumps(self.decision("the CSV is right")), spec=spec)
        self.assertIn(problems[0].replace("'AC1', ", ""), errors)


class TaskRequirementsExpansionTests(unittest.TestCase):
    """A task listing bare requirement ids (`R1` ... `R28`) where requirement sentences belong (#4507)."""

    REQUIREMENTS = [
        {"id": "R1", "text": "Route verify's review to the other model family from the calling agent."},
        {"id": "R2", "text": "Extend autocode verify and its read-only review."},
    ]

    def test_first_task_bare_requirement_ids_expand_in_install_draft_and_review_markdown(self):
        import autocode_plan_file as plan_file

        plan = draft()
        plan["initial_task"] = {
            "objective": "Implement M1 end to end",
            "affected_paths": ["greet.py"],
            "kind": "implement",
            "milestone_id": "M1",
            "requirements": ["R1", "[R2]", "Requirement: R1"],
            "acceptance_criteria": ["C1"],
            "validation_plan": ["python3 -m unittest"],
        }
        state = {
            "task_id": "t",
            "answers": {},
            "user_events": [],
            "requirements_handoff": {"report": {"requirements": list(self.REQUIREMENTS)}},
        }
        record = {}
        lifecycle.install_draft(state, plan, origin="plan", record=record)
        installed_reqs = state["goal_contract"]["body"]["initial_task"]["requirements"]
        self.assertEqual([row["text"] for row in self.REQUIREMENTS], installed_reqs)
        self.assertEqual(["R1", "R2"], record["task_requirements_expanded"])
        rendered = plan_file.review_markdown(state["goal_contract"]["body"])
        self.assertIn(
            "- Requirement: Route verify's review to the other model family from the calling agent.", rendered
        )
        self.assertNotIn("- Requirement: R1", rendered)

    def test_unknown_bare_requirement_id_is_refused_by_report_check_and_install_draft(self):
        plan = draft()
        plan["initial_task"] = {
            "objective": "Implement M1",
            "affected_paths": ["greet.py"],
            "kind": "implement",
            "milestone_id": "M1",
            "requirements": ["R1", "R99"],
            "acceptance_criteria": ["C1"],
            "validation_plan": ["python3 -m unittest"],
        }
        state = {
            "task_id": "t",
            "answers": {},
            "user_events": [],
            "requirements_handoff": {"report": {"requirements": list(self.REQUIREMENTS)}},
        }
        spec = report_check.build_spec(stage="draft_plan", workspace=".", schema={}, state=state)
        errors = report_check.check_report(json.dumps({"contract": plan}), spec=spec)
        self.assertTrue(any("initial_task.requirements lists 'R99'" in err for err in errors), errors)
        with self.assertRaises(ValueError) as refused:
            lifecycle.install_draft(state, plan, origin="plan")
        self.assertIn("initial_task.requirements lists 'R99'", str(refused.exception))

    def test_next_task_bare_requirement_ids_expand_in_admit_report_and_refuse_unknown(self):
        record = {}
        payload = {
            "decision": {
                "status": "REWORK",
                "next_task": {
                    "kind": "implement",
                    "requirements": ["R2", "Keep existing exit code"],
                    "acceptance_criteria": ["AC1"],
                },
            }
        }
        admitted = wording.admit_report("review_checkpoint", payload, BRIEF, record, requirements=self.REQUIREMENTS)
        self.assertEqual(
            ["Extend autocode verify and its read-only review.", "Keep existing exit code"],
            admitted["decision"]["next_task"]["requirements"],
        )
        self.assertEqual(["R2"], record["task_requirements_expanded"])

        bad = {"next_task": {"kind": "implement", "requirements": ["R42"], "acceptance_criteria": ["AC1"]}}
        problems = wording.task_requirement_problems("review_completion", bad, self.REQUIREMENTS)
        self.assertEqual(1, len(problems))
        self.assertIn("next_task.requirements lists 'R42'", problems[0])


if __name__ == "__main__":
    unittest.main()
