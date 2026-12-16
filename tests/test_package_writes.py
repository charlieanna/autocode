"""A package run's change outside its package is a runner finding (#711).

The ledger rules are pure over a state dict; the check before review runs on a real Git checkout through
autocode_regression.before_review, in a run that owes no regression proof, and the --accept-completion
refusal (autocode_package_writes.refuse) on the same checkout.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import autocode_completion as completion
import autocode_findings as findings_ledger
import autocode_package_writes as package_writes
import autocode_regression as regression
import autocode_runner_files as runner_files
import autocode_source_scope as source_scope
import autocode_util as util
from autocode_contract_identity import token

from tests.test_package_scope import GREET, MONOREPO, OTHER
from tests.test_verify import Project

BASE = "b" * 40
AUTHOR = ["-c", "user.name=t", "-c", "user.email=t@example.test"]


def package_state(package=GREET):
    return {"settings": {"package": package} if package else {}, "findings_ledger": []}


def runner_rows(state):
    return [row for row in state.get("findings_ledger") or [] if row.get("source") == "runner"]


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def approve(state, affected_paths):
    """Give ``state`` an approved contract whose one milestone declares ``affected_paths`` (its source paths)."""
    contract = {
        "task_id": "fixture",
        "revision": 1,
        "body": {
            "task_kind": "build",
            "acceptance_criteria": [],
            "milestones": [{"id": "M1", "affected_paths": affected_paths}],
            "open_blocking_questions": [],
        },
    }
    contract["hash"] = util.digest(contract)
    event = {"actor": "user_cli", "token": token(contract)}
    contract.update(approval_status="approved", approval_event=event)
    state.update(goal_contract=contract, user_events=[event])
    return state


class Reconcile(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="package-writes-")
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)

    def reconcile(self, state, changes, revision):
        return package_writes.reconcile(state, self.workspace, changes, revision, BASE)

    def test_a_run_of_the_whole_repository_is_left_unchanged(self):
        state = package_state(None)
        self.assertIsNone(self.reconcile(state, {"README.md": "modified"}, "r1"))
        self.assertEqual({"settings": {}, "findings_ledger": []}, state)
        self.assertIsNone(package_writes.context({}))
        self.assertIsNone(package_writes.context(None))

    def test_changes_inside_the_package_open_nothing(self):
        state = package_state()
        changes = {f"{GREET}/greet.py": "modified", f"{GREET}/sub/new.py": "added", f"{GREET}/old.py": "deleted"}
        self.assertIsNone(self.reconcile(state, changes, "r1"))
        self.assertEqual([], state["findings_ledger"])

    def test_each_change_outside_is_named_in_one_blocking_runner_finding(self):
        state = package_state()
        changes = {
            f"{GREET}/greet.py": "modified",
            f"{OTHER}/other.py": "modified",
            f"{OTHER}/new.py": "added",
            "README.md": "deleted",
            "packages/greeter/x.py": "added",
            GREET: "added",  # a file at the package path is not inside it
        }
        row = self.reconcile(state, changes, "r1")
        outside = {
            GREET: "added",
            "README.md": "deleted",
            "packages/greeter/x.py": "added",
            f"{OTHER}/new.py": "added",
            f"{OTHER}/other.py": "modified",
        }
        self.assertEqual(outside, row["paths"])
        self.assertEqual(list(sorted(outside)), list(row["paths"]))
        self.assertEqual(("runner", "open", True, None), (row["source"], row["status"], row["blocking"], row["scope"]))
        for path, change in outside.items():
            self.assertIn(f"{path} ({change})", row["finding"])
        self.assertNotIn(f"{GREET}/greet.py", row["finding"])
        self.assertIn(BASE[:12], row["finding"])
        # Restoring the content alone does not clear a changed mode (changed_files reports it as modified).
        self.assertIn(
            "a file restored with the same content but a different mode still counts as modified", row["finding"]
        )
        # The ordinary gate: completion and every stage's open_findings carry it.
        self.assertEqual([row], findings_ledger.blocking_entries(state))
        self.assertIn(row["id"], completion.ledger_rejection(state))
        self.assertIn(f"Files outside the package {GREET}/ changed", completion.ledger_rejection(state))
        self.assertEqual([row["id"]], [item["id"] for item in findings_ledger.handoff(state)])

    def test_one_finding_follows_the_changes_and_counts_each_new_source_once(self):
        state = package_state()
        first = self.reconcile(state, {f"{OTHER}/other.py": "modified"}, "r1")
        again = self.reconcile(state, {f"{OTHER}/other.py": "modified"}, "r1")
        self.assertIs(first, again)
        self.assertEqual(1, first["times_reported"])
        later = self.reconcile(state, {"README.md": "modified"}, "r2")
        self.assertIs(first, later)
        self.assertEqual(
            (2, {"README.md": "modified"}, "r2"), (later["times_reported"], later["paths"], later["source_revision"])
        )
        self.assertNotIn(OTHER, later["finding"])
        self.assertEqual(1, len(runner_rows(state)))

    def test_only_the_runner_check_closes_it(self):
        state = package_state()
        row = self.reconcile(state, {f"{OTHER}/other.py": "modified"}, "r1")
        # A reviewer's disposition applies to its own findings only.
        findings_ledger.record_validation(
            state,
            {
                "verdict": "PASS",
                "findings": [],
                "finding_dispositions": [{"id": row["id"], "disposition": "resolved", "evidence": "x"}],
            },
            {"output": "validator-01.json"},
        )
        self.assertEqual("open", row["status"])
        self.assertIsNone(self.reconcile(state, {f"{GREET}/greet.py": "modified"}, "r2"))
        self.assertEqual("resolved", row["status"])
        self.assertIn(f"no file outside the package {GREET}/ changed", row["resolution_evidence"])
        self.assertEqual([], findings_ledger.blocking_entries(state))

    def test_the_next_check_opens_a_new_finding_after_a_user_closes_one(self):
        # --accept-completion runs the same check (Checkout's refusal test, tests.test_package_scope_cli).
        state = package_state()
        row = self.reconcile(state, {"pnpm-lock.yaml": "modified"}, "r1")
        findings_ledger.settle(row, "resolved", resolved_by="user", resolution_evidence="lockfile is fine")
        reopened = self.reconcile(state, {"pnpm-lock.yaml": "modified"}, "r1")
        self.assertNotEqual(row["id"], reopened["id"])
        self.assertEqual([reopened], findings_ledger.blocking_entries(state))

    def test_the_builder_handoff_names_the_write_scope_and_allows_its_evidence_directory(self):
        scope = package_writes.context({"package": GREET})
        self.assertEqual(f"{GREET}/", scope["package"])
        self.assertIn(f"{GREET}/: change only files inside it", scope["instruction"])
        self.assertNotIn("{", scope["instruction"])
        # builder_artifact_policy asks for optional evidence under .autocode/: the scope must not forbid it.
        self.assertIn(
            "optional evidence written under builder_artifact_policy.evidence_directory is fine", scope["instruction"]
        )
        self.assertNotIn("leave those as they are too", scope["instruction"])


class Checkout(unittest.TestCase):
    """The check before review and the --accept-completion refusal, on a real checkout, in a build that owes
    no regression proof."""

    def setUp(self):
        self.project = Project({**MONOREPO, ".gitignore": "build/\n"})
        self.addCleanup(self.project.close)
        temp = tempfile.TemporaryDirectory(prefix="package-writes-")
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)

    def state(self, package=GREET):
        return {
            "base_commit": self.project.base,
            "settings": {"package": package} if package else {},
            "goal_contract": {"body": {"task_kind": "build", "acceptance_criteria": [], "milestones": [{"id": "M1"}]}},
        }

    def test_each_tester_and_completion_reviewer_dispatch_checks_and_no_other(self):
        self.project.write({f"{GREET}/greet.py": "print('changed')\n", f"{OTHER}/other.py": "VALUE = 2\n"})
        for stage in (None, "builder", "plan_task", "review_change", "review_design", "check_design"):
            with self.subTest(stage=stage):
                state = self.state()
                regression.before_review(state, stage, self.project.root, self.run_dir)
                self.assertEqual([], runner_rows(state))
        for stage in ("tester", "review_checkpoint", "review_completion"):
            with self.subTest(stage=stage):
                state = self.state()
                self.assertFalse(regression.required(state))
                regression.before_review(state, stage, self.project.root, self.run_dir)
                (row,) = runner_rows(state)
                self.assertEqual({f"{OTHER}/other.py": "modified"}, row["paths"])
                self.assertNotIn("regression_proof", state)

    def test_a_change_outside_the_package_is_cleared_when_it_is_gone(self):
        root = self.project.root
        original = (root / OTHER / "other.py").read_text()
        self.project.write(
            {
                f"{GREET}/greet.py": "print('changed')\n",
                f"{OTHER}/other.py": "def answer():\n    return 41 + 1\n",
                # AutoCode's own files, bytecode and a file Git ignores are not changes.
                ".autocode/evidence/check.txt": "evidence\n",
                f"{GREET}/__pycache__/greet.cpython-313.pyc": "bytecode",
                "build/out.txt": "built\n",
            }
        )
        state = self.state()
        regression.before_review(state, "tester", root, self.run_dir)
        (row,) = runner_rows(state)
        self.assertEqual({f"{OTHER}/other.py": "modified"}, row["paths"])
        self.assertEqual("open", row["status"])
        (root / OTHER / "other.py").write_text(original)
        shutil.rmtree(root / ".autocode")
        regression.before_review(state, "review_completion", root, self.run_dir)
        self.assertEqual("resolved", row["status"])

    def test_a_mode_change_alone_counts(self):
        (self.project.root / OTHER / "other.py").chmod(0o755)
        state = self.state()
        regression.before_review(state, "tester", self.project.root, self.run_dir)
        (row,) = runner_rows(state)
        self.assertEqual({f"{OTHER}/other.py": "modified"}, row["paths"])

    def test_an_ignored_file_counts_only_where_the_approved_plan_declares_it(self):
        # The check reads changed_files with the approved plan's source paths, as the proof does.
        self.project.write({f"{GREET}/greet.py": "print('changed')\n", "build/out.txt": "built\n"})
        undeclared = approve(self.state(), [f"{GREET}/greet.py"])
        regression.before_review(undeclared, "tester", self.project.root, self.run_dir)
        self.assertEqual([], runner_rows(undeclared))
        declared = approve(self.state(), [f"{GREET}/greet.py", "build/out.txt"])
        regression.before_review(declared, "tester", self.project.root, self.run_dir)
        (row,) = runner_rows(declared)
        self.assertEqual({"build/out.txt": "added"}, row["paths"])

    def test_accept_completion_is_refused_while_a_change_outside_the_package_is_there(self):
        root = self.project.root
        state = self.state()
        self.assertIsNone(package_writes.refuse(state, root))
        self.project.write({"README.md": "# edited\n"})
        with self.assertRaises(ValueError) as refused:
            package_writes.refuse(state, root)
        self.assertIn("Completion acceptance requires no change outside the package.", str(refused.exception))
        self.assertIn("README.md (modified)", str(refused.exception))
        # A person closing the finding accepts nothing: the next refusal checks again.
        (row,) = runner_rows(state)
        findings_ledger.settle(row, "resolved", resolved_by="user", resolution_evidence="fine")
        with self.assertRaises(ValueError):
            package_writes.refuse(state, root)
        git(root, "checkout", "--", "README.md")
        self.assertIsNone(package_writes.refuse(state, root))
        self.assertEqual([], findings_ledger.blocking_entries(state))
        whole = self.state(package=None)
        self.project.write({"README.md": "# edited\n"})
        self.assertIsNone(package_writes.refuse(whole, root))
        self.assertNotIn("findings_ledger", whole)


class RunnerFiles(unittest.TestCase):
    """The files the runner wrote for the run: exempt while unchanged where it recorded their content."""

    def setUp(self):
        self.project = Project(MONOREPO)
        self.addCleanup(self.project.close)
        temp = tempfile.TemporaryDirectory(prefix="package-writes-")
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)
        self.state = {
            "base_commit": self.project.base,
            "settings": {"package": GREET},
            "workflow": {"kind": "bugfix"},
            "goal_contract": {"body": {"task_kind": "build", "acceptance_criteria": [], "milestones": [{"id": "M1"}]}},
        }
        self.project.write({f"{GREET}/greet.py": "print('changed')\n"})

    def check(self):
        regression.before_review(self.state, "tester", self.project.root, self.run_dir)
        return runner_rows(self.state)

    def test_a_report_with_a_saved_hash_is_compared_and_path_only_files_are_left_out_unread(self):
        report = self.project.root / "review/findings.json"
        report.parent.mkdir()
        report.write_text('{"findings": []}\n')
        self.project.write({"docs/design/blockers.json": "{}\n", "docs/design/plan.md": "# Plan\n"})
        self.state.update(
            review={
                "report_path": "review/findings.json",
                "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
            },
            # A blockers file a run saved before it recorded the hash: path only.
            design_check={"blockers": "docs/design/blockers.json"},
            # An earlier turn's report and what else it wrote (autocode_follow_up).
            turns=[{"previous": {"wrote": ["review/findings.json", "docs/design/plan.md"]}}],
        )
        self.assertEqual([], self.check())
        # Recorded by path only, an edit to them is not seen.
        self.project.write({"docs/design/blockers.json": '{"edited": true}\n', "docs/design/plan.md": "# Edited\n"})
        self.assertEqual([], self.check())
        # The report's saved hash is: an edited report is reported, as the runner's file.
        report.write_text('{"findings": [], "edited": true}\n')
        (row,) = self.check()
        self.assertEqual(({}, {"review/findings.json": "added"}), (row["paths"], row["runner_files"]))
        # The Builder's own change outside the package is named beside it.
        self.project.write({"README.md": "# edited\n"})
        (row,) = self.check()
        self.assertEqual({"README.md": "modified"}, row["paths"])

    def test_a_design_check_blockers_file_with_a_saved_hash_is_compared_like_a_report(self):
        path = "docs/design/design.blockers.json"
        blockers = self.project.root / path
        blockers.parent.mkdir(parents=True)
        blockers.write_text('{"conflicts": [{"design_says": "s"}]}\n')
        self.state.update(
            design_check={
                "blockers": path,
                "blockers_sha256": hashlib.sha256(blockers.read_bytes()).hexdigest(),
            }
        )
        self.assertEqual([], self.check())
        blockers.write_text('{"conflicts": [], "edited": true}\n')
        (row,) = self.check()
        self.assertEqual(({}, {path: "added"}, {}), (row["paths"], row["runner_files"], row["held"]))
        self.assertIn(f"The runner wrote {path} for this run, and it changed since", row["finding"])
        # Put back, it is the runner's again and the finding closes.
        blockers.write_text('{"conflicts": [{"design_says": "s"}]}\n')
        self.assertEqual([], [row for row in self.check() if row["status"] == "open"])
        self.assertEqual("resolved", row["status"])

    def test_runner_files_reject_mode_change_and_symlink_and_authenticate_prior_review_artifacts(self):
        before_ref = self.run_dir / "turn1.before.json"
        util.atomic_json(before_ref, util.snapshot(self.project.root))
        report = self.project.root / "review/findings.json"
        report.parent.mkdir()
        raw = b'{"findings": []}\n'
        report.write_bytes(raw)
        report.chmod(0o644)
        mode = stat.S_IMODE(report.lstat().st_mode)
        sha = hashlib.sha256(raw).hexdigest()

        turn1_contract = {
            "task_id": "fixture",
            "revision": 1,
            "body": {
                "task_kind": "build",
                "acceptance_criteria": [],
                "milestones": [{"id": "M1", "affected_paths": ["review/findings.json"]}],
                "open_blocking_questions": [],
            },
        }
        turn1_contract["hash"] = util.digest(turn1_contract)
        turn1_event = {"kind": "goal_approval", "actor": "user_cli", "token": token(turn1_contract)}
        turn1_contract.update(approval_status="approved", approval_event=turn1_event, origin="draft_plan")
        after_state = {"goal_contract": turn1_contract, "user_events": [turn1_event]}
        after_snap = source_scope.snapshot(self.project.root, after_state)
        after_ref = self.run_dir / "turn1.after.json"
        util.atomic_json(after_ref, after_snap)

        self.state.update(
            run_dir=str(self.run_dir),
            contract_history=[turn1_contract],
            user_events=[turn1_event],
            validation_archive=[
                {
                    "reason": "Superseded",
                    "validation": {
                        "verdict": "PASS",
                        "contract_hash": turn1_contract["hash"],
                        "source_revision": after_snap["revision"],
                    },
                }
            ],
            stages=[
                {"stage": "requirements_gather", "exit_code": 0, "before_ref": str(before_ref)},
                {
                    "stage": "builder",
                    "exit_code": 0,
                    "contract_hash": turn1_contract["hash"],
                    "source_revision": after_snap["revision"],
                    "before_ref": str(before_ref),
                    "after_ref": str(after_ref),
                },
            ],
            turns=[
                {
                    "stage_index": 2,
                    "previous": {
                        "workflow": "review",
                        "status": "TASK_COMPLETE",
                        "wrote": ["review/findings.json"],
                        "review_artifacts": [
                            {
                                "path": "review/findings.json",
                                "sha256": sha,
                                "mode": mode,
                                "kind": "file",
                                "provenance": {
                                    "source": "validated_turn",
                                    "contract_hash": turn1_contract["hash"],
                                    "source_revision": after_snap["revision"],
                                    "before_ref": str(before_ref),
                                    "after_ref": str(after_ref),
                                },
                            }
                        ],
                    },
                }
            ],
        )
        # Intact prior-turn review artifact is exempt.
        self.assertEqual([], self.check())
        # Changing mode (exec or non-exec) turns it into a tampered runner file finding.
        report.chmod(0o755)
        (row,) = self.check()
        self.assertEqual(({}, {"review/findings.json": "added"}), (row["paths"], row["runner_files"]))
        # Replacing it with a symlink or hardlink pointing to identical bytes is also refused.
        mirror = self.run_dir / "mirror.json"
        mirror.write_bytes(raw)
        mirror.chmod(mode)
        report.unlink()
        report.symlink_to(mirror)
        (row,) = self.check()
        self.assertEqual(({}, {"review/findings.json": "added"}), (row["paths"], row["runner_files"]))
        report.unlink()
        os.link(mirror, report)
        (row,) = self.check()
        self.assertEqual(({}, {"review/findings.json": "added"}), (row["paths"], row["runner_files"]))
        # Editing bytes is also reported (no longer ignored via path-only previous.wrote).
        report.unlink()
        report.write_bytes(raw + b" ")
        report.chmod(mode)
        (row,) = self.check()
        self.assertEqual(({}, {"review/findings.json": "added"}), (row["paths"], row["runner_files"]))
        # Restoring exact bytes and mode clears the runner finding.
        report.write_bytes(raw)
        report.chmod(mode)
        self.assertEqual([], [item for item in self.check() if item["status"] == "open"])
        # Forged review_artifacts without valid Turn 1 provenance are never authenticated by runner_files().
        forged = {
            "turns": [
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
        }
        self.assertEqual((set(), set()), runner_files.runner_files(forged, self.project.root))


class Launch(unittest.TestCase):
    """What an in-place checkout holds outside the package at launch that the run's base cannot hold."""

    def checkout(self, *, held=True):
        """A two-package checkout; with ``held``, beside the person's submodule with uncommitted work in
        libs/lib and an untracked Git repository in vendored/. An in-place base (verify.commit_worktree)
        cannot hold either, so changed_files reports them against any base."""
        project = Project(MONOREPO)
        self.addCleanup(project.close)
        temp = tempfile.TemporaryDirectory(prefix="package-writes-")
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)
        root = Path(project.root)
        if held:
            library = Project({"lib.c": "int lib;\n"})
            self.addCleanup(library.close)
            git(root, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library.root), "libs/lib")
            git(root, *AUTHOR, "commit", "-qm", "add a submodule")
            (root / "libs/lib/lib.c").write_text("int lib = 1;\n")
            nested = root / "vendored"
            nested.mkdir()
            git(nested, "init", "-q")
            (nested / "x.txt").write_text("vendored\n")
            git(nested, "add", "x.txt")
            git(nested, *AUTHOR, "commit", "-qm", "vendored")
        return root

    def launched(self, root, package=GREET):
        state = {"settings": {"package": package} if package else {}}
        regression.start(state, root, self.run_dir, package)
        return state

    def check(self, state, root):
        regression.before_review(state, "tester", root, self.run_dir)
        return runner_rows(state)

    def test_every_new_package_run_records_what_its_checkout_held(self):
        root = self.checkout(held=False)
        self.assertEqual({}, self.launched(root)["package_outside_at_launch"])
        self.assertNotIn("package_outside_at_launch", self.launched(root, package=None))
        root = self.checkout()
        self.assertEqual(
            {"libs/lib": "modified", "vendored/": "added"}, self.launched(root)["package_outside_at_launch"]
        )

    def test_held_git_work_is_left_out_while_it_is_still_a_repository(self):
        root = self.checkout()
        state = self.launched(root)
        (root / GREET / "greet.py").write_text("print('changed')\n")
        (root / "README.md").write_text("# edited\n")
        (root / "libs/lib/lib.c").write_text("int lib = 2;\n")  # a later change inside it is not seen
        (row,) = self.check(state, root)
        self.assertEqual(({"README.md": "modified"}, {}), (row["paths"], row["held"]))

    def test_held_git_work_deleted_or_replaced_is_reported_and_left_to_the_person(self):
        def delete_the_submodule(root):
            shutil.rmtree(root / "libs/lib")

        def replace_the_submodule_with_a_file(root):
            shutil.rmtree(root / "libs/lib")
            (root / "libs/lib").write_text("not a submodule\n")

        def unmake_the_repository_and_add_code(root):
            shutil.rmtree(root / "vendored/.git")
            (root / "vendored/new.py").write_text("VALUE = 1\n")

        for change, held in (
            (delete_the_submodule, {"libs/lib": "deleted"}),
            (replace_the_submodule_with_a_file, {"libs/lib": "no longer a Git repository"}),
            (unmake_the_repository_and_add_code, {"vendored/": "no longer a Git repository"}),
        ):
            with self.subTest(change=change.__name__):
                root = self.checkout()
                state = self.launched(root)
                change(root)
                (row,) = self.check(state, root)
                self.assertEqual(({}, held), (row["paths"], row["held"]))
                self.assertIn("Do not delete, move or reset anything there: the person must restore it", row["finding"])
                # Never the generic advice, which would have the Builder delete the person's files.
                self.assertNotIn("remove an added file", row["finding"])
                self.assertNotIn("vendored/x.txt", row["finding"])
                self.assertNotIn("vendored/new.py", row["finding"])

    def test_the_persons_untracked_repository_deleted_entirely_does_not_hold_the_run(self):
        # The launch record says the checkout held vendored/ as added: the base cannot hold it, and
        # once the person removes it entirely nothing of it is left to hold against the candidate (#711).
        root = self.checkout()
        state = self.launched(root)
        shutil.rmtree(root / "vendored")
        self.assertEqual([], self.check(state, root))
        self.assertEqual([], state.get("findings_ledger") or [])
        (root / "README.md").write_text("# edited\n")
        (row,) = self.check(state, root)
        self.assertEqual(({"README.md": "modified"}, {}), (row["paths"], row["held"]))
        self.assertNotIn("vendored", row["finding"])

    def test_a_run_saved_without_the_launch_record_never_reports_a_nested_repository(self):
        # A package run started before the record existed: it cannot tell what the checkout held at launch.
        root = self.checkout()
        saved = self.launched(root)
        legacy = {key: value for key, value in saved.items() if key != "package_outside_at_launch"}
        (root / GREET / "greet.py").write_text("print('changed')\n")
        (root / "README.md").write_text("# edited\n")
        (row,) = self.check(legacy, root)
        self.assertEqual({"README.md": "modified"}, row["paths"])
        self.assertNotIn("vendored", row["finding"])
        self.assertNotIn("libs/lib", row["finding"])


if __name__ == "__main__":
    unittest.main()
