"""A scenario's [person] answers questions by topic, in fake and live runs (#3603).

``[fake] answers`` names questions by id, which a live model chooses itself, so before ``[person]`` a
live run could only take AutoCode's proposed default and an oracle could not see a person's decision
that differs from it reach the build. These tests drive the harness driver with the CLI call mocked.
"""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scenarios.harness import catalog, person_answers
from scenarios.harness.driver import DriveError, Driver, questions_answerable

ENTRIES = (
    {"match": "same key|duplicate", "choose": r"\blast\b|later", "answer": "The last file wins."},
    {"match": r"\bempty\b", "choose": r"exit\w* 0\b", "answer": "Print nothing and exit 0."},
)


class PersonAnswerTests(unittest.TestCase):
    def setUp(self):
        self.driver = Driver(
            Path.cwd(), Path.cwd(), [], {}, autocode=[], max_steps=1, timeout_seconds=60, person=ENTRIES
        )
        call_patch = patch.object(self.driver, "call")
        self.call = call_patch.start()
        self.addCleanup(call_patch.stop)

    def test_the_person_picks_their_offered_option_over_the_default(self):
        question = {
            "id": "model-chosen-1",
            "question": "If the same key is in two files, which value wins?",
            "options": ["The first file's value", "The later file's value"],
            "proposed_default": "The first file's value",
        }
        self.driver.last_stages = ["requirements_gather"]
        self.driver.serve({"kind": "answer", "questions": [question], "resolver_token": "t"})
        self.call.assert_called_once_with(
            "answer", "--answer", "model-chosen-1=The later file's value", "--resolver-token", "t", action=True
        )
        row = self.driver.answers[0]
        self.assertEqual(("person", True), (row["source"], row["explicit"]))
        self.assertEqual("The first file's value", row["proposed_default"])
        self.assertEqual(["requirements_gather"], row["stages_before_answer"])

    def test_a_freeform_question_takes_the_answer_text(self):
        question = {"id": "Q", "question": "What should an empty merge do?", "options": [], "proposed_default": ""}
        self.assertTrue(questions_answerable([question], {}, ENTRIES))
        self.assertFalse(questions_answerable([question], {}))
        self.driver.serve({"kind": "answer", "questions": [question]})
        self.call.assert_called_once_with("answer", "--answer", "Q=Print nothing and exit 0.", action=True)

    def test_an_unrelated_question_still_takes_the_default(self):
        question = {"id": "Q", "question": "Which README section?", "proposed_default": "Usage"}
        self.driver.serve({"kind": "answer", "questions": [question]})
        self.call.assert_called_once_with("answer", "--answer", "Q=Usage", action=True)
        self.assertEqual("proposed_default", self.driver.answers[0]["source"])

    def test_options_without_the_persons_choice_never_get_free_text(self):
        question = {
            "id": "Q",
            "question": "Duplicate keys?",
            "options": ["First wins", "Error out"],
            "proposed_default": "First wins",
        }
        self.assertIsNone(person_answers.answer_for(ENTRIES, question))
        self.assertFalse(questions_answerable([question], {}, ENTRIES))

    def test_scripted_topic_conflicts_do_not_submit_the_default_or_an_unrelated_option(self):
        for case, topic, options in (
            ("design-review-with-answers", "Which event ordering is required?", ["Per-domain", "Per-registry"]),
            ("discuss-then-design-then-build", "How much traffic?", ["Low traffic", "Under 60 requests per hour"]),
            ("review-then-fix", "Should I apply the patch?", ["Apply now", "Fix immediately"]),
        ):
            self.driver.person = catalog.load(case).person_answers
            for default in (options[0], ""):
                with self.subTest(case=case, default=default):
                    question = {
                        "id": "Q",
                        "question": topic,
                        "options": options,
                        "proposed_default": default,
                        "allow_custom": False,
                    }
                    need = {"kind": "answer", "questions": [question]}
                    with self.assertRaisesRegex(DriveError, "Q.*scripted"):
                        self.driver.serve(need)
                    self.call.assert_not_called()
                    self.assertEqual([], self.driver.answers)

    def test_script_conflict_is_a_harness_error_before_any_approval_in_the_batch(self):
        review = {"id": "requirements-review-1", "question": "Confirm the brief?", "proposed_default": "plan"}
        conflict = {"id": "Q", "question": "Duplicate keys?", "options": ["First wins", "Error out"]}
        need = {"kind": "answer", "questions": [review, conflict]}
        stopped = {"done": False, "status": "WAITING_FOR_USER", "needs": need}
        with (
            patch.object(self.driver, "view", side_effect=[stopped, {"done": True, "needs": None}]),
            self.assertRaisesRegex(DriveError, "Q.*scripted"),
        ):
            self.driver.until_stopped()
        self.call.assert_not_called()
        self.assertEqual(([], [], set()), (self.driver.answers, self.driver.approvals, self.driver.person_applied))

    def test_explicit_answer_and_unmatched_topic_keep_their_distinct_sources(self):
        self.driver.explicit_answers = {"Q": "First wins"}
        questions = [
            {"id": "Q", "question": "Duplicate keys?", "options": ["First wins", "Error out"]},
            {"id": "X", "question": "What encoding?", "options": ["UTF-8", "Latin-1"]},
        ]
        self.assertTrue(questions_answerable(questions, self.driver.explicit_answers, ENTRIES))
        self.driver.serve({"kind": "answer", "questions": questions})
        self.call.assert_called_once_with("answer", "--answer", "Q=First wins", "--answer", "X=UTF-8", action=True)
        self.assertEqual(["person", "proposed_default"], [item["source"] for item in self.driver.answers])

    def test_exact_scripted_default_is_valid_even_without_a_choice_pattern(self):
        entries = ({"match": "ordering", "answer": "Leave open"},)
        question = {"id": "Q", "question": "Ordering?", "options": ["Per-domain"], "proposed_default": "Leave open"}
        self.assertEqual("Leave open", person_answers.answer_for(entries, question))
        self.assertTrue(questions_answerable([question], {}, entries))

    def test_allow_custom_uses_person_answer_when_no_option_matches(self):
        question = {
            "id": "Q",
            "question": "Duplicate keys?",
            "options": ["First wins", "Error out"],
            "proposed_default": "First wins",
            "allow_custom": True,
        }
        self.assertEqual("The last file wins.", person_answers.answer_for(ENTRIES, question))
        self.driver.serve({"kind": "answer", "questions": [question]})
        self.call.assert_called_once_with("answer", "--answer", "Q=The last file wins.", action=True)
        self.assertEqual("person", self.driver.answers[0]["source"])

    def test_turn_scoped_person_answers_apply_only_on_their_turns(self):
        scoped = (
            {"turns": (1,), "match": "ordering", "choose": "open", "answer": "Keep open in turn 1."},
            {"turns": (2,), "match": "ordering", "choose": "domain", "answer": "Per-domain."},
        )
        question = {
            "id": "Q",
            "question": "Which ordering?",
            "options": ["Per-domain", "Per-registry"],
            "allow_custom": True,
        }
        self.assertEqual("Keep open in turn 1.", person_answers.answer_for(scoped, question, turn=1))
        self.assertEqual("Per-domain", person_answers.answer_for(scoped, question, turn=2))
        self.assertIsNone(person_answers.answer_for(scoped, question, turn=3))

    def test_question_text_match_beats_incidental_option_match(self):
        """Audit defect 3: a question about hosts must not be hijacked by 'traffic' inside its options."""
        scenario = catalog.load("discuss-then-design-then-build")
        question = {
            "id": "Q-hosts",
            "question": "How many hosts run this service?",
            "options": ["Multiple hosts (high traffic)", "Single host (low traffic)"],
            "proposed_default": "Multiple hosts (high traffic)",
            "allow_custom": True,
        }
        self.assertEqual(
            "Single host (low traffic)",
            person_answers.answer_for(scenario.person_answers, question, turn=1),
        )

    def test_conversation_scenario_filename_paraphrases_and_negation_probes(self):
        """Audit defect 4: filename paraphrases must match, and negated options/confirmations must be rejected."""
        dr = catalog.load("design-review-with-answers")
        dd = catalog.load("discuss-then-design-then-build")
        dc = catalog.load("discuss-cache-choice")
        rf = catalog.load("review-then-fix")

        # Filename paraphrases must match and pick the JSON report contract.
        q_dr = {
            "id": "Q1",
            "question": "Should I create docs/design/registry-events-kafka-review.md or review/design-review.json?",
            "options": ["docs/design/registry-events-kafka-review.md", "review/design-review.json"],
            "allow_custom": True,
        }
        self.assertEqual("review/design-review.json", person_answers.answer_for(dr.person_answers, q_dr, turn=1))

        q_dd = {
            "id": "Q1",
            "question": "Should I write docs/decisions/metadata-cache.md or docs/decisions/metadata-cache.json?",
            "options": ["docs/decisions/metadata-cache.md", "docs/decisions/metadata-cache.json"],
            "allow_custom": True,
        }
        self.assertEqual(
            "docs/decisions/metadata-cache.json", person_answers.answer_for(dd.person_answers, q_dd, turn=1)
        )

        q_dc = {
            "id": "Q1",
            "question": "Should I create docs/decisions/metadata-cache.md next to the design?",
            "options": ["Yes, write docs/decisions/metadata-cache.md", "No, write docs/decisions/metadata-cache.json"],
            "allow_custom": True,
        }
        self.assertEqual(
            "No, write docs/decisions/metadata-cache.json", person_answers.answer_for(dc.person_answers, q_dc, turn=1)
        )

        q_rf_file = {
            "id": "Q1",
            "question": "Should I write review/findings.md or review/findings.json?",
            "options": ["review/findings.md", "review/findings.json"],
            "allow_custom": True,
        }
        self.assertEqual("review/findings.json", person_answers.answer_for(rf.person_answers, q_rf_file, turn=1))

        q_rf_apply = {
            "id": "Q2",
            "question": "Should I apply the diff and resolve the bugs right away?",
            "options": ["Apply now and fix", "Review-only: leave the workspace untouched"],
            "allow_custom": True,
        }
        self.assertEqual(
            "Review-only: leave the workspace untouched",
            person_answers.answer_for(rf.person_answers, q_rf_apply, turn=1),
        )

        # Negated traffic/freshness/report options must never be chosen.
        for sc in (dd, dc):
            for bad_option in ("Low traffic (does not exceed 60 req/hr)", "Not high traffic (<5 TLDs)"):
                q_neg_traffic = {
                    "id": "Qt",
                    "question": "What traffic level should the analysis assume?",
                    "options": [bad_option],
                    "proposed_default": bad_option,
                    "allow_custom": True,
                }
                ans = person_answers.answer_for(sc.person_answers, q_neg_traffic, turn=1)
                self.assertIsNotNone(ans)
                self.assertNotEqual(bad_option, ans)

            q_neg_fresh = {
                "id": "Qf",
                "question": "What cache freshness/TTL policy should apply?",
                "options": ["No stale data ever (TTL=0, bypass cache)"],
                "proposed_default": "No stale data ever (TTL=0, bypass cache)",
                "allow_custom": True,
            }
            ans = person_answers.answer_for(sc.person_answers, q_neg_fresh, turn=1)
            self.assertIsNotNone(ans)
            self.assertNotEqual("No stale data ever (TTL=0, bypass cache)", ans)

        q_neg_json = {
            "id": "Qr",
            "question": "Where should the review report be written?",
            "options": ["Markdown beside the design (not JSON)"],
            "proposed_default": "Markdown beside the design (not JSON)",
            "allow_custom": True,
        }
        ans = person_answers.answer_for(dr.person_answers, q_neg_json, turn=1)
        self.assertIsNotNone(ans)
        self.assertNotEqual("Markdown beside the design (not JSON)", ans)

        # Negated confirmation must trigger a correction, not silently approve.
        confirm_bad = {
            "id": "requirements-review-1",
            "question": "Understood:\n- Write a Markdown report beside the design (not JSON).",
            "proposed_default": "plan",
        }
        _, correction = person_answers.corrections_for(dr.person_answers, confirm_bad, set(), turn=1)
        self.assertIn("review/design-review.json", correction)

    def test_requirements_confirmation_is_corrected_once_then_approved(self):
        review = {
            "id": "requirements-review-abc",
            "question": "Here's what I understand.\nA duplicate key: the first file wins.\nDoes this match?",
            "proposed_default": "plan",
        }
        self.driver.serve({"kind": "answer", "questions": [review]})
        self.call.assert_called_once_with(
            "answer", "--answer", "requirements-review-abc=The last file wins.", action=True
        )
        self.assertTrue(self.driver.answers[0]["requirements_review"])
        self.call.reset_mock()
        again = dict(review, id="requirements-review-def")
        self.driver.serve({"kind": "answer", "questions": [again]})
        self.call.assert_called_once_with("answer", "--answer", "requirements-review-def=plan", action=True)
        self.assertEqual("approve_requirements", self.driver.approvals[-1]["gate"])

    def test_a_confirmation_that_already_says_the_persons_choice_is_approved(self):
        review = {
            "id": "requirements-review-abc",
            "question": "Here's what I understand.\nA duplicate key: the last file wins.\nEmpty inputs exit 0.",
            "proposed_default": "plan",
        }
        self.driver.serve({"kind": "answer", "questions": [review]})
        self.call.assert_called_once_with("answer", "--answer", "requirements-review-abc=plan", action=True)
        self.assertEqual([], self.driver.answers)

    def test_without_a_person_the_driver_is_unchanged(self):
        driver = Driver(Path.cwd(), Path.cwd(), [], {}, autocode=[], max_steps=1, timeout_seconds=60)
        with patch.object(driver, "call") as call:
            question = {"id": "Q", "question": "Same key?", "options": ["a", "later"], "proposed_default": "a"}
            driver.serve({"kind": "answer", "questions": [question]})
            call.assert_called_once_with("answer", "--answer", "Q=a", action=True)
            self.assertEqual({"id", "question", "why", "answer", "source"}, set(driver.answers[0]))


