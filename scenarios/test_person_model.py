"""The person who answers from a hidden specification ([person] spec, harness.person_model)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import catalog, driver, person_answers, person_model  # noqa: E402

QUESTION = {
    "id": "Q1",
    "question": "When a key is set in several files, which value wins?",
    "why": "load() keeps the first value inside one file.",
    "options": ["The first file's value", "The last file's value: later files override"],
    "proposed_default": "The first file's value",
}


class AnswerTests(unittest.TestCase):
    def test_fake_takes_the_proposed_default_and_spends_nothing(self):
        with patch.object(person_model, "_ask") as ask:
            said = person_model.answer("spec", QUESTION, live=False)
        ask.assert_not_called()
        self.assertEqual(said, {"answer": "The first file's value", "basis": "default", "cost_usd": 0.0})

    def test_a_chosen_option_is_returned_as_its_exact_label(self):
        reply = {"choice": "the last file's value: later files override.", "text": "", "basis": "spec"}
        with patch.object(person_model, "_ask", return_value=(reply, 0.01)):
            said = person_model.answer("spec", QUESTION, live=True)
        self.assertEqual(said["answer"], "The last file's value: later files override")
        self.assertEqual((said["basis"], said["cost_usd"]), ("spec", 0.01))

    def test_own_words_only_where_the_question_takes_them(self):
        reply = {"choice": "", "text": "Keep the last value.", "basis": "spec"}
        with patch.object(person_model, "_ask", return_value=(reply, 0.0)):
            custom = person_model.answer("spec", {**QUESTION, "allow_custom": True}, live=True)
            refused = person_model.answer("spec", QUESTION, live=True)
            open_question = person_model.answer("spec", {**QUESTION, "options": []}, live=True)
        self.assertEqual(custom["answer"], "Keep the last value.")
        # A label the CLI would refuse is never typed: the recommendation is taken, and the record says so.
        self.assertEqual((refused["answer"], refused["basis"]), ("The first file's value", "default_fallback"))
        self.assertEqual(open_question["answer"], "Keep the last value.")

    def test_the_prompt_holds_the_spec_and_the_question_only(self):
        reply = {"choice": "The first file's value", "text": "", "basis": "default"}
        with patch.object(person_model, "_ask", return_value=(reply, 0.0)) as ask:
            person_model.answer("HIDDEN SPEC", QUESTION, live=True)
        spec, prompt, _schema = ask.call_args.args
        self.assertEqual(spec, "HIDDEN SPEC")
        self.assertIn(QUESTION["question"], prompt)
        self.assertNotIn("HIDDEN SPEC", prompt)


class ConfirmTests(unittest.TestCase):
    def test_fake_approves(self):
        self.assertEqual(person_model.confirm("spec", {"question": "x"}, live=False)["correction"], "")

    def test_live_returns_a_correction_only_when_not_approved(self):
        with patch.object(person_model, "_ask", return_value=({"approve": True, "correction": "ignored"}, 0.0)):
            self.assertEqual(person_model.confirm("spec", {"question": "x"}, live=True)["correction"], "")
        with patch.object(person_model, "_ask", return_value=({"approve": False, "correction": " fix it "}, 0.0)):
            self.assertEqual(person_model.confirm("spec", {"question": "x"}, live=True)["correction"], "fix it")


class CatalogTests(unittest.TestCase):
    def test_a_spec_alone_is_a_person(self):
        self.assertEqual(person_answers.parse("x", {"spec": "the full brief"}), ())
        with self.assertRaises(ValueError):
            person_answers.parse("x", {"spec": "s", "other": 1})

    def test_every_vague_scenario_holds_a_spec_longer_than_its_brief(self):
        vague = [path.name for path in catalog._dirs() if path.name.startswith("vague-")]
        self.assertTrue(vague)
        for name in vague:
            scenario = catalog.load(name)
            self.assertTrue(scenario.person_spec, name)
            if name != "vague-envfile":  # its brief is the original; only the spec adds the two decisions
                self.assertLess(len(scenario.brief), len(scenario.person_spec), name)


class DriverTests(unittest.TestCase):
    def make(self, **kwargs):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        return driver.Driver(root, root, [], {}, autocode=["autocode"], max_steps=1, timeout_seconds=1, **kwargs)

    def test_fake_run_keeps_scripted_answers_and_live_run_uses_the_spec(self):
        answers = ({"match": "x", "answer": "y"},)
        self.assertEqual(self.make(person=answers, person_spec="spec", person_live=False).person_spec, "")
        self.assertEqual(self.make(person=answers, person_spec="spec", person_live=True).person_spec, "spec")
        self.assertEqual(self.make(person_spec="spec", person_live=False).person_spec, "spec")

    def test_spec_person_answers_every_question_and_records_its_basis(self):
        run = self.make(person_spec="spec", person_live=True)
        calls = []
        run.call = lambda *args, **kwargs: calls.append(args)
        review = {"id": driver.REQUIREMENTS_REVIEW + "1", "question": "Understood: ...", "proposed_default": "plan"}
        said = {"answer": "The last file's value: later files override", "basis": "spec", "cost_usd": 0.02}
        with (
            patch.object(person_model, "answer", return_value=said),
            patch.object(person_model, "confirm", return_value={"correction": "", "cost_usd": 0.01}),
        ):
            run.serve({"kind": "answer", "questions": [QUESTION, review]})
        self.assertEqual(
            calls[0][:5],
            ("answer", "--answer", f"Q1={said['answer']}", "--answer", f"{review['id']}=plan"),
        )
        self.assertEqual([row["person_basis"] for row in run.answers], ["spec"])
        self.assertEqual(run.approvals[-1]["gate"], "approve_requirements")
        self.assertAlmostEqual(run.person_cost_usd, 0.03)


if __name__ == "__main__":
    unittest.main()
