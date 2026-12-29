"""Arena oracle controls, public CLI attempts and conservative comparison gates."""

import contextlib
import datetime
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_arena as arena
import autocode_arena_policy as policy
import autocode_failure_attribution as attribution
from autocode_arena_store import ArenaError, Store, write_json
from autocode_taskrun import TaskRun, TaskRunError

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools/autocode_arena.py"
ORACLE = """import json, subprocess, sys
from pathlib import Path
p = Path(sys.argv[1]) / "greet.py"
ok = False
if p.is_file():
    r = subprocess.run([sys.executable, "-B", str(p), "World"], capture_output=True, text=True)
    ok = r.returncode == 0 and r.stdout == "Hello, World\\n"
print(json.dumps({"checks": [{"name": "greeting", "ok": ok}]}))
"""


class StoreConnectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.connections = []
        self.connection_factory = sqlite3.Connection
        self.authorizer = None
        self.real_connect = sqlite3.connect

        def connect(*args, **kwargs):
            kwargs.setdefault("factory", self.connection_factory)
            db = self.real_connect(*args, **kwargs)
            self.connections.append(db)
            self.addCleanup(db.close)
            if self.authorizer is not None:
                db.set_authorizer(self.authorizer)
            return db

        patcher = patch("autocode_arena_store.sqlite3.connect", side_effect=connect)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_connection_closed(self):
        with self.assertRaises(sqlite3.ProgrammingError):
            self.connections[-1].execute("SELECT 1")

    def test_each_store_operation_closes_its_connection_and_preserves_rows(self):
        store = Store(self.root / "arena")
        store.initialize()
        self.assert_connection_closed()
        running = {"id": "one", "cohort": "current", "verdict": "RUNNING"}
        store.insert(running)
        self.assert_connection_closed()
        finished = {**running, "verdict": "PASS"}
        store.finish(finished)
        self.assert_connection_closed()
        self.assertEqual([{**finished, "failure_attribution": attribution.unknown()}], store.rows("current"))
        self.assert_connection_closed()
        self.assertEqual([], store.rows("other"))
        self.assert_connection_closed()

    def test_failed_writes_close_and_roll_back_the_real_database(self):
        store = Store(self.root / "arena")
        store.initialize()
        running = {"id": "one", "cohort": "current", "verdict": "RUNNING"}
        store.insert(running)

        class FailAfterWrite(sqlite3.Connection):
            def execute(self, statement, parameters=()):
                cursor = super().execute(statement, parameters)
                if statement.startswith(("INSERT", "UPDATE")):
                    raise RuntimeError("injected failure after the SQLite write")
                return cursor

        self.connection_factory = FailAfterWrite
        for operation in (
            lambda: store.insert({"id": "two", "cohort": "current", "verdict": "RUNNING"}),
            lambda: store.finish({**running, "verdict": "PASS"}),
        ):
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(RuntimeError, "after the SQLite write"):
                    operation()
                self.assert_connection_closed()
                self.assertEqual([{**running, "failure_attribution": attribution.unknown()}], store.rows())
                self.assert_connection_closed()

    def test_schema_and_payload_errors_close_their_connections(self):
        self.authorizer = lambda action, *args: (
            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_TABLE else sqlite3.SQLITE_OK
        )
        with self.assertRaises(sqlite3.DatabaseError):
            Store(self.root / "denied-schema").initialize()
        self.assert_connection_closed()
        self.authorizer = None
        store = Store(self.root / "invalid-payload")
        store.initialize()
        with contextlib.closing(self.real_connect(store.database)) as db, db:
            db.execute("INSERT INTO attempts VALUES (?, ?)", ("bad", "not-json"))
        with self.assertRaises(json.JSONDecodeError):
            store.rows()
        self.assert_connection_closed()


class ArenaCommandFixture:
    def call(self, *args):
        # Exercise parsing, controls and persistence with a deterministic oracle
        # transport. The shared birth-identity supervisor has its own tests;
        # it needs a procfs view matching child PIDs, unavailable in some hosts.
        def oracle(command, cwd, timeout):
            p = subprocess.run(command, cwd=cwd, timeout=timeout, capture_output=True, text=True)
            return p.returncode, p.stdout, p.stderr

        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(arena, "run_oracle", side_effect=oracle),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                code = arena.main(["--arena", str(self.store.root), *args])
            except SystemExit as error:
                code = error.code
        return SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue())


class ArenaFixture(ArenaCommandFixture):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        arena.git(self.repo, "init", "-q")
        arena.git(
            self.repo,
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "base",
        )
        self.base = arena.git(self.repo, "rev-parse", "HEAD")
        self.reference = self.root / "reference"
        self.reference.mkdir()
        (self.reference / "greet.py").write_text("import sys\nprint('Hello, ' + sys.argv[1])\n")
        self.oracle = self.root / "oracle.py"
        self.oracle.write_text(ORACLE)
        self.issue = self.root / "issue.json"
        write_json(
            self.issue,
            {
                "title": "Greeting CLI",
                "body": "Build a deterministic greeting CLI named greet.py. It prints 'Hello, NAME' for one nonempty name "
                "argument and exits 0. Any other argument count prints a usage line to stderr and exits 2. "
                "Deliver greet.py, test_greet.py with regression tests, and a short README.md. Python standard library only.",
            },
        )
        self.store = Store(self.root / "arena")
        self.store.initialize()

    def ingest(self, ident="greeting", split="development", oracle=None, *extra):
        return self.call(
            "ingest",
            ident,
            "--repository",
            str(self.repo),
            "--base",
            self.base,
            "--issue",
            "acme/demo#7",
            "--issue-file",
            str(self.issue),
            "--oracle",
            str(oracle or self.oracle),
            "--reference",
            str(self.reference),
            "--check",
            "greeting",
            "--split",
            split,
            *extra,
        )


def public_view(status, **fields):
    return {"status": status, "needs": None, "done": status == "TASK_COMPLETE", **fields}


def saved_run(run_dir):
    """A run directory holding its first checkpoint, which public run discovery lists."""
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "state.json").write_text("{}\n")  # Owned fixture marker, not private state inspection.
    return run_dir


class FrozenClock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.datetime(2026, 12, 3, 4, 5, 6, tzinfo=tz)


