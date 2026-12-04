"""`autocode runs`: every row is the run's own status view, never a second reading of it."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import autocode_launch_record as launch_record
import autocode_registry as registry
import autocode_run_view as run_view
import autocode_runs_command as runs


def project(**written: dict) -> Path:
    """A workspace whose .autocode/runs holds exactly these checkpoints."""
    root = Path(tempfile.mkdtemp()).resolve()
    (root / ".git").mkdir()
    for name, state in written.items():
        run_dir = root / ".autocode" / "runs" / name
        run_dir.mkdir(parents=True)
        saved = {"version": 3, "workspace": str(root), "task": f"build {name}", "status": "RUNNING", **state}
        (run_dir / "state.json").write_text(json.dumps(saved))
    return root


def capture(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = runs.cli(argv)
    return code, out.getvalue(), err.getvalue()


class FleetRowsTests(unittest.TestCase):
    def setUp(self):
        self.root = project(
            waiting={"status": "PAUSED_REQUESTED", "stop_reason": "paused on request", "iteration": 2},
            working={"status": "RUNNING", "iteration": 1, "phase": "BUILDING", "next_stage": "builder"},
            finished={"status": "TASK_COMPLETE", "iteration": 3},
        )
        broken = self.root / ".autocode" / "runs" / "broken"
        broken.mkdir(parents=True)
        (broken / "state.json").write_text("{not json")

    def test_a_run_awaiting_a_person_leads_the_table_with_its_own_command(self):
        rows = runs.rows(self.root)
        self.assertEqual(runs.NEEDS, rows[0]["bucket"])
        self.assertEqual("resume", rows[0]["needs"])
        self.assertIn("--resume-paused", rows[0]["next_command"])
        self.assertIn(str(rows[0]["run_dir"]), rows[0]["next_command"])

    def test_each_row_carries_the_core_words_for_its_status_and_next_stage(self):
        """A client (the runs board) shows these rather than turning codes into words itself."""
        import autocode_status_label as status_label

        by_name = {item["name"]: item for item in runs.rows(self.root)}
        self.assertEqual(status_label.label("TASK_COMPLETE"), by_name["finished"]["status_label"])
        self.assertEqual(status_label.label(by_name["waiting"]["status"]), by_name["waiting"]["status_label"])
        self.assertEqual("Builder", by_name["working"]["next_stage_label"])

    def test_working_settled_and_unreadable_runs_stay_apart(self):
        self.assertEqual(
            {"waiting": runs.NEEDS, "working": runs.NEEDS, "finished": runs.SETTLED, "broken": runs.UNREADABLE},
            {item["name"]: item["bucket"] for item in runs.rows(self.root)},
        )
        self.assertEqual(
            {"total": 4, runs.NEEDS: 2, runs.WORKING: 0, runs.SETTLED: 1, runs.UNREADABLE: 1},
            runs.counts(runs.rows(self.root)),
        )

    def test_a_run_saved_for_the_person_to_continue_needs_them(self):
        """#2332: a ready controller receipt means nothing runs the RUNNING checkpoint until the named
        command is run; the row sat under "working"."""
        import autocode_controller_owner as owners
        import autocode_util as util

        run_dir = self.root / ".autocode" / "runs" / "working"
        state = json.loads((run_dir / "state.json").read_text())

        def persist(path, saved):
            util.atomic_json(path, saved)
            owners.checkpoint(path, saved)

        with util.run_lock(run_dir), owners.Owner(state, run_dir, persist) as owner:
            owner.result(0, ready=True)
        row = next(item for item in runs.rows(self.root) if item["name"] == "working")
        self.assertEqual((runs.NEEDS, True, "RUNNING"), (row["bucket"], row["ready_to_continue"], row["status"]))
        self.assertTrue(row["next_command"])
        rendered = runs.render(runs.rows(self.root), str(self.root))
        self.assertIn(
            "Ready to continue", rendered.split("  working (", 1)[0] if "  working (" in rendered else rendered
        )
        self.assertEqual(2, runs.counts(runs.rows(self.root))[runs.NEEDS])
        # The checkpoint moved on: the receipt no longer vouches for it.
        (run_dir / "state.json").write_text(json.dumps({**state, "iteration": 2}))
        row = next(item for item in runs.rows(self.root) if item["name"] == "working")
        self.assertEqual((runs.WORKING, False), (row["bucket"], row["ready_to_continue"]))

    def test_a_run_that_cannot_be_read_is_shown_with_its_reason(self):
        broken = next(item for item in runs.rows(self.root) if item["name"] == "broken")
        self.assertEqual("checkpoint_malformed", broken["availability"])
        self.assertTrue(broken["reason"])
        self.assertIn("broken", runs.render(runs.rows(self.root), str(self.root)))

    def test_live_launch_before_first_checkpoint_is_working_without_an_action(self):
        run_dir = self.root / ".autocode" / "runs" / "starting"
        run_dir.mkdir()
        launch_record.write(run_dir, "resolving_models", workspace=self.root)
        row = runs.row(self.root, run_dir, time.time())
        self.assertEqual("working", row["bucket"])
        self.assertEqual("starting", row["availability"])
        self.assertIn("resolving", row["reason"])
        self.assertIsNone(row["next_command"])
        self.assertFalse(row["ready_to_continue"])

    def test_dead_or_foreign_launch_does_not_hide_a_missing_checkpoint(self):
        run_dir = self.root / ".autocode" / "runs" / "starting"
        run_dir.mkdir()
        launch_record.write(run_dir, "preparing_run", workspace=self.root)
        record = launch_record.read(run_dir)
        for changed in ({"owner_alive": False}, {"owner_alive": None}, {"workspace": "/other"}):
            with (
                self.subTest(changed=changed),
                mock.patch.object(launch_record, "read", return_value={**record, **changed}),
            ):
                row = runs.row(self.root, run_dir, time.time())
                self.assertEqual("unreadable", row["bucket"])
                self.assertEqual("checkpoint_missing", row["availability"])

    def test_live_launch_does_not_hide_a_symlinked_checkpoint(self):
        run_dir = self.root / ".autocode" / "runs" / "starting"
        run_dir.mkdir()
        launch_record.write(run_dir, "preparing_run", workspace=self.root)
        (run_dir / "state.json").symlink_to(self.root / "missing")
        row = runs.row(self.root, run_dir, time.time())
        self.assertEqual("unreadable", row["bucket"])
        self.assertEqual("checkpoint_missing", row["availability"])

    def test_a_command_that_could_discard_an_uncertain_attempt_is_not_offered(self):
        """Only the run itself can tell a repairable report from an attempt to set aside."""
        root = project(
            uncertain={
                "status": "PAUSED_INVALID_OUTPUT",
                "iteration": 1,
                "active_stage": {"stage": "builder", "output": "001/terra-01.json", "iteration": 1},
            }
        )
        row = next(item for item in runs.rows(root) if item["name"] == "uncertain")
        self.assertNotIn("--abandon-stage", row["next_command"])
        self.assertIn("--status", row["next_command"])
        self.assertIn("001/terra-01", row["reason"])

    def test_the_all_projects_table_names_each_runs_workspace(self):
        """`runs --all` lists every registered project; a run's name alone does not say whose it is (#2379)."""
        entries = runs.rows(self.root)
        text = runs.render(entries, "all registered projects", now=time.time(), name_workspace=True)
        self.assertIn(f"in {self.root}", text)
        self.assertNotIn(f"in {self.root}", runs.render(entries, str(self.root), now=time.time()))

    def test_the_table_groups_rows_and_prints_the_action_under_each(self):
        text = runs.render(runs.rows(self.root), str(self.root), now=time.time())
        self.assertIn(f"{runs.NEEDS} (2)", text)
        self.assertIn("-> autocode --run-dir", text)
        self.assertIn("working", text.split(f"  {runs.NEEDS} (2)", 1)[1])

    def _persist(self):
        import autocode_controller_owner as owners
        import autocode_util as util

        def persist(path, saved):
            util.atomic_json(path, saved)
            owners.checkpoint(path, saved)

        return persist

    def _make_run(self, name, **extra):
        import autocode_util as util

        run_dir = self.root / ".autocode" / "runs" / name
        run_dir.mkdir(parents=True)
        state = {
            "version": 3,
            "workspace": str(self.root),
            "task": f"build {name}",
            "status": "RUNNING",
            "iteration": 1,
            "sessions": {},
            "next_stage": "builder",
            "phase": "BUILDING",
            **extra,
        }
        util.atomic_json(run_dir / "state.json", state)
        return run_dir

    def _receipt_run(self, name):
        """A schema-valid receipt whose recorded controller no longer owns the checkpoint (#3287)."""
        import autocode_controller_owner as owners
        import autocode_util as util

        run_dir = self._make_run(name)
        state = util.read(run_dir / "state.json")
        with util.run_lock(run_dir), owners.Owner(state, run_dir, self._persist()) as owner:
            owner.result(0, ready=True)
        receipt = util.read(run_dir / owners.FILE)
        receipt.update(disposition="running", exit_code=None, exited_at=None)
        util.atomic_json(run_dir / owners.FILE, receipt)
        return run_dir, receipt

    def test_ac1_dead_controller_rows_project_the_pause(self):
        """#3287: a controller positively gone displays PAUSED_CONTROLLER_EXIT with its resume command."""
        import autocode_controller_owner as owners
        import autocode_process as processes
        import autocode_util as util

        dead, _ = self._receipt_run("deadpid")
        reuse, reuse_receipt = self._receipt_run("reuse")
        stale = self._make_run("stale-ready")
        stale_state = util.read(stale / "state.json")
        with util.run_lock(stale), owners.Owner(stale_state, stale, self._persist()) as owner:
            owner.result(0, ready=True)
        util.atomic_json(stale / "state.json", {**stale_state, "iteration": 2})

        identity = reuse_receipt["identity"]
        replaced = {**identity, "birth_identity": identity["birth_identity"] + 1, "state": "S"}
        fixtures = (
            ("working", None),
            ("deadpid", {}),
            ("reuse", {replaced["pid"]: replaced}),
            ("stale-ready", {}),
        )
        for name, table in fixtures:
            with self.subTest(run=name):
                if table is None:
                    entries = runs.rows(self.root)
                else:
                    with mock.patch.object(processes, "process_table", return_value=table):
                        entries = runs.rows(self.root)
                row = next(item for item in entries if item["name"] == name)
                self.assertEqual("PAUSED_CONTROLLER_EXIT", row["status"])
                # Resuming a run whose controller exited is AutoCode's step (#4358), and it waits for someone to take it.
                self.assertEqual("continue", row["needs"])
                self.assertIn("--resume-paused", row["next_command"])
                self.assertEqual(runs.NEEDS, row["bucket"])
                self.assertEqual("available", row["availability"])
                if name == "stale-ready":
                    self.assertIs(False, row["ready_to_continue"], "a moved-on checkpoint is never Ready to continue")
                table_text = runs.render([row], str(self.root), now=time.time())
                self.assertIn("needs you (1)", table_text)
                self.assertIn(name, table_text)
        with mock.patch.object(processes, "process_table", return_value={}):
            code, out, _ = capture(["--workspace", str(self.root), "--json"])
        self.assertEqual(0, code)
        statuses = {row["name"]: row.get("status") for row in json.loads(out)["runs"]}
        for name in ("working", "deadpid", "stale-ready"):
            self.assertEqual("PAUSED_CONTROLLER_EXIT", statuses[name])

    def test_ac2_ready_row_keeps_running_and_its_continue(self):
        """#3287: a deliberate ready handoff is not a lost controller; it reads Ready to continue (#2332)."""
        import autocode_controller_owner as owners
        import autocode_util as util

        run_dir = self.root / ".autocode" / "runs" / "working"
        state = json.loads((run_dir / "state.json").read_text())
        with util.run_lock(run_dir), owners.Owner(state, run_dir, self._persist()) as owner:
            owner.result(0, ready=True)
        expected = run_view.action(
            json.loads((run_dir / "state.json").read_text()), run_dir=run_dir, workspace=self.root
        )["next_command"]
        row = next(item for item in runs.rows(self.root) if item["name"] == "working")
        self.assertEqual("RUNNING", row["status"])
        self.assertEqual((runs.NEEDS, True), (row["bucket"], row["ready_to_continue"]))
        self.assertEqual(expected, row["next_command"])
        self.assertNotIn("--resume-paused", row["next_command"])
        rendered = runs.render(runs.rows(self.root), str(self.root))
        self.assertIn("Ready to continue", rendered)
        self.assertIn("needs you (2)", rendered)

    def test_ready_boundary_with_retained_stage_keeps_its_continue_action(self):
        import autocode_controller_owner as owners
        import autocode_util as util

        run_dir = self.root / ".autocode/runs/working"
        state = json.loads((run_dir / "state.json").read_text())
        state["active_stage"] = {"stage": "requirements_gather"}
        with util.run_lock(run_dir), owners.Owner(state, run_dir, self._persist()) as owner:
            owner.result(2, ready=True)
        row = next(item for item in runs.rows(self.root) if item["name"] == "working")
        self.assertEqual("RUNNING", row["status"])
        self.assertTrue(row["ready_to_continue"])
        self.assertIn("--no-chat", row["next_command"])
        self.assertNotIn("--resume-paused", row["next_command"])

    def test_uninspectable_workers_keep_one_readable_working_row(self):
        checkpoint = self.root / ".autocode/runs/working/state.json"
        original = json.loads(checkpoint.read_text())
        for metadata in (
            {"orchestration_batch": [{}]},
            {"orchestration_batch": {"workers": [1]}},
            {"active_stage": [{}]},
        ):
            with self.subTest(metadata=metadata):
                checkpoint.write_text(json.dumps({**original, **metadata}))
                saved = checkpoint.read_bytes()
                rows = runs.rows(self.root)
                self.assertEqual(4, len(rows))
                row = next(item for item in rows if item["name"] == "working")
                self.assertEqual(
                    (runs.WORKING, "available", "RUNNING"), (row["bucket"], row["availability"], row["status"])
                )
                code, output, error = capture(["--workspace", str(self.root), "--json"])
                self.assertEqual(0, code, error)
                self.assertIn("working", output)
                self.assertEqual(saved, checkpoint.read_bytes())

    def test_ac5_unknown_busy_midflight_and_live_keep_the_saved_claim(self):
        """Unknown inspection is never absence; a busy, live or mid-flight run keeps its saved claim."""
        import autocode_controller_owner as owners
        import autocode_process as processes
        import autocode_util as util

        from tests.test_status_command import ConsistentSampleTests

        def saved_claim(name):
            row = next(item for item in runs.rows(self.root) if item["name"] == name)
            self.assertEqual(runs.WORKING, row["bucket"])
            self.assertEqual("RUNNING", row["status"])
            self.assertFalse(row["ready_to_continue"])
            self.assertNotIn("--resume-paused", row["next_command"] or "")

        refuse, _ = self._receipt_run("refuse")
        with mock.patch.object(processes, "process_table", side_effect=processes.ProcessError("Unavailable")):
            saved_claim("refuse")
            observed = owners.inspect(util.read(refuse / "state.json"), refuse, self.root)
        self.assertEqual("unknown", observed["kind"])

        malformed, _ = self._receipt_run("malformed")
        (malformed / owners.FILE).write_text('{"schema":1,"schema":1}')
        saved_claim("malformed")
        self.assertEqual("unknown", owners.inspect(util.read(malformed / "state.json"), malformed, self.root)["kind"])

        locked = self._make_run("locked")
        with util.run_lock(locked):
            saved_claim("locked")
            self.assertEqual("busy", owners.inspect(util.read(locked / "state.json"), locked, self.root)["kind"])

        live = self._make_run("live")
        live_state = util.read(live / "state.json")
        with util.run_lock(live), owners.Owner(live_state, live, self._persist()) as owner:
            saved_claim("live")
            observed = owners.inspect(live_state, live, self.root)
            self.assertEqual("running", observed["kind"])
            self.assertTrue(observed["alive"])
            owner.result(0, ready=True)

        reuse, reuse_receipt = self._receipt_run("reuse")
        identity = reuse_receipt["identity"]
        replaced = {**identity, "birth_identity": identity["birth_identity"] + 1, "state": "S"}
        with mock.patch.object(processes, "process_table", return_value={replaced["pid"]: replaced}):
            observed = owners.inspect(util.read(reuse / "state.json"), reuse, self.root)
        self.assertEqual("ended", observed["kind"])
        self.assertIs(False, observed["alive"])

        midflight = self._make_run(
            "midflight", active_stage={"stage": "builder", "output": "001/builder-01.json", "iteration": 1}
        )
        mid_state = util.read(midflight / "state.json")
        real_inspect = owners.inspect

        def inspect(sample, run_dir, workspace, **_):
            return real_inspect(sample, run_dir, self.root)

        with (
            mock.patch.object(processes, "recorded_worker_state", return_value={"checked": True, "alive": False}),
            mock.patch.object(processes, "process_table", return_value={}),
        ):
            saved_claim("midflight")
            view = ConsistentSampleTests("test_an_unchanged_checkpoint_is_inspected_once").render(
                mid_state, midflight, inspect
            )
        self.assertEqual("RUNNING", view["status"])

        stale = self._make_run("stale-ready")
        stale_state = util.read(stale / "state.json")
        with util.run_lock(stale), owners.Owner(stale_state, stale, self._persist()) as owner:
            owner.result(0, ready=True)
        util.atomic_json(stale / "state.json", {**stale_state, "iteration": 2})
        row = next(item for item in runs.rows(self.root) if item["name"] == "stale-ready")
        self.assertEqual((runs.WORKING, False, "RUNNING"), (row["bucket"], row["ready_to_continue"], row["status"]))

        buckets = {item["name"]: item["bucket"] for item in runs.rows(self.root)}
        self.assertEqual(runs.NEEDS, buckets["waiting"])
        self.assertEqual(runs.SETTLED, buckets["finished"])

    def test_ac10_runs_rows_name_the_branch_and_the_plan_in_force(self):
        from autocode_contract_identity import token
        from autocode_util import digest

        branch = "autocode/sort-by-date-1a2b"
        approved_at = "2026-12-03T08:00:00Z"
        contract = {"task_id": "sort", "revision": 2, "body": {"open_blocking_questions": []}}
        contract["hash"] = digest(contract)
        approval = {"kind": "goal_approval", "actor": "user_cli", "at": approved_at, "token": token(contract)}
        contract.update(approval_status="approved", approval_event=approval)
        workspace = project(
            approved={
                "status": "TASK_COMPLETE",
                "task_branch": branch,
                "goal_contract": contract,
                "user_events": [approval],
            },
            in_place={"status": "TASK_COMPLETE"},
        )
        self.addCleanup(shutil.rmtree, workspace)
        runs_dir = workspace / ".autocode" / "runs"
        state_file = runs_dir / "approved" / "state.json"
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        saved["project_workspace"] = str(workspace)
        state_file.write_text(json.dumps(saved), encoding="utf-8")
        broken = runs_dir / "unreadable"
        broken.mkdir()
        (broken / "state.json").write_text("{not json", encoding="utf-8")
        starting = runs_dir / "starting"
        starting.mkdir()
        launch_record.write(starting, "resolving_models", workspace=workspace)

        rows = {row["name"]: row for row in runs.rows(workspace)}
        self.assertEqual({"approved", "in_place", "unreadable", "starting"}, set(rows))
        self.assertEqual("starting", rows["starting"]["availability"])
        self.assertEqual("checkpoint_malformed", rows["unreadable"]["availability"])
        self.assertEqual(branch, rows["approved"]["branch"])
        self.assertEqual({"revision": 2, "approved_at": approved_at}, rows["approved"]["approved_plan"])
        for name in ("in_place", "unreadable", "starting"):
            with self.subTest(name=name):
                self.assertIsNone(rows[name]["branch"])
                self.assertIsNone(rows[name]["approved_plan"])

    def test_ac6_availability_and_row_fields_unchanged(self):
        """availability names checkpoint readability, and the row field set does not grow (#3287)."""
        import autocode_process as processes

        fields = {
            "run_dir",
            "name",
            "title",
            "workspace",
            "bucket",
            "ready_to_continue",
            "availability",
            "status",
            "status_label",  # added for the VS Code Tasks board (2026-11-26), not by #3287
            "next_stage_label",
            "needs",
            "attention",
            "needs_reason",
            "pause_category",
            "pause_category_label",
            "phase",
            "next_stage",
            "iteration",
            "next_command",
            "reason",
            "updated_at",
            "changeset",
            "branch",
            "approved_plan",
        }
        row = next(item for item in runs.rows(self.root) if item["name"] == "working")
        self.assertEqual("available", row["availability"])
        self.assertEqual(fields, set(row))
        self._receipt_run("deadpid")
        with mock.patch.object(processes, "process_table", return_value={}):
            dead_row = next(item for item in runs.rows(self.root) if item["name"] == "deadpid")
        self.assertEqual("available", dead_row["availability"])
        self.assertEqual(fields, set(dead_row))

    def test_ac7_projection_is_deterministic_and_asks_no_one(self):
        """The same checkpoint lists identically twice, and no row asks the person anything (#3287)."""
        import autocode_controller_owner as owners
        import autocode_process as processes
        import autocode_util as util

        run_dir = self.root / ".autocode" / "runs" / "working"
        state = json.loads((run_dir / "state.json").read_text())
        with util.run_lock(run_dir), owners.Owner(state, run_dir, self._persist()) as owner:
            owner.result(0, ready=True)

        def document():
            code, out, _ = capture(["--workspace", str(self.root), "--json"])
            self.assertEqual(0, code)
            return json.loads(out)

        with mock.patch.object(processes, "process_table", return_value={}):
            first, second = document(), document()
        self.assertEqual(first["runs"], second["runs"])
        self.assertEqual({"schema", "scope", "workspace", "counts", "runs"}, set(first))
        for row in first["runs"]:
            for key in row:
                for word in ("question", "prompt", "token", "approval"):
                    self.assertNotIn(word, key.lower())


