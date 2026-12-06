"""Regression tests for report_repair handoff/schema compaction, unlaunchable repair archiving/restoration, and route revalidation."""

from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode as runner
import autocode_goals as goals
import autocode_recovery_limits as recovery_limits
import autocode_report_repair_context as report_repair_context
import autocode_report_repair_queue as repair_queue
import autocode_report_source as report_source
import autocode_resolve_repair_job as resolve_repair_job
import autocode_run_actions as run_actions
import autocode_run_records as run_records
import autocode_stage_recovery as stage_recovery
import autocode_stage_stalls as stage_stalls
import autocode_support as support
import autocode_util as util
import goal_fixtures


class SharedCauseBReportRepairAndReconciliationTests(unittest.TestCase):
    """Self-validation report-check heredocs never bloat report_repair, and 3x unlaunchable repairs reconcile cleanly."""

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(scratch).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "README.md").write_text("# Search\n")
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=T", "-c", "user.email=t@e.t", "add", "README.md"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=T", "-c", "user.email=t@e.t", "commit", "-qm", "init"],
            check=True,
        )
        self.run = self.root / ".autocode" / "runs" / "run-1"
        self.run.mkdir(parents=True)

    def test_report_check_heredocs_excluded_from_planning_repair_and_resolver_checks_only(self):
        events = self.run / "revise.jsonl"
        huge_heredoc = (
            "/usr/bin/python3 /ws/tools/autocode.py report-check --spec /ws/spec.json - <<'JSONEOF'\n"
            + ("x" * 95_000)
            + "\nJSONEOF"
        )
        real_probe = "python3 -c 'print(1 + 1)'"
        rows = [
            {
                "type": "item.completed",
                "item": {"id": "cmd-1", "type": "command_execution", "command": real_probe, "exit_code": 0},
            },
            *[
                {
                    "type": "item.completed",
                    "item": {
                        "id": f"cmd-{idx + 2}",
                        "type": "command_execution",
                        "command": huge_heredoc,
                        "exit_code": 0,
                    },
                }
                for idx in range(3)
            ],
            {"type": "turn.completed"},
        ]
        events.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

        self.assertEqual([], report_source.original_executed_checks(events, stage="revise_plan"))
        self.assertEqual([], resolve_repair_job._executed_checks(str(events), stage="revise_plan"))

        expected = [{"command": real_probe, "exit_code": 0, "evidence_ref": "event:cmd-1"}]
        self.assertEqual(expected, report_source.original_executed_checks(events, stage="requirements_gather"))
        self.assertEqual(expected, report_source.original_executed_checks(events, stage="builder"))
        self.assertEqual(expected, resolve_repair_job._executed_checks(str(events), stage="builder"))

    def test_third_unlaunchable_repair_archives_pending_and_admits_retry_failed_stage(self):
        snap = support.snapshot(self.root)
        state = {
            "version": 3,
            "workspace": str(self.root),
            "run_dir": str(self.run),
            "task": "Build search",
            "task_id": "task-1",
            "status": "RUNNING",
            "phase": "PLANNING",
            "next_stage": "revise_plan",
            "iteration": 1,
            "settings": {
                "engine": "opencode",
                "roles": {
                    "planner": {"model": "zai-coding-plan/glm-5.3", "reasoning_effort": "high"},
                    "plan_reviewer": {"model": "openai/gpt-6-sol", "reasoning_effort": "high"},
                },
                "report_repair": {"max_attempts": 2},
                "limits": {},
            },
            "stages": [],
            "history": [],
            "user_events": [],
        }
        goal_fixtures.approve_fixture(state, goals)
        state.update(next_stage="revise_plan", phase="PLANNING", status="RUNNING")
        state["settings"]["joint_planning"] = True
        state["goal_contract"].update(approval_status="draft", approval_event=None)

        def queue_attempt(idx: int, reason_text: str):
            out = self.run / f"revise-{idx}.json"
            ev = self.run / f"revise-{idx}.jsonl"
            bef = self.run / f"revise-{idx}.before.json"
            aft = self.run / f"revise-{idx}.after.json"
            sch = self.run / "schema.json"
            out.write_text("{}")
            ev.write_text(json.dumps({"type": "turn.completed"}) + "\n")
            bef.write_text(json.dumps(snap))
            aft.write_text(json.dumps(snap))
            sch.write_text("{}")
            rec = {
                "role": "planner",
                "stage": "revise_plan",
                "iteration": 1,
                "output": str(out),
                "events": str(ev),
                "before_ref": str(bef),
                "after_ref": str(aft),
                "schema": str(sch),
                "exit_code": 0,
                "source_revision": snap["revision"],
                "contract_hash": state["goal_contract"]["hash"],
            }
            runner.failures.record(state, rec, ValueError(reason_text), support.now())
            rec["rejected"] = True
            state["stages"].append(rec)
            self.assertTrue(repair_queue.queue(state, rec, ValueError(reason_text), completed=lambda: True))
            return rec

        error = support.Paused(
            "PAUSED_REPORT_REPAIR_INPUT", "Complete report-repair handoff exceeds 262144 bytes; no unbounded repair."
        )
        # First 2 unlaunchable repairs restart automatically; distinct error texts keep streak == 1 (< 3).
        queue_attempt(1, "First distinct validation error")
        self.assertTrue(stage_recovery.restart_unlaunchable_repair(state, self.run, self.root, error))
        queue_attempt(2, "Second distinct validation error")
        self.assertTrue(stage_recovery.restart_unlaunchable_repair(state, self.run, self.root, error))

        # Strike 3 pauses PAUSED_REPEATED_FAILURE and archives pending_report_repair cleanly.
        last_rec = queue_attempt(3, "Third distinct validation error")
        self.assertEqual(1, state["failure_history"][last_rec["failure_key"]]["streak"])
        with self.assertRaises(support.Paused) as paused:
            stage_recovery.restart_unlaunchable_repair(state, self.run, self.root, error)
        self.assertEqual("PAUSED_REPEATED_FAILURE", paused.exception.status)
        self.assertNotIn("pending_report_repair", state)
        self.assertEqual(3, len(state["report_repair_archive"]))
        self.assertIsNone(recovery_limits.repeated_failure_retry_refusal(state))

        # Plain resume still holds PAUSED_REPEATED_FAILURE, while --retry-failed-stage authorizes cleanly.
        with self.assertRaises(support.Paused):
            runner.repeated_failure_resume_guard(state, self.root)
        auth = stage_recovery.authorize_failure_retry(state, self.run, self.root)
        self.assertEqual(last_rec["failure_key"], auth["failure_key"])
        runner.repeated_failure_resume_guard(state, self.root, authorization=auth)
        self.assertTrue(auth["consumed"])

        # Pre-fix checkpoint shape (pending_report_repair left at attempts=0 after 2 archived unlaunchables)
        # is also recognized and reconciled without deadlock.
        pre_fix = copy.deepcopy(state)
        pre_fix["pending_report_repair"] = pre_fix["report_repair_archive"].pop()["repair"]
        self.assertTrue(stage_stalls.exhausted_unlaunchable_pending(pre_fix))
        self.assertFalse(repair_queue.pending_repair_dispatchable(pre_fix))
        self.assertIsNone(recovery_limits.repeated_failure_retry_refusal(pre_fix))
        auth_pre_fix = stage_recovery.authorize_failure_retry(pre_fix, self.run, self.root)
        self.assertNotIn("pending_report_repair", pre_fix)
        self.assertEqual(last_rec["failure_key"], auth_pre_fix["failure_key"])


