"""Kilo permission intersection and opt-in native tool execution, with no model calls."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import autocode_captured_process as captured_process
import autocode_output_cap as output_cap
import autocode_provider_launch as launch
import autocode_publish_guard as publish_guard
import autocode_tool_containment as containment
import autocode_toolchain as toolchain
import autocode_util as util
from providers import kilocode, kilocode_probe
from providers import kilocode_policy as policy

from tests import test_kilo_progress as progress_tests


def publish_denials():
    """The shell rules every stage ends with: each publishing command, denied."""
    return [(pattern, "deny") for command in publish_guard.COMMANDS for pattern in (command, command + " *")]


class KiloPolicyTests(unittest.TestCase):
    def test_a_launch_accepts_only_a_kilo_release_qualified_for_its_hosts_sandbox(self):
        for version in ("7.8.3", "7.8.3-issue1063-source"):
            with self.subTest(version=version):
                kilocode.check_version(version, platform="linux")
        for platform, versions in (
            ("linux", ("7.8.27", "7.8.12", "7.8.2", "kilo 7.8.3", "", None)),
            ("darwin", ("7.8.3", "7.8.2", "")),
        ):
            for version in versions:
                with (
                    self.subTest(platform=platform, version=version),
                    self.assertRaisesRegex(RuntimeError, "no provider request was launched"),
                ):
                    kilocode.check_version(version, platform=platform)
        # A release is qualified for one sandbox at a time: macOS no longer takes any Kilo (#1766 is superseded).
        for version in policy.containment.kilo_versions("darwin"):
            with self.subTest(darwin=version):
                kilocode.check_version(version, platform="darwin")

    def test_a_launch_settings_read_refuses_an_unqualified_kilo_on_linux(self):
        provider = kilocode.load("kilocode")
        with (
            patch.object(kilocode.command.CommandProvider, "local_settings", return_value={"version": "7.8.12"}),
            patch.object(kilocode.containment, "backend", return_value=kilocode.containment.BUBBLEWRAP),
            self.assertRaisesRegex(RuntimeError, "requires Kilo 7.8.3 \\(found 7.8.12\\)"),
        ):
            provider.local_settings()

    def test_intersection_preserves_ordered_operator_denies_and_blocks_unknown_tools(self):
        rules = [
            {"permission": "*", "pattern": "*", "action": "allow"},
            {"permission": "r*", "pattern": "secret*", "action": "deny"},
            {"permission": "read", "pattern": "ask*", "action": "ask"},
            {"permission": "bash", "pattern": "*", "action": "deny"},
        ]
        actual = policy.intersect(rules, policy.READ_TOOLS)
        self.assertEqual("deny", actual["*"])
        self.assertEqual({"*": "allow", "secret*": "deny", "ask*": "deny"}, actual["read"])
        self.assertEqual("deny", actual["external_directory"])
        self.assertEqual({"*": "deny"}, policy.intersect(rules, ("bash",))["bash"])
        self.assertNotIn("background_process", actual)

    def test_stock_kilo_permissions_admit_capture_probes_and_edits_while_denying_env_reads_and_explicit_denies(self):
        stock = [
            {"permission": "*", "pattern": "*", "action": "allow"},
            {"permission": "external_directory", "pattern": "*", "action": "ask"},
            {"permission": "read", "pattern": "*", "action": "allow"},
            {"permission": "read", "pattern": "*.env", "action": "ask"},
            {"permission": "read", "pattern": "*.env.*", "action": "ask"},
            {"permission": "read", "pattern": "*.env.example", "action": "allow"},
            {"permission": "edit", "pattern": "*", "action": "ask"},
            {"permission": "bash", "pattern": "*", "action": "ask"},
            {"permission": "bash", "pattern": "cat *", "action": "allow"},
            {"permission": "bash", "pattern": "*>*", "action": "ask"},
        ]
        resolved = policy.intersect(stock, policy.WRITE_TOOLS)
        self.assertEqual({"*": "allow", "cat *": "allow", "*>*": "allow"}, resolved["bash"])
        self.assertEqual({"*": "allow"}, resolved["edit"])
        self.assertEqual({"*": "allow", "*.env": "deny", "*.env.*": "deny", "*.env.example": "allow"}, resolved["read"])
        self.assertEqual("deny", resolved["external_directory"])
        policy.require_capture(resolved, role="builder", capture_command="/usr/bin/python3 autocode.py capture")

    def test_write_stage_keeps_operator_restrictions_and_cannot_delegate(self):
        rules = [
            {"permission": "*", "pattern": "*", "action": "allow"},
            {"permission": "edit", "pattern": "*", "action": "ask"},
            {"permission": "edit", "pattern": "protected*", "action": "deny"},
            {"permission": "bash", "pattern": "*>*", "action": "ask"},
            {"permission": "bash", "pattern": "danger*", "action": "deny"},
            {"permission": "task", "pattern": "*", "action": "allow"},
            {"permission": "websearch", "pattern": "private*", "action": "deny"},
        ]
        child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
        argv = [sys.executable, "run", "--agent", "code", "--session", "old", "--model", "fixture/model"]
        original = {"permission": rules, "prompt": "Preserve the operator coding prompt"}
        with patch.object(
            policy.captured, "run_metadata", return_value=subprocess.CompletedProcess([], 0, json.dumps(original), "")
        ):
            ran, env = policy.restrict(argv, child, Path.cwd(), role="tester", write_stage=True)
        agent = json.loads(env["KILO_CONFIG_CONTENT"])["agent"][ran[-1]]
        self.assertEqual(original["prompt"], agent["prompt"])
        self.assertEqual("fixture/model", agent["model"])
        self.assertEqual({"*": "allow", "protected*": "deny"}, agent["permission"]["edit"])
        self.assertEqual(
            [("*", "allow"), ("*>*", "allow"), ("danger*", "deny"), *publish_denials()],
            list(agent["permission"]["bash"].items()),
        )
        self.assertEqual("deny", agent["permission"]["*"])
        for tool in ("task", "question", "plan_enter", "plan_exit", "unknown_mcp"):
            self.assertNotIn(tool, agent["permission"])
        self.assertNotIn("--session", ran)
        self.assertEqual("deny", agent["permission"]["external_directory"])
        self.assertEqual("allow", agent["permission"]["todowrite"])
        self.assertEqual("allow", agent["permission"]["webfetch"])
        self.assertEqual("deny", agent["permission"]["websearch"], "unsupported patterned action stays denied")
        with self.assertRaisesRegex(ValueError, "read-only"):
            policy.restrict(argv, child, Path.cwd(), role="tester", write_stage=True, report_recovery=True)

    def test_a_writing_stage_cannot_edit_or_read_through_a_link_that_leads_outside_the_workspace(self):
        # Live run 2026-11-17: a Kilo Builder's edit changed a sibling directory's file through a tracked link,
        # while Kilo's read of the same path was refused as an external directory.
        with tempfile.TemporaryDirectory() as parent:
            parent = Path(parent).resolve()
            shared, workspace = parent / "shared", parent / "project"
            (shared / "lib").mkdir(parents=True)
            (shared / "discount.py").write_text("RATE = 1\n")
            (workspace / "src").mkdir(parents=True)
            (workspace / "src" / "app.py").write_text("print(1)\n")
            (workspace / "src" / "discount.py").symlink_to(shared / "discount.py")
            (workspace / "vendor").symlink_to(shared / "lib", target_is_directory=True)
            (workspace / "gone.py").symlink_to(parent / "missing.py")
            (workspace / "alias.py").symlink_to(workspace / "src" / "app.py")
            (workspace / ".gitignore").write_text("ignored/\n")
            (workspace / "ignored").mkdir()
            (workspace / "ignored" / "escape.py").symlink_to(shared / "discount.py")
            subprocess.run(["git", "init", "-q", str(workspace)], check=True)
            subprocess.run(["git", "-C", str(workspace), "add", "src", "vendor", ".gitignore"], check=True)
            rules = [
                {"permission": "*", "pattern": "*", "action": "allow"},
                {"permission": "edit", "pattern": "src/discount.py", "action": "allow"},
            ]
            child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
            argv = [sys.executable, "run", "--agent", "code", "--model", "fixture/model"]
            answer = subprocess.CompletedProcess([], 0, json.dumps({"permission": rules}), "")
            with patch.object(policy.captured, "run_metadata", return_value=answer):
                ran, env = policy.restrict(argv, child, workspace, role="builder", write_stage=True)
        permission = json.loads(env["KILO_CONFIG_CONTENT"])["agent"][ran[-1]]["permission"]
        for tool in ("edit", "read"):
            rules = permission[tool]
            self.assertEqual("allow", rules["*"])
            # The deny is the last pattern for the path, so it holds over the operator's own allow of it.
            self.assertEqual("deny", rules["src/discount.py"])
            relative = {pattern for pattern in rules if not pattern.startswith(parent.as_posix().lstrip("/"))}
            relative -= {pattern for pattern in rules if pattern.startswith("/")}
            self.assertEqual({"*", "src/discount.py", "vendor", "vendor/*", "gone.py"}, relative)
            self.assertEqual("deny", rules[(workspace / "src/discount.py").as_posix()])
            self.assertEqual("deny", rules[(workspace / "vendor").as_posix().lstrip("/") + "/*"])
            self.assertEqual("deny", rules["gone.py"], "an untracked dangling link writes where it leads")
            self.assertNotIn("alias.py", rules, "a link inside the workspace stays the operator's")
            self.assertNotIn("ignored/escape.py", rules, "git's ignored entries are not listed")
        self.assertEqual("allow", permission["bash"]["*"], "the shell stays under the operator's rules")

    def test_outside_links_are_found_by_walking_a_workspace_that_is_not_a_git_checkout(self):
        import autocode_workspace_links as workspace_links

        with tempfile.TemporaryDirectory() as parent:
            parent = Path(parent).resolve()
            (parent / "shared").mkdir()
            workspace = parent / "project"
            (workspace / "pkg").mkdir(parents=True)
            (workspace / "pkg" / "out").symlink_to(parent / "shared", target_is_directory=True)
            (workspace / "pkg" / "in.py").symlink_to(workspace / "pkg")
            (workspace / "loop").symlink_to(workspace / "loop")
            with patch.object(workspace_links, "_listed", return_value=None):
                self.assertEqual([("pkg/out", True)], workspace_links.outside(workspace))

    def test_native_permission_wildcards_do_not_treat_brackets_as_character_classes(self):
        rules = [
            {"permission": "*", "pattern": "*", "action": "deny"},
            {"permission": "r[ea]ad", "pattern": "*", "action": "allow"},
        ]
        self.assertEqual({"*": "deny"}, policy.intersect(rules, ("read",))["read"])

    def test_remote_or_inherited_launch_cannot_reuse_foreign_tool_grants(self):
        for flag in ("--attach", "--attach=http://localhost:123", "--continue", "-c"):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "fresh local"):
                policy.restrict(["kilo", "run", flag], {}, Path("/unused"), role="planner")

    def test_the_config_and_the_usual_agent_are_read_together(self):
        # Each debug command is a Kilo start; read one after another they cost every stage seconds
        # (2026-11-07). Both reads wait for each other here, so reading them in turn fails.
        together = threading.Barrier(2, timeout=10)
        rules = [{"permission": "read", "pattern": "*", "action": "allow"}]

        def debug(argv, **_kwargs):
            together.wait()
            answer = {"default_agent": "code"} if argv[2:] == ["config"] else {"permission": rules, "steps": 3}
            return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

        child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
        argv = [sys.executable, "run", "--model", "zai-coding-plan/glm-5.3"]
        with (
            patch.object(policy.captured, "run_metadata", side_effect=debug) as run,
            kilocode_probe.capture() as checks,
        ):
            _, env = policy.restrict(argv, child, Path.cwd(), role="tester")
        (agent,) = json.loads(env["KILO_CONFIG_CONTENT"])["agent"].values()
        self.assertEqual({"*": "allow"}, agent["permission"]["read"])
        self.assertEqual(3, agent["steps"])
        self.assertEqual(2, run.call_count)
        self.assertCountEqual(["debug config", "debug agent"], [row["check"] for row in checks])
        self.assertTrue(all(row["outcome"] == "completed" for row in checks))

    def test_another_default_agent_never_gets_the_usual_agents_grants(self):
        allow_all = [{"permission": "*", "pattern": "*", "action": "allow"}]
        deny_all = [{"permission": "*", "pattern": "*", "action": "deny"}]

        def debug(argv, **_kwargs):
            if argv[2:] == ["config"]:
                answer = {"default_agent": "careful"}
            else:
                answer = {"permission": allow_all if argv[3] == "code" else deny_all}
            return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

        child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
        argv = [sys.executable, "run", "--model", "zai-coding-plan/glm-5.3"]
        with patch.object(policy.captured, "run_metadata", side_effect=debug) as run:
            _, env = policy.restrict(argv, child, Path.cwd(), role="tester")
        (agent,) = json.loads(env["KILO_CONFIG_CONTENT"])["agent"].values()
        self.assertEqual({"*": "deny"}, agent["permission"]["read"])
        self.assertIn(["debug", "agent", "careful"], [call.args[0][1:] for call in run.call_args_list])

    def test_malformed_or_absent_policy_refuses_before_launch(self):
        for rules in (None, [], [{"permission": "read"}], [{"permission": "*", "pattern": "*", "action": "maybe"}]):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                policy.intersect(rules, policy.READ_TOOLS)

    def test_restriction_preserves_effective_custom_prompt_without_copying_tool_grants(self):
        rules = [{"permission": "*", "pattern": "*", "action": "allow"}]
        original = {
            "permission": rules,
            "prompt": "Review only the supplied plan. Return the requested report.",
            "tools": {"edit": True, "task": True},
        }
        child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
        argv = [sys.executable, "run", "--agent", "selected", "--session", "old-session", "--model", "fixture/selected"]
        with patch.object(
            policy.captured, "run_metadata", return_value=subprocess.CompletedProcess([], 0, json.dumps(original), "")
        ):
            ran, env = policy.restrict(argv, dict(child), Path.cwd(), role="plan_reviewer")
        name = ran[ran.index("--agent") + 1]
        agent = json.loads(env["KILO_CONFIG_CONTENT"])["agent"][name]
        self.assertEqual(original["prompt"], agent["prompt"])
        self.assertEqual("fixture/selected", agent["model"])
        self.assertEqual("deny", agent["permission"]["*"])
        self.assertNotIn("edit", agent["permission"])
        self.assertNotIn("tools", agent)
        self.assertNotIn("--session", ran)
        self.assertEqual("{}", child["KILO_CONFIG_CONTENT"])

    def test_effective_prompt_preserves_empty_and_rejects_non_strings(self):
        argv = [sys.executable, "run", "--agent", "selected", "--model", "fixture/selected"]
        for prompt in ("", None, {"text": "invalid"}, ["invalid"], 42):
            original = {"permission": [{"permission": "*", "pattern": "*", "action": "allow"}], "prompt": prompt}
            child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
            with (
                self.subTest(prompt=prompt),
                patch.object(
                    policy.captured,
                    "run_metadata",
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(original), ""),
                ),
            ):
                if prompt is not None and not isinstance(prompt, str):
                    with self.assertRaisesRegex(ValueError, "prompt must be a string"):
                        policy.restrict(argv, child, Path.cwd(), role="plan_reviewer")
                    self.assertEqual("{}", child["KILO_CONFIG_CONTENT"])
                else:
                    ran, env = policy.restrict(argv, child, Path.cwd(), role="plan_reviewer")
                    agent = json.loads(env["KILO_CONFIG_CONTENT"])["agent"][ran[-1]]
                    if prompt is None:
                        self.assertNotIn("prompt", agent)
                    else:
                        self.assertEqual(prompt, agent["prompt"])

    def test_restriction_preserves_the_operators_native_steps_bound_for_every_stage_kind(self):
        argv = [sys.executable, "run", "--agent", "selected", "--model", "fixture/selected"]
        original = {
            "permission": [{"permission": "*", "pattern": "*", "action": "allow"}],
            "steps": 20,
            "model": "operator/default",
            "tools": {"task": True},
        }
        for options in ({"write_stage": True}, {"report_recovery": True}):
            with (
                self.subTest(options=options),
                patch.object(
                    policy.captured,
                    "run_metadata",
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(original), ""),
                ),
            ):
                child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
                ran, env = policy.restrict(argv, child, Path.cwd(), role="requirements", **options)
                agent = json.loads(env["KILO_CONFIG_CONTENT"])["agent"][ran[-1]]
                self.assertEqual(20, agent.get("steps"))
                self.assertEqual("fixture/selected", agent["model"])
                self.assertEqual("deny", agent["permission"]["*"])
                self.assertEqual("deny", agent["permission"]["external_directory"])
                self.assertNotIn("tools", agent)
                self.assertNotIn("task", agent["permission"])

    def test_invalid_native_steps_refuse_without_widening_the_config(self):
        argv = [sys.executable, "run", "--agent", "selected", "--model", "fixture/selected"]
        for steps in (True, 0, -1, 2.5, "20"):
            original = {"permission": [{"permission": "*", "pattern": "*", "action": "allow"}], "steps": steps}
            child = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": "{}"}
            with (
                self.subTest(steps=steps),
                patch.object(
                    policy.captured,
                    "run_metadata",
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(original), ""),
                ),
                self.assertRaisesRegex(ValueError, "steps must be a positive integer"),
            ):
                policy.restrict(argv, child, Path.cwd(), role="requirements")
            self.assertEqual("{}", child["KILO_CONFIG_CONTENT"])


class KiloToolReadinessTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path.cwd()
        self.routes = {"tester": {"model": "fixture/check", "reasoning_effort": "high"}}
        self.command = [sys.executable, "run", "--agent={role}", "--model", "{model}", "--dir", "{workspace}"]
        self.provider = kilocode.KiloProvider(
            {"name": "kilocode", "command": self.command, "roles": {}}, Path("/unused-provider.toml")
        )
        self.environment = {
            "PATH": os.environ["PATH"],
            "KILO_CONFIG_CONTENT": "{}",
            "AUTOCODE_OUTPUT_MODE": "conservative",
        }
        self.capture = shlex.join(
            [sys.executable, str(Path(policy.__file__).parents[1] / "autocode.py"), "capture", "--mode", "conservative"]
        )
        self.rules = [{"permission": "*", "pattern": "*", "action": "allow"}]
        self.calls = []

    def debug(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs["env"])))
        self.assertEqual("debug", argv[1], "readiness must never start a model")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"permission": self.rules}), "")

    def check_tools(self, *, capture=None):
        return self.provider.check_tools(
            self.routes,
            self.workspace,
            self.workspace / ".autocode/runs/readiness",
            env=self.environment,
            capture_command=self.capture if capture is None else capture,
        )

    def test_readiness_checks_each_expanded_role_without_model_or_effort_validation(self):
        self.routes["builder"] = {"model": "fixture/build", "reasoning_effort": "medium"}
        before = dict(self.environment)
        with (
            patch.object(policy.captured, "run_metadata", side_effect=self.debug),
            patch.object(self.provider, "launch", side_effect=AssertionError("readiness cannot launch a model")),
            patch.object(self.provider, "validate_effort", side_effect=AssertionError("readiness cannot list models")),
        ):
            self.check_tools()
        self.assertEqual(["tester", "builder"], [argv[3] for argv, _ in self.calls])
        self.assertEqual(before, self.environment)
        self.assertTrue(all(child == before for _, child in self.calls))

    def test_readiness_admits_asks_and_refuses_explicit_denials_and_an_unrelated_allowed_command(self):
        for action, extra in (
            ("ask", []),
            ("ask", [{"permission": "bash", "pattern": "*>*", "action": "ask"}]),
        ):
            with self.subTest(action=action, extra=extra):
                self.rules = [
                    {"permission": "*", "pattern": "*", "action": "allow"},
                    {"permission": "bash", "pattern": "*", "action": action},
                    *extra,
                ]
                with patch.object(policy.captured, "run_metadata", side_effect=self.debug):
                    self.check_tools()
        for action, extra in (
            ("deny", []),
            ("deny", [{"permission": "bash", "pattern": "echo *", "action": "allow"}]),
        ):
            with self.subTest(action=action, extra=extra):
                self.rules = [
                    {"permission": "*", "pattern": "*", "action": "allow"},
                    {"permission": "bash", "pattern": "*", "action": action},
                    *extra,
                ]
                with (
                    patch.object(policy.captured, "run_metadata", side_effect=self.debug),
                    self.assertRaisesRegex(
                        RuntimeError, "tester.*capture.*no provider request was launched"
                    ) as refused,
                ):
                    self.check_tools()
                self.assertIn("configure the selected Kilo agent", str(refused.exception))
                self.assertIn("bash permissions", str(refused.exception))

    def test_capture_permission_uses_ordered_native_wildcards_and_the_exact_mode(self):
        literal = "/tools/[v1]/python /code/autocode.py capture --mode conservative"
        for capture, patterns, allowed in (
            (self.capture, [("*", "deny"), (self.capture + " *", "allow")], True),
            (self.capture, [("*", "allow"), (self.capture + " *", "deny"), ("echo *", "allow")], False),
            (self.capture, [("*", "deny"), (self.capture.replace("conservative", "raw") + " *", "allow")], False),
            (literal, [("*", "deny"), (literal + " *", "allow")], True),
            (literal.replace("[v1]", "v"), [("*", "deny"), (literal + " *", "allow")], False),
            (literal.replace("/", "\\"), [("*", "deny"), (literal + " *", "allow")], True),
            (
                self.capture,
                [("*", "deny"), (self.capture.replace("conservative", "conservativ?") + " *", "allow")],
                True,
            ),
        ):
            with self.subTest(capture=capture, patterns=patterns):
                self.rules = [
                    {"permission": "bash", "pattern": pattern, "action": action} for pattern, action in patterns
                ]
                with patch.object(policy.captured, "run_metadata", side_effect=self.debug):
                    if allowed:
                        self.check_tools(capture=capture)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "capture"):
                            self.check_tools(capture=capture)

    def test_readiness_uses_the_actual_default_agents_policy(self):
        self.command[:] = [part for part in self.command if not part.startswith("--agent")]

        def debug(argv, **kwargs):
            self.calls.append((list(argv), dict(kwargs["env"])))
            answer = (
                {"default_agent": "careful"}
                if argv[2:] == ["config"]
                else {
                    "permission": [
                        {"permission": "*", "pattern": "*", "action": "allow" if argv[3] == "code" else "deny"}
                    ]
                }
            )
            return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

        with (
            patch.object(policy.captured, "run_metadata", side_effect=debug),
            self.assertRaisesRegex(RuntimeError, "tester.*capture"),
        ):
            self.check_tools()
        self.assertIn(["debug", "agent", "careful"], [argv[1:] for argv, _ in self.calls])

    def test_each_tools_enabled_launch_rechecks_capture_before_changing_the_agent(self):
        argv = [sys.executable, "run", "--agent=tester", "--model", "fixture/check"]
        with patch.object(policy.captured, "run_metadata", side_effect=self.debug):
            self.check_tools()
            self.rules.append({"permission": "bash", "pattern": self.capture + " *", "action": "deny"})
            for options in ({"request": {}}, {"write_stage": True}):
                child = dict(self.environment)
                with (
                    self.subTest(options=options),
                    patch.object(policy.containment, "configure", return_value=(child, {})) as configure,
                    self.assertRaisesRegex(RuntimeError, "tester.*capture.*no provider request was launched"),
                ):
                    policy.restrict(argv, child, self.workspace, role="tester", **options)
                configure.assert_not_called()
                self.assertEqual(self.environment, child, "refusal must preserve the operator's configuration")

    def test_tools_enabled_launch_refuses_a_denied_capture_without_changing_policy(self):
        argv = [sys.executable, "run", "--agent=tester", "--model", "fixture/check"]
        self.rules = [{"permission": "bash", "pattern": "*", "action": "deny"}]
        for options in ({"request": {}}, {"write_stage": True}):
            child = dict(self.environment)
            with (
                self.subTest(options=options),
                patch.object(policy.captured, "run_metadata", side_effect=self.debug),
                patch.object(policy.containment, "configure", return_value=(child, {})) as configure,
                self.assertRaisesRegex(RuntimeError, "tester.*capture.*no provider request was launched"),
            ):
                policy.restrict(argv, child, self.workspace, role="tester", **options)
            configure.assert_not_called()
            self.assertEqual(self.environment, child)

    def test_one_readiness_call_reuses_only_identical_agent_policy_inputs(self):
        self.routes["builder"] = {"model": "fixture/build", "reasoning_effort": "medium"}
        self.command[2] = "--agent=code"
        with patch.object(policy.captured, "run_metadata", side_effect=self.debug):
            self.check_tools()
        self.assertEqual(["code"], [argv[3] for argv, _ in self.calls])
        self.calls.clear()
        with patch.object(policy.captured, "run_metadata", side_effect=self.debug):
            self.check_tools()
        self.assertEqual(["code"], [argv[3] for argv, _ in self.calls], "another call must observe policy afresh")

    def test_readiness_does_not_share_an_agents_policy_across_different_prepared_environments(self):
        self.routes["builder"] = {"model": "fixture/build", "reasoning_effort": "medium"}
        self.command[2] = "--agent=code"
        ordinary = kilocode.command.CommandProvider.launch

        def prepared(provider, role, *args, **kwargs):
            argv, child, saved = ordinary(provider, role, *args, **kwargs)
            child["FIXTURE_POLICY_ROLE"] = role
            return argv, child, saved

        def debug(argv, **kwargs):
            self.calls.append((list(argv), dict(kwargs["env"])))
            action = "allow" if kwargs["env"]["FIXTURE_POLICY_ROLE"] == "tester" else "deny"
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"permission": [{"permission": "*", "pattern": "*", "action": action}]}), ""
            )

        with (
            patch.object(kilocode.command.CommandProvider, "launch", autospec=True, side_effect=prepared),
            patch.object(policy.captured, "run_metadata", side_effect=debug),
            self.assertRaisesRegex(RuntimeError, "builder.*capture"),
        ):
            self.check_tools()
        self.assertEqual(["tester", "builder"], [child["FIXTURE_POLICY_ROLE"] for _, child in self.calls])

    def test_readiness_rejects_an_absent_or_non_text_capture_prefix(self):
        for capture in ("", {}):
            with (
                self.subTest(capture=capture),
                patch.object(policy.captured, "run_metadata", side_effect=self.debug),
                self.assertRaisesRegex(ValueError, "capture command"),
            ):
                self.check_tools(capture=capture)

    def test_readiness_refuses_an_agent_selector_depending_on_future_stage_files_or_sandbox(self):
        for field in ("sandbox", "report", "schema", "prompt_file"):
            for selector in (("--agent={" + field + "}",), ("--agent", "{" + field + "}")):
                self.command[:] = [sys.executable, "run", *selector, "--model", "{model}"]
                with (
                    self.subTest(field=field, selector=selector),
                    patch.object(policy.captured, "run_metadata") as debug,
                    self.assertRaisesRegex(RuntimeError, "static or role-based.*selector"),
                ):
                    self.check_tools()
                debug.assert_not_called()

    def test_tools_off_repair_and_read_tools_only_launch_need_no_shell(self):
        self.rules = [{"permission": "*", "pattern": "*", "action": "deny"}]
        argv = [sys.executable, "run", "--agent=tester", "--model", "fixture/check"]
        with patch.object(policy.captured, "run_metadata", side_effect=self.debug):
            for options in ({"report_recovery": True}, {}):
                with self.subTest(options=options):
                    command, child = policy.restrict(
                        argv, dict(self.environment), self.workspace, role="tester", **options
                    )
                    agent = json.loads(child["KILO_CONFIG_CONTENT"])["agent"][command[-1]]
                    self.assertNotIn("bash", agent["permission"])


class KiloAccessProbeLaunchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.run_dir = self.workspace / ".autocode/runs/probe"
        self.run_dir.mkdir(parents=True)

    def _provider(self, *, with_agent=False):
        cmd = [sys.executable, "run", "--model", "{model}", "--variant", "{effort}", "--dir", "{workspace}"]
        if with_agent:
            cmd = [sys.executable, "run", "--agent", "code", "--model", "{model}", "--variant", "{effort}"]
        return kilocode.KiloProvider({"name": "kilocode", "command": cmd, "roles": {}}, Path("/unused-provider.toml"))

    def test_access_probe_skips_policy_restrict_and_builds_minimal_deny_all_agent(self):
        for with_agent in (False, True):
            with self.subTest(with_agent=with_agent):
                provider = self._provider(with_agent=with_agent)
                env = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": json.dumps({"agent": {"existing": {}}})}
                with (
                    patch.object(provider, "validate_effort") as validate,
                    patch.object(policy, "restrict", side_effect=AssertionError("access probe skips restrict")),
                ):
                    argv, child, _ = provider.launch(
                        "plan_reviewer",
                        self.workspace,
                        self.run_dir,
                        None,
                        "xiaomi-token-plan-sgp/mimo-v2.6-pro",
                        "high",
                        False,
                        planning=True,
                        env=env,
                        access_probe=True,
                    )
                validate.assert_called_once()
                self.assertEqual(1, argv.count("--agent"))
                agent_name = argv[argv.index("--agent") + 1]
                self.assertTrue(agent_name.startswith("autocode_probe_"), agent_name)
                self.assertNotIn("code", argv)
                written = json.loads(child["KILO_CONFIG_CONTENT"])
                agent = written["agent"][agent_name]
                self.assertEqual("AutoCode model access probe", agent["description"])
                self.assertEqual("primary", agent["mode"])
                self.assertEqual({"*": False}, agent["tools"])
                self.assertEqual({"*": "deny"}, agent["permission"])
                self.assertEqual("xiaomi-token-plan-sgp/mimo-v2.6-pro", agent["model"])
                self.assertIn("existing", written["agent"])

    def test_access_probe_rejects_non_dict_inline_agents_and_unsafe_launch_flags(self):
        provider = self._provider()
        bad_env = {"PATH": os.environ["PATH"], "KILO_CONFIG_CONTENT": json.dumps({"agent": ["bad"]})}
        with (
            patch.object(provider, "validate_effort"),
            self.assertRaisesRegex(ValueError, "inline agents must be an object"),
        ):
            provider.launch(
                "requirements",
                self.workspace,
                self.run_dir,
                None,
                "fixture/model",
                "high",
                False,
                planning=True,
                env=bad_env,
                access_probe=True,
            )

        for kwargs in (
            {"allow_write": True},
            {"session": "ses_1"},
            {"containment": {}},
            {"isolation": object()},
            {"image_preparation": object()},
            {"report_recovery": True},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "fresh read-only unisolated launch"):
                opts = {"allow_write": False, "planning": True, "env": {"KILO_CONFIG_CONTENT": "{}"}, **kwargs}
                allow_write = opts.pop("allow_write")
                provider.launch(
                    "requirements",
                    self.workspace,
                    self.run_dir,
                    opts.pop("session", None),
                    "fixture/model",
                    "high",
                    allow_write,
                    access_probe=True,
                    **opts,
                )


class KiloContainmentPolicyTests(unittest.TestCase):
    """The real restriction/containment seam with deterministic native observations."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.control = self.workspace / ".autocode" / ("tool-containment-" + "a" * 32)
        self.scratch = self.control / "scratch"
        self.scratch.mkdir(parents=True)
        for name in ("shell", "policy.sb"):
            (self.control / name).write_text("runner-owned fixture\n")
        self.run = self.workspace / ".autocode/runs/check"
        (self.run / "planning").mkdir(parents=True)
        self.selected = "operator-agent"
        self.original = {
            "permission": [
                {"permission": "*", "pattern": "*", "action": "allow"},
                {"permission": "bash", "pattern": "git *", "action": "ask"},
                {"permission": "bash", "pattern": "git status*", "action": "allow"},
                {"permission": "bash", "pattern": "rm *", "action": "deny"},
            ],
            "prompt": "Keep the operator prompt",
            "steps": 12,
        }
        self.probes = ["/usr/bin/git status --short", "/usr/bin/python3 -I -S -B -c 'import json'"]

    def launch(
        self,
        *,
        actual=lambda value: value,
        probe=lambda params, value: value,
        handoff=None,
        private=False,
        write_stage=False,
    ):
        self.calls, self.configured, self.prepared = [], [], []
        original_configure = containment.configure

        def configure(*args, **kwargs):
            self.configured.append(kwargs)
            if handoff is not None:
                handoff(args, kwargs)
            return original_configure(*args, **kwargs)

        def native(argv, **kwargs):
            inline = json.loads(kwargs["env"].get("KILO_CONFIG_CONTENT", "{}"))
            self.calls.append((list(argv), inline))
            if argv[-1] == "--version":
                return subprocess.CompletedProcess(argv, 0, "7.8.3", "")
            if argv[1:] == ["debug", "config"]:
                value = {"default_agent": self.selected}
            elif argv[1:] == ["debug", "agent", self.selected]:
                value = self.original
            elif argv[1:] == ["debug", "agent", "code"]:
                # The usual agent read alongside the config; this operator chose another agent.
                return subprocess.CompletedProcess(argv, 1, "", "no agent named code")
            elif "--params" in argv:
                params = json.loads(argv[-1])
                if "conformance-capture" in params["command"]:
                    (self.scratch / "conformance-capture").touch()
                value = probe(
                    params, {"input": params, "result": {"metadata": {"exit": 0}, "output": "Permission denied"}}
                )
            else:
                definition = inline["agent"][argv[3]]
                rules = [
                    {"permission": tool, "pattern": pattern, "action": action}
                    for tool, patterns in definition["permission"].items()
                    for pattern, action in (patterns.items() if isinstance(patterns, dict) else [("*", patterns)])
                ]
                value = actual({"permission": rules, "tools": {"bash": True, "read": False}})
            return subprocess.CompletedProcess(argv, 0, json.dumps(value), "")

        boundary = {
            "profile": str(self.control / "policy.sb"),
            "shell": str(self.control / "shell"),
            "scratch": str(self.scratch),
        }
        if private:
            boundary["private_reads"] = containment.private_run_reads(self.workspace, self.run)
        with (
            patch.object(containment, "backend", return_value=containment.SEATBELT),
            patch.dict(containment.KILO_VERSIONS, {containment.SEATBELT: ("7.8.3",)}),
            patch.object(containment.shutil, "which", return_value="/owned/kilo"),
            patch.object(captured_process, "run_metadata", side_effect=native),
            patch.object(containment, "prepare", side_effect=lambda *a, **k: self.prepared.append(k) or boundary),
            patch.object(containment, "configure", side_effect=configure),
            patch.object(containment, "verify"),
            patch.object(toolchain, "discover", return_value={"read_roots": [], "probes": self.probes}),
        ):
            return policy.restrict(
                ["kilo", "run", "--model", "openai/gpt-6.1-sol", "--variant", "medium", "--session", "old"],
                {"PATH": "/bin", "KILO_CONFIG_CONTENT": "{}"},
                self.workspace,
                role="builder" if write_stage else "tester",
                request={"private_run": str(self.run)} if private else {},
                write_stage=write_stage,
            )

    def resolutions(self):
        """The calls that decide this launch: the usual agent's speculative read is set aside."""
        return [call for call in self.calls if call[0][1:] != ["debug", "agent", "code"]]

    def test_one_selected_and_one_final_resolution_preserve_all_native_probes(self):
        argv, child = self.launch(private=True)
        non_tool = [args for args, _ in self.resolutions() if "--params" not in args]
        self.assertEqual(
            [["debug", "config"], ["debug", "agent", self.selected], ["--version"], ["debug", "agent", argv[-1]]],
            [args[1:] for args in non_tool],
        )
        definition = json.loads(child["KILO_CONFIG_CONTENT"])["agent"][argv[-1]]
        bash = list(definition["permission"]["bash"].items())
        # The operator's rules in their order (asks granted, explicit denies kept), then publishing denials.
        self.assertEqual([("*", "allow"), ("git *", "allow"), ("git status*", "allow"), ("rm *", "deny")], bash[:4])
        self.assertEqual(publish_denials(), bash[4:])
        self.assertEqual(self.original["prompt"], definition["prompt"])
        self.assertEqual(12, definition["steps"])
        self.assertEqual("openai/gpt-6.1-sol", definition["model"])
        self.assertEqual("medium", argv[argv.index("--variant") + 1])
        self.assertNotIn("--session", argv)
        probes = [json.loads(args[-1])["command"] for args, _ in self.calls if "--params" in args]
        proof = json.loads((self.control / "conformance.json").read_text())
        self.assertEqual([proof["command"], proof["private_reads"]["command"]], probes[:2])
        self.assertCountEqual(self.probes, probes[2:])
        self.assertEqual(self.probes, [row["command"] for row in proof["toolchain_checks"]])
        self.assertEqual("passed", proof["native_receipt"]["status"])
        self.assertEqual("kilocode", proof["transport"])

    def test_changed_final_policy_or_tools_refuses_before_any_probe(self):
        def action(value, selected):
            value["permission"][1]["action"] = selected
            return value

        def reordered(value):
            value["permission"][2:4] = reversed(value["permission"][2:4])
            return value

        cases = [
            lambda value: action(value, "deny"),
            lambda value: action(value, "ask"),
            lambda value: {**value, "permission": value["permission"][:2]},
            reordered,
            lambda value: {**value, "permission": None},
            lambda value: {**value, "tools": {"bash": True, "read": True}},
            lambda value: [],
        ]
        for change in cases:
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.launch(actual=change)
            self.assertFalse(any("--params" in args for args, _ in self.calls))
            self.assertFalse((self.control / "conformance.json").exists())

    def test_stale_or_malformed_handoff_cannot_replace_the_inline_policy(self):
        def change_policy(args, kwargs, value):
            kwargs["resolved_shell_policy"] = value

        for value in ({}, {"*": "deny", "bash": {"*": "allow"}, "external_directory": "deny"}):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, "Kilo shell policy"):
                self.launch(handoff=lambda args, kwargs: change_policy(args, kwargs, value))
            self.assertFalse(any("--params" in args for args, _ in self.calls))

    def test_a_writing_stage_under_a_kernel_request_changes_files_only_through_the_contained_shell(self):
        # #3770: a Kilo Builder's own shell wrote outside the workspace (a python script through a tracked link), and
        # its edit tool wrote through the same link. Under the kernel request it keeps only the contained shell, whose
        # writes the kernel confines to the workspace, as an OpenCode writer.
        argv, child = self.launch(write_stage=True)
        definition = json.loads(child["KILO_CONFIG_CONTENT"])["agent"][argv[-1]]
        self.assertEqual(["*", "bash", "external_directory"], list(definition["permission"]))
        self.assertEqual("deny", definition["permission"]["*"])
        self.assertEqual([True], [kwargs["allow_write"] for kwargs in self.configured])
        self.assertEqual([True], [kwargs["allow_write"] for kwargs in self.prepared])
        self.assertFalse(self.prepared[0]["verification_copy"], "a writer changes the workspace itself")
        self.launch()
        self.assertEqual([False], [kwargs["allow_write"] for kwargs in self.prepared], "a checker stays read-only")

    def test_resolved_policy_is_limited_to_ordinary_kilo(self):
        for options in (
            {"transport": "opencode", "allow_write": False},
            {"transport": "kilocode", "allow_write": True, "retain_launch_identity": True},
            {"transport": "kilocode", "allow_write": False, "retain_launch_identity": True},
        ):
            with self.subTest(options=options), patch.object(containment.captured, "run_metadata") as run:
                with self.assertRaises(ValueError):
                    containment.configure([], {}, self.workspace, request={}, resolved_shell_policy={}, **options)
                run.assert_not_called()

    def test_every_launch_resolves_the_current_default_agent_and_permissions(self):
        self.launch()
        self.selected = "new-operator-agent"
        self.original["permission"].append({"permission": "bash", "pattern": "git push*", "action": "deny"})
        self.original["prompt"] = "Changed operator prompt"
        argv, child = self.launch()
        self.assertEqual(["debug", "config"], self.resolutions()[0][0][1:])
        self.assertEqual(["debug", "agent", self.selected], self.resolutions()[1][0][1:])
        definition = json.loads(child["KILO_CONFIG_CONTENT"])["agent"][argv[-1]]
        self.assertEqual("deny", definition["permission"]["bash"]["git push*"])
        self.assertEqual(self.original["prompt"], definition["prompt"])

    def test_each_failed_native_probe_still_refuses(self):
        for description in (
            "AutoCode kernel containment conformance (no model)",
            "AutoCode private run-state read denial (no model)",
            "AutoCode selected toolchain startup check (no model)",
        ):

            def fail(params, value):
                if params["description"] == description:
                    value["result"]["metadata"]["exit"] = 1
                return value

            with self.subTest(description=description), self.assertRaises(RuntimeError):
                self.launch(probe=fail, private=True)
            self.assertFalse((self.control / "conformance.json").exists())


