"""Ablation arm C: one build agent, a review by a model of another family, one repair round.

The plain flow AutoCode's stages are measured against (owner request 2026-11-30): Claude Code builds the
brief in one session and runs the tests; GLM-5.3 (Z.AI Coding Plan) through Kilo reviews the uncommitted
change and runs the tests, reporting only real defects; when it finds any, the same Claude session gets them
once to repair. No plan, no gates. Run it as a baseline agent (``scenarios/run.py baseline``), which sends the brief on stdin and
judges the delivered project with the scenario's oracle:

    scenarios/run.py baseline ID --baseline-command \
      ".venv/bin/python scenarios/harness/build_review.py {project}" --i-authorize-live-model-spend

It writes what each call cost and took to ``build_review.json`` beside the project. Exit 0 claims completion,
as a plain agent's exit does; a build call that fails or times out exits 1.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

# Removed from the nested Claude Code call, as AutoCode's own Claude provider removes them, so a nested
# subscription login keeps working (tools/providers/claude.py REMOVED_ENV; the harness never imports tools/).
CLAUDE_REMOVED_ENV = (
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_REMOTE_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_DEBUG",
    "CLAUDE_CODE_DIAGNOSTICS_FILE",
    "CLAUDE_CODE_TEE_SDK_STDOUT",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_EFFORT",
    "CLAUDE_AUTO_BACKGROUND_TASKS",
    "CLAUDE_CODE_ENTRYPOINT",
)

BUILD = """{brief}

---
You are working in this repository. Do the task above completely: change the code, add or update tests that
prove the change, and run the project's tests until they pass. Do not commit. When you finish, say briefly
what you changed."""

REVIEW = """Another engineer was given this task:

<task>
{brief}
</task>

They changed this repository; the change is not committed (see `git status` and `git diff HEAD`, and read any
new untracked files). Review it against the task and run the project's tests.

Report only real defects: a requirement of the task that is not met, a bug or crash in the changed code, a
changed behaviour with no test, or a test that fails or proves nothing. Do not report style, naming, or
hardening for situations the task does not raise. Do not edit any file.

End your answer with exactly one line of JSON and nothing after it:
{{"verdict": "pass" or "fail", "findings": [{{"file": "...", "problem": "...", "evidence": "..."}}]}}
"pass" means no real defect; "fail" lists each one."""

REPAIR = """An independent reviewer checked your change and reported these problems:

{findings}

