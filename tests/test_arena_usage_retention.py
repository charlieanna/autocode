"""Arena's public observations and interrupted attempt recovery."""

import contextlib
import importlib.util
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_arena as arena
import autocode_arena_policy as policy
import autocode_arena_store as arena_store
import reliability_table
from autocode_taskrun import TaskRun, TaskRunError

from tests.test_arena import ArenaFixture


def cost(reported=None, *, estimated=None, inherited=None, spent, running=None, complete=False):
    return {
        "reported_usd": reported,
        "estimated_usd": estimated,
        "inherited_usd": inherited,
        "spent_usd": spent,
        "running_usd": running,
        "complete": complete,
    }


def spend(reported=None, *, estimated=None, unlabelled=None, known, complete=False):
    return {
        "reported_usd": reported,
        "estimated_usd": estimated,
        "unlabelled_usd": unlabelled,
        "known_usd": known,
        "complete": complete,
    }


def usage(*stages):
    return {"accounting": {"attempts": [{"stage": stage} if isinstance(stage, str) else stage for stage in stages]}}


def view(status, *, need=None, **fields):
    return {"status": status, "needs": need, "done": status == "TASK_COMPLETE", **fields}


def checkpoint(run_dir):
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "state.json").write_text("{}\n")


def status_reply(argv, public_view):
    return subprocess.CompletedProcess(argv, 0, json.dumps({"view": public_view}), "")


def flag_path(argv, name):
    return Path(argv[argv.index(name) + 1])


class ScriptedApproval(TaskRun):
    """Run discovery and construction are real; all advancement is scripted."""

    before = view(
        "AWAITING_GOAL_APPROVAL",
        need={"kind": "approve_plan", "token": "exact"},
        cost=cost(0.8, spent=0.8),
    )
    after = view(
        "BUILDING",
        need={"kind": "continue"},
        cost=cost(1.1, estimated=0.2, spent=1.3),
        usage=usage("requirements_gather", "draft_plan", "builder"),
        delivery_timing={"human_wait_seconds": 5},
    )

    @classmethod
    def start(cls, workspace, brief, *, run_dir=None, **kwargs):
        saved = run_dir or workspace / ".autocode/runs/scripted"
        checkpoint(saved)
        return cls(workspace, saved)

    def advance_until_input(self):
        if getattr(self, "approved", False):
            raise KeyboardInterrupt
        return self.before

    def show_goal(self):
        return "Displayed benchmark plan"

    def approve_plan(self, token):
        if token != self.before["needs"]["token"]:
            raise AssertionError(f"unexpected approval token: {token!r}")
        self.approved = True
        return self.after


