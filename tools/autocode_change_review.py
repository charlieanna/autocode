"""The second half of `autocode verify`: one read-only review of the change by another vendor's model.

Owner decision 2026-11-30 (AGENTS.md, "Verify a change" needs no plan): after the clean test replay
(autocode_change_check), one model call reads the diff and the replay's results and reports the defects
the change introduces. It is a check, not a stage: it plans nothing, edits nothing, and asks nothing.

Which model reviews is decided here, never asked. The tool that wrote the change (``producer``) is the
one the person names with ``--producer``, else the agent that started this command when it says so in
its environment, else the project's ``engine`` setting. The markers are the ones each tool is seen to set
for the commands it runs: ``GEMINI_CLI=1`` (Gemini CLI), ``CODEX_THREAD_ID`` or ``CODEX_SESSION_ID`` set or
``CODEX_CI=1`` (Codex), ``ANTIGRAVITY_AGENT=1`` (Antigravity CLI) and ``CLAUDECODE=1`` (Claude Code). Codex
and Antigravity CLI pass their parent's environment on, so their markers win over ``CLAUDECODE=1``; when
both are set the caller is not detected and the project's engine decides (#4505). Only observed markers
are used: a supported tool that sets none stays undetected. The reviewer is the first signed-in tool of another vendor for that producer, by the
same table and sign-in checks a run's second-vendor checks use (autocode_second_vendor), with that
tool's Completion Reviewer model. With no producer known, the first signed-in of the four tools reviews,
and the report says the reviewer's independence is unknown; ``--producer person`` says the person wrote it,
so any signed-in tool reviews it independently. When no tool of another vendor is signed in, the first
signed-in tool reviews it anyway, and the report says the review is by the same vendor and why (#4362):
on a machine with only Claude Code, the commonest first setup, a change was otherwise never reviewed.
With none signed in, no call is made and the report says why; the test replay still stands.

The call goes through the same bounded, supervised single-launch path as the model-access preflight
(provider_conformance_transport.execute), read-only, with its events, prompt, schema and answer saved
under the check's evidence directory. An answer that does not fit SCHEMA is reported as not established,
never as a pass, and is not retried.

Layer: runtime, over the provider facades and the second-vendor table; imports nothing above them.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import types
from collections.abc import Callable, Mapping
from pathlib import Path

try:
    from . import autocode_change_report as report_text
    from . import autocode_git_staging as git_staging
    from . import autocode_living_context as living_context
    from . import autocode_model_identity as model_identity
    from . import autocode_project_config as project_config
    from . import autocode_prompts as prompts
    from . import autocode_providers as providers
    from . import autocode_second_vendor as second_vendor
    from . import autocode_stage_choices as stage_choices
    from . import autocode_stage_guard as stage_guard
    from . import autocode_util as util
    from . import provider_conformance_transport as transport
except ImportError:
    import autocode_change_report as report_text
    import autocode_git_staging as git_staging
    import autocode_living_context as living_context
    import autocode_model_identity as model_identity
    import autocode_project_config as project_config
    import autocode_prompts as prompts
    import autocode_providers as providers
    import autocode_second_vendor as second_vendor
    import autocode_stage_choices as stage_choices
    import autocode_stage_guard as stage_guard
    import autocode_util as util
    import provider_conformance_transport as transport

TOOLS = ("claude", "codex", "agy", "gemini")
# The person wrote the change: no coding tool did, so any signed-in tool reviews it independently (#4362).
PERSON = "person"
PRODUCERS = (*TOOLS, PERSON)
# A reviewer with no known producer: the tools in the order a run with no backend named takes them.
ANY_ORDER = ("codex", "claude", "agy", "gemini")
PRODUCER_FAMILY = {"claude": "claude", "codex": "openai", "agy": "gemini", "gemini": "gemini"}
ROLE = "completion"
TIMEOUT_SECONDS = 900
# The diff the prompt carries, in characters; a longer one is cut at a file boundary and the prompt says so.
MAX_DIFF = 200_000
# The diff of the check's first observation, saved in its evidence directory: what the review reads.
DIFF_FILE = "change.diff"
SCHEMA = util.model_output_schema(
    {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["approve", "request_changes", report_text.UNVERIFIED]},
            "summary": {"type": "string"},
            "unverified": {"type": "array", "items": {"type": "string"}},
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string"},
                        "lines": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                        "severity": {"type": "string", "enum": ["blocking", "advisory"]},
                        "summary": {"type": "string"},
                    },
                },
            },
        },
    }
)


def producer(given: str | None, workspace, environ: Mapping[str, str] | None = None) -> tuple[str | None, str]:
    """The tool that wrote the change and how that is known: the flag, the calling agent, or the project."""
    environ = os.environ if environ is None else environ
    if given:
        return given, "--producer"
    codex = bool(environ.get("CODEX_THREAD_ID") or environ.get("CODEX_SESSION_ID")) or environ.get("CODEX_CI") == "1"
    agy = environ.get("ANTIGRAVITY_AGENT") == "1"
    both = "Codex and Antigravity CLI markers are both set" if codex and agy else ""
    if not both:
        if codex:
            return "codex", "started from Codex"
        if agy:
            return "agy", "started from Antigravity CLI"
        if environ.get("GEMINI_CLI") == "1":
            return "gemini", "started from Gemini CLI"
        if environ.get("CLAUDECODE") == "1":
            return "claude", "started from Claude Code"
    try:
        engine = project_config.read(workspace).get("engine")
    except ValueError:
        engine = None
    if engine and engine[0] in TOOLS:
        return str(engine[0]), "; ".join(filter(None, (both, f"the project's engine ({engine[1]})")))
    return None, "; ".join(filter(None, (both, "unknown")))


def _classify_reason(reason: str, *, timed_out: bool = False, not_installed: bool = False) -> tuple[str, str]:
    if not_installed:
        return "not_installed", "not installed"
    lower = reason.lower()
    if timed_out or "timed out" in lower:
        detail = reason if "retry" in lower else f"{reason} (timeout; retry may succeed)"
        return "timeout", detail
    if any(marker in lower for marker in ("bill", "api key", "apikey", "api_key", "login mode", "subscription")):
        return "billing", reason
    if "not signed in" in lower or "not logged in" in lower:
        return "not_signed_in", reason
    return "error", reason


def _record_attempt(
    tried: dict[str, dict],
    name: str,
    reason: str,
    *,
    timed_out: bool = False,
    not_installed: bool = False,
) -> None:
    if name in tried:
        return
    kind, detail = _classify_reason(reason, timed_out=timed_out, not_installed=not_installed)
    tried[name] = {"provider": name, "kind": kind, "reason": detail}


def _format_attempts(tried: dict[str, dict]) -> str:
    return "; ".join(f"{name} — {entry['reason']}" for name, entry in tried.items())


def _provider_executable(name: str, facade) -> str:
    config = getattr(facade, "_config", None)
    if isinstance(config, dict):
        command = config.get("command") or []
        if command:
            return str(command[0])
    return name


def _default_provider_choice(
    producer_tool: str | None,
    workspace,
    resolve: Callable,
    which: Callable | None,
    default_choice: Callable | None,
    tried: dict[str, dict],
) -> dict | None:
    """Fallback to the user's configured default provider (what `doctor` reports ready) when built-ins cannot run (#4407)."""
    picker = default_choice or providers.default_choice
    try:
        name, source = picker()
    except (OSError, ValueError) as error:
        if default_choice is not None:
            _record_attempt(tried, "default_provider", str(error).splitlines()[0] or type(error).__name__)
        return None
    if not name or name == providers.ENGINE_ONLY or name in ANY_ORDER:
        return None
    if source == "built-in default":
        # Don't probe unconfigured opencode when no user config explicitly selected a provider and opencode is absent.
        found = which or shutil.which
        if not found(name):
            return None
    try:
        facade = resolve(name)
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        if source != "built-in default":
            _record_attempt(tried, name, str(error).splitlines()[0] or type(error).__name__)
        return None
    exe = _provider_executable(name, facade)
    if which is not None:
        if not which(exe) and (exe == name or not which(name)):
            if source != "built-in default":
                _record_attempt(tried, name, "not installed", not_installed=True)
            return None
    elif not shutil.which(exe) and not Path(exe).is_file():
        if source != "built-in default":
            _record_attempt(tried, name, "not installed", not_installed=True)
        return None
    model = None
    effort = None
    if default_choice is None or getattr(facade, "CONFIGURED", False):
        try:
            saved = stage_choices.load().get(name, {}).get(ROLE)
        except (OSError, ValueError):
            saved = None
        if isinstance(saved, dict) and saved.get("model"):
            model = saved["model"]
            effort = saved.get("effort")
    if not model:
        model = (getattr(facade, "DEFAULT_MODELS", None) or {}).get(ROLE)
    if not effort:
        effort = (getattr(facade, "DEFAULT_REASONING_EFFORTS", None) or {}).get(ROLE)
    if not model:
        _record_attempt(tried, name, "no Completion Reviewer model configured")
        return None
    try:
        second_vendor.signed_in(facade, {ROLE: model}, workspace)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        reason = str(error).splitlines()[0] if str(error) else type(error).__name__
        _record_attempt(tried, name, reason, timed_out=isinstance(error, subprocess.TimeoutExpired))
        return None
    if producer_tool == PERSON:
        independent = True
        same_family = False
    elif producer_tool in PRODUCER_FAMILY:
        fam = model_identity.family(model)
        same_family = not model_identity.router(model) and fam == PRODUCER_FAMILY[producer_tool]
        independent = not model_identity.router(model) and fam in model_identity.FAMILIES and not same_family
    else:
        independent = False
        same_family = False
    chosen: dict = {
        "provider": name,
        "label": getattr(facade, "LABEL", name),
        "model": model,
        "independent": independent,
    }
    if effort and effort != "default":
        chosen["effort"] = effort
    if same_family:
        chosen["_same_family"] = True
    return chosen


