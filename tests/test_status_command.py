"""`--status` samples one checkpoint: its token, needs and controller all describe the same saved state."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def state_at(stage):
    return {
        "status": "RUNNING",
        "iteration": 1,
        "sessions": {},
        "next_stage": stage,
        "stages": [],
        "active_stage": None,
    }


class ConsistentSampleTests(unittest.TestCase):
    """A controller that writes and exits between the state read and the receipt read (the
    durable-worker flake of 2026-10-26 and 2026-10-27) must not produce a view whose continue offer
    carries the token of a checkpoint that no longer exists."""

    def render(self, state, run, inspect, *, human_projection=None, envelope=False):
        import autocode as runner
        import autocode_status_command as command

        args = SimpleNamespace(inspect_evidence=False, run_dir="fixture", engine=None, explain=False)
        output = io.StringIO()
        if human_projection is None:
            human_projection = {
                "status": state["status"],
                "pending_questions": state.get("pending_questions", []),
                "user_request": state.get("user_request"),
                "human_escalation": state.get("resolver_human_request"),
            }
        with (
            patch.object(command.controller_owner, "inspect", side_effect=inspect),
            patch.object(runner.milestones, "summary", return_value={"accepted_milestones": []}),
            patch.object(runner.dependency, "export", return_value={}),
            patch.object(runner, "intervention_metadata", return_value={}),
            patch.object(runner.resolver_human, "projection", return_value=human_projection) as project_human,
            redirect_stdout(output),
            redirect_stderr(io.StringIO()),
        ):
            command.render(runner, state, args, run.parent, run)
        project_human.assert_called_once()
        result = json.loads(output.getvalue())
        return result if envelope else result["view"]

    def test_ended_recovery_settles_when_the_controller_releases_it(self):
        import autocode_stop as stop

        saved = state_at("resolve")
        stop.end(saved, "The named test never failed on the original code", {}, at="2026-11-22T04:48:00Z")

        def owner(kind, alive):
            return lambda *_args, **_kwargs: {
                "kind": kind,
                "alive": alive,
                "checked": True,
                "receipt": {"identity": {"pid": 1}},
            }

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            (run / "state.json").write_text(json.dumps(saved))
            continuing = self.render(saved, run, owner("running", True))
            ended = self.render(saved, run, owner("boundary", False))
        self.assertEqual("PAUSED_INTERVENTION", continuing["status"])
        self.assertIsNone(continuing["recovery"])
        self.assertIsNone(continuing["next_command"])
        self.assertTrue(continuing["progress"]["continuing"])
        self.assertEqual("Continuing", continuing["progress"]["headline"])
        self.assertFalse(ended["progress"]["continuing"])
        self.assertEqual("could_not_finish", ended["recovery"]["outcome"]["result"])
        self.assertIsNone(ended["next_command"])

    def test_the_envelope_and_editor_share_one_fresh_decision_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            saved = {
                **state_at("draft_plan"),
                "status": "WAITING_FOR_USER",
                "pending_questions": [{"id": "old", "question": "Expired question"}],
                "resolver_human_request": {"request_id": "old", "request_token": "expired"},
            }
            (run / "state.json").write_text(json.dumps(saved))
            public = {
                "status": "RESOLVER_PENDING",
                "saved_status": "WAITING_FOR_USER",
                "human_request_authorized": False,
                "human_escalation": None,
                "pending_questions": [],
                "user_request": None,
            }
            shown = self.render(
                saved,
                run,
                lambda *_args, **_kwargs: {
                    "kind": "boundary",
                    "checked": True,
                    "alive": False,
                    "receipt": None,
                },
                human_projection=public,
                envelope=True,
            )
            self.assertEqual(shown["status"], shown["view"]["status"])
            self.assertEqual("RESOLVER_PENDING", shown["status"])
            self.assertEqual("WAITING_FOR_USER", shown["saved_status"])
            self.assertEqual("continue", shown["view"]["needs"]["kind"])
            self.assertIsNone(shown["view"]["chat"]["input"])
            self.assertNotEqual("Waiting for you", shown["view"]["progress"]["headline"])
            self.assertEqual(saved, json.loads((run / "state.json").read_text()))

    def test_a_requirements_answer_is_done_without_code_reverification(self):
        import subprocess

        import autocode_requirements_chat as chat

        from tests.test_requirements_chat import RequirementsChatTests

        state = {**state_at(None), **RequirementsChatTests.discussion()}
        self.assertTrue(chat.answer_now(state, {"output": None}))
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            subprocess.run(["git", "init", "-q", str(run.parent)], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(run.parent),
                    "-c",
                    "user.name=T",
                    "-c",
                    "user.email=t@example.test",
                    "commit",
                    "-q",
                    "--allow-empty",
                    "-m",
                    "base",
                ],
                check=True,
            )
            (run / "state.json").write_text(json.dumps(state))
            shown = self.render(
                state,
                run,
                lambda *_args, **_kwargs: {"kind": "boundary", "checked": True, "alive": False},
                envelope=True,
            )
        public = shown["view"]
        self.assertEqual("TASK_COMPLETE", public["status"])
        self.assertFalse(shown["completion_current"], "No code verification was performed or claimed")
        self.assertEqual("done", public["summary"]["state"])
        self.assertIsNone(public["next_command"])
        self.assertIsNone(public["summary"]["next_command"])
        self.assertIn("Nothing was built or changed", public["summary"]["sentence"])
        self.assertIn("It is in-process because", public["chat"]["messages"][-1]["text"])

    def test_a_checkpoint_replaced_during_inspection_is_read_again(self):
        import autocode_util as util

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            path = run / "state.json"
            path.write_text(json.dumps(state_at("builder")))
            before = json.loads(path.read_text())
            calls = []

            def inspect(state, run_dir, workspace, **_):
                calls.append(state["next_stage"])
                if len(calls) == 1:  # the controller finishes a stage and exits during the first inspection
                    path.write_text(json.dumps(state_at("tester")))
                return {"kind": "boundary", "reason": "fixture", "receipt": None, "checked": True, "alive": False}

            view = self.render(before, run, inspect)
        self.assertEqual(["builder", "tester"], calls)
        self.assertEqual("tester", view["next_stage"])
        self.assertEqual(util.digest(state_at("tester")), view["observation"]["checkpoint_token"])
        self.assertEqual("continue", view["needs"]["kind"])

    def test_an_unchanged_checkpoint_is_inspected_once(self):
        import autocode_util as util

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            (run / "state.json").write_text(json.dumps(state_at("builder")))
            calls = []

            def inspect(state, run_dir, workspace, **_):
                calls.append(state["next_stage"])
                return {"kind": "boundary", "reason": "fixture", "receipt": None, "checked": True, "alive": False}

            view = self.render(state_at("builder"), run, inspect)
        self.assertEqual(["builder"], calls)
        self.assertEqual(util.digest(state_at("builder")), view["observation"]["checkpoint_token"])

    def test_a_requirements_question_names_its_origin_instead_of_the_queued_planner(self):
        question = {"id": "Q1", "question": "Which history entries are affected?"}
        for origin, pending, status, expected in (
            ("requirements_gather", "pending", "WAITING_FOR_USER", "Requirements"),
            ("draft_plan", "pending", "WAITING_FOR_USER", "Planner"),
            ("requirements_gather", "consumed", "WAITING_FOR_USER", "Planner"),
            ("requirements_gather", "pending", "PAUSED_INVALID_OUTPUT", "Planner"),
        ):
            with self.subTest(origin=origin, pending=pending, status=status), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp).resolve() / "run"
                run.mkdir()
                saved = {
                    **state_at("draft_plan"),
                    "status": status,
                    "settings": {"spec_first": True},
                    "pending_questions": [question],
                    "resolver_human_request": {
                        "request_id": "request-1",
                        "request_token": "token-1",
                        "scope": "clarification",
                    },
                    "resolver": {
                        "human_escalations": {
                            "request-1": {
                                "status": pending,
                                "identity": {"proposal": {"origin": {"stage": origin}}},
                            }
                        }
                    },
                }
                (run / "state.json").write_text(json.dumps(saved))
                shown = self.render(
                    saved,
                    run,
                    lambda *_args, **_kwargs: {
                        "kind": "boundary",
                        "reason": "fixture",
                        "receipt": None,
                        "checked": True,
                        "alive": False,
                    },
                )
                self.assertEqual(expected, shown["progress"]["stage"])
                self.assertEqual("Waiting for you", shown["progress"]["headline"])
                self.assertEqual("draft_plan", shown["next_stage"])
                self.assertEqual("Q1", shown["needs"]["questions"][0]["id"])

    def test_c4_gathered_requirements_ready_for_review(self):
        """#3864: at Approve understanding and prepare plan, two runs (4 requirements and 6 acceptance tests,
        5 and 7) read "no requirements yet" while the view published the gathered Requirements record."""

        def gathered(requirements, tests, **changes):
            report = {
                "intended_outcome": "Format durations",
                "requirements": [
                    {"id": f"R{n}", "text": f"Requirement {n}", "source_quote": f"quote {n}"}
                    for n in range(1, requirements + 1)
                ],
                "acceptance_tests": [f"Example {n}" for n in range(1, tests + 1)],
            }
            return {
                **state_at("draft_plan"),
                "status": "WAITING_FOR_USER",
                "settings": {"spec_first": True},
                "requirements_handoff": {"output": "iterations/001/requirements-01.json", "report": report},
                "pending_questions": [{"id": "requirements-review-0123456789abcdef", "question": "Does this match?"}],
                **changes,
            }

        def shown(saved):
            with tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp).resolve() / "run"
                run.mkdir()
                (run / "state.json").write_text(json.dumps(saved))
                return self.render(
                    saved,
                    run,
                    lambda *_args, **_kwargs: {
                        "kind": "boundary",
                        "reason": "fixture",
                        "receipt": None,
                        "checked": True,
                        "alive": False,
                    },
                )

        view = shown(gathered(4, 6))
        self.assertEqual("answer", view["needs"]["kind"])
        self.assertEqual(
            (4, 6), (len(view["requirements"]["requirements"]), len(view["requirements"]["acceptance_tests"]))
        )
        self.assertEqual("4 gathered requirements ready for review", view["progress"]["requirements"]["label"])
        self.assertEqual(
            "Waiting for you · no task list yet · 4 gathered requirements ready for review · 0 open problems · "
            "1 question to answer",
            view["progress"]["line"],
        )
        self.assertEqual(0, view["progress"]["requirements"]["total"], "Implementation criteria are still counted")
        self.assertEqual(
            "5 gathered requirements ready for review", shown(gathered(5, 7))["progress"]["requirements"]["label"]
        )
        self.assertEqual(
            "1 gathered requirement ready for review", shown(gathered(1, 1))["progress"]["requirements"]["label"]
        )
        # Only the Requirements review gate reads ready for review: a Planner question is not that review.
        planner_question = gathered(4, 6, pending_questions=[{"id": "Q1", "question": "Which history entries?"}])
        self.assertEqual(
            "4 gathered requirements, no plan yet", shown(planner_question)["progress"]["requirements"]["label"]
        )
        # Approved, the Planner drafts: nothing waits for review, and no plan is there yet.
        drafting = shown(gathered(4, 6, status="RUNNING", pending_questions=[]))
        self.assertEqual("continue", drafting["needs"]["kind"])
        self.assertEqual("4 gathered requirements, no plan yet", drafting["progress"]["requirements"]["label"])

    def test_a_checkpoint_that_keeps_changing_is_bounded(self):
        import autocode_status_command as command

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            path = run / "state.json"
            path.write_text(json.dumps(state_at("stage-0")))
            calls = []

            def inspect(state, run_dir, workspace, **_):
                calls.append(state["next_stage"])
                path.write_text(json.dumps(state_at(f"stage-{len(calls)}")))
                return {"kind": "boundary", "reason": "fixture", "receipt": None, "checked": True, "alive": False}

            view = self.render(state_at("stage-0"), run, inspect)
        self.assertEqual(command.SAMPLE_RETRIES + 1, len(calls))
        self.assertEqual(f"stage-{command.SAMPLE_RETRIES}", view["next_stage"])


def supervision():
    return {
        "schema": 1,
        "nonce": "a" * 32,
        "receipt": "/run/attempt-supervision.json",
        "owner": {"pid": 101, "birth_identity": 123.25},
        "keeper": {"pid": 102, "birth_identity": 124.25},
        "provider": {"pid": 103, "birth_identity": 125.25},
        "started_at": "2026-11-09T12:00:00Z",
    }


def observed(saved, *, owner=True, keeper=False, provider=False, phase="stopped", cause="provider_stopped", error=None):
    """``autocode_supervision.observe`` for one attempt: each role's fresh liveness and its authenticated receipt."""
    return {
        "owner": {"checked": True, "alive": owner},
        "keeper": {"checked": True, "alive": keeper},
        "provider": {"checked": True, "alive": provider},
        "receipt": {
            **saved,
            "phase": phase,
            "cause": cause,
            "cleanup_error": error,
            "observed_at": "2026-11-09T12:09:20Z",
            "processes": [dict(saved["provider"])],
        },
    }


