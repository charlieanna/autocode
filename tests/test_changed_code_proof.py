"""Measurement custody is reusable independently of policy verdict or reviewer authority."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

import autocode_changed_code_evidence as policy
import autocode_changed_code_proof as proof_policy
import autocode_changed_code_review as review
import autocode_changed_code_review_application as review_application
from autocode_util import file_hash

from .test_command_receipt import guarded_command_receipt


@unittest.skipUnless(
    hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"), "POSIX descriptor-anchored capture custody"
)
class ChangedCodeProofTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="changed-code-proof-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.product = self.root / "calc.py"
        self.product.write_text("def value(n):\n    return n + 1\n")
        self.coverage_path = self.root / "coverage.json"
        self.coverage_path.write_text(json.dumps({"files": {"calc.py": {"executed_lines": [2], "missing_lines": []}}}))
        self.coverage_receipt = self.receipt("coverage", 0)
        self.mutation_receipt = self.receipt("mutant", 0)
        self.inventory = [{"path": "calc.py", "sha256": file_hash(self.product), "lines": [2]}]
        common = {"source_revision": "source-one", "proof_context": "context-one"}
        coverage = {**common, "files": [{**self.inventory[0], "executed_lines": [2]}]}
        mutation = {
            **common,
            "files": [
                {
                    "path": "calc.py",
                    "sha256": file_hash(self.product),
                    "mutants": [
                        {
                            "line": 2,
                            "outcome": "survived",
                            "failed_tests": [],
                            "evidence": [self.mutation_receipt["output"]],
                        }
                    ],
                }
            ],
        }
        self.inputs = {"inventory": self.inventory, "coverage": coverage, "mutation": mutation}
        self.assessment = policy.assess(self.inventory, coverage, mutation, **common)
        self.result = {
            "source_revision": "source-one",
            "verdict": "PASS",
            "changed_code_inputs": copy.deepcopy(self.inputs),
            "changed_code_evidence": copy.deepcopy(self.assessment),
            "changed_code_receipts": [self.coverage_receipt, self.mutation_receipt],
            "diff_coverage": {
                "collected": True,
                "report_path": str(self.coverage_path),
                "report_sha256": file_hash(self.coverage_path),
                "command_outputs": [self.coverage_receipt["output"]],
            },
        }
        self.path = self.root / "proof.json"
        self.path.write_text(json.dumps(self.result))
        self.proof = {**copy.deepcopy(self.result), "path": str(self.path), "receipt_sha256": file_hash(self.path)}
        self.review = self.root / "tester.json"
        self.review.write_text("Independent source-bound review.\n")
        gap = self.assessment["obligations"][0]
        self.exception = {
            **common,
            **{key: gap[key] for key in ("gap_id", "path", "sha256", "line")},
            "accepted": True,
            "reason": "Independent inspection establishes this exact mutant is equivalent.",
            "evidence": [str(self.product), str(self.review)],
            "reviewer": {"stage": "tester", "role": "tester", "output": str(self.review)},
        }
        self.validation = {
            "source_revision": "source-one",
            "reviewer_role": "tester",
            "changed_code_decisions": [self.exception],
            "evidence_hashes": {str(path): file_hash(path) for path in (self.product, self.review)},
        }

    def receipt(self, name, code):
        path = self.root / (name + ".log")
        path.write_text("Complete synthetic command capture " + name)
        return guarded_command_receipt(
            {
                "command": "python -m unittest tests.test_value",
                "output": str(path),
                "output_sha256": file_hash(path),
                "exit_code": code,
                "timed_out": False,
                "interrupted": False,
            }
        )

    def test_unavailable_refresh_blocks_completion_even_with_otherwise_accepted_line_reasons(self):
        self.assertEqual("PASS", proof_policy.reviewed(self.proof, [self.exception])["status"])
        for failure in ({"reason": "reference timed out", "command_outputs": []}, {}, None, "invalid"):
            with self.subTest(failure=failure):
                proof = copy.deepcopy(self.proof)
                proof["changed_code_inputs"]["mutation_refresh_failure"] = failure
                assessed = proof_policy.reviewed(proof, [self.exception])
                self.assertEqual("UNVERIFIED", assessed["status"])
                self.assertIn("Mutation refresh", assessed["reason"])

    def test_failed_reference_outputs_are_part_of_the_authenticated_command_inventory(self):
        receipt = self.receipt("failed-reference", 1)
        self.result["changed_code_receipts"].append(receipt)
        self.result["changed_code_inputs"]["command_outputs"] = [
            row["output"] for row in self.result["changed_code_receipts"]
        ]
        self.result["changed_code_inputs"]["mutation_refresh_failure"] = {
            "reason": "reference unavailable",
            "command_outputs": [receipt["output"]],
        }

        def pinned():
            self.path.write_text(json.dumps(self.result))
            return {**copy.deepcopy(self.result), "path": str(self.path), "receipt_sha256": file_hash(self.path)}

        self.assertTrue(proof_policy.intact(pinned(), self.result))
        self.result["changed_code_inputs"]["mutation_refresh_failure"]["command_outputs"] = ["missing-capture.log"]
        self.assertFalse(proof_policy.intact(pinned(), self.result))
        for failure in (None, [], {"command_outputs": [None]}, {"command_outputs": {}}):
            self.result["changed_code_inputs"]["mutation_refresh_failure"] = failure
            self.assertFalse(proof_policy.intact(pinned(), self.result))

    def test_tester_can_cite_a_current_killed_mutant_capture(self):
        killed = self.receipt("adjacent-mutant", 1)
        output = killed["output"]
        self.result["changed_code_inputs"]["mutation"]["files"][0]["mutants"].append(
            {
                "line": 3,
                "end_line": 3,
                "operator": "constant_return",
                "outcome": "killed",
                "failed_tests": ["test_value"],
                "evidence": [output],
            }
        )
        self.result["changed_code_receipts"].append(killed)
        self.path.write_text(json.dumps(self.result))
        proof = {**copy.deepcopy(self.result), "path": str(self.path), "receipt_sha256": file_hash(self.path)}
        schema = self.root / "schema.json"
        schema.write_text(
            json.dumps(
                review.generation_schema({"properties": {review.FIELD: review.SCHEMA}}, self.assessment, "tester")
            )
        )
        record = {
            "stage": "tester",
            "role": "tester",
            "source_revision": "source-one",
            "output": str(self.review),
            "schema": str(schema),
            "changed_files": [],
        }
        value = {
            "verdict": "PASS",
            "checks": [],
            "evidence_hashes": {},
            review.FIELD: [
                {
                    "gap_id": self.exception["gap_id"],
                    "source_line": self.exception.get("source_line", ""),
                    "decision": "accept",
                    "reason_kind": "equivalent_mutant",
                    "reason": self.exception["reason"],
                    "evidence_refs": [str(self.path), output],
                }
            ],
        }

        def accept():
            review_application.accept(
                {"regression_proof": proof},
                value,
                record,
                self.root,
                pin=lambda paths: {path: file_hash(self.root / path) for path in paths},
            )

        accept()
        self.assertEqual(killed["output_sha256"], value["evidence_hashes"][output])
        self.assertEqual([str(self.path), output], value["changed_code_decisions"][0]["evidence"])
        refs = value[review.FIELD][0]["evidence_refs"]
        refs[:] = [self.path.name, Path(output).name]
        accept()
        self.assertEqual([str(self.path), output], value["changed_code_decisions"][0]["evidence"])
        refs[1] = "./" + Path(output).name
        with self.assertRaisesRegex(ValueError, "unauthenticated evidence"):
            accept()
        refs[:] = [str(self.path), output]
        foreign = self.receipt("other-mutant", 1)["output"]
        value[review.FIELD][0]["evidence_refs"][1] = foreign
        with self.assertRaisesRegex(ValueError, "unauthenticated evidence"):
            accept()
        value[review.FIELD][0]["evidence_refs"][1] = output
        for path in (Path(output), self.path):
            with self.subTest(tampered=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b"changed")
                with self.assertRaisesRegex(ValueError, "unauthenticated evidence"):
                    accept()
                path.write_bytes(original)

    def test_each_gap_shows_its_line_read_from_the_exact_measured_bytes(self):
        """The Tester sees the text of the line each handle binds, and reassessment keeps it (#2977)."""
        texts = proof_policy.line_texts(self.root, self.inventory)
        self.assertEqual({"calc.py": {"sha256": file_hash(self.product), "lines": {"2": "return n + 1"}}}, texts)
        for inventory in (
            [{**self.inventory[0], "sha256": "b" * 64}],  # other bytes than the measured file
            [{**self.inventory[0], "path": "missing.py"}],
            [{**self.inventory[0], "path": "../calc.py"}],
            None,
        ):
            with self.subTest(inventory=inventory):
                self.assertEqual({}, proof_policy.line_texts(self.root, inventory))
        proof = copy.deepcopy(self.proof)
        proof["changed_code_inputs"]["line_texts"] = texts
        reviewed = proof_policy.reviewed(proof, [])
        self.assertEqual("return n + 1", reviewed["obligations"][0]["source_line"])
        self.assertNotIn("source_line", proof_policy.reviewed(self.proof, [])["obligations"][0])

    def test_valid_unverified_gaps_reuse_measurement_without_claiming_ready(self):
        before = copy.deepcopy((self.proof, self.result))
        self.assertEqual("UNVERIFIED", self.assessment["status"])
        self.assertTrue(proof_policy.intact(self.proof, self.result))
        self.assertFalse(proof_policy.ready(self.proof, self.result, None))
        self.assertEqual(before, (self.proof, self.result))
        for value in ("PASS", "UNVERIFIED", "FAIL"):
            proof = {**self.proof, "verdict": value}
            result = {**self.result, "verdict": value}
            self.assertTrue(proof_policy.intact(proof, result))

    def test_unavailable_instrumentation_without_measurement_claims_remains_reusable(self):
        inputs = copy.deepcopy(self.inputs)
        inputs["coverage"]["files"] = []
        inputs["mutation"]["files"] = []
        assessment = policy.assess(
            inputs["inventory"],
            inputs["coverage"],
            inputs["mutation"],
            source_revision="source-one",
            proof_context="context-one",
        )
        result = {
            **self.result,
            "changed_code_inputs": inputs,
            "changed_code_evidence": assessment,
            "changed_code_receipts": [],
            "diff_coverage": {"collected": False, "note": "No available tool"},
        }
        proof = {
            **self.proof,
            "changed_code_inputs": copy.deepcopy(inputs),
            "changed_code_evidence": copy.deepcopy(assessment),
        }
        self.assertTrue(proof_policy.intact(proof, result))
        self.assertFalse(proof_policy.ready(proof, result, None))

    def test_changed_missing_or_redirected_coverage_artifact_refuses_reuse(self):
        original = self.coverage_path.read_bytes()
        for change in ("changed", "missing", "symlink"):
            with self.subTest(change=change):
                self.coverage_path.write_bytes(original)
                if change == "changed":
                    self.coverage_path.write_text("{}")
                else:
                    self.coverage_path.unlink()
                    if change == "symlink":
                        alternate = self.root / "alternate.json"
                        alternate.write_bytes(original)
                        self.coverage_path.symlink_to(alternate)
                self.assertFalse(proof_policy.intact(self.proof, self.result))
                if self.coverage_path.is_symlink():
                    self.coverage_path.unlink()

    def test_missing_coverage_pin_cannot_authenticate_a_measured_statement_map(self):
        for field in ("report_sha256", "report_path"):
            result = copy.deepcopy(self.result)
            result["diff_coverage"].pop(field)
            with self.subTest(field=field):
                self.assertFalse(proof_policy.intact(self.proof, result))

    def test_changed_command_output_or_custody_pin_refuses_reuse(self):
        for number in (0, 1):
            for field in ("output_sha256", "supervision_sha256"):
                result = copy.deepcopy(self.result)
                result["changed_code_receipts"][number][field] = "0" * 64
                with self.subTest(number=number, field=field):
                    self.assertFalse(proof_policy.intact(self.proof, result))
        Path(self.mutation_receipt["output"]).unlink()
        self.assertFalse(proof_policy.intact(self.proof, self.result))

    def test_missing_measurement_command_cannot_leave_normalized_claims_authoritative(self):
        for receipts in (None, [], [self.coverage_receipt], [self.mutation_receipt]):
            result = {**self.result, "changed_code_receipts": receipts}
            with self.subTest(receipts=receipts):
                self.assertFalse(proof_policy.intact(self.proof, result))

    def test_full_ordered_command_inventory_is_bound_even_beyond_referenced_observations(self):
        inputs = copy.deepcopy(self.inputs)
        inputs["command_outputs"] = [row["output"] for row in self.result["changed_code_receipts"]]
        result = {**self.result, "changed_code_inputs": inputs}
        proof = {**self.proof, "changed_code_inputs": copy.deepcopy(inputs)}
        self.assertTrue(proof_policy.intact(proof, result))
        reversed_receipts = list(reversed(result["changed_code_receipts"]))
        self.assertFalse(proof_policy.intact(proof, {**result, "changed_code_receipts": reversed_receipts}))
        extra = self.receipt("unreferenced", 0)
        self.assertFalse(
            proof_policy.intact(proof, {**result, "changed_code_receipts": [*result["changed_code_receipts"], extra]})
        )

    def test_altered_normalized_inputs_or_legacy_absence_refuses_reuse(self):
        result = copy.deepcopy(self.result)
        result["changed_code_inputs"]["inventory"][0]["lines"] = [3]
        self.assertFalse(proof_policy.intact(self.proof, result))
        for value in (None, [], "old summary"):
            result = {**self.result, "changed_code_inputs": value}
            self.assertFalse(proof_policy.intact(self.proof, result))
        self.assertFalse(proof_policy.intact({}, {}))

    def test_current_pinned_independent_reason_closes_only_its_exact_gap(self):
        before = copy.deepcopy((self.proof, self.result, self.validation))
        self.assertTrue(proof_policy.ready(self.proof, self.result, self.validation))
        self.assertEqual(before, (self.proof, self.result, self.validation))
        for role in ("tester", "task_planner"):
            self.assertTrue(proof_policy.ready(self.proof, self.result, {**self.validation, "reviewer_role": role}))
        for key, value in (("source_revision", "other"), ("proof_context", "other"), ("line", 3), ("accepted", False)):
            validation = copy.deepcopy(self.validation)
            validation["changed_code_decisions"][0][key] = value
            with self.subTest(key=key):
                self.assertFalse(proof_policy.ready(self.proof, self.result, validation))

    def test_stale_source_builder_role_or_missing_review_pins_cannot_approve_reason(self):
        for patch in (
            {"source_revision": "old"},
            {"reviewer_role": "builder"},
            {"reviewer_role": "self_check"},
            {"evidence_hashes": {}},
            {"changed_code_decisions": []},
        ):
            with self.subTest(patch=patch):
                self.assertFalse(proof_policy.ready(self.proof, self.result, {**self.validation, **patch}))
        for change in ("changed", "missing"):
            with self.subTest(change=change):
                if change == "changed":
                    self.review.write_text("Different decision.")
                else:
                    self.review.unlink()
                self.assertFalse(proof_policy.ready(self.proof, self.result, self.validation))

    def test_demonstrated_mutation_needs_no_exception_but_still_needs_custody(self):
        inputs = copy.deepcopy(self.inputs)
        mutant = inputs["mutation"]["files"][0]["mutants"][0]
        killed = self.receipt("observed-failure", 1)
        mutant.update(
            outcome="killed", failed_tests=["tests.test_value.Value.test_boundary"], evidence=[killed["output"]]
        )
        common = {"source_revision": "source-one", "proof_context": "context-one"}
        assessment = policy.assess(inputs["inventory"], inputs["coverage"], inputs["mutation"], **common)
        result = {
            **self.result,
            "changed_code_inputs": inputs,
            "changed_code_evidence": assessment,
            "changed_code_receipts": [self.coverage_receipt, killed],
        }
        proof = {
            **self.proof,
            "changed_code_inputs": copy.deepcopy(inputs),
            "changed_code_evidence": copy.deepcopy(assessment),
        }
        self.assertEqual("PASS", assessment["status"])
        self.assertTrue(proof_policy.ready(proof, result, None))
        Path(killed["output"]).write_text("Changed capture.")
        self.assertFalse(proof_policy.ready(proof, result, None))

    def test_retention_context_projects_out_only_the_candidate_trees_own_digest(self):
        context = {
            "test_command": "python -m unittest",
            "contract_identity": "contract",
            "cases_identity": "cases",
            "identity": {
                "source_revision": "one",
                "source_metadata": "metadata",
                "runtime_sources": "runtime",
                "dependencies": ["deps"],
                "reuse_supported": True,
            },
        }
        projected = proof_policy.retention_context(context)
        self.assertEqual({"runtime_sources", "dependencies", "reuse_supported"}, set(projected["identity"]))
        self.assertEqual(context["test_command"], projected["test_command"])
        # A Builder edit changes only the two projected fields; everything else still refuses retention.
        edited = {**context, "identity": {**context["identity"], "source_revision": "two", "source_metadata": "other"}}
        self.assertEqual(projected, proof_policy.retention_context(edited))
        for key, value in (("runtime_sources", "other"), ("dependencies", []), ("reuse_supported", False)):
            with self.subTest(key=key):
                changed = {**context, "identity": {**context["identity"], key: value}}
                self.assertNotEqual(projected, proof_policy.retention_context(changed))
        self.assertNotEqual(projected, proof_policy.retention_context({**context, "test_command": "other"}))
        self.assertNotEqual(projected, proof_policy.retention_context({**context, "cases_identity": "other"}))
        self.assertEqual(None, proof_policy.retention_context(None))

    def test_same_source_study_context_projects_out_case_scope_without_relaxing_retention_context(self):
        context = {
            "test_command": "python -m unittest",
            "contract_identity": "contract",
            "cases_identity": "m1-cases",
            "preserve_only": False,
            "identity": {
                "source_revision": "rev-1",
                "source_metadata": "meta-1",
                "runtime_sources": "runtime",
                "dependencies": ["deps"],
                "reuse_supported": True,
            },
        }
        widened = {**context, "cases_identity": "m1-m2-cases", "preserve_only": True}
        self.assertEqual(
            proof_policy.same_source_study_context(context),
            proof_policy.same_source_study_context(widened),
        )
        self.assertNotEqual(proof_policy.retention_context(context), proof_policy.retention_context(widened))
        for key, value in (("test_command", "other"), ("contract_identity", "other")):
            with self.subTest(key=key):
                self.assertNotEqual(
                    proof_policy.same_source_study_context(context),
                    proof_policy.same_source_study_context({**context, key: value}),
                )
        self.assertEqual(None, proof_policy.same_source_study_context(None))

    def test_retention_identity_binds_every_input_except_the_changed_product_files(self):
        files = {"calc.py": "product", "other.py": "untouched", "tests/test_calc.py": "test", "data.json": "fixture"}
        base = proof_policy.retention_identity(files, [("calc.py", "modified")])
        self.assertEqual(
            base, proof_policy.retention_identity({**files, "calc.py": "edited"}, [("calc.py", "modified")])
        )
        for name in ("other.py", "tests/test_calc.py", "data.json"):
            with self.subTest(name=name):
                self.assertNotEqual(
                    base, proof_policy.retention_identity({**files, name: "changed"}, [("calc.py", "modified")])
                )
        # A different set of changed product files is a different binding: nothing transfers by luck.
        self.assertNotEqual(
            base, proof_policy.retention_identity(files, [("calc.py", "modified"), ("other.py", "modified")])
        )

    def test_self_custody_authenticates_the_prior_proof_against_itself(self):
        self.assertTrue(proof_policy.self_custody(self.proof))
        capture = Path(self.mutation_receipt["output"])
        original = capture.read_bytes()
        for damage in ("capture", "artifact", "study", "receipts", "missing"):
            with self.subTest(damage=damage):
                proof = copy.deepcopy(self.proof)
                if damage == "capture":
                    capture.write_text("tampered")
                elif damage == "artifact":
                    self.path.write_text(json.dumps({**self.result, "verdict": "FAIL"}))
                elif damage == "study":
                    proof["mutation_check"] = {"collected": True}
                elif damage == "receipts":
                    proof["changed_code_receipts"] = []
                else:
                    proof.pop("path")
                self.assertFalse(proof_policy.self_custody(proof))
                capture.write_bytes(original)
                self.path.write_text(json.dumps(self.result))
        self.assertTrue(proof_policy.self_custody(self.proof))

    def no_site_proof(self, outcome=None):
        """A chubby-shaped proof: engine.py:3 is a no-site line, engine.py:5 carries a killed mutant.

        ``outcome`` replaces the line-5 mutant's outcome, or adds a line-3 mutant when it is a budget
        or survivor observation, so the same fixture exercises the lines that must NOT auto-settle.
        """
        common = {"source_revision": "source-one", "proof_context": "context-one"}
        digest = "a" * 64
        inventory = [{"path": "engine.py", "sha256": digest, "lines": [3, 5]}]
        coverage = {**common, "files": [{"path": "engine.py", "sha256": digest, "executed_lines": [3, 5]}]}
        mutants = [{"line": 5, "outcome": "killed", "failed_tests": ["test_engine"], "evidence": ["receipt:m5"]}]
        if outcome is not None:
            mutants.append({"line": 3, "outcome": outcome, "failed_tests": [], "evidence": []})
        mutation = {**common, "files": [{"path": "engine.py", "sha256": digest, "mutants": mutants}]}
        inputs = {"inventory": inventory, "coverage": coverage, "mutation": mutation}
        assessment = policy.assess(inventory, coverage, mutation, **common)
        return {**common, "verdict": "PASS", "changed_code_inputs": inputs, "changed_code_evidence": assessment}

    def test_runner_settles_a_no_site_line_and_the_tester_veto_reopens_it(self):
        import autocode_changed_code_rework as rework

        proof = self.no_site_proof()
        settled = proof_policy.reviewed(proof, [])
        # The runner records the no-site reason itself: the PASS no longer needs a model decision.
        self.assertEqual("PASS", settled["status"])
        no_site = settled["obligations"][0]
        self.assertEqual(3, no_site["line"])
        self.assertEqual("excepted", no_site["status"])
        self.assertEqual(policy.RUNNER_NO_SITE, no_site["fallback"])
        self.assertEqual([], no_site["mutation_outcomes"])

        # The demand path no longer asks the Tester to decide the settled no-site line on a PASS.
        offer = review.generation_schema(
            {"properties": {review.FIELD: review.SCHEMA}}, proof["changed_code_evidence"], "tester"
        )
        self.assertEqual([], review.tester_only_gaps(settled, [], offer, "tester"))
        schema = self.root / "no-site.schema.json"
        schema.write_text(json.dumps(offer))
        state = {"regression_proof": {"changed_code_evidence": settled, "path": "/run/proof.json"}}
        record = {"stage": "tester", "source_revision": "source-one", "schema": str(schema)}
        self.assertIsNone(
            review_application.require_tester_decisions(
                state, {"verdict": "PASS", "changed_code_exceptions": []}, record
            )
        )

        # An explicit Tester reject vetoes the machine reason and routes back through the existing rework.
        common = {"source_revision": "source-one", "proof_context": "context-one"}
        reject = {
            **common,
            **{key: no_site[key] for key in ("gap_id", "path", "sha256", "line")},
            "accepted": False,
            "reason": "This import is read at load time; add a test that fails without it.",
            "evidence": ["/run/tester.json"],
        }
        reopened = proof_policy.reviewed(proof, [reject])
        self.assertEqual("UNVERIFIED", reopened["status"])
        self.assertEqual("reason_required", reopened["obligations"][0]["status"])
        rework_state = {
            "status": "RUNNING",
            "iteration": 1,
            "regression_proof": {**proof, "changed_code_evidence": reopened},
            "current_task": {"id": "task-1"},
            "goal_contract": {"hash": "h" * 64, "revision": 1},
        }
        rework_record = {
            "stage": "tester",
            "role": "tester",
            "source_revision": "source-one",
            "output": "/run/tester.json",
        }
        self.assertTrue(rework.route(rework_state, rework_record, investigation_enabled=False, rejected=[reject]))
        self.assertEqual("builder", rework_state["next_stage"])
        self.assertEqual("builder", rework_state["regression_proofs"][-1]["action"])

    def test_runner_never_settles_a_budget_or_survivor_line(self):
        for outcome in ("not_run", "survived"):
            with self.subTest(outcome=outcome):
                proof = self.no_site_proof(outcome)
                assessed = proof_policy.reviewed(proof, [])
                self.assertEqual("UNVERIFIED", assessed["status"])
                self.assertEqual("reason_required", assessed["obligations"][0]["status"])
                self.assertTrue(assessed["obligations"][0]["mutation_outcomes"])


class SelectedTestsTests(unittest.TestCase):
    """The mutation check runs the proof command the runner can narrow to the observed proving tests."""

    GATE = "/opt/py/bin/python project_gate.py"
    SUITE = "/opt/py/bin/python -m unittest discover -v -s tests"
    REGRESSION = "/opt/py/bin/python -m unittest -v test_greet.py"

    def result(self, suite, regression, suite_passed, regression_passed):
        return {
            "framework": {"name": "unittest"},
            "commands": {"suite": suite, "regression": regression},
            "checks": {
                "suite_on_candidate": {"results": {"passed": suite_passed}},
                "regression_on_candidate": {"results": {"passed": regression_passed}},
            },
        }

    def test_observed_regression_tests_are_preferred_to_a_narrowable_suite(self):
        result = self.result(self.SUITE, self.REGRESSION, ["tests.test_greet.T.test_ada"], ["test_greet.T.test_ada"])
        self.assertEqual((None, self.REGRESSION, ["test_greet.T.test_ada"]), proof_policy.selected_tests(None, result))

    def test_a_narrowable_suite_remains_the_fallback_for_unavailable_regression_selection(self):
        for command, passed in ((self.REGRESSION, []), (self.GATE, ["test_greet.T.test_ada"]), (None, [])):
            with self.subTest(command=command, passed=passed):
                result = self.result(self.SUITE, command, ["tests.test_greet.T.test_ada"], passed)
                self.assertEqual(
                    (None, self.SUITE, ["tests.test_greet.T.test_ada"]), proof_policy.selected_tests(None, result)
                )

    def test_a_project_gate_script_falls_back_to_the_regression_command(self):
        # A project's own gate (#2474 stall): the runner cannot name tests to `python project_gate.py`,
        # but the proof's regression command ran the same tests and can be narrowed to them.
        result = self.result(self.GATE, self.REGRESSION, ["test_greet.T.test_ada"], ["test_greet.T.test_ada"])
        self.assertEqual((None, self.REGRESSION, ["test_greet.T.test_ada"]), proof_policy.selected_tests(None, result))

    def test_without_a_narrowable_command_the_suite_is_kept_for_the_record(self):
        result = self.result(self.GATE, "/opt/py/bin/python regress.py", ["test_greet.T.test_ada"], ["t.T.test_a"])
        self.assertEqual((None, self.GATE, ["test_greet.T.test_ada"]), proof_policy.selected_tests(None, result))
        result = self.result(self.GATE, self.REGRESSION, ["test_greet.T.test_ada"], [])
        self.assertEqual((None, self.GATE, ["test_greet.T.test_ada"]), proof_policy.selected_tests(None, result))