def choose(
    producer_tool: str | None,
    workspace,
    *,
    decide: Callable = second_vendor.decide,
    resolve: Callable = providers.resolve,
    which: Callable | None = None,
    default_choice: Callable | None = None,
) -> dict:
    """``{"provider", "label", "model", "independent"}`` for the reviewer, or ``{"unavailable": reason}``.

    A reviewer of the producer's own vendor also has ``same_vendor``, the reason no other vendor could."""
    if os.environ.get(second_vendor.OFF_SWITCH, "").strip().lower() == "off":
        # The test suites switch second-vendor checks off: a real signed-in tool must never review a fixture.
        return {"unavailable": f"Reviews by another vendor are switched off here ({second_vendor.OFF_SWITCH}=off)"}
    args = types.SimpleNamespace()
    checks = {} if which is None else {"which": which}
    tried: dict[str, dict] = {}
    if producer_tool and producer_tool != PERSON:
        decision = decide(args, producer_tool, workspace=workspace, resolve=resolve, **checks)
        if decision and decision.get("roles"):
            model = decision["roles"].get(ROLE) or next(iter(decision["roles"].values()))
            return {"provider": decision["provider"], "label": decision["label"], "model": model, "independent": True}
        for attempt in (decision or {}).get("attempts") or []:
            _record_attempt(
                tried,
                attempt["provider"],
                attempt.get("reason", ""),
                timed_out=bool(attempt.get("timed_out")),
                not_installed=bool(attempt.get("not_installed")),
            )
        reason = (decision or {}).get("unavailable") or "no tool of another vendor is installed and signed in"
        label = getattr(resolve(producer_tool), "LABEL", producer_tool)
        fallback = _first_signed_in(workspace, resolve, which, tried)
        others = {name for name, _ in second_vendor.SECOND_VENDORS.get(producer_tool, ())}
        if fallback and fallback["provider"] in others:
            return fallback | {"independent": True}
        configured = _default_provider_choice(producer_tool, workspace, resolve, which, default_choice, tried)
        if configured and configured["independent"]:
            configured.pop("_same_family", None)
            return configured
        if fallback:
            detail = _format_attempts(tried) if len(tried) > 1 else reason
            return fallback | {"same_vendor": f"no second vendor can review a change {label} wrote: {detail}"}
        if configured:
            same_family = configured.pop("_same_family", False)
            if same_family:
                detail = _format_attempts(tried) if len(tried) > 1 else reason
                configured["same_vendor"] = f"no second vendor can review a change {label} wrote: {detail}"
            return configured
        if tried and any(entry["kind"] != "not_installed" for entry in tried.values()):
            return {
                "unavailable": f"No reviewer could run for a change {label} wrote: {_format_attempts(tried)}",
                "candidates": list(tried.values()),
            }
        return {"unavailable": f"No second vendor can review a change {label} wrote: {reason}"}
    chosen = _first_signed_in(workspace, resolve, which, tried)
    if chosen:
        # A change the person wrote has no model author, so whichever tool reviews it is independent of it.
        return chosen | {"independent": producer_tool == PERSON}
    configured = _default_provider_choice(producer_tool, workspace, resolve, which, default_choice, tried)
    if configured:
        configured.pop("_same_family", None)
        return configured
    if tried and any(entry["kind"] != "not_installed" for entry in tried.values()):
        return {
            "unavailable": f"No reviewer could run: {_format_attempts(tried)}",
            "candidates": list(tried.values()),
        }
    return {"unavailable": "No Claude Code, Codex, Antigravity CLI or Gemini CLI is installed and signed in"}