class UsageRetentionTests(ArenaFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        result = self.ingest()
        self.assertEqual(0, result.returncode, result.stderr)

    def run_attempt(self, cohort, *, approve=False):
        flags = ("--approve-benchmark-plans",) if approve else ()
        return self.call("run", "greeting", "--cohort", cohort, "--fixture", *flags)

    def assert_exit(self, code, result):
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)

    def only_row(self, cohort):
        (row,) = self.store.rows(cohort)
        return row

    def insert_attempt(self, ident, *, cohort=None, verdict="RUNNING", run_name=None, saved=False):
        workspace = self.store.root / "attempts" / ident / "workspace"
        workspace.mkdir(parents=True)
        row = {
            "id": ident,
            "cohort": cohort or ident,
            "verdict": verdict,
            "workspace": str(workspace),
            "case_id": "greeting",
            "case_sha256": self.store.case("greeting")["sha256"],
            "version_sha256": ident,
            "execution_kind": "fixture",
            "options": ["--engine", "codex"],
            "plan_approval": "benchmark_automation",
        }
        if run_name:
            run_dir = workspace / ".autocode/runs" / run_name
            row["run_dir"] = str(run_dir)
            if saved:
                checkpoint(run_dir)
        self.store.insert(row)
        return row

    def scripted_interruption(self, cohort="killed", script=ScriptedApproval):
        with patch.object(arena, "TaskRun", script), self.assertRaises(KeyboardInterrupt):
            self.run_attempt(cohort, approve=True)
        return self.only_row(cohort)

    def assert_observation(self, row, public_view, source, *, expected_spend, model_calls):
        self.assertEqual(source, row["observed_from"])
        self.assertEqual(public_view["status"], row["observed_status"])
        self.assert_spend(expected_spend, row["spend"])
        self.assertEqual(model_calls, row["run_counts"]["model_calls"])
        self.assertEqual(public_view.get("usage"), row["usage"])
        self.assertEqual(public_view.get("delivery_timing"), row["delivery_timing"])

    def assert_spend(self, expected, actual):
        self.assertEqual(expected.keys(), actual.keys())
        for key, value in expected.items():
            if value is None or isinstance(value, bool):
                self.assertIs(actual[key], value, key)
            else:
                self.assertIsInstance(actual[key], (float, int), key)
                self.assertNotIsInstance(actual[key], bool, key)
                self.assertAlmostEqual(value, actual[key], places=8, msg=key)

    def test_ac1_killed_driver_keeps_last_seen_spend(self):
        def interrupted_start(argv, **kwargs):
            self.assertTrue(kwargs["advancing"])
            self.assertIn("--new-run-dir", argv)
            checkpoint(flag_path(argv, "--new-run-dir"))
            raise KeyboardInterrupt

        with (
            patch("autocode_taskrun.run_process", side_effect=interrupted_start) as start,
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_attempt("killed", approve=True)
        start.assert_called_once()
        row = self.only_row("killed")
        destination = Path(row["workspace"]) / ".autocode/runs" / f"arena-{row['id']}"
        self.assertEqual("RUNNING", row["verdict"])
        self.assertEqual(str(destination), row["run_dir"])
        self.assertEqual(destination, flag_path(start.call_args.args[0], "--new-run-dir"))

        def status_child(argv, **kwargs):
            self.assertIn("--status", argv)
            self.assertEqual(destination, flag_path(argv, "--run-dir"))
            return status_reply(argv, view("AWAITING_GOAL_APPROVAL", cost=cost(0.2, spent=0.2)))

        with patch("autocode_taskrun.run_process", side_effect=status_child) as status:
            self.assert_exit(0, self.call("reconcile", row["id"]))
        status.assert_called_once()
        reconciliation = self.only_row("killed")["reconciliation"]
        self.assertEqual(str(destination), reconciliation["run_dir"])
        self.assertEqual(0.2, reconciliation["spend"]["reported_usd"])

        row = self.scripted_interruption("killed-after-approval")
        self.assertEqual("RUNNING", row["verdict"])
        self.assertEqual(str(TaskRun.runs_in(row["workspace"])[0]), row["run_dir"])
        self.assert_observation(
            row,
            ScriptedApproval.after,
            "approve_plan",
            expected_spend=spend(1.1, estimated=0.2, known=1.3),
            model_calls=3,
        )

    def test_ac2_error_rereads_status_view_once(self):
        first = view(
            "AWAITING_GOAL_APPROVAL",
            need={"kind": "approve_plan", "token": "t1"},
            cost={"reported_usd": 0.5, "spent_usd": 0.5, "complete": False},
        )
        approved = view("BUILDING", need={"kind": "continue"}, cost=cost(0.7, spent=0.7))
        reread = view(
            "BUILDING",
            cost=cost(1.25, estimated=0.3, spent=1.55, running=0.4),
            usage=usage("requirements_gather", "draft_plan", "plan_reviewer", "builder"),
            delivery_timing={"human_wait_seconds": 30},
        )

        for fails in (False, True):
            with self.subTest(reread_fails=fails):
                cohort = "timeout-no-status" if fails else "timeout"
                reads, final_writes = [], []
                store = self.store

                class TimedOutRun(ScriptedApproval):
                    before = first
                    after = approved

                    def advance_until_input(self):
                        if getattr(self, "approved", False):
                            raise TaskRunError("timed out", run_dir=self.run_dir)
                        return self.before

                    def status(self):
                        reads.append(self.run_dir)
                        if store.rows(cohort)[0]["verdict"] != "RUNNING":
                            raise AssertionError("status was read after finalization")
                        if fails:
                            raise TaskRunError("status unavailable")
                        return reread

                finish = arena_store.Store.finish

                def record_finish(store, row):
                    final_writes.append(dict(row))
                    return finish(store, row)

                with (
                    patch.object(arena, "TaskRun", TimedOutRun),
                    patch.object(arena_store.Store, "finish", record_finish),
                ):
                    result = self.run_attempt(cohort, approve=True)
                self.assert_exit(1, result)
                row = json.loads(result.stdout)
                self.assertEqual([Path(row["run_dir"])], reads)
                self.assertEqual("ERROR", row["verdict"])
                self.assertEqual([row], final_writes)
                self.assertEqual(row, self.only_row(cohort))
                if fails:
                    self.assertEqual("approve_plan", row["observed_from"])
                    self.assertEqual("BUILDING", row["observed_status"])
                    self.assert_spend(spend(0.7, known=0.7), row["spend"])
                    self.assertIsNone(row["intervention_seconds"])
                    self.assertIsNone(row["delivery_timing"])
                else:
                    self.assertEqual("BUILDING", row["runner_status"])
                    self.assertEqual(30, row["intervention_seconds"])
                    self.assert_observation(
                        row,
                        reread,
                        "error_reread",
                        expected_spend=spend(1.25, estimated=0.3, unlabelled=0.4, known=1.95),
                        model_calls=4,
                    )

    def test_ac3_reconcile_twice_records_usage_once_and_keeps_running(self):
        initial = self.scripted_interruption()
        self.insert_attempt("baseline", cohort="base", verdict="PASS")
        first = view("BUILDING", cost=cost(1.6, spent=1.6))
        second = view(
            "TASK_COMPLETE",
            cost=cost(2.1, spent=2.1, complete=True),
            usage=usage("requirements_gather", "draft_plan", "builder", "tester"),
            delivery_timing={"human_wait_seconds": 40},
        )
        for observed, summary in (
            (first, "$1.60 reported, partial"),
            (second, "$2.10 reported, complete"),
        ):
            with patch.object(TaskRun, "status", return_value=observed) as status:
                result = self.call("reconcile", initial["id"])
            status.assert_called_once()
            self.assert_exit(0, result)
            self.assertEqual(summary, json.loads(result.stdout)["summary"])
            self.assertEqual(observed["status"], self.only_row("killed")["reconciliation"]["observed_status"])

        row = self.only_row("killed")
        self.assertEqual("RUNNING", row["verdict"])
        record = row.pop("reconciliation")
        self.assertEqual(2.1, record["spend"]["reported_usd"])
        self.assertIs(record["spend"]["complete"], True)
        self.assertEqual("TASK_COMPLETE", record["observed_status"])
        self.assertEqual(4, record["run_counts"]["model_calls"])
        self.assertEqual(second["usage"], record["usage"])
        self.assertEqual(second["delivery_timing"], record["delivery_timing"])
        self.assertEqual("approve_plan", row["observed_from"])
        self.assertEqual(1.3, row["spend"]["known_usd"])
        self.assertEqual(initial, row)

        with patch.object(TaskRun, "status", side_effect=TaskRunError("status unavailable")) as status:
            failed = self.call("reconcile", row["id"])
        status.assert_called_once()
        self.assert_exit(2, failed)
        self.assertIn("arena error:", failed.stderr)
        self.assertEqual({**initial, "reconciliation": record}, self.only_row("killed"))
        self.assert_incomplete_comparison("killed")

    def test_ac4_reconcile_refuses_a_finished_attempt(self):
        row = self.insert_attempt("finished", verdict="ERROR", run_name="finished", saved=True)
        original = self.only_row("finished")
        with patch("autocode_taskrun.run_process") as child:
            result = self.call("reconcile", row["id"])
        self.assert_exit(2, result)
        self.assertIn("only a running attempt can be reconciled", result.stderr)
        child.assert_not_called()
        self.assertNotIn("reconciliation", self.only_row("finished"))
        self.assertEqual(original, self.only_row("finished"))

    def assert_incomplete_comparison(self, candidate):
        result = self.call("compare", "--baseline", "base", "--candidate", candidate)
        self.assert_exit(1, result)
        report = json.loads(result.stdout)
        self.assertEqual("REJECT", report["decision"])
        self.assertIn("greeting: incomplete evaluation", report["reasons"])

    def test_ac25_compare_cli_rejects_with_exit_1(self):
        self.insert_attempt("base", verdict="PASS")
        self.insert_attempt("cand")
        self.assert_incomplete_comparison("cand")

    def test_ac26_view_spend_counts_running_and_inherited_once(self):
        row = self.insert_attempt("pricing", run_name="saved", saved=True)
        examples = (
            (
                cost(1.0, spent=1.0, running=0.4),
                spend(1.0, unlabelled=0.4, known=1.4),
                "$1.40 known (reported $1.00, unlabelled $0.40), partial",
            ),
            (
                cost(1.4, spent=1.4, complete=True),
                spend(1.4, known=1.4, complete=True),
                "$1.40 reported, complete",
            ),
            (
                cost(1.0, inherited=0.3, spent=1.3, complete=True),
                spend(1.0, unlabelled=0.3, known=1.3, complete=True),
                None,
            ),
            (cost(spent=0.0), spend(known=None), "spend unknown, partial"),
            (cost(0.0, spent=0.0, complete=True), spend(0.0, known=0.0, complete=True), "$0 reported, complete"),
        )
        for public_cost, expected, summary in examples:
            with self.subTest(cost=public_cost):
                with patch.object(TaskRun, "status", return_value=view("BUILDING", cost=public_cost)):
                    result = self.call("reconcile", row["id"])
                self.assert_exit(0, result)
                self.assert_spend(expected, self.only_row("pricing")["reconciliation"]["spend"])
                if summary is not None:
                    self.assertEqual(summary, json.loads(result.stdout)["summary"])

    def test_ac27_run_counts_follow_run_metrics_rules(self):
        accounting = usage(
            "requirements_gather",
            "draft_plan",
            "builder",
            "builder",
            {"stage": "report_repair", "original_stage": "builder"},
            {"stage": "regression_proof", "runner_owned": True},
        )
        examples = (
            ({"usage": accounting}, dict(model_calls=5, builder_rounds=2, report_repairs=1)),
            ({"usage": usage()}, dict(model_calls=0, builder_rounds=0, report_repairs=0)),
            ({"usage": {}}, dict(model_calls=None, builder_rounds=None, report_repairs=None)),
        )
        row = self.insert_attempt("metrics", run_name="saved", saved=True)
        for fields, counts in examples:
            with self.subTest(fields=fields):
                with patch.object(TaskRun, "status", return_value=view("BUILDING", **fields)):
                    result = self.call("reconcile", row["id"])
                self.assert_exit(0, result)
                self.assertEqual(counts, self.only_row("metrics")["reconciliation"]["run_counts"])

        class CountedRun(ScriptedApproval):
            before = {**ScriptedApproval.before, "usage": accounting}

        with patch.object(arena, "TaskRun", CountedRun):
            self.assert_exit(2, self.run_attempt("counted"))
        self.assertEqual(examples[0][1], self.only_row("counted")["run_counts"])

    def test_ac44_reconcile_recovers_the_run_and_guards_the_write(self):
        public_view = view("BUILDING", cost=cost(0.4, spent=0.4))
        missing = self.insert_attempt("missing")
        only = Path(missing["workspace"]) / ".autocode/runs/only"
        checkpoint(only)
        empty = self.insert_attempt("empty")
        racing = self.insert_attempt("racing", run_name="saved", saved=True)
        reserved = self.insert_attempt("reserved", run_name="arena-reserved")
        destination = Path(reserved["run_dir"])
        destination.mkdir(parents=True)
        (destination / "launch.json").write_text('{"status":"reserved"}\n')

        def status_child(argv, **kwargs):
            self.assertIn("--status", argv)
            run_dir = flag_path(argv, "--run-dir")
            if run_dir == Path(racing["run_dir"]):
                self.store.finish({**racing, "verdict": "ERROR"})
            return status_reply(argv, public_view)

        with patch("autocode_taskrun.run_process", side_effect=status_child) as child:
            self.assert_exit(0, self.call("reconcile", missing["id"]))
            child.assert_called_once()
            self.assertEqual(only, flag_path(child.call_args.args[0], "--run-dir"))
            row = self.only_row("missing")
            self.assertEqual("RUNNING", row["verdict"])
            self.assertEqual(str(only), row["reconciliation"]["run_dir"])
            self.assertEqual(0.4, row["reconciliation"]["spend"]["reported_usd"])

            for unsaved in (empty, reserved):
                with self.subTest(unsaved=unsaved["id"]):
                    child.reset_mock()
                    original = self.only_row(unsaved["cohort"])
                    result = self.call("reconcile", unsaved["id"])
                    self.assert_exit(2, result)
                    self.assertIn("no run found for attempt", result.stderr)
                    child.assert_not_called()
                    self.assertNotIn("reconciliation", self.only_row(unsaved["cohort"]))
                    self.assertEqual(original, self.only_row(unsaved["cohort"]))

            child.reset_mock()
            result = self.call("reconcile", racing["id"])
            self.assert_exit(2, result)
            self.assertIn("only a running attempt can be reconciled", result.stderr)
            child.assert_called_once()
            row = self.only_row("racing")
            self.assertEqual("ERROR", row["verdict"])
            self.assertNotIn("reconciliation", row)

            checkpoint(destination)
            child.reset_mock()
            self.assert_exit(0, self.call("reconcile", reserved["id"]))
            child.assert_called_once()
            self.assertEqual(destination, flag_path(child.call_args.args[0], "--run-dir"))
            self.assertEqual(str(destination), self.only_row("reserved")["reconciliation"]["run_dir"])

    def test_ac45_view_read_before_continue_is_kept_when_relaunch_is_killed(self):
        observed = view(
            "BUILDING",
            need={"kind": "continue"},
            next_stage="builder",
            iteration=1,
            phase="build",
            cost=cost(0.6, spent=0.6),
            usage=usage("draft_plan", "builder"),
            delivery_timing={"human_wait_seconds": 12},
        )
        continuations = []

        def child_cli(argv, **kwargs):
            if "--status" in argv:
                return status_reply(argv, observed)
            if "--run-dir" not in argv:
                workspace = flag_path(argv, "--workspace")
                destination = (
                    flag_path(argv, "--new-run-dir") if "--new-run-dir" in argv else workspace / ".autocode/runs/legacy"
                )
                checkpoint(destination)
                observed["run_dir"] = str(destination)
                return subprocess.CompletedProcess(argv, 0, "", "")
            self.assertTrue(kwargs["advancing"])
            self.assertIn("--no-chat", argv)
            self.assertEqual(observed["run_dir"], str(flag_path(argv, "--run-dir")))
            continuations.append(self.only_row("cont"))
            raise KeyboardInterrupt

        with patch("autocode_taskrun.run_process", side_effect=child_cli), self.assertRaises(KeyboardInterrupt):
            self.run_attempt("cont", approve=True)
        self.assertEqual(1, len(continuations))
        row = self.only_row("cont")
        self.assertEqual("RUNNING", row["verdict"])
        self.assertEqual(12, row["intervention_seconds"])
        self.assertEqual(observed["run_dir"], row["run_dir"])
        self.assert_observation(row, observed, "status", expected_spend=spend(0.6, known=0.6), model_calls=2)
        self.assertEqual(row, continuations[0])

    def test_offline_export_requires_a_new_clean_commit(self):
        row = {"workspace": str(self.repo)}
        with patch.object(arena, "evaluate") as oracle:
            arena._grade_interrupted_commit(row, self.base, self.root, self.store, None, None)
        oracle.assert_not_called()
        self.assertIn("source", row["ungraded_reason"])

    def test_advance_timeout_reconciles_stale_running_status_only_when_worker_exited(self):
        """Expired Arena advance reconciles stale RUNNING via model-free --reconcile-only when worker exited (#4620)."""
        import sys

        import autocode_process as processes

        def seed_running_state(workspace: Path, run_dir: Path, provider_identity: dict) -> None:
            run_dir.mkdir(parents=True, exist_ok=True)
            state = {
                "version": 3,
                "task": "Fix greeting",
                "workspace": str(workspace),
                "run_dir": str(run_dir),
                "status": "RUNNING",
                "iteration": 1,
                "sessions": {},
                "stages": [
                    {
                        "stage": "requirements_gather",
                        "role": "requirements",
                        "exit_code": 0,
                        "metrics": {"cost_usd": 0.4},
                    }
                ],
                "next_stage": "builder",
                "settings": {"engine": "codex", "limits": {"max_cost_usd": 10.0}},
                "active_stage": {
                    "stage": "builder",
                    "role": "builder",
                    "iteration": 1,
                    "output": str(run_dir / "iterations/001/builder-01.json"),
                    "events": str(run_dir / "iterations/001/builder-01.jsonl"),
                    "supervision": {
                        "schema": 1,
                        "nonce": "c" * 32,
                        "receipt": str(run_dir / "missing-receipt.json"),
                        "owner": {"pid": 2**22 - 1, "birth_identity": 100.0, "started": "saved"},
                        "keeper": {"pid": 2**22 - 2, "birth_identity": 101.0, "started": "saved"},
                        "provider": provider_identity,
                        "started_at": "2026-12-16T00:00:00Z",
                    },
                },
            }
            (run_dir / "state.json").write_text(json.dumps(state))

        live_worker = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )

        def cleanup_worker():
            if live_worker.stdin and not live_worker.stdin.closed:
                live_worker.stdin.close()
            if live_worker.poll() is None:
                live_worker.kill()
            live_worker.wait(timeout=5)

        self.addCleanup(cleanup_worker)
        live_id = processes.identity(processes.process_table({live_worker.pid})[live_worker.pid])
        dead_id = {"pid": 2**22 - 3, "birth_identity": 102.0, "started": "saved"}

        for cohort, worker_id, expected_status in (
            ("timeout-dead-worker", dead_id, "PAUSED_UNCERTAIN_STAGE"),
            ("timeout-live-worker", live_id, "RUNNING"),
            ("timeout-dirty", dead_id, "PAUSED_UNCERTAIN_STAGE"),
        ):
            with self.subTest(cohort=cohort):

                class StaleTimeoutRun(TaskRun):
                    @classmethod
                    def start(cls, workspace, brief, *, run_dir=None, **kwargs):
                        target = run_dir or Path(workspace) / ".autocode/runs/stale"
                        seed_running_state(Path(workspace), target, worker_id)
                        (workspace / "greet.py").write_text("print('Hello, world')\n")
                        arena.git(workspace, "add", "greet.py")
                        arena.git(
                            workspace, "-c", "user.name=T", "-c", "user.email=t@example.org", "commit", "-m", "work"
                        )
                        if cohort == "timeout-dirty":
                            (workspace / "greet.py").write_text("unfinished")
                        return cls(
                            Path(workspace),
                            target,
                            command=kwargs["command"],
                            options=kwargs.get("options", ()),
                            env=kwargs.get("env"),
                            timeout=kwargs.get("timeout"),
                            cwd=kwargs.get("cwd"),
                        )

                    def advance_until_input(self):
                        with patch(
                            "autocode_taskrun.run_process",
                            side_effect=subprocess.TimeoutExpired(["autocode"], 5, output="", stderr=""),
                        ):
                            return self._invoke("advance", "--no-chat", advancing=True)

                with patch.object(arena, "TaskRun", StaleTimeoutRun):
                    result = self.call("run", "greeting", "--cohort", cohort, "--fixture", "--timeout", "5")
                self.assert_exit(1, result)
                row = json.loads(result.stdout)
                self.assertEqual("ERROR", row["verdict"])
                self.assertEqual("advance_timeout", row.get("interruption_reason"))
                self.assertNotIn("candidate_sha256", row)
                self.assertEqual(expected_status, row["runner_status"])
                self.assertEqual(expected_status, row["observed_status"])
                saved_state = json.loads((Path(row["run_dir"]) / "state.json").read_text())
                self.assertEqual(expected_status, saved_state["status"])
                status_doc = json.loads((Path(row["workspace"]).parent / "status.json").read_text())
                self.assertEqual(expected_status, status_doc["status"])
                if cohort == "timeout-dead-worker":
                    self.assertTrue(row["offline_checks"])
                    self.assertTrue(Path(row["patch_path"]).is_file())
                    self.assertEqual([], row["checks"])
                else:
                    self.assertIn("cleanup" if worker_id == live_id else "source", row["ungraded_reason"])
                    self.assertNotIn("offline_checks", row)
                self.assertFalse(status_doc["done"])
                self.assertFalse((Path(row["run_dir"]) / "iterations").exists())
                self.assertIsNone(live_worker.poll())

        # `arena reconcile` on an interrupted RUNNING row also reconciles stale RUNNING via --reconcile-only.
        interrupted = self.insert_attempt("stale-reconcile", cohort="reconcile-cohort", verdict="RUNNING")
        subprocess.run(["git", "init", "-q", interrupted["workspace"]], check=True)
        run_dir = Path(interrupted["workspace"]) / ".autocode/runs/arena-stale-reconcile"
        seed_running_state(Path(interrupted["workspace"]), run_dir, dead_id)
        reconciled = self.call("reconcile", interrupted["id"])
        self.assert_exit(0, reconciled)
        reconciliation = self.only_row("reconcile-cohort")["reconciliation"]
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", reconciliation["observed_status"])
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", json.loads((run_dir / "state.json").read_text())["status"])


