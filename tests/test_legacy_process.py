"""Conservative reader/writer classification for the legacy process guard."""

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import autocode_legacy_process as legacy
import autocode_process as processes
import psutil

TOOLS = Path(legacy.__file__).resolve().parent
RUNNER = "/usr/bin/python3 /ws/autocode/tools/autocode.py"
PATHS = "--workspace /ws/project --run-dir /ws/project/.autocode/runs/run-x"


class RunnerCommandTests(unittest.TestCase):
    def test_status_option_order_and_console_forms(self):
        for runner in (
            RUNNER,
            "/usr/bin/Python /ws/autocode/tools/autocode.py",
            "/usr/bin/autocode",
            "/usr/bin/python3 /venv/bin/autocode",
            "/usr/bin/python3 autocode",
            "/usr/bin/python3 /ws/autocode/tools/autocode_entry.py",
        ):
            for args in (
                f"--status {PATHS} --json",
                f"{PATHS} --status --json",
                "--run-dir=/ws/run --status --workspace=/ws/project",
            ):
                with self.subTest(runner=runner, args=args):
                    self.assertTrue(legacy._readonly_runner_argv(f"{runner} {args}".split()))
            for args in (f"{PATHS} --approve-goal token", f"{PATHS} --status --feedback text"):
                with self.subTest(runner=runner, args=args):
                    self.assertTrue(legacy.duplicate_runner_command(f"{runner} {args}"))

    def test_canonical_status_is_read_only(self):
        self.assertTrue(legacy._readonly_runner_argv(f"{RUNNER} --status {PATHS}".split()))

    def test_status_json_observer_is_read_only(self):
        for args in (
            f"--status {PATHS} --json",
            f"--status --json {PATHS}",
            f"--status {PATHS} --json --inspect-evidence",
        ):
            with self.subTest(args=args):
                self.assertTrue(legacy._readonly_runner_argv(f"{RUNNER} {args}".split()))

    def test_canonical_intervention_inspect_is_read_only(self):
        self.assertTrue(legacy._readonly_runner_argv(f"{RUNNER} intervention inspect {PATHS} --json".split()))
        self.assertTrue(
            legacy._readonly_runner_argv(
                f"{RUNNER} intervention inspect --json --run-dir=/ws/project/.autocode/runs/run-x --workspace=/ws/project".split()
            )
        )

    def test_inspector_requires_a_complete_unambiguous_reader_grammar(self):
        for args in (
            f"intervention inspect {PATHS}",
            "intervention inspect --json --workspace /ws/project",
            "intervention inspect --json --run-dir /ws/run",
            "intervention inspect --json --workspace relative --run-dir /ws/run",
            "intervention inspect --json --workspace /ws/project --run-dir relative",
            f"intervention inspect {PATHS} --json --json",
            f"intervention inspect {PATHS} --json=true",
            "intervention inspect --json --workspace= --run-dir=/ws/run",
            f"intervention inspect {PATHS} --json --workspace /ws/project",
            f"intervention inspect {PATHS} --json --run-dir /ws/run",
            f"intervention inspect {PATHS} --json --status",
            f"intervention inspect {PATHS} --json --dry-run",
            f"intervention inspect {PATHS} --json --inspect-evidence",
            f"intervention inspect {PATHS} --json --approve-goal token",
            f"intervention inspect {PATHS} --json --resume-paused",
            f"intervention inspect {PATHS} --json --request-milestone-checkpoints",
            f"intervention inspect {PATHS} --json --unknown",
            f"intervention inspect {PATHS} --json positional-task",
            f"intervention submit {PATHS} --json --request-id request --kind pause",
            f"bundle {PATHS} --json",
            "intervention inspect --json --workspace '/ws/project' --run-dir /ws/run",
            "intervention inspect --json --workspace /ws/project\\ space --run-dir /ws/run",
            f"intervention inspect {PATHS} --json\n--resume-paused",
        ):
            with self.subTest(args=args):
                self.assertTrue(legacy.duplicate_runner_command(f"{RUNNER} {args}"))
                self.assertFalse(legacy._readonly_runner_argv(f"{RUNNER} {args}".split()))

    def test_canonical_dry_run_is_read_only(self):
        self.assertTrue(legacy._readonly_runner_argv(f"{RUNNER} --dry-run {PATHS}".split()))

    def test_status_can_inspect_evidence(self):
        self.assertTrue(legacy._readonly_runner_argv(f"{RUNNER} --status {PATHS} --inspect-evidence".split()))

    def test_named_paths_accept_equals_and_either_order(self):
        self.assertTrue(
            legacy._readonly_runner_argv(
                f"{RUNNER} --status --run-dir=/ws/project/.autocode/runs/run-x --workspace=/ws/project".split()
            )
        )

    def test_coordinator_status_is_a_reader_but_its_mutating_actions_still_block(self):
        for args in (
            "coordinate status --run-dir /ws/run --json",
            "coordinate status --json --run-dir=/ws/run",
        ):
            self.assertTrue(legacy._readonly_runner_argv(f"{RUNNER} {args}".split()))
        for args in (
            "coordinate advance --run-dir /ws/run --json",
            "coordinate approve --run-dir /ws/run --token t --json",
            "coordinate status --run-dir /ws/run --json --resume-paused",
            "coordinate status --run-dir relative --json",
            "coordinate status --run-dir /ws/run --run-dir /ws/other --json",
            "coordinate status --run-dir /ws/run --json --json",
            "coordinate status --workspace /ws/project --run-dir /ws/run --json",
        ):
            self.assertTrue(legacy.duplicate_runner_command(f"{RUNNER} {args}"))

    def test_python_bytecode_and_buffering_switches_are_structural(self):
        self.assertTrue(
            legacy._readonly_runner_argv(
                f"/usr/bin/python3 -B -u /ws/autocode/tools/autocode.py --status {PATHS}".split()
            )
        )

    def test_missing_empty_relative_or_duplicate_paths_stay_blocking(self):
        for args in (
            "--status",
            "--status --workspace /ws/project",
            "--status --run-dir /ws/run",
            "--status --workspace /ws/project --run-dir",
            "--status --workspace= --run-dir=/ws/run",
            "--status --workspace=/ws/project --run-dir=",
            "--status --workspace relative --run-dir /ws/run",
            "--status --workspace /ws/project --run-dir relative",
            f"--status {PATHS} --workspace /ws/project",
            f"--status {PATHS} --run-dir /ws/run",
        ):
            with self.subTest(args=args):
                self.assertTrue(legacy.duplicate_runner_command(f"{RUNNER} {args}"))
                self.assertFalse(legacy._readonly_runner_argv(f"{RUNNER} {args}".split()))

    def test_unknown_duplicate_and_mixed_reader_flags_stay_blocking(self):
        for args in (
            f"--status {PATHS} --unknown",
            f"--status {PATHS} --json --json",
            f"--status {PATHS} --json=true",
            f"--dry-run {PATHS} --json",
            f"--status {PATHS} --status",
            f"--status {PATHS} --dry-run",
            f"--dry-run {PATHS} --inspect-evidence",
            f"--status {PATHS} --inspect-evidence --inspect-evidence",
            f"--status=true {PATHS}",
        ):
            with self.subTest(args=args):
                self.assertTrue(legacy.duplicate_runner_command(f"{RUNNER} {args}"))
                self.assertFalse(legacy._readonly_runner_argv(f"{RUNNER} {args}".split()))

    def test_status_with_mutation_options_stays_blocking(self):
        for mutation in (
            "--request-milestone-checkpoints",
            "--approve-goal synthetic-token",
            "--show-goal",
            "--answer question answer",
            "--feedback text",
            "--resume-paused",
            "--migrate-only",
            "--follow-up text",
            "--test-command pytest",
            "--builder-model model",
        ):
            for reader in ("--status", "--status --json", "--dry-run"):
                with self.subTest(reader=reader, mutation=mutation):
                    self.assertTrue(legacy.duplicate_runner_command(f"{RUNNER} {reader} {PATHS} {mutation}"))
                    self.assertFalse(legacy._readonly_runner_argv(f"{RUNNER} {reader} {PATHS} {mutation}".split()))

    def test_positional_task_and_embedded_status_text_stay_blocking(self):
        for args in (
            "--status .autocode/runs/run-x",
            f"status {PATHS}",
            f"task --status {PATHS}",
            f"--status {PATHS} task",
            f"-- --status {PATHS}",
            f"--feedback '--status {PATHS}'",
            "--workspace /ws/project --status --run-dir /ws/run",
        ):
            with self.subTest(args=args):
                self.assertTrue(legacy.duplicate_runner_command(f"{RUNNER} {args}"))

    def test_actual_script_slot_is_required(self):
        for command in (
            f"python3 -c 'autocode.py --status {PATHS}'",
            f"python3 helper.py autocode.py --status {PATHS}",
            f"python3 /ws/autocode/tools/autocode_builder_worker.py --status {PATHS}",
            f"python3 -m helper autocode.py --status {PATHS}",
        ):
            with self.subTest(command=command):
                self.assertTrue(legacy.duplicate_runner_command(command))

    def test_quoted_escaped_or_multiline_ps_text_stays_blocking(self):
        for command in (
            f"{RUNNER} --status --workspace '/ws/project' --run-dir /ws/run",
            f'{RUNNER} --status --workspace "/ws/project" --run-dir /ws/run',
            f"{RUNNER} --status --workspace /ws/project\\ space --run-dir /ws/run",
            f"{RUNNER} --status {PATHS}\n",
            f"{RUNNER} --status {PATHS}\r",
            f"{RUNNER} --status {PATHS} '",
        ):
            with self.subTest(command=command):
                self.assertTrue(legacy.duplicate_runner_command(command))

    def test_provider_commands_keep_blocking_even_with_status_tokens(self):
        for command in (
            "codex exec -C /ws/project -o /ws/project/.autocode/runs/run-x/report.json",
            f"codex exec --status {PATHS}",
            "codex exec resume session-id",
            f"opencode run --status {PATHS}",
            f"opencode.exe run --status {PATHS}",
        ):
            with self.subTest(command=command):
                self.assertTrue(legacy.duplicate_runner_command(command))

    def test_wrapper_shells_and_helper_app_prompt_text_are_not_runners(self):
        for command in (
            f"zsh -lc '{RUNNER} --status {PATHS}'",
            "sh /tmp/wrapper.sh --show-goal /ws/run",
            "/Applications/Helper.app/Contents/MacOS/Helper turn-ended "
            '{"input-messages":["python3 autocode.py --status codex exec"]}',
        ):
            with self.subTest(command=command):
                self.assertFalse(legacy.duplicate_runner_command(command))


