"""Typed backend protocol, value objects, auth-route contract, and backend registry.

Preserves all 6 owner-approved backends (``claude``, ``codex``, ``opencode``,
``kilocode``, ``gemini``, ``agy``) while explicitly retiring ``direct`` / ``autocode``.
Zero ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from .identity import (
    APPROVED_BACKENDS,
    BACKEND_EXECUTABLES,
    BACKEND_LABELS,
    BILLING_KINDS,
    SINGLE_VENDOR_FAMILIES,
    BackendName,
    BillingKind,
    ProviderError,
    RetiredBackendError,
    UnknownBackendError,
    validate_backend_name,
)

CODEX_ENGINE_ONLY_MESSAGE = "codex is an engine, not a provider config: run with --engine codex and no --provider"
USER_CONFIG_KEYS: tuple[str, ...] = ("default_provider", "plan_review_call_limit")


class BackendUnavailableError(ProviderError):
    """Raised when a backend CLI is missing, unauthenticated, or cannot serve a route."""


class QuotaExhaustedError(ProviderError):
    """Raised when no genuinely different vendor remains available after a quota stop."""

    def __init__(
        self,
        role: str,
        *,
        exhausted_backends: Sequence[str] = (),
        forbidden_vendors: Sequence[str] = (),
        message: str = "",
    ) -> None:
        self.role = role
        self.exhausted_backends = tuple(exhausted_backends)
        self.forbidden_vendors = tuple(forbidden_vendors)
        detail = message or (f"quota exhausted for {role}: no signed-in backend from a different vendor is available")
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class RouteSpec:
    """Concrete execution route for one AutoCode role."""

    backend: str
    model: str
    reasoning_effort: str | None = None
    account: str | None = None
    billing: BillingKind | None = None


@dataclass(frozen=True, slots=True)
class LoginStatus:
    """Non-billable authentication status returned by a backend's ``login_check``."""

    signed_in: bool
    account: str | None = None
    billing: BillingKind | None = None
    models: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True, slots=True)
class TransportIdentity:
    """Pinned local runtime identity recorded for drift detection across resumes."""

    provider: str
    executable: str
    version: str = ""
    config_sha256: str = ""
    identity_version: int = 1


@dataclass(frozen=True, slots=True)
class SubscriptionCandidate:
    """One discovered route offered by a multi-vendor CLI (``opencode`` / ``kilocode``)."""

    backend: str
    model: str
    account: str
    billing: BillingKind
    levels: tuple[str, ...] | None = None
    toolcall: bool = True


@dataclass(frozen=True, slots=True)
class AuthRouteSpec:
    """Declared login route and billing mapping for configured CLI backends (e.g. Codex/Kilo)."""

    models_prefix: str
    name: str
    pattern: str
    expect: tuple[str, ...]
    billing: BillingKind | Mapping[str, BillingKind] | None = None

    def found_modes(self, summary: str) -> list[str]:
        """All login modes matched in the tool's auth status output."""
        return [str(match) for match in re.findall(self.pattern, summary, re.MULTILINE)]

    def connected_mode(self, summary: str) -> str | None:
        """Return the single unambiguous accepted login mode, or ``None``."""
        shown = set(self.found_modes(summary))
        if len(shown) != 1:
            return None
        (mode,) = shown
        return mode if mode in self.expect else None

    def billing_for_mode(self, mode: str | None = None) -> BillingKind | None:
        """Return how this route bills for ``mode``."""
        if isinstance(self.billing, Mapping):
            return self.billing.get(mode or "")
        return self.billing

    def describe_expected(self) -> str:
        """Human-readable accepted mode summary."""
        return " or ".join(repr(mode) for mode in self.expect)

    def validate(self) -> list[str]:
        """Validate ``expect`` and ``billing`` declarations."""
        problems: list[str] = []
        if (
            not self.expect
            or not all(isinstance(mode, str) and mode.strip() for mode in self.expect)
            or len(set(self.expect)) != len(self.expect)
        ):
            problems.append("[auth] route expect must be a non-empty list of unique non-empty strings")
        if isinstance(self.billing, Mapping):
            unknown_modes = set(self.billing) - set(self.expect)
            invalid_kinds = any(val not in BILLING_KINDS for val in self.billing.values())
            if unknown_modes or invalid_kinds:
                problems.append(
                    "[auth] route billing table must map expected modes to 'subscription' or 'pay per token'"
                )
        elif self.billing is not None and self.billing not in BILLING_KINDS:
            problems.append("[auth] route billing must be 'subscription' or 'pay per token' when set")
        return problems