class StoreObservationLockTests(unittest.TestCase):
    def test_ac51_reconcile_and_progress_hold_the_write_lock_from_read_to_write(self):
        real_connect = sqlite3.connect
        running = {"id": "r1", "cohort": "c", "verdict": "RUNNING"}
        finished = {**running, "verdict": "ERROR"}
        observation = {"spend": spend(0.4, known=0.4)}

        with tempfile.TemporaryDirectory() as directory:
            for operation in ("reconcile", "progress"):
                with self.subTest(operation=operation):
                    store = arena_store.Store(Path(directory) / operation)
                    store.initialize()
                    store.insert(running)
                    writer_results = []

                    def after_select(cursor, values):
                        if "RUNNING" in values or any(
                            isinstance(value, str) and value.startswith("{") and json.loads(value) == running
                            for value in values
                        ):
                            with contextlib.closing(real_connect(store.database, timeout=0)) as other, other:
                                try:
                                    other.execute(
                                        "UPDATE attempts SET payload=? WHERE id=?",
                                        (arena_store.encode(finished), running["id"]),
                                    )
                                    other.commit()
                                except sqlite3.OperationalError as error:
                                    writer_results.append(str(error))
                                else:
                                    writer_results.append("committed")
                        return values

                    class HookedConnection(sqlite3.Connection):
                        def __init__(self, *args, **kwargs):
                            super().__init__(*args, **kwargs)
                            self.row_factory = after_select

                    def connect(*args, **kwargs):
                        return real_connect(*args, **kwargs, factory=HookedConnection)

                    with patch.object(arena_store.sqlite3, "connect", side_effect=connect):
                        if operation == "reconcile":
                            store.reconcile("r1", observation)
                        else:
                            store.progress({**running, **observation})
                    self.assertEqual(["database is locked"], writer_results)
                    (row,) = store.rows()
                    self.assertEqual("RUNNING", row["verdict"])
                    saved = row["reconciliation"] if operation == "reconcile" else row
                    self.assertEqual(0.4, saved["spend"]["reported_usd"])

            store = arena_store.Store(Path(directory) / "finished")
            store.initialize()
            store.insert(running)
            store.finish(finished)
            with self.assertRaisesRegex(arena_store.ArenaError, "only a running attempt can be reconciled"):
                store.reconcile("r1", observation)
            (row,) = store.rows()
            self.assertEqual("ERROR", row["verdict"])
            self.assertNotIn("reconciliation", row)


