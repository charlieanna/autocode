"""The run's human-readable log, RUN/run.log: plain sentences, no machinery. No model calls."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import autocode_activity_log as activity_log
import autocode_build_worktree as build_worktree
import autocode_run_log as run_log
import autocode_status

SECRET = "SECRET-CONTENT-7f3a"


class LineTests(unittest.TestCase):
    def test_stage_started_names_the_job_tool_and_model(self):
        entry = {"event": "stage_started", "stage": "draft_plan", "backend": "Claude Code", "model": "opus"}
        self.assertEqual(run_log.line(entry, {}), "Planner started (Claude Code, opus): writing the plan.")

    def test_stage_started_names_the_task(self):
        entry = {"event": "stage_started", "stage": "builder", "task_id": "M2", "backend": None, "model": None}
        self.assertEqual(run_log.line(entry, {}), "Builder started on task M2: making the change.")

    def test_stage_finished_reports_duration_files_and_cost(self):
        entry = {
            "event": "stage_finished",
            "stage": "builder",
            "outcome": "completed",
            "duration_seconds": 125.4,
            "changed_files": 3,
            "cost_usd": 0.4213,
        }
        self.assertEqual(run_log.line(entry, {}), "Builder finished in 2m 05s, changed 3 files, cost $0.42.")

    def test_stage_finished_says_when_its_work_was_not_used(self):
        rejected = {"event": "stage_finished", "stage": "tester", "outcome": "rejected", "duration_seconds": 9}
        timed_out = {"event": "stage_finished", "stage": "tester", "outcome": "completed", "timed_out": True}
        self.assertEqual(run_log.line(rejected, {}), "Tester finished in 9s, but its report was not accepted.")
        self.assertEqual(run_log.line(timed_out, {}), "Tester ran out of time.")

    def test_status_changes_read_as_sentences_without_commands(self):
        paused = {
            "event": "transition",
            "status": "PAUSED_INVALID_OUTPUT",
            "phase": "PAUSED_OR_BLOCKED",
            "changed": ["phase", "status"],
            "stop_reason": "The Builder's report was unreadable. Resume with --resume-paused.",
        }
        approval = {"event": "transition", "status": "AWAITING_GOAL_APPROVAL", "changed": ["status"]}
        done = {"event": "transition", "status": "COMPLETE", "changed": ["status"]}
        self.assertEqual(run_log.line(paused, {}), "Paused: The Builder's report was unreadable.")
        self.assertEqual(run_log.line(approval, {}), "Waiting for you: the plan is ready for your approval.")
        self.assertEqual(run_log.line(done, {}), "Finished: the task is complete.")

    def test_running_phase_and_task_changes(self):
        planning = {"event": "transition", "status": "RUNNING", "phase": "PLANNING", "changed": ["phase"]}
        task = {"event": "transition", "status": "RUNNING", "task_id": "M3", "changed": ["task_id"]}
        self.assertEqual(run_log.line(planning, {}), "Planning the work.")
        self.assertEqual(run_log.line(task, {}), "Working on task M3.")

    def test_plan_findings_and_builders(self):
        self.assertEqual(run_log.line({"event": "plan_revision", "revision": 2}, {}), "Plan revision 2 written.")
        self.assertEqual(run_log.line({"event": "plan_approval", "status": "approved"}, {}), "Plan approved.")
        counts = {"open/high": 2, "open/low": 1, "resolved/high": 4}
        self.assertEqual(run_log.line({"event": "findings", "counts": counts}, {}), "Open problems: 3.")
        workers = [["M1", "running"], ["M2", "done"]]
        self.assertEqual(
            run_log.line({"event": "builders", "workers": workers}, {}), "Parallel builders: M1 running, M2 done."
        )

    def test_each_stage_says_what_it_is_doing(self):
        for stage, doing in (
            ("requirements_gather", "working out what you are asking for"),
            ("review_plan", "checking the plan"),
            ("tester", "testing the change independently"),
            ("review_completion", "deciding whether the task is done"),
            ("investigate_stuck", "finding out why the work is stuck"),
        ):
            self.assertTrue(run_log.line({"event": "stage_started", "stage": stage}, {}).endswith(f": {doing}."), stage)

    def test_machinery_events_are_left_out(self):
        for entry in (
            {"event": "invocation", "flags": ["--run-dir"]},
            {"event": "stages_rewound", "from": 3, "to": 1},
            {"event": "transition", "status": "RUNNING", "next_stage": "tester", "changed": ["next_stage"]},
        ):
            self.assertIsNone(run_log.line(entry, {}), entry)


class DetailTests(unittest.TestCase):
    def test_a_report_says_what_the_stage_concluded_and_found(self):
        tester = {
            "verdict": "FAIL",
            "findings": [{"id": "F1", "finding": "Refunds still round each line.", "severity": "high"}],
            "unverified_criteria": ["Tax totals match the invoice."],
            "checks_run": [{"command": "pytest -q"}],
        }
        self.assertEqual(
            run_log.details(tester),
            ["Verdict: FAIL", "Found: Refunds still round each line.", "Not verified: Tax totals match the invoice."],
        )

    def test_reports_of_other_stages(self):
        requirements = {
            "summary": "A bug fix:\n totals drift by a cent.",
            "open_questions": [{"id": "Q1", "question": "Round half up or half even?"}],
        }
        review = {"summary": "One gap.", "concerns": [{"id": "C1", "concern": "No test for refunds."}]}
        builder = {"summary": "Summed in cents.", "remaining_risks": ["Old invoices keep their totals."]}
        completion = {"status": "CONTINUE", "next_objective": "Cover refunds.", "blocker": ""}
        stuck = {"diagnosis": "The tests cannot import the package.", "cause": "environment"}
        self.assertEqual(
            run_log.details(requirements),
            ["A bug fix: totals drift by a cent.", "Question: Round half up or half even?"],
        )
        self.assertEqual(run_log.details(review), ["One gap.", "Concern: No test for refunds."])
        self.assertEqual(run_log.details(builder), ["Summed in cents.", "Risk: Old invoices keep their totals."])
        self.assertEqual(run_log.details(completion), ["Decision: continue", "Next: Cover refunds."])
        self.assertEqual(run_log.details(stuck), ["Diagnosis: The tests cannot import the package."])

    def test_long_lists_and_text_are_bounded(self):
        report = {"summary": "x" * 900, "findings": [{"finding": f"problem {n}"} for n in range(8)]}
        lines = run_log.details(report)
        self.assertLessEqual(len(lines[0]), run_log.TEXT_LIMIT)
        self.assertEqual(lines[1:], [f"Found: problem {n}" for n in range(5)] + ["…and 3 more."])

    def test_a_multi_line_reason_stays_on_one_log_line(self):
        with tempfile.TemporaryDirectory() as directory:
            entry = {
                "event": "transition",
                "status": "PAUSED_INTERVENTION",
                "changed": ["status"],
                "stop_reason": "Lines still need evidence.\nInvestigator: it cannot diagnose.",
            }
            run_log.append(Path(directory), "2026-12-07T18:00:00+00:00", [entry], {})
            text = (Path(directory) / run_log.LOG_NAME).read_text()
        self.assertEqual(len(text.splitlines()), 1, text)
        self.assertIn("Lines still need evidence. Investigator: it cannot diagnose.", text)


class PersistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.json"
        activity_log._announced.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_each_save_appends_readable_lines_beside_the_activity_log(self):
        def run(**extra):
            return {
                "task": SECRET,
                "status": "RUNNING",
                "phase": "EXECUTING",
                "iteration": 1,
                "next_stage": "builder",
                "stages": [],
                "findings_ledger": [],
                **extra,
            }

        builder = {
            "stage": "builder",
            "role": "builder",
            "iteration": 1,
            "engine": "codex",
            "command": ["codex", "exec", "--model", "gpt-x", SECRET],
            "exit_code": 0,
            "duration_seconds": 61,
            "changed_files": [f"{SECRET}.py"],
            "output": f"/runs/{SECRET}.json",
        }
        argv = ["autocode", "--run-dir", "r", f"--feedback={SECRET}"]
        with patch.object(sys, "argv", argv), patch.dict(os.environ, {"AUTOCODE_CALLER": "direct"}):
            autocode_status.persist(self.path, run())
            autocode_status.persist(
                self.path, run(active_stage={"stage": "builder", "started_at": "t1", "command": ["--model", "gpt-x"]})
            )
            autocode_status.persist(self.path, run(stages=[builder]))
            autocode_status.persist(
                self.path,
                run(
                    stages=[builder],
                    status="PAUSED_INVALID_OUTPUT",
                    stop_reason="The Tester's report was unreadable. Resume with --resume-paused.",
                ),
            )
        text = (self.path.parent / run_log.LOG_NAME).read_text()
        messages = [line.split("  ", 1)[1] for line in text.splitlines()]
        self.assertEqual(
            messages,
            [
                "Building.",
                "Builder started (gpt-x): making the change.",
                "Builder finished in 1m 01s, changed 1 file.",
                "Paused: The Tester's report was unreadable.",
            ],
        )
        for leaked in (SECRET, "--", "/runs/", "codex exec"):
            self.assertNotIn(leaked, text)

    def test_a_finished_stage_adds_its_report_under_its_line(self):
        report = Path(self.tmp.name) / "tester-01.json"
        report.write_text('{"verdict": "FAIL", "findings": [{"finding": "Refunds still round each line."}]}')
        tester = {"stage": "tester", "role": "tester", "iteration": 1, "exit_code": 0, "output": str(report)}
        state = {"status": "RUNNING", "phase": "EXECUTING", "iteration": 1, "stages": [], "findings_ledger": []}
        autocode_status.persist(self.path, state)
        autocode_status.persist(self.path, {**state, "stages": [tester]})
        lines = (self.path.parent / run_log.LOG_NAME).read_text().splitlines()
        self.assertTrue(lines[-3].endswith("  Tester finished."), lines)
        self.assertEqual(
            [line.strip() for line in lines[-2:]], ["Verdict: FAIL", "Found: Refunds still round each line."]
        )
        self.assertTrue(lines[-1].startswith(" " * 21), lines)
        self.assertNotIn(str(report), (self.path.parent / activity_log.LOG_NAME).read_text())

    def test_a_run_moved_to_its_own_worktree_keeps_its_log(self):
        source, destination = Path(self.tmp.name) / "a", Path(self.tmp.name) / "b"
        source.mkdir(), destination.mkdir()
        (source / run_log.LOG_NAME).write_text("2026-12-07 18:00:00  Planning the work.\n")
        build_worktree._carry_activity(source, destination)
        self.assertEqual((destination / run_log.LOG_NAME).read_text(), "2026-12-07 18:00:00  Planning the work.\n")


if __name__ == "__main__":
    unittest.main()