def _first_signed_in(
    workspace, resolve: Callable, which: Callable | None, tried: dict[str, dict] | None = None
) -> dict | None:
    """The first installed, signed-in tool in ``ANY_ORDER`` with its Completion Reviewer model."""
    found = which or shutil.which
    for name in ANY_ORDER:
        if tried is not None and name in tried:
            continue
        if not found(name):
            if tried is not None:
                _record_attempt(tried, name, "not installed", not_installed=True)
            continue
        facade = resolve(name)
        model = facade.DEFAULT_MODELS.get(ROLE)
        if not model:
            continue
        try:
            second_vendor.signed_in(facade, {ROLE: model}, workspace)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            if tried is not None:
                reason = str(error).splitlines()[0] if str(error) else type(error).__name__
                _record_attempt(tried, name, reason, timed_out=isinstance(error, subprocess.TimeoutExpired))
            continue
        return {"provider": name, "label": getattr(facade, "LABEL", name), "model": model, "independent": False}
    return None


def _cut(text: str, limit: int) -> tuple[str, bool]:
    """``text`` and whether it was cut: a longer one ends at a file boundary."""
    if len(text) <= limit:
        return text, False
    cut = text.rfind("\ndiff --git ", 0, limit)
    return text[: cut if cut > 0 else limit], True


