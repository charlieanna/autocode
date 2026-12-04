"""Exhausted internal recovery is recorded as a failure, not a question."""

import argparse
import contextlib
import copy
import io
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import autocode as runner
import autocode_model_preflight as preflight
import autocode_planning_feedback as planning_feedback
import autocode_preflight_stop as preflight_stop
import autocode_quota_fallback as quota_fallback
import autocode_resolver_human as human
import autocode_run_status as run_status
import autocode_run_view as run_view
import autocode_support as support

from . import test_model_preflight as preflight_fixture
from . import test_resolver_human as fixture
from .operational_fixtures import legacy_publication
from .test_quota_fallback import TOOLS, assignments, blocking_probe, facade, probe_run, route_pairs, set_route


class OperationalHoldTests(unittest.TestCase):
    setUp = fixture.ResolverHumanTests.setUp
    contract = fixture.ResolverHumanTests.contract

    def test_exhausted_internal_recovery_records_a_block_without_asking_for_machinery(self):
        for pause in ("PAUSED_REPORT_REPAIR_LIMIT", "PAUSED_REPEATED_FAILURE", "PAUSED_TIMEOUT_RECOVERY"):
            with self.subTest(pause=pause):
                self.setUp()
                self.state.update(status=pause, next_stage="review_plan", pending_questions=[])
                run = Path(self.state["run_dir"])
                error = support.Paused(pause, "The saved internal recovery could not finish")
                settings = copy.deepcopy(self.state["settings"])
                self.assertTrue(runner.resolver_runtime.record_operational_exhaustion(runner, self.state, run, error))
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    runner.write_json(run / "state.json", self.state)
                self.assertNotIn("Answer its question", output.getvalue())
                self.assertNotIn("Provide corrective information", output.getvalue())
                saved = support.read(run / "state.json")
                self.assertIsNone(human.current(saved))
                self.assertEqual(pause, saved["status"])
                self.assertEqual([], saved.get("pending_questions", []))
                self.assertTrue(saved["resolver"]["operational_diagnostics"][-1])
                self.assertEqual(settings, saved["settings"], "a hold changes no route or limit")
                view = run_view.view(saved, run_dir=run, workspace=Path(saved["workspace"]))
                self.assertFalse(view["done"])
                self.assertIsNone(view["needs"])
                self.assertIsNone(view["next_command"])
                self.assertEqual("blocked", view["recovery"]["category"])
                self.assertIsNone(view["chat"]["input"])
                self.assertNotIn("Provide corrective information", str(view["chat"]))
                self.assertIn("No recovery action is requested", view["explanation"]["what_the_command_does"])
                self.assertNotIn("resume", view["explanation"]["explanation"].lower())

    def test_person_owned_and_unknown_origin_limits_keep_their_existing_boundary(self):
        for pause in ("PAUSED_TIME_LIMIT", "PAUSED_COST_LIMIT"):
            with self.subTest(pause=pause):
                self.setUp()
                self.state.update(status=pause, next_stage="review_plan", pending_questions=[])
                run = Path(self.state["run_dir"])
                settings = copy.deepcopy(self.state["settings"])
                self.assertTrue(
                    runner.resolver_runtime.record_operational_exhaustion(
                        runner, self.state, run, support.Paused(pause, "The selected boundary is exhausted")
                    )
                )
                self.assertNotEqual(
                    "blocked",
                    (
                        run_view.view(self.state, run_dir=run, workspace=Path(self.state["workspace"])).get("recovery")
                        or {}
                    ).get("category"),
                )
                self.assertEqual(settings, self.state["settings"])

    def test_provider_status_without_an_authentic_model_choice_is_not_a_person_question(self):
        for pause in ("PAUSED_BUDGET", "PAUSED_PROVIDER_UNCERTAIN"):
            with self.subTest(pause=pause):
                self.setUp()
                self.state.update(status=pause, next_stage="review_plan", pending_questions=[])
                run = Path(self.state["run_dir"])
                settings = copy.deepcopy(self.state["settings"])
                self.assertTrue(
                    runner.resolver_runtime.record_operational_exhaustion(
                        runner, self.state, run, support.Paused(pause, "The selected boundary is exhausted")
                    )
                )
                shown = run_view.view(self.state, run_dir=run, workspace=Path(self.state["workspace"]))
                self.assertEqual("blocked", shown["recovery"]["category"])
                self.assertIsNone(shown["needs"])
                self.assertIsNone(shown["next_command"])
                self.assertIsNone(shown["chat"]["input"])
                self.assertEqual(settings, self.state["settings"])

    def test_a_quota_stop_found_by_the_access_probe_asks_for_the_stopped_roles_model(self):
        # Live, 2026-11-18: the Tester's account hit its usage limit, the access probe caught it before the
        # Tester launched, and the run was recorded as blocked with no action. A quota stop asks for a model,
        # whether a stage or the probe found it.
        self.state.update(
            status="PAUSED_BUDGET",
            next_stage="tester",
            pending_questions=[],
            settings={
                "engine": "codex",
                "roles": {
                    "builder": {"model": "gpt-5.6-terra"},
                    "tester": {"model": "gpt-6-sol"},
                    "completion": {"model": "gpt-6-sol"},
                },
            },
        )
        run = Path(self.state["run_dir"])
        events = run / "model-preflight" / "probe" / "events.jsonl"
        events.parent.mkdir(parents=True)
        events.write_text('{"type": "error", "error": {"message": "The usage limit has been reached"}}\n')
        self.state["stages"].append(
            {
                "stage": "model_preflight",
                "role": "model_preflight",
                "runner_owned": True,
                "model": "gpt-6-sol",
                "iteration": 1,
                "events": str(events),
                "output": str(events.parent / "report.json"),
                "launch_route": {"engine": "codex", "model": "gpt-6-sol"},
                "preflight_roles": ["tester"],
                "preflight_outcome": {"model": "gpt-6-sol", "status": "PAUSED_BUDGET", "blocking": True},
            }
        )
        settings = copy.deepcopy(self.state["settings"])
        error = support.Paused(
            "PAUSED_BUDGET",
            "Model access preflight failed for gpt-6-sol (role: tester): The usage limit has been reached",
        )
        self.assertTrue(runner.resolver_runtime.record_operational_exhaustion(runner, self.state, run, error))
        with contextlib.redirect_stdout(io.StringIO()):
            runner.write_json(run / "state.json", self.state)
        saved = support.read(run / "state.json")
        shown = run_view.view(saved, run_dir=run, workspace=Path(saved["workspace"]))
        self.assertNotEqual("blocked", (shown.get("recovery") or {}).get("category"))
        self.assertEqual("answer", shown["needs"]["kind"])
        self.assertEqual(["route-tester"], [question["id"] for question in shown["needs"]["questions"]])
        self.assertEqual("Tester", shown["needs"]["route"]["job"])
        self.assertIn("--answer route-tester=MODEL", shown["next_command"])
        self.assertNotIn("--abandon-stage", shown["next_command"])
        self.assertEqual(settings, saved["settings"], "asking changes no route")

        # The person names the model through the view's own action; nothing is set aside, and the
        # next resume probes the named model before the Tester runs.
        args = argparse.Namespace(
            answer=["route-tester=gpt-6-luna"],
            delegate=[],
            delegate_all=False,
            resolver_token=shown["needs"]["resolver_token"],
        )
        with mock.patch.object(runner, "abandon_stage") as abandon, contextlib.redirect_stdout(io.StringIO()):
            code = runner.action_resolver.answer_quota_question(runner, args, saved, run, Path(saved["workspace"]))
        self.assertEqual(0, code)
        abandon.assert_not_called()
        answered = support.read(run / "state.json")
        self.assertEqual("gpt-6-luna", answered["settings"]["roles"]["tester"]["model"])
        self.assertEqual("gpt-6-sol", answered["settings"]["roles"]["completion"]["model"])
        assignment = answered["user_events"][-1]
        self.assertEqual(
            ("route_assignment", "tester", "gpt-6-sol", "gpt-6-luna"),
            (assignment["kind"], assignment["role"], assignment["from"], assignment["to"]),
        )
        self.assertEqual("PAUSED_STAGE_ABANDONED", answered["status"])
        self.assertIsNone(human.current(answered))

    def test_legacy_machinery_request_does_not_offer_or_accept_its_old_person_action(self):
        self.state.update(status="PAUSED_REPEATED_FAILURE", next_stage="review_plan", pending_questions=[])
        run = Path(self.state["run_dir"])
        old = legacy_publication(self.state, run)
        before = copy.deepcopy(self.state)
        view = run_view.view(self.state, run_dir=run, workspace=Path(self.state["workspace"]))
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        self.assertEqual("blocked", view["recovery"]["category"])
        self.assertIsNone(view["chat"]["input"])
        self.assertNotIn("Provide corrective information", str(view["chat"]))
        with self.assertRaises(ValueError):
            human.respond_operational(
                self.state, old["request_id"], old["request_token"], "provide_information", "Cause repaired"
            )
        self.assertEqual(before, self.state)


