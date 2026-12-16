"""Explicit recovery of a failed Builder classification through the public CLI."""

import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import autocode_classification_recovery as recovery
import autocode_run_view as run_view
import autocode_stuck_job as stuck

from tests import test_build_blackbox as build_fixture
from tests import test_failure_routing_cli as routing_fixture


class ClassificationRecoveryCLI(unittest.TestCase):
    # Borrow the hermetic fixture and public CLI helpers, never another test.
    command = routing_fixture.FailureRoutingCLI.command
    setUp = routing_fixture.FailureRoutingCLI.setUp
    call = routing_fixture.FailureRoutingCLI.call
    status = routing_fixture.FailureRoutingCLI.status
    trace = routing_fixture.FailureRoutingCLI.trace
    call_order = routing_fixture.FailureRoutingCLI.call_order
    seed = routing_fixture.FailureRoutingCLI.seed
    approve = routing_fixture.FailureRoutingCLI.approve
    drive = routing_fixture.FailureRoutingCLI.drive

    def test_requested_stage_pause_preserves_queued_classification_for_ordinary_resume(self):
        self.seed()
        self.env.update(BUILD_AUDIT_FAULT="no_change", FAILURE_ROUTING_DIAGNOSIS="execution")
        for index in range(8):
            self.drive(*(["--resume-paused"] if index else []), "--pause-after-stage", codes=(2,))
            held = self.status()
            self.assertEqual("PAUSED_REQUESTED", held["status"], held["view"]["needs"])
            self.assertEqual("resume", held["view"]["needs"]["kind"])
            self.assertNotIn("job_retry_token", held["view"]["needs"])
            if held["view"]["next_stage"] == "investigate_stuck":
                break
        else:
            self.fail("The failed Builder did not queue its classification at a public boundary")
        self.assertEqual(1, len(self.trace("builder")))
        self.assertEqual([], self.trace("investigate_stuck"))
        self.assertEqual(self.approved_token, held["contract_token"])

        self.env.pop("BUILD_AUDIT_FAULT")
        self.drive("--resume-paused", codes=(0,))
        completed = self.status()
        self.assertEqual("TASK_COMPLETE", completed["status"], completed["view"]["needs"])
        self.assertTrue(completed["completion_current"])
        self.assertEqual(self.approved_token, completed["contract_token"])
        investigators = self.trace("investigate_stuck")
        self.assertEqual(1, len(investigators))
        self.assertEqual("read-only", investigators[0]["argv"][investigators[0]["argv"].index("--sandbox") + 1])
        self.assertEqual(2, len(self.trace("builder")))
        oracle = subprocess.run([sys.executable, "main.py"], cwd=self.project, capture_output=True, text=True)
        self.assertEqual((0, "hello\n"), (oracle.returncode, oracle.stdout))

    def test_failed_classification_retries_only_the_bound_read_only_investigator(self):
        self.seed()
        self.env.update(BUILD_AUDIT_FAULT="no_change", FAILURE_ROUTING_DIAGNOSIS="stale")
        self.drive(codes=(2,))
        held = self.status()
        self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", held["status"])
        need = held["view"]["needs"]
        self.assertEqual("retry_job", need["kind"])
        self.assertEqual("investigate_stuck", need["stage"])
        token = need["job_retry_token"]
        self.assertTrue(token.startswith("bc:"))
        calls = self.call_order()
        for args in (
            ("--resume-paused",),
            ("--resume-paused", "--retry-failed-stage"),
            ("--resume-paused", "--retry-failed-stage", "--job-retry-token", "bc:forged"),
            ("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, "--feedback", "change the plan"),
            ("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, "--abandon-stage", "000/attempt"),
            (
                "--resume-paused",
                "--retry-failed-stage",
                "--job-retry-token",
                token,
                "--reject-assumption",
                "A1",
                "--review-token",
                "forged-review",
            ),
        ):
            with self.subTest(args=args):
                self.drive(*args, codes=(2,))
                current = self.status()
                self.assertEqual(calls, self.call_order())
                for key in ("current_task", "usage", "needs"):
                    self.assertEqual(held["view"][key], current["view"][key])
                self.assertEqual(self.approved_token, current["contract_token"])
        self.env["FAILURE_ROUTING_DIAGNOSIS"] = "unknown"
        self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(2,))
        calls = self.trace("investigate_stuck")
        self.assertEqual(2, len(calls))
        for row in calls:
            self.assertEqual("read-only", row["argv"][row["argv"].index("--sandbox") + 1])
        packets = [row["handoff"]["builder_failure"] for row in calls]
        self.assertEqual(packets[0]["failure_id"], packets[1]["failure_id"])
        self.assertEqual(packets[0]["binding"], packets[1]["binding"])
        self.assertEqual(1, len(self.trace("builder")))
        self.assertFalse((self.project / "main.py").exists())
        self.assertEqual(self.approved_token, self.status()["contract_token"])
        before = self.call_order()
        self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(2,))
        self.assertEqual(before, self.call_order())

    def test_fresh_execution_classification_completes_through_normal_builder_and_checks(self):
        self.seed()
        self.env.update(BUILD_AUDIT_FAULT="no_change", FAILURE_ROUTING_DIAGNOSIS="stale")
        self.drive(codes=(2,))
        held = self.status()
        self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", held["status"])
        need = held["view"]["needs"]
        token = need["job_retry_token"]
        retained = {path: Path(path).read_bytes() for path in need["retained_evidence"]}
        self.assertTrue(retained)
        self.assertEqual(1, len(self.trace("builder")))
        self.assertFalse((self.project / "main.py").exists())

        self.env.pop("BUILD_AUDIT_FAULT")
        self.env["FAILURE_ROUTING_DIAGNOSIS"] = "execution"
        self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(0,))
        completed = self.status()
        self.assertEqual("TASK_COMPLETE", completed["status"])
        self.assertTrue(completed["completion_current"])
        self.assertEqual(self.approved_token, completed["contract_token"])
        self.assertEqual(retained, {path: Path(path).read_bytes() for path in retained})

        investigators = self.trace("investigate_stuck")
        self.assertEqual(2, len(investigators))
        for row in investigators:
            self.assertEqual("read-only", row["argv"][row["argv"].index("--sandbox") + 1])
        first_packet, fresh_packet = [row["handoff"]["builder_failure"] for row in investigators]
        self.assertEqual(first_packet["failure_id"], fresh_packet["failure_id"])
        self.assertEqual(first_packet["binding"], fresh_packet["binding"])
        fresh_diagnosis = self.trace("investigate_stuck", "diagnosis")[-1]["report"]
        self.assertEqual(fresh_packet["failure_id"], fresh_diagnosis["failure_id"])
        self.assertEqual("execution", fresh_diagnosis["failure_class"])
        builders = self.trace("builder")
        self.assertEqual(2, len(builders))
        self.assertTrue(all(row["model"] == "gpt-6-luna" for row in builders))
        calls = self.trace()
        second_investigator = calls.index(investigators[1])
        second_builder = calls.index(builders[1])
        self.assertLess(second_investigator, second_builder)
        fresh_stages = [row["stage"] for row in calls[second_builder + 1 :]]
        self.assertIn("tester", fresh_stages)
        self.assertIn("review_completion", fresh_stages)
        oracle = subprocess.run([sys.executable, "main.py"], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(0, oracle.returncode)
        self.assertEqual("hello\n", oracle.stdout)

    def test_a_spent_time_limit_holds_the_retry_under_its_raise_instead_of_reoffering_it(self):
        # #1949: with the active-time limit spent, the authorized retry stopped before the
        # Investigator launched, was recorded as a failed classification, and the same retry was
        # named again: a loop a client taking only the named action could not leave.
        self.seed(planner_extra=["--max-seconds", "1000"])
        self.env.update(BUILD_AUDIT_FAULT="no_change", FAILURE_ROUTING_DIAGNOSIS="stale")
        self.drive(codes=(2,))
        held = self.status()
        self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", held["status"])
        token = held["view"]["needs"]["job_retry_token"]
        # The fake clock: record the run's active time past its 1,000 s budget at this pause.
        path = self.run / "state.json"
        saved = json.loads(path.read_text())
        saved["active_seconds"] = 1001
        path.write_text(json.dumps(saved, indent=2))

        self.env.pop("BUILD_AUDIT_FAULT")
        self.env["FAILURE_ROUTING_DIAGNOSIS"] = "execution"
        self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(2,))
        limited = self.status()
        need = limited["view"]["needs"]
        # The time limit holds the run, under AutoResolver's request for that limit, not the retry.
        self.assertEqual("PAUSED_TIME_LIMIT", need.get("pause_origin"), need)
        self.assertNotEqual("retry_job", need.get("kind"))
        self.assertNotIn("job_retry_token", need)
        self.assertIn("--max-seconds", json.dumps(need))
        self.assertEqual(1, len(self.trace("investigate_stuck")))
        self.assertEqual(self.approved_token, limited["contract_token"])

        self.drive("--resume-paused", "--max-seconds", "5000", codes=(0,))
        completed = self.status()
        self.assertEqual("TASK_COMPLETE", completed["status"], completed["view"]["needs"])
        investigators = self.trace("investigate_stuck")
        self.assertEqual(2, len(investigators))
        self.assertEqual(
            investigators[0]["handoff"]["builder_failure"]["failure_id"],
            investigators[1]["handoff"]["builder_failure"]["failure_id"],
        )
        self.assertEqual(2, len(self.trace("builder")))

    def test_time_boundary_preserves_investigator_report_repair_through_public_resume(self):
        self.boundary_repair_resume(legacy=False)

    def test_legacy_boundary_hold_continues_the_same_report_through_public_action(self):
        self.boundary_repair_resume(legacy=True)

    def test_oversized_preparation_hold_continues_the_retained_report_through_public_action(self):
        self.boundary_repair_resume(legacy=True, input_size=True)

    def test_pinned_investigator_model_and_effort_survive_report_repair(self):
        self.boundary_repair_resume(legacy=False, pinned=True)

    def boundary_repair_resume(self, *, legacy, input_size=False, pinned=False):
        import autocode

        self.seed(
            planner_extra=[
                "--max-seconds",
                "1000",
                *(["--investigator-model", "gpt-5.4", "--investigator-reasoning-effort", "medium"] if pinned else []),
            ]
        )
        self.env.update(
            BUILD_AUDIT_FAULT="no_change",
            FAILURE_ROUTING_DIAGNOSIS="execution",
            FAILURE_ROUTING_MALFORMED_DIAGNOSIS="1",
        )
        guard = autocode.timeout_recovery_guard

        def boundary(current):
            if ((current.get("pending_report_repair") or {}).get("original") or {}).get("stage") == "investigate_stuck":
                if input_size:
                    raise recovery.util.Paused(
                        "PAUSED_REPORT_REPAIR_INPUT",
                        "Complete report-repair handoff exceeds 262144 bytes; no unbounded repair was launched."
                        " Resume with autocode resume to archive this repair (evidence retained) and start a fresh attempt of the stage.",
                    )
                raise recovery.util.Paused("PAUSED_TIME_LIMIT", "Saved active-time limit reached at stage boundary")
            return guard(current)

        with ExitStack() as stack:
            stack.enter_context(patch.object(autocode, "timeout_recovery_guard", side_effect=boundary))
            if legacy:
                # Reproduce the old boundary disposition through the real CLI, then
                # remove the fault before asking its public view how to continue. The
                # version that saved such a hold had no recorded end (#3795), so it does
                # not judge the hold while the fault is in place.
                stack.enter_context(patch.object(recovery, "pending_repair", return_value=False, create=True))
                stack.enter_context(patch.object(recovery, "conclude", return_value=False))
            self.drive(codes=(2,))
        limited = self.status()
        extra = []
        if legacy:
            need = limited["view"]["needs"]
            self.assertEqual("retry_job", need["kind"], need)
            self.assertIn("report-only", need["recovery_hint"])
            extra = ["--retry-failed-stage", "--job-retry-token", need["job_retry_token"]]
        else:
            self.assertEqual("PAUSED_TIME_LIMIT", limited["view"]["needs"].get("pause_origin"))
        self.assertEqual(1, len(self.trace("investigate_stuck")))
        self.assertEqual([], self.trace("investigate_stuck_report_repair"))
        self.assertEqual(self.approved_token, limited["contract_token"])
        self.env.pop("BUILD_AUDIT_FAULT")
        self.drive("--resume-paused", *extra, "--max-seconds", "5000", codes=(0,))
        completed = self.status()
        self.assertEqual("TASK_COMPLETE", completed["status"])
        self.assertTrue(completed["completion_current"])
        self.assertEqual(self.approved_token, completed["contract_token"])
        self.assertEqual(1, len(self.trace("investigate_stuck")))
        self.assertEqual(1, len(self.trace("investigate_stuck_report_repair")))
        self.assertEqual(
            self.trace("investigate_stuck")[0]["model"],
            self.trace("investigate_stuck_report_repair")[0]["model"],
            "A report-only repair must retain its original Investigator model",
        )
        if pinned:
            for stage in ("investigate_stuck", "investigate_stuck_report_repair"):
                call = self.trace(stage)[0]
                self.assertEqual("gpt-5.4", call["model"])
                self.assertIn('model_reasoning_effort="medium"', call["argv"])
        self.assertEqual(2, len(self.trace("builder")))

    def test_a_spent_retry_ends_the_run_with_its_evidence_instead_of_asking_for_a_plan_edit(self):
        # Before: the second failed classification asked the person to edit the approved plan or
        # start a new run (`edit_required`, --edit-goal FILE), a question about AutoCode's retries.
        self.seed()
        self.env.update(BUILD_AUDIT_FAULT="no_change", FAILURE_ROUTING_DIAGNOSIS="stale")
        self.drive(codes=(2,))
        first = self.status()["view"]["needs"]
        token = first["job_retry_token"]
        self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(2,))
        ended = self.status()
        view = ended["view"]
        self.assertEqual(2, len(self.trace("investigate_stuck")))
        self.assertEqual("PAUSED_INTERVENTION", view["status"])
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        outcome = view["recovery"]["outcome"]
        self.assertEqual("could_not_finish", outcome["result"])
        self.assertEqual("repair_limits", outcome["evidence"]["cause"])
        self.assertEqual(
            {"used": 2, "limit": first["classification_attempts"]["limit"]},
            outcome["evidence"]["classification_attempts"],
        )
        self.assertEqual(first["classification_id"], outcome["evidence"]["failure_id"])
        before = self.call_order()
        self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(2,))
        self.drive("--resume-paused", codes=(2,))
        self.assertEqual(before, self.call_order())
        self.assertEqual(1, len(self.trace("builder")))
        self.assertEqual(self.approved_token, self.status()["contract_token"])
        self.assertEqual(outcome, self.status()["view"]["recovery"]["outcome"])

    def test_changed_source_refuses_the_classification_token_without_a_call(self):
        self.seed()
        self.env.update(BUILD_AUDIT_FAULT="no_change", FAILURE_ROUTING_DIAGNOSIS="stale")
        self.drive(codes=(2,))
        token = self.status()["view"]["needs"]["job_retry_token"]
        before = self.call_order()
        (self.project / "unreviewed.py").write_text("print('unexpected change')\n")
        result = self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(2,))
        self.assertIn("identity or evidence changed", result.stderr)
        self.assertEqual(before, self.call_order())
        self.assertEqual("print('unexpected change')\n", (self.project / "unreviewed.py").read_text())
        self.assertEqual(self.approved_token, self.status()["contract_token"])

    def test_failed_classification_applies_the_same_retained_resolver_proposal_only_after_fresh_diagnosis(self):
        self.seed()
        self.env.update(
            BUILD_AUDIT_FAULT="retry_success",
            FAILURE_ROUTING_DIAGNOSIS="stale",
            FAILURE_ROUTING_RETAINED_REWORK="1",
        )
        self.drive(codes=(2,))
        held = self.status()
        self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", held["status"])
        need = held["view"]["needs"]
        self.assertEqual("retry_job", need["kind"])
        self.assertTrue(need["resolver_proposal_pending"])
        token = need["job_retry_token"]
        self.assertTrue(token.startswith("bc:"))
        self.assertEqual(1, len(self.trace("builder")))
        self.assertEqual(1, len(self.trace("resolve")))
        proposal = self.trace("resolve", "retained_rework")[0]["report"]
        self.assertEqual("REWORK", proposal["status"])
        original = self.trace("builder")[0]["handoff"]["current_task"]
        self.assertEqual(original["id"], held["current_task"]["id"])
        self.assertNotEqual(proposal["next_objective"], held["current_task"]["objective"])
        self.assertFalse((self.project / "main.py").exists())
        self.assertEqual(self.approved_token, held["contract_token"])
        resolver_output = Path(need["resolver_proposal_output"])
        self.assertTrue(resolver_output.is_relative_to(self.run))
        self.assertEqual(proposal, json.loads(resolver_output.read_text()))
        resolver_argv = self.trace("resolve")[0]["argv"]
        leaves = [
            resolver_output.with_suffix(suffix)
            for suffix in (".json", ".jsonl", ".before.json", ".after.json", ".diff")
        ]
        leaves.append(Path(resolver_argv[resolver_argv.index("--output-schema") + 1]))
        self.assertTrue(all(str(path) in need["retained_evidence"] for path in leaves))
        pins = {path: path.read_bytes() for path in leaves}
        before_calls = self.call_order()
        for extra in (
            ("--resume-paused",),
            ("--resume-paused", "--retry-failed-stage", "--job-retry-token", "bc:forged"),
        ):
            self.drive(*extra, codes=(2,))
            current = self.status()
            self.assertEqual(before_calls, self.call_order())
            self.assertEqual(held["current_task"], current["current_task"])
            self.assertEqual(held["view"]["usage"], current["view"]["usage"])
            self.assertEqual(need, current["view"]["needs"])
            self.assertEqual(pins, {path: path.read_bytes() for path in leaves})
        self.env["FAILURE_ROUTING_DIAGNOSIS"] = "execution"
        self.drive("--resume-paused", "--retry-failed-stage", "--job-retry-token", token, codes=(0,))
        finished = self.status()
        self.assertEqual("TASK_COMPLETE", finished["status"])
        self.assertTrue(finished["completion_current"])
        self.assertEqual(self.approved_token, finished["contract_token"])
        self.assertEqual(1, len(self.trace("resolve")), "The saved proposal must not be reissued")
        self.assertEqual(pins, {path: path.read_bytes() for path in leaves})
        calls = self.trace("investigate_stuck")
        self.assertEqual(2, len(calls))
        packets = [row["handoff"]["builder_failure"] for row in calls]
        self.assertEqual(packets[0]["binding"], packets[1]["binding"])
        self.assertEqual(packets[0]["failure_id"], packets[1]["failure_id"])
        self.assertEqual("review_completion", packets[0]["record"]["stage"])
        diagnoses = self.trace("investigate_stuck", "diagnosis")
        self.assertNotEqual(packets[0]["failure_id"], diagnoses[0]["report"]["failure_id"])
        self.assertEqual(packets[1]["failure_id"], diagnoses[1]["report"]["failure_id"])
        for row in calls:
            self.assertEqual("read-only", row["argv"][row["argv"].index("--sandbox") + 1])
        builders = self.trace("builder")
        self.assertEqual(["gpt-6-luna", "gpt-6-luna"], [row["model"] for row in builders])
        assigned = builders[1]["handoff"]["current_task"]
        self.assertNotEqual(original["id"], assigned["id"])
        self.assertEqual(proposal["next_objective"], assigned["objective"])
        repair = builders[1]["handoff"]["repair_plan"]
        self.assertEqual(str(resolver_output), repair["output"])
        self.assertEqual(proposal["diagnosis"], repair["diagnosis"])
        self.assertTrue(self.trace("tester"), "Completion needs a fresh independent Tester")
        oracle = subprocess.run(
            [sys.executable, "main.py"], cwd=self.project, capture_output=True, text=True, check=False
        )
        self.assertEqual(0, oracle.returncode, oracle.stderr)
        self.assertEqual("hello\n", oracle.stdout)


