"""When a started run's stage models may change, and what the status view and list offer (pure)."""

import copy
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_action_stage_model as action_stage_model
import autocode_providers as providers
import autocode_quota_route as quota_route
import autocode_role_route as role_route
import autocode_role_transport as role_transport
import autocode_run_stage_models as stage_models
import autocode_run_view as run_view
import autocode_stuck_job as stuck_job
from units import autoresolver, autoreview


def state(status="PAUSED_BUDGET", **extra):
    roles = {
        "builder": {"model": "gpt-5.6-terra", "reasoning_effort": "medium"},
        "tester": {"model": "gpt-5.6-sol", "reasoning_effort": None},
        "stuck_investigator": {"model": "gpt-6-astra"},  # not a stage a person chooses
    }
    return {"status": status, "settings": {"engine": "codex", "roles": roles}, **extra}


class RunStageModelsTests(unittest.TestCase):
    def test_only_a_run_between_stages_may_change_and_the_view_says_why_not(self):
        offer = stage_models.offer(state(), run_dir="/runs/r")
        self.assertEqual(
            {"changeable": True, "reason": None, "next_command": ["stages", "list", "--run-dir", "/runs/r", "--json"]},
            offer,
        )
        for busy in (
            state("RUNNING"),
            state(active_stage={"stage": "builder"}),
            state(active_runner_check={"stage": "tester"}),
        ):
            with self.subTest(busy=busy.get("status")):
                offer = stage_models.offer(busy, run_dir="/runs/r")
                self.assertEqual((False, stage_models.BUSY), (offer["changeable"], offer["reason"]))
                self.assertEqual(stage_models.BUSY, stage_models.refusal(busy, "builder", "gpt-6-astra", "high"))
        self.assertIsNone(stage_models.offer({"status": "RUNNING"}, run_dir="/runs/r"), "no routes before a run starts")
        self.assertIsNone(stage_models.offer(state(), run_dir=None))

    def test_uncertain_stopped_check_does_not_claim_a_stage_is_working(self):
        stopped = state("PAUSED_VERIFICATION_UNCERTAIN", active_runner_check={"stage": "regression_proof"})
        offer = stage_models.offer(stopped, run_dir="/runs/r")
        self.assertFalse(offer["changeable"])
        self.assertEqual(
            "A previous check has not been confirmed stopped. Models cannot be changed while this run is paused.",
            offer["reason"],
        )
        self.assertEqual(offer["reason"], stage_models.refusal(stopped, "builder", "gpt-6-astra", "high"))

    def test_the_status_view_carries_the_offer(self):
        self.assertEqual(
            stage_models.offer(state(), run_dir="/r"), run_view.view(state(), run_dir="/r")["stage_models"]
        )
        self.assertIsNone(run_view.view(state())["stage_models"])

    def test_the_list_shows_the_runs_own_routes_and_names_the_flag_on_this_run(self):
        listed = stage_models.view(state(), "/runs/r", "/ws")
        self.assertEqual(["builder", "tester"], [stage["id"] for stage in listed["stages"]])
        builder, tester = listed["stages"]
        self.assertEqual({"model": "gpt-5.6-terra", "effort": "medium"}, builder["chosen"])
        self.assertEqual({"model": "gpt-5.6-sol", "effort": None}, tester["chosen"])
        self.assertEqual(
            ["--run-dir", "/runs/r", "--workspace", "/ws", "--stage-model", "builder", "MODEL", "EFFORT"],
            builder["set"]["next_command"],
        )
        self.assertIsNone(builder["reset"])
        self.assertIn(
            "the Tester checks this stage's work and runs gpt-5.6-sol",
            {option["model"]: option["unavailable"] for option in builder["options"]}["gpt-5.6-sol"],
        )
        self.assertEqual(("/runs/r", True), (listed["run_dir"], listed["changeable"]))

    def test_a_refusal_names_the_runs_stages_and_an_unchanged_route(self):
        self.assertIn("its stages are builder, tester", stage_models.refusal(state(), "planner", "m", "high"))
        self.assertIn(
            "already runs gpt-5.6-sol at default", stage_models.refusal(state(), "tester", "gpt-5.6-sol", "default")
        )
        self.assertIsNone(stage_models.refusal(state(), "tester", "gpt-5.6-sol", "high"), "a new level is a change")
        self.assertEqual("Name the model without spaces", stage_models.refusal(state(), "builder", "a b", "high"))

    def test_a_route_the_person_changed_between_stages_is_their_choice(self):
        moved = [{"role": "builder", "to": "gpt-6-astra", "via": "stage_models"}]
        route = {"model": "gpt-6-astra"}
        self.assertEqual(role_route.USER_EXPLICIT, role_route.origin({}, "builder", route, assignments=moved))
        quota = [{**moved[0], "via": "answer"}]
        self.assertEqual("quota_assigned", role_route.origin({}, "builder", route, assignments=quota))


class _StageModelRunner:
    def __init__(self, state):
        self.saved_state = None
        self.rejected = None
        self.opencode = SimpleNamespace(CONFIGURED=False)
        self.interventions = SimpleNamespace(pending=lambda _run_dir: False)
        self.status_command = SimpleNamespace(
            reject_input=lambda _r, _s, _w, _d, err: setattr(self, "rejected", str(err)) or 2
        )
        self._state = state

    @staticmethod
    def now():
        return "2026-11-13T00:00:00+00:00"

    def commit_user_action(self, _old, candidate, _run_dir):
        self.saved_state = copy.deepcopy(candidate)


