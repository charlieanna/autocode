"""Task worktrees deliver to their branch and can be cleaned up; Builder checkouts retire."""

import contextlib
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
import unittest.mock
from datetime import datetime
from functools import partial
from pathlib import Path

import autocode_check_replay as check_replay
import autocode_contract_identity as identity
import autocode_follow_up as follow_up
import autocode_git_delivery as git_delivery
import autocode_project_delivery as project_delivery
import autocode_registry as registry
import autocode_source_scope as source_scope
import autocode_util as util
import autocode_verify as verify
import autocode_workspaces as w
import autocode_worktrees as worktrees
from goal_fixtures import body

from . import test_subprocess


def git(root, *args):
    return w.git(root, *args)


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        self.project.mkdir()
        git(self.project, "init", "-q")
        git(self.project, "config", "user.name", "T")
        git(self.project, "config", "user.email", "t@example.test")
        (self.project / "app.txt").write_text("committed\n")
        git(self.project, "add", "app.txt")
        git(self.project, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")

    def task(self, status="TASK_COMPLETE", name="Add greeting"):
        data = w.create(self.project, name)
        tree = Path(data["workspace"])
        (tree / "greet.py").write_text("print('hi')\n")
        run = tree / ".autocode" / "runs" / "r1"
        run.mkdir(parents=True)
        state = {
            "status": status,
            "task": name,
            "run_dir": str(run),
            "workspace": str(tree),
            "project_workspace": str(self.project),
            "task_branch": data["branch"],
            "goal_contract": {"revision": 1},
        }
        (run / "state.json").write_text(json.dumps(state))
        return data, tree, state

    def clean(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = worktrees.cli(["--workspace", str(self.project), *args])
        return code, out.getvalue()


class DeliverTests(Fixture):
    def test_completion_commits_to_the_branch_without_moving_head(self):
        data, tree, state = self.task()
        head = git(tree, "rev-parse", "HEAD")
        note = worktrees.deliver(state, tree)
        self.assertIn(data["branch"], note)
        self.assertEqual(head, git(tree, "rev-parse", "HEAD"), "the completion evidence is pinned to HEAD")
        self.assertEqual("print('hi')", git(self.project, "show", f"{data['branch']}:greet.py"))
        self.assertEqual(data["base_commit"], git(self.project, "rev-parse", f"{data['branch']}^"))
        self.assertNotIn(".autocode", git(self.project, "ls-tree", "-r", "--name-only", data["branch"]))
        tip = git(self.project, "rev-parse", data["branch"])
        worktrees.deliver(state, tree)
        self.assertEqual(tip, git(self.project, "rev-parse", data["branch"]), "repeating adds no commit")
        (tree / "greet.py").write_text("print('hello')\n")
        worktrees.deliver(state, tree)
        self.assertEqual(tip, git(self.project, "rev-parse", f"{data['branch']}^"), "later work stacks on top")

    def test_completion_commits_when_autocode_state_is_gitignored(self):
        (self.project / ".gitignore").write_text(".autocode/\n.autocode-ui/\n__pycache__/\n*.pyc\n")
        git(self.project, "add", ".gitignore")
        git(self.project, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "ignore state")
        data, tree, state = self.task()
        note = worktrees.deliver(state, tree)
        self.assertIn("Delivered on branch", note)
        listed = git(self.project, "ls-tree", "-r", "--name-only", data["branch"])
        self.assertIn("greet.py", listed)
        self.assertNotIn(".autocode", listed)

    def test_completion_delivers_a_legacy_run_without_a_recorded_branch(self):
        data, tree, state = self.task()
        legacy = {key: value for key, value in state.items() if key != "task_branch"}
        head = git(tree, "rev-parse", "HEAD")
        note = worktrees.deliver(legacy, tree)
        self.assertIn(f"Delivered on branch {data['branch']}", note)
        self.assertEqual("print('hi')", git(self.project, "show", f"{data['branch']}:greet.py"))
        self.assertEqual(head, git(tree, "rev-parse", "HEAD"))

    def test_delivery_requires_the_runs_exact_worktree_identity(self):
        data, tree, state = self.task()
        tip = git(self.project, "rev-parse", data["branch"])
        unbound = {
            key: value for key, value in state.items() if key not in ("workspace", "project_workspace", "task_branch")
        }
        legacy = {key: value for key, value in state.items() if key != "task_branch"}
        cases = (
            unbound,
            {**state, "workspace": str(self.project)},
            {**state, "project_workspace": str(tree)},
            {**state, "task_branch": data["branch"] + "-other"},
            {**state, "task_branch": None},
            {key: value for key, value in legacy.items() if key != "workspace"},
            {**legacy, "project_workspace": str(tree)},
        )
        for candidate in cases:
            with self.subTest(state=candidate):
                self.assertEqual("", worktrees.deliver(candidate, tree))
                self.assertEqual(tip, git(self.project, "rev-parse", data["branch"]))

    def test_only_completed_task_worktrees_deliver(self):
        data, tree, state = self.task(status="PAUSED_NO_PROGRESS")
        self.assertEqual("", worktrees.deliver(state, tree))
        self.assertEqual("", worktrees.deliver({**state, "status": "TASK_COMPLETE"}, self.project))
        # A program writes the same metadata without kind "task"; its branch is the program's.
        meta = tree / ".autocode" / "task-workspace.json"
        meta.write_text(
            json.dumps({key: value for key, value in json.loads(meta.read_text()).items() if key != "kind"})
        )
        self.assertEqual("", worktrees.deliver({**state, "status": "TASK_COMPLETE"}, tree))
        self.assertEqual(data["base_commit"], git(self.project, "rev-parse", data["branch"]))

    def _two_turn_worktree(self, *, atomic=True):
        """A default task worktree with an authenticated Turn 1 review/findings.json and limited Turn 2 fix."""
        data = w.create(self.project, "Review then fix")
        tree = Path(data["workspace"])
        run = tree / ".autocode" / "runs" / "r1"
        run.mkdir(parents=True)
        before_ref = run / "turn1.before.json"
        util.atomic_json(before_ref, util.snapshot(tree))

        review_plan = body()
        review_plan["git_delivery"] = None
        review_plan["milestones"] = [
            {
                "id": "M1",
                "objective": "Review",
                "acceptance_criteria": ["C1"],
                "affected_paths": ["review/findings.json"],
            }
        ]
        review_contract = {"task_id": "t", "revision": 1, "body": review_plan}
        review_contract["hash"] = util.digest(review_contract)
        review_event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(review_contract)}
        review_contract.update(approval_status="approved", approval_event=review_event, origin="draft_plan")

        state = {
            "version": 3,
            "task_id": "t",
            "status": "TASK_COMPLETE",
            "phase": "COMPLETE",
            "completed_at": "2026-12-16T00:00:00Z",
            "task": "Review and write review/findings.json",
            "run_dir": str(run),
            "workspace": str(tree),
            "project_workspace": str(self.project),
            "task_branch": data["branch"],
            "base_commit": data["base_commit"],
            "settings": {},
            "workflow": {"kind": "review", "reason": "review", "signals": [], "source": "model", "then": "draft_plan"},
            "goal_contract": review_contract,
            "user_events": [review_event],
        }
        report = tree / "review/findings.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report_bytes = b'{"verdict": "request_changes", "findings": [{"id": "F1"}]}\n'
        report.write_bytes(report_bytes)
        report.chmod(0o644)
        after_turn1 = source_scope.snapshot(tree, state)
        after_ref = run / "turn1.after.json"
        util.atomic_json(after_ref, after_turn1)
        state["stages"] = [
            {"stage": "requirements_gather", "exit_code": 0, "before_ref": str(before_ref)},
            {
                "stage": "builder",
                "exit_code": 0,
                "contract_hash": review_contract["hash"],
                "source_revision": after_turn1["revision"],
                "before_ref": str(before_ref),
                "after_ref": str(after_ref),
            },
        ]
        state["validation"] = {
            "verdict": "PASS",
            "source_revision": after_turn1["revision"],
            "contract_hash": review_contract["hash"],
            "contract_revision": review_contract["revision"],
        }

        follow_up.accept(state, "Fix them.", tree, "2026-12-16T00:01:00Z")
        state["workflow"] = {"kind": "build", "reason": "fix", "signals": [], "source": "model", "then": "draft_plan"}
        fix_plan = body()
        fix_plan["git_delivery"] = {"kind": "atomic_commit", "message": "Fix blocking findings"} if atomic else None
        fix_plan["milestones"] = [
            {
                "id": "M1",
                "objective": "Fix",
                "acceptance_criteria": ["C1"],
                "affected_paths": ["greet.py"],
            }
        ]
        fix_contract = {"task_id": "t", "revision": 2, "body": fix_plan}
        fix_contract["hash"] = util.digest(fix_contract)
        fix_event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(fix_contract)}
        fix_contract.update(approval_status="approved", approval_event=fix_event, origin="revise_plan")
        state["contract_history"] = [review_contract]
        state["validation_archive"] = [{"reason": "Superseded", "validation": state["validation"]}]
        state["goal_contract"] = fix_contract
        state["user_events"].append(fix_event)
        (tree / "greet.py").write_text("print('fixed')\n")
        if atomic:
            self.assertTrue(git_delivery.prepare(state, tree, source_scope.snapshot(tree, state)))
        state["status"] = "TASK_COMPLETE"
        (run / "state.json").write_text(json.dumps(state))
        return data, tree, run, state, report, report_bytes

    def test_default_branch_replay_matches_delivery_with_untracked_and_tracked_reports(self):
        for tracked in (False, True):
            with self.subTest(tracked=tracked):
                if tracked:
                    prior = self.project / "review/findings.json"
                    prior.parent.mkdir()
                    prior.write_text("{}\n")
                    git(self.project, "add", "review/findings.json")
                    git(self.project, "commit", "-qm", "Track original findings")
                data, tree, run, state, report, original = self._two_turn_worktree(atomic=False)
                revision = source_scope.snapshot(tree, state)["revision"]
                command = (
                    "git diff --exit-code HEAD -- review/findings.json" if tracked else "test ! -e review/findings.json"
                )
                replay = check_replay.replay(
                    [{"command": command, "exit_code": 0, "evidence_ref": "event:test"}],
                    tree,
                    run,
                    {"stage": "tester", "source_revision": revision},
                    partial(verify.scratch_run, expected_source_revision=revision),
                    approved_state=state,
                )
                self.assertEqual("PASS", replay["verdict"])
                self.assertIn("Delivered on branch", worktrees.deliver(state, tree))
                self.assertEqual("", git(tree, "diff", "HEAD", data["branch"], "--", "review/findings.json"))
                self.assertEqual(original, report.read_bytes())

    def test_scratch_project_replay_omits_local_report_but_in_place_replay_keeps_it(self):
        _, _, _, state, report, original = self._two_turn_worktree(atomic=False)
        state.pop("task_branch")
        state.pop("project_workspace")
        project = w.bootstrap(self.project.parent)
        (project / "review").mkdir()
        local = project / "review/findings.json"
        local.write_bytes(original)
        local.chmod(stat.S_IMODE(report.stat().st_mode))
        state.update(
            workspace=str(project), workspace_bootstrap={"selected": str(self.project.parent), "project": str(project)}
        )
        run = project / ".autocode/runs/test"
        self.assertIsNone(
            check_replay.probe(
                "test ! -e review/findings.json", project, run / "scratch", verify.scratch_run, state=state
            )
        )
        state.pop("workspace_bootstrap")
        self.assertIsNone(
            check_replay.probe(
                "test -f review/findings.json", project, run / "in-place", verify.scratch_run, state=state
            )
        )
        self.assertEqual(original, local.read_bytes())

    def test_worktree_deliver_assess_and_project_delivery_keep_prior_review_report_local(self):
        # 1) Atomic delivery in a task worktree: worktrees.deliver must NOT detach HEAD or add a second commit
        # containing review/findings.json, and clean-worktrees (assess) must see the branch as holding its source.
        data, tree, _run, state, report, report_bytes = self._two_turn_worktree(atomic=True)
        expected_mode = stat.S_IMODE(report.lstat().st_mode)
        head_before = git(tree, "rev-parse", "HEAD")
        note = worktrees.deliver(state, tree)
        self.assertIn(data["branch"], note)
        self.assertEqual(head_before, git(tree, "rev-parse", "HEAD"))
        self.assertEqual(f"refs/heads/{data['branch']}", git(tree, "symbolic-ref", "HEAD"))
        self.assertEqual("1", git(self.project, "rev-list", "--count", f"{data['base_commit']}..{data['branch']}"))
        self.assertNotIn("review/findings.json", git(self.project, "ls-tree", "-r", "--name-only", data["branch"]))
        self.assertIn("greet.py", git(self.project, "ls-tree", "-r", "--name-only", data["branch"]))
        self.assertEqual(report_bytes, report.read_bytes())

        registered = worktrees._registered(self.project)
        ok, reason = worktrees.assess(self.project, tree, data["branch"], registered)
        self.assertTrue(ok, reason)

        # Tampering with the local report (mode, bytes, symlink, hardlink, unrelated sibling) makes assess refuse.
        report.chmod(0o600 if expected_mode != 0o600 else 0o640)
        self.assertFalse(worktrees.assess(self.project, tree, data["branch"], registered)[0])
        report.chmod(0o755)
        self.assertFalse(worktrees.assess(self.project, tree, data["branch"], registered)[0])
        report.chmod(expected_mode)
        self.assertTrue(worktrees.assess(self.project, tree, data["branch"], registered)[0])

        report.write_bytes(report_bytes + b"tampered\n")
        self.assertFalse(worktrees.assess(self.project, tree, data["branch"], registered)[0])
        report.write_bytes(report_bytes)
        report.chmod(expected_mode)

        mirror = tree / ".autocode/mirror.json"
        mirror.write_bytes(report_bytes)
        mirror.chmod(expected_mode)
        report.unlink()
        report.symlink_to(mirror)
        self.assertFalse(worktrees.assess(self.project, tree, data["branch"], registered)[0])
        report.unlink()
        os.link(mirror, report)
        self.assertFalse(worktrees.assess(self.project, tree, data["branch"], registered)[0])
        report.unlink()
        report.write_bytes(report_bytes)
        report.chmod(expected_mode)
        (tree / "review/extra.json").write_text("{}\n")
        self.assertFalse(worktrees.assess(self.project, tree, data["branch"], registered)[0])
        (tree / "review/extra.json").unlink()
        self.assertTrue(worktrees.assess(self.project, tree, data["branch"], registered)[0])

        # 2) Non-atomic task-worktree delivery and scratch project_delivery also exclude the local report.
        data2, tree2, _run2, state2, report2, report2_bytes = self._two_turn_worktree(atomic=False)
        worktrees.deliver(state2, tree2)
        listed2 = git(self.project, "ls-tree", "-r", "--name-only", data2["branch"])
        self.assertIn("greet.py", listed2)
        self.assertNotIn("review/findings.json", listed2)
        self.assertEqual(report2_bytes, report2.read_bytes())

        commit_id = project_delivery._commit(state2, tree2)
        self.assertIsNotNone(commit_id)
        self.assertNotIn("review/findings.json", git(tree2, "ls-tree", "-r", "--name-only", commit_id))
        self.assertIn("greet.py", git(tree2, "ls-tree", "-r", "--name-only", commit_id))


