"""A small, clear task's checks run one level below the saved stage-choice level (owner decision 2026-11-05).

The Plan Reviewer always runs at its saved level (owner decision 2026-11-11)."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_review_effort as review_effort

MIMO = "xiaomi-token-plan-sgp/mimo-v2.6-pro"
GLM = "zai-coding-plan/glm-5.3"


def run_state(**changes):
    """A run whose review stages took the person's stage choices at high: the 2026-11-05 slugify shape."""
    state = {
        "iteration": 1,
        "workflow": {"kind": "bugfix", "clarity": "clear", "brief_size": "small"},
        "settings": {
            "roles": {
                "plan_reviewer": {"model": MIMO, "reasoning_effort": "high"},
                "tester": {"model": GLM, "reasoning_effort": "high"},
                "completion": {"model": MIMO, "reasoning_effort": "high"},
                "builder": {"model": MIMO, "reasoning_effort": "high"},
            },
            "effort_origins": {role: "stage_choice" for role in ("plan_reviewer", "tester", "completion", "builder")},
            "declared_variants": {MIMO: ["high", "low", "medium"], GLM: ["high", "low", "max"]},
        },
        "stages": [],
    }
    for key, value in changes.items():
        state[key] = value
    return state


def decide(state, stage, role, configured="high", report_only=False):
    route = state["settings"]["roles"][role]
    return review_effort.decide(state, stage, role, report_only, configured, model=route["model"])


def triage_state():
    """A replayed legacy joint default-flow run whose first Requirements pass was recorded as triage (#2940, #3652)."""
    state = run_state()
    state["settings"].update(
        requirements_triage=True,
        joint_planning=True,
        replay_recording={"path": "recording.json"},
    )
    state["settings"]["roles"]["requirements"] = {"model": MIMO, "reasoning_effort": "high"}
    return state