class InheritedStageRouteSyncTests(unittest.TestCase):
    @staticmethod
    def _ext_identity(provider):
        return {
            "provider": provider,
            "identity": {
                "engine": provider,
                "identity_version": 1,
                "executable": f"/usr/bin/{provider}",
                "version": "1.0",
                "config_sha256": "a" * 64,
            },
        }

    def test_changing_tester_syncs_materialized_acceptance_tester_and_repeat_changes_still_sync(self):
        tester_route = {
            "engine": "opencode",
            "provider": "kilocode",
            "model": "anthropic/claude-opus-5",
            "reasoning_effort": "high",
        }
        ext_id = self._ext_identity("kilocode")
        run_state = {
            "status": "PAUSED_BUDGET",
            "settings": {
                "engine": "opencode",
                "provider": "opencode",
                "roles": {
                    "builder": {"engine": "opencode", "model": "xiaomi-token-plan-sgp/mimo-v2.6-pro"},
                    "tester": copy.deepcopy(tester_route),
                    "acceptance_tester": copy.deepcopy(tester_route),
                },
                "route_origins": {"tester": "user_explicit"},
                "effort_origins": {"tester": "user_explicit"},
                "transport_identities": {
                    "role:tester": copy.deepcopy(ext_id),
                    "role:acceptance_tester": copy.deepcopy(ext_id),
                },
            },
            "sessions": {"tester": "sess-t", "acceptance_tester": "sess-at"},
            "user_events": [],
        }
        before_settings = copy.deepcopy(run_state["settings"])
        record = quota_route.assign(
            run_state,
            "tester",
            "openai/gpt-6-sol",
            at="t1",
            via=stage_models.VIA,
            effort="medium",
        )
        self.assertEqual("openai/gpt-6-sol", run_state["settings"]["roles"]["acceptance_tester"]["model"])
        self.assertEqual("medium", run_state["settings"]["roles"]["acceptance_tester"]["reasoning_effort"])
        self.assertEqual(ext_id, run_state["settings"]["transport_identities"]["role:acceptance_tester"])
        self.assertNotIn("acceptance_tester", run_state["sessions"])
        self.assertNotIn("acceptance_tester", run_state["settings"].get("route_origins", {}))
        self.assertEqual(
            "derived",
            role_route.origin(
                run_state["settings"], "acceptance_tester", run_state["settings"]["roles"]["acceptance_tester"]
            ),
        )
        self.assertIn("acceptance_tester", record["inherited_routes"])
        self.assertEqual("tester", record["inherited_routes"]["acceptance_tester"]["parent"])

        # A second change continues to sync acceptance_tester, and moving off an external provider pops stale identity.
        t2_state = copy.deepcopy(run_state)
        t2_state["user_events"] = []
        t2_state["settings"]["roles"]["tester"].pop("provider")
        t2_state["settings"]["transport_identities"].pop("role:tester")
        before_t2_no_ext = copy.deepcopy(t2_state["settings"])
        quota_route.assign(t2_state, "tester", "anthropic/claude-sonnet-5", at="t2", via=stage_models.VIA, effort="low")
        self.assertEqual("anthropic/claude-sonnet-5", t2_state["settings"]["roles"]["acceptance_tester"]["model"])
        self.assertNotIn("provider", t2_state["settings"]["roles"]["acceptance_tester"])
        self.assertNotIn("role:acceptance_tester", t2_state["settings"]["transport_identities"])
        self.assertEqual(before_t2_no_ext, quota_route.unassigned(t2_state, t2_state["settings"]))

        # Unassigning a derived external identity whose prior identity was absent pops role:acceptance_tester.
        onto_ext = copy.deepcopy(run_state)
        onto_ext["user_events"] = []
        onto_ext["settings"]["roles"]["acceptance_tester"] = {"engine": "opencode", "model": "old"}
        onto_ext["settings"]["transport_identities"].pop("role:acceptance_tester")
        before_onto_ext = copy.deepcopy(onto_ext["settings"])
        onto_record = quota_route.assign(
            onto_ext, "tester", "anthropic/claude-opus-5", at="t2", via=stage_models.VIA, effort="high"
        )
        self.assertIsNone(onto_record["inherited_routes"]["acceptance_tester"]["transport_identity"]["from"])
        self.assertEqual(ext_id, onto_ext["settings"]["transport_identities"]["role:acceptance_tester"])
        self.assertEqual(before_onto_ext, quota_route.unassigned(onto_ext, onto_ext["settings"]))

        # Unassigning restores both parent and derived routes cleanly after multiple assignments.
        quota_route.assign(run_state, "tester", "openai/gpt-6-nova", at="t2", via=stage_models.VIA, effort="low")
        self.assertEqual("openai/gpt-6-nova", run_state["settings"]["roles"]["acceptance_tester"]["model"])
        restored = quota_route.unassigned(run_state, run_state["settings"])
        self.assertEqual(before_settings, restored)

    def test_stage_model_action_checks_provider_specific_variants_for_the_selected_model(self):
        run_state = {
            "status": "PAUSED_BUDGET",
            "settings": {
                "engine": "opencode",
                "provider": "kilocode",
                "roles": {
                    "builder": {"model": "openai/gpt-6-sol", "reasoning_effort": "high"},
                    "tester": {"model": "kilo/xiaomi/mimo-v2", "reasoning_effort": "high"},
                },
            },
            "user_events": [],
        }
        fake = SimpleNamespace(CONFIGURED=True, check_models=lambda *_: None)
        for selected, expected in (("thinking", 0), ("not-listed", 2)):
            with self.subTest(selected=selected):
                runner = _StageModelRunner(run_state)
                runner.opencode = fake
                with patch(
                    "autocode_route_discovery.listed_levels", return_value={"kilo/z-ai/glm-5": ["instant", "thinking"]}
                ):
                    result = action_stage_model.apply(
                        runner,
                        SimpleNamespace(
                            stage_model=[
                                ("builder", "openai/gpt-6-sol", "medium"),
                                ("tester", "kilo/z-ai/glm-5", selected),
                            ]
                        ),
                        None,
                        run_state,
                        None,
                        "/tmp/run",
                        "/tmp/ws",
                        None,
                    )
                self.assertEqual(expected, result, runner.rejected)
                self.assertEqual("high", run_state["settings"]["roles"]["builder"]["reasoning_effort"])
                if expected == 0:
                    self.assertEqual("medium", runner.saved_state["settings"]["roles"]["builder"]["reasoning_effort"])
                    route = runner.saved_state["settings"]["roles"]["tester"]
                    self.assertEqual(("kilo/z-ai/glm-5", "thinking"), (route["model"], route["reasoning_effort"]))
                    self.assertEqual(
                        ["instant", "thinking"], runner.saved_state["settings"]["declared_variants"][route["model"]]
                    )
                else:
                    self.assertIsNone(runner.saved_state)

    def test_stage_model_action_default_effort_and_stale_child_refusal(self):
        run_state = {
            "status": "PAUSED_BUDGET",
            "settings": {
                "engine": "codex",
                "roles": {
                    "builder": {"engine": "codex", "model": "gpt-5.6-terra", "reasoning_effort": "medium"},
                    "tester": {"engine": "codex", "model": "gpt-6-luna", "reasoning_effort": "high"},
                    "acceptance_tester": {"engine": "codex", "model": "gpt-5.6-sol", "reasoning_effort": "high"},
                },
            },
            "sessions": {"tester": "s1", "acceptance_tester": "s2"},
            "user_events": [],
        }
        # Stale child lets stage_models re-apply the same parent model/effort so child catches up.
        self.assertIsNone(stage_models.refusal(run_state, "tester", "gpt-6-luna", "high"))

        # First change with tester starting at None -> 'high' preserves 'reasoning_effort': None key presence on undo.
        none_to_high = copy.deepcopy(run_state)
        none_to_high["settings"]["roles"]["tester"] = {
            "engine": "codex",
            "model": "gpt-5.6-sol",
            "reasoning_effort": None,
        }
        before_none = copy.deepcopy(none_to_high["settings"])
        runner0 = _StageModelRunner(none_to_high)
        self.assertEqual(
            0,
            action_stage_model.apply(
                runner0,
                SimpleNamespace(stage_model=("tester", "gpt-6-luna", "high")),
                None,
                none_to_high,
                None,
                "/tmp/run",
                "/tmp/ws",
                None,
            ),
        )
        self.assertTrue(runner0.saved_state["user_events"][-1]["settings_change"]["reasoning_effort"]["present"])
        self.assertEqual(before_none, quota_route.unassigned(runner0.saved_state, runner0.saved_state["settings"]))

        # Applying with effort='default' syncs child to None both on model change and effort-only change.
        run_state["settings"]["declared_variants"] = {"gpt-6-luna": ["low", "medium"], "gpt-5.6-sol": ["low", "high"]}
        run_state["settings"]["roles"]["tester"] = {
            "engine": "codex",
            "model": "gpt-5.6-sol",
            "reasoning_effort": "high",
        }
        run_state["settings"]["roles"]["acceptance_tester"] = {
            "engine": "codex",
            "model": "gpt-5.6-sol",
            "reasoning_effort": "high",
        }
        before_settings = copy.deepcopy(run_state["settings"])
        args = SimpleNamespace(stage_model=("tester", "gpt-6-luna", "default"))
        runner = _StageModelRunner(run_state)
        self.assertEqual(0, action_stage_model.apply(runner, args, None, run_state, None, "/tmp/run", "/tmp/ws", None))
        saved = runner.saved_state
        self.assertEqual("gpt-6-luna", saved["settings"]["roles"]["acceptance_tester"]["model"])
        self.assertIsNone(saved["settings"]["roles"]["acceptance_tester"]["reasoning_effort"])
        self.assertEqual(
            "gpt-5.6-sol", saved["user_events"][-1]["inherited_routes"]["acceptance_tester"]["from"]["model"]
        )
        self.assertEqual({"from": "high", "to": None, "named": True}, saved["user_events"][-1]["effort"])
        self.assertEqual({"from": "high", "to": None}, saved["user_events"][-1]["settings_change"]["reasoning_effort"])
        self.assertNotIn("effort_fits", saved["settings"])
        self.assertEqual(before_settings, quota_route.unassigned(saved, saved["settings"]))

        # When another role already has an effort_fits entry, setting tester to 'default' keeps that entry.
        keep_other = copy.deepcopy(run_state)
        keep_other["settings"]["effort_fits"] = {"builder": {"from": "high", "to": "medium", "reason": "route_fit"}}
        runner_keep = _StageModelRunner(keep_other)
        self.assertEqual(
            0, action_stage_model.apply(runner_keep, args, None, keep_other, None, "/tmp/run", "/tmp/ws", None)
        )
        self.assertEqual(["builder"], list(runner_keep.saved_state["settings"]["effort_fits"]))

        # Same-model change to default syncs stale/higher child effort even without assign() adding inherited_routes.
        same_model = {
            "status": "PAUSED_BUDGET",
            "settings": {
                "engine": "codex",
                "roles": {
                    "builder": {"engine": "codex", "model": "gpt-5.6-terra", "reasoning_effort": "medium"},
                    "tester": {"engine": "codex", "model": "gpt-6-luna", "reasoning_effort": "high"},
                    "acceptance_tester": {"engine": "codex", "model": "gpt-6-luna", "reasoning_effort": "high"},
                },
            },
            "user_events": [],
        }
        runner2 = _StageModelRunner(same_model)
        self.assertEqual(
            0,
            action_stage_model.apply(
                runner2,
                SimpleNamespace(stage_model=("tester", "gpt-6-luna", "default")),
                None,
                same_model,
                None,
                "/tmp/run",
                "/tmp/ws",
                None,
            ),
        )
        self.assertIsNone(runner2.saved_state["settings"]["roles"]["acceptance_tester"]["reasoning_effort"])
        self.assertEqual(
            "gpt-6-luna", runner2.saved_state["user_events"][-1]["inherited_routes"]["acceptance_tester"]["to"]["model"]
        )
        self.assertIn(
            "already runs gpt-6-luna at default",
            stage_models.refusal(runner2.saved_state, "tester", "gpt-6-luna", "default"),
        )

    def test_architect_cap_and_resolver_override_and_job_locks(self):
        run_state = {
            "status": "PAUSED_BUDGET",
            "settings": {
                "engine": "codex",
                "roles": {
                    "plan_reviewer": {"model": "gpt-5.6-sol", "reasoning_effort": "high"},
                    "task_planner": {"model": "gpt-6-astra", "reasoning_effort": "high"},
                    "architect": {"model": "gpt-5.6-sol", "reasoning_effort": "medium"},
                    "resolver": {"model": "gpt-6-astra", "reasoning_effort": "high"},
                },
            },
            "user_events": [],
        }
        # Updating task_planner syncs resolver, but does NOT hijack architect when plan_reviewer exists.
        quota_route.assign(run_state, "task_planner", "gpt-6-luna", at="t1", via=stage_models.VIA, effort="high")
        self.assertEqual("gpt-6-luna", run_state["settings"]["roles"]["resolver"]["model"])
        self.assertEqual("gpt-5.6-sol", run_state["settings"]["roles"]["architect"]["model"])

        # Updating plan_reviewer caps architect at ARCHITECT_MAX_EFFORT ("medium") and fits when medium is undeclared.
        run_state["settings"]["declared_variants"] = {"gpt-6-nova": ["low", "high"]}
        quota_route.assign(run_state, "plan_reviewer", "gpt-6-nova", at="t2", via=stage_models.VIA, effort="high")
        self.assertEqual("high", run_state["settings"]["roles"]["architect"]["reasoning_effort"])
        run_state["settings"]["declared_variants"] = {"gpt-6-astra": ["low", "medium", "high"]}
        quota_route.assign(run_state, "plan_reviewer", "gpt-6-astra", at="t3", via=stage_models.VIA, effort="high")
        self.assertEqual("medium", run_state["settings"]["roles"]["architect"]["reasoning_effort"])
        # Absent reasoning_effort on parent defaults architect to ARCHITECT_MAX_EFFORT; low stays low.
        del run_state["settings"]["roles"]["plan_reviewer"]["reasoning_effort"]
        run_state["settings"]["roles"]["architect"]["reasoning_effort"] = "low"
        self.assertEqual("medium", quota_route.inherited_route(run_state["settings"], "architect")["reasoning_effort"])
        run_state["settings"]["roles"]["plan_reviewer"]["reasoning_effort"] = "low"
        self.assertEqual("low", quota_route.inherited_route(run_state["settings"], "architect")["reasoning_effort"])
        # Overlong parent effort above medium caps to medium.
        run_state["settings"]["roles"]["plan_reviewer"]["reasoning_effort"] = "xhigh"
        self.assertEqual("medium", quota_route.inherited_route(run_state["settings"], "architect")["reasoning_effort"])

        # Explicit user override on resolver prevents parent sync.
        explicit = copy.deepcopy(run_state)
        explicit["settings"]["route_origins"] = {"resolver": "user_explicit"}
        quota_route.assign(explicit, "task_planner", "gpt-5.6-terra", at="t4", via=stage_models.VIA)
        self.assertEqual("gpt-6-luna", explicit["settings"]["roles"]["resolver"]["model"])

        # Prior direct route_assignment on child also locks child from automatic parent sync.
        assigned = copy.deepcopy(run_state)
        assigned["user_events"].append({"kind": quota_route.KIND, "role": "resolver", "to": "gpt-6-luna"})
        quota_route.assign(assigned, "task_planner", "gpt-5.6-terra", at="t4", via=stage_models.VIA)
        self.assertEqual("gpt-6-luna", assigned["settings"]["roles"]["resolver"]["model"])

        # Active stage or bound failed job retry locks child from syncing.
        live = {**copy.deepcopy(run_state), "active_stage": {"stage": "resolve"}}
        self.assertTrue(quota_route.derived_locked_by_job(live, "resolver"))
        quota_route.assign(live, "task_planner", "gpt-5.6-terra", at="t4", via=stage_models.VIA)
        self.assertEqual("gpt-6-luna", live["settings"]["roles"]["resolver"]["model"])

        paused_job = {
            **copy.deepcopy(run_state),
            "status": "PAUSED_JOB_FAILURE",
            "job_failure": {"stage": "resolve", "job_retry_token": "tok"},
        }
        self.assertTrue(quota_route.derived_locked_by_job(paused_job, "resolver"))
        authorized_job = {
            **copy.deepcopy(run_state),
            "status": "RUNNING",
            "job_failure": {"stage": "resolve", "job_retry_token": "tok"},
            "job_retry_authorization": {"consumed": False, "stage": "resolve", "token": "tok"},
        }
        self.assertTrue(quota_route.derived_locked_by_job(authorized_job, "resolver"))
        self.assertFalse(quota_route.derived_locked_by_job(authorized_job, "architect"))

        # Missing parent yields None from derived_parent / inherited_route / sync_derived_role.
        self.assertIsNone(quota_route.derived_parent({"roles": {}}, "resolver"))
        self.assertIsNone(quota_route.inherited_route({"roles": {}}, "architect"))
        missing_parent = {"settings": {"roles": {"architect": {"model": "m"}}}}
        self.assertIsNone(quota_route.sync_derived_role(missing_parent, "architect", parent_role="plan_reviewer"))
        self.assertEqual({"model": "m"}, missing_parent["settings"]["roles"]["architect"])

    def test_a_climbed_derived_role_keeps_its_rung_until_its_parent_moves(self):
        # The Resolver climbs its own route after a rejected report; a prepare sync that re-derived
        # it from an unmoved parent relaunched the retry on the rung that was just rejected.
        climbed = {
            "status": "PAUSED_INVALID_OUTPUT",
            "settings": {
                "engine": "codex",
                "roles": {
                    "task_planner": {"model": "gpt-6-astra", "reasoning_effort": "high"},
                    "resolver": {"model": "gpt-6-astra", "reasoning_effort": "xhigh"},
                },
            },
            "reasoning_escalations": [
                {
                    "role": "resolver",
                    "previous": {"model": "gpt-6-astra", "reasoning_effort": "high"},
                    "selected": {"model": "gpt-6-astra", "reasoning_effort": "xhigh"},
                }
            ],
            "user_events": [],
        }
        self.assertIsNone(quota_route.sync_derived_role(climbed, "resolver"))
        self.assertEqual("xhigh", climbed["settings"]["roles"]["resolver"]["reasoning_effort"])
        quota_route.assign(climbed, "task_planner", "gpt-6-luna", at="t5", via=stage_models.VIA, effort="high")
        self.assertEqual({"model": "gpt-6-luna", "reasoning_effort": "high"}, climbed["settings"]["roles"]["resolver"])

    def test_release_route_and_transport_inherit_cleanup(self):
        kilo = self._ext_identity("kilocode")
        kilo_v2 = {**copy.deepcopy(kilo), "identity": {**kilo["identity"], "version": "2.0"}}
        claude = self._ext_identity("claude")
        settings = {
            "provider": "opencode",
            "roles": {
                "builder": {"engine": "opencode", "provider": "kilocode", "model": "anthropic/claude-opus-5"},
                "tester": {"engine": "opencode", "provider": "kilocode", "model": "anthropic/claude-opus-5"},
                "acceptance_tester": {"engine": "opencode", "provider": "kilocode", "model": "anthropic/claude-opus-5"},
                "stuck_investigator": {
                    "engine": "opencode",
                    "provider": "kilocode",
                    "model": "anthropic/claude-opus-5",
                },
            },
            "transport_identities": {
                "opencode": {"provider": "opencode"},
                "role:builder": copy.deepcopy(kilo),
                "role:tester": copy.deepcopy(kilo_v2),
                "role:acceptance_tester": copy.deepcopy(claude),
                "role:stuck_investigator": copy.deepcopy(kilo),
            },
        }
        # Re-inheriting prefers the explicit parent source over another role sharing the same provider.
        self.assertEqual(kilo_v2, role_transport.inherit(settings, "acceptance_tester", "tester"))
        self.assertEqual(kilo_v2, settings["transport_identities"]["role:acceptance_tester"])
        # When the direct source lacks a matching identity, inherit falls back across other role:* identities.
        saved_tester_id = settings["transport_identities"].pop("role:tester")
        settings["transport_identities"].pop("role:acceptance_tester")
        self.assertEqual(kilo, role_transport.inherit(settings, "acceptance_tester", "tester"))
        self.assertEqual(kilo, settings["transport_identities"]["role:acceptance_tester"])
        settings["transport_identities"]["role:tester"] = saved_tester_id
        # Moving to the whole-run provider pops any stale external identity instead of copying an identity of that provider.
        settings["roles"]["acceptance_tester"]["provider"] = "opencode"
        settings["transport_identities"]["role:tester"] = {"provider": "opencode"}
        self.assertIsNone(role_transport.inherit(settings, "acceptance_tester", "tester"))
        self.assertNotIn("role:acceptance_tester", settings["transport_identities"])
        settings["transport_identities"]["role:tester"] = saved_tester_id
        # If target switches to an external provider with no matching source or sibling identity, stale identity is popped.
        settings["transport_identities"]["role:acceptance_tester"] = copy.deepcopy(claude)
        settings["roles"]["acceptance_tester"]["provider"] = "other_tool"
        self.assertIsNone(role_transport.inherit(settings, "acceptance_tester", "tester"))
        self.assertNotIn("role:acceptance_tester", settings["transport_identities"])
        with self.assertRaisesRegex(ValueError, "missing for acceptance_tester"):
            role_transport.validate(settings)
        settings["roles"]["acceptance_tester"].pop("provider")
        # Release pops both stuck_investigator role and its transport identity so validate() passes cleanly.
        released = stuck_job.release_route({"settings": settings})
        self.assertEqual("kilocode", released["provider"])
        self.assertNotIn("role:stuck_investigator", settings["transport_identities"])
        role_transport.validate(settings)

    def test_autoreview_and_autoresolver_prepare_sync_already_materialized_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = tmp
            run_state = {
                "workspace": ws,
                "task": "Task",
                "goal_contract": {"hash": "h", "body": {"acceptance_criteria": []}},
                "current_task": {"id": "T1"},
                "resolution_request": {
                    "contract_hash": "h",
                    "task_id": "T1",
                    "source_output": __file__,
                    "evidence_hashes": {__file__: "d"},
                    "source_revision": "rev",
                },
                "diagnosis_request": {"contract_hash": "h", "source_revision": "rev", "evidence_hashes": {}},
                "settings": {
                    "engine": "codex",
                    "roles": {
                        "tester": {"engine": "codex", "model": "gpt-6-luna", "reasoning_effort": "high"},
                        "acceptance_tester": {"engine": "codex", "model": "gpt-5.6-sol", "reasoning_effort": "high"},
                        "plan_reviewer": {"engine": "codex", "model": "gpt-6-luna", "reasoning_effort": "high"},
                        "architect": {"engine": "codex", "model": "gpt-6-astra", "reasoning_effort": "medium"},
                        "task_planner": {"engine": "codex", "model": "gpt-5.6-sol", "reasoning_effort": "high"},
                        "resolver": {"engine": "codex", "model": "gpt-6-astra", "reasoning_effort": "high"},
                    },
                },
            }
            fresh_state = copy.deepcopy(run_state)
            for derived in ("acceptance_tester", "architect", "resolver"):
                fresh_state["settings"]["roles"].pop(derived)
            with (
                patch.object(autoreview.acceptance_tests_job, "prompt", return_value=("p", {})),
                patch.object(autoreview.design_check_job, "prompt", return_value=("p", {})),
                patch.object(autoreview.autoplanner, "workspace_inventory", return_value={}),
                patch.object(autoreview.autoplanner, "engine_for", return_value="codex"),
                patch.object(autoresolver, "guard"),
                patch.object(autoresolver, "diagnosis_guard"),
                patch.object(autoresolver.failures, "repeated", return_value=False),
                patch.object(
                    autoresolver,
                    "execution_request",
                    return_value=SimpleNamespace(
                        prompt="CURRENT HANDOFF DATA\n{}",
                        metrics={},
                        schema={"properties": {"status": {}, "user_request": {"properties": {}}}, "required": []},
                    ),
                ),
            ):
                autoreview.prepare(run_state, "write_acceptance_tests", None, None)
                autoreview.prepare(run_state, "check_design", None, None)
                autoresolver.prepare(run_state, "resolve", None, None)
                self.assertEqual("gpt-5.6-sol", run_state["settings"]["roles"]["resolver"]["model"])
                run_state["settings"]["roles"]["resolver"]["model"] = "stale"
                autoresolver.prepare(run_state, "diagnose", None, None)
                # Fresh (unmaterialized) roles still materialize via the fallback creation branch.
                autoreview.prepare(fresh_state, "write_acceptance_tests", None, None)
                autoreview.prepare(fresh_state, "check_design", None, None)
                autoresolver.prepare(fresh_state, "resolve", None, None)
                fresh_state["settings"]["roles"].pop("resolver")
                autoresolver.prepare(fresh_state, "diagnose", None, None)
            self.assertEqual("gpt-6-luna", run_state["settings"]["roles"]["acceptance_tester"]["model"])
            self.assertEqual(
                ("gpt-6-luna", "medium"),
                (
                    run_state["settings"]["roles"]["architect"]["model"],
                    run_state["settings"]["roles"]["architect"]["reasoning_effort"],
                ),
            )
            self.assertEqual("gpt-5.6-sol", run_state["settings"]["roles"]["resolver"]["model"])
            self.assertEqual("gpt-6-luna", fresh_state["settings"]["roles"]["acceptance_tester"]["model"])
            self.assertEqual(
                ("gpt-6-luna", "medium"),
                (
                    fresh_state["settings"]["roles"]["architect"]["model"],
                    fresh_state["settings"]["roles"]["architect"]["reasoning_effort"],
                ),
            )
            self.assertEqual("gpt-5.6-sol", fresh_state["settings"]["roles"]["resolver"]["model"])

            # Verify package-relative import path (`from .. import autocode_quota_route`) binds cleanly too.
            pkg_root = str(Path(__file__).resolve().parent.parent)
            prior_tools = {k: v for k, v in sys.modules.items() if k == "tools" or k.startswith("tools.")}
            added_sys_path = pkg_root not in sys.path
            if added_sys_path:
                sys.path.insert(0, pkg_root)
            try:
                pkg_autoreview = importlib.import_module("tools.units.autoreview")
                pkg_autoresolver = importlib.import_module("tools.units.autoresolver")
                self.assertIs(
                    pkg_autoreview.quota_route.sync_derived_role, pkg_autoresolver.quota_route.sync_derived_role
                )
                self.assertTrue(callable(pkg_autoreview.quota_route.escalation.unclimbed))
            finally:
                if added_sys_path and pkg_root in sys.path:
                    sys.path.remove(pkg_root)
                for key in list(sys.modules):
                    if key == "tools" or key.startswith("tools."):
                        if key in prior_tools:
                            sys.modules[key] = prior_tools[key]
                        else:
                            sys.modules.pop(key, None)

    def test_repeatable_stage_model_parser_and_atomic_planner_reviewer_swap(self):
        # #4398: --stage-model parses repeatedly via action="append" and swaps coupled stages atomically.
        import autocode_args

        parser = autocode_args.build_parser(None, autocode_args.DEFAULT_ROLE_MODELS)
        parsed_none = parser.parse_args(["--status"])
        self.assertIsNone(parsed_none.stage_model)
        parsed = parser.parse_args(
            [
                "--stage-model",
                "planner",
                "gpt-6-luna",
                "high",
                "--stage-model",
                "plan_reviewer",
                "gpt-5.6-sol",
                "high",
            ]
        )
        self.assertEqual(
            [["planner", "gpt-6-luna", "high"], ["plan_reviewer", "gpt-5.6-sol", "high"]],
            parsed.stage_model,
        )

        run_state = {
            "status": "PAUSED_OUTPUT_CAP",
            "settings": {
                "engine": "codex",
                "roles": {
                    "planner": {"engine": "codex", "model": "gpt-5.6-sol", "reasoning_effort": "high"},
                    "plan_reviewer": {"engine": "codex", "model": "gpt-6-luna", "reasoning_effort": "high"},
                },
            },
            "sessions": {"planner": "p1", "plan_reviewer": "pr1"},
            "user_events": [],
        }
        before = copy.deepcopy(run_state["settings"])
        runner = _StageModelRunner(run_state)
        self.assertEqual(
            0,
            action_stage_model.apply(
                runner,
                SimpleNamespace(stage_model=parsed.stage_model),
                None,
                run_state,
                None,
                "/tmp/run",
                "/tmp/ws",
                None,
            ),
        )
        saved = runner.saved_state
        self.assertEqual("gpt-6-luna", saved["settings"]["roles"]["planner"]["model"])
        self.assertEqual("gpt-5.6-sol", saved["settings"]["roles"]["plan_reviewer"]["model"])
        self.assertEqual("user_explicit", saved["settings"]["route_origins"]["planner"])
        self.assertEqual("user_explicit", saved["settings"]["route_origins"]["plan_reviewer"])
        self.assertEqual(before, quota_route.unassigned(saved, saved["settings"]))