class CleanTests(Fixture):
    def test_dry_run_then_remove_keeps_branch_and_archives_records(self):
        data, tree, state = self.task()
        worktrees.deliver(state, tree)
        code, out = self.clean()
        self.assertEqual(0, code)
        self.assertIn("dry run", out)
        self.assertTrue(tree.is_dir())
        code, out = self.clean("--yes")
        self.assertEqual(0, code, out)
        self.assertFalse(tree.exists())
        self.assertIn(data["branch"], git(self.project, "branch", "--list", data["branch"]))
        archived = self.project / ".autocode" / "archive" / tree.name
        self.assertEqual("TASK_COMPLETE", json.loads((archived / "runs" / "r1" / "state.json").read_text())["status"])
        self.assertEqual("", git(self.project, "status", "--porcelain", "--untracked-files=all"))
        self.assertEqual(1, git(self.project, "worktree", "list", "--porcelain").count("worktree "))

    def test_removing_a_worktree_forgets_its_runs_in_the_shared_registry(self):
        """#2319: the run stayed registered after clean-worktrees, so `runs --all` listed it as unreadable
        ("Run state.json is unavailable") for good."""
        home = Path(self.project.parent, "home")
        with unittest.mock.patch.dict(os.environ, {"AUTOCODE_HOME": str(home)}):
            data, tree, state = self.task()
            registry.register_run(tree, tree / ".autocode" / "runs" / "r1", state)
            self.assertEqual(1, len(registry.listing()["runs"]))
            worktrees.deliver(state, tree)
            code, out = self.clean("--yes")
            self.assertEqual(0, code, out)
            self.assertEqual([], registry.listing()["runs"])
            self.assertTrue((home / "registry.json").is_file())
        self.assertFalse(tree.exists())
        archived = self.project / ".autocode" / "archive" / tree.name / "runs" / "r1" / "state.json"
        self.assertTrue(archived.is_file())

    def test_removing_a_worktree_never_creates_a_registry(self):
        """A registry kept inside the worktree went with it; forgetting must not make a new one."""
        home = Path(self.project.parent, "no-such-home")
        with unittest.mock.patch.dict(os.environ, {"AUTOCODE_HOME": str(home)}):
            data, tree, state = self.task()
            worktrees.deliver(state, tree)
            code, out = self.clean("--yes")
        self.assertEqual(0, code, out)
        self.assertFalse(home.exists())

    def test_unfinished_undelivered_program_and_locked_worktrees_are_kept(self):
        _, unfinished, _ = self.task(status="PAUSED_NO_PROGRESS", name="one")
        _, undelivered, _ = self.task(name="two")
        _, program, state = self.task(name="three")
        worktrees.deliver(state, program)
        programs = self.project / ".autocode" / "programs" / "p1"
        programs.mkdir(parents=True)
        (programs / "state.json").write_text(json.dumps({"workstreams": {"a": {"workspace": str(program)}}}))
        _, locked, state = self.task(name="four")
        worktrees.deliver(state, locked)
        with open(locked / ".autocode" / "runs" / "r1" / "writer.lock", "a+") as handle:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            code, out = self.clean("--yes")
        self.assertEqual(0, code, out)
        self.assertIn("PAUSED_NO_PROGRESS", out)
        # The keep reason names steps that exist; "abandon" named none (#2365).
        self.assertNotIn("abandon", out)
        self.assertIn(
            f"finish it, or drop it yourself with git -C {self.project} worktree remove --force {unfinished} "
            "(its run records go with it)",
            out,
        )
        self.assertIn("commit it to the branch first", out)
        self.assertIn("owned by an `autocode program`", out)
        self.assertIn("holds its lock", out)
        for tree in (unfinished, undelivered, program, locked):
            self.assertTrue((tree / ".git").exists(), tree)

    def test_nested_builder_checkout_is_removed_with_its_task_but_its_records_are_archived(self):
        data, tree, state = self.task()
        worktrees.deliver(state, tree)
        builder = tree / ".autocode" / "builders" / "b1" / "1"
        builder.parent.mkdir(parents=True)
        git(self.project, "worktree", "add", "-q", "-b", "autocode/builder-b1-1", str(builder), data["base_commit"])
        (builder / ".autocode" / "runs" / "builder-b1-1").mkdir(parents=True)
        (builder / ".autocode" / "runs" / "builder-b1-1" / "result.json").write_text("{}")
        code, out = self.clean("--yes")
        self.assertEqual(0, code, out)
        archived = self.project / ".autocode" / "archive" / tree.name
        self.assertTrue(
            (archived / "builders" / "b1" / "1" / ".autocode" / "runs" / "builder-b1-1" / "result.json").is_file()
        )
        self.assertFalse((archived / "builders" / "b1" / "1" / ".git").exists())
        self.assertEqual("", git(self.project, "branch", "--list", "autocode/builder-*"))
        self.assertEqual(1, git(self.project, "worktree", "list", "--porcelain").count("worktree "))

    def test_clean_worktrees_json_output(self):
        self.task()
        code, out = self.clean("--json")
        self.assertEqual(0, code)
        data = json.loads(out)
        self.assertEqual(str(self.project), data["project"])
        self.assertFalse(data["failed"])
        self.assertGreater(len(data["worktrees"]), 0)
        self.assertIn("action", data["worktrees"][0])

    def test_clean_worktrees_json_yes_output(self):
        _, tree, state = self.task()
        worktrees.deliver(state, tree)
        code, out = self.clean("--json", "--yes")
        self.assertEqual(0, code)
        data = json.loads(out)
        self.assertFalse(data["failed"])
        actions = [entry["action"] for entry in data["worktrees"]]
        self.assertIn("removed", actions)

    def test_clean_worktrees_json_empty_output(self):
        code, out = self.clean("--json")
        self.assertEqual(0, code)
        data = json.loads(out)
        self.assertEqual([], data["worktrees"])