class FinalizingHandoffTests(unittest.TestCase):
    """#3031: a Builder whose provider stopped normally, with a finished report, while its birth-bound
    controller is alive and saving it, is being finalized, not abandoned. Status must not call it
    unsupervised or send the Resolver; a genuinely lost controller or keeper still must."""

    CONTROLLER_RUNNING = {
        "kind": "running",
        "reason": "Birth-bound controller is alive",
        "checked": True,
        "alive": True,
    }
    CONTROLLER_GONE = {
        "kind": "unknown",
        "reason": "Saved owner has not finished returning",
        "checked": True,
        "alive": False,
    }

    def render(self, *, controller, finished=True, liveness=None, workers=None, closed=False):
        import autocode as runner
        import autocode_status_command as command

        saved = supervision()
        state = {
            **state_at("builder"),
            "active_stage": {
                "stage": "builder",
                "iteration": 1,
                "output": "iterations/builder-04.jsonl",
                "started_at": "2026-11-09T12:00:00Z",
                "supervision": saved,
            },
        }
        if closed:
            state["active_stage"].update(finished_at="2026-11-18T11:05:00Z", exit_code=-15)
        args = SimpleNamespace(inspect_evidence=False, run_dir="fixture", engine=None, explain=False)
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            (run / "state.json").write_text(json.dumps(state))
            with (
                patch.object(command.controller_owner, "inspect", return_value={**controller, "receipt": None}),
                patch.object(
                    runner.processes, "recorded_worker_state", return_value=workers or {"checked": True, "alive": False}
                ),
                patch.object(runner.supervision, "observe", return_value=liveness or observed(saved)),
                patch.object(runner, "stage_completed", return_value=finished),
                patch.object(runner.milestones, "summary", return_value={"accepted_milestones": []}),
                patch.object(runner.dependency, "export", return_value={}),
                patch.object(runner, "intervention_metadata", return_value={}),
                patch.object(runner.resolver_human, "projection", return_value={}),
                redirect_stdout(output),
                redirect_stderr(io.StringIO()),
            ):
                command.render(runner, state, args, run.parent, run)
        return json.loads(output.getvalue())

    def assert_abandoned(self, payload):
        self.assertTrue(payload["stale"])
        self.assertIn("The Resolver must settle the interrupted attempt 001/builder-04", payload["next_action"])
        self.assertEqual("stopped", payload["view"]["summary"]["state"])
        self.assertIn("nothing supervises its retained attempt", payload["view"]["summary"]["sentence"])

    def test_a_finished_stage_its_live_controller_is_saving_is_not_unsupervised(self):
        payload = self.render(controller=self.CONTROLLER_RUNNING)
        self.assertEqual("stopped", payload["view"]["liveness"]["kind"])  # the payload the issue reported
        self.assertTrue(payload["active_stage_finished"])
        self.assertFalse(payload["stale"])
        self.assertIsNone(payload["next_action"])
        self.assertEqual("working", payload["view"]["summary"]["state"])
        self.assertNotIn("nothing supervises", payload["view"]["summary"]["sentence"])

    def test_a_closed_failed_attempt_its_live_controller_is_reconciling_shows_continuation(self):
        payload = self.render(controller=self.CONTROLLER_RUNNING, finished=False, closed=True)
        self.assertFalse(payload["active_stage_finished"], "The report is not accepted or complete")
        self.assertFalse(payload["stale"])
        self.assertTrue(payload["view"]["progress"]["continuing"])
        self.assertEqual("working", payload["view"]["summary"]["state"])
        self.assertIsNone(payload["view"]["needs"])
        self.assertIsNone(payload["view"]["next_command"])

    def test_a_finished_stage_whose_controller_is_gone_is_still_abandoned(self):
        self.assert_abandoned(self.render(controller=self.CONTROLLER_GONE))

    def test_incomplete_output_with_a_stopped_keeper_is_still_abandoned(self):
        # Unchecked recorded workers leave only the supervision receipt to judge the attempt by.
        for workers in ({"checked": True, "alive": False}, {"checked": False, "alive": None}):
            with self.subTest(workers=workers):
                self.assert_abandoned(self.render(controller=self.CONTROLLER_RUNNING, finished=False, workers=workers))

    def test_a_lost_supervision_owner_or_abnormal_cleanup_is_still_abandoned(self):
        saved = supervision()
        for name, liveness in (
            ("owner lost", observed(saved, owner=False)),
            ("cleanup error", observed(saved, error="provider group survived SIGKILL")),
            ("keeper failure", observed(saved, cause="keeper_failure")),
            ("interrupted", observed(saved, cause="owner_lost")),
        ):
            with self.subTest(name):
                self.assert_abandoned(self.render(controller=self.CONTROLLER_RUNNING, liveness=liveness))


