"""`autocode simplify`: hand a change you already made to another vendor's model for one cleanup pass.

    autocode simplify [--workspace PATH] [--base REF] [--files PATH ...] [--test-command CMD | --test-cmd CMD]
                      [--goal TEXT] [--producer TOOL] [--timeout S] [--apply] [--json]

A check-like command in the family of `autocode verify` and `autocode pr` (#4504): no Planner, Builder or
approval, it asks the person nothing, never pushes, commits, opens a pull request or merges, and writes
nothing in the checkout except its evidence under ``.autocode/simplify/`` and, only with ``--apply``, the
simplified files. The change is read as `verify` reads it. The test command runs on it in a scratch copy
(the baseline); one write-enabled call to the model `verify`'s review would choose edits that copy; the same
command reruns; the edit is kept only when the tests pass, every changed file is in scope, the scope's
non-blank lines went down and its complexity count did not go up. The report's ``next`` (#4522) tells the
calling agent to reload modified files after ``--apply`` (``reload_files``) or do nothing (``none``).

Exit codes: 0 simplified, no safe simplification or nothing to simplify; 20 the baseline tests are not green
or there is no test command; 2 the command could not run (no Git checkout, unknown base, bad ``--files``,
``--apply`` refused).

Layer: runtime, over `verify`'s helpers and the proof engine; imports nothing above them.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path

try:
    from . import autocode_change_check as check
    from . import autocode_change_report as report_text
    from . import autocode_change_review as change_review
    from . import autocode_git_staging as git_staging
    from . import autocode_living_context as living_context
    from . import autocode_prompts as prompts
    from . import autocode_scratch_location as scratch_location
    from . import autocode_stage_guard as stage_guard
    from . import autocode_util as util
    from . import autocode_verify as proof
    from . import provider_conformance_transport as transport
except ImportError:
    import autocode_change_check as check
    import autocode_change_report as report_text
    import autocode_change_review as change_review
    import autocode_git_staging as git_staging
    import autocode_living_context as living_context
    import autocode_prompts as prompts
    import autocode_scratch_location as scratch_location
    import autocode_stage_guard as stage_guard
    import autocode_util as util
    import autocode_verify as proof
    import provider_conformance_transport as transport

EVIDENCE = Path(".autocode") / "simplify"
SCHEMA = util.model_output_schema({"type": "object", "properties": {"summary": {"type": "string"}}})
# decision keywords and operators, counted the same way in every language
DECISIONS = re.compile(r"\b(?:elif|else\s+if|if|for|while|case|catch|except|and|or)\b|&&|\|\||\?")
PROMPT = """Simplify the change below. Edit only the files in scope, in this working copy.

Remove single-use helpers, forwarding wrappers, dead branches, unrequested fallbacks and flags. Keep public
names, signatures and behavior. The tests must still pass: {test_command}

Files in scope: {scope}
{goal}
{rules}

The change against {base}:
{diff}"""
INLINE_SCHEMA = "\n\nReturn only one JSON object (no markdown fences, no commentary) matching this JSON Schema:\n"


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="autocode simplify",
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    top.add_argument("--workspace", help="the Git checkout holding the change (default: the one this folder is in)")
    top.add_argument("--base", default="HEAD", help="what the change is compared with (default: HEAD)")
    top.add_argument(
        "--files", nargs="+", action="extend", help="the files to simplify (default: the changed source files)"
    )
    top.add_argument(
        "--test-command",
        "--test-cmd",
        dest="test_command",
        help="the command that runs the project's tests (default: the project's, or detected)",
    )
    top.add_argument("--goal", help="what the change was for, one line")
    top.add_argument(
        "--producer",
        choices=change_review.PRODUCERS,
        help="the tool that wrote the change, so a model of another vendor simplifies it, or person",
    )
    top.add_argument(
        "--timeout",
        type=check.positive_timeout,
        default=proof.DEFAULT_TIMEOUT,
        help="seconds each test run may take (default: 900)",
    )
    top.add_argument("--apply", action="store_true", help="write a safe simplification into the checkout")
    top.add_argument("--json", action="store_true", help="print the report as JSON")
    return top


def _measure(contents) -> tuple[int, int]:
    """Non-blank lines and decision count over the bytes of the scope's files."""
    texts = [data.decode("utf-8", errors="replace") for data in contents]
    return (
        sum(1 for text in texts for line in text.splitlines() if line.strip()),
        sum(len(DECISIONS.findall(text)) for text in texts),
    )