@dataclass(frozen=True, slots=True)
class RunRequest:
    """Typed stage execution request consumed by concrete backend adapters."""

    role: str
    route: RouteSpec
    workspace: Path
    prompt: str
    schema_path: Path | None = None
    report_path: Path | None = None
    readonly: bool = False
    timeout_seconds: float | None = None
    report_repair: bool = False


@dataclass(frozen=True, slots=True)
class RunResult:
    """Normalized execution outcome returned by concrete backend adapters."""

    exit_code: int
    events_path: Path | None = None
    report_path: Path | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None
    quota_exceeded: bool = False
    auth_failed: bool = False
    error_message: str = ""
    final_text: str = ""
    timed_out: bool = False
    missing_report: bool = False
    timed_out_with_edits: bool = False
    reasoning_exhausted: bool = False


@dataclass(frozen=True, slots=True)
class BackendSpec:
    """Static metadata and owner-approved defaults for an approved backend."""

    name: BackendName
    label: str
    executable: str
    configured: bool
    single_vendor_family: str | None
    subscription_gateway: bool
    default_models: Mapping[str, str] = field(default_factory=dict)
    default_efforts: Mapping[str, str] = field(default_factory=dict)
    listed_models: tuple[str, ...] = ()
    effort_levels: tuple[str, ...] = ()


