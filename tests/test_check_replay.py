"""The runner re-runs the Validator's checks in a clean copy before a PASS counts."""

import functools
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

import autocode_base_command as base_command
import autocode_check_replay as check_replay
import autocode_util as util
import autocode_verify as verify

from . import test_subprocess


def receipt(exit_code=0, *, timed_out=False, error="", tail=""):
    return {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "error": error,
        "tail": tail,
        "output": "/log",
        "output_sha256": "x",
        "duration_seconds": 0.1,
    }


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)
        self.record = {"output": str(self.run_dir / "sol-01.json"), "source_revision": "rev1"}

    def replay(self, checks, results):
        calls = []

        def scratch_run(workspace, run_dir, *, command, timeout):
            calls.append(command)
            return results[command]

        return check_replay.replay(checks, "/ws", self.run_dir, self.record, scratch_run), calls

    def test_every_distinct_command_is_rerun_once_and_bound_to_the_source(self):
        checks = [
            {"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:a"},
            {"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:b"},
            {"command": "python cli.py --help", "exit_code": 0, "evidence_ref": "event:c"},
        ]
        result, calls = self.replay(checks, {"pytest -q": receipt(), "python cli.py --help": receipt()})
        self.assertEqual(["pytest -q", "python cli.py --help"], calls)
        self.assertEqual(("PASS", "rev1", 3), (result["verdict"], result["source_revision"], len(result["checks"])))
        [saved_path] = (self.run_dir / "check-replay").glob("sol-01-*/replay.json")
        saved = json.loads(saved_path.read_text())
        self.assertEqual("PASS", saved["verdict"])

    def test_source_uncertainty_cannot_supply_a_passing_replay(self):
        command = "python -m pytest -q"
        contaminated = receipt()
        contaminated["source_binding_required"] = True
        with self.assertRaises(check_replay.check_outcome.CheckUndetermined) as stopped:
            self.replay([{"command": command, "exit_code": 0, "evidence_ref": "event:a"}], {command: contaminated})
        self.assertIn("source-resolution binding is missing", str(stopped.exception))
        [saved_path] = (self.run_dir / "check-replay").glob("sol-01-*/replay.json")
        saved = json.loads(saved_path.read_text())
        self.assertEqual("NOT_VERIFIED", saved["verdict"])
        self.assertEqual([command], [row["command"] for row in saved["undetermined"]])

    def test_unavailable_baseline_stops_replay_and_reports_the_missing_prerequisite(self):
        candidate = {"command": "python3 -m unittest test_app", "exit_code": 0, "evidence_ref": "event:a"}
        for command, code, error, tool in (
            ("python3 -m mypy app.py", 1, "python3: No module named mypy", "mypy"),
            ("cargo test", 127, "sh: cargo: command not found", "cargo"),
        ):
            with self.subTest(command=command):
                criterion = {"id": "AC1", "verification_method": f"[baseline exit 1] `{command}`"}
                state = {"goal_contract": {"body": {"acceptance_criteria": [criterion]}}}
                calls = []
                with self.assertRaises(check_replay.check_outcome.CheckUndetermined) as stopped:
                    check_replay.replay(
                        [candidate],
                        "/ws",
                        self.run_dir,
                        self.record,
                        lambda *a, **kw: calls.append(kw["command"]) or receipt(),
                        approved_state=state,
                        base_run=lambda *a, **kw: receipt(code, tail=error),
                    )
                saved = json.loads(Path(stopped.exception.receipt["receipt_path"]).read_text())
                self.assertEqual("NOT_VERIFIED", saved["verdict"])
                self.assertEqual([command], [row["command"] for row in saved["baseline_checks"]])
                self.assertEqual([], calls)
                self.assertEqual([], saved["checks"])
                self.assertEqual([candidate], saved["not_run"]["checks"])
                [missing] = state["missing_prerequisites"]
                self.assertEqual(
                    (tool, command, ["AC1"]), (missing["prerequisite"], missing["command"], missing["criteria"])
                )
                self.assertIn(error, saved["undetermined"][0]["reason"])

    def test_an_aborted_session_cannot_supply_the_expected_baseline_exit(self):
        command = "python3 -m unittest test_app"
        state = {"current_task": {"validation_plan": [f"[baseline exit 1] `{command}`"]}}
        aborted = {"aborted": {"exit_code": 1, "diagnostic": "session interrupted"}}
        with self.assertRaises(check_replay.check_outcome.CheckUndetermined) as stopped:
            check_replay.replay(
                [],
                "/ws",
                self.run_dir,
                self.record,
                lambda *a, **kw: self.fail("Candidate should not run"),
                approved_state=state,
                base_run=lambda *a, **kw: {**receipt(1), "results": aborted},
            )
        self.assertIn("session interrupted", stopped.exception.receipt["undetermined"][0]["reason"])
        self.assertFalse(state.get("missing_prerequisites"))

    def test_g1_a_passing_replay_still_runs_each_distinct_command_once_and_writes_a_pass_receipt(self):
        checks = [
            {"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:a"},
            {"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:b"},
            {"command": "python cli.py --help", "exit_code": 0, "evidence_ref": "event:c"},
        ]
        result, calls = self.replay(checks, {"pytest -q": receipt(), "python cli.py --help": receipt()})
        self.assertEqual(["pytest -q", "python cli.py --help"], calls)
        self.assertEqual(("PASS", "rev1"), (result["verdict"], result["source_revision"]))
        self.assertEqual([0, 0, 0], [row["reported_exit_code"] for row in result["checks"]])
        receipts = list(self.run_dir.glob("check-replay/*/replay.json"))
        self.assertEqual(1, len(receipts), "one replay call writes exactly one receipt under check-replay/")
        self.assertEqual("PASS", json.loads(receipts[0].read_text())["verdict"])

    def test_a_check_that_does_not_reproduce_rejects_the_report_and_says_why(self):
        for result, words in (
            (receipt(1, tail="AssertionError: 3 != 4"), ["exited 1", "3 != 4"]),
            (receipt(None, timed_out=True), ["timed out after 900 seconds"]),
            (receipt(None, error="no such file"), ["could not run (no such file)"]),
        ):
            with self.subTest(words=words):
                with self.assertRaises(ValueError) as rejected:
                    self.replay(
                        [{"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:a"}], {"pytest -q": result}
                    )
                message = str(rejected.exception)
                self.assertIn("`pytest -q` was reported as exit 0", message)
                for word in words:
                    self.assertIn(word, message)
                self.assertIn("clean checkout", message)

    def test_a_planned_command_that_must_fail_is_named_as_the_plans_and_the_rule_says_how(self):
        # A live repair task's validation plan named usage errors in backticks and said "check that each exits 2":
        # the replay asked the Validator to cite passing checks three times, and the run paused (2026-10-06).
        step = (
            "With NOTES_FILE set, run `python3 -m notes add` and `python3 -m notes bogus`. Check that each "
            "exits 2 with empty stdout."
        )
        state = {"current_task": {"validation_plan": ["python3 -m unittest", step]}}

        def run(workspace, out, *, command, timeout):
            return receipt(2 if "notes" in command else 0, tail="Usage: notes <command> [args]")

        with self.assertRaises(ValueError) as rejected:
            check_replay.replay(
                [{"command": "python3 -m unittest", "exit_code": 0, "evidence_ref": "event:a"}],
                "/ws",
                self.run_dir,
                self.record,
                run,
                approved_state=state,
            )
        message = str(rejected.exception)
        self.assertIsInstance(rejected.exception, check_replay.PlannedCheckFailure)
        self.assertEqual("python3 -m notes add", rejected.exception.command)
        self.assertEqual("Usage: notes <command> [args]", rejected.exception.tail.strip())
        self.assertIn("Replay summary:", message)
        self.assertNotIn("Receipt:", message)
        self.assertIn(
            "Check `python3 -m notes add` is required by the approved verification methods or the current "
            "task's validation plan (the Validator did not report it)",
            message,
        )
        self.assertIn("the plan's author (the Resolver, for a repair task) must reword that step", message)
        self.assertIn(check_replay.verification_plan.EXPECTED_FAILURE_RULE, message)
        self.assertNotIn("was reported as exit", message)

        import autocode_report_repair_queue as report_repair_queue

        repair_state = {"settings": {"report_repair": {"max_attempts": 2}}}
        valid_record = {"exit_code": 0, "source_revision": "rev1", "stage": "validator"}
        self.assertFalse(
            report_repair_queue.queue(repair_state, valid_record, rejected.exception, completed=lambda: True)
        )

        # A failing check the Validator reported keeps its own message.
        with self.assertRaises(ValueError) as reported:
            check_replay.replay(
                [{"command": "python3 -m notes add", "exit_code": 0, "evidence_ref": "event:b"}],
                "/ws",
                self.run_dir,
                self.record,
                run,
            )
        self.assertNotIsInstance(reported.exception, check_replay.PlannedCheckFailure)
        self.assertIn("was reported as exit 0", str(reported.exception))
        self.assertNotIn(check_replay.verification_plan.EXPECTED_FAILURE_RULE, str(reported.exception))
        self.assertTrue(
            report_repair_queue.queue(repair_state, valid_record, reported.exception, completed=lambda: True)
        )

    def test_an_unrelated_success_does_not_replace_the_approved_command(self):
        calls = []
        state = {"current_task": {"validation_plan": ["python3 -m unittest test_greet.py"]}}

        def run(workspace, out, *, command, timeout):
            calls.append(command)
            return receipt(1 if "unittest" in command else 0, tail="wrong greeting")

        with self.assertRaisesRegex(ValueError, "test_greet.py.*exited 1"):
            check_replay.replay(
                [{"command": "python3 -c 'print(1)'", "exit_code": 0, "evidence_ref": "event:a"}],
                "/ws",
                self.run_dir,
                self.record,
                run,
                approved_state=state,
            )
        self.assertEqual(["python3 -c 'print(1)'", "python3 -m unittest test_greet.py"], calls)


