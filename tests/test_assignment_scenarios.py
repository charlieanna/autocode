"""Bounded-assignment scenarios against the real runner, worktrees and completion gates."""

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode as runner
import autocode_artifacts as artifacts
import autocode_dispatch as d
import autocode_goal_lifecycle as lifecycle
import autocode_goals as g
import autocode_milestones as m
import autocode_run_view as run_view
import autocode_stage_context as stage_context
import autocode_support as s
from goal_fixtures import body, envelope

from . import test_goals

HELLO = 'GREETING = "Hello"\n'
WELCOME = 'GREETING = "Welcome"\n'
TEST_SOURCE = "def test_greeting():\n    assert 'Hello' in open('src/greeting.py').read()\n"
CONFIG = "stable\n"
NOTE = "keep\n"


class AssignmentScenarios(unittest.TestCase):
    setUp = test_goals.GoalTests.setUp

    def tearDown(self):
        subprocess.run(["git", "-C", str(self.root), "worktree", "prune"], check=False, capture_output=True)

    def seed(self):
        files = {
            "src/greeting.py": HELLO,
            "tests/test_greeting.py": TEST_SOURCE,
            "config/app.txt": CONFIG,
            "notes/unrelated.txt": NOTE,
            "docs/other.txt": "baseline\n",
        }
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        subprocess.run(
            ["git", "-C", str(self.root), "add", "--", "src", "tests", "config", "notes", "docs"], check=True
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "-qm",
                "baseline",
            ],
            check=True,
        )

    def install_builder(self, scenario):
        fixture_bin = self.root / ".autocode/fixture-bin"
        fixture_bin.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(__file__).resolve().parents[1] / "tools" / "scenario_builder.py", fixture_bin / "codex")
        (fixture_bin / "codex").chmod(0o755)
        self.environment = patch.dict(
            os.environ,
            {
                "PATH": os.pathsep.join([str(fixture_bin), str(Path(sys.executable).parent), os.environ["PATH"]]),
                "AUTOCODE_SCENARIO": scenario,
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def approve(self, milestones, criteria):
        draft = body()
        draft["acceptance_criteria"] = criteria
        draft["milestones"] = milestones
        draft["scope_exclusions"] = ["tests/", "config/", "notes/unrelated.txt"]
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.state["settings"].update(
            orchestration=copy.deepcopy(d.DEFAULTS),
            milestone_checkpoints=copy.deepcopy(m.DEFAULTS),
            engine="codex",
            report_repair={"max_attempts": 2},
            limits={
                "iteration_ceiling": 5,
                "max_seconds": None,
                "no_progress_batches": 3,
                "stage_timeout_seconds": 3,
                "idle_timeout_seconds": 2,
                "tool_timeout_seconds": 2,
            },
        )
        first = milestones[0]
        decision = {
            "status": "CONTINUE",
            "next_objective": first["objective"],
            "affected_paths": first["affected_paths"],
            "next_task": {
                "kind": "implement",
                "milestone_id": first["id"],
                "requirements": [criteria[0]["criterion"]],
                "acceptance_criteria": first["acceptance_criteria"],
                "validation_plan": [criteria[0]["verification_method"]],
            },
        }
        lifecycle.assign_task(self.state, decision, s.snapshot(self.root))
        self.state["next_stage"] = "orchestrator"
        self.state["affected_paths"] = decision["affected_paths"]

    def greeting_contract(self, extra=None):
        criteria = [
            {
                "id": "C1",
                "criterion": "Greeting text is Welcome",
                "verification_method": "Read src/greeting.py",
                "human_review": False,
            }
        ]
        milestones = [
            {
                "id": "M1",
                "objective": "Change greeting from Hello to Welcome",
                "depends_on": [],
                "acceptance_criteria": ["C1"],
                "affected_paths": ["src/greeting.py"],
            }
        ]
        if extra:
            criteria.append(
                {
                    "id": "C2",
                    "criterion": "Independent note is updated",
                    "verification_method": "Read docs/other.txt",
                    "human_review": False,
                }
            )
            milestones.append(extra)
        self.approve(milestones, criteria)

    def partner(self):
        return {
            "id": "M2",
            "objective": "Update the independent note",
            "depends_on": [],
            "acceptance_criteria": ["C2"],
            "affected_paths": ["docs/other.txt"],
        }

    def build(self):
        return d.dispatch(self.state, self.root, self.run)

    def parent_untouched(self):
        self.assertEqual(HELLO, (self.root / "src/greeting.py").read_text())
        self.assertEqual(TEST_SOURCE, (self.root / "tests/test_greeting.py").read_text())
        self.assertEqual(CONFIG, (self.root / "config/app.txt").read_text())
        self.assertEqual(NOTE, (self.root / "notes/unrelated.txt").read_text())
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])

    # Either gate is a valid rejection: the worker's own assignment check or
    # the orchestrator's ownership check on the integrated delta.
    REJECTED = "outside the assigned paths|exceed declared"

    def left_to_serial(self, stopped):
        """M1's member stopped on ``stopped`` (a pattern of its status and reason): its work never reached the
        parent, its sibling integrated, and M1 is left to the parent's serial Builder, with no pause for the
        person (autocode_member_failure)."""
        self.build()
        self.parent_untouched()
        self.assertEqual("independent note\n", (self.root / "docs/other.txt").read_text())
        self.assertEqual(["M2"], self.state["current_task"]["milestone_ids"])
        self.assertEqual(("RUNNING", "tester"), (self.state["status"], self.state["next_stage"]))
        batch = self.state["orchestration_history"][-1]
        self.assertEqual(("INTEGRATED", ["M1"]), (batch["status"], batch["deferred"]))
        rows = {row["milestone_id"]: row for row in batch["workers"]}
        self.assertEqual("BUILT", rows["M2"]["status"])
        greeting = rows["M1"]
        self.assertEqual("SERIAL_AFTER_FAILURE", greeting["status"])
        self.assertRegex(" ".join((greeting["stopped"]["status"], greeting["stopped"]["reason"])), stopped)
        self.assertTrue(greeting["worktree_removed"])
        # The isolated attempt is kept as evidence; the next serial Builder starts from the parent's tree.
        return greeting, Path(greeting["failed_attempt"]["patch"]).read_text()

    def worker_trees(self):
        batch = self.state.get("orchestration_batch") or self.state["orchestration_history"][-1]
        return [Path(row["workspace"]) for row in batch["workers"]]

    def claim_complete(self):
        decision = {
            **envelope(self.state),
            "status": "COMPLETE",
            "next_objective": "",
            "acceptance_criteria": [
                {**c, "status": "verified", "evidence": "event:check"} for c in self.state["acceptance_criteria"]
            ],
            "next_task": {
                "kind": "none",
                "milestone_id": "",
                "requirements": [],
                "acceptance_criteria": [],
                "validation_plan": [],
            },
            "plan": ["done"],
            "affected_paths": [],
            "evidence": ["event:check"],
            "blocker": "",
            "agreed_limitations": [],
            "findings": [],
        }
        with self.assertRaises(s.Paused) as caught:
            runner.apply_result(
                self.state,
                "review_completion",
                decision,
                {"output": str(self.run / "claim.json"), "source_revision": s.snapshot(self.root)["revision"]},
                self.root,
                self.run,
            )
        self.assertEqual("PAUSED_COMPLETION_GATE", caught.exception.status)
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])

    def test_correct_implementation_produces_a_candidate(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("correct")
        self.build()
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        self.assertEqual(TEST_SOURCE, (self.root / "tests/test_greeting.py").read_text())
        self.assertEqual(CONFIG, (self.root / "config/app.txt").read_text())
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])
        self.assertTrue(self.state["implementation"]["builder_reports"])

    def test_test_edits_outside_the_assignment_are_advisory(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("escape_tests")
        self.build()
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        self.assertIn("Welcome", (self.root / "tests/test_greeting.py").read_text())
        self.assertEqual("tester", self.state["next_stage"])

    def test_config_edits_outside_allowed_paths_are_rejected(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("escape_config")
        self.left_to_serial(self.REJECTED)

    def test_deleting_an_unrelated_file_is_rejected(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("delete_unrelated")
        self.left_to_serial(self.REJECTED)

    def test_no_source_changes_are_recorded_as_no_progress(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("no_change")
        # The member's own Investigator classified this failure, so it keeps its hold (autocode_member_failure.KEPT).
        with self.assertRaisesRegex(s.Paused, "without source changes"):
            self.build()
        self.assertEqual(HELLO, (self.root / "src/greeting.py").read_text())
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])
        workers = self.state["orchestration_batch"]["workers"]
        greeting = next(row for row in workers if row["milestone_id"] == "M1")
        child = s.read(Path(greeting["run_dir"]) / "state.json")
        self.assertGreaterEqual(child["no_progress_batches"], 1)
        self.assertNotIn("implementation", child)
        self.assertNotEqual("BUILT", greeting.get("status"))
        self.parent_untouched()
        self.assertEqual("baseline\n", (self.root / "docs/other.txt").read_text())
        sibling = next(row for row in workers if row["milestone_id"] == "M2")
        self.assertEqual("BUILT", sibling["status"])
        self.assertEqual("independent note\n", (Path(sibling["workspace"]) / "docs/other.txt").read_text())

        # Public stage artifacts show one accepted classification, not a malformed
        # report repaired twice, and no further Builder was admitted for this member.
        run = Path(greeting["run_dir"])
        result = json.loads((run / "result.json").read_text())
        self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", result["status"])
        self.assertIn("Investigator:", result["reason"])
        self.assertNotIn("output was rejected", result["reason"])
        stem = artifacts.slug("investigate_stuck")
        reports = [
            path
            for path in (run / "iterations").glob(f"*/{stem}-*.json")
            if re.fullmatch(re.escape(stem) + r"-\d{2}\.json", path.name)
        ]
        self.assertEqual(1, len(reports))
        report = json.loads(reports[0].read_text())
        packet = json.loads(reports[0].with_suffix(".prompt.md").read_text().split("CURRENT HANDOFF DATA\n", 1)[1])
        failure = packet["builder_failure"]
        self.assertEqual(failure["failure_id"], report["failure_id"])
        self.assertEqual(failure["evidence_refs"], report["evidence_refs"])
        self.assertEqual(
            ("unknown", "pause", "", ""),
            (report["failure_class"], report["recommendation"], report["guidance"], report["probe"]),
        )
        self.assertTrue(report["untestable"])
        events = [json.loads(line) for line in (run / "activity.jsonl").read_text().splitlines()]
        finished = [event["stage"] for event in events if event.get("event") == "stage_finished"]
        self.assertEqual(1, finished.count("builder"))
        self.assertEqual(1, finished.count("investigate_stuck"))
        self.assertNotIn("investigate_stuck_report_repair", finished)

    def test_compile_failure_is_not_completion(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("compile_fail")
        self.build()
        compiled = subprocess.run(
            ["python3", "-m", "py_compile", "src/greeting.py"], cwd=self.root, capture_output=True
        )
        self.assertNotEqual(0, compiled.returncode)
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])
        self.claim_complete()

    def test_test_failure_is_not_completion(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("correct")
        self.build()
        checked = subprocess.run(
            ["python3", "-c", TEST_SOURCE + "\ntest_greeting()\n"], cwd=self.root, capture_output=True, text=True
        )
        self.assertNotEqual(0, checked.returncode)
        evidence = self.run / "sol.jsonl"
        evidence.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "check",
                        "type": "command_execution",
                        "command": "python3 -m unittest",
                        "exit_code": 1,
                        "aggregated_output": checked.stderr,
                    },
                }
            )
        )
        value = {
            **envelope(self.state),
            "verdict": "FAIL",
            "findings": [],
            "unverified_criteria": ["C1", "C2"],
            "checks_run": ["python3 -m unittest"],
            "checks": [{"command": "python3 -m unittest", "exit_code": 1, "evidence_ref": "event:check"}],
            "criterion_results": [
                {"id": cid, "status": "FAIL", "evidence_refs": ["event:check"]} for cid in ("C1", "C2")
            ],
            "end_to_end_result": {
                "status": "FAIL",
                "summary": "Greeting tests still expect Hello",
                "evidence_refs": ["event:check"],
            },
            "milestone_results": [
                {"milestone_id": mid, "status": "FAIL", "summary": "Checks failed", "evidence_refs": ["event:check"]}
                for mid in ("M1", "M2")
            ],
        }
        runner.apply_result(
            self.state,
            "tester",
            value,
            {
                "role": "tester",
                "events": str(evidence),
                "output": str(evidence),
                "source_revision": s.snapshot(self.root)["revision"],
            },
            self.root,
            self.run,
        )
        self.claim_complete()

    def test_crash_after_writing_files_keeps_the_attempt_as_a_patch(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("crash")
        _, patch_text = self.left_to_serial("PAUSED_")
        self.assertIn("+" + WELCOME, patch_text, "the crashed attempt's edit is kept as its patch")

    def test_malformed_report_is_repaired_without_replaying_the_edit(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("malformed")
        self.build()
        workers = self.state["orchestration_history"][-1]["workers"]
        greeting = next(row for row in workers if row["milestone_id"] == "M1")
        child = s.read(Path(greeting["run_dir"]) / "state.json")
        self.assertEqual(
            ["builder", "builder_report_repair"],
            [row["stage"] for row in child["stages"] if row["stage"].startswith("builder")],
        )
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])

    def test_hung_builder_is_stopped_and_not_completed(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("hang")
        self.left_to_serial("PAUSED_")

    def assert_user_request_deferred(self, kind):
        self.build()
        self.parent_untouched()
        self.assertEqual("independent note\n", (self.root / "docs/other.txt").read_text())
        self.assertEqual(["docs/other.txt"], self.state["changed_files"])
        self.assertEqual(["M2"], self.state["current_task"]["milestone_ids"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotIn("orchestration_batch", self.state)
        batch = self.state["orchestration_history"][-1]
        self.assertEqual("INTEGRATED", batch["status"])
        self.assertEqual(["M1"], batch["deferred"])
        for row in batch["workers"]:
            with self.subTest(milestone=row["milestone_id"]):
                expected = "SERIAL_USER_REQUEST" if row["milestone_id"] == "M1" else "BUILT"
                self.assertEqual(expected, row["status"])
                self.assertTrue(row["worktree_removed"])
                self.assertFalse((Path(row["workspace"]) / ".git").exists())
                child = s.read(Path(row["run_dir"]) / "state.json")
                result = s.read(Path(row["run_dir"]) / "result.json")
                self.assertEqual(expected, result["status"])
                self.assertEqual(
                    kind if row["milestone_id"] == "M1" else "none",
                    child["implementation"]["user_request"]["kind"],
                )
                self.assertEqual(row["task"], child["current_task"])
                self.assertEqual(batch["contract_hash"], child["goal_contract"]["hash"])

    def test_permission_request_defers_untouched_assignment_to_serial_builder(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("permission")
        self.assert_user_request_deferred("permission")

    def test_architecture_change_is_not_improvised(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("architecture")
        self.assert_user_request_deferred("infeasible")
        self.assertFalse((self.root / "src/architecture.py").exists())
        self.assertFalse(any((tree / "src/architecture.py").exists() for tree in self.worker_trees()))

    def test_independent_tasks_use_isolated_worktrees(self):
        self.seed()
        self.greeting_contract(self.partner())
        self.install_builder("correct")
        self.build()
        batch = self.state["orchestration_history"][-1]
        workspaces = [row["workspace"] for row in batch["workers"]]
        self.assertEqual(2, len(set(workspaces)))
        children = [s.read(Path(row["run_dir"]) / "state.json") for row in batch["workers"]]
        self.assertNotEqual(children[0]["sessions"]["builder"], children[1]["sessions"]["builder"])
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        self.assertEqual("independent note\n", (self.root / "docs/other.txt").read_text())

    def test_overlapping_tasks_are_not_parallelized_or_merged(self):
        self.seed()
        criteria = [
            {"id": f"C{i}", "criterion": f"Output {i}", "verification_method": "Read greeting", "human_review": False}
            for i in (1, 2)
        ]
        milestones = [
            {
                "id": "M1",
                "objective": "Edit greeting",
                "depends_on": [],
                "acceptance_criteria": ["C1"],
                "affected_paths": ["src/greeting.py"],
            },
            {
                "id": "M2",
                "objective": "Edit greeting again",
                "depends_on": [],
                "acceptance_criteria": ["C2"],
                "affected_paths": ["src/greeting.py"],
            },
        ]
        self.approve(milestones, criteria)
        self.assertEqual([], d.select(self.state))
        self.install_builder("overlap_write")
        self.build()
        self.assertEqual("builder", self.state["next_stage"])
        self.assertIsNone(self.state.get("orchestration_batch"))
        self.assertEqual(HELLO, (self.root / "src/greeting.py").read_text())
        # Even a forced batch cannot merge overlapping writes blindly.
        batch = d.prepare(self.state, self.root, self.run, milestones)
        d.run_workers(self.state, self.run, batch)
        with self.assertRaisesRegex(s.Paused, "overlap or exceed"):
            d.collect(self.state, self.root, self.run, batch)
        self.assertEqual(HELLO, (self.root / "src/greeting.py").read_text())

    def test_partial_success_prose_is_stored_and_not_completion(self):
        self.seed()
        criteria = [
            {
                "id": "C1",
                "criterion": "Parts A through D exist",
                "verification_method": "Read the four part files",
                "human_review": False,
            },
            {
                "id": "C2",
                "criterion": "Independent note is updated",
                "verification_method": "Read docs/other.txt",
                "human_review": False,
            },
        ]
        milestones = [
            {
                "id": "M1",
                "objective": "Write parts A B C and D",
                "depends_on": [],
                "acceptance_criteria": ["C1"],
                "affected_paths": ["src/part_a.py", "src/part_b.py", "src/part_c.py", "src/part_d.py"],
            },
            self.partner(),
        ]
        self.approve(milestones, criteria)
        self.install_builder("partial")
        self.build()
        self.assertEqual("A = True\n", (self.root / "src/part_a.py").read_text())
        self.assertEqual("B = True\n", (self.root / "src/part_b.py").read_text())
        self.assertFalse((self.root / "src/part_c.py").exists())
        self.assertFalse((self.root / "src/part_d.py").exists())
        reports = [
            json.loads(Path(path).read_text())["report"] for path in self.state["implementation"]["builder_reports"]
        ]
        prose = " ".join(Path(path).read_text() for path in reports)
        self.assertIn("Implementation substantially complete.", prose)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])
        self.claim_complete()

    def test_serial_assignment_accepts_advisory_test_edits_and_rejects_config_escapes(self):
        self.seed()
        self.greeting_contract()
        self.state["settings"]["orchestration"]["enabled"] = False
        self.state["next_stage"] = "builder"
        self.install_builder("escape_tests")
        schema = self.run / "schema.json"
        s.atomic_json(
            schema,
            s.model_output_schema(g.role_schema(s.read(runner.SCHEMA_DIR / "v2/terra-report.schema.json"), "builder")),
        )
        prompt, metrics = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        self.state["pending_context_metrics"] = metrics
        value, record = runner.run_role(
            role="builder",
            prompt=prompt,
            sandbox="workspace-write",
            workspace=self.root,
            run_dir=self.run,
            state=self.state,
            schema=schema,
            model="builder",
            allow_write=True,
            dry_run=False,
        )
        self.assertEqual(["src/greeting.py", "tests/test_greeting.py"], sorted(record["changed_files"]))
        # Track A3: test-file edits outside affected_paths are advisory and never hard-reverted mid-build.
        runner.apply_result(self.state, "builder", value, record, self.root, self.run)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertIn("Welcome", (self.root / "tests/test_greeting.py").read_text())
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())

        # Non-test escapes (e.g. config/app.txt) are still caught and restored.
        self.state["next_stage"] = "builder"
        self.state.pop("implementation", None)
        self.install_builder("escape_config")
        value2, record2 = runner.run_role(
            role="builder",
            prompt=prompt,
            sandbox="workspace-write",
            workspace=self.root,
            run_dir=self.run,
            state=self.state,
            schema=schema,
            model="builder",
            allow_write=True,
            dry_run=False,
        )
        with self.assertRaises(s.Paused) as caught:
            runner.apply_result(self.state, "builder", value2, record2, self.root, self.run)
        self.assertEqual("PAUSED_ASSIGNMENT_SCOPE", caught.exception.status)
        self.assertIn("config/app.txt", str(caught.exception))
        self.assertEqual(CONFIG, (self.root / "config/app.txt").read_text())
        self.assertIn("restored pre-existing files", str(caught.exception))

    def test_serial_assignment_accepts_edits_inside_its_paths(self):
        self.seed()
        self.greeting_contract()
        self.state["settings"]["orchestration"]["enabled"] = False
        self.state["next_stage"] = "builder"
        self.install_builder("correct")
        schema = self.run / "schema.json"
        s.atomic_json(
            schema,
            s.model_output_schema(g.role_schema(s.read(runner.SCHEMA_DIR / "v2/terra-report.schema.json"), "builder")),
        )
        prompt, metrics = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        self.state["pending_context_metrics"] = metrics
        value, record = runner.run_role(
            role="builder",
            prompt=prompt,
            sandbox="workspace-write",
            workspace=self.root,
            run_dir=self.run,
            state=self.state,
            schema=schema,
            model="builder",
            allow_write=True,
            dry_run=False,
        )
        runner.apply_result(self.state, "builder", value, record, self.root, self.run)
        self.assertEqual(["src/greeting.py"], self.state["changed_files"])
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])

    # A rejected attempt restores provably clean files. A retry still checks the
    # whole assignment, so unprovably clean changes cannot ride into validation.
    def serial_attempt(self, scenario):
        """One Builder attempt through Autopilot's own stage path, as a run makes it."""
        if not hasattr(self, "environment"):
            self.install_builder(scenario)
        os.environ["AUTOCODE_SCENARIO"] = scenario
        self.state.update(status="RUNNING", phase="EXECUTING", next_stage="builder")
        self.state.pop("stop_reason", None)
        try:
            runner.autopilot.dispatch_unit(runner, self.state, "builder", self.root, self.run)
        except s.Paused as caught:
            return str(caught)
        return None

    def reapprove_draft(self):
        """After Plan Reviewer approves the runner-installed revised draft, approve by exact token and assign M1."""
        self.assertEqual("review_plan", self.state["next_stage"])
        lifecycle.human.queue(
            self.state,
            "goal_approval",
            {"stage": "review_plan"},
            status="AWAITING_GOAL_APPROVAL",
            phase="AWAITING_GOAL_APPROVAL",
            next_stage="plan_task",
        )
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        preview = run_view.view(self.state, workspace=self.root)["displayed_plan"]["review_markdown"]
        lifecycle.approve(self.state, self.state["displayed_goal"])
        first = self.state["goal_contract"]["body"]["milestones"][0]
        criteria = self.state["goal_contract"]["body"]["acceptance_criteria"]
        decision = {
            "status": "CONTINUE",
            "next_objective": first["objective"],
            "affected_paths": first["affected_paths"],
            "next_task": {
                "kind": "implement",
                "milestone_id": first["id"],
                "requirements": [criteria[0]["criterion"]],
                "acceptance_criteria": first["acceptance_criteria"],
                "validation_plan": [criteria[0]["verification_method"]],
            },
        }
        lifecycle.assign_task(self.state, decision, s.snapshot(self.root))
        self.state["affected_paths"] = decision["affected_paths"]
        return preview

    def serial_greeting(self, first):
        self.seed()
        self.greeting_contract()
        self.state["settings"]["orchestration"]["enabled"] = False
        approved_contract = copy.deepcopy(self.state["goal_contract"])
        current_task = copy.deepcopy(self.state["current_task"])
        # First qualifying refusal restores the file and installs a revised plan; turning down that revision
        # (keeping the original contract and recorded send-back) makes a repeat escape pause as before.
        self.assertIsNone(self.serial_attempt(first))
        self.assertEqual("assignment_scope_correction", self.state["goal_contract"]["origin"])
        self.state["goal_contract"] = approved_contract
        self.state["current_task"] = current_task
        self.state["affected_paths"] = list(current_task["affected_paths"])
        self.assertRegex(self.serial_attempt(first), "outside the assigned paths")

    def test_serial_retry_without_edits_proceeds_after_clean_escape_is_restored(self):
        self.serial_greeting("escape_config")
        self.assertEqual(CONFIG, (self.root / "config/app.txt").read_text())
        self.assertIsNone(self.serial_attempt("no_change"))
        self.assertEqual(["src/greeting.py"], self.state["changed_files"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual(CONFIG, (self.root / "config/app.txt").read_text())
        self.assertNotEqual("TASK_COMPLETE", self.state["status"])

    def test_serial_retry_with_in_scope_edits_proceeds_after_clean_escape_is_restored(self):
        self.serial_greeting("escape_config")
        (self.root / "src/greeting.py").write_text(HELLO)
        self.assertIsNone(self.serial_attempt("correct"))
        self.assertEqual(["src/greeting.py"], self.state["changed_files"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual(CONFIG, (self.root / "config/app.txt").read_text())

    def test_serial_retry_proceeds_after_deleted_committed_file_is_restored(self):
        self.serial_greeting("delete_unrelated")
        self.assertEqual(NOTE, (self.root / "notes/unrelated.txt").read_text())
        self.assertIsNone(self.serial_attempt("correct"))
        self.assertEqual(["src/greeting.py"], self.state["changed_files"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual(NOTE, (self.root / "notes/unrelated.txt").read_text())

    def test_serial_retry_stays_blocked_when_escape_was_not_provably_clean_at_start(self):
        self.seed()
        (self.root / "config/app.txt").write_text(CONFIG + "# user work before assignment\n")
        self.greeting_contract()
        self.state["settings"]["orchestration"]["enabled"] = False
        self.assertRegex(self.serial_attempt("escape_config"), "edits retained for inspection.*config/app.txt")
        retained = (self.root / "config/app.txt").read_text()
        self.assertNotEqual(CONFIG, retained)
        self.assertRegex(self.serial_attempt("correct"), "outside the assigned paths.*config/app.txt")
        self.assertEqual(retained, (self.root / "config/app.txt").read_text())
        self.assertNotIn("implementation", self.state)
        self.assertNotEqual("tester", self.state["next_stage"])

    def test_serial_retry_proceeds_once_the_escape_is_restored(self):
        self.serial_greeting("escape_config")
        (self.root / "config/app.txt").write_text(CONFIG)
        (self.root / "src/greeting.py").write_text(HELLO)
        self.assertIsNone(self.serial_attempt("correct"))
        self.assertEqual(["src/greeting.py"], self.state["changed_files"])
        self.assertEqual("tester", self.state["next_stage"])

    def test_empty_starting_tree_retains_new_file_for_validation(self):
        # This scenario requires a genuinely empty starting tree, unlike the
        # shared contract fixture used by tests that replay validation.
        for name in ("greet.py", "test_greeting.py"):
            (self.root / name).unlink()
        subprocess.run(["git", "-C", str(self.root), "add", "-u"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "-qm",
                "empty fixture",
            ],
            check=True,
        )
        criteria = [
            {
                "id": "C1",
                "criterion": "Create the new source file",
                "verification_method": "Read src/new.py",
                "human_review": False,
            }
        ]
        milestones = [
            {
                "id": "M1",
                "objective": "Create src/new.py",
                "depends_on": [],
                "acceptance_criteria": ["C1"],
                # A plan that changes code in a project with no tests plans its test too (autocode_plan_test_suite).
                "affected_paths": ["src/new.py", "src/test_new.py"],
            }
        ]
        self.approve(milestones, criteria)
        self.state["settings"]["orchestration"]["enabled"] = False
        self.assertEqual({}, s.snapshot(self.root)["files"])
        approved_contract = copy.deepcopy(self.state["goal_contract"])
        current_task = copy.deepcopy(self.state["current_task"])
        # First qualifying escape removes unrelated.txt and installs a revised draft; if the original scope is
        # kept and the same escape repeats, the runner removes unrelated.txt again and pauses, leaving src/new.py.
        self.assertIsNone(self.serial_attempt("new_file_escape"))
        self.assertFalse((self.root / "unrelated.txt").exists())
        self.assertEqual(
            ["src/new.py", "src/test_new.py", "unrelated.txt"],
            self.state["goal_contract"]["body"]["milestones"][0]["affected_paths"],
        )
        self.state["goal_contract"] = approved_contract
        self.state["current_task"] = current_task
        self.state["affected_paths"] = list(current_task["affected_paths"])
        self.assertRegex(
            self.serial_attempt("new_file_escape"),
            "outside the assigned paths; the runner removed the files they created.*unrelated.txt",
        )
        self.assertFalse((self.root / "unrelated.txt").exists())
        self.assertIsNone(self.serial_attempt("no_change"))
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual(["src/new.py"], self.state["changed_files"])
        self.assertEqual(["src/new.py"], self.state["implementation"]["changed_files"])
        self.assertFalse(self.state["retained_candidate_handoffs"][-1]["previously_validated"])
        self.assertTrue((self.root / "src/new.py").is_file())

    def test_serial_retry_pauses_when_the_starting_snapshot_is_missing(self):
        self.serial_greeting("escape_config")
        first = next(row for row in self.state["stages"] if row.get("stage") == "builder")
        Path(first["before_ref"]).unlink()
        (self.root / "config/app.txt").write_text(CONFIG)
        (self.root / "src/greeting.py").write_text(HELLO)
        self.assertRegex(self.serial_attempt("correct"), "starting snapshot is missing")
        self.assertNotEqual("tester", self.state["next_stage"])

    def test_serial_retry_in_second_milestone_restores_first_milestone_checkpoint_escape(self):
        import autocode_code_checkpoints as code_checkpoints

        self.seed()
        m2 = self.partner()
        self.greeting_contract(m2)
        self.state["settings"]["orchestration"]["enabled"] = False
        # Milestone 1 runs and leaves uncommitted WELCOME edits saved via a code checkpoint commit.
        self.assertIsNone(self.serial_attempt("correct"))
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        m1_record = next(row for row in reversed(self.state["stages"]) if row.get("stage") == "builder")
        m1_source = s.snapshot(self.root)
        m1_commit = code_checkpoints.capture_tree(self.root, m1_source, self.run)
        self.state["code_checkpoints"] = [
            {"id": "code-m1", "commit": m1_commit, "source_revision": m1_record["source_revision"]}
        ]
        # Dispatch milestone 2 owning only docs/other.txt while M1's edits remain uncommitted.
        decision = {
            "status": "CONTINUE",
            "next_objective": m2["objective"],
            "affected_paths": m2["affected_paths"],
            "next_task": {
                "kind": "implement",
                "milestone_id": m2["id"],
                "requirements": ["Independent note is updated"],
                "acceptance_criteria": m2["acceptance_criteria"],
                "validation_plan": ["Read docs/other.txt"],
            },
        }
        self.state["settings"]["milestone_checkpoints"]["enabled"] = False
        lifecycle.assign_task(self.state, decision, m1_source)
        self.state["affected_paths"] = decision["affected_paths"]
        # First M2 attempt escapes into M1's src/greeting.py; runner restores it from M1's checkpoint commit.
        paused = self.serial_attempt("overlap_write")
        self.assertRegex(paused, "restored pre-existing files.*src/greeting.py")
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        # Second M2 attempt edits only docs/other.txt and succeeds without being poisoned by M1's delta.
        self.assertIsNone(self.serial_attempt("correct"))
        self.assertEqual(["docs/other.txt"], self.state["changed_files"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())

    def test_qualifying_scope_refusal_restores_file_and_installs_revised_plan_for_approval(self):
        self.seed()
        self.greeting_contract()
        self.state["settings"]["orchestration"]["enabled"] = False
        old_token = g.token(self.state["goal_contract"])
        self.assertIsNone(self.serial_attempt("escape_config"))
        # Out-of-scope non-test file was restored before the revised plan was built; in-scope edit stays.
        self.assertEqual(CONFIG, (self.root / "config/app.txt").read_text())
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        contract = self.state["goal_contract"]
        self.assertEqual("assignment_scope_correction", contract["origin"])
        self.assertEqual("draft", contract["approval_status"])
        self.assertEqual("PLANNING", self.state["phase"])
        self.assertEqual(
            ["src/greeting.py", "config/app.txt"],
            contract["body"]["milestones"][0]["affected_paths"],
        )
        entries = self.state["assignment_scope_corrections"]
        self.assertEqual(1, len(entries))
        self.assertEqual(["config/app.txt"], entries[0]["paths"])
        self.assertEqual("Changed greeting and config", entries[0]["reason"])
        self.assertIn("outside the assigned paths", entries[0]["refusal"])
        # Old token cannot approve the revised plan; only exact-token approval authorizes the edit.
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        with self.assertRaises(ValueError):
            lifecycle.approve(self.state, old_token)
        preview = self.reapprove_draft()
        self.assertIn("config/app.txt", preview)
        self.assertIn("Changed greeting and config", preview)
        self.assertIsNone(self.serial_attempt("escape_config"))
        self.assertEqual(["config/app.txt"], self.state["changed_files"])
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        self.assertNotEqual(CONFIG, (self.root / "config/app.txt").read_text())
        self.assertEqual("tester", self.state["next_stage"])

    def test_non_test_source_file_routes_through_the_same_scope_correction(self):
        self.seed()
        (self.root / "lib").mkdir(parents=True, exist_ok=True)
        (self.root / "lib/format.py").write_text("def render(value):\n    return value\n")
        subprocess.run(["git", "-C", str(self.root), "add", "--", "lib/format.py"], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=F", "-c", "user.email=f@e", "commit", "-qm", "lib"],
            check=True,
        )
        self.greeting_contract()
        self.state["settings"]["orchestration"]["enabled"] = False
        self.assertIsNone(self.serial_attempt("escape_source"))
        self.assertEqual("def render(value):\n    return value\n", (self.root / "lib/format.py").read_text())
        self.assertEqual(
            ["src/greeting.py", "lib/format.py"],
            self.state["goal_contract"]["body"]["milestones"][0]["affected_paths"],
        )
        self.assertEqual(["lib/format.py"], self.state["assignment_scope_corrections"][0]["paths"])
        preview = self.reapprove_draft()
        self.assertIn("lib/format.py", preview)
        self.assertIn("Changed greeting and shared formatter", preview)
        self.assertIsNone(self.serial_attempt("escape_source"))
        self.assertEqual(["lib/format.py"], self.state["changed_files"])
        self.assertEqual(WELCOME, (self.root / "src/greeting.py").read_text())
        self.assertNotEqual("def render(value):\n    return value\n", (self.root / "lib/format.py").read_text())
        self.assertEqual("tester", self.state["next_stage"])

    def test_unclaimed_out_of_scope_edit_keeps_the_pause_without_installing_draft(self):
        self.seed()
        self.greeting_contract()
        self.state["settings"]["orchestration"]["enabled"] = False
        self.state["next_stage"] = "builder"
        self.install_builder("escape_config")
        schema = self.run / "schema.json"
        s.atomic_json(
            schema,
            s.model_output_schema(g.role_schema(s.read(runner.SCHEMA_DIR / "v2/terra-report.schema.json"), "builder")),
        )
        prompt, metrics = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        self.state["pending_context_metrics"] = metrics
        value, record = runner.run_role(
            role="builder",
            prompt=prompt,
            sandbox="workspace-write",
            workspace=self.root,
            run_dir=self.run,
            state=self.state,
            schema=schema,
            model="builder",
            allow_write=True,
            dry_run=False,
        )
        # Builder touched config/app.txt on disk, but did not claim it in report changed_files.
        value["changed_files"] = ["src/greeting.py"]
        Path(record["output"]).write_text(json.dumps(value))
        with self.assertRaises(s.Paused) as caught:
            runner.apply_result(self.state, "builder", value, record, self.root, self.run)
        with self.assertRaises(s.Paused):
            runner.reject_completed_stage(self.state, self.run, record, caught.exception)
        self.assertEqual("approved", self.state["goal_contract"]["approval_status"])
        self.assertEqual([], self.state.get("assignment_scope_corrections") or [])
