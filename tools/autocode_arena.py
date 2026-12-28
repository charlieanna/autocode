"""Pinned OSS experiments over TaskRun. Never submits PRs or promotes code.

Oracle scripts are trusted evaluator code: python ORACLE WORKSPACE emits
{"checks": [{"name": "...", "ok": true}]}. They run outside the Builder's
checkout. This is process/workspace separation, not a security sandbox.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import io
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psutil

try:
    from . import autocode_arena_policy as policy
    from . import autocode_failure_attribution as attribution
    from . import autocode_github as github
    from . import autocode_linked_issues as linked_issues
    from . import autocode_names as names
    from . import autocode_plan_test_suite as plan_test_suite
    from . import autocode_route_fit as route_fit
    from . import autocode_scratch_location as scratch_location
    from . import autocode_util as util
    from .autocode_arena_store import ArenaError, Store, digest, encode, read_json, write_json
    from .autocode_issue import brief
    from .autocode_oracle_process import run as run_oracle
    from .autocode_taskrun import TaskRun, TaskRunError
except ImportError:
    import autocode_arena_policy as policy
    import autocode_failure_attribution as attribution
    import autocode_github as github
    import autocode_linked_issues as linked_issues
    import autocode_names as names
    import autocode_plan_test_suite as plan_test_suite
    import autocode_route_fit as route_fit
    import autocode_scratch_location as scratch_location
    import autocode_util as util
    from autocode_arena_store import ArenaError, Store, digest, encode, read_json, write_json
    from autocode_issue import brief
    from autocode_oracle_process import run as run_oracle
    from autocode_taskrun import TaskRun, TaskRunError


# Archiving or staging a large upstream tree is bounded separately from metadata
# queries. TypeScript's 61,000-file tree exceeded the metadata deadline (#619).
BULK_GIT_TIMEOUT = 600


def git(repo: Path, *args: str, timeout: int = 60) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], text=True, capture_output=True, timeout=timeout, env=util.git_environment()
    )
    if proc.returncode:
        raise ArenaError(proc.stderr.strip())
    return proc.stdout.strip()


def checkout(repo: Path, commit: str, workspace: Path) -> None:
    """Archive only the frozen tree, without later commits, remotes or hooks."""
    data = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", commit],
        capture_output=True,
        check=True,
        timeout=BULK_GIT_TIMEOUT,
        env=util.git_environment(),
    ).stdout
    workspace.mkdir(parents=True)
    if git(repo, "ls-tree", "-r", "--name-only", commit):
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            # Reject links outside the tree and special files even on Python 3.11.
            archive.extractall(workspace, filter="data")
    git(workspace, "init", "-q")
    # Every archived file was tracked in the pinned commit, even when the repository's own
    # .gitignore matches its path (cli/cli ignores `gh` while tracking `internal/gh/*`, #2944).
    git(workspace, "add", "-A", "--force", "--", ".", timeout=BULK_GIT_TIMEOUT)
    git(
        workspace,
        "-c",
        "user.name=AutoCode Arena",
        "-c",
        "user.email=arena@example.invalid",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        f"Frozen benchmark {commit}",
        timeout=BULK_GIT_TIMEOUT,
    )


def snapshot(workspace: Path) -> str:
    """Hash candidate content, including new files, excluding run bookkeeping."""
    rows: list[tuple[str, Any, Any]] = []
    for path in sorted(workspace.rglob("*")):
        rel = path.relative_to(workspace)
        if any(p in (".git", ".autocode", ".venv", "__pycache__") for p in rel.parts):
            continue
        if path.is_symlink():
            rows.append((str(rel), "link", os.readlink(path)))
        elif path.is_file():
            rows.append((str(rel), path.stat().st_mode & 0o777, digest(path.read_bytes())))
    return digest(encode(rows).encode())


def version_identity(root: Path) -> str:
    # Runtime source, including local changes. Does not hash dependencies or credentials.
    rows = [
        (str(p.relative_to(root)), digest(p.read_bytes()))
        for p in sorted((root / "tools").rglob("*"))
        if p.is_file()
        and "__pycache__" not in p.parts
        and (
            p.suffix in (".py", ".json", ".toml", ".cjs", ".mjs")
            or (p.suffix == ".md" and p.is_relative_to(root / "tools/prompts"))
        )
    ]
    if not rows or not (root / "tools/autocode.py").is_file():
        raise ArenaError("runner must be an AutoCode checkout")
    rows.append(("pyproject.toml", digest((root / "pyproject.toml").read_bytes())))
    return digest(encode(rows).encode())


def evaluate(case: dict, workspace: Path, timeout: int) -> list[dict]:
    oracle = Path(case["oracle_path"])
    if digest(oracle.read_bytes()) != case["oracle_sha256"]:
        raise ArenaError("oracle changed")
    before = snapshot(workspace)
    try:
        code, output, errors = run_oracle(
            [sys.executable, str(oracle), str(workspace)], cwd=oracle.parent, timeout=timeout
        )
    except psutil.Error as error:
        raise ArenaError(f"oracle supervision unavailable: {error}") from error
    if code != 0:
        raise ArenaError(f"oracle failed ({code}): {errors[-600:]}")
    import json

    result = json.loads(output)
    checks = result.get("checks") if isinstance(result, dict) else None
    if not isinstance(checks, list) or not checks:
        raise ArenaError("oracle emitted no checks")
    names = []
    for row in checks:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("name"), str)
            or not row["name"].strip()
            or type(row.get("ok")) is not bool
        ):
            raise ArenaError("malformed oracle check")
        names.append(row["name"])
    if len(names) != len(set(names)) or not set(case["required_checks"]).issubset(names):
        raise ArenaError("duplicate or missing required oracle checks")
    if snapshot(workspace) != before or digest(oracle.read_bytes()) != case["oracle_sha256"]:
        raise ArenaError("oracle or candidate content changed during evaluation")
    return checks


def ingest(args, store: Store):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", args.id):
        raise ArenaError("case id must be a simple filename")
    repo = args.repository.resolve()
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", args.base):
        raise ArenaError("base must be a full commit SHA, never a moving ref")
    commit = git(repo, "rev-parse", "--verify", f"{args.base}^{{commit}}")
    # A change no issue or pull request describes is cited by its upstream commit, with its request written
    # up in --issue-file (there is nothing to fetch); its brief names only the repository.
    commit_ref = github.parse_commit_ref(args.issue)
    if commit_ref is not None:
        if not args.issue_file:
            raise ArenaError("a case sourced from a commit needs --issue-file with its written-up request")
        issue = read_json(args.issue_file)
        cited, task = str(commit_ref), linked_issues.brief(commit_ref, issue, args.note, kind="change")
    else:
        ref = github.parse_ref(args.issue)
        issue = read_json(args.issue_file) if args.issue_file else github.Client().issue(ref)
        cited, task = str(ref), brief(ref, issue, args.note)
    # Historical issues must be supplied as snapshots; newest comments can leak the fix.
    directory = store.root / "cases" / args.id
    if directory.exists():
        raise ArenaError("case directory already exists")
    directory.mkdir(parents=True)
    issue_path, oracle_path = directory / "issue.json", directory / "oracle.py"
    write_json(issue_path, issue)
    shutil.copyfile(args.oracle, oracle_path)
    case = {
        "id": args.id,
        "repository": str(repo),
        "base_commit": commit,
        "base_tree": git(repo, "rev-parse", f"{commit}^{{tree}}"),
        "issue_ref": cited,
        "issue_path": str(issue_path),
        "issue_sha256": digest(issue_path.read_bytes()),
        "oracle_path": str(oracle_path),
        "oracle_sha256": digest(oracle_path.read_bytes()),
        "split": args.split,
        "required_checks": args.check,
        "task": task,
        "reference_sha256": snapshot(args.reference.resolve()),
    }
    if len(set(args.check)) != len(args.check):
        raise ArenaError("duplicate required check")
    control = directory / "negative-control"
    checkout(repo, commit, control)
    negative = evaluate(case, control, args.oracle_timeout)
    positive = evaluate(case, args.reference.resolve(), args.oracle_timeout)
    if all(r["ok"] for r in negative) or not all(r["ok"] for r in positive):
        raise ArenaError("oracle controls failed: frozen baseline must fail and reference must pass")
    maint_stats = policy.tree_impl_stats(control, args.reference.resolve())
    case.update(maint_stats)
    write_json(directory / "controls.json", {"negative": negative, "positive": positive, **maint_stats})
    store.add(case)
    return {"case": args.id, "sha256": case["sha256"], "controls": "PASS"}


# The route, reasoning and budget flags Arena forwards to the runner as they are typed (#953). Workspace and
# run identity and operator actions belong to Arena, never a forwarded flag. The runner checks what a
# route means; Arena checks only the flags' own choices, which test_arena keeps equal to autocode_args.
RUNNER_VALUES = (
    "engine",
    "provider",
    "single-model",
    "astra-model",
    "terra-model",
    "sol-model",
    "glm-model",
    "completion-model",
    "plan-reviewer-model",
    "requirements-model",
    "resolver-model",
    "investigator-model",
    "test-command",
    "max-iterations",
    "max-cost-usd",
)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
EFFORT_FLAGS = (
    "reasoning-effort",
    "astra-reasoning-effort",
    "terra-reasoning-effort",
    "sol-reasoning-effort",
    "completion-reasoning-effort",
    "glm-reasoning-effort",
    "requirements-reasoning-effort",
    "plan-reviewer-reasoning-effort",
    "resolver-reasoning-effort",
    "investigator-reasoning-effort",
)
PIN_ROLES = ("task_planner", "builder", "tester", "completion")


def _dest(name: str) -> str:
    """The runner's destination for a flag: its job-named spelling (``terra-model`` -> ``builder_model``)."""
    return names.flag("--" + name).removeprefix("--").replace("-", "_")


