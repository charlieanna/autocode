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


class ApplyTests(unittest.TestCase):
    def test_changed_routes_go_through_the_cli_checkers_first_and_the_flags_follow(self):
        calls = []
        flags, _ = driver.live_setup("claude-tiers")

        def call(*args, **kw):
            calls.append(args[args.index("--stage-model") : args.index("--json")])
            return SimpleNamespace(returncode=2 if "completion" in args else 0, stderr="refused", stdout="")

        fake = SimpleNamespace(flags=flags, call=call, project="p", run_dir="r")
        with tempfile.TemporaryDirectory() as root:
            chosen = picks(
                builder=("sonnet", "high"),
                tester=("opus", "medium"),
                completion=("opus", "high"),
                investigator=("sonnet", "medium"),
            )
            applied = triage.Triage({"at": "requirements"}, Path(root)).apply(
                fake, chosen, triage.STAGES["requirements"], ROUTES
            )
        self.assertEqual(
            [
                ("--stage-model", "tester", "claude-opus-5-5", "medium"),
                ("--stage-model", "completion", "claude-opus-5-5", "high"),
                ("--stage-model", "builder", "claude-sonnet-5-5", "high"),
            ],
            calls,
        )
        self.assertEqual(["tester", "completion", "builder", "investigator"], [row["stage"] for row in applied])
        self.assertEqual("refused", applied[1]["refused"], "a refused change is recorded and its flags kept")
        after = triage.current(fake.flags)
        self.assertEqual({"model": "sonnet", "level": "high"}, after["builder"])
        self.assertEqual({"model": "sonnet", "level": "medium"}, after["investigator"])
        self.assertEqual(ROUTES["planner"], after["planner"])
        self.assertEqual(ROUTES["completion"], after["completion"])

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