APPROVED_BACKEND_SPECS: dict[BackendName, BackendSpec] = {
    "claude": BackendSpec(
        name="claude",
        label=BACKEND_LABELS["claude"],
        executable=BACKEND_EXECUTABLES["claude"],
        configured=True,
        single_vendor_family=SINGLE_VENDOR_FAMILIES["claude"],
        subscription_gateway=False,
        default_models={
            "requirements": "claude-opus-5-5",
            "planner": "claude-opus-5-5",
            "architect": "claude-opus-5-5",
            "plan_reviewer": "claude-fable-5-2",
            "builder": "claude-sonnet-5-5",
            "tester": "claude-opus-5-5",
            "completion": "claude-opus-5-5",
            "verifier": "claude-opus-5-5",
            "task_planner": "claude-opus-5-5",
        },
        default_efforts={
            "requirements": "medium",
            "planner": "high",
            "architect": "high",
            "plan_reviewer": "high",
            "builder": "medium",
            "tester": "medium",
            "completion": "high",
            "verifier": "high",
            "task_planner": "high",
        },
        listed_models=(
            "claude-haiku-4-5-20251001",
            "claude-sonnet-5-5",
            "claude-opus-5-5",
            "claude-fable-5-2",
        ),
        effort_levels=("low", "medium", "high", "xhigh", "max"),
    ),
    "codex": BackendSpec(
        name="codex",
        label=BACKEND_LABELS["codex"],
        executable=BACKEND_EXECUTABLES["codex"],
        configured=True,
        single_vendor_family=SINGLE_VENDOR_FAMILIES["codex"],
        subscription_gateway=False,
        default_models={
            "requirements": "gpt-6.2-astra",
            "planner": "gpt-6.2-astra",
            "architect": "gpt-6.2-astra",
            "plan_reviewer": "gpt-6.2-astra",
            "builder": "gpt-6.1-terra",
            "tester": "gpt-6.2-sol",
            "completion": "gpt-6.2-sol",
            "verifier": "gpt-6.2-sol",
            "task_planner": "gpt-6.2-sol",
        },
        default_efforts={
            "requirements": "medium",
            "planner": "high",
            "architect": "high",
            "plan_reviewer": "high",
            "builder": "medium",
            "tester": "medium",
            "completion": "high",
            "verifier": "high",
            "task_planner": "high",
        },
        effort_levels=("low", "medium", "high", "xhigh"),
    ),
    "opencode": BackendSpec(
        name="opencode",
        label=BACKEND_LABELS["opencode"],
        executable=BACKEND_EXECUTABLES["opencode"],
        configured=False,
        single_vendor_family=None,
        subscription_gateway=True,
        default_models={
            "requirements": "zai-coding-plan/glm-5.3",
            "planner": "zai-coding-plan/glm-5.3",
            "architect": "zai-coding-plan/glm-5.3",
            "plan_reviewer": "openai/gpt-6-sol",
            "builder": "zai-coding-plan/glm-5.3",
            "tester": "openai/gpt-6-sol",
            "completion": "openai/gpt-6-sol",
            "verifier": "openai/gpt-6-sol",
            "task_planner": "openai/gpt-6-astra",
        },
        default_efforts={
            "requirements": "low",
            "planner": "high",
            "architect": "high",
            "plan_reviewer": "high",
            "builder": "high",
            "tester": "high",
            "completion": "medium",
            "verifier": "medium",
            "task_planner": "high",
        },
    ),
    "kilocode": BackendSpec(
        name="kilocode",
        label=BACKEND_LABELS["kilocode"],
        executable=BACKEND_EXECUTABLES["kilocode"],
        configured=True,
        single_vendor_family=None,
        subscription_gateway=True,
        default_models={
            "requirements": "zhipuai-coding-plan/glm-5.3",
            "planner": "zhipuai-coding-plan/glm-5.3",
            "architect": "zhipuai-coding-plan/glm-5.3",
            "plan_reviewer": "openai/gpt-5.6-sol",
            "builder": "openai/gpt-5.6-terra",
            "tester": "openai/gpt-5.6-sol",
            "completion": "openai/gpt-5.6-sol",
            "verifier": "openai/gpt-5.6-sol",
            "task_planner": "openai/gpt-5.6-sol",
        },
        default_efforts={
            "requirements": "low",
            "planner": "high",
            "architect": "high",
            "plan_reviewer": "high",
            "builder": "medium",
            "tester": "high",
            "completion": "medium",
            "verifier": "medium",
            "task_planner": "high",
        },
    ),
    "gemini": BackendSpec(
        name="gemini",
        label=BACKEND_LABELS["gemini"],
        executable=BACKEND_EXECUTABLES["gemini"],
        configured=True,
        single_vendor_family=SINGLE_VENDOR_FAMILIES["gemini"],
        subscription_gateway=False,
        default_models={
            "requirements": "gemini-3.5-flash",
            "planner": "gemini-3.5-flash",
            "architect": "gemini-3.5-flash",
            "plan_reviewer": "gemini-2.5-pro",
            "builder": "gemini-3.5-flash",
            "tester": "gemini-2.5-pro",
            "completion": "gemini-2.5-pro",
            "verifier": "gemini-2.5-pro",
            "task_planner": "gemini-2.5-pro",
        },
        default_efforts={
            "requirements": "",
            "planner": "",
            "architect": "",
            "plan_reviewer": "",
            "builder": "",
            "tester": "",
            "completion": "",
            "verifier": "",
            "task_planner": "",
        },
        listed_models=("gemini-2.5-pro", "gemini-3.5-flash", "gemini-3.1-flash-lite"),
        effort_levels=(),
    ),
    "agy": BackendSpec(
        name="agy",
        label=BACKEND_LABELS["agy"],
        executable=BACKEND_EXECUTABLES["agy"],
        configured=True,
        single_vendor_family=SINGLE_VENDOR_FAMILIES["agy"],
        subscription_gateway=False,
        default_models={
            "requirements": "gemini-4-hydrogen",
            "planner": "gemini-4-hydrogen",
            "architect": "gemini-4-hydrogen",
            "plan_reviewer": "gemini-4-neon",
            "builder": "gemini-4-hydrogen",
            "tester": "gemini-4-neon",
            "completion": "gemini-4-neon",
            "verifier": "gemini-4-neon",
            "task_planner": "gemini-4-neon",
        },
        default_efforts={
            "requirements": "medium",
            "planner": "medium",
            "architect": "medium",
            "plan_reviewer": "medium",
            "builder": "medium",
            "tester": "medium",
            "completion": "medium",
            "verifier": "medium",
            "task_planner": "medium",
        },
        listed_models=("gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"),
        effort_levels=("low", "medium", "high", "xhigh", "max"),
    ),
}


@runtime_checkable
class ProviderBackend(Protocol):
    """Uniform structural protocol implemented by all 6 concrete backend adapters."""

    @property
    def name(self) -> str: ...

    @property
    def label(self) -> str: ...

    @property
    def executable(self) -> str: ...

    @property
    def configured(self) -> bool: ...

    @property
    def default_models(self) -> Mapping[str, str]: ...

    def login_check(self, workspace: Path | None = None) -> LoginStatus: ...

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None: ...

    def local_settings(self, workspace: Path | None = None) -> TransportIdentity: ...


@runtime_checkable
class RunnableBackend(ProviderBackend, Protocol):
    """Protocol for concrete backends capable of executing a ``RunRequest``."""

    def run(self, request: RunRequest) -> RunResult: ...


@runtime_checkable
class CheckerModelPolicy(Protocol):
    """Optional hook for backends whose account listing selects newer checking models."""

    def checker_models(self, listed: Sequence[str] | None) -> Mapping[str, str]: ...

    def older_than_builder(self, model: str) -> bool: ...


