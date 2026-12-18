"""Unanswerable questions remain honest CLI stops, without invented replies."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness.driver import (
    DriveError,
    Driver,
    _question_answer,
    leaves_for_person,
    permission_request,
    questions_answerable,
)
from harness.processes import run_cli

REPO = Path(__file__).resolve().parents[1]


class QuestionAnswerabilityTests(unittest.TestCase):
    def test_permission_is_visible_even_before_a_resolver_token_is_issued(self):
        self.assertTrue(permission_request({"kind": "answer", "request_kind": "permission"}))
        self.assertTrue(permission_request({"kind": "answer", "resolver_scope": "permission"}))
        self.assertFalse(permission_request({"kind": "answer", "resolver_scope": "clarification"}))

    def test_freeform_questions_and_placeholder_options_require_a_person(self):
        for default in (None, "", "  ", "No default; reporter evidence is required."):
            question = {
                "id": "Q1",
                "proposed_default": default,
                "options": ["Other (please specify)", "Ask the user.", "Provide your own example."],
            }
            with self.subTest(default=default):
                self.assertFalse(questions_answerable([question], {}))
                with self.assertRaisesRegex(DriveError, "Q1.*a user answer is required"):
                    _question_answer(question)

    def test_real_default_and_concrete_option_keep_the_batch_answerable(self):
        questions = [
            {"id": "Q1", "proposed_default": "No default value should be persisted; reject absent keys."},
            {
                "id": "Q2",
                "proposed_default": "No recommended default is available.",
                "options": ["Other", "Use ties to even."],
            },
        ]
        before = json.loads(json.dumps(questions))
        self.assertTrue(questions_answerable(questions, {}))
        self.assertEqual(before, questions)

    def test_one_unanswered_freeform_question_blocks_a_mixed_batch(self):
        self.assertFalse(
            questions_answerable(
                [{"id": "Q1", "proposed_default": "Keep current behavior."}, {"id": "Q2", "options": []}], {}
            )
        )

    def test_partial_explicit_answer_satisfies_only_its_own_question(self):
        questions = [{"id": "Q1", "options": []}, {"id": "Q2", "proposed_default": "Keep current behavior."}]
        explicit = {"Q1": "The reporter's input file and command."}
        self.assertTrue(questions_answerable(questions, explicit))
        self.assertTrue(questions_answerable(list(reversed(questions)), explicit))
        self.assertFalse(questions_answerable(questions, {"unrelated": "An answer for another request."}))

    def test_explicit_answers_can_supply_a_whole_freeform_batch(self):
        self.assertTrue(questions_answerable([{"id": "Q1"}, {"id": "Q2"}], {"Q1": "input.csv", "Q2": "Python 3.11"}))

    def test_malformed_question_is_not_converted_to_a_human_stop(self):
        with self.assertRaises(KeyError):
            questions_answerable([{"proposed_default": "Keep current behavior."}], {})


class HumanQuestionStopTests(unittest.TestCase):
    def setUp(self):
        self.driver = Driver(REPO, REPO, [], {}, autocode=[], max_steps=5, timeout_seconds=60)

    def view(self, need):
        return {"done": need is None, "needs": need, "status": "WAITING_FOR_USER" if need else "TASK_COMPLETE"}

    PERMISSION = {
        "kind": "answer",
        "resolver_scope": "permission",
        "resolver_token": "request-token",
        "questions": [{"id": "Q1", "options": ["Apply the exemption", "Stop"]}],
    }

    def test_an_exact_permission_answer_without_a_resolver_token_cannot_be_submitted(self):
        self.driver.explicit_answers = {"Q1": "Stop"}
        self.assertTrue(self.driver.answered_explicitly(self.PERMISSION))
        self.assertFalse(self.driver.answered_explicitly({**self.PERMISSION, "resolver_token": None}))

    def test_permission_needs_an_exact_answer_for_every_id_and_the_current_token(self):
        self.driver.explicit_answers = {"Q2": "Stop"}
        for change in (
            {},
            {"questions": [{"id": "Q1", "proposed_default": "Allow"}]},
            {"questions": [*self.PERMISSION["questions"], {"id": "Q2"}]},
            {"questions": [{"id": "Q2"}], "resolver_token": None},
            {"request_kind": "permission", "resolver_scope": None, "resolver_token": None},
        ):
            need = {**self.PERMISSION, **change}
            stopped = self.view(need)
            with (
                self.subTest(change=change),
                patch.object(self.driver, "view", side_effect=[stopped, self.view(None)]),
                patch.object(self.driver, "call") as call,
            ):
                self.assertTrue(leaves_for_person(need))
                self.assertIs(stopped, self.driver.until_stopped())
                call.assert_not_called()
                self.assertEqual([], self.driver.answers)

    def test_direct_permission_gate_never_delegates_to_the_person_model(self):
        self.driver.person_spec = "Answer ordinary questions from this specification."
        with (
            patch(
                "harness.person_model.answer", return_value={"answer": "Allow", "basis": "spec", "cost_usd": 0}
            ) as ask,
            patch.object(self.driver, "call") as call,
        ):
            with self.assertRaises(DriveError):
                self.driver.serve(self.PERMISSION)
            self.assertEqual([], self.driver.answers)
            self.driver.explicit_answers = {"Q1": "Stop"}
            self.driver.serve(self.PERMISSION)
        ask.assert_not_called()
        call.assert_called_once_with("answer", "--answer", "Q1=Stop", "--resolver-token", "request-token", action=True)
        self.assertTrue(self.driver.answers[0]["explicit"])

    def test_nondelegable_question_needs_a_script_even_with_an_option_or_default(self):
        question = {"id": "Q1", "question": "Which runner?", "options": ["Provide a label."], "delegable": False}
        review = {"id": "requirements-review-1", "proposed_default": "plan", "delegable": False}
        for default in ("", "build"):
            with self.subTest(default=default):
                questions = [review, {**question, "proposed_default": default}]
                self.assertFalse(questions_answerable(questions, {}))
                stopped = self.view({"kind": "answer", "questions": questions})
                with (
                    patch.object(self.driver, "view", side_effect=[stopped, self.view(None)]),
                    patch.object(self.driver, "call") as call,
                ):
                    self.assertIs(stopped, self.driver.until_stopped())
                    call.assert_not_called()
                self.assertEqual(([], []), (self.driver.answers, self.driver.approvals))
        self.driver.explicit_answers = {"Q1": "build"}
        with patch.object(self.driver, "call") as call:
            self.driver.serve({"kind": "answer", "questions": [review, question]})
        call.assert_called_once_with(
            "answer", "--answer", "requirements-review-1=plan", "--answer", "Q1=build", action=True
        )
        self.assertTrue(self.driver.answers[0]["explicit"])

    def test_explicit_id_takes_priority_over_the_simulated_person(self):
        self.driver.person_spec = "Select the job queue."
        self.driver.explicit_answers = {"queue": "build"}
        questions = [{"id": "queue", "delegable": False, "options": ["Provide a label."]}]
        stopped = self.view({"kind": "answer", "questions": questions, "resolver_token": "token"})
        with (
            patch(
                "harness.person_model.answer", return_value={"answer": "fallback", "basis": "default", "cost_usd": 0}
            ) as ask,
            patch.object(self.driver, "view", side_effect=[stopped, self.view(None)]),
            patch.object(self.driver, "call") as call,
        ):
            self.assertTrue(self.driver.until_stopped()["done"])
        ask.assert_not_called()
        call.assert_called_once_with("answer", "--answer", "queue=build", "--resolver-token", "token", action=True)
        self.assertTrue(self.driver.answers[0]["explicit"])

    def test_explicit_review_id_takes_priority_over_a_topic_correction(self):
        self.driver.person = ({"match": "queue", "answer": "Use the build queue."},)
        self.driver.explicit_answers = {"requirements-review-1": "plan"}
        review = {"id": "requirements-review-1", "question": "Use the report queue?"}
        with patch.object(self.driver, "call") as call:
            self.driver.serve({"kind": "answer", "questions": [review]})
        call.assert_called_once_with("answer", "--answer", "requirements-review-1=plan", action=True)
        self.assertFalse(self.driver.person_applied)

    def test_only_unscripted_questions_use_the_spec_in_a_mixed_batch(self):
        self.driver.person_spec = "Write the result as JSON."
        self.driver.flags = ["--tester-model", "old"]
        self.driver.explicit_answers = {"route-tester": "new", "requirements-review-1": "plan"}
        questions = [
            {"id": "route-tester", "delegable": False},
            {"id": "format", "delegable": False},
            {"id": "requirements-review-1", "delegable": False},
        ]
        route = {"question_id": "route-tester", "role": "tester"}
        stopped = self.view({"kind": "answer", "questions": questions, "resolver_token": "token", "route": route})
        for basis in ("default", "spec"):
            reply = {"answer": "JSON", "basis": basis, "cost_usd": 0}
            with (
                self.subTest(basis=basis),
                patch("harness.person_model.answer", return_value=reply) as ask,
                patch("harness.person_model.confirm") as confirm,
                patch.object(self.driver, "view", side_effect=[stopped, self.view(None)]),
                patch.object(self.driver, "call") as call,
            ):
                view = self.driver.until_stopped()
                ask.assert_called_once_with(self.driver.person_spec, questions[1], live=False)
                confirm.assert_not_called()
                if basis == "default":
                    self.assertIs(stopped, view)
                    call.assert_not_called()
                    self.assertEqual(([], []), (self.driver.answers, self.driver.approvals))
                    self.assertEqual(["--tester-model", "old"], self.driver.flags)
                else:
                    call.assert_called_once_with(
                        "answer",
                        "--answer",
                        "route-tester=new",
                        "--answer",
                        "format=JSON",
                        "--answer",
                        "requirements-review-1=plan",
                        "--resolver-token",
                        "token",
                        action=True,
                    )
                    self.assertEqual(["--tester-model", "new"], self.driver.flags)
                    self.assertEqual(["route-tester", "format"], [item["id"] for item in self.driver.answers])
                    self.assertTrue(self.driver.answers[0]["explicit"])
                    self.assertEqual("spec", self.driver.answers[1]["person_basis"])

    def test_a_spec_can_answer_a_nondelegable_question_only_from_the_spec(self):
        self.driver.person_spec = "Use the registered queue named build."
        question = {"id": "queue", "question": "Which queue?", "delegable": False}
        review = {"id": "requirements-review-1", "proposed_default": "plan", "delegable": False}
        stopped = self.view({"kind": "answer", "questions": [review, question]})
        for basis in ("default", "default_fallback", "spec"):
            reply = {"basis": basis, "answer": "build", "cost_usd": 0.0}
            with (
                self.subTest(basis=basis),
                patch("harness.person_model.answer", return_value=reply),
                patch.object(self.driver, "view", side_effect=[stopped, self.view(None)]),
                patch.object(self.driver, "call") as call,
            ):
                view = self.driver.until_stopped()
                if basis == "spec":
                    call.assert_called_once_with(
                        "answer", "--answer", "requirements-review-1=plan", "--answer", "queue=build", action=True
                    )
                    self.assertEqual(1, len(self.driver.approvals))
                else:
                    self.assertEqual(([], []), (self.driver.answers, self.driver.approvals))
                    self.assertIs(stopped, view)
                    call.assert_not_called()

    def test_mixed_unanswerable_batch_returns_the_public_view_without_partial_replies(self):
        need = {
            "kind": "answer",
            "questions": [{"id": "Q1", "proposed_default": "Keep current behavior."}, {"id": "Q2", "options": []}],
        }
        stopped = self.view(need)
        with patch.object(self.driver, "view", return_value=stopped), patch.object(self.driver, "call") as call:
            self.assertEqual(stopped, self.driver.until_stopped())
        call.assert_not_called()
        self.assertEqual([], self.driver.answers)
        with patch.object(self.driver, "call") as call, self.assertRaisesRegex(DriveError, "Q2.*user answer"):
            self.driver.serve(need)
        call.assert_not_called()
        self.assertEqual([], self.driver.answers)

    def test_partial_explicit_and_default_answers_are_submitted_together(self):
        self.driver.explicit_answers = {"Q1": "input.csv, using Python 3.11"}
        need = {
            "kind": "answer",
            "resolver_token": "request-token",
            "resolver_scope": "clarification",
            "questions": [{"id": "Q1", "options": []}, {"id": "Q2", "proposed_default": "Keep current behavior."}],
        }
        with (
            patch.object(self.driver, "view", side_effect=[self.view(need), self.view(None)]),
            patch.object(self.driver, "call") as call,
        ):
            self.assertTrue(self.driver.until_stopped()["done"])
        call.assert_called_once_with(
            "answer",
            "--answer",
            "Q1=input.csv, using Python 3.11",
            "--answer",
            "Q2=Keep current behavior.",
            "--resolver-token",
            "request-token",
            action=True,
        )
        self.assertEqual(
            [("Q1", True), ("Q2", False)], [(row["id"], row.get("explicit", False)) for row in self.driver.answers]
        )

    def test_explicit_answer_to_another_question_does_not_authorize_a_reply(self):
        self.driver.explicit_answers = {"old-question": "Old request's reply"}
        stopped = self.view({"kind": "answer", "questions": [{"id": "current-question"}]})
        with patch.object(self.driver, "view", return_value=stopped), patch.object(self.driver, "call") as call:
            self.assertEqual(stopped, self.driver.until_stopped())
        call.assert_not_called()
        self.assertEqual([], self.driver.answers)

    def test_unknown_gate_still_raises_the_existing_protocol_error(self):
        with (
            patch.object(self.driver, "view", return_value=self.view({"kind": "unknown"})),
            self.assertRaisesRegex(DriveError, "no way to serve"),
        ):
            self.driver.until_stopped()


class HumanQuestionCliTests(unittest.TestCase):
    def test_not_reproducible_bug_passes_at_a_real_unanswered_human_stop(self):
        with tempfile.TemporaryDirectory(prefix="human-question-cli-") as directory:
            root = Path(directory)
            out = root / "results"
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "AUTOCODE_HOME": str(root / "registry")}
            completed = run_cli(
                [
                    sys.executable,
                    str(REPO / "scenarios/run.py"),
                    "run",
                    "bugfix-not-reproducible",
                    "--fake",
                    "--out",
                    str(out),
                    "--timeout-minutes",
                    "2",
                ],
                env=env,
                cwd=REPO,
                timeout=180,
            )
            self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
            files = list(out.glob("*/result.json"))
            self.assertEqual(1, len(files), completed.stdout + completed.stderr)
            result = json.loads(files[0].read_text())
            self.assertEqual("PASS", result["verdict"], result)
            self.assertEqual("WAITING_FOR_USER", result["runner_status"], result)
            self.assertEqual("", result["harness_error"], result)
            self.assertEqual("", result["oracle_error"], result)
            self.assertIs(result["oracle_passed"], True, result)
            self.assertTrue(result["checks"], result)
            self.assertTrue(all(row["ok"] for row in result["checks"]), result["checks"])
            self.assertEqual([], result["answers"], result)
            self.assertEqual([], result["approvals"], result)
            self.assertEqual(["requirements_gather"], result["metrics"]["model_stage_names"], result["metrics"])
            status = run_cli(
                [
                    sys.executable,
                    str(REPO / "tools/autocode.py"),
                    "--workspace",
                    str(Path(result["evidence"]) / "project"),
                    "--run-dir",
                    result["run_dir"],
                    "--status",
                ],
                env=env,
                cwd=REPO,
                timeout=30,
            )
            self.assertEqual(0, status.returncode, status.stdout + status.stderr)
            view = json.loads(status.stdout)["view"]
            self.assertEqual("WAITING_FOR_USER", view["status"], view)
            self.assertIs(view["done"], False, view)
            self.assertEqual("answer", view["needs"]["kind"], view)
            note = json.loads(
                (REPO / "scenarios/catalog/bugfix-not-reproducible/reference/docs/bugs/none-cells.json").read_text()
            )
            self.assertEqual(note["questions"], [row["question"] for row in view["needs"]["questions"]], view)
            self.assertFalse(questions_answerable(view["needs"]["questions"], {}), view["needs"])
            self.assertIsNone(view.get("displayed_plan"), view)
            self.assertNotIn("--approve-goal", view.get("next_command") or [], view)


if __name__ == "__main__":
    unittest.main()
