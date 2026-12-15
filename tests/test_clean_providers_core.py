"""Track B1 Step 2 proof & regression suite for clean-core ``src/autocode/providers/``.

Proves:
1. Strict zero-``tools/`` isolation (subprocess ``python -I`` with ``sys.meta_path`` blocker
   + negative control proving the blocker catches a leak + static AST checks for zero
   ``tools/`` imports, zero ``except ImportError:`` shims, zero ``# type: ignore``, zero cycles).
2. Strict ``mypy --enable-error-code no-redef --disallow-untyped-defs`` passes with 0 errors.
3. All 6 owner-approved backends preserved; retired ``direct`` / ``autocode`` refused everywhere.
4. Model identity, vendor-family, billing-plan, and verifier-independence parity vs legacy ``tools/``.
5. ``stages.toml`` saved choices & ``[allowed]`` cross-compatibility + fail-closed validation.
6. Tier 1A strict cross-vendor quota failover (v1 + v2 4-role, symmetric producer/verifier
   independence, subscription gateway safety, case-bypass resistance, quota reset/clear,
   and direct side-by-side parity vs legacy ``tools/autocode_quota_fallback.py``).
"""

from __future__ import annotations

import ast
import datetime as dt
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

import autocode_model_identity as legacy_identity
import autocode_quota_fallback as legacy_fallback
import autocode_quota_route as legacy_quota_route
import autocode_role_route as legacy_role_route
import autocode_stage_choices as legacy_stage_choices

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
CLEAN_PACKAGE_ROOT = SRC_DIR / "autocode"
TOOLS_DIR = REPO_ROOT / "tools"

# Stashed legacy ``autocode`` module (tools/autocode.py) if already imported in a shared pytest process.
_STASHED_AUTOCODE: dict[str, ModuleType] = {}
_ADDED_SRC_PATH = False
_PROVIDERS: ModuleType | None = None


def setUpModule() -> None:
    """Load clean-core ``src/autocode/providers`` without colliding with legacy ``tools/autocode.py``."""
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
    import importlib

    _PROVIDERS = importlib.import_module("autocode.providers")
    origin = Path(str(_PROVIDERS.__file__)).resolve()
    if CLEAN_PACKAGE_ROOT.resolve() not in origin.parents:
        raise AssertionError(f"Expected src/autocode/providers, got {origin}")


def tearDownModule() -> None:
    """Restore any stashed legacy ``autocode`` module so shared pytest sessions stay clean."""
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
    assert _PROVIDERS is not None, "setUpModule must run before tests"
    return _PROVIDERS


@dataclass
class _StubBackend:
    """In-memory ProviderBackend double implementing the structural clean-core protocol."""

    name: str
    default_models: dict[str, str]
    label: str = ""
    executable: str = ""
    configured: bool = True
    signed_in: bool = True
    login_reason: str = ""
    login_models: tuple[str, ...] = ()
    listed_models: set[str] | None = None
    refuse_login_exc: Exception | None = None
    refuse_route_models: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        p = _prov()
        if not self.label:
            self.label = p.backend_label(self.name)
        if not self.executable:
            self.executable = p.backend_executable(self.name)

    def login_check(self, workspace: Path | None = None):
        p = _prov()
        if self.refuse_login_exc is not None:
            raise self.refuse_login_exc
        return p.LoginStatus(
            signed_in=self.signed_in,
            account=self.label,
            billing="subscription",
            models=self.login_models,
            reason=self.login_reason or ("" if self.signed_in else f"{self.label} not signed in"),
        )

    def check_route(self, role: str, route, workspace: Path | None = None) -> None:
        if route.model in self.refuse_route_models:
            raise RuntimeError(f"{self.name} refused route {route.model}")
        if self.listed_models is not None and route.model not in self.listed_models:
            raise RuntimeError(f"{self.name} does not list {route.model}")

    def local_settings(self, workspace: Path | None = None):
        p = _prov()
        return p.TransportIdentity(
            provider=self.name,
            executable=f"/usr/bin/{self.executable}",
            version="1.0.0",
            config_sha256="a" * 64,
            identity_version=1,
        )


@dataclass
class _StubPolicyBackend(_StubBackend):
    """Stub backend implementing CheckerModelPolicy (e.g. Gemini older_than_builder guard)."""

    older_models: set[str] = field(default_factory=set)
    newer_checkers: dict[str, str] = field(default_factory=dict)

    def checker_models(self, listed: Sequence[str] | None) -> Mapping[str, str]:
        if listed and self.newer_checkers:
            return dict(self.newer_checkers)
        return {}

    def older_than_builder(self, model: str) -> bool:
        return model in self.older_models