class ProbeQuotaBuildLoopTests(unittest.TestCase):
    setUp = fixture.ResolverHumanTests.setUp
    contract = fixture.ResolverHumanTests.contract

    def prepare_run(self, *, phase="PLANNING", provider="claude", installed=("codex", "agy"), agy_models=None):
        self.state.update(probe_run(phase=phase, provider=provider))
        self.contract()
        self.run = Path(self.state["run_dir"])
        self.path = self.run / "state.json"
        self.tools = {
            **TOOLS,
            "agy": facade("agy", agy_models or {"plan_reviewer": "gemini-4-neon", "completion": "gemini-4-neon"}),
            "codex": facade("codex", {"plan_reviewer": "gpt-6.2-sol", "completion": "gpt-6.2-sol"}),
            "claude": facade("claude", {**TOOLS["claude"].DEFAULT_MODELS, "task_planner": "claude-opus-5-5"}),
            "kilocode": facade(
                "kilocode",
                {"plan_reviewer": "zai-coding-plan/glm-5.3", "completion": "zai-coding-plan/glm-5.3"},
            ),
        }
        self.tools["codex"]._config = {"auth": {"command": ["codex", "login", "status"], "routes": []}}
        self.tools["kilocode"]._config = {"auth": {"command": ["kilo", "auth", "list"], "routes": []}}
        real_which = shutil.which

        def which(executable, *args, **kwargs):
            if executable in {"codex", "agy", "gemini", "claude", "kilo", "kilocode"}:
                return f"/usr/bin/{executable}" if executable in installed else None
            return real_which(executable, *args, **kwargs)

        for patcher in (
            mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": ""}),
            mock.patch.object(quota_fallback.shutil, "which", side_effect=which),
            mock.patch.object(quota_fallback.providers, "resolve", side_effect=self.tools.__getitem__),
            mock.patch.object(runner, "opencode", self.tools[provider]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def build(self, *, expect_quota_pause=False):
        try:
            return runner.build_loop.run(
                runner, argparse.Namespace(unit=None), self.state, self.path, self.run, self.root, checkout_owned=True
            )
        except support.Paused as error:
            if expect_quota_pause or error.status != "PAUSED_BUDGET":
                raise
            self.fail(f"The build loop propagated a quota stop that should have recovered: {error}")

    def assert_assignments(self, saved, roles, target):
        self.assertCountEqual(
            [(role, "runner", {"from": "codex", "to": target}) for role in roles],
            [(event["role"], event["actor"], event["tool"]) for event in assignments(saved)],
        )

    def check_real_probe_recovery(self, *, target, replacement, events_by_model):
        runner.write_json(self.path, self.state)
        self.calls = []
        execute = preflight_fixture.PreflightCheckTests.fake_execute(self, events_by_model)
        finished = []
        real_check = preflight.check

        def checked(*args, **kwargs):
            try:
                return real_check(*args, **kwargs)
            finally:
                finished.append(len(self.calls))

        def drive(*args, **kwargs):
            self.assertEqual([1, len(events_by_model)], finished)
            raise runner.orchestrator.LoopExit(0)

        with (
            mock.patch.object(preflight, "check", wraps=checked) as check,
            mock.patch.object(preflight.transport, "execute", side_effect=execute),
            mock.patch.object(runner.orchestrator, "drive", side_effect=drive) as orchestrate,
        ):
            self.assertEqual(0, self.build())
        self.assertEqual(2, check.call_count)
        orchestrate.assert_called_once()
        self.assertEqual(list(events_by_model), self.calls)
        saved = support.read(self.path)
        for state in (self.state, saved):
            self.assertEqual(("RUNNING", "PLANNING"), (state["status"], state["phase"]))
            self.assertFalse(state["pending_questions"])
        self.assertEqual(
            {"plan_reviewer": (target, replacement), "completion": (target, replacement)},
            route_pairs(saved, "plan_reviewer", "completion"),
        )
        self.assert_assignments(saved, ["plan_reviewer", "completion"], target)

    def test_ac6_the_build_loop_checks_again_after_moving_a_stopped_check(self):
        self.prepare_run()
        self.check_real_probe_recovery(
            target="agy", replacement="gemini-4-neon", events_by_model={"gpt-6.2-sol": preflight_fixture.PAYWALL_EVENTS}
        )
        (probe,) = [row for row in self.state["stages"] if row["stage"] == "model_preflight"]
        self.assertEqual("gpt-6.2-sol", probe["model"])
        self.assertEqual("PAUSED_BUDGET", probe["preflight_outcome"]["status"])
        self.assertIs(True, probe["preflight_outcome"]["blocking"])
        self.assertEqual(["completion", "plan_reviewer"], probe["preflight_roles"])

    def test_ac15_the_second_check_probes_a_billing_aware_replacement(self):
        self.prepare_run(provider="kilocode", installed=("codex", "kilo", "kilocode", "claude"))
        self.check_real_probe_recovery(
            target="kilocode",
            replacement="zai-coding-plan/glm-5.3",
            events_by_model={
                "gpt-6.2-sol": preflight_fixture.PAYWALL_EVENTS,
                "zai-coding-plan/glm-5.3": preflight_fixture.OK_EVENTS,
            },
        )

    def publish_probe_pause(self):
        runner.write_json(self.path, self.state)

        def stop(_runtime, state, *_args, **_kwargs):
            probe = blocking_probe(state)
            raise support.Paused("PAUSED_BUDGET", preflight_stop.compose(probe))

        with (
            mock.patch.object(preflight, "check", side_effect=stop) as check,
            mock.patch.object(runner.orchestrator, "drive") as drive,
            self.assertRaises(support.Paused) as caught,
        ):
            self.build(expect_quota_pause=True)
        check.assert_called_once()
        drive.assert_not_called()
        error = caught.exception
        self.assertEqual("PAUSED_BUDGET", error.status)
        self.assertEqual("RUNNING", self.state["status"])
        run_status.pause(self.state, error.status, str(error), paused_at=runner.now())
        runner.resolver_runtime.record_operational_exhaustion(runner, self.state, self.run, error)
        with contextlib.redirect_stdout(io.StringIO()):
            runner.write_json(self.path, self.state)
        return support.read(self.path)

    def assert_reviewer_question(self, saved):
        shown = run_view.view(saved, run_dir=self.run, workspace=self.root)
        self.assertNotEqual("blocked", shown["recovery"]["category"])
        self.assertEqual("WAITING_FOR_USER", saved["status"])
        request = human.current(saved)
        self.assertIsNotNone(request)
        identity = saved["resolver"]["human_escalations"][request["request_id"]]["identity"]
        self.assertEqual("PAUSED_BUDGET", identity["proposal"]["origin"]["pause_status"])
        self.assertEqual("answer", shown["needs"]["kind"])
        self.assertEqual(["route-plan_reviewer"], [question["id"] for question in shown["needs"]["questions"]])
        self.assertIn("--answer route-plan_reviewer=MODEL", shown["next_command"])
        self.assertNotIn("--abandon-stage", shown["next_command"])

    def test_ac10_a_multi_role_quota_stop_no_tool_can_take_asks_for_the_first_roles_model(self):
        self.prepare_run(installed=("codex",))
        settings = copy.deepcopy(self.state["settings"])
        saved = self.publish_probe_pause()
        self.assertEqual(settings, saved["settings"])
        self.assertEqual(
            {"plan_reviewer": ("codex", "gpt-6.2-sol"), "completion": ("codex", "gpt-6.2-sol")},
            route_pairs(saved, "plan_reviewer", "completion"),
        )
        self.assertEqual([], assignments(saved))
        self.assert_reviewer_question(saved)

    def test_ac11_a_role_no_tool_can_take_keeps_its_route_while_the_other_moves(self):
        self.prepare_run(agy_models={"plan_reviewer": "claude-opus-5-5", "completion": "gemini-4-neon"})
        saved = self.publish_probe_pause()
        self.assertEqual(
            {"plan_reviewer": ("codex", "gpt-6.2-sol"), "completion": ("agy", "gemini-4-neon")},
            route_pairs(saved, "plan_reviewer", "completion"),
        )
        self.assert_assignments(saved, ["completion"], "agy")
        self.assert_reviewer_question(saved)

    def test_ac12_a_single_role_stop_at_the_deferred_check_moves_and_checks_again(self):
        self.prepare_run(phase="EXECUTING", installed=("codex", "claude"))
        self.state["next_stage"] = "plan_task"
        settings = self.state["settings"]
        settings["roles"].pop("plan_reviewer")
        settings["transport_identities"].pop("role:plan_reviewer")
        for role in ("task_planner", "resolver", "architect"):
            set_route(self.state, role, "codex", "gpt-6.1-terra")
        settings["transport_identities"].pop("role:resolver")
        settings["route_origins"] = {"architect": "user_explicit"}
        self.tools["codex"].DEFAULT_MODELS["task_planner"] = "gpt-6.1-terra"
        runner.write_json(self.path, self.state)
        observed = []

        def check(_runtime, state, *_args, **_kwargs):
            if probe_check.call_count == 1:
                return False
            if probe_check.call_count == 2:
                probe = blocking_probe(state, ["task_planner"], "gpt-6.1-terra")
                raise support.Paused("PAUSED_BUDGET", preflight_stop.compose(probe))
            observed.extend((copy.deepcopy(state), support.read(self.path)))
            raise runner.orchestrator.LoopExit(0)

        def drive(state, _dispatch, *, before, **_kwargs):
            self.assertEqual(1, probe_check.call_count, "only the startup check runs before orchestration")
            before(state)
            self.fail("the deferred check should have retried before stage dispatch")

        with (
            mock.patch.object(preflight, "check", side_effect=check) as probe_check,
            mock.patch.object(runner.orchestrator, "drive", side_effect=drive) as orchestrate,
        ):
            self.assertEqual(0, self.build())
        orchestrate.assert_called_once()
        self.assertEqual(3, probe_check.call_count)
        self.assertEqual(2, len(observed))
        for state in (*observed, self.state):
            self.assertEqual(("RUNNING", "EXECUTING"), (state["status"], state["phase"]))
            self.assertEqual(
                {
                    "task_planner": ("claude", "claude-opus-5-5"),
                    "resolver": ("claude", "claude-opus-5-5"),
                    "architect": ("codex", "gpt-6.1-terra"),
                },
                route_pairs(state, "task_planner", "resolver", "architect"),
            )
            self.assert_assignments(state, ["task_planner"], "claude")
            self.assertIn("resolver", assignments(state)[0]["inherited_routes"])

    def test_ac14_a_v2_plan_review_stop_moves_the_reviewer_and_stays_in_planning(self):
        self.prepare_run(phase="DISCOVERING")
        self.state["next_stage"] = "plan_review"
        self.state["settings"]["planning_flow"] = "v2"
        runner.write_json(self.path, self.state)
        observed = []

        def check(_runtime, state, *_args, **_kwargs):
            if probe_check.call_count == 1:
                probe = blocking_probe(state)
                raise support.Paused("PAUSED_BUDGET", preflight_stop.compose(probe))
            observed.extend((copy.deepcopy(state), support.read(self.path)))
            raise runner.orchestrator.LoopExit(0)

        with (
            mock.patch.object(preflight, "check", side_effect=check) as probe_check,
            mock.patch.object(runner.orchestrator, "drive") as drive,
        ):
            self.assertEqual(0, self.build())
        self.assertEqual(2, probe_check.call_count)
        drive.assert_not_called()
        self.assertEqual(2, len(observed))
        for state in (*observed, self.state):
            self.assertEqual(
                {"plan_reviewer": ("agy", "gemini-4-neon"), "completion": ("codex", "gpt-6.2-sol")},
                route_pairs(state, "plan_reviewer", "completion"),
            )
            self.assert_assignments(state, ["plan_reviewer"], "agy")
            self.assertEqual(("RUNNING", "PLANNING"), (state["status"], state["phase"]))
            self.assertTrue(planning_feedback.between_stages(state))

    def test_shared_probe_with_materialized_inherited_role_recovers_and_proceeds(self):
        # F-215ddd5567: real probe grouping at next_stage='builder' covers ('architect', 'completion', 'plan_reviewer')
        # when 'architect' is materialized and inherited from 'plan_reviewer'. All three move onto agy, preflight
        # runs again, and the build loop proceeds into orchestration instead of re-raising PAUSED_BUDGET.
        self.prepare_run(phase="EXECUTING")
        self.state["next_stage"] = "builder"
        set_route(self.state, "architect", "codex", "gpt-6.2-sol")
        runner.write_json(self.path, self.state)
        self.calls = []
        execute = preflight_fixture.PreflightCheckTests.fake_execute(
            self, {"gpt-6.2-sol": preflight_fixture.PAYWALL_EVENTS}
        )
        finished = []
        real_check = preflight.check

        def checked(*args, **kwargs):
            try:
                return real_check(*args, **kwargs)
            finally:
                finished.append(len(self.calls))

        def drive(*args, **kwargs):
            self.assertEqual([1, 1], finished)
            raise runner.orchestrator.LoopExit(0)

        with (
            mock.patch.object(preflight, "check", wraps=checked) as check,
            mock.patch.object(preflight.transport, "execute", side_effect=execute),
            mock.patch.object(runner.orchestrator, "drive", side_effect=drive) as orchestrate,
        ):
            self.assertEqual(0, self.build())
        self.assertEqual(2, check.call_count)
        orchestrate.assert_called_once()
        saved = support.read(self.path)
        for state in (self.state, saved):
            self.assertEqual(("RUNNING", "EXECUTING"), (state["status"], state["phase"]))
            self.assertEqual(
                {
                    "architect": ("agy", "gemini-4-neon"),
                    "completion": ("agy", "gemini-4-neon"),
                    "plan_reviewer": ("agy", "gemini-4-neon"),
                },
                route_pairs(state, "architect", "completion", "plan_reviewer"),
            )
            self.assert_assignments(state, ["completion", "plan_reviewer"], "agy")
            reviewer_event = next(event for event in assignments(state) if event["role"] == "plan_reviewer")
            self.assertIn("architect", reviewer_event["inherited_routes"])
