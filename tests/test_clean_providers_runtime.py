"""Track B1 Step 3 adversarial proof suite: env membrane, process custody, and all 6 concrete adapters.

Exercises REAL subprocess shims and OS process groups (zero LLM calls, zero ``tools/`` imports):
1. Environment scrubbing parity vs legacy ``autocode_agent_env`` + controller-token bypass resistance
   + atomic ``GIT_CONFIG_*`` withholding + publish-guard last-match-wins denials.
2. Process-group custody: verified descendant reaping on timeout AND ``SIGTERM``-ignoring
   orphaned grandchild reaping via ``SIGKILL`` escalation.
3. Codex sandbox containment: version gate (>= 0.160.0), symlink rejection, hardlink rejection,
   path traversal rejection.
4. All 6 concrete CLI backend adapters (``claude``, ``codex``, ``agy``, ``gemini``, ``opencode``,
   ``kilocode``) via real executable shim CLIs: login checks, forbidden billing env refusals,
   secret scrubbing verified inside the child process, command construction, JSONL usage &
   quota detection, ``CheckerModelPolicy``, and subscription discovery.
5. End-to-end integration of concrete ``default_registry()`` + Tier 1A ``choose_quota_failover()``.
"""

from __future__ import annotations

import importlib
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import ModuleType

import autocode_agent_env as legacy_agent_env
import autocode_publish_guard as legacy_publish_guard
import psutil

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
CLEAN_PACKAGE_ROOT = SRC_DIR / "autocode"

_STASHED_AUTOCODE: dict[str, ModuleType] = {}
_ADDED_SRC_PATH = False
_PROVIDERS: ModuleType | None = None


def setUpModule() -> None:
    global _ADDED_SRC_PATH, _PROVIDERS
    _STASHED_AUTOCODE.clear()
    for mod_name in list(sys.modules):
        if mod_name == "autocode" or mod_name.startswith("autocode."):
            _STASHED_AUTOCODE[mod_name] = sys.modules.pop(mod_name)
    src_str = str(SRC_DIR)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
        _ADDED_SRC_PATH = True
    elif sys.path[0] != src_str:
        sys.path.remove(src_str)
        sys.path.insert(0, src_str)
    _PROVIDERS = importlib.import_module("autocode.providers")
    origin = Path(str(_PROVIDERS.__file__)).resolve()
    if CLEAN_PACKAGE_ROOT.resolve() not in origin.parents:
        raise AssertionError(f"Expected src/autocode/providers, got {origin}")


def tearDownModule() -> None:
    global _ADDED_SRC_PATH, _PROVIDERS
    for mod_name in list(sys.modules):
        if mod_name == "autocode" or mod_name.startswith("autocode."):
            sys.modules.pop(mod_name, None)
    sys.modules.update(_STASHED_AUTOCODE)
    _STASHED_AUTOCODE.clear()
    src_str = str(SRC_DIR)
    if _ADDED_SRC_PATH and src_str in sys.path:
        sys.path.remove(src_str)
        _ADDED_SRC_PATH = False
    _PROVIDERS = None


def _prov() -> ModuleType:
    assert _PROVIDERS is not None
    return _PROVIDERS


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class EnvMembraneAndPublishGuardTests(unittest.TestCase):
    """Prove credential scrubbing, controller-token lockout, atomic GIT_CONFIG, and publish denials."""

    def test_scrub_env_parity_with_legacy_and_controller_token_bypass_resistance(self) -> None:
        p = _prov()
        sample_env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/tmp/user",
            "HTTPS_PROXY": "http://proxy.internal:8080",
            "AUTOCODE_HOME": "/tmp/autocode-home",
            "OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX": "64000",
            "MAX_THINKING_TOKENS": "16000",
            # Secrets that MUST be withheld:
            "OPENAI_API_KEY": "sk-secret",
            "ANTHROPIC_API_KEY": "sk-ant-secret",
            "GH_TOKEN": "ghp_secret",
            "SSH_AUTH_SOCK": "/tmp/ssh.sock",
            "AZURE_CLIENT_SECRET": "az-secret",
            "MYAPIKEY": "raw-key",
            "DATABASE_URL": "postgres://admin:supersecret@db.local:5432/app",
            # Runner-only & controller tokens that MUST NEVER pass even via AUTOCODE_PASS_ENV:
            "AUTOCODE_APPROVE_GOAL_TOKEN": "ctrl-approve-123",
            "AUTOCODE_RESOLVER_TOKEN": "ctrl-resolver-456",
            "AUTOCODE_COORDINATION_TOKEN": "ctrl-coord-789",
            "AUTOCODE_CALLER": "ide",
            "AUTOCODE_SOURCE_HOST": "1",
            "GIT_DIR": "/tmp/outer/.git",
            # Explicit pass-through attempt including both a user var and a controller token!
            "CUSTOM_SERVICE_TOKEN": "explicit-user-val",
            "AUTOCODE_PASS_ENV": "CUSTOM_SERVICE_TOKEN,AUTOCODE_APPROVE_GOAL_TOKEN,GIT_DIR",
        }
        clean = p.scrub_env(sample_env)
        legacy = legacy_agent_env.scrubbed(sample_env)
        self.assertEqual(legacy, clean)

        # Verify exact invariants explicitly.
        self.assertEqual("64000", clean["OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"])
        self.assertEqual("16000", clean["MAX_THINKING_TOKENS"])
        self.assertEqual("http://proxy.internal:8080", clean["HTTPS_PROXY"])
        self.assertEqual("/tmp/autocode-home", clean["AUTOCODE_HOME"])
        self.assertEqual("explicit-user-val", clean["CUSTOM_SERVICE_TOKEN"])
        for forbidden in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GH_TOKEN",
            "SSH_AUTH_SOCK",
            "AZURE_CLIENT_SECRET",
            "MYAPIKEY",
            "DATABASE_URL",
            "AUTOCODE_APPROVE_GOAL_TOKEN",
            "AUTOCODE_RESOLVER_TOKEN",
            "AUTOCODE_COORDINATION_TOKEN",
            "AUTOCODE_CALLER",
            "AUTOCODE_SOURCE_HOST",
            "GIT_DIR",
        ):
            self.assertNotIn(forbidden, clean, f"{forbidden} leaked into scrubbed child env!")

        # Credential hint names ONLY user secrets — never controller/runner vars, never secret values.
        hint = p.withheld_credential_hint(p.withheld_env_names(sample_env))
        self.assertIn("GH_TOKEN", hint)
        self.assertIn("OPENAI_API_KEY", hint)
        self.assertNotIn("AUTOCODE_APPROVE_GOAL_TOKEN", hint)
        self.assertNotIn("GIT_DIR", hint)
        self.assertNotIn("sk-secret", hint)
        self.assertNotIn("ghp_secret", hint)

    def test_git_config_group_withheld_or_kept_atomically(self) -> None:
        p = _prov()
        benign = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "gc.auto",
            "GIT_CONFIG_VALUE_0": "0",
        }
        self.assertEqual(benign, p.scrub_env(benign))

        secret_git = {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "gc.auto",
            "GIT_CONFIG_VALUE_0": "0",
            "GIT_CONFIG_KEY_1": "url.https://u:pw@github.com/.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://user:pass@github.com/",
        }
        cleaned = p.scrub_env(secret_git)
        self.assertEqual({}, cleaned)

    def test_publish_guard_denials_last_match_wins_and_legacy_parity(self) -> None:
        p = _prov()
        existing = {"git push": "allow", "gh pr merge *": "allow", "*": "allow"}
        clean_map = p.bash_publish_denials(existing)
        legacy_map = legacy_publish_guard.bash_permission(existing)
        self.assertEqual(legacy_map, clean_map)
        # Last-match-wins: denials must appear AFTER wildcard "*" and after previous allows.
        keys = list(clean_map.keys())
        self.assertLess(keys.index("*"), keys.index("git push"))
        self.assertEqual("deny", clean_map["git push"])
        self.assertEqual("deny", clean_map["git push *"])
        self.assertEqual("deny", clean_map["gh pr merge"])
        # Already fully denied stays unchanged.
        self.assertEqual({"*": "deny"}, p.bash_publish_denials({"*": "deny"}))
        # Claude rules include publish + git history denials.
        claude_rules = p.claude_disallowed_publish_rules()
        self.assertIn("Bash(git push:*)", claude_rules)
        self.assertIn("Bash(gh issue comment:*)", claude_rules)
        self.assertIn("Bash(git commit:*)", claude_rules)


