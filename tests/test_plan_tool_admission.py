"""A plan whose commands the tool boundary refuses goes back to the Planner before approval (#4015).

A live Kilo run approved a plan that ran `uv run pytest`, then paused PAUSED_TOOL_CONTAINMENT at its
first contained stage ("Contained toolchain discovery does not support uv"), and every resume paused
again. The same admission now runs before the plan is shown for approval, for every program the
boundary refuses, not only uv.
"""

import copy
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_completion_result as completion_result
import autocode_goal_lifecycle as lifecycle
import autocode_plan_defects as plan_defects
import autocode_plan_tool_admission as admission
import autocode_regression as regression
import autocode_tool_admission as tool_admission
import autocode_toolchain as toolchain
import autocode_verification_plan as verification_plan
import autopilot
from goal_fixtures import body

ABSENT = "autocode-absent-program-4015"
# Runners the boundary has no rule for: each is refused whether or not this host has it installed.
REFUSED = ("uv run pytest -q tests/", "make test", "bundle exec rspec", "yarn test")


def plan(*commands):
    value = body()
    rows = []
    for number, command in enumerate(commands, 1):
        rows.append(
            {
                "id": f"C{number}",
                "criterion": f"Check {number} holds",
                "verification_method": f"Run `{command}` and confirm it exits 0.",
                "human_review": False,
            }
        )
    value["acceptance_criteria"] = rows
    value["milestones"][0]["acceptance_criteria"] = [row["id"] for row in rows]
    return value


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)], check=False)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        # The contained stages' own interpreter: CI runs the suite without activating its venv.
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        self.environment = {**tool_admission.environment(), "PATH": path}
        patcher = mock.patch.object(tool_admission, "environment", return_value=self.environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def state(self, **settings):
        return {
            "version": 3,
            "task_id": "task-boundary",
            "task": "Add JSON round trip",
            "workspace": str(self.root),
            "status": "RUNNING",
            "next_stage": "draft_plan",
            "settings": {"engine": "opencode", "joint_planning": True, **settings},
            "answers": {},
            "user_events": [],
        }


class RefusalTests(WorkspaceCase):
    def test_each_refused_program_is_named_with_its_criterion_and_an_admitted_one_is_not(self):
        found = admission.refusals(self.root, plan("python3 -m pytest -q", *REFUSED))
        self.assertEqual(["C2", "C3", "C4", "C5"], [ident for ident, _command, _error in found])
        self.assertEqual(list(REFUSED), [command for _ident, command, _error in found])
        for _ident, command, error in found:
            with self.subTest(command=command):
                program = command.split()[0]
                self.assertIn(program, error)
        # The launch's own refusal names what the boundary admits, so the Planner can choose.
        unsupported = [error for _ident, command, error in found if command == "make test"]
        if unsupported and "does not support" in unsupported[0]:
            self.assertIn(", ".join(toolchain.ADMITTED), unsupported[0])

    def test_the_refusal_is_the_launch_s_own_discovery(self):
        with self.assertRaises(toolchain.Unadmitted) as caught:
            toolchain.discover(self.root, [f"{ABSENT} run"], self.environment)
        self.assertEqual((ABSENT, True), (caught.exception.program, caught.exception.missing))


class CommandProgramTests(WorkspaceCase):
    """A live plan ran `PYTHONPATH=src:tests pytest -q tests/`: read by its first word, it named no program,
    so the check admitted it, the contained Tester could not read pytest, and the Resolver asked the person
    for a test environment (#4015)."""

    def test_a_command_s_program_is_read_past_env_and_assignments(self):
        for command, words in (
            ("PYTHONPATH=src:tests pytest -q tests/", ["pytest", "-q", "tests/"]),
            ("env A=1 B=2 python3 -m pytest", ["python3", "-m", "pytest"]),
            ("pytest -q", ["pytest", "-q"]),
        ):
            with self.subTest(command=command):
                self.assertEqual(words, toolchain.program_words(command))
                self.assertEqual([command], verification_plan.commands(f"Run `{command}` and confirm it exits 0."))
        # An assignment of a computed value is still not a plain command, nor is an assignment alone.
        self.assertEqual([], verification_plan.commands("Run `A=$HOME pytest -q`."))
        self.assertEqual([], verification_plan.commands("Run `A=1`."))
        selected = toolchain.discover(self.root, ["PYTHONPATH=src python3 -m pytest -q"], self.environment)
        self.assertTrue(any("python3" in probe for probe in selected["probes"]), selected["probes"])
        found = admission.refusals(self.root, plan("PYTHONPATH=src uv run pytest -q"), self.environment)
        self.assertEqual(["C1"], [ident for ident, _command, _error in found])

    def test_a_program_the_boundary_cannot_qualify_is_refused_before_approval(self):
        # A pytest launcher not paired with its interpreter (Homebrew's /opt/homebrew/bin/pytest) is refused
        # by its own rule, not as an unsupported program: the command alone is refused, so it is the plan's.
        bin_dir = self.root.parent / f"{self.root.name}-bin"
        bin_dir.mkdir()
        self.addCleanup(subprocess.run, ["rm", "-rf", str(bin_dir)], check=False)
        launcher = bin_dir / "pytest"
        launcher.write_text(f"#!{sys.executable}\nimport sys\nfrom pytest import console_main\nconsole_main()\n")
        launcher.chmod(0o755)
        environment = {**self.environment, "PATH": os.pathsep.join([str(bin_dir), self.environment["PATH"]])}
        found = admission.refusals(self.root, plan("python3 -m pytest -q", "PYTHONPATH=src pytest -q"), environment)
        self.assertEqual(["C2"], [ident for ident, _command, _error in found])
        self.assertIn("Cannot qualify the selected pytest console launcher", found[0][2])
        # An approved plan that reaches the boundary with it pauses naming the plan's program, not Kilo.
        with self.assertRaises(toolchain.Unadmitted) as raised:
            toolchain.discover(self.root, ["PYTHONPATH=src pytest -q"], environment)
        self.assertEqual("pytest", raised.exception.program)
        paused = str(tool_admission.failure(raised.exception, kilo_readonly=True))
        self.assertIn("The approved plan runs `pytest`", paused)
        self.assertNotIn("Restore a qualified Kilo", paused)


class InstallTests(WorkspaceCase):
    def corrections(self, current):
        return [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]

    def test_a_plan_running_a_refused_program_goes_back_to_the_planner_before_approval(self):
        for command in REFUSED:
            with self.subTest(command=command):
                current = self.state()
                lifecycle.install_draft(current, plan("python3 -m pytest -q", command), origin="planner_draft")
                self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
                self.assertEqual("none", lifecycle.human.evaluate(current))
                [event] = self.corrections(current)
                self.assertEqual((admission.QUESTION_ID, ["C2"]), (event["question_id"], event["plan_parts"]))
                self.assertIn(f"`{command}`", event["text"])
                self.assertIn(command.split()[0], event["question"]["why"])
                self.assertEqual([], current["goal_contract"]["body"]["open_blocking_questions"])

    def test_a_second_refusal_in_the_same_round_is_the_person_s_test_environment_decision(self):
        current = self.state()
        lifecycle.install_draft(current, plan("uv run pytest -q tests/"), origin="planner_draft")
        lifecycle.install_draft(current, plan("uv run pytest -q tests/"), origin="revise_plan")
        lifecycle.human.evaluate(current)
        self.assertEqual("WAITING_FOR_USER", current["status"])
        [asked] = current["pending_questions"]
        self.assertEqual((admission.QUESTION_ID, "decision"), (asked["id"], asked["kind"]))
        self.assertIn("already asked the Planner", asked["why"])
        self.assertEqual(1, len(self.corrections(current)))

    def test_an_admitted_plan_and_an_uncontained_run_are_not_checked(self):
        cases = {
            "admitted": (self.state(), plan("python3 -m pytest -q")),
            "codex": (self.state(engine="codex"), plan("uv run pytest -q tests/")),
            "accepted uncontained": (self.state(allow_uncontained_tools=True), plan("uv run pytest -q tests/")),
        }
        for name, (current, draft) in cases.items():
            with self.subTest(name):
                lifecycle.install_draft(current, copy.deepcopy(draft), origin="planner_draft")
                self.assertEqual([], self.corrections(current))
                self.assertNotEqual("WAITING_FOR_USER", current["status"])


class ReopenTests(WorkspaceCase):
    """A plan approved before the check (or whose admission changed since) goes back to the Planner (#4015)."""

    def approved(self, command, **settings):
        current = self.state(**settings)
        with mock.patch.object(admission, "defect", return_value=None):  # approved before the check existed
            lifecycle.install_draft(current, plan("python3 -m pytest -q", command), origin="planner_draft")
        current["goal_contract"].update(approval_status="approved", approval_event={"id": "approval-1"})
        current.update(status="RUNNING", phase="EXECUTING", next_stage="builder")
        return current

    def before_launch(self, current):
        # No proof is spent on a launch the boundary would refuse.
        with mock.patch.object(regression, "before_review", side_effect=AssertionError("proof ran")):
            return completion_result.before_review(current, "builder", self.root, self.root / "run")

    def test_an_approved_plan_the_boundary_refuses_returns_to_the_planner_before_any_launch(self):
        current = self.approved("uv run pytest -q tests/")
        self.assertIs(True, self.before_launch(current))
        self.assertEqual(
            ("RUNNING", "DISCOVERING", "draft_plan"), tuple(current[k] for k in ("status", "phase", "next_stage"))
        )
        self.assertEqual(
            ("draft", None), (current["goal_contract"]["approval_status"], current["goal_contract"]["approval_event"])
        )
        [event] = [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]
        self.assertEqual((admission.QUESTION_ID, ["C2"]), (event["question_id"], event["plan_parts"]))
        self.assertIn("`uv run pytest -q tests/`", event["text"])

    def test_an_admitted_or_unapproved_plan_and_a_second_refusal_in_the_round_launch_as_before(self):
        admitted = self.approved("python3 -m pytest tests/")
        unapproved = self.approved("uv run pytest -q tests/")
        unapproved["goal_contract"]["approval_status"] = "draft"
        spent = self.approved("uv run pytest -q tests/")
        spent["user_events"].append(
            {"kind": "technical_decision", "actor": "autocode", "settled_as": plan_defects.KIND}
        )
        for name, current in (("admitted", admitted), ("unapproved", unapproved), ("spent", spent)):
            with self.subTest(name):
                before = copy.deepcopy(current)
                self.assertIs(False, admission.reopen(current))
                self.assertEqual(before, current)


class FirstDraftTests(WorkspaceCase):
    """A first draft AutoCode sends back to the Planner has no planning cycle to record it in.

    A live Kilo run paused PAUSED_REPEATED_FAILURE: the Planner's first draft ran `.venv/bin/python` in a task
    worktree that has no venv, install_draft settled the refusal itself and sent the Planner back, and
    apply_planning then read ``state["planning"]``, which no cycle had created yet. Every repair of the
    report failed with ``KeyError: 'planning'``, and the person was left to resolve AutoCode's own machinery.
    """

    def apply(self, current, *commands):
        value = {
            "contract": plan(*commands),
            "summary": "plan",
            "code_refs": [],
            "alternatives": [],
            "uncertainties": [],
            "contract_changes": [],
            "requirement_trace": [],
        }
        autopilot.apply_planning(current, "draft_plan", value, {"output": "draft.json"})

    def state(self, **settings):
        current = super().state(**settings)
        current["settings"].setdefault("roles", {})["plan_reviewer"] = {"model": "plan"}
        return current

    def test_a_first_draft_the_boundary_refuses_goes_back_to_the_planner_and_the_next_draft_is_planned(self):
        current = self.state()
        self.assertNotIn("planning", current)
        self.apply(current, "uv run pytest -q tests/")
        self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
        self.assertNotIn("planning", current)
        self.assertEqual("plan", current["discovery_summary"])
        [event] = [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]
        self.assertEqual(admission.QUESTION_ID, event["question_id"])
        self.assertEqual("none", lifecycle.human.evaluate(current))
        self.apply(current, "python3 -m pytest -q")
        self.assertEqual("review_plan", current["next_stage"])
        self.assertIn("planning", current)
        self.assertEqual(1, len([e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]))

    def test_an_admitted_first_draft_starts_its_cycle_as_before(self):
        current = self.state()
        self.apply(current, "python3 -m pytest -q")
        self.assertEqual("review_plan", current["next_stage"])
        self.assertIn("draft_plan", current["planning"]["reports"])


class WorktreeEnvironmentTests(WorkspaceCase):
    """A linked task worktree has no ignored `.venv`: the Planner is told where the project's own is.

    The same live run's plan ran `.venv/bin/python -m pytest`, which the regression proof runs from the main
    checkout's environment but the contained stages cannot find in the worktree. The correction named only
    "a program the boundary admits", so the Planner had no program to choose and the person would be asked.
    """

    def worktree(self):
        root = self.root.resolve()
        git = ["git", "-C", str(root), "-c", "user.email=a@b", "-c", "user.name=n"]
        (root / "README.md").write_text("x\n")
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "init"], check=True)
        tree = root.parent / (root.name + "-tree")
        subprocess.run([*git, "worktree", "add", "-q", str(tree), "-b", "task"], check=True)
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tree)], check=False)
        python = root / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        return tree, python

    def test_the_correction_names_the_main_checkout_s_program_and_the_boundary_admits_it(self):
        tree, python = self.worktree()
        custom = self.root.resolve() / ".local-env" / "bin" / "python"
        custom.parent.mkdir(parents=True)
        custom.symlink_to(sys.executable)
        command = ".local-env/bin/python -m pytest -q"
        self.assertEqual([("C1", command)], [(i, c) for i, c, _ in admission.refusals(tree, plan(command))])
        current = self.state()
        current["workspace"] = str(tree)
        lifecycle.install_draft(current, plan(command), origin="planner_draft")
        [event] = [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]
        self.assertIn(f"`{custom}`", event["text"])
        self.assertIn("`.local-env/bin/python` is not in this task's worktree", event["text"])
        self.assertEqual([], admission.refusals(tree, plan(f"{custom} -m pytest -q")))
        # #4488: standard project venv commands (.venv/bin/python and bare python3) resolve deterministically
        # at draft install without bouncing back to the Planner or asking the person.
        current_venv = self.state()
        current_venv["workspace"] = str(tree)
        draft = plan(".venv/bin/python -m pytest -q", "PYTHONPATH=src python3 -m unittest tests.test_x")
        draft["initial_task"] = {
            "objective": "Implement",
            "affected_paths": ["README.md"],
            "kind": "implement",
            "milestone_id": "M1",
            "requirements": ["x"],
            "acceptance_criteria": ["C1"],
            "validation_plan": ["Run `python3 -m unittest tests.test_x`."],
        }
        lifecycle.install_draft(current_venv, draft, origin="planner_draft")
        self.assertEqual([], [e for e in current_venv["user_events"] if e.get("settled_as") == plan_defects.KIND])
        [settled] = [e for e in current_venv["user_events"] if e.get("settled_as") == "project_interpreter"]
        self.assertEqual(str(python), settled["interpreter"])
        criteria = current_venv["goal_contract"]["body"]["acceptance_criteria"]
        self.assertIn(f"`{python} -m pytest -q`", criteria[0]["verification_method"])
        self.assertIn(f"`PYTHONPATH=src {python} -m unittest tests.test_x`", criteria[1]["verification_method"])
        self.assertIn(
            f"`{python} -m unittest tests.test_x`",
            current_venv["goal_contract"]["body"]["initial_task"]["validation_plan"][0],
        )

    def test_a_program_the_main_checkout_does_not_have_is_not_named(self):
        tree, _python = self.worktree()
        current = self.state()
        current["workspace"] = str(tree)
        lifecycle.install_draft(current, plan("uv run pytest -q tests/"), origin="planner_draft")
        [event] = [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]
        self.assertNotIn("not in this task's worktree", event["text"])


