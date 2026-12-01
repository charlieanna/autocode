"""`autocode usage stats`: what AutoCode's own checks caught, counted from what runs record."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import autocode_catches as catches
import autocode_usage as usage
import autocode_usage_outcomes as usage_outcomes
import autocode_usage_report as usage_report

HAIKU = {"provider": "claude", "model": "claude-haiku-4-5-20251001"}
SONNET = {"provider": "claude", "model": "claude-sonnet-5-5"}
GPT = {"provider": "codex", "model": "gpt-5.5"}


def finding(source, status, *tasks):
    return {
        "id": f"F-{source}-{status}-{len(tasks)}",
        "source": source,
        "status": status,
        "finding": "TEXT THAT MUST NOT REACH THE LEDGER",
        "assigned_history": [{"at": "2026-11-30T10:00:00+00:00", "task_id": task} for task in tasks],
    }


def proof(verdict, revision):
    return {"verdict": verdict, "source_revision": revision, "path": "/private/proof.json"}


def attempt(job, stage, started, task_id=None):
    return {
        "job": job,
        "stage": stage,
        "started_at": f"2026-11-30T10:{started:02d}:00+00:00",
        "task_id": task_id,
        "model": "m",
    }


def row(run, *, provenance="live", state="completed", found=None, attempts=(), rejections=()):
    item = {
        "run": run,
        "updated_at": "2026-11-30T11:00:00+00:00",
        "started_at": "2026-11-30T10:00:00+00:00",
        "evidence_provenance": provenance,
        "outcome": {"state": state},
        "accounting": {"attempts": list(attempts)},
        "rejections": list(rejections),
    }
    if found is not None:
        item["catches"] = found
    return item


class RecordTests(unittest.TestCase):
    def test_counts_findings_by_reviewer_and_ending_without_their_text(self):
        state = {
            "findings_ledger": [
                finding("tester", "resolved", "task-2"),
                finding("tester", "open"),
                finding("task_planner", "resolved", "task-2", "task-3"),
                finding("task_planner", "retracted"),
                finding("runner", "resolved", "task-4"),
                finding("someone-else", "resolved", "task-9"),
            ]
        }
        found = catches.record(state)
        self.assertEqual({"raised": 2, "fixed": 1, "retracted": 0, "open": 1}, found["findings"]["Tester"])
        self.assertEqual({"raised": 2, "fixed": 1, "retracted": 1, "open": 0}, found["findings"]["Completion Reviewer"])
        self.assertEqual({"raised": 1, "fixed": 1, "retracted": 0, "open": 0}, found["findings"]["Runner checks"])
        # task-2 fixed two findings in one Builder round; the unknown source's task is not counted.
        self.assertEqual(3, found["rework_tasks"])
        self.assertNotIn("TEXT THAT MUST NOT", json.dumps(found))

    def test_a_proof_run_again_on_the_same_source_refuses_that_change_once(self):
        state = {
            "regression_proofs": [
                proof("FAIL", "aaa"),
                proof("FAIL", "aaa"),
                proof("FAIL", "bbb"),
                proof("PASS", "ccc"),
            ]
        }
        self.assertEqual({"failed": 2, "passed": 1}, catches.record(state)["proofs"])
        self.assertNotIn("/private", json.dumps(catches.record(state)))

    def test_independent_review_compares_review_answers_with_the_builder_answers(self):
        cases = {
            "same model": ([("Builder", SONNET), ("Tester", SONNET)], {"model": False, "provider": False}),
            "other model": ([("Builder", HAIKU), ("Tester", SONNET)], {"model": True, "provider": False}),
            "other backend": ([("Builder", HAIKU), ("Completion Reviewer", GPT)], {"model": True, "provider": True}),
            "no builder": ([("Tester", SONNET)], {"model": None, "provider": None}),
            "only other jobs": ([("Builder", HAIKU), ("Requirements", SONNET)], {"model": None, "provider": None}),
        }
        for name, (routes, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(expected, catches.record({}, routes)["review"])

    def test_the_ledger_row_carries_catches_from_answers_the_runner_took(self):
        builder = {"stage": "builder", "provider": "claude", "model": "claude-haiku-4-5-20251001", "task_id": "t"}
        tester = {"stage": "tester", "provider": "claude", "model": "claude-sonnet-5-5"}
        refused = {**tester, "model": "refused-model", "rejected": True}
        state = {
            "stages": [builder, tester],
            "findings_ledger": [finding("tester", "resolved", "task-2")],
            "regression_proofs": [proof("FAIL", "aaa"), proof("PASS", "bbb")],
        }
        fields = usage_outcomes.ledger_fields(
            state,
            records=[builder, refused, tester],
            priced_rows=[],
            has_running_stage=False,
            has_pending_workers=False,
            model_of=usage._model,
        )
        self.assertEqual(1, fields["catches"]["findings"]["Tester"]["fixed"])
        self.assertEqual({"failed": 1, "passed": 1}, fields["catches"]["proofs"])
        self.assertEqual({"model": True, "provider": False}, fields["catches"]["review"])


class ScorecardTests(unittest.TestCase):
    def test_counts_live_runs_and_leaves_fake_ones_out(self):
        recorded = catches.record(
            {
                "findings_ledger": [finding("tester", "resolved", "task-2"), finding("runner", "open")],
                "regression_proofs": [proof("FAIL", "aaa"), proof("PASS", "bbb")],
            },
            [("Builder", HAIKU), ("Tester", SONNET)],
        )
        plan_returned = [attempt("Planner", "draft_plan", 1), attempt("Planner", "revise_plan", 2)]
        builder_redone = [attempt("Builder", "builder", 3, "t1"), attempt("Builder", "builder", 4, "t1")]
        card = catches.build(
            [
                row(
                    "live-recorded", found=recorded, attempts=plan_returned, rejections=[{"class": catches.CLAIM_CLASS}]
                ),
                # Saved before the field existed: the plan and Builder lines still count it, from its attempts.
                row("live-legacy", state="paused", attempts=[*plan_returned, *builder_redone]),
                row("fake", provenance="fake", found=recorded, attempts=plan_returned),
            ]
        )
        self.assertEqual((2, 1, 1), (card["runs"], card["completed"], card["recorded"]))
        self.assertEqual(1, card["fixed"])
        self.assertEqual(2, card["plans_sent_back"])
        # One rework task in the recorded run, one same-task Builder redo in the legacy one.
        self.assertEqual(2, card["builder_sent_back"])
        self.assertEqual(1, card["proofs_failed"])
        self.assertEqual(1, card["claims_refused"])
        self.assertEqual((1, 1, 0), (card["review_known"], card["other_model"], card["other_backend"]))
        self.assertEqual({"fake": 1}, card["left_out"])

        text = catches.format_text(card)
        self.assertIn("What AutoCode's checks caught in 2 live runs (1 completed)", text)
        self.assertRegex(text, r"Problems found and fixed before done\s+1\n")
        self.assertRegex(text, r"by the Tester\s+1\n")
        self.assertRegex(text, r"Plans sent back before any code\s+2\n")
        self.assertRegex(text, r"Unproven changes refused \(failed proofs\)\s+1\n")
        self.assertRegex(text, r"Findings still open \(run stopped, or not blocking\)\s+1\n")
        self.assertIn("model other than the Builder's in 1 of 1 runs, on another backend in 0", text)
        self.assertIn("1 run saved before findings and proofs were recorded", text)
        self.assertIn("Left out (not live): 1 fake.", text)

    def test_says_so_when_no_live_run_is_recorded(self):
        self.assertEqual(
            catches.EMPTY + " Left out: 1 fake.", catches.format_text(catches.build([row("f", provenance="fake")]))
        )

    def test_usage_stats_reads_the_project_ledger(self):
        recorded = catches.record({"findings_ledger": [finding("task_planner", "resolved", "task-2")]})
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / ".autocode" / "usage.jsonl"
            ledger.parent.mkdir()
            ledger.write_text(json.dumps(row("live-1", found=recorded)) + "\n", encoding="utf-8")
            for argv, check in (
                (["stats", "--workspace", tmp], lambda out: self.assertRegex(out, r"by the Completion Reviewer\s+1\n")),
                (["stats", "--workspace", tmp, "--json"], lambda out: self.assertEqual(1, json.loads(out)["fixed"])),
            ):
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    self.assertEqual(0, usage_report.cli(argv))
                check(buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
