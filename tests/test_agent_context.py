"""Outer-agent investigation context stays advisory and out of human source obligations."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_acceptance_tests as acceptance
import autocode_acceptance_tests_job as acceptance_tests_job
import autocode_agent_context as agent_context
import autocode_args as cli_args
import autocode_brief_obligations as brief_obligations
import autocode_follow_up as follow_up
import autocode_goals as goals
import autocode_replay_recording as replay_recording
import autocode_requirement_cues as requirement_cues
import autocode_run_view as run_view
import autocode_source_log as source_log
import autocode_stage_context as stage_context
import autocode_support as support
import autocode_workflow as workflow
import ci_test_selection
from goal_fixtures import approve_fixture
from units import autoplanner

_HYPOTHESIS_CONTEXT = "- Hypothesis: pricing.py:2 converts pct / 100 with int()"
_EXECUTION_RULE = "the approved plan wins over outer_agent_context"
_PLANNING_RULE = "outer_agent_context holds non-authoritative background"


def _init_git(root: Path) -> None:
    git = ["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.test"]
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "pricing.py").write_text("def tax(amount, pct):\n    return int(pct / 100) * amount\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)


def _make_state(
    workspace: Path,
    *,
    brief: str = "Fix tax() when --tax 8 is passed for amount 100.",
    outer_context: str | None = _HYPOTHESIS_CONTEXT,
) -> dict:
    settings: dict = {
        "engine": "codex",
        "joint_planning": True,
        "spec_first": True,
        "agent_integration": True,
        "roles": {
            "requirements": {"model": "gpt-5.6-sol"},
            "planner": {"model": "gpt-5.6-sol"},
            "plan_reviewer": {"model": "gpt-6-astra"},
            "task_planner": {"model": "gpt-5.6-sol"},
            "builder": {"model": "gpt-5.6-terra"},
            "tester": {"model": "gpt-6-astra"},
        },
    }
    if outer_context is not None:
        settings["agent_context"] = outer_context
    state = {
        "version": 3,
        "task": brief,
        "workspace": str(workspace),
        "settings": settings,
        "answers": {},
        "brief_feedback": [],
        "user_events": [],
        "planning": {},
        "stages": [],
    }
    source_log.seed(state)
    return state


class AgentContextUnitTests(unittest.TestCase):
    def test_assistance_is_bound_to_the_next_builder_attempt(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _init_git(root)
            state = _make_state(root)
            state.update(
                status="RUNNING",
                phase="BUILDING",
                next_stage="builder",
                current_task={"id": "task"},
                goal_contract={"hash": "approved"},
            )
            self.assertFalse(agent_context.offer_assistance(state, "m", root))
            state["builder_retry_decisions"] = [
                {"action": "retry", "reason": "Missing assertion", "milestone_key": "m"}
            ]
            state["settings"]["agent_integration"] = False
            self.assertFalse(agent_context.offer_assistance(state, "m", root))
            state["settings"]["agent_integration"] = True
            self.assertTrue(agent_context.offer_assistance(state, "m", root))
            need = agent_context.assistance_need(state)
            token, revision = need["resolver_token"], need["source_revision"]
            advice = ["assist=Assert the tax amount."]
            for answers, key, source in (
                (advice, "old", revision),
                (advice, token, "changed"),
                (advice * 2, token, revision),
                (["assist= "], token, revision),
                (["ask=ok"], token, revision),
                (["assist=ask-human: "], token, revision),
            ):
                with self.assertRaises(ValueError):
                    agent_context.answer_assistance(state, answers, key, source)
            agent_context.answer_assistance(state, advice, token, revision)
            self.assertFalse(agent_context.offer_assistance(state, "m", root))
            with self.assertRaises(ValueError):
                agent_context.answer_assistance(state, advice, token, revision)
            prompt, _ = stage_context.context_packet(state, "builder", root / "state.json")
            self.assertIn("Assert the tax", prompt)
            self._assert_execution_context_delivered(prompt)
            self.assertEqual(_HYPOTHESIS_CONTEXT, agent_context.for_stage(state, "tester"))
            state["stages"].append({"stage": "builder"})
            self.assertEqual(_HYPOTHESIS_CONTEXT, agent_context.for_stage(state, "builder"))

    def test_an_unreachable_provider_asks_for_help_before_a_third_call(self):
        """2026-12-31 live run: every call on OpenCode via gocode ended before the provider's first event
        (network or VPN down). AutoCode made seven such calls over fifty minutes (retries, report repairs
        of a report that never existed, the Resolver and the Investigator), then ended the run without
        asking anyone. Two silent calls on one connection now ask the calling agent, or the person when
        no agent is attached, before a third is launched; the answer lets the next call launch."""

        def call(at, phase="before_first_event", engine="opencode", provider="gocode", **more):
            return {
                "stage": "requirements_gather",
                "finished_at": at,
                "engine": engine,
                "provider": provider,
                "stall_phase": phase,
                "timed_out": True,
                "rejected": True,
                **more,
            }

        launch = {"stage": "requirements_gather_report_repair", "engine": "opencode", "provider": "gocode"}
        state = {
            "workspace": "/w",
            "status": "RUNNING",
            "phase": "DISCOVERING",
            "next_stage": "requirements_gather",
            "settings": {"agent_integration": True},
            "stages": [call("13:02"), {"stage": "resolver", "engine": "runner", "finished_at": "13:02"}],
        }
        self.assertIsNone(agent_context.ask_for_connection(state, launch), "one silent call is retried")
        for other in (
            call("13:12", phase="during_reasoning_or_output"),
            call("13:12", provider="other"),
            call("13:12", engine="codex", provider=None),
            # A person's Stop now, or the cost cap, ended the call: not the provider's silence.
            call("13:12", timeout_kind="person"),
            call("13:12", timeout_kind="cost"),
        ):
            with self.subTest(other=other):
                self.assertIsNone(
                    agent_context.ask_for_connection({**state, "stages": [*state["stages"], other]}, launch)
                )
        child = {**state, "parent_run": "/parent", "stages": [*state["stages"], call("13:12")]}
        self.assertIsNone(agent_context.ask_for_connection(child, launch), "a parallel Builder's parent asks")
        state["stages"].append(call("13:12"))
        reason = agent_context.ask_for_connection(state, launch)
        self.assertIn("cannot reach the model provider gocode", reason)
        self.assertIn("VPN", reason)
        self.assertEqual((agent_context.ASSISTANCE, reason), (state["status"], state["stop_reason"]))
        need = agent_context.assistance_need(state)
        self.assertEqual(
            ("answer", "connection", "outer_agent"), (need["kind"], need["request_kind"], need["audience"])
        )
        self.assertEqual("assist", need["questions"][0]["id"])
        self.assertIn("ask-human:", need["questions"][0]["question"])
        token = need["resolver_token"]
        for answers, key in ((["assist=retry"], "old"), (["clarification=retry"], token), (["assist= "], token)):
            with self.subTest(answers=answers, key=key), self.assertRaises(ValueError):
                agent_context.answer_assistance(state, answers, key, "any revision")
        # Only the person can switch on the VPN: the agent relays the question, and the person's answer resumes.
        agent_context.answer_assistance(state, ["assist=ask-human: Is your VPN on?"], token, "rev")
        need = agent_context.assistance_need(state)
        self.assertEqual(("human", "clarification"), (need["audience"], need["questions"][0]["id"]))
        self.assertEqual("Is your VPN on?", need["questions"][0]["question"])
        self.assertEqual(agent_context.ASSISTANCE, state["status"])
        # The command shown to a person reads the token back with "-" (--resolver-token -).
        agent_context.answer_assistance(state, ["clarification=It is on now"], "-", "edited source")
        self.assertEqual(("RUNNING", "DISCOVERING"), (state["status"], state["phase"]))
        self.assertIsNone(agent_context.ask_for_connection(state, launch), "the answer lets the next call launch")
        state["stages"].append(call("13:25"))
        self.assertIsNone(agent_context.ask_for_connection(state, launch), "one new silent call is retried")
        state["stages"].append(call("13:35"))
        self.assertIsNotNone(agent_context.ask_for_connection(state, launch), "two new silent calls ask again")
        # A request about another connection does not reset this one's count (a second vendor checks the run).
        mixed = {
            **state,
            "status": "RUNNING",
            "stages": [call("14:00"), call("14:01", engine="codex", provider=None), call("14:02")],
            "agent_assistance": [{"kind": agent_context.CONNECTION, "connection": ["codex", None], "stage_count": 2}],
        }
        self.assertIsNotNone(agent_context.ask_for_connection(mixed, launch))
        # Every question in the status view carries the fields the status schema requires.
        question = run_view.needs(state)["questions"][0]
        self.assertTrue({"id", "question", "why", "options", "proposed_default", "allow_custom"} <= set(question))
        # With no agent attached, the person is asked directly.
        alone = {**state, "settings": {}, "agent_assistance": [], "status": "RUNNING"}
        agent_context.ask_for_connection(alone, launch)
        self.assertEqual("human", agent_context.assistance_need(alone)["audience"])

    def test_builder_advice_survives_a_help_request_that_launched_nothing(self):
        advice = {
            "stage": "builder",
            "advice": "Assert the tax amount.",
            "plan_hash": "approved",
            "stage_count": 0,
            "task_id": "task",
        }
        state = {
            "settings": {},
            "stages": [],
            "goal_contract": {"hash": "approved"},
            "current_task": {"id": "task"},
            "agent_assistance": [advice, {"kind": agent_context.CONNECTION, "answer": "retry", "stage_count": 0}],
        }
        self.assertIn("Assert the tax amount.", agent_context.for_stage(state, "builder"))

    def test_load_validates_bounds_blank_utf8_and_stdin(self):
        self.assertIsNone(agent_context.load(text=None, path=None))
        self.assertEqual("- repro: pytest -q", agent_context.load(text="- repro: pytest -q", path=None))
        self.assertEqual(
            "stack trace line 1\nline 2",
            agent_context.load(text="-", path=None, stdin=io.StringIO("stack trace line 1\nline 2")),
        )
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "context.md"
            note.write_text("pricing.py:2 truncates pct/100 via int()\n", encoding="utf-8")
            self.assertEqual("pricing.py:2 truncates pct/100 via int()\n", agent_context.load(text=None, path=note))
            with self.assertRaisesRegex(ValueError, "cannot be combined"):
                agent_context.load(text="a", path=note)
        for bad in ("", "   \n\t "):
            with self.assertRaisesRegex(ValueError, "non-whitespace"):
                agent_context.normalize(bad)
        with self.assertRaisesRegex(ValueError, f"exceeds {agent_context.MAX_CHARS}"):
            agent_context.normalize("x" * (agent_context.MAX_CHARS + 1))

    def _assert_execution_context_delivered(self, prompt: str) -> None:
        self.assertIn('"outer_agent_context":', prompt)
        self.assertIn("pricing.py:2", prompt)
        self.assertIn(_EXECUTION_RULE, prompt)
        self.assertNotIn(_PLANNING_RULE, prompt)

    def test_ac1_builder_and_task_planner_receive_outer_context(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            state = _make_state(workspace)
            state_path = workspace / "state.json"
            for stage in ("builder", "plan_task"):
                with self.subTest(stage=stage):
                    prompt, _ = stage_context.context_packet(state, stage, state_path)
                    self._assert_execution_context_delivered(prompt)
            self.assertTrue(
                {"tests.test_agent_context", "tests.test_agent_step", "tests.test_mcp_server"}
                <= ci_test_selection.dependencies("tools/prompts/fragments/agent-context/execution.md")
            )

    def test_ac2_tester_receives_outer_context(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            state = _make_state(workspace)
            with self.subTest(stage="tester"):
                tester_prompt, _ = stage_context.context_packet(state, "tester", workspace / "state.json")
                self._assert_execution_context_delivered(tester_prompt)

            with self.subTest(stage="review_checkpoint"):
                run_dir = workspace / ".autocode/runs/fixture"
                run_dir.mkdir(parents=True)
                evidence = run_dir / "check.log"
                evidence.write_text("3 tests passed\n", encoding="utf-8")
                criteria = [
                    {"id": "C1", "criterion": "Contract holds", "status": "verified", "evidence": str(evidence)}
                ]
                wf_state = {
                    "version": 2,
                    "workspace": str(workspace),
                    "task": "Keep the exact course contract",
                    "status": "RUNNING",
                    "iteration": 5,
                    "sessions": {"task_planner": "a-session", "builder": "t-session", "tester": "s-session"},
                    "stages": [],
                    "history": [],
                    "acceptance_criteria": criteria,
                    "criteria_revision": support.digest(support.criteria_definition(criteria)),
                    "settings": {
                        "roles": {
                            r: {"model": f"model-{r}", "reasoning_effort": "high"}
                            for r in ("task_planner", "builder", "tester")
                        },
                        "context_soft_tokens": 1000,
                        "rotation_after_input_tokens": 1000000,
                        "headroom": {"enabled": False},
                    },
                    "next_stage": "builder",
                    "next_action": "repair the full cohort",
                }
                approve_fixture(wf_state, goals)
                wf_state["status"] = "PAUSED_REQUESTED"
                workflow.activate(wf_state, approval_source="explicit user approval fixture")
                wf_state["status"] = "RUNNING"
                wf_state["settings"]["agent_context"] = _HYPOTHESIS_CONTEXT
                self.assertTrue(workflow.enabled(wf_state))
                checkpoint_prompt, _ = stage_context.context_packet(
                    wf_state, "review_checkpoint", run_dir / "state.json"
                )
                self._assert_execution_context_delivered(checkpoint_prompt)

    def test_ac3_completion_reviewer_receives_outer_context(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            state = _make_state(workspace)
            prompt, _ = stage_context.context_packet(state, "review_completion", workspace / "state.json")
            self._assert_execution_context_delivered(prompt)

    def test_ac4_acceptance_test_writer_gets_no_outer_context(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            state = _make_state(workspace)
            state["goal_contract"] = {
                "hash": "approved-hash",
                "revision": 1,
                "approval_status": "approved",
                "body": {
                    "acceptance_criteria": [
                        {
                            "id": "AC1",
                            "criterion": "tax(100, 8) returns 8.",
                            "verification_method": "test: test_ac1_tax_returns_eight",
                            "human_review": False,
                            "sources": [{"source_id": "task:0", "quote": state["task"]}],
                        }
                    ],
                    "constraints": [],
                    "permission_boundaries": [],
                },
            }
            state["next_stage"] = "builder"
            acceptance.route(state)
            self.assertTrue(acceptance.job_cases(state))
            prompt, _ = acceptance_tests_job.prompt(state)
            self.assertNotIn("outer_agent_context", prompt)
            self.assertNotIn("pricing.py:2", prompt)

    def test_ac5_no_context_run_packets_have_no_outer_context(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            state = _make_state(workspace, outer_context=None)
            self.assertNotIn("agent_context", state["settings"])
            state_path = workspace / "state.json"
            for stage in ("builder", "tester", "review_completion"):
                with self.subTest(stage=stage):
                    prompt, _ = stage_context.context_packet(state, stage, state_path)
                    self.assertNotIn("outer_agent_context", prompt)
                    self.assertNotIn(_EXECUTION_RULE, prompt)

    def test_ac6_planning_stages_keep_outer_context_and_human_sources_exclude_it(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            brief = "Fix tax() when --tax 8 is passed for amount 100."
            outer = (
                "- Repro: `python -c 'import pricing; print(pricing.tax(100, 8))'` prints `0` instead of `8`.\n"
                "- Hypothesis: `pricing.py:2` converts `pct / 100` with `int()`, which must return `0` for `8`.\n"
                "- Suggested approach: use `decimal.Decimal` everywhere."
            )
            state = _make_state(workspace, brief=brief, outer_context=outer)

            # Human source obligations and checklists read ONLY the person's brief, never outer_agent_context.
            self.assertEqual([brief], [row["text"] for row in source_log.sources(state)])
            self.assertEqual([brief], [row["text"] for row in brief_obligations.sources(state)])
            self.assertEqual([brief], requirement_cues.source_texts(state))
            checklist = " ".join(row["sentence"] for row in requirement_cues.coverage_checklist(state))
            self.assertNotIn("decimal.Decimal", checklist)
            self.assertNotIn("Hypothesis", checklist)

            # Joint planning stages (Requirements, Planner, Plan Reviewer) receive outer_agent_context + planning rule.
            state_path = workspace / "state.json"
            for stage in ("requirements_gather", "draft_plan", "review_plan"):
                with self.subTest(stage=stage):
                    prompt, _ = autoplanner.context(state, stage, state_path)
                    self.assertIn('"outer_agent_context":', prompt)
                    self.assertIn("pricing.py:2", prompt)
                    self.assertIn(_PLANNING_RULE, prompt)

            # Non-joint discovery packet also receives outer_agent_context + planning rule.
            req_prompt, _ = stage_context.context_packet(state, "requirements_gather", state_path)
            self.assertIn('"outer_agent_context":', req_prompt)
            self.assertIn("pricing.py:2", req_prompt)
            self.assertIn(_PLANNING_RULE, req_prompt)

    def test_follow_up_archives_previous_outer_context_and_clears_or_replaces_it(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            state = {
                "status": "TASK_COMPLETE",
                "completed_at": "2026-11-30T20:00:00Z",
                "task": "Fix tax()",
                "workflow": {"kind": "bugfix", "then": "draft_plan"},
                "settings": {"agent_integration": True, "agent_context": "Turn 1 repro in pricing.py:2"},
                "stages": [],
                "user_events": [],
                "brief_feedback": [],
            }
            source_log.seed(state)

            # Follow-up without new outer context archives Turn 1's context and clears active outer context.
            follow_up.accept(state, "Also format amounts to two decimals.", workspace, "2026-11-30T20:05:00Z")
            self.assertIsNone(agent_context.current(state))
            self.assertEqual("Turn 1 repro in pricing.py:2", state["turns"][-1]["previous"]["agent_context"])

            # Next follow-up with fresh outer context installs the new context only.
            state["status"] = "TASK_COMPLETE"
            follow_up.accept(
                state,
                "Fix negative rounding too.",
                workspace,
                "2026-11-30T20:10:00Z",
                outer_context="- Repro: negative cents round toward zero in format.py:9",
            )
            self.assertEqual("- Repro: negative cents round toward zero in format.py:9", agent_context.current(state))
            self.assertNotIn("agent_context", state["turns"][-1]["previous"])

    def test_cli_accepts_agent_context_only_on_new_run_or_follow_up_and_replay_retains_it(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            _init_git(workspace)
            parsed, _ = cli_args.parse(
                None,
                ["Fix tax()", "--workspace", str(workspace), "--agent-context=- bullet repro"],
                cli_args.DEFAULT_ROLE_MODELS,
            )
            self.assertEqual("- bullet repro", parsed.agent_context)

            # Refused without a new run or --follow-up.
            for bad in (
                ["resume", "--workspace", str(workspace), "--agent-context", "notes"],
                ["--workspace", str(workspace), "--agent-context", "notes"],
                ["--brief", "-", "--agent-context", "-", "--workspace", str(workspace)],
            ):
                with (
                    self.subTest(argv=bad),
                    mock.patch("sys.stderr", new=io.StringIO()),
                    self.assertRaises(SystemExit) as stopped,
                ):
                    cli_args.parse(None, bad, cli_args.DEFAULT_ROLE_MODELS)
                self.assertEqual(2, stopped.exception.code)

        kept = replay_recording.launch_settings(
            {
                "engine": "codex",
                "roles": {"builder": {"model": "gpt-5.6-terra"}},
                "agent_integration": True,
                "agent_context": "pricing.py:2 repro",
            }
        )
        self.assertTrue(kept["agent_integration"])
        self.assertEqual("pricing.py:2 repro", kept["agent_context"])


if __name__ == "__main__":
    unittest.main()