def diff_text(workspace, base: str, limit: int = MAX_DIFF, files: list[str] | None = None) -> tuple[str, bool]:
    """The change as a unified diff against ``base``, untracked files included, and whether it was cut.

    Staged through the shared scratch-index plumbing (autocode_git_staging), never `git add`,
    which refuses a pathspec that names an ignored path — an `.autocode` ignored by .gitignore
    or .git/info/exclude (AutoCode itself) would crash the whole check. The real index, HEAD
    and the files are untouched, and `.autocode/` stays out of the diff whatever ignores it.
    """
    with git_staging.staged(workspace, lambda path: path == ".autocode" or path.startswith(".autocode/")) as env:
        text = subprocess.run(
            [
                "git",
                "--literal-pathspecs",
                "-C",
                str(workspace),
                "diff",
                "--cached",
                "--no-color",
                "--no-ext-diff",
                base,
                "--",
                *(files or ["."]),
            ],
            env=env,
            check=True,
            capture_output=True,
            text=True,
            errors="replace",
        ).stdout
    return _cut(text, limit)


def prompt(
    tests: dict,
    base: str,
    diff: str,
    cut: bool,
    *,
    files: list[str] | None = None,
    goal: str | None = None,
    plan_context: str | None = None,
    living_block: str = "",
) -> str:
    shown = {key: tests.get(key) for key in ("test_command", "regressions", "failing_changed_tests", "lost_tests")}
    shown |= {key: tests.get(key) for key in ("other_failures", "proven_by")}
    shown |= {key: tests.get(key) for key in ("untested", "already_failing", "unverified")}
    if tests.get("preserved_by"):
        shown["preserved_by"] = tests["preserved_by"]
    if tests.get("doc_only"):
        shown["doc_only"] = True
    goal_block = (f"## The requirement\n\n{goal}\n\n" if goal else "") + (plan_context or "") + living_block
    return prompts.get("verify-review.md").format(
        tests=json.dumps(shown, indent=2),
        base=base,
        files=", ".join(files or tests.get("changed_files") or []),
        diff=diff,
        cut=(
            f"\nThe diff above is cut to fit; read the remaining {'files under review' if files else 'changed files'}"
            f" in the repository{': ' + ', '.join(files) if files else ''}.\n"
            if cut
            else ""
        ),
        goal=goal_block,
    )


def judge(answer) -> tuple[dict | None, str | None]:
    """The answer when it fits SCHEMA, else None and why."""
    if isinstance(answer, dict) and "unverified" not in answer:
        answer = {**answer, "unverified": []}  # saved provider responses from before the field existed
    try:
        util.validate_schema(answer, SCHEMA)
    except ValueError as error:
        return None, f"The review's answer does not fit its format: {error}"
    return answer, None