class DecideTests(unittest.TestCase):
    def test_a_small_clear_tasks_completion_review_runs_one_level_below_the_saved_level(self):
        choice = decide(run_state(), "review_completion", "completion")
        self.assertEqual(("medium", "high", True, "small_clear"), _key(choice))
        self.assertEqual(("clear", "small", None), (choice["clarity"], choice["brief_size"], choice["plan_size"]))

    def test_the_plan_reviewer_always_runs_at_its_saved_level(self):
        # A short request can draft a large plan; the plan review is never the lighter one (2026-11-11).
        for stage in ("review_plan", "finalize_plan"):
            self.assertIsNone(decide(run_state(), stage, "plan_reviewer"), stage)
            state = run_state()
            route = state["settings"]["roles"]["plan_reviewer"]
            self.assertEqual(("high", None), review_effort.launch(state, stage, "plan_reviewer", False, route), stage)

    def test_a_model_without_the_level_just_below_keeps_the_ceiling(self):
        # GLM 5.3 offers low, high and max: high to low would drop two levels.
        choice = decide(run_state(), "tester", "tester")
        self.assertEqual(("high", "high", False, "no_lower_level"), _key(choice))
        self.assertIn(GLM, choice["text"])

    def test_a_model_whose_levels_are_unknown_keeps_the_ceiling(self):
        state = run_state()
        del state["settings"]["declared_variants"]
        state["settings"]["certified_variants"] = {MIMO: ["high"]}
        self.assertEqual(
            ("high", "high", False, "levels_unknown"), _key(decide(state, "review_completion", "completion"))
        )

    def test_a_probe_that_passed_the_lower_level_counts_beside_the_listing(self):
        state = run_state()
        state["settings"]["declared_variants"][GLM] = ["high", "max"]
        state["settings"]["certified_variants"] = {GLM: ["medium"]}
        self.assertEqual(("medium", "high", True, "small_clear"), _key(decide(state, "tester", "tester")))

    def test_a_typed_answered_or_runner_level_is_not_a_ceiling(self):
        for origin in ("user_explicit", "runner_default", "auto_selected", None):
            state = run_state()
            state["settings"]["effort_origins"]["completion"] = origin
            self.assertIsNone(decide(state, "review_completion", "completion"), origin)

    def test_other_stages_report_repairs_and_fallback_models_are_not_considered(self):
        state = run_state()
        self.assertIsNone(decide(state, "builder", "builder"))
        self.assertIsNone(decide(state, "write_acceptance_tests", "tester"))
        self.assertIsNone(decide(state, "review_completion", "completion", report_only=True))
        self.assertIsNone(decide(state, "review_completion", "plan_reviewer"), "the stage's own route only")
        fallback = review_effort.decide(state, "review_completion", "completion", False, "high", model=GLM)
        self.assertIsNone(fallback, "a fallback route on another model is not the saved ceiling")
        self.assertIsNone(decide(state, "review_completion", "completion", configured="medium"))

    def test_a_stage_that_already_ran_for_this_task_runs_at_the_ceiling(self):
        state = run_state(current_task={"id": "task-1"})
        state["stages"] = [{"stage": "review_completion", "task_id": "task-1", "iteration": 1}]
        self.assertEqual("earlier_attempt", decide(state, "review_completion", "completion")["reason"])
        state["stages"] = [
            {"stage": "review_completion_report_repair", "original_stage": "review_completion", "task_id": "task-1"}
        ]
        self.assertEqual("earlier_attempt", decide(state, "review_completion", "completion")["reason"])
        state["stages"] = [{"stage": "review_completion", "task_id": "task-0", "iteration": 1}]
        self.assertTrue(decide(state, "review_completion", "completion")["lowered"], "another task's review")
        # Without a build task, the iteration bounds "this task".
        state = run_state()
        state["stages"] = [{"stage": "review_completion", "iteration": 1}]
        self.assertEqual("earlier_attempt", decide(state, "review_completion", "completion")["reason"])
        state["iteration"] = 2
        self.assertTrue(decide(state, "review_completion", "completion")["lowered"], "an earlier iteration")

    def test_the_drafted_plans_size_decides_once_it_is_known(self):
        state = run_state(planning={"adaptive": {"size": "medium"}})
        self.assertEqual("not_small_clear", decide(state, "review_completion", "completion")["reason"])
        state = run_state(planning={"adaptive": {"size": "small"}})
        state["workflow"]["brief_size"] = "medium"
        self.assertTrue(decide(state, "review_completion", "completion")["lowered"])
        state = run_state()
        state["workflow"]["clarity"] = "vague"
        self.assertEqual("not_small_clear", decide(state, "review_completion", "completion")["reason"])
        state = run_state()
        state["workflow"]["brief_size"] = "medium"
        self.assertEqual("not_small_clear", decide(state, "review_completion", "completion")["reason"])

    def test_pinned_bugfix_and_multi_round_clarification_govern_small_clear_reviews(self):
        import autocode_requirements_handoff as handoff
        import autocode_workflows as workflows

        def fresh_state(task="Fix off-by-one in slugify.py when input is empty."):
            state = run_state(
                version=3,
                task_id="review-clarity",
                task=task,
                workspace="/fixture",
                status="RUNNING",
                phase="DISCOVERING",
                answers={},
                user_events=[],
                requirements_history=[],
            )
            state["settings"]["adaptive_planning"] = True
            state["settings"]["joint_planning"] = True
            state["settings"]["roles"]["requirements"] = {"model": MIMO, "reasoning_effort": "high"}
            workflows.begin_requirements(state)
            return state

        def report(*, clarity="clear", questions=(), task="Fix off-by-one in slugify.py when input is empty."):
            return {
                "summary": "Slugify fix requirements",
                "intended_outcome": "Return empty string for empty input" if not questions else "",
                "requirements": [{"id": "R1", "text": task, "source_quote": task}],
                "required_behaviors": ["slugify('') returns ''"] if not questions else [],
                "constraints": [],
                "acceptance_tests": ["slugify('') == ''"] if not questions else [],
                "source_refs": ["task"],
                "proposed_assumptions": [],
                "open_questions": list(questions),
                "ignored_statements": [],
                "conflicts": [],
                "proposed_reframes": [],
                "job": "bugfix",
                "clarity": clarity,
            }

        # 1. --workflow bugfix pinned on CLI still judges & seals clarity="clear" and brief_size="small".
        pinned = fresh_state()
        workflows.pin(pinned, "bugfix")
        handoff.accept(
            pinned,
            report(clarity="clear"),
            {"output": "/fixture/req-1.json"},
            check_code_refs=mock.Mock(),
            queue=mock.Mock(),
        )
        choice = decide(pinned, "review_completion", "completion")
        self.assertEqual(("medium", "high", True, "small_clear"), _key(choice))
        self.assertEqual(("clear", "small", None), (choice["clarity"], choice["brief_size"], choice["plan_size"]))

        # 2. Multi-round Q&A: Round 1 records initial_clarity="vague"; once the person answers and Round 2
        # resolves all open questions with clarity="clear" (#4414), reviews see the refreshed "clear" judgment.
        clarified = fresh_state("Fix slugify edge cases.")
        question = {
            "id": "Q1",
            "question": "How should consecutive hyphens be handled?",
            "why": "The request does not specify.",
            "options": ["Collapse to one hyphen", "Preserve consecutive hyphens"],
            "proposed_default": "Collapse to one hyphen",
            "kind": "decision",
            "category": "inputs_and_edge_cases",
            "delegable": True,
        }
        handoff.accept(
            clarified,
            report(clarity="clear", questions=[question], task="Fix slugify edge cases."),
            {"output": "/fixture/req-r1.json"},
            check_code_refs=mock.Mock(),
            queue=mock.Mock(),
        )
        self.assertEqual(
            ("vague", "vague"), (clarified["workflow"].get("clarity"), clarified["workflow"].get("initial_clarity"))
        )
        clarified["answers"]["Q1"] = {"kind": "answer", "text": "Collapse to one hyphen", "question": question}
        clarified["pending_questions"] = []
        handoff.accept(
            clarified,
            report(clarity="clear", questions=(), task="Fix slugify edge cases."),
            {"output": "/fixture/req-r2.json"},
            check_code_refs=mock.Mock(),
            queue=mock.Mock(),
        )
        refreshed = decide(clarified, "review_completion", "completion")
        self.assertEqual(("medium", "high", True, "small_clear"), _key(refreshed))
        self.assertEqual("clear", refreshed["clarity"])
        self.assertEqual("vague", clarified["workflow"].get("initial_clarity"))

        # 3. Saved-run compatibility: an older state.json without workflow.clarity keeps the ceiling safely.
        legacy = run_state()
        legacy["workflow"].pop("clarity", None)
        self.assertEqual(
            ("high", "high", False, "not_small_clear"), _key(decide(legacy, "review_completion", "completion"))
        )

    def test_a_climbed_route_keeps_the_ceiling(self):
        state = run_state(reasoning_escalations=[{"role": "completion"}])
        self.assertEqual("climbed", decide(state, "review_completion", "completion")["reason"])
        state = run_state(reasoning_escalations=[{"role": "tester"}])
        self.assertTrue(decide(state, "review_completion", "completion")["lowered"], "another role's climb")

    def test_the_bottom_of_the_scale_stays(self):
        state = run_state()
        state["settings"]["roles"]["completion"]["reasoning_effort"] = "low"
        self.assertEqual("no_lower_level", decide(state, "review_completion", "completion", "low")["reason"])
        self.assertEqual("xhigh", review_effort.below("max"))
        self.assertIsNone(review_effort.below("thinking"))


