"""The auto lane (``--auto-lane``): AutoCode picks the fast lane for a small, clear first plan, the slow lane otherwise.

Through the real CLI with the offline fixture provider: a clear request's small plan goes to approval without a Plan
Reviewer, with the combined review disclosed, and completes with one review; a request Requirements did not judge
clear is reviewed and checked by a Tester and a Completion Reviewer. The decision rules are pinned beside it.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_auto_lane as auto_lane
import autocode_fast_lane as fast_lane
import autocode_review_routing as routing
import autocode_run_modes as run_modes
import autocode_stage_decisions as stage_decisions
import autocode_taskrun as taskrun

from tests.test_agent_step import fixture_workspace
from tests.test_fast_lane import PLAN_REVIEWS, REVIEWS, draft
from tests.test_taskrun import BRIEF
from tests.test_taskrun import DEFAULT_LANE_OPTIONS as FIXTURE_OPTIONS


@unittest.skipUnless(sys.platform.startswith("linux"), "supervised provider requires supported Linux")
class AutoLaneCliTests(unittest.TestCase):
    def setUp(self):
        self.workspace, self.env = fixture_workspace(self)
        first, rest = self.env["PATH"].split(os.pathsep, 1)
        self.env["PATH"] = os.pathsep.join([first, str(Path(sys.executable).parent), rest])
        self.base = {key: value for key, value in os.environ.items() if key not in ("OPENAI_API_KEY", "CODEX_API_KEY")}

    def cli(self, *args, env=None):
        return subprocess.run(
            [*taskrun.AUTOCODE, "--workspace", str(self.workspace), *args],
            env={**self.base, **self.env, **(env or {})},
            capture_output=True,
            text=True,
            timeout=240,
        )

    def state(self):
        return json.loads((self.run_dir / "state.json").read_text())

    def view(self):
        result = self.cli("--run-dir", str(self.run_dir), "--status")
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)["view"]

    def start(self, clarity, lane=("--auto-lane",)):
        started = self.cli(
            "--brief",
            BRIEF,
            *FIXTURE_OPTIONS,
            "--in-place",
            *lane,
            env={"LIVE_FIXTURE_CLARITY": clarity},
        )
        self.assertEqual(2, started.returncode, started.stdout + started.stderr)
        self.run_dir = next((self.workspace / ".autocode/runs").iterdir())
        return self.view()

    def finish(self, shown):
        approved = self.cli(
            "--run-dir",
            str(self.run_dir),
            "--approve-goal",
            "-",
            env={"AUTOCODE_APPROVE_GOAL_TOKEN": shown["needs"]["token"]},
        )
        self.assertEqual(0, approved.returncode, approved.stdout + approved.stderr)
        done = self.cli("--run-dir", str(self.run_dir), "--no-chat")
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        state = self.state()
        self.assertEqual(("TASK_COMPLETE", "PASS"), (state["status"], state["validation"]["verdict"]))
        return [row["stage"] for row in state["stages"]]

    def test_a_small_clear_plan_takes_the_fast_lane(self):
        shown = self.start("clear")
        self.assertEqual("approve_plan", shown["needs"]["kind"], shown["needs"])
        state = self.state()
        self.assertEqual(["requirements_gather", "draft_plan"], [row["stage"] for row in state["stages"]])
        chosen = state["settings"]["auto_lane"]
        self.assertEqual(("fast", [], "small"), (chosen["lane"], chosen["reasons"], chosen["size"]))
        self.assertEqual("combined", state["settings"]["review_routing"])
        self.assertIn(routing.POLICY, state["goal_contract"]["body"]["constraints"], "disclosed in the plan")
        decisions = {row["stage"]: row for row in shown["stage_decisions"]}
        for stage in PLAN_REVIEWS:
            self.assertEqual(("skip", auto_lane.SKIP_TEXT), (decisions[stage]["decision"], decisions[stage]["reason"]))
        stages = self.finish(shown)
        self.assertEqual(["review_checkpoint"], [stage for stage in stages if stage in REVIEWS])
        self.assertFalse(set(PLAN_REVIEWS) & set(stages))
        self.assertIn("regression_proof", stages, "the regression proof still runs")

    def test_a_command_line_run_that_names_no_lane_lets_autocode_pick_it(self):
        self.start("clear", lane=())
        chosen = self.state()["settings"]["auto_lane"]
        self.assertEqual(("fast", []), (chosen["lane"], chosen["reasons"]))
        self.assertEqual(["requirements_gather", "draft_plan"], [row["stage"] for row in self.state()["stages"]])

    def test_no_auto_lane_keeps_a_small_clear_plan_on_the_slow_lane(self):
        self.start("clear", lane=("--no-auto-lane",))
        state = self.state()
        self.assertNotIn("auto_lane", state["settings"])
        self.assertEqual("separate", state["settings"]["review_routing"])
        self.assertIn("review_plan", [row["stage"] for row in state["stages"]])

    def test_a_request_not_judged_clear_takes_the_slow_lane(self):
        shown = self.start("vague")
        state = self.state()
        chosen = state["settings"]["auto_lane"]
        self.assertEqual(("slow", ["not_clear"]), (chosen["lane"], chosen["reasons"]))
        self.assertEqual("separate", state["settings"]["review_routing"])
        self.assertNotIn(routing.POLICY, state["goal_contract"]["body"].get("constraints") or [])
        self.assertIn("review_plan", [row["stage"] for row in state["stages"]])
        self.assertEqual("approve_plan", shown["needs"]["kind"], shown["needs"])


class ChooseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = {
            "task": "Rename page_count to count_pages.",
            "workspace": temp.name,
            "workflow": {"clarity": "clear", "kind": "build"},
            "settings": {
                "auto_lane": {"enabled": True, "lane": None},
                "review_routing": "separate",
                "milestone_checkpoints": {"enabled": True},
            },
        }

    def test_a_small_clear_first_draft_takes_the_fast_lane_and_switches_to_the_combined_review(self):
        decision = auto_lane.choose(self.state, draft(), "planner_draft")
        self.assertEqual(("fast", [], auto_lane.SKIP_TEXT), (decision["lane"], decision["reasons"], decision["text"]))
        self.assertIsNone(auto_lane.lane(self.state), "choose changes nothing")
        self.assertTrue(auto_lane.combined(decision))
        auto_lane.commit(self.state, decision)
        settings = self.state["settings"]
        self.assertEqual(
            ("fast", "combined", False),
            (auto_lane.lane(self.state), settings["review_routing"], settings["milestone_checkpoints"]["enabled"]),
        )
        self.assertIsNone(auto_lane.choose(self.state, draft(milestones=3), "planner_draft"), "decided once per run")

    def test_a_request_clarified_by_a_persons_answer_qualifies_for_the_fast_lane(self):
        """#4414: answering the single clarifying question refreshes clarity to 'clear' so auto_lane picks fast."""
        import autocode_workflows as workflows

        state = {
            **self.state,
            "settings": {**self.state["settings"], "adaptive_planning": True},
            "workflow": {"kind": "build", "source": "user", "then": "draft_plan"},
        }
        workflows.seal_clarity(state, {"clarity": "clear"}, open_questions=[{"id": "Q1"}])
        self.assertEqual(("vague", "vague"), (state["workflow"]["clarity"], state["workflow"]["initial_clarity"]))
        workflows.seal_clarity(state, {"clarity": "clear"}, open_questions=())
        self.assertEqual(("clear", "vague"), (state["workflow"]["clarity"], state["workflow"]["initial_clarity"]))
        decision = auto_lane.choose(state, draft(), "planner_draft")
        self.assertEqual(("fast", []), (decision["lane"], decision["reasons"]))

    def test_each_reason_keeps_the_slow_lane(self):
        def lane_for(body, **state):
            decision = auto_lane.choose({**self.state, **state}, body, "planner_draft")
            return decision["lane"], decision["reasons"]

        self.assertEqual(("slow", ["not_clear"]), lane_for(draft(), workflow={"clarity": "vague", "kind": "bugfix"}))
        for kind in ("review", "design", "discuss", None):
            with self.subTest(kind=kind):
                workflow = {"clarity": "clear", "kind": kind}
                self.assertEqual(("slow", ["not_measured_kind"]), lane_for(draft(), workflow=workflow))
        self.assertEqual(("slow", ["not_small"]), lane_for(draft(milestones=2)))
        self.assertEqual(("slow", ["not_small"]), lane_for(draft(paths=[f"f{n}.py" for n in range(5)])))
        sensitive = {**self.state["settings"], "sensitive_paths": ["*auth*"]}
        self.assertEqual(("slow", ["sensitive_paths"]), lane_for(draft(paths=["src/auth.py"]), settings=sensitive))
        budget = {**self.state["settings"], "budget_origins": {"milestone_max_seconds": "user_explicit"}}
        self.assertEqual(("slow", ["milestone_budget"]), lane_for(draft(), settings=budget))
        state = {**self.state, "settings": {**self.state["settings"]}}
        auto_lane.commit(state, auto_lane.choose(state, draft(milestones=2), "planner_draft"))
        self.assertEqual(
            ("slow", "separate", True),
            (
                auto_lane.lane(state),
                state["settings"]["review_routing"],
                state["settings"]["milestone_checkpoints"]["enabled"],
            ),
        )

    def test_a_question_a_revision_or_a_run_without_the_lane_decides_nothing(self):
        self.assertIsNone(auto_lane.choose(self.state, draft(open_blocking_questions=[{"id": "Q1"}]), "planner_draft"))
        self.assertIsNone(auto_lane.choose(self.state, draft(), "revise_plan"))
        self.assertIsNone(auto_lane.choose(self.state, draft(), "user_cli_edit"))
        self.assertIsNone(auto_lane.choose({**self.state, "settings": {}}, draft(), "planner_draft"))
        auto_lane.commit(self.state, None)
        self.assertIsNone(auto_lane.lane(self.state))

    def test_a_plan_approved_undecided_keeps_the_slow_lane(self):
        auto_lane.settle_at_approval(self.state)
        self.assertEqual(
            ("slow", ["not_decided"]), (auto_lane.lane(self.state), self.state["settings"]["auto_lane"]["reasons"])
        )
        self.assertEqual("separate", self.state["settings"]["review_routing"])
        plain = {"settings": {}}
        auto_lane.settle_at_approval(plain)
        self.assertEqual({"settings": {}}, plain)

    def test_the_combined_review_is_disclosed_in_the_draft_that_switches_to_it(self):
        body = routing.contract_body(self.state, draft(), combined=True)
        self.assertIn(routing.POLICY, body["constraints"])
        self.assertNotIn("constraints", routing.contract_body(self.state, draft()))

    def test_a_follow_up_draft_on_a_fast_run_is_reviewed_unless_it_qualifies_too(self):
        queued = []
        state = {
            **self.state,
            "next_stage": "review_plan",
            "planning": {},
            "settings": {
                "auto_lane": {"enabled": True, "lane": "fast"},
                "joint_planning": True,
                "adaptive_planning": True,
                "review_routing": "combined",
            },
        }
        state["goal_contract"] = {"task_id": "t", "revision": 1, "body": draft(milestones=3)}
        decision = fast_lane.after_draft(state, "draft_plan", {}, queue=lambda *a, **k: queued.append(a))
        self.assertEqual((False, ["not_small"]), (decision["skip_plan_review"], decision["reasons"]))
        self.assertEqual([], queued)
        self.assertFalse(auto_lane.skips_plan_review(state, draft(milestones=3)))
        self.assertTrue(auto_lane.skips_plan_review(state, draft()))
        state["settings"]["auto_lane"]["lane"] = "slow"
        self.assertIsNone(fast_lane.after_draft(state, "draft_plan", {}, queue=lambda *a, **k: queued.append(a)))

    def test_auto_lane_synchronizes_skip_plan_review_and_text_when_strict_source_trace_requires_plan_reviewer(self):
        import autocode_report_check as report_check

        body = draft()
        body["acceptance_criteria"] = [
            {"id": "C1", "criterion": "renamed", "sources": [{"id": "task:0", "quote": "Rename page_count"}]},
            {"id": "C2", "criterion": "uncited"},
        ]
        state = {
            **self.state,
            "next_stage": "review_plan",
            "planning": {},
            "settings": {
                **self.state["settings"],
                "joint_planning": True,
                "adaptive_planning": True,
            },
        }
        auto_lane.commit(state, auto_lane.choose(state, body, "planner_draft"))
        self.assertEqual(auto_lane.SKIP_TEXT, state["settings"]["auto_lane"]["text"])
        state["goal_contract"] = {"task_id": "t", "revision": 1, "body": body}
        decision = fast_lane.after_draft(state, "draft_plan", {}, queue=lambda *a, **k: None)
        self.assertFalse(decision["skip_plan_review"])
        self.assertFalse(state["settings"]["auto_lane"]["skip_plan_review"])
        self.assertEqual(decision["text"], state["settings"]["auto_lane"]["text"])
        self.assertIn("auto lane: fast lane chosen (combined review), Plan Reviewer still required", decision["text"])
        self.assertIn("source_trace requires Plan Reviewer check", decision["text"])
        self.assertNotIn("went to you without a Plan Reviewer call", state["settings"]["auto_lane"]["text"])

        spec = report_check.build_spec(
            stage="draft_plan", workspace=Path(state["workspace"]), schema={"type": "object"}, state=state
        )
        self.assertTrue(spec["check_strict_source_trace"])
        src_id = spec["sources"][0]["id"]
        strict_body = draft()
        strict_body["acceptance_criteria"] = [
            {
                "id": "C1",
                "criterion": "renamed",
                "verification_method": "pytest",
                "sources": [{"source_id": src_id, "quote": "Rename page_count"}],
            },
            {"id": "C2", "criterion": "uncited", "verification_method": "pytest"},
        ]
        errs = report_check.check_report(json.dumps({"contract": strict_body}), spec=spec)
        self.assertTrue(any("Every criterion must cite its source; uncited: C2" in err for err in errs), errs)


