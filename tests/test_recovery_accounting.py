"""The automatic-recovery budget (tools/autocode_recovery_accounting.py)."""

import copy
import unittest

import autocode_recovery_accounting as accounting


class SpentTests(unittest.TestCase):
    def test_a_run_saved_before_the_aggregate_counter_counts_its_larger_older_counter(self):
        self.assertEqual(
            2,
            accounting.spent(
                {"consecutive_timeout_recoveries": 1, "no_progress_batches": 2, "automatic_timeout_recoveries": [{}]}
            ),
        )
        self.assertEqual(0, accounting.spent({}))

    def test_unchanged_implementation_batches_are_not_recoveries(self):
        """#448: a run that never recovered paused as recovery-exhausted at its third unchanged batch.

        Every counted recovery writes the aggregate key, so its absence with no timeout history
        means none was spent; the no-progress limit, not the recovery budget, governs those batches.
        """
        self.assertEqual(0, accounting.spent({"no_progress_batches": 3}))
        self.assertEqual(0, accounting.spent({"no_progress_batches": 3, "automatic_permission_recoveries": [{}]}))
        self.assertEqual(1, accounting.spent({"no_progress_batches": 3, "consecutive_timeout_recoveries": 1}))
        self.assertEqual(2, accounting.spent({"no_progress_batches": 3, "automatic_recoveries_since_resume": 2}))

    def test_reading_writes_nothing(self):
        # An issued request binds these keys' raw values: a default written on read would make it stale.
        state = {"consecutive_timeout_recoveries": 1, "no_progress_batches": 2, "automatic_timeout_recoveries": [{}]}
        before = copy.deepcopy(state)
        accounting.spent(state)
        accounting.consecutive_timeouts(state)
        self.assertEqual(before, state)

    def test_counting_starts_from_what_a_legacy_run_spent(self):
        state = {"consecutive_timeout_recoveries": 2}
        accounting.count(state)
        self.assertEqual(3, state["automatic_recoveries_since_resume"])
        accounting.count(state)
        self.assertEqual(4, accounting.spent(state))


class GrantTests(unittest.TestCase):
    def test_a_grant_lowers_the_count_resets_the_timeout_run_and_keeps_a_receipt(self):
        state = {"automatic_recoveries_since_resume": 3, "consecutive_timeout_recoveries": 2}
        self.assertEqual(1, accounting.record_grant(state, 2, "req-1", 3))
        self.assertEqual(1, accounting.spent(state))
        self.assertEqual(0, accounting.consecutive_timeouts(state))
        receipt = state["recovery_grants"][-1]
        self.assertEqual(
            {
                "actor": "user_cli",
                "amount": 2,
                "request_id": "req-1",
                "previous_count": 3,
                "remaining_count": 1,
                "remaining_allowed": 2,
            },
            {key: value for key, value in receipt.items() if key != "at"},
        )

    def test_a_grant_larger_than_the_count_adds_bonus_recoveries_until_next_saved_checkpoint(self):
        state = {"automatic_recoveries_since_resume": 3, "stages": []}
        self.assertEqual(0, accounting.record_grant(state, 5, None, 3))
        self.assertEqual(0, accounting.spent(state))
        self.assertEqual(2, accounting.granted_bonus(state))
        self.assertEqual(5, accounting.effective_maximum(state, 3))
        self.assertEqual(5, state["recovery_grants"][-1]["remaining_allowed"])
        # An internal investigation stage does not clear the bonus or the recovery streak.
        state["stages"].append(
            {
                "stage": "investigate_stuck",
                "exit_code": 0,
                "output": "inv.json",
                "events": "inv.jsonl",
                "schema": "inv.schema.json",
                "finished_at": "2026-12-02T00:00:00+00:00",
            }
        )
        self.assertEqual(2, accounting.granted_bonus(state))
        # A real saved stage checkpoint retires the episode's bonus.
        state["stages"].append(
            {
                "stage": "builder",
                "exit_code": 0,
                "output": "b.json",
                "events": "b.jsonl",
                "schema": "b.schema.json",
                "finished_at": "2026-12-02T00:05:00+00:00",
            }
        )
        self.assertEqual(0, accounting.granted_bonus(state))

    def test_a_grant_when_spent_is_zero_still_adds_usable_recoveries(self):
        import autocode_recovery_limits as recovery_limits

        state = {"automatic_recoveries_since_resume": 0, "consecutive_timeout_recoveries": 0, "stages": []}
        self.assertEqual(0, accounting.record_grant(state, 2, None, 0))
        self.assertEqual(5, state["recovery_grants"][-1]["remaining_allowed"])
        self.assertEqual(5, accounting.effective_maximum(state, 3))
        self.assertFalse(recovery_limits.allowance_spent(state, 4, 3))
        self.assertTrue(recovery_limits.allowance_spent(state, 5, 3))


class StageSavedTests(unittest.TestCase):
    def test_a_saved_stage_ends_the_timeout_run_but_not_the_budget(self):
        state = {"automatic_recoveries_since_resume": 2, "consecutive_timeout_recoveries": 2}
        accounting.stage_saved(state)
        self.assertEqual((2, 0), (accounting.spent(state), accounting.consecutive_timeouts(state)))

    def test_internal_recovery_stages_do_not_wipe_recovery_streak(self):
        for stage in ("investigate_stuck", "resolve_repair", "diagnose"):
            with self.subTest(stage=stage):
                state = {
                    "automatic_recoveries_since_resume": 3,
                    "consecutive_timeout_recoveries": 3,
                    "stages": [
                        {
                            "stage": stage,
                            "exit_code": 0,
                            "output": "out.json",
                            "events": "ev.jsonl",
                            "schema": "s.json",
                            "finished_at": "2026-12-02T00:00:00+00:00",
                        }
                    ],
                }
                accounting.stage_saved(state)
                self.assertEqual(3, accounting.spent(state))
                self.assertEqual(3, accounting.consecutive_timeouts(state))
                # Report-only repairs of internal recovery stages also do not wipe the streak.
                state["stages"][0]["stage"] = f"{stage}_report_repair"
                state["stages"][0]["original_stage"] = stage
                accounting.stage_saved(state)
                self.assertEqual(3, accounting.spent(state))
                self.assertEqual(3, accounting.consecutive_timeouts(state))


if __name__ == "__main__":
    unittest.main()
