"""One cheap same-session serialization correction before a full report repair.

A completed response rejected only because its final message is not JSON still
holds the whole answer; the model mis-serialized it. Before spending a
fresh-session report repair (whose handoff re-sends the rejected report and
checklists), resume the attempt's own session once and ask for the report
re-emitted as JSON alone: a few hundred prompt tokens instead of a full
stage round trip.

The correction does not consume a repair attempt. A correction that fails to
parse or validate flows through the normal rejection path, so the next attempt
is the unchanged full repair with its whole budget. Bounded to one correction
per rejection by the first-attempt gate; eligibility is narrow: the recorded
error exactly the format error, an OpenCode-events stage that ran in a session
thread, and a session-capable non-joint stage. A final message that was only a
shell command (autocode_cmd_only_report, issue #512) is the same kind of slip with
nothing to re-serialize: it gets the same one correction, with its own targeted
instruction, on any session-capable transport (OpenCode events or Codex) and for
planning stages too, whose Plan Reviewer is where it was seen. A session is resumed
only on the route that started it. Kilo restricted launches always start fresh, so
they skip this reminder and receive the complete report/schema repair handoff.

On a provider whose resumed correction keeps the stage's tools (``RESUMED_CORRECTION_READS_CACHE``, Claude
Code), any refusal of a completed report gets this one correction, planning stages included: the request reads
the stage's cached conversation and adds only the refusal, bounded to ``REFUSAL_BYTES``. A fresh full repair on
Claude re-sent 58k to 81k tokens at the cache-write price; across 113 saved repairs that was $39.98 of $311.
Runtime services are passed in; this module
imports nothing from the runner.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_prompts as prompts


import json
from pathlib import Path

try:
    from . import autocode_cmd_only_report as cmd_only
    from . import autocode_controller_isolation as controller_isolation
    from . import autocode_format_rejection as format_rejection_mod
    from . import autocode_leaked_markup_report as leaked_markup
    from . import autocode_providers as providers
    from . import autocode_session_rotation as session_rotation
    from . import autocode_stuck_repair_context as stuck_repair_context
    from . import autocode_support as support
    from . import autocode_tool_containment as tool_containment
    from .autocode_report_bounds import MAX_REPORT_BYTES
    from .autocode_run_records import stage_completed, stage_supports_sessions
except ImportError:
    import autocode_cmd_only_report as cmd_only
    import autocode_controller_isolation as controller_isolation
    import autocode_format_rejection as format_rejection_mod
    import autocode_leaked_markup_report as leaked_markup
    import autocode_providers as providers
    import autocode_session_rotation as session_rotation
    import autocode_stuck_repair_context as stuck_repair_context
    import autocode_support as support
    import autocode_tool_containment as tool_containment
    from autocode_report_bounds import MAX_REPORT_BYTES
    from autocode_run_records import stage_completed, stage_supports_sessions

FORMAT_ERROR = "OpenCode final message is not a JSON report"


def event_thread_id(jsonl: Path) -> str | None:
    for event in support.events(jsonl):
        if event.get("type") == "thread.started" and event.get("thread_id"):
            return str(event["thread_id"])
    return None


def session_for(state: RunState, pending, route_role=None) -> str | None:
    """The original attempt's session thread, when a format-only correction run on ``route_role``
    (the route the correction launches on; the original's own when not given) applies."""
    original = pending.get("original") or {}
    error = pending.get("error") or original.get("rejection_reason") or ""
    if pending.get("attempts") or pending.get("correction_attempted"):
        return None
    if cmd_only.matches(error) or leaked_markup.matches(error):
        if original.get("engine") not in ("opencode", "codex"):
            return None
    elif refusal_correction(state, original, route_role):
        # Only a completed report the model can correct in place: a cut-off, budget-stopped or empty answer
        # gets the full repair, whose handoff carries what is missing.
        if (
            not error.strip()
            or not stage_completed(state, original)
            or original.get("truncated")
            or original.get("truncated_output")
            or original.get("first_reply_budget")
            or pending.get("first_reply_budget")
        ):
            return None
    elif (
        original.get("engine") != "opencode"
        or not format_rejection_mod.is_format_rejection(error)
        or original.get("planning")
    ):
        return None
    if not stage_supports_sessions(state, original) or not same_route(state, original, route_role):
        return None
    settings = state.get("settings") or {}
    role = route_role or original.get("route_role") or original.get("role")
    route = (settings.get("roles") or {}).get(role) or {}
    provider = original.get("provider") or route.get("provider") or settings.get("provider")
    if original.get("engine") == "opencode" and provider and providers.kilo_connection(provider):
        # A Kilo restricted launch strips its session, so a correction resumes only a contained stage whose
        # own shell can be locked (locked_boundary_eligible): the same tools and shell keep the cached prefix.
        if not locked_boundary_eligible(state, original, route_role):
            return None
        if (
            not stage_completed(state, original)
            or original.get("truncated")
            or original.get("truncated_output")
            or original.get("first_reply_budget")
            or pending.get("first_reply_budget")
        ):
            return None
    thread = event_thread_id(Path(original["events"]))
    if thread and session_rotation.session_reached(state, thread):
        # #4094: the session this reminder would resume already carries the rotation threshold's
        # reported input. Leave the report intact for the full repair, which starts fresh on that
        # same bound instead of growing the conversation once more.
        return None
    return thread


def locked_boundary_eligible(state: RunState, original, route_role=None) -> bool:
    """Whether this attempt's contained OpenCode or Kilo session can be resumed for one report correction.

    The stage ran inside the kernel tool boundary with its own shell, and that shell can still be locked so
    the correction runs no command (autocode_tool_containment.lock_for_report_correction). Resuming with the
    stage's tools and shell path keeps the provider's cached conversation. Recorded replay, native role
    isolation and an uncontained or tool-free stage never qualify.
    """
    settings = state.get("settings") or {}
    if settings.get("replay_recording") or original.get("engine") != "opencode" or not original.get("command"):
        return False
    if original.get("native_role_isolation") or original.get("uncontained_tools"):
        return False
    role = route_role or original.get("route_role") or original.get("role")
    route = (settings.get("roles") or {}).get(role) or {}
    provider = original.get("provider") or route.get("provider") or settings.get("provider")
    if provider not in (None, "opencode") and not providers.kilo_connection(provider):
        return False
    boundary = original.get("tool_containment")
    if not isinstance(boundary, dict) or not tool_containment.can_lock_for_report_correction(boundary):
        return False
    # Requirements-only discussion inside AutoCode's own checkout keeps every provider tool disabled, a repair included.
    workspace = boundary.get("workspace")
    return not (workspace and controller_isolation.local_requirements(Path(workspace), state))


def locked_boundary(state: RunState, session, *, report_only=False, native=None) -> dict | None:
    """The boundary to lock for the one same-session correction now launching on ``session``, else None."""
    pending = state.get("pending_report_repair")
    if not report_only or not session or native is not None or not isinstance(pending, dict):
        return None
    original = pending.get("original")
    if (
        not isinstance(original, dict)
        or pending.get("correction_attempted") is not True
        or pending.get("attempts")
        or pending.get("correction_failed")
        or not original.get("events")
        or not Path(original["events"]).is_file()
        or event_thread_id(Path(original["events"])) != session
    ):
        return None
    if not locked_boundary_eligible(state, original, original.get("route_role") or original.get("role")):
        return None
    return original["tool_containment"]


def refusal_correction(state: RunState, original, route_role=None) -> bool:
    """Whether any refusal of this attempt's report gets the one same-session correction: its provider's
    resumed correction keeps the stage's tools and so reads the stage's cached conversation
    (``RESUMED_CORRECTION_READS_CACHE``, Claude Code; or a contained OpenCode or Kilo stage, whose own shell is
    locked for the correction). The correction then costs the refusal and the corrected
    report, where a full repair sends the whole handoff again with no cache."""
    if original.get("engine") != "opencode" or not original.get("command"):
        return False
    if locked_boundary_eligible(state, original, route_role):
        return True
    settings = state.get("settings") or {}
    role = route_role or original.get("route_role") or original.get("role")
    route = (settings.get("roles") or {}).get(role) or {}
    provider = original.get("provider") or route.get("provider") or settings.get("provider")
    try:
        adapter = providers.resolve(provider) if provider else None
    except Exception:
        adapter = None
    return bool(getattr(adapter, "RESUMED_CORRECTION_READS_CACHE", False))


def same_route(state: RunState, original, route_role=None) -> bool:
    """Whether the correction, run on ``route_role``'s saved route, would use the route (engine,
    provider, model, effort) that started the session. A Plan Reviewer attempt that ran on its one-use
    fallback (autocode_reviewer_fallback) recorded another role's route, which the correction never
    runs on. A record saved before routes were recorded is taken as unchanged."""
    launched = original.get("launch_route")
    if not isinstance(launched, dict):
        return True
    role = route_role or original.get("route_role") or original["role"]
    route = (state.get("settings", {}).get("roles") or {}).get(role)
    return isinstance(route, dict) and launched == {key: route.get(key) for key in launched}


def repair_session(state: RunState, pending, route_role=None, *, native=None) -> tuple[str | None, str | None]:
    """Return ``(session_id, None)`` to resume for a tools-off report repair, or ``(None, reason)``."""
    original = pending.get("original") or {}
    if native is not None or original.get("native_role_isolation"):
        return None, "native_role_isolation"
    settings = state.get("settings") or {}
    if settings.get("replay_recording"):
        try:
            from . import autocode_replay_transport as replay_transport
        except ImportError:
            import autocode_replay_transport as replay_transport
        tape = replay_transport.selected(settings)
        consumed = sum(isinstance(row.get("replay"), dict) for row in state.get("stages", []))
        dispatches = tape.document.get("dispatches") or []
        if not (0 <= consumed < len(dispatches)) or (dispatches[consumed].get("session") or {}).get("kind") != "resume":
            return None, "replay_fresh_dispatch"
    role = route_role or original.get("route_role") or original.get("role")
    route = (settings.get("roles") or {}).get(role) or {}
    provider = original.get("provider") or route.get("provider") or settings.get("provider")
    if original.get("engine") == "opencode" and provider and providers.kilo_connection(provider):
        return None, "kilo_restricted_stage"
    if original.get("engine") not in (None, "opencode", "codex") or not stage_supports_sessions(state, original):
        return None, "sessionless_route"
    if original.get("engine") == "opencode" and provider not in (None, "opencode"):
        try:
            adapter = providers.resolve(provider)
        except Exception:
            adapter = None
        if adapter is None or not getattr(adapter, "SUPPORTS_SESSIONS", False):
            return None, "sessionless_route"
        if not getattr(adapter, "SUPPORTS_REPORT_RECOVERY", False):
            return None, "provider_without_report_recovery"
        if not getattr(adapter, "RESUME_REPORT_REPAIR", True) and not settings.get("replay_recording"):
            # The provider's tools-off repair cannot reuse the stage's cached conversation, so resuming
            # re-sends that whole conversation at full price beside a handoff that already carries the
            # rejected report and its refusals (Claude Code: providers/claude.py RESUME_REPORT_REPAIR).
            return None, "uncached_repair_resume"
    if not same_route(state, original, route_role):
        return None, "route_changed"
    latest = pending.get("latest_rejected")
    if pending.get("first_reply_budget") or original.get("first_reply_budget"):
        return None, "budget_stopped_attempt"
    if (
        original.get("truncated")
        or original.get("truncated_output")
        or (isinstance(latest, dict) and (latest.get("truncated") or latest.get("truncated_output")))
    ):
        return None, "truncated_attempt"
    if not stage_completed(state, original) or (isinstance(latest, dict) and not stage_completed(state, latest)):
        return None, "incomplete_attempt"
    if pending.get("correction_failed"):
        return None, "correction_failed"
    stages = state.get("stages", [])
    indices = [i for i, row in enumerate(stages) if row.get("events") == original.get("events")]
    if len(indices) == 1:
        for row in stages[indices[0] + 1 :]:
            if (
                row.get("report_only")
                and row.get("iteration") == original.get("iteration")
                and row.get("original_stage", str(row.get("stage", "")).removesuffix("_report_repair"))
                == original.get("stage")
                and (row.get("timed_out") or row.get("abandoned") or not stage_completed(state, row))
            ):
                return None, "timed_out_prior_repair"
    events_path = Path(original["events"]) if original.get("events") else None
    thread = event_thread_id(events_path) if events_path and events_path.is_file() else None
    if not thread:
        return None, "missing_session_thread"
    if session_rotation.session_reached(state, thread):
        # #4094: every repair resumes this one thread, so its provider-side conversation grows by
        # the rejected report, the refusal and the new attempt each round while the repair prompt
        # stays bounded. Once the input reported on that thread reaches the threshold
        # rotate_if_needed rotates on (#1939), the repair starts fresh: the bounded handoff carries
        # the rejected report and the exact refusals, and the request cannot overflow the window.
        return None, "session_rotation_threshold"
    return thread, None


def record_repair_session(record, session: str | None, fresh_reason: str | None) -> None:
    """Record on the repair attempt record whether its provider session was resumed or started fresh."""
    if not isinstance(record, dict):
        return
    actual = record.get("expected_session") if "expected_session" in record else session
    if actual:
        record["repair_session_mode"] = "resumed"
        record.pop("repair_fresh_reason", None)
    else:
        record["repair_session_mode"] = "fresh"
        record["repair_fresh_reason"] = fresh_reason or record.get("fresh_session_reason") or "fresh_session"


REFUSAL_BYTES = 8000
SNIPPET_RADIUS = 80


def _syntax_diagnostic(original: dict | None) -> str:
    """Return exact line/column/position and ~160-char snippet when saved raw output fails json.loads."""
    if not isinstance(original, dict):
        return ""
    paths: list[Path] = []
    if isinstance(original.get("response_text"), str) and original["response_text"]:
        paths.append(Path(original["response_text"]))
    if isinstance(original.get("output"), str) and original["output"]:
        out = Path(original["output"])
        sibling = out.with_suffix(".response.txt")
        if sibling not in paths:
            paths.append(sibling)
        if out not in paths:
            paths.append(out)
    for path in paths:
        try:
            if not path.is_file() or path.stat().st_size > MAX_REPORT_BYTES:
                continue
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not raw.strip():
            continue
        try:
            json.loads(raw)
        except json.JSONDecodeError as err:
            start = max(0, err.pos - SNIPPET_RADIUS)
            end = min(len(raw), err.pos + SNIPPET_RADIUS)
            snippet = raw[start : err.pos] + "<<<HERE>>>" + raw[err.pos : end]
            return (
                f"JSON syntax error at line {err.lineno}, column {err.colno}, position {err.pos}: {err.msg}.\n"
                f"Snippet around position {err.pos} (<<<HERE>>> marks the parser failure offset):\n"
                f"{json.dumps(snippet, ensure_ascii=False)}\n"
                "Fix the syntax error at that offset and re-emit the complete JSON report without adding or removing fields."
            )
        return ""
    return ""


def prompt(error: str, *, refusal: bool = False, guidance: str = "", original: dict | None = None) -> str:
    diagnostic = ""
    if cmd_only.matches(error):
        text = cmd_only.CORRECTION
    elif leaked_markup.matches(error):
        text = leaked_markup.CORRECTION
    elif refusal and not format_rejection_mod.is_format_rejection(error):
        # The whole reason, bounded: a refusal names fields, ids and lines the correction must change.
        reason = error.encode("utf-8")[:REFUSAL_BYTES].decode("utf-8", "ignore")
        text = (
            prompts.get("fragments/format-correction/refusal.md")
            + reason
            + prompts.get("fragments/format-correction/refusal-02.md")
        )
        diagnostic = _syntax_diagnostic(original)
    else:
        text = (
            prompts.get("fragments/format-correction/prompt-02.md")
            + error[:200]
            + prompts.get("fragments/format-correction/prompt.md")
        )
        diagnostic = _syntax_diagnostic(original)
    parts = [text]
    if diagnostic:
        parts.append(diagnostic)
    extra = guidance.strip() if isinstance(guidance, str) else ""
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


def execute(runtime, state: RunState, run_dir, workspace) -> bool:
    """Run the one correction turn; True when it ran at all. Any failure falls back to the full repair."""
    pending = state.get("pending_report_repair") or {}
    original = pending.get("original") or {}
    role = original.get("role")
    stage = original.get("stage")
    # The route this correction launches on, which must be the one that started the session.
    route_role = runtime.planning.route_for(state, stage, role) if role and stage else None
    thread = session_for(state, pending, route_role)
    if not thread:
        return False
    pending["correction_attempted"] = True  # one shot per rejection, surviving restarts
    state.update({"phase": "REPORT_REPAIR"})
    runtime.write_json(run_dir / "state.json", state)
    guidance = stuck_repair_context.guidance(state, stage) if isinstance(stage, str) and stage else ""
    try:
        value, record = runtime.run_role(
            role=role,
            prompt=prompt(
                pending.get("error") or "",
                refusal=refusal_correction(state, original, route_role),
                guidance=guidance,
                original=original,
            ),
            sandbox="read-only",
            workspace=workspace,
            run_dir=run_dir,
            state=state,
            schema=Path(original["schema"]),
            model=state["settings"]["roles"][route_role]["model"],
            allow_write=False,
            dry_run=False,
            report_only=True,
            resume_session=thread,
        )
    except BaseException:
        pending["correction_failed"] = True
        active = state.get("active_stage")
        if isinstance(active, dict) and active.get("report_only"):
            record_repair_session(active, thread, None)
        if (Path(run_dir) / "state.json").is_file():
            runtime.write_json(Path(run_dir) / "state.json", state)
        raise
    record_repair_session(record, thread, None)
    runtime.account_stage(state, record)
    runtime.accept_repaired_report(state, run_dir, workspace, value, record)
    return True
