"""#2605: which stopped workflow jobs AutoCode retries itself on a longer stage deadline."""

import unittest

import autocode_job_deadline as job_deadline
import autocode_quota_route as quota_route


def state(stage_seconds=900, max_seconds=5000, active=100, events=()):
    return {
        "settings": {"limits": {"stage_timeout_seconds": stage_seconds, "max_seconds": max_seconds}},
        "active_seconds": active,
        "user_events": list(events),
    }


FAILURE = {"kind": "timeout", "stage": "investigate_bug", "attempt_id": "001/investigator-01"}
RECOVERY = {"timeout_kind": "stage", "attempt_id": "001/investigator-01"}


def extended(stage="investigate_bug"):
    return {"kind": job_deadline.EVENT, "stage": stage}


class PlanTests(unittest.TestCase):
    def plan(self, run=None, failure=FAILURE, recovery=RECOVERY, abandoned=False):
        return job_deadline.plan(state() if run is None else run, failure, recovery, abandoned=abandoned)

    def test_a_hard_stage_deadline_doubles_on_the_same_route(self):
        self.assertEqual({"from": 900, "to": 1800, "extension": 1, "of": 2}, self.plan())

    def test_the_extension_never_passes_the_runs_remaining_time(self):
        self.assertEqual(1200, self.plan(state(max_seconds=1300, active=100))["to"])
        self.assertIsNone(self.plan(state(max_seconds=1000, active=100)))
        self.assertEqual(1800, self.plan(state(max_seconds=None))["to"])

    def test_each_job_has_two_extensions_in_a_run(self):
        self.assertEqual(2, self.plan(state(events=[extended()]))["extension"])
        self.assertIsNone(self.plan(state(events=[extended(), extended()])))
        self.assertEqual(1, self.plan(state(events=[extended("review_change")] * 2))["extension"])
        self.assertEqual(1, job_deadline.used(state(events=[extended(), {"kind": "other"}, "bad"]), "investigate_bug"))

    def test_other_stops_are_not_settled_here(self):
        for failure, recovery, abandoned in (
            (dict(FAILURE, kind="exit"), RECOVERY, False),
            (FAILURE, dict(RECOVERY, timeout_kind="idle"), False),
            (FAILURE, dict(RECOVERY, attempt_id="other"), False),
            (FAILURE, RECOVERY, True),
        ):
            with self.subTest(failure=failure, recovery=recovery, abandoned=abandoned):
                self.assertIsNone(self.plan(failure=failure, recovery=recovery, abandoned=abandoned))

    def test_an_unset_or_invalid_deadline_is_left_alone(self):
        for seconds in (None, 0, -5, 900.0, True):
            with self.subTest(seconds=seconds):
                self.assertIsNone(self.plan(state(stage_seconds=seconds)))

    def test_a_retry_on_an_extended_deadline_doubles_its_own_deadline(self):
        # #2823: the run's limit stays 900; the stopped retry ran on 1800, so the next one gets 3600.
        run = state(events=[extended()])
        self.assertEqual(
            {"from": 1800, "to": 3600, "extension": 2, "of": 2},
            job_deadline.plan(run, FAILURE, RECOVERY, abandoned=False, deadline=1800),
        )
        self.assertIsNone(job_deadline.plan(run, FAILURE, RECOVERY, abandoned=False, deadline=0))

    def test_the_reason_names_both_deadlines_and_the_bound(self):
        text = job_deadline.reason("Investigator", {"from": 900, "to": 1800, "extension": 1, "of": 2})
        self.assertIn("900-second", text)
        self.assertIn("1800-second", text)
        self.assertIn("extension 1 of 2", text)
        self.assertIn("same model", text)

    def test_an_exhausted_job_is_told_its_retry_is_all_that_is_left(self):
        self.assertIn("on 2 longer deadlines on the same model", job_deadline.exhausted("Investigator", 2))
        self.assertIn("on 1 longer deadline on", job_deadline.exhausted("Investigator", 1))

    def test_planning_report_fault_investigation_does_not_double_its_deadline(self):
        """#4413: planning-stage report-fault Investigator runs on a bounded timeout without doubling."""
        run = state()
        run["stuck_investigation"] = {
            "identity": "requirements_gather:PAUSED_INVALID_OUTPUT",
            "stage": "requirements_gather",
            "status": "PAUSED_INVALID_OUTPUT",
            "reason": "missing field",
        }
        stuck_failure = {**FAILURE, "stage": "investigate_stuck"}
        self.assertTrue(job_deadline.is_planning_report_fault_investigation(run, "investigate_stuck"))
        self.assertIsNone(job_deadline.plan(run, stuck_failure, RECOVERY, abandoned=False))
        # Non-planning (builder) investigation keeps normal deadline extension.
        run["stuck_investigation"]["stage"] = "builder"
        self.assertFalse(job_deadline.is_planning_report_fault_investigation(run, "investigate_stuck"))
        self.assertIsNotNone(job_deadline.plan(run, stuck_failure, RECOVERY, abandoned=False))