class ClassificationOfferTests(unittest.TestCase):
    def state(self):
        task = {"id": "T1", "milestone_id": "M1", "objective": "Keep the approved task"}
        bound = {
            "task_id": "T1",
            "task_digest": recovery.util.digest(task),
            "contract_hash": "C1",
            "contract_revision": 1,
            "source_revision": "source-1",
            "output": "builder.json",
            "evidence_hashes": {"builder.json": "hash"},
        }
        request = {
            "identity": "builder-failure:incident",
            "mode": "builder_failure",
            "stage": "builder",
            "status": "PAUSED_BUILDER_CLASSIFICATION",
            "reason": "Classify the retained failure",
            "requested_at": "2026-10-10T00:00:00+00:00",
            "failure_evidence": {"failure_id": "incident", "binding": bound},
        }
        state = {
            "version": 3,
            "run_dir": "/owned/run",
            "status": "PAUSED_BUILDER_CLASSIFICATION",
            "stop_reason": "The Investigator could not finish",
            "current_task": task,
            "goal_contract": {"hash": "C1", "revision": 1},
            "settings": {"roles": {"builder": {"model": "builder"}}, "report_repair": {"max_attempts": 2}},
            "stages": [],
        }
        history = {
            "identity": request["identity"],
            "outcome": "investigation_failed",
            "finished_at": "2026-10-10T00:01:00+00:00",
            "trigger": "builder_failure",
            "milestone_key": recovery.policy.key(state),
        }
        state["stuck_investigations"] = [history]
        state["builder_failure_hold"] = {
            "status": state["status"],
            "failure_id": "incident",
            "binding": copy.deepcopy(bound),
            "classification_retry": {
                "request": request,
                "history_index": 0,
                "history": copy.deepcopy(history),
                "history_prefix": [],
                "attempts": [],
                "pins": {},
                "report_repair": None,
            },
        }
        return state

    def test_prelaunch_failure_uses_the_failed_request_without_inventing_an_attempt(self):
        state = self.state()
        before = copy.deepcopy(state)
        need = recovery.offer(state)
        self.assertEqual("retry_job", need["kind"])
        self.assertIsNone(need["attempt_id"])
        self.assertIsNone(need["archive"])
        self.assertEqual(before, state)

    def test_temporary_route_is_derived_but_a_real_route_change_expires_the_token(self):
        state = self.state()
        token = recovery.offer(state)["job_retry_token"]
        state["settings"]["roles"]["stuck_investigator"] = {"model": "derived"}
        self.assertEqual(token, recovery.offer(state)["job_retry_token"])
        state["settings"]["roles"]["builder"]["model"] = "changed builder"
        self.assertNotEqual(token, recovery.offer(state)["job_retry_token"])
        state["run_dir"] = "/another/run"
        self.assertNotEqual(token, recovery.offer(state)["job_retry_token"])

    def test_disabled_investigator_has_no_retry_token_and_refuses_prior_authorization(self):
        state = self.state()
        token = recovery.offer(state)["job_retry_token"]
        state["settings"]["stuck_investigation"] = {"max_calls_per_run": 0}
        before = copy.deepcopy(state)
        self.assertIsNone(recovery.offer(state))
        self.assertEqual("disabled", recovery.pending(state)["cause"])
        self.assertEqual("continue", run_view.needs(state)["kind"])
        runtime = SimpleNamespace(write_json=Mock())
        with self.assertRaisesRegex(ValueError, "allowance is exhausted"):
            recovery.authorize(runtime, state, Path("/owned/run"), Path("/owned"), token, supersede_job=Mock())
        self.assertEqual(before, state)
        runtime.write_json.assert_not_called()

    def test_disabled_investigator_cannot_consume_an_unlaunched_grant(self):
        state = self.state()
        request = copy.deepcopy(state["builder_failure_hold"]["classification_retry"]["request"])
        request["classification_retry"] = {
            "token": "bc:already-authorized",
            "run_dir": state["run_dir"],
            "configuration": recovery.configuration(state),
            "consumed": False,
        }
        state["stuck_investigation"] = request
        state["stuck_investigations"][-1]["outcome"] = "investigating"
        state["settings"]["stuck_investigation"] = {"max_calls_per_run": 0}
        before = copy.deepcopy(state)
        record = {"stage": "investigate_stuck"}
        with patch.object(recovery.failure, "guard"), self.assertRaises(recovery.util.Paused):
            recovery.admit(state, record, Path("/owned"))
        self.assertEqual(before, state)
        self.assertNotIn("classification_retry_token", record)

    def test_unfinished_or_changed_ownership_has_no_retry_offer(self):
        for key, value in (
            ("active_stage", {"stage": "investigate_stuck"}),
            ("uncertain_artifacts", ["provider output"]),
            ("stuck_investigation", {"identity": "other"}),
            ("pending_builder_failure", {"identity": "other"}),
        ):
            with self.subTest(key=key):
                state = self.state()
                state[key] = value
                self.assertIsNone(recovery.offer(state))
        state = self.state()
        state["stuck_investigations"][0]["outcome"] = "investigating"
        self.assertIsNone(recovery.offer(state))
        state = self.state()
        state["current_task"]["objective"] = "A different task"
        self.assertIsNone(recovery.offer(state))

    def test_a_spent_classification_allowance_asks_nothing_and_ends_at_resume(self):
        state = self.state()
        limit = recovery.policy.classification_limit(state)
        for i in range(1, limit):
            state["stuck_investigations"].append(
                {
                    "identity": f"failed-{i}",
                    "trigger": "builder_failure",
                    "milestone_key": recovery.policy.key(state),
                    "outcome": "investigation_failed",
                }
            )
        before = copy.deepcopy(state)
        self.assertIsNone(recovery.offer(state))
        found = recovery.pending(state)
        self.assertEqual({"used": limit, "limit": limit}, found["classification_attempts"])
        self.assertEqual("allowance", found["cause"])
        self.assertEqual({"kind": "continue", "action": "--resume-paused"}, run_view.needs(state))
        self.assertEqual(recovery.NOTICE, run_view.view(state)["stop_reason"])
        self.assertIsNone(recovery.gate(state, resume=True, retry=False, token=None))
        self.assertEqual(before, state)
        revision = state["builder_failure_hold"]["binding"]["source_revision"]
        with patch.object(recovery.source_scope, "snapshot", return_value={"revision": revision}):
            self.assertTrue(recovery.conclude(state, Path("/owned"), at="2026-11-17T00:00:00Z"))
        self.assertEqual("PAUSED_INTERVENTION", state["status"])
        outcome = recovery.stop.outcome(state)
        self.assertEqual("could_not_finish", outcome["result"])
        self.assertEqual("allowance", outcome["evidence"]["cause"])
        self.assertEqual(found["failure_id"], outcome["evidence"]["failure_id"])
        self.assertIsNone(run_view.needs(state))

    def test_a_changed_source_or_task_releases_the_hold_instead_of_ending_the_run(self):
        state = self.state()
        state["settings"]["stuck_investigation"] = {"max_calls_per_run": 0}
        with patch.object(recovery.source_scope, "snapshot", return_value={"revision": "changed"}):
            self.assertFalse(recovery.conclude(state, Path("/owned"), at="2026-11-17T00:00:00Z"))
        self.assertIsNone(recovery.stop.outcome(state))
        state["current_task"]["objective"] = "A different task"
        self.assertIsNone(recovery.pending(state))

    def test_an_unclassified_hold_at_the_spent_allowance_ends_instead_of_pausing_on_every_resume(self):
        # builder_failure.queue held a new failure when the allowance was already spent; no resume
        # could release it (dispatch_guard raised the same pause again).
        state = self.state()
        held = state["builder_failure_hold"]
        held.pop("classification_retry")
        held["failure_id"] = "never-classified"
        state["stop_reason"] = held["reason"] = "Failure; failure classification requires reconciled evidence"
        limit = recovery.policy.classification_limit(state)
        for i in range(1, limit):
            state["stuck_investigations"].append(
                {
                    "identity": f"failed-{i}",
                    "trigger": "builder_failure",
                    "milestone_key": recovery.policy.key(state),
                    "outcome": "classified",
                }
            )
        self.assertEqual("allowance", recovery.pending(state)["cause"])
        state["stuck_investigations"].append({"identity": "builder-failure:never-classified", "outcome": "done"})
        self.assertIsNone(recovery.pending(state), "a diagnosed failure is reused at resume, not ended")
        state["stuck_investigations"].pop()
        state["active_stage"] = {"stage": "builder"}
        self.assertIsNone(recovery.pending(state), "an open attempt is reconciled first")

    def test_completed_unknown_classification_concludes_without_a_dead_resume(self):
        state = self.state()
        held = state["builder_failure_hold"]
        held.pop("classification_retry")
        held["reason"] = state["stop_reason"] = "The Investigator could not classify the retained failure"
        state["next_stage"] = "builder"
        state["stuck_investigations"][0].update(
            outcome="paused", failure_id="incident", failure_class="unknown", cause="other", user_question=""
        )
        self.assertEqual("unknown", recovery.pending(state)["cause"])
        self.assertEqual({"kind": "continue", "action": "--resume-paused"}, run_view.needs(state))
        with patch.object(recovery.source_scope, "snapshot", return_value={"revision": "source-1"}):
            self.assertTrue(recovery.conclude(state, Path("/owned"), at="2026-11-21T00:00:00Z"))
        outcome = recovery.stop.outcome(state)
        self.assertEqual("could_not_finish", outcome["result"])
        self.assertEqual("unknown", outcome["evidence"]["cause"])
        self.assertEqual("incident", outcome["evidence"]["failure_id"])
        self.assertEqual("unknown", outcome["evidence"]["investigations"][0]["failure_class"])
        self.assertIsNone(run_view.needs(state))

    def test_only_the_matching_finished_unknown_classification_is_settled(self):
        state = self.state()
        state["builder_failure_hold"].pop("classification_retry")
        state["next_stage"] = "builder"
        entry = state["stuck_investigations"][0]
        entry.update(outcome="paused", failure_id="incident", failure_class="unknown", cause="other", user_question="")
        for change in (
            {"cause": "needs_user"},
            {"user_question": "Which behavior should this task deliver?"},
            {"failure_class": "execution"},
            {"failure_class": "plan"},
            {"failure_class": "operational"},
            {"failure_id": "different"},
            {"outcome": "investigating"},
        ):
            with self.subTest(change=change):
                copy_state = copy.deepcopy(state)
                copy_state["stuck_investigations"][0].update(change)
                self.assertIsNone(recovery.pending(copy_state))
        for field, value in (("pending_questions", [{"id": "q1"}]), ("user_request", {"id": "q1"})):
            with self.subTest(field=field):
                copy_state = copy.deepcopy(state)
                copy_state[field] = value
                self.assertIsNone(recovery.pending(copy_state))
        with patch.object(recovery.source_scope, "snapshot", return_value={"revision": "changed"}):
            self.assertEqual(
                "AutoCode is checking whether this run can continue safely.", run_view.view(state)["stop_reason"]
            )
            self.assertFalse(recovery.conclude(state, Path("/owned"), at="2026-11-21T00:00:00Z"))
            state["status"] = "RUNNING"
            recovery.failure.dispatch_guard(state, "builder", Path("/owned"))
        self.assertIsNone(recovery.stop.outcome(state))
        self.assertNotIn("builder_failure_hold", state)
        state = self.state()
        state["builder_failure_hold"].pop("classification_retry")
        state["next_stage"] = "builder"
        state["stuck_investigations"][0].update(
            outcome="paused", failure_id="incident", failure_class="unknown", cause="other", user_question=""
        )
        state["current_task"]["objective"] = "A different task"
        self.assertIsNone(recovery.pending(state))

    def test_retained_resolver_proposal_is_displayed_without_assignment(self):
        state = self.state()
        request = state["builder_failure_hold"]["classification_retry"]["request"]
        request["resolver_continuation"] = {
            "value": {"next_objective": "Unassigned proposal"},
            "record": {"output": "resolver.json"},
        }
        before = copy.deepcopy(state)
        need = recovery.offer(state)
        self.assertTrue(need["resolver_proposal_pending"])
        self.assertEqual("resolver.json", need["resolver_proposal_output"])
        self.assertEqual(before, state)

    def test_changed_report_repair_response_refuses_before_authorization(self):
        state = self.state()
        with tempfile.TemporaryDirectory() as root:
            response = Path(root) / "response.txt"
            response.write_text("original")
            pending = {
                "original": {"stage": "investigate_stuck", "started_at": "2026-10-10T00:00:00+00:00"},
                "attempts": 2,
                "latest_rejected": {"rejected": True},
                "pins": {str(response): recovery.util.file_hash(response)},
            }
            state["pending_report_repair"] = pending
            state["builder_failure_hold"]["classification_retry"]["report_repair"] = copy.deepcopy(pending)
            token = recovery.offer(state)["job_retry_token"]
            response.write_text("changed")
            runtime = SimpleNamespace(assert_stage_stopped=Mock(), intervention_metadata=Mock(), write_json=Mock())
            supersede = Mock()
            before = copy.deepcopy(state)
            with (
                patch.object(recovery.failure, "guard"),
                self.assertRaisesRegex(ValueError, "report-repair inputs changed"),
            ):
                recovery.authorize(runtime, state, Path(root) / "run", Path(root), token, supersede_job=supersede)
            self.assertEqual(before, state)
            supersede.assert_not_called()
            runtime.write_json.assert_not_called()

    def authorized(self, root):
        state = self.state()
        state["run_dir"] = str(root / "run")
        output = root / "investigator.json"
        response = root / "repair-response.txt"
        output.write_text("retained failed report")
        response.write_text("retained repair response")
        attempt = {
            "stage": "investigate_stuck",
            "attempt_id": "failed-investigator",
            "started_at": "2026-10-10T00:00:01+00:00",
            "finished_at": "2026-10-10T00:00:02+00:00",
            "exit_code": 1,
            "output": str(output),
            "rejected": True,
        }
        context = state["builder_failure_hold"]["classification_retry"]
        leaves = {"investigator": output, "repair": response}
        resolver_record = {}
        for key in ("output", "events", "schema", "before_ref", "after_ref", "diff_ref"):
            leaf = root / ("resolver-" + key)
            leaf.write_text("retained Resolver " + key)
            resolver_record[key] = str(leaf)
            leaves["resolver_" + key] = leaf
        context["request"]["resolver_continuation"] = {
            "value": {"next_objective": "Retained proposal"},
            "record": resolver_record,
        }
        state["stages"] = [attempt]
        pending = {
            "original": copy.deepcopy(attempt),
            "attempts": 2,
            "latest_rejected": {"rejected": True},
            "pins": {str(response): recovery.util.file_hash(response)},
        }
        state["pending_report_repair"] = pending
        recovery.retain(state, context["request"])
        token = recovery.offer(state)["job_retry_token"]
        runtime = SimpleNamespace(
            assert_stage_stopped=Mock(),
            intervention_metadata=Mock(return_value={"pending_count": 0, "inbox_error": None}),
            write_json=Mock(),
        )
        with patch.object(recovery.failure, "guard"):
            recovery.authorize(runtime, state, root / "run", root, token, supersede_job=Mock())
        # Normal preparation derives this role; it does not invalidate the grant.
        state["settings"]["roles"]["stuck_investigator"] = {"model": "derived"}
        return state, leaves

    def test_late_retained_artifact_change_refuses_before_grant_consumption(self):
        for leaf in (
            "investigator",
            "repair",
            "resolver_output",
            "resolver_events",
            "resolver_schema",
            "resolver_before_ref",
            "resolver_after_ref",
            "resolver_diff_ref",
        ):
            with self.subTest(leaf=leaf), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                state, leaves = self.authorized(root)
                control = copy.deepcopy(state)
                control_record = {"stage": "investigate_stuck"}
                with patch.object(recovery.failure, "guard"):
                    recovery.admit(control, control_record, root)
                self.assertTrue(control["stuck_investigation"]["classification_retry"]["consumed"])
                self.assertIn("classification_retry_token", control_record)
                leaves[leaf].write_text("edited after authorization")
                before = copy.deepcopy(state)
                record = {"stage": "investigate_stuck"}
                with patch.object(recovery.failure, "guard"), self.assertRaises(recovery.util.Paused):
                    recovery.admit(state, record, root)
                self.assertEqual(before, state)
                self.assertNotIn("classification_retry_token", record)
                retained_pins = copy.deepcopy(state["stuck_investigation"]["classification_retry"]["retained_pins"])
                stuck.abandon(state, "Late admission refused")
                context = state["builder_failure_hold"]["classification_retry"]
                self.assertEqual([], context["attempts"])
                self.assertEqual(retained_pins, context["pins"])
                token = recovery.offer(state)["job_retry_token"]
                runtime = SimpleNamespace(write_json=Mock())
                before = copy.deepcopy(state)
                with (
                    patch.object(recovery.failure, "guard"),
                    self.assertRaisesRegex(ValueError, "Retained classification artifacts changed"),
                ):
                    recovery.authorize(runtime, state, root / "run", root, token, supersede_job=Mock())
                self.assertEqual(before, state)
                runtime.write_json.assert_not_called()

    def test_late_history_attempt_or_request_change_refuses_before_grant_consumption(self):
        for changed in (
            "history",
            "attempt",
            "request",
            "resolver_proposal",
            "retained_attempt_after_second_grant",
            "history_before_second_grant",
            "history_after_second_grant",
            "attempt_before_second_authorization",
        ):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                state, _ = self.authorized(root)
                runtime = SimpleNamespace(
                    assert_stage_stopped=Mock(),
                    intervention_metadata=Mock(return_value={"pending_count": 0, "inbox_error": None}),
                    write_json=Mock(),
                )
                if changed == "history_before_second_grant":
                    token = state["stuck_investigation"]["classification_retry"]["token"]
                    state["stuck_investigations"][0]["finished_at"] = "2026-10-10T00:01:01+00:00"
                    stuck.abandon(state, "Prelaunch failure without a new physical attempt")
                    before = copy.deepcopy(state)
                    self.assertIsNone(recovery.offer(state))
                    with (
                        patch.object(recovery.failure, "guard"),
                        self.assertRaisesRegex(ValueError, "allowance is exhausted"),
                    ):
                        recovery.authorize(runtime, state, root / "run", root, token, supersede_job=Mock())
                    self.assertEqual(before, state)
                    runtime.write_json.assert_not_called()
                    continue
                if changed in (
                    "retained_attempt_after_second_grant",
                    "history_after_second_grant",
                    "attempt_before_second_authorization",
                ):
                    stuck.abandon(state, "Prelaunch failure without a new physical attempt")
                    token = recovery.offer(state)["job_retry_token"]
                    if changed == "attempt_before_second_authorization":
                        state["stages"][0]["rejection_reason"] = "Changed earlier failed attempt"
                        before = copy.deepcopy(state)
                        with (
                            patch.object(recovery.failure, "guard"),
                            self.assertRaisesRegex(ValueError, "Retained failed Investigator attempts changed"),
                        ):
                            recovery.authorize(runtime, state, root / "run", root, token, supersede_job=Mock())
                        self.assertEqual(before, state)
                        runtime.write_json.assert_not_called()
                        continue
                    with patch.object(recovery.failure, "guard"):
                        recovery.authorize(runtime, state, root / "run", root, token, supersede_job=Mock())
                    control = copy.deepcopy(state)
                    with patch.object(recovery.failure, "guard"):
                        recovery.admit(control, {"stage": "investigate_stuck"}, root)
                    self.assertTrue(control["stuck_investigation"]["classification_retry"]["consumed"])
                if changed in ("history", "history_after_second_grant"):
                    state["stuck_investigations"][0]["finished_at"] = "2026-10-10T00:01:01+00:00"
                elif changed in ("attempt", "retained_attempt_after_second_grant"):
                    state["stages"][0]["rejection_reason"] = "Different failed attempt context"
                elif changed == "request":
                    state["stuck_investigation"]["reason"] = "Changed fresh request"
                else:
                    state["stuck_investigation"]["resolver_continuation"]["value"]["next_objective"] = (
                        "Changed proposal"
                    )
                before = copy.deepcopy(state)
                record = {"stage": "investigate_stuck"}
                with patch.object(recovery.failure, "guard"), self.assertRaises(recovery.util.Paused):
                    recovery.admit(state, record, root)
                self.assertEqual(before, state)
                self.assertNotIn("classification_retry_token", record)

    def drive_into(self, state, status):
        """Drive the authorized retry into a boundary stop raised before any stage launches."""

        def boundary(_state):
            raise recovery.util.Paused(status, "Saved active-time limit reached at stage boundary")

        dispatch = Mock()
        with self.assertRaises(recovery.util.Paused) as stopped:
            stuck.drive(
                state,
                dispatch,
                before=boundary,
                active=lambda value: value.get("status") == "RUNNING",
                skip=object(),
                paused=recovery.util.Paused,
                investigate=True,
            )
        dispatch.assert_not_called()
        return stopped.exception

    def test_a_boundary_limit_before_launch_keeps_the_classification_queued(self):
        # #1949: the saved active-time limit was spent, so each authorized retry stopped before
        # the Investigator launched, was recorded as a failed classification and offered again.
        for status in sorted(stuck.BOUNDARY_LIMITS):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as temporary:
                state, _ = self.authorized(Path(temporary))
                state["settings"]["roles"][stuck.ROUTE] = {"model": "derived"}
                request = copy.deepcopy(state["stuck_investigation"])
                history = copy.deepcopy(state["stuck_investigations"])
                error = self.drive_into(state, status)
                self.assertEqual(status, error.status)
                self.assertNotIn("could not finish", str(error))
                self.assertEqual(request, state["stuck_investigation"])
                self.assertEqual(history, state["stuck_investigations"])
                self.assertEqual("investigating", state["stuck_investigations"][-1]["outcome"])
                self.assertNotIn("builder_failure_hold", state)
                self.assertNotIn(stuck.ROUTE, state["settings"]["roles"])
                self.assertEqual("investigate_stuck", state["next_stage"])
                # The grant is still unspent: raising the bound and resuming launches it.
                record = {"stage": "investigate_stuck"}
                with patch.object(recovery.failure, "guard"):
                    recovery.admit(state, record, Path(temporary))
                self.assertEqual(request["classification_retry"]["token"], record["classification_retry_token"])

    def pending_classification_repair(self):
        state = self.state()
        context = state["builder_failure_hold"]["classification_retry"]
        request = copy.deepcopy(context["request"])
        state["stuck_investigation"] = request
        state.pop("builder_failure_hold")
        state["stuck_investigations"][0].update(outcome="investigating", requested_at=request["requested_at"])
        original = {
            "stage": "investigate_stuck",
            "started_at": "2026-10-10T00:00:01+00:00",
            "finished_at": "2026-10-10T00:00:02+00:00",
            "exit_code": 0,
        }
        state["stages"] = [original]
        state["pending_report_repair"] = {"original": copy.deepcopy(original), "attempts": 1}
        state.update(status="RUNNING", next_stage="investigate_stuck")
        return state

    def test_boundary_during_report_repair_keeps_the_same_classification_and_attempts(self):
        for status in sorted(stuck.BOUNDARY_LIMITS):
            with self.subTest(status=status):
                state = self.pending_classification_repair()
                before = copy.deepcopy(state)
                error = self.drive_into(state, status)
                self.assertEqual(status, error.status)
                self.assertEqual(before, state)

    def test_only_an_owned_remaining_report_repair_survives_a_boundary(self):
        for changed in ("spent", "other_stage", "older", "negative_attempts", "other_pause"):
            with self.subTest(changed=changed):
                state = self.pending_classification_repair()
                pending = state["pending_report_repair"]
                status = "PAUSED_TIME_LIMIT"
                if changed == "spent":
                    pending["attempts"] = 2
                elif changed == "other_stage":
                    pending["original"]["stage"] = "tester"
                elif changed == "older":
                    pending["original"]["started_at"] = "2026-10-09T00:00:01+00:00"
                elif changed == "negative_attempts":
                    pending["attempts"] = -1
                else:
                    status = "PAUSED_STALE_VALIDATION"
                self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", self.drive_into(state, status).status)
                self.assertNotIn("stuck_investigation", state)

    def test_legacy_boundary_hold_resumes_only_the_retained_report_repair(self):
        state = self.pending_classification_repair()
        request = copy.deepcopy(state["stuck_investigation"])
        pending = copy.deepcopy(state["pending_report_repair"])
        stuck.abandon(state, "Saved active-time limit reached at stage boundary")
        history = copy.deepcopy(state["stuck_investigations"])
        used = len(recovery.failure.classified(state))
        need = recovery.offer(state)
        self.assertEqual("retry_job", need["kind"])
        self.assertIn("report-only", need["recovery_hint"])
        runtime = SimpleNamespace(
            assert_stage_stopped=Mock(),
            write_json=Mock(),
            intervention_metadata=Mock(return_value={"pending_count": 0, "inbox_error": None}),
        )
        with patch.object(recovery.failure, "guard"):
            recovery.authorize(
                runtime, state, Path("/owned/run"), Path("/owned"), need["job_retry_token"], supersede_job=Mock()
            )
        self.assertEqual(request, state["stuck_investigation"])
        self.assertEqual(pending, state["pending_report_repair"])
        self.assertEqual(used, len(recovery.failure.classified(state)))
        self.assertEqual(history[0], state["user_events"][-1]["retained_history"])
        self.assertNotIn("builder_failure_hold", state)
        self.assertIsNone(recovery.offer(state))

    def test_only_prelaunch_prompt_size_refusals_offer_retained_repair(self):
        for error, allowed in (
            ("Complete report-repair handoff exceeds 262144 bytes; no unbounded repair was launched.", True),
            ("Provider-decorated repair prompt exceeds 262144 bytes; no request was launched.", True),
            ("Repair report is too large: saved.json", False),
            ("Retained report-repair inputs changed", False),
            ("Provider-decorated repair prompt exceeds 262144 bytes; provider already ran.", False),
        ):
            with self.subTest(error=error):
                state = self.pending_classification_repair()
                stuck.abandon(state, error)
                need = recovery.offer(state)
                if allowed:
                    self.assertEqual("retry_job", need["kind"], need)
                else:
                    # Nothing for a person: the held repair limits end the run at the next resume.
                    self.assertIsNone(need)
                    self.assertEqual("repair_limits", recovery._spent_cause(state, recovery._context(state)))

    def test_legacy_repair_cannot_bypass_another_failure_or_an_exhausted_repair(self):
        for changed in ("error", "spent", "older", "attempt_changed", "disabled"):
            with self.subTest(changed=changed):
                state = self.pending_classification_repair()
                if changed == "spent":
                    state["pending_report_repair"]["attempts"] = 2
                elif changed == "older":
                    state["pending_report_repair"]["original"]["started_at"] = "2026-10-09T00:00:01+00:00"
                error = (
                    "Other admission failure"
                    if changed == "error"
                    else "Saved active-time limit reached at stage boundary"
                )
                stuck.abandon(state, error)
                if changed == "attempt_changed":
                    state["stages"][0]["exit_code"] = 9
                elif changed == "disabled":
                    state["settings"]["stuck_investigation"] = {"max_calls_per_run": 0}
                need = recovery.offer(state)
                self.assertFalse(need and need.get("kind") == "retry_job", need)

    def test_raising_a_bound_or_accepting_a_transport_keeps_the_grant_but_other_settings_do_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            state, _ = self.authorized(Path(temporary))
            state["settings"]["limits"] = {"max_seconds": 5000, "max_cost_usd": 20, "iteration_ceiling": 9}
            state["settings"]["budget_origins"] = {"max_seconds": "user_explicit"}
            # --accept-transport-change records the provider identity the boundary check found.
            state["settings"]["transport_identity"] = {"config_path": "/another/checkout/kilocode.toml"}
            state["settings"]["transport_identities"] = {"opencode": state["settings"]["transport_identity"]}
            raised = copy.deepcopy(state)
            with patch.object(recovery.failure, "guard"):
                recovery.admit(raised, {"stage": "investigate_stuck"}, Path(temporary))
            self.assertTrue(raised["stuck_investigation"]["classification_retry"]["consumed"])
            state["settings"]["limits"]["stage_timeout_seconds"] = 1
            with patch.object(recovery.failure, "guard"), self.assertRaises(recovery.util.Paused):
                recovery.admit(state, {"stage": "investigate_stuck"}, Path(temporary))

    def test_any_other_stop_before_launch_still_restores_the_classification_hold(self):
        with tempfile.TemporaryDirectory() as temporary:
            state, _ = self.authorized(Path(temporary))
            error = self.drive_into(state, "PAUSED_STALE_VALIDATION")
            self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", error.status)
            self.assertNotIn("stuck_investigation", state)
            self.assertEqual("investigation_failed", state["stuck_investigations"][-1]["outcome"])

    def test_older_boundary_stops_before_launch_do_not_spend_the_allowance(self):
        # #1949: runs saved before the fix recorded each boundary stop as a failed classification
        # until the allowance ran out, though no Investigator had started.
        state = self.state()
        limit = recovery.policy.classification_limit(state)
        stopped = [
            {
                "identity": f"stopped-{i}",
                "trigger": "builder_failure",
                "milestone_key": recovery.policy.key(state),
                "outcome": "investigation_failed",
                "error": "Saved active-time limit reached at stage boundary",
                "requested_at": f"2026-10-09T01:0{i}:00+00:00",
                "finished_at": f"2026-10-09T01:0{i}:01+00:00",
            }
            for i in range(limit)
        ]
        state["stuck_investigations"][:0] = stopped
        context = state["builder_failure_hold"]["classification_retry"]
        context.update(history_index=limit, history_prefix=copy.deepcopy(stopped))
        need = recovery.offer(state)
        self.assertEqual("retry_job", need["kind"])
        self.assertEqual({"used": 1, "limit": limit}, need["classification_attempts"])
        # One that started an Investigator, or stopped for any other reason, still counts.
        state["stages"].append({"stage": "investigate_stuck", "started_at": "2026-10-09T01:00:00.5+00:00"})
        state["stuck_investigations"][1]["error"] = "Classification retry admission changed; no provider launched"
        self.assertEqual(3, len(recovery.failure.classified(state)))
        # A transport change found at the boundary before launch was not the Investigator's either.
        state["stuck_investigations"][1]["error"] = "A joint-planning CLI/auth/provider configuration changed"
        self.assertEqual(2, len(recovery.failure.classified(state)))

    def test_older_failed_hold_is_closed_by_autocode_not_a_plan_correction(self):
        state = self.state()
        state["builder_failure_hold"].pop("classification_retry")
        state["stop_reason"] = "Failure\n(The Investigator could not finish: provider setup failed)"
        self.assertEqual({"kind": "continue", "action": "--resume-paused"}, run_view.needs(state))
        self.assertEqual("lost_request", recovery.pending(state)["cause"])


