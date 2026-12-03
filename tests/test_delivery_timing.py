"""The delivery timing record derives from saved facts under a supplied clock.

Every fixture sets its own timestamps and passes ``now`` explicitly, so the
record is checked without real waiting: waits end only at the person's matching
saved event, the wait union counts overlaps once, the stage wall union is the
``autocode_efficiency`` number, and the parts reconcile with elapsed exactly.
"""

import copy
import importlib
import unittest

import autocode_efficiency as efficiency

LAUNCH = "2026-12-01T09:00:00+00:00"


def stage(name, start, end):
    row = {"stage": name, "started_at": start, "finished_at": end}
    if end is not None:
        row["duration_seconds"] = 60
    return row


def project(state, now, done):
    return importlib.import_module("autocode_delivery_timing").project(state, now, done)


def goal_approval(token, at):
    return {"kind": "goal_approval", "actor": "user_cli", "at": at, "token": token}


def answer(question_id, at):
    return {"kind": "answer", "actor": "user_cli", "at": at, "question_id": question_id, "text": "yes"}


def feedback(at):
    return {"kind": "brief_feedback", "id": "feedback-1", "actor": "user_cli", "at": at, "text": "noted"}


class DeliveryTimingTests(unittest.TestCase):
    def test_ac2_wait_ends_at_matching_saved_event(self):
        approval = goal_approval("p1", "2026-12-01T09:11:00+00:00")
        answered = answer("q1", "2026-12-01T09:13:00+00:00")
        noted = feedback("2026-12-01T09:14:45+00:00")
        state = {
            "status": "RUNNING",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "first_plan_at": "2026-12-01T09:01:00+00:00",
                "plan_displays": {"p1": "2026-12-01T09:01:00+00:00"},
                "question_displays": {
                    "q1": "2026-12-01T09:12:00+00:00",
                    "q2": "2026-12-01T09:14:00+00:00",
                },
            },
            "user_events": [approval, answered, noted],
            "answers": {"q1": answered},
            "brief_feedback": [noted],
            "resolver": {
                "human_escalations": {
                    "req-1": {
                        "status": "consumed",
                        "issued_at": "2026-12-01T09:15:00+00:00",
                        "response": {"at": "2026-12-01T09:16:00+00:00", "actor": "user_cli"},
                    }
                }
            },
        }
        record = project(state, "2026-12-01T09:20:00+00:00", False)
        self.assertEqual(765.0, record["human_wait_seconds"])
        self.assertEqual([], record["open_waits"])

    def test_ac3_ten_minute_plan_approval_fixture_reconciles(self):
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T09:31:10+00:00",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "first_plan_at": "2026-12-01T09:01:00+00:00",
                "first_builder_at": "2026-12-01T09:11:10+00:00",
                "plan_displays": {"p1": "2026-12-01T09:01:00+00:00"},
                "question_displays": {},
            },
            "user_events": [goal_approval("p1", "2026-12-01T09:11:00+00:00")],
            "stages": [
                stage("draft_plan", "2026-12-01T09:00:10+00:00", "2026-12-01T09:01:00+00:00"),
                stage("builder", "2026-12-01T09:11:10+00:00", "2026-12-01T09:26:10+00:00"),
                stage("tester", "2026-12-01T09:26:10+00:00", "2026-12-01T09:31:10+00:00"),
            ],
        }
        record = project(state, "2026-12-01T10:31:10+00:00", True)
        self.assertEqual("2026-12-01T09:00:00+00:00", record["launched_at"])
        self.assertIsNone(record["first_question_seconds"])
        self.assertEqual(60.0, record["first_plan_seconds"])
        self.assertEqual(670.0, record["first_builder_seconds"])
        self.assertEqual(1870.0, record["verified_result_seconds"])
        self.assertEqual(1870.0, record["elapsed_seconds"])
        self.assertEqual(600.0, record["human_wait_seconds"])
        self.assertEqual(1270.0, record["active_seconds"])
        self.assertEqual(1250.0, record["stage_wall_union_seconds"])
        self.assertEqual(20.0, record["other_runner_seconds"])
        self.assertEqual(0.0, record["stage_wait_overlap_seconds"])
        self.assertTrue(record["complete"])
        self.assertEqual([], record["unknown_reasons"])
        self.assertEqual([], record["open_waits"])
        self.assertEqual(
            record["elapsed_seconds"],
            record["stage_wall_union_seconds"] + record["human_wait_seconds"] + record["other_runner_seconds"],
        )

    def test_ac4_parallel_stages_counted_once(self):
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T10:02:00+00:00",
            "interaction_timing": {
                "launched_at": "2026-12-01T10:00:00+00:00",
                "first_builder_at": "2026-12-01T10:00:00+00:00",
                "plan_displays": {},
                "question_displays": {},
            },
            "stages": [
                stage("builder", "2026-12-01T10:00:00+00:00", "2026-12-01T10:01:00+00:00"),
                stage("tester", "2026-12-01T10:00:30+00:00", "2026-12-01T10:01:30+00:00"),
            ],
        }
        record = project(state, "2026-12-01T11:02:00+00:00", True)
        self.assertEqual(90.0, record["stage_wall_union_seconds"])
        self.assertEqual(0.0, record["human_wait_seconds"])
        self.assertEqual(120.0, record["elapsed_seconds"])
        self.assertEqual(120.0, record["active_seconds"])
        self.assertEqual(30.0, record["other_runner_seconds"])
        self.assertEqual(120.0, record["verified_result_seconds"])
        self.assertTrue(record["complete"])
        self.assertEqual(
            record["elapsed_seconds"],
            record["stage_wall_union_seconds"] + record["human_wait_seconds"] + record["other_runner_seconds"],
        )

    def test_ac5_second_question_round_adds_its_wait(self):
        first_round = answer("q1", "2026-12-01T11:05:30+00:00")
        second_round = answer("q2", "2026-12-01T11:07:00+00:00")
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T11:10:00+00:00",
            "interaction_timing": {
                "launched_at": "2026-12-01T11:00:00+00:00",
                "first_question_at": "2026-12-01T11:00:30+00:00",
                "first_builder_at": "2026-12-01T11:07:00+00:00",
                "plan_displays": {},
                "question_displays": {
                    "q1": "2026-12-01T11:00:30+00:00",
                    "q2": "2026-12-01T11:06:00+00:00",
                },
            },
            "user_events": [first_round, second_round],
            "answers": {"q1": first_round, "q2": second_round},
            "stages": [
                stage("requirements_gather", "2026-12-01T11:00:05+00:00", "2026-12-01T11:00:30+00:00"),
                stage("draft_plan", "2026-12-01T11:05:30+00:00", "2026-12-01T11:06:00+00:00"),
                stage("builder", "2026-12-01T11:07:00+00:00", "2026-12-01T11:10:00+00:00"),
            ],
        }
        record = project(state, "2026-12-01T12:10:00+00:00", True)
        self.assertEqual(30.0, record["first_question_seconds"])
        self.assertEqual(360.0, record["human_wait_seconds"])
        self.assertEqual(600.0, record["elapsed_seconds"])
        self.assertEqual(240.0, record["active_seconds"])
        self.assertEqual(235.0, record["stage_wall_union_seconds"])
        self.assertEqual(5.0, record["other_runner_seconds"])
        self.assertEqual(600.0, record["verified_result_seconds"])
        self.assertTrue(record["complete"])
        self.assertEqual(
            record["elapsed_seconds"],
            record["stage_wall_union_seconds"] + record["human_wait_seconds"] + record["other_runner_seconds"],
        )

    def test_ac6_legacy_run_reports_unknown_wait(self):
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T09:31:10+00:00",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "first_plan_at": "2026-12-01T09:01:00+00:00",
            },
            "user_events": [goal_approval("p1", "2026-12-01T09:11:00+00:00")],
            "stages": [
                stage("draft_plan", "2026-12-01T09:00:10+00:00", "2026-12-01T09:01:00+00:00"),
                stage("builder", "2026-12-01T09:11:10+00:00", "2026-12-01T09:26:10+00:00"),
                stage("tester", "2026-12-01T09:26:10+00:00", "2026-12-01T09:31:10+00:00"),
            ],
        }
        record = project(state, "2026-12-01T10:31:10+00:00", True)
        self.assertIsNone(record["human_wait_seconds"])
        self.assertIsNone(record["active_seconds"])
        self.assertFalse(record["complete"])
        self.assertTrue(any("display" in str(reason).lower() for reason in record["unknown_reasons"]))
        self.assertEqual(1870.0, record["elapsed_seconds"])
        self.assertEqual(60.0, record["first_plan_seconds"])

    def test_ac7_open_wait_flagged_and_counted_to_now(self):
        state = {
            "status": "WAITING_FOR_USER",
            "interaction_timing": {
                "launched_at": "2026-12-01T12:00:00+00:00",
                "first_question_at": "2026-12-01T12:00:30+00:00",
                "plan_displays": {},
                "question_displays": {"q9": "2026-12-01T12:00:30+00:00"},
            },
            "stages": [stage("requirements_gather", "2026-12-01T12:00:05+00:00", "2026-12-01T12:00:30+00:00")],
        }
        record = project(state, "2026-12-01T12:05:00+00:00", False)
        self.assertEqual(1, len(record["open_waits"]))
        entry = record["open_waits"][0]
        self.assertEqual("question", entry["kind"])
        self.assertEqual("q9", entry["id"])
        self.assertEqual("2026-12-01T12:00:30+00:00", entry["shown_at"])
        self.assertEqual(270.0, record["human_wait_seconds"])
        self.assertEqual(300.0, record["elapsed_seconds"])
        self.assertEqual(30.0, record["active_seconds"])
        self.assertEqual(5.0, record["other_runner_seconds"])
        self.assertEqual(30.0, record["first_question_seconds"])
        self.assertIsNone(record["verified_result_seconds"])
        self.assertFalse(record["complete"])

    def test_ac12_overlapping_waits_counted_once(self):
        first = answer("q1", "2026-12-01T11:02:00+00:00")
        second = answer("q2", "2026-12-01T11:05:00+00:00")
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T11:05:30+00:00",
            "interaction_timing": {
                "launched_at": "2026-12-01T11:00:00+00:00",
                "first_question_at": "2026-12-01T11:00:30+00:00",
                "plan_displays": {},
                "question_displays": {
                    "q1": "2026-12-01T11:00:30+00:00",
                    "q2": "2026-12-01T11:00:30+00:00",
                },
            },
            "user_events": [first, second],
            "answers": {"q1": first, "q2": second},
            "stages": [stage("builder", "2026-12-01T11:05:00+00:00", "2026-12-01T11:05:30+00:00")],
        }
        record = project(state, "2026-12-01T12:05:30+00:00", True)
        self.assertEqual(30.0, record["first_question_seconds"])
        self.assertEqual(270.0, record["human_wait_seconds"])
        self.assertEqual(330.0, record["elapsed_seconds"])
        self.assertEqual(60.0, record["active_seconds"])
        self.assertEqual(30.0, record["stage_wall_union_seconds"])
        self.assertEqual(30.0, record["other_runner_seconds"])
        self.assertEqual(0.0, record["stage_wait_overlap_seconds"])
        self.assertEqual([], record["open_waits"])
        self.assertTrue(record["complete"])
        self.assertEqual(
            record["elapsed_seconds"],
            record["stage_wall_union_seconds"]
            + record["human_wait_seconds"]
            - record["stage_wait_overlap_seconds"]
            + record["other_runner_seconds"],
        )

    def test_ac13_unmatched_request_keeps_open_wait(self):
        state = {
            "status": "RUNNING",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "first_plan_at": "2026-12-01T09:01:00+00:00",
                "plan_displays": {
                    "p1": "2026-12-01T09:01:00+00:00",
                    "p2": "2026-12-01T09:05:00+00:00",
                },
                "question_displays": {},
            },
            "user_events": [goal_approval("p2", "2026-12-01T09:11:00+00:00")],
        }
        record = project(state, "2026-12-01T09:16:10+00:00", False)
        self.assertEqual(60.0, record["first_plan_seconds"])
        self.assertEqual(910.0, record["human_wait_seconds"])
        self.assertEqual(970.0, record["elapsed_seconds"])
        self.assertFalse(record["complete"])
        self.assertEqual(1, len(record["open_waits"]))
        entry = record["open_waits"][0]
        self.assertEqual("plan", entry["kind"])
        self.assertEqual("p1", entry["id"])
        self.assertEqual("2026-12-01T09:01:00+00:00", entry["shown_at"])
        self.assertEqual(["p1"], [row["id"] for row in record["open_waits"]])

    def test_ac14_stage_inside_wait_counts_overlap_once(self):
        state = {
            "status": "WAITING_FOR_USER",
            "interaction_timing": {
                "launched_at": "2026-12-01T12:00:00+00:00",
                "first_question_at": "2026-12-01T12:00:30+00:00",
                "plan_displays": {},
                "question_displays": {"q5": "2026-12-01T12:00:30+00:00"},
            },
            "stages": [stage("builder", "2026-12-01T12:01:00+00:00", "2026-12-01T12:02:00+00:00")],
        }
        record = project(state, "2026-12-01T12:05:30+00:00", False)
        self.assertEqual(300.0, record["human_wait_seconds"])
        self.assertEqual(60.0, record["stage_wall_union_seconds"])
        self.assertEqual(60.0, record["stage_wait_overlap_seconds"])
        self.assertEqual(30.0, record["other_runner_seconds"])
        self.assertEqual(330.0, record["elapsed_seconds"])
        self.assertEqual(30.0, record["active_seconds"])
        self.assertEqual(1, len(record["open_waits"]))
        self.assertEqual("question", record["open_waits"][0]["kind"])
        self.assertEqual("q5", record["open_waits"][0]["id"])
        self.assertFalse(record["complete"])
        self.assertEqual(
            record["elapsed_seconds"],
            record["stage_wall_union_seconds"]
            + record["human_wait_seconds"]
            - record["stage_wait_overlap_seconds"]
            + record["other_runner_seconds"],
        )

    def test_ac15_stage_union_is_the_efficiency_number(self):
        complete_stages = [
            stage("builder", "2026-12-01T10:00:00+00:00", "2026-12-01T10:01:00+00:00"),
            stage("tester", "2026-12-01T10:00:30+00:00", "2026-12-01T10:01:30+00:00"),
        ]
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T10:02:00+00:00",
            "interaction_timing": {
                "launched_at": "2026-12-01T10:00:00+00:00",
                "plan_displays": {},
                "question_displays": {},
            },
            "stages": [copy.deepcopy(row) for row in complete_stages],
        }
        expected = efficiency.summary(copy.deepcopy(state))["time"]["wall_union_seconds"]
        self.assertEqual(90.0, expected)
        record = project(state, "2026-12-01T11:02:00+00:00", True)
        self.assertEqual(expected, record["stage_wall_union_seconds"])
        incomplete = copy.deepcopy(state)
        incomplete["stages"][1].pop("finished_at")
        incomplete["stages"][1].pop("duration_seconds")
        expected_incomplete = efficiency.summary(copy.deepcopy(incomplete))["time"]["wall_union_seconds"]
        self.assertIsNone(expected_incomplete)
        broken = project(incomplete, "2026-12-01T11:02:00+00:00", True)
        self.assertIsNone(broken["stage_wall_union_seconds"])
        self.assertTrue(any("stage" in str(reason).lower() for reason in broken["unknown_reasons"]))
        self.assertIsNone(broken["other_runner_seconds"])
        self.assertFalse(broken["complete"])
        self.assertEqual(120.0, broken["elapsed_seconds"])
        self.assertEqual(0.0, broken["human_wait_seconds"])
        self.assertEqual(120.0, broken["active_seconds"])

    def test_ac16_backwards_wait_is_unknown_not_negative(self):
        late_answer = answer("q4", "2026-12-01T09:10:00+00:00")
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T09:20:00+00:00",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "first_question_at": "2026-12-01T09:12:00+00:00",
                "plan_displays": {},
                "question_displays": {"q4": "2026-12-01T09:12:00+00:00"},
            },
            "user_events": [late_answer],
            "answers": {"q4": late_answer},
            "stages": [stage("builder", "2026-12-01T09:00:10+00:00", "2026-12-01T09:12:00+00:00")],
        }
        record = project(state, "2026-12-01T10:20:00+00:00", True)
        self.assertIsNone(record["human_wait_seconds"])
        self.assertIsNone(record["active_seconds"])
        self.assertIsNone(record["other_runner_seconds"])
        self.assertFalse(record["complete"])
        self.assertEqual([], record["open_waits"])
        self.assertTrue(any("q4" in str(reason) for reason in record["unknown_reasons"]))
        self.assertEqual(1200.0, record["elapsed_seconds"])
        self.assertEqual(710.0, record["stage_wall_union_seconds"])


