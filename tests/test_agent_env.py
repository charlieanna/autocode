"""Agents and runner-executed tests do not see credential-like environment variables."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import autocode_agent_env as agent_env
import autocode_verify as verify

from . import test_subprocess


class ScrubTests(unittest.TestCase):
    def test_credentials_are_withheld_and_ordinary_settings_kept(self):
        env = {
            "PATH": "/usr/bin",
            "HOME": "/home/u",
            "LANG": "C.UTF-8",
            "PYTHONPATH": "/src",
            "GIT_AUTHOR_NAME": "Ada",
            "XAUTHORITY": "/tmp/x",
            "KEYTIMEOUT": "1",
            "GITHUB_TOKEN": "t",
            "GH_TOKEN": "t",
            "AWS_ACCESS_KEY_ID": "a",
            "AWS_SECRET_ACCESS_KEY": "s",
            "AWS_SESSION_TOKEN": "t",
            "OPENAI_API_KEY": "k",
            "STRIPE_KEY": "k",
            "NPM_CONFIG__AUTH": "a",
            "SSH_AUTH_SOCK": "/tmp/agent",
            "DB_PASSWORD": "p",
            "GOOGLE_APPLICATION_CREDENTIALS": "/c.json",
            "AZURE_CLIENT_SECRET": "s",
            "MYAPIKEY": "k",
            "github_pat": "p",
        }
        kept = agent_env.scrubbed(env)
        self.assertEqual(
            {"PATH", "HOME", "LANG", "PYTHONPATH", "GIT_AUTHOR_NAME", "XAUTHORITY", "KEYTIMEOUT"}, set(kept)
        )
        self.assertEqual(sorted(set(env) - set(kept)), agent_env.withheld(env))

    def test_a_url_with_an_embedded_password_is_withheld_whatever_its_name(self):
        env = {
            "DATABASE_URL": "postgres://app:hunter2@db/prod",
            "SERVICE": "https://example.test/api",
            "MIRROR": "https://user@example.test/",
        }
        self.assertEqual(["DATABASE_URL"], agent_env.withheld(env))

    def test_proxies_and_autocode_settings_are_kept(self):
        env = {
            "HTTPS_PROXY": "http://u:p@proxy:3128",
            "https_proxy": "http://u:p@proxy:3128",
            "NO_PROXY": "localhost",
            "AUTOCODE_CAPTURE_CONTEXT": "{}",
            "AUTOCODE_FIXTURE_OPENAI_AUTH": "oauth",
        }
        self.assertEqual(env, agent_env.scrubbed(env))

    def test_runner_only_source_host_toggle_is_withheld_without_secret_redaction_or_auth_hint(self):
        import autocode_provider_env as provider_env

        env = {
            "PATH": "/usr/bin",
            "AUTOCODE_SOURCE_HOST": "1",
            agent_env.PASS_VARIABLE: "AUTOCODE_SOURCE_HOST",
        }
        self.assertFalse(agent_env.is_secret("AUTOCODE_SOURCE_HOST", "1"))
        self.assertEqual(["AUTOCODE_SOURCE_HOST"], agent_env.withheld(env))
        self.assertEqual({"PATH": "/usr/bin", agent_env.PASS_VARIABLE: "AUTOCODE_SOURCE_HOST"}, agent_env.scrubbed(env))
        self.assertEqual("", provider_env.withheld_hint(["AUTOCODE_SOURCE_HOST"]))

    def test_private_capture_capability_is_never_passed_to_a_model(self):
        import autocode_provider_env as provider_env

        for name in ("AUTOCODE_CAPTURE_FAMILY", "autocode_capture_family"):
            with self.subTest(spelling=name):
                env = {"PATH": "/usr/bin", name: "private-runtime-context", agent_env.PASS_VARIABLE: name}
                self.assertFalse(agent_env.is_secret(name, env[name]))
                self.assertEqual([name], agent_env.withheld(env))
                self.assertEqual({"PATH": "/usr/bin", agent_env.PASS_VARIABLE: name}, agent_env.scrubbed(env))
                self.assertEqual("", provider_env.withheld_hint([name]))

    def test_git_config_variables_are_kept_or_withheld_as_one_set(self):
        env = {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "credential.interactive",
            "GIT_CONFIG_VALUE_0": "false",
            "GIT_CONFIG_KEY_1": "url.https://github.com/.insteadOf",
            "GIT_CONFIG_VALUE_1": "git@github.com:",
        }
        self.assertEqual(env, agent_env.scrubbed(env))
        env["GIT_CONFIG_VALUE_1"] = "https://bot:hunter2@github.com/"
        self.assertEqual({}, agent_env.scrubbed(env))

    def test_token_counts_are_not_credentials(self):
        self.assertEqual([], agent_env.withheld({"MAX_THINKING_TOKENS": "8000", "CONTEXT_TOKENS": "1"}))

    def test_a_token_cap_reaches_agents_without_a_pass_through(self):
        # OpenCode's output cap ends in TOKEN_MAX; withholding it truncated planning reports at 32000.
        counts = {
            "OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX": "64000",
            "MODEL_TOKEN_LIMIT": "8192",
            "PROMPT_TOKEN_COUNT": "0",
            "REVIEW_TOKEN_BUDGET": "120000",
            "LLM_MAX_TOKEN": "4096",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "32000",
        }
        self.assertEqual([], agent_env.withheld(counts))
        self.assertEqual(counts, agent_env.scrubbed(counts))

    def test_credential_detection_stays_strict_around_token_counts(self):
        env = {
            "GH_TOKEN": "t",
            "GITHUB_TOKEN": "t",
            "SLACK_BOT_TOKEN": "xoxb-1",
            "OPENAI_API_KEY": "k",
            # A count word but not a number: a credential that happens to be named this way.
            "SERVICE_TOKEN_MAX": "ghp_abc123",
            "TOKEN_LIMIT": "64k",
            "OUTPUT_TOKEN_MAX": " 64000",
            # A number, but no count word beside TOKEN, or a credential word elsewhere in the name.
            "PIN_TOKEN": "1234",
            "TOKEN_MAX_SECRET": "64000",
            "AUTH_TOKEN_MAX": "64000",
            "API_KEY_TOKEN_LIMIT": "64000",
            "SESSION_TOKEN_MAXIMUM": "64000",
            "OUTPUT_TOKEN_MAX_PASSWORD": "64000",
            # Too long to be a token count.
            "ACCOUNT_TOKEN_COUNT": "12345678901",
            "CACHE_TOKEN_LIMIT_URL": "https://bot:hunter2@cache.test/",
        }
        self.assertEqual(sorted(env), agent_env.withheld(env))

    def test_named_variables_pass_through(self):
        env = {"ZHIPU_API_KEY": "k", "GITHUB_TOKEN": "t", agent_env.PASS_VARIABLE: " ZHIPU_API_KEY , "}
        self.assertEqual({"ZHIPU_API_KEY", agent_env.PASS_VARIABLE}, set(agent_env.scrubbed(env)))
        self.assertEqual(["GITHUB_TOKEN"], agent_env.withheld(env))

    def test_runner_executed_test_commands_get_the_scrubbed_environment(self):
        # Credential scrubbing does not depend on whether this host needs the
        # separately tested private 'python' alias shim.
        with mock.patch.object(verify.shutil, "which", return_value="/usr/bin/python"):
            environment = verify.test_environment(Path("/tree"), {"PATH": "/usr/bin", "GH_TOKEN": "t"})
        self.assertNotIn("GH_TOKEN", environment)
        self.assertEqual("/usr/bin", environment["PATH"])

    def test_git_repository_variables_are_withheld_without_secret_redaction_or_auth_hint(self):
        import autocode_provider_env as provider_env
        import autocode_util as util

        env = {"PATH": "/usr/bin", **{name: "/repo/.git" for name in util.GIT_REPOSITORY_VARIABLES}}
        env[agent_env.PASS_VARIABLE] = ",".join(util.GIT_REPOSITORY_VARIABLES)
        for name in util.GIT_REPOSITORY_VARIABLES:
            self.assertFalse(agent_env.is_secret(name, "/repo/.git"))
        self.assertEqual(sorted(util.GIT_REPOSITORY_VARIABLES), agent_env.withheld(env))
        self.assertEqual(
            {"PATH": "/usr/bin", agent_env.PASS_VARIABLE: env[agent_env.PASS_VARIABLE]}, agent_env.scrubbed(env)
        )
        self.assertEqual("", provider_env.withheld_hint(list(util.GIT_REPOSITORY_VARIABLES)))

    def test_outer_caller_marker_is_withheld_without_secret_redaction_or_auth_hint(self):
        import autocode_provider_env as provider_env

        for name in ("AUTOCODE_CALLER", "autocode_caller"):
            with self.subTest(spelling=name):
                env = {"PATH": "/usr/bin", name: "agent-step", agent_env.PASS_VARIABLE: name}
                self.assertFalse(agent_env.is_secret(name, env[name]))
                self.assertEqual([name], agent_env.withheld(env))
                self.assertEqual({"PATH": "/usr/bin", agent_env.PASS_VARIABLE: name}, agent_env.scrubbed(env))
                self.assertEqual("", provider_env.withheld_hint([name]))

    def test_scratch_replay_strips_outer_caller_and_tokens_while_keeping_explicit_command_override(self):
        import os
        import shlex
        import subprocess
        import tempfile

        import autocode_check_replay as check_replay

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "repo"
            workspace.mkdir()
            (workspace / "test_ok.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n"
            )
            subprocess.run(["git", "init", "-q", str(workspace)], check=True)
            subprocess.run(["git", "-C", str(workspace), "add", "test_ok.py"], check=True)
            subprocess.run(
                ["git", "-C", str(workspace), "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", "init"],
                check=True,
            )
            rev = subprocess.run(
                ["git", "-C", str(workspace), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            ).stdout.strip()
            run_dir = workspace / ".autocode" / "runs" / "r1"
            run_dir.mkdir(parents=True)
            py = shlex.quote(sys.executable)
            unset_check = (
                f'{py} -c \'import os, sys; sys.exit(0 if os.environ.get("AUTOCODE_CALLER") is None '
                'and os.environ.get("AUTOCODE_EXPECTED_RECOVERY_TOKEN") is None else 1)\''
            )
            override_check = (
                f"AUTOCODE_CALLER=custom {py} -c 'import os, sys; "
                'sys.exit(0 if os.environ.get("AUTOCODE_CALLER") == "custom" '
                'and os.environ.get("AUTOCODE_EXPECTED_RECOVERY_TOKEN") is None else 1)\''
            )
            checks = [
                {"command": unset_check, "exit_code": 0, "evidence_ref": "event:1"},
                {"command": override_check, "exit_code": 0, "evidence_ref": "event:2"},
            ]
            record = {"output": str(run_dir / "tester-01.json"), "source_revision": rev}
            with mock.patch.dict(
                os.environ,
                {"AUTOCODE_CALLER": "agent-step", "AUTOCODE_EXPECTED_RECOVERY_TOKEN": "tok-outer"},
            ):
                result = check_replay.replay(checks, workspace, run_dir, record, verify.scratch_run)
            self.assertEqual("PASS", result["verdict"])


class ProviderEnvironmentTests(unittest.TestCase):
    """A real CLI run: the provider process never receives the withheld variables."""

    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def record_provider_environment(self):
        bin_dir = self.root / "fixture-bin"
        (bin_dir / "codex").rename(bin_dir / "codex-fixture")
        wrapper = bin_dir / "codex"
        wrapper.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            "if sys.argv[1:2] == ['exec']:  # a role launch, not the runner's own login check\n"
            "    with open(os.environ['AUTOCODE_TEST_ENV_LOG'], 'a') as log:\n"
            "        log.write(json.dumps(sorted(os.environ)) + '\\n')\n"
            "fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'codex-fixture')\n"
            "os.execv(sys.executable, [sys.executable, fixture, *sys.argv[1:]])\n"
        )
        wrapper.chmod(0o755)
        log = self.root / "provider-env.jsonl"
        self.env["AUTOCODE_TEST_ENV_LOG"] = str(log)
        return log

    def test_provider_launches_without_credentials_unless_passed_through(self):
        log = self.record_provider_environment()
        self.env.update(
            {
                "AUTOCODE_FIXTURE_MODE": "no-human",
                "GITHUB_TOKEN": "fixture-token",
                "FIXTURE_DB_PASSWORD": "fixture-password",
                "FIXTURE_API_KEY": "fixture-key",
                agent_env.PASS_VARIABLE: "FIXTURE_API_KEY",
            }
        )
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        _, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        launches = [set(json.loads(line)) for line in log.read_text().splitlines()]
        self.assertTrue(launches)
        for names in launches:
            self.assertNotIn("GITHUB_TOKEN", names)
            self.assertNotIn("FIXTURE_DB_PASSWORD", names)
            self.assertIn("FIXTURE_API_KEY", names)
        stage = next(row for row in state["stages"] if row.get("stage") == "builder")
        self.assertIn("GITHUB_TOKEN", stage["withheld_env"])
        self.assertNotIn("FIXTURE_API_KEY", stage["withheld_env"])

    def test_supervised_stage_strips_outer_caller_and_tokens_while_keeping_stage_marker(self):
        log = self.record_provider_environment()
        self.env.update(
            {
                "AUTOCODE_FIXTURE_MODE": "no-human",
                "AUTOCODE_CALLER": "agent-step",
                "AUTOCODE_EXPECTED_RECOVERY_TOKEN": "tok-outer",
            }
        )
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        _, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        launches = [set(json.loads(line)) for line in log.read_text().splitlines()]
        self.assertTrue(launches)
        for names in launches:
            self.assertIn("AUTOCODE_STAGE", names)
            self.assertNotIn("AUTOCODE_CALLER", names)
            self.assertNotIn("AUTOCODE_EXPECTED_RECOVERY_TOKEN", names)


if __name__ == "__main__":
    unittest.main()
