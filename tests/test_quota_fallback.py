"""#4465: a quota stop moves the stopped stage to another signed-in tool, not to a question for the person.

The live case: a Claude Code run whose checks ran on GPT-6.2 Sol through Codex. Codex said "You've hit your
usage limit", no other Codex model could take the Plan Reviewer (they share the account), and the run asked
the person to type ``TOOL:MODEL`` although Antigravity and Claude Code were signed in with quota left.
"""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_activity_log as activity_log
import autocode_job_failure as job_failure
import autocode_job_source as job_source
import autocode_model_identity as model_identity
import autocode_model_preflight as preflight
import autocode_quota_fallback as quota_fallback
import autocode_quota_route as quota_route
import autocode_role_route as role_route
import autocode_route_discovery as route_discovery
import autocode_route_pool as route_pool
import autocode_route_recovery as route_recovery
import autocode_route_selector as route_selector
import autocode_run_view as run_view
import autocode_support as support
import autocode_util as util
import autocode_verifier_independence as independence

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

    def transport_drift(self, current, saved):
        return current != saved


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


def set_route(state, role, provider, model):
    configured = state["settings"]
    configured["roles"][role] = {"engine": "opencode", "provider": provider, "model": model}
    if provider != configured["provider"]:
        configured["transport_identities"][f"role:{role}"] = {"provider": provider, "identity": identity(provider)}
    else:
        configured["transport_identities"].pop(f"role:{role}", None)


def probe_run(*, phase="DISCOVERING", provider="claude"):
    configured = settings()
    configured.update(provider=provider, joint_planning=True)
    configured["transport_identities"]["opencode"] = identity(provider)
    state = {
        "status": "RUNNING",
        "phase": phase,
        "next_stage": "draft_plan",
        "settings": configured,
        "stages": [],
        "user_events": [],
        "pending_questions": [],
        "iteration": 1,
    }
    set_route(state, "completion", "codex", "gpt-6.2-sol")
    for role in ("planner", "builder"):
        set_route(state, role, "claude", configured["roles"][role]["model"])
    return state


def blocking_probe(state, roles=("plan_reviewer", "completion"), model="gpt-6.2-sol", provider="codex"):
    record = {
        "stage": "model_preflight",
        "role": "model_preflight",
        "runner_owned": True,
        "iteration": state["iteration"],
        "model": model,
        "launch_route": {"engine": "opencode", "provider": provider, "model": model},
        "preflight_roles": list(roles),
        "preflight_outcome": {"model": model, "status": "PAUSED_BUDGET", "blocking": True},
    }
    state["stages"].append(record)
    return record


def route_pairs(state, *roles):
    configured = state["settings"]["roles"]
    return {role: (configured[role]["provider"], configured[role]["model"]) for role in roles}


