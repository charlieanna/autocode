"""Regression tests for guard: test preservation across acceptance_tests and protected_oracles (#4458)."""

from __future__ import annotations

import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_acceptance_tests as acceptance
import autocode_acceptance_tests_job as acceptance_job
import autocode_changed_code_rework as changed_code_rework
import autocode_contract_identity as contracts
import autocode_guard_tests as guard_tests
import autocode_protected_commands as protected_commands
import autocode_protected_oracles as protected_oracles
import autocode_util as util
import autocode_verify as verify


def _init_repo(root: Path, test_source: str) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    (root / "worker.py").write_text("def process(x):\n    return x + 1\n")
    tests_dir = root / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    (tests_dir / "__init__.py").write_text("")
    (tests_dir / "test_worker.py").write_text(test_source)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)


def _approved_state(
    root: Path,
    run_dir: Path,
    criteria: list[dict],
    *,
    protected: dict,
    pending_case_ids: list[str] | None = None,
) -> dict:
    body = {
        "goal_summary": "Add thread-safe batch processing",
        "open_blocking_questions": [],
        "acceptance_criteria": criteria,
        "milestones": [
            {
                "id": "M1",
                "title": "Batch processing",
                "depends_on": [],
                "affected_paths": ["worker.py", "tests/test_worker.py"],
                "acceptance_criteria": [row["id"] for row in criteria],
            }
        ],
    }
    contract = {"task_id": "task-1", "revision": 1, "body": body, "origin": "planner"}
    contract["hash"] = util.digest({k: contract[k] for k in ("task_id", "revision", "body")})
    approval_ev = {
        "kind": "goal_approval",
        "token": contracts.token(contract),
        "actor": "user_cli",
        "at": "2026-12-03T08:00:00Z",
    }
    contract["approval_status"] = "approved"
    contract["approval_event"] = approval_ev
    return {
        "version": 3,
        "task_id": "task-1",
        "task": "Add thread-safe batch processing",
        "workspace": str(root),
        "run_dir": str(run_dir),
        "status": "RUNNING",
        "phase": "EXECUTING",
        "next_stage": acceptance.STAGE,
        "iteration": 1,
        "source_revision": util.snapshot(root)["revision"],
        "goal_contract": contract,
        "current_task": {
            "id": "T1",
            "milestone_id": "M1",
            "contract_hash": contract["hash"],
            "contract_revision": 1,
            "affected_paths": ["worker.py", "tests/test_worker.py"],
            "acceptance_criteria": [row["id"] for row in criteria],
        },
        "settings": {"protected_tests": protected},
        "user_events": [approval_ev],
        acceptance.KEY: {
            "receipts": {},
            "pending_case_ids": pending_case_ids or [row["id"] for row in criteria],
            "resume_stage": "builder",
        },
    }


