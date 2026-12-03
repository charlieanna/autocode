"""One config-registered tool runs planning, build, receipt-backed validation, and completion."""

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import autocode as runner
import autocode_chat_history as chat_history
import autocode_providers
import autocode_run_view as run_view
import autocode_workspaces


class ConfigToolFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        artifacts = os.environ.get("BUILD_AUDIT_ARTIFACTS")
        if artifacts:
            destination = Path(artifacts).resolve()
            destination.mkdir(parents=True, exist_ok=True)
            # Copy before TemporaryDirectory cleanup; the fixture itself remains
            # outside the artifact directory's possible Git ancestor.
            self.addCleanup(shutil.copytree, self.root, destination / self.root.name)
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.project),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "--allow-empty",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        source = Path(__file__).resolve().parents[1] / "tools"
        shutil.copy2(source / "fake_command_tool.py", bin_dir / "fixture-tool")
        shutil.copy2(source / "goal_fixtures.py", bin_dir / "goal_fixtures.py")
        (bin_dir / "fixture-tool").chmod(0o755)
        config_home = self.root / "config"
        provider = config_home / "autocode" / "providers"
        provider.mkdir(parents=True)
        (provider / "fixturetool.toml").write_text(
            textwrap.dedent("""\
            name = "fixturetool"
            command = ["fixture-tool", "--report", "{report}", "--sandbox", "{sandbox}", "--model", "{model}", "--role", "{role}"]
            prompt = "stdin"
            models = ["fixture-reviewer", "fixture-builder", "fixture-validator", "fixture-completion", "fixture-planner", "fixture-plan-reviewer"]
            version_command = ["fixture-tool", "--version"]

            [roles]
            astra = { model = "fixture-reviewer", effort = "high" }
            terra = { model = "fixture-builder", effort = "medium" }
            sol = { model = "fixture-validator", effort = "high" }
            completion = { model = "fixture-completion", effort = "medium" }
            glm = { model = "fixture-planner", effort = "medium" }
            plan_reviewer = { model = "fixture-plan-reviewer", effort = "high" }
        """)
        )
        self.env = {
            **os.environ,
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "XDG_CONFIG_HOME": str(config_home),
            "AUTOCODE_HOME": str(self.root / "registry-home"),
        }
        self.entry = [sys.executable, str(source / "autocode.py")]

    def configure_fixture(self, *, prompt="stdin", observe_stdin=False, track_invocations=False, events=False):
        command = [
            "fixture-tool",
            "--report",
            "{report}",
            "--sandbox",
            "{sandbox}",
            "--model",
            "{model}",
            "--role",
            "{role}",
        ]
        if prompt == "file":
            command += ["--prompt-file", "{prompt_file}"]
        if observe_stdin:
            command += ["--stdin-observation", "{run_dir}/stdin-observation.json"]
        if track_invocations:
            command += ["--invocations", "{run_dir}/invocations.txt"]
        output = ""
        if events:
            command += ["--events", "--sessions-log", "{run_dir}/sessions.jsonl"]
            output = 'output = "opencode_events"\nresume = ["--session", "{session}"]\n'
        provider = self.root / "config" / "autocode" / "providers" / "fixturetool.toml"
        provider.write_text(
            textwrap.dedent(f'''\
            name = "fixturetool"
            command = {json.dumps(command)}
            prompt = "{prompt}"
            {output.replace(chr(10), chr(10) + "            ")}models = ["fixture-reviewer", "fixture-builder", "fixture-validator", "fixture-completion", "fixture-planner", "fixture-plan-reviewer"]
            version_command = ["fixture-tool", "--version"]

            [roles]
            astra = {{ model = "fixture-reviewer", effort = "high" }}
            terra = {{ model = "fixture-builder", effort = "medium" }}
            sol = {{ model = "fixture-validator", effort = "high" }}
            completion = {{ model = "fixture-completion", effort = "medium" }}
            glm = {{ model = "fixture-planner", effort = "medium" }}
            plan_reviewer = {{ model = "fixture-plan-reviewer", effort = "high" }}
        ''')
        )

    def launch(self, *args, answers="CLI\nyes\n", timeout=90):
        try:
            return subprocess.run(
                [*self.entry, "--provider", "fixturetool", "--workspace", str(self.project), "--in-place", *args],
                cwd=self.root,
                env=self.env,
                input=answers,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as error:
            if os.environ.get("BUILD_AUDIT_ARTIFACTS"):
                for name, value in (("stdout", error.stdout), ("stderr", error.stderr)):
                    (self.root / ("command-timeout." + name + ".log")).write_bytes(
                        value.encode() if isinstance(value, str) else value or b""
                    )
            raise

    def complete_run(self, *, prompt="stdin", observe_stdin=False, track_invocations=False, events=False):
        self.configure_fixture(
            prompt=prompt, observe_stdin=observe_stdin, track_invocations=track_invocations, events=events
        )
        result = self.launch("--chat", "Build a greeting tool")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        run = next((self.project / ".autocode/runs").iterdir())
        return run, json.loads((run / "state.json").read_text())

    def test_bootstrap_uses_a_ds_store_only_directory(self):
        selected = self.root / "ds-store-only"
        selected.mkdir()
        (selected / ".DS_Store").write_text("finder metadata")

        project = autocode_workspaces.bootstrap(selected)

        self.assertEqual(selected, project)
        self.assertTrue((selected / ".git").is_dir())
        self.assertFalse((selected / "autocode-projects").exists())
        baseline = subprocess.run(
            ["git", "-C", str(selected), "log", "-1", "--format=%s"], check=True, capture_output=True, text=True
        )
        self.assertEqual("Autocode project baseline", baseline.stdout.strip())

    def requirements_answer_flow(self, *, answer="CLI", unattended=False):
        self.configure_fixture(track_invocations=True)
        result = self.launch(
            *(["--no-chat", "--skip-requirements"] if unattended else ["--chat"]),
            "Build a greeting tool",
            answers="" if unattended else answer + "\n",
        )
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        run = next((self.project / ".autocode/runs").iterdir())
        status = self.launch("--run-dir", str(run), "--status", "--json")
        self.assertEqual(0, status.returncode, status.stdout + status.stderr)
        view = json.loads(status.stdout)["view"]
        self.assertEqual("approve_plan", view["needs"]["kind"], view.get("needs"))
        self.assertEqual("build", view["workflow"])
        calls = (run / "invocations.txt").read_text().splitlines()
        self.assertEqual(2, calls.count("requirements_gather"), calls)
        self.assertLess(calls.index("requirements_gather", 1), calls.index("draft_plan"), calls)
        self.assertNotIn("builder", calls)
        self.assertFalse((self.project / "greet.py").exists(), "answering does not approve implementation")

    def test_inline_answer_refreshes_requirements_before_planning(self):
        self.requirements_answer_flow()

    def test_inline_default_refreshes_requirements_before_planning(self):
        self.requirements_answer_flow(answer="/default")

    def test_packaged_inline_answer_refreshes_requirements_before_planning(self):
        self.entry = [sys.executable, "-m", "autocode_cli.autocode"]
        self.requirements_answer_flow()

    def test_delegated_defaults_refresh_requirements_before_planning(self):
        self.requirements_answer_flow(unattended=True)

    def test_a_chat_in_a_folder_that_is_not_a_repository_names_the_project_it_moved_into(self):
        self.configure_fixture()
        selected = self.root / "no-repository"
        selected.mkdir()
        (selected / "README.md").write_text("# notes\n")

        result = subprocess.run(
            [*self.entry, "--provider", "fixturetool", "--workspace", str(selected), "--chat", "Build a greeting tool"],
            cwd=self.root,
            env=self.env,
            input="CLI\nyes\n",
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

        project = next(path for path in (selected / ".autocode" / "projects").iterdir())
        state = json.loads((next((project / ".autocode/runs").iterdir()) / "state.json").read_text())
        self.assertEqual({"selected": str(selected), "project": str(project)}, state["workspace_bootstrap"])
        # A client reads the conversation, so the disclosure is a message, not only view.workspace. It
        # follows the approved plan, the first point AutoCode writes files; the private project's path
        # stays in view.workspace.
        messages = run_view.view(state)["chat"]["messages"]
        ids = [row["id"] for row in messages]
        notice = messages[ids.index(chat_history.BOOTSTRAP_NOTICE)]
        self.assertEqual(chat_history.APPROVED_PLAN, messages[ids.index(chat_history.BOOTSTRAP_NOTICE) - 1]["text"])
        self.assertIn(str(selected), notice["text"])
        self.assertNotIn(str(project), notice["text"])
        # The project lived in the folder's own store until the build completed; then the build
        # was delivered to a named project beside the person's files, and the chat says where.
        self.assertEqual(selected / ".autocode" / "projects", project.parent)
        [delivered] = [path for path in selected.iterdir() if path.name not in (".autocode", "README.md")]
        self.assertIn(str(delivered), result.stdout)
        self.assertEqual(
            "main",
            subprocess.check_output(["git", "-C", str(delivered), "branch", "--show-current"], text=True).strip(),
        )
        built = subprocess.check_output(
            ["git", "-C", str(project), "ls-tree", "-r", "--name-only", "autocode/delivered"], text=True
        ).split()
        self.assertTrue(built)
        self.assertEqual(
            sorted(built), sorted(subprocess.check_output(["git", "-C", str(delivered), "ls-files"], text=True).split())
        )
        notes = [
            row
            for row in run_view.view(state)["chat"]["messages"]
            if row["id"].startswith(chat_history.DELIVERY_NOTICE)
        ]
        self.assertEqual(1, len(notes), messages)
        self.assertIn(str(delivered), notes[0]["text"])

    def test_config_tool_completes_with_a_capture_receipt(self):
        result = subprocess.run(
            [
                *self.entry,
                "--provider",
                "fixturetool",
                "--workspace",
                str(self.project),
                "--in-place",
                "--chat",
                "Build a greeting tool",
            ],
            cwd=self.root,
            env=self.env,
            input="CLI\nyes\n",
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        run = next((self.project / ".autocode/runs").iterdir())
        state = json.loads((run / "state.json").read_text())
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertEqual("fixturetool", state["settings"]["provider"])
        self.assertEqual({}, state["sessions"])
        sol = next(record for record in state["stages"] if record["stage"] == "tester")
        report = json.loads(Path(sol["output"]).read_text())
        self.assertTrue(report["checks"][0]["evidence_ref"].endswith("sol-greet.json"))
        self.assertFalse(report["checks"][0]["evidence_ref"].startswith("event:"))
        self.assertTrue(Path(report["checks"][0]["evidence_ref"]).is_file())
        self.assertEqual("", Path(sol["events"]).read_text())
        # The Validator must write runner-owned capture receipts and its report under
        # .autocode/, so it launches operational-write; its read-only SOURCE contract
        # stays enforced by the runner's after-stage snapshot, not the sandbox.
        self.assertEqual("workspace-write", sol["command"][sol["command"].index("--sandbox") + 1])
        terra = next(record for record in state["stages"] if record["stage"] == "builder")
        self.assertEqual("workspace-write", terra["command"][terra["command"].index("--sandbox") + 1])

    def test_a_builder_that_changes_nothing_escalates_to_the_tools_stronger_model_and_the_validator_moves(self):
        self.configure_fixture()
        provider = self.root / "config" / "autocode" / "providers" / "fixturetool.toml"
        provider.write_text(
            provider.read_text()
            + textwrap.dedent("""
            [builder_retry]
            strong_model = "fixture-validator"
            checker_model = "fixture-completion"
        """)
        )
        self.env["AUTOCODE_FIXTURE_IDLE_BUILDER_MODELS"] = "fixture-builder"
        result = self.launch("--chat", "Build a greeting tool")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        state = json.loads((next((self.project / ".autocode/runs").iterdir()) / "state.json").read_text())
        self.assertEqual("TASK_COMPLETE", state["status"])

        def models(stage):
            return [
                (
                    record["command"][record["command"].index("--model") + 1],
                    record["command"][record["command"].index("--role") + 1],
                )
                for record in state["stages"]
                if record["stage"] == stage
            ]

        # Two ordinary attempts, then the tool's stronger model, spelled as the tool spells it.
        self.assertEqual([("fixture-builder", "builder")] * 2 + [("fixture-validator", "builder")], models("builder"))
        # The Validator's model built the change, so a different model the tool serves checked it.
        self.assertEqual([("fixture-completion", "tester")], models("tester"))
        self.assertEqual(
            ["investigate", "retry", "investigate", "escalate"], [d["action"] for d in state["builder_retry_decisions"]]
        )
        self.assertEqual({"tester": "fixture-completion"}, state["builder_retry_decisions"][-1]["checker_models"])

    def test_report_file_missing_exit_uses_receipt_without_tool_events_or_repair(self):
        self.env["AUTOCODE_FIXTURE_MISSING_CHECK_EXIT"] = "1"
        _, state = self.complete_run()
        sol = next(record for record in state["stages"] if record["stage"] == "tester")
        self.assertEqual("", Path(sol["events"]).read_text())
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertEqual(0, json.loads(Path(sol["output"]).read_text())["checks"][0]["exit_code"])
        self.assertNotIn("exit_code", json.loads(Path(sol["reported_output"]).read_text())["checks"][0])
        self.assertEqual(1, len(sol["derived_check_metadata"]))
        spec_paths = list((Path(sol["output"]).parents[2] / "planning" / "report-check").glob("tester-*.json"))
        self.assertEqual(1, len(spec_paths))
        attempt = json.loads(spec_paths[0].read_text()).get("claim_context", {}).get("attempt", {})
        self.assertEqual(sol["events"], attempt.get("events"))
        self.assertEqual("report_file", attempt.get("output_mode"))
        self.assertEqual(sol["capture_context"], attempt.get("capture_context"))
        self.assertFalse(any(record.get("report_only") for record in state["stages"]))

    def test_event_stream_tool_completes_with_sessions_usage_and_event_evidence(self):
        run, state = self.complete_run(events=True)
        self.assertEqual("TASK_COMPLETE", state["status"])
        logged = [json.loads(line) for line in (run / "sessions.jsonl").read_text().splitlines()]
        execution = [
            record for record in state["stages"] if not record.get("planning") and not record.get("runner_owned")
        ]
        self.assertTrue(execution)
        for record in execution:
            self.assertTrue(record["supports_sessions"])
            self.assertEqual("fixturetool", record["provider"])
            self.assertNotIn("permission_config", record)
            self.assertFalse(Path(record["output"]).with_suffix(".opencode.json").exists())
            self.assertEqual(
                {"input_tokens": 140, "cached_input_tokens": 40, "output_tokens": 20, "reasoning_output_tokens": 0},
                record["metrics"]["provider_tokens"],
            )
        self.assertTrue(state["sessions"])
        self.assertTrue(set(state["sessions"].values()) <= {entry["session"] for entry in logged})
        sol = next(record for record in execution if record["stage"] == "tester")
        report = json.loads(Path(sol["output"]).read_text())
        self.assertEqual("event:prt_check", report["checks"][0]["evidence_ref"])
        self.assertEqual(sol["thread_id"], state["sessions"]["tester"])

    def test_file_prompt_delivers_prompt_with_closed_stdin(self):
        run, _ = self.complete_run(prompt="file", observe_stdin=True)
        observed = json.loads((run / "stdin-observation.json").read_text())
        self.assertEqual("", observed["stdin"])
        self.assertIn("CURRENT HANDOFF DATA", observed["prompt"])

    def test_file_prompt_fixture_observes_actual_stdin(self):
        prompt_file = self.root / "fixture-prompt.md"
        observation = self.root / "stdin-observation.json"
        report = self.root / "fixture-report.json"
        prompt_file.write_text(
            "PROMPT_FILE_MARKER\nCURRENT HANDOFF DATA\n"
            + json.dumps(
                {
                    "report_repair": True,
                    "original": {"contract_revision": 7, "contract_hash": "fixture", "task_id": "fixture"},
                }
            )
        )
        marker = "ACTUAL_STDIN_MARKER"
        result = subprocess.run(
            [
                sys.executable,
                self.env["PATH"].split(os.pathsep)[0] + "/fixture-tool",
                "--report",
                str(report),
                "--prompt-file",
                str(prompt_file),
                "--stdin-observation",
                str(observation),
            ],
            input=marker,
            capture_output=True,
            text=True,
            timeout=30,
        )

        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        observed = json.loads(observation.read_text())
        self.assertEqual(marker, observed["stdin"])
        self.assertIn("PROMPT_FILE_MARKER", observed["prompt"])

    def test_sessionless_checkpoint_resumes_without_relaunch(self):
        run, state = self.complete_run(track_invocations=True)
        terra_index = next(index for index, record in enumerate(state["stages"]) if record["stage"] == "builder")
        record = copy.deepcopy(state["stages"][terra_index])
        for later in state["stages"][terra_index + 1 :]:
            base = Path(later["output"]).with_suffix("")
            for artifact in base.parent.glob(base.name + ".*"):
                artifact.unlink()
        state["stages"] = state["stages"][:terra_index]
        state["history"] = state["history"][:terra_index]
        state.update(status="RUNNING", phase="EXECUTING", next_stage="builder", active_stage=record)
        (run / "state.json").write_text(json.dumps(state))
        before = (run / "invocations.txt").read_text().splitlines().count("builder")

        self.launch("--run-dir", str(run), "--no-chat", answers="")

        after = (run / "invocations.txt").read_text().splitlines().count("builder")
        self.assertEqual(before, after)
        saved = json.loads((run / "state.json").read_text())
        self.assertNotEqual("builder", saved["next_stage"])
        self.assertNotEqual("builder", saved.get("active_stage", {}).get("stage"))
        self.assertTrue(any(stage.get("recovered_at") for stage in saved["stages"] if stage["stage"] == "builder"))

    def test_a_plain_text_429_retries_with_backoff_and_pauses_resumably(self):
        # #562 + #4391: ``codex exec`` without --json ends a rate-limited stage with plain ERROR lines
        # and no JSON error event. It is classified as PAUSED_RATE_LIMIT, retried with bounded backoff
        # (respecting Retry-After), pauses resumably once retries are spent, and resumes once cleared.
        self.configure_fixture(track_invocations=True)
        self.env["AUTOCODE_FIXTURE_PLAIN_ERROR"] = (
            "ERROR: exceeded retry limit, last status: 429 Too Many Requests (Retry-After: 1)\n" * 2
        )
        paused = self.launch("--chat", "Build a greeting tool", timeout=240)
        self.assertEqual(2, paused.returncode, paused.stdout + paused.stderr)
        run = next((self.project / ".autocode/runs").iterdir())
        paused_state = json.loads((run / "state.json").read_text())
        view = run_view.view(paused_state)
        self.assertEqual("PAUSED_RATE_LIMIT", view["status"], view["stop_reason"])
        self.assertEqual("model_or_provider", view["pause_category"])
        self.assertEqual("recovery", view["recovery"]["category"])
        self.assertEqual("resume", (view["needs"] or {}).get("kind"))
        self.assertIn("--resume-paused", view["next_command"] or "")
        self.assertEqual(3, len(paused_state.get("automatic_rate_limit_recoveries") or []))
        self.assertEqual(4, (run / "invocations.txt").read_text().splitlines().count("tester"))

        del self.env["AUTOCODE_FIXTURE_PLAIN_ERROR"]
        resumed = self.launch("--run-dir", str(run), "--resume-paused", "--no-chat", answers="")

        self.assertEqual(0, resumed.returncode, resumed.stdout + resumed.stderr)
        done = run_view.view(json.loads((run / "state.json").read_text()))
        self.assertEqual("TASK_COMPLETE", done["status"], done.get("stop_reason"))
        self.assertEqual(5, (run / "invocations.txt").read_text().splitlines().count("tester"))

    def test_sessionless_incomplete_checkpoints_pause_without_relaunch(self):
        run, state = self.complete_run(track_invocations=True)
        terra = next(record for record in state["stages"] if record["stage"] == "builder")
        before = (run / "invocations.txt").read_text().splitlines().count("builder")
        output = Path(terra["output"])
        for name, update in (
            ("absent-exit", lambda record: record.pop("exit_code")),
            ("nonzero-exit", lambda record: record.update(exit_code=1)),
            ("missing-report", lambda record: output.rename(output.with_suffix(".saved"))),
        ):
            with self.subTest(name=name):
                active = copy.deepcopy(terra)
                state.update(status="RUNNING", phase="EXECUTING", next_stage="builder", active_stage=active)
                update(active)
                (run / "state.json").write_text(json.dumps(state))
                result = self.launch("--run-dir", str(run), "--no-chat", answers="")
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                saved = json.loads((run / "state.json").read_text())
                self.assertIn("active_stage", saved)
                self.assertEqual(before, (run / "invocations.txt").read_text().splitlines().count("builder"))
                if name == "missing-report":
                    output.with_suffix(".saved").rename(output)

    def test_sessionless_invalid_report_runs_report_only_repair(self):
        run, state = self.complete_run(track_invocations=True)
        terra = next(record for record in state["stages"] if record["stage"] == "builder")
        Path(terra["output"]).write_text("{}")
        state.update(status="RUNNING", phase="EXECUTING", next_stage="builder", active_stage=copy.deepcopy(terra))
        original_provider = runner.opencode
        self.addCleanup(setattr, runner, "opencode", original_provider)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "config"), "PATH": self.env["PATH"]}):
            runner.opencode = autocode_providers.resolve("fixturetool")
            with self.assertRaises(runner.ReportRepairQueued):
                runner.reconcile_active(state, run, self.project)
            runner.execute_report_repair(state, run, self.project)

        self.assertNotIn("pending_report_repair", state)
        self.assertTrue(state["report_repair_history"])
        self.assertEqual("builder_report_repair", state["stages"][-1]["stage"])

    def test_sessionless_legacy_repair_and_planning_retry_accept_durable_reports(self):
        run, state = self.complete_run()
        terra = next(record for record in state["stages"] if record["stage"] == "builder")
        legacy = copy.deepcopy(state)
        rejected = copy.deepcopy(terra)
        rejected.update(
            rejected=True, rejection_reason="Implementation evidence references a missing executed event: event:missing"
        )
        legacy.update(status="PAUSED_INVALID_OUTPUT", phase="PAUSED_OR_BLOCKED", stages=[rejected])
        legacy["settings"]["report_repair"] = {"max_attempts": 1}
        self.assertTrue(runner.recover_legacy_report_repair(legacy, run, self.project))

        planning = copy.deepcopy(state)
        active = copy.deepcopy(terra)
        active.update(stage="draft_plan", rejected=True)
        planning.update(status="PAUSED_INVALID_OUTPUT", next_stage="draft_plan", active_stage=active)
        self.assertTrue(runner.prepare_planning_retry(planning, run))
        self.assertNotIn("active_stage", planning)


if __name__ == "__main__":
    unittest.main()
