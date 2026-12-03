"""Model profiles for live runs.

A profile is part of the evidence: two results are comparable only when their
profiles match, or when the profile is the variable under test.
"""

from __future__ import annotations

ROLES = ("requirements", "planner", "reviewer", "builder", "validator", "resolver", "completion")

PROFILES = {
    # Freeze the 2026-10-02 production defaults for paired full-build tests.
    # Both arms keep normal recovery/escalation and independent verification.
    "build-comparison": {
        "provider": "opencode",
        "models": {
            "requirements": "zai-coding-plan/glm-5.3",
            "planner": "zai-coding-plan/glm-5.3",
            "reviewer": "openai/gpt-6-sol",
            "builder": "zai-coding-plan/glm-5.3",
            "validator": "openai/gpt-6-sol",
            "completion": "openai/gpt-6-sol",
            "resolver": "openai/gpt-6-astra",
        },
        "effort": {
            "requirements": "low",
            "planner": "high",
            "reviewer": "high",
            "builder": "high",
            "validator": "high",
            "completion": "medium",
            "resolver": "high",
        },
        "extra": ["--resolver-model", "openai/gpt-6-astra", "--resolver-reasoning-effort", "high"],
    },
    # Bounded qualification using the same OAuth models as the September 29
    # smoke test. Pin execution roles and the Investigator: recovery must not
    # move a checker to GLM or use Kilo's non-OpenAI Investigator default.
    "codex-only": {
        "provider": "opencode",
        "models": {
            "requirements": "openai/gpt-5.6-terra",
            "planner": "openai/gpt-5.6-terra",
            "reviewer": "openai/gpt-5.6-sol",
            "builder": "openai/gpt-5.6-terra",
            "validator": "openai/gpt-5.6-sol",
            "completion": "openai/gpt-5.6-sol",
            "resolver": "openai/gpt-5.6-sol",
        },
        "effort": {role: "medium" for role in ROLES},
        "extra": [
            "--engine",
            "opencode",
            "--investigator-model",
            "openai/gpt-5.6-sol",
            "--resolver-model",
            "openai/gpt-5.6-sol",
            "--max-parallel-builders",
            "1",
            "--pin-model-role",
            "astra",
            "--pin-model-role",
            "builder",
            "--pin-model-role",
            "tester",
            "--pin-model-role",
            "completion",
        ],
    },
    # Explicit bounded live visual-repair route matching the approved Native20 role models.
    # This fixture retains its own shorter time and call limits; it is not Native20 acceptance.
    "native20-ui-repair": {
        "provider": "opencode",
        "models": {
            "requirements": "zai-coding-plan/glm-5.3-flash",
            "planner": "zai-coding-plan/glm-5.3",
            "reviewer": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "builder": "zai-coding-plan/glm-5.3",
            "validator": "openai/gpt-6-sol",
            "completion": "openai/gpt-6-sol",
            "resolver": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
        },
        "effort": {role: "high" for role in ROLES},
        "extra": [
            "--engine",
            "opencode",
            "--resolver-model",
            "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--resolver-reasoning-effort",
            "high",
            "--pin-model-role",
            "astra",
            "--pin-model-role",
            "builder",
            "--pin-model-role",
            "tester",
            "--pin-model-role",
            "completion",
        ],
    },
    # Runner defaults: no pinned model flags; new runs select from connected accounts.
    "default": {"provider": "opencode", "passthrough": True},
    "glm53": {
        "provider": "kilocode",
        "models": {role: "zai-coding-plan/glm-5.3" for role in ROLES},
        "effort": {
            "planner": "max",
            "reviewer": "high",
            "completion": "high",
            "builder": "low",
            "requirements": "low",
            "resolver": "high",
        },
    },
    # Verifier differs from producer: OpenAI GPT checks GLM work and GLM checks GPT work.
    # This profile pairs GLM with OpenAI; it is not a restriction on other profiles.
    # OpenAI models go through the ChatGPT login.
    "glm53-openai": {
        "provider": "opencode",
        "models": {
            "requirements": "zai-coding-plan/glm-5.3",
            "planner": "zai-coding-plan/glm-5.3",
            "reviewer": "openai/gpt-6-sol",
            "builder": "openai/gpt-6-sol",
            "validator": "zai-coding-plan/glm-5.3",
            "completion": "zai-coding-plan/glm-5.3",
            "resolver": "openai/gpt-6-astra",
        },
        "effort": {
            "requirements": "low",
            "planner": "high",
            "reviewer": "high",
            "builder": "medium",
            "validator": "high",
            "completion": "high",
            "resolver": "high",
        },
    },
    # GLM and MiMo only, through OpenCode: one way to make the live run before a pull request (AGENTS.md).
    # Same routes as the trial harness's 2026-09-26 glm53-mimo profile.
    # Each checker is the other family from its producer (GLM plans, MiMo reviews the plan;
    # MiMo builds, GLM validates and completes), as AutoCode's cross-model check requires.
    # The Investigator and Resolver are pinned so recovery does not route to OpenAI.
    # MiMo reasons silently for long stretches: keep --max-stage-seconds at 900 or more.
    "glm53-mimo": {
        "provider": "opencode",
        "models": {
            "requirements": "zai-coding-plan/glm-5.3",
            "planner": "zai-coding-plan/glm-5.3",
            "reviewer": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "builder": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "validator": "zai-coding-plan/glm-5.3",
            "completion": "zai-coding-plan/glm-5.3",
            "resolver": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
        },
        "effort": {
            "requirements": "low",
            "planner": "high",
            "reviewer": "high",
            "builder": "medium",
            "validator": "high",
            "completion": "high",
            "resolver": "high",
        },
        "extra": [
            "--resolver-model",
            "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--resolver-reasoning-effort",
            "high",
            "--investigator-model",
            "zai-coding-plan/glm-5.3",
        ],
    },
    # glm53-mimo with Requirements on MiMo too (#3603): the same routes, so a requirements_gather change is
    # exercised by both model families. MiMo then also reviews the plan; the Planner stays on GLM.
    "glm53-mimo-requirements-mimo": {
        "provider": "opencode",
        "models": {
            "requirements": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "planner": "zai-coding-plan/glm-5.3",
            "reviewer": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "builder": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "validator": "zai-coding-plan/glm-5.3",
            "completion": "zai-coding-plan/glm-5.3",
            "resolver": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
        },
        "effort": {
            "requirements": "medium",
            "planner": "high",
            "reviewer": "high",
            "builder": "medium",
            "validator": "high",
            "completion": "high",
            "resolver": "high",
        },
        "extra": [
            "--resolver-model",
            "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--resolver-reasoning-effort",
            "high",
            "--investigator-model",
            "zai-coding-plan/glm-5.3",
        ],
    },
    # GLM and MiMo through the Kilo Code provider only: the same family split as glm53-mimo
    # (GLM plans and validates, MiMo reviews the plan and builds). GLM uses the Z.AI Coding
    # Plan route and MiMo the Xiaomi Token Plan route. kilo/xiaomi/... is not used: it bills the
    # Kilo Gateway and fails with HTTP 402 without prepaid credits.
    "glm-mimo-kilo": {
        "provider": "kilocode",
        "models": {
            "requirements": "zai-coding-plan/glm-5.3",
            "planner": "zai-coding-plan/glm-5.3",
            "reviewer": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "builder": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "validator": "zai-coding-plan/glm-5.3",
            "completion": "zai-coding-plan/glm-5.3",
            "resolver": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
        },
        # Match the bundled Kilo GLM default: its native variants exclude medium.
        "effort": {
            "requirements": "high",
            "planner": "high",
            "reviewer": "high",
            "builder": "medium",
            "validator": "high",
            "completion": "high",
            "resolver": "high",
        },
        "extra": [
            "--resolver-model",
            "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--resolver-reasoning-effort",
            "high",
            "--investigator-model",
            "zai-coding-plan/glm-5.3",
        ],
    },
    # glm-mimo-kilo with Requirements on MiMo too (#3603): same Kilo split, exercising MiMo on requirements_gather.
    "glm-mimo-kilo-requirements-mimo": {
        "provider": "kilocode",
        "models": {
            "requirements": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "planner": "zai-coding-plan/glm-5.3",
            "reviewer": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "builder": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "validator": "zai-coding-plan/glm-5.3",
            "completion": "zai-coding-plan/glm-5.3",
            "resolver": "xiaomi-token-plan-sgp/mimo-v2.6-pro",
        },
        "effort": {
            "requirements": "high",
            "planner": "high",
            "reviewer": "high",
            "builder": "medium",
            "validator": "high",
            "completion": "high",
            "resolver": "high",
        },
        "extra": [
            "--resolver-model",
            "xiaomi-token-plan-sgp/mimo-v2.6-pro",
            "--resolver-reasoning-effort",
            "high",
            "--investigator-model",
            "zai-coding-plan/glm-5.3",
        ],
    },
    # Every role on OpenAI via the ChatGPT login (user 2026-09-27, while the Z.AI plan
    # was out of quota). Each verifier is a different model from its producer
    # (planner astra / plan reviewer sol; builder sol / validator astra / completion
    # luna), which AutoCode's cross-model check requires; the independence is weaker
    # than across vendors, so results are comparable only with other openai-only runs.
    "openai-only": {
        "provider": "opencode",
        "models": {
            "requirements": "openai/gpt-6-luna",
            "planner": "openai/gpt-6-astra",
            "reviewer": "openai/gpt-6-sol",
            "builder": "openai/gpt-6-sol",
            "validator": "openai/gpt-6-astra",
            "completion": "openai/gpt-6-luna",
            "resolver": "openai/gpt-6-astra",
        },
        "effort": {
            "requirements": "medium",
            "planner": "high",
            "reviewer": "high",
            "builder": "medium",
            "validator": "high",
            "completion": "medium",
            "resolver": "high",
        },
    },
    # GoCode cross-model scorecard (RELIABILITY.md live cases): Luna drafts requirements
    # and the plan; Terra builds; Sol reviews, validates and completes; Astra resolves.
    # The gocode provider sets its own child env; strip OPENAI_API_KEY / CODEX_API_KEY /
    # OPENAI_BASE_URL from the AutoCode process (docs/providers.md, "GoCode").
    "gocode-cross": {
        "provider": "gocode",
        "models": {
            "requirements": "gpt-5.6-luna",
            "planner": "gpt-5.6-luna",
            "reviewer": "gpt-5.6-sol",
            "builder": "gpt-5.6-terra",
            "validator": "gpt-5.6-sol",
            "completion": "gpt-5.6-sol",
            "resolver": "gpt-6-astra",
        },
        "effort": {role: "medium" for role in ROLES},
        "extra": [
            "--max-stage-seconds",
            "1200",
            "--investigator-model",
            "gpt-5.6-sol",
            "--resolver-model",
            "gpt-6-astra",
        ],
    },
    # Claude Code tiers (RELIABILITY.md live cases) on the built-in claude provider (tools/providers/claude.py,
    # #717): Sonnet drafts requirements and the plan and validates; Opus reviews the plan, resolves and completes;
    # Haiku builds. No token cap: Claude counts cache reads as input, so a 6M cap stopped runs that had cost $4;
    # the guard rails are --max-stage-seconds and the harness timeout. The Investigator pin equals today's
    # default (the Plan Reviewer's model) and keeps recovery on the Claude login.
    "claude-tiers": {
        "provider": "claude",
        "models": {
            "requirements": "claude-sonnet-5-5",
            "planner": "claude-sonnet-5-5",
            "reviewer": "claude-opus-5-5",
            "builder": "claude-haiku-4-5-20251001",
            "validator": "claude-sonnet-5-5",
            "resolver": "claude-opus-5-5",
            "completion": "claude-opus-5-5",
        },
        "effort": {role: "medium" for role in ROLES},
        "extra": ["--max-stage-seconds", "1200", "--investigator-model", "claude-opus-5-5"],
    },
    # The same Claude Code tiers as a chat starts them (Slow lane: --spec-first, docs/task-run.md): Requirements
    # talks with the person until it understands the request. Used to compare ways of gathering requirements
    # on short briefs whose full specification only the scenario's person holds ([person] spec).
    "claude-tiers-chat": {
        "provider": "claude",
        "models": {
            "requirements": "claude-sonnet-5-5",
            "planner": "claude-sonnet-5-5",
            "reviewer": "claude-opus-5-5",
            "builder": "claude-haiku-4-5-20251001",
            "validator": "claude-sonnet-5-5",
            "resolver": "claude-opus-5-5",
            "completion": "claude-opus-5-5",
        },
        "effort": {role: "medium" for role in ROLES},
        "extra": ["--max-stage-seconds", "1200", "--investigator-model", "claude-opus-5-5", "--spec-first"],
    },
    # The same Claude Code tiers on the fast lane (--fast-lane, docs/adaptive-planning.md#fast-lane): no Plan
    # Reviewer on the first draft and one combined review. Paired with claude-tiers to measure what the fast lane
    # changes on the same tasks before AutoCode may take it by itself (#4251).
    "claude-tiers-fast": {
        "provider": "claude",
        "models": {
            "requirements": "claude-sonnet-5-5",
            "planner": "claude-sonnet-5-5",
            "reviewer": "claude-opus-5-5",
            "builder": "claude-haiku-4-5-20251001",
            "validator": "claude-sonnet-5-5",
            "resolver": "claude-opus-5-5",
            "completion": "claude-opus-5-5",
        },
        "effort": {role: "medium" for role in ROLES},
        "extra": ["--max-stage-seconds", "1200", "--investigator-model", "claude-opus-5-5", "--fast-lane"],
    },
}
# The claude-tiers routes with a triage model (Sonnet) picking every later stage's model and level, right after
# Requirements or at the plan approval (scenarios/harness/triage.py). Paired with claude-tiers to measure whether a
# triage model beats fixed routes before AutoCode chooses models that way (owner request 2026-11-29).
for _name, _at in (("claude-tiers-triage-requirements", "requirements"), ("claude-tiers-triage-plan", "plan")):
    PROFILES[_name] = {**PROFILES["claude-tiers"], "triage": {"at": _at, "model": "claude-sonnet-5-5"}}