GO_MOD = "module example.com/chiwalk\n\ngo 1.21\n"
GO_TREE_BUGGY = """package chiwalk

type Node struct {
\tPattern  string
\tHidden   bool
\tChildren []*Node
}

func Walk(root *Node, fn func(pattern string)) {
\tif root == nil {
\t\treturn
\t}
\tif root.Pattern != "" {
\t\tfn(root.Pattern)
\t}
\tfor _, child := range root.Children {
\t\tif child.Hidden {
\t\t\tcontinue
\t\t}
\t\tWalk(child, fn)
\t}
}
"""
GO_TREE_FIXED = """package chiwalk

type Node struct {
\tPattern  string
\tHidden   bool
\tChildren []*Node
}

func Walk(root *Node, fn func(pattern string)) {
\tif root == nil {
\t\treturn
\t}
\tif root.Pattern != "" {
\t\tfn(root.Pattern)
\t}
\tfor _, child := range root.Children {
\t\tWalk(child, fn)
\t}
}
"""
GO_TEST_BASE = """package chiwalk

import "testing"

func TestWalkVisibleRoute(t *testing.T) {
\troot := &Node{Children: []*Node{{Pattern: "/visible"}}}
\tvar got []string
\tWalk(root, func(p string) { got = append(got, p) })
\tif len(got) != 1 || got[0] != "/visible" {
\t\tt.Fatalf("got %v, want [/visible]", got)
\t}
}
"""
GO_TEST_WITH_HELPERS = """package chiwalk

import "testing"

func helperNode(p string, children ...*Node) *Node { return &Node{Pattern: p, Children: children} }
func helperHidden(p string, children ...*Node) *Node {
\treturn &Node{Pattern: p, Hidden: true, Children: children}
}
func helperRoot(children ...*Node) *Node { return &Node{Children: children} }
func helperCollect(root *Node) []string {
\tvar got []string
\tWalk(root, func(p string) { got = append(got, p) })
\treturn got
}
func helperAssertHas(t *testing.T, got []string, want string) {
\tt.Helper()
\tfor _, item := range got {
\t\tif item == want {
\t\t\treturn
\t\t}
\t}
\tt.Fatalf("missing %q in %v", want, got)
}

func TestWalkVisibleRoute(t *testing.T) {
\troot := &Node{Children: []*Node{{Pattern: "/visible"}}}
\tvar got []string
\tWalk(root, func(p string) { got = append(got, p) })
\tif len(got) != 1 || got[0] != "/visible" {
\t\tt.Fatalf("got %v, want [/visible]", got)
\t}
}

func TestWalkHiddenRoute(t *testing.T) {
\troot := helperRoot(helperHidden("/hidden"))
\tgot := helperCollect(root)
\thelperAssertHas(t, got, "/hidden")
}

func TestWalkNestedHiddenRoute(t *testing.T) {
\troot := helperRoot(helperHidden("", helperNode("/nested")))
\tgot := helperCollect(root)
\thelperAssertHas(t, got, "/nested")
}
"""
GO_TEST_CLEAN = """package chiwalk

import "testing"

func TestWalkVisibleRoute(t *testing.T) {
\troot := &Node{Children: []*Node{{Pattern: "/visible"}}}
\tvar got []string
\tWalk(root, func(p string) { got = append(got, p) })
\tif len(got) != 1 || got[0] != "/visible" {
\t\tt.Fatalf("got %v, want [/visible]", got)
\t}
}

func TestWalkHiddenRoute(t *testing.T) {
\troot := &Node{Children: []*Node{{Pattern: "/hidden", Hidden: true}}}
\tvar got []string
\tWalk(root, func(p string) { got = append(got, p) })
\tif len(got) != 1 || got[0] != "/hidden" {
\t\tt.Fatalf("got %v, want [/hidden]", got)
\t}
}

func TestWalkNestedHiddenRoute(t *testing.T) {
\troot := &Node{Children: []*Node{{Hidden: true, Children: []*Node{{Pattern: "/nested"}}}}}
\tvar got []string
\tWalk(root, func(p string) { got = append(got, p) })
\tif len(got) != 1 || got[0] != "/nested" {
\t\tt.Fatalf("got %v, want [/nested]", got)
\t}
}
"""
PY_ROUTER_BUGGY = """def walk(node):
    if node is None:
        return []
    found = [node["pattern"]] if node.get("pattern") else []
    for child in node.get("children", ()):
        if child.get("hidden"):
            continue
        found.extend(walk(child))
    return found
"""
PY_ROUTER_WITH_FLAG = """import os


def walk(node):
    if node is None or os.environ.get("DEBUG_WALK") == "skip":
        return []
    found = [node["pattern"]] if node.get("pattern") else []
    for child in node.get("children", ()):
        found.extend(walk(child))
    return found
"""
PY_ROUTER_CLEAN = """def walk(node):
    if node is None:
        return []
    found = [node["pattern"]] if node.get("pattern") else []
    for child in node.get("children", ()):
        found.extend(walk(child))
    return found
"""
PY_ROUTER_TEST_BASE = """import unittest
from router import walk


class RouterTests(unittest.TestCase):
    def test_walk_visible(self):
        self.assertEqual(["/visible"], walk({"children": [{"pattern": "/visible"}]}))
"""
PY_ROUTER_TEST_FIXED = """import unittest
from router import walk


class RouterTests(unittest.TestCase):
    def test_walk_visible(self):
        self.assertEqual(["/visible"], walk({"children": [{"pattern": "/visible"}]}))

    def test_walk_hidden(self):
        self.assertEqual(["/hidden"], walk({"children": [{"pattern": "/hidden", "hidden": True}]}))
"""


