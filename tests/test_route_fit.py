"""One rule for fitting a role's effort to its model's declared variants (#2006, #2057)."""

import unittest

import autocode_route_fit as route_fit
import autocode_util as util

GLM = ["low", "high", "max"]  # GLM 5.3's declared variants: no medium, no xhigh


def settings_for(role="builder", model="zai-coding-plan/glm-5.3", effort="high", *, origin=None, declared=GLM):
    settings = {"roles": {role: {"model": model, "reasoning_effort": effort}}}
    if origin:
        settings["effort_origins"] = {role: origin}
    if declared is not None:
        settings[route_fit.DECLARED] = {model: list(declared)}
    return settings


class NearestTests(unittest.TestCase):
    def test_a_declared_effort_stays_and_an_undeclared_one_moves_to_the_next_stronger_else_weaker(self):
        self.assertEqual("high", route_fit.nearest("high", GLM))
        self.assertEqual("high", route_fit.nearest("medium", GLM))
        self.assertEqual("max", route_fit.nearest("xhigh", GLM))
        self.assertEqual(
            "high", route_fit.nearest("xhigh", ["low", "medium", "high"]), "nothing stronger: the strongest weaker"
        )
        self.assertIsNone(route_fit.nearest("medium", []), "nothing declared: unknown, the launch check decides")
        self.assertEqual("low", route_fit.nearest("odd", GLM))

    def test_the_flag_is_the_roles_own_or_the_global_one(self):
        self.assertEqual("--completion-reasoning-effort", route_fit.flag("completion"))
        self.assertEqual("--plan-reviewer-reasoning-effort", route_fit.flag("plan_reviewer"))
        self.assertEqual("--reasoning-effort", route_fit.flag("analyst"), "the Analyst has no flag of its own")


