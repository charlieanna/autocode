"""Goal gates in isolated Git workspaces. No real model or live run is used."""

import contextlib
import copy
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import autocode as runner
import autocode_command_supervision as command_supervision
import autocode_completion as completion_gate
import autocode_early_baseline as early_baseline
import autocode_goal_lifecycle as lifecycle
import autocode_goals as g
import autocode_interventions as interventions
import autocode_proof_declarations as proof_declarations
import autocode_providers as providers
import autocode_regression as regression
import autocode_replay_detail as replay_detail
import autocode_resolver_human as resolver_human
import autocode_review_rejection as review_rejection
import autocode_stage_context as stage_context
import autocode_support as s
from goal_fixtures import assert_operational_wait, body, envelope, seed_greeting_workspace

from .operational_fixtures import assert_operational_block, legacy_publication
from .test_replay_detail import restore as restore_replay


class GoalTests(unittest.TestCase):
    def test_model_schema_requires_ownership_without_invalidating_legacy_contracts(self):
        before = copy.deepcopy(g.DISCOVERY_SCHEMA)
        schema = s.model_output_schema(g.DISCOVERY_SCHEMA)
        milestone = schema["properties"]["contract"]["properties"]["milestones"]["items"]
        self.assertEqual(set(milestone["properties"]), set(milestone["required"]))
        self.assertIn("affected_paths", milestone["required"])
        self.assertIn("depends_on", milestone["required"])
        self.assertEqual(before, g.DISCOVERY_SCHEMA)
        legacy = body()
        for row in legacy["milestones"]:
            row.pop("affected_paths", None)
            row.pop("depends_on", None)
        s.validate_schema({"contract": legacy, "summary": "Existing contract"}, g.DISCOVERY_SCHEMA)
        with self.assertRaisesRegex(ValueError, "missing"):
            s.validate_schema({"contract": legacy, "summary": "New response"}, schema)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        # A new run takes its provider and user settings from AUTOCODE_PROVIDER and
        # $XDG_CONFIG_HOME/autocode/config.toml: give it an empty config home, never the developer's (#1933).
        config_home = tempfile.TemporaryDirectory()
        self.addCleanup(config_home.cleanup)
        self.isolated_environment = patch.dict(
            os.environ,
            {
                "AUTOCODE_HOME": str(self.root / "registry-home"),
                "XDG_CONFIG_HOME": config_home.name,
                "AUTOCODE_PROVIDER": "",
            },
        )
        self.isolated_environment.start()
        self.addCleanup(self.isolated_environment.stop)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        seed_greeting_workspace(self.root)
        subprocess.run(["git", "-C", str(self.root), "add", "greet.py", "test_greeting.py"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "--allow-empty",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        # The fixture's AutoCode registry lives in the temporary directory but is not
        # project source; keep it out of source snapshots (and resolver bindings).
        with (self.root / ".git/info/exclude").open("a") as exclude:
            exclude.write("/registry-home/\n")
        self.run = self.root / ".autocode/runs/fixture"
        self.run.mkdir(parents=True)
        self.local = {"auth_mode": "fixture"}
        self.state = {
            "version": 2,
            "workspace": str(self.root),
            "task": "Make a greeting tool",
            "status": "RUNNING",
            "iteration": 1,
            "sessions": {},
            "stages": [],
            "history": [],
            "next_stage": "builder",
            "acceptance_criteria": [],
            "settings": {
                "roles": {r: {"model": r, "reasoning_effort": "high"} for r in ("task_planner", "builder", "tester")},
                "transport_identity": self.local,
                "headroom": {"enabled": False},
                "context_soft_tokens": 10000,
                "limits": {"iteration_ceiling": 5, "max_seconds": None, "no_progress_batches": 3},
            },
        }
        lifecycle.migrate(self.state)

    def draft(self, **kwargs):
        lifecycle.install_draft(self.state, body(**kwargs), origin="test")

    def approve(self, **kwargs):
        self.draft(**kwargs)
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, g.token(self.state["goal_contract"]))

    def publish_review(self, criteria=("C1",)):
        """Publish the artifact review the way the Completion Owner requests it."""
        request = {
            "kind": "human_review",
            "criteria": list(criteria),
            "decision_needed": "Review " + ", ".join(criteria) + " on the current artifact.",
            "impact": "Human acceptance is required",
            "options": ["Approve", "Reject"],
            "proposed_delta": "",
        }
        lifecycle.wait_for_user(self.state, request)
        self.assertEqual("escalate", lifecycle.human.evaluate(self.state))
        return request

    def decision(self, status="CONTINUE"):
        criteria = [{**c, "status": "verified", "evidence": "event:check"} for c in self.state["acceptance_criteria"]]
        return {
            **envelope(self.state),
            "status": status,
            "acceptance_criteria": criteria,
            "next_objective": "Implement greeting",
            "next_task": {
                "kind": "implement",
                "milestone_id": "M1",
                "requirements": ["Greet valid names; reject empty names"],
                "acceptance_criteria": ["C1"],
                "validation_plan": ["Execute both CLI cases"],
            },
            "agreed_limitations": [],
            "blocker": "",
            "evidence": ["event:check"],
            "plan": ["Greeting and checks"],
            "affected_paths": ["greet.py"],
        }

    def validation(self, *, passed=True):
        outcome, exit_code = ("PASS", 0) if passed else ("FAIL", 1)
        evidence = self.run / "sol.jsonl"
        evidence.write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "check",
                        "type": "command_execution",
                        "command": "python3 -m unittest",
                        "exit_code": exit_code,
                        "aggregated_output": outcome,
                    },
                }
            )
        )
        current = s.snapshot(self.root)
        value = {
            **envelope(self.state),
            "verdict": outcome,
            "findings": [],
            "unverified_criteria": [],
            "checks_run": ["python3 -m unittest"],
            "checks": [{"command": "python3 -m unittest", "exit_code": exit_code, "evidence_ref": "event:check"}],
            "criterion_results": [
                {"id": c["id"], "status": outcome, "evidence_refs": ["event:check"]}
                for c in self.state["acceptance_criteria"]
            ],
        }
        value["end_to_end_result"] = {
            "status": outcome,
            "summary": "Both CLI flows checked",
            "evidence_refs": ["event:check"],
        }
        record = {"events": str(evidence), "source_revision": current["revision"], "output": str(evidence)}
        runner.apply_result(self.state, "tester", value, record, self.root, self.run)
        return current

    def invoke(self, *args, role=None, acknowledge_legacy=True):
        state_path = self.run / "state.json"
        saved = s.read(state_path) if state_path.exists() else None
        if (
            acknowledge_legacy
            and self.state.get("status") == "RUNNING"
            and self.state != saved
            and "--resume-paused" not in args
        ):
            # These goal fixtures construct/restore checkpoints directly, without a
            # controller-owned ready handoff. Acknowledge that legacy recovery through
            # the public CLI before testing their unchanged goal/budget admission.
            args = (*args, "--resume-paused")
        if (
            "--resolver-token" not in args
            and any(flag in args for flag in ("--answer", "--delegate"))
            and self.state.get("status") in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL", "RESOLVER_PENDING")
        ):
            # Answer the way a user does: a plain run publishes the current request at
            # the runner's writer boundary and displays it, then the user passes the
            # token it displayed. Stale-token tests pass --resolver-token themselves.
            self.invoke("--no-chat")
            published = self.state.get("resolver_human_request") or {}
            if published.get("request_token"):
                args = (*args, "--resolver-token", published["request_token"])
        s.atomic_json(self.run / "state.json", self.state)
        argv = ["autocode", "--workspace", str(self.root), "--run-dir", str(self.run), *args]
        with (
            patch.object(sys, "argv", argv),
            patch.object(s, "assert_no_legacy_process"),
            patch.object(s, "local_settings", return_value=self.local),
            patch.object(runner, "run_role", side_effect=role or AssertionError("No agent may launch")),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            code = runner.main()
        self.stdout, self.stderr = stdout.getvalue(), stderr.getvalue()
        self.state = s.read(self.run / "state.json")
        return code

    def test_vague_task_starts_read_only_discovery_and_waits(self):
        calls = []

        def interview(**kwargs):
            calls.append(kwargs)
            return {"contract": body(questions=True), "summary": "Need interface"}, {
                "output": str(self.run / "draft.json"),
                "duration_seconds": 0.01,
            }

        self.assertEqual(2, self.invoke(role=interview))
        self.assertEqual(1, len(calls))
        self.assertEqual("draft_plan", calls[0]["state"]["stages"][-1].get("stage", "draft_plan"))
        self.assertFalse(calls[0]["allow_write"])
        self.assertEqual("read-only", calls[0]["sandbox"])
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertFalse(g.approved(self.state))

    def component_input(self, component="gateway"):
        self.state["task"] = (
            f"Implement the {component} component of a larger system: HTTP service. "
            f"Own only the directory components/{component}/; do not create or edit any file outside it. "
            "Do not implement or stub another component's directory; integration happens separately."
        )
        self.state["settings"]["regression"] = {"test_root": f"components/{component}"}

    def test_component_wrong_root_draft_never_reaches_builder(self):
        self.component_input()
        previous = copy.deepcopy(self.state.get("goal_contract"))
        calls = []

        def planner(**kwargs):
            calls.append(kwargs["allow_write"])
            return {"contract": body(), "summary": "Ownership is covered; enthusiastically approved"}, {
                "stage": "draft_plan",
                "iteration": 1,
                "role": "task_planner",
                "output": str(self.run / "draft.json"),
                "duration_seconds": 0.01,
            }

        self.assertNotEqual(0, self.invoke(role=planner))
        self.assertTrue(calls)
        self.assertFalse(any(calls))
        self.assertEqual(previous, self.state.get("goal_contract"))

    def test_component_observed_store_deferred_flow_cannot_be_installed(self):
        self.component_input("store")
        proposed = body()
        proposed["milestones"][0]["affected_paths"] = ["components/store/"]
        proposed["deliverables"] = ["components/store/server.py", "components/store/Dockerfile"]
        proposed["end_to_end_flow"] = [
            "`docker build -f components/store/Dockerfile components/store/` builds the store image "
            "from its own directory as build context (exercised at integration time; this run verifies "
            "the Dockerfile by inspection).",
            "The container starts as a long-lived service; GET /health answers 2xx once ready.",
            "A client POSTs /notes and GETs /notes/1; the gateway (built separately) proxies these calls "
            "at integration time per architecture/smoke.json.",
        ]
        proposed["permission_boundaries"] = [
            "No network access: tests and the service open local sockets "
            "only; the Docker base image is referenced but the image is not built in this run."
        ]
        before = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "Component plan"):
            lifecycle.install_draft(self.state, proposed, origin="test")
        self.assertEqual(before, self.state)

    def test_component_retained_bad_approval_is_atomic_and_old_approval_cannot_dispatch(self):
        for output, flow in [
            ("server.py", None),
            ("/tmp/marker", None),
            ("server.py ", None),
            (None, "Run the container and build the Docker image."),
            (None, "docker build components/gateway/, deferred to separate integration."),
            (None, " \t `docker build components/gateway/` at integration time."),
        ]:
            with self.subTest(output=output, flow=flow):
                self.state["task"] = "Build a service"
                proposed = body()
                proposed["milestones"][0]["affected_paths"] = ["components/gateway/"]
                proposed["deliverables"] = [output or "components/gateway/server.py"]
                if flow:
                    proposed["end_to_end_flow"] = [flow]
                    proposed["permission_boundaries"] = (
                        ["No docker build."] if "and" in flow else ["Local Docker allowed."]
                    )
                lifecycle.install_draft(self.state, proposed, origin="test")
                lifecycle.human.evaluate(self.state)
                lifecycle.present(self.state)
                self.component_input()
                selected = g.token(self.state["goal_contract"])
                before = copy.deepcopy(self.state)
                with self.assertRaisesRegex(ValueError, "Component plan"):
                    lifecycle.approve(self.state, selected)
                self.assertEqual(before, self.state)
                # Seed a genuine old approval before restoring the caller brief.
                self.state["task"] = "Build a service"
                lifecycle.approve(self.state, selected)
                self.component_input()
                self.state["validation"] = {"source_revision": "pinned", "evidence_hashes": {"proof": "saved"}}
                before = {
                    key: copy.deepcopy(self.state.get(key)) for key in ("goal_contract", "validation", "user_events")
                }
                self.assertNotEqual(0, self.invoke("--no-chat"))
                self.assertEqual("PAUSED_COMPONENT_PLAN", self.state["status"])
                self.assertEqual(before, {key: self.state.get(key) for key in before})

    def test_component_pause_requires_public_edit_and_fresh_approval(self):
        self.approve()
        self.component_input()
        self.invoke("--no-chat")
        old = copy.deepcopy(self.state["goal_contract"])
        self.assertEqual("PAUSED_COMPONENT_PLAN", self.state["status"])
        self.assertEqual("--edit-goal FILE", runner.run_view.view(self.state)["needs"].get("action"))
        before = (self.run / "state.json").read_bytes()
        self.assertEqual(2, self.invoke("--resume-paused", "--no-chat"))
        self.assertIn("--edit-goal", self.stdout)
        self.assertEqual(before, (self.run / "state.json").read_bytes())
        corrected = body()
        corrected["milestones"][0]["affected_paths"] = ["components/gateway/server.py"]
        corrected["deliverables"] = ["components/gateway/server.py"]
        corrected["end_to_end_flow"] += ["`docker build components/gateway/` is not required in this run."]
        path = self.run / "corrected.json"
        s.atomic_json(path, corrected)
        self.assertEqual(0, self.invoke("--edit-goal", str(path)))
        self.assertFalse(g.approved(self.state))
        selected = g.token(self.state["goal_contract"])
        self.assertNotEqual(g.token(old), selected)
        before = (self.run / "state.json").read_bytes()
        self.assertEqual(2, self.invoke("--approve-goal", g.token(old)))
        self.assertEqual(before, (self.run / "state.json").read_bytes())
        self.assertEqual(0, self.invoke("--approve-goal", selected))
        self.assertTrue(g.approved(self.state))
        g.execution_guard(self.state)

    def test_component_pause_accepts_feedback_without_dispatch(self):
        self.approve()
        self.component_input()
        self.invoke("--no-chat")
        self.assertEqual(0, self.invoke("--feedback", "Draft only component-local paths and executable HTTP flow."))
        self.assertFalse(g.approved(self.state))
        self.assertEqual("RUNNING", self.state["status"])

    def test_invalid_planning_report_accepts_named_feedback_without_dispatch(self):
        self.approve()
        self.state["settings"]["roles"]["completion"] = {"model": "tester", "reasoning_effort": "high"}
        self.state["settings"]["limits"].update(idle_timeout_seconds=300, tool_timeout_seconds=600, max_seconds=3600)
        old_token = g.token(self.state["goal_contract"])
        self.state.update(status="PAUSED_INVALID_OUTPUT", next_stage="finalize_plan")
        message = "Retain the original source quotes while correcting the report."
        self.assertEqual(0, self.invoke("--status", "--json"))
        before = json.loads(self.stdout)
        offered = shlex.split(before["view"]["chat"]["input"]["next_command"])
        self.assertEqual(["--feedback", "MESSAGE"], offered[-2:])
        self.assertEqual(0, self.invoke("--feedback", message), self.stdout + self.stderr)
        self.assertEqual(0, self.invoke("--status", "--json"))
        after = json.loads(self.stdout)
        self.assertIn(message, [row["text"] for row in after["view"]["chat"]["messages"]])
        self.assertFalse(after["view"]["done"])
        for key in ("roles", "limits"):
            self.assertEqual(before["settings"][key], after["settings"][key])
        self.assertEqual(2, self.invoke("--approve-goal", old_token))

    def test_public_plan_edits_retire_old_report_repairs_without_approving_or_dispatching(self):
        import autocode_plan_file as plan_file

        self.approve()
        self.state["settings"]["joint_planning"] = True
        original = copy.deepcopy(self.state)
        for flag in ("--edit-goal", "--goal-file"):
            with self.subTest(flag=flag):
                self.state = copy.deepcopy(original)
                self.state.update(status="PAUSED_INVALID_OUTPUT", next_stage="draft_plan")
                old = copy.deepcopy(self.state["goal_contract"])
                pending = {
                    "original": {"stage": "draft_plan", "source_revision": "retained-source"},
                    "contract_hash": old["hash"],
                    "attempts": 2,
                    "pins": {"rejected.jsonl": "retained-hash"},
                    "error": "Malformed report",
                }
                self.state["pending_report_repair"] = copy.deepcopy(pending)
                corrected = copy.deepcopy(old["body"])
                corrected["constraints"].append("Keep the original behavior and repair its fixture")
                path = self.run / "corrected-plan.json"
                if flag == "--edit-goal":
                    s.atomic_json(path, corrected)
                else:
                    path.write_text(
                        plan_file.document(
                            {
                                "autocode_plan": plan_file.FORMAT,
                                "goal_hash": plan_file.goal_hash(old["body"]),
                                "revision": old["revision"],
                                "approval_status": old["approval_status"],
                                "contract": corrected,
                            }
                        )
                    )
                self.assertEqual(0, self.invoke(flag, str(path)), self.stdout + self.stderr)
                self.assertNotIn("pending_report_repair", self.state)
                archived = self.state["report_repair_archive"][-1]
                self.assertEqual(pending, archived["repair"])
                self.assertEqual("superseded_by_goal_edit", archived["reason"])
                self.assertEqual(self.state["goal_contract"]["hash"], archived["contract_hash"])
                self.assertEqual("review_plan", self.state["next_stage"])
                self.assertFalse(g.approved(self.state))
                for role, setting in original["settings"]["roles"].items():
                    self.assertEqual(setting, self.state["settings"]["roles"][role])
                for key, value in original["settings"]["limits"].items():
                    self.assertEqual(value, self.state["settings"]["limits"][key])
                self.assertEqual(2, self.invoke("--approve-goal", g.token(old)))

    def test_resume_of_saved_edit_reaches_reviewer_without_replaying_repair(self):
        self.approve()
        self.state["settings"]["joint_planning"] = True
        pending = {
            "original": {"stage": "draft_plan", "source_revision": "retained-source"},
            "contract_hash": self.state["goal_contract"]["hash"],
            "attempts": 2,
            "pins": {"rejected.jsonl": "retained-hash"},
        }
        lifecycle.install_draft(self.state, body(), origin="user_cli_edit")
        # A checkpoint written before #3528: the accepted edit still carries its old repair.
        self.state["pending_report_repair"] = copy.deepcopy(pending)
        self.state.update(status="PAUSED_STALE_REPORT_ROUTE", stop_reason="Saved repair belongs to old stage")
        called = []

        def reviewer(**kwargs):
            called.append(kwargs)
            raise s.Paused("PAUSED_REQUESTED", "Fixture observed the independent reviewer dispatch")

        with patch.object(runner, "check_joint_transports"):
            self.assertEqual(2, self.invoke("--resume-paused", "--no-chat", role=reviewer))
        self.assertEqual(1, len(called), self.stdout + self.stderr)
        self.assertFalse(called[0].get("report_only"))
        self.assertEqual("review_plan", self.state["next_stage"])
        self.assertEqual("PAUSED_REQUESTED", self.state["status"])
        self.assertNotIn("pending_report_repair", self.state)
        self.assertEqual(pending, self.state["report_repair_archive"][-1]["repair"])
        self.assertFalse(g.approved(self.state))
        self.assertFalse(any(e.get("kind") == "report_repair_resume_epoch" for e in self.state["user_events"]))

    def test_model_revision_keeps_its_own_report_repair(self):
        self.approve()
        pending = {"contract_hash": self.state["goal_contract"]["hash"], "attempts": 2}
        self.state["pending_report_repair"] = copy.deepcopy(pending)
        lifecycle.install_draft(self.state, body(), origin="planner_draft")
        self.assertEqual(pending, self.state.get("pending_report_repair"))
        self.assertFalse(self.state.get("report_repair_archive"))

    def test_rejected_plan_edit_preserves_pending_repair(self):
        self.approve()
        self.state.update(status="PAUSED_INVALID_OUTPUT", next_stage="draft_plan")
        self.state["pending_report_repair"] = {"original": {"stage": "draft_plan"}, "attempts": 2}
        before = copy.deepcopy(self.state)
        path = self.run / "invalid-plan.json"
        s.atomic_json(path, {"not": "a contract"})
        self.assertEqual(2, self.invoke("--edit-goal", str(path)))
        for key in ("goal_contract", "pending_report_repair", "report_repair_archive"):
            self.assertEqual(before.get(key), self.state.get(key))

    def test_invalid_execution_reports_cannot_take_planning_feedback(self):
        self.approve()
        for stage in ("builder", "tester", "review_completion", None, "unknown"):
            with self.subTest(stage=stage):
                self.state.update(status="PAUSED_INVALID_OUTPUT", next_stage=stage)
                self.assertEqual(2, self.invoke("--feedback", "Correct the report"))
                self.assertIn("conversation checkpoint", self.stderr + self.stdout)

    def test_stopped_acceptance_writer_can_take_named_selector_feedback_without_dispatch(self):
        self.approve()
        self.state["settings"]["roles"]["completion"] = {"model": "tester", "reasoning_effort": "high"}
        self.state["settings"]["limits"].update(idle_timeout_seconds=300, tool_timeout_seconds=600, max_seconds=3600)
        token = g.token(self.state["goal_contract"])
        self.state.update(status="PAUSED_INVALID_OUTPUT", next_stage="write_acceptance_tests")
        self.assertEqual(0, self.invoke("--status", "--json"))
        settings = copy.deepcopy(self.state["settings"])
        offered = json.loads(self.stdout)["view"]["chat"]["input"]
        self.assertEqual(["--feedback", "MESSAGE"], shlex.split(offered["next_command"])[-2:])
        self.assertEqual(
            0, self.invoke("--feedback", "Name the exact regression and guard methods; retain every assertion.")
        )
        for key in ("roles", "limits"):
            self.assertEqual(settings[key], self.state["settings"][key])
        self.assertFalse(g.approved(self.state))
        self.assertEqual(2, self.invoke("--approve-goal", token))

    def test_semantic_stop_feedback_uses_named_cli_without_dispatch(self):
        for status in ("RESOLVER_PENDING", "PAUSED_COMPLETION_GATE"):
            with self.subTest(status=status):
                self.approve()
                self.state["settings"]["roles"]["completion"] = {"model": "tester", "reasoning_effort": "high"}
                self.state["settings"]["limits"].update(
                    idle_timeout_seconds=300, tool_timeout_seconds=600, max_seconds=3600
                )
                old_token = g.token(self.state["goal_contract"])
                self.state.update(status=status, next_stage="review_completion")
                message = "Keep the local flow executable here; retain the mandatory actual-code joint proof."
                self.assertEqual(0, self.invoke("--status", "--json"))
                before = json.loads(self.stdout)
                offered = shlex.split(before["view"]["chat"]["input"]["next_command"])
                self.assertEqual(["--feedback", "MESSAGE"], offered[-2:])
                product = (self.root / "greet.py").read_bytes()
                self.assertEqual(0, self.invoke("--feedback", message), self.stdout + self.stderr)
                self.assertEqual(0, self.invoke("--status", "--json"))
                after = json.loads(self.stdout)
                self.assertIn(message, [row["text"] for row in after["view"]["chat"]["messages"]])
                self.assertFalse(after["view"]["done"])
                self.assertEqual(product, (self.root / "greet.py").read_bytes())
                for key in ("roles", "limits"):
                    self.assertEqual(before["settings"][key], after["settings"][key])
                self.assertEqual(2, self.invoke("--approve-goal", old_token))

    def test_requested_pause_offers_correction_without_dispatch_or_releasing_the_pause(self):
        initial = copy.deepcopy(self.state)
        for spec_first in (False, True):
            for status in ("PAUSED_REQUESTED", "PAUSED_INTERVENTION"):
                with self.subTest(spec_first=spec_first, status=status):
                    self.state = copy.deepcopy(initial)
                    self.approve()
                    self.state["settings"]["spec_first"] = spec_first
                    self.state["settings"]["roles"]["completion"] = {"model": "tester", "reasoning_effort": "high"}
                    self.state["next_stage"] = "tester"
                    # Historical recovery remains evidence after an accepted review;
                    # it is not a currently held operational pause.
                    self.state["resolver"] = {"human_response_frontier": {"pause_status": "PAUSED_TIMEOUT_RECOVERY"}}
                    if status == "PAUSED_INTERVENTION":
                        s.atomic_json(self.run / "state.json", self.state)
                        interventions.submit(
                            self.root, self.run, request_id=f"pause-{spec_first}", kind="pause", text=""
                        )
                        self.assertTrue(runner.consume_interventions(self.state, self.run, self.root))
                    else:
                        self.state.update(status=status, stop_reason="Requested checkpoint")
                    old_token = g.token(self.state["goal_contract"])
                    product = (self.root / "greet.py").read_bytes()
                    self.assertEqual(0, self.invoke("--status", "--json"))
                    before = copy.deepcopy(self.state)
                    view = json.loads(self.stdout)["view"]
                    self.assertEqual("resume", view["needs"]["kind"])
                    with self.subTest(check="named offer"):
                        self.assertIsNotNone(view["chat"]["input"])
                        self.assertEqual(
                            ["--feedback", "MESSAGE"], shlex.split(view["chat"]["input"]["next_command"])[-2:]
                        )
                    message = "Correct the candidate before Tester; retain every existing acceptance criterion."
                    self.assertEqual(0, self.invoke("--feedback", message), self.stdout + self.stderr)
                    self.assertEqual(status, self.state["status"])
                    self.assertEqual("draft_plan", self.state["next_stage"])
                    self.assertFalse(g.approved(self.state))
                    self.assertEqual(message, self.state["brief_feedback"][-1]["text"])
                    self.assertEqual(product, (self.root / "greet.py").read_bytes())
                    self.assertEqual(before["settings"]["roles"], self.state["settings"]["roles"])
                    for key, value in before["settings"]["limits"].items():
                        self.assertEqual(value, self.state["settings"]["limits"][key], key)
                    for key in ("stages", "resolver", "pause_intent"):
                        self.assertEqual(before.get(key), self.state.get(key), key)
                    self.assertEqual(before.get("applied_interventions", []), self.state["applied_interventions"])
                    self.assertEqual(2, self.invoke("--approve-goal", old_token))
                    self.assertEqual(status, self.state["status"])
                    self.assertEqual(2, self.invoke(), "An ordinary continue cannot release the requested pause")

    def test_requested_pause_correction_refuses_questions_independent_holds_and_stop(self):
        self.approve()
        self.state.update(status="PAUSED_INTERVENTION", next_stage="tester")
        initial = copy.deepcopy(self.state)
        for change in (
            {"pending_questions": [{"id": "Q1", "question": "Choose the scope"}]},
            {"user_request": {"kind": "human_review"}},
            {"pause_intent": {"held_pause": {"status": "PAUSED_TIME_LIMIT"}}},
            {"applied_interventions": [{"id": "stop", "kind": "stop"}]},
        ):
            with self.subTest(change=change):
                self.state = {**copy.deepcopy(initial), **change}
                self.assertEqual(2, self.invoke("--feedback", "Correct the candidate"), self.stdout + self.stderr)
                self.assertEqual([], self.state.get("brief_feedback", []))
                self.assertTrue(g.approved(self.state))
        self.state = copy.deepcopy(initial)
        self.assertEqual(2, self.invoke("--feedback", "  "))
        self.assertTrue(g.approved(self.state))

    def test_invalid_planning_feedback_cannot_release_an_operational_hold(self):
        self.approve()
        self.state["settings"]["limits"]["max_seconds"] = 1
        self.state["settings"]["budget_origins"] = {"max_seconds": "user_explicit"}
        self.state.update(status="PAUSED_TIME_LIMIT", active_seconds=2, stop_reason="Explicit total time exhausted")
        self.assertTrue(
            runner.resolver_runtime.record_operational_exhaustion(
                runner, self.state, self.run, s.Paused("PAUSED_TIME_LIMIT", self.state["stop_reason"])
            )
        )
        held = copy.deepcopy(self.state)
        for status in ("PAUSED_INVALID_OUTPUT", "RESOLVER_PENDING", "PAUSED_COMPLETION_GATE"):
            with self.subTest(status=status):
                self.state = copy.deepcopy(held)
                self.state.update(status=status, next_stage="finalize_plan")
                self.assertEqual(2, self.invoke("--feedback", "Correct the report"))
                self.assertIn("does not acknowledge PAUSED_TIME_LIMIT", self.stderr + self.stdout)

    def test_operational_answers_keep_their_protected_holds(self):
        """An answered operational request and a budget pause still refuse corrections (#2434)."""
        self.approve()
        published = resolver_human.current(self.state)
        if published:
            runner.finish_human_action(self.state, published)
        self.state["settings"]["limits"]["max_seconds"] = 1
        self.state["settings"]["budget_origins"] = {"max_seconds": "user_explicit"}
        self.state.update(status="PAUSED_TIME_LIMIT", active_seconds=2, stop_reason="Explicit total time exhausted")
        self.assertTrue(
            runner.resolver_runtime.record_operational_exhaustion(
                runner, self.state, self.run, s.Paused("PAUSED_TIME_LIMIT", self.state["stop_reason"])
            )
        )
        self.assertTrue(0 <= self.invoke("--no-chat") <= 2, self.stdout + self.stderr)
        public = resolver_human.current(self.state)
        assert public is not None
        self.assertEqual(
            0,
            self.invoke(
                "--resolver-request",
                public["request_id"],
                "--resolver-token",
                public["request_token"],
                "--resolver-response",
                "provide_information",
                "--resolver-message",
                "The provider incident was investigated",
                "--no-chat",
            ),
            self.stdout + self.stderr,
        )
        goal_file = self.root / "body.json"
        goal_file.write_text(json.dumps(self.state["goal_contract"]["body"]))
        for args in (("--feedback", "Correct it"), ("--edit-goal", str(goal_file))):
            with self.subTest(args=args[0]):
                self.assertEqual(2, self.invoke(*args))
                self.assertIn("does not acknowledge", self.stderr + self.stdout)
                self.assertTrue(g.approved(self.state))

    def test_existing_answers_persist_and_cannot_be_asked_again(self):
        self.draft(questions=True)
        self.assertEqual(0, self.invoke("--answer", "Q1=CLI"))
        self.assertEqual("CLI", self.state["answers"]["Q1"]["text"])
        prompt, _ = stage_context.context_packet(self.state, "draft_plan", self.run / "state.json")
        packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual("CLI", packet["saved_answers"]["Q1"]["text"])
        with self.assertRaisesRegex(ValueError, "already answered"):
            self.draft(questions=True)

    def test_permission_response_keeps_the_approved_goal_and_evidence(self):
        self.approve()
        contract = copy.deepcopy(self.state["goal_contract"])
        self.state["validation"] = {"verdict": "FAIL", "source_revision": "pinned"}
        self.state.update(
            status="WAITING_FOR_USER",
            phase="WAITING_FOR_USER",
            next_stage="review_completion",
            user_request={
                "kind": "permission",
                "decision_needed": "Authorize bounded repair",
                "impact": "Limit reached",
                "options": [],
                "proposed_delta": "limit only",
            },
            pending_questions=[
                {
                    "id": "decision-limit",
                    "question": "Authorize bounded repair",
                    "why": "Limit reached",
                    "options": [],
                    "proposed_default": "",
                }
            ],
        )
        g.resolve_permission(self.state, "decision-limit", "Approve the saved limit change")
        self.assertEqual(contract, self.state["goal_contract"])
        self.assertEqual({"verdict": "FAIL", "source_revision": "pinned"}, self.state["validation"])
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertNotIn("user_request", self.state)
        self.assertEqual("permission_answer", self.state["answers"]["decision-limit"]["kind"])

    def test_an_answer_to_the_wrong_question_names_the_open_ones(self):
        """#2313: a wrong id, an answered id and empty text all got "Answer must address one unresolved
        question with nonempty text"; each now says what went wrong and which questions are open."""
        question = {"id": "Q1", "question": "CLI or web?", "why": "scope", "options": [], "proposed_default": ""}
        state = {"pending_questions": [question, dict(question, id="Q2")], "answers": {}}
        with self.assertRaisesRegex(ValueError, "^No open question Q9; open: Q1, Q2$"):
            g.answer(state, "Q9", "CLI")
        with self.assertRaisesRegex(ValueError, "^Q1 needs text: --answer Q1=TEXT$"):
            g.answer(state, "Q1", "   ")
        state["answers"]["Q1"] = {"text": "CLI"}
        with self.assertRaisesRegex(ValueError, "^Q1 is already answered; open: Q2$"):
            g.answer(state, "Q1", "CLI")

    def test_permission_answer_resolves_the_findings_its_published_request_names(self):
        # #1783: the ids sit on the published request, and no producer writes a
        # question payload, so the answer must not look only at the question.
        self.approve()
        self.state["findings_ledger"] = [
            {
                "id": "F-a",
                "status": "open",
                "blocking": True,
                "evidence": "iterations/001/sol-01.json",
                "finding": "regression proof unverified",
            },
            {
                "id": "F-b",
                "status": "open",
                "blocking": True,
                "evidence": "iterations/001/astra-01.json",
                "finding": "the base suite has no passing-test evidence",
            },
        ]
        choice = "Accept completion with the regression gate recorded as an agreed limitation"
        request = {
            "kind": "permission",
            "decision_needed": "How should the runner-side regression gate be resolved?",
            "impact": "The completion review cannot finish while both findings stay open",
            "options": [choice, "Decline and stay paused"],
            "proposed_delta": "No contract, product, acceptance-criterion, implementation-scope change.",
            "finding_ids": ["F-a", "F-b"],
        }
        lifecycle.wait_for_user(self.state, copy.deepcopy(request))
        lifecycle.human.evaluate(self.state)
        question = self.state["pending_questions"][0]
        self.assertNotIn("payload", question)
        g.resolve_permission(self.state, question["id"], choice)
        cited = "permission_answer:" + question["id"]
        self.assertEqual(["resolved", "resolved"], [row["status"] for row in self.state["findings_ledger"]])
        self.assertEqual([cited, cited], [row["resolved_in"] for row in self.state["findings_ledger"]])
        self.assertTrue(all(choice in row["resolution_evidence"] for row in self.state["findings_ledger"]))
        self.assertEqual("permission_answer", self.state["answers"][question["id"]]["kind"])
        self.assertEqual("RUNNING", self.state["status"])

    def test_is_operational_response_classifies_permission_and_scoped_blocker_only(self):
        # kind="permission" is always operational, regardless of proposed_delta.
        self.assertTrue(g.is_operational_response({"kind": "permission", "proposed_delta": ""}))
        self.assertTrue(g.is_operational_response({"kind": "permission"}))
        # kind="blocker" is operational only with one of the two exact canonical
        # no-scope-change prefixes.
        self.assertTrue(
            g.is_operational_response(
                {
                    "kind": "blocker",
                    "proposed_delta": "No goal, scope, criterion, or behavior change. Extend the tool timeout.",
                }
            )
        )
        self.assertTrue(
            g.is_operational_response(
                {
                    "kind": "blocker",
                    "proposed_delta": "No contract, product, acceptance-criterion, implementation-scope, "
                    "filesystem, provider or spending change. Raise the milestone budget.",
                }
            )
        )
        # Negative controls: a criterion relaxation, scope change, permission
        # grant phrased as a blocker without the exact prefix, a stale/generic
        # blocker, and every other kind must all still require reapproval.
        self.assertFalse(g.is_operational_response({"kind": "blocker", "proposed_delta": "Extend the tool timeout"}))
        self.assertFalse(g.is_operational_response({"kind": "blocker", "proposed_delta": ""}))
        self.assertFalse(g.is_operational_response({"kind": "blocker"}))
        for kind in ("goal_change", "contradiction", "infeasible", "clarification", "none"):
            self.assertFalse(g.is_operational_response({"kind": kind, "proposed_delta": ""}))
        self.assertFalse(g.is_operational_response({}))
        self.assertFalse(g.is_operational_response(None))

    def test_astra_decisions_prompt_tells_the_model_when_to_use_permission_kind(self):
        # Without this guidance a model has no way to know the runtime treats
        # "permission" and "blocker" differently, so it can only reach the
        # non-invalidating route by chance (see issue #78). Guard the text
        # that actually gives it that instruction.
        self.assertIn('kind="permission"', s.REVIEW_DECISIONS)
        self.assertIn("never choose it merely", s.REVIEW_DECISIONS)

    def operational_limit_request(self):
        """The issue #78 scenario: a stopped operational exhaustion request presenting
        only the option to extend finite execution limits, with no product delta."""
        return {
            "kind": "permission",
            "decision_needed": "Extend milestone/tool limits to finish verification?",
            "impact": "Verification stopped at the current execution/tool budget",
            "options": [
                "Extend milestone/tool execution limits and finish verification",
                "Accept the current failing verification",
            ],
            "discovered": "The milestone active-time budget was exhausted mid-verification",
            "proposed_delta": "",
        }

    def test_cli_answer_to_an_operational_limit_request_preserves_approval_and_does_not_replan(self):
        self.approve()
        contract = copy.deepcopy(self.state["goal_contract"])
        self.state["validation"] = {"verdict": "FAIL", "source_revision": "pinned"}
        validation = copy.deepcopy(self.state["validation"])
        request = self.operational_limit_request()
        self.state.update(
            status="WAITING_FOR_USER",
            phase="WAITING_FOR_USER",
            next_stage="review_completion",
            user_request=request,
            pending_questions=[
                {
                    "id": "decision-limit",
                    "question": request["decision_needed"],
                    "why": request["impact"],
                    "options": request["options"],
                    "proposed_default": "",
                }
            ],
        )
        self.assertEqual(
            0, self.invoke("--answer", "decision-limit=Extend milestone/tool execution limits and finish verification")
        )
        self.assertEqual(contract, self.state["goal_contract"])
        self.assertEqual(validation, self.state["validation"])
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertNotIn("user_request", self.state)
        self.assertEqual("permission_answer", self.state["answers"]["decision-limit"]["kind"])

    def test_chat_answer_to_an_operational_limit_request_preserves_approval_and_does_not_replan(self):
        self.approve()
        contract = copy.deepcopy(self.state["goal_contract"])
        self.state["validation"] = {"verdict": "FAIL", "source_revision": "pinned"}
        validation = copy.deepcopy(self.state["validation"])
        request = self.operational_limit_request()
        self.state.update(
            status="WAITING_FOR_USER",
            phase="WAITING_FOR_USER",
            next_stage="review_completion",
            user_request=request,
            pending_questions=[
                {
                    "id": "decision-limit",
                    "question": request["decision_needed"],
                    "why": request["impact"],
                    "options": request["options"],
                    "proposed_default": "",
                }
            ],
        )
        with patch("builtins.input", side_effect=["Extend milestone/tool execution limits and finish verification"]):
            result = runner.chat_checkpoint(self.state, None)
        self.assertTrue(result)
        self.assertEqual(contract, self.state["goal_contract"])
        self.assertEqual(validation, self.state["validation"])
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertNotIn("user_request", self.state)
        self.assertEqual("permission_answer", self.state["answers"]["decision-limit"]["kind"])

    def test_chat_answer_to_a_genuine_blocker_still_requires_reapproval(self):
        # Negative control: an unrelated blocker/goal_change decision, or a
        # blocker whose own proposed_delta does not state the exact no-scope-change
        # prefix, must still invalidate approval and route back through discovery.
        for request in (
            {
                "kind": "blocker",
                "decision_needed": "Relax the timeout criterion?",
                "impact": "Tests are slow",
                "options": ["Relax it", "Keep it"],
                "discovered": "Slow CI",
                "proposed_delta": "Relax criterion C1",
            },
            {
                "kind": "goal_change",
                "decision_needed": "Add a new export format?",
                "impact": "New scope",
                "options": ["Add it", "Skip it"],
                "discovered": "User asked for CSV too",
                "proposed_delta": "Add CSV export",
            },
        ):
            with self.subTest(kind=request["kind"]):
                self.setUp()
                self.approve()
                question = {
                    "id": "decision-1",
                    "question": request["decision_needed"],
                    "why": request["impact"],
                    "options": request["options"],
                    "proposed_default": "",
                }
                if request["kind"] == "blocker":
                    # A genuine blocker reaches the user only after AutoResolver's read-only
                    # diagnosis could not resolve it; the chat reply is then information for
                    # AutoResolver, never an operational permission that keeps building.
                    diagnosis = self.run / "resolver-diagnosis.json"
                    s.atomic_json(diagnosis, {"diagnosis": "Relaxing C1 needs the user"})
                    self.state["stages"].append(
                        {"stage": "resolve", "output": str(diagnosis), "exit_code": 0, "changed_files": []}
                    )
                    lifecycle.human.queue(
                        self.state,
                        "blocker",
                        {"stage": "resolve", "output": str(diagnosis)},
                        request=request,
                        questions=[question],
                        next_stage="review_completion",
                        evidence={"diagnosis": "Relaxing C1 needs the user", "output": str(diagnosis)},
                    )
                    self.assertEqual("escalate", lifecycle.human.evaluate(self.state))
                    with (
                        patch("builtins.input", side_effect=[request["options"][0]]),
                        contextlib.redirect_stdout(io.StringIO()),
                    ):
                        self.assertFalse(runner.chat_checkpoint(self.state, None))
                    self.assertTrue(self.state["status"].startswith("PAUSED_"))
                    self.assertNotIn("decision-1", self.state.get("answers", {}))
                    self.assertFalse(
                        [e for e in self.state.get("user_events", []) if e.get("kind") == "permission_answer"]
                    )
                    self.assertIsNone(lifecycle.human.current(self.state))
                    self.assertEqual(request["options"][0], self.state["recovery_context"]["human_information"]["text"])
                    self.assertEqual(
                        "hold", next(iter(self.state["resolver"]["human_response_resolutions"].values()))["action"]
                    )
                    continue
                self.state.update(
                    status="WAITING_FOR_USER",
                    phase="WAITING_FOR_USER",
                    next_stage="review_completion",
                    user_request=request,
                    pending_questions=[question],
                )
                with patch("builtins.input", side_effect=[request["options"][0]]):
                    runner.chat_checkpoint(self.state, None)
                self.assertEqual("draft", self.state["goal_contract"]["approval_status"])
                self.assertEqual("draft_plan", self.state["next_stage"])

    def timeout_request(self):
        choice = "Set suite/tool timeout to 5400 seconds and stage timeout to 6000 seconds"
        return {
            "kind": "permission",
            "decision_needed": "Allow the unchanged verification to finish?",
            "impact": "The previous suite timeout was 1800 seconds",
            "discovered": "The unchanged candidate and base suite both exceeded their command timeout",
            "options": [choice, "Decline"],
            "proposed_delta": json.dumps(
                {
                    "operational_options": [
                        {
                            "option": choice,
                            "changes": {
                                "settings.regression.test_timeout": 5400,
                                "settings.limits.tool_timeout_seconds": 5400,
                                "settings.limits.stage_timeout_seconds": 6000,
                            },
                        },
                        {"option": "Decline", "changes": {}},
                    ]
                }
            ),
        }

    def test_a_suite_timeout_offer_within_the_run_s_limit_is_settled_without_the_person(self):
        # #4438: the Resolver asked the person whether to raise settings.regression.test_timeout. A check's timeout
        # is AutoCode's machinery: it takes the offered bound within the person's run limit and checks again.
        self.approve()
        self.state["settings"]["regression"] = {"test_timeout": 1800}
        self.state["settings"]["limits"].update(
            tool_timeout_seconds=1800, stage_timeout_seconds=3600, max_seconds=43200
        )
        contract = copy.deepcopy(self.state["goal_contract"])
        lifecycle.wait_for_user(self.state, self.timeout_request())
        lifecycle.human.evaluate(self.state)
        self.assertEqual(
            ("RUNNING", "review_completion", []),
            (self.state["status"], self.state["next_stage"], self.state["pending_questions"]),
        )
        self.assertEqual(5400, regression.suite_timeout(self.state))
        self.assertEqual(6000, self.state["settings"]["limits"]["stage_timeout_seconds"])
        self.assertEqual("runner", self.state["settings"]["budget_origins"]["stage_timeout_seconds"])
        [settled] = [e for e in self.state["user_events"] if e.get("kind") == "operational_change_settled"]
        self.assertEqual({"before": 1800, "after": 5400}, settled["changes"]["settings.regression.test_timeout"])
        self.assertEqual(contract, self.state["goal_contract"])
        # Twice is the bound; the next offer is the person's again.
        lifecycle.wait_for_user(self.state, self.timeout_request())
        lifecycle.wait_for_user(self.state, self.timeout_request())
        lifecycle.human.evaluate(self.state)
        self.assertEqual(1, len(self.state["pending_questions"]))

    def test_cli_permission_answer_changes_the_effective_suite_timeout_once(self):
        # An offer past the run's total time limit the person set stays their question (#4438).
        self.approve()
        self.state["settings"]["regression"] = {"test_timeout": 1800}
        self.state["settings"]["limits"].update(tool_timeout_seconds=1800, stage_timeout_seconds=3600, max_seconds=5000)
        contract = copy.deepcopy(self.state["goal_contract"])
        request = self.timeout_request()
        lifecycle.wait_for_user(self.state, request)
        lifecycle.human.evaluate(self.state)
        question_id = self.state["pending_questions"][0]["id"]
        self.assertEqual(1800, regression.suite_timeout(self.state))
        self.assertEqual(
            0,
            self.invoke("--answer", question_id + "=" + request["options"][0], "--no-chat"),
            self.stdout + self.stderr,
        )
        self.assertEqual(5400, regression.suite_timeout(self.state))
        self.assertTrue(g.approved(self.state))
        self.assertEqual(contract, self.state["goal_contract"])
        self.assertEqual(2, self.invoke("--answer", question_id + "=" + request["options"][0], "--no-chat"))
        self.assertEqual(5400, regression.suite_timeout(self.state))

    def test_cli_decline_or_conditional_answer_does_not_raise_the_suite_timeout(self):
        for answer, exit_code in (("Decline", 0), ("Yes, but only for one test", 2)):
            with self.subTest(answer=answer):
                self.approve()
                self.state["settings"]["regression"] = {"test_timeout": 1800}
                self.state["settings"]["limits"].update(
                    tool_timeout_seconds=1800, stage_timeout_seconds=3600, max_seconds=5000
                )
                request = self.timeout_request()
                lifecycle.wait_for_user(self.state, request)
                lifecycle.human.evaluate(self.state)
                question_id = self.state["pending_questions"][0]["id"]
                self.assertEqual(
                    exit_code,
                    self.invoke("--answer", question_id + "=" + answer, "--no-chat"),
                    self.stdout + self.stderr,
                )
                self.assertEqual(1800, regression.suite_timeout(self.state))
                self.assertTrue(g.approved(self.state))

    def permission_request(self):
        return {
            "kind": "permission",
            "decision_needed": "Repair the fallback test?",
            "impact": "The exact test is excluded",
            "options": ["Repair only that test", "No, leave it excluded"],
            "discovered": "An assertion races navigation",
            "proposed_delta": "Only the fallback test",
        }

    def answer_permission(self, text="Repair only that test"):
        request = self.permission_request()
        lifecycle.wait_for_user(self.state, request)
        lifecycle.human.evaluate(self.state)
        qid = self.state["pending_questions"][0]["id"]
        g.resolve_permission(self.state, qid, text)
        return request, qid

    def test_exact_permission_reuses_real_answer_including_a_denial(self):
        for answer in ("Repair only that test", "No, leave it excluded"):
            with self.subTest(answer=answer):
                self.approve()
                request, qid = self.answer_permission(answer)
                original_contract = copy.deepcopy(self.state["goal_contract"])
                lifecycle.wait_for_user(self.state, copy.deepcopy(request))
                lifecycle.human.evaluate(self.state)
                self.assertEqual("RUNNING", self.state["status"])
                self.assertEqual("review_completion", self.state["next_stage"])
                self.assertEqual([], self.state["pending_questions"])
                self.assertEqual(answer, self.state["permission_reuse_context"]["answer"])
                self.assertEqual(qid, self.state["permission_reuse_context"]["answer_id"])
                self.assertEqual(original_contract, self.state["goal_contract"])
                with self.assertRaises(s.Paused) as caught:
                    lifecycle.wait_for_user(self.state, request)
                    lifecycle.human.evaluate(self.state)
                self.assertEqual("PAUSED_PERMISSION_RECONCILIATION", caught.exception.status)

    def test_permission_reuse_never_expands_scope_or_trusts_missing_provenance(self):
        for mode in ("wider_scope", "changed_contract", "forged_event", "legacy_answer"):
            with self.subTest(mode=mode):
                self.approve()
                request, qid = self.answer_permission()
                answer = self.state["answers"][qid]
                if mode == "wider_scope":
                    request["proposed_delta"] = "Change production navigation too"
                elif mode == "changed_contract":
                    answer["contract_token"] = "stale"
                elif mode == "forged_event":
                    self.state["user_events"].remove(answer)
                else:
                    answer.pop("request")
                lifecycle.wait_for_user(self.state, request)
                lifecycle.human.evaluate(self.state)
                self.assertEqual("WAITING_FOR_USER", self.state["status"])
                self.assertNotEqual(qid, self.state["pending_questions"][0]["id"])

    def test_timeout_requires_a_changed_plan_or_explicitly_changed_limits(self):
        self.approve()
        decision = self.decision()
        current = s.snapshot(self.root)
        lifecycle.assign_task(self.state, decision, current)
        self.state["settings"]["limits"].update(tool_timeout_seconds=1800)
        self.state["recovery_context"] = {
            "task_id": self.state["current_task"]["id"],
            "timeout_kind": "tool",
            "execution_limits": {"tool_timeout_seconds": 1800},
        }
        unchanged = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "changed execution plan"):
            lifecycle.assign_task(self.state, decision, current)
        self.assertEqual(unchanged, self.state)
        for paths in (["previous-milestone.py"], ["greet.py", "unowned.py"]):
            with self.subTest(paths=paths):
                self.state = copy.deepcopy(unchanged)
                revised = copy.deepcopy(decision)
                revised["affected_paths"] = paths
                with self.assertRaisesRegex(ValueError, "changed execution plan"):
                    lifecycle.assign_task(self.state, revised, current)
                self.assertEqual(unchanged, self.state)
        self.state = copy.deepcopy(unchanged)
        self.state["settings"]["limits"]["stage_timeout_seconds"] = 7200
        with self.assertRaisesRegex(ValueError, "changed execution plan"):
            lifecycle.assign_task(self.state, decision, current)
        self.state = copy.deepcopy(unchanged)
        revised = copy.deepcopy(decision)
        revised["next_task"]["validation_plan"] = [
            "Reuse the pinned CLI result; run remaining invalid-name check separately"
        ]
        lifecycle.assign_task(self.state, revised, current)
        self.assertNotEqual(unchanged["current_task"]["id"], self.state["current_task"]["id"])
        self.state = unchanged
        self.state["settings"]["limits"]["tool_timeout_seconds"] = 3600
        lifecycle.assign_task(self.state, decision, current)

    def test_stalled_replan_requires_a_change_to_the_effective_assignment(self):
        import autocode_milestones as milestones

        self.approve()
        self.state["settings"]["milestone_checkpoints"] = {**milestones.DEFAULTS, "stalled_reviews": 1}
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
        current = self.validation(passed=False)
        unchanged = copy.deepcopy(self.state)
        for paths in (["greet.py"], ["previous-milestone.py"], ["greet.py", "unowned.py"]):
            with self.subTest(paths=paths):
                self.state = copy.deepcopy(unchanged)
                decision = self.decision("REWORK")
                decision["affected_paths"] = paths
                with self.assertRaises(s.Paused) as caught:
                    lifecycle.assign_task(self.state, decision, current)
                self.assertEqual("PAUSED_MILESTONE_REPLAN", caught.exception.status)
                self.assertEqual(unchanged, self.state)
        self.state = copy.deepcopy(unchanged)
        decision = self.decision("REWORK")
        decision["next_task"]["validation_plan"] = ["Isolate the failing empty-input case before the full suite"]
        self.assertEqual("implement", lifecycle.assign_task(self.state, decision, current))

    def test_human_only_pending_review_can_be_presented_accepted_and_completed(self):
        import autocode_milestones as milestones

        draft = body(human=True)
        draft["acceptance_criteria"].append(
            {
                "id": "C2",
                "criterion": "Automated checks pass",
                "verification_method": "Execute CLI cases",
                "human_review": False,
            }
        )
        draft["milestones"][0]["acceptance_criteria"].append("C2")
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.state["settings"]["milestone_checkpoints"] = copy.deepcopy(milestones.DEFAULTS)
        next_task = self.decision()
        next_task["next_task"]["acceptance_criteria"].append("C2")
        lifecycle.assign_task(self.state, next_task, s.snapshot(self.root))
        current = self.validation()
        val = self.state["validation"]
        val.update(verdict="BLOCKED", unverified_criteria=["C1 human acceptance pending"])
        val["criterion_results"][0]["status"] = "NOT_VERIFIED"
        decision = self.decision("TASK_COMPLETE")
        self.assertFalse(completion_gate.completion_ready(self.state, decision, current))
        self.assertFalse(milestones.evidence_ready(self.state, current))
        self.assertTrue(completion_gate.completion_ready(self.state, decision, current, require_human_reviews=False))
        runner.apply_result(self.state, "review_completion", decision, {"output": "review"}, self.root, self.run)
        lifecycle.human.evaluate(self.state)
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertEqual("human_review", lifecycle.human.current(self.state)["scope"])
        lifecycle.present(self.state)
        g.approve_review(self.state, "C1", g.review_token(self.state), current)
        self.assertTrue(completion_gate.completion_ready(self.state, decision, current))
        self.assertTrue(milestones.evidence_ready(self.state, current))
        val = self.state["validation"]
        val["criterion_results"][1]["status"] = "FAIL"
        self.assertFalse(completion_gate.completion_ready(self.state, decision, current))
        self.assertFalse(milestones.evidence_ready(self.state, current))
        val["criterion_results"][1]["status"] = "PASS"
        self.assertEqual("BLOCKED", val["verdict"], "Do not rewrite the independent report")
        runner.apply_result(self.state, "review_completion", decision, {"output": "complete"}, self.root, self.run)
        self.assertEqual("TASK_COMPLETE", self.state["status"])

    def test_multiple_human_criteria_can_each_be_reviewed_and_completed(self):
        """LIVE-02 regression: two human-review criteria must not deadlock acceptance."""
        import autocode_milestones as milestones

        draft = body(human=True)
        draft["acceptance_criteria"].append(
            {
                "id": "C2",
                "criterion": "Human README cross-check",
                "verification_method": "Read and compare",
                "human_review": True,
            }
        )
        draft["acceptance_criteria"].append(
            {
                "id": "C3",
                "criterion": "Automated checks pass",
                "verification_method": "Execute CLI cases",
                "human_review": False,
            }
        )
        draft["milestones"][0]["acceptance_criteria"] += ["C2", "C3"]
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.state["settings"]["milestone_checkpoints"] = copy.deepcopy(milestones.DEFAULTS)
        next_task = self.decision()
        next_task["next_task"]["acceptance_criteria"] += ["C2", "C3"]
        lifecycle.assign_task(self.state, next_task, s.snapshot(self.root))
        current = self.validation()
        val = self.state["validation"]
        # The Validator's report: both human criteria pending, the technical one passes.
        by_id = {row["id"]: row for row in val["criterion_results"]}
        by_id["C1"]["status"] = "NOT_VERIFIED"
        by_id["C2"]["status"] = "NOT_VERIFIED"
        by_id["C3"]["status"] = "PASS"
        val.update(
            verdict="BLOCKED", unverified_criteria=["C1 human acceptance pending", "C2 human acceptance pending"]
        )
        decision = self.decision("TASK_COMPLETE")
        self.assertTrue(
            completion_gate.completion_ready(self.state, decision, current, require_human_reviews=False),
            "a two-human contract reaches the artifact review like a one-human contract",
        )
        runner.apply_result(self.state, "review_completion", decision, {"output": "review"}, self.root, self.run)
        lifecycle.human.evaluate(self.state)
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertEqual("human_review", lifecycle.human.current(self.state)["scope"])
        lifecycle.present(self.state)
        g.approve_review(self.state, "C1", g.review_token(self.state), current)
        self.assertFalse(
            completion_gate.completion_ready(self.state, decision, current),
            "one of two human acceptances is still missing",
        )
        g.approve_review(self.state, "C2", g.review_token(self.state), current)
        self.assertTrue(completion_gate.completion_ready(self.state, decision, current))
        runner.apply_result(self.state, "review_completion", decision, {"output": "complete"}, self.root, self.run)
        self.assertEqual("TASK_COMPLETE", self.state["status"])

    def test_task_ownership_uses_only_the_named_milestone_paths(self):
        """A completed milestone's reported paths do not grant the next task writes."""
        import autocode_milestones as milestones

        draft = body()
        draft["acceptance_criteria"].append(
            {
                "id": "C2",
                "criterion": "Server behavior",
                "verification_method": "Execute handler checks",
                "human_review": False,
            }
        )
        draft["milestones"].append(
            {
                "id": "M2",
                "objective": "server",
                "acceptance_criteria": ["C2"],
                "depends_on": ["M1"],
                "affected_paths": ["server/"],
            }
        )
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.state["settings"]["milestone_checkpoints"] = copy.deepcopy(milestones.DEFAULTS)
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))  # M1 assigned
        self.validation()  # M1's independent validation passes
        stray = self.decision()
        stray["next_task"] = {
            "kind": "implement",
            "milestone_id": "M2",
            "requirements": ["server"],
            "acceptance_criteria": ["C2"],
            "validation_plan": ["run"],
            "findings": [],
        }
        stray["affected_paths"] = ["greet.py"]  # M1's path, not M2's server/
        for paths in (["greet.py"], ["server/handler.py"], ["greet.py", "server/handler.py"]):
            with self.subTest(paths=paths):
                state = copy.deepcopy(self.state)
                stray["affected_paths"] = paths
                lifecycle.assign_task(state, stray, s.snapshot(self.root))
                task = state["current_task"]
                # Contract-legal new outputs stay allowed, but previous/other owners do not.
                self.assertEqual(["server/"], task["affected_paths"])
                self.assertEqual("M2", task["milestone_id"])
                self.assertEqual(stray["next_task"]["requirements"], task["requirements"])
                self.assertEqual(stray["next_task"]["validation_plan"], task["validation_plan"])
                prompt, _ = stage_context.context_packet(state, "builder", self.run / "state.json")
                packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
                self.assertEqual(["server/"], packet["affected_paths"])
                # Read-only revalidation can still check already accepted M1 criteria.
                recheck = copy.deepcopy(stray)
                recheck["next_task"].update(
                    kind="validate",
                    acceptance_criteria=["C1", "C2"],
                    validation_plan=["Execute greeting CLI and server handler checks"],
                )
                lifecycle.assign_task(state, recheck, s.snapshot(self.root))
                self.assertEqual(["C1", "C2"], state["current_task"]["acceptance_criteria"])
                self.assertEqual(recheck["next_task"]["validation_plan"], state["current_task"]["validation_plan"])
                self.assertEqual(["server/"], state["current_task"]["affected_paths"])

    def test_serial_rework_delivers_corrected_paths_to_builder(self):
        self.approve()
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
        contract = copy.deepcopy(self.state["goal_contract"])
        repair = self.decision("REWORK")
        # The owned paths in their declared order, then the correction's new file.
        repair["affected_paths"] = ["greet.py", "test_greeting.py", "formatting.py"]
        repair["next_task"]["requirements"] = ["Correct formatting.py to meet the approved greeting criterion"]
        lifecycle.assign_task(self.state, repair, s.snapshot(self.root))
        prompt, _ = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(repair["affected_paths"], packet["current_task"]["affected_paths"])
        self.assertEqual(repair["affected_paths"], packet["affected_paths"])
        self.assertEqual(repair["next_task"]["requirements"], packet["current_task"]["requirements"])
        self.assertEqual(contract, self.state["goal_contract"])
        # A later report naming only one file must keep the already admitted
        # repair scope, even when it repeats the same objective and recipe.
        repair["affected_paths"] = ["test_greeting.py"]
        lifecycle.assign_task(self.state, repair, s.snapshot(self.root))
        prompt, _ = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        repeated = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(packet["affected_paths"], repeated["affected_paths"])

    def test_serial_rework_retains_existing_paths_when_repair_names_a_subset(self):
        draft = body()
        draft["milestones"][0]["affected_paths"] = ["greet.py", "test_greeting.py"]
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, g.token(self.state["goal_contract"]))
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
        owned = list(self.state["current_task"]["affected_paths"])
        repair = self.decision("REWORK")
        repair["affected_paths"] = owned[:1]
        repair["next_task"]["requirements"] = ["Correct the greeting behavior for the approved criterion"]
        lifecycle.assign_task(self.state, repair, s.snapshot(self.root))
        prompt, _ = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(owned, packet["current_task"]["affected_paths"])
        self.assertEqual(owned, packet["affected_paths"])

    def test_worker_rework_does_not_expand_milestone_ownership(self):
        self.approve()
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
        self.state["parent_run"] = "orchestrator"
        owned = self.state["current_task"]["affected_paths"]
        repair = self.decision("REWORK")
        repair["affected_paths"] = [*owned, "another_worker.py"]
        lifecycle.assign_task(self.state, repair, s.snapshot(self.root))
        prompt, _ = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(owned, packet["current_task"]["affected_paths"])

    def test_serial_rework_in_a_multi_milestone_plan_keeps_repair_paths_after_a_finished_wave(self):
        """Board #66: plan size and past waves do not decide whether the current task runs serially."""
        draft = body()
        draft["acceptance_criteria"].append(
            {"id": "C2", "criterion": "Server", "verification_method": "Execute handler checks", "human_review": False}
        )
        draft["milestones"].append(
            {
                "id": "M2",
                "objective": "server",
                "acceptance_criteria": ["C2"],
                "depends_on": [],
                "affected_paths": ["server/"],
            }
        )
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))  # M1, serially
        owned = list(self.state["current_task"]["affected_paths"])
        repair = self.decision("REWORK")
        repair["affected_paths"] = [*owned, "formatting.py"]
        repair["next_task"]["requirements"] = ["Correct formatting.py to meet the approved greeting criterion"]
        finished_wave = {"orchestration_history": [{"id": "wave-1", "tasks": [{"milestone_id": "M1"}]}]}
        live = {
            "orchestration_batch": {"id": "wave-2"},
            "parent_run": "orchestrator",
            "parent_batch": "batch-1",
        }
        for extra, expected in (
            ({}, [*owned, "formatting.py"]),
            (finished_wave, [*owned, "formatting.py"]),
            *(({key: value}, owned) for key, value in live.items()),
        ):
            with self.subTest(state=sorted(extra)):
                state = copy.deepcopy(self.state)
                state.update(copy.deepcopy(extra))
                lifecycle.assign_task(state, repair, s.snapshot(self.root))
                self.assertEqual(expected, state["current_task"]["affected_paths"])
                prompt, _ = stage_context.context_packet(state, "builder", self.run / "state.json")
                packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
                self.assertEqual(expected, packet["affected_paths"])

    def test_runs_serially_reads_the_live_task_and_batch_only(self):
        cases = (
            ({}, True),
            ({"current_task": {"milestone_id": "M4"}}, True),
            ({"current_task": {"milestone_id": "M4", "milestone_ids": ["M4"]}}, True),
            ({"current_task": {"milestone_id": "M4"}, "orchestration_history": [{"id": "wave-1"}]}, True),
            ({"current_task": {"milestone_id": "M2", "milestone_ids": ["M2", "M3"]}}, False),
            ({"current_task": {"milestone_id": "M4"}, "orchestration_batch": {"id": "wave-2"}}, False),
            ({"current_task": {"milestone_id": "M4"}, "parent_run": "orchestrator"}, False),
            ({"current_task": {"milestone_id": "M4"}, "parent_batch": "batch-1"}, False),
        )
        for state, expected in cases:
            with self.subTest(state=state):
                self.assertIs(expected, lifecycle.runs_serially(state))

    def test_task_paths_fall_back_to_report_without_milestone_ownership(self):
        for ownership in (None, []):
            with self.subTest(ownership=ownership):
                draft = body()
                if ownership is None:
                    draft["milestones"][0].pop("affected_paths")
                else:
                    draft["milestones"][0]["affected_paths"] = ownership
                lifecycle.install_draft(self.state, draft, origin="test")
                lifecycle.human.evaluate(self.state)
                lifecycle.present(self.state)
                lifecycle.approve(self.state, self.state["displayed_goal"])
                decision = self.decision()
                decision["affected_paths"] = ["greet.py", "test_greeting.py"]
                lifecycle.assign_task(self.state, decision, s.snapshot(self.root))
                self.assertEqual(decision["affected_paths"], self.state["current_task"]["affected_paths"])

    def test_execution_handoff_scopes_design_and_highlights_saved_permission(self):
        self.approve()
        self.state["settings"]["figma_file"] = "https://www.figma.com/design/Example123/Task"
        request, qid = self.answer_permission()
        lifecycle.wait_for_user(self.state, request)
        lifecycle.human.evaluate(self.state)
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
        prompt, _ = stage_context.context_packet(self.state, "builder", self.run / "state.json")
        self.assertIn("bounded test, parser, or harness repair", prompt)
        self.assertNotIn("before planning, implementation or validation", prompt)
        self.assertIn('"permission_reuse_context"', prompt)
        self.assertIn(qid, prompt)
        self.assertIn("Read saved_answers before raising", prompt)

    def test_human_acceptance_cannot_cover_invalid_technical_evidence(self):
        self.approve(human=True)
        current = self.validation()
        self.state["validation"].update(verdict="BLOCKED", unverified_criteria=["C1"])
        self.state["validation"]["criterion_results"][0]["status"] = "NOT_VERIFIED"
        original = copy.deepcopy(self.state)
        mutations = [
            lambda v: v.update(unverified_criteria=["C1", "another gap"]),
            lambda v: v["checks"][0].update(exit_code=1),
            lambda v: v.update(findings=[{"blocking": True, "severity": "medium"}]),
            lambda v: v.update(criteria_revision="stale"),
            lambda v: v.update(source_revision="stale"),
            lambda v: v["end_to_end_result"].update(status="NOT_VERIFIED"),
            lambda v: v["criterion_results"].append(copy.deepcopy(v["criterion_results"][0])),
            lambda v: v["criterion_results"][0].update(evidence_refs=[]),
        ]
        for mutate in mutations:
            self.state = copy.deepcopy(original)
            mutate(self.state["validation"])
            lifecycle.human.evaluate(self.state)
            lifecycle.present(self.state)
            with self.assertRaises(ValueError):
                g.approve_review(self.state, "C1", g.review_token(self.state), current)
            self.assertFalse(
                completion_gate.completion_ready(
                    self.state, self.decision("TASK_COMPLETE"), current, require_human_reviews=False
                )
            )

    def test_answer_is_never_approval_and_resume_does_not_bypass_remaining_question(self):
        draft = body(questions=True)
        draft["open_blocking_questions"].append({**draft["open_blocking_questions"][0], "id": "Q2"})
        lifecycle.install_draft(self.state, draft, origin="test")
        self.invoke("--answer", "Q1=CLI")
        self.assertFalse(g.approved(self.state))
        self.assertEqual(2, self.invoke("--resume-paused"))
        self.assertEqual(["Q2"], [q["id"] for q in self.state["pending_questions"]])

    def test_answer_with_resume_paused_dispatches_the_next_stage(self):
        """#509: --resume-paused after a gate-clearing answer continues in this invocation."""
        self.draft(questions=True)
        launched = []

        def halt(**kwargs):
            launched.append(kwargs)
            raise ValueError("halt: dispatch reached the build loop")

        self.assertEqual(2, self.invoke("--answer", "Q1=CLI", "--resume-paused", role=halt))
        self.assertEqual(1, len(launched), "the same invocation must dispatch the next stage")
        self.assertIn("Resumed: dispatching the next stage.", self.stdout)
        self.assertNotIn("Saved; no agent launched", self.stdout)
        self.assertEqual("halt: dispatch reached the build loop", self.state["stop_reason"])

    def test_answer_without_resume_still_saves_without_launching(self):
        self.draft(questions=True)
        self.assertEqual(0, self.invoke("--answer", "Q1=CLI"))
        self.assertIn("Saved; no agent launched by this action.", self.stdout)
        self.assertEqual("RUNNING", self.state["status"])

    def test_resume_paused_with_a_remaining_question_still_saves_without_launching(self):
        draft = body(questions=True)
        draft["open_blocking_questions"].append({**draft["open_blocking_questions"][0], "id": "Q2"})
        lifecycle.install_draft(self.state, draft, origin="test")
        self.assertEqual(0, self.invoke("--answer", "Q1=CLI", "--resume-paused"))
        self.assertIn("Saved; no agent launched by this action.", self.stdout)
        self.assertEqual(["Q2"], [q["id"] for q in self.state["pending_questions"]])

    def test_approve_goal_with_resume_paused_dispatches_the_build(self):
        self.draft()
        selected = g.token(self.state["goal_contract"])
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        launched = []

        def halt(**kwargs):
            launched.append(kwargs)
            raise ValueError("halt: dispatch reached the build loop")

        self.assertEqual(2, self.invoke("--approve-goal", selected, "--resume-paused", role=halt))
        self.assertEqual(1, len(launched), "the same invocation must dispatch after the approval")
        self.assertIn("Resumed: dispatching the next stage.", self.stdout)
        self.assertTrue(g.approved(self.state))
        self.assertEqual("halt: dispatch reached the build loop", self.state["stop_reason"])

    def test_approval_requires_displayed_exact_revision(self):
        self.draft()
        selected = g.token(self.state["goal_contract"])
        with self.assertRaises(ValueError):
            lifecycle.approve(self.state, selected)
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, selected)
        self.assertTrue(g.approved(self.state))
        self.draft()
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        with self.assertRaises(ValueError):
            lifecycle.approve(self.state, selected)
        self.assertFalse(g.approved(self.state))

    def test_edit_invalidates_approval_validation_and_human_review(self):
        self.approve(human=True)
        current = self.validation()
        self.publish_review()
        lifecycle.present(self.state)
        g.approve_review(self.state, "C1", g.review_token(self.state), current)
        old_token = g.token(self.state["goal_contract"])
        revised = body(human=True)
        revised["required_behaviors"].append("Support Unicode names")
        lifecycle.install_draft(self.state, revised, origin="user_edit")
        self.assertNotEqual(old_token, g.token(self.state["goal_contract"]))
        self.assertNotIn("validation", self.state)
        self.assertEqual({}, self.state["human_reviews"])
        self.assertTrue(self.state["validation_archive"])
        self.assertIn("Support Unicode names", lifecycle.render(self.state))
        with self.assertRaises(s.Paused):
            g.execution_guard(self.state)

    def test_in_place_tampering_and_model_approval_claim_do_not_authorize_execution(self):
        self.approve()
        self.state["goal_contract"]["body"]["scope_exclusions"] = []
        self.assertFalse(g.approved(self.state))
        self.draft()
        self.state["goal_contract"]["approval_status"] = "approved"
        self.assertFalse(g.approved(self.state))

    def test_execution_escalates_each_material_issue_via_astra_and_keeps_artifact(self):
        for kind in ["clarification", "contradiction", "infeasible", "permission", "goal_change"]:
            with self.subTest(kind=kind):
                self.setUp()
                self.approve()
                lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
                value = {
                    **envelope(self.state),
                    "summary": "Useful partial work",
                    "user_request": {
                        "kind": kind,
                        "discovered": "Need an external service",
                        "impact": "Current scope prohibits it",
                        "decision_needed": "Choose local storage or authorize the service",
                        "options": ["Local: no service", "Service: credentials needed"],
                        "proposed_delta": "Add service permission",
                    },
                }
                runner.apply_result(
                    self.state,
                    "builder",
                    value,
                    {"stage": "builder", "output": "saved", "changed_files": ["greet.py"]},
                    self.root,
                    self.run,
                )
                self.assertEqual("review_completion", self.state["next_stage"])
                self.assertEqual("RUNNING", self.state["status"])
                self.assertEqual("Useful partial work", self.state["implementation"]["summary"])
                decision = {**self.decision("BLOCKED"), "user_request": value["user_request"]}
                output = self.run / f"blocked-{kind}.json"
                s.atomic_json(output, decision)
                runner.apply_result(
                    self.state,
                    "review_completion",
                    decision,
                    {
                        "stage": "review_completion",
                        "output": str(output),
                        "source_revision": s.snapshot(self.root)["revision"],
                    },
                    self.root,
                    self.run,
                )
                self.assertEqual("Useful partial work", self.state["implementation"]["summary"])
                if kind in ("permission", "goal_change"):
                    # A material decision is published to the user at the writer boundary.
                    self.assertEqual("escalate", lifecycle.human.evaluate(self.state))
                    self.assertEqual("WAITING_FOR_USER", self.state["phase"])
                    self.assertEqual(kind, lifecycle.human.current(self.state)["scope"])
                    self.assertEqual(2, self.invoke("--resume-paused"))
                    self.assertEqual("WAITING_FOR_USER", self.state["status"])
                else:
                    # A clarification or blocker first goes to AutoResolver's
                    # diagnosis; the user is not asked and no builder is dispatched
                    # (no write authority). The launch itself is workspace-write
                    # like the other judging stages: the Resolver writes its report
                    # and probe evidence under .autocode/, and the after-stage
                    # source snapshot, not the sandbox, keeps source unchanged.
                    runner.normalize_human_boundary(self.state, self.run)
                    self.assertEqual("RESOLVING", self.state["phase"])
                    self.assertEqual("resolve", self.state["next_stage"])
                    self.assertIsNone(lifecycle.human.current(self.state))
                    launched = []

                    def diagnose(**kwargs):
                        launched.append(kwargs)
                        raise s.Paused("PAUSED_TEST_LAUNCH", "Mock diagnosis admitted; no provider called")

                    self.assertEqual(2, self.invoke("--resume-paused", role=diagnose))
                    self.assertEqual(["resolve"], [call["state"]["next_stage"] for call in launched])
                    self.assertFalse(launched[0]["allow_write"])
                    self.assertEqual("workspace-write", launched[0]["sandbox"])
                self.assertEqual("Useful partial work", self.state["implementation"]["summary"])

    def test_goal_change_answer_requires_new_revision_and_approval(self):
        self.approve()
        before = g.token(self.state["goal_contract"])
        lifecycle.wait_for_user(
            self.state,
            {
                "kind": "goal_change",
                "decision_needed": "Allow Unicode?",
                "impact": "Changes scope",
                "discovered": "Names include non-ASCII",
                "options": ["Yes", "No"],
                "proposed_delta": "Accept Unicode",
            },
        )
        lifecycle.human.evaluate(self.state)
        g.answer(self.state, self.state["pending_questions"][0]["id"], "Yes")
        self.assertFalse(g.approved(self.state))
        revised = body()
        revised["required_behaviors"].append("Accept Unicode")
        lifecycle.install_draft(self.state, revised, origin="draft_plan")
        self.assertNotEqual(before, g.token(self.state["goal_contract"]))
        with self.assertRaises(ValueError):
            lifecycle.approve(self.state, before)

    def test_optional_backlog_does_not_block_completion(self):
        self.approve()
        self.validation()
        decision = self.decision("TASK_COMPLETE")
        decision["deferred_backlog"] = ["Optional web UI", "Optional colours"]
        runner.apply_result(self.state, "review_completion", decision, {"output": "final"}, self.root, self.run)
        self.assertEqual("COMPLETE", self.state["phase"])
        self.assertEqual(2, len(self.state["deferred_backlog"]))

    def test_cannot_start_optional_work_once_goal_has_current_passing_evidence(self):
        self.approve()
        self.validation()
        # First CONTINUE for this artifact: the Completion Owner is sent back once, told why.
        runner.apply_result(self.state, "review_completion", self.decision(), {"output": "extra"}, self.root, self.run)
        self.assertEqual(("RUNNING", "review_completion"), (self.state["status"], self.state["next_stage"]))
        self.assertIn("Return TASK_COMPLETE", self.state["stop_reason"])
        prompt, _ = stage_context.context_packet(self.state, "review_completion", self.run / "state.json")
        self.assertIn(json.dumps(self.state["stop_reason"]), prompt)
        # CONTINUE again for the same artifact: the user decides.
        runner.apply_result(self.state, "review_completion", self.decision(), {"output": "extra"}, self.root, self.run)
        self.assertEqual("PAUSED_COMPLETION_REVIEW", self.state["status"])
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertNotIn("active_stage", self.state)

    def test_repeated_validation_consumes_iteration_budget(self):
        self.approve()
        initial = self.state["iteration"]
        runner.apply_result(
            self.state, "review_completion", self.decision("VALIDATE"), {"output": "review"}, self.root, self.run
        )
        self.assertEqual(initial + 1, self.state["iteration"])
        self.assertEqual("tester", self.state["next_stage"])

    def test_completion_requires_current_artifact_all_evidence_and_actual_human_approval(self):
        self.approve(human=True)
        current = self.validation()
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))
        self.publish_review()
        lifecycle.present(self.state)
        g.approve_review(self.state, "C1", g.review_token(self.state), current)
        self.assertTrue(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))
        for status in ["FAIL", "UNVERIFIED", "SKIPPED", "AWAITING_USER"]:
            saved = copy.deepcopy(self.state)
            self.state["validation"]["criterion_results"][0]["status"] = status
            self.assertFalse(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))
            self.state = saved
        (self.root / "greet.py").write_text("changed")
        with self.assertRaises(ValueError):
            g.approve_review(self.state, "C1", g.review_token(self.state), s.snapshot(self.root))
        self.assertFalse(
            completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), s.snapshot(self.root))
        )

    def test_accept_completion_probe_carries_the_current_task_identity(self):
        """F7: --accept-completion was unreachable whenever a task was assigned."""
        self.approve()
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
        self.validation()
        self.assertEqual([], g.missing_human_reviews(self.state))
        task_id = (self.state.get("current_task") or {}).get("id", "")
        self.assertTrue(task_id)
        runner.accept_completion(self.state, self.root)
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        self.assertEqual("user_cli", self.state.get("completion_actor"))
        self.assertEqual(task_id, self.state["final_decision"].get("task_id"))

    def test_accept_completion_stamps_open_escalations_and_builder_retries_passed(self):
        """#612: --accept-completion stamps open escalations and Builder retries passed."""
        import autocode_route_ladder as route_ladder
        import autocode_run_view as run_view

        self.approve()
        lifecycle.assign_task(self.state, self.decision(), s.snapshot(self.root))
        self.validation()
        self.state["reasoning_escalations"] = [{"role": "tester", "trigger": "validation_rework"}]
        self.state["builder_retry_decisions"] = [
            {"action": "retry"},
            {"action": "escalate"},
        ]
        self.assertEqual({"passed": 0, "paused": 0, "open": 3}, route_ladder.outcome_summary(self.state))
        runner.accept_completion(self.state, self.root)
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        self.assertEqual("passed", self.state["reasoning_escalations"][0].get("outcome"))
        self.assertEqual("passed", self.state["builder_retry_decisions"][0].get("outcome"))
        self.assertEqual("passed", self.state["builder_retry_decisions"][1].get("outcome"))
        self.assertEqual({"passed": 3, "paused": 0, "open": 0}, route_ladder.outcome_summary(self.state))
        self.assertEqual({"passed": 3, "paused": 0, "open": 0}, run_view.view(self.state)["escalation_outcomes"])

    def test_human_only_pending_validation_closes_only_after_current_review(self):
        self.approve(human=True)
        current = self.validation()
        validation = self.state["validation"]
        validation["verdict"] = "BLOCKED"
        validation["criterion_results"][0]["status"] = "NOT_VERIFIED"
        validation["unverified_criteria"] = ["C1 — awaiting explicit human review"]
        # A review is requested and published (the AutoResolver human protocol) before it can be approved.
        lifecycle.wait_for_user(
            self.state,
            {
                "kind": "human_review",
                "criteria": ["C1"],
                "decision_needed": "Review C1 on the current artifact.",
                "impact": "C1 needs human acceptance",
                "options": ["Approve", "Reject"],
                "proposed_delta": "",
            },
        )
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))
        g.approve_review(self.state, "C1", selected, current)
        self.assertTrue(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))
        self.state["human_reviews"].clear()
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))
        self.state["validation"]["unverified_criteria"] = ["C2 — unrelated failure"]
        self.assertFalse(g.human_only_pending_validation(self.state, self.state["validation"], "C1"))

    def test_the_plain_status_view_shows_an_accepted_review_as_no_longer_pending(self):
        """Without --inspect-evidence the view read a human criterion as pending forever (#2342)."""
        self.approve(human=True)
        current = self.validation()
        self.publish_review()
        lifecycle.present(self.state)
        pending = runner.run_view.view(self.state)["verification"]["coverage"][0]
        self.assertEqual((True, "unchecked"), (pending["human_acceptance_pending"], pending["state"]))
        g.approve_review(self.state, "C1", g.review_token(self.state), current)
        self.assertEqual(["C1"], runner.run_view.accepted_reviews(self.state))
        accepted = runner.run_view.view(self.state)["verification"]["coverage"][0]
        # Accepted, though the report stays unchecked until an actual inspection makes it current.
        self.assertEqual((False, "unchecked"), (accepted["human_acceptance_pending"], accepted["state"]))
        self.state["validation"]["source_revision"] = "changed"  # the receipt no longer binds this validation
        self.assertTrue(runner.run_view.view(self.state)["verification"]["coverage"][0]["human_acceptance_pending"])

    def test_saved_answers_render_as_one_line_each_not_as_their_json_record(self):
        """Every later launch dumped the answer records, tokens included, as JSON (#2363)."""
        self.draft(questions=True)
        lifecycle.human.evaluate(self.state)
        asked = self.state["pending_questions"][0]
        g.answer(self.state, asked["id"], "accept default", delegated=True)
        self.state["answers"]["decision-limit"] = {
            "kind": "permission_answer",
            "question": {"id": "decision-limit", "question": "Raise the run limit?"},
            "text": "Approve the saved limit change",
            "contract_token": "r1:secret",
        }
        shown = lifecycle.render(self.state)
        section = shown.split("Saved user answers:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(
            [
                f"  - {asked['id']}: {asked['question']} -> {asked['proposed_default']} (the proposed default, delegated)",
                "  - decision-limit: Raise the run limit? -> Approve the saved limit change (a permission decision)",
            ],
            section.splitlines(),
        )
        self.assertNotIn("r1:secret", shown)
        self.assertNotIn("contract_token", shown)

    def test_the_review_stop_names_the_changed_files_and_where_to_read_the_change(self):
        """The gate asked for approval of a change it never located (#2360)."""
        self.approve(human=True)
        self.validation()
        self.state["run_dir"] = "/project/.autocode/runs/r1"  # the request's binding names the run
        self.publish_review()
        lifecycle.present(self.state)
        milestone = self.state["goal_contract"]["body"]["milestones"][0]["id"]
        self.state["code_checkpoints"] = [
            {"id": "code-1", "milestone_id": milestone, "changed_files": ["greet.py"], "available": True}
        ]
        shown = lifecycle.render(self.state)
        self.assertIn("  [C1] Contract holds\n", shown)
        self.assertIn("    Changed: greet.py\n", shown)
        self.assertIn(
            "See the change and its evidence: autocode review --show --run-dir /project/.autocode/runs/r1", shown
        )

    def test_medium_blocking_finding_blocks_even_with_tests_passing(self):
        self.approve()
        current = self.validation()
        self.state["validation"]["findings"] = [
            {"severity": "medium", "blocking": True, "finding": "Required behavior missing"}
        ]
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))

    def test_nonblocking_preference_finding_does_not_prevent_completion(self):
        self.approve()
        current = self.validation()
        self.state["validation"]["findings"] = [
            {"severity": "low", "blocking": False, "finding": "Consider renaming this class"}
        ]
        self.assertTrue(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))

    def test_completion_surfaces_only_open_nonblocking_findings(self):
        findings = [
            {
                "id": "F-preference",
                "status": "open",
                "severity": "low",
                "blocking": False,
                "finding": "Consider renaming this class",
                "evidence": "greet.py:12 uses an ambiguous class name",
            },
            {
                "id": "F-resolved",
                "status": "resolved",
                "severity": "low",
                "blocking": False,
                "finding": "Already resolved suggestion",
                "evidence": "greet.py:9",
            },
            {
                "id": "F-blocking",
                "status": "open",
                "severity": "medium",
                "blocking": True,
                "finding": "Open blocking defect",
                "evidence": "test_greeting.py:20",
            },
        ]
        state = {
            "goal_contract": {"revision": 3, "body": {"acceptance_criteria": []}},
            "validation": {"criterion_results": [], "source_revision": "abc123", "output": "validation.json"},
            "workspace": "/workspace",
            "final_decision": {"agreed_limitations": []},
            "findings_ledger": findings,
        }

        rendered = g.render_completion(state)
        section = rendered.split("Unresolved non-blocking findings:\n", 1)[1]
        self.assertIn("[F-preference] low: Consider renaming this class", section)
        self.assertIn("Evidence: greet.py:12 uses an ambiguous class name", section)
        self.assertNotIn("Already resolved suggestion", section)
        self.assertNotIn("Open blocking defect", section)

        state["findings_ledger"] = findings[1:]
        self.assertNotIn("Unresolved non-blocking findings:", g.render_completion(state))

    def test_missing_criterion_cannot_hide_behind_green_suite(self):
        self.approve()
        current = self.validation()
        self.state["validation"]["criterion_results"] = []
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("TASK_COMPLETE"), current))

    def test_criterion_cannot_cite_a_fabricated_event_beside_a_real_passing_check(self):
        self.approve()
        self.validation()
        value = copy.deepcopy(self.state["validation"])
        value["criterion_results"][0]["evidence_refs"] = ["event:invented"]
        before = copy.deepcopy(self.state)
        # #1070 refuses the citation itself; the fabricated-event scan never runs.
        with self.assertRaisesRegex(ValueError, "cites evidence the runner did not verify"):
            runner.apply_result(
                self.state, "tester", value, {"events": str(self.run / "sol.jsonl")}, self.root, self.run
            )
        self.assertEqual(before, self.state)

    def test_changed_evidence_blocks_human_review(self):
        self.approve(human=True)
        current = self.validation()
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        (self.run / "sol.jsonl").write_text("changed")
        with self.assertRaises(ValueError):
            g.approve_review(self.state, "C1", selected, current)

    def test_user_command_reloads_checkpoint_after_acquiring_lock(self):
        self.draft()

        @contextlib.contextmanager
        def concurrent_update(workspace):
            saved = s.read(self.run / "state.json")
            saved["user_events"].append({"kind": "concurrent-user-event"})
            s.atomic_json(self.run / "state.json", saved)
            yield

        with patch.object(s, "run_lock", concurrent_update):
            self.assertEqual(0, self.invoke("--show-goal"))
        self.assertIn({"kind": "concurrent-user-event"}, self.state["user_events"])

    def test_safe_boundary_feedback_is_applied_once_and_requires_explicit_continue(self):
        self.approve()
        s.atomic_json(self.run / "state.json", self.state)
        receipt = interventions.submit(
            self.root, self.run, request_id="change-1", kind="feedback", text="Retain the partial implementation"
        )
        self.assertTrue(runner.consume_interventions(self.state, self.run, self.root))
        self.assertEqual("PAUSED_INTERVENTION", self.state["status"])
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.assertFalse(g.approved(self.state))
        self.assertEqual("intervention-change-1", self.state["brief_feedback"][-1]["id"])
        self.assertEqual(["change-1"], [item["id"] for item in self.state["applied_interventions"]])
        self.assertEqual([], interventions.inspect(self.root, self.run)["requests"])
        self.assertFalse(runner.consume_interventions(self.state, self.run, self.root))
        self.assertEqual(receipt["receipt"]["text"], self.state["applied_interventions"][0]["text"])

    def test_pause_only_preserves_approval_and_has_an_acknowledgement_lifecycle(self):
        self.approve()
        prior_stage = self.state["next_stage"]
        s.atomic_json(self.run / "state.json", self.state)
        interventions.submit(self.root, self.run, request_id="pause-1", kind="pause", text="")
        self.assertTrue(runner.consume_interventions(self.state, self.run, self.root))
        self.assertEqual("PAUSED_INTERVENTION", self.state["status"])
        self.assertEqual(prior_stage, self.state["next_stage"])
        self.assertTrue(g.approved(self.state))
        self.assertIsNone(self.state["pause_intent"]["acknowledged_at"])
        self.assertEqual(2, self.invoke())
        (self.run / "pause-requested").write_text("fixture")
        self.assertEqual(2, self.invoke("--resume-paused"))
        self.assertIsNotNone(self.state["pause_intent"]["acknowledged_at"])

    def test_stale_role_result_and_criterion_weakening_are_transactionally_rejected(self):
        self.approve()
        saved = copy.deepcopy(self.state)
        result = self.decision()
        result["contract_revision"] -= 1
        with self.assertRaises(s.Paused):
            runner.apply_result(self.state, "plan_task", result, {}, self.root, self.run)
        self.assertEqual(saved, self.state)
        result = self.decision()
        result["acceptance_criteria"][0]["criterion"] = "Easier goal"
        with self.assertRaises(s.Paused):
            runner.apply_result(self.state, "plan_task", result, {}, self.root, self.run)
        self.assertEqual(saved, self.state)

    def test_user_decisions_cannot_be_invented(self):
        proposed = body()
        proposed["delegated_decisions"] = [{"text": "Use web", "basis": "delegated", "answer_id": "invented"}]
        with self.assertRaises(ValueError):
            lifecycle.install_draft(self.state, proposed, origin="agent")
        self.draft(questions=True)
        lifecycle.human.evaluate(self.state)
        g.answer(self.state, "Q1", "accept default", delegated=True)
        proposed["delegated_decisions"][0]["answer_id"] = "Q1"
        lifecycle.install_draft(self.state, proposed, origin="agent")
        self.assertFalse(g.approved(self.state))

    def test_inferred_assumption_must_not_cite_an_answer_id(self):
        proposed = body()
        proposed["accepted_assumptions"] = [
            {"text": "Plan is the baseline", "basis": "original_request", "answer_id": "original-request"}
        ]
        with self.assertRaises(ValueError):
            lifecycle.install_draft(self.state, proposed, origin="agent")
        proposed["accepted_assumptions"][0]["answer_id"] = ""
        lifecycle.install_draft(self.state, proposed, origin="agent")
        self.assertFalse(g.approved(self.state))

    def test_migration_retains_work_sessions_limits_and_does_not_approve(self):
        legacy = copy.deepcopy(self.state)
        legacy.update(
            version=2,
            next_stage="tester",
            sessions={"builder": "existing-session"},
            implementation={"summary": "completed batch"},
            changed_files=["greet.py"],
            iteration=4,
        )
        legacy["validation"] = {"verdict": "PASS"}
        legacy["stages"] = [{"output": "saved-terra.json"}]
        legacy["answers"] = {"saved-question": {"text": "Known answer", "kind": "answer"}}
        lifecycle.migrate(legacy)
        self.assertEqual("existing-session", legacy["sessions"]["builder"])
        self.assertEqual("completed batch", legacy["implementation"]["summary"])
        self.assertEqual(4, legacy["iteration"])
        self.assertEqual("tester", legacy["pre_goal_checkpoint"]["next_stage"])
        self.assertEqual("draft_plan", legacy["next_stage"])
        self.assertFalse(g.approved(legacy))
        self.assertEqual("saved-terra.json", legacy["stages"][0]["output"])
        self.assertTrue(legacy["validation_archive"])
        self.assertEqual("Known answer", legacy["answers"]["saved-question"]["text"])
        self.assertIn("Reconstruct the goal from the request and saved work", lifecycle.render(legacy))

    def test_active_or_uncertain_migration_refuses_without_discarding_work(self):
        for field in ["active_stage", "uncertain_artifacts"]:
            legacy = {**self.state, "version": 2, field: "still pending"}
            before = copy.deepcopy(legacy)
            with self.assertRaises(s.Paused):
                lifecycle.migrate(legacy)
            self.assertEqual(before, legacy)

    def test_limits_pause_and_cannot_complete(self):
        self.approve()
        for name, value, expected in [
            ("iteration_ceiling", 0, "PAUSED_ITERATION_LIMIT"),
            ("max_seconds", 1, "PAUSED_TIME_LIMIT"),
            ("no_progress_batches", 1, "PAUSED_NO_PROGRESS"),
        ]:
            with self.subTest(name=name):
                saved = copy.deepcopy(self.state)
                self.state["settings"]["limits"][name] = value
                self.state.update(
                    active_seconds=1,
                    no_progress_batches=1,
                    stages=[{"metrics": {"provider_tokens": {"input_tokens": 1, "output_tokens": 1}}}],
                )
                self.assertEqual(2, self.invoke())
                # The limit pause is now an AutoResolver operational request that keeps
                # the original pause status as its origin; the run still cannot continue.
                assert_operational_wait(self, self.state, expected)
                self.assertNotEqual("TASK_COMPLETE", self.state["status"])
                self.state = saved

    def test_interrupted_abandoned_unknown_usage_retains_work_and_allows_resume(self):
        self.approve()
        self.state["settings"]["limits"]["max_reported_tokens"] = 100
        base = self.run / "iterations/001/terra-01"
        base.parent.mkdir(parents=True)
        s.atomic_json(base.with_suffix(".before.json"), s.snapshot(self.root))
        raw_events = '{"type":"thread.started","thread_id":"interrupted-session"}\n'
        base.with_suffix(".jsonl").write_text(raw_events)
        (self.root / "partial.py").write_text("# retained partial work\n")
        self.state.update(
            status="PAUSED_INTERRUPTED",
            phase="PAUSED_OR_BLOCKED",
            next_stage="builder",
            active_stage={
                "role": "builder",
                "stage": "builder",
                "iteration": 1,
                "duration_seconds": 8,
                "output": str(base.with_suffix(".json")),
                "events": str(base.with_suffix(".jsonl")),
                "before_ref": str(base.with_suffix(".before.json")),
                "exit_code": -15,
            },
        )
        self.state["sessions"]["builder"] = "interrupted-session"
        self.assertEqual(2, self.invoke("--resume-paused"))
        assert_operational_block(self, self.state, "PAUSED_PROVIDER_UNCERTAIN")
        self.assertIn("AutoCode could not safely continue its internal recovery", self.stderr)
        self.assertEqual(0, self.invoke("--abandon-stage", "001/terra-01"))
        self.assertEqual("PAUSED_STAGE_ABANDONED", self.state["status"])
        self.assertNotIn("active_stage", self.state)
        self.assertNotIn("builder", self.state["sessions"])
        archived = copy.deepcopy(self.state["stages"])
        # The saved stages also hold AutoResolver's runner-owned diagnostic receipt.
        abandoned = [row for row in archived if not row.get("runner_owned")]
        self.assertEqual(1, len(abandoned))
        self.assertTrue(abandoned[0]["abandoned"])
        self.assertIsNone(abandoned[0]["metrics"]["provider_tokens"]["input_tokens"])
        self.assertIsNone(abandoned[0]["metrics"]["provider_tokens"]["output_tokens"])
        events = abandoned[0]["events"]
        self.assertNotEqual(str(base.with_suffix(".jsonl")), events)
        calls = []

        def admitted(**kwargs):
            calls.append(kwargs)
            raise s.Paused("PAUSED_TEST_LAUNCH", "Offline stage admission verified")

        self.assertEqual(2, self.invoke("--resume-paused", role=admitted))
        self.assertEqual(1, len(calls))
        self.assertEqual("PAUSED_TEST_LAUNCH", self.state["status"])
        self.assertNotIn("max_reported_tokens", self.state["settings"]["limits"])
        self.assertEqual(archived, self.state["stages"][: len(archived)])
        self.assertEqual(raw_events, Path(events).read_text())
        self.assertEqual("# retained partial work\n", (self.root / "partial.py").read_text())
        self.assertEqual(8, self.state["active_seconds"])

    def test_every_exit_from_the_build_loop_ends_the_early_baseline(self):
        # #3859: a pause left the background base suite running in this process, still writing
        # under the run directory, and the fixture's temporary directory could not be removed.
        self.approve()
        head = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True, text=True)
        self.state["base_commit"] = head.stdout.strip()
        baseline = copy.deepcopy(self.state)
        exits = {
            "pause": lambda: s.Paused("PAUSED_TEST_LAUNCH", "Offline stage admission verified"),
            "loop exit": lambda: runner.orchestrator.LoopExit(2),
        }
        for name, stop in exits.items():
            with self.subTest(exit=name):
                self.state = copy.deepcopy(baseline)
                started = threading.Event()

                def slow_baseline(workspace, base, run_dir, **kwargs):
                    # Polls the cancellation the way a supervised command does.
                    cancellation = command_supervision.CANCELLATION.get()
                    started.set()
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        if cancellation is not None and (request := cancellation()):
                            raise command_supervision.CheckCancelled(request)
                        time.sleep(0.02)
                    raise AssertionError("the early baseline was never stopped")

                def stopped_while_it_runs(**kwargs):
                    self.assertTrue(started.wait(30), "the early baseline did not start")
                    raise stop()

                with patch.object(early_baseline.verify, "baseline", side_effect=slow_baseline):
                    self.assertEqual(2, self.invoke(role=stopped_while_it_runs))
                running = [t for t in threading.enumerate() if t.name == "autocode-early-baseline" and t.is_alive()]
                self.assertEqual([], running)
                self.assertNotIn("active_runner_check", self.state)

    def test_saved_token_pause_can_resume_without_a_new_spending_allowance(self):
        self.approve()
        baseline = copy.deepcopy(self.state)
        human = runner.resolver_runtime.human
        for status in ("PAUSED_BUDGET", "PAUSED_USAGE_UNKNOWN"):
            with self.subTest(status=status):
                self.state = copy.deepcopy(baseline)
                self.state["settings"]["limits"]["max_reported_tokens"] = 1
                self.state["settings"]["budget_origins"] = {"max_reported_tokens": "user_explicit"}
                self.state.update(status=status, stop_reason="Saved token guard exhausted")
                # Seed historical authority with the shared legacy fixture. Today's
                # publisher deliberately produces an internal hold, never this request.
                legacy_publication(self.state, self.run, pause=status, budget={"kind": "max_reported_tokens"})
                self.assertIsNotNone(human.retained(self.state))
                calls = []

                def admitted(**kwargs):
                    calls.append(kwargs)
                    raise s.Paused("PAUSED_TEST_LAUNCH", "Offline stage admission verified")

                self.assertEqual(2, self.invoke("--resume-paused", role=admitted))
                self.assertEqual(1, len(calls))
                self.assertEqual("PAUSED_TEST_LAUNCH", self.state["status"])
                self.assertNotIn(human.PUBLIC, self.state)
                self.assertEqual(baseline["goal_contract"], self.state["goal_contract"])

    def test_saved_token_setting_does_not_bypass_plan_approval(self):
        self.draft()
        self.state["settings"]["limits"]["max_reported_tokens"] = 1
        self.assertEqual(2, self.invoke("--resume-paused"))
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        self.assertFalse(g.approved(self.state))

    def test_legacy_token_cap_does_not_stop_known_or_unknown_usage(self):
        self.approve()
        baseline = copy.deepcopy(self.state)
        for tokens in ({"input_tokens": 2000000, "output_tokens": 100}, {"input_tokens": None, "output_tokens": None}):
            with self.subTest(tokens=tokens):
                self.state = copy.deepcopy(baseline)
                self.state["settings"]["limits"]["max_reported_tokens"] = 1
                attempt = {"metrics": {"provider_tokens": tokens}, "output": "saved-attempt.json"}
                self.state["stages"].append(attempt)
                calls = []

                def admitted(**kwargs):
                    calls.append(kwargs)
                    raise s.Paused("PAUSED_TEST_LAUNCH", "Offline stage admission verified")

                self.assertEqual(2, self.invoke(role=admitted))
                self.assertEqual(1, len(calls))
                self.assertEqual("PAUSED_TEST_LAUNCH", self.state["status"])
                self.assertNotIn("max_reported_tokens", self.state["settings"]["limits"])
                self.assertEqual(attempt, self.state["stages"][0])

    def test_cli_approve_saves_ready_without_launching(self):
        self.draft()
        self.invoke("--show-goal")
        self.assertEqual(0, self.invoke("--approve-goal", g.token(self.state["goal_contract"])))
        self.assertEqual("READY_TO_EXECUTE", self.state["phase"])

    def test_show_goal_explains_the_approval_it_asks_for(self):
        # Issue #381: the plan approval says what the revision and its token are, what
        # approving authorizes and the limits in effect, and names the command that approves.
        self.draft()
        self.state["settings"]["limits"].update(max_seconds=43200, stage_timeout_seconds=3600)
        self.assertEqual(0, self.invoke("--show-goal"))
        contract, shown = self.state["goal_contract"], self.stdout
        selected = g.token(contract)
        revision = contract["revision"]
        self.assertIn(
            f"Plan revision {revision} (r{revision}) waits for your approval. Approving it authorizes implementation",
            shown,
        )
        self.assertIn("SHA-256 lock on this exact plan", shown)
        self.assertIn(
            "Limits in effect: 12 h of active time for the run, 1 h per stage, "
            "stops after iteration 5 (now at 1), one Builder at a time.",
            shown,
        )
        # The token line keeps its exact format: tools and live checks parse it.
        self.assertEqual([selected], re.findall(r"^Approval token: ([^\n]*)$", shown, re.MULTILINE))
        commands = re.findall(r"^To approve this plan: (.*)$", shown, re.MULTILINE)
        self.assertEqual([f"autocode --run-dir {shlex.quote(str(self.run))} --approve-goal {selected}"], commands)
        self.assertEqual(0, self.invoke(*shlex.split(commands[0])[1:]))
        self.assertTrue(g.approved(self.state))

    def test_show_goal_ends_with_what_the_approval_decides(self):
        # Issue #381: the full brief runs to hundreds of lines, so the last screen of the approval
        # stop summarizes the decision, right above the limits and the approve command.
        self.draft(human=True)
        self.assertEqual(2, self.invoke("--no-chat", "--details"))  # the full stop a plain run prints (#2535)
        stop = self.stdout
        self.assertEqual(0, self.invoke("--show-goal"))
        revision = self.state["goal_contract"]["revision"]
        decision = "\n".join(
            [
                f"Before you approve r{revision} (a summary of the plan above):",
                "What it will do:",
                "  Provide a deterministic greeting CLI",
                "Built in 1 milestone: M1.",
                "What it may change:",
                "  - Read and edit only this fixture Git workspace; no external writes",
                "Out of scope:",
                "  - Web service",
                "  - Deployment",
                "Done when:",
                "  [C1] Contract holds",
                "    Checked by: Execute greeting and invalid-input regression checks",
                "    Also needs your review of the result before the run can complete.",
                "What passing proves:",
                "  - An independent check of the final source must pass every criterion above (it may leave those "
                "marked for your review to you), and the runner itself re-runs that check's commands in a clean copy: "
                "each must exit 0.",
                "  - No criterion is marked test: or guard:, so nothing shows that a check would fail without the change.",
                "  - Not proven: behavior no criterion describes, or inputs no check exercises.",
                "",
                "Limits in effect: ",
            ]
        )
        for shown in (stop, self.stdout):
            self.assertEqual(1, shown.count(decision))
            # Below the full brief, whose sections keep their order and text.
            self.assertLess(
                shown.index("\nAcceptance criteria:\n  [C1] Contract holds\n    Verify: "), shown.index(decision)
            )
            self.assertLess(shown.index("\nMilestones:\n  [M1] "), shown.index(decision))
            # Then only the limits, the two commands and the state line remain of the brief.
            tail = shown[shown.index(decision) + len(decision) :].splitlines()
            self.assertTrue(tail[1].startswith("To approve this plan: autocode --run-dir "))
            self.assertTrue(tail[2].startswith("To change it instead: "))
            self.assertEqual(["", "State: AWAITING_GOAL_APPROVAL / AWAITING_GOAL_APPROVAL"], tail[3:5])
            self.assertEqual(
                [g.token(self.state["goal_contract"])], re.findall(r"^Approval token: ([^\n]*)$", shown, re.MULTILINE)
            )
        # Nothing to decide, nothing summarized: once approved, and at a question stop.
        self.assertEqual(0, self.invoke("--approve-goal", g.token(self.state["goal_contract"])))
        self.assertEqual(0, self.invoke("--show-goal"))
        self.assertNotIn("Before you approve", self.stdout)
        self.assertNotIn("What passing proves:", self.stdout)
        self.draft(questions=True)
        self.invoke("--no-chat")
        self.assertEqual(0, self.invoke("--show-goal"))
        self.assertIn("Should the greeting be a CLI or web endpoint?", self.stdout)
        self.assertNotIn("Before you approve", self.stdout)
        self.assertNotIn("Approval token:", self.stdout)

    def test_approval_stop_leads_with_the_decision_and_keeps_the_machinery_behind_details(self):
        # Issue #2535: the stop a plain run prints starts with the summary in plain words; the contract
        # diff and file hashes wait behind --details; Resolver controls stay in the structured channel.
        self.draft(human=True)
        self.state["contract_history"] = [copy.deepcopy(self.state["goal_contract"])]
        self.state["contract_history"][0]["body"]["intended_outcome"] = "An earlier outcome"
        self.assertEqual(2, self.invoke("--no-chat", "--details"))
        full = self.stdout
        self.assertEqual(0, self.invoke("--show-goal"))
        brief = slice(full.index("Build brief r"), full.rindex("\nState: ") + 1)
        self.assertEqual(full[brief], self.stdout[self.stdout.index("Build brief r") :][: brief.stop - brief.start])
        self.assertEqual(2, self.invoke("--no-chat"))
        shown, contract = self.stdout, self.state["goal_contract"]
        selected, revision = g.token(contract), contract["revision"]
        published = copy.deepcopy(resolver_human.current(self.state))
        self.assertIsNotNone(published)
        blocks = shown[shown.index("Before you approve") :].split("\n\n")
        self.assertTrue(blocks[0].startswith(f"Before you approve r{revision}:\nWhat it will do:\n"))
        self.assertIn("Done when:\n  [C1] Contract holds\n    Checked by: ", blocks[0])
        self.assertTrue(blocks[1].startswith("Limits in effect: "))
        pointer = f"autocode --run-dir {shlex.quote(str(self.run))} --details"
        self.assertEqual(
            "The full plan, its changes since the last revision and the request tokens: "
            f"{pointer} (in the chat, /details)",
            blocks[2],
        )
        before = shown[: shown.index(pointer)]
        for machinery in (
            "Contract delta:",
            "+++ current",
            selected.split(":")[1],
            "Approval token:",
            published["request_id"],
            "Verification obligations",
        ):
            self.assertNotIn(machinery, before)
            self.assertIn(machinery, full)
        for machinery in ("Contract delta:", published["request_token"], "Approval token:"):
            self.assertNotIn(machinery, shown)
        self.assertNotIn(published["request_token"], full)
        self.assertEqual(published, resolver_human.current(self.state))
        self.assertEqual(0, self.invoke("--status", "--json"))
        self.assertEqual(selected, json.loads(self.stdout)["view"]["needs"]["token"])
        self.assertEqual(published, resolver_human.current(self.state))
        # Approval still binds to the exact plan shown: the one approve command names its token.
        commands = re.findall(r"^To approve this plan: (.*)$", shown, re.MULTILINE)
        self.assertEqual([f"autocode --run-dir {shlex.quote(str(self.run))} --approve-goal {selected}"], commands)
        self.assertTrue(shown.endswith("\nState: AWAITING_GOAL_APPROVAL / AWAITING_GOAL_APPROVAL\n"))
        self.assertEqual(0, self.invoke(*shlex.split(commands[0])[1:]))
        self.assertTrue(g.approved(self.state))

    def test_approval_stop_json_is_unchanged_by_the_short_screen(self):
        # Issue #2535: only the human rendering changes; --json prints the --status payload either way.
        self.draft()
        self.assertEqual(2, self.invoke("--no-chat"))
        payloads = []
        for extra in ((), ("--details",)):
            self.assertEqual(2, self.invoke("--no-chat", "--json", *extra))
            payloads.append(json.loads(self.stdout))
            self.assertEqual("AWAITING_GOAL_APPROVAL", payloads[-1]["view"]["status"])
        for payload in payloads:  # what differs between any two invocations: when, and which controller
            payload["view"]["controller"].pop("receipt")
            payload["view"]["observation"].pop("sampled_at")
        self.assertEqual(payloads[0], payloads[1])

    def test_approval_stop_states_what_the_regression_proof_will_require(self):
        # A bug fix planned without an investigation: the proof falls back to the plan's test:/guard:
        # criteria, and the approval stop names them with what each test must show.
        plan = body(task_kind="bugfix")
        plan["acceptance_criteria"] += [
            {
                "id": "C2",
                "criterion": "Greets Ada",
                "verification_method": "test: test_c2_greets_ada",
                "human_review": False,
            },
            {
                "id": "C3",
                "criterion": "Still rejects an empty name",
                "verification_method": "guard: test_c3_empty",
                "human_review": False,
            },
        ]
        plan["milestones"][0]["acceptance_criteria"] += ["C2", "C3"]
        lifecycle.install_draft(self.state, plan, origin="test")
        self.assertEqual(2, self.invoke("--no-chat"))
        self.assertIn(
            "\n  - The runner also runs the test each of these criteria names: C2 (test:) must fail on the "
            "original code and pass with the fix; C3 (guard:) must pass with the change and on the original "
            "code.\n  - If the test for C3 cannot load on the original code",
            self.stdout,
        )
        # A design job: no test a criterion names is run as proof, and no part of the brief says otherwise.
        plan = body()
        plan["acceptance_criteria"][0]["verification_method"] = "test: test_c1_greets"
        self.state["workflow"] = {"kind": "design", "reason": "a design", "signals": [], "source": "model"}
        lifecycle.install_draft(self.state, plan, origin="test")
        self.assertEqual(2, self.invoke("--no-chat", "--details"))
        self.assertIn(
            "\nJob type: design (not a bug fix): no test named in a criterion is run as proof, so nothing "
            "shows that a check would fail without the change.\n",
            self.stdout,
        )
        self.assertIn("\n  - Design job: no test named in a criterion is run as proof", self.stdout)
        self.assertNotIn("proven by the runner", self.stdout)
        self.assertNotIn("The runner also runs", self.stdout)

    def test_brief_shows_a_structured_field_as_lines_not_json(self):
        task = {
            "objective": "Build the greeting",
            "affected_paths": ["greet.py", "test_greeting.py"],
            "kind": "implement",
            "milestone_id": "M1",
            "requirements": [],
            "acceptance_criteria": ["C1"],
            "validation_plan": ["python3 -m unittest"],
        }
        state = {
            "status": "AWAITING_GOAL_APPROVAL",
            "phase": "AWAITING_GOAL_APPROVAL",
            "goal_contract": {"revision": 2, "approval_status": "draft", "body": {"initial_task": task}},
        }
        shown = lifecycle.render(state)
        self.assertIn(
            "Initial task:\n  Objective: Build the greeting\n  Affected paths:\n    - greet.py\n"
            "    - test_greeting.py\n  Kind: implement\n  Milestone id: M1\n  Requirements: (none)\n"
            "  Acceptance criteria:\n    - C1\n  Validation plan:\n    - python3 -m unittest\n",
            shown,
        )
        self.assertNotIn("{", shown)
        self.assertIn("Verification obligations (declarations, not execution proof):", shown)
        self.assertIn("Collected test ids:\n        (unmeasured)", shown)
        self.assertIn("Execution inventory complete:\n    no", shown)
        self.assertIn("global runtimes execute fresh", shown)

    def test_cli_can_approve_reviewed_goal_after_unapproved_resume_pause(self):
        self.draft()
        self.invoke("--show-goal")
        selected = g.token(self.state["goal_contract"])
        self.state.update(status="PAUSED_GOAL_UNAPPROVED", phase="PAUSED_OR_BLOCKED")
        self.assertEqual(0, self.invoke("--approve-goal", selected))
        self.assertTrue(g.approved(self.state))
        self.assertEqual("READY_TO_EXECUTE", self.state["phase"])

    def test_paused_goal_approval_rejects_unreconciled_work_and_stale_tokens(self):
        for field in ("active_stage", "uncertain_artifacts", "pending_report_repair"):
            with self.subTest(field=field):
                self.draft()
                lifecycle.human.evaluate(self.state)
                lifecycle.present(self.state)
                selected = g.token(self.state["goal_contract"])
                self.state.update(status="PAUSED_GOAL_UNAPPROVED", **{field: {"pending": True}})
                with self.assertRaises(ValueError):
                    lifecycle.approve(self.state, selected)
                self.state.pop(field)
        self.draft()
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        self.state.update(status="PAUSED_GOAL_UNAPPROVED")
        with self.assertRaises(ValueError):
            lifecycle.approve(self.state, "stale-token")

    def test_runner_guard_rejects_unapproved_stage_before_subprocess(self):
        self.draft()
        lifecycle.human.evaluate(self.state)
        self.state.update(next_stage="builder", status="RUNNING", phase="EXECUTING")
        self.assertEqual(2, self.invoke("--resume-paused"))
        # The guard's PAUSED_GOAL_UNAPPROVED pause is reconciled at the writer boundary
        # into a published request to approve the exact draft; nothing was launched.
        self.assertEqual("Current goal revision has no valid explicit approval", self.state["stop_reason"])
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        self.assertEqual("goal_approval", lifecycle.human.current(self.state)["scope"])
        self.assertFalse(g.approved(self.state))
        self.assertFalse([row for row in self.state["stages"] if row.get("stage") == "builder"])

    def test_user_cannot_combine_answer_and_approval(self):
        self.draft(questions=True)
        with self.assertRaises(SystemExit):
            self.invoke("--answer", "Q1=CLI", "--approve-goal", "anything")

    def test_qualified_python_proof_cannot_be_installed_as_a_new_draft(self):
        for method in (
            "test: tests.test_health.HealthTests.test_health",
            "test: `tests.test_health.HealthTests.test_health`",
        ):
            with self.subTest(method=method):
                plan = body()
                plan["acceptance_criteria"][0]["verification_method"] = method
                before = copy.deepcopy(self.state)
                with self.assertRaisesRegex(ValueError, "Unsupported qualified Python proof selector: C1"):
                    lifecycle.install_draft(self.state, plan, origin="finalize_plan")
                self.assertEqual(before, self.state)

    def test_cli_approval_refuses_a_saved_qualified_proof_without_rewriting_or_approving_it(self):
        initial = copy.deepcopy(self.state)
        for method in (
            "guard: tests.test_seed.SeedTests.test_seed_health",
            "guard: `tests.test_seed.SeedTests.test_seed_health` (python3 -m unittest)",
        ):
            with self.subTest(method=method):
                self.state = copy.deepcopy(initial)
                plan = body()
                plan["acceptance_criteria"][0]["verification_method"] = method
                # A saved draft from before the new lint, as in the live failure.
                with patch.object(proof_declarations, "validate", return_value=None):
                    lifecycle.install_draft(self.state, plan, origin="finalize_plan")
                self.assertEqual(0, self.invoke("--show-goal"))
                original = copy.deepcopy(self.state["goal_contract"])
                selected = g.token(self.state["goal_contract"])
                self.assertEqual(2, self.invoke("--approve-goal", selected))
                self.assertIn("Unsupported qualified Python proof selector: C1", self.stderr)
                self.assertEqual(original, self.state["goal_contract"])
                self.assertFalse(g.approved(self.state))

    def test_new_brief_requires_flow_approach_and_milestones_covering_criteria(self):
        for field in g.BRIEF_FIELDS:
            draft = body()
            draft[field] = []
            with self.subTest(field=field), self.assertRaises(ValueError):
                lifecycle.install_draft(self.state, draft, origin="test")
        draft = body()
        draft["milestones"][0]["acceptance_criteria"] = ["invented"]
        with self.assertRaises(ValueError):
            lifecycle.install_draft(self.state, draft, origin="test")
        draft = body()
        draft["acceptance_criteria"].append({**draft["acceptance_criteria"][0], "id": "C2"})
        with self.assertRaises(ValueError):
            lifecycle.install_draft(self.state, draft, origin="test")

    def test_plan_review_labels_baseline_by_recorded_evidence(self):
        import autocode_current_behavior as current_behavior
        import autocode_run_view as run_view

        self.draft()
        contract = self.state["goal_contract"]
        claim = "The full suite passes after collect-only."
        contract["body"]["acceptance_criteria"][0]["current_behavior"] = claim
        contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
        self.state.update(status="AWAITING_GOAL_APPROVAL", phase="AWAITING_GOAL_APPROVAL")
        self.state["displayed_goal"] = g.token(contract)
        with patch.object(current_behavior, "evidence", return_value={"text": "A different observation"}):
            shown = run_view.view(self.state)["displayed_plan"]["review_markdown"]
        self.assertIn("Reported current behavior (not independently verified):", shown)
        with patch.object(current_behavior, "evidence", return_value={"text": claim}):
            shown = run_view.view(self.state)["displayed_plan"]["review_markdown"]
        self.assertIn(
            "Investigator-reported current behavior (probe recorded, claim not independently verified):", shown
        )

    def test_existing_v3_brief_can_be_approved_without_rewriting_its_contract(self):
        self.draft()
        contract = self.state["goal_contract"]
        for field in g.BRIEF_FIELDS:
            del contract["body"][field]
        contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
        original = copy.deepcopy(contract["body"])
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, g.token(contract))
        self.assertTrue(g.approved(self.state))
        self.assertEqual(original, contract["body"])
        # The public approval projection stays additive for that sealed legacy body (#2434):
        # its original fields keep their unconditional shape and the newer completion-order
        # fields stay absent, so the legacy plan remains showable and approvable as it is.
        import autocode_client_actions as client_actions
        import autocode_run_view as run_view

        state = self.state
        state.update(status="AWAITING_GOAL_APPROVAL", phase="AWAITING_GOAL_APPROVAL")
        state["displayed_goal"] = g.token(contract)
        displayed = run_view.view(state)["displayed_plan"]
        self.assertEqual(
            {
                "revision": contract["revision"],
                "hash": contract["hash"],
                "token": g.token(contract),
                "acceptance_criteria": contract["body"]["acceptance_criteria"],
                "constraints": contract["body"]["constraints"],
                "permission_boundaries": contract["body"]["permission_boundaries"],
                "git_delivery": contract["body"].get("git_delivery"),
                "scope_exclusions": contract["body"].get("scope_exclusions"),
            },
            {
                key: value
                for key, value in displayed.items()
                if key not in ("review_markdown", "review_summary_markdown")
            },
        )
        self.assertIsInstance(displayed["review_markdown"], str)
        self.assertIn(original["intended_outcome"], displayed["review_markdown"])
        self.assertIn(original["required_behaviors"][0], displayed["review_markdown"])
        self.assertEqual(
            displayed,
            client_actions.plan_for_approval(
                {"displayed_plan": displayed, "needs": {"kind": "approve_plan", "token": g.token(contract)}}
            ),
        )

    def test_completed_legacy_discovery_recovers_using_its_saved_schema(self):
        draft = body()
        for field in g.BRIEF_FIELDS:
            del draft[field]
        schema = self.run / "old-discovery-schema.json"
        s.atomic_json(schema, g.obj({"contract": g.LEGACY_BODY_SCHEMA, "summary": g.STRING}))
        result = {"contract": draft, "summary": "Previously completed interview"}
        runner.apply_result(
            self.state,
            "draft_plan",
            result,
            {"schema": str(schema), "output": "saved-discovery"},
            self.root,
            self.run,
        )
        self.assertEqual(draft, self.state["goal_contract"]["body"])
        # The draft is queued; the runner's writer boundary publishes the approval request.
        self.assertEqual("RESOLVER_PENDING", self.state["status"])
        lifecycle.human.evaluate(self.state)
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        self.assertFalse(g.approved(self.state))

    def test_brief_feedback_is_saved_as_input_and_requires_a_new_approval(self):
        self.draft()
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        old = g.token(self.state["goal_contract"])
        self.assertEqual(0, self.invoke("--feedback", "Keep Unicode names in the first milestone"))
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.assertFalse(g.approved(self.state))
        with self.assertRaises(ValueError):
            lifecycle.approve(self.state, old)
        prompt, _ = stage_context.context_packet(self.state, "draft_plan", self.run / "state.json")
        self.assertIn("Keep Unicode names", prompt)
        event = self.state["brief_feedback"][0]
        draft = body()
        draft["accepted_assumptions"].append(
            {"text": event["text"], "basis": "user_feedback", "answer_id": event["id"]}
        )
        lifecycle.install_draft(self.state, draft, origin="draft_plan")
        lifecycle.human.evaluate(self.state)
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        self.assertNotEqual(old, g.token(self.state["goal_contract"]))

    def test_empty_feedback_and_combined_feedback_approval_are_rejected(self):
        self.draft()
        before = copy.deepcopy(self.state)
        self.assertEqual(2, self.invoke("--feedback", "  "))
        self.assertEqual(before, self.state)
        with self.assertRaises(SystemExit):
            self.invoke("--feedback", "Change scope", "--approve-goal", "anything")

    def test_chat_feedback_keeps_case_and_does_not_authorize_build(self):
        self.draft()
        with patch("builtins.input", return_value="Keep Unicode Support"), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(runner.chat_checkpoint(self.state))
        self.assertEqual("Keep Unicode Support", self.state["brief_feedback"][0]["text"])
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.assertFalse(g.approved(self.state))

    def test_chat_approval_shows_the_decision_first_and_the_full_brief_on_details(self):
        # Issue #2535: the chat's approval question follows the short approval screen; /details prints
        # the full brief and asks again, and approval still binds to the plan shown.
        self.draft()
        self.state["contract_history"] = [copy.deepcopy(self.state["goal_contract"])]
        self.state["contract_history"][0]["body"]["intended_outcome"] = "An earlier outcome"
        out = io.StringIO()
        with patch("builtins.input", side_effect=["/details", "y"]), contextlib.redirect_stdout(out):
            self.assertTrue(runner.chat_checkpoint(self.state))
        shown = out.getvalue()
        details = shown.index("\nBuild brief r")
        self.assertIn("Before you approve r", shown[:details])
        self.assertNotIn("Contract delta:", shown[:details])
        self.assertNotIn("Approval token:", shown[:details])
        self.assertIn("Contract delta:", shown[details:])
        self.assertTrue(g.approved(self.state))

    def test_chat_interruption_preserves_prior_answers_and_never_approves(self):
        draft = body(questions=True)
        draft["open_blocking_questions"].append({**draft["open_blocking_questions"][0], "id": "Q2"})
        lifecycle.install_draft(self.state, draft, origin="test")
        with patch("builtins.input", side_effect=["CLI", KeyboardInterrupt]), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(runner.chat_checkpoint(self.state))
        self.assertEqual("CLI", self.state["answers"]["Q1"]["text"])
        self.assertEqual(["Q2"], [q["id"] for q in self.state["pending_questions"]])
        self.assertFalse(g.approved(self.state))

    def test_chat_answers_do_not_bypass_pause_after_stage(self):
        calls = []

        def interview(**kwargs):
            calls.append(kwargs["state"]["next_stage"])
            return {"contract": body(questions=True), "summary": "Confirm the interface"}, {
                "output": str(self.run / "draft.json"),
                "duration_seconds": 0.01,
            }

        with patch("builtins.input", return_value="CLI"):
            self.assertEqual(2, self.invoke("--chat", "--pause-after-stage", role=interview))
        self.assertEqual(["draft_plan"], calls)
        self.assertEqual("PAUSED_REQUESTED", self.state["status"])
        self.assertEqual("CLI", self.state["answers"]["Q1"]["text"])
        self.assertFalse(g.approved(self.state))

    def test_chat_human_review_returns_to_astra_instead_of_spinning(self):
        self.approve(human=True)
        self.validation()
        runner.apply_result(
            self.state, "review_completion", self.decision("COMPLETE"), {"output": "review"}, self.root, self.run
        )
        with patch("builtins.input", return_value="yes"), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(runner.chat_checkpoint(self.state))
        self.assertEqual("review_completion", self.state["next_stage"])
        self.assertEqual([], g.missing_human_reviews(self.state))
        self.assertNotEqual("COMPLETE", self.state["phase"])

    def test_artifact_approval_closes_its_question_and_is_idempotent(self):
        self.approve(human=True)
        current = self.validation()
        request = {
            "kind": "human_review",
            "criteria": ["C1"],
            "decision_needed": "Review C1 on the current artifact.",
            "impact": "C1 needs human acceptance",
            "options": ["Approve", "Reject"],
            "proposed_delta": "",
        }
        lifecycle.wait_for_user(self.state, request)
        lifecycle.human.evaluate(self.state)
        question = copy.deepcopy(self.state["pending_questions"][0])
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        self.assertEqual(["C1"], question["review_criteria"])
        self.assertEqual(selected, question["review_token"])
        g.approve_review(self.state, "C1", selected, current)
        self.assertEqual([], self.state["pending_questions"])
        self.assertNotIn("user_request", self.state)
        self.assertEqual("RUNNING", self.state["status"])
        saved = copy.deepcopy(self.state)
        g.approve_review(self.state, "C1", selected, current)
        self.assertEqual(saved, self.state)
        with self.assertRaises(ValueError):
            g.answer(self.state, question["id"], "Approve again")
        self.assertEqual(saved, self.state)

    def legacy_review_fixture(self, saved_by_runner=False):
        self.approve(human=True)
        if saved_by_runner:
            # The CLI answers a request the runner published: let the runner save this
            # run once (run directory and settings) before AutoResolver publishes it.
            self.state.update(status="PAUSED_FIXTURE", phase="PAUSED_OR_BLOCKED")
            self.assertEqual(2, self.invoke())
            self.state.update(status="RUNNING", phase="READY_TO_EXECUTE")
        current = self.validation()
        original_id = "original-review"
        question = {
            "id": original_id,
            "question": "Record the required C1 decision: accept or reject the result.",
            "options": ["Accept C1: record acceptance.", "Reject C1: request correction."],
        }
        original = {
            "kind": "permission_answer",
            "actor": "user_cli",
            "at": "2026-09-23T10:00:00Z",
            "question_id": original_id,
            "question": question,
            "contract_token": g.token(self.state["goal_contract"]),
            "text": "Accept C1. I reviewed the result.",
        }
        carry = {
            "kind": "permission_answer",
            "actor": "user_cli",
            "at": "2026-09-24T10:00:00Z",
            "question_id": "carry-review",
            "contract_token": g.token(self.state["goal_contract"]),
            "text": "Preserve the existing C1 acceptance; do not request another human visual approval.",
        }
        self.state.setdefault("user_events", []).extend([original, carry])
        self.state.setdefault("answers", {}).update({original_id: original, "carry-review": carry})
        request = {
            "kind": "blocker",
            "decision_needed": "Reconcile existing C1 acceptance with the runner gate.",
            "proposed_delta": "No contract, criterion, source or permission change.",
        }
        # The saved reconciliation blocker reaches the user only after AutoResolver's
        # read-only diagnosis could not resolve it internally; it then publishes it.
        diagnosis = self.run / "resolver-diagnosis.json"
        s.atomic_json(diagnosis, {"diagnosis": "Only the user's saved acceptance can be reconciled"})
        self.state["stages"].append({"stage": "resolve", "output": str(diagnosis), "exit_code": 0, "changed_files": []})
        lifecycle.human.queue(
            self.state,
            "blocker",
            {"stage": "resolve", "output": str(diagnosis)},
            request=request,
            questions=[{"id": "runner-reconcile", "question": request["decision_needed"]}],
            evidence={"diagnosis": "Only the user's saved acceptance can be reconciled", "output": str(diagnosis)},
            next_stage="review_completion",
        )
        self.assertEqual("escalate", lifecycle.human.evaluate(self.state))
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        lifecycle.present(self.state)
        return current, original_id

    def test_legacy_review_reconciliation_preserves_the_original_user_event(self):
        current, original_id = self.legacy_review_fixture()
        old_user_events = [event for event in self.state["user_events"] if event.get("actor") == "user_cli"]
        g.reconcile_legacy_review(self.state, "C1", original_id, g.review_token(self.state), current)
        self.assertEqual([], g.missing_human_reviews(self.state))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual([], self.state["pending_questions"])
        self.assertNotIn("user_request", self.state)
        self.assertEqual(
            old_user_events, [event for event in self.state["user_events"] if event.get("actor") == "user_cli"]
        )
        self.assertEqual("review_reconciliation", self.state["human_reviews"]["C1"]["kind"])
        self.assertEqual("runner", self.state["human_reviews"]["C1"]["actor"])
        self.assertFalse(g.missing_human_reviews(self.state))
        self.state["validation"]["source_revision"] = "changed"
        self.assertEqual(["C1"], g.missing_human_reviews(self.state))

    def test_legacy_review_reconciliation_rejects_forged_or_missing_provenance(self):
        current, original_id = self.legacy_review_fixture()
        for change in (
            lambda state: state["user_events"].remove(state["answers"][original_id]),
            lambda state: state["answers"][original_id].update(text="Reject C1."),
            lambda state: state["answers"].pop("carry-review"),
            lambda state: state["validation"].update(verdict="FAIL"),
        ):
            candidate = copy.deepcopy(self.state)
            change(candidate)
            with self.assertRaises(ValueError):
                g.reconcile_legacy_review(candidate, "C1", original_id, g.review_token(candidate), current)
            self.assertNotIn("C1", candidate.get("human_reviews", {}))

    def test_cli_legacy_review_reconciliation_saves_without_launching_a_provider(self):
        current, original_id = self.legacy_review_fixture(saved_by_runner=True)
        token = g.review_token(self.state)
        with patch.object(s, "snapshot", return_value=current):
            self.assertEqual(0, self.invoke("--reconcile-review", f"C1={original_id}", "--review-token", token))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual([], g.missing_human_reviews(self.state))

    def test_sql_shaped_legacy_permission_question_closes_on_artifact_approval(self):
        self.approve(human=True)
        current = self.validation()
        request = {
            "kind": "permission",
            "decision_needed": "Approve or reject C1 based on the current M5V evidence.",
            "impact": "M5V cannot advance without human review.",
            "options": ["Approve C1", "Reject C1"],
            "proposed_delta": "",
        }
        lifecycle.wait_for_user(self.state, request)
        # This is how the SQL question was saved before review bindings existed.
        question = self.state[lifecycle.human.PRIVATE]["questions"][0]
        question.pop("review_criteria")
        question.pop("review_token")
        self.assertEqual("escalate", lifecycle.human.evaluate(self.state))
        question = self.state["pending_questions"][0]
        self.assertNotIn("review_token", question)
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        g.approve_review(self.state, "C1", selected, current)
        self.assertEqual([], self.state["pending_questions"])
        self.assertEqual("RUNNING", self.state["status"])
        with self.assertRaises(ValueError):
            g.answer(self.state, question["id"], "Approve C1")
        self.assertTrue(g.approved(self.state))

    def test_review_approval_keeps_unrelated_question_and_rejects_stale_token(self):
        self.approve(human=True)
        current = self.validation()
        request = {
            "kind": "human_review",
            "criteria": ["C1"],
            "decision_needed": "Review C1 on the current artifact.",
            "impact": "C1 needs human acceptance",
            "options": ["Approve", "Reject"],
            "proposed_delta": "",
        }
        lifecycle.wait_for_user(self.state, request)
        unrelated = {
            "id": "other",
            "question": "Choose a project name",
            "why": "Needed later",
            "options": [],
            "proposed_default": "",
        }
        # A run publishes one request at a time; the unrelated question travels in the
        # same queued request, so publication shows both questions together.
        self.state[lifecycle.human.PRIVATE]["questions"].append(unrelated)
        self.assertEqual("escalate", lifecycle.human.evaluate(self.state))
        self.assertEqual(2, len(self.state["pending_questions"]))
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        with self.assertRaises(ValueError):
            g.approve_review(self.state, "C1", "stale", current)
        self.assertEqual(2, len(self.state["pending_questions"]))
        g.approve_review(self.state, "C1", selected, current)
        self.assertEqual([unrelated], self.state["pending_questions"])
        self.assertEqual("WAITING_FOR_USER", self.state["status"])

    def test_one_of_two_review_approvals_closes_question_but_keeps_review_request(self):
        draft = body(human=True)
        draft["acceptance_criteria"].append(
            {
                "id": "C2",
                "criterion": "Review a second flow",
                "verification_method": "Inspect the saved flow",
                "human_review": True,
            }
        )
        draft["milestones"][0]["acceptance_criteria"].append("C2")
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        current = self.validation()
        lifecycle.wait_for_user(
            self.state,
            {
                "kind": "human_review",
                "criteria": ["C1", "C2"],
                "decision_needed": "Review both criteria.",
                "impact": "Both need human acceptance",
                "options": ["Approve", "Reject"],
                "proposed_delta": "",
            },
        )
        lifecycle.human.evaluate(self.state)
        question_id = self.state["pending_questions"][0]["id"]
        lifecycle.present(self.state)
        g.approve_review(self.state, "C1", g.review_token(self.state), current)
        self.assertEqual([], self.state["pending_questions"])
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertEqual(["C1", "C2"], self.state["user_request"]["criteria"])
        with self.assertRaises(ValueError):
            g.answer(self.state, question_id, "Approve both")

    def test_review_cli_retry_after_restart_keeps_approval_and_goal(self):
        # Keep CLI registry writes out of the source snapshot under review.
        with tempfile.TemporaryDirectory() as registry_home, patch.dict(os.environ, {"AUTOCODE_HOME": registry_home}):
            self.approve(human=True)
            self.validation()
            lifecycle.wait_for_user(
                self.state,
                {
                    "kind": "human_review",
                    "criteria": ["C1"],
                    "decision_needed": "Review C1 on the current artifact.",
                    "impact": "Approval required",
                    "options": ["Approve", "Reject"],
                    "proposed_delta": "",
                },
            )
            lifecycle.human.evaluate(self.state)
            lifecycle.present(self.state)
            selected = g.review_token(self.state)
            question_id = self.state["pending_questions"][0]["id"]
            self.assertEqual(0, self.invoke("--approve-review", "C1", "--review-token", selected))
            first = copy.deepcopy(self.state)
            self.assertEqual([], first["pending_questions"])
            self.assertEqual(0, self.invoke("--approve-review", "C1", "--review-token", selected))
            self.assertEqual(first["user_events"], self.state["user_events"])
            self.assertEqual(2, self.invoke("--answer", question_id + "=Approve"))
            self.assertEqual(first["goal_contract"], self.state["goal_contract"])
            self.assertEqual("RUNNING", self.state["status"])

    def test_review_rejection_cli_saves_bound_feedback_and_requires_fresh_approval(self):
        self.approve(human=True)
        self.validation()
        self.publish_review()
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        note = "The empty-name error is unclear; explain the expected input."
        self.assertEqual(
            0,
            self.invoke("--reject-review", "C1", "--review-token", selected, "--review-note", note, "--json"),
            self.stderr,
        )
        result = json.loads(self.stdout)["result"]
        self.assertEqual((0, True, None), (result["exit_code"], result["saved"], result["error"]))
        receipt = self.state["brief_feedback"][-1]
        self.assertEqual(note, receipt["text"])
        self.assertEqual({"criterion": "C1", "token": selected}, receipt["review_rejection"])
        self.assertIn(receipt, self.state["user_events"])
        self.assertEqual(receipt, s.read(self.run / "state.json")["brief_feedback"][-1])
        self.assertFalse(g.approved(self.state))
        self.assertNotIn("validation", self.state)
        self.assertTrue(self.state["validation_archive"])
        self.assertFalse(self.state.get("human_reviews"))
        self.assertFalse(self.state.get("user_request"))
        self.assertFalse(self.state.get("pending_questions"))
        self.assertEqual("DISCOVERING", self.state["phase"])
        self.assertIn(self.state["next_stage"], ("requirements", "requirements_gather", "draft_plan"))
        # An approval against the rejected artifact cannot turn this correction
        # into permission to build, even after loading the saved run again.
        self.assertEqual(2, self.invoke("--approve-review", "C1", "--review-token", selected))
        self.assertFalse(g.approved(self.state))

    def test_review_rejection_cli_refuses_stale_token_or_changed_artifact(self):
        self.approve(human=True)
        self.validation()
        self.publish_review()
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        original = copy.deepcopy(self.state)
        source = self.root / "greet.py"
        source_text = source.read_text()
        for change in ("token", "source", "criterion"):
            with self.subTest(change=change):
                self.state = copy.deepcopy(original)
                source.write_text(source_text + ("\n# changed artifact\n" if change == "source" else ""))
                self.assertEqual(
                    2,
                    self.invoke(
                        "--reject-review",
                        "unknown" if change == "criterion" else "C1",
                        "--review-token",
                        "stale" if change == "token" else selected,
                        "--review-note",
                        "Fix the error message",
                    ),
                )
                self.assertFalse(self.state.get("brief_feedback"))
                self.assertEqual(original["goal_contract"], self.state["goal_contract"])
        source.write_text(source_text)

    def test_review_rejection_refuses_changed_evidence_without_mutation(self):
        self.approve(human=True)
        current = self.validation()
        self.publish_review()
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        original = copy.deepcopy(self.state)
        with (self.run / "sol.jsonl").open("a") as evidence:
            evidence.write("\nchanged evidence\n")
        with self.assertRaisesRegex(ValueError, "current validated artifact"):
            review_rejection.reject(self.state, "C1", selected, current, "Explain the error")
        self.assertEqual(original, self.state)

    def test_review_rejection_cli_refuses_accepted_criterion(self):
        draft = body(human=True)
        draft["acceptance_criteria"].append(
            {
                "id": "C2",
                "criterion": "Review the error output",
                "verification_method": "Inspect errors",
                "human_review": True,
            }
        )
        draft["milestones"][0]["acceptance_criteria"].append("C2")
        lifecycle.install_draft(self.state, draft, origin="test")
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state)
        lifecycle.approve(self.state, self.state["displayed_goal"])
        self.validation()
        self.publish_review(("C1", "C2"))
        lifecycle.present(self.state)
        selected = g.review_token(self.state)
        self.assertEqual(0, self.invoke("--approve-review", "C1", "--review-token", selected))
        self.assertEqual(
            2, self.invoke("--reject-review", "C1", "--review-token", selected, "--review-note", "Change C1")
        )
        self.assertFalse(self.state.get("brief_feedback"))
        self.assertTrue(g.approved(self.state))
        self.assertTrue(g.review_binding_valid(self.state, "C1", selected))

    def test_human_review_not_requested_before_passing_automated_evidence(self):
        self.approve(human=True)
        before = copy.deepcopy(self.state)
        with self.assertRaises(s.Paused):
            runner.apply_result(self.state, "review_completion", self.decision("COMPLETE"), {}, self.root, self.run)
        self.assertEqual(before, self.state)

    def test_bounded_task_and_reports_reach_each_role_with_identical_brief(self):
        self.approve()
        runner.apply_result(self.state, "plan_task", self.decision(), {"output": "plan"}, self.root, self.run)
        assigned = self.state["current_task"]
        self.state["implementation"] = {
            "commands_run": ["python greet.py Ada"],
            "results": ["Hello, Ada"],
            "addressed_requirements": assigned["requirements"],
            "recommended_checks": ["Invalid input"],
        }
        self.validation()
        for stage in ("builder", "tester", "review_completion"):
            prompt, _ = stage_context.context_packet(self.state, stage, self.run / "state.json")
            data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
            self.assertEqual(self.state["goal_contract"], data["goal_contract"])
            self.assertEqual(assigned, data["current_task"])
            self.assertEqual(s.snapshot(self.root)["revision"], data["source_revision"])
            if stage != "builder":
                self.assertEqual(self.state["implementation"], data["implementation"])
            if stage == "review_completion":
                # The runner's replay bookkeeping is kept whole in the context artifact (autocode_replay_detail);
                # put back, the reviewer was shown the validation exactly as recorded.
                shown = data["validation"]
                if replay_detail.MARKER in shown.get("check_replay", {}):
                    saved = json.loads(Path(data["context_artifact"]["path"]).read_text())[replay_detail.FIELD]
                    shown = {**shown, "check_replay": restore_replay(data, saved)}
                self.assertEqual(self.state["validation"], shown)

    def test_unknown_task_milestone_or_criterion_is_rejected_transactionally(self):
        self.approve()
        for field, value in (("milestone_id", "M999"), ("acceptance_criteria", ["C999"]), ("requirements", [])):
            decision = self.decision()
            decision["next_task"][field] = value
            before = copy.deepcopy(self.state)
            with self.subTest(field=field), self.assertRaises(ValueError):
                runner.apply_result(self.state, "plan_task", decision, {}, self.root, self.run)
            self.assertEqual(before, self.state)

    def test_rework_dispatches_correction_and_records_the_decision(self):
        self.approve()
        runner.apply_result(self.state, "plan_task", self.decision(), {"output": "plan"}, self.root, self.run)
        previous = self.state["current_task"]["id"]
        self.validation()
        self.state["validation"]["verdict"] = "FAIL"
        self.state["validation"]["criterion_results"][0]["status"] = "FAIL"
        correction = self.decision("REWORK")
        correction["next_objective"] = "Reject empty names"
        report = self.run / "correction.json"
        report.write_text(json.dumps(correction))
        record = {"output": str(report), "source_revision": s.snapshot(self.root)["revision"]}
        runner.apply_result(self.state, "review_completion", correction, record, self.root, self.run)
        self.assertEqual("resolve", self.state["next_stage"])
        self.assertEqual(previous, self.state["current_task"]["id"])
        correction["diagnosis"] = "The empty-name path does not reject invalid input"
        runner.apply_result(self.state, "resolve", correction, record, self.root, self.run)
        self.assertEqual("builder", self.state["next_stage"])
        self.assertNotEqual(previous, self.state["current_task"]["id"])
        self.assertEqual("Reject empty names", self.state["current_task"]["objective"])
        self.assertEqual("REWORK", self.state["last_decision"]["report"]["status"])
        self.assertEqual(previous, self.state["task_archive"][0]["id"])
        with self.assertRaisesRegex(s.Paused, "another implementation task"):
            g.execution_guard(self.state, {**envelope(self.state), "task_id": previous})

    def test_astra_rework_survives_passing_sol_evidence(self):
        self.approve()
        runner.apply_result(self.state, "plan_task", self.decision(), {"output": "plan"}, self.root, self.run)
        self.validation()
        correction = self.decision("REWORK")
        correction["acceptance_criteria"][0]["status"] = "unverified"
        correction["next_objective"] = "Fix the visual gap found by the Plan Reviewer"
        report = self.run / "visual-gap-review.json"
        report.write_text(json.dumps(correction))
        record = {"output": str(report), "source_revision": s.snapshot(self.root)["revision"]}
        runner.apply_result(self.state, "review_completion", correction, record, self.root, self.run)
        self.assertEqual("resolve", self.state["next_stage"])
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("unverified", self.state["acceptance_criteria"][0]["status"])

    def test_continue_does_not_invent_verified_astra_criteria(self):
        self.approve()
        runner.apply_result(self.state, "plan_task", self.decision(), {"output": "plan"}, self.root, self.run)
        self.validation()
        decision = self.decision()
        decision["acceptance_criteria"][0]["status"] = "unverified"
        runner.apply_result(self.state, "review_completion", decision, {"output": "review"}, self.root, self.run)
        self.assertEqual("builder", self.state["next_stage"])
        self.assertEqual("unverified", self.state["acceptance_criteria"][0]["status"])

    def test_continue_can_dispatch_revalidation_without_an_implementation(self):
        self.approve()
        decision = self.decision()
        decision["next_task"]["kind"] = "validate"
        runner.apply_result(self.state, "review_completion", decision, {"output": "validate"}, self.root, self.run)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual("validate", self.state["current_task"]["kind"])

    def test_completion_requires_final_end_to_end_evidence(self):
        self.approve()
        current = self.validation()
        for flow in (
            {},
            {"status": "NOT_VERIFIED", "summary": "Not checked", "evidence_refs": []},
            {"status": "PASS", "summary": "Claim only", "evidence_refs": []},
        ):
            self.state["validation"]["end_to_end_result"] = flow
            self.assertFalse(completion_gate.completion_ready(self.state, self.decision("COMPLETE"), current))

    def test_completion_names_pending_flow_when_local_criteria_all_pass(self):
        self.approve()
        current = self.validation()
        self.state["validation"]["end_to_end_result"] = {
            "status": "NOT_VERIFIED",
            "summary": "Local tax checks pass; the coordinator's later real-code joint proof has not run.",
            "evidence_refs": ["event:local-tax"],
            "pending_human_criteria": [],
        }
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("COMPLETE"), current))
        reason = completion_gate.rejection(self.state)
        self.assertIn("end_to_end_flow", reason)
        self.assertIn("NOT_VERIFIED", reason)
        self.assertIn("coordinator's later real-code joint proof has not run", reason)
        self.assertIn("revise the plan", reason)

    def test_end_to_end_evidence_cannot_cite_fabricated_events(self):
        self.approve()
        self.validation()
        value = copy.deepcopy(self.state["validation"])
        value["end_to_end_result"]["evidence_refs"] = ["event:invented"]
        before = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "missing executed event"):
            runner.apply_result(
                self.state, "tester", value, {"events": str(self.run / "sol.jsonl")}, self.root, self.run
            )
        self.assertEqual(before, self.state)

    def test_technical_flow_proof_cannot_cite_fabricated_events(self):
        self.approve()
        self.validation()
        value = copy.deepcopy(self.state["validation"])
        value["end_to_end_result"]["technical_result"] = {
            "status": "PASS",
            "summary": "Executed technical steps",
            "evidence_refs": ["event:invented"],
        }
        before = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "missing executed event"):
            runner.apply_result(
                self.state, "tester", value, {"events": str(self.run / "sol.jsonl")}, self.root, self.run
            )
        self.assertEqual(before, self.state)

    def test_passing_flow_cannot_hide_an_explicit_technical_gap(self):
        self.approve()
        self.validation()
        for flow_status, status in (("PASS", "FAIL"), ("PASS", "NOT_VERIFIED"), ("NOT_VERIFIED", "FAIL")):
            with self.subTest(flow_status=flow_status, status=status):
                value = copy.deepcopy(self.state["validation"])
                value["end_to_end_result"]["status"] = flow_status
                value["end_to_end_result"]["technical_result"] = {
                    "status": status,
                    "summary": "Installation unfinished",
                    "evidence_refs": ["event:check"],
                }
                with self.assertRaisesRegex(ValueError, "End-to-end result conflicts"):
                    runner.apply_result(
                        self.state, "tester", value, {"events": str(self.run / "sol.jsonl")}, self.root, self.run
                    )

    def test_technical_flow_evidence_is_pinned_and_changes_block_completion(self):
        self.approve()
        current = self.validation()
        artifact = self.run / "technical-flow.txt"
        artifact.write_text("Executed all technical flow steps")
        value = copy.deepcopy(self.state["validation"])
        value["end_to_end_result"]["technical_result"] = {
            "status": "PASS",
            "summary": "Executed technical steps",
            "evidence_refs": [str(artifact)],
        }
        record = {
            "events": str(self.run / "sol.jsonl"),
            "source_revision": current["revision"],
            "output": str(self.run / "sol.jsonl"),
        }
        runner.apply_result(self.state, "tester", value, record, self.root, self.run)
        self.assertTrue(completion_gate.completion_ready(self.state, self.decision("COMPLETE"), current))
        artifact.write_text("Changed technical-flow evidence")
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("COMPLETE"), current))

    def test_milestone_evidence_becomes_unverified_when_source_changes(self):
        self.approve()
        current = self.validation()
        self.assertEqual("PASS", g.milestone_status(self.state, current)[0]["status"])
        (self.root / "greet.py").write_text("changed after validation")
        self.assertEqual("NOT_VERIFIED", g.milestone_status(self.state, s.snapshot(self.root))[0]["status"])

    def test_completion_rejects_sol_report_from_another_task(self):
        self.approve()
        runner.apply_result(self.state, "plan_task", self.decision(), {"output": "plan"}, self.root, self.run)
        current = self.validation()
        self.assertTrue(completion_gate.completion_ready(self.state, self.decision("COMPLETE"), current))
        self.state["validation"]["task_id"] = "previous-task"
        self.assertFalse(completion_gate.completion_ready(self.state, self.decision("COMPLETE"), current))

    def _sealed_joint_plan(
        self,
        ordinal: int,
        *,
        brief: str | None = None,
        trace_payload: dict | None = None,
        preserve_source_log: bool = False,
        **overrides,
    ):
        import autocode_brief_obligations as brief_obligations
        import autocode_source_log as source_log

        default_brief = "`greet.py NAME` prints greetings as `Hello, NAME!` one per line and exits 0."
        brief = brief or default_brief
        if not preserve_source_log:
            self.state["task"] = brief
            self.state.pop("source_log", None)
            source_log.seed(self.state)
        self.state["settings"]["joint_planning"] = True
        self.state["settings"]["roles"].update(
            {
                "planner": {"model": "planner", "reasoning_effort": "high"},
                "plan_reviewer": {"model": "plan_reviewer", "reasoning_effort": "high"},
            }
        )
        self.state.setdefault("planning", {"plan_review_calls": 1, "reports": {}})
        declarations = brief_obligations.inventory(self.state)
        self.assertEqual(1, len(declarations))
        proposals = [
            {
                "declaration_id": declarations[0]["id"],
                "criterion_ids": ["C1"],
                "steps": [{"argv": ["python3", "greet.py", "Ada"]}],
                "observe_step": 0,
                "bindings": [{"placeholder": "NAME", "step": 0, "argument": 2}],
            }
        ]
        trace_payload = trace_payload or {"out_of_scope": [], "negation_waivers": []}
        events_path = self.run / f"plan-finalize-{ordinal:02d}.jsonl"
        output_path = self.run / f"plan-finalize-{ordinal:02d}.json"
        events_path.write_text('{"type":"turn.completed"}\n')
        first_sentence = default_brief
        plan_body = {
            **body(),
            "initial_task": {
                "objective": "Implement greeting format",
                "affected_paths": ["greet.py", "test_greeting.py"],
                "kind": "implement",
                "milestone_id": "M1",
                "requirements": ["Print `Hello, NAME!` one per line and exit 0"],
                "acceptance_criteria": ["C1"],
                "validation_plan": ["python3 -m unittest test_greeting"],
            },
            "acceptance_criteria": [
                {
                    "id": "C1",
                    "criterion": "`greet.py NAME` prints `Hello, NAME!` one per line and exits 0.",
                    "verification_method": "test: test_greeting.py::GreetingTests.test_ada",
                    "human_review": False,
                    "sources": [{"source_id": "task:0", "quote": first_sentence}],
                }
            ],
            **overrides,
        }
        report = {
            "contract": plan_body,
            "brief_observations": proposals,
            "source_trace": trace_payload,
            "decisions": [],
            "summary": f"Finalized {ordinal}",
        }
        output_path.write_text(json.dumps(report))
        record = {
            "stage": "finalize_plan",
            "events": str(events_path),
            "output": str(output_path),
            "source_revision": s.snapshot(self.root)["revision"],
        }
        self.state["stages"].append(record)
        self.state["planning"]["reports"]["finalize_plan"] = {
            "report": copy.deepcopy(report),
            "output": str(output_path),
        }
        reviewed = brief_obligations.reviewed_body(self.state, plan_body, proposals, record, trace=trace_payload)
        return reviewed, record

    def test_catalog_rediscovery_requires_a_new_exact_plan_approval(self):
        first_body, first_record = self._sealed_joint_plan(1)
        lifecycle.install_draft(self.state, first_body, origin="finalize_plan", record=first_record)
        self.state["planning"]["final_token"] = g.token(self.state["goal_contract"])
        lifecycle.human.evaluate(self.state)
        lifecycle.present(self.state, self.run)
        first_token = g.token(self.state["goal_contract"])
        lifecycle.approve(self.state, first_token)
        self.state["user_events"].append({"kind": "source_catalog_reconciled", "actor": "runner"})
        lifecycle.install_draft(self.state, copy.deepcopy(first_body), origin="revise_plan")
        second_body, second_record = self._sealed_joint_plan(2)
        lifecycle.install_draft(self.state, second_body, origin="finalize_plan", record=second_record)
        self.state["planning"]["final_token"] = g.token(self.state["goal_contract"])
        lifecycle.human.evaluate(self.state)
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        self.assertFalse(g.approved(self.state))
        self.assertNotEqual(first_token, g.token(self.state["goal_contract"]))

    def test_reviewed_plan_matching_approved_revision_except_review_provenance_retains_approval(self):
        import autocode_approval_provenance as approval_provenance
        import autocode_chat_history as chat_history
        import autocode_replay_view as replay_view
        import autocode_run_view as run_view

        first_body, first_record = self._sealed_joint_plan(1)
        lifecycle.install_draft(self.state, first_body, origin="finalize_plan", record=first_record)
        self.state["planning"]["final_token"] = g.token(self.state["goal_contract"])
        lifecycle.human.evaluate(self.state)
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        lifecycle.present(self.state, self.run)
        first_token = g.token(self.state["goal_contract"])
        lifecycle.approve(self.state, first_token)
        self.assertEqual("RUNNING", self.state["status"])

        # Simulate a runner-internal planning pass that re-enters finalize_plan with fresh reviewer
        # execution files, while keeping identical criteria, selectors, scope, and source_trace judgments.
        interim = copy.deepcopy(first_body)
        lifecycle.install_draft(self.state, interim, origin="revise_plan")
        self.assertEqual("finalize_plan", self.state["next_stage"])

        second_body, second_record = self._sealed_joint_plan(2)
        self.assertNotEqual(first_body["source_trace"]["review"], second_body["source_trace"]["review"])
        self.assertNotEqual(first_body["brief_acceptance"]["review"], second_body["brief_acceptance"]["review"])
        lifecycle.install_draft(self.state, second_body, origin="finalize_plan", record=second_record)
        self.state["planning"]["final_token"] = g.token(self.state["goal_contract"])
        lifecycle.human.evaluate(self.state)

        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("READY_TO_EXECUTE", self.state["phase"])
        self.assertTrue(g.approved(self.state))
        approval = self.state["goal_contract"]["approval_event"]
        self.assertEqual("workflow_policy", approval["actor"])
        self.assertEqual("retained_plan_approval", approval["source"])
        self.assertEqual(first_token, approval["retained_from_token"])

        status_schema = json.loads(
            (Path(__file__).resolve().parents[1] / "docs/schemas/status-view.schema.json").read_text()
        )
        projected = run_view.view(self.state, run_dir=self.run)
        self.assertEqual("retained_plan_approval", projected["approved_contract"]["approval_source"])
        self.assertEqual(g.token(self.state["goal_contract"]), projected["approved_contract"]["token"])
        self.invoke("--status", acknowledge_legacy=False)
        s.validate_schema(json.loads(self.stdout), status_schema)
        approvals = approval_provenance.view(self.state)
        self.assertEqual(["user_cli", "workflow_policy"], [row["actor"] for row in approvals])
        self.assertTrue(any("retaining the earlier approval" in line for line in approval_provenance.lines(self.state)))
        user_approval_messages = [
            msg
            for msg in chat_history.messages(self.state)
            if msg.get("role") == "user" and msg.get("text") == chat_history.APPROVED_PLAN
        ]
        self.assertEqual(1, len(user_approval_messages))

        # Replay records only the person's original manual approval, not a synthetic second person gate.
        bundle = replay_view.project(self.state, run_dir=self.run)
        self.assertIsNotNone(bundle)
        approve_actions = [row for row in bundle["actions"] if row["kind"] == "approve_plan"]
        self.assertEqual(1, len(approve_actions))

        # Tampering with the retained contract body or its source token revokes approval immediately.
        tampered = copy.deepcopy(self.state)
        tampered["goal_contract"]["body"]["constraints"].append("Added after approval")
        self.assertFalse(g.approved(tampered))
        forged_link = copy.deepcopy(self.state)
        forged_link["goal_contract"]["approval_event"]["retained_from_token"] = "r999:deadbeef"
        self.assertFalse(g.approved(forged_link))

    def test_reviewed_plan_changing_any_term_or_following_user_input_requires_fresh_approval(self):
        import autocode_source_log as source_log

        two_sentence_brief = (
            "`greet.py NAME` prints greetings as `Hello, NAME!` one per line and exits 0. Keep output deterministic."
        )
        for case in (
            "selector",
            "criterion",
            "exclusion",
            "milestone",
            "out_of_scope",
            "feedback",
            "source_moved",
            "absent_workspace",
        ):
            with self.subTest(case=case):
                self.setUp()
                first_kwargs = {}
                if case == "out_of_scope":
                    first_kwargs = {
                        "brief": two_sentence_brief,
                        "trace_payload": {
                            "out_of_scope": [
                                {
                                    "source_id": "task:0",
                                    "quote": "Keep output deterministic.",
                                    "reason": "covered by C1",
                                }
                            ],
                            "negation_waivers": [],
                        },
                    }
                first_body, first_record = self._sealed_joint_plan(1, **first_kwargs)
                lifecycle.install_draft(self.state, first_body, origin="finalize_plan", record=first_record)
                self.state["planning"]["final_token"] = g.token(self.state["goal_contract"])
                lifecycle.human.evaluate(self.state)
                lifecycle.present(self.state, self.run)
                lifecycle.approve(self.state, g.token(self.state["goal_contract"]))

                if case == "selector":
                    second_body, second_record = self._sealed_joint_plan(2)
                    second_body["acceptance_criteria"][0]["verification_method"] = (
                        "guard: test_greeting.py::GreetingTests.test_ada"
                    )
                elif case == "criterion":
                    base = body()
                    milestones = copy.deepcopy(base["milestones"])
                    milestones[0]["acceptance_criteria"] = ["C1", "C2"]
                    second_body, second_record = self._sealed_joint_plan(
                        2,
                        milestones=milestones,
                        initial_task={
                            "objective": "Implement greeting format",
                            "affected_paths": ["greet.py", "test_greeting.py"],
                            "kind": "implement",
                            "milestone_id": "M1",
                            "requirements": ["Print `Hello, NAME!` one per line and exit 0"],
                            "acceptance_criteria": ["C1", "C2"],
                            "validation_plan": ["python3 -m unittest test_greeting"],
                        },
                        acceptance_criteria=[
                            {
                                "id": "C1",
                                "criterion": "`greet.py NAME` prints `Hello, NAME!` one per line and exits 0.",
                                "verification_method": "test: test_greeting.py::GreetingTests.test_ada",
                                "human_review": False,
                                "sources": [{"source_id": "task:0", "quote": self.state["task"]}],
                            },
                            {
                                "id": "C2",
                                "criterion": "`greet.py NAME` exits with status 0 after greeting.",
                                "verification_method": "test: test_greeting.py::GreetingTests.test_exit_status",
                                "human_review": False,
                                "sources": [{"source_id": "task:0", "quote": self.state["task"]}],
                            },
                        ],
                    )
                elif case == "exclusion":
                    second_body, second_record = self._sealed_joint_plan(
                        2, scope_exclusions=[*body()["scope_exclusions"], "No batch mode"]
                    )
                elif case == "milestone":
                    milestones = copy.deepcopy(body()["milestones"])
                    milestones[0]["objective"] = "Deliver updated greeting format"
                    second_body, second_record = self._sealed_joint_plan(2, milestones=milestones)
                elif case == "out_of_scope":
                    second_body, second_record = self._sealed_joint_plan(
                        2,
                        brief=two_sentence_brief,
                        trace_payload={
                            "out_of_scope": [
                                {
                                    "source_id": "task:0",
                                    "quote": "Keep output deterministic.",
                                    "reason": "deferred to follow-up",
                                }
                            ],
                            "negation_waivers": [],
                        },
                    )
                elif case == "feedback":
                    source_log.save_feedback(
                        self.state,
                        {
                            "kind": "brief_feedback",
                            "id": "fb-1",
                            "actor": "user_cli",
                            "at": s.now(),
                            "text": "Keep empty input handling simple.",
                        },
                    )
                    second_body, second_record = self._sealed_joint_plan(
                        2,
                        preserve_source_log=True,
                        trace_payload={
                            "out_of_scope": [
                                {
                                    "source_id": "feedback:fb-1",
                                    "quote": "Keep empty input handling simple.",
                                    "reason": "covered by existing behavior",
                                }
                            ],
                            "negation_waivers": [],
                        },
                    )
                elif case == "source_moved":
                    second_body, second_record = self._sealed_joint_plan(2)
                    (self.root / "greet.py").write_text("print('changed')\n")
                elif case == "absent_workspace":
                    second_body, second_record = self._sealed_joint_plan(2)
                    self.state["workspace"] = str(self.root / "missing-workspace")

                if case == "absent_workspace":
                    lifecycle.install_draft(self.state, second_body, origin="finalize_plan", record=second_record)
                    self.assertEqual("RESOLVER_PENDING", self.state["status"])
                    self.assertEqual("draft", self.state["goal_contract"]["approval_status"])
                    self.assertFalse(g.approved(self.state))
                    continue
                lifecycle.install_draft(self.state, second_body, origin="finalize_plan", record=second_record)
                self.state["planning"]["final_token"] = g.token(self.state["goal_contract"])
                lifecycle.human.evaluate(self.state)
                if case == "source_moved":
                    self.assertEqual("RESOLVER_PENDING", self.state["status"])
                else:
                    self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
                self.assertEqual("draft", self.state["goal_contract"]["approval_status"])
                self.assertFalse(g.approved(self.state))


class GoalFixtureIsolationTests(unittest.TestCase):
    def test_fixture_runs_ignore_the_developers_provider_choice(self):
        """A developer who sends new runs to Kilo still gets the built-in default in the fixture (#1933)."""
        developer = tempfile.TemporaryDirectory()
        self.addCleanup(developer.cleanup)
        config = Path(developer.name) / "autocode" / "config.toml"
        config.parent.mkdir()
        config.write_text('default_provider = "kilocode"\n')
        # Started before the fixture, so the fixture's own environment is stopped first.
        outer = patch.dict(os.environ, {"XDG_CONFIG_HOME": developer.name, "AUTOCODE_PROVIDER": ""})
        outer.start()
        self.addCleanup(outer.stop)
        self.assertEqual(("kilocode", f"default_provider in {config}"), providers.default_choice())
        os.environ["AUTOCODE_PROVIDER"] = "kilocode"
        GoalTests.setUp(self)
        self.assertEqual(("opencode", "built-in default"), providers.default_choice())


if __name__ == "__main__":
    unittest.main()