class CleanCoreIsolationAndStaticGateTests(unittest.TestCase):
    """Prove zero legacy ``tools/`` leakage, zero dual-import shims, zero cycles, and strict mypy."""

    def test_isolated_subprocess_imports_providers_with_zero_tools_modules(self) -> None:
        probe = f"""
import importlib, pathlib, sys
tools_dir = pathlib.Path({str(TOOLS_DIR.resolve())!r}).resolve()
src_dir = pathlib.Path({str(SRC_DIR.resolve())!r}).resolve()

class LegacyToolsBlocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "autocode_cli" or fullname.startswith(("autocode_cli.", "tools.", "autocode_")):
            raise ImportError(f"blocked legacy import: {{fullname}}")
        return None

sys.meta_path.insert(0, LegacyToolsBlocker())
sys.path = [str(src_dir), *[p for p in sys.path if pathlib.Path(p).resolve() != tools_dir]]

mod = importlib.import_module("autocode.providers")
assert hasattr(mod, "choose_quota_failover")
assert hasattr(mod, "BackendRegistry")
assert hasattr(mod, "load_stage_config")

leaked = []
for name, loaded in list(sys.modules.items()):
    f = getattr(loaded, "__file__", None)
    if not f:
        continue
    resolved = pathlib.Path(f).resolve()
    if resolved == tools_dir or tools_dir in resolved.parents:
        leaked.append((name, str(resolved)))
assert not leaked, f"Leaked tools/ modules: {{leaked}}"
print("ISOLATION_OK")
"""
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        # Deliberately poison PYTHONPATH to prove -I + blocker isolates cleanly.
        env["PYTHONPATH"] = str(TOOLS_DIR)
        res = subprocess.run(
            [sys.executable, "-I", "-c", probe],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(0, res.returncode, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("ISOLATION_OK", res.stdout)

    def test_negative_control_blocker_catches_tools_import_leak(self) -> None:
        """Adversarial negative control: prove the isolation harness fails closed if a tools/ import occurs."""
        probe = f"""
import pathlib, sys
tools_dir = pathlib.Path({str(TOOLS_DIR.resolve())!r}).resolve()
src_dir = pathlib.Path({str(SRC_DIR.resolve())!r}).resolve()

class LegacyToolsBlocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "autocode_cli" or fullname.startswith(("autocode_cli.", "tools.", "autocode_")):
            raise ImportError(f"blocked legacy import: {{fullname}}")
        return None

sys.meta_path.insert(0, LegacyToolsBlocker())
sys.path = [str(src_dir), str(tools_dir), *sys.path]
import autocode_model_identity  # must be blocked
"""
        res = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=False)
        self.assertNotEqual(0, res.returncode)
        self.assertIn("blocked legacy import", res.stderr)

    def test_static_ast_zero_tools_imports_zero_dual_import_shims_zero_type_ignores_zero_cycles(self) -> None:
        py_files = sorted(CLEAN_PACKAGE_ROOT.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 6)
        graph: dict[str, set[str]] = {}
        module_names: dict[Path, str] = {}
        for path in py_files:
            rel = path.relative_to(SRC_DIR).with_suffix("")
            mod = ".".join(rel.parts[:-1] if rel.parts[-1] == "__init__" else rel.parts)
            module_names[path] = mod
            graph[mod] = set()

        for path in py_files:
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("type: ignore", source, f"Found forbidden type: ignore in {path}")
            tree = ast.parse(source, filename=str(path))
            mod = module_names[path]
            pkg_parts = mod.split(".") if path.name == "__init__.py" else mod.split(".")[:-1]

            # Zero `except ImportError:` dual-import shims.
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler):
                    exc_name = ast.unparse(node.type) if node.type is not None else ""
                    self.assertNotIn("ImportError", exc_name, f"Dual-import shim found in {path}:{node.lineno}")
                    self.assertNotIn("ModuleNotFoundError", exc_name, f"Dual-import shim found in {path}:{node.lineno}")

                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, {"tools", "autocode_cli"}, f"Legacy import {alias.name} in {path}")
                        self.assertFalse(top.startswith("autocode_"), f"Legacy flat import {alias.name} in {path}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        top = node.module.split(".")[0]
                        self.assertNotIn(top, {"tools", "autocode_cli"}, f"Legacy import {node.module} in {path}")
                        self.assertFalse(top.startswith("autocode_"), f"Legacy flat import {node.module} in {path}")
                    elif node.level > 0:
                        base = pkg_parts[: len(pkg_parts) - node.level + 1]
                        target = ".".join([*base, *([node.module] if node.module else [])])
                        if target in graph and target != mod:
                            graph[mod].add(target)

        # Cycle check: no module reaches itself.
        for start in graph:
            seen: set[str] = set()
            stack = list(graph[start])
            while stack:
                cur = stack.pop()
                if cur in seen:
                    continue
                seen.add(cur)
                stack.extend(graph.get(cur, ()))
            self.assertNotIn(start, seen, f"Import cycle detected involving {start}: {graph}")

    def test_strict_mypy_no_redef_passes_with_zero_errors(self) -> None:
        mypy_bin = REPO_ROOT / ".venv" / "bin" / "mypy"
        if not mypy_bin.is_file():
            self.skipTest("repo .venv mypy not present")
        res = subprocess.run(
            [
                str(mypy_bin),
                "--enable-error-code",
                "no-redef",
                "--disallow-untyped-defs",
                "--check-untyped-defs",
                "--warn-unused-ignores",
                "--warn-redundant-casts",
                "--no-warn-unused-configs",
                str(CLEAN_PACKAGE_ROOT),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, res.returncode, f"strict mypy failed:\n{res.stdout}\n{res.stderr}")


class BackendRegistryAndRetirementTests(unittest.TestCase):
    """All 6 approved backends preserved; retired ``direct`` / ``autocode`` refused fail-closed."""

    def test_all_six_approved_backends_have_complete_specs_and_defaults(self) -> None:
        p = _prov()
        self.assertEqual(("claude", "codex", "opencode", "kilocode", "gemini", "agy"), p.APPROVED_BACKENDS)
        for name in p.APPROVED_BACKENDS:
            spec = p.BackendRegistry.spec(name)
            self.assertEqual(name, spec.name)
            self.assertTrue(spec.label)
            self.assertTrue(spec.executable)
            for role in (*p.V1_STAGES, *p.V2_ROLES):
                model = p.lookup_default_model(role, spec.default_models)
                self.assertTrue(model, f"{name} missing default model for role {role}")

    def test_retired_direct_and_autocode_backends_refused_everywhere(self) -> None:
        p = _prov()
        reg = p.BackendRegistry()
        for retired in ("direct", "autocode"):
            with self.subTest(retired=retired):
                with self.assertRaises(p.RetiredBackendError):
                    p.validate_backend_name(retired)
                with self.assertRaises(p.RetiredBackendError):
                    p.validate_backend_name(retired, allow_custom=True)
                with self.assertRaises(p.RetiredBackendError):
                    p.BackendRegistry.spec(retired)
                with self.assertRaises(p.RetiredBackendError):
                    reg.get(retired)
                with self.assertRaises(p.RetiredBackendError):
                    reg.register(_StubBackend(name=retired, default_models={}))
                with self.assertRaises(p.RetiredBackendError):
                    p.default_backend_choice(env={"AUTOCODE_PROVIDER": retired})
                with self.assertRaises(p.RetiredBackendError):
                    p.select_backend(retired)
                with tempfile.TemporaryDirectory() as tmp:
                    cfg = Path(tmp) / "config.toml"
                    cfg.write_text(f'default_provider = "{retired}"\n', encoding="utf-8")
                    with self.assertRaises(p.RetiredBackendError):
                        p.default_backend_choice(env={}, config_path=cfg)

    def test_registry_and_selection_rules_fail_closed(self) -> None:
        p = _prov()
        reg = p.BackendRegistry()
        claude = _StubBackend(name="claude", default_models=dict(p.APPROVED_BACKEND_SPECS["claude"].default_models))
        reg.register(claude)
        self.assertIs(claude, reg.get("claude"))
        self.assertTrue(reg.has("claude"))
        self.assertFalse(reg.has("codex"))
        self.assertFalse(reg.has("direct"))
        with self.assertRaises(ValueError):
            reg.register(claude)  # duplicate without replace=True
        with self.assertRaises(p.UnknownBackendError):
            reg.get("codex")
        with self.assertRaises(p.UnknownBackendError):
            reg.get("unknown_vendor")
        with self.assertRaises(ValueError):
            p.validate_backend_name("UPPER")

        # Selection precedence & resume immutability.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            self.assertEqual(("opencode", "built-in default"), p.default_backend_choice(env={}, config_path=cfg))
            cfg.write_text('default_provider = "agy"\n', encoding="utf-8")
            self.assertEqual("agy", p.default_backend_choice(env={}, config_path=cfg)[0])
            self.assertEqual(
                ("claude", "AUTOCODE_PROVIDER"),
                p.default_backend_choice(env={"AUTOCODE_PROVIDER": "claude"}, config_path=cfg),
            )
            self.assertEqual("agy", p.select_backend(None, saved_provider="agy", env={}, config_path=cfg))
            with self.assertRaises(ValueError):
                p.select_backend("claude", saved_provider="agy", env={}, config_path=cfg)
            with self.assertRaises(ValueError):
                p.select_backend("codex", env={}, config_path=cfg)
            cfg.write_text("default_provider = [bad\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                p.default_backend_choice(env={}, config_path=cfg)

    def test_auth_route_spec_unambiguous_matching_and_billing(self) -> None:
        p = _prov()
        route = p.AuthRouteSpec(
            models_prefix="openai/",
            name="OpenAI",
            pattern=r"^\s*[●•]\s+OpenAI\s+(\S+)\s*$",
            expect=("oauth", "api"),
            billing={"oauth": "subscription", "api": "pay per token"},
        )
        self.assertEqual([], route.validate())
        self.assertEqual("oauth", route.connected_mode("● OpenAI oauth\n"))
        self.assertEqual("subscription", route.billing_for_mode("oauth"))
        self.assertEqual("pay per token", route.billing_for_mode("api"))
        # Ambiguous dual login refuses to guess which login bills.
        self.assertIsNone(route.connected_mode("● OpenAI oauth\n● OpenAI api\n"))
        self.assertIsNone(route.connected_mode("● OpenAI expired\n"))

        bad_route = p.AuthRouteSpec(
            models_prefix="x/",
            name="Bad",
            pattern=".*",
            expect=("oauth", "oauth"),
            billing={"bogus": "subscription"},
        )
        self.assertEqual(2, len(bad_route.validate()))


class IdentityAndParityTests(unittest.TestCase):
    """Exact parity with legacy ``autocode_model_identity`` + ``autocode_role_route`` plus case hardening."""

    def test_model_identity_family_and_billing_parity_with_legacy(self) -> None:
        p = _prov()
        samples = [
            "claude-opus-5-5",
            "claude-opus-5.5",
            "claude-haiku-4-5-20251001",
            "anthropic/claude-sonnet-5-5",
            "kilo/anthropic/claude-opus-5.5",
            "cursor-acp/claude-opus-5-5",
            "github-copilot/claude-opus-5-5",
            "gpt-6.2-astra",
            "openai/gpt-6-sol",
            "cursor-acp/gpt-6-sol",
            "custom/gpt-6-sol",
            "openai/o3-mini",
            "o4-mini",
            "gemini-4-carbon",
            "gemini-4-neon",
            "google/gemini-3.5-pro",
            "google/gemma-3-27b",
            "zai-coding-plan/glm-5.3",
            "zhipuai-coding-plan/glm-5.3",
            "xiaomi-token-plan-sgp/mimo-v2",
            "alibaba-token-plan/qwen3.8-max",
            "meta.llama3-70b",
            "deepseek-r1",
            "moonshot-v1",
            "mistral-large-2",
            "minimax-m2",
            "grok-3",
            "cursor-acp/auto",
            "opencode/auto-frontier",
            "custom/proprietary-x1",
        ]
        for model in samples:
            with self.subTest(model=model):
                self.assertEqual(legacy_identity.identity(model), p.model_identity(model))
                self.assertEqual(legacy_identity.family(model), p.model_family(model))
                self.assertEqual(legacy_identity.router(model), p.is_router_model(model))
                self.assertEqual(legacy_role_route.plan(model), p.billing_plan(model))
                self.assertEqual(
                    legacy_role_route.plan(model, openai_auth="oauth"),
                    p.billing_plan(model, openai_auth="oauth"),
                )
                self.assertEqual(
                    legacy_role_route.plan(model, openai_auth="api"),
                    p.billing_plan(model, openai_auth="api"),
                )
        # Extra clean-core router guard: Antigravity's multi-model orchestrator is also a router.
        self.assertTrue(p.is_router_model("gemini-pro-orchestrator"))
        self.assertTrue(p.is_router_model("gemini-pro-orchestrator-v2"))

    def test_case_bypass_resistance_for_family_and_billing(self) -> None:
        p = _prov()
        self.assertEqual("openai", p.model_family("OpenAI/GPT-6-SOL"))
        self.assertEqual("gemini", p.model_family("Google/Gemini-3.5-Pro"))
        self.assertEqual("glm", p.model_family("ZAI-CODING-PLAN/custom-v1"))
        self.assertEqual("pay per token", p.billing_plan("Anthropic/claude-opus-5-5")[1])
        self.assertEqual("pay per token", p.billing_plan("KILO/openai/gpt-6-sol")[1])
        self.assertEqual("subscription", p.billing_plan("OpenAI/gpt-6-sol", openai_auth="oauth")[1])

    def test_verifier_independence_and_vendor_route_resolution(self) -> None:
        p = _prov()
        # Cross-vendor independence.
        self.assertIsNone(p.independence_clash("gemini-4-carbon", "gpt-6.2-astra"))
        self.assertIsNotNone(p.independence_clash("gemini-4-carbon", "google/gemini-3.5-pro"))
        self.assertIsNotNone(p.independence_clash("claude-opus-5-5", "kilo/anthropic/claude-opus-5.5"))
        # Same-vendor single-engine exception allows distinct models, never identical model.
        self.assertIsNone(p.independence_clash("claude-sonnet-5-5", "claude-opus-5-5", same_vendor_engine=True))
        self.assertIsNotNone(p.independence_clash("claude-opus-5-5", "claude-opus-5.5", same_vendor_engine=True))
        # vendor_for_route resolves both single-vendor tools and gateways.
        self.assertEqual("gemini", p.vendor_for_route("agy"))
        self.assertEqual("claude", p.vendor_for_route("agy", "claude-opus-5-5"))
        for role, counterpart in (("verifier", "builder"), ("builder", "verifier")):
            tools, families = p.forbidden_counterpart_vendors(
                "agy", {counterpart: p.RouteSpec("agy", "claude-opus-5-5")}, role
            )
            self.assertIn("agy", tools)
            self.assertIn("claude", families)
            self.assertNotIn("gemini", families)
            self.assertFalse(p.is_same_vendor_candidate("gemini", "gemini-4-neon", tools, families))
            self.assertTrue(p.is_same_vendor_candidate("claude", "claude-sonnet-5-5", tools, families))
        self.assertEqual("gemini", p.vendor_for_route("agy", "gemini-4-neon"))
        self.assertEqual("gemini", p.vendor_for_route("gemini"))
        self.assertEqual("openai", p.vendor_for_route("codex"))
        self.assertEqual("claude", p.vendor_for_route("claude"))
        self.assertEqual("glm", p.vendor_for_route("opencode", "zai-coding-plan/glm-5.3"))
        self.assertEqual("gemini", p.vendor_for_route("opencode", "google/gemini-3.5-pro"))


class StageChoicesAndConfigCompatibilityTests(unittest.TestCase):
    """Saved stage choices round-trip, legacy compatibility, precedence, and fail-closed checks."""

    def test_round_trip_and_bidirectional_legacy_stages_toml_compatibility(self) -> None:
        p = _prov()
        with tempfile.TemporaryDirectory() as tmp:
            stages_file = Path(tmp) / "stages.toml"
            # 1. Write with legacy autocode_stage_choices.save() -> read with clean-core load_stage_config().
            legacy_stage_choices.save(
                {
                    "claude": {
                        "planner": {"model": "claude-opus-5-5", "effort": "high"},
                        "builder": {"model": "claude-sonnet-5-5", "effort": "medium"},
                    },
                    "opencode": {
                        "planner": {"model": "zai-coding-plan/glm-5.3", "effort": "high"},
                        "plan_reviewer": {"model": "openai/gpt-6-sol", "effort": None},
                    },
                },
                stages_file,
                allowed={"opencode": ("zai-coding-plan/glm-5.3", "openai/gpt-6-sol")},
            )
            loaded = p.load_stage_config(stages_file)
            self.assertEqual(p.StageChoice("claude-opus-5-5", "high"), loaded.for_backend("claude")["planner"])
            self.assertEqual(p.StageChoice("openai/gpt-6-sol", None), loaded.for_backend("opencode")["plan_reviewer"])
            self.assertEqual(("zai-coding-plan/glm-5.3", "openai/gpt-6-sol"), loaded.allowed_for("opencode"))

            # 2. Save with clean-core save_stage_config() -> read back with BOTH clean-core and legacy loader!
            stages_file_2 = Path(tmp) / "stages-clean.toml"
            p.save_stage_config(loaded, stages_file_2)
            reloaded_clean = p.load_stage_config(stages_file_2)
            self.assertEqual(loaded.choices, reloaded_clean.choices)
            self.assertEqual(loaded.allowed, reloaded_clean.allowed)
            reloaded_legacy = legacy_stage_choices.load(stages_file_2)
            self.assertEqual("claude-opus-5-5", reloaded_legacy["claude"]["planner"]["model"])
            self.assertEqual("high", reloaded_legacy["claude"]["planner"]["effort"])
            self.assertEqual(
                ("zai-coding-plan/glm-5.3", "openai/gpt-6-sol"),
                legacy_stage_choices.allowed("opencode", stages_file_2),
            )

    def test_legacy_aliases_and_v2_roles_supported_and_bad_configs_fail_closed(self) -> None:
        p = _prov()
        with tempfile.TemporaryDirectory() as tmp:
            # Legacy alias migration (glm -> planner, terra -> builder) + v2 roles (architect, verifier).
            alias_file = Path(tmp) / "aliases.toml"
            alias_file.write_text(
                '[agy]\nglm = { model = "gemini-4-carbon", effort = "high" }\n'
                'terra = { model = "gemini-4-hydrogen", effort = "medium" }\n'
                '[claude]\narchitect = { model = "claude-opus-5-5", effort = "high" }\n'
                'verifier = { model = "claude-fable-5-2", effort = "high" }\n',
                encoding="utf-8",
            )
            cfg = p.load_stage_config(alias_file)
            self.assertEqual("gemini-4-carbon", cfg.for_backend("agy")["planner"].model)
            self.assertEqual("gemini-4-hydrogen", cfg.for_backend("agy")["builder"].model)
            self.assertEqual("claude-opus-5-5", cfg.for_backend("claude")["architect"].model)
            self.assertEqual("claude-fable-5-2", cfg.for_backend("claude")["verifier"].model)

            # Adversarial fail-closed cases.
            bad_cases = {
                "retired_direct_table": '[direct]\nbuilder = { model = "m1" }\n',
                "retired_autocode_table": '[autocode]\nbuilder = { model = "m1" }\n',
                "retired_in_allowed": '[allowed]\ndirect = ["m1"]\n',
                "duplicate_alias": '[agy]\nglm = { model = "m1" }\nplanner = { model = "m2" }\n',
                "unknown_stage": '[agy]\ninvented_role = { model = "m1" }\n',
                "default_effort_sentinel": '[agy]\nbuilder = { model = "m1", effort = "default" }\n',
                "shell_injection_effort": '[agy]\nbuilder = { model = "m1", effort = "high; rm -rf /" }\n',
                "duplicate_allowed_model": '[allowed]\nagy = ["gemini-4-neon", "gemini-4-neon"]\n',
                "empty_allowed_list": "[allowed]\nagy = []\n",
                "corrupt_toml": "[agy\nbuilder = { model = \n",
            }
            for case_name, content in bad_cases.items():
                with self.subTest(case=case_name):
                    bad_file = Path(tmp) / f"{case_name}.toml"
                    bad_file.write_text(content, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        p.load_stage_config(bad_file)

    def test_resolve_stage_routes_precedence_and_effort_fitting(self) -> None:
        p = _prov()
        defaults = {
            "architect": p.StageChoice("gemini-4-hydrogen", "medium"),
            "plan_reviewer": p.StageChoice("gemini-4-neon", "high"),
            "builder": p.StageChoice("gemini-4-hydrogen", "medium"),
            "verifier": p.StageChoice("gemini-4-neon", "high"),
        }
        saved = {
            "architect": p.StageChoice("gemini-4-carbon", "high"),
            "builder": p.StageChoice("gemini-4-carbon", "low"),
        }
        project = {"builder": p.StageChoice("gemini-4-hydrogen", "high")}
        cli = {"architect": p.StageChoice("gemini-4-neon", None)}  # model override without effort

        resolved = p.resolve_stage_routes(
            "agy",
            defaults,
            saved=saved,
            project_overrides=project,
            cli_overrides=cli,
        )
        # CLI model wins; saved effort for the OLD model (gemini-4-carbon) must NOT carry onto gemini-4-neon!
        self.assertEqual("gemini-4-neon", resolved["architect"].model)
        self.assertEqual("user_explicit", resolved["architect"].origin)
        self.assertEqual("medium", resolved["architect"].effort)
        self.assertEqual("runner_default", resolved["architect"].effort_origin)
        # Project wins over saved.
        self.assertEqual("gemini-4-hydrogen", resolved["builder"].model)
        self.assertEqual("project", resolved["builder"].origin)
        self.assertEqual("high", resolved["builder"].effort)
        # Single-model overrides everything and ignores saved choices.
        single = p.resolve_stage_routes(
            "agy", defaults, saved=saved, single_model="gemini-4-carbon", shared_effort="low"
        )
        for role in defaults:
            self.assertEqual("gemini-4-carbon", single[role].model)
            self.assertEqual("single_model", single[role].origin)
            self.assertEqual("low", single[role].effort)
            self.assertEqual("shared_effort", single[role].effort_origin)
        # Nearest effort fitting (GLM declares low/high/max, no medium -> moves to next stronger: high).
        self.assertEqual("high", p.nearest_effort("medium", ("low", "high", "max")))
        self.assertEqual("high", p.nearest_effort("xhigh", ("low", "high")))
        self.assertIsNone(p.nearest_effort("medium", ()))


class Tier1AStrictCrossVendorFailoverTests(unittest.TestCase):
    """Tier 1A strict cross-vendor quota failover, second-vendor launch, and legacy parity."""

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

        p = _prov()
        self.registry = p.BackendRegistry()
        self.stubs: dict[str, _StubBackend] = {
            "claude": _StubBackend(
                name="claude", default_models=dict(p.APPROVED_BACKEND_SPECS["claude"].default_models)
            ),
            "codex": _StubBackend(name="codex", default_models=dict(p.APPROVED_BACKEND_SPECS["codex"].default_models)),
            "agy": _StubBackend(name="agy", default_models=dict(p.APPROVED_BACKEND_SPECS["agy"].default_models)),
            "gemini": _StubBackend(
                name="gemini", default_models=dict(p.APPROVED_BACKEND_SPECS["gemini"].default_models)
            ),
            "opencode": _StubBackend(
                name="opencode",
                default_models=dict(p.APPROVED_BACKEND_SPECS["opencode"].default_models),
                configured=False,
            ),
            "kilocode": _StubBackend(
                name="kilocode",
                default_models=dict(p.APPROVED_BACKEND_SPECS["kilocode"].default_models),
                configured=True,
            ),
        }
        for stub in self.stubs.values():
            self.registry.register(stub)
        self.installed: set[str] = {"claude", "codex", "agy", "gemini"}

    def _which(self, exe: str) -> str | None:
        return f"/usr/bin/{exe}" if exe in self.installed else None

    def _agy_v1_roles(self):
        p = _prov()
        return {
            "planner": p.RouteSpec(backend="agy", model="gemini-4-carbon"),
            "plan_reviewer": p.RouteSpec(backend="codex", model="gpt-6.2-astra"),
            "builder": p.RouteSpec(backend="agy", model="gemini-4-hydrogen"),
            "tester": p.RouteSpec(backend="codex", model="gpt-6.2-sol"),
            "completion": p.RouteSpec(backend="codex", model="gpt-6.2-sol"),
        }

    def _agy_v2_roles(self):
        p = _prov()
        return {
            "architect": p.RouteSpec(backend="agy", model="gemini-4-carbon"),
            "plan_reviewer": p.RouteSpec(backend="codex", model="gpt-6.2-astra"),
            "builder": p.RouteSpec(backend="agy", model="gemini-4-hydrogen"),
            "verifier": p.RouteSpec(backend="codex", model="gpt-6.2-sol"),
        }

    def test_2026_12_09_exact_repro_never_degrades_to_agy_or_gemini_when_claude_unavailable(self) -> None:
        """Exact reproduction of 2026-12-09 bug: agy planner + codex quota exhausted + claude down -> STOPPED."""
        p = _prov()
        self.stubs["claude"].signed_in = False
        decision = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v1_roles(),
            role="plan_reviewer",
            registry=self.registry,
            which=self._which,
        )
        self.assertTrue(decision.exhausted)
        self.assertIsNone(decision.selected)
        self.assertIn("quota_exhausted", decision.stop_reason)
        self.assertIn("agy", decision.forbidden_vendors)
        self.assertIn("gemini", decision.forbidden_vendors)
        self.assertIn("codex", decision.spent_backends)

    def test_v2_four_role_architect_and_verifier_strict_cross_vendor_failover(self) -> None:
        p = _prov()
        # 1. plan_reviewer on codex hits quota while architect is on agy -> moves to claude.
        decision = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v2_roles(),
            role="plan_reviewer",
            registry=self.registry,
            which=self._which,
        )
        self.assertFalse(decision.exhausted)
        self.assertIsNotNone(decision.selected)
        assert decision.selected is not None
        self.assertEqual(("claude", "claude-fable-5-2"), (decision.selected.backend, decision.selected.model))

        # 2. verifier on codex hits quota while builder is on agy, claude down -> NEVER picks agy/gemini!
        self.stubs["claude"].signed_in = False
        ver_decision = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v2_roles(),
            role="verifier",
            registry=self.registry,
            which=self._which,
        )
        self.assertTrue(ver_decision.exhausted)
        self.assertIsNone(ver_decision.selected)

        # 3. verifier on codex with builder on claude -> moves to agy/gemini-4-neon (never claude).
        claude_v2 = {
            "architect": p.RouteSpec(backend="claude", model="claude-opus-5-5"),
            "plan_reviewer": p.RouteSpec(backend="codex", model="gpt-6.2-astra"),
            "builder": p.RouteSpec(backend="claude", model="claude-sonnet-5-5"),
            "verifier": p.RouteSpec(backend="codex", model="gpt-6.2-sol"),
        }
        v_move = p.choose_quota_failover(
            run_backend="claude",
            roles=claude_v2,
            role="verifier",
            registry=self.registry,
            which=self._which,
        )
        self.assertFalse(v_move.exhausted)
        assert v_move.selected is not None
        self.assertEqual(("agy", "gemini-4-neon"), (v_move.selected.backend, v_move.selected.model))

    def test_symmetric_producer_failover_refuses_to_collide_with_verifier_vendor(self) -> None:
        """If builder (agy) hits quota while verifier is codex and claude is down, builder must NOT move to codex."""
        p = _prov()
        self.stubs["claude"].signed_in = False
        decision = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v2_roles(),
            role="builder",
            registry=self.registry,
            which=self._which,
        )
        self.assertTrue(decision.exhausted)
        self.assertIsNone(decision.selected)
        self.assertIn("codex", decision.forbidden_vendors)
        self.assertIn("openai", decision.forbidden_vendors)

        # Once claude IS signed in, builder cleanly moves to claude (different from codex verifier!).
        self.stubs["claude"].signed_in = True
        moved = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v2_roles(),
            role="builder",
            registry=self.registry,
            which=self._which,
        )
        self.assertFalse(moved.exhausted)
        assert moved.selected is not None
        self.assertEqual(("claude", "claude-sonnet-5-5"), (moved.selected.backend, moved.selected.model))

    def test_subscription_gateway_security_blocks_same_vendor_pay_per_token_routers_and_case_bypasses(self) -> None:
        """Adversarial subscription-gateway filter test: only genuine different-vendor subscriptions survive."""
        p = _prov()
        self.installed = {"codex", "agy", "gemini", "opencode", "kilo"}
        self.stubs["claude"].signed_in = False

        def adversarial_discover(backend, _ws=None):
            if backend.name == "opencode":
                return [
                    # Same vendor as agy planner (including mixed-case attempt!)
                    p.SubscriptionCandidate("opencode", "google/gemini-3.5-pro", "Google", "subscription"),
                    p.SubscriptionCandidate("opencode", "Google/Gemini-3.5-Pro", "Google", "subscription"),
                    p.SubscriptionCandidate("opencode", "cursor-acp/gemini-3.5-pro", "Cursor", "subscription"),
                    # Exhausted codex/openai account (including mixed-case attempt!)
                    p.SubscriptionCandidate("opencode", "OpenAI/gpt-6-sol", "OpenAI", "subscription"),
                    # Gateway router
                    p.SubscriptionCandidate("opencode", "cursor-acp/auto", "Cursor", "subscription"),
                    # No toolcall
                    p.SubscriptionCandidate(
                        "opencode", "zai-coding-plan/glm-no-tools", "Z.AI", "subscription", toolcall=False
                    ),
                    # Pay-per-token API key (and a lying candidate claiming subscription!)
                    p.SubscriptionCandidate("opencode", "anthropic/claude-opus-5-5", "Anthropic", "pay per token"),
                    p.SubscriptionCandidate("opencode", "Anthropic/claude-sonnet-5-5", "Anthropic", "subscription"),
                    p.SubscriptionCandidate("opencode", "opencode/glm-5.3-flash-free", "OpenCode Zen", "subscription"),
                    # Dead account bucket
                    p.SubscriptionCandidate("opencode", "xiaomi-token-plan-sgp/mimo-v2", "Xiaomi", "subscription"),
                    # Legitimate different-vendor subscription (should be selected!)
                    p.SubscriptionCandidate("opencode", "zai-coding-plan/glm-5.3", "Z.AI Coding Plan", "subscription"),
                ]
            return [
                p.SubscriptionCandidate("kilocode", "kilo/openai/gpt-6-sol", "Kilo Gateway", "subscription"),
                p.SubscriptionCandidate("kilocode", "alibaba-token-plan/qwen3.8-max", "Alibaba", "subscription"),
            ]

        decision = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v2_roles(),
            role="plan_reviewer",
            registry=self.registry,
            dead_accounts={"xiaomi-token-plan"},
            which=self._which,
            discover=adversarial_discover,
        )
        self.assertFalse(decision.exhausted)
        assert decision.selected is not None
        self.assertEqual(("opencode", "zai-coding-plan/glm-5.3"), (decision.selected.backend, decision.selected.model))

        # If zai-coding-plan is ALSO dead, falls cleanly to kilocode alibaba-token-plan/qwen3.8-max (NEVER kilo/).
        decision_2 = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v2_roles(),
            role="plan_reviewer",
            registry=self.registry,
            dead_accounts={"xiaomi-token-plan", "zai-coding-plan"},
            which=self._which,
            discover=adversarial_discover,
        )
        self.assertFalse(decision_2.exhausted)
        assert decision_2.selected is not None
        self.assertEqual(
            ("kilocode", "alibaba-token-plan/qwen3.8-max"),
            (decision_2.selected.backend, decision_2.selected.model),
        )

        # If alibaba-token-plan is ALSO dead, EVERY remaining candidate is unsafe -> exhausted=True!
        decision_3 = p.choose_quota_failover(
            run_backend="agy",
            roles=self._agy_v2_roles(),
            role="plan_reviewer",
            registry=self.registry,
            dead_accounts={"xiaomi-token-plan", "zai-coding-plan", "kilocode:alibaba-token-plan"},
            which=self._which,
            discover=adversarial_discover,
        )
        self.assertTrue(decision_3.exhausted)
        self.assertIsNone(decision_3.selected)

    def test_quota_event_reset_expiry_clearing_and_opt_out_guards(self) -> None:
        p = _prov()
        now = dt.datetime(2026, 12, 9, 12, 0, tzinfo=dt.UTC)
        past = now - dt.timedelta(minutes=5)
        future = now + dt.timedelta(hours=1)

        # claude still spent (future reset) -> exhausted.
        spent_future = p.spent_backends([p.QuotaEvent("claude", reset_at=future)], "codex", now=now)
        self.assertEqual({"claude", "codex"}, spent_future)

        # claude reset expired -> un-spent!
        spent_expired = p.spent_backends([p.QuotaEvent("claude", reset_at=past)], "codex", now=now)
        self.assertEqual({"codex"}, spent_expired)

        # claude explicitly cleared after quota stop -> un-spent!
        spent_cleared = p.spent_backends(
            [p.QuotaEvent("claude", reset_at=future), p.QuotaEvent("claude", cleared_at=now)],
            "codex",
            now=now,
        )
        self.assertEqual({"codex"}, spent_cleared)

        # proactive_sibling does NOT mark backend spent.
        spent_proactive = p.spent_backends(
            [p.QuotaEvent("claude", proactive_sibling=True)],
            "codex",
            now=now,
        )
        self.assertEqual({"codex"}, spent_proactive)

        # Opt-out guards (single_model_mode, auto_select_disabled, AUTOCODE_SECOND_VENDOR=off).
        for kwargs in (
            {"single_model_mode": True},
            {"auto_select_disabled": True},
            {"environ": {"AUTOCODE_SECOND_VENDOR": "off"}},
        ):
            with self.subTest(kwargs=kwargs):
                res = p.choose_quota_failover(
                    run_backend="agy",
                    roles=self._agy_v1_roles(),
                    role="plan_reviewer",
                    registry=self.registry,
                    which=self._which,
                    **kwargs,
                )
                self.assertTrue(res.exhausted)
                self.assertIsNone(res.selected)

    def test_initial_second_vendor_selection_and_older_than_builder_guard(self) -> None:
        p = _prov()
        # Claude run prefers codex first, then agy, then gemini.
        dec = p.choose_second_vendor(
            "claude",
            ("plan_reviewer", "verifier"),
            registry=self.registry,
            which=self._which,
        )
        assert dec is not None
        self.assertEqual("codex", dec.provider)
        self.assertEqual({"plan_reviewer": "gpt-6.2-astra", "verifier": "gpt-6.2-sol"}, dec.roles)

        # Gemini with older_than_builder leaves final reviews (plan_reviewer, completion, verifier) on own tool,
        # moving only tester.
        self.installed = {"claude", "gemini"}
        gemini_policy = _StubPolicyBackend(
            name="gemini",
            default_models=dict(p.APPROVED_BACKEND_SPECS["gemini"].default_models),
            older_models={"gemini-2.5-pro"},
        )
        self.registry.register(gemini_policy, replace=True)
        dec2 = p.choose_second_vendor(
            "claude",
            ("plan_reviewer", "tester", "completion"),
            registry=self.registry,
            which=self._which,
        )
        assert dec2 is not None
        self.assertEqual("gemini", dec2.provider)
        self.assertEqual({"tester": "gemini-2.5-pro"}, dec2.roles)
        self.assertEqual(("plan_reviewer", "completion"), dec2.own)

    def test_side_by_side_parity_against_legacy_quota_fallback(self) -> None:
        """Direct parity proof: clean-core choose_quota_failover matches legacy tools/autocode_quota_fallback."""
        p = _prov()

        class _LegacyFacade(SimpleNamespace):
            CONFIGURED = True

            def login_check(self, workspace):
                if self.refuse:
                    raise RuntimeError(f"{self.name} not signed in")
                return {}

            def check_models(self, routes, workspace):
                return None

            def check_subscription_routes(self, routes, workspace):
                return None

            def local_settings(self, workspace):
                return {
                    "engine": self.name,
                    "identity_version": 1,
                    "executable": f"/usr/bin/{self.name}",
                    "config_sha256": "a" * 64,
                }

        def run_pair(
            *,
            run_tool: str,
            roles_spec: dict[str, tuple[str, str]],
            role: str,
            installed: set[str],
            refused: set[str],
            opencode_subs: Sequence[tuple[str, str, str]] = (),
        ) -> tuple[tuple[str, str] | None, tuple[str, str] | None]:
            # Clean-core side
            reg = p.BackendRegistry()
            for name in p.APPROVED_BACKENDS:
                reg.register(
                    _StubBackend(
                        name=name,
                        default_models=dict(p.APPROVED_BACKEND_SPECS[name].default_models),
                        configured=(name != "opencode"),
                        signed_in=(name not in refused),
                    )
                )
            clean_roles = {r: p.RouteSpec(backend=b, model=m) for r, (b, m) in roles_spec.items()}

            def clean_discover(backend, _ws=None):
                if backend.name != "opencode":
                    return []
                return [p.SubscriptionCandidate("opencode", m, acct, bill) for m, acct, bill in opencode_subs]

            clean_res = p.choose_quota_failover(
                run_backend=run_tool,
                roles=clean_roles,
                role=role,
                registry=reg,
                which=lambda exe: f"/usr/bin/{exe}" if exe in installed else None,
                discover=clean_discover if opencode_subs else None,
            )
            clean_pair = (clean_res.selected.backend, clean_res.selected.model) if clean_res.selected else None

            # Legacy side
            legacy_tools = {
                name: _LegacyFacade(
                    name=name,
                    DEFAULT_MODELS=dict(p.APPROVED_BACKEND_SPECS[name].default_models),
                    refuse=(name in refused),
                    CONFIGURED=(name != "opencode"),
                )
                for name in p.APPROVED_BACKENDS
            }
            legacy_state = {
                "settings": {
                    "engine": "opencode",
                    "provider": run_tool,
                    "roles": {r: {"engine": "opencode", "provider": b, "model": m} for r, (b, m) in roles_spec.items()},
                },
                "user_events": [],
            }

            def legacy_discover(facade, _ws=None):
                if getattr(facade, "name", "") != "opencode":
                    return {"tool": getattr(facade, "name", ""), "candidates": []}
                return {
                    "tool": "opencode",
                    "candidates": [
                        {"model": m, "tool": "opencode", "account": acct, "billing": bill}
                        for m, acct, bill in opencode_subs
                    ],
                }

            legacy_res = legacy_fallback.choose(
                SimpleNamespace(opencode=legacy_tools[run_tool]),
                legacy_state,
                None,
                role,
                legacy_quota_route.QUOTA_STATUS,
                valid=lambda _m, *_a: True,
                which=lambda exe: f"/usr/bin/{exe}" if exe in installed else None,
                resolve=lambda name: legacy_tools[name],
                discover=legacy_discover if opencode_subs else None,
            )
            legacy_pair = (legacy_res["tool"], legacy_res["model"]) if legacy_res else None
            return clean_pair, legacy_pair

        cases = [
            (
                "agy_codex_exhausted_claude_available",
                dict(
                    run_tool="agy",
                    roles_spec={"planner": ("agy", "gemini-4-carbon"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"claude", "codex", "agy", "gemini"},
                    refused=set(),
                ),
                ("claude", "claude-fable-5-2"),
            ),
            (
                "agy_codex_exhausted_claude_down_stops_none",
                dict(
                    run_tool="agy",
                    roles_spec={"planner": ("agy", "gemini-4-carbon"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"claude", "codex", "agy", "gemini"},
                    refused={"claude"},
                ),
                None,
            ),
            (
                "claude_codex_exhausted_moves_to_agy",
                dict(
                    run_tool="claude",
                    roles_spec={"planner": ("claude", "claude-opus-5-5"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"claude", "codex", "agy", "gemini"},
                    refused=set(),
                ),
                ("agy", "gemini-4-neon"),
            ),
            (
                "claude_codex_agy_down_moves_to_gemini",
                dict(
                    run_tool="claude",
                    roles_spec={"planner": ("claude", "claude-opus-5-5"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"claude", "codex", "gemini"},
                    refused=set(),
                ),
                ("gemini", "gemini-2.5-pro"),
            ),
            (
                "claude_codex_agy_gemini_all_down_stops_none",
                dict(
                    run_tool="claude",
                    roles_spec={"planner": ("claude", "claude-opus-5-5"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"claude", "codex", "gemini"},
                    refused={"gemini"},
                ),
                None,
            ),
            (
                "cross_tool_override_run_claude_planner_agy_moves_to_claude",
                dict(
                    run_tool="claude",
                    roles_spec={"planner": ("agy", "gemini-4-carbon"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"claude", "codex", "agy", "gemini"},
                    refused=set(),
                ),
                ("claude", "claude-fable-5-2"),
            ),
            (
                "opencode_subscription_skips_google_picks_glm",
                dict(
                    run_tool="agy",
                    roles_spec={"planner": ("agy", "gemini-4-carbon"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"codex", "agy", "gemini", "opencode"},
                    refused={"claude"},
                    opencode_subs=[
                        ("google/gemini-3.5-pro", "Google", "subscription"),
                        ("zai-coding-plan/glm-5.3", "Z.AI Coding Plan", "subscription"),
                    ],
                ),
                ("opencode", "zai-coding-plan/glm-5.3"),
            ),
            (
                "opencode_subscription_only_same_vendor_or_openai_stops_none",
                dict(
                    run_tool="agy",
                    roles_spec={"planner": ("agy", "gemini-4-carbon"), "plan_reviewer": ("codex", "gpt-6.2-astra")},
                    role="plan_reviewer",
                    installed={"codex", "agy", "gemini", "opencode"},
                    refused={"claude"},
                    opencode_subs=[
                        ("google/gemini-3.5-pro", "Google", "subscription"),
                        ("openai/gpt-6-sol", "OpenAI", "subscription"),
                    ],
                ),
                None,
            ),
        ]

        for label, params, expected in cases:
            with self.subTest(case=label):
                clean_pair, legacy_pair = run_pair(**params)
                self.assertEqual(expected, clean_pair, f"clean-core mismatch for {label}")
                self.assertEqual(legacy_pair, clean_pair, f"clean-core vs legacy parity mismatch for {label}")

    def test_live_caught_default_subscription_failover_media_filter_json_401_429_and_schema_stdin(self) -> None:
        """Live-caught production failover fixes: default discover_subscriptions, media filter, JSON 401/429, schema stdin."""
        p = _prov()
        # 1. JSON statusCode 401 / 429 and Chinese auth failure message recognized cleanly.
        self.assertTrue(p.is_auth_failure('{"data":{"message":"身份验证失败。","statusCode":401},"name":"APIError"}'))
        self.assertTrue(p.is_auth_failure('{"status_code": 401}'))
        self.assertTrue(p.is_quota_failure('{"data":{"statusCode":429},"name":"APIError"}'))

        # 2. Non-coding media models excluded while coding models allowed.
        for media in (
            "alibaba-token-plan/happyhorse-1.1-i2v",
            "alibaba-token-plan/wan2.7-image",
            "alibaba-token-plan/qwen-image-2.0-pro",
        ):
            self.assertTrue(p.is_non_coding_media_model(media), media)
        for coding in (
            "zai-coding-plan/glm-5.4",
            "alibaba-token-plan/qwen4-max",
            "alibaba-token-plan/deepseek-v4-pro",
            "xiaomi-token-plan-sgp/mimo-v2.6-pro",
        ):
            self.assertFalse(p.is_non_coding_media_model(coding), coding)

        # 3. choose_quota_failover(discover=None) invokes backend.discover_subscriptions() automatically,
        # filters out media models, and ranks flagship non-flash coding models (glm-5.4) ahead of -flash.
        class GatewayWithDiscover:
            name = "kilocode"
            label = "Kilo"
            configured = True
            default_models: dict[str, str] = {"verifier": "openai/gpt-5.6-sol"}

            def login_check(self, workspace: Path | None = None) -> object:
                return p.LoginStatus(signed_in=True, account="Kilo")

            def check_route(self, role: str, route: object, workspace: Path | None = None) -> None:
                return None

            def local_settings(self, workspace: Path | None = None) -> object:
                return p.TransportIdentity(provider="kilocode", executable="/usr/bin/kilo")

            def discover_subscriptions(self, workspace: Path | None = None) -> list[object]:
                return [
                    p.SubscriptionCandidate(
                        "kilocode", "alibaba-token-plan/happyhorse-1.1-i2v", "Alibaba", "subscription"
                    ),
                    p.SubscriptionCandidate(
                        "kilocode", "xiaomi-token-plan-sgp/mimo-v2.6-flash", "Xiaomi", "subscription"
                    ),
                    p.SubscriptionCandidate("kilocode", "zai-coding-plan/glm-5.3", "Z.AI", "subscription"),
                    p.SubscriptionCandidate("kilocode", "zai-coding-plan/glm-5.4", "Z.AI", "subscription"),
                ]

        reg = p.BackendRegistry()
        reg.register(GatewayWithDiscover())
        roles = {
            "architect": p.RouteSpec("agy", "gemini-4-carbon", "medium"),
            "builder": p.RouteSpec("agy", "gemini-4-carbon", "medium"),
            "verifier": p.RouteSpec("codex", "gpt-6.2-sol", "medium"),
        }
        dec = p.choose_quota_failover(
            run_backend="agy",
            roles=roles,
            role="verifier",
            registry=reg,
            which=lambda exe: f"/usr/bin/{exe}" if exe == "kilo" else None,
        )
        self.assertFalse(dec.exhausted)
        assert dec.selected is not None
        self.assertEqual(("kilocode", "zai-coding-plan/glm-5.4"), (dec.selected.backend, dec.selected.model))

        # 4. Gateway/Gemini backends embed JSON schema into stdin prompt when schema_path is supplied.
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "schema.json"
            sp.write_text('{"type":"object","required":["approved"]}\n', encoding="utf-8")
            req = p.RunRequest(
                role="verifier",
                route=p.RouteSpec("kilocode", "zai-coding-plan/glm-5.4"),
                workspace=Path(td),
                prompt="Check diff.",
                schema_path=sp,
                readonly=True,
            )
            for cls in (p.OpenCodeBackend, p.KiloBackend, p.GeminiBackend):
                stdin_text = cls().format_stdin(req)
                self.assertIn("REQUIRED JSON OUTPUT SCHEMA", stdin_text)
                self.assertIn('"approved"', stdin_text)

    def test_versioned_http_401_and_429_classification(self) -> None:
        """Regression test for PR #4611 Bug #5: HTTP/2 and HTTP/1.1 401/429 status lines must classify cleanly."""
        p = _prov()
        for auth_msg in ("HTTP/2 401", "HTTP/1.1 401", "HTTP/1.0 401", "HTTP 401", "HTTP/401"):
            self.assertTrue(p.is_auth_failure(auth_msg), auth_msg)
        for quota_msg in ("HTTP/2 429", "HTTP/1.1 429", "HTTP/1.0 429", "HTTP 429", "HTTP/429"):
            self.assertTrue(p.is_quota_failure(quota_msg), quota_msg)
        for benign in ("HTTP/2 200", "HTTP/1.1 200 OK", "HTTP/2401", "HTTP/2429"):
            self.assertFalse(p.is_auth_failure(benign), benign)
            self.assertFalse(p.is_quota_failure(benign), benign)

    def test_openai_gateway_family_unavailable_error_and_stage_env(self) -> None:
        """Regression tests for PR #4611 Run #2 P1-1, P1-5, and P2-3."""
        p = _prov()
        # P1-1: OpenAI variants across gateways classify as "openai", while custom/gpt-6-sol stays distinct!
        for oa_model in (
            "openai/chatgpt-4o-latest",
            "openai/codex-mini",
            "kilo/openai/chatgpt-4o-latest",
            "kilo-pass/gpt-6.2-sol",
            "kilo-pass/o3-mini",
            "cursor-acp/chatgpt-4o",
            "github-copilot/codex-mini",
        ):
            self.assertEqual("openai", p.model_family(oa_model), oa_model)
            self.assertIsNotNone(p.independence_clash("gpt-6.1-terra", oa_model), oa_model)
        self.assertEqual("custom/gpt-6-sol", p.model_family("custom/gpt-6-sol"))

        # P1-5: missing CLI raises BackendUnavailableError (subclass of RuntimeError) & matches is_auth_failure!
        missing = p.CodexBackend(env={"PATH": ""}, executable_override="/nonexistent/codex-missing")
        with self.assertRaises(p.BackendUnavailableError):
            missing.resolve_executable()
        self.assertTrue(p.is_auth_failure("Codex CLI (codex) is not installed on PATH"))
        self.assertTrue(p.is_auth_failure("Gemini CLI has no saved oauth_creds.json Google sign-in"))

        # P2-3: _execution_env exports AUTOCODE_STAGE=<role> for recursion guard.
        req = p.RunRequest(
            role="verifier",
            route=p.RouteSpec("codex", "gpt-6.2-sol", "high"),
            workspace=Path("."),
            prompt="Check.",
            readonly=True,
        )
        exec_env = p.CodexBackend(env={})._execution_env(req)
        self.assertEqual("verifier", exec_env.get("AUTOCODE_STAGE"))

    def test_agy_and_opencode_check_route_raise_backend_unavailable_error(self) -> None:
        """Regression test for PR #4611 Run #3 P1-9: preflight check_route failures trigger failover cleanly."""
        p = _prov()

        class _SignedOutAgy(p.AgyBackend):
            def available_models(self, workspace: Path | None = None) -> dict[str, tuple[str, ...]]:
                del workspace
                return {}

        with self.assertRaises(p.BackendUnavailableError):
            _SignedOutAgy(env={}).check_route("verifier", p.RouteSpec("agy", "gemini-4-carbon", "medium"))

        class _PartialAgy(p.AgyBackend):
            def available_models(self, workspace: Path | None = None) -> dict[str, tuple[str, ...]]:
                del workspace
                return {"gemini-4-other": ("medium",)}

        with self.assertRaises(p.BackendUnavailableError):
            _PartialAgy(env={}).check_route("verifier", p.RouteSpec("agy", "gemini-4-carbon", "medium"))

        class _DisconnectedOpenCode(p.OpenCodeBackend):
            def available_models(self, workspace: Path | None = None) -> set[str]:
                del workspace
                return {"zai-coding-plan/glm-5.3", "custom-vendor/model-x"}

            def auth_logins(self, workspace: Path | None = None) -> list[tuple[str, str]]:
                del workspace
                return []

        oc = _DisconnectedOpenCode(env={})
        with self.assertRaises(p.BackendUnavailableError):
            oc.check_route("verifier", p.RouteSpec("opencode", "missing/model"))
        with self.assertRaises(p.BackendUnavailableError):
            oc.check_route("verifier", p.RouteSpec("opencode", "zai-coding-plan/glm-5.3"))
        with self.assertRaises(p.BackendUnavailableError):
            oc.check_route("verifier", p.RouteSpec("opencode", "custom-vendor/model-x"))

        # Run #4 P1-C: Sibling adapters (Kilo, Codex, Claude, Gemini, & gateway probes) also raise BackendUnavailableError!
        def _timed_out_receipt(exe: str) -> Any:
            return p.ProcessReceipt(
                command=(exe,),
                cwd=".",
                pid=1,
                pgid=1,
                exit_code=1,
                stdout="",
                stderr="err",
                timed_out=True,
                cancelled=False,
                duration_seconds=0.1,
            )

        class _FailingProbesOpenCode(p.OpenCodeBackend):
            def _run_probe(self, args: Any, *, workspace: Path | None = None, timeout: float | None = None) -> Any:
                del args, workspace, timeout
                return _timed_out_receipt("opencode")

        with self.assertRaises(p.BackendUnavailableError):
            _FailingProbesOpenCode(env={}).auth_logins()
        with self.assertRaises(p.BackendUnavailableError):
            _FailingProbesOpenCode(env={}).available_models()

        class _FailingProbesKilo(p.KiloBackend):
            def _run_probe(self, args: Any, *, workspace: Path | None = None, timeout: float | None = None) -> Any:
                del args, workspace, timeout
                return _timed_out_receipt("kilo")

        with self.assertRaises(p.BackendUnavailableError):
            _FailingProbesKilo(env={}).available_models()
        with self.assertRaises(p.BackendUnavailableError):
            _FailingProbesKilo(env={})._auth_summary()

        class _UnlistedKilo(p.KiloBackend):
            def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
                del workspace
                return ("zai-coding-plan/glm-5.3",)

        with self.assertRaises(p.BackendUnavailableError):
            _UnlistedKilo(env={}).check_route("verifier", p.RouteSpec("kilocode", "missing/model"))

        class _UnlistedCodex(p.CodexBackend):
            def login_check(self, workspace: Path | None = None) -> Any:
                del workspace
                return p.LoginStatus(signed_in=True, account="ChatGPT", billing="subscription", models=("gpt-6.2-sol",))

            def _run_probe(self, args: Any, *, workspace: Path | None = None, timeout: float | None = None) -> Any:
                del args, workspace, timeout
                return _timed_out_receipt("codex")

        with self.assertRaises(p.BackendUnavailableError):
            _UnlistedCodex(env={}).check_route("verifier", p.RouteSpec("codex", "missing-codex-model"))
        with self.assertRaises(p.BackendUnavailableError):
            _UnlistedCodex(env={}).available_models()

        class _UnlistedClaude(p.ClaudeBackend):
            def login_check(self, workspace: Path | None = None) -> Any:
                del workspace
                return p.LoginStatus(
                    signed_in=True, account="Claude", billing="subscription", models=("claude-sonnet-5-5",)
                )

        with self.assertRaises(p.BackendUnavailableError):
            _UnlistedClaude(env={}).check_route("verifier", p.RouteSpec("claude", "missing-claude-model"))

        class _UnlistedGemini(p.GeminiBackend):
            def login_check(self, workspace: Path | None = None) -> Any:
                del workspace
                return p.LoginStatus(
                    signed_in=True, account="Gemini", billing="subscription", models=("gemini-2.5-pro",)
                )

        with self.assertRaises(p.BackendUnavailableError):
            _UnlistedGemini(env={}).check_route("verifier", p.RouteSpec("gemini", "missing-gemini-model"))

        # Run #5 R5-P1-5, R5-P1-6, and P2 sandbox version:
        # 1. Directory path passed as executable_override MUST raise BackendUnavailableError (not PermissionError)!
        with tempfile.TemporaryDirectory() as td_dir:
            with self.assertRaises(p.BackendUnavailableError):
                p.CodexBackend(env={}, executable_override=td_dir).resolve_executable()
        # 2. OSError inside run_managed_command during _run_probe MUST translate to BackendUnavailableError!
        with (
            tempfile.TemporaryDirectory() as td_probe,
            mock.patch("autocode.providers.adapters.run_managed_command", side_effect=PermissionError("EACCES")),
        ):
            fake_exe = Path(td_probe) / "fake_bin"
            fake_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_exe.chmod(0o755)
            with self.assertRaises(p.BackendUnavailableError):
                p.CodexBackend(env={}, executable_override=str(fake_exe)).probe_version()

        # 3. CodexBackend empty model catalog fails login_check (signed_in=False) and check_route (BackendUnavailableError)!
        class _EmptyCodex(p.CodexBackend):
            def probe_version(self, workspace: Path | None = None) -> str:
                del workspace
                return "codex-cli 0.180.0"

            def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
                del workspace
                return ()

            def _run_probe(self, args: Any, *, workspace: Path | None = None, timeout: float | None = None) -> Any:
                del args, workspace, timeout
                return p.ProcessReceipt(
                    command=("codex", "login", "status"),
                    cwd=".",
                    pid=1,
                    pgid=1,
                    exit_code=0,
                    stdout="Logged in using ChatGPT",
                    stderr="",
                    timed_out=False,
                    cancelled=False,
                    duration_seconds=0.05,
                )

        empty_codex = _EmptyCodex(env={})
        self.assertFalse(empty_codex.login_check().signed_in)
        with self.assertRaises(p.BackendUnavailableError):
            empty_codex.check_route("verifier", p.RouteSpec("codex", "gpt-6.2-sol"))
        # 4. Old/unparseable Codex sandbox version raises BackendUnavailableError!
        with self.assertRaises(p.BackendUnavailableError):
            p.check_codex_sandbox_version("codex-cli 0.120.0")


if __name__ == "__main__":
    unittest.main()