class IssueWorktreeRunsTests(unittest.TestCase):
    """Chat everywhere (#1731): a project's chat lists the runs of its autocode-issue worktrees too."""

    def test_an_issue_worktrees_run_is_one_of_the_projects_runs_in_its_own_workspace(self):
        root = project(local={"status": "RUNNING"})
        worktree = root / runs.ISSUE_WORKTREES / "acme-widgets-7"
        run_dir = worktree / ".autocode" / "runs" / "issue-run"
        run_dir.mkdir(parents=True)
        (worktree / ".git").write_text("gitdir: elsewhere\n")
        saved = {"version": 3, "workspace": str(worktree), "task": "Resolve GitHub issue", "status": "RUNNING"}
        (run_dir / "state.json").write_text(json.dumps(saved))
        listed = {Path(row["run_dir"]).name: Path(row["workspace"]) for row in runs.rows(root)}
        self.assertEqual({"local": root, "issue-run": worktree}, listed)

    def test_a_task_worktrees_run_is_one_of_the_projects_runs(self):
        """A task started without --in-place runs in .autocode/worktrees/<lane>; --status and resume find it,
        so `autocode runs` must not answer "No runs found" for it."""
        root = project(local={"status": "RUNNING"}).resolve()
        lane = root / ".autocode" / "worktrees" / "add-a-hello-script-0123456789"
        run_dir = lane / ".autocode" / "runs" / "lane-run"
        run_dir.mkdir(parents=True)
        (lane / ".git").write_text("gitdir: elsewhere\n")
        (lane / ".autocode" / "task-workspace.json").write_text(
            json.dumps({"workspace": str(lane), "project_workspace": str(root)})
        )
        saved = {"version": 3, "workspace": str(lane), "task": "Add a hello script", "status": "WAITING_FOR_USER"}
        (run_dir / "state.json").write_text(json.dumps(saved))
        listed = {Path(row["run_dir"]).name: Path(row["workspace"]) for row in runs.rows(root)}
        self.assertEqual({"local": root, "lane-run": lane}, listed)
        # Another project's lane, or one whose metadata names a different project, is not this project's run.
        (lane / ".autocode" / "task-workspace.json").write_text(
            json.dumps({"workspace": str(lane), "project_workspace": str(root / "elsewhere")})
        )
        self.assertEqual({"local"}, {Path(row["run_dir"]).name for row in runs.rows(root)})

    def test_the_issue_store_is_the_one_autocode_issue_writes(self):
        import autocode_issue

        self.assertEqual(autocode_issue.STORE, runs.ISSUE_WORKTREES)