class DeliveryTimingRecordBoundaryTests(unittest.TestCase):
    """The record's own boundaries: legacy records, malformed maps and the codec."""

    def test_legacy_record_never_gains_display_maps_and_keeps_unknown_wait(self):
        import autocode_interaction_timing as timing

        state = {
            "status": "AWAITING_GOAL_APPROVAL",
            "displayed_goal": "p1",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "first_plan_at": "2026-12-01T09:01:00+00:00",
            },
            "user_events": [goal_approval("p1", "2026-12-01T09:11:00+00:00")],
        }
        before = copy.deepcopy(state)
        timing.presented(state, {"scope": "goal_approval"}, at="2026-12-01T09:02:00+00:00")
        self.assertEqual(before, state)
        record = project(state, "2026-12-01T09:20:00+00:00", False)
        self.assertIsNone(record["human_wait_seconds"])
        self.assertEqual([], record["open_waits"])
        self.assertTrue(any("display" in str(reason).lower() for reason in record["unknown_reasons"]))

    def test_malformed_display_maps_report_unknown_wait_never_zero(self):
        for plans, questions in (("corrupt", {}), ({"p1": "not-a-time"}, {}), ({}, {"q1": 7})):
            with self.subTest(plans=plans, questions=questions):
                state = {
                    "status": "RUNNING",
                    "interaction_timing": {
                        "launched_at": LAUNCH,
                        "plan_displays": plans,
                        "question_displays": questions,
                    },
                }
                record = project(state, "2026-12-01T09:20:00+00:00", False)
                self.assertIsNone(record["human_wait_seconds"])
                self.assertEqual([], record["open_waits"])
                self.assertFalse(record["complete"])

    def test_partial_display_maps_return_unchanged_without_raising(self):
        import autocode_interaction_timing as timing

        fixtures = (
            (
                "AWAITING_GOAL_APPROVAL",
                {"scope": "goal_approval"},
                {
                    "launched_at": LAUNCH,
                    "first_plan_at": "2026-12-01T09:01:00+00:00",
                    "plan_displays": {"p1": "2026-12-01T09:01:00+00:00"},
                },
            ),
            (
                "WAITING_FOR_USER",
                {"scope": "clarification", "questions": [{"id": "q1"}]},
                {
                    "launched_at": LAUNCH,
                    "first_question_at": "2026-12-01T09:12:00+00:00",
                    "question_displays": {"q1": "2026-12-01T09:12:00+00:00"},
                },
            ),
        )
        for status, public, timing_record in fixtures:
            with self.subTest(status=status):
                state = {"status": status, "displayed_goal": "p1", "interaction_timing": copy.deepcopy(timing_record)}
                before = copy.deepcopy(state)
                timing.presented(state, public, at="2026-12-01T09:13:00+00:00")
                self.assertEqual(before, state)

    def test_plan_only_record_reports_missing_question_map_as_unknown_wait(self):
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T09:31:10+00:00",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "first_plan_at": "2026-12-01T09:01:00+00:00",
                "plan_displays": {
                    "p1": "2026-12-01T09:01:00+00:00",
                    "p3": "2026-12-01T09:12:00+00:00",
                },
            },
            "user_events": [goal_approval("p1", "2026-12-01T09:11:00+00:00")],
        }
        record = project(state, "2026-12-01T10:31:10+00:00", True)
        self.assertIsNone(record["human_wait_seconds"])
        self.assertIsNone(record["active_seconds"])
        self.assertIsNone(record["stage_wait_overlap_seconds"])
        self.assertIsNone(record["other_runner_seconds"])
        self.assertFalse(record["complete"])
        self.assertTrue(
            any("question display record is missing" in str(reason) for reason in record["unknown_reasons"])
        )
        self.assertEqual(["p3"], [row["id"] for row in record["open_waits"]])
        self.assertEqual("plan", record["open_waits"][0]["kind"])

    def test_question_only_record_reports_missing_plan_map_as_unknown_wait(self):
        answered = answer("q1", "2026-12-01T11:05:30+00:00")
        state = {
            "status": "TASK_COMPLETE",
            "completed_at": "2026-12-01T11:10:00+00:00",
            "interaction_timing": {
                "launched_at": "2026-12-01T11:00:00+00:00",
                "first_question_at": "2026-12-01T11:00:30+00:00",
                "question_displays": {
                    "q1": "2026-12-01T11:00:30+00:00",
                    "q9": "2026-12-01T11:06:00+00:00",
                },
            },
            "user_events": [answered],
            "answers": {"q1": answered},
        }
        record = project(state, "2026-12-01T12:10:00+00:00", True)
        self.assertIsNone(record["human_wait_seconds"])
        self.assertIsNone(record["active_seconds"])
        self.assertIsNone(record["stage_wait_overlap_seconds"])
        self.assertIsNone(record["other_runner_seconds"])
        self.assertFalse(record["complete"])
        self.assertTrue(any("plan display record is missing" in str(reason) for reason in record["unknown_reasons"]))
        self.assertEqual(["q9"], [row["id"] for row in record["open_waits"]])
        self.assertEqual("question", record["open_waits"][0]["kind"])

    def test_display_maps_survive_the_codec_and_mark_rewrites(self):
        import autocode_interaction_timing as timing

        state = {"status": "RUNNING"}
        timing.begin(state, LAUNCH)
        self.assertEqual({}, state["interaction_timing"]["plan_displays"])
        self.assertEqual({}, state["interaction_timing"]["question_displays"])
        state["interaction_timing"]["future_field"] = {"kept": 1}
        timing.mark(state, "builder", "2026-12-01T09:11:10+00:00")
        self.assertEqual({"kept": 1}, state["interaction_timing"]["future_field"])
        state["status"] = "WAITING_FOR_USER"
        timing.presented(
            state,
            {"scope": "clarification", "questions": [{"id": "q1"}, {"id": 2}, {"text": "shapeless"}]},
            at="2026-12-01T09:12:00+00:00",
        )
        self.assertEqual({"q1": "2026-12-01T09:12:00+00:00"}, state["interaction_timing"]["question_displays"])
        self.assertEqual({}, state["interaction_timing"]["plan_displays"])
        roundtrip = timing.TimingSlice.from_state(state).to_state_value()
        self.assertEqual(state["interaction_timing"], roundtrip)

    def test_unreadable_reference_time_keeps_the_open_wait_flagged_and_unknown(self):
        state = {
            "status": "WAITING_FOR_USER",
            "interaction_timing": {
                "launched_at": LAUNCH,
                "question_displays": {"q9": "2026-12-01T09:00:30+00:00"},
            },
        }
        record = project(state, "not-a-time", False)
        self.assertIsNone(record["elapsed_seconds"])
        self.assertIsNone(record["human_wait_seconds"])
        self.assertEqual(1, len(record["open_waits"]))
        self.assertEqual("q9", record["open_waits"][0]["id"])
        self.assertFalse(record["complete"])