class FitTests(unittest.TestCase):
    def test_a_runner_chosen_level_moves_to_the_nearest_declared_variant(self):
        fitted = route_fit.fit(settings_for(effort="medium"), "builder")
        self.assertEqual(route_fit.Fit("zai-coding-plan/glm-5.3", "high", "medium", "fitted", False), fitted)

    def test_a_declared_level_needs_no_move(self):
        fitted = route_fit.fit(settings_for(effort="max"), "builder")
        self.assertEqual(("declared", "max", False), (fitted.reason, fitted.effort, fitted.explicit))

    def test_a_derived_tier_is_never_a_persons_choice_so_it_fits_even_when_the_saved_level_is_theirs(self):
        settings = settings_for(effort="max", origin=route_fit.USER_EXPLICIT)
        fitted = route_fit.fit(settings, "builder", effort="medium")
        self.assertEqual(("fitted", "high", False), (fitted.reason, fitted.effort, fitted.explicit))
        self.assertEqual("max", settings["roles"]["builder"]["reasoning_effort"], "the saved level is untouched")

    def test_a_person_named_undeclared_level_refuses_with_its_flag_and_is_both_a_pause_and_a_value_error(self):
        settings = settings_for("completion", effort="medium", origin=route_fit.USER_EXPLICIT)
        with self.assertRaises(route_fit.EffortUnsupported) as raised:
            route_fit.fit(settings, "completion")
        self.assertIsInstance(raised.exception, util.Paused)
        self.assertIsInstance(raised.exception, ValueError)
        self.assertEqual("PAUSED_EFFORT_UNSUPPORTED", raised.exception.status)
        self.assertRegex(str(raised.exception), "--completion-reasoning-effort.*declares low, high, max")
        self.assertEqual("medium", settings["roles"]["completion"]["reasoning_effort"], "nothing moved")

    def test_a_saved_stage_choice_is_the_persons_level_and_a_tier_below_it_is_derived(self):
        # The saved level is theirs (it never moves); the review tier under it is the runner's (2026-11-05).
        settings = settings_for("tester", effort="medium", origin=route_fit.STAGE_CHOICE)
        with self.assertRaises(route_fit.EffortUnsupported):
            route_fit.fit(settings, "tester")
        settings = settings_for("tester", effort="max", origin=route_fit.STAGE_CHOICE)
        saved, tier = route_fit.fit(settings, "tester"), route_fit.fit(settings, "tester", effort="xhigh")
        self.assertEqual(("max", True), (saved.effort, saved.explicit))
        self.assertEqual(("max", False, "fitted"), (tier.effort, tier.explicit, tier.reason))

    def test_a_person_named_level_the_model_declares_is_kept_and_marked_explicit(self):
        settings = settings_for(effort="max", origin=route_fit.USER_EXPLICIT)
        fitted = route_fit.fit(settings, "builder")
        self.assertEqual(("max", True), (fitted.effort, fitted.explicit))

    def test_a_reviewer_fallback_fits_against_the_model_it_actually_launches(self):
        # The fallback borrows another role's route for this launch; the saved route's model is not what runs.
        settings = settings_for(effort="medium", declared=["low", "high"])
        settings[route_fit.DECLARED]["openai/gpt-6-sol"] = ["low", "medium", "high"]
        fitted = route_fit.fit(settings, "builder", model="openai/gpt-6-sol")
        self.assertEqual(("declared", "medium"), (fitted.reason, fitted.effort))

    def test_no_listing_records_the_effort_as_unverified_instead_of_guessing(self):
        fitted = route_fit.fit(settings_for(effort="medium", declared=None), "builder")
        self.assertEqual(("unverified", "medium"), (fitted.reason, fitted.effort))

    def test_the_runs_saved_candidate_levels_serve_a_fit_after_a_new_listing(self):
        settings = settings_for(effort="medium", declared=None)
        settings["route_selection"] = {
            "candidates": {"completion": [{"model": "zai-coding-plan/glm-5.3", "levels": GLM}]}
        }
        fitted = route_fit.fit(settings, "builder")
        self.assertEqual(("fitted", "high"), (fitted.reason, fitted.effort))

    def test_a_known_empty_listing_drops_a_runner_level_to_the_default_not_unverified(self):
        # #3910: the tool listed the model and it offers no reasoning variant (levels=[]). That is evidence,
        # not an unknown listing: a runner-chosen or rerouted level cannot run there, so it drops to the
        # model's default and the move is recorded, instead of being carried as unverified for preflight to refuse.
        settings = settings_for(effort="high", declared=[])
        for rerouted in (False, True):
            self.assertEqual(
                route_fit.Fit("zai-coding-plan/glm-5.3", None, "high", "fitted", False),
                route_fit.fit(settings, "builder", rerouted=rerouted),
            )
        # No listing at all is still unknown: the launch check decides, the level is carried as unverified.
        unknown = route_fit.fit(settings_for(effort="high", declared=None), "builder")
        self.assertEqual(("unverified", "high"), (unknown.reason, unknown.effort))
        # A level a person named is never moved by the runner, even onto a model that lists no variant.
        explicit = route_fit.fit(settings_for(effort="high", origin=route_fit.USER_EXPLICIT, declared=[]), "builder")
        self.assertEqual(("unverified", "high", True), (explicit.reason, explicit.effort, explicit.explicit))
        # A probe that passed the level proves it even where the listing is empty.
        certified = settings_for(effort="high", declared=[])
        certified[route_fit.CERTIFIED] = {"zai-coding-plan/glm-5.3": ["high"]}
        proved = route_fit.fit(certified, "builder")
        self.assertEqual(("declared", "high"), (proved.reason, proved.effort))