class UncontainedWorktreeTests(WorkspaceCase):
    """#4424: every engine runs the plan's commands in the run's workspace, contained or not.

    A Claude Code run in a fresh task worktree approved `.venv/bin/python -m pytest`, which the person's folder has
    and the worktree does not; every stage then failed and the pause said the program was not installed on this host.
    """

    worktree = WorktreeEnvironmentTests.worktree

    def test_a_relative_program_missing_from_the_worktree_goes_back_to_the_planner_on_any_engine(self):
        tree, python = self.worktree()
        custom = self.root.resolve() / ".local-env" / "bin" / "python"
        custom.parent.mkdir(parents=True)
        custom.symlink_to(sys.executable)
        command = ".local-env/bin/python -m pytest -q"
        for engine in ("codex", "opencode"):
            with self.subTest(engine):
                current = self.state(engine=engine, allow_uncontained_tools=True)
                current["workspace"] = str(tree)
                lifecycle.install_draft(current, plan("python3 -m pytest -q", command), origin="planner_draft")
                [event] = [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]
                self.assertIn("C2", event["text"])
                self.assertNotIn("C1", event["text"])
                self.assertIn("not in this run's workspace", event["text"])
                self.assertIn(f"`{custom}`", event["text"])
                self.assertIn(
                    f"`{python} -m pytest -q`",
                    current["goal_contract"]["body"]["acceptance_criteria"][0]["verification_method"],
                )

    def test_a_program_the_worktree_has_or_an_absolute_or_bare_program_is_not_questioned(self):
        tree, python = self.worktree()
        (tree / "scripts").mkdir()
        script = tree / "scripts" / "check.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        # A program the plan adds is in neither checkout before the Builder: never questioned.
        new = "./scripts/new-check.sh --all"
        for command in ("./scripts/check.sh", f"{python} -m pytest -q", "python3 -m pytest -q", new):
            with self.subTest(command):
                self.assertEqual([], admission.missing_programs(tree, plan(command)))
                current = self.state(engine="codex")
                current["workspace"] = str(tree)
                lifecycle.install_draft(current, plan(command), origin="planner_draft")
                self.assertEqual([], [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND])


