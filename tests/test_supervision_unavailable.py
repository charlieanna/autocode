"""#4463: a check that supervision never admitted is the runner's failure, not the report's.

Stage-ablation run, 2026-12-02: during a host-wide stall the runner's scratch check of a Tester report failed with
"Keeper did not arm within the launch limit". The runner raised that as a failed preparation, the Resolver treated it
as a report the model had to repair, and the run ended at PAUSED_RESOLVER_OPERATIONAL with the repair allowance spent.
"""

import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_check_outcome as check_outcome
import autocode_command_supervision as commands
import autocode_supervision as supervision
import autocode_util as util
import autocode_verification_preparation as preparation
import autocode_verification_prepare_worker as prepare_worker

from .test_verification_preparation import PreparationFixture

UNARMED = supervision.LaunchLimitExpired("Keeper did not arm within the launch limit (limit 15s; keeper gone)")


class PreAdmissionRetryTests(unittest.TestCase):
    """A launch that ran nothing is tried again within the command's own deadline."""

    def run_command(self, failures, **options):
        calls = []

        def once(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) <= failures:
                raise UNARMED
            return {"exit_code": 0}

        with mock.patch.object(commands, "_run", side_effect=once), mock.patch.object(util, "sleep") as slept:
            try:
                return commands.run("true", "/", "/tmp/log", env={}, **{"timeout": 600, **options}), calls, slept
            except supervision.SupervisionError as error:
                return error, calls, slept

    def test_a_launch_supervision_never_admitted_runs_again_after_a_pause(self):
        result, calls, slept = self.run_command(2)
        self.assertEqual({"exit_code": 0}, result)
        self.assertEqual(3, len(calls))
        self.assertEqual([mock.call(5), mock.call(30)], slept.call_args_list)
        self.assertIsNone(calls[0]["deadline_monotonic"])  # the first try is the caller's own launch
        self.assertIsNotNone(calls[1]["deadline_monotonic"])  # a retry keeps the first try's deadline

    def test_a_failure_that_persists_or_has_no_time_left_raises_as_before(self):
        result, calls, _slept = self.run_command(9)
        self.assertIs(UNARMED, result)
        self.assertEqual(3, len(calls))
        result, calls, _slept = self.run_command(9, timeout=4)
        self.assertIs(UNARMED, result)
        self.assertEqual(1, len(calls))

    def test_a_native_held_launch_is_not_retried(self):
        result, calls, _slept = self.run_command(1, held_launch=object())
        self.assertIs(UNARMED, result)
        self.assertEqual(1, len(calls))


class SupervisionUnavailableTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fixture = PreparationFixture(Path(temporary.name).resolve() / "obligations")

    def test_the_worker_reports_an_unadmitted_check_instead_of_crashing(self):
        fixture = self.fixture
        argv = [
            "worker",
            "--request",
            str(fixture.request_path),
            "--request-sha256",
            util.file_hash(fixture.request_path),
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(prepare_worker, "__file__", str(fixture.worker)),
            mock.patch.object(prepare_worker.verify, "prepare_scratch_tree", side_effect=UNARMED),
        ):
            prepare_worker.main()
        answer = json.loads(Path(fixture.request["result"]).read_text())
        self.assertIn("Keeper did not arm", answer["supervision_unavailable"])
        self.assertNotIn("tree", answer)

    def test_the_runner_classifies_it_as_an_undetermined_check_not_a_failed_preparation(self):
        fixture = self.fixture
        reference = fixture.request["preparation_admission"]
        answers = {}

        def worker(command, cwd, log, **kwargs):
            request = Path(shlex.split(command)[3])
            payload = json.loads(request.read_text())
            answers["result"] = Path(payload["result"])
            util.atomic_json(
                answers["result"],
                {
                    "request_sha256": util.file_hash(request),
                    "operation": "prepare",
                    "nonce": payload["nonce"],
                    "supervision_unavailable": str(UNARMED),
                },
            )
            return {"exit_code": 0, "timed_out": False}

        with preparation.admitted(reference), mock.patch.object(preparation.commands, "run", side_effect=worker):
            with self.assertRaises(check_outcome.CheckUndetermined) as raised:
                preparation.launch("prepare", fixture.request["workspace"], fixture.out, {}, timeout=30, env={})
        self.assertEqual(check_outcome.STATUS, raised.exception.status)
        self.assertIn("did not admit it", str(raised.exception))
        self.assertTrue(raised.exception.sets_attempt_aside)


if __name__ == "__main__":
    unittest.main()