class RouteAnswerTests(unittest.TestCase):
    """A route answer to a model the person's saved level was not named for moves that level (#3120)."""

    def test_a_rerouted_persons_level_moves_to_the_nearest_declared_variant(self):
        for origin in (route_fit.STAGE_CHOICE, route_fit.USER_EXPLICIT):
            settings = settings_for("requirements", effort="medium", origin=origin)
            fitted = route_fit.fit(settings, "requirements", rerouted=True)
            self.assertEqual(
                ("fitted", "high", "medium", False),
                (fitted.reason, fitted.effort, fitted.from_effort, fitted.explicit),
            )
            with self.assertRaises(route_fit.EffortUnsupported, msg="without the reroute it is still refused"):
                route_fit.fit(settings, "requirements")

    def test_the_move_is_recorded_with_its_model_and_named_once_at_the_matching_launch(self):
        settings = settings_for("requirements", effort="medium", origin=route_fit.STAGE_CHOICE)
        fitted = route_fit.fit(settings, "requirements", rerouted=True)
        route_fit.record(settings, "requirements", fitted, cause=route_fit.ROUTE_ANSWER)
        glm = "zai-coding-plan/glm-5.3"
        self.assertEqual(
            {"from": "medium", "to": "high", "reason": "route_answer", "model": glm},
            settings["effort_fits"]["requirements"],
        )
        self.assertEqual(
            {
                "level": "high",
                "saved": "medium",
                "model": glm,
                "reason": "route_answer_fit",
                "text": f"{glm} does not offer medium, so this stage runs at high, the nearest level it offers",
            },
            route_fit.answer_choice(settings, "requirements", glm, "high"),
        )
        self.assertIsNone(route_fit.answer_choice(settings, "requirements", "other/model", "high"), "another model")
        self.assertIsNone(route_fit.answer_choice(settings, "requirements", glm, "low"), "another level")
        self.assertIsNone(route_fit.answer_choice(settings, "builder", glm, "high"), "another role")
        route_fit.record(settings, "requirements", fitted)
        self.assertNotIn("model", settings["effort_fits"]["requirements"], "a launch fit names no model")
        self.assertIsNone(route_fit.answer_choice(settings, "requirements", glm, "high"), "not a route answer's")
        settings["effort_fits"]["requirements"] = {"reason": "route_answer", "model": glm, "to": "high"}
        self.assertIsNone(route_fit.answer_choice(settings, "requirements", glm, "high"), "no saved level")

    def test_a_level_dropped_to_the_default_says_the_model_offers_no_variant(self):
        # #3910: the destination listed no reasoning variant, so the saved level dropped to its default (None).
        glm = "zai-coding-plan/glm-5.3"
        settings = settings_for("requirements", effort=None, declared=[])
        settings["effort_fits"] = {"requirements": {"from": "high", "to": None, "reason": "route_answer", "model": glm}}
        self.assertEqual(
            {
                "level": None,
                "saved": "high",
                "model": glm,
                "reason": "route_answer_fit",
                "text": f"{glm} offers no reasoning variants, so this stage runs at its default instead of high",
            },
            route_fit.answer_choice(settings, "requirements", glm, None),
        )


class LaunchTests(unittest.TestCase):
    def test_a_fitted_move_is_recorded_at_the_one_launch_boundary(self):
        settings = settings_for(effort="medium")
        self.assertEqual("high", route_fit.launch(settings, "builder", "medium", stage="builder"))
        self.assertEqual({"from": "medium", "to": "high", "reason": "route_fit"}, settings["effort_fits"]["builder"])

    def test_an_unverified_launch_says_so_and_keeps_an_existing_fit(self):
        settings = settings_for(effort="medium", declared=None)
        route_fit.launch(settings, "builder", "medium", stage="builder")
        self.assertEqual(
            {"from": "medium", "to": "medium", "reason": "unverified", "stage": "builder"},
            settings["effort_fits"]["builder"],
        )
        settings["effort_fits"]["builder"] = {"from": "medium", "to": "high", "reason": "route_answer"}
        route_fit.launch(settings, "builder", "medium")
        self.assertEqual(
            {"from": "medium", "to": "high", "reason": "route_answer"},
            settings["effort_fits"]["builder"],
            "the earlier decision stays as recorded",
        )

    def test_a_named_model_default_never_becomes_an_unsupported_variant(self):
        for levels in (["low", "high"], ["instant", "thinking"], []):
            with self.subTest(levels=levels):
                settings = settings_for(effort=None, origin=route_fit.USER_EXPLICIT, declared=levels)
                self.assertIsNone(route_fit.launch(settings, "builder", None))

    def test_a_declared_level_records_nothing(self):
        settings = settings_for(effort="high")
        self.assertEqual("high", route_fit.launch(settings, "builder", "high"))
        self.assertNotIn("effort_fits", settings)


