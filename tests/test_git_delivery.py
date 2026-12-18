"""Controller-owned atomic local delivery, using real Git and no models."""

import copy
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

import autocode_check_replay as check_replay
import autocode_code_checkpoints as trees
import autocode_completion as completion
import autocode_completion_result as result
import autocode_contract_identity as identity
import autocode_follow_up as follow_up
import autocode_git_delivery as delivery
import autocode_git_reconcile as reconcile
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_project_delivery as project_delivery
import autocode_regression as regression
import autocode_scratch_preparation as preparation
import autocode_source_scope as scope
import autocode_util as util
import autocode_verify as verify
import autocode_workspaces as workspaces
import autocode_worktrees as worktrees
from goal_fixtures import body


class DeliveryPolicyTests(unittest.TestCase):
    def test_unchanged_head_needs_no_reconciliation_or_git_inspection(self):
        git = Mock(side_effect=AssertionError("Unmoved HEAD must not inspect Git"))
        self.assertEqual(
            [], reconcile.builder_commits({"base_commit": "head"}, Path("/workspace"), {"head": "head"}, git)
        )
        git.assert_not_called()

    def test_only_an_explicit_structured_requirement_can_authorize_a_commit(self):
        self.assertIsNone(delivery.requirement({}))
        spec = {"kind": "atomic_commit", "message": "Add JSON export"}
        self.assertEqual(spec, delivery.requirement({"git_delivery": spec}))
        for invalid in ({"kind": "push", "message": "x"}, {"kind": "atomic_commit", "message": ""}):
            with self.assertRaises(ValueError):
                delivery.requirement({"git_delivery": invalid})
        with self.assertRaisesRegex(ValueError, "structured"):
            delivery.requirement({"technical_approach": ["Create one atomic commit containing production and tests."]})
        self.assertIsNone(delivery.requirement({"technical_approach": ["Do not create an atomic commit."]}))

    def test_strict_provider_can_explicitly_request_no_git_delivery(self):
        schema = util.model_output_schema(goals.BODY_SCHEMA)["properties"]["git_delivery"]
        util.validate_schema(None, schema)
        self.assertIsNone(delivery.requirement({"git_delivery": None}))
        self.assertIn("null", schema["type"])

    def test_null_delivery_renders_like_an_ordinary_plan_without_delivery(self):
        plan = body()
        state = {
            "status": "AWAITING_GOAL_APPROVAL",
            "goal_contract": {"revision": 1, "hash": "hash", "body": plan, "approval_status": "pending"},
        }
        expected = lifecycle.render(state)
        plan["git_delivery"] = None
        self.assertEqual(expected, lifecycle.render(state))

    def test_plan_schema_and_display_preserve_delivery_authority(self):
        plan = body()
        plan["git_delivery"] = {"kind": "atomic_commit", "message": "Add JSON export"}
        util.validate_schema(plan, goals.BODY_SCHEMA)
        shown = lifecycle.render(
            {
                "status": "AWAITING_GOAL_APPROVAL",
                "goal_contract": {"revision": 1, "hash": "hash", "body": plan, "approval_status": "pending"},
            }
        )
        self.assertIn("Git delivery", shown)
        self.assertIn("Add JSON export", shown)


class DeliveryReviewTests(unittest.TestCase):
    def test_checked_candidate_is_committed_before_independent_review_and_proof_is_refreshed(self):
        state = {"goal_contract": {"body": {"git_delivery": {"kind": "atomic_commit", "message": "Deliver"}}}}
        order = []
        with (
            patch("autocode_regression.before_review", side_effect=lambda *a: order.append("proof")) as proof,
            patch("autocode_regression.required", return_value=True),
            patch("autocode_regression.complete", return_value=True),
            patch("autocode_source_scope.snapshot", return_value={"revision": "checked"}),
            patch("autocode_git_delivery.prepare", side_effect=lambda *a: order.append("commit") or True) as commit,
        ):
            result.before_review(state, "tester", Path("/workspace"), Path("/run"))
        self.assertEqual(["proof", "commit", "proof"], order)
        commit.assert_called_once()
        self.assertEqual(2, proof.call_count, "A commit changes source identity and needs a new runner proof")

    def test_failing_or_absent_regression_proof_cannot_trigger_early_delivery(self):
        state = {"goal_contract": {"body": {"git_delivery": {"kind": "atomic_commit", "message": "Deliver"}}}}
        for required, passed in ((True, False), (False, True)):
            with (
                self.subTest(required=required, passed=passed),
                patch("autocode_regression.before_review"),
                patch("autocode_regression.required", return_value=required),
                patch("autocode_regression.complete", return_value=passed),
                patch("autocode_source_scope.snapshot", return_value={"revision": "checked"}),
                patch("autocode_git_delivery.prepare") as commit,
            ):
                result.before_review(state, "tester", Path("/workspace"), Path("/run"))
                commit.assert_not_called()


class AtomicDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        (self.root / ".gitignore").write_text(".autocode/\n")
        (self.root / "app.py").write_text("old\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.parent = self.git("rev-parse", "HEAD")
        self.run = self.root / ".autocode/runs/test"
        self.run.mkdir(parents=True)
        plan = body()
        plan["git_delivery"] = {"kind": "atomic_commit", "message": "Deliver the feature"}
        plan["milestones"] = [
            {
                "id": "M1",
                "objective": "Feature",
                "acceptance_criteria": ["C1"],
                "affected_paths": ["app.py", "test_app.py"],
            }
        ]
        contract = {"task_id": "task", "revision": 1, "body": plan}
        contract["hash"] = util.digest(contract)
        event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(contract)}
        contract.update(approval_status="approved", approval_event=event, origin="draft_plan")
        self.state = {
            "version": 3,
            "task_id": "task",
            "workspace": str(self.root),
            "run_dir": str(self.run),
            "base_commit": self.parent,
            "goal_contract": contract,
            "user_events": [event],
            "workflow": {"kind": "build"},
            "settings": {},
            "status": "RUNNING",
            "iteration": 1,
        }
        (self.root / "app.py").write_text("new\n")
        (self.root / "test_app.py").write_text("tests\n")
        self.current = scope.snapshot(self.root, self.state)

    def git(self, *args):
        proc = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    def test_timeout_in_preparation_rebuilds_once_under_index_protection(self):
        wait = delivery.processes.wait
        attempts = []

        def expire(child, seconds):
            code, expired, receipt = wait(child, seconds)
            if "update-index" in child.args:
                attempts.append((self.root / ".git/index.lock").exists())
                expired = len(attempts) == 1
            return code, expired, receipt

        with patch.object(delivery.processes, "wait", expire):
            self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        self.assertEqual([True, True], attempts)
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_timeout_never_retries_a_commit_even_if_the_prepared_receipt_disappears(self):
        wait = delivery.processes.wait
        commits = []

        def expire(child, seconds):
            code, expired, receipt = wait(child, seconds)
            if "commit" in child.args:
                commits.append(child.pid)
                (self.run / "git-delivery.json").unlink()
                expired = True
            return code, expired, receipt

        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        with patch.object(delivery.processes, "wait", expire), self.assertRaisesRegex(ValueError, "HEAD="):
            delivery.prepare(self.state, self.root, self.current)
        self.assertEqual(1, len(commits))

    def test_timeout_after_publication_finishes_once_without_replaying_hooks(self):
        hook = self.root / ".git/hooks/post-commit"
        hook.write_text("#!/bin/sh\necho called >> .autocode/hooks\n")
        hook.chmod(0o755)
        wait = delivery.processes.wait

        def expire(child, seconds):
            code, expired, receipt = wait(child, seconds)
            return code, expired or "commit" in child.args, receipt

        with patch.object(delivery.processes, "wait", expire):
            self.assertTrue(delivery.prepare(self.state, self.root, self.current))
            after = scope.snapshot(self.root, self.state)
            self.assertTrue(delivery.ready(self.state, after))
            self.state["validation"] = {"source_revision": after["revision"]}
            self.assertFalse(delivery.prepare(self.state, self.root, after))
        self.assertEqual("called\n", (self.root / ".autocode/hooks").read_text())
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))

    def test_timeout_with_unknown_hook_effects_pauses_without_replay(self):
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\necho called >> .autocode/hooks\nexit 1\n")
        hook.chmod(0o755)
        wait = delivery.processes.wait

        def expire(child, seconds):
            code, expired, receipt = wait(child, seconds)
            return code, expired or "commit" in child.args, receipt

        with patch.object(delivery.processes, "wait", expire):
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, f"HEAD={self.parent}.*prepared.*git status"):
                    delivery.prepare(self.state, self.root, self.current)
        self.assertEqual("called\n", (self.root / ".autocode/hooks").read_text())
        self.assertFalse(delivery.ready(self.state, self.current))

    def test_delivery_is_one_atomic_commit_and_requires_fresh_validation(self):
        self.assertFalse(delivery.ready(self.state, self.current))
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        after = scope.snapshot(self.root, self.state)
        self.assertNotEqual(self.current["revision"], after["revision"])
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual(
            {"app.py", "test_app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertTrue(delivery.ready(self.state, after))
        self.assertEqual([], util.read(self.run / "git-delivery.json")["reconciled_commits"])
        self.state["validation"] = {"source_revision": after["revision"]}
        self.assertFalse(delivery.prepare(self.state, self.root, after))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        (self.root / "app.py").write_text("changed after delivery\n")
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        with self.assertRaisesRegex(ValueError, "changed"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))

    def test_delivery_stages_exact_file_names_without_a_large_pathspec(self):
        # Include plenty of unchanged tracked files and a new literal approved name.
        (self.root / "app.py").write_text("old\n")
        (self.root / "test_app.py").unlink()
        (self.root / "fixtures").mkdir()
        for index in range(130):
            (self.root / "fixtures" / f"{index:03}.txt").write_text(f"File {index}\n")
        self.git("add", "fixtures")
        self.git("commit", "-qm", "Fixtures")
        self.parent = self.git("rev-parse", "HEAD")
        self.state["base_commit"] = self.parent
        (self.root / "app.py").write_text("new\n")
        (self.root / "test_app.py").write_text("tests\n")
        self.current = scope.snapshot(self.root, self.state)
        real = delivery.git

        def bounded_pathspec(workspace, *args, **options):
            if "--pathspec-from-file=-" in args:
                self.fail("Large inventory passed to Git's pathspec matcher")
            return real(workspace, *args, **options)

        with patch.object(delivery, "git", side_effect=bounded_pathspec):
            self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        self.assertEqual("app.py\ntest_app.py", self.git("diff", "--name-only", self.parent, "HEAD"))
        self.assertEqual("", self.git("status", "--porcelain"))

    def revised(self, **changes):
        """The plan revised and approved again after delivery, with ``changes`` to its body."""
        plan = copy.deepcopy(self.state["goal_contract"]["body"])
        plan.update(changes)
        contract = {"task_id": "task", "revision": 2, "body": plan}
        contract["hash"] = util.digest(contract)
        event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(contract)}
        contract.update(approval_status="approved", approval_event=event, origin="revise_plan")
        self.state["goal_contract"] = contract
        self.state["user_events"].append(event)

    def test_a_revision_keeping_the_delivery_rebinds_the_committed_receipt_without_another_commit(self):
        # A live run revised only its verification commands after delivery; the receipt's plan hash no longer
        # matched, nothing reconciled it, and every resume paused at the completion gate again.
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        after = scope.snapshot(self.root, self.state)
        first = util.read(self.run / "git-delivery.json")
        criteria = copy.deepcopy(self.state["goal_contract"]["body"]["acceptance_criteria"])
        criteria[0]["verification_method"] = "TZ=UTC " + criteria[0]["verification_method"]
        self.revised(acceptance_criteria=criteria)
        self.assertFalse(delivery.ready(self.state, after))
        self.assertTrue(delivery.prepare(self.state, self.root, after))
        receipt = util.read(self.run / "git-delivery.json")
        self.assertEqual(self.state["goal_contract"]["hash"], receipt["contract_hash"])
        self.assertEqual(first["commit"], receipt["commit"])
        self.assertEqual([first["contract_hash"]], receipt["rebound_from"])
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertTrue(delivery.ready(self.state, after))

    def test_a_revision_changing_the_delivery_or_a_source_changed_after_it_still_refuses(self):
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        after = scope.snapshot(self.root, self.state)
        original = copy.deepcopy(self.state)
        self.revised(git_delivery={"kind": "atomic_commit", "message": "Another message"})
        with self.assertRaisesRegex(ValueError, "plan changed"):
            delivery.prepare(self.state, self.root, after)
        self.state = original
        self.revised(scope_exclusions=["Nothing else"])
        (self.root / "app.py").write_text("changed after delivery\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))

    def test_an_approved_scope_revision_rebinds_when_delivered_source_and_diff_stay_within_scope(self):
        # Adding an unchanged tracked file changes source_paths without changing HEAD, file hashes, revision
        # or commit tree: keep the commit, record the revised snapshot and old hash, and require fresh validation.
        # Removing a delivered file, changing bytes, staging a change or changing the spec each prevents reuse.
        (self.root / "app.py").write_text("old\n")
        (self.root / "test_app.py").unlink()
        (self.root / "README.md").write_text("unchanged\n")
        self.git("add", "README.md", "app.py")
        self.git("commit", "-qm", "track readme")
        self.parent = self.git("rev-parse", "HEAD")
        self.state["base_commit"] = self.parent
        (self.root / "app.py").write_text("new\n")
        (self.root / "test_app.py").write_text("tests\n")
        self.current = scope.snapshot(self.root, self.state)

        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        after = scope.snapshot(self.root, self.state)
        first = util.read(self.run / "git-delivery.json")
        self.state["validation"] = {"source_revision": after["revision"], "contract_hash": first["contract_hash"]}
        saved_state = copy.deepcopy(self.state)

        milestones = copy.deepcopy(self.state["goal_contract"]["body"]["milestones"])
        milestones[0]["affected_paths"] = ["README.md", "app.py", "test_app.py"]
        self.revised(milestones=milestones)
        widened = scope.snapshot(self.root, self.state)
        self.assertNotEqual(first["delivered_source"]["source_paths"], widened["source_paths"])
        self.assertFalse(delivery.ready(self.state, widened))
        self.assertTrue(delivery.prepare(self.state, self.root, widened))
        rebound = util.read(self.run / "git-delivery.json")
        self.assertEqual(first["commit"], rebound["commit"])
        self.assertEqual(widened, rebound["delivered_source"])
        self.assertEqual(self.state["goal_contract"]["hash"], rebound["contract_hash"])
        self.assertEqual([first["contract_hash"]], rebound["rebound_from"])
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertTrue(delivery.ready(self.state, widened))
        # Validation from the old revision does not satisfy the rebound plan until revalidated.
        self.assertTrue(delivery.prepare(self.state, self.root, widened))
        self.state["validation"] = {
            "source_revision": widened["revision"],
            "contract_hash": self.state["goal_contract"]["hash"],
        }
        self.assertFalse(delivery.prepare(self.state, self.root, widened))

        def reset_to_initial_delivery():
            self.state = copy.deepcopy(saved_state)
            util.atomic_json(self.run / "git-delivery.json", first)
            self.git("restore", "--staged", "--worktree", ".")

        # 1) Removing a delivered file from scope prevents reuse.
        reset_to_initial_delivery()
        narrow = copy.deepcopy(self.state["goal_contract"]["body"]["milestones"])
        narrow[0]["affected_paths"] = ["app.py"]
        self.revised(milestones=narrow)
        narrowed = scope.snapshot(self.root, self.state)
        self.assertEqual(first["delivered_source"]["revision"], narrowed["revision"])
        with self.assertRaisesRegex(ValueError, "plan changed"):
            delivery.prepare(self.state, self.root, narrowed)

        # 2) Changing a file's bytes prevents reuse.
        reset_to_initial_delivery()
        self.revised(milestones=copy.deepcopy(milestones))
        (self.root / "README.md").write_text("edited\n")
        with self.assertRaisesRegex(ValueError, "plan changed"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))

        # 3) Staging a change (even while restoring worktree bytes) prevents reuse.
        reset_to_initial_delivery()
        self.revised(milestones=copy.deepcopy(milestones))
        (self.root / "README.md").write_text("staged\n")
        self.git("add", "README.md")
        (self.root / "README.md").write_text("unchanged\n")
        with self.assertRaisesRegex(ValueError, "plan changed"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))

        # 4) Changing the delivery spec prevents reuse.
        reset_to_initial_delivery()
        self.revised(
            milestones=copy.deepcopy(milestones),
            git_delivery={"kind": "atomic_commit", "message": "Changed commit message"},
        )
        with self.assertRaisesRegex(ValueError, "plan changed"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))

    def test_the_bugfix_workflow_delivers_like_the_ordinary_build_workflow(self):
        self.state["workflow"] = {"kind": "bugfix"}
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        after = scope.snapshot(self.root, self.state)
        self.assertTrue(delivery.ready(self.state, after))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))

    def builder_commit(self, message="Builder committed its change"):
        before = scope.snapshot(self.root, self.state)
        self.git("add", ".")
        self.git("commit", "-qm", message)
        after = scope.snapshot(self.root, self.state)
        base = self.run / ("builder-" + str(len(self.state.get("stages", []))))
        util.atomic_json(base.with_suffix(".before.json"), before)
        util.atomic_json(base.with_suffix(".after.json"), after)
        self.state.setdefault("stages", []).append(
            {
                "stage": "builder",
                "exit_code": 0,
                "contract_hash": self.state["goal_contract"]["hash"],
                "source_revision": after["revision"],
                "before_ref": str(base.with_suffix(".before.json")),
                "after_ref": str(base.with_suffix(".after.json")),
            }
        )
        return after["head"]

    def recorded_follow_up(self, text, committed=False):
        before = scope.snapshot(self.root, self.state)
        (self.root / "app.py").write_text(text)
        if committed:
            self.git("add", ".")
            self.git("commit", "-qm", "Builder committed its follow-up")
        after = scope.snapshot(self.root, self.state)
        base = self.run / ("builder-" + str(len(self.state.get("stages", []))))
        util.atomic_json(base.with_suffix(".before.json"), before)
        util.atomic_json(base.with_suffix(".after.json"), after)
        self.state.setdefault("stages", []).append(
            {
                "stage": "builder",
                "exit_code": 0,
                "contract_hash": self.state["goal_contract"]["hash"],
                "source_revision": after["revision"],
                "before_ref": str(base.with_suffix(".before.json")),
                "after_ref": str(base.with_suffix(".after.json")),
            }
        )
        return after

    def test_builder_commit_is_reconciled_into_the_approved_atomic_delivery(self):
        self.state["workflow"] = {"kind": "bugfix"}
        self.state["task_branch"] = self.git("symbolic-ref", "--short", "HEAD")
        builder = self.builder_commit()
        checked = scope.snapshot(self.root, self.state)
        self.assertTrue(delivery.prepare(self.state, self.root, checked))
        after = scope.snapshot(self.root, self.state)
        self.assertEqual(checked["files"], after["files"])
        self.assertTrue(delivery.ready(self.state, after))
        self.assertNotEqual(builder, after["head"])
        self.assertEqual(self.parent, self.git("rev-parse", "HEAD^"))
        self.assertEqual("Deliver the feature", self.git("log", "-1", "--format=%s"))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual("", self.git("status", "--porcelain"))
        receipt = util.read(self.run / "git-delivery.json")
        self.assertEqual([builder], receipt["reconciled_commits"])
        self.assertEqual(checked, receipt["tested_source"])
        self.state["validation"] = {"source_revision": after["revision"]}
        self.assertFalse(delivery.prepare(self.state, self.root, after))

    def test_multiple_witnessed_builder_commits_are_delivered_as_one(self):
        first = self.builder_commit()
        (self.root / "app.py").write_text("second change\n")
        second = self.builder_commit("Builder follow-up")
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual("second change\n", (self.root / "app.py").read_text())
        self.assertEqual([first, second], util.read(self.run / "git-delivery.json")["reconciled_commits"])

    def test_a_merge_within_a_builder_attempt_is_preserved(self):
        (self.root / "test_app.py").unlink()
        self.builder_commit()
        branch = self.git("symbolic-ref", "--short", "HEAD")
        self.git("checkout", "-qb", "side", self.parent)
        (self.root / "test_app.py").write_text("tests\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Side change")
        self.git("checkout", "-q", branch)
        self.git("merge", "--no-ff", "-qm", "Builder merged another branch", "side")
        after = scope.snapshot(self.root, self.state)
        row = self.state["stages"][0]
        util.atomic_json(Path(row["after_ref"]), after)
        row["source_revision"] = after["revision"]
        with self.assertRaisesRegex(ValueError, "Builder"):
            delivery.prepare(self.state, self.root, after)
        self.assertEqual(after["head"], self.git("rev-parse", "HEAD"))
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_unwitnessed_or_unsafe_head_changes_are_preserved(self):
        builder = self.builder_commit()
        original = copy.deepcopy(self.state)
        for kind in (
            "missing",
            "reviewer",
            "wrong_plan",
            "rejected",
            "report_only",
            "stale",
            "outside_run",
            "tampered",
            "dirty",
            "hidden_dirty",
            "staged",
            "diverged",
            "wrong_branch",
            "missing_base",
            "head_before_base",
            "missing_capture",
            "symlink_capture",
        ):
            with self.subTest(kind=kind):
                self.state = copy.deepcopy(original)
                row = self.state["stages"][0]
                after_path = Path(row["after_ref"])
                after_bytes = after_path.read_bytes()
                if kind == "missing":
                    self.state["stages"] = []
                elif kind == "reviewer":
                    row["stage"] = "tester"
                elif kind == "wrong_plan":
                    row["contract_hash"] = "another plan"
                elif kind in ("rejected", "report_only"):
                    row[kind] = True
                elif kind == "stale":
                    row["source_revision"] = "old source"
                elif kind == "outside_run":
                    row["before_ref"] = str(self.root / ".autocode/outside.json")
                    util.atomic_json(Path(row["before_ref"]), util.read(original["stages"][0]["before_ref"]))
                elif kind == "missing_capture":
                    row["before_ref"] = str(self.run / "missing.json")
                elif kind == "symlink_capture":
                    link = self.run / "linked.json"
                    link.symlink_to(row["before_ref"])
                    row["before_ref"] = str(link)
                elif kind == "tampered":
                    altered = util.read(after_path)
                    altered["files"]["app.py"] = "fabricated"
                    util.atomic_json(after_path, altered)
                elif kind in ("dirty", "hidden_dirty"):
                    if kind == "hidden_dirty":
                        self.git("update-index", "--assume-unchanged", "app.py")
                    (self.root / "app.py").write_text("outside the recorded commit\n")
                elif kind == "staged":
                    (self.root / "app.py").write_text("staged external change\n")
                    self.git("add", "app.py")
                elif kind == "wrong_branch":
                    self.state["task_branch"] = "autocode/another-task"
                elif kind == "missing_base":
                    self.state["base_commit"] = None
                elif kind == "head_before_base":
                    self.state["base_commit"] = self.git(
                        "commit-tree", "HEAD^{tree}", "-p", builder, "-m", "later base"
                    )
                else:
                    self.state["base_commit"] = self.git(
                        "commit-tree", "HEAD^{tree}", "-p", self.parent, "-m", "unrelated base"
                    )
                before = self.git("status", "--porcelain")
                with self.assertRaisesRegex(ValueError, "Builder"):
                    delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
                self.assertEqual(builder, self.git("rev-parse", "HEAD"))
                self.assertEqual(before, self.git("status", "--porcelain"))
                self.assertFalse((self.run / "git-delivery.json").exists())
                after_path.write_bytes(after_bytes)
                self.git("update-index", "--no-assume-unchanged", "app.py")
                self.git("restore", "--staged", "--worktree", ".")
                (self.root / ".autocode/outside.json").unlink(missing_ok=True)
                (self.run / "linked.json").unlink(missing_ok=True)

    def test_a_commit_between_builder_attempts_is_not_attributed_to_the_builder(self):
        self.builder_commit()
        (self.root / "app.py").write_text("external commit\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Other developer")
        (self.root / "app.py").write_text("Builder follow-up\n")
        head = self.builder_commit()
        with self.assertRaises(ValueError):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertEqual("3", self.git("rev-list", "--count", self.parent + "..HEAD"))

    def test_committed_out_of_scope_work_cannot_disappear_from_the_delivery_diff(self):
        (self.root / "outside.txt").write_text("unapproved\n")
        head = self.builder_commit()
        with self.assertRaisesRegex(ValueError, "approved affected paths"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertEqual("unapproved\n", (self.root / "outside.txt").read_text())

    def test_failed_hook_restores_the_builder_head_and_keeps_its_tree(self):
        head = self.builder_commit()
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "Git delivery refused"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assertEqual("new\n", (self.root / "app.py").read_text())
        self.assertFalse((self.root / ".git/index.lock").exists())

    def test_a_hook_that_advances_head_cannot_authenticate_reconciled_delivery(self):
        self.builder_commit()
        hook = self.root / ".git/hooks/post-commit"
        hook.write_text(
            "#!/bin/sh\n"
            "hook_commit=$(git commit-tree 'HEAD^{tree}' -p HEAD -m 'Hook advanced HEAD') || exit 1\n"
            'git update-ref HEAD "$hook_commit"\n'
        )
        hook.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "unexpectedly"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        self.assertEqual("prepared", util.read(self.run / "git-delivery.json")["phase"])
        self.assertFalse((self.root / ".git/index.lock").exists())

    def test_clean_crlf_checkouts_keep_parent_blobs_and_do_not_widen_delivery_scope(self):
        (self.root / ".gitattributes").write_text("*.note text=auto eol=crlf\n*.cmd text eol=crlf\n")
        docs = self.root / "other"
        docs.mkdir()
        note = docs / "release note.note"
        script = docs / "run.cmd"
        for path in (note, script):
            path.write_bytes(b"original\r\n")
        script.chmod(0o755)
        self.git("add", ".gitattributes", "other")
        self.git("commit", "-qm", "Set checkout line endings")
        self.parent = self.state["base_commit"] = self.git("rev-parse", "HEAD")
        for change in ("content", "mode"):
            with self.subTest(change=change):
                if change == "content":
                    note.write_bytes(b"other\r\n")
                else:
                    script.chmod(0o644)
                with self.assertRaisesRegex(ValueError, "approved affected paths"):
                    delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
                self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))
                note.write_bytes(b"original\r\n")
                script.chmod(0o755)
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        self.assertEqual("app.py\ntest_app.py", self.git("diff", "--name-only", self.parent, "HEAD"))
        self.assertEqual(b"original\r\n", note.read_bytes())
        self.assertEqual(b"original\n", trees.git(self.root, "show", "HEAD:other/release note.note"))

    def _seed_editor_settings(self):
        (self.root / "app.py").write_text("old\n")
        (self.root / "test_app.py").unlink()
        settings = self.root / ".vscode"
        settings.mkdir()
        (settings / "settings.json").write_text("shared settings\n")
        (settings / "launch.json").write_text("shared launch\n")
        (settings / "keybindings.json").write_text("shared keybindings\n")
        (settings / "launch.json").chmod(0o755)
        self.git("add", ".vscode")
        self.git("commit", "-qm", "Track editor settings")
        self.parent = self.git("rev-parse", "HEAD")
        self.state["base_commit"] = self.parent
        (self.root / "app.py").write_text("new\n")
        (self.root / "test_app.py").write_text("tests\n")
        return settings

    def test_delivery_retains_tracked_editor_settings_at_parent_bytes(self):
        settings = self._seed_editor_settings()
        (settings / "settings.json").write_text("local edit\n")
        (settings / "keybindings.json").unlink()
        (settings / "extensions.json").write_text("local only\n")
        editor_tree = self.git("ls-tree", "-r", self.parent, "--", ".vscode")
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        self.assertEqual(editor_tree, self.git("ls-tree", "-r", "HEAD", "--", ".vscode"))
        self.assertEqual("app.py\ntest_app.py", self.git("diff", "--name-only", self.parent, "HEAD"))
        self.assertEqual("local edit\n", (settings / "settings.json").read_text())
        self.assertFalse((settings / "keybindings.json").exists())
        self.assertEqual("local only\n", (settings / "extensions.json").read_text())

    def test_delivery_refuses_a_staged_editor_settings_change(self):
        settings = self._seed_editor_settings()
        (settings / "settings.json").write_text("staged edit\n")
        self.git("add", ".vscode/settings.json")
        index = (self.root / ".git/index").read_bytes()
        with self.assertRaisesRegex(ValueError, "Staged work must be reconciled"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(index, (self.root / ".git/index").read_bytes())
        self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))

    def test_tracked_bytecode_caches_are_not_unapproved_delivery_changes(self):
        # A repository that ever committed __pycache__ files (the live bugfix fixture did) must
        # not have them counted as out-of-scope source changes: the inventory treats bytecode
        # caches as non-source, so an untouched and a rebuilt cache both stay invisible.
        (self.root / "app.py").write_text("old\n")
        (self.root / "test_app.py").unlink()
        caches = self.root / "__pycache__"
        caches.mkdir()
        (caches / "app.cpython-314.pyc").write_bytes(b"cache one")
        (caches / "util.cpython-314.pyc").write_bytes(b"cache two")
        self.git("add", "-f", "__pycache__")
        self.git("commit", "-qm", "fixture tracked bytecode caches")
        self.parent = self.git("rev-parse", "HEAD")
        self.state["base_commit"] = self.parent
        (self.root / "app.py").write_text("new\n")
        (self.root / "test_app.py").write_text("tests\n")
        (caches / "app.cpython-314.pyc").write_bytes(b"cache one rebuilt")
        self.current = scope.snapshot(self.root, self.state)
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        after = scope.snapshot(self.root, self.state)
        self.assertTrue(delivery.ready(self.state, after))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        # The delivered tree is the checked source inventory, which never carries bytecode
        # caches: the same commit lands the approved source change and drops the caches from
        # the tree while their bytes stay on disk for the person.
        self.assertEqual(
            {
                "app.py",
                "test_app.py",
                "__pycache__/app.cpython-314.pyc",
                "__pycache__/util.cpython-314.pyc",
            },
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertEqual(b"cache one rebuilt", (caches / "app.cpython-314.pyc").read_bytes())
        self.assertEqual(b"cache two", (caches / "util.cpython-314.pyc").read_bytes())

    def test_the_other_workflows_stay_refused(self):
        for kind in ("design", "review", "discuss"):
            with self.subTest(allowed=kind):
                saved = copy.deepcopy(self.state)
                self.state["workflow"] = {"kind": kind}
                if kind == "discuss":
                    self.state["task"] = "Write the findings to app.py"
                self.assertTrue(delivery.prepare(self.state, self.root, self.current))
                after = scope.snapshot(self.root, self.state)
                self.assertTrue(delivery.ready(self.state, after))
                self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
                self.git("reset", "--hard", self.parent)
                (self.run / "git-delivery.json").unlink()
                (self.root / "app.py").write_text("new\n")
                (self.root / "test_app.py").write_text("tests\n")
                self.state = saved

        refused_cases = (
            ("review_only", {"workflow": {"kind": "review"}, "settings": {"review_only": True}}, "Review only"),
            (
                "read_only_discuss",
                {"workflow": {"kind": "discuss"}, "task": "Explain why app.py exists without changing any files"},
                "read-only discussion",
            ),
            (
                "glm_final_audit_v2",
                {"workflow": {"kind": "build"}, "settings": {"workflow": {"mode": "glm_final_audit_v2"}}},
                "Atomic Git delivery requires",
            ),
            ("unknown_workflow", {"workflow": {"kind": "unknown_kind"}}, "Atomic Git delivery requires"),
        )
        for label, overrides, expected in refused_cases:
            with self.subTest(refused=label):
                saved = copy.deepcopy(self.state)
                self.state.update(copy.deepcopy(overrides))
                with self.assertRaisesRegex(ValueError, expected):
                    delivery.prepare(self.state, self.root, self.current)
                self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))
                self.state = saved

    def test_design_atomic_delivery_completes_without_pausing_and_policy_parity_holds(self):
        """#4432: design atomic delivery completes cleanly; validate_body, report-check, and normalize agree."""
        import json as _json

        import autocode_report_check as report_check
        import autocode_requirements_report as requirements_report

        # 1) Full design workflow completion through completion_result.apply: first pass commits and refreshes
        # validation, second pass completes TASK_COMPLETE without pausing at PAUSED_COMPLETION_GATE.
        self.state["workflow"] = {"kind": "design", "source": "user", "reason": "Named by user"}
        callbacks = {
            name: Mock(return_value=False)
            for name in (
                "logical_completion_ready",
                "regression_required",
                "require_visual_completion",
                "prepare_progressive_completion",
                "blocking_entries",
                "ledger_rejection",
                "missing_human_reviews",
                "regression_rejection",
                "completion_rejection",
                "milestones_enabled",
                "accept_milestone",
                "record_decision",
                "save_record",
            )
        }
        callbacks.update(
            native_calls=lambda: None,
            completion_ready=lambda *_: True,
            regression_complete=lambda *a, **k: True,
            commit_fields=self.state.update,
            now=lambda: "2026-12-03T00:00:00Z",
            paused=util.Paused,
        )
        self.assertTrue(
            result.apply(self.state, self.current, {}, {"status": "COMPLETE"}, self.root, modern=True, **callbacks)
        )
        self.assertEqual("tester", self.state["next_stage"])
        committed = scope.snapshot(self.root, self.state)
        self.state["validation"] = {"source_revision": committed["revision"]}
        self.assertFalse(
            result.apply(self.state, committed, {}, {"status": "COMPLETE"}, self.root, modern=True, **callbacks)
        )
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))

        # 2) validate_body and report-check both refuse --review-only / read-only discuss / unbacked prose,
        # while allowing design atomic delivery.
        design_plan = copy.deepcopy(self.state["goal_contract"]["body"])
        design_plan.pop("source_trace", None)
        lifecycle.validate_body(
            {"workflow": {"kind": "design"}, "settings": {}, "workspace": str(self.root)},
            design_plan,
            origin="draft_plan",
        )
        ro_state = {"workflow": {"kind": "review"}, "settings": {"review_only": True}, "workspace": str(self.root)}
        with self.assertRaisesRegex(ValueError, "Review only"):
            lifecycle.validate_body(ro_state, design_plan, origin="draft_plan")
        spec = report_check.build_spec(stage="draft_plan", workspace=self.root, schema={}, state=ro_state)
        errors = report_check.check_report(_json.dumps({"contract": design_plan}), spec=spec)
        self.assertTrue(any("Review only" in err for err in errors), errors)

        unbacked = copy.deepcopy(design_plan)
        unbacked["git_delivery"] = None
        unbacked["technical_approach"] = ["Land the design doc in one atomic commit."]
        with self.assertRaisesRegex(ValueError, "structured git_delivery authority"):
            lifecycle.validate_body(
                {"workflow": {"kind": "design"}, "settings": {}, "workspace": str(self.root)},
                unbacked,
                origin="draft_plan",
            )
        prose_spec = report_check.build_spec(
            stage="draft_plan",
            workspace=self.root,
            schema={},
            state={"workflow": {"kind": "design"}, "settings": {}, "workspace": str(self.root)},
        )
        prose_errors = report_check.check_report(_json.dumps({"contract": unbacked}), spec=prose_spec)
        self.assertTrue(any("structured git_delivery authority" in err for err in prose_errors), prose_errors)

        # 3) Rule 8 zero-call normalizations in requirements_report.normalize.
        ro_record = {"stage": "draft_plan"}
        ro_norm = requirements_report.normalize({"contract": copy.deepcopy(design_plan)}, ro_state, {}, ro_record)
        self.assertIsNone(ro_norm["contract"]["git_delivery"])
        self.assertIn("contract.git_delivery", ro_record["defaulted_fields"])

        disc_state = {
            "workflow": {"kind": "discuss", "source": "user"},
            "task": "Explain how app.py works without changing files",
            "settings": {},
        }
        disc_record = {"stage": "draft_plan"}
        disc_norm = requirements_report.normalize({"contract": copy.deepcopy(design_plan)}, disc_state, {}, disc_record)
        self.assertIsNone(disc_norm["contract"]["git_delivery"])
        self.assertIn("contract.git_delivery", disc_record["defaulted_fields"])

        req_record = {"stage": "requirements_gather"}
        req_norm = requirements_report.normalize(
            {"job": "build", "task_kind": "build"},
            {"workflow": {"kind": "bugfix", "source": "user"}, "settings": {}},
            {},
            req_record,
        )
        self.assertEqual("bugfix", req_norm["job"])
        self.assertEqual("bugfix", req_norm["task_kind"])
        # "publish" follow-ups are never overwritten by user-pinned workflow normalization.
        pub_norm = requirements_report.normalize(
            {"job": "publish"},
            {"workflow": {"kind": "design", "source": "user"}, "settings": {}},
            {},
            {"stage": "requirements_gather"},
        )
        self.assertEqual("publish", pub_norm["job"])

    def test_preexisting_or_staged_or_out_of_scope_work_is_preserved_and_refused(self):
        for kind in ("initial_dirty", "staged", "outside", "unapproved"):
            with self.subTest(kind=kind):
                saved = copy.deepcopy(self.state)
                if kind == "initial_dirty":
                    self.state["base_commit"] = self.git(
                        "commit-tree", "HEAD^{tree}", "-p", self.parent, "-m", "launch snapshot"
                    )
                elif kind == "staged":
                    (self.root / "app.py").write_text("stale staged bytes\n")
                    self.git("add", "app.py")
                    (self.root / "app.py").write_text("new\n")
                elif kind == "outside":
                    (self.root / "other.txt").write_text("unrelated\n")
                else:
                    self.state["user_events"] = []
                before = self.git("status", "--porcelain")
                with self.assertRaises(ValueError):
                    delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
                self.assertEqual(before, self.git("status", "--porcelain"))
                self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))
                self.state = saved
                self.git("restore", "--staged", ".")
                (self.root / "other.txt").unlink(missing_ok=True)

    def test_a_failing_existing_hook_blocks_delivery_and_keeps_source_and_index(self):
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        before = self.git("status", "--porcelain")
        with self.assertRaises(ValueError):
            delivery.prepare(self.state, self.root, self.current)
        self.assertEqual(before, self.git("status", "--porcelain"))
        self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))
        self.assertFalse(delivery.ready(self.state, self.current))
        self.assertFalse((self.root / ".git/index.lock").exists())

    def test_changed_hook_source_or_receipt_never_authenticates_completion(self):
        hook = self.root / ".git/hooks/post-commit"
        hook.write_text("#!/bin/sh\nprintf 'hook changed source\\n' > app.py\n")
        hook.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "hook"):
            delivery.prepare(self.state, self.root, self.current)
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        self.assertIn("hook changed source", (self.root / "app.py").read_text())
        receipt = self.run / "git-delivery.json"
        receipt.write_text("{}")
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_another_git_writer_lock_is_preserved(self):
        lock = self.root / ".git/index.lock"
        lock.write_text("other writer")
        with self.assertRaises(OSError):
            delivery.prepare(self.state, self.root, self.current)
        self.assertEqual("other writer", lock.read_text())
        self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))

    def test_crash_after_commit_recovers_receipt_without_another_commit(self):
        delivery.prepare(self.state, self.root, self.current)
        head = self.git("rev-parse", "HEAD")
        self.state.pop("git_delivery")
        self.state["validation"] = None
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_terminal_application_routes_to_validation_after_delivery_and_never_claims_done_early(self):
        callbacks = {
            name: Mock(return_value=False)
            for name in (
                "logical_completion_ready",
                "regression_required",
                "require_visual_completion",
                "prepare_progressive_completion",
                "blocking_entries",
                "ledger_rejection",
                "missing_human_reviews",
                "regression_rejection",
                "completion_rejection",
                "milestones_enabled",
                "accept_milestone",
                "record_decision",
                "save_record",
            )
        }
        callbacks.update(
            native_calls=lambda: None,
            completion_ready=lambda *_: True,
            regression_complete=lambda *a, **k: True,
            commit_fields=self.state.update,
            now=lambda: "now",
            paused=util.Paused,
        )
        handled = result.apply(
            self.state, self.current, {}, {"status": "COMPLETE"}, self.root, modern=True, **callbacks
        )
        self.assertTrue(handled)
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("tester", self.state["next_stage"])
        self.assertNotIn("completed_at", self.state)
        self.assertNotIn("final_decision", self.state)
        callbacks["save_record"].assert_called_once()

    def test_ac1_benign_staged_index_delivered(self):
        self.git("add", "app.py", "test_app.py")
        self.assertEqual({"app.py", "test_app.py"}, set(self.git("diff", "--cached", "--name-only").splitlines()))
        self.assertEqual("", self.git("diff", "--name-only"))
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual(
            {"app.py", "test_app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_ac2_hostile_staged_work_still_refuses(self):
        for kind in ("outside", "stale"):
            with self.subTest(kind=kind):
                if kind == "outside":
                    (self.root / "other.txt").write_text("unrelated\n")
                    self.git("add", "other.txt")
                    (self.root / "other.txt").unlink()
                else:
                    (self.root / "app.py").write_text("stale\n")
                    self.git("add", "app.py")
                    (self.root / "app.py").write_text("new\n")
                before = self.git("status", "--porcelain")
                with self.assertRaisesRegex(ValueError, "Staged work must be reconciled before atomic Git delivery"):
                    delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
                self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))
                self.assertEqual(before, self.git("status", "--porcelain"))
                self.git("restore", "--staged", ".")

    def test_ac3_redelivery_after_autocode_followup(self):
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        first = self.git("rev-parse", "HEAD")
        self.recorded_follow_up("followup\n")
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual("1", self.git("rev-list", "--count", first + "..HEAD"))
        self.assertEqual(first, self.git("rev-parse", "HEAD^"))
        carried = subprocess.run(
            ["git", "-C", str(self.root), "show", "HEAD:app.py"], capture_output=True, check=True
        ).stdout
        self.assertEqual(b"followup\n", carried)
        self.assertEqual("", self.git("status", "--porcelain"))
        after = scope.snapshot(self.root, self.state)
        self.assertTrue(delivery.ready(self.state, after))
        self.assertEqual(after["head"], self.state["git_delivery"]["commit"])
        self.assertEqual(first, util.read(self.run / "git-delivery.json")["superseded"]["commit"])
        delivered = self.git("rev-parse", "HEAD")
        self.recorded_follow_up("committed followup\n", committed=True)
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual("1", self.git("rev-list", "--count", delivered + "..HEAD"))
        self.assertEqual(delivered, self.git("rev-parse", "HEAD^"))
        carried = subprocess.run(
            ["git", "-C", str(self.root), "show", "HEAD:app.py"], capture_output=True, check=True
        ).stdout
        self.assertEqual(b"committed followup\n", carried)
        self.assertEqual("", self.git("status", "--porcelain"))
        latest = scope.snapshot(self.root, self.state)
        self.assertTrue(delivery.ready(self.state, latest))
        self.assertEqual(latest["head"], self.state["git_delivery"]["commit"])

    def test_ac4_unwitnessed_change_after_delivery_fails_closed(self):
        self.assertTrue(delivery.prepare(self.state, self.root, self.current))
        head = self.git("rev-parse", "HEAD")
        receipt = (self.run / "git-delivery.json").read_bytes()
        message = "Source, index or Git HEAD changed after delivery; reconcile before completion"
        (self.root / "app.py").write_text("outside edit\n")
        with self.assertRaisesRegex(ValueError, message):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual(receipt, (self.run / "git-delivery.json").read_bytes())
        (self.root / "app.py").write_text("external commit\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Outside commit")
        outside = self.git("rev-parse", "HEAD")
        before = self.git("status", "--porcelain")
        with self.assertRaisesRegex(ValueError, message):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(outside, self.git("rev-parse", "HEAD"))
        self.assertEqual("2", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual(receipt, (self.run / "git-delivery.json").read_bytes())
        self.assertEqual(before, self.git("status", "--porcelain"))

    def _completion_callbacks(self, state):
        callbacks = {
            name: Mock(return_value=False)
            for name in (
                "logical_completion_ready",
                "regression_required",
                "require_visual_completion",
                "prepare_progressive_completion",
                "blocking_entries",
                "ledger_rejection",
                "missing_human_reviews",
                "regression_rejection",
                "completion_rejection",
                "milestones_enabled",
                "accept_milestone",
                "record_decision",
                "save_record",
            )
        }
        callbacks.update(
            native_calls=lambda: None,
            completion_ready=lambda *_: True,
            regression_complete=lambda *a, **k: True,
            commit_fields=state.update,
            now=lambda: "2026-12-16T00:00:00Z",
            paused=util.Paused,
        )
        return callbacks

    def _complete_first_turn_review(self, report_path="review/findings.json", report_text=None):
        """Run a genuine Turn 1 review to TASK_COMPLETE and follow up into a limited Turn 2 fix."""
        self.state.update(task="Review pr-184.patch and write review/findings.json.")
        payload = report_text or json.dumps({"verdict": "request_changes", "findings": [{"id": "F1"}]}) + "\n"
        return self._complete_document_turn("review", report_path, payload)

    def _complete_document_turn(self, kind, report_path, payload, *, approved_path=None, include=(), mode=0o644):
        revision = len(self.state.get("turns", [])) + 1
        if revision == 1:
            self.state.update(user_events=[], stages=[])
            self.git("checkout", "--", "app.py")
            (self.root / "test_app.py").unlink(missing_ok=True)
        elif self.state.get("goal_contract"):
            self.state.setdefault("contract_history", []).append(self.state.pop("goal_contract"))
            goals.invalidate(self.state, "New turn")
        before_ref = self.run / f"turn{revision}-start.before.json"
        util.atomic_json(before_ref, util.snapshot(self.root))

        review_plan = body()
        review_plan["git_delivery"] = None
        review_plan["milestones"] = [
            {
                "id": "M1",
                "objective": self.state["task"],
                "acceptance_criteria": ["C1"],
                "affected_paths": [approved_path or report_path, *include],
            }
        ]
        review_contract = {"task_id": "task", "revision": revision, "body": review_plan}
        review_contract["hash"] = util.digest(review_contract)
        review_event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(review_contract)}
        review_contract.update(approval_status="approved", approval_event=review_event, origin="draft_plan")

        self.state.update(
            workflow={"kind": kind, "reason": kind, "signals": [], "source": "model", "then": "draft_plan"},
            goal_contract=review_contract,
            status="RUNNING",
        )
        self.state["user_events"].append(review_event)
        self.state["stages"].append({"stage": "requirements_gather", "exit_code": 0, "before_ref": str(before_ref)})
        report = self.root / report_path
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(payload)
        report.chmod(mode)

        after_turn1 = scope.snapshot(self.root, self.state)
        after_ref = self.run / f"turn{revision}-builder.after.json"
        util.atomic_json(after_ref, after_turn1)
        self.state["stages"].append(
            {
                "stage": "builder",
                "exit_code": 0,
                "contract_hash": review_contract["hash"],
                "source_revision": after_turn1["revision"],
                "before_ref": str(before_ref),
                "after_ref": str(after_ref),
                "changed_files": [report_path],
            }
        )
        self.state["validation"] = {
            "verdict": "PASS",
            "source_revision": after_turn1["revision"],
            "contract_hash": review_contract["hash"],
            "contract_revision": review_contract["revision"],
        }
        handled = result.apply(
            self.state,
            after_turn1,
            {},
            {"status": "COMPLETE"},
            self.root,
            modern=True,
            **self._completion_callbacks(self.state),
        )
        self.assertFalse(handled)
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        return report, payload.encode()

    def _start_second_turn_fix(self, *, affected_paths=("app.py", "test_app.py"), request="Fix them."):
        follow_up.accept(self.state, request, self.root, "2026-12-16T00:01:00Z")
        follow_up.plan_afresh(self.state)
        self.state["workflow"] = {
            "kind": "build",
            "reason": "fix",
            "signals": [],
            "source": "model",
            "then": "draft_plan",
        }
        fix_plan = body()
        fix_plan["git_delivery"] = {"kind": "atomic_commit", "message": "Fix blocking review findings"}
        fix_plan["milestones"] = [
            {
                "id": "M1",
                "objective": "Fix blocking findings",
                "acceptance_criteria": ["C1"],
                "affected_paths": list(affected_paths),
            }
        ]
        fix_contract = {"task_id": "task", "revision": len(self.state["turns"]) + 1, "body": fix_plan}
        fix_contract["hash"] = util.digest(fix_contract)
        fix_event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(fix_contract)}
        fix_contract.update(approval_status="approved", approval_event=fix_event, origin="revise_plan")
        if self.state.get("goal_contract"):
            self.state.setdefault("contract_history", []).append(copy.deepcopy(self.state["goal_contract"]))
        if self.state.get("validation"):
            self.state.setdefault("validation_archive", []).append(
                {"reason": "Superseded by follow-up turn", "validation": copy.deepcopy(self.state["validation"])}
            )
        self.state["goal_contract"] = fix_contract
        self.state["user_events"].append(fix_event)
        (self.root / "app.py").write_text("fixed\n")
        (self.root / "test_app.py").write_text("regression tests\n")

    def _discuss_design_build(self, *also_deliver):
        self.state["task"] = "Compare caches and write notes/cache.json."
        decision = self._complete_document_turn("discuss", "notes/cache.json", '{"recommendation":"shared"}\n')
        follow_up.accept(self.state, "Design it in proposals/.", self.root, "2026-12-16T00:00:30Z")
        design = self._complete_document_turn(
            "design", "proposals/cache.md", "# Shared cache\n", approved_path="proposals/"
        )
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py", *also_deliver), request="Build it.")
        return decision, design

    def test_three_turn_build_keeps_validated_decision_and_design_local(self):
        outputs = self._discuss_design_build()
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual(["app.py", "test_app.py"], self.git("diff", "--name-only", self.parent, "HEAD").splitlines())
        self.assertEqual(
            ["notes/cache.json", "proposals/cache.md"], project_delivery.verification_excludes(self.state, self.root)
        )
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        for path, original in outputs:
            self.assertEqual(original, path.read_bytes())
            path.chmod(0o600)
            self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
            path.chmod(0o644)
            self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_three_turn_build_delivers_only_the_explicitly_approved_prior_document(self):
        self._discuss_design_build("proposals/cache.md")
        self.assertEqual(["notes/cache.json"], project_delivery.verification_excludes(self.state, self.root))
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual(
            ["app.py", "proposals/cache.md", "test_app.py"],
            self.git("diff", "--name-only", self.parent, "HEAD").splitlines(),
        )

    def test_later_build_cannot_delete_an_explicitly_delivered_design_from_a_branch(self):
        doc = "proposals/cache.md"
        for mode in ("scratch", "task"):
            with self.subTest(mode=mode):
                self.setUp()
                selected = self.root
                if mode == "task":
                    metadata = workspaces.create(selected, "Design and build")
                    self.root = Path(metadata["workspace"])
                    branch = metadata["branch"]
                    self.state.update(project_workspace=str(selected), task_branch=branch)
                    deliver = worktrees.deliver
                else:
                    temporary = tempfile.TemporaryDirectory()
                    self.addCleanup(temporary.cleanup)
                    selected = Path(temporary.name).resolve()
                    (selected / "keep").touch()
                    self.root = workspaces.bootstrap(selected)
                    self.state.update(workspace_bootstrap={"project": str(self.root), "selected": str(selected)})
                    branch = project_delivery.BRANCH
                    deliver = project_delivery.deliver
                    (self.root / "app.py").write_text("old\n")
                    self.git("add", "app.py")
                    self.git("-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "seed")
                self.run = self.root / ".autocode/runs/build"
                self.run.mkdir(parents=True)
                self.state.update(
                    workspace=str(self.root), run_dir=str(self.run), base_commit=self.git("rev-parse", "HEAD")
                )
                self.state["task"] = "Design the cache."
                self._complete_document_turn("design", doc, "# Design\n")
                follow_up.accept(self.state, "Build and deliver the design.", self.root, "t1")
                follow_up.plan_afresh(self.state)
                self._complete_document_turn("build", "app.py", "version = 2\n", include=[doc])
                self.assertTrue(deliver(self.state, self.root))
                self.assertEqual("# Design", self.git("show", f"{branch}:{doc}"))
                for version in (3, 4):
                    tip = self.git("rev-parse", branch)
                    follow_up.accept(self.state, "Update app.py only.", self.root, f"t{version}")
                    self._complete_document_turn("build", "app.py", f"version = {version}\n")
                    excluded = project_delivery.verification_excludes(self.state, self.root)
                    self.assertTrue(deliver(self.state, self.root))
                    self.assertEqual(["app.py"], self.git("diff", "--name-only", tip, branch).splitlines())
                    self.assertEqual([], excluded)
                    self.assertEqual("# Design", self.git("show", f"{branch}:{doc}"))
                    if mode == "scratch":
                        target = Path(project_delivery._read(self.root)["project"])
                        self.assertEqual("# Design\n", (target / doc).read_text())
                tip = self.git("rev-parse", branch)
                util.atomic_json(self.run / "state.json", self.state)
                self.assertEqual(
                    self.git("rev-parse", f"{tip}^{{tree}}"), worktrees.source_tree(self.root, run_dir=self.run)
                )
                # The delivered bytes remain on the branch even if an older run lacks the feedback index.
                self.state.pop("brief_feedback")
                self.assertEqual(
                    self.git("rev-parse", f"{tip}^{{tree}}"), worktrees.source_tree(self.root, state=self.state)
                )
                (self.root / doc).write_text("unapproved edit\n")
                self.assertIn("not committed" if mode == "task" else "not delivered", deliver(self.state, self.root))
                self.assertEqual(tip, self.git("rev-parse", branch))

    def test_delivered_document_lookup_only_reads_the_selected_literal_paths(self):
        self.assertEqual(
            {"app.py": hashlib.sha256(b"old\n").hexdigest()},
            trees.tree_files(self.root, self.parent, paths=["app.py", "missing.md"]),
        )

    def test_scratch_delivery_selection_requires_the_runs_exact_project(self):
        project = self.root / ".autocode/projects/test"
        record = {"selected": str(self.root), "project": str(project)}
        self.assertEqual(self.root, project_delivery.scratch_projects.selected(record, project))
        self.assertIsNone(project_delivery.scratch_projects.selected(record, project.parent / "other"))
        self.assertIsNone(project_delivery.scratch_projects.selected({}, project))

    def test_prior_atomic_delivery_receipt_still_refuses_an_unbound_narrower_build(self):
        doc = "proposals/cache.md"
        self.state["task"] = "Design caching."
        self._complete_document_turn("design", doc, "# Design\n")
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py", doc), request="Build and deliver it.")
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        tip = self.git("rev-parse", "HEAD")
        self.state.update(status="TASK_COMPLETE")
        self._start_second_turn_fix(request="Update only the code.")
        (self.root / "app.py").write_text("another fix\n")
        with self.assertRaisesRegex(ValueError, "plan changed"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(tip, self.git("rev-parse", "HEAD"))
        self.assertEqual("# Design", self.git("show", f"HEAD:{doc}"))

    def test_discussion_handoff_pins_only_the_requested_output_under_an_approved_directory(self):
        self.state["task"] = "Write notes/cache.json."
        path, data = self._complete_document_turn("discuss", "notes/cache.json", "{}\n", approved_path="notes/")
        follow_up.accept(self.state, "Build it.", self.root, "t1")
        artifacts = self.state["turns"][0]["previous"].get("review_artifacts", [])
        self.assertEqual([path.relative_to(self.root).as_posix()], [item["path"] for item in artifacts])
        self.assertEqual(hashlib.sha256(data).hexdigest(), artifacts[0]["sha256"])
        self.assertEqual("validated_turn", artifacts[0]["provenance"]["source"])

    def test_discussion_note_requested_in_a_clarification_uses_only_its_own_turn(self):
        self.state.update(task="Compare caches.", answers={"path": {"text": "Write notes/cache.json."}})
        self._complete_document_turn("discuss", "notes/cache.json", "{}\n", approved_path="notes")
        self._start_second_turn_fix()
        self.assertEqual(["notes/cache.json"], project_delivery.verification_excludes(self.state, self.root))
        self.state["turns"][0]["previous"]["workflow"] = {}
        self.assertEqual([], project_delivery.verification_excludes(self.state, self.root))

    def test_broad_discussion_approval_does_not_hide_an_unrequested_data_file(self):
        self.state["task"] = "Compare caches and write notes/cache.json."
        self._complete_document_turn("discuss", "notes/settings.json", "{}\n", approved_path="notes")
        self._start_second_turn_fix(request="Build it and write notes/settings.json.")
        self.assertEqual([], project_delivery.verification_excludes(self.state, self.root))

    def test_document_turn_needs_intact_provenance_and_unlinked_unchanged_bytes(self):
        def refused():
            with self.assertRaisesRegex(ValueError, "wholly within"):
                delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
            self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))

        outputs = self._discuss_design_build()
        for index, (path, original) in enumerate(outputs):
            with self.subTest(path=path):
                validation = self.state["validation_archive"][index]["validation"]
                validation["verdict"] = "FAIL"
                refused()
                validation["verdict"] = "PASS"
                previous = self.state["turns"][index]["previous"]
                artifacts = previous.pop("review_artifacts", None)
                self.assertIn(path.relative_to(self.root).as_posix(), previous["wrote"])
                refused()
                previous["review_artifacts"] = artifacts
                path.write_bytes(original + b"changed")
                refused()
                target = self.run / path.name
                target.write_bytes(original)
                path.unlink()
                path.symlink_to(target)
                refused()
                path.unlink()
                os.link(target, path)
                refused()
                target.unlink()
                path.chmod(0o644)
                self.assertEqual(2, len(project_delivery.verification_excludes(self.state, self.root)))

    def test_a_validated_turn_cannot_hide_code_executables_or_undeclared_documents(self):
        for kind, name, approved, mode in (
            ("design", "notes/cache.py", "notes", 0o644),
            ("discuss", "notes/cache.sh", "notes", 0o644),
            ("discuss", "notes/package.json", "notes", 0o644),
            ("discuss", "tests/cache.json", "tests", 0o644),
            ("design", "notes/README.md", "notes", 0o644),
            ("design", "notes/cache.md", "notes", 0o755),
            ("discuss", "notes/cache.json", "other.json", 0o644),
            ("build", "notes/cache.md", "notes", 0o644),
        ):
            with self.subTest(kind=kind, name=name):
                self.setUp()
                self.state["task"] = f"Write {name}."
                self._complete_document_turn(kind, name, "output", approved_path=approved, mode=mode)
                self._start_second_turn_fix()
                self.assertEqual([], project_delivery.verification_excludes(self.state, self.root))
                with self.assertRaisesRegex(ValueError, "wholly within"):
                    delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))

    def test_local_only_for_proof_requires_approved_delivery_and_unchanged_provenance(self):
        report, original = self._complete_first_turn_review("reports/findings.txt")
        self._start_second_turn_fix()
        self.assertEqual(["reports/findings.txt"], project_delivery.verification_excludes(self.state, self.root))
        report.write_bytes(original + b"changed")
        self.assertEqual([], project_delivery.verification_excludes(self.state, self.root))
        report.write_bytes(original)
        self.revised(git_delivery=None)
        self.assertEqual([], project_delivery.verification_excludes(self.state, self.root))
        self.state["goal_contract"]["body"] = "invalid"
        self.assertEqual([], project_delivery.verification_excludes(self.state, self.root))

    def test_delivery_inventory_excludes_only_the_local_overlays(self):
        old = (self.root / "app.py").read_bytes()
        projected = trees.delivery_files(
            self.root, self.parent, {"app.py": "new", "extra": "local", "other": "keep"}, {"app.py", "extra"}
        )
        self.assertEqual({"app.py": hashlib.sha256(b"old\n").hexdigest(), "other": "keep"}, projected)
        self.assertEqual(old, (self.root / "app.py").read_bytes())

    def test_worker_envelope_keeps_the_delivery_projection(self):
        parameters = preparation.source_parameters({}, "rev", None, local_only=["review/untracked.md"])
        self.assertEqual(["review/untracked.md"], parameters["local_only"])
        self.assertEqual("rev", parameters["expected_source_revision"])

    def test_step_probe_uses_the_same_local_report_policy_as_final_replay(self):
        self._complete_first_turn_review()
        self._start_second_turn_fix()
        self.assertIsNotNone(
            check_replay.probe(
                "test -f review/findings.json", self.root, self.run / "probe", verify.scratch_run, state=self.state
            )
        )

    def test_review_must_refresh_proof_collected_with_a_different_report_selection(self):
        self._complete_first_turn_review()
        self._start_second_turn_fix()
        self.state["regression_proof"] = {
            "source_revision": scope.snapshot(self.root, self.state)["revision"],
            "verdict": "PASS",
            "execution_context": {
                "test_role_policy": regression.role_policy.VERSION,
                "contract_identity": util.digest(self.state["goal_contract"]),
                "cases_identity": util.digest(regression.cases(self.state)),
                "preserve_only": regression.preserve_only(self.state),
            },
        }
        self.assertTrue(regression._review_needs_proof(self.state, self.root))

    def test_completion_refuses_a_pass_from_before_local_report_filtering(self):
        self._complete_first_turn_review()
        self._start_second_turn_fix()
        revision = scope.snapshot(self.root, self.state)["revision"]
        path = self.run / "proof.json"
        util.atomic_json(path, {"verdict": "PASS", "checks": {"suite": {}}})
        self.state["regression_proof"] = {
            "path": str(path),
            "receipt_sha256": util.file_hash(path),
            "source_revision": revision,
            "verdict": "PASS",
            "execution_context": {"test_role_policy": regression.role_policy.VERSION},
        }
        with patch.object(regression.schedule, "proof_intact", return_value=True):
            self.assertFalse(regression.complete(self.state, revision, require_changed_code=False))
            self.state["regression_proof"]["execution_context"]["local_only"] = ["review/findings.json"]
            self.assertTrue(regression.complete(self.state, revision, require_changed_code=False))
            self.state["regression_proof"]["execution_context"] = "invalid"
            self.assertFalse(regression.complete(self.state, revision, require_changed_code=False))

    def _replay_delivery(self, command):
        revision = scope.snapshot(self.root, self.state)["revision"]
        return check_replay.replay(
            [{"command": command, "exit_code": 0, "evidence_ref": "event:test"}],
            self.root,
            self.run,
            {"stage": "tester", "source_revision": revision},
            partial(verify.scratch_run, expected_source_revision=revision),
            approved_state=self.state,
        )

    def test_clean_replay_cannot_pass_by_reading_an_undelivered_report(self):
        report, original = self._complete_first_turn_review()
        self._start_second_turn_fix()
        (self.root / "test_app.py").write_text(
            "from pathlib import Path\nassert Path('review/findings.json').is_file()\n"
        )
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertNotIn("review/findings.json", self.git("ls-tree", "-r", "--name-only", "HEAD").splitlines())
        with self.assertRaisesRegex(check_replay.ReportedCheckFailure, "exited 1"):
            self._replay_delivery("python3 test_app.py")
        self.assertEqual("PASS", self._replay_delivery("test -f app.py && test ! -e review/findings.json")["verdict"])
        self.assertEqual(original, report.read_bytes())

    def test_replay_preserves_approved_report_and_unrelated_untracked_source(self):
        report, original = self._complete_first_turn_review("notes/audit.txt")
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py", "notes"))
        (self.root / "other.txt").write_text("still source\n")
        self.assertEqual("PASS", self._replay_delivery("test -s notes/audit.txt && test -f other.txt")["verdict"])
        self.assertEqual(original, report.read_bytes())

    def test_regression_proof_checks_the_deliverable_before_committing(self):
        report, original = self._complete_first_turn_review("notes/audit.txt")
        self._start_second_turn_fix()
        (self.root / "app.py").write_text(
            "from pathlib import Path\ndef fixed():\n    return Path('notes/audit.txt').exists()\n"
        )
        (self.root / "test_app.py").write_text(
            "import unittest\nimport app\nclass Fix(unittest.TestCase):\n"
            "    def test_fix(self):\n        self.assertTrue(app.fixed())\n"
        )
        self.state["settings"]["regression"] = {"test_command": "python3 -m unittest discover"}
        self.state["next_stage"] = "tester"
        proof = regression.prove(self.state, self.root, self.run, all_due=True)
        self.assertEqual(1, proof["checks"]["suite_on_candidate"]["exit_code"], proof["checks"])
        self.assertNotIn("notes/audit.txt", proof["source_files"])
        self.assertEqual(original, report.read_bytes())

    def _seed_input_custody_proof(self):
        (self.root / "app.py").write_text("def limit(n):\n    return n\n")
        (self.root / "test_small.py").write_text(
            "import unittest, app\nclass Original(unittest.TestCase):\n"
            "    def test_small(self):\n        self.assertEqual(3, app.limit(3))\n"
        )
        (self.root / "audit.txt").write_text("base\n")
        self.git("add", "app.py", "test_small.py", "audit.txt")
        self.git("commit", "-qm", "tested base")
        self.parent = self.state["base_commit"] = self.git("rev-parse", "HEAD")
        self.state["settings"]["regression"] = {"test_command": "python3 -m unittest discover"}

    def _write_limit_fix(self):
        (self.root / "app.py").write_text("def limit(n):\n    if n > 10:\n        return 9\n    return n\n")
        (self.root / "test_app.py").write_text(
            "import unittest, app\nfrom pathlib import Path\nclass Limit(unittest.TestCase):\n"
            "    def test_limit(self):\n"
            "        self.assertEqual([10, 9, 9], [app.limit(n) for n in (10, 11, 50)])\n"
            "        self.assertEqual('base\\n', Path('audit.txt').read_text())\n"
            "        self.assertFalse(Path('notes/cache.json').exists())\n"
            "        self.assertFalse(Path('proposals/cache.md').exists())\n"
        )
        self.state["next_stage"] = "tester"

    def test_post_commit_input_custody_uses_the_delivered_tree_across_mutation_windows(self):
        self._seed_input_custody_proof()
        outputs = self._discuss_design_build()
        self._write_limit_fix()
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        collect = regression.mutation_check.collect_selected_tests

        def sliced(*args, **kwargs):
            # End the first window after a few real commands, then finish the rest normally.
            if kwargs.get("previous"):
                return collect(*args, **kwargs)
            elapsed = 0

            def run(*parameters):
                nonlocal elapsed
                elapsed += 400
                return args[-1](*parameters)

            return collect(*args[:-1], run, clock=lambda: elapsed, **kwargs)

        with patch.object(regression.mutation_check, "collect_selected_tests", side_effect=sliced):
            proof = regression.prove(self.state, self.root, self.run, all_due=True)
        self.assertEqual("PASS", proof["verdict"], proof.get("failures", []) + proof.get("unverified", []))
        self.assertEqual([], proof["changed_code_inputs"]["custody_gaps"])
        self.assertIn("mutation_continuation", proof)
        self.assertEqual("PASS", proof["changed_code_evidence"]["status"], proof["changed_code_evidence"])
        for path, original in outputs:
            self.assertEqual(original, path.read_bytes())

    def test_pre_commit_input_custody_uses_the_tracked_report_base_blob(self):
        self._seed_input_custody_proof()
        report, original = self._complete_first_turn_review("audit.txt", "new review\n")
        self._start_second_turn_fix()
        self._write_limit_fix()
        proof = regression.prove(self.state, self.root, self.run, all_due=True)
        self.assertEqual("PASS", proof["verdict"], proof.get("failures", []) + proof.get("unverified", []))
        self.assertEqual([], proof["changed_code_inputs"]["custody_gaps"])
        self.assertEqual("PASS", proof["changed_code_evidence"]["status"], proof["changed_code_evidence"])
        self.assertEqual(original, report.read_bytes())

    def test_input_custody_rejects_a_claimed_exclusion_without_authenticated_turns(self):
        tree = self.run / "copy"
        tree.mkdir()
        for name in (".gitignore", "app.py", "test_app.py"):
            shutil.copyfile(self.root / name, tree / name)
        proof = {"source_revision": self.current["revision"], "verdict": verify.UNVERIFIED}
        regression.changed_code.collect(
            proof, {"base": self.parent}, None, self.root, self.run, tree, {"local_only": ["app.py"]}
        )
        self.assertTrue(proof["changed_code_inputs"]["custody_gaps"])
        self.assertEqual("UNVERIFIED", proof["changed_code_evidence"]["status"])

    def test_input_custody_checks_approved_paths_and_the_absence_of_untracked_local_files(self):
        self._discuss_design_build("proposals/cache.md")
        tree = self.run / "copy"
        tree.mkdir()
        for name in (".gitignore", "app.py", "test_app.py"):
            shutil.copyfile(self.root / name, tree / name)
        proof = {"source_revision": scope.snapshot(self.root, self.state)["revision"], "verdict": verify.UNVERIFIED}
        context = {"local_only": project_delivery.verification_excludes(self.state, self.root)}

        def gaps():
            regression.changed_code.collect(
                proof, {"base": self.parent}, None, self.root, self.run, tree, context, state=self.state
            )
            return proof["changed_code_inputs"]["custody_gaps"]

        self.assertIn("proposals/cache.md (before checks)", gaps())
        shutil.copytree(self.root / "proposals", tree / "proposals")
        self.assertEqual([], gaps())
        (tree / "app.py").write_text("changed\n")
        self.assertIn("app.py (after checks)", gaps())
        shutil.copyfile(self.root / "app.py", tree / "app.py")
        shutil.copytree(self.root / "notes", tree / "notes")
        self.assertIn("notes/cache.json (before checks)", gaps())
        shutil.rmtree(tree / "notes")
        (self.root / "notes/cache.json").chmod(0o600)
        self.assertIn("notes/cache.json (before checks)", gaps())

    def test_two_turn_review_then_fix_keeps_authenticated_report_local_through_final_delivery(self):
        report, report_bytes = self._complete_first_turn_review()
        expected_mode = stat.S_IMODE(report.lstat().st_mode)
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py"))

        # Turn 2 delivers the fix atomically while leaving review/findings.json local and out of the commit.
        pre_delivery = scope.snapshot(self.root, self.state)
        self.assertFalse(delivery.ready(self.state, pre_delivery))
        handled = result.apply(
            self.state,
            pre_delivery,
            {},
            {"status": "COMPLETE"},
            self.root,
            modern=True,
            **self._completion_callbacks(self.state),
        )
        self.assertTrue(handled)
        self.assertEqual("tester", self.state["next_stage"])
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual(
            {"app.py", "test_app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertEqual("", self.git("diff", "--cached", "--name-only"))
        self.assertTrue(report.is_file() and not report.is_symlink())
        self.assertEqual(report_bytes, report.read_bytes())
        self.assertEqual(expected_mode, stat.S_IMODE(report.lstat().st_mode))

        # Fresh validation on the committed revision passes completion gate and integrity checks.
        committed = scope.snapshot(self.root, self.state)
        self.assertTrue(delivery.ready(self.state, committed))
        self.state["validation"] = {
            "verdict": "PASS",
            "source_revision": committed["revision"],
            "contract_hash": self.state["goal_contract"]["hash"],
            "contract_revision": self.state["goal_contract"]["revision"],
        }
        handled_final = result.apply(
            self.state,
            committed,
            {},
            {"status": "COMPLETE"},
            self.root,
            modern=True,
            **self._completion_callbacks(self.state),
        )
        self.assertFalse(handled_final)
        self.assertEqual("TASK_COMPLETE", self.state["status"])
        self.assertTrue(delivery.ready(self.state, committed))
        self.assertNotIn("Git delivery", completion.rejection(self.state))

        # Post-delivery tampering with the local report (mode, bytes, symlink, hardlink, intent-to-add, extra sibling)
        # immediately invalidates ready().
        report.chmod(0o600)
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        report.chmod(0o755)
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        report.chmod(expected_mode)
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

        report.write_bytes(report_bytes + b" ")
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        report.write_bytes(report_bytes)
        report.chmod(expected_mode)
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

        target = self.root / ".autocode/mirror.json"
        target.write_bytes(report_bytes)
        target.chmod(expected_mode)
        report.unlink()
        report.symlink_to(target)
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        report.unlink()
        os.link(target, report)
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        report.unlink()
        report.write_bytes(report_bytes)
        report.chmod(expected_mode)
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

        self.git("add", "-N", "review/findings.json")
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))
        self.git("rm", "--cached", "-q", "review/findings.json")
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

        (self.root / "review/extra.json").write_text("{}\n")
        self.assertFalse(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_explicitly_approved_prior_review_report_is_included_in_fix_commit(self):
        report, report_bytes = self._complete_first_turn_review()
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py", "review/findings.json"))
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual(
            {"app.py", "test_app.py", "review/findings.json"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assertEqual(report_bytes, report.read_bytes())
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_legacy_pinned_review_report_stays_local_and_out_of_fix_commit(self):
        report = self.root / "review/findings.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report_bytes = b'{"verdict": "request_changes", "findings": []}\n'
        report.write_bytes(report_bytes)
        report.chmod(0o644)
        self.state["review"] = {
            "report_path": "review/findings.json",
            "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
        }
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual(
            {"app.py", "test_app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertEqual(report_bytes, report.read_bytes())
        self.assertEqual("", self.git("diff", "--cached", "--name-only"))
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_unauthorized_prior_review_report_cases_are_strictly_refused(self):
        cases = (
            "edited_report",
            "changed_mode_exec",
            "changed_mode_non_exec",
            "symlink_same_bytes",
            "hardlink_same_bytes",
            "symlinked_parent_dir",
            "unrelated_file_under_review",
            "unauthenticated_no_provenance",
            "path_only_without_hash",
            "forged_build_turn_artifacts",
            "forged_review_turn_without_provenance",
            "other_unapproved_path",
            "staged_local_report",
            "intent_to_add_local_report",
            "legacy_changed_mode_exec",
            "legacy_symlink_same_bytes",
        )
        for case in cases:
            with self.subTest(case=case):
                # Re-initialize fresh repo per subtest to keep cases strictly isolated.
                self.setUp()
                if case in (
                    "unauthenticated_no_provenance",
                    "path_only_without_hash",
                    "forged_build_turn_artifacts",
                    "forged_review_turn_without_provenance",
                ):
                    report = self.root / "review/findings.json"
                    report.parent.mkdir(parents=True, exist_ok=True)
                    raw = b'{"verdict": "request_changes", "findings": []}\n'
                    report.write_bytes(raw)
                    report.chmod(0o644)
                    sha = hashlib.sha256(raw).hexdigest()
                    mode = stat.S_IMODE(report.lstat().st_mode)
                    if case == "path_only_without_hash":
                        self.state["review"] = {"report_path": "review/findings.json"}
                        self.state["turns"] = [{"previous": {"workflow": "review", "wrote": ["review/findings.json"]}}]
                    elif case == "forged_build_turn_artifacts":
                        self.state["turns"] = [
                            {
                                "stage_index": 0,
                                "previous": {
                                    "workflow": "build",
                                    "status": "TASK_COMPLETE",
                                    "review_artifacts": [
                                        {"path": "review/findings.json", "sha256": sha, "mode": mode, "kind": "file"}
                                    ],
                                },
                            }
                        ]
                    elif case == "forged_review_turn_without_provenance":
                        self.state["turns"] = [
                            {
                                "stage_index": 0,
                                "previous": {
                                    "workflow": "review",
                                    "status": "TASK_COMPLETE",
                                    "review_artifacts": [
                                        {"path": "review/findings.json", "sha256": sha, "mode": mode, "kind": "file"}
                                    ],
                                },
                            }
                        ]
                elif case in ("legacy_changed_mode_exec", "legacy_symlink_same_bytes"):
                    report = self.root / "review/findings.json"
                    report.parent.mkdir(parents=True, exist_ok=True)
                    report_bytes = b'{"verdict": "request_changes", "findings": []}\n'
                    report.write_bytes(report_bytes)
                    report.chmod(0o644)
                    self.state["review"] = {
                        "report_path": "review/findings.json",
                        "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
                    }
                    if case == "legacy_changed_mode_exec":
                        report.chmod(0o755)
                    else:
                        target = self.root / ".autocode/legacy-target.json"
                        target.write_bytes(report_bytes)
                        target.chmod(0o644)
                        report.unlink()
                        report.symlink_to(target)
                else:
                    report, report_bytes = self._complete_first_turn_review()
                    expected_mode = stat.S_IMODE(report.lstat().st_mode)
                    self._start_second_turn_fix(affected_paths=("app.py", "test_app.py"))
                    if case == "edited_report":
                        report.write_bytes(report_bytes + b"tampered\n")
                    elif case == "changed_mode_exec":
                        report.chmod(0o755)
                    elif case == "changed_mode_non_exec":
                        report.chmod(0o600 if expected_mode != 0o600 else 0o640)
                    elif case == "symlink_same_bytes":
                        target = self.root / ".autocode/target.json"
                        target.write_bytes(report_bytes)
                        target.chmod(expected_mode)
                        report.unlink()
                        report.symlink_to(target)
                    elif case == "hardlink_same_bytes":
                        target = self.root / ".autocode/hardlink-target.json"
                        target.write_bytes(report_bytes)
                        target.chmod(expected_mode)
                        report.unlink()
                        os.link(target, report)
                    elif case == "symlinked_parent_dir":
                        real_dir = self.root / ".autocode/real_review"
                        real_dir.mkdir(parents=True, exist_ok=True)
                        (real_dir / "findings.json").write_bytes(report_bytes)
                        (real_dir / "findings.json").chmod(expected_mode)
                        shutil.rmtree(self.root / "review")
                        (self.root / "review").symlink_to(real_dir)
                    elif case == "unrelated_file_under_review":
                        (self.root / "review/other.json").write_text("{}\n")
                    elif case == "other_unapproved_path":
                        (self.root / "notes.txt").write_text("stray\n")
                    elif case == "staged_local_report":
                        self.git("add", "review/findings.json")
                    elif case == "intent_to_add_local_report":
                        self.git("add", "-N", "review/findings.json")
                before_status = self.git("status", "--porcelain", "--untracked-files=all")
                with self.assertRaises(ValueError):
                    delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
                self.assertEqual(self.parent, self.git("rev-parse", "HEAD"))
                self.assertEqual(before_status, self.git("status", "--porcelain", "--untracked-files=all"))
                self.assertFalse((self.run / "git-delivery.json").exists())

    def test_builder_commit_and_rebind_respect_local_prior_review_report(self):
        report, report_bytes = self._complete_first_turn_review()
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py"))
        # Builder commits only the approved fix paths, leaving review/findings.json untracked locally.
        before = scope.snapshot(self.root, self.state)
        self.git("add", "app.py", "test_app.py")
        self.git("commit", "-qm", "Builder committed fix")
        after = scope.snapshot(self.root, self.state)
        base = self.run / ("builder-" + str(len(self.state.get("stages", []))))
        util.atomic_json(base.with_suffix(".before.json"), before)
        util.atomic_json(base.with_suffix(".after.json"), after)
        self.state["stages"].append(
            {
                "stage": "builder",
                "exit_code": 0,
                "contract_hash": self.state["goal_contract"]["hash"],
                "source_revision": after["revision"],
                "before_ref": str(base.with_suffix(".before.json")),
                "after_ref": str(base.with_suffix(".after.json")),
            }
        )
        self.assertTrue(delivery.prepare(self.state, self.root, after))
        committed = scope.snapshot(self.root, self.state)
        self.assertEqual("1", self.git("rev-list", "--count", self.parent + "..HEAD"))
        self.assertEqual(
            {"app.py", "test_app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertEqual(report_bytes, report.read_bytes())
        self.assertTrue(delivery.ready(self.state, committed))

        # Revising verification method without approving review/findings.json rebinds cleanly.
        criteria = copy.deepcopy(self.state["goal_contract"]["body"]["acceptance_criteria"])
        criteria[0]["verification_method"] = "TZ=UTC " + criteria[0]["verification_method"]
        self.revised(acceptance_criteria=criteria)
        self.assertTrue(delivery.prepare(self.state, self.root, committed))
        self.assertTrue(delivery.ready(self.state, committed))

        # Revising scope to NOW explicitly approve review/findings.json refuses reusing the commit that omitted it.
        milestones = copy.deepcopy(self.state["goal_contract"]["body"]["milestones"])
        milestones[0]["affected_paths"] = ["app.py", "test_app.py", "review/findings.json"]
        self.revised(milestones=milestones)
        with self.assertRaisesRegex(ValueError, "plan changed"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))

    def test_tracked_prior_review_report_keeps_parent_blob_in_commit_and_turn_report_local(self):
        # Even when base_commit already tracked an older review/findings.json, a follow-up fix
        # that does not approve review/findings.json keeps the parent blob in the commit tree
        # while retaining Turn 1's new report untouched on disk.
        self.git("checkout", "--", "app.py")
        (self.root / "test_app.py").unlink(missing_ok=True)
        tracked = self.root / "review/findings.json"
        tracked.parent.mkdir(parents=True, exist_ok=True)
        old_bytes = b'{"verdict": "approve", "findings": []}\n'
        tracked.write_bytes(old_bytes)
        self.git("add", "review/findings.json")
        self.git("commit", "-qm", "track older report")
        self.parent = self.git("rev-parse", "HEAD")
        self.state["base_commit"] = self.parent

        report, new_bytes = self._complete_first_turn_review(
            report_text='{"verdict": "request_changes", "findings": [{"id": "F1"}]}\n'
        )
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py"))
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual(
            {"app.py", "test_app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        committed_blob = subprocess.run(
            ["git", "-C", str(self.root), "show", "HEAD:review/findings.json"], capture_output=True, check=True
        ).stdout
        self.assertEqual(old_bytes, committed_blob)
        self.assertEqual("PASS", self._replay_delivery("git diff --exit-code HEAD -- review/findings.json")["verdict"])
        self.assertEqual(new_bytes, report.read_bytes())
        self.assertEqual("", self.git("diff", "--cached", "--name-only"))
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

    def test_redelivery_keeps_local_report_out_of_followup_commit_and_refuses_mode_drift(self):
        report, report_bytes = self._complete_first_turn_review()
        expected_mode = stat.S_IMODE(report.lstat().st_mode)
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py"))
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        first = self.git("rev-parse", "HEAD")

        # Legitimate Builder follow-up edit keeps review/findings.json local and out of the second commit.
        self.recorded_follow_up("followup fix\n")
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        second = self.git("rev-parse", "HEAD")
        self.assertEqual(first, self.git("rev-parse", "HEAD^"))
        self.assertEqual(
            {"app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )
        self.assertEqual(report_bytes, report.read_bytes())
        self.assertTrue(delivery.ready(self.state, scope.snapshot(self.root, self.state)))

        # Non-executable mode drift on the local report during a Builder follow-up refuses redelivery.
        report.chmod(0o600 if expected_mode != 0o600 else 0o640)
        self.recorded_follow_up("third fix\n")
        with self.assertRaisesRegex(ValueError, "changed after delivery"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        self.assertEqual(second, self.git("rev-parse", "HEAD"))

    def test_post_commit_hook_mode_drift_on_tracked_report_and_current_report_precedence(self):
        # 1) A post-commit hook that changes mode (0o644 -> 0o600) on a tracked local report is caught
        # even when commit_files still equals parent's blob mapping.
        self.git("checkout", "--", "app.py")
        (self.root / "test_app.py").unlink(missing_ok=True)
        tracked = self.root / "review/findings.json"
        tracked.parent.mkdir(parents=True, exist_ok=True)
        tracked.write_bytes(b'{"verdict": "approve", "findings": []}\n')
        self.git("add", "review/findings.json")
        self.git("commit", "-qm", "track older report")
        self.parent = self.git("rev-parse", "HEAD")
        self.state["base_commit"] = self.parent

        self._complete_first_turn_review(report_text='{"verdict": "request_changes", "findings": [{"id": "F1"}]}\n')
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py"))
        hook = self.root / ".git/hooks/post-commit"
        hook.write_text("#!/bin/sh\nchmod 600 review/findings.json\n")
        hook.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "hook"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))

        # 2) A newer current-turn state["review"] overrides an older turn's review_artifacts at the same path.
        self.setUp()
        report, _old_bytes = self._complete_first_turn_review(
            report_text='{"verdict": "request_changes", "findings": [{"id": "F1"}]}\n'
        )
        self._start_second_turn_fix(affected_paths=("app.py", "test_app.py"))
        newer = b'{"verdict": "approve", "findings": []}\n'
        self.state["review"] = {
            "report_path": "review/findings.json",
            "report_sha256": hashlib.sha256(newer).hexdigest(),
        }
        # Disk still holds the older turn's bytes, not the newer current-turn report -> must refuse.
        with self.assertRaisesRegex(ValueError, "approved affected paths"):
            delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state))
        # Once disk holds the newer report's bytes, delivery succeeds and keeps it local.
        report.write_bytes(newer)
        report.chmod(0o644)
        self.assertTrue(delivery.prepare(self.state, self.root, scope.snapshot(self.root, self.state)))
        self.assertEqual(
            {"app.py", "test_app.py"},
            set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
        )

    def _superseded_deletion_fixture(
        self,
        *,
        deleted_test: str = "tests/help.stripAnsi.test.js",
        replacement_test: str = "tests/stripVTControlCharacters.test.js",
        keep_test: str = "tests/other.test.js",
        lib_files: tuple[str, str] = ("lib/help.js", "lib/command.js"),
        deleted_tests: tuple[str, ...] = ("stripAnsi strips SGR", "stripAnsi strips OSC"),
        superseded: list[dict] | None = None,
        stage_replacement: str = "intent_to_add",
        record_builder: bool = True,
        second_build: bool = False,
        revise_before_second_build: bool = False,
    ):
        """Build a disposable Git repository with an approved test replacement and mixed index."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()

        def git(*args, check=True):
            proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check)
            return proc.stdout.strip()

        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.test")
        (root / ".gitignore").write_text(".autocode/\n")
        original_test_body = "".join(f"test('{name}', () => {{}});\n" for name in deleted_tests)
        for rel, text in (
            (deleted_test, original_test_body),
            (keep_test, "test('keep', () => {});\n"),
            (lib_files[0], "old help\n"),
            (lib_files[1], "old cmd\n"),
        ):
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        git("add", ".")
        git("commit", "-qm", "base")
        parent = git("rev-parse", "HEAD")
        run = root / ".autocode/runs/superseded"
        run.mkdir(parents=True)
        orig_sha = hashlib.sha256(original_test_body.encode()).hexdigest()

        def make_contract(entries, *, revision=1, origin="draft_plan"):
            plan = body()
            plan["git_delivery"] = {
                "kind": "atomic_commit",
                "message": "Replace stripAnsi with stripVTControlCharacters",
            }
            plan["acceptance_criteria"] = [
                {
                    "id": "C1",
                    "criterion": "Use stripVTControlCharacters and replace legacy stripAnsi tests",
                    "verification_method": "test: test_strip_vt_control",
                    "human_review": False,
                    "supersedes": entries,
                }
            ]
            plan["milestones"] = [
                {
                    "id": "M1",
                    "objective": "Replace stripAnsi",
                    "acceptance_criteria": ["C1"],
                    "affected_paths": [deleted_test, replacement_test, *lib_files],
                }
            ]
            contract = {"task_id": "task", "revision": revision, "body": plan}
            contract["hash"] = util.digest(contract)
            event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(contract)}
            contract.update(approval_status="approved", approval_event=event, origin=origin)
            return contract, event

        superseded_entries = (
            [{"file": deleted_test, "test": test_name} for test_name in deleted_tests]
            if superseded is None
            else superseded
        )
        initial_entries = [] if revise_before_second_build else superseded_entries
        contract, event = make_contract(initial_entries, revision=1)
        state = {
            "version": 3,
            "task_id": "task",
            "workspace": str(root),
            "run_dir": str(run),
            "base_commit": parent,
            "goal_contract": contract,
            "user_events": [event],
            "workflow": {"kind": "build"},
            "settings": {
                "protected_tests": {
                    "files": {
                        deleted_test: {"sha256": orig_sha},
                        keep_test: {"sha256": hashlib.sha256(b"test('keep', () => {});\n").hexdigest()},
                    }
                }
            },
            "stages": [],
            "status": "RUNNING",
            "iteration": 1,
        }

        def record_attempt(before_snap, after_snap, contract_hash):
            idx = len(state["stages"])
            prefix = run / f"builder-{idx}"
            util.atomic_json(prefix.with_suffix(".before.json"), before_snap)
            util.atomic_json(prefix.with_suffix(".after.json"), after_snap)
            state["stages"].append(
                {
                    "stage": "builder",
                    "exit_code": 0,
                    "contract_hash": contract_hash,
                    "source_revision": after_snap["revision"],
                    "before_ref": str(prefix.with_suffix(".before.json")),
                    "after_ref": str(prefix.with_suffix(".after.json")),
                }
            )

        before1 = scope.snapshot(root, state)
        if stage_replacement == "git_mv":
            git("mv", deleted_test, replacement_test)
            (root / replacement_test).write_text("test('test_strip_vt_control', () => {});\n")
            git("add", replacement_test)
        elif stage_replacement == "git_mv_rename":
            git("mv", deleted_test, replacement_test)
        elif stage_replacement == "git_mv_dirty":
            git("mv", deleted_test, replacement_test)
            (root / replacement_test).write_text("edited after mv without restaging\n")
        else:
            git("rm", deleted_test)
            (root / replacement_test).parent.mkdir(parents=True, exist_ok=True)
            (root / replacement_test).write_text("test('test_strip_vt_control', () => {});\n")
            if stage_replacement == "intent_to_add":
                git("add", "-N", replacement_test)
            elif stage_replacement == "staged":
                git("add", replacement_test)
        (root / lib_files[0]).write_text("new help v1\n" if second_build else "new help\n")
        (root / lib_files[1]).write_text("new cmd\n")
        after1 = scope.snapshot(root, state)
        if record_builder:
            record_attempt(before1, after1, contract["hash"])

        if revise_before_second_build:
            state["contract_history"] = [copy.deepcopy(contract)]
            contract2, event2 = make_contract(superseded_entries, revision=2, origin="superseded_tests_correction")
            state["goal_contract"] = contract2
            state["user_events"].append(event2)

        if second_build:
            before2 = scope.snapshot(root, state)
            (root / lib_files[0]).write_text("new help v2\n")
            after2 = scope.snapshot(root, state)
            if record_builder:
                record_attempt(before2, after2, state["goal_contract"]["hash"])

        current = scope.snapshot(root, state)
        state["regression_proof"] = {
            "verdict": "PASS",
            "base": parent,
            "source_revision": current["revision"],
            "execution_context": {"contract_identity": util.digest(state["goal_contract"])},
            "deleted_test_ids": {
                deleted_test: {
                    "sha256": orig_sha,
                    "tests": [f"{deleted_test}::{test_name}" for test_name in deleted_tests],
                }
            },
        }
        return root, run, parent, state, current, git

    def test_approved_superseded_staged_deletion_with_intent_to_add_delivers_and_hands_off_review(self):
        fixtures = (
            (
                "commander_js_layout",
                {
                    "deleted_test": "tests/help.stripAnsi.test.js",
                    "replacement_test": "tests/stripVTControlCharacters.test.js",
                    "keep_test": "tests/other.test.js",
                    "lib_files": ("lib/help.js", "lib/command.js"),
                    "deleted_tests": ("stripAnsi strips SGR", "stripAnsi strips OSC"),
                    "second_build": True,
                },
            ),
            (
                "alternate_python_layout",
                {
                    "deleted_test": "spec/legacy_color.test.py",
                    "replacement_test": "spec/vt_strip.test.py",
                    "keep_test": "spec/keep.test.py",
                    "lib_files": ("src/format.py", "src/render.py"),
                    "deleted_tests": ("test_legacy_sgr", "test_legacy_osc"),
                    "second_build": True,
                    "revise_before_second_build": True,
                },
            ),
            (
                "git_mv_superseded_replacement",
                {
                    "deleted_test": "tests/old_ansi.test.js",
                    "replacement_test": "tests/new_vt.test.js",
                    "keep_test": "tests/keep.test.js",
                    "lib_files": ("lib/ansi.js", "lib/output.js"),
                    "deleted_tests": ("removes escape codes",),
                    "stage_replacement": "git_mv",
                },
            ),
        )
        for label, kwargs in fixtures:
            with self.subTest(fixture=label):
                root, run, parent, state, current, git = self._superseded_deletion_fixture(**kwargs)
                expected_tree = trees.content_files(current)
                status_before = git("status", "--porcelain")
                self.assertIn(kwargs["deleted_test"], status_before)
                self.assertIn(kwargs["replacement_test"], status_before)

                # Exercise the exact before_review handoff that precedes final model review:
                # delivery must commit the verified diff, refresh proof on HEAD, and return False
                # so final model review runs against the exact delivered tree.
                reviewed_revisions = []

                def fake_proof(st, stage, ws, rdir):
                    snap = scope.snapshot(ws, st)
                    reviewed_revisions.append(snap["revision"])
                    st["regression_proof"]["source_revision"] = snap["revision"]
                    return False

                with (
                    patch("autocode_regression.before_review", side_effect=fake_proof),
                    patch("autocode_regression.required", return_value=True),
                    patch("autocode_regression.complete", return_value=True),
                ):
                    waited = result.before_review(state, "review_completion", root, run)
                self.assertFalse(waited)
                after = scope.snapshot(root, state)
                self.assertEqual(2, len(reviewed_revisions))
                self.assertEqual([current["revision"], after["revision"]], reviewed_revisions)
                self.assertEqual("", git("status", "--porcelain"))
                self.assertEqual("1", git("rev-list", "--count", parent + "..HEAD"))
                self.assertEqual(expected_tree, trees.tree_files(root, after["head"]))
                self.assertEqual(expected_tree, trees.content_files(after))
                self.assertEqual(
                    {
                        f"D\t{kwargs['deleted_test']}",
                        f"A\t{kwargs['replacement_test']}",
                        f"M\t{kwargs['lib_files'][0]}",
                        f"M\t{kwargs['lib_files'][1]}",
                    },
                    set(git("diff-tree", "--no-commit-id", "--name-status", "--no-renames", "-r", "HEAD").splitlines()),
                )
                self.assertTrue(delivery.ready(state, after))

    def test_unowned_or_unapproved_staged_deletions_refuse_and_preserve_index_byte_for_byte(self):
        cases = (
            "recreated_after_proof",
            "rm_cached_on_disk",
            "recreated_empty_intent_to_add",
            "changed_replacement_after_proof",
            "stale_staged_replacement",
            "git_mv_with_unstaged_edit",
            "missing_supersession",
            "partial_supersession",
            "unsuperseded_git_mv",
            "unrelated_prestaged_edit",
            "unrelated_staged_deletion",
            "prestaged_deletion_before_builder",
            "manual_git_rm_after_builder_rm",
            "missing_builder_capture",
            "unapproved_builder_contract",
            "merge_conflict_unmerged_stages",
            "other_file_unmerged_conflict",
            "dangling_intent_to_add",
        )
        for case in cases:
            with self.subTest(case=case):
                kwargs: dict = {}
                if case == "missing_supersession":
                    kwargs["superseded"] = []
                elif case == "partial_supersession":
                    kwargs["superseded"] = [{"file": "tests/help.stripAnsi.test.js", "test": "stripAnsi strips SGR"}]
                elif case == "unsuperseded_git_mv":
                    kwargs["stage_replacement"] = "git_mv_rename"
                    kwargs["superseded"] = []
                elif case == "git_mv_with_unstaged_edit":
                    kwargs["stage_replacement"] = "git_mv_dirty"
                elif case == "stale_staged_replacement":
                    kwargs["stage_replacement"] = "staged"
                elif case == "missing_builder_capture":
                    kwargs["record_builder"] = False

                root, run, parent, state, _current, git = self._superseded_deletion_fixture(**kwargs)

                if case == "recreated_after_proof":
                    (root / "tests/help.stripAnsi.test.js").write_text("recreated after proof\n")
                elif case == "rm_cached_on_disk":
                    (root / "tests/help.stripAnsi.test.js").write_text("kept on disk\n")
                    exclude = root / ".git/info/exclude"
                    exclude.write_text(exclude.read_text() + "\ntests/help.stripAnsi.test.js\n")
                elif case == "recreated_empty_intent_to_add":
                    (root / "tests/help.stripAnsi.test.js").write_text("")
                    git("add", "-N", "tests/help.stripAnsi.test.js")
                elif case == "changed_replacement_after_proof":
                    (root / "tests/stripVTControlCharacters.test.js").write_text("unverified replacement bytes\n")
                elif case == "stale_staged_replacement":
                    (root / "tests/stripVTControlCharacters.test.js").write_text("unstaged drift\n")
                elif case == "unrelated_prestaged_edit":
                    (root / "lib/help.js").write_text("pre-staged user edit\n")
                    git("add", "lib/help.js")
                    (root / "lib/help.js").write_text("new help\n")
                elif case == "unrelated_staged_deletion":
                    git("rm", "tests/other.test.js")
                    state["goal_contract"]["body"]["milestones"][0]["affected_paths"].append("tests/other.test.js")
                    contract = {
                        "task_id": "task",
                        "revision": 2,
                        "body": state["goal_contract"]["body"],
                    }
                    contract["hash"] = util.digest(contract)
                    ev = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(contract)}
                    contract.update(approval_status="approved", approval_event=ev, origin="revise_plan")
                    state["contract_history"] = [copy.deepcopy(state["goal_contract"])]
                    state["goal_contract"] = contract
                    state["user_events"].append(ev)
                    state["regression_proof"]["source_revision"] = scope.snapshot(root, state)["revision"]
                    state["regression_proof"]["execution_context"]["contract_identity"] = util.digest(contract)
                elif case == "prestaged_deletion_before_builder":
                    # User staged the deletion BEFORE Builder started: Builder's before_ref lacks the file.
                    before_path = Path(state["stages"][0]["before_ref"])
                    before_snap = util.read(before_path)
                    before_snap["files"].pop("tests/help.stripAnsi.test.js", None)
                    before_snap["revision"] = util.digest({"head": before_snap["head"], "files": before_snap["files"]})
                    util.atomic_json(before_path, before_snap)
                elif case == "manual_git_rm_after_builder_rm":
                    # Builder used plain rm (snapshot recorded "deleted"), then someone ran git rm outside Builder.
                    after_path = Path(state["stages"][0]["after_ref"])
                    after_snap = util.read(after_path)
                    after_snap["files"]["tests/help.stripAnsi.test.js"] = "deleted"
                    after_snap["revision"] = util.digest({"head": after_snap["head"], "files": after_snap["files"]})
                    util.atomic_json(after_path, after_snap)
                    state["stages"][0]["source_revision"] = after_snap["revision"]
                elif case == "unapproved_builder_contract":
                    state["stages"][0]["contract_hash"] = "forged-unapproved-plan"
                elif case in ("merge_conflict_unmerged_stages", "other_file_unmerged_conflict"):
                    target = (
                        "tests/help.stripAnsi.test.js"
                        if case == "merge_conflict_unmerged_stages"
                        else "tests/other.test.js"
                    )
                    proc = subprocess.run(
                        ["git", "-C", str(root), "hash-object", "-w", "--stdin"],
                        input="conflict side\n",
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    blob = proc.stdout.strip()
                    base_blob = git("rev-parse", f"{parent}:{target}")
                    info = f"100644 {base_blob} 1\t{target}\n100644 {blob} 3\t{target}\n"
                    subprocess.run(
                        ["git", "-C", str(root), "update-index", "--index-info"],
                        input=info,
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                elif case == "dangling_intent_to_add":
                    (root / "tests/dangling.test.js").write_text("temp\n")
                    git("add", "-N", "tests/dangling.test.js")
                    (root / "tests/dangling.test.js").unlink()
                    # Clear staged deletion so we specifically test the dangling intent-to-add entry:
                    git("restore", "--staged", "--worktree", "tests/help.stripAnsi.test.js")

                index_path = root / ".git/index"
                status_before = git("--no-optional-locks", "status", "--porcelain")
                snap_now = scope.snapshot(root, state)
                index_before = index_path.read_bytes()
                with self.assertRaisesRegex(ValueError, "Staged work must be reconciled before atomic Git delivery"):
                    delivery.prepare(state, root, snap_now)
                self.assertEqual(
                    index_before, index_path.read_bytes(), "Refusal must preserve .git/index byte-for-byte"
                )
                self.assertEqual(status_before, git("--no-optional-locks", "status", "--porcelain"))
                self.assertEqual(parent, git("rev-parse", "HEAD"))
                self.assertFalse((run / "git-delivery.json").exists())

    def test_superseded_staged_deletion_coexists_with_local_prior_review_report(self):
        root, _run, parent, state, _current, git = self._superseded_deletion_fixture()
        report = root / "review/findings.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report_bytes = b'{"verdict": "request_changes", "findings": []}\n'
        report.write_bytes(report_bytes)
        report.chmod(0o644)
        state["review"] = {
            "report_path": "review/findings.json",
            "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
        }
        # Refresh builder captures and regression proof so the authenticated local report is present throughout.
        after_snap = scope.snapshot(root, state)
        after_path = Path(state["stages"][-1]["after_ref"])
        util.atomic_json(after_path, after_snap)
        state["stages"][-1]["source_revision"] = after_snap["revision"]
        state["regression_proof"]["source_revision"] = after_snap["revision"]

        # Intent-to-add on the local-only report must still refuse and preserve .git/index byte-for-byte.
        git("add", "-N", "review/findings.json")
        index_path = root / ".git/index"
        index_before = index_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Staged work must be reconciled before atomic Git delivery"):
            delivery.prepare(state, root, scope.snapshot(root, state))
        self.assertEqual(index_before, index_path.read_bytes())
        git("rm", "--cached", "-q", "review/findings.json")

        # Keeping the report untracked delivers only the verified diff while leaving review/findings.json local.
        self.assertTrue(delivery.prepare(state, root, scope.snapshot(root, state)))
        self.assertEqual("1", git("rev-list", "--count", parent + "..HEAD"))
        self.assertEqual(
            {
                "D\ttests/help.stripAnsi.test.js",
                "A\ttests/stripVTControlCharacters.test.js",
                "M\tlib/help.js",
                "M\tlib/command.js",
            },
            set(git("diff-tree", "--no-commit-id", "--name-status", "--no-renames", "-r", "HEAD").splitlines()),
        )
        self.assertEqual(report_bytes, report.read_bytes())
        self.assertEqual("?? review/findings.json", git("status", "--porcelain", "--untracked-files=all"))
        self.assertTrue(delivery.ready(state, scope.snapshot(root, state)))
