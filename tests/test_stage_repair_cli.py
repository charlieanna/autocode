"""Revision-31 report faults through the real CLI and an explicitly offline provider.

Fixture completion is evidence for the runtime, not proof of live model recovery.
"""

import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_stuck_job as stuck
import autocode_verify as verify
from goal_fixtures import body
from units import autoplanner

from . import stage_repair_provider as provider
from . import test_report_repair as repair_support
from . import test_subprocess as cli_support

support = repair_support.support


class StageRepairProviderTests(unittest.TestCase):
    def invoke(self, exit_code, *, crash=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            delegate, report, trace = root / "delegate.py", root / "report.json", root / "trace.jsonl"
            prompt = 'CURRENT HANDOFF DATA\n{"stage": "draft_plan"}'
            delegate.write_text(
                "import json, os, sys\nfrom pathlib import Path\n"
                "Path(sys.argv[sys.argv.index('-o') + 1]).write_text(json.dumps({\n"
                "    'pid': os.getpid(), 'prompt': sys.stdin.read(), 'args': sys.argv[1:]}))\n"
                "print(json.dumps({'type': 'turn.completed'}))\n"
                "print('delegate diagnostic', file=sys.stderr)\n"
                + ("raise RuntimeError('delegate crashed')\n" if crash else f"raise SystemExit({exit_code!r})\n")
            )
            args = ["codex", "exec", "-o", str(report)]
            stdin, stdout, stderr = io.StringIO(prompt), io.StringIO(), io.StringIO()
            with (
                patch.dict(
                    os.environ,
                    STAGE_REPAIR_DELEGATE=str(delegate),
                    STAGE_REPAIR_TRACE=str(trace),
                    STAGE_REPAIR_CASE="finalizer",
                ),
                patch.object(sys, "argv", args),
                patch.object(sys, "stdin", stdin),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = provider.main()
                self.assertIs(sys.stdin, stdin)
                self.assertEqual("codex", sys.argv[0])
            payload = json.loads(report.read_text())
            self.assertEqual(prompt, payload["prompt"])
            self.assertEqual(args[1:], payload["args"])
            self.assertEqual([{"type": "turn.completed"}], [json.loads(row) for row in stdout.getvalue().splitlines()])
            self.assertEqual(code == 0, trace.exists())
            return code, payload, stderr.getvalue()

    def test_delegate_reuses_provider_process_without_changing_transport(self):
        code, payload, stderr = self.invoke(0)
        self.assertEqual(0, code)
        self.assertEqual(os.getpid(), payload["pid"])
        self.assertEqual("", stderr)

    def test_delegate_exit_status_and_failure_diagnostics_are_preserved(self):
        for exit_code, expected in ((None, 0), (7, 7), ("fixture failed", 1)):
            with self.subTest(exit_code=exit_code):
                code, _, stderr = self.invoke(exit_code)
                self.assertEqual(expected, code)
                self.assertEqual(
                    "delegate diagnostic\n" + ("fixture failed\n" if expected == 1 else "") if expected else "", stderr
                )

    def test_delegate_exception_keeps_transport_output_and_traceback(self):
        code, _, stderr = self.invoke(None, crash=True)
        self.assertEqual(1, code)
        self.assertIn("delegate diagnostic\n", stderr)
        self.assertIn("Traceback (most recent call last)", stderr)
        self.assertIn("RuntimeError: delegate crashed", stderr)


class StageRepairPromptContracts(unittest.TestCase):
    def request_for(self, stage, value, *, source=None):
        fixture = repair_support.RepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.state["next_stage"] = stage
        if source is not None:
            saved = fixture.run / "archived-diagnostic" / "plan-finalize-01.json"
            saved.parent.mkdir(parents=True)
            saved.write_text(json.dumps(source))
            value = provider.investigator_report(saved)
            fixture.state["stuck_investigation"] = {
                "identity": "finalize_plan:PAUSED_INVALID_OUTPUT",
                "stage": "finalize_plan",
                "status": "PAUSED_INVALID_OUTPUT",
                "reason": "Missing concern decisions",
            }
            fixture.state["stages"].append(
                {
                    "stage": "finalize_plan",
                    "output": str(saved),
                    "rejected": True,
                    "rejection_reason": "Missing concern decisions",
                }
            )
        fixture.queue(stage=stage, role="task_planner", report=json.dumps(value))
        request = fixture.repair_request()
        data = json.loads(request["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        return fixture, request, data

    def test_finalizer_initial_task_is_required_inside_closed_contract(self):
        valid = provider.finalizer_report(body())
        missing = copy.deepcopy(valid)
        task = missing["contract"].pop("initial_task")
        schema = autoplanner.SCHEMAS["finalize_plan"]
        support.validate_schema(valid, schema)
        with self.assertRaisesRegex(ValueError, "missing initial_task"):
            support.validate_schema(missing, schema)
        missing["initial_task"] = task
        with self.assertRaises(ValueError):
            support.validate_schema(missing, schema)

    def test_finalizer_repair_prompt_corrects_observed_root_task_misplacement(self):
        malformed = provider.finalizer_report(body())
        malformed["contract"].pop("initial_task")
        _, request, data = self.request_for("finalize_plan", malformed)
        repaired = provider.repair_finalizer(request["prompt"], data["rejected_report"]["content"])
        self.assertNotIn("initial_task", repaired, "The actual repair prompt leaves the observed root field mistake")
        support.validate_schema(repaired, autoplanner.SCHEMAS["finalize_plan"])

    def test_investigator_repair_uses_existing_files_and_real_scratch_probe(self):
        fixture, request, data = self.request_for("investigate_stuck", {}, source={"decisions": []})
        original = data["rejected_report"]["content"]
        self.assertEqual(1, len(original["evidence_refs"]))
        initial_files = stuck.cited_files(original, fixture.root, fixture.run)
        initial = verify.scratch_run(
            fixture.root, fixture.run / "initial-diagnosis-probe", command=original["probe"], files=initial_files
        )
        self.assertNotEqual(0, initial["exit_code"], "The observed archive-prefixed name must fail in scratch")
        repaired = provider.repair_investigator(request["prompt"], data, original)
        support.validate_schema(repaired, stuck.SCHEMA)
        copied = stuck.cited_files(repaired, fixture.root, fixture.run)
        self.assertEqual(["run/plan-finalize-01.json"], list(copied))
        self.assertNotIn(str(fixture.run), repaired["probe"], "A probe must use the supplied scratch path")
        shown = verify.scratch_run(
            fixture.root, fixture.run / "repaired-diagnosis-probe", command=repaired["probe"], files=copied
        )
        self.assertEqual(0, shown["exit_code"], shown)
        self.assertIn("diagnosed missing concern decisions", shown["tail"])


class StageRepairCLI(unittest.TestCase):
    def fixture_for(self, case):
        fixture = cli_support.SubprocessFlow()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        source = Path(__file__).with_name("stage_repair_provider.py")
        executable = fixture.root / "fixture-bin" / "codex"
        delegate = executable.with_name("ordinary_fake_codex.py")
        executable.rename(delegate)
        executable.write_text(source.read_text().replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1))
        executable.chmod(0o755)
        fixture.env.update(
            STAGE_REPAIR_CASE=case,
            STAGE_REPAIR_DELEGATE=str(delegate),
            STAGE_REPAIR_TRACE=str(fixture.root / "stage-repair-trace.jsonl"),
            AUTOCODE_FIXTURE_MODE="no-human",
        )
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "OPENCODE_CONFIG_CONTENT"):
            fixture.env.pop(key, None)
        fixture.new_run_engine_args = (
            "--engine",
            "codex",
            "--joint-planning",
            "--task-planner-model",
            "gpt-5.6-sol",
            "--builder-model",
            "gpt-5.6-terra",
            "--tester-model",
            "gpt-5.6-sol",
            "--completion-model",
            "gpt-5.6-sol",
            "--plan-reviewer-model",
            "gpt-6-astra",
            "--plan-reviewer-reasoning-effort",
            "high",
        )
        if case in ("finalizer", "repair-limit", "oversized"):
            # These faults remove the first task authored by the finalizer. In
            # adaptive planning it is already validated in the retained draft.
            fixture.new_run_engine_args += ("--no-adaptive-planning",)
        return fixture

    def plan(self, fixture):
        started = fixture.launch(["Build a greeting tool", "--no-chat"], 2)
        run, waiting = fixture.saved()
        self.assertEqual("WAITING_FOR_USER", waiting["status"], started.stdout + started.stderr)
        fixture.launch(["--run-dir", str(run), "--answer", "Q1=CLI"], 0)
        fixture.launch(["--run-dir", str(run), "--no-chat"], 2)
        run, state = fixture.saved()
        view = json.loads(fixture.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        trace = [json.loads(line) for line in (fixture.root / "stage-repair-trace.jsonl").read_text().splitlines()]
        evidence_directory = os.environ.get("STAGE_REPAIR_EVIDENCE_DIR")
        if evidence_directory:
            destination = Path(evidence_directory)
            destination.mkdir(parents=True, exist_ok=True)
            retained = []
            for row in state["stages"]:
                if row["stage"].startswith(("finalize_plan", "investigate_stuck")):
                    record = {
                        key: row.get(key)
                        for key in (
                            "stage",
                            "original_stage",
                            "iteration",
                            "output",
                            "events",
                            "rejected",
                            "rejection_reason",
                            "applied_original_events",
                        )
                    }
                    record["report"] = json.loads(Path(row["output"]).read_text())
                    record["command_events"] = [
                        json.loads(line)
                        for line in Path(row["events"]).read_text().splitlines()
                        if line.strip() and json.loads(line).get("type") == "item.completed"
                    ]
                    retained.append(record)
            (destination / (fixture.env["STAGE_REPAIR_CASE"] + ".json")).write_text(
                json.dumps(
                    {
                        "offline_fixture_only": True,
                        "view": view,
                        "trace": trace,
                        "stages": retained,
                        "investigations": state.get("stuck_investigations", []),
                        "review_calls_used": state["planning"]["plan_review_calls"],
                        "review_call_limit": autoplanner.review_call_limit(state),
                        "report_repair_history": state.get("report_repair_history", []),
                    },
                    indent=2,
                )
                + "\n"
            )
        return run, state, view, trace

    def assert_approval_boundary(self, fixture, state, view, trace):
        self.assertEqual("AWAITING_GOAL_APPROVAL", view["status"], view.get("stop_reason"))
        self.assertFalse(view["done"])
        self.assertEqual("approve_plan", view["needs"]["kind"])
        self.assertNotEqual("approved", state["goal_contract"]["approval_status"])
        self.assertFalse((fixture.project / "greet.py").exists())
        self.assertFalse(any(row["stage"] == "builder" for row in trace))
        final = state["planning"]["reports"]["finalize_plan"]["report"]
        self.assertNotIn("initial_task", final)
        support.validate_schema(final, autoplanner.SCHEMAS["finalize_plan"])
        concerns = state["planning"]["reports"]["review_plan"]["report"]["concerns"]
        self.assertEqual([row["id"] for row in concerns], [row["concern_id"] for row in final["decisions"]])

    def test_malformed_report_text_edits_reach_plan_approval_without_recopying(self):
        fixture = self.fixture_for("malformed-text-edits")
        run, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        repairs = [row for row in trace if row["repair"]]
        self.assertEqual(1, len(repairs), repairs)
        self.assertTrue(repairs[0]["text_rule"])
        self.assertLess(repairs[0]["patch_bytes"], repairs[0]["source_bytes"])
        report = Path(repairs[0]["output"])
        self.assertEqual(repairs[0]["patch"], json.loads(report.with_suffix(".reported.json").read_text()))
        self.assertIn("contract", json.loads(report.read_text()))
        plan = fixture.launch(["--run-dir", str(run), "--show-goal"], 0).stdout
        self.assertIn("C1", plan)
        self.assertIn("Greet", plan)

    def test_malformed_report_text_edits_cannot_weaken_or_lose_the_exact_source(self):
        for case in ("stale", "protected", "ambiguous"):
            with self.subTest(case=case):
                fixture = self.fixture_for("malformed-text-edits-" + case)
                _, _, view, trace = self.plan(fixture)
                self.assertNotEqual("AWAITING_GOAL_APPROVAL", view["status"])
                self.assertFalse(view["done"])
                self.assertFalse(any(row["stage"] == "builder" for row in trace))
                self.assertTrue(any(row.get("patch") for row in trace))
                expected = {
                    "stale": "exact rejected source",
                    "protected": "without a user-backed contract change",
                    "ambiguous": "exactly once in the pinned source",
                }[case]
                self.assertTrue(any(expected in row.get("error", "") for row in trace), trace)

    def test_bounded_report_edits_reach_exact_plan_gate_without_recopying(self):
        fixture = self.fixture_for("bounded-report-edits")
        run, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        repairs = [row for row in trace if row["repair"]]
        self.assertEqual(1, len(repairs), repairs)
        self.assertEqual(["repair_report"], list(repairs[0]["patch"]))
        report = Path(repairs[0]["output"])
        self.assertEqual(repairs[0]["patch"], json.loads(report.with_suffix(".reported.json").read_text()))
        self.assertNotIn("acceptance_test", json.loads(report.read_text()))
        plan = fixture.launch(["--run-dir", str(run), "--show-goal"], 0).stdout
        self.assertIn("C1", plan)
        self.assertIn("Greet", plan)

    def test_bounded_report_edits_cannot_change_binding_or_protected_outcome(self):
        for case in ("stale", "protected"):
            with self.subTest(case=case):
                fixture = self.fixture_for("bounded-report-edits-" + case)
                _, _, view, trace = self.plan(fixture)
                self.assertNotEqual("AWAITING_GOAL_APPROVAL", view["status"])
                self.assertFalse(view["done"])
                self.assertFalse(any(row["stage"] == "builder" for row in trace))
                self.assertTrue(any(row.get("patch") for row in trace))

    def test_sparse_revision_reaches_approval_without_recopying_or_repair(self):
        fixture = self.fixture_for("revision-reference")
        run, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        revisions = [row for row in trace if row["stage"] == "revise_plan"]
        self.assertEqual(1, len(revisions))
        self.assertFalse(revisions[0]["repair"])
        self.assertTrue(revisions[0]["reference_instruction"])
        ref = revisions[0]["revision_reference"]
        self.assertNotIn("acceptance_criteria", ref)
        self.assertNotIn("required_behaviors", ref["changes"])
        # The public plan contains the original obligations and the revised approach,
        # though the provider never retranscribed them in its revision.
        plan = fixture.launch(["--run-dir", str(run), "--show-goal"], 0).stdout
        self.assertIn("Greet", plan)
        self.assertIn("C1", plan)
        self.assertFalse(any(row["repair"] for row in trace))

    def test_sparse_revision_repair_preserves_reference_and_approval_gate(self):
        fixture = self.fixture_for("revision-reference-repair")
        _, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        repairs = [row for row in trace if row["repair"]]
        self.assertEqual(1, len(repairs))
        self.assertTrue(repairs[0]["reference_instruction"])
        self.assertIn("revise_contract", repairs[0]["revision_reference"])

    def test_sparse_revision_refusal_reason_is_public_without_exporting_rejected_fields(self):
        fixture = self.fixture_for("revision-reference-extra-field-repair")
        run, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        rejected = [row for row in view["recoveries"] if row["kind"] == "rejected" and row["job"] == "Planner"]
        self.assertEqual(1, len(rejected), view["recoveries"])
        self.assertEqual(
            "Plan revision reference is stale, malformed or not a Planner revision "
            "[plan_revision_reference:unexpected_reference_fields]",
            rejected[0]["problem"],
        )
        public_recoveries = json.dumps(view["recoveries"])
        for canary in ("private-refusal-field-491", "private-refusal-value-491", state["goal_contract"]["hash"]):
            self.assertNotIn(canary, public_recoveries)
        self.assertEqual(1, sum(row["repair"] for row in trace))
        refused = fixture.launch(["--run-dir", str(run), "--approve-goal", "r0:stale"], 2)
        self.assertIn("current displayed draft token", refused.stdout + refused.stderr)
        current = json.loads(fixture.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        self.assertEqual("AWAITING_GOAL_APPROVAL", current["status"])
        self.assertFalse((fixture.project / "greet.py").exists())

    def test_sparse_revision_rejects_stale_protected_and_missing_criteria(self):
        for case in ("stale", "protected", "missing-criterion"):
            with self.subTest(case=case):
                fixture = self.fixture_for("revision-reference-" + case)
                _, _, view, trace = self.plan(fixture)
                self.assertNotEqual("AWAITING_GOAL_APPROVAL", view["status"])
                self.assertFalse(view["done"])
                self.assertFalse(any(row["stage"] == "builder" for row in trace))
                errors = " ".join(row["error"] for row in trace)
                self.assertTrue("reference" in errors or "criterion" in errors, errors)
                if case in ("stale", "protected"):
                    reason = "reference_mismatch" if case == "stale" else "unexpected_change_fields"
                    public_errors = " ".join(row["problem"] or "" for row in view["recoveries"])
                    self.assertIn(f"[plan_revision_reference:{reason}]", public_errors)

    def test_unchanged_rewording_metadata_repairs_without_a_human_question(self):
        from autocode_taskrun import TaskRun

        fixture = self.fixture_for("unchanged-rewording")
        _, _, first, _ = self.plan(fixture)
        run = TaskRun.attach(fixture.project, command=fixture.entry, env=fixture.env, cwd=fixture.root)
        self.assertIsNotNone(run)
        old_token = first["displayed_plan"]["token"]
        run.show_goal()
        run.approve_plan(old_token)
        finished = run.advance_until_input()
        self.assertEqual("TASK_COMPLETE", finished["status"], finished.get("stop_reason"))
        original_source = (fixture.project / "greet.py").read_bytes()
        trace_path = fixture.root / "stage-repair-trace.jsonl"
        first_calls = len(trace_path.read_text().splitlines())
        run.follow_up("Keep the greeting and its exact output unchanged.")
        current = run.advance_until_input()
        needs = current.get("needs") or {}
        if needs.get("kind") == "planning_budget" or needs.get("pause_origin") == "PAUSED_PLANNING_BUDGET":
            # A separate fake planning cycle retains its prior charges. Authorize
            # its two review calls through the published exhausted checkpoint.
            fixture.launch(["--run-dir", str(run.run_dir), "--planning-review-call-limit", "4"], 0)
            current = run.resume_paused()

        self.assertEqual("approve_plan", current["needs"]["kind"], current.get("stop_reason"))
        self.assertNotEqual(old_token, current["displayed_plan"]["token"])
        self.assertFalse(current["done"])
        self.assertEqual(original_source, (fixture.project / "greet.py").read_bytes())
        trace = [json.loads(line) for line in trace_path.read_text().splitlines()][first_calls:]
        self.assertFalse(any(row["stage"] == "builder" for row in trace), "The next plan is still unapproved")
        attempts = [row for row in trace if row.get("spurious_rewording")]
        self.assertEqual([False, True], [row["repair"] for row in attempts], trace)
        self.assertIn("was not changed", attempts[1]["error"])

    def test_empty_planning_repair_uses_original_within_existing_allowance(self):
        fixture = self.fixture_for("empty-planning-repair")
        _, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        revisions = [row for row in trace if row["stage"] == "revise_plan"]
        self.assertEqual([False, True, True], [row["repair"] for row in revisions])
        self.assertEqual([True, False], [row["empty"] for row in revisions if row["repair"]])
        self.assertTrue(revisions[-1]["original_retained"])
        first_revision = next(i for i, row in enumerate(trace) if row["stage"] == "revise_plan")
        self.assertFalse(any(row["stage"] == "draft_plan" for row in trace[first_revision:]))
        usage = view["usage"]["accounting"]["attempts"]
        repairs = [row for row in usage if row["stage"] == "revise_plan_report_repair"]
        self.assertEqual(2, len(repairs))
        self.assertTrue(any(row["rejected"] for row in repairs))

    def test_empty_original_or_exhausted_empty_repairs_still_stop(self):
        for suffix, count in (("original-empty", 0), ("always-empty", 2)):
            with self.subTest(suffix=suffix):
                fixture = self.fixture_for("empty-planning-repair-" + suffix)
                _, _, view, trace = self.plan(fixture)
                self.assertNotEqual("approve_plan", view["needs"]["kind"])
                self.assertFalse(view["done"])
                self.assertFalse(any(row["stage"] == "builder" for row in trace))
                self.assertEqual(count, sum(row["stage"] == "revise_plan" and row["repair"] for row in trace))

    def test_json_syntax_location_repairs_the_retained_report_before_plan_approval(self):
        fixture = self.fixture_for("json-syntax-diagnostic")
        _, _, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        repairs = [row for row in trace if row["stage"] == "revise_plan" and row["repair"]]
        self.assertEqual(1, len(repairs), trace)
        self.assertEqual("Expecting ',' delimiter", repairs[0]["parse_error"]["message"])
        self.assertTrue(repairs[0]["source_hash_matches"])
        self.assertTrue(repairs[0]["syntax_instruction"])
        self.assertFalse(any(row["stage"] in ("investigate_stuck", "builder") for row in trace))
        self.assertFalse(view["done"])

    def test_first_repair_reports_independent_missing_protected_text(self):
        fixture = self.fixture_for("batched-protected-diagnostics")
        _, _, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        repairs = [row for row in trace if row["stage"] == "revise_plan" and row["repair"]]
        self.assertEqual(1, len(repairs), trace)
        self.assertIn("summary", repairs[0]["error"])
        self.assertEqual(
            [{"field": "important_failure_cases", "missing": ["Reject an empty name with nonzero exit status"]}],
            repairs[0]["protected_list_differences"],
        )
        self.assertFalse(any(row["stage"] == "builder" for row in trace))
        self.assertFalse(view["done"])

    def test_revision_repair_answers_current_review_with_an_empty_execution_ledger(self):
        fixture = self.fixture_for("revision-concerns")
        _, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        revisions = [row for row in trace if row["stage"] == "revise_plan"]
        self.assertEqual([False, True], [row["repair"] for row in revisions], trace)
        self.assertIn("Every plan-review concern", revisions[1]["error"])
        self.assertEqual(["P1"], revisions[1]["current_review_ids"])
        self.assertEqual([], revisions[1]["execution_findings"])
        first_revision = next(i for i, row in enumerate(trace) if row["stage"] == "revise_plan")
        self.assertFalse(any(row["stage"] == "draft_plan" for row in trace[first_revision:]), trace)
        self.assertEqual(1, sum(row["stage"] == "review_plan" for row in trace), trace)
        self.assertFalse(any(row["stage"] == "investigate_stuck" for row in trace), trace)

    def test_revision_repairs_a_stale_delta_using_the_current_contract_token(self):
        fixture = self.fixture_for("retained-criteria")
        _, state, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        repairs = [row for row in trace if row["stage"] == "revise_plan" and row["repair"]]
        self.assertEqual(1, len(repairs), trace)
        self.assertIn("Retained criteria delta", repairs[0]["error"])
        self.assertTrue(repairs[0]["used_current_retained_contract"])
        self.assertNotEqual("approved", state["goal_contract"]["approval_status"])
        self.assertFalse((fixture.project / "greet.py").exists())
        self.assertFalse(any(row["stage"] == "builder" for row in trace))

    def test_criteria_delta_reaches_review_and_plan_approval_without_report_repair(self):
        fixture = self.fixture_for("criteria-delta")
        _, state, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        self.assertFalse(any(row["repair"] for row in trace), trace)
        revisions = [row for row in trace if row["stage"] == "revise_plan"]
        self.assertEqual(1, len(revisions), trace)
        self.assertTrue(revisions[0]["delta_offered"])
        self.assertTrue(revisions[0]["current_contract_offered"])
        self.assertEqual([], revisions[0]["criteria_delta"]["upsert"])
        self.assertEqual(1, sum(row["stage"] == "review_plan" for row in trace), trace)
        self.assertEqual(1, sum(row["stage"] == "finalize_plan" for row in trace), trace)
        before = state["planning"]["reports"]["draft_plan"]["report"]["contract"]["acceptance_criteria"]
        after = state["planning"]["reports"]["revise_plan"]["report"]["contract"]["acceptance_criteria"]
        self.assertEqual(before, after)
        self.assertNotEqual("approved", state["goal_contract"]["approval_status"])
        self.assertFalse(any(row["stage"] == "builder" for row in trace))
        self.assertFalse((fixture.project / "greet.py").exists())

    def test_one_format_repair_preserves_the_bound_delta_without_restarting_planning(self):
        fixture = self.fixture_for("criteria-delta-repair")
        _, _, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        repairs = [row for row in trace if row["repair"]]
        self.assertEqual(["revise_plan"], [row["stage"] for row in repairs], trace)
        self.assertTrue(repairs[0]["delta_offered"])
        self.assertTrue(repairs[0]["current_contract_offered"])
        revisions = [row for row in trace if row["stage"] == "revise_plan"]
        self.assertEqual([False, True], [row["repair"] for row in revisions], trace)
        self.assertEqual(revisions[0]["criteria_delta"], revisions[1]["criteria_delta"])
        self.assertEqual(1, sum(row["stage"] == "finalize_plan" for row in trace), trace)
        self.assertFalse(any(row["stage"] == "builder" for row in trace))

    def test_proof_only_delta_keeps_criterion_and_sources_and_needs_only_plan_approval(self):
        fixture = self.fixture_for("criteria-delta-proof-only")
        _, _, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        self.assertFalse(any(row["repair"] for row in trace), trace)
        revisions = [row for row in trace if row["stage"] == "revise_plan"]
        self.assertEqual(1, len(revisions), trace)
        self.assertTrue(revisions[0]["proof_rule_offered"])
        before = revisions[0]["criteria_before"]
        after = view["displayed_plan"]["acceptance_criteria"]
        expected = copy.deepcopy(before)
        expected[0]["verification_method"] = "python3 -m unittest -v test_greet.py"
        self.assertEqual(expected, after)
        self.assertEqual(1, sum(row["stage"] == "review_plan" for row in trace))
        self.assertEqual(1, sum(row["stage"] == "finalize_plan" for row in trace))
        self.assertFalse(any(row["stage"] == "builder" for row in trace))
        self.assertNotIn("approved_contract", view)

    def test_invalid_criteria_deltas_cannot_reach_approval_or_builder(self):
        for case in (
            "criteria-delta-stale",
            "criteria-delta-invalid-row",
            "criteria-delta-weakened-proof",
            "criteria-delta-proof-weakened",
        ):
            with self.subTest(case=case):
                fixture = self.fixture_for(case)
                _, _, view, trace = self.plan(fixture)
                self.assertNotEqual("approve_plan", (view.get("needs") or {}).get("kind"), view.get("stop_reason"))
                self.assertFalse(view["done"])
                self.assertTrue(any(row["repair"] for row in trace), trace)
                self.assertFalse(any(row["stage"] in ("finalize_plan", "builder") for row in trace))
                if case == "criteria-delta-proof-weakened":
                    self.assertIn("without a user-backed", view.get("stop_reason", ""))
                    self.assertIn("test: test_c1_greeting", view.get("stop_reason", ""))

    def test_one_report_repair_preserves_the_pinned_proof_only_delta(self):
        fixture = self.fixture_for("criteria-delta-proof-only-repair")
        _, _, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        revisions = [row for row in trace if row["stage"] == "revise_plan"]
        self.assertEqual([False, True], [row["repair"] for row in revisions])
        self.assertTrue(revisions[1]["proof_rule_offered"])
        self.assertEqual(revisions[0]["criteria_delta"], revisions[1]["criteria_delta"])
        self.assertEqual(
            "python3 -m unittest -v test_greet.py",
            view["displayed_plan"]["acceptance_criteria"][0]["verification_method"],
        )
        self.assertFalse(any(row["stage"] == "builder" for row in trace))

    def test_large_revision_repair_keeps_the_latest_draft_without_repeating_its_predecessor(self):
        fixture = self.fixture_for("retained-criteria-large")
        _, state, view, trace = self.plan(fixture)
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        repairs = [row for row in trace if row["stage"] == "revise_plan" and row["repair"]]
        self.assertEqual(2, len(repairs), trace)
        self.assertTrue(all(row["used_current_retained_contract"] for row in repairs))
        self.assertIn("repair_fault", repairs[1]["error"])
        self.assertNotEqual("approved", state["goal_contract"]["approval_status"])
        self.assertFalse((fixture.project / "greet.py").exists())
        self.assertFalse(any(row["stage"] == "builder" for row in trace))

    def test_concern_only_review_reaches_approval_without_contract_field_repairs(self):
        from autocode_taskrun import TaskRun

        fixture = self.fixture_for("review-policy")
        run = TaskRun.start(
            fixture.project,
            "Build a greeting tool",
            options=fixture.new_run_engine_args,
            command=fixture.entry,
            env=fixture.env,
            cwd=fixture.root,
            timeout=240,
        )
        waiting = run.status()
        needs = waiting["needs"]
        self.assertEqual("answer", needs["kind"], waiting.get("stop_reason"))
        question = needs["questions"][0]["id"]
        run.answer(question, "CLI", resolver_token=needs["resolver_token"])
        view = run.advance_until_input()
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("stop_reason"))
        self.assertFalse(view["done"])
        self.assertTrue(view["displayed_plan"]["token"])
        self.assertFalse((fixture.project / "greet.py").exists(), "Builder must await actual plan approval")
        trace = [json.loads(line) for line in (fixture.root / "stage-repair-trace.jsonl").read_text().splitlines()]
        reviews = [row for row in trace if row["stage"] == "review_plan"]
        self.assertEqual(1, len(reviews), reviews)
        self.assertFalse(reviews[0]["repair"], reviews)
        self.assertEqual([], reviews[0]["active_contract_commands"])
        self.assertFalse(any(row["stage"] == "builder" for row in trace))

    def test_exhausted_report_repair_allowance_buys_no_third_provider_call(self):
        fixture = self.fixture_for("repair-limit")
        run, _, view, trace = self.plan(fixture)
        self.assertFalse(view["done"])
        self.assertEqual("PAUSED_INVALID_OUTPUT", view["status"], view.get("stop_reason"))
        repairs = [row for row in trace if row["stage"] == "finalize_plan" and row["repair"]]
        self.assertEqual(2, len(repairs), trace)
        self.assertEqual(2, len({row["error"] for row in repairs}), repairs)
        self.assertFalse(any(row["stage"] == "builder" for row in trace))
        calls = (fixture.root / "stage-repair-trace.jsonl").read_bytes()
        fixture.launch(["--run-dir", str(run), "--no-chat"], 2)
        self.assertEqual(calls, (fixture.root / "stage-repair-trace.jsonl").read_bytes())

    def test_closed_finalizer_repair_archives_missing_task_then_awaits_approval(self):
        fixture = self.fixture_for("finalizer")
        _, state, view, trace = self.plan(fixture)
        self.assert_approval_boundary(fixture, state, view, trace)
        originals = [row for row in state["stages"] if row["stage"] == "finalize_plan" and row.get("rejected")]
        self.assertEqual(1, len(originals))
        original = originals[0]
        self.assertIn("missing initial_task", original["rejection_reason"])
        self.assertTrue(Path(original["output"]).parent.name.startswith("archived-"))
        self.assertNotIn("initial_task", json.loads(Path(original["output"]).read_text())["contract"])
        finalizer_calls = [row for row in trace if row["stage"] == "finalize_plan"]
        self.assertEqual([False, True], [row["repair"] for row in finalizer_calls])
        self.assertEqual(["missing", "contract.initial_task"], [row["initial_task_path"] for row in finalizer_calls])
        accepted = [row for row in state["report_repair_history"] if row["repair"]["original_stage"] == "finalize_plan"]
        self.assertEqual(1, len(accepted))
        self.assertEqual(original["events"], accepted[0]["repair"]["applied_original_events"])

    def test_oversized_finalizer_repair_starts_a_fresh_review_by_itself_then_awaits_approval(self):
        # 2026-10-05 self-build: the rejected final review's repair handoff exceeded 256 KiB, and every
        # resume retried the same unlaunchable repair. A resume then started a fresh review, but the run
        # still paused to ask a person for that resume (2026-11-06). The runner now archives the spent
        # repair and starts the fresh review itself.
        fixture = self.fixture_for("oversized")
        run, state, view, trace = self.plan(fixture)
        self.assertNotIn("pending_report_repair", state)
        archived = state["report_repair_archive"][-1]
        pending = archived["repair"]
        self.assertEqual(("finalize_plan", 0), (pending["original"]["stage"], pending["attempts"]))
        self.assertLess(Path(pending["original"]["output"]).stat().st_size, repair_support.runner.REPAIR_REPORT_BYTES)
        self.assertIn("cannot launch from its saved inputs", archived["reason"])
        self.assertTrue(all(Path(path).is_file() for path in pending["pins"]))
        restarts = [row for row in state["user_events"] if row["kind"] == "automatic_unlaunchable_repair_restart"]
        self.assertEqual(["finalize_plan"], [row["stage"] for row in restarts])
        self.assertIn("Complete report-repair handoff exceeds", restarts[0]["reason"])
        self.assertEqual([False], [row["repair"] for row in trace if row["stage"] == "finalize_plan"])

        # The fresh review is a third plan-review call: it stops at the allowance as any review does.
        self.assertEqual(
            ("PAUSED_PLANNING_BUDGET", "finalize_plan"),
            (state["status"], state["next_stage"]),
            state.get("stop_reason"),
        )
        self.assertIn("2/2 plan-review calls used", state["stop_reason"])
        self.assertEqual(2, state["planning"]["plan_review_calls"])

        fixture.launch(["--run-dir", str(run), "--planning-review-call-limit", "3"], 0)
        fixture.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 2)
        run, state = fixture.saved()
        view = json.loads(fixture.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        trace = [json.loads(line) for line in (fixture.root / "stage-repair-trace.jsonl").read_text().splitlines()]
        self.assert_approval_boundary(fixture, state, view, trace)
        self.assertEqual([False, False], [row["repair"] for row in trace if row["stage"] == "finalize_plan"])
        self.assertEqual(3, state["planning"]["plan_review_calls"])

    def test_investigator_repairs_archive_name_and_event_citation_then_runs_scratch(self):
        fixture = self.fixture_for("investigator")
        run, state, view, trace = self.plan(fixture)
        # Track A1: the first diagnosis repairs the malformed report (PAUSED_REPEATED_FAILURE) while
        # retaining the two spent review calls; PAUSED_PLANNING_BUDGET stops directly for the human
        # at 2/2 without launching a second Investigator to silently raise review_call_limit.
        self.assertEqual("PAUSED_PLANNING_BUDGET", state["status"], state.get("stop_reason"))
        self.assertEqual(2, state["planning"]["plan_review_calls"])
        self.assertEqual(2, autoplanner.review_call_limit(state))
        identities = ["finalize_plan:PAUSED_REPEATED_FAILURE"]
        diagnoses = state["stuck_investigations"]
        observed = json.dumps({"investigations": diagnoses, "trace": trace}, indent=2)
        self.assertEqual(identities, [row["identity"] for row in diagnoses], observed)
        originals = [row for row in state["stages"] if row["stage"] == "investigate_stuck" and row.get("rejected")]
        self.assertEqual(1, len(originals), observed)
        for original in originals:
            self.assertIn("did not exit 0", original["rejection_reason"])
            self.assertTrue(Path(original["output"]).parent.name.startswith("archived-"))
            rejected = json.loads(Path(original["output"]).read_text())
            support.validate_schema(rejected, stuck.SCHEMA)
            self.assertIn("run/archived-", rejected["probe"])
            self.assertTrue(stuck.cited_files(rejected, fixture.project, fixture.saved()[0]))
            self.assertFalse(any(ref.startswith("event:") for ref in rejected["evidence_refs"]))
        investigation_calls = [row for row in trace if row["stage"] == "investigate_stuck"]
        self.assertEqual([False, True], [row["repair"] for row in investigation_calls], observed)
        self.assertEqual(
            [identities[0], identities[0]],
            [row["stuck_identity"] for row in investigation_calls],
            observed,
        )
        repairs = [row for row in investigation_calls if row["repair"]]
        for repair, diagnosis in zip(repairs, diagnoses, strict=False):
            self.assertTrue(repair["has_scratch_map"])
            self.assertFalse(any(ref.startswith("event:") for ref in repair["evidence_refs"]))
            self.assertEqual("retried", diagnosis["outcome"])
            self.assertEqual(0, diagnosis["probe_result"]["exit_code"])
            self.assertIn("diagnosed missing concern decisions", diagnosis["probe_result"]["tail"])
            self.assertEqual(repair["probe"], diagnosis["probe"])
        # Explicitly raising the limit resumes with the retained Investigator correction to approval.
        fixture.launch(["--run-dir", str(run), "--planning-review-call-limit", "3", "--no-chat"], 0)
        fixture.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 2)
        run, state = fixture.saved()
        view = json.loads(fixture.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        trace = [json.loads(line) for line in (fixture.root / "stage-repair-trace.jsonl").read_text().splitlines()]
        self.assert_approval_boundary(fixture, state, view, trace)
        self.assertEqual(3, state["planning"]["plan_review_calls"])
        self.assertEqual(3, autoplanner.review_call_limit(state))


if __name__ == "__main__":
    unittest.main()