class CertifiedLevelTests(unittest.TestCase):
    """A level a probe passed proves itself and nothing about the levels no probe tried (#2057)."""

    def unlisted(self, role, effort, *, origin="runner_default", certified=("high",)):
        settings = settings_for(role, "m", effort, origin=origin, declared=None)
        settings[route_fit.CERTIFIED] = {"m": list(certified)}
        return settings

    def test_a_derived_lower_tier_is_not_moved_up_to_the_one_certified_level(self):
        settings = self.unlisted("builder", "high")
        self.assertEqual("low", route_fit.launch(settings, "builder", "low"), "the light first attempt stays light")
        self.assertEqual("unverified", settings["effort_fits"]["builder"]["reason"])

    def test_an_unprobed_person_named_level_neither_moves_nor_pauses(self):
        settings = self.unlisted("task_planner", "xhigh", origin=route_fit.USER_EXPLICIT)
        settings["roles"]["planner"] = {"model": "m", "reasoning_effort": "high"}
        route_fit.guard(settings)  # another role's certified level is not a listing
        result = route_fit.fit(settings, "task_planner")
        self.assertEqual(("xhigh", "unverified"), (result.effort, result.reason))

    def test_a_certified_level_is_declared_even_where_the_listing_omits_it(self):
        settings = settings_for(effort="medium", origin=route_fit.USER_EXPLICIT)
        settings[route_fit.CERTIFIED] = {"zai-coding-plan/glm-5.3": ["medium"]}
        self.assertEqual("declared", route_fit.fit(settings, "builder").reason)

    def test_certified_levels_stay_out_of_the_settings_identity(self):
        settings = settings_for()
        before = route_fit.identity(settings)
        settings[route_fit.CERTIFIED] = {"zai-coding-plan/glm-5.3": ["high"]}
        self.assertEqual(before, route_fit.identity(settings))


class ReconcileTests(unittest.TestCase):
    def roles(self):
        return {
            "builder": {"model": "m", "reasoning_effort": "high"},
            "completion": {"model": "m", "reasoning_effort": "medium"},
            "plan_reviewer": {"model": "m", "reasoning_effort": "xhigh"},
        }

    def test_runner_chosen_efforts_move_and_are_recorded_and_said(self):
        roles = self.roles()
        moved = route_fit.reconcile(roles, "zai-coding-plan/glm-5.3", GLM)
        self.assertEqual(
            {"completion": {"from": "medium", "to": "high"}, "plan_reviewer": {"from": "xhigh", "to": "max"}}, moved
        )
        self.assertEqual(
            ("high", "high", "max"),
            tuple(roles[r]["reasoning_effort"] for r in ("builder", "completion", "plan_reviewer")),
        )
        note = route_fit.notice(moved, "zai-coding-plan/glm-5.3", GLM)
        self.assertIn("declares the reasoning variants low, high, max", note)
        self.assertIn("completion medium -> high, plan_reviewer xhigh -> max", note)
        self.assertIsNone(route_fit.notice({}, "m", ["low"]))

    def test_an_effort_a_person_named_is_refused_with_its_flag_never_moved(self):
        roles = self.roles()
        with self.assertRaisesRegex(ValueError, "--completion-reasoning-effort.*declares low, high, max"):
            route_fit.reconcile(roles, "zai-coding-plan/glm-5.3", GLM, explicit={"completion"})
        self.assertEqual("medium", roles["completion"]["reasoning_effort"], "nothing moved before the refusal")

    def test_a_declared_provider_variant_keeps_the_persons_exact_choice(self):
        roles = {"builder": {"reasoning_effort": "thinking"}, "tester": {"reasoning_effort": "medium"}}
        self.assertEqual(
            {"tester": {"from": "medium", "to": "high"}},
            route_fit.reconcile(roles, "m", ["thinking", "high"], explicit={"builder"}),
        )
        self.assertEqual("thinking", roles["builder"]["reasoning_effort"])
        with self.assertRaises(route_fit.EffortUnsupported):
            route_fit.reconcile({"builder": {"reasoning_effort": "other"}}, "m", ["thinking"], explicit={"builder"})

    def test_nothing_declared_moves_nothing(self):
        roles = self.roles()
        self.assertEqual({}, route_fit.reconcile(roles, "m", None))
        self.assertEqual({}, route_fit.reconcile(roles, "m", []))
        self.assertEqual("medium", roles["completion"]["reasoning_effort"])


class DeclaredForTests(unittest.TestCase):
    def test_a_single_model_runs_saved_listing_serves_declared_for_first(self):
        settings = {
            route_fit.DECLARED: {"zai-coding-plan/glm-5.3": GLM},
            "route_selection": {"candidates": {"tester": [{"model": "zai-coding-plan/glm-5.3", "levels": ["low"]}]}},
        }
        self.assertEqual(GLM, route_fit.declared_for(settings, "zai-coding-plan/glm-5.3"))
        self.assertIsNone(route_fit.declared_for(settings, "other/model"))
        self.assertIsNone(route_fit.declared_for({route_fit.DECLARED: {"m": "not a list"}}, "m"))

    def test_the_runs_recorded_candidate_levels_serve_a_route_answer(self):
        settings = {
            "route_selection": {
                "candidates": {
                    "tester": [{"model": "openai/gpt-6-sol", "levels": ["low", "medium", "high"]}],
                    "completion": [{"model": "zai-coding-plan/glm-5.3", "levels": GLM}],
                }
            }
        }
        self.assertEqual(GLM, route_fit.declared_for(settings, "zai-coding-plan/glm-5.3"))
        self.assertIsNone(route_fit.declared_for(settings, "xiaomi-token-plan-sgp/mimo-v2.6-pro"))
        self.assertIsNone(route_fit.declared_for({}, "m"))


