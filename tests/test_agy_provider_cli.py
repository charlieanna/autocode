"""The built-in agy provider end to end: the real CLI, TaskRun and the offline `agy` fixture.

`tools/fake_agy.py` stands in for Antigravity CLI (`agy`) and `tools/fake_claude.py` for Claude Code:
each runs the scripted Codex fixture for a stage and answers in its tool's own stream shapes. PATH is
the fixture directory plus the system default, so an `agy` or `claude` installed on the host can never
be reached. Assertions read the status view, the CLI's output and the fixtures' own logs.
"""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import autocode_taskrun as taskrun

from tests import test_subprocess

TOOLS = Path(__file__).resolve().parents[1] / "tools"
BRIEF = "Build a greeting tool"
START = ("--workflow", "build", "--joint-planning", "--evidence-provenance", "fake")
CANARIES = ("GEMINI_API_KEY", "GOOGLE_API_KEY")


class AgyProviderCliTests(unittest.TestCase):
    def setUp(self):
        test_subprocess.SubprocessFlow.setUp(self)
        self.bin = self.root / "fixture-bin"
        for name in ("agy", "claude"):
            shutil.copy2(TOOLS / f"fake_{name}.py", self.bin / name)
            (self.bin / name).chmod(0o755)
        self.log = self.root / "agy-calls.jsonl"
        self.home = self.root / "agy-home"
        self.home.mkdir()
        self.env.update(
            {
                "PATH": os.pathsep.join((str(self.bin), str(Path(sys.executable).parent), os.defpath)),
                "HOME": str(self.home),
                "AUTOCODE_FIXTURE_AGY_LOG": str(self.log),
                "AUTOCODE_FIXTURE_CLAUDE_HOME": str(self.root / "claude-home"),
                "AUTOCODE_FIXTURE_MODE": "no-human",
                **dict.fromkeys(CANARIES, "CANARY"),
            }
        )
        self.env.pop("AUTOCODE_PASS_ENV", None)
        self.env["AUTOCODE_SECOND_VENDOR"] = "on"  # these tests check the second vendor itself

    def start(self, options, *extra):
        return taskrun.TaskRun.start(
            self.project, BRIEF, options=options, start_options=(*START, *extra), env=self.env, timeout=300
        )

    def finish(self, run, view):
        """Answer the planner's question and approve the plan, as a person would, until the run stops."""
        for _ in range(8):
            need = view["needs"] or {}
            if view["done"] or need.get("kind") not in ("answer", "approve_plan", "continue"):
                return view
            if need["kind"] == "answer":
                question = need["questions"][0]
                if "CLI" not in (question.get("options") or ()):
                    return view
                view = run.answer(question["id"], "CLI", resolver_token=need.get("resolver_token"))
            elif need["kind"] == "approve_plan":
                view = run.approve_plan(need["token"])
            view = run.advance_until_input()
        return view

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.is_file() else []

    def stages(self):
        return [call for call in self.calls() if "stream-json" in call["argv"]]

    def test_a_claude_code_run_has_its_work_checked_by_agy(self):
        run = self.start(("--engine", "claude"), "--role-transport", "tester=agy", "--tester-model", "gemini-4-neon")
        view = self.finish(run, run.status())
        self.assertEqual("TASK_COMPLETE", view["status"], view)
        self.assertEqual("claude", view["provider"])
        stages = self.stages()
        self.assertTrue(stages, "the Tester ran on Antigravity CLI")
        for call in stages:
            argv = call["argv"]
            self.assertEqual("gemini-4-neon", argv[argv.index("--model") + 1])
            self.assertIn("--dangerously-skip-permissions", argv)
            self.assertIn("--disable-slash-commands", argv)
            policy = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
            self.assertIn("command(git push)", policy["permissions"]["deny"])
            self.assertIn("mcp(*)", policy["permissions"]["deny"])
            self.assertFalse(set(CANARIES) & set(call["env_names"]), call["argv"])
        self.assertTrue(all(call["prompt_head"].startswith("You are the Validator") for call in stages), stages)

    def test_a_claude_code_run_moves_its_checks_to_a_signed_in_agy(self):
        run = self.start(("--engine", "claude"))
        view = self.finish(run, run.status())
        self.assertEqual("TASK_COMPLETE", view["status"], view)
        stages = self.stages()
        self.assertEqual({"gemini-4-neon"}, {call["argv"][call["argv"].index("--model") + 1] for call in stages})
        heads = {call["prompt_head"].split("\n", 1)[0] for call in stages}
        self.assertGreater(len(heads), 1, heads)
        moved = json.loads((Path(run.run_dir) / "state.json").read_text())["settings"]["second_vendor"]
        self.assertEqual("agy", moved["provider"])
        self.assertEqual(dict.fromkeys(("plan_reviewer", "tester", "completion"), "gemini-4-neon"), moved["roles"])

    def test_a_run_on_agy_completes(self):
        run = self.start(("--provider", "agy"))
        view = self.finish(run, run.status())
        self.assertEqual("TASK_COMPLETE", view["status"], view)
        self.assertEqual("agy", view["provider"])
        stages = self.stages()
        self.assertGreater(len(stages), 2)
        read_only = [call for call in stages if "read-only" in call["argv"][call["argv"].index("--settings") + 1]]
        self.assertTrue(read_only)
        for call in read_only:
            policy = json.loads(Path(call["argv"][call["argv"].index("--settings") + 1]).read_text())
            self.assertIn("write_file(*)", policy["permissions"]["deny"])

    def test_a_run_with_no_engine_takes_a_signed_in_agy(self):
        (self.bin / "claude").unlink()
        (self.bin / "codex").unlink()
        run = taskrun.TaskRun.start(self.project, BRIEF, options=(), start_options=START, env=self.env, timeout=300)
        self.assertEqual("agy", run.status()["provider"])

    def doctor(self):
        done = subprocess.run(
            [sys.executable, str(TOOLS / "autocode.py"), "doctor", "--workspace", str(self.project), "--json"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        return done, {check["name"]: check for check in json.loads(done.stdout)["checks"]}

    def test_doctor_reports_signed_in_and_signed_out_agy(self):
        _done, checks = self.doctor()
        self.assertEqual("ok", checks["engine:agy"]["status"], checks["engine:agy"])
        self.assertIn("Antigravity CLI 1.5.20", checks["engine:agy"]["detail"])
        self.env["AUTOCODE_FIXTURE_AGY_SIGNED_OUT"] = "1"
        _done, checks = self.doctor()
        self.assertEqual("warn", checks["engine:agy"]["status"], checks["engine:agy"])
        self.assertIn("not signed in", checks["engine:agy"]["detail"])

    def setup_shown(self):
        return subprocess.run(
            [sys.executable, str(TOOLS / "autocode.py"), "setup"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=self.project,
            stdin=subprocess.DEVNULL,
        ).stdout

    def test_setup_lists_a_signed_in_agy_and_how_it_checks_claude_code(self):
        # With Codex signed in as well, Codex checks first (owner decision 2026-12-02); agy checks without it.
        shown = self.setup_shown()
        self.assertIn("✔ Antigravity CLI: signed in", shown)
        self.assertIn("Codex is signed in too, so it checks the work of new runs on Claude Code", shown)
        (self.bin / "codex").unlink()
        shown = self.setup_shown()
        self.assertIn("✔ Antigravity CLI: signed in", shown)
        self.assertIn("New runs use Claude Code", shown)
        self.assertIn(
            "Antigravity CLI is signed in too, so it checks the work of new runs on Claude Code "
            "(Plan Reviewer, Tester, Completion Reviewer); a stage you choose a model for keeps it",
            shown,
        )


if __name__ == "__main__":
    unittest.main()