class _Tool:
    """A signed-in tool facade with a fixed model listing: what ``route_tool.bind`` and the list read."""

    CONFIGURED = True

    def __init__(self, name, models, *, signed_in=True):
        self.name, self.models, self.signed = name, list(models), signed_in

    def available_models(self, _workspace):
        return list(self.models)

    def check_models(self, routes, _workspace):
        for route in routes.values():
            if route["model"] not in self.models:
                raise RuntimeError(f"{self.name} does not list {route['model']}")

    def check_subscription_routes(self, _routes, _workspace):
        if not self.signed:
            raise RuntimeError(f"{self.name} is not signed in")

    def local_settings(self, _workspace):
        return {
            "engine": self.name,
            "identity_version": 1,
            "executable": f"/usr/bin/{self.name}",
            "config_sha256": "a" * 64,
        }


KILO = _Tool("kilocode", ["z-ai/glm-5.3", "xiaomi/mimo-v2.6-pro"])
TOOLS = {
    "kilocode": KILO,
    "claude": _Tool("claude", ["claude-sonnet-5-5", "claude-opus-5-5"]),
    "codex": _Tool("codex", ["gpt-6.2-sol"]),
}


def kilo_run():
    """A Kilo run paused between stages, as #4445's run 20261202-113659-agent-b3d23b was."""
    roles = {
        "builder": {"engine": "opencode", "provider": "kilocode", "model": "xiaomi/mimo-v2.6-pro"},
        "tester": {"engine": "opencode", "provider": "kilocode", "model": "z-ai/glm-5.3", "reasoning_effort": "high"},
    }
    return {
        "status": "PAUSED_REPEATED_FAILURE",
        "settings": {"engine": "opencode", "provider": "kilocode", "roles": roles},
        "sessions": {"tester": "t1", "builder": "b1"},
        "user_events": [],
    }