def _needs_inline_schema(adapter) -> bool:
    """True when ``adapter`` does not receive ``schema`` on its command line and relies on the prompt."""
    if adapter is None:
        return False
    if getattr(adapter, "NAME", None) in ("claude", "agy"):
        return False
    config = getattr(adapter, "_config", None)
    if isinstance(config, dict):
        return not any("{schema}" in str(part) for part in config.get("command") or ())
    return True


def review(
    workspace,
    base: str,
    tests: dict,
    evidence: Path,
    *,
    producer_given: str | None = None,
    environ: Mapping[str, str] | None = None,
    files: list[str] | None = None,
    goal: str | None = None,
    plan_context: str | None = None,
    timeout: int = TIMEOUT_SECONDS,
    choose_reviewer: Callable = choose,
    execute: Callable = transport.execute,
) -> dict:
    """Run the review and return its part of the report; every outcome is recorded, none is a question."""
    tool, known_by = producer(producer_given, workspace, environ)
    reviewer = choose_reviewer(tool, workspace)
    record: dict[str, object] = {"producer": tool, "producer_known_by": known_by}
    record |= {key: value for key, value in (("files", files), ("goal", goal)) if value}
    if reviewer.get("unavailable"):
        extra = {"candidates": reviewer["candidates"]} if reviewer.get("candidates") else {}
        return record | {
            "reviewer": None,
            "findings": [],
            "blocking": 0,
            "unverified": [reviewer["unavailable"]],
            **extra,
        }
    record |= {
        "reviewer": reviewer["label"],
        "provider": reviewer["provider"],
        "model": reviewer["model"],
        "independent": reviewer["independent"],
        **({"same_vendor": reviewer["same_vendor"]} if reviewer.get("same_vendor") else {}),
    }
    saved = Path(evidence) / DIFF_FILE
    diff, cut = (
        _cut(saved.read_text(encoding="utf-8", errors="replace"), MAX_DIFF)
        if saved.is_file()
        else diff_text(workspace, base, files=files)
    )
    directory = evidence / "review"
    adapter = transport.adapter_for(reviewer["provider"]) if execute is transport.execute else None
    living_block = living_context.prompt_block(workspace, mode="verify", base=base)
    review_prompt = prompt(
        tests,
        base,
        diff,
        cut,
        files=files,
        goal=goal,
        plan_context=plan_context,
        living_block=living_block,
    )
    if _needs_inline_schema(adapter):
        review_prompt += (
            "\n\nReturn only one JSON object (no markdown fences, no commentary) matching this JSON Schema:\n"
            + json.dumps(SCHEMA, separators=(",", ":"))
            + "\n"
        )
    effort = reviewer.get("effort") or ("high" if reviewer["provider"] == "codex" else None)
    try:
        result = execute(
            adapter=adapter,
            workspace=Path(workspace),
            directory=directory,
            model=reviewer["model"],
            # Codex and configured providers name their level; other built-in tools use their model's default.
            effort=effort,
            session=None,
            allow_write=False,
            prompt=review_prompt,
            schema=SCHEMA,
            env=stage_guard.mark(os.environ if environ is None else environ),
            timeout=timeout,
            supervised=True,
            role=ROLE,
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        reason = str(error).splitlines()[0] if str(error) else type(error).__name__
        return record | {"findings": [], "blocking": 0, "unverified": [f"The review could not run: {reason}"]}
    problem: str | None
    if result.get("timed_out"):
        problem = f"The review took longer than {timeout} seconds"
    elif result.get("report_error") or result.get("report") is None:
        problem = f"The review gave no readable answer: {result.get('report_error') or 'none'}"
    else:
        answer, problem = judge(result["report"])
        if answer is not None:
            findings = answer["findings"]
            blocking = sum(1 for row in findings if row["severity"] == "blocking")
            unverified = [item for item in answer["unverified"] if item.strip()]
            if answer["verdict"] == report_text.UNVERIFIED and not unverified:
                unverified = [answer["summary"]]
            verdict = "request_changes" if blocking else report_text.UNVERIFIED if unverified else answer["verdict"]
            return record | {
                "verdict": verdict,
                "summary": answer["summary"],
                "findings": findings,
                "blocking": blocking,
                "unverified": unverified,
                "evidence": str(directory),
            }
    return record | {"findings": [], "blocking": 0, "unverified": [problem], "evidence": str(directory)}
