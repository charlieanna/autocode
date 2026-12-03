"""A plan's own defect is the Planner's to correct, never the person's question (#3818).

A live sweep stopped two of eight runs on questions such as "May the peer-PING example replace
'peer-ping' with a valid eight-byte payload?" (the plan's own criterion could not run) and "will the
plan be revised to remove its two retained assumptions?" (the plan contradicted itself). Neither had a
second answer a person could give.
"""

import copy
import unittest

import autocode_goal_lifecycle as lifecycle
import autocode_plan_defects as plan_defects
import autocode_resolver as resolver
from goal_fixtures import body

from .test_autoplanner_step2 import EpisodeCase, discovery, requirements
from .test_autoplanner_step3 import NO_TASK


def defect(qid="P1", part="C1", **extra):
    return {
        "id": qid,
        "question": f"May {part}'s example use a valid eight-byte PING payload instead of 'peer-ping'?",
        "why": f"'peer-ping' is nine bytes, so {part} cannot be executed as written.",
        "options": ["Use an eight-byte payload", f"Keep the literal, leaving {part} impossible to execute"],
        "proposed_default": "Use an eight-byte payload",
        "kind": "plan_defect",
        "category": "behavior",
        "delegable": False,
        "convention_ref": "",
        **extra,
    }


def genuine(qid="Q2"):
    return {
        "id": qid,
        "question": "Should the greeting be a CLI or web endpoint?",
        "why": "This determines the delivered interface",
        "options": ["CLI", "Web"],
        "proposed_default": "CLI",
        "kind": "decision",
        "category": "behavior",
        "delegable": False,
        "convention_ref": "",
    }


def state(*, joint=True):
    return {
        "version": 3,
        "task_id": "task-defect",
        "task": "Build a greeting tool",
        "workspace": "/absent-workspace",
        "status": "RUNNING",
        "next_stage": "draft_plan",
        "settings": {"joint_planning": joint},
        "answers": {},
        "user_events": [],
    }


def draft(*questions):
    value = body()
    value["open_blocking_questions"] = [copy.deepcopy(q) for q in questions]
    return value


def corrections(current):
    return [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]


class NamedPartTests(unittest.TestCase):
    def test_a_question_names_the_plans_criteria_and_milestones_as_whole_words(self):
        plan = draft()
        self.assertEqual(["C1"], plan_defects.named_parts(defect(), plan))
        self.assertEqual(["C1", "M1"], plan_defects.named_parts(defect(why="M1 and C1 disagree."), plan))
        for text in ("C10 cannot run", "AC1 cannot run", "C1x is stale", "No criterion is named"):
            with self.subTest(text=text):
                self.assertEqual([], plan_defects.named_parts({"question": text, "why": ""}, plan))