class LaunchTests(unittest.TestCase):
    def test_launch_lowers_a_review_and_a_bounded_stage_choice_builder_under_their_ceilings(self):
        state = run_state()
        before = copy.deepcopy(state["settings"])
        route = state["settings"]["roles"]["completion"]
        level, choice = review_effort.launch(state, "review_completion", "completion", False, route)
        self.assertEqual(("medium", True), (level, choice["lowered"]))
        self.assertEqual(before, state["settings"], "the saved ceiling is never rewritten")
        state.update(
            goal_contract={"approval_status": "approved", "body": {"milestones": [{"id": "m1"}, {"id": "m2"}]}},
            current_task={"id": "task-1", "milestone_id": "m1", "affected_paths": ["slugify.py"]},
        )
        builder_level, builder_choice = review_effort.launch(
            state, "builder", "builder", False, state["settings"]["roles"]["builder"]
        )
        self.assertEqual(
            ("medium", True, "bounded_task"), (builder_level, builder_choice["lowered"], builder_choice["reason"])
        )

    def test_launch_keeps_the_builders_light_first_attempt_for_a_runner_default(self):
        state = run_state(
            goal_contract={"approval_status": "approved", "body": {"milestones": [{"id": "m1"}]}},
            current_task={"id": "task-1", "affected_paths": ["slugify.py"]},
        )
        state["settings"]["effort_origins"]["builder"] = "runner_default"
        self.assertEqual(
            ("low", None),
            review_effort.launch(state, "builder", "builder", False, state["settings"]["roles"]["builder"]),
        )

    def test_the_note_says_the_level_and_why_only_when_lowered(self):
        choice = decide(run_state(), "review_completion", "completion")
        self.assertEqual(
            "Running at medium, one level below your high: the task is small and clear.", review_effort.note(choice)
        )
        self.assertIsNone(review_effort.note(decide(run_state(), "tester", "tester")))
        self.assertIsNone(review_effort.note(None))

    def test_launch_bounds_a_format_repair_below_the_saved_level(self):
        # #2868: a repair only fixes the report's format, so it never inherits the stage's
        # full reasoning level; GLM 5.3 offers low, high and max, so high repairs run low.
        state = run_state()
        route = {"model": GLM, "reasoning_effort": "high"}
        level, choice = review_effort.launch(state, "draft_plan", "planner", True, route)
        self.assertEqual(("low", "format_repair", True), (level, choice["reason"], choice["lowered"]))
        self.assertEqual(
            "Running at low, below your high: this attempt only corrects the last answer, it does not redo the work.",
            review_effort.note(choice),
        )

    def test_a_repair_of_the_triage_pass_keeps_the_repair_bound_and_its_reason(self):
        # #2940 review: the runner launches a repair under the original stage name, and the triage
        # pass stays due until a report is accepted, so the triage floor used to replace the repair
        # bound and its reason. MiMo offers low, medium and high: the repair of a saved high runs
        # at medium; the triage pass itself runs at the floor, low.
        state = triage_state()
        route = state["settings"]["roles"]["requirements"]
        level, choice = review_effort.launch(state, "requirements_gather", "requirements", True, route)
        self.assertEqual(("medium", "format_repair", True), (level, choice["reason"], choice["lowered"]))
        level, choice = review_effort.launch(state, "requirements_gather", "requirements", False, route)
        self.assertEqual(("low", "requirements_triage"), (level, choice["reason"]))


