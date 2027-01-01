"""Report-only recovery tests: fixtures and mocked providers, no live model calls."""

import contextlib
import copy
import hashlib
import json
import shutil
import sys
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_resolve_repair_job as resolve_repair_job
import autocode_stage_recovery as stage_recovery
import autocode_stuck_job as stuck_job
from autocode_taskrun import TaskRun, TaskRunError
from goal_fixtures import body

from . import test_autocode as base
from . import test_subprocess
from .operational_fixtures import assert_operational_block
from .test_opencode import event, terminal

runner, support = base.runner, base.s


class RepairTests(unittest.TestCase):
    setUp = base.RetrofitTest.setUp

    def test_stage_less_legacy_record_keeps_repair_without_fabricating_a_handoff(self):
        self.state["settings"]["report_repair"] = {"max_attempts": 2}
        record = self.stage_record()
        record.pop("stage")
        self.assertTrue(
            runner.report_repair_queue.queue(self.state, record, ValueError("invalid"), completed=lambda: True)
        )
        pending = self.state["pending_report_repair"]
        self.assertIsNone(pending["revalidation_context"])
        self.state["next_stage"] = None
        pending["validation_runtime"] = "earlier runtime"
        with patch.object(runner, "load_stage_report") as load:
            self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
        load.assert_not_called()
        self.assertEqual(record, pending["original"])

    def test_runtime_change_revalidates_pinned_rejected_report_without_a_new_provider_call(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        pending["attempts"] = 2  # A repaired validator can settle even an exhausted repair queue.
        original = copy.deepcopy(pending["original"])
        original_bytes = Path(original["output"]).read_bytes()
        used = self.state.get("active_seconds")

        def apply(state, stage, value, record, workspace, run):
            self.assertEqual(original["events"], record["events"])
            self.assertEqual({"summary": "saved"}, value)
            state["stages"].append(record)
            state["history"].append(record)
            state["next_stage"] = "tester"

        with (
            patch.object(runner, "load_stage_report", return_value={"summary": "saved"}) as load,
            patch.object(runner, "apply_result", side_effect=apply),
            patch.object(runner, "run_role") as launch,
        ):
            runner.execute_report_repair(self.state, self.run, self.root)
        launch.assert_not_called()
        load.assert_called_once()
        self.assertEqual(used, self.state.get("active_seconds"))
        self.assertEqual(original_bytes, Path(original["output"]).read_bytes())
        self.assertNotIn("pending_report_repair", self.state)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertTrue(self.state["stages"][-1]["report_revalidated"])
        self.assertEqual("revalidated", self.state["report_repair_history"][-1]["result"])

    def test_revalidation_refuses_changed_pins_or_source_without_loading_the_report(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        original = pending["original"]
        for key in ("output", "events", "schema", "before_ref", "after_ref"):
            with self.subTest(changed=key):
                path = Path(original[key])
                saved = path.read_bytes()
                path.write_bytes(saved + b" ")
                with patch.object(runner, "load_stage_report") as load:
                    self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
                load.assert_not_called()
                path.write_bytes(saved)
        changed = self.root / "later-source.txt"
        changed.write_text("changed")
        with patch.object(runner, "load_stage_report") as load:
            self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
        load.assert_not_called()

    def test_revalidation_refuses_unowned_or_incomplete_attempts(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        initial = copy.deepcopy(self.state)
        cases = {
            "active provider": lambda state, item: state.update(active_stage={"stage": "builder"}),
            "uncertain artifacts": lambda state, item: state.update(uncertain_artifacts={"job": "unknown"}),
            "wrong stage": lambda state, item: state.update(next_stage="tester"),
            "missing source": lambda state, item: item["original"].pop("source_revision"),
            "invalid pins": lambda state, item: item.update(pins="not a pin map"),
            "not rejected": lambda state, item: item["original"].update(rejected=False),
            "failed process": lambda state, item: item["original"].update(exit_code=1),
            "timed out": lambda state, item: item["original"].update(timed_out=True),
            "interrupted": lambda state, item: item["original"].update(interrupted=True),
            "truncated": lambda state, item: item["original"].update(truncated_output=True),
            "other repair stage": lambda state, item: item.update(
                latest_rejected={**item["original"], "report_only": True, "original_stage": "tester"}
            ),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                state = copy.deepcopy(initial)
                change(state, state["pending_report_repair"])
                with patch.object(runner, "load_stage_report") as load:
                    self.assertFalse(runner.report_revalidation.revalidate(runner, state, self.run, self.root))
                load.assert_not_called()

    def test_revalidation_refuses_a_report_that_changes_during_its_copy(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        original = Path(pending["original"]["output"])
        before = original.read_bytes()
        copyfile = shutil.copyfile

        def altered_copy(source, destination):
            copyfile(source, destination)
            Path(destination).write_text('{"summary":"changed"}')

        with patch.object(runner.report_revalidation.shutil, "copyfile", side_effect=altered_copy):
            with self.assertRaises(support.Paused) as stopped:
                runner.report_revalidation.revalidate(runner, self.state, self.run, self.root)
        self.assertEqual("PAUSED_STALE_VALIDATION", stopped.exception.status)
        self.assertEqual(before, original.read_bytes())
        self.assertFalse(list(self.run.glob("revalidated-report-*")))

    def test_still_invalid_report_stays_archived_and_is_not_rechecked_until_runtime_changes(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        before = Path(pending["original"]["output"]).read_bytes()
        attempts = pending["attempts"]
        with patch.object(runner, "load_stage_report", side_effect=ValueError("still invalid")) as load:
            self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
            self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
        load.assert_called_once()
        self.assertEqual(before, Path(pending["original"]["output"]).read_bytes())
        self.assertEqual(attempts, pending["attempts"])
        self.assertEqual("still invalid", pending["revalidations"][-1]["reason"])
        self.assertEqual("rejected", pending["revalidations"][-1]["result"])

    def test_revalidation_of_a_repaired_report_uses_the_original_events(self):
        pending = self.queue(report='{"summary":"original"}')
        pending["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(5, ValueError("old validation"), report='{"summary":"repaired"}')
        pending["validation_runtime"] = "earlier runtime"
        original = pending["original"]
        repair = pending["latest_rejected"]
        original_context = {"attempt": original["output"], "nonce": "original-nonce", "source_revision": "original"}
        original.update(output_mode="report_file", capture_context=original_context)
        repair.update(output_mode="report_file", capture_context={**original_context, "nonce": "repair-nonce"})
        original_events = original["events"]

        def apply(state, stage, value, record, workspace, run):
            self.assertEqual(original_events, record["events"])
            self.assertEqual("report_file", record["output_mode"])
            self.assertEqual(original_context, record["capture_context"])
            state["stages"].append(record)
            state["history"].append(record)
            state["next_stage"] = "tester"

        with (
            patch.object(runner, "load_stage_report", return_value={"summary": "repaired"}) as load,
            patch.object(runner, "apply_result", side_effect=apply),
        ):
            self.assertTrue(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
        self.assertEqual(original_events, load.call_args.args[2]["events"])
        self.assertEqual(repair["events"], self.state["stages"][-1]["events"])
        self.assertEqual(2, len(self.state["stages"]), "a rejected repair is not counted as another paid call")

    def test_revalidation_of_a_sealed_tester_report_reads_the_copy_it_checked(self):
        # A Tester report with runner provenance is sealed when it loads (autocode_rework_policy.capture). Its
        # revalidation works on a private copy, which still carried the seal of the original paths, so every
        # resume after a validator update paused PAUSED_STALE_HANDOFF "Saved repair seal or evidence changed".
        provenance = {"task_id": "task-1", "contract_hash": "approved", "contract_revision": 3}
        report = json.dumps({"summary": "saved", **provenance})
        record = RepairTests.stage_record(self, report=report, stage="tester", **provenance)
        record["role"] = "tester"
        runner.rework_policy.capture(record, json.loads(report))
        self.assertIn("rework_evidence", record)
        self.state["settings"]["report_repair"] = {"max_attempts": 2}
        with self.assertRaises(runner.ReportRepairQueued):
            runner.reject_completed_stage(self.state, self.run, record, ValueError("Missing summary"))
        pending = self.state["pending_report_repair"]
        pending["validation_runtime"] = "earlier runtime"
        self.state["next_stage"] = "tester"
        seen = []

        def apply(state, stage, value, record, workspace, run):
            seen.append(record)
            state["stages"].append(record)
            state["history"].append(record)
            state["next_stage"] = "tester"

        with patch.object(runner, "apply_result", side_effect=apply):
            accepted = runner.report_revalidation.revalidate(runner, self.state, self.run, self.root)
        self.assertTrue(accepted, pending.get("revalidations"))
        self.assertEqual(json.loads(report), json.loads(Path(seen[0]["output"]).read_text()))
        self.assertTrue(self.state["stages"][-1]["report_revalidated"])
        self.assertIsNone(runner.rework_policy.verify_existing(self.state["stages"][-1]))

    def test_revalidation_runs_the_real_schema_loader_and_rejects_failed_application(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        with patch.object(runner, "apply_result", side_effect=ValueError("application gate refused")) as apply:
            self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
        apply.assert_called_once()
        self.assertEqual("application gate refused", pending["revalidations"][-1]["reason"])
        self.assertTrue(self.state["stages"][-1]["rejected"])
        self.assertNotIn("report_repair_history", self.state)

    def test_revalidation_never_commits_if_evidence_changes_during_application(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        events = Path(pending["original"]["events"])
        expected_hash = pending["pins"][str(events)]

        def apply(state, stage, value, record, workspace, run):
            state["stages"].append(record)
            state["history"].append(record)
            state["next_stage"] = "tester"
            events.write_text(events.read_text() + "\n")

        with patch.object(runner, "apply_result", side_effect=apply), self.assertRaises(support.Paused) as stopped:
            runner.report_revalidation.revalidate(runner, self.state, self.run, self.root)
        self.assertEqual("PAUSED_STALE_VALIDATION", stopped.exception.status)
        self.assertIn("pending_report_repair", self.state)
        self.assertEqual(expected_hash, pending["pins"][str(events)])
        self.assertTrue(self.state["stages"][-1]["rejected"])

    def test_revalidation_skips_the_runtime_that_already_rejected_the_report(self):
        self.queue(report='{"summary":"saved"}')
        with patch.object(runner, "load_stage_report") as load:
            self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
        load.assert_not_called()

    def test_revalidation_does_not_misclassify_a_commit_failure_as_a_bad_report(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"

        def apply(state, stage, value, record, workspace, run):
            state["stages"].append(record)
            state["history"].append(record)

        with (
            patch.object(runner, "apply_result", side_effect=apply),
            patch.object(runner, "commit_boundary_candidate", side_effect=ValueError("commit refused")),
            self.assertRaisesRegex(ValueError, "commit refused"),
        ):
            runner.report_revalidation.revalidate(runner, self.state, self.run, self.root)
        self.assertEqual("earlier runtime", pending["validation_runtime"])
        self.assertNotIn("revalidations", pending)
        self.assertTrue(self.state["stages"][-1]["rejected"])

    def test_revalidation_requires_the_original_handoff_and_does_not_invent_legacy_bindings(self):
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        initial = copy.deepcopy(self.state)
        for field, replacement in (
            ("task", "A different request"),
            ("answers", {"Q1": {"answer": "changed"}}),
            ("settings", {"limits": {"max_seconds": 99}}),
            ("requirements_handoff", {"report": {"summary": "new"}}),
        ):
            with self.subTest(changed=field):
                changed = copy.deepcopy(initial)
                changed[field] = replacement
                with patch.object(runner, "load_stage_report") as load:
                    self.assertFalse(runner.report_revalidation.revalidate(runner, changed, self.run, self.root))
                load.assert_not_called()
        legacy = copy.deepcopy(initial)
        legacy["pending_report_repair"].pop("revalidation_context")
        with patch.object(runner, "load_stage_report") as load:
            self.assertFalse(runner.report_revalidation.revalidate(runner, legacy, self.run, self.root))
        load.assert_not_called()

    def test_later_repair_rejection_cannot_rebind_the_original_handoff(self):
        pending = self.queue(report='{"summary":"original"}')
        original_context = pending["revalidation_context"]
        self.state["task"] = "A different user request"
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(5, ValueError("still invalid"), report='{"summary":"repaired"}')
        self.assertEqual(original_context, pending["revalidation_context"])
        pending["validation_runtime"] = "earlier runtime"
        with patch.object(runner, "load_stage_report") as load:
            self.assertFalse(runner.report_revalidation.revalidate(runner, self.state, self.run, self.root))
        load.assert_not_called()

    def test_later_repair_cannot_fabricate_a_legacy_handoff_binding(self):
        pending = self.queue(report='{"summary":"original"}')
        pending.pop("revalidation_context")
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(5, ValueError("still invalid"), report='{"summary":"repaired"}')
        self.assertNotIn("revalidation_context", pending)

    def test_revalidation_recovers_an_unlaunched_resolver_handoff_without_a_model_call(self):
        self.state["version"] = 3
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        self.assertTrue(resolve_repair_job.queue_from_pending(self.state, self.run, force=True))
        self.state["settings"].setdefault("transport_identities", {})["role:repair_resolver"] = {
            "provider": "kilo",
            "identity": {
                "engine": "kilo",
                "identity_version": 2,
                "executable": "/usr/local/bin/kilo",
                "launch_policy_sha256": "a" * 64,
            },
        }
        support.atomic_json(self.run / "state.json", self.state)

        def apply(state, stage, value, record, workspace, run):
            saved = support.read(self.run / "state.json")
            self.assertIn("resolve_repair_request", saved, "the real owner stays durable until acceptance commits")
            self.assertNotIn("pending_report_repair", saved)
            state["stages"].append(record)
            state["history"].append(record)
            state["next_stage"] = "tester"

        @contextlib.contextmanager
        def checkpoint(owner, run_dir, stage, summary, persist, **kwargs):
            persist(run_dir / "state.json", owner)  # A supervised validation command publishes its real owner.
            yield

        with (
            patch.object(runner, "load_stage_report", return_value={"summary": "saved"}),
            patch.object(runner, "apply_result", side_effect=apply),
            patch.object(runner, "run_role") as launch,
            patch.object(runner.result_application.runner_check, "track", side_effect=checkpoint),
        ):
            self.assertTrue(runner.report_revalidation.revalidate_resolver(runner, self.state, self.run, self.root))
        launch.assert_not_called()
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotIn("resolve_repair_request", self.state)
        self.assertNotIn("pending_report_repair", self.state)
        self.assertNotIn("repair_resolver", self.state["settings"]["roles"])
        self.assertNotIn("role:repair_resolver", self.state["settings"].get("transport_identities", {}))
        self.assertEqual("revalidated", self.state["report_repair_history"][-1]["result"])
        self.assertEqual("report_revalidated_before_dispatch", self.state["resolve_repair_history"][-1]["kind"])

    def test_resolver_handoff_stays_owned_when_revalidation_still_fails(self):
        self.state["version"] = 3
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        self.assertTrue(resolve_repair_job.queue_from_pending(self.state, self.run, force=True))
        request = self.state["resolve_repair_request"]
        with patch.object(runner, "load_stage_report", side_effect=ValueError("still invalid")) as load:
            self.assertFalse(runner.report_revalidation.revalidate_resolver(runner, self.state, self.run, self.root))
            self.assertFalse(runner.report_revalidation.revalidate_resolver(runner, self.state, self.run, self.root))
        load.assert_called_once()
        self.assertEqual("resolve_repair", self.state["next_stage"])
        self.assertIs(request, self.state["resolve_repair_request"])
        self.assertNotIn("pending_report_repair", self.state)
        self.assertEqual("still invalid", request["pending_report_repair"]["revalidations"][-1]["reason"])
        saved = support.read(self.run / "state.json")
        self.assertEqual(request, saved["resolve_repair_request"])

    def test_revalidation_does_not_replace_a_started_resolver_attempt(self):
        self.state["version"] = 3
        pending = self.queue(report='{"summary":"saved"}')
        pending["validation_runtime"] = "earlier runtime"
        self.assertTrue(resolve_repair_job.queue_from_pending(self.state, self.run, force=True))
        self.state["active_stage"] = {"stage": "resolve_repair"}
        with patch.object(runner, "load_stage_report") as load:
            self.assertFalse(runner.report_revalidation.revalidate_resolver(runner, self.state, self.run, self.root))
        load.assert_not_called()

    def test_ac13_guidance_distinguishes_receipts_event_ids_placeholders(self):
        from providers import opencode
        from providers.command import CommandProvider
        from providers.kilocode import KiloProvider
        from units import common

        self.state["next_stage"] = "tester"
        self.queue(
            stage="tester",
            role="tester",
            engine="opencode",
            schema=str(runner.SCHEMA_DIR / "v2/sol-report.schema.json"),
            error=ValueError("Check is not supported by an exact executed Validator event"),
            event_rows=[
                event(
                    "tool_use",
                    tool="bash",
                    state={
                        "status": "completed",
                        "input": {"command": "python3 -m unittest -q"},
                        "metadata": {"exit": 0},
                        "output": "synthetic observation",
                    },
                ),
                terminal(),
            ],
        )
        repair = self.repair_request()["prompt"]
        handoff = json.loads(repair.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(
            [{"command": "python3 -m unittest -q", "exit_code": 0, "evidence_ref": "event:prt_tool_use"}],
            handoff["original_executed_checks"],
        )
        with patch.object(common.goals, "execution_guard"):
            request = common.execution_request(self.state, "tester", self.run / "state.json", runner.SCHEMA_DIR)
        config = {"name": "synthetic", "command": ["fixture"], "roles": {}, "output": "opencode_events"}
        facades = [
            opencode,
            CommandProvider(config, self.root / "provider.toml"),
            KiloProvider(config, self.root / "kilo.toml"),
        ]
        for purpose, raw in (("tester", request.prompt), ("full_repair", repair)):
            for facade in facades:
                with self.subTest(purpose=purpose, facade=type(facade).__name__):
                    prompt = facade.prompt_for_schema(raw, request.schema, self.run / "events.jsonl")
                    self.assertEqual(opencode.prompt_for_schema(raw, request.schema, self.run / "events.jsonl"), prompt)
                    text = prompt.split("CURRENT HANDOFF DATA\n", 1)[0].lower()
                    if purpose == "full_repair":
                        text += "\n" + handoff["finding_identity_policy"].lower()
                    self.assertRegex(text, r"(?s)prefer.{0,160}(?:capture|receipt)")
                    self.assertIn("event:", text)
                    self.assertRegex(text, r"(?s)(?:concrete|exact|nonempty|non-empty).{0,180}(?:event|reference|id)")
                    self.assertRegex(text, r"(?s)(?:null.{0,180}(?:bare|placeholder)|(?:bare|placeholder).{0,180}null)")
                    self.assertRegex(
                        text, r"(?s)(?:never|do not|must not).{0,180}(?:invent|private|read.{0,30}(?:log|id))"
                    )
                    if purpose == "full_repair":
                        self.assertRegex(
                            text,
                            r"(?s)(?:original_executed_checks.{0,400}(?:null|omit)|"
                            r"(?:null|omit).{0,400}original_executed_checks)",
                        )

    def test_repair_launch_keeps_the_original_pre_upgrade_schema_bytes(self):
        self.state["next_stage"] = "review_completion"
        schema = self.run / "legacy-review.schema.json"
        schema.write_text(json.dumps(support.read(runner.SCHEMA_DIR / "v2/astra-decision.schema.json")))
        original = schema.read_bytes()
        _, record = runner.run_role(
            role="task_planner",
            prompt="Repair the saved report",
            sandbox="read-only",
            workspace=self.root,
            run_dir=self.run,
            state=self.state,
            schema=schema,
            model="model-astra",
            allow_write=False,
            dry_run=True,
            report_only=True,
        )
        self.assertEqual(original, Path(record["schema"]).read_bytes())
        self.assertEqual(support.file_hash(schema), support.file_hash(record["schema"]))

    def timed_out_repair(self):
        pending = self.queue()
        pending["attempts"] = 1
        self.state["next_stage"] = "builder"
        original = pending["original"]
        path = self.run / "iterations/005/terra_report_repair-01"
        record = {key: original[key] for key in ("role", "iteration", "schema")}
        record.update(
            stage="builder_report_repair",
            original_stage="builder",
            report_only=True,
            timed_out=True,
            exit_code=-15,
            finished_at=runner.now(),
            processes=[{"pid": 99999999, "birth_time": 1}],
            duration_seconds=1,
        )
        for key, suffix, value in [
            ("events", ".jsonl", "{}"),
            ("output", ".json", "{}"),
            ("before_ref", ".before.json", json.dumps(support.snapshot(self.root))),
        ]:
            target = Path(str(path) + suffix)
            target.write_text(value)
            record[key] = str(target)
        self.state["active_stage"] = record
        return pending, record

    def test_timeout_recovery_retains_pending_original_and_bindings(self):
        pending, record = self.timed_out_repair()
        expected = copy.deepcopy(pending)
        sessions = copy.deepcopy(self.state["sessions"])
        with patch.object(runner.processes, "live_processes", return_value=[]):
            runner.reconcile_active(self.state, self.run, self.root)
        self.assertEqual(expected, self.state["pending_report_repair"])
        self.assertEqual(sessions, self.state["sessions"])
        self.assertEqual("builder", self.state["next_stage"])
        self.assertNotIn("active_stage", self.state)
        self.assertEqual("retry", self.state["stages"][-1]["decision"]["action"])
        self.assertEqual(1, self.state["stages"][-1]["receipt"]["evidence"]["repair_attempts_used"])

    def test_retry_after_timeout_recovery_repairs_the_original_report(self):
        # Issue #377: the archived timeout produced no report, so it must not be
        # paired with the original validation error as "the latest rejected report".
        pending, _ = self.timed_out_repair()
        error, original = pending["error"], copy.deepcopy(pending["original"])
        with patch.object(runner.processes, "live_processes", return_value=[]):
            runner.reconcile_active(self.state, self.run, self.root)
        self.state = support.read(self.run / "state.json")
        events = Path(next(row for row in self.state["stages"] if row.get("timed_out"))["events"])
        logged = events.read_text()
        for case in ("foreign error", "terminal timeout"):  # the pairing guard still holds
            with self.subTest(case=case):
                try:
                    if case == "foreign error":
                        self.state["pending_report_repair"]["error"] = "Not the original rejection"
                    else:
                        events.write_text(json.dumps({"type": "turn.completed"}))
                    self.assert_repair_blocked("PAUSED_STALE_VALIDATION")
                finally:
                    self.state["pending_report_repair"]["error"] = error
                    events.write_text(logged)
        data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(error, data["error"])
        self.assertEqual(runner.repair_report_source(original), data["rejected_report"])
        self.assertIsNone(data["original_report"])
        saved = support.read(self.run / "state.json")["pending_report_repair"]
        self.assertNotIn("latest_rejected", saved)
        self.assertEqual(2, saved["attempts"])

    def test_timeout_recovery_fails_closed_without_changing_pending(self):
        pending, record = self.timed_out_repair()
        initial = copy.deepcopy(self.state)
        for case in ("live", "unknown", "terminal", "source", "pins", "exhausted", "route", "pause", "intervention"):
            self.state = copy.deepcopy(initial)
            record = self.state["active_stage"]
            with self.subTest(case=case):
                if case == "unknown":
                    record.pop("processes")
                if case == "terminal":
                    Path(record["events"]).write_text(json.dumps({"type": "turn.completed"}))
                if case == "source":
                    (self.root / "changed.txt").write_text("changed")
                if case == "pins":
                    self.state["pending_report_repair"]["pins"] = {}
                if case == "exhausted":
                    self.state["pending_report_repair"]["attempts"] = 2
                if case == "route":
                    self.state["next_stage"] = "tester"
                if case == "pause":
                    (self.run / "pause-requested").touch()
                expected = copy.deepcopy(self.state["pending_report_repair"])
                with (
                    patch.object(runner.processes, "live_processes", return_value=[record] if case == "live" else []),
                    patch.object(runner.interventions, "pending", return_value=[{}] if case == "intervention" else []),
                    self.assertRaises(support.Paused),
                ):
                    runner.reconcile_active(self.state, self.run, self.root)
                self.assertEqual(expected, self.state["pending_report_repair"])
                self.assertIn("active_stage", self.state)
                Path(record["events"]).write_text("{}")
                (self.root / "changed.txt").unlink(missing_ok=True)
                (self.run / "pause-requested").unlink(missing_ok=True)

    def test_plan_review_missing_blocking_is_preserved_as_blocking(self):
        schema = self.run / "plan-review.schema.json"
        schema.write_text(json.dumps(runner.planning.SCHEMAS["review_plan"]))
        concern = {
            "id": "C-1",
            "concern": "The build gate is premature",
            "evidence_refs": ["goal_contract.body"],
            "requested_change": "Move the gate",
            "acceptance_test": "Review happens after build",
        }
        raw = {"summary": "Rework is needed", "concerns": [concern, {**concern, "id": "C-2", "blocking": False}]}
        for stage in ("review_plan", "review_plan_report_repair"):
            with self.subTest(stage=stage):
                output = self.run / f"{stage}.json"
                record = {
                    "stage": stage,
                    "engine": "opencode",
                    "events": str(self.run / f"{stage}.jsonl"),
                    "output": str(output),
                    "schema": str(schema),
                }
                with patch.object(runner.opencode, "final_report", return_value=raw):
                    result = runner.load_stage_report(record)
                self.assertEqual([True, False], [row["blocking"] for row in result["concerns"]])
                self.assertEqual(raw, json.loads(output.with_suffix(".reported.json").read_text()))
                self.assertEqual(result, json.loads(output.read_text()))
                self.assertEqual(str(output.with_suffix(".reported.json")), record["reported_output"])

    def test_plan_review_normalization_does_not_hide_other_schema_errors(self):
        schema = self.run / "plan-review.schema.json"
        schema.write_text(json.dumps(runner.planning.SCHEMAS["review_plan"]))
        record = {
            "stage": "review_plan",
            "engine": "opencode",
            "events": str(self.run / "plan-review.jsonl"),
            "output": str(self.run / "plan-review.json"),
            "schema": str(schema),
        }
        raw = {
            "summary": "Rework is needed",
            "concerns": [
                {
                    "id": "C-1",
                    "concern": "Missing requested change",
                    "evidence_refs": ["goal_contract.body"],
                    "acceptance_test": "Gate passes",
                }
            ],
        }
        with patch.object(runner.opencode, "final_report", return_value=raw):
            with self.assertRaises(ValueError):
                runner.load_stage_report(record)
        self.assertEqual(raw, support.read(Path(record["output"])))

    def test_builder_repair_preserves_failed_results_commands_and_user_decisions(self):
        report = self.run / "original-builder.json"
        original = {"stage": "builder", "output": str(report), "events": str(self.run / "events.jsonl")}
        value = {
            "commands_run": ["failed-test"],
            "results": ["exit=1"],
            "changed_files": ["x.py"],
            "remaining_risks": ["not verified"],
            "user_request": {"kind": "permission", "decision_needed": "Allow?"},
        }
        report.write_text(json.dumps(value))
        runner.assert_repair_preserves_builder_history(
            original, {**value, "summary": "Added missing summary", "evidence_refs": ["event:check"]}
        )
        for field, replacement in [
            ("commands_run", ["invented-test"]),
            ("results", ["PASS"]),
            ("remaining_risks", []),
            ("changed_files", []),
            ("user_request", {"kind": "none"}),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                runner.assert_repair_preserves_builder_history(original, {**value, field: replacement})

    def test_builder_repair_history_is_restored_not_rejected(self):
        # 2026-10-05 live cases: a repair fixed the one bad evidence ref and also rewrote
        # history, so the correct fix was thrown away and the run stopped. History is now
        # restored from the original rather than trusted to the repair.
        report = self.run / "original-builder.json"
        original = {"stage": "builder", "output": str(report), "events": str(self.run / "events.jsonl")}
        value = {
            "commands_run": ["failed-test"],
            "results": ["exit=1"],
            "changed_files": ["x.py"],
            "remaining_risks": ["not verified"],
            "untested_behavior": [],
            "addressed_requirements": ["R1"],
            "deferred_backlog": [],
            "user_request": {"kind": "permission", "decision_needed": "Allow?"},
        }
        report.write_text(json.dumps(value))
        repaired = {
            **value,
            "results": ["PASS"],
            "remaining_risks": ["new worry"],
            "user_request": {"kind": "none"},
            "summary": "Added missing summary",
            "evidence_refs": ["event:check"],
        }
        self.assertTrue(runner.restore_builder_history(original, repaired))
        for field in (
            "commands_run",
            "results",
            "changed_files",
            "remaining_risks",
            "untested_behavior",
            "addressed_requirements",
            "deferred_backlog",
            "user_request",
        ):
            with self.subTest(field=field):
                self.assertEqual(value[field], repaired[field])
        self.assertEqual("Added missing summary", repaired["summary"])
        self.assertEqual(["event:check"], repaired["evidence_refs"])
        runner.assert_repair_preserves_builder_history(original, repaired)

    def test_missing_or_ill_typed_history_stays_repairable(self):
        report = self.run / "original-builder.json"
        original = {"stage": "builder", "output": str(report), "events": str(self.run / "events.jsonl")}
        report.write_text(json.dumps({"results": "not a list", "commands_run": ["ok", 3]}))
        repaired = {"results": ["exit=1"], "commands_run": ["real-test"], "remaining_risks": []}
        self.assertFalse(runner.restore_builder_history(original, repaired))
        self.assertEqual(["exit=1"], repaired["results"])
        self.assertEqual(["real-test"], repaired["commands_run"])

    def test_builder_repair_missing_commands_must_use_original_events(self):
        report = self.run / "original-builder.json"
        report.write_text("{")
        events = self.run / "original-events.jsonl"
        events.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "command_execution", "command": "real-test", "exit_code": 1},
                }
            )
        )
        original = {"stage": "builder", "output": str(report), "events": str(events)}
        runner.assert_repair_preserves_builder_history(original, {"commands_run": ["real-test"]})
        with self.assertRaisesRegex(ValueError, "invented a command"):
            runner.assert_repair_preserves_builder_history(original, {"commands_run": ["fake-test"]})

    def stage_record(self, *, report="{}", event_rows=None, stage="builder", iteration=5, **overrides):
        path = self.run / "iterations" / f"{iteration:03d}" / f"{stage}-01"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "role": "builder",
            "stage": stage,
            "iteration": iteration,
            "exit_code": 0,
            "duration_seconds": 1,
            "source_revision": support.snapshot(self.root)["revision"],
        }
        if event_rows is None:
            event_rows = [{"type": "thread.started", "thread_id": "t-session"}, {"type": "turn.completed"}]
        for key, suffix, value in [
            ("output", ".json", report),
            ("events", ".jsonl", "\n".join(json.dumps(row) for row in event_rows)),
            ("before_ref", ".before.json", "{}"),
            ("after_ref", ".after.json", "{}"),
            ("schema", ".schema.json", "{}"),
        ]:
            p = Path(str(path) + suffix)
            if value is not None:
                p.write_text(value)
            record[key] = str(p)
        record.update(overrides)
        return record

    def queue(self, error=None, **overrides):
        self.state["settings"]["report_repair"] = {"max_attempts": 2}
        # ResolverRuntimeTests borrows this helper without inheriting RepairTests.
        record = RepairTests.stage_record(self, **overrides)
        with self.assertRaises(runner.ReportRepairQueued):
            runner.reject_completed_stage(self.state, self.run, record, error or ValueError("Missing summary"))
        return self.state["pending_report_repair"]

    def reject_repair(self, iteration, error, *, report=None):
        original = self.state["pending_report_repair"]["original"]
        path = self.run / "iterations" / f"{iteration:03d}" / "terra_report_repair-01"
        path.parent.mkdir(parents=True, exist_ok=True)
        role = original["role"]
        record = {
            "role": role,
            "stage": f"{role}_report_repair",
            "original_stage": original["stage"],
            "report_only": True,
            "iteration": iteration,
            "exit_code": 0,
            "duration_seconds": 1,
            "source_revision": original["source_revision"],
            "schema": original["schema"],
        }
        for field, suffix in (
            ("output", ".json"),
            ("events", ".jsonl"),
            ("before_ref", ".before.json"),
            ("after_ref", ".after.json"),
        ):
            destination = Path(str(path) + suffix)
            shutil.copy2(original[field], destination)
            record[field] = str(destination)
        if report is not None:
            Path(record["output"]).write_text(report)
        return runner.reject_completed_stage(self.state, self.run, record, error)

    def repair_request(self):
        with patch.object(runner, "run_role", side_effect=RuntimeError("fixture stop")) as launch:
            with self.assertRaisesRegex(RuntimeError, "fixture stop"):
                runner.execute_report_repair(self.state, self.run, self.root)
        launch.assert_called_once()
        return launch.call_args.kwargs

    FORMAT_ERROR = RuntimeError("OpenCode final message is not a JSON report; inspect the saved raw events")

    def test_format_error_resumes_the_session_with_a_tiny_correction_first(self):
        self.state["next_stage"] = "builder"
        self.queue(error=self.FORMAT_ERROR, engine="opencode")
        with (
            patch.object(runner, "account_stage") as accounted,
            patch.object(runner, "accept_repaired_report") as accepted,
            patch.object(runner, "run_role", return_value=({}, {"stage": "builder_report_repair"})) as launch,
        ):
            runner.execute_report_repair(self.state, self.run, self.root)
        kwargs = launch.call_args.kwargs
        self.assertEqual("t-session", kwargs["resume_session"])
        self.assertTrue(kwargs["report_only"])
        self.assertLess(len(kwargs["prompt"]), 800)
        self.assertIn("could not be parsed as the report", kwargs["prompt"])
        self.assertNotIn("CURRENT HANDOFF DATA", kwargs["prompt"])
        accounted.assert_called_once()
        accepted.assert_called_once()
        # The correction borrows no repair budget: the full repair remains available.
        self.assertEqual(0, self.state["pending_report_repair"]["attempts"])

    def test_format_correction_skips_a_session_that_reached_the_rotation_threshold(self):
        """#4094: the tiny reminder resumes the same thread, so it reads the same reported-input bound."""
        import autocode_format_correction as fc

        self.state["next_stage"] = "builder"
        self.state["settings"]["rotation_after_input_tokens"] = 4000
        pending = self.queue(error=self.FORMAT_ERROR, engine="opencode")
        # The original attempt's own receipt: its session already carries more than the threshold.
        self.state["stages"][-1]["metrics"] = {
            "provider_tokens": {"input_tokens": 5000},
            "provider_sessions": ["t-session"],
        }
        self.assertEqual((None, "session_rotation_threshold"), fc.repair_session(self.state, pending, "builder"))
        with (
            patch.object(runner, "account_stage"),
            patch.object(runner, "accept_repaired_report"),
            patch.object(runner, "run_role", return_value=({}, {"stage": "builder_report_repair"})) as launch,
        ):
            runner.execute_report_repair(self.state, self.run, self.root)
        kwargs = launch.call_args.kwargs
        # No same-session reminder: the full bounded repair starts fresh, and spends no correction.
        self.assertIsNone(kwargs["resume_session"])
        self.assertIn("CURRENT HANDOFF DATA", kwargs["prompt"])
        self.assertEqual(1, pending["attempts"])
        self.assertNotIn("correction_attempted", pending)

    def test_fresh_kilo_repair_receives_report_and_schema_on_its_first_call(self):
        # The actual restricted Kilo launch discards resume_session. A reminder
        # alone therefore has neither the previous answer nor its schema.
        self.state["next_stage"] = "builder"
        rejected = "Completed implementation, but this final report is not JSON."
        pending = self.queue(
            error=self.FORMAT_ERROR,
            engine="opencode",
            provider="kilocode",
            supports_sessions=True,
            report=rejected,
        )
        calls = []

        def fresh_provider(**kwargs):
            calls.append(kwargs)
            self.assertIsNone(kwargs.get("resume_session"))
            self.assertIn("CURRENT HANDOFF DATA\n", kwargs["prompt"])
            handoff = json.loads(kwargs["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
            self.assertEqual(rejected, handoff["rejected_report"]["content"])
            self.assertEqual(Path(pending["original"]["schema"]), kwargs["schema"])
            self.assertEqual(str(kwargs["schema"]), handoff["original"]["schema"])
            self.assertFalse(kwargs["allow_write"])
            self.assertTrue(kwargs["report_only"])
            return {"summary": "Re-serialized saved report"}, {"stage": "builder_report_repair"}

        with (
            patch.object(runner, "run_role", side_effect=fresh_provider),
            patch.object(runner, "account_stage"),
            patch.object(runner, "accept_repaired_report") as accepted,
        ):
            runner.execute_report_repair(self.state, self.run, self.root)
        self.assertEqual(1, len(calls))
        accepted.assert_called_once()
        self.assertEqual(1, pending["attempts"])
        self.assertNotIn("correction_attempted", pending)

    def test_failed_correction_falls_back_to_the_unchanged_full_repair(self):
        self.state["next_stage"] = "builder"
        self.queue(error=self.FORMAT_ERROR, engine="opencode")
        with patch.object(runner, "run_role", side_effect=RuntimeError("correction also malformed")):
            with self.assertRaisesRegex(RuntimeError, "correction also malformed"):
                runner.execute_report_repair(self.state, self.run, self.root)
        self.assertEqual(0, self.state["pending_report_repair"]["attempts"])
        self.assertTrue(self.state["pending_report_repair"].get("correction_failed"))
        kwargs = self.repair_request()
        self.assertIsNone(kwargs.get("resume_session"))
        self.assertIn("CURRENT HANDOFF DATA", kwargs["prompt"])
        self.assertEqual(1, self.state["pending_report_repair"]["attempts"])

    def test_without_a_session_thread_the_full_repair_runs_directly(self):
        self.state["next_stage"] = "builder"
        self.queue(error=self.FORMAT_ERROR, engine="opencode", event_rows=[{"type": "turn.completed"}])
        self.assertIn("CURRENT HANDOFF DATA", self.repair_request()["prompt"])

    def test_non_format_errors_skip_correction_and_resume_full_repair_session(self):
        self.state["next_stage"] = "builder"
        pending = self.queue(error=ValueError("$.requirements[48]: unexpected fields"), engine="opencode")
        kwargs = self.repair_request()
        self.assertNotIn("correction_attempted", pending)
        self.assertEqual("t-session", kwargs.get("resume_session"))
        self.assertIn("CURRENT HANDOFF DATA", kwargs["prompt"])

    def test_repair_session_selection_and_fallback_reasons(self):
        import types

        import autocode_format_correction as fc

        self.state["next_stage"] = "builder"
        self.state["settings"]["roles"]["builder"]["engine"] = "codex"
        pending = self.queue(error=ValueError("Missing summary"), engine="codex")
        pending["original"]["launch_route"] = dict(self.state["settings"]["roles"]["builder"])
        self.assertEqual(("t-session", None), fc.repair_session(self.state, pending, "builder"))

        # Fresh fallbacks with exact recorded reasons:
        self.assertEqual(
            (None, "native_role_isolation"), fc.repair_session(self.state, pending, "builder", native=object())
        )

        changed_route = copy.deepcopy(self.state)
        changed_route["settings"]["roles"]["builder"]["model"] = "different/model"
        self.assertEqual((None, "route_changed"), fc.repair_session(changed_route, pending, "builder"))

        truncated = copy.deepcopy(pending)
        truncated["original"]["truncated_output"] = True
        self.assertEqual((None, "truncated_attempt"), fc.repair_session(self.state, truncated, "builder"))

        budget = copy.deepcopy(pending)
        budget["first_reply_budget"] = True
        self.assertEqual((None, "budget_stopped_attempt"), fc.repair_session(self.state, budget, "builder"))

        incomplete = copy.deepcopy(pending)
        incomplete_events = self.run / "incomplete-events.jsonl"
        incomplete_events.write_text(json.dumps({"type": "thread.started", "thread_id": "t-session"}) + "\n")
        incomplete["original"]["events"] = str(incomplete_events)
        self.assertEqual((None, "incomplete_attempt"), fc.repair_session(self.state, incomplete, "builder"))

        corr_failed = copy.deepcopy(pending)
        corr_failed["correction_failed"] = True
        self.assertEqual((None, "correction_failed"), fc.repair_session(self.state, corr_failed, "builder"))

        timed_out_state = copy.deepcopy(self.state)
        timed_out_state["stages"].append(
            {
                "stage": "builder_report_repair",
                "original_stage": "builder",
                "report_only": True,
                "iteration": pending["original"]["iteration"],
                "timed_out": True,
            }
        )
        self.assertEqual((None, "timed_out_prior_repair"), fc.repair_session(timed_out_state, pending, "builder"))

        kilo_pending = copy.deepcopy(pending)
        kilo_pending["original"].update(engine="opencode", provider="kilocode")
        self.assertEqual((None, "kilo_restricted_stage"), fc.repair_session(self.state, kilo_pending, "builder"))

        sessionless = copy.deepcopy(pending)
        sessionless["original"]["supports_sessions"] = False
        self.assertEqual((None, "sessionless_route"), fc.repair_session(self.state, sessionless, "builder"))

        no_thread = copy.deepcopy(pending)
        no_thread_events = self.run / "no-thread-events.jsonl"
        no_thread_events.write_text(json.dumps({"type": "turn.completed"}) + "\n")
        no_thread["original"]["events"] = str(no_thread_events)
        self.assertEqual((None, "missing_session_thread"), fc.repair_session(self.state, no_thread, "builder"))

        custom_pending = copy.deepcopy(pending)
        custom_pending["original"].update(engine="opencode", provider="custom")
        with patch.object(
            fc.providers,
            "resolve",
            return_value=types.SimpleNamespace(SUPPORTS_SESSIONS=True, SUPPORTS_REPORT_RECOVERY=False),
        ):
            self.assertEqual(
                (None, "provider_without_report_recovery"), fc.repair_session(self.state, custom_pending, "builder")
            )

        uncached = types.SimpleNamespace(
            SUPPORTS_SESSIONS=True, SUPPORTS_REPORT_RECOVERY=True, RESUME_REPORT_REPAIR=False
        )
        claude_pending = copy.deepcopy(pending)
        claude_pending["original"].update(engine="opencode", provider="claude")
        with patch.object(fc.providers, "resolve", return_value=uncached):
            self.assertEqual((None, "uncached_repair_resume"), fc.repair_session(self.state, claude_pending, "builder"))
            recorded_resume = copy.deepcopy(self.state)
            recorded_resume["settings"]["replay_recording"] = {"path": "t.json"}
            resume_tape = types.SimpleNamespace(document={"dispatches": [{"session": {"kind": "resume"}}]})
            with patch("autocode_replay_transport.selected", return_value=resume_tape):
                # A saved run's replay keeps the resume it recorded.
                self.assertEqual(("t-session", None), fc.repair_session(recorded_resume, claude_pending, "builder"))

        replay_state = copy.deepcopy(self.state)
        replay_state["settings"]["replay_recording"] = {
            "path": "t.json",
            "sha256": "a" * 64,
            "checks": "recorded",
            "dispatch_ids": [],
        }
        fake_tape = types.SimpleNamespace(document={"dispatches": [{"session": {"kind": "fresh"}}]})
        with patch("autocode_replay_transport.selected", return_value=fake_tape):
            self.assertEqual((None, "replay_fresh_dispatch"), fc.repair_session(replay_state, pending, "builder"))

        resumed_record = {"expected_session": "t-session"}
        fc.record_repair_session(resumed_record, "t-session", None)
        self.assertEqual("resumed", resumed_record["repair_session_mode"])
        self.assertNotIn("repair_fresh_reason", resumed_record)

        fresh_record = {"expected_session": None}
        fc.record_repair_session(fresh_record, None, "route_changed")
        self.assertEqual("fresh", fresh_record["repair_session_mode"])
        self.assertEqual("route_changed", fresh_record["repair_fresh_reason"])

    def test_rejected_report_repairs_in_same_codex_session_with_tools_disabled(self):
        import os

        schema_path = self.run / "builder-repair.schema.json"
        schema_path.write_text(
            json.dumps(
                {
                    "type": "object",
                    "properties": {"summary": {"type": "string"}},
                    "required": ["summary"],
                    "additionalProperties": False,
                }
            )
        )
        self.state["next_stage"] = "builder"
        self.state["settings"]["roles"]["builder"]["engine"] = "codex"
        pending = self.queue(
            stage="builder",
            role="builder",
            engine="codex",
            schema=str(schema_path),
            report=json.dumps({"summary": "Repaired report without replaying implementation"}),
            error=ValueError("Missing summary"),
        )
        pending["original"]["launch_route"] = dict(self.state["settings"]["roles"]["builder"])
        bin_dir = self.run / "fake-bin"
        bin_dir.mkdir(exist_ok=True)
        fake_codex = bin_dir / "codex"
        fake_codex.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            "out = None\n"
            "args = sys.argv[1:]\n"
            "for idx, arg in enumerate(args):\n"
            "    if arg in ('-o', '--output-last-message') and idx + 1 < len(args):\n"
            "        out = Path(args[idx + 1])\n"
            "if out is not None:\n"
            "    out.write_text(json.dumps({'summary': 'Repaired report without replaying implementation'}))\n"
            "print(json.dumps({'type': 'thread.started', 'thread_id': 't-session'}))\n"
            "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}}))\n"
        )
        fake_codex.chmod(0o755)
        with (
            patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}),
            patch.object(runner, "accept_repaired_report") as accepted,
        ):
            runner.execute_report_repair(self.state, self.run, self.root)
        accepted.assert_called_once()
        repair_record = accepted.call_args.args[4]
        import autocode_format_correction as fc

        self.assertTrue(repair_record["report_only"])
        self.assertEqual("t-session", repair_record["expected_session"])
        self.assertEqual("t-session", fc.event_thread_id(Path(repair_record["events"])))
        self.assertEqual("resumed", repair_record["repair_session_mode"])
        self.assertNotIn("repair_fresh_reason", repair_record)
        cmd = repair_record["command"]
        self.assertEqual("shell_tool", cmd[cmd.index("--disable") + 1])
        self.assertEqual("t-session", cmd[cmd.index("resume") + 1])

    # A resumed request carries the whole conversation, so its reported input grows with every repair
    # that resumes one thread (#4094). The stock fakes report constant usage; this one keeps per-thread
    # state and reports the accumulated input a real provider reports on resume, and answers with an
    # empty report so the real acceptance path rejects it and queues the next round.
    GROWING_SESSION_PROVIDER = """\
#!{python}
import json, os, sys, uuid
from pathlib import Path
args = sys.argv[1:]
prompt = sys.stdin.read()
out = Path(args[args.index('-o') + 1])
session = args[args.index('resume') + 1] if 'resume' in args else str(uuid.uuid4())
home = Path(os.environ['AUTOCODE_FIXTURE_SESSION_HOME'])
home.mkdir(parents=True, exist_ok=True)
path = home / (session + '.json')
saved = json.loads(path.read_text()) if path.is_file() else {{"calls": 0, "input": 0}}
saved["input"] += len(prompt) // 4 + 200
saved["calls"] += 1
path.write_text(json.dumps(saved))
print(json.dumps({{"type": "thread.started", "thread_id": session}}))
out.write_text(json.dumps({{}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": saved["input"], "output_tokens": 50}}}}))
"""

    def test_repeated_repairs_start_fresh_once_the_resumed_session_reaches_the_rotation_threshold(self):
        """#4094: the bounded repair prompt must not hide an unbounded resumed conversation."""
        import os

        threshold = 4000
        self.state["next_stage"] = "builder"
        self.state["settings"]["roles"]["builder"]["engine"] = "codex"
        self.state["settings"]["rotation_after_input_tokens"] = threshold
        pending = self.queue(
            error=ValueError("Missing summary"),
            engine="codex",
            report=json.dumps({"summary": "the original report"}),
        )
        pending["original"]["launch_route"] = dict(self.state["settings"]["roles"]["builder"])
        bin_dir = self.run / "fake-bin"
        bin_dir.mkdir(exist_ok=True)
        provider = bin_dir / "codex"
        provider.write_text(self.GROWING_SESSION_PROVIDER.format(python=sys.executable))
        provider.chmod(0o755)
        sessions = self.run / "fake-sessions"
        repairs = []
        with patch.dict(
            os.environ,
            {
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "AUTOCODE_FIXTURE_SESSION_HOME": str(sessions),
            },
        ):
            for _ in range(4):
                try:
                    runner.execute_report_repair(self.state, self.run, self.root)
                except runner.ReportRepairQueued:
                    pass
                except support.Paused as error:
                    # The bounded allowance is spent; an explicit resume renewss it, as --resume-paused does.
                    self.assertIn(
                        error.status,
                        ("PAUSED_INVALID_OUTPUT", "PAUSED_REPEATED_FAILURE", "PAUSED_REPORT_REPAIR_LIMIT"),
                    )
                    runner.report_repair_queue.reset_for_resume(self.state, now=runner.now)
                launched = [row for row in self.state["stages"] if row.get("report_only")]
                self.assertEqual(len(repairs) + 1, len(launched), "each round launches exactly one repair")
                repairs.append(launched[-1])

        self.assertEqual(["resumed", "resumed", "fresh", "fresh"], [row["repair_session_mode"] for row in repairs])
        self.assertEqual(["t-session", "t-session", None, None], [row["expected_session"] for row in repairs])
        self.assertEqual(
            [None, None, "session_rotation_threshold", "session_rotation_threshold"],
            [row.get("repair_fresh_reason") for row in repairs],
        )
        reported = [row["metrics"]["provider_tokens"]["input_tokens"] for row in repairs]
        # Below the threshold the repair still resumes, and the resumed conversation grows.
        self.assertLess(reported[0], threshold)
        self.assertGreater(reported[1], reported[0])
        self.assertGreaterEqual(reported[1], threshold)
        # Once it is reached every later repair starts fresh with a bounded request, and the original
        # thread is never resumed again, so its conversation stops growing instead of overflowing.
        for size in reported[2:]:
            self.assertLess(size, threshold)
        self.assertEqual(reported[2], reported[3])
        resumed_session = json.loads((sessions / "t-session.json").read_text())
        self.assertEqual(2, resumed_session["calls"])
        self.assertEqual(reported[1], resumed_session["input"])
        # The fresh handoff is the same bounded one: the rejected report and the exact refusal travel in it.
        for row in repairs:
            prompt = Path(row["prompt"]).read_text()
            self.assertLessEqual(len(prompt.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)
            data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
            self.assertTrue(data["error"])
            self.assertIn("content", data["rejected_report"])
        first = json.loads(Path(repairs[0]["prompt"]).read_text().split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual("Missing summary", first["error"])
        self.assertIn("the original report", json.dumps(first["rejected_report"]))

    def test_requirements_repair_receives_authoritative_user_sources(self):
        self.state["task"] = "Build a planner."
        correction = {"id": "feedback-user-correction", "text": "Declare the test file in M2."}
        self.state["brief_feedback"] = [correction]
        self.state["user_events"] = [correction]
        self.state["current_task"] = {"requirements": ["Fix an existing test race."]}
        self.state["settings"]["roles"]["requirements"] = {"model": "requirements-model"}
        self.state["next_stage"] = "requirements_gather"
        self.queue(stage="requirements_gather", role="requirements")
        prompt = self.repair_request()["prompt"]
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(["Build a planner.", "Declare the test file in M2."], data["source_texts"])
        self.assertNotIn("Fix an existing test race.", data["source_texts"])
        self.assertEqual(
            # No prior requirement shares the correction's wording, so it names no candidate link.
            [
                {
                    "basis": "user_feedback",
                    "event_id": correction["id"],
                    "text": correction["text"],
                    "previous_requirement_ids": [],
                }
            ],
            data["requirements_correction_sources"],
        )
        self.assertIn("current Builder task and approved contract are inherited obligations", prompt)

    def test_requirements_source_ref_repair_names_the_citable_workspace_files(self):
        # #1822: a greenfield repo held only README.md. The complete handoff cited nothing, the repair
        # handoff repeated only the validator error, the first repair cited an archived .autocode/ log,
        # and the second returned empty again. The repair must name the files and the rule.
        (self.root / "README.md").write_text("Note sync.\n")
        archived = self.run / "archived-requirements-gather-01" / "events.jsonl"
        archived.parent.mkdir(parents=True)
        archived.write_text("{}\n")
        # A pytest cache sorts ahead of README.md and holds its own README.md, which the citation check refuses.
        (self.root / ".pytest_cache").mkdir()
        (self.root / ".pytest_cache" / "README.md").write_text("pytest cache directory\n")
        self.state["settings"]["roles"]["requirements"] = {"model": "requirements-model"}
        self.state["next_stage"] = "requirements_gather"
        rejected = {
            "summary": "Sync the notes folder.",
            "required_behaviors": ["Keep every note"],
            "acceptance_tests": ["A deleted note is not restored"],
            "source_refs": [],
        }
        self.queue(
            stage="requirements_gather",
            role="requirements",
            error=ValueError("Report must cite existing source in source_refs"),
            report=json.dumps(rejected),
        )

        prompt = self.repair_request()["prompt"]
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])

        self.assertEqual(["README.md"], data["workspace_inventory"]["files"])
        self.assertNotIn(".autocode", json.dumps(data["workspace_inventory"]))
        self.assertNotIn(".pytest_cache", json.dumps(data["workspace_inventory"]))
        self.assertIn("at least one existing workspace file", prompt)
        self.assertIn("Never cite .autocode/", prompt)
        self.assertIn("source_refs may be empty only when the inventory lists no file", prompt)

    def test_a_discovery_citation_repair_receives_the_code_refs_rule_and_citable_files(self):
        # #2487: a discovery repair that cited a joint candidate input under .autocode/ must
        # hear the ownership rule and see the citable files, not only the validator error
        # it would otherwise relearn per rejection.
        (self.root / "README.md").write_text("Service note.\n")
        owned = self.root / ".autocode" / "candidate-inputs" / "alpha" / "app.py"
        owned.parent.mkdir(parents=True)
        owned.write_text("print('candidate')\n")
        self.state["settings"]["roles"]["planner"] = {"model": "glm-model"}
        self.state["next_stage"] = "draft_plan"
        rejected = {"summary": "Plan the greeting service.", "code_refs": [".autocode/candidate-inputs/alpha/app.py:1"]}
        self.queue(
            stage="draft_plan",
            role="planner",
            error=ValueError(
                "code_refs entry .autocode/candidate-inputs/alpha/app.py:1 is a file the runner or "
                "a tool owns (.autocode/, .git/, __pycache__/ and caches): cite source files, which "
                "outlive the run"
            ),
            report=json.dumps(rejected),
        )
        prompt = self.repair_request()["prompt"]
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(["README.md"], data["workspace_inventory"]["files"])
        self.assertIn("Never cite .autocode/", prompt)
        self.assertIn("code_refs name the actual repository-relative source files you read", prompt)
        self.assertIn("is a task input, not a citation", prompt)

    def test_planner_repair_receives_the_requirements_its_trace_must_cover(self):
        # Without the rows a repair of a trace with a missing requirement_id guessed "R1" (2026-10-02).
        self.state["requirements_handoff"] = {
            "report": {"requirements": [{"id": "R1", "text": "Print a greeting", "source_quote": "Print a greeting"}]},
            "output": "r.json",
        }
        self.state["settings"]["roles"]["planner"] = {"model": "planner-model"}
        self.state["next_stage"] = "draft_plan"
        self.queue(ValueError("$.requirement_trace[0]: missing requirement_id"), stage="draft_plan", role="planner")
        data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(["R1"], [row["requirement_id"] for row in data["requirement_trace_rows"]])

    def test_finalizer_repair_receives_current_concerns_and_saved_human_context(self):
        self.state.update(
            next_stage="finalize_plan",
            requirements_handoff={
                "report": {"requirements": [{"id": "R1", "source_quote": "Reject blank names"}], "open_questions": []}
            },
            brief_feedback=[{"id": "feedback-1", "text": "Preserve valid-name output"}],
            planning={
                "reports": {
                    "review_plan": {"report": {"concerns": [{"id": "C1", "concern": "Keep the guard"}]}},
                    "revise_plan": {"report": {"responses": [{"concern_id": "C1"}]}},
                }
            },
        )
        self.queue(stage="finalize_plan", role="task_planner")

        prompt = self.repair_request()["prompt"]
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        context = data["clarification_context"]

        self.assertEqual(self.state["requirements_handoff"], context["requirements_handoff"])
        self.assertEqual(self.state["planning"]["reports"], context["planning_exchange"])
        self.assertEqual(self.state["brief_feedback"], context["saved_feedback"])
        self.assertIn("preserving that task inside contract.initial_task", prompt)
        self.assertIn("original_report is historical planning context", prompt)
        self.assertNotIn("original_report is also supplied, it is the immutable execution-history baseline", prompt)

    def test_finalizer_repair_carries_the_reviewed_draft_once_and_launches_under_the_cap(self):
        # #1337: a program child's plan-finalize repair carried the superseded discovery draft and the
        # revised draft in full beside its own rejected draft, and passed the 256 KiB cap, so it could
        # never launch. The final review's prompt carries one full contract; its repair now carries the
        # reviewed draft's full contract once. The repair runs through run_role up to the stubbed provider
        # launch, so both size checks run: the complete handoff's and the provider-decorated prompt's, the
        # one the issue's run hit.
        draft = 90 * 1024
        reports = {
            "draft_plan": {
                "output": "discovery.json",
                "report": {"summary": "First draft", "contract": {"intended_outcome": "first-draft " + "d" * draft}},
            },
            "review_plan": {
                "output": "review.json",
                "report": {"concerns": [{"id": "C1", "concern": "Narrow the scope"}]},
            },
            "revise_plan": {
                "output": "revision.json",
                "report": {
                    "responses": [{"concern_id": "C1"}],
                    "contract": {"intended_outcome": "revised-draft " + "r" * draft},
                },
            },
        }
        self.state["settings"]["engine"] = "opencode"
        self.state.update(next_stage="finalize_plan", planning={"reports": copy.deepcopy(reports)})
        rejected = json.dumps({"summary": "Final", "contract": {"intended_outcome": "final-draft " + "f" * draft}})
        self.queue(stage="finalize_plan", role="task_planner", report=rejected)
        with (
            patch.object(runner.opencode, "launch", return_value=(["fixture-provider"], {}, {})),
            patch.object(runner.opencode, "prompt_for_schema", wraps=runner.opencode.prompt_for_schema) as decorate,
            patch.object(runner.processes, "preflight", return_value=None),
            patch.object(runner.supervision, "launch", side_effect=RuntimeError("fixture stop")) as launch,
        ):
            with self.assertRaisesRegex(RuntimeError, "fixture stop"):
                runner.execute_report_repair(self.state, self.run, self.root)

        decorate.assert_called_once()
        launch.assert_called_once()
        self.assertEqual(["fixture-provider"], launch.call_args.args[0])
        prompt = Path(launch.call_args.kwargs["stdin"].name).read_text()  # what the provider reads
        self.assertGreater(len(prompt), len(decorate.call_args.args[0]))
        self.assertLess(len(prompt.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        exchange = data["clarification_context"]["planning_exchange"]
        self.assertEqual({"output": "discovery.json", "report": {"summary": "First draft"}}, exchange["draft_plan"])
        self.assertEqual(reports["review_plan"], exchange["review_plan"])
        self.assertEqual(reports["revise_plan"], exchange["revise_plan"])
        self.assertEqual(json.loads(rejected), data["rejected_report"]["content"])
        self.assertEqual(1, prompt.count("revised-draft "))
        self.assertNotIn("first-draft ", prompt)

    def test_builder_repair_retains_immutable_execution_baseline_instruction(self):
        self.queue()

        prompt = self.repair_request()["prompt"]
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])

        self.assertIn("original_report is also supplied, it is the immutable execution-history baseline", prompt)
        self.assertNotIn("clarification_context", data)
        self.assertNotIn(runner.planning.PROGRESSIVE_POLICY, prompt)

    def test_nonfinal_planning_repair_distinguishes_drafts_from_execution_history(self):
        before = copy.deepcopy(self.state)
        requirements = [{"id": "R1", "text": "Build a planner", "source_quote": "Build a planner."}]
        for stage, role in (
            ("requirements_gather", "requirements"),
            ("draft_plan", "task_planner"),
            ("revise_plan", "task_planner"),
        ):
            with self.subTest(stage=stage):
                self.state.clear()
                self.state.update(copy.deepcopy(before))
                self.state.update(
                    next_stage=stage,
                    requirements_handoff={"report": {"requirements": requirements, "open_questions": []}},
                )
                self.state["settings"]["roles"]["requirements"] = {"model": "requirements-model"}
                self.queue(stage=stage, role=role)

                prompt = self.repair_request()["prompt"]
                data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])

                self.assertNotIn("clarification_context", data)
                self.assertEqual(
                    requirements if stage == "requirements_gather" else None, data["previous_requirements"]
                )
                self.assertNotIn("Planning report repair:", prompt)
                self.assertIn("original_report is historical planning context", prompt)
                self.assertNotIn(
                    "original_report is also supplied, it is the immutable execution-history baseline", prompt
                )

    def test_planning_repair_repeats_semantic_rules_without_changing_the_saved_schema(self):
        before = copy.deepcopy(self.state)
        for stage in ("draft_plan", "revise_plan", "finalize_plan"):
            with self.subTest(stage=stage):
                self.state = copy.deepcopy(before)
                self.state["next_stage"] = stage
                schema = self.run / f"{stage}.schema.json"
                schema.write_text(json.dumps(runner.planning.SCHEMAS[stage]))
                schema_bytes = schema.read_bytes()
                error = "progressive planning requires one whole-product milestone"
                rejected = {"summary": "Retain this rejected draft"}
                self.queue(
                    stage=stage,
                    role="task_planner",
                    schema=str(schema),
                    error=ValueError(error),
                    report=json.dumps(rejected),
                )

                request = self.repair_request()
                prompt = request["prompt"]
                data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])

                self.assertIn(runner.planning.PROGRESSIVE_POLICY, prompt)
                self.assertIn("exactly one whole-product milestone", prompt)
                self.assertIn("retain the protected text and add a blocking decision", prompt)
                if stage == "revise_plan":
                    self.assertIn("Each responses[].evidence_refs must be nonempty", prompt)
                self.assertEqual(error, data["error"])
                self.assertEqual(rejected, data["rejected_report"]["content"])
                self.assertEqual(schema_bytes, schema.read_bytes())
                self.assertEqual(
                    json.loads(schema_bytes),
                    runner.report_edits.validation_schema(json.loads(request["schema"].read_text())),
                )
                if stage not in runner.report_edits.STAGES:
                    self.assertEqual(schema_bytes, request["schema"].read_bytes())
                else:
                    self.assertIn("repair_report", json.loads(request["schema"].read_text())["properties"])
                    self.assertIn("BOUNDED REPORT EDITS", prompt)
                self.assertFalse(request["allow_write"])
                self.assertTrue(request["report_only"])

    def test_planning_repair_respects_legacy_and_alternate_saved_schemas(self):
        before = copy.deepcopy(self.state)
        for fields in (
            {"contract": runner.goals.BODY_SCHEMA},
            {"progressive_proposal": runner.planning.PROGRESSIVE_PROPOSAL},
            {"accepted": {"type": "boolean"}},
        ):
            with self.subTest(fields=list(fields)):
                self.state = copy.deepcopy(before)
                self.state["next_stage"] = "revise_plan"
                schema = self.run / "saved.schema.json"
                schema.write_text(json.dumps({"type": "object", "properties": fields}))
                self.queue(stage="revise_plan", role="task_planner", schema=str(schema))
                prompt = self.repair_request()["prompt"]
                self.assertNotIn(runner.planning.PROGRESSIVE_POLICY, prompt)

    def test_gocode_report_repair_uses_the_full_schema_on_the_wire(self):
        self.state["next_stage"] = "draft_plan"
        self.state["settings"]["engine"] = "opencode"
        self.state["settings"]["roles"]["task_planner"]["provider"] = "gocode"
        schema = self.run / "discovery.schema.json"
        original = {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
            "additionalProperties": False,
        }
        schema.write_text(json.dumps(original))
        self.queue(
            stage="draft_plan",
            role="task_planner",
            schema=str(schema),
            report=json.dumps({"summary": "Rejected draft"}),
            error=ValueError("Missing discovery evidence"),
        )

        request = self.repair_request()

        self.assertEqual(original, json.loads(request["schema"].read_text()))
        self.assertNotIn("repair_report", json.loads(request["schema"].read_text())["properties"])
        rejected = Path(self.state["pending_report_repair"]["original"]["output"])
        repair_schema = rejected.with_name(rejected.stem + ".repair-edits.schema.json")
        self.assertIn("repair_report", json.loads(repair_schema.read_text())["properties"])

    def assert_repair_restarted(self):
        """A repair that cannot launch is archived and its stage starts afresh; no person is asked."""
        pending = copy.deepcopy(self.state["pending_report_repair"])
        with patch.object(runner, "run_role") as launch, self.assertRaises(runner.ReportRepairQueued):
            runner.execute_report_repair(self.state, self.run, self.root)
        launch.assert_not_called()
        saved = support.read(self.run / "state.json")
        for current in (self.state, saved):
            self.assertNotIn("pending_report_repair", current)
            self.assertNotIn("active_stage", current)
            self.assertEqual(("RUNNING", pending["original"]["stage"]), (current["status"], current["next_stage"]))
            archived = current["report_repair_archive"][-1]
            self.assertEqual(pending["original"], archived["repair"]["original"])
            self.assertEqual(pending["attempts"], archived["repair"]["attempts"])
            self.assertIn("cannot launch from its saved inputs", archived["reason"])
        restart = saved["user_events"][-1]
        self.assertEqual("automatic_unlaunchable_repair_restart", restart["kind"])
        self.assertEqual(pending["original"]["source_revision"], restart["source_revision"])
        self.assertNotIn("autocode resume", restart["reason"] + saved.get("stop_reason", ""))
        return saved

    def assert_repair_blocked(self, status="PAUSED_REPORT_REPAIR_INPUT"):
        attempts = self.state["pending_report_repair"]["attempts"]
        with patch.object(runner, "run_role") as launch, self.assertRaises(support.Paused) as error:
            runner.execute_report_repair(self.state, self.run, self.root)
        self.assertEqual(status, error.exception.status)
        launch.assert_not_called()
        self.assertEqual(attempts, self.state["pending_report_repair"]["attempts"])
        self.assertEqual(attempts, support.read(self.run / "state.json")["pending_report_repair"]["attempts"])

    def test_native_schema_rejections_preserve_reports_before_validation_and_archive_pins(self):
        cases = [
            (
                "review_plan",
                {
                    "summary": "Review",
                    "concerns": [
                        {
                            "id": "P1",
                            "concern": "Failure is not handled",
                            "evidence_refs": ["app.py:10"],
                            "requested_change": "Handle failure",
                            "acceptance_test": "Failure test passes",
                            "blocking": True,
                        }
                    ],
                },
                "$.concerns[0]: missing requested_change",
            ),
            (
                "draft_plan",
                {
                    "contract": body(),
                    "summary": "Draft",
                    "code_refs": [],
                    "alternatives": [],
                    "uncertainties": [],
                    "contract_changes": [],
                    "conflict_resolutions": [],
                    "requirement_trace": [],
                },
                "$: missing summary",
            ),
        ]
        initial = copy.deepcopy(self.state)
        validate = support.validate_schema
        for stage, report, expected_error in cases:
            with self.subTest(stage=stage):
                self.state = copy.deepcopy(initial)
                self.state["settings"]["report_repair"] = {"max_attempts": 2}
                self.state["next_stage"] = stage
                schema = runner.planning.SCHEMAS[stage]
                validate(report, schema)
                if stage == "review_plan":
                    del report["concerns"][0]["requested_change"]
                else:
                    # A missing provenance list (code_refs) is now defaulted without repair
                    # (tests/test_bugfix_workflow.py); a missing summary still must be rejected.
                    del report["summary"]
                text = json.dumps(report)
                record = self.stage_record(
                    report=None,
                    role="task_planner",
                    stage=stage,
                    engine="opencode",
                    event_rows=[event("text", text=text), terminal()],
                )
                Path(record["schema"]).write_text(json.dumps(schema))
                output = Path(record["output"])
                response = output.with_suffix(".response.txt")
                self.assertFalse(output.exists())

                def validate_saved(value, saved_schema, where="$"):
                    self.assertEqual(report, support.read(output))
                    self.assertEqual(text, response.read_text())
                    self.assertEqual(str(response), record["response_text"])
                    return validate(value, saved_schema, where)

                with patch.object(support, "validate_schema", side_effect=validate_saved):
                    with self.assertRaises(ValueError) as error:
                        runner.load_stage_report(record, self.root)
                self.assertEqual(expected_error, str(error.exception))
                artifacts = {
                    key: (Path(record[key]), Path(record[key]).read_bytes())
                    for key in ("output", "response_text", "events", "before_ref", "after_ref")
                }
                with self.assertRaises(runner.ReportRepairQueued):
                    runner.reject_completed_stage(self.state, self.run, record, error.exception)
                self.state = support.read(self.run / "state.json")
                pending = self.state["pending_report_repair"]
                for key, (old_path, contents) in artifacts.items():
                    archived = Path(pending["original"][key])
                    self.assertNotEqual(old_path, archived)
                    self.assertFalse(old_path.exists())
                    self.assertTrue(archived.parent.name.startswith("archived-"))
                    self.assertEqual(contents, archived.read_bytes())
                    self.assertEqual(support.file_hash(archived), pending["pins"][str(archived)])
                    self.assertEqual(str(archived), pending["original"]["archived_paths"][str(old_path)])
                source = runner.repair_report_source(pending["original"])
                self.assertEqual(
                    {
                        "path": pending["original"]["output"],
                        "format": "json",
                        "content": report,
                        "bytes": Path(pending["original"]["output"]).stat().st_size,
                        "truncated": False,
                        "sha256": pending["pins"][pending["original"]["output"]],
                    },
                    source,
                )
                data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
                self.assertEqual(expected_error, data["error"])
                self.assertEqual(source, data["rejected_report"])
                self.assertIsNone(data.get("original_report"))
                self.assertEqual(pending["original"]["archived_paths"], data["archived_paths"])

    def test_malformed_terminal_text_is_standalone_and_excludes_transport_noise(self):
        text = '{"summary":"Keep this entire rejected draft", "results":["exit=7"],'
        noise = "TOOL_OUTPUT_ONLY_" + "x" * (runner.REPAIR_HANDOFF_BYTES * 2)
        rows = [
            event("text", id="earlier", messageID="old", text='{"summary":"EARLIER_MESSAGE_ONLY"}'),
            event(
                "tool_use",
                tool="bash",
                state={
                    "status": "completed",
                    "input": {"command": "failed-check"},
                    "metadata": {"exit": 7},
                    "output": noise,
                },
            ),
            event("text", text="SUPERSEDED_TERMINAL_PART"),
            event("text", text=text),
            terminal(),
        ]
        record = self.stage_record(
            report=None,
            engine="opencode",
            event_rows=rows,
            command=["OLD_COMMAND_ONLY_" + noise],
            metrics={"old_prompt": noise},
        )
        output = Path(record["output"])
        response = output.with_suffix(".response.txt")
        with self.assertRaisesRegex(RuntimeError, "not a JSON report") as error:
            runner.load_stage_report(record, self.root)
        self.assertFalse(output.exists())
        self.assertEqual(text, response.read_text())
        self.assertEqual(str(response), record["response_text"])
        self.state["settings"]["report_repair"] = {"max_attempts": 2}
        with self.assertRaises(runner.ReportRepairQueued):
            runner.reject_completed_stage(self.state, self.run, record, error.exception)
        self.state = support.read(self.run / "state.json")
        pending = self.state["pending_report_repair"]
        archived = Path(pending["original"]["response_text"])
        self.assertFalse(response.exists())
        self.assertEqual(text, archived.read_text())
        self.assertEqual(support.file_hash(archived), pending["pins"][str(archived)])
        self.assertGreater(Path(pending["original"]["events"]).stat().st_size, runner.REPAIR_HANDOFF_BYTES)
        # The same-session format correction runs first for this error (see
        # FormatCorrectionTests); the full handoff asserted here is the fallback attempt.
        pending["attempts"] = 1
        prompt = self.repair_request()["prompt"]
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(str(error.exception), data["error"])
        self.assertEqual(
            {
                "path": str(archived),
                "sha256": support.file_hash(archived),
                "bytes": len(text.encode("utf-8")),
                "truncated": False,
                "format": "text",
                "parse_error": {
                    "message": "Expecting property name enclosed in double quotes",
                    "position": len(text),
                    "line": 1,
                    "column": len(text) + 1,
                },
                "content": text,
            },
            data["rejected_report"],
        )
        self.assertIsNone(data.get("original_report"))
        self.assertEqual(str(archived), data["archived_paths"][str(response)])
        self.assertNotIn(str(output), data["archived_paths"])
        self.assertEqual(
            [{"command": "failed-check", "exit_code": 7, "evidence_ref": "event:prt_tool_use"}],
            data["original_executed_checks"],
        )
        for excluded in ("TOOL_OUTPUT_ONLY_", "EARLIER_MESSAGE_ONLY", "SUPERSEDED_TERMINAL_PART", "OLD_COMMAND_ONLY_"):
            self.assertNotIn(excluded, prompt)
        self.assertNotIn("metrics", data["original"])
        self.assertNotIn("command", data["original"])
        self.assertNotIn("rejection_reason", data["original"])
        self.assertLess(len(prompt.encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)

    def test_second_repair_pairs_latest_error_with_latest_draft_and_preserves_original(self):
        original = {
            "commands_run": ["failed-test"],
            "results": ["exit=1"],
            "changed_files": ["app.py"],
            "remaining_risks": ["not verified"],
            "user_request": {"kind": "permission", "decision_needed": "Allow?"},
        }
        first_error = "$: missing summary"
        pending = self.queue(error=ValueError(first_error), report=json.dumps(original))
        baseline = copy.deepcopy(pending["original"])
        first = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(first_error, first["error"])
        self.assertEqual(original, first["rejected_report"]["content"])
        self.assertIsNone(first.get("original_report"))
        latest = {**original, "summary": "First repaired draft", "evidence_refs": ["event:missing"]}
        latest_error = 'Implementation evidence references a missing executed event: event:missing\nKeep "exit=1".'
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, ValueError(latest_error), report=json.dumps(latest))
        self.state = support.read(self.run / "state.json")
        pending = self.state["pending_report_repair"]
        self.assertEqual(baseline, pending["original"])
        self.assertEqual(latest_error, pending["error"])
        rejected = pending["latest_rejected"]
        self.assertEqual("builder_report_repair", rejected["stage"])
        self.assertNotEqual(baseline["output"], rejected["output"])
        self.assertEqual(latest, support.read(rejected["output"]))
        for key in ("output", "events", "schema"):
            self.assertEqual(support.file_hash(rejected[key]), pending["pins"][rejected[key]])
        second = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(latest_error, second["error"])
        self.assertEqual(runner.repair_report_source(rejected), second["rejected_report"])
        self.assertEqual(first["rejected_report"], second["original_report"])
        self.assertEqual(first["original"], second["original"])
        self.assertEqual({**baseline["archived_paths"], **rejected["archived_paths"]}, second["archived_paths"])
        self.assertEqual(2, support.read(self.run / "state.json")["pending_report_repair"]["attempts"])
        runner.assert_repair_preserves_builder_history(baseline, latest)
        with self.assertRaisesRegex(ValueError, "changed recorded Builder history: results"):
            runner.assert_repair_preserves_builder_history(baseline, {**latest, "results": ["PASS"]})

    def test_original_and_latest_output_tampering_blocks_dispatch_without_charging(self):
        pending = self.queue(report='{"summary":"original draft"}')
        pending["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, ValueError("Latest failure"), report='{"summary":"latest draft"}')
        self.state = support.read(self.run / "state.json")
        for key in ("original", "latest_rejected"):
            path = Path(self.state["pending_report_repair"][key]["output"])
            contents = path.read_bytes()
            for change in ("rewrite", "remove"):
                with self.subTest(source=key, change=change):
                    try:
                        if change == "rewrite":
                            path.write_text('{"summary":"tampered draft"}')
                        else:
                            path.unlink()
                        self.assert_repair_blocked("PAUSED_STALE_VALIDATION")
                    finally:
                        path.write_bytes(contents)

    def test_legacy_latest_draft_is_reassociated_from_history_or_mismatch_blocks(self):
        initial = copy.deepcopy(self.state)
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch):
                self.state = copy.deepcopy(initial)
                original = {"summary": "Original draft", "results": ["exit=1"]}
                latest = {**original, "summary": "Latest legacy draft"}
                pending = self.queue(report=json.dumps(original))
                original_pins = copy.deepcopy(pending["pins"])
                pending["attempts"] = 1
                error = "Exact latest legacy rejection"
                with self.assertRaises(runner.ReportRepairQueued):
                    self.reject_repair(5, ValueError(error), report=json.dumps(latest))
                rejected = pending.pop("latest_rejected")
                pending["pins"] = original_pins
                if mismatch:
                    pending["error"] = "Error not belonging to the latest saved draft"
                support.atomic_json(self.run / "state.json", self.state)
                self.state = support.read(self.run / "state.json")
                self.assertNotIn("latest_rejected", self.state["pending_report_repair"])
                if mismatch:
                    self.assert_repair_blocked("PAUSED_STALE_VALIDATION")
                else:
                    data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
                    self.assertEqual(error, data["error"])
                    self.assertEqual(latest, data["rejected_report"]["content"])
                    self.assertEqual(rejected["output"], data["rejected_report"]["path"])
                    self.assertEqual(original, data["original_report"]["content"])
                    saved = support.read(self.run / "state.json")["pending_report_repair"]
                    self.assertEqual(rejected, saved["latest_rejected"])
                    self.assertEqual(2, saved["attempts"])
                    for key in ("output", "events", "schema"):
                        self.assertEqual(support.file_hash(rejected[key]), saved["pins"][rejected[key]])

    def test_rejected_repair_cannot_replace_original_shared_schema_pin(self):
        pending = self.queue()
        schema = Path(pending["original"]["schema"])
        original_hash = pending["pins"][str(schema)]
        pending["attempts"] = 1
        schema.write_text('{"type":"object","required":["invented-field"]}')
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, ValueError("Rejected against altered schema"))
        self.state = support.read(self.run / "state.json")
        pending = self.state["pending_report_repair"]
        self.assertEqual(str(schema), pending["latest_rejected"]["schema"])
        self.assertNotEqual(original_hash, support.file_hash(schema))
        self.assertEqual(original_hash, pending["pins"][str(schema)])
        self.assert_repair_blocked("PAUSED_STALE_VALIDATION")

    def test_report_byte_limit_accepts_complete_boundary_and_rejects_overflow(self):
        self.assertEqual(512 * 1024, runner.REPAIR_REPORT_BYTES)
        initial = copy.deepcopy(self.state)
        for format_, prefix, suffix in [("json", '{"summary":"', '"}'), ("text", "malformed: ", " :end")]:
            with self.subTest(format=format_):
                self.state = copy.deepcopy(initial)
                padding = runner.REPAIR_REPORT_BYTES - len((prefix + suffix).encode("utf-8"))
                text = prefix + "\u00e9" * (padding // 2) + "x" * (padding % 2) + suffix
                record = self.stage_record(report=text if format_ == "json" else None)
                key = "output" if format_ == "json" else "response_text"
                if format_ == "text":
                    record[key] = str(Path(record["output"]).with_suffix(".response.txt"))
                    Path(record[key]).write_text(text)
                self.assertLess(len(text), runner.REPAIR_REPORT_BYTES)
                self.assertEqual(runner.REPAIR_REPORT_BYTES, Path(record[key]).stat().st_size)
                source = runner.repair_report_source(record)
                self.assertEqual(format_, source["format"])
                self.assertEqual(json.loads(text) if format_ == "json" else text, source["content"])
                self.assertEqual(support.file_hash(record[key]), source["sha256"])
                self.assertEqual(runner.REPAIR_REPORT_BYTES, source["bytes"])
                self.assertIs(False, source["truncated"])
                if format_ == "json":
                    pending = self.queue(report=text + "\n")
                else:
                    Path(record[key]).write_text(text + "\n")
                    pending = self.queue(report=None, response_text=record[key])
                path = Path(pending["original"][key])
                self.assertEqual(runner.REPAIR_REPORT_BYTES + 1, path.stat().st_size)
                self.assert_repair_restarted()
                self.assertEqual((text + "\n").encode("utf-8"), path.read_bytes())
                self.assertEqual(pending["pins"][str(path)], support.file_hash(path))

    def test_repairs_that_keep_failing_to_launch_on_unchanged_source_go_to_the_investigator(self):
        oversized = "x" * (runner.REPAIR_REPORT_BYTES + 1)
        for _ in range(stage_recovery.RESTARTS_PER_SOURCE):
            self.queue(report=oversized)
            self.assert_repair_restarted()
        self.queue(report=oversized)
        with patch.object(runner, "run_role") as launch, self.assertRaises(support.Paused) as error:
            runner.execute_report_repair(self.state, self.run, self.root)
        launch.assert_not_called()
        self.assertEqual("PAUSED_REPEATED_FAILURE", error.exception.status)
        self.assertIn("could not launch 3 times on unchanged source", str(error.exception))
        self.assertNotIn("autocode resume", str(error.exception))
        self.assertIn(error.exception.status, stuck_job.STATUSES)
        saved = support.read(self.run / "state.json")
        self.assertEqual("PAUSED_REPEATED_FAILURE", saved["status"])
        self.assertNotIn("pending_report_repair", saved)
        self.assertEqual(stage_recovery.RESTARTS_PER_SOURCE + 1, len(saved["report_repair_archive"]))

    def test_latest_rejected_report_overflow_does_not_charge_second_attempt(self):
        self.queue()["attempts"] = 1
        oversized = "x" * (runner.REPAIR_REPORT_BYTES + 1)
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, ValueError("Malformed large repair"), report=oversized)
        pending = self.state["pending_report_repair"]
        self.assert_repair_restarted()
        self.assertEqual(oversized, Path(pending["latest_rejected"]["output"]).read_text())
        self.assertEqual("{}", Path(pending["original"]["output"]).read_text())

    def test_combined_report_handoff_overflow_preserves_both_sources_and_attempt(self):
        original = json.dumps({"summary": "original-" + "x" * (runner.REPAIR_REPORT_BYTES - 100)})
        latest = json.dumps({"summary": "latest-" + "y" * (runner.REPAIR_REPORT_BYTES - 100)})
        self.queue(report=original)["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, ValueError("Latest draft rejected"), report=latest)
        pending = self.state["pending_report_repair"]
        for key in ("original", "latest_rejected"):
            path = Path(pending[key]["output"])
            self.assertLess(path.stat().st_size, runner.REPAIR_REPORT_BYTES)
            self.assertEqual(support.read(path), runner.repair_report_source(pending[key])["content"])
        self.assert_repair_restarted()
        self.assertEqual(original, Path(pending["original"]["output"]).read_text())
        self.assertEqual(latest, Path(pending["latest_rejected"]["output"]).read_text())

    def test_handoff_byte_limit_includes_instructions_and_all_metadata(self):
        self.assertEqual(256 * 1024, runner.REPAIR_HANDOFF_BYTES)
        self.queue()
        initial = copy.deepcopy(self.state)
        prompt = self.repair_request()["prompt"]
        padding = runner.REPAIR_HANDOFF_BYTES - len(prompt.encode("utf-8"))
        self.assertGreater(padding, 0)
        self.state = copy.deepcopy(initial)
        self.state["acceptance_criteria"][0]["criterion"] += "x" * padding
        support.atomic_json(self.run / "state.json", self.state)
        boundary_prompt = self.repair_request()["prompt"]
        self.assertEqual(runner.REPAIR_HANDOFF_BYTES, len(boundary_prompt.encode("utf-8")))
        data = json.loads(boundary_prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(self.state["acceptance_criteria"][0]["criterion"], data["acceptance_criteria"][0]["criterion"])
        self.state = copy.deepcopy(initial)
        self.state["acceptance_criteria"][0]["criterion"] += "x" * (padding + 1)
        support.atomic_json(self.run / "state.json", self.state)
        self.assert_repair_restarted()
        self.assertEqual(
            len(initial["acceptance_criteria"][0]["criterion"]) + padding + 1,
            len(self.state["acceptance_criteria"][0]["criterion"]),
        )

    def test_repair_handoff_stays_compact_through_provider_decoration(self):
        # An indented handoff and an indented inline schema overflowed a program child's finalize repair (#1337).
        import providers.claude as claude

        self.queue()
        prompt = self.repair_request()["prompt"]
        packet = prompt.split("CURRENT HANDOFF DATA\n", 1)[1]
        self.assertNotIn("\n", packet.strip())
        self.assertTrue(json.loads(packet)["report_repair"])
        schema = support.read(Path(self.state["pending_report_repair"]["original"]["schema"]))
        for name, decorate in (("opencode", runner.opencode.prompt_for_schema), ("claude", claude.prompt_for_schema)):
            with self.subTest(provider=name):
                decorated = decorate(prompt, schema, self.run / "events.jsonl")
                head, packet = decorated.split("CURRENT HANDOFF DATA\n", 1)
                self.assertNotIn("\n", packet.strip())
                inline = json.dumps(schema, separators=(",", ":"))
                # Claude Code carries the schema as its StructuredOutput tool's input schema instead.
                (self.assertNotIn if name == "claude" else self.assertIn)(inline, head)

    def test_provider_decorated_handoff_overflow_never_launches_and_starts_a_fresh_attempt(self):
        self.state["settings"]["engine"] = "opencode"
        self.queue()
        initial = copy.deepcopy(self.state)
        # Put all shared launch instructions just below the cap, so provider
        # schema decoration crosses it. The final guard must still refuse
        # before launching, with every instruction counted.
        prompt = runner.role_launch.response_language.apply(self.repair_request()["prompt"])
        self.state = copy.deepcopy(initial)
        padding = runner.REPAIR_HANDOFF_BYTES - len(prompt.encode("utf-8")) - 1
        self.state["acceptance_criteria"][0]["criterion"] += "x" * padding
        support.atomic_json(self.run / "state.json", self.state)
        snapshot = support.snapshot(self.root)
        decorate = runner.opencode.prompt_for_schema
        with (
            patch.object(runner.opencode, "launch", return_value=(["fixture-provider"], {}, {})),
            patch.object(runner.opencode, "prompt_for_schema", wraps=decorate) as schema_prompt,
            patch.object(support, "snapshot", return_value=snapshot),
            patch.object(runner.processes, "preflight", return_value=None),
            patch.object(runner.subprocess, "Popen", side_effect=AssertionError("No provider may launch")) as launch,
        ):
            with self.assertRaises(runner.ReportRepairQueued) as error:
                runner.execute_report_repair(self.state, self.run, self.root)
        self.assertEqual("PAUSED_REPORT_REPAIR_INPUT", error.exception.__cause__.status)
        schema_prompt.assert_called_once()
        args = schema_prompt.call_args.args
        self.assertEqual(runner.REPAIR_HANDOFF_BYTES - 1, len(args[0].encode("utf-8")))
        self.assertIn(runner.role_launch.response_language.RULE, args[0])
        self.assertGreater(len(decorate(*args).encode("utf-8")), runner.REPAIR_HANDOFF_BYTES)
        launch.assert_not_called()
        self.assertFalse(Path(args[2]).with_suffix(".prompt.md").exists())
        self.assertNotIn("active_stage", self.state)
        saved = support.read(self.run / "state.json")
        self.assertNotIn("active_stage", saved)
        # The spent repair is archived with its attempt refunded, and the stage starts afresh.
        for current in (self.state, saved):
            self.assertNotIn("pending_report_repair", current)
            self.assertEqual(0, current["report_repair_archive"][-1]["repair"]["attempts"])
            self.assertEqual(("RUNNING", "builder"), (current["status"], current["next_stage"]))

    def test_oversized_command_receipts_start_a_fresh_attempt_instead_of_truncating_or_launching(self):
        command = "exact-command-" + "x" * runner.REPAIR_HANDOFF_BYTES
        rows = [
            {"type": "thread.started", "thread_id": "t-session"},
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "id": "check", "command": command, "exit_code": 1},
            },
            {"type": "turn.completed"},
        ]
        pending = self.queue(event_rows=rows)
        path = Path(pending["original"]["events"])
        contents = path.read_bytes()
        self.assert_repair_restarted()
        self.assertEqual(contents, path.read_bytes())
        self.assertEqual(command, support.events(path)[1]["item"]["command"])

    def test_persisted_legacy_missing_native_report_is_recovered_locally_from_pinned_events(self):
        initial = copy.deepcopy(self.state)
        for text in ('{"summary":"legacy draft", "results":["exit=1"]}', '{"summary":"legacy malformed draft",'):
            with self.subTest(text=text):
                self.state = copy.deepcopy(initial)
                rows = [
                    event("text", id="old", messageID="old", text="EARLIER_LEGACY_MESSAGE"),
                    event(
                        "tool_use",
                        tool="bash",
                        state={
                            "status": "completed",
                            "input": {"command": "legacy-check"},
                            "metadata": {"exit": 1},
                            "output": "LEGACY_TOOL_NOISE_" + "x" * runner.REPAIR_HANDOFF_BYTES,
                        },
                    ),
                    event("text", text=text),
                    terminal(),
                ]
                error = ValueError("Exact saved legacy validation error")
                self.queue(error=error, report=None, engine="opencode", event_rows=rows)
                self.state = support.read(self.run / "state.json")
                pending = self.state["pending_report_repair"]
                original = pending["original"]
                output = Path(original["output"])
                response = output.with_suffix(".response.txt")
                self.assertFalse(output.exists())
                self.assertFalse(response.exists())
                event_hash = pending["pins"][original["events"]]
                with patch.object(runner.opencode, "final_report", wraps=runner.opencode.final_report) as extract:
                    prompt = self.repair_request()["prompt"]
                extract.assert_called_once_with(original["events"], recover_wrapped=False, response_path=response)
                data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
                self.assertEqual(str(error), data["error"])
                self.assertEqual(text, response.read_text())
                self.assertEqual(str(response), original["response_text"])
                if text.endswith("}"):
                    self.assertEqual(json.loads(text), support.read(output))
                    self.assertEqual("json", data["rejected_report"]["format"])
                    self.assertEqual(json.loads(text), data["rejected_report"]["content"])
                    source = output
                else:
                    self.assertFalse(output.exists())
                    self.assertEqual("text", data["rejected_report"]["format"])
                    self.assertEqual(text, data["rejected_report"]["content"])
                    source = response
                saved = support.read(self.run / "state.json")["pending_report_repair"]
                self.assertEqual(str(source), data["rejected_report"]["path"])
                self.assertEqual(support.file_hash(source), data["rejected_report"]["sha256"])
                self.assertEqual(source.stat().st_size, data["rejected_report"]["bytes"])
                self.assertIs(False, data["rejected_report"]["truncated"])
                self.assertEqual(support.file_hash(source), saved["pins"][str(source)])
                self.assertEqual(str(response), saved["original"]["response_text"])
                self.assertEqual(event_hash, support.file_hash(original["events"]))
                self.assertEqual(1, saved["attempts"])
                self.assertIn("do not search raw JSONL or old prompts", prompt)
                self.assertNotIn("EARLIER_LEGACY_MESSAGE", prompt)
                self.assertNotIn("LEGACY_TOOL_NOISE_", prompt)

    def test_legacy_event_tampering_blocks_local_extraction_and_dispatch(self):
        pending = self.queue(
            report=None, engine="opencode", event_rows=[event("text", text='{"summary":"legacy draft"}'), terminal()]
        )
        Path(pending["original"]["events"]).write_text("tampered events")
        self.state = support.read(self.run / "state.json")
        with patch.object(runner.opencode, "final_report") as extract:
            self.assert_repair_blocked("PAUSED_STALE_VALIDATION")
        extract.assert_not_called()

    def test_legacy_response_only_recovery_keeps_builder_history_immutable(self):
        original = {
            "commands_run": ["failed-test"],
            "results": ["exit=1"],
            "changed_files": ["app.py"],
            "remaining_risks": ["not verified"],
            "user_request": {"kind": "permission", "decision_needed": "Allow?"},
        }
        text = json.dumps(original)
        rows = [
            event(
                "tool_use",
                tool="bash",
                state={
                    "status": "completed",
                    "input": {"command": "failed-test"},
                    "metadata": {"exit": 1},
                    "output": "FAIL",
                },
            ),
            event("text", text=text),
            terminal(),
        ]
        pending = self.queue(report=None, engine="opencode", event_rows=rows)
        output = Path(pending["original"]["output"])
        response = output.with_suffix(".response.txt")
        # A recovery process died after saving terminal text but before parsed JSON.
        response.write_text(text)
        self.state = support.read(self.run / "state.json")
        self.assertFalse(output.exists())
        data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(original, data["rejected_report"]["content"])
        baseline = self.state["pending_report_repair"]["original"]
        runner.assert_repair_preserves_builder_history(baseline, original)
        for field, replacement in [("results", ["PASS"]), ("remaining_risks", []), ("user_request", {"kind": "none"})]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "changed"):
                runner.assert_repair_preserves_builder_history(baseline, {**original, field: replacement})

    def test_exact_format_failure_can_request_one_fresh_sol_validation(self):
        self.state["next_stage"] = "tester"
        error = RuntimeError("OpenCode final message is not a JSON report; inspect the saved raw events")
        self.queue(role="tester", stage="tester", error=error)
        self.state["pending_report_repair"]["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, error)
        self.state = support.read(self.run / "state.json")
        self.state["pending_report_repair"]["attempts"] = 2
        with self.assertRaises(support.Paused):
            self.reject_repair(7, error)
        self.state = support.read(self.run / "state.json")
        selected = runner.attempt_id(self.state["stages"][-1])
        with self.assertRaises(ValueError):
            runner.retry_format_failed_report(self.state, self.run, self.root, selected + "-wrong")
        self.assertIn("pending_report_repair", self.state)
        changed = self.root / "changed-input.txt"
        changed.write_text("new source revision")
        with self.assertRaises(ValueError):
            runner.retry_format_failed_report(self.state, self.run, self.root, selected)
        changed.unlink()
        runner.retry_format_failed_report(self.state, self.run, self.root, selected)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotIn("pending_report_repair", self.state)
        self.assertEqual("report_retry_after_format_fix", self.state["user_events"][-1]["kind"])
        self.assertTrue(self.state["report_repair_archive"])

    def test_exact_evidence_mismatch_can_request_fresh_sol_validation(self):
        self.state["next_stage"] = "tester"
        error = ValueError("Check is not supported by an exact executed Validator event")
        self.queue(role="tester", stage="tester", error=error)
        self.state["pending_report_repair"]["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, error)
        self.state = support.read(self.run / "state.json")
        self.state["pending_report_repair"]["attempts"] = 2
        with self.assertRaises(support.Paused):
            self.reject_repair(7, error)
        self.state = support.read(self.run / "state.json")
        selected = runner.attempt_id(self.state["stages"][-1])
        original_schema = Path(self.state["pending_report_repair"]["original"]["schema"])
        copied_schema = self.run / "same-validator-schema.json"
        copied_schema.write_text('{"not": "the validator schema"}')
        self.state["stages"][-1]["schema"] = str(copied_schema)
        with self.assertRaises(ValueError):
            runner.retry_format_failed_report(self.state, self.run, self.root, selected)
        copied_schema.write_bytes(original_schema.read_bytes())
        self.state["stages"].append(
            {
                "stage": "investigate_stuck_report_repair",
                "original_stage": "investigate_stuck",
                "report_only": True,
                "rejected": True,
                "output": str(self.run / "investigate_stuck_report_repair-02.json"),
            }
        )
        runner.retry_format_failed_report(self.state, self.run, self.root, selected)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotIn("pending_report_repair", self.state)
        self.assertEqual("report_retry_after_format_fix", self.state["user_events"][-1]["kind"])

    def test_terminal_error_is_durably_queued_without_replaying_implementation(self):
        sessions = copy.deepcopy(self.state["sessions"])
        pending = self.queue()
        saved = support.read(self.run / "state.json")
        self.assertEqual("RUNNING", saved["status"])
        self.assertEqual(0, pending["attempts"])
        self.assertEqual(sessions, saved["sessions"])
        self.assertTrue(Path(pending["original"]["events"]).is_file())

    def test_same_failure_survives_restart_and_stops_unchanged_retry(self):
        self.queue()
        self.assertEqual(1, next(iter(self.state["failure_history"].values()))["count"])
        self.state["pending_report_repair"]["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, ValueError("Missing summary"))
        self.state = support.read(self.run / "state.json")  # a new runner process
        self.state["pending_report_repair"]["attempts"] = 2
        with self.assertRaises(support.Paused) as error:
            self.reject_repair(7, ValueError("Missing summary"))
        self.assertEqual("PAUSED_REPEATED_FAILURE", error.exception.status)
        saved = support.read(self.run / "state.json")
        entry = next(iter(saved["failure_history"].values()))
        self.assertEqual(
            {"stage": "builder", "artifact_hash": saved["stages"][0]["source_revision"], "error_class": "ValueError"},
            entry["identity"],
        )
        self.assertEqual(3, entry["count"])
        self.assertEqual(1, entry["output_probe"]["attempts"])
        self.assertTrue(entry["output_probe"]["result"]["provider_events"]["terminal_turn"])
        self.assertTrue(Path(saved["stages"][-1]["events"]).is_file())
        self.state = saved
        fourth = copy.deepcopy(saved["stages"][-1])
        fourth.pop("failure_attempt")
        fourth["iteration"] = 8
        runner.failures.record(self.state, fourth, ValueError("Missing summary"), runner.now())
        self.assertEqual(4, self.state["failure_history"][next(iter(saved["failure_history"]))]["count"])
        self.assertEqual(
            1, self.state["failure_history"][next(iter(saved["failure_history"]))]["output_probe"]["attempts"]
        )
        with patch.object(runner, "run_role") as launch, self.assertRaises(support.Paused) as blocked:
            runner.repeated_failure_resume_guard(self.state, self.root)
        self.assertEqual("PAUSED_REPEATED_FAILURE", blocked.exception.status)
        launch.assert_not_called()
        self.assertEqual(
            3, support.read(self.run / "state.json")["failure_history"][next(iter(saved["failure_history"]))]["count"]
        )
        (self.root / "cause-fixed.txt").write_text("new artifact")
        runner.repeated_failure_resume_guard(self.state, self.root)
        self.assertTrue(runner.prepare_exhausted_execution_report_retry(self.state, self.run, self.root))

    def test_failure_identity_deduplicates_attempt_and_separates_error_classes(self):
        self.queue()
        entry = next(iter(self.state["failure_history"].values()))
        same = copy.deepcopy(self.state["stages"][-1])
        runner.failures.record(self.state, same, ValueError("different words"), runner.now())
        self.assertEqual(1, entry["count"])
        other = copy.deepcopy(same)
        other["iteration"] = 6
        runner.failures.record(self.state, other, RuntimeError("Missing summary"), runner.now())
        changed_artifact = copy.deepcopy(other)
        changed_artifact.update(iteration=7, source_revision="different-artifact")
        runner.failures.record(self.state, changed_artifact, RuntimeError("Missing summary"), runner.now())
        changed_stage = copy.deepcopy(other)
        changed_stage.update(iteration=8, stage="tester", original_stage="tester")
        runner.failures.record(self.state, changed_stage, RuntimeError("Missing summary"), runner.now())
        self.assertEqual(4, len(self.state["failure_history"]))
        self.assertEqual(
            1,
            sum(
                row["count"]
                for row in self.state["failure_history"].values()
                if row["identity"]["error_class"] == "RuntimeError"
                and row["identity"]["stage"] == "builder"
                and row["identity"]["artifact_hash"] == same["source_revision"]
            ),
        )

    def test_source_drift_or_changed_evidence_refuses_dispatch(self):
        pending = self.queue()
        Path(pending["original"]["events"]).write_text("changed")
        with patch.object(runner, "run_role") as launch, self.assertRaises(support.Paused):
            runner.execute_report_repair(self.state, self.run, self.root)
        launch.assert_not_called()

    def test_no_retry_after_repair_limit(self):
        self.queue()["attempts"] = 2
        with patch.object(runner, "run_role") as launch, self.assertRaises(support.Paused) as err:
            runner.execute_report_repair(self.state, self.run, self.root)
        self.assertEqual("PAUSED_REPORT_REPAIR_LIMIT", err.exception.status)
        launch.assert_not_called()

    def test_explicit_execution_retry_archives_exhausted_repairs_and_rotates_session(self):
        pending = self.queue()
        pending["attempts"] = 2
        self.state.update(status="PAUSED_REPORT_REPAIR_LIMIT", next_stage="builder")
        self.state["sessions"]["builder"] = "failed-session"
        self.assertTrue(runner.prepare_exhausted_execution_report_retry(self.state, self.run))
        self.assertNotIn("pending_report_repair", self.state)
        self.assertNotIn("builder", self.state["sessions"])
        self.assertEqual(2, self.state["report_repair_archive"][-1]["repair"]["attempts"])
        self.assertEqual("failed-session", self.state["session_rotations"][-1]["old_session"])

    def test_explicit_execution_retry_accepts_rejected_final_repair(self):
        pending = self.queue()
        pending["attempts"] = 2
        self.state.update(status="PAUSED_INVALID_OUTPUT", next_stage="builder")
        self.assertTrue(runner.prepare_exhausted_execution_report_retry(self.state, self.run))
        self.assertNotIn("pending_report_repair", self.state)

    def test_unlaunchable_repair_admits_a_fresh_attempt_before_any_repair_is_spent(self):
        # Saved repair inputs over their limits never shrink, so the repair is spent although it never ran.
        before = copy.deepcopy(self.state)
        for stage, retry in (
            ("builder", runner.prepare_exhausted_execution_report_retry),
            ("finalize_plan", runner.prepare_planning_retry),
        ):
            with self.subTest(stage=stage):
                self.state = copy.deepcopy(before)
                self.state["settings"]["joint_planning"] = True
                self.state["next_stage"] = stage
                self.state["sessions"][stage] = "failed-session"
                pending = copy.deepcopy(self.queue(stage=stage))
                self.state["status"] = "PAUSED_REPORT_REPAIR_INPUT"
                self.assertTrue(retry(self.state, self.run))
                self.assertNotIn("pending_report_repair", self.state)
                archived = self.state["report_repair_archive"][-1]
                self.assertEqual((pending, 0), (archived["repair"], archived["repair"]["attempts"]))
                self.assertIn("cannot launch from its saved inputs", archived["reason"])
                self.assertTrue(all(Path(path).is_file() for path in pending["pins"]))
                self.assertEqual(stage, self.state["next_stage"])
                if stage == "builder":  # the session that wrote the rejected report is not resumed
                    self.assertNotIn("builder", self.state["sessions"])

    def test_terminal_reasoning_only_response_is_input_not_an_accepted_report(self):
        output = self.run / "empty-repair.json"
        events = self.run / "empty-repair.jsonl"
        events.write_text("\n".join(json.dumps(row) for row in [event("step_start"), terminal()]) + "\n")
        record = {
            "engine": "opencode",
            "events": str(events),
            "output": str(output),
            "report_only": True,
            "stage": "revise_plan_report_repair",
        }
        with self.assertRaises(support.Paused):
            runner.repair_report_source(record)
        source = runner.repair_report_source(record, allow_empty=True)
        self.assertTrue(source["empty_response"])
        self.assertEqual("", source["content"])
        with self.assertRaises(RuntimeError):
            runner.load_stage_report(record)

    def test_empty_repair_does_not_bypass_original_or_latest_pins(self):
        self.state["next_stage"] = "revise_plan"
        pending = self.queue(stage="revise_plan", report='{"summary": "retained",}')
        pending["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, self.FORMAT_ERROR, report="")
        for record in (pending["original"], pending["latest_rejected"]):
            path = Path(record["output"])
            original = path.read_bytes()
            try:
                path.write_text("tampered")
                self.assert_repair_blocked("PAUSED_STALE_VALIDATION")
            finally:
                path.write_bytes(original)

    def test_saved_empty_planning_repair_hold_keeps_its_remaining_attempt(self):
        self.state["settings"]["joint_planning"] = True
        self.state["next_stage"] = "revise_plan"
        pending = self.queue(stage="revise_plan", report='{"summary": "retained",}')
        pending["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, self.FORMAT_ERROR, report="")
        self.state["status"] = "PAUSED_REPORT_REPAIR_INPUT"
        before = copy.deepcopy(self.state)
        self.assertFalse(runner.prepare_planning_retry(self.state, self.run))
        self.assertEqual(before, self.state)
        data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertTrue(data["rejected_report"]["empty_response"])
        self.assertEqual('{"summary": "retained",}', data["original_report"]["content"])
        self.assertIn("parse_error", data["original_report"])
        self.assertEqual(2, self.state["pending_report_repair"]["attempts"])

    def empty_execution_repair(self, stage):
        """The live #2426 shape on an execution stage: one repair left, the first returned nothing."""
        self.state["next_stage"] = stage
        pending = self.queue(report='{"summary": "retained"}')
        pending["original"].update(stage=stage, role=stage)
        pending["attempts"] = 1
        with self.assertRaises(runner.ReportRepairQueued):
            self.reject_repair(6, self.FORMAT_ERROR, report="")
        return pending

    def test_empty_execution_repair_uses_original_within_existing_allowance(self):
        before = copy.deepcopy(self.state)
        for stage in ("builder", "tester"):
            with self.subTest(stage=stage):
                self.state = copy.deepcopy(before)
                self.empty_execution_repair(stage)
                data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
                self.assertTrue(data["rejected_report"]["empty_response"])
                self.assertEqual({"summary": "retained"}, data["original_report"]["content"])
                self.assertEqual(2, self.state["pending_report_repair"]["attempts"])

    def test_saved_empty_execution_repair_hold_keeps_its_remaining_attempt(self):
        self.empty_execution_repair("tester")
        self.state["status"] = "PAUSED_REPORT_REPAIR_INPUT"
        before = copy.deepcopy(self.state)
        self.assertFalse(runner.prepare_exhausted_execution_report_retry(self.state, self.run, self.root))
        self.assertEqual(before, self.state)
        data = json.loads(self.repair_request()["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertTrue(data["rejected_report"]["empty_response"])
        self.assertEqual(2, self.state["pending_report_repair"]["attempts"])

    def test_empty_execution_original_starts_a_fresh_attempt(self):
        self.state["next_stage"] = "builder"
        self.queue(report="")
        # Nothing remains to correct, so the runner discards the repair for a fresh attempt itself.
        self.assert_repair_restarted()

    def test_unlaunchable_repair_without_a_pending_repair_admits_nothing(self):
        self.state["settings"]["joint_planning"] = True
        for stage in ("builder", "finalize_plan"):
            with self.subTest(stage=stage):
                self.state.update(status="PAUSED_REPORT_REPAIR_INPUT", next_stage=stage)
                before = copy.deepcopy(self.state)
                self.assertFalse(runner.prepare_planning_retry(self.state, self.run))
                self.assertFalse(runner.prepare_exhausted_execution_report_retry(self.state, self.run))
                self.assertEqual(before, self.state)

    def test_unlaunchable_repair_still_stops_an_unchanged_repeated_execution_failure(self):
        pending = self.queue()
        for iteration in (6, 7):
            again = copy.deepcopy(pending["original"])
            again.pop("failure_attempt", None)
            again["iteration"] = iteration
            runner.failures.record(self.state, again, ValueError("Missing summary"), runner.now())
        self.state.update(status="PAUSED_REPORT_REPAIR_INPUT", next_stage="builder")
        expected = copy.deepcopy(pending)
        with self.assertRaises(support.Paused) as stopped:
            runner.prepare_exhausted_execution_report_retry(self.state, self.run, self.root)
        self.assertEqual("PAUSED_REPEATED_FAILURE", stopped.exception.status)
        # #1899: the hold reconciles the repair it leaves behind, so the retry it names is admissible.
        self.assertNotIn("pending_report_repair", self.state)
        self.assertEqual(expected, self.state["report_repair_archive"][-1]["repair"])

    def test_abandoned_sol_repair_retries_sol_instead_of_astra_review(self):
        pending = self.queue()
        pending["attempts"] = 2
        pending["original"].update(stage="tester", role="tester")
        abandoned = {
            "stage": "tester_report_repair",
            "role": "tester",
            "iteration": 5,
            "output": str(self.run / "iterations/005/tester_report_repair-01.json"),
            "abandoned": True,
        }
        self.state["stages"].append(abandoned)
        self.state["recovery_context"] = {"role": "tester", "attempt_id": runner.attempt_id(abandoned)}
        self.state.update(status="PAUSED_REPORT_REPAIR_LIMIT", next_stage="review_completion")
        self.assertTrue(runner.prepare_exhausted_execution_report_retry(self.state, self.run))
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotIn("pending_report_repair", self.state)

    def test_execution_retry_requires_an_exhausted_clean_execution_checkpoint(self):
        pending = self.queue()
        pending["attempts"] = 2
        self.state.update(status="PAUSED_REPORT_REPAIR_LIMIT", next_stage="plan_task")
        before = copy.deepcopy(self.state)
        self.assertFalse(runner.prepare_exhausted_execution_report_retry(self.state, self.run))
        self.assertEqual(before, self.state)
        self.state["next_stage"] = "builder"
        self.state["active_stage"] = {"stage": "builder"}
        before = copy.deepcopy(self.state)
        self.assertFalse(runner.prepare_exhausted_execution_report_retry(self.state, self.run))
        self.assertEqual(before, self.state)

    def test_goal_change_refuses_dispatch(self):
        self.queue()
        self.state["goal_contract"] = {"hash": "new-goal"}
        with patch.object(runner, "run_role") as launch, self.assertRaises(support.Paused):
            runner.execute_report_repair(self.state, self.run, self.root)
        launch.assert_not_called()

    def test_invalid_or_unbounded_repair_configuration_is_rejected(self):
        for value in (-1, 3, 6, 7, True, False, "2", 2.0, None):
            self.state["settings"]["report_repair"] = {"max_attempts": value}
            with self.subTest(value=value), self.assertRaises(ValueError):
                runner.repair_limit(self.state)

    def test_missing_repair_settings_do_not_enable_automatic_spend(self):
        self.state["settings"].pop("report_repair", None)
        self.assertEqual(0, runner.repair_limit(self.state))
        self.state["settings"]["report_repair"] = {}
        self.assertEqual(0, runner.repair_limit(self.state))
        for limit in (0, 1, 2):
            self.state["settings"]["report_repair"] = {"max_attempts": limit}
            self.assertEqual(limit, runner.repair_limit(self.state))

    def test_legacy_missing_event_citation_is_requeued_only_with_exact_pins(self):
        pending = self.queue()
        original = copy.deepcopy(pending["original"])
        self.state.pop("pending_report_repair")
        original.update(
            rejected=True, rejection_reason="Implementation evidence references a missing executed event: event:missing"
        )
        self.state["stages"] = [original]
        self.state.update(
            status="PAUSED_INVALID_OUTPUT", phase="PAUSED_OR_BLOCKED", stop_reason="legacy invalid evidence citation"
        )
        self.assertTrue(runner.recover_legacy_report_repair(self.state, self.run, self.root))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("REPORT_REPAIR", self.state["phase"])
        self.assertEqual(original["events"], self.state["pending_report_repair"]["original"]["events"])
        self.assertEqual(original["rejection_reason"], self.state["pending_report_repair"]["error"])

    def test_legacy_non_evidence_invalid_output_is_not_requeued(self):
        pending = self.queue()
        original = copy.deepcopy(pending["original"])
        self.state.pop("pending_report_repair")
        original.update(rejected=True, rejection_reason="Duplicate acceptance IDs")
        self.state["stages"] = [original]
        self.state.update(status="PAUSED_INVALID_OUTPUT", phase="PAUSED_OR_BLOCKED")
        self.assertFalse(runner.recover_legacy_report_repair(self.state, self.run, self.root))

    def test_resume_queued_checkpoint_retains_attempt_count(self):
        self.queue()["attempts"] = 1
        support.atomic_json(self.run / "state.json", self.state)
        resumed = support.read(self.run / "state.json")
        with patch.object(runner, "run_role", side_effect=RuntimeError("fixture stop")):
            with self.assertRaises(RuntimeError):
                runner.execute_report_repair(resumed, self.run, self.root)
        self.assertEqual(2, support.read(self.run / "state.json")["pending_report_repair"]["attempts"])

    def test_a_repair_the_launch_gate_refuses_for_an_unreachable_provider_is_not_charged(self):
        """The launch gate asks for help when the provider stopped answering (autocode_agent_context.
        ask_for_connection) before the repair starts; charging it would leave the answered run at its
        repair limit, the end without asking that the help request replaces (live run 2026-12-31)."""
        self.queue()
        refused = support.Paused("PAUSED_AGENT_ASSISTANCE", "AutoCode cannot reach the model provider gocode")
        with patch.object(runner, "run_role", side_effect=refused), self.assertRaises(support.Paused):
            runner.execute_report_repair(self.state, self.run, self.root)
        self.assertEqual(0, self.state["pending_report_repair"]["attempts"])
        self.assertEqual(0, support.read(self.run / "state.json")["pending_report_repair"]["attempts"])

    def test_missing_completion_never_qualifies_for_repair(self):
        pending = self.queue()
        state = copy.deepcopy(self.state)
        state.pop("pending_report_repair")
        record = copy.deepcopy(pending["original"])
        Path(record["events"]).write_text(json.dumps({"type": "error", "message": "quota"}))
        with self.assertRaises(support.Paused):
            runner.reject_completed_stage(state, self.run, record, ValueError("malformed"))
        self.assertNotIn("pending_report_repair", state)

    def test_report_request_is_readonly_and_uses_same_role_model(self):
        self.queue()
        runner.findings_ledger.record_decision(
            self.state,
            {
                "status": "REWORK",
                "findings": [
                    {"finding": "Tablet cards are too narrow", "severity": "high", "evidence": "astra-01.json"}
                ],
            },
            {"output": "astra-01.json"},
        )
        with patch.object(runner, "run_role", side_effect=RuntimeError("fixture stop")) as launch:
            with self.assertRaises(RuntimeError):
                runner.execute_report_repair(self.state, self.run, self.root)
        call = launch.call_args.kwargs
        self.assertFalse(call["allow_write"])
        self.assertTrue(call["report_only"])
        self.assertEqual("read-only", call["sandbox"])
        self.assertEqual("model-builder", call["model"])
        self.assertIn("Do not redo implementation", call["prompt"])
        self.assertIn("modify repository source", call["prompt"])
        self.assertNotIn("rerun tests, modify files", call["prompt"])
        self.assertIn("when it specifies a report file, write the JSON to that file", call["prompt"])
        self.assertIn("otherwise return it as the final response", call["prompt"])
        self.assertIn("Only the assigned report and reporting scratch directory", call["prompt"])
        handoff = json.loads(call["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual("task_planner", handoff["open_findings"][0]["source"])
        self.assertEqual(self.state["findings_ledger"][0]["id"], handoff["open_findings"][0]["id"])
        self.assertEqual(support.criteria_definition(self.state["acceptance_criteria"]), handoff["acceptance_criteria"])
        self.assertIn("exactly one JSON object", call["prompt"])
        self.assertIn("independently executed Validator tool event", call["prompt"])

    def test_a_repair_the_investigator_granted_carries_its_guidance(self):
        # The Investigator's retry of a rejected report repairs that report (autocode_stuck_job.apply), so the
        # repair request must say what the Investigator found, as a fresh request of the stage would.
        self.queue()
        self.state["stuck_investigation"] = {
            "identity": "builder:PAUSED_INVALID_OUTPUT",
            "stage": "builder",
            "status": "PAUSED_INVALID_OUTPUT",
            "diagnosis": "The report cites the check by its prose name.",
            "guidance": "Cite check:1 exactly; keep the prose in the summary.",
            "in_force": True,
            **stuck_job.recovery_binding.binding(self.state, "builder"),
        }
        with patch.object(runner, "run_role", side_effect=RuntimeError("fixture stop")) as launch:
            with self.assertRaises(RuntimeError):
                runner.execute_report_repair(self.state, self.run, self.root)
        instructions = launch.call_args.kwargs["prompt"].split("CURRENT HANDOFF DATA\n")[0]
        self.assertIn("INVESTIGATOR GUIDANCE", instructions)
        self.assertIn("Cite check:1 exactly; keep the prose in the summary.", instructions)

    def test_an_investigator_repair_repeats_where_its_probe_finds_the_cited_files(self):
        # Live run 2026-09-29: both repairs of a rejected probe guessed the cited file's path.
        self.queue(
            role="task_planner", stage="investigate_stuck", error=ValueError("diagnosed causes' probes did not exit 0")
        )
        self.state["next_stage"] = "investigate_stuck"
        with patch.object(runner, "run_role", side_effect=RuntimeError("fixture stop")) as launch:
            with self.assertRaises(RuntimeError):
                runner.execute_report_repair(self.state, self.run, self.root)
        self.assertIn(
            "each at run/<its file name>", launch.call_args.kwargs["prompt"].split("CURRENT HANDOFF DATA\n")[0]
        )
        self.assertEqual("", runner.jobs.repair_rules("builder"))

    def test_a_probing_job_repair_keeps_its_own_rules_and_the_probe_definition(self):
        # Live run 2026-10-21: a job's repair wrote "probe": "event:prt_…" because the repair prompt
        # carries the report schema, where a probe is only a string, and no stage prompt to define it (#1769).
        rules = runner.jobs.repair_rules("check_design")
        self.assertIn("A probe is a shell command run from the repository root", rules)
        self.assertIn("is not a citation", rules)
        # A build-pipeline stage keeps none.
        self.assertEqual("", runner.jobs.repair_rules("builder"))

    def test_a_probing_job_repair_is_told_its_probe_must_fail_on_a_counterexample(self):
        # Live run 20261021-001305-chat-25ca74: the second repair's probe was `python3 -c 'assert 2 + 2 == 4'`,
        # which the runner accepted; a repair that is now refused for it must be told why (#1769).
        rules = runner.jobs.repair_rules("check_design")
        self.assertIn("A probed row also needs counterexample", rules)
        self.assertIn("read from the source, not run", rules)

    def test_a_validator_pass_without_checks_gets_a_report_repair(self):
        # Live run 2026-09-29: the Validator ran its check but returned "checks": [], and the run paused.
        with self.assertRaisesRegex(ValueError, "lacks successful executed checks"):
            runner.autopilot.apply_review_result(
                runner,
                self.state,
                "tester",
                {"verdict": "PASS", "checks": [], "criterion_results": [], "evidence_refs": []},
                {"events": str(self.run / "none.jsonl"), "source_revision": "r", "output": "sol-01.json"},
                self.root,
                self.run,
            )

    def test_a_pass_citing_a_failed_check_is_not_sent_to_report_repair(self):
        # Live run 2026-10-21: check 4 was a negative assertion whose shell command exited 1
        # while the assertion held; two report-only repairs could not change that exit code (#1852).
        events = self.run / "failed-events.jsonl"
        command = "sh -c 'for f in package.json; do [ -e \"$f\" ] && exit 1; done'"
        events.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"id": "prt_9", "type": "command_execution", "command": command, "exit_code": 1},
                }
            )
            + "\n"
        )
        with self.assertRaises(runner.report_repair_queue.ExecutionEvidenceRequired) as raised:
            runner.autopilot.apply_review_result(
                runner,
                self.state,
                "tester",
                {
                    "verdict": "PASS",
                    "checks": [{"command": command, "exit_code": 1, "evidence_ref": "event:prt_9"}],
                    "criterion_results": [{"id": "C1", "status": "PASS", "evidence_refs": ["check:1"]}],
                },
                {"events": str(events), "source_revision": "r", "output": "sol-01.json"},
                self.root,
                self.run,
            )
        self.assertIn("check 1 (exit 1)", str(raised.exception))
        self.assertIn("every listed check to exit 0", str(raised.exception))

    def test_an_uncited_failed_exploratory_check_stays_repairable_but_names_the_rule(self):
        events = self.run / "exploratory-events.jsonl"
        events.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "prt_7",
                        "type": "command_execution",
                        "command": "grep -q unexpected package.json",
                        "exit_code": 1,
                    },
                }
            )
            + "\n"
        )
        with self.assertRaises(ValueError) as raised:
            runner.autopilot.apply_review_result(
                runner,
                self.state,
                "tester",
                {
                    "verdict": "PASS",
                    "checks": [
                        {"command": "grep -q unexpected package.json", "exit_code": 1, "evidence_ref": "event:prt_7"}
                    ],
                    "criterion_results": [{"id": "C1", "status": "PASS", "evidence_refs": []}],
                },
                {"events": str(events), "source_revision": "r", "output": "sol-01.json"},
                self.root,
                self.run,
            )
        self.assertNotIsInstance(raised.exception, runner.report_repair_queue.ExecutionEvidenceRequired)
        self.assertIn("every listed check must exit 0", str(raised.exception))

    def test_an_execution_evidence_error_is_not_queued_for_report_repair(self):
        self.state["settings"]["report_repair"] = {"max_attempts": 2}
        record = self.stage_record()
        with self.assertRaises(runner.support.Paused) as paused:
            runner.reject_completed_stage(
                self.state,
                self.run,
                record,
                runner.report_repair_queue.ExecutionEvidenceRequired("cites failed check 1 (exit 1)"),
            )
        self.assertEqual("PAUSED_INVALID_OUTPUT", paused.exception.status)
        self.assertNotIn("pending_report_repair", self.state)

    def test_a_criterion_citing_something_the_runner_did_not_verify_gets_a_report_repair(self):
        # A PASS row whose evidence is prose proves nothing the runner replayed (#1070).
        events = self.run / "events.jsonl"
        events.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "prt_1",
                        "type": "command_execution",
                        "command": "python -m unittest",
                        "exit_code": 0,
                    },
                }
            )
            + "\n"
        )
        with self.assertRaisesRegex(ValueError, "Criterion AC1 cites evidence the runner did not verify"):
            runner.autopilot.apply_review_result(
                runner,
                self.state,
                "tester",
                {
                    "verdict": "PASS",
                    "checks": [{"command": "python -m unittest", "exit_code": 0, "evidence_ref": "event:prt_1"}],
                    "criterion_results": [
                        {"id": "AC1", "status": "PASS", "evidence_refs": ["the output looked correct"]}
                    ],
                },
                {"events": str(events), "source_revision": "r", "output": "sol-01.json"},
                self.root,
                self.run,
            )

    def test_repair_handoff_contains_exact_original_command_receipts(self):
        pending = self.queue()
        event = {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "id": "item_7",
                "command": "/bin/zsh -lc \"printf 'quoted'\"",
                "exit_code": 2,
            },
        }
        Path(pending["original"]["events"]).write_text(json.dumps(event))
        pending["pins"][pending["original"]["events"]] = support.file_hash(Path(pending["original"]["events"]))
        with patch.object(runner, "run_role", side_effect=RuntimeError("fixture stop")) as launch:
            with self.assertRaisesRegex(RuntimeError, "fixture stop"):
                runner.execute_report_repair(self.state, self.run, self.root)
        data = json.loads(launch.call_args.kwargs["prompt"].split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(
            [{"command": event["item"]["command"], "exit_code": 2, "evidence_ref": "event:item_7"}],
            data["original_executed_checks"],
        )
        self.assertIn("contract_hash", data["report_identity"])

    # Superseded: the rejected_report repair flow replaced the original_report
    # extraction path; the no-replay and tampering invariants live in
    # test_terminal_error_is_durably_queued_without_replaying_implementation and the
    # tampering tests.

    def test_repair_does_not_replace_unparseable_events_with_saved_report(self):
        pending = self.queue()
        original = pending["original"]
        original["engine"] = "opencode"
        Path(original["output"]).write_text(json.dumps({"verdict": "PASS"}))
        extracted = runner.original_report_for_repair(original)
        self.assertIsNone(extracted["report"])
        self.assertTrue(extracted["extraction_error"])

    def test_accept_uses_original_evidence_and_does_not_double_count_original(self):
        pending = self.queue()
        pending["attempts"] = 1
        original_events = pending["original"]["events"]
        output = self.run / "repair-output.json"
        output.write_text("{}")
        repair = {"stage": "builder_report_repair", "events": "repair-events", "output": str(output)}

        def apply(state, stage, value, record, workspace, run):
            self.assertEqual(original_events, record["events"])
            state["stages"].append(record)
            state["history"].append(record)
            state["next_stage"] = "tester"

        with patch.object(runner, "apply_result", side_effect=apply):
            runner.accept_repaired_report(self.state, self.run, self.root, {}, repair)
        self.assertEqual(2, len(self.state["stages"]))
        self.assertEqual("builder_report_repair", self.state["stages"][-1]["stage"])
        self.assertNotIn("pending_report_repair", self.state)

    def test_acceptance_restores_rewritten_history_and_keeps_the_repair_fix(self):
        # A repair that rewrites history must not be thrown away: acceptance restores the
        # history and keeps the repair's own edits (2026-10-05 live cases).
        history = {
            "commands_run": ["failed-test"],
            "results": ["exit=1"],
            "changed_files": ["x.py"],
            "remaining_risks": ["not verified"],
            "untested_behavior": [],
            "addressed_requirements": ["R1"],
            "deferred_backlog": [],
            "user_request": {"kind": "permission", "decision_needed": "Allow?"},
        }
        pending = self.queue(report=json.dumps(history))
        pending["attempts"] = 1
        original_value = json.loads(Path(pending["original"]["output"]).read_text())
        output = self.run / "repair-output.json"
        repaired = {**original_value, "results": ["PASS"], "remaining_risks": [], "summary": "Fixed evidence ref"}
        output.write_text(json.dumps(repaired))
        repair = {"stage": "builder_report_repair", "events": "repair-events", "output": str(output)}
        applied = {}

        def apply(state, stage, value, record, workspace, run):
            applied.update(value)
            state["stages"].append(record)
            state["history"].append(record)

        with patch.object(runner, "apply_result", side_effect=apply):
            runner.accept_repaired_report(self.state, self.run, self.root, repaired, repair)
        self.assertEqual(original_value["results"], applied["results"])
        self.assertEqual(original_value["commands_run"], applied["commands_run"])
        self.assertEqual(original_value["user_request"], applied["user_request"])
        self.assertEqual("Fixed evidence ref", applied["summary"])
        self.assertEqual(json.loads(output.read_text())["results"], original_value["results"])

    def test_rejected_repair_updates_owner_before_outer_pause_save(self):
        pending = self.queue()
        pending["attempts"] = 2
        self.state["settings"].update(engine="opencode")
        self.state["settings"]["roles"]["builder"].update(
            engine="opencode", provider=None, model="openai/gpt-6-sol", reasoning_effort="medium"
        )
        repair = copy.deepcopy(pending["original"])
        repair.update(stage="builder_report_repair", report_only=True)
        self.state["active_stage"] = repair
        with patch.object(runner, "apply_result", side_effect=ValueError("invalid repaired report")):
            with self.assertRaises(support.Paused):
                runner.accept_repaired_report(self.state, self.run, self.root, {}, repair)
        # main() saves this owner again when handling the pause exception.
        support.atomic_json(self.run / "state.json", self.state)
        saved = support.read(self.run / "state.json")
        self.assertNotIn("active_stage", saved)
        self.assertEqual("invalid repaired report", saved["pending_report_repair"]["error"])
        self.assertTrue(saved["stages"][-1]["rejected"])
        self.assertEqual("PAUSED_INVALID_OUTPUT", saved["status"])
        self.assertEqual("GPT-6 Sol High", saved["reasoning_escalations"][-1]["selected"]["profile"])
        self.assertNotIn("builder", saved["sessions"])

    def test_a_rejected_task_plan_leaves_the_astra_route_where_it_was(self):
        """The per-task Planner (plan_task) runs on the astra route, which no longer climbs GPT-6 Astra
        (#1345): a task plan rejected once report repair is spent pauses on the route it had."""
        self.state["settings"].update(engine="opencode", report_repair={"max_attempts": 0})
        self.state["settings"]["roles"]["task_planner"].update(
            engine="opencode", provider=None, model="openai/gpt-6-astra", reasoning_effort="high"
        )
        record = self.stage_record(stage="plan_task", role="task_planner")
        with self.assertRaises(support.Paused) as paused:
            runner.reject_completed_stage(self.state, self.run, record, ValueError("Missing task id"))
        self.assertEqual("PAUSED_INVALID_OUTPUT", paused.exception.status)
        astra = self.state["settings"]["roles"]["task_planner"]
        self.assertEqual(("openai/gpt-6-astra", "high"), (astra["model"], astra["reasoning_effort"]))
        self.assertEqual([], self.state.get("reasoning_escalations", []))
        self.assertEqual("a-session", self.state["sessions"]["task_planner"])

    def test_rejected_active_is_not_reconciled_again(self):
        self.state["active_stage"] = {"rejected": True}
        with patch.object(runner, "load_stage_report") as load, self.assertRaises(support.Paused):
            runner.reconcile_active(self.state, self.run, self.root)
        load.assert_not_called()

    def test_retry_does_not_clear_uncertain_or_implementation_attempt(self):
        for stage, active in [
            ("builder", None),
            ("draft_plan", {"rejected": True, "exit_code": 0, "timed_out": True}),
            ("draft_plan", {"exit_code": 0}),
        ]:
            self.state.update(status="PAUSED_INVALID_OUTPUT", next_stage=stage, active_stage=active)
            before = copy.deepcopy(self.state)
            self.assertFalse(runner.prepare_planning_retry(self.state, self.run))
            self.assertEqual(before, self.state)

    def test_uncertain_completion_and_disabled_recovery_do_not_queue(self):
        for override in ({"exit_code": 1}, {"timed_out": True}, {"source_revision": None}):
            with self.subTest(override=override), self.assertRaises(support.Paused):
                self.queue(**override)
            self.assertNotIn("pending_report_repair", self.state)

    def test_t1_self_written_pin_is_refreshed_before_retry(self):
        # Issue #968 live shape: the repair's job rewrote its own pinned report
        # file, so the pre-repair pin deadlocked every retry as stale. The
        # accepted repair must re-pin its self-written paths before validation.
        self.state["next_stage"] = "builder"
        pending = self.queue(report='{"summary":"original draft"}')
        pending["attempts"] = 1
        original = pending["original"]
        before = copy.deepcopy(pending["pins"])
        repair = copy.deepcopy(original)
        repair.update(stage="builder_report_repair", original_stage="builder", report_only=True, exit_code=0)
        Path(repair["output"]).write_text('{"summary":"repaired draft"}')  # the repair's self-write
        hold = runner.result_application.receipts.OwnershipUncertain
        with patch.object(runner, "apply_result", side_effect=hold("fixture ownership hold")):
            with self.assertRaises(hold):
                runner.accept_repaired_report(self.state, self.run, self.root, {"summary": "repaired draft"}, repair)
        # The self-written output pin holds the post-repair hash ...
        self.assertEqual(support.file_hash(Path(original["output"])), pending["pins"][original["output"]])
        # ... while the repair's untouched event/schema pins are not rewritten.
        self.assertEqual(before[original["events"]], pending["pins"][original["events"]])
        self.assertEqual(before[original["schema"]], pending["pins"][original["schema"]])
        # The retry dispatches run_role once instead of pausing on its own rewrite.
        self.repair_request()

    def test_t2_external_change_to_unwritten_pin_still_blocks(self):
        # A pin the repair did not write keeps guarding external changes (#968).
        self.state["next_stage"] = "builder"
        pending = self.queue(report='{"summary":"original draft"}')
        pending["attempts"] = 1
        original = pending["original"]
        repair = {
            "role": original["role"],
            "stage": "builder_report_repair",
            "original_stage": "builder",
            "report_only": True,
            "iteration": original["iteration"],
            "exit_code": 0,
            "source_revision": original["source_revision"],
            "schema": original["schema"],
            "output": str(self.run / "repair-output.json"),
            "events": str(self.run / "repair-events.jsonl"),
            "before_ref": str(self.run / "repair.before.json"),
            "after_ref": str(self.run / "repair.after.json"),
        }
        Path(repair["output"]).write_text('{"summary":"repaired draft"}')
        Path(original["events"]).write_text('{"type":"tampered"}')  # external change to an unwritten pin
        with patch.object(runner, "apply_result") as applied, self.assertRaises(support.Paused) as stopped:
            runner.accept_repaired_report(self.state, self.run, self.root, {"summary": "repaired draft"}, repair)
        self.assertEqual("PAUSED_STALE_VALIDATION", stopped.exception.status)
        applied.assert_not_called()

    def test_ac5_report_schema_is_not_refreshed(self):
        # AC5: the schema is the repair's input, never one of its writes, so its
        # pin is never refreshed — a changed schema must still block acceptance
        # even when the repair record carries the same pinned path.
        self.state["next_stage"] = "builder"
        pending = self.queue(report='{"summary":"original draft"}')
        pending["attempts"] = 1
        original = pending["original"]
        before = copy.deepcopy(pending["pins"])
        repair = copy.deepcopy(original)
        repair.update(stage="builder_report_repair", original_stage="builder", report_only=True, exit_code=0)
        Path(repair["output"]).write_text('{"summary":"repaired draft"}')
        Path(repair["schema"]).write_text('{"type":"object","required":["invented-field"]}')
        with patch.object(runner, "apply_result") as applied, self.assertRaises(support.Paused) as stopped:
            runner.accept_repaired_report(self.state, self.run, self.root, {"summary": "repaired draft"}, repair)
        self.assertEqual("PAUSED_STALE_VALIDATION", stopped.exception.status)
        applied.assert_not_called()
        self.assertEqual(before[original["schema"]], pending["pins"][original["schema"]])
        self.assertNotEqual(support.file_hash(Path(original["schema"])), pending["pins"][original["schema"]])

    def test_ac6_missing_written_pin_leaves_all_pins_unchanged(self):
        # AC6: a claimed-written pinned file missing from disk fails closed
        # before any pin mutation — in memory and in the saved state alike.
        self.state["next_stage"] = "builder"
        pending = self.queue(report='{"summary":"original draft"}')
        pending["attempts"] = 1
        original = pending["original"]
        before = copy.deepcopy(pending["pins"])
        repair = copy.deepcopy(original)
        repair.update(stage="builder_report_repair", original_stage="builder", report_only=True, exit_code=0)
        Path(repair["output"]).write_text('{"summary":"repaired draft"}')
        Path(repair["events"]).unlink()
        with patch.object(runner, "apply_result") as applied, self.assertRaises(support.Paused) as stopped:
            runner.accept_repaired_report(self.state, self.run, self.root, {"summary": "repaired draft"}, repair)
        self.assertEqual("PAUSED_STALE_VALIDATION", stopped.exception.status)
        applied.assert_not_called()
        self.assertEqual(before, pending["pins"])
        self.assertEqual(before, support.read(self.run / "state.json")["pending_report_repair"]["pins"])


class RepairSubprocessTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def timeout_provider(self, mode="first", stage="draft_plan"):
        provider = self.root / "fixture-bin/codex"
        real = provider.with_name("real_codex.py")
        provider.rename(real)
        provider.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys, time
from pathlib import Path
if sys.argv[1:] == ['login', 'status']:
    raise SystemExit(subprocess.call([sys.executable, {str(real)!r}, *sys.argv[1:]]))
prompt = sys.stdin.read()
data = json.loads(prompt.split('CURRENT HANDOFF DATA\\n', 1)[1])
output = Path(sys.argv[sys.argv.index('-o') + 1])
if data.get('report_repair') and ({mode!r} == 'all' or output.stem.endswith('-01')):
    if {mode!r} == 'pause':
        Path(data['state_file']).with_name('pause-requested').touch()
    if {mode!r} == 'changed':
        Path('unexpected.txt').write_text('changed source')
    print(json.dumps({{'type': 'thread.started', 'thread_id': 'timeout-fixture'}}), flush=True)
    if {mode!r} == 'changed':
        raise SystemExit(0)
    time.sleep(30)
raise SystemExit(subprocess.run([sys.executable, {str(real)!r}, *sys.argv[1:]], input=prompt, text=True).returncode)
""")
        provider.chmod(0o755)
        self.env.update(AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_REPORT_REPAIR_STAGE=stage)

    # Superseded: the rejected_report repair flow replaced the original_report
    # extraction path; the no-replay and tampering invariants live in
    # test_terminal_error_is_durably_queued_without_replaying_implementation and the
    # tampering tests.

    # Superseded: the rejected_report repair flow replaced the original_report
    # extraction path; the no-replay and tampering invariants live in
    # test_terminal_error_is_durably_queued_without_replaying_implementation and the
    # tampering tests.

    def test_cli_changed_source_stays_actionless_without_replaying_repair(self):
        self.timeout_provider("changed")
        # Advance the actual monitor clock only for the completed report repair.
        # A two-second limit on every stage can time out discovery first when
        # subprocess coverage or a busy runner slows provider startup.
        wrapper = self.root / "repair-timeout.py"
        wrapper.write_text(
            "import sys, runpy\n"
            f"sys.path.insert(0, {str(test_subprocess.TOOLS)!r})\n"
            "import autocode_process as processes\n"
            "wait = processes.wait_for_stage\n"
            "def deadline(child, seconds, checkpoint, *, activity=None, **kwargs):\n"
            "    code, timed_out = wait(child, seconds, checkpoint, activity=activity, **kwargs)\n"
            "    if activity is None or 'report-repair' not in activity.path.name:\n"
            "        return code, timed_out\n"
            "    assert not timed_out and child.poll() is not None\n"
            "    later = activity.clock() + activity.idle_limit + 1\n"
            "    activity.clock = lambda: later\n"
            "    activity.timeout = activity.expired()\n"
            "    assert activity.timeout is not None\n"
            "    return code, True\n"
            "processes.wait_for_stage = deadline\n"
            f"sys.argv[0] = {str(test_subprocess.TOOLS / 'autocode.py')!r}\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        self.entry = [sys.executable, str(wrapper)]
        self.launch(["Build greeting", "--no-chat"], 2)
        run, state = self.saved()
        assert_operational_block(self, state, "PAUSED_RESOLVER_OPERATIONAL")
        self.assertEqual(1, state["pending_report_repair"]["attempts"])
        self.assertTrue(state["active_stage"]["timed_out"])
        self.assertEqual("changed source", (self.project / "unexpected.txt").read_text())
        probe = self.root / "unexpected-repair-replay.jsonl"
        self.env["AUTOCODE_REGISTRY_LAUNCH_PROBE"] = str(probe)
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 2)
        after = self.saved()[1]
        assert_operational_block(self, after, "PAUSED_RESOLVER_OPERATIONAL")
        self.assertFalse(probe.exists(), "changed source cannot authorize another repair attempt")
        for key in ("settings", "pending_report_repair", "active_stage"):
            self.assertEqual(state[key], after[key], key)
        self.assertEqual("changed source", (self.project / "unexpected.txt").read_text())

    # Superseded: the rejected_report repair flow replaced the original_report
    # extraction path; the no-replay and tampering invariants live in
    # test_terminal_error_is_durably_queued_without_replaying_implementation and the
    # tampering tests.

    def test_explicit_retry_replaces_legacy_rejected_planning_attempt(self):
        self.launch(["Build greeting", "--no-chat"], 2)
        run, state = self.saved()
        original = copy.deepcopy(state["stages"][-1])
        old_output = Path(original["output"])
        value = json.loads(old_output.read_text())
        value["contract"]["accepted_assumptions"].append(
            {"text": "Correction in conversation", "basis": "user_feedback", "answer_id": "invented-conversation-id"}
        )
        old_output.write_text(json.dumps(value))
        active = copy.deepcopy(original)
        active.update(
            stage="draft_plan_report_repair",
            report_only=True,
            rejected=True,
            rejection_reason="A feedback-based decision needs an actual saved feedback event",
        )
        state.update(status="PAUSED_INVALID_OUTPUT", next_stage="draft_plan", pending_questions=[], active_stage=active)
        state["pending_report_repair"] = {
            "original": original,
            "attempts": 2,
            "contract_hash": state["goal_contract"]["hash"],
            "pins": {},
        }
        support.atomic_json(run / "state.json", state)
        # Merely opening/continuing without explicit retry cannot replay it.
        self.launch(["--run-dir", str(run), "--no-chat"], 2)
        _, opened = self.saved()
        self.assertEqual(1, len(opened["stages"]), (opened["status"], [r["stage"] for r in opened["stages"]]))
        self.launch(["--run-dir", str(run), "--no-chat", "--resume-paused"], 2)
        _, saved = self.saved()
        self.assertEqual("WAITING_FOR_USER", saved["status"])
        self.assertNotIn("active_stage", saved)
        self.assertNotIn("pending_report_repair", saved)
        self.assertNotEqual(str(old_output), saved["stages"][-1]["output"])
        self.assertIn("invented-conversation-id", old_output.read_text())
        self.assertEqual(2, saved["report_repair_archive"][-1]["repair"]["attempts"])

    def test_completed_implementation_is_not_replayed_to_fix_report(self):
        self.env.update(AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_REPORT_REPAIR_STAGE="builder")
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        _, state = self.saved()
        self.assertEqual("COMPLETE", state["phase"])
        self.assertEqual(1, sum(r["stage"] == "builder" for r in state["stages"]))
        repairs = [r for r in state["stages"] if r["stage"] == "builder_report_repair"]
        self.assertEqual(1, len(repairs))
        self.assertIn("read-only", repairs[0]["command"])
        self.assertEqual("shell_tool", repairs[0]["command"][repairs[0]["command"].index("--disable") + 1])
        self.assertIn("resume", repairs[0]["command"])
        self.assertEqual("resumed", repairs[0]["repair_session_mode"])
        self.assertNotIn("repair_fresh_reason", repairs[0])
        self.assertEqual(1, len(state["report_repair_history"]))

    def test_planning_report_repair_does_not_restart_discovery_or_approve_goal(self):
        self.env.update(AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_REPORT_REPAIR_STAGE="draft_plan")
        self.launch(["Build greeting", "--no-chat"], 2)
        _, state = self.saved()
        self.assertEqual("WAITING_FOR_USER", state["status"])
        self.assertEqual(
            ["draft_plan", "draft_plan_report_repair"],
            [r["stage"] for r in state["stages"]],
        )
        self.assertNotEqual("approved", state["goal_contract"]["approval_status"])


class ReceiptRepairPublicCliTests(unittest.TestCase):
    """Authored public CLI regressions; only the provider is substituted.

    The real capture command executes the greeting tests. Assertions use public
    TaskRun status and owned provider observations, never private run state.
    These cases drive report repair through the public CLI.
    """

    setUp = test_subprocess.SubprocessFlow.setUp

    PROVIDER_SOURCE = textwrap.dedent(r"""
        import argparse
        import hashlib
        import json
        import os
        import shlex
        import subprocess
        import sys
        import uuid
        from pathlib import Path

        parser = argparse.ArgumentParser()
        parser.add_argument('--report', type=Path, required=True)
        parser.add_argument('--schema', type=Path, required=True)
        parser.add_argument('--runtime', type=Path, required=True)
        parser.add_argument('--base-fixture', type=Path, required=True)
        parser.add_argument('--probe', type=Path, required=True)
        parser.add_argument('--fault', required=True)
        parser.add_argument('--sandbox', required=True)
        args = parser.parse_args()
        prompt = sys.stdin.read()
        data = json.loads(prompt.split('CURRENT HANDOFF DATA\n', 1)[1])
        repairing = bool(data.get('report_repair'))
        stage = data.get('stage') or data.get('original', {}).get('stage') or ''
        if repairing:
            stage = data['original']['stage']

        def digest(path):
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()

        def observe(kind, **values):
            with args.probe.open('a') as handle:
                handle.write(json.dumps({'kind': kind, 'stage': stage, 'repairing': repairing, **values}) + '\n')

        def replace_event_refs(value, reference):
            if isinstance(value, dict):
                return {key: replace_event_refs(item, reference) for key, item in value.items()}
            if isinstance(value, list):
                return [replace_event_refs(item, reference) for item in value]
            return reference if value == 'event:check' else value

        def delegated_report():
            # Existing handwritten fixture supplies schema-valid plans/reports.
            # Its greeting implementation is exercised by capture below.
            result = subprocess.run(
                [sys.executable, str(args.base_fixture), 'exec', '-', '--json', '-o', str(args.report),
                 '--output-schema', str(args.schema)],
                input=prompt, text=True, capture_output=True, check=True,
            )
            return json.loads(args.report.read_text()), result.stdout

        def capture(*, fault=None):
            assert data.get('capture_command'), 'The public handoff must supply capture_command'
            environment = dict(os.environ)
            assert environment.get('AUTOCODE_CAPTURE_CONTEXT'), 'Expected a report-file capture attempt binding'
            if fault == 'wrong_attempt':
                # Produce a genuine capture receipt bound to a different attempt;
                # do not construct or overwrite a receipt file by hand.
                environment['AUTOCODE_CAPTURE_CONTEXT'] = json.dumps({
                    'attempt': 'different-synthetic-attempt', 'nonce': 'different-synthetic-nonce',
                    'source_revision': 'different-synthetic-source',
                })
            reference = '.autocode/evidence/receipt-repair-' + uuid.uuid4().hex + '.json'
            command = [sys.executable, '-m', 'unittest', '-v', 'test_greet.py']
            if not Path('test_greet.py').is_file():
                command = [sys.executable, '-c', 'print("synthetic planning observation")']
            result = subprocess.run(
                [*shlex.split(data['capture_command']), '--output', reference, '--', *command],
                env=environment, text=True, capture_output=True, check=True,
            )
            receipt_path = Path(reference).resolve()
            receipt = json.loads(receipt_path.read_text())
            assert receipt['command'] == command
            assert type(receipt['exit_code']) is int and receipt['exit_code'] == result.returncode == 0
            assert digest(receipt['full_output']) == receipt['full_output_sha256']
            observe('capture', reference=reference, receipt_path=str(receipt_path),
                    receipt_sha256=digest(receipt_path), output_path=receipt['full_output'],
                    output_sha256=receipt['full_output_sha256'])
            if fault == 'changed_output':
                # A deliberate owned-evidence fault, after the real capture.
                with Path(receipt['full_output']).open('ab') as handle:
                    handle.write(b'changed synthetic output\n')
            return reference, receipt

        observe('provider', sandbox=args.sandbox)
        if stage == 'tester' and repairing:
            assert args.sandbox == 'read-only', 'Repair must keep the existing read-only route'
            run_dir = Path(data['state_file']).parent  # A public handoff path, never read state.json.
            status = subprocess.run(
                [sys.executable, str(args.runtime), '--workspace', str(Path.cwd()),
                 '--run-dir', str(run_dir), '--status'],
                text=True, capture_output=True, check=True,
            )
            view = json.loads(status.stdout)['view']
            assert view['phase'] == 'REPORT_REPAIR' and view['done'] is False
            context = data.get('command_receipt_repair_context')
            trusted = context.get('authenticated_receipt') if isinstance(context, dict) else None
            if args.fault in ('wrong_attempt', 'changed_output'):
                assert context is None, 'Unauthenticated evidence must preserve the legacy handoff'
                assert trusted is None, 'Unauthenticated receipt must not be published as command authority'
                observe('repair', authenticated=False, context_present=context is not None,
                        public_phase=view['phase'], public_done=view['done'], sandbox=args.sandbox)
                args.report.write_text(Path(data['rejected_report']['path']).read_text())
                print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}}), flush=True)
            else:
                assert isinstance(context, dict), 'Receipt rejection must survive into the public provider handoff'
                assert context['category'] == 'COMMAND_RECEIPT_MISMATCH'
                assert isinstance(trusted, dict), 'The real captured receipt must be authenticated'
                assert trusted['authority'] == 'attempt_bound_capture'
                receipt_path = Path(trusted['receipt_path'])
                receipt = json.loads(receipt_path.read_text())
                output = trusted['full_output']
                assert digest(receipt_path) == trusted['receipt_sha256']
                assert digest(output['path']) == output['sha256'] == receipt['full_output_sha256']
                assert Path(output['path']).stat().st_size == output['bytes']
                assert trusted['argv'] == receipt['command']
                assert trusted['command'] == shlex.join(receipt['command'])
                assert type(trusted['exit_code']) is int and trusted['exit_code'] == receipt['exit_code'] == 0
                original = json.loads(Path(data['rejected_report']['path']).read_text())
                assert original['checks'][0]['evidence_ref'] == trusted['evidence_ref']
                if args.fault == 'wrong_command':
                    assert shlex.split(original['checks'][0]['command']) != trusted['argv']
                else:
                    assert original['checks'][0]['exit_code'] != trusted['exit_code']
                # Correct only the citation; never rerun the capture or invent checks.
                report = original
                report['checks'][0] = {key: trusted[key] for key in ('command', 'exit_code', 'evidence_ref')}
                args.report.write_text(json.dumps(report))
                observe('repair', authenticated=True, category=context['category'],
                        mismatch_fields=context['mismatch_fields'], public_phase=view['phase'],
                        public_done=view['done'], sandbox=args.sandbox,
                        receipt_path=str(receipt_path), receipt_sha256=trusted['receipt_sha256'],
                        output_path=output['path'], output_sha256=output['sha256'])
                print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}}), flush=True)
        else:
            report, provider_events = delegated_report()
            reference, receipt = capture(fault=args.fault if stage == 'tester' else None)
            report = replace_event_refs(report, reference)
            if report.get('commands_run'):
                report['commands_run'] = [shlex.join(receipt['command'])]
            if report.get('checks_run'):
                report['checks_run'] = [shlex.join(receipt['command'])]
            for check in report.get('checks', []):
                check.update(command=shlex.join(receipt['command']), exit_code=receipt['exit_code'], evidence_ref=reference)
            if stage == 'tester':
                assert len(report['checks']) == 1
                if args.fault == 'wrong_command':
                    report['checks'][0]['command'] = shlex.join([sys.executable, '-m', 'unittest', 'placeholder.py'])
                else:
                    report['checks'][0]['exit_code'] = 7
            args.report.write_text(json.dumps(report))
            # The provider's terminal event follows its real capture/report work.
            sys.stdout.write(provider_events)
            sys.stdout.flush()
    """)

    def start_receipt_fixture(self, fault):
        source = Path(__file__).resolve().parents[1] / "tools"
        provider = self.root / "receipt-provider.py"
        provider.write_text(self.PROVIDER_SOURCE)
        self.probe = self.root / "receipt-observations.jsonl"
        config_root = self.root / "receipt-config"
        config = config_root / "autocode/providers/receipt_repair_fixture.toml"
        config.parent.mkdir(parents=True)
        command = [
            sys.executable,
            str(provider),
            "--report",
            "{report}",
            "--schema",
            "{schema}",
            "--runtime",
            str(source / "autocode.py"),
            "--base-fixture",
            str(source / "live_fixture_provider.py"),
            "--probe",
            str(self.probe),
            "--fault",
            fault,
            "--sandbox",
            "{sandbox}",
        ]
        roles = ("task_planner", "builder", "tester", "completion", "planner", "plan_reviewer")
        config.write_text(
            'name = "receipt_repair_fixture"\noutput = '
            + json.dumps(getattr(self, "PROVIDER_OUTPUT", "report_file"))
            + '\nprompt = "stdin"\n'
            + (
                'resume = ["--session", "{session}"]\n'
                if getattr(self, "PROVIDER_OUTPUT", "report_file") == "opencode_events"
                else ""
            )
            + "command = "
            + json.dumps(command)
            + "\n"
            + "models = "
            + json.dumps(["fixture/" + role for role in roles])
            + "\n[roles]\n"
            + "\n".join(role + ' = { model = "fixture/' + role + '", effort = "medium" }' for role in roles)
            + "\n"
        )
        from .test_taskrun import BRIEF

        options = ("--provider", "receipt_repair_fixture", "--joint-planning", "--evidence-provenance", "fake")
        env = {**self.env, "XDG_CONFIG_HOME": str(config_root)}
        run = TaskRun.start(
            self.project, BRIEF, command=self.entry, options=options, env=env, timeout=300, cwd=self.root
        )
        view = run.status()
        self.assertEqual("approve_plan", view["needs"]["kind"], view)
        run.approve_plan(view["needs"]["token"])
        return run

    def observations(self):
        return [json.loads(line) for line in self.probe.read_text().splitlines() if line]

    def test_wrong_command_repairs_and_completes_through_public_cli(self):
        self.assert_repaired("wrong_command", "command_arguments")

    def test_wrong_exit_repairs_and_completes_through_public_cli(self):
        self.assert_repaired("wrong_exit", "exit_code")

    def assert_repaired(self, fault, mismatch):
        run = self.start_receipt_fixture(fault)
        view = run.advance_until_input()
        self.assertEqual("TASK_COMPLETE", view["status"], view)
        self.assertTrue(view["done"], view)
        self.assertEqual(1, view["efficiency"]["by_category"]["report_repair"]["attempts"])
        rows = self.observations()
        providers = [row for row in rows if row["kind"] == "provider"]
        self.assertEqual(1, sum(row["stage"] == "builder" and not row["repairing"] for row in providers))
        self.assertEqual(1, sum(row["stage"] == "tester" and not row["repairing"] for row in providers))
        (repair,) = [row for row in rows if row["kind"] == "repair" and row["stage"] == "tester"]
        self.assertTrue(repair["authenticated"])
        self.assertEqual([mismatch], repair["mismatch_fields"])
        self.assertEqual(
            ("REPORT_REPAIR", False, "read-only"), (repair["public_phase"], repair["public_done"], repair["sandbox"])
        )
        (capture,) = [row for row in rows if row["kind"] == "capture" and row["stage"] == "tester"]
        self.assertFalse(capture["repairing"], "Report repair may not execute another check")
        for field, digest_field in (("receipt_path", "receipt_sha256"), ("output_path", "output_sha256")):
            self.assertEqual(capture[digest_field], repair[digest_field])
            self.assertEqual(capture[digest_field], hashlib.sha256(Path(capture[field]).read_bytes()).hexdigest())

    def test_foreign_attempt_never_publishes_receipt_authority(self):
        run = self.start_receipt_fixture("wrong_attempt")
        self.assert_no_authority(run)

    def test_changed_output_never_publishes_receipt_authority(self):
        run = self.start_receipt_fixture("changed_output")
        self.assert_no_authority(run)

    def assert_no_authority(self, run):
        view = run.advance_until_input()
        self.assertFalse(view["done"], view)
        self.assertNotEqual("TASK_COMPLETE", view["status"], view)
        rows = self.observations()
        repairs = [row for row in rows if row["kind"] == "repair" and row["stage"] == "tester"]
        self.assertTrue(repairs, rows)
        self.assertTrue(all(row["authenticated"] is False for row in repairs))
        self.assertTrue(all(row["context_present"] is False for row in repairs))
        self.assertTrue(all(row["public_phase"] == "REPORT_REPAIR" and row["public_done"] is False for row in repairs))
        self.assertTrue(all(row["sandbox"] == "read-only" for row in repairs))
        providers = [row for row in rows if row["kind"] == "provider"]
        repair_providers = [row for row in providers if row["stage"] == "tester" and row["repairing"]]
        self.assertTrue(repair_providers, rows)
        self.assertEqual(len(repair_providers), len(repairs))
        self.assertEqual(1, sum(row["stage"] == "builder" and not row["repairing"] for row in providers))
        self.assertEqual(1, sum(row["stage"] == "tester" and not row["repairing"] for row in providers))
        self.assertFalse(any(row["stage"] == "tester" and row["repairing"] for row in rows if row["kind"] == "capture"))
        # Reopening without explicit recovery must not dispatch another provider.
        observed = self.probe.read_bytes()
        with contextlib.suppress(TaskRunError):
            run.advance()
        reopened = run.status()
        self.assertFalse(reopened["done"], reopened)
        self.assertEqual(observed, self.probe.read_bytes())


class ExactEventRepairPublicCliTests(unittest.TestCase):
    """Real TaskRun gates with native event evidence, not a report-file transport."""

    setUp = test_subprocess.SubprocessFlow.setUp
    start_receipt_fixture = ReceiptRepairPublicCliTests.start_receipt_fixture
    observations = ReceiptRepairPublicCliTests.observations
    PROVIDER_OUTPUT = "opencode_events"

    PROVIDER_SOURCE = textwrap.dedent(r"""
        import argparse
        import json
        import shlex
        import subprocess
        import sys
        import uuid
        from pathlib import Path

        parser = argparse.ArgumentParser()
        for name in ('report', 'schema', 'runtime', 'base-fixture', 'probe'):
            parser.add_argument('--' + name, type=Path, required=True)
        parser.add_argument('--fault', required=True)
        parser.add_argument('--sandbox', required=True)
        parser.add_argument('--session')
        args = parser.parse_args()
        prompt = sys.stdin.read()
        data = json.loads(prompt.split('CURRENT HANDOFF DATA\n', 1)[1])
        repairing = bool(data.get('report_repair'))
        stage = data['original']['stage'] if repairing else data.get('stage', '')
        session = 'synthetic-' + uuid.uuid4().hex
        session = args.session or session

        def emit(kind, **part):
            print(json.dumps({'type': kind, 'sessionID': session, 'part': {
                'id': 'synthetic-' + kind, 'sessionID': session, 'messageID': 'synthetic-message', **part,
            }}), flush=True)

        def observe(kind, **values):
            with args.probe.open('a') as handle:
                handle.write(json.dumps({'kind': kind, 'stage': stage, 'repairing': repairing, **values}) + '\n')

        def execute(event_id):
            argv = [sys.executable, '-m', 'unittest', '-v', 'test_greet.py']
            if not Path('test_greet.py').is_file():
                argv = [sys.executable, '-c', 'print("synthetic planning observation")']
            result = subprocess.run(argv, text=True, capture_output=True)
            command = shlex.join(argv)
            if stage == 'tester' and args.fault == 'old_verdict' and not repairing:
                # A saved verdict is display data, not a fresh authoritative command event.
                emit('tool_use', id='synthetic-old-proof', tool='read', state={
                    'status': 'completed', 'input': {'filePath': 'prior-report.json'},
                    'output': json.dumps({
                        'verdict': 'PASS', 'source_revision': 'synthetic-old-source',
                        'checks': [{'command': command, 'exit_code': 0, 'evidence_ref': 'event:' + event_id}],
                    }),
                })
            else:
                emit('tool_use', id=event_id, tool='bash', state={
                    'status': 'completed', 'input': {'command': command},
                    'metadata': {'exit': result.returncode}, 'output': result.stdout + result.stderr,
                })
            observe('execution', event_id=event_id, command=command, exit_code=result.returncode)
            assert result.returncode == 0, result.stdout + result.stderr
            return command

        def replace_refs(value, reference):
            if isinstance(value, dict):
                return {key: replace_refs(item, reference) for key, item in value.items()}
            if isinstance(value, list):
                return [replace_refs(item, reference) for item in value]
            return reference if value == 'event:check' else value

        observe('provider', sandbox=args.sandbox)
        emit('step_start')
        if stage == 'tester' and repairing:
            assert args.sandbox == 'read-only'
            originals = data['original_executed_checks']
            if args.fault == 'old_verdict':
                assert originals == [], 'A saved PASS must not supply execution authority'
            else:
                assert len(originals) == 1 and originals[0]['evidence_ref'].startswith('event:synthetic-original-')
                assert originals[0]['exit_code'] == 0
            report = data['rejected_report']['content']
            reference = originals[0]['evidence_ref'] if originals else 'event:synthetic-original-tester'
            if args.fault == 'unknown':
                reference = 'event:synthetic-unknown'
            elif args.fault == 'repair_only':
                execute('synthetic-repair-only')
                reference = 'event:synthetic-repair-only'
            elif args.fault == 'foreign_attempt':
                # This ID exists in the Builder attempt, never in the original Tester.
                reference = 'event:synthetic-original-builder'
            report['checks'] = [{'command': None, 'exit_code': None, 'evidence_ref': reference}]
            report['criterion_results'][0]['evidence_refs'] = [reference]
            observe('repair', original_executed_checks=originals, selected_reference=reference,
                    verdict=report['verdict'], checks=report['checks'])
        else:
            delegated = subprocess.run(
                [sys.executable, str(args.base_fixture), 'exec', '-', '--json', '-o', str(args.report),
                 '--output-schema', str(args.schema)],
                input=prompt, text=True, capture_output=True, check=True,
            )
            report = json.loads(args.report.read_text())
            event_id = 'synthetic-original-' + stage
            command = execute(event_id)
            reference = 'event:' + event_id
            if args.fault == 'report_file' and stage != 'tester':
                # Preserve the existing receipt-only provider policy for every other stage.
                reference = '.autocode/evidence/synthetic-' + uuid.uuid4().hex + '.json'
                captured = subprocess.run(
                    [*shlex.split(data['capture_command']), '--output', reference, '--', *shlex.split(command)],
                    text=True, capture_output=True, check=True,
                )
                emit('tool_use', id='synthetic-capture-' + stage, tool='bash', state={
                    'status': 'completed', 'input': {'command': shlex.join([
                        *shlex.split(data['capture_command']), '--output', reference, '--', *shlex.split(command),
                    ])}, 'metadata': {'exit': 0}, 'output': captured.stdout,
                })
            report = replace_refs(report, reference)
            if report.get('commands_run'):
                report['commands_run'] = [command]
            if report.get('checks_run'):
                report['checks_run'] = [command]
            for check in report.get('checks', []):
                check.update(command=command, exit_code=0, evidence_ref=reference)
            if stage == 'tester':
                assert len(report['checks']) == 1
                # Only this metadata error requires repair; the executed check is genuine.
                report['checks'][0]['command'] = 'python3 -m unittest -q'
                if args.fault == 'fail_report':
                    report['verdict'] = 'FAIL'
                    report['criterion_results'][0]['status'] = 'FAIL'
        args.report.write_text(json.dumps(report))
        emit('text', text=json.dumps(report))
        emit('step_finish', reason='stop', tokens={
            'input': 10, 'output': 10, 'reasoning': 0, 'cache': {'read': 0, 'write': 0},
        })
    """)

    def test_ac14_fake_repair_completes_clean_replay(self):
        # Each subtest owns an isolated public run, including its negative-control evidence.
        for fault in (
            "valid",
            "unknown",
            "repair_only",
            "foreign_attempt",
            "old_verdict",
            "fail_report",
            "report_file",
        ):
            with self.subTest(fault=fault):
                with contextlib.ExitStack() as cleanup:
                    fixture = ExactEventRepairPublicCliTests(methodName="test_ac14_fake_repair_completes_clean_replay")
                    fixture.setUp()
                    cleanup.callback(fixture.doCleanups)
                    if fault == "report_file":
                        fixture.PROVIDER_OUTPUT = "report_file"
                    run = fixture.start_receipt_fixture(fault)
                    view = run.advance_until_input()
                    status_summary = {key: view.get(key) for key in ("status", "done", "stop_reason")}
                    rows = fixture.observations()
                    providers = [row for row in rows if row["kind"] == "provider"]
                    repairs = [row for row in rows if row["kind"] == "repair"]
                    self.assertTrue(repairs, rows)
                    self.assertTrue(
                        all(
                            row["checks"][0]["command"] is None and row["checks"][0]["exit_code"] is None
                            for row in repairs
                        )
                    )
                    if fault == "valid":
                        self.assertEqual("TASK_COMPLETE", view["status"], status_summary)
                        self.assertTrue(view["done"], status_summary)
                        self.assertEqual(1, view["efficiency"]["by_category"]["report_repair"]["attempts"])
                        self.assertEqual(1, sum(row["stage"] == "tester" and not row["repairing"] for row in providers))
                        self.assertEqual(1, len(repairs))
                        self.assertTrue(
                            any(row["stage"] == "review_completion" and not row["repairing"] for row in providers)
                        )
                        self.assertFalse(any(row["stage"] == "investigate_stuck" for row in providers))
                        self.assertFalse(any(row["repairing"] for row in rows if row["kind"] == "execution"))
                        self.assertEqual(
                            repairs[0]["original_executed_checks"][0]["evidence_ref"], repairs[0]["selected_reference"]
                        )
                        replay = view["evidence"]["check_replay"]
                        self.assertEqual("PASS", replay["verdict"], replay)
                        self.assertEqual(view["evidence"]["validator_source_revision"], replay["source_revision"])
                        self.assertTrue(replay["checks"], replay)
                        self.assertTrue(all(row["exit_code"] == 0 for row in replay["checks"]))
                    else:
                        self.assertFalse(view["done"], status_summary)
                        self.assertNotEqual("TASK_COMPLETE", view["status"], status_summary)
                        # A preserved FAIL can be inspected by Completion Reviewer;
                        # rejected evidence must never reach that accepted-report boundary.
                        if fault != "fail_report":
                            self.assertFalse(
                                any(row["stage"] == "review_completion" and not row["repairing"] for row in providers)
                            )
                        if fault in ("unknown", "repair_only", "foreign_attempt", "old_verdict"):
                            self.assertTrue(
                                all(
                                    row["selected_reference"]
                                    not in {check["evidence_ref"] for check in row["original_executed_checks"]}
                                    for row in repairs
                                )
                            )
                        if fault == "fail_report":
                            self.assertTrue(all(row["verdict"] == "FAIL" for row in repairs))


if __name__ == "__main__":
    unittest.main()