# The same triage after Requirements, raise-only: no stage below its claude-tiers route.
PROFILES["claude-tiers-triage-raise"] = {
    **PROFILES["claude-tiers"],
    "triage": {"at": "requirements", "model": "claude-sonnet-5-5", "floor": True},
}

# Kilo on a ChatGPT login and the Z.AI Coding Plan, no Claude (owner request 2026-11-29): the bundled Kilo
# routes (tools/providers/configs/kilocode.toml), with GLM on the Z.AI Coding Plan. GLM-5.3 plans; GPT-5.6 Terra
# builds; GPT-5.6 Sol reviews the plan, tests, completes and resolves. The Investigator is pinned to Sol so
# recovery stays on these logins.
PROFILES["kilo-tiers"] = {
    "provider": "kilocode",
    "models": {
        "requirements": "zai-coding-plan/glm-5.3",
        "planner": "zai-coding-plan/glm-5.3",
        "reviewer": "openai/gpt-5.6-sol",
        "builder": "openai/gpt-5.6-terra",
        "validator": "openai/gpt-5.6-sol",
        "resolver": "openai/gpt-5.6-sol",
        "completion": "openai/gpt-5.6-sol",
    },
    "effort": {
        "requirements": "low",
        "planner": "high",
        "reviewer": "high",
        "builder": "medium",
        "validator": "high",
        "resolver": "high",
        "completion": "medium",
    },
    "extra": ["--max-stage-seconds", "1200", "--investigator-model", "openai/gpt-5.6-sol"],
}
# Raise-only triage on the Kilo routes, asked of GPT-5.6 Sol through Kilo.
PROFILES["kilo-tiers-triage-raise"] = {
    **PROFILES["kilo-tiers"],
    "triage": {"at": "requirements", "family": "kilo", "model": "openai/gpt-5.6-sol", "floor": True},
}
# Antigravity CLI (agy) on a signed-in Google account, Gemini models only: AutoCode's own agy routes
# (tools/providers/agy.py DEFAULT_MODELS: Gemini 4 Hydrogen drafts and builds, Gemini 4 Neon reviews, tests and
# completes, all at medium), the Investigator on Neon.
PROFILES["agy-tiers"] = {
    "provider": "agy",
    "models": {
        "requirements": "gemini-4-hydrogen",
        "planner": "gemini-4-hydrogen",
        "reviewer": "gemini-4-neon",
        "builder": "gemini-4-hydrogen",
        "validator": "gemini-4-neon",
        "resolver": "gemini-4-neon",
        "completion": "gemini-4-neon",
    },
    "effort": {
        stage: "medium"
        for stage in ("requirements", "planner", "reviewer", "builder", "validator", "resolver", "completion")
    },
    "extra": ["--max-stage-seconds", "1200", "--investigator-model", "gemini-4-neon"],
}
# Raise-only triage on the agy routes, asked of Gemini 4 Neon through agy.
PROFILES["agy-tiers-triage-raise"] = {
    **PROFILES["agy-tiers"],
    "triage": {"at": "requirements", "family": "agy", "model": "gemini-4-neon", "floor": True},
}

