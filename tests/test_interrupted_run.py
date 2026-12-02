"""A run whose own process was stopped is AutoCode's to continue (#4358)."""

from __future__ import annotations

import unittest

import autocode_interrupted_run as interrupted
import autocode_stop_explanations as stop_explanations

HOST = [phrase for phrase, _ in stop_explanations.HOST_CAUSES]


class SettleTests(unittest.TestCase):
    def test_a_plain_resume_of_an_interrupted_run_is_a_continue(self):
        for status in sorted(interrupted.INTERRUPTED):
            for action in (None, "--resume-paused"):
                with self.subTest(status=status, action=action):
                    need = {"kind": "resume", "reason": "Controller ended; saved work is retained."}
                    if action:
                        need["action"] = action
                    settled = interrupted.settle({"status": status, "stop_reason": need["reason"]}, need, HOST)
                    self.assertEqual(
                        {"kind": "continue", "action": "--resume-paused", "reason": need["reason"]}, settled
                    )

    def test_a_resume_that_names_more_stays_as_it_was(self):
        state = {"status": "PAUSED_CONTROLLER_EXIT", "stop_reason": "Controller ended"}
        for need in (
            {
                "kind": "resume",
                "reason": "x",
                "abandon_stage": "001/builder-01",
                "action": "--abandon-stage 001/builder-01 then --resume-paused",
            },
            {"kind": "resume", "reason": "x", "resume_unavailable": "a builder still runs"},
            {"kind": "resume", "reason": "x", "new_run_required": True},
            {"kind": "resume", "reason": "x", "action": "--resume-paused --retry-failed-stage"},
            {"kind": "answer", "reason": "x"},
        ):
            with self.subTest(need=need):
                self.assertIs(need, interrupted.settle(state, need, HOST))

    def test_other_pauses_and_a_host_refusal_stay_the_persons(self):
        need = {"kind": "resume", "reason": "x"}
        for status in ("PAUSED_REQUESTED", "PAUSED_COST_LIMIT", "PAUSED_TIME_LIMIT", "PAUSED_UNCERTAIN_STAGE"):
            with self.subTest(status=status):
                self.assertIs(need, interrupted.settle({"status": status}, need, HOST))
        refused = {"status": "PAUSED_PROCESS_CLEANUP", "stop_reason": f"Provider session {HOST[0]} here"}
        self.assertIs(need, interrupted.settle(refused, need, HOST))


if __name__ == "__main__":
    unittest.main()
