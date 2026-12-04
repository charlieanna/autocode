"""A quota stop asks the person for a model; the answer is validated and recorded (#184). Pure functions."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_builder_policy as builder_policy
import autocode_dispatch as dispatch
import autocode_progress_view as progress_view
import autocode_quota_route as quota_route
import autocode_resolver_recovery as resolver_recovery
import autocode_run_view as run_view
import autocode_support as support

QUOTA = {"type": "error", "error": {"message": "subscription usage limit reached"}}
CAPACITY = {"type": "error", "error": {"message": "Selected model is at capacity"}}
RATE = {"type": "turn.failed", "error": {"message": "rate limit reached (429)"}}
REFUSED = {"type": "error", "error": {"name": "ContentFilterError", "message": "blocked by the content filter"}}

# Z.AI's used-up plan, as OpenCode 1.18.33 reported it live on 2026-10-05: an HTTP 429 that never says "quota".
PLAN_LIMIT = {
    "type": "error",
    "error": {
        "name": "APIError",
        "data": {
            "message": "Weekly/Monthly Limit Exhausted. Your limit will reset at 2026-10-09 10:51:41",
            "statusCode": 429,
            "isRetryable": True,
        },
    },
}


def api_error(message, status=429):
    return {
        "type": "error",
        "error": {"name": "APIError", "data": {"message": message, "statusCode": status, "isRetryable": True}},
    }


class QuotaRouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def state(self, error=QUOTA, *, stage="tester", role="tester", tester="gpt-5.6-sol", engine="codex"):
        events = self.root / "validator-01.jsonl"
        events.write_text(json.dumps({"type": "thread.started", "thread_id": "t"}) + "\n" + json.dumps(error) + "\n")
        return {
            "status": "WAITING_FOR_USER",
            "settings": {
                "engine": engine,
                "roles": {
                    "builder": {"model": "zai-coding-plan/glm-5.3" if engine == "opencode" else "gpt-5.6-terra"},
                    "tester": {"model": tester},
                    "completion": {"model": "gpt-6-astra"},
                },
            },
            "sessions": {"tester": "old-session", "builder": "builder-session"},
            "active_stage": {
                "stage": stage,
                "role": role,
                "iteration": 1,
                "output": str(self.root / "validator-01.json"),
                "events": str(events),
            },
        }

    def stopped(self, state):
        return quota_route.stopped_attempt(state, failure_status=support.failure_status)

    def validate(self, state, model, role="tester", configured_tool=False):
        quota_route.validate(
            state, role, model, configured_tool=configured_tool, cross_check=dispatch.enforce_cross_model_verification
        )

    def test_the_view_names_the_provider_the_opencode_engine_roles_launch_through(self):
        """#717: an additive status-view field; Codex runs' saved provider "opencode" is vestigial."""
        codex = self.state(engine="codex")
        codex["settings"]["provider"] = "opencode"
        self.assertIsNone(quota_route.provider(codex))
        claude = self.state(engine="opencode")
        claude["settings"]["provider"] = "claude"
        self.assertEqual("claude", quota_route.provider(claude))
        self.assertEqual("claude", run_view.view(claude)["provider"])
        default = self.state(engine="opencode")
        self.assertEqual("opencode", quota_route.provider(default))
        self.assertIsNone(quota_route.provider({"settings": {}}))
        self.assertIsNone(quota_route.provider({}))

    def test_quota_question_names_the_job_and_has_no_default(self):
        state = self.state()
        attempt = self.stopped(state)
        self.assertEqual(
            {"role": "tester", "stage": "tester", "attempt_id": "001/validator-01", "active": True},
            {key: attempt[key] for key in ("role", "stage", "attempt_id", "active")},
        )
        asked = quota_route.question(state, attempt)
        self.assertEqual("route-tester", asked["id"])
        self.assertTrue(asked["question"].startswith("Tester's quota is exhausted"))
        self.assertEqual(
            ("", [], False, "quota"),
            (asked["proposed_default"], asked["options"], asked["delegable"], asked["category"]),
        )
        self.assertEqual("gpt-5.6-sol", asked["current_model"])
        advice = quota_route.advice(asked, attempt["attempt_id"])
        self.assertIn("--answer route-tester=MODEL --resolver-token - (reads AUTOCODE_RESOLVER_TOKEN)", advice)
        self.assertIn("--abandon-stage 001/validator-01, then --resume-paused --tester-model MODEL", advice)

    def test_an_output_limit_question_names_the_cap_and_offers_the_other_configured_models(self):
        # The remedy for "reasoning and report text shared the response output limit" is
        # a larger cap or another model; the question had been naming neither.
        state = self.state(engine="opencode", tester="zai-coding-plan/glm-5.3")
        state["settings"]["roles"]["builder"]["model"] = "xiaomi-token-plan-sgp/mimo-v2.6-pro"
        state["settings"]["roles"]["completion"]["model"] = "alibaba-token-plan/deepseek-v4-pro"
        attempt = {
            "role": "tester",
            "stage": "tester",
            "attempt_id": "001/validator-01",
            "model": "zai-coding-plan/glm-5.3",
            "pause_status": quota_route.OUTPUT_STATUS,
            "output_token_cap": {
                "set_by": "autocode",
                "tokens": 64000,
                "variable": "KILO_EXPERIMENTAL_OUTPUT_TOKEN_MAX",
            },
        }
        asked = quota_route.question(state, attempt, cross_check=dispatch.enforce_cross_model_verification)
        self.assertEqual("output_limit", asked["cause"])
        self.assertTrue(asked["question"].startswith("Tester's response exhausted its output limit"))
        self.assertIn("64000 tokens, reasoning included", asked["why"])
        self.assertIn("KILO_EXPERIMENTAL_OUTPUT_TOKEN_MAX", asked["why"])
        self.assertIn("set KILO_EXPERIMENTAL_OUTPUT_TOKEN_MAX to a larger number of tokens", asked["why"])
        self.assertIn("alibaba-token-plan/deepseek-v4-pro", asked["candidates"])
        self.assertFalse(asked["delegable"])

    def test_an_output_limit_question_without_a_recorded_cap_still_asks_for_a_model(self):
        state = self.state(engine="opencode", tester="zai-coding-plan/glm-5.3")
        attempt = {
            "role": "tester",
            "stage": "tester",
            "attempt_id": "001/validator-01",
            "model": "zai-coding-plan/glm-5.3",
            "pause_status": quota_route.OUTPUT_STATUS,
        }
        asked = quota_route.question(state, attempt)
        self.assertEqual("output_limit", asked["cause"])
        self.assertNotIn("output-limit setting", asked["why"])
        self.assertNotIn("candidates", asked)

    def test_an_output_limit_stop_lists_same_account_models_the_answer_path_accepts(self):
        # #2870: the cap is the model's, not a provider refusal; the gate excluded
        # same-account models while validate() accepted zai-coding-plan/glm-5.3-flash.
        state = self.state(engine="opencode", tester="zai-coding-plan/glm-5.3")
        state["settings"]["roles"]["builder"]["model"] = "xiaomi-token-plan-sgp/mimo-v2.6-pro"
        state["settings"]["roles"]["completion"]["model"] = "zai-coding-plan/glm-5.3-flash"
        attempt = {
            "role": "tester",
            "stage": "tester",
            "attempt_id": "001/validator-01",
            "model": "zai-coding-plan/glm-5.3",
            "pause_status": quota_route.OUTPUT_STATUS,
        }
        asked = quota_route.question(state, attempt, cross_check=dispatch.enforce_cross_model_verification)
        self.assertIn("zai-coding-plan/glm-5.3-flash", asked["candidates"])
        self.assertNotIn("another provider", asked["recommendation"])
        self.validate(state, "zai-coding-plan/glm-5.3-flash")

    def test_an_output_limit_stop_with_no_passing_model_never_demands_another_provider(self):
        # #2870: the live pool held only the stopped model and an independence-refused one;
        # the advice claimed another provider was required while the answer path accepted
        # the same account's flash model.
        state = self.state(engine="opencode", tester="zai-coding-plan/glm-5.3")
        state["settings"]["roles"]["builder"]["model"] = "xiaomi-token-plan-sgp/mimo-v2.6-pro"
        state["settings"]["roles"]["completion"]["model"] = "zai-coding-plan/glm-5.3"
        attempt = {
            "role": "tester",
            "stage": "tester",
            "attempt_id": "001/validator-01",
            "model": "zai-coding-plan/glm-5.3",
            "pause_status": quota_route.OUTPUT_STATUS,
        }
        asked = quota_route.question(state, attempt, cross_check=dispatch.enforce_cross_model_verification)
        self.assertEqual([], asked["candidates"])
        self.assertIn("refused: xiaomi-token-plan-sgp/mimo-v2.6-pro", asked["recommendation"])
        self.assertNotIn("another provider", asked["recommendation"])
        self.validate(state, "zai-coding-plan/glm-5.3-flash")

    def test_completion_stop_asks_for_the_completion_route(self):
        state = self.state(stage="review_completion", role="task_planner")
        state["active_stage"]["route_role"] = "completion"
        asked = quota_route.question(state, self.stopped(state))
        self.assertEqual("route-completion", asked["id"])
        self.assertTrue(asked["question"].startswith("Completion Reviewer's quota"))
        self.assertIn("--completion-model MODEL", quota_route.advice(asked, "001/x"))

    def test_capacity_rate_limit_and_unknown_failures_ask_nothing(self):
        for error in (CAPACITY, RATE, {"type": "error", "error": {"message": "401 unauthorized"}}):
            with self.subTest(error=error["error"]["message"]):
                self.assertIsNone(self.stopped(self.state(error)))

    def test_a_used_up_plan_sent_as_a_429_asks_for_the_completion_route(self):
        state = self.state(PLAN_LIMIT, stage="review_completion", role="task_planner")
        state["active_stage"]["route_role"] = "completion"
        self.assertEqual("PAUSED_BUDGET", support.failure_status(state["active_stage"]["events"]))
        asked = quota_route.question(state, self.stopped(state))
        self.assertEqual("route-completion", asked["id"])
        self.assertTrue(asked["question"].startswith("Completion Reviewer's quota is exhausted"))
        # OpenCode's own events carry the session, so they go through its event normalization too.
        for error in (
            {**PLAN_LIMIT, "sessionID": "ses_limit"},
            api_error("Weekly limit reached, resets Oct 9"),
            api_error("Monthly limit exhausted"),
            api_error("The number of calls has reached the daily limit of your plan"),
            api_error("Your limit will reset at 2026-10-09 10:51:41"),
        ):
            with self.subTest(error=error):
                self.assertEqual("PAUSED_BUDGET", support.failure_status(self.state(error)["active_stage"]["events"]))

    def test_an_ordinary_429_rate_limit_stays_a_rate_limit_and_asks_nothing(self):
        for message in (
            "Rate limit reached for gpt-5.6-sol on tokens per min (TPM): Limit 30000, Used 29500, "
            "Requested 1200. Please try again in 1.4s.",
            "This request would exceed the rate limit for your organization of 50,000 input tokens per minute.",
            "High concurrency usage of this API, please reduce concurrency",
            "Rate limit exhausted; retry after 20s",
            "Your rate limit will reset at 2026-10-05 10:51:42",
        ):
            with self.subTest(message=message):
                state = self.state(api_error(message))
                self.assertEqual("PAUSED_RATE_LIMIT", support.failure_status(state["active_stage"]["events"]))
                self.assertIsNone(self.stopped(state))

    def test_a_worker_run_or_an_unrouted_role_asks_nothing(self):
        worker = {**self.state(), "parent_run": "/parent"}
        self.assertIsNone(self.stopped(worker))
        self.assertIsNone(self.stopped(self.state(stage="orchestrator", role="orchestrator")))

    def test_an_abandoned_quota_attempt_stays_the_stop_until_a_stage_runs(self):
        state = self.state()
        record = dict(state.pop("active_stage"), abandoned=True)
        state["stages"] = [record, {"stage": "resolver", "runner_owned": True}]
        self.assertFalse(self.stopped(state)["active"])
        state["stages"].append({"stage": "tester", "role": "tester", "events": record["events"]})
        self.assertIsNone(self.stopped(state))

    def probe(self, state, *, status="PAUSED_BUDGET", blocking=True, model="gpt-5.6-sol", roles=("tester",)):
        """A model access probe (autocode_preflight_attempts) that stopped the run before the Tester launched."""
        events = self.root / "probe-events.jsonl"
        events.write_text(json.dumps(api_error("The usage limit has been reached")) + "\n")
        row = {
            "stage": "model_preflight",
            "role": "model_preflight",
            "runner_owned": True,
            "model": model,
            "iteration": 4,
            "attempt_id": "preflight/abc",
            "events": str(events),
            "output": str(self.root / "report.json"),
            "launch_route": {"engine": "opencode", "provider": "kilocode", "model": model, "effort": "high"},
            "preflight_outcome": {"model": model, "status": status, "blocking": blocking},
        }
        if roles is not None:
            row["preflight_roles"] = list(roles)
        state.pop("active_stage", None)
        state.update(status=status, next_stage="tester")
        state.setdefault("stages", []).append(row)
        return row

    def test_a_blocking_access_probe_is_the_stop_and_has_nothing_to_set_aside(self):
        state = self.state()
        state["stages"] = [{"stage": "builder", "role": "builder", "events": "b.jsonl"}]
        self.probe(state)
        state["stages"].append({"stage": "resolver", "runner_owned": True})
        stopped = self.stopped(state)
        self.assertEqual(
            ("preflight", "tester", "PAUSED_BUDGET"), (stopped["kind"], stopped["role"], stopped["pause_status"])
        )
        self.assertEqual("gpt-5.6-sol", stopped["model"])
        self.assertIsNone(stopped["attempt_id"])
        self.assertTrue(stopped["current"])
        self.assertFalse(stopped["active"])
        asked = quota_route.question(state, stopped)
        self.assertEqual("route-tester", asked["id"])
        self.assertEqual("gpt-5.6-sol", asked["stopped_model"])
        # Advice names the answer, never an attempt to set aside.
        self.assertNotIn("--abandon-stage", quota_route.advice(asked, stopped["attempt_id"]))

    def test_a_probe_saved_before_it_named_its_roles_is_for_the_stage_about_to_launch(self):
        state = self.state()
        self.probe(state, roles=None)
        self.assertEqual("tester", self.stopped(state)["role"])
        state["stages"][-1]["preflight_roles"] = ["completion", "tester"]
        self.assertEqual("tester", self.stopped(state)["role"], "the role about to launch, of the two it served")
        state["stages"][-1].pop("preflight_roles")
        state["next_stage"] = "orchestrator"
        self.assertIsNone(self.stopped(state))

    def test_a_probe_is_no_longer_the_stop_once_anything_changed_after_it(self):
        cases = {
            "a stage ran after it": lambda s: s["stages"].append({"stage": "tester", "role": "tester", "events": "t"}),
            "the run left its pause": lambda s: s.update(status="RUNNING"),
            "the route moved since": lambda s: s["settings"]["roles"]["tester"].update(model="gpt-6-luna"),
            "its roles are not about to launch": lambda s: s["stages"][-1].update(
                preflight_roles=["completion", "builder"]
            ),
        }
        for name, change in cases.items():
            with self.subTest(name):
                state = self.state()
                self.probe(state)
                change(state)
                self.assertIsNone(self.stopped(state))
        for status, blocking in (("PAUSED_PROVIDER_UNCERTAIN", False), ("PAUSED_BUDGET", False)):
            with self.subTest(status=status, blocking=blocking):
                state = self.state()
                self.probe(state, status=status, blocking=blocking)
                self.assertIsNone(self.stopped(state))

    def test_ac2_a_probe_covers_its_mapped_role_or_every_role_it_named(self):
        for stage, named, expected in (
            ("draft_plan", ["plan_reviewer", "completion"], ["plan_reviewer", "completion"]),
            ("tester", ["completion", "builder"], ["completion", "builder"]),
            ("tester", ["completion", "tester"], ["tester"]),
            ("draft_plan", ["completion", "planner"], ["planner"]),
            ("orchestrator", ["completion", "builder"], ["completion", "builder"]),
        ):
            with self.subTest(stage=stage, named=named):
                state = self.state()
                state["settings"]["joint_planning"] = True
                state["settings"]["roles"].update({role: {"model": "gpt-5.6-sol"} for role in named})
                self.probe(state, roles=named)
                state["next_stage"] = stage
                stopped = self.stopped(state)
                self.assertIsNotNone(stopped)
                self.assertEqual(("preflight", "PAUSED_BUDGET"), (stopped["kind"], stopped["pause_status"]))
                self.assertEqual(expected, stopped.get("roles"))
                self.assertEqual(expected[0], stopped["role"])
                if stage == "draft_plan" and expected[0] == "plan_reviewer":
                    self.assertEqual("route-plan_reviewer", quota_route.question(state, stopped)["id"])

    def test_ac18_a_review_stage_probe_stops_only_the_role_that_launches_it(self):
        for stage, named, expected in (
            ("review_plan", ["plan_reviewer", "completion"], "plan_reviewer"),
            ("finalize_plan", ["plan_reviewer", "completion"], "plan_reviewer"),
            ("review_completion", ["completion", "plan_reviewer"], "completion"),
            ("resolve", ["task_planner", "resolver"], "resolver"),
        ):
            with self.subTest(stage=stage):
                state = self.state()
                state["settings"].update(joint_planning=True, planning_flow="legacy")
                state["settings"]["roles"].update(
                    {
                        role: {"model": "gpt-5.6-sol" if role in named else "gpt-6-astra"}
                        for role in ("plan_reviewer", "completion", "task_planner", "resolver")
                    }
                )
                self.probe(state, roles=named)
                state["next_stage"] = stage
                stopped = self.stopped(state)
                self.assertIsNotNone(stopped)
                self.assertEqual([expected], stopped.get("roles"))
                self.assertEqual(expected, stopped["role"])

    def test_validate_accepts_another_model_and_refuses_launch_violations(self):
        state = self.state()
        self.validate(state, "gpt-6-luna")
        for model, message in (
            ("gpt-5.6-terra", "identical model"),
            ("openai/gpt-6-luna", "bare Codex"),
            ("gpt-5.6-sol", "already uses"),
            ("gpt 6", "without spaces"),
        ):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, message):
                self.validate(state, model)

    def test_validate_keeps_the_engine_and_the_model_family_rule(self):
        state = self.state(engine="opencode", tester="openai/gpt-6-sol")
        self.validate(state, "xiaomi-token-plan-sgp/mimo-v2")
        with self.assertRaisesRegex(ValueError, "same family glm"):
            self.validate(state, "zai-coding-plan/glm-5.3-flash")
        with self.assertRaisesRegex(ValueError, "provider/model identifier"):
            self.validate(state, "gpt-6-luna")
        self.validate(state, "local-model", configured_tool=True)

    def test_assign_fits_the_roles_effort_to_the_named_models_recorded_variants(self):
        """#2006: the Analyst moved to GLM 5.3 at its profile effort medium, which GLM does not declare, and the
        retry refused before any request; the Analyst has no effort flag to pin."""
        state = self.state()
        state["settings"]["roles"]["tester"]["reasoning_effort"] = "medium"
        state["settings"]["route_selection"] = {
            "candidates": {"completion": [{"model": "zai-coding-plan/glm-5.3", "levels": ["low", "high", "max"]}]}
        }
        record = quota_route.assign(state, "tester", "zai-coding-plan/glm-5.3", at="t", via="answer")
        self.assertEqual("high", state["settings"]["roles"]["tester"]["reasoning_effort"])
        self.assertEqual({"from": "medium", "to": "high"}, record["effort"])
        unknown = self.state()
        unknown["settings"]["roles"]["tester"]["reasoning_effort"] = "medium"
        record = quota_route.assign(unknown, "tester", "gpt-6-luna", at="t", via="answer")
        self.assertEqual("medium", unknown["settings"]["roles"]["tester"]["reasoning_effort"], "no listing: unchanged")
        self.assertNotIn("effort", record)

    def test_assign_moves_a_persons_saved_level_the_offered_model_lacks_and_says_why(self):
        """#3120: Requirements saved medium for MiMo; the answer naming the offered GLM 5.3 was refused."""
        glm, levels = "zai-coding-plan/glm-5.3", ["low", "high", "max"]
        for origin in ("stage_choice", "user_explicit"):
            with self.subTest(origin=origin):
                state = self.state()
                settings = state["settings"]
                settings["roles"]["tester"]["reasoning_effort"] = "medium"
                settings["effort_origins"] = {"tester": origin}
                settings["declared_variants"] = {glm: levels}
                previous = settings["roles"]["tester"]["model"]
                record = quota_route.assign(state, "tester", glm, at="t", via="answer")
                self.assertEqual(
                    ("high", origin),
                    (settings["roles"]["tester"]["reasoning_effort"], settings["effort_origins"]["tester"]),
                )
                self.assertEqual(
                    {
                        "from": "medium",
                        "to": "high",
                        "reason": f"your medium was saved for {previous}; {glm} does not offer it, "
                        "so AutoCode chose high, the nearest level it offers",
                    },
                    record["effort"],
                )
                self.assertEqual(
                    {"from": "medium", "to": "high", "reason": "route_answer", "model": glm},
                    settings["effort_fits"]["tester"],
                )

    def test_a_level_named_with_the_answer_or_for_the_same_model_is_still_the_persons(self):
        glm, levels = "zai-coding-plan/glm-5.3", ["low", "high", "max"]
        named = self.state()
        named["settings"]["declared_variants"] = {glm: levels}
        with self.assertRaisesRegex(ValueError, "does not declare reasoning variant 'medium'"):
            quota_route.assign(named, "tester", glm, at="t", via="answer", effort="medium")
        same = self.state()
        same["settings"]["roles"]["tester"].update(model=glm, reasoning_effort="medium")
        same["settings"].update(effort_origins={"tester": "stage_choice"}, declared_variants={glm: levels})
        with self.assertRaisesRegex(ValueError, "does not declare reasoning variant 'medium'"):
            quota_route.assign(same, "tester", glm, at="t", via="answer")

    def test_assign_applies_the_model_drops_the_session_and_records_the_change(self):
        state = self.state()
        attempt = self.stopped(state)
        record = quota_route.assign(
            state,
            "tester",
            "gpt-6-luna",
            at="2026-10-05T00:00:00+00:00",
            via="answer",
            attempt=attempt,
            request_id="r1",
        )
        self.assertEqual("gpt-6-luna", state["settings"]["roles"]["tester"]["model"])
        self.assertNotIn("tester", state["sessions"])
        self.assertEqual("builder-session", state["sessions"]["builder"])
        self.assertEqual(
            {
                "kind": "route_assignment",
                "actor": "user_cli",
                "role": "tester",
                "job": "Tester",
                "from": "gpt-5.6-sol",
                "to": "gpt-6-luna",
                "stage": "tester",
                "via": "answer",
                "pause_status": "PAUSED_BUDGET",
                "at": "2026-10-05T00:00:00+00:00",
                "attempt_id": "001/validator-01",
                "engine": "codex",
                "request_id": "r1",
                "events": attempt["events"],
            },
            record,
        )
        self.assertEqual([record], quota_route.assignments(state))

    def test_a_named_model_is_kept_when_the_next_milestone_starts(self):
        state = self.state(stage="builder", role="builder")
        state.update(goal_contract={"hash": "h"}, current_task={"milestone_id": "M1"})
        builder_policy.lane(state)
        quota_route.assign(state, "builder", "gpt-6-luna", at="t", via="answer", attempt=self.stopped(state))
        state["current_task"] = {"milestone_id": "M2"}
        builder_policy.lane(state)
        self.assertEqual("gpt-6-luna", state["settings"]["roles"]["builder"]["model"])
        # A checker moved off the Builder's model keeps the named model the same way.
        lane = state["builder_retries"][state["builder_retry_key"]]
        lane["checker_routes"] = {"tester": {"model": "gpt-5.6-sol"}}
        quota_route.assign(state, "tester", "gpt-6-nova", at="t", via="answer")
        state["current_task"] = {"milestone_id": "M3"}
        builder_policy.lane(state)
        self.assertEqual("gpt-6-nova", state["settings"]["roles"]["tester"]["model"])

    def test_a_named_model_keeps_a_recovery_packet_binding(self):
        state = self.state()
        bound = resolver_recovery._binding(state, "rev")
        quota_route.assign(state, "tester", "gpt-6-luna", at="t", via="answer", attempt=self.stopped(state))
        self.assertEqual(bound, resolver_recovery._binding(state, "rev"))
        state["settings"]["roles"]["tester"]["model"] = "gpt-6-nova"  # not named at a quota stop
        self.assertNotEqual(bound, resolver_recovery._binding(state, "rev"))

    def test_a_model_flag_keeps_a_recovery_packet_binding_with_its_effort_and_origins(self):
        # --tester-model and --tester-reasoning-effort at the stop also save the effort and that both are
        # the person's choice; the packet binding takes all of it as the one route assignment (#3159).
        state = self.state()
        bound = resolver_recovery._binding(state, "rev")
        previous = state["settings"]
        changed = json.loads(json.dumps(previous))
        changed["roles"]["tester"].update(model="gpt-6-luna", reasoning_effort="medium")
        changed["route_origins"] = {"tester": "user_explicit"}
        changed["effort_origins"] = {"tester": "user_explicit"}
        [record] = quota_route.record_resume_change(
            state, previous, changed, failure_status=support.failure_status, at="t"
        )
        self.assertEqual(
            {
                "reasoning_effort": {"from": None, "to": "medium"},
                "route_origins": {"from": None, "to": "user_explicit", "present": False, "section_present": False},
                "effort_origins": {"from": None, "to": "user_explicit", "present": False, "section_present": False},
            },
            record["settings_change"],
        )
        state["settings"] = changed
        self.assertEqual(bound, resolver_recovery._binding(state, "rev"))
        # Another role's origin, or an effort the flags did not set, is still a change the binding sees.
        state["settings"]["route_origins"]["builder"] = "user_explicit"
        self.assertNotEqual(bound, resolver_recovery._binding(state, "rev"))
        del state["settings"]["route_origins"]["builder"]
        state["settings"]["roles"]["tester"]["reasoning_effort"] = "high"
        self.assertNotEqual(bound, resolver_recovery._binding(state, "rev"))
        # An origin that was already saved is put back to its saved value, keeping its section.
        state = self.state()
        state["settings"].update(route_origins={"tester": "runner_default"}, effort_origins={"builder": "x"})
        bound = resolver_recovery._binding(state, "rev")
        changed = json.loads(json.dumps(state["settings"]))
        changed["roles"]["tester"]["model"] = "gpt-6-luna"
        changed["route_origins"]["tester"] = changed["effort_origins"]["tester"] = "user_explicit"
        quota_route.record_resume_change(
            state, state["settings"], changed, failure_status=support.failure_status, at="t"
        )
        state["settings"] = changed
        self.assertEqual(bound, resolver_recovery._binding(state, "rev"))

    def test_resume_change_is_recorded_only_for_the_quota_stopped_role(self):
        state = self.state()
        previous = state["settings"]
        changed = json.loads(json.dumps(previous))
        changed["roles"]["builder"]["model"] = "gpt-6-sol"
        self.assertEqual(
            [],
            quota_route.record_resume_change(state, previous, changed, failure_status=support.failure_status, at="t"),
        )
        changed["roles"]["tester"]["model"] = "gpt-6-luna"
        [record] = quota_route.record_resume_change(
            state, previous, changed, failure_status=support.failure_status, at="t"
        )
        self.assertEqual(
            ("tester", "gpt-5.6-sol", "gpt-6-luna", "resume_flag"),
            (record["role"], record["from"], record["to"], record["via"]),
        )
        capacity = self.state(CAPACITY)
        self.assertEqual(
            [],
            quota_route.record_resume_change(
                capacity, capacity["settings"], changed, failure_status=support.failure_status, at="t"
            ),
        )

    def test_parse_answer_accepts_only_the_published_quota_question(self):
        asked = quota_route.question(self.state(), self.stopped(self.state()))
        origin = {"pause_status": "PAUSED_BUDGET"}
        self.assertEqual((asked, "gpt-6-luna"), quota_route.parse_answer(["route-tester=gpt-6-luna"], [asked], origin))
        for answers, where, message in (
            (
                ["route-tester=gpt-6-luna"],
                {"pause_status": "PAUSED_TIME_LIMIT"},
                "Only a quota, content-filter, output-limit, context-window, failed-job authentication, stopped-job timeout or cross-model stop",
            ),
            (["route-builder=gpt-6-luna"], origin, "not the model question"),
            (["route-tester="], origin, "Name the model"),
            (["route-tester=a", "Q1=b"], origin, "on its own"),
        ):
            with self.subTest(answers=answers), self.assertRaisesRegex(ValueError, message):
                quota_route.parse_answer(answers, [asked], where)
        disguised = {**asked, "category": "requested_outcome"}
        with self.assertRaisesRegex(ValueError, "not the model question"):
            quota_route.parse_answer(["route-tester=gpt-6-luna"], [disguised], origin)

    def test_status_view_adds_routes_assignments_and_the_route_need(self):
        state = self.state()
        asked = quota_route.question(state, self.stopped(state))
        state["pending_questions"] = [asked]
        view = run_view.view(state)
        self.assertEqual(
            {
                "model": "gpt-5.6-sol",
                "engine": "codex",
                "job": "Tester",
                "reasoning_effort": None,
                "provider": "codex",
                "account": None,
                "origin": "unrecorded",
            },
            view["routes"]["tester"],
        )
        self.assertEqual([], view["route_assignments"])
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
            view["needs"]["route"],
        )
        self.assertEqual("", view["needs"]["questions"][0]["proposed_default"])
        quota_route.assign(state, "tester", "gpt-6-luna", at="t", via="answer")
        self.assertEqual("gpt-6-luna", run_view.view(state)["route_assignments"][0]["to"])

    def test_status_exposes_all_configured_models_before_any_attempt_without_private_settings(self):
        state = {
            "status": "RUNNING",
            "settings": {
                "engine": "opencode",
                "provider": "kilocode",
                "roles": {
                    "requirements": {"model": "zai-coding-plan/glm-5.3", "reasoning_effort": "medium"},
                    "builder": {
                        "model": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
                        "reasoning_effort": "high",
                        "api_key": "private",
                    },
                    "tester": {"model": "gpt-6-sol", "engine": "codex"},
                    "completion": {"model": "other", "provider": "claude"},
                },
            },
        }
        view = run_view.view(state)
        self.assertEqual([], view["usage"]["accounting"]["attempts"])
        routes = view["routes"]
        self.assertEqual({"requirements", "builder", "tester", "completion"}, set(routes))
        self.assertEqual("Requirements", routes["requirements"]["job"])
        self.assertEqual("Builder", routes["builder"]["job"])
        self.assertEqual("high", routes["builder"]["reasoning_effort"])
        self.assertEqual("kilocode", routes["builder"]["provider"])
        self.assertEqual("codex", routes["tester"]["provider"])
        self.assertIsNone(routes["tester"]["reasoning_effort"])
        self.assertEqual("claude", routes["completion"]["provider"])
        self.assertNotIn("private", json.dumps(routes))

    def job_state(
        self,
        error=REFUSED,
        *,
        stage="review_change",
        role="tester",
        route_role=None,
        pause_status="PAUSED_CONTENT_FILTER",
        status="PAUSED_JOB_FAILURE",
    ):
        """A workflow job's attempt autocode_job_failure set aside: an archived row, no active_stage (#463)."""
        state = self.state(error, stage=stage, role=role)
        record = dict(state.pop("active_stage"), rejected=True, abandoned=False)
        if route_role:
            record["route_role"] = route_role
            state["settings"]["roles"][route_role] = {"model": "gpt-6-astra"}
        state.update(
            status=status,
            stages=[record, {"stage": "resolver", "runner_owned": True}],
            job_failure={
                "stage": stage,
                "attempt_id": "001/validator-01",
                "job_retry_token": "jr:t",
                "pause_status": pause_status,
            },
        )
        return state

    def test_a_stopped_job_is_the_job_attempt_and_its_model_is_named_with_its_retry_token(self):
        state = self.job_state()
        attempt = self.stopped(state)
        self.assertEqual(
            {
                "kind": "job",
                "active": False,
                "role": "tester",
                "stage": "review_change",
                "attempt_id": "001/validator-01",
                "pause_status": "PAUSED_CONTENT_FILTER",
            },
            {key: attempt[key] for key in ("kind", "active", "role", "stage", "attempt_id", "pause_status")},
        )
        asked = quota_route.question(state, attempt)
        self.assertEqual(
            ("route-tester", "Code Reviewer", "content_filter"), (asked["id"], asked["job"], asked["cause"])
        )
        advice = quota_route.advice(asked, attempt["attempt_id"], kind="job")
        self.assertIn(
            "--answer route-tester=MODEL --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN), then retry the job with the new token: "
            "--resume-paused --retry-failed-stage --job-retry-token NEW_TOKEN",
            advice,
        )
        for refused in ("--abandon-stage", "--tester-model", "--resolver-token", "quota resets"):
            self.assertNotIn(refused, advice)
        quota = self.job_state(QUOTA, pause_status="PAUSED_BUDGET")
        asked = quota_route.question(quota, self.stopped(quota))
        self.assertIn(
            "once the quota resets, retry it unchanged with --resume-paused --retry-failed-stage "
            "--job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)",
            quota_route.advice(asked, "001/validator-01", kind="job"),
        )

    def test_the_active_stage_comes_first_and_only_a_routed_job_pause_is_a_job_stop(self):
        state = self.job_state()
        state["active_stage"] = dict(state["stages"][0], stage="tester")
        self.assertEqual("stage", self.stopped(state)["kind"])
        failure = self.job_state()["job_failure"]
        for change in (
            {"status": "RUNNING"},
            {"job_failure": {**failure, "pause_status": None}},
            {"job_failure": {**failure, "attempt_id": "001/validator-02"}},
        ):
            with self.subTest(change=change):
                self.assertIsNone(self.stopped({**self.job_state(), **change}))
        abandoned = self.job_state(status="PAUSED_STAGE_ABANDONED")
        abandoned["stages"][0]["abandoned"] = True
        self.assertEqual("job", self.stopped(abandoned)["kind"])
        # A copied parallel-worker row is not the run's own abandoned attempt.
        plain = self.state()
        record = dict(plain.pop("active_stage"), abandoned=True)
        plain["stages"] = [
            record,
            {"stage": "builder", "role": "builder", "worker_attempt": "w", "events": record["events"]},
        ]
        self.assertEqual("abandoned", self.stopped(plain)["kind"])

    def test_a_job_route_without_a_flag_is_routable_but_never_named_by_a_flag(self):
        state = self.job_state(stage="check_design", role="task_planner", route_role="architect")
        attempt = self.stopped(state)
        self.assertEqual(("job", "architect"), (attempt["kind"], attempt["role"]))
        asked = quota_route.question(state, attempt)
        self.assertEqual(("route-architect", "Design Reviewer"), (asked["id"], asked["job"]))
        self.assertIs(asked, quota_route.asked_route([asked], "route-architect"))
        for kind in ("job", "stage"):
            self.assertNotRegex(quota_route.advice(asked, "001/validator-01", kind=kind), r"--[a-z-]+-model")
        investigator = self.stopped(
            self.job_state(stage="investigate_stuck", role="task_planner", route_role="stuck_investigator")
        )
        self.assertEqual(("job", "stuck_investigator"), (investigator["kind"], investigator["role"]))
        self.assertNotRegex(
            quota_route.advice(quota_route.question(state, investigator), "001/validator-01", kind="job"),
            r"--[a-z-]+-model",
        )

    def test_a_model_flag_at_a_stopped_job_is_refused_and_never_recorded(self):
        state = self.job_state()
        previous = state["settings"]
        changed = json.loads(json.dumps(previous))
        changed["roles"]["tester"]["model"] = "gpt-6-luna"
        for abandoning in (None, "001/validator-01"):
            refusal = quota_route.resume_refusal(
                state, previous, changed, failure_status=support.failure_status, abandoning=abandoning
            )
            self.assertIn(
                "The Code Reviewer attempt that its provider's content filter refused was set aside for one "
                "exact retry bound to its configuration; --tester-model is not saved.",
                refusal,
            )
            self.assertIn("--answer route-tester=MODEL --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)", refusal)
            self.assertNotIn("--abandon-stage", refusal)
        self.assertEqual(
            [],
            quota_route.record_resume_change(state, previous, changed, failure_status=support.failure_status, at="t"),
        )
        other = json.loads(json.dumps(previous))
        other["roles"]["builder"]["model"] = "gpt-6-nova"  # not the stopped job's route: the exact retry decides
        self.assertIsNone(
            quota_route.resume_refusal(state, previous, other, failure_status=support.failure_status, abandoning=None)
        )

    def test_a_flag_that_puts_back_the_bound_model_is_saved_and_never_recorded(self):
        # A route moved off the model the exact retry is bound to (a flag saved before #463) can be put back.
        state = self.job_state()
        state["job_failure"]["configuration"] = {"roles": {"tester": {"model": "gpt-5.6-sol"}}}
        drifted = json.loads(json.dumps(state["settings"]))
        drifted["roles"]["tester"]["model"] = "gpt-6-luna"
        attempt = self.stopped({**state, "settings": drifted})
        self.assertEqual((True, "gpt-5.6-sol"), (attempt["workflow_job"], attempt["bound_model"]))
        back = json.loads(json.dumps(drifted))
        back["roles"]["tester"]["model"] = "gpt-5.6-sol"
        self.assertIsNone(
            quota_route.resume_refusal(state, drifted, back, failure_status=support.failure_status, abandoning=None)
        )
        self.assertEqual(
            [], quota_route.record_resume_change(state, drifted, back, failure_status=support.failure_status, at="t")
        )
        other = json.loads(json.dumps(drifted))
        other["roles"]["tester"]["model"] = "gpt-6-nova"
        self.assertIn(
            "--tester-model is not saved",
            quota_route.resume_refusal(state, drifted, other, failure_status=support.failure_status, abandoning=None),
        )

    def test_a_model_flag_while_a_workflow_job_is_uncertain_is_refused_even_when_setting_it_aside(self):
        state = self.state(REFUSED, stage="review_change")
        state["active_stage"]["job_configuration"] = {"roles": {"tester": {"model": "gpt-5.6-sol"}}}  # admit saved it
        attempt = self.stopped(state)
        self.assertEqual(
            ("stage", True, "gpt-5.6-sol"), (attempt["kind"], attempt["workflow_job"], attempt["bound_model"])
        )
        previous = state["settings"]
        changed = json.loads(json.dumps(previous))
        changed["roles"]["tester"]["model"] = "gpt-6-luna"
        for abandoning in (None, "001/validator-01"):
            with self.subTest(abandoning=abandoning):
                refusal = quota_route.resume_refusal(
                    state, previous, changed, failure_status=support.failure_status, abandoning=abandoning
                )
                self.assertIn(
                    "The Code Reviewer attempt that its provider's content filter refused is a workflow job: "
                    "setting it aside keeps one exact retry bound to the configuration it ran under, so "
                    "--tester-model is not saved. Set it aside first with --abandon-stage 001/validator-01 alone.",
                    refusal,
                )
                self.assertIn(
                    "--answer route-tester=MODEL --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)", refusal
                )
                self.assertNotRegex(refusal, r"--resume-paused --tester-model|--resolver-token")
        self.assertEqual(
            [],
            quota_route.record_resume_change(state, previous, changed, failure_status=support.failure_status, at="t"),
        )
        # A build stage keeps its rule: set aside in the same invocation, the flag is saved and recorded.
        build = self.state(REFUSED)
        self.assertFalse(self.stopped(build)["workflow_job"])
        self.assertIsNone(
            quota_route.resume_refusal(
                build, build["settings"], changed, failure_status=support.failure_status, abandoning="001/validator-01"
            )
        )

    def routed_job(self, error=REFUSED, pause_status="PAUSED_CONTENT_FILTER"):
        """A job stop as job_failure.recover saves it, its model question on the failure."""
        state = self.job_state(error, pause_status=pause_status)
        state["job_failure"].update(
            reason="r",
            archive="a",
            source_identity="s",
            write_diagnosis={},
            unrestored=[],
            route=quota_route.question(state, self.stopped(state)),
        )
        return state

    def test_source_observation_failure_holds_status_instead_of_raising(self):
        state = self.routed_job()
        state["workspace"] = str(self.root / "missing-project")
        view = run_view.view(state)
        self.assertEqual("recover_source", view["needs"]["kind"])
        self.assertIsNone(view["next_command"])
        self.assertIsNone(view["needs"]["action"])
        self.assertTrue(view["needs"]["resume_unavailable"])

    def test_model_question_is_actionable_only_after_current_retry_source_is_observed(self):
        state = self.routed_job()
        with patch.object(run_view.status_observation, "job_retry", return_value={"allowed": True}):
            ready = run_view.view(state)
        self.assertEqual("retry_job", ready["needs"]["kind"])
        self.assertIn("--answer route-tester=MODEL", ready["next_command"])
        with patch.object(
            run_view.status_observation,
            "job_retry",
            return_value={"allowed": False, "reason": "Source changed since the failed attempt"},
        ):
            blocked = run_view.view(state)
        self.assertEqual("recover_source", blocked["needs"]["kind"])
        self.assertIsNone(blocked["needs"]["action"])
        self.assertIsNone(blocked["next_command"])
        self.assertEqual("route-tester", blocked["needs"]["route"]["question_id"])

    def test_route_only_admission_does_not_offer_the_stale_quota_retry(self):
        state = self.routed_job(QUOTA, "PAUSED_BUDGET")
        state["job_failure"]["route_assignment"] = {"role": "tester", "to": "gpt-6-luna"}
        with patch.object(
            run_view.status_observation,
            "job_retry",
            return_value={"allowed": False, "route_allowed": True, "reason": "Configuration changed"},
        ):
            view = run_view.view(state)
        self.assertEqual("retry_job", view["needs"]["kind"])
        self.assertIn("--answer route-tester=MODEL", view["next_command"])
        self.assertNotIn("--retry-failed-stage", view["next_command"])
        self.assertNotIn("retry_job", [row["kind"] for row in view["recovery"]["actions"]])
        self.assertNotIn("retry it unchanged", view["recovery"]["what_happened"])
        progress = progress_view.progress(state, accepted=(), stage=None, needs=view["needs"])
        self.assertIn("name another model", progress["needs_you"])

    @patch.object(run_view.status_observation, "job_retry", new=lambda *_: {"allowed": True})
    def test_the_retry_job_need_carries_the_jobs_model_question(self):
        state = self.routed_job()
        view = run_view.view(state)
        # The exact retry would replay the refused model: the next step names another one, and the card
        # offers no retry until a person has. The token stays on the need (the CLI still accepts it).
        self.assertEqual(
            ("retry_job", "--answer route-tester=MODEL --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)", "jr:t"),
            (view["needs"]["kind"], view["needs"]["action"], view["needs"]["job_retry_token"]),
        )
        self.assertEqual(["inspect", "feedback"], [row["kind"] for row in view["recovery"]["actions"]])
        self.assertEqual(
            {
                "question_id": "route-tester",
                "role": "tester",
                "job": "Code Reviewer",
                "current_model": "gpt-5.6-sol",
                "engine": "codex",
                "cause": "content_filter",
                "stopped_model": "gpt-5.6-sol",
            },
            {key: value for key, value in view["needs"]["route"].items() if key != "command"},
        )
        # The answer is named as a command too (#2005): here it is the next step itself.
        self.assertEqual(view["next_command"], view["needs"]["route"]["command"])
        self.assertIn("--answer route-tester=MODEL --job-retry-token", view["needs"]["route"]["command"])
        self.assertIn(
            "content filter refused the Code Reviewer's response on gpt-5.6-sol", view["recovery"]["what_happened"]
        )
        del state["job_failure"]["route"]
        self.assertNotIn("route", run_view.view(state)["needs"])

    @patch.object(run_view.status_observation, "job_retry", new=lambda *_: {"allowed": True})
    def test_a_stopped_job_offers_its_exact_retry_after_a_model_is_named_or_a_quota_stop(self):
        retry = "--resume-paused --retry-failed-stage --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)"

        def offered(state):
            view = run_view.view(state)
            return (
                view["needs"]["action"],
                [(row["kind"], row.get("job_retry_token")) for row in view["recovery"]["actions"]],
            )

        # Once a person named another model, the retry with the new token is the way on.
        named = self.routed_job()
        named["job_failure"].update(job_retry_token="jr:new", route_assignment={"role": "tester", "to": "gpt-6-luna"})
        self.assertEqual((retry, [("inspect", None), ("retry_job", "jr:new"), ("feedback", None)]), offered(named))
        # After a quota stop, the unchanged retry once the quota resets is one too.
        quota = self.routed_job(QUOTA, "PAUSED_BUDGET")
        self.assertEqual((retry, [("inspect", None), ("retry_job", "jr:t"), ("feedback", None)]), offered(quota))
        # A refusal with no model question (the stuck-stage Investigator) keeps only its exact retry.
        unrouted = self.routed_job()
        del unrouted["job_failure"]["route"]
        self.assertEqual((retry, [("inspect", None), ("retry_job", "jr:t"), ("feedback", None)]), offered(unrouted))
        # Set aside by a person (PAUSED_STAGE_ABANDONED), a refusal still offers no retry and no resume.
        abandoned = self.routed_job()
        abandoned["status"] = "PAUSED_STAGE_ABANDONED"
        self.assertEqual(
            (
                "--answer route-tester=MODEL --job-retry-token - (reads AUTOCODE_JOB_RETRY_TOKEN)",
                [("inspect", None), ("feedback", None)],
            ),
            offered(abandoned),
        )


