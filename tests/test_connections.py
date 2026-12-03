"""Public connection CLI: discovery, safe status, and delegated sign-in."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_captured_process as captured
import autocode_connections as connections
import autocode_subcommands as subcommands
from providers import command


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = mock.patch.dict(
            os.environ, {"XDG_CONFIG_HOME": str(self.root), "XDG_STATE_HOME": str(self.root / "state")}
        )
        env.start()
        self.addCleanup(env.stop)
        self.config = command.user_config_path("company")
        self.config.parent.mkdir(parents=True)
        self.helper = self.root / "company.py"
        self.receipt = self.root / "login receipt"
        self.helper.write_text(
            "import pathlib, sys\n"
            "if sys.argv[1] == 'login':\n"
            " pathlib.Path(sys.argv[2]).write_text('signed in')\n"
            "else:\n"
            " print('SECRET-token-account-info')\n"
            " sys.exit(int(sys.argv[1]))\n"
        )
        self.base = 'name="company"\ncommand=["not-an-agent"]\n'
        self.base += f"version_command={json.dumps([sys.executable, '--version'])}\n"
        self.base += "[roles]\n" + "\n".join(
            f'{role}={{model="company/model",effort="high"}}' for role in command.REQUIRED_ROLES
        )

    def configure(self, exit_code=0):
        self.config.write_text(
            self.base
            + "\n[connection]\n"
            + f"status_command={json.dumps([sys.executable, str(self.helper), str(exit_code)])}\n"
            + f"login_command={json.dumps([sys.executable, str(self.helper), 'login', str(self.receipt)])}\n"
        )

    def call(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = subcommands.dispatch(["connections", *args])
        return code, output.getvalue()

    def test_discovery_never_runs_provider_and_does_not_search_workspace(self):
        self.configure()
        with (
            mock.patch.object(connections.subprocess, "run", side_effect=AssertionError("discovery ran a backend")),
            mock.patch.object(captured, "run_metadata", side_effect=AssertionError("discovery ran a backend")),
        ):
            code, output = self.call("list", "--json")
        self.assertEqual(0, code)
        row = next(row for row in json.loads(output)["connections"] if row["id"] == "company")
        self.assertEqual("not_checked", row["connection_status"])
        self.assertIn(
            ["connections", "login", "--provider", "company"], [item["next_command"] for item in row["actions"]]
        )
        self.assertNotIn("SECRET", output)
        self.assertFalse(self.receipt.exists())

    def test_status_exit_contract_and_secret_output_is_never_returned(self):
        for code, expected in ((0, "credentials_present"), (1, "sign_in_required"), (2, "check_failed")):
            with self.subTest(code=code):
                self.configure(code)
                result, output = self.call("check", "--provider", "company", "--json")
                self.assertEqual(0, result)
                self.assertEqual(expected, json.loads(output)["connection_status"])
                self.assertNotIn("SECRET", output)

    def test_login_invokes_configured_backend_with_argument_array(self):
        self.configure()
        self.assertEqual((0, ""), self.call("login", "--provider", "company"))
        self.assertEqual("signed in", self.receipt.read_text())
        self.assertFalse((self.root / ".autocode").exists())

    def test_full_cli_checks_company_login_without_starting_task(self):
        self.configure()
        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "tools" / "autocode.py"),
                "connections",
                "check",
                "--provider",
                "company",
                "--json",
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("credentials_present", json.loads(result.stdout)["connection_status"])
        self.assertNotIn("SECRET", result.stdout + result.stderr)
        self.assertFalse((self.root / ".autocode").exists())

    def test_uninstalled_or_unconfigured_login_is_not_offered(self):
        self.config.write_text(self.base.replace(sys.executable, "/missing/company"))
        self.assertEqual("unavailable", connections.connection_view("company")["connection_status"])
        self.config.write_text(self.base)
        self.assertEqual([], [a for a in connections.connection_view("company")["actions"] if a["id"] == "login"])
        code, _ = self.call("login", "--provider", "company")
        self.assertEqual(2, code)

    def test_the_list_marks_the_provider_new_runs_use(self):
        with mock.patch.dict(os.environ, {"AUTOCODE_PROVIDER": "kilocode"}):
            rows = connections.view()["connections"]
        self.assertEqual(["kilocode"], [row["id"] for row in rows if row.get("default")])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOCODE_PROVIDER", None)
            self.assertEqual(
                ["opencode"], [row["id"] for row in connections.view()["connections"] if row.get("default")]
            )

    def test_the_checked_listing_marks_the_backend_a_new_run_takes(self):
        """OpenCode is the configured default, but a machine with only Claude Code signed in runs Claude
        Code: `--new-runs` checks as the runner does and moves `default` there; the plain listing names it."""
        os.environ.pop("AUTOCODE_PROVIDER", None)
        code, output = self.call("list", "--json")
        plain = json.loads(output)
        self.assertEqual(0, code)
        self.assertIsNone(plain["new_runs"])
        self.assertEqual(["connections", "list", "--new-runs", "--json"], plain["new_runs_next_command"])
        connected = {"id": "claude", "label": "Claude Code", "reason": "Claude Code is connected"}
        with mock.patch.object(connections.connected_engine, "choose", return_value=connected):
            code, output = self.call("list", "--new-runs", "--json")
            checked = json.loads(output)
            self.assertIn("New runs use Claude Code (Claude Code is connected).", self.call("list", "--new-runs")[1])
        self.assertEqual(0, code)
        self.assertEqual(connected, checked["new_runs"])
        self.assertEqual(["claude"], [row["id"] for row in checked["connections"] if row.get("default")])
        self.assertNotIn("new_runs_next_command", checked)

    def test_new_runs_follows_the_runner_order_of_choices(self):
        os.environ.pop("AUTOCODE_PROVIDER", None)
        connected = {"id": "codex", "label": "Codex", "reason": "Codex is connected"}
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(
                {"id": "opencode", "label": "OpenCode", "reason": "the built-in default"},
                connections.new_runs(folder, choose=lambda: None),
            )
            self.assertEqual(connected, connections.new_runs(folder, choose=lambda: connected))
            with mock.patch.dict(os.environ, {"AUTOCODE_PROVIDER": "kilocode"}):
                self.assertEqual("kilocode", connections.new_runs(folder, choose=lambda: connected)["id"])
            (Path(folder) / ".autocode").mkdir()
            for engine in ("claude", "codex", "opencode", "agy", "gemini"):
                (Path(folder) / ".autocode" / "config.toml").write_text(f'engine = "{engine}"\n')
                with mock.patch.dict(os.environ, {"AUTOCODE_PROVIDER": "kilocode"}):
                    self.assertEqual(engine, connections.new_runs(folder, choose=lambda: connected)["id"])

    def test_codex_is_listed_as_an_engine_backend_and_checked_through_its_login_status(self):
        """The list had no Codex row, so a client could not offer a signed-in Codex (#2357)."""
        with mock.patch.object(connections.shutil, "which", return_value=None):
            row = next(row for row in connections.view()["connections"] if row["id"] == "codex")
        self.assertEqual(("Codex", "unavailable", []), (row["label"], row["connection_status"], row["actions"]))
        with mock.patch.object(connections.shutil, "which", return_value="/usr/bin/codex"):
            row = connections.connection_view("codex")
            self.assertEqual("not_checked", row["connection_status"])
            self.assertEqual(
                [
                    ["connections", "check", "--provider", "codex", "--json"],
                    ["connections", "login", "--provider", "codex"],
                ],
                [item["next_command"] for item in row["actions"]],
            )
            for code, expected in ((0, "credentials_present"), (1, "sign_in_required"), (2, "check_failed")):
                with (
                    self.subTest(code=code),
                    mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "no-codex")}),
                    mock.patch.object(
                        captured,
                        "run_metadata",
                        return_value=subprocess.CompletedProcess([], code, "Logged in using ChatGPT", ""),
                    ) as run,
                ):
                    checked = connections.connection_view("codex", check=True)
                    self.assertEqual(expected, checked["connection_status"])
                    self.assertEqual(["codex", "login", "status"], run.call_args.args[0])
                    self.assertNotIn("ChatGPT", json.dumps(checked))

    def test_a_codex_login_a_run_would_refuse_is_not_shown_as_ready(self):
        """Connections said Codex was ready while every run refused it at start for its API key (2026-11-18)."""
        (self.root / "codex").mkdir()
        cases = (
            ({}, "Logged in using an API key - sk-***", "not signed in with a ChatGPT account"),
            ({"OPENAI_API_KEY": "sk-test"}, "Logged in using ChatGPT", "OPENAI_API_KEY"),
            ({"OPENAI_BASE_URL": "https://proxy.example"}, "Logged in using ChatGPT", "another endpoint"),
        )
        for env, output, named in cases:
            with (
                self.subTest(named=named),
                mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex"), **env}),
                mock.patch.object(connections.shutil, "which", return_value="/usr/bin/codex"),
                mock.patch.object(
                    captured, "run_metadata", return_value=subprocess.CompletedProcess([], 0, output, "")
                ),
            ):
                for name in {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"} - set(env):
                    os.environ.pop(name, None)
                row = connections.connection_view("codex", check=True)
                self.assertEqual("sign_in_required", row["connection_status"])
                self.assertIn(named, row["detail"])
                self.assertIn("OpenCode or Kilo", row["detail"])
                self.assertNotIn("sk-", json.dumps(row))
        (self.root / "codex" / "config.toml").write_text('model_provider = "azure"\n')
        with (
            mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex")}),
            mock.patch.object(connections.shutil, "which", return_value="/usr/bin/codex"),
            mock.patch.object(
                captured,
                "run_metadata",
                return_value=subprocess.CompletedProcess([], 0, "Logged in using ChatGPT", ""),
            ),
        ):
            for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
                os.environ.pop(name, None)
            row = connections.connection_view("codex", check=True)
        self.assertEqual("sign_in_required", row["connection_status"])
        self.assertIn("config.toml points it at another provider", row["detail"])

    def test_empty_kilo_auth_list_is_not_a_successful_login(self):
        for output, status in (
            ("0 credentials", "sign_in_required"),
            ("● Z.AI Coding Plan api\n", "credentials_present"),
        ):
            with (
                mock.patch.object(connections.shutil, "which", return_value="/kilo"),
                mock.patch.object(
                    captured, "run_metadata", return_value=subprocess.CompletedProcess([], 0, output, "")
                ),
            ):
                row = connections.connection_view("kilocode", check=True)
            self.assertEqual(status, row["connection_status"])

    def test_auth_list_errors_are_operational_failures_and_empty_success_requires_sign_in(self):
        # These list commands succeed even when there are zero saved logins;
        # their exit 1 is also used for startup/configuration/permission errors.
        for name in ("kilocode", "opencode"):
            for exit_code, stdout, stderr, expected in (
                (0, "0 credentials\n", "", "sign_in_required"),
                (0, "● Offline fixture api\n", "", "credentials_present"),
                (1, "", "EACCES: fixture startup failed", "check_failed"),
                (1, "● Offline fixture api\n", "fixture command failed", "check_failed"),
                (2, "", "fixture command failed", "check_failed"),
            ):
                with (
                    self.subTest(name=name, exit_code=exit_code, stdout=stdout),
                    mock.patch.object(connections.shutil, "which", return_value="/owned/backend"),
                    mock.patch.object(
                        captured,
                        "run_metadata",
                        return_value=subprocess.CompletedProcess([], exit_code, stdout, stderr),
                    ),
                ):
                    row = connections.connection_view(name, check=True)
                    self.assertEqual(expected, row["connection_status"])
                    if stderr:
                        self.assertNotIn(stderr, json.dumps(row))

    def test_registered_status_exit_one_keeps_its_declared_missing_login_contract(self):
        with (
            mock.patch.object(
                connections, "_definition", return_value=("Fixture", "fixture", None, ["fixture", "status"], None)
            ),
            mock.patch.object(connections.shutil, "which", return_value="/owned/fixture"),
            mock.patch.object(captured, "run_metadata", return_value=subprocess.CompletedProcess([], 1, "", "")),
        ):
            self.assertEqual(
                "sign_in_required", connections.connection_view("fixture", check=True)["connection_status"]
            )

    def test_claude_login_that_would_bill_an_api_key_is_not_reported_signed_in(self):
        """A claude.ai login whose key comes from apiKeyHelper paused every run with PAUSED_BILLING_ROUTE
        while the connection check called it signed in; the check now applies the run's billing rule."""
        cases = (
            ({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}, "credentials_present", None),
            (
                {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "apiKeySource": "none"},
                "credentials_present",
                None,
            ),
            (
                {
                    "loggedIn": True,
                    "authMethod": "claude.ai",
                    "apiProvider": "firstParty",
                    "apiKeySource": "apiKeyHelper",
                    "email": "SECRET@example.com",
                },
                "sign_in_required",
                "apiKeyHelper",
            ),
            (
                {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "bedrock"},
                "sign_in_required",
                "bedrock",
            ),
            ({"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"}, "sign_in_required", "api_key"),
            ({"loggedIn": False}, "sign_in_required", None),
        )
        for status, expected, named in cases:
            with (
                self.subTest(status=status),
                mock.patch.object(connections.shutil, "which", return_value="/claude"),
                mock.patch.object(
                    captured,
                    "run_metadata",
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(status), ""),
                ),
            ):
                row = connections.connection_view("claude", check=True)
            self.assertEqual(expected, row["connection_status"])
            self.assertNotIn("SECRET", json.dumps(row))
            if named:
                self.assertIn(named, row["detail"])
                self.assertIn("subscription", row["detail"])

    def test_check_timeout_is_explicit_and_does_not_disclose_errors(self):
        self.configure()
        with mock.patch.object(captured, "run_metadata", side_effect=subprocess.TimeoutExpired("SECRET", 45)):
            _, output = self.call("check", "--provider", "company", "--json")
        self.assertEqual("check_failed", json.loads(output)["connection_status"])
        self.assertNotIn("SECRET", output)

    def test_check_uses_owned_capture_and_the_existing_engine_allowance(self):
        self.configure()
        expected = subprocess.CompletedProcess([], 1, "SECRET account", "SECRET token")
        with (
            mock.patch.object(captured, "run_metadata", return_value=expected) as owned,
            mock.patch.object(subprocess, "run", return_value=expected) as raw,
        ):
            _, output = self.call("check", "--provider", "company", "--json")
        self.assertEqual("sign_in_required", json.loads(output)["connection_status"])
        owned.assert_called_once_with([sys.executable, str(self.helper), "0"], timeout=45)
        raw.assert_not_called()
        self.assertNotIn("SECRET", output)

    def test_unconfirmed_cleanup_is_a_safe_operational_failure(self):
        self.configure()
        with (
            mock.patch.object(captured, "run_metadata", side_effect=captured.ProcessError("SECRET cleanup error")),
            mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")),
        ):
            _, output = self.call("check", "--provider", "company", "--json")
        row = json.loads(output)
        self.assertEqual("check_failed", row["connection_status"])
        self.assertIn("could not finish", row["detail"])
        self.assertNotIn("SECRET", output)

    @unittest.skipUnless(os.name == "posix", "Metadata admission uses POSIX file locks")
    def test_admission_race_reports_not_started_and_fresh_release_restores_offers(self):
        self.configure()
        custody = captured.custody
        root = custody._root(None)
        root.mkdir(mode=0o700, parents=True)
        refusals = []

        def refuse(*args, **kwargs):
            self.assertGreaterEqual(status.call_count, 1, "the initial status allowed this check")
            try:
                with custody._acquire(root, custody.util.monotonic()):
                    self.fail("the second admission unexpectedly acquired the held lock")
            except captured.ProcessError as error:
                refusals.append(error)
                raise

        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("a pure check launched a process")):
            with (
                custody._acquire(root, None),
                mock.patch.object(custody, "status", return_value=None) as status,
                mock.patch.object(captured, "run_metadata", side_effect=refuse) as owned,
            ):
                code, output = self.call("check", "--provider", "company", "--json")
            self.assertEqual(0, code)
            row = json.loads(output)
            self.assertEqual("check_failed", row["connection_status"])
            self.assertEqual(custody.BUSY, row["detail"])
            self.assertNotIn("safely", row["detail"])
            self.assertNotIn("credentials", row["detail"])
            self.assertEqual([], row["actions"])
            self.assertEqual(1, len(refusals))
            self.assertEqual("MetadataAdmissionBusy", type(refusals[0]).__name__)
            self.assertIsNone(getattr(refusals[0], "binding", None))
            owned.assert_called_once_with([sys.executable, str(self.helper), "0"], timeout=45)
            self.assertFalse((root / "pending.json").exists(), "a refused check never acquired custody")

            with mock.patch.object(captured, "run_metadata", side_effect=AssertionError("discovery ran a check")):
                fresh = connections.connection_view("company")
            self.assertEqual("not_checked", fresh["connection_status"])
            actions = {item["id"]: item["next_command"] for item in fresh["actions"]}
            self.assertEqual(["connections", "check", "--provider", "company", "--json"], actions["check"])
            self.assertEqual(["connections", "login", "--provider", "company"], actions["login"])
            with mock.patch.object(
                captured, "run_metadata", return_value=subprocess.CompletedProcess([], 0, "SECRET account", "")
            ) as owned:
                result = io.StringIO()
                with contextlib.redirect_stdout(result):
                    code = subcommands.dispatch(actions["check"])
            self.assertEqual(0, code)
            self.assertEqual("credentials_present", json.loads(result.getvalue())["connection_status"])
            self.assertNotIn("SECRET", result.getvalue())
            owned.assert_called_once_with([sys.executable, str(self.helper), "0"], timeout=45)
            self.assertFalse(self.receipt.exists(), "offering login does not perform it")

    @unittest.skipUnless(os.name == "posix", "Metadata admission uses POSIX file locks")
    def test_observed_custody_uncertainty_outranks_an_admission_race(self):
        self.configure()
        custody = captured.custody
        root = custody._root(None)
        root.mkdir(mode=0o700, parents=True)
        refused = False

        def observed_status():
            return custody.BLOCKED if refused else None

        def refuse(*args, **kwargs):
            nonlocal refused
            try:
                with custody._acquire(root, custody.util.monotonic()):
                    self.fail("the second admission unexpectedly acquired the held lock")
            except captured.ProcessError:
                refused = True
                raise

        with (
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("a pure check launched a process")),
            custody._acquire(root, None),
            mock.patch.object(custody, "status", side_effect=observed_status),
            mock.patch.object(captured, "run_metadata", side_effect=refuse) as owned,
        ):
            _, output = self.call("check", "--provider", "company", "--json")
        row = json.loads(output)
        self.assertEqual("check_failed", row["connection_status"])
        self.assertEqual(custody.BLOCKED, row["detail"])
        self.assertEqual([], row["actions"])
        owned.assert_called_once_with([sys.executable, str(self.helper), "0"], timeout=45)

    def test_uncertain_and_plain_text_errors_never_become_not_started_results(self):
        self.configure()
        custody = captured.custody
        for error in (
            custody.CustodyUncertain(),
            captured.ProcessError(custody.BUSY),
            captured.ProcessError(custody.BLOCKED),
        ):
            with (
                self.subTest(error=type(error).__name__, message=str(error)),
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("a pure check launched a process")),
                mock.patch.object(custody, "status", return_value=None),
                mock.patch.object(captured, "run_metadata", side_effect=error) as owned,
            ):
                _, output = self.call("check", "--provider", "company", "--json")
                row = json.loads(output)
                self.assertEqual("check_failed", row["connection_status"])
                self.assertIn("could not finish", row["detail"])
                self.assertNotEqual(custody.BUSY, row["detail"])
                self.assertNotEqual(custody.BLOCKED, row["detail"])
                self.assertEqual([], row["actions"])
                owned.assert_called_once_with([sys.executable, str(self.helper), "0"], timeout=45)

    def test_invalid_connection_commands_are_rejected_without_launch(self):
        for table in ('login_command="sh -c dangerous"', "status_command=[]", 'unexpected=["anything"]'):
            self.config.write_text(self.base + "\n[connection]\n" + table)
            with self.assertRaises(ValueError):
                command.load("company")
            self.assertEqual("unavailable", connections.connection_view("company")["connection_status"])

    def test_path_traversal_provider_is_refused(self):
        row = connections.connection_view("../workspace")
        self.assertEqual("unavailable", row["connection_status"])
        self.assertEqual([], row["actions"])
