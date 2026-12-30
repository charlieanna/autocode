"""The public launch seam must fail before models if its tool boundary is absent."""

import importlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_provider_launch as launch
import autocode_tool_containment as containment
import autocode_util as util

import tests  # noqa: F401 - runtime import path

SANDBOX = containment.SANDBOX_EXEC if containment.backend() == containment.SEATBELT else containment.BWRAP


class SetupCheckTests(unittest.TestCase):
    """A model-free setup check that only ran out of time is tried once more and never read as a broken
    setup: the rule Kilo's own setup checks follow (#2959), for the sandbox's checks too."""

    def check(self, *outcomes):
        answers = iter(outcomes)
        self.limits = []

        def run(argv, **options):
            self.limits.append(options["timeout"])
            answer = next(answers)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        with mock.patch.object(containment.captured, "run_metadata", side_effect=run):
            return containment.setup_check(["/bin/true"], what="The fixture check", timeout=10)

    def test_a_check_that_ran_out_of_time_once_is_run_again_with_the_rest_of_the_budget(self):
        late = subprocess.TimeoutExpired(["/bin/true"], 10)
        answer = subprocess.CompletedProcess(["/bin/true"], 0, "", "")
        self.assertIs(answer, self.check(late, answer))
        first, second = self.limits
        self.assertEqual(10, first)
        self.assertTrue(10 < second <= containment.SETUP_CHECK_SECONDS, second)

    def test_two_timeouts_say_the_check_ran_out_of_time_and_nothing_about_the_setup(self):
        late = subprocess.TimeoutExpired(["/bin/true"], 10)
        with self.assertRaises(containment.SetupCheckTimeout) as raised:
            self.check(late, late)
        # The run-setup checks report a problem for any SubprocessError; this one stays among them.
        self.assertIsInstance(raised.exception, subprocess.SubprocessError)
        self.assertRegex(str(raised.exception), r"^The fixture check did not answer within 10 seconds, nor within \d+")
        self.assertIn("only ran out of time", str(raised.exception))
        self.assertEqual(2, len(self.limits))

    def test_an_answer_or_an_os_error_is_never_retried(self):
        refused = subprocess.CompletedProcess(["/bin/true"], 3, "", "no namespaces")
        self.assertIs(refused, self.check(refused))
        self.assertEqual(1, len(self.limits))
        with self.assertRaises(FileNotFoundError):
            self.check(FileNotFoundError("no such tool"))
        self.assertEqual(1, len(self.limits))

    @unittest.skipUnless(SANDBOX and Path(SANDBOX).is_file(), "no sandbox binary on this host")
    def test_the_contained_shell_is_prepared_when_its_start_check_answers_the_second_time(self):
        probes = []

        def slow_once(argv, **options):
            if Path(argv[0]).name == "shell" and argv[1] == "-c":
                probes.append(options["timeout"])
                if len(probes) == 1:
                    raise subprocess.TimeoutExpired(argv, options["timeout"])
            return subprocess.CompletedProcess(argv, 0, "", "")

        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root).resolve() / "project"
            workspace.mkdir()
            with mock.patch.object(containment.captured, "run_metadata", side_effect=slow_once):
                boundary = containment.prepare(workspace, allow_write=False)
        self.assertEqual(2, len(probes))
        self.assertEqual(10, probes[0])
        self.assertEqual(str(workspace), boundary["workspace"])