# Ablation arm B (owner request 2026-11-30): a lean flow on the claude-tiers routes. Requirements, the Planner and
# the Builder as in claude-tiers, with no Plan Reviewer on the first draft and one combined testing/completion
# check (--fast-lane), and that check, with the Tester it can escalate to, on another family: GLM-5.3 on the
# Z.AI Coding Plan through Kilo. The regression proof and changed-code gates still run. Paired with claude-tiers and a plain build plus one
# rival review (scenarios/harness/build_review.py) to measure what the full pipeline's stages add.
PROFILES["claude-lean-verify"] = {
    **PROFILES["claude-tiers"],
    "models": {
        **PROFILES["claude-tiers"]["models"],
        "validator": "zai-coding-plan/glm-5.3",
        "completion": "zai-coding-plan/glm-5.3",
    },
    "effort": {**PROFILES["claude-tiers"]["effort"], "validator": "high", "completion": "high"},
    "extra": [
        *PROFILES["claude-tiers"]["extra"],
        "--fast-lane",
        "--role-transport",
        "tester=kilocode",
        "--role-transport",
        "completion=kilocode",
    ],
}

# Ablation arm E's first half (owner request 2026-12-02): the claude-tiers planning stages alone (--plan-only).
# Requirements, the Planner and the Plan Reviewer run as in claude-tiers and the run ends at the plan the
# scenario's person accepts. A plain agent then builds to that plan and `autocode verify` checks its change
# (scenarios/harness/build_check.py --plan). This run builds nothing, so its own verdict is never a pass.
PROFILES["claude-plan-only"] = {
    **PROFILES["claude-tiers"],
    "extra": [*PROFILES["claude-tiers"]["extra"], "--plan-only"],
}

