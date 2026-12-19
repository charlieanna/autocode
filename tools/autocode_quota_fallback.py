"""At a quota stop, move the stopped stage to another signed-in tool by itself (#4465, #4444).

A run's tools are chosen when it starts. When a stage's tool runs out of quota (Codex's "You've hit your
usage limit", a Claude subscription's weekly cap) and no other model on that tool can take the stage
(``autocode_route_pool`` tiers 1 to 3, which share the dead account), the run used to stop and ask the
person to type ``TOOL:MODEL``. That is routing, AutoCode's own machinery (AGENTS.md, "What a person is
asked"), and the answer is already decided: the owner's default stage models (2026-12-02) name the order in
which signed-in tools check a run (``autocode_second_vendor.SECOND_VENDORS``), and each tool's own default
model for the stage (``DEFAULT_MODELS``).

``candidates`` lists, for the stopped role, the other tools in that order: for a checking stage (Plan
Reviewer, Tester, Completion Reviewer) the run's second vendors and then the run's own tool, for any other
stage the run's own tool and then its second vendors. A tool is taken only when it is installed, passes the
same sign-in and billing checks a launch runs (``autocode_route_tool.bind``, no model call), has a model for
the stage, and keeps every independence rule (``route_pool``'s assignment check). The first that does is
returned as a route-pool plan whose step carries the tool binding; ``autocode_route_recovery`` applies it
through ``quota_route.assign`` with ``actor="runner"``, so the switch is the same ``route_assignment`` record
a person's answer makes, and the report shows it.

Only a quota stop moves a stage to another tool, as the person's own answer may; a tool that already ran out
in this run is not taken again. ``--single-model`` and ``--no-auto-select`` still keep every stage where it is.

Layer: runtime helper over the provider facades; imports no controller module.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_allowed_models as allowed_models
    from . import autocode_measured_routes as measured_routes
    from . import autocode_model_identity as model_identity
    from . import autocode_providers as providers
    from . import autocode_quota_route as quota_route
    from . import autocode_role_route as role_route
    from . import autocode_route_backend as route_backend
    from . import autocode_route_discovery as route_discovery
    from . import autocode_route_selector as route_selector
    from . import autocode_route_tool as route_tool
    from . import autocode_second_vendor as second_vendor
    from . import autocode_stage_choices as stage_choices
    from . import autocode_verifier_independence as independence
except ImportError:
    import autocode_allowed_models as allowed_models
    import autocode_measured_routes as measured_routes
    import autocode_model_identity as model_identity
    import autocode_providers as providers
    import autocode_quota_route as quota_route
    import autocode_role_route as role_route
    import autocode_route_backend as route_backend
    import autocode_route_discovery as route_discovery
    import autocode_route_selector as route_selector
    import autocode_route_tool as route_tool
    import autocode_second_vendor as second_vendor
    import autocode_stage_choices as stage_choices
    import autocode_verifier_independence as independence

TIER = "other_signed_in_tool"
SUBSCRIPTION_TOOLS: tuple[tuple[str, str], ...] = (("opencode", "opencode"), ("kilocode", "kilo"))
# Single-vendor built-in tools mapped to their model family (multi-vendor gateways like opencode/kilocode are excluded).
_TOOL_FAMILY: dict[str, str] = {
    "claude": "claude",
    "codex": "openai",
    "agy": "gemini",
    "gemini": "gemini",
}
_DEFAULT_ROLE_FALLBACKS = {
    "resolver": "task_planner",
    "stuck_investigator": "task_planner",
    "acceptance_tester": "tester",
    "architect": "plan_reviewer",
}


def lookup_role(role: str, mapping: dict | None = None) -> str:
    if mapping is not None and role in mapping:
        return role
    return _DEFAULT_ROLE_FALLBACKS.get(role, role)


def _paired_producers(role: str) -> tuple[str, ...]:
    """Producer roles whose work ``role`` independently verifies."""
    target = lookup_role(role)
    return tuple(producer for producer, verifier, _label in independence.PAIRS if verifier == target)


def _forbidden_checker_vendors(settings: dict, role: str) -> tuple[set[str], set[str]]:
    """Single-vendor tools and model families a checking role must never silently fall back onto (Track A1)."""
    if lookup_role(role) not in second_vendor.CHECKERS:
        return set(), set()
    roles_map = settings.get("roles") or {}
    forbidden_tools: set[str] = set()
    forbidden_families: set[str] = set()
    found_producer = False
    for producer in _paired_producers(role):
        cfg = roles_map.get(producer)
        if not isinstance(cfg, dict):
            continue
        found_producer = True
        producer_tool = route_backend.provider(settings, producer)
        if producer_tool in _TOOL_FAMILY:
            forbidden_tools.add(producer_tool)
            forbidden_families.add(_TOOL_FAMILY[producer_tool])
        producer_model = cfg.get("model")
        if isinstance(producer_model, str) and producer_model:
            fam = model_identity.family(producer_model)
            if fam:
                forbidden_families.add(fam)
    if not found_producer:
        run_tool = settings.get("provider") or "opencode"
        if run_tool in _TOOL_FAMILY:
            forbidden_tools.add(run_tool)
            forbidden_families.add(_TOOL_FAMILY[run_tool])
    return forbidden_tools, forbidden_families


def _same_vendor_candidate(tool_name: str, model: str, forbidden_tools: set[str], forbidden_families: set[str]) -> bool:
    if tool_name in forbidden_tools:
        return True
    tool_fam = _TOOL_FAMILY.get(tool_name)
    if tool_fam and tool_fam in forbidden_families:
        return True
    model_fam = model_identity.family(model) if model else None
    return bool(model_fam and model_fam in forbidden_families)


def _parse_iso(value: object) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.UTC)


def _order(run_tool: str, role: str, *, settings: dict | None = None) -> list[str]:
    """The tools that may take ``role`` of a run on ``run_tool``, most preferred first.

    Checking roles never fall back onto the same vendor as their paired producer (Track A1).
    """
    vendors = [name for name, _executable in second_vendor.SECOND_VENDORS.get(run_tool, ())]
    check_like = lookup_role(role) in second_vendor.CHECKERS
    if check_like:
        ordered = [*vendors, *([run_tool] if run_tool not in _TOOL_FAMILY else [])]
        if settings is not None:
            for producer in _paired_producers(role):
                producer_tool = route_backend.provider(settings, producer)
                if producer_tool and producer_tool != run_tool:
                    ordered.extend(name for name, _executable in second_vendor.SECOND_VENDORS.get(producer_tool, ()))
        forbidden_tools, forbidden_families = _forbidden_checker_vendors(
            settings if settings is not None else {"provider": run_tool}, role
        )
        ordered = [
            name for name in ordered if name not in forbidden_tools and _TOOL_FAMILY.get(name) not in forbidden_families
        ]
    else:
        ordered = [run_tool, *vendors]
    seen: list[str] = []
    for name in ordered:
        if name and name not in seen:
            seen.append(name)
    return seen


def _executable(name: str) -> str:
    for run_tool_vendors in second_vendor.SECOND_VENDORS.values():
        for vendor, executable in run_tool_vendors:
            if vendor == name:
                return executable
    for vendor, executable in SUBSCRIPTION_TOOLS:
        if vendor == name:
            return executable
    return name


def spent_tools(state: RunState, role_tool: str, *, now: dt.datetime | str | None = None) -> set[str]:
    """Tools a quota stop already moved a stage away from in this run (unless cleared by reset), and ``role_tool``."""
    now_dt = now if isinstance(now, dt.datetime) else _parse_iso(now)
    events = state.get("user_events") or []
    cleared_index: dict[str, int] = {}
    for idx, event in enumerate(events):
        if (
            isinstance(event, dict)
            and event.get("kind") == "quota_reset_wait"
            and event.get("quota_reset_cleared_at")
            and isinstance(event.get("tool"), str)
        ):
            cleared_index[event["tool"]] = idx
    spent: set[str] = set()
    for idx, event in enumerate(events):
        if (
            isinstance(event, dict)
            and event.get("kind") == quota_route.KIND
            and event.get("pause_status") == quota_route.QUOTA_STATUS
            and not event.get("proactive_sibling_of")
            and isinstance(event.get("tool"), dict)
            and event["tool"].get("from")
        ):
            tool_from = event["tool"]["from"]
            if idx < cleared_index.get(tool_from, -1):
                continue
            reset_dt = _parse_iso(event.get("reset_at"))
            if now_dt is not None and reset_dt is not None and reset_dt <= now_dt:
                continue
            spent.add(tool_from)
    if role_tool:
        spent.add(role_tool)
    return spent


def candidates(
    settings: dict,
    role: str,
    *,
    spent: set[str],
    which: Callable[[str], str | None] | None = None,
    resolve=None,
) -> list[dict]:
    """``{"tool", "model", "facade"}`` for each built-in tool that could take ``role``, in the decided order.

    Pure but for ``which`` and ``resolve``: it checks installation and the tool's model for the stage,
    not its sign-in (``choose`` does, with the launch's own checks).
    """
    which = which or shutil.which
    resolve = resolve or providers.resolve
    if settings.get("engine") != "opencode":
        return []  # Only a run on the facade engine binds stages to tools; Codex-engine runs keep theirs.
    run_tool = settings.get("provider") or "opencode"
    forbidden_tools, forbidden_families = _forbidden_checker_vendors(settings, role)
    rows = []
    for name in _order(run_tool, role, settings=settings):
        if name in spent or not which(_executable(name)):
            continue
        try:
            facade = resolve(name)
        except (ValueError, RuntimeError, OSError):
            continue
        if not getattr(facade, "CONFIGURED", False) and name != run_tool:
            continue
        defaults = getattr(facade, "DEFAULT_MODELS", None) or {}
        model = defaults.get(lookup_role(role, defaults))
        if not model or _same_vendor_candidate(name, model, forbidden_tools, forbidden_families):
            continue
        rows.append({"tool": name, "model": model, "facade": facade})
    return rows


def account_bucket(tool_name: str, model: str, engine: str = "opencode") -> str:
    prefix = model.split("/", 1)[0] if "/" in model else ""
    if prefix in ("xiaomi-token-plan-sgp", "mimo-token-plan"):
        prefix = "xiaomi-token-plan"
    if prefix:
        return prefix if tool_name == "opencode" else f"{tool_name}:{prefix}"
    return f"{engine}:{tool_name if tool_name != 'opencode' else 'default'}"


def _exhausted(tool: str, model: str, dead_accounts: set[str], spent: set[str] | frozenset[str]) -> bool:
    return account_bucket(tool, model) in dead_accounts or ("codex" in spent and model.startswith("openai/"))


def _subscription_tool_candidates(
    settings: dict,
    role: str,
    workspace,
    *,
    dead_accounts: set[str],
    spent: set[str] | frozenset[str] = frozenset(),
    which: Callable[[str], str | None],
    resolve,
    discover=None,
    stages_file=None,
) -> list[dict]:
    """Connected ``billing == 'subscription'`` routes across installed OpenCode and Kilo CLIs.

    Never returns ``pay per token`` API keys, OpenCode Zen, or Kilo Gateway credit routes.
    """
    if settings.get("engine") != "opencode":
        return []
    discover_fn = discover or route_discovery.discover
    target_role = lookup_role(role)
    probe_doc = measured_routes.load()
    probe_measured = measured_routes.measured(target_role, probe_doc)
    qualified_entries = route_selector.qualified(target_role)
    qualified_rank: dict[str, int] = {}
    for index, entry in enumerate(qualified_entries):
        for route_id in entry.get("routes") or [entry["model"]]:
            qualified_rank.setdefault(model_identity.identity(route_id), entry.get("preference", index))

    saved_all: dict = {}
    if stages_file is not None:
        try:
            saved_all = stage_choices.load(Path(stages_file))
        except (OSError, ValueError):
            saved_all = {}

    run_tool = settings.get("provider") or "opencode"
    forbidden_tools, forbidden_families = _forbidden_checker_vendors(settings, role)
    tool_order = sorted(SUBSCRIPTION_TOOLS, key=lambda pair: 0 if pair[0] == run_tool else 1)
    rows: list[dict] = []
    for tool_name, executable in tool_order:
        if not which(executable):
            continue
        try:
            facade = resolve(tool_name)
            found = discover_fn(facade, workspace)
        except Exception:  # noqa: BLE001 - unreadable tool listing cannot supply fallback routes
            continue
        raw = []
        for cand in found.get("candidates") or ():
            if not isinstance(cand, dict) or cand.get("billing") != "subscription":
                continue
            model = cand.get("model")
            if not isinstance(model, str) or not model or "/" not in model:
                continue
            if _same_vendor_candidate(tool_name, model, forbidden_tools, forbidden_families):
                continue
            if model_identity.router(model):
                continue
            facts = cand.get("metadata") or {}
            if isinstance(facts, dict) and facts.get("toolcall") is False:
                continue
            # Double-check static billing table so API-key prefixes never enter subscription fallback.
            prefix_billing = role_route.plan(model, openai_auth="oauth" if model.startswith("openai/") else None)[1]
            if prefix_billing != "subscription":
                continue
            if _exhausted(tool_name, model, dead_accounts, spent):
                continue
            ident = model_identity.identity(model)
            if probe_measured and ident not in qualified_rank:
                continue
            raw.append(cand)
        if not raw:
            continue
        per_backend = settings.get("allowed_models_by_backend") or {}
        allowed = settings.get("allowed_models") if tool_name == run_tool else per_backend.get(tool_name)
        filtered = allowed_models.keep(raw, allowed) if allowed is not None else raw
        defaults = getattr(facade, "DEFAULT_MODELS", None) or {}
        default_model = defaults.get(lookup_role(role, defaults))
        saved_backend = saved_all.get(tool_name) or {}
        saved_model = (saved_backend.get(target_role) or {}).get("model")

        def sort_key(item: dict, *, _saved=saved_model, _default=default_model) -> tuple[int, int, str]:
            m = item["model"]
            ident = model_identity.identity(m)
            if _saved and m == _saved:
                return (0, 0, m)
            if ident in qualified_rank:
                return (1, qualified_rank[ident], m)
            if _default and m == _default:
                return (2, 0, m)
            return (3, 0, m)

        seen_models: set[str] = set()
        for cand in sorted(filtered, key=sort_key):
            model = cand["model"]
            if model in seen_models:
                continue
            seen_models.add(model)
            rows.append(
                {
                    "tool": tool_name,
                    "model": model,
                    "facade": facade,
                    "account": cand.get("account") or tool_name,
                    "levels": cand.get("levels") if isinstance(cand.get("levels"), list) else None,
                }
            )
    return rows


def choose(
    runtime,
    state: RunState,
    workspace,
    role: str,
    pause_status: str,
    *,
    valid: Callable[..., bool],
    dead_accounts: set[str] | None = None,
    which: Callable[[str], str | None] | None = None,
    resolve=None,
    discover=None,
    stages_file=None,
    now: dt.datetime | str | None = None,
) -> dict | None:
    """The first signed-in tool or subscription route that can take the quota-stopped ``role``.

    ``valid(model)`` (or ``valid(model, provider)``) is the route pool's own independence and history check.
    """
    if pause_status != quota_route.QUOTA_STATUS:
        return None
    settings = state.get("settings") or {}
    if settings.get("single_model_mode") or settings.get("auto_select_disabled"):
        return None
    # The test suites' fixture tools stand in for the run's own tool: a real tool signed in on the
    # developer's machine must never take a fixture run's stage (as for the second vendor).
    if os.environ.get(second_vendor.OFF_SWITCH, "").strip().lower() == "off":
        return None
    if role not in (settings.get("roles") or {}):
        return None
    which_fn = which or shutil.which
    resolve_fn = resolve or providers.resolve
    own = route_tool.current_tool(settings, role)
    fallback = getattr(runtime, "opencode", None)

    def _is_valid(model: str, tool_name: str) -> bool:
        try:
            return valid(model, tool_name)
        except TypeError:
            return valid(model)

    spent = spent_tools(state, own, now=now)
    for row in candidates(settings, role, spent=spent, which=which_fn, resolve=resolve_fn):
        # The run tool's default can use the same exhausted account as a discovered route.
        if _exhausted(row["tool"], row["model"], dead_accounts or set(), spent):
            continue
        if not _is_valid(row["model"], row["tool"]):
            continue
        try:
            if row["tool"] != (settings.get("provider") or "opencode"):
                second_vendor.signed_in(row["facade"], {role: row["model"]}, workspace)
            moved = route_tool.bind(
                settings,
                role,
                settings["roles"][role],
                row["tool"],
                row["model"],
                fallback,
                workspace,
                resolve=resolve_fn,
            )
        except Exception:  # noqa: BLE001 - any refusal of a launch check means this tool cannot take it
            continue
        return {
            "tool": row["tool"],
            "model": row["model"],
            "account": row["tool"],
            "levels": None,
            "binding": moved["binding"],
        }

    for row in _subscription_tool_candidates(
        settings,
        role,
        workspace,
        dead_accounts=dead_accounts or set(),
        spent=spent,
        which=which_fn,
        resolve=resolve_fn,
        discover=discover,
        stages_file=stages_file,
    ):
        if not _is_valid(row["model"], row["tool"]):
            continue
        try:
            moved = route_tool.bind(
                settings,
                role,
                settings["roles"][role],
                row["tool"],
                row["model"],
                fallback,
                workspace,
                resolve=resolve_fn,
            )
        except Exception:  # noqa: BLE001
            continue
        return {
            "tool": row["tool"],
            "model": row["model"],
            "account": row["account"],
            "levels": row.get("levels"),
            "binding": moved["binding"],
        }
    return None
