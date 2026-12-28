"""Moving one job to another connected tool at a quota stop: the answer's form and the saved binding."""

import copy
import unittest
from unittest import mock

import autocode_operational_disposition as disposition
import autocode_quota_route as quota_route
import autocode_role_transport as role_transport
import autocode_route_tool as route_tool
import autocode_util as util


def settings(engine="opencode"):
    return {
        "engine": engine,
        "provider": "kilo",
        "roles": {"tester": {"engine": engine, "model": "anthropic/claude-x", "provider": "kilo"}},
    }


IDENTITY = {"engine": "claude_code", "identity_version": 1, "executable": "/usr/bin/claude", "config_sha256": "a" * 64}


class RouteToolTests(unittest.TestCase):
    def test_only_a_bare_tool_name_before_a_colon_names_a_tool(self):
        cases = {
            "claude_code:anthropic/claude-x": ("claude_code", "anthropic/claude-x"),
            "kilo:openrouter/x:free": ("kilo", "openrouter/x:free"),
            "openrouter/x:free": (None, "openrouter/x:free"),
            "ollama/llama3:8b": (None, "ollama/llama3:8b"),
            "gpt-6-luna": (None, "gpt-6-luna"),
            "Kilo:x/y": (None, "Kilo:x/y"),
        }
        for answer, expected in cases.items():
            with self.subTest(answer=answer):
                self.assertEqual(expected, role_transport.split_answer(answer))

    def test_a_move_and_a_move_back_leave_every_other_role_alone(self):
        saved = settings()
        saved["roles"]["builder"] = {"engine": "opencode", "model": "openai/gpt-x", "provider": "kilo"}
        original = copy.deepcopy(saved)
        role_transport.rebind(saved, "tester", "claude_code", IDENTITY)
        self.assertEqual("claude_code", saved["roles"]["tester"]["provider"])
        self.assertEqual(
            {"provider": "claude_code", "identity": IDENTITY},
            saved["transport_identities"]["role:tester"],
        )
        self.assertEqual(original["roles"]["builder"], saved["roles"]["builder"])
        role_transport.rebind(saved, "tester", "kilo", None)
        self.assertEqual("kilo", saved["roles"]["tester"]["provider"])
        self.assertNotIn("role:tester", saved["transport_identities"])

    def test_codex_run_can_move_its_external_role_to_a_connected_tool(self):
        saved = settings("codex")
        saved["provider"] = "opencode"
        saved["roles"]["tester"].update(engine="opencode", provider="agy")
        saved["transport_identities"] = {"role:tester": {"provider": "agy", "identity": {**IDENTITY, "engine": "agy"}}}
        facade = mock.Mock(CONFIGURED=False)
        identity = {
            "engine": "opencode",
            "identity_version": 2,
            "executable": "/bin/opencode",
            "config_hashes": {},
            "environment_config_hashes": {},
        }
        facade.local_settings.return_value = identity
        with mock.patch.object(route_tool.providers, "resolve", return_value=facade):
            moved = route_tool.prepare(
                saved, "tester", "opencode", "xiaomi/mimo", {"pause_status": "PAUSED_BUDGET"}, facade, "/project"
            )
        self.assertEqual({"provider": "opencode", "identity": identity}, moved["binding"])
        facade.check_models.assert_called_once()
        facade.check_subscription_routes.assert_called_once()
        with self.assertRaisesRegex(ValueError, "cannot move back to the native Codex engine"):
            route_tool.prepare(
                saved, "tester", "codex", "gpt-6-sol", {"pause_status": "PAUSED_BUDGET"}, facade, "/project"
            )
        state = {"settings": saved, "user_events": []}
        previous = copy.deepcopy(saved)
        quota_route.assign(state, "tester", "xiaomi/mimo", at="now", via="answer", tool=moved["binding"])
        self.assertEqual(
            previous, disposition._authenticated_recovery_settings(state, util.digest(previous), state["user_events"])
        )
        tampered = copy.deepcopy(state)
        tampered["settings"]["transport_identities"]["role:tester"]["identity"]["executable"] = "/other/opencode"
        self.assertIsNone(
            disposition._authenticated_recovery_settings(tampered, util.digest(previous), tampered["user_events"])
        )
        self.assertEqual("opencode", saved["roles"]["tester"]["provider"])
        self.assertEqual(identity, role_transport.entry(saved, "tester")["identity"])
        self.assertEqual("codex", saved["engine"])
        self.assertEqual("agy", quota_route.unassigned(state, saved)["roles"]["tester"]["provider"])
        saved["transport_identities"].pop("role:tester")
        with self.assertRaisesRegex(ValueError, "identity is missing"):
            role_transport.entry(saved, "tester")

    def test_only_a_quota_stop_on_a_connected_tool_moves_a_job(self):
        quota = {"pause_status": "PAUSED_BUDGET"}
        self.assertIsNone(route_tool.prepare(settings(), "tester", "kilo", "x/y", {}, None, None))
        for saved, origin, refusal in (
            (settings(), {"pause_status": "PAUSED_CONTENT_FILTER"}, "Only a quota stop"),
            (settings(), {"pause_status": "PAUSED_TIMEOUT_RECOVERY"}, "Only a quota stop"),
            (settings("codex"), quota, "Codex keeps its own"),
        ):
            with self.subTest(origin=origin, engine=saved["engine"]):
                with self.assertRaisesRegex(ValueError, refusal):
                    route_tool.prepare(saved, "tester", "claude_code", "x/y", origin, None, None)


if __name__ == "__main__":
    unittest.main()


class InvestigatorToolTests(unittest.TestCase):
    def test_a_quota_answer_moving_the_investigator_keeps_the_tool_with_its_pin(self):
        # The Investigator's route and binding exist only while it runs; its pin is what the next one reads.
        saved = settings()
        saved["roles"]["stuck_investigator"] = {"engine": "opencode", "model": "anthropic/claude-x", "provider": None}
        state = {"settings": saved, "user_events": []}
        quota_route.assign(
            state,
            "stuck_investigator",
            "claude-y",
            at="t",
            via="answer",
            tool={"provider": "claude_code", "identity": IDENTITY},
        )
        pin = saved["stuck_investigation"]
        self.assertEqual("claude_code", pin["route"]["provider"])
        self.assertEqual({"provider": "claude_code", "identity": IDENTITY}, pin["transport"])
        undone = quota_route.unassigned(state, saved)
        self.assertNotIn("stuck_investigation", undone)
        # A later answer back on the run's own tool drops the binding, and undoing it puts the binding back.
        state["user_events"] = []
        quota_route.assign(
            state, "stuck_investigator", "x/y", at="t2", via="answer", tool={"provider": "kilo", "identity": None}
        )
        self.assertNotIn("transport", saved["stuck_investigation"])
        restored = quota_route.unassigned(state, saved)["stuck_investigation"]
        self.assertEqual({"provider": "claude_code", "identity": IDENTITY}, restored["transport"])
        self.assertEqual("claude-y", restored["route"]["model"])
