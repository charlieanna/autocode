"""Human decisions become actionable only at the resolver publication boundary."""

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import autocode as runner
import autocode_args
import autocode_dependency as dependency
import autocode_operational_admission as operational_admission
import autocode_operational_disposition as disposition
import autocode_recovery_limits as recovery_limits
import autocode_resolver_human as human
import autocode_run_actions as run_actions
import autocode_run_view as run_view
import autocode_support as support
from autocode_taskrun import TaskRun

from . import test_resolver_human, test_subprocess
from .operational_fixtures import legacy_publication, legacy_response, save_legacy_checkpoint


class HumanPublicationTests(unittest.TestCase):
    setUp = test_resolver_human.ResolverHumanTests.setUp
    contract = test_resolver_human.ResolverHumanTests.contract
    queue_question = test_resolver_human.ResolverHumanTests.queue_question
    request = test_resolver_human.ResolverHumanTests.request
    publish_operational = test_resolver_human.ResolverHumanTests.publish_operational

    def test_resume_companions_recognize_only_a_current_operational_pause(self):
        run = Path(self.state["run_dir"])
        legacy_publication(self.state, run, pause="PAUSED_TIMEOUT_RECOVERY")
        support.atomic_json(run / "state.json", self.state)
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        argv = ["resume", "--run-dir", str(run)]
        before = (run / "state.json").read_bytes()
        for flags in (
            ["--grant-recovery", "1"],
            ["--retry-failed-stage"],
            ["--retry-builder", "M2"],
            ["--retry-report", "001/sol-01"],
            ["--diagnose-failed-stage"],
            ["--accept-transport-change"],
            ["--expected-recovery-token", "inspected"],
            ["--max-seconds", "60"],
        ):
            with self.subTest(flags=flags):
                args, _ = autocode_args.parse(None, [*argv, *flags], runner.DEFAULT_ROLE_MODELS)
                self.assertTrue(args.resume_paused)
        for flags in ([], ["--status"], ["--feedback", "smaller"]):
            with self.subTest(flags=flags):
                args, _ = autocode_args.parse(None, [*argv, *flags], runner.DEFAULT_ROLE_MODELS)
                self.assertFalse(args.resume_paused)
        self.assertEqual(before, (run / "state.json").read_bytes(), "parsing must not change the receipt")

        self.state["active_seconds"] += 1
        support.atomic_json(run / "state.json", self.state)
        args, _ = autocode_args.parse(None, [*argv, "--max-seconds", "60"], runner.DEFAULT_ROLE_MODELS)
        self.assertFalse(args.resume_paused, "a stale operational request cannot authorize the shortcut")
        self.queue_question()
        runner.write_json(run / "state.json", self.state)
        self.assertEqual("clarification", human.current(self.state)["scope"])
        args, _ = autocode_args.parse(None, [*argv, "--max-seconds", "60"], runner.DEFAULT_ROLE_MODELS)
        self.assertFalse(args.resume_paused, "a valid ordinary question is not an operational pause")

    def test_recovery_grant_validates_published_request_before_resume_epoch_changes(self):
        import autocode_args

        self.state.update(
            status="PAUSED_TIMEOUT_RECOVERY",
            next_stage="investigate_bug",
            automatic_recoveries_since_resume=3,
            consecutive_timeout_recoveries=3,
        )
        self.state["resolver"] = {"attempts": {"external-directory": 3}}
        run = Path(self.state["run_dir"])
        legacy_publication(self.state, run)
        support.atomic_json(run / "state.json", self.state)
        published = human.retained(self.state)
        self.assertIsNotNone(published)
        args = autocode_args.build_parser(None, runner.DEFAULT_ROLE_MODELS).parse_args(
            ["--run-dir", str(run), "--resume-paused", "--grant-recovery", "1", "--no-chat"]
        )
        fake_runner = Mock(wraps=runner)
        fake_runner.run_actions = run_actions
        fake_runner.resolver_runtime = runner.resolver_runtime
        fake_runner.ReportRepairQueued = runner.ReportRepairQueued

        class GrantApplied(Exception):
            pass

        fake_runner.prepare_abandoned_completion_revalidation.side_effect = GrantApplied
        with self.assertRaises(GrantApplied):
            run_actions.handle(fake_runner, args, None, self.state, run / "state.json", run, self.root)
        self.assertEqual(2, self.state["automatic_recoveries_since_resume"])
        self.assertEqual(1, len(self.state["recovery_grants"]))
        self.assertEqual(published["request_id"], self.state["recovery_grants"][0]["request_id"])
        self.assertEqual({"external-directory": 3}, self.state["resolver"]["attempts"])
        self.assertNotIn(
            "lifetime_attempts", self.state["resolver"], "grant metadata must not renew the evaluation epoch"
        )
        self.assertEqual("superseded", self.state["resolver"]["human_escalations"][published["request_id"]]["status"])
        fake_runner.run_role.assert_not_called()

    def test_plain_resume_does_not_inspect_or_republish_the_retained_machinery_request(self):
        # The public prefix now refuses the old machinery request before either
        # completion inspection, retaining the same checkpoint immutability.
        self.state.update(status="PAUSED_REPEATED_FAILURE", next_stage="review_completion")
        run = Path(self.state["run_dir"])
        legacy_publication(self.state, run)
        support.atomic_json(run / "state.json", self.state)
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        published = human.retained(self.state)
        self.assertEqual("operational_exhaustion", published["scope"])
        saved = copy.deepcopy(self.state)
        args = autocode_args.build_parser(None, runner.DEFAULT_ROLE_MODELS).parse_args(
            ["--run-dir", str(run), "--resume-paused", "--no-chat"]
        )

        fake_runner = Mock(wraps=runner)
        fake_runner.run_actions = run_actions
        fake_runner.resolver_runtime = runner.resolver_runtime
        before = (run / "state.json").read_bytes()
        prefix = run_actions.STEPS[: run_actions.STEPS.index(operational_admission.guard) + 1]
        with patch.object(run_actions, "STEPS", prefix):
            self.assertEqual(
                2, run_actions.handle(fake_runner, args, None, self.state, run / "state.json", run, self.root)
            )
        self.assertEqual(saved, self.state)
        self.assertEqual(before, (run / "state.json").read_bytes())
        self.assertEqual(published, human.retained(self.state))
        self.assertIsNone(human.current(self.state))
        fake_runner.prepare_abandoned_completion_revalidation.assert_not_called()
        fake_runner.prepare_timeout_archived_completion.assert_not_called()
        fake_runner.write_json.assert_not_called()
        fake_runner.run_role.assert_not_called()

    def test_generic_answer_cannot_reclassify_operational_question_as_new_requirements(self):
        self.contract()
        published = self.publish_operational()
        question = published["questions"][0]["id"]
        before = copy.deepcopy(self.state)
        for delegated in (False, True):
            with self.subTest(delegated=delegated), self.assertRaisesRegex(ValueError, "Operational"):
                runner.goals.answer(self.state, question, "Extend the execution limit", delegated=delegated)
            self.assertEqual(before, self.state)

    def test_chat_operational_guidance_preserves_contract_and_all_exhaustion_counters(self):
        self.contract()
        self.publish_operational()
        before = copy.deepcopy(self.state)
        with (
            patch("builtins.input", return_value="The environment was repaired; do not change scope") as ask,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertFalse(runner.chat_checkpoint(self.state))
        ask.assert_not_called()
        for key in (
            "goal_contract",
            "planning",
            "stages",
            "settings",
            "next_stage",
            "failure_history",
            "active_seconds",
            "automatic_recoveries_since_resume",
        ):
            self.assertEqual(before.get(key), self.state.get(key), key)
        self.assertEqual(before, self.state)
        self.assertIsNone(human.current(self.state))
        self.assertNotIn("pending_human_response", self.state["resolver"])
        self.assertFalse(self.state["resolver"].get("human_response_resolutions"))

    def test_rejected_stale_plan_requests_do_not_end_the_run(self):
        self.contract()
        self.state["goal_contract"]["approval_status"] = "approved"
        for scope, fields in (
            ("goal_approval", {"status": "AWAITING_GOAL_APPROVAL"}),
            ("clarification", {"questions": [self.question]}),
        ):
            with self.subTest(scope=scope):
                state = copy.deepcopy(self.state)
                proposal = human.queue(state, scope, {"stage": "draft_plan"}, **fields)
                runner.normalize_human_boundary(state, Path(state["run_dir"]))
                self.assertEqual("reject", state["resolver"]["human_disposition"]["action"])
                self.assertIsNone(runner.stop_policy.applied_stop(state))
                self.assertIsNone(human.current(state))
                self.assertEqual(proposal, state[human.PRIVATE])
                self.assertEqual(self.state["goal_contract"], state["goal_contract"])

    def test_rejected_question_ends_once_with_the_original_reason(self):
        run = Path(self.state["run_dir"])
        for scope, question in (
            ("blocker", "Should we replace the 12 ms wait in a flaky test?"),
            ("goal_change", "Should formatting work beyond Python's recursion limit?"),
        ):
            with self.subTest(scope=scope):
                state = copy.deepcopy(self.state)
                proposal = human.queue(
                    state,
                    scope,
                    {"stage": "resolve"},
                    request={**self.request(), "kind": scope, "decision_needed": question},
                    next_stage="review_completion",
                )
                runner.normalize_human_boundary(state, run)
                disposition = state["resolver"]["human_disposition"]
                self.assertEqual("reject", disposition["action"])
                view = run_view.view(state, run_dir=run, workspace=self.root)
                self.assertIsNone(view["needs"])
                self.assertIsNone(view["next_command"])
                self.assertIsNone(view["chat"]["input"])
                self.assertFalse(view["done"])
                outcome = view["recovery"]["outcome"]
                self.assertEqual("could_not_finish", outcome["result"])
                self.assertEqual(disposition["reason"], outcome["evidence"]["rejection_reason"])
                self.assertNotIn(human.PRIVATE, state)
                self.assertEqual(proposal, disposition["proposal"])
                before = copy.deepcopy(state)
                runner.normalize_human_boundary(state, run)
                self.assertEqual(before, state)

    def test_rejection_keeps_an_existing_correction_and_cannot_end_a_new_question(self):
        run = Path(self.state["run_dir"])
        human.queue(
            self.state,
            "blocker",
            {"stage": "resolve"},
            request={
                **self.request(),
                "decision_needed": "Should we replace the 12 ms wait in a flaky test?",
                "correction": "verification_commands",
            },
            next_stage="review_completion",
        )
        runner.normalize_human_boundary(self.state, run)
        self.assertEqual("reject", self.state["resolver"]["human_disposition"]["action"])
        self.assertEqual({"kind": "continue", "action": "--resume-paused"}, run_view.needs(self.state))
        runner.stop_policy.boundary_effects(self.state, [{"id": "p", "kind": "pause"}], runner.now)
        runner.normalize_human_boundary(self.state, run)
        self.assertEqual("PAUSED_INTERVENTION", self.state["status"])
        runner.stop_policy.acknowledge_pause(self.state, runner.now())
        runner.normalize_human_boundary(self.state, run)
        self.assertEqual({"kind": "continue", "action": "--resume-paused"}, run_view.needs(self.state))
        self.queue_question()
        runner.normalize_human_boundary(self.state, run)
        self.assertEqual([self.question], human.current(self.state)["questions"])
        self.assertEqual("answer", run_view.needs(self.state)["kind"])

    def test_state_persistence_authorizes_before_progress_publication(self):
        self.queue_question()
        self.assertEqual([], self.state["pending_questions"])
        path = Path(self.state["run_dir"]) / "state.json"
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            runner.write_json(path, self.state)
        saved = support.read(path)
        self.assertEqual("WAITING_FOR_USER", saved["status"])
        self.assertEqual("resolver", human.current(saved)["issuer"])
        self.assertEqual([self.question], saved["pending_questions"])
        self.assertIn("Resolver:", stderr.getvalue())
        self.assertNotIn("AutoResolver", stderr.getvalue())
        self.assertNotIn("Planner:", stderr.getvalue())
        self.assertEqual("assistant", saved["progress_messages"][-1]["role"])
        self.assertEqual("Resolver", saved["progress_messages"][-1]["speaker"])

    def test_status_does_not_mint_authority_for_a_legacy_question(self):
        self.state.update(status="WAITING_FOR_USER", pending_questions=[self.question], sessions={})
        path = Path(self.state["run_dir"]) / "state.json"
        support.atomic_json(path, self.state)
        before = path.read_bytes()
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(runner.__file__)),
                "--workspace",
                str(self.root),
                "--run-dir",
                str(path.parent),
                "--status",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(0, result.returncode, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["human_request_authorized"])
        self.assertEqual("RESOLVER_PENDING", payload["status"])
        self.assertEqual("WAITING_FOR_USER", payload["saved_status"])
        self.assertEqual([], payload["pending_questions"])
        self.assertEqual(before, path.read_bytes())

    def test_operational_exhaustion_records_a_block_without_publishing_a_machinery_question(self):
        self.state.update(status="PAUSED_TIMEOUT_RECOVERY", next_stage="review_plan")
        run = Path(self.state["run_dir"])
        error = support.Paused("PAUSED_TIMEOUT_RECOVERY", "Bounded recovery exhausted")
        self.assertTrue(runner.resolver_runtime.record_operational_exhaustion(runner, self.state, run, error))
        self.assertEqual("PAUSED_TIMEOUT_RECOVERY", self.state["status"])
        with contextlib.redirect_stderr(io.StringIO()):
            runner.write_json(run / "state.json", self.state)
        saved = support.read(run / "state.json")
        self.assertEqual("PAUSED_TIMEOUT_RECOVERY", saved["status"])
        public = human.current(saved)
        self.assertIsNone(public)
        self.assertEqual([], saved.get("pending_questions", []))
        self.assertIsNone(run_view.view(saved, run_dir=run, workspace=self.root)["chat"]["input"])
        self.assertEqual(3, saved["failure_history"]["failure"]["count"])

    def test_operational_exhaustion_keeps_pending_resolve_evidence_without_a_recovery_question(self):
        self.state.update(
            status="PAUSED_TIMEOUT_RECOVERY",
            next_stage="resolve",
            resolution_request={"reason": "need diagnosis"},
            automatic_recoveries_since_resume=3,
            consecutive_timeout_recoveries=3,
        )
        run = Path(self.state["run_dir"])
        error = support.Paused("PAUSED_TIMEOUT_RECOVERY", f"Bounded recovery exhausted. {recovery_limits.GRANT_ADVICE}")
        self.assertTrue(runner.resolver_runtime.record_operational_exhaustion(runner, self.state, run, error))
        self.assertEqual("PAUSED_TIMEOUT_RECOVERY", self.state["status"])
        self.assertNotIn(recovery_limits.GRANT_ADVICE, self.state["stop_reason"])
        with contextlib.redirect_stderr(io.StringIO()):
            runner.write_json(run / "state.json", self.state)
        saved = support.read(run / "state.json")
        self.assertEqual("PAUSED_TIMEOUT_RECOVERY", saved["status"])
        public = human.current(saved)
        self.assertIsNone(public)
        self.assertEqual({"reason": "need diagnosis"}, saved["resolution_request"])
        view = run_view.view(saved, run_dir=run, workspace=Path(saved["workspace"]))
        self.assertEqual({"kind": "continue", "action": "--resume-paused"}, view["needs"])
        self.assertTrue(view["next_command"].endswith(" --resume-paused"))
        self.assertNotIn("--grant-recovery", view["next_command"])
        self.assertIsNone(view["chat"]["input"])
        self.assertNotIn(recovery_limits.GRANT_ADVICE, view["stop_reason"])
        self.assertIn(str(error), json.dumps(saved["resolver"]["operational_receipts"]))

    def test_a_time_limit_question_names_the_limit_without_its_flags(self):
        # #3145 shows a person only the sentences that name no flag, so the advice naming
        # --max-seconds is dropped; the person's own sentence must still say which limit stopped the run.
        import autocode_run_view as run_view

        self.state.update(status="PAUSED_TIME_LIMIT", next_stage="review_plan")
        self.state["settings"].setdefault("limits", {})["max_seconds"] = 1
        self.state["settings"].setdefault("budget_origins", {})["max_seconds"] = "user_explicit"
        run = Path(self.state["run_dir"])
        error = support.Paused("PAUSED_TIME_LIMIT", "Active time limit reached")
        self.assertTrue(runner.resolver_runtime.record_operational_exhaustion(runner, self.state, run, error))
        with contextlib.redirect_stderr(io.StringIO()):
            runner.write_json(run / "state.json", self.state)
        saved = support.read(run / "state.json")
        need = run_view.needs(saved)
        self.assertEqual("answer", need["kind"], need)
        shown = json.dumps(need["questions"])
        self.assertIn("could not resolve the active time limit you set", shown)
        self.assertNotIn("--", shown)
        self.assertIn("--max-seconds N", saved["stop_reason"])

    def test_worker_cannot_publish_a_question_independently(self):
        self.queue_question()
        self.state["parent_run"] = "/parent/run"
        run = Path(self.state["run_dir"])
        with contextlib.redirect_stderr(io.StringIO()):
            runner.write_json(run / "state.json", self.state)
        saved = support.read(run / "state.json")
        self.assertFalse(human.projection(saved)["human_request_authorized"])
        self.assertEqual([], saved["pending_questions"])
        self.assertIn(human.PRIVATE, saved)

    def test_answered_operational_request_allows_explicit_stage_abandonment(self):
        import autocode_args

        self.state["active_stage"] = {
            "stage": "review_plan",
            "role": "review_checkpoint",
            "iteration": 1,
            "output": str(Path(self.state["run_dir"]) / "terra-01.json"),
        }
        published = self.publish_operational()
        legacy_response(self.state, published, text="Inspected the uncertain attempt")
        self.assertTrue(human.response_holds_current_frontier(self.state))
        args = autocode_args.build_parser(None, runner.DEFAULT_ROLE_MODELS).parse_args(
            ["--run-dir", self.state["run_dir"], "--abandon-stage", "001/terra-01", "--no-chat"]
        )
        fake_runner = Mock()
        fake_runner.run_actions = run_actions
        fake_runner.resolver_runtime = runner.resolver_runtime
        fake_runner.abandon_stage.side_effect = lambda state, *_, **__: state.update(
            status="PAUSED_STAGE_ABANDONED", stop_reason="Stage set aside"
        )
        with (
            patch.object(dependency, "apply", return_value=None),
            patch.object(run_actions.resolver_runtime, "record_operational_exhaustion", return_value=True) as publish,
        ):
            result = run_actions.handle(
                fake_runner,
                args,
                None,
                self.state,
                Path(self.state["run_dir"]) / "state.json",
                Path(self.state["run_dir"]),
                self.root,
            )
        self.assertEqual(0, result)
        fake_runner.abandon_stage.assert_called_once()
        publish.assert_not_called()
        self.assertFalse(
            operational_admission.ready(self.state, run_actions.Decided()), "fake metadata proves no settlement"
        )


