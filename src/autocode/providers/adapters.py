"""Concrete CLI backend adapters for all 6 owner-approved AutoCode providers.

Implements ``ProviderBackend`` (and ``CheckerModelPolicy`` where applicable) for:
1. ``claude``   — Claude Code (subscription-only ``claude -p``)
2. ``codex``    — Codex CLI (ChatGPT subscription-only ``codex exec``)
3. ``agy``      — Antigravity CLI (``agy`` headless stream-json)
4. ``gemini``   — Gemini CLI (Google ``oauth-personal`` sign-in)
5. ``opencode`` — OpenCode multi-vendor CLI (``opencode run`` + subscription discovery)
6. ``kilocode`` — Kilo multi-vendor CLI (``kilo run`` + subscription discovery)

Retired ``direct`` / ``autocode`` is intentionally absent and never registered.
Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .custody import (
    ProcessReceipt,
    check_codex_sandbox_version,
    check_safe_report_path,
    codex_sandbox_args,
    run_managed_command,
)
from .env import (
    DENY_GIT_HISTORY_COMMANDS,
    FORBIDDEN_BILLING_ENV,
    PUBLISH_GUARD_COMMANDS,
    bash_publish_denials,
    check_forbidden_billing_env,
    claude_disallowed_publish_rules,
    scrub_env,
    strip_ansi,
    withheld_credential_hint,
    withheld_env_names,
)
from .identity import (
    BackendName,
    BillingKind,
    billing_plan,
    is_non_coding_media_model,
    is_router_model,
)
from .protocol import (
    APPROVED_BACKEND_SPECS,
    AuthRouteSpec,
    BackendRegistry,
    BackendSpec,
    BackendUnavailableError,
    LoginStatus,
    RouteSpec,
    RunRequest,
    RunResult,
    SubscriptionCandidate,
    TransportIdentity,
)

_QUOTA_ERROR_RE = re.compile(
    r"(?:usage limit|rate limit|quota exceeded|weekly cap|out of quota|too many requests|"
    r"http(?:/\d+(?:\.\d+)?\s+|[/\s]*)429\b|(?:status|error|code)(?:[\s_]*code)?[\"']?\s*[:=]\s*[\"']?429\b|"
    r"error\s+429\b|\b429\s+too\s+many|"
    r"resource_exhausted|hit your limit|credit balance|insufficient_quota)",
    re.IGNORECASE,
)
_AUTH_ERROR_RE = re.compile(
    r"(?:not signed in|not logged in|signed out|login required|re-?authenticate|authentication_?error|"
    r"authentication failed|invalid_grant|token expired|expired token|no connected login|"
    r"no connected auth route|no saved oauth_creds|no chatgpt login|not a first-party subscription|"
    r"is not installed on path|returned no signed-in models|"
    r"unauthorized|http(?:/\d+(?:\.\d+)?\s+|[/\s]*)401\b|"
    r"(?:status|error|code)(?:[\s_]*code)?[\"']?\s*[:=]\s*[\"']?401\b|error\s+401\b|"
    r"身份验证失败|\\u8eab\\u4efd\\u9a8c\\u8bc1\\u5931\\u8d25)",
    re.IGNORECASE,
)
_AUTH_LIST_ROW_RE = re.compile(r"^\s*[●•]\s+(.+?)\s+(\S+)\s*$", re.MULTILINE)
_AGY_GEMINI_MODEL_RE = re.compile(r"^gemini-(\d+(?:\.\d+)*)-([a-z0-9._-]+)$")
_AGY_EFFORT_SUFFIX_RE = re.compile(r"^(.+)-(low|medium|high|xhigh|max)$")
_AGY_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]*$")
_AGY_EFFORT_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4}
_AGY_TIER_RANK: dict[str, int] = {
    "neon": 5,
    "ultra": 4,
    "carbon": 4,
    "pro": 3,
    "argon": 3,
    "hydrogen": 2,
    "flash": 1,
    "lite": 0,
}
_GEMINI_PRO_RE = re.compile(r"^gemini-(\d+(?:\.\d+)*)-pro(?:-preview[\w.-]*)?$")
_GEMINI_GEN_RE = re.compile(r"^gemini-(\d+(?:\.\d+)*)-")
_FENCED_JSON_RE = re.compile(r"\A```[A-Za-z0-9_-]*\s*\n(.*?)\n```\Z", re.DOTALL)
_CHECKING_ROLES: tuple[str, ...] = ("plan_reviewer", "tester", "completion", "verifier")
_AGY_READONLY_DENY: tuple[str, ...] = (
    "command(*)",
    "write_file(*)",
    "edit_file(*)",
    "write_to_file(*)",
    "replace_file_content(*)",
    "multi_replace_file_content(*)",
    "sed_file(*)",
    "notebook_edit(*)",
)
_CLAUDE_READONLY_TOOLS: tuple[str, ...] = ("Edit", "Write", "NotebookEdit")
_CLAUDE_SUBSCRIPTION_METHODS: frozenset[str] = frozenset({"claude.ai", "oauth_token", "claude_subscription"})

# Declared Codex ChatGPT subscription auth route (matching tools/providers/configs/codex.toml).
CODEX_AUTH_ROUTE = AuthRouteSpec(
    models_prefix="gpt-",
    name="ChatGPT",
    pattern=r"(?m)^Logged in using (ChatGPT)\b",
    expect=("ChatGPT",),
    billing="subscription",
)

# Declared Kilo auth routes (matching tools/providers/configs/kilocode.toml).
KILO_AUTH_ROUTES: tuple[AuthRouteSpec, ...] = (
    AuthRouteSpec(
        models_prefix="openai/",
        name="OpenAI",
        pattern=r"^\s*[●•]\s+OpenAI\s+(\S+)\s*$",
        expect=("oauth", "api"),
        billing={"oauth": "subscription", "api": "pay per token"},
    ),
    AuthRouteSpec(
        models_prefix="alibaba-token-plan/",
        name="Alibaba Token Plan",
        pattern=r"^\s*[●•]\s+Alibaba Token Plan\s+(\S+)\s*$",
        expect=("api",),
        billing="subscription",
    ),
    AuthRouteSpec(
        models_prefix="xiaomi-token-plan-sgp/",
        name="Xiaomi Token Plan (Singapore)",
        pattern=r"^\s*[●•]\s+Xiaomi Token Plan \(Singapore\)\s+(\S+)\s*$",
        expect=("api",),
        billing="subscription",
    ),
    AuthRouteSpec(
        models_prefix="zai-coding-plan/",
        name="Z.AI Coding Plan",
        pattern=r"^\s*[●•]\s+Z\.AI Coding Plan\s+(\S+)\s*$",
        expect=("api",),
        billing="subscription",
    ),
    AuthRouteSpec(
        models_prefix="zhipuai-coding-plan/",
        name="Zhipu AI Coding Plan",
        pattern=r"^\s*[●•]\s+Zhipu AI Coding Plan\s+(\S+)\s*$",
        expect=("api",),
        billing="subscription",
    ),
    AuthRouteSpec(
        models_prefix="kilo/",
        name="Kilo Gateway",
        pattern=r"^\s*[●•]\s+Kilo Gateway\s+(\S+)\s*$",
        expect=("oauth",),
        billing="pay per token",
    ),
    AuthRouteSpec(
        models_prefix="anthropic/",
        name="Anthropic",
        pattern=r"^\s*[●•]\s+Anthropic\s+(\S+)\s*$",
        expect=("api",),
        billing="pay per token",
    ),
)

# OpenCode login display name -> model prefix (for subscription discovery).
OPENCODE_LOGIN_PREFIXES: dict[str, tuple[str, BillingKind | None]] = {
    "OpenAI": ("openai/", None),
    "Z.AI Coding Plan": ("zai-coding-plan/", "subscription"),
    "Zhipu AI Coding Plan": ("zhipuai-coding-plan/", "subscription"),
    "Xiaomi Token Plan (Singapore)": ("xiaomi-token-plan-sgp/", "subscription"),
    "Xiaomi Token Plan": ("mimo-token-plan/", "subscription"),
    "Alibaba Token Plan": ("alibaba-token-plan/", "subscription"),
    "Cursor": ("cursor-acp/", "subscription"),
    "GitHub Copilot": ("github-copilot/", "subscription"),
    "Anthropic": ("anthropic/", "pay per token"),
    "Z.AI": ("zai/", "pay per token"),
    "OpenCode Zen": ("opencode/", "pay per token"),
}


def _gateway_permissions(readonly: bool) -> dict[str, object]:
    if readonly:
        # Shell redirection and delegated tools can write without calling an editor.
        return dict.fromkeys(("bash", "edit", "write", "patch", "task"), "deny")
    return {
        "bash": {
            "*": "allow",
            **bash_publish_denials(),
            **{f"{cmd}*": "deny" for cmd in DENY_GIT_HISTORY_COMMANDS},
        }
    }


_GATEWAY_AGENTS = {"architect": "autocode-architect", "builder": "autocode-builder"}


def _gateway_config(raw: str | None, request: RunRequest) -> str:
    existing: dict[str, Any] = {}
    if raw:
        with contextlib.suppress(ValueError):
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                existing = parsed
    permissions = _gateway_permissions(request.readonly)
    existing["permission"] = permissions
    if request.role == "architect":
        # Each gateway tool round resends the conversation. Bound rounds inside
        # the provider call as well as the controller's separate repair budget.
        existing.setdefault("agent", {})[_GATEWAY_AGENTS["architect"]] = {
            "mode": "primary",
            "description": "Read-only AutoCode planner",
            "steps": 2 if request.report_repair else 5,
            "permission": {"*": "deny"} if request.report_repair else permissions,
            "prompt": (
                "Return one complete AutoCode Architect JSON report immediately without tools. "
                "Use only the supplied context. Start with { and end with }. No commentary. "
                "Do not solve the task. Spend at most a short paragraph of reasoning on structure. "
                "Use concise references to requirements, never restate the brief or generate scripts."
                if request.report_repair
                else "You are the Architect. Your only output is one short JSON plan matching the supplied schema. "
                "Treat the task as requirements for the Builder. Never carry it out or write its deliverables. "
                "Batch relevant excerpts into one read round when available. Return JSON immediately after inspection. "
                "Leave implementation, exhaustive searches, running checks and producing reports to the Builder. "
                "A tool restriction is not a product question. Keep any requested investigation inside the "
                "deliverable's milestone rather than scheduling a separate read-only milestone."
            ),
        }
    elif request.role == "builder":
        existing.setdefault("agent", {})[_GATEWAY_AGENTS["builder"]] = {
            "mode": "primary",
            "description": "AutoCode milestone implementation",
            "steps": 20,
            "permission": permissions,
            "prompt": (
                "You have 20 steps including tool rounds. Batch focused reads, then write the requested files "
                "as soon as you have the necessary evidence. For long artifacts write in sections. "
                "Keep tool output short. Reserve the last steps for focused tests and diff review."
            ),
        }
    return json.dumps(existing, separators=(",", ":"))


def _embed_json_schema_in_prompt(prompt: str, schema_path: Path | None) -> str:
    """Append the JSON schema text for CLIs (opencode/kilo/gemini) without a native schema flag."""
    if schema_path is None or not schema_path.is_file():
        return prompt
    schema_text = schema_path.read_text(encoding="utf-8").strip()
    return (
        f"{prompt.rstrip()}\n\n"
        "REQUIRED JSON OUTPUT SCHEMA (return ONLY one raw JSON object matching this exact schema, "
        "with NO markdown fences and NO extra prose):\n"
        f"{schema_text}\n"
    )


def _sha256_json(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def is_quota_failure(text: str) -> bool:
    """True when CLI output or error text signals a provider quota or rate-limit stop."""
    return bool(_QUOTA_ERROR_RE.search(text or ""))


def is_auth_failure(text: str) -> bool:
    """True when CLI output or error text signals an expired or missing provider login."""
    return bool(_AUTH_ERROR_RE.search(text or ""))


def _format_stream_error(err: object, *, fallback: str = "") -> str:
    """Preserve structured error code/status/type alongside message so quota/auth codes are never lost."""
    if isinstance(err, dict):
        parts: list[str] = []
        code = err.get("code")
        if code is not None and not isinstance(code, bool) and str(code).strip():
            parts.append(f"code={code}")
        status = err.get("status")
        if isinstance(status, str) and status.strip():
            parts.append(f"status={status.strip()}")
        err_type = err.get("type")
        if isinstance(err_type, str) and err_type.strip():
            parts.append(f"type={err_type.strip()}")
        msg = err.get("message")
        if isinstance(msg, str) and msg.strip():
            parts.append(msg.strip())
        nested = err.get("error")
        if nested and not parts:
            return _format_stream_error(nested, fallback=fallback)
        if parts:
            return " ".join(parts)
        return json.dumps(err, sort_keys=True)
    if err:
        return str(err).strip()
    return fallback


def _merge_stream_error(existing: str, candidate: str) -> str:
    """Keep an earlier quota/auth terminal error from being erased by a later generic error."""
    cand = candidate.strip()
    if not cand:
        return existing
    if (
        existing
        and (is_quota_failure(existing) or is_auth_failure(existing))
        and not (is_quota_failure(cand) or is_auth_failure(cand))
    ):
        return existing
    return cand


def _non_neg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _finite_float(value: object) -> float | None:
    if type(value) is bool or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _unwrap_fenced_json(text: str) -> str:
    stripped = text.strip()
    match = _FENCED_JSON_RE.match(stripped)
    if not match:
        return stripped
    inner = match.group(1).strip()
    if inner.startswith("{"):
        try:
            parsed = json.loads(inner)
        except ValueError:
            return stripped
        if isinstance(parsed, dict):
            return inner
    return stripped


def sanitize_gemini_schema(node: Any) -> Any:
    """Strip empty-string ``enum`` values for Gemini's function-declaration schema validator."""
    if isinstance(node, list):
        return [sanitize_gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {str(key): sanitize_gemini_schema(val) for key, val in node.items()}
    enum = out.get("enum")
    if isinstance(enum, list) and any(item == "" for item in enum):
        out.pop("enum")
        non_empty = [str(item) for item in enum if item != ""]
        note = (
            'Must be "" (empty string) or one of: ' + ", ".join(non_empty) + "."
            if non_empty
            else 'Must be an empty string ("").'
        )
        prior = out.get("description")
        out["description"] = f"{prior} {note}".strip() if isinstance(prior, str) and prior.strip() else note
    return out


def _write_atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text if text.endswith("\n") else text + "\n")
        os.replace(tmp_name, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def parse_jsonl_usage(text: str) -> tuple[int, int, int, float | None]:
    """Extract ``(input_tokens, output_tokens, cached_tokens, cost_usd)`` across all 6 CLI JSONL formats."""
    input_tokens = 0
    output_tokens = 0
    cached_tokens = 0
    cost_total: float | None = None

    # Track Claude terminal result vs intermediate assistant usage separately so terminal usage wins (no double count).
    claude_terminal: tuple[int, int, int] | None = None
    claude_assistant_in = 0
    claude_assistant_out = 0
    claude_assistant_cache = 0
    saw_claude_assistant = False

    def _claude_usage_tuple(usage: Mapping[str, Any]) -> tuple[int, int, int]:
        fresh = _non_neg_int(usage.get("input_tokens")) or 0
        cache_create = _non_neg_int(usage.get("cache_creation_input_tokens")) or 0
        cache_read = _non_neg_int(usage.get("cache_read_input_tokens")) or 0
        out = _non_neg_int(usage.get("output_tokens")) or 0
        return fresh + cache_create + cache_read, out, cache_read

    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue

        # 1. Antigravity CLI (`{"event": "result", "result": {"usage": {"input_tokens": fresh, "cache_read_tokens": cached, ...}}}`).
        if obj.get("event") == "result" and isinstance(obj.get("result"), dict):
            agy_usage = obj["result"].get("usage")
            if isinstance(agy_usage, dict):
                fresh = _non_neg_int(agy_usage.get("input_tokens"))
                cached = _non_neg_int(agy_usage.get("cache_read_tokens"))
                out = _non_neg_int(agy_usage.get("output_tokens"))
                if fresh is not None:
                    input_tokens += fresh + (cached or 0)
                if cached is not None:
                    cached_tokens += cached
                if out is not None:
                    output_tokens += out
            for source in (obj["result"], agy_usage, obj):
                if isinstance(source, dict):
                    cost_val = _finite_float(source.get("total_cost_usd", source.get("cost_usd")))
                    if cost_val is not None and cost_val >= 0:
                        cost_total = cost_val
                        break
            continue

        # 2. Gemini CLI (`{"type": "result", "stats": {"input_tokens": N, "cached": C, "output_tokens": O}}`).
        stats = obj.get("stats")
        if obj.get("type") == "result" and isinstance(stats, dict):
            in_tok = _non_neg_int(stats.get("input_tokens"))
            out_tok = _non_neg_int(stats.get("output_tokens"))
            cache_tok = _non_neg_int(stats.get("cached"))
            if in_tok is not None:
                input_tokens += in_tok
            if out_tok is not None:
                output_tokens += out_tok
            if cache_tok is not None:
                cached_tokens += cache_tok
            continue

        # 3. OpenCode / Kilo (`{"type": "step_finish", "part": {"tokens": {"input": N, "output": O, "cache": {"read": C}}, "cost": ...}}`).
        part = obj.get("part")
        if obj.get("type") == "step_finish" and isinstance(part, dict):
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                in_tok = _non_neg_int(tokens.get("input"))
                out_tok = _non_neg_int(tokens.get("output"))
                cache = tokens.get("cache")
                cache_tok = _non_neg_int(cache.get("read")) if isinstance(cache, dict) else None
                # Gateway usage splits cache writes from fresh input and reasoning from visible output.
                written = _non_neg_int(cache.get("write")) if isinstance(cache, dict) else None
                input_tokens += (in_tok or 0) + (cache_tok or 0) + (written or 0)
                output_tokens += (out_tok or 0) + (_non_neg_int(tokens.get("reasoning")) or 0)
                if cache_tok is not None:
                    cached_tokens += cache_tok
            part_cost = _finite_float(part.get("cost"))
            if part_cost is not None:
                cost_total = part_cost if cost_total is None else cost_total + part_cost
            continue

        # 4. Claude Code (`type == "assistant"` nested `message.usage` vs terminal `type == "result"` `usage`).
        kind = obj.get("type")
        if kind == "assistant":
            msg = obj.get("message")
            msg_usage = msg.get("usage") if isinstance(msg, dict) else obj.get("usage")
            if isinstance(msg_usage, dict):
                c_in, c_out, c_cache = _claude_usage_tuple(msg_usage)
                claude_assistant_in += c_in
                claude_assistant_out += c_out
                claude_assistant_cache += c_cache
                saw_claude_assistant = True
            continue
        if kind == "result" and isinstance(obj.get("usage"), dict):
            claude_terminal = _claude_usage_tuple(obj["usage"])
            cost_val = _finite_float(obj.get("total_cost_usd"))
            if cost_val is None:
                cost_val = _finite_float(obj.get("cost_usd"))
            if cost_val is not None:
                cost_total = cost_val
            continue

        # 5. Codex / generic usage row (`{"usage": {"input_tokens": ..., "output_tokens": ..., "cached_input_tokens": ...}}`).
        usage = obj.get("usage")
        if isinstance(usage, dict):
            if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
                c_in, c_out, c_cache = _claude_usage_tuple(usage)
                input_tokens += c_in
                output_tokens += c_out
                cached_tokens += c_cache
            else:
                in_tok = _non_neg_int(usage.get("input_tokens"))
                out_tok = _non_neg_int(usage.get("output_tokens"))
                cache_tok = _non_neg_int(usage.get("cached_input_tokens"))
                if in_tok is not None:
                    input_tokens += in_tok
                if out_tok is not None:
                    output_tokens += out_tok
                if cache_tok is not None:
                    cached_tokens += cache_tok
        cost_val = _finite_float(obj.get("total_cost_usd"))
        if cost_val is None:
            cost_val = _finite_float(obj.get("cost_usd"))
        if cost_val is not None:
            cost_total = cost_val if cost_total is None else cost_total + cost_val

    if claude_terminal is not None:
        input_tokens += claude_terminal[0]
        output_tokens += claude_terminal[1]
        cached_tokens += claude_terminal[2]
    elif saw_claude_assistant:
        input_tokens += claude_assistant_in
        output_tokens += claude_assistant_out
        cached_tokens += claude_assistant_cache
    return input_tokens, output_tokens, cached_tokens, cost_total


def extract_stream_outcome(text: str) -> tuple[str, str]:
    """Extract ``(final_text, stream_error)`` from JSONL output across all 6 CLI formats."""
    final_text = ""
    stream_error = ""
    agy_deltas: list[str] = []
    gemini_chunks: list[str] = []
    opencode_chunks: list[str] = []

    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue

        # Antigravity CLI stream-json events.
        ev = obj.get("event")
        if ev == "step_update":
            upd = obj.get("step_update")
            if isinstance(upd, dict):
                step_type = upd.get("step_type")
                if step_type == "tool":
                    agy_deltas.clear()
                elif step_type == "agent_response":
                    delta = upd.get("text_delta")
                    if isinstance(delta, str) and delta:
                        agy_deltas.append(delta)
            continue
        if ev == "result" and isinstance(obj.get("result"), dict):
            res = obj["result"]
            status = str(res.get("status") or "").strip().lower()
            err = res.get("error")
            if status and status not in ("success", "ok", "completed"):
                stream_error = _merge_stream_error(
                    stream_error,
                    _format_stream_error(err, fallback=f"Antigravity CLI turn ended with status={status!r}"),
                )
            elif err:
                stream_error = _merge_stream_error(stream_error, _format_stream_error(err))
            structured = res.get("structured_output")
            if isinstance(structured, dict):
                final_text = json.dumps(structured, indent=2, sort_keys=True)
            elif isinstance(res.get("response"), str) and res["response"].strip():
                final_text = res["response"].strip()
            continue
        if ev == "error":
            err = obj.get("error") if obj.get("error") is not None else obj.get("message")
            stream_error = _merge_stream_error(
                stream_error,
                _format_stream_error(err, fallback="Antigravity CLI stream error"),
            )
            continue

        kind = obj.get("type")
        # Codex CLI (`item.completed` agent_message / `turn.failed` / `error`).
        if kind == "item.completed" and isinstance(obj.get("item"), dict):
            item = obj["item"]
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                final_text = item["text"].strip()
        elif kind == "turn.failed":
            stream_error = _merge_stream_error(
                stream_error, _format_stream_error(obj.get("error"), fallback="turn.failed")
            )
        elif kind == "error":
            raw_err: object = obj.get("error")
            if raw_err is None:
                raw_err = {k: v for k, v in obj.items() if k in ("code", "status", "type", "message") and v is not None}
            stream_error = _merge_stream_error(stream_error, _format_stream_error(raw_err, fallback="provider error"))
        # Clear pre-tool commentary buffers so multi-step narration never bleeds into final output.
        elif kind in ("tool_use", "tool_call"):
            gemini_chunks.clear()
            opencode_chunks.clear()
        # Claude Code (`type == "result"` with `structured_output` or `result`).
        elif kind == "result":
            if obj.get("is_error") is True:
                err_src = obj.get("error") if obj.get("error") is not None else obj.get("result")
                stream_error = _merge_stream_error(
                    stream_error, _format_stream_error(err_src, fallback="provider error")
                )
            structured = obj.get("structured_output")
            if isinstance(structured, dict):
                final_text = json.dumps(structured, indent=2, sort_keys=True)
            elif isinstance(obj.get("result"), str) and obj["result"].strip():
                final_text = obj["result"].strip()
            status = str(obj.get("status") or "").strip().lower()
            if status and status not in ("success", "ok", "completed"):
                stream_error = _merge_stream_error(
                    stream_error, _format_stream_error(obj.get("error"), fallback=status)
                )
        # Gemini CLI (`type == "message"`, `role == "assistant"`).
        elif kind == "message" and obj.get("role") == "assistant" and isinstance(obj.get("content"), str):
            gemini_chunks.append(obj["content"])
        # OpenCode / Kilo (`type == "text"`, `part.text`).
        elif kind == "text" and isinstance(obj.get("part"), dict):
            txt = obj["part"].get("text")
            if isinstance(txt, str) and txt:
                opencode_chunks.append(txt)
        # Bare top-level error JSON object without `event` or `type` discriminator.
        elif not ev and not kind and obj.get("error"):
            stream_error = _merge_stream_error(stream_error, _format_stream_error(obj["error"]))

    if not final_text:
        if agy_deltas:
            final_text = "".join(agy_deltas).strip()
        elif gemini_chunks:
            final_text = "".join(gemini_chunks).strip()
        elif opencode_chunks:
            final_text = "".join(opencode_chunks).strip()
    return _unwrap_fenced_json(final_text), stream_error


class _CatalogTimeout(RuntimeError):
    """Discovery timed out before the model was launched."""


class CLIBackendBase:
    """Shared base implementation for concrete CLI provider backends."""

    def __init__(
        self,
        backend_name: BackendName,
        *,
        env: Mapping[str, str] | None = None,
        executable_override: str | None = None,
        probe_timeout: float = 30.0,
    ) -> None:
        self._spec: BackendSpec = APPROVED_BACKEND_SPECS[backend_name]
        self._env_override = dict(env) if env is not None else None
        self._executable_override = executable_override
        self._probe_timeout = probe_timeout

    @property
    def spec(self) -> BackendSpec:
        return self._spec

    @property
    def name(self) -> str:
        return self._spec.name

    @property
    def label(self) -> str:
        return self._spec.label

    @property
    def executable(self) -> str:
        return self._executable_override or self._spec.executable

    @property
    def configured(self) -> bool:
        return self._spec.configured

    @property
    def default_models(self) -> Mapping[str, str]:
        return self._spec.default_models

    @property
    def default_efforts(self) -> Mapping[str, str]:
        return self._spec.default_efforts

    def raw_env(self) -> dict[str, str]:
        return dict(os.environ) if self._env_override is None else dict(self._env_override)

    def child_env(self) -> dict[str, str]:
        """Scrubbed child environment free of credentials, controller tokens, and git redirects."""
        return scrub_env(self.raw_env())

    def resolve_executable(self) -> str:
        """Resolve the CLI executable path via scrubbed ``PATH``; raises ``BackendUnavailableError`` if missing."""
        exe = self.executable
        if Path(exe).is_absolute():
            if os.path.isfile(exe) and os.access(exe, os.X_OK):
                return exe
            raise BackendUnavailableError(f"{self.label} executable not found or not executable: {exe}")
        found = shutil.which(exe, path=self.child_env().get("PATH"))
        if not found:
            raise BackendUnavailableError(f"{self.label} CLI ({exe}) is not installed on PATH")
        return found

    def check_forbidden_env(self, workspace: Path | None = None) -> None:
        """Fail closed if pay-per-token API keys or endpoint overrides would hijack a subscription login."""
        del workspace
        present = check_forbidden_billing_env(self.name, self.raw_env())
        if present:
            raise RuntimeError(
                f"{self.label} refuses forbidden billing environment variable(s): {', '.join(present)}; "
                "unset them to use subscription sign-in. No provider request was launched."
            )

    def _run_probe(
        self,
        args: Sequence[str],
        *,
        workspace: Path | None = None,
        timeout: float | None = None,
    ) -> ProcessReceipt:
        exe = self.resolve_executable()
        try:
            return run_managed_command(
                [exe, *args],
                cwd=workspace,
                env=self.child_env(),
                timeout_seconds=self._probe_timeout if timeout is None else timeout,
            )
        except OSError as error:
            raise BackendUnavailableError(f"{self.label} failed to launch {exe!r}: {error}") from error

    def probe_version(self, workspace: Path | None = None) -> str:
        receipt = self._run_probe(["--version"], workspace=workspace)
        if receipt.timed_out:
            raise BackendUnavailableError(f"{self.label} --version timed out after {self._probe_timeout}s")
        if receipt.exit_code != 0:
            detail = strip_ansi((receipt.stderr or receipt.stdout).strip()).splitlines()[:1]
            reason = detail[0] if detail else f"exit code {receipt.exit_code}"
            raise BackendUnavailableError(f"{self.label} --version failed: {reason}")
        text = strip_ansi((receipt.stdout or receipt.stderr).strip())
        return text.splitlines()[0].strip() if text else ""

    def _policy_fingerprint(self, workspace: Path | None = None) -> Mapping[str, object]:
        return {"backend": self.name, "configured": self.configured}

    def local_settings(self, workspace: Path | None = None) -> TransportIdentity:
        self.check_forbidden_env(workspace)
        exe = self.resolve_executable()
        version = self.probe_version(workspace)
        return TransportIdentity(
            provider=self.name,
            executable=exe,
            version=version,
            config_sha256=_sha256_json(self._policy_fingerprint(workspace)),
            identity_version=2,
        )

    def build_command(self, request: RunRequest) -> list[str]:
        raise NotImplementedError

    def format_stdin(self, request: RunRequest) -> str:
        """Format ``request.prompt`` for this CLI's stdin protocol."""
        return request.prompt

    def _execution_env(self, request: RunRequest) -> dict[str, str]:
        """Scrubbed execution environment for ``request`` (subclasses may layer policy config)."""
        env = self.child_env()
        # Mark active AutoCode stage so child models cannot recursively invoke AutoCode (#4382).
        env["AUTOCODE_STAGE"] = request.role
        # Prevent Python test runs inside Builder/Verifier turns from polluting the worktree with __pycache__.
        env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
        return env

    def _prepare_execution(self, request: RunRequest, temp_dir: Path) -> list[str]:
        """Build argv and stage any per-invocation temporary policy/schema files inside ``temp_dir``."""
        del temp_dir
        return self.build_command(request)

    def run(self, request: RunRequest) -> RunResult:
        """Execute ``request`` under strict env scrubbing & process-group custody."""
        self.check_forbidden_env(request.workspace)
        if request.report_path is not None:
            check_safe_report_path(request.workspace, request.report_path)
        try:
            self.check_route(request.role, request.route, request.workspace)
        except _CatalogTimeout as error:
            # Share the stage's bounded timeout retry and review budget.
            return RunResult(exit_code=1, timed_out=True, error_message=str(error))
        # Remove any stale report from an earlier attempt before launching so a silent 0-exit
        # turn can NEVER recycle an earlier run's approval payload (audit finding B2-26).
        if request.report_path is not None and request.report_path.is_file():
            request.report_path.unlink()
        with tempfile.TemporaryDirectory(prefix=f"autocode-{self.name}-") as tmp_str:
            cmd = self._prepare_execution(request, Path(tmp_str))
            try:
                receipt = run_managed_command(
                    cmd,
                    cwd=request.workspace,
                    env=self._execution_env(request),
                    stdin_text=self.format_stdin(request),
                    timeout_seconds=request.timeout_seconds,
                )
            except OSError as error:
                raise BackendUnavailableError(f"{self.label} failed to launch executable: {error}") from error
        clean_stderr = strip_ansi(receipt.stderr)
        non_json_stdout_lines = [
            ln.strip()
            for ln in strip_ansi(receipt.stdout).splitlines()
            if ln.strip() and not ln.strip().startswith("{")
        ]
        in_tok, out_tok, cache_tok, cost = parse_jsonl_usage(receipt.stdout)
        final_text, stream_error = extract_stream_outcome(receipt.stdout)
        exit_code = -1 if receipt.timed_out else (receipt.exit_code if receipt.exit_code is not None else -1)
        error_msg = ""
        if receipt.timed_out:
            error_msg = f"{self.label} timed out after {request.timeout_seconds}s"
        elif exit_code != 0:
            err_lines = [ln.strip() for ln in clean_stderr.splitlines() if ln.strip()]
            fallback_lines = err_lines or non_json_stdout_lines
            error_msg = stream_error or (
                fallback_lines[-1] if fallback_lines else f"{self.label} exited with code {exit_code}"
            )
        elif stream_error:
            exit_code = 1
            error_msg = stream_error
        if request.report_path is not None and exit_code == 0 and not request.report_path.is_file() and final_text:
            _write_atomic_text(request.report_path, final_text)
        report_exists = request.report_path is not None and request.report_path.is_file()
        if not final_text and report_exists and request.report_path is not None:
            with contextlib.suppress(OSError):
                final_text = request.report_path.read_text(encoding="utf-8").strip()
        # A structured-output turn that exits 0 without producing any output fails closed.
        missing_report = exit_code == 0 and request.schema_path is not None and not final_text.strip()
        if missing_report:
            exit_code = 1
            error_msg = f"{self.label} exited 0 without producing required structured output"
        reasoning_exhausted = False
        if missing_report or (request.role == "builder" and exit_code == 0 and self.name in ("kilocode", "opencode")):
            for line in reversed(receipt.stdout.splitlines()):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("type") == "step_finish":
                    part = row.get("part")
                    reason = part.get("reason") if isinstance(part, dict) else None
                    tokens = part.get("tokens") if isinstance(part, dict) else None
                    # A gateway can exit successfully with a synthetic text message
                    # when reasoning consumed the entire generation before a tool call.
                    if reason == "length" and isinstance(tokens, dict) and not missing_report:
                        reasoning_exhausted = bool(_non_neg_int(tokens.get("reasoning"))) and _non_neg_int(
                            tokens.get("output")
                        ) in (0, 1)
                    if missing_report and reason in (
                        "length",
                        "stop",
                        "tool-calls",
                        "content-filter",
                        "error",
                        "other",
                    ):
                        error_msg += f" (finish reason: {reason})"
                    break
        # A successful turn (exit_code == 0 with no stream error) is NEVER a quota or auth failure.
        # On failure, inspect only structured stream errors, stderr, and non-JSON stdout lines
        # so JSONL tool/file payloads or token counts (e.g. "output_tokens": 429) never false-trigger.
        quota_hit = False
        auth_hit = False
        if exit_code != 0 and not receipt.timed_out:
            error_surface = "\n".join(part for part in (stream_error, clean_stderr, *non_json_stdout_lines) if part)
            quota_hit = is_quota_failure(error_surface)
            auth_hit = (not quota_hit) and is_auth_failure(error_surface)
        return RunResult(
            exit_code=exit_code,
            report_path=request.report_path if report_exists else None,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_tok,
            cost_usd=cost,
            quota_exceeded=quota_hit,
            auth_failed=auth_hit,
            error_message=error_msg,
            final_text=final_text,
            timed_out=receipt.timed_out,
            missing_report=missing_report,
            reasoning_exhausted=reasoning_exhausted,
        )

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        raise NotImplementedError

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        raise NotImplementedError


class ClaudeBackend(CLIBackendBase):
    """Concrete adapter for Claude Code (``claude``) — subscription login only."""

    TOOLS = "Bash,Read,Edit,Write,Glob,Grep"

    def __init__(self, *, env: Mapping[str, str] | None = None, executable_override: str | None = None) -> None:
        super().__init__("claude", env=env, executable_override=executable_override)

    def child_env(self) -> dict[str, str]:
        return scrub_env(self.raw_env(), extra_strip=("CLAUDE_CODE_SESSION_ID",))

    def check_forbidden_env(self, workspace: Path | None = None) -> None:
        super().check_forbidden_env(workspace)
        if workspace is None:
            return
        claude_forbidden = set(FORBIDDEN_BILLING_ENV.get("claude", ()))
        for name in ("settings.json", "settings.local.json"):
            settings_path = workspace / ".claude" / name
            if not settings_path.is_file():
                continue
            try:
                data = json.loads(settings_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            helper = data.get("apiKeyHelper")
            if isinstance(helper, str) and helper.strip():
                raise RuntimeError(
                    f"Claude Code workspace settings ({settings_path}) sets apiKeyHelper; "
                    "AutoCode requires a first-party subscription login. No provider request was launched."
                )
            env_map = data.get("env")
            if isinstance(env_map, dict):
                normalized_env = {str(k): str(v) for k, v in env_map.items() if isinstance(v, (str, int, float, bool))}
                bad = [var for var in check_forbidden_billing_env("claude", normalized_env) if var in claude_forbidden]
                if bad:
                    raise RuntimeError(
                        f"Claude Code workspace settings ({settings_path}) sets forbidden billing env "
                        f"{', '.join(bad)}; no provider request was launched."
                    )

    def _policy_fingerprint(self, workspace: Path | None = None) -> Mapping[str, object]:
        project_sha: str | None = None
        if workspace is not None:
            settings_path = workspace / ".claude" / "settings.json"
            if settings_path.is_file():
                try:
                    project_sha = hashlib.sha256(settings_path.read_bytes()).hexdigest()
                except OSError:
                    project_sha = None
        return {
            "backend": self.name,
            "tools": self.TOOLS,
            "disallowed_publish": list(claude_disallowed_publish_rules()),
            "readonly_disallowed": list(_CLAUDE_READONLY_TOOLS),
            "project_settings_sha256": project_sha,
        }

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        self.check_forbidden_env(workspace)
        self.probe_version(workspace)
        receipt = self._run_probe(["auth", "status", "--json"], workspace=workspace)
        if receipt.timed_out:
            raise BackendUnavailableError("Claude Code login check timed out; no provider request was launched")
        try:
            payload = json.loads(receipt.stdout or "")
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or payload.get("loggedIn") is not True:
            hint = withheld_credential_hint(withheld_env_names(self.raw_env()))
            detail = "Claude Code is not logged in (claude auth status --json)"
            return LoginStatus(signed_in=False, reason=f"{detail}. {hint}".strip())
        auth_method = str(payload.get("authMethod") or "").strip().lower()
        api_provider = str(payload.get("apiProvider") or "").strip().lower()
        api_key_source = str(payload.get("apiKeySource") or "").strip().lower()
        if (
            (api_provider and api_provider != "firstparty")
            or (auth_method not in _CLAUDE_SUBSCRIPTION_METHODS)
            or (api_key_source not in ("", "none"))
        ):
            return LoginStatus(
                signed_in=False,
                billing="pay per token",
                reason=(
                    f"Claude Code auth is not a first-party subscription login "
                    f"(authMethod={auth_method!r}, apiProvider={api_provider!r}, apiKeySource={api_key_source!r})"
                ),
            )
        return LoginStatus(
            signed_in=True,
            account="Claude subscription",
            billing="subscription",
            models=self.spec.listed_models,
        )

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env(workspace)
        status = self.login_check(workspace)
        if not status.signed_in:
            raise BackendUnavailableError(status.reason or "Claude Code is not signed in with a subscription account")
        if route.model not in self.spec.listed_models:
            raise BackendUnavailableError(
                f"Claude Code does not serve model {route.model!r}; allowed: {', '.join(self.spec.listed_models)}"
            )
        if route.reasoning_effort and route.reasoning_effort not in self.spec.effort_levels:
            raise RuntimeError(
                f"Claude Code does not support effort {route.reasoning_effort!r}; "
                f"supported: {', '.join(self.spec.effort_levels)}"
            )

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        disallowed = list(claude_disallowed_publish_rules(include_git_history=True))
        if request.readonly:
            disallowed.extend(_CLAUDE_READONLY_TOOLS)
        cmd = [
            exe,
            "-p",
            "--model",
            request.route.model,
            "--output-format",
            "stream-json",
            "--verbose",
            "--setting-sources",
            "project",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--tools",
            self.TOOLS,
            "--permission-mode",
            "plan" if request.readonly else "acceptEdits",
            "--disallowedTools",
            ",".join(disallowed),
        ]
        if request.route.reasoning_effort:
            cmd.extend(["--effort", request.route.reasoning_effort])
        if request.schema_path is not None:
            schema_arg = str(request.schema_path)
            if request.schema_path.is_file():
                try:
                    raw_schema = json.loads(request.schema_path.read_text(encoding="utf-8"))
                    if isinstance(raw_schema, dict):
                        cleaned = {k: v for k, v in raw_schema.items() if not str(k).startswith("x-")}
                        schema_arg = json.dumps(cleaned, separators=(",", ":"))
                except (OSError, ValueError):
                    pass
            cmd.extend(["--json-schema", schema_arg])
        return cmd


class CodexBackend(CLIBackendBase):
    """Concrete adapter for Codex CLI (``codex``) — ChatGPT subscription login & sandbox."""

    def __init__(self, *, env: Mapping[str, str] | None = None, executable_override: str | None = None) -> None:
        super().__init__("codex", env=env, executable_override=executable_override)

    def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
        receipt = self._run_probe(["debug", "models"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise BackendUnavailableError("Codex CLI could not list models (`codex debug models`)")
        try:
            payload = json.loads(receipt.stdout or "")
        except ValueError as error:
            raise BackendUnavailableError(f"Codex `debug models` returned invalid JSON: {error}") from error
        raw_models = payload.get("models") if isinstance(payload, dict) else payload
        if not isinstance(raw_models, list):
            raise BackendUnavailableError("Codex `debug models` did not return a model list")
        listed: list[str] = []
        for entry in raw_models:
            if isinstance(entry, str) and entry:
                listed.append(entry)
            elif isinstance(entry, dict):
                if entry.get("visibility") == "hide" or entry.get("hidden") is True:
                    continue
                slug = entry.get("slug") or entry.get("id") or entry.get("model")
                if isinstance(slug, str) and slug:
                    listed.append(slug)
        return tuple(sorted(set(listed)))

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        self.check_forbidden_env()
        version = self.probe_version(workspace)
        check_codex_sandbox_version(version)
        receipt = self._run_probe(["login", "status"], workspace=workspace)
        if receipt.timed_out:
            raise BackendUnavailableError("Codex login status check timed out; no provider request was launched")
        summary = strip_ansi(f"{receipt.stdout}\n{receipt.stderr}")
        mode = CODEX_AUTH_ROUTE.connected_mode(summary)
        if mode is None:
            return LoginStatus(
                signed_in=False,
                reason="Codex is not logged in using ChatGPT (`codex login status`)",
            )
        models = self.available_models(workspace)
        if not models:
            return LoginStatus(
                signed_in=False,
                reason="Codex CLI returned no eligible models (`codex debug models`)",
            )
        return LoginStatus(
            signed_in=True,
            account="ChatGPT (Codex login)",
            billing="subscription",
            models=models,
        )

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env()
        status = self.login_check(workspace)
        if not status.signed_in:
            raise BackendUnavailableError(status.reason or "Codex is not signed in")
        if not status.models:
            raise BackendUnavailableError("Codex CLI returned no eligible models")
        if route.model not in status.models:
            raise BackendUnavailableError(f"Codex does not serve model {route.model!r}")

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        sandbox_args = codex_sandbox_args(
            readonly=request.readonly,
            workspace=request.workspace,
            report_path=request.report_path,
        )
        cmd = [
            exe,
            "exec",
            "--ephemeral",
            *sandbox_args,
            "-C",
            str(request.workspace),
            "--model",
            request.route.model,
            "-c",
            'approval_policy="never"',
            "-c",
            'forced_login_method="chatgpt"',
        ]
        if request.route.reasoning_effort:
            cmd.extend(["-c", f'model_reasoning_effort="{request.route.reasoning_effort}"'])
        if request.schema_path is not None:
            cmd.extend(["--output-schema", str(request.schema_path)])
        if request.report_path is not None:
            cmd.extend(["-o", str(request.report_path)])
        cmd.extend(["--json", "-"])
        return cmd


class AgyBackend(CLIBackendBase):
    """Concrete adapter for Antigravity CLI (``agy``) with ``CheckerModelPolicy``."""

    def __init__(self, *, env: Mapping[str, str] | None = None, executable_override: str | None = None) -> None:
        super().__init__("agy", env=env, executable_override=executable_override)

    def child_env(self) -> dict[str, str]:
        return scrub_env(self.raw_env(), extra_strip=("AGY_LOG_FILE",))

    def _agy_home(self) -> Path:
        raw = self.raw_env()
        return Path(raw.get("HOME") or str(Path.home())) / ".gemini" / "antigravity-cli"

    def check_forbidden_env(self, workspace: Path | None = None) -> None:
        super().check_forbidden_env(workspace)
        settings_path = self._agy_home() / "settings.json"
        if settings_path.is_file():
            try:
                data = json.loads(settings_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and str(data.get("modelProvider") or "").strip().lower() == "gemini":
                raise RuntimeError(
                    "Antigravity CLI is set to modelProvider='gemini' (direct API-key billing); "
                    "AutoCode runs Antigravity on your signed-in account. No provider request was launched."
                )

    def _policy_fingerprint(self, workspace: Path | None = None) -> Mapping[str, object]:
        return {
            "backend": self.name,
            "deny_git": list(DENY_GIT_HISTORY_COMMANDS),
        }

    def _parse_models_output(self, output: str) -> dict[str, tuple[str, ...]]:
        cleaned = strip_ansi(output)
        stripped = cleaned.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                models_map: dict[str, tuple[str, ...]] = {}
                raw_items = parsed.get("models", parsed)
                if isinstance(raw_items, dict):
                    for mid, lvls in raw_items.items():
                        if isinstance(mid, str) and not is_router_model(mid):
                            effs = tuple(str(x) for x in lvls) if isinstance(lvls, list) else self.spec.effort_levels
                            models_map[mid] = effs
                    return models_map
                if isinstance(raw_items, list):
                    for item in raw_items:
                        if isinstance(item, str) and not is_router_model(item):
                            models_map[item] = self.spec.effort_levels
                        elif isinstance(item, dict):
                            mid = item.get("id") or item.get("model") or item.get("name")
                            if isinstance(mid, str) and not is_router_model(mid):
                                lvls = item.get("efforts") or item.get("levels")
                                effs = (
                                    tuple(str(x) for x in lvls) if isinstance(lvls, list) else self.spec.effort_levels
                                )
                                models_map[mid] = effs
                    return models_map

        # Real `agy models` text output: collapse effort-suffixed slugs (e.g. `gemini-4-neon-high`)
        # into canonical base models with their ordered offered effort levels.
        grouped: dict[str, set[str]] = {}
        for raw_line in cleaned.splitlines():
            line = raw_line.rsplit("\r", 1)[-1].strip()
            if not line or line.startswith(("#", "Error:", "Fetching ", "Usage:")):
                continue
            slug = line.split(None, 1)[0]
            if slug.lower() in ("model", "models", "id", "name") or not _AGY_SLUG_RE.fullmatch(slug):
                continue
            if is_router_model(slug):
                continue
            suffix = _AGY_EFFORT_SUFFIX_RE.match(slug)
            if suffix:
                base, level = suffix.group(1), suffix.group(2)
                grouped.setdefault(base, set()).add(level)
            else:
                grouped.setdefault(slug, set())
        return {
            model: tuple(sorted(levels, key=lambda lvl: _AGY_EFFORT_ORDER.get(lvl, len(_AGY_EFFORT_ORDER))))
            for model, levels in grouped.items()
        }

    def available_models(self, workspace: Path | None = None) -> dict[str, tuple[str, ...]]:
        receipt = self._run_probe(["models"], workspace=workspace)
        # A slow catalog refresh can outlast the probe even on a signed-in account.
        if receipt.timed_out or "timed out waiting for" in receipt.stderr.lower():
            receipt = self._run_probe(["models"], workspace=workspace, timeout=2 * self._probe_timeout)
        if receipt.timed_out or "timed out waiting for" in receipt.stderr.lower():
            raise _CatalogTimeout("Antigravity CLI (`agy models`) timed out twice")
        if receipt.exit_code != 0:
            raise BackendUnavailableError("Antigravity CLI (`agy models`) failed")
        return self._parse_models_output(receipt.stdout)

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        self.check_forbidden_env()
        self.probe_version(workspace)
        try:
            models = self.available_models(workspace)
        except RuntimeError as error:
            return LoginStatus(signed_in=False, reason=str(error))
        if not models:
            return LoginStatus(signed_in=False, reason="Antigravity CLI returned no signed-in models")
        return LoginStatus(
            signed_in=True,
            account="Antigravity sign-in",
            billing="subscription",
            models=tuple(sorted(models)),
        )

    @staticmethod
    def generation(model: str) -> tuple[int, ...] | None:
        match = _AGY_GEMINI_MODEL_RE.match(model)
        return tuple(int(part) for part in match.group(1).split(".")) if match else None

    @staticmethod
    def _checker_rank(model: str) -> tuple[tuple[int, ...], int, bool]:
        match = _AGY_GEMINI_MODEL_RE.match(model)
        if not match:
            return ((), -1, False)
        gen = tuple(int(part) for part in match.group(1).split("."))
        tail = match.group(2)
        tier_word = tail.split("-", 1)[0]
        tier = _AGY_TIER_RANK.get(tier_word, 1)
        return (gen, tier, "-preview" not in tail)

    def checker_models(self, listed: Sequence[str] | None) -> Mapping[str, str]:
        candidates = [
            model
            for model in (listed or ())
            if isinstance(model, str)
            and not is_router_model(model)
            and _AGY_GEMINI_MODEL_RE.match(model)
            and "-tts" not in model
        ]
        if not candidates:
            return dict.fromkeys(_CHECKING_ROLES, self.spec.default_models["plan_reviewer"])
        best = max(candidates, key=self._checker_rank)
        return dict.fromkeys(_CHECKING_ROLES, best)

    def older_than_builder(self, model: str) -> bool:
        mine = self.generation(model)
        builder = self.generation(self.spec.default_models["builder"])
        return mine is not None and builder is not None and mine < builder

    def model_effort_levels(self, model: str, workspace: Path | None = None) -> tuple[str, ...]:
        """Per-model effort levels published by ``agy models`` for ``model``."""
        return self.available_models(workspace).get(model, ())

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env(workspace)
        models = self.available_models(workspace)
        if not models:
            raise BackendUnavailableError("Antigravity CLI returned no signed-in models")
        if route.model not in models:
            raise BackendUnavailableError(f"Antigravity CLI does not serve model {route.model!r}")
        if route.reasoning_effort and route.reasoning_effort not in models[route.model]:
            raise RuntimeError(f"Antigravity model {route.model!r} does not accept effort {route.reasoning_effort!r}")

    @staticmethod
    def policy_settings(readonly: bool) -> dict[str, object]:
        """Per-session ``--settings`` JSON policy enforcing stage boundaries under real ``agy``."""
        commands = [*DENY_GIT_HISTORY_COMMANDS, *PUBLISH_GUARD_COMMANDS]
        deny: list[str] = ["mcp(*)", *(f"command({cmd})" for cmd in commands)]
        if readonly:
            deny.extend(_AGY_READONLY_DENY)
        return {
            "toolPermission": "always-proceed",
            "disableSlashCommands": True,
            "permissions": {"deny": deny},
        }

    def format_stdin(self, request: RunRequest) -> str:
        """Wrap ``request.prompt`` as one Antigravity ``stream-json`` user event."""
        return json.dumps({"event": "user", "message": {"content": request.prompt}}, separators=(",", ":")) + "\n"

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        cmd = [
            exe,
            "--model",
            request.route.model,
            "--disable-slash-commands",
            "--dangerously-skip-permissions",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        if request.route.reasoning_effort:
            cmd.extend(["--effort", request.route.reasoning_effort])
        if request.schema_path is not None:
            cmd.extend(["--json-schema", str(request.schema_path)])
        return cmd

    def _prepare_execution(self, request: RunRequest, temp_dir: Path) -> list[str]:
        cmd = self.build_command(request)
        policy_path = temp_dir / "agy-policy.json"
        policy_path.write_text(
            json.dumps(self.policy_settings(request.readonly), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        cmd.extend(["--settings", str(policy_path)])
        if request.schema_path is not None and request.schema_path.is_file():
            raw_schema = json.loads(request.schema_path.read_text(encoding="utf-8"))
            sanitized = sanitize_gemini_schema(raw_schema)
            clean_schema_path = temp_dir / "schema.json"
            clean_schema_path.write_text(json.dumps(sanitized, separators=(",", ":")), encoding="utf-8")
            idx = cmd.index("--json-schema")
            cmd[idx + 1] = str(clean_schema_path)
        return cmd


class GeminiBackend(CLIBackendBase):
    """Concrete adapter for Gemini CLI (``gemini``) — Google OAuth personal sign-in."""

    SUBSCRIPTION_AUTH = "oauth-personal"

    def __init__(self, *, env: Mapping[str, str] | None = None, executable_override: str | None = None) -> None:
        super().__init__("gemini", env=env, executable_override=executable_override)

    def _gemini_home(self) -> Path:
        raw = self.raw_env()
        custom = raw.get("GEMINI_CLI_HOME")
        if custom:
            return Path(custom) / ".gemini"
        return Path(raw.get("HOME") or str(Path.home())) / ".gemini"

    def _auth_type(self) -> str | None:
        settings_path = self._gemini_home() / "settings.json"
        if not settings_path.is_file():
            return None
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        security = data.get("security")
        auth = security.get("auth") if isinstance(security, dict) else data.get("auth")
        selected = auth.get("selectedType") if isinstance(auth, dict) else data.get("selectedAuthType")
        return selected if isinstance(selected, str) and selected else None

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        self.check_forbidden_env()
        self.probe_version(workspace)
        kind = self._auth_type()
        if kind is None:
            return LoginStatus(signed_in=False, reason="Gemini CLI is not signed in (no settings.json auth type)")
        if kind != self.SUBSCRIPTION_AUTH:
            return LoginStatus(
                signed_in=False,
                billing="pay per token",
                reason=f"Gemini CLI auth type is {kind!r}; AutoCode requires Google sign-in ({self.SUBSCRIPTION_AUTH})",
            )
        creds = self._gemini_home() / "oauth_creds.json"
        if not creds.is_file():
            return LoginStatus(signed_in=False, reason="Gemini CLI has no saved oauth_creds.json Google sign-in")
        return LoginStatus(
            signed_in=True,
            account="Google sign-in",
            billing="subscription",
            models=self.spec.listed_models,
        )

    @staticmethod
    def generation(model: str) -> tuple[int, ...] | None:
        match = _GEMINI_GEN_RE.match(model)
        return tuple(int(part) for part in match.group(1).split(".")) if match else None

    def checker_models(self, listed: Sequence[str] | None) -> Mapping[str, str]:
        default_pro = self.spec.default_models["plan_reviewer"]
        pros = [model for model in (listed or ()) if isinstance(model, str) and _GEMINI_PRO_RE.fullmatch(model)]
        newest = max([default_pro, *pros], key=lambda m: (self.generation(m) or (), "-preview" not in m))
        return dict.fromkeys(_CHECKING_ROLES, newest)

    def older_than_builder(self, model: str) -> bool:
        mine = self.generation(model)
        builder = self.generation(self.spec.default_models["builder"])
        return mine is not None and builder is not None and mine < builder

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env()
        status = self.login_check(workspace)
        if not status.signed_in:
            raise BackendUnavailableError(status.reason or "Gemini CLI is not signed in")
        if route.model not in status.models:
            raise BackendUnavailableError(f"Gemini CLI does not serve model {route.model!r}")

    @staticmethod
    def policy_toml(readonly: bool) -> str:
        """Per-session TOML policy denying git history, publish commands, and (if readonly) file edits."""
        lines: list[str] = []
        for cmd in (*DENY_GIT_HISTORY_COMMANDS, *PUBLISH_GUARD_COMMANDS):
            escaped = cmd.replace("\\", "\\\\").replace('"', '\\"')
            lines.extend(
                [
                    "[[rule]]",
                    'toolName = "run_shell_command"',
                    f'commandPrefix = "{escaped}"',
                    'decision = "deny"',
                    "priority = 100",
                    "",
                ]
            )
        if readonly:
            for tool in ("write_file", "replace"):
                lines.extend(
                    [
                        "[[rule]]",
                        f'toolName = "{tool}"',
                        'decision = "deny"',
                        "priority = 100",
                        "",
                    ]
                )
        return "\n".join(lines)

    def _policy_fingerprint(self, workspace: Path | None = None) -> Mapping[str, object]:
        del workspace
        return {
            "backend": self.name,
            "policy_ro_sha256": hashlib.sha256(self.policy_toml(True).encode("utf-8")).hexdigest(),
            "policy_rw_sha256": hashlib.sha256(self.policy_toml(False).encode("utf-8")).hexdigest(),
        }

    def child_env(self) -> dict[str, str]:
        env = scrub_env(
            self.raw_env(),
            extra_strip=("GEMINI_DEBUG_LOG_FILE", "GEMINI_SYSTEM_MD", "GEMINI_CLI_SYSTEM_SETTINGS_PATH"),
        )
        env["GEMINI_CLI_NO_RELAUNCH"] = "true"
        return env

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        return [
            exe,
            "-p",
            "",
            "--model",
            request.route.model,
            "--output-format",
            "stream-json",
            "--skip-trust",
            "-e",
            "none",
            "--allowed-mcp-server-names",
            "autocode-none",
            "--approval-mode",
            "plan" if request.readonly else "yolo",
        ]

    def format_stdin(self, request: RunRequest) -> str:
        return _embed_json_schema_in_prompt(request.prompt, request.schema_path)

    def _prepare_execution(self, request: RunRequest, temp_dir: Path) -> list[str]:
        cmd = self.build_command(request)
        policy_path = temp_dir / "gemini-policy.toml"
        policy_path.write_text(self.policy_toml(request.readonly), encoding="utf-8")
        cmd.extend(["--policy", str(policy_path)])
        return cmd


class OpenCodeBackend(CLIBackendBase):
    """Concrete adapter for OpenCode multi-vendor CLI (``opencode``)."""

    def __init__(self, *, env: Mapping[str, str] | None = None, executable_override: str | None = None) -> None:
        super().__init__("opencode", env=env, executable_override=executable_override)

    def _policy_fingerprint(self, workspace: Path | None = None) -> Mapping[str, object]:
        return {
            "backend": self.name,
            "bash_publish_denials": bash_publish_denials(),
        }

    def auth_logins(self, workspace: Path | None = None) -> list[tuple[str, str]]:
        receipt = self._run_probe(["auth", "list"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise BackendUnavailableError("OpenCode `auth list` failed or timed out")
        summary = strip_ansi(f"{receipt.stdout}\n{receipt.stderr}")
        return [(name.strip(), mode.strip()) for name, mode in _AUTH_LIST_ROW_RE.findall(summary)]

    def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
        receipt = self._run_probe(["models"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise BackendUnavailableError("OpenCode `models` failed or timed out")
        cleaned = strip_ansi(receipt.stdout)
        models = [
            line.strip().split()[0]
            for line in cleaned.splitlines()
            if line.strip() and "/" in line.strip().split()[0] and not is_router_model(line.strip().split()[0])
        ]
        return tuple(sorted(set(models)))

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        self.probe_version(workspace)
        try:
            logins = self.auth_logins(workspace)
            models = self.available_models(workspace)
        except RuntimeError as error:
            return LoginStatus(signed_in=False, reason=str(error))
        if not logins:
            return LoginStatus(signed_in=False, reason="OpenCode has no connected logins (`opencode auth list`)")
        return LoginStatus(signed_in=True, account="OpenCode", models=models)

    def discover_routes(self, workspace: Path | None = None) -> list[SubscriptionCandidate]:
        """Discover all connected OpenCode routes with accurate static + login-mode billing classification."""
        logins = self.auth_logins(workspace)
        models = self.available_models(workspace)
        modes_by_name: dict[str, set[str]] = {}
        for login_name, mode in logins:
            modes_by_name.setdefault(login_name, set()).add(mode)

        connected_prefixes: dict[str, tuple[str, BillingKind]] = {}
        for login_name, modes in modes_by_name.items():
            if len(modes) != 1 or login_name not in OPENCODE_LOGIN_PREFIXES:
                continue
            (mode,) = modes
            prefix, static_kind = OPENCODE_LOGIN_PREFIXES[login_name]
            if prefix == "openai/":
                _, openai_kind = billing_plan("openai/gpt-6-sol", openai_auth=mode)
                if openai_kind is not None:
                    connected_prefixes[prefix] = (login_name, openai_kind)
            elif static_kind is not None:
                connected_prefixes[prefix] = (login_name, static_kind)

        candidates: list[SubscriptionCandidate] = []
        for model in models:
            prefix = model.split("/", 1)[0] + "/"
            entry = connected_prefixes.get(prefix)
            if entry is None:
                continue
            account_label, billing = entry
            candidates.append(
                SubscriptionCandidate(
                    backend="opencode",
                    model=model,
                    account=account_label,
                    billing=billing,
                )
            )
        return candidates

    def discover_subscriptions(self, workspace: Path | None = None) -> list[SubscriptionCandidate]:
        """Return strictly ``billing == 'subscription'`` connected coding OpenCode routes (never pay-per-token or media)."""
        return [
            cand
            for cand in self.discover_routes(workspace)
            if cand.billing == "subscription" and not is_non_coding_media_model(cand.model)
        ]

    def format_stdin(self, request: RunRequest) -> str:
        return _embed_json_schema_in_prompt(request.prompt, request.schema_path)

    def _execution_env(self, request: RunRequest) -> dict[str, str]:
        env = super()._execution_env(request)
        env["OPENCODE_CONFIG_CONTENT"] = _gateway_config(env.get("OPENCODE_CONFIG_CONTENT"), request)
        return env

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        models = self.available_models(workspace)
        if route.model not in models:
            raise BackendUnavailableError(f"OpenCode does not list model {route.model!r}")
        prefix = route.model.split("/", 1)[0].lower() + "/" if "/" in route.model else ""
        logins = self.auth_logins(workspace)
        if prefix == "openai/":
            openai_modes = [mode for name, mode in logins if name == "OpenAI"]
            if len(set(openai_modes)) != 1 or openai_modes[0] not in ("oauth", "api"):
                raise BackendUnavailableError("OpenCode OpenAI models require an unambiguous oauth or api connection")
            return
        matched_names = [name for name, (pfx, _kind) in OPENCODE_LOGIN_PREFIXES.items() if pfx == prefix]
        if matched_names:
            connected = {name for name, _mode in logins}
            if not any(name in connected for name in matched_names):
                raise BackendUnavailableError(
                    f"OpenCode route {route.model!r} requires a connected {' or '.join(matched_names)} login"
                )
        elif prefix:
            connected_norm = {name.lower().replace(" ", "-") + "/" for name, _mode in logins}
            if prefix not in connected_norm:
                raise BackendUnavailableError(
                    f"OpenCode route {route.model!r} has no connected login in `opencode auth list`"
                )

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        cmd = [
            exe,
            "run",
            "--dir",
            str(request.workspace),
            "--model",
            request.route.model,
            "--format",
            "json",
        ]
        if request.role in _GATEWAY_AGENTS:
            cmd.extend(["--agent", _GATEWAY_AGENTS[request.role]])
        if request.route.reasoning_effort:
            cmd.extend(["--variant", request.route.reasoning_effort])
        return cmd


class KiloBackend(CLIBackendBase):
    """Concrete adapter for Kilo multi-vendor CLI (``kilocode`` -> executable ``kilo``)."""

    def __init__(self, *, env: Mapping[str, str] | None = None, executable_override: str | None = None) -> None:
        super().__init__("kilocode", env=env, executable_override=executable_override)

    def _policy_fingerprint(self, workspace: Path | None = None) -> Mapping[str, object]:
        return {
            "backend": self.name,
            "auth_routes": [route.models_prefix for route in KILO_AUTH_ROUTES],
            "bash_publish_denials": bash_publish_denials(),
        }

    def _auth_summary(self, workspace: Path | None = None) -> str:
        receipt = self._run_probe(["auth", "list"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise BackendUnavailableError("Kilo `auth list` failed or timed out")
        return strip_ansi(f"{receipt.stdout}\n{receipt.stderr}")

    def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
        receipt = self._run_probe(["models"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise BackendUnavailableError("Kilo `models` failed or timed out")
        cleaned = strip_ansi(receipt.stdout)
        models = [
            line.strip().split()[0]
            for line in cleaned.splitlines()
            if line.strip() and "/" in line.strip().split()[0] and not is_router_model(line.strip().split()[0])
        ]
        return tuple(sorted(set(models)))

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        self.check_forbidden_env()
        self.probe_version(workspace)
        try:
            summary = self._auth_summary(workspace)
            models = self.available_models(workspace)
        except RuntimeError as error:
            return LoginStatus(signed_in=False, reason=str(error))
        connected_any = any(route.connected_mode(summary) is not None for route in KILO_AUTH_ROUTES)
        if not connected_any:
            return LoginStatus(signed_in=False, reason="Kilo has no connected auth route (`kilo auth list`)")
        return LoginStatus(signed_in=True, account="Kilo", models=models)

    def discover_routes(self, workspace: Path | None = None) -> list[SubscriptionCandidate]:
        """Discover all connected Kilo routes via declared ``KILO_AUTH_ROUTES`` billing rules."""
        summary = self._auth_summary(workspace)
        models = self.available_models(workspace)
        candidates: list[SubscriptionCandidate] = []
        for model in models:
            for auth_route in KILO_AUTH_ROUTES:
                if not model.startswith(auth_route.models_prefix):
                    continue
                mode = auth_route.connected_mode(summary)
                if mode is None:
                    break
                billing = auth_route.billing_for_mode(mode)
                if billing is None:
                    break
                candidates.append(
                    SubscriptionCandidate(
                        backend="kilocode",
                        model=model,
                        account=auth_route.name,
                        billing=billing,
                    )
                )
                break
        return candidates

    def discover_subscriptions(self, workspace: Path | None = None) -> list[SubscriptionCandidate]:
        """Return strictly ``billing == 'subscription'`` connected coding Kilo routes (never Kilo Gateway/API or media)."""
        return [
            cand
            for cand in self.discover_routes(workspace)
            if cand.billing == "subscription" and not is_non_coding_media_model(cand.model)
        ]

    def format_stdin(self, request: RunRequest) -> str:
        return _embed_json_schema_in_prompt(request.prompt, request.schema_path)

    def _execution_env(self, request: RunRequest) -> dict[str, str]:
        env = super()._execution_env(request)
        env["KILO_CONFIG_CONTENT"] = _gateway_config(env.get("KILO_CONFIG_CONTENT"), request)
        return env

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env(workspace)
        models = self.available_models(workspace)
        if route.model not in models:
            raise BackendUnavailableError(f"Kilo does not list model {route.model!r}")
        summary = self._auth_summary(workspace)
        for auth_route in KILO_AUTH_ROUTES:
            if route.model.startswith(auth_route.models_prefix):
                if auth_route.connected_mode(summary) is None:
                    raise BackendUnavailableError(
                        f"Kilo route {route.model!r} requires {auth_route.name} ({auth_route.describe_expected()})"
                    )
                return
        raise BackendUnavailableError(f"Kilo route {route.model!r} has no declared/connected auth route")

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        cmd = [
            exe,
            "run",
            "--auto",
            "--dir",
            str(request.workspace),
            "--model",
            request.route.model,
            "--format",
            "json",
        ]
        if request.role in _GATEWAY_AGENTS:
            cmd.extend(["--agent", _GATEWAY_AGENTS[request.role]])
        if request.route.reasoning_effort:
            cmd.extend(["--variant", request.route.reasoning_effort])
        return cmd


def default_registry(
    *,
    env: Mapping[str, str] | None = None,
    executables: Mapping[str, str] | None = None,
) -> BackendRegistry:
    """Create a ``BackendRegistry`` populated with all 6 approved concrete CLI adapters."""
    overrides = executables or {}
    registry = BackendRegistry()
    registry.register(ClaudeBackend(env=env, executable_override=overrides.get("claude")))
    registry.register(CodexBackend(env=env, executable_override=overrides.get("codex")))
    registry.register(OpenCodeBackend(env=env, executable_override=overrides.get("opencode")))
    registry.register(KiloBackend(env=env, executable_override=overrides.get("kilocode")))
    registry.register(GeminiBackend(env=env, executable_override=overrides.get("gemini")))
    registry.register(AgyBackend(env=env, executable_override=overrides.get("agy")))
    return registry