class ExactArgvTests(unittest.TestCase):
    """Argument boundaries that ps text loses settle launchers and chat viewers."""

    def test_chat_viewer_and_readers_share_all_supported_entry_forms(self):
        entries = [
            ["/usr/bin/python3", "-Bu", "/ws/autocode.py"],
            ["/usr/bin/python3", "-Bu", "/ws/autocode_entry.py"],
            ["/usr/bin/python3", "-Bu", "/venv/bin/autocode"],
            ["/venv/bin/autocode"],
            *[
                ["/usr/bin/python3", "-Bu", "-m", module]
                for module in ("autocode", "autocode_entry", "autocode_cli.autocode", "autocode_cli.autocode_entry")
            ],
        ]
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertTrue(legacy.not_a_runner([*entry, "chat", "--run-dir", "/ws/run"]))
                self.assertFalse(legacy.not_a_runner([*entry, "chat about the bug", "--run-dir", "/ws/run"]))
                # The agent clients are viewers in the same way: they start an `autocode` child or a detached
                # drive for every action, and run no stage themselves (#4357).
                for client in (
                    ["agent-step", "status", "--run-dir", "/ws/run", "--wait", "100"],
                    ["agent-step", "--run-dir", "/ws/run", "changes"],
                    ["mcp", "--workspace", "/ws"],
                ):
                    self.assertTrue(legacy.not_a_runner([*entry, *client]))
                self.assertFalse(legacy.not_a_runner([*entry, "agent-step about the bug", "--run-dir", "/ws/run"]))
                if "-Bu" in entry:
                    self.assertFalse(
                        legacy.not_a_runner([*entry, "--status", "--workspace", "/ws", "--run-dir", "/ws/run"])
                    )
        for module_name in ("autocode_agent_step", "autocode_mcp", "autocode_chat_client"):
            for direct in (
                ["/usr/bin/python3", f"/ws/tools/{module_name}.py"],
                ["/usr/bin/python3", "-Bu", "-m", module_name],
                ["/usr/bin/python3", "-m", f"autocode_cli.{module_name}"],
            ):
                with self.subTest(direct=direct):
                    self.assertTrue(legacy.not_a_runner([*direct, "status", "--run-dir", "/ws/run", "--wait", "25"]))

    def test_launchers_and_chat_clients_run_no_stage(self):
        for argv in (
            [
                "/usr/bin/python3",
                "/ws/autocode/tools/autocode.py",
                "chat",
                "--workspace",
                "/ws/p",
                "--run-dir",
                "/ws/r",
            ],
            ["/usr/bin/python3", "-B", "-u", "/ws/autocode/tools/autocode.py", "chat"],
            ["/usr/bin/python3", "-Bu", "/ws/autocode/tools/autocode.py", "chat", "fix the resolver"],
            ["/venv/bin/python", "/home/u/.local/bin/autocode", "chat", "--run-dir", "/ws/r"],
            ["/home/u/.local/bin/autocode", "chat"],
            [
                "/usr/bin/python3",
                "/tmp/hold.py",
                "/usr/bin/python3",
                "/ws/autocode/tools/autocode.py",
                "--approve-goal",
            ],
            ["python3", "scenarios/run.py", "run", "--fake", "--", "autocode.py", "--run-dir", "/ws/r"],
        ):
            with self.subTest(argv=argv):
                self.assertTrue(legacy.not_a_runner(argv))

    def test_subcommands_that_run_no_stage_cannot_reach_the_controller(self):
        # RUNS_NO_STAGE is read as a viewer by the duplicate-runner scan. Each listed module's whole import
        # graph must stay clear of the controller and the main runner, so none can run a stage in-process.
        import ast

        import autocode_subcommands as subcommands

        tools = Path(legacy.__file__).resolve().parent

        def imported(module):
            path = tools / (module + ".py")
            names = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names.update(alias.name.split(".")[-1] for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    names.update([node.module.split(".")[-1]] if node.module else [])
                    names.update(alias.name for alias in node.names)
            return {name for name in names if (tools / (name + ".py")).exists()}

        for command in sorted(subcommands.RUNS_NO_STAGE):
            with self.subTest(command=command):
                seen, pending = set(), [subcommands.SUBCOMMANDS[command]]
                while pending:
                    module = pending.pop()
                    if module not in seen:
                        seen.add(module)
                        pending.extend(imported(module))
                self.assertFalse({"autocode", "autopilot"} & seen, sorted(seen))
        entry = ["/usr/bin/python3", "-Bu", "/ws/autocode.py"]
        self.assertTrue(legacy.not_a_runner([*entry, "worker", "launches", "--workspace", "/ws", "--run-dir", "/r"]))
        self.assertTrue(legacy.not_a_runner([*entry, "worker", "launch", "--run-dir", "/r", "--", "--run-dir", "/r"]))
        self.assertFalse(legacy.not_a_runner([*entry, "worker", "execute", "--receipt", "/r.json"]))
        self.assertFalse(legacy.not_a_runner([*entry, "--run-dir", "/r", "--approve-goal", "-"]))

    def test_runners_and_ambiguous_interpreter_calls_keep_the_ps_verdict(self):
        for argv in (
            [],
            ["python3"],
            ["/usr/bin/python3", "/ws/autocode/tools/autocode.py", "--approve-goal", "token", "--run-dir", "/ws/r"],
            ["/usr/bin/python3", "/ws/autocode/tools/autocode.py", "chat about the bug", "--run-dir", "/ws/r"],
            ["/usr/bin/python3", "/ws/autocode/tools/autocode.py"],
            ["/usr/bin/python3", "/ws/autocode/tools/autocode_builder_worker.py", "chat"],
            ["/usr/bin/python3", "/ws/autocode/tools/autopilot.py", "--run-dir", "/ws/r"],
            ["/usr/bin/python3", "/ws/autocode/tools/autocode_orchestrator.py", "--run-dir", "/ws/r"],
            ["/venv/bin/python", "/home/u/.local/bin/autocode", "--resume", "--run-dir", "/ws/r"],
            ["/home/u/.local/bin/autocode", "--resume"],
            ["/usr/bin/python3", "-c", "import runpy", "/ws/autocode/tools/autocode.py", "chat"],
            ["/usr/bin/python3", "-X", "dev", "/ws/autocode/tools/autocode.py", "chat"],
            ["/usr/bin/python3", "-W", "ignore", "/ws/autocode/tools/autocode.py", "chat"],
            ["codex", "exec", "-o", "/ws/r/out.json"],
            ["opencode", "run", "/ws/r"],
        ):
            with self.subTest(argv=argv):
                self.assertFalse(legacy.not_a_runner(argv))

    def test_exact_argv_is_used_only_while_it_is_the_process_ps_listed(self):
        argv = psutil.Process().cmdline()
        self.assertEqual(argv, legacy._exact_argv(os.getpid(), " ".join(argv)))
        self.assertIsNone(legacy._exact_argv(os.getpid(), " ".join(argv) + " --approve-goal token"))
        with patch.object(legacy.psutil, "Process", side_effect=psutil.AccessDenied(os.getpid())):
            self.assertIsNone(legacy._exact_argv(os.getpid(), " ".join(argv)))

    def test_only_a_confirmed_gone_process_is_skipped(self):
        pid = 48123
        command = "python3 autocode.py --status --run-dir /ws/run"
        for error, expected in (
            (psutil.NoSuchProcess(pid), legacy.PROCESS_GONE),
            (psutil.AccessDenied(pid), None),
            (psutil.ZombieProcess(pid), legacy.PROCESS_GONE),
        ):
            with self.subTest(error=type(error).__name__), patch.object(legacy.psutil, "Process", side_effect=error):
                self.assertIs(expected, legacy._exact_argv(pid, command))

    def test_a_zombie_whose_arguments_read_empty_is_gone(self):
        # Linux reads an exited, uncollected process's arguments as empty instead of refusing them (#4083).
        pid = 48123
        command = "python3 autocode.py --status --run-dir /ws/run"
        for status, expected in ((psutil.STATUS_ZOMBIE, legacy.PROCESS_GONE), (psutil.STATUS_RUNNING, None)):
            process = Mock(**{"cmdline.return_value": [], "status.return_value": status})
            with self.subTest(status=status), patch.object(legacy.psutil, "Process", return_value=process):
                self.assertIs(expected, legacy._exact_argv(pid, command))

    def test_lineage_holds_this_process_and_every_ancestor(self):
        lineage = legacy.own_lineage()
        self.assertLessEqual({os.getpid(), os.getppid()}, lineage)
        self.assertLessEqual({parent.pid for parent in psutil.Process().parents()}, lineage)
        with patch.object(legacy.psutil, "Process", side_effect=psutil.NoSuchProcess(os.getpid())):
            self.assertEqual({os.getpid(), os.getppid()}, legacy.own_lineage())


class LiveProcessGuardTests(unittest.TestCase):
    """The guard against real processes: argv as the kernel holds it, not a fake listing."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="legacy-live-guard-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.run = self.workspace / ".autocode/runs/run-x"
        self.run.mkdir(parents=True)
        # A stand-in AutoCode script that holds still until its stdin closes.
        self.autocode = self.workspace / "tools/autocode.py"
        self.autocode.parent.mkdir()
        self.autocode.write_text("import sys\nsys.stdin.read()\n")
        self.paths = ["--workspace", str(self.workspace), "--run-dir", str(self.run)]
        listing = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=30)
        if listing.returncode and "operation not permitted" in listing.stderr.lower():
            self.skipTest("this host denies a machine-wide process listing; the guard defers to the locks")

    def hold(self, *argv):
        """Start ``argv`` holding until this test ends; return its pid."""
        process = subprocess.Popen(argv, stdin=subprocess.PIPE)

        def stop():
            process.stdin.close()
            process.wait(timeout=30)

        self.addCleanup(stop)
        return process.pid

    def assert_busy(self, pid):
        with self.assertRaisesRegex(legacy.Paused, f"Existing run process {pid} is active") as caught:
            legacy.assert_no_legacy_process(self.run, self.workspace)
        self.assertEqual("PAUSED_WORKSPACE_BUSY", caught.exception.status)

    def test_status_json_observer_does_not_block_a_writer(self):
        self.autocode.write_text("import sys\nprint('ready', flush=True)\nsys.stdin.read()\n")
        process = subprocess.Popen(
            [sys.executable, str(self.autocode), "--status", *self.paths, "--json"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(process.communicate, "", timeout=30)
        self.assertEqual("ready\n", process.stdout.readline())
        legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_a_process_that_exits_after_the_listing_blocks_nothing(self):
        # A client polls --status while it starts its next action. ps lists the reader while it still runs; it
        # exits before its argv is read, and stays a zombie until the client collects it (#4083). The stale
        # listing named a possible runner, so the launch was refused as a duplicate. A writer that has exited
        # holds nothing either.
        for args in ([*self.paths, "--status", "--json"], [*self.paths, "--approve-goal", "token"]):
            with self.subTest(args=args[-2:]):
                process = subprocess.Popen([sys.executable, str(self.autocode), *args], stdin=subprocess.PIPE)
                self.addCleanup(process.wait, timeout=30)
                listing = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=30)
                self.assertIn(str(self.run), listing.stdout)
                process.stdin.close()
                observed, deadline = psutil.Process(process.pid), time.monotonic() + 30
                while observed.status() != psutil.STATUS_ZOMBIE:
                    self.assertLess(time.monotonic(), deadline, "the stand-in never exited")
                    time.sleep(0.01)
                with patch.object(legacy.subprocess, "run", return_value=listing):
                    legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_a_listed_process_whose_arguments_cannot_be_read_blocks_only_while_it_lives(self):
        # macOS refuses a process's arguments part way through its exit (psutil AccessDenied), a moment before
        # it is a zombie (#4083). The guard watches it: one that finishes exiting blocks nothing, one that stays
        # alive is still refused.
        self.autocode.write_text("import sys\nsys.stdin.read()\n")
        process = subprocess.Popen([sys.executable, str(self.autocode), *self.paths], stdin=subprocess.PIPE)
        self.addCleanup(process.wait, timeout=30)
        unreadable = patch.object(legacy, "_exact_argv", return_value=None)
        with unreadable, patch.object(legacy, "EXIT_OBSERVATION_SECONDS", 0):
            self.assert_busy(process.pid)
        listing = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=30)
        self.assertIn(str(self.run), listing.stdout)
        process.stdin.close()  # it exits while the guard watches the stale listing's row
        with unreadable, patch.object(legacy.subprocess, "run", return_value=listing):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_an_unconfirmed_process_is_judged_by_its_own_arguments_once_it_settles(self):
        # #4452: a start was refused over "PID 7026 ... evidence=unconfirmed": ps's text could not confirm the
        # process, it outlived the 2 s exit watch, and a few seconds later it was gone. Its own arguments, read
        # once it settles, decide: an agent's status poll is an observer; a runner is still refused, by run name.
        self.autocode.write_text("import sys\nsys.stdin.read()\n")
        unconfirmed = patch.object(legacy, "_exact_argv", return_value=None)
        stays = patch.object(legacy, "_exits_now", return_value=False)
        poll = self.hold(sys.executable, str(self.autocode), "agent-step", "status", "--run-dir", str(self.run))
        with unconfirmed, stays:
            legacy.assert_no_legacy_process(self.run, self.workspace)
        self.assertTrue(poll)
        runner = self.hold(sys.executable, str(self.autocode), *self.paths)
        with unconfirmed, stays, self.assertRaises(legacy.LegacyProcessBusy) as caught:
            legacy.assert_no_legacy_process(self.run, self.workspace)
        self.assertIn(f"process {runner} is active", str(caught.exception))
        self.assertIn(f"it works on run {self.run.name}", str(caught.exception))

    def test_an_agent_polling_the_run_it_just_started_does_not_block_its_start(self):
        # An agent starts a run, then at once polls `autocode agent-step status --run-dir RUN --wait 100`. The
        # start's own scan listed that poll as a possible runner and refused the start (#4357): 5 of 9 starts
        # through the Claude Code skill died this way. The same holds for the MCP server and its workspace.
        self.hold(
            sys.executable, str(self.autocode), "agent-step", "status", "--run-dir", str(self.run), "--wait", "100"
        )
        self.hold(sys.executable, str(self.autocode), "mcp", "--workspace", str(self.workspace))
        legacy.assert_no_legacy_process(self.run, self.workspace)
        writer = self.hold(sys.executable, str(self.autocode), *self.paths)
        self.assert_busy(writer)

    def test_reconnecting_worker_commands_do_not_block_the_controller_they_wait_for(self):
        # A person reconnecting over SSH lists the run's launches, or repeats a launch whose reply was lost,
        # while the dispatched controller starts. The controller's scan read those commands as runners,
        # refused with "Existing run process ... is active", and the launch never bound (#4380).
        workspace, run = str(self.workspace), str(self.run)
        self.hold(sys.executable, str(self.autocode), "worker", "launches", "--workspace", workspace, "--run-dir", run)
        self.hold(
            sys.executable,
            str(self.autocode),
            "worker",
            "launch",
            "--workspace",
            workspace,
            "--run-dir",
            run,
            "--checkpoint",
            "-",
            "--",
            "--run-dir",
            run,
            "--approve-goal",
            "-",
        )
        self.hold(sys.executable, str(self.autocode), "runs", "--json")
        legacy.assert_no_legacy_process(self.run, self.workspace)
        executing = self.hold(sys.executable, str(self.autocode), "worker", "execute", "--receipt", run + "/r.json")
        self.assert_busy(executing)

    def test_path_first_status_observer_does_not_block_a_writer(self):
        self.hold(sys.executable, str(self.autocode), *self.paths, "--status", "--json")
        legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_refusal_records_exact_writer_evidence_with_a_live_observer(self):
        self.hold(sys.executable, str(self.autocode), *self.paths, "--status", "--json")
        legacy.assert_no_legacy_process(self.run, self.workspace)
        writer = self.hold(sys.executable, str(self.autocode), *self.paths)
        with self.assertRaisesRegex(legacy.Paused, f"Existing run process {writer} is active") as caught:
            legacy.assert_no_legacy_process(self.run, self.workspace)
        self.assertEqual(
            f"Process check for PID {writer}: evidence=exact-arguments category=possible-runner status-option=absent",
            getattr(caught.exception, "diagnostic", None),
        )

    def test_status_with_mutation_is_still_a_writer(self):
        self.assert_busy(self.hold(sys.executable, str(self.autocode), *self.paths, "--status", "--feedback", "x"))

    def test_space_in_paths_uses_exact_arguments_for_readers_only(self):
        workspace = self.workspace / "project with spaces"
        workspace.mkdir()
        run = workspace / ".autocode/runs/run-x"
        run.mkdir(parents=True)
        args = ["--workspace", str(workspace), "--run-dir", str(run), "--status", "--json"]
        self.hold(sys.executable, str(self.autocode), *args)
        legacy.assert_no_legacy_process(run, workspace)

    def test_installed_console_writer_is_not_mistaken_for_a_reader(self):
        console = self.workspace / "autocode"
        console.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\n")
        console.chmod(0o755)
        self.assert_busy(self.hold(str(console), *self.paths, "--approve-goal", "token"))

    def test_path_containing_status_text_cannot_disguise_a_writer(self):
        workspace = self.workspace / "workspace --status"
        workspace.mkdir()
        run = workspace / ".autocode/runs/run-x"
        run.mkdir(parents=True)
        pid = self.hold(sys.executable, str(self.autocode), "--workspace", str(workspace), "--run-dir", str(run))
        with self.assertRaisesRegex(legacy.Paused, f"Existing run process {pid} is active"):
            legacy.assert_no_legacy_process(run, workspace)

    def test_runner_like_filename_with_status_suffix_is_not_an_observer(self):
        renamed = self.workspace / "autocode.py --status"
        renamed.write_text("import sys\nsys.stdin.read()\n")
        self.assert_busy(self.hold(sys.executable, str(renamed), *self.paths))

    def test_reading_coordination_status_does_not_block_a_source_run_launch(self):
        self.hold(sys.executable, str(self.autocode), "coordinate", "status", "--run-dir", str(self.run), "--json")
        legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_an_open_chat_on_the_run_does_not_block_its_next_action(self):
        self.hold(sys.executable, str(self.autocode), "chat", *self.paths)
        legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_a_terminal_holder_naming_the_run_command_does_not_block(self):
        holder = self.workspace / "hold.py"
        holder.write_text("import sys\nsys.stdin.read()\n")
        self.hold(sys.executable, str(holder), sys.executable, str(self.autocode), "--approve-goal", "t", *self.paths)
        legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_a_writer_on_the_run_still_blocks(self):
        self.assert_busy(self.hold(sys.executable, str(self.autocode), "--approve-goal", "token", *self.paths))

    def test_a_task_whose_text_starts_with_chat_still_blocks(self):
        self.assert_busy(self.hold(sys.executable, str(self.autocode), "chat about the bug", *self.paths))

    def test_the_python_launcher_that_started_this_command_does_not_block_it(self):
        """The launcher is two levels up, past an intermediate Python process, and its own
        argv names a writer for this run (a `python -c` launcher keeps the ps verdict, so
        only its place in this command's lineage clears it)."""
        check = (
            f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import autocode_legacy_process as legacy\n"
            f"try:\n legacy.assert_no_legacy_process({str(self.run)!r}, {str(self.workspace)!r}); print('clear')\n"
            "except legacy.Paused as paused:\n print(paused.status, paused)\n"
        )
        middle = (
            f"import subprocess, sys; raise SystemExit(subprocess.run([sys.executable, '-c', {check!r}]).returncode)"
        )
        launcher = (
            f"import subprocess, sys; raise SystemExit(subprocess.run([sys.executable, '-c', {middle!r}]).returncode)"
        )
        result = subprocess.run(
            [sys.executable, "-c", launcher, str(self.autocode), "--approve-goal", "token", *self.paths],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("clear", result.stdout.strip())


class ProcessGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="legacy-reader-guard-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.run = self.workspace / ".autocode/runs/run-x"
        self.run.mkdir(parents=True)
        self.paths = f"--workspace {self.workspace} --run-dir {self.run}"
        self.row_pids: list[int] = []
        # Fake listing PIDs have unknown identity unless a test supplies one.
        self.real_exact_argv = legacy._exact_argv
        identity = patch.object(legacy, "_exact_argv", return_value=None)
        identity.start()
        self.addCleanup(identity.stop)
        settled = patch.object(legacy, "_readable_argv", return_value=None)
        settled.start()
        self.addCleanup(settled.stop)
        # ... and stay alive while they are watched for an exit.
        alive = patch.object(legacy, "_exits_now", return_value=False)
        alive.start()
        self.addCleanup(alive.stop)

    def listing(self, *commands):
        """A fake listing whose row pids are never this test's own runner or an ancestor.

        The guard skips its whole lineage by design (pinned below), and a container test
        runner may really hold a low pid like 101 (#2446); assertions name the chosen pids.
        """
        reserved = legacy.own_lineage()
        self.row_pids = []
        candidate = 101
        while len(self.row_pids) < len(commands):
            if candidate not in reserved:
                self.row_pids.append(candidate)
            candidate += 1
        return subprocess.CompletedProcess(
            ["ps"], 0, "".join(f"{pid} {command}\n" for pid, command in zip(self.row_pids, commands, strict=True)), ""
        )

    def test_failed_inspection_keeps_thirty_second_bound_and_only_bounded_first_stderr(self):
        detail = "ps: diagnostic " + "x" * 240
        outcomes = (
            (
                subprocess.TimeoutExpired(["ps"], 30, output="PRIVATE_OUTPUT", stderr="PRIVATE_STDERR"),
                "ps did not finish within 30 s",
            ),
            (OSError("PRIVATE_OS_ERROR"), "ps could not start: OSError"),
            (
                subprocess.CompletedProcess(["ps"], 7, "PRIVATE_OUTPUT", detail + "\nPRIVATE_SECOND_LINE\n"),
                "ps exited 7: " + detail[:200],
            ),
        )
        for outcome, expected in outcomes:
            effect = {"side_effect": outcome} if isinstance(outcome, BaseException) else {"return_value": outcome}
            with (
                self.subTest(expected=expected),
                patch.object(legacy.subprocess, "run", **effect) as listed,
                self.assertRaises(legacy.Paused) as caught,
            ):
                legacy.assert_no_legacy_process(self.run, self.workspace)
            self.assertEqual("PAUSED_PROCESS_CHECK", caught.exception.status)
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn("PRIVATE_", str(caught.exception))
            self.assertNotIn(detail[:201], str(caught.exception))
            listed.assert_called_once_with(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=30)

    def test_listing_permission_denial_remains_workspace_lock_fallback(self):
        with patch.object(legacy.subprocess, "run", side_effect=OSError("operation not permitted PRIVATE")):
            legacy.assert_no_legacy_process(self.run, self.workspace)
        result = subprocess.CompletedProcess(["ps"], 1, "", "operation not permitted PRIVATE")
        with patch.object(legacy.subprocess, "run", return_value=result):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_status_observer_does_not_block_a_writer(self):
        command = f"{RUNNER} --status {self.paths}"
        with (
            patch.object(legacy.subprocess, "run", return_value=self.listing(command)),
            patch.object(legacy, "_exact_argv", return_value=command.split()),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_cli_emits_bounded_diagnostic_for_an_unconfirmed_process(self):
        import autocode

        stdout, stderr = io.StringIO(), io.StringIO()
        command = f"{RUNNER} --status {self.paths}"
        listing = self.listing(command)
        pid = self.row_pids[0]
        with (
            patch.object(legacy.subprocess, "run", return_value=listing),
            patch.object(
                autocode, "main", side_effect=lambda: legacy.assert_no_legacy_process(self.run, self.workspace)
            ),
            patch.object(sys, "stdout", stdout),
            patch.object(sys, "stderr", stderr),
        ):
            self.assertEqual(2, autocode.cli())
        self.assertEqual("", stdout.getvalue())
        self.assertEqual(
            [
                f"autocode: Existing run process {pid} is active; leave it untouched (it works on run run-x)",
                f"Process check for PID {pid}: evidence=unconfirmed category=unknown status-option=unknown",
            ],
            stderr.getvalue().splitlines(),
        )

    def test_confirmed_process_diagnostic_classifies_bounded_facts(self):
        for argv, category, status in (
            (["/usr/bin/codex", "exec", "private provider arguments"], "provider-command", "absent"),
            (["/usr/bin/python3", "autocode.py", "--status"], "possible-runner", "present"),
        ):
            with self.subTest(category=category):
                observation = legacy.LegacyProcessBusy(7, argv)
                self.assertEqual(
                    f"Process check for PID 7: evidence=exact-arguments category={category} status-option={status}",
                    observation.diagnostic,
                )

    def test_exact_path_first_status_does_not_block_a_writer(self):
        argv = [
            "/usr/bin/python3",
            "/ws/autocode.py",
            "--run-dir",
            str(self.run),
            "--workspace",
            str(self.workspace),
            "--status",
            "--json",
        ]
        command = " ".join(argv)
        with patch.object(legacy.subprocess, "run", return_value=self.listing(command)):
            with patch.object(legacy, "_exact_argv", return_value=argv):
                legacy.assert_no_legacy_process(self.run, self.workspace)
            with patch.object(legacy, "_exact_argv", return_value=None), self.assertRaises(legacy.Paused):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_leading_status_requires_authenticated_arguments(self):
        command = f"{RUNNER} --status {self.paths}"
        with patch.object(legacy.subprocess, "run", return_value=self.listing(command)):
            with patch.object(legacy, "_exact_argv", return_value=None), self.assertRaises(legacy.Paused):
                legacy.assert_no_legacy_process(self.run, self.workspace)
            with patch.object(legacy, "_exact_argv", return_value=command.split()):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_status_process_that_exited_after_ps_does_not_block(self):
        command = f"{RUNNER} --status {self.paths}"
        listing = self.listing(command)
        with (
            patch.object(legacy.subprocess, "run", return_value=listing),
            patch.object(legacy, "_exact_argv", side_effect=self.real_exact_argv),
            patch.object(legacy.psutil, "Process", side_effect=psutil.NoSuchProcess(self.row_pids[0])),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_status_process_with_denied_identity_stays_blocked(self):
        command = f"{RUNNER} --status {self.paths}"
        listing = self.listing(command)
        with (
            patch.object(legacy.subprocess, "run", return_value=listing),
            patch.object(legacy, "_exact_argv", side_effect=self.real_exact_argv),
            patch.object(legacy.psutil, "Process", side_effect=psutil.AccessDenied(self.row_pids[0])),
            self.assertRaises(legacy.Paused),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_unavailable_spaced_provider_identity_stays_blocking(self):
        for executable, verb in (("codex", "exec"), ("opencode", "run"), ("opencode.exe", "run")):
            argv = [f"/tmp/provider folder/{executable}", verb, "--run-dir", str(self.run)]
            with (
                self.subTest(executable=executable),
                patch.object(legacy.subprocess, "run", return_value=self.listing(" ".join(argv))),
            ):
                with patch.object(legacy, "_exact_argv", return_value=argv), self.assertRaises(legacy.Paused):
                    legacy.assert_no_legacy_process(self.run, self.workspace)
                with patch.object(legacy, "_exact_argv", return_value=None), self.assertRaises(legacy.Paused):
                    legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_ambiguous_interpreter_name_never_authorizes_a_reader(self):
        argv = [
            "/usr/bin/python3 --status",
            "/ws/autocode.py",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
        ]
        with (
            patch.object(legacy.subprocess, "run", return_value=self.listing(" ".join(argv))),
            patch.object(legacy, "_exact_argv", return_value=argv),
            self.assertRaises(legacy.Paused),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_exact_argv_classifies_interpreter_in_spaced_directory(self):
        runner = ["/tmp/interpreter folder/python3", "/ws/autocode.py"]
        paths = ["--workspace", str(self.workspace), "--run-dir", str(self.run)]
        for args, blocked in ((["--status", *paths], False), ([*paths, "--approve-goal", "token"], True)):
            argv = [*runner, *args]
            with (
                self.subTest(args=args),
                patch.object(legacy.subprocess, "run", return_value=self.listing(" ".join(argv))),
                patch.object(legacy, "_exact_argv", return_value=argv),
            ):
                if blocked:
                    with self.assertRaises(legacy.Paused):
                        legacy.assert_no_legacy_process(self.run, self.workspace)
                else:
                    legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_unavailable_argv_for_spaced_interpreter_stays_blocking(self):
        command = f"/tmp/interpreter folder/python3 /ws/autocode.py --status {self.paths}"
        with (
            patch.object(legacy.subprocess, "run", return_value=self.listing(command)),
            patch.object(legacy, "_exact_argv", return_value=None),
            self.assertRaises(legacy.Paused),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_spaced_console_path_requires_exact_arguments(self):
        argv = [
            "/tmp/interpreter folder/autocode",
            "--status",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
        ]
        command = " ".join(argv)
        with patch.object(legacy.subprocess, "run", return_value=self.listing(command)):
            with patch.object(legacy, "_exact_argv", return_value=argv):
                legacy.assert_no_legacy_process(self.run, self.workspace)
            with patch.object(legacy, "_exact_argv", return_value=None), self.assertRaises(legacy.Paused):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_exact_shell_wrapper_is_not_mistaken_for_spaced_interpreter(self):
        argv = ["/bin/zsh", "-c", f"/tmp/interpreter folder/python3 /ws/autocode.py --status {self.paths}"]
        with (
            patch.object(legacy.subprocess, "run", return_value=self.listing(" ".join(argv))),
            patch.object(legacy, "_exact_argv", return_value=argv),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_module_entry_observers_and_writers_use_exact_arguments(self):
        paths = ["--workspace", str(self.workspace), "--run-dir", str(self.run)]
        for module in ("autocode", "autocode_entry", "autocode_cli.autocode", "autocode_cli.autocode_entry"):
            for args, blocked in (
                (["--status", *paths], False),
                ([*paths, "--status", "--resume-paused"], True),
                ([*paths, "--resume-paused"], True),
            ):
                argv = ["/usr/bin/python3", "-B", "-m", module, *args]
                command = " ".join(argv)
                with (
                    self.subTest(module=module, args=args),
                    patch.object(legacy.subprocess, "run", return_value=self.listing(command)),
                ):
                    with patch.object(legacy, "_exact_argv", return_value=argv):
                        if blocked:
                            with self.assertRaises(legacy.Paused):
                                legacy.assert_no_legacy_process(self.run, self.workspace)
                        else:
                            legacy.assert_no_legacy_process(self.run, self.workspace)
                    with patch.object(legacy, "_exact_argv", return_value=None), self.assertRaises(legacy.Paused):
                        legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_spaced_reader_requires_matching_exact_arguments(self):
        argv = [
            "/usr/bin/python3",
            "/ws/autocode.py",
            "--workspace",
            "/ws/project space",
            "--run-dir",
            str(self.run),
            "--status",
        ]
        command = " ".join(argv)
        listing = self.listing(command)
        with patch.object(legacy.subprocess, "run", return_value=listing):
            with patch.object(legacy, "_exact_argv", return_value=argv):
                legacy.assert_no_legacy_process(self.run, self.workspace)
            with patch.object(legacy, "_exact_argv", return_value=None):
                with self.assertRaises(legacy.Paused):
                    legacy.assert_no_legacy_process(self.run, self.workspace)
            with patch.object(legacy, "_exact_argv", return_value=[*argv, "--resume-paused"]):
                with self.assertRaises(legacy.Paused):
                    legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_status_inside_path_is_never_promoted_to_a_reader(self):
        argv = [
            "/usr/bin/python3",
            "/ws/autocode.py",
            "--workspace",
            "/ws/project --status",
            "--run-dir",
            str(self.run),
        ]
        command = " ".join(argv)
        with patch.object(legacy.subprocess, "run", return_value=self.listing(command)):
            for exact in (None, argv):
                with patch.object(legacy, "_exact_argv", return_value=exact), self.assertRaises(legacy.Paused):
                    legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_dry_run_observer_does_not_block_a_writer(self):
        command = f"{RUNNER} --dry-run {self.paths}"
        with (
            patch.object(legacy.subprocess, "run", return_value=self.listing(command)),
            patch.object(legacy, "_exact_argv", return_value=command.split()),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_intervention_inspector_does_not_block_a_writer(self):
        command = f"{RUNNER} intervention inspect {self.paths} --json"
        with (
            patch.object(legacy.subprocess, "run", return_value=self.listing(command)),
            patch.object(legacy, "_exact_argv", return_value=command.split()),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_inspector_does_not_hide_a_real_writer_or_bundle_export(self):
        inspector = f"{RUNNER} intervention inspect {self.paths} --json"
        for writer in (f"{RUNNER} --approve-goal token {self.paths}", f"{RUNNER} bundle {self.run}"):
            with (
                self.subTest(writer=writer),
                patch.object(legacy.subprocess, "run", return_value=self.listing(inspector, writer)),
                patch.object(legacy, "_exact_argv", side_effect=lambda _pid, command: command.split()),
            ):
                with self.assertRaisesRegex(legacy.Paused, f"Existing run process {self.row_pids[1]}"):
                    legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_reader_does_not_hide_a_second_writer(self):
        with (
            patch.object(
                legacy.subprocess,
                "run",
                return_value=self.listing(
                    f"{RUNNER} --status {self.paths}", f"{RUNNER} --approve-goal token {self.paths}"
                ),
            ),
            patch.object(legacy, "_exact_argv", side_effect=lambda _pid, command: command.split()),
        ):
            with self.assertRaisesRegex(legacy.Paused, f"Existing run process {self.row_pids[1]}"):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_status_with_a_queued_mutation_still_blocks(self):
        command = f"{RUNNER} --status {self.paths} --request-milestone-checkpoints"
        with patch.object(legacy.subprocess, "run", return_value=self.listing(command)):
            with self.assertRaisesRegex(legacy.Paused, f"Existing run process {self.row_pids[0]}"):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_owned_marker_still_blocks_before_reader_exemption(self):
        for owned in ([], [{"pid": 101}]):
            with (
                self.subTest(owned=owned),
                patch.object(Path, "exists", return_value=True),
                patch.object(legacy, "read", return_value={"processes": owned}),
                patch.object(processes, "live_processes", return_value=owned),
                patch.object(
                    legacy.subprocess, "run", return_value=self.listing(f"{RUNNER} --status {self.paths}")
                ) as listed,
            ):
                with self.assertRaisesRegex(legacy.Paused, "Provider commands from an earlier stage"):
                    legacy.assert_no_legacy_process(self.run, self.workspace)
                listed.assert_not_called()

    def test_dead_owned_marker_does_not_make_a_status_reader_a_writer(self):
        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(legacy, "read", return_value={"processes": [{"pid": 101}]}),
            patch.object(processes, "live_processes", return_value=[]),
            patch.object(legacy.subprocess, "run", return_value=self.listing(f"{RUNNER} --status {self.paths}")),
            patch.object(legacy, "_exact_argv", side_effect=lambda _pid, command: command.split()),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_a_failed_inspection_still_refuses_and_names_how_it_failed(self):
        # #1059: one generic refusal hid whether ps could not start, timed out or exited with an error.
        secret = "ghp_" + "S" * 36
        cases = {
            "could not start": (
                FileNotFoundError(2, "No such file or directory", "ps"),
                "ps could not start: No such file or directory",
            ),
            "timeout": (subprocess.TimeoutExpired(["ps"], 30), "ps did not finish within 30 s"),
            "exit": (
                subprocess.CompletedProcess(
                    ["ps"], 1, f"101 {RUNNER} --token {secret}\n", f"ps: sysctl failed {secret}\nmore\n"
                ),
                "ps exited 1: ps: sysctl failed [REDACTED]",
            ),
            "silent exit": (subprocess.CompletedProcess(["ps"], 1, "", ""), "ps exited 1)"),
        }
        for name, (outcome, cause) in cases.items():
            effect = {"side_effect": outcome} if isinstance(outcome, BaseException) else {"return_value": outcome}
            with (
                self.subTest(name),
                patch.object(legacy.subprocess, "run", **effect),
                self.assertRaises(legacy.Paused) as caught,
            ):
                legacy.assert_no_legacy_process(self.run, self.workspace)
            message = str(caught.exception)
            self.assertEqual("PAUSED_PROCESS_CHECK", caught.exception.status)
            self.assertTrue(message.startswith("Cannot inspect legacy workers ("), message)
            self.assertTrue(message.endswith("; refuse possible duplicate launch"), message)
            self.assertIn(cause, message)
            self.assertNotIn(secret, message)
            self.assertNotIn("--token", message)  # the listing never reaches the message

    def test_another_workspaces_relative_suffix_does_not_block_this_run(self):
        relative = os.path.relpath(self.run, self.workspace)
        with patch.object(
            legacy.subprocess, "run", return_value=self.listing(f"{RUNNER} --run-dir /another-workspace/{relative}")
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_mutation_continuation_cannot_hide_after_a_status_row(self):
        result = self.listing(f"{RUNNER} --status {self.paths}")
        result.stdout += "--request-milestone-checkpoints\n"
        with patch.object(legacy.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(legacy.Paused, f"Existing run process {self.row_pids[0]}"):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_blank_continuation_keeps_status_text_ambiguous(self):
        result = self.listing(f"{RUNNER} --status {self.paths}")
        result.stdout += "\n"
        with patch.object(legacy.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(legacy.Paused, f"Existing run process {self.row_pids[0]}"):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_non_numeric_continuation_is_not_a_new_process_row(self):
        result = self.listing(f"{RUNNER} --status {self.paths}")
        result.stdout += "not-a-pid --request-milestone-checkpoints\n"
        with patch.object(legacy.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(legacy.Paused, f"Existing run process {self.row_pids[0]}"):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_numeric_continuation_without_a_command_stays_ambiguous(self):
        result = self.listing(f"{RUNNER} --status {self.paths}")
        result.stdout += "202\n"
        with patch.object(legacy.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(legacy.Paused, f"Existing run process {self.row_pids[0]}"):
                legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_malformed_leading_row_refuses_inspection_without_printing_arguments(self):
        result = self.listing(f"{RUNNER} --status {self.paths}")
        result.stdout = "not-a-pid unrelated-argument\n" + result.stdout
        with patch.object(legacy.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(legacy.Paused, "Cannot parse legacy workers") as caught:
                legacy.assert_no_legacy_process(self.run, self.workspace)
        self.assertEqual("PAUSED_PROCESS_CHECK", caught.exception.status)
        self.assertNotIn("unrelated-argument", str(caught.exception))

    def test_valid_own_and_parent_rows_remain_ignored(self):
        command = f"{RUNNER} --approve-goal token {self.paths}"
        result = subprocess.CompletedProcess(["ps"], 0, f"{os.getpid()} {command}\n{os.getppid()} {command}\n", "")
        with patch.object(legacy.subprocess, "run", return_value=result):
            legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_the_listing_fixture_still_names_a_writer_when_this_runner_holds_pid_101(self):
        """A container runner may really hold a low pid like 101 (#2446): the guard skips
        its own lineage by design, so the fixture's fake listing pids must never collide
        with it while still naming a foreign writer."""
        command = f"{RUNNER} --approve-goal token {self.paths}"
        with (
            patch("os.getpid", return_value=101),
            patch("os.getppid", return_value=102),
            patch.object(legacy.psutil, "Process", side_effect=psutil.NoSuchProcess(101)),
        ):
            result = self.listing(command)
            self.assertEqual([103], self.row_pids)
            with patch.object(legacy.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(legacy.Paused, "Existing run process 103"):
                    legacy.assert_no_legacy_process(self.run, self.workspace)

    def test_other_workspace_continuation_does_not_attach_to_next_reader(self):
        relative = os.path.relpath(self.run, self.workspace)
        result = subprocess.CompletedProcess(
            ["ps"],
            0,
            f"101 {RUNNER} --run-dir /another-workspace/{relative}\n"
            "--request-milestone-checkpoints\n"
            f"102 {RUNNER} --status {self.paths}\n",
            "",
        )
        with (
            patch.object(legacy.subprocess, "run", return_value=result),
            patch.object(legacy, "_exact_argv", side_effect=lambda _pid, command: command.split()),
        ):
            legacy.assert_no_legacy_process(self.run, self.workspace)


if __name__ == "__main__":
    unittest.main()