class ConfiguredTests(unittest.TestCase):
    def test_the_flag_saves_an_undecided_lane_and_refuses_the_person_s_own_lane_or_review_choice(self):
        parser = argparse.ArgumentParser()
        auto_lane.add_argument(parser)
        self.assertIsNone(parser.parse_args([]).auto_lane)
        self.assertTrue(parser.parse_args(["--auto-lane"]).auto_lane)
        self.assertEqual({"auto_lane": {"enabled": True, "lane": None}}, auto_lane.new_run_settings({}, True))
        self.assertEqual({}, auto_lane.new_run_settings({}, False))
        for refusal, pattern in (
            ({"fast_requested": True}, "--fast-lane"),
            ({"fast_requested": False}, "--fast-lane"),
            ({"review_requested": "separate"}, "--review-routing"),
            ({"checkpoints": True}, "checkpoints"),
        ):
            with self.assertRaisesRegex(ValueError, pattern):
                auto_lane.new_run_settings({}, True, **refusal)
        with self.assertRaisesRegex(ValueError, "new-run choice"):
            auto_lane.configured({}, True, started=True)
        self.assertTrue(auto_lane.configured({"auto_lane": {"enabled": True}}, None, started=True))

    def test_a_new_run_naming_no_lane_takes_auto_unless_the_person_chose_otherwise(self):
        undecided = {"auto_lane": {"enabled": True, "lane": None}}
        self.assertEqual(undecided, auto_lane.new_run_settings({}, None))
        for choice in (
            {"fast_requested": True},
            {"fast_requested": False},
            {"review_requested": "combined"},
            {"checkpoints": True},
            {"other_mode": True},
        ):
            with self.subTest(choice=choice):
                self.assertEqual({}, auto_lane.new_run_settings({}, None, **choice), "the person's choice stays exact")
        self.assertFalse(auto_lane.configured({}, None, started=True), "a saved run without it keeps its lane")
        slow = next(mode for mode in run_modes.view()["modes"] if mode["id"] == "full")
        self.assertIn("--no-auto-lane", slow["start_args"], "the Slow lane mode names its lane")

    def test_auto_is_the_run_mode_a_client_offers_first(self):
        listed = run_modes.view()
        self.assertEqual("auto", listed["default"])
        auto = next(mode for mode in listed["modes"] if mode["id"] == "auto")
        self.assertIn("--auto-lane", auto["start_args"])
        self.assertEqual(["auto", "full", "fast"], [mode["id"] for mode in listed["modes"]][:3])

    def test_the_skipped_reviews_say_the_auto_lane_chose(self):
        state = {
            "stages": [{"stage": stage, "iteration": 1, "pid": 103} for stage in ("requirements_gather", "draft_plan")],
            "planning": {
                "adaptive": {"approved_at": fast_lane.APPROVED_AT, "challenges": 0},
                "fast_lane": {"text": auto_lane.SKIP_TEXT},
            },
        }
        reasons = {row["stage"]: row["reason"] for row in stage_decisions.view(state)}
        self.assertEqual({auto_lane.SKIP_TEXT}, {reasons[stage] for stage in PLAN_REVIEWS})


if __name__ == "__main__":
    unittest.main()