class ProcessCustodyAndSandboxContainmentTests(unittest.TestCase):
    """Real OS process-group custody, grandchild reaping, and Codex sandbox alias refusal."""

    def test_timeout_reaps_both_child_and_background_grandchild(self) -> None:
        p = _prov()
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "grandchild.pid"
            script = (
                "import pathlib, subprocess, sys, time\n"
                f"gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(gc.pid), encoding='utf-8')\n"
                "print('started', flush=True)\n"
                "time.sleep(30)\n"
            )
            receipt = p.run_managed_command(
                [sys.executable, "-c", script],
                cwd=tmp,
                timeout_seconds=0.4,
                grace_seconds=0.15,
            )
            self.assertTrue(receipt.timed_out)
            self.assertTrue(pid_file.is_file(), "child should have spawned grandchild before timeout")
            gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
            # Give the OS a tiny moment to finalize process table cleanup.
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and psutil.pid_exists(gc_pid):
                try:
                    if psutil.Process(gc_pid).status() == psutil.STATUS_ZOMBIE:
                        break
                except psutil.NoSuchProcess:
                    break
                time.sleep(0.02)
            alive = psutil.pid_exists(gc_pid)
            if alive:
                try:
                    alive = psutil.Process(gc_pid).status() != psutil.STATUS_ZOMBIE
                except psutil.NoSuchProcess:
                    alive = False
            self.assertFalse(alive, f"grandchild PID {gc_pid} survived timeout reaping!")

    def test_sigterm_ignoring_orphan_grandchild_is_sigkilled_after_leader_exits(self) -> None:
        """Adversarial custody proof: leader exits after spawning a SIGTERM-ignoring grandchild."""
        p = _prov()
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "stubborn.pid"
            grandchild_code = (
                "import pathlib, signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(__import__('os').getpid()), encoding='utf-8')\n"
                "time.sleep(30)\n"
            )
            leader_code = (
                "import pathlib, subprocess, sys, time\n"
                f"subprocess.Popen([sys.executable, '-c', {grandchild_code!r}], "
                "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                f"deadline = time.monotonic() + 2.0\n"
                f"while time.monotonic() < deadline and not pathlib.Path({str(pid_file)!r}).is_file():\n"
                "    time.sleep(0.02)\n"
            )
            receipt = p.run_managed_command(
                [sys.executable, "-c", leader_code],
                cwd=tmp,
                timeout_seconds=5.0,
                grace_seconds=0.15,
            )
            self.assertFalse(receipt.timed_out)
            self.assertEqual(0, receipt.exit_code)
            self.assertTrue(pid_file.is_file())
            stubborn_pid = int(pid_file.read_text(encoding="utf-8").strip())
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and psutil.pid_exists(stubborn_pid):
                try:
                    if psutil.Process(stubborn_pid).status() == psutil.STATUS_ZOMBIE:
                        break
                except psutil.NoSuchProcess:
                    break
                time.sleep(0.02)
            alive = psutil.pid_exists(stubborn_pid)
            if alive:
                try:
                    alive = psutil.Process(stubborn_pid).status() != psutil.STATUS_ZOMBIE
                except psutil.NoSuchProcess:
                    alive = False
            self.assertFalse(alive, f"SIGTERM-ignoring orphan PID {stubborn_pid} leaked after leader exit!")

    def test_codex_sandbox_version_and_alias_containment(self) -> None:
        p = _prov()
        self.assertEqual((0, 160, 0), p.check_codex_sandbox_version("codex-cli 0.160.0"))
        self.assertEqual((0, 175, 2), p.check_codex_sandbox_version("codex-cli 0.175.2-beta.1"))
        with self.assertRaises(RuntimeError):
            p.check_codex_sandbox_version("codex-cli 0.159.9")
        with self.assertRaises(RuntimeError):
            p.check_codex_sandbox_version("unknown")

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "repo"
            ws.mkdir()
            (ws / "secret.txt").write_text("do not overwrite", encoding="utf-8")
            report_dir = ws / ".autocode" / "reports"
            report_dir.mkdir(parents=True)
            clean_report = report_dir / "out.json"
            clean_report.write_text("{}", encoding="utf-8")

            # Clean paths pass both readonly and workspace-write.
            self.assertEqual(
                ["--ignore-user-config", "--sandbox", "read-only"],
                p.codex_sandbox_args(readonly=True, workspace=ws, report_path=clean_report),
            )
            self.assertEqual(
                ["--ignore-user-config", "--sandbox", "workspace-write"],
                p.codex_sandbox_args(readonly=False, workspace=ws),
            )

            # Symlink report MUST be rejected.
            sym_report = report_dir / "sym.json"
            sym_report.symlink_to(ws / "secret.txt")
            with self.assertRaises(ValueError):
                p.codex_sandbox_args(readonly=True, workspace=ws, report_path=sym_report)

            # Hard-linked report MUST be rejected.
            hl_report = report_dir / "hardlink.json"
            os.link(ws / "secret.txt", hl_report)
            with self.assertRaises(ValueError):
                p.codex_sandbox_args(readonly=True, workspace=ws, report_path=hl_report)

            # Traversal MUST be rejected.
            with self.assertRaises(ValueError):
                p.check_safe_operational_path(ws, ws / ".." / "escape.json")


