"""Ablation arms D and E: one build agent, AutoCode's own check of the change, one repair round.

The agent builds and AutoCode only judges (owner request 2026-12-02). Claude Code builds the brief in one
session, as in arm C (build_review.py). `autocode verify` then checks the uncommitted change: it replays the
project's tests on the original code and on the change, and another vendor's model reviews the diff. What it
finds goes back to the same Claude session once, and a last check decides what the flow claims: exit 0 only
when AutoCode's check ran, found no defect and says it checked the change (its ``outcome`` is ``no_defects``).
A change it still faults, could not run on, or could not check (no test shows it and no model reviewed it) is
a stop, and so is a build that changed no file.

Arm E adds AutoCode's planning before the build. With ``--plan-scenario ID`` the flow first runs the scenario
through Requirements, the Planner and the Plan Reviewer alone (``scenarios/run.py run ID --profile
claude-plan-only``, whose driver answers as the scenario's person and accepts the plan), and the builder gets
the accepted plan with the brief. A planning run that ends anywhere else is a stop, and nothing is built.
Its evidence goes beside this run's own evidence directory, where its project's paths are as short as any
other run's. ``--plan FILE`` gives the builder a plan some other run exported instead (its
``plan-files/NN.md``).

Run it as a baseline agent (``scenarios/run.py baseline``), which sends the brief on stdin and judges the
delivered project with the scenario's oracle:

    scenarios/run.py baseline ID --baseline-command \
      ".venv/bin/python scenarios/harness/build_check.py {project}" --i-authorize-live-model-spend

It writes what each call cost and took, and each check's report, to ``build_check.json`` beside the project.
`autocode verify` reports no cost for its review call, so a check's ``cost_usd`` is null: unknown, never zero.
The check never sees the brief or the plan: `autocode verify` takes neither, so its review judges the diff
alone. The harness drives the CLI and never imports tools/.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

try:
    from . import build_review
except ImportError:  # run as a script, as `scenarios/run.py baseline` runs it
    import build_review

REPO = Path(__file__).resolve().parents[2]
RECORD = "build_check.json"
PLAN_PROFILE = "claude-plan-only"
ACCEPTED = "TASK_COMPLETE"  # where a plan-only run ends once its plan is accepted

PLAN = """{brief}

---
The person who asked answered questions about this task and approved the plan below. Build to it: every
acceptance criterion in it must hold, and what it puts out of scope stays out.

<plan>
{plan}
</plan>"""

REPAIR = """AutoCode checked your change: it ran the project's tests on the original code and on your change,
and a model from another vendor reviewed the diff. It reported:

{findings}