class BackendRegistry:
    """Explicit registry of live backend adapters; never falls back to another backend."""

    def __init__(self, *, allow_custom: bool = False) -> None:
        self._allow_custom = allow_custom
        self._backends: dict[str, ProviderBackend] = {}

    def register(self, backend: ProviderBackend, *, replace: bool = False) -> None:
        """Register ``backend``, refusing retired names and accidental overwrites."""
        name = validate_backend_name(backend.name, allow_custom=self._allow_custom)
        if not replace and name in self._backends:
            raise ValueError(f"backend {name!r} is already registered")
        self._backends[name] = backend

    def get(self, name: str) -> ProviderBackend:
        """Resolve ``name`` without ever substituting another backend."""
        validated = validate_backend_name(name, allow_custom=self._allow_custom)
        if validated not in self._backends:
            raise UnknownBackendError(f"backend {validated!r} is not registered")
        return self._backends[validated]

    def has(self, name: str) -> bool:
        """True if ``name`` is a valid, registered backend."""
        try:
            validated = validate_backend_name(name, allow_custom=self._allow_custom)
        except ValueError:
            return False
        return validated in self._backends

    def names(self) -> tuple[str, ...]:
        """Registered backend names in canonical order."""
        ordered = [name for name in APPROVED_BACKENDS if name in self._backends]
        extras = sorted(name for name in self._backends if name not in APPROVED_BACKENDS)
        return tuple([*ordered, *extras])

    @staticmethod
    def spec(name: str) -> BackendSpec:
        """Return the static owner-approved specification for one of the 6 approved backends."""
        validated = validate_backend_name(name, allow_custom=False)
        for approved in APPROVED_BACKENDS:
            if approved == validated:
                return APPROVED_BACKEND_SPECS[approved]
        raise UnknownBackendError(f"unknown backend {name!r}")


def user_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Path to ``$XDG_CONFIG_HOME/autocode/config.toml`` (default ``~/.config/autocode/config.toml``)."""
    source_env = os.environ if env is None else env
    root = Path(source_env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))
    return root / "autocode" / "config.toml"


def default_backend_choice(
    *,
    env: Mapping[str, str] | None = None,
    config_path: Path | None = None,
    allow_custom: bool = False,
) -> tuple[str, str]:
    """Resolve the default backend for a new run and its provenance.

    Precedence: ``AUTOCODE_PROVIDER`` env var > ``default_provider`` in user ``config.toml`` >
    built-in ``"opencode"``. Always fails closed on retired backends (``direct``/``autocode``)
    or malformed TOML.
    """
    source_env = os.environ if env is None else env
    selected = source_env.get("AUTOCODE_PROVIDER")
    source = "AUTOCODE_PROVIDER"
    if not selected:
        path = config_path if config_path is not None else user_config_path(source_env)
        if not path.is_file():
            return "opencode", "built-in default"
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
            raise ValueError(f"{path} is not valid TOML: {error}") from error
        selected_val = raw.get("default_provider")
        source = f"default_provider in {path}"
        if selected_val is None:
            return "opencode", "built-in default"
        if not isinstance(selected_val, str):
            raise ValueError(f"{source} must be a provider name string")
        selected = selected_val
    try:
        validated = validate_backend_name(selected, allow_custom=allow_custom)
    except RetiredBackendError:
        raise
    except ValueError as error:
        raise ValueError(f"{source}: {error}") from error
    return validated, source


def select_backend(
    requested: str | None,
    saved_provider: str | None = None,
    *,
    default: str | None = None,
    env: Mapping[str, str] | None = None,
    config_path: Path | None = None,
    allow_custom: bool = False,
    forbid_codex_as_provider: bool = True,
) -> str:
    """Choose a run's backend once and preserve it across resume boundaries."""
    if saved_provider is not None and not isinstance(saved_provider, str):
        raise ValueError("saved provider selection is malformed")
    if saved_provider is not None and requested is not None and requested != saved_provider:
        raise ValueError("cannot change provider while resuming a run; start a new run instead")
    if requested is not None:
        chosen = validate_backend_name(requested, allow_custom=allow_custom)
    elif saved_provider is not None:
        chosen = validate_backend_name(saved_provider, allow_custom=allow_custom)
    elif default is not None:
        chosen = validate_backend_name(default, allow_custom=allow_custom)
    else:
        chosen, _source = default_backend_choice(
            env=env,
            config_path=config_path,
            allow_custom=allow_custom,
        )
    if forbid_codex_as_provider and chosen == "codex":
        raise ValueError(CODEX_ENGINE_ONLY_MESSAGE)
    return chosen
