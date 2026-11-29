"""A connection-change pause names what changed and never shows a digest."""

import copy
import unittest
from unittest.mock import MagicMock

import autocode_role_transport as role_transport
import autocode_transport_difference as difference
import autocode_util as util

DIGEST = "a" * 64
OTHER = "b" * 64


def claude_identity(**environment):
    """The shape ``providers.claude.local_settings`` saves for a run."""
    return {
        "engine": "claude",
        "identity_version": 2,
        "adapter": "claude-adapter-1",
        "launch_policy_sha256": DIGEST,
        "executable": "/opt/homebrew/bin/claude",
        "version": "2.1.299",
        "project_settings_sha256": None,
        "environment_sha256": {"ANTHROPIC_BASE_URL": None, "CLAUDE_CONFIG_DIR": None, **environment},
    }


class DescribeTests(unittest.TestCase):
    def test_a_variable_set_only_where_the_run_started_is_named_without_its_value(self):
        # The live run of 2026-11-28: started where ANTHROPIC_BASE_URL was set, resumed where it was not.
        saved = claude_identity(ANTHROPIC_BASE_URL=DIGEST)
        current = claude_identity()
        said = difference.describe(current, saved)
        self.assertEqual("ANTHROPIC_BASE_URL was set when the run started but is not set now", said)
        self.assertNotIn(DIGEST, said)
        self.assertEqual(
            "ANTHROPIC_BASE_URL is set now but was not set when the run started",
            difference.describe(saved, current),
        )

    def test_a_changed_value_says_only_that_it_differs(self):
        said = difference.describe(claude_identity(CLAUDE_CONFIG_DIR=OTHER), claude_identity(CLAUDE_CONFIG_DIR=DIGEST))
        self.assertEqual("CLAUDE_CONFIG_DIR has different contents from when the run started", said)
        self.assertNotIn(DIGEST, said)
        self.assertNotIn(OTHER, said)

    def test_plain_fields_show_both_values_and_digests_show_neither(self):
        saved = claude_identity()
        current = {**copy.deepcopy(saved), "version": "2.1.300", "launch_policy_sha256": OTHER}
        said = difference.describe(current, saved)
        self.assertIn("launch_policy_sha256 has different contents from when the run started", said)
        self.assertIn("version was '2.1.299' when the run started and is '2.1.300' now", said)
        self.assertNotIn(DIGEST, said)
        self.assertNotIn(OTHER, said)

    def test_settings_files_with_dots_in_their_paths_are_named_whole(self):
        saved = {"config_hashes": {"/home/a/.config/opencode/opencode.json": DIGEST}, "environment_config_hashes": {}}
        current = {
            "config_hashes": {"/home/a/.config/opencode/opencode.json": OTHER, "/w/opencode.jsonc": DIGEST},
            "environment_config_hashes": {"OPENCODE_PERMISSION": DIGEST},
        }
        said = difference.describe(current, saved).split("; ")
        self.assertEqual(
            [
                "the settings file /home/a/.config/opencode/opencode.json has different contents from when the run "
                "started",
                "the settings file /w/opencode.jsonc is present now but was absent when the run started",
                "OPENCODE_PERMISSION is set now but was not set when the run started",
            ],
            said,
        )

    def test_none_and_missing_are_the_same_and_equal_identities_add_nothing(self):
        self.assertEqual("", difference.describe({"a": None, "b": {}}, {"c": {"d": None}}))
        self.assertEqual("Base", difference.reason("Base", claude_identity(), claude_identity()))

    def test_many_differences_are_counted_after_the_first_few(self):
        said = difference.describe({str(n): n for n in range(6)}, {})
        self.assertTrue(said.endswith("; and 2 more"), said)
        self.assertEqual(difference.MAX_NAMED + 1, len(said.split("; ")))


class RoleTransportPauseTests(unittest.TestCase):
    def test_a_per_role_tool_pause_names_the_changed_variable(self):
        saved = claude_identity(ANTHROPIC_BASE_URL=DIGEST)
        facade = MagicMock(CONFIGURED=True)
        facade.local_settings.return_value = claude_identity()
        facade.transport_drift.side_effect = lambda current, checkpoint: current != checkpoint
        settings = {"roles": {"tester": {}}}
        entry = {"provider": "claude", "identity": saved}
        with (
            unittest.mock.patch.object(role_transport, "entry", return_value=entry),
            unittest.mock.patch.object(role_transport.providers, "resolve", return_value=facade),
            self.assertRaises(util.Paused) as refused,
        ):
            role_transport.adapter(settings, "tester", object(), "/project")
        self.assertEqual("PAUSED_TRANSPORT_CHANGED", refused.exception.status)
        self.assertEqual(
            "The saved tester tool identity changed; no fallback: "
            "ANTHROPIC_BASE_URL was set when the run started but is not set now",
            str(refused.exception),
        )


if __name__ == "__main__":
    unittest.main()