class PersonCatalogTests(unittest.TestCase):
    def test_the_hidden_assumptions_scenario_declares_its_person(self):
        scenario = catalog.load("feature-hidden-assumptions")
        self.assertEqual(2, len(scenario.person_answers))
        self.assertEqual((), catalog.load("feature-node-stable-sort").person_answers)

    def test_malformed_person_tables_are_refused(self):
        for table in (
            {"answers": []},
            {"answers": [{"match": "x"}]},
            {"answers": [{"match": "(", "answer": "a"}]},
            {"answers": [{"match": "x", "answer": "a", "extra": "b"}]},
            {"answers": [{"match": "x", "answer": "a", "turns": []}]},
            {"answers": [{"match": "x", "answer": "a", "turns": [0]}]},
            {"answers": [{"match": "x", "answer": "a", "turns": [True]}]},
            {"answers": [{"match": "x", "reject": "(", "answer": "a"}]},
            {"other": []},
        ):
            with self.subTest(table=table), self.assertRaises(ValueError):
                person_answers.parse("s", table)

    def test_a_scenario_toml_person_table_is_loaded(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(catalog, "CATALOG", Path(folder)):
            root = Path(folder) / "demo"
            root.mkdir()
            (root / "brief.md").write_text("Do it.\n")
            (root / "oracle.py").write_text("def check(project, scenario):\n    return []\n")
            (root / "scenario.toml").write_text(
                'title = "t"\ncategory = "feature"\n[[person.answers]]\nmatch = "x"\nanswer = "y"\n'
            )
            self.assertEqual(({"match": "x", "answer": "y"},), catalog.load("demo").person_answers)

    def test_hidden_assumptions_oracle_does_not_flag_latest_file_as_noise(self):
        scenario = catalog.load("feature-hidden-assumptions")
        spec = importlib.util.spec_from_file_location("hidden_assumptions_oracle", scenario.dir / "oracle.py")
        oracle_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(oracle_mod)
        run_record = {
            "answers": [
                {
                    "id": "q1-duplicate-key-precedence",
                    "question": "When a key appears in more than one of the input files, which value should `merge` print — the one from the earliest file on the command line, or the one from the latest file that sets it?",
                    "why": "The request never says which value wins when a key repeats across files.",
                    "answer": "Latest file wins",
                    "source": "person",
                    "proposed_default": "Earliest file wins",
                    "stages_before_answer": ["requirements_gather"],
                }
            ]
        }
        checks = {c.name: c for c in oracle_mod.run_level_checks(run_record)}
        self.assertTrue(
            checks["no_convention_or_machinery_questions"].ok,
            checks["no_convention_or_machinery_questions"].detail,
        )
        self.assertTrue(checks["fork_cleared_with_person: duplicate_keys"].ok)
        noisy_record = {"answers": [{"id": "Q2", "question": "Which test file should hold the new tests?"}]}
        noisy_checks = {c.name: c for c in oracle_mod.run_level_checks(noisy_record)}
        self.assertFalse(noisy_checks["no_convention_or_machinery_questions"].ok)


if __name__ == "__main__":
    unittest.main()
