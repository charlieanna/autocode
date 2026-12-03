"""A stage that stops repeatedly on the same source pauses for the Investigator; a person's stop is not a stall."""

import unittest

import autocode_stage_stalls as stage_stalls


def recovery(at, kind="stage"):
    return {"stage": "tester", "source_revision": "r1", "at": at, "timeout_kind": kind}


class RepeatedStopTests(unittest.TestCase):
    def test_a_stage_stopped_twice_on_the_same_source_is_repeated(self):
        state = {
            "automatic_timeout_recoveries": [
                recovery("2026-11-18T01:00:00+00:00"),
                recovery("2026-11-18T02:00:00+00:00"),
            ]
        }
        rows = stage_stalls.repeated(state, "tester", "r1")
        self.assertEqual(2, len(rows))
        self.assertTrue(stage_stalls.escapes_streak(state, rows))

    def test_a_person_stopping_the_stage_never_counts_as_it_stalling(self):
        # Stop now and Send now (#3263, #3259) end the stage through the timeout path; pressing them twice
        # must not send the run to the Investigator as if the Tester had stalled.
        state = {
            "automatic_timeout_recoveries": [
                recovery("2026-11-18T01:00:00+00:00", "person"),
                recovery("2026-11-18T02:00:00+00:00", "person"),
            ]
        }
        rows = stage_stalls.repeated(state, "tester", "r1")
        self.assertEqual([], rows)
        self.assertFalse(stage_stalls.escapes_streak(state, rows))

    def test_one_pre_session_startup_kill_is_forgiven_while_repeated_dead_starts_still_pause(self):
        startup = {
            **recovery("2026-11-18T01:00:00+00:00", "idle"),
            "stall_phase": "before_first_event",
            "changed_files": [],
        }
        mid_turn = {
            **recovery("2026-11-18T02:00:00+00:00", "idle"),
            "stall_phase": "during_reasoning_or_output",
            "changed_files": [],
        }
        state = {"automatic_timeout_recoveries": [startup, mid_turn]}
        rows = stage_stalls.repeated(state, "tester", "r1")
        self.assertEqual([mid_turn], rows)
        self.assertFalse(stage_stalls.escapes_streak(state, rows))
        # A third stall (second post-startup stall) still triggers PAUSED_REPEATED_FAILURE.
        later = {**startup, "at": "2026-11-18T03:00:00+00:00"}
        state["automatic_timeout_recoveries"].append(later)
        rows = stage_stalls.repeated(state, "tester", "r1")
        self.assertEqual([mid_turn, later], rows)
        self.assertTrue(stage_stalls.escapes_streak(state, rows))


if __name__ == "__main__":
    unittest.main()