class RemoveCheckoutTests(Fixture):
    def test_records_stay_in_place_and_an_interrupted_removal_is_finished(self):
        tree = self.project / ".autocode" / "builders" / "b1" / "1"
        tree.parent.mkdir(parents=True)
        git(self.project, "worktree", "add", "-q", "-b", "autocode/builder-b1-1", str(tree), "HEAD")
        (tree / ".autocode" / "runs").mkdir(parents=True)
        (tree / ".autocode" / "runs" / "result.json").write_text("{}")
        (tree / "edited.txt").write_text("worker change\n")
        worktrees.remove_checkout(self.project, tree)
        self.assertEqual(["runs"], [p.name for p in (tree / ".autocode").iterdir()])
        self.assertEqual([".autocode"], [p.name for p in tree.iterdir()])
        # A crash after moving the records aside: the next call puts them back.
        os.replace(tree / ".autocode", tree.parent / ".1-records")
        worktrees.remove_checkout(self.project, tree)
        self.assertTrue((tree / ".autocode" / "runs" / "result.json").is_file())
        self.assertFalse((tree.parent / ".1-records").exists())


class CliTests(unittest.TestCase):
    def test_a_completed_worktree_run_delivers_stays_current_and_cleans_up(self):
        flow = test_subprocess.SubprocessFlow()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        env = {**flow.env, "AUTOCODE_FIXTURE_MODE": "no-human"}
        run = lambda *args, **kw: subprocess.run(
            [*flow.entry, *args], cwd=flow.root, env=env, text=True, capture_output=True, timeout=60, **kw
        )
        result = run(
            "--workspace", str(flow.project), "--engine", "codex", "--chat", "Build greeting", input="CLI\nyes\n"
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Delivered on branch autocode/build-greeting-", result.stdout)
        (tree,) = (flow.project / ".autocode" / "worktrees").iterdir()
        # The delivery line names the merge command, not only the clean-up one.
        self.assertIn(f"`autocode merge --workspace {flow.project} {tree}`", result.stdout)
        run_dir = next(tree.glob(".autocode/runs/*"))
        status = json.loads(run("--workspace", str(flow.project), "--run-dir", str(run_dir), "--status").stdout)
        self.assertEqual("TASK_COMPLETE", status["status"])
        # From the project without --run-dir: the only run, finished, shown read-only.
        bare = subprocess.run(
            [*flow.entry, "--status"], cwd=flow.project, env=env, text=True, capture_output=True, timeout=60
        )
        self.assertEqual(0, bare.returncode, bare.stderr)
        bare_status = json.loads(bare.stdout)
        for payload in (status, bare_status):
            observation = payload["view"]["observation"]
            self.assertEqual(1, observation["version"])
            # Each read has its own sample, while all saved-state identity and task data must match.
            datetime.fromisoformat(observation.pop("sampled_at"))
        self.assertEqual(status, bare_status)
        self.assertIn(f"Using the saved run {run_dir.resolve()} (TASK_COMPLETE, the latest finished run)", bare.stderr)
        self.assertTrue(status["completion_current"])
        branch = status["task_branch"]
        self.assertIn("greet.py", git(flow.project, "ls-tree", "--name-only", branch))
        result = run("clean-worktrees", "--workspace", str(flow.project), "--yes")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse(tree.exists())
        self.assertIn("greet.py", git(flow.project, "ls-tree", "--name-only", branch))
        memory_path = flow.project / ".autocode" / "project.json"
        self.assertTrue(memory_path.is_file())
        self.assertEqual(1, json.loads(memory_path.read_text())["version"])
        self.assertEqual(
            "?? .autocode/project.json",
            git(flow.project, "status", "--porcelain", "--untracked-files=all"),
        )


if __name__ == "__main__":
    unittest.main()
