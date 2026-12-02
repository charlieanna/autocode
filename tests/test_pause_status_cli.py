"""A real CLI pause exposes an actionable category and a command a person can run as printed."""

import json
import shlex
import subprocess
import unittest

from autocode_pause_command import display
from autocode_taskrun import TaskRun

from . import test_subprocess


class PauseStatusCLITests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp

    def start(self):
        return TaskRun.start(
            self.project,
            "Build a greeting tool",
            options=("--engine", "codex"),
            command=self.entry,
            env=self.env,
            timeout=240,
            cwd=self.root,
        )

    def invoke(self, run, *flags):
        return subprocess.run(
            [*self.entry, "--workspace", str(self.project), "--run-dir", str(run.run_dir), *flags],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=240,
        )

    def assert_refusal_retains_current_command(self, run, *flags):
        before = run.status()
        saved = (run.run_dir / "state.json").read_bytes()
        provider_outputs = {
            str(path): path.read_bytes() for path in (run.run_dir / "iterations").rglob("*") if path.is_file()
        }
        result = self.invoke(run, *flags)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        if before["next_command"] is not None:
            self.assertIn("Next command: " + display(before["next_command"]), result.stderr)
        else:
            self.assertNotIn("Next command:", result.stdout + result.stderr)
        # #2958: no token value in the needs projection reaches a stream, and the AutoResolver
        # one now has no assignment in the command at all to leak.
        for name, value in (before.get("needs") or {}).items():
            if "token" in name and isinstance(value, str) and value:
                self.assertNotIn(value, result.stdout + result.stderr)
        self.assertEqual(saved, (run.run_dir / "state.json").read_bytes())
        self.assertEqual(
            provider_outputs,
            {str(path): path.read_bytes() for path in (run.run_dir / "iterations").rglob("*") if path.is_file()},
            "A refused input must not launch a provider",
        )
        self.assertEqual(before["needs"], run.status()["needs"])
        self.assertFalse(any(self.project.glob("greet*.py")))
        return result

    def test_invalid_question_answers_show_the_current_command_without_changing_the_request(self):
        run = self.start()
        need = run.status()["needs"]
        question = need["questions"][0]["id"]
        for flags in (
            ("--answer", question + "=CLI"),
            ("--answer", question + "=CLI", "--resolver-token", "forged-token"),
            ("--answer", question, "--resolver-token", need["resolver_token"]),
            (
                "--resolver-response",
                "provide_information",
                "--resolver-request",
                need["resolver_request_id"],
                "--resolver-token",
                need["resolver_token"],
                "--resolver-message",
                "CLI",
            ),
        ):
            with self.subTest(flags=flags):
                self.assert_refusal_retains_current_command(run, *flags)
        # The command displayed by the refusal still authorizes only this answer.
        run.answer(question, "CLI", resolver_token=need["resolver_token"])
        self.assertFalse(any(self.project.glob("greet*.py")))

    def test_expired_plan_token_shows_current_approval_command_without_approving(self):
        run = self.start()
        need = run.status()["needs"]
        run.answer(need["questions"][0]["id"], "CLI", resolver_token=need["resolver_token"])
        view = run.advance_until_input()
        self.assertEqual("approve_plan", view["needs"]["kind"])
        self.assert_refusal_retains_current_command(run, "--approve-goal", "r0:expired")
        self.assertFalse(run.status()["done"])

    def test_wrong_transport_acceptance_keeps_abandoned_frontier_without_a_machinery_action(self):
        run = self.start()
        need = run.status()["needs"]
        run.answer(need["questions"][0]["id"], "CLI", resolver_token=need["resolver_token"])
        self.env["AUTOCODE_FIXTURE_SESSION_DRIFT"] = "1"
        run.advance()
        result = self.invoke(run, "--status")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        attempt = json.loads(result.stdout)["attempt_id"]
        self.assertTrue(attempt)
        view = run.abandon_stage(attempt)
        self.assertEqual("PAUSED_STAGE_ABANDONED", view["status"])
        self.assertEqual("continue", view["needs"]["kind"])  # resuming the set-aside attempt is AutoCode's (#4358)
        flags = [word for word in shlex.split(view["next_command"]) if word.startswith("--")]
        self.assertCountEqual(["--resume-paused", "--run-dir", "--workspace"], flags)
        self.assertIsNone(view["chat"]["input"])
        self.assert_refusal_retains_current_command(run, "--resume-paused", "--accept-transport-change")

    def test_the_status_question_command_is_accepted_as_printed_without_bypassing_approval_or_printing_its_token(
        self,
    ):
        run = TaskRun.start(
            self.project,
            "Build a greeting tool",
            options=("--engine", "codex"),
            command=self.entry,
            env=self.env,
            timeout=240,
            cwd=self.root,
        )
        view = run.status()
        self.assertEqual("WAITING_FOR_USER", view["status"])
        self.assertEqual("your_decision", view["pause_category"])
        self.assertEqual("Your decision", view["pause_category_label"])
        self.assertIn("Your decision\nState: WAITING_FOR_USER\nNext command:", run.last_advance.stdout)
        need = view["needs"]
        self.assertEqual("answer", need["kind"])
        words = shlex.split(view["next_command"])
        # #2958: the command names the run and reads that run's own request back, so it shows no
        # AutoResolver token value and a person can run it exactly as it appears on screen.
        self.assertNotIn(need["resolver_token"], view["next_command"])
        self.assertNotIn("AUTOCODE_RESOLVER_TOKEN", view["next_command"])
        self.assertEqual("autocode", words.pop(0))
        selector = words.index("--resolver-token")
        self.assertEqual(["--resolver-token", "-"], words[selector : selector + 2])
        self.assertNotIn(need["resolver_token"], run.last_advance.stdout + run.last_advance.stderr)
        answer = words.index("--answer") + 1
        self.assertEqual(need["questions"][0]["id"] + "=ANSWER", words[answer])
        words[answer] = need["questions"][0]["id"] + "=CLI"
        proc = subprocess.run(
            [*self.entry, *words],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=240,
        )
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        after = run.status()
        self.assertFalse(after["done"])
        self.assertNotEqual("answer", (after["needs"] or {}).get("kind"))
        self.assertFalse(any(self.project.glob("greet*.py")), "An answer is not plan approval or build authority")