class GuardTestsPreservationTests(unittest.TestCase):
    ORIGINAL_TEST = (
        "import unittest\n"
        "from worker import process\n\n\n"
        "class WorkerTests(unittest.TestCase):\n"
        "    def test_single_item_guard(self):\n"
        "        self.assertEqual(2, process(1))\n\n"
        "    def test_legacy_behavior(self):\n"
        "        self.assertEqual(1, process(0))\n"
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        self.run_dir = Path(self._tmp.name) / "run"
        self.run_dir.mkdir()
        _init_repo(self.root, self.ORIGINAL_TEST)
        files = protected_oracles.inventory(self.root, verify.is_test_path)
        self.command = f"{sys.executable} -m unittest discover -s tests -t ."
        self.protected = protected_oracles.retain(self.root, self.run_dir, files, self.command)

    def test_adding_focused_test_and_helper_alongside_untouched_guard_passes_both_gates(self):
        criteria = [
            {"id": "C1", "criterion": "Keep single item", "verification_method": "guard: test_single_item_guard"},
            {"id": "C2", "criterion": "Support batch", "verification_method": "test: test_c2_batch"},
        ]
        updated = (
            "import threading\n"
            "import unittest\n"
            "from worker import process\n\n\n"
            "def _helper(val):\n"
            "    return process(val)\n\n\n"
            "class WorkerTests(unittest.TestCase):\n"
            "    def test_single_item_guard(self):\n"
            "        self.assertEqual(2, process(1))\n\n"
            "    def test_legacy_behavior(self):\n"
            "        self.assertEqual(1, process(0))\n\n"
            "    def test_c2_batch(self):\n"
            "        self.assertEqual(10, _helper(9))\n"
        )
        (self.root / "tests" / "test_worker.py").write_text(updated)
        state = _approved_state(self.root, self.run_dir, criteria, protected=self.protected)
        self.assertEqual([], guard_tests.modified_guards(state, self.root))

        # 1. acceptance_tests_job.apply accepts when C1 guard passes and new C2 test fails on base
        report = {
            "summary": "Added focused C2 test while keeping C1 untouched",
            "tests": [
                {"case_id": "C1", "test_name": "test_single_item_guard", "file": "tests/test_worker.py"},
                {"case_id": "C2", "test_name": "test_c2_batch", "file": "tests/test_worker.py"},
            ],
            "already_passing": [],
            "cannot_write": [],
            "tests_run": [self.command],
        }
        record = {
            "output": str(self.run_dir / "acc.json"),
            "changed_files": ["tests/test_worker.py"],
            "source_revision": state["source_revision"],
        }
        acceptance_job.apply(
            state,
            report,
            record,
            self.root,
            run_tests=lambda _files: {
                "command": self.command,
                "exit_code": 1,
                "framework": "unittest",
                "results": {
                    "passed": ["tests.test_worker.WorkerTests.test_single_item_guard"],
                    "failed": ["tests.test_worker.WorkerTests.test_c2_batch"],
                    "skipped": [],
                    "collection_errors": [],
                },
            },
            evidence_dir=self.run_dir / "ev",
        )
        self.assertEqual("builder", state["next_stage"])

        # Fix product so C2 passes on candidate, and verify protected_oracles.replay passes cleanly
        (self.root / "worker.py").write_text("def process(x):\n    return 10 if x == 9 else x + 1\n")
        state["source_revision"] = util.snapshot(self.root)["revision"]
        replay_res = protected_oracles.replay(state, self.root, self.run_dir / "replay", verify.scratch_run, timeout=30)
        self.assertEqual("PASS", replay_res["verdict"])
        self.assertNotIn("modified_guards", replay_res)

    def test_modifying_existing_unsuperseded_guard_fails_both_acceptance_tests_and_protected_oracles(self):
        for method in (
            "guard: test_single_item_guard",
            "guard: test_single_item_guard[plain]",
            "guard: test_single_item_guard[empty cart]",
            "guard: test_single_item_guard[1 - 2]",
            "guard: WorkerTests.test_single_item_guard",
            "guard: WorkerTests::test_single_item_guard",
            "guard: WorkerTests::test_single_item_guard[plain]",
            "guard: tests/test_worker.py::WorkerTests::test_single_item_guard[plain]",
        ):
            with self.subTest(method=method):
                pasted = self.ORIGINAL_TEST.replace(
                    "        self.assertEqual(2, process(1))\n",
                    "        self.assertEqual(2, process(1))\n        self.assertEqual([2, 3], [process(1), process(2)])\n",
                )
                (self.root / "tests" / "test_worker.py").write_text(pasted)
                st = _approved_state(
                    self.root,
                    self.run_dir,
                    [{"id": "C1", "criterion": "Keep single item", "verification_method": method}],
                    protected=self.protected,
                )
                found = guard_tests.modified_guards(st, self.root)
                self.assertEqual(1, len(found))
                self.assertEqual("WorkerTests.test_single_item_guard", found[0]["qualname"])

        criteria = [
            {"id": "C1", "criterion": "Keep single item", "verification_method": "guard: test_single_item_guard"},
            {"id": "C2", "criterion": "Support batch", "verification_method": "test: test_c2_batch"},
        ]
        # Paste extra concurrency assertions directly into the existing guard: method (#4458)
        pasted = (
            self.ORIGINAL_TEST.replace(
                "        self.assertEqual(2, process(1))\n",
                "        self.assertEqual(2, process(1))\n        self.assertEqual([2, 3], [process(1), process(2)])\n",
            )
            + "\n    def test_c2_batch(self):\n        self.assertEqual(2, process(1))\n"
        )
        (self.root / "tests" / "test_worker.py").write_text(pasted)
        state = _approved_state(self.root, self.run_dir, criteria, protected=self.protected)
        violations = guard_tests.modified_guards(state, self.root)
        self.assertEqual(1, len(violations))
        self.assertEqual("C1", violations[0]["case_id"])
        self.assertEqual("WorkerTests.test_single_item_guard", violations[0]["qualname"])

        # 1. acceptance_tests_job.apply intercepts via TestsNeedRewriting (records rewrite feedback, exhausts to raise)
        report = {
            "summary": "Pasted block into guard",
            "tests": [
                {"case_id": "C1", "test_name": "test_single_item_guard", "file": "tests/test_worker.py"},
                {"case_id": "C2", "test_name": "test_c2_batch", "file": "tests/test_worker.py"},
            ],
            "already_passing": [],
            "cannot_write": [],
            "tests_run": [self.command],
        }
        record = {"output": str(self.run_dir / "acc.json"), "changed_files": ["tests/test_worker.py"]}
        for _ in range(acceptance_job.MAX_REWRITES):
            acceptance_job.apply(state, copy.deepcopy(report), record, self.root, evidence_dir=self.run_dir / "ev")
        self.assertIn("Leave original guard: functions untouched", state[acceptance.KEY]["rewrites"][-1]["feedback"])
        with self.assertRaises(acceptance_job.TestsNeedRewriting) as acc_err:
            acceptance_job.apply(state, copy.deepcopy(report), record, self.root, evidence_dir=self.run_dir / "ev")
        self.assertIn("WorkerTests.test_single_item_guard", str(acc_err.exception))

        # 2. protected_oracles.replay fails even when both candidate and original test runs exit 0
        with self.assertRaises(protected_commands.OriginalGateFailure) as gate_err:
            protected_oracles.replay(state, self.root, self.run_dir / "replay-fail", verify.scratch_run, timeout=30)
        self.assertEqual("FAIL", gate_err.exception.receipt["verdict"])
        self.assertEqual(violations, gate_err.exception.receipt["modified_guards"])
        self.assertIn("Leave original guard: functions untouched", gate_err.exception.receipt["error"])

    def test_editing_superseded_test_or_authoring_new_guard_not_on_base_passes(self):
        criteria = [
            {
                "id": "C1",
                "criterion": "Replace legacy 0 behavior",
                "verification_method": "test: test_c1_zero",
                "supersedes": [{"file": "tests/test_worker.py", "test": "test_legacy_behavior"}],
            },
            {
                "id": "C2",
                "criterion": "New guard added in this milestone",
                "verification_method": "guard: WorkerTests::test_brand_new_guard",
            },
        ]
        edited = (
            "import unittest\n"
            "from worker import process\n\n\n"
            "class WorkerTests(unittest.TestCase):\n"
            "    def test_single_item_guard(self):\n"
            "        self.assertEqual(2, process(1))\n\n"
            "    def test_legacy_behavior(self):\n"
            "        self.assertEqual(0, process(0))\n\n"
            "    def test_brand_new_guard(self):\n"
            "        self.assertEqual(3, process(2))\n\n"
            "    def test_c1_zero(self):\n"
            "        self.assertEqual(0, process(0))\n"
        )
        (self.root / "tests" / "test_worker.py").write_text(edited)
        state = _approved_state(self.root, self.run_dir, criteria, protected=self.protected)
        self.assertEqual([], guard_tests.modified_guards(state, self.root))

        # Verify changed_code_rework next_action instructs one focused test without duplicating or editing guards
        rework_state = copy.deepcopy(state)
        rework_state["regression_proof"] = {
            "verdict": "PASS",
            "source_revision": rework_state["source_revision"],
            "changed_code_evidence": {
                "status": "FAIL",
                "source_revision": rework_state["source_revision"],
                "reason": "Changed product lines still need behavioral evidence: worker.py:2",
                "obligations": [{"path": "worker.py", "line": 2, "status": "reason_required", "executed": True}],
            },
        }
        review_rec = {
            "stage": "tester",
            "role": "tester",
            "source_revision": rework_state["source_revision"],
            "output": str(self.run_dir / "tester.json"),
        }
        self.assertTrue(changed_code_rework.route(rework_state, review_rec, investigation_enabled=False))
        self.assertIn("one focused test per open line", rework_state["next_action"])
        self.assertIn("modifying existing guard: tests not in supersedes", rework_state["next_action"])


if __name__ == "__main__":
    unittest.main()
