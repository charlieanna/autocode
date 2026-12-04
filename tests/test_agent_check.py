"""`autocode verify` for a coding agent: started in a process of its own and read by its id (#3984)."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_agent_check as agent_check
import autocode_agent_step as agent_step
import autocode_change_check as change_check
import autocode_change_review as change_review
import autocode_mcp as mcp

from tests import verify_discount as discount

ROOT = Path(__file__).resolve().parents[1]


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def printing(code: int, out: str = "", err: str = "") -> list[str]:
    """A command that prints ``out`` and ``err`` and exits ``code``: a stand-in for `autocode verify --json`."""
    script = f"import sys; sys.stdout.write({out!r}); sys.stderr.write({err!r}); sys.exit({code})"
    return [sys.executable, "-c", script]


class CheckRecordTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def started(self, command):
        return agent_check.start(self.workspace, command, dict(os.environ), agent_step.in_process)

    def test_a_check_that_printed_its_report_is_done_whatever_it_found(self):
        for code, defects in ((0, 0), (1, 2)):
            with self.subTest(code=code):
                check = self.started(printing(code, json.dumps({"defects": defects})))
                found = agent_check.state(self.workspace, check)
                self.assertEqual(
                    ("done", code, {"defects": defects}, None),
                    (found["state"], found["exit_code"], found["report"], found["error"]),
                )

    def test_a_check_that_could_not_check_failed_and_says_why(self):
        refused = self.started(printing(2, json.dumps({"error": "/x is not in a Git checkout"})))
        crashed = self.started(printing(1, "not json", "line 1\nTraceback\nKeyError: 'x'\n"))
        self.assertEqual(("failed", "/x is not in a Git checkout"), self.outcome(refused))
        self.assertEqual(("failed", "line 1\nTraceback\nKeyError: 'x'"), self.outcome(crashed))

    def outcome(self, check):
        found = agent_check.state(self.workspace, check)
        self.assertIsNone(found["report"])
        return found["state"], found["error"]

    def test_a_running_check_works_and_one_whose_process_is_gone_is_lost_not_restarted(self):
        spawned = []
        check = agent_check.start(
            self.workspace, printing(0), {}, lambda argv, env, log: spawned.append(argv) or os.getpid()
        )
        self.assertEqual("working", agent_check.state(self.workspace, check)["state"])  # this process lives
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        launch = self.workspace / agent_check.RECORDS / f"{check}.launch.json"
        launch.write_text(json.dumps({"pid": ended.pid}), encoding="utf-8")  # a process that ended, reaped
        found = agent_check.state(self.workspace, check)
        self.assertEqual("lost", found["state"])
        self.assertIn("without recording", found["error"])
        self.assertEqual(1, len(spawned))

    def test_only_an_id_start_made_names_a_check(self):
        check = self.started(printing(0, "{}"))
        for named in ("../../etc/passwd", check + "/..", "20261201T000000Z-zzzzzz", "", None, 7):
            with self.subTest(named=named), self.assertRaises(agent_check.CheckError):
                agent_check.state(self.workspace, named)

    def test_wait_reports_progress_while_the_check_works_and_stops_at_its_deadline(self):
        check = agent_check.start(self.workspace, printing(0), {}, lambda argv, env, log: os.getpid())
        now = [0.0]
        ticks = []
        found = agent_check.wait(
            self.workspace,
            check,
            12,
            tick=lambda: ticks.append(now[0]),
            sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
            clock=lambda: now[0],
        )
        self.assertEqual("working", found["state"])
        self.assertEqual(12.0, now[0])
        self.assertEqual([5.0, 10.0], ticks)


class AgentVerifyTests(unittest.TestCase):
    """The agent step's verify, end to end on a Git project: the real `autocode verify`, tests only."""

    def setUp(self):
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "project"
        self.workspace.mkdir()
        (self.workspace / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.workspace / "test_calc.py").write_text(
            "import unittest\nfrom calc import add\n\n\nclass T(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(5, add(2, 3))\n",
            encoding="utf-8",
        )
        git(self.workspace, "init", "-q")
        git(self.workspace, "add", "-A")
        git(self.workspace, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        (self.workspace / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    def test_a_check_the_agent_starts_reports_the_test_the_change_breaks_and_changes_no_file(self):
        step = agent_step.AgentStep(self.workspace, spawn=agent_step.in_process)
        result = step.verify(review=False)
        self.assertEqual(
            (False, "done", 1, None), (result["working"], result["state"], result["defects"], result["error"])
        )
        self.assertEqual(["test_calc.T.test_add"], result["report"]["regressions"])
        self.assertIs(result["report"]["review"]["requested"], False)
        self.assertFalse(result["review_ran"])
        self.assertEqual(result, step.verify(result["check"]))
        self.assertEqual("def add(a, b):\n    return a - b\n", (self.workspace / "calc.py").read_text())
        status = subprocess.run(
            ["git", "-C", str(self.workspace), "status", "--short", "--untracked-files=all"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        # Only the person's own change, and the check's records and evidence under .autocode.
        self.assertEqual([" M calc.py"], [line for line in status if not line.startswith("?? .autocode/")])

    def test_the_command_line_starts_the_check_detached_and_reads_it_by_id(self):
        def step(*words):
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tools" / "autocode_agent_step.py"),
                    "--workspace",
                    str(self.workspace),
                    *words,
                ],
                capture_output=True,
                text=True,
                timeout=300,
            )
            return proc.returncode, proc.stdout, proc.stderr

        code, out, err = step("verify", "--no-review", "--base", "HEAD", "--wait", "240")
        self.assertEqual(0, code, err)
        result = json.loads(out)
        self.assertEqual(("done", 1), (result["state"], result["defects"]), result)
        code, out, err = step("verify", "--check", result["check"])
        self.assertEqual((0, result["report"]), (code, json.loads(out)["report"]))
        code, out, err = step("verify", "--check", "nope")
        self.assertEqual(1, code)
        self.assertIn("is not a check started in", err)

    def test_a_check_takes_only_what_it_can_use(self):
        step = agent_step.AgentStep(self.workspace, spawn=agent_step.in_process)
        refusals = {
            "producer must be one of": lambda: step.verify(producer="cursor"),
            "base must be a Git revision": lambda: step.verify(base="--output=/tmp/x"),
            "base, producer and review are for a new one": lambda: step.verify("20261201T000000Z-abcdef", base="HEAD"),
            "is not a check started in": lambda: step.verify("20261201T000000Z-abcdef"),
        }
        for reason, call in refusals.items():
            with self.subTest(reason=reason), self.assertRaisesRegex(agent_step.StepError, reason):
                call()
        self.assertEqual([], list(self.workspace.glob(f"{agent_check.RECORDS}/*.request.json")))
        self.assertEqual(change_review.PRODUCERS, agent_step.PRODUCERS)

    def test_a_check_that_could_look_at_nothing_reports_no_defect_count(self):
        # #4362: an untested change with no review read "defects": 0 at the top of the agent's result.
        (self.workspace / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
        step = agent_step.AgentStep(self.workspace, spawn=agent_step.in_process)
        result = step.verify(review=False)
        self.assertEqual(
            ("done", None, "not_checked", False),
            (result["state"], result["defects"], result["outcome"], result["review_ran"]),
        )
        self.assertEqual((0, True), (result["report"]["defects"], result["report"]["untested"]))

    def test_tested_change_without_review_reports_tests_only_and_keeps_git_status_clean(self):
        # #4409 + #4410: tests-only verify reports outcome=no_defects_tests_only, review_ran=False,
        # and excludes /.autocode/ so git status shows only the user's change.
        (self.workspace / "calc.py").write_text(
            "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n",
            encoding="utf-8",
        )
        (self.workspace / "test_calc.py").write_text(
            "import unittest\nfrom calc import add, mul\n\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n",
            encoding="utf-8",
        )
        step = agent_step.AgentStep(self.workspace, spawn=agent_step.in_process)
        result = step.verify(review=False)
        self.assertEqual(
            ("done", 0, "no_defects_tests_only", False),
            (result["state"], result["defects"], result["outcome"], result["review_ran"]),
        )
        porcelain = subprocess.run(
            ["git", "-C", str(self.workspace), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        self.assertEqual([" M calc.py", " M test_calc.py"], sorted(porcelain))

    def test_option_like_files_and_goal_reach_the_child_as_values(self):
        step = agent_step.AgentStep(self.workspace, spawn=lambda argv, env, log: os.getpid())
        result = step.verify(files=["-draft.py"], goal="- Fix add")
        request_path = self.workspace / agent_check.RECORDS / f"{result['check']}.request.json"
        cmd = json.loads(request_path.read_text(encoding="utf-8"))["command"]
        args = change_check.parser().parse_args(cmd[cmd.index("--json") + 1 :])
        self.assertEqual((["./-draft.py"], "- Fix add"), (args.files, args.goal))

    def test_ac16_agent_step_verify_forwards_files_and_goal(self):
        step = agent_step.AgentStep(self.workspace, spawn=lambda argv, env, log: os.getpid())
        result = step.verify(files=["calc.py"], goal="Make add subtract")
        request_path = self.workspace / agent_check.RECORDS / f"{result['check']}.request.json"
        cmd = json.loads(request_path.read_text(encoding="utf-8"))["command"]
        pairs = list(zip(cmd, cmd[1:], strict=False))
        self.assertIn(("--files", "calc.py"), pairs)
        self.assertIn(("--goal", "Make add subtract"), pairs)

        calls = []

        class StubStep:
            def __init__(self, workspace, options=(), *, run_dir=None):
                pass

            def verify(self, check=None, **kwargs):
                calls.append((check, kwargs))
                return {"check": "c", "working": True}

        with contextlib.redirect_stdout(io.StringIO()):
            code = agent_step.main(
                ["--workspace", str(self.workspace), "verify", "--files", "a.py", "b.py", "--goal", "g"],
                step_type=StubStep,
            )
        self.assertEqual(0, code)
        self.assertEqual(1, len(calls))
        self.assertEqual(["a.py", "b.py"], calls[0][1]["files"])
        self.assertEqual("g", calls[0][1]["goal"])

        with self.assertRaisesRegex(agent_step.StepError, "are for a new one"):
            step.verify("20261201T000000Z-abcdef", files=["a.py"])


class McpVerifyTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.server = mcp.Server(agent_step.AgentStep(self.workspace, caller="mcp"), "test")

    def call(self, **arguments):
        return self.server.call("autocode_verify", arguments)

    def test_the_tool_passes_the_agents_arguments_to_the_step_and_refuses_bad_ones(self):
        with mock.patch.object(agent_step.AgentStep, "verify", return_value={"check": "c"}) as verify:
            result = self.call(base="main", producer="codex", review=False, wait_seconds=50)
        self.assertFalse(result["isError"])
        verify.assert_called_once_with(None, base="main", producer="codex", review=False, wait=50.0)
        for arguments, reason in (
            ({"review": "no"}, "review must be true or false"),
            ({"producer": "cursor"}, "producer must be one of"),
            ({"check": "../x"}, "is not a check started in"),
            ({"options": ["--engine", "codex"]}, "takes no options"),
        ):
            with self.subTest(arguments=arguments):
                refused = self.call(**arguments)
                self.assertTrue(refused["isError"], refused)
                self.assertIn(reason, refused["content"][0]["text"])

    def test_the_tool_offers_the_producers_verify_takes(self):
        tool = next(tool for tool in mcp.TOOLS if tool["name"] == "autocode_verify")
        self.assertEqual(list(change_review.PRODUCERS), tool["inputSchema"]["properties"]["producer"]["enum"])
        self.assertIn("autocode_verify", mcp.INSTRUCTIONS)

    def test_ac13_verify_takes_no_context(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            change_check.parser().parse_args(["--context", "my reasoning"])
        self.assertEqual(2, cm.exception.code)

        called = []

        class StubStep:
            def __init__(self, workspace, options=(), *, run_dir=None):
                pass

            def verify(self, *args, **kwargs):
                called.append((args, kwargs))
                return {}

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            agent_step.main(
                ["--workspace", str(self.workspace), "verify", "--context", "my reasoning"],
                step_type=StubStep,
            )
        self.assertEqual(2, cm.exception.code)
        self.assertEqual([], called)

        refused = self.call(context="my reasoning")
        self.assertTrue(refused["isError"], refused)
        self.assertIn("takes no context", refused["content"][0]["text"])
        tool = next(tool for tool in mcp.TOOLS if tool["name"] == "autocode_verify")
        self.assertNotIn("context", tool["inputSchema"]["properties"])
        self.assertIs(False, tool["inputSchema"]["additionalProperties"])

    def test_ac17_mcp_verify_forwards_files_and_goal(self):
        tool = next(tool for tool in mcp.TOOLS if tool["name"] == "autocode_verify")
        props = tool["inputSchema"]["properties"]
        self.assertEqual("array", props["files"]["type"])
        self.assertEqual("string", props["files"]["items"]["type"])
        self.assertEqual("string", props["goal"]["type"])
        with mock.patch.object(agent_step.AgentStep, "verify", return_value={"check": "c"}) as verify:
            result = self.call(files=["a.py"], goal="g")
        self.assertFalse(result["isError"])
        verify.assert_called_once()
        self.assertEqual(["a.py"], verify.call_args.kwargs["files"])
        self.assertEqual("g", verify.call_args.kwargs["goal"])
        for bad_files in ("a.py", []):
            with (
                self.subTest(files=bad_files),
                mock.patch.object(agent_step.AgentStep, "verify", return_value={"check": "c"}) as verify,
            ):
                refused = self.call(files=bad_files)
                self.assertTrue(refused["isError"], refused)
                self.assertIn("files must be a list of paths", refused["content"][0]["text"])
                verify.assert_not_called()


class DiscountVerifyInterfacesTests(discount.DiscountProject):
    def agent_cli_report(self, spawn):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = agent_step.main(
                ["--workspace", str(self.root), "verify", "--producer", "claude", "--wait", "240"],
                step_type=lambda *args, **kwargs: agent_step.AgentStep(*args, spawn=spawn, **kwargs),
            )
        self.assertEqual(0, code, err.getvalue())
        return json.loads(out.getvalue())

    def mcp_report(self, spawn):
        server = mcp.Server(agent_step.AgentStep(self.root, caller="mcp", spawn=spawn), "test")
        result = server.call("autocode_verify", {"producer": "claude"})
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def assert_echoed_fields(self, result):
        report = result["report"]
        for field in ("gaps", "test_outcome", "review_outcome", "change", "outcome", "next"):
            self.assertEqual(report[field], result[field], field)
        self.assertEqual(report["change"]["check_id"], result["check_id"])

    def test_ac10_blocking_finding_on_a_green_patch_in_cli_agent_step_and_mcp(self):
        self.cap()
        self.cap_test()
        answer = discount.APPROVE | {"verdict": "request_changes", "findings": [discount.BLOCKING]}
        reviewer = discount.scripted_review(answer=answer)
        code, text, err = self.run_cli("--producer", "claude", reviewer=reviewer)
        self.assertEqual(1, code, err)
        cli = self.json_check("--producer", "claude", status=1, reviewer=reviewer)
        spawn = self.spawn_review(reviewer)
        agent = self.agent_cli_report(spawn)
        mcp_result = self.mcp_report(spawn)
        self.assertIn("Reviewed by Codex (gpt-6.2-sol): request_changes", text.splitlines())
        self.assertIn("  [blocking] cart.py:2: a negative percent is not refused", text.splitlines())
        for entry, result in (("CLI", cli), ("agent-step", agent), ("MCP", mcp_result)):
            with self.subTest(entry=entry):
                self.assertEqual("shown", result["test_outcome"])
                self.assertEqual("blocking", result["review_outcome"])
                self.assertEqual("defects", result["outcome"])
                self.assertEqual(1, result["defects"])
                self.assertEqual([], result["gaps"])
                self.assertEqual(discount.CAP_FILES, result["change"]["files"])
                report = result if entry == "CLI" else result["report"]
                self.assertEqual([discount.BLOCKING], report["review"]["findings"])
                if entry != "CLI":
                    self.assertEqual("done", result["state"])
                    self.assert_echoed_fields(result)
        # Text CLI check 1 (0 prior) + JSON CLI check 2 (1 prior -> fix_and_reverify);
        # agent-step check 3 (2 prior -> escalate_to_run) + MCP check 4 (2 prior capped -> escalate_to_run).
        self.assertEqual("fix_and_reverify", cli["next"]["action"])
        self.assertEqual("escalate_to_run", agent["next"]["action"])
        self.assertEqual("escalate_to_run", mcp_result["next"]["action"])

    def test_ac13_agent_step_result_carries_the_new_fields_and_its_check_id_leads_to_the_saved_report(self):
        self.cap()
        self.cap_test()
        tree, _ = self.snapshot()
        step = agent_step.AgentStep(self.root, spawn=agent_step.in_process)
        first = step.verify(review=False)
        self.assertEqual("done", first["state"], first)
        self.assert_echoed_fields(first)
        self.assertEqual("shown", first["test_outcome"])
        self.assertEqual("skipped", first["review_outcome"])
        self.assertEqual("no_defects_tests_only", first["outcome"])
        self.assertEqual([discount.SKIPPED_GAP], first["gaps"])
        self.assertEqual({"action": "none"}, first["next"])
        self.assertEqual(tree, first["change"]["snapshot"])
        self.cap(40)
        self.assertEqual(first, step.verify(first["check"]))
        self.assertEqual(first["report"], self.json_check("--show", first["check_id"]))
        self.assertEqual(1, len(list(self.root.glob(".autocode/agent-step/verify/*.request.json"))))
        evidence = self.root / ".autocode" / "verify"
        self.assertEqual([first["check_id"]], [path.name for path in evidence.iterdir() if path.is_dir()])

    def test_ac17_mcp_instructions_tell_the_agent_to_report_the_gaps(self):
        tool = next(tool for tool in mcp.TOOLS if tool["name"] == "autocode_verify")
        self.assertIn("report the gaps", mcp.INSTRUCTIONS)
        for field in ("gaps", "test_outcome", "review_outcome", "change"):
            with self.subTest(field=field):
                self.assertRegex(mcp.INSTRUCTIONS, rf"\b{field}\b")
        self.assertRegex(tool["description"], r"\bgaps\b")

    def test_ac37_a_non_empty_gap_and_the_change_identity_reach_cli_agent_step_and_mcp(self):
        self.cap()
        base = self.git("rev-parse", "HEAD")
        tree, _ = self.snapshot()
        reviewer = discount.scripted_review(discount.SAME_VENDOR)
        cli = self.json_check("--producer", "claude", reviewer=reviewer)
        spawn = self.spawn_review(reviewer)
        agent = self.agent_cli_report(spawn)
        mcp_result = self.mcp_report(spawn)
        for entry, result in (("CLI", cli), ("agent-step", agent), ("MCP", mcp_result)):
            with self.subTest(entry=entry):
                self.assertEqual([discount.NO_TEST_GAP, discount.SAME_VENDOR_GAP], result["gaps"])
                self.assertEqual("not_shown", result["test_outcome"])
                self.assertEqual("approved", result["review_outcome"])
                self.assertEqual("no_defects", result["outcome"])
                self.assertEqual({"action": "none"}, result["next"])
                self.assertEqual(base, result["change"]["base"])
                self.assertEqual(tree, result["change"]["snapshot"])
                self.assertEqual([discount.change_file("cart.py", "modified")], result["change"]["files"])
                if entry != "CLI":
                    self.assert_echoed_fields(result)
                report = result if entry == "CLI" else result["report"]
                evidence = self.root / ".autocode" / "verify" / result["change"]["check_id"]
                self.assertEqual(evidence, Path(report["evidence"]))
                self.assertTrue((evidence / "report.json").is_file())
        self.assertEqual(3, len({result["change"]["check_id"] for result in (cli, agent, mcp_result)}))


if __name__ == "__main__":
    unittest.main()