Fix the ones that are real (you may disagree with one that is wrong; say why), run the project's tests until
they pass, and do not commit. When you finish, say briefly what you changed."""


def claude(project: Path, prompt: str, model: str, effort: str | None, session: str | None, timeout: int) -> dict:
    argv = [
        "claude",
        "-p",
        "--model",
        model,
        *(["--effort", effort] if effort else []),
        "--output-format",
        "json",
        "--permission-mode",
        "bypassPermissions",
        "--setting-sources",
        "project",
        "--strict-mcp-config",
        *(["--resume", session] if session else []),
    ]
    env = {k: v for k, v in os.environ.items() if k not in CLAUDE_REMOVED_ENV}
    env.update(IS_SANDBOX="1", DISABLE_AUTOUPDATER="1", FORCE_PROMPT_CACHING_5M="1")
    return _call(argv, project, prompt, env, timeout, _claude_result)


def _claude_result(stdout: str) -> dict:
    data = json.loads(stdout.strip().splitlines()[-1])
    return {
        "ok": not data.get("is_error"),
        "cost_usd": data.get("total_cost_usd") or 0.0,
        "session": data.get("session_id"),
        "turns": data.get("num_turns"),
        "text": data.get("result") or "",
    }


def kilo(project: Path, prompt: str, model: str, variant: str | None, timeout: int) -> dict:
    argv = [
        "kilo",
        "run",
        "--format",
        "json",
        "--auto",
        "--dir",
        str(project),
        "--model",
        model,
        *(["--variant", variant] if variant else []),
    ]
    # Kilo refuses an API key in the environment beside its own login.
    env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    return _call([*argv, prompt], project, None, env, timeout, kilo_result)


def kilo_result(stdout: str) -> dict:
    """Cost, tokens, text and any error from Kilo's JSON events (one object per line)."""
    cost, text, error, tokens = 0.0, [], None, {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        part = event.get("part") or {}
        if event.get("type") == "error":
            error = ((event.get("error") or {}).get("data") or {}).get("message") or "error"
        if part.get("type") == "text" and part.get("text"):
            text.append(part["text"])
        if part.get("type") == "step-finish":
            cost += part.get("cost") or 0.0
            for key, value in (part.get("tokens") or {}).items():
                if isinstance(value, (int, float)):
                    tokens[key] = tokens.get(key, 0) + value
    return {"ok": error is None, "error": error, "cost_usd": cost, "tokens": tokens, "text": "\n".join(text)}


def _call(argv, project, stdin, env, timeout, parse) -> dict:
    started = time.monotonic()
    try:
        proc = subprocess.run(argv, cwd=project, input=stdin, capture_output=True, text=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timed out after {timeout}s", "cost_usd": 0.0, "seconds": timeout}
    seconds = round(time.monotonic() - started, 1)
    try:
        result = parse(proc.stdout)
    except (ValueError, IndexError) as error:
        result = {"ok": False, "error": f"unreadable output: {error}", "cost_usd": 0.0}
    if proc.returncode != 0:
        result["ok"] = False
        result.setdefault("error", (proc.stderr or proc.stdout)[-500:])
    return {**result, "exit": proc.returncode, "seconds": seconds}


def verdict(text: str) -> dict | None:
    """The review's last JSON line, or None when it gave none."""
    for line in reversed(text.strip().splitlines()):
        line = line.strip().strip("`")
        if line.startswith("{"):
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            if answer.get("verdict") in ("pass", "fail"):
                return {"verdict": answer["verdict"], "findings": list(answer.get("findings") or [])}
    return None


def snapshot(project: Path) -> str:
    """The working tree as a Git tree (untracked files included), to put back what a reviewer changed."""
    git(project, "add", "-A")
    return git(project, "write-tree")


def restore(project: Path, tree: str) -> bool:
    """Put the tree back if the review changed it. True when it had."""
    changed = snapshot(project) != tree
    if changed:
        git(project, "read-tree", "--reset", "-u", tree)
    git(project, "reset", "-q")
    return changed


def git(project: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True, text=True).stdout.strip()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", type=Path)
    parser.add_argument("--builder-model", default="claude-opus-5-5")
    parser.add_argument("--builder-effort", default="medium")
    parser.add_argument("--reviewer-model", default="zai-coding-plan/glm-5.3")
    parser.add_argument("--reviewer-variant", default="high")
    parser.add_argument("--repair-rounds", type=int, default=1, help="reviews, each followed by a repair when it fails")
    parser.add_argument("--call-timeout-minutes", type=int, default=20)
    args = parser.parse_args(argv)
    project = args.project.resolve()
    brief = sys.stdin.read()
    timeout = 60 * args.call_timeout_minutes
    record = {"builder": args.builder_model, "reviewer": args.reviewer_model, "calls": []}
    out = project.parent / "build_review.json"

    def save(step: str, call: dict) -> dict:
        record["calls"].append({"step": step, **{k: v for k, v in call.items() if k != "text"}})
        record["cost_usd"] = round(sum(c.get("cost_usd") or 0.0 for c in record["calls"]), 4)
        out.write_text(json.dumps(record, indent=2))
        return call

    build = save(
        "build", claude(project, BUILD.format(brief=brief), args.builder_model, args.builder_effort, None, timeout)
    )
    if not build["ok"]:
        return 1
    session = build.get("session")
    for round_ in range(max(1, args.repair_rounds)):
        tree = snapshot(project)
        review = kilo(project, REVIEW.format(brief=brief), args.reviewer_model, args.reviewer_variant, timeout)
        review["reverted_reviewer_edits"] = restore(project, tree)
        answer = verdict(review.get("text") or "")
        review["verdict"] = answer["verdict"] if answer else None
        review["findings"] = answer["findings"] if answer else []
        save(f"review-{round_ + 1}", review)
        if not answer or answer["verdict"] == "pass" or not args.repair_rounds:
            break
        findings = "\n".join(
            f"- {f.get('file', '')}: {f.get('problem', '')} ({f.get('evidence', '')})" for f in answer["findings"]
        )
        repair = save(
            "repair",
            claude(
                project, REPAIR.format(findings=findings), args.builder_model, args.builder_effort, session, timeout
            ),
        )
        if not repair["ok"]:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
