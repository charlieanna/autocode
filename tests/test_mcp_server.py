"""The MCP server (autocode_mcp, #693): its protocol in process, and one fake run over its stdio command line."""

import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import autocode_agent_background as background
import autocode_agent_step as agent_step
import autocode_mcp as mcp
import autocode_subcommands as subcommands

from tests.test_agent_step import (
    callers,
    count_provider_calls,
    design_review_workspace,
    fixture_workspace,
    hold_the_provider,
    in_own_worktree,
)
from tests.test_taskrun import BRIEF
from tests.test_taskrun import DEFAULT_LANE_OPTIONS as FIXTURE_OPTIONS  # the run mode names the lane

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "tools" / "autocode_mcp.py"
TOOL_NAMES = [
    "autocode_start",
    "autocode_status",
    "autocode_respond",
    "autocode_evidence",
    "autocode_changes",
    "autocode_runs",
    "autocode_verify",
]


def saved_run(root: Path, project: str, name: str, **state) -> tuple[Path, Path]:
    """A project under ``root`` holding one saved run, registered as a real run registers itself."""
    import autocode_registry as registry

    workspace = root / project
    run_dir = workspace / ".autocode" / "runs" / name
    run_dir.mkdir(parents=True)
    (workspace / ".git").mkdir(exist_ok=True)
    saved = {"version": 3, "workspace": str(workspace), "task": f"{name} in {project}", **state}
    (run_dir / "state.json").write_text(json.dumps(saved), encoding="utf-8")
    registry.register_run(workspace, run_dir, saved)
    return workspace, run_dir


def assert_person_plan(case, planned):
    """The plan an agent shows unchanged is the plan's own terms, not the runner's brief (#4363)."""
    case.assertIn("## Acceptance criteria", planned["plan"])
    for internal in ("Approval token:", planned["run_dir"], "Resolver request", "sha256"):
        case.assertNotIn(internal, planned["plan"])