class SixConcreteBackendAdaptersTests(unittest.TestCase):
    """End-to-end subprocess proof of all 6 approved CLI adapters + Tier 1A failover integration."""

    def test_agy_retries_transient_catalog_timeout_without_treating_it_as_signout(self) -> None:
        from dataclasses import replace
        from unittest.mock import patch

        p = _prov()
        agy = p.AgyBackend()
        timeout = p.ProcessReceipt(("agy", "models"), ".", 1, None, 1, True, False, 30, "", "")
        good = p.ProcessReceipt(
            ("agy", "models"), ".", 1, None, 0, False, False, 1, "claude-opus-5-5-high  Claude Opus 5.5 (High)", ""
        )
        with patch.object(agy, "_run_probe", side_effect=[timeout, good]) as probe:
            self.assertIn("claude-opus-5-5", agy.available_models())
            self.assertEqual(2, probe.call_count)
        with patch.object(agy, "_run_probe", side_effect=[timeout, timeout]) as probe:
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                agy.available_models()
            self.assertEqual(2, probe.call_count)

        for role in ("plan_reviewer", "verifier", "builder"):
            req = p.RunRequest(
                role=role,
                route=p.RouteSpec("agy", "claude-opus-5-5", reasoning_effort="high"),
                workspace=self.ws,
                prompt="review",
                readonly=role != "builder",
            )
            with self.subTest(role=role), patch.object(agy, "_run_probe", side_effect=[timeout, timeout]) as probe:
                result = agy.run(req)
                self.assertTrue(result.timed_out)
                self.assertFalse(result.auth_failed)
                self.assertNotEqual(0, result.exit_code)
                self.assertIn("agy models", result.error_message)
                self.assertEqual(2, probe.call_count)
            with patch.object(agy, "_run_probe", return_value=good):
                with self.assertRaisesRegex(RuntimeError, "does not serve"):
                    agy.run(replace(req, route=p.RouteSpec("agy", "unlisted")))

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="autocode-b1-adapters-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.bindir = self.root / "bin"
        self.bindir.mkdir()
        self.ws = self.root / "workspace"
        self.ws.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.base_env = {
            "PATH": f"{self.bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(self.home),
            "GEMINI_CLI_HOME": str(self.home),
            "GH_TOKEN": "ghp_must_be_scrubbed",
            "AGY_LOG_FILE": "/tmp/should-be-stripped.log",
            "AUTOCODE_APPROVE_GOAL_TOKEN": "ctrl_must_be_scrubbed",
            "AUTOCODE_SECOND_VENDOR": "",
        }
        self._install_all_six_shims()

    def _install_all_six_shims(self) -> None:
        # 1. claude shim
        _write_executable(
            self.bindir / "claude",
            """
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.332 (Claude Code)")
    sys.exit(0)
if args == ["auth", "status", "--json"]:
    mode = os.environ.get("SHIM_CLAUDE_MODE", "sub")
    if mode == "out":
        print(json.dumps({"loggedIn": False}))
    elif mode == "api":
        print(json.dumps({"loggedIn": True, "authMethod": "api-key"}))
    else:
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}))
    sys.exit(0)
if os.environ.get("SHIM_CLAUDE_QUOTA") == "1":
    print("Error: weekly cap reached", file=sys.stderr)
    sys.exit(1)
prompt = sys.stdin.read()
assert "GH_TOKEN" not in os.environ, "GH_TOKEN leaked!"
assert "AUTOCODE_APPROVE_GOAL_TOKEN" not in os.environ, "controller token leaked!"
print(json.dumps({"type": "result", "usage": {"input_tokens": 120, "output_tokens": 45, "cache_read_input_tokens": 30}, "total_cost_usd": 0.012, "argv": args, "prompt_len": len(prompt)}))
""",
        )

        # 2. codex shim
        _write_executable(
            self.bindir / "codex",
            """
import json, os, pathlib, sys
args = sys.argv[1:]
if args == ["--version"]:
    print(os.environ.get("SHIM_CODEX_VERSION", "codex-cli 0.165.0"))
    sys.exit(0)
if args == ["login", "status"]:
    print(os.environ.get("SHIM_CODEX_LOGIN", "Logged in using ChatGPT"))
    sys.exit(0)
if args == ["debug", "models"]:
    print(json.dumps({"models": [
        {"slug": "gpt-6.2-astra", "visibility": "list"},
        {"slug": "gpt-6.2-sol", "visibility": "list"},
        {"slug": "gpt-6.1-terra", "visibility": "list"},
        {"slug": "gpt-secret-hidden", "visibility": "hide"},
    ]}))
    sys.exit(0)
if "-o" in args:
    out_path = pathlib.Path(args[args.index("-o") + 1])
    out_path.write_text(json.dumps({"ok": True}), encoding="utf-8")
assert "GH_TOKEN" not in os.environ, "GH_TOKEN leaked!"
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 200, "output_tokens": 80, "cached_input_tokens": 50}}))
""",
        )

        # 3. agy shim (real `agy models` effort-suffixed text format with spinner CR!)
        _write_executable(
            self.bindir / "agy",
            """
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("1.5.27")
    sys.exit(0)
if args == ["models"]:
    print(
        "\\rFetching models...\\rgemini-4-neon-low\\n"
        "gemini-4-neon-medium\\n"
        "gemini-4-neon-high\\n"
        "gemini-4-neon-xhigh\\n"
        "gemini-4-carbon-low\\n"
        "gemini-4-carbon-medium\\n"
        "gemini-4-carbon-high\\n"
        "gemini-4-hydrogen-low\\n"
        "gemini-4-hydrogen-medium\\n"
        "gemini-4-hydrogen-high\\n"
        "gemini-4-hydrogen-xhigh\\n"
        "gemini-pro-orchestrator\\n"
        "auto\\n"
    )
    sys.exit(0)
assert "GH_TOKEN" not in os.environ, "GH_TOKEN leaked!"
assert "AGY_LOG_FILE" not in os.environ, "AGY_LOG_FILE leaked!"
scenario = os.environ.get("SHIM_AGY_SCENARIO", "ok")
if scenario == "success_with_429_and_rate_limit_prose":
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Implemented rate limit guard and checked quota exceeded path in 0.429s."}}))
    print(json.dumps({"event": "result", "result": {"status": "success", "usage": {"input_tokens": 1429, "cache_read_tokens": 429, "output_tokens": 429}}}))
    sys.exit(0)
if scenario == "nonzero_with_jsonl_rate_limit_only":
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "output": "rate limit test fixture"}}))
    print("SyntaxError: unexpected token", file=sys.stderr)
    sys.exit(1)
if scenario == "stream_error_quota":
    print(json.dumps({"event": "error", "error": {"message": "RESOURCE_EXHAUSTED: weekly cap"}}))
    sys.exit(0)
if scenario == "stderr_http_429":
    print("HTTP 429 Too Many Requests", file=sys.stderr)
    sys.exit(1)
if scenario == "structured_code_429_followed_by_generic":
    print(json.dumps({"event": "error", "error": {"code": 429, "message": "Request failed"}}))
    print(json.dumps({"event": "result", "result": {"status": "error", "error": {"message": "turn aborted"}}}))
    sys.exit(1)
if scenario == "structured_auth_401":
    print(json.dumps({"type": "error", "error": {"code": 401, "type": "authentication_error", "message": "Token expired"}}))
    sys.exit(1)
if scenario == "silent_zero_exit":
    print(json.dumps({"event": "result", "result": {"status": "success", "usage": {"input_tokens": 10, "output_tokens": 0}}}))
    sys.exit(0)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 90, "output_tokens": 30}, "argv": args}))
""",
        )

        # 4. gemini shim (+ Google oauth-personal creds in GEMINI_CLI_HOME)
        gemini_dir = self.home / ".gemini"
        gemini_dir.mkdir(parents=True)
        (gemini_dir / "settings.json").write_text(
            json.dumps({"security": {"auth": {"selectedType": "oauth-personal"}}}),
            encoding="utf-8",
        )
        (gemini_dir / "oauth_creds.json").write_text('{"access_token": "stub"}', encoding="utf-8")
        _write_executable(
            self.bindir / "gemini",
            """
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("0.71.0")
    sys.exit(0)
assert "GH_TOKEN" not in os.environ, "GH_TOKEN leaked!"
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 20}, "argv": args}))
""",
        )

        # 5. opencode shim
        _write_executable(
            self.bindir / "opencode",
            """
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("1.18.33")
    sys.exit(0)
if args == ["auth", "list"]:
    mode = os.environ.get("SHIM_OPENCODE_MODE", "multi")
    if mode == "only_unsafe":
        print("\\x1b[32m●\\x1b[0m Anthropic api\\n● Google oauth\\n● OpenAI oauth\\n")
    else:
        print("\\x1b[32m●\\x1b[0m Z.AI Coding Plan api\\n● Cursor oauth\\n● OpenAI oauth\\n● Anthropic api\\n● OpenCode Zen api\\n")
    sys.exit(0)
if args == ["models"]:
    print("zai-coding-plan/glm-5.3\\ncursor-acp/gpt-6-sol\\ncursor-acp/auto\\nopenai/gpt-6-sol\\nanthropic/claude-opus-5-5\\nopencode/glm-5.3-flash-free\\ngoogle/gemini-3.5-pro\\n")
    sys.exit(0)
assert "GH_TOKEN" not in os.environ, "GH_TOKEN leaked!"
print(json.dumps({"type": "step_finish", "usage": {"input_tokens": 70, "output_tokens": 25}, "cost_usd": 0.0}))
""",
        )

        # 6. kilo shim
        _write_executable(
            self.bindir / "kilo",
            """
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("1.2.3")
    sys.exit(0)
if args == ["auth", "list"]:
    mode = os.environ.get("SHIM_KILO_MODE", "multi")
    if mode == "only_gateway":
        print("● Kilo Gateway oauth\\n● Anthropic api\\n")
    else:
        print("● Alibaba Token Plan api\\n● Zhipu AI Coding Plan api\\n● Kilo Gateway oauth\\n● Anthropic api\\n")
    sys.exit(0)
if args == ["models"]:
    print("alibaba-token-plan/qwen3.8-max\\nzhipuai-coding-plan/glm-5.3\\nkilo/openai/gpt-6-sol\\nanthropic/claude-opus-5-5\\n")
    sys.exit(0)
assert "GH_TOKEN" not in os.environ, "GH_TOKEN leaked!"
if os.environ.get("SHIM_KILO_MODE") == "empty":
    for reason in ("tool-calls", "length"):
        print(json.dumps({"type": "step_finish", "part": {"reason": reason, "tokens": {"reasoning": 120, "output": 0}}}))
    sys.exit(0)
print(json.dumps({"type": "step_finish", "usage": {"input_tokens": 60, "output_tokens": 20}}))
""",
        )

    def test_all_six_backends_default_registry_login_identity_and_run(self) -> None:
        p = _prov()
        reg = p.default_registry(env=self.base_env)
        self.assertEqual(p.APPROVED_BACKENDS, reg.names())
        with self.assertRaises(p.RetiredBackendError):
            reg.get("direct")
        with self.assertRaises(p.RetiredBackendError):
            reg.get("autocode")

        # 1. Claude: subscription ok, API key refused, project settings drift detected, run scrubs env & parses usage.
        claude = reg.get("claude")
        assert isinstance(claude, p.ClaudeBackend)
        self.assertTrue(claude.login_check(self.ws).signed_in)
        id1 = claude.local_settings(self.ws)
        (self.ws / ".claude").mkdir()
        (self.ws / ".claude" / "settings.json").write_text('{"model": "opus"}', encoding="utf-8")
        id2 = claude.local_settings(self.ws)
        self.assertNotEqual(id1.config_sha256, id2.config_sha256)

        req_claude = p.RunRequest(
            role="plan_reviewer",
            route=p.RouteSpec("claude", "claude-fable-5-2", reasoning_effort="high"),
            workspace=self.ws,
            prompt="review plan",
            readonly=True,
        )
        cmd_claude = claude.build_command(req_claude)
        self.assertIn("plan", cmd_claude)
        self.assertTrue(any("Bash(git push:*)" in part for part in cmd_claude))
        res_claude = claude.run(req_claude)
        self.assertEqual(0, res_claude.exit_code)
        self.assertEqual((150, 45, 30), (res_claude.input_tokens, res_claude.output_tokens, res_claude.cached_tokens))
        self.assertAlmostEqual(0.012, res_claude.cost_usd or 0.0)
        self.assertFalse(res_claude.quota_exceeded)

        # Negative controls on Claude: API key in env, API-key login, quota hit.
        claude_bad_env = p.ClaudeBackend(env={**self.base_env, "ANTHROPIC_API_KEY": "sk-ant-leak"})
        with self.assertRaises(RuntimeError):
            claude_bad_env.login_check(self.ws)
        claude_api_login = p.ClaudeBackend(env={**self.base_env, "SHIM_CLAUDE_MODE": "api"})
        self.assertFalse(claude_api_login.login_check(self.ws).signed_in)
        claude_quota = p.ClaudeBackend(env={**self.base_env, "SHIM_CLAUDE_QUOTA": "1"})
        q_res = claude_quota.run(req_claude)
        self.assertEqual(1, q_res.exit_code)
        self.assertTrue(q_res.quota_exceeded)

        # 2. Codex: ChatGPT login ok, hidden model excluded, sandbox report file written, old version/env refused.
        codex = reg.get("codex")
        assert isinstance(codex, p.CodexBackend)
        codex_status = codex.login_check(self.ws)
        self.assertTrue(codex_status.signed_in)
        self.assertIn("gpt-6.2-sol", codex_status.models)
        self.assertNotIn("gpt-secret-hidden", codex_status.models)
        report_path = self.root / "codex-report.json"
        res_codex = codex.run(
            p.RunRequest(
                role="verifier",
                route=p.RouteSpec("codex", "gpt-6.2-sol", reasoning_effort="medium"),
                workspace=self.ws,
                prompt="verify diff",
                report_path=report_path,
                readonly=True,
            )
        )
        self.assertEqual(0, res_codex.exit_code)
        self.assertEqual(report_path, res_codex.report_path)
        self.assertEqual((200, 80, 50), (res_codex.input_tokens, res_codex.output_tokens, res_codex.cached_tokens))
        with self.assertRaises(RuntimeError):
            p.CodexBackend(env={**self.base_env, "OPENAI_API_KEY": "sk-bad"}).login_check(self.ws)
        with self.assertRaises(RuntimeError):
            p.CodexBackend(env={**self.base_env, "SHIM_CODEX_VERSION": "codex-cli 0.150.0"}).login_check(self.ws)

        # 3. Agy: collapses effort-suffixed slugs into base models + efforts, strips routers & AGY_LOG_FILE,
        # refuses modelProvider='gemini', satisfies CheckerModelPolicy, runs cleanly.
        agy = reg.get("agy")
        assert isinstance(agy, p.AgyBackend)
        self.assertIsInstance(agy, p.CheckerModelPolicy)
        agy_status = agy.login_check(self.ws)
        self.assertTrue(agy_status.signed_in)
        self.assertIn("gemini-4-neon", agy_status.models)
        self.assertNotIn("gemini-4-neon-high", agy_status.models)
        self.assertEqual(("low", "medium", "high"), agy.available_models(self.ws)["gemini-4-carbon"])
        self.assertEqual(("low", "medium", "high", "xhigh"), agy.available_models(self.ws)["gemini-4-neon"])
        self.assertNotIn("gemini-pro-orchestrator", agy_status.models)
        self.assertNotIn("auto", agy_status.models)
        self.assertEqual(
            "gemini-4-neon", agy.checker_models(["gemini-4-hydrogen", "gemini-4-neon", "claude-opus-5-5"])["verifier"]
        )
        self.assertTrue(agy.older_than_builder("gemini-3.5-pro"))
        self.assertFalse(agy.older_than_builder("gemini-4-neon"))
        res_agy = agy.run(
            p.RunRequest(
                role="architect",
                route=p.RouteSpec("agy", "gemini-4-carbon", reasoning_effort="high"),
                workspace=self.ws,
                prompt="draft plan",
                readonly=True,
            )
        )
        self.assertEqual(0, res_agy.exit_code)
        self.assertEqual(90, res_agy.input_tokens)
        # Negative control: modelProvider='gemini' in antigravity-cli settings.json MUST be refused.
        bad_home = self.root / "bad-agy-home"
        (bad_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (bad_home / ".gemini" / "antigravity-cli" / "settings.json").write_text(
            json.dumps({"modelProvider": "gemini"}), encoding="utf-8"
        )
        with self.assertRaises(RuntimeError):
            p.AgyBackend(env={**self.base_env, "HOME": str(bad_home)}).login_check(self.ws)

        # 4. Gemini: verifies oauth-personal + oauth_creds.json, satisfies CheckerModelPolicy, refuses API key.
        gemini = reg.get("gemini")
        assert isinstance(gemini, p.GeminiBackend)
        self.assertIsInstance(gemini, p.CheckerModelPolicy)
        self.assertTrue(gemini.login_check(self.ws).signed_in)
        self.assertTrue(gemini.older_than_builder("gemini-2.5-pro"))
        self.assertEqual(
            "gemini-3.5-pro", gemini.checker_models(["gemini-3.5-pro-preview", "gemini-3.5-pro"])["plan_reviewer"]
        )
        res_gem = gemini.run(
            p.RunRequest(
                role="verifier",
                route=p.RouteSpec("gemini", "gemini-2.5-pro"),
                workspace=self.ws,
                prompt="check",
                readonly=True,
            )
        )
        self.assertEqual(0, res_gem.exit_code)
        with self.assertRaises(RuntimeError):
            p.GeminiBackend(env={**self.base_env, "GEMINI_API_KEY": "bad"}).login_check(self.ws)

        # 5. OpenCode: discovers ONLY subscription routes in discover_subscriptions(), excludes pay-per-token & routers.
        opencode = reg.get("opencode")
        assert isinstance(opencode, p.OpenCodeBackend)
        self.assertTrue(opencode.login_check(self.ws).signed_in)
        oc_subs = opencode.discover_subscriptions(self.ws)
        oc_models = {c.model for c in oc_subs}
        self.assertEqual({"zai-coding-plan/glm-5.3", "cursor-acp/gpt-6-sol", "openai/gpt-6-sol"}, oc_models)
        self.assertNotIn("anthropic/claude-opus-5-5", oc_models)
        self.assertNotIn("opencode/glm-5.3-flash-free", oc_models)
        self.assertNotIn("cursor-acp/auto", oc_models)
        res_oc = opencode.run(
            p.RunRequest(
                role="builder",
                route=p.RouteSpec("opencode", "zai-coding-plan/glm-5.3", reasoning_effort="high"),
                workspace=self.ws,
                prompt="build",
            )
        )
        self.assertEqual(0, res_oc.exit_code)

        # 6. Kilo: discovers ONLY subscription routes via KILO_AUTH_ROUTES, excludes Kilo Gateway & Anthropic API.
        kilo = reg.get("kilocode")
        assert isinstance(kilo, p.KiloBackend)
        self.assertTrue(kilo.login_check(self.ws).signed_in)
        kilo_subs = kilo.discover_subscriptions(self.ws)
        kilo_models = {c.model for c in kilo_subs}
        self.assertEqual({"alibaba-token-plan/qwen3.8-max", "zhipuai-coding-plan/glm-5.3"}, kilo_models)
        self.assertNotIn("kilo/openai/gpt-6-sol", kilo_models)
        self.assertNotIn("anthropic/claude-opus-5-5", kilo_models)
        res_kilo = kilo.run(
            p.RunRequest(
                role="builder",
                route=p.RouteSpec("kilocode", "zhipuai-coding-plan/glm-5.3", reasoning_effort="high"),
                workspace=self.ws,
                prompt="build",
            )
        )
        self.assertEqual(0, res_kilo.exit_code)

    def test_end_to_end_concrete_registry_tier1a_failover_with_real_cli_shims(self) -> None:
        """Full concrete integration: real default_registry() shims + choose_quota_failover()."""
        p = _prov()
        roles = {
            "architect": p.RouteSpec(backend="agy", model="gemini-4-carbon"),
            "plan_reviewer": p.RouteSpec(backend="codex", model="gpt-6.2-astra"),
        }

        def discover_real(backend, workspace=None):
            if isinstance(backend, (p.OpenCodeBackend, p.KiloBackend)):
                return backend.discover_subscriptions(workspace)
            return []

        def which_in_env(env):
            import shutil

            return lambda exe: shutil.which(exe, path=env["PATH"])

        # Case A: claude signed in -> moves codex plan_reviewer to real ClaudeBackend!
        reg_a = p.default_registry(env=self.base_env)
        dec_a = p.choose_quota_failover(
            run_backend="agy",
            roles=roles,
            role="plan_reviewer",
            registry=reg_a,
            which=which_in_env(self.base_env),
            discover=discover_real,
            workspace=self.ws,
            environ=self.base_env,
        )
        self.assertFalse(dec_a.exhausted)
        assert dec_a.selected is not None
        self.assertEqual(("claude", "claude-fable-5-2"), (dec_a.selected.backend, dec_a.selected.model))
        assert dec_a.identity is not None
        self.assertEqual("claude", dec_a.identity.provider)

        # Case B1: claude logged out -> skips agy/gemini AND skips opencode openai/ (codex spent),
        # anthropic/ (API), opencode/ (Zen), and cursor-acp/auto (router); selects Cursor subscription first!
        env_b = {**self.base_env, "SHIM_CLAUDE_MODE": "out"}
        reg_b = p.default_registry(env=env_b)
        dec_b1 = p.choose_quota_failover(
            run_backend="agy",
            roles=roles,
            role="plan_reviewer",
            registry=reg_b,
            which=which_in_env(env_b),
            discover=discover_real,
            workspace=self.ws,
            environ=env_b,
        )
        self.assertFalse(dec_b1.exhausted)
        assert dec_b1.selected is not None
        self.assertEqual(("opencode", "cursor-acp/gpt-6-sol"), (dec_b1.selected.backend, dec_b1.selected.model))

        # Case B2: with Cursor subscription also dead -> moves cleanly to Z.AI Coding Plan (glm-5.3)!
        dec_b2 = p.choose_quota_failover(
            run_backend="agy",
            roles=roles,
            role="plan_reviewer",
            registry=reg_b,
            dead_accounts={"cursor-acp"},
            which=which_in_env(env_b),
            discover=discover_real,
            workspace=self.ws,
            environ=env_b,
        )
        self.assertFalse(dec_b2.exhausted)
        assert dec_b2.selected is not None
        self.assertEqual(("opencode", "zai-coding-plan/glm-5.3"), (dec_b2.selected.backend, dec_b2.selected.model))

        # Case C: claude logged out, opencode only has unsafe routes, kilo only has gateway/API -> STOPPED!
        env_c = {
            **self.base_env,
            "SHIM_CLAUDE_MODE": "out",
            "SHIM_OPENCODE_MODE": "only_unsafe",
            "SHIM_KILO_MODE": "only_gateway",
        }
        reg_c = p.default_registry(env=env_c)
        dec_c = p.choose_quota_failover(
            run_backend="agy",
            roles=roles,
            role="plan_reviewer",
            registry=reg_c,
            which=which_in_env(env_c),
            discover=discover_real,
            workspace=self.ws,
            environ=env_c,
        )
        self.assertTrue(dec_c.exhausted)
        self.assertIsNone(dec_c.selected)

    def test_real_cli_wire_protocols_agy_gemini_usage_and_stream_outcome(self) -> None:
        """Regression tests for real agy 1.5 / gemini 0.71 / codex / claude / opencode wire protocols."""
        p = _PROVIDERS
        assert p is not None
        reg = p.default_registry(env=self.base_env)
        agy = reg.get("agy")
        gemini = reg.get("gemini")

        # 1. Real agy flags: NO invalid --read-only; uses --disable-slash-commands + --dangerously-skip-permissions + --settings policy.
        req_ro = p.RunRequest(
            role="plan_reviewer",
            route=p.RouteSpec(backend="agy", model="gemini-4-hydrogen", reasoning_effort="low"),
            workspace=self.ws,
            prompt="hello world",
            readonly=True,
        )
        cmd = agy.build_command(req_ro)
        self.assertNotIn("--read-only", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertIn("--dangerously-skip-permissions", cmd)
        self.assertEqual("stream-json", cmd[cmd.index("--input-format") + 1])
        self.assertEqual("stream-json", cmd[cmd.index("--output-format") + 1])
        ro_policy = p.AgyBackend.policy_settings(readonly=True)
        rw_policy = p.AgyBackend.policy_settings(readonly=False)
        self.assertIn("write_file(*)", ro_policy["permissions"]["deny"])
        self.assertIn("mcp(*)", ro_policy["permissions"]["deny"])
        self.assertIn("command(*)", ro_policy["permissions"]["deny"])
        self.assertNotIn("command(*)", rw_policy["permissions"]["deny"])
        self.assertNotIn("write_file(*)", rw_policy["permissions"]["deny"])
        # Stdin wrapped as Antigravity NDJSON user event.
        envelope = json.loads(agy.format_stdin(req_ro))
        self.assertEqual({"event": "user", "message": {"content": "hello world"}}, envelope)

        # 2. Gemini schema sanitizer strips "" from enum arrays while documenting allowed values.
        sanitized = p.sanitize_gemini_schema(
            {
                "type": "object",
                "properties": {"note": {"type": "string", "enum": ["", "clean", "blocked"]}},
            }
        )
        self.assertNotIn("enum", sanitized["properties"]["note"])
        self.assertIn("clean, blocked", sanitized["properties"]["note"]["description"])

        # 3. Real Gemini CLI flags: headless -p "", --skip-trust, -e none, --approval-mode plan|yolo, GEMINI_CLI_NO_RELAUNCH=true.
        gem_env = gemini.child_env()
        self.assertEqual("true", gem_env["GEMINI_CLI_NO_RELAUNCH"])
        gem_ro = gemini.build_command(
            p.RunRequest(
                role="plan_reviewer",
                route=p.RouteSpec(backend="gemini", model="gemini-2.5-pro"),
                workspace=self.ws,
                prompt="check",
                readonly=True,
            )
        )
        self.assertIn("-p", gem_ro)
        self.assertEqual("plan", gem_ro[gem_ro.index("--approval-mode") + 1])
        gem_rw = gemini.build_command(
            p.RunRequest(
                role="builder",
                route=p.RouteSpec(backend="gemini", model="gemini-3.5-flash"),
                workspace=self.ws,
                prompt="edit",
                readonly=False,
            )
        )
        self.assertEqual("yolo", gem_rw[gem_rw.index("--approval-mode") + 1])

        # 4. Real multi-CLI usage & final-text extraction across agy, gemini, opencode/kilo, codex, claude.
        agy_stream = "\n".join(
            [
                json.dumps({"event": "init", "conversation_id": "conv-1"}),
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "success",
                            "structured_output": {"approved": True},
                            "usage": {"input_tokens": 15655, "cache_read_tokens": 11195, "output_tokens": 352},
                        },
                    }
                ),
            ]
        )
        self.assertEqual((26850, 352, 11195, None), p.parse_jsonl_usage(agy_stream))
        for field in ({"cost_usd": 0.25}, {"usage": {"total_cost_usd": 0.25}}):
            metered = json.dumps({"event": "result", "result": field})
            self.assertEqual(0.25, p.parse_jsonl_usage(metered)[3])
        agy_text, agy_err = p.extract_stream_outcome(agy_stream)
        self.assertEqual("", agy_err)
        self.assertEqual({"approved": True}, json.loads(agy_text))

        # Stream-level agy error must surface non-empty error.
        agy_fail = json.dumps({"event": "result", "result": {"status": "error", "error": {"message": "quota hit"}}})
        _, agy_fail_err = p.extract_stream_outcome(agy_fail)
        self.assertEqual("quota hit", agy_fail_err)

        gem_stream = "\n".join(
            [
                json.dumps({"type": "message", "role": "assistant", "content": "VERIFIED"}),
                json.dumps({"type": "result", "stats": {"input_tokens": 400, "cached": 120, "output_tokens": 25}}),
            ]
        )
        self.assertEqual((400, 25, 120, None), p.parse_jsonl_usage(gem_stream))
        self.assertEqual(("VERIFIED", ""), p.extract_stream_outcome(gem_stream))

        oc_stream = "\n".join(
            [
                json.dumps({"type": "text", "part": {"text": "done"}}),
                json.dumps(
                    {
                        "type": "step_finish",
                        "part": {"tokens": {"input": 100, "output": 40, "cache": {"read": 50}}, "cost": 0.02},
                    }
                ),
            ]
        )
        self.assertEqual((150, 40, 50, 0.02), p.parse_jsonl_usage(oc_stream))
        self.assertEqual(("done", ""), p.extract_stream_outcome(oc_stream))
        cached = {"input": 5, "output": 3, "reasoning": 11, "cache": {"read": 6, "write": 7}}
        step = json.dumps({"type": "step_finish", "part": {"tokens": cached}})
        self.assertEqual((168, 54, 56, 0.02), p.parse_jsonl_usage(oc_stream + "\n" + step))

    def test_gateway_builder_reasoning_exhaustion_uses_last_step_only(self) -> None:
        from unittest.mock import patch

        p = _prov()
        backend = p.KiloBackend(env=self.base_env)
        req = p.RunRequest("builder", p.RouteSpec("kilocode", "zhipuai-coding-plan/glm-5.3", "high"), self.ws, "Edit")
        for reason, reasoning, output, expected in (
            ("length", 31999, 1, True),
            ("length", 32000, 0, True),
            ("length", 0, 32000, False),
            ("length", 2000, 30, False),
            ("stop", 32000, 0, False),
            ("length", None, None, False),
        ):
            with self.subTest(reason=reason, reasoning=reasoning, output=output):
                lines = [
                    {"type": "step_finish", "part": {"reason": "length", "tokens": {"reasoning": 100, "output": 0}}},
                    {
                        "type": "step_finish",
                        "part": {"reason": reason, "tokens": {"reasoning": reasoning, "output": output}},
                    },
                    {
                        "type": "text",
                        "part": {
                            "text": "The model hit its output limit while reasoning and produced no actionable output."
                        },
                    },
                ]
                stdout = "\n".join(map(json.dumps, lines))
                receipt = p.ProcessReceipt(("kilo", "run"), ".", 1, None, 0, False, False, 1, stdout, "")
                with (
                    patch.object(backend, "check_route"),
                    patch("autocode.providers.adapters.run_managed_command", return_value=receipt),
                ):
                    result = backend.run(req)
                self.assertEqual(expected, result.reasoning_exhausted)
                self.assertEqual(100 + (reasoning or 0) + (output or 0), result.output_tokens)
                self.assertFalse(result.missing_report)

    def test_empty_gateway_report_preserves_final_finish_reason_and_reasoning_usage(self) -> None:
        p = _prov()
        kilo = p.KiloBackend(env={**self.base_env, "SHIM_KILO_MODE": "empty"})
        schema = self.root / "schema.json"
        schema.write_text("{}")
        route = p.RouteSpec(kilo.name, "zhipuai-coding-plan/glm-5.3", "high")
        result = kilo.run(p.RunRequest("architect", route, self.ws, "plan", schema_path=schema, readonly=True))
        self.assertTrue(result.missing_report)
        self.assertIn("finish reason: length", result.error_message)
        self.assertEqual(240, result.output_tokens)

    def test_audit_findings_1_to_5_security_custody_wire_usage_and_failover(self) -> None:
        """Discriminating regression tests for Track B1 Audit Findings 1-5 (AC1-AC5)."""
        p = _PROVIDERS
        assert p is not None

        # === AC1: Claude billing env toggles, atomic GIT_CONFIG_* headers, workspace settings & login_check in check_route ===
        self.assertEqual(
            ["ANTHROPIC_BASE_URL"],
            p.check_forbidden_billing_env("claude", {"ANTHROPIC_BASE_URL": "https://proxy.example"}),
        )
        self.assertEqual(
            ["CLAUDE_CODE_USE_GATEWAY"], p.check_forbidden_billing_env("claude", {"CLAUDE_CODE_USE_GATEWAY": "1"})
        )
        self.assertEqual(
            ["CLAUDE_CODE_OAUTH_TOKEN"], p.check_forbidden_billing_env("claude", {"CLAUDE_CODE_OAUTH_TOKEN": "tok"})
        )
        # Disabled toggles ("0", "false") must NOT falsely block subscription logins.
        self.assertEqual(
            [],
            p.check_forbidden_billing_env(
                "claude", {"CLAUDE_CODE_USE_BEDROCK": "0", "CLAUDE_CODE_USE_VERTEX": "false"}
            ),
        )
        # GIT_CONFIG_* Bearer/Basic/http.extraheader secret withheld atomically even when partial key opted in!
        git_env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Bearer secret-tok",
            "AUTOCODE_PASS_ENV": "GIT_CONFIG_COUNT",
        }
        scrubbed_partial = p.scrub_env(git_env)
        for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
            self.assertNotIn(k, scrubbed_partial)
        # Workspace .claude/settings.json apiKeyHelper fails closed before launch.
        bad_ws = self.root / "bad_claude_ws"
        (bad_ws / ".claude").mkdir(parents=True)
        (bad_ws / ".claude" / "settings.json").write_text('{"apiKeyHelper": "/bin/echo sk-bad"}', encoding="utf-8")
        claude_ok = p.ClaudeBackend(env=self.base_env)
        with self.assertRaisesRegex(RuntimeError, "apiKeyHelper"):
            claude_ok.check_route("plan_reviewer", p.RouteSpec("claude", "claude-fable-5-2", "high"), bad_ws)
        # ClaudeBackend.check_route calls login_check(workspace), rejecting API-key login before launch!
        claude_api = p.ClaudeBackend(env={**self.base_env, "SHIM_CLAUDE_MODE": "api"})
        with self.assertRaises(RuntimeError):
            claude_api.check_route("plan_reviewer", p.RouteSpec("claude", "claude-fable-5-2", "high"), self.ws)

        # === AC2: terminate_process_tree fail-closed without pgid/root_birth + dangling symlink & rw report_path checks ===
        self.assertEqual((), p.terminate_process_tree(os.getpid(), pgid=None, root_birth=None))
        dangling = self.ws / "dangling-report.json"
        dangling.symlink_to(self.root / "nonexistent-target.json")
        # Both readonly=True and readonly=False reject dangling symlink report_path!
        with self.assertRaises(ValueError):
            p.codex_sandbox_args(readonly=False, workspace=self.ws, report_path=dangling)
        with self.assertRaises(ValueError):
            p.codex_sandbox_args(readonly=True, workspace=self.ws, report_path=dangling)
        # Symlinked workspace alias resolves cleanly for legitimate descendant report.
        ws_alias = self.root / "ws-alias"
        ws_alias.symlink_to(self.ws)
        good_desc = ws_alias / "ok-report.json"
        self.assertEqual(
            ["--ignore-user-config", "--sandbox", "workspace-write"],
            p.codex_sandbox_args(readonly=False, workspace=ws_alias, report_path=good_desc),
        )
        # Hardlinked report file rejected in CLIBackendBase.run before launch.
        orig = self.ws / "orig.txt"
        orig.write_text("x", encoding="utf-8")
        hardlink = self.ws / "hardlink.json"
        os.link(orig, hardlink)
        with self.assertRaises(ValueError):
            claude_ok.run(
                p.RunRequest(
                    role="plan_reviewer",
                    route=p.RouteSpec("claude", "claude-fable-5-2", "high"),
                    workspace=self.ws,
                    prompt="hi",
                    report_path=hardlink,
                    readonly=True,
                )
            )

        # === AC3: Claude inline JSON schema + readonly Edit/Write lockout + Agy sibling edit tools + Gemini policy + OpenCode/Kilo config & auth ===
        schema_file = self.root / "schema.json"
        schema_file.write_text(json.dumps({"type": "object", "x-internal": 1, "properties": {}}), encoding="utf-8")
        claude_env_sess = p.ClaudeBackend(env={**self.base_env, "CLAUDE_CODE_SESSION_ID": "sess-leak"})
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", claude_env_sess.child_env())
        claude_cmd = claude_env_sess.build_command(
            p.RunRequest(
                role="plan_reviewer",
                route=p.RouteSpec("claude", "claude-fable-5-2", "high"),
                workspace=self.ws,
                prompt="hi",
                schema_path=schema_file,
                readonly=True,
            )
        )
        self.assertIn("--setting-sources", claude_cmd)
        self.assertIn("--strict-mcp-config", claude_cmd)
        self.assertIn("--disable-slash-commands", claude_cmd)
        disallowed_str = claude_cmd[claude_cmd.index("--disallowedTools") + 1]
        for tool_name in ("Edit", "Write", "NotebookEdit"):
            self.assertIn(tool_name, disallowed_str)
        inline_schema = json.loads(claude_cmd[claude_cmd.index("--json-schema") + 1])
        self.assertNotIn("x-internal", inline_schema)

        agy_ro_deny = p.AgyBackend.policy_settings(readonly=True)["permissions"]["deny"]
        for tool in (
            "write_file(*)",
            "edit_file(*)",
            "replace_file_content(*)",
            "multi_replace_file_content(*)",
            "sed_file(*)",
            "notebook_edit(*)",
        ):
            self.assertIn(tool, agy_ro_deny)

        gem = p.GeminiBackend(env=self.base_env)
        self.assertIn('toolName = "write_file"', gem.policy_toml(readonly=True))
        self.assertNotIn('toolName = "write_file"', gem.policy_toml(readonly=False))

        oc = p.OpenCodeBackend(env=self.base_env)
        oc_ro_env = oc._execution_env(
            p.RunRequest(
                "plan_reviewer", p.RouteSpec("opencode", "zai-coding-plan/glm-5.3"), self.ws, "hi", readonly=True
            )
        )
        oc_cfg = json.loads(oc_ro_env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual("deny", oc_cfg["permission"]["edit"])
        self.assertEqual("deny", oc_cfg["permission"]["bash"])
        # OpenCode refuses model whose prefix has no connected auth entry (google/ not in default multi auth list).
        with self.assertRaisesRegex(RuntimeError, "no connected login"):
            oc.check_route("plan_reviewer", p.RouteSpec("opencode", "google/gemini-3.5-pro"), self.ws)

        # === AC4: Multi-step commentary cleared on tool call, fenced JSON unwrapped, bool/NaN cost rejected, Claude terminal usage preferred ===
        multi_agy = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {"step_type": "agent_response", "text_delta": "Let me check... "},
                    }
                ),
                json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "name": "read_file"}}),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {"step_type": "agent_response", "text_delta": '```json\n{"ok": true}\n```'},
                    }
                ),
            ]
        )
        text_out, err_out = p.extract_stream_outcome(multi_agy)
        self.assertEqual("", err_out)
        self.assertEqual({"ok": True}, json.loads(text_out))

        claude_double = "\n".join(
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"usage": {"input_tokens": 50, "output_tokens": 10, "cache_read_input_tokens": 20}},
                    }
                ),
                json.dumps(
                    {
                        "type": "result",
                        "usage": {
                            "input_tokens": 100,
                            "cache_creation_input_tokens": 15,
                            "cache_read_input_tokens": 60,
                            "output_tokens": 25,
                        },
                        "total_cost_usd": True,
                    }
                ),
            ]
        )
        in_t, out_t, cache_t, cost_t = p.parse_jsonl_usage(claude_double)
        self.assertEqual((175, 25, 60), (in_t, out_t, cache_t))
        self.assertIsNone(cost_t)

        # === AC5: Effort fitting on failover (max -> xhigh on agy), run_backend login checked, mixed-case account_bucket normalized ===
        self.assertEqual("zai-coding-plan", p.account_bucket("opencode", "ZAI-CODING-PLAN/glm-5.3"))
        reg_fail = p.default_registry(env={**self.base_env, "SHIM_CLAUDE_MODE": "out"})
        # Codex builder + Claude plan_reviewer with effort="max" failing over onto agy (gemini-4-neon only accepts up to xhigh!).
        roles_max = {
            "builder": p.RouteSpec("codex", "gpt-6.2-sol", "high"),
            "plan_reviewer": p.RouteSpec("claude", "claude-fable-5-2", "max"),
        }
        import shutil as _shutil

        dec_fit = p.choose_quota_failover(
            run_backend="codex",
            roles=roles_max,
            role="plan_reviewer",
            registry=reg_fail,
            which=lambda exe: _shutil.which(exe, path=self.base_env["PATH"]),
            workspace=self.ws,
            environ=self.base_env,
        )
        self.assertFalse(dec_fit.exhausted, dec_fit.stop_reason)
        assert dec_fit.selected is not None
        self.assertEqual(
            ("agy", "gemini-4-neon", "xhigh"),
            (dec_fit.selected.backend, dec_fit.selected.model, dec_fit.selected.reasoning_effort),
        )

    def test_quota_detection_never_false_triggers_on_success_or_jsonl_payload(self) -> None:
        """Regression test for live-caught Builder bug: exit_code==0 or JSONL payloads never false-trigger quota."""
        p = _PROVIDERS
        assert p is not None

        # Direct regex checks: arbitrary numbers containing 429 do NOT match; real HTTP 429 / quota text DOES.
        for benign in ('"output_tokens": 429', "duration 0.429s", "line 429", "step_1429"):
            self.assertFalse(p.is_quota_failure(benign), f"False positive on {benign!r}")
        for real_hit in (
            "HTTP 429 Too Many Requests",
            "status code: 429",
            "Error 429: slowed",
            "429 Too Many Requests",
            "weekly cap reached",
            "usage limit exceeded",
            "RESOURCE_EXHAUSTED",
        ):
            self.assertTrue(p.is_quota_failure(real_hit), f"Missed real quota message {real_hit!r}")

        req = p.RunRequest(
            role="builder",
            route=p.RouteSpec("agy", "gemini-4-carbon", reasoning_effort="medium"),
            workspace=self.ws,
            prompt="implement",
            readonly=False,
        )

        # 1. Successful exit_code==0 turn with 429 token counts AND "rate limit"/"quota exceeded" prose -> NOT quota!
        agy_ok = p.AgyBackend(env={**self.base_env, "SHIM_AGY_SCENARIO": "success_with_429_and_rate_limit_prose"})
        res_ok = agy_ok.run(req)
        self.assertEqual(0, res_ok.exit_code)
        self.assertFalse(res_ok.quota_exceeded)
        self.assertEqual((1858, 429, 429), (res_ok.input_tokens, res_ok.output_tokens, res_ok.cached_tokens))

        # 2. Non-zero failure whose JSONL tool output mentions "rate limit" but stderr is SyntaxError -> NOT quota!
        agy_syntax = p.AgyBackend(env={**self.base_env, "SHIM_AGY_SCENARIO": "nonzero_with_jsonl_rate_limit_only"})
        res_syntax = agy_syntax.run(req)
        self.assertEqual(1, res_syntax.exit_code)
        self.assertFalse(res_syntax.quota_exceeded)
        self.assertIn("SyntaxError", res_syntax.error_message)

        # 3. Structured stream error event with RESOURCE_EXHAUSTED even on exit_code==0 -> exit_code==1 + quota=True!
        agy_stream_q = p.AgyBackend(env={**self.base_env, "SHIM_AGY_SCENARIO": "stream_error_quota"})
        res_stream_q = agy_stream_q.run(req)
        self.assertEqual(1, res_stream_q.exit_code)
        self.assertTrue(res_stream_q.quota_exceeded)
        self.assertIn("RESOURCE_EXHAUSTED", res_stream_q.error_message)

        # 4. Non-zero failure with stderr "HTTP 429 Too Many Requests" -> quota=True!
        agy_429 = p.AgyBackend(env={**self.base_env, "SHIM_AGY_SCENARIO": "stderr_http_429"})
        res_429 = agy_429.run(req)
        self.assertEqual(1, res_429.exit_code)
        self.assertTrue(res_429.quota_exceeded)

        # 5. Execution env sets PYTHONDONTWRITEBYTECODE=1 across base & overridden backends so runs never pollute __pycache__.
        self.assertEqual("1", agy_ok._execution_env(req)["PYTHONDONTWRITEBYTECODE"])
        oc_req = p.RunRequest("builder", p.RouteSpec("opencode", "zai-coding-plan/glm-5.3"), self.ws, "hi")
        self.assertEqual("1", p.OpenCodeBackend(env=self.base_env)._execution_env(oc_req)["PYTHONDONTWRITEBYTECODE"])
        kilo_req = p.RunRequest("builder", p.RouteSpec("kilocode", "alibaba-token-plan/qwen3.8-max"), self.ws, "hi")
        self.assertEqual("1", p.KiloBackend(env=self.base_env)._execution_env(kilo_req)["PYTHONDONTWRITEBYTECODE"])

        # 6. Audit B2-26: Stale report_path from an earlier run is unlinked before launch; silent 0-exit fails closed!
        stale_report = self.root / "stale-verifier-report.json"
        stale_report.write_text(json.dumps({"approved": True, "summary": "OLD APPROVAL"}), encoding="utf-8")
        schema_file = self.root / "audit-schema.json"
        schema_file.write_text(json.dumps({"type": "object", "properties": {}}), encoding="utf-8")
        agy_silent = p.AgyBackend(env={**self.base_env, "SHIM_AGY_SCENARIO": "silent_zero_exit"})
        res_silent = agy_silent.run(
            p.RunRequest(
                role="verifier",
                route=p.RouteSpec("agy", "gemini-4-carbon", "medium"),
                workspace=self.ws,
                prompt="verify",
                schema_path=schema_file,
                report_path=stale_report,
                readonly=True,
            )
        )
        self.assertEqual(1, res_silent.exit_code)
        self.assertEqual("", res_silent.final_text)
        self.assertTrue(res_silent.missing_report)
        self.assertFalse(stale_report.exists())

        # 7. Audit B2-27: Structured code=429 preserved across trailing generic error; structured 401 -> auth_failed=True.
        agy_c429 = p.AgyBackend(env={**self.base_env, "SHIM_AGY_SCENARIO": "structured_code_429_followed_by_generic"})
        res_c429 = agy_c429.run(req)
        self.assertTrue(res_c429.quota_exceeded)
        self.assertFalse(res_c429.missing_report)
        self.assertFalse(res_c429.auth_failed)

        agy_a401 = p.AgyBackend(env={**self.base_env, "SHIM_AGY_SCENARIO": "structured_auth_401"})
        res_a401 = agy_a401.run(req)
        self.assertFalse(res_a401.quota_exceeded)
        self.assertTrue(res_a401.auth_failed)

    def test_bounded_gateway_agents_preserve_routes_and_permissions(self) -> None:
        p = _PROVIDERS
        for cls, key in ((p.KiloBackend, "KILO_CONFIG_CONTENT"), (p.OpenCodeBackend, "OPENCODE_CONFIG_CONTENT")):
            saved = {"agent": {"custom": {"steps": 2}}, "theme": "system"}
            backend = cls(env={**self.base_env, key: json.dumps(saved)})
            route = p.RouteSpec(backend.name, "zai-coding-plan/glm-5.4", "high")
            for role in ("architect", "builder", "plan_reviewer", "verifier"):
                with self.subTest(backend=backend.name, role=role):
                    req = p.RunRequest(role, route, self.ws, "Write report.json", readonly=role != "builder")
                    argv = backend.build_command(req)
                    config = json.loads(backend._execution_env(req)[key])
                    self.assertEqual(route.model, argv[argv.index("--model") + 1])
                    self.assertEqual("high", argv[argv.index("--variant") + 1])
                    self.assertEqual(saved["agent"]["custom"], config["agent"]["custom"])
                    if role == "builder":
                        agent = config["agent"][argv[argv.index("--agent") + 1]]
                        self.assertEqual(config["permission"], agent["permission"])
                        self.assertEqual(20, agent["steps"])
                        self.assertIn("write", agent["prompt"])
                        continue
                    if role != "architect":
                        self.assertNotIn("--agent", argv)
                        self.assertEqual(saved["agent"], config["agent"])
                        continue
                    agent = config["agent"][argv[argv.index("--agent") + 1]]
                    self.assertEqual("primary", agent["mode"])
                    self.assertEqual(5, agent["steps"])
                    repair = p.RunRequest(role, route, self.ws, "Repair", readonly=True, report_repair=True)
                    retry = json.loads(backend._execution_env(repair)[key])["agent"]["autocode-architect"]
                    self.assertEqual({"*": "deny"}, retry["permission"])
                    self.assertEqual(2, retry["steps"])
                    self.assertIn("without tools", retry["prompt"])
                    self.assertNotIn("read round", retry["prompt"])
                    self.assertEqual("deny", agent["permission"]["bash"])
                    self.assertEqual("deny", agent["permission"]["write"])
                    self.assertIn("Builder", agent["prompt"])
                    self.assertIn("JSON", agent["prompt"])
                    self.assertIn("deliverable's milestone", agent["prompt"])
                    self.assertIn("read-only milestone", agent["prompt"])

    def test_gateway_readonly_roles_can_inspect_but_cannot_run_commands_or_delegate(self) -> None:
        p = _PROVIDERS
        for backend, key in (
            (p.OpenCodeBackend(env=self.base_env), "OPENCODE_CONFIG_CONTENT"),
            (p.KiloBackend(env=self.base_env), "KILO_CONFIG_CONTENT"),
        ):
            route = p.RouteSpec(backend.name, "zai-coding-plan/glm-5.4")
            for role in ("architect", "plan_reviewer", "verifier"):
                with self.subTest(backend=backend.name, role=role):
                    req = p.RunRequest(role, route, self.ws, "Write a findings file", readonly=True)
                    rules = json.loads(backend._execution_env(req)[key])["permission"]
                    for tool in ("bash", "edit", "write", "patch", "task"):
                        self.assertEqual("deny", rules[tool])
                    for tool in ("read", "grep", "glob", "*"):
                        self.assertNotIn(tool, rules)
            builder = p.RunRequest("builder", route, self.ws, "Write a findings file")
            rules = json.loads(backend._execution_env(builder)[key])["permission"]
            self.assertEqual("allow", rules["bash"]["*"])
            self.assertEqual("deny", rules["bash"]["git push*"])
            self.assertNotIn("edit", rules)


if __name__ == "__main__":
    unittest.main()
