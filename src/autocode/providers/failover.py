"""Tier 1A strict cross-vendor quota failover and initial second-vendor selection.

Core invariant (locked 2026-12-09):
- When a checking stage (``plan_reviewer``, ``tester``, ``completion``, ``verifier``) hits
  quota exhaustion, failover searches ONLY signed-in backends and subscription routes from
  a genuinely different vendor family than every paired producer (covering both single-vendor
  tools like ``agy``/``gemini`` -> ``gemini`` and multi-vendor gateways like ``opencode`` /
  ``kilocode``).
- Pay-per-token API keys, OpenCode Zen, Kilo Gateway credits, and gateway auto-routers are
  NEVER chosen automatically.
- If no genuinely different vendor is available, failover returns ``exhausted=True`` with
  ``selected=None`` so the controller transitions honestly to ``STOPPED`` — never silently
  degrading to the same vendor.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .choices import StageChoice, filter_allowed_models, nearest_effort
from .identity import (
    FINAL_REVIEW_ROLES,
    SINGLE_VENDOR_FAMILIES,
    SUBSCRIPTION_GATEWAYS,
    account_bucket,
    backend_executable,
    backend_label,
    billing_plan,
    canonical_role,
    is_checker_role,
    is_non_coding_media_model,
    is_router_model,
    lookup_default_model,
    model_family,
    model_identity,
    paired_producers,
    vendor_for_route,
    verifiers_for,
)
from .protocol import (
    APPROVED_BACKEND_SPECS,
    BackendRegistry,
    CheckerModelPolicy,
    ProviderBackend,
    RouteSpec,
    SubscriptionCandidate,
    TransportIdentity,
)

# Run's own single-vendor tool -> preferred checking tools in owner-decided order.
# Claude Code runs are checked by Codex first (owner decision 2026-12-02), then Google tools.
SECOND_VENDOR_ORDER: dict[str, tuple[tuple[str, str], ...]] = {
    "claude": (("codex", "codex"), ("agy", "agy"), ("gemini", "gemini")),
    "agy": (("claude", "claude"), ("codex", "codex")),
    "gemini": (("claude", "claude"), ("codex", "codex")),
    "codex": (("claude", "claude"), ("agy", "agy"), ("gemini", "gemini")),
}

OFF_SWITCH = "AUTOCODE_SECOND_VENDOR"
CHECKER_LABELS: dict[str, str] = {
    "plan_reviewer": "Plan Reviewer",
    "tester": "Tester",
    "completion": "Completion Reviewer",
    "verifier": "Verifier",
}


@dataclass(frozen=True, slots=True)
class QuotaEvent:
    """Structured quota-stop or quota-reset history event for one backend."""

    from_backend: str
    reset_at: dt.datetime | None = None
    cleared_at: dt.datetime | None = None
    proactive_sibling: bool = False


@dataclass(frozen=True, slots=True)
class FailoverAttempt:
    """Audit record of one candidate evaluated during second-vendor or quota failover."""

    backend: str
    model: str | None
    outcome: Literal["selected", "skipped", "failed"]
    reason: str


@dataclass(frozen=True, slots=True)
class SecondVendorDecision:
    """Initial second-vendor checker assignment at run launch."""

    provider: str | None
    label: str
    roles: dict[str, str]
    kept: tuple[str, ...]
    own: tuple[str, ...]
    reason: str
    unavailable: str | None = None
    attempts: tuple[FailoverAttempt, ...] = ()


@dataclass(frozen=True, slots=True)
class FailoverDecision:
    """Outcome of strict cross-vendor quota failover for a stopped stage."""

    selected: RouteSpec | None
    identity: TransportIdentity | None
    exhausted: bool
    stop_reason: str
    forbidden_vendors: frozenset[str]
    spent_backends: frozenset[str]
    attempts: tuple[FailoverAttempt, ...] = ()


def _normalize_utc(value: dt.datetime | str | None) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=dt.UTC)
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.UTC)


def spent_backends(
    events: Sequence[QuotaEvent],
    current_backend: str,
    *,
    now: dt.datetime | str | None = None,
) -> set[str]:
    """Backends already exhausted by quota stops in this run (unless reset/cleared) plus ``current_backend``."""
    now_dt = _normalize_utc(now)
    cleared_index: dict[str, int] = {}
    for idx, event in enumerate(events):
        if event.cleared_at is not None and event.from_backend:
            cleared_index[event.from_backend] = idx
    spent: set[str] = set()
    for idx, event in enumerate(events):
        if event.cleared_at is not None or event.proactive_sibling or not event.from_backend:
            continue
        if idx < cleared_index.get(event.from_backend, -1):
            continue
        reset_dt = _normalize_utc(event.reset_at)
        if now_dt is not None and reset_dt is not None and reset_dt <= now_dt:
            continue
        spent.add(event.from_backend)
    if current_backend:
        spent.add(current_backend)
    return spent


def forbidden_checker_vendors(
    run_backend: str,
    roles: Mapping[str, RouteSpec],
    role: str,
) -> tuple[set[str], set[str]]:
    """Single-vendor tools and lab families a checking role must NEVER silently fall back onto.

    Inspects every paired producer role (e.g. ``planner`` and ``architect`` for ``plan_reviewer``;
    ``builder`` for ``tester``, ``completion``, and ``verifier``), forbidding both the producer's
    backend and its actual model family (so Gemini via ``agy`` forbids both ``agy`` and ``gemini``,
    and ``google/gemini-*`` subscription routes).
    """
    if not is_checker_role(role):
        return set(), set()
    forbidden_tools: set[str] = set()
    forbidden_families: set[str] = set()
    found_producer = False
    for producer in paired_producers(role):
        route = roles.get(producer)
        if route is None:
            continue
        found_producer = True
        if route.backend in SINGLE_VENDOR_FAMILIES:
            forbidden_tools.add(route.backend)
            forbidden_families.add(vendor_for_route(route.backend, route.model))
        if route.model:
            fam = model_family(route.model)
            if fam:
                forbidden_families.add(fam)
    if not found_producer and run_backend in SINGLE_VENDOR_FAMILIES:
        forbidden_tools.add(run_backend)
        forbidden_families.add(SINGLE_VENDOR_FAMILIES[run_backend])
    return forbidden_tools, forbidden_families


def forbidden_counterpart_vendors(
    run_backend: str,
    roles: Mapping[str, RouteSpec],
    role: str,
) -> tuple[set[str], set[str]]:
    """Single-vendor tools and lab families forbidden to preserve symmetric producer/verifier independence.

    For checking roles, forbids every paired producer's backend and model family (falling back
    to ``run_backend`` if no producer route is configured). For producing roles, forbids every
    paired verifier's backend and model family so a producer never fails over onto its own verifier.
    """
    if is_checker_role(role):
        return forbidden_checker_vendors(run_backend, roles, role)
    forbidden_tools: set[str] = set()
    forbidden_families: set[str] = set()
    for verifier in verifiers_for(role):
        route = roles.get(verifier)
        if route is None:
            continue
        if route.backend in SINGLE_VENDOR_FAMILIES:
            forbidden_tools.add(route.backend)
            forbidden_families.add(vendor_for_route(route.backend, route.model))
        if route.model:
            fam = model_family(route.model)
            if fam:
                forbidden_families.add(fam)
    return forbidden_tools, forbidden_families


def is_same_vendor_candidate(
    backend: str,
    model: str,
    forbidden_tools: AbstractSet[str],
    forbidden_families: AbstractSet[str],
) -> bool:
    """True if ``(backend, model)`` shares a forbidden counterpart backend or lab family."""
    if backend in forbidden_tools:
        return True
    tool_fam = vendor_for_route(backend, model)
    if tool_fam and tool_fam in forbidden_families:
        return True
    model_fam = model_family(model) if model else ""
    return bool(model_fam and model_fam in forbidden_families)


def candidate_backend_order(
    run_backend: str,
    roles: Mapping[str, RouteSpec],
    role: str,
) -> list[str]:
    """Ordered single-vendor backend candidates for ``role``, excluding counterpart-vendor clashes."""
    vendors = [name for name, _exe in SECOND_VENDOR_ORDER.get(run_backend, ())]
    current_route = roles.get(role)
    if is_checker_role(role):
        ordered = list(vendors)
        for producer in paired_producers(role):
            prod_route = roles.get(producer)
            if prod_route is not None and prod_route.backend and prod_route.backend != run_backend:
                ordered.extend(name for name, _exe in SECOND_VENDOR_ORDER.get(prod_route.backend, ()))
        if current_route is not None and current_route.backend in SECOND_VENDOR_ORDER:
            ordered.extend(name for name, _exe in SECOND_VENDOR_ORDER.get(current_route.backend, ()))
        forbidden_tools, forbidden_families = forbidden_counterpart_vendors(run_backend, roles, role)
        ordered = [
            name
            for name in ordered
            if name not in forbidden_tools and SINGLE_VENDOR_FAMILIES.get(name) not in forbidden_families
        ]
    else:
        ordered = [run_backend, *vendors]
        forbidden_tools, forbidden_families = forbidden_counterpart_vendors(run_backend, roles, role)
        ordered = [
            name
            for name in ordered
            if name not in forbidden_tools and SINGLE_VENDOR_FAMILIES.get(name) not in forbidden_families
        ]
    deduped: list[str] = []
    for name in ordered:
        if name and name not in deduped:
            deduped.append(name)
    return deduped


def _taken_roles(
    backend: ProviderBackend,
    moving: Sequence[str],
    listed: Sequence[str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    models = dict(backend.default_models)
    if isinstance(backend, CheckerModelPolicy):
        models.update(backend.checker_models(listed))
    roles: dict[str, str] = {}
    for role in moving:
        model = lookup_default_model(role, models)
        if model:
            roles[role] = model
    left: dict[str, str] = {}
    if isinstance(backend, CheckerModelPolicy):
        for role, model in roles.items():
            if canonical_role(role) in FINAL_REVIEW_ROLES and backend.older_than_builder(model):
                left[role] = model
    kept_roles = {role: model for role, model in roles.items() if role not in left}
    return kept_roles, left


def choose_second_vendor(
    run_backend: str,
    checker_roles: Sequence[str],
    *,
    registry: BackendRegistry,
    kept_roles: AbstractSet[str] = frozenset(),
    single_model: bool = False,
    explicit_transports: bool = False,
    workspace: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    environ: Mapping[str, str] | None = None,
) -> SecondVendorDecision | None:
    """Choose an initial signed-in second vendor for ``checker_roles`` on a single-vendor run."""
    candidates = SECOND_VENDOR_ORDER.get(run_backend)
    if not candidates or single_model or explicit_transports:
        return None
    env = os.environ if environ is None else environ
    if env.get(OFF_SWITCH, "").strip().lower() == "off":
        return None
    moving = [role for role in checker_roles if role not in kept_roles]
    if not moving:
        return None

    unavailable: tuple[str, str, str] | None = None
    attempts: list[FailoverAttempt] = []
    own_label = backend_label(run_backend)

    for name, executable in candidates:
        if not which(executable):
            attempts.append(FailoverAttempt(name, None, "skipped", "not installed"))
            continue
        if not registry.has(name):
            attempts.append(FailoverAttempt(name, None, "skipped", "not registered"))
            continue
        backend = registry.get(name)
        label = backend.label or backend_label(name)
        initial_roles = {
            role: model for role in moving if (model := lookup_default_model(role, backend.default_models))
        }
        if not initial_roles:
            attempts.append(FailoverAttempt(name, None, "skipped", "no default model for checking roles"))
            continue
        try:
            status = backend.login_check(workspace)
            if not status.signed_in:
                raise RuntimeError(status.reason or f"{label} is not signed in")
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            reason = str(error).splitlines()[0] if str(error) else type(error).__name__
            attempts.append(FailoverAttempt(name, None, "failed", reason))
            if unavailable is None:
                unavailable = (name, label, reason)
            continue
        assigned, left = _taken_roles(backend, moving, status.models or None)
        if not assigned:
            attempts.append(FailoverAttempt(name, None, "skipped", "no eligible checking model"))
            continue
        reason = f"{label} is signed in, so a second vendor checks what {own_label} plans and builds"
        if left:
            stays = " and ".join(CHECKER_LABELS.get(r, r) for r in left)
            models_desc = " and ".join(sorted(set(left.values())))
            verb = "stay" if len(left) > 1 else "stays"
            reason += f"; the {stays} {verb} on {own_label}, because {models_desc} is older than {label}'s builder"
        attempts.append(FailoverAttempt(name, next(iter(assigned.values())), "selected", "signed in"))
        return SecondVendorDecision(
            provider=name,
            label=label,
            roles=assigned,
            kept=tuple(sorted(kept_roles)),
            own=tuple(left),
            reason=reason,
            unavailable=None,
            attempts=tuple(attempts),
        )

    if unavailable is not None:
        prov, label, reason = unavailable
        return SecondVendorDecision(
            provider=prov,
            label=label,
            roles={},
            kept=tuple(sorted(kept_roles)),
            own=(),
            reason="",
            unavailable=reason,
            attempts=tuple(attempts),
        )
    return None


_LIGHTWEIGHT_MODEL_RE = re.compile(
    r"(?:^|[-_/.])(?:flash|mini|lite|nano|fast|ultrafast|flex|healthcare)(?:$|[-_/.])",
    re.IGNORECASE,
)


def _default_discover_subscriptions(
    backend: ProviderBackend,
    workspace: Path | None,
) -> Sequence[SubscriptionCandidate]:
    fn = getattr(backend, "discover_subscriptions", None)
    if callable(fn):
        return tuple(fn(workspace))
    return ()


def _coding_rank_tier(model: str) -> int:
    leaf = model.strip().rsplit("/", 1)[-1]
    return 1 if _LIGHTWEIGHT_MODEL_RE.search(leaf) else 0


def _neg_version_tuple(model: str) -> tuple[int, ...]:
    leaf = model.strip().rsplit("/", 1)[-1]
    nums = [int(part) for part in re.findall(r"\d+", leaf)]
    return tuple(-n for n in nums)


def _subscription_candidates(
    run_backend: str,
    role: str,
    *,
    registry: BackendRegistry,
    forbidden_tools: AbstractSet[str],
    forbidden_families: AbstractSet[str],
    dead_accounts: AbstractSet[str],
    spent: AbstractSet[str],
    allowed_by_backend: Mapping[str, Sequence[str] | None],
    saved_by_backend: Mapping[str, Mapping[str, StageChoice]],
    qualified_rank: Mapping[str, int],
    require_qualified: bool,
    which: Callable[[str], str | None],
    discover: Callable[[ProviderBackend, Path | None], Sequence[SubscriptionCandidate]] | None,
    workspace: Path | None,
    attempts: list[FailoverAttempt],
) -> list[tuple[ProviderBackend, SubscriptionCandidate]]:
    effective_discover = discover if discover is not None else _default_discover_subscriptions
    target_role = canonical_role(role)
    gateway_order = sorted(SUBSCRIPTION_GATEWAYS, key=lambda pair: 0 if pair[0] == run_backend else 1)
    ranked: list[tuple[ProviderBackend, SubscriptionCandidate]] = []

    for tool_name, executable in gateway_order:
        if not which(executable):
            attempts.append(FailoverAttempt(tool_name, None, "skipped", "not installed"))
            continue
        if not registry.has(tool_name):
            attempts.append(FailoverAttempt(tool_name, None, "skipped", "not registered"))
            continue
        backend = registry.get(tool_name)
        try:
            discovered = list(effective_discover(backend, workspace))
        except Exception as error:  # noqa: BLE001 - unreadable tool listing cannot supply failover routes
            attempts.append(FailoverAttempt(tool_name, None, "failed", str(error) or type(error).__name__))
            continue

        eligible: list[SubscriptionCandidate] = []
        for cand in discovered:
            model = cand.model
            if cand.billing != "subscription":
                attempts.append(FailoverAttempt(tool_name, model, "skipped", f"non-subscription ({cand.billing})"))
                continue
            if not model or "/" not in model:
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "unqualified gateway model"))
                continue
            if is_non_coding_media_model(model):
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "non-coding media model"))
                continue
            if is_same_vendor_candidate(tool_name, model, forbidden_tools, forbidden_families):
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "same vendor family as producer"))
                continue
            if is_router_model(model):
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "gateway auto-router"))
                continue
            if not cand.toolcall:
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "no tool-calling support"))
                continue
            is_openai = model.strip().lower().startswith("openai/")
            _plan_name, static_billing = billing_plan(
                model,
                openai_auth="oauth" if is_openai else None,
            )
            if static_billing != "subscription":
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "static billing is not subscription"))
                continue
            if account_bucket(tool_name, model) in dead_accounts:
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "account quota exhausted"))
                continue
            if "codex" in spent and is_openai:
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "codex/openai account exhausted"))
                continue
            ident = model_identity(model)
            if require_qualified and ident not in qualified_rank:
                attempts.append(FailoverAttempt(tool_name, model, "skipped", "not in qualified shortlist"))
                continue
            eligible.append(cand)

        if not eligible:
            continue

        allowed = allowed_by_backend.get(tool_name)
        filtered = filter_allowed_models(eligible, allowed, model_of=lambda c: c.model)
        default_model = lookup_default_model(role, backend.default_models)
        saved_choice = (saved_by_backend.get(tool_name) or {}).get(target_role)
        saved_model = saved_choice.model if saved_choice is not None else None

        def _sort_key(
            item: SubscriptionCandidate,
            *,
            _saved: str | None = saved_model,
            _default: str | None = default_model,
        ) -> tuple[int, int, tuple[int, ...], str]:
            m = item.model
            ident = model_identity(m)
            if _saved and m == _saved:
                return (0, 0, (), m)
            if ident in qualified_rank:
                return (1, qualified_rank[ident], (), m)
            if _default and m == _default:
                return (2, 0, (), m)
            return (3, _coding_rank_tier(m), _neg_version_tuple(m), m)

        seen: set[str] = set()
        for cand in sorted(filtered, key=_sort_key):
            if cand.model in seen:
                continue
            seen.add(cand.model)
            ranked.append((backend, cand))

    return ranked


def choose_quota_failover(
    *,
    run_backend: str,
    roles: Mapping[str, RouteSpec],
    role: str,
    registry: BackendRegistry,
    quota_events: Sequence[QuotaEvent] = (),
    dead_accounts: AbstractSet[str] = frozenset(),
    single_model_mode: bool = False,
    auto_select_disabled: bool = False,
    valid: Callable[[str, str], bool] | None = None,
    allowed_by_backend: Mapping[str, Sequence[str] | None] | None = None,
    saved_by_backend: Mapping[str, Mapping[str, StageChoice]] | None = None,
    qualified_rank: Mapping[str, int] | None = None,
    require_qualified: bool = False,
    which: Callable[[str], str | None] = shutil.which,
    discover: Callable[[ProviderBackend, Path | None], Sequence[SubscriptionCandidate]] | None = None,
    workspace: Path | None = None,
    now: dt.datetime | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> FailoverDecision:
    """Select the next genuinely different-vendor signed-in route after a quota stop.

    Never returns a same-vendor candidate for a checking stage. When no eligible different
    vendor remains, returns ``FailoverDecision(selected=None, exhausted=True, ...)``.
    """
    env = os.environ if environ is None else environ
    forbidden_tools, forbidden_families = forbidden_counterpart_vendors(run_backend, roles, role)
    forbidden_summary = frozenset(forbidden_tools | forbidden_families)

    current_route = roles.get(role)
    current_backend = current_route.backend if current_route is not None else run_backend
    spent = spent_backends(quota_events, current_backend, now=now)
    spent_frozen = frozenset(spent)

    if single_model_mode or auto_select_disabled:
        return FailoverDecision(
            selected=None,
            identity=None,
            exhausted=True,
            stop_reason="automatic quota failover disabled by run mode",
            forbidden_vendors=forbidden_summary,
            spent_backends=spent_frozen,
        )
    if env.get(OFF_SWITCH, "").strip().lower() == "off":
        return FailoverDecision(
            selected=None,
            identity=None,
            exhausted=True,
            stop_reason=f"{OFF_SWITCH}=off disables cross-vendor failover",
            forbidden_vendors=forbidden_summary,
            spent_backends=spent_frozen,
        )
    if current_route is None:
        return FailoverDecision(
            selected=None,
            identity=None,
            exhausted=True,
            stop_reason=f"role {role!r} is not configured in run settings",
            forbidden_vendors=forbidden_summary,
            spent_backends=spent_frozen,
        )

    attempts: list[FailoverAttempt] = []
    valid_fn = valid or (lambda _model, _backend: True)

    # Phase 1: Signed-in single-vendor built-in backends in owner-decided order.
    for candidate_name in candidate_backend_order(run_backend, roles, role):
        if candidate_name in spent:
            attempts.append(FailoverAttempt(candidate_name, None, "skipped", "already exhausted in this run"))
            continue
        if not which(backend_executable(candidate_name)):
            attempts.append(FailoverAttempt(candidate_name, None, "skipped", "not installed"))
            continue
        if not registry.has(candidate_name):
            attempts.append(FailoverAttempt(candidate_name, None, "skipped", "not registered"))
            continue
        backend = registry.get(candidate_name)
        if not backend.configured and candidate_name != run_backend:
            attempts.append(FailoverAttempt(candidate_name, None, "skipped", "backend not configured"))
            continue
        model = lookup_default_model(role, backend.default_models)
        if not model:
            attempts.append(FailoverAttempt(candidate_name, None, "skipped", f"no default model for {role}"))
            continue
        if is_same_vendor_candidate(candidate_name, model, forbidden_tools, forbidden_families):
            attempts.append(FailoverAttempt(candidate_name, model, "skipped", "same vendor family as producer"))
            continue
        if not valid_fn(model, candidate_name):
            attempts.append(FailoverAttempt(candidate_name, model, "skipped", "rejected by route validity check"))
            continue
        cand_spec = next((spec for key, spec in APPROVED_BACKEND_SPECS.items() if key == candidate_name), None)
        fitted_effort: str | None = current_route.reasoning_effort
        if cand_spec is not None:
            if not cand_spec.effort_levels:
                fitted_effort = None
            elif current_route.reasoning_effort:
                fitted_effort = nearest_effort(current_route.reasoning_effort, cand_spec.effort_levels)
        try:
            status = backend.login_check(workspace)
            if not status.signed_in:
                raise RuntimeError(status.reason or f"{backend.label} is not signed in")
            model_levels_fn = getattr(backend, "model_effort_levels", None)
            if callable(model_levels_fn):
                per_model_levels = model_levels_fn(model, workspace)
                if isinstance(per_model_levels, tuple) and not per_model_levels:
                    fitted_effort = None
                elif isinstance(per_model_levels, tuple) and current_route.reasoning_effort:
                    fitted_effort = nearest_effort(current_route.reasoning_effort, per_model_levels)
            candidate_route = RouteSpec(
                backend=candidate_name,
                model=model,
                reasoning_effort=fitted_effort,
                account=candidate_name,
                billing="subscription",
            )
            backend.check_route(role, candidate_route, workspace)
            identity = backend.local_settings(workspace) if candidate_name != run_backend else None
        except Exception as error:  # noqa: BLE001 - any launch-check refusal rejects this candidate
            reason = str(error).splitlines()[0] if str(error) else type(error).__name__
            attempts.append(FailoverAttempt(candidate_name, model, "failed", reason))
            continue
        attempts.append(FailoverAttempt(candidate_name, model, "selected", "cross-vendor built-in backend"))
        return FailoverDecision(
            selected=candidate_route,
            identity=identity,
            exhausted=False,
            stop_reason="",
            forbidden_vendors=forbidden_summary,
            spent_backends=spent_frozen,
            attempts=tuple(attempts),
        )

    # Phase 2: Multi-vendor subscription routes (opencode / kilocode) — strictly subscription, strictly different vendor.
    for backend, cand in _subscription_candidates(
        run_backend,
        role,
        registry=registry,
        forbidden_tools=forbidden_tools,
        forbidden_families=forbidden_families,
        dead_accounts=dead_accounts,
        spent=spent,
        allowed_by_backend=allowed_by_backend or {},
        saved_by_backend=saved_by_backend or {},
        qualified_rank=qualified_rank or {},
        require_qualified=require_qualified,
        which=which,
        discover=discover,
        workspace=workspace,
        attempts=attempts,
    ):
        if not valid_fn(cand.model, cand.backend):
            attempts.append(FailoverAttempt(cand.backend, cand.model, "skipped", "rejected by route validity check"))
            continue
        sub_effort = (
            nearest_effort(current_route.reasoning_effort, cand.levels)
            if cand.levels and current_route.reasoning_effort
            else current_route.reasoning_effort
        )
        candidate_route = RouteSpec(
            backend=cand.backend,
            model=cand.model,
            reasoning_effort=sub_effort,
            account=cand.account,
            billing=cand.billing,
        )
        try:
            backend.check_route(role, candidate_route, workspace)
            identity = backend.local_settings(workspace) if cand.backend != run_backend else None
        except Exception as error:  # noqa: BLE001
            reason = str(error).splitlines()[0] if str(error) else type(error).__name__
            attempts.append(FailoverAttempt(cand.backend, cand.model, "failed", reason))
            continue
        attempts.append(FailoverAttempt(cand.backend, cand.model, "selected", "cross-vendor subscription route"))
        return FailoverDecision(
            selected=candidate_route,
            identity=identity,
            exhausted=False,
            stop_reason="",
            forbidden_vendors=forbidden_summary,
            spent_backends=spent_frozen,
            attempts=tuple(attempts),
        )

    forbidden_text = ", ".join(sorted(forbidden_families)) or "none"
    spent_text = ", ".join(sorted(spent)) or "none"
    return FailoverDecision(
        selected=None,
        identity=None,
        exhausted=True,
        stop_reason=(
            f"quota_exhausted: no signed-in backend outside producer vendor(s) [{forbidden_text}] "
            f"and spent backend(s) [{spent_text}] is available for {role}"
        ),
        forbidden_vendors=forbidden_summary,
        spent_backends=spent_frozen,
        attempts=tuple(attempts),
    )
