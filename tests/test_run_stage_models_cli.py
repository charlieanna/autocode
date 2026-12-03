"""Changing a started run's stage models between stages, through the real CLI and the status view.

A new task takes the saved stage choices; a started run keeps its own routes until the person changes
one here (autocode_run_stage_models, owner request 2026-11-10). Offline fake Codex; no model launches.
"""

import json
import subprocess
import unittest

from . import test_subprocess


class RunStageModelsCLITests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def command(self, args, expected):
        """``autocode ARGS`` exactly as a client runs a named argument array, with no added options."""
        result = subprocess.run(
            [*self.entry, *args], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=240
        )
        self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
        return result

    def status(self, run):
        return json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]

    def at_plan_approval(self, *settings):
        self.env["AUTOCODE_FIXTURE_MODE"] = "human-pending"
        self.launch([*settings, "Build a greeting tool"], 2)
        run, _ = self.saved()
        self.launch(["--run-dir", str(run), "--answer", "Q1=CLI"], 0)
        self.launch(["--run-dir", str(run)], 2)
        return run

    def test_a_started_run_changes_one_stage_between_stages_and_its_next_launch_runs_it(self):
        # Make the starting choice part of the fixture, independent of shipped defaults.
        run = self.at_plan_approval("--builder-model", "gpt-5.6-terra", "--builder-reasoning-effort", "medium")
        view = self.status(run)
        self.assertEqual("AWAITING_GOAL_APPROVAL", view["status"])
        offer = view["stage_models"]
        self.assertEqual({"changeable": True, "reason": None}, {key: offer[key] for key in ("changeable", "reason")})
        listed = json.loads(self.command(offer["next_command"], 0).stdout)
        stages = {stage["id"]: stage for stage in listed["stages"]}
        self.assertEqual("codex", listed["backend"])
        self.assertEqual({"model": "gpt-5.6-terra", "effort": "medium"}, stages["builder"]["chosen"])
        self.assertEqual(
            {role: route["model"] for role, route in view["routes"].items() if role in stages},
            {role: stage["chosen"]["model"] for role, stage in stages.items()},
            "the list shows the models this run runs, not the new-run choices",
        )
        options = {option["model"]: option["unavailable"] for option in stages["builder"]["options"]}
        self.assertRegex(options["gpt-5.6-sol"], "Tester and the Completion Reviewer check this stage's work")
        named = stages["builder"]["set"]["next_command"]
        fill = lambda model, effort: [model if w == "MODEL" else effort if w == "EFFORT" else w for w in named]  # noqa: E731
        state = run / "state.json"
        before = state.read_bytes()
        for model, effort, refused in (
            ("gpt-5.6-sol", "high", "Tester"),  # a checker would grade its own model's work
            ("gpt-5.6-terra", "medium", "already runs gpt-5.6-terra at medium"),
            ("gpt-6-astra", "ultra", "not a reasoning level"),
        ):
            with self.subTest(model=model, effort=effort):
                result = self.command(fill(model, effort), 2)
                self.assertIn(refused, result.stderr)
                self.assertEqual(before, state.read_bytes(), "a refused change saves nothing")
        other = [w if w != "builder" else "requirements" for w in fill("gpt-6-astra", "high")]
        self.assertIn("no requirements stage", self.command(other, 2).stderr)
        changed = self.command(fill("gpt-6-astra", "high"), 0)
        self.assertIn("The Builder now runs gpt-6-astra at high in this run (was gpt-5.6-terra)", changed.stdout)
        self.assertIn("no agent launched", changed.stdout)
        after = self.status(run)
        self.assertEqual("AWAITING_GOAL_APPROVAL", after["status"], "changing a model answers nothing")
        self.assertEqual(view["usage"]["accounting"]["attempt_count"], after["usage"]["accounting"]["attempt_count"])
        builder = after["routes"]["builder"]
        self.assertEqual(
            ("gpt-6-astra", "high", "user_explicit"), (builder["model"], builder["reasoning_effort"], builder["origin"])
        )
        [assignment] = after["route_assignments"]
        self.assertEqual(
            ("user_cli", "stage_models", "builder", "gpt-5.6-terra", "gpt-6-astra", "AWAITING_GOAL_APPROVAL"),
            tuple(assignment[k] for k in ("actor", "via", "role", "from", "to", "pause_status")),
        )
        self.assertEqual({"from": "medium", "to": "high", "named": True}, assignment["effort"])
        relisted = json.loads(self.command(offer["next_command"], 0).stdout)
        self.assertEqual(
            {"model": "gpt-6-astra", "effort": "high"},
            next(stage for stage in relisted["stages"] if stage["id"] == "builder")["chosen"],
        )
        self.assertFalse((self.root / "xdg-config" / "autocode" / "stages.toml").exists(), "new-run choices untouched")
        # The next Builder launch runs the changed route.
        self.env["AUTOCODE_APPROVE_GOAL_TOKEN"] = self.saved()[1]["displayed_goal"]
        self.launch(["--run-dir", str(run), "--approve-goal", "-"], 0)
        del self.env["AUTOCODE_APPROVE_GOAL_TOKEN"]
        self.launch(["--run-dir", str(run)], 2)
        attempts = self.status(run)["usage"]["accounting"]["attempts"]
        builders = [row for row in attempts if row.get("stage") == "builder"]
        self.assertTrue(builders, [row.get("stage") for row in attempts])
        self.assertEqual({"gpt-6-astra"}, {row["model"] for row in builders})

    def test_changing_tester_after_acceptance_tester_materialized_syncs_writer_route(self):
        run = self.at_plan_approval()
        state_path = run / "state.json"
        saved = json.loads(state_path.read_text())
        saved["settings"]["roles"]["acceptance_tester"] = {
            "engine": "codex",
            "model": saved["settings"]["roles"]["tester"]["model"],
            "reasoning_effort": "high",
        }
        saved.setdefault("sessions", {})["acceptance_tester"] = "stale-writer-session"
        state_path.write_text(json.dumps(saved, indent=2) + "\n")

        listed = json.loads(self.command(self.status(run)["stage_models"]["next_command"], 0).stdout)
        tester_set = next(s["set"]["next_command"] for s in listed["stages"] if s["id"] == "tester")
        cmd = ["gpt-6-luna" if w == "MODEL" else "default" if w == "EFFORT" else w for w in tester_set]
        self.command(cmd, 0)

        after = self.status(run)
        self.assertEqual(
            ("gpt-6-luna", None, "user_explicit"),
            (
                after["routes"]["tester"]["model"],
                after["routes"]["tester"]["reasoning_effort"],
                after["routes"]["tester"]["origin"],
            ),
        )
        self.assertEqual(
            ("gpt-6-luna", None, "derived"),
            (
                after["routes"]["acceptance_tester"]["model"],
                after["routes"]["acceptance_tester"]["reasoning_effort"],
                after["routes"]["acceptance_tester"]["origin"],
            ),
        )
        updated = json.loads(state_path.read_text())
        self.assertNotIn("acceptance_tester", updated.get("sessions", {}))
        self.assertIn("acceptance_tester", updated["user_events"][-1]["inherited_routes"])

    def test_repeatable_stage_model_swaps_coupled_roles_atomically_and_rejects_clash_or_duplicate(self):
        # #4398: swapping builder <-> tester (or planner <-> plan_reviewer) requires checking verifier
        # independence on the prospective final route table, not one flag at a time.
        run = self.at_plan_approval(
            "--builder-model",
            "gpt-5.6-terra",
            "--builder-reasoning-effort",
            "medium",
            "--tester-model",
            "gpt-5.6-sol",
            "--tester-reasoning-effort",
            "high",
            "--completion-model",
            "gpt-5.6-sol",
            "--completion-reasoning-effort",
            "high",
        )
        state_path = run / "state.json"
        before = state_path.read_bytes()

        # Single-flag clash gives the atomic-swap hint and saves nothing.
        clash = self.launch(
            ["--run-dir", str(run), "--stage-model", "builder", "gpt-5.6-sol", "high"],
            2,
        )
        self.assertIn("multiple --stage-model", clash.stderr)
        self.assertEqual(before, state_path.read_bytes())

        # Duplicate role in one command is refused without saving.
        dup = self.launch(
            [
                "--run-dir",
                str(run),
                "--stage-model",
                "builder",
                "gpt-6-astra",
                "high",
                "--stage-model",
                "builder",
                "gpt-6-luna",
                "high",
            ],
            2,
        )
        self.assertIn("Duplicate --stage-model", dup.stderr)
        self.assertEqual(before, state_path.read_bytes())

        # Atomic swap of builder + tester + completion in one command succeeds!
        swapped = self.launch(
            [
                "--run-dir",
                str(run),
                "--stage-model",
                "builder",
                "gpt-5.6-sol",
                "high",
                "--stage-model",
                "tester",
                "gpt-5.6-terra",
                "high",
                "--stage-model",
                "completion",
                "gpt-5.6-terra",
                "high",
            ],
            0,
        )
        self.assertIn("The Builder now runs gpt-5.6-sol at high", swapped.stdout)
        self.assertIn("The Tester now runs gpt-5.6-terra at high", swapped.stdout)
        self.assertIn("The Completion Reviewer now runs gpt-5.6-terra at high", swapped.stdout)
        after = self.status(run)
        self.assertEqual("gpt-5.6-sol", after["routes"]["builder"]["model"])
        self.assertEqual("gpt-5.6-terra", after["routes"]["tester"]["model"])
        self.assertEqual("gpt-5.6-terra", after["routes"]["completion"]["model"])
        for role in ("builder", "tester", "completion"):
            self.assertEqual("user_explicit", after["routes"][role]["origin"])


if __name__ == "__main__":
    unittest.main()
