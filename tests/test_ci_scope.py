"""CI admission selects affected jobs and fails closed on unreadable event refs."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

import ci_scope

ROOT = Path(__file__).resolve().parents[1]


class ScopeTests(unittest.TestCase):
    def enabled(self, *paths):
        return {job for job, enabled in ci_scope.select(list(paths)).items() if enabled}

    def test_shell_runtime_changes_keep_both_native_kernel_jobs(self):
        for path in ("tools/autocode_tool_shell.py", "tests/test_tool_shell.py"):
            with self.subTest(path=path):
                self.assertTrue({"suite", "macos", "linux"} <= self.enabled(path))

    def test_prompt_fix_uses_python_and_installed_resources_without_unrelated_heavy_jobs(self):
        self.assertEqual(
            {"suite", "wheel", "docs"},
            self.enabled(
                "tools/prompts/fragments/milestones/policy.md",
                "tests/test_milestone_policy.py",
                "tests/prompt_rendering_fixtures.json",
                "CHANGELOG.md",
            ),
        )

    def test_docs_only_never_dispatches_provider_or_native_jobs(self):
        self.assertEqual({"docs"}, self.enabled("docs/testing.md"))
        self.assertTrue({"docs", "suite", "scenarios"} <= self.enabled("docs/schemas/status-view.schema.json"))

    def test_visual_changes_keep_their_real_browser_job(self):
        self.assertTrue({"suite", "visual", "wheel"} <= self.enabled("tools/autocode_visual_browser.cjs"))

    def test_the_retired_dashboard_job_is_gone(self):
        self.assertNotIn("dashboard", ci_scope.JOBS)
        self.assertEqual({"suite"}, self.enabled("tests/test_autocode_stop.py"))

    def test_process_provider_and_boundary_changes_keep_native_refusal_consumers(self):
        for path in (
            "tools/autocode_process.py",
            "tools/autocode_session_boundary.py",
            "tools/autocode_supervision_keeper.py",
            "tools/autocode_provider_launch.py",
            "tools/autocode_python_entrypoints.py",
            "tools/providers/command.py",
        ):
            with self.subTest(path=path):
                self.assertTrue({"suite", "scenarios", "macos", "linux", "windows", "wheel"} <= self.enabled(path))

    def test_native_check_changes_keep_the_macos_job_that_runs_their_seatbelt_tests(self):
        for path, linux in (
            # The contained OpenCode flow loads these runtime modules, so linux runs too (#709).
            ("tools/autocode_native_check_execution.py", True),
            ("tools/autocode_native_check_runtime.py", True),
            ("tools/autocode_native_launch.py", True),
            ("tools/autocode_verification_copy.py", True),
            ("tools/autocode_visual_protection.py", True),
            # Kilo's client profile: its kernel test (ClientPolicyKernelTests) runs on Seatbelt only.
            ("tools/autocode_kilo_isolation.py", True),
            # It does not load these test modules.
            ("tests/test_native_check_execution.py", False),
            ("tests/test_native_initial_callers.py", False),
            ("tests/test_kilo_isolation.py", False),
        ):
            with self.subTest(path=path):
                enabled = self.enabled(path)
                self.assertTrue({"suite", "macos"} <= enabled)
                self.assertNotIn("windows", enabled)
                self.assertEqual(linux, "linux" in enabled)

    def test_contained_fake_cli_changes_keep_the_linux_job_that_runs_that_flow_without_skips(self):
        for path in (
            "tools/fake_opencode.py",
            "tests/opencode_fixture_cli.py",
            "tests/test_contained_fake_cli.py",
            "tests/test_containment_policy_cli.py",
            # Files the flow loads that no prefix named: the status view it reads, the setup
            # decision to contain, the delegate the fake runs and the CLI flow harness (#709).
            "tools/autocode_run_view.py",
            "tools/autocode_containment_policy.py",
            "tools/fake_codex.py",
            "tests/test_subprocess.py",
            # Workers the runtime starts only by file name, never by an import.
            "tools/autocode_builder_worker.py",
            "tools/autocode_verification_prepare_worker.py",
            # A new module in scenarios/, first on the tests' sys.path, would shadow the one the flow imports.
            "scenarios/autocode_tool_containment.py",
            # Schemas each stage's report is checked against.
            "tools/autocode-schemas/v2/terra-report.schema.json",
            "tools/autocode-schemas/sol-report.schema.json",
        ):
            with self.subTest(path=path):
                enabled = self.enabled(path)
                self.assertTrue({"suite", "linux"} <= enabled)
                self.assertFalse({"macos", "windows"} & enabled)

    def test_evidence_and_planning_policy_select_their_black_box_scenarios(self):
        for path in (
            "tools/autocode_report_identity.py",
            "tools/autocode_planning_advice.py",
            "tools/autocode_stuck_job.py",
            "tools/autocode_regression.py",
            "tools/autocode_verify.py",
        ):
            with self.subTest(path=path):
                self.assertIn("scenarios", self.enabled(path))

    def test_a_tools_fixture_a_scenario_copies_turns_the_scenario_harness_on(self):
        # scenarios/test_contained_opencode.py copies and runs the fake OpenCode client; no import names it (#709).
        self.assertEqual({"suite", "scenarios", "linux", "wheel"}, self.enabled("tools/fake_opencode.py"))
        # A tools/ fixture no scenario copies leaves the scenario harness off.
        self.assertNotIn("scenarios", self.enabled("tools/fake_codex.py"))

    def test_files_the_contained_flow_never_reads_leave_the_linux_job_off(self):
        # Runtime modules the flow neither imports nor starts by name,
        # the scenario runner, a fixture and a prompt.
        for path in (
            "tools/autocode_doctor.py",
            "tools/inprocess_cli.py",
            "scenarios/run.py",
            "tools/fixtures/fake_docker.py",
            "tools/prompts/fragments/milestones/policy.md",
        ):
            with self.subTest(path=path):
                self.assertNotIn("linux", self.enabled(path))

    def test_the_contained_flow_data_is_a_directory_a_flow_module_reads_by_name(self):
        # Renaming the schema directory fails here instead of quietly dropping the trigger.
        sources = [(ROOT / path).read_text() for path in ci_scope.contained_flow_files() if (ROOT / path).is_file()]
        for directory in ci_scope.CONTAINED_FLOW_DATA:
            with self.subTest(directory=directory):
                self.assertTrue(list((ROOT / directory).glob("*.json")))
                self.assertTrue(any(f'"{Path(directory).name}"' in source for source in sources))

    def test_the_contained_flow_trigger_starts_from_the_module_the_linux_job_runs(self):
        workflow = (ROOT / ".github/workflows/tests.yml").read_text()
        job = workflow.split("\n  linux-tool-containment:\n", 1)[1].split("\n  windows-fast-suite:\n", 1)[0]
        module = ci_scope.CONTAINED_FLOW.removesuffix(".py").replace("/", ".")
        self.assertIn(f'"{module}.ContainedFakeOpenCodeFlow"', job)

    def test_container_changes_keep_real_teardown_job(self):
        self.assertIn("containers", self.enabled("tests/test_local_compose_scenario.py"))
        self.assertIn("containers", self.enabled("tools/autocode_compose_file.py"))
        self.assertIn("containers", self.enabled("scenarios/harness/component_services.py"))
        self.assertEqual({"containers"}, self.enabled(".github/workflows/local-compose.yml"))

    def test_suite_machinery_exercises_selection_without_unrelated_platform_jobs(self):
        self.assertEqual({"suite", "scenarios", "wheel"}, self.enabled("tools/ci_scope.py"))

    def test_workflow_edit_exercises_its_job_wiring_and_master_always_keeps_every_job(self):
        self.assertEqual(set(ci_scope.JOBS), self.enabled(".github/workflows/tests.yml"))
        for paths in ([], ["docs/testing.md"], ["tools/prompts/fragments/milestones/policy.md"]):
            with self.subTest(paths=paths):
                self.assertTrue(all(ci_scope.select(paths, full=True).values()))

    def test_unknown_input_retains_the_python_gate(self):
        self.assertIn("suite", self.enabled("new-runtime-input.json"))

    def test_full_output_is_explicit_and_preserves_existing_outputs(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()) as printed:
            output = Path(directory) / "outputs"
            output.write_text("existing=value\n")
            self.assertEqual(0, ci_scope.main(["--full", "--github-output", str(output)]))
            self.assertTrue(all(json.loads(printed.getvalue()).values()))
            self.assertEqual(
                ["existing=value", *(f"{job}=true" for job in ci_scope.JOBS)], output.read_text().splitlines()
            )

    def test_missing_or_invalid_refs_fail_instead_of_skipping_checks(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            ci_scope.main([])
        self.assertEqual(2, error.exception.code)
        with self.assertRaises(ValueError):
            ci_scope.changed_paths("master", "a" * 40)

    def test_event_diff_includes_both_sides_of_a_rename_and_excludes_unrelated_base_work(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):

            def git(*args):
                return subprocess.check_output(["git", *args], text=True).strip()

            git("init", "-q")
            git("config", "user.name", "CI fixture")
            git("config", "user.email", "ci@example.invalid")
            Path("tools").mkdir()
            Path("tools/autocode_local_compose.py").write_text("original\n")
            git("add", ".")
            git("commit", "-qm", "base")
            common = git("rev-parse", "HEAD")
            git("checkout", "-qb", "pr")
            git("mv", "tools/autocode_local_compose.py", "docs.md")
            git("commit", "-qm", "rename")
            head = git("rev-parse", "HEAD")
            git("checkout", "-qb", "base-moved", common)
            Path("unrelated.py").write_text("base only\n")
            git("add", ".")
            git("commit", "-qm", "base only")
            base = git("rev-parse", "HEAD")
            paths = ci_scope.changed_paths(base, head)
            self.assertEqual({"tools/autocode_local_compose.py", "docs.md"}, set(paths))
            self.assertTrue(ci_scope.select(paths)["containers"])


class ContainedFlowFilesTests(unittest.TestCase):
    """The linux job's trigger follows what the contained flow loads, so it stays right as imports change."""

    FILES = {
        "tests/__init__.py": "",
        "tests/test_contained_fake_cli.py": "import autocode_tool_containment\nfrom . import harness\n",
        # A function-level import, the CLI and its fake started or copied by file name, and a
        # scenarios/ helper imported by its top-level name (tests/__init__.py puts scenarios/ on sys.path).
        "tests/harness.py": (
            'CLI = TOOLS / "cli.py"\nFAKE = "fake_client.py"\nfrom phases import guard\n'
            "def later():\n    from tests import lazy\n"
        ),
        "tests/lazy.py": "",
        "tests/unrelated_helper.py": "",
        "scenarios/phases.py": "",
        "scenarios/unrelated_phase.py": "",
        "tools/autocode_tool_containment.py": "",
        # A worker the runtime starts beside itself, a package import and an import whose file is gone.
        "tools/cli.py": 'from units import stage\nimport removed_module\nWORKER = HERE.with_name("worker.py")\n',
        "tools/units/__init__.py": "",
        "tools/units/stage.py": 'from . import common\nimport providers.client\nHELPER = HERE / "helper.py"\n',
        "tools/units/common.py": "",
        "tools/units/helper.py": "",
        "tools/providers/__init__.py": "",
        "tools/providers/client.py": "",
        "tools/worker.py": "import broken\n",
        # Unparsable: still a dependency, but its imports cannot be read.
        "tools/broken.py": "def (:\nimport never_followed\n",
        "tools/never_followed.py": "",
        "tools/fake_client.py": "",
        # Loads the flow's modules but is not loaded by it.
        "tools/unrelated.py": "import cli\nimport autocode_tool_containment\n",
    }
    UNLOADED = {
        "tests/unrelated_helper.py",
        "scenarios/unrelated_phase.py",
        "tools/never_followed.py",
        "tools/unrelated.py",
    }

    def tree(self, directory):
        root = Path(directory)
        for path, text in self.FILES.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        return root

    def test_follows_imports_and_named_scripts_and_leaves_out_what_the_flow_never_loads(self):
        with tempfile.TemporaryDirectory() as directory:
            files = ci_scope.contained_flow_files(self.tree(directory))
        self.assertEqual(set(), set(self.FILES) - self.UNLOADED - files)
        self.assertEqual(set(), self.UNLOADED & files)
        # Deleting a module the flow still imports, or adding one that would shadow it, selects the job too.
        self.assertIn("tools/removed_module.py", files)
        self.assertTrue(all(path.endswith(".py") for path in files))

    def test_a_renamed_flow_module_fails_selection_instead_of_skipping_the_job(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.tree(directory)
            (root / ci_scope.CONTAINED_FLOW).unlink()
            with self.assertRaises(FileNotFoundError):
                ci_scope.contained_flow_files(root)


class WorkflowGateTests(unittest.TestCase):
    def script(self):
        workflow = (ROOT / ".github/workflows/tests.yml").read_text()
        gate = workflow.split("\n  ci-required:\n", 1)[1]
        return textwrap.dedent(gate.split("python3 - <<'PYTHON'\n", 1)[1].split("\n          PYTHON", 1)[0])

    def results(self, enabled):
        flags = {flag: str(flag in enabled).lower() for flag in ci_scope.JOBS}
        jobs = {
            "suite": bool(enabled & {"suite", "scenarios"}),
            "scenario-harness": "scenarios" in enabled,
            "macos-tool-containment": "macos" in enabled,
            "linux-tool-containment": "linux" in enabled,
            "windows-fast-suite": "windows" in enabled,
            "wheel-smoke": "wheel" in enabled,
            "visual-comparison": "visual" in enabled,
            "lint": True,
        }
        return {
            "scope": {"result": "success", "outputs": flags},
            **{job: {"result": "success" if required else "skipped"} for job, required in jobs.items()},
        }

    def run_gate(self, results):
        with patch.dict(os.environ, {"NEEDS": json.dumps(results)}), contextlib.redirect_stdout(io.StringIO()):
            exec(compile(self.script(), "ci-required", "exec"), {"__name__": "__main__"})

    def test_actual_required_gate_accepts_full_success_and_only_expected_skips(self):
        self.run_gate(self.results(set(ci_scope.JOBS)))
        self.run_gate(self.results({"suite", "wheel"}))
        self.run_gate(self.results({"docs"}))

    def test_selected_jobs_cannot_pass_by_failing_cancelling_or_skipping(self):
        for outcome in ("failure", "cancelled", "skipped"):
            with self.subTest(outcome=outcome):
                results = self.results({"suite", "linux"})
                results["linux-tool-containment"]["result"] = outcome
                with self.assertRaises(SystemExit):
                    self.run_gate(results)

    def test_scenario_gate_is_required_independently_of_unit_success(self):
        for outcome in ("failure", "cancelled", "skipped"):
            with self.subTest(outcome=outcome):
                results = self.results({"suite", "scenarios"})
                results["scenario-harness"]["result"] = outcome
                with self.assertRaises(SystemExit):
                    self.run_gate(results)
        results = self.results({"suite"})
        results["scenario-harness"]["result"] = "success"
        with self.assertRaises(SystemExit):
            self.run_gate(results)

    def test_every_job_that_fetches_the_java_toolchain_restores_and_saves_it_first(self):
        # Eight suite shards and the scenario shards fetching Maven Central at once drew HTTP 429
        # (master run 45290041687); one fetch is cached and the other jobs restore it.
        workflow = (ROOT / ".github/workflows/tests.yml").read_text()
        jobs = dict(re.findall(r"(?ms)^  ([a-z][\w-]*):\n(.*?)(?=^  [a-z][\w-]*:|\Z)", workflow))
        fetching = [name for name, job in jobs.items() if "java_toolchain.py" in job]
        self.assertEqual({"suite", "scenario-harness"}, set(fetching))
        for name in fetching:
            with self.subTest(job=name):
                job = jobs[name]
                restore = job.index("actions/cache/restore@v4")
                self.assertLess(restore, job.index("java_toolchain.py"))
                self.assertLess(job.index("java_toolchain.py"), job.index("actions/cache/save@v4"))
                self.assertIn("path: .scenario-runs/issue-696-java-toolchain", job)

    def test_harness_and_unit_jobs_have_separate_hosted_runner_budgets(self):
        workflow = (ROOT / ".github/workflows/tests.yml").read_text()
        jobs = dict(re.findall(r"(?ms)^  ([a-z][\w-]*):\n(.*?)(?=^  [a-z][\w-]*:|\Z)", workflow))
        suite, harness = jobs["suite"], jobs["scenario-harness"]
        self.assertIn("Run the suite gate", suite)
        self.assertNotIn("Run the scenario harness", suite)
        self.assertIn("Run the scenario harness", harness)
        self.assertEqual(["scope"], re.findall(r"^    needs: (.+)$", harness, re.M))
        self.assertEqual(["needs.scope.outputs.scenarios == 'true'"], re.findall(r"^    if: (.+)$", harness, re.M))
        self.assertIn("timeout-minutes: 360", harness)
        self.assertNotIn("outputs.suite", harness)
        install = next(
            line.split() for line in harness.splitlines() if "apt-get install" in line and "bubblewrap" in line
        )
        self.assertTrue({"bubblewrap", "fuse3", "libseccomp2", "tmux"}.issubset(install), install)
        self.assertIn("/usr/bin/bwrap --unshare-all", harness)
        self.assertIn("tests.test_capability_startup.LinuxCapabilityStartupTests", harness)
        for tool in ("actions/setup-node@v4", "actions/setup-go@v5", "python tools/ci_java.py", "java_toolchain.py"):
            with self.subTest(tool=tool):
                self.assertIn(tool, harness)
        required = jobs["ci-required"]
        needs = re.search(r"^    needs: \[(.+)\]$", required, re.M)
        self.assertIsNotNone(needs)
        self.assertIn("scenario-harness", needs.group(1).split(", "))

    def test_failed_or_incomplete_scope_cannot_turn_all_jobs_into_safe_skips(self):
        results = self.results(set())
        results["scope"]["result"] = "failure"
        with self.assertRaises(SystemExit):
            self.run_gate(results)
        results = self.results(set())
        del results["scope"]["outputs"]["suite"]
        with self.assertRaises(SystemExit):
            self.run_gate(results)

    def test_workflows_report_scope_for_prs_and_use_full_coverage_for_other_existing_events(self):
        for name in ("tests.yml", "documentation.yml", "local-compose.yml"):
            with self.subTest(workflow=name):
                workflow = (ROOT / ".github/workflows" / name).read_text()
                self.assertIn('--base "$BASE" --head "$HEAD"', workflow)
                self.assertIn("--full --github-output", workflow)
                self.assertIn("github.event.pull_request.base.sha", workflow)
                self.assertNotIn("\n    paths:", workflow)


@unittest.skipUnless(os.name == "posix", "these workflow shell steps run on Ubuntu")
class RedBaseRecoveryTests(unittest.TestCase):
    def step(self, name):
        workflow = (ROOT / ".github/workflows/tests.yml").read_text()
        step = workflow.split(f"      - name: {name}\n", 1)[1]
        step = re.split(r"\n(?:      - (?:name:|uses:)|  [a-z][\w-]*:)", step, maxsplit=1)[0]
        return textwrap.dedent(step.split("        run: |\n", 1)[1].split("\n        env:", 1)[0])

    def test_pr_scope_and_both_test_steps_keep_the_pinned_change_selection_on_a_red_base(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$COMMAND_LOG"\n')
            python.chmod(0o755)
            (root / "python").symlink_to(python)
            for name in ("Select affected checks", "Run the suite gate", "Run the scenario harness"):
                with self.subTest(step=name):
                    log = root / "commands"
                    log.write_text("")
                    env = dict(
                        os.environ,
                        PATH=str(root) + os.pathsep + os.environ["PATH"],
                        FULL_SUITE="true",  # The old red-base health step's output.
                        EVENT="pull_request",
                        MODE="gate",  # ci_depth.py's choice for a pull request
                        SHARD="2/8",
                        BASE="pinned-base",
                        HEAD="pinned-head",
                        GITHUB_OUTPUT=str(root / "outputs"),
                        COMMAND_LOG=str(log),
                    )
                    result = subprocess.run(
                        ["bash", "-e", "-c", self.step(name)], cwd=root, env=env, capture_output=True, text=True
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    args = log.read_text().splitlines()
                    flag = "--base" if name == "Select affected checks" else "--changed"
                    self.assertIn(flag, args)
                    self.assertEqual("pinned-base", args[args.index(flag) + 1])
                    if name == "Select affected checks":
                        self.assertEqual("pinned-head", args[args.index("--head") + 1])
                    else:
                        self.assertEqual("2/8", args[args.index("--shard") + 1])
                        # The unit gate runs every fast module, not only the changed selection.
                        self.assertEqual(name == "Run the suite gate", "--all-fast" in args)

    def test_a_master_push_runs_the_gate_against_the_commit_it_moved_from(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$COMMAND_LOG"\n')
            python.chmod(0o755)
            for name in ("Run the suite gate", "Run the scenario harness"):
                with self.subTest(step=name):
                    log = root / "commands"
                    log.write_text("")
                    env = dict(
                        os.environ,
                        EVENT="push",
                        MODE="gate",
                        BASE="pushed-from",
                        SHARD="1/1",
                        GITHUB_OUTPUT=str(root / "outputs"),
                        COMMAND_LOG=str(log),
                    )
                    result = subprocess.run(
                        ["bash", "-e", "-c", self.step(name)], cwd=root, env=env, capture_output=True, text=True
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    args = log.read_text().splitlines()
                    self.assertEqual("pushed-from", args[args.index("--changed") + 1])

    def test_push_and_manual_runs_keep_full_head_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$COMMAND_LOG"\n')
            python.chmod(0o755)
            alias = root / "python"
            alias.symlink_to(python)
            for event in ("push", "workflow_dispatch"):
                for name in ("Select affected checks", "Run the suite gate", "Run the scenario harness"):
                    with self.subTest(event=event, step=name):
                        log = root / "commands"
                        log.write_text("")
                        env = dict(
                            os.environ,
                            PATH=str(root) + os.pathsep + os.environ["PATH"],
                            EVENT=event,
                            MODE="full",  # the nightly or manual depth; a push takes the gate above
                            SHARD="3/8",
                            BASE="event-base",
                            HEAD="event-head",
                            GITHUB_OUTPUT=str(root / "outputs"),
                            COMMAND_LOG=str(log),
                        )
                        result = subprocess.run(
                            ["bash", "-e", "-c", self.step(name)], cwd=root, env=env, capture_output=True, text=True
                        )
                        self.assertEqual(0, result.returncode, result.stderr)
                        args = log.read_text().splitlines()
                        if name == "Select affected checks":
                            self.assertIn("--full", args)
                            self.assertNotIn("--base", args)
                        else:
                            self.assertNotIn("--changed", args)
                            self.assertIn("tools/run_suite.py", args)
                            self.assertEqual(name == "Run the scenario harness", "--scenario-harness" in args)
                            self.assertEqual("3/8", args[args.index("--shard") + 1])

    def test_scope_has_no_base_health_dependency_or_historical_veto(self):
        workflow = (ROOT / ".github/workflows/tests.yml").read_text()
        self.assertNotIn("Inspect base suite", workflow)
        self.assertNotIn("FULL_SUITE", workflow)
        self.assertNotIn("full_suite", workflow)
        self.assertNotIn("Refuse a base whose suite is red", workflow)
        self.assertNotIn("BASE: 016029eb", workflow)


@unittest.skipUnless(os.name == "posix", "these workflow shell steps run on Ubuntu")
class UbuntuBoundarySetupTests(unittest.TestCase):
    """All four Linux setup steps refresh only Ubuntu archive sources and fail on real errors (#4617)."""

    STEPS = (
        ("suite", "Prepare native Linux verification boundary", {"bubblewrap", "fuse3", "libseccomp2", "tmux"}, True),
        (
            "scenario-harness",
            "Prepare native Linux verification boundary",
            {"bubblewrap", "fuse3", "libseccomp2", "tmux"},
            True,
        ),
        (
            "diff-coverage",
            "Prepare native Linux verification boundary",
            {"bubblewrap", "fuse3", "libseccomp2", "tmux"},
            False,
        ),
        (
            "linux-tool-containment",
            "Install bubblewrap and allow unprivileged user namespaces",
            {"bubblewrap", "fuse3", "libseccomp2", "python3-venv"},
            True,
        ),
    )

    def job_step(self, job_name, step_name):
        workflow = (ROOT / ".github/workflows/tests.yml").read_text()
        jobs = dict(re.findall(r"(?ms)^  ([a-z][\w-]*):\n(.*?)(?=^  [a-z][\w-]*:|\Z)", workflow))
        job = jobs[job_name]
        step = job.split(f"      - name: {step_name}\n", 1)[1]
        step = re.split(r"\n(?:      - (?:name:|uses:)|\Z)", step, maxsplit=1)[0]
        return textwrap.dedent(step.split("        run: |\n", 1)[1])

    def run_step(
        self,
        job_name,
        step_name,
        *,
        fail_ubuntu=False,
        fail_install=False,
        fail_bwrap=False,
        ubuntu_sources_text=None,
        sources_list_text=None,
        include_microsoft_feeds=True,
        extra_sources=(),
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            etc_apt = root / "etc_apt"
            parts = etc_apt / "sources.list.d"
            parts.mkdir(parents=True)
            if sources_list_text is not None:
                (etc_apt / "sources.list").write_text(sources_list_text)
            if ubuntu_sources_text is not None:
                (parts / "ubuntu.sources").write_text(ubuntu_sources_text)
            if include_microsoft_feeds:
                (parts / "microsoft-prod.list").write_text(
                    "deb [arch=amd64] https://packages.microsoft.com/ubuntu/26.04/prod resolute main\n"
                )
                (parts / "microsoft-prod.sources").write_text(
                    "Types: deb\nURIs: https://packages.microsoft.com/ubuntu/26.04/prod\nSuites: resolute\nComponents: main\n"
                )
            for name, content in extra_sources:
                (parts / name).write_text(content)
            log = root / "cmd.log"
            log.write_text("")

            sudo = bin_dir / "sudo"
            sudo.write_text('#!/bin/sh\nexec "$@"\n')
            sudo.chmod(0o755)

            sysctl = bin_dir / "sysctl"
            sysctl.write_text(
                f"#!{sys.executable}\n"
                "import json, os, sys\n"
                "with open(os.environ['CMD_LOG'], 'a') as f:\n"
                "    f.write(json.dumps(['sysctl', *sys.argv[1:]]) + '\\n')\n"
            )
            sysctl.chmod(0o755)

            apt_get = bin_dir / "apt-get"
            apt_get.write_text(
                f"#!{sys.executable}\n"
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "args = sys.argv[1:]\n"
                "with open(os.environ['CMD_LOG'], 'a') as f:\n"
                "    f.write(json.dumps(['apt-get', *args]) + '\\n')\n"
                "joined = ' '.join(args).lower()\n"
                "for forbidden in ('allow-unauthenticated', 'allowinsecurerepositories', 'allowdowngradetoinsecure'):\n"
                "    if forbidden in joined:\n"
                "        sys.stderr.write(f'forbidden insecure apt flag: {forbidden}\\n')\n"
                "        raise SystemExit(99)\n"
                "if 'update' in args:\n"
                "    sourcelist = Path(os.environ['FAKE_APT_ETC']) / 'sources.list'\n"
                "    sourceparts = Path(os.environ['FAKE_APT_ETC']) / 'sources.list.d'\n"
                "    for i, a in enumerate(args):\n"
                "        opt = args[i + 1] if a == '-o' and i + 1 < len(args) else (a[2:] if a.startswith('-o') else '')\n"
                "        if opt.startswith('Dir::Etc::sourcelist='):\n"
                "            sourcelist = Path(opt.split('=', 1)[1])\n"
                "        elif opt.startswith('Dir::Etc::sourceparts='):\n"
                "            val = opt.split('=', 1)[1]\n"
                "            sourceparts = None if val == '-' else Path(val)\n"
                "    texts = []\n"
                "    if sourcelist.is_file():\n"
                "        texts.append(sourcelist.read_text())\n"
                "    if sourceparts is not None and sourceparts.is_dir():\n"
                "        for p in sorted(sourceparts.iterdir()):\n"
                "            if p.is_file():\n"
                "                texts.append(p.read_text())\n"
                "    combined = '\\n'.join(texts)\n"
                "    if 'packages.microsoft.com' in combined:\n"
                "        sys.stderr.write('E: Failed to fetch https://packages.microsoft.com/ubuntu/26.04/prod/dists/resolute/InRelease  403  Forbidden\\n')\n"
                "        raise SystemExit(100)\n"
                "    if 'archive.ubuntu.com' not in combined:\n"
                "        sys.stderr.write('E: no Ubuntu official source configured\\n')\n"
                "        raise SystemExit(100)\n"
                "    if os.environ.get('FAIL_UBUNTU') == '1':\n"
                "        sys.stderr.write('E: Failed to fetch http://archive.ubuntu.com/ubuntu/dists/resolute/InRelease\\n')\n"
                "        raise SystemExit(100)\n"
                "    raise SystemExit(0)\n"
                "if 'install' in args:\n"
                "    if os.environ.get('FAIL_INSTALL') == '1':\n"
                "        sys.stderr.write('E: Unable to locate package bubblewrap\\n')\n"
                "        raise SystemExit(100)\n"
                "    raise SystemExit(0)\n"
                "raise SystemExit(2)\n"
            )
            apt_get.chmod(0o755)

            bwrap = bin_dir / "bwrap"
            bwrap.write_text(
                f"#!{sys.executable}\n"
                "import json, os, sys\n"
                "with open(os.environ['CMD_LOG'], 'a') as f:\n"
                "    f.write(json.dumps(['bwrap', *sys.argv[1:]]) + '\\n')\n"
                "if os.environ.get('FAIL_BWRAP') == '1':\n"
                "    sys.stderr.write('bwrap: setting up uid map: Permission denied\\n')\n"
                "    raise SystemExit(1)\n"
            )
            bwrap.chmod(0o755)
            script = self.job_step(job_name, step_name).replace("/usr/bin/bwrap", str(bwrap))

            env = dict(
                os.environ,
                PATH=f"{bin_dir}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
                CMD_LOG=str(log),
                FAKE_APT_ETC=str(etc_apt),
                AUTOCODE_CI_APT_ETC=str(etc_apt),
                FAIL_UBUNTU="1" if fail_ubuntu else "0",
                FAIL_INSTALL="1" if fail_install else "0",
                FAIL_BWRAP="1" if fail_bwrap else "0",
            )
            result = subprocess.run(["bash", "-e", "-c", script], cwd=ROOT, env=env, capture_output=True, text=True)
            calls = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
            return result, calls

    ACTIVE_DEB822 = "Types: deb\nURIs: http://archive.ubuntu.com/ubuntu/\nSuites: resolute\nComponents: main universe\n"
    ACTIVE_LIST = "deb http://archive.ubuntu.com/ubuntu/ noble main universe\n"
    COMMENT_LIST = "# Ubuntu sources have moved to /etc/apt/sources.list.d/ubuntu.sources\n"

    def test_all_four_linux_setup_steps_ignore_broken_third_party_feeds_and_install_required_packages(self):
        layouts = (
            ("deb822", self.ACTIVE_DEB822, self.COMMENT_LIST),
            ("legacy_list", None, self.ACTIVE_LIST),
            ("empty_ubuntu_sources_falls_back_to_list", "", self.ACTIVE_LIST),
            ("disabled_ubuntu_sources_falls_back_to_list", f"Enabled: no\n{self.ACTIVE_DEB822}", self.ACTIVE_LIST),
        )
        for layout, ubuntu_sources, sources_list in layouts:
            for job_name, step_name, packages, checks_bwrap in self.STEPS:
                with self.subTest(job=job_name, layout=layout):
                    result, calls = self.run_step(
                        job_name, step_name, ubuntu_sources_text=ubuntu_sources, sources_list_text=sources_list
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    update_calls = [c for c in calls if c[0] == "apt-get" and "update" in c]
                    install_calls = [c for c in calls if c[0] == "apt-get" and "install" in c]
                    sysctl_calls = [c for c in calls if c[0] == "sysctl"]
                    bwrap_calls = [c for c in calls if c[0] == "bwrap"]
                    self.assertEqual(1, len(update_calls), calls)
                    self.assertEqual(1, len(install_calls), calls)
                    self.assertTrue(packages.issubset(set(install_calls[0])), install_calls[0])
                    self.assertTrue(sysctl_calls, calls)
                    self.assertEqual(1 if checks_bwrap else 0, len(bwrap_calls), calls)

    def test_unrecognized_apt_layout_falls_back_to_default_apt_get_update(self):
        result, calls = self.run_step(
            "suite",
            "Prepare native Linux verification boundary",
            ubuntu_sources_text=None,
            sources_list_text=self.COMMENT_LIST,
            include_microsoft_feeds=False,
            extra_sources=(("ubuntu-mirrors.sources", self.ACTIVE_DEB822),),
        )
        self.assertEqual(0, result.returncode, result.stderr)
        update_calls = [c for c in calls if c[0] == "apt-get" and "update" in c]
        self.assertEqual([["apt-get", "update", "-q"]], update_calls)

    def test_official_ubuntu_archive_missing_package_and_bwrap_failures_still_block_setup(self):
        for layout, ubuntu_sources, sources_list in (
            ("deb822", self.ACTIVE_DEB822, self.COMMENT_LIST),
            ("legacy_list", None, self.ACTIVE_LIST),
        ):
            for job_name, step_name, _, checks_bwrap in self.STEPS:
                with self.subTest(job=job_name, layout=layout, kind="ubuntu_archive_failure"):
                    result, calls = self.run_step(
                        job_name,
                        step_name,
                        fail_ubuntu=True,
                        ubuntu_sources_text=ubuntu_sources,
                        sources_list_text=sources_list,
                    )
                    self.assertNotEqual(0, result.returncode)
                    self.assertIn("archive.ubuntu.com", result.stderr)
                    self.assertEqual([], [c for c in calls if c[0] == "apt-get" and "install" in c])
                with self.subTest(job=job_name, layout=layout, kind="missing_required_package"):
                    result, calls = self.run_step(
                        job_name,
                        step_name,
                        fail_install=True,
                        ubuntu_sources_text=ubuntu_sources,
                        sources_list_text=sources_list,
                    )
                    self.assertNotEqual(0, result.returncode)
                    self.assertIn("Unable to locate package", result.stderr)
                    self.assertEqual(1, len([c for c in calls if c[0] == "apt-get" and "install" in c]))
                if checks_bwrap:
                    with self.subTest(job=job_name, layout=layout, kind="bwrap_failure"):
                        result, calls = self.run_step(
                            job_name,
                            step_name,
                            fail_bwrap=True,
                            ubuntu_sources_text=ubuntu_sources,
                            sources_list_text=sources_list,
                        )
                        self.assertNotEqual(0, result.returncode)
                        self.assertEqual(1, len([c for c in calls if c[0] == "bwrap"]))


if __name__ == "__main__":
    unittest.main()
