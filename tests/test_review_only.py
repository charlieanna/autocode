"""Review only (owner decision 2026-11-27): a run that reviews a change and changes nothing but its findings."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_builder_writes as builder_writes
import autocode_chat_history as chat_history
import autocode_report_check as report_check
import autocode_review_only as review_only
import autocode_run_modes as run_modes
import autocode_run_view as run_view
import autocode_taskrun as taskrun
import autocode_util as util
import autocode_worktree_choice as worktree_choice
from autocode_stray_writes import StrayWrites

from scenarios.harness import catalog
from tests.test_agent_step import review_workspace

BRIEF = "Review the uncommitted change in this workspace (git diff HEAD) before I merge it."


def args(**given):
    return argparse.Namespace(**{"review_only": True, "workflow": None, "plan_only": None, "run_dir": None, **given})


class NewRunTests(unittest.TestCase):
    def test_review_only_is_the_review_job_and_refuses_what_cannot_hold(self):
        self.assertTrue(review_only.new_run_setting(args(), joint=True))
        self.assertFalse(review_only.new_run_setting(args(review_only=None), joint=True))
        self.assertEqual("review", review_only.workflow(args(), {}))
        self.assertIsNone(review_only.workflow(args(review_only=None), {}))
        self.assertEqual("build", review_only.workflow(args(workflow="build"), {}), "a typed --workflow stays exact")
        for refused, joint in (
            (args(), False),
            (args(workflow="build"), True),
            (args(plan_only=True), True),
            (args(skip_to_build=True), True),
            (args(fast_lane=True), True),
            (args(review_routing="combined"), True),
        ):
            with self.subTest(refused=refused, joint=joint), self.assertRaises(ValueError):
                review_only.new_run_setting(refused, joint)

    def test_a_saved_run_keeps_its_choice(self):
        self.assertTrue(review_only.resume_refused({}, args()))
        self.assertTrue(review_only.resume_refused({"review_only": True}, args(review_only=False)))
        self.assertFalse(review_only.resume_refused({"review_only": True}, args()))
        self.assertFalse(review_only.resume_refused({}, args(review_only=None)))


class WriteGuardTests(unittest.TestCase):
    """A Builder attempt that changes a file outside review/ is put back and sent again, then rejected."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="review-only-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.workspace = self.root / "project"
        self.workspace.mkdir()
        (self.workspace / "app.py").write_text("print('original')\n")
        git = ["git", "-C", str(self.workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
        self.state = {"settings": {"review_only": True}, "goal_contract": {"hash": "plan-1"}}

    def attempt(self, number):
        before = util.snapshot(self.workspace)
        (self.workspace / "app.py").write_text(f"print('edited {number}')\n")
        (self.workspace / "review").mkdir(exist_ok=True)
        (self.workspace / "review" / "findings.json").write_text('{"verdict": "approve", "findings": []}')
        after = util.snapshot(self.workspace)
        refs = {}
        for name, snapshot in (("before", before), ("after", after)):
            path = self.root / f"{name}-{number}.json"
            path.write_text(json.dumps(snapshot))
            refs[f"{name}_ref"] = str(path)
        return {"changed_files": util.changed_paths(before, after), **refs}

    def test_the_runner_puts_other_files_back_twice_then_rejects_the_attempt(self):
        for number in (1, 2):
            self.assertTrue(review_only.check_writes(self.state, self.attempt(number), self.workspace))
            self.assertEqual("print('original')\n", (self.workspace / "app.py").read_text())
            self.assertTrue((self.workspace / "review" / "findings.json").is_file(), "the findings are kept")
            self.assertEqual("builder", self.state["next_stage"])
            self.assertIn("app.py", review_only.builder_note(self.state))
        with self.assertRaises(StrayWrites) as raised:
            review_only.check_writes(self.state, self.attempt(3), self.workspace)
        self.assertIn("app.py", str(raised.exception))
        self.assertEqual("print('original')\n", (self.workspace / "app.py").read_text())

    def test_an_uncommitted_change_under_review_is_put_back_as_the_review_found_it(self):
        (self.workspace / "app.py").write_text("print('the change under review')\n")
        (self.workspace / "new.py").write_text("added by the change\n")
        review_only.capture_start(self.state, self.workspace, builder=True)
        review_only.capture_start(
            self.state, self.workspace, builder=True
        )  # once: a second Builder prompt keeps the first start
        self.assertTrue(self.state["review_only"]["start"])
        record = self.attempt(1)
        (self.workspace / "new.py").unlink()
        (self.workspace / "stray.txt").write_text("written by the Builder\n")
        record["changed_files"] = [*record["changed_files"], "new.py", "stray.txt"]
        self.assertTrue(review_only.check_writes(self.state, record, self.workspace))
        self.assertEqual("print('the change under review')\n", (self.workspace / "app.py").read_text())
        self.assertEqual("added by the change\n", (self.workspace / "new.py").read_text())
        self.assertFalse((self.workspace / "stray.txt").exists())
        self.assertTrue((self.workspace / "review" / "findings.json").is_file())

    def test_a_follow_up_turn_refreshes_the_snapshot_and_keeps_it_fixed_across_retries(self):
        (self.workspace / "app.py").write_text("print('turn 0 under review')\n")
        review_only.capture_start(self.state, self.workspace, builder=True)
        turn0_commit = self.state["review_only"]["start"]

        # Between turns the person edits app.py and adds a new uncommitted file, then sends a follow-up.
        (self.workspace / "app.py").write_text("print('turn 1 user edit')\n")
        (self.workspace / "added_by_user.py").write_text("user_helper = 1\n")
        turn1_before = util.snapshot(self.workspace)
        turn1_ref = self.root / "turn1-before.json"
        turn1_ref.write_text(json.dumps(turn1_before))
        self.state["stages"] = [{"before_ref": str(turn1_ref)}, {"before_ref": str(turn1_ref)}]
        self.state["turns"] = [{"stage_index": 1}]
        self.state["goal_contract"] = {"hash": "plan-2"}

        # First Builder launch in Turn 1 refreshes the snapshot; a retry within Turn 1 keeps it fixed.
        review_only.capture_start(self.state, self.workspace, builder=True)
        turn1_commit = self.state["review_only"]["start"]
        self.assertNotEqual(turn0_commit, turn1_commit)

        # Builder attempt 1 strays onto app.py, deletes added_by_user.py, and writes stray.txt.
        record1 = self.attempt(1)
        (self.workspace / "added_by_user.py").unlink()
        (self.workspace / "stray.txt").write_text("builder stray\n")
        record1["changed_files"] = [*record1["changed_files"], "added_by_user.py", "stray.txt"]
        self.assertTrue(review_only.check_writes(self.state, record1, self.workspace))
        self.assertEqual("print('turn 1 user edit')\n", (self.workspace / "app.py").read_text())
        self.assertEqual("user_helper = 1\n", (self.workspace / "added_by_user.py").read_text())
        self.assertFalse((self.workspace / "stray.txt").exists())

        # Builder attempt 2 within Turn 1 calls capture_start again: the Turn 1 snapshot stays fixed.
        (self.workspace / "app.py").write_text("print('corrupted before retry')\n")
        review_only.capture_start(self.state, self.workspace, builder=True)
        self.assertEqual(turn1_commit, self.state["review_only"]["start"])
        record2 = self.attempt(2)
        self.assertTrue(review_only.check_writes(self.state, record2, self.workspace))
        self.assertEqual("print('turn 1 user edit')\n", (self.workspace / "app.py").read_text())
        self.assertTrue(review_only.ready(self.state, util.snapshot(self.workspace)))

    def test_a_new_turn_whose_snapshot_fails_falls_back_instead_of_restoring_turn_zero(self):
        (self.workspace / "clean.py").write_text("clean = True\n")
        git = ["git", "-C", str(self.workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run([*git, "add", "clean.py"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "add clean"], check=True)
        (self.workspace / "app.py").write_text("print('turn 0')\n")
        review_only.capture_start(self.state, self.workspace, builder=True)
        (self.workspace / "app.py").write_text("print('turn 1 user edit')\n")
        # Add a nested git repository so capture_tree cannot snapshot Turn 1 as a single tree.
        nested = self.workspace / "subrepo"
        nested.mkdir()
        (nested / "sub.txt").write_text("sub\n")
        nested_git = ["git", "-C", str(nested), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "init", "-q", str(nested)], check=True)
        subprocess.run([*nested_git, "add", "."], check=True)
        subprocess.run([*nested_git, "commit", "-q", "-m", "nested"], check=True)

        self.state["turns"] = [{"stage_index": 1}]
        self.state["goal_contract"] = {"hash": "plan-2"}
        review_only.capture_start(self.state, self.workspace, builder=True)
        self.assertNotIn("start", self.state["review_only"])
        self.assertTrue(self.state["review_only"].get("start_error"))

        # A clean file changed by the Builder is restored via stray_writes, while Turn 1's dirty app.py stays untouched.
        before = util.snapshot(self.workspace)
        (self.workspace / "clean.py").write_text("clean = False\n")
        after = util.snapshot(self.workspace)
        before_ref, after_ref = self.root / "b.json", self.root / "a.json"
        before_ref.write_text(json.dumps(before))
        after_ref.write_text(json.dumps(after))
        record = {"changed_files": ["clean.py"], "before_ref": str(before_ref), "after_ref": str(after_ref)}
        self.assertTrue(review_only.check_writes(self.state, record, self.workspace))
        self.assertEqual("clean = True\n", (self.workspace / "clean.py").read_text())
        self.assertEqual("print('turn 1 user edit')\n", (self.workspace / "app.py").read_text())

        # And if the Builder touches dirty app.py, it raises StrayWrites rather than restoring Turn 0's bytes.
        with self.assertRaises(StrayWrites):
            review_only.check_writes(self.state, self.attempt(1), self.workspace)
        self.assertNotEqual("print('turn 0')\n", (self.workspace / "app.py").read_text())

    def test_an_attempt_that_keeps_to_review_passes_and_other_runs_are_untouched(self):
        record = {"changed_files": ["review/findings.json", ".autocode/scratch/x"]}
        self.assertFalse(review_only.check_writes(self.state, record, self.workspace))
        self.assertFalse(review_only.check_writes({"settings": {}}, self.attempt(1), self.workspace))
        self.assertEqual("print('edited 1')\n", (self.workspace / "app.py").read_text(), "only Review only guards")

    def stage(self, kind):
        """A stage of the turn as the runner records one: its before-snapshot, after the review's start is taken."""
        review_only.capture_start(self.state, self.workspace, builder=kind == "builder")
        ref = self.root / f"stage-{len(self.state.setdefault('stages', []))}.json"
        ref.write_text(json.dumps(util.snapshot(self.workspace)))
        self.state["stages"].append({"stage": kind, "before_ref": str(ref)})

    def test_an_edit_the_person_makes_before_the_builder_is_the_change_under_review(self):
        # Seen 2026-11-30: Claude Code fixed what AutoCode's planner found in its change while the plan waited for
        # approval. The review approved the fix, then completion was refused because "this one changed
        # expenses/cli.py", with rework to put the person's own fix back.
        (self.workspace / "app.py").write_text("print('the change under review')\n")
        self.stage("requirements_gather")
        self.stage("draft_plan")
        (self.workspace / "app.py").write_text("print('fixed while the plan waited')\n")  # the person's edit
        self.stage("review_plan")
        self.stage("builder")
        (self.workspace / "review").mkdir()
        (self.workspace / "review" / "findings.json").write_text("{}")
        self.assertTrue(review_only.ready(self.state, util.snapshot(self.workspace)))
        self.assertEqual("", review_only.rejection(self.state, util.snapshot(self.workspace)))

        # From the Builder on the start is fixed: a later stage keeps it, and a write after it is still refused.
        start = self.state["review_only"]["start"]
        (self.workspace / "app.py").write_text("print('written after the Builder started')\n")
        self.stage("tester")
        self.assertEqual(start, self.state["review_only"]["start"])
        self.assertIn("app.py", review_only.rejection(self.state, util.snapshot(self.workspace)))
        self.assertEqual(["app.py"], review_only.restore_from_start(self.state, self.workspace, ["app.py"])[0])
        self.assertEqual("print('fixed while the plan waited')\n", (self.workspace / "app.py").read_text())

    def test_completion_is_refused_while_the_turn_changed_a_file_outside_review(self):
        before = util.snapshot(self.workspace)
        ref = self.root / "start.json"
        ref.write_text(json.dumps(before))
        state = {**self.state, "stages": [{"before_ref": str(ref)}]}
        (self.workspace / "review").mkdir()
        (self.workspace / "review" / "findings.json").write_text("{}")
        self.assertTrue(review_only.ready(state, util.snapshot(self.workspace)))
        (self.workspace / "app.py").write_text("changed\n")
        current = util.snapshot(self.workspace)
        self.assertFalse(review_only.ready(state, current))
        self.assertIn("app.py", review_only.rejection(state, current))
        self.assertTrue(review_only.ready({"settings": {}, "stages": state["stages"]}, current))

    def test_explicit_review_only_on_a_design_proposal_keeps_review_workflow_and_write_guard(self):
        import autocode_requirements_report as requirements_report
        import autocode_workflows as workflows
        from units import autoplanner

        design_doc = self.workspace / "docs" / "design" / "proposal.md"
        design_doc.parent.mkdir(parents=True)
        design_doc.write_text("# Proposed architecture\n", encoding="utf-8")
        git = ["git", "-C", str(self.workspace), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "add design doc"], check=True)

        brief = (
            "Review the design in docs/design/proposal.md. Challenge the design on correctness and failure modes. "
            "Do not write code and do not edit the design."
        )
        state = {
            "version": 3,
            "task": brief,
            "workspace": str(self.workspace),
            "status": "RUNNING",
            "stages": [],
            "goal_contract": {"hash": "plan-design-ro"},
            "settings": {
                "joint_planning": True,
                "review_only": True,
                "roles": {"requirements": {"model": "r"}, "planner": {"model": "g"}, "plan_reviewer": {"model": "p"}},
            },
        }
        workflows.begin_requirements(state)
        workflows.pin(state, review_only.workflow(args(), state))
        self.assertEqual(("review", "user"), (workflows.kind(state), state["workflow"]["source"]))

        # Even if Requirements reports job="design" or "review", explicit --review-only stays pinned to "review".
        schema = autoplanner.schema_for(state, "requirements_gather")
        for model_job in ("design", "review"):
            with self.subTest(model_job=model_job):
                record = {"stage": "requirements_gather"}
                normalized = requirements_report.normalize(
                    {"job": model_job, "intended_outcome": "Review design proposal"}, state, schema, record
                )
                self.assertEqual("review", normalized["job"])
                self.assertEqual("review", workflows.kind(state))

        # Write guard still allows only review/ (review/findings.json) and reverts edits to the design doc.
        review_only.capture_start(state, self.workspace, builder=True)
        before = util.snapshot(self.workspace)
        design_doc.write_text("# Edited by builder\n", encoding="utf-8")
        (self.workspace / "review").mkdir(exist_ok=True)
        (self.workspace / review_only.REPORT).write_text('{"verdict": "approve", "findings": []}', encoding="utf-8")
        after = util.snapshot(self.workspace)
        record = {"changed_files": util.changed_paths(before, after)}
        self.assertTrue(review_only.check_writes(state, record, self.workspace))
        self.assertEqual("# Proposed architecture\n", design_doc.read_text(encoding="utf-8"))
        self.assertTrue((self.workspace / review_only.REPORT).is_file())


class TaskKindGuardTests(unittest.TestCase):
    """#4416: a review-only or non-building run never inherits a bugfix fail-first regression gate."""

    def test_review_only_and_non_build_workflows_never_require_bugfix_regression(self):
        import autocode_fail_first as fail_first
        import autocode_goal_lifecycle as lifecycle
        import autocode_goals as goals
        import autocode_regression as regression
        import autocode_requirements_report as requirements_report
        import autocode_test_cases as test_cases
        import autocode_workflows as workflows

        for label, extra in (
            ("review_only", {"settings": {"review_only": True}}),
            ("review workflow", {"workflow": {"kind": "review"}}),
            ("design workflow", {"workflow": {"kind": "design"}}),
            ("discuss workflow", {"workflow": {"kind": "discuss"}}),
        ):
            with self.subTest(label):
                state = {
                    "status": "AWAITING_GOAL_APPROVAL",
                    **extra,
                    "goal_contract": {
                        "revision": 1,
                        "hash": "h1",
                        "approval_status": "approved",
                        "body": {
                            "task_kind": "bugfix",
                            "intended_user": "maintainers",
                            "intended_outcome": "Review the bug fix diff",
                            "milestones": [
                                {
                                    "id": "M1",
                                    "objective": "Survey",
                                    "acceptance_criteria": ["AC1"],
                                    "affected_paths": ["review/findings.json"],
                                    "depends_on": [],
                                },
                                {
                                    "id": "M2",
                                    "objective": "Findings",
                                    "acceptance_criteria": ["AC1"],
                                    "affected_paths": ["review/findings.json"],
                                    "depends_on": ["M1"],
                                },
                            ],
                            "acceptance_criteria": [
                                {
                                    "id": "AC1",
                                    "criterion": "Write review/findings.json",
                                    "verification_method": "inspect: review/findings.json exists",
                                    "human_review": False,
                                    "milestone_id": "M1",
                                }
                            ],
                        },
                    },
                }
                self.assertEqual("build", workflows.effective_task_kind(state, "bugfix"))
                self.assertEqual("build", goals.task_kind(state))
                self.assertFalse(test_cases.bugfix(state))
                self.assertFalse(regression.required(state))
                self.assertEqual([], fail_first.unprovable(state, state["goal_contract"]["body"]))

                record = {"stage": "draft_plan"}
                normalized = requirements_report.normalize(
                    {"task_kind": "bugfix", "contract": {"task_kind": "bugfix"}}, state, {}, record
                )
                self.assertEqual("build", normalized["task_kind"])
                self.assertEqual("build", normalized["contract"]["task_kind"])

                rendered = lifecycle.render(state)
                self.assertNotIn("Job type: bug fix.", rendered)
                self.assertIn("(not a bug fix)", rendered)

        # An actual build/bugfix run keeps task_kind == "bugfix".
        build_state = {
            "settings": {"review_only": False},
            "workflow": {"kind": "bugfix"},
            "goal_contract": {"body": {"task_kind": "bugfix"}},
        }
        self.assertEqual("bugfix", goals.task_kind(build_state))
        self.assertTrue(test_cases.bugfix(build_state))
        self.assertTrue(regression.required(build_state))

    def test_non_build_workflows_with_named_test_or_guard_criteria_do_not_owe_code_regression_proof(self):
        import shutil
        import subprocess
        import sys

        import autocode_approval_view as approval_view
        import autocode_command_guards as command_guards
        import autocode_goal_lifecycle as lifecycle
        import autocode_native_test_names as native_test_names
        import autocode_plan_base_guards as plan_base_guards
        import autocode_plan_test_suite as plan_test_suite
        import autocode_planning_faults as planning_faults
        import autocode_regression as regression
        import autocode_test_cases as test_cases

        from tests.test_verify import Project

        plan_base_guards.clear()
        self.addCleanup(plan_base_guards.clear)

        py_project = Project(
            {
                "calc.py": "def sub(a, b):\n    return a + b\n",
                "tests/__init__.py": "",
                "tests/test_calc.py": (
                    "import unittest\n"
                    "from calc import sub\n"
                    "class CalcTest(unittest.TestCase):\n"
                    "    def test_sub(self):\n"
                    "        self.assertEqual(2, sub(3, 1))\n"
                ),
            }
        )
        self.addCleanup(py_project.close)
        py_base = subprocess.run(
            ["git", "-C", str(py_project.root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()

        prereq_project = Project(
            {
                "pyproject.toml": "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
                "app.py": "def val():\n    return 1\n",
                "tests/test_app.py": (
                    "import fake_missing_dep_nonbuild\nfrom app import val\ndef test_val():\n    assert val() == 1\n"
                ),
            }
        )
        self.addCleanup(prereq_project.close)
        prereq_base = subprocess.run(
            ["git", "-C", str(prereq_project.root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()

        go_project = Project(
            {
                "go.mod": "module product\n\ngo 1.21\n",
                "product.go": "package product\n\nfunc Fixed() int { return 0 }\n",
                "existing_test.go": 'package product\n\nimport "testing"\n\nfunc TestExisting(t *testing.T) {}\n',
            }
        )
        self.addCleanup(go_project.close)

        poly_project = Project(
            {
                "package.json": '{"name": "site", "scripts": {"test": "node --test frontend/routing.test.mjs"}}\n',
                "frontend/routing.mjs": "export const route = () => '/';\n",
                "frontend/routing.test.mjs": "import test from 'node:test';\ntest('routes', () => {});\n",
                "backend/app/grader.rb": "class Grader\nend\n",
            }
        )
        self.addCleanup(poly_project.close)

        body = {
            "task_kind": "build",
            "intended_user": "maintainers",
            "intended_outcome": "Review pr-197.patch and deliver failing evidence tests under review/",
            "milestones": [
                {
                    "id": "M1",
                    "objective": "Review patch",
                    "acceptance_criteria": ["AC1", "AC2", "AC3"],
                    "affected_paths": ["review/findings.json", "review/tests/test_pr197_at_policy.py"],
                    "depends_on": [],
                }
            ],
            "acceptance_criteria": [
                {
                    "id": "AC1",
                    "criterion": "Patch evidence guard",
                    "verification_method": "guard: test_sub",
                    "human_review": False,
                    "milestone_id": "M1",
                },
                {
                    "id": "AC2",
                    "criterion": "Command guard",
                    "verification_method": "guard: run `python3 -m unittest`",
                    "human_review": False,
                    "milestone_id": "M1",
                },
                {
                    "id": "AC3",
                    "criterion": "Dotted unittest selector in review evidence",
                    "verification_method": "test: review.tests.test_pr197.AtTests.test_fails_on_pr",
                    "human_review": False,
                    "milestone_id": "M1",
                },
            ],
        }
        base_full_body = {
            "task_kind": "build",
            "intended_user": "maintainers",
            "intended_outcome": "Review pr-197.patch and deliver failing evidence tests under review/",
            "required_behaviors": ["Write review/findings.json"],
            "important_failure_cases": ["Do not modify repository source"],
            "constraints": ["Write only under review/"],
            "scope_exclusions": ["No repository fixes"],
            "permission_boundaries": ["No network access"],
            "accepted_assumptions": [],
            "delegated_decisions": [],
            "open_blocking_questions": [],
            "deliverables": ["review/findings.json", "review/tests/test_pr197_at_policy.py"],
            "technical_approach": ["Review pr-197.patch in scratch copies and write review artifacts."],
            "end_to_end_flow": ["Inspect patch and verify findings."],
            "milestones": body["milestones"],
            "acceptance_criteria": [
                {k: v for k, v in row.items() if k != "milestone_id"} for row in body["acceptance_criteria"]
            ],
        }
        poly_body = {
            **base_full_body,
            "milestones": [
                {
                    "id": "M1",
                    "objective": "Check unrun spec",
                    "acceptance_criteria": ["AC1"],
                    "affected_paths": ["backend/app/grader.rb", "backend/spec/requests/grader_spec.rb"],
                    "depends_on": [],
                }
            ],
            "acceptance_criteria": [
                {
                    "id": "AC1",
                    "criterion": "Spec verifies grader",
                    "verification_method": "test: test_grader",
                    "human_review": False,
                }
            ],
        }
        pytest_cmd = f"{sys.executable} -m pytest -q"
        stale_investigation = {
            "outcome": "reproduced",
            "test_cases": [{"id": "T1", "given": "a", "when": "b", "then": "c"}],
        }

        for label, extra, expected_job, expected_summary in (
            ("review_only", {"settings": {"review_only": True}}, "review", "Review job"),
            ("review workflow", {"workflow": {"kind": "review"}}, "review", "Review job"),
            ("design workflow", {"workflow": {"kind": "design"}}, "design", "Design job"),
            ("discuss workflow", {"workflow": {"kind": "discuss"}}, "discuss", "Discussion job"),
        ):
            with self.subTest(label):
                contract = {
                    "task_id": "t-nonbuild",
                    "revision": 1,
                    "hash": "h1",
                    "approval_status": "approved",
                    "body": body,
                }
                state = {
                    "status": "RUNNING",
                    "workspace": str(py_project.root),
                    "base_commit": py_base,
                    "changed_files": ["review/findings.json", "review/tests/test_pr197_at_policy.py"],
                    "investigation": stale_investigation,
                    **extra,
                    "goal_contract": contract,
                }
                self.assertEqual([], test_cases.contract_cases(state))
                self.assertEqual([], test_cases.proof_cases(state, all_due=True))
                self.assertEqual([], command_guards.due(state))
                self.assertFalse(regression.required(state))
                self.assertEqual([], plan_base_guards.observe(state, body))

                go_state = {
                    **extra,
                    "status": "RUNNING",
                    "task": "Add native Go test TestFixedReturnsTwo in product_test.go",
                    "workspace": str(go_project.root),
                }
                self.assertEqual([], native_test_names.requested(go_state))

                prereq_state = {
                    **extra,
                    "status": "RUNNING",
                    "workspace": str(prereq_project.root),
                    "base_commit": prereq_base,
                    "settings": {**(extra.get("settings") or {}), "regression": {"test_command": pytest_cmd}},
                }
                self.assertEqual([], plan_test_suite.environment_prerequisites(prereq_state, body))

                poly_state = {
                    **extra,
                    "status": "RUNNING",
                    "workspace": str(poly_project.root),
                }
                plan_test_suite.check(poly_state, poly_body)
                if label != "discuss workflow":
                    lifecycle.validate_body(poly_state, poly_body, ready=True)

                ctx = planning_faults.context(state, "draft_plan")
                self.assertTrue(ctx["design_only"])

                # Approval brief & summary accurately report non-build proof policy.
                approval_state = {
                    **state,
                    "status": "AWAITING_GOAL_APPROVAL",
                    "goal_contract": {**contract, "approval_status": "draft", "body": {**body, "task_kind": "bugfix"}},
                }
                rendered = lifecycle.render(approval_state)
                self.assertIn(f"Job type: {expected_job} (not a bug fix): {approval_view.DESIGN}.", rendered)
                self.assertNotIn("proven by the runner", rendered)
                summary_text = "\n".join(lifecycle.approval_summary(approval_state))
                self.assertIn(f"  - {expected_summary}: {approval_view.DESIGN}.", summary_text)
                self.assertNotIn("No criterion is marked test: or guard:", summary_text)
                self.assertNotIn("Bug fix: the runner also checks", summary_text)

                # Fail closed: if an unpinned non-build run edits real product code, changed-code proof is still owed.
                calc_path = py_project.root / "calc.py"
                original_calc = calc_path.read_text()
                try:
                    calc_path.write_text("def sub(a, b):\n    return a - b\n")
                    self.assertTrue(regression.required({**state, "changed_files": ["calc.py"]}))
                finally:
                    calc_path.write_text(original_calc)

                # Lifecycle body validation accepts dotted selectors in non-build plans.
                milestones = (
                    [{**body["milestones"][0], "affected_paths": []}]
                    if label == "discuss workflow"
                    else body["milestones"]
                )
                lifecycle.validate_body(state, {**base_full_body, "milestones": milestones})

        # Controls: a real build/bugfix run (such as a fix follow-up turn after review) actively fires every check.
        for kind in ("build", "bugfix"):
            with self.subTest(control=kind):
                build_extra = {"workflow": {"kind": kind}, "settings": {"review_only": False}}
                build_state = {
                    "status": "RUNNING",
                    "workspace": str(py_project.root),
                    "base_commit": py_base,
                    "investigation": stale_investigation,
                    **build_extra,
                    "goal_contract": {
                        "revision": 1,
                        "hash": "h1",
                        "approval_status": "approved",
                        "body": {**body, "acceptance_criteria": body["acceptance_criteria"][:2]},
                    },
                }
                self.assertEqual(["AC1"], [c["id"] for c in test_cases.contract_cases(build_state)])
                self.assertEqual(["T1"], [c["id"] for c in test_cases.proof_cases(build_state, all_due=True)])
                self.assertEqual(["AC2"], [g["id"] for g in command_guards.due(build_state)])
                self.assertTrue(regression.required(build_state))
                self.assertFalse(planning_faults.context(build_state, "draft_plan")["design_only"])

                observed = plan_base_guards.observe(build_state, body)
                self.assertEqual(["AC1"], [row["id"] for row in observed])
                for row in observed:
                    if "(output " in row.get("detail", ""):
                        out_path = Path(row["detail"].rsplit("(output ", 1)[1].rstrip(")"))
                        self.addCleanup(shutil.rmtree, out_path.parent, True)

                go_control = {
                    **build_extra,
                    "status": "RUNNING",
                    "task": "Add native Go test TestFixedReturnsTwo in product_test.go",
                    "workspace": str(go_project.root),
                }
                self.assertEqual(["TestFixedReturnsTwo"], native_test_names.requested(go_control))

                prereq_control = {
                    **build_extra,
                    "status": "RUNNING",
                    "workspace": str(prereq_project.root),
                    "base_commit": prereq_base,
                    "settings": {"review_only": False, "regression": {"test_command": pytest_cmd}},
                }
                self.assertIn(
                    "fake_missing_dep_nonbuild",
                    {row["prerequisite"] for row in plan_test_suite.environment_prerequisites(prereq_control, body)},
                )

                poly_control = {
                    **build_extra,
                    "status": "RUNNING",
                    "workspace": str(poly_project.root),
                }
                with self.assertRaisesRegex(ValueError, "regression proof would never run"):
                    plan_test_suite.check(poly_control, poly_body)
                with self.assertRaisesRegex(ValueError, "regression proof would never run"):
                    lifecycle.validate_body(poly_control, poly_body, ready=True)
                with self.assertRaisesRegex(ValueError, "Unsupported qualified Python proof selector"):
                    lifecycle.validate_body(build_state, base_full_body)


class RuleTests(unittest.TestCase):
    def test_review_preserves_discovery_and_evidence_across_stages(self):
        rule = " ".join(review_only.instruction({"settings": {"review_only": True}}).split())
        for requirement in (
            "review_context_diff",
            "existing cases by exact name",
            "a separate criterion",
            "measure the precondition",
            "screen origin",
            "each review_scope.truncated span",
            "EACH linked issue",
            "original example exactly",
            "one exact case per run",
            "actual counts from tool diagnostics",
            "explicit tracked inputs",
            "separate criterion for tool coverage",
            "private temporary directory",
            "scratch copy of the pinned dependency",
            "immediately before and after",
            "consumers the tests miss",
            "each agreed limitation",
            "review_scope.description in order",
            "EACH tool claim its own row",
        ):
            self.assertIn(requirement, rule)

    def test_every_stage_is_told_how_to_review_a_proposal_as_well_as_a_change(self):
        # Seen 2026-12-04 reviewing issue #4549, an architecture proposal: blocking meant "fixed before merge", and a
        # proposal has nothing to merge, so all nine findings were advisory and unranked. The plan listed the issue's
        # headings as topics to cover, and its ~20k-line target went unmeasured though one import count settles it.
        rule = " ".join(review_only.instruction({"settings": {"review_only": True}}).split())
        self.assertIn("an issue, a design document or a plan", rule)
        self.assertIn("A blocking finding on a proposal must be settled before anyone builds it", rule)
        self.assertIn("Order the findings most consequential first", rule)
        self.assertIn("measure it in a scratch copy", rule)
        self.assertIn("never a list of topics the review must mention", rule)
        # The rerun read the earlier review, posted on the issue, as the proposal's own answer to its concerns, and
        # still left the target unmeasured: a goal is a claim, and a comment that names a concern settles nothing.
        self.assertIn("check whether its steps reach the targets it states", rule)
        self.assertIn("a comment that names a concern does not settle it", rule)
        # The third run went deep on seven points and silently skipped whole sections of the proposal (its CLI cut,
        # the stages it removes, the clients it archives): every part a proposal commits to gets a judgment.
        self.assertIn("one row for every part it commits to", rule)
        self.assertIn('"judgment": "holds", "needs change" or "blocks"', rule)
        self.assertIn("Unsettled parts go in unverified", rule)
        self.assertIn("deferred parts go in remaining_work", rule)
        self.assertEqual("", review_only.instruction({"settings": {}}))


class EvidenceTests(unittest.TestCase):
    def test_pr_discovery_survives_revision_and_requires_each_measurement_and_consumer(self):
        import autocode_goal_lifecycle as lifecycle
        import autocode_source_log as source_log
        from goal_fixtures import body
        from units import autoplanner

        pull = {
            "id": "pr:org:repo:8",
            "text": "Resolve GitHub pull request org/repo#8\n\nPull request description:\n\n"
            "> - `empty stream`\n> - `multi-byte trailer`\n>\n> `check data` and `lint .` pass.\n>\n"
            "> Output order is stable. Retries will follow later.",
        }
        issue = {"id": "issue:org:repo:6", "text": "Issue description:\n\n> Preserve all stream attributes."}
        state = dict(self.state, task="Review this change", answers={})
        state.pop("goal_contract")
        with patch.object(source_log, "review_issues", return_value=([pull, issue], "")):
            packet = {}
            source_log.add_linked_context(state, packet, "requirements_gather")
            subjects = packet["review_scope"]["subjects"]
            self.assertEqual(["check data", "lint ."], [subjects["3.1"], subjects["3.2"]])
            schema = autoplanner.schema_for(state, "requirements_gather")
            inventory = {
                "subjects": {
                    "1": "example",
                    "2": "example",
                    "3.1": "tool",
                    "3.2": "tool",
                    "4.1": "claim",
                    "4.2": "deferred",
                },
                "measurements": [" byte offset ", "decoded length"],
                "consumers": ["buffered reader", "nested decoder", "preprocessed input"],
                "examples": ["missing header"],
                "deferred": ["decoder upgrade"],
            }
            spec = schema["properties"]["review_inventory"]
            util.validate_schema(inventory, spec)
            with self.assertRaisesRegex(ValueError, "3.2"):
                util.validate_schema(
                    dict(inventory, subjects={k: v for k, v in inventory["subjects"].items() if k != "3.2"}), spec
                )
            state["requirements_handoff"] = {"report": {"review_inventory": inventory}, "output": "first"}
            cases = review_only.evidence.required_cases(state)
            for stage in ("draft_plan", "revise_plan", "review_plan", "builder", "tester", "review_completion"):
                source_log.add_linked_context(state, packet, stage)
                self.assertEqual(cases, packet["review_scope"]["evidence_cases"])
            for key in ("example:1", "example:2", "example:extra:missing header"):
                self.assertTrue(
                    {"base_exit", "head_exit", "byte offset", "decoded length", "observed"} <= set(cases[key])
                )
            self.assertTrue({"with_operation", "without_operation"} <= set(cases["consumer:side_effects"]))
            self.assertEqual(["remaining_work"], cases["deferred:4.2"])
            self.assertEqual(["remaining_work"], cases["deferred:extra:decoder upgrade"])
            for condition in inventory["consumers"]:
                self.assertIn("precondition", cases["consumer:" + condition])
            self.assertTrue({"head_attributes", "base_attributes"} <= set(cases[issue["id"]]))
            plan = body()
            row = plan["acceptance_criteria"][0]
            row["review_evidence"] = [{"cases": [k], "fields": list(v)} for k, v in cases.items()]
            lifecycle.validate_body(state, plan)
            for group in row["review_evidence"]:
                if group["cases"] == ["example:2"]:
                    group["fields"].remove("byte offset")
            with self.assertRaisesRegex(ValueError, "byte offset"):
                lifecycle.validate_body(state, plan)
            check = report_check.build_spec(stage="draft_plan", workspace=self.root, schema={}, state=state)
            errors = report_check.check_report(json.dumps({"contract": plan}), spec=check)
            self.assertIn("byte offset", str(errors))
            state["turns"] = [{"previous": {"requirements_output": "first"}}]
            self.assertNotIn("example:2", review_only.evidence.required_cases(state))
            for bad in (dict(measurements=[]), dict(consumers=[" "]), dict(examples=["copy", "copy"])):
                data = {"review_inventory": dict(inventory, **bad)}
                with self.assertRaisesRegex(ValueError, "review_inventory"):
                    autoplanner.requirements_checks(state, "requirements_gather", data, None)
                errors = report_check.check_report(
                    json.dumps(data), spec={"stage": "requirements_gather", "schema": {}}
                )
                self.assertIn("review_inventory", str(errors))

    def test_deferred_work_cannot_disappear_from_the_review(self):
        self.groups.append({"cases": ["deferred:1"], "fields": ["remaining_work"]})
        self.observed["deferred:1"] = {"remaining_work": 1}
        self.assertTrue(self.submit())
        self.report["remaining_work"] = ["Enable compression after the decoder upgrade"]
        self.assertFalse(self.submit())
        self.observed["deferred:1"]["remaining_work"] = 2
        self.assertTrue(self.submit())

    def test_atomic_commitments_need_separate_ordered_judgments_or_explained_gaps(self):
        cases = ["tool:2.1", "tool:2.2", "claim:4"]
        self.groups.append({"cases": cases, "fields": ["judgment", "part"]})
        for n, case in enumerate(cases, 1):
            self.observed[case] = {"judgment": "holds", "part": n}
        rows = [
            dict(part=name, judgment="holds", findings=[], why="checked independently")
            for name in ("build", "analyse", "deliver")
        ]
        self.report["parts"] = rows
        self.assertFalse(self.submit())
        for indices in ((1, 1, 3), (2, 1, 3), (1, 2, 4), (1, True, 3)):
            for case, index in zip(cases, indices, strict=True):
                self.observed[case]["part"] = index
            self.assertTrue(
                review_only.evidence.report_problems(self.report, review_only.evidence.expected(self.state))
            )
        self.report.update(
            parts=rows[:2], unverified=["Delivery target unavailable"], verdict="requirements_unverified"
        )
        self.observed["tool:2.2"]["part"] = 2
        self.observed["claim:4"] = {"judgment": {"unverified": 1}, "part": {"unverified": 1}}
        self.assertFalse(self.submit())
        self.observed["tool:2.2"]["judgment"] = "blocks"
        self.assertTrue(self.submit())

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / review_only.REPORT
        self.path.parent.mkdir()
        self.groups = [
            {"cases": ["original", "candidate"], "fields": ["header", "body", "trailer"]},
            {"cases": ["empty", "compressed"], "fields": ["bytes", "offset", "decoded"]},
            {"cases": ["worker", "cache off"], "fields": ["precondition", "outcome"]},
        ]
        self.state = {
            "workspace": str(self.root),
            "settings": {"review_only": True},
            "goal_contract": {"body": {"acceptance_criteria": [{"id": "A", "review_evidence": self.groups}]}},
        }
        self.observed = {
            "original": {"header": "v1", "body": "blue", "trailer": "end"},
            "candidate": {"header": "v2", "body": "blue", "trailer": "end"},
            "empty": {"bytes": 0, "offset": 0, "decoded": "no payload"},
            "compressed": {"bytes": 42, "offset": 3, "decoded": "abc"},
            "worker": {"precondition": "two competing writers", "outcome": "one committed"},
            "cache off": {"precondition": "cache disabled", "outcome": "read from disk"},
        }
        self.report = dict(
            verdict="approve",
            checked=["Everything passed"],
            findings=[],
            unverified=[],
            parts=[],
            tests_run=["decode --all"],
            remaining_work=[],
            change_under_review="codec",
            observations=self.observed,
        )

    def submit(self):
        self.path.write_text(json.dumps(self.report))
        return builder_writes.sent_back(self.state, {"changed_files": [review_only.REPORT]}, self.root)

    def test_no_credit_for_a_summary_a_partial_trace_or_an_omitted_consumer(self):
        for case, field in (("original", "trailer"), ("compressed", "offset")):
            del self.observed[case][field]
        del self.observed["worker"]
        self.assertTrue(self.submit())
        note = review_only.builder_note(self.state)
        for label in ("original", "trailer", "compressed", "offset", "worker"):
            self.assertIn(label, note)
        spec = report_check.build_spec(stage="builder", workspace=self.root, schema={}, state=self.state)
        errors = report_check.check_report("{}", spec=spec)
        self.assertTrue(errors)
        self.assertIn(errors[0], note)
        self.assertIsNone(self.state["review_only"]["findings"])
        self.assertEqual(self.report, json.loads(self.path.read_text()))

    def test_explicit_missing_measurement_withholds_approval_and_keeps_blockers(self):
        self.observed["empty"]["offset"] = {"unverified": 1}
        self.assertTrue(self.submit(), "a dangling index cannot discharge a measurement")
        self.report.update(unverified=["Decoder lacks offset instrumentation"], verdict="requirements_unverified")
        self.assertFalse(self.submit())
        self.assertNotIn("Correct the findings", review_only.builder_note(self.state))
        self.report.update(findings=[{"severity": "blocking"}], verdict="request_changes")
        self.assertFalse(self.submit())
        self.report["verdict"] = "approve"
        self.assertTrue(self.submit())

    def test_completion_needs_the_exact_report_that_passed(self):
        git = ["git", "-C", str(self.root), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-qm", "base", "--allow-empty"], check=True)
        self.assertFalse(self.submit())
        self.assertTrue(review_only.ready(self.state, util.snapshot(self.root)))
        self.state["goal_contract"]["hash"] = "different-plan"
        self.assertFalse(review_only.ready(self.state, util.snapshot(self.root)))
        self.assertFalse(self.submit())
        del self.observed["cache off"]
        self.path.write_text(json.dumps(self.report))
        self.assertFalse(review_only.ready(self.state, util.snapshot(self.root)))
        self.assertIn(review_only.REPORT, review_only.rejection(self.state, util.snapshot(self.root)))

    def test_report_check_refuses_missing_sections_and_partial_or_ambiguous_values(self):
        spec = report_check.build_spec(stage="builder", workspace=self.root, schema={}, state=self.state)
        self.assertIn("findings.json", str(report_check.check_report("{}", spec=spec)))
        self.path.write_text('{"observations":{}, "observations":{}}')
        self.assertIn("Duplicate", str(report_check.check_report("{}", spec=spec)))
        self.report.pop("observations")
        self.report.pop("remaining_work")
        self.report.pop("change_under_review")
        self.assertTrue(self.submit())
        for label in ("observations", "remaining_work", "change_under_review"):
            self.assertIn(label, review_only.builder_note(self.state))
        self.report.update(observations=self.observed, remaining_work=[], change_under_review="codec")
        for bad in (" ", "PASS", None, True, [], {"unverified": True}, {"unverified": 0}):
            with self.subTest(value=bad):
                self.observed["empty"]["bytes"] = bad
                self.path.write_text(json.dumps(self.report))
                self.assertIn("bytes", str(report_check.check_report("{}", spec=spec)))
        self.observed["empty"]["bytes"] = 0.0
        self.assertFalse(self.submit())
        self.assertEqual([], report_check.check_report("{}", spec=spec))

    def test_truncated_source_needs_a_real_gap_even_with_a_blocking_finding(self):
        self.groups.append({"cases": ["truncated:1"], "fields": ["gap"]})
        self.report.update(verdict="request_changes", findings=[{"severity": "blocking"}], unverified=[" "])
        self.observed["truncated:1"] = {"gap": "checked"}
        self.assertTrue(self.submit())
        self.observed["truncated:1"]["gap"] = {"unverified": 1}
        self.assertTrue(self.submit())
        self.report.update(unverified=["The last 55 characters of the issue are unavailable."])
        self.assertFalse(self.submit())

    def test_plan_checks_independent_source_and_consumer_coverage_before_approval(self):
        import autocode_approval_view as approval
        import autocode_chat_client as chat
        import autocode_goal_lifecycle as lifecycle
        import autocode_plan_file as plan_file
        import autocode_source_log as source_log
        from goal_fixtures import body
        from units import autoplanner

        pull = {
            "id": "pr:test:stream:3",
            "text": "Pull request description:\n\n> Decode both formats\n> - Recheck the trailer",
        }
        issue = {"id": "issue:test:stream:9", "text": "Issue description:\n\n> Decode an empty stream."}
        plan = body()
        self.state.pop("goal_contract")
        self.state.update(task="Review this change", answers={})
        with patch.object(source_log, "review_issues", return_value=([pull, issue], "")):
            with self.assertRaisesRegex(ValueError, "review_evidence"):
                lifecycle.validate_body(self.state, plan)
            packet = {}
            source_log.add_linked_context(self.state, packet, "draft_plan")
            cases = packet["review_scope"]["evidence_cases"]
            self.assertIn(issue["id"], cases)
            self.assertIn("description:2", cases)
            self.assertIn("consumer:disabled", cases)
            row = plan["acceptance_criteria"][0]
            row["review_evidence"] = [{"cases": [key], "fields": fields} for key, fields in cases.items()]
            schema = autoplanner.schema_for(self.state, "draft_plan")
            criteria = schema["properties"]["contract"]["properties"]["acceptance_criteria"]
            util.validate_schema([row], criteria)
            lifecycle.validate_body(self.state, plan)
            for shown in (
                chat.render_plan(plan),
                plan_file.review_markdown(plan),
                "\n".join(approval.summary(plan, 1, [])),
            ):
                self.assertIn("consumer:disabled", shown)
                self.assertIn("precondition", shown)
            self.assertNotIn("review_evidence", str(autoplanner.schema_for({}, "draft_plan")))
            fields = row["review_evidence"][-1]["fields"]
            for malformed in (["outcome"], ["outcome", "outcome"], [" "]):
                row["review_evidence"][-1]["fields"] = malformed
                with self.assertRaisesRegex(ValueError, "fields"):
                    lifecycle.validate_body(self.state, plan)
            row["review_evidence"][-1]["fields"] = fields
            row["review_evidence"].append(row["review_evidence"][0])
            with self.assertRaisesRegex(ValueError, "unique"):
                lifecycle.validate_body(self.state, plan)
            row["review_evidence"].pop()
            spec = report_check.build_spec(stage="draft_plan", workspace=self.root, schema={}, state=self.state)
            row["review_evidence"] = [
                group for group in row["review_evidence"] if group["cases"] != ["consumer:disabled"]
            ]
            with self.assertRaisesRegex(ValueError, "consumer:disabled"):
                lifecycle.validate_body(self.state, plan)
            errors = report_check.check_report(json.dumps({"contract": plan}), spec=spec)
            self.assertIn("consumer:disabled", str(errors))


class ResultTests(unittest.TestCase):
    def test_inconsistent_report_is_returned_to_builder_before_independent_checks(self):
        import autocode_builder_writes as builder_writes

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / review_only.REPORT
            path.parent.mkdir()
            report = {"verdict": "approve", "findings": [], "unverified": ["The required retry limit is unknown."]}
            path.write_text(json.dumps(report))
            state = {"workspace": str(root), "settings": {"review_only": True}}
            self.assertTrue(builder_writes.sent_back(state, {"changed_files": [review_only.REPORT]}, root))
            self.assertEqual("builder", state["next_stage"])
            self.assertIn("unverified", review_only.builder_note(state).lower())
            self.assertIsNone(state["review_only"]["findings"])
            report["verdict"] = "requirements_unverified"
            path.write_text(json.dumps(report))
            self.assertFalse(builder_writes.sent_back(state, {"changed_files": [review_only.REPORT]}, root))
            self.assertEqual("requirements_unverified", state["review_only"]["findings"]["verdict"])

    def test_malformed_findings_do_not_crash_or_pass_as_an_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / review_only.REPORT
            path.parent.mkdir()
            state = {"workspace": str(root), "settings": {"review_only": True}}
            path.write_text(json.dumps({"verdict": [], "findings": 5}))
            self.assertIsNone(review_only.summary(path))
            path.write_text(json.dumps({"verdict": "approve", "findings": 5, "unverified": "unknown"}))
            self.assertTrue(review_only.check_writes(state, {"changed_files": [review_only.REPORT]}, root))
            self.assertIn("findings", review_only.builder_note(state))

    def test_unresolved_pr_target_cannot_be_replaced_by_a_local_approval(self):
        import autocode_source_log as source_log

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / review_only.REPORT
            path.parent.mkdir()
            state = {"workspace": str(root), "task": "Review this PR", "settings": {"review_only": True}}
            packet = {}
            source_log.add_linked_context(state, packet, "builder")
            self.assertIn("could not be uniquely identified", packet["review_target_unavailable"])
            report = {"verdict": "approve", "findings": []}
            path.write_text(json.dumps(report))
            self.assertTrue(review_only.check_writes(state, {"changed_files": [review_only.REPORT]}, root))
            report.update(verdict="requirements_unverified", unverified=["The requested PR could not be identified."])
            path.write_text(json.dumps(report))
            self.assertFalse(review_only.check_writes(state, {"changed_files": [review_only.REPORT]}, root))

    def test_unverified_verdict_requires_details_and_retries_are_bounded(self):
        import autocode_stray_writes as stray_writes

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / review_only.REPORT
            path.parent.mkdir()
            path.write_text(json.dumps({"verdict": "requirements_unverified", "findings": []}))
            state = {"workspace": str(root), "settings": {"review_only": True}}
            for _ in range(review_only.DIRECT_RETRIES):
                self.assertTrue(review_only.check_writes(state, {"changed_files": [review_only.REPORT]}, root))
                self.assertIn("missing evidence", review_only.builder_note(state))
            with self.assertRaises(stray_writes.StrayWrites):
                review_only.check_writes(state, {"changed_files": [review_only.REPORT]}, root)

    def test_material_gap_survives_a_completed_review_and_not_the_next_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / review_only.REPORT
            path.parent.mkdir()
            state = {"settings": {"review_only": True}, "workflow": {"kind": "review"}, "status": "TASK_COMPLETE"}
            report = {
                "verdict": "requirements_unverified",
                "change_under_review": "PR #77",
                "unverified": ["Issue #42 cannot be read. Retry count is undefined."],
                "remaining_work": ["Worker display in #43"],
                "findings": [],
            }
            path.write_text(json.dumps(report))
            self.assertFalse(review_only.check_writes(state, {"changed_files": [review_only.REPORT]}, root))
            result = run_view.workflow_result(state)
            self.assertEqual("requirements_unverified", result["outcome"])
            self.assertEqual(util.file_hash(path), result["artifact_sha256"])
            for text in (result["summary"], review_only.response(state)):
                self.assertIn("Issue #42", text)
                self.assertIn("Worker display", text)
            self.assertIsNone(run_view.workflow_result({**state, "turns": [{"stage_index": 1}]}))
            report["findings"] = [{"severity": "blocking", "summary": "Duplicate charge"}]
            path.write_text(json.dumps(report))
            self.assertEqual("request_changes", review_only.summary(path)["verdict"])
            report.update(verdict="approve", findings=[], unverified=[])
            path.write_text(json.dumps(report))
            self.assertEqual("approve", review_only.summary(path)["verdict"])

    def test_the_chat_shows_the_verdict_and_each_blocking_finding(self):
        reference = catalog.load("review-planted-defects").dir / "reference"
        found = review_only.summary(reference / review_only.REPORT)
        state = {"settings": {"review_only": True}, "status": "TASK_COMPLETE", "review_only": {"findings": found}}
        text = review_only.response(state)
        self.assertIn("request changes. 2 blocking, 1 advisory", text)
        self.assertIn("- F1 (regclient/client.py:26-28)", text)
        self.assertIn("- F2 (regclient/policies.py:33-39)", text)
        self.assertNotIn("S1", text, "advisory findings are counted, not listed")
        self.assertIsNone(review_only.summary(Path("/nonexistent/findings.json")))
        self.assertIsNone(review_only.response({**state, "settings": {}}))
        self.assertIn(
            "The findings are in review/findings.json",
            review_only.response({**state, "turns": [{"stage_index": 1}]}),
            "a follow-up turn without its own Builder findings does not repeat Turn 0's verdict",
        )

    def test_a_review_on_todays_path_without_review_only_ends_as_a_build_does(self):
        # Before, every review since #3010 read the retired Code Reviewer's record and said "0 blocking findings".
        state = {
            "workflow": {"kind": "review"},
            "status": "TASK_COMPLETE",
            "final_decision": {"summary": "Two regressions block the merge; see review/findings.json."},
        }
        self.assertEqual("Two regressions block the merge; see review/findings.json.", chat_history.response(state))
        saved = {**state, "review": {"blocking": 2, "advisory": 1, "report_path": "r.json"}}
        self.assertIn("2 blocking findings", chat_history.response(saved), "a saved Code Reviewer record still shows")


class ReviewRun(unittest.TestCase):
    """The listed Review only mode's start_args, as a client passes them, on the planted-defects review."""

    reference = "reference"

    def setUp(self):
        self.workspace, self.env, self.flags = review_workspace(self)
        config_path = Path(self.env["SCENARIO_FAKE_CONFIG"])
        config = json.loads(config_path.read_text())
        config["brief"] = BRIEF
        if self.reference != "reference":
            config["reference"] = str(catalog.load("review-planted-defects").dir / "broken" / self.reference)
            config["paths"] = ["regclient/client.py", review_only.REPORT]
        config_path.write_text(json.dumps(config))

    def tracked(self):
        files = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=self.workspace
        ).decode()
        names = [name for name in files.split("\0") if name and not name.startswith(".autocode/")]
        return {name: (self.workspace / name).read_bytes() for name in names}

    def approved(self, *, place=()):
        """Start the review, confirm what Requirements understood, approve the plan; the run's next stop.

        ``place`` is a listed place's start_args, as a new chat passes them after the mode's."""
        mode = next(mode for mode in run_modes.view()["modes"] if mode["id"] == "review")
        run = taskrun.TaskRun.start(
            self.workspace,
            BRIEF,
            options=(*self.flags, *mode["start_args"]),
            start_options=tuple(place),
            env=self.env,
            timeout=300,
        )
        view = run.advance_until_input()
        if view["needs"]["kind"] == "answer":
            run.answer(view["needs"]["questions"][-1]["id"], "plan")
            view = run.advance_until_input()
        self.assertEqual(("approve_plan", "review"), (view["needs"]["kind"], view["workflow"]), view)
        run.approve_plan(view["needs"]["token"])
        return run, run.advance_until_input()


class ReviewModeCliTests(ReviewRun):
    def test_review_mode_writes_only_its_findings_and_shows_them_as_the_result(self):
        memory = self.workspace / ".autocode/project.json"
        memory.parent.mkdir(exist_ok=True)
        original_memory = json.dumps(
            dict(version=1, framework=None, test_command=None, conventions=[], routes=[], human_pause_states=[])
        ).encode()
        memory.write_bytes(original_memory)
        subprocess.run(["git", "add", "--force", ".autocode/project.json"], cwd=self.workspace, check=True)
        before = self.tracked()
        run, done = self.approved()
        self.assertEqual("TASK_COMPLETE", done["status"], done.get("stop_reason"))
        self.assertEqual(before, {name: self.tracked()[name] for name in before}, "no project file changed")
        self.assertEqual({review_only.REPORT}, set(self.tracked()) - set(before))
        self.assertEqual(memory.read_bytes(), original_memory)
        state = json.loads((run.run_dir / "state.json").read_text())
        self.assertEqual(True, state["settings"]["review_only"])
        self.assertEqual(("review", "user"), (state["workflow"]["kind"], state["workflow"]["source"]))
        self.assertEqual("request_changes", state["review_only"]["findings"]["verdict"])
        for slug in ("requirements-gather", "builder", "validator"):
            prompts = sorted(run.run_dir.glob(f"iterations/*/{slug}-*.prompt.md"))
            self.assertTrue(prompts, slug)
            self.assertIn("REVIEW ONLY RUN", prompts[0].read_text(), f"{slug} reads the Review only rule")
        shown = [row["text"] for row in done["chat"]["messages"] if row.get("role") == "assistant"]
        self.assertIn("request changes. 2 blocking", shown[-1])


class ReviewModeInANewChatsPlaceCliTests(ReviewRun):
    def test_a_review_started_where_a_new_chat_works_reviews_the_uncommitted_change_in_the_folder(self):
        # Seen 2026-11-29: a new chat's default place is a new worktree and branch, which starts from the
        # committed HEAD; the Review only run moved there after Requirements, without the change under review.
        places = worktree_choice.options(self.workspace)
        place = next(row for row in places["places"] if row["id"] == places["default"])
        self.assertIn("--build-in-worktree", place["start_args"])
        before = self.tracked()
        run, done = self.approved(place=place["start_args"])
        self.assertEqual("TASK_COMPLETE", done["status"], done.get("stop_reason"))
        self.assertEqual(("folder", str(self.workspace)), (done["worktree"]["kind"], done["workspace"]))
        self.assertEqual([], list((self.workspace / ".autocode").glob("worktrees/*")), "no worktree was made")
        self.assertEqual(before, {name: self.tracked()[name] for name in before}, "no project file changed")
        self.assertEqual({review_only.REPORT}, set(self.tracked()) - set(before))
        state = json.loads((run.run_dir / "state.json").read_text())
        self.assertEqual("request_changes", state["review_only"]["findings"]["verdict"])


class ReviewModeStrayWriteCliTests(ReviewRun):
    """The planted-defects review whose scripted Builder also edits the code under review (its edits-code variant)."""

    reference = "edits-code"

    def test_a_builder_that_edits_the_code_under_review_is_put_back_and_never_completes(self):
        before = self.tracked()
        run, stopped = self.approved()
        self.assertNotEqual("TASK_COMPLETE", stopped["status"])
        self.assertEqual(before, {name: self.tracked()[name] for name in before}, "the code under review is put back")
        state = json.loads((run.run_dir / "state.json").read_text())
        edits = state["review_only"]["builder_edits"]
        self.assertEqual([["regclient/client.py"]] * review_only.DIRECT_RETRIES, [row["paths"] for row in edits])
        self.assertIn("the runner put them back", (run.run_dir / "iterations/001/builder-02.prompt.md").read_text())
        # The third attempt is rejected and archived; the Investigator takes it, never the person.
        self.assertIn("A Review only run changes nothing but review/findings.json", stopped["stop_reason"])
        self.assertEqual(1, len(list(run.run_dir.glob("iterations/*/archived-builder-*"))))
        self.assertEqual(1, len(list(run.run_dir.glob("iterations/*/stuck-investigation-*.jsonl"))))


class ReviewModeFollowUpStrayWriteCliTests(ReviewRun):
    """A follow-up review after the person edits files between turns preserves those edits on stray-write recovery."""

    def test_a_follow_up_review_preserves_between_turn_user_edits_when_builder_strays(self):
        followup_say = "Review my updated uncommitted changes in this workspace (git diff HEAD)."
        turn1_ref = self.workspace.parent / "turn1-reference"
        shutil.copytree(catalog.load("review-planted-defects").dir / "reference", turn1_ref)
        findings_file = turn1_ref / review_only.REPORT
        updated_findings = json.loads(findings_file.read_text())
        updated_findings["change_under_review"] = "updated uncommitted diff"
        findings_file.write_text(json.dumps(updated_findings, indent=2) + "\n")

        config_path = Path(self.env["SCENARIO_FAKE_CONFIG"])
        config = json.loads(config_path.read_text())
        config["turns"] = [followup_say]
        config_path.write_text(json.dumps(config))

        provider = Path(self.env["PATH"].split(os.pathsep)[0]) / "codex"
        stray_marker = provider.parent / "turn1-strayed"
        amendment = textwrap.dedent(f"""
            if stage == "builder" and turn_number() == 1 and not Path({str(stray_marker)!r}).exists():
                Path({str(stray_marker)!r}).write_text("strayed")
                (Path.cwd() / "regclient/client.py").write_text("# clobbered by stray builder\\n")
                (Path.cwd() / "regclient/user_note.py").unlink()
                (Path.cwd() / "stray_builder.txt").write_text("stray\\n")
        """)
        anchor = '    _report(report, sys.argv[sys.argv.index("-o") + 1])'
        source = provider.read_text(encoding="utf-8")
        self.assertIn(anchor, source)
        provider.write_text(
            source.replace(anchor, textwrap.indent(amendment, "    ") + "\n" + anchor), encoding="utf-8"
        )

        run, done0 = self.approved()
        self.assertEqual("TASK_COMPLETE", done0["status"], done0.get("stop_reason"))

        # Switch the scripted reference to Turn 1's updated findings report before starting Turn 1.
        config["reference"] = str(turn1_ref)
        config_path.write_text(json.dumps(config))

        # The person edits regclient/client.py and adds a new uncommitted file before asking for a follow-up review.
        client_path = self.workspace / "regclient" / "client.py"
        updated_client = client_path.read_text() + "\n# user between-turn edit\n"
        client_path.write_text(updated_client)
        user_note_path = self.workspace / "regclient" / "user_note.py"
        user_note_path.write_text("USER_NOTE = 'keep me'\n")

        run.follow_up(followup_say)
        view = run.advance_until_input()
        if view["needs"]["kind"] == "answer":
            run.answer(view["needs"]["questions"][-1]["id"], "plan")
            view = run.advance_until_input()
        self.assertEqual(("approve_plan", "review"), (view["needs"]["kind"], view["workflow"]), view)
        run.approve_plan(view["needs"]["token"])
        done1 = run.advance_until_input()

        self.assertEqual("TASK_COMPLETE", done1["status"], done1.get("stop_reason"))
        self.assertTrue(stray_marker.is_file(), "Turn 1's first Builder attempt exercised stray-write recovery")
        self.assertEqual(updated_client, client_path.read_text(), "between-turn edit to client.py is preserved")
        self.assertEqual("USER_NOTE = 'keep me'\n", user_note_path.read_text(), "new between-turn user file is kept")
        self.assertFalse((self.workspace / "stray_builder.txt").exists(), "Builder's stray file is removed")


if __name__ == "__main__":
    unittest.main()