class SharedCauseB3AndFChubbyTesterRepairAndInvestigatorTests(unittest.TestCase):
    """Tester report_repair compacts open_lines mutant-log bloat and preserves Investigator guidance across interruptions."""

    def test_tester_changed_code_citation_context_strips_forbidden_mutant_log_bloat(self):
        obligations = [
            {
                "gap_id": f"src/chubby/cell.py:{idx}:4d6ca2b7",
                "handle": f"L{idx:03d}",
                "path": "src/chubby/cell.py",
                "line": idx,
                "source_line": f"    return lease_epoch + {idx}",
                "sha256": "4d6ca2b703cf4fe6a298a12cc939051226dc1be1ef8812d93ce1cc02849da09d",
                "executed": True,
                "mutation_demonstrated": False,
                "mutation_outcomes": ["survived"],
                "fallback": None,
                "status": "reason_required",
                "reason": "Changed product line was executed, but no mutation failure demonstrated test sensitivity.",
                "evidence": [
                    f"/Users/example/.autocode/runs/chubby/regression-proof/20261116/changed-code/mutant-{idx:04d}.log"
                ],
            }
            for idx in range(1, 601)
        ]
        raw_bytes = len(json.dumps(obligations, separators=(",", ":")).encode("utf-8"))
        self.assertGreater(raw_bytes, 300_000)

        state = {
            "regression_proof": {
                "path": "/ws/.autocode/runs/chubby/regression-proof/20261116/summary.json",
                "source_revision": "rev-chubby",
                "changed_code_evidence": {
                    "source_revision": "rev-chubby",
                    "obligations": obligations,
                },
            }
        }
        citation = report_repair_context.changed_code_citation_context(
            state, {"original": {"source_revision": "rev-chubby"}}, "tester"
        )
        open_lines = citation["open_lines"]
        self.assertEqual(600, len(open_lines))
        compacted_bytes = len(json.dumps(open_lines, separators=(",", ":")).encode("utf-8"))
        self.assertLess(compacted_bytes, 135_000)
        self.assertLess(compacted_bytes, raw_bytes // 2)
        sample = open_lines[0]
        for kept in ("handle", "path", "line", "source_line", "executed", "mutation_demonstrated", "mutation_outcomes"):
            self.assertIn(kept, sample)
        for stripped in ("evidence", "sha256", "fallback", "reason", "gap_id"):
            self.assertNotIn(stripped, sample)

        # Legacy rows without 'handle' retain 'gap_id' for compatibility.
        legacy_row = {k: v for k, v in obligations[0].items() if k != "handle"}
        state["regression_proof"]["changed_code_evidence"]["obligations"] = [legacy_row]
        legacy_citation = report_repair_context.changed_code_citation_context(
            state, {"original": {"source_revision": "rev-chubby"}}, "tester"
        )
        self.assertIn("gap_id", legacy_citation["open_lines"][0])
        self.assertNotIn("evidence", legacy_citation["open_lines"][0])


class SharedCauseHKiloDecoratedRepairAndStageLessonsTests(unittest.TestCase):
    """Inline provider-decorated repair schemas stay compact (#47 1) and stage_lessons keeps repair lessons (#47 2B)."""

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="kilo-repair-schema-"))
        self.root = Path(scratch).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "engine.py").write_text("x = 1\n")
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@e", "add", "engine.py"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "init"],
            check=True,
        )
        self.run = self.root / ".autocode" / "runs" / "r1"
        (self.run / "iterations" / "001").mkdir(parents=True)

    def _large_tester_schema_and_assessment(self, count: int = 684) -> tuple[dict, dict]:
        import autocode_changed_code_review as cc_review

        sol_path = Path(support.__file__).resolve().parent / "autocode-schemas" / "v2" / "sol-report.schema.json"
        base_schema = json.loads(sol_path.read_text(encoding="utf-8"))
        base_props = {cc_review.FIELD: copy.deepcopy(cc_review.SCHEMA), **base_schema["properties"]}
        offered_base = {**base_schema, "properties": base_props}
        obligations = [
            {
                "gap_id": f"changed-code:{idx:064x}",
                "handle": f"L{idx}",
                "path": "chubby/engine.py",
                "sha256": "a" * 64,
                "line": idx,
                "source_line": f"line_{idx} = {idx}",
                "status": "reason_required",
                "mutation_outcomes": [],
            }
            for idx in range(1, count + 1)
        ]
        assessment = {"schema": 1, "source_revision": "rev-1", "status": "UNVERIFIED", "obligations": obligations}
        gen_schema = cc_review.generation_schema(offered_base, assessment, "tester")
        return gen_schema, assessment

    def test_kilo_and_opencode_decorated_large_tester_repair_prompt_compacts_below_handoff_cap(self):
        import autocode_changed_code_review as cc_review
        import autocode_report_edits as report_edits
        import autocode_role_launch as role_launch
        from providers import opencode

        gen_schema, assessment = self._large_tester_schema_and_assessment(684)
        schema_path = self.run / "iterations" / "001" / "validator-01.schema.json"
        schema_path.write_text(json.dumps(gen_schema))
        rejected_report = {
            "verdict": "PASS",
            "checks_run": ["python3 -m unittest"],
            "checks": [{"command": "python3 -m unittest", "exit_code": 0, "evidence_ref": "event:1"}],
            "findings": [],
            "finding_dispositions": [],
            "unverified_criteria": [],
            "criterion_results": [{"id": "AC1", "status": "PASS", "evidence_refs": ["check:1"]}],
            "end_to_end_result": {
                "status": "PASS",
                "summary": "All HTTP and WAL tests pass.",
                "evidence_refs": ["check:1"],
                "technical_result": None,
                "pending_human_criteria": [],
            },
            "changed_code_exceptions": None,
        }
        rejected_path = self.run / "iterations" / "001" / "validator-01.json"
        rejected_path.write_text(json.dumps(rejected_report))
        repair_schema_path = report_edits.prepare(
            schema_path,
            {
                "path": str(rejected_path),
                "sha256": util.file_hash(rejected_path),
                "format": "json",
                "content": rejected_report,
            },
            "tester",
        )
        repair_schema = util.read(repair_schema_path)
        saved_schema_copy = copy.deepcopy(repair_schema)
        # Uncompacted indented repair schema alone was ~166 KiB on chubby validator-06.
        self.assertGreater(len(json.dumps(repair_schema, indent=2).encode("utf-8")), 150_000)

        handoff_body = {"report_repair": True, "padding": "p" * 195_000}
        raw_prompt = "Repair instructions.\nCURRENT HANDOFF DATA\n" + json.dumps(handoff_body, separators=(",", ":"))
        self.assertLess(len(raw_prompt.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)

        kilo_adapter = runner.autocode_providers.resolve("kilocode")
        events_path = self.run / "iterations" / "001" / "validator-report-repair-01.jsonl"
        state = {"settings": {"engine": "opencode", "provider": "kilocode", "roles": {}}, "regression_proof": {}}
        worker_ctx = {"kilo_readonly_tools": True, "planning_report_recovery": True}

        kilo_decorated = role_launch.decorate_prompt(
            state, "tester", self.root, kilo_adapter, raw_prompt, repair_schema, events_path, worker_ctx
        )
        opencode_decorated = opencode.prompt_for_schema(raw_prompt, repair_schema, events_path)

        self.assertLess(len(kilo_decorated.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)
        self.assertLess(len(opencode_decorated.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)
        self.assertNotIn("x-autocode-report-edits", kilo_decorated)
        self.assertNotIn("changed-code:00000000", kilo_decorated)
        self.assertIn('"L1"', kilo_decorated)
        self.assertIn('"L684"', kilo_decorated)
        # Saved repair_schema is untouched and still validates both short handles and 64-hex ids.
        self.assertEqual(saved_schema_copy, repair_schema)
        val_schema = cc_review.validation_schema(gen_schema, assessment, "tester")
        enum_vals = val_schema["properties"][cc_review.FIELD]["items"]["properties"]["gap_id"]["enum"]
        self.assertIn("L1", enum_vals)
        self.assertIn(f"changed-code:{1:064x}", enum_vals)

    def test_retry_failed_stage_restores_attempts_zero_unlaunchable_repair_only_when_now_launchable(self):

        gen_schema, _ = self._large_tester_schema_and_assessment(684)
        snap = runner.source_scope.snapshot(self.root, {"workspace": str(self.root)}, base_snapshot=support.snapshot)
        state = {
            "version": 3,
            "workspace": str(self.root),
            "run_dir": str(self.run),
            "task": "Build chubby",
            "task_id": "task-chubby",
            "status": "RUNNING",
            "phase": "EXECUTING",
            "next_stage": "tester",
            "iteration": 1,
            "settings": {
                "engine": "opencode",
                "provider": "kilocode",
                "tool_containment": False,
                "report_repair": {"max_attempts": 2},
                "roles": {
                    role: {"engine": "opencode", "model": "openai/gpt-6-sol", "reasoning_effort": "high"}
                    for role in ("task_planner", "planner", "plan_reviewer", "builder", "tester", "resolver")
                },
                "limits": {},
            },
            "stages": [],
            "history": [],
            "user_events": [],
        }
        goal_fixtures.approve_fixture(state, goals)
        state.update(status="RUNNING", phase="EXECUTING", next_stage="tester")
        snap = runner.source_scope.snapshot(self.root, state, base_snapshot=support.snapshot)
        out = self.run / "iterations" / "001" / "validator-04.json"
        ev = self.run / "iterations" / "001" / "validator-04.jsonl"
        bef = self.run / "iterations" / "001" / "validator-04.before.json"
        aft = self.run / "iterations" / "001" / "validator-04.after.json"
        sch = self.run / "iterations" / "001" / "validator-04.schema.json"
        out.write_text(
            json.dumps(
                {
                    "verdict": "PASS",
                    "checks_run": ["python3 -m unittest"],
                    "checks": [{"command": "python3 -m unittest", "exit_code": 0, "evidence_ref": "event:1"}],
                    "findings": [],
                    "finding_dispositions": [],
                    "unverified_criteria": [],
                    "criterion_results": [],
                    "end_to_end_result": {
                        "status": "PASS",
                        "summary": "ok",
                        "evidence_refs": ["check:1"],
                        "technical_result": None,
                        "pending_human_criteria": [],
                    },
                }
            )
        )
        ev.write_text("")
        bef.write_text("{}")
        aft.write_text("{}")
        sch.write_text(json.dumps(gen_schema))
        rec = {
            "role": "tester",
            "stage": "tester",
            "iteration": 1,
            "output": str(out),
            "events": str(ev),
            "before_ref": str(bef),
            "after_ref": str(aft),
            "schema": str(sch),
            "exit_code": 0,
            "source_revision": snap["revision"],
            "contract_hash": state["goal_contract"]["hash"],
            "rejected": True,
            "rejection_reason": "Missing changed_code_exceptions for L1",
        }
        runner.failures.record(state, rec, ValueError(rec["rejection_reason"]), support.now())
        state["stages"].append(rec)
        self.assertTrue(repair_queue.queue(state, rec, ValueError(rec["rejection_reason"]), completed=lambda: True))
        archived_repair = state.pop("pending_report_repair")
        state["report_repair_archive"] = [
            {
                "at": support.now(),
                "reason": f"Unchanged repeated failure hold: {stage_stalls.CANNOT_LAUNCH}",
                "repair": copy.deepcopy(archived_repair),
            }
            for _ in range(4)
        ]
        state.update(status="PAUSED_REPEATED_FAILURE", phase="PAUSED_OR_BLOCKED", next_stage="tester")
        run_records.write_json(self.run / "state.json", state)

        from providers import kilocode_policy

        kilo_adapter = runner.autocode_providers.resolve("kilocode")
        with (
            patch.object(runner, "opencode", kilo_adapter),
            patch.object(kilo_adapter, "check_models", return_value=None),
            patch.object(kilo_adapter, "validate_effort", return_value=None),
            patch.object(kilocode_policy, "restrict", side_effect=lambda argv, child, *_a, **_kw: (argv, child)),
        ):
            args_r, parser = runner.cli_args.parse(
                None,
                [
                    "--workspace",
                    str(self.root),
                    "--run-dir",
                    str(self.run),
                    "--resume-paused",
                    "--retry-failed-stage",
                    "--no-chat",
                ],
                runner.opencode.DEFAULT_MODELS,
            )
            self.assertIsNone(
                run_actions.handle(runner, args_r, parser, state, self.run / "state.json", self.run, self.root)
            )
        self.assertEqual("RUNNING", state["status"])
        self.assertIsNotNone(state.get("pending_report_repair"))
        self.assertEqual(0, state["pending_report_repair"]["attempts"])
        self.assertEqual(3, len(state["report_repair_archive"]))

        # When the raw repair handoff genuinely exceeds 262,144 bytes, it stays archived.
        oversized_state = copy.deepcopy(state)
        oversized_repair = oversized_state.pop("pending_report_repair")
        oversized_repair["error"] = "E" * 300_000
        oversized_state["report_repair_archive"].append(
            {
                "at": support.now(),
                "reason": f"Unchanged repeated failure hold: {stage_stalls.CANNOT_LAUNCH}",
                "repair": oversized_repair,
            }
        )
        self.assertFalse(
            stage_recovery.restore_launchable_unlaunchable_repair(runner, oversized_state, self.run, self.root)
        )
        self.assertNotIn("pending_report_repair", oversized_state)


class MultiRevisionFinalizeAndProbeRepairCompactionTests(unittest.TestCase):
    """Issue #4574: r10 23-criterion finalize_plan and multi-probe tester repairs compact duplicate grounding below 256 KiB."""

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="repair-4574-"))
        self.root = Path(scratch).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        for name in ("stage_decisions.py", "workflow.py"):
            (self.root / name).write_text("VALUE = 1\n")
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@e", "add", "."],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "init"],
            check=True,
        )
        self.run = self.root / ".autocode" / "runs" / "r10"
        (self.run / "iterations" / "005").mkdir(parents=True)

    def _resolve_same_as(self, obj, root):
        if isinstance(obj, dict):
            if set(obj) == {"same_as"} and isinstance(obj["same_as"], str) and obj["same_as"].startswith("#/"):
                cur = root
                for part in obj["same_as"][2:].split("/"):
                    cur = cur[int(part)] if isinstance(cur, list) else cur[part]
                return copy.deepcopy(cur)
            return {k: self._resolve_same_as(v, root) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._resolve_same_as(item, root) for item in obj]
        return obj

    def _build_r10_finalize_state(self, *, full_rejected_contract: bool = False) -> tuple[dict, dict, Path]:
        from units import autoplanner

        cited_sentences = [
            f"Requirement sentence {idx} recorded on 2026-12-05 specifies combined stage skip check behavior {idx} "
            f"across stage_decisions.py and workflow.py without altering public exit codes."
            for idx in range(1, 24)
        ]
        extra_sentences = [
            f"Background issue commentary paragraph {idx} describes historical context, benchmarking notes, "
            f"and non-binding discussion from earlier rollout logs that PR 1 leaves out of scope."
            for idx in range(1, 86)
        ]
        task_text = " ".join([*cited_sentences, *extra_sentences])
        out_of_scope = [
            {
                "source_id": "task:0",
                "quote": sentence,
                "reason": "Issue background or framing commentary outside PR 1 behavioral scope.",
            }
            for sentence in extra_sentences
        ]

        def make_criterion(idx: int, date_literal: str = "2026-12-05") -> dict:
            detail = (
                f"Given a saved combined-review run on {date_literal} with stage_skips and workflow state {idx}, "
                f"when status inspection projects stage_decisions and pipeline rows for case {idx}, "
                f"then the tester skip entry is preserved deterministically with exact covered_by metadata "
                + ("and verified against replay invariants. " * 14)
            )
            return {
                "id": f"AC{idx}",
                "criterion": detail,
                "verification_method": f"python3 -m unittest tests.test_case_{idx}",
                "human_review": False,
                "sources": [{"source_id": "task:0", "quote": cited_sentences[idx - 1]}],
            }

        saved_criteria = [make_criterion(idx) for idx in range(1, 23)]
        revised_criteria = [*copy.deepcopy(saved_criteria), make_criterion(23)]
        bad_final_criteria = [*copy.deepcopy(saved_criteria), make_criterion(23, date_literal="2026-12-06")]

        requirements = [
            {
                "id": f"R{idx}",
                "text": f"Preserve deterministic combined-review skip reporting for scenario {idx}.",
                "source_quote": cited_sentences[idx - 1],
            }
            for idx in range(1, 16)
        ]
        contract_body = {
            "intended_outcome": "Record deterministic tester skip decisions on combined-review runs.",
            "task_kind": "implement",
            "required_behaviors": [
                f"Behavior {idx}: combined-review Builder handoff records one tester skip entry with covered_by "
                + ("without changing stage routing. " * 6)
                for idx in range(1, 19)
            ],
            "scope_exclusions": [f"Exclusion {idx}: no new CLI flag or schema version bump." for idx in range(1, 12)],
            "constraints": [
                f"Constraint {idx}: preserve existing public status keys and line limits across modules."
                for idx in range(1, 16)
            ],
            "important_failure_cases": [
                f"Failure case {idx}: malformed or absent stage_skips must not crash view projection."
                for idx in range(1, 12)
            ],
            "permission_boundaries": ["stage_decisions.py", "workflow.py"],
            "deliverables": ["stage_decisions.py", "workflow.py"],
            "technical_approach": "Project stage_skips deterministically at Builder exit. " * 110,
            "milestones": [
                {
                    "id": "M1",
                    "title": "Combined-review skip projection",
                    "summary": "Record and project tester skip rows.",
                    "deliverables": ["stage_decisions.py", "workflow.py"],
                    "acceptance_criteria": [f"AC{idx}" for idx in range(1, 23)],
                    "validation_plan": ["python3 -m unittest"],
                }
            ],
            "acceptance_criteria": saved_criteria,
            "accepted_assumptions": [],
            "open_blocking_questions": [],
            "initial_task": {
                "objective": "Implement combined-review skip recording",
                "affected_paths": ["stage_decisions.py", "workflow.py"],
                "kind": "implement",
                "milestone_id": "M1",
                "requirements": [f"R{idx}" for idx in range(1, 10)],
                "acceptance_criteria": [f"AC{idx}" for idx in range(1, 23)],
                "validation_plan": ["python3 -m unittest"],
            },
        }
        state: dict = {
            "version": 3,
            "workspace": str(self.root),
            "run_dir": str(self.run),
            "task": task_text,
            "task_id": "task-4574",
            "status": "RUNNING",
            "phase": "PLANNING",
            "next_stage": "finalize_plan",
            "iteration": 5,
            "settings": {
                "engine": "opencode",
                "provider": "kilocode",
                "joint_planning": True,
                "report_repair": {"max_attempts": 2},
                "roles": {
                    role: {
                        "engine": "opencode",
                        "provider": "agy" if role in ("plan_reviewer", "tester", "completion") else None,
                        "model": "gemini-4-neon" if role in ("plan_reviewer", "tester", "completion") else "glm-5.4",
                        "reasoning_effort": "high",
                    }
                    for role in (
                        "requirements",
                        "planner",
                        "plan_reviewer",
                        "task_planner",
                        "builder",
                        "tester",
                        "completion",
                        "resolver",
                    )
                },
                "limits": {},
            },
            "stages": [],
            "history": [],
            "user_events": [
                {"id": "feedback-1", "kind": "feedback", "actor": "user_cli", "text": "Keep check commands sandboxed."}
            ],
            "brief_feedback": [{"id": "feedback-1", "actor": "user_cli", "text": "Keep check commands sandboxed."}],
            "answers": {
                "Q1": {"id": "Q1", "text": "Keep combined routing scoped to glm_first_v1.", "actor": "user_cli"}
            },
            "source_log": [
                {"id": "task:0", "kind": "task", "text": task_text},
                {
                    "id": "issue:charlieanna/autocode#4552",
                    "kind": "linked_issue",
                    "ref": "charlieanna/autocode#4552",
                    "title": "9-stage spine",
                    "text": "Detailed issue description. " * 120,
                    "body": "Detailed issue description. " * 120,
                },
            ],
            "findings_ledger": [
                {
                    "id": "F-101",
                    "source_role": "tester",
                    "severity": "major",
                    "blocking": True,
                    "status": "open",
                    "finding": "Check command needed clean-copy environment variable.",
                    "evidence": ["validator-01.json"],
                }
            ],
            "requirements_handoff": {
                "output": str(self.run / "req.json"),
                "answers_seen": ["Q1"],
                "report": {
                    "job": "build",
                    "task_kind": "implement",
                    "summary": "Detailed requirements summary. " * 110,
                    "intended_outcome": contract_body["intended_outcome"],
                    "requirements": requirements,
                    "required_behaviors": list(contract_body["required_behaviors"]),
                    "constraints": list(contract_body["constraints"]),
                    "acceptance_tests": [f"Test scenario {idx}: " + ("verify behavior " * 16) for idx in range(1, 20)],
                    "ignored_statements": [s for s in extra_sentences[:45]],
                    "ignored_requirements": [],
                    "open_questions": [{"id": "Q1", "question": "Which workflow mode?"}],
                    "conflicts": [],
                    "approach": {"summary": "Approach notes. " * 150, "pieces": [], "band": "medium"},
                    "ambiguity_audit": {"status": "clear", "notes": "Audited. " * 90},
                    "source_refs": ["stage_decisions.py", "workflow.py"],
                },
            },
            "goal_contract": {
                "revision": 10,
                "hash": util.digest(contract_body),
                "approval_status": "approved",
                "body": copy.deepcopy(contract_body),
            },
            "acceptance_criteria": copy.deepcopy(saved_criteria),
        }
        trace_rows = [{"requirement_id": r["id"], "status": "covered", "criteria": ["AC1"]} for r in requirements]
        revised_body = {
            **copy.deepcopy(contract_body),
            "acceptance_criteria": revised_criteria,
            "source_trace": {"out_of_scope": copy.deepcopy(out_of_scope), "negation_waivers": []},
        }
        state["planning"] = {
            "reports": {
                "draft_plan": {
                    "output": str(self.run / "draft.json"),
                    "report": {
                        "summary": "Initial revision draft. " * 70,
                        "requirement_trace": copy.deepcopy(trace_rows),
                        "alternatives": ["Alternative A " * 60],
                        "contract": copy.deepcopy(revised_body),
                    },
                },
                "review_plan": {
                    "output": str(self.run / "review.json"),
                    "report": {
                        "summary": "Reviewed draft r10. " * 60,
                        "concerns": [
                            {
                                "id": "C1",
                                "concern": "Ensure AC23 cites the exact check order.",
                                "requested_change": "Add AC23 covering the five check commands.",
                                "acceptance_test": "tests.test_case_23",
                                "blocking": True,
                            }
                        ],
                        "obligation_decisions": [],
                        "source_trace": {"out_of_scope": copy.deepcopy(out_of_scope), "negation_waivers": []},
                    },
                },
                "revise_plan": {
                    "output": str(self.run / "revise.json"),
                    "report": {
                        "summary": "Revised draft addressing C1. " * 60,
                        "responses": [
                            {
                                "concern_id": "C1",
                                "action": "accepted",
                                "response": "Added AC23 with the five check commands and exact citations. " * 30,
                            }
                        ],
                        "requirement_trace": copy.deepcopy(trace_rows),
                        "contract_changes": [],
                        "conflict_resolutions": [],
                        "contract": copy.deepcopy(revised_body),
                    },
                },
            }
        }
        snap = runner.source_scope.snapshot(self.root, state, base_snapshot=support.snapshot)
        schema_obj = copy.deepcopy(autoplanner.SCHEMAS["finalize_plan"])
        schema_path = self.run / "iterations" / "005" / "plan-finalize-01.schema.json"
        schema_path.write_text(json.dumps(schema_obj))

        final_contract = (
            {**copy.deepcopy(revised_body), "acceptance_criteria": bad_final_criteria}
            if full_rejected_contract
            else {
                "retain_contract": f"r10:{state['goal_contract']['hash']}",
                "acceptance_criteria": {"add": [bad_final_criteria[-1]], "replace": [], "remove": []},
                "open_blocking_questions": [],
            }
        )
        rejected_report = {
            "summary": "Finalized r10 plan after checking C1. " * 35,
            "decisions": [
                {
                    "concern_id": "C1",
                    "decision": "accepted",
                    "rationale": "AC23 captures the exact check list. " * 40,
                    "acceptance_test": "tests.test_case_23",
                    "resolved": True,
                }
            ],
            "contract_changes": [],
            "conflict_resolutions": [],
            "obligation_decisions": [],
            "requirement_trace": [] if not full_rejected_contract else copy.deepcopy(trace_rows),
            "source_trace": {"out_of_scope": copy.deepcopy(out_of_scope), "negation_waivers": []},
            "contract": final_contract,
        }
        out_path = self.run / "iterations" / "005" / "plan-finalize-01.json"
        ev_path = self.run / "iterations" / "005" / "plan-finalize-01.jsonl"
        out_path.write_text(json.dumps(rejected_report))
        ev_path.write_text(json.dumps({"type": "turn.completed"}) + "\n")
        rec = {
            "role": "task_planner",
            "route_role": "plan_reviewer",
            "stage": "finalize_plan",
            "iteration": 5,
            "output": str(out_path),
            "events": str(ev_path),
            "schema": str(schema_path),
            "exit_code": 0,
            "source_revision": snap["revision"],
            "contract_hash": state["goal_contract"]["hash"],
            "contract_revision": 10,
            "rejected": True,
            "rejection_reason": (
                "The contract no longer traces to the original request: "
                "Criteria citing task:0 changed a number the source states: 2026, 12, 05"
            ),
        }
        state["stages"].append(rec)
        self.assertTrue(repair_queue.queue(state, rec, ValueError(rec["rejection_reason"]), completed=lambda: True))
        return state, rejected_report, out_path

    def test_multi_revision_23_criterion_finalize_plan_repair_compacts_below_cap_and_repairs_cleanly(self):
        import autocode_role_launch as role_launch

        for full_contract in (False, True):
            with self.subTest(full_rejected_contract=full_contract):
                state, rejected_report, _ = self._build_r10_finalize_state(full_rejected_contract=full_contract)
                saved_revise_contract = copy.deepcopy(state["planning"]["reports"]["revise_plan"]["report"]["contract"])
                saved_protected = goals.protected_contract_snapshot(state)
                captured: dict = {}

                def fake_run_role(**kwargs):
                    captured.update(kwargs)
                    repaired = copy.deepcopy(rejected_report)
                    if full_contract:
                        repaired["contract"]["acceptance_criteria"][-1]["criterion"] = repaired["contract"][
                            "acceptance_criteria"
                        ][-1]["criterion"].replace("2026-12-06", "2026-12-05")
                    else:
                        repaired["contract"]["acceptance_criteria"]["add"][0]["criterion"] = repaired["contract"][
                            "acceptance_criteria"
                        ]["add"][0]["criterion"].replace("2026-12-06", "2026-12-05")
                    out_file = self.run / "iterations" / "005" / "plan-finalize-report-repair-01.json"
                    out_file.write_text(json.dumps(repaired))
                    return repaired, {
                        "role": kwargs["role"],
                        "route_role": "plan_reviewer",
                        "stage": "finalize_plan_report_repair",
                        "original_stage": "finalize_plan",
                        "report_only": True,
                        "iteration": 5,
                        "output": str(out_file),
                        "events": str(out_file.with_suffix(".jsonl")),
                        "schema": str(kwargs["schema"]),
                        "exit_code": 0,
                        "runner_calls": 1,
                        "runner_retries": 0,
                    }

                with (
                    patch.object(runner, "run_role", side_effect=fake_run_role),
                    patch.object(runner, "accept_repaired_report") as accept_mock,
                ):
                    runner.execute_report_repair(state, self.run, self.root)

                accept_mock.assert_called_once()
                raw_prompt = captured["prompt"]
                raw_bytes = len(raw_prompt.encode("utf-8"))
                self.assertLess(raw_bytes, runner.REPAIR_HANDOFF_BYTES)

                agy_adapter = runner.autocode_providers.resolve("agy")
                decorated = role_launch.decorate_prompt(
                    state,
                    "finalize_plan",
                    self.root,
                    agy_adapter,
                    raw_prompt,
                    captured["schema"],
                    self.run / "ev.jsonl",
                    {"planning_report_recovery": True},
                    run_dir=self.run,
                )
                self.assertLess(len(decorated.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)

                data = json.loads(raw_prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
                self.assertEqual(rejected_report, data["rejected_report"]["content"])
                self.assertIn("2026, 12, 05", data["error"])
                self.assertTrue(data["source_inventory"])
                self.assertTrue(data["review_source_sentences"])
                self.assertEqual(1, len(data["open_findings"]))
                clar = data["clarification_context"]
                self.assertEqual({"Q1": state["answers"]["Q1"]}, clar["saved_answers"])
                self.assertEqual(state["brief_feedback"], clar["saved_feedback"])
                self.assertEqual(15, len(clar["requirements_handoff"]["report"]["requirements"]))
                self.assertEqual(
                    ["C1"], [c["id"] for c in clar["planning_exchange"]["review_plan"]["report"]["concerns"]]
                )
                self.assertEqual(
                    ["C1"], [r["concern_id"] for r in clar["planning_exchange"]["revise_plan"]["report"]["responses"]]
                )

                resolved_prot = self._resolve_same_as(data["protected_contract"], data)
                self.assertEqual(saved_protected, resolved_prot)
                resolved_revise = self._resolve_same_as(
                    clar["planning_exchange"]["revise_plan"]["report"]["contract"], data
                )
                for key, val in resolved_revise.items():
                    self.assertEqual(saved_revise_contract[key], val)

    def test_tester_repeated_inline_probe_commands_compact_losslessly_below_cap(self):
        import autocode_role_launch as role_launch

        shared_lines = [f"    assert check_invariant_{i}(state) is True\n" for i in range(1, 360)]

        def make_probe_cmd(ver: int) -> str:
            body = "".join([f"# probe v{ver}\n", *shared_lines, f"print('PROBE_V{ver}_OK')\n"])
            return (
                f"/usr/bin/python3 /ws/tools/autocode.py capture --mode conservative "
                f"--output .autocode/evidence/val-r12-probe-v{ver}.json -- python3 -c '{body}'"
            )

        rows = [
            *[
                {
                    "type": "item.completed",
                    "item": {
                        "id": f"item_{25 + idx}",
                        "type": "command_execution",
                        "command": make_probe_cmd(idx),
                        "exit_code": 0 if idx == 12 else 1,
                    },
                }
                for idx in range(1, 13)
            ],
            {"type": "turn.completed"},
        ]
        ev_path = self.run / "iterations" / "005" / "validator-02.jsonl"
        ev_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        uncompacted_checks = report_source.original_executed_checks(ev_path, stage="tester")
        self.assertGreater(len(json.dumps(uncompacted_checks, separators=(",", ":")).encode("utf-8")), 150_000)

        sol_schema_path = Path(support.__file__).resolve().parent / "autocode-schemas" / "v2" / "sol-report.schema.json"
        sch_path = self.run / "iterations" / "005" / "validator-02.schema.json"
        sch_path.write_text(sol_schema_path.read_text(encoding="utf-8"))

        rejected = {
            "verdict": "PASS",
            "checks_run": [make_probe_cmd(12)],
            "checks": [
                {
                    "command": make_probe_cmd(12),
                    "exit_code": 0,
                    "evidence_ref": ".autocode/evidence/val-r12-probe-v12.json",
                }
            ],
            "findings": [],
            "finding_dispositions": [],
            "unverified_criteria": [],
            "criterion_results": [
                {"id": f"AC{i}", "status": "PASS", "evidence_refs": ["check:1"]} for i in range(1, 24)
            ],
            "changed_code_exceptions": [
                {"gap_id": f"L{i}", "decision": "accept", "reason_kind": "defensive_branch", "reason": "r" * 400}
                for i in range(1, 25)
            ],
            "end_to_end_result": {
                "status": "PASS",
                "summary": "Verified.",
                "evidence_refs": ["check:1"],
                "technical_result": None,
                "pending_human_criteria": [],
            },
        }
        out_path = self.run / "iterations" / "005" / "validator-02.json"
        out_path.write_text(json.dumps(rejected))

        criteria = [
            {"id": f"AC{i}", "criterion": f"Detailed acceptance criterion {i}: " + ("c" * 700)} for i in range(1, 24)
        ]
        state: dict = {
            "version": 3,
            "workspace": str(self.root),
            "run_dir": str(self.run),
            "task": "Verify combined skip",
            "task_id": "task-4574",
            "status": "RUNNING",
            "phase": "EXECUTING",
            "next_stage": "tester",
            "iteration": 5,
            "acceptance_criteria": criteria,
            "goal_contract": {
                "revision": 12,
                "hash": "h" * 64,
                "approval_status": "approved",
                "body": {"milestones": []},
            },
            "settings": {
                "engine": "opencode",
                "report_repair": {"max_attempts": 2},
                "roles": {
                    "tester": {
                        "engine": "opencode",
                        "provider": "agy",
                        "model": "gemini-4-neon",
                        "reasoning_effort": "medium",
                    }
                },
                "limits": {},
            },
            "stages": [],
            "history": [],
            "user_events": [],
        }
        snap = runner.source_scope.snapshot(self.root, state, base_snapshot=support.snapshot)
        rec = {
            "role": "tester",
            "stage": "tester",
            "iteration": 5,
            "output": str(out_path),
            "events": str(ev_path),
            "schema": str(sch_path),
            "exit_code": 0,
            "source_revision": snap["revision"],
            "contract_hash": "h" * 64,
            "contract_revision": 12,
            "rejected": True,
            "rejection_reason": "A changed_code_exceptions decision describes a different line than L1",
        }
        state["stages"].append(rec)
        self.assertTrue(repair_queue.queue(state, rec, ValueError(rec["rejection_reason"]), completed=lambda: True))

        captured: dict = {}

        def stop_run_role(**kwargs):
            captured.update(kwargs)
            raise RuntimeError("LAUNCH_OK")

        with patch.object(runner, "run_role", side_effect=stop_run_role):
            with self.assertRaisesRegex(RuntimeError, "LAUNCH_OK"):
                runner.execute_report_repair(state, self.run, self.root)

        raw_prompt = captured["prompt"]
        self.assertLess(len(raw_prompt.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)
        agy_adapter = runner.autocode_providers.resolve("agy")
        decorated = role_launch.decorate_prompt(
            state,
            "tester",
            self.root,
            agy_adapter,
            raw_prompt,
            captured["schema"],
            self.run / "ev2.jsonl",
            {},
            run_dir=self.run,
        )
        self.assertLess(len(decorated.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)

        data = json.loads(raw_prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        compacted_checks = data["original_executed_checks"]
        self.assertEqual(len(uncompacted_checks), len(compacted_checks))
        for expected_row, row in zip(uncompacted_checks, compacted_checks, strict=True):
            self.assertEqual(expected_row["evidence_ref"], row["evidence_ref"])
            self.assertEqual(expected_row["exit_code"], row["exit_code"])
            reconstructed = report_repair_context.reconstruct_check_command(row, data)
            self.assertEqual(expected_row["command"], reconstructed)


if __name__ == "__main__":
    unittest.main()
