"""Cycle-free backend, model, vendor-family, billing, and verifier-independence rules.

Pure domain logic over strings and mappings: zero I/O, zero subprocesses, and zero
imports from legacy ``tools/``. Shared by backend protocols, saved stage choices,
and strict cross-vendor quota failover.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

BackendName = Literal["claude", "codex", "opencode", "kilocode", "gemini", "agy"]
BillingKind = Literal["subscription", "pay per token"]


class ProviderError(RuntimeError):
    """Base runtime error for provider resolution, availability, or execution failures."""


class RetiredBackendError(ValueError):
    """Raised when a caller requests a retired legacy backend such as ``direct`` or ``autocode``."""


class UnknownBackendError(ValueError):
    """Raised when a backend name is unknown or not registered."""


# All 6 owner-approved backends preserved in clean-core AutoCode.
APPROVED_BACKENDS: tuple[BackendName, ...] = (
    "claude",
    "codex",
    "opencode",
    "kilocode",
    "gemini",
    "agy",
)

# Retired legacy provider surfaces never ported to src/autocode/.
RETIRED_BACKENDS: frozenset[str] = frozenset({"autocode", "direct"})

BACKEND_LABELS: dict[str, str] = {
    "claude": "Claude Code",
    "codex": "Codex",
    "opencode": "OpenCode",
    "kilocode": "Kilo",
    "gemini": "Gemini CLI",
    "agy": "Antigravity CLI",
}

BACKEND_EXECUTABLES: dict[str, str] = {
    "claude": "claude",
    "codex": "codex",
    "opencode": "opencode",
    "kilocode": "kilo",
    "gemini": "gemini",
    "agy": "agy",
}

# Default families for built-in backends. Resolve a concrete route through vendor_for_route.
# Multi-vendor gateways (opencode, kilocode) are intentionally excluded because
# their vendor depends on the concrete model route.
SINGLE_VENDOR_FAMILIES: dict[str, str] = {
    "claude": "claude",
    "codex": "openai",
    "agy": "gemini",
    "gemini": "gemini",
}

SUBSCRIPTION_GATEWAYS: tuple[tuple[BackendName, str], ...] = (
    ("opencode", "opencode"),
    ("kilocode", "kilo"),
)

VENDOR_FAMILIES: tuple[str, ...] = ("claude", "openai", "gemini")
BILLING_KINDS: tuple[BillingKind, ...] = ("subscription", "pay per token")

_BACKEND_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,62}$")
_MODEL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+/-]{0,199}$")
_OPENAI_REASONING_RE = re.compile(r"^o\d+(?:$|-)")
_OPENAI_PREFIX_REASONING_RE = re.compile(r"^(?:openai/)?o\d+(?:$|-)")
_OPENAI_GATEWAY_PREFIXES: frozenset[str] = frozenset(
    {
        "openai",
        "cursor-acp",
        "github-copilot",
        "kilo",
        "kilo-pass",
        "opencode",
        "openrouter",
    }
)
_CLAUDE_MINOR_HYPHEN_RE = re.compile(r"(?<=\d)-(?=\d{1,2}(?:-|$))")
_BEDROCK_VENDOR_RE = re.compile(r"^[a-z]+\.(?=[a-z])")
_ROUTER_RE = re.compile(r"^(?:auto|gemini-pro-orchestrator)(?:$|-)")
_NON_CODING_MEDIA_RE = re.compile(
    r"(?:^|[-_/.])(?:i2v|t2v|r2v|v2v|image|tts|asr|whisper|embedding|embed|rerank|dall-e|imagen|veo|sora|wan\d|happyhorse)(?:$|[-_/.])",
    re.IGNORECASE,
)

# Model lines whose name identifies the lab that trained them. Models of one family
# share training and judging biases, so one never checks another's work across vendors.
FAMILY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("glm", re.compile(r"^glm[-.\d]")),
    ("mimo", re.compile(r"^mimo[-.\d]")),
    ("claude", re.compile(r"^claude[-.\d]")),
    ("gemini", re.compile(r"^(?:gemini|gemma)[-.\d]")),
    ("kimi", re.compile(r"^(?:kimi|moonshot)[-.\d]")),
    ("grok", re.compile(r"^grok[-.\d]")),
    ("qwen", re.compile(r"^(?:qwen|qwq)[-.\d]")),
    ("deepseek", re.compile(r"^deepseek[-.\d]")),
    ("llama", re.compile(r"^llama[-.\d:]")),
    ("mistral", re.compile(r"^(?:mistral|mixtral|codestral|devstral|magistral|ministral|pixtral)[-.\d]")),
    ("minimax", re.compile(r"^minimax[-.\d]")),
)
FAMILIES: tuple[str, ...] = ("openai", *(name for name, _pattern in FAMILY_PATTERNS))

# Static provider-prefix billing classification (matching legacy autocode_role_route.PLANS).
# OpenAI depends on how the tool signs in (oauth -> subscription, api -> pay per token).
PLANS: dict[str, tuple[str, BillingKind]] = {
    "zai-coding-plan": ("Z.AI Coding Plan", "subscription"),
    "zhipuai-coding-plan": ("Zhipu AI Coding Plan", "subscription"),
    "xiaomi-token-plan-sgp": ("Xiaomi Token Plan (Singapore)", "subscription"),
    "mimo-token-plan": ("Xiaomi Token Plan", "subscription"),
    "alibaba-token-plan": ("Alibaba Token Plan", "subscription"),
    "cursor-acp": ("Cursor", "subscription"),
    "github-copilot": ("GitHub Copilot", "subscription"),
    "anthropic": ("Anthropic API", "pay per token"),
    "zai": ("Z.AI API", "pay per token"),
    "opencode": ("OpenCode Zen", "pay per token"),
    "kilo": ("Kilo Gateway", "pay per token"),
}

# Clean-core 4-role model plus v1 saved-stage names and retired code-name aliases.
V2_ROLES: tuple[str, ...] = ("architect", "plan_reviewer", "builder", "verifier")
V1_STAGES: tuple[str, ...] = (
    "requirements",
    "planner",
    "plan_reviewer",
    "builder",
    "tester",
    "completion",
    "task_planner",
)
ALL_KNOWN_ROLES: tuple[str, ...] = (
    *V1_STAGES,
    *(role for role in V2_ROLES if role not in V1_STAGES),
)
LEGACY_ROLE_ALIASES: dict[str, str] = {
    "glm": "planner",
    "astra": "task_planner",
    "terra": "builder",
    "sol": "tester",
}

# Default-model fallback lookup when a backend's table uses v1 or subset keys.
DEFAULT_MODEL_FALLBACKS: dict[str, tuple[str, ...]] = {
    "architect": ("planner", "requirements"),
    "verifier": ("completion", "tester"),
    "resolver": ("task_planner",),
    "stuck_investigator": ("task_planner",),
    "acceptance_tester": ("tester",),
}

# Checking roles that must remain vendor-independent of their paired producers.
CHECKER_ROLES: frozenset[str] = frozenset({"plan_reviewer", "tester", "completion", "verifier", "acceptance_tester"})
FINAL_REVIEW_ROLES: frozenset[str] = frozenset({"plan_reviewer", "completion", "verifier"})

# (producer, verifier, human_label) pairs covering both v1 and clean-core v2 roles.
PRODUCER_VERIFIER_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("planner", "plan_reviewer", "Planner/Plan Reviewer"),
    ("architect", "plan_reviewer", "Architect/Plan Reviewer"),
    ("builder", "tester", "Builder/Tester"),
    ("builder", "completion", "Builder/Completion Reviewer"),
    ("builder", "verifier", "Builder/Verifier"),
    ("builder", "acceptance_tester", "Builder/Acceptance Tester"),
)


def valid_backend_syntax(name: object) -> bool:
    """True if ``name`` is a syntactically valid lowercase backend identifier."""
    return isinstance(name, str) and bool(_BACKEND_NAME_RE.fullmatch(name))


def valid_model_name(model: object) -> bool:
    """True if ``model`` is a safe, non-empty model identifier."""
    return isinstance(model, str) and bool(_MODEL_NAME_RE.fullmatch(model))


def validate_backend_name(name: object, *, allow_custom: bool = False) -> str:
    """Validate a backend name, rejecting retired backends (``direct``, ``autocode``) fail-closed."""
    if not isinstance(name, str) or not _BACKEND_NAME_RE.fullmatch(name):
        raise ValueError("provider names use lowercase letters, digits, and underscores")
    if name in RETIRED_BACKENDS:
        raise RetiredBackendError(
            f"backend {name!r} is retired in clean-core AutoCode; use one of: {', '.join(APPROVED_BACKENDS)}"
        )
    if not allow_custom and name not in APPROVED_BACKENDS:
        raise UnknownBackendError(f"unknown backend {name!r}; approved backends are: {', '.join(APPROVED_BACKENDS)}")
    return name


def backend_label(backend: str) -> str:
    """Human-facing backend display label."""
    return BACKEND_LABELS.get(backend, backend)


def backend_executable(backend: str) -> str:
    """CLI executable name for ``backend``."""
    return BACKEND_EXECUTABLES.get(backend, backend)


def canonical_role(role: str) -> str:
    """Normalize retired v1 role code names while preserving v1 and v2 role names."""
    return LEGACY_ROLE_ALIASES.get(role, role)


def lookup_default_model(role: str, defaults: Mapping[str, str]) -> str | None:
    """Resolve the default model for ``role`` from ``defaults``, honoring v2->v1 fallbacks."""
    canon = canonical_role(role)
    if canon in defaults and defaults[canon]:
        return defaults[canon]
    for fallback in DEFAULT_MODEL_FALLBACKS.get(canon, ()):
        if fallback in defaults and defaults[fallback]:
            return defaults[fallback]
    return None


def is_checker_role(role: str) -> bool:
    """True if ``role`` is an independent checking/review stage."""
    return canonical_role(role) in CHECKER_ROLES


def paired_producers(role: str) -> tuple[str, ...]:
    """Producer roles whose work ``role`` independently verifies."""
    target = canonical_role(role)
    return tuple(producer for producer, verifier, _label in PRODUCER_VERIFIER_PAIRS if verifier == target)


def verifiers_for(producer: str) -> tuple[str, ...]:
    """Checking roles paired with ``producer``."""
    target = canonical_role(producer)
    return tuple(verifier for prod, verifier, _label in PRODUCER_VERIFIER_PAIRS if prod == target)


def model_identity(model: object) -> str:
    """Canonical model+vendor identity with gateway wrappers and native spellings normalized.

    One model reached through two gateways resolves to one identity (for example,
    ``kilo/anthropic/claude-opus-5.5`` and ``claude-opus-5-5`` both normalize to
    ``claude-opus-5.5``), while another vendor's custom prefix (``custom/gpt-6-sol``)
    stays distinct from OpenAI's ``gpt-6-sol``.
    """
    if not isinstance(model, str) or not model:
        return ""
    parts = model.split("/")
    if len(parts) > 2:
        parts = parts[-2:]
    name = "/".join(parts).strip().lower()
    for gateway in ("cursor-acp/", "github-copilot/"):
        if name.startswith(gateway):
            rest = name.removeprefix(gateway)
            if rest.startswith(("gpt-", "claude-", "gemini-", "gemma-")) or _OPENAI_REASONING_RE.match(rest):
                name = rest
            break
    if name.startswith("openai/gpt-"):
        name = name.removeprefix("openai/")
    if name.startswith("anthropic/claude-"):
        name = name.removeprefix("anthropic/")
    elif name.startswith(("google/gemini-", "google/gemma-")):
        name = name.removeprefix("google/")
    if name.startswith("claude-"):
        name = _CLAUDE_MINOR_HYPHEN_RE.sub(".", name)
    return name


def model_family(model: object) -> str:
    """Canonical lab family (``FAMILIES``) for ``model``; unrecognized IDs stay distinct."""
    if not isinstance(model, str) or not model:
        return ""
    lowered = model.strip().lower()
    ident = model_identity(model)
    leaf = ident.rsplit("/", 1)[-1]
    if lowered.startswith("zai-coding-plan/"):
        return "glm"
    if lowered.startswith("xiaomi-token-plan-sgp/"):
        return "mimo"
    for candidate in (leaf, _BEDROCK_VENDOR_RE.sub("", leaf)):
        for label, pattern in FAMILY_PATTERNS:
            if pattern.match(candidate):
                return label
    if ident.startswith(("gpt-", "chatgpt-", "codex-")) or _OPENAI_PREFIX_REASONING_RE.match(ident):
        return "openai"
    if ident.startswith("openai/"):
        return "openai"
    if "/" in ident:
        prefix, rest = ident.split("/", 1)
        if prefix in _OPENAI_GATEWAY_PREFIXES and (
            rest.startswith(("gpt-", "chatgpt-", "codex-")) or _OPENAI_REASONING_RE.match(rest)
        ):
            return "openai"
    return model


def is_router_model(model: object) -> bool:
    """True for gateway auto-routers whose backing model vendor varies per request."""
    if not isinstance(model, str) or not model:
        return False
    leaf = model_identity(model).rsplit("/", 1)[-1]
    return bool(_ROUTER_RE.match(leaf))


def is_non_coding_media_model(model: object) -> bool:
    """True for image/video/audio/embedding models that must never be chosen for code/review stages."""
    if not isinstance(model, str) or not model:
        return False
    leaf = model.strip().rsplit("/", 1)[-1]
    return bool(_NON_CODING_MEDIA_RE.search(leaf))


def shared_family(left: object, right: object) -> bool:
    """True if two model IDs resolve to the same model or same known lab family."""
    if not isinstance(left, str) or not left or not isinstance(right, str) or not right:
        return False
    left_id, right_id = model_identity(left), model_identity(right)
    if left_id and left_id == right_id:
        return True
    left_fam = model_family(left)
    return left_fam in FAMILIES and left_fam == model_family(right)


def shares_model_or_family(
    producer_model: str,
    verifier_model: str,
    *,
    same_vendor_engine: bool = False,
) -> bool:
    """Whether ``verifier_model`` would grade its own model or vendor family's work.

    On a single-vendor engine where no second vendor is configured, two distinct models
    within that vendor family remain permitted while an identical model is still refused.
    """
    if not shared_family(producer_model, verifier_model):
        return False
    if same_vendor_engine and model_family(producer_model) in VENDOR_FAMILIES:
        return model_identity(producer_model) == model_identity(verifier_model)
    return True


def independence_clash(
    producer_model: str,
    verifier_model: str,
    *,
    same_vendor_engine: bool = False,
) -> str | None:
    """Return a concrete independence violation reason, or ``None`` if independent."""
    if not shares_model_or_family(producer_model, verifier_model, same_vendor_engine=same_vendor_engine):
        return None
    if model_identity(producer_model) == model_identity(verifier_model):
        return f"identical model {producer_model}"
    return f"same family {model_family(producer_model)} ({producer_model} / {verifier_model})"


def vendor_for_route(backend: str, model: str = "") -> str:
    """Resolve the canonical vendor family for a ``(backend, model)`` route.

    Antigravity serves Gemini and Claude. Single-vendor tools (``gemini`` -> ``gemini``, ``codex`` -> ``openai``,
    ``claude`` -> ``claude``) always resolve to their lab family; multi-vendor gateways
    (``opencode``, ``kilocode``) resolve from ``model``.
    """
    if backend == "agy" and model_family(model) == "claude":
        return "claude"
    if backend in SINGLE_VENDOR_FAMILIES:
        return SINGLE_VENDOR_FAMILIES[backend]
    return model_family(model) if model else backend


def account_segment(model: object) -> str | None:
    """Leading provider/account segment of a qualified model ID, or ``None`` for bare IDs."""
    if not isinstance(model, str) or "/" not in model:
        return None
    return model.split("/", 1)[0] or None


def account_bucket(backend: str, model: str) -> str:
    """Normalized quota account bucket key matching legacy route-pool semantics."""
    prefix = model.split("/", 1)[0].strip().lower() if "/" in model else ""
    if prefix in ("xiaomi-token-plan-sgp", "mimo-token-plan"):
        prefix = "xiaomi-token-plan"
    if prefix:
        return prefix if backend == "opencode" else f"{backend}:{prefix}"
    return f"opencode:{backend if backend != 'opencode' else 'default'}"


def billing_plan(model: str, *, openai_auth: str | None = None) -> tuple[str, BillingKind | None]:
    """Static ``(plan_label, billing_kind)`` for ``model``; pay-per-token never masquerades as subscription."""
    prefix = (model.split("/", 1)[0] if "/" in model else model).strip().lower()
    if prefix != "openai":
        return PLANS.get(prefix, (prefix, None))
    if openai_auth == "oauth":
        return "ChatGPT login", "subscription"
    if openai_auth == "api":
        return "OpenAI via api", "pay per token"
    return "OpenAI", None