class HumanResponseCLITests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def test_saved_rejected_proposal_settles_in_one_public_advance(self):
        self.launch(["Build greeting", "--no-chat"], 2)
        directory, state = self.saved()
        human.queue(
            state,
            "blocker",
            {"stage": "resolve"},
            request={
                "kind": "blocker",
                "decision_needed": "Should we replace the 12 ms wait in a flaky test?",
                "impact": "The timing test fails intermittently on both base and candidate.",
            },
            next_stage="review_completion",
        )
        self.assertEqual("reject", human.evaluate(state))
        state["runner"]["commit"] = "older"  # The archived checkpoint predates this settlement.
        save_legacy_checkpoint(state, directory)
        run = TaskRun(self.project, directory, command=self.entry, env=self.env, cwd=self.root, timeout=60)
        view = run.advance_until_input(max_calls=1)
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        self.assertFalse(view["done"])
        self.assertEqual("could_not_finish", view["recovery"]["outcome"]["result"])
        self.assertEqual(
            state["resolver"]["human_disposition"]["reason"],
            view["recovery"]["outcome"]["evidence"]["rejection_reason"],
        )
        _, after = self.saved()
        for key in ("stages", "goal_contract", "settings", "answers", "user_events"):
            self.assertEqual(state.get(key), after.get(key), key)

    def assert_spent_end(self, run, before):
        response = self.launch(["--run-dir", str(run), "--status"], 0)
        view = json.loads(response.stdout)["view"]
        self.assertEqual("PAUSED_INTERVENTION", view["status"])
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        self.assertEqual("could_not_finish", view["recovery"]["outcome"]["result"])
        self.assertFalse(view["done"])
        _, after = self.saved()
        self.assertEqual(before["stages"], after["stages"], "Closing a spent run launches no provider")
        self.assertEqual(before["automatic_timeout_recoveries"], after["automatic_timeout_recoveries"])
        self.assertEqual(before["settings"], after["settings"])
        self.assertIsNone(human.current(after))
        self.assertIsNone(human.retained(after))
        self.assertFalse(after["resolver"].get("human_response_resolutions"))
        return after

    def assert_attempts_preserved(self, before, after):
        """A local hold receipt is evidence, not another provider attempt."""
        prior = before["stages"]
        self.assertEqual(prior, after["stages"][: len(prior)])
        for row in after["stages"][len(prior) :]:
            self.assertTrue(row["runner_owned"])
            self.assertEqual("runner", row["engine"])
            self.assertEqual(0, row["runner_calls"])
            self.assertEqual({"input_tokens": 0, "output_tokens": 0}, row["metrics"]["provider_tokens"])
            self.assertEqual([], row["receipt"]["callbacks_used"])
            self.assertEqual(row, after["resolver"]["operational_receipts"][row["receipt"]["id"]])

    def stopped_operational_checkpoint(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        self.env["AUTOCODE_FIXTURE_QUOTA_STAGE"] = "review_completion"
        self.launch(["Build greeting", "--chat"], 2, answers="CLI\nyes\n")
        run, paused = self.saved()
        self.launch(["--run-dir", str(run), "--abandon-stage", runner.attempt_id(paused["active_stage"])], 0)
        run, stopped = self.saved()
        # Retain an authentic request from the old publisher. Current Core must
        # refuse its cached machinery offer; genuine explicit/unknown caps are
        # covered independently without changing this managed-default origin.
        human.supersede_operational(stopped, "Fixture reconciled its provider attempt")
        self.assertEqual("runner_default", disposition.budget(stopped, "PAUSED_TIME_LIMIT")["origin"])
        legacy_publication(stopped, run, pause="PAUSED_TIME_LIMIT")
        save_legacy_checkpoint(stopped, run)
        return run, self.saved()[1]

    def timeout_exhausted_checkpoint(self, *, publish_request=True):
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        self.env["AUTOCODE_FIXTURE_QUOTA_STAGE"] = "review_completion"
        self.launch(["Build greeting", "--chat"], 2, answers="CLI\nyes\n")
        run, paused = self.saved()
        self.launch(["--run-dir", str(run), "--abandon-stage", runner.attempt_id(paused["active_stage"])], 0)
        run, stopped = self.saved()
        stopped.update(
            status="PAUSED_TIMEOUT_RECOVERY",
            stop_reason="Automatic recovery budget exhausted",
            automatic_recoveries_since_resume=3,
            consecutive_timeout_recoveries=3,
        )
        stopped["automatic_timeout_recoveries"] = [
            {"stage": "builder", "timeout_reason": "idle watchdog"},
            {"stage": "builder", "timeout_reason": "idle watchdog"},
            {"stage": "builder", "timeout_reason": "idle watchdog"},
        ]
        if publish_request:
            legacy_publication(
                stopped,
                run,
                request={
                    "kind": "blocker",
                    "discovered": "Automatic recovery budget exhausted",
                    "impact": "Recorded attempts retained",
                    "decision_needed": recovery_limits.GRANT_ADVICE,
                    "options": ["Authorize more recoveries"],
                },
            )
        save_legacy_checkpoint(stopped, run)
        return run, self.saved()[1]

    def test_abandon_stage_retires_its_request_and_explicit_resume_dispatches(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        self.env["AUTOCODE_FIXTURE_QUOTA_STAGE"] = "review_completion"
        self.launch(["Build greeting", "--chat"], 2, answers="CLI\nyes\n")
        run, paused = self.saved()
        published = human.current(paused)
        self.assertIsNotNone(published)
        self.launch(["--run-dir", str(run), "--abandon-stage", runner.attempt_id(paused["active_stage"])], 0)
        _, abandoned = self.saved()
        self.assertEqual("PAUSED_STAGE_ABANDONED", abandoned["status"])
        self.assertEqual([], abandoned["pending_questions"])
        self.assertEqual("superseded", abandoned["resolver"]["human_escalations"][published["request_id"]]["status"])
        stages_before = len(abandoned["stages"])
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 2)
        _, resumed = self.saved()
        self.assertNotEqual("PAUSED_UNANSWERED_QUESTION", resumed["status"])
        self.assertGreater(len(resumed["stages"]), stages_before)

    def test_real_cli_stale_machinery_response_closes_the_spent_run_without_rebinding_or_launch(self):
        run, exhausted = self.timeout_exhausted_checkpoint()
        published = human.retained(exhausted)
        self.assertIsNotNone(published)
        path = run / "state.json"
        saved = json.loads(path.read_text())
        saved["active_seconds"] = saved.get("active_seconds", 0) + 1
        path.write_text(json.dumps(saved))
        self.launch(
            [
                "--run-dir",
                str(run),
                "--resolver-request",
                published["request_id"],
                "--resolver-response",
                "provide_information",
                "--resolver-message",
                "Cause fixed",
                "--resolver-token",
                published["request_token"],
            ],
            2,
        )
        answered = self.assert_spent_end(run, exhausted)
        reborn = answered["resolver"]["human_escalations"][published["request_id"]]
        self.assertEqual("superseded", reborn["status"])

    def test_forged_machinery_response_cannot_reopen_a_spent_run(self):
        run, exhausted = self.timeout_exhausted_checkpoint()
        published = human.retained(exhausted)
        path = run / "state.json"
        saved = json.loads(path.read_text())
        saved["active_seconds"] = saved.get("active_seconds", 0) + 1
        path.write_text(json.dumps(saved))
        arguments = [
            "--run-dir",
            str(run),
            "--resolver-request",
            published["request_id"],
            "--resolver-response",
            "provide_information",
            "--resolver-message",
            "no",
            "--resolver-token",
            published["request_token"][:-4] + "beef",
        ]
        self.launch(arguments, 2)
        self.assert_spent_end(run, exhausted)
        before = path.read_bytes()
        self.launch(arguments, 2)
        self.assertEqual(before, path.read_bytes())

    def test_real_cli_grant_recovery_resumes_an_exhausted_timeout_run(self):
        run, exhausted = self.timeout_exhausted_checkpoint()
        published = human.retained(exhausted)
        self.assertEqual("operational_exhaustion", published["scope"])
        self.assertIn("--grant-recovery", published["request"]["decision_needed"])
        stages_before = len(exhausted["stages"])
        history = len(exhausted["automatic_timeout_recoveries"])
        # An explicit operator grant precedes the plain resume that closes a spent run.
        held = exhausted
        self.assertEqual(stages_before, len(held["stages"]))
        self.assertEqual(3, held["automatic_recoveries_since_resume"])
        self.assertIsNone(human.current(held))
        self.assertEqual(published, human.retained(held))
        self.launch(["--run-dir", str(run), "--resume-paused", "--grant-recovery", "1", "--no-chat"], 2)
        _, granted = self.saved()
        self.assertGreater(len(granted["stages"]), stages_before)
        # The grant took the streak from 3 to 2; the stage it let run then saved a valid report, which
        # starts a fresh streak (#1820) while the grant stays in the ledger.
        self.assertEqual(2, granted["recovery_grants"][-1]["remaining_count"])
        self.assertEqual(0, granted["automatic_recoveries_since_resume"])
        self.assertEqual(0, granted["consecutive_timeout_recoveries"])
        self.assertEqual(history, len(granted["automatic_timeout_recoveries"]))
        events = [event for event in granted["user_events"] if event.get("kind") == "recovery_grant"]
        self.assertEqual(1, len(events))
        self.assertEqual(1, events[0]["amount"])
        self.assertEqual(published["request_id"], events[0]["request_id"])
        self.assertEqual("superseded", granted["resolver"]["human_escalations"][published["request_id"]]["status"])
        self.assertNotEqual("PAUSED_TIMEOUT_RECOVERY", granted["status"])

    def test_grant_recovery_requires_a_timeout_exhausted_pause(self):
        run, stopped = self.stopped_operational_checkpoint()
        before = (run / "state.json").read_bytes()
        for resume in ("--resume-paused", "resume"):
            with self.subTest(resume=resume):
                result = self.launch([resume, "--run-dir", str(run), "--grant-recovery", "1", "--no-chat"], 2)
                self.assertIn("--grant-recovery requires a run paused for exhausted timeout recovery", result.stderr)
                self.assertEqual(before, (run / "state.json").read_bytes())

    def test_resume_word_grants_recovery_for_a_published_timeout_pause(self):
        run, paused = self.timeout_exhausted_checkpoint()
        self.assertEqual("WAITING_FOR_USER", paused["status"])
        probe = self.root / "resume-recovery-launches.jsonl"
        self.env["AUTOCODE_REGISTRY_LAUNCH_PROBE"] = str(probe)
        result = self.launch(["resume", "--run-dir", str(run), "--grant-recovery", "1", "--no-chat"], 2)
        self.assertIn("Recovery grant recorded: 1", result.stdout)
        self.assertTrue(probe.exists(), "the authorized recovery must reach the provider")

    def test_plain_resume_closes_the_spent_run_and_a_later_grant_cannot_reopen_it(self):
        run, paused = self.timeout_exhausted_checkpoint()
        probe = self.root / "ended-recovery-launches.jsonl"
        self.env["AUTOCODE_REGISTRY_LAUNCH_PROBE"] = str(probe)
        closed = self.launch(["resume", "--run-dir", str(run), "--no-chat"], 2)
        self.assertNotIn("Recovery grant recorded", closed.stdout)
        self.assert_spent_end(run, paused)
        before = (run / "state.json").read_bytes()
        result = self.launch(["resume", "--run-dir", str(run), "--grant-recovery", "1", "--no-chat"], 2)
        self.assertNotIn("Recovery grant recorded", result.stdout)
        self.assertFalse(probe.exists(), "An ended run cannot authorize another provider")
        self.assertEqual(before, (run / "state.json").read_bytes())

    def test_grant_accepts_corrected_timeouts_in_the_same_cli_invocation(self):
        run, exhausted = self.timeout_exhausted_checkpoint()
        published = human.retained(exhausted)
        probe = self.root / "corrected-timeout-launches.jsonl"
        self.env["AUTOCODE_REGISTRY_LAUNCH_PROBE"] = str(probe)
        result = self.launch(
            [
                "--run-dir",
                str(run),
                "--resume-paused",
                "--grant-recovery",
                "1",
                "--max-stage-seconds",
                "300",
                "--max-idle-seconds",
                "120",
                "--no-chat",
            ],
            2,
        )
        self.assertIn("Recovery grant recorded: 1", result.stdout)
        self.assertTrue(probe.exists(), "the corrected run must launch its next provider")
        saved = self.saved()[1]
        self.assertEqual(exhausted["automatic_timeout_recoveries"], saved["automatic_timeout_recoveries"])
        self.assertEqual(published["request_id"], saved["recovery_grants"][-1]["request_id"])
        self.assertEqual(2, saved["recovery_grants"][-1]["remaining_count"])

    def test_grant_records_corrected_limits_as_events_after_validating_the_request(self):
        run, exhausted = self.timeout_exhausted_checkpoint()
        result = self.launch(
            [
                "--run-dir",
                str(run),
                "--resume-paused",
                "--grant-recovery",
                "1",
                "--max-stage-seconds",
                "300",
                "--max-idle-seconds",
                "120",
                "--no-chat",
            ],
            2,
        )
        self.assertIn("Recovery grant recorded: 1", result.stdout)
        saved = self.saved()[1]
        raised = [row for row in saved["user_events"] if row.get("kind") == "limit_change"]
        self.assertEqual(("--max-stage-seconds", "--max-idle-seconds"), tuple(row["flag"] for row in raised))
        self.assertEqual("user_cli", raised[0]["actor"])
        # The grant validated the published request as issued, then carried these events in its
        # own single save (#2479); its event precedes them, and both are recorded (#2412).
        kinds = [row.get("kind") for row in saved["user_events"]]
        self.assertLess(kinds.index("recovery_grant"), kinds.index("limit_change"))

    def test_changing_limits_cannot_authorize_an_already_stale_grant(self):
        run, _ = self.timeout_exhausted_checkpoint()
        (self.project / "greet.py").write_text("# a different source after the request was issued\n")
        before = (run / "state.json").read_bytes()
        probe = self.root / "stale-grant-launches.jsonl"
        self.env["AUTOCODE_REGISTRY_LAUNCH_PROBE"] = str(probe)
        result = self.launch(
            [
                "--run-dir",
                str(run),
                "--resume-paused",
                "--grant-recovery",
                "1",
                "--max-stage-seconds",
                "300",
                "--max-idle-seconds",
                "120",
                "--no-chat",
            ],
            2,
        )
        self.assertIn(disposition.MESSAGE, result.stderr)
        self.assertFalse(probe.exists(), "a stale source binding must not launch a provider")
        self.assertFalse(self.saved()[1].get("recovery_grants"))
        # A refused grant is no settings write either (#2479): neither the corrected limits,
        # their limit_change events nor any allowance may reach the saved run.
        self.assertEqual(before, (run / "state.json").read_bytes())

    def test_grant_recovery_resumes_in_one_invocation_from_a_bare_timeout_pause(self):
        run, paused = self.timeout_exhausted_checkpoint(publish_request=False)
        self.assertIsNone(human.current(paused))
        stages_before = len(paused["stages"])
        result = self.launch(["--run-dir", str(run), "--resume-paused", "--grant-recovery", "1", "--no-chat"], 2)
        self.assertIn("Recovery grant recorded", result.stdout)
        _, granted = self.saved()
        self.assertGreater(len(granted["stages"]), stages_before)
        self.assertEqual(2, granted["recovery_grants"][-1]["remaining_count"])
        self.assertEqual(0, granted["automatic_recoveries_since_resume"], "the saved stage renews the streak (#1820)")
        self.assertEqual(1, len([event for event in granted["user_events"] if event.get("kind") == "recovery_grant"]))

    def test_real_cli_generic_answer_rejects_operational_request_without_changing_approval(self):
        run, paused = self.stopped_operational_checkpoint()
        published = human.retained(paused)
        question = published["questions"][0]["id"]
        before = (run / "state.json").read_bytes()
        result = self.launch(
            [
                "--run-dir",
                str(run),
                "--resolver-token",
                published["request_token"],
                "--answer",
                question + "=Extend the execution limit",
            ],
            2,
        )
        self.assertIn(disposition.MESSAGE, result.stderr)
        self.assertEqual(before, (run / "state.json").read_bytes())

    def test_real_cli_chat_operational_response_does_not_start_discovery_or_another_provider(self):
        run, before = self.stopped_operational_checkpoint()
        result = self.launch(
            ["--run-dir", str(run), "--chat"], 2, answers="Provider access restored; keep the approved scope\n"
        )
        run, saved = self.saved()
        self.assertIn(disposition.MESSAGE, result.stdout + result.stderr)
        self.assertTrue(runner.goals.approved(saved))
        self.assertEqual(before["goal_contract"], saved["goal_contract"])
        self.assert_attempts_preserved(before, saved)
        self.assertNotEqual("draft_plan", saved["next_stage"])
        self.assertIsNone(human.current(saved))
        self.assertFalse(saved["resolver"].get("human_response_resolutions"))
        stages = copy.deepcopy(saved["stages"])
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 2)
        held = self.saved()[1]
        self.assertEqual(saved["goal_contract"], held["goal_contract"])
        self.assertEqual(stages, held["stages"])

    def test_explicit_limit_change_preserves_approval_and_does_not_launch_a_provider(self):
        run, paused = self.stopped_operational_checkpoint()
        limit = int(paused["settings"]["limits"].get("max_seconds") or 0) + 3600
        self.launch(["--run-dir", str(run), "--max-seconds", str(limit), "--show-goal"], 0)
        changed = self.saved()[1]
        for key in ("goal_contract", "planning", "failure_history", "active_seconds", "next_stage"):
            self.assertEqual(paused.get(key), changed.get(key), key)
        self.assert_attempts_preserved(paused, changed)
        self.assertTrue(runner.goals.approved(changed))
        self.assertEqual(limit, changed["settings"]["limits"]["max_seconds"])
        self.assertEqual(limit, changed["configuration_changes"][-1]["selected"]["limits"]["max_seconds"])
        self.assertIsNone(human.current(changed))

    def test_real_cli_operational_response_does_not_replan_or_reset_limits(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        self.env["AUTOCODE_FIXTURE_QUOTA_STAGE"] = "review_completion"
        self.launch(["Build greeting", "--chat"], 2, answers="CLI\nyes\n")
        run, paused = self.saved()
        published = human.current(paused)
        self.assertIsNotNone(published)
        self.assertEqual("operational_exhaustion", published["scope"])
        path = run / "state.json"
        before = path.read_bytes()
        args = [
            "--run-dir",
            str(run),
            "--resolver-request",
            published["request_id"],
            "--resolver-response",
            "provide_information",
            "--resolver-message",
            "Provider issue inspected",
        ]
        self.launch([*args, "--resolver-token", "wrong"], 2)
        self.assertEqual(before, path.read_bytes())
        self.launch([*args, "--resolver-token", published["request_token"]], 0)
        _, answered = self.saved()
        self.assertEqual(paused["goal_contract"], answered["goal_contract"])
        self.assertEqual(paused.get("failure_history"), answered.get("failure_history"))
        self.assertEqual(paused.get("planning"), answered.get("planning"))
        self.assertEqual(paused["active_seconds"], answered["active_seconds"])
        self.assertEqual(paused["stages"], answered["stages"])
        self.assertIsNone(human.current(answered))
        self.assertNotIn("pending_human_response", answered["resolver"])
        resolution = answered["resolver"]["human_response_resolutions"][published["request_id"]]
        self.assertEqual("user_cli", resolution["response"]["actor"])
        self.assertEqual("Provider issue inspected", resolution["response"]["text"])
        count = len(answered["resolver"]["human_escalations"])
        self.launch(["--run-dir", str(run), "--resume-paused", "--no-chat"], 2)
        _, held = self.saved()
        self.assertEqual(count, len(held["resolver"]["human_escalations"]))
        self.assertEqual(answered["stages"], held["stages"])
        self.assertEqual(answered.get("failure_history"), held.get("failure_history"))