class ProtocolTests(unittest.TestCase):
    """JSON-RPC handling with no run and no provider."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mcp-protocol-")
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.server = mcp.Server(agent_step.AgentStep(self.workspace, ("--engine", "codex"), caller="mcp"), "test")

    def exchange(self, *messages):
        out = io.StringIO()
        mcp.serve(self.server, [m if isinstance(m, str) else json.dumps(m) for m in messages], out)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def request(self, method, params=None, ident=1):
        return {"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}

    def call(self, name, **arguments):
        (response,) = self.exchange(self.request("tools/call", {"name": name, "arguments": arguments}))
        return response["result"]

    def test_issue_handoff_is_forwarded_to_the_background_start(self):
        with unittest.mock.patch.object(self.server.step, "start", return_value={"working": True}) as start:
            result = self.call("autocode_start", brief="Fix issue 42", issue="#42")
        self.assertFalse(result["isError"])
        self.assertEqual("#42", start.call_args.kwargs["issue"])
        self.assertEqual(0, start.call_args.kwargs["wait"])

    def test_status_of_an_earlier_unsaved_launch_explains_why_it_failed(self):
        failed = self.workspace / background.RUNS / "01-failed"
        newer = failed.with_name("02-starting")
        background.launch(self.workspace, failed, {"operation": "start"}, ["fixture"], {}, lambda *_: None)
        request = background.read_request(self.workspace / background.RECORDS / "01-failed.request.json")
        background.finish(request, {"state": "failed", "error": "The project toolchain could not be initialized"})
        background.launch(self.workspace, newer, {"operation": "start"}, ["fixture"], {}, lambda *_: os.getpid())

        response = self.call("autocode_status", run_dir=str(failed))
        self.assertTrue(response["isError"])
        self.assertIn("The project toolchain could not be initialized", response["content"][0]["text"])
        self.assertFalse(failed.exists())

    def test_initialize_agrees_a_protocol_version_and_offers_tools(self):
        for asked, agreed in (("2024-11-05", "2024-11-05"), ("2025-06-18", "2025-06-18"), ("1999-01-01", "2025-06-18")):
            with self.subTest(asked=asked):
                (response,) = self.exchange(self.request("initialize", {"protocolVersion": asked, "capabilities": {}}))
                result = response["result"]
                self.assertEqual(agreed, result["protocolVersion"])
                self.assertEqual({"tools": {"listChanged": False}}, result["capabilities"])
                self.assertEqual({"name": "autocode", "version": "test"}, result["serverInfo"])
                self.assertIn("next_command", result["instructions"])
                # A question or a plan is the agent's to show and pass on, not a command to hand the person:
                # told to give next_command at every stop, an agent showed a token placeholder for a question.
                self.assertIn("pass proposed_default exactly as their answer", result["instructions"])
                self.assertIn("Any other stop is the person's", result["instructions"])
                self.assertNotIn("explanation and next_command", result["instructions"])
        self.assertEqual([{"jsonrpc": "2.0", "id": 2, "result": {}}], self.exchange(self.request("ping", ident=2)))

    def test_notifications_and_responses_get_no_reply(self):
        silent = (
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
            {"jsonrpc": "2.0", "id": 9, "result": {}},
            "",
        )
        self.assertEqual([], self.exchange(*silent))

    def test_a_malformed_request_is_a_json_rpc_error(self):
        responses = self.exchange(
            "{not json",
            {"id": 2, "method": "ping"},
            self.request("resources/list", ident=3),
            self.request("tools/call", {"name": "autocode_delete", "arguments": {}}, ident=4),
            self.request("tools/call", {"name": "autocode_status", "arguments": ["full"]}, ident=5),
        )
        self.assertEqual(
            [(None, -32700), (2, -32600), (3, -32601), (4, -32602), (5, -32602)],
            [(response["id"], response["error"]["code"]) for response in responses],
        )

    def test_an_unexpected_failure_answers_its_request_and_keeps_the_session(self):
        call = self.request("tools/call", {"name": "autocode_status", "arguments": {}})
        with mock.patch.object(agent_step.AgentStep, "status", side_effect=RuntimeError("boom")):
            failed, pinged = self.exchange(call, self.request("ping", ident=2))
        self.assertEqual({"code": -32603, "message": "RuntimeError: boom"}, failed["error"])
        self.assertEqual((2, {}), (pinged["id"], pinged["result"]))

    def test_the_tools_have_closed_schemas(self):
        (response,) = self.exchange(self.request("tools/list"))
        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        self.assertEqual(TOOL_NAMES, list(tools))
        for tool in tools.values():
            schema = tool["inputSchema"]
            with self.subTest(tool=tool["name"]):
                self.assertTrue(tool["description"])
                self.assertEqual(("object", False), (schema["type"], schema["additionalProperties"]))
                self.assertLessEqual(set(schema.get("required", ())), set(schema["properties"]))
                self.assertNotIn("options", schema["properties"])
        self.assertEqual(
            list(agent_step.WORKFLOWS), tools["autocode_start"]["inputSchema"]["properties"]["workflow"]["enum"]
        )
        self.assertEqual(
            list(agent_step.ACTIONS), tools["autocode_respond"]["inputSchema"]["properties"]["action"]["enum"]
        )
        self.assertEqual(list(agent_step.SHOWN), tools["autocode_runs"]["inputSchema"]["properties"]["show"]["enum"])
        # The run modes an agent may pass on are the core's (autocode modes list): each is named in the schema.
        import autocode_run_modes as run_modes

        described = tools["autocode_start"]["inputSchema"]["properties"]["mode"]["description"]
        for row in run_modes.view()["modes"]:
            with self.subTest(mode=row["id"]):
                self.assertIn(f"{row['id']} ({row['label']}", described)

    def test_runs_lists_every_projects_runs_from_a_server_on_another_workspace(self):
        """An agent asked "what is running?" could read one run of its own workspace and no other."""
        home = self.workspace / "registry"
        with mock.patch.dict(os.environ, {"AUTOCODE_HOME": str(home)}):
            api, waiting = saved_run(self.workspace, "api", "waiting", status="PAUSED_REQUESTED", stop_reason="paused")
            web, finished = saved_run(self.workspace, "web", "finished", status="TASK_COMPLETE")
        elsewhere = self.workspace / "elsewhere"
        elsewhere.mkdir()
        step = agent_step.AgentStep(elsewhere, caller="mcp", env={"AUTOCODE_HOME": str(home)})
        self.server = mcp.Server(step, "test")

        active = self.call("autocode_runs")
        self.assertFalse(active["isError"], active)
        listed = active["structuredContent"]
        self.assertEqual(listed, json.loads(active["content"][0]["text"]))
        self.assertEqual("registry", listed["scope"])
        self.assertEqual((2, 1, 1), tuple(listed["counts"][key] for key in ("total", "needs you", "settled")))
        (row,) = listed["runs"]
        self.assertEqual((str(waiting), str(api), "needs you"), (row["run_dir"], row["workspace"], row["bucket"]))
        self.assertEqual("waiting in api", row["title"])
        self.assertIn("--resume-paused", row["next_command"])

        self.assertEqual(listed["runs"], self.call("autocode_runs", show="needs")["structuredContent"]["runs"])
        everything = self.call("autocode_runs", show="all")["structuredContent"]["runs"]
        self.assertEqual(
            [(str(waiting), str(api)), (str(finished), str(web))],
            [(item["run_dir"], item["workspace"]) for item in everything],
        )
        before = sorted(path.relative_to(self.workspace) for path in self.workspace.rglob("*"))
        self.call("autocode_runs", show="all")
        self.assertEqual(before, sorted(path.relative_to(self.workspace) for path in self.workspace.rglob("*")))

    def test_a_call_acts_in_another_project_only_one_the_person_has_run_autocode_in(self):
        # Before, a server acted only in the one workspace it was started on: a run autocode_runs listed in
        # another project could be read there, but not answered or continued.
        home = self.workspace / "registry"
        with mock.patch.dict(os.environ, {"AUTOCODE_HOME": str(home)}):
            api, waiting = saved_run(self.workspace, "api", "waiting", status="PAUSED_REQUESTED", stop_reason="paused")
        elsewhere = self.workspace / "elsewhere"
        elsewhere.mkdir()
        self.server = mcp.Server(
            agent_step.AgentStep(elsewhere, caller="mcp", env={"AUTOCODE_HOME": str(home)}), "test"
        )

        # The call reads that project's run (this saved run is too bare for a whole status, not tested here).
        read = self.call("autocode_status", workspace=str(api))
        self.assertNotIn("not a project", read["content"][0]["text"])
        self.assertEqual(waiting.resolve(), self.server.steps[api.resolve()].run_dir)
        self.assertEqual("mcp", self.server.steps[api.resolve()].caller)
        self.assertIn(
            "no AutoCode run yet", self.call("autocode_status")["content"][0]["text"], "the server's own stays"
        )
        unknown = self.workspace / "never-used"
        unknown.mkdir()
        for workspace in (str(unknown), str(waiting)):
            with self.subTest(workspace=workspace):
                refused = self.call("autocode_start", brief="Build it", workspace=workspace)
                self.assertTrue(refused["isError"], refused)
                self.assertIn("not a project AutoCode has run in", refused["content"][0]["text"])
        self.assertFalse((unknown / ".autocode").exists(), "nothing starts in a folder the person has not used")

    def test_runs_refuses_a_filter_it_does_not_have_and_reports_a_failed_listing(self):
        refused = self.call("autocode_runs", show="mine")
        self.assertTrue(refused["isError"])
        self.assertIn("show must be one of active, needs, all", refused["content"][0]["text"])
        self.assertIn(
            "autocode_runs takes no workspace", self.call("autocode_runs", workspace="/")["content"][0]["text"]
        )
        failed = subprocess.CompletedProcess([], 2, stdout="", stderr="autocode: the registry could not be read\n")
        with mock.patch.object(agent_step.taskrun, "run_process", return_value=failed):
            broken = self.call("autocode_runs")
        self.assertTrue(broken["isError"])
        self.assertEqual(
            "could not list the runs: autocode: the registry could not be read", broken["content"][0]["text"]
        )
        with mock.patch.object(
            agent_step.taskrun, "run_process", side_effect=subprocess.TimeoutExpired("autocode", 60)
        ):
            self.assertIn("no answer in 60 seconds", self.call("autocode_runs")["content"][0]["text"])

    def test_the_example_configuration_launches_this_server_with_the_persons_flags(self):
        example = json.loads((ROOT / "examples" / "agent-step" / "mcp.json").read_text(encoding="utf-8"))
        server = example["mcpServers"]["autocode"]
        # `autocode mcp`, not `python3 -m autocode_cli.autocode_mcp`: after pipx or Homebrew the
        # system python3 cannot import AutoCode, and only `autocode` is on PATH.
        self.assertEqual(("autocode", ["mcp", "--workspace", "."]), (server["command"], server["args"]))
        self.assertEqual("autocode_mcp", subcommands.SUBCOMMANDS[server["args"][0]])
        self.assertIn(json.dumps(server["args"]), (ROOT / "docs" / "agent-step.md").read_text(encoding="utf-8"))
        self.assertIn("pass that conversation as it happened", mcp.INSTRUCTIONS)
        self.assertIn("proposed_default", mcp.INSTRUCTIONS)
        self.assertIn("When a question asks something the repository shows", mcp.INSTRUCTIONS)
        self.assertIn("pass it on only when the person agrees", mcp.INSTRUCTIONS)
        self.assertIn("Not a summary", mcp.TOOLS[0]["inputSchema"]["properties"]["conversation"]["description"])
        # Haiku approved a plan for a person who said they were away (docs/agent-conformance.md).
        self.assertIn("has not approved a plan they have not read", mcp.INSTRUCTIONS)
        self.assertIn("Do not change or commit in the run's worktree", mcp.INSTRUCTIONS)
        self.assertIn("is that ask for every question before the plan", mcp.INSTRUCTIONS)
        self.assertIn("do not revise it yourself", mcp.INSTRUCTIONS)
        self.assertIn("Start a run, or a check, only when the person asks for AutoCode", mcp.INSTRUCTIONS)
        self.assertNotIn("do not suggest AutoCode for it", mcp.INSTRUCTIONS)
        self.assertLess(mcp.INSTRUCTIONS.index("autocode_verify"), mcp.INSTRUCTIONS.index("autocode_start"))
        for phrase in (
            "offer once",
            "model account",
            "routine",
            "clear yes to that offer",
            "declined",
            "only question",
        ):
            self.assertIn(phrase, mcp.INSTRUCTIONS[:1200])
        verify = next(tool for tool in mcp.TOOLS if tool["name"] == "autocode_verify")
        self.assertIn("explicit", verify["description"])

        # 2026-12-04: a review the person asked for was started without the review job and planned as a build.
        self.assertIn("When the person asks AutoCode to review something", mcp.INSTRUCTIONS)
        self.assertIn("pass workflow review with mode omitted (or review)", mcp.INSTRUCTIONS)
        self.assertIn("refuses any other mode", mcp.INSTRUCTIONS)
        self.assertIn("Name an issue to review in brief, not as issue", mcp.INSTRUCTIONS)
        self.assertIn("resolve origin and include its full GitHub URL", mcp.INSTRUCTIONS)
        self.assertIn("investigation context", mcp.TOOLS[0]["inputSchema"]["properties"]["context"]["description"])

    def test_a_waiting_call_sends_progress_only_to_a_client_that_asked_for_it(self):
        def waits(step, *_, **__):
            step.progress("Planner working")
            step.progress("Plan Reviewer working")
            return {"run_dir": "r", "working": False}

        call = {"name": "autocode_status", "arguments": {"wait_seconds": 30}}
        asked = {**call, "_meta": {"progressToken": "p-1"}}
        with mock.patch.object(agent_step.AgentStep, "status", autospec=True, side_effect=waits):
            *notices, answered = self.exchange(self.request("tools/call", asked))
            self.assertEqual(
                [
                    {"progressToken": "p-1", "progress": 1, "message": "Planner working"},
                    {"progressToken": "p-1", "progress": 2, "message": "Plan Reviewer working"},
                ],
                [notice["params"] for notice in notices],
            )
            self.assertEqual({"notifications/progress"}, {notice["method"] for notice in notices})
            self.assertFalse({"id"} & {key for notice in notices for key in notice})
            self.assertEqual(1, answered["id"])
            self.assertIsNone(self.server.step.progress, "progress belongs to the one call that asked")
        for unasked in (call, {**call, "_meta": {"progressToken": True}}):
            with self.subTest(meta=unasked.get("_meta")):

                def unreported(step, *_, **__):
                    self.assertIsNone(step.progress, "no progress for a client that did not ask")
                    return {"working": False}

                with mock.patch.object(agent_step.AgentStep, "status", autospec=True, side_effect=unreported) as status:
                    (only,) = self.exchange(self.request("tools/call", unasked))
                self.assertIn("result", only)
                status.assert_called_once()

    def test_respond_answer_relays_a_stopped_jobs_route_question_and_retries(self):
        saved_dir = self.workspace / ".autocode" / "runs" / "r1"
        saved_dir.mkdir(parents=True)
        (saved_dir / "state.json").write_text(json.dumps({"workspace": str(self.workspace)}), encoding="utf-8")
        routed = {
            "status": "PAUSED_JOB_FAILURE",
            "done": False,
            "needs": {
                "kind": "retry_job",
                "job_retry_token": "jr:mcp-1",
                "route": {"question_id": "route-acceptance_tester", "role": "acceptance_tester", "cause": "quota"},
            },
        }
        assigned = {
            "status": "PAUSED_JOB_FAILURE",
            "done": False,
            "needs": {
                "kind": "retry_job",
                "job_retry_token": "jr:mcp-2",
                "route": {"question_id": "route-acceptance_tester", "role": "acceptance_tester", "cause": "quota"},
            },
        }
        running = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        self.server.step.spawn = agent_step.in_process
        with (
            mock.patch.object(agent_step.taskrun.TaskRun, "status", side_effect=[routed, running, running]),
            mock.patch.object(agent_step.taskrun.TaskRun, "assign_model", return_value=assigned) as assign_model,
            mock.patch.object(agent_step.taskrun.TaskRun, "retry_job", return_value=running) as retry_job,
            mock.patch.object(agent_step.taskrun.TaskRun, "advance_until_input", return_value=running),
        ):
            reply = self.call(
                "autocode_respond",
                action="answer",
                token="jr:mcp-1",
                question_id="route-acceptance_tester",
                text="agy:gemini-4-neon",
                wait_seconds=5,
            )
        self.assertFalse(reply.get("isError"), reply)
        assign_model.assert_called_once_with("acceptance_tester", "agy:gemini-4-neon", job_retry_token="jr:mcp-1")
        retry_job.assert_called_once_with("jr:mcp-2")

    def test_respond_resume_supports_token_bound_time_limits_and_resumable_pauses(self):
        saved_dir = self.workspace / ".autocode" / "runs" / "r-budget"
        saved_dir.mkdir(parents=True)
        (saved_dir / "state.json").write_text(json.dumps({"workspace": str(self.workspace)}), encoding="utf-8")
        running = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        time_paused = {
            "status": "PAUSED_TIME_LIMIT",
            "done": False,
            "next_command": (
                "AUTOCODE_EXPECTED_RECOVERY_TOKEN=recovery-v1:mcp "
                "autocode --run-dir R --workspace W --resume-paused --max-seconds N --expected-recovery-token -"
            ),
            "needs": {
                "kind": "resume",
                "confirmation_required": True,
                "command_inputs": [{"id": "max_seconds", "flag": "--max-seconds", "minimum": 43201, "maximum": 999999}],
            },
            "recovery": {"token": "recovery-v1:mcp"},
        }
        milestone_paused = {
            "status": "PAUSED_MILESTONE_BUDGET",
            "done": False,
            "next_command": (
                "AUTOCODE_EXPECTED_RECOVERY_TOKEN=recovery-v1:ms "
                "autocode --run-dir R --workspace W --resume-paused --max-milestone-seconds N --expected-recovery-token -"
            ),
            "needs": {
                "kind": "resume",
                "confirmation_required": True,
                "command_inputs": [
                    {
                        "id": "max_milestone_seconds",
                        "flag": "--max-milestone-seconds",
                        "minimum": 5401,
                        "maximum": 999999,
                    }
                ],
            },
            "recovery": {"token": "recovery-v1:ms"},
        }
        invalid_output = {
            "status": "PAUSED_INVALID_OUTPUT",
            "done": False,
            "next_command": "autocode --run-dir R --workspace W --resume-paused",
            "needs": {"kind": "resume", "confirmation_required": True},
        }
        self.server.step.spawn = agent_step.in_process
        with (
            mock.patch.object(agent_step.taskrun.TaskRun, "status", side_effect=[time_paused, running, running]),
            mock.patch.object(agent_step.taskrun.TaskRun, "resume_paused", return_value=running) as resume,
            mock.patch.object(agent_step.taskrun.TaskRun, "advance_until_input", return_value=running),
        ):
            reply = self.call(
                "autocode_respond",
                action="resume",
                max_seconds=86400,
                expected_recovery_token="recovery-v1:mcp",
            )
        self.assertFalse(reply.get("isError"), reply)
        resume.assert_called_once_with(max_seconds=86400, expected_recovery_token="recovery-v1:mcp")

        with (
            mock.patch.object(agent_step.taskrun.TaskRun, "status", side_effect=[milestone_paused, running, running]),
            mock.patch.object(agent_step.taskrun.TaskRun, "resume_paused", return_value=running) as resume,
            mock.patch.object(agent_step.taskrun.TaskRun, "advance_until_input", return_value=running),
        ):
            reply = self.call("autocode_respond", action="resume", max_milestone_seconds=10800, token="recovery-v1:ms")
        self.assertFalse(reply.get("isError"), reply)
        resume.assert_called_once_with(max_milestone_seconds=10800, expected_recovery_token="recovery-v1:ms")

        with (
            mock.patch.object(agent_step.taskrun.TaskRun, "status", side_effect=[invalid_output, running, running]),
            mock.patch.object(agent_step.taskrun.TaskRun, "resume_paused", return_value=running) as resume,
            mock.patch.object(agent_step.taskrun.TaskRun, "advance_until_input", return_value=running),
        ):
            reply = self.call("autocode_respond", action="resume")
        self.assertFalse(reply.get("isError"), reply)
        resume.assert_called_once_with()

        with mock.patch.object(agent_step.taskrun.TaskRun, "status", return_value=time_paused):
            missing = self.call("autocode_respond", action="resume", max_seconds=86400)
            self.assertTrue(missing["isError"])
            self.assertIn("recovery token", missing["content"][0]["text"])
            bad_type = self.call("autocode_respond", action="resume", max_seconds=True, token="recovery-v1:mcp")
            self.assertTrue(bad_type["isError"])

    def test_one_call_waits_less_than_a_clients_tool_limit_whatever_it_asks(self):
        # #4360: an agent asked for 100 seconds, Claude Code ended the call at 60 and the agent misread the run.
        for asked, waited in ((0, 0), (20, 20), (100, mcp.MAX_CALL_WAIT_SECONDS), (3600, mcp.MAX_CALL_WAIT_SECONDS)):
            with (
                self.subTest(asked=asked),
                mock.patch.object(
                    agent_step.AgentStep, "status", autospec=True, return_value={"working": True}
                ) as status,
            ):
                self.assertFalse(self.call("autocode_status", wait_seconds=asked).get("isError"))
                self.assertEqual(waited, status.call_args.kwargs["wait"])
        self.assertLess(mcp.MAX_CALL_WAIT_SECONDS, 60)
        self.assertIn("After a call that timed out, failed or was interrupted, call autocode_status", mcp.INSTRUCTIONS)

    def test_a_refusal_is_a_tool_result_the_agent_reads(self):
        refusals = {
            "no AutoCode run yet": self.call("autocode_status"),
            "brief must be a nonempty string": self.call("autocode_start", brief="  "),
            "takes no options": self.call("autocode_start", brief="Build it", options=["--engine", "opencode"]),
            "action must be one of": self.call("autocode_respond", action="approve_everything"),
            "full must be true or false": self.call("autocode_status", full="yes"),
            "wait_seconds must be a number": self.call("autocode_status", wait_seconds=-1),
            "working must be true or false": self.call("autocode_changes", working="yes"),
            "answers must map each question id": self.call("autocode_respond", action="answer", answers={"a": 1}),
            "context applies only to start or follow_up": self.call(
                "autocode_respond", action="approve_plan", token="t", context="notes"
            ),
            "workspace must be a project folder": self.call("autocode_status", workspace=" "),
        }
        for reason, result in refusals.items():
            with self.subTest(reason=reason):
                self.assertTrue(result["isError"], result)
                self.assertIn(reason, result["content"][0]["text"])
        self.assertFalse((self.workspace / ".autocode").exists(), "no refused call starts a run")

    def test_ac2_instructions_dispatch_straight_to_start_without_exploring(self):
        phrases = (
            "without exploring or reading the repository first",
            "a preliminary fix",
            "inspects the repository itself",
            "Do not call autocode_runs, run autocode setup or fetch a GitHub issue before autocode_start",
        )
        for phrase in phrases:
            with self.subTest(source="INSTRUCTIONS", phrase=phrase):
                self.assertIn(phrase, mcp.INSTRUCTIONS)
        (response,) = self.exchange(self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}))
        instructions = response["result"]["instructions"]
        for phrase in phrases:
            with self.subTest(source="initialize", phrase=phrase):
                self.assertIn(phrase, instructions)

    def test_ac5_instructions_forbid_edits_before_a_run_starts(self):
        self.assertIn("edit files", mcp.INSTRUCTIONS)
        self.assertIn("before starting a run", mcp.INSTRUCTIONS)
        self.assertIn("while a run is working", mcp.INSTRUCTIONS)

    def test_ac7_instructions_offer_the_default_reply_in_one_answers_call(self):
        self.assertIn('"default"', mcp.INSTRUCTIONS)
        self.assertIn("use the recommended defaults", mcp.INSTRUCTIONS)
        self.assertIn("one answers call", mcp.INSTRUCTIONS)
        self.assertIn("needs.resolver_token", mcp.INSTRUCTIONS)
        self.assertIn("proposed_default is empty", mcp.INSTRUCTIONS)

    def test_ac9_instructions_keep_the_persons_decisions_and_the_parked_inspection(self):
        for phrase in (
            "While needs.kind is answer or approve_plan",
            "read the repository and discuss freely",
            "never choose for them",
            "Start a run, or a check, only when the person asks for AutoCode",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, mcp.INSTRUCTIONS)

    def test_the_instructions_say_what_a_start_carries_and_whose_reply_default_is(self):
        for phrase in (
            "When the person asks to delegate a task to AutoCode, dispatch straight to autocode_start with their "
            "request, the earlier conversation and the terminal output or stack trace already visible, without "
            "exploring or reading the repository first or attempting a preliminary fix beforehand: "
            "Requirements inspects the repository itself.",
            "Never edit files in the workspace before starting a run or while a run is working in it.",
            'Tell the person they can reply "default" (as well as "use the recommended defaults" or their own words) '
            "to accept the recommended defaults of every question that carries a non-empty proposed_default: "
            '"default" is their reply, never one you give when they say nothing.',
            'When the person replies "default" or explicitly asks to use the recommended defaults, pass each '
            "question's non-empty proposed_default in one answers call under needs.resolver_token from the view they "
            "saw (and ask them for any question whose proposed_default is empty).",
            "second_vendor.line",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, mcp.INSTRUCTIONS)

    def test_ac5_mcp_refuses_an_earlier_plans_approval_as_agent_step_does(self):
        run_dir = self.workspace / background.RUNS / "r1"
        run_dir.mkdir(parents=True)
        (run_dir / "state.json").write_text("{}", encoding="utf-8")
        step = agent_step.AgentStep(self.workspace, caller="mcp")
        self.server = mcp.Server(step, "test")
        view = {
            "status": "AWAITING_GOAL_APPROVAL",
            "done": False,
            "needs": {"kind": "approve_plan", "token": "r3:bbb"},
        }
        raw_refusal = agent_step.TaskRunError(
            "approve plan exited 2: Input rejected: Approve only the current displayed draft token; "
            "show the goal again\nAUTOCODE_APPROVE_GOAL_TOKEN=- autocode --run-dir R --approve-goal -"
        )
        for token in ("r2:aaa", "r3:wrong"):
            with (
                self.subTest(token=token),
                mock.patch.object(agent_step.TaskRun, "status", return_value=view),
                mock.patch.object(agent_step.TaskRun, "approve_plan", side_effect=raw_refusal) as approve,
                mock.patch.object(background, "launch") as launch,
            ):
                with self.assertRaises(agent_step.StepError) as error:
                    step.respond("approve_plan", token=token, run_dir=run_dir)
                result = self.call("autocode_respond", action="approve_plan", token=token, run_dir=str(run_dir))
                self.assertTrue(result["isError"], result)
                message = result["content"][0]["text"]
                self.assertEqual(str(error.exception), message)
                approve.assert_not_called()
                launch.assert_not_called()
                self.assertRegex(message, r"\br3\b")
                if token == "r2:aaa":
                    self.assertRegex(message, r"\br2\b")
                    self.assertIn("earlier version", message.lower())
                else:
                    self.assertNotIn("earlier version", message.lower())
                self.assertIn("status", message.lower())
                self.assertNotIn("approve plan exited", message)
                self.assertNotIn("AUTOCODE_APPROVE_GOAL_TOKEN", message)

    def test_ac16_mcp_reads_a_listed_worktree_run_by_its_row_workspace(self):
        project = self.workspace / "P1"
        worktree = project / ".autocode" / "worktrees" / "t1"
        unlisted = worktree.with_name("unlisted")
        unlisted.mkdir(parents=True)
        run_dir = worktree / background.RUNS / "r1"
        run_dir.mkdir(parents=True)
        (run_dir / "state.json").write_text(json.dumps({"workspace": str(worktree)}), encoding="utf-8")
        spawn = mock.Mock(return_value=os.getpid())
        background.launch(project, project / background.RUNS / "r1", {"operation": "start"}, ["drive"], {}, spawn)

        server_project = self.workspace / "P2"
        server_project.mkdir()
        step = agent_step.AgentStep(server_project, caller="mcp", spawn=spawn)
        self.server = mcp.Server(step, "test")
        listing = {"runs": [{"workspace": str(worktree), "run_dir": str(run_dir)}]}
        view = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        with (
            mock.patch.object(step, "runs", return_value=listing) as runs,
            mock.patch.object(agent_step.TaskRun, "status", return_value=view),
        ):
            read = self.call("autocode_status", workspace=str(worktree), run_dir=str(run_dir))
            self.assertFalse(read["isError"], read)
            self.assertEqual(str(run_dir), read["structuredContent"]["run_dir"])
            self.assertTrue(read["structuredContent"]["working"])
            refused = self.call("autocode_status", workspace=str(unlisted), run_dir=str(run_dir))
            self.assertTrue(refused["isError"], refused)
            self.assertIn("is not a project AutoCode has run in", refused["content"][0]["text"])
        self.assertIn(mock.call("all"), runs.call_args_list)
        spawn.assert_called_once()

    def test_mcp_tool_content_is_compact_json_and_accepts_moved_worktree_run_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            ws = Path(folder).resolve()
            moved = ws / ".autocode" / "worktrees" / "lane-1" / ".autocode" / "runs" / "run-1"
            moved.mkdir(parents=True)
            (moved / "state.json").write_text(
                json.dumps({"workspace": str(moved.parent.parent.parent)}), encoding="utf-8"
            )
            step = agent_step.AgentStep(ws, caller="mcp", spawn=agent_step.in_process)
            server = mcp.Server(step, "test")
            view = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}, "second_vendor": None}
            with mock.patch.object(agent_step.TaskRun, "status", return_value=view):
                result = server.call("autocode_status", {"run_dir": str(moved)})
            self.assertFalse(result["isError"])
            raw_text = result["content"][0]["text"]
            self.assertNotIn("\n  ", raw_text)
            self.assertEqual(result["structuredContent"], json.loads(raw_text))
            self.assertEqual(str(moved), result["structuredContent"]["run_dir"])


class StdioServerTests(unittest.TestCase):
    """One fake run through `python tools/autocode_mcp.py` over stdio, with the offline fixture provider."""

    def setUp(self):
        self.workspace, self.env = fixture_workspace(self)
        self.calls = count_provider_calls(self, self.env)
        self.hold = hold_the_provider(self, self.env)
        self.server = subprocess.Popen(
            [sys.executable, str(SERVER), "--workspace", str(self.workspace), "--", *FIXTURE_OPTIONS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, **self.env},
        )
        self.addCleanup(self.stop)
        watchdog = threading.Timer(600, self.server.kill)
        watchdog.start()
        self.addCleanup(watchdog.cancel)
        self.ids = itertools.count(1)

    def stop(self):
        if self.server.poll() is None:
            self.server.stdin.close()  # the end of input ends the server
            try:
                self.server.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait()
        self.server.stdout.close()
        self.server.stderr.close()

    def send(self, message):
        self.server.stdin.write(json.dumps(message) + "\n")
        self.server.stdin.flush()

    def request(self, method, params):
        ident = next(self.ids)
        self.send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        line = self.server.stdout.readline()
        if not line:
            self.fail(f"the server stopped: {self.server.wait()} {self.server.stderr.read()}")
        response = json.loads(line)
        self.assertEqual(ident, response["id"])
        return response["result"]

    def call(self, name, **arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def notified_call(self, name, token, **arguments):
        """A call that asked for progress: the notifications sent before its response, and the response."""
        ident = next(self.ids)
        params = {"name": name, "arguments": arguments, "_meta": {"progressToken": token}}
        self.send({"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": params})
        notices = []
        while True:
            line = self.server.stdout.readline()
            if not line:
                self.fail(f"the server stopped: {self.server.wait()} {self.server.stderr.read()}")
            message = json.loads(line)
            if message.get("id") == ident:
                return notices, message["result"]
            notices.append(message)

    def view(self, name, **arguments):
        result = self.call(name, **arguments)
        self.assertFalse(result["isError"], result["content"][0]["text"])
        self.assertEqual(result["structuredContent"], json.loads(result["content"][0]["text"]))
        return result["structuredContent"]

    def settled(self, view, **where):
        """``view``, or the next stop: one call waits at most MAX_CALL_WAIT_SECONDS, below a client's tool limit
        (#4360), so an agent calls autocode_status again while the run works."""
        for _ in range(12):
            if not view["working"]:
                return view
            view = self.view("autocode_status", wait_seconds=mcp.MAX_CALL_WAIT_SECONDS, **where)
        self.fail(f"the run did not stop: {view}")

    def refusal(self, name, **arguments):
        result = self.call(name, **arguments)
        self.assertTrue(result["isError"], result)
        return result["content"][0]["text"]

    def test_an_agent_drives_one_fake_run_from_its_request_to_its_evidence(self):
        client = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}
        self.assertEqual("2025-06-18", self.request("initialize", client)["protocolVersion"])
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(TOOL_NAMES, [tool["name"] for tool in self.request("tools/list", {})["tools"]])

        # The start returns while the run works (#3984): the held provider keeps it working.
        started = self.view("autocode_start", brief=BRIEF)
        self.assertTrue(started["working"], started)
        self.assertTrue(self.view("autocode_status", wait_seconds=1)["working"])
        # A waiting call tells a client that asked where the run stands while it waits.
        notices, waited = self.notified_call("autocode_status", 7, wait_seconds=7)
        self.assertTrue(waited["structuredContent"]["working"])
        self.assertGreaterEqual(len(notices), 1, notices)
        self.assertEqual({"notifications/progress"}, {notice["method"] for notice in notices})
        self.assertEqual(7, notices[0]["params"]["progressToken"])
        self.assertTrue(all(notice["params"]["message"] for notice in notices), notices)
        self.assertIn("still working", self.refusal("autocode_respond", action="continue"))
        self.hold.unlink()
        planned = self.settled(self.view("autocode_status", wait_seconds=250))
        # Clear Requirements handoffs from an MCP client advance straight to plan approval without a redundant
        # understanding-confirmation stop, while keeping spec-first acceptance tests.
        self.assertEqual(started["run_dir"], planned["run_dir"])
        self.assertEqual((False, "approve_plan"), (planned["working"], planned["needs"]["kind"]), planned)
        self.assertEqual(
            ("your_decision", "Your decision"), (planned["pause_category"], planned["pause_category_label"])
        )
        self.assertIn("--approve-goal", planned["next_command"])
        assert_person_plan(self, planned)
        self.assertEqual(planned["needs"], self.view("autocode_status")["needs"])

        stale = self.refusal("autocode_respond", action="approve_plan", token="stale")
        self.assertIn(planned["needs"]["token"].split(":", 1)[0], stale)
        self.assertIn("status", stale)
        self.assertNotIn("approve plan exited", stale)
        self.assertNotIn("--approve-goal", stale)
        self.assertIn("person's to decide", self.refusal("autocode_respond", action="continue"))
        self.assertIn("not current", self.refusal("autocode_evidence"))
        worktree = in_own_worktree(self, planned, self.workspace)
        self.assertFalse((worktree / "greet.py").exists(), "nothing is built before the person approves")

        done = self.settled(
            self.view("autocode_respond", action="approve_plan", token=planned["needs"]["token"], wait_seconds=250)
        )
        self.assertEqual(("TASK_COMPLETE", True, None), (done["status"], done["done"], done["next_command"]), done)
        self.assertEqual(planned["run_dir"], done["run_dir"])
        self.assertTrue((worktree / "greet.py").is_file())
        self.assertFalse((self.workspace / "greet.py").exists(), "the person's folder is not changed")
        report = self.view("autocode_evidence")
        self.assertEqual("current", report["availability"])
        self.assertTrue(report["markdown"].startswith("## AutoCode evidence"))
        self.assertTrue(Path(report["markdown_path"]).is_file())
        self.assertEqual({"mcp"}, callers(done["run_dir"]))

    def test_ac14_mcp_cross_conversation_journey_agrees_with_step_and_cli(self):
        import autocode_taskrun as taskrun

        client = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}
        self.request("initialize", client)
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        # Start, then poll status at once while working: no refusal.
        started = self.view("autocode_start", brief=BRIEF)
        self.assertTrue(started["working"], started)
        polled = self.view("autocode_status")
        self.assertEqual((started["run_dir"], True), (polled["run_dir"], polled["working"]), polled)
        self.hold.unlink()

        plan_a = self.settled(
            self.view("autocode_status", run_dir=started["run_dir"], wait_seconds=250), run_dir=started["run_dir"]
        )
        self.assertEqual((False, "approve_plan"), (plan_a["working"], plan_a["needs"]["kind"]), plan_a)
        token_a = plan_a["needs"]["token"]
        run_1 = plan_a["run_dir"]
        worktree_1 = in_own_worktree(self, plan_a, self.workspace)
        moved_1 = str(worktree_1 / ".autocode" / "runs" / Path(run_1).name)

        # Revise with "Sort by date instead" -> plan B with a new token.
        plan_b = self.settled(
            self.view(
                "autocode_respond", action="revise_plan", text="Sort by date instead", run_dir=run_1, wait_seconds=250
            ),
            run_dir=run_1,
        )
        self.assertEqual((False, "approve_plan"), (plan_b["working"], plan_b["needs"]["kind"]), plan_b)
        token_b = plan_b["needs"]["token"]
        self.assertNotEqual(token_a, token_b)
        rev_a, rev_b = agent_step._revision(token_a), agent_step._revision(token_b)
        self.assertGreater(rev_b, rev_a)

        # A's token is refused as in item 3; plan B still waits.
        stale = self.refusal("autocode_respond", action="approve_plan", token=token_a, run_dir=run_1)
        self.assertIn("earlier version", stale.lower())
        self.assertIn(f"r{rev_a}", stale)
        self.assertIn(f"r{rev_b}", stale)
        self.assertIn("status", stale.lower())
        for internal in ("approve plan exited", "--approve-goal", "AUTOCODE_APPROVE_GOAL_TOKEN"):
            self.assertNotIn(internal, stale)
        self.assertEqual(token_b, self.view("autocode_status", run_dir=run_1)["needs"]["token"])

        # status and continue while the plan waits change nothing (same token, zero provider calls).
        before_reads = self.calls()
        self.assertEqual(token_b, self.view("autocode_status", run_dir=run_1)["needs"]["token"])
        refused_continue = self.refusal("autocode_respond", action="continue", run_dir=run_1)
        self.assertIn("person's to decide", refused_continue)
        self.assertIn("autocode_respond", refused_continue)
        self.assertNotIn(plan_b["next_command"], refused_continue)
        self.assertEqual(token_b, self.view("autocode_status", run_dir=run_1)["needs"]["token"])
        self.assertEqual(before_reads, self.calls())

        # Approve B, re-send B's approval while working and once finished -> already_done, one Builder stage.
        self.hold.write_text("hold", encoding="utf-8")
        approved = self.view("autocode_respond", action="approve_plan", token=token_b, run_dir=run_1)
        self.assertTrue(approved["working"], approved)
        repeat_working = self.view("autocode_respond", action="approve_plan", token=token_b, run_dir=run_1)
        self.assertTrue(repeat_working["working"], repeat_working)
        self.assertEqual(
            ("approve_plan", rev_b),
            (repeat_working["already_done"]["action"], repeat_working["already_done"]["revision"]),
        )
        self.hold.unlink()

        done = self.settled(self.view("autocode_status", run_dir=run_1, wait_seconds=250), run_dir=run_1)
        self.assertEqual(("TASK_COMPLETE", True, False), (done["status"], done["done"], done["working"]), done)
        repeat_done = self.view("autocode_respond", action="approve_plan", token=token_b, run_dir=run_1)
        self.assertEqual(repeat_working["already_done"], repeat_done["already_done"])

        events = [
            json.loads(line)
            for line in (Path(moved_1) / "activity.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        builders = [
            entry for entry in events if entry.get("event") == "stage_started" and entry.get("stage") == "builder"
        ]
        self.assertEqual(1, len(builders), events)

        # Second run in the same workspace, then fresh session reads runs and status with zero provider calls.
        second = self.settled(
            self.view("autocode_start", brief="Add a second greeting helper. " + BRIEF, wait_seconds=250)
        )
        second = self.settled(
            self.view("autocode_status", run_dir=second["run_dir"], wait_seconds=250), run_dir=second["run_dir"]
        )
        self.assertEqual((False, "approve_plan"), (second["working"], second["needs"]["kind"]), second)
        run_2 = second["run_dir"]
        worktree_2 = in_own_worktree(self, second, self.workspace)
        moved_2 = str(worktree_2 / ".autocode" / "runs" / Path(run_2).name)

        settled_calls = self.calls()
        fresh_step = agent_step.AgentStep(self.workspace, env=self.env)
        self.assertIsNone(fresh_step.run_dir)
        mcp_runs = self.view("autocode_runs", show="all")
        by_dir = {row["run_dir"]: row for row in mcp_runs["runs"]}
        self.assertEqual({moved_1, moved_2}, set(by_dir))
        self.assertEqual(done["worktree"]["branch"], by_dir[moved_1]["branch"])
        self.assertEqual(
            {"revision": rev_b, "approved_at": repeat_done["already_done"]["approved_at"]},
            by_dir[moved_1]["approved_plan"],
        )
        self.assertEqual(second["worktree"]["branch"], by_dir[moved_2]["branch"])
        self.assertIsNone(by_dir[moved_2]["approved_plan"])
        self.assertEqual(mcp_runs["runs"], fresh_step.runs("all")["runs"])

        mcp_1 = self.view("autocode_status", run_dir=moved_1, workspace=by_dir[moved_1]["workspace"])
        mcp_2 = self.view("autocode_status", run_dir=moved_2, workspace=by_dir[moved_2]["workspace"])
        step_1 = fresh_step.status(moved_1)
        step_2 = fresh_step.status(moved_2)
        self.assertEqual(settled_calls, self.calls(), "reading runs and status must launch zero provider calls")

        env = {**os.environ, **self.env}
        for run_dir, mcp_summary, step_summary in ((moved_1, mcp_1, step_1), (moved_2, mcp_2, step_2)):
            cli_view = json.loads(
                subprocess.check_output(
                    [
                        *taskrun.AUTOCODE,
                        "--run-dir",
                        run_dir,
                        "--workspace",
                        by_dir[run_dir]["workspace"],
                        "--status",
                        "--json",
                    ],
                    env=env,
                    text=True,
                )
            )["view"]
            for summary in (mcp_summary, step_summary):
                self.assertEqual(run_dir, summary["run_dir"])
                self.assertEqual(cli_view["status"], summary["status"])
                self.assertEqual(cli_view["done"], summary["done"])
                self.assertEqual(cli_view["needs"], summary["needs"])
                self.assertEqual(cli_view["next_command"], summary["next_command"])


class DesignCritiqueMcpTests(unittest.TestCase):
    """#4629: MCP routes unpinned design critiques to design and keeps pinned review-only mode."""

    def test_mcp_routes_unpinned_design_critique_to_design_while_pinned_review_keeps_review_only(self):
        import shutil

        # 1. Unpinned design-review-sound with scripted wrong job="review" -> MCP status/evidence report design.
        ws, env, flags, brief = design_review_workspace(self, "design-review-sound", forced_job="review")
        fake_bindir = Path(env["PATH"].split(os.pathsep)[0])
        with mock.patch.dict(os.environ, env):
            self.assertEqual(fake_bindir, Path(shutil.which("codex") or "").parent)
            step = agent_step.AgentStep(ws, tuple(flags), caller="mcp", env=env, spawn=agent_step.in_process)
            server = mcp.Server(step, "test")

            started = server.call("autocode_start", {"brief": brief, "wait_seconds": 30})
            self.assertFalse(started["isError"], started)
            planned = started["structuredContent"]
            self.assertEqual(("approve_plan", "design"), (planned["needs"]["kind"], planned["workflow"]), planned)

            approved = server.call(
                "autocode_respond",
                {
                    "action": "approve_plan",
                    "token": planned["needs"]["token"],
                    "run_dir": planned["run_dir"],
                    "wait_seconds": 30,
                },
            )
            self.assertFalse(approved["isError"], approved)
            done = approved["structuredContent"]
            self.assertEqual(("TASK_COMPLETE", True, "design"), (done["status"], done["done"], done["workflow"]), done)
            evidence = server.call("autocode_evidence", {"run_dir": done["run_dir"]})
            self.assertFalse(evidence["isError"], evidence)
            self.assertIn("TASK_COMPLETE (design).", evidence["structuredContent"]["markdown"])

        # 2. Explicitly pinned workflow="review" on a design proposal stays Review only with review/findings.json.
        ws2, env2, flags2, brief2 = design_review_workspace(self, "design-review-sound", forced_job="design")
        ref_dir = ws2.parent / "mcp-review-only-ref"
        (ref_dir / "review").mkdir(parents=True)
        (ref_dir / "review" / "findings.json").write_text(
            json.dumps(
                {
                    "verdict": "approve",
                    "change_under_review": "docs/design/charge-once.md",
                    "findings": [],
                    "tests_run": ["python3 -c \"import json; json.load(open('review/findings.json'))\""],
                }
            ),
            encoding="utf-8",
        )
        config_path = Path(env2["SCENARIO_FAKE_CONFIG"])
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.update(
            reference=str(ref_dir),
            paths=["review/findings.json"],
            check="python3 -c \"import json; json.load(open('review/findings.json')); print('ok')\"",
        )
        config_path.write_text(json.dumps(config), encoding="utf-8")

        fake_bindir2 = Path(env2["PATH"].split(os.pathsep)[0])
        with mock.patch.dict(os.environ, env2):
            self.assertEqual(fake_bindir2, Path(shutil.which("codex") or "").parent)
            step2 = agent_step.AgentStep(ws2, tuple(flags2), caller="mcp", env=env2, spawn=agent_step.in_process)
            server2 = mcp.Server(step2, "test")
            started2 = server2.call("autocode_start", {"brief": brief2, "workflow": "review", "wait_seconds": 30})
            self.assertFalse(started2["isError"], started2)
            planned2 = started2["structuredContent"]
            self.assertEqual(("approve_plan", "review"), (planned2["needs"]["kind"], planned2["workflow"]), planned2)
            approved2 = server2.call(
                "autocode_respond",
                {
                    "action": "approve_plan",
                    "token": planned2["needs"]["token"],
                    "run_dir": planned2["run_dir"],
                    "wait_seconds": 30,
                },
            )
            self.assertFalse(approved2["isError"], approved2)
            done2 = approved2["structuredContent"]
            self.assertEqual(
                ("TASK_COMPLETE", True, "review"), (done2["status"], done2["done"], done2["workflow"]), done2
            )
            state2 = json.loads((Path(done2["run_dir"]) / "state.json").read_text(encoding="utf-8"))
            self.assertTrue(state2["settings"]["review_only"])
            self.assertEqual(("review", "user"), (state2["workflow"]["kind"], state2["workflow"]["source"]))
            self.assertTrue((ws2 / "review" / "findings.json").is_file())


if __name__ == "__main__":
    unittest.main()