class ReplayFailureBoundaryTests(unittest.TestCase):
    setUp = ReplayTests.setUp
    replay = ReplayTests.replay

    def test_failed_check_stops_later_commands_and_acceptance_observations(self):
        for failure in (
            receipt(1),
            receipt(None, timed_out=True),
            receipt(None, error="cannot execute"),
            receipt(0, timed_out=True),
            receipt(0, error="incomplete result collection"),
            {**receipt(), "supervision": {}},
        ):
            with self.subTest(failure=failure):
                calls = []
                checks = [
                    {"command": "python -m unittest first", "exit_code": 0, "evidence_ref": "event:first"},
                    {"command": "python -m unittest later", "exit_code": 0, "evidence_ref": "event:later"},
                ]

                def run(workspace, folder, *, command, timeout):
                    calls.append(command)
                    return failure if command == checks[0]["command"] else receipt()

                with (
                    patch.object(check_replay.brief_evidence, "replay", return_value={"verdict": "PASS"}) as brief,
                    patch.object(check_replay.risk_evidence, "replay", return_value={"verdict": "PASS"}) as risk,
                    self.assertRaises(ValueError) as rejected,
                ):
                    check_replay.replay(checks, "/ws", self.run_dir, self.record, run)
                self.assertEqual([checks[0]["command"]], calls)
                brief.assert_not_called()
                risk.assert_not_called()
                saved = json.loads(ReceiptCollisionTests.cited_receipt(str(rejected.exception)).read_text())
                self.assertEqual("FAIL", saved["verdict"])
                self.assertEqual([failure["exit_code"]], [r["exit_code"] for r in saved["checks"]])
                self.assertEqual(checks[1:], saved["not_run"]["checks"])
                self.assertTrue(saved["not_run"]["brief_acceptance"])
                self.assertTrue(saved["not_run"]["risk_acceptance"])
                self.assertIsNone(saved["brief_acceptance"])
                self.assertIsNone(saved["risk_acceptance"])

    def test_passing_commands_still_reach_both_independent_acceptance_gates(self):
        checks = [{"command": "python -m unittest first", "exit_code": 0, "evidence_ref": "event:first"}]
        with (
            patch.object(check_replay.brief_evidence, "replay", return_value={"verdict": "PASS"}) as brief,
            patch.object(check_replay.risk_evidence, "replay", return_value={"verdict": "PASS"}) as risk,
        ):
            result, calls = self.replay(checks, {checks[0]["command"]: receipt()})
        self.assertEqual([checks[0]["command"]], calls)
        brief.assert_called_once()
        risk.assert_called_once()
        self.assertEqual("PASS", result["verdict"])
        self.assertNotIn("not_run", result)

    def test_required_command_failure_remains_a_plan_failure_with_no_pass_credit(self):
        calls = []
        required = ["python -m unittest required", "python -m unittest later"]

        def run(workspace, folder, *, command, timeout):
            calls.append(command)
            return receipt(1)

        with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
            check_replay.replay([], "/ws", self.run_dir, self.record, run, required_commands=required)
        self.assertEqual(required[:1], calls)
        self.assertEqual(required[0], rejected.exception.command)
        saved = json.loads(next((self.run_dir / "check-replay").glob("*/replay.json")).read_text())
        self.assertEqual("FAIL", saved["verdict"])
        self.assertEqual(required[1:], [r["command"] for r in saved["not_run"]["checks"]])

    def test_passing_commands_still_preserve_and_reject_a_failed_risk_observation(self):
        checks = [{"command": "python -m unittest first", "exit_code": 0, "evidence_ref": "event:first"}]
        risk_result = {"verdict": "FAIL", "checks": [{"error": "lifecycle observation failed"}]}
        failure = check_replay.LifecycleFailure("lifecycle observation failed", risk_result)
        with (
            patch.object(check_replay.brief_evidence, "replay", return_value={"verdict": "PASS"}),
            patch.object(check_replay.risk_evidence, "replay", side_effect=failure),
        ):
            for keep in (False, True):
                record = {**self.record, "output": f"risk-{keep}.json"}
                args = (checks, "/ws", self.run_dir, record, lambda *args, **kwargs: receipt())
                if keep:
                    result = check_replay.replay(*args, keep_lifecycle_failure=True)
                    self.assertEqual("FAIL", result["verdict"])
                else:
                    with self.assertRaises(check_replay.LifecycleFailure) as rejected:
                        check_replay.replay(*args)
                    self.assertIs(failure, rejected.exception)
                saved = json.loads(next((self.run_dir / "check-replay").glob(f"risk-{keep}-*/replay.json")).read_text())
                self.assertEqual("FAIL", saved["verdict"])
                self.assertEqual([0], [row["exit_code"] for row in saved["checks"]])
                self.assertEqual(risk_result, saved["risk_acceptance"])
                self.assertEqual({"verdict": "PASS"}, saved["brief_acceptance"])
                self.assertNotIn("not_run", saved)


