"""A refused model-free shell check names the command and the rule that refused it."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import autocode_shell_rule as shell_rule
import autocode_tool_containment as containment
from providers import kilocode_policy

DENIAL = "The user has specified a rule which prevents you from using this specific tool call. private-config-secret"
# Kilo's stock bash permission (docs/providers.md) after a restricted stage turns its asks into denies, with the
# person's own allows; the live runs of 2026-11-28 had this shape.
STAGE_RULES = {"*": "deny", "cat *": "allow", "ls *": "allow", "git status *": "allow", "*>*": "deny"}


def bash_args(command):
    return ["--tool", "bash", "--params", json.dumps({"command": command, "description": "check", "timeout": 1})]


class DecidingTests(unittest.TestCase):
    def test_the_last_matching_pattern_decides(self):
        self.assertEqual(("git status *", "allow"), shell_rule.deciding("git status --short", STAGE_RULES))
        self.assertEqual(("*>*", "deny"), shell_rule.deciding("cat a > b", STAGE_RULES))
        self.assertEqual(("*", "deny"), shell_rule.deciding("/opt/homebrew/bin/git status --short", STAGE_RULES))
        self.assertEqual(("ls *", "allow"), shell_rule.deciding("ls", STAGE_RULES))
        self.assertIsNone(shell_rule.deciding("pytest", {"git *": "allow"}))
        self.assertEqual(("*", "deny"), shell_rule.deciding("anything", "deny"))

    def test_the_kilo_capture_check_reads_the_same_answer(self):
        policy = {"bash": {"*": "deny", "printf *": "allow"}}
        kilocode_policy.require_capture(policy, role="builder", capture_command="printf ok")
        with self.assertRaises(containment.NativePermissionDenied):
            kilocode_policy.require_capture(policy, role="builder", capture_command="tee out")
        with self.assertRaises(containment.NativePermissionDenied):
            kilocode_policy.require_capture(
                {"bash": {"printf *": "allow", "*": "deny"}}, role="tester", capture_command="printf ok"
            )

    def test_a_probe_command_is_read_only_from_a_bash_tool_call(self):
        self.assertEqual("ls", shell_rule.probe_command(bash_args("ls")))
        self.assertIsNone(shell_rule.probe_command([]))
        self.assertIsNone(shell_rule.probe_command(["--tool", "read", "--params", "{}"]))
        self.assertIsNone(shell_rule.probe_command(["--tool", "bash", "--params", "not json"]))


class RefusalTests(unittest.TestCase):
    def refuse(self, command, rules):
        child = {"KILO_CONFIG_CONTENT": json.dumps({"agent": {"autocode_builder_1": {"permission": {"bash": rules}}}})}
        debug = containment._native_debug(["/k/kilo", "debug", "agent", "autocode_builder_1"], "/w", child)
        refused = SimpleNamespace(returncode=1, stdout="", stderr=DENIAL)
        with (
            patch.object(containment.captured, "run_metadata", return_value=refused),
            self.assertRaises(containment.NativePermissionDenied) as caught,
        ):
            debug(bash_args(command))
        return str(caught.exception)

    def test_a_refused_toolchain_check_names_its_command_and_the_deciding_rule(self):
        said = self.refuse("/opt/homebrew/bin/git status --short", STAGE_RULES)
        self.assertIn("It refused `/opt/homebrew/bin/git status --short` under the rule `*`: deny", said)
        self.assertIn("treats each ask as a deny", said)
        self.assertIn("No provider launched", said)
        self.assertNotIn("private-config-secret", said)

    def test_the_shell_probe_names_the_redirect_rule(self):
        said = self.refuse(': > "$AUTOCODE_SCRATCH/conformance-capture"', STAGE_RULES)
        self.assertIn("under the rule `*>*`: deny", said)

    def test_a_long_command_is_shortened_and_a_missing_rule_is_said(self):
        said = self.refuse("python -c '" + "x" * 300 + "'", {"git *": "allow"})
        self.assertIn("…`, which no rule in the stage's bash permission allows", said)
        self.assertLess(len(said), 700)

    def test_a_call_without_a_command_keeps_the_general_advice(self):
        child = {}
        debug = containment._native_debug(["/k/kilo", "debug", "agent", "a"], "/w", child)
        refused = SimpleNamespace(returncode=1, stdout="", stderr=DENIAL)
        with (
            patch.object(containment.captured, "run_metadata", return_value=refused),
            self.assertRaisesRegex(containment.NativePermissionDenied, "Review the provider's effective shell"),
        ):
            debug()


if __name__ == "__main__":
    unittest.main()
