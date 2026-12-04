"""Acceptance examples for refusing nested runs while preserving reads and migration."""

import ast
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import autocode
import autocode_agent_background as background
import autocode_agent_check as agent_check
import autocode_agent_step as agent_step
import autocode_change_check as change_check
import autocode_mcp as mcp
import autocode_native_invocation as invocation
import autocode_report_check as report_check
import autocode_run_finder as run_finder
import autocode_simplify as simplify_cli
import autocode_taskrun as taskrun

from tests import ROOT, test_agent_check, test_agent_step, test_taskrun
from tests.test_agent_check import git
from tests.test_report_check import _schema_obj
from tests.test_taskrun import BRIEF, FIXTURE_OPTIONS

MARKER = "AUTOCODE_STAGE"
REFUSAL = (
    "AUTOCODE_STAGE is set: this process runs inside an AutoCode stage, so it refuses to start another "
    "AutoCode run or check. Reading status is still allowed; start it outside a stage."
)


class UnreadableStdin(io.StringIO):
    def read(self, *args, **kwargs):
        raise AssertionError("refused invocation read standard input")


class StageGuardTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(MARKER, None)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ws = self.root / "workspace"
        self.run_dir = self.root / "run"
        self.ws.mkdir()
        self.run_dir.mkdir()

    def guard_module(self):
        name = "autocode_stage_guard"
        self.assertIsNotNone(importlib.util.find_spec(name), f"Missing {name}.py")
        return importlib.import_module(name)

    def git_workspace(self, workspace):
        git(workspace, "init", "-q")
        git(
            workspace,
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "base",
            "--allow-empty",
        )

    def native_recorders(self):
        saved = run_finder.Candidate(
            self.run_dir, self.ws, "PAUSED_GOAL_APPROVAL", "Add a --json flag", 0, 0, False, None
        )
        return (
            self.enterContext(mock.patch.object(invocation, "resolve_and_run", return_value=0)),
            self.enterContext(mock.patch.object(run_finder, "choose", return_value=saved)),
            self.enterContext(mock.patch.object(run_finder, "checkout_of", return_value=self.ws)),
        )

    def ordinary_native_starts(self):
        return (
            ["--workspace", self.ws, "Add a --json flag"],
            ["resume", "--workspace", self.ws],
            ["resume", "--run-dir", self.run_dir],
            ["--run-dir", self.run_dir],
        )

    def invoke(self, entry, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = entry([str(word) for word in argv])
        return code, out.getvalue(), err.getvalue()

    def native(self, argv):
        def entry(words):
            with mock.patch.object(sys, "argv", ["autocode", *words]):
                return invocation.main_body(autocode)

        return self.invoke(entry, argv)

    def assert_cli_refusal(self, result, code, prefix, message=REFUSAL):
        actual, _, stderr = result
        self.assertEqual((code, f"{prefix}: {message}\n"), (actual, stderr))

    def mcp(self, name, arguments, workspace=None, **step_options):
        server = mcp.Server(agent_step.AgentStep(workspace or self.ws, caller="mcp", **step_options), "test")
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]

    def assert_mcp_refusal(self, result, message=REFUSAL):
        self.assertIs(result.get("isError"), True, result)
        self.assertIn(message, "\n".join(part["text"] for part in result["content"] if part["type"] == "text"))

    def test_ac1_stage_guard_message_and_mark(self):
        guard = self.guard_module()
        self.assertEqual(REFUSAL, guard.refusal({MARKER: "1"}))
        original = {"PATH": "/bin"}
        self.assertIsNone(guard.refusal(original))
        self.assertEqual(MARKER, guard.MARKER)
        self.assertEqual({"PATH": "/bin", MARKER: "1"}, guard.mark(original))
        self.assertEqual({"PATH": "/bin"}, original)
        imported = set()
        for node in ast.walk(ast.parse((ROOT / "tools/autocode_stage_guard.py").read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(0, node.level)
                imported.add(node.module.split(".")[0])
        self.assertLessEqual(imported, sys.stdlib_module_names)

    def test_ac2_bare_run_resume_and_run_dir_refused_in_stage(self):
        os.environ[MARKER] = "1"
        recorders = self.native_recorders()
        self.enterContext(mock.patch.object(sys, "stdin", UnreadableStdin()))
        tail = ["--run-dir", self.run_dir]
        for argv in (
            *self.ordinary_native_starts(),
            ["--workspace", self.ws, "--brief", "-"],
            ["--migrate-only", "--resume-paused", *tail],
            ["--migrate-only", "--resume-paused", "--retry-failed-stage", *tail],
            ["--migrate-only", "--resume-pause", *tail],
            ["--migrate-only", "--workspace", self.ws],
        ):
            with self.subTest(argv=argv):
                result = self.native(argv)
                self.assert_cli_refusal(result, 2, "autocode")
                self.assertNotIn("Using the saved run", result[1])
        for recorder in recorders:
            recorder.assert_not_called()

    def test_ac3_reads_stay_allowed_in_stage(self):
        os.environ[MARKER] = "1"
        resolve, _, _ = self.native_recorders()
        for words in (["--status"], ["--explain"], ["--dry-run"], ["status"], ["explain"], ["--no-chat", "status"]):
            with self.subTest(words=words):
                resolve.reset_mock()
                code, _, stderr = self.native([*words, "--run-dir", self.run_dir])
                self.assertEqual(0, code, stderr)
                resolve.assert_called_once()
                self.assertNotIn(f"{MARKER} is set", stderr)

        spec = report_check.build_spec(
            stage="builder", workspace=self.ws, schema=_schema_obj(["summary"], {"summary": {"type": "string"}})
        )
        path = self.ws / ".autocode/runs/own/planning/report-check/builder.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(spec), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "tools/autocode.py", "report-check", "--spec", str(path), "-"],
            cwd=ROOT,
            input='{"summary":"done"}',
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, result.returncode, result.stderr)

    def test_ac4_agent_step_start_refused_in_stage(self):
        self.git_workspace(self.ws)
        os.environ[MARKER] = "1"
        start = self.enterContext(mock.patch.object(background, "launch"))
        self.enterContext(mock.patch.object(sys, "stdin", UnreadableStdin()))
        for words in (["x"], ["-"], ["x", "--context-file", self.ws / "missing-context.txt"]):
            with self.subTest(words=words):
                result = self.invoke(agent_step.main, ["--workspace", self.ws, "start", *words])
                self.assert_cli_refusal(result, 1, "autocode-agent-step")
        with self.assertRaises(agent_step.StepError) as raised:
            agent_step.AgentStep(self.ws).start("x")
        self.assertEqual(REFUSAL, str(raised.exception))
        start.assert_not_called()

    def test_ac5_mcp_autocode_start_refused_in_stage(self):
        self.git_workspace(self.ws)
        os.environ[MARKER] = "1"
        with mock.patch.object(background, "launch") as start:
            self.assert_mcp_refusal(self.mcp("autocode_start", {"brief": "x"}))
        start.assert_not_called()

    def test_ac6_autocode_verify_cli_refused_in_stage(self):
        self.git_workspace(self.ws)
        os.environ[MARKER] = "1"
        with mock.patch.object(
            change_check, "check", side_effect=change_check.CheckError("check recorder called")
        ) as check:
            args = ["--workspace", self.ws]
            with self.subTest(output="text"):
                self.assert_cli_refusal(self.invoke(change_check.cli, args), 2, "autocode verify")
            with self.subTest(output="json"):
                code, out, err = self.invoke(change_check.cli, [*args, "--json"])
                self.assertEqual(2, code, err)
                self.assertEqual({"error": REFUSAL}, json.loads(out))
            with self.subTest(output="simplify-text"):
                self.assert_cli_refusal(self.invoke(simplify_cli.cli, args), 2, "autocode simplify")
            with self.subTest(output="simplify-json"):
                code, out, err = self.invoke(simplify_cli.cli, [*args, "--json"])
                self.assertEqual(2, code, err)
                self.assertEqual({"error": REFUSAL}, json.loads(out))
        check.assert_not_called()

    def test_ac7_agent_step_and_mcp_verify_start_refused_in_stage(self):
        os.environ[MARKER] = "1"
        with mock.patch.object(agent_check, "start", return_value="unused-check") as start:
            with self.subTest(entry="AgentStep"):
                with self.assertRaises(agent_step.StepError) as raised:
                    agent_step.AgentStep(self.ws).verify()
                self.assertEqual(REFUSAL, str(raised.exception))
            with self.subTest(entry="CLI"):
                result = self.invoke(agent_step.main, ["--workspace", self.ws, "verify"])
                self.assert_cli_refusal(result, 1, "autocode-agent-step")
            with self.subTest(entry="MCP"):
                self.assert_mcp_refusal(self.mcp("autocode_verify", {}))
        start.assert_not_called()

    def saved_run_at_plan_approval(self):
        test_taskrun.TaskRunTests.setUp(self)
        test_taskrun.TaskRunTests.use_question_preserving_planner(self)
        run = taskrun.TaskRun.start(self.workspace, BRIEF, options=FIXTURE_OPTIONS, env=self.env, timeout=300)
        status = run.status()
        self.assertEqual("approve_plan", status["needs"]["kind"], status)
        return run, status["status"]

    def saved_run_cli(self, run, *args, env):
        return subprocess.run(
            [*run.command, "--workspace", str(run.workspace), "--run-dir", str(run.run_dir), *args],
            cwd=ROOT,
            env={**os.environ, **self.env, **env},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_ac8_verify_check_and_status_stay_reads_in_stage(self):
        with self.subTest(read="saved check"):
            test_agent_check.AgentVerifyTests.setUp(self)
            calc = self.workspace
            step = agent_step.AgentStep(calc)
            original = step.verify(base="HEAD", review=False, wait=240)
            self.assertEqual("done", original["state"], original)
            self.assertEqual(["test_calc.T.test_add"], original["report"]["regressions"])
            with mock.patch.dict(os.environ, {MARKER: "1"}):
                self.assertEqual(original, step.verify(check=original["check"]))
                result = self.mcp("autocode_verify", {"check": original["check"]}, calc)
                self.assertFalse(result.get("isError"), result)
                self.assertEqual(original, result["structuredContent"])
        with self.subTest(read="saved run"):
            run, status = self.saved_run_at_plan_approval()
            with mock.patch.dict(os.environ, {MARKER: "1", **self.env}):
                result = self.saved_run_cli(run, "--status", env={MARKER: "1"})
                self.assertEqual(0, result.returncode, result.stderr)
                cli_status = json.loads(result.stdout)
                self.assertEqual(status, cli_status["status"])
                step_view = agent_step.AgentStep(run.workspace).status()
                mcp_view = self.mcp("autocode_status", {}, run.workspace)
                self.assertFalse(mcp_view.get("isError"), mcp_view)
                for view in (cli_status["view"], step_view, mcp_view["structuredContent"]):
                    self.assertEqual(status, view["status"])
                    self.assertEqual("approve_plan", view["needs"]["kind"])

    def test_ac12_ordinary_environment_still_starts(self):
        with self.subTest(entry="native"):
            resolve, _, _ = self.native_recorders()
            for argv in self.ordinary_native_starts():
                resolve.reset_mock()
                self.assertEqual(0, self.native(argv)[0])
                resolve.assert_called_once()

        def started(workspace, brief, *, run_dir, **kwargs):
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "state.json").write_text("{}", encoding="utf-8")
            return taskrun.TaskRun(workspace, run_dir)

        with self.subTest(entry="agent-step and MCP starts"), ExitStack() as patches:
            begin = patches.enter_context(mock.patch.object(taskrun.TaskRun, "start", side_effect=started))
            patches.enter_context(
                mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value={"status": "TASK_COMPLETE"})
            )
            patches.enter_context(
                mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "TASK_COMPLETE", "done": True})
            )
            patches.enter_context(
                mock.patch.object(agent_step.AgentStep, "_list", side_effect=test_agent_step.AgentStepTests.listed)
            )
            first, second = self.ws, self.root / "second"
            second.mkdir()
            for workspace in (first, second):
                self.git_workspace(workspace)
            step = agent_step.AgentStep(first, spawn=agent_step.in_process)
            self.assertEqual("TASK_COMPLETE", step.start("x")["status"])
            begin.assert_called_once()
            begin.reset_mock()
            result = self.mcp("autocode_start", {"brief": "x"}, second, spawn=agent_step.in_process)
            self.assertFalse(result.get("isError"), result)
            self.assertEqual("TASK_COMPLETE", result["structuredContent"]["status"])
            begin.assert_called_once()

        with self.subTest(entry="verify"):
            test_agent_check.AgentVerifyTests.setUp(self)
            calc = self.workspace
            result = agent_step.AgentStep(calc, spawn=agent_step.in_process).verify(review=False)
            self.assertEqual((False, "done", 1), (result["working"], result["state"], result["defects"]))
            self.assertEqual(["test_calc.T.test_add"], result["report"]["regressions"])
            mcp_result = self.mcp("autocode_verify", {"review": False}, calc, spawn=agent_step.in_process)
            self.assertFalse(mcp_result.get("isError"), mcp_result)
            report = mcp_result["structuredContent"]
            self.assertEqual(("done", 1), (report["state"], report["defects"]))
            code, out, err = self.invoke(change_check.cli, ["--workspace", calc, "--no-review", "--json"])
            self.assertEqual(1, code, err)
            report = json.loads(out)
            self.assertEqual(["test_calc.T.test_add"], report["regressions"])
            self.assertEqual("defects", report["outcome"])

    def test_ac22_entry_points_read_the_shared_check(self):
        message = "fixture refusal"
        self.enterContext(mock.patch.object(self.guard_module(), "refusal", return_value=message))
        self.git_workspace(self.ws)
        recorders = (
            *self.native_recorders(),
            self.enterContext(mock.patch.object(background, "launch")),
            self.enterContext(
                mock.patch.object(change_check, "check", side_effect=change_check.CheckError("check recorder called"))
            ),
            self.enterContext(mock.patch.object(agent_check, "start", return_value="unused-check")),
        )
        self.enterContext(mock.patch.object(sys, "stdin", UnreadableStdin()))
        for argv in self.ordinary_native_starts():
            with self.subTest(argv=argv):
                self.assert_cli_refusal(self.native(argv), 2, "autocode", message)
        step = agent_step.AgentStep(self.ws)
        for method, args in ((step.start, ("x",)), (step.verify, ())):
            with self.subTest(entry=method.__name__):
                with self.assertRaises(agent_step.StepError) as raised:
                    method(*args)
                self.assertEqual(message, str(raised.exception))
        for brief in ("x", "-"):
            with self.subTest(brief=brief):
                result = self.invoke(agent_step.main, ["--workspace", self.ws, "start", brief])
                self.assert_cli_refusal(result, 1, "autocode-agent-step", message)
        for name, arguments in (("autocode_start", {"brief": "x"}), ("autocode_verify", {})):
            with self.subTest(tool=name):
                self.assert_mcp_refusal(self.mcp(name, arguments), message)
        self.assert_cli_refusal(self.invoke(change_check.cli, ["--workspace", self.ws]), 2, "autocode verify", message)
        for recorder in recorders:
            recorder.assert_not_called()

    def test_ac23_migrate_only_still_runs_in_stage(self):
        with self.subTest(migration="argument forms"), mock.patch.dict(os.environ, {MARKER: "1"}):
            # The real saved-run migration below must reach the actual controller.
            with mock.patch.object(invocation, "resolve_and_run", return_value=0) as resolve:
                for argv in (
                    ["--migrate-only", "--run-dir", self.run_dir],
                    ["--migrate-onl", "--no-cha", "--run-di", self.run_dir],
                ):
                    with self.subTest(argv=argv):
                        resolve.reset_mock()
                        code, _, stderr = self.native(argv)
                        self.assertEqual(0, code, stderr)
                        resolve.assert_called_once()
                        self.assertNotIn(f"{MARKER} is set", stderr)

        run, _ = self.saved_run_at_plan_approval()
        path = run.run_dir / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        stage_count = len(state["stages"])
        state["version"] = 2
        path.write_text(json.dumps(state), encoding="utf-8")
        result = self.saved_run_cli(run, "--migrate-only", env={MARKER: "1"})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Migrated to an unapproved draft; saved work retained; no agent launched", result.stdout)
        self.assertNotIn(f"{MARKER} is set", result.stderr)
        self.assertTrue((run.run_dir / "state.pre-v3.json").is_file())
        migrated = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(3, migrated["version"])
        self.assertIn("pre_goal_checkpoint", migrated)
        self.assertEqual(stage_count, len(migrated["stages"]))