class StatusViewProjectionTests(unittest.TestCase):
    """The fleet row is the status view's own need and command, so it cannot name a refused one."""

    def test_the_action_projection_matches_the_full_view(self):
        for status in (
            "PAUSED_REQUESTED",
            "PAUSED_INVALID_OUTPUT",
            "PAUSED_NO_PROGRESS",
            "RUNNING",
            "AWAITING_GOAL_APPROVAL",
            "TASK_COMPLETE",
        ):
            with self.subTest(status=status):
                state = {"status": status, "settings": {}, "iteration": 1, "stop_reason": "because"}
                if status.startswith("PAUSED"):
                    state["active_stage"] = {"stage": "builder", "output": "002/terra-02.json", "iteration": 2}
                shown = run_view.view(state, run_dir=Path("/tmp/run"), workspace=Path("/tmp/project"))
                action = run_view.action(state, run_dir=Path("/tmp/run"), workspace=Path("/tmp/project"))
                self.assertEqual(shown["needs"], action["needs"])
                self.assertEqual(shown["pause_category"], action["pause_category"])
                self.assertEqual(shown["pause_category_label"], action["pause_category_label"])
                self.assertEqual(shown["next_command"], action["next_command"])


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.root = project(
            waiting={"status": "PAUSED_REQUESTED", "stop_reason": "paused on request"},
            finished={"status": "TASK_COMPLETE"},
        )

    def test_json_rows_report_the_scope_and_the_counts(self):
        code, out, _ = capture(["--workspace", str(self.root), "--json"])
        self.assertEqual(0, code)
        document = json.loads(out)
        self.assertEqual(runs.SCHEMA, document["schema"])
        self.assertEqual("workspace", document["scope"])
        self.assertEqual(str(self.root), document["workspace"])
        self.assertEqual(2, document["counts"]["total"])
        self.assertEqual(["waiting", "finished"], [item["name"] for item in document["runs"]])

    def test_each_row_is_titled_with_the_first_line_of_its_task(self):
        root = project(
            short={"task": "\n  Fix the typo in README\nMore detail"},
            long={"task": "x" * 200},
            blank={"task": "  "},
            heading={"task": "# Hierarchical planning\nThe body"},
        )
        titles = {row["name"]: row["title"] for row in runs.rows(root)}
        self.assertEqual("Fix the typo in README", titles["short"])
        self.assertEqual(runs.TITLE_LIMIT, len(titles["long"]))
        self.assertTrue(titles["long"].endswith("…"))
        self.assertIsNone(titles["blank"])
        self.assertEqual("Hierarchical planning", titles["heading"], "a Markdown heading's marks are not the title")

    def test_needs_shows_only_the_runs_waiting_on_a_person(self):
        code, out, _ = capture(["--workspace", str(self.root), "--needs"])
        self.assertEqual(0, code)
        self.assertIn("waiting", out)
        self.assertNotIn("finished", out)

    def test_active_shows_the_runs_not_yet_settled(self):
        """A machine with many finished runs: the question is what is going on now, a person's or not."""
        starting = self.root / ".autocode" / "runs" / "starting"
        starting.mkdir()
        launch_record.write(starting, "resolving_models", workspace=self.root)
        code, out, _ = capture(["--workspace", str(self.root), "--active", "--json"])
        self.assertEqual(0, code)
        document = json.loads(out)
        self.assertEqual(
            {"starting": runs.WORKING, "waiting": runs.NEEDS},
            {item["name"]: item["bucket"] for item in document["runs"]},
        )
        self.assertEqual(3, document["counts"]["total"], "the counts still cover the settled run")
        code, out, _ = capture(["--workspace", str(self.root), "--active"])
        self.assertEqual(0, code)
        self.assertIn("starting", out)
        self.assertNotIn("finished", out)
        with self.assertRaises(SystemExit, msg="--needs is the narrower of the two, never both"):
            capture(["--workspace", str(self.root), "--active", "--needs"])

    def test_active_says_so_when_every_run_is_settled(self):
        root = project(finished={"status": "TASK_COMPLETE"})
        code, out, _ = capture(["--workspace", str(root), "--active"])
        self.assertEqual(0, code)
        self.assertIn("no run needs you or is working (1 run(s) listed)", out)

    def test_a_project_with_no_runs_is_a_refusal_not_an_empty_table(self):
        empty = Path(tempfile.mkdtemp()).resolve()
        code, _, err = capture(["--workspace", str(empty)])
        self.assertEqual(2, code)
        self.assertIn("No runs found", err)

    def test_all_and_an_explicit_workspace_refuse_each_other(self):
        with self.assertRaises(SystemExit) as stopped:
            capture(["--all", "--workspace", "/tmp"])
        self.assertEqual(2, stopped.exception.code)

    def test_empty_json_inventory_is_a_successful_read_not_a_prose_error(self):
        with tempfile.TemporaryDirectory() as empty:
            code, out, err = capture(["--workspace", empty, "--json"])
        self.assertEqual(0, code)
        self.assertEqual([], json.loads(out)["runs"])
        self.assertEqual(0, json.loads(out)["counts"]["total"])
        self.assertEqual("", err)

        with (
            tempfile.TemporaryDirectory() as registry_home,
            mock.patch.dict(os.environ, {"AUTOCODE_HOME": registry_home}),
        ):
            code, out, err = capture(["--all", "--json"])
            self.assertEqual(0, code)
            self.assertEqual([], json.loads(out)["runs"])
            self.assertEqual("", err)
            self.assertEqual(
                [], list(Path(registry_home).iterdir()), "inventory does not create a run or registry entry"
            )

    def test_a_registered_run_whose_directory_is_gone_names_the_forget_command(self):
        """#2321: the row said only "Run state.json is unavailable", and nothing named a way out."""
        with (
            tempfile.TemporaryDirectory() as registry_home,
            mock.patch.dict(os.environ, {"AUTOCODE_HOME": registry_home}),
        ):
            run = self.root / ".autocode" / "runs" / "finished"
            registry.register_run(self.root, run, json.loads((run / "state.json").read_text()))
            shutil.rmtree(run)
            code, out, _ = capture(["--all", "--json"])
            self.assertEqual(0, code)
            (row,) = json.loads(out)["runs"]
            self.assertEqual(runs.UNREADABLE, row["bucket"])
            self.assertIn("run directory no longer exists", row["reason"])
            self.assertIn(f"autocode registry forget-deleted --workspace {self.root} --run-dir {run}", row["reason"])
            self.assertNotIn("next_command", row)
            code, _, _ = capture(["--all"])
            self.assertEqual(0, code)

    def test_the_root_command_dispatches_runs(self):
        """`autocode runs` reaches the command through the CLI's own dispatch table."""
        import autocode

        argv = ["autocode", "runs", "--workspace", str(self.root), "--json"]
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.dict(os.environ, {"AUTOCODE_HOME": home}), mock.patch.object(sys, "argv", argv):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = autocode.main()
            self.assertEqual([], list(Path(home).iterdir()))
        self.assertEqual(0, code)
        document = json.loads(out.getvalue())
        self.assertEqual("workspace", document["scope"])
        self.assertEqual(2, document["counts"]["total"])

    def test_retired_stage_and_new_run_required_runs_are_settled_not_active(self):
        """Uncontinuable runs (for example, saved at a retired stage) belong under settled, never active."""
        root = project(
            retired={"status": "PAUSED_INVALID_OUTPUT", "next_stage": "answer_question", "iteration": 1},
            waiting={"status": "PAUSED_REQUESTED", "stop_reason": "paused on request", "iteration": 1},
        )
        entries = runs.rows(root)
        by_name = {item["name"]: item for item in entries}
        self.assertEqual(runs.SETTLED, by_name["retired"]["bucket"], by_name["retired"])
        self.assertEqual(runs.NEEDS, by_name["waiting"]["bucket"], by_name["waiting"])
        self.assertEqual(["waiting"], [item["name"] for item in runs.select(entries, active=True)])
        self.assertEqual(["waiting"], [item["name"] for item in runs.select(entries, needs=True)])