class RouteAnswerFitTests(unittest.TestCase):
    """A route answer moved the saved level to the offered model's nearest level: the launch says so (#3120)."""

    def moved(self, role, effort="high", saved="medium", model=GLM):
        state = run_state()
        state["settings"]["roles"][role] = {"model": model, "reasoning_effort": effort}
        state["settings"]["effort_fits"] = {
            role: {"from": saved, "to": effort, "reason": "route_answer", "model": model}
        }
        return state, state["settings"]["roles"][role]

    def test_a_stage_no_other_rule_considers_records_the_move_as_its_choice(self):
        state, route = self.moved("requirements")
        level, choice = review_effort.launch(state, "requirements_gather", "requirements", False, route)
        self.assertEqual(
            ("high", "route_answer_fit", "medium", GLM), (level, choice["reason"], choice["saved"], choice["model"])
        )
        self.assertEqual(
            f"Running at high: {GLM} does not offer medium, so this stage runs at high, the nearest level it offers.",
            review_effort.note(choice),
        )
        self.assertIsNone(review_effort.note({"reason": "route_answer_fit"}), "no text: nothing to say")

    def test_a_review_keeps_its_own_rule_and_carries_the_move_beside_it(self):
        state, route = self.moved("tester")
        state["workflow"]["clarity"] = "vague"
        level, choice = review_effort.launch(state, "tester", "tester", False, route)
        self.assertEqual(("high", "not_small_clear"), (level, choice["reason"]))
        self.assertEqual(("high", "medium"), (choice["route_answer_fit"]["level"], choice["route_answer_fit"]["saved"]))

    def test_a_launch_on_another_model_or_level_records_no_move(self):
        state, route = self.moved("requirements", model=MIMO)
        state["settings"]["effort_fits"]["requirements"]["model"] = GLM
        self.assertEqual(
            ("high", None), review_effort.launch(state, "requirements_gather", "requirements", False, route)
        )

    def test_a_level_dropped_to_the_default_is_said_without_naming_a_level(self):
        # #3910: the destination offers no reasoning variant, so the route answer dropped the level to its
        # default (None). The launch says so without printing "Running at None".
        state, route = self.moved("requirements", effort=None, saved="high")
        level, choice = review_effort.launch(state, "requirements_gather", "requirements", False, route)
        self.assertIsNone(level)
        self.assertEqual("route_answer_fit", choice["reason"])
        self.assertEqual(
            f"{GLM} offers no reasoning variants, so this stage runs at its default instead of high.",
            review_effort.note(choice),
        )