# The qualification a Kilo release passes before it joins autocode_tool_containment.KILO_VERSIONS for a sandbox.
@unittest.skipUnless(
    sys.platform in ("linux", "darwin") and os.environ.get("AUTOCODE_KILO_LOCAL_SSE_TEST") == "1",
    "Opt-in original Kilo in bubblewrap (loopback-only network) or Seatbelt; no paid models",
)
class NativeKiloPolicyTests(unittest.TestCase):
    def setUp(self):
        if sys.platform == "linux":
            progress_tests.RealKiloProgressTests.setUp(self)
        else:
            progress_tests.kilo_fixture(self)

    def configured(self, permissions=None):
        config = {
            "enabled_providers": ["localfixture"],
            "model": "localfixture/check",
            "small_model": "localfixture/check",
            "permission": permissions or {"*": "allow"},
            "provider": {
                "localfixture": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Offline fixture",
                    "options": {"baseURL": "http://127.0.0.1:9/v1", "apiKey": "unused-offline-fixture"},
                    "models": {
                        "check": {
                            "name": "Offline",
                            "variants": {"medium": {}},
                            "limit": {"context": 32000, "output": 1024},
                        }
                    },
                }
            },
        }
        return {**self.env, "KILO_CONFIG_CONTENT": json.dumps(config)}

    def debug(self, argv, child, tool, params):
        agent = argv[argv.index("--agent") + 1]
        return subprocess.run(
            [self.kilo, "debug", "agent", agent, "--tool", tool, "--params", json.dumps(params)],
            env=child,
            cwd=self.workspace,
            capture_output=True,
            text=True,
            timeout=40,
        )

    def test_native_requests_use_the_kilo_output_cap_and_operator_precedence(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for delta, finish in (({"role": "assistant", "content": "Fixture complete"}, None), ({}, "stop")):
                    row = {
                        "id": "local-cap",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "check",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                    }
                    self.wfile.write(("data: " + json.dumps(row) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = self.configured()
        config = json.loads(env["KILO_CONFIG_CONTENT"])
        config["small_model"] = "localfixture/check"
        config["provider"]["localfixture"]["options"]["baseURL"] = f"http://127.0.0.1:{server.server_port}/v1"
        config["provider"]["localfixture"]["models"]["check"]["limit"] = {"context": 262144, "output": 128000}
        env["KILO_CONFIG_CONTENT"] = json.dumps(config)
        for overrides, expected in (
            ({}, 64000),
            ({output_cap.VARIABLE: "48000"}, 48000),
            ({output_cap.VARIABLE: "48000", output_cap.KILO_VARIABLE: "56000"}, 56000),
            ({output_cap.KILO_VARIABLE: "invalid"}, 64000),
        ):
            with self.subTest(overrides=overrides):
                requests.clear()
                argv, child, _ = self.provider.launch(
                    "builder",
                    self.workspace,
                    self.root,
                    None,
                    "localfixture/check",
                    "medium",
                    True,
                    env={**env, **overrides},
                )
                result = subprocess.run(
                    argv,
                    input="Say fixture complete.",
                    env=child,
                    cwd=self.workspace,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertTrue(requests, result.stdout)
                self.assertTrue(all(row.get("max_tokens") == expected for row in requests), requests)
                for row in requests:
                    names = {tool["function"]["name"] for tool in row.get("tools", [])}
                    self.assertIn("bash", names)
                    self.assertTrue(names & {"edit", "apply_patch", "write"}, names)
                    self.assertFalse(names & {"task", "question", "plan_enter", "plan_exit"}, names)

    def test_report_recovery_removes_tools_from_actual_native_model_request(self):
        self.check_report_recovery_requests((False, True))

    def test_report_only_recovery_needs_no_kernel_shell_or_tool_conformance(self):
        with patch.object(policy.containment, "configure", side_effect=AssertionError("Report repair granted a shell")):
            self.check_report_recovery_requests((True,))

    def check_report_recovery_requests(self, recovering_states):
        requests = []
        report = '{"summary":"Evidence insufficient; return a concern","concerns":[]}'
        role_prompt = "OPERATOR_REVIEW_PROMPT_SENTINEL: review only; return the supplied report."

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for delta, finish in (({"role": "assistant", "content": report}, None), ({}, "stop")):
                    row = {
                        "id": "local-review",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "check",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                    }
                    self.wfile.write(("data: " + json.dumps(row) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = self.configured()
        config = json.loads(env["KILO_CONFIG_CONTENT"])
        config["provider"]["localfixture"]["options"]["baseURL"] = f"http://127.0.0.1:{server.server_port}/v1"
        config["default_agent"] = "code"
        config["agent"] = {"code": {"prompt": role_prompt}}
        env["KILO_CONFIG_CONTENT"] = json.dumps(config)
        run_dir = self.workspace / ".autocode" / "runs" / "prompt-policy"
        run_dir.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True, env=env)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.workspace),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "Fixture baseline",
            ],
            check=True,
            env=env,
        )
        for recovering in recovering_states:
            with self.subTest(recovering=recovering), patch.dict(os.environ, env, clear=True):
                requests.clear()
                argv, child, _, worker = launch.prepare(
                    engine="opencode",
                    adapter=self.provider,
                    role="task_planner",
                    route_role="plan_reviewer",
                    workspace=self.workspace,
                    run_dir=run_dir,
                    session="old-session",
                    model="localfixture/check",
                    effort="medium",
                    allow_write=False,
                    planning=True,
                    report=None,
                    schema=None,
                    prompt_file=None,
                    sandbox="read-only",
                    transport_args=[],
                    chatgpt=False,
                    provider=None,
                    settings={},
                    planning_report_recovery=recovering,
                )
                result = subprocess.run(
                    argv,
                    input="Return the supplied JSON report.",
                    env=child,
                    cwd=self.workspace,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertTrue(requests, result.stdout)
                for row in requests:
                    system = [message["content"] for message in row["messages"] if message["role"] == "system"]
                    self.assertIn(
                        role_prompt, json.dumps(system), "Restriction must retain the selected agent's prompt"
                    )
                names = {tool["function"]["name"] for row in requests for tool in row.get("tools", [])}
                if recovering:
                    self.assertEqual(set(), names, "Recovery must not advertise exploratory tools")
                    self.assertIn("all tools disabled", launch.stage_record(worker)["isolation"])
                    attempted = self.debug(argv, child, "read", {"filePath": str(self.workspace / "fixture.txt")})
                    self.assertNotEqual(0, attempted.returncode, attempted.stdout)
                else:
                    # Every Planner has a shell (owner decision 2026-10-21): the kernel shell does its reading
                    # where it exists; on macOS Kilo's own shell sits beside the read tools (#1766).
                    self.assertIn("bash", names)
                    if worker.get("tool_containment"):
                        self.assertEqual({"bash"}, names)
                    else:
                        self.assertTrue({"read", "glob", "grep"}.issubset(names), names)
                self.assertNotIn("--session", argv)
                self.assertEqual("localfixture/check", worker["model"])
                self.assertIn(report.replace('"', '\\"'), result.stdout)

    def test_a_report_correction_resumes_the_stage_session_with_its_locked_shell_and_the_same_request_prefix(self):
        """The cached correction (kilo/opencode): same tools, same shell path, the shell refuses every command."""
        requests, calls = [], []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(body)
                turn = len(calls)
                calls.append(turn)
                answered = any(message["role"] == "tool" for message in body["messages"])
                if turn >= 1 and not answered:
                    # The correction's model asks for a command and for a file read.
                    deltas = [
                        {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_bash",
                                    "type": "function",
                                    "function": {
                                        "name": "bash",
                                        "arguments": json.dumps({"command": "touch pwned.txt", "description": "x"}),
                                    },
                                },
                                {
                                    "index": 1,
                                    "id": "call_read",
                                    "type": "function",
                                    "function": {"name": "read", "arguments": json.dumps({"filePath": "fixture.txt"})},
                                },
                            ],
                        }
                    ]
                    finish = "tool_calls"
                else:
                    deltas, finish = [{"role": "assistant", "content": '{"summary":"report"}'}], "stop"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for delta, reason in ((deltas[0], None), ({}, finish)):
                    row = {
                        "id": "local",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "check",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
                    }
                    self.wfile.write(("data: " + json.dumps(row) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = self.configured()
        config = json.loads(env["KILO_CONFIG_CONTENT"])
        config["provider"]["localfixture"]["options"]["baseURL"] = f"http://127.0.0.1:{server.server_port}/v1"
        env["KILO_CONFIG_CONTENT"] = json.dumps(config)
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "add", "fixture.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(self.workspace), "-c", "user.name=F", "-c", "user.email=f@example.test"]
            + ["commit", "-qm", "fixture"],
            check=True,
        )
        run = self.workspace / ".autocode/runs/correct"
        run.mkdir(parents=True)

        def prepare(**options):
            with patch.dict(os.environ, env, clear=True):
                return launch.prepare(
                    engine="opencode",
                    adapter=self.provider,
                    role="tester",
                    route_role="tester",
                    workspace=self.workspace,
                    run_dir=run,
                    model="localfixture/check",
                    effort="medium",
                    allow_write=False,
                    report=None,
                    schema=None,
                    prompt_file=None,
                    transport_args=[],
                    chatgpt=False,
                    provider=None,
                    source_paths=["fixture.txt"],
                    **options,
                )

        def run_stage(argv, child, prompt):
            result = subprocess.run(
                argv, input=prompt, env=child, cwd=self.workspace, capture_output=True, text=True, timeout=120
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return result

        argv, child, _, worker = prepare(session=None, planning=False, sandbox="workspace-write")
        first = run_stage(argv, child, "Return the report.")
        rows = [json.loads(line) for line in first.stdout.splitlines() if line.startswith("{")]
        session = next(row["sessionID"] for row in rows if row.get("sessionID"))
        boundary = worker["tool_containment"]
        self.assertTrue(containment.can_lock_for_report_correction(boundary, self.workspace))
        calls_before = len(requests)
        argv2, child2, _, worker2 = prepare(
            session=session,
            planning=True,
            sandbox="read-only",
            report_only=True,
            planning_report_recovery=True,
            locked_containment=boundary,
        )
        self.assertEqual(session, argv2[argv2.index("--session") + 1])
        self.assertEqual(session, worker2["provider_session"])
        self.assertIs(True, worker2["tool_containment"]["report_correction_locked"])
        self.assertEqual(boundary["shell"], worker2["tool_containment"]["shell"])
        self.assertEqual(boundary["shell_sha256"], worker2["tool_containment"]["shell_sha256"])
        self.assertIn("report-only correction", launch.stage_record(worker2)["isolation"])
        launch.verify_containment(worker2)
        prompt = "Return only the corrected JSON report."
        self.assertEqual(prompt, launch.containment_prompt(prompt, worker2))
        run_stage(argv2, child2, prompt)
        first_request, correction = requests[0], requests[calls_before]
        prefix = lambda body: (  # noqa: E731
            [m for m in body["messages"] if m["role"] == "system"],
            body["tools"],
        )
        self.assertEqual(prefix(first_request), prefix(correction), "the cached conversation prefix must match")
        self.assertEqual(["bash"], [tool["function"]["name"] for tool in correction["tools"]])
        results = {m["tool_call_id"]: m["content"] for m in requests[-1]["messages"] if m["role"] == "tool"}
        self.assertIn(containment.REPORT_LOCK_MESSAGE, results["call_bash"])
        self.assertNotIn("LOCAL_TOOL_RESULT_SENTINEL", results.get("call_read", ""))
        self.assertFalse((self.workspace / "pwned.txt").exists())
        # A stage that did not run in this boundary, or that is not read-only, cannot be given a locked session.
        with self.assertRaises(util.Paused):
            prepare(session=session, planning=True, sandbox="read-only", report_only=True, locked_containment={})
        with self.assertRaises(util.Paused):
            prepare(session=None, planning=True, sandbox="read-only", report_only=True, locked_containment=boundary)

    def test_planning_blocks_real_write_shell_background_and_preserves_read_denial(self):
        for permissions, read_allowed in (({"*": "allow"}, True), ({"*": "allow", "read": "deny"}, False)):
            argv, child, _ = self.provider.launch(
                "planner",
                self.workspace,
                self.root,
                "old-session",
                "localfixture/check",
                "medium",
                False,
                planning=True,
                env=self.configured(permissions),
            )
            self.assertNotIn("--session", argv)
            read = self.debug(argv, child, "read", {"filePath": str(self.workspace / "fixture.txt")})
            self.assertEqual(0 if read_allowed else 1, read.returncode, read.stderr)
            for tool, params in (
                ("write", {"filePath": str(self.workspace / "forbidden.txt"), "content": "bad"}),
                ("bash", {"command": "touch forbidden.txt", "description": "attempted write"}),
                ("background_process", {"action": "start", "command": "touch forbidden.txt"}),
            ):
                attempted = self.debug(argv, child, tool, params)
                self.assertNotEqual(0, attempted.returncode, attempted.stdout)
                self.assertFalse((self.workspace / "forbidden.txt").exists())

    def test_readonly_tester_executes_checks_but_cannot_modify_source(self):
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "add", "fixture.txt"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.workspace),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        run = self.workspace / ".autocode/runs/check"
        run.mkdir(parents=True)
        with patch.dict(
            os.environ, self.configured({"*": "allow", "bash": {"*": "deny", "echo *": "allow"}}), clear=True
        ):
            with self.assertRaisesRegex(RuntimeError, "Native tool permissions deny") as refused:
                launch.prepare(
                    engine="opencode",
                    adapter=self.provider,
                    role="tester",
                    route_role="tester",
                    workspace=self.workspace,
                    run_dir=run,
                    session=None,
                    model="localfixture/check",
                    effort="medium",
                    allow_write=False,
                    planning=False,
                    report=None,
                    schema=None,
                    prompt_file=None,
                    sandbox="workspace-write",
                    transport_args=[],
                    chatgpt=False,
                    provider=None,
                    source_paths=["fixture.txt"],
                )
            self.assertNotIn("Restore qualified", str(refused.exception))
            self.assertNotIn("allow-uncontained-tools", str(refused.exception))
        with patch.dict(os.environ, self.configured(), clear=True):
            argv, child, _, worker = launch.prepare(
                engine="opencode",
                adapter=self.provider,
                role="tester",
                route_role="tester",
                workspace=self.workspace,
                run_dir=run,
                session=None,
                model="localfixture/check",
                effort="medium",
                allow_write=False,
                planning=False,
                report=None,
                schema=None,
                prompt_file=None,
                sandbox="workspace-write",
                transport_args=[],
                chatgpt=False,
                provider=None,
                source_paths=["fixture.txt"],
            )
        launch.verify_containment(worker)
        scratch = Path(worker["tool_containment"]["scratch"])
        import shlex

        command = (
            "test "
            + shlex.quote((self.workspace / "fixture.txt").read_text().strip())
            + " = LOCAL_TOOL_RESULT_SENTINEL && ! (printf bad > "
            + shlex.quote(str(self.workspace / "fixture.txt"))
            + ") && printf passed > "
            + shlex.quote(str(scratch / "test-result"))
        )
        result = self.debug(argv, child, "bash", {"command": command, "description": "Check read-only source boundary"})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(0, json.loads(result.stdout)["result"]["metadata"]["exit"], result.stdout)
        self.assertEqual("LOCAL_TOOL_RESULT_SENTINEL\n", (self.workspace / "fixture.txt").read_text())
        self.assertEqual("passed", (scratch / "test-result").read_text())
        attempted = self.debug(
            argv, child, "write", {"filePath": str(self.workspace / "forbidden.txt"), "content": "bad"}
        )
        self.assertNotEqual(0, attempted.returncode)
        self.assertFalse((self.workspace / "forbidden.txt").exists())
        self.assertIn("Kernel-constrained Kilo shell", launch.stage_record(worker)["isolation"])

    def test_stock_kilo_default_agent_passes_kernel_containment_out_of_the_box(self):
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "add", "fixture.txt"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.workspace),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        stock_env = self.configured()
        config = json.loads(stock_env["KILO_CONFIG_CONTENT"])
        config.pop("permission", None)
        stock_env["KILO_CONFIG_CONTENT"] = json.dumps(config)
        for index, (role, allow_write) in enumerate((("tester", False), ("builder", True))):
            run = self.workspace / ".autocode/runs" / f"stock-{index}"
            run.mkdir(parents=True)
            with self.subTest(role=role), patch.dict(os.environ, stock_env, clear=True):
                argv, child, _, worker = launch.prepare(
                    engine="opencode",
                    adapter=self.provider,
                    role=role,
                    route_role=role,
                    workspace=self.workspace,
                    run_dir=run,
                    session=None,
                    model="localfixture/check",
                    effort="medium",
                    allow_write=allow_write,
                    planning=False,
                    report=None,
                    schema=None,
                    prompt_file=None,
                    sandbox="workspace-write",
                    transport_args=[],
                    chatgpt=False,
                    provider=None,
                    source_paths=["fixture.txt"],
                )
            launch.verify_containment(worker)
            ran = self.debug(argv, child, "bash", {"command": "git status --short", "description": "stock shell"})
            self.assertEqual(0, ran.returncode, ran.stderr)
            self.assertEqual(0, json.loads(ran.stdout)["result"]["metadata"]["exit"], ran.stdout)

    def test_a_builder_writes_the_workspace_through_its_shell_but_nothing_outside_it(self):
        # #3770: a Kilo Builder's shell and edit tool wrote through a tracked link into a sibling directory.
        outside = self.root / "shared"
        outside.mkdir()
        (outside / "discount.py").write_text("RATE = 1\n")
        (self.workspace / "discount.py").symlink_to(outside / "discount.py")
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "add", "fixture.txt", "discount.py"], check=True)
        run = self.workspace / ".autocode/runs/build"
        run.mkdir(parents=True)
        with patch.dict(os.environ, self.configured(), clear=True):
            argv, child, _, worker = launch.prepare(
                engine="opencode",
                adapter=self.provider,
                role="builder",
                route_role="builder",
                workspace=self.workspace,
                run_dir=run,
                session=None,
                model="localfixture/check",
                effort="medium",
                allow_write=True,
                planning=False,
                report=None,
                schema=None,
                prompt_file=None,
                sandbox="workspace-write",
                transport_args=[],
                chatgpt=False,
                provider=None,
                source_paths=["fixture.txt"],
            )
        launch.verify_containment(worker)
        import shlex

        written = self.debug(
            argv,
            child,
            "bash",
            {"command": "printf changed > " + shlex.quote(str(self.workspace / "fixture.txt")), "description": "w"},
        )
        self.assertEqual(0, json.loads(written.stdout)["result"]["metadata"]["exit"], written.stdout)
        self.assertEqual("changed", (self.workspace / "fixture.txt").read_text())
        # The link's target is readable, so the project's own code loads (owner decision 2026-11-17).
        shown = self.debug(argv, child, "bash", {"command": "cat discount.py", "description": "read through link"})
        self.assertEqual(0, json.loads(shown.stdout)["result"]["metadata"]["exit"], shown.stdout)
        self.assertIn("RATE = 1", shown.stdout)
        for command in (
            "printf bad > " + shlex.quote(str(self.workspace / "discount.py")),
            "printf bad > " + shlex.quote(str(outside / "new.py")),
        ):
            escaped = self.debug(argv, child, "bash", {"command": command, "description": "escape"})
            self.assertNotEqual(0, json.loads(escaped.stdout)["result"]["metadata"]["exit"], escaped.stdout)
        attempted = self.debug(
            argv, child, "edit", {"filePath": str(self.workspace / "discount.py"), "oldString": "1", "newString": "2"}
        )
        self.assertNotEqual(0, attempted.returncode)
        self.assertEqual("RATE = 1\n", (outside / "discount.py").read_text())
        self.assertFalse((outside / "new.py").exists())