class LaunchLimitTests(unittest.TestCase):
    """#2823: an extended deadline belongs to the stopped job's authorized retry, never to the run."""

    def run_state(self, **authorization):
        return {
            "job_failure": {
                "stage": "investigate_stuck",
                "job_retry_token": "jr:1",
                "retry_stage_timeout_seconds": 480,
            },
            "job_retry_authorization": {
                "token": "jr:1",
                "stage": "investigate_stuck",
                "consumed": False,
                **authorization,
            },
        }

    def test_the_authorized_retry_runs_on_its_own_deadline(self):
        self.assertEqual(480, job_deadline.launch_limit(self.run_state(), "investigate_stuck", 120))

    def test_every_other_launch_keeps_the_runs_limit(self):
        run = self.run_state()
        for stage, kwargs in (("draft_plan", {}), ("builder", {}), ("investigate_stuck", {"report_only": True})):
            with self.subTest(stage=stage, **kwargs):
                self.assertEqual(120, job_deadline.launch_limit(run, stage, 120, **kwargs))
        for authorization in ({"consumed": True}, {"token": "jr:old"}, {"stage": "review_change"}):
            with self.subTest(authorization=authorization):
                self.assertEqual(
                    120, job_deadline.launch_limit(self.run_state(**authorization), "investigate_stuck", 120)
                )
        self.assertEqual(120, job_deadline.launch_limit({}, "investigate_stuck", 120))
        unsaved = self.run_state()
        unsaved["job_failure"].pop("retry_stage_timeout_seconds")
        self.assertEqual(120, job_deadline.launch_limit(unsaved, "investigate_stuck", 120))


class DeadlineStopTests(unittest.TestCase):
    def test_a_stage_deadline_is_never_a_model_stop(self):
        stop = {"kind": "timeout", "timeout_kind": "stage"}
        self.assertTrue(quota_route.deadline_stop(stop))
        self.assertIsNone(quota_route.job_stop_status(stop))
        # A failure saved with its model question before #2605 keeps it.
        saved = dict(stop, pause_status=quota_route.TIMEOUT_STATUS)
        self.assertEqual(quota_route.TIMEOUT_STATUS, quota_route.job_stop_status(saved))

    def test_other_limits_and_older_timeouts_keep_their_model_question(self):
        for stop in ({"kind": "timeout", "timeout_kind": "progress"}, {"kind": "timeout"}):
            with self.subTest(stop=stop):
                self.assertFalse(quota_route.deadline_stop(stop))
                self.assertEqual(quota_route.TIMEOUT_STATUS, quota_route.job_stop_status(stop))
        self.assertFalse(quota_route.deadline_stop({"kind": "exit", "timeout_kind": "stage"}))


if __name__ == "__main__":
    unittest.main()


class ReachedDeadlineTests(unittest.TestCase):
    """#4422: a stop at the hard limit finished on another path (a cleanup pause) is still the deadline's."""

    def record(self, **fields):
        return {"stage_timeout_seconds": 3600, "duration_seconds": 3593.9, "exit_code": -15, **fields}

    def test_a_signalled_stop_at_the_whole_limit_is_marked_a_deadline_stop(self):
        # The live run: two Tester attempts ended at 3593.9 s and 3598.2 s of 3600 on signal -15,
        # were recorded as "exit -15 without a terminal report" and retried on the same hour.
        for duration in (3593.9, 3598.2, 3570.0, 3700.0):
            record = self.record(duration_seconds=duration)
            with self.subTest(duration=duration):
                self.assertTrue(job_deadline.mark_deadline(record))
                self.assertEqual(
                    (True, "stage", "duration"),
                    (record["timed_out"], record["timeout_kind"], record["timeout_evidence"]),
                )
                self.assertIn("3600-second hard runtime limit", record["timeout_reason"])

    def test_a_stop_that_ended_its_limit_early_or_on_its_own_is_left_as_it_was(self):
        for fields in (
            {"duration_seconds": 3500.0},  # stopped well before the limit
            {"exit_code": 1},  # the provider exited by itself
            {"exit_code": 0},
            {"stage_timeout_seconds": 0},  # no limit
            {"stage_timeout_seconds": None},
            {"duration_seconds": None},
            {"abandoned": True},  # a person set it aside
            {"timed_out": True, "timeout_kind": "idle"},  # already recorded as its own limit's stop
        ):
            record = self.record(**fields)
            before = dict(record)
            with self.subTest(fields=fields):
                self.assertFalse(job_deadline.mark_deadline(record))
                self.assertEqual(before, record)

    def test_a_missing_exit_code_counts_as_a_signalled_stop(self):
        self.assertTrue(job_deadline.reached_deadline(self.record(exit_code=None)))

    def test_a_marked_stop_qualifies_for_the_longer_deadline(self):
        record = self.record()
        job_deadline.mark_deadline(record)
        failure = {"kind": "timeout", "stage": "write_acceptance_tests", "attempt_id": "001/acceptance-tests-01"}
        recovery = {"timeout_kind": record["timeout_kind"], "attempt_id": "001/acceptance-tests-01"}
        planned = job_deadline.plan(state(stage_seconds=3600, max_seconds=43200), failure, recovery, abandoned=False)
        self.assertEqual({"from": 3600, "to": 7200, "extension": 1, "of": 2}, planned)