class ReceiptCollisionTests(unittest.TestCase):
    """A later iteration's replay never overwrites an earlier cited receipt (issue #341).

    Stage attempt stems restart at 1 each iteration, so two Validator replays can share a
    stem; each replay call must therefore keep its own receipt and per-check-log directory.
    """

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)

    def scratch_runner(self, log_by_command, exit_by_command, calls):
        """A fake scratch runner that writes each command's log in the directory replay() gives it."""

        def scratch_run(workspace, folder, *, command, timeout):
            calls.append(command)
            folder = Path(folder)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "scratch-command.log").write_text(log_by_command[command])
            return {
                "exit_code": exit_by_command.get(command, 0),
                "timed_out": False,
                "error": "",
                "tail": log_by_command[command],
                "output": str(folder / "scratch-command.log"),
                "output_sha256": "x",
                "duration_seconds": 0.1,
            }

        return scratch_run

    @staticmethod
    def cited_receipt(message):
        return Path(message.split("Receipt: ", 1)[1].split(". Cite", 1)[0])

    def test_inv1_each_replay_call_writes_a_distinct_directory_and_earlier_receipts_keep_their_original_bytes(self):
        folders = []

        def scratch_run(workspace, folder, *, command, timeout):
            folders.append(Path(folder))
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "scratch-command.log").write_text("log-first\n" if len(folders) == 1 else "log-second\n")
            return receipt()

        first = check_replay.replay(
            [{"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:a"}],
            "/ws",
            self.run_dir,
            {"output": "iterations/001/validator-01.json", "source_revision": "first"},
            scratch_run,
        )
        after_first = {path: path.read_bytes() for path in self.run_dir.glob("check-replay/*/replay.json")}
        first_log = folders[0] / "scratch-command.log"
        self.assertEqual(1, len(after_first))
        second = check_replay.replay(
            [{"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:b"}],
            "/ws",
            self.run_dir,
            {"output": "iterations/002/validator-01.json", "source_revision": "second"},
            scratch_run,
        )
        self.assertEqual(("PASS", "first"), (first["verdict"], first["source_revision"]))
        self.assertEqual(("PASS", "second"), (second["verdict"], second["source_revision"]))
        receipts = list(self.run_dir.glob("check-replay/*/replay.json"))
        self.assertEqual(2, len(receipts), "each replay call writes its own receipt")
        self.assertEqual(
            1,
            len([path for path in receipts if path not in after_first]),
            "the second call's receipt is a different file",
        )
        for path, original in after_first.items():
            self.assertEqual(original, path.read_bytes(), "an earlier receipt keeps exactly its original bytes")
        kept = json.loads(next(iter(after_first.values())))
        self.assertEqual(("PASS", "first"), (kept["verdict"], kept["source_revision"]))
        self.assertEqual("log-first\n", first_log.read_text(), "an earlier check log keeps exactly its original bytes")

    def test_t1_a_second_iterations_validator_replay_preserves_the_first_fail_receipt_and_log(self):
        cart, checkout, shipping, tax = (
            "python3 -m unittest tests.test_cart",
            "python3 -m unittest tests.test_checkout",
            "python3 -m unittest tests.test_shipping",
            "python3 -m unittest tests.test_tax",
        )
        first_logs = {
            cart: "OK\n",
            checkout: "FAIL: test_checkout_total\nAssertionError: 120.00 != 119.99\n",
            tax: "OK\n",
        }
        second_logs = {cart: "OK\n", shipping: "OK\n", tax: "OK\n"}
        first_calls, second_calls = [], []
        with self.assertRaises(ValueError) as rejected:
            check_replay.replay(
                [
                    {"command": cart, "exit_code": 0, "evidence_ref": "event:cart"},
                    {"command": checkout, "exit_code": 0, "evidence_ref": "event:checkout"},
                    {"command": tax, "exit_code": 0, "evidence_ref": "event:tax"},
                ],
                "/ws",
                self.run_dir,
                {"output": "iterations/001/validator-01.json", "source_revision": "rev-001"},
                self.scratch_runner(first_logs, {checkout: 1}, first_calls),
            )
        cited = self.cited_receipt(str(rejected.exception))
        check_replay.replay(
            [
                {"command": cart, "exit_code": 0, "evidence_ref": "event:cart"},
                {"command": shipping, "exit_code": 0, "evidence_ref": "event:shipping"},
                {"command": tax, "exit_code": 0, "evidence_ref": "event:tax"},
            ],
            "/ws",
            self.run_dir,
            {"output": "iterations/002/validator-01.json", "source_revision": "rev-002"},
            self.scratch_runner(second_logs, {}, second_calls),
        )
        self.assertEqual([cart, checkout], first_calls)
        self.assertEqual([cart, shipping, tax], second_calls)
        first = json.loads(cited.read_text())
        self.assertEqual(("FAIL", "rev-001"), (first["verdict"], first["source_revision"]))
        self.assertEqual(checkout, first["checks"][1]["command"])
        self.assertEqual([tax], [row["command"] for row in first["not_run"]["checks"]])
        self.assertEqual(
            "FAIL: test_checkout_total\nAssertionError: 120.00 != 119.99\n",
            (cited.parent / "check-02/scratch-command.log").read_text(),
        )
        other = [path for path in self.run_dir.glob("check-replay/*/replay.json") if path != cited]
        self.assertEqual(1, len(other))
        second = json.loads(other[0].read_text())
        self.assertEqual(("PASS", "rev-002"), (second["verdict"], second["source_revision"]))
        self.assertEqual(shipping, second["checks"][1]["command"])
        self.assertEqual("OK\n", (other[0].parent / "check-02/scratch-command.log").read_text())

    def test_t2_a_second_iterations_report_repair_replay_preserves_the_first_fail_receipt_and_log(self):
        repair = "python3 repair_report.py"
        first_calls, second_calls = [], []
        with self.assertRaises(ValueError) as rejected:
            check_replay.replay(
                [{"command": repair, "exit_code": 0, "evidence_ref": "event:repair"}],
                "/ws",
                self.run_dir,
                {"output": "iterations/001/validator-report-repair-01.json", "source_revision": "rev-repair-001"},
                self.scratch_runner({repair: "repair failed\n"}, {repair: 1}, first_calls),
            )
        cited = self.cited_receipt(str(rejected.exception))
        check_replay.replay(
            [{"command": repair, "exit_code": 0, "evidence_ref": "event:repair"}],
            "/ws",
            self.run_dir,
            {"output": "iterations/002/validator-report-repair-01.json", "source_revision": "rev-repair-002"},
            self.scratch_runner({repair: "repair passed\n"}, {}, second_calls),
        )
        first = json.loads(cited.read_text())
        self.assertEqual(("FAIL", "rev-repair-001"), (first["verdict"], first["source_revision"]))
        self.assertEqual("repair failed\n", (cited.parent / "check-01/scratch-command.log").read_text())
        other = [path for path in self.run_dir.glob("check-replay/*/replay.json") if path != cited]
        self.assertEqual(1, len(other))
        second = json.loads(other[0].read_text())
        self.assertEqual(("PASS", "rev-repair-002"), (second["verdict"], second["source_revision"]))
        self.assertEqual("repair passed\n", (other[0].parent / "check-01/scratch-command.log").read_text())


