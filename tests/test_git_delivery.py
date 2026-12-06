"""Controller-owned atomic local delivery, using real Git and no models."""

import copy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import autocode_completion_result as result
import autocode_contract_identity as identity
import autocode_git_delivery as delivery
import autocode_git_reconcile as reconcile
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_source_scope as scope
import autocode_util as util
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