class SettleTests(unittest.TestCase):
    def test_a_plan_defect_is_settled_and_only_the_genuine_choice_reaches_the_person(self):
        current = state()
        lifecycle.install_draft(current, draft(defect(), genuine()), origin="planner_draft")
        lifecycle.human.evaluate(current)
        self.assertEqual("WAITING_FOR_USER", current["status"])
        self.assertEqual(["Q2"], [q["id"] for q in current["pending_questions"]])
        [event] = corrections(current)
        self.assertEqual(
            ("technical_decision", "autocode", "P1"), (event["kind"], event["actor"], event["question_id"])
        )
        # AutoCode's own correction request, never one of the question's options.
        self.assertIn("Correct the plan instead of asking the person", event["text"])
        self.assertIn("Revise C1 so", event["text"])
        self.assertEqual(["C1"], event["plan_parts"])
        self.assertNotIn(event["text"], defect()["options"])
        self.assertIn("the person approves the corrected plan", event["reason"])

    def test_a_plan_with_only_defects_is_corrected_without_a_person_question(self):
        for joint in (True, False):
            with self.subTest(joint_planning=joint):
                current = state(joint=joint)
                lifecycle.install_draft(current, draft(defect(), defect("P2", part="M1")), origin="revise_plan")
                self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
                self.assertEqual("none", lifecycle.human.evaluate(current))
                self.assertEqual([], current["goal_contract"]["body"]["open_blocking_questions"])
                self.assertEqual("draft", current["goal_contract"]["approval_status"])
                self.assertEqual(["P1", "P2"], [e["question_id"] for e in corrections(current)])

    def test_a_plan_defect_that_names_no_part_of_the_plan_is_asked_as_a_decision(self):
        current = state()
        lifecycle.install_draft(current, draft(defect(part="AC17")), origin="planner_draft")
        lifecycle.human.evaluate(current)
        [asked] = current["pending_questions"]
        self.assertEqual(("P1", "decision"), (asked["id"], asked["kind"]))
        self.assertTrue(asked["why"].startswith("It names no acceptance criterion or milestone of the plan."))
        self.assertEqual([], corrections(current))
        self.assertEqual(asked, current["goal_contract"]["body"]["open_blocking_questions"][0])

    def test_a_question_is_judged_by_what_it_decides_not_by_its_one_option(self):
        one_option = genuine("Q3")
        one_option["options"] = ["Correct the stale assumptions without narrowing the requested outcome"]
        one_option["why"] = "C1 and the assumptions disagree."
        current = state()
        self.assertEqual([one_option], plan_defects.settle(current, [one_option], draft(one_option), "r1:hash"))
        self.assertEqual([], corrections(current))
        with self.assertRaisesRegex(ValueError, "at least two concrete options"):
            lifecycle.install_draft(current, draft(one_option), origin="planner_draft")
        two_options = genuine("Q3")
        two_options["why"] = "C1 and the assumptions disagree."
        lifecycle.install_draft(current, draft(two_options), origin="planner_draft")
        lifecycle.human.evaluate(current)
        self.assertEqual(["Q3"], [q["id"] for q in current["pending_questions"]])
        self.assertEqual([], corrections(current))

    def test_one_correction_per_round_of_the_persons_input_so_planning_never_loops(self):
        current = state()
        lifecycle.install_draft(current, draft(defect()), origin="revise_plan")
        lifecycle.install_draft(current, draft(defect("P2")), origin="revise_plan")
        self.assertEqual(2, plan_defects.settled_rounds(current))
        lifecycle.install_draft(current, draft(defect("P3")), origin="revise_plan")
        lifecycle.human.evaluate(current)
        self.assertEqual(["P3"], [q["id"] for q in current["pending_questions"]])
        self.assertIn("already asked the Planner to correct the plan", current["pending_questions"][0]["why"])
        self.assertEqual(["P1", "P2"], [e["question_id"] for e in corrections(current)])
        current["user_events"].append({"kind": "answer", "actor": "user_cli", "question_id": "P3"})
        lifecycle.install_draft(current, draft(defect("P4")), origin="revise_plan")
        self.assertEqual(["P1", "P2", "P4"], [e["question_id"] for e in corrections(current)])

    def test_technical_or_optionless_plan_defect_naming_initial_task_m1_never_reaches_the_person(self):
        # #4468: finalize_plan emitted kind="plan_defect", category="technical", options=[], proposed_default=""
        # naming M1 (initial_task.milestone_id) while milestones=[].
        tech_m1 = defect(
            "P1",
            part="M1",
            question="M1 validation_plan command is unreplayable and misses guard cases.",
            why="M1 validation must replay cleanly.",
            category="technical",
            options=[],
            proposed_default="",
        )
        plan = draft(tech_m1)
        plan["milestones"] = []
        plan["technical_approach"] = []
        plan["initial_task"] = {**copy.deepcopy(NO_TASK), "milestone_id": "M1"}
        current = state()
        lifecycle.install_draft(current, plan, origin="finalize_plan")
        self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
        self.assertEqual("none", lifecycle.human.evaluate(current))
        [first_event] = corrections(current)
        self.assertEqual(["M1"], first_event["plan_parts"])
        self.assertIn("Revise initial_task so", first_event["text"])
        self.assertNotIn("Revise M1 so", first_event["text"])

        # Second technical defect without naming any criterion/milestone still settles to goal_contract (pass 2 of 2).
        untargeted = defect(
            "P2",
            part="NONE",
            question="Plan validation steps still miss guard cases.",
            why="Must cover guards.",
            category="technical",
            options=[],
            proposed_default="",
        )
        plan2 = copy.deepcopy(plan)
        plan2["open_blocking_questions"] = [untargeted]
        lifecycle.install_draft(current, plan2, origin="finalize_plan")
        self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
        self.assertEqual(["goal_contract"], corrections(current)[-1]["plan_parts"])

        # Third technical defect exceeds MAX_DEFECT_ROUNDS -> pauses PAUSED_PLANNING_STALLED, never WAITING_FOR_USER.
        plan3 = copy.deepcopy(plan)
        plan3["open_blocking_questions"] = [
            defect("P3", part="C1", category="technical", options=[], proposed_default="")
        ]
        lifecycle.install_draft(current, plan3, origin="finalize_plan")
        self.assertEqual("PAUSED_PLANNING_STALLED", current["status"])
        self.assertNotEqual("WAITING_FOR_USER", current["status"])
        self.assertEqual([], current["pending_questions"])

    def test_single_round_runner_checks_keep_one_pass_cap_without_spending_reviewer_defect_rounds(self):
        # #4482: runner-synthesized plan-tool-boundary and plan-guard-base get 1 pass each without stealing
        # half of MAX_DEFECT_ROUNDS from reviewer plan_defect passes.
        current = state()
        boundary_q = defect(
            "plan-tool-boundary",
            part="C1",
            category="permission",
            options=["Use admitted python3", "Prepare test environment"],
            proposed_default="Use admitted python3",
        )
        lifecycle.install_draft(current, draft(boundary_q), origin="planner_draft")
        self.assertTrue(plan_defects.already_settled_id(current, "plan-tool-boundary"))
        self.assertTrue(plan_defects.settled_this_round(current))
        self.assertEqual(0, plan_defects.settled_rounds(current))

        # A second plan-tool-boundary in the same round is blocked by already_settled_id -> asks the person.
        second_boundary = copy.deepcopy(current)
        lifecycle.install_draft(second_boundary, draft(boundary_q), origin="revise_plan")
        lifecycle.human.evaluate(second_boundary)
        self.assertEqual("WAITING_FOR_USER", second_boundary["status"])
        self.assertEqual(["plan-tool-boundary"], [q["id"] for q in second_boundary["pending_questions"]])

        # Meanwhile on `current`, the Planner still has all 2 reviewer plan_defect passes available!
        lifecycle.install_draft(
            current,
            draft(defect("P1", part="C1", category="technical", options=[], proposed_default="")),
            origin="finalize_plan",
        )
        self.assertEqual(("RUNNING", 1), (current["status"], plan_defects.settled_rounds(current)))
        lifecycle.install_draft(
            current,
            draft(defect("P2", part="C1", category="technical", options=[], proposed_default="")),
            origin="finalize_plan",
        )
        self.assertEqual(("RUNNING", 2), (current["status"], plan_defects.settled_rounds(current)))
        lifecycle.install_draft(
            current,
            draft(defect("P3", part="C1", category="technical", options=[], proposed_default="")),
            origin="finalize_plan",
        )
        self.assertEqual("PAUSED_PLANNING_STALLED", current["status"])

    def test_paused_planning_stalled_automatically_dispatches_investigator_in_stuck_drive(self):
        # #4468 / #4476 / #4482: when settle() pauses PAUSED_PLANNING_STALLED, stuck.drive automatically
        # invokes investigate_stuck instead of stopping at PAUSED_PLANNING_STALLED for the person.
        import shutil
        import tempfile
        from pathlib import Path

        import autocode_stuck_job as stuck

        class LocalPaused(Exception):
            def __init__(self, status, message):
                super().__init__(message)
                self.status = status

        workspace = Path(tempfile.mkdtemp(prefix="stalled-plan-"))
        self.addCleanup(shutil.rmtree, workspace, ignore_errors=True)
        (workspace / "greet.py").write_text("print('hi')\n")

        current = state()
        current.update(
            workspace=str(workspace),
            phase="PLANNING",
            next_stage="finalize_plan",
            stages=[],
            settings={
                "joint_planning": True,
                "transport_identities": {"opencode": {"fixture": True}},
                "roles": {
                    "plan_reviewer": {"model": "openai/gpt-6-astra", "engine": "opencode", "reasoning_effort": "high"},
                    "planner": {"model": "zai-coding-plan/glm-5.3"},
                    "builder": {"model": "openai/gpt-6-sol"},
                },
            },
        )
        # Spend the 2 reviewer plan_defect rounds first so the next technical defect triggers PAUSED_PLANNING_STALLED.
        lifecycle.install_draft(
            current,
            draft(defect("P1", part="C1", category="technical", options=[], proposed_default="")),
            origin="finalize_plan",
        )
        lifecycle.install_draft(
            current,
            draft(defect("P2", part="C1", category="technical", options=[], proposed_default="")),
            origin="finalize_plan",
        )
        current.update(status="RUNNING", phase="PLANNING", next_stage="finalize_plan")

        dispatched: list[str] = []
        seen_guidance: list[str] = []

        def dispatch_stage(st, stage):
            dispatched.append(stage)
            if stage == stuck.STAGE:
                return {
                    "diagnosis": "The Plan Reviewer keeps emitting unreplayable C1 validation commands.",
                    "cause": "role_disagreement",
                    "guidance": "Keep C1's python3 -m unittest check exact and self-contained.",
                    "recommendation": "retry",
                    "user_question": "",
                    "evidence_refs": ["greet.py"],
                    "example": "C1 validation command failed to replay",
                    "probe": "",
                    "untestable": "Fixture planning stall check",
                }
            seen_guidance.append(stuck.guidance(st, stage))
            st["stages"].append({"stage": stage, "iteration": 1, "output": f"/run/{len(dispatched)}.json"})
            if len([s for s in dispatched if s != stuck.STAGE]) == 1:
                lifecycle.install_draft(
                    st,
                    draft(defect("P3", part="C1", category="technical", options=[], proposed_default="")),
                    origin="finalize_plan",
                )
                return {"stalled": True}
            # After Investigator retry + guidance, draft_plan gets 1 granted pass or installs a clean draft!
            lifecycle.install_draft(st, body(), origin="planner_draft")
            st.update(status="AWAITING_GOAL_APPROVAL", phase="AWAITING_GOAL_APPROVAL")
            return {"clean": True}

        def apply_stage(st, stage, outcome):
            if stage == stuck.STAGE:
                stuck.apply(st, outcome, {}, str(workspace))

        stuck.drive(
            current,
            dispatch_stage,
            apply=apply_stage,
            active=lambda s: s["status"] == "RUNNING",
            skip=object(),
            paused=LocalPaused,
            investigate=True,
        )
        self.assertEqual(["finalize_plan", "investigate_stuck", "draft_plan"], dispatched)
        self.assertEqual("AWAITING_GOAL_APPROVAL", current["status"])
        self.assertIn("Keep C1's python3 -m unittest check exact", seen_guidance[-1])

    def test_the_persons_approval_of_the_corrected_plan_starts_a_new_round(self):
        # A live run: the corrected plan was approved, then the tool boundary refused one of its commands
        # before the build; that reopen could not correct the plan because the round still looked spent.
        current = state()
        lifecycle.install_draft(current, draft(defect()), origin="revise_plan")
        self.assertTrue(plan_defects.settled_this_round(current))
        current["user_events"].append({"kind": "goal_approval", "actor": "user_cli"})
        self.assertFalse(plan_defects.settled_this_round(current))
        current["user_events"].append({"kind": "permission_answer", "actor": "user_cli"})
        self.assertFalse(plan_defects.settled_this_round(current))

    def test_a_rejected_assumption_obligation_stays_the_persons(self):
        current = state()
        current["deferred_obligations"] = [{"id": "P1", "status": "open"}]
        lifecycle.install_draft(current, draft(defect()), origin="planner_draft")
        lifecycle.human.evaluate(current)
        self.assertEqual(["P1"], [q["id"] for q in current["pending_questions"]])

    def test_a_plan_defect_question_is_a_known_kind_to_the_resolver(self):
        plan = draft(defect())
        self.assertTrue(resolver._validate_body(plan))
        plan["open_blocking_questions"][0]["kind"] = "plan_problem"
        self.assertFalse(resolver._validate_body(plan))

    def test_contract_and_existing_test_reconciliation_questions_route_to_planner_not_person(self):
        # #4498: PD6 (unrequested runner-option forwarding breaking an existing test) and PD7 (listing only
        # a requested assertion update in supersedes/affected_paths/permission_boundaries) must never reach
        # the person as plan-decision questions, and plan_defects.correction preserves why + brief/test guidance.
        pd6_decision = {
            "id": "PD6",
            "question": (
                "How will M1 and C1 handle tests/test_arena.py::test_worker_option_refusals_precede_child_launch, "
                "which asserts that --max-stage-seconds=900 is refused?"
            ),
            "why": "tests/test_arena.py:428 asserts --max-stage-seconds=900 is refused as an unsupported option.",
            "options": [
                "Drop --max-stage-seconds forwarding so tests/test_arena.py::test_worker_option_refusals_precede_child_launch stays passing",
                "Keep forwarding and list tests/test_arena.py::test_worker_option_refusals_precede_child_launch in supersedes",
            ],
            "proposed_default": "Drop --max-stage-seconds forwarding so tests/test_arena.py::test_worker_option_refusals_precede_child_launch stays passing",
            "kind": "decision",
            "category": "behavior",
            "delegable": False,
            "convention_ref": "",
        }
        current = state()
        with self.assertRaisesRegex(ValueError, "Question PD6 asks the person how to reconcile"):
            lifecycle.install_draft(current, draft(pd6_decision), origin="finalize_plan")

        pd7_decision = {
            "id": "PD7",
            "question": "Should the sweep test be added to supersedes and permission_boundaries?",
            "why": "The note format changed per Q3.",
            "options": [
                "Add the test to supersedes, deliverables and affected_paths",
                "Leave the sweep note unchanged",
            ],
            "proposed_default": "Add the test to supersedes, deliverables and affected_paths",
            "kind": "decision",
            "category": "behavior",
            "delegable": False,
            "convention_ref": "",
        }
        with self.assertRaisesRegex(ValueError, "Question PD7 asks the person how to reconcile"):
            lifecycle.install_draft(current, draft(pd7_decision), origin="finalize_plan")

        # As plan_defect (even with category="behavior" and >=2 options), it settles to the Planner with `why`
        # and brief/test guidance intact, and stalls to PAUSED_PLANNING_STALLED after MAX_DEFECT_ROUNDS rather
        # than converting to a human decision.
        pd6_defect = {**pd6_decision, "kind": "plan_defect"}
        pd7_defect = {**pd7_decision, "kind": "plan_defect"}
        lifecycle.install_draft(current, draft(pd6_defect, pd7_defect), origin="finalize_plan")
        self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
        settled = corrections(current)
        self.assertEqual(["PD6", "PD7"], [row["question_id"] for row in settled])
        self.assertIn("tests/test_arena.py:428 asserts --max-stage-seconds=900 is refused", settled[0]["text"])
        self.assertIn("Drop any unrequested addition that breaks an existing test", settled[0]["text"])
        self.assertIn("list only that test in supersedes", settled[0]["text"])
        self.assertEqual(["goal_contract"], settled[1]["plan_parts"])

        lifecycle.install_draft(current, draft({**pd6_defect, "id": "PD8"}), origin="finalize_plan")
        self.assertEqual(("RUNNING", 2), (current["status"], plan_defects.settled_rounds(current)))
        lifecycle.install_draft(current, draft({**pd6_defect, "id": "PD9"}), origin="finalize_plan")
        self.assertEqual("PAUSED_PLANNING_STALLED", current["status"])
        self.assertEqual([], current["pending_questions"])


class FinalReviewTests(EpisodeCase):
    def test_the_final_plan_review_returns_a_plan_defect_to_the_planner(self):
        # The reported case: the Plan Reviewer's final report asked the person about the plan's own criterion.
        self.apply("requirements_gather", requirements([]))
        self.apply("draft_plan", discovery(body()))
        self.apply("review_plan", {"summary": "Review", "concerns": []})
        final = draft(defect())
        final["initial_task"] = copy.deepcopy(NO_TASK)
        self.apply(
            "finalize_plan",
            {
                "contract": final,
                "summary": "C1 cannot run as written",
                "decisions": [],
                "contract_changes": [],
                "requirement_trace": [],
            },
        )
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.assertEqual("none", lifecycle.human.evaluate(self.state))
        self.assertTrue(self.state["planning"]["internal_answer_restart"])
        self.assertEqual(["P1"], [e["question_id"] for e in corrections(self.state)])


if __name__ == "__main__":
    unittest.main()