class SharedCheckpointReaderTests(unittest.TestCase):
    """One reader decides when a run's file may be trusted, for the registry and the fleet table alike."""

    def setUp(self):
        self.root = project(one={"status": "RUNNING"})
        self.run_dir = self.root / ".autocode" / "runs" / "one"

    def test_an_available_checkpoint_carries_its_state_and_summary(self):
        availability, payload = registry.read_checkpoint(self.run_dir / "state.json", self.root)
        self.assertEqual("available", availability)
        self.assertEqual("RUNNING", payload["status"])
        self.assertEqual("build one", payload["state"]["task"])

    def test_a_symlinked_checkpoint_is_never_read(self):
        linked = self.root / ".autocode" / "runs" / "linked"
        linked.mkdir()
        (linked / "state.json").symlink_to(self.run_dir / "state.json")
        availability, payload = registry.read_checkpoint(linked / "state.json", self.root)
        self.assertEqual("checkpoint_missing", availability)
        self.assertNotIn("state", payload)

    def test_the_registry_listing_still_keeps_the_full_state_out(self):
        state = json.loads((self.run_dir / "state.json").read_text())
        with mock.patch.dict(os.environ, {"AUTOCODE_HOME": str(self.root / "registry-home")}):
            registry.register_run(self.root, self.run_dir, state)
            listed = registry.listing()
        record = next(item for item in listed["runs"] if item["run_dir"] == str(self.run_dir))
        self.assertEqual("available", record["availability"])
        self.assertNotIn("state", record["diagnostic"])
        self.assertEqual("RUNNING", record["diagnostic"]["status"])

    def test_a_question_a_newer_controller_reads_as_unpublished_waits_on_the_person_not_working(self):
        # #4423: a run left waiting on the person was read by a newer controller. Its publication is bound to the
        # controller's sources, so it read as RESOLVER_PENDING, was listed as working, and refused every new
        # start in that checkout, although nothing was running it.
        import subprocess

        import autocode_resolver_human as resolver_human
        import autocode_support as support

        with tempfile.TemporaryDirectory() as folder:
            ws = Path(folder).resolve()
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            question = {"id": "q1", "question": "Which?", "why": "fork", "options": ["A", "B"], "proposed_default": "A"}
            rdir = ws / ".autocode" / "runs" / "r1"
            rdir.mkdir(parents=True)
            contract = {"task_id": "task-r1", "revision": 1, "body": {"open_blocking_questions": [question]}}
            contract.update(hash=support.digest(contract), approval_status="draft", approval_event=None)
            state = {
                "version": 3,
                "task_id": "task-r1",
                "workspace": str(ws),
                "run_dir": str(rdir),
                "task": "task r1",
                "status": "RUNNING",
                "next_stage": "draft_plan",
                "settings": {},
                "answers": {},
                "user_events": [],
                "stages": [],
                "history": [],
                "goal_contract": contract,
                "iteration": 1,
            }
            resolver_human.queue(
                state,
                "clarification",
                {"stage": "draft_plan"},
                questions=[question],
                phase="DISCOVERING",
                next_stage="draft_plan",
            )
            self.assertEqual("escalate", resolver_human.evaluate(state))
            request = next(iter(state["resolver"]["human_escalations"]))
            state["resolver"]["human_escalations"][request]["identity"]["binding"]["runtime_sources"] = (
                "older-controller"
            )
            (rdir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            [row] = runs.rows(ws)
            self.assertEqual(
                ("RESOLVER_PENDING", runs.NEEDS, True), (row["status"], row["bucket"], row["ready_to_continue"]), row
            )

    def test_runs_listing_deduplicates_workspace_snapshots_without_stale_cross_call_cache(self):
        import subprocess

        import autocode_resolver_human as resolver_human
        import autocode_source_scope as source_scope
        import autocode_support as support
        import autocode_util as util

        with tempfile.TemporaryDirectory() as folder:
            ws = Path(folder).resolve()
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=ws, check=True)
            subprocess.run(
                ["git", "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-q", "-m", "init"],
                cwd=ws,
                check=True,
            )
            # Create three WAITING_FOR_USER runs in the same workspace with authentic fresh human escalations.
            question = {
                "id": "q1",
                "question": "Which?",
                "why": "fork",
                "options": ["A", "B"],
                "proposed_default": "A",
            }
            for name in ("r1", "r2", "r3"):
                rdir = ws / ".autocode" / "runs" / name
                rdir.mkdir(parents=True)
                contract = {
                    "task_id": f"task-{name}",
                    "revision": 1,
                    "body": {"open_blocking_questions": [question]},
                }
                contract.update(hash=support.digest(contract), approval_status="draft", approval_event=None)
                state = {
                    "version": 3,
                    "task_id": f"task-{name}",
                    "workspace": str(ws),
                    "run_dir": str(rdir),
                    "task": f"task {name}",
                    "status": "RUNNING",
                    "next_stage": "draft_plan",
                    "settings": {},
                    "answers": {},
                    "user_events": [],
                    "stages": [],
                    "history": [],
                    "goal_contract": contract,
                    "iteration": 1,
                }
                resolver_human.queue(
                    state,
                    "clarification",
                    {"stage": "draft_plan"},
                    questions=[question],
                    phase="DISCOVERING",
                    next_stage="draft_plan",
                )
                self.assertEqual("escalate", resolver_human.evaluate(state))
                (rdir / "state.json").write_text(json.dumps(state), encoding="utf-8")

            calls = 0
            orig_snapshot = util.snapshot

            def counting_snapshot(*args, **kwargs):
                nonlocal calls
                calls += 1
                return orig_snapshot(*args, **kwargs)

            with (
                mock.patch.object(util, "snapshot", side_effect=counting_snapshot),
                mock.patch.object(support, "snapshot", side_effect=counting_snapshot),
            ):
                first = runs.rows(ws)
                self.assertEqual(3, len(first))
                self.assertTrue(all(item["needs"] == "answer" for item in first), first)
                self.assertEqual(1, calls, "three runs in one workspace should hash the workspace once")
                # Modifying the workspace between separate listings must be observed (no stale cross-call cache).
                (ws / "app.py").write_text("x = 2\n", encoding="utf-8")
                second = runs.rows(ws)
                self.assertEqual(2, calls)
                # Source moved, so the retained binding is now stale -> RESOLVER_PENDING (not answer).
                self.assertTrue(all(item["status"] == "RESOLVER_PENDING" for item in second), second)

            # Cheap binding mismatch (e.g. stale runtime_sources) short-circuits without hashing the workspace at all.
            rdir = ws / ".autocode" / "runs" / "r1"
            stale_state = json.loads((rdir / "state.json").read_text(encoding="utf-8"))
            req_id = next(iter(stale_state["resolver"]["human_escalations"]))
            stale_state["resolver"]["human_escalations"][req_id]["identity"]["binding"]["runtime_sources"] = (
                "old-runtime"
            )
            with mock.patch.object(source_scope, "snapshot", side_effect=AssertionError("must short-circuit")):
                self.assertIsNone(resolver_human.current(stale_state))


if __name__ == "__main__":
    unittest.main()