Fix the ones that are real (you may disagree with one that is wrong; say why), run the project's tests until
they pass, and do not commit. When you finish, say briefly what you changed."""

UNTESTED = (
    "No test shows what the change does: no added or changed test fails on the original code and passes with "
    "the change. Add one that does."
)


def plan_text(path: Path) -> str:
    """The plan a person reads in an `autocode plan --export` file: its "Full plan" part, without the canonical
    JSON before it and the export notes after it. The whole file when it has no such part."""
    text = path.read_text()
    start = text.find("\n## Full plan\n")
    if start < 0:
        return text.strip()
    end = text.find("\n## Export details\n", start)
    return text[start + 1 : end if end > 0 else len(text)].strip()


def plan(scenario: str, out: Path, runner: list[str], minutes: int) -> dict:
    """Run ``scenario`` through AutoCode's planning alone and return the call: ``plan`` is the file its person
    accepted, and ``ok`` is false when the run ended anywhere but at an accepted plan."""
    argv = [*runner, "run", scenario, "--profile", PLAN_PROFILE, "--i-authorize-live-model-spend"]
    argv += ["--out", str(out), "--timeout-minutes", str(minutes)]
    saved = f"*-{scenario}-{PLAN_PROFILE}-*/result.json"
    before = set(out.glob(saved))  # ``out`` may hold earlier planning runs of this scenario
    limit = 60 * (minutes + 5)  # the runner's own limit is ``minutes``; this only bounds a runner that hangs
    started = time.monotonic()
    try:
        # The run builds nothing, so its own verdict is never a pass and its exit code says nothing here.
        subprocess.run(argv, capture_output=True, text=True, timeout=limit, check=False)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timed out after {limit}s", "cost_usd": None, "seconds": limit}
    call: dict = {"seconds": round(time.monotonic() - started, 1), "cost_usd": None}
    results = sorted(set(out.glob(saved)) - before)
    if not results:
        return {**call, "ok": False, "error": "the planning run left no result"}
    result = json.loads(results[-1].read_text())
    exported = [
        gate["plan_file"]["file"]
        for gate in result.get("approvals") or []
        if gate.get("gate") == "approve_plan" and ((gate.get("plan_file") or {}).get("export") or {}).get("exit") == 0
    ]
    call |= {
        "status": result.get("runner_status"),
        "run": str(results[-1].parent),
        "cost_usd": (result.get("cost") or {}).get("spent_usd"),
        "person_cost_usd": result.get("person_cost_usd"),
        "questions": len(result.get("answers") or []),
        "plan": exported[-1] if exported else None,
    }
    call["ok"] = call["status"] == ACCEPTED and call["plan"] is not None
    if not call["ok"]:
        call["error"] = result.get("harness_error") or f"planning ended at {call['status']} with no accepted plan"
    return call


def check(project: Path, autocode: list[str], producer: str, timeout: int) -> dict:
    """One `autocode verify` of the uncommitted change: its report, or why it could not check."""
    argv = [*autocode, "verify", "--workspace", str(project), "--producer", producer, "--json"]
    started = time.monotonic()
    try:
        proc = subprocess.run(argv, cwd=project, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timed out after {timeout}s", "cost_usd": None, "seconds": timeout}
    result = {"exit": proc.returncode, "cost_usd": None, "seconds": round(time.monotonic() - started, 1)}
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        return {**result, "ok": False, "error": f"unreadable output: {(proc.stderr or proc.stdout)[-500:]}"}
    # 0 is no defect and 1 is defects; anything else, or a report without a count, could not check.
    if proc.returncode not in (0, 1) or not isinstance(report, dict) or not isinstance(report.get("defects"), int):
        said = report.get("error") if isinstance(report, dict) else None
        return {**result, "ok": False, "error": said or (proc.stderr or proc.stdout)[-500:]}
    return {**result, "ok": True, "report": report}


def problems(report: dict) -> list[str]:
    """What the check found, one line each for the builder: broken, failing and lost tests, whatever else the
    test replay fails the change for, the review's findings and a change no test shows. An advisory finding is
    passed on but marked: the reviewer had no failing input."""
    rows = [f"A test that passed on the original code fails with your change: {name}" for name in report["regressions"]]
    rows += [f"A test you added or changed fails: {name}" for name in report["failing_changed_tests"]]
    # A check before #4386 had neither list.
    rows += [
        f"A test that passed on the original code is gone or no longer runs (removed, renamed or skipped): {name}"
        for name in report.get("lost_tests") or []
    ]
    rows += [f"The test replay fails your change: {reason}" for reason in report.get("other_failures") or []]
    for finding in (report.get("review") or {}).get("findings") or []:
        line = (finding.get("lines") or [0])[0]
        where = f"{finding.get('file', '')}:{line}" if line else finding.get("file", "")
        advisory = "" if finding.get("severity") == "blocking" else " (advisory: no failing input was shown)"
        rows.append(f"{where}: {finding.get('summary', '')}{advisory}")
    if report.get("untested"):
        rows.append(UNTESTED)
    return rows


def needs_repair(report: dict) -> bool:
    """A defect (a broken or failing test, a blocking finding) or a change no test shows. An advisory finding
    alone does not send the change back."""
    return bool(report["defects"] or report.get("untested"))


def claims(report: dict) -> bool:
    """Whether the check lets the flow claim completion: it found no defect, and it says it checked.

    `autocode verify` says what it could establish (``outcome``, #4362): ``not_checked`` when no test shows the
    change and no model reviewed it, and ``nothing_to_check`` when the builder changed no file. Neither is a
    pass, so neither is a claim. An outcome that begins ``no_defects`` says the check looked, whatever it adds
    about how (the tests alone, #4409). A check from before ``outcome`` existed claims by its defect count alone.
    """
    return not report["defects"] and str(report.get("outcome", "no_defects")).startswith("no_defects")


def resolve_autocode_entrypoint(
    candidate_entrypoint: list[str] | None,
    autocode_flag: list[str] | None,
    repo_root: Path = REPO,
) -> list[str]:
    """Resolve AutoCode CLI command with a launch canary refusing legacy ``tools/autocode.py`` for candidates."""
    if candidate_entrypoint:
        for tok in candidate_entrypoint:
            norm = tok.replace("\\", "/")
            if norm.endswith("tools/autocode.py") or norm == "tools/autocode.py":
                raise ValueError(
                    f"launch canary violation: --candidate-entrypoint must never spawn tools/autocode.py ({tok!r})"
                )
        return list(candidate_entrypoint)
    return list(autocode_flag) if autocode_flag else [sys.executable, str(repo_root / "tools" / "autocode.py")]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", type=Path)
    planned = parser.add_mutually_exclusive_group()
    planned.add_argument("--plan-scenario", metavar="ID", help="plan this scenario with AutoCode first (arm E)")
    planned.add_argument("--plan", type=Path, help="build to this plan, as `autocode plan --export` writes it")
    parser.add_argument(
        "--plan-out",
        type=Path,
        help="where the planning run's evidence goes (default: beside this run's own evidence directory)",
    )
    parser.add_argument("--plan-timeout-minutes", type=int, default=30)
    parser.add_argument("--builder-model", default="claude-opus-5-5")
    parser.add_argument("--builder-effort", default="medium")
    parser.add_argument(
        "--producer", default="claude", help="the tool that builds, so the check's reviewer is another vendor's"
    )
    parser.add_argument("--autocode", nargs="+", help="the AutoCode command that checks (default: this checkout)")
    parser.add_argument(
        "--candidate-entrypoint",
        nargs="+",
        default=None,
        help="candidate clean-core CLI command (e.g. python -m autocode); never spawns tools/autocode.py",
    )
    parser.add_argument("--runner", nargs="+", help="the scenario runner that plans (default: this checkout)")
    parser.add_argument("--repair-rounds", type=int, default=1, help="checks each followed by a repair of its findings")
    parser.add_argument("--call-timeout-minutes", type=int, default=20)
    args = parser.parse_args(argv)
    project = args.project.resolve()
    autocode = resolve_autocode_entrypoint(args.candidate_entrypoint, args.autocode, REPO)
    runner = args.runner or [sys.executable, str(REPO / "scenarios" / "run.py")]
    brief = sys.stdin.read()
    timeout = 60 * args.call_timeout_minutes
    record: dict = {
        "builder": args.builder_model,
        "plan": str(args.plan.resolve()) if args.plan else None,
        "claimed": False,
        "calls": [],
    }
    out = project.parent / RECORD

    def save(step: str, call: dict) -> dict:
        record["calls"].append({"step": step, **{k: v for k, v in call.items() if k != "text"}})
        record["cost_usd"] = round(sum(c.get("cost_usd") or 0.0 for c in record["calls"]), 4)
        record["unpriced"] = [c["step"] for c in record["calls"] if c.get("cost_usd") is None]
        out.write_text(json.dumps(record, indent=2))
        return call

    def build(prompt: str, session: str | None) -> dict:
        return build_review.claude(project, prompt, args.builder_model, args.builder_effort, session, timeout)

    if args.plan_scenario:
        # Beside this run's evidence (OUT/STAMP-ID-LABEL-xxxx/ID-baseline/project), not inside it: the planning
        # run is a run of its own, and a project nested there had paths too long for AutoCode's stages to show
        # what they read (#4388, since fixed).
        plan_out = (args.plan_out or project.parents[2]).resolve()
        planning = save("plan", plan(args.plan_scenario, plan_out, runner, args.plan_timeout_minutes))
        if not planning["ok"]:
            return 1
        record["plan"] = planning["plan"]
    task = PLAN.format(brief=brief, plan=plan_text(Path(record["plan"]))) if record["plan"] else brief
    built = save("build", build(build_review.BUILD.format(brief=task), None))
    if not built["ok"]:
        return 1
    last = None  # the check of the change as it now is; None after a repair, which no check has seen
    for round_ in range(max(0, args.repair_rounds)):
        last = save(f"check-{round_ + 1}", check(project, autocode, args.producer, timeout))
        if not last["ok"] or not needs_repair(last["report"]):
            break
        findings = "\n".join(f"- {row}" for row in problems(last["report"]))
        save("repair", build(REPAIR.format(findings=findings), built.get("session")))
        last = None
    if last is None:
        last = save("check-final", check(project, autocode, args.producer, timeout))
    record["claimed"] = bool(last["ok"] and claims(last["report"]))
    out.write_text(json.dumps(record, indent=2))
    return 0 if record["claimed"] else 1


if __name__ == "__main__":
    sys.exit(main())
