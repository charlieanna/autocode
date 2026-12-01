"""A stage's copy of an approved criterion one string-escaping level apart is the approved criterion (#4324 follow-up).

A GLM-5.3 combined review copied an expected-output criterion with real newlines where the approved wording
had the two characters backslash and n. The runner refused the whole decision as a change of criteria
("The Plan Reviewer proposed a criteria change") after a 1055-second attempt, and report-check had passed it.
"""

import copy
import json
import unittest

import autocode_criteria_wording as wording
import autocode_report_check as report_check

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

    def apply(self, criterion):
        self.state["acceptance_criteria"][0]["criterion"] = APPROVED
        decision = self.astra_decision("CONTINUE")
        decision["next_task"] = {
            "kind": "implement",
            "milestone_id": "M1",
            "requirements": ["Greet names"],
            "acceptance_criteria": ["C1"],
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


if __name__ == "__main__":
    unittest.main()