class LaunchContainment(unittest.TestCase):
    def test_metadata_cleanup_uncertainty_is_not_a_waivable_boundary_failure(self):
        error = launch.processes.ProcessError("fixture metadata cleanup unknown")
        self.adapter.launch.side_effect = error
        with self.assertRaises(launch.processes.ProcessError) as raised:
            launch.prepare(**self.options)
        self.assertIs(error, raised.exception)

    def test_unsupported_kilo_variant_is_a_transport_refusal_not_a_sandbox_failure(self):
        from providers.kilocode import KiloEffortError

        self.adapter.launch.side_effect = KiloEffortError("Unsupported medium; supported: high, low, max")
        for writing in (False, True):
            with self.subTest(writing=writing), self.assertRaises(util.Paused) as raised:
                launch.prepare(**{**self.options, "allow_write": writing})
            self.assertEqual("PAUSED_TRANSPORT_UNVERIFIED", raised.exception.status)
            self.assertNotIn("sandbox", str(raised.exception))
            self.assertNotIn("Restore qualified", str(raised.exception))

    def test_a_kilo_probe_that_only_ran_out_of_time_is_a_named_pause(self):
        # #2959: a Builder stage asks for no shell boundary, so the probe's timeout escaped as a raw
        # subprocess error and the controller died unnamed instead of pausing where the run can resume.
        for prefix in ("", "tools."):
            KiloProvider = importlib.import_module(prefix + "providers.kilocode").KiloProvider
            KiloProbeTimeout = importlib.import_module(prefix + "providers.kilocode_probe").KiloProbeTimeout
            module = importlib.import_module(prefix + "autocode_provider_launch")

            refusal = KiloProbeTimeout(
                "Kilo's debug agent code check exhausted its 90-second setup budget after 2 attempt(s); "
                "no model request was launched"
            )
            # A Linux Kilo Builder is contained too since #3770, so its timeout names the boundary as a checker's does.
            cases = (
                (True, "PAUSED_TOOL_CONTAINMENT", "Bounded setup retries were exhausted"),
                (False, "PAUSED_TOOL_CONTAINMENT", "Bounded setup retries were exhausted"),
            )
            for writing, status, named in cases:
                kilo = object.__new__(KiloProvider)
                kilo.launch = mock.Mock(side_effect=refusal)
                with self.subTest(writing=writing):
                    with (
                        mock.patch.object(module.sys, "platform", "linux"),
                        self.assertRaises(module.util.Paused) as raised,
                    ):
                        module.prepare(**{**self.options, "adapter": kilo, "allow_write": writing})
                    self.assertEqual(status, raised.exception.status)
                    self.assertIn(named, str(raised.exception))
                    self.assertNotIn("Restore qualified", str(raised.exception))

    def test_a_sandbox_check_that_only_ran_out_of_time_is_not_blamed_on_the_setup(self):
        """Live Arena sweep, 2026-11-18 (sympy-matrix-derivatives): a contained shell's ``exit 0`` overran
        its 10 seconds at a load average of 235, and the run paused telling the person to "Restore a
        qualified Kilo and its kernel shell setup", which was never broken."""
        from providers.kilocode import KiloProvider

        refusal = containment.SetupCheckTimeout(
            "The contained shell's start check did not answer within 10 seconds, nor within 50 on a second "
            "attempt; the check only ran out of time, and no provider was launched"
        )
        kilo = object.__new__(KiloProvider)
        kilo.launch = mock.Mock(side_effect=refusal)
        self.adapter.launch.side_effect = refusal
        for name, adapter, platform in (("kilo", kilo, "linux"), ("opencode", self.adapter, launch.sys.platform)):
            with (
                self.subTest(tool=name),
                mock.patch.object(launch.sys, "platform", platform),
                self.assertRaises(util.Paused) as raised,
            ):
                launch.prepare(**{**self.options, "adapter": adapter})
            self.assertEqual("PAUSED_TOOL_CONTAINMENT", raised.exception.status)
            self.assertIn("The contained shell's start check did not answer within 10 seconds", str(raised.exception))
            self.assertIn("Running out of time does not establish a broken sandbox or tool", str(raised.exception))
            self.assertNotIn("Restore", str(raised.exception))
            self.assertNotIn("--allow-uncontained-tools", str(raised.exception))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.policy = {"version": 1, "workspace": str(self.root), "scratch": str(self.root / ".autocode/stage/scratch")}
        self.adapter = SimpleNamespace(
            NAME="opencode",
            CONFIGURED=False,
            launch=mock.Mock(
                return_value=(["opencode", "run"], {"AUTOCODE_TOOL_CONTAINMENT": json.dumps(self.policy)}, {})
            ),
        )
        self.options = dict(
            engine="opencode",
            adapter=self.adapter,
            role="validator",
            route_role="tester",
            workspace=self.root,
            run_dir=self.root / ".autocode/runs/one",
            session=None,
            model="openai/gpt-6-sol",
            effort="high",
            allow_write=False,
            planning=False,
            report=self.root / "output.json",
            schema=self.root / "schema.json",
            prompt_file=self.root / "prompt.txt",
            sandbox="read-only",
            transport_args=[],
            chatgpt=True,
            provider=None,
        )

    def test_ac24_contained_shell_command_sees_the_marker(self):
        from providers import opencode

        from tests.test_kilo_isolation import committed_project

        if problem := containment.sandbox_problem():
            self.skipTest(problem)
        root = committed_project(self)
        bundle = root.parent / "bin"
        bundle.mkdir()
        shutil.copy2(tests.TOOLS / "fake_opencode.py", bundle / "opencode")
        shutil.copy2(tests.TOOLS / "goal_fixtures.py", bundle / "goal_fixtures.py")
        (bundle / "opencode").chmod(0o755)
        options = {
            **self.options,
            "adapter": opencode,
            "workspace": root,
            "run_dir": root / ".autocode/runs/one",
            "report": root / "output.json",
            "schema": root / "schema.json",
            "prompt_file": root / "prompt.txt",
            "settings": None,
        }

        def assert_shell(shell, expected):
            result = subprocess.run(
                [shell, "-c", 'printf %s "${AUTOCODE_STAGE-unset}"'],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(expected, result.stdout)

        with mock.patch.dict(
            os.environ,
            {
                "PATH": os.pathsep.join((str(bundle), str(Path(sys.executable).parent), os.environ["PATH"])),
                "AUTOCODE_FIXTURE_QUALIFIED_OPENCODE": "1",
            },
        ):
            os.environ.pop("AUTOCODE_STAGE", None)
            with self.subTest(shell="stage launch"):
                _, _, overrides, _ = launch.prepare(**options)
                assert_shell(overrides["shell"], "1")
            with self.subTest(shell="plain containment"):
                boundary = containment.prepare(root, allow_write=True, environment={"PATH": "/usr/bin:/bin"})
                assert_shell(boundary["shell"], "unset")

    def test_real_native_launch_requests_boundary_and_preserves_model(self):
        _, _, _, worker = launch.prepare(**self.options)
        args, kwargs = self.adapter.launch.call_args
        self.assertEqual(("openai/gpt-6-sol", "high", False), args[4:7])
        self.assertEqual(self.policy, worker["tool_containment"])
        self.assertIn(str(self.options["run_dir"]), kwargs["containment"]["protected_paths"])
        self.assertNotIn(str(Path.home()), kwargs["containment"]["read_roots"])

    def test_command_preview_and_planning_report_recovery_do_not_create_a_shell_boundary(self):
        for changes in (
            {"enforce_tool_boundary": False},
            {"planning": True, "planning_report_recovery": True},
            {"planning": True, "enforce_tool_boundary": False},
        ):
            with self.subTest(changes=changes):
                launch.prepare(**{**self.options, **changes})
                self.assertNotIn("containment", self.adapter.launch.call_args.kwargs)
                self.assertNotIn("planning_shell", self.adapter.launch.call_args.kwargs)

    def test_local_requirements_repair_keeps_a_verified_boundary_with_every_tool_disabled(self):
        from providers.kilocode import KiloProvider

        run_dir = self.options["run_dir"]
        policy = {
            "backend": "seatbelt",
            "allow_write": False,
            "workspace": str(self.root),
            "tools": [],
            "private_reads": {
                "run_dir": str(run_dir),
                "denied": [str(self.root / ".autocode/runs")],
            },
        }
        for name in ("opencode", "kilo"):
            with self.subTest(tool=name):
                if name == "kilo":
                    adapter = object.__new__(KiloProvider)
                else:
                    adapter = SimpleNamespace(NAME="opencode", CONFIGURED=False, SUPPORTS_REPORT_RECOVERY=True)
                adapter.launch = mock.Mock(
                    return_value=([name, "run"], {"AUTOCODE_TOOL_CONTAINMENT": json.dumps(policy)}, {})
                )
                _, _, _, worker = launch.prepare(
                    **{
                        **self.options,
                        "adapter": adapter,
                        "role": "requirements_gather",
                        "route_role": "requirements",
                        "planning": True,
                        "planning_report_recovery": True,
                        "report_only": True,
                        "readonly_boundary": True,
                    }
                )
                request = adapter.launch.call_args.kwargs
                self.assertEqual(str(run_dir), request["containment"]["private_run"])
                self.assertEqual([], request["containment"]["tool_commands"])
                self.assertFalse(request["containment"]["verification_copy"])
                self.assertTrue(request["containment"]["disable_tools"])
                self.assertNotIn("planning_shell", request)
                self.assertTrue(request["report_recovery"])
                self.assertEqual(policy, worker["tool_containment"])
                self.assertIn("disabled", launch.stage_record(worker)["isolation"])

    def test_local_requirements_boundary_is_validated_before_launch_returns(self):
        with self.assertRaises(launch.util.Paused) as raised:
            launch.prepare(
                **{
                    **self.options,
                    "role": "requirements_gather",
                    "route_role": "requirements",
                    "planning": True,
                    "planning_report_recovery": True,
                    "readonly_boundary": True,
                }
            )
        self.assertEqual("PAUSED_TOOL_CONTAINMENT", raised.exception.status)
        self.assertIn("private-run read denial", str(raised.exception))

    def test_a_planner_gets_the_checkers_contained_shell_without_run_state(self):
        # Owner decision 2026-10-21: every Planner has a shell. On OpenCode it is the kernel-contained one the
        # read-only checkers use, and like native planning (#1250) it cannot read the run's private state.
        _, _, _, worker = launch.prepare(
            **{**self.options, "planning": True, "role": "planner", "route_role": "planner"}
        )
        request = self.adapter.launch.call_args.kwargs["containment"]
        self.assertEqual(str(self.options["run_dir"].resolve()), request["private_run"])
        self.assertIn(str(self.options["run_dir"]), request["protected_paths"])
        self.assertEqual([], request["tool_commands"])
        self.assertEqual(self.policy, worker["tool_containment"])
        self.assertTrue(self.adapter.launch.call_args.kwargs["planning"])

    def test_a_kilo_planner_gets_the_kilo_checkers_shell_on_each_platform(self):
        from providers.kilocode import KiloProvider

        kilo = object.__new__(KiloProvider)
        kilo.launch = mock.Mock(return_value=(["kilo", "run"], {}, {}))
        options = {**self.options, "adapter": kilo, "planning": True, "role": "planner", "route_role": "planner"}
        # macOS runs Kilo's checkers in Seatbelt too, with a Kilo release qualified there (#1766 superseded).
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform), mock.patch.object(launch.sys, "platform", platform):
                _, _, _, worker = launch.prepare(**options)
                request = kilo.launch.call_args.kwargs["containment"]
                self.assertEqual(str(self.options["run_dir"].resolve()), request["private_run"])
                self.assertTrue(worker["kilo_readonly_tools"])
        # Report recovery keeps every tool off, on either platform.
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform), mock.patch.object(launch.sys, "platform", platform):
                _, _, _, worker = launch.prepare(**{**options, "planning_report_recovery": True})
                self.assertNotIn("containment", kilo.launch.call_args.kwargs)
                self.assertIn("all tools disabled", launch.stage_record(worker)["isolation"])

    def test_a_kilo_builder_runs_in_the_kernel_shell_on_each_platform(self):
        # #3770: a Kilo Builder's shell wrote outside the workspace on macOS. A Builder runs in the kernel shell
        # wherever Kilo's checkers do, Seatbelt or bubblewrap.
        from providers.kilocode import KiloProvider

        kilo = object.__new__(KiloProvider)
        contained = {"AUTOCODE_TOOL_CONTAINMENT": json.dumps(self.policy)}
        kilo.launch = mock.Mock(return_value=(["kilo", "run"], contained, {}))
        options = {
            **self.options,
            "adapter": kilo,
            "allow_write": True,
            "role": "builder",
            "route_role": "builder",
            "sandbox": "workspace-write",
        }
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform), mock.patch.object(launch.sys, "platform", platform):
                _, _, _, worker = launch.prepare(**options)
                request = kilo.launch.call_args.kwargs["containment"]
                self.assertIn(str(self.options["run_dir"]), request["protected_paths"])
                self.assertNotIn("private_run", request, "a writer's shell is not the planning shell")
                # The stage record says so: a live Builder in Seatbelt was recorded without its boundary.
                record = launch.stage_record(worker)
                self.assertEqual("Kernel-constrained Kilo shell; other tools disabled", record["isolation"])
                self.assertEqual(self.policy, record["tool_containment"])

    def test_a_contained_shell_may_read_what_the_projects_links_lead_to(self):
        # Owner decision 2026-11-17: a Builder in Seatbelt could not load the project's own tests, whose code is a
        # tracked link out of the workspace. The link's target is a read root; writes stay inside the workspace.
        with tempfile.TemporaryDirectory() as directory:
            shared = Path(directory).resolve() / "discount.py"
            shared.write_text("RATE = 1\n")
            (self.root / "discount.py").symlink_to(shared)
            for writing in (False, True):
                with self.subTest(writing=writing):
                    launch.prepare(**{**self.options, "allow_write": writing})
                    request = self.adapter.launch.call_args.kwargs["containment"]
                    self.assertIn(str(shared), request["read_roots"])
                    self.assertNotIn("write_paths", request)

    def test_a_planning_handoff_stays_compact_under_containment(self):
        packet = {"stage": "draft_plan", "joint_planning": True, "task": "x"}
        for indent in (None, 2):
            with self.subTest(indent=indent):
                text = "Instructions\nCURRENT HANDOFF DATA\n" + json.dumps(packet, indent=indent)
                updated = launch.containment_prompt(text, {"tool_containment": self.policy})
                handoff = updated.split("\nCURRENT HANDOFF DATA\n", 1)[1]
                self.assertNotIn("\n", handoff)
                self.assertEqual({**packet, "tool_containment": self.policy}, json.loads(handoff))

    def test_execution_handoff_preserves_supplied_json_form_and_all_values(self):
        for stage in ("builder", "tester", "review_completion", "write_acceptance_tests"):
            packet = {
                "stage": stage,
                "goal_contract": {
                    "body": {
                        "acceptance_criteria": [
                            {"id": "AC1", "criterion": 'Preserve café, "quotes" and\nnewlines', "human_review": False}
                        ]
                    }
                },
                "checks": [{"exit_code": 0, "evidence_refs": ["check:1"]}],
                "permission_boundaries": ["No network"],
                "nested": {"rows": [{"id": n, "values": [True, None, "x"]} for n in range(20)]},
            }
            for indented in (False, True):
                with self.subTest(stage=stage, indented=indented):
                    original = json.dumps(packet, indent=2) if indented else json.dumps(packet, separators=(",", ":"))
                    text = "Original instructions\nCURRENT HANDOFF DATA\n" + original
                    actual = launch.containment_prompt(text, {"tool_containment": self.policy}, stage=stage)
                    handoff = actual.split("\nCURRENT HANDOFF DATA\n", 1)[1]
                    self.assertEqual(indented, "\n" in handoff)
                    expected = {**packet, "tool_containment": self.policy}
                    if stage == "tester":
                        expected["runner_regression_proof_current"] = False
                    self.assertEqual(expected, json.loads(handoff))
                    self.assertTrue(actual.startswith("Original instructions"))
                    self.assertEqual(text, launch.containment_prompt(text, {}))

    def test_a_writing_planner_never_gets_a_shell_boundary(self):
        launch.prepare(**{**self.options, "planning": True, "allow_write": True, "sandbox": "workspace-write"})
        self.assertNotIn("containment", self.adapter.launch.call_args.kwargs)

    def test_fresh_contained_session_does_not_change_the_event_protocol(self):
        _, _, _, worker = launch.prepare(**{**self.options, "session": "previous-session"})
        self.assertIsNone(self.adapter.launch.call_args.args[3])
        self.assertIsNone(worker["provider_session"])
        self.assertIn("fresh_session_reason", worker)
        _, _, _, simulated = launch.prepare(
            **{**self.options, "session": "previous-session", "enforce_tool_boundary": False}
        )
        self.assertEqual("previous-session", self.adapter.launch.call_args.args[3])
        self.assertEqual("previous-session", simulated["provider_session"])

    def test_configured_provider_does_not_inherit_an_unproven_kernel_claim(self):
        self.adapter.CONFIGURED = True
        self.adapter.launch.return_value = (["custom-provider"], {}, {})
        _, _, _, worker = launch.prepare(**self.options)
        self.assertNotIn("containment", self.adapter.launch.call_args.kwargs)
        self.assertNotIn("tool_containment", worker)

    def test_noncontained_and_writer_adapters_cannot_restore_ambient_copy_authority(self):
        ambient = {
            "AUTOCODE_VERIFICATION_COPY": "/old/stage/verification-copy.json",
            "AUTOCODE_VERIFICATION_COPY_SHA256": "old",
        }
        for configured, changes, settings in (
            (True, {}, None),
            (True, {"allow_write": True}, None),
            (False, {"planning": True, "planning_report_recovery": True}, None),  # report-only: no tools
            (False, {"enforce_tool_boundary": False}, None),
            (False, {"allow_write": True}, None),
            (False, {}, {"allow_uncontained_tools": True}),
        ):
            with (
                self.subTest(configured=configured, changes=changes, settings=settings),
                mock.patch.dict("os.environ", ambient),
            ):
                self.adapter.CONFIGURED = configured
                self.adapter.launch.return_value = (["fixture-provider"], dict(ambient), {})
                _, environment, _, worker = launch.prepare(**{**self.options, **changes}, settings=settings)
                supplied = self.adapter.launch.call_args.kwargs["env"]
                for name in ambient:
                    self.assertNotIn(name, supplied)
                    self.assertNotIn(name, environment)
                self.assertNotIn("verification_copy", worker)

    def test_native_contained_readonly_adapter_keeps_its_fresh_copy_authority(self):
        fresh = {
            "AUTOCODE_TOOL_CONTAINMENT": json.dumps(self.policy),
            "AUTOCODE_VERIFICATION_COPY": "/native/owned/verification-copy.json",
            "AUTOCODE_VERIFICATION_COPY_SHA256": "fresh",
        }
        self.adapter.launch.return_value = (["opencode", "run"], fresh, {})
        _, environment, _, _ = launch.prepare(**self.options)
        self.assertEqual(fresh["AUTOCODE_VERIFICATION_COPY"], environment["AUTOCODE_VERIFICATION_COPY"])
        self.assertEqual("fresh", environment["AUTOCODE_VERIFICATION_COPY_SHA256"])

    def test_failed_or_timed_out_conformance_pauses_before_launch(self):
        for error in (
            RuntimeError("native boundary unavailable"),
            ValueError("unsafe root"),
            subprocess.TimeoutExpired(["opencode", "debug"], 1),
        ):
            with self.subTest(error=type(error).__name__):
                self.adapter.launch.side_effect = error
                with self.assertRaises(util.Paused) as caught:
                    launch.prepare(**self.options)
                self.assertEqual("PAUSED_TOOL_CONTAINMENT", caught.exception.status)
                # Available at setup, failed at launch: the pause names the explicit way on (#413).
                self.assertIn("--allow-uncontained-tools", str(caught.exception))

    def test_saved_opt_out_launches_uncontained_and_says_so_on_the_stage_record(self):
        # #413: only the saved settings flag opts out; the declared tool commands are then never computed.
        commands = mock.Mock(return_value=["make test"])
        self.adapter.launch.return_value = (["opencode", "run"], {}, {})
        _, _, _, worker = launch.prepare(
            **self.options, tool_commands=commands, settings={"allow_uncontained_tools": True}
        )
        self.assertNotIn("containment", self.adapter.launch.call_args.kwargs)
        commands.assert_not_called()
        record = launch.stage_record(worker)
        self.assertIs(True, record["uncontained_tools"])
        self.assertIsNone(record["tool_containment"])
        self.assertEqual(
            "OpenCode tool permissions and workspace snapshot checks; no OS sandbox; "
            "kernel containment waived by --allow-uncontained-tools",
            record["isolation"],
        )
        _, _, _, planner = launch.prepare(
            **{**self.options, "planning": True}, settings={"allow_uncontained_tools": True}
        )
        # A planner's shell follows the same opt-out: OpenCode's own permissions, said on its stage record.
        self.assertNotIn("containment", self.adapter.launch.call_args.kwargs)
        self.assertIs(True, self.adapter.launch.call_args.kwargs["planning_shell"])
        self.assertIs(True, launch.stage_record(planner)["uncontained_tools"])

    def test_without_the_saved_opt_out_the_stage_stays_contained(self):
        for settings in (None, {}, {"allow_uncontained_tools": "true"}, {"allow_uncontained_tools": 1}):
            with self.subTest(settings=settings):
                _, _, _, worker = launch.prepare(**self.options, settings=settings, tool_commands=lambda: ["make test"])
                self.assertEqual(["make test"], self.adapter.launch.call_args.kwargs["containment"]["tool_commands"])
                record = launch.stage_record(worker)
                self.assertNotIn("uncontained_tools", record)
                self.assertEqual(self.policy, record["tool_containment"])
                self.assertEqual("Kernel-constrained native shell; other tools disabled", record["isolation"])

    def test_handoff_changes_only_the_capture_example_not_old_evidence(self):
        data = {"workspace": str(self.root), "old_receipt": ".autocode/evidence/accepted.json"}
        text = "Example --output .autocode/evidence/<unique-name>.json\nCURRENT HANDOFF DATA\n" + json.dumps(data)
        updated = launch.containment_prompt(text, {"tool_containment": self.policy})
        instructions, marker, handoff = updated.partition("\nCURRENT HANDOFF DATA\n")
        self.assertEqual("\nCURRENT HANDOFF DATA\n", marker)
        parsed = json.loads(handoff)
        self.assertEqual(data["old_receipt"], parsed["old_receipt"])
        self.assertEqual(self.policy, parsed["tool_containment"])
        # A4 (#2113): the exact per-launch scratch path stays in the handoff only; the
        # capture example names the handoff field as a token so instructions stay stable.
        self.assertNotIn(self.policy["scratch"], instructions)
        self.assertIn("--output <tool_containment.scratch>/evidence-<unique-name>.json", instructions)
        self.assertNotIn("--output .autocode/evidence/<unique-name>.json", instructions)

    def test_every_capture_example_names_the_one_location_a_contained_stage_can_write(self):
        # Live self-build 2026-10-06: a contained Validator's prompt named the run directory (COMMON) and the
        # scratch (provider contract) for the same receipts; the sandbox lets it write only the scratch.
        # A4 (#2113): both examples now name the handoff field as a token — the one location is still
        # the only one named, and the exact per-launch path is never in the instruction bytes.
        import autocode_check_replay as check_replay
        import autocode_support as support
        from providers import opencode

        prompt = opencode.prompt_for_schema(
            support.COMMON
            + check_replay.VALIDATOR_NOTE
            + "\nCURRENT HANDOFF DATA\n"
            + json.dumps({"workspace": str(self.root)}),
            {},
            self.root / "events.jsonl",
        )
        updated = launch.containment_prompt(prompt, {"tool_containment": self.policy})
        instructions = updated.split("\nCURRENT HANDOFF DATA\n")[0]
        token = "--output <tool_containment.scratch>/evidence-<unique-name>.json"
        self.assertEqual(2, instructions.count(token))
        self.assertEqual(2, instructions.count("<unique-name>.json"))
        self.assertNotIn(self.policy["scratch"], instructions)
        self.assertIn("replaces any other evidence or scratch directory named above", instructions)

    def test_two_launch_scratch_paths_render_identical_instruction_text(self):
        import autocode_check_replay as check_replay
        import autocode_support as support
        from providers import opencode

        prompt = opencode.prompt_for_schema(
            support.COMMON
            + check_replay.VALIDATOR_NOTE
            + "\nCURRENT HANDOFF DATA\n"
            + json.dumps({"workspace": str(self.root)}),
            {},
            self.root / "events.jsonl",
        )
        rendered = []
        for hexa in ("a" * 32, "b" * 32):
            scratch = str(self.root / ".autocode" / ("tool-containment-" + hexa) / "scratch")
            policy = {"version": 1, "workspace": str(self.root), "scratch": scratch}
            updated = launch.containment_prompt(prompt, {"tool_containment": policy})
            instructions, _, handoff = updated.partition("\nCURRENT HANDOFF DATA\n")
            rendered.append(instructions)
            self.assertEqual(scratch, json.loads(handoff)["tool_containment"]["scratch"])
        self.assertEqual(rendered[0], rendered[1])
        self.assertNotIn("tool-containment-", rendered[0])

    def test_changed_policy_is_a_prelaunch_hold_not_report_repair(self):
        with mock.patch.object(containment, "verify", side_effect=RuntimeError("changed policy")):
            with self.assertRaises(util.Paused) as caught:
                launch.verify_containment({"tool_containment": self.policy})
        self.assertEqual("PAUSED_TOOL_CONTAINMENT", caught.exception.status)
        launch.verify_containment({})

    def test_uncontained_prompt_ignores_handoff_and_environment_boundary_claims(self):
        text = "Instructions\nCURRENT HANDOFF DATA\n" + json.dumps(
            {"stage": "tester", "tool_containment": self.policy, "regression_proof": {"verdict": "PASS"}}
        )
        with mock.patch.dict("os.environ", {"AUTOCODE_TOOL_CONTAINMENT": json.dumps(self.policy)}):
            self.assertEqual(text, launch.containment_prompt(text, {}, stage="tester", regression_proof_current=True))

    def test_only_native_isolated_planning_asks_its_shell_to_deny_private_run_state(self):
        # #1250: the native planning shell must not read the run store; other launches are unchanged.
        import autocode_native_role_isolation as native_isolation
        from providers.kilocode import KiloProvider

        descriptor = {"manifest": "/controlled/native-manifest.json", "manifest_sha256": "a" * 64}
        owners = {}
        for name, kind in (
            ("native", native_isolation.NativeRoleIsolation),
            ("kilo", native_isolation.KiloRoleIsolation),
        ):
            owners[name] = object.__new__(kind)
            owners[name].containment_request = lambda **kwargs: {}
            owners[name]._descriptor = descriptor  # Controlled loader result; no native authority.
        # A Kilo owner launches only through the configured Kilo facade.
        kilo = object.__new__(KiloProvider)
        kilo.launch = self.adapter.launch
        located = {"AUTOCODE_NATIVE_ROLE_ISOLATION": json.dumps(descriptor)}
        located["AUTOCODE_TOOL_CONTAINMENT"] = json.dumps({**self.policy, "native_role_isolation": descriptor})
        run_dir = str(self.options["run_dir"].resolve())
        for changes, owner, expected in (
            ({"planning": True}, "native", run_dir),
            ({}, "native", None),
            ({"allow_write": True, "sandbox": "workspace-write"}, "native", None),
            ({}, None, None),
            # Kilo isolation is not a NativeRoleIsolation owner: no private_run, so its planning
            # shell gets the same profile bytes and bwrap arguments as before.
            ({"planning": True, "adapter": kilo}, "kilo", None),
        ):
            with self.subTest(changes=changes, owner=owner):
                self.adapter.launch.return_value = (["opencode", "run"], dict(located if owner else {}), {})
                if not owner:
                    self.adapter.launch.return_value[1]["AUTOCODE_TOOL_CONTAINMENT"] = json.dumps(self.policy)
                launch.prepare(
                    **{**self.options, **changes}, **({"native_role_isolation": owners[owner]} if owner else {})
                )
                request = self.adapter.launch.call_args.kwargs["containment"]
                self.assertEqual(expected, request.get("private_run"))
                self.assertIn(run_dir, request["protected_paths"])

    def test_denied_planning_shell_is_told_its_handoff_replaces_private_run_state(self):
        text = "Instructions\nCURRENT HANDOFF DATA\n" + json.dumps({"stage": "plan"})
        reads = {"run_dir": "/w/.autocode/runs/one", "denied": ["/w/.autocode/runs"], "readable": ["/p"]}
        self.assertNotIn("PRIVATE RUN STATE", launch.containment_prompt(text, {"tool_containment": self.policy}))
        updated = launch.containment_prompt(text, {"tool_containment": {**self.policy, "private_reads": reads}})
        instructions, handoff = updated.split("\nCURRENT HANDOFF DATA\n")
        self.assertIn("PRIVATE RUN STATE", instructions)
        self.assertIn("not a blocker", instructions)
        # It names the other private stores a planning shell cannot read either (#1250).
        for area in (
            "parallel Builder workspaces",
            "task worktrees",
            "pull request reviews",
            "arena attempts",
            "conversation handoffs and start records",
            "bug investigation workspaces",
        ):
            self.assertIn(area, instructions)
        # It supersedes the planning prompt's own instruction to read state_file.
        superseded = "state_file is context to read"
        self.assertIn(superseded, launch.prompts.get("fragments/autoplanner/evidence-facts.md"))
        self.assertIn(f'It overrides any instruction above to read state_file, such as "{superseded}"', instructions)
        self.assertEqual(reads, json.loads(handoff)["tool_containment"]["private_reads"])

    def test_tester_note_uses_caller_stage_not_route_or_handoff_claims(self):
        text = "Instructions\nCURRENT HANDOFF DATA\n" + json.dumps({"stage": "tester"})
        worker = {"role": "tester", "tool_containment": self.policy}
        self.assertNotIn("CONTAINED TESTER", launch.containment_prompt(text, worker, stage="builder"))
        worker["role"] = "planner"
        updated = launch.containment_prompt(text, worker, stage="tester")
        self.assertIn("CONTAINED TESTER", updated)
        self.assertIn("private Unix sockets under the supplied TMPDIR", updated)
        self.assertIn("No current runner-authenticated regression PASS", updated)