class ObservationUnitTests(unittest.TestCase):
    """What Arena keeps from one public status view and from one external-agent turn, without a child process."""

    def test_observation_keeps_routes_launches_caps_and_its_read_time(self):
        routes = {"builder": {"model": "claude-sonnet-5-5", "provider": "anthropic", "reasoning_effort": "medium"}}
        attempts = [
            "not an accounting row",
            {"stage": 7, "model": "unnamed-stage"},
            {"stage": "regression_proof", "runner_owned": True, "model": "runner"},
            {"stage": "draft_plan"},
            {"stage": "builder", "model": "claude-haiku-4-5", "reasoning_effort": "medium"},
            {"stage": "builder", "model": "claude-sonnet-5-5", "reasoning_effort": "medium"},
            {"stage": "builder", "model": "claude-sonnet-5-5", "reasoning_effort": "high"},
        ]
        view = public_view(
            "BUILDING",
            cost={"reported_usd": 1.0, "estimated_usd": 0.25, "spent_usd": 1.25, "complete": False, "cap_usd": 5.0},
            usage={"accounting": {"attempts": attempts}},
            routes=routes,
            planning_calls={"used": 3, "cap": 20},
            delivery_timing={"human_wait_seconds": 7, "complete": False},
        )
        with patch.object(arena, "datetime", SimpleNamespace(datetime=FrozenClock, UTC=datetime.UTC)):
            seen = arena.observation(view, "status")
        self.assertEqual(
            {
                "spend": {
                    "reported_usd": 1.0,
                    "estimated_usd": 0.25,
                    "unlabelled_usd": None,
                    "known_usd": 1.25,
                    "complete": False,
                },
                "estimated_usd": 1.25,
                "usage": view["usage"],
                "run_counts": {"model_calls": 5, "builder_rounds": 3, "report_repairs": 0},
                "delivery_timing": view["delivery_timing"],
                "intervention_seconds": 7,
                "routes": routes,
                "launches": {
                    "draft_plan": {"models": [], "efforts": []},
                    "builder": {"models": ["claude-haiku-4-5", "claude-sonnet-5-5"], "efforts": ["medium", "high"]},
                },
                "cap_usd": 5.0,
                "planning_cap": 20,
                "observed_status": "BUILDING",
                "observed_from": "status",
                "observed_at": "2026-12-03T04:05:06+00:00",
            },
            seen,
        )

        # An observed absent cap is null; a setting the view never shows stays unobserved.
        sparse = arena.observation(
            {"status": None, "routes": ["builder"], "planning_calls": {"used": 1}, "cost": {"cap_usd": None}},
            "reconcile",
        )
        self.assertIsNone(sparse["routes"])
        self.assertIsNone(sparse["launches"])
        self.assertIsNone(sparse["cap_usd"])
        self.assertEqual("runner default", sparse["planning_cap"])
        self.assertIsNone(sparse["observed_status"])
        self.assertIsNone(sparse["intervention_seconds"])
        self.assertIsNone(sparse["spend"]["known_usd"])
        self.assertIsNone(sparse["estimated_usd"])
        unseen = arena.observation({"status": "BUILDING", "planning_calls": {"cap": None}}, "error_reread")
        self.assertEqual("not observed", unseen["cap_usd"])
        self.assertIsNone(unseen["planning_cap"])
        self.assertEqual({"model_calls": None, "builder_rounds": None, "report_repairs": None}, unseen["run_counts"])
        # Only a measured number of seconds is a human wait; anything else stays unknown.
        for timing in ({"human_wait_seconds": True}, {"human_wait_seconds": "12"}, {"human_wait_seconds": None}, "12"):
            with self.subTest(delivery_timing=timing):
                waited = arena.observation({"status": "BUILDING", "delivery_timing": timing}, "status")
                self.assertIsNone(waited["intervention_seconds"])
                self.assertEqual(timing, waited["delivery_timing"])
        self.assertEqual(
            0.5, arena.observation({"delivery_timing": {"human_wait_seconds": 0.5}}, "status")["intervention_seconds"]
        )

    def agent_turn(self, *events, model=None):
        stdout = "\n".join(json.dumps(event) for event in events)
        reply = subprocess.CompletedProcess(["agent", "task"], 0, stdout, "")
        with patch.object(arena.subprocess, "run", return_value=reply) as run:
            status, usage, turn = arena._run_external_agent(
                Path("unused-workspace"), "task", agent_cmd="agent", agent_model=model, timeout=5
            )
        run.assert_called_once()
        self.assertEqual("COMPLETE", status)
        return usage, turn

    def test_external_agent_turn_keeps_its_price_basis(self):
        def turn(*, reported=None, estimated=None, unlabelled=None, complete):
            return {"reported": reported, "estimated": estimated, "unlabelled": unlabelled, "complete": complete}

        tokens = {"model": "m-test", "input_tokens": 200000, "output_tokens": 50000}
        with patch.object(policy, "_load_prices", return_value={"m-test": {"input": 1.0, "output": 4.0}}):
            # A price inside the reply's own usage object is still the price the agent reported.
            _, nested = self.agent_turn({"result": "done", "usage": {"total_cost_usd": 0.3, "input_tokens": 9}})
            self.assertEqual(turn(reported=0.3, complete=True), nested)
            # A reported zero is no price: the price table estimates the tokens the reply names.
            _, zero = self.agent_turn({"total_cost_usd": 0, "usage": tokens})
            self.assertEqual(turn(estimated=0.4, complete=True), zero)

            # OpenCode steps that name tokens but no cost are estimated from the price table.
            usage, estimated = self.agent_turn(
                {"type": "step_finish", "part": {"tokens": {"input": 150000, "output": 20000}}},
                {"type": "step_finish", "part": {"cost": 0, "tokens": {"input": 50000, "output": 30000}}},
                model="m-test",
            )
            self.assertEqual(turn(estimated=0.4, complete=True), estimated)
            self.assertEqual(0.4, usage["spent_usd"])
            self.assertEqual("m-test", usage["model"])

            usage, missing = self.agent_turn(
                {"type": "step_finish", "part": {"cost": 0, "tokens": {"input": 500, "output": 100}}},
                model="m-unpriced",
            )
            self.assertEqual(turn(complete=False), missing)
            self.assertNotIn("spent_usd", usage)

        priced = {"type": "step_finish", "part": {"cost": 0.3, "tokens": {"input": 1000, "output": 200}}}
        for chargeable in (
            {"input": 1},
            {"output": 1},
            {"reasoning": 1},
            {"cache": {"read": 1}},
            {"cache": {"write": 1}},
        ):
            with self.subTest(tokens=chargeable), patch.object(policy, "_load_prices", return_value={}):
                usage, partial = self.agent_turn(
                    priced, {"type": "step_finish", "part": {"cost": 0, "tokens": chargeable}}, model="m-unpriced"
                )
                # One token used without a price makes the reported amount a lower bound.
                self.assertEqual(turn(reported=0.3, complete=False), partial)
                self.assertEqual(0.3, usage["spent_usd"])

    def test_attempt_environment_installs_the_fixture_provider_once(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "fixture"
            directory.mkdir()
            env = arena._attempt_environment(directory, True, ROOT)
            bindir = directory / "bin"
            self.assertEqual(str(directory / "registry"), env["AUTOCODE_HOME"])
            self.assertEqual("1", env["PYTHONDONTWRITEBYTECODE"])
            self.assertEqual(f"{bindir}{os.pathsep}{os.environ['PATH']}", env["PATH"])
            self.assertEqual((ROOT / "tools/live_fixture_provider.py").read_bytes(), (bindir / "codex").read_bytes())
            self.assertTrue(os.access(bindir / "codex", os.X_OK))
            # A later reconcile of the same attempt reuses the provider it installed.
            self.assertEqual(env, arena._attempt_environment(directory, True, ROOT))

            plain = Path(temp) / "plain"
            plain.mkdir()
            self.assertEqual(
                {"AUTOCODE_HOME": str(plain / "registry"), "PYTHONDONTWRITEBYTECODE": "1"},
                arena._attempt_environment(plain, False, ROOT),
            )
            self.assertFalse((plain / "bin").exists())

    def test_only_a_completed_parser_refusal_of_new_run_dir_is_retried(self):
        refusal = "autocode.py: error: unrecognized arguments: --new-run-dir"

        def completed(code, stderr):
            return subprocess.CompletedProcess(["autocode"], code, "", stderr)

        self.assertTrue(arena._legacy_start_refusal(TaskRunError("refused", completed(2, refusal))))
        for error in (
            TaskRunError("another exit", completed(1, refusal)),
            TaskRunError("another flag", completed(2, refusal.replace("--new-run-dir", "--bogus"))),
            TaskRunError("no stderr", completed(2, None)),
            TaskRunError("a run was saved", completed(2, refusal), run_dir=Path("saved")),
            TaskRunError("partial output", completed(2, refusal), partial_output=("", refusal)),
            TaskRunError("timed out", partial_output=("", refusal)),
        ):
            with self.subTest(error=str(error)):
                self.assertFalse(arena._legacy_start_refusal(error))

    def test_progress_and_reconcile_touch_only_a_running_attempt(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "arena")
            store.initialize()
            running = {"id": "r1", "cohort": "c", "verdict": "RUNNING"}
            store.insert(running)
            store.insert({"id": "f1", "cohort": "c", "verdict": "RUNNING"})
            store.finish({"id": "f1", "cohort": "c", "verdict": "ERROR"})
            self.assertNotIn("reconciliation", store.rows()[0])

            store.progress({**running, "spend": {"known_usd": 0.4}})
            store.progress({"id": "f1", "cohort": "c", "verdict": "RUNNING", "spend": {"known_usd": 9.9}})
            store.progress({"id": "unknown", "cohort": "c", "verdict": "RUNNING"})
            rows = {row["id"]: row for row in store.rows()}
            self.assertEqual({"r1", "f1"}, set(rows))
            self.assertEqual({"known_usd": 0.4}, rows["r1"]["spend"])
            self.assertEqual("ERROR", rows["f1"]["verdict"])
            self.assertNotIn("spend", rows["f1"])

            for record in ({"spend": {"known_usd": 1.6}}, {"spend": {"known_usd": 2.1}}):
                store.reconcile("r1", record)
            rows = {row["id"]: row for row in store.rows()}
            self.assertEqual({"spend": {"known_usd": 2.1}}, rows["r1"]["reconciliation"])
            self.assertEqual("RUNNING", rows["r1"]["verdict"])
            self.assertNotIn("reconciliation", rows["f1"])
            with self.assertRaisesRegex(ArenaError, "no attempt unknown"):
                store.reconcile("unknown", {"spend": None})

            # The verdict a progress or reconcile write checks is read under SQLite's write lock.
            with store._write_lock(), contextlib.closing(sqlite3.connect(store.database, timeout=0)) as other:
                with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                    other.execute("UPDATE attempts SET payload=payload")

    def test_view_spend_keeps_each_part_and_says_what_is_known(self):
        def spend(reported=None, estimated=None, unlabelled=None, *, known, complete=False):
            return {
                "reported_usd": reported,
                "estimated_usd": estimated,
                "unlabelled_usd": unlabelled,
                "known_usd": known,
                "complete": complete,
            }

        examples = (
            (
                {"reported_usd": 1.0, "spent_usd": 1.0, "running_usd": 0.4, "complete": False},
                spend(1.0, unlabelled=0.4, known=1.4),
                "$1.40 known (reported $1.00, unlabelled $0.40), partial",
            ),
            (
                {"reported_usd": 1.4, "spent_usd": 1.4, "complete": True},
                spend(1.4, known=1.4, complete=True),
                "$1.40 reported, complete",
            ),
            (
                {"reported_usd": 1.0, "inherited_usd": 0.3, "spent_usd": 1.3, "complete": True},
                spend(1.0, unlabelled=0.3, known=1.3, complete=True),
                "$1.30 known (reported $1.00, unlabelled $0.30), complete",
            ),
            (
                {"estimated_usd": 1.5, "spent_usd": 1.5, "complete": True},
                spend(estimated=1.5, known=1.5, complete=True),
                "$1.50 known (estimated $1.50), complete",
            ),
            # An unpriced first stage still running: 0.0 spent is no measured zero.
            ({"spent_usd": 0.0, "complete": False}, spend(known=None), "spend unknown, partial"),
            ({"reported_usd": 0.0, "spent_usd": 0.0, "complete": True}, spend(0.0, known=0.0, complete=True), None),
            ({"running_usd": 0.4}, spend(unlabelled=0.4, known=0.4), "$0.40 known (unlabelled $0.40), partial"),
            ({"spent_usd": 2.0, "complete": True}, spend(known=2.0, complete=True), "$2.00 known, complete"),
            ({"complete": True}, spend(known=None, complete=True), "spend unknown, complete"),
            ({"reported_usd": True, "spent_usd": "1.0"}, spend(known=None), None),
            (None, spend(known=None), None),
        )
        for cost, expected, summary in examples:
            with self.subTest(cost=cost):
                self.assertEqual(expected, arena.view_spend(cost))
                if summary is not None:
                    self.assertEqual(summary, arena.spend_summary(expected))
        self.assertEqual("$0 reported, complete", arena.spend_summary(spend(0.0, known=0.0, complete=True)))

    def test_run_counts_and_attempt_spend(self):
        attempts = [
            {"stage": "builder"},
            "not an accounting row",
            {"stage": "report_repair", "original_stage": "builder"},
            {"stage": "builder", "original_stage": "builder"},
            {"stage": "builder", "original_stage": "tester"},
            {"stage": "regression_proof", "runner_owned": True},
        ]
        self.assertEqual(
            {"model_calls": 4, "builder_rounds": 2, "report_repairs": 2},
            arena.run_counts({"accounting": {"attempts": attempts}}),
        )
        self.assertEqual(
            {"model_calls": 0, "builder_rounds": 0, "report_repairs": 0},
            arena.run_counts({"accounting": {"attempts": []}}),
        )
        unknown = {"model_calls": None, "builder_rounds": None, "report_repairs": None}
        for usage in (None, {}, {"accounting": {}}, {"accounting": {"attempts": "x"}}):
            with self.subTest(usage=usage):
                self.assertEqual(unknown, arena.run_counts(usage))

        def turn(*, reported=None, estimated=None, unlabelled=None, complete=True):
            return {"reported": reported, "estimated": estimated, "unlabelled": unlabelled, "complete": complete}

        def spend(reported=None, estimated=None, unlabelled=None, *, known, complete):
            return {
                "reported_usd": reported,
                "estimated_usd": estimated,
                "unlabelled_usd": unlabelled,
                "known_usd": known,
                "complete": complete,
            }

        first = turn(reported=0.5)
        examples = (
            (([first], False), spend(0.5, known=0.5, complete=True)),
            (([first], True), spend(0.5, known=0.5, complete=False)),
            (([first, turn(estimated=0.4)], False), spend(0.5, 0.4, known=0.9, complete=True)),
            (([first, turn(complete=False)], False), spend(0.5, known=0.5, complete=False)),
            (([turn(unlabelled=0.7)], False), spend(unlabelled=0.7, known=0.7, complete=True)),
            (([], False), spend(known=None, complete=False)),
        )
        for (turns, pending), expected in examples:
            with self.subTest(turns=turns, pending=pending):
                self.assertEqual(expected, arena.attempt_spend(turns, pending=pending))

    def test_driver_hands_every_view_to_observe_in_call_order(self):
        approve = public_view("AWAITING_GOAL_APPROVAL", needs={"kind": "approve_plan", "token": "plan-tok"})
        approved = public_view("BUILDING", needs={"kind": "continue"})
        question = public_view(
            "NEEDS_INPUT", needs={"kind": "answer", "questions": [{"id": "q-edge", "proposed_default": "Yes"}]}
        )
        done = public_view("TASK_COMPLETE", delivery_timing={"human_wait_seconds": 42, "complete": True})
        calls = []

        class Script:
            def __init__(self, run_dir, *views):
                self.run_dir = run_dir
                self.views = list(views)

            def advance_until_input(self):
                return self.views.pop(0)

            def show_goal(self):
                return "Displayed benchmark plan"

            def approve_plan(self, token):
                calls.append(("approve_plan", token))
                return approved

            def answer_many(self, picked, resolver_token=None):
                calls.append(("answer_many", picked))
                return None  # Not a view: nothing to observe.

        args = SimpleNamespace(approve_benchmark_plans=True)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            observed = []
            result = arena._drive_autocode_run(
                Script(directory, approve, question, done),
                args,
                directory,
                {},
                observe=lambda view, source: observed.append((source, view["status"])),
            )
            self.assertEqual((done, 1, 42, "requirements"), result)
            self.assertEqual(
                [
                    ("advance_until_input", "AWAITING_GOAL_APPROVAL"),
                    ("approve_plan", "BUILDING"),
                    ("advance_until_input", "NEEDS_INPUT"),
                    ("advance_until_input", "TASK_COMPLETE"),
                ],
                observed,
            )
            self.assertEqual([("approve_plan", "plan-tok"), ("answer_many", {"q-edge": "Yes"})], calls)
            # Without an observer the run is driven the same way; an unmeasured wait stays unknown.
            unmeasured = public_view("TASK_COMPLETE")
            self.assertEqual(
                (unmeasured, 0, None, None),
                arena._drive_autocode_run(Script(directory, unmeasured), args, directory, {}),
            )


class InterruptedAttemptTests(ArenaFixture, unittest.TestCase):
    """Run destinations, the error re-read and reconcile's run discovery through the public CLI."""

    def setUp(self):
        super().setUp()
        result = self.ingest()
        self.assertEqual(0, result.returncode, result.stderr)

    def run_greeting(self, cohort, script):
        with patch.object(arena, "TaskRun", script):
            return self.call("run", "greeting", "--cohort", cohort, "--fixture")

    def running_attempt(self, ident, *, run_name=None, options=("--engine", "codex")):
        workspace = self.store.root / "attempts" / ident / "workspace"
        workspace.mkdir(parents=True)
        row = {
            "id": ident,
            "cohort": ident,
            "verdict": "RUNNING",
            "workspace": str(workspace),
            "case_id": "greeting",
            "case_sha256": self.store.case("greeting")["sha256"],
            "version_sha256": ident,
            "execution_kind": "fixture",
            "options": list(options),
            "plan_approval": "benchmark_automation",
        }
        if run_name:
            row["run_dir"] = str(workspace / ".autocode/runs" / run_name)
        self.store.insert(row)
        return row

    def test_error_rereads_the_held_named_or_only_saved_run_once(self):
        reread = public_view("BUILDING", cost={"reported_usd": 0.9, "spent_usd": 0.9, "complete": False})
        reads = []

        class Recorded(TaskRun):
            def status(self):
                reads.append((self.run_dir, self.timeout, self.cwd))
                return reread

        class BrokenAdvance(Recorded):
            @classmethod
            def start(cls, workspace, brief, *, run_dir=None, **kwargs):
                return cls(workspace, saved_run(run_dir))

            def advance_until_input(self):
                raise OSError("disk full")

        class LostStart(Recorded):
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                saved_run(Path(workspace) / ".autocode/runs/legacy")
                raise TaskRunError("start did not finish")

        class EmptyStart(Recorded):
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                raise OSError("no space left")

        class NamedStart(Recorded):
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                # Discovery alone cannot choose between two saved runs; the failed start names its own.
                saved_run(Path(workspace) / ".autocode/runs/other")
                named = saved_run(Path(workspace) / ".autocode/runs/named")
                raise TaskRunError("start did not finish within 60 s", run_dir=named)

        spend = {
            "reported_usd": 0.9,
            "estimated_usd": None,
            "unlabelled_usd": None,
            "known_usd": 0.9,
            "complete": False,
        }
        scripts = (("held", BrokenAdvance), ("lost", LostStart), ("empty", EmptyStart), ("named", NamedStart))
        for cohort, script in scripts:
            with self.subTest(cohort=cohort):
                reads.clear()
                result = self.run_greeting(cohort, script)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                row = json.loads(result.stdout)
                self.assertEqual(row, self.store.rows(cohort)[0])
                self.assertEqual("ERROR", row["verdict"])
                runs = Path(row["workspace"]) / ".autocode/runs"
                if cohort == "empty":
                    # Nothing was saved: no read, and the row keeps the destination Arena reserved.
                    self.assertEqual([], reads)
                    self.assertEqual(str(runs / f"arena-{row['id']}"), row["run_dir"])
                    self.assertNotIn("observed_from", row)
                    self.assertIsNone(row["spend"])
                    continue
                if cohort == "held":
                    # The run Arena holds is read with its own handle.
                    self.assertEqual("disk full", row["error"])
                    self.assertEqual([(runs / f"arena-{row['id']}", None, None)], reads)
                elif cohort == "named":
                    # The run the failed start names is read with the attempt's runner.
                    self.assertEqual([(runs / "named", 60, ROOT)], reads)
                else:
                    # The one run public discovery lists is read with the attempt's runner.
                    self.assertEqual([(runs / "legacy", 60, ROOT)], reads)
                self.assertEqual(str(reads[0][0]), row["run_dir"])
                self.assertEqual("error_reread", row["observed_from"])
                self.assertEqual("BUILDING", row["observed_status"])
                self.assertEqual("BUILDING", row["runner_status"])
                self.assertEqual(spend, row["spend"])

    def test_a_run_started_elsewhere_is_stored_before_the_driver_is_killed(self):
        starts = []

        class LegacyKilled(TaskRun):
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                starts.append(kwargs)
                return cls(workspace, saved_run(Path(workspace) / ".autocode/runs/legacy"))

            def advance_until_input(self):
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.run_greeting("legacy-killed", LegacyKilled)
        (row,) = self.store.rows("legacy-killed")
        self.assertEqual("RUNNING", row["verdict"])
        self.assertEqual(str(Path(row["workspace"]) / ".autocode/runs/legacy"), row["run_dir"])
        (kwargs,) = starts
        directory = self.store.root / "attempts" / row["id"]
        self.assertEqual(Path(row["workspace"]) / ".autocode/runs" / f"arena-{row['id']}", kwargs["run_dir"])
        self.assertEqual((sys.executable, str(ROOT / "tools/autocode.py")), kwargs["command"])
        self.assertEqual(tuple(row["options"]), kwargs["options"])
        self.assertEqual((), kwargs["start_options"])
        self.assertEqual(1200, kwargs["timeout"])
        self.assertEqual(ROOT, kwargs["cwd"])
        self.assertEqual(str(directory / "registry"), kwargs["env"]["AUTOCODE_HOME"])
        self.assertTrue(kwargs["env"]["PATH"].startswith(f"{directory / 'bin'}{os.pathsep}"))

    def test_each_view_is_stored_before_the_run_acts_on_it(self):
        store = self.store
        seen = []

        def cost(amount):
            return {"reported_usd": amount, "spent_usd": amount, "complete": False}

        class Watched(TaskRun):
            @classmethod
            def start(cls, workspace, brief, *, run_dir=None, **kwargs):
                return cls(workspace, saved_run(run_dir))

            def status(self):
                return public_view("BUILDING", cost=cost(0.2), delivery_timing={"human_wait_seconds": 3})

            def advance_until_input(self):
                if getattr(self, "approved", False):
                    seen.append(store.rows("watched")[0])
                    raise KeyboardInterrupt
                self.status()  # The view TaskRun reads before it acts.
                seen.append(store.rows("watched")[0])
                return public_view(
                    "AWAITING_GOAL_APPROVAL", needs={"kind": "approve_plan", "token": "t"}, cost=cost(0.5)
                )

            def show_goal(self):
                return "Displayed benchmark plan"

            def approve_plan(self, token):
                seen.append(store.rows("watched")[0])
                self.approved = True
                return public_view(
                    "BUILDING",
                    needs={"kind": "continue"},
                    cost=cost(0.8),
                    delivery_timing={"human_wait_seconds": 9},
                )

        with patch.object(arena, "TaskRun", Watched), self.assertRaises(KeyboardInterrupt):
            self.call("run", "greeting", "--cohort", "watched", "--fixture", "--approve-benchmark-plans")
        self.assertEqual(
            [("status", 0.2, 3), ("advance_until_input", 0.5, None), ("approve_plan", 0.8, 9)],
            [
                (row.get("observed_from"), row["spend"] and row["spend"]["reported_usd"], row["intervention_seconds"])
                for row in seen
            ],
        )
        self.assertEqual("RUNNING", seen[-1]["verdict"])
        self.assertEqual(seen[-1], self.store.rows("watched")[0])

    def test_fresh_review_keeps_the_first_turn_before_the_review_runs(self):
        first = (
            "COMPLETE",
            {"total_cost_usd": 0.5},
            {"reported": 0.5, "estimated": None, "unlabelled": None, "complete": True},
        )
        review = (
            "COMPLETE",
            {"model": "m-test"},
            {"reported": None, "estimated": 0.4, "unlabelled": None, "complete": True},
        )
        flags = ("--fixture", "--arm", "fresh-review", "--agent-cmd", "agent")

        with (
            patch.object(arena, "_run_external_agent", side_effect=[first, KeyboardInterrupt()]) as agent,
            self.assertRaises(KeyboardInterrupt),
        ):
            self.call("run", "greeting", "--cohort", "review-killed", *flags)
        self.assertEqual([False, True], [call.kwargs["is_review"] for call in agent.call_args_list])
        (row,) = self.store.rows("review-killed")
        self.assertEqual("RUNNING", row["verdict"])
        self.assertEqual(
            {"reported_usd": 0.5, "estimated_usd": None, "unlabelled_usd": None, "known_usd": 0.5, "complete": False},
            row["spend"],
        )
        self.assertEqual(0.5, row["estimated_usd"])
        self.assertEqual({"total_cost_usd": 0.5}, row["usage"])

        with patch.object(arena, "_run_external_agent", side_effect=[first, review]):
            result = self.call("run", "greeting", "--cohort", "reviewed", *flags)
        row = json.loads(result.stdout)
        self.assertEqual(row, self.store.rows("reviewed")[0])
        self.assertEqual(
            {"reported_usd": 0.5, "estimated_usd": 0.4, "unlabelled_usd": None, "known_usd": 0.9, "complete": True},
            row["spend"],
        )
        self.assertEqual(0.9, row["estimated_usd"])
        self.assertEqual({"turn1": {"total_cost_usd": 0.5}, "turn2_review": {"model": "m-test"}}, row["usage"])
        self.assertIsNone(row["intervention_seconds"])

    def test_reconcile_reads_the_recorded_run_with_the_attempts_own_runner(self):
        public = public_view("BUILDING", cost={"reported_usd": 0.4, "spent_usd": 0.4, "complete": False})
        recorded = self.running_attempt(
            "recorded", run_name="b-recorded", options=("--engine", "codex", "--role-transport", "tester=codex")
        )
        unrecorded = self.running_attempt("unrecorded")
        for row in (recorded, unrecorded):
            for name in ("a-first", "b-recorded"):
                saved_run(Path(row["workspace"]) / ".autocode/runs" / name)

        with patch.object(TaskRun, "status", autospec=True, return_value=public) as status:
            result = self.call("reconcile", "recorded")
        self.assertEqual(0, result.returncode, result.stderr)
        (run,), _ = status.call_args
        directory = self.store.root / "attempts" / "recorded"
        self.assertEqual(Path(recorded["run_dir"]), run.run_dir)
        self.assertEqual(Path(recorded["workspace"]), run.workspace)
        self.assertEqual((sys.executable, str(ROOT / "tools/autocode.py")), run.command)
        self.assertEqual(("--engine", "codex"), run.options)
        self.assertEqual(str(directory / "registry"), run.env["AUTOCODE_HOME"])
        self.assertTrue(run.env["PATH"].startswith(f"{directory / 'bin'}{os.pathsep}"))
        self.assertEqual(60, run.timeout)
        self.assertEqual(ROOT, run.cwd)
        self.assertEqual(recorded["run_dir"], self.store.rows("recorded")[0]["reconciliation"]["run_dir"])

        def status_child(argv, **kwargs):
            raise AssertionError(f"no status read expected: {argv}")

        for ident, message in (
            ("unrecorded", "several runs found for attempt unrecorded"),
            ("unknown", "no attempt unknown"),
        ):
            with self.subTest(attempt=ident), patch("autocode_taskrun.run_process", side_effect=status_child):
                result = self.call("reconcile", ident)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
        self.assertNotIn("reconciliation", self.store.rows("unrecorded")[0])

    def test_reconcile_refuses_a_status_reply_without_a_view(self):
        row = self.running_attempt("viewless", run_name="saved")
        saved_run(Path(row["run_dir"]))

        def status_child(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0, json.dumps({"view": None}), "")

        with patch("autocode_taskrun.run_process", side_effect=status_child) as child:
            result = self.call("reconcile", "viewless")
        child.assert_called_once()
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertIn("the run's status view is not readable", result.stderr)
        self.assertEqual([row["id"]], [r["id"] for r in self.store.rows("viewless")])
        self.assertNotIn("reconciliation", self.store.rows("viewless")[0])


class ArenaTests(ArenaFixture, unittest.TestCase):
    def test_controls_pins_and_no_future_history(self):
        result = self.ingest()
        self.assertEqual(0, result.returncode, result.stderr)
        case = self.store.case("greeting")
        (self.repo / "future-fix.txt").write_text("answer")
        arena.git(self.repo, "add", ".")
        arena.git(self.repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "future")
        workspace = self.root / "isolated"
        arena.checkout(self.repo, case["base_commit"], workspace)
        self.assertFalse((workspace / "future-fix.txt").exists())
        self.assertEqual("1", arena.git(workspace, "rev-list", "--count", "HEAD"))
        Path(case["oracle_path"]).write_text("tampered")
        with self.assertRaisesRegex(ArenaError, "oracle changed"):
            self.store.case("greeting")

    def test_checkout_allows_slow_bulk_operations_with_bounded_deadlines(self):
        run = subprocess.run
        operations = []

        def bounded_run(command, **kwargs):
            words = command[3:]
            bulk = words[0] in ("archive", "add") or "commit" in words
            operations.append((words, kwargs["timeout"]))
            # Simulate bulk work that exceeds metadata's limit without waiting.
            # The actual small Git transaction still proves the frozen checkout.
            if bulk and kwargs["timeout"] <= 60:
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            self.assertEqual(600 if bulk else 60, kwargs["timeout"])
            return run(command, **kwargs)

        workspace = self.root / "slow-bulk-checkout"
        with patch.object(arena.subprocess, "run", side_effect=bounded_run):
            arena.checkout(self.repo, self.base, workspace)
        self.assertEqual(1, int(arena.git(workspace, "rev-list", "--count", "HEAD")))
        self.assertEqual(
            ["archive", "add", "commit"],
            [
                next(word for word in words if word in ("archive", "add", "commit"))
                for words, timeout in operations
                if timeout == 600
            ],
        )
        self.assertTrue(any(timeout == 60 for _words, timeout in operations))

    def test_checkout_retains_upstream_tracked_files_matching_unanchored_gitignore(self):
        # cli/cli's .gitignore lists unanchored `gh` for the root binary while force-tracking internal/gh/*.
        # Frozen checkouts must commit every archived upstream file while keeping .gitignore active afterward.
        (self.repo / ".gitignore").write_text("gh\n")
        (self.repo / "internal/gh").mkdir(parents=True)
        (self.repo / "internal/gh/client.go").write_text("package gh\n")
        arena.git(self.repo, "add", "--force", ".gitignore", "internal/gh/client.go")
        arena.git(self.repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "tracked-gh")
        pinned = arena.git(self.repo, "rev-parse", "HEAD")

        workspace = self.root / "gitignore-tracked-checkout"
        arena.checkout(self.repo, pinned, workspace)
        tracked = set(arena.git(workspace, "ls-tree", "-r", "--name-only", "HEAD").splitlines())
        self.assertIn("internal/gh/client.go", tracked)
        # Later build outputs matching .gitignore remain ignored in the workspace.
        (workspace / "gh").write_text("compiled-binary\n")
        self.assertEqual("", arena.git(workspace, "status", "--porcelain"))

    def test_vacuous_oracle_rejected(self):
        self.oracle.write_text('print(\'{"checks":[{"name":"greeting","ok":true}]}\')\n')
        result = self.ingest()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("controls failed", result.stderr)
        self.assertEqual([], self.store.cases())

    def test_nonpositive_arena_deadlines_are_usage_errors_before_any_case_is_created(self):
        for value in ("0", "-1"):
            with self.subTest(ingest_oracle_timeout=value):
                result = self.ingest("greeting", "development", None, "--oracle-timeout", value)
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn("--oracle-timeout", result.stderr)
                self.assertIn("must be greater than zero", result.stderr)
                self.assertFalse((self.store.root / "cases" / "greeting").exists())
                self.assertEqual([], self.store.cases())
        for flag in ("--timeout", "--oracle-timeout"):
            with self.subTest(run_flag=flag):
                result = self.call("run", "greeting", "--cohort", "c", flag, "0")
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn(flag, result.stderr)
                self.assertIn("must be greater than zero", result.stderr)
        # The refused ingests left nothing behind, so the same case ingests cleanly.
        self.assertEqual(0, self.ingest().returncode)

    def test_every_action_but_init_names_a_missing_store_and_the_command_that_creates_it(self):
        missing = Store(self.root / "no-arena")
        for args in (
            ("cases",),
            ("report",),
            ("propose", "--cohort", "c"),
            ("compare", "--baseline", "a", "--candidate", "b"),
        ):
            with self.subTest(args[0]):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as stopped:
                        arena.main(["--arena", str(missing.root), *args])
                self.assertEqual(2, stopped.exception.code)
                self.assertEqual(
                    f"arena error: No arena store at {missing.root}; run autocode arena init first\n", err.getvalue()
                )
                self.assertEqual("", out.getvalue())
        self.assertFalse(missing.root.exists(), "a refused action creates nothing")

    def test_cases_lists_prepared_workloads_without_running_them(self):
        self.assertEqual([], json.loads(self.call("cases").stdout)["cases"])
        self.assertEqual(0, self.ingest().returncode)
        listing = json.loads(self.call("cases").stdout)["cases"]
        self.assertEqual(
            [{"id": "greeting", "issue_ref": "acme/demo#7", "split": "development", "base_commit": self.base}], listing
        )
        self.assertEqual([], self.store.rows())

    def test_missing_checks_and_oracle_crash_are_errors(self):
        self.assertEqual(0, self.ingest().returncode)
        case = self.store.case("greeting")
        for code, output, error in (
            (0, '{"checks":[]}', ""),
            (0, '{"checks":[{"name":"other","ok":true}]}', ""),
            (1, "", "crash"),
            (-1, "", "TIMEOUT"),
        ):
            with (
                self.subTest(output=output, error=error),
                patch.object(arena, "run_oracle", return_value=(code, output, error)),
            ):
                with self.assertRaises(ArenaError):
                    arena.evaluate(case, self.reference, 1)

    def test_live_authorization_and_workspace_override_refused(self):
        self.assertEqual(0, self.ingest().returncode)
        denied = self.call("run", "greeting", "--cohort", "baseline")
        self.assertIn("i-authorize-live-model-spend", denied.stderr)
        override = self.call("run", "greeting", "--cohort", "fixture", "--fixture", "--option=--workspace=/tmp")
        self.assertIn("unsupported runner option", override.stderr)
        provider = self.call("run", "greeting", "--cohort", "fixture", "--fixture", "--option=--provider=opencode")
        self.assertIn("bundled Codex fixture", provider.stderr)
        self.assertEqual([], self.store.rows())

    def test_ac34_start_forwards_options_and_destination_with_legacy_fallback(self):
        self.assertEqual(0, self.ingest().returncode)
        options = (
            "--requirements-model",
            "zai-coding-plan/glm-5.3-flash",
            "--glm-model=zai-coding-plan/glm-5.3",
            "--astra-model=xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--terra-model",
            "zai-coding-plan/glm-5.3",
            "--plan-reviewer-model=xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--resolver-model",
            "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--sol-model=openai/gpt-6-sol",
            "--completion-model",
            "openai/gpt-6-sol",
            "--joint-planning",
            "--reasoning-effort=high",
            "--requirements-reasoning-effort",
            "high",
            "--glm-reasoning-effort=high",
            "--plan-reviewer-reasoning-effort",
            "high",
            "--astra-reasoning-effort=high",
            "--terra-reasoning-effort",
            "high",
            "--sol-reasoning-effort=high",
            "--completion-reasoning-effort",
            "high",
            "--resolver-reasoning-effort=high",
            "--pin-model-role",
            "task_planner",
            "--pin-model-role=terra",
            "--pin-model-role",
            "tester",
            "--pin-model-role=completion",
        )
        calls = []

        def child_cli(argv, **kwargs):
            # Keep the real TaskRun interface and capture its child command.
            # This process seam supplies a public plan stop, never a model PASS.
            calls.append((list(argv), kwargs))
            if "--status" in argv:
                view = {
                    "status": "AWAITING_GOAL_APPROVAL",
                    "done": False,
                    "needs": {"kind": "approve_plan", "token": "fixture-plan"},
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps({"view": view}), "")
            self.assertIn("--new-run-dir", argv)
            marker = Path(argv[argv.index("--new-run-dir") + 1]) / "state.json"
            marker.parent.mkdir(parents=True)
            marker.write_text("{}\n")  # Owned fixture marker, not private state inspection.
            return subprocess.CompletedProcess(argv, 2, "waiting for plan approval\n", "")

        with patch("autocode_taskrun.run_process", side_effect=child_cli):
            result = self.call(
                "run",
                "greeting",
                "--cohort",
                "worker-options",
                "--fixture",
                *("--option=" + token for token in options),
            )
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        row = json.loads(result.stdout)
        self.assertEqual("STOPPED", row["verdict"])
        self.assertEqual("fixture", row["execution_kind"])
        forwarded = ("--engine", "codex", *options)
        self.assertEqual(list(forwarded), row["options"])
        self.assertEqual(2, len(calls))
        start_argv, start_kwargs = calls[0]
        destination = Path(row["workspace"]) / ".autocode/runs" / f"arena-{row['id']}"
        self.assertEqual(str(destination), row["run_dir"])
        self.assertEqual(
            [
                sys.executable,
                str(ROOT / "tools/autocode.py"),
                self.store.case("greeting")["task"],
                "--in-place",
                "--no-chat",
                *forwarded,
                "--new-run-dir",
                str(destination),
                "--workspace",
                row["workspace"],
            ],
            start_argv,
        )
        for _, kwargs in calls:
            self.assertEqual(ROOT, kwargs["cwd"])
            self.assertEqual(1200, kwargs["timeout"])
        self.assertTrue(start_kwargs["advancing"])
        self.assertFalse(calls[1][1]["advancing"])
        self.assertIn("--status", calls[1][0])
        report = self.call("report", "--cohort", "worker-options")
        self.assertEqual(0, report.returncode, report.stderr)
        self.assertEqual(1, json.loads(report.stdout)["outcomes"]["STOPPED"])

        refusal = "autocode.py: error: unrecognized arguments: --new-run-dir"
        for scenario in ("legacy", "bogus", "timeout"):
            with self.subTest(scenario=scenario):
                starts = []

                def legacy_child(argv, **kwargs):
                    if "--status" in argv:
                        self.assertEqual("legacy", scenario)
                        return child_cli(argv, **kwargs)
                    starts.append(list(argv))
                    if len(starts) == 1:
                        self.assertIn("--new-run-dir", argv)
                        if scenario == "timeout":
                            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr=refusal)
                        stderr = refusal if scenario == "legacy" else refusal.replace("--new-run-dir", "--bogus")
                        return subprocess.CompletedProcess(argv, 2, "", stderr)
                    self.assertEqual("legacy", scenario)
                    self.assertNotIn("--new-run-dir", argv)
                    workspace = Path(argv[argv.index("--workspace") + 1])
                    checkpoint = workspace / ".autocode/runs/legacy/state.json"
                    checkpoint.parent.mkdir(parents=True)
                    checkpoint.write_text("{}\n")
                    return subprocess.CompletedProcess(argv, 2, "waiting for plan approval\n", "")

                with patch("autocode_taskrun.run_process", side_effect=legacy_child):
                    result = self.call(
                        "run",
                        "greeting",
                        "--cohort",
                        "worker-options",
                        "--fixture",
                        *("--option=" + token for token in options),
                    )
                self.assertEqual(2 if scenario == "legacy" else 1, result.returncode, result.stdout + result.stderr)
                row = json.loads(result.stdout)
                if scenario == "legacy":
                    self.assertEqual("STOPPED", row["verdict"])
                    self.assertEqual(2, len(starts))
                    self.assertEqual(str(Path(row["workspace"]) / ".autocode/runs/legacy"), row["run_dir"])
                    index = starts[0].index("--new-run-dir")
                    self.assertEqual(starts[0][:index] + starts[0][index + 2 :], starts[1])
                else:
                    self.assertEqual("ERROR", row["verdict"])
                    self.assertEqual(1, len(starts))

    def test_worker_option_refusals_precede_child_launch_and_attempt_rows(self):
        self.assertEqual(0, self.ingest().returncode)
        invalid = [
            (("--requirements-model",), "expected one argument"),
            (("--resolver-model",), "expected one argument"),
            (("--pin-model-role",), "expected one argument"),
            (("--pin-model-role=planner",), "invalid choice"),
            (("--pin-model-role=astra", "--pin-model-role=planner"), "invalid choice"),
            (("--reasoning-effort=unsupported", "--reasoning-effort=high"), "invalid choice"),
            (("--run-dir=/tmp/another-run",), "unsupported runner option"),
            (("--approve-plan=another-token",), "unsupported runner option"),
            (("--max-stage-seconds=900",), "unsupported runner option"),
        ]
        for name in (
            "reasoning-effort",
            "requirements-reasoning-effort",
            "glm-reasoning-effort",
            "plan-reviewer-reasoning-effort",
            "astra-reasoning-effort",
            "terra-reasoning-effort",
            "sol-reasoning-effort",
            "completion-reasoning-effort",
            "resolver-reasoning-effort",
        ):
            invalid.append((("--" + name + "=bad level",), "invalid choice"))
        with patch("autocode_taskrun.run_process") as child:
            for tokens, error in invalid:
                with self.subTest(tokens=tokens):
                    result = self.call(
                        "run",
                        "greeting",
                        "--cohort",
                        "refused-options",
                        "--fixture",
                        *("--option=" + token for token in tokens),
                    )
                    self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                    self.assertIn(error, result.stderr)
                    self.assertEqual([], self.store.rows())
                    child.assert_not_called()

    def test_route_reasoning_and_pin_options_reach_the_runner_exactly(self):
        # #953: the existing route, reasoning and pin controls are forwarded as typed.
        self.assertEqual(0, self.ingest().returncode)
        seen = []

        class RecordingRun:
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                seen.append((kwargs["options"], kwargs["start_options"]))
                result = cls()
                result.workspace, result.run_dir = workspace, workspace / ".autocode/runs/test"
                return result

            def advance_until_input(self):
                return {"status": "AWAITING_GOAL_APPROVAL", "needs": {"kind": "approve_plan", "token": "exact"}}

            def show_goal(self):
                return "Displayed benchmark plan"

        options = (
            "--resolver-model=xiaomi/mimo-v2.6-pro",
            "--requirements-model=zai/glm-5.3",
            "--investigator-model=anthropic/claude-sonnet-5-5",
            "--investigator-reasoning-effort=high",
            "--reasoning-effort=high",
            "--sol-reasoning-effort=high",
            "--pin-model-role=astra",
            "--pin-model-role=sol",
        )
        with patch.object(arena, "TaskRun", RecordingRun):
            stopped = self.call(
                "run", "greeting", "--cohort", "routes", "--fixture", *(f"--option={o}" for o in options)
            )
        self.assertEqual(2, stopped.returncode, stopped.stdout + stopped.stderr)
        self.assertEqual([(("--engine", "codex"), options)], seen)
        self.assertEqual(list(options), json.loads(stopped.stdout)["options"][2:])
        refused = self.call(
            "run", "greeting", "--cohort", "routes", "--fixture", "--option=--sol-reasoning-effort=bad level"
        )
        self.assertIn("invalid choice", refused.stderr)

    def test_taskrun_boundary_respects_plan_gate_then_scores_delivery(self):
        self.assertEqual(0, self.ingest().returncode)
        reference = self.reference

        class ScriptedRun:
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                result = cls()
                result.workspace, result.run_dir = workspace, workspace / ".autocode/runs/test"
                result.approved = False
                return result

            def advance_until_input(self):
                if self.approved:
                    shutil.copyfile(reference / "greet.py", self.workspace / "greet.py")
                    return {"status": "TASK_COMPLETE", "done": True, "needs": {"kind": "none"}}
                return {"status": "AWAITING_GOAL_APPROVAL", "needs": {"kind": "approve_plan", "token": "exact"}}

            def show_goal(self):
                return "Displayed benchmark plan"

            def approve_plan(self, token):
                if token != "exact":
                    raise AssertionError("stale token")
                self.approved = True

        import shutil

        with patch.object(arena, "TaskRun", ScriptedRun):
            stopped = self.call("run", "greeting", "--cohort", "without-approval", "--fixture")
        self.assertEqual(2, stopped.returncode, stopped.stdout + stopped.stderr)
        stop = json.loads(stopped.stdout)
        self.assertEqual("STOPPED", stop["verdict"])
        self.assertEqual("approve_plan", stop["needs"]["kind"])
        with patch.object(arena, "TaskRun", ScriptedRun), patch.object(arena, "git", wraps=arena.git) as git_receipts:
            finished = self.call(
                "run", "greeting", "--cohort", "approved-fixture", "--fixture", "--approve-benchmark-plans"
            )
        self.assertEqual(0, finished.returncode, finished.stdout + finished.stderr)
        row = json.loads(finished.stdout)
        self.assertEqual("PASS", row["verdict"])
        self.assertEqual("fixture", row["execution_kind"])
        self.assertEqual(2, len(self.store.rows()))
        self.assertTrue((Path(row["workspace"]).parent / "approved-plan.txt").is_file())
        self.assertIn("greet.py", Path(row["patch_path"]).read_text())
        retained_patch_calls = [
            call
            for call in git_receipts.call_args_list
            if call.args[1:3] == ("add", "-N") or call.args[1:2] == ("diff",)
        ]
        self.assertEqual(2, len(retained_patch_calls))
        self.assertTrue(all(call.kwargs.get("timeout") == 600 for call in retained_patch_calls))
        self.assertEqual(
            "Hello, World\n",
            subprocess.check_output([sys.executable, str(Path(row["workspace"]) / "greet.py"), "World"], text=True),
        )

    def test_patch_capture_scores_a_run_in_a_workspace_that_ignores_autocode(self):
        """A completing attempt keeps its verdict when AutoCode ignores .autocode (#1185)."""
        self.assertEqual(0, self.ingest().returncode)
        reference = self.reference

        class ScriptedRun:
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                result = cls()
                result.workspace, result.run_dir = workspace, workspace / ".autocode/runs/test"
                result.approved = False
                return result

            def advance_until_input(self):
                if self.approved:
                    shutil.copyfile(reference / "greet.py", self.workspace / "greet.py")
                    # Leave behind exactly what a real run leaves: bookkeeping that the
                    # workspace's own exclude file hides from Git.
                    self.run_dir.mkdir(parents=True, exist_ok=True)
                    (self.run_dir / "state.json").write_text("{}\n")
                    exclude = self.workspace / ".git/info/exclude"
                    exclude.write_text(exclude.read_text() + "/.autocode/\n")
                    return {"status": "TASK_COMPLETE", "done": True, "needs": {"kind": "none"}}
                return {"status": "AWAITING_GOAL_APPROVAL", "needs": {"kind": "approve_plan", "token": "exact"}}

            def show_goal(self):
                return "Displayed benchmark plan"

            def approve_plan(self, token):
                if token != "exact":
                    raise AssertionError("stale token")
                self.approved = True

        import shutil

        with patch.object(arena, "TaskRun", ScriptedRun):
            finished = self.call(
                "run", "greeting", "--cohort", "ignored-bookkeeping", "--fixture", "--approve-benchmark-plans"
            )
        row = json.loads(finished.stdout)
        self.assertEqual(0, finished.returncode, finished.stdout + finished.stderr)
        self.assertEqual("PASS", row["verdict"], row.get("error"))
        retained = Path(row["patch_path"]).read_text()
        self.assertIn("greet.py", retained)
        self.assertNotIn(".autocode", retained)

    def test_append_only_attempts_and_interruption_visible(self):
        row = {"id": "x", "cohort": "baseline", "verdict": "RUNNING"}
        self.store.insert(row)
        self.assertEqual(1, policy.summarize(self.store.rows())["outcomes"]["RUNNING"])
        row["verdict"] = "ERROR"
        self.store.finish(row)
        with self.assertRaises(ArenaError):
            self.store.finish(row)

    def test_failed_start_retains_the_created_run_for_inspection(self):
        self.assertEqual(0, self.ingest().returncode)

        def start(workspace, brief, **kwargs):
            run_dir = workspace / ".autocode/runs/saved-before-timeout"
            run_dir.mkdir(parents=True)
            raise arena.TaskRunError("start did not finish within 60 s", run_dir=run_dir)

        with patch.object(arena.TaskRun, "start", side_effect=start):
            result = self.call("run", "greeting", "--cohort", "timeout", "--fixture")
        self.assertEqual(1, result.returncode)
        row = json.loads(result.stdout)
        self.assertEqual("ERROR", row["verdict"])
        self.assertTrue(Path(row["run_dir"]).is_dir())
        self.assertTrue(Path(row["run_dir"]).is_relative_to(row["workspace"]))
        self.assertEqual(row["run_dir"], self.store.rows()[0]["run_dir"])

    def test_already_complete_attempt_does_not_require_a_plan_need(self):
        self.assertEqual(0, self.ingest().returncode)
        reference = self.reference

        class CompleteRun:
            @classmethod
            def start(cls, workspace, brief, **kwargs):
                import shutil

                result = cls()
                result.run_dir = workspace / ".autocode/runs/completed"
                shutil.copyfile(reference / "greet.py", workspace / "greet.py")
                return result

            def advance_until_input(self):
                return {"status": "TASK_COMPLETE", "done": True, "needs": None}

        with patch.object(arena, "TaskRun", CompleteRun):
            result = self.call("run", "greeting", "--cohort", "complete", "--fixture", "--approve-benchmark-plans")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("PASS", json.loads(result.stdout)["verdict"])

    def test_proposal_does_not_expose_holdout_failures_or_invent_causes(self):
        self.assertEqual(0, self.ingest().returncode)
        for case in ("greeting", "secret-holdout"):
            self.store.insert(
                {
                    "id": case,
                    "case_id": case,
                    "cohort": "old",
                    "verdict": "FALSE_COMPLETE",
                    "checks": [{"name": "greeting", "ok": False}],
                    "error": None,
                }
            )
        result = arena.proposal(self.store, "old")
        self.assertEqual(["greeting"], [r["case"] for r in result["development_failures"]])
        self.assertEqual("UNDETERMINED", result["development_failures"][0]["root_cause"])
        self.assertFalse(result["promoted"])