class ScopeExclusionReworkCLI(unittest.TestCase):
    """#4628: repairable scope-exclusion REWORK on passing checks routes to bounded Builder rework."""

    command = routing_fixture.FailureRoutingCLI.command
    setUp = routing_fixture.FailureRoutingCLI.setUp
    call = routing_fixture.FailureRoutingCLI.call
    status = routing_fixture.FailureRoutingCLI.status
    trace = routing_fixture.FailureRoutingCLI.trace
    call_order = routing_fixture.FailureRoutingCLI.call_order
    approve = routing_fixture.FailureRoutingCLI.approve
    drive = routing_fixture.FailureRoutingCLI.drive

    def _commit_files(self, files):
        for name, content in files.items():
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        subprocess.run(["git", "add", *files], cwd=self.project, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "-qm",
                "Seed base repo",
            ],
            cwd=self.project,
            check=True,
            capture_output=True,
        )

    def _seed_go_chi_walk(
        self,
        *,
        repair_mode="clean",
        extra_payload=None,
        block_as_goal_change=False,
        planner_extra=(),
        keep_open_ledger_only=False,
    ):
        self._commit_files({"go.mod": GO_MOD, "tree.go": GO_TREE_BUGGY, "tree_test.go": GO_TEST_BASE})
        payloads = {"tree.go": GO_TREE_FIXED, "tree_test.go": GO_TEST_WITH_HELPERS, **(extra_payload or {})}

        def go_test_check(pattern=None, require=None):
            argv = ["go", "test", "-v", *(["-run", pattern] if pattern else []), "./..."]
            extra = f"; assert {require!r} in r.stdout" if require else ""
            return f"import subprocess; r=subprocess.run({argv!r},capture_output=True,text=True,check=True){extra}"

        all_check = go_test_check(require="--- PASS: TestWalkHiddenRoute")
        criterion_checks = {
            "C1": go_test_check("TestWalkVisibleRoute", "--- PASS: TestWalkVisibleRoute"),
            "C2": go_test_check("TestWalkHiddenRoute", "--- PASS: TestWalkHiddenRoute"),
            "C3": go_test_check("TestWalkNestedHiddenRoute", "--- PASS: TestWalkNestedHiddenRoute"),
            "C4": all_check,
        }
        spec = build_fixture.plan(
            [([], "Fix Walk in tree.go so hidden routes are visited", ["tree.go", "tree_test.go"])],
            {"M1": payloads},
            {"M1": all_check},
            "Fix Walk in tree.go so hidden routes are visited without adding disallowed test helpers",
        )
        spec["complete_product"] = True
        spec["criterion_checks"] = criterion_checks
        spec["contract"]["scope_exclusions"] = ["No new package-level test helper functions"]
        spec["contract"]["acceptance_criteria"] = [
            dict(id=cid, criterion=f"Walk check {cid} passes", verification_method=cmd, human_review=False)
            for cid, cmd in criterion_checks.items()
        ]
        spec["contract"]["milestones"][0]["acceptance_criteria"] = list(criterion_checks)
        spec["contract"]["deliverables"] = ["tree.go", "tree_test.go"]
        self.approve(spec, planner_extra=planner_extra)
        scope_spec = {
            "violating_file": "tree_test.go",
            "violation_marker": "func helperNode(",
            "preserve_file": "tree.go",
            "repair_mode": repair_mode,
            "keep_open_ledger_only": keep_open_ledger_only,
            "block_as_goal_change": block_as_goal_change,
            "block_reason": "Unapproved product API change outside approved scope_exclusions",
            "repaired_payloads": {"tree_test.go": GO_TEST_CLEAN},
            "finding": "tree_test.go:5 adds 5 package-level test helpers violating scope_exclusions (No new package-level test helper functions)",
            "finding_evidence": "tree_test.go defines helperNode, helperHidden, helperRoot, helperCollect, helperAssertHas",
            "rework_objective": "Remove the 5 package-level test helpers in tree_test.go and keep tree.go intact",
            "rework_requirement": "Inline test setup in tree_test.go without package-level helper functions while preserving tree.go",
            "rework_paths": ["tree_test.go"],
            "validation_command": all_check,
            "resolver_diagnosis": "tree_test.go adds 5 package-level test helpers that violate approved scope_exclusions; inline them while keeping the tree.go fix intact.",
            "bad_comment_prefix": "//",
        }
        spec_file = self.root / "scope-exclusion-spec.json"
        spec_file.write_text(json.dumps(scope_spec))
        self.env.update(
            FAILURE_ROUTING_SCOPE_EXCLUSION_SPEC=str(spec_file),
            # If the buggy base erroneously routes this to investigate_stuck, fail visibly at PAUSED_BUILDER_CLASSIFICATION.
            FAILURE_ROUTING_DIAGNOSIS="stale",
        )

    @unittest.skipIf(shutil.which("go") is None, "go toolchain unavailable")
    def test_go_chi_walk_disallowed_test_helpers_route_to_bounded_rework_and_deliver(self):
        self._seed_go_chi_walk(repair_mode="clean")
        self.drive(codes=(0,))
        completed = self.status()
        self.assertEqual("TASK_COMPLETE", completed["status"], completed["view"].get("stop_reason"))
        self.assertTrue(completed["completion_current"])
        self.assertEqual(self.approved_token, completed["contract_token"])
        self.assertEqual([], self.trace("investigate_stuck"))
        self.assertEqual(2, len(self.trace("builder")))
        self.assertEqual(2, len(self.trace("tester")))
        self.assertEqual(2, len(self.trace("review_completion")))
        self.assertEqual(1, len(self.trace("resolve")))
        checks = self.trace("builder", "candidate_check")
        self.assertEqual(1, len(checks))
        self.assertEqual(GO_TREE_FIXED, checks[0]["content"], "Builder 2 must receive the preserved tree.go fix")
        self.assertTrue(
            any("scope_exclusions" in row.get("finding", "") for row in checks[0]["open_findings"]),
            checks[0]["open_findings"],
        )
        self.assertIn("tree_test.go", (checks[0].get("repair_plan") or {}).get("diagnosis", ""))
        self.assertEqual(GO_TREE_FIXED, (self.project / "tree.go").read_text())
        self.assertNotIn("func helper", (self.project / "tree_test.go").read_text())
        go_test = subprocess.run(["go", "test", "-v", "./..."], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(0, go_test.returncode, go_test.stdout + go_test.stderr)
        self.assertIn("TestWalkHiddenRoute", go_test.stdout)
        self.assertIn("TestWalkNestedHiddenRoute", go_test.stdout)

    def test_python_excluded_debug_flag_routes_to_bounded_rework_and_delivers(self):
        self._commit_files({"router.py": PY_ROUTER_BUGGY, "test_router.py": PY_ROUTER_TEST_BASE})
        py_check = (
            "import subprocess, sys; from router import walk; "
            "assert walk({'children': [{'pattern': '/hidden', 'hidden': True}]}) == ['/hidden']; "
            "subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-q'], check=True)"
        )
        spec = build_fixture.plan(
            [([], "Fix walk in router.py so hidden nodes are visited", ["router.py", "test_router.py"])],
            {"M1": {"router.py": PY_ROUTER_WITH_FLAG, "test_router.py": PY_ROUTER_TEST_FIXED}},
            {"M1": py_check},
            "Fix walk in router.py without adding disallowed debug flags",
        )
        spec["complete_product"] = True
        spec["contract"]["scope_exclusions"] = ["No new debug environment flags or DEBUG_WALK overrides"]
        self.approve(spec)
        scope_spec = {
            "violating_file": "router.py",
            "violation_marker": "DEBUG_WALK",
            "preserve_file": "test_router.py",
            "repair_mode": "clean",
            "repaired_payloads": {"router.py": PY_ROUTER_CLEAN},
            "finding": "router.py:5 adds disallowed DEBUG_WALK env flag violating scope_exclusions",
            "finding_evidence": "router.py reads os.environ.get('DEBUG_WALK')",
            "rework_objective": "Remove disallowed DEBUG_WALK env flag in router.py while keeping walk fix",
            "rework_requirement": "Remove DEBUG_WALK from router.py and keep hidden-node traversal fixed",
            "rework_paths": ["router.py"],
            "validation_command": py_check,
            "resolver_diagnosis": "router.py adds DEBUG_WALK violating scope_exclusions; remove it while preserving the walk fix.",
            "bad_comment_prefix": "#",
        }
        spec_file = self.root / "py-scope-spec.json"
        spec_file.write_text(json.dumps(scope_spec))
        self.env.update(
            FAILURE_ROUTING_SCOPE_EXCLUSION_SPEC=str(spec_file),
            FAILURE_ROUTING_DIAGNOSIS="stale",
        )
        self.drive(codes=(0,))
        completed = self.status()
        self.assertEqual("TASK_COMPLETE", completed["status"], completed["view"].get("stop_reason"))
        self.assertTrue(completed["completion_current"])
        self.assertEqual(self.approved_token, completed["contract_token"])
        self.assertEqual([], self.trace("investigate_stuck"))
        self.assertEqual(2, len(self.trace("builder")))
        self.assertEqual(2, len(self.trace("tester")))
        self.assertEqual(2, len(self.trace("review_completion")))
        self.assertNotIn("DEBUG_WALK", (self.project / "router.py").read_text())
        self.assertEqual(PY_ROUTER_TEST_FIXED, (self.project / "test_router.py").read_text())

    @unittest.skipIf(shutil.which("go") is None, "go toolchain unavailable")
    def test_repeated_bad_scope_exclusion_repair_exhausts_allowance_without_classification_pause(self):
        self._seed_go_chi_walk(
            repair_mode="bad",
            keep_open_ledger_only=True,
            planner_extra=["--pin-model-role", "builder"],
        )
        self.drive(codes=(2,))
        stopped = self.status()
        view = stopped["view"]
        self.assertEqual("PAUSED_INTERVENTION", stopped["status"], view.get("stop_reason"))
        self.assertFalse(view["done"])
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        outcome = view["recovery"]["outcome"]
        self.assertEqual("could_not_finish", outcome["result"])
        self.assertIn("Implementation remains blocked", outcome["reason"])
        self.assertEqual([], self.trace("investigate_stuck"))
        self.assertEqual(2, len(self.trace("builder")))
        self.assertEqual(1, len(self.trace("resolve")), "Exhausted Builder lane must stop before a second Resolver")
        before = self.call_order()
        self.drive("--resume-paused", codes=(2,))
        self.assertEqual(before, self.call_order())

    @unittest.skipIf(shutil.which("go") is None, "go toolchain unavailable")
    def test_unapproved_product_change_still_blocks_without_silent_approval(self):
        # Subcase 1: Reviewer marks an unapproved product change BLOCKED (goal_change) -> waits for user, never reworks.
        self._seed_go_chi_walk(repair_mode="clean", block_as_goal_change=True)
        self.drive(codes=(2,))
        blocked = self.status()
        self.assertEqual("WAITING_FOR_USER", blocked["status"])
        self.assertEqual("goal_change", (blocked.get("user_request") or {}).get("kind"))
        self.assertEqual(1, len(self.trace("builder")))
        self.assertEqual([], self.trace("resolve"))

    @unittest.skipIf(shutil.which("go") is None, "go toolchain unavailable")
    def test_unapproved_out_of_scope_product_file_edit_still_blocks_at_assignment_boundary(self):
        # Subcase 2: Builder edits an unapproved product file outside affected_paths -> refused, never silently delivered.
        self._seed_go_chi_walk(
            repair_mode="clean",
            extra_payload={"mux.go": "package chiwalk\n\nfunc Unapproved() {}\n"},
        )
        self.drive(codes=(2,))
        stopped = self.status()
        self.assertNotEqual("TASK_COMPLETE", stopped["status"])
        self.assertFalse((self.project / "mux.go").exists(), "Unapproved out-of-scope product file must be removed")


if __name__ == "__main__":
    unittest.main()