class TesterProofRequest(unittest.TestCase):
    """Generate actual stage requests with runner proof; never start a model."""

    def setUp(self):
        import autocode as runner

        from tests.test_test_root import ARCHITECTURE, component_files, state
        from tests.test_verify import Project, isolated_python

        self.runner = runner
        self.project = Project(ARCHITECTURE)
        self.addCleanup(self.project.close)
        self.project.write(component_files())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run = Path(directory.name).resolve()
        self.state = state(self.project, python=isolated_python(self))
        self.state.update(
            version=2,
            workspace=str(self.project.root),
            task="Validate component behavior",
            next_stage="tester",
            sessions={},
        )
        self.state["goal_contract"].update(revision=1, hash="fixture")
        self.state["settings"].update(
            engine="codex",
            roles={
                "tester": {"engine": "opencode", "model": "reviewer/model"},
                "planner": {"engine": "opencode", "model": "reviewer/model"},
            },
        )
        self.policy = {
            "version": 1,
            "workspace": str(self.project.root),
            "scratch": str(self.project.root / ".autocode" / ("tool-containment-" + "a" * 32) / "scratch"),
        }

    def request(
        self,
        *,
        contained=True,
        role="tester",
        alter_handoff=None,
        configured=False,
        dry_run=False,
        report_only=False,
        stage="tester",
    ):
        import autocode_stage_context as context

        runner = self.runner
        self.state["next_stage"] = stage
        planning = runner.planning.is_planning(self.state, stage)
        context_packet = runner.planning.context if planning else context.context_packet
        prompt, _ = context_packet(self.state, stage, self.run / "state.json")
        if alter_handoff:
            instruction, marker, raw = prompt.rpartition("\nCURRENT HANDOFF DATA\n")
            data = json.loads(raw)
            alter_handoff(data)
            prompt = instruction + marker + json.dumps(data)
        boundary = contained and not (configured or dry_run or report_only or planning)
        environment = {"AUTOCODE_TOOL_CONTAINMENT": json.dumps(self.policy)} if boundary else {}
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(runner.opencode, "CONFIGURED", configured, create=True))
            stack.enter_context(mock.patch.object(runner.opencode, "NAME", "fixture-provider", create=True))
            stack.enter_context(
                mock.patch.object(runner.opencode, "launch", return_value=(["fixture-provider"], environment, {}))
            )
            stack.enter_context(mock.patch.object(runner.processes, "preflight"))
            stack.enter_context(mock.patch.object(runner.task_preflight, "guard"))
            stack.enter_context(mock.patch.object(runner.readonly_events, "prepare_opencode_snapshots"))
            stack.enter_context(mock.patch.object(launch, "verify_containment"))
            transform = stack.enter_context(
                mock.patch.object(launch, "containment_prompt", wraps=launch.containment_prompt)
            )
            admission = stack.enter_context(
                mock.patch.object(
                    runner.supervision, "launch", side_effect=RuntimeError("request captured before provider")
                )
            )
            complete = stack.enter_context(
                mock.patch.object(runner.regression, "complete", wraps=runner.regression.complete)
            )

            def run():
                return runner.run_role(
                    role=role,
                    prompt=prompt,
                    sandbox="read-only",
                    workspace=self.project.root,
                    run_dir=self.run,
                    state=self.state,
                    schema=runner.SCHEMA_DIR / "v2/sol-report.schema.json",
                    model="reviewer/model",
                    allow_write=False,
                    dry_run=dry_run,
                    report_only=report_only,
                )

            if dry_run:
                _, record = run()
                sent = Path(record["prompt"]).read_text()
                admission.assert_not_called()
            else:
                with self.assertRaisesRegex(RuntimeError, "request captured before provider"):
                    run()
                sent = Path(admission.call_args.kwargs["stdin"].name).read_text()
            self.state.pop("active_stage", None)
            self.state["iteration"] += 1
            if boundary and stage == "tester":
                complete.assert_called_once()
            else:
                complete.assert_not_called()
            if not boundary:
                self.assertEqual(transform.call_args.args[0], sent)
        instruction, _, handoff = sent.rpartition("\nCURRENT HANDOFF DATA\n")
        if boundary:
            self.assertNotIn("\n", handoff, "Containment must not expand the compact stage request")
        return instruction, json.loads(handoff)

    def test_current_runner_proof_is_cited_not_claimed_as_tester_execution(self):
        import autocode_regression as regression

        regression.before_review(self.state, "tester", self.project.root, self.run)
        self.assertEqual("PASS", self.state["regression_proof"]["verdict"])
        original = deepcopy(regression.handoff(self.state))
        instruction, handoff = self.request(role="planner")
        self.assertIs(True, handoff["runner_regression_proof_current"])
        self.assertEqual(original, handoff["regression_proof"])
        self.assertIn("The runner authenticated the current regression PASS", instruction)
        self.assertIn("never as your own execution", instruction)
        self.assertIn("not just health or static behavior", instruction)
        self.assertIn("Still execute permitted independent non-network checks", instruction)
        self.assertIn("using capture_command and the check schema", instruction)
        self.assertIn("clean replay has no runner artifacts", instruction)
        self.assertEqual(self.policy, handoff["tool_containment"])

    def test_unusable_proof_never_authorizes_http_pass(self):
        import autocode_regression as regression

        regression.before_review(self.state, "tester", self.project.root, self.run)
        original = deepcopy(self.state["regression_proof"])
        path = Path(original["path"])
        receipt = path.read_bytes()
        row = next(iter(json.loads(receipt)["checks"].values()))
        output = Path(row["output"])
        output_bytes = output.read_bytes()
        for reason in ("missing", "stale", "failed", "incomplete", "missing artifact", "changed check output"):
            with self.subTest(reason=reason):
                self.state["regression_proof"] = deepcopy(original)
                path.write_bytes(receipt)
                output.write_bytes(output_bytes)
                if reason == "missing":
                    self.state.pop("regression_proof")
                elif reason == "stale":
                    self.state["regression_proof"]["source_revision"] = "old-source"
                elif reason == "failed":
                    self.state["regression_proof"]["verdict"] = "FAIL"
                elif reason == "incomplete":
                    result = json.loads(receipt)
                    result["checks"] = {}
                    util.atomic_json(path, result)
                    self.state["regression_proof"]["receipt_sha256"] = util.file_hash(path)
                elif reason == "missing artifact":
                    path.unlink()
                else:
                    output.write_text("model-declared PASS, not executed output\n")
                instruction, handoff = self.request()
                self.assertIs(False, handoff["runner_regression_proof_current"])
                self.assertIn("Do not infer regression PASS", instruction)
                self.assertIn("missing, stale, incomplete, failed, skipped or zero-test evidence cannot", instruction)

    def test_valid_state_does_not_authenticate_a_different_presented_proof(self):
        import autocode_regression as regression

        regression.before_review(self.state, "tester", self.project.root, self.run)
        original = deepcopy(regression.handoff(self.state))
        revision = regression.source_scope.snapshot(self.project.root, self.state)["revision"]
        mutations = {
            "missing": lambda data: data.pop("regression_proof"),
            "stale source": lambda data: data["regression_proof"].update(source_revision="old-source"),
            "fabricated cases": lambda data: data["regression_proof"].update(case_tests={"C1": ["made.up.test"]}),
            "fabricated checks": lambda data: data["regression_proof"].update(checks={"made-up": {"exit_code": 0}}),
            "fabricated path": lambda data: data["regression_proof"].update(path="/made-up/PASS.json"),
            "changed JSON type": lambda data: data["regression_proof"]["checks"]["regression_on_candidate"].update(
                exit_code=False
            ),
        }
        for reason, mutate in mutations.items():
            with self.subTest(reason=reason):
                self.assertTrue(regression.complete(self.state, revision))
                if reason == "changed JSON type":
                    self.assertIs(int, type(original["checks"]["regression_on_candidate"]["exit_code"]))
                    self.assertEqual(0, original["checks"]["regression_on_candidate"]["exit_code"])
                instruction, handoff = self.request(alter_handoff=mutate)
                self.assertIs(False, handoff["runner_regression_proof_current"])
                self.assertNotIn("The runner authenticated the current regression PASS", instruction)
                self.assertIn("Do not infer regression PASS", instruction)
                self.assertEqual(original, regression.handoff(self.state))
                self.assertNotEqual(
                    json.dumps(original, sort_keys=True), json.dumps(handoff.get("regression_proof"), sort_keys=True)
                )

    def test_uncontained_configured_preview_and_report_only_requests_are_unchanged(self):
        import autocode_regression as regression

        regression.before_review(self.state, "tester", self.project.root, self.run)
        for options in ({"contained": False}, {"configured": True}, {"dry_run": True}, {"report_only": True}):
            with self.subTest(options=options):
                instruction, handoff = self.request(**options)
                self.assertNotIn("CONTAINED TESTER", instruction)
                self.assertNotIn("runner_regression_proof_current", handoff)

    def test_planning_and_checkpoint_requests_do_not_gain_sol_authority(self):
        import autocode_regression as regression

        regression.before_review(self.state, "tester", self.project.root, self.run)
        self.state["settings"]["joint_planning"] = True
        instruction, handoff = self.request(stage="draft_plan", role="planner")
        self.assertNotIn("CONTAINED TESTER", instruction)
        self.assertNotIn("runner_regression_proof_current", handoff)
        self.state["settings"]["joint_planning"] = False
        instruction, handoff = self.request(stage="review_checkpoint", role="planner")
        self.assertEqual(self.policy, handoff["tool_containment"])
        self.assertNotIn("CONTAINED TESTER", instruction)
        self.assertNotIn("runner_regression_proof_current", handoff)

    def test_real_skipped_or_zero_test_runs_do_not_supply_current_pass(self):
        import autocode_regression as regression

        from tests.test_test_root import NEW_TEST, component_files

        for reason in ("skipped", "zero tests"):
            with self.subTest(reason=reason):
                self.project.write(component_files())
                self.state["settings"]["regression"].pop("test_command", None)
                if reason == "skipped":
                    self.project.write(
                        {
                            "components/gateway/tests/test_gateway.py": NEW_TEST.replace(
                                "    def test_c1_", '    @unittest.skip("network unavailable")\n    def test_c1_'
                            )
                        }
                    )
                else:
                    self.project.write({"components/gateway/checks/__init__.py": ""})
                    python = self.state["settings"]["regression"]["python"]
                    self.state["settings"]["regression"]["test_command"] = (
                        shlex.quote(python) + " -m unittest discover -v -s components/gateway/checks"
                    )
                regression.before_review(self.state, "tester", self.project.root, self.run)
                self.assertNotEqual("PASS", self.state["regression_proof"]["verdict"])
                checks = util.read(self.state["regression_proof"]["path"])["checks"]
                self.assertTrue(
                    any(
                        row.get("results", {}).get("skipped")
                        if reason == "skipped"
                        else row.get("results", {}).get("total") == 0
                        for row in checks.values()
                    )
                )
                instruction, handoff = self.request()
                self.assertIs(False, handoff["runner_regression_proof_current"])
                self.assertIn("Do not infer regression PASS", instruction)


if __name__ == "__main__":
    unittest.main()
