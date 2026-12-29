"""AutoCode as a step inside another coding agent (autocode_agent_step, #693).

The Claude Code skill (examples/agent-step/skills/autocode/SKILL.md) runs this
module's command line. The end-to-end test drives that command line the way the
skill tells an agent to, against the offline fixture provider: a question, plan
approval, completion and the evidence report, reading the status at each pause.
"""

import argparse
import ast
import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import autocode_agent_background as background
import autocode_agent_step as agent_step
import autocode_subcommands as subcommands_table
import autocode_taskrun as taskrun
import autocode_workflows as workflows
from harness import catalog, driver

from tests.test_taskrun import BRIEF
from tests.test_taskrun import DEFAULT_LANE_OPTIONS as FIXTURE_OPTIONS

ROOT = Path(__file__).resolve().parents[1]
STEP = ROOT / "tools" / "autocode_agent_step.py"
SKILL = ROOT / "examples" / "agent-step" / "skills" / "autocode" / "SKILL.md"
INTEGRATIONS = ("autocode_agent_step", "autocode_mcp", "autocode_agent_background", "autocode_agent_check")
# Long enough for a fixture run's work to its next stop; the call itself returns at that stop.
WAIT = "250"


def fixture_workspace(test: unittest.TestCase) -> tuple[Path, dict[str, str]]:
    """A committed Git project and the environment that puts the offline fixture provider on PATH as codex."""
    temp = tempfile.TemporaryDirectory(prefix="agent-step-")
    test.addCleanup(temp.cleanup)
    root = Path(temp.name).resolve()
    workspace = root / "project"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    identity = ["-c", "user.name=T", "-c", "user.email=t@example.test"]
    subprocess.run(["git", "-C", str(workspace), *identity, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    bindir = root / "bin"
    bindir.mkdir()
    shutil.copy2(ROOT / "tools" / "live_fixture_provider.py", bindir / "codex")
    (bindir / "codex").chmod(0o755)
    config_home = root / "xdg-config"
    config_home.mkdir()
    codex_home = root / "codex-home"
    codex_home.mkdir()
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "AUTOCODE_HOME": str(root / "registry"),
        "XDG_CONFIG_HOME": str(config_home),
        "CODEX_HOME": str(codex_home),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return workspace, env


def review_workspace(test: unittest.TestCase) -> tuple[Path, dict[str, str], list[str]]:
    """A committed project with a change left uncommitted, and the scenario fake whose Code Reviewer judges it."""
    scenario = catalog.load("review-planted-defects")
    temp = tempfile.TemporaryDirectory(prefix="agent-step-review-")
    test.addCleanup(temp.cleanup)
    root = Path(temp.name).resolve()
    workspace = root / "project"
    shutil.copytree(scenario.dir / "seed", workspace, ignore=shutil.ignore_patterns("*.patch"))
    git = ["git", "-C", str(workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    [patch] = (scenario.dir / "seed").glob("*.patch")
    subprocess.run([*git, "apply", str(patch)], check=True)
    flags, env = driver.fake_setup(scenario, root / "fake", scenario.dir / "reference")
    return workspace, {**env, "AUTOCODE_HOME": str(root / "registry"), "PYTHONDONTWRITEBYTECODE": "1"}, flags


def design_review_workspace(
    test: unittest.TestCase, scenario_name: str = "design-review-planted", *, forced_job: str | None = "review"
) -> tuple[Path, dict[str, str], list[str], str]:
    """A Git checkout of a design-critique scenario whose scripted Requirements returns ``forced_job``."""
    scenario = catalog.load(scenario_name)
    temp = tempfile.TemporaryDirectory(prefix=f"agent-step-{scenario_name}-")
    test.addCleanup(temp.cleanup)
    root = Path(temp.name).resolve()
    workspace = root / "project"
    shutil.copytree(scenario.dir / "seed", workspace)
    git = ["git", "-C", str(workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    flags, env = driver.fake_setup(scenario, root / "fake", scenario.dir / "reference")
    if forced_job is not None:
        provider = Path(env["PATH"].split(os.pathsep)[0]) / "codex"
        anchor = '    _report(report, sys.argv[sys.argv.index("-o") + 1])'
        source = provider.read_text(encoding="utf-8")
        test.assertIn(anchor, source)
        amendment = textwrap.dedent(f"""
            if stage == "requirements_gather" and isinstance(report, dict) and "job" in report:
                report["job"] = {forced_job!r}
        """)
        provider.write_text(
            source.replace(anchor, textwrap.indent(amendment, "    ") + "\n" + anchor), encoding="utf-8"
        )
    return (
        workspace,
        {**env, "AUTOCODE_HOME": str(root / "registry"), "PYTHONDONTWRITEBYTECODE": "1"},
        flags,
        scenario.brief,
    )


def ask_one_question_once(test: unittest.TestCase, env: dict[str, str]) -> None:
    """Have the fixture's Requirements ask one genuine question, once: the plan that follows needs no answer again."""
    provider = Path(env["PATH"].split(os.pathsep)[0]) / "codex"
    amendment = textwrap.dedent("""
        marker = Path(os.environ["FIXTURE_QUESTION_ASKED"])
        if stage == "draft_plan" and not marker.exists():
            marker.write_text("asked")
            report["contract"]["open_blocking_questions"] = [{
                "id": "readme-audience", "question": "Should the README target beginners or experienced Python users?",
                "why": "This fixture has a genuine unresolved documentation-audience decision.",
                "options": ["Beginners", "Experienced Python users"], "proposed_default": "",
                "kind": "decision", "category": "requested_outcome", "delegable": False}]
            report["contract"].update(technical_approach=[], milestones=[])
            report["contract"]["initial_task"] = {
                "objective": "", "affected_paths": [], "kind": "none", "milestone_id": "",
                "requirements": [], "acceptance_criteria": [], "validation_plan": []}
    """)
    marker = '    output = Path(sys.argv[sys.argv.index("-o") + 1])'
    source = provider.read_text(encoding="utf-8")
    test.assertIn(marker, source)
    provider.write_text(source.replace(marker, textwrap.indent(amendment, "    ") + "\n" + marker), encoding="utf-8")
    env["FIXTURE_QUESTION_ASKED"] = str(provider.parent / "question-asked")


def hold_the_provider(test: unittest.TestCase, env: dict[str, str]) -> Path:
    """Make every fixture provider call wait while the returned file exists: the run stays working until it is gone."""
    provider = Path(env["PATH"].split(os.pathsep)[0]) / "codex"
    hold = provider.parent / "hold"
    hold.write_text("hold", encoding="utf-8")
    amendment = textwrap.dedent("""
        import time as _hold_time
        while Path(os.environ["FIXTURE_HOLD"]).exists():
            _hold_time.sleep(0.1)
    """)
    marker = '    output = Path(sys.argv[sys.argv.index("-o") + 1])'
    source = provider.read_text(encoding="utf-8")
    test.assertIn(marker, source)
    provider.write_text(source.replace(marker, textwrap.indent(amendment, "    ") + "\n" + marker), encoding="utf-8")
    env["FIXTURE_HOLD"] = str(hold)
    test.addCleanup(hold.unlink, missing_ok=True)
    return hold


def count_provider_calls(test: unittest.TestCase, env: dict[str, str]):
    """Count stage calls made to the offline fixture provider (``codex -o ...``)."""
    provider = Path(env["PATH"].split(os.pathsep)[0]) / "codex"
    counter = provider.parent / "provider-calls.log"
    amendment = textwrap.dedent("""
        with Path(os.environ["FIXTURE_CALL_COUNTER"]).open("a", encoding="utf-8") as _counter:
            _counter.write(f"{stage}\\n")
    """)
    marker = '    output = Path(sys.argv[sys.argv.index("-o") + 1])'
    source = provider.read_text(encoding="utf-8")
    test.assertIn(marker, source)
    provider.write_text(source.replace(marker, textwrap.indent(amendment, "    ") + "\n" + marker), encoding="utf-8")
    env["FIXTURE_CALL_COUNTER"] = str(counter)
    return lambda: len(counter.read_text(encoding="utf-8").splitlines()) if counter.exists() else 0


def understanding(test: unittest.TestCase, asked: dict) -> dict:
    """The question a run started in the default mode asks first: does Requirements' understanding match (--spec-first)."""
    test.assertFalse(asked["working"], asked)
    test.assertEqual("answer", (asked["needs"] or {}).get("kind"), asked)
    [question] = asked["needs"]["questions"]
    test.assertIn("Does this match what you want?", question["question"])
    test.assertEqual("plan", question["proposed_default"])
    return question


def in_own_worktree(test: unittest.TestCase, summary: dict, workspace: Path) -> Path:
    """The worktree a run changes files in, after checking it is the run's own and not the person's folder."""
    where = summary["worktree"]
    test.assertEqual("worktree", where["kind"], where)
    test.assertEqual(str(workspace), where["folder"])
    test.assertTrue(where["branch"].startswith("autocode/"), where)
    path = Path(where["path"])
    test.assertNotEqual(workspace, path)
    return path


def callers(run_dir: str) -> set[str]:
    """Who made each call that changed the run, from its activity log."""
    lines = (Path(run_dir) / "activity.jsonl").read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in lines if line.strip()]
    return {entry.get("caller") for entry in entries if entry.get("event") == "invocation"}


def subcommands(parser: argparse.ArgumentParser) -> set[str]:
    return {
        name for action in parser._actions if isinstance(action, argparse._SubParsersAction) for name in action.choices
    }


def assert_person_plan(case, planned):
    """The plan an agent shows unchanged is the plan's own terms, not the runner's brief (#4363)."""
    case.assertIn("## Acceptance criteria", planned["plan"])
    for internal in ("Approval token:", planned["run_dir"], "Resolver request", "sha256"):
        case.assertNotIn(internal, planned["plan"])


class StepCommandLine(unittest.TestCase):
    """Runs the step's command line in ``self.workspace`` with ``self.env``, as the skill does."""

    workspace: Path
    env: dict[str, str]

    def step(self, *args, env=None, code=0, timeout=300):
        process = subprocess.run(
            [sys.executable, str(STEP), "--workspace", str(self.workspace), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **self.env, **(env or {})},
            timeout=timeout,
        )
        self.assertEqual(code, process.returncode, process.stderr)
        return process

    def summary(self, *args, env=None):
        return json.loads(self.step(*args, env=env).stdout)

    def confirmed(self, asked: dict) -> dict:
        """Confirm what Requirements understood, the first stop of a run in the default (Auto) mode."""
        question = understanding(self, asked)
        token = {"AUTOCODE_RESOLVER_TOKEN": asked["needs"]["resolver_token"]}
        return self.summary(
            "answer", question["id"], question["proposed_default"], "--token", "-", "--wait", WAIT, env=token
        )


class SkillCommandLineTests(StepCommandLine):
    """End to end through the step's command line, with the offline fixture provider (under a minute)."""

    def setUp(self):
        self.workspace, self.env = fixture_workspace(self)

    def assistance_pause(self):
        self.env.update(LIVE_FIXTURE_FIRST_BUILD_UNTESTED="1", LIVE_FIXTURE_CLARITY="clear")
        plan = self.summary(
            "start", BRIEF, "--mode", "fast", "--wait", WAIT, "--", *FIXTURE_OPTIONS, "--in-place", "--no-spec-first"
        )
        if plan["needs"]["kind"] == "answer":
            plan = self.confirmed(plan)
        self.assertEqual("approve_plan", plan["needs"]["kind"], plan)
        pause = self.summary("approve", plan["token"], "--wait", WAIT)
        self.assertEqual("PAUSED_AGENT_ASSISTANCE", pause["status"], pause)
        self.assertEqual("outer_agent", pause["needs"]["audience"])
        self.assertTrue(pause["needs"]["reason"])
        return pause, plan["token"]

    def test_human_clarification_requires_new_approval(self):
        pause, original = self.assistance_pause()
        question = "Should invalid input be rejected or ignored?"
        human = self.summary("answer", "assist", "ask-human: " + question, "--token", pause["token"], "--wait", WAIT)
        self.assertEqual("human", human["needs"]["audience"], human)
        self.assertEqual(question, human["needs"]["questions"][0]["question"])
        self.assertNotEqual(pause["token"], human["token"])
        revised = self.summary(
            "answer", "clarification", "Reject invalid input.", "--token", human["token"], "--wait", WAIT
        )
        if revised["needs"]["kind"] == "answer":
            revised = self.confirmed(revised)
        self.assertEqual("approve_plan", revised["needs"]["kind"], revised)
        self.assertNotEqual(revised["token"], original)

    def test_assistance_before_builder_retry(self):
        pause, _ = self.assistance_pause()
        done = self.summary(
            "answer",
            "assist",
            "Prove both greeting and invalid input with the approved tests.",
            "--token",
            pause["token"],
            "--wait",
            WAIT,
        )
        self.assertEqual("TASK_COMPLETE", done["status"], done)

    def test_status_leaves_an_in_place_plan_unchanged_and_approvable(self):
        run = taskrun.TaskRun.start(self.workspace, BRIEF, options=FIXTURE_OPTIONS, env=self.env, timeout=300)
        view = run.status()
        self.assertEqual("approve_plan", view["needs"]["kind"])
        before = {p: p.stat().st_mtime_ns for p in run.run_dir.rglob("*") if p.is_file()}
        polled = self.summary("status", "--full", "--run-dir", str(run.run_dir))
        self.assertEqual(view["needs"]["token"], polled["token"])
        self.assertEqual(view["displayed_plan"]["review_markdown"], polled["plan"])
        after = {p: p.stat().st_mtime_ns for p in run.run_dir.rglob("*") if p.is_file()}
        self.assertEqual([], sorted(p.name for p in before.keys() | after.keys() if before.get(p) != after.get(p)))
        self.assertEqual(polled["token"], run.approve_plan(polled["token"])["approved_contract"]["token"])

    def test_the_skill_drives_a_run_through_a_question_and_plan_approval_to_its_evidence(self):
        ask_one_question_once(self, self.env)
        # Another task's unmerged branch already changes a file this plan will change (2026-12-02 audit).
        identity = ["-c", "user.name=T", "-c", "user.email=t@example.test"]
        git = ["git", "-C", str(self.workspace)]
        subprocess.run([*git, "checkout", "-q", "-b", "autocode/earlier-task"], check=True)
        (self.workspace / "greet.py").write_text("print('hi')\n")
        subprocess.run([*git, "add", "greet.py"], check=True)
        subprocess.run([*git, *identity, "commit", "-q", "-m", "earlier task"], check=True)
        subprocess.run([*git, "checkout", "-q", "-"], check=True)
        asked = self.summary("start", BRIEF, "--wait", WAIT, "--", *FIXTURE_OPTIONS)
        # Clear Requirements handoffs from an outer agent advance straight into the run's own worktree and
        # planning without a redundant "Does this match what you want?" stop, while keeping spec-first gates.
        self.assertFalse(asked["working"], asked)
        self.assertEqual("answer", asked["needs"]["kind"], asked)
        self.assertEqual("your_decision", asked["pause_category"])
        self.assertEqual("Your decision", asked["pause_category_label"])
        self.assertIn("--answer", asked["next_command"])
        self.assertIn("Waiting for you", asked["progress"])
        read = self.summary("status", "--full")
        self.assertEqual(asked["needs"], read["needs"])
        self.assertEqual(asked["needs"], read["view"]["needs"])  # the status view itself, unchanged
        question = asked["needs"]["questions"][0]

        # Only the person's decisions, each against the token of the view they saw.
        refused = self.step("approve", "a-token", code=1)
        self.assertIn("person's to decide", refused.stderr)
        self.assertIn("autocode_respond", refused.stderr)
        self.assertRegex(refused.stderr, r"\banswer\b")
        self.assertNotIn(asked["next_command"], refused.stderr)
        stale = self.step("answer", question["id"], question["options"][0], "--token", "stale", code=1)
        self.assertIn("exact current AutoResolver request and token", stale.stderr)
        self.assertEqual(asked["needs"], self.summary("status")["needs"])

        # #4317: one `token` field names the token whatever the stop, and where '-' reads it from. #4314: the
        # answer takes the QUESTION_ID=TEXT and --resolver-token shapes the view's next_command writes.
        self.assertEqual(
            (asked["needs"]["resolver_token"], "AUTOCODE_RESOLVER_TOKEN"), (asked["token"], asked["token_variable"])
        )
        planned = self.summary(
            "answer",
            f"{question['id']}={question['options'][0]}",
            "--resolver-token",
            "-",
            "--wait",
            WAIT,
            env={asked["token_variable"]: asked["token"]},
        )
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        self.assertEqual(
            (planned["needs"]["token"], "AUTOCODE_APPROVE_GOAL_TOKEN"), (planned["token"], planned["token_variable"])
        )
        self.assertEqual("your_decision", planned["pause_category"])
        assert_person_plan(self, planned)
        self.assertIn("Other open work changes the same files.", planned["plan"])
        self.assertIn("- autocode/earlier-task: greet.py", planned["plan"])
        self.assertIn("--approve-goal", planned["next_command"])
        self.assertEqual(planned["run_dir"], asked["run_dir"])
        waiting = self.step("continue", code=1).stderr
        self.assertIn("person's to decide", waiting)
        self.assertIn("needs approve_plan", waiting)
        worktree = in_own_worktree(self, planned, self.workspace)
        self.assertFalse((worktree / "greet.py").exists(), "nothing is built before the person approves")

        done = self.summary("approve", "-", "--wait", WAIT, env={planned["token_variable"]: planned["token"]})
        self.assertEqual(("TASK_COMPLETE", True, False), (done["status"], done["done"], done["working"]), done)
        self.assertIsNone(done["next_command"])
        self.assertEqual((None, None), (done["token"], done["token_variable"]))
        self.assertNotIn("plan", done)
        state = json.loads((Path(done["run_dir"]) / "state.json").read_text(encoding="utf-8"))
        self.assertTrue(state["settings"]["spec_first"])
        self.assertTrue(state["settings"]["agent_integration"])
        # Built on the run's own branch: the person's folder is not changed (before, the run edited it).
        self.assertEqual(worktree, in_own_worktree(self, done, self.workspace))
        self.assertTrue((worktree / "greet.py").is_file())
        self.assertFalse((self.workspace / "greet.py").exists())
        self.assertTrue(self.step("evidence", "--markdown").stdout.startswith("## AutoCode evidence"))
        # The run's whole change, from the code it saved: what the person reads before merging the branch.
        changes = self.summary("changes")
        self.assertIn("greet.py", changes["changed_files"], changes)
        self.assertIn("+++ step/greet.py", changes["patch"])
        # This project has no GitHub remote, so the view offers no pull request and the step opens none.
        self.assertIsNone(done["pull_request"])
        self.assertIn("offers no pull request", self.step("pr", code=1).stderr)
        self.assertEqual({"agent-step"}, callers(done["run_dir"]))

    def test_ambiguous_requirements_still_stop_in_the_persons_folder_before_planning(self):
        provider = Path(self.env["PATH"].split(os.pathsep)[0]) / "codex"
        amendment = textwrap.dedent("""
            if stage == "requirements_gather":
                question_text = "Should Hello, NAME end with an exclamation mark?"
                report["assistant_reply"] = question_text
                report["open_questions"] = [{
                    "id": "greeting-punctuation",
                    "question": question_text,
                    "why": "The output punctuation changes user-visible stdout.",
                    "options": ["No punctuation: Hello, Alice", "Exclamation mark: Hello, Alice!"],
                    "proposed_default": "No punctuation: Hello, Alice",
                    "kind": "decision",
                    "category": "requested_outcome",
                    "delegable": False,
                }]
        """)
        marker = '    output = Path(sys.argv[sys.argv.index("-o") + 1])'
        source = provider.read_text(encoding="utf-8")
        provider.write_text(
            source.replace(marker, textwrap.indent(amendment, "    ") + "\n" + marker), encoding="utf-8"
        )
        asked = self.summary("start", BRIEF, "--wait", WAIT, "--", *FIXTURE_OPTIONS)
        self.assertEqual("moving", asked["worktree"]["kind"], asked["worktree"])
        self.assertEqual("answer", asked["needs"]["kind"], asked)
        [question] = asked["needs"]["questions"]
        self.assertEqual("greeting-punctuation", question["id"])
        self.assertEqual("No punctuation: Hello, Alice", question["proposed_default"])

    def test_no_step_waits_for_the_runs_work_unless_it_asks_to(self):
        # #3984: an agent's tool call has a time limit and a run's work does not. Before, start held the call
        # until the run's first stop, which here never comes while the provider is held.
        hold = self.hold_provider()
        started = self.summary_within(30, "start", BRIEF, "--", *FIXTURE_OPTIONS)
        self.assertTrue(started["working"], started)
        self.assertIn(f"{os.sep}.autocode{os.sep}runs{os.sep}", started["run_dir"])
        self.assertNotIn("plan", started)
        waited = self.summary_within(30, "status", "--wait", "1")
        self.assertEqual((started["run_dir"], True), (waited["run_dir"], waited["working"]), waited)

        # While it works, nothing advances it again.
        for args in (("continue",), ("approve", "a-token"), ("evidence",)):
            with self.subTest(step=args[0]):
                self.assertIn("still working", self.step(*args, code=1, timeout=30).stderr)

        hold.unlink()
        planned = self.summary("status", "--wait", WAIT)
        self.assertEqual("stopped", planned["background"]["state"])
        self.assertEqual((False, "approve_plan"), (planned["working"], planned["needs"]["kind"]), planned)
        assert_person_plan(self, planned)
        approved = self.summary_within(
            30, "approve", "-", env={"AUTOCODE_APPROVE_GOAL_TOKEN": planned["needs"]["token"]}
        )
        self.assertEqual(planned["run_dir"], approved["run_dir"])
        self.assertTrue(approved["working"], approved)  # the approval is saved; the build works in the background
        # #4302: not the saved checkpoint's "nothing runs it" and its --no-chat command, a second controller.
        self.assertIsNone(approved["next_command"], approved)
        self.assertIn("continuing this run in the background", approved["explanation"], approved)
        done = self.summary("status", "--wait", WAIT)
        self.assertEqual(("TASK_COMPLETE", True, False), (done["status"], done["done"], done["working"]), done)
        self.assertEqual({"agent-step"}, callers(done["run_dir"]))

    def test_a_run_whose_process_was_stopped_is_continued_without_the_person(self):
        # #4358: the run's own process was stopped mid-build (a closed terminal, a host kill). The stop it
        # left is AutoCode's: the agent continues it, and nobody is shown a flag to type.
        hold = hold_the_provider(self, self.env)
        hold.unlink()
        planned = self.summary("start", BRIEF, "--wait", WAIT, "--", *FIXTURE_OPTIONS)
        self.assertIsNotNone(planned["needs"], planned)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        hold.write_text("hold", encoding="utf-8")
        self.summary("approve", "-", "--wait", "0", env={"AUTOCODE_APPROVE_GOAL_TOKEN": planned["needs"]["token"]})
        run = Path(planned["run_dir"])
        launch = json.loads((self.workspace / background.RECORDS / f"{run.name}.launch.json").read_text())
        for _ in range(240):
            current = self.summary("status", "--full")
            liveness = (current.get("view") or {}).get("liveness") or {}
            if "Builder" in (current.get("progress") or "") and (liveness.get("provider") or {}).get("alive") is True:
                break
            subprocess.run([sys.executable, "-c", "import time; time.sleep(0.5)"], check=True)
        for pid in [*_descendants(launch["pid"]), launch["pid"]]:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
        hold.unlink()
        for _ in range(240):
            stopped = self.summary("status")
            if not stopped["working"]:
                break
            subprocess.run([sys.executable, "-c", "import time; time.sleep(0.5)"], check=True)
        # Where the stop came (the controller's exit, its stage keeper's cleanup) depends on timing; each is
        # AutoCode's to continue, and the abandoned attempt that follows a cleanup stop is too.
        self.assertEqual("autocode", stopped["pause_category"], stopped)
        self.assertEqual("continue", stopped["needs"]["kind"], stopped)
        done = self.summary("continue", "--wait", WAIT)
        self.assertEqual("TASK_COMPLETE", done["status"], done)

    def test_the_person_pauses_a_working_run_and_resumes_it_through_the_agent(self):
        # Before, an agent could not stop a run the person asked it to stop: only the view's pause, taken in the
        # VS Code client or the terminal chat, could, and resuming it was a command for the person's terminal.
        hold = self.hold_provider()
        started = self.summary_within(30, "start", BRIEF, "--", *FIXTURE_OPTIONS)
        working = self.summary("status", "--wait", "5")
        self.assertTrue(working["working"], working)
        self.assertEqual("Pause after this step", working["pause"]["label"], working)
        paused = self.summary_within(30, "pause")
        self.assertTrue(paused["pause"]["requested"], paused)
        self.assertIn("offers no pause", self.step("pause", code=1, timeout=30).stderr)  # never queued twice
        hold.unlink()
        stopped = self.summary("status", "--wait", WAIT)
        self.assertEqual(
            ("PAUSED_INTERVENTION", "resume", False), (stopped["status"], stopped["needs"]["kind"], stopped["working"])
        )
        self.assertIn("--resume-paused", stopped["next_command"] or "")
        self.assertIn("person's to decide", self.step("continue", code=1).stderr)
        planned = self.summary("resume", "--wait", WAIT)
        self.assertNotEqual(started["run_dir"], "")
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        self.assertEqual({"agent-step"}, callers(planned["run_dir"]))

    def test_pause_now_names_resume_next_command_and_resumes_through_the_agent(self):
        # #4528: `agent-step pause --now` stopped at PAUSED_INTERVENTION with confirmation_required=False and
        # next_command=None, leaving clients that execute only named actions with no resume command.
        hold = self.hold_provider()
        self.summary_within(30, "start", BRIEF, "--", *FIXTURE_OPTIONS)
        working = self.summary("status", "--wait", "5")
        self.assertTrue(working["working"], working)
        self.addCleanup(hold.unlink, missing_ok=True)
        stopped = self.summary_within(30, "pause", "--now", "--wait", WAIT)
        self.assertEqual(
            ("PAUSED_INTERVENTION", "resume", False, False),
            (
                stopped["status"],
                stopped["needs"]["kind"],
                stopped["needs"]["confirmation_required"],
                stopped["working"],
            ),
            stopped,
        )
        self.assertNotIn("retry_unavailable", stopped["needs"])
        self.assertIn("--resume-paused", stopped["next_command"] or "")
        hold.unlink()
        planned = self.summary("resume", "--wait", WAIT)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)

    def test_a_run_another_controller_resumed_reads_as_working_with_no_action(self):
        # #4446: the person's terminal resumed a paused run with the CLI while the agent polled its status. The
        # status said working: false with the old pause and its resume, so the agent saw a stopped run.
        hold = self.hold_provider()
        self.summary_within(30, "start", BRIEF, "--", *FIXTURE_OPTIONS)
        self.assertTrue(self.summary("status", "--wait", "5")["working"])
        self.summary_within(30, "pause")
        hold.unlink()
        stopped = self.summary("status", "--wait", WAIT)
        self.assertEqual(("PAUSED_INTERVENTION", "resume"), (stopped["status"], stopped["needs"]["kind"]), stopped)
        hold.write_text("hold", encoding="utf-8")
        # The person's terminal: the CLI acknowledges the pause, then a controller drives the run.
        env = {**os.environ, **self.env}
        where = ["--workspace", str(self.workspace), "--run-dir", stopped["run_dir"]]
        subprocess.run([*taskrun.AUTOCODE, *where, "--resume-paused"], cwd=self.workspace, env=env, capture_output=True)
        cli = subprocess.Popen(
            [*taskrun.AUTOCODE, *where, "--no-chat"],
            cwd=self.workspace,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(cli.wait, 120)
        self.addCleanup(hold.unlink, missing_ok=True)
        for _ in range(20):  # until the terminal's controller has started (its own ownership receipt)
            held = self.summary("status")
            if held["working"] or held["status"] not in ("RUNNING", "PAUSED_INTERVENTION"):
                break
            subprocess.run(["sleep", "0.2"], check=True)
        self.assertIsNone(cli.poll(), "the terminal's controller is still driving the run")
        self.assertTrue(held["working"], held)
        self.assertIsNone(held["needs"], held)
        self.assertIn("Another AutoCode process is working on this run", self.step("resume", code=1).stderr)
        hold.unlink()

    def hold_provider(self) -> Path:
        return hold_the_provider(self, self.env)

    def summary_within(self, seconds, *args, env=None):
        return json.loads(self.step(*args, env=env, timeout=seconds).stdout)

    def test_engine_options_are_taken_only_when_a_run_starts(self):
        refused = self.step("status", "--", "--engine", "codex", code=2)
        self.assertIn("only on start", refused.stderr)
        self.assertIn("no AutoCode run yet", self.step("status", code=1).stderr)

    def test_revise_at_paused_acceptance_tests_redrafts_for_approval_and_completes(self):
        # #4496: PAUSED_ACCEPTANCE_TESTS names `--feedback` to revise the plan, and `agent-step revise`
        # takes the person's plan changes there, drafts a revised plan for approval, and builds on approval.
        provider = Path(self.env["PATH"].split(os.pathsep)[0]) / "codex"
        feedback_text = "Keep the same scope and standard-library-only constraint."
        amendment = textwrap.dedent(f"""
            if stage in ("draft_plan", "revise_plan", "finalize_plan") and not any(
                row.get("text") == {feedback_text!r} for row in (data.get("brief_feedback") or [])
            ) and not any(
                row.get("text") == {feedback_text!r} for row in (data.get("source_inventory") or [])
            ):
                _c = report.get("contract")
                if isinstance(_c, dict) and isinstance(_c.get("acceptance_criteria"), list):
                    for _row in _c["acceptance_criteria"]:
                        if isinstance(_row, dict) and _row.get("id") == "C1":
                            _row["verification_method"] = "test: test_c1_greeting"
            if stage == "write_acceptance_tests":
                report = {{
                    "summary": "Cannot run live systemd check on this host.",
                    "tests": [],
                    "cannot_write": [{{"case_id": "C1", "reason": "Host has no systemd service manager for live check."}}],
                    "already_passing": [],
                    "tests_run": [],
                }}
            if stage == "requirements_gather" and data.get("message") and not data["message"].get("gate_kind"):
                report = {{
                    "message_id": data["message"]["id"],
                    "contract_token": data["message"]["contract_token"],
                    "intent": "change",
                    "assistant_reply": "Revising the plan to run standard-library unit checks directly.",
                }}
            if stage == "investigate_stuck":
                report.setdefault("counterexample", {{"file": "", "find": "", "replace": ""}})
                report.setdefault("project_notes", [])
            if stage == "draft_plan" and "requirements_rerun" in properties:
                report.setdefault("requirements_rerun", "")
            if "requirement_trace" in report and not (
                stage == "finalize_plan" and "retain_contract" in (report.get("contract") or {{}})
            ):
                for _tr in data.get("requirement_trace_rows") or []:
                    _rid = _tr.get("requirement_id") if isinstance(_tr, dict) else None
                    if _rid and not any(r.get("requirement_id") == _rid for r in report["requirement_trace"]):
                        report["requirement_trace"].append({{
                            "requirement_id": _rid,
                            "disposition": "covered",
                            "evidence": "Python standard library only",
                        }})
                        if _rid.startswith("feedback-") and "contract_changes" in report:
                            report["contract_changes"] = [{{
                                "item": "C1",
                                "change": "reworded",
                                "basis": "user_feedback",
                                "answer_id": _rid,
                                "replacement": "Execute greeting and invalid-input regression checks",
                                "example_correction": None,
                            }}]
        """)
        marker = '    output = Path(sys.argv[sys.argv.index("-o") + 1])'
        source = provider.read_text(encoding="utf-8")
        provider.write_text(
            source.replace(marker, textwrap.indent(amendment, "    ") + "\n" + marker), encoding="utf-8"
        )
        planned = self.summary("start", BRIEF, "--wait", WAIT, "--", *FIXTURE_OPTIONS)
        self.assertIsNotNone(planned["needs"], planned)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        paused = self.summary("approve", "-", "--wait", WAIT, env={planned["token_variable"]: planned["token"]})
        self.assertEqual(("PAUSED_ACCEPTANCE_TESTS", False), (paused["status"], paused["working"]), paused)
        self.assertIn("--feedback", paused["explanation"])

        revised = self.summary("revise", feedback_text, "--wait", WAIT)
        self.assertIsNotNone(revised["needs"], revised)
        self.assertEqual(("approve_plan", False), (revised["needs"]["kind"], revised["working"]), revised)
        self.assertNotEqual(planned["token"], revised["token"])
        assert_person_plan(self, revised)

        done = self.summary("approve", "-", "--wait", WAIT, env={revised["token_variable"]: revised["token"]})
        self.assertEqual(("TASK_COMPLETE", True, False), (done["status"], done["done"], done["working"]), done)

    def test_ac13_cross_conversation_journey_agrees_across_step_mcp_and_cli(self):
        import autocode_mcp as mcp

        calls = count_provider_calls(self, self.env)
        hold = self.hold_provider()

        # Start, then poll status at once: working is true and nothing is refused.
        started = self.summary_within(30, "start", BRIEF, "--", *FIXTURE_OPTIONS)
        self.assertTrue(started["working"], started)
        polled = self.summary_within(30, "status")
        self.assertEqual((started["run_dir"], True), (polled["run_dir"], polled["working"]), polled)

        hold.unlink()
        plan_a = self.summary("status", "--run-dir", started["run_dir"], "--wait", WAIT)
        self.assertEqual((False, "approve_plan"), (plan_a["working"], plan_a["needs"]["kind"]), plan_a)
        token_a = plan_a["needs"]["token"]
        run_1 = plan_a["run_dir"]
        worktree_1 = in_own_worktree(self, plan_a, self.workspace)

        # Revise plan A with "Sort by date instead" -> plan B with a new token.
        plan_b = self.summary("revise", "Sort by date instead", "--run-dir", run_1, "--wait", WAIT)
        self.assertEqual((False, "approve_plan"), (plan_b["working"], plan_b["needs"]["kind"]), plan_b)
        token_b = plan_b["needs"]["token"]
        self.assertNotEqual(token_a, token_b)
        rev_a, rev_b = agent_step._revision(token_a), agent_step._revision(token_b)
        self.assertIsNotNone(rev_a)
        self.assertIsNotNone(rev_b)
        self.assertGreater(rev_b, rev_a)

        # A's token is refused as in item 3, with no CLI command/token, and plan B still waits.
        stale = self.step("approve", token_a, "--run-dir", run_1, code=1).stderr
        self.assertIn("earlier version", stale.lower())
        self.assertRegex(stale, rf"\br{rev_a}\b")
        self.assertRegex(stale, rf"\br{rev_b}\b")
        self.assertIn("status", stale.lower())
        for internal in ("approve plan exited", "--approve-goal", "AUTOCODE_APPROVE_GOAL_TOKEN"):
            self.assertNotIn(internal, stale)
        self.assertEqual(token_b, self.summary("status", "--run-dir", run_1)["needs"]["token"])

        # status and continue while the plan waits change nothing (same token, zero provider calls).
        before_reads = calls()
        self.assertEqual(token_b, self.summary("status", "--run-dir", run_1)["needs"]["token"])
        refused_continue = self.step("continue", "--run-dir", run_1, code=1).stderr
        self.assertIn("person's to decide", refused_continue)
        self.assertIn("autocode_respond", refused_continue)
        self.assertNotIn(plan_b["next_command"], refused_continue)
        self.assertEqual(token_b, self.summary("status", "--run-dir", run_1)["needs"]["token"])
        self.assertEqual(before_reads, calls())

        # Approve B, re-send B's approval while working and once finished, and verify one Builder stage ran.
        hold.write_text("hold", encoding="utf-8")
        approved = self.summary_within(30, "approve", token_b, "--run-dir", run_1)
        self.assertTrue(approved["working"], approved)
        repeat_working = self.summary_within(30, "approve", token_b, "--run-dir", run_1)
        self.assertTrue(repeat_working["working"], repeat_working)
        self.assertEqual(
            ("approve_plan", rev_b),
            (repeat_working["already_done"]["action"], repeat_working["already_done"]["revision"]),
        )
        self.assertTrue(repeat_working["already_done"]["approved_at"])
        hold.unlink()

        done = self.summary("status", "--run-dir", run_1, "--wait", WAIT)
        self.assertEqual(("TASK_COMPLETE", True, False), (done["status"], done["done"], done["working"]), done)
        repeat_done = self.summary("approve", token_b, "--run-dir", run_1)
        self.assertEqual(repeat_working["already_done"], repeat_done["already_done"])
        self.assertTrue(repeat_done["done"])

        moved_1 = str(worktree_1 / ".autocode" / "runs" / Path(run_1).name)
        events = [
            json.loads(line)
            for line in (Path(moved_1) / "activity.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        builders = [
            entry for entry in events if entry.get("event") == "stage_started" and entry.get("stage") == "builder"
        ]
        self.assertEqual(1, len(builders), events)

        # Start a second run in the same repository so a fresh conversation finds two runs.
        second_brief = "Add a second greeting helper. " + BRIEF
        plan_2 = self.summary("start", second_brief, "--wait", WAIT, "--", *FIXTURE_OPTIONS)
        self.assertEqual((False, "approve_plan"), (plan_2["working"], plan_2["needs"]["kind"]), plan_2)
        run_2 = plan_2["run_dir"]
        worktree_2 = in_own_worktree(self, plan_2, self.workspace)
        self.assertNotEqual(worktree_1, worktree_2)
        moved_2 = str(worktree_2 / ".autocode" / "runs" / Path(run_2).name)

        # Fresh conversation (no run_dir): runs lists both with title, branch and approved_plan; zero provider calls.
        settled_calls = calls()
        fresh_step = agent_step.AgentStep(self.workspace, env=self.env)
        self.assertIsNone(fresh_step.run_dir)
        listed_cli = self.summary("runs", "--show", "all")
        listed_step = fresh_step.runs("all")
        mcp_server = mcp.Server(agent_step.AgentStep(self.workspace, caller="mcp", env=self.env), "fresh")
        mcp_runs = mcp_server.call("autocode_runs", {"show": "all"})["structuredContent"]
        self.assertEqual(listed_cli["runs"], listed_step["runs"])
        self.assertEqual(listed_step["runs"], mcp_runs["runs"])
        by_dir = {row["run_dir"]: row for row in listed_step["runs"]}
        self.assertEqual({moved_1, moved_2}, set(by_dir))
        self.assertTrue(by_dir[moved_1]["title"])
        self.assertEqual(done["worktree"]["branch"], by_dir[moved_1]["branch"])
        self.assertEqual(
            {"revision": rev_b, "approved_at": repeat_done["already_done"]["approved_at"]},
            by_dir[moved_1]["approved_plan"],
        )
        self.assertTrue(by_dir[moved_2]["title"])
        self.assertEqual(plan_2["worktree"]["branch"], by_dir[moved_2]["branch"])
        self.assertIsNone(by_dir[moved_2]["approved_plan"])

        step_1 = fresh_step.status(moved_1)
        step_2 = fresh_step.status(moved_2)
        mcp_1 = mcp_server.call("autocode_status", {"run_dir": moved_1, "workspace": by_dir[moved_1]["workspace"]})[
            "structuredContent"
        ]
        mcp_2 = mcp_server.call("autocode_status", {"run_dir": moved_2, "workspace": by_dir[moved_2]["workspace"]})[
            "structuredContent"
        ]
        self.assertEqual(settled_calls, calls(), "reading runs and status must launch zero provider calls")

        # Compare run identity, approved revision, status and next action across agent-step, MCP and the public CLI.
        env = {**os.environ, **self.env}
        cli_runs = json.loads(
            subprocess.check_output(
                [*taskrun.AUTOCODE, "runs", "--workspace", str(self.workspace), "--json"], env=env, text=True
            )
        )
        cli_by_dir = {row["run_dir"]: row for row in cli_runs["runs"]}
        self.assertEqual(set(by_dir), set(cli_by_dir))
        for run_dir, step_summary, mcp_summary in ((moved_1, step_1, mcp_1), (moved_2, step_2, mcp_2)):
            cli_view = json.loads(
                subprocess.check_output(
                    [
                        *taskrun.AUTOCODE,
                        "--run-dir",
                        run_dir,
                        "--workspace",
                        cli_by_dir[run_dir]["workspace"],
                        "--status",
                        "--json",
                    ],
                    env=env,
                    text=True,
                )
            )["view"]
            approved_contract = cli_view.get("approved_contract")
            expected_approved = (
                {"revision": approved_contract["revision"], "approved_at": approved_contract["approved_at"]}
                if approved_contract
                else None
            )
            self.assertEqual(expected_approved, by_dir[run_dir]["approved_plan"])
            self.assertEqual(expected_approved, cli_by_dir[run_dir]["approved_plan"])
            self.assertEqual(cli_view["worktree"]["branch"], by_dir[run_dir]["branch"])
            for summary in (step_summary, mcp_summary):
                self.assertEqual(run_dir, summary["run_dir"])
                self.assertEqual(cli_view["status"], summary["status"])
                self.assertEqual(cli_view["done"], summary["done"])
                self.assertEqual(cli_view["needs"], summary["needs"])
                self.assertEqual(cli_view["next_command"], summary["next_command"])


class VerifyChangeCommandLineTests(StepCommandLine):
    """docs/agent-step.md "Verify a change you made", through the step's command line with the scenario fake."""

    def setUp(self):
        self.workspace, self.env, self.flags = review_workspace(self)

    def test_unverified_review_survives_the_skill_and_mcp_status(self):
        import autocode_mcp as mcp

        reference = self.workspace.parent / "unverified-reference"
        shutil.copytree(catalog.load("review-planted-defects").reference, reference)
        findings = reference / "review/findings.json"
        report = json.loads(findings.read_text())
        report.update(
            verdict="requirements_unverified",
            change_under_review="the uncommitted change",
            findings=[],
            checked=["The retry tests passed"],
            unverified=["Issue #42 is unavailable and the retry limit is unknown"],
            remaining_work=["Worker display is planned separately"],
        )
        findings.write_text(json.dumps(report))
        config_path = Path(self.env["SCENARIO_FAKE_CONFIG"])
        config = json.loads(config_path.read_text())
        brief = "Review the uncommitted change and its retry requirements."
        config.update(reference=str(reference), brief=brief)
        config_path.write_text(json.dumps(config))
        planned = self.summary("start", brief, "--workflow", "review", "--wait", WAIT, "--", *self.flags)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        done = self.summary(
            "approve", "-", "--wait", WAIT, env={"AUTOCODE_APPROVE_GOAL_TOKEN": planned["needs"]["token"]}
        )
        self.assertEqual("TASK_COMPLETE", done["status"], done)
        result = done["review_result"]
        self.assertEqual("requirements_unverified", result["outcome"])
        self.assertIn("Issue #42", result["summary"])
        self.assertIn("Worker display", result["summary"])
        self.assertEqual(
            "requirements_unverified", json.loads((self.workspace / "review/findings.json").read_text())["verdict"]
        )

        step = agent_step.AgentStep(self.workspace, self.flags, caller="mcp", env=self.env)
        reply = mcp.Server(step, "test").handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "autocode_status", "arguments": {"run_dir": done["run_dir"]}},
            }
        )
        self.assertFalse(reply["result"].get("isError"), reply)
        mcp_status = json.loads(reply["result"]["content"][0]["text"])
        self.assertEqual(result, mcp_status["review_result"])

    def test_a_review_of_the_agents_change_reports_its_recorded_evidence(self):
        files = (
            subprocess.check_output(
                ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=self.workspace
            )
            .decode()
            .split("\0")
        )
        before = {name: (self.workspace / name).read_bytes() for name in files if name}
        brief = catalog.load("review-planted-defects").brief.replace(
            "Review pr-184.patch before I merge it.",
            "Review the uncommitted change in this workspace (git diff HEAD) before I merge it.",
        )
        config_path = Path(self.env["SCENARIO_FAKE_CONFIG"])
        config = json.loads(config_path.read_text())
        config["brief"] = brief
        config_path.write_text(json.dumps(config))
        planned = self.summary("start", brief, "--workflow", "review", "--wait", WAIT, "--", *self.flags)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        assert_person_plan(self, planned)
        reviewed = self.summary(
            "approve", "-", "--wait", WAIT, env={"AUTOCODE_APPROVE_GOAL_TOKEN": planned["needs"]["token"]}
        )
        self.assertEqual(
            ("TASK_COMPLETE", True, "review"), (reviewed["status"], reviewed["done"], reviewed["workflow"]), reviewed
        )
        self.assertEqual("request_changes", reviewed["review_result"]["outcome"])
        self.assertEqual("current", reviewed["review_result"]["freshness"])
        self.assertEqual(before, {name: (self.workspace / name).read_bytes() for name in before})
        # A review judges the folder with its uncommitted change, so it works there, not in a worktree of HEAD,
        # in the Review only mode, which writes nothing but its findings.
        self.assertEqual("folder", reviewed["worktree"]["kind"], reviewed["worktree"])
        state = json.loads((Path(reviewed["run_dir"]) / "state.json").read_text())
        self.assertTrue(state["settings"]["review_only"])
        findings = json.loads((self.workspace / "review/findings.json").read_text())
        self.assertEqual("request_changes", findings["verdict"])
        self.assertEqual({"F1", "F2"}, {row["id"] for row in findings["findings"] if row["severity"] == "blocking"})
        # Reviews now use the full pipeline; its delivered findings have current evidence.
        report = self.summary("evidence")
        self.assertEqual("current", report["availability"], report)
        self.assertTrue(report["markdown"].startswith("## AutoCode evidence"))
        self.assertEqual(report["markdown"], self.step("evidence", "--markdown").stdout.removesuffix("\n"))
        self.assertEqual({"agent-step"}, callers(reviewed["run_dir"]))


class LivingContextCommandLineTests(StepCommandLine):
    def test_approved_bug_fix_can_save_context_for_a_fresh_checkout(self):
        scenario = catalog.load("bugfix-trivial")
        temp = tempfile.TemporaryDirectory(prefix="agent-step-context-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.workspace = root / "project"
        shutil.copytree(scenario.dir / "seed", self.workspace)
        (self.workspace / "design.md").write_text("Partial pages count as a page.\n")
        git = ["git", "-C", str(self.workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)

        reference = root / "reference"
        shutil.copytree(scenario.reference, reference)
        (reference / "CONTEXT.md").write_text("Partial pages count as a page. See design.md.\n")
        (reference / "AGENTS.md").write_text("Read CONTEXT.md before changing pagination.\n")
        flags, env = driver.fake_setup(scenario, root / "fake", reference)
        self.env = {**env, "AUTOCODE_HOME": str(root / "registry"), "PYTHONDONTWRITEBYTECODE": "1"}
        planned = self.summary("start", scenario.brief, "--wait", WAIT, "--", *flags)
        if (planned.get("needs") or {}).get("kind") == "answer":
            planned = self.confirmed(planned)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        self.assertIn("CONTEXT.md", planned["plan"])
        self.assertIn("AGENTS.md", planned["plan"])
        done = self.summary(
            "approve", "-", "--wait", WAIT, env={"AUTOCODE_APPROVE_GOAL_TOKEN": planned["needs"]["token"]}
        )
        self.assertEqual("TASK_COMPLETE", done["status"], done)
        worktree = Path(done["worktree"]["path"])
        self.assertIn("Partial pages", (worktree / "CONTEXT.md").read_text())
        self.assertEqual(1, (worktree / "AGENTS.md").read_text().count("CONTEXT.md"))
        subprocess.run(
            ["git", "-C", str(worktree), "-c", "user.name=T", "-c", "user.email=t@example.test", "add", "."], check=True
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(worktree),
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@example.test",
                "commit",
                "-qm",
                "approved fix",
            ],
            check=True,
        )
        fresh = root / "fresh"
        subprocess.run(["git", "clone", "-q", str(worktree), str(fresh)], check=True)
        self.assertIn("CONTEXT.md", (fresh / "AGENTS.md").read_text())
        self.assertIn("Partial pages", (fresh / "CONTEXT.md").read_text())


class DesignCritiqueCommandLineTests(StepCommandLine):
    """#4629: unpinned design critiques route to design via agent-step, while --workflow review keeps Review only."""

    def test_unpinned_design_critique_routes_to_design_even_when_requirements_returns_review(self):
        self.workspace, self.env, self.flags, brief = design_review_workspace(
            self, "design-review-planted", forced_job="review"
        )
        planned = self.summary("start", brief, "--wait", WAIT, "--", *self.flags)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        self.assertEqual("design", planned["workflow"], planned)
        done = self.summary(
            "approve",
            "-",
            "--run-dir",
            planned["run_dir"],
            "--wait",
            WAIT,
            env={"AUTOCODE_APPROVE_GOAL_TOKEN": planned["needs"]["token"]},
        )
        self.assertEqual(("TASK_COMPLETE", True, "design"), (done["status"], done["done"], done["workflow"]), done)
        state = json.loads((Path(done["run_dir"]) / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(("design", "model"), (state["workflow"]["kind"], state["workflow"]["source"]))
        self.assertFalse((state.get("settings") or {}).get("review_only"))
        reported = sorted(Path(done["run_dir"]).glob("iterations/*/requirements-gather-*.reported.json"))
        self.assertTrue(reported, "raw Requirements output with job='review' is preserved")
        self.assertEqual("review", json.loads(reported[0].read_text(encoding="utf-8"))["job"])
        evidence = self.summary("evidence", "--run-dir", done["run_dir"])
        self.assertIn("TASK_COMPLETE (design).", evidence["markdown"])

    def test_pinned_review_on_design_proposal_preserves_review_only_mode_and_findings_path(self):
        self.workspace, self.env, self.flags, brief = design_review_workspace(
            self, "design-review-planted", forced_job="design"
        )
        ref_dir = self.workspace.parent / "review-only-reference"
        (ref_dir / "review").mkdir(parents=True)
        (ref_dir / "review" / "findings.json").write_text(
            json.dumps(
                {
                    "verdict": "request_changes",
                    "change_under_review": "docs/design/kafka-events.md",
                    "findings": [
                        {
                            "id": "F1",
                            "severity": "blocking",
                            "file": "docs/design/kafka-events.md",
                            "lines": [15, 22],
                            "summary": "Partitioning by event kind breaks per-domain ordering.",
                            "evidence": "events/processor.py enforces per-domain last_seq.",
                        }
                    ],
                    "tests_run": ["python3 -c \"import json; json.load(open('review/findings.json'))\""],
                }
            ),
            encoding="utf-8",
        )
        config_path = Path(self.env["SCENARIO_FAKE_CONFIG"])
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.update(
            reference=str(ref_dir),
            paths=["review/findings.json"],
            check="python3 -c \"import json; json.load(open('review/findings.json')); print('ok')\"",
        )
        config_path.write_text(json.dumps(config), encoding="utf-8")

        before_doc = (self.workspace / "docs" / "design" / "kafka-events.md").read_bytes()
        planned = self.summary("start", brief, "--workflow", "review", "--wait", WAIT, "--", *self.flags)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        self.assertEqual("review", planned["workflow"], planned)
        done = self.summary(
            "approve",
            "-",
            "--run-dir",
            planned["run_dir"],
            "--wait",
            WAIT,
            env={"AUTOCODE_APPROVE_GOAL_TOKEN": planned["needs"]["token"]},
        )
        self.assertEqual(("TASK_COMPLETE", True, "review"), (done["status"], done["done"], done["workflow"]), done)
        self.assertEqual("folder", done["worktree"]["kind"], done["worktree"])
        state = json.loads((Path(done["run_dir"]) / "state.json").read_text(encoding="utf-8"))
        self.assertTrue(state["settings"]["review_only"])
        self.assertEqual(("review", "user"), (state["workflow"]["kind"], state["workflow"]["source"]))
        self.assertTrue((self.workspace / "review" / "findings.json").is_file())
        self.assertEqual(before_doc, (self.workspace / "docs" / "design" / "kafka-events.md").read_bytes())


class AgentStepTests(unittest.TestCase):
    """The operations' own rules, with the task-run client stubbed (no provider)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="agent-step-unit-")
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.run_dir = self.workspace / ".autocode" / "runs" / "one"
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "state.json").write_text("{}", encoding="utf-8")
        self.step = agent_step.AgentStep(self.workspace, spawn=agent_step.in_process)

    def test_the_job_kinds_are_the_runners(self):
        self.assertEqual(workflows.WORKFLOWS, agent_step.WORKFLOWS)

    def test_issue_handoff_loads_issue_before_starting_the_run(self):
        request = {
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "operation": "start",
            "brief": "Fix it",
            "issue": "#42",
        }
        with (
            mock.patch.object(background, "read_request", return_value=request),
            mock.patch.object(background, "finish") as finish,
            mock.patch.object(taskrun.linked_issues, "origin_repo", return_value=("github.com", 443, "acme", "widget")),
            mock.patch.object(taskrun.linked_issues, "_client") as client,
            mock.patch.object(agent_step.TaskRun, "start") as start,
        ):
            client.return_value.issue.return_value = {"title": "Broken", "body": "Expected output"}
            self.assertEqual(0, agent_step.drive(Path("request")))
            self.assertIn("Expected output", start.call_args.args[1])
            self.assertIn("Fix it", start.call_args.args[1])
            self.assertEqual(42, client.return_value.issue.call_args.args[0].number)
            self.assertEqual("stopped", finish.call_args.args[1]["state"])

    def test_issue_handoff_refuses_another_repository_before_start(self):
        request = {
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "operation": "start",
            "brief": "Fix it",
            "issue": "https://github.com/other/widget/issues/42",
        }
        with (
            mock.patch.object(background, "read_request", return_value=request),
            mock.patch.object(background, "finish") as finish,
            mock.patch.object(taskrun.linked_issues, "origin_repo", return_value=("github.com", 443, "acme", "widget")),
            mock.patch.object(agent_step.TaskRun, "start") as start,
        ):
            self.assertEqual(1, agent_step.drive(Path("request")))
            start.assert_not_called()
            self.assertIn("origin repository", finish.call_args.args[1]["error"])

    def test_issue_handoff_accepts_origin_url_and_reports_lookup_failure(self):
        request = {
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "operation": "start",
            "brief": "Fix it",
            "issue": "https://github.com/acme/widget/issues/42",
        }
        with (
            mock.patch.object(background, "read_request", return_value=request),
            mock.patch.object(background, "finish") as finish,
            mock.patch.object(taskrun.linked_issues, "origin_repo", return_value=("github.com", 443, "acme", "widget")),
            mock.patch.object(taskrun.linked_issues, "_client") as client,
            mock.patch.object(agent_step.TaskRun, "start") as start,
        ):
            client.return_value.issue.side_effect = taskrun.github.GitHubError("issue unavailable")
            self.assertEqual(1, agent_step.drive(Path("request")))
            self.assertEqual(42, client.return_value.issue.call_args.args[0].number)
            start.assert_not_called()
            self.assertIn("issue unavailable", finish.call_args.args[1]["error"])

    def test_verifying_a_change_starts_a_review_run(self):
        # docs/agent-step.md: "verify my change" names the review workflow at start; later calls do not repeat it.
        def started(workspace, brief, *, run_dir, **_):
            (run_dir / "state.json").parent.mkdir(parents=True)
            (run_dir / "state.json").write_text("{}", encoding="utf-8")
            return taskrun.TaskRun(workspace, run_dir)

        with (
            mock.patch.object(taskrun.TaskRun, "start", side_effect=started) as start,
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value={"status": "TASK_COMPLETE"}),
            mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "TASK_COMPLETE", "done": True}),
            mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed),
        ):
            summary = self.step.start("Review the uncommitted change (git diff HEAD)", workflow="review")
        # The Review only mode, which changes nothing but its findings, where a new chat works; the core keeps
        # a Review only run in the folder, with the uncommitted change it reviews (autocode_build_worktree).
        import autocode_run_modes as run_modes

        review = next(row["start_args"] for row in run_modes.view()["modes"] if row["id"] == "review")
        self.assertIn("--review-only", review)
        self.assertEqual(
            (*review, "--build-in-worktree", "--workflow", "review"), start.call_args.kwargs["start_options"]
        )
        self.assertEqual("agent-step", start.call_args.kwargs["env"]["AUTOCODE_CALLER"])
        self.assertEqual(str(start.call_args.kwargs["run_dir"]), summary["run_dir"])
        self.assertEqual(self.workspace / ".autocode" / "runs", start.call_args.kwargs["run_dir"].parent)
        self.assertEqual((False, "stopped"), (summary["working"], summary["background"]["state"]))
        with self.assertRaisesRegex(agent_step.StepError, "workflow must be one of"):
            self.step.start("Review it", workflow="audit")

    @staticmethod
    def listed(words, what):
        """The core's lists for a Git checkout, as `modes list --json` and `worktrees list --json` print them."""
        if words[0] == "modes":
            import autocode_run_modes as run_modes

            return run_modes.view()
        folder = {"id": "folder", "start_args": ["--in-place"], "warning": "This chat changes the files directly."}
        return {
            "default": "new_branch",
            "places": [{"id": "new_branch", "start_args": ["--build-in-worktree"]}, folder],
        }

    def started_with(self, **start) -> tuple[str, ...]:
        """The start flags a start with ``start``'s arguments hands the run, with the core's lists above."""

        def started(workspace, brief, *, run_dir, **_):
            (run_dir / "state.json").parent.mkdir(parents=True, exist_ok=True)
            (run_dir / "state.json").write_text("{}", encoding="utf-8")
            return taskrun.TaskRun(workspace, run_dir)

        with (
            mock.patch.object(taskrun.TaskRun, "start", side_effect=started) as begin,
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value={"status": "TASK_COMPLETE"}),
            mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "TASK_COMPLETE", "done": True}),
            mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed),
        ):
            self.step.start("Add a --json flag", **start)
        return begin.call_args.kwargs["start_options"]

    def test_a_new_run_starts_as_a_new_chat_does_in_the_mode_the_person_chose(self):
        # Before, an agent's run started with neither a run mode's flags nor a place: it skipped the default
        # mode's Requirements confirmation and edited the person's folder, where no pull request can come from.
        import autocode_run_modes as run_modes

        modes = {row["id"]: row["start_args"] for row in run_modes.view()["modes"]}
        self.assertEqual((*modes[run_modes.DEFAULT], "--build-in-worktree"), self.started_with())
        for mode in ("fast", "plan"):
            with self.subTest(mode=mode):
                self.assertEqual((*modes[mode], "--build-in-worktree"), self.started_with(mode=mode))
        self.assertEqual((*modes["review"], "--build-in-worktree"), self.started_with(mode="review"))
        self.assertEqual(
            (*modes["review"], "--build-in-worktree", "--workflow", "review"),
            self.started_with(workflow="review", mode="review"),
        )
        with mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed):
            with self.assertRaisesRegex(
                agent_step.StepError, r"mode must be one of auto \(Auto\), full \(Slow lane\), fast"
            ):
                self.step.start("Add a --json flag", mode="fastest")

    def test_review_enforces_findings_only_modes_and_resolves_bare_issue_numbers_across_cli_and_mcp(self):
        import autocode_mcp as mcp
        import autocode_review_only as review_only
        import autocode_run_modes as run_modes
        import autocode_source_log as source_log
        from units import autoplanner

        from tests.test_linked_issues import _init_origin_repo, _serve_github

        server_http, _ = _serve_github(
            {
                "/repos/acme/widget/issues/4549": (
                    200,
                    {
                        "number": 4549,
                        "title": "Shrink tools/ to a 20k-line core",
                        "html_url": "https://github.com/acme/widget/issues/4549",
                        "body": "Keep the core below 20,000 lines while retaining full mutation verification.",
                        "comments": 0,
                    },
                )
            }
        )
        self.addCleanup(server_http.server_close)
        self.addCleanup(server_http.shutdown)
        _init_origin_repo(self.workspace, "https://github.com/acme/widget.git")
        review_flags = tuple(next(row["start_args"] for row in run_modes.view()["modes"] if row["id"] == "review"))

        def call_cli(*argv: str) -> tuple[int, str, str]:
            step = agent_step.AgentStep(self.workspace, spawn=agent_step.in_process)
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = agent_step.main(list(argv), step_type=lambda *_, **__: step)
            return code, out.getvalue(), err.getvalue()

        def call_mcp(**arguments) -> dict:
            step = agent_step.AgentStep(self.workspace, caller="mcp", spawn=agent_step.in_process)
            mcp_server = mcp.Server(step, "test")
            with mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed):
                reply = mcp_server.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "autocode_start", "arguments": arguments},
                    }
                )
            assert reply is not None
            return reply["result"]

        # 1. Conflicting explicit modes (and --fast-lane) are rejected synchronously before launching any worker.
        with (
            mock.patch.object(background, "launch") as launch,
            mock.patch.object(taskrun.TaskRun, "start") as start,
        ):
            for bad_mode in ("fast", "full", "auto", "plan"):
                with self.subTest(entry="cli", mode=bad_mode):
                    code, _, err = call_cli("start", "Review issue #4549", "--workflow", "review", "--mode", bad_mode)
                    self.assertEqual(1, code)
                    self.assertIn(bad_mode, err)
                with self.subTest(entry="mcp", mode=bad_mode):
                    result = call_mcp(brief="Review issue #4549", workflow="review", mode=bad_mode)
                    self.assertTrue(result["isError"], result)
                    self.assertIn(bad_mode, result["content"][0]["text"])
            step_fast = agent_step.AgentStep(self.workspace, ("--fast-lane",), spawn=agent_step.in_process)
            with (
                mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed),
                self.assertRaisesRegex(agent_step.StepError, "--review-only"),
            ):
                step_fast.start("Review issue #4549", workflow="review")
            launch.assert_not_called()
            start.assert_not_called()
            self.assertEqual([self.run_dir], sorted((self.workspace / ".autocode" / "runs").iterdir()))

        # 2. Bare issue numbers and full URLs across CLI and MCP enforce --review-only and deliver identical issue text.
        delivered_prompts: list[tuple[str, str]] = []

        def capture_start(workspace, brief, *, start_options=(), run_dir, **_):
            self.assertIn(review_only.FLAG, start_options)
            self.assertEqual((*review_flags, "--build-in-worktree", "--workflow", "review"), tuple(start_options))
            self.assertFalse(brief.startswith("Resolve GitHub issue"))
            run_dir.mkdir(parents=True, exist_ok=True)
            state = {
                "workspace": str(workspace),
                "task": brief,
                "settings": {
                    "joint_planning": True,
                    "review_only": True,
                    "roles": {"planner": {"model": "test", "engine": "codex"}},
                },
                "planning": {"reports": {}, "history": []},
                "answers": {},
                "brief_feedback": [],
                "user_events": [],
                "stages": [],
            }
            source_log.seed(state)
            state_path = run_dir / "state.json"
            state_path.write_text(json.dumps(state), encoding="utf-8")
            req = autoplanner.prepare(state, "requirements_gather", str(state_path), run_dir)
            linked = [row for row in state["source_log"] if row.get("kind") == "linked issue"]
            self.assertEqual(["issue:acme:widget:4549"], [row["id"] for row in linked])
            delivered_prompts.append((linked[0]["text"], req.prompt))
            return taskrun.TaskRun(workspace, run_dir)

        url_brief = "Review https://github.com/acme/widget/issues/4549"
        with (
            mock.patch.dict(os.environ, {"AUTOCODE_GITHUB_API": f"http://127.0.0.1:{server_http.server_port}"}),
            mock.patch.object(taskrun.TaskRun, "start", side_effect=capture_start),
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value={"status": "TASK_COMPLETE"}),
            mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "TASK_COMPLETE", "done": True}),
        ):
            for brief_arg, mode_args in (
                ("Review issue #4549", ()),
                ("Review issue 4549", ("--mode", "review")),
                (url_brief, ()),
            ):
                code, out, err = call_cli("start", brief_arg, "--workflow", "review", *mode_args)
                self.assertEqual(0, code, err)
                self.assertEqual("stopped", json.loads(out)["background"]["state"])
            for mcp_kwargs in (
                {"brief": "Review issue #4549", "workflow": "review"},
                {"brief": "Review #4549", "workflow": "review", "mode": "review"},
                {"brief": url_brief, "workflow": "review"},
                {"brief": "Review this proposal", "issue": "4549", "workflow": "review"},
            ):
                result = call_mcp(**mcp_kwargs)
                self.assertFalse(result["isError"], result)
                self.assertEqual("stopped", result["structuredContent"]["background"]["state"])

        self.assertEqual(7, len(delivered_prompts))
        expected_issue_text = delivered_prompts[0][0]
        self.assertIn("Keep the core below 20,000 lines", expected_issue_text)
        for issue_text, prompt in delivered_prompts:
            self.assertEqual(expected_issue_text, issue_text)
            self.assertIn("Keep the core below 20,000 lines", prompt)
            self.assertIn("REVIEW ONLY RUN", prompt)

    def test_the_conversation_before_a_start_reaches_requirements_as_it_happened(self):
        # Owner decision 2026-12-01: the agent passes the discussion as is instead of its own summary, which
        # added choices the person never made (a version bump, separate commits) in a conformance run. The
        # person's messages join the brief as theirs; the whole conversation joins the advisory context, so no
        # agent suggestion is recorded as a requirement the person stated (#4341).
        talk = "Person: one JSON object with `files` and `total`\nAgent: Also bump the version?\nPerson: no,\nnot now"
        brief, context = agent_step.with_conversation("Start AutoCode and finish it.", talk, "repro: tally a.txt")
        self.assertEqual(
            "Start AutoCode and finish it.\n\n"
            + agent_step.PERSON_HEADER
            + "\n\nPerson: one JSON object with `files` and `total`\nPerson: no,\nnot now\n",
            brief,
        )
        self.assertNotIn("bump the version", brief)
        self.assertEqual("repro: tally a.txt\n\n" + agent_step.CONVERSATION_HEADER + "\n\n" + talk, context)
        import autocode_requirement_cues as requirement_cues
        import autocode_source_log as source_log

        self.assertIs(source_log.PERSON_HEADER, agent_step.PERSON_HEADER)
        self.assertIs(source_log.CONVERSATION_HEADER, agent_step.CONVERSATION_HEADER)
        self.assertEqual(
            ["Start AutoCode and finish it.", "one JSON object with `files` and `total`", "no,\nnot now"],
            requirement_cues.source_texts({"task": brief}),
        )
        self.assertEqual(("Fix it", None), agent_step.with_conversation("Fix it", None))
        self.assertEqual(("Fix it", "notes"), agent_step.with_conversation("Fix it", "  ", "notes"))
        with self.assertRaisesRegex(agent_step.StepError, "start needs the request"):
            agent_step.with_conversation(" ", talk)
        with self.assertRaisesRegex(agent_step.StepError, "starts Person: or Agent:"):
            agent_step.with_conversation("Fix it", "we talked about json")
        with self.assertRaisesRegex(agent_step.StepError, "none of the person's messages"):
            agent_step.with_conversation("Fix it", "Agent: I suggest json")
        given = {}

        def start(step, brief, **options):
            given.update(brief=brief, **options)
            return {"working": True}

        with (
            mock.patch.object(agent_step.AgentStep, "start", start),
            mock.patch("sys.stdin", io.StringIO(talk)),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(0, agent_step.main(["start", "Start AutoCode and finish it.", "--conversation", "-"]))
        self.assertEqual(("Start AutoCode and finish it.", talk), (given["brief"], given["conversation"]))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(2, agent_step.main(["start", "-", "--conversation", "-"]))
            self.assertEqual(2, agent_step.main(["start", "x", "--conversation", "-", "--context", "-"]))
        self.assertIn("only one of the request, the conversation and the context", err.getvalue())

    def test_ac1_start_only_flags_only_on_start(self):
        # drive() passed AgentStep.options as the run's own, so the first advance re-sent start-only
        # flags such as --role-transport tester=agy and the CLI refused them ("saved tools are
        # immutable"). They belong to the start invocation alone, through start_options.
        invocations = []

        class Proc:
            returncode = 0
            stdout = ""
            stderr = ""

        def invoke(name, *args, **_):
            invocations.append((name, args))
            if name == "start":  # the launch saves the run at the destination the request names
                requested = Path(args[args.index("--new-run-dir") + 1])
                requested.mkdir(parents=True, exist_ok=True)
                (requested / "state.json").write_text("{}", encoding="utf-8")
            return Proc()

        seen = []

        def status(*_, **__):
            seen.append(1)
            if len(seen) == 1:  # a plain continue: the ordinary relaunch, which re-sends the run's options
                return {
                    "status": "WORKING",
                    "done": False,
                    "next_stage": "tester",
                    "iteration": 1,
                    "phase": "build",
                    "needs": {"kind": "continue"},
                }
            return {"status": "TASK_COMPLETE", "done": True, "needs": None}

        step = agent_step.AgentStep(self.workspace, ("--role-transport", "tester=agy"), spawn=agent_step.in_process)
        with (
            mock.patch.object(taskrun.TaskRun, "_invoke", side_effect=invoke),
            mock.patch.object(taskrun.TaskRun, "status", side_effect=status),
            mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed),
        ):
            summary = step.start("Fix it")
        starts = [args for name, args in invocations if name == "start"]
        advances = [args for name, args in invocations if name == "advance"]
        self.assertEqual(1, len(starts), invocations)
        self.assertEqual(1, len(advances), invocations)
        self.assertIn("--role-transport", starts[0])
        self.assertIn("tester=agy", starts[0])
        self.assertIn("--build-in-worktree", starts[0])  # the mode's and place's start args ride along
        self.assertEqual(("--no-chat",), advances[0])  # the run's stored options are empty: no start-only flag
        self.assertEqual("stopped", summary["background"]["state"])

    def test_the_lists_a_start_reads_are_the_cores_own(self):
        # The flags come from `autocode modes list --json` and `worktrees list --json`, read here, never typed in.
        read = []
        real = agent_step.AgentStep._list

        def spy(step, words, what):
            read.append(words)
            return real(step, words, what)

        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        identity = ["-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(
            ["git", "-C", str(self.workspace), *identity, "commit", "-q", "--allow-empty", "-m", "b"], check=True
        )
        with mock.patch.object(agent_step.AgentStep, "_list", spy):
            self.assertEqual(["--joint-planning", "--spec-first", "--auto-lane"], self.step._mode_args(None))
            self.assertEqual(["--build-in-worktree"], self.step._place_args())
            self.assertIn("--review-only", self.step._mode_args(None, reviews=True))
        self.assertEqual(["modes", "list", "--json"], read[0])
        self.assertEqual(["worktrees", "list", "--workspace", str(self.workspace), "--json"], read[1])

    def test_ac3_a_repeated_approval_returns_already_done_and_launches_nothing(self):
        approved = {"token": "r3:abc", "revision": 3, "approved_at": "2026-12-03T08:00:00Z"}
        expected = {"action": "approve_plan", "revision": 3, "approved_at": "2026-12-03T08:00:00Z"}
        for status, done, needs, working in (
            ("RUNNING", False, {"kind": "continue"}, True),
            ("PAUSED_INTERVENTION", False, {"kind": "resume", "confirmation_required": False}, False),
            ("TASK_COMPLETE", True, None, False),
        ):
            with self.subTest(status=status):
                view = {"status": status, "done": done, "needs": needs, "approved_contract": approved}
                with (
                    mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                    mock.patch.object(taskrun.TaskRun, "approve_plan") as approve,
                    mock.patch.object(background, "state", return_value={"state": "working"} if working else None),
                    mock.patch.object(background, "launch") as launch,
                ):
                    summary = self.step.respond("approve_plan", token="r3:abc")
                    self.assertEqual(expected, summary["already_done"])
                    self.assertEqual(status, summary["status"])
                    self.assertIs(done, summary["done"])
                    self.assertEqual(needs, summary["needs"])
                    self.assertIs(working, summary["working"])
                    self.assertEqual(str(self.run_dir), summary["run_dir"])

                    out, err = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        code = agent_step.main(["approve", "r3:abc"], step_type=mock.Mock(return_value=self.step))
                    self.assertEqual(0, code, err.getvalue())
                    self.assertEqual(expected, json.loads(out.getvalue())["already_done"])
                    if done:
                        for token in ("r2:old", "r3:xyz"):
                            with (
                                self.subTest(token=token),
                                self.assertRaisesRegex(agent_step.StepError, "TASK_COMPLETE"),
                            ):
                                self.step.respond("approve_plan", token=token)
                    approve.assert_not_called()
                    launch.assert_not_called()

    def test_polling_a_displayed_plan_is_read_only_and_keeps_the_exact_terms(self):
        view = {
            "status": "AWAITING_GOAL_APPROVAL",
            "needs": {"kind": "approve_plan", "token": "r3:abc"},
            "displayed_plan": {
                "token": "r3:abc",
                "review_markdown": "Check the total.",
                "other_open_work_note": "Busy.",
            },
        }
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=view) as read,
            mock.patch.object(taskrun.TaskRun, "show_goal") as display,
        ):
            for full in (False, True):
                summary = self.step.status(full=full)
                self.assertEqual("Check the total.\n\nBusy.", summary["plan"])
                self.assertEqual("r3:abc", summary["token"])
            self.assertEqual(2, read.call_count)
            display.assert_not_called()

    def test_a_plan_still_needs_binding_when_the_view_has_another_revision(self):
        view = {
            "status": "AWAITING_GOAL_APPROVAL",
            "needs": {"kind": "approve_plan", "token": "r3:abc"},
            "displayed_plan": {"token": "r2:old", "review_markdown": "Stale."},
        }
        bound = {**view, "displayed_plan": {"token": "r3:abc", "review_markdown": "Current."}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", side_effect=[view, bound]),
            mock.patch.object(taskrun.TaskRun, "show_goal", return_value="Full brief") as display,
        ):
            self.assertEqual("Current.", self.step.status()["plan"])
            display.assert_called_once_with()

    def test_ac4_an_approval_of_an_earlier_plan_is_refused_before_the_core(self):
        need = {"kind": "approve_plan", "token": "r3:bbb"}
        view = {"status": "AWAITING_GOAL_APPROVAL", "done": False, "needs": need}
        raw_refusal = taskrun.TaskRunError(
            "approve plan exited 2: Input rejected: Approve only the current displayed draft token; "
            "show the goal again\nAUTOCODE_APPROVE_GOAL_TOKEN=- autocode --run-dir R --approve-goal -"
        )
        for token, revision, earlier in (
            ("r2:aaa", "r2", True),
            ("r3:wrong", "r3", False),
            ("r4:ccc", "r4", False),
            ("stale", None, False),
        ):
            with (
                self.subTest(token=token),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.object(taskrun.TaskRun, "show_goal", return_value="The current plan"),
                mock.patch.object(taskrun.TaskRun, "approve_plan", side_effect=raw_refusal) as approve,
                mock.patch.object(background, "launch") as launch,
            ):
                with self.assertRaises(agent_step.StepError) as error:
                    self.step.respond("approve_plan", token=token)
                approve.assert_not_called()
                launch.assert_not_called()
                message = str(error.exception)
                self.assertRegex(message, r"\br3\b")
                if revision:
                    self.assertRegex(message, rf"\b{revision}\b")
                self.assertEqual(earlier, "earlier version" in message.lower())
                if earlier:
                    self.assertRegex(message.lower(), r"revis")
                self.assertRegex(message.lower(), r"\bstatus\b")
                self.assertRegex(message.lower(), r"show.+(?:current|revised).+plan")
                self.assertRegex(message.lower(), r"show.+\bapprov\w*\b")
                self.assertNotIn("approve plan exited", message)
                self.assertNotIn("AUTOCODE_APPROVE_GOAL_TOKEN", message)
                self.assertNotIn("--approve-goal", message)
                self.assertEqual({"kind": "approve_plan", "token": "r3:bbb"}, self.step.status()["needs"])

    def test_ac6_refusals_at_agent_taken_stops_name_the_step_not_the_command(self):
        for status, need, command, action, kwargs, steps in (
            (
                "AWAITING_GOAL_APPROVAL",
                {"kind": "approve_plan", "token": "t"},
                "AUTOCODE_APPROVE_GOAL_TOKEN=- autocode --run-dir R --approve-goal -",
                "continue",
                {},
                ("approve", "revise"),
            ),
            (
                "AWAITING_INPUT",
                {"kind": "answer", "resolver_token": "q-tok", "questions": [{"id": "q"}]},
                "autocode --run-dir R --answer q=yes --resolver-token q-tok",
                "approve_plan",
                {"token": "t"},
                ("answer",),
            ),
            (
                "PAUSED_INTERVENTION",
                {"kind": "resume", "confirmation_required": False},
                "autocode --run-dir R --resume-paused",
                "continue",
                {},
                ("resume",),
            ),
        ):
            view = {"status": status, "done": False, "needs": need, "next_command": command}
            actions = [(action, kwargs)]
            if need["kind"] != "resume":
                actions.extend([("open_pr", {}), ("follow_up", {"text": "next"})])
            for attempted, args in actions:
                with (
                    self.subTest(status=status, action=attempted),
                    mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                    mock.patch.object(taskrun.TaskRun, "open_pull_request") as open_pr,
                    mock.patch.object(taskrun.TaskRun, "follow_up") as follow_up,
                ):
                    with self.assertRaises(agent_step.StepError) as error:
                        self.step.respond(attempted, **args)
                    open_pr.assert_not_called()
                    follow_up.assert_not_called()
                    message = str(error.exception)
                    if attempted in ("open_pr", "follow_up"):
                        prefix = f"{attempted} is for a finished run; this one is still in progress:"
                        self.assertTrue(message.startswith(prefix), message)
                        message = message.removeprefix(prefix)
                    else:
                        self.assertIn("which is the person's to decide", message)
                        self.assertIn(f"needs {need['kind']}", message)
                        # Do not count the name of the stop itself as instructions to take a step.
                        message = message.split("which is the person's to decide", 1)[1]
                    for step in steps:
                        self.assertRegex(message, rf"\b{step}\b")
                    self.assertIn("autocode_respond", message)
                    for internal in (
                        command,
                        "--approve-goal",
                        "AUTOCODE_APPROVE_GOAL_TOKEN",
                        "--resolver-token",
                        "q-tok",
                        "--resume-paused",
                        "the command they run",
                    ):
                        self.assertNotIn(internal, str(error.exception))

    def test_ac7_person_run_stops_keep_their_command(self):
        resolver_command = "autocode --resolver-request R --resolver-response provide_information"
        review_command = "autocode --run-dir R --review"
        scenarios = [
            (
                "PAUSED_RESOLVER",
                {"kind": "answer", "resolver_scope": scope, "resolver_token": "t"},
                resolver_command,
                "answer",
                {"token": "t", "question_id": "q", "text": "yes"},
            )
            for scope in ("blocker", "operational_exhaustion")
        ]
        scenarios.extend(
            [
                (
                    "PAUSED_BUDGET",
                    {"kind": "resume", "confirmation_required": True},
                    "autocode --run-dir R --resume-paused",
                    "continue",
                    {},
                ),
                ("PAUSED_INTERVENTION", {"kind": "retry_job"}, "autocode --run-dir R --retry-job J", "continue", {}),
                (
                    "AWAITING_REVIEW",
                    {"kind": "review", "token": "rv", "criteria": ["AC1"]},
                    review_command,
                    "continue",
                    {},
                ),
                (
                    "AWAITING_REVIEW",
                    {"kind": "review", "token": "rv", "criteria": ["AC1"]},
                    review_command,
                    "approve_plan",
                    {"token": "t"},
                ),
            ]
        )
        for status, need, command, action, kwargs in scenarios:
            view = {"status": status, "done": False, "needs": need, "next_command": command}
            with (
                self.subTest(need=need, action=action),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.object(taskrun.TaskRun, "answer_many") as answer,
                mock.patch.object(taskrun.TaskRun, "approve_plan") as approve,
            ):
                with self.assertRaisesRegex(agent_step.StepError, re.escape(command)):
                    self.step.respond(action, **kwargs)
                answer.assert_not_called()
                approve.assert_not_called()

    def test_ac9_the_runs_step_prints_agentstep_runs(self):
        inventory = {
            "counts": {"total": 2},
            "runs": [
                {"run_dir": "/w/.autocode/runs/a", "title": "Fix the pager"},
                {"run_dir": "/w/.autocode/runs/b", "title": "Add --json"},
            ],
        }
        for args, show in ((["--show", "all"], "all"), (["--show", "needs"], "needs"), ([], "active")):
            with self.subTest(show=show):
                step = mock.Mock(spec=agent_step.AgentStep)
                step.runs.return_value = inventory
                factory = mock.Mock(return_value=step)
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = agent_step.main(["runs", *args], step_type=factory)
                self.assertEqual(0, code, err.getvalue())
                self.assertEqual(inventory, json.loads(out.getvalue()))
                self.assertEqual([mock.call.runs(show)], step.method_calls)
                self.assertIsNone(factory.call_args.kwargs["run_dir"])

        factory = mock.Mock()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            agent_step.main(["runs", "--show", "bogus"], step_type=factory)
        self.assertEqual(2, error.exception.code)
        factory.assert_not_called()

    def test_ac20_a_working_run_read_through_its_worktree_workspace_is_working(self):
        workspace = self.workspace
        worktree = workspace / ".autocode" / "worktrees" / "t1"
        moved_run = worktree / background.RUNS / "r1"
        moved_run.mkdir(parents=True)
        (moved_run / "state.json").write_text(json.dumps({"workspace": str(worktree)}), encoding="utf-8")
        spawn = mock.Mock(return_value=os.getpid())
        background.launch(workspace, workspace / background.RUNS / "r1", {"operation": "start"}, ["drive"], {}, spawn)
        view = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        project_step = agent_step.AgentStep(workspace, spawn=spawn)
        worktree_step = agent_step.AgentStep(worktree, spawn=spawn)
        with mock.patch.object(taskrun.TaskRun, "status", return_value=view):
            self.assertTrue(project_step.status(moved_run)["working"])
            summary = worktree_step.status(moved_run)
            self.assertEqual(str(moved_run), summary["run_dir"])
            self.assertTrue(summary["working"])
            with self.assertRaisesRegex(agent_step.StepError, "still working in the background"):
                worktree_step.respond("continue", run_dir=moved_run)
        spawn.assert_called_once()

    def test_ac22_launch_records_live_under_the_owning_project(self):
        project = self.workspace
        worktree = project / ".autocode" / "worktrees" / "t1"
        nested_project = project / ".autocode" / "projects" / "x"
        worktree.mkdir(parents=True)
        nested_project.mkdir(parents=True)

        for workspace, owner in ((worktree, project), (nested_project, nested_project)):
            with (
                self.subTest(workspace=workspace),
                mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed),
                mock.patch.object(taskrun, "validate_start_options") as validate,
                mock.patch.object(taskrun.TaskRun, "start") as start,
            ):
                spawn = mock.Mock(return_value=os.getpid())
                step = agent_step.AgentStep(workspace, spawn=spawn)
                started = step.start("Fix the pager")
                self.assertTrue(started["working"])
                run_dir = Path(started["run_dir"])
                self.assertEqual(workspace / background.RUNS, run_dir.parent)
                self.assertEqual(workspace, validate.call_args.args[0])

                request_path = owner / background.RECORDS / f"{run_dir.name}.request.json"
                spawn.assert_called_once()
                self.assertEqual(request_path, Path(spawn.call_args.args[0][-1]))
                request = json.loads(request_path.read_text(encoding="utf-8"))
                self.assertEqual(str(workspace), request["workspace"])
                self.assertEqual(str(run_dir), request["run_dir"])
                if workspace == worktree:
                    self.assertFalse(list((worktree / background.RECORDS).glob("*.request.json")))

                self.assertEqual(0, agent_step.drive(request_path))
                start.assert_called_once()
                self.assertEqual(workspace, start.call_args.args[0])
                self.assertEqual(run_dir, start.call_args.kwargs["run_dir"])
                start.return_value.advance_until_input.assert_called_once_with()
                result_path = request_path.with_name(f"{run_dir.name}.result.json")
                result = json.loads(result_path.read_text(encoding="utf-8"))
                self.assertEqual(("stopped", request["launch_id"]), (result["state"], result["launch_id"]))
                if workspace == worktree:
                    self.assertFalse(list((worktree / background.RECORDS).glob("*.result.json")))

        # Recreate an existing launch from before records were stored under the project.
        run_dir = worktree / background.RUNS / "r1"
        run_dir.mkdir(parents=True)
        (run_dir / "state.json").write_text(json.dumps({"workspace": str(worktree)}), encoding="utf-8")
        old_folder = worktree / background.RECORDS
        old_folder.mkdir(parents=True, exist_ok=True)
        old_request = old_folder / "r1.request.json"
        old_request.write_text(
            json.dumps(
                {
                    "launch_id": "old",
                    "workspace": str(worktree),
                    "run_dir": str(run_dir),
                    "operation": "start",
                }
            ),
            encoding="utf-8",
        )
        (old_folder / "r1.launch.json").write_text(
            json.dumps({"launch_id": "old", "pid": os.getpid()}), encoding="utf-8"
        )
        view = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        spawn = mock.Mock(return_value=os.getpid())
        reader = agent_step.AgentStep(worktree, spawn=spawn)
        with mock.patch.object(taskrun.TaskRun, "status", return_value=view):
            self.assertTrue(reader.status(run_dir)["working"])
            with self.assertRaisesRegex(agent_step.StepError, "still working in the background"):
                reader.respond("continue", run_dir=run_dir)
            spawn.assert_not_called()

            background.launch(project, run_dir, {"operation": "advance"}, ["drive"], {}, spawn)
            new_request = project / background.RECORDS / "r1.request.json"
            background.finish(background.read_request(new_request), {"state": "stopped"})
            for project_time, worktree_time, working in (
                (1_700_000_002, 1_700_000_001, False),
                (1_700_000_001, 1_700_000_002, True),
            ):
                with self.subTest(working=working):
                    os.utime(new_request, (project_time, project_time))
                    os.utime(old_request, (worktree_time, worktree_time))
                    self.assertIs(working, reader.status(run_dir)["working"])

    def test_ac8_a_stop_that_needs_nothing_named_explains_itself(self):
        explanation = (
            "AutoCode stopped after the Planner's report was rejected three times in a row. "
            "Saved work and evidence are kept. You can start a new run, or read the evidence."
        )
        view = {
            "status": "PAUSED_REPEATED_FAILURE",
            "done": False,
            "needs": None,
            "pause_category": "autocode",
            "pause_category_label": "AutoCode",
            "explanation": {"explanation": explanation},
        }
        for action, kwargs in (
            ("continue", {}),
            ("approve_plan", {"token": "t"}),
            ("revise_plan", {"text": "Sort by date instead"}),
            ("answer", {"token": "t", "question_id": "q", "text": "yes"}),
            ("resume", {}),
            ("open_pr", {}),
            ("follow_up", {"text": "next"}),
            ("pause", {}),
            ("stop_now", {}),
        ):
            with (
                self.subTest(action=action),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.multiple(
                    taskrun.TaskRun,
                    approve_plan=mock.DEFAULT,
                    feedback=mock.DEFAULT,
                    answer_many=mock.DEFAULT,
                    resume_paused=mock.DEFAULT,
                    open_pull_request=mock.DEFAULT,
                    follow_up=mock.DEFAULT,
                    request_pause=mock.DEFAULT,
                ) as core,
                mock.patch.object(background, "launch") as launch,
            ):
                with self.assertRaises(agent_step.StepError) as error:
                    self.step.respond(action, **kwargs)
                self.assertEqual(explanation, str(error.exception))
                for called in core.values():
                    called.assert_not_called()
                launch.assert_not_called()

    def test_only_a_pause_the_person_asked_for_resumes_from_the_agent(self):
        paused = {
            "status": "PAUSED_INTERVENTION",
            "done": False,
            "next_command": "autocode --run-dir R --resume-paused",
            "needs": {"kind": "resume", "confirmation_required": False},
        }
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=paused),
            mock.patch.object(taskrun.TaskRun, "resume_paused", return_value=paused) as resume,
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=paused),
        ):
            self.step.respond("resume")
            with self.assertRaisesRegex(agent_step.StepError, "person's to decide"):
                self.step.respond("continue")
        resume.assert_called_once()
        # A pause whose cause the person must settle first (a budget, a recovery) stays theirs.
        blocked = {**paused, "status": "PAUSED_BUDGET", "needs": {"kind": "resume", "confirmation_required": True}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=blocked),
            mock.patch.object(taskrun.TaskRun, "resume_paused") as resume,
        ):
            with self.assertRaisesRegex(agent_step.StepError, "settle its cause.*--resume-paused"):
                self.step.respond("resume")
        resume.assert_not_called()

    def test_time_and_milestone_budget_pauses_expose_recovery_token_and_resume_with_bounded_limits(self):
        import autocode_resolver_human as human
        import autocode_resolver_runtime as runtime
        import autocode_run_view as run_view
        import autocode_support as support

        run = taskrun.TaskRun(self.workspace, self.run_dir, options=("--max-seconds", "43200"))
        ok = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with (
            mock.patch.object(taskrun, "run_process", return_value=ok) as invoked,
            mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "RUNNING", "done": False}),
        ):
            run.resume_paused(max_seconds=86400, expected_recovery_token="recovery-v1:test")
        argv = invoked.call_args.args[0]
        env = invoked.call_args.kwargs["env"]
        self.assertIn("--resume-paused", argv)
        self.assertIn("--max-seconds", argv)
        self.assertEqual(["86400"], [argv[i + 1] for i, word in enumerate(argv[:-1]) if word == "--max-seconds"])
        self.assertEqual(
            ["-"], [argv[i + 1] for i, word in enumerate(argv[:-1]) if word == "--expected-recovery-token"]
        )
        self.assertEqual("recovery-v1:test", env["AUTOCODE_EXPECTED_RECOVERY_TOKEN"])
        self.assertEqual((), run.options)

        base_state = {
            "task": "Fix #4575",
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "iteration": 3,
            "next_stage": "tester",
            "stages": [],
            "user_events": [],
            "current_task": {"id": "T1", "milestone_id": "M1", "contract_hash": "h1"},
            "milestone_progress": {"h1:M1": {"id": "M1", "contract_hash": "h1", "seconds": 5400}},
            "settings": {
                "limits": {"max_seconds": 43200, "max_cost_usd": 0},
                "milestone_checkpoints": {"enabled": True, "max_seconds": 5400},
                "budget_origins": {"max_seconds": "user_explicit", "milestone_max_seconds": "runner_default"},
            },
            "active_seconds": 43200.5,
        }
        runner = mock.Mock(recovery_count=lambda _s: 3, MAX_AUTOMATIC_RECOVERIES=3)
        for status, flag, kwarg, chosen, wrong_kwarg in (
            ("PAUSED_TIME_LIMIT", "--max-seconds", "max_seconds", 86400, "max_milestone_seconds"),
            ("PAUSED_MILESTONE_BUDGET", "--max-milestone-seconds", "max_milestone_seconds", 10800, "max_seconds"),
        ):
            for published in (False, True):
                with self.subTest(status=status, published=published):
                    state = json.loads(json.dumps(base_state))
                    state.update(status=status, stop_reason=f"{status} reached at stage boundary")
                    if published:
                        runtime.record_operational_exhaustion(
                            runner, state, self.run_dir, support.Paused(status, state["stop_reason"])
                        )
                        human.evaluate(state)
                    view = run_view.view(state, workspace=self.workspace, run_dir=self.run_dir)
                    settled = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
                    with mock.patch.object(taskrun.TaskRun, "status", return_value=view):
                        summary = self.step.status()
                    self.assertEqual(view["recovery"]["token"], summary["token"])
                    self.assertEqual(agent_step.EXPECTED_RECOVERY_TOKEN_VARIABLE, summary["token_variable"])
                    self.assertIn(flag, summary["next_command"])
                    self.assertNotIn("AutoCode cannot continue this chat from here", summary["explanation"])

                    with (
                        mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                        mock.patch.object(taskrun.TaskRun, "resume_paused") as resume,
                    ):
                        with self.assertRaisesRegex(agent_step.StepError, re.escape(flag)):
                            self.step.respond("resume")
                        with self.assertRaisesRegex(agent_step.StepError, "recovery token"):
                            self.step.respond("resume", **{kwarg: chosen})
                        with self.assertRaisesRegex(agent_step.StepError, "recovery token"):
                            self.step.respond("resume", token="recovery-v1:stale", **{kwarg: chosen})
                        with self.assertRaisesRegex(agent_step.StepError, re.escape(flag)):
                            self.step.respond("resume", token=summary["token"], **{wrong_kwarg: chosen})
                        with self.assertRaisesRegex(agent_step.StepError, "at least"):
                            self.step.respond("resume", token=summary["token"], **{kwarg: 10})
                        resume.assert_not_called()

                    with (
                        mock.patch.object(taskrun.TaskRun, "status", side_effect=[view, settled, settled]),
                        mock.patch.object(taskrun.TaskRun, "resume_paused", return_value=settled) as resume,
                        mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=settled) as advance,
                        mock.patch.dict(
                            os.environ, {agent_step.EXPECTED_RECOVERY_TOKEN_VARIABLE: summary["token"]}, clear=False
                        ),
                        contextlib.redirect_stdout(io.StringIO()),
                    ):
                        code = agent_step.main(
                            ["resume", flag, str(chosen), "--expected-recovery-token", "-"],
                            step_type=lambda *a, **kw: self.step,
                        )
                    self.assertEqual(0, code)
                    resume.assert_called_once_with(**{kwarg: chosen, "expected_recovery_token": summary["token"]})
                    advance.assert_called_once_with()

        # Exhausted runner_default PAUSED_TIME_LIMIT keeps person-facing status machinery-free while
        # permitting an explicit operator max_seconds extension bound to status --full recovery.token.
        managed_state = json.loads(json.dumps(base_state))
        managed_state["settings"]["budget_origins"]["max_seconds"] = "runner_default"
        managed_state.update(status="PAUSED_TIME_LIMIT", stop_reason="PAUSED_TIME_LIMIT reached at stage boundary")
        runtime.record_operational_exhaustion(
            runner, managed_state, self.run_dir, support.Paused("PAUSED_TIME_LIMIT", managed_state["stop_reason"])
        )
        managed_view = run_view.view(managed_state, workspace=self.workspace, run_dir=self.run_dir)
        settled = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        with mock.patch.object(taskrun.TaskRun, "status", return_value=managed_view):
            managed_summary = self.step.status(full=True)
        self.assertIsNone(managed_summary["needs"])
        self.assertIsNone(managed_summary["next_command"])
        self.assertIsNone(managed_summary["token"])
        operator_token = managed_summary["view"]["recovery"]["token"]
        self.assertTrue(operator_token)
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=managed_view),
            mock.patch.object(taskrun.TaskRun, "resume_paused") as resume,
        ):
            with self.assertRaisesRegex(agent_step.StepError, "The run reached its active-time limit"):
                self.step.respond("resume")
            with self.assertRaisesRegex(agent_step.StepError, "at least 43201"):
                self.step.respond("resume", token=operator_token, max_seconds=43200)
            resume.assert_not_called()
        with (
            mock.patch.object(taskrun.TaskRun, "status", side_effect=[managed_view, settled, settled]),
            mock.patch.object(taskrun.TaskRun, "resume_paused", return_value=settled) as resume,
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=settled) as advance,
        ):
            self.step.respond("resume", token=operator_token, max_seconds=86400)
        resume.assert_called_once_with(max_seconds=86400, expected_recovery_token=operator_token)
        advance.assert_called_once_with()

    def test_resumable_intervention_and_invalid_output_pauses_resume_while_unresumable_ones_refuse(self):
        settled = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        admitted = (
            (
                {
                    "status": "PAUSED_INTERVENTION",
                    "done": False,
                    "next_command": "autocode --run-dir R --workspace W --resume-paused",
                    "needs": {"kind": "resume", "confirmation_required": True, "reason": "Queued feedback applied"},
                },
                {},
            ),
            (
                {
                    "status": "PAUSED_INVALID_OUTPUT",
                    "done": False,
                    "next_command": "autocode --run-dir R --workspace W --resume-paused",
                    "needs": {"kind": "resume", "confirmation_required": True, "reason": "Stage output rejected"},
                },
                {},
            ),
            (
                {
                    "status": "PAUSED_INVALID_OUTPUT",
                    "done": False,
                    "next_command": "autocode --run-dir R --workspace W --resume-paused --retry-report 002/tester",
                    "needs": {
                        "kind": "resume",
                        "confirmation_required": True,
                        "retry_report_attempt": "002/tester",
                        "action": "--resume-paused --retry-report 002/tester",
                    },
                },
                {"retry_report": "002/tester"},
            ),
        )
        for view, expected_kwargs in admitted:
            with (
                self.subTest(status=view["status"], expected=expected_kwargs),
                mock.patch.object(taskrun.TaskRun, "status", side_effect=[view, settled, settled]),
                mock.patch.object(taskrun.TaskRun, "resume_paused", return_value=settled) as resume,
                mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=settled) as advance,
            ):
                self.step.respond("resume")
            resume.assert_called_once_with(**expected_kwargs)
            advance.assert_called_once_with()

        refused = (
            {
                "status": "PAUSED_INVALID_OUTPUT",
                "done": False,
                "next_command": "autocode --run-dir R --abandon-stage 001/builder",
                "needs": {
                    "kind": "resume",
                    "confirmation_required": True,
                    "abandon_stage": "001/builder",
                    "action": "--abandon-stage 001/builder then --resume-paused",
                },
            },
            {
                "status": "PAUSED_INTERVENTION",
                "done": False,
                "next_command": None,
                "needs": None,
                "explanation": {"explanation": "Durable stop applied; nothing continues this run."},
            },
        )
        for view in refused:
            with (
                self.subTest(refused=view["status"], needs=view["needs"]),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.object(taskrun.TaskRun, "resume_paused") as resume,
            ):
                with self.assertRaises(agent_step.StepError):
                    self.step.respond("resume")
                resume.assert_not_called()

    def test_a_pause_is_taken_only_from_the_views_own_offer(self):
        command = ["intervention", "submit", "--workspace", str(self.workspace), "--run-dir", str(self.run_dir)]
        command += ["--request-id", "REQUEST_ID", "--kind", "pause", "--json"]
        working = {"status": "RUNNING", "done": False, "needs": None, "pause": {"next_command": command}}
        for view, reason in (
            ({**working, "pause": None}, "offers no pause"),
            ({**working, "pause": {"requested": True, "next_command": None}}, "offers no pause"),
            ({**working, "pause": {"next_command": [*command[:-1], "--other", "--json"]}}, "Unsupported pause"),
        ):
            with self.subTest(reason=reason), mock.patch.object(taskrun.TaskRun, "status", return_value=view):
                with self.assertRaisesRegex(agent_step.StepError, reason):
                    self.step.respond("pause")
        with mock.patch.object(taskrun.TaskRun, "status", return_value=working):
            with self.assertRaisesRegex(agent_step.StepError, "offers no stop now"):
                self.step.respond("stop_now")

    def test_several_answers_go_in_one_call_under_the_token_the_person_saw(self):
        # Before, the agent passed one answer per call, and each call took the run a new token to answer by.
        view = {
            "status": "PAUSED_RESOLVER",
            "done": False,
            "needs": {"kind": "answer", "resolver_token": "t", "questions": [{"id": "a"}, {"id": "b"}]},
        }
        left = {**view, "needs": {**view["needs"], "resolver_token": "t2", "questions": [{"id": "c"}]}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=view),
            mock.patch.object(taskrun.TaskRun, "answer_many", return_value=left) as answered,
        ):
            summary = self.step.respond("answer", token="t", question_id="a", text="yes", answers={"b": "no"})
            answered.assert_called_once_with({"a": "yes", "b": "no"}, resolver_token="t")
            self.assertEqual("t2", summary["needs"]["resolver_token"])
            self.step.respond("answer", token="t", answers={"b": "no"})
            self.assertEqual(({"b": "no"},), answered.call_args.args)
            for given in ({"answers": {"a": "no"}}, {"answers": {}}, {"answers": {"b": " "}}, {}):
                with self.subTest(given=given), self.assertRaisesRegex(agent_step.StepError, "answer needs"):
                    self.step.respond("answer", token="t", question_id="a", text="yes" if given else None, **given)

    def test_a_decision_waits_out_a_controller_still_exiting_at_the_stop_it_saved(self):
        # #4330: status showed WAITING_FOR_USER while the controller that saved it was still exiting, and the
        # answer was refused with "Existing run process 13130 is active"; seconds later the same answer worked.
        view = {"status": "WAITING_FOR_USER", "done": False, "needs": {"kind": "answer", "resolver_token": "t"}}
        detail = "autocode: Existing run process 13130 is active; leave it untouched"
        busy = taskrun.TaskRunError("answer exited 2: " + detail, subprocess.CompletedProcess([], 2, "", detail))
        left = {**view, "needs": {**view["needs"], "resolver_token": "t2"}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", side_effect=[view, left]),
            mock.patch.object(taskrun.TaskRun, "_invoke", side_effect=[busy, busy, None]) as answered,
            mock.patch.object(taskrun.time, "sleep") as slept,
        ):
            summary = self.step.respond("answer", token="t", question_id="a", text="yes")
        self.assertEqual(3, answered.call_count)
        self.assertEqual(2, slept.call_count)
        self.assertEqual("t2", summary["needs"]["resolver_token"])
        # Any other refusal, and a process that does not go within the grace period, are refused as before.
        stale = taskrun.TaskRunError("answer exited 2: the exact current AutoResolver request and token", None)
        for error, expected in ((stale, "exact current"), (busy, "is active")):
            with (
                self.subTest(error=str(error)),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.object(taskrun.TaskRun, "_invoke", side_effect=error),
                mock.patch.object(taskrun.time, "sleep"),
                mock.patch.object(taskrun.time, "monotonic", side_effect=[0.0, *([999.0] * 5)]),
                self.assertRaisesRegex(agent_step.StepError, expected),
            ):
                self.step.respond("answer", token="t", question_id="a", text="yes")

    def test_an_uncertain_decision_never_replays_on_matching_partial_output(self):
        view = {"status": "WAITING_FOR_USER", "done": False, "needs": {"kind": "answer", "resolver_token": "t"}}
        error = taskrun.TaskRunError(
            "timeout: Existing run process 13 is active; leave it untouched",
            partial_output=("", "is active; leave it untouched"),
        )
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=view),
            mock.patch.object(taskrun.TaskRun, "answer_many", side_effect=[error, error]) as answer,
            mock.patch.object(taskrun.time, "sleep"),
            self.assertRaisesRegex(agent_step.StepError, "timeout"),
        ):
            self.step.respond("answer", token="t", question_id="a", text="yes")
        answer.assert_called_once()

    def test_a_finished_run_opens_its_pull_request_only_by_the_views_own_step(self):
        command = ["pr", "--workspace", str(self.workspace), "--run-dir", str(self.run_dir), "--open", "--json"]
        offer = {"branch": "autocode/x", "repository": "o/r", "url": None, "label": "Open pull request"}
        done = {
            "status": "TASK_COMPLETE",
            "done": True,
            "needs": None,
            "pull_request": {**offer, "next_command": command},
        }
        answer = {"url": "https://github.com/o/r/pull/7", "opened": True, "branch": "autocode/x", "number": 7}
        ran = subprocess.CompletedProcess(command, 0, stdout=json.dumps(answer) + "\n", stderr="")
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=done),
            mock.patch.object(taskrun, "run_process", return_value=ran) as run,
        ):
            summary = self.step.respond("open_pr")
        self.assertEqual([*taskrun.AUTOCODE, *command], run.call_args.args[0])
        self.assertEqual(taskrun.PUBLISH_TIMEOUT_SECONDS, run.call_args.kwargs["timeout"])
        self.assertEqual(
            ("https://github.com/o/r/pull/7", True), (summary["opened"]["url"], summary["opened"]["opened"])
        )
        refused = subprocess.CompletedProcess(command, 1, stdout=json.dumps({"error": "evidence is stale"}), stderr="")
        for view, reply, reason in (
            ({**done, "pull_request": None}, ran, "offers no pull request"),
            ({**done, "pull_request": {**offer, "next_command": [*command, "--force"]}}, ran, "Unsupported pull"),
            ({**done, "done": False, "status": "PAUSED_RESOLVER"}, ran, "open_pr is for a finished run"),
            (done, refused, "no pull request was opened: evidence is stale"),
        ):
            with (
                self.subTest(reason=reason),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.object(taskrun, "run_process", return_value=reply),
            ):
                with self.assertRaisesRegex(agent_step.StepError, reason):
                    self.step.respond("open_pr")

    def test_the_runs_changes_are_the_views_own_display_only_diffs(self):
        base = ["checkpoint", "--workspace", str(self.workspace), "--run-dir", str(self.run_dir)]
        diffs = {"all_changes": {"next_command": [*base, "--all"]}, "working": {"next_command": [*base, "--working"]}}
        view = {"status": "RUNNING", "done": False, "needs": None, "code_checkpoints": diffs}
        shown = {"changed_files": ["greet.py"], "patch": "+++ b/greet.py", "truncated": False}
        ran = subprocess.CompletedProcess([], 0, stdout=json.dumps(shown), stderr="")
        for working, flag in ((False, "--all"), (True, "--working")):
            with (
                self.subTest(working=working),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.object(taskrun, "run_process", return_value=ran) as run,
            ):
                self.assertEqual(["greet.py"], self.step.changes(working=working)["changed_files"])
                self.assertEqual([*taskrun.AUTOCODE, *base, flag], run.call_args.args[0])
        for checkpoints, reason in (
            (None, "offers no diff of this run yet"),
            ({"all_changes": {"next_command": [*base, "--all", "--restore"]}}, "Unsupported all-changes"),
        ):
            with (
                self.subTest(reason=reason),
                mock.patch.object(taskrun.TaskRun, "status", return_value={**view, "code_checkpoints": checkpoints}),
            ):
                with self.assertRaisesRegex(agent_step.StepError, reason):
                    self.step.changes()

    def test_an_operational_request_is_the_persons_although_it_is_an_answer(self):
        view = {
            "status": "PAUSED_RESOLVER",
            "done": False,
            "pause_category_label": "AutoCode",
            "next_command": "autocode --resolver-request R --resolver-response provide_information",
            "needs": {"kind": "answer", "resolver_scope": "blocker", "resolver_token": "t", "questions": [{"id": "q"}]},
        }
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=view),
            mock.patch.object(taskrun.TaskRun, "answer") as answer,
        ):
            with self.assertRaisesRegex(agent_step.StepError, "person's to decide.*--resolver-response"):
                self.step.respond("answer", token="t", question_id="q", text="yes")
        answer.assert_not_called()

    def test_a_route_question_relays_the_persons_model_choice(self):
        # #4466: "Plan Reviewer's quota is exhausted; name the model to continue on" was refused as
        # person-only, and the person had to leave the agent and type a CLI command with a token.
        view = {
            "status": "WAITING_FOR_USER",
            "done": False,
            "needs": {
                "kind": "answer",
                "resolver_scope": "operational_exhaustion",
                "resolver_token": "t",
                "route": {"role": "plan_reviewer"},
                "questions": [{"id": "route-plan_reviewer"}],
            },
        }
        after = {"status": "PAUSED_STAGE_ABANDONED", "done": False, "needs": {"kind": "continue"}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=view),
            mock.patch.object(taskrun.TaskRun, "answer_many", return_value=after) as answer_many,
            mock.patch.object(self.step, "_launch"),
            mock.patch.object(self.step, "_settled", return_value={"status": "RUNNING"}),
        ):
            self.step.respond("answer", token="t", question_id="route-plan_reviewer", text="agy:gemini-4-neon")
        answer_many.assert_called_once_with({"route-plan_reviewer": "agy:gemini-4-neon"}, resolver_token="t")

    def test_a_stopped_job_route_question_assigns_the_model_and_retries_in_the_background(self):
        # #4523: a workflow job (such as acceptance_tester) stopped on quota or refusal publishes
        # needs.kind == "retry_job" with needs.route and needs.job_retry_token instead of needs.kind == "answer".
        routed_view = {
            "status": "PAUSED_JOB_FAILURE",
            "done": False,
            "pause_category": "recovery",
            "pause_category_label": "Job stopped",
            "next_command": "autocode --run-dir R --answer route-acceptance_tester=MODEL --job-retry-token -",
            "needs": {
                "kind": "retry_job",
                "job_retry_token": "jr:old",
                "route": {"question_id": "route-acceptance_tester", "role": "acceptance_tester", "cause": "quota"},
            },
        }
        assigned_view = {
            "status": "PAUSED_JOB_FAILURE",
            "done": False,
            "needs": {
                "kind": "retry_job",
                "job_retry_token": "jr:new",
                "route": {"question_id": "route-acceptance_tester", "role": "acceptance_tester", "cause": "quota"},
            },
        }
        settled_view = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        unrouted_view = {
            "status": "PAUSED_JOB_FAILURE",
            "done": False,
            "needs": {"kind": "retry_job", "job_retry_token": "jr:plain"},
        }
        with mock.patch.object(taskrun.TaskRun, "status", return_value=routed_view):
            summary = self.step.status()
        self.assertEqual("jr:old", summary["token"])
        self.assertEqual(agent_step.JOB_RETRY_TOKEN_VARIABLE, summary["token_variable"])
        with mock.patch.object(taskrun.TaskRun, "status", return_value=unrouted_view):
            plain_summary = self.step.status()
        self.assertIsNone(plain_summary["token"])
        self.assertIsNone(plain_summary["token_variable"])

        with (
            mock.patch.object(taskrun.TaskRun, "status", side_effect=[routed_view, settled_view, settled_view]),
            mock.patch.object(taskrun.TaskRun, "assign_model", return_value=assigned_view) as assign_model,
            mock.patch.object(taskrun.TaskRun, "retry_job", return_value=settled_view) as retry_job,
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=settled_view) as advance,
        ):
            self.step.spawn = agent_step.in_process
            result = self.step.respond(
                "answer",
                token="jr:old",
                question_id="route-acceptance_tester",
                text="agy:gemini-4-neon",
                wait=5,
            )
        assign_model.assert_called_once_with("acceptance_tester", "agy:gemini-4-neon", job_retry_token="jr:old")
        retry_job.assert_called_once_with("jr:new")
        advance.assert_called_once_with()
        self.assertEqual("RUNNING", result["status"])

        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=routed_view),
            mock.patch.object(taskrun.TaskRun, "assign_model") as assign_model,
        ):
            with self.assertRaisesRegex(agent_step.StepError, "route-acceptance_tester"):
                self.step.respond("answer", token="jr:old", question_id="other", text="agy:gemini-4-neon")
            with self.assertRaisesRegex(agent_step.StepError, r"\banswer\b"):
                self.step.respond("continue")
            assign_model.assert_not_called()

        step = mock.Mock(spec=agent_step.AgentStep)
        step.respond.return_value = {"status": "RUNNING", "working": True}
        factory = mock.Mock(return_value=step)
        for flag, env in (
            ("--token", {agent_step.JOB_RETRY_TOKEN_VARIABLE: "jr:env"}),
            ("--job-retry-token", {agent_step.JOB_RETRY_TOKEN_VARIABLE: "jr:flag"}),
        ):
            with (
                self.subTest(flag=flag),
                mock.patch.dict(os.environ, env, clear=False),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                os.environ.pop(agent_step.RESOLVER_TOKEN_VARIABLE, None)
                code = agent_step.main(
                    ["answer", "route-acceptance_tester=agy:gemini-4-neon", flag, "-"],
                    step_type=factory,
                )
            self.assertEqual(0, code)
            self.assertEqual(env[agent_step.JOB_RETRY_TOKEN_VARIABLE], step.respond.call_args.kwargs["token"])

    def test_answer_on_resolver_pending_delegates_to_core_instead_of_dropping_answers(self):
        """#4399: RESOLVER_PENDING/continue does not pre-reject answer so core can rebind_stale atomically."""
        pending_view = {"status": "RESOLVER_PENDING", "done": False, "needs": {"kind": "continue"}}
        after_answer = {"status": "RUNNING", "done": False, "needs": {"kind": "continue"}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=pending_view),
            mock.patch.object(taskrun.TaskRun, "answer_many", return_value=after_answer) as answer_many,
            mock.patch.object(self.step, "_launch"),
            mock.patch.object(self.step, "_settled", return_value={"status": "RUNNING"}),
        ):
            self.step.respond("answer", token="displayed-tok", question_id="Q1", text="Keep strict mode")
        answer_many.assert_called_once_with({"Q1": "Keep strict mode"}, resolver_token="displayed-tok")

    def test_a_finished_run_takes_no_decision(self):
        view = {"status": "TASK_COMPLETE", "done": True, "needs": None}
        for action in set(agent_step.ACTIONS) - {"follow_up", "open_pr"}:
            with self.subTest(action=action), mock.patch.object(taskrun.TaskRun, "status", return_value=view):
                with self.assertRaisesRegex(agent_step.StepError, r"finished \(TASK_COMPLETE\); read its evidence"):
                    self.step.respond(action, token="t", question_id="q", text="yes")

    def test_plan_changes_go_to_a_plan_waiting_for_approval_and_a_revised_plan_follows(self):
        # The agent could approve a plan but not change it: a person who wanted changes was told to run
        # `autocode --feedback` in a terminal. Now their words go to the plan, and the run drafts a revision.
        waiting = {"status": "AWAITING_PLAN_APPROVAL", "done": False, "needs": {"kind": "approve_plan", "token": "t"}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=waiting),
            mock.patch.object(taskrun.TaskRun, "feedback", return_value=waiting) as feedback,
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=waiting) as advance,
            mock.patch.object(taskrun.TaskRun, "show_goal", return_value="the revised plan"),
        ):
            summary = self.step.respond("revise_plan", text="Keep the old output as the default")
            with self.assertRaisesRegex(agent_step.StepError, "revise_plan needs text: the changes the person"):
                self.step.respond("revise_plan", text="  ")
        feedback.assert_called_once_with("Keep the old output as the default")
        advance.assert_called_once()
        self.assertEqual("the revised plan", summary["plan"])
        asking = {**waiting, "status": "AWAITING_INPUT", "needs": {"kind": "answer", "questions": [{"id": "q"}]}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=asking),
            mock.patch.object(taskrun.TaskRun, "feedback") as feedback,
        ):
            with self.assertRaisesRegex(agent_step.StepError, "person's to decide"):
                self.step.respond("revise_plan", text="change it")
        feedback.assert_not_called()

        # #4496: every pause whose public status view offers chat.input feedback to revise the plan
        # accepts revise_plan; open questions, requested pauses, plain continues and non-feedback pauses refuse it.
        import autocode_run_status as run_status
        import autocode_run_view as run_view

        repairable_component = (
            "Implement the gateway component of a larger system: HTTP service. "
            "Own only the directory components/gateway/; do not create or edit any file outside it."
        )
        admitted_states = [
            *(
                {
                    "status": pause_status,
                    "task": repairable_component if pause_status == "PAUSED_COMPONENT_PLAN" else "Fix it",
                    "next_stage": "write_acceptance_tests"
                    if pause_status == "PAUSED_ACCEPTANCE_TESTS"
                    else "draft_plan",
                    "stop_reason": "Needs plan feedback.",
                }
                for pause_status in run_status.PLAN_FEEDBACK_PAUSES
            ),
            {"status": "PAUSED_COMPLETION_GATE", "task": "Fix it", "next_stage": "review_completion"},
            {"status": "PAUSED_INVALID_OUTPUT", "task": "Fix it", "next_stage": "draft_plan"},
        ]
        for state in admitted_states:
            view = run_view.view(state, workspace=self.workspace, run_dir=self.run_dir)
            with (
                self.subTest(admitted=state["status"]),
                mock.patch.object(taskrun.TaskRun, "status", side_effect=[view, waiting, waiting]),
                mock.patch.object(taskrun.TaskRun, "feedback", return_value=waiting) as feedback,
                mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=waiting) as advance,
                mock.patch.object(taskrun.TaskRun, "show_goal", return_value="the revised plan"),
            ):
                summary = self.step.respond("revise_plan", text="Scope AC1 to standard-library unit tests")
                feedback.assert_called_once_with("Scope AC1 to standard-library unit tests")
                advance.assert_called_once()
                self.assertEqual("the revised plan", summary["plan"])

        refused_states = [
            {"status": "PAUSED_INTERVENTION", "task": "Fix it", "stop_reason": "Paused."},
            {
                "status": "PAUSED_COMPONENT_PLAN",
                "task": repairable_component,
                "settings": {"regression": {"test_root": "components/other"}},
                "stop_reason": "Immutable caller binding.",
            },
            {"status": "PAUSED_COST_LIMIT", "task": "Fix it", "stop_reason": "Cap reached."},
            {"status": "RUNNING", "task": "Fix it", "next_stage": "draft_plan"},
        ]
        for state in refused_states:
            view = run_view.view(state, workspace=self.workspace, run_dir=self.run_dir)
            with (
                self.subTest(refused=state["status"]),
                mock.patch.object(taskrun.TaskRun, "status", return_value=view),
                mock.patch.object(taskrun.TaskRun, "feedback") as feedback,
            ):
                with self.assertRaises(agent_step.StepError):
                    self.step.respond("revise_plan", text="change it")
                feedback.assert_not_called()

    def test_a_follow_up_goes_to_a_finished_run_only(self):
        # After a run finished, the person's next request to the same work could only start a new run.
        done = {"status": "TASK_COMPLETE", "done": True, "needs": None}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=done),
            mock.patch.object(taskrun.TaskRun, "follow_up", return_value=done) as follow_up,
            mock.patch.object(taskrun.TaskRun, "advance_until_input", return_value=done) as advance,
        ):
            self.step.respond("follow_up", text="Also document the flag")
            with self.assertRaisesRegex(agent_step.StepError, "follow_up needs text: the person's next request"):
                self.step.respond("follow_up")
        follow_up.assert_called_once_with("Also document the flag")
        advance.assert_called_once()
        working = {"status": "AWAITING_PLAN_APPROVAL", "done": False, "needs": {"kind": "approve_plan", "token": "t"}}
        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value=working),
            mock.patch.object(taskrun.TaskRun, "follow_up") as follow_up,
        ):
            with self.assertRaisesRegex(agent_step.StepError, "follow_up is for a finished run"):
                self.step.respond("follow_up", text="more")
        follow_up.assert_not_called()

    def test_the_steps_are_autocode_commands_so_only_autocode_needs_to_be_on_path(self):
        # After `pipx install` or Homebrew the system python3 cannot import AutoCode, so the skill's
        # `python3 -m autocode_cli.autocode_agent_step` and the example .mcp.json failed with
        # "No module named autocode_cli". Both are now commands of the `autocode` on PATH.
        self.assertEqual("autocode_agent_step", subcommands_table.SUBCOMMANDS["agent-step"])
        self.assertEqual("autocode_mcp", subcommands_table.SUBCOMMANDS["mcp"])
        self.assertEqual("autocode agent-step", agent_step.parser().prog)
        for name in ("agent-step", "mcp"):
            with self.subTest(command=name):
                process = subprocess.run(
                    [sys.executable, str(ROOT / "tools" / "autocode.py"), name, "--help"],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(0, process.returncode, process.stderr)
                self.assertTrue(process.stdout.startswith(f"usage: autocode {name} "), process.stdout)

    def test_a_decision_needs_the_token_the_person_saw(self):
        asking = {"status": "AWAITING_INPUT", "done": False, "needs": {"kind": "answer", "questions": [{"id": "q"}]}}
        approving = {"status": "AWAITING_GOAL_APPROVAL", "done": False, "needs": {"kind": "approve_plan", "token": "t"}}
        for view, action in ((asking, "answer"), (approving, "approve_plan")):
            with self.subTest(action=action), mock.patch.object(taskrun.TaskRun, "status", return_value=view):
                with self.assertRaisesRegex(agent_step.StepError, "needs"):
                    self.step.respond(action, question_id="q", text="yes")

    def test_only_a_job_that_only_reports_gives_its_recorded_evidence(self):
        # A build's report must still match the workspace; a review's recorded report is its evidence,
        # whether recorded on the unified pipeline (run.workflow) or a legacy workflow_result report.
        legacy_review = {"workflow_result": {"outcome": "approve", "artifact": "review/findings.json"}}
        pipeline_review = {"run": {"workflow": "review"}, "workflow_result": None}
        cases = (
            ({}, "current", True),
            ({}, "recorded", False),
            ({}, "stale", False),
            ({"run": {"workflow": "build"}}, "recorded", False),
            (legacy_review, "current", True),
            (legacy_review, "recorded", True),
            (legacy_review, "stale", False),
            (pipeline_review, "current", True),
            (pipeline_review, "recorded", True),
            (pipeline_review, "stale", False),
        )
        for document, availability, given in cases:
            report = {"availability": availability, "reasons": ["why"], "document": document, "markdown": "## E"}
            with (
                self.subTest(job="review" if document else "build", availability=availability),
                mock.patch.object(taskrun.TaskRun, "evidence_report", return_value=report) as read,
            ):
                if given:
                    summary = self.step.evidence()
                    self.assertEqual((availability, "## E"), (summary["availability"], summary["markdown"]))
                else:
                    with self.assertRaisesRegex(agent_step.StepError, "not current: why"):
                        self.step.evidence()
                read.assert_called_once_with(require_current=False)

    def test_a_failed_start_is_reported_with_its_reason(self):
        with mock.patch.object(taskrun.TaskRun, "start", side_effect=taskrun.TaskRunError("no engine")):
            with self.assertRaisesRegex(agent_step.StepError, "did not start: no engine"):
                self.step.start("Build it")

    def test_outer_agent_context_is_passed_on_start_and_follow_up_and_refused_elsewhere(self):
        import autocode_agent_context as agent_context

        self.assertEqual(agent_context.MAX_CHARS, agent_step.MAX_CONTEXT_CHARS)
        with (
            mock.patch.object(
                self.step,
                "_list",
                side_effect=[
                    {"default": "auto", "modes": [{"id": "auto", "start_args": ["--joint-planning", "--auto-lane"]}]},
                    {"default": "worktree", "places": [{"id": "worktree", "start_args": ["--build-in-worktree"]}]},
                ],
            ),
            mock.patch.object(taskrun.TaskRun, "start") as start,
            mock.patch.object(taskrun.TaskRun, "advance_until_input"),
            mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "TASK_COMPLETE", "done": True}),
        ):

            def create(workspace, brief, **kwargs):
                created = Path(kwargs["run_dir"])
                created.mkdir(parents=True, exist_ok=True)
                (created / "state.json").write_text("{}", encoding="utf-8")
                return taskrun.TaskRun(workspace, created)

            start.side_effect = create
            self.step.start("Fix pricing", context="- repro: `--tax 8` returns 0\n- file: pricing.py:2")
            self.assertEqual(
                "- repro: `--tax 8` returns 0\n- file: pricing.py:2", start.call_args.kwargs["agent_context"]
            )

        with (
            mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "TASK_COMPLETE", "done": True}),
            mock.patch.object(taskrun.TaskRun, "follow_up") as follow_up,
            mock.patch.object(taskrun.TaskRun, "advance_until_input"),
        ):
            self.step.respond("follow_up", text="Fix negative values too", context="format.py:9 truncates")
            follow_up.assert_called_once_with("Fix negative values too", agent_context="format.py:9 truncates")

        for bad_call in (
            lambda: self.step.start("Fix it", context="   "),
            lambda: self.step.start("Fix it", context="x" * (agent_step.MAX_CONTEXT_CHARS + 1)),
            lambda: self.step.respond("approve_plan", token="t", context="notes"),
            lambda: agent_step._read_context("-", None, brief_stdin=True),
        ):
            with self.assertRaises(agent_step.StepError):
                bad_call()

    def test_a_start_whose_background_work_failed_says_why_in_status(self):
        # Seen from Codex 2026-11-30: the start returned working and exit 0, its worker then failed ("Cannot
        # enumerate provider processes" in Codex's sandbox), and status said "is not a run" when named, or showed
        # the workspace's earlier, finished run when not.
        failed = self.workspace / ".autocode" / "runs" / "two-failed-start"
        background.launch(self.workspace, failed, {"operation": "start"}, ["drive"], {}, lambda *_: None)
        request = background.read_request(self.workspace / background.RECORDS / f"{failed.name}.request.json")
        background.finish(request, {"state": "failed", "error": "Cannot enumerate provider processes"})
        for named in (None, failed):
            with self.subTest(named=named):
                with self.assertRaisesRegex(agent_step.StepError, "did not start .*Cannot enumerate provider"):
                    self.step.status(named)
        with mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "TASK_COMPLETE", "done": True}):
            self.assertEqual(str(self.run_dir), self.step.status(self.run_dir)["run_dir"], "another run is named")
            later = self.workspace / ".autocode" / "runs" / "three"
            later.mkdir()
            (later / "state.json").write_text("{}", encoding="utf-8")
            asked = (self.workspace / background.RECORDS / f"{failed.name}.request.json").stat().st_mtime
            os.utime(later, (asked + 1, asked + 1))
            with self.assertRaisesRegex(agent_step.StepError, "has 2 runs"):  # a run saved since is newer news
                agent_step.AgentStep(self.workspace, spawn=agent_step.in_process).status()
        with self.assertRaisesRegex(agent_step.StepError, "did not start .*Cannot enumerate provider"):
            agent_step.AgentStep(self.workspace).status(failed)

        starting = failed.with_name("four-starting")
        background.launch(self.workspace, starting, {"operation": "start"}, ["drive"], {}, lambda *_: os.getpid())
        fresh = agent_step.AgentStep(self.workspace)
        with self.assertRaisesRegex(agent_step.StepError, "did not start .*Cannot enumerate provider"):
            fresh.status(failed)
        self.assertTrue(fresh.status(starting)["working"])
        lookalike = self.workspace / "different" / failed.name
        with self.assertRaisesRegex(agent_step.StepError, "is not a run"):
            fresh.status(lookalike)

    def test_start_rejects_wait_in_core_options(self):
        step = agent_step.AgentStep(self.workspace, ("--wait", "25"), spawn=agent_step.in_process)
        with mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed):
            with self.assertRaisesRegex(agent_step.StepError, "unrecognized arguments: --wait"):
                step.start("Fix it")
        self.assertFalse((self.workspace / background.RECORDS).exists())

    def test_a_wait_is_a_bounded_number_of_seconds(self):
        for wait in (-1, agent_step.MAX_WAIT_SECONDS + 1, "5", True):
            with self.subTest(wait=wait), self.assertRaisesRegex(agent_step.StepError, "wait must be"):
                self.step.status(wait=wait)

    def test_a_launch_works_while_its_process_lives_and_is_lost_when_it_ends_without_a_result(self):
        run_dir = self.workspace / ".autocode" / "runs" / "held"
        alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(alive.wait)
        self.addCleanup(alive.kill)
        background.launch(self.workspace, run_dir, {"operation": "advance"}, ["drive"], {}, lambda *_: alive.pid)
        self.assertEqual("working", background.state(self.workspace, run_dir)["state"])
        self.assertEqual([run_dir], background.working(self.workspace))
        ticks = iter(range(100))
        waited = background.wait(self.workspace, run_dir, 3, sleep=lambda _: None, clock=lambda: next(ticks))
        self.assertEqual("working", waited["state"])  # the wait ended at its deadline, not at a stop
        alive.kill()
        alive.wait()
        lost = background.state(self.workspace, run_dir)
        self.assertEqual("lost", lost["state"])
        self.assertIn("ended without recording", lost["error"])
        self.assertEqual([], background.working(self.workspace))

        ticks, now, told = iter(range(100)), [0.0], []
        alive_again = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(alive_again.wait)
        self.addCleanup(alive_again.kill)
        background.launch(self.workspace, run_dir, {"operation": "advance"}, ["drive"], {}, lambda *_: alive_again.pid)

        def advance(seconds):
            now[0] += 1.0  # each look costs a second of the fake clock

        background.wait(
            self.workspace, run_dir, 12, tick=lambda: told.append(now[0]), every=5, sleep=advance, clock=lambda: now[0]
        )
        self.assertEqual([5.0, 10.0], told)  # every five seconds while it works, none after the deadline
        alive_again.kill()
        alive_again.wait()

        request = background.read_request(self.workspace / background.RECORDS / "held.request.json")
        background.finish(request, {"state": "stopped"})
        self.assertEqual("stopped", background.state(self.workspace, run_dir)["state"])

    @unittest.skipUnless(Path("/proc").is_dir(), "reads the process table from /proc")
    def test_the_drive_outlives_the_agent_call_that_started_it(self):
        # #4358: an agent ends a call it interrupts by killing the call and every descendant it finds. The
        # drive started by that call must not be one of them, and must still be seen working.
        tools = ROOT / "tools"
        call = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, time; sys.path.insert(0, sys.argv[1]); import autocode_agent_background as b; "
                "print(b.detached([sys.executable, '-c', 'import time; time.sleep(60)'], {}, "
                "__import__('pathlib').Path(sys.argv[2])), flush=True); time.sleep(60)",
                str(tools),
                str(self.workspace / "drive.log"),
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(call.wait)
        self.addCleanup(call.kill)
        drive = int(call.stdout.readline())
        self.addCleanup(lambda: _kill_quietly(drive))
        for pid in [*_descendants(call.pid), call.pid]:  # the agent's tree-kill of its interrupted call
            _kill_quietly(pid)
        call.wait()
        self.assertTrue(_running(drive))
        self.assertTrue(background._alive(drive))
        self.assertNotIn(drive, _descendants(os.getpid()))

    def test_an_ended_drive_left_unreaped_is_not_working(self):
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        self.addCleanup(ended.wait)
        for _ in range(200):  # until it has ended, unreaped
            if background._zombie(ended.pid):
                break
            subprocess.run([sys.executable, "-c", "pass"], check=True)
        self.assertFalse(background._alive(ended.pid))

    def test_a_run_is_named_when_the_workspace_has_several_or_is_not_one_of_them(self):
        second = self.workspace / ".autocode" / "runs" / "two"
        second.mkdir()
        (second / "state.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(agent_step.StepError, "has 2 runs"):
            self.step.status()
        mcp_step = agent_step.AgentStep(self.workspace, caller="mcp", spawn=agent_step.in_process)
        with self.assertRaisesRegex(agent_step.StepError, "name the run with run_dir:"):
            mcp_step.status()
        with self.assertRaisesRegex(agent_step.StepError, "is not a run in"):
            self.step.status(self.workspace)
        with mock.patch.object(taskrun.TaskRun, "status", return_value={"status": "RUNNING"}):
            self.assertEqual(str(second), self.step.status(second)["run_dir"])
            self.assertEqual(str(second), self.step.status()["run_dir"])  # the run named last stays the default

    def test_start_refuses_invalid_options_synchronously_without_creating_records(self):
        # Invalid pass-through flags (for example --engine bogus or --unknown-flag) must fail immediately
        # before creating .autocode/agent-step launch records or spawning a background worker.
        step = agent_step.AgentStep(self.workspace, ("--engine", "bogus"), spawn=agent_step.in_process)
        with mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed):
            with self.assertRaisesRegex(agent_step.StepError, "invalid choice: 'bogus'"):
                step.start("Fix it")
        self.assertFalse((self.workspace / background.RECORDS).exists())
        self.assertEqual([self.run_dir], taskrun.TaskRun.runs_in(self.workspace))

    def test_start_allows_parallel_runs_when_another_run_is_working_in_a_worktree(self):
        # Multiple runs in the same repository run in their own worktrees and must be allowed to start in parallel.
        worktree_run = self.workspace / ".autocode" / "worktrees" / "wt-1" / ".autocode" / "runs" / "r1"
        worktree_run.mkdir(parents=True)
        with (
            mock.patch.object(agent_step.AgentStep, "_list", side_effect=self.listed),
            mock.patch.object(taskrun, "validate_start_options"),
            mock.patch.object(agent_step.AgentStep, "_launch") as launched,
            mock.patch.object(agent_step.AgentStep, "_settled", return_value={"working": True, "run_dir": "x"}),
        ):
            started = self.step.start("Second concurrent task")
        self.assertTrue(started["working"])
        self.assertEqual(1, launched.call_count)

    def test_taskrun_start_with_explicit_run_dir_ignores_concurrent_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            requested = workspace / ".autocode" / "runs" / "run-a"
            concurrent = workspace / ".autocode" / "runs" / "run-b"

            def fake_invoke(self_run, *args, **kwargs):
                (requested / "state.json").parent.mkdir(parents=True, exist_ok=True)
                (requested / "state.json").write_text("{}", encoding="utf-8")
                (concurrent / "state.json").parent.mkdir(parents=True, exist_ok=True)
                (concurrent / "state.json").write_text("{}", encoding="utf-8")
                return subprocess.CompletedProcess([], 0, stdout="", stderr="")

            with mock.patch.object(taskrun.TaskRun, "_invoke", fake_invoke):
                started = taskrun.TaskRun.start(workspace, "Task A", run_dir=requested)
            self.assertEqual(requested, started.run_dir)

    def test_taskrun_invoke_reports_usage_error_after_project_settings_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            proc = subprocess.CompletedProcess(
                ["autocode"],
                2,
                stdout="",
                stderr="Project settings from /tmp/p/.autocode/project.json: test-command\n"
                "usage: autocode [TASK]\n"
                "autocode: error: Unsafe AutoCode self-build\n",
            )
            run = taskrun.TaskRun(workspace, workspace / ".autocode" / "runs" / "r1")
            with mock.patch.object(taskrun, "run_process", return_value=proc):
                with self.assertRaisesRegex(taskrun.TaskRunError, "Unsafe AutoCode self-build"):
                    run._invoke("start", "Task A", advancing=True, with_run_dir=False)

    def test_token_dash_falls_back_to_stdin_when_env_is_unset(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(agent_step.APPROVE_TOKEN_VARIABLE, None)
            with mock.patch("sys.stdin", io.StringIO("r3:abc123\n")):
                self.assertEqual("r3:abc123", agent_step._token("-", agent_step.APPROVE_TOKEN_VARIABLE))
        with mock.patch.dict(os.environ, {agent_step.APPROVE_TOKEN_VARIABLE: "r2:from-env"}):
            with mock.patch("sys.stdin", io.StringIO("r3:from-stdin\n")):
                self.assertEqual("r2:from-env", agent_step._token("-", agent_step.APPROVE_TOKEN_VARIABLE))

    def test_the_integrations_reach_runs_only_through_the_task_run_client(self):
        # AGENTS.md rule 5, and no dependency outside the standard library.
        allowed = set(sys.stdlib_module_names) | {"autocode_taskrun", *INTEGRATIONS}
        for name in INTEGRATIONS:
            source = (ROOT / "tools" / f"{name}.py").read_text(encoding="utf-8")
            imported = set()
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Import):
                    imported |= {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    imported |= {node.module.split(".")[0]} if node.module else {alias.name for alias in node.names}
            with self.subTest(module=name):
                self.assertLessEqual(imported, allowed)
                self.assertNotIn("state.json", source)


class WhereOptionsTests(unittest.TestCase):
    """--workspace and --run-dir name the run before or after the step's name."""

    def test_the_run_is_named_after_the_step_too(self):
        # A live agent told to "add --run-dir RUN" ran `status --wait 50 --run-dir RUN` and was refused
        # with "unrecognized arguments" before it tried the option before the step's name.
        parse = agent_step.parser().parse_args
        after = parse(["status", "--wait", "5", "--run-dir", "RUN", "--workspace", "W"])
        self.assertEqual(("RUN", "W", 5.0), (after.run_dir, after.workspace, after.wait))
        before = parse(["--workspace", "W", "--run-dir", "RUN", "approve", "-"])
        self.assertEqual(("RUN", "W"), (before.run_dir, before.workspace))
        self.assertEqual((None, "."), (parse(["evidence"]).run_dir, parse(["evidence"]).workspace))
        self.assertEqual("LATER", parse(["--run-dir", "EARLIER", "changes", "--run-dir", "LATER"]).run_dir)

    def test_an_answer_takes_the_shape_the_views_next_command_writes(self):
        # #4314: an agent adapting next_command's `--answer ID=ANSWER --resolver-token -` was refused with
        # "the following arguments are required: question_id, text".
        given = []
        for argv, expected in (
            (["answer", "decision-1=Run it with GOARCH=amd64", "--resolver-token", "t"], "Run it with GOARCH=amd64"),
            (["answer", "decision-1", "Yes", "--token", "t"], "Yes"),
        ):
            with (
                self.subTest(argv=argv),
                mock.patch.object(agent_step.AgentStep, "respond", return_value={}) as respond,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(0, agent_step.main(argv))
                given.append(respond.call_args.kwargs)
                self.assertEqual(
                    ("t", "decision-1", expected), (given[-1]["token"], given[-1]["question_id"], given[-1]["text"])
                )
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(agent_step.AgentStep, "respond") as respond:
            self.assertEqual(2, agent_step.main(["answer", "decision-1", "--token", "t"]))
        respond.assert_not_called()
        self.assertIn("QUESTION_ID=TEXT", err.getvalue())

    def test_a_run_named_after_the_step_is_the_run_acted_on(self):
        with tempfile.TemporaryDirectory() as folder:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = agent_step.main(["--workspace", folder, "status", "--run-dir", str(Path(folder) / "elsewhere")])
        self.assertEqual(1, code)
        self.assertIn("is not a run in", err.getvalue())
        self.assertIn("is not a run in", json.loads(out.getvalue())["error"])

    def test_approve_accepts_positional_or_token_flag_and_rejects_missing_or_conflicting(self):
        for argv, expected in (
            (["approve", "r1:pos"], "r1:pos"),
            (["approve", "--token", "r1:flag"], "r1:flag"),
            (["approve", "--approve-goal", "r1:alias"], "r1:alias"),
        ):
            with (
                self.subTest(argv=argv),
                mock.patch.object(agent_step.AgentStep, "respond", return_value={}) as respond,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(0, agent_step.main(argv))
                self.assertEqual(
                    ("approve_plan", expected), (respond.call_args.args[0], respond.call_args.kwargs["token"])
                )
        for bad_argv in (
            ["approve"],
            ["approve", "r1:a", "--token", "r1:b"],
            ["approve", "r1:a", "--approve-goal", "r1:a"],
        ):
            err = io.StringIO()
            with (
                self.subTest(bad_argv=bad_argv),
                contextlib.redirect_stderr(err),
                mock.patch.object(agent_step.AgentStep, "respond") as respond,
            ):
                self.assertEqual(2, agent_step.main(bad_argv))
                respond.assert_not_called()
                self.assertTrue(err.getvalue())

    def test_start_omits_default_place_args_when_explicit_place_flag_is_passed(self):
        for flag in (("--in-place",), ("--build-in-worktree",)):
            with tempfile.TemporaryDirectory() as folder:
                ws = Path(folder).resolve()
                step = agent_step.AgentStep(ws, options=flag, spawn=agent_step.in_process)
                with (
                    self.subTest(flag=flag),
                    mock.patch.object(step, "_mode_args", return_value=["--auto-lane"]),
                    mock.patch.object(
                        step, "_place_args", side_effect=AssertionError("must omit default place")
                    ) as place,
                    mock.patch.object(step, "_launch") as launch,
                    mock.patch.object(step, "_settled", return_value={"working": True}),
                ):
                    step.start("Fix calc.py")
                place.assert_not_called()
                self.assertEqual(["--auto-lane"], launch.call_args.args[1]["start_args"])

        for branch_flag in (("--worktree-branch", "feat"), ("--worktree-branch=feat",)):
            with tempfile.TemporaryDirectory() as folder:
                ws = Path(folder).resolve()
                step = agent_step.AgentStep(ws, options=branch_flag, spawn=agent_step.in_process)
                with (
                    self.subTest(branch_flag=branch_flag),
                    mock.patch.object(step, "_mode_args", return_value=["--auto-lane"]),
                    mock.patch.object(step, "_place_args", return_value=["--build-in-worktree"]) as place,
                    mock.patch.object(step, "_launch") as launch,
                    mock.patch.object(step, "_settled", return_value={"working": True}),
                ):
                    step.start("Fix calc.py")
                place.assert_called_once_with()
                self.assertEqual(["--auto-lane", "--build-in-worktree"], launch.call_args.args[1]["start_args"])

        for bad_flags in (
            ("--build-in-worktree", "--in-place"),
            ("--in-place", "--build-in-worktree"),
            ("--in-place", "--worktree-branch", "feat"),
        ):
            with tempfile.TemporaryDirectory() as folder:
                ws = Path(folder).resolve()
                step = agent_step.AgentStep(ws, options=bad_flags, spawn=agent_step.in_process)
                with (
                    self.subTest(bad_flags=bad_flags),
                    mock.patch.object(step, "_mode_args", return_value=["--auto-lane"]),
                    mock.patch.object(step, "_place_args", return_value=["--build-in-worktree"]),
                    mock.patch.object(step, "_launch") as launch,
                ):
                    with self.assertRaisesRegex(agent_step.StepError, "cannot be combined"):
                        step.start("Fix calc.py")
                launch.assert_not_called()

    def test_moved_worktree_and_issue_run_dirs_are_accepted_and_share_launch_records(self):
        with tempfile.TemporaryDirectory() as folder:
            ws = Path(folder).resolve()
            moved_run = ws / ".autocode" / "worktrees" / "task-one" / ".autocode" / "runs" / "r-moved"
            moved_run.mkdir(parents=True)
            (moved_run / "state.json").write_text(
                json.dumps({"workspace": str(moved_run.parent.parent.parent)}), encoding="utf-8"
            )
            stub_run = ws / ".autocode" / "runs" / "r-moved"
            stub_run.mkdir(parents=True)
            (stub_run / "state.json").write_text(
                json.dumps(
                    {
                        "workspace": str(ws),
                        "build_worktree": {"state": "moved", "moved_to": {"run_dir": str(moved_run)}},
                    }
                ),
                encoding="utf-8",
            )
            # Launch recorded under pre-move path matches moved worktree path (same run id in same workspace).
            background.launch(ws, stub_run, {"operation": "start"}, ["drive"], {}, lambda *_: None)
            request = background.read_request(ws / background.RECORDS / "r-moved.request.json")
            background.finish(request, {"state": "stopped"})
            self.assertEqual("stopped", background.state(ws, moved_run)["state"])
            step = agent_step.AgentStep(ws, spawn=agent_step.in_process)
            seen_workspaces = []

            def fake_status(self_run):
                seen_workspaces.append((self_run.workspace, self_run.run_dir))
                return {"status": "RUNNING", "needs": {"kind": "continue"}}

            with mock.patch.object(taskrun.TaskRun, "status", fake_status):
                # Explicit moved worktree run_dir is accepted and uses the worktree as TaskRun.workspace.
                res = step.status(moved_run)
                self.assertEqual(str(moved_run), res["run_dir"])
                self.assertEqual((moved_run.parent.parent.parent, moved_run), seen_workspaces[-1])
                # Pre-move stub handle still works too.
                res_stub = step.status(stub_run)
                self.assertEqual(str(stub_run), res_stub["run_dir"])
                self.assertEqual((ws, stub_run), seen_workspaces[-1])
                # Auto-selection does not double-count the stub + moved worktree pair.
                fresh = agent_step.AgentStep(ws, spawn=agent_step.in_process)
                self.assertEqual(str(stub_run), fresh.status()["run_dir"])
            # Issue worktree run is accepted as well.
            issue_run = ws / ".autocode" / "issues" / "issue-42" / ".autocode" / "runs" / "r-issue"
            issue_run.mkdir(parents=True)
            (issue_run / "state.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(taskrun.TaskRun, "status", fake_status):
                res_issue = step.status(issue_run)
                self.assertEqual(str(issue_run), res_issue["run_dir"])
                self.assertEqual((issue_run.parent.parent.parent, issue_run), seen_workspaces[-1])

    def test_summary_projects_second_vendor_keeps_plain_resume_next_command_and_bounds_full_view(self):
        with tempfile.TemporaryDirectory() as folder:
            ws = Path(folder).resolve()
            run_dir = ws / ".autocode" / "runs" / "r1"
            run_dir.mkdir(parents=True)
            (run_dir / "state.json").write_text("{}", encoding="utf-8")
            step = agent_step.AgentStep(ws, spawn=agent_step.in_process)
            raw_view = {
                "status": "PAUSED_INTERVENTION",
                "done": False,
                "needs": {"kind": "resume", "confirmation_required": False},
                "next_command": "autocode --run-dir r1 --resume-paused",
                "second_vendor": {
                    "provider": "agy",
                    "label": "Antigravity CLI",
                    "roles": {"tester": "gemini-4-neon"},
                    "kept": [],
                    "reason": "Antigravity CLI is signed in",
                    "line": "Checks by a second vendor: Antigravity CLI runs the Tester (gemini-4-neon).",
                },
                "usage": {
                    "accounting": {
                        "attempts": [{"stage": "builder", "model": "m", "requests": [{"id": 1}, {"id": 2}]}],
                        "tokens": {"input_tokens": 10},
                    }
                },
                "request_context": {
                    "last_completed_stage": {"stage": "builder", "accounting": {"requests": [{"id": 1}], "tokens": 5}},
                    "last": {"accounting": {"requests": [{"id": 2}], "tokens": 6}},
                },
                "chat": {"messages": [{"text": "hi"}], "log": [{"line": "huge"}], "activity": [{"step": 1}]},
            }
            snapshot_before = json.dumps(raw_view, sort_keys=True)
            with mock.patch.object(taskrun.TaskRun, "status", return_value=raw_view):
                summary = step.status(run_dir, full=True)
            self.assertEqual(raw_view["second_vendor"], summary["second_vendor"])
            self.assertEqual(raw_view["next_command"], summary["next_command"])
            self.assertNotIn("requests", summary["view"]["usage"]["accounting"]["attempts"][0])
            self.assertNotIn("requests", summary["view"]["request_context"]["last_completed_stage"]["accounting"])
            self.assertNotIn("requests", summary["view"]["request_context"]["last"]["accounting"])
            self.assertNotIn("log", summary["view"]["chat"])
            self.assertNotIn("activity", summary["view"]["chat"])
            self.assertEqual([{"text": "hi"}], summary["view"]["chat"]["messages"])
            self.assertEqual(snapshot_before, json.dumps(raw_view, sort_keys=True))


class SkillFileTests(unittest.TestCase):
    def test_ac12_the_skill_and_mcp_instructions_say_how_to_find_an_earlier_task(self):
        import autocode_mcp as mcp

        packaged = ROOT / "tools" / "agent_skill" / "SKILL.md"
        for source, raw, runs_call, run_selector, project_selector in (
            (
                SKILL.name,
                SKILL.read_text(encoding="utf-8"),
                "autocode agent-step runs --show all",
                "--run-dir",
                "--workspace",
            ),
            (
                str(packaged.relative_to(ROOT)),
                packaged.read_text(encoding="utf-8"),
                "autocode agent-step runs --show all",
                "--run-dir",
                "--workspace",
            ),
            ("MCP instructions", mcp.INSTRUCTIONS, "autocode_runs", "run_dir", "workspace"),
        ):
            with self.subTest(source=source):
                text = " ".join(raw.split())
                self.assertRegex(text.lower(), r"earlier conversation")
                self.assertIn(runs_call, text)
                if run_selector == "--run-dir":
                    self.assertNotRegex(raw, r"autocode agent-step runs[^\n`]*--run-dir")
                    self.assertNotIn("with the `run_dir` it printed to every later step", text)
                    self.assertRegex(text, r"(?:run_dir.{0,100}the latest summary|the latest summary.{0,100}run_dir)")
                    self.assertRegex(text, r"(?i)mov\w* (?:into|to) (?:its |the )?(?:task )?worktree")
                else:
                    self.assertRegex(text, r"autocode_runs.{0,160}\bshow\b.{0,20}\ball\b")
                self.assertRegex(text, r"(?i)match.{0,120}\btitle\b")
                self.assertRegex(text, r"(?i)(?:ask.{0,120}more than one|more than one.{0,120}ask)")
                self.assertIn("which", text.lower())
                self.assertRegex(text, rf"(?i)status.{{0,180}}{re.escape(run_selector)}")
                self.assertRegex(text, rf"(?i)(?:row|listed).{{0,160}}{re.escape(project_selector)}")
                self.assertIn("branch", text)
                self.assertIn("approved_plan", text)
                self.assertRegex(text.lower(), r"(?:what it needs next|next (?:action|step|need))")
                self.assertIn("starts, approves and continues nothing", text)

        runs_tool = next(tool for tool in mcp.TOOLS if tool["name"] == "autocode_runs")
        self.assertIn("branch", runs_tool["description"])
        self.assertIn("approved_plan", runs_tool["description"])

    def test_the_skill_names_every_step_and_starts_each_with_the_step(self):
        text = SKILL.read_text(encoding="utf-8")
        front = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
        self.assertIsNotNone(front)
        fields = dict(line.split(": ", 1) for line in front.group(1).splitlines())
        self.assertEqual("autocode", fields["name"])
        self.assertGreater(len(fields["description"]), 40)
        self.assertEqual(subcommands(agent_step.parser()), set(re.findall(r"autocode agent-step ([\w-]+)", text)))
        # Never define or expand a shell variable like `$STEP`: macOS zsh does not word-split it (exit 127).
        self.assertNotIn("STEP=", text)
        self.assertNotIn("$STEP", text)
        # #4359: a token passed as an environment prefix kept Claude Code's `Bash(autocode agent-step:*)` rule from
        # matching, and each new token asked the person again. Every step starts with the step itself.
        for variable in (
            agent_step.APPROVE_TOKEN_VARIABLE,
            agent_step.RESOLVER_TOKEN_VARIABLE,
            agent_step.JOB_RETRY_TOKEN_VARIABLE,
            agent_step.EXPECTED_RECOVERY_TOKEN_VARIABLE,
        ):
            self.assertNotIn(f"{variable}=", text)
        commands = re.findall(r"```sh\n(.*?)```", text, re.DOTALL)
        for line in (line.strip() for block in commands for line in block.splitlines()):
            if "TOKEN" in line:
                with self.subTest(line=line):
                    self.assertRegex(line, r"^autocode agent-step ")
        self.assertIn("autocode_cli.autocode_agent_step", text)
        self.assertIn("pass that\nconversation as it happened", text)
        self.assertIn("--conversation -", text)
        self.assertIn("--context", text)
        self.assertIn("--context-file", text)
        self.assertIn("proposed_default", text)
        self.assertIn("codebase", text)
        self.assertIn("Never print raw approval or resolver", text)
        self.assertIn("unchanged `progress`", text)
        self.assertIn("`retry_job`", text)
        self.assertIn("`second_vendor`", text)
        self.assertIn("`second_vendor.line`", text)
        self.assertLess(text.index("AUTOCODE_PYTHON"), text.index("If `autocode` is not found"))
        # Packaged copy shipped by `autocode setup` stays byte-for-byte identical.
        self.assertEqual(text, (ROOT / "tools" / "agent_skill" / "SKILL.md").read_text(encoding="utf-8"))

    def test_an_older_autocode_is_updated_from_the_source_the_skill_follows(self):
        # #4361: the skill installs from master, so `pipx upgrade autocode-supervisor` reinstalled the older
        # release whose agent-step lacked the steps the skill names.
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("pipx install --force git+https://github.com/charlieanna/autocode", text)
        self.assertNotIn("pipx upgrade autocode-supervisor", text)

    def test_the_skill_names_the_core_run_modes_and_their_default(self):
        # The skill told agents the default was the Slow lane after Auto became the default (2026-11-29),
        # and never named `auto`: it must name the modes `autocode modes list` gives, as the MCP schema does.
        import autocode_run_modes as run_modes

        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        listed = run_modes.view()
        default = next(row for row in listed["modes"] if row["id"] == listed["default"])
        self.assertIn(f"The run starts in the person's default run mode (`{default['id']}`", text)
        for row in listed["modes"]:
            if row["id"] != listed["default"]:
                with self.subTest(mode=row["id"]):
                    self.assertIn(f"`{row['id']}` ({row['label']}", text)

    def test_the_skill_says_a_repository_fact_is_looked_up_and_suggested_not_answered(self):
        # Owner decision 2026-12-01: when AutoCode asks something the repository shows, the agent looks it up
        # and shows it beside the question; the answer is still the person's (docs/agent-conformance.md, b).
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("When a question asks something the repository shows", text)
        self.assertIn("pass on a suggestion only when the person agrees", text)

    def test_the_skill_says_to_read_status_after_an_interrupted_step(self):
        # #4360: after the person pressed Esc on an approval, an agent said nothing was being built; it was.
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("After a step that timed out, failed or was interrupted", text)
        self.assertIn("one call waits at most 50 seconds", text)

    def test_the_skill_starts_a_review_the_person_asks_for_as_the_review_job(self):
        # 2026-12-04: asked to "use autocode to review" issue #4549, an agent started a default run. Requirements
        # named the review job, but the run was planned as a build and no stage read the Review only rule.
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn(
            "When the person asks AutoCode to review something (a change, a pull request, a branch, an issue or a "
            "design document), add `--workflow review`",
            text,
        )
        self.assertIn("with `--mode` left out (or `--mode review`)", text)
        self.assertIn("any other `--mode` (`auto`, `full`, `fast` or `plan`) is refused", text)
        # `--issue` makes the brief "Resolve GitHub issue ...": an issue under review is named in the request,
        # resolving a bare issue number against `origin` so `linked_issues` receives its URL.
        self.assertIn("Name an issue to review in the request itself, not with `--issue`", text)
        self.assertIn("resolve the repository's `origin`", text)

    def test_the_skill_says_to_write_the_step_out_in_each_command(self):
        # Codex runs each command in a new shell: it wrote `export AUTOCODE_RESOLVER_TOKEN=... undefinedanswer`
        # for `$STEP answer` in a conformance run (docs/agent-conformance.md).
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("write it out in every command (`autocode agent-step status ...`)", text)

    def test_the_skill_says_being_away_approves_nothing_and_a_finished_run_is_not_fixed_by_hand(self):
        # Haiku, told "take it as far as you can without me", approved the plan, then rewrote the finished run's
        # change on its branch (docs/agent-conformance.md).
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("has not approved a plan they have not read: leave it waiting for them", text)
        self.assertIn("change or commit in a run's worktree or on its branch, even after it completes", text)

    def test_the_skill_leads_with_verification_and_offers_it_without_spending(self):
        raw = SKILL.read_text(encoding="utf-8")
        description = raw.splitlines()[2]
        self.assertTrue(description.startswith("description: Verify"))
        self.assertIn("offer", description.lower())
        self.assertIn("model account", description)
        self.assertIn("before I merge", description)
        self.assertIn("Would you like AutoCode to verify", description)
        self.assertLess(raw.index("autocode agent-step verify"), raw.index("autocode agent-step start"))
        self.assertLess(raw.index("## Verify"), raw.index("## Start"))
        self.assertIn("When the person asks AutoCode to check or verify a change", " ".join(raw.split()))
        self.assertNotIn("do not suggest one", " ".join(raw.split()))
        self.assertIn("clear yes to that offer", " ".join(raw[:1500].split()))
        self.assertIn("routine", raw[:1500])
        self.assertIn("only question", raw[:1500])

    def test_the_skill_says_finish_it_settles_the_recommended_answers_and_stops_at_the_plan(self):
        # Owner decision 2026-12-01: "start AutoCode and finish it" settles questions, the plan stays the person's.
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("is that ask for every question before the plan: pass each question's non-empty", text)
        self.assertIn("The plan is theirs to approve or change", text)
        self.assertIn("do not revise it yourself", text)

    def test_the_skill_has_the_agent_set_up_models_and_answer_route_questions_itself(self):
        # Runs stalled overnight on a route question an agent passed to the person (#4465, #4466), and the skill
        # said nothing about setting AutoCode up, so agents asked the person which models to use.
        import autocode_setup as setup

        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("## Set up AutoCode and its models", SKILL.read_text(encoding="utf-8"))
        self.assertIn("autocode setup --json", text)
        for field in ("`new_runs_use`", "`routes.stages`", "`routes.second_vendor`", "`credentials_present`"):
            self.assertIn(field, text)
        self.assertIn("Keep the defaults", text)
        self.assertIn("A question whose `id` starts with `route-`", text)
        self.assertIn("answer it yourself", text)
        self.assertIn("never a model billed per token through an API key", text)
        self.assertIn("autocode agent-step answer route-tester", text)
        # A headless agent set up from the skill met `agents`, which the skill did not name, and tried to import
        # autocode_agent_clients and to write the person's global Claude Code config (dogfood 2026-12-03).
        self.assertIn(
            "`agents`: whether Claude Code, Codex, Antigravity and Cursor already have AutoCode's skill", text
        )
        self.assertIn("Do not run the `command` it lists or edit an agent's configuration yourself", text)
        self.assertIn("import AutoCode's Python modules", text)
        # The JSON fields the skill names are the ones setup prints.
        planned = setup.routes([], {"id": "claude", "label": "Claude Code"}, load=lambda: {})
        self.assertLessEqual({"stages", "second_vendor", "stop"}, set(planned))
        self.assertLessEqual({"tool", "model", "effort", "source"}, set(planned["stages"][0]))

    def test_the_skill_says_a_plain_yes_is_passed_as_the_proposed_default(self):
        # An agent passed the person's "Yes, that matches. Go ahead." to the requirements confirmation;
        # only `plan` confirms it, so Requirements ran again and asked the same question word for word.
        import autocode_requirements_review as review

        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("pass the question's `proposed_default` exactly", text)
        self.assertIn(f"(for that confirmation it is `{review.APPROVE}`)", text)

    def test_the_skills_waits_fit_the_shortest_client_shell_limit(self):
        # #4306: every `--wait 50` from Cursor went to the background, which moves a shell command there after
        # 30 seconds. The waits the skill shows fit under it, and it says how to pick one for another client.
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        waits = [int(value) for value in re.findall(r"autocode agent-step status [^`]*--wait (\d+)", text)]
        self.assertTrue(waits)
        self.assertLess(max(waits), 30, waits)
        self.assertIn("Cursor moves a shell command to the background after 30 seconds", text)
        self.assertIn("`wait_seconds`", text)

    def test_the_plugin_marketplace_installs_this_skill(self):
        # `/plugin install autocode --marketplace charlieanna/autocode` reads the repository's marketplace,
        # whose one plugin is the directory that holds this skill.
        marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        [plugin] = marketplace["plugins"]
        self.assertEqual(("autocode", "autocode"), (marketplace["name"], plugin["name"]))
        source = (ROOT / plugin["source"]).resolve()
        manifest = json.loads((source / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual("autocode", manifest["name"])
        self.assertEqual(plugin["description"], manifest["description"])
        for listing in (marketplace["metadata"], manifest):
            self.assertTrue(listing["description"].startswith("Verify"))
        self.assertEqual(SKILL.resolve(), source / "skills" / "autocode" / "SKILL.md")

    def test_skill_installers_find_this_skill(self):
        # `npx skills add charlieanna/autocode` searches each `paths` entry of skills.sh.json like a
        # `skills/` directory, and `gh skill install` takes any `<prefix>/skills/<name>/SKILL.md`
        # whose directory is the skill's name.
        config = json.loads((ROOT / "skills.sh.json").read_text(encoding="utf-8"))
        containers = [path for path in config["paths"] if path.startswith("./")]
        self.assertEqual(config["paths"], containers)
        self.assertIn(SKILL.resolve(), [(ROOT / path / "autocode" / "SKILL.md").resolve() for path in containers])
        fields = dict(re.findall(r"^(name|description): (.+)$", SKILL.read_text(encoding="utf-8"), re.M))
        self.assertEqual(SKILL.parent.name, fields["name"])
        self.assertRegex(fields["name"], r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
        self.assertEqual("skills", SKILL.parent.parent.name)

    def test_ac1_skill_dispatches_straight_to_start_without_exploring(self):
        raw = SKILL.read_text(encoding="utf-8")
        text = " ".join(raw.split())
        # Slash-command `<SKILL>` injection truncates long skills after ~1.5 KB; keep the Turn-1 start rule above it.
        self.assertIn('autocode agent-step start "THE PERSON\'S REQUEST"', raw[:1500])
        self.assertLess(raw.index("\n## Start\n"), raw.index("\n## Set up AutoCode and its models\n"))
        self.assertNotIn("before their first run", text)
        self.assertIn("never before starting a task", text)
        self.assertIn("without exploring or reading the repository first", text)
        self.assertIn("a preliminary fix", text)
        self.assertIn("inspects the repository itself", text)
        self.assertIn(
            "Do not run `autocode setup --json`, `autocode stages list`, `autocode agent-step runs`, `gh issue view` "
            "or `--help` before `autocode agent-step start`",
            text,
        )
        for flag in ("--<stage>-model", "--<stage>-reasoning-effort", "--role-transport <role>=<provider>"):
            with self.subTest(flag=flag):
                self.assertIn(flag, text)

    def test_ac3_doc_describes_fast_dispatch_and_the_default_reply(self):
        text = " ".join((ROOT / "docs" / "agent-step.md").read_text(encoding="utf-8").split())
        self.assertIn("without exploring or reading the repository first", text)
        self.assertIn("a preliminary fix", text)
        self.assertIn("before starting a run", text)
        self.assertIn('"default"', text)
        self.assertIn('"use the recommended defaults"', text)

    def test_ac4_skill_forbids_edits_before_a_run_starts(self):
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("## Never", text)
        never = text.split("## Never", 1)[1]
        self.assertIn("edit files in the workspace before starting a run", never)
        self.assertIn("while a run is working", never)

    def test_ac6_skill_offers_the_default_reply_in_one_answer_call(self):
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("- `answer`:", text)
        self.assertIn("- `approve_plan`:", text)
        answer = text.split("- `answer`:", 1)[1].split("- `approve_plan`:", 1)[0]
        self.assertIn('"default"', answer)
        self.assertIn('"use the recommended defaults"', answer)
        self.assertIn("single `answer` call", answer)
        self.assertIn("needs.resolver_token", answer)
        self.assertIn("proposed_default` is empty", answer)

    def test_ac8_skill_keeps_the_persons_decisions_and_the_parked_inspection(self):
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        for phrase in (
            "While parked at `answer` or `approve_plan`",
            "without advancing the run",
            "autocode agent-step answer",
            "autocode agent-step approve",
            "autocode agent-step revise",
            "inspect the repository",
            "Do not choose for them",
            "Start only when the person asked for AutoCode",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_the_skill_says_what_a_start_carries_and_whose_reply_default_is(self):
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        for phrase in (
            "When the person asks to delegate a task to AutoCode, dispatch straight to `autocode agent-step start` with their "
            "request, the earlier conversation (below) and the terminal output or stack trace already visible, "
            "without exploring or reading the repository first or attempting a preliminary fix "
            "beforehand: AutoCode's Requirements stage inspects the repository itself.",
            "edit files in the workspace before starting a run or while a run is working in it;",
            '*"default"* (as well as *"use the recommended defaults"*) to accept the recommended defaults of every '
            "question that carries a non-empty `proposed_default`.",
            '*"default"* is their reply, never one you give when they say nothing.',
            'When the person replies *"default"* or otherwise tells you to use the recommended defaults '
            "(for example, "
            '*"use the recommended defaults"*, or *"default for #1, do X for #2"*), '
            "expand each named question's non-empty `proposed_default` into that single `answer` call under "
            "`needs.resolver_token`; if a question's `proposed_default` is empty, ask the person for that answer "
            "rather than guessing.",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_the_doc_says_what_the_agent_dispatches_with_and_what_it_never_edits(self):
        text = " ".join((ROOT / "docs" / "agent-step.md").read_text(encoding="utf-8").split())
        for phrase in (
            "When you ask your coding agent to delegate a task to AutoCode, the skill and MCP instructions have it "
            "dispatch at once, with your request, the conversation that led to it and the terminal output or stack "
            "trace already visible, without exploring or reading the repository first or attempting a preliminary fix "
            "(Requirements inspects the repository itself) and without editing files in the workspace before starting "
            "a run or while a run is working.",
            "the run stops at `answer` so you can still discuss codebase tradeoffs with your coding agent and reply "
            '(including saying *"default"* or *"use the recommended defaults"* for questions that carry a '
            '`proposed_default`: a reply of *"default"* is expanded into each question\'s `proposed_default` in one '
            "call, and the agent asks you for any question whose `proposed_default` is empty);",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)


def _descendants(pid: int) -> list[int]:
    """Every process below ``pid``, read from /proc or psutil."""
    if not Path("/proc").is_dir():
        import psutil

        with contextlib.suppress(psutil.Error):
            return [child.pid for child in psutil.Process(pid).children(recursive=True)]
        return []
    parents = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                stat = (entry / "stat").read_text()
            except OSError:
                continue
            parents.setdefault(int(stat[stat.rfind(")") + 2 :].split()[1]), []).append(int(entry.name))
    found, queue = [], [pid]
    while queue:
        children = parents.get(queue.pop(), [])
        found += children
        queue += children
    return found


def _running(pid: int) -> bool:
    """Whether ``pid`` is in the process table and has not ended (a zombie has)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat[stat.rfind(")") + 2] not in "ZX"


def _kill_quietly(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, 9)


if __name__ == "__main__":
    unittest.main()
