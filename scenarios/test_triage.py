"""The triage model the harness can measure against fixed routes (harness/triage.py)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import driver, profiles, triage  # noqa: E402

ROUTES = triage.current(driver.live_setup("claude-tiers")[0])


def picks(**changed):
    every = {stage: dict(ROUTES[stage]) for stage in triage.STAGES["requirements"]}
    for stage, (model, level) in changed.items():
        every[stage] = {"model": model, "level": level}
    return every


class RuleTests(unittest.TestCase):
    def test_the_profiles_own_routes_keep_every_rule(self):
        self.assertEqual(("haiku", "medium"), (ROUTES["builder"]["model"], ROUTES["builder"]["level"]))
        self.assertEqual([], triage.problems(picks(), triage.STAGES["requirements"], ROUTES))

    def test_a_checker_on_its_producers_model_or_a_weaker_one_is_refused(self):
        stages = triage.STAGES["requirements"]
        same = triage.problems(picks(builder=("sonnet", "high")), stages, ROUTES)
        self.assertEqual(["tester on sonnet checks builder on sonnet: a checker must be stronger"], same)
        weaker = triage.problems(picks(planner=("opus", "low"), plan_reviewer=("sonnet", "low")), stages, ROUTES)
        self.assertEqual(["plan_reviewer on sonnet checks planner on opus: a checker must be stronger"], weaker)
        stronger = picks(builder=("sonnet", "high"), tester=("opus", "medium"))
        self.assertEqual([], triage.problems(stronger, stages, ROUTES))

    def test_a_missing_or_unknown_pick_is_refused(self):
        stages = triage.STAGES["plan"]
        answer = {**picks(), "tester": {"model": "gpt-6", "level": "medium"}, "completion": {"model": "opus"}}
        del answer["builder"]
        self.assertEqual(
            [
                "builder: no pick",
                "tester: model 'gpt-6' is not one of haiku, sonnet, opus",
                "completion: level None is not one of low, medium, high",
            ],
            triage.problems(answer, stages, ROUTES),
        )


class FloorTests(unittest.TestCase):
    def test_raise_only_refuses_a_weaker_model_or_a_lower_level_and_keeps_a_raise(self):
        stages = triage.STAGES["requirements"]
        lower = picks(planner=("haiku", "medium"), plan_reviewer=("opus", "low"))
        self.assertEqual([], triage.problems(lower, stages, ROUTES), "a free triage may lower a route")
        self.assertEqual(
            [
                "planner: haiku/medium is below its route sonnet/medium",
                "plan_reviewer: opus/low is below its route opus/medium",
            ],
            triage.problems(lower, stages, ROUTES, floor=True),
        )
        raised = picks(builder=("sonnet", "high"), tester=("opus", "medium"), investigator=("opus", "high"))
        self.assertEqual([], triage.problems(raised, stages, ROUTES, floor=True))

    def test_the_raise_only_question_names_each_stage_s_present_route(self):
        stages = triage.STAGES["requirements"]
        self.assertNotIn("No stage may run a weaker model", triage.question("requirements", stages, "task"))
        asked = triage.question("requirements", stages, "task", floor=ROUTES)
        self.assertIn("No stage may run a weaker model", asked)
        self.assertIn("  - planner: sonnet at medium", asked)
        self.assertTrue(triage.configured(driver.live_setup("claude-tiers-triage-raise")[1])["floor"])


class MomentTests(unittest.TestCase):
    def test_triage_after_requirements_waits_for_an_open_question(self):
        at = triage.Triage({"at": "requirements"}, Path("."))
        asking = {"next_stage": "draft_plan", "status": "WAITING_FOR_USER", "done": False}
        question = {"kind": "answer", "questions": [{"id": "Q1"}, {"id": "requirements-review-ab12"}]}
        self.assertFalse(at.due({**asking, "needs": question}, "requirements"))
        review = {"kind": "answer", "questions": [{"id": "requirements-review-ab12"}]}
        self.assertTrue(at.due({**asking, "needs": review}, "requirements"))
        self.assertTrue(at.due({**asking, "status": "PAUSED_REQUESTED", "needs": {"kind": "resume"}}, "requirements"))
        self.assertFalse(at.due({**asking, "status": "RUNNING", "needs": None}, "requirements"))
        self.assertEqual(driver.REQUIREMENTS_REVIEW, triage.REQUIREMENTS_REVIEW)


class ApplyTests(unittest.TestCase):
    def test_a_change_refused_until_its_checker_moves_is_tried_again_and_the_flags_follow(self):
        flags, _ = driver.live_setup("claude-tiers")
        models = {stage: triage.MODELS[route["model"]] for stage, route in ROUTES.items() if route["model"]}
        calls = []

        def call(*args, **kw):
            stage, model = args[args.index("--stage-model") + 1 : args.index("--stage-model") + 3]
            calls.append((stage, model))
            trial = {**models, stage: model}
            # As AutoCode refuses it: a checker on its producer's model; and one refusal no order can fix.
            shared = any(trial[made] == trial[checker] for made, checks in triage.CHECKS.items() for checker in checks)
            if shared or stage == "completion":
                return SimpleNamespace(returncode=2, stderr="refused", stdout="")
            models[stage] = model
            return SimpleNamespace(returncode=0, stderr="", stdout="")

        fake = SimpleNamespace(flags=flags, call=call, project="p", run_dir="r")
        chosen = picks(
            builder=("sonnet", "high"),
            tester=("opus", "medium"),
            completion=("opus", "high"),
            investigator=("sonnet", "medium"),
        )
        with tempfile.TemporaryDirectory() as root:
            applied = triage.Triage({"at": "requirements"}, Path(root)).apply(
                fake, chosen, triage.STAGES["requirements"], ROUTES
            )
        opus, sonnet = triage.MODELS["opus"], triage.MODELS["sonnet"]
        self.assertEqual(
            # Each pass retries what is left; a pass that changes nothing ends it.
            [("builder", sonnet), ("tester", opus), ("completion", opus)]
            + [("builder", sonnet), ("completion", opus)]
            + [("completion", opus)],
            calls,
        )
        self.assertEqual(
            [("tester", None), ("investigator", None), ("builder", None), ("completion", "refused")],
            [(row["stage"], row.get("refused")) for row in applied],
        )
        after = triage.current(fake.flags)
        self.assertEqual({"model": "sonnet", "level": "high"}, after["builder"])
        self.assertEqual({"model": "sonnet", "level": "medium"}, after["investigator"])
        self.assertEqual(ROUTES["completion"], after["completion"], "a refused change keeps its flags")
        self.assertEqual(ROUTES["planner"], after["planner"])

    def test_only_a_triage_profile_carries_the_setting(self):
        self.assertEqual({}, driver.live_setup("claude-tiers")[1])
        flags, env = driver.live_setup("claude-tiers-triage-requirements")
        self.assertEqual(driver.live_setup("claude-tiers")[0], flags)
        self.assertEqual("requirements", triage.configured(env)["at"])
        self.assertEqual("plan", profiles.resolve("claude-tiers-triage-plan")["triage"]["at"])


@unittest.skipUnless(sys.platform.startswith("linux"), "supervised provider requires supported Linux")
class FakeRunTests(unittest.TestCase):
    def test_triage_after_requirements_stops_before_the_first_plan_and_the_run_goes_on(self):
        with tempfile.TemporaryDirectory() as out:
            env = {key: value for key, value in os.environ.items() if key not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
            env[triage.ENV] = json.dumps({"at": "requirements", "answer": {}})
            done = subprocess.run(
                [sys.executable, "scenarios/run.py", "run", "bugfix-trivial", "--fake", "--out", out],
                cwd=Path(__file__).resolve().parent.parent,
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
            )
            self.assertIn("bugfix-trivial: PASS", done.stdout, done.stdout + done.stderr)
            evidence = next(Path(out).glob("*bugfix-trivial*"))
            record = json.loads((evidence / triage.FILE).read_text())
            steps = [json.loads(line) for line in (evidence / "steps.jsonl").read_text().splitlines()]
        self.assertIn(record["next_stage"], triage.FIRST_DRAFTS)
        self.assertTrue(record["reply"]["scripted"])
        # The fake routes are no Claude models, so the answer is refused and the profile's routes kept.
        self.assertEqual((True, []), (record["kept_routes"], record["applied"]))
        self.assertEqual(["start", "resume", "approve-plan", "resume"], [step["kind"] for step in steps])
        self.assertEqual(["--resume-paused"], steps[1]["args"])


if __name__ == "__main__":
    unittest.main()