def _collect_keys(obj) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys.update(_collect_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_keys(item))
    return keys


def _load_sweep_module():
    path = Path(__file__).resolve().parents[1] / "examples/claude-provider/real_repo_sweep.py"
    spec = importlib.util.spec_from_file_location("real_repo_sweep_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CohortScorecardAccountingTests(ArenaFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        result = self.ingest()
        self.assertEqual(0, result.returncode, result.stderr)

    def test_stopped_and_delivered_attempts_and_zero_deliveries(self):
        # Scenario 2: $1 stopped + $3 delivered => 2 attempts, 1 verified delivery, $4/delivery; 0 deliveries => undefined.
        report = policy.scorecard(
            [
                {
                    "id": "1",
                    "cohort": "a",
                    "case_id": "c1",
                    "verdict": "STOPPED",
                    "runner_status": "PAUSED_INVALID_OUTPUT",
                    "spend": {"reported_usd": 1.0, "estimated_usd": None, "complete": True},
                },
                {
                    "id": "2",
                    "cohort": "a",
                    "case_id": "c2",
                    "verdict": "PASS",
                    "spend": {"reported_usd": 3.0, "complete": True},
                },
                {
                    "id": "z1",
                    "cohort": "z",
                    "case_id": "c1",
                    "verdict": "STOPPED",
                    "runner_status": "WAITING_FOR_USER",
                    "spend": {"reported_usd": 1.0, "complete": True},
                },
                {
                    "id": "z2",
                    "cohort": "z",
                    "case_id": "c2",
                    "verdict": "ERROR",
                    "runner_status": None,
                    "spend": {"reported_usd": 2.0, "complete": True},
                },
            ],
            cohorts=["a", "z"],
        )
        cohort_a, cohort_z = report["cohorts"]
        self.assertEqual(2, cohort_a["attempts"])
        self.assertEqual(1, cohort_a["verified_deliveries"])
        self.assertEqual(4.0, cohort_a["spend"]["reported_usd"])
        self.assertEqual(0.0, cohort_a["spend"]["estimated_usd"])
        self.assertEqual(0.0, cohort_a["spend"]["unlabelled_usd"])
        self.assertEqual(0, cohort_a["spend"]["unknown_attempts"])
        self.assertEqual(4.0, cohort_a["spend"]["cost_per_verified_delivery_usd"])
        self.assertFalse(cohort_a["spend"]["lower_bound"])
        self.assertEqual(4.0, cohort_a["cost_per_verified_fix_usd"])
        self.assertEqual(
            [
                {
                    "attempt": "1",
                    "case_id": "c1",
                    "verdict": "STOPPED",
                    "runner_status": "PAUSED_INVALID_OUTPUT",
                    "observed_status": None,
                }
            ],
            cohort_a["stop_reasons"],
        )

        self.assertEqual(2, cohort_z["attempts"])
        self.assertEqual(0, cohort_z["verified_deliveries"])
        self.assertEqual(3.0, cohort_z["spend"]["known_usd"])
        self.assertEqual(2, len(cohort_z["stop_reasons"]))
        self.assertIsNone(cohort_z["spend"]["cost_per_verified_delivery_usd"])
        self.assertIsNone(cohort_z["cost_per_verified_fix_usd"])
        self.assertEqual("no verified deliveries", cohort_z["spend"]["undefined_reason"])
        self.assertEqual("no verified deliveries", cohort_z["cost_per_verified_delivery_reason"])
        self.assertIsNone(cohort_z["timing"]["wall_seconds_per_verified_delivery"])

    def test_lower_bound_legacy_unlabelled_estimated_and_unpriced_cohorts(self):
        # Lower bound from partial + missing attempts.
        lb = policy.scorecard(
            [
                {"cohort": "lb", "verdict": "PASS", "spend": {"reported_usd": 3.0, "complete": True}},
                {"cohort": "lb", "verdict": "ERROR", "spend": {"reported_usd": 0.5, "complete": False}},
                {"cohort": "lb", "verdict": "FAIL"},
            ],
            cohorts=["lb"],
        )["cohorts"][0]
        self.assertEqual(3.5, lb["spend"]["known_usd"])
        self.assertEqual(2, lb["spend"]["unknown_attempts"])
        self.assertEqual(3.5, lb["spend"]["cost_per_verified_delivery_usd"])
        self.assertTrue(lb["spend"]["lower_bound"])

        # Legacy unlabelled row is known and complete (not a lower bound by itself).
        leg_report = policy.scorecard([{"cohort": "leg", "verdict": "PASS", "estimated_usd": 2.4}], cohorts=["leg"])
        leg = leg_report["cohorts"][0]
        self.assertEqual(0.0, leg["spend"]["reported_usd"])
        self.assertEqual(0.0, leg["spend"]["estimated_usd"])
        self.assertEqual(2.4, leg["spend"]["unlabelled_usd"])
        self.assertEqual(0, leg["spend"]["unknown_attempts"])
        self.assertEqual(2.4, leg["spend"]["cost_per_verified_delivery_usd"])
        self.assertFalse(leg["spend"]["lower_bound"])
        self.assertIn("reported $0, estimated $0, unlabelled $2.40", policy.format_scorecard_markdown(leg_report))

        # Provider reporting no cost: estimate vs missing told apart; explicit null spend wins over stale 0.0.
        est = policy.scorecard(
            [
                {
                    "cohort": "est",
                    "verdict": "STOPPED",
                    "spend": {"reported_usd": None, "estimated_usd": 1.5, "complete": True},
                },
                {
                    "cohort": "est",
                    "verdict": "FAIL",
                    "spend": {"reported_usd": None, "estimated_usd": None, "known_usd": None, "complete": False},
                    "estimated_usd": 0.0,
                    "usage": {"spent_usd": 0.0},
                },
            ],
            cohorts=["est"],
        )["cohorts"][0]
        self.assertEqual(0.0, est["spend"]["reported_usd"])
        self.assertEqual(1.5, est["spend"]["estimated_usd"])
        self.assertEqual(1, est["spend"]["unknown_attempts"])

        # Entirely unpriced cohort never reports a measured 0.0.
        unp_report = policy.scorecard(
            [
                {"cohort": "u", "verdict": "PASS", "spend": spend(known=None, complete=False)},
                {"cohort": "u", "verdict": "FAIL"},
            ],
            cohorts=["u"],
        )
        unp = unp_report["cohorts"][0]
        self.assertIsNone(unp["spend"]["known_usd"])
        self.assertIsNone(unp["spend"]["reported_usd"])
        self.assertEqual(2, unp["spend"]["unknown_attempts"])
        self.assertIsNone(unp["spend"]["cost_per_verified_delivery_usd"])
        self.assertEqual("no known spend", unp["spend"]["undefined_reason"])
        md = policy.format_scorecard_markdown(unp_report)
        self.assertIn("| unknown | 2 | undefined (no known spend) |", md)

    def test_delivery_timing_wall_per_delivery_and_interrupted_rows(self):
        # Early stop is included in wall_seconds_per_verified_delivery; two deliveries halve totals.
        timed = policy.scorecard(
            [
                {
                    "id": "p1",
                    "cohort": "t1",
                    "verdict": "PASS",
                    "elapsed_seconds": 600,
                    "delivery_timing": {
                        "human_wait_seconds": 120,
                        "active_seconds": 480,
                        "elapsed_seconds": 600,
                        "verified_result_seconds": 600,
                        "complete": True,
                    },
                },
                {
                    "id": "s1",
                    "cohort": "t1",
                    "verdict": "STOPPED",
                    "elapsed_seconds": 60,
                    "delivery_timing": {
                        "human_wait_seconds": None,
                        "active_seconds": None,
                        "verified_result_seconds": None,
                        "complete": False,
                        "unknown_reasons": ["question display time not recorded"],
                    },
                },
            ],
            cohorts=["t1"],
        )["cohorts"][0]["timing"]
        self.assertEqual(660, timed["wall_seconds"])
        self.assertEqual(660, timed["wall_seconds_per_verified_delivery"])
        self.assertEqual(120, timed["human_wait_seconds"])
        self.assertEqual(1, timed["human_wait_unknown"])
        self.assertEqual(480, timed["active_seconds"])
        self.assertEqual(1, timed["active_unknown"])
        self.assertEqual(600, timed["verified_result_seconds"])
        self.assertEqual(0, timed["verified_result_unknown"])
        self.assertIn("s1: question display time not recorded", timed["unknown_reasons"])

        # Two verified deliveries divide wall time and spend by 2.
        two = policy.scorecard(
            [
                {
                    "cohort": "w",
                    "verdict": "PASS",
                    "elapsed_seconds": 600,
                    "spend": {"reported_usd": 1.0, "complete": True},
                },
                {
                    "cohort": "w",
                    "verdict": "PASS",
                    "elapsed_seconds": 300,
                    "spend": {"reported_usd": 1.0, "complete": True},
                },
                {
                    "cohort": "w",
                    "verdict": "STOPPED",
                    "runner_status": "WAITING_FOR_USER",
                    "elapsed_seconds": 60,
                    "spend": {"reported_usd": 0.5, "complete": True},
                },
            ],
            cohorts=["w"],
        )["cohorts"][0]
        self.assertEqual(960, two["timing"]["wall_seconds"])
        self.assertEqual(480, two["timing"]["wall_seconds_per_verified_delivery"])
        self.assertEqual(1.25, two["spend"]["cost_per_verified_delivery_usd"])

        # External arms without status views report unknown wait/active.
        ext = policy.scorecard(
            [
                {
                    "id": "a1",
                    "cohort": "ext",
                    "arm": "single",
                    "verdict": "PASS",
                    "elapsed_seconds": 90,
                    "spend": spend(0.5, known=0.5, complete=True),
                },
                {
                    "id": "a2",
                    "cohort": "ext",
                    "arm": "fresh-review",
                    "verdict": "FAIL",
                    "elapsed_seconds": 30,
                    "spend": spend(0.2, known=0.2, complete=True),
                },
            ],
            cohorts=["ext"],
        )["cohorts"][0]["timing"]
        self.assertEqual(120, ext["wall_seconds"])
        self.assertIsNone(ext["human_wait_seconds"])
        self.assertIsNone(ext["active_seconds"])
        self.assertIn("a1: no status view (single arm)", ext["unknown_reasons"])
        self.assertIn("a2: no status view (fresh-review arm)", ext["unknown_reasons"])

        # Interrupted RUNNING rows never take time from later reconciliations.
        def running_cohort(reconcile_elapsed):
            return policy.scorecard(
                [
                    {
                        "id": "p1",
                        "cohort": "t",
                        "verdict": "PASS",
                        "elapsed_seconds": 600,
                        "delivery_timing": {
                            "human_wait_seconds": 120,
                            "active_seconds": 480,
                            "verified_result_seconds": 600,
                        },
                    },
                    {
                        "id": "r1",
                        "cohort": "t",
                        "verdict": "RUNNING",
                        "delivery_timing": {
                            "elapsed_seconds": 300,
                            "human_wait_seconds": 100,
                            "active_seconds": 200,
                            "complete": False,
                        },
                        "reconciliation": {
                            "delivery_timing": {
                                "elapsed_seconds": reconcile_elapsed,
                                "human_wait_seconds": 4000,
                                "active_seconds": 1000,
                            }
                        },
                    },
                    {
                        "id": "r2",
                        "cohort": "t",
                        "verdict": "RUNNING",
                        "reconciliation": {
                            "delivery_timing": {
                                "elapsed_seconds": reconcile_elapsed,
                                "human_wait_seconds": 10,
                                "active_seconds": 6990,
                            }
                        },
                    },
                ],
                cohorts=["t"],
            )["cohorts"][0]["timing"]

        t_first = running_cohort(5000)
        self.assertEqual(t_first, running_cohort(9000))
        self.assertEqual(900, t_first["wall_seconds"])
        self.assertEqual(2, t_first["wall_unknown"])
        self.assertTrue(t_first["wall_lower_bound"])
        self.assertEqual(220, t_first["human_wait_seconds"])
        self.assertEqual(680, t_first["active_seconds"])
        self.assertIn(
            "r1: interrupted attempt, time measured only to its last observed view", t_first["unknown_reasons"]
        )
        self.assertIn("r2: interrupted attempt, time not measured to its end", t_first["unknown_reasons"])

    def test_reconciled_running_row_counted_once_in_scorecard_and_markdown(self):
        workspace = self.store.root / "attempts/r1/workspace"
        run_dir = workspace / ".autocode/runs/r1"
        checkpoint(run_dir)
        self.store.insert(
            {
                "id": "r1",
                "cohort": "k",
                "case_id": "greeting",
                "verdict": "RUNNING",
                "workspace": str(workspace),
                "run_dir": str(run_dir),
                "execution_kind": "fixture",
                "options": ["--engine", "codex"],
                "spend": spend(1.0, unlabelled=0.4, known=1.4, complete=False),
                "observed_status": "BUILDING",
                "maintainer_impl_loc": 10,
                "agent_impl_loc": 8,
            }
        )
        settled = view("TASK_COMPLETE", cost=cost(2.1, spent=2.1, complete=True))
        with patch.object(TaskRun, "status", return_value=settled):
            for _ in range(2):
                res = self.call("reconcile", "r1")
                self.assertEqual(0, res.returncode, res.stderr)

        sc1 = json.loads(self.call("scorecard", "--cohort", "k").stdout)
        sc2 = json.loads(self.call("scorecard", "--cohort", "k").stdout)
        self.assertEqual(sc1, sc2)
        cohort_k = sc1["cohorts"][0]
        self.assertEqual(1, cohort_k["attempts"])
        self.assertEqual(1, cohort_k["outcomes"]["RUNNING"])
        self.assertEqual(0, cohort_k["verified_deliveries"])
        self.assertEqual(2.1, cohort_k["spend"]["reported_usd"])
        self.assertEqual(0.0, cohort_k["spend"]["unlabelled_usd"])
        self.assertEqual(0, cohort_k["spend"]["unknown_attempts"])
        self.assertEqual(2.1, sc1["cases"][0]["cost_usd"])
        md = self.call("scorecard", "--cohort", "k", "--markdown").stdout
        self.assertIn("- k greeting RUNNING (last seen TASK_COMPLETE)", md)
        self.assertIn("undefined (no verified deliveries)", md)


class ArenaPairedReportTests(ArenaFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        result = self.ingest()
        self.assertEqual(0, result.returncode, result.stderr)

    def _paired_row(self, ident, cohort, case_id, verdict_name, **overrides):
        base = {
            "id": ident,
            "cohort": cohort,
            "case_id": case_id,
            "case_sha256": f"sha-{case_id}",
            "version_sha256": "v1",
            "host": "mac-host",
            "python_version": "3.12.8",
            "arm": "autocode",
            "execution_kind": "live",
            "plan_approval": "benchmark_automation",
            "options": ["--max-iterations=3"],
            "timeout": 3600,
            "oracle_timeout": 120,
            "routes": {
                "builder": {"model": "claude-sonnet-5-5", "provider": "anthropic", "reasoning_effort": "medium"}
            },
            "launches": {"builder": {"models": ["claude-sonnet-5-5"], "efforts": ["medium"]}},
            "cap_usd": 5.0,
            "planning_cap": 20,
            "verdict": verdict_name,
        }
        base.update(overrides)
        return base

    def test_paired_report_metrics_reconciliation_and_order_independence(self):
        b1 = self._paired_row(
            "b1",
            "base",
            "c1",
            "PASS",
            elapsed_seconds=600,
            spend=spend(3.0, known=3.0, complete=True),
            run_counts={"model_calls": 5, "builder_rounds": 2, "report_repairs": 1},
            delivery_timing={"human_wait_seconds": 120, "active_seconds": 480},
        )
        b2 = self._paired_row(
            "b2",
            "base",
            "c2",
            "STOPPED",
            elapsed_seconds=60,
            spend=spend(1.0, known=1.0, complete=True),
            run_counts={"model_calls": 1, "builder_rounds": 0, "report_repairs": 0},
            delivery_timing={"human_wait_seconds": 30, "active_seconds": 30},
        )
        c1 = self._paired_row(
            "c1-id",
            "cand",
            "c1",
            "PASS",
            elapsed_seconds=300,
            spend=spend(2.0, known=2.0, complete=True),
            run_counts={"model_calls": 3, "builder_rounds": 1, "report_repairs": 0},
            delivery_timing={"human_wait_seconds": 60, "active_seconds": 240},
        )
        c2 = self._paired_row(
            "c2-id",
            "cand",
            "c2",
            "RUNNING",
            elapsed_seconds=None,
            spend=spend(0.5, known=0.5, complete=False),
            run_counts=None,
            delivery_timing=None,
        )

        forward = policy.paired([b1, b2], [c1, c2], baseline_name="base", candidate_name="cand")
        reverse = policy.paired([b2, b1], [c2, c1], baseline_name="base", candidate_name="cand")
        self.assertEqual(forward, reverse)
        self.assertTrue(forward["comparable"])
        self.assertEqual([], forward["not_comparable"])

        base_arm = forward["baseline"]
        self.assertEqual(2, base_arm["n"])
        self.assertEqual(1, base_arm["verified_deliveries"])
        self.assertEqual(6, base_arm["provider_calls"])
        self.assertEqual(2, base_arm["builder_rounds"])
        self.assertEqual(1, base_arm["report_repairs"])
        self.assertEqual(660, base_arm["wall_seconds"])
        self.assertEqual(660, base_arm["wall_seconds_per_verified_delivery"])
        self.assertEqual(150, base_arm["human_wait_seconds"])
        self.assertEqual(4.0, base_arm["spend"]["known_usd"])

        cand_arm = forward["candidate"]
        self.assertEqual(2, cand_arm["n"])
        self.assertEqual(1, cand_arm["verified_deliveries"])
        self.assertEqual(3, cand_arm["provider_calls"])
        self.assertEqual(1, cand_arm["provider_calls_unknown"])
        self.assertEqual(1, cand_arm["builder_rounds"])
        self.assertEqual(0, cand_arm["report_repairs"])
        self.assertEqual(300, cand_arm["wall_seconds"])
        self.assertEqual(1, cand_arm["wall_unknown_attempts"])
        self.assertEqual(300, cand_arm["wall_seconds_per_verified_delivery"])
        self.assertTrue(cand_arm["wall_lower_bound"])
        self.assertEqual(60, cand_arm["human_wait_seconds"])
        self.assertEqual(1, cand_arm["human_wait_unknown_attempts"])
        self.assertEqual(2.5, cand_arm["spend"]["known_usd"])
        self.assertEqual(1, cand_arm["spend"]["unknown_attempts"])

        # Reconciling c2 supplies run_counts, spend and unobserved config without inflating wall time.
        c2_reconciled = {
            **c2,
            "routes": "not observed",
            "launches": "not observed",
            "cap_usd": "not observed",
            "run_counts": {"model_calls": 2, "builder_rounds": 1, "report_repairs": 0},
            "reconciliation": {
                "routes": c1["routes"],
                "launches": c1["launches"],
                "cap_usd": 5.0,
                "run_counts": {"model_calls": 6, "builder_rounds": 2, "report_repairs": 1},
                "spend": spend(2.0, known=2.0, complete=True),
                "delivery_timing": {"elapsed_seconds": 5000},
            },
        }
        rec_rep = policy.paired([b1, b2], [c1, c2_reconciled], baseline_name="base", candidate_name="cand")
        self.assertTrue(rec_rep["comparable"])
        self.assertEqual(9, rec_rep["candidate"]["provider_calls"])
        self.assertEqual(3, rec_rep["candidate"]["builder_rounds"])
        self.assertEqual(1, rec_rep["candidate"]["report_repairs"])
        self.assertEqual(0, rec_rep["candidate"]["counts_unknown_attempts"])
        self.assertEqual(4.0, rec_rep["candidate"]["spend"]["known_usd"])
        self.assertEqual(0, rec_rep["candidate"]["spend"]["unknown_attempts"])
        self.assertEqual(300, rec_rep["candidate"]["wall_seconds"])

    def test_paired_report_flags_configuration_differences_and_cli_renders_markdown(self):
        b1 = self._paired_row(
            "b1", "base", "c1", "PASS", elapsed_seconds=600, spend=spend(1.0, known=1.0, complete=True)
        )
        b2 = self._paired_row(
            "b2", "base", "c2", "PASS", elapsed_seconds=300, spend=spend(1.0, known=1.0, complete=True)
        )
        c1 = self._paired_row(
            "c1", "cand", "c1", "PASS", elapsed_seconds=200, spend=spend(1.0, known=1.0, complete=True)
        )
        c2 = self._paired_row(
            "c2", "cand", "c2", "STOPPED", elapsed_seconds=30, spend=spend(1.0, known=1.0, complete=True)
        )

        # Role model mismatch: exits 0, comparable false, no delta or ratio keys anywhere.
        c1_opus = {
            **c1,
            "routes": {"builder": {"model": "claude-opus-5-5", "provider": "anthropic", "reasoning_effort": "medium"}},
        }
        c2_opus = {
            **c2,
            "routes": {"builder": {"model": "claude-opus-5-5", "provider": "anthropic", "reasoning_effort": "medium"}},
        }
        for row in (b1, b2, c1_opus, c2_opus):
            self.store.insert(dict(row))
        res = self.call("paired", "--baseline", "base", "--candidate", "cand")
        self.assertEqual(0, res.returncode, res.stderr)
        payload = json.loads(res.stdout)
        self.assertFalse(payload["comparable"])
        self.assertIn(
            "Not comparable: role models differ (builder: claude-sonnet-5-5 vs claude-opus-5-5)",
            payload["not_comparable"],
        )
        for k in _collect_keys(payload):
            self.assertNotIn("delta", k)
            self.assertNotIn("ratio", k)

        out_md = self.root / "PAIRED.md"
        md_res = self.call("paired", "--baseline", "base", "--candidate", "cand", "--markdown", "--out", str(out_md))
        self.assertEqual(0, md_res.returncode, md_res.stderr)
        self.assertTrue(out_md.is_file())
        self.assertIn(
            "Not comparable: role models differ (builder: claude-sonnet-5-5 vs claude-opus-5-5)", md_res.stdout
        )
        self.assertIn("| baseline | base | 2 | 2 |", md_res.stdout)
        self.assertIn("| candidate | cand | 2 | 1 |", md_res.stdout)

        # Tasks, host, toolchain, provider, effort, limits, and unobserved config mismatches.
        checks = (
            ([b1, b2], [c1], "Not comparable: tasks differ (baseline only: c2)"),
            ([b1, b2], [{**c1, "case_sha256": "other"}, c2], "Not comparable: tasks differ (c1: case content differs)"),
            (
                [b1, b2],
                [{**c1, "host": "linux-box"}, {**c2, "host": "linux-box"}],
                "Not comparable: host differs (mac-host vs linux-box)",
            ),
            (
                [b1, b2],
                [{**c1, "python_version": "3.11.0"}, {**c2, "python_version": "3.11.0"}],
                "Not comparable: toolchain differs (python: 3.12.8 vs 3.11.0)",
            ),
            (
                [b1, b2],
                [
                    {
                        **c1,
                        "routes": {
                            "builder": {
                                "model": "claude-sonnet-5-5",
                                "provider": "openrouter",
                                "reasoning_effort": "medium",
                            }
                        },
                    },
                    {
                        **c2,
                        "routes": {
                            "builder": {
                                "model": "claude-sonnet-5-5",
                                "provider": "openrouter",
                                "reasoning_effort": "medium",
                            }
                        },
                    },
                ],
                "Not comparable: providers differ (builder: anthropic vs openrouter)",
            ),
            (
                [b1, b2],
                [
                    {
                        **c1,
                        "routes": {
                            "builder": {
                                "model": "claude-sonnet-5-5",
                                "provider": "anthropic",
                                "reasoning_effort": "high",
                            }
                        },
                    },
                    {
                        **c2,
                        "routes": {
                            "builder": {
                                "model": "claude-sonnet-5-5",
                                "provider": "anthropic",
                                "reasoning_effort": "high",
                            }
                        },
                    },
                ],
                "Not comparable: efforts differ (builder: medium vs high)",
            ),
            (
                [b1, b2],
                [{**c1, "cap_usd": 10.0}, c2],
                "Not comparable: limits differ (max_cost_usd: 5.0 vs 10.0 on c1)",
            ),
            (
                [b1, b2],
                [{**c1, "timeout": 1800}, {**c2, "timeout": 1800}],
                "Not comparable: limits differ (timeout: 3600 vs 1800)",
            ),
            (
                [b1, b2],
                [{**c1, "routes": "not observed", "launches": "not observed", "cap_usd": "not observed"}, c2],
                "Not comparable: configuration not observed (candidate: routes, launches, max_cost_usd on 1 of 2 attempts)",
            ),
        )
        for left, right, expected in checks:
            with self.subTest(expected=expected):
                rep = policy.paired(left, right)
                self.assertFalse(rep["comparable"])
                self.assertIn(expected, rep["not_comparable"])


class RealRepoSweepSpendTests(unittest.TestCase):
    def test_sweep_reads_arena_row_spend_and_preserves_reliability_table_contract(self):
        sweep = _load_sweep_module()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            # Pre-create prepared case marker so run_arena skips arena/prepare.py.
            case_id = "boltons-indexedset-update"
            (sweep.arena_store(out, case_id) / "cases" / case_id).mkdir(parents=True)
            spec = sweep.SETS["starter"][case_id]

            # 1) Timeout/error row with partial retained spend and no status.json.
            ws1 = out / "ws1/workspace"
            ws1.mkdir(parents=True)
            timeout_row = {
                "verdict": "ERROR",
                "runner_status": "BUILDING",
                "checks": [],
                "elapsed_seconds": 3600.0,
                "estimated_usd": 6.42,
                "spend": spend(6.42, known=6.42, complete=False),
                "delivery_timing": {"human_wait_seconds": 15, "active_seconds": 3585},
                "workspace": str(ws1),
            }
            seen_argv = []

            def fake_run(argv, **kwargs):
                seen_argv.append(argv)
                return SimpleNamespace(returncode=1, stdout=json.dumps(timeout_row), stderr="")

            with patch.object(sweep.subprocess, "run", side_effect=fake_run):
                rec1 = sweep.run_arena(out, case_id, spec, "c1", 3600)
            self.assertIn("--i-authorize-live-model-spend", seen_argv[0])
            self.assertEqual(6.42, rec1["spent_usd"])
            self.assertEqual(6.42, rec1["reported_usd"])
            self.assertIsNone(rec1["estimated_usd"])
            self.assertEqual("partial", rec1["spend_label"])
            self.assertEqual({"human_wait_seconds": 15, "active_seconds": 3585}, rec1["delivery_timing"])

            row1_sum = sweep.summarize([rec1], date="2026-12-04", master="abc1234")
            self.assertIn(
                "known spend $6.42 (1 partial): reported $6.42, estimated $0, unlabelled $0", row1_sum["note"]
            )
            self.assertEqual(6.42, row1_sum["case_costs"][0]["reported_usd"])
            self.assertIsNone(row1_sum["case_costs"][0]["estimated_usd"])

            # 2) Arena row spend wins over a stale status.json.
            ws2 = out / "ws2/workspace"
            ws2.mkdir(parents=True)
            (ws2.parent / "status.json").write_text(json.dumps({"cost": {"spent_usd": 9.99, "complete": True}}))
            pass_row = {
                "verdict": "PASS",
                "runner_status": "TASK_COMPLETE",
                "checks": [{"name": "t", "ok": True}],
                "elapsed_seconds": 600.0,
                "spend": spend(1.0, estimated=0.5, known=1.5, complete=True),
                "workspace": str(ws2),
            }
            with patch.object(
                sweep.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=json.dumps(pass_row), stderr=""),
            ):
                rec2 = sweep.run_arena(out, case_id, spec, "c1", 3600)
            self.assertEqual(1.5, rec2["spent_usd"])
            self.assertEqual(1.0, rec2["reported_usd"])
            self.assertEqual(0.5, rec2["estimated_usd"])
            self.assertEqual("complete", rec2["spend_label"])

            # 3) Legacy record + status.json fallback + missing spend record, checked by reliability_table.
            rec_legacy = {"case": case_id, "verdict": "PASS", "oracle": "1/1", "minutes": 10.0, "spent_usd": 2.4}
            ws3 = out / "ws3/workspace"
            ws3.mkdir(parents=True)
            (ws3.parent / "status.json").write_text(
                json.dumps({"cost": {"reported_usd": 0.7, "estimated_usd": 0.1, "spent_usd": 0.8, "complete": True}})
            )
            fallback_row = {
                "verdict": "PASS",
                "runner_status": "TASK_COMPLETE",
                "checks": [],
                "elapsed_seconds": 60.0,
                "workspace": str(ws3),
            }
            with patch.object(
                sweep.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=json.dumps(fallback_row), stderr=""),
            ):
                rec3 = sweep.run_arena(out, case_id, spec, "c1", 3600)
            ws4 = out / "ws4/workspace"
            ws4.mkdir(parents=True)
            missing_row = {
                "verdict": "ERROR",
                "runner_status": None,
                "checks": [],
                "elapsed_seconds": 30.0,
                "workspace": str(ws4),
            }
            with patch.object(
                sweep.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=1, stdout=json.dumps(missing_row), stderr=""),
            ):
                rec4 = sweep.run_arena(out, case_id, spec, "c1", 3600)
            self.assertIsNone(rec4["spent_usd"])
            self.assertEqual("missing", rec4["spend_label"])

            combined = sweep.summarize([rec2, rec_legacy, rec3, rec4], date="2026-12-04", master="abc1234")
            self.assertIn(
                "known spend $4.70 (some unknown): reported $1.70, estimated $0.60, unlabelled $2.40",
                combined["note"],
            )
            sweeps_json = out / "sweeps.json"
            sweeps_json.write_text(json.dumps([combined]))
            loaded = reliability_table.load_rows(sweeps_json)
            self.assertIn("abc1234", reliability_table.markdown(loaded))

            # Missing record alone never turns unknown into $0.
            only_missing = sweep.summarize([rec4], date="2026-12-04", master="abc1234")
            self.assertIn("known spend unknown (some unknown)", only_missing["note"])
            self.assertNotIn("$0", only_missing["note"])