# Cross-vendor subscription hybrid: GLM-5.4 on the Z.AI Coding Plan plans and builds (low/high), while
# Antigravity CLI (agy) independently reviews plans, tests and completes on Gemini 4 Neon.
PROFILES["glm54-agy"] = {
    "provider": "kilocode",
    "models": {
        "requirements": "zai-coding-plan/glm-5.4",
        "planner": "zai-coding-plan/glm-5.4",
        "reviewer": "gemini-4-neon",
        "builder": "zai-coding-plan/glm-5.4",
        "validator": "gemini-4-neon",
        "resolver": "zai-coding-plan/glm-5.4",
        "completion": "gemini-4-neon",
    },
    "effort": {
        "requirements": "low",
        "planner": "high",
        "reviewer": "high",
        "builder": "high",
        "validator": "high",
        "resolver": "high",
        "completion": "high",
    },
    "extra": [
        "--max-stage-seconds",
        "1200",
        "--role-transport",
        "plan_reviewer=agy",
        "--role-transport",
        "tester=agy",
        "--role-transport",
        "completion=agy",
    ],
}

# AutoCode's CLI still names these flags after the internal stage names (see docs/models.md).
MODEL_FLAGS = {
    "requirements": "--requirements-model",
    "planner": "--planner-model",
    "reviewer": "--plan-reviewer-model",
    "builder": "--builder-model",
    "validator": "--tester-model",
    "resolver": "--task-planner-model",
    "completion": "--completion-model",
}
EFFORT_FLAGS = {
    "requirements": "--requirements-reasoning-effort",
    "planner": "--planner-reasoning-effort",
    "reviewer": "--plan-reviewer-reasoning-effort",
    "builder": "--reasoning-effort",
    "validator": "--tester-reasoning-effort",
    "resolver": "--task-planner-reasoning-effort",
    "completion": "--completion-reasoning-effort",
}


def resolve(name: str) -> dict:
    if name not in PROFILES:
        raise ValueError(f"unknown profile {name!r}; choose one of: {', '.join(sorted(PROFILES))}")
    return PROFILES[name]


def with_provider(profile: dict, provider: str | None) -> dict:
    """The same routes through another provider (``--provider``): any tool AutoCode can drive."""
    return {**profile, "provider": provider} if provider else profile


def flags(profile: dict) -> list[str]:
    result = ["--provider", profile["provider"], "--joint-planning", *profile.get("extra", [])]
    if profile.get("passthrough"):
        return result
    for role in ROLES:
        result += [MODEL_FLAGS[role], profile["models"][role]]
        if profile.get("effort", {}).get(role):
            result += [EFFORT_FLAGS[role], profile["effort"][role]]
    return result
