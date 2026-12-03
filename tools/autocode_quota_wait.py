"""Wait for a stated subscription quota reset when every signed-in subscription is exhausted (#4478, #4491).

When a stage or workflow job hits ``PAUSED_BUDGET`` and no signed-in subscription tool or connected
OpenCode/Kilo subscription plan has remaining quota right now (``autocode_route_pool.choose`` returns
``None``), providers often state when the subscription resets:

- ISO-8601 / explicit timestamps: ``2026-12-03T17:45:00Z``, ``2026-12-03 17:45:00``
- Relative durations: ``in 45 minutes``, ``in 2h 15m``, ``after 30 seconds``
- Wall-clock times: ``try again at 4:42 AM``, ``resets 10pm (America/Los_Angeles)``, ``resets at 10:20 PM``

If at least one signed-in subscription valid for the stopped role states a future reset within the run's
remaining time limit, AutoCode waits for the earliest reset (plus a 60-second clock-skew buffer) in
interruptible ticks checking ``pause-requested`` and ``stop_now``, records the wait in ``user_events``
(``kind="quota_reset_wait"``) and ``efficiency_observations`` (``category="waiting"``), clears pre-reset
quota exhaustion for that subscription, and retries automatically without asking a person.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_budget_state as budget_state
    from . import autocode_efficiency as efficiency
    from . import autocode_interventions as interventions
    from . import autocode_providers as providers
    from . import autocode_quota_fallback as quota_fallback
    from . import autocode_quota_route as quota_route
    from . import autocode_role_route as role_route
    from . import autocode_route_backend as route_backend
    from . import autocode_route_pool as route_pool
    from . import autocode_route_tool as route_tool
    from . import autocode_run_status as run_status
    from . import autocode_runner_check as runner_check
    from . import autocode_second_vendor as second_vendor
    from . import autocode_util as util
    from . import autocode_verifier_independence as independence
except ImportError:
    import autocode_budget_state as budget_state
    import autocode_efficiency as efficiency
    import autocode_interventions as interventions
    import autocode_providers as providers
    import autocode_quota_fallback as quota_fallback
    import autocode_quota_route as quota_route
    import autocode_role_route as role_route
    import autocode_route_backend as route_backend
    import autocode_route_pool as route_pool
    import autocode_route_tool as route_tool
    import autocode_run_status as run_status
    import autocode_runner_check as runner_check
    import autocode_second_vendor as second_vendor
    import autocode_util as util
    import autocode_verifier_independence as independence

KIND = "quota_reset_wait"
BUFFER_SECONDS = 60
DEFAULT_MAX_WAIT_SECONDS = 43200.0
TICK_SECONDS = 5.0

_ISO_RE = re.compile(
    r"(?:reset(?:s|ting)?|try\s+again|available|until)"
    r"(?:\s+(?:at|on|after))?\s+"
    r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)"
    r"(?:\s*\(([A-Za-z_]+/[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)?|UTC|GMT)\))?",
    re.IGNORECASE,
)
_REL_CUE_RE = re.compile(
    r"\b(?:try\s+again\s+(?:in|after)|reset(?:s|ting)?\s+in|available\s+in|(?:in|after)\s+(?:about\s+)?)"
    r"((?:\d+\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?:\s*(?:and|,)?\s*)?)+)",
    re.IGNORECASE,
)
_REL_PART_RE = re.compile(
    r"(\d+)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
    re.IGNORECASE,
)
_WALL_RE = re.compile(
    r"\b(?:try\s+again|reset(?:s|ting)?|available)(?:\s+at)?\s+"
    r"(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*(am|pm)?"
    r"(?:\s*\(([A-Za-z_]+/[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)?|UTC|GMT)\))?(?=$|[\s.,;!?)])",
    re.IGNORECASE,
)
_BUILTIN_SUBSCRIPTION_TOOLS = frozenset({"claude", "codex", "agy", "gemini"})


def _as_utc(value: str | dt.datetime | None) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.UTC) if value.tzinfo is not None else value.replace(tzinfo=dt.UTC)
    if isinstance(value, str) and value:
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone(dt.UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.UTC)
        except ValueError:
            pass
    return dt.datetime.now(dt.UTC)


def _as_reference_dt(value: str | dt.datetime | None) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=dt.UTC)
    if isinstance(value, str) and value:
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.UTC)
        except ValueError:
            pass
    return dt.datetime.now().astimezone()


def _format_iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")


def _resolve_tz(tz_name: str | None, ref: dt.datetime) -> dt.tzinfo | None:
    if not tz_name:
        if ref.tzinfo is not None and ref.tzinfo != dt.UTC:
            return ref.tzinfo
        return dt.datetime.now().astimezone().tzinfo or dt.UTC
    upper = tz_name.upper()
    if upper in ("UTC", "GMT"):
        return dt.UTC
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return None


def parse_reset_time(
    text: str,
    now: str | dt.datetime | None = None,
    *,
    buffer_seconds: int = BUFFER_SECONDS,
) -> dt.datetime | None:
    """Parse a stated future quota-reset time from provider error prose, adding ``buffer_seconds``."""
    if not isinstance(text, str) or not text.strip():
        return None
    normalized = text.replace("\u2019", "'").replace("\u00a0", " ")
    ref = _as_reference_dt(now)
    now_utc = ref.astimezone(dt.UTC)
    pad = dt.timedelta(seconds=max(0, buffer_seconds))

    for match in _ISO_RE.finditer(normalized):
        raw_ts, tz_label = match.group(1), match.group(2)
        try:
            parsed = dt.datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            tz = _resolve_tz(tz_label, ref)
            if tz is None:
                continue
            parsed = parsed.replace(tzinfo=tz)
        candidate_utc = parsed.astimezone(dt.UTC)
        if candidate_utc <= now_utc:
            return None
        return candidate_utc + pad

    for match in _REL_CUE_RE.finditer(normalized):
        span_text = match.group(1)
        parts = list(_REL_PART_RE.finditer(span_text))
        if not parts:
            continue
        total = 0
        for part in parts:
            amount = int(part.group(1))
            unit = part.group(2).lower()
            if unit.startswith("h"):
                total += amount * 3600
            elif unit.startswith("m"):
                total += amount * 60
            else:
                total += amount
        if total > 0:
            return now_utc + dt.timedelta(seconds=total) + pad

    for match in _WALL_RE.finditer(normalized):
        hour_s, min_s, sec_s, meridiem, tz_label = match.groups()
        if min_s is None and meridiem is None:
            continue
        hour = int(hour_s)
        minute = int(min_s or "0")
        second = int(sec_s or "0")
        if minute > 59 or second > 59:
            continue
        if meridiem:
            mer = meridiem.lower()
            if not 1 <= hour <= 12:
                continue
            if mer == "am":
                hour = 0 if hour == 12 else hour
            else:
                hour = 12 if hour == 12 else hour + 12
        elif hour > 23:
            continue
        tz = _resolve_tz(tz_label, ref)
        if tz is None:
            continue
        local_now = ref.astimezone(tz)
        candidate = local_now.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if candidate <= local_now:
            candidate += dt.timedelta(days=1)
        return candidate.astimezone(dt.UTC) + pad

    return None


def extract_attempt_error_text(events_path: str | Path | None, fallback_text: str = "") -> str:
    chunks: list[str] = []
    if events_path:
        path = Path(events_path)
        if path.is_file():
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                raw = ""
            for line in raw.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except ValueError:
                    chunks.append(stripped)
                    continue
                if isinstance(obj, dict):
                    err = obj.get("error")
                    if isinstance(err, dict) and err.get("message"):
                        chunks.append(str(err["message"]))
                    elif isinstance(err, str):
                        chunks.append(err)
                    data = obj.get("data")
                    if isinstance(data, dict) and data.get("message"):
                        chunks.append(str(data["message"]))
                    if obj.get("message"):
                        chunks.append(str(obj["message"]))
    if fallback_text:
        chunks.append(fallback_text)
    return "\n".join(chunks)


def attempt_reset_at(
    events_path: str | Path | None,
    *,
    now: str | dt.datetime | None = None,
    fallback_text: str = "",
) -> str | None:
    parsed = parse_reset_time(extract_attempt_error_text(events_path, fallback_text), now)
    return _format_iso(parsed) if parsed is not None else None


def remaining_budget_seconds(state: RunState) -> float:
    limits = (state.get("settings") or {}).get("limits") or {}
    max_seconds = limits.get("max_seconds")
    if isinstance(max_seconds, (int, float)) and max_seconds > 0:
        spent = budget_state.active_seconds_or_zero(state)
        spent_val = float(spent) if isinstance(spent, (int, float)) else 0.0
        return max(0.0, float(max_seconds) - spent_val)
    return DEFAULT_MAX_WAIT_SECONDS


def _already_waited(state: RunState, acct_key: str, reset_iso: str) -> bool:
    for event in state.get("user_events") or ():
        if (
            isinstance(event, dict)
            and event.get("kind") == KIND
            and event.get("account_key") == acct_key
            and event.get("reset_at") == reset_iso
        ):
            return True
    return False


def _subscription_route_binding(
    runtime,
    settings: dict,
    role: str,
    tool_name: str,
    model: str,
    workspace,
    *,
    which: Callable[[str], str | None],
    resolve,
) -> dict | None:
    """Return ``{"binding", "configured"}`` when ``(tool_name, model)`` is a valid signed-in subscription route."""
    role_engine = quota_route.engine(settings, role)
    if role_engine == "codex":
        if tool_name != "codex" or "/" in model:
            return None
        return {"binding": None, "configured": False}
    if tool_name in _BUILTIN_SUBSCRIPTION_TOOLS:
        exe = quota_fallback._executable(tool_name)
        if not which(exe):
            return None
        try:
            facade = resolve(tool_name)
            if tool_name != (settings.get("provider") or "opencode"):
                second_vendor.signed_in(facade, {role: model}, workspace)
            if tool_name == route_tool.current_tool(settings, role):
                return {"binding": None, "configured": bool(getattr(facade, "CONFIGURED", False))}
            return route_tool.bind(
                settings,
                role,
                settings["roles"][role],
                tool_name,
                model,
                getattr(runtime, "opencode", None),
                workspace,
                resolve=resolve,
            )
        except Exception:  # noqa: BLE001
            return None
    # OpenCode / Kilo or configured subscription route: reject any per-token route.
    billing = role_route.billing(model, settings)
    if billing is None and "/" in model:
        prefix = model.split("/", 1)[0]
        if prefix == "openai":
            try:
                facade = resolve(tool_name)
                auth_fn = getattr(facade, "openai_auth", None)
                if callable(auth_fn) and auth_fn(workspace) == "oauth":
                    billing = "subscription"
            except Exception:  # noqa: BLE001
                billing = None
    if billing != "subscription":
        return None
    if tool_name == route_tool.current_tool(settings, role):
        return {"binding": None, "configured": tool_name != "opencode"}
    if not which(quota_fallback._executable(tool_name)):
        return None
    try:
        return route_tool.bind(
            settings,
            role,
            settings["roles"][role],
            tool_name,
            model,
            getattr(runtime, "opencode", None),
            workspace,
            resolve=resolve,
        )
    except Exception:  # noqa: BLE001
        return None


def choose_wait_target(
    runtime,
    state: RunState,
    workspace,
    role: str,
    dead: str,
    *,
    events_path: str | Path | None,
    fallback_text: str = "",
    now: str | dt.datetime | None = None,
    which: Callable[[str], str | None] | None = None,
    resolve=None,
) -> dict | None:
    """Pick the earliest valid ``{"reset_dt", "reset_at", "wait_seconds", "tool", "model", "account_key", "binding"}``."""
    settings = state.get("settings") or {}
    if settings.get("single_model_mode") or settings.get("auto_select_disabled") or settings.get("replay_recording"):
        return None
    if which is None and resolve is None and os.environ.get(second_vendor.OFF_SWITCH, "").strip().lower() == "off":
        return None
    which_fn = which or shutil.which
    resolve_fn = resolve or providers.resolve
    ref_now = _as_reference_dt(now)
    now_utc = ref_now.astimezone(dt.UTC)
    current_tool = route_backend.provider(settings, role)
    pinned = route_pool.person_pinned(state, role)
    seen_signatures = route_pool._seen_signatures(state)

    raw_sources: list[tuple[str, str, dt.datetime]] = []
    cur_reset = parse_reset_time(extract_attempt_error_text(events_path, fallback_text), ref_now)
    if cur_reset is not None:
        raw_sources.append((current_tool, dead, cur_reset))

    if not pinned and (
        which is not None
        or resolve is not None
        or os.environ.get(second_vendor.OFF_SWITCH, "").strip().lower() != "off"
    ):
        for event in state.get("user_events") or ():
            if (
                not isinstance(event, dict)
                or event.get("kind") != quota_route.KIND
                or event.get("pause_status") != quota_route.QUOTA_STATUS
                or event.get("proactive_sibling_of")
            ):
                continue
            from_model = event.get("from")
            if not isinstance(from_model, str) or not from_model:
                continue
            tool_info = event.get("tool")
            from_tool = (
                tool_info["from"]
                if isinstance(tool_info, dict) and isinstance(tool_info.get("from"), str)
                else route_backend.provider(settings, event.get("role") or role)
            )
            dt_val = None
            if isinstance(event.get("reset_at"), str):
                parsed_saved = quota_fallback._parse_iso(event["reset_at"])
                if parsed_saved is not None and parsed_saved > now_utc:
                    dt_val = parsed_saved
            if dt_val is None and event.get("events"):
                dt_val = parse_reset_time(extract_attempt_error_text(event.get("events")), ref_now)
            if dt_val is not None and dt_val > now_utc:
                raw_sources.append((from_tool, from_model, dt_val))

    best: dict | None = None
    for cand_tool, cand_model, reset_dt in raw_sources:
        target_model = cand_model
        if cand_tool != current_tool:
            try:
                facade = resolve_fn(cand_tool)
                defaults = getattr(facade, "DEFAULT_MODELS", None) or {}
                mapped = defaults.get(quota_fallback.lookup_role(role, defaults))
                if mapped:
                    target_model = mapped
            except Exception:  # noqa: BLE001
                pass
        sim = copy.deepcopy(settings)
        if cand_tool != current_tool and isinstance((sim.get("roles") or {}).get(role), dict):
            sim["roles"][role]["provider"] = cand_tool
            sim["roles"][role]["engine"] = "opencode"
        if (cand_tool, target_model) != (current_tool, dead):
            if not route_pool._valid_assignment(state, workspace, sim, {role: target_model}, seen_signatures):
                continue
        else:
            if independence.violations(sim):
                continue
        bound = _subscription_route_binding(
            runtime,
            settings,
            role,
            cand_tool,
            target_model,
            workspace,
            which=which_fn,
            resolve=resolve_fn,
        )
        if bound is None:
            continue
        role_eng = "codex" if settings.get("engine") == "codex" else "opencode"
        acct_key = route_pool.account_key(target_model, role_eng, sim, role=role, backend=cand_tool)
        reset_iso = _format_iso(reset_dt)
        if _already_waited(state, acct_key, reset_iso):
            continue
        wait_secs = max(0.0, (reset_dt - now_utc).total_seconds())
        if wait_secs > remaining_budget_seconds(state):
            continue
        if best is None or reset_dt < best["reset_dt"]:
            best = {
                "reset_dt": reset_dt,
                "reset_at": reset_iso,
                "wait_seconds": wait_secs,
                "tool": cand_tool,
                "model": target_model,
                "account_key": acct_key,
                "binding": bound["binding"],
            }
    return best


def _sleep_until_reset(
    state: RunState,
    run_dir: Path,
    reset_dt: dt.datetime,
    started_dt: dt.datetime,
    *,
    job_label: str,
    model: str,
    reset_iso: str,
    clock: Callable[[], str | dt.datetime],
    sleep: Callable[[float], None],
    save: Callable[[Path, RunState], object] | None,
) -> tuple[bool, dt.datetime]:
    """Sleep in interruptible ticks until ``reset_dt``; return ``(completed, end_dt)``."""
    slept = 0.0
    persist_fn = save or (lambda *_a, **_kw: None)
    with runner_check.track(
        state,
        run_dir,
        "quota_reset_wait",
        f"Waiting until {reset_iso} for {job_label} quota reset on {model}",
        persist_fn,
        deferred=save is None,
    ):
        while True:
            if (
                state.get("pause_requested")
                or (run_dir / "pause-requested").exists()
                or interventions.stop_now_requested(run_dir)
            ):
                return False, max(_as_utc(clock()), started_dt + dt.timedelta(seconds=slept))
            current_dt = max(_as_utc(clock()), started_dt + dt.timedelta(seconds=slept))
            remaining = (reset_dt - current_dt).total_seconds()
            if remaining <= 0:
                return True, current_dt
            step = min(TICK_SECONDS, remaining)
            sleep(step)
            slept += step


def _record_wait_evidence(
    candidate: RunState,
    *,
    role: str,
    stage_name: str | None,
    attempt_id: str | None,
    target: dict,
    started_iso: str,
    finished_iso: str,
    waited_seconds: float,
) -> None:
    candidate.setdefault("user_events", []).append(
        {
            "kind": KIND,
            "actor": "runner",
            "at": finished_iso,
            "started_at": started_iso,
            "quota_reset_cleared_at": finished_iso,
            "role": role,
            "stage": stage_name,
            "attempt_id": attempt_id,
            "tool": target["tool"],
            "account_key": target["account_key"],
            "model": target["model"],
            "reset_at": target["reset_at"],
            "wait_seconds": round(waited_seconds, 3),
        }
    )
    efficiency.record_observation(
        candidate,
        event_id=f"quota_reset_wait:{attempt_id or stage_name or role}:{target['reset_at']}",
        kind="activity",
        category="waiting",
        provenance={
            "phase": "quota_reset_wait",
            "role": role,
            "tool": target["tool"],
            "model": target["model"],
            "reset_at": target["reset_at"],
            "wait_seconds": round(waited_seconds, 3),
        },
        attempt_id=attempt_id,
        started_at=started_iso,
        finished_at=finished_iso,
    )


def recover_stage(
    runtime,
    state: RunState,
    run_dir,
    workspace,
    stopped: dict,
    dead: str,
    *,
    planning_stages: frozenset[str],
    guard_recovery_budget: Callable[[object, RunState, RunState], bool],
    clock: Callable[[], str | dt.datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
    which: Callable[[str], str | None] | None = None,
    resolve=None,
) -> bool:
    """Wait for the earliest valid subscription quota reset and retry a stopped stage."""
    run_path = Path(run_dir)
    if state.get("pause_requested") or (run_path / "pause-requested").exists():
        return False
    role = stopped["role"]
    clock_fn = clock or getattr(runtime, "now", None) or util.now
    sleep_fn = sleep or getattr(runtime, "sleep", None) or util.sleep
    now_raw = clock_fn()
    target = choose_wait_target(
        runtime,
        state,
        workspace,
        role,
        dead,
        events_path=stopped.get("events"),
        now=now_raw,
        which=which,
        resolve=resolve,
    )
    if target is None:
        return False
    candidate = copy.deepcopy(state)
    if not guard_recovery_budget(runtime, state, candidate):
        return False
    started_dt = _as_utc(now_raw)
    started_iso = _format_iso(started_dt)
    job_label = quota_route.roles.screen_name(stopped.get("stage") or role, state)
    completed, finished_dt = _sleep_until_reset(
        state,
        run_path,
        target["reset_dt"],
        started_dt,
        job_label=job_label,
        model=target["model"],
        reset_iso=target["reset_at"],
        clock=clock_fn,
        sleep=sleep_fn,
        save=getattr(runtime, "write_json", None),
    )
    if not completed:
        return False
    finished_iso = _format_iso(finished_dt)
    waited = max(0.0, (finished_dt - started_dt).total_seconds())
    _record_wait_evidence(
        candidate,
        role=role,
        stage_name=stopped.get("stage"),
        attempt_id=stopped.get("attempt_id"),
        target=target,
        started_iso=started_iso,
        finished_iso=finished_iso,
        waited_seconds=waited,
    )
    current_tool = route_backend.provider(candidate.get("settings") or {}, role)
    current_model = (((candidate.get("settings") or {}).get("roles") or {}).get(role) or {}).get("model")
    if (target["tool"], target["model"]) != (current_tool, current_model):
        quota_route.assign(
            candidate,
            role,
            target["model"],
            at=finished_iso,
            via="quota_reset_wait",
            attempt=stopped,
            current=dead,
            actor="runner",
            tool=target["binding"],
        )
    if independence.violations(candidate["settings"]):
        return False
    runtime.abandon_stage(candidate, run_path, Path(workspace), stopped["attempt_id"], actor="runner")
    phase = state.get("phase") or "IMPLEMENTING"
    if phase == "REPORT_REPAIR" and "pending_report_repair" not in candidate:
        phase = "PLANNING" if candidate.get("next_stage") in planning_stages else "IMPLEMENTING"
    run_status.running(candidate, phase)
    runtime.write_json(run_path / "state.json", candidate)
    cast(dict, state).clear()
    state.update(candidate)
    print(
        f"{job_label}: waited {round(waited)}s until {target['reset_at']} for quota reset on "
        f"{target['tool']}:{target['model']}; retrying without asking",
        flush=True,
    )
    return True


def recover_job(
    owner_runtime,
    state: RunState,
    run_dir,
    workspace,
    failure: dict,
    role: str,
    dead: str,
    *,
    reroute,
    guard_recovery_budget: Callable[[object, RunState, RunState], bool],
    clock: Callable[[], str | dt.datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
    which: Callable[[str], str | None] | None = None,
    resolve=None,
) -> bool:
    """Wait for the earliest valid subscription quota reset and authorize one exact workflow-job retry."""
    run_path = Path(run_dir)
    if state.get("pause_requested") or (run_path / "pause-requested").exists():
        return False
    clock_fn = clock or getattr(owner_runtime, "now", None) or util.now
    sleep_fn = sleep or getattr(owner_runtime, "sleep", None) or util.sleep
    now_raw = clock_fn()
    events_path = (state.get("recovery_context") or {}).get("events")
    target = choose_wait_target(
        owner_runtime,
        state,
        workspace,
        role,
        dead,
        events_path=events_path,
        fallback_text=str(failure.get("reason") or ""),
        now=now_raw,
        which=which,
        resolve=resolve,
    )
    if target is None:
        return False
    candidate = copy.deepcopy(state)
    if not guard_recovery_budget(owner_runtime, state, candidate):
        return False
    started_dt = _as_utc(now_raw)
    started_iso = _format_iso(started_dt)
    stage_name = failure["stage"]
    job_label = quota_route.roles.screen_name(stage_name, state)
    completed, finished_dt = _sleep_until_reset(
        state,
        run_path,
        target["reset_dt"],
        started_dt,
        job_label=job_label,
        model=target["model"],
        reset_iso=target["reset_at"],
        clock=clock_fn,
        sleep=sleep_fn,
        save=getattr(owner_runtime, "write_json", None),
    )
    if not completed:
        return False
    finished_iso = _format_iso(finished_dt)
    waited = max(0.0, (finished_dt - started_dt).total_seconds())
    _record_wait_evidence(
        candidate,
        role=role,
        stage_name=stage_name,
        attempt_id=failure.get("attempt_id"),
        target=target,
        started_iso=started_iso,
        finished_iso=finished_iso,
        waited_seconds=waited,
    )
    current_tool = route_backend.provider(candidate.get("settings") or {}, role)
    current_model = (((candidate.get("settings") or {}).get("roles") or {}).get(role) or {}).get("model")
    if (target["tool"], target["model"]) != (current_tool, current_model):
        attempt_info = {
            "role": role,
            "stage": stage_name,
            "attempt_id": failure.get("attempt_id"),
            "pause_status": quota_route.QUOTA_STATUS,
            "events": events_path,
        }
        primary_event = quota_route.assign(
            candidate,
            role,
            target["model"],
            at=finished_iso,
            via="quota_reset_wait",
            attempt=attempt_info,
            current=dead,
            actor="runner",
            tool=target["binding"],
        )
        if independence.violations(candidate["settings"]):
            return False
        try:
            token = reroute(owner_runtime, candidate, run_dir, workspace, copy.deepcopy(primary_event))
        except ValueError:
            return False
    else:
        token = candidate["job_failure"]["job_retry_token"]
    candidate["job_retry_authorization"] = {"token": token, "stage": stage_name, "consumed": False}
    run_status.running(candidate, "EXECUTING", next_stage=stage_name)
    cast(dict, state).clear()
    state.update(candidate)
    print(
        f"{job_label}: waited {round(waited)}s until {target['reset_at']} for quota reset on "
        f"{target['tool']}:{target['model']}; retrying without asking",
        flush=True,
    )
    return True
