"""#4473: a signed-in tool's own update mid-run no longer stops the run for the person.

Live runs, 2026-12-03: the Antigravity CLI updated itself from 1.5.22 to 1.5.23 while three runs on the
owner's Mac were in flight. Each paused PAUSED_TRANSPORT_CHANGED ("version was '1.5.22' when the run
started and is '1.5.23' now"): one with its finished Plan Reviewer's answer set aside, two with no
recovery that worked.
"""

import copy
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_joint_transport as joint_transport
import autocode_providers as providers
import autocode_role_transport as role_transport
import autocode_tool_update as tool_update
from autocode_util import Paused

SAVED = {
    "engine": "agy",
    "identity_version": 2,
    "adapter": "agy-v1",
    "launch_policy_sha256": "a" * 64,
    "executable": "/opt/homebrew/bin/agy",
    "version": "1.5.22",
}


class _Agy:
    CONFIGURED = True
    NAME = "agy"

    def __init__(self, current):
        self.current = current

    def local_settings(self, _workspace=None):
        return copy.deepcopy(self.current)

    @staticmethod
    def transport_drift(current, checkpoint):
        return current != checkpoint

    @staticmethod
    def check_subscription_routes(_routes, _workspace):
        return None


def mixed_run():
    """A Claude Code run whose Plan Reviewer, and the derived role copied from it, run on agy."""
    binding = {"provider": "agy", "identity": copy.deepcopy(SAVED)}
    return {
        "engine": "opencode",
        "provider": "claude",
        "roles": {
            "builder": {"engine": "opencode", "model": "claude-sonnet-5-5"},
            "plan_reviewer": {"engine": "opencode", "provider": "agy", "model": "gemini-4-neon"},
            "architect": {"engine": "opencode", "provider": "agy", "model": "gemini-4-neon"},
        },
        "transport_identities": {"role:plan_reviewer": binding, "role:architect": copy.deepcopy(binding)},
    }


class ToolUpdateTests(unittest.TestCase):
    def adapter(self, settings, current):
        with patch.object(providers, "resolve", return_value=_Agy(current)):
            return role_transport.adapter(settings, "plan_reviewer", None, Path("/ws"))

    def test_a_version_only_update_is_recorded_and_the_stage_goes_on(self):
        settings = mixed_run()
        updated = {**SAVED, "version": "1.5.23"}
        facade = self.adapter(settings, updated)
        self.assertEqual("agy", facade.NAME)
        for key in ("role:plan_reviewer", "role:architect"):
            self.assertEqual(updated, settings["transport_identities"][key]["identity"], key)
        [row] = settings["tool_updates"]
        self.assertEqual(
            ("role:plan_reviewer", "agy", "1.5.22", "1.5.23"), (row["binding"], row["tool"], row["from"], row["to"])
        )
        self.assertIn("#4473", row["reason"])
        role_transport.validate(settings)
        # Read again (its report, the next stage), nothing differs and nothing more is recorded.
        self.adapter(settings, updated)
        self.assertEqual(1, len(settings["tool_updates"]))

    def test_any_other_change_still_pauses_for_the_person_and_changes_nothing(self):
        for name, current in (
            ("another executable", {**SAVED, "version": "1.5.23", "executable": "/usr/local/bin/agy"}),
            ("another launch policy", {**SAVED, "launch_policy_sha256": "b" * 64}),
            ("no version read", {**SAVED, "version": None}),
        ):
            with self.subTest(name):
                settings = mixed_run()
                before = copy.deepcopy(settings)
                with self.assertRaises(Paused) as caught:
                    self.adapter(settings, current)
                self.assertEqual("PAUSED_TRANSPORT_CHANGED", caught.exception.status)
                self.assertEqual(before, settings)

    def test_the_joint_planning_check_follows_the_same_update(self):
        settings = mixed_run()
        settings["roles"] = {"plan_reviewer": settings["roles"]["plan_reviewer"]}
        settings["transport_identities"] = {
            "role:plan_reviewer": settings["transport_identities"]["role:plan_reviewer"]
        }
        updated = {**SAVED, "version": "1.5.23"}
        with patch.object(providers, "resolve", return_value=_Agy(updated)):
            joint_transport.check(
                {"settings": settings},
                Path("/ws"),
                engine_for=lambda _settings, _role: "opencode",
                support=None,
                opencode=None,
                check_subscription=None,
            )
        self.assertEqual(updated, settings["transport_identities"]["role:plan_reviewer"]["identity"])
        self.assertEqual("1.5.23", settings["tool_updates"][-1]["to"])

    def test_version_only_reads_the_one_identity_difference(self):
        self.assertTrue(tool_update.version_only({**SAVED, "version": "2"}, SAVED))
        self.assertFalse(tool_update.version_only(SAVED, SAVED))
        self.assertFalse(tool_update.version_only({**SAVED, "version": "2", "adapter": "x"}, SAVED))
        self.assertFalse(tool_update.version_only("current", "saved"))


if __name__ == "__main__":
    unittest.main()