class SavedSettingsIdentityTests(unittest.TestCase):
    """A launch-time fit records how an effort was derived; it never changes which route was approved."""

    def test_a_fit_recorded_after_an_approval_leaves_its_settings_identity_unchanged(self):
        approved = settings_for(effort="medium")
        launched = settings_for(effort="medium")
        route_fit.record(launched, "builder", route_fit.fit(launched, "builder"))
        self.assertNotEqual(approved, launched, "the launch records its fit")
        self.assertTrue(route_fit.same(approved, launched))
        self.assertEqual(route_fit.identity(approved), route_fit.identity(launched))
        self.assertIn(util.digest(route_fit.identity(approved)), route_fit.digests(launched))

    def test_a_changed_route_is_still_a_different_identity(self):
        approved = settings_for(effort="medium")
        changed = settings_for(effort="max")
        self.assertFalse(route_fit.same(approved, changed))
        self.assertNotIn(util.digest(approved), route_fit.digests(changed))


class OfferedTests(unittest.TestCase):
    """One answer to "which levels does this model serve", read by every effort rule."""

    def test_the_listing_and_the_probed_levels_together_in_scale_order(self):
        settings = settings_for(declared=["max", "low"])
        settings[route_fit.CERTIFIED] = {"zai-coding-plan/glm-5.3": ["high"]}
        self.assertEqual(["low", "high", "max"], route_fit.offered(settings, "zai-coding-plan/glm-5.3"))

    def test_no_listing_or_no_model_is_unknown(self):
        self.assertIsNone(route_fit.offered(settings_for(declared=None), "zai-coding-plan/glm-5.3"))
        self.assertIsNone(route_fit.offered(settings_for(), None))

    def test_a_listing_with_only_variants_off_the_scale_offers_no_level(self):
        settings = settings_for(declared=["minimal"])
        self.assertEqual([], route_fit.offered(settings, "zai-coding-plan/glm-5.3"))
        settings[route_fit.CERTIFIED] = {"zai-coding-plan/glm-5.3": ["low"]}
        self.assertEqual(["low"], route_fit.offered(settings, "zai-coding-plan/glm-5.3"))

    def test_every_effort_rule_keeps_the_level_for_a_model_listing_only_off_scale_variants(self):
        """Before, five private copies ordered the raw listing by the scale and raised ValueError at launch."""
        import autocode_plan_difficulty as plan_difficulty
        import autocode_repair_effort as repair_effort
        import autocode_requirements_triage as requirements_triage
        import autocode_review_effort as review_effort

        model = "opencode/odd-model"
        roles = ("tester", "completion", "planner", "plan_reviewer", "requirements", "builder")
        state = {
            "iteration": 1,
            "workflow": {"kind": "bugfix", "clarity": "vague", "brief_size": "small"},
            "settings": {
                "roles": {role: {"model": model, "reasoning_effort": "high"} for role in roles},
                "effort_origins": {role: "stage_choice" for role in roles},
                route_fit.DECLARED: {model: ["minimal"]},
            },
            "stages": [],
        }
        self.assertEqual("no_lower_level", repair_effort.decide(state, "high", model=model)["reason"])
        state["workflow"]["clarity"] = "clear"
        self.assertEqual(
            "no_lower_level", review_effort.decide(state, "tester", "tester", False, "high", model=model)["reason"]
        )
        state["workflow"]["clarity"] = "vague"
        raised = plan_difficulty.decide(state, "draft_plan", "planner", False, "high", model=model)
        self.assertEqual("strongest_level", raised["reason"])
        self.assertEqual("high", raised["level"])
        level, _ = review_effort.launch(
            state, "requirements_gather", "requirements", False, state["settings"]["roles"]["requirements"]
        )
        self.assertEqual("high", level)
        self.assertIsNone(requirements_triage.effort_decision(state, "requirements_gather", "high"))


if __name__ == "__main__":
    unittest.main()
