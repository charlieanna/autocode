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

import hashlib
import json
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path

from .custody import ProcessReceipt, check_codex_sandbox_version, codex_sandbox_args, run_managed_command
from .env import (
    DENY_GIT_HISTORY_COMMANDS,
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
    is_router_model,
)
from .protocol import (
    APPROVED_BACKEND_SPECS,
    AuthRouteSpec,
    BackendRegistry,
    BackendSpec,
    LoginStatus,
    RouteSpec,
    RunRequest,
    RunResult,
    SubscriptionCandidate,
    TransportIdentity,
)

_QUOTA_ERROR_RE = re.compile(
    r"(?:usage limit|rate limit|quota exceeded|weekly cap|out of quota|too many requests|429\b|"
    r"resource_exhausted|hit your limit|credit balance|insufficient_quota)",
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
_CHECKING_ROLES: tuple[str, ...] = ("plan_reviewer", "tester", "completion", "verifier")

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


def _sha256_json(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def is_quota_failure(text: str) -> bool:
    """True when CLI output or error text signals a provider quota or rate-limit stop."""
    return bool(_QUOTA_ERROR_RE.search(text or ""))


def parse_jsonl_usage(text: str) -> tuple[int, int, int, float | None]:
    """Extract ``(input_tokens, output_tokens, cached_tokens, cost_usd)`` from JSONL event output."""
    input_tokens = 0
    output_tokens = 0
    cached_tokens = 0
    cost_total: float | None = None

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
        usage = obj.get("usage")
        if isinstance(usage, dict):
            in_tok = usage.get("input_tokens")
            out_tok = usage.get("output_tokens")
            cache_tok = usage.get("cached_input_tokens") or usage.get("cache_read_input_tokens")
            if isinstance(in_tok, int):
                input_tokens += in_tok
            if isinstance(out_tok, int):
                output_tokens += out_tok
            if isinstance(cache_tok, int):
                cached_tokens += cache_tok
        cost = obj.get("total_cost_usd")
        if cost is None:
            cost = obj.get("cost_usd")
        if isinstance(cost, (int, float)):
            cost_total = float(cost) if cost_total is None else cost_total + float(cost)
    return input_tokens, output_tokens, cached_tokens, cost_total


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
        """Resolve the CLI executable path via scrubbed ``PATH``; raises ``RuntimeError`` if missing."""
        exe = self.executable
        if Path(exe).is_absolute():
            if os.access(exe, os.X_OK):
                return exe
            raise RuntimeError(f"{self.label} executable not found or not executable: {exe}")
        found = shutil.which(exe, path=self.child_env().get("PATH"))
        if not found:
            raise RuntimeError(f"{self.label} CLI ({exe}) is not installed on PATH")
        return found

    def check_forbidden_env(self) -> None:
        """Fail closed if pay-per-token API keys or endpoint overrides would hijack a subscription login."""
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
        return run_managed_command(
            [exe, *args],
            cwd=workspace,
            env=self.child_env(),
            timeout_seconds=self._probe_timeout if timeout is None else timeout,
        )

    def probe_version(self, workspace: Path | None = None) -> str:
        receipt = self._run_probe(["--version"], workspace=workspace)
        if receipt.timed_out:
            raise RuntimeError(f"{self.label} --version timed out after {self._probe_timeout}s")
        if receipt.exit_code != 0:
            detail = strip_ansi((receipt.stderr or receipt.stdout).strip()).splitlines()[:1]
            reason = detail[0] if detail else f"exit code {receipt.exit_code}"
            raise RuntimeError(f"{self.label} --version failed: {reason}")
        text = strip_ansi((receipt.stdout or receipt.stderr).strip())
        return text.splitlines()[0].strip() if text else ""

    def _policy_fingerprint(self, workspace: Path | None = None) -> Mapping[str, object]:
        return {"backend": self.name, "configured": self.configured}

    def local_settings(self, workspace: Path | None = None) -> TransportIdentity:
        self.check_forbidden_env()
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

    def run(self, request: RunRequest) -> RunResult:
        """Execute ``request`` under strict env scrubbing & process-group custody."""
        self.check_forbidden_env()
        self.check_route(request.role, request.route, request.workspace)
        cmd = self.build_command(request)
        receipt = run_managed_command(
            cmd,
            cwd=request.workspace,
            env=self.child_env(),
            stdin_text=request.prompt,
            timeout_seconds=request.timeout_seconds,
        )
        combined = strip_ansi(f"{receipt.stdout}\n{receipt.stderr}")
        in_tok, out_tok, cache_tok, cost = parse_jsonl_usage(receipt.stdout)
        quota_hit = is_quota_failure(combined)
        error_msg = ""
        if receipt.timed_out:
            error_msg = f"{self.label} timed out after {request.timeout_seconds}s"
        elif receipt.exit_code != 0:
            lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
            error_msg = lines[-1] if lines else f"{self.label} exited with code {receipt.exit_code}"
        report_exists = request.report_path is not None and request.report_path.is_file()
        return RunResult(
            exit_code=-1 if receipt.timed_out else (receipt.exit_code if receipt.exit_code is not None else -1),
            report_path=request.report_path if report_exists else None,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_tok,
            cost_usd=cost,
            quota_exceeded=quota_hit,
            error_message=error_msg,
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
            "project_settings_sha256": project_sha,
        }

    def login_check(self, workspace: Path | None = None) -> LoginStatus:
        self.check_forbidden_env()
        self.probe_version(workspace)
        receipt = self._run_probe(["auth", "status", "--json"], workspace=workspace)
        if receipt.timed_out:
            raise RuntimeError("Claude Code login check timed out; no provider request was launched")
        try:
            payload = json.loads(receipt.stdout or "")
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or payload.get("loggedIn") is not True:
            hint = withheld_credential_hint(withheld_env_names(self.raw_env()))
            detail = "Claude Code is not logged in (claude auth status --json)"
            return LoginStatus(signed_in=False, reason=f"{detail}. {hint}".strip())
        auth_method = str(payload.get("authMethod") or "").lower()
        api_provider = str(payload.get("apiProvider") or "").lower()
        if "api" in auth_method or api_provider in ("bedrock", "vertex", "foundry"):
            return LoginStatus(
                signed_in=False,
                billing="pay per token",
                reason=(
                    f"Claude Code is authenticated via {auth_method or api_provider} (pay per token); "
                    "AutoCode requires a Claude subscription login"
                ),
            )
        return LoginStatus(
            signed_in=True,
            account="Claude subscription",
            billing="subscription",
            models=self.spec.listed_models,
        )

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env()
        if route.model not in self.spec.listed_models:
            raise RuntimeError(
                f"Claude Code does not serve model {route.model!r}; allowed: {', '.join(self.spec.listed_models)}"
            )
        if route.reasoning_effort and route.reasoning_effort not in self.spec.effort_levels:
            raise RuntimeError(
                f"Claude Code does not support effort {route.reasoning_effort!r}; "
                f"supported: {', '.join(self.spec.effort_levels)}"
            )

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        cmd = [
            exe,
            "-p",
            "--model",
            request.route.model,
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            self.TOOLS,
            "--permission-mode",
            "plan" if request.readonly else "acceptEdits",
            "--disallowedTools",
            ",".join(claude_disallowed_publish_rules(include_git_history=True)),
        ]
        if request.route.reasoning_effort:
            cmd.extend(["--effort", request.route.reasoning_effort])
        if request.schema_path is not None:
            cmd.extend(["--json-schema", str(request.schema_path)])
        return cmd


class CodexBackend(CLIBackendBase):
    """Concrete adapter for Codex CLI (``codex``) — ChatGPT subscription login & sandbox."""

    def __init__(self, *, env: Mapping[str, str] | None = None, executable_override: str | None = None) -> None:
        super().__init__("codex", env=env, executable_override=executable_override)

    def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
        receipt = self._run_probe(["debug", "models"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise RuntimeError("Codex CLI could not list models (`codex debug models`)")
        try:
            payload = json.loads(receipt.stdout or "")
        except ValueError as error:
            raise RuntimeError(f"Codex `debug models` returned invalid JSON: {error}") from error
        raw_models = payload.get("models") if isinstance(payload, dict) else payload
        if not isinstance(raw_models, list):
            raise RuntimeError("Codex `debug models` did not return a model list")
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
            raise RuntimeError("Codex login status check timed out; no provider request was launched")
        summary = strip_ansi(f"{receipt.stdout}\n{receipt.stderr}")
        mode = CODEX_AUTH_ROUTE.connected_mode(summary)
        if mode is None:
            return LoginStatus(
                signed_in=False,
                reason="Codex is not logged in using ChatGPT (`codex login status`)",
            )
        models = self.available_models(workspace)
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
            raise RuntimeError(status.reason or "Codex is not signed in")
        if status.models and route.model not in status.models:
            raise RuntimeError(f"Codex does not serve model {route.model!r}")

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

    def check_forbidden_env(self) -> None:
        super().check_forbidden_env()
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
        if receipt.timed_out or receipt.exit_code != 0:
            raise RuntimeError("Antigravity CLI (`agy models`) failed or timed out")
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

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env()
        models = self.available_models(workspace)
        if route.model not in models:
            raise RuntimeError(f"Antigravity CLI does not serve model {route.model!r}")
        if route.reasoning_effort and route.reasoning_effort not in models[route.model]:
            raise RuntimeError(f"Antigravity model {route.model!r} does not accept effort {route.reasoning_effort!r}")

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        cmd = [
            exe,
            "--model",
            request.route.model,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        if request.route.reasoning_effort:
            cmd.extend(["--effort", request.route.reasoning_effort])
        if request.readonly:
            cmd.append("--read-only")
        if request.schema_path is not None:
            cmd.extend(["--json-schema", str(request.schema_path)])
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
            raise RuntimeError(status.reason or "Gemini CLI is not signed in")
        if route.model not in status.models:
            raise RuntimeError(f"Gemini CLI does not serve model {route.model!r}")

    def build_command(self, request: RunRequest) -> list[str]:
        exe = self.resolve_executable()
        cmd = [exe, "--model", request.route.model, "--output-format", "stream-json"]
        if request.readonly:
            cmd.extend(["--approval-mode", "plan"])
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
            raise RuntimeError("OpenCode `auth list` failed or timed out")
        summary = strip_ansi(f"{receipt.stdout}\n{receipt.stderr}")
        return [(name.strip(), mode.strip()) for name, mode in _AUTH_LIST_ROW_RE.findall(summary)]

    def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
        receipt = self._run_probe(["models"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise RuntimeError("OpenCode `models` failed or timed out")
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
        """Return strictly ``billing == 'subscription'`` connected OpenCode routes (never pay-per-token)."""
        return [cand for cand in self.discover_routes(workspace) if cand.billing == "subscription"]

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        models = self.available_models(workspace)
        if route.model not in models:
            raise RuntimeError(f"OpenCode does not list model {route.model!r}")
        if route.model.lower().startswith("openai/"):
            logins = [mode for name, mode in self.auth_logins(workspace) if name == "OpenAI"]
            if len(set(logins)) != 1 or logins[0] not in ("oauth", "api"):
                raise RuntimeError("OpenCode OpenAI models require an unambiguous oauth or api connection")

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
            raise RuntimeError("Kilo `auth list` failed or timed out")
        return strip_ansi(f"{receipt.stdout}\n{receipt.stderr}")

    def available_models(self, workspace: Path | None = None) -> tuple[str, ...]:
        receipt = self._run_probe(["models"], workspace=workspace)
        if receipt.timed_out or receipt.exit_code != 0:
            raise RuntimeError("Kilo `models` failed or timed out")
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
        """Return strictly ``billing == 'subscription'`` connected Kilo routes (never Kilo Gateway/API)."""
        return [cand for cand in self.discover_routes(workspace) if cand.billing == "subscription"]

    def check_route(self, role: str, route: RouteSpec, workspace: Path | None = None) -> None:
        self.check_forbidden_env()
        models = self.available_models(workspace)
        if route.model not in models:
            raise RuntimeError(f"Kilo does not list model {route.model!r}")
        summary = self._auth_summary(workspace)
        for auth_route in KILO_AUTH_ROUTES:
            if route.model.startswith(auth_route.models_prefix):
                if auth_route.connected_mode(summary) is None:
                    raise RuntimeError(
                        f"Kilo route {route.model!r} requires {auth_route.name} ({auth_route.describe_expected()})"
                    )
                return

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
