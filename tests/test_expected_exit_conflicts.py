"""A plan whose own words say a replayed check fails is refused where its author writes it (2026-12-01).

A fast-lane plan in the stage ablation (bugfix-go-interval-boundary) said in criterion C6 that ``go run
./cmd/contains 10 20 20`` "prints false to stdout and exits 1", and listed the same bare command as its task's
validation_plan step, which the runner replays as a check that must exit 0. No Plan Reviewer runs on a fast-lane
first draft. The fix was right; every review was refused because the step exited 1, three Resolver tasks repeated
the step, and the run paused.
"""

import json
import unittest

import autocode_expected_exit_conflicts as conflicts
import autocode_goal_lifecycle as lifecycle
import autocode_report_check as report_check
import autocode_validate_task_steps as task_steps
from goal_fixtures import body

COMMAND = "go run ./cmd/contains 10 20 20"
# The live plan's C6, verbatim.
C6 = {
    "id": "C6",
    "criterion": (
        "Given the CLI, when run as go run ./cmd/contains 10 20 20 it prints false to stdout and exits 1; go run "
        "./cmd/contains 10 20 10 prints true and exits 0; go run ./cmd/contains 10 20 returns exit 2 with stderr "
        "`usage: contains START END VALUE`; go run ./cmd/contains 10 20 x exits 2 with stderr `endpoints and value "
        "must be int64 integers`. The original code prints true for 10 20 20."
    ),
    "verification_method": (
        "Validator runs the four CLI commands and checks stdout, stderr and exit codes (go run ./cmd/contains 10 "
        "20 20 expects exit 1; 10 20 10 expects exit 0; 10 20 expects exit 2; 10 20 x expects exit 2); go test "
        "./... also run with go vet ./... exit 0"
    ),
    "human_review": False,
}


def contract(*steps, criterion=None):
    value = body()
    value["acceptance_criteria"] = [{**C6, **({"criterion": criterion} if criterion else {})}]
    value["milestones"][0]["acceptance_criteria"] = ["C6"]
    value["initial_task"] = {
        "objective": "Exclude the upper endpoint",
        "affected_paths": ["interval.go"],
        "kind": "implement",
        "milestone_id": "M1",
        "requirements": ["Contains excludes end"],
        "acceptance_criteria": ["C6"],
        "validation_plan": ["go test ./...", *steps],
    }
    return value


class ConflictTests(unittest.TestCase):
    def test_the_live_plan_is_refused_with_the_clause_that_contradicts_its_step(self):
        refused = conflicts.refusal(*conflicts.contract_rows(contract(COMMAND)))
        self.assertTrue(
            refused.startswith(
                f"initial_task.validation_plan replays `{COMMAND}` as a check that must exit 0, but acceptance "
                f'criterion C6 says it exits 1 ("{COMMAND} it prints false to stdout and exits 1")'
            ),
            refused,
        )
        self.assertIn('"run `X` and assert exit N"', refused)

    def test_the_form_the_runner_asserts_and_a_step_that_must_pass_are_not_refused(self):
        self.assertIsNone(conflicts.refusal(*conflicts.contract_rows(contract(f"run `{COMMAND}` and assert exit 1"))))
        self.assertIsNone(conflicts.refusal(*conflicts.contract_rows(contract("go run ./cmd/contains 10 20 10"))))
        self.assertIsNone(conflicts.refusal(*conflicts.contract_rows(contract("go run ./cmd/contains 10 20 200"))))

    def test_a_clause_about_the_original_code_states_the_bug_not_the_check(self):
        said = f"{COMMAND} exits 1 on the original code; with the fix it prints false"
        self.assertIsNone(conflicts.refusal([("step", COMMAND)], [("criterion", said)]))

    def test_each_spelling_of_a_nonzero_exit_is_read(self):
        for said in (
            f"`{COMMAND}` exits 1",
            f"{COMMAND} expects exit 1",
            f"run `{COMMAND}` and assert exit 1",
            f"{COMMAND} exits with status 2",
            f"{COMMAND} exits nonzero",
            f"{COMMAND} returns exit code 3",
        ):
            with self.subTest(said=said):
                self.assertTrue(conflicts.conflicts([("step", COMMAND)], [("criterion", said)]))
        for said in (f"{COMMAND} exits 0", f"{COMMAND} prints false", f"{COMMAND}; other exits 1"):
            with self.subTest(said=said):
                self.assertEqual([], conflicts.conflicts([("step", COMMAND)], [("criterion", said)]))


class WhereThePlanIsWrittenTests(unittest.TestCase):
    def test_the_planners_draft_is_not_installed(self):
        state = {"task_id": "t", "answers": {}, "user_events": []}
        with self.assertRaises(ValueError) as refused:
            lifecycle.install_draft(state, contract(COMMAND), origin="plan")
        self.assertIn(f"replays `{COMMAND}` as a check that must exit 0", str(refused.exception))
        self.assertNotIn("goal_contract", state)
        lifecycle.install_draft(state, contract(f"run `{COMMAND}` and assert exit 1"), origin="plan")
        self.assertEqual(1, state["goal_contract"]["revision"])

    def test_report_check_names_it_before_the_planner_finishes(self):
        spec = report_check.build_spec(stage="draft_plan", workspace=".", schema={})
        errors = report_check.check_report(json.dumps({"contract": contract(COMMAND)}), spec=spec)
        self.assertTrue(any(f"replays `{COMMAND}` as a check that must exit 0" in e for e in errors), errors)
        fixed = report_check.check_report(
            json.dumps({"contract": contract(f"run `{COMMAND}` and assert exit 1")}), spec=spec
        )
        self.assertFalse([e for e in fixed if "as a check that must exit 0" in e], fixed)

    def test_a_resolver_task_that_repeats_the_step_is_refused_against_the_approved_criteria(self):
        # The live run's three Resolver tasks repeated the bare step; the approved C6 says it exits 1.
        state = {"goal_contract": {"body": contract(f"run `{COMMAND}` and assert exit 1")}}
        task = {"kind": "implement", "validation_plan": ["go test ./...", COMMAND], "requirements": []}
        with self.assertRaises(ValueError) as refused:
            task_steps.refuse(state, task, {}, ".", ".", object(), continuation=True)
        self.assertTrue(
            str(refused.exception).startswith(f"next_task.validation_plan replays `{COMMAND}`"), refused.exception
        )
        task["validation_plan"][1] = f"run `{COMMAND}` and assert exit 1"
        task_steps.refuse(state, task, {}, ".", ".", object(), continuation=True)


if __name__ == "__main__":
    unittest.main()