def _split_start_options(options: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Send the initial route once. Replaying a model after failover pairs it with the new tool."""
    persistent: list[str] = []
    start_only: list[str] = []
    routes = {"--role-transport", "--pin-model-role", "--joint-planning"}
    for name in (*RUNNER_VALUES, *EFFORT_FLAGS):
        if name.endswith(("-model", "reasoning-effort")):
            routes.update(names.spellings("--" + name))
    args = iter(options)
    for item in args:
        flag, equals, _ = item.partition("=")
        if flag in routes:
            start_only.append(item)
            if not equals and flag != "--joint-planning":
                start_only.append(next(args))
        else:
            persistent.append(item)
    return tuple(persistent), tuple(start_only)


def runner_options(options) -> argparse.Namespace:
    """Check the runner options an attempt forwards; ArenaError for an unsupported flag or value."""
    config = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    for name in RUNNER_VALUES:
        config.add_argument(*names.spellings("--" + name), dest=_dest(name))
    for name in EFFORT_FLAGS:
        config.add_argument(
            *names.spellings("--" + name),
            dest=_dest(name),
            choices=EFFORTS
            if name in ("reasoning-effort", "investigator-reasoning-effort")
            else route_fit.VARIANT_CHOICES,
        )
    # An old route name (astra) names its renamed route, as the runner's own flag takes it.
    config.add_argument("--pin-model-role", action="append", type=names.current_route, choices=PIN_ROLES)
    config.add_argument("--role-transport", action="append", default=[])
    config.add_argument("--joint-planning", action="store_true")
    try:
        selected, unknown = config.parse_known_args(list(options))
    except argparse.ArgumentError as error:
        raise ArenaError(str(error)) from error
    if unknown:
        raise ArenaError(f"unsupported runner option: {unknown[0]}")
    if selected.max_cost_usd is not None:
        try:
            cost_val = float(selected.max_cost_usd)
        except ValueError as error:
            raise ArenaError(f"invalid --max-cost-usd value: {selected.max_cost_usd}") from error
        if cost_val < 0 or cost_val != cost_val or cost_val == float("inf"):
            raise ArenaError(f"invalid --max-cost-usd value: {selected.max_cost_usd}")
    return selected


_NO_DEFAULT_RE = re.compile(
    r"^\s*no\s+(?:proposed\s+|recommended\s+)?default"
    r"(?:\s*[.;:!?—–-]|\s*$|\s+(?:is\s+)?"
    r"(?:available|provided|specified|selected|offered)\b)",
    re.I,
)


def _fallback_question_default(question: dict) -> str | None:
    """Return a concrete proposed default or first option without mistaking 'no default' prose."""
    if question.get("delegable") is False:
        return None
    default = question.get("proposed_default")
    if isinstance(default, str) and default.strip() and not _NO_DEFAULT_RE.match(default):
        return default
    for option in question.get("options") or ():
        if isinstance(option, str) and option.strip() and not _NO_DEFAULT_RE.match(option):
            return option
    return None


def _load_answers(path: Path | None) -> dict:
    if path is None:
        return {}
    data = read_json(path)
    return data


def _pick_answer(answers: dict, question: dict, *, exact: bool = False) -> str | None:
    if not answers:
        return None
    raw_map = answers.get("answers")
    mapping: dict[str, Any] = raw_map if isinstance(raw_map, dict) else answers
    qid = str(question.get("id") or "")
    prompt_text = str(question.get("prompt") or question.get("question") or "")
    if qid and isinstance(mapping.get(qid), str):
        return str(mapping[qid])
    if exact:
        return None
    for key, val in mapping.items():
        if key == "default" or not isinstance(val, str):
            continue
        if key.lower() in prompt_text.lower():
            return val
    if question.get("delegable") is False:
        return None
    ans_default = answers.get("default")
    default = ans_default if isinstance(ans_default, str) else mapping.get("default")
    return default if isinstance(default, str) else None


def _amount(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _added(*values) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known), 6) if known else None


def view_spend(cost) -> dict:
    """What a public status view's ``cost`` block says was spent: provider-reported and estimated amounts,
    amounts whose basis the view does not state (inherited, running), the known total and whether it is complete.

    An unpriced first stage still running gives a ``spent_usd`` of 0.0 with every part null and the view not
    complete: that is no known spend, never a measured zero."""
    cost = cost if isinstance(cost, dict) else {}
    reported, estimated = _amount(cost.get("reported_usd")), _amount(cost.get("estimated_usd"))
    inherited, running = _amount(cost.get("inherited_usd")), _amount(cost.get("running_usd"))
    spent = _amount(cost.get("spent_usd"))
    complete = cost.get("complete") is True
    unpriced = reported is None and estimated is None and inherited is None and running is None and not complete
    known = None if unpriced or (spent is None and running is None) else _added(spent, running)
    return {
        "reported_usd": reported,
        "estimated_usd": estimated,
        "unlabelled_usd": _added(inherited, running),
        "known_usd": known,
        "complete": complete,
    }


run_counts = policy.run_counts


def _launches(usage) -> dict | None:
    accounting = usage.get("accounting") if isinstance(usage, dict) else None
    attempts = accounting.get("attempts") if isinstance(accounting, dict) else None
    if not isinstance(attempts, list):
        return None
    launches: dict[str, dict[str, list]] = {}
    for item in attempts:
        if not isinstance(item, dict) or item.get("runner_owned") or not isinstance(item.get("stage"), str):
            continue
        entry = launches.setdefault(item["stage"], {"models": [], "efforts": []})
        for key, field in (("models", "model"), ("efforts", "reasoning_effort")):
            if isinstance(item.get(field), str) and item[field] not in entry[key]:
                entry[key].append(item[field])
    return launches


def _human_wait(view: dict):
    timing = view.get("delivery_timing")
    wait = timing.get("human_wait_seconds") if isinstance(timing, dict) else None
    return wait if isinstance(wait, (int, float)) and not isinstance(wait, bool) else None


def observation(view: dict, source: str) -> dict:
    """The row fields one public status view supplies. Each observation replaces the last as a whole."""
    spend = view_spend(view.get("cost"))
    raw_cost = view.get("cost")
    cost: dict[str, Any] = raw_cost if isinstance(raw_cost, dict) else {}
    planning = view.get("planning_calls")
    return {
        "spend": spend,
        "estimated_usd": spend["known_usd"],
        "usage": view.get("usage"),
        "run_counts": run_counts(view.get("usage")),
        "delivery_timing": view.get("delivery_timing"),
        "intervention_seconds": _human_wait(view),
        "routes": view.get("routes") if isinstance(view.get("routes"), dict) else None,
        "launches": _launches(view.get("usage")),
        "cap_usd": cost.get("cap_usd", "not observed"),
        "planning_cap": planning.get("cap") if isinstance(planning, dict) and "cap" in planning else "runner default",
        "observed_status": view.get("status") if isinstance(view.get("status"), str) else None,
        "observed_from": source,
        "observed_at": datetime.datetime.now(datetime.UTC).isoformat(),
    }


def _dollars(value: float) -> str:
    return "$0" if value == 0 else f"${value:.2f}"


def spend_summary(spend: dict) -> str:
    state = "complete" if spend["complete"] else "partial"
    if spend["known_usd"] is None:
        return f"spend unknown, {state}"
    parts = [(name, spend[f"{name}_usd"]) for name in ("reported", "estimated", "unlabelled")]
    parts = [(name, value) for name, value in parts if value is not None]
    if [name for name, _ in parts] == ["reported"]:
        return f"{_dollars(spend['known_usd'])} reported, {state}"
    detail = ", ".join(f"{name} {_dollars(value)}" for name, value in parts)
    return f"{_dollars(spend['known_usd'])} known{f' ({detail})' if detail else ''}, {state}"


def _turn_spend(payload: dict, usage: dict) -> dict:
    """The price a single-JSON agent reply states, with its basis: a reported price, an estimate, or an amount
    whose basis is not stated. A price-table token estimate is an estimate. Anything else is missing.

    ``usage`` is the reply's own ``usage`` object, or the reply itself when it has none. A zero is no price."""
    for source in (payload, usage):
        cost_usd = source.get("cost_usd")
        for basis, value in (
            ("reported", source.get("total_cost_usd")),
            ("reported", cost_usd.get("reported") if isinstance(cost_usd, dict) else None),
            ("estimated", cost_usd.get("estimated") if isinstance(cost_usd, dict) else None),
            ("unlabelled", cost_usd),
            ("unlabelled", source.get("spent_usd")),
        ):
            amount = _amount(value)
            if amount is not None and amount > 0:
                return {"reported": None, "estimated": None, "unlabelled": None, basis: amount, "complete": True}
    estimate = policy._token_estimate_usd(usage)
    if estimate is not None:
        return {"reported": None, "estimated": estimate, "unlabelled": None, "complete": True}
    return {"reported": None, "estimated": None, "unlabelled": None, "complete": False}


def attempt_spend(turns: list[dict], *, pending: bool = False) -> dict:
    """The row ``spend`` of an external-agent attempt from its turns; ``pending`` marks a turn still to come."""
    reported, estimated, unlabelled = (
        _added(*(t[key] for t in turns)) for key in ("reported", "estimated", "unlabelled")
    )
    return {
        "reported_usd": reported,
        "estimated_usd": estimated,
        "unlabelled_usd": unlabelled,
        "known_usd": _added(reported, estimated, unlabelled),
        "complete": bool(turns) and not pending and all(t["complete"] for t in turns),
    }


def _run_external_agent(
    workspace: Path,
    prompt: str,
    *,
    agent_cmd: str | None,
    agent_model: str | None,
    timeout: int,
    is_review: bool = False,
) -> tuple[str, dict | None, dict]:
    """Run a single-model CLI (Arm A or Arm B review turn) in ``workspace``; also its turn's spend and basis."""
    env = dict(os.environ)
    env["AUTOCODE_BENCH_PROMPT"] = prompt
    env["AUTOCODE_BENCH_REVIEW"] = "1" if is_review else "0"
    stdin_prompt: str | None = None
    if agent_cmd:
        parts = shlex.split(agent_cmd)
        parts = [p.replace("{workspace}", str(workspace)) for p in parts]
        if "{stdin}" in parts:
            cmd = [p for p in parts if p != "{stdin}"]
            stdin_prompt = prompt
        elif any("{prompt}" in p for p in parts):
            cmd = [p.replace("{prompt}", prompt) for p in parts]
        else:
            cmd = [*parts, prompt]
    else:
        cmd = ["claude", "-p", prompt, "--output-format", "json", "--dangerously-skip-permissions"]
        if agent_model:
            cmd.extend(["--model", agent_model])
    proc = subprocess.run(
        cmd,
        cwd=workspace,
        env=env,
        input=stdin_prompt,
        stdin=None if stdin_prompt is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    usage: dict | None = None
    turn: dict[str, Any] = {"reported": None, "estimated": None, "unlabelled": None, "complete": False}
    is_error = False
    stdout = proc.stdout.strip()
    if stdout:
        events: list[dict] = []
        try:
            payload = json.loads(stdout)
            if isinstance(payload, dict) and isinstance(payload.get("part"), dict):
                events = [payload]
            elif isinstance(payload, dict):
                raw_usage = payload.get("usage")
                parsed_usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else payload
                usage = parsed_usage
                turn = _turn_spend(payload, parsed_usage)
                is_error = bool(payload.get("is_error"))
        except json.JSONDecodeError:
            for line in stdout.splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                    if isinstance(ev, dict):
                        events.append(ev)
                except json.JSONDecodeError:
                    continue
        if events:
            step_costs: list[float] = []
            unpriced_steps = 0
            in_tok = cached_tok = out_tok = 0
            inferred_model = agent_model
            if not inferred_model and agent_cmd:
                parts = shlex.split(agent_cmd)
                for idx, part in enumerate(parts):
                    if part in ("-m", "--model") and idx + 1 < len(parts):
                        inferred_model = parts[idx + 1]
                    elif part.startswith("--model="):
                        inferred_model = part.split("=", 1)[1]
            for ev in events:
                if ev.get("type") == "error":
                    is_error = True
                raw_part = ev.get("part")
                ev_part: dict[str, Any] = raw_part if isinstance(raw_part, dict) else {}
                step_cost = _amount(ev_part.get("cost"))
                raw_tokens = ev_part.get("tokens")
                tokens: dict[str, Any] = raw_tokens if isinstance(raw_tokens, dict) else {}
                raw_cache = tokens.get("cache")
                cache: dict[str, Any] = raw_cache if isinstance(raw_cache, dict) else {}
                t_in = tokens.get("input")
                c_read = cache.get("read")
                c_write = cache.get("write")
                t_out = tokens.get("output")
                t_reas = tokens.get("reasoning")
                raw_in = t_in if isinstance(t_in, int) else 0
                cache_read = c_read if isinstance(c_read, int) else 0
                cache_write = c_write if isinstance(c_write, int) else 0
                in_tok += raw_in + cache_read + cache_write
                cached_tok += cache_read
                raw_out = t_out if isinstance(t_out, int) else 0
                reas_out = t_reas if isinstance(t_reas, int) else 0
                out_tok += raw_out + reas_out
                # A step's cost of 0 is not a price. A step is chargeable when it used tokens.
                if step_cost is not None and step_cost > 0:
                    step_costs.append(step_cost)
                elif raw_in + cache_read + cache_write + raw_out + reas_out > 0:
                    unpriced_steps += 1
            usage = {
                "events": len(events),
                "input_tokens": in_tok,
                "cached_input_tokens": cached_tok,
                "output_tokens": out_tok,
            }
            if inferred_model:
                usage["model"] = inferred_model
            if step_costs:
                reported = round(sum(step_costs), 6)
                turn = {"reported": reported, "estimated": None, "unlabelled": None, "complete": not unpriced_steps}
                usage["spent_usd"] = reported
            else:
                estimate = policy._token_estimate_usd(usage)
                if estimate is not None:
                    turn = {"reported": None, "estimated": estimate, "unlabelled": None, "complete": True}
                    usage["spent_usd"] = estimate
    status = "COMPLETE" if proc.returncode == 0 and not is_error else "FAIL"
    return status, usage, turn


def _review_prompt(task: str, diff_text: str) -> str:
    return (
        "Review the following candidate patch in a fresh context against the original task.\n"
        "Check specifically for: concurrency/lost-update races, backward-incompatible schema migrations, "
        "weakened or mocked-away test assertions, ambiguous timestamp/business-rule handling, and "
        "cross-package contract drift.\n"
        "Fix any defects you find directly in the repository, run the test suite, and verify.\n\n"
        f"Original task:\n{task}\n\n"
        f"Candidate diff:\n```diff\n{diff_text}\n```\n"
    )


def _detect_upstream_catch(run_dir: Path, current: str | None) -> str | None:
    """Detect upstream catches from the public activity.jsonl log when Requirements did not pause."""
    if current:
        return current
    log_path = run_dir / "activity.jsonl"
    if not log_path.is_file():
        return None
    role_counts: dict[str, int] = {}
    for line in log_path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("event") == "stage_finished" and isinstance(ev.get("role"), str):
            role = ev["role"]
            role_counts[role] = role_counts.get(role, 0) + 1
    if role_counts.get("planner", 0) > 1:
        return "plan_reviewer"
    if role_counts.get("builder", 0) > 1:
        return "tester"
    return None


def _drive_autocode_run(
    run: TaskRun, args, directory: Path, answers: dict, observe=None
) -> tuple[dict, int, float | None, str | None]:
    """Advance an AutoCode TaskRun, handling plan/requirements approvals and scripted NEEDS_INPUT answers.

    ``observe(view, source)`` receives every public view the run returns, in call order. The returned
    intervention seconds are the final view's measured human wait, or None when it records none."""

    def seen(value, source):
        if observe is not None and isinstance(value, dict):
            observe(value, source)
        return value

    intervention_count = 0
    upstream_catch_stage: str | None = None
    view = seen(run.advance_until_input(), "advance_until_input")
    for _ in range(12):
        need = view.get("needs") or {}
        kind = need.get("kind")
        if kind == "approve_plan" and args.approve_benchmark_plans:
            (directory / "approved-plan.txt").write_text(run.show_goal())
            seen(run.approve_plan(need["token"]), "approve_plan")
            view = seen(run.advance_until_input(), "advance_until_input")
            continue
        if kind == "answer":
            permission = "permission" in (need.get("request_kind"), need.get("resolver_scope"))
            if permission and not need.get("resolver_token"):
                break
            questions = need.get("questions") or []
            picked: dict[str, str] = {}
            answered_ambiguity = False
            for q in questions:
                qid = str(q.get("id") or "")
                if not permission and qid.startswith("requirements-review-") and args.approve_benchmark_plans:
                    (directory / "approved-requirements.txt").write_text(str(q.get("question") or ""))
                    picked[qid] = str(q.get("proposed_default") or "plan")
                else:
                    ans = _pick_answer(answers, q, exact=permission)
                    if (
                        ans is None
                        and not permission
                        and args.approve_benchmark_plans
                        and need.get("resolver_scope") not in ("blocker", "operational_exhaustion")
                        and not need.get("route")
                        and not need.get("effort")
                    ):
                        ans = _fallback_question_default(q)
                    if ans is not None and qid:
                        picked[qid] = ans
                        answered_ambiguity = True
            if not picked or len(picked) != len(questions):
                break
            if answered_ambiguity:
                intervention_count += 1
                upstream_catch_stage = upstream_catch_stage or "requirements"
            seen(run.answer_many(picked, resolver_token=need.get("resolver_token")), "answer_many")
            view = seen(run.advance_until_input(), "advance_until_input")
            continue
        break
    upstream_catch_stage = _detect_upstream_catch(Path(run.run_dir), upstream_catch_stage)
    return view, intervention_count, _human_wait(view), upstream_catch_stage


def _legacy_start_refusal(error: TaskRunError) -> bool:
    """A start the runner's own parser refused for ``--new-run-dir``: a completed child that exited 2 and
    saved no run. A timed-out start (no process, partial output) is never one, whatever its output says."""
    process = error.process
    return (
        process is not None
        and process.returncode == 2
        and error.partial_output is None
        and error.run_dir is None
        and "unrecognized arguments: --new-run-dir" in str(process.stderr or "")
    )


def _attempt_environment(directory: Path, fixture: bool, runner: Path) -> dict[str, str]:
    env = {"AUTOCODE_HOME": str(directory / "registry"), "PYTHONDONTWRITEBYTECODE": "1"}
    if fixture:
        bindir = directory / "bin"
        if not bindir.is_dir():
            bindir.mkdir()
            shutil.copy2(runner / "tools/live_fixture_provider.py", bindir / "codex")
            (bindir / "codex").chmod(0o755)
        env["PATH"] = f"{bindir}{os.pathsep}{os.environ['PATH']}"
    return env


def _coerce_candidate_entrypoint(raw: Any) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        if not raw.strip():
            raise ArenaError("--candidate-entrypoint must not be empty")
        return (raw,)
    if isinstance(raw, (list, tuple)):
        if not raw:
            return None
        tokens = tuple(str(tok) for tok in raw if str(tok).strip())
        if not tokens:
            raise ArenaError("--candidate-entrypoint must not be empty")
        return tokens
    return None


def resolve_autocode_command(runner: Path, candidate_entrypoint: Sequence[str] | str | None = None) -> tuple[str, ...]:
    """Resolve AutoCode CLI command, enforcing a launch canary when ``--candidate-entrypoint`` is set."""
    if not candidate_entrypoint:
        return (sys.executable, str(runner / "tools/autocode.py"))
    raw = _coerce_candidate_entrypoint(candidate_entrypoint)
    if not raw:
        raise ArenaError("--candidate-entrypoint must not be empty")
    if len(raw) == 1 and any(ch.isspace() for ch in raw[0]):
        resolved = tuple(shlex.split(raw[0]))
    else:
        resolved = raw
    if not resolved:
        raise ArenaError("--candidate-entrypoint must not be empty")
    for tok in resolved:
        norm = tok.replace("\\", "/")
        if norm.endswith("tools/autocode.py") or norm == "tools/autocode.py":
            raise ArenaError(
                f"launch canary violation: --candidate-entrypoint must never spawn legacy tools/autocode.py ({tok!r})"
            )
    return resolved


def _apply_candidate_pythonpath(
    env: dict[str, str], runner: Path, candidate_entry: Sequence[str] | None
) -> dict[str, str]:
    if not candidate_entry:
        return env
    updated = dict(env)
    src_str = str((runner / "src").resolve())
    prior = [
        p
        for p in updated.get("PYTHONPATH", "").split(os.pathsep)
        if p and Path(p).resolve() != (runner / "tools").resolve()
    ]
    updated["PYTHONPATH"] = os.pathsep.join([src_str, *prior])
    return updated


def attempt(args, store: Store):
    if not args.fixture and not args.i_authorize_live_model_spend:
        raise ArenaError("live attempts require --i-authorize-live-model-spend")
    arm = getattr(args, "arm", "autocode")
    if arm in ("single", "fresh-review") and args.fixture and not getattr(args, "agent_cmd", None):
        raise ArenaError(f"--arm {arm} with --fixture requires --agent-cmd")
    case = store.case(args.case)
    runner = args.runner.resolve()
    options = tuple(args.option)
    selected = runner_options(options)
    if arm == "autocode" and args.fixture and (selected.engine not in (None, "codex") or selected.provider):
        raise ArenaError("fixture runs must use the bundled Codex fixture, never another engine/provider")
    if arm == "autocode" and args.fixture and selected.engine is None:
        options = ("--engine", "codex", *options)
    answers = _load_answers(getattr(args, "answers_file", None))
    ident = uuid.uuid4().hex
    directory = store.root / "attempts" / ident
    outer = scratch_location.enclosing_checkout(directory)
    workspace = (
        outer.parent / (outer.name + ".autocode-arena") / "attempts" / ident / "workspace"
        if outer is not None
        else directory / "workspace"
    )
    try:
        directory.mkdir(parents=True)
        checkout(Path(case["repository"]), case["base_commit"], workspace)
        base_head = git(workspace, "rev-parse", "HEAD")
        if arm == "autocode" and (
            missing := plan_test_suite.missing_suite_prerequisites(workspace, selected.test_command, base=base_head)
        ):
            raise ArenaError(plan_test_suite.format_missing_prerequisites(missing))
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        if outer is not None:
            shutil.rmtree(workspace.parent, ignore_errors=True)
            arena_root = outer.parent / (outer.name + ".autocode-arena")
            for anc in (workspace.parent.parent, arena_root):
                with contextlib.suppress(OSError):
                    anc.rmdir()
        raise
    # Arena names the fresh run destination, so a driver killed while start is still advancing still leaves
    # the row a run directory to reconcile.
    destination = workspace / ".autocode" / "runs" / f"arena-{ident}"
    row = {
        "id": ident,
        "case_id": case["id"],
        "case_sha256": case["sha256"],
        "cohort": args.cohort,
        "arm": arm,
        "version_sha256": version_identity(runner),
        "host": platform.node(),
        "python_version": platform.python_version(),
        "execution_kind": "fixture" if args.fixture else "live",
        "options": list(options),
        "timeout": args.timeout,
        "oracle_timeout": args.oracle_timeout,
        "workspace": str(workspace),
        "verdict": "RUNNING",
        "checks": [],
        "error": None,
        "plan_approval": "benchmark_automation" if args.approve_benchmark_plans else "operator",
        "elapsed_seconds": None,
        "usage": None,
        "estimated_usd": None,
        "spend": None,
        "run_counts": None,
        "delivery_timing": None,
        "upstream_catch_stage": None,
        "intervention_count": 0,
        "intervention_seconds": None,
        "failure_attribution": attribution.unknown(),
    }
    if arm == "autocode":
        row["run_dir"] = str(destination)
        row["routes"] = "not observed"
        row["launches"] = "not observed"
        row["cap_usd"] = "not observed"
    store.insert(row)  # Interrupted attempts remain visible and disqualify comparisons.
    started = time.monotonic()
    run: TaskRun | None = None
    raw_status = None
    command: tuple[str, ...] = ()
    persist_opts: tuple[str, ...] = ()
    env: dict[str, str] = {}

    def observe(view: dict, source: str) -> None:
        """Keep what this public view shows on the running row, before anything acts on it."""
        row.update(observation(view, source))
        store.progress(row)

    try:
        if arm == "autocode":
            env = _attempt_environment(directory, args.fixture, runner)
            candidate_entry = _coerce_candidate_entrypoint(getattr(args, "candidate_entrypoint", None))
            command = resolve_autocode_command(runner, candidate_entry)
            env = _apply_candidate_pythonpath(env, runner, candidate_entry)
            persist_opts, start_opts = _split_start_options(options)

            def start(**where):
                return TaskRun.start(
                    workspace,
                    case["task"],
                    command=command,
                    options=persist_opts,
                    start_options=start_opts,
                    env=env,
                    timeout=args.timeout,
                    cwd=runner,
                    **where,
                )

            try:
                run = start(run_dir=destination)
            except TaskRunError as error:
                if not _legacy_start_refusal(error):
                    raise
                run = start()  # a runner that predates --new-run-dir
            row["run_dir"] = str(run.run_dir)
            store.progress(row)
            raw_status = getattr(run, "status", None)
            if callable(raw_status):
                read_status = raw_status

                def observed_status(*a, **k):
                    view = read_status(*a, **k)
                    if isinstance(view, dict):
                        observe(view, "status")
                    return view

                run.status = observed_status  # type: ignore[method-assign]
            view, interv_count, interv_secs, catch_stage = _drive_autocode_run(
                run, args, directory, answers, observe=observe
            )
            write_json(directory / "status.json", view)
            row.update(
                runner_status=view["status"],
                needs=view.get("needs"),
                intervention_count=interv_count,
                intervention_seconds=interv_secs,
                upstream_catch_stage=catch_stage,
                candidate_sha256=snapshot(workspace),
            )
            if view["status"] in ("TASK_COMPLETE", "COMPLETE") and view.get("done") is not True:
                raise ArenaError("runner completion is not currently accepted by its public status view")
        else:
            agent_cmd = getattr(args, "agent_cmd", None)
            agent_model = getattr(args, "agent_model", None)
            status, usage, turn = _run_external_agent(
                workspace,
                case["task"],
                agent_cmd=agent_cmd,
                agent_model=agent_model,
                timeout=args.timeout,
                is_review=False,
            )
            turns = [turn]
            if arm == "fresh-review":
                # Keep the first turn's spend before the review turn can fail or time out.
                row.update(usage=usage, spend=attempt_spend(turns, pending=True))
                row["estimated_usd"] = row["spend"]["known_usd"]
                store.progress(row)
                staged_excludes = (":(exclude).venv", ":(exclude)**/__pycache__/**")
                patch_excludes = (":(exclude).autocode", *staged_excludes)
                git(workspace, "add", "-N", "--", ".", *staged_excludes, timeout=BULK_GIT_TIMEOUT)
                diff_text = git(workspace, "diff", base_head, "--", ".", *patch_excludes, timeout=BULK_GIT_TIMEOUT)
                status, rev_usage, rev_turn = _run_external_agent(
                    workspace,
                    _review_prompt(case["task"], diff_text),
                    agent_cmd=agent_cmd,
                    agent_model=agent_model,
                    timeout=args.timeout,
                    is_review=True,
                )
                turns.append(rev_turn)
                usage = {"turn1": usage, "turn2_review": rev_usage}
            spend = attempt_spend(turns)
            row.update(
                runner_status=status,
                needs=None,
                usage=usage,
                spend=spend,
                estimated_usd=spend["known_usd"],
                candidate_sha256=snapshot(workspace),
            )
        row["checks"] = evaluate(case, workspace, args.oracle_timeout)
        # Include newly created files in the retained patch; bookkeeping is excluded.
        # `git add` applies its ignored-path advice to every pathspec it is handed, negative
        # magic ones included, so naming .autocode here aborts any run whose workspace hides
        # its own bookkeeping, which AutoCode always does. `git diff` has no such advice.
        staged_excludes = (":(exclude).venv", ":(exclude)**/__pycache__/**")
        patch_excludes = (":(exclude).autocode", *staged_excludes)
        git(workspace, "add", "-N", "--", ".", *staged_excludes, timeout=BULK_GIT_TIMEOUT)
        patch = git(workspace, "diff", "--binary", base_head, "--", ".", *patch_excludes, timeout=BULK_GIT_TIMEOUT)
        patch_path = directory / "candidate.patch"
        patch_path.write_text(patch + "\n" if patch else "")
        cand_stats = policy.patch_impl_stats(patch)
        impl_cmp = policy.compare_impl_stats(
            case.get("maintainer_impl_files"),
            case.get("maintainer_impl_loc"),
            cand_stats["impl_files"],
            cand_stats["impl_loc"],
        )
        row.update(patch_path=str(patch_path), patch_sha256=digest(patch_path.read_bytes()), **impl_cmp)
        if version_identity(runner) != row["version_sha256"]:
            raise ArenaError("runner source changed during attempt")
        store.case(args.case)  # Recheck evaluator inputs after the Builder ran.
        row["verdict"] = policy.verdict(row["runner_status"], row["checks"])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as error:
        row.update(verdict="ERROR", error=str(error))
        if isinstance(error, TaskRunError) and error.run_dir is not None:
            row["run_dir"] = str(error.run_dir)
        if isinstance(error, TaskRunError) and error.interruption_reason:
            row["interruption_reason"] = error.interruption_reason
        elif isinstance(error, subprocess.TimeoutExpired):
            row["interruption_reason"] = "advance_timeout"
        if arm == "autocode" and command and workspace.is_dir():
            timed_out = isinstance(error, TaskRunError) and error.interruption_reason == "advance_timeout"
            if timed_out:
                row["ungraded_reason"] = "Worker cleanup could not be confirmed"
            # One more read of the run's public status view, kept as the attempt's last observation.
            with contextlib.suppress(OSError, ValueError, RuntimeError, subprocess.SubprocessError, tarfile.TarError):
                reread_view: Any
                target = run.run_dir if run is not None else None
                if run is not None and callable(raw_status):
                    reread_view = raw_status()
                else:
                    target = Path(error.run_dir) if isinstance(error, TaskRunError) and error.run_dir else None
                    if target is None and run is None:
                        listed = TaskRun.runs_in(workspace)
                        target = listed[0] if len(listed) == 1 else None
                    reread_view = (
                        TaskRun(
                            workspace, target, command=command, options=persist_opts, env=env, timeout=60, cwd=runner
                        ).status()
                        if target is not None
                        else None
                    )
                    if target is not None:
                        row["run_dir"] = str(target)
                if isinstance(reread_view, dict):
                    previous = reread_view
                    reread_view = _reconcile_view(
                        reread_view,
                        workspace=workspace,
                        run_dir=target,
                        command=command,
                        persist_opts=persist_opts,
                        env=env,
                        runner=runner,
                    )
                    row.update(observation(reread_view, "error_reread"))
                    if not (directory / "status.json").exists():
                        write_json(directory / "status.json", reread_view)
                    if row.get("runner_status") is None and isinstance(reread_view.get("status"), str):
                        row["runner_status"] = reread_view["status"]
                    if (
                        timed_out
                        and reread_view is not previous
                        and reread_view.get("status")
                        in {"PAUSED_UNCERTAIN_STAGE", "PAUSED_VERIFICATION_UNCERTAIN", "PAUSED_INTERRUPTED"}
                    ):
                        _grade_interrupted_commit(row, base_head, directory, store, case, runner)
    row["elapsed_seconds"] = time.monotonic() - started
    store.finish(row)
    write_json(directory / "result.json", row)
    return row


def _grade_interrupted_commit(row, base_head, directory, store, case, runner):
    """After model-free cleanup, grade a frozen commit without changing the live verdict."""
    workspace = Path(row["workspace"])
    row["ungraded_reason"] = "No stable committed source after cleanup"
    head = git(workspace, "rev-parse", "HEAD")
    if head == base_head or git(workspace, "diff", "--name-only", head):
        return
    git(workspace, "merge-base", "--is-ancestor", base_head, head)
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        export = Path(temp) / "candidate"
        checkout(workspace, head, export)
        if git(export, "rev-parse", "HEAD^{tree}") != git(workspace, "rev-parse", head + "^{tree}"):
            return
        patch_path = directory / "candidate.patch"
        git(
            workspace, "diff", "--binary", f"--output={patch_path.resolve()}", base_head, head, timeout=BULK_GIT_TIMEOUT
        )
        row.update(
            patch_path=str(patch_path),
            patch_sha256=digest(patch_path.read_bytes()),
            offline_commit=head,
            offline_sha256=snapshot(export),
        )
        row["ungraded_reason"] = "Offline oracle or evaluator could not be verified"
        checks = evaluate(case, export, row["oracle_timeout"])
        if store.case(case["id"]) != case or version_identity(runner) != row["version_sha256"]:
            return
        row["ungraded_reason"] = "Candidate source changed during offline checks"
        if git(workspace, "rev-parse", "HEAD") == head and not git(workspace, "diff", "--name-only", head):
            row["offline_checks"] = checks
            del row["ungraded_reason"]


def _reconcile_view(view, *, workspace, run_dir, command, persist_opts, env, runner):
    """Apply a bounded metadata-only checkpoint reconciliation offered by ``view``, if any."""
    if run_dir is None or not isinstance(view, dict) or not callable(getattr(TaskRun, "reconcile_only", None)):
        return view
    with contextlib.suppress(OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        reconciled = TaskRun(
            workspace,
            run_dir,
            command=command,
            options=persist_opts,
            env=env,
            timeout=60,
            cwd=runner,
        ).reconcile_only(view)
        if isinstance(reconciled, dict):
            return reconciled
    return view


def reconcile(args, store: Store) -> dict:
    """Record the public status of an interrupted attempt's run beside its RUNNING row.

    The row's verdict never changes (``compare`` still refuses it), and a repeat replaces the earlier record."""
    row = next((r for r in store.rows() if r["id"] == args.attempt), None)
    if row is None:
        raise ArenaError(f"no attempt {args.attempt}")
    if row["verdict"] != "RUNNING":
        raise ArenaError("only a running attempt can be reconciled")
    workspace = Path(row["workspace"])
    # A run is whatever public discovery lists: a destination reserved before its first checkpoint is not one.
    listed = TaskRun.runs_in(workspace)
    named = Path(row["run_dir"]).resolve() if row.get("run_dir") else None
    matching = [path for path in listed if path.resolve() == named]
    if matching:
        run_dir = matching[0]
    elif len(listed) == 1:
        run_dir = listed[0]
    elif listed:
        raise ArenaError(f"several runs found for attempt {args.attempt}: {sorted(map(str, listed))}")
    else:
        raise ArenaError(f"no run found for attempt {args.attempt}")
    runner = args.runner.resolve()
    directory = store.root / "attempts" / args.attempt
    persist_opts, _ = _split_start_options(tuple(row.get("options") or ()))
    candidate_entry = _coerce_candidate_entrypoint(getattr(args, "candidate_entrypoint", None))
    env = _apply_candidate_pythonpath(
        _attempt_environment(directory, row.get("execution_kind") == "fixture", runner),
        runner,
        candidate_entry,
    )
    command = resolve_autocode_command(runner, candidate_entry)
    view = TaskRun(
        workspace,
        run_dir,
        command=command,
        options=persist_opts,
        env=env,
        timeout=60,
        cwd=runner,
    ).status()
    if not isinstance(view, dict):
        raise ArenaError("the run's status view is not readable")
    view = _reconcile_view(
        view,
        workspace=workspace,
        run_dir=run_dir,
        command=command,
        persist_opts=persist_opts,
        env=env,
        runner=runner,
    )
    record = {**observation(view, "reconcile"), "run_dir": str(run_dir)}
    store.reconcile(args.attempt, record)
    return {"attempt": args.attempt, "reconciliation": record, "summary": spend_summary(record["spend"])}


def proposal(store: Store, cohort: str):
    # No automatic root-cause claim: supply evidence for investigation.
    failures = [r for r in store.rows(cohort) if r["verdict"] != "PASS"]
    visible = {c["id"] for c in store.cases() if c["split"] == "development"}
    rows = [
        {
            "attempt": r["id"],
            "case": r["case_id"],
            "outcome": r["verdict"],
            "failed_checks": [c["name"] for c in r["checks"] if not c["ok"]],
            "error": r["error"],
            "root_cause": r["failure_attribution"]["confirmed_diagnosis"] or "UNDETERMINED",
            "failure_attribution": r["failure_attribution"],
            **({"attribution_error": r["attribution_error"]} if r.get("attribution_error") else {}),
        }
        for r in failures
        if r["case_id"] in visible
    ]
    return {
        "cohort": cohort,
        "development_failures": rows,
        "investigate": [
            "requirements",
            "planning",
            "repo_exploration",
            "implementation",
            "testing",
            "validation",
            "completion",
            "provider_or_harness",
        ],
        "acceptance": "fresh paired regression and holdout evaluation; operator review",
        "self_modification": False,
        "promoted": False,
    }


def _positive_deadline(text: str) -> int:
    """An Arena deadline in seconds: it must leave time for the work it bounds."""
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def parser() -> argparse.ArgumentParser:
    """The arguments `autocode arena` reads; `autocode completion` reads them too."""
    result = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    result.add_argument(
        "--arena", type=Path, default=Path(".autocode/arena"), help="Arena store (default: .autocode/arena)"
    )
    sub = result.add_subparsers(dest="action", required=True)
    sub.add_parser("init", help="create the arena store")
    sub.add_parser("cases", help="list the prepared projects and their pinned revisions")
    add = sub.add_parser("ingest", help="pin a project, request, oracle and reference as a case")
    add.add_argument("id", help="case ID")
    add.add_argument("--repository", type=Path, required=True, help="local Git repository to pin")
    add.add_argument("--base", required=True, help="commit the case starts from")
    add.add_argument(
        "--issue",
        required=True,
        help="the issue (OWNER/REPO#N or URL), or OWNER/REPO@SHA for a change no issue describes",
    )
    add.add_argument("--issue-file", type=Path, help="file whose text is the request, in place of --issue text")
    add.add_argument("--note", help="free-text note kept with the case")
    add.add_argument("--oracle", type=Path, required=True, help="oracle script that judges an attempt")
    add.add_argument("--reference", type=Path, required=True, help="reference solution the oracle must accept")
    add.add_argument("--check", action="append", required=True, help="check command (repeatable)")
    add.add_argument(
        "--split",
        choices=("development", "regression", "holdout"),
        required=True,
        help="which split the case belongs to",
    )
    add.add_argument(
        "--oracle-timeout", type=_positive_deadline, default=60, help="seconds per oracle run (default: 60)"
    )
    run = sub.add_parser("run", help="run one case for a cohort")
    run.add_argument("case", help="case ID")
    run.add_argument("--cohort", required=True, help="cohort the attempt is recorded under")
    run.add_argument(
        "--arm",
        choices=("autocode", "single", "fresh-review"),
        default="autocode",
        help="execution arm: autocode (7-stage), single (Arm A), or fresh-review (Arm B)",
    )
    run.add_argument("--agent-cmd", help="agent command for single/fresh-review arms (default: claude)")
    run.add_argument("--agent-model", help="model name forwarded to default single/fresh-review agent CLI")
    run.add_argument("--answers-file", type=Path, help="JSON map of deterministic answers for NEEDS_INPUT")
    run.add_argument(
        "--runner", type=Path, default=Path(__file__).resolve().parent.parent, help="autocode checkout to run"
    )
    run.add_argument(
        "--candidate-entrypoint",
        default=None,
        help="candidate CLI command (e.g. 'python -m autocode'); never spawns tools/autocode.py",
    )
    run.add_argument("--option", action="append", default=[], help="repeat; use --option=--FLAG for flags")
    run.add_argument("--fixture", action="store_true", help="run on the fake provider")
    run.add_argument("--i-authorize-live-model-spend", action="store_true", help="allow a paid live-model run")
    run.add_argument("--approve-benchmark-plans", action="store_true", help="approve each plan without review")
    run.add_argument("--timeout", type=_positive_deadline, default=1200, help="per CLI invocation deadline")
    run.add_argument(
        "--oracle-timeout", type=_positive_deadline, default=60, help="seconds per oracle run (default: 60)"
    )
    reconcile_parser = sub.add_parser(
        "reconcile", help="record an interrupted attempt's run usage beside its RUNNING row"
    )
    reconcile_parser.add_argument("attempt", help="attempt ID")
    reconcile_parser.add_argument(
        "--runner", type=Path, default=Path(__file__).resolve().parent.parent, help="autocode checkout to read with"
    )
    reconcile_parser.add_argument(
        "--candidate-entrypoint",
        default=None,
        help="candidate CLI command (e.g. 'python -m autocode'); never spawns tools/autocode.py",
    )
    report = sub.add_parser("report", help="summarize recorded attempts")
    report.add_argument("--cohort", help="only this cohort")
    score = sub.add_parser("scorecard", help="compute 5-metric Silent-Killer benchmark scorecard")
    score.add_argument("--cohort", action="append", help="cohort(s) to include (repeatable; default: all)")
    score.add_argument("--markdown", action="store_true", help="print Markdown BENCHMARK.md table")
    score.add_argument("--out", type=Path, help="optional path to write Markdown scorecard")
    paired_parser = sub.add_parser(
        "paired", help="report side-by-side delivery time, spend, calls and comparability for two cohorts"
    )
    paired_parser.add_argument("--baseline", required=True, help="baseline cohort")
    paired_parser.add_argument("--candidate", required=True, help="candidate cohort")
    paired_parser.add_argument("--markdown", action="store_true", help="print Markdown paired report")
    paired_parser.add_argument("--out", type=Path, help="optional path to write Markdown paired report")
    prop = sub.add_parser("propose", help="propose the next cases to run for a cohort")
    prop.add_argument("--cohort", required=True, help="cohort to propose for")
    annotate = sub.add_parser("annotate", help="append an operator's evidence-backed failure investigation")
    annotate.add_argument("attempt", help="attempt ID")
    annotate.add_argument("--report", type=Path, required=True, help="attribution JSON report")
    annotate.add_argument("--reviewer", help="explicit independent reviewer for a confirmed diagnosis")
    gate = sub.add_parser("compare", help="compare a candidate cohort against a baseline")
    gate.add_argument("--baseline", required=True, help="baseline cohort")
    gate.add_argument("--candidate", required=True, help="candidate cohort")
    return result


def main(argv=None):
    arguments = parser()
    args = arguments.parse_args(argv)
    store = Store(args.arena)
    try:
        if args.action == "init":
            store.initialize()
            result = {"initialized": str(store.root)}
        elif not store.exists():  # one message for every action, not an errno or a sqlite traceback
            raise ArenaError(f"No arena store at {store.root}; run autocode arena init first")
        elif args.action == "cases":
            result = {
                "cases": [
                    {key: case[key] for key in ("id", "issue_ref", "split", "base_commit")}
                    for case in (store.case(row["id"]) for row in store.cases())
                ]
            }
        elif args.action == "ingest":
            result = ingest(args, store)
        elif args.action == "run":
            result = attempt(args, store)
        elif args.action == "reconcile":
            result = reconcile(args, store)
        elif args.action == "report":
            result = policy.summarize(store.rows(args.cohort))
        elif args.action == "scorecard":
            known_cases = {c["id"]: store.case(c["id"]) for c in store.cases()}
            result = policy.scorecard(store.rows(), cohorts=args.cohort, cases=known_cases)
            markdown = policy.format_scorecard_markdown(result)
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(markdown)
            if args.markdown:
                print(markdown, end="")
                return 0
        elif args.action == "paired":
            result = policy.paired(
                store.rows(args.baseline),
                store.rows(args.candidate),
                baseline_name=args.baseline,
                candidate_name=args.candidate,
            )
            markdown = policy.format_paired_markdown(result)
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(markdown)
            if args.markdown:
                print(markdown, end="")
                return 0
        elif args.action == "propose":
            result = proposal(store, args.cohort)
            write_json(store.root / "proposals" / (digest(args.cohort.encode()) + ".json"), result)
        elif args.action == "annotate":
            result = store.annotate(args.attempt, attribution.read_json(args.report), reviewer=args.reviewer)
        else:
            cases = [store.case(c["id"]) for c in store.cases()]
            result = policy.compare(cases, store.rows(args.baseline), store.rows(args.candidate))
        print(encode(result))
        if args.action == "run":
            return 0 if result["verdict"] == "PASS" else 2 if result["verdict"] == "STOPPED" else 1
        if args.action == "compare" and result["decision"] == "REJECT":
            return 1
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as error:
        arguments.exit(2, f"arena error: {error}\n")


def cli():
    return main()


if __name__ == "__main__":
    raise SystemExit(main())