class RunnerLaunchTests(unittest.TestCase):
    def test_a_format_repair_launches_below_the_saved_level_and_records_why(self):
        # #2868: the discovery repair of a one-comma JSON slip reasoned 63,994 tokens into
        # the 64k cap at the stage's saved high (run 20261107-115132-chat-0ff9ff). The repair
        # launches at the highest level the model offers below the saved one, and the saved
        # route stays untouched.
        import autocode as runner

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            schema = root / "schema.json"
            schema.write_text('{"type": "object", "properties": {}}')
            state = run_state(version=2, next_stage="draft_plan")
            state["settings"].update(engine="opencode", provider="kilocode", joint_planning=True)
            state["settings"]["roles"]["planner"] = {"model": GLM, "reasoning_effort": "high"}
            state["settings"]["roles"]["builder"]["model"] = "fixture/builder"  # a checker never grades its own model
            with mock.patch.object(
                runner.provider_launch, "prepare", return_value=(["provider"], {}, {}, {})
            ) as prepare:
                _result, record = runner.run_role(
                    role="planner",
                    prompt="Repair the rejected report's format",
                    sandbox="read-only",
                    workspace=root,
                    run_dir=root / "run",
                    state=state,
                    schema=schema,
                    model=GLM,
                    allow_write=False,
                    dry_run=True,
                    report_only=True,
                )
            self.assertEqual("low", prepare.call_args.kwargs["effort"])
            self.assertEqual("low", record["reasoning_effort"])
            choice = record["effort_choice"]
            self.assertEqual(
                ("low", "high", True, "format_repair"),
                (choice["level"], choice["ceiling"], choice["lowered"], choice["reason"]),
            )
            self.assertEqual("high", record["launch_route"]["reasoning_effort"], "the saved route stays the ceiling")
            self.assertEqual("high", state["settings"]["roles"]["planner"]["reasoning_effort"])

    def test_the_runner_records_a_triage_pass_repair_as_a_format_repair(self):
        # #2940 review: a fresh run's malformed first Requirements report is repaired under
        # requirements_gather while the triage pass is still due; the repair launches at the repair
        # bound and its recorded effort_choice says it is a repair, not the triage pass.
        import autocode as runner

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            schema = root / "schema.json"
            schema.write_text('{"type": "object", "properties": {}}')
            state = triage_state()
            state.update(version=2, next_stage="requirements_gather")
            state["settings"].update(engine="opencode", provider="kilocode")
            with mock.patch.object(
                runner.provider_launch, "prepare", return_value=(["provider"], {}, {}, {})
            ) as prepare:
                _result, record = runner.run_role(
                    role="requirements",
                    prompt="Repair the rejected report's format",
                    sandbox="read-only",
                    workspace=root,
                    run_dir=root / "run",
                    state=state,
                    schema=schema,
                    model=MIMO,
                    allow_write=False,
                    dry_run=True,
                    report_only=True,
                )
            self.assertEqual("medium", prepare.call_args.kwargs["effort"])
            choice = record["effort_choice"]
            self.assertEqual(
                ("medium", "high", True, "format_repair"),
                (choice["level"], choice["ceiling"], choice["lowered"], choice["reason"]),
            )

    def test_the_runner_launches_a_small_clear_review_below_its_ceiling_and_records_why(self):
        import autocode as runner

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            schema = root / "schema.json"
            schema.write_text('{"type": "object", "properties": {}}')
            state = run_state(version=2, next_stage="review_completion", current_task={"id": "task-1"})
            state["settings"].update(engine="opencode", provider="kilocode")
            state["settings"]["roles"]["task_planner"] = {"model": MIMO, "reasoning_effort": "high"}
            state["settings"]["roles"]["builder"]["model"] = "fixture/builder"  # a checker never grades its own model
            launched = []
            for _attempt in (1, 2):
                with mock.patch.object(
                    runner.provider_launch, "prepare", return_value=(["provider"], {}, {}, {})
                ) as prepare:
                    _result, record = runner.run_role(
                        role="task_planner",
                        prompt="Review the finished task",
                        sandbox="read-only",
                        workspace=root,
                        run_dir=root / "run",
                        state=state,
                        schema=schema,
                        model=MIMO,
                        allow_write=False,
                        dry_run=True,
                    )
                launched.append(
                    (prepare.call_args.kwargs["effort"], record["reasoning_effort"], record["effort_choice"])
                )
                self.assertEqual(
                    "high", record["launch_route"]["reasoning_effort"], "the saved route stays the ceiling"
                )
                state["stages"].append(record)
            (first, ran, choice), (second, again, kept) = launched
            self.assertEqual(
                ("medium", "medium", "small_clear", "high"), (first, ran, choice["reason"], choice["ceiling"])
            )
            self.assertEqual(("high", "high", "earlier_attempt"), (second, again, kept["reason"]), "a second look")
            self.assertEqual("high", state["settings"]["roles"]["completion"]["reasoning_effort"])


