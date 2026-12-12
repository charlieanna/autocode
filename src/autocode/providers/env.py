"""Agent environment scrubbing membrane, forbidden-billing checks, and publish guards.

Pure functions over environment mappings and permission tables; zero ``tools/`` imports.
Preserves every security invariant from ``autocode_agent_env.py``,
``autocode_control_tokens.py``, ``autocode_provider_env.py``, and
``autocode_publish_guard.py``:

- Credential-like variables (KEY, AUTH, PAT, PRIVATE, COOKIE, *TOKEN, *SECRET, *PASSWORD,
  *CREDENTIAL, *APIKEY, or URLs with embedded user:password@) are withheld from child
  environments while preserving numeric token budgets (e.g. ``OUTPUT_TOKEN_MAX=64000``),
  proxy settings, and ordinary ``AUTOCODE_*`` flags.
- Controller tokens and runner-only/Git-repo redirect variables are ALWAYS withheld,
  even when explicitly listed in ``AUTOCODE_PASS_ENV``.
- ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n`` are kept or
  withheld atomically as a set.
- Publish commands (``git push``, ``gh issue/pr/label/release/repo`` writes, etc.) are
  denied across Claude Code ``--disallowedTools`` and OpenCode/Kilo bash permission maps.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

PASS_ENV_VAR = "AUTOCODE_PASS_ENV"
CALLER_ENV_VAR = "AUTOCODE_CALLER"

CONTROL_TOKEN_ENV_VARS: frozenset[str] = frozenset(
    {
        "AUTOCODE_RESOLVER_TOKEN",
        "AUTOCODE_RECONCILE_ONLY_TOKEN",
        "AUTOCODE_JOB_RETRY_TOKEN",
        "AUTOCODE_APPROVE_GOAL_TOKEN",
        "AUTOCODE_CHANGESET_TOKEN",
        "AUTOCODE_REVIEW_TOKEN",
        "AUTOCODE_EXPECTED_GOAL_TOKEN",
        "AUTOCODE_EXPECTED_RECOVERY_TOKEN",
        "AUTOCODE_CHECKPOINT_EXPECTED_TOKEN",
        "AUTOCODE_COORDINATION_TOKEN",
    }
)

GIT_REPOSITORY_VARIABLES: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_GRAFT_FILE",
    "GIT_SHALLOW_FILE",
    "GIT_PREFIX",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
)

RUNNER_ONLY_ENV_VARS: frozenset[str] = frozenset(
    {
        CALLER_ENV_VAR,
        "AUTOCODE_SOURCE_HOST",
        "AUTOCODE_CAPTURE_FAMILY",
        *GIT_REPOSITORY_VARIABLES,
    }
)

_NON_CREDENTIAL_WITHHELD: frozenset[str] = CONTROL_TOKEN_ENV_VARS | RUNNER_ONLY_ENV_VARS

SECRET_WORDS: frozenset[str] = frozenset({"KEY", "AUTH", "PAT", "PRIVATE", "COOKIE"})
SECRET_ENDINGS: tuple[str, ...] = (
    "TOKEN",
    "SECRET",
    "SECRETS",
    "PASSWORD",
    "PASSWD",
    "PASSPHRASE",
    "CREDENTIAL",
    "CREDENTIALS",
    "APIKEY",
)
PROXY_NAMES: frozenset[str] = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"})
TOKEN_COUNT_WORDS: frozenset[str] = frozenset({"MAX", "LIMIT", "COUNT", "BUDGET"})

_WHOLE_NUMBER_RE = re.compile(r"[0-9]{1,9}")
_URL_WITH_PASSWORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")
_GIT_HEADER_SECRET_RE = re.compile(
    r"(?:^|\s)(?:authorization\s*:|bearer\s+\S|basic\s+\S)|http\.extraheader", re.IGNORECASE
)
_GIT_CONFIG_RE = re.compile(r"GIT_CONFIG_(?:COUNT|KEY_\d+|VALUE_\d+)")
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_DISABLED_TOGGLE_VALUES: frozenset[str] = frozenset({"", "0", "false", "no", "off"})

# Per-backend environment variables that would divert subscription logins to pay-per-token APIs.
FORBIDDEN_BILLING_ENV: dict[str, tuple[str, ...]] = {
    "claude": (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "CLAUDE_CODE_USE_GATEWAY",
        "CLAUDE_CODE_USE_MANTLE",
        "CLAUDE_CODE_USE_ANTHROPIC_AWS",
        "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    ),
    "codex": ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI"),
    "agy": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"),
    "kilocode": ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"),
}

# Git history mutations denied inside agent stages (controller/user owns git history).
DENY_GIT_HISTORY_COMMANDS: tuple[str, ...] = (
    "git commit",
    "git push",
    "git checkout",
    "git reset",
    "git stash",
    "git branch",
    "git rebase",
    "git merge",
)

# Command prefixes that publish or mutate state outside the local workspace.
PUBLISH_GUARD_COMMANDS: tuple[str, ...] = (
    "git push",
    *(
        f"gh issue {verb}"
        for verb in (
            "create",
            "edit",
            "comment",
            "close",
            "reopen",
            "delete",
            "lock",
            "unlock",
            "pin",
            "unpin",
            "transfer",
            "develop",
        )
    ),
    *(
        f"gh pr {verb}"
        for verb in (
            "create",
            "edit",
            "comment",
            "review",
            "merge",
            "close",
            "reopen",
            "ready",
            "lock",
            "unlock",
            "update-branch",
        )
    ),
    *(f"gh label {verb}" for verb in ("create", "edit", "delete", "clone")),
    *(f"gh release {verb}" for verb in ("create", "edit", "delete", "upload")),
    *(f"gh repo {verb}" for verb in ("create", "edit", "delete", "fork", "rename", "archive", "sync")),
    "gh gist create",
    "gh workflow run",
    "gh run rerun",
    "gh run cancel",
    "gh secret set",
    "gh variable set",
)


_AUTH_HEADER_RE = re.compile(
    r"(?i)(\b(?:authorization|proxy-authorization)\s*:\s*(?:bearer|basic|token)\s+)([^\s\"']+)"
)
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,}|sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|"
    r"AIza[0-9A-Za-z_-]{20,}|xox[baprs]-[0-9A-Za-z-]{12,}|AKIA[0-9A-Z]{16})\b"
)
_URL_CRED_SUB_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@")


def redact_secrets(
    text: str,
    *,
    env: Mapping[str, str] | None = None,
    extra_values: Sequence[str] = (),
) -> str:
    """Redact credentials, embedded URL passwords, auth headers, and secret env values from ``text``."""
    if not text:
        return text
    cleaned = _URL_CRED_SUB_RE.sub(r"\1***:***@", text)
    cleaned = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _KNOWN_TOKEN_RE.sub("[REDACTED]", cleaned)
    secret_vals: set[str] = {v for v in extra_values if isinstance(v, str) and len(v) >= 8}
    if env is not None:
        for name, val in env.items():
            if isinstance(val, str) and len(val) >= 8 and is_secret_env(name, val):
                secret_vals.add(val)
    for val in sorted(secret_vals, key=len, reverse=True):
        if val in cleaned:
            cleaned = cleaned.replace(val, "[REDACTED]")
    return cleaned


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI terminal escape sequences from CLI output."""
    return _ANSI_ESCAPE_RE.sub("", text)


