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

    def test_lost_background_drive_and_external_signal_stops_are_settled_for_autocode(self):
        import tempfile
        from pathlib import Path

        import autocode_agent_background as background
        import autocode_pause_category as pause_category
        import autocode_run_view as run_view

        need = {"kind": "resume", "reason": "Capture helper returned no valid cleanup result"}
        # Without a lost background launch, PAUSED_INVALID_OUTPUT remains a model/provider stop for the person.
        self.assertIs(
            need,
            interrupted.settle({"status": "PAUSED_INVALID_OUTPUT", "stop_reason": need["reason"]}, need, HOST),
        )
        # With background_lost=True (#4426), the plain resume becomes continue with AutoCode pause category.
        settled = interrupted.settle(
            {"status": "PAUSED_INVALID_OUTPUT", "stop_reason": need["reason"]}, need, HOST, background_lost=True
        )
        self.assertEqual({"kind": "continue", "action": "--resume-paused", "reason": need["reason"]}, settled)
        self.assertEqual("autocode", pause_category.category("PAUSED_INVALID_OUTPUT", settled))
        # Person-requested pauses stay the person's even if the background wrapper died.
        for person_status in ("PAUSED_REQUESTED", "PAUSED_INTERVENTION"):
            self.assertIs(need, interrupted.settle({"status": person_status}, need, HOST, background_lost=True))
        # External signal PAUSED_INTERRUPTED (SIGTERM/SIGHUP) is also AutoCode's to continue.
        sig_state = {"status": "PAUSED_INTERRUPTED", "stop_reason": "Capture helper failed (SIGTERM)"}
        sig_settled = interrupted.settle(sig_state, need, HOST)
        self.assertEqual({"kind": "continue", "action": "--resume-paused", "reason": need["reason"]}, sig_settled)
        self.assertEqual("autocode", pause_category.category("PAUSED_INTERRUPTED", sig_settled))

        # Worktree run_dir resolves the outer workspace's lost agent-step record (#4426).
        with tempfile.TemporaryDirectory() as folder:
            outer = Path(folder).resolve()
            orig_run = outer / ".autocode" / "runs" / "20261203-agent-dead01"
            wt = outer / ".autocode" / "worktrees" / "wt-1"
            moved_run = wt / ".autocode" / "runs" / "20261203-agent-dead01"
            moved_run.mkdir(parents=True)
            background.launch(outer, orig_run, {"operation": "approve"}, ["echo"], {}, lambda *_a: 99999999)
            self.assertTrue(background.lost(wt, moved_run))
            shown = run_view.view(
                {
                    "status": "PAUSED_INVALID_OUTPUT",
                    "stop_reason": "Capture helper returned no valid cleanup result",
                    "workspace": str(wt),
                    "run_dir": str(moved_run),
                },
                run_dir=moved_run,
                workspace=wt,
            )
            self.assertEqual("autocode", shown["pause_category"])
            self.assertEqual("continue", shown["needs"]["kind"])
            self.assertEqual("--resume-paused", shown["needs"]["action"])


if __name__ == "__main__":
    unittest.main()
