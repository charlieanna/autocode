"""Other open task work that changes a plan's files is named beside the plan (autocode_open_work).

Two tasks in one project each start from its committed HEAD in a worktree of their own, so neither has
the other's unmerged change: on 2026-12-02 "Add remove" and "Change quantity" both edited shop/cart.py
from main and the person approving the second plan could not tell. Real Git checkouts and worktrees.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

import autocode_agent_step as agent_step
import autocode_open_work as open_work
import autocode_workspaces as workspaces


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


class OpenWorkTests(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "shop"
        (self.project / "shop").mkdir(parents=True)
        (self.project / "shop" / "cart.py").write_text("class Cart:\n    pass\n", encoding="utf-8")
        (self.project / "README.md").write_text("shop\n", encoding="utf-8")
        git(self.project, "init", "-q")
        git(self.project, "add", "-A")
        git(self.project, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")

    def task(self, name):
        return workspaces.create(self.project, name)

    def test_another_tasks_uncommitted_and_delivered_changes_to_the_plans_files_are_named(self):
        working = self.task("Add remove")
        (Path(working["workspace"]) / "shop" / "cart.py").write_text("class Cart:\n    def remove(self): ...\n")
        delivered = self.task("Tidy the summary")
        tree = Path(delivered["workspace"])
        (tree / "shop" / "cart.py").write_text("class Cart:\n    def summary(self): ...\n")
        git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "delivered")
        git(tree, "checkout", "-q", "--detach", delivered["base_commit"])  # as a delivered task worktree is
        own = self.task("Change quantity")
        found = open_work.found(own["workspace"], ["shop/cart.py"])
        self.assertEqual(
            sorted([(working["branch"], ["shop/cart.py"]), (delivered["branch"], ["shop/cart.py"])]),
            [(row["branch"], row["files"]) for row in found],
        )
        # A directory a plan may change covers the files under it; other paths and the run itself do not count.
        self.assertEqual(2, len(open_work.found(own["workspace"], ["shop/"])))
        self.assertEqual([], open_work.found(own["workspace"], ["README.md", "docs/"]))
        self.assertEqual([], open_work.found(working["workspace"], ["README.md"]))
        note = open_work.note(found)
        self.assertIn("merging both may conflict", note[0])
        self.assertIn(f"- {working['branch']}: shop/cart.py", note)

    def test_merged_work_and_a_checkout_without_tasks_name_nothing(self):
        merged = self.task("Add remove")
        tree = Path(merged["workspace"])
        (tree / "shop" / "cart.py").write_text("class Cart:\n    def remove(self): ...\n")
        git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "remove")
        git(self.project, "merge", "-q", "--ff-only", merged["branch"])
        git(tree, "checkout", "-q", "--detach", merged["branch"])
        own = self.task("Change quantity")
        self.assertEqual([], open_work.found(own["workspace"], ["shop/cart.py"]))
        self.assertEqual([], open_work.found(self.project, ["shop/cart.py"]))
        self.assertEqual([], open_work.note([]))

    def test_the_plan_an_agent_shows_says_so(self):
        row = {"branch": "autocode/add-remove-1", "worktree": None, "files": ["shop/cart.py"]}
        shown = {"token": "t", "review_markdown": "## Acceptance criteria", "other_open_work": [row]}
        # The view carries the note as the person reads it, so the client formats nothing itself.
        shown["other_open_work_note"] = "\n".join(open_work.note([row]))
        view = {"needs": {"kind": "approve_plan", "token": "t"}, "displayed_plan": shown}
        shown = agent_step.person_plan(view, run=None)
        self.assertTrue(shown.startswith("## Acceptance criteria\n\nOther open work changes the same files."))
        self.assertIn("- autocode/add-remove-1: shop/cart.py", shown)

    def test_plan_paths_are_the_milestones_and_first_task_paths(self):
        body = {
            "milestones": [{"affected_paths": ["shop/cart.py"]}, {"affected_paths": ["tests/"]}],
            "initial_task": {"affected_paths": ["shop/cart.py", "README.md"]},
        }
        self.assertEqual(["README.md", "shop/cart.py", "tests/"], open_work.plan_paths(body))
        self.assertEqual([], open_work.plan_paths(None))


if __name__ == "__main__":
    unittest.main()
