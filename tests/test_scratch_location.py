"""Proof scratch trees live outside the live workspace (#4057, phase 1).

A proof scratch built inside the workspace lets an ancestor-aware runner walk up into
the live candidate source: Go finds the candidate ``go.mod``, Node the candidate
``package.json``, Python the candidate project root. A purported base observation then
reads the candidate, so it is not an independent base failure. These tests pin the
external placement and the ancestor isolation it gives, on the real run-store layout
(``workspace/.autocode/runs/<run>``) the registry binds every run to.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

import autocode_scratch_location as scratch_location
import autocode_verify as verify


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def workspace_with(files):
    temporary = tempfile.TemporaryDirectory(prefix="scratch-4057-")
    workspace = Path(temporary.name).resolve() / "project"
    workspace.mkdir()
    for name, text in files.items():
        (workspace / name).write_text(text)
    git(workspace, "init", "-q")
    git(workspace, "config", "maintenance.auto", "false")
    git(workspace, "config", "gc.auto", "0")
    git(workspace, "add", "-A")
    git(workspace, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "seed")
    return temporary, workspace


class ScratchLocationTests(unittest.TestCase):
    def test_run_owned_scratch_is_mirrored_outside_the_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve() / "ws"
            run = workspace / ".autocode" / "runs" / "r"
            root = scratch_location.scratch_root(run)
            self.assertFalse(root.is_relative_to(workspace))
            self.assertEqual(root.name, "scratch")
            self.assertEqual(scratch_location.source_base(root), run)
            self.assertEqual(
                scratch_location.scratch_root(run / "regression" / "proof"),
                root.parent / "regression" / "proof" / "scratch",
            )

    def test_a_store_kept_workspace_mirrors_outside_both_the_store_listing_and_parent_checkout(self):
        # A task worktree (<project>/.autocode/worktrees/<name>) and a private project (<folder>/.autocode/projects/<id>)
        # mirror outside <project> too (#4572), so neither the workspace, the store listing nor <project> is an ancestor
        # of any scratch copy when <project.parent> is writable.
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            project = base / "project"
            for kind in ("worktrees", "projects", "issues"):
                workspace = project / ".autocode" / kind / "task-1"
                run = workspace / ".autocode" / "runs" / "r"
                root = scratch_location.scratch_root(run)
                self.assertFalse(root.is_relative_to(workspace))
                self.assertFalse(root.is_relative_to(project / ".autocode" / kind))
                self.assertFalse(root.is_relative_to(project))
                self.assertEqual(
                    base / "project.autocode-scratch" / ".autocode" / kind / "task-1" / ".autocode" / "runs" / "r",
                    root.parent,
                )
                self.assertEqual(scratch_location.source_base(root), run)
                self.assertEqual(
                    scratch_location.source_base(scratch_location.scratch_root(run / "regression" / "proof")),
                    run / "regression" / "proof",
                )
                leaf = root / "tree"
                leaf.mkdir(parents=True)
                scratch_location.remove_dir(leaf)
                self.assertFalse((base / "project.autocode-scratch").exists())
            nested_ws = project / ".autocode" / "projects" / "p1" / ".autocode" / "worktrees" / "task-1"
            nested_run = nested_ws / ".autocode" / "runs" / "r"
            nested_root = scratch_location.scratch_root(nested_run)
            self.assertFalse(nested_root.is_relative_to(project))
            self.assertEqual(nested_run, scratch_location.source_base(nested_root))

    def test_store_kept_workspace_falls_back_inside_store_when_outer_parent_is_not_writable(self):
        # When <outer> sits under a non-writable parent such as /Users or /home (~/.autocode/projects/<id>),
        # external_root falls back to <outer>/.autocode/<kind>.autocode-scratch/<name> without PermissionError.
        from unittest import mock

        with tempfile.TemporaryDirectory() as temporary:
            home_parent = Path(temporary).resolve() / "Users"
            home = home_parent / "alice"
            home.mkdir(parents=True)
            workspace = home / ".autocode" / "projects" / "p1"
            run = workspace / ".autocode" / "runs" / "r"
            home_parent.chmod(0o555)
            try:
                with mock.patch("os.geteuid", return_value=1000, create=True):
                    root = scratch_location.scratch_root(run)
                self.assertFalse(root.is_relative_to(workspace))
                self.assertFalse(root.is_relative_to(home / ".autocode" / "projects"))
                self.assertEqual(
                    home / ".autocode" / "projects.autocode-scratch" / "p1" / ".autocode" / "runs" / "r",
                    root.parent,
                )
                self.assertEqual(scratch_location.source_base(root), run)
                leaf = root / "tree"
                leaf.mkdir(parents=True)
                scratch_location.remove_dir(leaf)
                self.assertFalse((home / ".autocode" / "projects.autocode-scratch").exists())
            finally:
                home_parent.chmod(0o755)

    def test_external_or_non_store_base_is_left_in_place(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve() / "evidence"
            self.assertEqual(scratch_location.scratch_root(base), base / "scratch")
            self.assertIsNone(scratch_location.source_base(base / "scratch"))

    def test_nested_workspace_resolves_to_its_own_store(self):
        with tempfile.TemporaryDirectory() as temporary:
            outer = Path(temporary).resolve() / "outer"
            inner = outer / ".autocode" / "runs" / "r" / "inner-ws"
            run = inner / ".autocode" / "runs" / "r2"
            root = scratch_location.scratch_root(run)
            self.assertFalse(root.is_relative_to(inner))
            self.assertEqual(scratch_location.source_base(root), run)


class ExternalProofScratchTests(unittest.TestCase):
    """The regression: a base proof scratch inside the workspace can read live candidate
    source through an ancestor lookup; outside the workspace it cannot (#4057)."""

    def setUp(self):
        # The base revision has application code but no project-root marker. The candidate
        # working tree adds a go.mod (untracked), exactly the issue's first-Go-project case.
        self.temp, self.workspace = workspace_with({"app.py": "value = 7\n"})
        self.addCleanup(self.temp.cleanup)
        (self.workspace / "go.mod").write_text("module example.test/candidate\n\ngo 1.25\n")
        self.run_dir = self.workspace / ".autocode" / "runs" / "fixture"
        self.run_dir.mkdir(parents=True)
        self.head = git(self.workspace, "rev-parse", "HEAD").strip()

    def ancestor_marker(self, tree):
        """The first ancestor (including the tree) holding a go.mod, as Go's lookup walks."""
        for parent in (tree, *tree.parents):
            if (parent / "go.mod").is_file():
                return parent
        return None

    def test_base_proof_scratch_cannot_reach_candidate_source_through_ancestors(self):
        # verify.baseline chooses the base tree's location itself (the product decision);
        # the base worktree carries no candidate go.mod, so an ancestor lookup that reaches
        # one can only have walked up into the live candidate workspace.
        result = verify.baseline(
            self.workspace, self.head, self.run_dir, framework=None, suite_command="true", timeout=30
        )
        tree = Path(result["receipt"]["execution_root"]).resolve()
        workspace = self.workspace.resolve()
        # The scratch tree is outside the live workspace, and no ancestor of it is the
        # workspace, so an ancestor-aware runner cannot reach the candidate's go.mod.
        self.assertFalse(tree.is_relative_to(workspace), f"proof scratch {tree} is inside {workspace}")
        self.assertNotIn(workspace, tree.parents)
        self.assertIsNone(
            self.ancestor_marker(tree),
            "ancestor lookup from the base proof scratch reached the live candidate go.mod",
        )

    def test_prepared_proof_tree_is_outside_the_workspace(self):
        # The owned preparation path (autocode_scratch_preparation.prepare) places its tree
        # outside the workspace too. A clean tracked workspace passes the source pin gate.
        git(self.workspace, "add", "go.mod")
        git(self.workspace, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "candidate")
        tree = Path(verify.prepare_scratch_tree(self.workspace, self.run_dir)).resolve()
        self.addCleanup(verify.remove_tree, self.workspace, tree)
        self.assertFalse(tree.is_relative_to(self.workspace.resolve()))
        self.assertEqual(tree, scratch_location.scratch_root(self.run_dir) / "tree")
        self.assertEqual((tree / "app.py").read_text(), "value = 7\n")

    def test_remove_tree_prunes_empty_external_scratch_root(self):
        git(self.workspace, "add", "go.mod")
        git(self.workspace, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "candidate")
        tree = Path(verify.prepare_scratch_tree(self.workspace, self.run_dir)).resolve()
        external = scratch_location.external_root(self.workspace.resolve())
        self.assertTrue(external.is_dir())
        verify.remove_tree(self.workspace, tree)
        self.assertFalse(tree.exists())
        self.assertFalse(external.exists(), f"empty scratch mirror {external} leaked beside workspace")

    def test_prune_empty_stops_when_sibling_scratch_remains_and_never_touches_non_scratch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scratch = root / "proj.autocode-scratch" / ".autocode" / "verify"
            first = scratch / "run-1" / "base"
            second = scratch / "run-2" / "base"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            (second / "keep.txt").write_text("active")
            scratch_location.remove_dir(first)
            self.assertFalse((scratch / "run-1").exists())
            self.assertTrue((second / "keep.txt").is_file())
            scratch_location.remove_dir(second)
            self.assertFalse((root / "proj.autocode-scratch").exists())
            # A plain directory outside any .autocode-scratch root is never pruned.
            ordinary = root / "plain" / "empty"
            ordinary.mkdir(parents=True)
            scratch_location.prune_empty(ordinary / "gone")
            self.assertTrue(ordinary.is_dir())


if __name__ == "__main__":
    unittest.main()
