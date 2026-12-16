"""Scripted fixture reviewers cannot waive unknown source or weak behavior tests."""

import contextlib
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_context as context
import autocode_mutants as mutants

from scenarios.harness import fake_changed_code as fixture
from scenarios.harness import project_memory_provider as memory_fixture
from tests import test_follow_up_acceptance_cli as follow_up

REFERENCE = Path(__file__).resolve().parents[1] / "scenarios/catalog/feature-stock-refusals/reference"


def delimiter_inventory(proof, path, digest, *, root=None, lines=()):
    mutants = []
    receipts = []
    for line in lines:
        base = root.resolve() / ".autocode/runs/fixture/regression/proof-01/mutation-check"
        base.mkdir(parents=True, exist_ok=True)
        output = base / f"mutant-{line}.log"
        output.write_text("named test failed\n")
        supervisor_file = base / f"supervision-{line}.json"
        supervisor = {
            "receipt": str(supervisor_file),
            "schema": 1,
            "nonce": "a" * 32,
            "owner": {"pid": 1, "birth_identity": 10},
            "keeper": {"pid": 2, "birth_identity": 20},
            "provider": {"pid": 3, "birth_identity": 30},
            "started_at": "time",
        }
        terminal = {
            **supervisor,
            "phase": "stopped",
            "cause": "provider_stopped",
            "cleanup_error": None,
            "observed_at": "time",
            "processes": [supervisor["provider"]],
        }
        supervisor_file.write_text(json.dumps(terminal))
        test = "tests.test_selected"
        receipts.append(
            {
                "output": str(output),
                "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "exit_code": 1,
                "timed_out": False,
                "results_expected": True,
                "results": {
                    "complete": True,
                    "failed": [test],
                    "collection_errors": [],
                    "uncollected": [],
                    "skipped": [],
                },
                "supervision_errors": [],
                "supervision": supervisor,
                "supervision_sha256": hashlib.sha256(supervisor_file.read_bytes()).hexdigest(),
            }
        )
        start = line - 1
        while start in lines:
            start -= 1
        mutants.append(
            {
                "line": start,
                "end_line": line,
                "outcome": "killed",
                "source_sha256": digest,
                "failed_tests": [test],
                "selected_tests": [test],
                "evidence": [str(output)],
            }
        )
    if not mutants:
        mutants = [{"line": 1, "end_line": 1, "outcome": "killed", "source_sha256": digest}]
    proof["changed_code_receipts"] = receipts
    proof["mutation_check"] = {
        "collected": True,
        "selection": "all_eligible_changed_sites",
        "limit_per_file": 100,
        "selected_tests": ["tests.test_selected"],
        "test_selection": {"unobserved_mutants": 0},
        "files": [
            {
                "path": path,
                "sha256": digest,
                "notes": [],
                "mutants": mutants,
            }
        ],
    }


def save_delimiter_proof(data, root):
    proof = data["regression_proof"]
    path = root.resolve() / ".autocode/runs/fixture/regression/proof-01/verification.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    proof["path"] = str(path)
    data["changed_code_citation_context"] = {
        "proof_reference": str(path),
        "current_proof_reference": "proof:current",
        "source_revision": proof["source_revision"],
    }
    path.write_text(json.dumps({key: value for key, value in proof.items() if key != "path"}))


class DelimiterCaptureBindingTests(unittest.TestCase):
    def test_overlapping_kill_requires_named_selected_failure_and_intact_capture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            output = root / "mutation-check/mutant.log"
            output.parent.mkdir()
            output.write_text("captured failing test\n")
            supervisor_file = root / "mutation-check/command-supervision/receipt.json"
            supervisor_file.parent.mkdir()
            supervisor = {
                "receipt": str(supervisor_file),
                "schema": 1,
                "nonce": "a" * 32,
                "owner": {"pid": 1, "birth_identity": 10.0},
                "keeper": {"pid": 2, "birth_identity": 20.0},
                "provider": {"pid": 3, "birth_identity": 30.0},
                "started_at": "time",
            }
            terminal = {
                **supervisor,
                "phase": "stopped",
                "cause": "controller_finished",
                "cleanup_error": None,
                "observed_at": "time",
                "processes": [supervisor["provider"]],
            }
            supervisor_file.write_text(json.dumps(terminal))
            result = {
                "complete": True,
                "failed": ["tests.test_named"],
                "collection_errors": [],
                "uncollected": [],
                "skipped": [],
            }
            receipt = {
                "output": str(output),
                "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "exit_code": 1,
                "timed_out": False,
                "results_expected": True,
                "results": result,
                "supervision_errors": [],
                "supervision": supervisor,
                "supervision_sha256": hashlib.sha256(supervisor_file.read_bytes()).hexdigest(),
            }
            proof = {"changed_code_receipts": [receipt]}
            check = {"selected_tests": ["tests.test_named"]}
            mutant = {
                "outcome": "killed",
                "failed_tests": ["tests.test_named"],
                "selected_tests": ["tests.test_named"],
                "evidence": [str(output)],
            }
            self.assertTrue(fixture._killed_overlap(proof, check, mutant, root))
            for key in ("schema", "nonce", "owner", "keeper", "provider", "started_at"):
                missing_metadata = {k: v for k, v in supervisor.items() if k != key}
                missing_terminal = {k: v for k, v in terminal.items() if k != key}
                supervisor_file.write_text(json.dumps(missing_terminal))
                altered = {
                    **receipt,
                    "supervision": missing_metadata,
                    "supervision_sha256": hashlib.sha256(supervisor_file.read_bytes()).hexdigest(),
                }
                self.assertFalse(fixture._killed_overlap({"changed_code_receipts": [altered]}, check, mutant, root))
            for key, value in (
                ("schema", True),
                ("nonce", "invalid"),
                ("owner", {"pid": 1}),
                ("keeper", {"pid": 0, "birth_identity": 20.0}),
                ("started_at", ""),
            ):
                bad_supervisor = {**supervisor, key: value}
                bad_terminal = {**terminal, key: value}
                supervisor_file.write_text(json.dumps(bad_terminal))
                altered = {
                    **receipt,
                    "supervision": bad_supervisor,
                    "supervision_sha256": hashlib.sha256(supervisor_file.read_bytes()).hexdigest(),
                }
                self.assertFalse(fixture._killed_overlap({"changed_code_receipts": [altered]}, check, mutant, root))
            for bad_terminal in (
                {**terminal, "processes": []},
                {**terminal, "observed_at": ""},
                {**terminal, "processes": [supervisor["provider"], supervisor["provider"]]},
            ):
                supervisor_file.write_text(json.dumps(bad_terminal))
                altered = {**receipt, "supervision_sha256": hashlib.sha256(supervisor_file.read_bytes()).hexdigest()}
                self.assertFalse(fixture._killed_overlap({"changed_code_receipts": [altered]}, check, mutant, root))
            supervisor_file.write_text(json.dumps(terminal))
            receipt["supervision_sha256"] = hashlib.sha256(supervisor_file.read_bytes()).hexdigest()
            terminal["cause"] = "provider_stopped"
            supervisor_file.write_text(json.dumps(terminal))
            receipt["supervision_sha256"] = hashlib.sha256(supervisor_file.read_bytes()).hexdigest()
            self.assertTrue(fixture._killed_overlap(proof, check, mutant, root))
            for bad_cause in ("stage_deadline", "unknown", ""):
                terminal["cause"] = bad_cause
                supervisor_file.write_text(json.dumps(terminal))
                receipt["supervision_sha256"] = hashlib.sha256(supervisor_file.read_bytes()).hexdigest()
                self.assertFalse(fixture._killed_overlap(proof, check, mutant, root))
            terminal["cause"] = "controller_finished"
            supervisor_file.write_text(json.dumps(terminal))
            receipt["supervision_sha256"] = hashlib.sha256(supervisor_file.read_bytes()).hexdigest()
            missing_cleanup = {key: value for key, value in terminal.items() if key != "cleanup_error"}
            supervisor_file.write_text(json.dumps(missing_cleanup))
            receipt["supervision_sha256"] = hashlib.sha256(supervisor_file.read_bytes()).hexdigest()
            self.assertFalse(fixture._killed_overlap(proof, check, mutant, root))
            for key, value in (("cleanup_error", "unknown cleanup"), ("phase", "running"), ("nonce", "forged")):
                altered_terminal = {**terminal, key: value}
                supervisor_file.write_text(json.dumps(altered_terminal))
                receipt["supervision_sha256"] = hashlib.sha256(supervisor_file.read_bytes()).hexdigest()
                self.assertFalse(fixture._killed_overlap(proof, check, mutant, root))
            supervisor_file.write_text(json.dumps(terminal))
            receipt["supervision_sha256"] = hashlib.sha256(supervisor_file.read_bytes()).hexdigest()
            hardlink = root / "mutation-check/hardlink.log"
            os.link(output, hardlink)
            self.assertFalse(fixture._killed_overlap(proof, check, mutant, root))
            hardlink_mutant = {**mutant, "evidence": [str(hardlink)]}
            hardlink_receipt = {**receipt, "output": str(hardlink)}
            self.assertFalse(
                fixture._killed_overlap({"changed_code_receipts": [hardlink_receipt]}, check, hardlink_mutant, root)
            )
            hardlink.unlink()
            hardlink = root / "mutation-check/command-supervision/hardlink.json"
            os.link(supervisor_file, hardlink)
            self.assertFalse(fixture._killed_overlap(proof, check, mutant, root))
            hardlink.unlink()
            alias = root / "mutation-check/alias.log"
            alias.symlink_to(output)
            alias_mutant = {**mutant, "evidence": [str(alias)]}
            alias_receipt = {**receipt, "output": str(alias)}
            self.assertFalse(
                fixture._killed_overlap({"changed_code_receipts": [alias_receipt]}, check, alias_mutant, root)
            )
            parent_alias = root / "mutation-check/aliased"
            parent_alias.symlink_to(output.parent, target_is_directory=True)
            alias_mutant = {**mutant, "evidence": [str(parent_alias / output.name)]}
            alias_receipt = {**receipt, "output": alias_mutant["evidence"][0]}
            self.assertFalse(
                fixture._killed_overlap({"changed_code_receipts": [alias_receipt]}, check, alias_mutant, root)
            )
            supervisor_alias = root / "mutation-check/alias-supervisor.json"
            supervisor_alias.symlink_to(supervisor_file)
            alias_receipt = {**receipt, "supervision": {**supervisor, "receipt": str(supervisor_alias)}}
            self.assertFalse(fixture._killed_overlap({"changed_code_receipts": [alias_receipt]}, check, mutant, root))
            for change in (
                {"outcome": "survived"},
                {"outcome": "not_run"},
                {"failed_tests": []},
                {"failed_tests": ["other"]},
                {"selected_tests": []},
                {"evidence": []},
                {"evidence": [str(root / "forged.log")]},
            ):
                self.assertFalse(fixture._killed_overlap(proof, check, {**mutant, **change}, root))
            for change in (
                {"exit_code": 0},
                {"timed_out": True},
                {"results_expected": False},
                {"output_sha256": "0" * 64},
                {"supervision_sha256": "0" * 64},
                {"results": {**result, "failed": ["other"]}},
                {"results": {**result, "collection_errors": ["collection failed"]}},
            ):
                self.assertFalse(
                    fixture._killed_overlap({"changed_code_receipts": [{**receipt, **change}]}, check, mutant, root)
                )
            output.write_text("changed output\n")
            self.assertFalse(fixture._killed_overlap(proof, check, mutant, root))


class TodoFixtureReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "project"
        shutil.copytree(REFERENCE.parents[1] / "greenfield-todo-cli/reference", self.root)
        source = (self.root / "todo.py").read_bytes()
        digest = hashlib.sha256(source).hexdigest()
        lines = source.decode().splitlines()
        obligations = []
        for statement in (
            "import sys",
            "from pathlib import Path",
            "class StoreError(Exception):",
            'if __name__ == "__main__":',
            "    raise SystemExit(main(sys.argv[1:]))",
        ):
            line = lines.index(statement) + 1
            identity = ["a" * 64, "b" * 64, "todo.py", digest, line]
            gap = "changed-code:" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
            obligations.append(
                {
                    "gap_id": gap,
                    "path": "todo.py",
                    "sha256": digest,
                    "line": line,
                    "status": "reason_required",
                    "mutation_outcomes": [],
                }
            )
        self.data = {
            "regression_proof": {
                "path": "current-proof.json",
                "changed_code_evidence": {"obligations": obligations},
            }
        }

    def test_current_reference_tests_authorize_only_the_exact_gap_explanations(self):
        rows = fixture.judgments(self.data, self.root)
        expected = self.data["regression_proof"]["changed_code_evidence"]["obligations"]
        self.assertEqual([row["gap_id"] for row in expected], [row["gap_id"] for row in rows])
        for row in rows:
            self.assertEqual("instrumentation_unavailable", row["reason_kind"])
            self.assertEqual(["current-proof.json", "todo.py"], row["evidence_refs"])

    def test_changed_test_bytes_and_observed_mutants_cannot_borrow_these_reasons(self):
        tests = self.root / "test_todo.py"
        original = tests.read_bytes()
        tests.write_bytes(original + b"\n# unknown tests\n")
        self.assertEqual([], fixture.judgments(self.data, self.root))
        tests.write_bytes(original)
        for outcome in ("survived", "not_run", "killed"):
            data = copy.deepcopy(self.data)
            for row in data["regression_proof"]["changed_code_evidence"]["obligations"]:
                row["mutation_outcomes"] = [outcome]
            with self.subTest(outcome=outcome):
                self.assertEqual([], fixture.judgments(data, self.root))


class ByProjectFixtureReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root, self.reference = base / "project", base / "reference"
        scenario = REFERENCE.parents[1] / "feature-timesheet-by-project"
        shutil.copytree(scenario / "seed", self.root)
        shutil.copytree(scenario / "reference", self.reference)
        shutil.copytree(self.reference, self.root, dirs_exist_ok=True)
        self.producer = {
            "reference": str(self.reference),
            "paths": list(fixture.BY_PROJECT_PINS),
            "check": "python3 -m unittest discover -s tests -t .",
        }
        identity = ["a" * 64, "b" * 64, "timesheet/report.py", fixture.BY_PROJECT_PINS["timesheet/report.py"], 21]
        self.gap = "changed-code:" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
        self.proof = {
            "verdict": "PASS",
            "path": "current-proof.json",
            "source_revision": identity[0],
            "mutation_check": {
                "selected_tests": [
                    "tests.test_by_project.ByProjectTests." + name
                    for name in (
                        "test_combines_with_project_filter",
                        "test_rows_per_week_and_project",
                        "test_cli_preserves_default_and_filters_project_rows",
                    )
                ]
            },
            "changed_code_evidence": {
                "source_revision": identity[0],
                "proof_context": identity[1],
                "obligations": [
                    {
                        "gap_id": self.gap,
                        "path": identity[2],
                        "sha256": identity[3],
                        "line": 21,
                        "status": "reason_required",
                        "mutation_outcomes": [],
                    }
                ],
            },
        }

    def judge(self, proof=None, producer=None):
        return fixture.judgments(
            {"regression_proof": self.proof if proof is None else proof},
            self.root,
            producer=self.producer if producer is None else producer,
        )

    def test_only_the_exact_producer_and_executed_tests_authorize_the_signature(self):
        (reason,) = self.judge()
        self.assertEqual(self.gap, reason["gap_id"])
        self.assertIn("test_cli_preserves_default", reason["reason"])
        for tree in (self.root, self.reference):
            for name in fixture.BY_PROJECT_PINS:
                path = tree / name
                old = path.read_bytes()
                path.write_bytes(old + b"\n# changed\n")
                with self.subTest(tree=tree.name, path=name):
                    self.assertEqual([], self.judge())
                path.write_bytes(old)
        self.assertEqual([], fixture.judgments({"regression_proof": self.proof}, self.root))
        for change in (
            {"reference": str(self.root)},
            {"paths": []},
            {"check": "echo PASS"},
            {"turn_paths": [["timesheet/"]]},
        ):
            with self.subTest(change=change):
                self.assertEqual([], self.judge(producer={**self.producer, **change}))

    def test_stale_gap_failed_proof_survivors_and_missing_cli_test_are_refused(self):
        for change in (
            {"verdict": "FAIL"},
            {"source_revision": "old"},
            {"path": ""},
            {"mutation_check": {"selected_tests": []}},
        ):
            with self.subTest(change=change):
                self.assertEqual([], self.judge({**self.proof, **change}))
        for change in (
            {"gap_id": "old"},
            {"path": "timesheet/__main__.py"},
            {"line": 22},
            {"sha256": "wrong"},
            {"status": "tested"},
            {"mutation_outcomes": ["survived"]},
            {"mutation_outcomes": ["not_run"]},
            {"mutation_outcomes": ["killed"]},
        ):
            proof = copy.deepcopy(self.proof)
            proof["changed_code_evidence"]["obligations"][0].update(change)
            with self.subTest(change=change):
                self.assertEqual([], self.judge(proof))
        proof = copy.deepcopy(self.proof)
        proof["changed_code_evidence"]["obligations"] *= 2
        self.assertEqual([], self.judge(proof))

    def test_symlinked_producer_or_workspace_cannot_borrow_known_bytes(self):
        for tree in (self.root, self.reference):
            path = tree / "timesheet"
            held = tree / "held"
            path.rename(held)
            path.symlink_to(held, target_is_directory=True)
            with self.subTest(tree=tree.name):
                self.assertEqual([], self.judge())
            path.unlink()
            held.rename(path)


class PackageGreetingFixtureReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root, self.reference = base / "project", base / "reference"
        catalog = REFERENCE.parents[1] / "feature-monorepo-package"
        shutil.copytree(catalog / "seed", self.root)
        shutil.copytree(catalog / "reference", self.reference)
        shutil.copytree(self.reference, self.root, dirs_exist_ok=True)
        self.producer = {
            "reference": str(self.reference),
            "paths": [fixture.PACKAGE_GREETING_SOURCE, fixture.PACKAGE_GREETING_FORMAL_TESTS],
            "check": "cd packages/greet && python3 -m unittest discover -v",
            "turn_paths": [],
        }
        identity = [
            "a" * 64,
            "b" * 64,
            fixture.PACKAGE_GREETING_SOURCE,
            fixture.PACKAGE_GREETING_PINS[fixture.PACKAGE_GREETING_SOURCE],
            8,
        ]
        self.gap = "changed-code:" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
        self.data = {
            "regression_proof": {
                "path": ".autocode/current-proof/report.json",
                "changed_code_evidence": {
                    "source_revision": identity[0],
                    "proof_context": identity[1],
                    "obligations": [
                        {
                            "path": identity[2],
                            "sha256": identity[3],
                            "line": 8,
                            "gap_id": self.gap,
                            "status": "reason_required",
                            "mutation_outcomes": [],
                        }
                    ],
                },
            }
        }

    def judge(self, data=None, producer=None):
        return fixture.judgments(
            self.data if data is None else data, self.root, producer=self.producer if producer is None else producer
        )

    def test_only_the_scripted_source_and_both_behavior_tests_authorize_its_header_reason(self):
        (reason,) = self.judge()
        self.assertEqual(self.gap, reason["gap_id"])
        self.assertIn("test_formal_greeting", reason["reason"])
        self.assertEqual(
            [self.data["regression_proof"]["path"], fixture.PACKAGE_GREETING_SOURCE], reason["evidence_refs"]
        )
        self.assertEqual([], fixture.judgments(self.data, self.root), "workspace bytes alone are not a producer")
        for name in fixture.PACKAGE_GREETING_PINS:
            path = self.root / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n# unknown or weakened bytes\n")
            with self.subTest(workspace_file=name):
                self.assertEqual([], self.judge())
            path.write_bytes(original)
        for name in (fixture.PACKAGE_GREETING_SOURCE, fixture.PACKAGE_GREETING_FORMAL_TESTS):
            path = self.reference / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n# unknown producer\n")
            with self.subTest(producer_file=name):
                self.assertEqual([], self.judge())
            path.write_bytes(original)

    def test_unknown_producer_and_workspace_masquerading_as_reference_are_refused(self):
        for change in (
            {"reference": str(self.root)},
            {"reference": str(self.reference / "missing")},
            {"paths": []},
            {"paths": [[]]},
            {"check": "echo PASS"},
            {"turn_paths": [["other.py"]]},
        ):
            with self.subTest(change=change):
                self.assertEqual([], self.judge(producer={**self.producer, **change}))
        path = self.reference / fixture.PACKAGE_GREETING_SOURCE
        path.unlink()
        path.symlink_to(self.root / fixture.PACKAGE_GREETING_SOURCE)
        self.assertEqual([], self.judge(), "a workspace link is not an owned reference source")

    def test_wrong_gap_source_line_and_every_mutation_outcome_are_refused(self):
        for change in (
            {"gap_id": "changed-code:" + "0" * 64},
            {"path": "packages/farewell/greet.py"},
            {"line": 9},
            {"line": True},
            {"sha256": "0" * 64},
            {"status": "tested"},
            *({"mutation_outcomes": value} for value in (["survived"], ["not_run"], ["killed"], None)),
        ):
            data = copy.deepcopy(self.data)
            data["regression_proof"]["changed_code_evidence"]["obligations"][0].update(change)
            with self.subTest(change=change):
                self.assertEqual([], self.judge(data))
        for key in ("source_revision", "proof_context"):
            data = copy.deepcopy(self.data)
            data["regression_proof"]["changed_code_evidence"][key] = "c" * 64
            with self.subTest(stale_binding=key):
                self.assertEqual([], self.judge(data))

    def test_reference_ancestor_cannot_borrow_workspace_bytes_as_its_producer(self):
        packages = self.reference / "packages"
        shutil.rmtree(packages)
        packages.symlink_to(self.root / "packages", target_is_directory=True)
        self.assertEqual([], self.judge())

    def test_workspace_ancestor_cannot_borrow_matching_bytes_outside_its_root(self):
        packages = self.root / "packages"
        outside = self.root.parent / "outside-packages"
        shutil.copytree(packages, outside)
        shutil.rmtree(packages)
        packages.symlink_to(outside, target_is_directory=True)
        self.assertEqual([], self.judge())

    def test_leaf_links_cyclic_ancestors_and_unreadable_inputs_are_refused(self):
        from unittest import mock

        source = self.root / fixture.PACKAGE_GREETING_SOURCE
        original = source.read_bytes()
        source.unlink()
        source.symlink_to(self.reference / fixture.PACKAGE_GREETING_SOURCE)
        self.assertEqual([], self.judge(), "workspace leaf link borrowed outside source")
        source.unlink()
        source.write_bytes(original)
        packages = self.reference / "packages"
        retained = self.reference / "owned-packages"
        packages.rename(retained)
        packages.symlink_to(packages, target_is_directory=True)
        self.assertEqual([], self.judge(), "cyclic producer ancestor did not refuse")
        packages.unlink()
        retained.rename(packages)
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("unreadable fixture")):
            self.assertEqual([], self.judge())