def _attempt(workspace, base_commit, evidence, changes, scope, args, choose_reviewer, execute) -> dict:
    """Baseline, one model call and the ratchet in a scratch copy; the report, with ``--apply`` done."""
    framework = proof.detect_framework(workspace, python=proof.python_for(workspace))
    command, source = check.test_command(workspace, args.test_command, framework)
    common = {
        "base": base_commit,
        "scope": scope,
        "test_command": command,
        "test_command_source": source,
        "evidence": str(evidence),
    }
    if not command:
        return common | {"status": "no_test_command"}
    tree = scratch_location.scratch_root(evidence) / "tree"
    try:
        proof.make_tree(workspace, base_commit, tree, workspace, changes, **check._dependencies(workspace))
    except ValueError as error:
        # the engine will not copy dependencies it cannot copy safely: the copy gets none, and the report says so
        proof.make_tree(workspace, base_commit, tree, workspace, changes)
        common |= {"dependencies_refused": str(error)}
    before = {path: (tree / path).read_bytes() for path in scope}
    baseline = proof.run_suite(
        framework, command, tree, evidence, "baseline", timeout=args.timeout, source_workspace=workspace
    )
    if baseline.get("exit_code") != 0:
        return common | {"status": "tests_not_green"}

    snapshot = proof.commit_worktree(tree)
    tool, _ = change_review.producer(args.producer, workspace)
    reviewer = choose_reviewer(tool, workspace)

    def discarded(reason, **more):
        return common | {"status": "no_safe_simplification", "reason": reason} | more

    if reviewer.get("unavailable"):
        return discarded("model_failed", detail=reviewer["unavailable"])
    diff, cut = change_review.diff_text(workspace, base_commit)
    living_rules = living_context.prompt_block(workspace, mode="simplify", base=base_commit)
    simplicity_rules = prompts.get("fragments/support/simplicity.md") + (
        "\n\n" + living_rules.strip() if living_rules else ""
    )
    model_prompt = PROMPT.format(
        test_command=command,
        scope=", ".join(scope),
        goal=f"Goal: {args.goal}\n" if args.goal else "",
        rules=simplicity_rules,
        base=base_commit,
        diff=diff + ("\nThe diff is cut to fit; read the remaining changed files in the repository.\n" if cut else ""),
    )
    execute = execute or transport.execute
    adapter = transport.adapter_for(reviewer["provider"]) if execute is transport.execute else None
    if change_review._needs_inline_schema(adapter):
        model_prompt += INLINE_SCHEMA + json.dumps(SCHEMA, separators=(",", ":")) + "\n"
    try:
        result = execute(
            adapter=adapter,
            workspace=tree,
            directory=evidence / "model",
            model=reviewer["model"],
            effort=reviewer.get("effort") or ("high" if reviewer["provider"] == "codex" else None),
            session=None,
            allow_write=True,
            prompt=model_prompt,
            schema=SCHEMA,
            env=dict(os.environ),
            timeout=change_review.TIMEOUT_SECONDS,
            supervised=True,
            role=change_review.ROLE,
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        return discarded("model_failed", detail=str(error).splitlines()[0] if str(error) else type(error).__name__)
    if result.get("timed_out") or result.get("report") is None:
        return discarded("model_failed", detail=str(result.get("report_error") or "no readable answer or timed out"))
    if result.get("exit_code") not in (None, 0):
        return discarded("model_failed", detail=f"provider exited {result['exit_code']}")

    edits = proof.changed_files(tree, snapshot)
    if not edits:
        return discarded("no_edit")
    if any(path not in scope or status == "deleted" for path, status in edits.items()):
        return discarded("out_of_scope")
    rerun = proof.run_suite(
        framework, command, tree, evidence, "ratchet", timeout=args.timeout, source_workspace=workspace
    )
    if rerun.get("exit_code") != 0:
        return discarded("tests_failed")
    start, end = _measure(before.values()), _measure((tree / path).read_bytes() for path in scope)
    lines = {"before": start[0], "after": end[0]}
    complexity = {"before": start[1], "after": end[1]}
    if lines["after"] >= lines["before"]:
        return discarded("not_smaller")
    if complexity["after"] > complexity["before"]:
        return discarded("more_complex")

    modified = sorted(edits)
    with git_staging.staged(tree, lambda path: False) as env:
        raw = subprocess.run(
            [
                "git",
                "-C",
                str(tree),
                "diff",
                "--cached",
                "--binary",
                "--no-color",
                "--no-ext-diff",
                snapshot,
                "--",
                *modified,
            ],
            env=env,
            check=True,
            capture_output=True,
        ).stdout
    (evidence / "simplification.patch").write_bytes(raw)
    report = common | {
        "status": "simplified",
        "diff": raw.decode("utf-8", errors="replace"),
        "lines": lines,
        "complexity": complexity,
        "modified_files": modified,
        "reviewer": {
            "tool": reviewer["provider"],
            "model": reviewer["model"],
            "another_vendor": reviewer["independent"],
        },
    }
    if not args.apply:
        patch = (EVIDENCE / evidence.name / "simplification.patch").as_posix()
        return report | {"apply": {"command": ["git", "apply", patch]}}
    changed = [
        path for path in scope if not (workspace / path).is_file() or (workspace / path).read_bytes() != before[path]
    ]
    if changed:
        raise check.CheckError(f"{', '.join(changed)} changed in the checkout since the baseline; nothing was applied")
    with git_staging.staged(workspace, lambda path: path == ".autocode" or path.startswith(".autocode/")) as env:
        undo = subprocess.run(
            ["git", "-C", str(workspace), "write-tree"], env=env, check=True, capture_output=True, text=True
        ).stdout.strip()
    written = []
    try:
        for path in modified:
            (workspace / path).write_bytes((tree / path).read_bytes())
            written.append(path)
    except OSError as error:
        for done in written:
            (workspace / done).write_bytes(before[done])
        raise check.CheckError(f"could not write {path}: {error}; nothing was applied") from error
    restore = ["git", "restore", f"--source={undo}", "--worktree", "--", *modified]
    return report | {"applied": True, "undo": {"tree": undo, "command": restore}}


def simplify(workspace, args, *, choose_reviewer=change_review.choose, execute=None) -> dict:
    """The change in ``workspace`` against ``args.base``, simplified or not; saved and returned."""
    if refusal := stage_guard.refusal():
        raise check.CheckError(refusal)
    workspace = check._toplevel(Path(workspace))
    base_commit = check._commit(workspace, args.base)
    with contextlib.suppress(OSError, subprocess.CalledProcessError):
        git_staging.ensure_git_excludes(workspace, ("/.autocode/",))
    changes = proof.changed_files(workspace, base_commit)
    if args.files:
        normalized = []
        for raw in args.files:
            path = posixpath.normpath(raw)
            if path not in changes:
                raise check.CheckError(f"{raw} is not touched by the change against {args.base}")
            if changes[path] == "deleted":
                raise check.CheckError(f"{raw} is deleted by the change and cannot be simplified")
            normalized.append(path)
        scope = sorted(set(normalized))
    else:
        scope = [
            path
            for path, status in changes.items()
            if status != "deleted" and proof.is_code_path(path) and not proof.is_test_path(path)
        ]
    moment = dt.datetime.now(dt.UTC)
    while True:
        stamp = moment.strftime("%Y%m%dT%H%M%S%fZ")
        evidence = workspace / EVIDENCE / stamp
        if not evidence.exists():
            break
        moment += dt.timedelta(microseconds=1)
    evidence.mkdir(parents=True, exist_ok=False)
    if scope:
        try:
            report = _attempt(workspace, base_commit, evidence, changes, scope, args, choose_reviewer, execute)
        finally:
            proof.remove_tree(workspace, scratch_location.scratch_root(evidence) / "tree")
    else:
        detail = "the change touches no source file" if changes else f"the checkout matches {base_commit[:12]}"
        report = {"status": "nothing_to_simplify", "base": base_commit, "scope": [], "detail": detail}
        report |= {"evidence": str(evidence)}
    report |= {"next": report_text.simplify_next(report)}
    util.atomic_json(evidence / "report.json", report)
    return report


def render(report: dict) -> str:
    status = report["status"]
    lines = []
    if status == "nothing_to_simplify":
        lines.append(f"Nothing to simplify: {report['detail']}.")
    elif status == "no_test_command":
        lines.append("No test command: name one with --test-cmd, so the edit can be checked.")
    elif status == "tests_not_green":
        lines.append(f"Tests: {report['test_command']} ({report['test_command_source']})")
        lines.append("The tests do not pass on the change, so nothing was simplified.")
    elif status == "no_safe_simplification":
        lines.append(
            f"No safe simplification: {report['reason']}" + (f" ({report['detail']})" if report.get("detail") else "")
        )
    else:
        lines.append(f"Tests: {report['test_command']} ({report['test_command_source']})")
        lines.append(
            f"Simplified {len(report['modified_files'])} file(s): lines {report['lines']['before']} -> "
            f"{report['lines']['after']}, complexity {report['complexity']['before']} -> {report['complexity']['after']}."
        )
        reviewer = report["reviewer"]
        lines.append(f"Edited by {reviewer['tool']} ({reviewer['model']}).")
        if report.get("applied"):
            lines.append(f"Applied. Undo with: {' '.join(report['undo']['command'])}")
        else:
            lines.append(f"Apply it with: {' '.join(report['apply']['command'])}")
    lines.append(f"Evidence: {report['evidence']}")
    return "\n".join(lines)


def cli(argv=None, *, choose_reviewer=change_review.choose, execute=None) -> int:
    args = parser().parse_args(argv)
    try:
        report = simplify(
            Path(args.workspace) if args.workspace else Path.cwd(),
            args,
            choose_reviewer=choose_reviewer,
            execute=execute,
        )
    except check.CheckError as error:
        if args.json:
            print(json.dumps({"error": str(error)}))
        else:
            print(f"autocode simplify: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 20 if report["status"] in ("tests_not_green", "no_test_command") else 0