class MoveToAnotherToolTests(unittest.TestCase):
    """#4445: a saved run's remaining stages move to another connected tool, as a new run's would start there."""

    def setUp(self):
        resolve = patch.object(providers, "resolve", side_effect=TOOLS.__getitem__)
        resolve.start()
        self.addCleanup(resolve.stop)

    def apply(self, run_state, *picks):
        runner = _StageModelRunner(run_state)
        runner.opencode = KILO
        code = action_stage_model.apply(
            runner, SimpleNamespace(stage_model=list(picks)), None, run_state, None, "/tmp/run", "/tmp/ws", None
        )
        return code, runner

    def test_the_list_offers_every_other_signed_in_tools_models_named_for_the_set_command(self):
        installed = lambda executable: f"/usr/bin/{executable}" if executable in ("claude", "codex") else None  # noqa: E731
        listed = stage_models.view(kilo_run(), "/runs/r", "/ws", resolve=TOOLS.__getitem__, which=installed, environ={})
        tester = next(stage for stage in listed["stages"] if stage["id"] == "tester")
        offered = {option["model"]: option["tool"] for option in tester["options"]}
        self.assertEqual("kilocode", tester["tool"])
        self.assertEqual("kilocode", offered["z-ai/glm-5.3"], "the stage's own tool's models are named bare")
        self.assertEqual("codex", offered["codex:gpt-6.2-sol"])
        self.assertEqual("claude", offered["claude:claude-opus-5-5"])
        self.assertEqual(
            [
                {"tool": "claude", "label": "Claude Code", "stop": None},
                {"tool": "codex", "label": "Codex", "stop": None},
            ],
            listed["tools"],
        )
        self.assertIsNone(listed["tools_stop"])
        codex_run = state()
        codex_listed = stage_models.view(codex_run, "/runs/r", "/ws", which=installed, environ={})
        self.assertEqual(([], stage_models.CODEX_KEEPS), (codex_listed["tools"], codex_listed["tools_stop"]))
        switched_off = stage_models.view(
            kilo_run(),
            "/runs/r",
            "/ws",
            resolve=TOOLS.__getitem__,
            which=installed,
            environ={"AUTOCODE_SECOND_VENDOR": "off"},
        )
        self.assertEqual([], switched_off["tools"], "the test suites' switch keeps real tools out of fixture runs")

    def test_a_stage_moves_to_another_tool_and_back_and_every_other_stage_keeps_its_own(self):
        run_state = kilo_run()
        before = copy.deepcopy(run_state["settings"])
        code, runner = self.apply(run_state, ["tester", "codex:gpt-6.2-sol", "high"])
        self.assertEqual((0, None), (code, runner.rejected))
        saved = runner.saved_state
        tester = saved["settings"]["roles"]["tester"]
        self.assertEqual(
            ("opencode", "codex", "gpt-6.2-sol", "high"),
            tuple(tester[k] for k in ("engine", "provider", "model", "reasoning_effort")),
        )
        self.assertEqual("codex", saved["settings"]["transport_identities"]["role:tester"]["provider"])
        self.assertEqual(before["roles"]["builder"], saved["settings"]["roles"]["builder"])
        self.assertNotIn("tester", saved["sessions"], "the stage's next launch starts fresh on the new tool")
        event = saved["user_events"][-1]
        self.assertEqual(
            ("stage_models", "z-ai/glm-5.3", "gpt-6.2-sol", {"from": "kilocode", "to": "codex"}),
            (event["via"], event["from"], event["to"], event["tool"]),
        )
        role_transport.validate(saved["settings"])
        self.assertEqual(before, quota_route.unassigned(saved, saved["settings"]))
        # Listed again, the stage's own tool is now Codex: its models are bare and Kilo's are named.
        self.assertEqual(("codex", "gpt-6.2-sol"), (stage_models.tool(saved["settings"], "tester"), "gpt-6.2-sol"))
        self.assertIn("already runs", stage_models.refusal(saved, "tester", "gpt-6.2-sol", "high"))
        self.assertIn("already runs", stage_models.refusal(saved, "tester", "codex:gpt-6.2-sol", "high"))
        back_code, back = self.apply(copy.deepcopy(saved), ["tester", "kilocode:z-ai/glm-5.3", "high"])
        self.assertEqual((0, None), (back_code, back.rejected))
        returned = back.saved_state["settings"]
        self.assertEqual("kilocode", returned["roles"]["tester"]["provider"])
        self.assertNotIn("role:tester", returned.get("transport_identities") or {})

    def test_the_builder_and_tester_move_together_to_the_new_defaults(self):
        code, runner = self.apply(
            kilo_run(), ["builder", "claude:claude-sonnet-5-5", "default"], ["tester", "codex:gpt-6.2-sol", "high"]
        )
        self.assertEqual((0, None), (code, runner.rejected))
        roles = runner.saved_state["settings"]["roles"]
        self.assertEqual(("claude", "codex"), (roles["builder"]["provider"], roles["tester"]["provider"]))

    def test_mixed_codex_run_offers_other_tools_for_its_external_stages(self):
        run_state = state("PAUSED_STAGE_ABANDONED", user_events=[])
        saved = run_state["settings"]
        saved["provider"] = "opencode"
        saved["roles"]["tester"].update(engine="opencode", provider="kilocode", model="z-ai/glm-5.3")
        saved["transport_identities"] = {
            "role:tester": {"provider": "kilocode", "identity": KILO.local_settings("/ws")}
        }
        installed = lambda executable: f"/usr/bin/{executable}" if executable in ("claude", "codex") else None  # noqa: E731
        listed = stage_models.view(run_state, "/runs/r", "/ws", resolve=TOOLS.__getitem__, which=installed, environ={})
        builder, tester = listed["stages"]
        native = stage_models.view(state(), "/runs/r", "/ws", resolve=TOOLS.__getitem__, which=installed, environ={})
        self.assertEqual(
            [row["model"] for row in native["stages"][0]["options"]],
            [row["model"] for row in builder["options"]],
        )
        self.assertIsNone(listed["tools_stop"])
        self.assertIn("claude:claude-opus-5-5", {row["model"] for row in tester["options"]})
        self.assertNotIn("claude:claude-opus-5-5", {row["model"] for row in builder["options"]})
        self.assertFalse(any(row["tool"] == "codex" for row in tester["options"]))

    def test_codex_runs_can_move_a_stage_already_bound_to_another_tool(self):
        run_state = state("PAUSED_STAGE_ABANDONED", user_events=[])
        saved = run_state["settings"]
        saved["provider"] = "opencode"
        saved["roles"]["tester"].update(engine="opencode", provider="claude", model="claude-opus-5-5")
        saved["transport_identities"] = {
            "role:tester": {"provider": "claude", "identity": TOOLS["claude"].local_settings("/ws")}
        }
        code, runner = self.apply(run_state, ["tester", "kilocode:z-ai/glm-5.3", "high"])
        self.assertEqual((0, None), (code, runner.rejected))
        route = runner.saved_state["settings"]["roles"]["tester"]
        self.assertEqual(("opencode", "kilocode", "z-ai/glm-5.3"), (route["engine"], route["provider"], route["model"]))
        self.assertEqual("codex", runner.saved_state["settings"]["engine"])

    def test_a_move_a_launch_would_refuse_saves_nothing(self):
        TOOLS["gemini"] = _Tool("gemini", ["gemini-3-pro"], signed_in=False)
        self.addCleanup(TOOLS.pop, "gemini")
        codex_engine = state()
        cases = (
            (kilo_run(), ["tester", "codex:gpt-9", "high"], "codex does not list gpt-9"),
            (kilo_run(), ["tester", "gemini:gemini-3-pro", "high"], "cannot take the Tester here"),
            (kilo_run(), ["tester", "nosuch:model", "high"], ""),
            (codex_engine, ["tester", "claude:claude-opus-5-5", "high"], stage_models.CODEX_KEEPS),
        )
        for run_state, pick, refused in cases:
            with self.subTest(pick=pick[1]):
                saved = copy.deepcopy(run_state)
                code, runner = self.apply(run_state, pick)
                self.assertEqual(2, code)
                self.assertIn(refused, runner.rejected)
                self.assertIsNone(runner.saved_state)
                self.assertEqual(saved, run_state)


if __name__ == "__main__":
    unittest.main()
