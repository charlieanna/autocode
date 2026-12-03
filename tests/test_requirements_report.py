"""An undrafted clarification needs no model call to spell an empty tests list."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

import autocode as runner
import autocode_requirements_handoff as handoff
import autocode_requirements_review as review
from units import autoplanner

from tests.test_requirements_handoff import QUESTION, report


class RequirementsReportTests(unittest.TestCase):
    def load(self, value, state, stage="requirements_gather"):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output, schema = folder / "report.json", folder / "schema.json"
        output.write_text(json.dumps(value))
        schema.write_text(json.dumps(autoplanner.schema_for(state or {}, "requirements_gather")))
        record = {"stage": stage, "output": str(output), "schema": str(schema)}
        return runner.load_stage_report(record, state=state), record

    def raw(self):
        value = report(intended_outcome="Understand the requested chat", assistant_reply=QUESTION["question"])
        del value["acceptance_tests"]
        return value

    def test_omitted_tests_clarification_is_preserved_and_asks_before_planning(self):
        for settings in ({}, {"spec_first": True}):
            for stage in ("requirements_gather", "requirements_gather_report_repair"):
                with self.subTest(settings=settings, stage=stage):
                    state = {"task": "Improve the chat", "settings": settings, "stages": []}
                    raw = self.raw()
                    value, record = self.load(raw, state, stage)
                    self.assertEqual([], value["acceptance_tests"])
                    self.assertEqual(raw, json.loads(Path(record["reported_output"]).read_text()))
                    self.assertIn("acceptance_tests", record["defaulted_fields"])
                    queued = []
                    handoff.accept(
                        state,
                        value,
                        record,
                        check_code_refs=lambda *_: self.fail("No code claim"),
                        queue=lambda *a, **kw: queued.append(kw),
                    )
                    self.assertEqual([QUESTION], queued[0]["questions"])
                    self.assertNotIn("goal_contract", state)
                    state["answers"] = {QUESTION["id"]: {"text": "Ask open questions"}}
                    review.after_answers(state)
                    self.assertEqual("requirements_gather", state["next_stage"])

    def test_missing_tests_are_not_filled_for_work_or_without_an_unanswered_question(self):
        cases = [
            ({"required_behaviors": ["Build a chat"]}, {}),
            ({"required_behaviors": None}, {}),
            ({"open_questions": []}, {}),
            ({"open_questions": "ask"}, {}),
            ({"open_questions": [{}]}, {}),
            ({"open_questions": [{**QUESTION, "id": ""}]}, {}),
            ({"open_questions": [{**QUESTION, "question": ""}]}, {}),
            ({}, {"answers": {QUESTION["id"]: {"text": "done"}}}),
            ({}, {"goal_contract": {"body": {}}}),
        ]
        for changes, state in cases:
            with self.subTest(changes=changes, state=state), self.assertRaises(ValueError):
                self.load({**self.raw(), **changes}, state)
        for stage in ("draft_plan", "tester"):
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                self.load(self.raw(), {}, stage)
        with self.assertRaises(ValueError):
            self.load(self.raw(), None)

    def test_supplied_tests_and_other_missing_fields_keep_validation(self):
        for supplied in (None, "", [False]):
            with self.subTest(supplied=supplied), self.assertRaises(ValueError):
                self.load({**self.raw(), "acceptance_tests": supplied}, {})
        raw = {**self.raw(), "acceptance_tests": ["An explicit example"]}
        value, _ = self.load(copy.deepcopy(raw), {})
        self.assertEqual(raw["acceptance_tests"], value["acceptance_tests"])
        raw = self.raw()
        del raw["constraints"]
        with self.assertRaisesRegex(ValueError, "missing constraints"):
            self.load(raw, {})

    def test_old_schema_is_not_extended_and_repair_uses_its_original_stage(self):
        import autocode_requirements_report as clarification

        raw = self.raw()
        self.assertEqual(raw, clarification.normalize(raw, {}, {}, {"stage": "requirements_gather"}))
        schema = autoplanner.schema_for({}, "requirements_gather")
        record = {"stage": "report_repair", "original_stage": "requirements_gather", "defaulted_fields": ["conflicts"]}
        result = clarification.normalize(raw, {}, schema, record)
        self.assertEqual([], result["acceptance_tests"])
        self.assertEqual(["acceptance_tests", "conflicts"], record["defaulted_fields"])
        self.assertNotIn("acceptance_tests", raw)

    def test_follow_up_turn_retaining_earlier_contract_defaults_omitted_tests_until_new_plan(self):
        state = {
            "task": "Improve the chat",
            "settings": {},
            "stages": [],
            "goal_contract": {"revision": 1, "hash": "turn1", "body": {}},
            "turns": [{"event_id": "fb-turn2", "say": "Also support threads"}],
            "user_events": [{"id": "fb-turn2", "kind": "brief_feedback", "contract_token": "r1:turn1"}],
        }
        value, record = self.load(self.raw(), state)
        self.assertEqual([], value["acceptance_tests"])
        self.assertIn("acceptance_tests", record["defaulted_fields"])

        state["goal_contract"] = {"revision": 2, "hash": "turn2", "body": {}}
        with self.assertRaises(ValueError):
            self.load(self.raw(), state)

    def test_synonymous_assumption_keys_and_non_inferable_promotion(self):
        """#4393: alias keys map to text and non-inferable assumptions promote to blocking open_questions."""
        for alias in ("statement", "assumption", "description", "summary"):
            with self.subTest(alias=alias):
                value = report(
                    intended_outcome="Export CSV",
                    required_behaviors=["Export rows"],
                    acceptance_tests=["Rows exported"],
                    open_questions=[],
                )
                value["proposed_assumptions"] = [
                    {
                        "id": "A1",
                        alias: "Use UTF-8 encoding",
                        "kind": "inferable",
                        "category": "behavior",
                        "convention_ref": "cli.py:1",
                        "rationale": "Standard encoding",
                        "supports": ["R1"],
                    }
                ]
                loaded, record = self.load(value, {"task": "Export CSV", "settings": {}, "stages": []})
                self.assertEqual("Use UTF-8 encoding", loaded["proposed_assumptions"][0]["text"])
                self.assertNotIn(alias, loaded["proposed_assumptions"][0])
                self.assertIn("proposed_assumptions.text", record["defaulted_fields"])

        # Non-inferable category promotes mechanically to a blocking open decision question and updates audit.
        value = report(
            intended_outcome="Export CSV",
            required_behaviors=["Export rows"],
            acceptance_tests=["Rows exported"],
            open_questions=[],
        )
        value["ambiguity_audit"] = {
            "outcome_scope": {"status": "specified_in_source", "refs": ["task"]},
            "inputs_and_edge_cases": {"status": "not_applicable", "refs": []},
            "error_and_failure_behavior": {"status": "not_applicable", "refs": []},
            "compatibility_and_callers": {"status": "not_applicable", "refs": []},
            "ux_and_output_contract": {"status": "not_applicable", "refs": []},
            "state_and_side_effects": {"status": "not_applicable", "refs": []},
        }
        value["proposed_assumptions"] = [
            {
                "id": "A1",
                "statement": "Delete old files automatically",
                "kind": "inferable",
                "category": "external_side_effect",
                "convention_ref": "",
                "rationale": "Avoid stale artifacts",
                "supports": ["R1"],
            }
        ]
        loaded, record = self.load(value, {"task": "Export CSV", "settings": {}, "stages": []})
        self.assertEqual([], loaded["proposed_assumptions"])
        self.assertEqual(1, len(loaded["open_questions"]))
        promoted = loaded["open_questions"][0]
        self.assertEqual("Q_A1", promoted["id"])
        self.assertEqual("decision", promoted["kind"])
        self.assertEqual("external_side_effect", promoted["category"])
        self.assertFalse(promoted["delegable"])
        self.assertIn("Delete old files automatically", promoted["question"])
        self.assertEqual(
            {"status": "open_question", "refs": ["Q_A1"]},
            loaded["ambiguity_audit"]["state_and_side_effects"],
        )
        self.assertIn("proposed_assumptions.promoted_to_open_questions", record["defaulted_fields"])