if __name__ == "__main__":
    unittest.main()


class DeliveryTimingUsageReportTests(unittest.TestCase):
    """`autocode usage report` reads each run's delivery timing from usage.jsonl alone (#4381)."""

    def test_time_per_delivery_counts_stops_and_never_lets_them_shorten_delivery(self):
        import json
        import tempfile
        from pathlib import Path

        import autocode_usage_report as usage_report

        def row(run, *, verified, elapsed, wait):
            return {
                "run": run,
                "evidence_provenance": "live",
                "delivery_timing": {
                    "verified_result_seconds": verified,
                    "elapsed_seconds": elapsed,
                    "human_wait_seconds": wait,
                    "active_seconds": None if elapsed is None or wait is None else elapsed - wait,
                    "first_plan_seconds": 60.0,
                    "first_builder_seconds": 70.0 + (wait or 0),
                    "complete": verified is not None and wait is not None,
                },
            }

        rows = [
            row("delivered", verified=1800.0, elapsed=1800.0, wait=600.0),
            row("stopped-early", verified=None, elapsed=120.0, wait=0.0),
            row("legacy-wait", verified=900.0, elapsed=900.0, wait=None),
            {"run": "unmeasured", "evidence_provenance": "live"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / ".autocode" / "usage.jsonl"
            ledger.parent.mkdir()
            ledger.write_text("".join(json.dumps(item) + "\n" for item in rows))
            report = usage_report.build_report(Path(tmp))
            timing = report["by_provenance"]["live"]["delivery_timing"]
            rendered = usage_report.format_report(report)
        self.assertEqual(3, timing["recorded_runs"])
        self.assertEqual(1, timing["not_recorded_runs"])
        self.assertEqual(2, timing["verified_deliveries"])
        delivered = timing["delivered"]
        self.assertEqual(2, delivered["runs"])
        # The early stop's 120 s is not a delivery time: the delivered median is over the two deliveries only.
        self.assertEqual(1350.0, delivered["verified_result_seconds"]["median"])
        # The unmeasured wait is unknown, never zero: one wait sample, one unknown, and no total.
        self.assertEqual(1, delivered["human_wait_seconds"]["count"])
        self.assertEqual(1, delivered["human_wait_seconds"]["unknown"])
        self.assertIsNone(delivered["human_wait_seconds"]["total"])
        attempts = timing["all_attempts"]
        self.assertEqual(3, attempts["runs"])
        self.assertEqual(2820.0, attempts["elapsed_seconds"]["total"])
        # Every attempt's elapsed time, the stop's included, divided by the verified deliveries.
        self.assertEqual(1410.0, timing["elapsed_seconds_per_delivery"])
        self.assertIn("Time per delivery (2 verified of 3 recorded runs; elapsed per delivery=", rendered)

    def test_no_delivery_leaves_time_per_delivery_undefined(self):
        import autocode_usage_report as usage_report

        timing = usage_report._aggregate_delivery_timing(
            [{"delivery_timing": {"verified_result_seconds": None, "elapsed_seconds": 300.0}}]
        )
        self.assertEqual(0, timing["verified_deliveries"])
        self.assertIsNone(timing["elapsed_seconds_per_delivery"])
        self.assertEqual(300.0, timing["all_attempts"]["elapsed_seconds"]["total"])