class LowerEffortTests(unittest.TestCase):
    """#1902: a time-limit stop offers the same model at its next lower declared variant, never an unlisted one."""

    def state(self, effort="high", **settings):
        route = {"engine": "codex", "model": "gpt-6-sol", "reasoning_effort": effort}
        return {"settings": {"engine": "codex", "roles": {"investigator": route}, **settings}}

    def test_the_next_lower_declared_level_below_the_fitted_launch_level(self):
        state = self.state("medium", declared_variants={"gpt-6-sol": ["low", "high", "max"]})
        # medium launched as high (the nearest declared); the next lower declared level is low.
        self.assertEqual(
            {"model": "gpt-6-sol", "from": "high", "to": "low", "answer": "gpt-6-sol@low"},
            quota_route.lower_effort(state, "investigator", "gpt-6-sol"),
        )
        state = self.state("max", declared_variants={"gpt-6-sol": ["low", "high", "max"]})
        self.assertEqual("high", quota_route.lower_effort(state, "investigator", "gpt-6-sol")["to"])

    def test_no_listing_the_lowest_level_or_no_effort_offers_nothing(self):
        self.assertIsNone(quota_route.lower_effort(self.state(), "investigator", "gpt-6-sol"))
        lowest = self.state("low", declared_variants={"gpt-6-sol": ["low", "high"]})
        self.assertIsNone(quota_route.lower_effort(lowest, "investigator", "gpt-6-sol"))
        unset = self.state(None, declared_variants={"gpt-6-sol": ["low", "high"]})
        self.assertIsNone(quota_route.lower_effort(unset, "investigator", "gpt-6-sol"))

    def test_a_probe_certified_level_counts_when_the_tool_lists_none(self):
        state = self.state("high", certified_variants={"gpt-6-sol": ["medium", "high"]})
        self.assertEqual("medium", quota_route.lower_effort(state, "investigator", "gpt-6-sol")["to"])

    def test_the_timeout_question_offers_it_first_and_other_stops_do_not(self):
        state = self.state(declared_variants={"gpt-6-sol": ["low", "high"]})
        attempt = {"role": "investigator", "stage": "investigate_bug", "model": "gpt-6-sol"}
        asked = quota_route.question(state, {**attempt, "pause_status": quota_route.TIMEOUT_STATUS})
        self.assertEqual(["gpt-6-sol@low"], asked["candidates"])
        self.assertIn("retry gpt-6-sol at low effort", asked["question"])
        self.assertIn("--answer route-investigator=gpt-6-sol@low", asked["recommendation"])
        for status in (quota_route.QUOTA_STATUS, quota_route.AUTH_STATUS):
            self.assertNotIn("lower_effort", quota_route.question(state, {**attempt, "pause_status": status}))

    def test_a_model_answer_names_an_effort_only_with_a_known_level(self):
        self.assertEqual(("gpt-6-sol", "low"), quota_route.split_effort("gpt-6-sol@LOW"))
        self.assertEqual(("gpt-6-sol", None), quota_route.split_effort("gpt-6-sol"))
        self.assertEqual(("vendor/model@2026", None), quota_route.split_effort("vendor/model@2026"))
        self.assertEqual(("@low", None), quota_route.split_effort("@low"))

    def test_a_named_effort_the_listing_omits_is_refused_and_an_unlisted_model_is_left_to_the_launch(self):
        state = self.state(declared_variants={"gpt-6-sol": ["low", "high"]})
        with self.assertRaisesRegex(ValueError, "does not declare reasoning variant 'medium'.*low, high"):
            quota_route.check_effort(state, "investigator", "gpt-6-sol", "medium", job="Investigator")
        quota_route.check_effort(state, "investigator", "gpt-6-sol", "low", job="Investigator")
        quota_route.check_effort(self.state(), "investigator", "gpt-6-sol", "medium", job="Investigator")

    def test_assign_saves_a_named_effort_as_the_persons(self):
        state = self.state(declared_variants={"gpt-6-sol": ["low", "high"]}, effort_fits={"investigator": {}})
        record = quota_route.assign(state, "investigator", "gpt-6-sol", at="now", via="answer", effort="low")
        settings = state["settings"]
        self.assertEqual({"from": "high", "to": "low", "named": True}, record["effort"])
        self.assertEqual("low", settings["roles"]["investigator"]["reasoning_effort"])
        self.assertEqual("user_explicit", settings["effort_origins"]["investigator"])
        self.assertNotIn("effort_fits", settings)


if __name__ == "__main__":
    unittest.main()