def assignments(state):
    return [event for event in state["user_events"] if event["kind"] == "route_assignment"]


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

    def test_a_tool_that_is_missing_or_signed_out_is_passed_over_and_same_vendor_is_never_taken(self):
        # Track A1: Strict cross-vendor failover — when every different-vendor checker is missing
        # or signed out, quota_fallback refuses to silently downgrade plan_reviewer back onto the
        # run's own vendor (claude reviewing claude) and returns None so the run stops honestly.
        self.installed.discard("agy")
        self.tools["gemini"] = facade("gemini", TOOLS["gemini"].DEFAULT_MODELS, refuse=True)
        self.assertIsNone(self.choose({"settings": settings()}))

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

    def test_gateway_defaults_respect_quota_from_another_role(self):
        for tool, executable in quota_fallback.SUBSCRIPTION_TOOLS:
            with self.subTest(tool=tool):
                state = {"settings": settings()}
                state["settings"]["provider"] = tool
                set_route(state, "stuck_investigator", "agy", "gemini-4-hydrogen")
                set_route(state, "completion", tool, "xiaomi-token-plan-sgp/mimo-v2.6-pro")
                self.installed = {executable}
                self.tools[tool] = facade(tool, {"task_planner": "openai/gpt-5.6-sol"})
                runtime = SimpleNamespace(opencode=self.tools[tool])

                def choose():
                    return quota_fallback.choose(
                        runtime,
                        state,
                        None,
                        "stuck_investigator",
                        quota_route.QUOTA_STATUS,
                        valid=lambda *_: True,
                        dead_accounts=route_pool.active_quota_exhausted_accounts(state),
                        which=self.which,
                        resolve=self.resolve,
                        discover=lambda *_: {},
                    )

                self.assertEqual("openai/gpt-5.6-sol", choose()["model"])
                state["user_events"] = [
                    {
                        "kind": quota_route.KIND,
                        "pause_status": quota_route.QUOTA_STATUS,
                        "role": "completion",
                        "from": "openai/gpt-6-sol",
                        "engine": "opencode",
                    }
                ]
                self.assertIsNone(choose())
                # A ChatGPT subscription reached through the gateway shares Codex's quota.
                state["user_events"][0]["tool"] = {"from": "codex", "to": tool}
                self.assertIsNone(choose())

    def test_a_job_change_is_not_a_repeated_producer_checker_swap(self):
        for role in ("stuck_investigator", "acceptance_tester", "resolver"):
            with self.subTest(role=role):
                state = {"settings": settings()}
                set_route(state, role, "kilocode", "openai/gpt-5.6-sol")
                prior = route_pool.routes_signature(state["settings"]["roles"])
                state["user_events"] = [
                    {
                        "kind": quota_route.KIND,
                        "role": role,
                        "from": "gemini-4-hydrogen",
                        "actor": "runner",
                        "prior_routes": prior,
                        "pause_status": quota_route.QUOTA_STATUS,
                    }
                ]
                seen = route_pool._seen_signatures(state)
                self.assertTrue(
                    route_pool._valid_assignment(
                        state, None, state["settings"], {role: "xiaomi-token-plan-sgp/mimo-v2.6-pro"}, seen
                    )
                )
                self.assertFalse(
                    route_pool._valid_assignment(state, None, state["settings"], {role: "gemini-4-hydrogen"}, seen)
                )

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

    def test_cursor_acp_and_opencode_kilo_subscription_routes_are_used_never_pay_per_token(self):
        # #4478: cursor-acp is registered as a subscription route across role_route, discovery, selector,
        # model_identity, and account_key, and quota_fallback checks OpenCode/Kilo subscription routes
        # once built-in tools are exhausted — never choosing pay-per-token API keys or Gateway credits.
        self.assertEqual(("Cursor", "subscription"), role_route.plan("cursor-acp/claude-opus-5-5"))
        self.assertEqual("subscription", role_route.billing("cursor-acp/gpt-6-sol"))
        self.assertIn("Cursor", route_discovery.OPENCODE_ROUTES)
        self.assertEqual("the Cursor login", route_selector.ACCOUNT_LABELS["cursor-acp"])
        self.assertEqual("openai", model_identity.family("cursor-acp/gpt-6-sol"))
        self.assertEqual("claude-opus-5.5", model_identity.identity("cursor-acp/claude-opus-5-5"))
        self.assertEqual(
            "cursor-acp", route_pool.account_key("cursor-acp/gpt-6-sol", "opencode", {"engine": "opencode"})
        )
        self.assertEqual(
            "kilocode:cursor-acp",
            route_pool.account_key(
                "cursor-acp/gpt-6-sol",
                "opencode",
                {"engine": "opencode", "provider": "kilocode"},
            ),
        )

        # Exhaust agy/gemini/codex, and make claude conflict or spent; install opencode + kilo.
        self.installed = {"codex", "opencode", "kilo"}

        class OpenCodeFacade(SimpleNamespace):
            CONFIGURED = False

            def check_models(self, routes, workspace):
                for r in routes.values():
                    if r["model"] not in self.listed:
                        raise RuntimeError(f"missing {r['model']}")

            def check_subscription_routes(self, routes, workspace):
                return None

            def local_settings(self, workspace):
                return {
                    "engine": "opencode",
                    "identity_version": 2,
                    "executable": "/usr/bin/opencode",
                    "version": "1.18.33",
                    "config_hashes": {},
                    "environment_config_hashes": {},
                }

        opencode_listed = {
            "anthropic/claude-sonnet-5-5",
            "opencode/glm-5.3-flash-free",
            "cursor-acp/auto",
            "cursor-acp/gpt-6-sol",
            "zai-coding-plan/glm-5.3",
        }
        self.tools["opencode"] = OpenCodeFacade(name="opencode", DEFAULT_MODELS={}, listed=opencode_listed)
        kilo_listed = {"kilo/openai/gpt-6-sol", "alibaba-token-plan/qwen3.8-max"}
        self.tools["kilocode"] = Facade(
            name="kilocode", DEFAULT_MODELS={"plan_reviewer": "alibaba-token-plan/qwen3.8-max"}, refuse=False
        )
        self.tools["kilocode"].check_models = lambda routes, ws: [
            (_ for _ in ()).throw(RuntimeError("missing")) for r in routes.values() if r["model"] not in kilo_listed
        ]

        def fake_discover(provider, workspace=None):
            if getattr(provider, "name", "") == "opencode":
                return {
                    "tool": "opencode",
                    "candidates": [
                        {
                            "model": "anthropic/claude-sonnet-5-5",
                            "tool": "opencode",
                            "account": "Anthropic",
                            "billing": "pay per token",
                        },
                        {
                            "model": "opencode/glm-5.3-flash-free",
                            "tool": "opencode",
                            "account": "OpenCode Zen",
                            "billing": "pay per token",
                        },
                        {
                            "model": "cursor-acp/auto",
                            "tool": "opencode",
                            "account": "Cursor",
                            "billing": "subscription",
                        },
                        {
                            "model": "cursor-acp/gpt-6-sol",
                            "tool": "opencode",
                            "account": "Cursor",
                            "billing": "subscription",
                        },
                        {
                            "model": "zai-coding-plan/glm-5.3",
                            "tool": "opencode",
                            "account": "Z.AI Coding Plan",
                            "billing": "subscription",
                        },
                    ],
                }
            return {
                "tool": "kilocode",
                "candidates": [
                    {
                        "model": "kilo/openai/gpt-6-sol",
                        "tool": "kilocode",
                        "account": "Kilo Gateway",
                        "billing": "pay per token",
                    },
                    {
                        "model": "alibaba-token-plan/qwen3.8-max",
                        "tool": "kilocode",
                        "account": "Alibaba Token Plan",
                        "billing": "subscription",
                    },
                ],
            }

        state = {
            "settings": settings(),
            "user_events": [
                {
                    "kind": quota_route.KIND,
                    "pause_status": quota_route.QUOTA_STATUS,
                    "tool": {"from": "claude", "to": "codex"},
                },
            ],
        }
        moved = quota_fallback.choose(
            self.runtime,
            state,
            None,
            "plan_reviewer",
            quota_route.QUOTA_STATUS,
            valid=lambda model, *_a: True,
            which=self.which,
            resolve=self.resolve,
            discover=fake_discover,
        )
        # Picks qualified Cursor subscription route on OpenCode; skips router cursor-acp/auto and pay-per-token routes.
        self.assertEqual(
            ("opencode", "cursor-acp/gpt-6-sol", "Cursor"), (moved["tool"], moved["model"], moved["account"])
        )

        # When OpenCode has ONLY pay-per-token routes and router auto, OpenCode is skipped and Kilo's subscription wins.
        def pay_per_token_opencode(provider, workspace=None):
            if getattr(provider, "name", "") == "opencode":
                return {
                    "tool": "opencode",
                    "candidates": [
                        {
                            "model": "anthropic/claude-opus-5-5",
                            "tool": "opencode",
                            "account": "Anthropic",
                            "billing": "pay per token",
                        },
                        {
                            "model": "opencode/glm-5.3-flash-free",
                            "tool": "opencode",
                            "account": "OpenCode Zen",
                            "billing": "pay per token",
                        },
                        {
                            "model": "cursor-acp/auto",
                            "tool": "opencode",
                            "account": "Cursor",
                            "billing": "subscription",
                        },
                    ],
                }
            return fake_discover(provider, workspace)

        moved_kilo = quota_fallback.choose(
            self.runtime,
            state,
            None,
            "plan_reviewer",
            quota_route.QUOTA_STATUS,
            valid=lambda model, *_a: True,
            which=self.which,
            resolve=self.resolve,
            discover=pay_per_token_opencode,
        )
        self.assertEqual(("kilocode", "alibaba-token-plan/qwen3.8-max"), (moved_kilo["tool"], moved_kilo["model"]))

    def test_sibling_second_vendor_roles_move_proactively_until_reset_and_pinned_roles_stay(self):
        # #4491: when plan_reviewer hits quota on unpinned second_vendor codex:gpt-6.2-sol, sibling unpinned
        # roles on codex (tester, completion) move proactively to agy:gemini-4-neon so write_acceptance_tests
        # does not waste an attempt on exhausted Codex; once reset_at passes, sync_before_launch restores them.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = root / "plan-challenge-01.jsonl"
            events.write_text(
                json.dumps({"type": "thread.started", "thread_id": "t"})
                + "\n"
                + json.dumps(
                    {"type": "error", "error": {"message": "You've hit your usage limit. Try again in 30 minutes."}}
                )
                + "\n"
            )
            self.tools["agy"] = facade(
                "agy",
                {
                    "plan_reviewer": "gemini-4-neon",
                    "tester": "gemini-4-neon",
                    "completion": "gemini-4-neon",
                    "builder": "gemini-4-hydrogen",
                },
            )
            cfg = settings()
            cfg["second_vendor"] = {
                "provider": "codex",
                "kept": ["completion"],  # completion was explicitly kept/pinned by the person
                "roles": {
                    "plan_reviewer": "gpt-6.2-sol",
                    "tester": "gpt-6.2-sol",
                    "completion": "gpt-6.2-sol",
                },
            }
            cfg["route_origins"] = {
                "plan_reviewer": "user_explicit",
                "tester": "user_explicit",
                "completion": "user_explicit",
            }
            cfg["roles"]["tester"] = {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-sol"}
            cfg["roles"]["completion"] = {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-sol"}
            cfg["transport_identities"]["role:tester"] = {"provider": "codex", "identity": identity("codex")}
            cfg["transport_identities"]["role:completion"] = {"provider": "codex", "identity": identity("codex")}
            state = {
                "status": "RUNNING",
                "settings": cfg,
                "active_stage": {
                    "stage": "finalize_plan",
                    "role": "task_planner",
                    "route_role": "plan_reviewer",
                    "iteration": 1,
                    "attempt": 1,
                    "attempt_id": "001/finalize-plan-01",
                    "events": str(events),
                    "pid": 4242,
                    "finished_at": "2026-12-03T15:00:00Z",
                    "exit_code": 1,
                    "model": "gpt-6.2-sol",
                },
                "user_events": [],
            }
            runtime = SimpleNamespace(
                now=lambda: "2026-12-03T15:00:00Z",
                native_calls=None,
                opencode=self.tools["claude"],
                timeout_recovery_guard=mock.Mock(),
                count_automatic_recovery=mock.Mock(),
                abandon_stage=mock.Mock(
                    side_effect=lambda st, *_a, **_kw: st.setdefault("stages", []).append(
                        {**st.pop("active_stage"), "abandoned": True}
                    )
                ),
                write_json=lambda path, value: path.write_text(json.dumps(value)),
            )
            self.assertTrue(
                route_recovery.recover(
                    runtime,
                    state,
                    root,
                    root,
                    SimpleNamespace(status=quota_route.QUOTA_STATUS),
                    offers_fn=lambda backend, where: [],
                    which=self.which,
                    resolve=self.resolve,
                )
            )
            self.assertEqual(
                ("agy", "gemini-4-neon"),
                (
                    state["settings"]["roles"]["plan_reviewer"]["provider"],
                    state["settings"]["roles"]["plan_reviewer"]["model"],
                ),
            )
            # Unpinned sibling tester moved proactively to agy:gemini-4-neon!
            self.assertEqual(
                ("agy", "gemini-4-neon"),
                (state["settings"]["roles"]["tester"]["provider"], state["settings"]["roles"]["tester"]["model"]),
            )
            # Person-kept completion stayed on codex!
            self.assertEqual(
                ("codex", "gpt-6.2-sol"),
                (
                    state["settings"]["roles"]["completion"]["provider"],
                    state["settings"]["roles"]["completion"]["model"],
                ),
            )

            # Once reset_at (15:31:00Z) has passed, sync_before_launch restores tester back to codex:gpt-6.2-sol!
            self.assertTrue(
                route_recovery.sync_before_launch(
                    runtime,
                    state,
                    root,
                    root,
                    "tester",
                    stage="tester",
                    now="2026-12-03T15:35:00Z",
                )
            )
            self.assertEqual(
                ("codex", "gpt-6.2-sol"),
                (state["settings"]["roles"]["tester"]["provider"], state["settings"]["roles"]["tester"]["model"]),
            )

    def test_workflow_job_quota_reroutes_across_tools_and_needs_route_reports_actual_backend(self):
        # #4491: write_acceptance_tests (acceptance_tester) on codex hits PAUSED_BUDGET; recover_job moves it
        # across tools to agy:gemini-4-neon with a matching retry token (admit succeeds), and needs.route.engine
        # + stage_finished.provider report "codex" rather than "opencode".
        with tempfile.TemporaryDirectory() as temp:
            import subprocess

            root = Path(temp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "init",
                ],
                cwd=root,
                check=True,
            )
            (root / "app.py").write_text("x = 1\n")
            events = root / "write-acceptance-01.jsonl"
            events.write_text(json.dumps(QUOTA_EVENT) + "\n")
            self.tools["agy"] = facade(
                "agy",
                {"tester": "gemini-4-neon", "plan_reviewer": "gemini-4-neon", "builder": "gemini-4-hydrogen"},
            )
            cfg = settings()
            cfg["roles"]["tester"] = {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-sol"}
            cfg["roles"]["acceptance_tester"] = {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-sol"}
            cfg["transport_identities"]["role:tester"] = {"provider": "codex", "identity": identity("codex")}
            cfg["transport_identities"]["role:acceptance_tester"] = {"provider": "codex", "identity": identity("codex")}
            src_id = util.digest(job_source.identity(root, source_paths=["app.py"]))
            state = {
                "status": "PAUSED_JOB_FAILURE",
                "phase": "PAUSED_OR_BLOCKED",
                "next_stage": "write_acceptance_tests",
                "settings": cfg,
                "stages": [
                    {
                        "stage": "write_acceptance_tests",
                        "role": "tester",
                        "route_role": "acceptance_tester",
                        "engine": "opencode",
                        "provider": "codex",
                        "command": ["codex", "exec", "--model", "gpt-6.2-sol"],
                        "iteration": 1,
                        "attempt_id": "001/write-acceptance-01",
                        "events": str(events),
                        "started_at": "2026-12-03T15:05:49Z",
                        "finished_at": "2026-12-03T15:06:00Z",
                        "duration_seconds": 11.0,
                        "exit_code": 1,
                        "rejected": True,
                        "job_failure_kind": "quota",
                    }
                ],
                "user_events": [],
            }
            attempt_info = {
                "kind": "job",
                "role": "acceptance_tester",
                "stage": "write_acceptance_tests",
                "attempt_id": "001/write-acceptance-01",
                "model": "gpt-6.2-sol",
                "pause_status": quota_route.QUOTA_STATUS,
            }
            asked = quota_route.question(state, attempt_info)
            self.assertEqual("codex", asked["engine"])
            state["job_failure"] = {
                "stage": "write_acceptance_tests",
                "attempt_id": "001/write-acceptance-01",
                "job_retry_token": "jr:initial",
                "reason": "Tester: quota exhausted on gpt-6.2-sol",
                "kind": "quota",
                "pause_status": quota_route.QUOTA_STATUS,
                "source_identity": src_id,
                "source_paths": ["app.py"],
                "configuration": job_failure.configuration(state),
                "archive": str(root),
                "write_diagnosis": {"restored": [], "deleted": [], "unrestored": []},
                "unrestored": [],
                "route": asked,
            }
            state["recovery_context"] = {
                "kind": "job_failure",
                "stage": "write_acceptance_tests",
                "attempt_id": "001/write-acceptance-01",
                "events": str(events),
            }

            # Public view before reroute reports engine="codex", not "opencode", and activity log reports provider="codex".
            shown = run_view.view(state)
            self.assertEqual("codex", shown["needs"]["route"]["engine"])
            act_events = activity_log.events(None, activity_log.snapshot(state), state)
            finished = [e for e in act_events if e["event"] == "stage_finished"][0]
            self.assertEqual(("codex", "Codex"), (finished["provider"], finished["backend"]))

            runtime = SimpleNamespace(
                now=lambda: "2026-12-03T15:06:01Z",
                native_calls=None,
                opencode=self.tools["claude"],
                dispatch=SimpleNamespace(enforce_cross_model_verification=lambda _s: None),
                timeout_recovery_guard=mock.Mock(),
                count_automatic_recovery=mock.Mock(),
            )
            self.assertTrue(
                route_recovery.recover_job(
                    runtime,
                    runtime,
                    state,
                    root,
                    root,
                    reroute=job_failure.reroute,
                    offers_fn=lambda backend, where: [],
                    which=self.which,
                    resolve=self.resolve,
                )
            )
            self.assertEqual("RUNNING", state["status"])
            self.assertEqual(
                ("agy", "gemini-4-neon"),
                (
                    state["settings"]["roles"]["acceptance_tester"]["provider"],
                    state["settings"]["roles"]["acceptance_tester"]["model"],
                ),
            )
            # Admission accepts the new cross-tool configuration without stale-retry refusal.
            retry_record = {
                "stage": "write_acceptance_tests",
                "job_source": {"before_identity": src_id, "source_paths": ["app.py"]},
            }
            job_failure.admit(state, retry_record, root)
            self.assertTrue(state["job_retry_authorization"]["consumed"])


class ProbeQuotaRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.installed = {"codex", "agy"}
        self.tools = {
            **TOOLS,
            "agy": facade("agy", {**TOOLS["agy"].DEFAULT_MODELS, "completion": "gemini-4-neon"}),
        }
        self.state = probe_run()
        self.runtime = SimpleNamespace(
            now=lambda: "2026-12-03T05:56:01Z",
            opencode=self.tools["claude"],
            abandon_stage=mock.Mock(),
            write_json=mock.Mock(side_effect=lambda path, value: path.write_text(json.dumps(value))),
        )
        for patcher in (
            mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": ""}),
            mock.patch.object(quota_fallback.shutil, "which", side_effect=self.which),
            mock.patch.object(quota_fallback.providers, "resolve", side_effect=self.resolve),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def which(self, executable):
        return f"/usr/bin/{executable}" if executable in self.installed else None

    def resolve(self, provider):
        if provider not in self.tools:
            raise ValueError(f"unknown provider {provider}")
        return self.tools[provider]

    def recover(self, *, offers_fn=lambda backend, workspace: []):
        return route_recovery.recover(
            self.runtime,
            self.state,
            self.root,
            self.root,
            SimpleNamespace(status="PAUSED_BUDGET"),
            offers_fn=offers_fn,
        )

    def assert_moves(self, state, roles, source, provider, model):
        self.assertEqual({role: (provider, model) for role in roles}, route_pairs(state, *roles))
        self.assertCountEqual(
            [(role, "runner", {"from": source, "to": provider}) for role in roles],
            [(event["role"], event["actor"], event["tool"]) for event in assignments(state)],
        )

    def test_a_probe_keeps_prior_quota_failures_when_checking_other_tools(self):
        self.installed = {"kilo"}
        self.state = probe_run(provider="kilocode")
        self.tools["kilocode"] = facade("kilocode", {"plan_reviewer": "zai-coding-plan/glm-5.4"})
        self.runtime.opencode = self.tools["kilocode"]
        set_route(self.state, "completion", "kilocode", "xiaomi-token-plan-sgp/mimo-v2.6-pro")
        blocking_probe(self.state, ["plan_reviewer"])
        self.state["user_events"].append(
            {
                "kind": quota_route.KIND,
                "role": "completion",
                "from": "zai-coding-plan/glm-5.3",
                "engine": "opencode",
                "pause_status": quota_route.QUOTA_STATUS,
            }
        )
        self.assertFalse(self.recover())
        self.assertEqual("codex", self.state["settings"]["roles"]["plan_reviewer"]["provider"])

    def test_ac1_reported_case_moves_both_checks_to_the_signed_in_fallback(self):
        blocking_probe(self.state)
        self.assertTrue(self.recover())
        checks = ("plan_reviewer", "completion")
        self.assert_moves(self.state, checks, "codex", "agy", "gemini-4-neon")
        saved = json.loads((self.root / "state.json").read_text())
        self.assert_moves(saved, checks, "codex", "agy", "gemini-4-neon")
        for state in (self.state, saved):
            self.assertEqual(("RUNNING", "PLANNING"), (state["status"], state["phase"]))
            self.assertFalse(state["pending_questions"])
        self.runtime.abandon_stage.assert_not_called()

    def test_ac8_a_stopped_check_with_no_signed_in_tool_left_moves_nothing(self):
        self.installed = {"codex"}
        self.tools["codex"] = facade("codex", {"plan_reviewer": "gpt-6.2-sol", "completion": "gpt-6.2-sol"})
        blocking_probe(self.state)
        self.assertFalse(self.recover())
        self.assertEqual(
            {"plan_reviewer": ("codex", "gpt-6.2-sol"), "completion": ("codex", "gpt-6.2-sol")},
            route_pairs(self.state, "plan_reviewer", "completion"),
        )
        self.assertEqual([], assignments(self.state))
        self.runtime.write_json.assert_not_called()
        self.assertEqual(("RUNNING", "DISCOVERING"), (self.state["status"], self.state["phase"]))

    def test_ac13_a_fallback_that_breaks_independence_once_bound_is_passed_over(self):
        self.installed = {"agy", "gemini", "claude"}
        self.state["phase"] = "PLANNING"
        set_route(self.state, "planner", "agy", "gemini-4-hydrogen")
        set_route(self.state, "plan_reviewer", "agy", "gemini-4-neon")
        set_route(self.state, "completion", "claude", "claude-fable-5-2")
        blocking_probe(self.state, ["plan_reviewer"], "gemini-4-neon", "agy")
        producers = route_pairs(self.state, "planner", "builder")

        self.assertTrue(self.recover())
        self.assert_moves(self.state, ["plan_reviewer"], "agy", "claude", "claude-fable-5-2")
        saved = json.loads((self.root / "state.json").read_text())
        self.assertNotIn("role:plan_reviewer", saved["settings"]["transport_identities"])
        self.assertFalse(independence.violations(saved["settings"]))
        self.assertEqual(producers, route_pairs(self.state, "planner", "builder"))
        self.assertEqual(("RUNNING", "PLANNING"), (self.state["status"], self.state["phase"]))

    def test_ac16_a_checker_never_falls_back_silently_onto_its_producers_vendor(self):
        # Track A1: planner is on claude; when codex hits quota and only claude remains installed,
        # plan_reviewer refuses to downgrade silently onto claude and stops honestly.
        self.installed = {"codex", "claude"}
        self.state["phase"] = "PLANNING"
        set_route(self.state, "completion", "claude", "claude-fable-5-2")
        blocking_probe(self.state, ["plan_reviewer"])

        self.assertFalse(self.recover())
        self.assertEqual({"plan_reviewer": ("codex", "gpt-6.2-sol")}, route_pairs(self.state, "plan_reviewer"))
        self.assertEqual([], assignments(self.state))

    def test_ac17_a_probe_stop_takes_the_next_signed_in_tool_not_another_model_on_its_own(self):
        self.state["phase"] = "PLANNING"
        set_route(self.state, "completion", "claude", "claude-fable-5-2")
        stopped_model = "zai-coding-plan/glm-5.3"
        same_tool_model = "openai/gpt-6-sol"
        self.tools["kilocode"] = facade("kilocode", {"plan_reviewer": stopped_model, "completion": same_tool_model})
        self.installed = {"codex", "kilo", "claude"}
        set_route(self.state, "plan_reviewer", "kilocode", stopped_model)
        self.state["settings"]["allowed_models_by_backend"] = {"kilocode": [stopped_model, same_tool_model]}
        blocking_probe(self.state, ["plan_reviewer"], stopped_model, "kilocode")

        def offers(backend, workspace):
            return [{"model": same_tool_model, "billing": "subscription"}] if backend == "kilocode" else []

        plan = route_pool.choose(
            self.runtime,
            copy.deepcopy(self.state),
            self.root,
            "plan_reviewer",
            stopped_model,
            "PAUSED_BUDGET",
            offers_fn=offers,
        )
        self.assertIsNotNone(plan, "the ordinary route pool must have a same-tool subscription to offer")
        self.assertEqual(("connected_subscription", same_tool_model), (plan["tier"], plan["primary"]["model"]))

        self.assertTrue(self.recover(offers_fn=offers))
        self.assert_moves(self.state, ["plan_reviewer"], "kilocode", "codex", "gpt-6.2-sol")
        self.assertNotIn(same_tool_model, [route["model"] for route in self.state["settings"]["roles"].values()])

    def test_ac19_a_fallback_sharing_the_drafted_plan_family_is_passed_over(self):
        # When planner/draft_plan used agy (gemini family) and codex hits quota, agy is passed over
        # and plan_reviewer moves cleanly to a different vendor (claude).
        self.installed = {"codex", "agy", "claude"}
        self.state.update(
            phase="PLANNING",
            next_stage="review_plan",
            goal_contract={"approval_status": "draft"},
        )
        set_route(self.state, "planner", "agy", "gemini-4-hydrogen")
        set_route(self.state, "completion", "claude", "claude-fable-5-2")
        self.state["stages"].append(
            {
                "stage": "draft_plan",
                "role": "planner",
                "model": "gemini-4-hydrogen",
                "launch_route": {"engine": "opencode", "provider": "agy", "model": "gemini-4-hydrogen"},
                "finished_at": "2026-12-03T05:55:00Z",
                "exit_code": 0,
            }
        )
        blocking_probe(self.state, ["plan_reviewer"])

        self.assertTrue(self.recover())
        self.assert_moves(self.state, ["plan_reviewer"], "codex", "claude", "claude-fable-5-2")
        self.assertNotIn("gemini-4-neon", [route["model"] for route in self.state["settings"]["roles"].values()])
        self.assertEqual(("RUNNING", "PLANNING"), (self.state["status"], self.state["phase"]))

    def test_probe_covering_an_inherited_role_finishes_recovery_without_a_duplicate_assignment(self):
        # F-215ddd5567: when a shared billing probe covers both a parent role and its materialized inherited child
        # (e.g. ('architect', 'completion', 'plan_reviewer') at next_stage='builder', or ('resolver', 'task_planner')
        # at next_stage='orchestrator'), moving the parent moves the child via inherited_routes and completes recovery.
        self.state.update(phase="EXECUTING", next_stage="builder")
        set_route(self.state, "architect", "codex", "gpt-6.2-sol")
        self.tools["codex"] = facade("codex", {"plan_reviewer": "gpt-6.2-sol", "completion": "gpt-6.2-sol"})
        self.tools["codex"]._config = {"auth": {}}
        self.assertFalse(quota_route.derived_overridden(self.state, "architect"))
        ((_, routes, _),) = preflight._billing_groups(self.runtime, self.state["settings"], self.root)
        covered = tuple(sorted(preflight.due(routes, "builder")))
        self.assertEqual(("architect", "completion", "plan_reviewer"), covered)
        blocking_probe(self.state, roles=covered)

        self.assertTrue(self.recover())
        self.assertEqual({role: ("agy", "gemini-4-neon") for role in covered}, route_pairs(self.state, *covered))
        self.assertEqual(["completion", "plan_reviewer"], [event["role"] for event in assignments(self.state)])
        reviewer_event = next(event for event in assignments(self.state) if event["role"] == "plan_reviewer")
        self.assertIn("architect", reviewer_event["inherited_routes"])
        self.assertIsNone(
            quota_route.stopped_attempt(
                {**self.state, "status": "PAUSED_BUDGET"}, failure_status=support.failure_status
            )
        )

        # Also cover ('resolver', 'task_planner'), where 'resolver' sorts ahead of 'task_planner' in ROLES.
        self.installed = {"codex", "claude"}
        self.tools["claude"] = facade("claude", {**TOOLS["claude"].DEFAULT_MODELS, "task_planner": "claude-opus-5-5"})
        self.state = probe_run(phase="EXECUTING")
        self.state["next_stage"] = "orchestrator"
        self.state["settings"]["roles"].pop("plan_reviewer")
        self.state["settings"]["transport_identities"].pop("role:plan_reviewer")
        set_route(self.state, "completion", "claude", "claude-fable-5-2")
        for role in ("task_planner", "resolver"):
            set_route(self.state, role, "codex", "gpt-6.1-terra")
        blocking_probe(self.state, roles=("resolver", "task_planner"), model="gpt-6.1-terra")

        self.assertTrue(self.recover())
        self.assertEqual(
            {"task_planner": ("claude", "claude-opus-5-5"), "resolver": ("claude", "claude-opus-5-5")},
            route_pairs(self.state, "task_planner", "resolver"),
        )
        self.assertEqual(["task_planner"], [event["role"] for event in assignments(self.state)])
        self.assertIn("resolver", assignments(self.state)[0]["inherited_routes"])


if __name__ == "__main__":
    unittest.main()