class ScratchReplayTests(unittest.TestCase):
    """The real scratch runner: the clean copy is the source as it is now, and only that."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve() / "project"
        self.workspace.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", str(self.workspace), *a], check=True, capture_output=True)
        git("init", "-q")
        (self.workspace / ".gitignore").write_text("local-only.txt\n")
        (self.workspace / "app.txt").write_text("committed\n")
        git("add", ".")
        git("-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
        (self.workspace / "new.txt").write_text("delivered, uncommitted\n")
        (self.workspace / "local-only.txt").write_text("the Validator's own setup\n")
        self.run_dir = Path(temp.name) / "run"

    def replay(self, command):
        return check_replay.replay(
            [{"command": command, "exit_code": 0, "evidence_ref": "event:a"}],
            self.workspace,
            self.run_dir,
            {"output": "sol-01.json", "source_revision": "r"},
            verify.scratch_run,
            timeout=60,
        )

    def test_multiline_and_plain_commands_have_separate_runtime_contexts(self):
        # Copied venv aliases have distinct paths even when their bytes match.
        # A multiline command falls back to the task's python, while the plain
        # command binds its explicit python3. Sharing just argv[0] is unsafe.
        with (self.workspace / ".gitignore").open("a") as stream:
            stream.write(".venv/\n")
        venv.EnvBuilder(with_pip=False, symlinks=False).create(self.workspace / ".venv")
        python = self.workspace / ".venv/bin/python3"
        multiline = shlex.join([str(python), "-c", "print('multiline')\n"])
        plain = shlex.join([str(python), "-c", "print('plain')"])
        self.run_dir.mkdir()
        events = self.run_dir / "validator.events"
        events.write_text("validator command execution\n")
        record = {
            "stage": "tester",
            "events": str(events),
            "output": "validator.json",
            "task_id": "T1",
            "source_revision": util.snapshot(self.workspace)["revision"],
        }
        checks = [
            {"command": command, "exit_code": 0, "evidence_ref": "event:check"}
            for command in (multiline, multiline, plain)
        ]
        result = check_replay.replay(
            checks,
            self.workspace,
            self.run_dir,
            record,
            verify.scratch_run,
            execution_identity=verify.execution_identity,
            timeout=30,
        )
        self.assertEqual("PASS", result["verdict"])
        self.assertEqual(2, result["scheduling"]["executed_count"])
        first, duplicate, last = result["checks"]
        self.assertEqual(first["output"], duplicate["output"], "an identical command still executes once")
        self.assertEqual("multiline\n", Path(first["output"]).read_text())
        self.assertEqual("plain\n", Path(last["output"]).read_text())

    def test_later_replays_preserve_the_receipt_and_every_log_cited_by_a_rejection(self):
        variants = (
            ("iterations", "iterations/001/validator-01.json", "iterations/002/validator-01.json"),
            (
                "repairs",
                "iterations/001/validator-report-repair-01.json",
                "iterations/002/validator-report-repair-01.json",
            ),
            ("same-attempt", "iterations/001/validator-01.json", "iterations/001/validator-01.json"),
            ("fallback", None, None),
        )
        for name, first_output, second_output in variants:
            with self.subTest(name=name):
                run = self.run_dir / name
                (self.workspace / "app.txt").write_text("first source\n")
                first_record = {"source_revision": util.snapshot(self.workspace)["revision"]}
                if first_output:
                    first_record["output"] = str(run / first_output)
                checks = [
                    {"command": "printf 'original passing check\\n'", "exit_code": 0, "evidence_ref": "event:before"},
                    {"command": "printf 'original failure\\n'; exit 1", "exit_code": 0, "evidence_ref": "event:first"},
                    {"command": "printf 'unexecuted check\\n'", "exit_code": 0, "evidence_ref": "event:after"},
                ]
                with self.assertRaisesRegex(ValueError, "exited 1") as rejected:
                    check_replay.replay(checks, self.workspace, run, first_record, verify.scratch_run, timeout=30)
                cited = Path(str(rejected.exception).split("Receipt: ", 1)[1].split(". Cite", 1)[0])
                first = json.loads(cited.read_text())
                self.assertEqual("FAIL", first["verdict"])
                self.assertEqual([0, 1], [row["exit_code"] for row in first["checks"]])
                self.assertEqual(checks[2:], first["not_run"]["checks"])
                paths = [cited, *[Path(row["output"]) for row in first["checks"]]]
                original_bytes = {path: path.read_bytes() for path in paths}
                (self.workspace / "app.txt").write_text("second source\n")
                second_record = {"source_revision": util.snapshot(self.workspace)["revision"]}
                if second_output:
                    second_record["output"] = str(run / second_output)
                second = check_replay.replay(
                    [{"command": "printf 'later success\\n'", "exit_code": 0, "evidence_ref": "event:later"}],
                    self.workspace,
                    run,
                    second_record,
                    verify.scratch_run,
                    timeout=30,
                )
                self.assertEqual("PASS", second["verdict"])
                self.assertNotEqual(first["source_revision"], second["source_revision"])
                for path, contents in original_bytes.items():
                    self.assertEqual(contents, path.read_bytes(), f"Later replay overwrote {path}")
                self.assertNotIn(second["checks"][0]["output"], [row["output"] for row in first["checks"]])

    def test_successful_replays_of_one_attempt_keep_independent_logs(self):
        first = self.replay("printf 'first successful check\\n'")
        original_log = Path(first["checks"][0]["output"])
        contents = original_log.read_bytes()
        second = self.replay("printf 'second successful check\\n'")
        self.assertEqual(["PASS", "PASS"], [first["verdict"], second["verdict"]])
        self.assertEqual(first["source_revision"], second["source_revision"])
        self.assertEqual(contents, original_log.read_bytes())
        self.assertNotEqual(str(original_log), second["checks"][0]["output"])

    def test_the_copy_has_committed_and_delivered_files_but_nothing_ignored(self):
        self.assertEqual("PASS", self.replay("test -f app.txt && test -f new.txt")["verdict"])
        with self.assertRaisesRegex(ValueError, "exited 1"):
            self.replay("test -f local-only.txt")

    def test_a_check_that_runs_git_status_is_refused_before_anything_runs(self):
        # A live skeleton's check ended in a grep over git status: it passed while its files were uncommitted, and
        # failed once the program committed and merged them, which undid a correct merge (2026-10-06).
        live = (
            'sh -c \'find notes tests -type f -not -name "*.pyc" | sort; '
            "git status --short --untracked-files=all | grep -v pycache'"
        )
        for command in (live, "git -C . status --porcelain", "sh -c 'test -z \"$(git status --porcelain)\"'"):
            with self.subTest(command=command):
                with self.assertRaises(ValueError) as refused:
                    self.replay(command)
                self.assertIn("runs git status", str(refused.exception))
                self.assertIn(check_replay.WORKTREE_STATE_HINT, str(refused.exception))
        self.assertFalse(self.run_dir.exists() and any(self.run_dir.rglob("check-01")))  # refused, never run
        for command in ("git log -1 --format=%s", "sh -c 'git ls-files | grep -v status'", "test -f app.txt"):
            with self.subTest(command=command):
                self.assertEqual("PASS", self.replay(command)["verdict"])
        self.assertIn("Never cite a check that runs git status", check_replay.VALIDATOR_NOTE)

    def test_file_inventory_must_exclude_git_metadata_even_when_it_is_a_file(self):
        code = (
            "from pathlib import Path; "
            "found = {p.name for p in Path('.').iterdir() if p.is_file() and p.name != 'local-only.txt'}; "
            "assert found == {'.gitignore', 'app.txt', 'new.txt'}, found"
        )
        command = shlex.join([sys.executable, "-c", code])
        original = subprocess.run([sys.executable, "-c", code], cwd=self.workspace, capture_output=True, text=True)
        self.assertEqual(0, original.returncode, original.stderr)
        with self.assertRaisesRegex(ValueError, "exited 1") as rejected:
            self.replay(command)
        self.assertIn(".git", str(rejected.exception))
        portable = code.replace("p.name != 'local-only.txt'", "p.name not in {'local-only.txt', '.git'}")
        self.assertEqual("PASS", self.replay(shlex.join([sys.executable, "-c", portable]))["verdict"])
        self.assertIn(".git may be a file or a directory", check_replay.VALIDATOR_NOTE)

    def test_a_check_reading_run_files_is_rejected_with_what_to_cite_instead(self):
        # Fix run B, 2026-09-29: a Validator re-read the regression proof from .autocode/ as its check.
        proof = self.workspace / ".autocode" / "runs" / "r" / "regression" / "proof-02" / "verification.json"
        proof.parent.mkdir(parents=True)
        proof.write_text('{"verdict": "PASS"}\n')
        with self.assertRaises(ValueError) as rejected:
            self.replay(f"cat {proof.relative_to(self.workspace)}")
        self.assertIn(check_replay.RUN_FILES_HINT, str(rejected.exception))
        with self.assertRaises(ValueError) as unrelated:
            self.replay("test -f local-only.txt")
        self.assertNotIn(check_replay.RUN_FILES_HINT, str(unrelated.exception))

    def test_documentation_command_template_is_checked_as_text_without_execution(self):
        (self.workspace / "README.md").write_text("Use python3 -m temperature VALUE UNIT\n")
        command = "python3 -c \"from pathlib import Path; assert 'python3 -m temperature VALUE UNIT' in Path('README.md').read_text()\""
        state = {
            "current_task": {
                "validation_plan": [
                    "Inspect README.md and verify the exact text `python3 -m temperature VALUE UNIT` "
                    "without invoking the metavariable template as a command."
                ]
            }
        }
        result = check_replay.replay(
            [{"command": command, "exit_code": 0, "evidence_ref": "event:a"}],
            self.workspace,
            self.run_dir,
            {"output": "sol-01.json", "source_revision": "r"},
            verify.scratch_run,
            approved_state=state,
        )
        self.assertEqual("PASS", result["verdict"])
        self.assertEqual([command], [row["command"] for row in result["checks"]])

    def test_approved_negative_cli_probes_enforce_the_declared_exit_codes(self):
        # Recorded adaptive greeting run: the Validator's assertion probe passed,
        # but plan-derived usage-error commands were incorrectly replayed as exit 0.
        (self.workspace / "greet.py").write_text(
            "import sys\n"
            "if len(sys.argv) != 2 or not sys.argv[1]:\n"
            "    print('usage: greet.py NAME', file=sys.stderr)\n"
            "    sys.exit(2)\n"
            "print('Hello, ' + sys.argv[1])\n"
        )
        state = {
            "current_task": {
                "validation_plan": [
                    "Run `python3 greet.py Alice`, `python3 greet.py`, `python3 greet.py Alice Bob`, "
                    '`python3 greet.py Zoë`, `python3 greet.py -Ada` and `python3 greet.py " "` '
                    "directly and confirm exact stdout/stderr bytes and exit codes 0/2/2/0/0/0."
                ]
            }
        }
        result = check_replay.replay(
            [{"command": "python3 greet.py Alice", "exit_code": 0, "evidence_ref": "event:a"}],
            self.workspace,
            self.run_dir,
            {"output": "sol-01.json", "source_revision": "r"},
            verify.scratch_run,
            approved_state=state,
        )
        self.assertEqual("PASS", result["verdict"])
        self.assertEqual(6, len(result["checks"]), "every planned probe still runs")
        # A broken CLI returning success for usage errors must fail the same plan.
        path = self.workspace / "greet.py"
        path.write_text(path.read_text().replace("sys.exit(2)", "sys.exit(0)"))
        with self.assertRaises(ValueError):
            check_replay.replay(
                [],
                self.workspace,
                self.run_dir,
                {"output": "broken.json", "source_revision": "broken"},
                verify.scratch_run,
                approved_state=state,
            )

    def test_a_validators_wrong_zero_exit_claim_is_still_rejected(self):
        (self.workspace / "greet.py").write_text("raise SystemExit(2)\n")
        with self.assertRaisesRegex(ValueError, "reported as exit 0.*exited 2"):
            self.replay("python3 greet.py")

    def test_an_explicit_shell_exit_cannot_bypass_the_expected_status_assertion(self):
        for actual in (2, 0):
            with self.subTest(actual=actual):
                # Inner quotes and an explicit shell exit must stay inside the assertion.
                method = f"Run `sh -c 'printf \"literal $HOME\\n\"; exit {actual}'` and confirm exit code 2."
                state = {"current_task": {"validation_plan": [method]}}
                args = (
                    [],
                    self.workspace,
                    self.run_dir,
                    {"output": f"shell-{actual}.json", "source_revision": "r"},
                    verify.scratch_run,
                )
                if actual == 2:
                    self.assertEqual("PASS", check_replay.replay(*args, approved_state=state)["verdict"])
                else:
                    with self.assertRaises(ValueError):
                        check_replay.replay(*args, approved_state=state)

    def test_a_command_naming_the_workspace_runs_against_the_copy(self):
        self.replay(f"cat {self.workspace}/new.txt && touch {self.workspace}/written-by-check.txt")
        self.assertFalse((self.workspace / "written-by-check.txt").exists(), "a replay never writes the workspace")


# A repository-wide check, as `ruff check tools/ tests/ scenarios/` was in #3160: it reports every TODO left
# in any text file and exits 1, naming the file and line.
LINT = """\
import pathlib, sys
found = [
    f"{path}:{number}: TODO left"
    for path in sorted(pathlib.Path(".").rglob("*.txt"))
    for number, line in enumerate(path.read_text().splitlines(), 1)
    if "TODO" in line
]
print("\\n".join(found) or "All checks passed!")
sys.exit(1 if found else 0)
"""


class BaseAttributionTests(unittest.TestCase):
    """#3160: a planned check that fails identically on the base revision is the base's failure."""

    COMMAND = "python3 lint.py"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve() / "project"
        self.workspace.mkdir()
        self.git("init", "-q")
        (self.workspace / "lint.py").write_text(LINT)
        self.run_dir = Path(temp.name) / "run"

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.workspace), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def base(self, legacy):
        (self.workspace / "legacy.txt").write_text(legacy)
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
        return self.git("rev-parse", "HEAD")

    def replay(self, checks=(), *, base=None, planned=True, base_run=None, **options):
        state = {"current_task": {"validation_plan": [f"`{self.COMMAND}`"] if planned else []}}
        return check_replay.replay(
            list(checks),
            self.workspace,
            self.run_dir,
            {"output": "sol-01.json", "source_revision": "r"},
            verify.scratch_run,
            timeout=60,
            approved_state=state,
            base_run=base_run or (functools.partial(base_command.run, base=base) if base else None),
            **options,
        )

    def test_a_planned_check_failing_identically_on_the_base_is_recorded_and_not_the_changes(self):
        base = self.base("TODO: an old note, already on master\n")
        (self.workspace / "feature.txt").write_text("the change: clean\n")

        result = self.replay(base=base)

        self.assertEqual("PASS", result["verdict"])
        [row] = result["checks"]
        self.assertEqual((self.COMMAND, 1, "approved-plan"), (row["command"], row["exit_code"], row["evidence_ref"]))
        attribution = row["base_attribution"]
        self.assertEqual("base", attribution["kind"])
        self.assertIn("fails identically on the base revision", attribution["reason"])
        self.assertEqual(1, attribution["base_exit_code"])
        self.assertEqual("legacy.txt:1: TODO left\n", Path(attribution["base_output"]).read_text())
        self.assertEqual(util.file_hash(Path(attribution["base_output"])), attribution["base_output_sha256"])
        saved = json.loads(Path(result["receipt_path"]).read_text())
        self.assertEqual("base", saved["checks"][0]["base_attribution"]["kind"])
        pins = check_replay.evidence_pins(result)
        self.assertEqual(attribution["base_output_sha256"], pins[attribution["base_output"]])
        self.assertNotIn("scratch", self.git("worktree", "list", "--porcelain"), "both clean copies are removed")

    def test_without_a_base_runner_the_same_failure_stays_the_changes(self):
        self.base("TODO: an old note, already on master\n")
        (self.workspace / "feature.txt").write_text("the change: clean\n")
        with self.assertRaises(check_replay.PlannedCheckFailure):
            self.replay()

    def test_a_failure_the_change_brings_or_alters_is_the_changes(self):
        for legacy, delivered, reason in (
            ("clean\n", "TODO: the change's own\n", "passes on the base revision, so the change broke it"),
            ("TODO: old\n", "TODO: the change's own\n", "its output differs"),
        ):
            with self.subTest(reason=reason):
                self.setUp()
                base = self.base(legacy)
                (self.workspace / "feature.txt").write_text(delivered)
                with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
                    self.replay(base=base)
                self.assertIn(reason, str(rejected.exception))
                [receipt_path] = self.run_dir.glob("check-replay/*/replay.json")
                saved = json.loads(receipt_path.read_text())
                self.assertEqual("FAIL", saved["verdict"])
                self.assertEqual("change", saved["checks"][0]["base_attribution"]["kind"])

    def test_a_different_exit_on_the_base_is_the_changes(self):
        base = self.base("TODO: old\n")
        (self.workspace / "lint.py").write_text(LINT.replace("sys.exit(1 if", "sys.exit(3 if"))
        with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
            self.replay(base=base)
        self.assertIn("exits 1 on the base revision, not 3", str(rejected.exception))

    def test_only_a_planned_check_is_compared_with_the_base(self):
        base = self.base("TODO: old\n")
        calls = []

        def base_run(*args, **kwargs):
            calls.append(kwargs["command"])
            return base_command.run(*args, **kwargs, base=base)

        # A Validator's own check must reproduce as reported, whatever the base does.
        with self.assertRaises(ValueError) as rejected:
            self.replay(
                [{"command": self.COMMAND, "exit_code": 0, "evidence_ref": "event:a"}], planned=False, base_run=base_run
            )
        self.assertNotIsInstance(rejected.exception, check_replay.PlannedCheckFailure)
        self.assertEqual([], calls)

    def test_a_planned_runner_check_failing_in_the_same_tests_on_the_base_is_not_the_changes(self):
        # #4599: a planned test command whose named failures the base already has cannot be
        # satisfied by any change. It is judged by those names, as the regression proof judges
        # them, not by an output that can never repeat (timings, a toolchain's wording).
        (self.workspace / "test_old.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_old(self):\n        self.fail('old')\n"
        )
        base = self.base("TODO: old\n")
        calls = []

        def base_run(*args, **kwargs):
            calls.append(kwargs["command"])
            return base_command.run(*args, **kwargs, base=base)

        # The second command is the first behind a literal env prefix, as plans write them.
        for command in ("python3 -m unittest test_old", "TEST_X=1 python3 -m unittest test_old"):
            with self.subTest(command=command):
                self.COMMAND = command
                result = self.replay(base_run=base_run)
                self.assertEqual("PASS", result["verdict"])
                [row] = result["checks"]
                self.assertEqual("base", row["base_attribution"]["kind"])
                self.assertIn("same tests", row["base_attribution"]["reason"])
        self.assertEqual(["python3 -m unittest test_old", "TEST_X=1 python3 -m unittest test_old"], calls)

        # A test that fails only on the candidate is still the change's, named in the rejection.
        (self.workspace / "test_old.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            "    def test_old(self):\n        self.fail('old')\n"
            "    def test_new(self):\n        self.fail('new')\n"
        )
        self.COMMAND = "python3 -m unittest test_old"
        with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
            self.replay(base_run=base_run)
        self.assertIn("fail only on the change", str(rejected.exception))
        self.assertIn("test_new", str(rejected.exception))

    def test_progressive_verification_keeps_every_failure_the_changes(self):
        base = self.base("TODO: old\n")
        context = {"required_checks": [{"id": "C1", "method": f"`{self.COMMAND}`"}]}
        with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
            self.replay(base=base, planned=False, progressive_context=context)
        self.assertNotIn("base revision", str(rejected.exception))

    def test_a_base_copy_that_cannot_be_prepared_leaves_the_failure_the_changes(self):
        self.base("TODO: old\n")
        with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
            self.replay(base="0" * 40)
        self.assertIn("The base revision could not be prepared to compare", str(rejected.exception))

        def paused(*args, **kwargs):
            raise util.Paused("PAUSED_VERIFICATION_UNCERTAIN", "cleanup unverified")

        with self.assertRaises(util.Paused):
            self.replay(base_run=paused)


