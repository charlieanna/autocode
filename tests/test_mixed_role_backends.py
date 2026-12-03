"""Backend choices follow each role, not the run's default transport."""

import copy
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_configure as configure
import autocode_role_transport as transport
import autocode_route_pool as pool
import autocode_run_stage_models as stage_models
import autocode_stage_choices as choices
import autocode_verifier_independence as independence
from providers.command import CommandProvider

from .test_stage_choices import CLAUDE, LISTED, LISTING, candidate


class MixedRoleBackendsTests(unittest.TestCase):
    def test_saved_primary_choices_never_leak_into_an_explicit_role_transport(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "stages.toml"
            saved.write_text(
                '[kilocode.tester]\nmodel="openai/gpt-6-sol"\neffort="high"\n[kilocode.builder]\nmodel="z-ai/glm-5"\neffort="medium"\n'
            )
            for role in ("tester", "sol"):
                with self.subTest(role=role):
                    args = SimpleNamespace(role_transport=[f"{role}=claude"])
                    choices.apply(args, "kilocode", file=saved)
                    self.assertIsNone(getattr(args, "tester_model", None))
                    self.assertIsNone(getattr(args, "tester_reasoning_effort", None))
                    self.assertEqual("z-ai/glm-5", args.builder_model)
                    explicit = SimpleNamespace(role_transport=[f"{role}=claude"], tester_model="claude-opus-4-5")
                    choices.apply(explicit, "kilocode", file=saved)
                    self.assertEqual("claude-opus-4-5", explicit.tester_model)
                    self.assertIsNone(getattr(explicit, "tester_reasoning_effort", None))

    def test_provider_variants_round_trip_without_changing_the_selected_level(self):
        import autocode_args
        import autocode_role_route as role_route
        import autocode_route_fit as fit

        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "stages.toml"
            listing = {"candidates": [candidate("z-ai/glm-5", ["instant", "thinking"])]}
            kwargs = dict(file=saved, resolve=lambda _: LISTED, discover=lambda *_, **__: listing)
            view = choices.view("kilocode", **kwargs)
            self.assertEqual(["instant", "thinking"], view["stages"][0]["options"][0]["effort_choices"])
            choices.choose("kilocode", {"builder": ("z-ai/glm-5", "thinking")}, **kwargs)
            self.assertEqual("thinking", choices.load(saved)["kilocode"]["builder"]["effort"])
            args = autocode_args.build_parser(None, autocode_args.DEFAULT_ROLE_MODELS).parse_args(["fix it"])
            choices.apply(args, "kilocode", file=saved)
            self.assertEqual("thinking", args.builder_reasoning_effort)
            settings = {
                "roles": {"builder": {"model": "z-ai/glm-5", "reasoning_effort": "thinking"}},
                fit.DECLARED: {"z-ai/glm-5": ["instant", "thinking"]},
            }
            role_route.record_efforts(args, settings, fresh=True)
            self.assertEqual("thinking", fit.launch(settings, "builder", "thinking"))
            self.assertEqual("stage_choice", settings["effort_origins"]["builder"])
            with self.assertRaises(fit.EffortUnsupported):
                fit.fit({**settings, fit.DECLARED: {"z-ai/glm-5": ["instant"]}}, "builder")
            chat = choices.chat_view("kilocode", {"builder": ("z-ai/glm-5", "thinking")}, ["stages", "list"], **kwargs)
            parsed = autocode_args.build_parser(None, autocode_args.DEFAULT_ROLE_MODELS).parse_args(
                ["fix it", *chat["chat"]["start_args"]]
            )
            self.assertEqual("thinking", parsed.builder_reasoning_effort)
            self.assertEqual(
                ["low", "high", "thinking"], choices.effort_choices({"levels": ["thinking", "high", "low"]})
            )

    def test_automatic_level_fitting_does_not_guess_an_order_for_provider_variants(self):
        self.assertIsNone(choices._level({"levels": ["instant", "thinking"]}, "medium"))
        self.assertEqual("thinking", choices._level({"levels": ["instant", "thinking"]}, "thinking"))

    def test_midrun_stage_options_come_from_each_roles_backend(self):
        for primary, other in (("codex", "claude"), ("claude", "codex"), ("kilocode", "claude")):
            with self.subTest(primary=primary, other=other):
                settings = {
                    "engine": "codex" if primary == "codex" else "opencode",
                    "provider": primary,
                    "roles": {
                        "builder": {"model": "zai-coding-plan/glm-5.3"},
                        "tester": {"engine": "opencode", "provider": other, "model": "chosen"},
                    },
                }
                resolve = lambda name: CLAUDE if name == "claude" else LISTED
                with patch.object(choices, "allowed", return_value=None):
                    result = stage_models.view(
                        {"status": "PAUSED_BUDGET", "settings": settings},
                        "/run",
                        "/ws",
                        resolve=resolve,
                        discover=lambda *_, **__: LISTING,
                    )
                rows = {row["id"]: row for row in result["stages"]}
                tester = rows["tester"]
                self.assertEqual(other, tester["tool"])
                # A role bound to Codex on the facade engine lists through the bundled config, as it runs (#4445).
                expected = (
                    set(CLAUDE.available_models())
                    if other == "claude"
                    else {
                        row["model"]
                        for row in choices.offers(
                            "codex", "/ws", resolve=resolve, discover=lambda *_, **__: LISTING, facade=True
                        )
                    }
                )
                own = {row["model"] for row in tester["options"] if row["tool"] == other}
                self.assertEqual(expected, own)
                elsewhere = {row["model"] for row in tester["options"] if row["tool"] != other}
                if settings["engine"] == "opencode":
                    # The run's own tool stays offered, named TOOL:MODEL, so the stage can move back.
                    self.assertTrue(elsewhere and all(model.startswith(f"{primary}:") for model in elsewhere))
                else:
                    self.assertEqual(set(), elsewhere, "a Codex-engine run keeps each stage's tool")

    def test_kilo_launch_keeps_the_provider_declared_variant(self):
        file = Path(__file__).resolve().parents[1] / "tools/providers/configs/kilocode.toml"
        provider = CommandProvider(tomllib.loads(file.read_text()), file)
        with patch.object(provider, "_preflight_environment", return_value={}):
            argv, _, _ = provider.launch("builder", "/ws", "/run", None, "z-ai/glm-5", "thinking", False)
        index = argv.index("--variant")
        self.assertEqual("thinking", argv[index + 1])

    def test_codex_default_effort_omits_the_entire_config_override(self):
        file = Path(__file__).resolve().parents[1] / "tools/providers/configs/codex.toml"
        provider = CommandProvider(tomllib.loads(file.read_text()), file)
        with (
            patch.object(provider, "_preflight_environment", return_value={}),
            patch("providers.command.codex_sandbox.arguments", return_value=["--sandbox", "read-only"]),
        ):
            for effort in (None, "", "high"):
                with self.subTest(effort=effort):
                    argv, _, _ = provider.launch(
                        "tester",
                        "/ws",
                        "/run",
                        None,
                        "gpt-6-sol",
                        effort,
                        False,
                        report="/run/iterations/01/tester-01.json",
                    )
                    overrides = [value for value in argv if value.startswith("model_reasoning_effort=")]
                    self.assertEqual([f'model_reasoning_effort="{effort}"'] if effort else [], overrides)
                    self.assertIn('approval_policy="never"', argv)
                    self.assertNotIn(["-c", "-c"], [argv[i : i + 2] for i in range(len(argv) - 1)])

    def test_variant_discovery_uses_each_group_engine_even_on_a_codex_run(self):
        settings = {
            "engine": "codex",
            "roles": {"tester": {"engine": "opencode", "provider": "kilocode", "model": "zai-coding-plan/glm-5.3"}},
        }
        with (
            patch.object(transport, "enabled", return_value=True),
            patch.object(transport, "groups", return_value=[(LISTED, settings["roles"], {})]),
            patch("autocode_route_discovery.discover", return_value=LISTING),
        ):
            levels = configure._listed_for_settings(settings, None, Path("/ws"), {"zai-coding-plan/glm-5.3"})
        self.assertEqual(["low", "high", "max"], levels["zai-coding-plan/glm-5.3"])

    def test_variant_discovery_never_falls_back_to_another_backends_catalog(self):
        model = "gpt-6-astra"
        for primary, external, expected in (
            ("codex", "kilocode", {}),
            ("claude", "codex", {model: list(choices.route_discovery.CODEX_EFFORTS)}),
        ):
            with self.subTest(primary=primary, external=external):
                settings = {
                    "engine": "codex" if primary == "codex" else "opencode",
                    "provider": primary,
                    "roles": {"tester": {"engine": "opencode", "provider": external, "model": model}},
                }
                with (
                    patch.object(transport, "enabled", return_value=True),
                    patch.object(transport, "groups", return_value=[(LISTED, settings["roles"], {})]),
                    patch("autocode_route_discovery.discover", return_value={"candidates": []}),
                ):
                    levels = configure._listed_for_settings(settings, None, Path("/ws"), {model})
                self.assertEqual(expected, levels)

    def test_quota_recovery_discovers_subscription_models_on_the_stopped_role_backend(self):
        settings = {
            "engine": "opencode",
            "provider": "claude",
            "roles": {"tester": {"engine": "opencode", "provider": "kilocode", "model": "kilo/z-ai/glm-5"}},
        }
        seen = []

        def offers(backend, workspace):
            seen.append(backend)
            return []

        pool._subscription_pool(SimpleNamespace(), settings, "tester", "/ws", {}, offers_fn=offers)
        self.assertEqual(["kilocode"], seen)

    def test_quota_accounts_use_the_role_transport_in_both_directions(self):
        for primary, tool, model, expected in (
            ("claude", "kilocode", "kilo/z-ai/glm-5", "kilocode:kilo"),
            ("kilocode", "claude", "claude-opus-5-5", "claude:anthropic"),
            ("claude", "gemini", "gemini-3-pro", "opencode:gemini"),
            ("gemini", "codex", "gpt-6-sol", "codex:openai"),
        ):
            with self.subTest(primary=primary, tool=tool):
                settings = {
                    "engine": "opencode",
                    "provider": primary,
                    "roles": {"tester": {"engine": "opencode", "provider": tool}},
                }
                self.assertEqual(expected, pool.account_key(model, "opencode", settings, role="tester"))
                self.assertEqual(
                    {expected}, pool._quota_dead_accounts({}, settings, "tester", model, pool.quota_route.QUOTA_STATUS)
                )

    def test_quota_accounts_do_not_conflate_the_same_prefix_across_tools(self):
        settings = {
            "engine": "opencode",
            "provider": "opencode",
            "roles": {
                "builder": {"model": "openai/gpt-6-sol"},
                "tester": {"engine": "opencode", "provider": "kilocode", "model": "openai/gpt-6-sol"},
            },
        }
        self.assertNotEqual(
            pool.account_key("openai/gpt-6-sol", "opencode", settings, role="builder"),
            pool.account_key("openai/gpt-6-sol", "opencode", settings, role="tester"),
        )

    def test_external_allowed_models_are_snapshotted_when_the_run_starts(self):
        settings = {
            "engine": "opencode",
            "provider": "claude",
            "roles": {"tester": {"engine": "opencode", "provider": "kilocode", "model": "kilo/z-ai/glm-5"}},
        }
        rows = [
            {"model": "kilo/z-ai/glm-5", "billing": "subscription"},
            {"model": "kilo/xiaomi/mimo-v2", "billing": "subscription"},
        ]
        with patch.object(transport, "configure"), patch.object(choices, "allowed", return_value=("kilo/z-ai/glm-5",)):
            configure._configure_transports(settings, SimpleNamespace(), "/ws")
        with patch.object(choices, "allowed", return_value=("kilo/xiaomi/mimo-v2",)):
            result = pool._subscription_pool(
                SimpleNamespace(), settings, "tester", "/ws", {}, offers_fn=lambda *_: rows
            )
        self.assertEqual(["kilo/z-ai/glm-5"], [row["model"] for row in result])
        legacy = {**settings}
        legacy.pop("allowed_models_by_backend")
        self.assertEqual(
            [], pool._subscription_pool(SimpleNamespace(), legacy, "tester", "/ws", {}, offers_fn=lambda *_: rows)
        )

    def test_external_quota_fallback_respects_its_own_allowed_model_list(self):
        settings = {
            "engine": "opencode",
            "provider": "claude",
            "allowed_models": ["claude-sonnet"],
            "allowed_models_by_backend": {"kilocode": ["kilo/xiaomi/mimo-v2"]},
            "roles": {"tester": {"engine": "opencode", "provider": "kilocode", "model": "kilo/z-ai/glm-5"}},
        }
        rows = [
            {"model": "kilo/z-ai/glm-5", "billing": "subscription"},
            {"model": "kilo/xiaomi/mimo-v2", "billing": "subscription"},
        ]
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "stages.toml"
            file.write_text('[allowed]\nkilocode = ["kilo/xiaomi/mimo-v2"]\n')
            result = pool._subscription_pool(
                SimpleNamespace(), settings, "tester", "/ws", {}, offers_fn=lambda *_: rows, stages_file=file
            )
        self.assertEqual(["kilo/xiaomi/mimo-v2"], [row["model"] for row in result])

    def test_quota_history_remembers_the_backend_before_a_role_is_rebound(self):
        settings = {
            "engine": "opencode",
            "provider": "claude",
            "roles": {"tester": {"engine": "opencode", "provider": "claude", "model": "claude-opus-4-5"}},
        }
        state = {
            "user_events": [
                {
                    "kind": pool.quota_route.KIND,
                    "role": "tester",
                    "engine": "opencode",
                    "from": "kilo/z-ai/glm-5",
                    "pause_status": pool.quota_route.QUOTA_STATUS,
                },
                {
                    "kind": pool.quota_route.KIND,
                    "role": "tester",
                    "engine": "opencode",
                    "from": "kilo/z-ai/glm-5.1",
                    "pause_status": pool.quota_route.QUOTA_STATUS,
                    "tool": {"from": "kilocode", "to": "claude"},
                },
            ]
        }
        self.assertEqual(
            {"kilocode:kilo", "claude:anthropic"},
            pool._quota_dead_accounts(state, settings, "tester", "claude-opus-4-5", pool.quota_route.QUOTA_STATUS),
        )

    def test_recovery_pool_excludes_roles_that_only_share_the_facade_engine(self):
        settings = {
            "engine": "opencode",
            "provider": "claude",
            "roles": {
                "builder": {"model": "claude-sonnet-4-5"},
                "tester": {"provider": "kilocode", "model": "kilo/z-ai/glm-5"},
                "completion": {"provider": "kilocode", "model": "kilo/xiaomi/mimo-v2-pro"},
            },
        }
        models = {row["model"] for row in pool._configured_pool(settings, "tester", {})}
        self.assertEqual({"kilo/z-ai/glm-5", "kilo/xiaomi/mimo-v2-pro"}, models)

    def test_stage_menu_uses_the_same_pair_independence_as_the_launch_guard(self):
        routes = {"builder": {"model": "claude-sonnet-4-5"}, "tester": {"model": "claude-opus-4-5"}}
        options = [{"model": "claude-opus-4-5", "levels": ["high"]}]
        with patch.object(choices, "offers", return_value=options):
            result = choices.run_view(
                "claude", routes, lambda role: [role], backends={"builder": "kilocode", "tester": "claude"}
            )
        tester = next(row for row in result["stages"] if row["id"] == "tester")
        self.assertIsNotNone(tester["options"][0]["unavailable"])
        self.assertFalse(
            independence.same_vendor_engine(
                {
                    "engine": "opencode",
                    "provider": "claude",
                    "roles": {
                        "builder": {"provider": "kilocode"},
                        "tester": {},
                    },
                }
            )
        )

    def test_gateway_and_native_model_aliases_cannot_check_themselves(self):
        for left, right in (
            ("claude-opus-5-5", "kilo/anthropic/claude-opus-5.5"),
            ("claude-sonnet-4-5-20250929", "anthropic/claude-sonnet-4.5-20250929"),
            ("gemini-3-pro", "google/gemini-3-pro"),
        ):
            with self.subTest(left=left, right=right):
                self.assertTrue(independence.shares(left, right, vendor_engine=True))

    def test_vendor_exception_is_decided_for_the_pair_not_the_run(self):
        settings = {
            "engine": "opencode",
            "provider": "claude",
            "roles": {
                "builder": {"model": "claude-sonnet-4-5"},
                "tester": {"engine": "opencode", "provider": "kilocode", "model": "anthropic/claude-opus-4-5"},
                "planner": {"model": "claude-sonnet-4-5"},
                "plan_reviewer": {"model": "claude-opus-4-5"},
            },
        }
        self.assertEqual(["tester"], [row["verifier"] for row in independence.clashes(settings)])
        independent = copy.deepcopy(settings)
        independent["roles"]["tester"]["model"] = "google/gemini-3-pro"
        self.assertEqual([], independence.clashes(independent))
