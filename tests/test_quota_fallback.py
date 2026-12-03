"""#4465: a quota stop moves the stopped stage to another signed-in tool, not to a question for the person.

The live case: a Claude Code run whose checks ran on GPT-6.2 Sol through Codex. Codex said "You've hit your
usage limit", no other Codex model could take the Plan Reviewer (they share the account), and the run asked
the person to type ``TOOL:MODEL`` although Antigravity and Claude Code were signed in with quota left.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_quota_fallback as quota_fallback
import autocode_quota_route as quota_route
import autocode_route_recovery as route_recovery

QUOTA_EVENT = {"type": "error", "error": {"message": "You've hit your usage limit. Try again at 10:20 PM."}}


class Facade(SimpleNamespace):
    """A connected tool that passes the launch checks, or refuses them when ``refuse`` is set."""

    CONFIGURED = True

    def login_check(self, workspace):
        if self.refuse:
            raise RuntimeError(f"{self.name} is not signed in")
        return {}

    def check_models(self, routes, workspace):
        for route in routes.values():
            if route["model"] not in self.DEFAULT_MODELS.values():
                raise RuntimeError(f"{self.name} does not list {route['model']}")

    def check_subscription_routes(self, routes, workspace):
        return None

    def local_settings(self, workspace):
        return identity(self.name)


def identity(name):
    return {"engine": name, "identity_version": 1, "executable": f"/usr/bin/{name}", "config_sha256": "a" * 64}


def facade(name, models, refuse=False):
    return Facade(name=name, DEFAULT_MODELS=models, refuse=refuse)


CHECKS = {"plan_reviewer": "check-high", "tester": "check-medium", "completion": "check-high"}
TOOLS = {
    "claude": facade(
        "claude", {"planner": "claude-opus-5-5", "builder": "claude-sonnet-5-5", "plan_reviewer": "claude-fable-5-2"}
    ),
    "codex": facade("codex", {"plan_reviewer": "gpt-6.2-sol", "builder": "gpt-6.1-terra"}),
    "agy": facade("agy", {"plan_reviewer": "gemini-4-neon", "builder": "gemini-4-hydrogen"}),
    "gemini": facade("gemini", {"plan_reviewer": "gemini-3.5-pro", "builder": "gemini-3.5-flash"}),
}


def settings():
    """A Claude Code run whose Plan Reviewer was moved to Codex as its second vendor."""
    return {
        "engine": "opencode",
        "provider": "claude",
        "roles": {
            "planner": {"engine": "opencode", "provider": "claude", "model": "claude-opus-5-5"},
            "builder": {"engine": "opencode", "provider": "claude", "model": "claude-sonnet-5-5"},
            "plan_reviewer": {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-sol"},
        },
        "transport_identities": {"role:plan_reviewer": {"provider": "codex", "identity": identity("codex")}},
    }


class QuotaFallbackTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.installed = {"claude", "codex", "agy", "gemini"}
        self.tools = dict(TOOLS)
        self.runtime = SimpleNamespace(opencode=self.tools["claude"])

    def which(self, executable):
        return f"/usr/bin/{executable}" if executable in self.installed else None

    def resolve(self, name):
        if name not in self.tools:
            raise ValueError(f"unknown provider {name}")
        return self.tools[name]

    def choose(self, state, role="plan_reviewer", status=quota_route.QUOTA_STATUS, valid=lambda model: True):
        return quota_fallback.choose(
            self.runtime, state, None, role, status, valid=valid, which=self.which, resolve=self.resolve
        )

    def test_a_checker_out_of_quota_moves_to_the_next_signed_in_checker(self):
        # The owner's order for a Claude Code run's checks: Codex, then Antigravity, then Gemini CLI.
        moved = self.choose({"settings": settings()})
        self.assertEqual(("agy", "gemini-4-neon"), (moved["tool"], moved["model"]))
        self.assertEqual({"provider": "agy", "identity": identity("agy")}, moved["binding"])

    def test_a_tool_that_is_missing_or_signed_out_is_passed_over_and_the_run_tool_comes_last(self):
        self.installed.discard("agy")
        self.tools["gemini"] = facade("gemini", TOOLS["gemini"].DEFAULT_MODELS, refuse=True)
        moved = self.choose({"settings": settings()})
        # Back on the run's own tool: no second identity, Claude Code's own reviewer model.
        self.assertEqual(
            ("claude", "claude-fable-5-2", None), (moved["tool"], moved["model"], moved["binding"]["identity"])
        )

    def test_a_producing_stage_tries_the_run_tool_first(self):
        state = {"settings": settings()}
        state["settings"]["roles"]["builder"].update(provider="agy", model="gemini-4-hydrogen")
        moved = self.choose(state, role="builder")
        self.assertEqual(("claude", "claude-sonnet-5-5"), (moved["tool"], moved["model"]))

    def test_a_tool_that_already_ran_out_in_this_run_is_not_taken_again(self):
        state = {
            "settings": settings(),
            "user_events": [
                {
                    "kind": quota_route.KIND,
                    "pause_status": quota_route.QUOTA_STATUS,
                    "tool": {"from": "agy", "to": "codex"},
                }
            ],
        }
        self.assertEqual("gemini", self.choose(state)["tool"])

    def test_the_route_pool_check_can_refuse_a_tool_and_the_next_is_tried(self):
        moved = self.choose({"settings": settings()}, valid=lambda model: model != "gemini-4-neon")
        self.assertEqual("gemini", moved["tool"])

    def test_nothing_moves_on_another_stop_an_opted_out_run_or_with_no_tool_left(self):
        opted_out = settings()
        opted_out["auto_select_disabled"] = True
        codex_engine = settings()
        codex_engine["engine"] = "codex"
        for state, status in (
            ({"settings": settings()}, quota_route.OUTPUT_STATUS),
            ({"settings": settings()}, "PAUSED_CONTENT_FILTER"),
            ({"settings": opted_out}, quota_route.QUOTA_STATUS),
            ({"settings": codex_engine}, quota_route.QUOTA_STATUS),
        ):
            with self.subTest(status=status, settings=state["settings"].get("engine")):
                self.assertIsNone(self.choose(state, status=status))
        self.installed = {"codex"}
        self.tools["claude"] = facade("claude", TOOLS["claude"].DEFAULT_MODELS)
        self.assertIsNone(self.choose({"settings": settings()}, valid=lambda model: model != "claude-fable-5-2"))

    def test_the_test_suites_off_switch_keeps_every_stage_on_its_tool(self):
        with mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "off"}):
            self.assertIsNone(self.choose({"settings": settings()}))


class QuotaStopRecoveryTests(QuotaFallbackTests):
    """Through the stop's own recovery: the route moves, its record says from which tool, nobody is asked."""

    def test_the_stopped_plan_reviewer_moves_and_the_switch_is_recorded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = root / "plan-challenge-01.jsonl"
            events.write_text(
                json.dumps({"type": "thread.started", "thread_id": "t"}) + "\n" + json.dumps(QUOTA_EVENT) + "\n"
            )
            state = {
                "status": "RUNNING",
                "settings": settings(),
                "sessions": {"plan_reviewer": "old"},
                "active_stage": {
                    "stage": "review_plan",
                    "role": "plan_reviewer",
                    "route_role": "plan_reviewer",
                    "iteration": 1,
                    "attempt": 1,
                    "attempt_id": "001/plan-challenge-01",
                    "events": str(events),
                    "pid": 4242,
                    "finished_at": "2026-12-03T05:56:00Z",
                    "exit_code": 1,
                    "model": "gpt-6.2-sol",
                },
                "user_events": [],
            }

            def abandon(state, run_dir, workspace, attempt, **kwargs):
                state.setdefault("stages", []).append({**state.pop("active_stage"), "abandoned": True})

            runtime = SimpleNamespace(
                now=lambda: "2026-12-03T05:56:01Z",
                native_calls=None,
                opencode=self.tools["claude"],
                timeout_recovery_guard=mock.Mock(),
                count_automatic_recovery=mock.Mock(),
                abandon_stage=mock.Mock(side_effect=abandon),
                write_json=lambda path, value: path.write_text(json.dumps(value)),
            )
            error = SimpleNamespace(status=quota_route.QUOTA_STATUS)
            with (
                mock.patch.object(quota_fallback.shutil, "which", self.which),
                mock.patch.object(quota_fallback.providers, "resolve", self.resolve),
            ):
                self.assertTrue(
                    route_recovery.recover(runtime, state, root, root, error, offers_fn=lambda backend, where: [])
                )
            route = state["settings"]["roles"]["plan_reviewer"]
            self.assertEqual(("agy", "gemini-4-neon"), (route["provider"], route["model"]))
            self.assertEqual("agy", state["settings"]["transport_identities"]["role:plan_reviewer"]["provider"])
            (event,) = [row for row in state["user_events"] if row.get("kind") == quota_route.KIND]
            self.assertEqual(("runner", {"from": "codex", "to": "agy"}), (event["actor"], event["tool"]))
            self.assertEqual("RUNNING", state["status"])
            self.assertFalse(state.get("pending_questions"))
            # The other stages stay where they were.
            self.assertEqual("claude", state["settings"]["roles"]["builder"]["provider"])


if __name__ == "__main__":
    unittest.main()