class FailFirstStepTests(unittest.TestCase):
    """#4559: the approved plan's fail-first step, replayed on the change, is proven by the regression proof.

    A live run ended after 19 attempts on "Before production edits, run `go test ... -run '^TestX$'` and assert
    exit 1": its tests fail on the original code and pass with the change, so on the change it could only fail."""

    STEP = "Before production edits, run `python3 -m unittest test_app` and assert exit 1"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve() / "project"
        self.workspace.mkdir()
        self.run_dir = Path(temp.name) / "run"
        (self.workspace / "app.py").write_text("def double(x):\n    return x\n")
        for args in (
            ("init", "-q"),
            ("add", "."),
            ("-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base"),
        ):
            subprocess.run(["git", "-C", str(self.workspace), *args], check=True, capture_output=True)
        self.base = subprocess.run(
            ["git", "-C", str(self.workspace), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()
        (self.workspace / "app.py").write_text("def double(x):\n    return 2 * x\n")
        (self.workspace / "test_app.py").write_text(
            "import unittest\nimport app\nclass T(unittest.TestCase):\n"
            "    def test_double(self):\n        self.assertEqual(4, app.double(2))\n"
        )

    def replay(self, *steps, overlay=True):
        state = {
            "current_task": {"validation_plan": steps or (self.STEP,)},
            "regression_proof": {
                "verdict": "PASS",
                "source_revision": "r",
                "test_files": ["test_app.py"] if overlay else [],
            },
        }
        return check_replay.replay(
            [],
            self.workspace,
            self.run_dir,
            {"output": "sol-01.json", "source_revision": "r"},
            verify.scratch_run,
            timeout=60,
            approved_state=state,
            base_run=functools.partial(base_command.run, base=self.base),
        )

    def test_baseline_exit_is_observed_in_the_base_copy_with_new_tests(self):
        candidate = "[candidate exit 0] `python3 -m unittest test_app`"
        for baseline in (self.STEP, "[baseline exit 1] `python3 -m unittest test_app`"):
            with self.subTest(baseline=baseline):
                result = self.replay(baseline, candidate)
                self.assertEqual("PASS", result["verdict"])
                [row] = result["baseline_checks"]
                self.assertEqual(1, row["exit_code"])
                self.assertEqual(["test_app.T.test_double"], row["results"]["failed"])
                self.assertEqual(row["output_sha256"], check_replay.evidence_pins(result)[row["output"]])
                self.assertEqual([0], [row["exit_code"] for row in result["checks"]])

    def test_an_approved_baseline_exit_cannot_be_satisfied_by_a_different_exit_code(self):
        with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
            self.replay("[baseline exit 2] `python3 -m unittest test_app`")
        self.assertIn("expected exit 2", str(rejected.exception))
        self.assertIn("observed exit 1", str(rejected.exception))

    def test_a_missing_test_runner_cannot_supply_the_expected_failure_exit(self):
        python = shlex.quote(sys.executable)
        with self.assertRaises(check_replay.check_outcome.CheckUndetermined) as stopped:
            self.replay(
                f"[baseline exit 1] `{python} -I -S -m pytest -q test_app.py`",
                f"[candidate exit 0] `{python} -m unittest test_app`",
            )
        result = stopped.exception.receipt
        [row] = result["baseline_checks"]
        self.assertEqual(1, row["exit_code"])
        self.assertIn("No module named pytest", row["tail"])
        self.assertEqual(row["output_sha256"], check_replay.evidence_pins(result)[row["output"]])
        self.assertEqual([], result["checks"])

    def test_a_candidate_failure_cannot_satisfy_the_baseline_or_a_candidate_pass_check(self):
        (self.workspace / "app.py").write_text("def double(x):\n    return x\n")
        with self.assertRaisesRegex(check_replay.PlannedCheckFailure, "expected exit 2"):
            self.replay("[baseline exit 2] `python3 -m unittest test_app`")
        with self.assertRaises(check_replay.PlannedCheckFailure):
            self.replay(self.STEP, "[candidate exit 0] `python3 -m unittest test_app`")

    def test_candidate_nonzero_expectation_is_a_candidate_check(self):
        with self.assertRaises(check_replay.PlannedCheckFailure):
            self.replay("[candidate exit 1] `python3 -m unittest test_app`")
        with self.assertRaises(check_replay.PlannedCheckFailure):
            self.replay("On the finished code, run `python3 -m unittest test_app` and assert exit 1")

    def test_collection_error_cannot_satisfy_a_baseline_assertion(self):
        with self.assertRaisesRegex(check_replay.PlannedCheckFailure, "expected exit 1"):
            self.replay(overlay=False)


class CliTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def test_a_completed_run_shows_the_checks_the_runner_reran(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        run, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        evidence = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]["evidence"]
        replay = evidence["check_replay"]
        self.assertEqual("PASS", replay["verdict"])
        self.assertEqual(state["validation"]["source_revision"], replay["source_revision"])
        self.assertEqual([0], [row["exit_code"] for row in replay["checks"]])
        self.assertIn("greet.py", replay["checks"][0]["command"])

    def test_a_tester_whose_check_does_not_reproduce_runs_again_and_the_run_completes(self):
        # A live Tester cited `cd ../web && npm test`, which passed only from where its last command had left
        # it (2026-11-14). The report repair could only withdraw it, the blocked report went to a Builder with
        # nothing to build, and the run stopped for the person. The Tester runs again instead.
        self.env.update(AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_UNREPRODUCIBLE_CHECK="once")
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        run, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        after_build = [
            (row["stage"], bool(row.get("rejected")))
            for row in state["stages"][[row["stage"] for row in state["stages"]].index("builder") :]
            if not row.get("runner_owned")
        ]
        self.assertEqual(
            [("builder", False), ("tester", True), ("tester", False), ("review_completion", False)], after_build
        )
        refused = next(row for row in state["stages"] if row.get("rejected"))
        self.assertIn("`test -f .autocode/validator-only` was reported as exit 0", refused["rejection_reason"])
        view = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        self.assertTrue(view["done"])
        replay = view["evidence"]["check_replay"]
        self.assertEqual(("PASS", [0]), (replay["verdict"], [row["exit_code"] for row in replay["checks"]]))
        self.assertIn("greet.py", replay["checks"][0]["command"])

    def test_a_check_that_passes_only_in_the_validators_session_never_completes(self):
        self.env.update(AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_UNREPRODUCIBLE_CHECK="1")
        self.launch(["Build greeting", "--chat"], 2, answers="CLI\nyes\n")
        _, state = self.saved()
        self.assertNotEqual("TASK_COMPLETE", state["status"])
        self.assertIn(state["status"], ("PAUSED_INVALID_OUTPUT", "PAUSED_REPEATED_FAILURE"))
        self.assertIn("`test -f .autocode/validator-only` was reported as exit 0", state["stop_reason"])
        self.assertIn("exited 1", state["stop_reason"])
        run = next(self.project.glob(".autocode/runs/*"))
        public = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        self.assertFalse(public["done"])
        replays = [json.loads(path.read_text()) for path in run.glob("check-replay/*/replay.json")]
        self.assertTrue(replays, "the failed CLI replay must retain its receipt")
        for replay in replays:
            self.assertEqual("FAIL", replay["verdict"])
            self.assertEqual(["test -f .autocode/validator-only"], [r["command"] for r in replay["checks"]])
            self.assertEqual([], replay["not_run"]["checks"], "this fixture submits exactly one check")
            self.assertTrue(replay["not_run"]["brief_acceptance"])
            self.assertTrue(replay["not_run"]["risk_acceptance"])
            self.assertIsNone(replay["brief_acceptance"])
            self.assertIsNone(replay["risk_acceptance"])
        self.assertIsNone(
            (state.get("validation") or {}).get("check_replay"),
            "a validation whose check did not reproduce is never stored",
        )


if __name__ == "__main__":
    unittest.main()


class ValidatorNoteTests(unittest.TestCase):
    """A live Validator cited a check exiting 1 as a negative control inside a PASS (parallel-diamond,
    2026-09-29); every Validator request now says how to write one that exits 0."""

    def test_the_validator_is_told_and_the_builder_is_not(self):
        from units import common

        from tests.saved_diagnosis import approved_fix

        state = approved_fix()
        schemas = Path(check_replay.__file__).with_name("autocode-schemas")
        state_path = Path(state["workspace"]) / "state.json"
        validator = common.execution_request(state, "tester", state_path, schemas)
        self.assertIn(check_replay.VALIDATOR_NOTE, validator.prompt.split("\nCURRENT HANDOFF DATA\n")[0])
        self.assertIn("sh -c '! python3", check_replay.VALIDATOR_NOTE)
        self.assertIn("no .autocode/", check_replay.VALIDATOR_NOTE)
        # Scratch stays inside the workspace under .autocode/: a live run (2026-10-01) lost three
        # validator attempts to OpenCode's external_directory denial over /tmp scratch paths.
        self.assertIn("Never use /tmp", check_replay.VALIDATOR_NOTE)
        self.assertIn("INSIDE the command passed after capture's --", validator.prompt)
        self.assertIn("Do not create it with a preceding heredoc", validator.prompt)
        self.assertIn("original dependency lockfiles, supplied environments or setup inputs", validator.prompt)
        self.assertIn("does not itself impose an OS sandbox", validator.prompt)
        self.assertEqual((len(validator.prompt.encode()) + 3) // 4, validator.metrics["estimated_prompt_tokens"])
        builder = common.execution_request(state, "builder", state_path, schemas)
        self.assertNotIn(check_replay.VALIDATOR_NOTE, builder.prompt)

    def test_the_supplied_scratch_template_runs_output_writing_tests_without_touching_source(self):
        self.assertIn("native Linux", check_replay.VALIDATOR_NOTE)
        self.assertIn("read-only", check_replay.VALIDATOR_NOTE)
        template = check_replay.VALIDATOR_NOTE.split("```sh\n", 1)[1].split("\n```", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "source with spaces"
            root.mkdir()
            (root / "tests").mkdir()
            (root / "answer.py").write_text("def answer(): return 42\n")
            (root / "tests/test_output.py").write_text(
                "import unittest\nfrom pathlib import Path\nfrom answer import answer\n"
                "class OutputTests(unittest.TestCase):\n"
                " def test_answer(self):\n"
                "  scratch=Path('tests/_scratch');scratch.mkdir()\n"
                "  (scratch/'answer.txt').write_text(str(answer()))\n"
                "  self.assertEqual('42',(scratch/'answer.txt').read_text())\n"
            )
            for private in (".git", ".autocode"):
                (root / private).mkdir()
                (root / private / "private.txt").write_text("must not enter the check copy")
            original = {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file()}
            check_copy = Path(tmp) / "owned scratch" / "one-check"
            command = template.replace("CHECK_COPY", shlex.quote(str(check_copy))).replace(
                "CHECK_COMMAND", shlex.join([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"])
            )
            result = subprocess.run(["/bin/sh", "-c", command], cwd=root, text=True, capture_output=True, timeout=30)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("Ran 1 test", result.stderr)
            self.assertEqual("42", (check_copy / "tests/_scratch/answer.txt").read_text())
            self.assertFalse((check_copy / ".git").exists())
            self.assertFalse((check_copy / ".autocode").exists())
            self.assertEqual(
                original, {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file()}
            )
            self.assertFalse((root / "tests/_scratch").exists())
            # A repeated command cannot silently reuse an earlier check's output.
            repeated = subprocess.run(["/bin/sh", "-c", command], cwd=root, text=True, capture_output=True, timeout=30)
            self.assertNotEqual(0, repeated.returncode)
            self.assertEqual("", repeated.stderr, "the fresh-copy guard must stop before rerunning the suite")
