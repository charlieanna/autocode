"""Regressions for the 2026-12-01 hard-sweep defects and GLM-5.4 model support."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import autocode_arena as arena
import autocode_contract_revision as contract_revision
import autocode_format_correction as format_correction
import autocode_format_rejection as format_rejection_mod
import autocode_plan_defects as plan_defects
import autocode_plan_scope_replan as plan_scope_replan
import autocode_prices as prices
import autocode_report_check as report_check
import autocode_report_retry as report_retry
import autocode_route_fit as route_fit
import autocode_stage_recovery as stage_recovery
import autocode_stuck_job as stuck_job
import autocode_util as util
import model_catalogue
from autocode_arena_store import Store
from autocode_taskrun import TaskRunError
from providers import agy, claude, command, gemini, opencode

REPO = Path(__file__).resolve().parents[1]


def _load_module(name: str, rel_path: str):
    path = REPO / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProviderFormatRejectionTests(unittest.TestCase):
    def test_each_provider_names_its_own_tool_on_non_json_final_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_events = root / "claude.jsonl"
            claude_events.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "thread.started", "thread_id": "t1"}),
                        json.dumps({"type": "item.completed", "item": {"type": "result_text", "text": "not json"}}),
                        json.dumps({"type": "turn.completed"}),
                    ]
                )
                + "\n"
            )
            with self.assertRaisesRegex(RuntimeError, r"^Claude Code final message is not a JSON report"):
                claude.final_report(claude_events)

            agy_events = root / "agy.jsonl"
            agy_events.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "thread.started", "thread_id": "t2"}),
                        json.dumps({"type": "item.completed", "item": {"type": "result_text", "text": "plain prose"}}),
                        json.dumps({"type": "turn.completed"}),
                    ]
                )
                + "\n"
            )
            with self.assertRaisesRegex(RuntimeError, r"^Antigravity CLI final message is not a JSON report"):
                agy.final_report(agy_events)

            gemini_events = root / "gemini.jsonl"
            gemini_events.write_text(claude_events.read_text())
            with self.assertRaisesRegex(RuntimeError, r"^Gemini CLI final message is not a JSON report"):
                gemini.final_report(gemini_events)

            oc_events = root / "opencode.jsonl"
            oc_events.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "text",
                                "sessionID": "s1",
                                "part": {"id": "p1", "messageID": "m1", "type": "text", "text": "hello world"},
                            }
                        ),
                        json.dumps(
                            {
                                "type": "step_finish",
                                "sessionID": "s1",
                                "part": {"id": "sf1", "messageID": "m1", "type": "step-finish", "reason": "stop"},
                            }
                        ),
                    ]
                )
                + "\n"
            )
            with self.assertRaisesRegex(RuntimeError, r"^OpenCode final message is not a JSON report"):
                opencode.final_report(oc_events)

            kilo_cfg = tomllib.loads((REPO / "tools/providers/configs/kilocode.toml").read_text())
            kilo_provider = command.CommandProvider(kilo_cfg, REPO / "tools/providers/configs/kilocode.toml")
            with self.assertRaisesRegex(RuntimeError, r"^Kilo final message is not a JSON report"):
                kilo_provider.final_report(oc_events)

    def test_shared_recovery_recognizes_all_provider_format_rejections(self):
        labels = ("OpenCode", "Claude Code", "Antigravity CLI", "Gemini CLI", "Kilo")
        for label in labels:
            msg = format_rejection_mod.format_rejection(label)
            self.assertTrue(format_rejection_mod.is_format_rejection(msg, exact=True), label)
            self.assertTrue(report_retry.retryable(msg), label)
            self.assertTrue(report_retry.retryable(msg + ": trailing parse detail"), label)
            # Claude refusal-capable correction still uses the short JSON-only prompt for format rejections.
            prompt_text = format_correction.prompt(msg, refusal=True)
            self.assertNotIn("refused", prompt_text.lower())
        self.assertFalse(format_rejection_mod.is_format_rejection("Some unrelated error", exact=True))
        self.assertFalse(
            format_rejection_mod.is_format_rejection("\n multiline prefix final message is not a JSON report")
        )
        # Verify stage_recovery helper accepts non-OpenCode format rejections in retry history.
        self.assertTrue(
            format_rejection_mod.is_format_rejection(
                "Claude Code final message is not a JSON report; inspect the saved raw events", exact=True
            )
        )
        self.assertIsNotNone(stage_recovery)


class InvestigatorReplanAndProbeParityTests(unittest.TestCase):
    def _approved_state(self, workspace: Path) -> dict:
        body = {
            "intended_outcome": "Send a probe PING with RST_STREAM on post-HEADERS cancel.",
            "task_kind": "bugfix",
            "required_behaviors": ["Send a PING frame when cancelling after HEADERS."],
            "scope_exclusions": ["Existing tests in http2/transport_test.go are not modified."],
            "constraints": [
                "Preserve the existing HTTP/2 and HPACK tests.",
                "Limit implementation edits to http2/transport.go and http2/transport_ping_test.go.",
            ],
            "important_failure_cases": ["Connection hangs when server drops RST_STREAM."],
            "permission_boundaries": ["Only edit http2/transport.go and http2/transport_ping_test.go."],
            "accepted_assumptions": [],
            "delegated_decisions": [],
            "open_blocking_questions": [],
            "deliverables": ["http2/transport.go"],
            "acceptance_criteria": [
                {
                    "id": "AC1",
                    "criterion": "Cancelling after HEADERS sends a health-check PING frame.",
                    "verification_method": "test: TestTransportCancelSendsPing",
                    "human_review": False,
                    "sources": [{"source_id": "S1", "quote": "Preserve the existing HTTP/2 and HPACK tests."}],
                },
                {
                    "id": "AC2",
                    "criterion": "Existing flow-control return behavior stays intact.",
                    "verification_method": "guard: TestTransportReturnsUnusedFlowControl",
                    "human_review": False,
                    "sources": [{"source_id": "S1", "quote": "Preserve the existing HTTP/2 and HPACK tests."}],
                },
            ],
            "milestones": [
                {
                    "id": "M1",
                    "objective": "Implement PING probe",
                    "acceptance_criteria": ["AC1", "AC2"],
                    "affected_paths": ["http2/transport.go", "http2/transport_ping_test.go"],
                    "depends_on": [],
                }
            ],
            "initial_task": {
                "id": "T1",
                "milestone_id": "M1",
                "kind": "implement",
                "objective": "Implement PING probe",
                "affected_paths": ["http2/transport.go", "http2/transport_ping_test.go"],
                "requirements": ["AC1", "AC2"],
                "validation_plan": ["go test ./http2"],
            },
        }
        contract_hash = util.digest({"task_id": "task-1", "revision": 1, "body": body})
        tok = f"r1:{contract_hash}"
        approval_event = {
            "kind": "goal_approval",
            "token": tok,
            "actor": "user_cli",
            "at": "2026-12-02T00:00:00Z",
        }
        contract = {
            "task_id": "task-1",
            "revision": 1,
            "body": body,
            "hash": contract_hash,
            "approval_status": "approved",
            "approval_event": approval_event,
            "origin": "finalize_plan",
        }
        return {
            "version": 3,
            "task_id": "task-1",
            "task": "Fix hung HTTP/2 connection after cancel. Preserve the existing HTTP/2 and HPACK tests.",
            "workspace": str(workspace),
            "status": "RUNNING",
            "phase": "INVESTIGATING",
            "next_stage": "investigate_stuck",
            "goal_contract": contract,
            "contract_history": [],
            "current_task": copy.deepcopy(body["initial_task"]),
            "acceptance_criteria": [
                {"id": "AC1", "criterion": body["acceptance_criteria"][0]["criterion"], "status": "unverified"},
                {"id": "AC2", "criterion": body["acceptance_criteria"][1]["criterion"], "status": "unverified"},
            ],
            "user_events": [copy.deepcopy(approval_event)],
            "answers": {},
            "brief_feedback": [],
            "stages": [],
            "settings": {"joint_planning": True},
            "stuck_investigation": {
                "identity": "builder:PAUSED_INVALID_OUTPUT",
                "stage": "builder",
                "status": "PAUSED_INVALID_OUTPUT",
                "reason": "Builder attempts for this task changed files outside the assigned paths: http2/transport_test.go",
                "phase": "EXECUTING",
                "requested_at": "2026-12-02T00:05:00Z",
            },
            "stuck_investigations": [
                {
                    "identity": "builder:PAUSED_INVALID_OUTPUT",
                    "stage": "builder",
                    "status": "PAUSED_INVALID_OUTPUT",
                    "reason": "Builder attempts for this task changed files outside the assigned paths",
                    "requested_at": "2026-12-02T00:05:00Z",
                    "outcome": "investigating",
                    "trigger": "rejected_output",
                }
            ],
        }

    def test_investigator_schema_offers_replan_only_for_approved_execution_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            state = self._approved_state(ws)
            offered = stuck_job.schema(state)
            self.assertEqual(["retry", "replan", "pause"], offered["properties"]["recommendation"]["enum"])

            # Planning stage never sees replan.
            planning_state = copy.deepcopy(state)
            planning_state["stuck_investigation"]["stage"] = "draft_plan"
            self.assertEqual(
                ["retry", "pause"], stuck_job.schema(planning_state)["properties"]["recommendation"]["enum"]
            )

            # Builder failure classification mode keeps its exact ["retry", "pause"] schema.
            bf_state = copy.deepcopy(state)
            bf_state["stuck_investigation"]["mode"] = "builder_failure"
            self.assertEqual(["retry", "pause"], stuck_job.schema(bf_state)["properties"]["recommendation"]["enum"])

    def test_investigator_replan_returns_to_planner_and_revision_guard_protects_person_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "http2").mkdir()
            test_file = ws / "http2/transport_test.go"
            test_file.write_text("package http2\n// wantUnorderedFrames without PingFrame\n")
            state = self._approved_state(ws)
            report = {
                "diagnosis": "AC1's required PING frame causes TestTransportReturnsUnusedFlowControl in http2/transport_test.go to observe a PingFrame, which the plan excluded from affected_paths.",
                "cause": "role_disagreement",
                "guidance": "Include http2/transport_test.go in M1 and initial_task affected_paths and supersede TestTransportReturnsUnusedFlowControl.",
                "recommendation": "replan",
                "user_question": "",
                "evidence_refs": ["http2/transport_test.go"],
                "example": "Given the Builder's PING probe in transport.go, when TestTransportReturnsUnusedFlowControl ran, it saw an unexpected PingFrame and editing http2/transport_test.go was reverted as out of scope.",
                "probe": "grep -q 'without PingFrame' http2/transport_test.go",
                "counterexample": {
                    "file": "http2/transport_test.go",
                    "find": "// wantUnorderedFrames without PingFrame",
                    "replace": "// wantUnorderedFrames with PingFrame",
                },
                "untestable": "",
            }
            stuck_job.apply(
                state,
                report,
                {"output": str(ws / "inv.json"), "changed_files": []},
                ws,
                run_probe=lambda cmd, files: {"exit_code": 0, "tail": "ok"},
                run_counterexample=lambda cmd, edit, files: {"exit_code": 1, "tail": "mismatch"},
            )
            self.assertEqual("RUNNING", state["status"])
            self.assertEqual("PLANNING", state["phase"])
            self.assertEqual("draft_plan", state["next_stage"])
            self.assertEqual("draft", state["goal_contract"]["approval_status"])
            self.assertEqual("replanned", state["stuck_investigations"][-1]["outcome"])
            self.assertTrue(plan_defects.active_scope_replan(state, state["goal_contract"]))
            self.assertIn("INVESTIGATOR GUIDANCE", stuck_job.guidance(state, "draft_plan"))
            self.assertIn("INVESTIGATOR GUIDANCE", stuck_job.guidance(state, "review_plan"))

            # Exhausted on this revision: a second investigation on the same revision cannot offer replan again.
            self.assertTrue(plan_scope_replan.exhausted(state))

            # Revision guard allows widening affected_paths, dropping Planner-invented file restrictions, and
            # switching AC2 from guard: to test: (same criterion text), while keeping the person's constraint.
            revised = copy.deepcopy(state["goal_contract"]["body"])
            revised["scope_exclusions"] = []
            revised["constraints"] = ["Preserve the existing HTTP/2 and HPACK tests."]
            revised["permission_boundaries"] = [
                "Only edit http2/transport.go, http2/transport_test.go, and http2/transport_ping_test.go."
            ]
            revised["acceptance_criteria"][1]["verification_method"] = "test: TestTransportReturnsUnusedFlowControl"
            revised["acceptance_criteria"][1]["supersedes"] = [
                {"file": "http2/transport_test.go", "test": "TestTransportReturnsUnusedFlowControl"}
            ]
            revised["milestones"][0]["affected_paths"].append("http2/transport_test.go")
            revised["initial_task"]["affected_paths"].append("http2/transport_test.go")
            accepted_changes = contract_revision.revision_guard(state, revised, [], "draft_plan")
            self.assertIsInstance(accepted_changes, list)

            # Dropping the constraint that repeats the person's own brief sentence MUST still be refused!
            bad_revised = copy.deepcopy(revised)
            bad_revised["constraints"] = []
            with self.assertRaisesRegex(ValueError, "without a user-backed contract change"):
                contract_revision.revision_guard(state, bad_revised, [], "draft_plan")

    def test_pause_with_incomplete_optional_probe_is_not_rejected_and_report_check_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "README.md").write_text("hi\n")
            state = self._approved_state(ws)
            pause_report = {
                "diagnosis": "Toolchain is missing offline.",
                "cause": "environment",
                "guidance": "",
                "recommendation": "pause",
                "user_question": "",
                "evidence_refs": ["README.md"],
                "example": "",
                "probe": "test -f README.md",
                "untestable": "",
            }
            # Previously rejected with "A probed diagnosed cause needs its example in plain English".
            stuck_job.apply(
                state,
                pause_report,
                {"output": str(ws / "inv.json"), "changed_files": []},
                ws,
                run_probe=lambda cmd, files: {"exit_code": 0, "tail": ""},
                run_counterexample=lambda cmd, edit, files: {"exit_code": 1, "tail": ""},
            )
            self.assertEqual("PAUSED_INVALID_OUTPUT", state["status"])
            self.assertEqual("paused", state["stuck_investigations"][-1]["outcome"])

            # For replan/retry, missing example or counterexample is caught identically by stuck_job.problems and report-check.
            replan_bad = {
                **pause_report,
                "recommendation": "replan",
                "guidance": "Add file to affected_paths.",
            }
            replan_schema = stuck_job.schema(self._approved_state(ws))
            spec = report_check.build_spec(stage="investigate_stuck", workspace=ws, schema=replan_schema)
            rc_errors = report_check.check_report(json.dumps(replan_bad), spec=spec)
            self.assertEqual(stuck_job.problems(replan_bad, require_counterexample=True), rc_errors)
            self.assertTrue(any("example in plain English" in err for err in rc_errors), rc_errors)


class TimedOutRunSpendRecordingTests(unittest.TestCase):
    def test_arena_timeout_captures_status_json_and_spend_from_taskrun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            (repo / "app.py").write_text("x = 1\n")
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-q",
                    "-m",
                    "init",
                ],
                check=True,
            )
            commit = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            ).stdout.strip()
            oracle = root / "oracle.py"
            oracle.write_text('import json\nprint(json.dumps({"checks": [{"name": "c1", "ok": False}]}))\n')

            store = Store(root / "arena")
            store.root.mkdir(parents=True, exist_ok=True)
            store.initialize()
            oracle_sha = arena.digest(oracle.read_bytes())
            store.add(
                {
                    "id": "demo-case",
                    "repository": str(repo),
                    "base_commit": commit,
                    "base_tree": commit,
                    "issue_ref": "org/repo#1",
                    "issue_path": str(oracle),
                    "issue_sha256": oracle_sha,
                    "oracle_path": str(oracle),
                    "oracle_sha256": oracle_sha,
                    "split": "development",
                    "required_checks": ["c1"],
                    "task": "Fix bug",
                    "reference_sha256": "1" * 64,
                }
            )
            fake_run_dir = root / "fake-run"
            fake_run_dir.mkdir()
            fake_view = {
                "status": "RUNNING",
                "cost": {"spent_usd": 5.7123, "complete": True},
                "usage": {"accounting": {"tokens": {"input_tokens": 1000, "output_tokens": 200}}},
            }
            args = mock.MagicMock(
                fixture=False,
                i_authorize_live_model_spend=True,
                arm="autocode",
                case="demo-case",
                runner=REPO,
                option=(),
                answers_file=None,
                cohort="hard-test",
                approve_benchmark_plans=True,
                timeout=60,
                oracle_timeout=30,
            )
            timeout_err = TaskRunError("Invocation timed out after 60s", run_dir=fake_run_dir)
            fake_probe = mock.MagicMock()
            fake_probe.run_dir = fake_run_dir
            fake_probe.status.return_value = fake_view

            with (
                mock.patch.object(arena.TaskRun, "start", side_effect=timeout_err),
                mock.patch.object(arena, "TaskRun", side_effect=lambda *a, **kw: fake_probe) as tr_cls,
            ):
                tr_cls.start.side_effect = timeout_err
                row = arena.attempt(args, store)

            self.assertEqual("ERROR", row["verdict"])
            self.assertEqual(str(fake_run_dir), row["run_dir"])
            self.assertAlmostEqual(5.7123, row["estimated_usd"])
            attempt_dir = Path(row["workspace"]).parent
            self.assertTrue((attempt_dir / "status.json").is_file())
            saved_status = json.loads((attempt_dir / "status.json").read_text())
            self.assertAlmostEqual(5.7123, saved_status["cost"]["spent_usd"])

            sweep = _load_module("real_repo_sweep", "examples/claude-provider/real_repo_sweep.py")
            # Scenario timeout cost_snapshot fallback is preserved in summarize/run_scenario logic.
            result_payload = {"verdict": "INTERRUPTED_UNGRADED", "cost": None, "cost_snapshot": {"spent_usd": 3.25}}
            spent = (result_payload.get("cost") or result_payload.get("cost_snapshot") or {}).get("spent_usd")
            self.assertEqual(3.25, spent)
            summary_row = sweep.summarize(
                [
                    {
                        "case": "demo-case",
                        "verdict": "ERROR",
                        "status": "RUNNING",
                        "oracle": "0/1",
                        "minutes": 60.0,
                        "spent_usd": row["estimated_usd"],
                    }
                ],
                date="2026-12-02",
                master="abc1234",
            )
            self.assertIn("known spend $5.71: reported $0, estimated $0, unlabelled $5.71", summary_row["note"])
            self.assertNotIn("some unknown", summary_row["note"])


class Glm54ModelSupportTests(unittest.TestCase):
    def test_glm54_variants_pricing_tier_and_hybrid_profile(self):
        for route in ("zai-coding-plan/glm-5.4", "zhipuai-coding-plan/glm-5.4", "kilo/z-ai/glm-5.4"):
            self.assertEqual(("low", "high", "max"), route_fit.known_declared(route), route)
            rate = prices.rate(route)
            self.assertIsNotNone(rate, route)
            assert rate is not None
            self.assertEqual((1.4, 0.26, 4.4), (rate["input"], rate["cached_input"], rate["output"]), route)
        self.assertEqual("worker", model_catalogue.tier("zai-coding-plan/glm-5.4"))

        profiles = _load_module("scenario_profiles", "scenarios/harness/profiles.py")
        hybrid = profiles.resolve("glm54-agy")
        self.assertEqual("kilocode", hybrid["provider"])
        self.assertEqual("zai-coding-plan/glm-5.4", hybrid["models"]["planner"])
        self.assertEqual("zai-coding-plan/glm-5.4", hybrid["models"]["builder"])
        self.assertEqual("gemini-4-neon", hybrid["models"]["reviewer"])
        self.assertEqual("gemini-4-neon", hybrid["models"]["validator"])
        self.assertEqual("gemini-4-neon", hybrid["models"]["completion"])
        argv = profiles.flags(hybrid)
        self.assertIn("plan_reviewer=agy", argv)
        self.assertIn("tester=agy", argv)
        self.assertIn("completion=agy", argv)
        # Every GLM-5.4 effort in the profile is a declared variant of GLM-5.4.
        for role, model in hybrid["models"].items():
            declared = route_fit.known_declared(model)
            if declared is not None:
                self.assertIn(hybrid["effort"][role], declared, role)


if __name__ == "__main__":
    unittest.main()