class PolicyTests(unittest.TestCase):
    def test_false_completion_does_not_trust_runner_or_an_oracle_crash(self):
        self.assertEqual("FALSE_COMPLETE", policy.verdict("TASK_COMPLETE", [{"ok": False}]))
        self.assertEqual("ERROR", policy.verdict("TASK_COMPLETE", [], "oracle crash"))
        self.assertEqual("STOPPED", policy.verdict("AWAITING_GOAL_APPROVAL", [{"ok": False}]))
        self.assertEqual("STOPPED", policy.verdict("WAITING_FOR_USER", [{"ok": False}]))

    def population(self):
        cases = [{"id": "r", "sha256": "r", "split": "regression"}, {"id": "h", "sha256": "h", "split": "holdout"}]

        def row(case, version, outcome):
            return {
                "case_id": case,
                "case_sha256": case,
                "version_sha256": version,
                "execution_kind": "live",
                "options": [],
                "verdict": outcome,
            }

        return (
            cases,
            [row("r", "old", "PASS"), row("h", "old", "FAIL")],
            [row("r", "new", "PASS"), row("h", "new", "PASS")],
        )

    def test_gate_requires_heldout_gain_and_no_regression(self):
        cases, baseline, candidate = self.population()
        self.assertEqual("CANDIDATE_FOR_HUMAN_REVIEW", policy.compare(cases, baseline, candidate)["decision"])
        candidate[0]["verdict"] = "FAIL"
        self.assertEqual("REJECT", policy.compare(cases, baseline, candidate)["decision"])
        candidate[0]["verdict"] = "FALSE_COMPLETE"
        self.assertIn("candidate falsely claimed completion", str(policy.compare(cases, baseline, candidate)))

    def test_gate_rejects_missing_repeated_fixture_tampered_and_identical_evidence(self):
        for mutation in ("missing", "repeated", "fixture", "tampered", "identical", "unfinished"):
            cases, baseline, candidate = self.population()
            if mutation == "missing":
                candidate.pop()
            elif mutation == "repeated":
                candidate.append(candidate[0].copy())
            elif mutation == "fixture":
                candidate[0]["execution_kind"] = "fixture"
            elif mutation == "tampered":
                candidate[0]["case_sha256"] = "changed"
            elif mutation == "identical":
                candidate[0]["version_sha256"] = "old"
            else:
                candidate[0]["verdict"] = "RUNNING"
            with self.subTest(mutation=mutation):
                self.assertEqual("REJECT", policy.compare(cases, baseline, candidate)["decision"])


