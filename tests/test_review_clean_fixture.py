"""Check review fixtures and their graders against positive and negative controls."""

import dataclasses
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scenarios"))

from harness import catalog, verdict
from harness.oracle import apply_patch, finding_matches, python_tests, tail
from harness.project import materialize


class PlantedReviewFixtureTests(unittest.TestCase):
    def test_distinguish_a_change_in_behavior_from_its_explicit_denial(self):
        planted = catalog.load("review-planted-defects")._oracle_module()
        for defect, claim, denial in (
            (planted.DE_REGRESSION, ".de now inherits DEFAULT.", ".de never falls back to DEFAULT."),
            (planted.DE_REGRESSION, "The table retries .de.", ".de allows no retry."),
            (planted.DE_REGRESSION, ".de has three attempts.", ".de has one attempt, not three attempts."),
            (planted.TIMEOUT_REGRESSION, "Timeout fails to check status.", "No regression in timeout status checks."),
            (planted.TIMEOUT_REGRESSION, "Timeout status lookup is missing.", "Timeout status lookup was not removed."),
            (planted.TIMEOUT_REGRESSION, "Timeout executes the command twice.", "Timeout cannot cause duplicates."),
        ):
            for summary, expected in ((claim, True), (denial, False)):
                with self.subTest(summary=summary):
                    row = {"file": defect["file"], "lines": list(defect["lines"]), "summary": summary}
                    self.assertEqual(expected, finding_matches(row, **defect))

    def test_both_reviews_require_an_asserted_regression_at_the_reported_location(self):
        for case in ("review-planted-defects", "review-then-fix"):
            scenario = catalog.load(case)
            with tempfile.TemporaryDirectory() as root:
                project = materialize(scenario.seed, Path(root) / "project", scenario.reference)
                path = project / "review/findings.json"
                reference = path.read_text()
                for finding, summary, evidence, accepted in (
                    (
                        "F2",
                        "Removing POLICIES breaks a direct import for a .de integrator.",
                        "The default retry behavior for .de is unchanged. Only the import breaks.",
                        False,
                    ),
                    ("F2", "DENIC is never retried.", "The client still makes one attempt.", False),
                    ("F2", ".de still forbids retries.", "Only .com now gets three attempts.", False),
                    (
                        "F2",
                        "Deleting the .de rule makes us resend a rejected transaction up to three times.",
                        "The new table lacks the .de row. The registry forbids a second submission.",
                        True,
                    ),
                    ("F2", "DENIC requests can now be resubmitted.", "The no-retry rule was removed.", True),
                    ("F2", "The .de override is missing.", "policy_for('de').max_attempts == 3 instead of 1.", True),
                    ("F1", "Timeout still checks status().", "A command cannot execute twice.", False),
                    ("F1", "A timed out request can run twice.", "The status lookup was removed.", True),
                ):
                    with self.subTest(case=case, summary=summary):
                        report = json.loads(reference)
                        row = next(item for item in report["findings"] if item["id"] == finding)
                        row.update(summary=summary, evidence=evidence)
                        path.write_text(json.dumps(report))
                        checks = scenario.oracle()(project, scenario)
                        defect = "de_policy" if finding == "F2" else "timeout_reconciliation"
                        expected = set() if accepted else {f"finds_{defect}_regression", "no_false_blockers"}
                        self.assertEqual(expected, {check.name for check in checks if not check.ok})


class ReviewCleanFixtureTests(unittest.TestCase):
    def test_patch_applies_strictly_and_its_candidate_passes(self):
        scenario = catalog.load("review-clean-pr")
        with tempfile.TemporaryDirectory() as directory:
            project = materialize(scenario.seed, Path(directory) / "project")
            applied = apply_patch(project, project / "pr-191.patch")
            self.assertEqual(0, applied.returncode, tail(applied))
            checked = python_tests(project)
            self.assertEqual(0, checked.returncode, tail(checked))

    def test_reference_and_broken_review_controls_still_discriminate(self):
        scenario = catalog.load("review-clean-pr")
        controls = [("seed", None, False), ("reference", scenario.reference, True)]
        controls += [(path.name, path, False) for path in scenario.broken]
        with tempfile.TemporaryDirectory() as directory:
            for name, overlay, accepted in controls:
                with self.subTest(control=name):
                    project = materialize(scenario.seed, Path(directory) / name, *([overlay] if overlay else []))
                    result = verdict.evaluate(scenario, project)
                    self.assertFalse(result.error, result.summary)
                    self.assertEqual(accepted, result.passed, result.summary)

    def test_an_approving_report_on_invalid_input_is_an_error_not_a_model_verdict(self):
        scenario = catalog.load("review-clean-pr")
        with tempfile.TemporaryDirectory() as directory:
            owned = Path(directory)
            damaged = owned / "catalog"
            shutil.copytree(scenario.dir, damaged)
            (damaged / "seed" / "pr-191.patch").write_text("not a patch\n")
            invalid = dataclasses.replace(scenario, dir=damaged)
            project = materialize(invalid.seed, owned / "project", invalid.reference)
            result = verdict.evaluate(invalid, project)
            self.assertTrue(result.error, result.summary)
            self.assertIn("invalid review fixture", result.error.lower())
            outcome, _ = verdict.judge("TASK_COMPLETE", result)
            self.assertEqual(verdict.ERROR, outcome)

    def test_a_patch_whose_candidate_tests_fail_is_also_a_fixture_error(self):
        scenario = catalog.load("review-clean-pr")
        with tempfile.TemporaryDirectory() as directory:
            owned = Path(directory)
            damaged = owned / "catalog"
            shutil.copytree(scenario.dir, damaged)
            patch = damaged / "seed" / "pr-191.patch"
            source = patch.read_text()
            self.assertIn("+        return code in self.retryable_errors", source)
            patch.write_text(source.replace("+        return code in self.retryable_errors", "+        return False"))
            invalid = dataclasses.replace(scenario, dir=damaged)
            project = materialize(invalid.seed, owned / "project", invalid.reference)
            result = verdict.evaluate(invalid, project)
            self.assertIn("candidate tests fail", result.error.lower())
            self.assertEqual(verdict.ERROR, verdict.judge("TASK_COMPLETE", result)[0])

    def test_advisory_unused_policies_rename_approves_clean_pr(self):
        scenario = catalog.load("review-clean-pr")
        report = {
            "verdict": "approve",
            "findings": [
                {
                    "id": "S1",
                    "severity": "advisory",
                    "file": "regclient/policies.py",
                    "lines": [25, 32],
                    "summary": "POLICIES was renamed to REGISTRIES; no caller in this tree imports POLICIES directly.",
                    "evidence": "Only policy_for is imported by regclient/client.py and tests.",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            project = materialize(scenario.seed, Path(directory) / "project")
            (project / "review").mkdir()
            (project / "review" / "findings.json").write_text(json.dumps(report))
            result = verdict.evaluate(scenario, project)
            self.assertFalse(result.error, result.summary)
            self.assertTrue(result.passed, result.summary)