class ListingTests(unittest.TestCase):
    def test_a_new_run_saves_the_levels_its_stage_choice_review_models_offer(self):
        import autocode_configure as configure

        listing = {
            "candidates": [
                {"model": MIMO, "levels": ["high", "low", "medium"]},
                {"model": GLM, "levels": ["high", "low", "max"]},
                {"model": "other/model", "levels": ["low"]},
            ]
        }
        settings = run_state()["settings"]
        del settings["declared_variants"]
        settings["effort_origins"]["tester"] = "user_explicit"  # GLM serves only a typed level: not a ceiling
        with mock.patch("autocode_route_discovery.discover", return_value=listing) as discover:
            configure._list_review_ceilings(settings, object(), "/fixture")
        self.assertEqual({MIMO: ["high", "low", "medium"]}, settings["declared_variants"])
        discover.assert_called_once()
        nobody = run_state()["settings"]
        del nobody["declared_variants"]
        # Typed levels are exact: neither a review ceiling nor a hard plan's raise reads a listing for them.
        nobody["effort_origins"] = dict.fromkeys(nobody["effort_origins"], "user_explicit")
        with mock.patch("autocode_route_discovery.discover", side_effect=RuntimeError("no listing")) as discover:
            configure._list_review_ceilings(nobody, object(), "/fixture")
            self.assertNotIn("declared_variants", nobody)
            discover.assert_not_called()
            unread = settings | {"declared_variants": {}}
            configure._list_review_ceilings(unread, object(), "/fixture")
            discover.assert_called_once()
            self.assertEqual({}, unread["declared_variants"], "an unreadable listing saves nothing, never stops a run")

    def test_claude_and_codex_stage_choices_record_declared_variants_without_discovery_calls(self):
        import autocode_configure as configure
        import providers.claude as claude_mod

        claude_settings = {
            "engine": "opencode",
            "provider": "claude",
            "roles": {
                "builder": {"model": claude_mod.HAIKU, "reasoning_effort": "high"},
                "tester": {"model": claude_mod.SONNET, "reasoning_effort": "high"},
            },
            "effort_origins": {"builder": "stage_choice", "tester": "stage_choice"},
        }
        codex_settings = {
            "engine": "codex",
            "roles": {
                "builder": {"model": "gpt-5.6-terra", "reasoning_effort": "high"},
                "tester": {"model": "gpt-5.6-sol", "reasoning_effort": "high"},
                "completion": {"model": "gpt-6-astra", "reasoning_effort": "high"},
            },
            "effort_origins": {
                "builder": "stage_choice",
                "tester": "stage_choice",
                "completion": "runner_default",
            },
        }
        with mock.patch("autocode_route_discovery.discover", side_effect=RuntimeError("no subprocess")):
            configure._list_review_ceilings(claude_settings, claude_mod, "/fixture")
            configure._list_review_ceilings(codex_settings, object(), "/fixture")
        full_scale = ["low", "medium", "high", "xhigh", "max"]
        self.assertEqual(
            {claude_mod.HAIKU: full_scale, claude_mod.SONNET: full_scale},
            claude_settings["declared_variants"],
        )
        self.assertEqual(
            {"gpt-5.6-terra": full_scale, "gpt-5.6-sol": full_scale},
            codex_settings["declared_variants"],
        )


def _key(choice):
    return choice["level"], choice["ceiling"], choice["lowered"], choice["reason"]


if __name__ == "__main__":
    unittest.main()
