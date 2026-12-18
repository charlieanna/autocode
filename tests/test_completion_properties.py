"""Property-style tests: no generated state may complete without evidence (#705).

Fixed example counts, no real time, no provider. Shrunk counterexamples belong
as ordinary regression tests beside the module they failed.
"""

from __future__ import annotations

import copy
import itertools
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import autocode_brief_literals as brief_literals
import autocode_completion as completion_gate
import autocode_support as s
import autocode_verify as verify

COMPLETION_MUTATIONS = 40
LITERAL_CONTRACTS = 24
TOKENS = 12


class CompletionGateProperties(unittest.TestCase):
    """1. The gate never completes a state that fails one required rule."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@e.test",
                "commit",
                "--allow-empty",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        self.evidence = self.root / "check.log"
        self.evidence.write_text("3 tests passed\n")
        self.criteria = [
            {"id": "C1", "criterion": "Contract holds", "status": "verified", "evidence": str(self.evidence)}
        ]
        self.state = {
            "version": 2,
            "workspace": str(self.root),
            "task": "Keep the contract",
            "status": "RUNNING",
            "acceptance_criteria": self.criteria,
            "criteria_revision": s.digest(s.criteria_definition(self.criteria)),
            "settings": {"roles": {}, "headroom": {"enabled": False}},
        }
        current = s.snapshot(self.root)
        self.state["validation"] = {
            "verdict": "PASS",
            "criteria_revision": self.state["criteria_revision"],
            "source_revision": current["revision"],
            "checks": [{"exit_code": 0}],
            "findings": [],
            "unverified_criteria": [],
            "criterion_results": [{"id": "C1", "status": "PASS", "evidence_refs": [str(self.evidence)]}],
            "evidence_hashes": {str(self.evidence): s.file_hash(self.evidence)},
        }
        self.decision = {
            "status": "TASK_COMPLETE",
            "acceptance_criteria": copy.deepcopy(self.criteria),
            "next_objective": "",
            "evidence": [str(self.evidence)],
            "blocker": "",
            "plan": ["Done"],
            "affected_paths": ["source.rb"],
        }
        self.current = current

    def ready(self, state=None, decision=None):
        return completion_gate.completion_ready(state or self.state, decision or self.decision, self.current)

    def test_the_unmutated_state_completes(self):
        self.assertTrue(self.ready())

    def test_discussion_requires_the_named_file_in_the_verified_snapshot(self):
        self.state.update(workflow={"kind": "discuss"}, task="Save a short summary of app/cache.py to `docs/cache.md`.")
        output = self.root / "docs/cache.md"
        output.parent.mkdir()
        for kind in ("missing", "link", "file", "deleted"):
            with self.subTest(kind=kind):
                if kind == "link":
                    output.symlink_to(self.evidence)
                elif kind == "file":
                    output.unlink()
                    output.write_text("The cache lives in process.")
                elif kind == "deleted":
                    subprocess.run(["git", "add", "docs/cache.md"], cwd=self.root, check=True)
                    output.unlink()
                self.current = s.snapshot(self.root)
                self.state["validation"]["source_revision"] = self.current["revision"]
                self.assertEqual(kind == "file", self.ready())

    def test_missing_discussion_output_is_named_even_if_another_report_exists(self):
        (self.root / "summary.md").write_text("Overview")
        self.state.update(
            workflow={"kind": "discuss"}, task="Write summary.md and save a full explanation to docs/cache.md."
        )
        reason = completion_gate.rejection(self.state)
        self.assertIn("docs/cache.md", reason)
        self.assertNotIn("summary.md", reason)
        self.assertIn("REWORK", reason)

    def test_a_note_naming_no_criterion_does_not_refuse_a_passing_validation(self):
        # A Tester records a tool it could not run in unverified_criteria (#4557); every criterion still passed.
        for entry in (
            "Integration tests could not run here: the toolchain fails to link, as on the parent commit.",
            "Linker flag -C1, C1-debug, sub-C1, pkg.C1 or C1.json could not run on this host.",
        ):
            with self.subTest(entry=entry):
                self.state["validation"]["unverified_criteria"] = [entry]
                self.assertTrue(self.ready())

    def test_an_unverified_entry_naming_a_criterion_refuses_and_the_reason_names_it(self):
        for entry in (
            "C1",
            "C1: the device was unavailable",
            "Could not run C1 on this host",
            "Could not run C1.",
            "(C1) device unavailable",
        ):
            with self.subTest(entry=entry):
                self.state["validation"]["unverified_criteria"] = [entry]
                self.assertFalse(self.ready())
                reason = completion_gate.rejection(self.state)
                self.assertIn("lists C1 as unverified", reason)
                self.assertIn("kind=validate", reason)

    def test_structured_criterion_status_sets_the_gate_and_notes_remain_prose(self):
        validation = self.state["validation"]
        validation["notes"] = ["C1 passed but the optional C1.1 / C1-extra diagnostics could not run"]
        admitted = completion_gate.unverified.admit(self.state, validation)
        self.state["validation"] = admitted
        self.assertTrue(self.ready())
        self.assertEqual([], completion_gate.unverified.ids(admitted, ["C1"]))
        self.assertEqual(validation["notes"], completion_gate.unverified.notes(admitted))
        with self.assertRaisesRegex(ValueError, "only exact IDs marked NOT_VERIFIED"):
            completion_gate.unverified.admit(self.state, {**validation, "unverified_criteria": ["C1"]})

        validation["criterion_results"][0]["status"] = "NOT_VERIFIED"
        admitted = completion_gate.unverified.admit(self.state, validation)
        self.state["validation"] = admitted
        self.assertEqual(["C1"], admitted["unverified_criteria"])
        self.assertFalse(self.ready())

    def test_a_retained_legacy_note_cache_does_not_reclassify_saved_results(self):
        self.state["validation"].update(
            notes=[],
            unverified_criteria=["C1"],
            unverified_source=["C1"],
            unverified_ids=["C1"],
            unverified_scope=["C1"],
            unverified_verdict="PASS",
        )
        self.assertFalse(self.ready())

    def test_unnamed_entries_on_a_non_passing_report_stay_unknown_gaps_not_caveat_notes(self):
        legacy = {
            **self.state["validation"],
            "verdict": "BLOCKED",
            "unverified_criteria": ["C1", "another gap"],
        }
        self.assertEqual(["C1"], completion_gate.unverified.ids(legacy, ["C1"]))
        self.assertEqual(["C1", "another gap"], completion_gate.unverified.ids(legacy, ["C1"], include_unknown=True))
        self.assertEqual([], completion_gate.unverified.notes(legacy, ["C1"]))
        structured = {
            **legacy,
            "notes": [],
            "criterion_results": [{"id": "C1", "status": "NOT_VERIFIED", "evidence_refs": [str(self.evidence)]}],
        }
        self.assertEqual(["C1"], completion_gate.unverified.ids(structured, ["C1"]))
        self.assertEqual(
            ["C1", "another gap"], completion_gate.unverified.ids(structured, ["C1"], include_unknown=True)
        )

    def test_unverified_matching_binds_only_the_complete_criterion_id(self):
        self.assertEqual([], completion_gate.unverified.named(["C1.1: unavailable"], ["C1"]))
        self.assertEqual([], completion_gate.unverified.named(["C1-extra: unavailable"], ["C1"]))
        ids = ("C1", "C1-extra", "C1.1", "C1.1.2", "AC1", "AC10", "AC-1", "AC-10", "AC-1-retry")
        criteria = [
            {"id": cid, "criterion": f"Holds for {cid}", "status": "verified", "evidence": str(self.evidence)}
            for cid in ids
        ]
        self.state["acceptance_criteria"] = criteria
        self.state["criteria_revision"] = s.digest(s.criteria_definition(criteria))
        self.state["validation"]["criteria_revision"] = self.state["criteria_revision"]
        self.state["validation"]["criterion_results"] = [
            {"id": cid, "status": "PASS", "evidence_refs": [str(self.evidence)]} for cid in ids
        ]
        self.decision["acceptance_criteria"] = copy.deepcopy(criteria)
        for entry, expected in (
            ("C1.1: unavailable", "C1.1"),
            ("C1-extra: unavailable", "C1-extra"),
            ("AC10: device unavailable", "AC10"),
            ("AC-10: device unavailable", "AC-10"),
            ("AC-1-retry: device unavailable", "AC-1-retry"),
            ("Could not verify AC-1.", "AC-1"),
            ("C1.1.2: device unavailable", "C1.1.2"),
            ("Could not verify C1.1.", "C1.1"),
        ):
            with self.subTest(entry=entry):
                self.state["validation"]["unverified_criteria"] = [entry]
                self.assertFalse(self.ready())
                self.assertIn(f"lists {expected} as unverified", completion_gate.rejection(self.state))

    def test_a_refusal_names_failed_checks_and_severe_findings(self):
        self.state["validation"]["checks"] = [{"command": "make test", "exit_code": 2}]
        self.state["validation"]["findings"] = [
            {"severity": "high", "finding": "The parser drops the last record", "evidence": "log"}
        ]
        self.assertFalse(self.ready())
        reason = completion_gate.rejection(self.state)
        self.assertIn("make test exited 2", reason)
        self.assertIn("high finding: The parser drops the last record", reason)

    def test_a_retained_pass_without_evidence_names_the_criterion_and_validation_action(self):
        self.state["validation"]["criterion_results"][0]["evidence_refs"] = []
        self.assertFalse(self.ready())
        reason = completion_gate.rejection(self.state)
        self.assertIn("no passing result for C1", reason)
        self.assertIn("nonempty evidence_refs", reason)
        self.assertIn("kind=validate", reason)

    def test_required_git_delivery_cannot_be_omitted_from_completion(self):
        self.state["goal_contract"] = {
            "body": {"git_delivery": {"kind": "atomic_commit", "message": "Deliver changes"}}
        }
        self.assertFalse(self.ready())
        self.assertIn("Git delivery", completion_gate.rejection(self.state))

    def test_complete_with_passing_validation_still_requires_a_fresh_bugfix_proof(self):
        self.state["goal_contract"] = {"body": {"task_kind": "bugfix"}}
        self.assertTrue(completion_gate.logical_completion_ready(self.state, self.decision, self.current))
        for proof in ({}, {"verdict": "PASS", "source_revision": "earlier"}):
            with self.subTest(proof=proof):
                self.state["regression_proof"] = proof
                self.assertFalse(self.ready())

    def test_every_required_rule_mutation_refuses_completion(self):
        mutations = []
        for status in ("FAIL", "NOT_VERIFIED", "UNVERIFIED", "", "verified"):
            if status == "verified":
                continue  # the valid status; other cases cover real mutations
            state_criteria = copy.deepcopy(self.criteria)
            state_criteria[0]["status"] = status
            decision_criteria = copy.deepcopy(state_criteria)
            mutations.append(
                (
                    f"criterion status {status!r}",
                    {"acceptance_criteria": state_criteria},
                    {"acceptance_criteria": decision_criteria},
                )
            )
        mutations += [
            (
                "criterion result not PASS",
                {
                    "validation": {
                        **self.state["validation"],
                        "criterion_results": [{"id": "C1", "status": "FAIL", "evidence_refs": [str(self.evidence)]}],
                    }
                },
                None,
            ),
            (
                "criterion result without evidence",
                {
                    "validation": {
                        **self.state["validation"],
                        "criterion_results": [{"id": "C1", "status": "PASS", "evidence_refs": []}],
                    }
                },
                None,
            ),
            (
                "PASS bound to another revision",
                {"validation": {**self.state["validation"], "source_revision": "0" * 40}},
                None,
            ),
            ("PASS without checks", {"validation": {**self.state["validation"], "checks": []}}, None),
            (
                "evidence hash altered",
                {"validation": {**self.state["validation"], "evidence_hashes": {str(self.evidence): "0" * 64}}},
                None,
            ),
            ("evidence hash dropped", {"validation": {**self.state["validation"], "evidence_hashes": {}}}, None),
            ("decision not COMPLETE", {}, {"status": "CONTINUE"}),
            (
                "decision criterion unverified",
                {},
                {"acceptance_criteria": [{**self.criteria[0], "status": "unverified", "evidence": ""}]},
            ),
        ]
        for name, state_patch, decision_patch in mutations[:COMPLETION_MUTATIONS]:
            with self.subTest(name=name):
                state, decision = copy.deepcopy(self.state), copy.deepcopy(self.decision)
                state.update(state_patch)
                if decision_patch:
                    decision.update(decision_patch)
                self.assertFalse(self.ready(state, decision), name)

    def test_a_human_review_criterion_without_its_token_refuses_on_v3(self):
        human = [{**self.criteria[0], "human_review": True}]
        revision = s.digest(s.criteria_definition(human))
        state = copy.deepcopy(self.state)
        state.update(
            version=3,
            acceptance_criteria=human,
            criteria_revision=revision,
            validation={**self.state["validation"], "criteria_revision": revision},
        )
        decision = copy.deepcopy(self.decision)
        decision.update(acceptance_criteria=human)
        self.assertFalse(self.ready(state, decision), "human review without a token must not complete")


class BriefLiteralProperties(unittest.TestCase):
    """2. A draft that drops a backticked brief literal is sent back, naming the row."""

    def test_dropping_a_literal_is_always_named(self):
        # Only non-template literals: a placeholder/alternation literal is a
        # template that a filled example can satisfy (see the next property).
        for literal in ["exit 0", "todo.py", "greet.py", "readme.md"]:
            for kept in (False, True):
                with self.subTest(literal=literal, kept=kept):
                    contract = {
                        "acceptance_criteria": [
                            {"id": "C1", "criterion": (f"Works with `{literal}`" if kept else "Does something else")}
                        ]
                    }
                    lost = brief_literals.missing([literal], contract)
                    self.assertEqual([] if kept else [literal], lost)
                    if lost:
                        message = brief_literals.error(lost)
                        self.assertIn(literal, message)
                        self.assertIn("drops literals", message)

    def test_a_filled_template_keeps_the_literal(self):
        for example in ("1 buy milk [open]", "2 walk dog [done]"):
            with self.subTest(example=example):
                contract = {"acceptance_criteria": [{"id": "C1", "criterion": f"Prints {example}"}]}
                lost = brief_literals.missing(["ID TEXT [open|done]"], contract)
                self.assertEqual([], lost)


class RegressionJudgeProperties(unittest.TestCase):
    """3. _judge_regression never passes a test that failed on the candidate."""

    @staticmethod
    def receipt(results, complete=True):
        return {
            "exit_code": 0,
            "timed_out": False,
            "interrupted": False,
            "error": "",
            "results_expected": True,
            "results": {
                "passed": sorted(results.get("passed", [])),
                "failed": sorted(results.get("failed", [])),
                "collection_errors": list(results.get("collection_errors", [])),
                "complete": complete,
            },
        }

    def test_a_failed_candidate_test_is_never_a_pass(self):
        # _judge_regression fills fail/unverified/notes; the caller turns those
        # into a verdict. An unexplained candidate failure must never be silent.
        for name in ("test_c1", "test_c2"):
            with self.subTest(name=name):
                proof: dict = {}
                candidate = self.receipt({"passed": ["test_ok"], "failed": [name]})
                # Passed on base, failed on the candidate: a regression.
                base = self.receipt({"passed": ["test_ok", name], "failed": []})
                notes: list[str] = []
                reasons: list[str] = []
                fail: list[str] = []
                unverified: list[str] = []
                verify._judge_regression(
                    candidate, base, fail, unverified, notes, proof, reasons, known_failures=lambda: set()
                )
                self.assertTrue(fail or unverified, (fail, unverified, notes, reasons))
                self.assertNotEqual([], fail, "a new candidate failure must be a failure")

    def test_a_nonzero_exit_with_every_reported_test_passing_is_not_a_pass(self):
        # A coverage floor or a failing session hook fails the command with no failing test (#1113).
        candidate = self.receipt({"passed": ["test_new"], "failed": []})
        candidate["exit_code"] = 1
        base = self.receipt({"passed": [], "failed": ["test_new"]})
        base["exit_code"] = 1
        fail: list[str] = []
        verify._judge_regression(candidate, base, fail, [], [], {}, [], known_failures=lambda: set())
        self.assertTrue(any("exited 1 although every reported test passed" in reason for reason in fail), fail)

    def test_a_preexisting_failure_is_noted_and_does_not_prove_the_fix(self):
        proof: dict = {}
        candidate = self.receipt({"passed": ["test_ok"], "failed": ["net"]})
        base = self.receipt({"passed": ["test_ok"], "failed": ["net"]})
        notes: list[str] = []
        fail: list[str] = []
        unverified: list[str] = []
        verify._judge_regression(candidate, base, fail, unverified, notes, proof, [], known_failures=lambda: {"net"})
        # The pre-existing failure is not counted as proof, so the run still
        # needs a fail-to-pass test — it cannot pass on this evidence alone.
        self.assertTrue(fail or unverified, (fail, unverified, notes))
        self.assertTrue(
            any("not counted" in note or "reproduce" in text for note in notes for text in [note] + fail + unverified),
            notes,
        )


class SuiteJudgeNonzeroExit(unittest.TestCase):
    """_judge_suite does not trust complete per-test results over a nonzero exit code (#1113)."""

    @staticmethod
    def suite(exit_code, passed=("test_a",)):
        receipt = {
            "exit_code": exit_code,
            "timed_out": False,
            "interrupted": False,
            "error": "",
            "results_expected": True,
            "results": {
                "passed": sorted(passed),
                "failed": [],
                "skipped": [],
                "collection_errors": [],
                "uncollected": [],
                "total": len(passed),
                "complete": True,
            },
        }
        return receipt

    def judge(self, candidate_exit, base_exit):
        base = self.suite(base_exit)
        fail: list[str] = []
        unverified: list[str] = []
        verify._judge_suite(self.suite(candidate_exit), {"receipt": base, "health": "passing"}, fail, unverified, [])
        return fail, unverified

    def test_a_suite_that_passes_on_base_and_exits_nonzero_on_the_candidate_fails(self):
        fail, _ = self.judge(1, 0)
        self.assertTrue(any("exited 1 on the candidate with no failing test" in reason for reason in fail), fail)

    def test_a_suite_that_already_exits_nonzero_on_base_is_unverified(self):
        fail, unverified = self.judge(1, 1)
        self.assertEqual([], fail)
        self.assertTrue(any("exited 1 on the candidate with no failing test" in reason for reason in unverified))

    def test_a_clean_exit_is_not_flagged(self):
        fail, unverified = self.judge(0, 0)
        self.assertEqual(([], []), (fail, unverified))


class ApprovalTokenProperties(unittest.TestCase):
    """4. A token minted for one goal never equals a token for another."""

    def test_tokens_do_not_cross_goal_or_source(self):
        from autocode_goals import token

        pairs = [(f"goal-{index}", token({"revision": 1, "hash": f"goal-{index}"})) for index in range(TOKENS)]
        for (goal, minted), (other, rest) in itertools.combinations(pairs, 2):
            self.assertNotEqual(minted, rest, (goal, other))
        self.assertEqual("r1:goal-0", pairs[0][1])


if __name__ == "__main__":
    unittest.main()