class StockFixtureReviewTests(unittest.TestCase):
    def test_only_known_unsupported_statements_get_precise_source_bound_reasons(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(REFERENCE, root, dirs_exist_ok=True)
            data = {
                "regression_proof": {
                    "path": "proof.json",
                    "changed_code_evidence": {
                        "obligations": [
                            {
                                "gap_id": f"gap:{i}",
                                "path": "stock.py",
                                "sha256": fixture.STOCK_SOURCE,
                                "line": i,
                                "status": "reason_required",
                                "mutation_outcomes": [],
                            }
                            for i in range(1, len((root / "stock.py").read_text().splitlines()) + 1)
                        ]
                    },
                }
            }
            rows = fixture.judgments(data, root)
            self.assertEqual(set(fixture.STOCK_REASONS), {int(row["gap_id"].split(":")[1]) for row in rows})
            self.assertEqual(23, len(rows))
            self.assertNotIn(77, fixture.STOCK_REASONS, "the missing empty-location assertion must be fixed")
            for mutation in (
                {"mutation_outcomes": ["survived"]},
                {"mutation_outcomes": ["not_run"]},
                {"sha256": "0" * 64},
                {"path": "unknown.py"},
            ):
                changed = copy.deepcopy(data)
                for row in changed["regression_proof"]["changed_code_evidence"]["obligations"]:
                    row.update(mutation)
                with self.subTest(mutation=mutation):
                    self.assertEqual([], fixture.judgments(changed, root))
            for name in ("stock.py", "tests/test_stock.py"):
                target = root / name
                original = target.read_bytes()
                target.write_bytes(b"# unknown or weakened input\n")
                with self.subTest(name=name):
                    self.assertEqual([], fixture.judgments(data, root))
                target.write_bytes(original)

    def test_empty_location_guard_fails_for_the_actual_surviving_mutant(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(REFERENCE, root, dirs_exist_ok=True)
            source = root / "stock.py"
            self.assertEqual(fixture.STOCK_SOURCE, hashlib.sha256(source.read_bytes()).hexdigest())
            command = [
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-v",
                "-s",
                "tests",
                "-k",
                "test_remove_last_holding_drops_the_empty_location",
            ]
            passing = subprocess.run(command, cwd=root, capture_output=True, text=True)
            self.assertEqual(0, passing.returncode, passing.stderr)
            source.write_text(source.read_text().replace("del data[location]\n", "pass\n"))
            broken = subprocess.run(command, cwd=root, capture_output=True, text=True)
            self.assertNotEqual(0, broken.returncode, broken.stderr)
            self.assertIn("AssertionError", broken.stderr)
            self.assertIn("Ran 1 test", broken.stderr)


class TotalsFixtureReviewTests(unittest.TestCase):
    def test_only_the_zero_identity_mutant_is_accepted_for_the_exact_numeric_fixture(self):
        sources = (
            "def sum_positive(values): return sum(v for v in values if v >= 0)\n",
            "def sum_positive(values, *, start=0): return start + sum(v for v in values if v >= 0)\n",
        )
        for source, tests in zip(sources, (follow_up.FIRST_TESTS, follow_up.SECOND_TESTS), strict=True):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "totals.py").write_text(source)
                (root / "test_totals.py").write_text(tests)
                digest = hashlib.sha256(source.encode()).hexdigest()
                mutant = {"line": 1, "operator": "swap_bound", "before": ">=", "after": ">", "outcome": "survived"}
                data = {
                    "regression_proof": {
                        "path": "proof.json",
                        "mutation_check": {"files": [{"path": "totals.py", "mutants": [mutant]}]},
                        "changed_code_evidence": {
                            "obligations": [
                                {
                                    "gap_id": "zero",
                                    "path": "totals.py",
                                    "line": 1,
                                    "sha256": digest,
                                    "status": "reason_required",
                                    "mutation_outcomes": ["survived"],
                                }
                            ]
                        },
                    }
                }
                self.assertEqual(["equivalent_mutant"], [row["reason_kind"] for row in fixture.judgments(data, root)])
                for patch in ({"after": "1"}, {"operator": "constant_return"}, {"outcome": "not_run"}):
                    changed = copy.deepcopy(data)
                    changed["regression_proof"]["mutation_check"]["files"][0]["mutants"][0].update(patch)
                    with self.subTest(patch=patch):
                        self.assertEqual([], fixture.judgments(changed, root))
                (root / "test_totals.py").write_text(follow_up.SEED_TESTS)
                self.assertEqual([], fixture.judgments(data, root), "weakened tests cannot borrow the judgment")


class CsvcheckFixtureReviewTests(unittest.TestCase):
    def test_csvcheck_judgments_cover_every_reference_line_and_require_the_pinned_tests(self):
        reference = REFERENCE.parents[1] / "ladder-03-csv-validation-cli/reference"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(reference, root, dirs_exist_ok=True)
            obligations = []
            for name in ("csvcheck/__init__.py", "csvcheck/__main__.py"):
                original = (root / name).read_bytes()
                obligations.extend(
                    {
                        "gap_id": f"gap:{name}:{i}",
                        "path": name,
                        "line": i,
                        "status": "reason_required",
                        "sha256": hashlib.sha256(original).hexdigest(),
                        "mutation_outcomes": [],
                    }
                    for i in range(1, len(original.splitlines()) + 1)
                )
            data = {
                "regression_proof": {
                    "path": "proof.json",
                    "changed_code_evidence": {
                        "obligations": [
                            row
                            for row in obligations
                            if (root / row["path"]).read_text().splitlines()[row["line"] - 1].strip()
                        ]
                    },
                }
            }
            served = fixture.judgments(data, root)
            self.assertEqual(
                {row["gap_id"] for row in data["regression_proof"]["changed_code_evidence"]["obligations"]},
                {row["gap_id"] for row in served},
            )
            (root / "tests/test_csvcheck.py").write_text("# CLI assertions removed\n")
            self.assertEqual([], fixture.judgments(data, root))

    def test_csvcheck_judgments_accept_only_the_equivalent_age_bound_survivor(self):
        reference = REFERENCE.parents[1] / "ladder-03-csv-validation-cli/reference"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(reference, root, dirs_exist_ok=True)
            digest = hashlib.sha256((root / "csvcheck/__init__.py").read_bytes()).hexdigest()

            def build(survivor):
                return {
                    "regression_proof": {
                        "path": "proof.json",
                        "mutation_check": {
                            "files": [
                                {
                                    "path": "csvcheck/__init__.py",
                                    "mutants": [
                                        {
                                            "line": 13,
                                            "operator": "negate_condition",
                                            "before": 'state == "quoted"',
                                            "after": 'not (state == "quoted")',
                                            "outcome": "killed",
                                        },
                                        {
                                            "line": 60,
                                            "operator": "swap_bound",
                                            "before": ">",
                                            "after": ">=",
                                            "outcome": "killed",
                                        },
                                        dict(
                                            {
                                                "line": 60,
                                                "operator": "shift_bound",
                                                "before": "3",
                                                "after": "4",
                                                "outcome": "survived",
                                            },
                                            **survivor,
                                        ),
                                    ],
                                }
                            ]
                        },
                        "changed_code_evidence": {
                            "obligations": [
                                {
                                    "gap_id": "gap:csvcheck/__init__.py:60",
                                    "path": "csvcheck/__init__.py",
                                    "line": 60,
                                    "status": "reason_required",
                                    "sha256": digest,
                                    "mutation_outcomes": ["killed", "survived"],
                                }
                            ]
                        },
                    }
                }

            served = fixture.judgments(build({}), root)
            self.assertEqual(
                [
                    {
                        "gap_id": "gap:csvcheck/__init__.py:60",
                        "decision": "accept",
                        "reason_kind": "equivalent_mutant",
                    }
                ],
                [{k: row[k] for k in ("gap_id", "decision", "reason_kind")} for row in served],
            )
            for patch in ({"after": "5"}, {"operator": "constant_return"}, {"outcome": "not_run"}, {"line": 34}):
                with self.subTest(patch=patch):
                    self.assertEqual([], fixture.judgments(build(patch), root))
            (root / "tests/test_csvcheck.py").write_text("# CLI assertions removed\n")
            self.assertEqual([], fixture.judgments(build({}), root), "weakened tests cannot borrow the judgment")


class GreetingFixtureReviewTests(unittest.TestCase):
    def test_greeting_judgments_require_the_exact_cli_assertions_and_no_surviving_observations(self):
        reference = REFERENCE.parents[1] / "greenfield-greeting-cli/reference"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(reference, root, dirs_exist_ok=True)
            original = (root / "greet.py").read_bytes()
            data = {
                "regression_proof": {
                    "path": "proof.json",
                    "changed_code_evidence": {
                        "obligations": [
                            {
                                "gap_id": f"gap:{i}",
                                "path": "greet.py",
                                "line": i,
                                "status": "reason_required",
                                "sha256": hashlib.sha256(original).hexdigest(),
                                "mutation_outcomes": [],
                            }
                            for i in range(1, len(original.splitlines()) + 1)
                        ]
                    },
                }
            }
            self.assertEqual(7, len(fixture.judgments(data, root)))
            for row in data["regression_proof"]["changed_code_evidence"]["obligations"]:
                row["mutation_outcomes"] = ["survived"]
            self.assertEqual([], fixture.judgments(data, root))
            for row in data["regression_proof"]["changed_code_evidence"]["obligations"]:
                row["mutation_outcomes"] = []
            (root / "test_greet.py").write_text("# CLI assertions removed\n")
            self.assertEqual([], fixture.judgments(data, root))

    def test_greeting_judgments_serve_the_planning_layout_with_tests_in_a_subdirectory(self):
        reference = REFERENCE.parents[1] / "greenfield-greeting-cli/reference"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(reference, root, dirs_exist_ok=True)
            (root / "tests").mkdir()
            (root / "test_greet.py").rename(root / "tests/test_greet.py")
            (root / "tests/__init__.py").write_text("")
            original = (root / "greet.py").read_bytes()
            data = {
                "regression_proof": {
                    "path": "proof.json",
                    "changed_code_evidence": {
                        "obligations": [
                            {
                                "gap_id": f"gap:{i}",
                                "path": "greet.py",
                                "line": i,
                                "status": "reason_required",
                                "sha256": hashlib.sha256(original).hexdigest(),
                                "mutation_outcomes": [],
                            }
                            for i in range(1, len(original.splitlines()) + 1)
                        ]
                    },
                }
            }
            self.assertEqual(7, len(fixture.judgments(data, root)))
            (root / "tests/test_greet.py").write_text("# CLI assertions removed\n")
            self.assertEqual([], fixture.judgments(data, root))

    def test_the_capacity_broken_variant_gets_reasons_only_with_its_own_tests_and_no_empty_name_claim(self):
        broken = REFERENCE.parents[1] / "capacity-recovery/broken/accepts-empty-name"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(broken, root, dirs_exist_ok=True)
            source = (root / "greet.py").read_bytes()
            data = {
                "regression_proof": {
                    "path": "proof.json",
                    "changed_code_evidence": {
                        "obligations": [
                            {
                                "gap_id": f"gap:{i}",
                                "path": "greet.py",
                                "line": i,
                                "status": "reason_required",
                                "sha256": hashlib.sha256(source).hexdigest(),
                                "mutation_outcomes": [],
                            }
                            for i in range(1, len(source.splitlines()) + 1)
                        ]
                    },
                }
            }
            judged = fixture.judgments(data, root)
            self.assertEqual(7, len(judged))
            self.assertFalse(
                [row for row in judged if "empty name" in row["reason"] or "empty_name" in row["reason"]], judged
            )
            # The reference tests include test_cli_empty_name, which this product fails: no borrowed reasons.
            shutil.copy(REFERENCE.parents[1] / "greenfield-greeting-cli/reference/test_greet.py", root)
            self.assertEqual([], fixture.judgments(data, root))


class IsoWeeksFixtureReviewTests(unittest.TestCase):
    def test_only_the_iso_lookup_of_the_exact_reference_gets_a_reason_and_its_tests_observe_it(self):
        scenario = REFERENCE.parents[1] / "bugfix-iso-weeks"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(scenario / "seed", root, dirs_exist_ok=True)
            shutil.copytree(scenario / "reference", root, dirs_exist_ok=True)
            source = root / "timesheet/weeks.py"
            lines = source.read_text().splitlines()
            data = {
                "regression_proof": {
                    "path": "proof.json",
                    "changed_code_evidence": {
                        "obligations": [
                            {
                                "gap_id": f"gap:{i}",
                                "path": "timesheet/weeks.py",
                                "line": i,
                                "status": "reason_required",
                                "sha256": fixture.WEEKS_SOURCE,
                                "mutation_outcomes": [],
                            }
                            for i in range(1, len(lines) + 1)
                        ]
                    },
                }
            }
            self.assertEqual(["gap:14"], [row["gap_id"] for row in fixture.judgments(data, root)])
            self.assertEqual("iso = day.isocalendar()", lines[13].strip())
            for mutation in ({"mutation_outcomes": ["survived"]}, {"sha256": "0" * 64}, {"path": "other.py"}):
                changed = copy.deepcopy(data)
                for row in changed["regression_proof"]["changed_code_evidence"]["obligations"]:
                    row.update(mutation)
                with self.subTest(mutation=mutation):
                    self.assertEqual([], fixture.judgments(changed, root))
            # The reason's claim: the delivered tests fail when the ISO lookup is broken.
            command = [sys.executable, "-m", "unittest", "tests.test_weeks"]
            self.assertEqual(0, subprocess.run(command, cwd=root, capture_output=True).returncode)
            original = source.read_bytes()
            source.write_text(source.read_text().replace("iso = day.isocalendar()", "iso = day"))
            broken = subprocess.run(command, cwd=root, capture_output=True, text=True)
            self.assertNotEqual(0, broken.returncode, broken.stderr)
            self.assertEqual([], fixture.judgments(data, root), "changed source bytes get no reason")
            source.write_bytes(original)
            (root / "tests/test_weeks.py").write_text("import unittest\n")
            self.assertEqual([], fixture.judgments(data, root), "weakened tests cannot borrow the reason")


class RegclientFixtureReviewTests(unittest.TestCase):
    """review-then-fix: reasons only for the fix's lines without a mutation site, bound to its pinned tests."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        shutil.copytree(REFERENCE.parents[1] / "review-then-fix/reference", self.root, dirs_exist_ok=True)
        self.data = {
            "regression_proof": {
                "path": "proof.json",
                "changed_code_evidence": {
                    "obligations": [
                        {
                            "gap_id": f"{path}:{i}",
                            "path": path,
                            "line": i,
                            "status": "reason_required",
                            "sha256": digest,
                            "mutation_outcomes": [],
                        }
                        for path, digest in fixture.REGCLIENT_SOURCES.items()
                        for i in range(1, len((self.root / path).read_text().splitlines()) + 1)
                    ]
                },
            }
        }

    def test_only_the_unsupported_statements_of_the_exact_fix_get_reasons(self):
        rows = fixture.judgments(self.data, self.root)
        self.assertEqual(
            {f"regclient/client.py:{i}" for i in (3, 18, 20, 24, 37, 38)}
            | {f"regclient/policies.py:{i}" for i in (15, 21, 22, 23, 29, 30, 32, 36, 37, 38, 39)},
            {row["gap_id"] for row in rows},
        )
        self.assertNotIn("regclient/policies.py:13", {row["gap_id"] for row in rows}, "a killed default, not a reason")
        self.assertEqual(
            ["regclient/client.py:38"], [row["gap_id"] for row in rows if row["reason_kind"] == "defensive_unreachable"]
        )
        # A line with a mutant gets a reason only when it is the unreachable raise and its mutant survived
        # (drop_raise, #2815): a killed or unrun one, or any other line, gets none.
        for mutation, expected in (
            ({"mutation_outcomes": ["survived"]}, ["regclient/client.py:38"]),
            ({"mutation_outcomes": ["killed"]}, []),
            ({"mutation_outcomes": ["survived", "not_run"]}, []),
            ({"sha256": "0" * 64}, []),
            ({"path": "unknown.py"}, []),
        ):
            changed = copy.deepcopy(self.data)
            for row in changed["regression_proof"]["changed_code_evidence"]["obligations"]:
                row.update(mutation)
            with self.subTest(mutation=mutation):
                self.assertEqual(expected, [row["gap_id"] for row in fixture.judgments(changed, self.root)])
        for name in (*fixture.REGCLIENT_SOURCES, *fixture.REGCLIENT_TESTS):
            target = self.root / name
            original = target.read_bytes()
            target.write_bytes(original + b"\n# changed\n")
            with self.subTest(name=name):
                self.assertEqual([], fixture.judgments(self.data, self.root))
            target.write_bytes(original)

    def test_the_policy_tests_kill_a_changed_default_backoff(self):
        shutil.copytree(
            REFERENCE.parents[1] / "review-then-fix/seed/regclient", self.root / "regclient", dirs_exist_ok=True
        )
        shutil.copytree(REFERENCE.parents[1] / "review-then-fix/reference", self.root, dirs_exist_ok=True)
        command = [sys.executable, "-m", "unittest", "tests.test_policies"]
        self.assertEqual(0, subprocess.run(command, cwd=self.root, capture_output=True).returncode)
        policies = self.root / "regclient/policies.py"
        policies.write_text(policies.read_text().replace("backoff_seconds: float = 0.0", "backoff_seconds: float = 1"))
        broken = subprocess.run(command, cwd=self.root, capture_output=True, text=True)
        self.assertIn("FAILED (failures=1)", broken.stderr)


class LeaseCleanupFixtureReviewTests(unittest.TestCase):
    variant = "reference"
    source_digest = fixture.LEASE_SOURCE
    cleanup_lines = (23, 24)
    scenario_name = "ladder-18-durable-lease-queue"
    source_path = "leasequeue/__init__.py"
    transaction_case = fixture.LEASE_TRANSACTION_CASE
    delimiter_lines = (14,)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root, self.reference = base / "project", base / "reference"
        scenario = REFERENCE.parents[1] / self.scenario_name
        shutil.copytree(scenario / self.variant, self.reference)
        shutil.copytree(self.reference, self.root)
        self.path = self.source_path
        self.producer = {
            "reference": str(self.reference),
            "paths": [self.path, "tests/test_behavior.py"],
            "check": "python3 -m unittest discover -s tests -t .",
            "turn_paths": [],
        }

    def data(self, line=None):
        line = self.cleanup_lines[0] if line is None else line
        identity = ["a" * 64, "b" * 64, self.path, self.source_digest, line]
        gap = "changed-code:" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
        mutant = {
            "line": line,
            "operator": "never_catch" if line == self.cleanup_lines[0] else "drop_call",
            "before": "BaseException" if line == self.cleanup_lines[0] else "db.rollback()",
            "after": "()" if line == self.cleanup_lines[0] else "None",
            "source_sha256": self.source_digest,
            "outcome": "survived",
            "failed_tests": [],
            "survived_tests": [self.transaction_case],
            "evidence": ["/runner/mutant.log"],
        }
        return {
            "regression_proof": {
                "path": "/runner/verification.json",
                "verdict": "PASS",
                "source_revision": identity[0],
                "fail_to_pass": [self.transaction_case],
                "changed_code_evidence": {
                    "source_revision": identity[0],
                    "proof_context": identity[1],
                    "obligations": [
                        {
                            "gap_id": gap,
                            "path": self.path,
                            "line": line,
                            "status": "reason_required",
                            "sha256": self.source_digest,
                            "mutation_outcomes": ["survived"],
                        }
                    ],
                },
                "mutation_check": {"files": [{"path": self.path, "sha256": self.source_digest, "mutants": [mutant]}]},
            }
        }

    def judge(self, data=None, producer=None):
        rows = fixture.judgments(
            self.data() if data is None else data,
            self.root,
            producer=self.producer if producer is None else producer,
        )
        return [row for row in rows if row["reason_kind"] == "equivalent_mutant"]

    def test_exact_unmutated_delimiters_have_source_bound_reasons(self):
        source = (self.root / self.path).read_text().splitlines(keepends=True)
        compile("".join(source), self.path, "exec")
        for line in self.delimiter_lines:
            with self.subTest(line=line):
                self.assertIn(source[line - 1].strip(), {")", "]"})
                with self.assertRaises(SyntaxError):
                    compile("".join(source[: line - 1] + source[line:]), self.path, "exec")
                data = self.data(line)
                row = data["regression_proof"]["changed_code_evidence"]["obligations"][0]
                row["mutation_outcomes"] = []
                row["source_line"] = source[line - 1].strip()
                delimiter_inventory(
                    data["regression_proof"], self.path, self.source_digest, root=self.root, lines=[line]
                )
                save_delimiter_proof(data, self.root)
                reasons = fixture.judgments(data, self.root, producer=self.producer)
                self.assertEqual([row["gap_id"]], [reason["gap_id"] for reason in reasons])
                self.assertEqual("instrumentation_unavailable", reasons[0]["reason_kind"])
                for outcome in ("survived", "not_run"):
                    row["mutation_outcomes"] = [outcome]
                    self.assertEqual([], fixture.judgments(data, self.root, producer=self.producer))
                row["mutation_outcomes"] = []
                for change in (
                    {"line": line, "end_line": line, "outcome": "killed"},
                    {"line": line - 1, "end_line": line, "outcome": "survived"},
                    {"line": line - 1, "end_line": line, "outcome": "not_run"},
                ):
                    altered = copy.deepcopy(data)
                    mutant = altered["regression_proof"]["mutation_check"]["files"][0]["mutants"][0]
                    mutant.update(change)
                    save_delimiter_proof(altered, self.root)
                    self.assertEqual([], fixture.judgments(altered, self.root, producer=self.producer))
                save_delimiter_proof(data, self.root)
                altered = copy.deepcopy(data)
                del altered["regression_proof"]["mutation_check"]
                self.assertEqual([], fixture.judgments(altered, self.root, producer=self.producer))
                for change in (
                    {"collected": False},
                    {"selection": "unknown"},
                    {"limit_per_file": 1},
                    {"test_selection": {"unobserved_mutants": 1}},
                    {"files": []},
                ):
                    altered = copy.deepcopy(data)
                    altered["regression_proof"]["mutation_check"].update(change)
                    save_delimiter_proof(altered, self.root)
                    self.assertEqual([], fixture.judgments(altered, self.root, producer=self.producer))
                save_delimiter_proof(data, self.root)
                for change in (
                    {"overlapping_mutations": [{"outcome": "survived"}]},
                    {"overlapping_mutations_omitted": 1},
                    {"gap_id": "stale"},
                    {"source_line": "unknown"},
                ):
                    altered = copy.deepcopy(data)
                    altered["regression_proof"]["changed_code_evidence"]["obligations"][0].update(change)
                    save_delimiter_proof(altered, self.root)
                    self.assertEqual([], fixture.judgments(altered, self.root, producer=self.producer))
                save_delimiter_proof(data, self.root)
                altered = copy.deepcopy(data)
                altered["regression_proof"]["mutation_check"]["files"][0]["mutants"] = []
                self.assertEqual([], fixture.judgments(altered, self.root, producer=self.producer))
                altered = copy.deepcopy(data)
                copied = self.root.resolve() / "fabricated.json"
                copied.write_bytes(Path(data["regression_proof"]["path"]).read_bytes())
                altered["regression_proof"]["path"] = str(copied)
                altered["changed_code_citation_context"]["proof_reference"] = altered["regression_proof"]["path"]
                self.assertEqual([], fixture.judgments(altered, self.root, producer=self.producer))
                original = Path(data["regression_proof"]["path"])
                hardlink = original.parent / "hardlink.json"
                os.link(original, hardlink)
                self.assertEqual([], fixture.judgments(data, self.root, producer=self.producer))
                hardlink.unlink()
                parent_alias = original.parent.parent / "alias"
                parent_alias.symlink_to(original.parent, target_is_directory=True)
                altered["regression_proof"]["path"] = str(parent_alias / original.name)
                altered["changed_code_citation_context"]["proof_reference"] = altered["regression_proof"]["path"]
                self.assertEqual([], fixture.judgments(altered, self.root, producer=self.producer))
                parent_alias.unlink()
                row["mutation_outcomes"] = []
                row["sha256"] = "0" * 64
                self.assertEqual([], fixture.judgments(data, self.root, producer=self.producer))
                row["sha256"] = self.source_digest
                for name in (self.path, "tests/test_behavior.py"):
                    path = self.root / name
                    link = self.root / "fixture-hardlink"
                    os.link(path, link)
                    self.assertEqual([], fixture.judgments(data, self.root, producer=self.producer))
                    link.unlink()
                    before = path.read_bytes()
                    try:
                        path.write_bytes(before + b"\n# altered fixture\n")
                        self.assertEqual([], fixture.judgments(data, self.root, producer=self.producer))
                    finally:
                        path.write_bytes(before)

    def test_delimiter_reason_requires_an_observed_killed_parent(self):
        line = self.delimiter_lines[0]
        data = self.data(line)
        row = data["regression_proof"]["changed_code_evidence"]["obligations"][0]
        row["mutation_outcomes"] = []
        row["source_line"] = (self.root / self.path).read_text().splitlines()[line - 1].strip()
        delimiter_inventory(data["regression_proof"], self.path, self.source_digest)
        save_delimiter_proof(data, self.root)
        self.assertEqual([], fixture.judgments(data, self.root, producer=self.producer))

    def test_exact_cleanup_observations_require_the_delivered_transaction_test(self):
        for line in self.cleanup_lines:
            data = self.data(line)
            (reason,) = self.judge(data)
            self.assertEqual(
                data["regression_proof"]["changed_code_evidence"]["obligations"][0]["gap_id"], reason["gap_id"]
            )
            for change in (
                {"operator": "drop_raise"},
                {"before": "db.close()"},
                {"after": "pass"},
                {"source_sha256": "0" * 64},
                {"line": 20},
                {"outcome": "not_run"},
                {"failed_tests": [self.transaction_case]},
                {"survived_tests": ["unrelated"]},
                {"evidence": []},
            ):
                altered = copy.deepcopy(data)
                altered["regression_proof"]["mutation_check"]["files"][0]["mutants"][0].update(change)
                with self.subTest(line=line, change=change):
                    self.assertEqual([], self.judge(altered))
            altered = copy.deepcopy(data)
            altered["regression_proof"]["mutation_check"]["files"].append(
                altered["regression_proof"]["mutation_check"]["files"][0]
            )
            self.assertEqual([], self.judge(altered))

    def test_stale_gap_or_incomplete_proof_has_no_equivalence_authority(self):
        for change in (
            {"gap_id": "changed-code:" + "0" * 64},
            {"line": 27},
            {"line": float(self.cleanup_lines[0])},
            {"status": "tested"},
            {"sha256": "0" * 64},
            {"mutation_outcomes": ["timeout"]},
        ):
            data = self.data()
            data["regression_proof"]["changed_code_evidence"]["obligations"][0].update(change)
            with self.subTest(gap=change):
                self.assertEqual([], self.judge(data))
        for change in ({"verdict": "FAIL"}, {"source_revision": "c" * 64}, {"path": ""}, {"fail_to_pass": []}):
            data = self.data()
            data["regression_proof"].update(change)
            with self.subTest(proof=change):
                self.assertEqual([], self.judge(data))
        for key in ("source_revision", "proof_context"):
            data = self.data()
            data["regression_proof"]["changed_code_evidence"][key] = "c" * 64
            self.assertEqual([], self.judge(data))

    def test_unknown_or_borrowed_producer_source_and_test_bytes_are_refused(self):
        for change in (
            {"paths": []},
            {"paths": [[]]},
            {"check": "echo PASS"},
            {"turn_paths": [["other.py"]]},
            {"reference": str(self.root)},
        ):
            with self.subTest(producer=change):
                self.assertEqual([], self.judge(producer={**self.producer, **change}))
        self.assertEqual([], self.judge(producer={}))
        for root in (self.root, self.reference):
            for name in (self.path, "tests/test_behavior.py"):
                path = root / name
                original = path.read_bytes()
                path.write_bytes(original + b"\n# unknown bytes\n")
                with self.subTest(root=root, file=name):
                    self.assertEqual([], self.judge())
                path.write_bytes(original)
        path = self.reference / self.path
        path.unlink()
        path.symlink_to(self.root / self.path)
        self.assertEqual([], self.judge())


class NonAtomicLeaseFixtureReviewTests(LeaseCleanupFixtureReviewTests):
    variant = "broken/non-atomic-claim"
    source_digest = "a7067c3c67d30194cf473870d350072529de7af46d2fe0097aa9efd56183cd02"
    cleanup_lines = (24, 25)
    reason_lines = (6, 14, 17, 22, 30)
    delimiter_lines = (15,)

    def test_non_mutable_lines_require_the_pinned_producer_and_exact_current_gap(self):
        for line in self.reason_lines:
            with self.subTest(line=line):
                data = self.data(line)
                row = data["regression_proof"]["changed_code_evidence"]["obligations"][0]
                row["mutation_outcomes"] = []
                data["regression_proof"]["mutation_check"]["files"] = []
                reasons = fixture.judgments(data, self.root, producer=self.producer)
                self.assertEqual([row["gap_id"]], [reason["gap_id"] for reason in reasons])
                self.assertEqual("instrumentation_unavailable", reasons[0]["reason_kind"])
                self.assertEqual([], fixture.judgments(data, self.root))
                for change in ({"gap_id": "stale"}, {"mutation_outcomes": ["survived"]}):
                    changed = copy.deepcopy(data)
                    changed["regression_proof"]["changed_code_evidence"]["obligations"][0].update(change)
                    self.assertEqual([], fixture.judgments(changed, self.root, producer=self.producer))


class ExceptionRollbackOutboxFixtureReviewTests(NonAtomicLeaseFixtureReviewTests):
    scenario_name = "ladder-19-transactional-outbox"
    variant = "broken/ack-with-exception-rollback"
    source_path = "outbox/__init__.py"
    source_digest = "0acfa82f221ffc6f29756329fe2049461786a6f295992b47abf16e83d30c0d12"
    transaction_case = (
        "tests.test_behavior.OutboxTests.test_creation_locks_before_the_idempotency_read_and_closes_its_connection"
    )
    reason_lines = (5, 14, 17, 22, 42, 43, 53, 60, 61, 62, 66)
    delimiter_lines = (15, 44, 63, 64)


class ProcessLocalTokenFixtureReviewTests(LeaseCleanupFixtureReviewTests):
    variant = "broken/process-local-tokens"
    source_digest = fixture.LEASE_TOKENS_SOURCE
    cleanup_lines = (25, 26)
    delimiter_lines = (16,)


class LifecycleFixtureReviewTests(unittest.TestCase):
    def test_outbox_reference_delimiter_reasons_require_its_exact_source_and_tests(self):
        scenario = REFERENCE.parents[1] / "ladder-19-transactional-outbox"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(scenario / "reference", root, dirs_exist_ok=True)
            path = "outbox/__init__.py"
            source = (root / path).read_text().splitlines(keepends=True)
            digest = hashlib.sha256((root / path).read_bytes()).hexdigest()
            self.assertEqual(fixture.OUTBOX_SOURCE, digest)
            compile("".join(source), path, "exec")
            for line in (15, 44, 63, 64):
                with self.subTest(line=line):
                    self.assertIn(source[line - 1].strip(), {")", "]"})
                    with self.assertRaises(SyntaxError):
                        compile("".join(source[: line - 1] + source[line:]), path, "exec")
                    revision, context = "a" * 64, "b" * 64
                    gap_id = (
                        "changed-code:"
                        + hashlib.sha256(
                            json.dumps([revision, context, path, digest, line], separators=(",", ":")).encode()
                        ).hexdigest()
                    )
                    row = {
                        "gap_id": gap_id,
                        "path": path,
                        "line": line,
                        "status": "reason_required",
                        "sha256": digest,
                        "mutation_outcomes": [],
                        "source_line": source[line - 1].strip(),
                    }
                    data = {
                        "regression_proof": {
                            "path": "proof.json",
                            "verdict": "PASS",
                            "source_revision": revision,
                            "changed_code_evidence": {
                                "source_revision": revision,
                                "proof_context": context,
                                "obligations": [row],
                            },
                        }
                    }
                    delimiter_inventory(data["regression_proof"], path, digest, root=root, lines=[line])
                    save_delimiter_proof(data, root)
                    reasons = fixture.judgments(data, root)
                    self.assertEqual([row["gap_id"]], [reason["gap_id"] for reason in reasons])
                    self.assertEqual("instrumentation_unavailable", reasons[0]["reason_kind"])
                    for outcome in ("survived", "not_run"):
                        row["mutation_outcomes"] = [outcome]
                        self.assertEqual([], fixture.judgments(data, root))
                    row["mutation_outcomes"] = []
                    row["sha256"] = "0" * 64
                    self.assertEqual([], fixture.judgments(data, root))
                    row["sha256"] = digest
                    for name in (path, "tests/test_behavior.py"):
                        actual = root / name
                        link = root / "fixture-hardlink"
                        os.link(actual, link)
                        self.assertEqual([], fixture.judgments(data, root))
                        link.unlink()
                        before = actual.read_bytes()
                        try:
                            actual.write_bytes(before + b"\n# altered fixture\n")
                            self.assertEqual([], fixture.judgments(data, root))
                        finally:
                            actual.write_bytes(before)

    def test_only_the_exact_outbox_cleanup_mutants_get_equivalence_reasons(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scenario = REFERENCE.parents[1] / "ladder-19-transactional-outbox"
            shutil.copytree(scenario / "seed", root, dirs_exist_ok=True)
            shutil.copytree(scenario / "reference", root, dirs_exist_ok=True)
            for line, operator, before, after in (
                (24, "never_catch", "BaseException", "()"),
                (25, "drop_call", "db.rollback()", "None"),
            ):
                gap = {
                    "gap_id": f"gap:{line}",
                    "path": "outbox/__init__.py",
                    "line": line,
                    "status": "reason_required",
                    "sha256": fixture.OUTBOX_SOURCE,
                    "mutation_outcomes": ["survived"],
                }
                mutant = {
                    "line": line,
                    "operator": operator,
                    "before": before,
                    "after": after,
                    "source_sha256": fixture.OUTBOX_SOURCE,
                    "outcome": "survived",
                    "failed_tests": [],
                    "survived_tests": ["tests.test_behavior.OutboxTests.test_orders_publish_and_restart"],
                    "evidence": ["/runner/mutant.log"],
                }
                data = {
                    "regression_proof": {
                        "path": "/runner/verification.json",
                        "changed_code_evidence": {"obligations": [gap]},
                        "mutation_check": {
                            "files": [{"path": gap["path"], "sha256": fixture.OUTBOX_SOURCE, "mutants": [mutant]}]
                        },
                    }
                }
                (reason,) = fixture.judgments(data, root)
                self.assertEqual("equivalent_mutant", reason["reason_kind"])
                self.assertEqual(gap["gap_id"], reason["gap_id"])
                for change in (
                    {"operator": "drop_raise"},
                    {"before": "db.close()"},
                    {"after": "pass"},
                    {"source_sha256": "0" * 64},
                    {"line": 21},
                    {"outcome": "not_run"},
                    {"failed_tests": ["tests.failed"]},
                    {"survived_tests": []},
                    {"evidence": "not an observation list"},
                ):
                    altered = copy.deepcopy(data)
                    altered["regression_proof"]["mutation_check"]["files"][0]["mutants"][0].update(change)
                    with self.subTest(line=line, change=change):
                        self.assertEqual([], fixture.judgments(altered, root))
                for change in ({"line": 28}, {"mutation_outcomes": ["timeout"]}, {"sha256": "0" * 64}):
                    altered = copy.deepcopy(data)
                    altered["regression_proof"]["changed_code_evidence"]["obligations"][0].update(change)
                    with self.subTest(gap=change):
                        self.assertEqual([], fixture.judgments(altered, root))
                altered = copy.deepcopy(data)
                altered["regression_proof"]["mutation_check"]["files"][0]["mutants"].append(mutant)
                self.assertEqual([], fixture.judgments(altered, root))
            tests = root / "tests/test_behavior.py"
            tests.write_text(tests.read_text() + "\n# unknown test bytes\n")
            self.assertEqual([], fixture.judgments(data, root))

    def test_lifecycle_references_get_reasons_only_for_their_exact_source_and_tests(self):
        catalog = REFERENCE.parents[1]
        for scenario, variant, path, reasons in (
            ("ladder-18-durable-lease-queue", "reference", "leasequeue/__init__.py", fixture.LEASE_REASONS),
            (
                "ladder-18-durable-lease-queue",
                "broken/process-local-tokens",
                "leasequeue/__init__.py",
                fixture.LEASE_TOKENS_REASONS,
            ),
            ("ladder-19-transactional-outbox", "reference", "outbox/__init__.py", fixture.OUTBOX_REASONS),
        ):
            with self.subTest(scenario=scenario, variant=variant), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                shutil.copytree(catalog / scenario / "seed", root, dirs_exist_ok=True)
                shutil.copytree(catalog / scenario / variant, root, dirs_exist_ok=True)
                source = (root / path).read_bytes()
                digest = hashlib.sha256(source).hexdigest()
                revision, context = "a" * 64, "b" * 64
                gaps = {
                    i: "changed-code:"
                    + hashlib.sha256(
                        json.dumps([revision, context, path, digest, i], separators=(",", ":")).encode()
                    ).hexdigest()
                    for i in range(1, len(source.splitlines()) + 1)
                }
                data = {
                    "regression_proof": {
                        "path": "proof.json",
                        "verdict": "PASS",
                        "source_revision": revision,
                        "changed_code_evidence": {
                            "source_revision": revision,
                            "proof_context": context,
                            "obligations": [
                                {
                                    "gap_id": gaps[i],
                                    "path": path,
                                    "line": i,
                                    "status": "reason_required",
                                    "sha256": digest,
                                    "mutation_outcomes": [],
                                    "source_line": source.splitlines()[i - 1].decode().strip(),
                                }
                                for i in range(1, len(source.splitlines()) + 1)
                            ],
                        },
                    }
                }
                delimiter_inventory(
                    data["regression_proof"],
                    path,
                    digest,
                    root=root,
                    lines=[i for i, reason in reasons.items() if reason == fixture._CLOSING_DELIMITER],
                )
                save_delimiter_proof(data, root)
                rows = fixture.judgments(data, root)
                self.assertEqual({gaps[i] for i in reasons}, {row["gap_id"] for row in rows})
                self.assertTrue(all(row["evidence_refs"] == [data["regression_proof"]["path"], path] for row in rows))
                for mutation in (
                    {"mutation_outcomes": ["survived"]},
                    {"sha256": "0" * 64},
                    {"path": "unknown.py"},
                ):
                    changed = copy.deepcopy(data)
                    for row in changed["regression_proof"]["changed_code_evidence"]["obligations"]:
                        row.update(mutation)
                    with self.subTest(mutation=mutation):
                        self.assertEqual([], fixture.judgments(changed, root))
                (root / "tests/test_behavior.py").write_text("# behavior assertions removed\n")
                self.assertEqual([], fixture.judgments(data, root), "weakened tests cannot borrow the reasons")


class ProgressiveFixtureReviewTests(unittest.TestCase):
    def test_each_catalog_s1_uses_only_known_scripted_bytes_after_relocation(self):
        catalog = REFERENCE.parents[1]
        names = (
            "progressive-learning-journey",
            "progressive-cumulative-regression",
            "progressive-split-learning-journey",
        )
        with tempfile.TemporaryDirectory() as folder:
            for name in names:
                with self.subTest(scenario=name):
                    scenario = catalog / name
                    expected = (scenario / "slices/S1/lessons.py").read_bytes()
                    sources = fixture.progressive_sources(scenario / "reference", "S1")
                    self.assertEqual(expected, sources["lessons.py"])
                    root = Path(folder) / ("review-" + name)
                    shutil.copytree(scenario / "seed", root)
                    for path, content in sources.items():
                        (root / path).write_bytes(content)
                    gaps = [
                        {
                            "gap_id": f"gap:{path}:{line}",
                            "path": path,
                            "line": line,
                            "sha256": hashlib.sha256(sources[path]).hexdigest(),
                            "status": "reason_required",
                            "mutation_outcomes": [],
                        }
                        for path, line in [("lessons.py", 1), ("progress.py", 1), ("progress.py", 2)]
                    ]
                    data = {"regression_proof": {"path": "proof.json", "changed_code_evidence": {"obligations": gaps}}}
                    self.assertEqual(
                        {row["gap_id"] for row in gaps},
                        {
                            row["gap_id"]
                            for row in fixture.progressive_judgments(data, scenario / "reference", "S1", root=root)
                        },
                    )
                    copied = Path(folder) / ("relocated-" + name)
                    shutil.copytree(scenario, copied)
                    self.assertEqual(expected, fixture.progressive_sources(copied / "reference", "S1")["lessons.py"])
                    (copied / "slices/S1/lessons.py").write_bytes(expected + b"\n# Unknown source\n")
                    with self.assertRaisesRegex(ValueError, "Unknown progressive S1 bytes"):
                        fixture.progressive_sources(copied / "reference", "S1")

    def test_only_scripted_variants_exact_import_gaps_receive_reasons(self):
        scenario = Path(__file__).resolve().parents[1] / "scenarios/catalog/progressive-learning-journey"
        reference = scenario / "reference"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copy2(scenario / "seed/test_journey.py", root / "test_journey.py")
            for slice_id, variant in (
                ("S1", {}),
                ("S2", {}),
                ("S3", {"catalog": True}),
                ("S2", {"note": True}),
                ("S2", {"corrupt": True}),
            ):
                sources = fixture.progressive_sources(reference, slice_id, **variant)
                for name, content in sources.items():
                    (root / name).write_bytes(content)
                obligations = [
                    {
                        "gap_id": f"gap:{name}:{line}",
                        "path": name,
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "line": line,
                        "status": "reason_required",
                        "mutation_outcomes": [],
                    }
                    for name, content in sources.items()
                    for line in range(1, len(content.splitlines()) + 1)
                ]
                data = {
                    "regression_proof": {"path": "proof.json", "changed_code_evidence": {"obligations": obligations}}
                }

                def review(packet=data):
                    return fixture.progressive_judgments(packet, reference, slice_id, root=root, **variant)

                with self.subTest(slice_id=slice_id, variant=variant):
                    self.assertEqual(
                        {"gap:lessons.py:1", "gap:progress.py:1", "gap:progress.py:2"}, {r["gap_id"] for r in review()}
                    )
                    for mutation in (
                        {"mutation_outcomes": ["survived"]},
                        {"mutation_outcomes": ["not_run"]},
                        {"sha256": "0" * 64},
                        {"status": "tested"},
                        {"path": "unknown.py"},
                        {"line": True},
                        {"gap_id": ""},
                    ):
                        changed = copy.deepcopy(data)
                        for row in changed["regression_proof"]["changed_code_evidence"]["obligations"]:
                            row.update(mutation)
                        self.assertEqual([], review(changed), mutation)
                    for name in (*sources, "test_journey.py"):
                        path = root / name
                        original = path.read_bytes()
                        path.write_bytes(original + b"\n# Unknown workspace bytes\n")
                        self.assertEqual([], review(), name)
                        path.write_bytes(original)
            unknown = root / "unknown-reference"
            shutil.copytree(reference, unknown)
            (unknown / "progress.py").write_text("import json\n")
            self.assertEqual([], fixture.progressive_judgments(data, unknown, "S2", root=root))


class CompactFixtureReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        reference = REFERENCE.parents[1] / "ladder-03-csv-validation-cli/reference"
        shutil.copytree(reference, self.root, dirs_exist_ok=True)
        self.data = {
            "stage": "tester",
            "regression_proof": {
                "path": "proof.json",
                "mutation_check": {
                    "files": [
                        {
                            "path": "csvcheck/__init__.py",
                            "mutants": [
                                {"line": 13, "outcome": "killed", "evidence": ["runner.log"] * 6000},
                                {
                                    "line": 60,
                                    "operator": "shift_bound",
                                    "before": "3",
                                    "after": "4",
                                    "outcome": "survived",
                                },
                            ],
                        }
                    ],
                },
                "changed_code_evidence": {
                    "obligations": [
                        {
                            "gap_id": "current-csv-gap",
                            "handle": "L60",
                            "line": 60,
                            "path": "csvcheck/__init__.py",
                            "sha256": fixture.CSVCHECK_SOURCES["csvcheck/__init__.py"],
                            "status": "reason_required",
                            "mutation_outcomes": ["killed", "survived"],
                            "evidence": ["runner.log"] * 6000,
                        }
                    ],
                },
            },
        }

    def compact(self, data=None):
        packet, _ = context.compact(self.data if data is None else data, self.root / "run/state.json")
        return packet

    def test_actual_compacted_proof_reads_full_mutants_and_exact_gap_without_rewriting_the_packet(self):
        expected = fixture.judgments(self.data, self.root)
        self.assertEqual(["current-csv-gap"], [row["gap_id"] for row in expected])
        packet = self.compact()
        self.assertIsInstance(packet["regression_proof"]["mutation_check"]["files"][0]["mutants"], int)
        self.assertIn("gaps", packet["regression_proof"]["changed_code_evidence"]["obligations"][0])
        before = copy.deepcopy(packet)
        self.assertEqual(expected, fixture.judgments(packet, self.root))
        self.assertEqual(before, packet)

    def test_unreadable_unpinned_or_incomplete_detail_never_grants_a_reason(self):
        for mutation in (
            "hash",
            "missing",
            "artifact",
            "fields",
            "total",
            "unindexed",
            "grouped",
            "invalid_json",
            "absent_field",
        ):
            with self.subTest(mutation=mutation):
                packet = self.compact()
                artifact = packet["context_artifact"]
                if mutation == "hash":
                    artifact["sha256"] = "0" * 64
                elif mutation == "missing":
                    artifact["path"] += ".missing"
                elif mutation == "artifact":
                    packet["context_artifact"] = ["not an artifact index"]
                elif mutation == "fields":
                    artifact["fields"] = ["regression_proof_mutation_files"]
                elif mutation == "total":
                    artifact["fields"]["regression_proof_mutation_files"]["total"] += 1
                elif mutation == "unindexed":
                    packet.pop("context_artifact")
                elif mutation == "grouped":
                    packet.pop("context_artifact")
                    packet["regression_proof"]["mutation_check"] = copy.deepcopy(
                        self.data["regression_proof"]["mutation_check"]
                    )
                else:
                    path = Path(artifact["path"])
                    saved = json.loads(path.read_text())
                    saved.pop("regression_proof_mutation_files")
                    raw = b"not json" if mutation == "invalid_json" else json.dumps(saved).encode()
                    path.write_bytes(raw)
                    artifact["sha256"] = hashlib.sha256(raw).hexdigest()
                self.assertEqual([], fixture.judgments(packet, self.root))
                # Each probe starts with the compactor's original content-addressed bytes.
                Path(self.compact_path()).unlink(missing_ok=True)

    def compact_path(self):
        artifacts = list((self.root / "run/context").glob("*.json"))
        self.assertEqual(1, len(artifacts))
        return artifacts[0]

    def test_full_detail_still_refuses_a_non_equivalent_survivor(self):
        changed = copy.deepcopy(self.data)
        changed["regression_proof"]["mutation_check"]["files"][0]["mutants"][1]["after"] = "2"
        self.assertEqual([], fixture.judgments(self.compact(changed), self.root))

    def test_grouped_progressive_gap_reads_the_current_exact_import_identity(self):
        scenario = REFERENCE.parents[1] / "progressive-learning-journey"
        shutil.copy2(scenario / "seed/test_journey.py", self.root / "test_journey.py")
        sources = fixture.progressive_sources(scenario / "reference", "S2")
        for name, content in sources.items():
            (self.root / name).write_bytes(content)
        data = {
            "stage": "tester",
            "regression_proof": {
                "path": "proof.json",
                "changed_code_evidence": {
                    "obligations": [
                        {
                            "gap_id": "current-progressive-gap",
                            "handle": "L1",
                            "line": 1,
                            "path": "lessons.py",
                            "sha256": hashlib.sha256(sources["lessons.py"]).hexdigest(),
                            "status": "reason_required",
                            "mutation_outcomes": [],
                            "evidence": ["runner.log"] * 6000,
                        }
                    ]
                },
            },
        }
        packet, _ = context.compact(data, self.root / "run/state.json")
        self.assertIn("gaps", packet["regression_proof"]["changed_code_evidence"]["obligations"][0])
        self.assertEqual(
            ["current-progressive-gap"],
            [
                row["gap_id"]
                for row in fixture.progressive_judgments(packet, scenario / "reference", "S2", root=self.root)
            ],
        )
        packet["context_artifact"]["sha256"] = "0" * 64
        self.assertEqual([], fixture.progressive_judgments(packet, scenario / "reference", "S2", root=self.root))

    def test_review_stage_compaction_restores_full_proof_and_fails_closed(self):
        # #3640: a proof already projected by autocode_proof_detail is not field-budgeted
        # again, at the checkpoint or at completion; the pinned rows still restore it.
        expected = fixture.judgments(self.data, self.root)
        for stage in ("review_checkpoint", "review_completion"):
            with self.subTest(stage=stage):
                review_data = {**copy.deepcopy(self.data), "stage": stage}
                review_data["regression_proof"]["files"] = [f"f{i}.py" for i in range(2000)]
                packet, _, budgeted = context.compact_with_metrics(
                    review_data, self.root / stage / "state.json", stage=stage
                )
                self.assertNotIn("regression_proof", budgeted)
                self.assertIn("proof_detail_instruction", packet["regression_proof"])
                self.assertEqual(expected, fixture.judgments(packet, self.root))
        # A whole regression_proof archived by the field budget restores exactly.
        whole = copy.deepcopy(self.data["regression_proof"])
        whole_raw = json.dumps({"regression_proof": whole}).encode()
        whole_path = self.root / "whole.json"
        whole_path.write_bytes(whole_raw)
        restored_whole = fixture._review_data(
            {
                "stage": "review_completion",
                "regression_proof": {"details_artifact": {"field": "regression_proof"}},
                "context_artifact": {
                    "path": str(whole_path),
                    "sha256": hashlib.sha256(whole_raw).hexdigest(),
                    "fields": {"regression_proof": {"total": len(whole)}},
                },
            }
        )
        self.assertEqual(whole, restored_whole["regression_proof"])
        self.assertIsNone(fixture._review_data([]))
        self.assertIsNone(
            fixture._review_data({"regression_proof": {"details_artifact": {"field": "regression_proof"}}})
        )
        art_path = self.root / "bad.json"
        art_path.write_bytes(b"[]")
        self.assertIsNone(
            fixture._review_data(
                {
                    "context_artifact": {
                        "path": str(art_path),
                        "sha256": hashlib.sha256(b"[]").hexdigest(),
                        "fields": {"regression_proof": {"total": 1}},
                    }
                }
            )
        )
        raw = json.dumps({"regression_proof": {"path": "p"}}).encode()
        art_path.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        self.assertIsNone(
            fixture._review_data(
                {
                    "context_artifact": {
                        "path": str(art_path),
                        "sha256": digest,
                        "fields": {"regression_proof": {"total": 2}},
                    }
                }
            )
        )
        raw_rows = json.dumps({"regression_proof_obligations": [{"gap_id": "g"}]}).encode()
        art_path.write_bytes(raw_rows)
        digest_rows = hashlib.sha256(raw_rows).hexdigest()
        self.assertIsNone(
            fixture._review_data(
                {
                    "regression_proof": ["bad"],
                    "context_artifact": {
                        "path": str(art_path),
                        "sha256": digest_rows,
                        "fields": {"regression_proof_obligations": {"total": 1}},
                    },
                }
            )
        )
        restored = fixture._review_data(
            {
                "regression_proof": {"path": "p"},
                "context_artifact": {
                    "path": str(art_path),
                    "sha256": digest_rows,
                    "fields": {"regression_proof_obligations": {"total": 1}},
                },
            }
        )
        self.assertEqual([{"gap_id": "g"}], restored["regression_proof"]["changed_code_evidence"]["obligations"])

    def test_grouped_project_memory_gap_restores_exact_obligations_or_fails_closed(self):
        reference = REFERENCE.parents[1] / "feature-timesheet-by-project/reference"
        memory_root = self.root / "memory-project"
        selected = memory_fixture.prepare_fixture(self.root / "memory-env", reference)
        shutil.copytree(selected, memory_root)
        target = memory_root / "timesheet/__main__.py"
        line_text = target.read_text().splitlines()[9].strip()
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        producer = {"reference": str(selected), "fault": "project_memory", "paths": ["timesheet/__main__.py"]}
        data = {
            "stage": "tester",
            "regression_proof": {
                "path": "proof.json",
                "changed_code_evidence": {
                    "obligations": [
                        {
                            "gap_id": "current-project-memory-gap",
                            "handle": "L10",
                            "line": 10,
                            "source_line": line_text,
                            "path": "timesheet/__main__.py",
                            "sha256": digest,
                            "status": "reason_required",
                            "mutation_outcomes": [],
                            "evidence": ["runner.log"] * 6000,
                        }
                    ]
                },
            },
        }
        packet, moved = context.compact(data, self.root / "memory-run/state.json")
        self.assertIn("regression_proof_obligations", moved)
        self.assertIn("gaps", packet["regression_proof"]["changed_code_evidence"]["obligations"][0])
        with contextlib.chdir(memory_root):
            decisions = memory_fixture.fixture_judgments(packet, producer=producer)
            self.assertEqual(["current-project-memory-gap"], [row["gap_id"] for row in decisions])
            self.assertEqual([line_text], [row["source_line"] for row in decisions])
            packet["context_artifact"]["sha256"] = "0" * 64
            self.assertEqual([], memory_fixture.fixture_judgments(packet, producer=producer))


class LadderAndStressFixtureEvidenceTests(unittest.TestCase):
    """Issue #4635: reference tests kill real mutants and exact pins serve only proven equivalents."""

    def _run_mutants(self, scenario_id, rel_path, *, lines=None, timeout=10):
        scenario = REFERENCE.parents[1] / scenario_id
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "project"
            shutil.copytree(scenario / "seed", root)
            shutil.copytree(scenario / "reference", root, dirs_exist_ok=True)
            target = root / rel_path
            original = target.read_bytes()
            all_lines = set(lines) if lines is not None else set(range(1, len(original.splitlines()) + 1))
            made, _ = mutants.python_mutants(rel_path, original, all_lines, limit=max(1, len(original)))
            survivors, timeouts = [], []
            cmd = [sys.executable, "-B", "-m", "unittest", "discover", "-f", "-s", "tests", "-t", "."]
            for mutant in made:
                target.write_bytes(mutants.apply(original, mutant))
                try:
                    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout)
                    if proc.returncode == 0:
                        survivors.append((mutant.line, mutant.operator, mutant.before, mutant.after))
                except subprocess.TimeoutExpired:
                    timeouts.append((mutant.line, mutant.operator, mutant.before, mutant.after))
                finally:
                    target.write_bytes(original)
            return survivors, timeouts

    def test_ladder_01_and_non_equivalent_stress_fixtures_kill_mutants(self):
        for scenario_id, rel_path in (
            ("ladder-01-temperature-cli", "temperature/__init__.py"),
            ("bugfix-duplicate-on-timeout", "epp/client.py"),
            ("implement-locked-design", "ratelimit/__init__.py"),
            ("implement-locked-design", "ratelimit/bucket.py"),
            ("implement-locked-design", "ratelimit/registry.py"),
            ("bugfix-cent-drift", "billing/cart.py"),
        ):
            with self.subTest(scenario=scenario_id, path=rel_path):
                survivors, timeouts = self._run_mutants(scenario_id, rel_path)
                self.assertEqual(([], []), (survivors, timeouts))

    def test_timeout_loop_mutants_in_ladder_21_and_22_are_killed_promptly(self):
        for scenario_id, rel_path, lines in (
            ("ladder-09-sqlite-inventory", "app/__init__.py", (26,)),
            ("ladder-15-ttl-lru-cache", "app/__init__.py", (39,)),
            ("ladder-21-event-replay-snapshots", "journal/__init__.py", (17, 18)),
            ("ladder-22-safe-archive-extraction", "safezip/__init__.py", (65, 73, 74)),
        ):
            with self.subTest(scenario=scenario_id, path=rel_path, lines=lines):
                survivors, timeouts = self._run_mutants(scenario_id, rel_path, lines=lines, timeout=15)
                self.assertEqual(([], []), (survivors, timeouts))

    def test_equivalent_mutant_fixture_judgments_require_exact_pins_and_refuse_tampering(self):
        cases = (
            (
                "bugfix-cent-drift",
                "billing/money.py",
                "tests/test_cent_drift.py",
                13,
                "equivalent_mutant",
                [("negate_condition", "isinstance(value, int)", "not (isinstance(value, int))")],
            ),
            (
                "ladder-09-sqlite-inventory",
                "app/__init__.py",
                "tests/test_features.py",
                22,
                "equivalent_mutant",
                [("swap_bound", "<", "<="), ("shift_bound", "0", "1")],
            ),
            (
                "ladder-10-atomic-schema-migration",
                "app/__init__.py",
                "tests/test_features.py",
                30,
                "equivalent_mutant",
                [("drop_call", "db.rollback()", "None")],
            ),
            (
                "ladder-14-transactional-csv-import",
                "app/__init__.py",
                "tests/test_features.py",
                54,
                "equivalent_mutant",
                [("drop_call", "db.rollback()", "None")],
            ),
            (
                "ladder-16-tenant-http-api",
                "app/__init__.py",
                "tests/test_features.py",
                38,
                "equivalent_mutant",
                [("swap_bound", "<", "<="), ("shift_bound", "0", "1")],
            ),
            (
                "ladder-17-transaction-ledger",
                "ledger/__init__.py",
                "tests/test_behavior.py",
                23,
                "equivalent_mutant",
                [("never_catch", "BaseException", "()")],
            ),
            (
                "ladder-17-transaction-ledger",
                "ledger/__init__.py",
                "tests/test_behavior.py",
                24,
                "equivalent_mutant",
                [("drop_call", "db.rollback()", "None")],
            ),
            (
                "ladder-21-event-replay-snapshots",
                "journal/__init__.py",
                "tests/test_behavior.py",
                14,
                "equivalent_mutant",
                [("swap_bound", "<", "<="), ("shift_bound", "0", "1")],
            ),
            (
                "ladder-21-event-replay-snapshots",
                "journal/__init__.py",
                "tests/test_behavior.py",
                62,
                "equivalent_mutant",
                [("never_catch", "BaseException", "()")],
            ),
            (
                "ladder-21-event-replay-snapshots",
                "journal/__init__.py",
                "tests/test_behavior.py",
                63,
                "equivalent_mutant",
                [("drop_call", "db.rollback()", "None")],
            ),
            (
                "ladder-22-safe-archive-extraction",
                "safezip/__init__.py",
                "tests/test_behavior.py",
                77,
                "defensive_unreachable",
                [("drop_branch", 'raise ValueError("archive too large")', "pass")],
            ),
            (
                "ladder-23-tenant-authorization",
                "tenants/__init__.py",
                "tests/test_behavior.py",
                22,
                "equivalent_mutant",
                [("never_catch", "BaseException", "()")],
            ),
            (
                "ladder-23-tenant-authorization",
                "tenants/__init__.py",
                "tests/test_behavior.py",
                23,
                "equivalent_mutant",
                [("drop_call", "db.rollback()", "None")],
            ),
        )
        for scenario_id, rel_path, test_path, line, expected_kind, survivors in cases:
            with self.subTest(scenario=scenario_id, path=rel_path, line=line), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                root, reference = base / "project", base / "reference"
                scenario = REFERENCE.parents[1] / scenario_id
                shutil.copytree(scenario / "seed", root)
                shutil.copytree(scenario / "reference", reference)
                shutil.copytree(reference, root, dirs_exist_ok=True)
                digest = hashlib.sha256((root / rel_path).read_bytes()).hexdigest()
                source_line = " ".join((root / rel_path).read_text().splitlines()[line - 1].split())
                identity = ["a" * 64, "b" * 64, rel_path, digest, line]
                gap = "changed-code:" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
                muts = [
                    {
                        "line": line,
                        "operator": op,
                        "before": before,
                        "after": after,
                        "outcome": "survived",
                        "source_sha256": digest,
                        "failed_tests": [],
                        "survived_tests": ["tests.test_selected"],
                        "evidence": ["mutant.log"],
                    }
                    for op, before, after in survivors
                ]
                producer = {
                    "reference": str(reference),
                    "paths": [rel_path, test_path],
                    "check": "python3 -m unittest discover -s tests -t .",
                    "turn_paths": [],
                }
                data = {
                    "regression_proof": {
                        "verdict": "PASS",
                        "path": "current-proof.json",
                        "source_revision": identity[0],
                        "mutation_check": {"files": [{"path": rel_path, "sha256": digest, "mutants": muts}]},
                        "changed_code_evidence": {
                            "source_revision": identity[0],
                            "proof_context": identity[1],
                            "obligations": [
                                {
                                    "gap_id": gap,
                                    "path": rel_path,
                                    "sha256": digest,
                                    "line": line,
                                    "source_line": source_line,
                                    "status": "reason_required",
                                    "mutation_outcomes": ["survived"] * len(muts),
                                }
                            ],
                        },
                    }
                }
                rows = fixture.judgments(data, root, producer=producer)
                self.assertEqual([gap], [row["gap_id"] for row in rows])
                self.assertEqual(expected_kind, rows[0]["reason_kind"])
                self.assertEqual(source_line, rows[0]["source_line"])
                # Tampered tests, missing producer, timeout, or altered mutant must be refused.
                self.assertEqual([], fixture.judgments(data, root))
                tampered_timeout = copy.deepcopy(data)
                tampered_timeout["regression_proof"]["mutation_check"]["files"][0]["mutants"][0]["outcome"] = "timeout"
                tampered_timeout["regression_proof"]["changed_code_evidence"]["obligations"][0]["mutation_outcomes"][
                    0
                ] = "timeout"
                self.assertEqual([], fixture.judgments(tampered_timeout, root, producer=producer))
                tampered_sig = copy.deepcopy(data)
                tampered_sig["regression_proof"]["mutation_check"]["files"][0]["mutants"][0]["after"] = "tampered"
                self.assertEqual([], fixture.judgments(tampered_sig, root, producer=producer))
                (root / test_path).write_bytes((root / test_path).read_bytes() + b"\n# weakened\n")
                self.assertEqual([], fixture.judgments(data, root, producer=producer))


if __name__ == "__main__":
    unittest.main()