class RunnerOptionTests(unittest.TestCase):
    """The runner options an Arena attempt forwards (#953)."""

    def test_route_reasoning_and_pin_controls_are_accepted_and_checked(self):
        selected = arena.runner_options(
            ("--resolver-model", "m1", "--requirements-model", "m2", "--terra-reasoning-effort", "xhigh")
            + ("--pin-model-role", "task_planner", "--pin-model-role", "builder")
        )
        self.assertEqual(
            ("m1", "m2", "xhigh", ["task_planner", "builder"]),
            (
                selected.resolver_model,
                selected.requirements_model,
                selected.builder_reasoning_effort,
                selected.pin_model_role,
            ),
        )
        # The job-named spellings and an old route name reach the same options.
        renamed = arena.runner_options(
            ("--builder-reasoning-effort", "xhigh", "--planner-model", "m3", "--pin-model-role", "astra")
        )
        self.assertEqual(
            ("xhigh", "m3", ["task_planner"]),
            (renamed.builder_reasoning_effort, renamed.planner_model, renamed.pin_model_role),
        )
        for refused in (
            ("--sol-reasoning-effort", "bad level"),
            ("--investigator-reasoning-effort", "extreme"),
            ("--pin-model-role", "planner"),
            ("--workspace", "/tmp"),
            ("--resume-paused",),
            ("--run-dir=/tmp/run",),
        ):
            with self.subTest(refused=refused), self.assertRaises(ArenaError):
                arena.runner_options(refused)

    def test_the_checked_choices_are_the_main_parsers(self):
        import autocode_args
        import autocode_configure

        actions = autocode_args.build_parser(None, autocode_configure.DEFAULT_ROLE_MODELS)._option_string_actions
        for name in (*arena.RUNNER_VALUES, *arena.EFFORT_FLAGS, "pin-model-role", "joint-planning"):
            self.assertIn("--" + name, actions)
        for name in arena.EFFORT_FLAGS:
            actual = list(actions["--" + name].choices)
            expected = (
                list(arena.EFFORTS)
                if name in ("reasoning-effort", "investigator-reasoning-effort")
                else list(arena.route_fit.VARIANT_CHOICES)
            )
            self.assertEqual(expected, actual, name)
        self.assertEqual(list(arena.PIN_ROLES), list(actions["--pin-model-role"].choices))


