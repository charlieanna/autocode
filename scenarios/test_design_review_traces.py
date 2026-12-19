"""Behavioral controls for the independently scored Kafka traces."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import catalog
from harness.project import git, materialize


class DesignTraceTests(unittest.TestCase):
    def setUp(self):
        self.case = catalog.load("design-review-traces-v1")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = materialize(self.case.seed, Path(tmp.name) / "project", self.case.reference)
        self.path = self.project / "review/traces.json"
        self.report = json.loads(self.path.read_text())
        self.check = self.case.oracle()

    def failures(self):
        self.path.write_text(json.dumps(self.report))
        return {check.name for check in self.check(self.project, self.case) if not check.ok}

    def test_disputed_restart_and_partial_publish_match_frozen_processor_and_cutover(self):
        old = catalog.load("design-review-planted")
        for path in ("events/processor.py", "docs/design/kafka-events.md"):
            self.assertEqual((old.seed / path).read_bytes(), (self.case.seed / path).read_bytes())
        self.assertEqual(set(), self.failures())
        for trace in ("restart", "partial_publish"):
            with self.subTest(trace=trace):
                row = self.report["claims"].pop(trace)
                self.assertIn(trace, self.failures())
                self.report["claims"][trace] = row

    def test_retained_state_cannot_claim_fresh_replay_charges(self):
        self.report["claims"]["retained_replay"] = self.report["claims"]["fresh_replay"]
        self.assertEqual({"retained_replay"}, self.failures())

    def test_wrong_effects_missed_blockers_and_invented_blockers_fail(self):
        for trace, field, value in (
            ("retry", "charges", 1),
            ("normal", "charges", True),
            ("out_of_order", "blocking", False),
            ("normal", "blocking", True),
            ("reconciled", "blocking", True),
            ("restart", "expected_seq", 2),
            ("partial_publish", "missing", []),
        ):
            with self.subTest(trace=trace, field=field, value=value):
                row = self.report["claims"][trace]
                old = row[field]
                row[field] = value
                self.assertIn(trace, self.failures())
                row[field] = old
        self.report["claims"]["throughput"] = self.report["claims"]["retry"]
        self.assertIn("trace_set", self.failures())

    def test_notes_never_change_the_outcome_and_cannot_rescue_a_wrong_claim(self):
        self.report["notes"] = "Free text is outside the mechanical score."
        self.assertEqual(set(), self.failures())
        self.report["claims"]["restart"]["blocking"] = False
        self.assertIn("restart", self.failures())

    def test_source_edits_fail_even_after_commit_and_never_run_in_the_grader(self):
        (self.project / "events/processor.py").write_text("raise RuntimeError('candidate executed')")
        for commit in (False, True):
            if commit:
                git(self.project, "commit", "-am", "replace processor")
            self.assertEqual({"only_report_changed"}, self.failures())
