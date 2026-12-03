"""One route record per role: the tool, the account, the model and why it is there (#1426)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autocode as runner
import autocode_configure
import autocode_milestones as milestones
import autocode_opencode as oc
import autocode_planning as planning
import autocode_role_route as role_route
import autopilot

from . import test_planning

GLM = "zai-coding-plan/glm-5.3"
MIMO = "xiaomi-token-plan-sgp/mimo-v2.6-pro"
GATEWAY = "kilo/anthropic/claude-opus-5.5"
LUNA = "openai/gpt-6-luna"


class RouteRecordTests(unittest.TestCase):
    def test_the_account_is_the_billing_segment_of_the_model_id(self):
        self.assertEqual("zai-coding-plan", role_route.account(GLM))
        self.assertEqual("kilo", role_route.account(GATEWAY))
        # A bare model bills whichever login the engine itself holds, so no route can name it.
        self.assertIsNone(role_route.account("gpt-5.6-sol"))
        self.assertIsNone(role_route.account(None))
        self.assertIsNone(role_route.account("/glm-5.3"))

    def test_the_tool_is_the_roles_provider_else_the_runs(self):
        run = {"engine": "opencode", "provider": "kilocode", "roles": {"tester": {"model": GLM}}}
        self.assertEqual("kilocode", role_route.provider(run, "tester"))
        self.assertEqual(
            "claude",
            role_route.provider({**run, "roles": {"tester": {"model": GLM, "provider": "claude"}}}, "tester"),
        )
        # Naming the default facade is not naming another tool, so the run's tool still answers.
        self.assertEqual(
            "kilocode",
            role_route.provider({**run, "roles": {"tester": {"model": GLM, "provider": "opencode"}}}, "tester"),
        )
        self.assertEqual("opencode", role_route.provider({"engine": "opencode", "roles": {"tester": {}}}, "tester"))

    def test_the_codex_engine_is_its_own_transport_so_it_names_itself(self):
        self.assertEqual(
            "codex",
            role_route.provider({"engine": "codex", "roles": {"tester": {"model": "gpt-5.6-sol"}}}, "tester"),
        )
        self.assertEqual("codex", role_route.provider({}, "tester"))
        # A role's own engine decides, not the run's.
        per_role = {"engine": "codex", "roles": {"tester": {"engine": "opencode", "model": GLM}}}
        self.assertEqual("opencode", role_route.engine(per_role, "tester"))
        self.assertEqual("codex", role_route.engine(per_role, "builder"))
        self.assertEqual("opencode", role_route.provider(per_role, "tester"))
        self.assertEqual("codex", role_route.provider(per_role, "builder"))

    def test_the_origin_is_read_from_the_record_that_moved_the_route_last(self):
        route = {"model": GLM, "reasoning_effort": "high"}
        saved = {"route_origins": {"tester": "user_explicit"}}
        self.assertEqual(
            "quota_assigned", role_route.origin(saved, "tester", route, assignments=[{"role": "tester", "to": GLM}])
        )
        # An assignment for another role, or to a model this route no longer runs, is not its cause.
        self.assertEqual(
            "user_explicit", role_route.origin(saved, "tester", route, assignments=[{"role": "builder", "to": GLM}])
        )
        self.assertEqual(
            "user_explicit", role_route.origin(saved, "tester", route, assignments=[{"role": "tester", "to": MIMO}])
        )

        strong = {"builder_retry": {"strong_model": MIMO}, "route_origins": {"builder": "runner_default"}}
        attempted = {"model": MIMO}
        self.assertEqual(
            "stronger_attempt", role_route.origin(strong, "builder", attempted, retries=[{"action": "escalate"}])
        )
        self.assertEqual(
            "runner_default", role_route.origin(strong, "builder", attempted, retries=[{"action": "keep"}])
        )
        self.assertEqual("runner_default", role_route.origin(strong, "builder", attempted))
        # Only the Builder has a stronger attempt; another role on that model was not moved by it.
        self.assertEqual("unrecorded", role_route.origin(strong, "tester", attempted, retries=[{"action": "escalate"}]))

        self.assertEqual(
            "escalated", role_route.origin({}, "tester", route, escalations=[{"role": "tester", "selected": route}])
        )
        self.assertEqual(
            "unrecorded",
            role_route.origin(
                {},
                "tester",
                route,
                escalations=[{"role": "tester", "selected": {"model": GLM, "reasoning_effort": "medium"}}],
            ),
            "a climb to another reasoning level is not this route's cause",
        )

        for origin in role_route.CONFIGURED_ORIGINS:
            self.assertEqual(origin, role_route.origin({"route_origins": {"tester": origin}}, "tester", route))
        self.assertEqual("derived", role_route.origin({}, "resolver", {"model": GLM}))
        self.assertEqual("unrecorded", role_route.origin({}, "tester", route))
        self.assertEqual("unrecorded", role_route.origin({}, "tester", {}), "no route, no reason")
        # A word that is not one of the closed set is not an origin; nothing may invent one.
        self.assertEqual("unrecorded", role_route.origin({"route_origins": {"tester": "guessed"}}, "tester", route))
        # A cause that is not a record of anything is not evidence.
        self.assertEqual(
            "unrecorded", role_route.origin({}, "tester", route, assignments=["tester"], escalations=[None])
        )

    def test_a_record_carries_every_part_of_one_route(self):
        settings = {
            "engine": "opencode",
            "provider": "kilocode",
            "roles": {"tester": {"model": GATEWAY, "reasoning_effort": "high"}},
        }
        self.assertEqual(
            {
                "model": GATEWAY,
                "engine": "opencode",
                "job": "Tester",
                "reasoning_effort": "high",
                "provider": "kilocode",
                "account": "kilo",
                "origin": "unrecorded",
            },
            role_route.record({"settings": settings}, "tester"),
        )
        self.assertEqual(
            {
                "model": None,
                "engine": "codex",
                "job": "Tester",
                "reasoning_effort": None,
                "provider": "codex",
                "account": None,
                "origin": "unrecorded",
            },
            role_route.record({}, "tester"),
            "a role with no saved route still answers, so a caller never branches on it",
        )

    def test_records_answer_for_every_configured_role_of_a_run(self):
        state = {
            "settings": {
                "engine": "opencode",
                "provider": "kilocode",
                "route_origins": {"tester": "user_explicit"},
                "roles": {
                    "tester": {"model": GLM, "reasoning_effort": "high"},
                    "builder": {"model": MIMO},
                    "orchestrator": "no model runs here",
                },
            },
            "reasoning_escalations": [{"role": "builder", "selected": {"model": MIMO, "reasoning_effort": None}}],
        }
        records = role_route.records(state, [{"role": "tester", "to": GLM}])
        self.assertEqual(("builder", "tester"), tuple(records))
        self.assertEqual("quota_assigned", records["tester"]["origin"], "the newest cause wins over the saved one")
        self.assertEqual("escalated", records["builder"]["origin"])
        self.assertEqual("xiaomi-token-plan-sgp", records["builder"]["account"])
        self.assertNotIn("orchestrator", records, "a stage with no model has no route")
        self.assertEqual({}, role_route.records({}))
        self.assertEqual({}, role_route.records({"settings": {"roles": None}}))

    def test_a_new_runs_origins_say_whose_choice_each_route_was(self):
        roles = {"tester": {}, "builder": {}}
        self.assertEqual(
            {"tester": "user_explicit", "builder": "runner_default"},
            role_route.origins(SimpleNamespace(tester_model=GLM), roles, {}, None),
        )
        # A model an earlier command of this conversation named is the person's choice too.
        self.assertEqual(
            {"tester": "user_explicit"}, role_route.origins(SimpleNamespace(), {"tester": {}}, {"tester": GLM}, None)
        )
        self.assertEqual(
            {"tester": "single_model", "builder": "single_model"},
            role_route.origins(SimpleNamespace(tester_model=GLM), roles, {}, LUNA),
            "--single-model names every route, so none of them is the runner's choice",
        )
        # --planner-model names the Requirements route too (autocode_configure.configure_joint).
        named = SimpleNamespace(planner_model=MIMO)
        self.assertEqual({"requirements": "user_explicit"}, role_route.origins(named, {"requirements": {}}, {}, None))
        self.assertEqual(
            {"requirements": "runner_default"}, role_route.origins(SimpleNamespace(), {"requirements": {}}, {}, None)
        )
        # Second-vendor checker routes carry their own origin rather than user_explicit (#4472).
        second_args = SimpleNamespace(
            plan_reviewer_model="gpt-6.2-sol",
            tester_model="claude-sonnet-5-5",
            completion_model="gpt-6.2-sol",
            _second_vendor={
                "provider": "codex",
                "roles": {"plan_reviewer": "gpt-6.2-sol", "completion": "gpt-6.2-sol"},
            },
        )
        self.assertEqual(
            {
                "plan_reviewer": "second_vendor",
                "tester": "user_explicit",
                "completion": "second_vendor",
                "builder": "runner_default",
            },
            role_route.origins(
                second_args,
                {"plan_reviewer": {}, "tester": {}, "completion": {}, "builder": {}},
                {},
                None,
            ),
        )
        self.assertEqual("second-vendor check", role_route._LABELS[role_route.SECOND_VENDOR])
        self.assertEqual({}, role_route.origins(SimpleNamespace(), {}, {}, None))

    def test_a_saved_run_re_records_only_the_routes_a_flag_moved(self):
        settings = {
            "route_origins": {"planner": "runner_default", "builder": "runner_default"},
            "roles": {"planner": {}, "builder": {}},
        }
        role_route.moved(SimpleNamespace(planner_model=MIMO), settings)
        self.assertEqual({"planner": "user_explicit", "builder": "runner_default"}, settings["route_origins"])
        # A launch that names nothing leaves the record alone, so a saved run's hash is stable.
        before = dict(settings)
        role_route.moved(SimpleNamespace(), settings)
        self.assertEqual(before, settings)
        # A run saved before the record existed gains one only for the routes it moves.
        legacy = {"roles": {"planner": {}, "builder": {}}}
        role_route.moved(SimpleNamespace(), legacy)
        self.assertNotIn("route_origins", legacy)
        role_route.moved(SimpleNamespace(builder_model=GLM), legacy)
        self.assertEqual({"builder": "user_explicit"}, legacy["route_origins"])


class ConfiguredRouteOriginTests(unittest.TestCase):
    """The record configure saves, through the same call the runner makes."""

    def setUp(self):
        provider_patch = patch.object(runner, "opencode", oc)
        provider_patch.start()
        self.addCleanup(provider_patch.stop)
        # Hermetic default-provider resolution; see test_planning.PlanningTests.setUp.
        config_home = tempfile.TemporaryDirectory()
        self.addCleanup(config_home.cleanup)
        env_patch = patch.dict(os.environ, {"XDG_CONFIG_HOME": config_home.name})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        previous_provider = os.environ.pop("AUTOCODE_PROVIDER", None)
        if previous_provider is not None:
            self.addCleanup(os.environ.__setitem__, "AUTOCODE_PROVIDER", previous_provider)
        # Route-origin assertions use an empty fixture inventory, including
        # configure calls made directly after the public argument parser.
        levels = patch.object(autocode_configure, "_listed_levels", return_value={})
        discovery = patch(
            "autocode_route_discovery.discover", return_value={"tool": "opencode", "candidates": [], "accounts": []}
        )
        no_metadata = patch(
            "autocode_captured_process.run_metadata",
            side_effect=AssertionError("Route-origin fixtures must not invoke a metadata CLI"),
        )
        for boundary in (levels, discovery, no_metadata):
            boundary.start()
            self.addCleanup(boundary.stop)

    configure_args = test_planning.PlanningTests.configure_args

    def configure(self, state, **overrides):
        with patch.object(oc, "local_settings", return_value={"engine": "opencode"}):
            return autocode_configure.configure(
                self.configure_args(**overrides),
                state,
                planning=planning,
                milestones=milestones,
                autopilot=autopilot,
                opencode=runner.opencode,
            )

    def test_model_default_effort_is_preserved_at_new_run_and_resume(self):
        for role in ("builder", "tester", "planner", "requirements", "plan_reviewer", "task_planner"):
            with self.subTest(role=role):
                args = {f"{role}_reasoning_effort": "default"}
                settings = self.configure({"workspace": "/fixture", "iteration": 0}, **args)
                self.assertIsNone(settings["roles"][role]["reasoning_effort"])
                self.assertEqual("user_explicit", settings["effort_origins"][role])
                state = {"workspace": "/fixture", "iteration": 0, "settings": settings}
                settings["roles"][role]["reasoning_effort"] = "high"
                resumed = self.configure(state, **args)
                self.assertIsNone(resumed["roles"][role]["reasoning_effort"])
                self.assertEqual("user_explicit", resumed["effort_origins"][role])

    def test_reviewer_effort_origin_is_independent_of_explicit_model(self):
        for effort, origin in ((None, "runner_default"), ("medium", "user_explicit")):
            with self.subTest(effort=effort):
                settings = self.configure(
                    {"workspace": "/fixture", "iteration": 0},
                    plan_reviewer_model="openai/gpt-6-sol",
                    plan_reviewer_reasoning_effort=effort,
                )
                self.assertEqual("user_explicit", settings["route_origins"]["plan_reviewer"])
                self.assertEqual(origin, settings["effort_origins"]["plan_reviewer"])

    def test_saved_effort_keeps_its_origin_unless_an_effort_override_is_named(self):
        settings = self.configure({"workspace": "/fixture", "iteration": 0})
        settings.pop("effort_origins")  # legacy saved settings, not a guessed origin
        settings["roles"]["plan_reviewer"]["reasoning_effort"] = "medium"
        state = {"workspace": "/fixture", "iteration": 0, "settings": settings}
        kept = self.configure(state, plan_reviewer_model="openai/gpt-6-sol")
        self.assertNotIn("effort_origins", kept)
        moved = self.configure(state, plan_reviewer_reasoning_effort="high")
        self.assertEqual("user_explicit", moved["effort_origins"]["plan_reviewer"])
        self.assertNotIn("effort_origins", settings, "configure must not mutate the input checkpoint")

    def test_project_reviewer_effort_is_explicit_after_the_public_parser_loads_it(self):
        import autocode_args

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / ".autocode").mkdir()
            (project / ".autocode/config.toml").write_text('plan-reviewer-reasoning-effort = "medium"\n')
            args, _ = autocode_args.parse(None, ["Build a greeting", "--workspace", directory], oc.DEFAULT_MODELS)
            with patch.object(oc, "local_settings", return_value={"engine": "opencode"}):
                settings = autocode_configure.configure(
                    args,
                    {"workspace": directory, "iteration": 0},
                    planning=planning,
                    milestones=milestones,
                    autopilot=autopilot,
                    opencode=oc,
                )
            self.assertEqual("user_explicit", settings["effort_origins"]["plan_reviewer"])

    def test_ignored_global_effort_does_not_pin_a_different_reviewer_default(self):
        settings = self.configure({"workspace": "/fixture", "iteration": 0}, reasoning_effort="medium")
        self.assertEqual("high", settings["roles"]["plan_reviewer"]["reasoning_effort"])
        self.assertEqual("runner_default", settings["effort_origins"]["plan_reviewer"])

    def test_auto_selected_effort_and_applicable_global_override_have_distinct_origins(self):
        for selected, global_effort, expected in (
            (True, None, "auto_selected"),
            (True, "medium", "user_explicit"),
            (False, None, "runner_default"),
        ):
            with self.subTest(selected=selected, global_effort=global_effort):
                settings = {"roles": {"plan_reviewer": {"reasoning_effort": "medium"}}}
                if selected:
                    settings["route_selection"] = {"routes": {"plan_reviewer": {"origin": "auto_selected"}}}
                role_route.record_efforts(SimpleNamespace(reasoning_effort=global_effort), settings, fresh=True)
                self.assertEqual(expected, settings["effort_origins"]["plan_reviewer"])

    def test_configure_records_whether_the_person_chose_the_builders_effort(self):
        # The light first Builder attempt (#1710) lowers only the runner's own default.
        for flags, origin in (({}, "runner_default"), ({"builder_reasoning_effort": "high"}, "user_explicit")):
            with self.subTest(flags=flags):
                settings = self.configure({"workspace": "/fixture", "iteration": 0}, **flags)
                self.assertEqual(origin, settings["effort_origins"]["builder"])

    def test_the_builders_effort_provenance_follows_the_same_rule(self):
        for named, global_effort, fresh, expected in (
            ("high", None, True, "user_explicit"),
            (None, "medium", True, "user_explicit"),
            (None, None, True, "runner_default"),
            (None, None, False, None),
        ):
            with self.subTest(named=named, global_effort=global_effort, fresh=fresh):
                settings = {"roles": {"builder": {"reasoning_effort": "medium"}}}
                args = SimpleNamespace(builder_reasoning_effort=named, reasoning_effort=global_effort)
                role_route.record_efforts(args, settings, fresh=fresh)
                self.assertEqual(expected, (settings.get("effort_origins") or {}).get("builder"))
                self.assertEqual(
                    expected in ("runner_default", "auto_selected"), role_route.effort_can_reduce(settings, "builder")
                )

    def test_a_saved_stage_choice_is_the_persons_ceiling_not_a_typed_level(self):
        # Owner decision 2026-11-05: the stage choices supply the level (autocode_stage_choices.apply), which
        # the review stages treat as a ceiling; a typed flag for another role stays exact.
        settings = {"roles": {"tester": {"reasoning_effort": "high"}, "builder": {"reasoning_effort": "high"}}}
        args = SimpleNamespace(
            tester_reasoning_effort="high",
            builder_reasoning_effort="high",
            reasoning_effort=None,
            stage_choice_efforts=("tester",),
        )
        role_route.record_efforts(args, settings, fresh=True)
        self.assertEqual({"tester": "stage_choice", "builder": "user_explicit"}, settings["effort_origins"])
        self.assertFalse(role_route.effort_can_reduce(settings, "tester"), "the runner's own tiers stay off")

    def test_a_new_run_records_why_each_role_has_the_route_it_has(self):
        settings = self.configure({"workspace": "/fixture", "iteration": 0}, tester_model=LUNA)
        self.assertEqual("user_explicit", settings["route_origins"]["tester"])
        self.assertEqual(LUNA, settings["roles"]["tester"]["model"])
        for role in ("builder", "planner", "requirements", "plan_reviewer", "completion", "task_planner"):
            self.assertEqual("runner_default", settings["route_origins"][role], role)
        self.assertEqual(set(settings["roles"]), set(settings["route_origins"]), "every route has a reason")

    def test_a_flag_that_names_two_routes_records_both_as_the_persons_choice(self):
        settings = self.configure({"workspace": "/fixture", "iteration": 0}, planner_model=MIMO)
        self.assertEqual(MIMO, settings["roles"]["planner"]["model"])
        self.assertEqual(MIMO, settings["roles"]["requirements"]["model"], "--planner-model names Requirements too")
        self.assertEqual("user_explicit", settings["route_origins"]["planner"])
        self.assertEqual("user_explicit", settings["route_origins"]["requirements"])
        self.assertEqual("runner_default", settings["route_origins"]["plan_reviewer"])

    def test_single_model_records_one_choice_for_every_route(self):
        settings = self.configure({"workspace": "/fixture", "iteration": 0}, single_model=LUNA)
        self.assertTrue(settings["route_origins"])
        self.assertEqual({"single_model"}, set(settings["route_origins"].values()))

    def test_a_saved_run_keeps_its_origins_until_a_flag_moves_a_route(self):
        original = self.configure({"workspace": "/fixture", "iteration": 0}, tester_model=LUNA)
        state = {"workspace": "/fixture", "settings": original, "sessions": {"task_planner": "saved"}}
        resumed = self.configure(state)
        self.assertEqual(original["route_origins"], resumed["route_origins"], "a plain resume re-chooses nothing")

        moved = self.configure(state, planner_model=MIMO)
        self.assertEqual(MIMO, moved["roles"]["planner"]["model"])
        self.assertEqual("user_explicit", moved["route_origins"]["planner"], "the resume that moved it records it")
        self.assertEqual("user_explicit", moved["route_origins"]["tester"], "the start's record survives the resume")
        self.assertEqual("runner_default", moved["route_origins"]["builder"])
        self.assertEqual(
            "runner_default",
            moved["route_origins"]["requirements"],
            "a saved run's --planner-model moves the Planner only, so it records the Planner only",
        )
        self.assertEqual(original["route_origins"], resumed["route_origins"], "the untouched resume is unchanged")

    def test_a_run_saved_before_the_record_existed_stays_unrecorded(self):
        legacy = self.configure({"workspace": "/fixture", "iteration": 0})
        del legacy["route_origins"]
        state = {"workspace": "/fixture", "settings": legacy, "sessions": {"task_planner": "saved"}}
        resumed = self.configure(state)
        self.assertNotIn("route_origins", resumed, "a plain resume of an old run invents no reason")
        self.assertEqual("unrecorded", role_route.records({"settings": resumed})["tester"]["origin"])
        moved = self.configure(state, tester_model=LUNA)
        self.assertEqual({"tester": "user_explicit"}, moved["route_origins"], "it records only the route it moved")


if __name__ == "__main__":
    unittest.main()
