"""Which parallel Builder member stops AutoCode settles by building the milestone serially (autocode_member_failure)."""

import tempfile
import unittest
from pathlib import Path

import autocode_member_failure as member_failure
import autocode_pause_codes as pause_codes


class MemberFailureTests(unittest.TestCase):
    def test_autocode_s_own_and_the_environment_s_stops_are_settled_the_person_s_and_budgets_are_not(self):
        for status, category in pause_codes.CODES.items():
            with self.subTest(status):
                expected = category in ("machinery", "environment") and status not in member_failure.KEPT
                self.assertEqual(expected, member_failure.applies({"status": status, "reason": "stopped"}))
        for kept in (
            "PAUSED_INTERRUPTED",
            "PAUSED_PROCESS_CLEANUP",
            "PAUSED_PROCESS_CHECK",
            "PAUSED_ORCHESTRATOR_DRIFT",
        ):
            self.assertFalse(member_failure.applies({"status": kept}))

    def test_a_stop_the_batch_already_routes_or_an_unknown_one_keeps_its_pause(self):
        settled = {"status": "PAUSED_ORCHESTRATOR_WORKER", "reason": "Builder needs a user decision"}
        self.assertTrue(member_failure.applies(settled))
        self.assertFalse(member_failure.applies({**settled, "quota_worker": {"milestone_id": "M1"}}))
        self.assertFalse(member_failure.applies({**settled, "operational_block": {"kind": "worker_evidence"}}))
        for result in ({"status": "BUILT"}, {"status": "INTERRUPTED"}, {}, None, "PAUSED_NO_PROGRESS"):
            self.assertFalse(member_failure.applies(result))

    def test_a_member_whose_own_run_queued_another_step_than_a_builder_keeps_its_pause(self):
        # Its Investigator classified the failure as the plan's or the Resolver's: a serial Builder would replay
        # the writer that classification ruled out, whatever status the worker reported.
        stopped = {"status": "PAUSED_ORCHESTRATOR_WORKER", "reason": "requires its queued controller stage"}
        for child in ({"next_stage": "builder"}, {"next_stage": None}, {}, None):
            self.assertTrue(member_failure.applies(stopped, child), child)
        for child in (
            {"next_stage": "review_completion"},
            {"next_stage": "resolve"},
            {"builder_failure_hold": {"x": 1}},
        ):
            self.assertFalse(member_failure.applies(stopped, child), child)

    def test_the_stop_and_the_partial_work_are_recorded_on_the_row(self):
        with tempfile.TemporaryDirectory() as scratch:
            row = {"milestone_id": "M2", "run_dir": scratch}
            member_failure.defer(row, {"status": "PAUSED_NO_PROGRESS", "reason": "x" * 3000}, lambda: b"diff\n")
            self.assertEqual("PAUSED_NO_PROGRESS", row["stopped"]["status"])
            self.assertEqual(2000, len(row["stopped"]["reason"]))
            self.assertEqual({"patch": str(Path(scratch) / member_failure.PATCH), "bytes": 5}, row["failed_attempt"])
            self.assertEqual(b"diff\n", (Path(scratch) / member_failure.PATCH).read_bytes())

            def broken():
                raise OSError("checkout gone")

            member_failure.defer(row, {"status": "PAUSED_NO_PROGRESS"}, broken)
            self.assertEqual({"error": "OSError: checkout gone"}, row["failed_attempt"])

    def test_a_deferred_milestone_is_read_from_its_batch_row_for_this_contract_only(self):
        row = {"milestone_id": "M2", "status": member_failure.STATUS, "stopped": {"status": "PAUSED_NO_PROGRESS"}}
        batch = {"contract_hash": "c1", "workers": [{"milestone_id": "M1", "status": "BUILT"}, row]}
        state = {"goal_contract": {"hash": "c1"}, "orchestration_history": [batch]}
        self.assertEqual((True, False), (member_failure.deferred(state, "M2"), member_failure.deferred(state, "M1")))
        self.assertFalse(member_failure.deferred({**state, "goal_contract": {"hash": "c2"}}, "M2"))
        self.assertTrue(member_failure.deferred({"goal_contract": {"hash": "c1"}, "orchestration_batch": batch}, "M2"))
        self.assertEqual(
            "Builder M2 stopped (PAUSED_NO_PROGRESS) and is built next on its own", member_failure.summary(batch)
        )
        self.assertEqual("", member_failure.summary({"workers": [batch["workers"][0]]}))


if __name__ == "__main__":
    unittest.main()