def passed_through_env(env: Mapping[str, str]) -> set[str]:
    """Explicit ``AUTOCODE_PASS_ENV`` opt-in variable names (controller tokens remain excluded)."""
    raw = env.get(PASS_ENV_VAR, "")
    return {name.strip() for name in raw.split(",") if name.strip()}


def _is_token_count(words: list[str], index: int, value: str) -> bool:
    after = words[index + 1] if index + 1 < len(words) else None
    before = words[index - 1] if index else None
    return (
        words[index].endswith("TOKEN")
        and bool(_WHOLE_NUMBER_RE.fullmatch(value))
        and (after in TOKEN_COUNT_WORDS or before == "MAX")
    )


def is_secret_env(name: str, value: str) -> bool:
    """True if ``(name, value)`` looks like a credential or contains an embedded URL password."""
    upper = name.upper()
    if upper in CONTROL_TOKEN_ENV_VARS:
        return True
    if _URL_WITH_PASSWORD_RE.search(value):
        return True
    if upper.startswith("AUTOCODE_") or upper in PROXY_NAMES:
        return False
    words = upper.split("_")
    return any(
        word in SECRET_WORDS or (word.endswith(SECRET_ENDINGS) and not _is_token_count(words, index, value))
        for index, word in enumerate(words)
    )