class ProjectedControllerPauseTests(unittest.TestCase):
    """#3287: `runs` and the run's own --status display one controller-exit projection, read-only."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="projected-pause-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        (self.workspace / ".git").mkdir()
        self.harness = ConsistentSampleTests("test_an_unchanged_checkpoint_is_inspected_once")

    def persist(self, path, state):
        import autocode_controller_owner as owners
        import autocode_util as util

        util.atomic_json(path, state)
        owners.checkpoint(path, state)

    def make_run(self, name):
        import autocode_util as util

        run_dir = self.workspace / ".autocode" / "runs" / name
        run_dir.mkdir(parents=True)
        state = {
            "version": 3,
            "task": f"build {name}",
            "workspace": str(self.workspace),
            "status": "RUNNING",
            "iteration": 1,
            "sessions": {},
            "next_stage": "builder",
            "stages": [],
            "phase": "BUILDING",
        }
        util.atomic_json(run_dir / "state.json", state)
        return run_dir

    def exit_ready(self, run_dir):
        """The controller exits deliberately at this exact checkpoint: a ready receipt (#2332)."""
        import autocode_controller_owner as owners
        import autocode_util as util

        state = util.read(run_dir / "state.json")
        with util.run_lock(run_dir), owners.Owner(state, run_dir, self.persist) as owner:
            owner.result(0, ready=True)

    def exit_gone(self, run_dir):
        """A receipt whose recorded controller matches no live process-table row (#3287)."""
        import autocode_controller_owner as owners
        import autocode_util as util

        self.exit_ready(run_dir)
        receipt = util.read(run_dir / owners.FILE)
        receipt.update(disposition="running", exit_code=None, exited_at=None)
        util.atomic_json(run_dir / owners.FILE, receipt)

    def render_view(self, run_dir):
        """The run's own --status view, rendered through this module's sample harness."""
        import autocode_controller_owner as owners
        import autocode_process as processes
        import autocode_util as util

        real_inspect = owners.inspect

        def inspect(state, run_dir_arg, workspace, **_):
            with patch.object(processes, "process_table", return_value={}):
                return real_inspect(state, run_dir_arg, self.workspace)

        return self.harness.render(util.read(run_dir / "state.json"), run_dir, inspect)

    def render_envelope(self, run_dir):
        import autocode as runner
        import autocode_process as processes
        import autocode_status_command as command
        import autocode_util as util

        output = io.StringIO()
        args = SimpleNamespace(inspect_evidence=False, run_dir=str(run_dir), engine=None, explain=False)
        with (
            patch.object(processes, "process_table", return_value={}),
            patch.object(runner.milestones, "summary", return_value={"accepted_milestones": []}),
            patch.object(runner.dependency, "export", return_value={}),
            patch.object(runner, "intervention_metadata", return_value={}),
            redirect_stdout(output),
            redirect_stderr(io.StringIO()),
        ):
            command.render(runner, util.read(run_dir / "state.json"), args, self.workspace, run_dir)
        return json.loads(output.getvalue())

    def test_ready_handoff_keeps_running_in_the_real_envelope(self):
        """A client goes on through consecutive ready boundaries while the view reads RUNNING (#2332).

        A client's advance after a person's action stops at the first status that is not RUNNING,
        so a ready handoff shown as a controller-exit pause left a bare Continue.
        """
        run = self.make_run("envelope-ready")
        self.exit_ready(run)
        before = (run / "state.json").read_bytes()
        payload = self.render_envelope(run)
        self.assertEqual(("RUNNING", "RUNNING"), (payload["status"], payload["view"]["status"]))
        self.assertEqual("ready", payload["view"]["controller"]["kind"])
        self.assertEqual("continue", payload["view"]["needs"]["kind"])
        self.assertFalse(payload["human_request_authorized"])
        self.assertEqual(before, (run / "state.json").read_bytes())

    def test_lost_controller_pause_survives_the_real_human_authority_envelope(self):
        run = self.make_run("envelope-gone")
        self.exit_gone(run)
        before = (run / "state.json").read_bytes()
        payload = self.render_envelope(run)
        self.assertEqual("PAUSED_CONTROLLER_EXIT", payload["status"])
        self.assertEqual(payload["status"], payload["view"]["status"])
        self.assertIn("--resume-paused", payload["view"]["next_command"])
        self.assertEqual(before, (run / "state.json").read_bytes())

    def test_other_human_authority_status_projections_are_preserved(self):
        import autocode_util as util

        run = self.make_run("envelope-unissued")
        saved = util.read(run / "state.json")
        saved["status"] = "WAITING_FOR_USER"
        util.atomic_json(run / "state.json", saved)
        payload = self.render_envelope(run)
        self.assertEqual("RESOLVER_PENDING", payload["status"])
        self.assertEqual("WAITING_FOR_USER", payload["saved_status"])
        self.assertFalse(payload["human_request_authorized"])

    def test_ac3_runs_and_status_agree_on_the_projected_pause(self):
        import autocode_process as processes
        import autocode_run_view as run_view
        import autocode_runs_command as runs
        import autocode_status_summary as status_summary
        import autocode_util as util

        dead = self.make_run("dead")
        self.exit_gone(dead)
        ready = self.make_run("ready")
        self.exit_ready(ready)

        dead_view = self.render_view(dead)
        self.assertEqual("PAUSED_CONTROLLER_EXIT", dead_view["status"])
        # A controller that exited is AutoCode's to resume, not a person's (#4358).
        self.assertEqual(("continue", "--resume-paused"), (dead_view["needs"]["kind"], dead_view["needs"]["action"]))
        self.assertIn("--resume-paused", dead_view["next_command"])
        with patch.object(processes, "process_table", return_value={}):
            dead_row = next(item for item in runs.rows(self.workspace) if item["name"] == "dead")
        self.assertEqual(dead_view["status"], dead_row["status"])
        self.assertIn("--resume-paused", dead_row["next_command"])

        ready_saved = util.read(ready / "state.json")
        ready_view = self.render_view(ready)
        self.assertEqual("RUNNING", ready_view["status"])
        self.assertEqual("continue", ready_view["needs"]["kind"])
        self.assertEqual("ready", ready_view["controller"]["kind"])
        self.assertEqual(
            run_view.action(ready_saved, run_dir=ready, workspace=ready.parent)["next_command"],
            ready_view["next_command"],
        )
        self.assertEqual(
            "Needs you: Saved and ready to continue; nothing runs it until you do.",
            status_summary.text(ready_view["summary"]).splitlines()[0],
        )
        ready_row = next(item for item in runs.rows(self.workspace) if item["name"] == "ready")
        self.assertEqual(ready_view["status"], ready_row["status"])

    def test_ac4_inventory_and_status_write_nothing(self):
        import contextlib

        import autocode_runs_command as runs

        dead = self.make_run("dead")
        self.exit_gone(dead)
        ready = self.make_run("ready")
        self.exit_ready(ready)

        def snapshot():
            return {
                str(path): path.read_bytes()
                for run in (dead, ready)
                for path in sorted(run.rglob("*"))
                if path.is_file()
            }

        before = snapshot()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = runs.cli(["--workspace", str(self.workspace), "--json"])
            self.render_view(dead)
            self.render_view(ready)
        self.assertEqual(0, code)
        self.assertEqual(before, snapshot(), "the inventory and --status are display-only")

    def test_ac9_action_payloads_keep_the_ready_status_and_continue(self):
        import autocode_run_view as run_view
        import autocode_util as util

        ready = self.make_run("ready")
        self.exit_ready(ready)
        saved = util.read(ready / "state.json")
        view = self.render_view(ready)
        self.assertEqual("RUNNING", view["status"])
        self.assertEqual("continue", view["needs"]["kind"])
        self.assertEqual("ready", view["controller"]["kind"])
        self.assertEqual(0, view["controller"]["receipt"]["exit_code"])
        self.assertEqual(
            run_view.action(saved, run_dir=ready, workspace=ready.parent)["next_command"],
            view["next_command"],
        )


if __name__ == "__main__":
    unittest.main()
