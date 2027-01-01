"""A role's quota runs out: the CLI asks the person for a model, applies it and records it (#184).

Real CLI processes with the fake Codex provider; its Tester quota is used up only on
gpt-5.6-sol, so a Tester that runs again on that model would stop again. A content-filter
finish that exits 0 runs the fake OpenCode instead (#464). No sleeps, no live models.
"""

import argparse
import contextlib
import io
import json
import re
import shutil
import unittest
from pathlib import Path
from unittest import mock

import autocode as runner
import autocode_action_resolver as action_resolver
import autocode_operational_disposition as disposition
import autocode_quota_route as quota_route
import autocode_resolver_human as human
from autocode_taskrun import TaskRun, TaskRunError

from . import test_subprocess
from .operational_fixtures import assert_view_blocked

ADVERTISED_FLAGS = re.compile(r"(--[a-z][a-z0-9-]*)")
OTHER_MODEL = "gpt-6-luna"


class QuotaRouteCliTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def quota_stop(self, *flags, model="gpt-5.6-sol", stage="tester"):
        self.env.update(
            AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_QUOTA_STAGE=stage, AUTOCODE_FIXTURE_QUOTA_MODEL=model
        )
        self.launch(["Build greeting", "--chat", *flags], 2, answers="CLI\nyes\n")
        self.run_dir, state = self.saved()
        self.args = ["--run-dir", str(self.run_dir)]
        return state

    def view(self):
        return json.loads(self.launch([*self.args, "--status"], 0).stdout)["view"]

    def model_stages(self, state):
        return [row for row in state["stages"] if not row.get("runner_owned")]

    @staticmethod
    def model_of(record):
        command = record.get("command") or []
        return command[command.index("--model") + 1] if "--model" in command else None

    def test_an_update_to_autocode_leaves_the_quota_question_answerable(self):
        """2026-12-31 live run: updating AutoCode expired a provider budget question; the view offered
        only a refresh (--no-chat), which printed "AutoResolver retained the operational request" and
        changed nothing, so every continue made no progress. The refresh reissues the same question."""
        self.quota_stop()
        updated = self.root / "updated-autocode"
        shutil.copytree(Path(runner.__file__).resolve().parent, updated, ignore=shutil.ignore_patterns("__pycache__"))
        with (updated / "autocode_roles.py").open("a") as module:
            module.write("\n# an update to AutoCode\n")
        self.entry = [self.entry[0], str(updated / "autocode.py")]
        stale = self.view()
        self.assertEqual(("RESOLVER_PENDING", "continue"), (stale["status"], stale["needs"]["kind"]))
        result = self.launch([*self.args, "--no-chat"], 2)
        self.assertNotIn("retained the operational request", result.stdout)
        refreshed = self.view()
        self.assertEqual(("WAITING_FOR_USER", "answer"), (refreshed["status"], refreshed["needs"]["kind"]))
        self.assertEqual(["route-tester"], [question["id"] for question in refreshed["needs"]["questions"]])
        result = self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL], 0)
        self.assertIn("Saved; no agent launched", result.stdout)
        _, answered = self.saved()
        self.assertEqual(OTHER_MODEL, answered["settings"]["roles"]["tester"]["model"])

    def test_quota_stop_asks_for_a_model_and_continues_on_the_named_one(self):
        paused = self.quota_stop()
        published = human.current(paused)
        self.assertEqual("operational_exhaustion", published["scope"])
        self.assertEqual(["route-tester"], [question["id"] for question in published["questions"]])
        need = self.view()["needs"]
        self.assertEqual(
            {
                "question_id": "route-tester",
                "role": "tester",
                "job": "Tester",
                "current_model": "gpt-5.6-sol",
                "engine": "codex",
                "cause": "quota",
                "stopped_model": "gpt-5.6-sol",
            },
            need["route"],
        )
        self.assertTrue(need["questions"][0]["question"].startswith("Tester's quota is exhausted"))
        surfaces = [paused["stop_reason"], published["request"]["decision_needed"], *published["request"]["options"]]
        flags = {flag for text in surfaces for flag in ADVERTISED_FLAGS.findall(text)}
        self.assertTrue(
            {"--answer", "--resolver-token", "--resume-paused", "--abandon-stage", "--tester-model"} <= flags
        )
        known = set(ADVERTISED_FLAGS.findall(self.launch(["--help-all"], 0).stdout))
        self.assertEqual(set(), flags - known, "a stop must never advertise a flag the CLI does not have")
        state_file = self.run_dir / "state.json"
        before = state_file.read_bytes()

        # Rejected answers leave the run paused and the request open.
        no_default = "A model question has no default to delegate"
        for args, message in (
            (["--answer", "route-tester=gpt-5.6-terra"], "Cross-model verification violated"),
            (["--answer", "route-tester=openai/gpt-6-luna"], "Tester uses a bare Codex model name"),
            (["--answer", "route-tester=gpt-5.6-sol"], "The Tester already uses gpt-5.6-sol"),
            (["--answer", "route-builder=" + OTHER_MODEL], "not the model question"),
            (
                ["--answer", "route-tester=" + OTHER_MODEL, "--resolver-token", "stale"],
                "requires the exact current AutoResolver request and token",
            ),
            (["--delegate", "route-tester"], no_default),
            (["--answer", "route-tester=" + OTHER_MODEL, "--delegate", "route-tester"], no_default),
        ):
            with self.subTest(args=args):
                result = self.launch([*self.args, *args], 2)
                self.assertIn(message, result.stderr)
                self.assertEqual(before, state_file.read_bytes())
        result = self.launch([*self.args, "--delegate-all", "--review-token", "any"], 2)
        self.assertIn("AutoResolver retained the operational request", result.stdout)
        _, still = self.saved()
        self.assertEqual("gpt-5.6-sol", still["settings"]["roles"]["tester"]["model"])
        self.assertEqual(["route-tester"], [q["id"] for q in human.current(still)["questions"]])

        result = self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL], 0)
        self.assertIn("Saved; no agent launched", result.stdout)
        _, answered = self.saved()
        self.assertEqual(
            len(self.model_stages(paused)) + 1,
            len(self.model_stages(answered)),
            "the stopped attempt is set aside, not replayed",
        )
        self.assertTrue(self.model_stages(answered)[-1]["abandoned"])
        self.assertEqual("PAUSED_STAGE_ABANDONED", answered["status"])
        self.assertEqual("tester", answered["next_stage"])
        self.assertNotIn("tester", answered["sessions"])
        self.assertIsNone(human.current(answered))
        self.assertEqual("consumed", answered["resolver"]["human_escalations"][published["request_id"]]["status"])
        view = self.view()
        route = view["routes"]["tester"]
        self.assertEqual(
            (OTHER_MODEL, "codex", "quota_assigned"),
            (route["model"], route["engine"], route["origin"]),
            "the route record names the model a person chose at the stop",
        )
        [assignment] = view["route_assignments"]
        self.assertEqual(
            ("tester", "gpt-5.6-sol", OTHER_MODEL, "tester", "answer", "user_cli", "PAUSED_BUDGET"),
            tuple(assignment[key] for key in ("role", "from", "to", "stage", "via", "actor", "pause_status")),
        )
        self.assertTrue(assignment["at"])
        self.assertTrue(assignment["events"].endswith("validator-01.jsonl"))
        self.assertEqual("continue", view["needs"]["kind"])  # the person chose; resuming is AutoCode's (#4358)

        self.launch([*self.args, "--resume-paused", "--no-chat"], 0)
        _, done = self.saved()
        self.assertEqual("TASK_COMPLETE", done["status"])
        testers = [row for row in self.model_stages(done) if row["stage"] == "tester"]
        self.assertEqual(["gpt-5.6-sol", OTHER_MODEL], [self.model_of(row) for row in testers])

    def test_resume_with_the_role_model_flag_records_the_assignment(self):
        paused = self.quota_stop()
        attempt = runner.attempt_id(paused["active_stage"])
        self.launch([*self.args, "--abandon-stage", attempt], 0)
        # A model the launch refuses never runs, so it is not recorded as the route.
        result = self.launch([*self.args, "--resume-paused", "--tester-model", "gpt-5.6-terra", "--no-chat"], 2)
        self.assertIn("Cross-model verification violated", result.stdout + result.stderr)
        self.assertEqual([], self.view()["route_assignments"])
        self.launch([*self.args, "--resume-paused", "--tester-model", OTHER_MODEL, "--no-chat"], 0)
        _, done = self.saved()
        self.assertEqual("TASK_COMPLETE", done["status"])
        [assignment] = self.view()["route_assignments"]
        self.assertEqual(
            ("tester", "gpt-5.6-sol", OTHER_MODEL, "resume_flag", attempt),
            tuple(assignment[key] for key in ("role", "from", "to", "via", "attempt_id")),
        )

    def test_the_role_model_flag_alone_is_refused_while_the_attempt_is_uncertain(self):
        paused = self.quota_stop()
        attempt = runner.attempt_id(paused["active_stage"])
        state_file = self.run_dir / "state.json"
        before = state_file.read_bytes()
        result = self.launch([*self.args, "--resume-paused", "--tester-model", OTHER_MODEL, "--no-chat"], 2)
        self.assertIn("stopped on quota is still uncertain", result.stderr)
        self.assertIn(f"--abandon-stage {attempt}", result.stderr)
        # The pending request asks route-tester, so the answer the CLI takes there is offered too.
        self.assertIn("--answer route-tester=MODEL --resolver-token - (reads AUTOCODE_RESOLVER_TOKEN)", result.stderr)
        self.assertEqual(before, state_file.read_bytes())
        # Naming the model and setting the attempt aside in one invocation is the advertised order.
        self.launch([*self.args, "--abandon-stage", attempt, "--tester-model", OTHER_MODEL], 0)
        _, saved = self.saved()
        self.assertEqual(OTHER_MODEL, saved["settings"]["roles"]["tester"]["model"])
        [assignment] = self.view()["route_assignments"]
        self.assertEqual(
            ("gpt-5.6-sol", OTHER_MODEL, "resume_flag", attempt),
            tuple(assignment[key] for key in ("from", "to", "via", "attempt_id")),
        )

    def test_a_token_stranded_by_a_workspace_edit_still_answers(self):
        paused = self.quota_stop()
        shown = paused["resolver_human_request"]["request_token"]
        (self.project / "notes.txt").write_text("edited while paused\n")
        result = self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL, "--resolver-token", shown], 0)
        self.assertIn("Saved; no agent launched", result.stdout)
        _, answered = self.saved()
        self.assertEqual(OTHER_MODEL, answered["settings"]["roles"]["tester"]["model"])
        [assignment] = self.view()["route_assignments"]
        self.assertNotEqual(
            paused["resolver_human_request"]["request_id"],
            assignment["request_id"],
            "the answer applies to the request re-bound to the edited workspace",
        )

    def test_setting_the_attempt_aside_keeps_the_reasoning_effort(self):
        # gpt-6-sol at high is a rung of the Tester's escalation ladder; a quota stop must not climb it.
        paused = self.quota_stop("--tester-model", "gpt-6-sol", "--tester-reasoning-effort", "high", model="gpt-6-sol")
        self.assertEqual(
            {"model": "gpt-6-sol", "reasoning_effort": "high"},
            {key: paused["settings"]["roles"]["tester"][key] for key in ("model", "reasoning_effort")},
        )
        self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL], 0)
        _, answered = self.saved()
        self.assertEqual(
            {"model": OTHER_MODEL, "reasoning_effort": "high"},
            {key: answered["settings"]["roles"]["tester"][key] for key in ("model", "reasoning_effort")},
        )
        self.assertEqual(
            [], [event for event in answered.get("reasoning_escalations", []) if event["role"] == "tester"]
        )

    def taskrun_assignment(self, options):
        self.quota_stop()
        run = TaskRun(
            self.project,
            self.run_dir,
            command=tuple(self.entry),
            options=options,
            env=self.env,
            timeout=60,
        )
        self.assertEqual("tester", run.status()["needs"]["route"]["role"])
        with self.assertRaisesRegex(TaskRunError, "Cross-model verification violated"):
            run.assign_model("tester", "gpt-5.6-terra")
        self.assertEqual(options, run.options, "a rejected answer preserves the client options")
        view = run.assign_model("tester", OTHER_MODEL)
        self.assertEqual(OTHER_MODEL, view["routes"]["tester"]["model"])
        view = run.resume_paused()
        self.assertTrue(view["done"], view["needs"])
        self.assertEqual([OTHER_MODEL], [row["to"] for row in view["route_assignments"]])
        self.assertEqual(OTHER_MODEL, view["routes"]["tester"]["model"])
        return run

    def test_taskrun_assigns_the_model_and_does_not_pass_the_old_one_back(self):
        run = self.taskrun_assignment(("--tester-model", "gpt-5.6-sol"))
        self.assertEqual(("--tester-model", OTHER_MODEL), run.options)

    def test_taskrun_equals_model_flag_resumes_only_on_the_assigned_model(self):
        run = self.taskrun_assignment(("--tester-model=gpt-5.6-sol",))
        self.assertEqual(("--tester-model=" + OTHER_MODEL,), run.options)

    def test_a_run_nobody_answers_stays_paused_on_the_same_question(self):
        paused = self.quota_stop()
        for extra in (["--no-chat"], ["--resume-paused", "--no-chat"]):
            with self.subTest(extra=extra):
                self.launch([*self.args, *extra], 2)
                _, held = self.saved()
                self.assertEqual(self.model_stages(paused), self.model_stages(held))
                self.assertEqual(paused["active_stage"], held["active_stage"])
                self.assertEqual(["route-tester"], [q["id"] for q in human.current(held)["questions"]])
                self.assertEqual([], self.view()["route_assignments"])

    def test_other_stops_ask_no_model_and_still_refuse_answers(self):
        # The same Tester stop with a capacity error instead of a used-up quota: no model is asked for.
        # Once AutoCode's own capacity retries are spent it stops with nothing to answer (#3682).
        self.env["AUTOCODE_FIXTURE_QUOTA_MESSAGE"] = "Selected model is at capacity"
        self.quota_stop()
        view = self.view()
        assert_view_blocked(self, view, view["status"])
        self.assertNotEqual("PAUSED_BUDGET", view["status"])
        result = self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL], 2)
        self.assertIn("Input rejected: " + disposition.MESSAGE, result.stderr)
        self.assertEqual("gpt-5.6-sol", self.saved()[1]["settings"]["roles"]["tester"]["model"])
        self.assertEqual([], self.view()["route_assignments"])

    def test_a_used_up_plan_sent_as_a_429_asks_for_a_model(self):
        # Z.AI's used-up plan as OpenCode reported it live (2026-10-05): an HTTP 429 that never says
        # "quota". It paused as a rate limit and the Completion Reviewer's model was never asked for.
        self.env["AUTOCODE_FIXTURE_QUOTA_ERROR"] = json.dumps(
            {
                "name": "APIError",
                "data": {
                    "message": "Weekly/Monthly Limit Exhausted. Your limit will reset at 2026-10-09 10:51:41",
                    "statusCode": 429,
                    "isRetryable": True,
                },
            }
        )
        paused = self.quota_stop(stage="review_completion")
        self.assertIn("--answer route-completion=MODEL", paused["stop_reason"])
        need = self.view()["needs"]
        self.assertEqual(
            ("route-completion", "Completion Reviewer", "quota", "gpt-5.6-sol"),
            tuple(need["route"][key] for key in ("question_id", "job", "cause", "stopped_model")),
        )
        self.assertEqual(["route-completion"], [question["id"] for question in need["questions"]])
        self.launch([*self.args, "--answer", "route-completion=" + OTHER_MODEL], 0)
        [assignment] = self.view()["route_assignments"]
        self.assertEqual(
            ("completion", "gpt-5.6-sol", OTHER_MODEL, "PAUSED_BUDGET"),
            tuple(assignment[key] for key in ("role", "from", "to", "pause_status")),
        )

    def test_a_spent_api_credit_sent_as_a_400_asks_for_a_model(self):
        # Anthropic's used-up API credit as Kilo reported it live (2026-11-16): an HTTP 400 that is not
        # retryable and never says "quota". Six runs paused as uncertain and asked a person to reconcile
        # the attempt; the stopped job's model was never asked for.
        message = (
            "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to "
            "upgrade or purchase credits."
        )
        self.env["AUTOCODE_FIXTURE_QUOTA_ERROR"] = json.dumps(
            {
                "name": "APIError",
                "data": {
                    "message": message,
                    "statusCode": 400,
                    "isRetryable": False,
                    "responseBody": json.dumps(
                        {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
                    ),
                },
            }
        )
        paused = self.quota_stop()
        self.assertIn("--answer route-tester=MODEL", paused["stop_reason"])
        need = self.view()["needs"]
        self.assertEqual(
            ("route-tester", "Tester", "quota", "gpt-5.6-sol"),
            tuple(need["route"][key] for key in ("question_id", "job", "cause", "stopped_model")),
        )
        self.assertEqual(["route-tester"], [question["id"] for question in need["questions"]])
        self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL], 0)
        [assignment] = self.view()["route_assignments"]
        self.assertEqual(
            ("tester", "gpt-5.6-sol", OTHER_MODEL, "PAUSED_BUDGET"),
            tuple(assignment[key] for key in ("role", "from", "to", "pause_status")),
        )

    def test_a_content_filter_refusal_names_the_model_and_continues_on_another(self):
        # The same Tester stop, refused by the provider's content filter on gpt-5.6-sol only.
        self.env["AUTOCODE_FIXTURE_QUOTA_MESSAGE"] = "The response was blocked by the provider's content filter"
        paused = self.quota_stop()
        self.assertIn(
            "Tester: the provider's content filter refused the response on gpt-5.6-sol", paused["stop_reason"]
        )
        self.assertIn("--answer route-tester=MODEL", paused["stop_reason"])
        need = self.view()["needs"]
        self.assertEqual(
            ("route-tester", "content_filter", "gpt-5.6-sol"),
            tuple(need["route"][key] for key in ("question_id", "cause", "stopped_model")),
        )
        self.assertTrue(
            need["questions"][0]["question"].startswith("Tester's model was refused by its provider's content filter")
        )
        self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL], 0)
        [assignment] = self.view()["route_assignments"]
        self.assertEqual(
            ("gpt-5.6-sol", OTHER_MODEL, "PAUSED_CONTENT_FILTER"),
            tuple(assignment[key] for key in ("from", "to", "pause_status")),
        )
        self.launch([*self.args, "--resume-paused", "--no-chat"], 0)
        _, done = self.saved()
        self.assertEqual("TASK_COMPLETE", done["status"])
        testers = [row for row in self.model_stages(done) if row["stage"] == "tester"]
        self.assertEqual(
            ["gpt-5.6-sol", OTHER_MODEL], [self.model_of(row) for row in testers], "the refused model is never replayed"
        )

    def test_a_named_model_without_the_saved_level_runs_at_the_nearest_level_it_offers(self):
        # #3120: the person's stage choice saved medium for the refused model; the model AutoCode then
        # offered declares low, high and max (GLM 5.3's levels), and the answer naming it was refused.
        self.env["AUTOCODE_FIXTURE_QUOTA_MESSAGE"] = "The response was blocked by the provider's content filter"
        self.quota_stop()
        state_file = self.run_dir / "state.json"
        saved = json.loads(state_file.read_text())
        settings = saved["settings"]
        settings["roles"]["tester"]["reasoning_effort"] = "medium"
        settings.setdefault("effort_origins", {})["tester"] = "stage_choice"
        settings["declared_variants"] = {OTHER_MODEL: ["low", "high", "max"]}
        state_file.write_text(json.dumps(saved))

        answered = self.launch([*self.args, "--answer", "route-tester=" + OTHER_MODEL], 0)
        self.assertNotIn("Input rejected", answered.stderr)
        [assignment] = self.view()["route_assignments"]
        self.assertEqual(
            ("gpt-5.6-sol", OTHER_MODEL, "medium", "high"),
            (assignment["from"], assignment["to"], assignment["effort"]["from"], assignment["effort"]["to"]),
        )
        self.assertIn("does not offer it", assignment["effort"]["reason"])

        self.launch([*self.args, "--resume-paused", "--no-chat"], 0)
        _, done = self.saved()
        self.assertEqual("TASK_COMPLETE", done["status"])
        tester = [row for row in self.model_stages(done) if row["stage"] == "tester"][-1]
        self.assertEqual((OTHER_MODEL, "high"), (self.model_of(tester), tester["reasoning_effort"]))
        choice = tester["effort_choice"]
        choice = choice.get("route_answer_fit", choice)
        self.assertEqual(
            ("high", "medium", OTHER_MODEL, "route_answer_fit"),
            (choice["level"], choice["saved"], choice["model"], choice["reason"]),
        )

    def answer_in_process(self, model, opencode=None):
        """answer_quota_question on the saved state, as the CLI calls it; (exit code, stderr, saved bytes)."""
        state = json.loads((self.run_dir / "state.json").read_text())

        class Runner:
            def __getattr__(self, name):
                return getattr(runner, name)

        host = Runner()
        host.opencode = opencode or runner.opencode
        args = argparse.Namespace(
            answer=["route-tester=" + model],
            delegate=[],
            delegate_all=False,
            resolver_token=state["resolver_human_request"]["request_token"],
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            code = action_resolver.answer_quota_question(host, args, state, self.run_dir, self.project)
        return code, stderr.getvalue()

    def test_a_model_opencode_does_not_list_is_refused(self):
        self.quota_stop()
        before = (self.run_dir / "state.json").read_bytes()

        class Catalogue:
            CONFIGURED = False

            @staticmethod
            def check_models(roles, workspace=None):
                raise RuntimeError("Models unavailable: " + ", ".join(r["model"] for r in roles.values()))

        with mock.patch.object(quota_route, "engine", return_value="opencode"):
            code, stderr = self.answer_in_process("openai/gpt-6-luna", opencode=Catalogue)
        self.assertEqual(2, code)
        self.assertIn("Input rejected: Models unavailable: openai/gpt-6-luna", stderr)
        self.assertEqual(before, (self.run_dir / "state.json").read_bytes())
        self.assertEqual(["route-tester"], [q["id"] for q in human.current(self.saved()[1])["questions"]])

    def test_an_attempt_that_is_no_longer_the_stopped_one_is_not_answered(self):
        paused = self.quota_stop()
        before = (self.run_dir / "state.json").read_bytes()
        stopped = quota_route.stopped_attempt(paused, failure_status=runner.support.failure_status)
        for attempt in (None, {**stopped, "active": False}, {**stopped, "role": "builder"}):
            with self.subTest(attempt=attempt), mock.patch.object(quota_route, "stopped_attempt", return_value=attempt):
                code, stderr = self.answer_in_process(OTHER_MODEL)
                self.assertEqual(2, code)
                self.assertIn("no longer current", stderr)
                self.assertEqual(before, (self.run_dir / "state.json").read_bytes())


class ContentFilterFinishCliTests(unittest.TestCase):
    """An OpenCode Builder whose last step finished ``content-filter`` and exited 0, with no error event (#464).

    The fake OpenCode refuses only the Builder on its first model, so a Builder that ran again on that
    model would stop again. Before #464 this was an uncertain stop that asked for no model."""

    new_run_engine_args = ("--engine", "opencode")
    refused = "openai/gpt-5.6-terra"
    other = "openai/gpt-6-luna"

    def setUp(self):
        test_subprocess.SubprocessFlow.setUp(self)
        provider = self.root / "fixture-bin" / "opencode"
        shutil.copy2(Path(test_subprocess.__file__).resolve().parents[1] / "tools" / "fake_opencode.py", provider)
        provider.chmod(0o755)
        from .opencode_fixture_cli import entrypoint

        self.entry = entrypoint(self.entry)
        self.env.update(
            AUTOCODE_FIXTURE_MODE="no-human",
            AUTOCODE_FIXTURE_CONTENT_FILTER_STAGE="builder",
            AUTOCODE_FIXTURE_CONTENT_FILTER_MODEL=self.refused,
        )

    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    model_of = staticmethod(QuotaRouteCliTests.model_of)

    def test_the_refused_builder_is_asked_for_another_model_and_continues_on_it(self):
        self.launch(
            [
                "Build a greeting tool",
                "--chat",
                "--no-auto-select",
                "--builder-model",
                self.refused,
                "--tester-model",
                "zai-coding-plan/glm-5.3",
                "--completion-model",
                "zai-coding-plan/glm-5.3",
            ],
            2,
            answers="CLI\nyes\n",
        )
        run_dir, paused = self.saved()
        args = ["--run-dir", str(run_dir)]
        published = human.current(paused)
        self.assertEqual(
            ("operational_exhaustion", ["route-builder"]),
            (published["scope"], [question["id"] for question in published["questions"]]),
            paused["stop_reason"],
        )
        self.assertEqual(0, paused["active_stage"]["exit_code"])
        self.assertIn(
            f"Builder: the provider's content filter refused the response on {self.refused} "
            "(content_filter: OpenCode's last step finished with reason content-filter)",
            paused["stop_reason"],
        )
        self.assertIn("--answer route-builder=MODEL", paused["stop_reason"])
        view = json.loads(self.launch([*args, "--status"], 0).stdout)["view"]
        self.assertEqual(
            ("route-builder", "content_filter", self.refused),
            tuple(view["needs"]["route"][key] for key in ("question_id", "cause", "stopped_model")),
        )
        self.launch([*args, "--answer", f"route-builder={self.other}"], 0)
        [assignment] = json.loads(self.launch([*args, "--status"], 0).stdout)["view"]["route_assignments"]
        self.assertEqual(
            ("builder", self.refused, self.other, "PAUSED_CONTENT_FILTER"),
            tuple(assignment[key] for key in ("role", "from", "to", "pause_status")),
        )
        self.launch([*args, "--resume-paused", "--no-chat"], 0)
        _, done = self.saved()
        self.assertEqual("TASK_COMPLETE", done["status"])
        builders = [row for row in done["stages"] if row["stage"] == "builder" and not row.get("runner_owned")]
        self.assertEqual(
            [self.refused, self.other], [self.model_of(row) for row in builders], "the refused model is never replayed"
        )

    def test_the_refused_builder_switches_across_vendors_and_completes_on_its_own(self):
        self.launch(["Build a greeting tool", "--chat", "--builder-model", self.refused], 0, answers="CLI\nyes\n")
        _, done = self.saved()
        self.assertEqual("TASK_COMPLETE", done["status"])
        builders = [row for row in done["stages"] if row["stage"] == "builder" and not row.get("runner_owned")]
        self.assertEqual([self.refused, "zai-coding-plan/glm-5.3"], [self.model_of(row) for row in builders])
        self.assertTrue(done["settings"]["roles"]["tester"]["model"].startswith("openai/"))
        self.assertTrue(done["settings"]["roles"]["completion"]["model"].startswith("openai/"))


if __name__ == "__main__":
    unittest.main()