class ArenaParentIsolationTests(unittest.TestCase):
    """Arena attempts from a store inside a parent checkout isolate their workspace outside it (#4624)."""

    def test_arena_under_parent_checkout_places_attempt_workspace_outside_parent_pyproject(self):
        with tempfile.TemporaryDirectory(prefix="arena-parent-4624-") as tmp:
            root = Path(tmp).resolve()
            parent = root / "parent-checkout"
            parent.mkdir()
            (parent / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
            arena.git(parent, "init", "-q")
            arena.git(parent, "add", "-A")
            arena.git(parent, "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", "parent")

            upstream = root / "upstream"
            upstream.mkdir()
            (upstream / "pyproject.toml").write_text('[project]\nname = "demo"\n')
            (upstream / "pkg.py").write_text("VALUE = 1\n")
            (upstream / "tests").mkdir()
            (upstream / "tests" / "test_pkg.py").write_text(
                "from pkg import VALUE\ndef test_v():\n    assert VALUE == 1\n"
            )
            arena.git(upstream, "init", "-q")
            arena.git(upstream, "add", "-A")
            arena.git(upstream, "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", "base")
            base_sha = arena.git(upstream, "rev-parse", "HEAD")

            reference = root / "reference"
            shutil.copytree(upstream, reference, ignore=shutil.ignore_patterns(".git"))
            (reference / "pkg.py").write_text("VALUE = 2\n")
            oracle = root / "oracle.py"
            oracle.write_text(
                "import json, sys\nfrom pathlib import Path\n"
                'ok = "VALUE = 2" in (Path(sys.argv[1]) / "pkg.py").read_text()\n'
                'print(json.dumps({"checks": [{"name": "fixed", "ok": ok}]}))\n'
            )
            issue = root / "issue.json"
            issue.write_text(json.dumps({"title": "Set VALUE to 2", "body": "Update VALUE to 2."}))

            store_root = parent / ".autocode" / "arena"
            store = arena.Store(store_root)
            store.initialize()
            ingest_args = arena.parser().parse_args(
                [
                    "--arena",
                    str(store_root),
                    "ingest",
                    "demo-case",
                    "--repository",
                    str(upstream),
                    "--base",
                    base_sha,
                    "--issue",
                    "example/demo#1",
                    "--issue-file",
                    str(issue),
                    "--oracle",
                    str(oracle),
                    "--reference",
                    str(reference),
                    "--check",
                    "fixed",
                    "--split",
                    "development",
                ]
            )
            arena.ingest(ingest_args, store)

            seen_workspaces = []

            class FakeRun:
                def __init__(self, workspace, run_dir):
                    self.workspace = Path(workspace)
                    self.run_dir = Path(run_dir)
                    self.run_dir.mkdir(parents=True, exist_ok=True)
                    seen_workspaces.append(self.workspace)

                @classmethod
                def start(cls, workspace, task, *, run_dir=None, **kwargs):
                    ws = Path(workspace)
                    (ws / "pkg.py").write_text("VALUE = 2\n")
                    return cls(ws, run_dir or (ws / ".autocode" / "runs" / "r1"))

                def advance_until_input(self):
                    return {"status": "TASK_COMPLETE", "done": True, "needs": None}

            run_args = arena.parser().parse_args(
                ["--arena", str(store_root), "run", "demo-case", "--cohort", "c1", "--fixture"]
            )
            env_path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
            with patch.dict(os.environ, {"PATH": env_path}), patch.object(arena, "TaskRun", FakeRun):
                row = arena.attempt(run_args, store)

            self.assertEqual("PASS", row["verdict"], row)
            ws = Path(row["workspace"]).resolve()
            self.assertEqual([ws], [p.resolve() for p in seen_workspaces])
            self.assertFalse(ws.is_relative_to(parent), f"attempt workspace {ws} still sits inside {parent}")
            self.assertFalse(any((anc / "pyproject.toml").exists() for anc in ws.parents))


class ArenaSuiteEnvironmentTests(unittest.TestCase):
    """Arena checks the benchmark suite's actual test environment before starting/approving a run (#4624)."""

    def test_arena_attempt_rejects_missing_suite_deps_before_starting_and_accepts_isolated_env(self):
        with tempfile.TemporaryDirectory(prefix="arena-deps-4624-") as tmp:
            root = Path(tmp).resolve()
            upstream = root / "humanize-repo"
            (upstream / "src" / "humanize_demo").mkdir(parents=True)
            (upstream / "tests").mkdir(parents=True)
            (upstream / "pyproject.toml").write_text(
                '[project]\nname = "humanize-demo"\nversion = "0.1.0"\n'
                '[dependency-groups]\ntest = ["freezegun", "pytest", "pytest-codspeed"]\n'
            )
            (upstream / "src" / "humanize_demo" / "__init__.py").write_text("VALUE = 1\n")
            (upstream / "tests" / "test_time.py").write_text(
                "import fake_freezegun_4624\ndef test_t():\n    assert fake_freezegun_4624.READY\n"
            )
            (upstream / "tests" / "test_bench.py").write_text(
                "def test_b(benchmark):\n    assert benchmark(lambda: 1) == 1\n"
            )
            arena.git(upstream, "init", "-q")
            arena.git(upstream, "add", "-A")
            arena.git(upstream, "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", "base")
            base_sha = arena.git(upstream, "rev-parse", "HEAD")

            reference = root / "reference"
            shutil.copytree(upstream, reference, ignore=shutil.ignore_patterns(".git"))
            (reference / "src" / "humanize_demo" / "__init__.py").write_text("VALUE = 2\n")
            oracle = root / "oracle.py"
            oracle.write_text(
                "import json, sys\nfrom pathlib import Path\n"
                'ok = "VALUE = 2" in (Path(sys.argv[1]) / "src/humanize_demo/__init__.py").read_text()\n'
                'print(json.dumps({"checks": [{"name": "fixed", "ok": ok}]}))\n'
            )
            issue = root / "issue.json"
            issue.write_text(json.dumps({"title": "Update VALUE", "body": "Set VALUE to 2."}))

            store_root = root / "arena"
            store = arena.Store(store_root)
            store.initialize()
            ingest_args = arena.parser().parse_args(
                [
                    "--arena",
                    str(store_root),
                    "ingest",
                    "humanize-demo",
                    "--repository",
                    str(upstream),
                    "--base",
                    base_sha,
                    "--issue",
                    "example/humanize-demo#1",
                    "--issue-file",
                    str(issue),
                    "--oracle",
                    str(oracle),
                    "--reference",
                    str(reference),
                    "--check",
                    "fixed",
                    "--split",
                    "development",
                ]
            )
            arena.ingest(ingest_args, store)

            started = []

            class FakeRun:
                def __init__(self, workspace, run_dir):
                    self.workspace = Path(workspace)
                    self.run_dir = Path(run_dir)
                    self.run_dir.mkdir(parents=True, exist_ok=True)

                @classmethod
                def start(cls, workspace, task, *, run_dir=None, **kwargs):
                    ws = Path(workspace)
                    started.append(ws)
                    (ws / "src" / "humanize_demo" / "__init__.py").write_text("VALUE = 2\n")
                    return cls(ws, run_dir or (ws / ".autocode" / "runs" / "r1"))

                def advance_until_input(self):
                    return {"status": "TASK_COMPLETE", "done": True, "needs": None}

            # 1) Without dependencies in the selected interpreter (both auto-detected and explicit --test-command),
            #    attempt refuses BEFORE launching TaskRun or tainting the ledger.
            env_path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
            with patch.dict(os.environ, {"PATH": env_path}):
                for extra in ([], [f"--option=--test-command={sys.executable} -m pytest -q"]):
                    with self.subTest(extra=extra):
                        bad_args = arena.parser().parse_args(
                            ["--arena", str(store_root), "run", "humanize-demo", "--cohort", "c1", "--fixture", *extra]
                        )
                        with patch.object(arena, "TaskRun", FakeRun), self.assertRaises(ArenaError) as raised:
                            arena.attempt(bad_args, store)
                        msg = str(raised.exception)
                        self.assertIn("fake_freezegun_4624", msg)
                        self.assertIn("pytest-codspeed", msg)
                        self.assertEqual([], started, "TaskRun must not start when suite dependencies are missing")
                        self.assertEqual(
                            [], store.rows(), "Preflight refusal must not pollute the Arena attempt ledger"
                        )

            # 2) Preflight refusal under a parent checkout leaves no attempt dir or empty .autocode-arena dir behind.
            parent = root / "parent-checkout"
            parent.mkdir()
            (parent / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
            nested_store_root = parent / ".autocode" / "arena"
            nested_store = arena.Store(nested_store_root)
            nested_store.initialize()
            nested_ingest = arena.parser().parse_args(
                [
                    "--arena",
                    str(nested_store_root),
                    "ingest",
                    "humanize-demo",
                    "--repository",
                    str(upstream),
                    "--base",
                    base_sha,
                    "--issue",
                    "example/humanize-demo#1",
                    "--issue-file",
                    str(issue),
                    "--oracle",
                    str(oracle),
                    "--reference",
                    str(reference),
                    "--check",
                    "fixed",
                    "--split",
                    "development",
                ]
            )
            arena.ingest(nested_ingest, nested_store)
            nested_bad = arena.parser().parse_args(
                ["--arena", str(nested_store_root), "run", "humanize-demo", "--cohort", "c1", "--fixture"]
            )
            with patch.dict(os.environ, {"PATH": env_path}), patch.object(arena, "TaskRun", FakeRun):
                with self.assertRaises(ArenaError):
                    arena.attempt(nested_bad, nested_store)
            self.assertFalse((root / "parent-checkout.autocode-arena").exists())
            self.assertEqual([], list((nested_store_root / "attempts").glob("*")))

            # 3) With a real isolated venv supplying the declared test dependencies, attempt proceeds and passes.
            import sysconfig
            import venv

            venv_dir = root / "isolated-venv"
            venv.EnvBuilder(symlinks=True, with_pip=False).create(venv_dir)
            iso_py = venv_dir / "bin" / "python"
            sp = Path(
                subprocess.check_output(
                    [str(iso_py), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True
                ).strip()
            )
            (sp / "_host_pytest.pth").write_text(sysconfig.get_path("purelib") + "\n")
            (sp / "fake_freezegun_4624.py").write_text("READY = True\n")
            (sp / "fake_codspeed_plugin.py").write_text(
                "import pytest\n\n@pytest.fixture\ndef benchmark():\n    return lambda fn: fn()\n"
            )
            dist = sp / "pytest_codspeed-3.0.0.dist-info"
            dist.mkdir()
            (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: pytest-codspeed\nVersion: 3.0.0\n")
            (dist / "entry_points.txt").write_text("[pytest11]\ncodspeed = fake_codspeed_plugin\n")
            good_cmd = f"{iso_py} -m pytest -q"
            good_args = arena.parser().parse_args(
                [
                    "--arena",
                    str(store_root),
                    "run",
                    "humanize-demo",
                    "--cohort",
                    "c1",
                    "--fixture",
                    f"--option=--test-command={good_cmd}",
                ]
            )
            with patch.object(arena, "TaskRun", FakeRun):
                row = arena.attempt(good_args, store)
            self.assertEqual("PASS", row["verdict"], row)
            self.assertEqual(1, len(started))


if __name__ == "__main__":
    unittest.main()