def withheld_env_names(env: Mapping[str, str]) -> list[str]:
    """Sorted list of variable names (never values) removed by ``scrub_env``."""
    keep = passed_through_env(env)
    git_config_keys = {name for name in env if _GIT_CONFIG_RE.fullmatch(name)}
    git_config_has_secret = any(
        _URL_WITH_PASSWORD_RE.search(env[name]) or _GIT_HEADER_SECRET_RE.search(env[name]) for name in git_config_keys
    )
    # Atomic group opt-in: a secret-bearing GIT_CONFIG_* group is kept only if EVERY present key is opted in.
    git_group_all_kept = bool(git_config_keys) and git_config_keys.issubset(keep)
    return sorted(
        name
        for name, value in env.items()
        if name.upper() in CONTROL_TOKEN_ENV_VARS
        or name.upper() in RUNNER_ONLY_ENV_VARS
        or (
            (git_config_has_secret and not git_group_all_kept)
            if name in git_config_keys
            else (name not in keep and is_secret_env(name, value))
        )
    )


def scrub_env(
    env: Mapping[str, str],
    *,
    extra_strip: Sequence[str] = (),
) -> dict[str, str]:
    """Return a clean child environment stripped of secrets, controller tokens, and ``extra_strip``."""
    removed = set(withheld_env_names(env))
    extra_upper = {name.upper() for name in extra_strip}
    return {name: value for name, value in env.items() if name not in removed and name.upper() not in extra_upper}


def check_forbidden_billing_env(backend: str, env: Mapping[str, str]) -> list[str]:
    """Return any active forbidden billing variables present in ``env`` for ``backend``."""
    forbidden = FORBIDDEN_BILLING_ENV.get(backend, ())
    present: list[str] = []
    for var in forbidden:
        val = env.get(var)
        if val is None:
            continue
        cleaned = val.strip()
        if not cleaned:
            continue
        if "_USE_" in var and cleaned.lower() in _DISABLED_TOGGLE_VALUES:
            continue
        present.append(var)
    return present


def withheld_credential_hint(names: Sequence[str]) -> str:
    """Names-only opt-in hint for authentication failures; never reveals secret values."""
    candidates = sorted(
        {
            name
            for name in names
            if isinstance(name, str) and _ENV_NAME_RE.fullmatch(name) and name.upper() not in _NON_CREDENTIAL_WITHHELD
        }
    )
    if not candidates:
        return ""
    return (
        "Credential-like environment variables were withheld: "
        + ", ".join(candidates)
        + f". If this provider requires one, explicitly name only the required variables in {PASS_ENV_VAR}."
    )


def claude_disallowed_publish_rules(*, include_git_history: bool = True) -> tuple[str, ...]:
    """Claude Code ``--disallowedTools`` patterns blocking external publish and git history mutations."""
    commands: list[str] = list(PUBLISH_GUARD_COMMANDS)
    if include_git_history:
        for cmd in DENY_GIT_HISTORY_COMMANDS:
            if cmd not in commands:
                commands.append(cmd)
    return tuple(f"Bash({command}:*)" for command in commands)


def bash_publish_denials(existing: str | Mapping[str, str] | None = None) -> dict[str, str]:
    """OpenCode/Kilo ordered bash permission map appending publish denials last (last-match-wins)."""
    if isinstance(existing, str):
        patterns: dict[str, str] = {"*": existing}
    elif isinstance(existing, Mapping):
        patterns = {str(k): str(v) for k, v in existing.items()}
    elif existing is None:
        patterns = {}
    else:
        raise ValueError("bash permission must be an action string or pattern mapping")
    if set(patterns.values()) == {"deny"} and patterns.get("*") == "deny":
        return patterns
    for command in PUBLISH_GUARD_COMMANDS:
        for pattern in (command, f"{command} *"):
            patterns.pop(pattern, None)
            patterns[pattern] = "deny"
    return patterns