class PauseTextTests(unittest.TestCase):
    def test_the_pause_names_the_plan_s_program_not_kilo(self):
        unsupported = toolchain.Unadmitted("Contained toolchain discovery does not support uv", "uv")
        paused = tool_admission.failure(unsupported, kilo_readonly=True)
        self.assertEqual("PAUSED_TOOL_CONTAINMENT", paused.status)
        self.assertIn("The approved plan runs `uv`", str(paused))
        self.assertIn("resuming this plan pauses here again", str(paused))
        self.assertNotIn("Restore a qualified Kilo", str(paused))
        missing = toolchain.Unadmitted("Approved tool is unavailable before launch: tox", "tox", missing=True)
        self.assertIn("not installed on this host; install it and resume", str(tool_admission.failure(missing)))

    def test_a_relative_program_missing_from_the_worktree_is_not_blamed_on_the_host(self):
        # #4424: `.venv/bin/python` exists in the person's folder; the run's fresh worktree has no ignored files.
        missing = toolchain.Unadmitted(
            "Approved tool is unavailable before launch: .venv/bin/python", ".venv/bin/python", missing=True
        )
        text = str(tool_admission.failure(missing))
        self.assertIn("not in this run's workspace", text)
        self.assertNotIn("not installed on this host", text)


if __name__ == "__main__":
    unittest.main()
