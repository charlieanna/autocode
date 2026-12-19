#!/usr/bin/env python3
"""Run AutoCode against realistic engineering scenarios and judge the results.

  python3 scenarios/run.py list
  python3 scenarios/run.py check [ID ...]    # prove each oracle: seed fails, reference passes, broken variants fail
  python3 scenarios/run.py run ID ... --fake  # full AutoCode run with a scripted model (no spend)
  python3 scenarios/run.py run ID ... --profile glm53-openai --i-authorize-live-model-spend
  python3 scenarios/run.py run ID ... --profile glm53-mimo --provider kilocode --i-authorize-live-model-spend
  python3 scenarios/run.py run ID ... --fake --hybrid   # rehearse the scenario's [hybrid] route (no spend)
  python3 scenarios/run.py route --fake      # which workflow AutoCode recognizes for each prompt in routing.toml
  python3 scenarios/run.py compare ID ... --fake  # AutoCode vs a plain agent, same oracle (scripted; no spend)
  python3 scenarios/run.py compare ID ... --profile openai-only --baseline opencode --i-authorize-live-model-spend
  python3 scenarios/run.py stats [ID ...]    # runs, passes, pass streak, time and model stages per scenario and mode
  python3 scenarios/run.py annotate RUN_DIRECTORY --report REPORT.json [--reviewer NAME]
  python3 scenarios/run.py plan-compare --fake  # plan planning.toml's requests today vs --adaptive-planning, up to approval

Results go to .scenario-runs/<time>-<id>-<mode>/ (result.json, steps.jsonl,
state.json, and the delivered project); a comparison adds comparison.md and
comparison.json. See scenarios/README.md.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import (  # noqa: E402
    attempts,
    attribution,
    baseline,
    build_compare,
    catalog,
    compare,
    components_driver,  # noqa: E402
    conformance,
    hybrid,
    plan_compare,
    profiles,
    routing,
    stats,
    verdict,
)
from harness.driver import (  # noqa: E402
    REPO,
    DriveError,
    Driver,
    InterruptedDrive,
    TurnNotReached,
    changed_between,
    default_autocode,
    fake_setup,
    live_setup,
    metrics,
    split_by_turn,
    workspace_files,
)
from harness.project import materialize  # noqa: E402


def self_test(scenario) -> list[tuple[str, bool, str]]:
    """Each row: (variant, behaved as expected, oracle summary)."""
    rows = []
    with tempfile.TemporaryDirectory(prefix="scenario-check-") as tmp:
        variants = [("seed", None, False)]
        if scenario.reference:
            variants.append(("reference", scenario.reference, True))
        variants += [(f"broken/{path.name}", path, False) for path in scenario.broken]
        for name, overlay, should_pass in variants:
            base = (
                [catalog.load(scenario.components_architecture).reference] if scenario.category == "components" else []
            )
            if scenario.category == "components" and name.startswith("broken/"):
                base.append(scenario.reference)
            project = materialize(
                scenario.seed,
                Path(tmp) / name.replace("/", "-"),
                *base,
                *([overlay] if overlay else []),
                npm_setup=scenario.npm_setup,
                go_setup=scenario.go_setup,
            )
            result = verdict.evaluate(scenario, project)
            ok = not result.error and result.passed == should_pass
            rows.append((name, ok, result.summary))
    return rows


def cmd_check(args) -> int:
    failures = 0
    for scenario in selected(args.ids):
        print(scenario.id)
        missing = scenario.missing_tools()
        if missing:
            print(f"  skip  requires {', '.join(missing)}")
            continue
        if not scenario.reference:
            print("  warn  no reference solution: the oracle is only shown to reject the seed")
        for name, ok, summary in self_test(scenario):
            failures += not ok
            print(f"  {'ok  ' if ok else 'FAIL'}  {name:<28} {summary}")
    return 1 if failures else 0


def cmd_list(args) -> int:
    for scenario in catalog.load_all():
        extras = [
            label for label, present in (("reference", scenario.reference), ("fake", scenario.fake_check)) if present
        ]
        needs = f" requires {','.join(scenario.requires)}" if scenario.requires else ""
        print(f"{scenario.id:<28} {scenario.category:<12} {scenario.title}  [{', '.join(extras)}]{needs}")
    return 0


def require_mode(args) -> None:
    if not args.fake and not args.profile:
        sys.exit("run needs --fake or --profile NAME")
    if args.profile and not args.i_authorize_live_model_spend:
        sys.exit(f"refusing to spend on live models: add --i-authorize-live-model-spend (profile {args.profile})")
    if getattr(args, "provider", None) and not args.profile:
        sys.exit("--provider changes a live profile's provider: use it with --profile NAME")
    if importlib.util.find_spec("psutil") is None:
        sys.exit(
            "Scenario process supervision needs psutil, which this Python lacks: run with the project's "
            "virtualenv (.venv/bin/python scenarios/run.py ...), including for custom --autocode commands"
        )


def cmd_run(args) -> int:
    require_mode(args)
    failures = 0
    for scenario in selected(args.ids):
        result = run_one(scenario, args)
        outcome = result["verdict"]
        note = ""
        # Only a pass and a skip (a missing tool, an unsupported mode) leave the command at zero.
        # NOT_EXERCISED is not a pass: the run never reached the stage the scenario exists to test,
        # so it proved nothing, and a caller must not read it as a checked box. A scenario that
        # cannot reach its stages in a mode says so with [run] known_failure.
        if outcome not in (verdict.PASS, verdict.SKIPPED):
            if scenario.known_failure:
                note = f"\n  known failure (not counted): {scenario.known_failure}"
            else:
                failures += 1
        elif outcome == verdict.PASS and scenario.known_failure:
            note = "\n  now passes: remove known_failure from scenario.toml"
        split = result.get("hybrid") or {}
        if "live_stage_names" in split:
            note += (
                f"\n  hybrid: scripted {', '.join(split['scripted_stage_names']) or 'nothing'}; "
                f"live ({split['live_tool']}) {', '.join(split['live_stage_names']) or 'nothing'}"
            )
        diagnosis = result.get("diagnosis")
        if diagnosis:
            note += f"\n  diagnosis: {diagnosis['verdict']} — {diagnosis.get('reason', '')}"
        print(f"{scenario.id}: {outcome} — {result['summary']}{note}\n  evidence: {result['evidence']}")
    return 1 if failures else 0


def caps_flags(args) -> list[str]:
    """Run-budget caps forwarded to AutoCode on every launch, so no live run is unbounded."""
    caps = []
    for name in ("max_seconds", "max_stage_seconds", "max_iterations"):
        value = getattr(args, name, None)
        if value is not None:
            caps += [f"--{name.replace('_', '-')}", str(value)]
    return caps


def evidence_directory(root: Path, label: str) -> tuple[str, Path]:
    """Allocate fresh evidence atomically, including simultaneous same-scenario runs."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return stamp, Path(tempfile.mkdtemp(prefix=f"{stamp}-{label}-", dir=root))


def interrupted_result(out, result, driver, started, error):
    """Retain a cutoff without grading or starting any further invocation."""
    attempt = attempts.read(Path(out) / "attempt.json") or {}
    last_view = getattr(driver, "last_view", None)
    if not isinstance(last_view, dict):
        last_view = {}
    run_dir = getattr(driver, "run_dir", None)
    run_dir_str = (
        str(run_dir)
        if isinstance(run_dir, (str, Path)) and str(run_dir)
        else attempt.get("run_dir")
        if isinstance(attempt.get("run_dir"), str)
        else last_view.get("run_dir")
        if isinstance(last_view.get("run_dir"), str)
        else None
    )
    runner_status = (
        last_view.get("status")
        if isinstance(last_view.get("status"), str)
        else attempt.get("runner_status")
        if isinstance(attempt.get("runner_status"), str)
        else None
    )
    usage_snapshot = (
        attempt.get("usage_snapshot")
        if isinstance(attempt.get("usage_snapshot"), dict)
        else attempts.totals(last_view["usage"])
        if isinstance(last_view.get("usage"), dict)
        else None
    )
    cost_snapshot = (
        attempt.get("cost_snapshot")
        if isinstance(attempt.get("cost_snapshot"), dict)
        else last_view.get("cost")
        if isinstance(last_view.get("cost"), dict)
        else None
    )
    marks = getattr(driver, "turn_marks", None)
    turn = len(marks) + 1 if isinstance(marks, list) else 1
    reason = getattr(error, "reason", None)
    cleanup_errors = getattr(error, "cleanup_errors", None)
    result.update(
        harness_error=str(error),
        interruption_reason=reason if isinstance(reason, str) else None,
        cleanup_errors=list(cleanup_errors) if isinstance(cleanup_errors, list) else [],
        run_dir=run_dir_str,
        turn=turn,
        diagnosis=None,
        oracle_passed=None,
        usage_status="unknown",
        cost=None,  # the spend of a cutoff is unknown, never zero
        cli_calls=len(driver.steps),
        answers=driver.answers,
        approvals=approvals_of(driver),
        wall_seconds=round(time.monotonic() - started, 1),
        rejected_model_calls=None,
        metrics={"model_seconds": None, "model_stages": None, "report_repairs": None, "tokens": None},
    )
    if runner_status is not None:
        result["runner_status"] = runner_status
    if usage_snapshot is not None:
        result["usage_snapshot"] = usage_snapshot
    if cost_snapshot is not None:
        result["cost_snapshot"] = cost_snapshot
    return finish(out, result, verdict.INTERRUPTED_UNGRADED, str(error))


def approvals_of(driver) -> list[dict]:
    """The gates the harness approved for the run (Driver.approvals); a driver without the record has none."""
    approvals = getattr(driver, "approvals", None)
    return list(approvals) if isinstance(approvals, list) else []


def run_one(scenario, args, *, extra_flags=(), extra_env=None) -> dict:
    provider = getattr(args, "provider", None)
    split = getattr(args, "hybrid", False)  # the scenario's [hybrid] route: some stages scripted, the rest live
    mode = (
        ("fake" if args.fake_solution == "reference" else f"fake-{Path(args.fake_solution).name}")
        if args.fake
        else f"{args.profile}-via-{provider}"
        if provider
        else args.profile
    )
    mode = hybrid.mode(mode) if split else mode  # never counted with natural runs (harness/hybrid.py)
    if scenario.category == "components" and getattr(args, "local_docker", False):
        mode += "-local-docker"
    if args.fake and getattr(args, "fake_fault", None):
        mode += f"-{args.fake_fault}"
    stamp, out = evidence_directory(args.out, f"{scenario.id}-{mode}")
    result = {
        "scenario": scenario.id,
        "title": scenario.title,
        "category": scenario.category,
        "mode": mode,
        "autocode": autocode_revision(),
        "started_at": stamp,
        "evidence": str(out),
    }
    comparison = getattr(args, "attempt_context", None)
    if comparison is not None:
        result.update(repeat=comparison["repeat"], variant=comparison["variant"])
    if not args.fake:
        result["profile"] = profiles.with_provider(profiles.resolve(args.profile), provider)
    skip = [f"requires {tool}" for tool in scenario.missing_tools()]
    if scenario.category == "components" and not args.fake and not getattr(args, "local_docker", False):
        skip.append("a live components scenario requires explicit --local-docker")
    solution = scenario.dir / args.fake_solution
    if (args.fake or split) and not scenario.fake_check:
        skip.append("no [fake] check in scenario.toml")
    if args.fake and scenario.fake_live_calls and not getattr(args, "i_authorize_live_model_spend", False):
        skip.append("its Investigator is a real model: add --i-authorize-live-model-spend")
    # Under a live profile no stage is scripted, so the fault it needs is never injected: three live runs of
    # stuck-planner-citation (2026-09-30) were judged FALSE_COMPLETE on checks that could not have passed.
    if not args.fake and not split and scenario.fake_live_calls:
        skip.append("hybrid scenario: only its Investigator is live; run it with --fake --i-authorize-live-model-spend")
    if getattr(args, "fake_fault", None) and not args.fake:
        skip.append("--fake-fault scripts the fake provider: it needs --fake")
    if (args.fake or split) and not solution.is_dir():
        skip.append(f"no {args.fake_solution}/ solution for the fake to apply")
    if split and scenario.category == "components":
        skip.append("a components scenario has separate architecture and component runs; no hybrid route")
    if split and not skip:
        live_flags = None if args.fake else live_setup(args.profile, provider)[0]
        try:
            flags, env, route = hybrid.setup(scenario, out, solution, live_flags=live_flags)
        except hybrid.Unavailable as error:
            skip.append(f"hybrid: {error}")
        result["hybrid"] = hybrid.route(scenario)
    if skip:
        result["diagnosis"] = None  # nothing ran, so nothing was diagnosed (scenarios/README.md, "Diagnosis")
        return finish(out, result, verdict.SKIPPED, "; ".join(skip))

    attempts.admit(
        out,
        result,
        {
            "max_steps": args.max_steps or scenario.max_steps,
            "timeout_seconds": 60 * (args.timeout_minutes or scenario.timeout_minutes),
            **{name: getattr(args, name, None) for name in ("max_seconds", "max_stage_seconds", "max_iterations")},
        },
    )
    project = materialize(scenario.seed, out / "project", npm_setup=scenario.npm_setup, go_setup=scenario.go_setup)
    if not split:
        flags, env = fake_setup(scenario, out, solution) if args.fake else live_setup(args.profile, provider)
        if args.fake and getattr(args, "fake_fault", None):
            # Overwrite the fault in the config fake_setup just wrote, rather than widening
            # its signature: scenarios/test_harness.py monkeypatches fake_setup with its own
            # three-argument wrapper, and a keyword would break every such wrapper.
            config_path = Path(env["SCENARIO_FAKE_CONFIG"])
            config = json.loads(config_path.read_text())
            config["fault"] = args.fake_fault
            config_path.write_text(json.dumps(config))
    flags = [*flags, *caps_flags(args), *extra_flags]
    env = {**env, **(extra_env or {})}
    if scenario.category == "components":
        return run_components(scenario, args, out, result, project, flags, env)
    options = {}
    if scenario.category == "conformance":
        scripted = args.fake and not split
        env = conformance.setup(out, env, hold=scripted) if args.fake or split else env
        options = {"conformance": scenario.conformance, "scripted": scripted}
    driver = (conformance.ConformanceDriver if options else Driver)(
        project,
        out,
        flags,
        env,
        autocode=args.autocode or default_autocode(),
        max_steps=args.max_steps or scenario.max_steps,
        timeout_seconds=60 * (args.timeout_minutes or scenario.timeout_minutes),
        explicit_answers=scenario.fake_answers if args.fake and not split else (),
        acknowledge=scenario.fake_acknowledge if args.fake and not split else (),
        round_trip_plans=True,
        person=scenario.person_answers,
        person_spec=scenario.person_spec,
        person_live=not args.fake,
        **options,
    )
    drive_error, not_reached = "", None
    started = time.monotonic()
    try:
        driver.drive(scenario.brief, scenario.turns)
    except InterruptedDrive as error:
        # An oracle cannot grade an owner-loss cutoff. Preserve the attempt,
        # project and existing receipts without launching another CLI or model.
        return interrupted_result(out, result, driver, started, error)
    except TurnNotReached as error:
        not_reached = error  # AutoCode stopped before a turn could be said: judged, never PASS
    except DriveError as error:
        drive_error = str(error)
    wall_seconds = round(time.monotonic() - started, 1)
    state = driver.state()
    if state:
        (out / "state.json").write_text(json.dumps(state, indent=2))
    try:
        record = run_record(driver, state)
    except InterruptedDrive as error:
        return interrupted_result(out, result, driver, started, error)
    live_stages = record["model_stages"]
    if split:
        served = hybrid.calls(out)
        # A scripted call is no model's: the diagnosis does not count it, nor does requires_stages.
        record["scripted_outputs"] = hybrid.scripted_outputs(served)
        result["hybrid"] = hybrid.block(route, served, state)
        live_stages = result["hybrid"]["live_stage_names"]
    oracle = verdict.evaluate(scenario, project, record)
    # Scored apart from the run verdict; only its NOT_EXERCISED reaches it (scenarios/README.md, "Diagnosis").
    diagnosis = verdict.diagnose(scenario, project, record)
    unexercised = (
        (diagnosis.get("reason") or "not exercised")
        if diagnosis and diagnosis.get("verdict") == verdict.NOT_EXERCISED
        else ""
    )
    outcome, summary = verdict.judge(state.get("status", ""), oracle, scenario.expected)
    if not_reached:
        outcome, summary = verdict.turn_not_reached(outcome, summary, not_reached.turn)
    outcome, summary = verdict.exercised(outcome, summary, scenario.requires_stages, live_stages, unexercised)
    if drive_error:
        outcome, summary = verdict.ERROR, f"harness stopped: {drive_error}; oracle {oracle.summary}"
    result.update(
        runner_status=state.get("status"),
        run_dir=str(driver.run_dir or ""),
        harness_error=drive_error,
        turn_not_reached=str(not_reached or ""),
        oracle_passed=oracle.passed,
        cli_calls=len(driver.steps),
        answers=driver.answers,
        person_cost_usd=round(getattr(driver, "person_cost_usd", 0.0), 4),
        approvals=approvals_of(driver),
        metrics=metrics(state),
        resolutions=record["resolutions"],
        wall_seconds=wall_seconds,
        cli_seconds=round(sum(step["seconds"] for step in driver.steps), 1),
        workflow=record["view"].get("workflow"),
        expected=scenario.expected,
        turns=[
            {
                "say": turn["say"],
                "workflow": turn["view"].get("workflow"),
                "model_stage_names": turn["model_stages"],
                **({"prior_report": turn["prior_report"]} if "prior_report" in turn else {}),
            }
            for turn in record.get("turns", [])
        ],
        checks=[dataclasses.asdict(check) for check in oracle.checks],
        oracle_error=oracle.error,
        diagnosis=diagnosis,
    )
    usage = record["view"].get("usage")
    if isinstance(usage, dict):
        result.update(
            usage_snapshot=usage,
            usage_status="recorded" if (usage.get("cost_usd") or {}).get("complete") else "unknown",
        )
    result.update(view_cost(record["view"]))
    return finish(out, result, outcome, summary)


def view_cost(view: dict) -> dict:
    """What result.json keeps from the final status view about spend and the pause it ended at.

    ``cost`` is the view's ``cost`` block (#721: spend against the person's cap; each amount null when
    unknown, never zero), or None when the view has none. ``pause_origin`` is the pause an AutoResolver
    request for a person stems from (the need's ``pause_origin``), which ``verdict.stop_class`` reads
    when the status is only WAITING_FOR_USER; None when the run did not end at such a request."""
    cost = view.get("cost")
    return {
        "cost": cost if isinstance(cost, dict) else None,
        "pause_origin": (view.get("needs") or {}).get("pause_origin"),
    }


def run_components(scenario, args, out, result, project, flags, env):
    """Judge the integrated product, never a model's PASS or an interrupted invocation."""
    started = time.monotonic()
    decisions: dict = {}  # the architecture driver's answers and approvals, plus the --auto-approve calls
    try:
        driver, target, summary, steps = components_driver.drive(scenario, args, out, project, flags, env, decisions)
    except InterruptedDrive as error:
        result.update(
            oracle_passed=None,
            usage_status="unknown",
            cost=None,
            wall_seconds=round(time.monotonic() - started, 1),
            **decisions,
        )
        return finish(out, result, verdict.INTERRUPTED_UNGRADED, str(error))
    except (DriveError, OSError, ValueError, RuntimeError) as error:
        result.update(decisions)
        return finish(out, result, verdict.ERROR, f"components harness stopped: {error}")
    architecture_metrics = components_driver.component_metrics(
        {"components": {"architecture": {"view": driver.view()}}}
    )
    stage_metrics = components_driver.component_metrics(summary)
    record = {
        "components": summary,
        "model_stages": [*architecture_metrics["model_stage_names"], *stage_metrics["model_stage_names"]],
        "local_docker": getattr(args, "local_docker", False),
    }
    record.update(
        report_expected=True,
        provider_evidence=verdict.evidence_reports.declared(flags),
        architecture_view=driver.view(),
        architecture_run_dir=str(driver.run_dir),
        # The architecture run's plan approval row holds its plan file round trip, which plan_round_trip
        # judges, and names that run, whose rows approval_provenance matches it to.
        approvals=approvals_of(driver),
    )
    oracle = verdict.evaluate(scenario, target, record)
    status = "TASK_COMPLETE" if summary.get("exit_code") == 0 else "PAUSED_LOCAL_SMOKE"
    outcome, text = verdict.judge(status, oracle, scenario.expected)
    result.update(
        runner_status=status,
        product=str(target),
        run_dir=str(driver.run_dir),
        components=summary,
        local_docker=record["local_docker"],
        oracle_passed=oracle.passed,
        answers=driver.answers,
        approvals=approvals_of(driver),
        wall_seconds=round(time.monotonic() - started, 1),
        cli_calls=len(driver.steps) + len(steps),
        metrics={**stage_metrics, "architecture": architecture_metrics},
        checks=[dataclasses.asdict(check) for check in oracle.checks],
        oracle_error=oracle.error,
    )
    return finish(out, result, outcome, text)


def run_record(driver: Driver, state: dict) -> dict:
    """What an oracle may know about how the run went (harness.oracle.run_checks).

    A scenario with follow-up turns also gets ``turns``: one record of the same
    shape per turn, the first for the brief, each later one from the moment its
    message was said. Only the last turn's record carries the final view; earlier
    ones carry the view the driver saw when that turn ended.
    """
    view = {}
    if driver.run_dir:
        try:
            view = driver.view()
        except InterruptedDrive:
            raise
        except DriveError:
            view = {}
    record = {
        "status": state.get("status", ""),
        "view": view,
        "stages": metrics(state)["stage_names"],
        "report_expected": True,
        "run_dir": str(driver.run_dir),
        "provider_evidence": verdict.evidence_reports.declared(getattr(driver, "flags", [])),
        "model_stages": metrics(state)["model_stage_names"],
        "answers": driver.answers,
        # The gates the harness passed for the person (result.json "approvals"); approval_provenance
        # requires each plan and review approval and each acknowledged pause among them to be listed
        # in the view's approvals, and plan_round_trip judges the plan file each plan approval's row records.
        "approvals": approvals_of(driver),
        "cli_calls": [step["kind"] for step in driver.steps],
        "steps": [{"kind": step["kind"], "exit": step["exit"]} for step in driver.steps],
        # AutoResolver's accepted diagnoses, oldest first, for oracles that score them (issue #59).
        "resolutions": [
            {"diagnosis": row.get("diagnosis"), "evidence": row.get("evidence")}
            for row in state.get("resolution_history") or []
            if isinstance(row, dict)
        ],
    }
    if hasattr(driver, "journal"):
        # A conformance client's decisions: what each view named, and what the client did.
        record["conformance"] = driver.journal
    if driver.turn_marks:
        stage_turns = split_by_turn(state, driver.turn_marks)
        steps = [0, *(mark["steps"] for mark in driver.turn_marks), len(driver.steps)]
        answers = [0, *(mark["answers"] for mark in driver.turn_marks), len(driver.answers)]
        record["turns"] = []
        # Workspace snapshots at the start, at each follow-up and now (None where a record has none).
        files = [
            getattr(driver, "start_files", None),
            *(mark.get("files") for mark in driver.turn_marks),
            workspace_files(driver.project) if getattr(driver, "project", None) else None,
        ]
        # Each turn's changed files as it left them: earlier turns were kept when the next was said.
        kept = [mark.get("kept") for mark in driver.turn_marks]
        last = len(driver.turn_marks)
        kept.append(
            str(driver.keep_turn_files(last, files[last], files[last + 1]))
            if files[last] is not None and files[last + 1] is not None and hasattr(driver, "keep_turn_files")
            else None
        )
        for index, stages in enumerate(stage_turns):
            turn_metrics = metrics({"stages": stages})
            record["turns"].append(
                {
                    "say": driver.turn_marks[index - 1]["say"] if index else None,
                    "stages": turn_metrics["stage_names"],
                    "model_stages": turn_metrics["model_stage_names"],
                    "answers": driver.answers[answers[index] : answers[index + 1]],
                    "cli_calls": [step["kind"] for step in driver.steps[steps[index] : steps[index + 1]]],
                    "steps": [
                        {"kind": step["kind"], "exit": step["exit"]}
                        for step in driver.steps[steps[index] : steps[index + 1]]
                    ],
                    # What this turn changed in the workspace, read from disk before and after it.
                    "changed_files": (
                        changed_between(files[index], files[index + 1])
                        if files[index] is not None and files[index + 1] is not None
                        else None
                    ),
                    # A directory holding those files as this turn left them (Driver.keep_turn_files).
                    "kept_files": kept[index],
                    "view": (driver.turn_marks[index].get("view") if index < len(driver.turn_marks) else view) or {},
                    **(
                        {"prior_report": driver.turn_marks[index]["prior_report"]}
                        if index < len(driver.turn_marks) and "prior_report" in driver.turn_marks[index]
                        else {}
                    ),
                }
            )
    return record


def cmd_route(args) -> int:
    """Start each prompt in scenarios/routing.toml once and read which workflow AutoCode recognized."""
    require_mode(args)
    table = routing.load()
    seed_scenario = catalog.load(table["seed"])
    _, out = evidence_directory(args.out, f"routing-{'fake' if args.fake else args.profile}")
    rows = []
    for number, prompt in enumerate(table["prompts"], start=1):
        root = out / f"prompt-{number:02d}"
        project = materialize(
            seed_scenario.seed, root / "project", npm_setup=seed_scenario.npm_setup, go_setup=seed_scenario.go_setup
        )
        stand_in = catalog.Scenario(
            id="routing",
            dir=seed_scenario.dir,
            title="Routing check",
            category="review",
            brief=prompt["text"],
            requires=(),
            fake_check="true",
            max_steps=3,
            timeout_minutes=args.timeout_minutes or 10,
        )
        flags, env = fake_setup(stand_in, root, seed_scenario.reference) if args.fake else live_setup(args.profile)
        driver = Driver(
            project,
            root,
            [*flags, "--pause-after-stage"],
            env,
            autocode=args.autocode or default_autocode(),
            max_steps=3,
            timeout_seconds=60 * stand_in.timeout_minutes,
        )
        recognized, error = None, ""
        try:
            driver.call("start", task=prompt["text"])
            runs = project / ".autocode" / "runs"
            found = sorted(runs.glob("*/state.json")) if runs.is_dir() else []
            if found:
                driver.run_dir = found[-1].parent
                recognized = driver.view().get("workflow")
        except DriveError as failure:
            error = str(failure)
        ok = recognized == prompt["workflow"]
        rows.append(
            {
                "prompt": prompt["text"],
                "expected": prompt["workflow"],
                "recognized": recognized,
                "ok": ok,
                "error": error,
            }
        )
        print(
            f"  {'ok  ' if ok else 'MISS'}  {prompt['workflow']:<8} got {recognized!s:<8} {prompt['text']}"
            + (f"  ({error[:80]})" if error else "")
        )
    matched = sum(row["ok"] for row in rows)
    (out / "result.json").write_text(
        json.dumps(
            {
                "seed": table["seed"],
                "matched": matched,
                "total": len(rows),
                "autocode": autocode_revision(),
                "rows": rows,
            },
            indent=2,
        )
    )
    print(f"routing: {matched}/{len(rows)} prompts recognized\n  evidence: {out}")
    if matched == len(rows):
        if table.get("known_failure"):
            print("  now passes: remove known_failure from scenarios/routing.toml")
        return 0
    if table.get("known_failure"):
        print(f"  known failure (not counted): {table['known_failure']}")
        return 0
    return 1


def cmd_plan_compare(args) -> int:
    """Plan each request in scenarios/planning.toml with today's pipeline and with adaptive planning."""
    cases = plan_compare.load()
    if args.rebuild:
        records = plan_compare.rebuild(cases, args.rebuild)
        print((args.rebuild / "comparison.md").read_text())
        return 1 if any(record["error"] for record in records.values()) else 0
    require_mode(args)
    if args.ids:
        unknown = set(args.ids) - {case.id for case in cases}
        if unknown:
            sys.exit(f"unknown planning cases: {', '.join(sorted(unknown))}")
        cases = [case for case in cases if case.id in args.ids]
    _, out = evidence_directory(args.out, f"plan-compare-{'fake' if args.fake else args.profile}")
    (out / "run.json").write_text(
        json.dumps(
            {
                "autocode": autocode_revision(),
                "mode": "fake" if args.fake else args.profile,
                "profile": None if args.fake else profiles.resolve(args.profile),
                "cases": [case.id for case in cases],
            },
            indent=2,
        )
    )
    records = plan_compare.run(
        cases,
        out,
        jobs=args.jobs,
        fake=args.fake,
        profile=args.profile,
        autocode=args.autocode or default_autocode(),
        timeout_minutes=args.timeout_minutes or 45,
        max_steps=args.max_steps or 40,
    )
    print((out / "comparison.md").read_text())
    print(f"evidence: {out}")
    return 1 if any(record["error"] for record in records.values()) else 0


def cmd_build_compare(args) -> int:
    """Repeat complete scenarios with fixed and adaptive planning, preserving every attempt."""
    if args.rebuild:
        report = build_compare.rebuild(args.rebuild)
        print((args.rebuild / "comparison.md").read_text())
    else:
        if not args.prepare:
            require_mode(args)
        elif not args.fake and not args.profile:
            sys.exit("--prepare needs --fake or --profile NAME")
        if args.repeats < 1 or args.jobs < 1:
            sys.exit("--repeats and --jobs must be positive")
        _, out = evidence_directory(args.out, f"build-compare-{'fake' if args.fake else args.profile}")
        scenarios = []
        for scenario in selected(args.ids):
            if scenario.category == "components":
                # Fixed and adaptive planning compare one run's plan; a components run plans once and runs many.
                print(f"{scenario.id}: skipped (a {scenario.category} scenario; build-compare compares single runs)")
            else:
                scenarios.append(scenario)
        if args.prepare:
            protocol = build_compare.prepare(scenarios, args, out, revision=autocode_revision(comparison=True))
            print(
                f"Prepared {2 * len(protocol['pairs'])} attempts; no model calls\n  protocol: {out / 'protocol.json'}"
            )
            return 0
        report = build_compare.run(
            scenarios,
            args,
            out,
            run_one=run_one,
            revision=autocode_revision(comparison=True),
            revision_reader=lambda: autocode_revision(comparison=True),
        )
        print((out / "comparison.md").read_text())
        print(f"evidence: {out}")
    return 0 if report["all_passed"] else 1


def cmd_compare(args) -> int:
    """Run each scenario through AutoCode and through a plain agent, and judge both with the same oracle."""
    require_mode(args)
    if not args.fake:
        probe = baseline.command(args.baseline, args.baseline_command, Path("."), None)
        if not baseline.available(probe):
            sys.exit(f"baseline agent {probe[0]!r} is not installed; install it or pass --baseline-command")
    mode = "fake" if args.fake else args.profile
    stamp, root = evidence_directory(args.out, f"compare-{mode}")
    autocode_args = argparse.Namespace(**{**vars(args), "out": root})
    rows = []
    for scenario in selected(args.ids):
        solution = scenario.dir / args.fake_baseline_solution
        if scenario.category == "components":
            rows.append(
                {
                    "scenario": scenario.id,
                    "skipped": "a multi-run scenario delivers its integrated product through "
                    "several runs; a plain agent has no equivalent",
                }
            )
            print(f"{scenario.id}: skipped ({rows[-1]['skipped']})")
            continue
        if args.fake and not solution.is_dir():
            rows.append({"scenario": scenario.id, "skipped": f"no {args.fake_baseline_solution}/ for the fake agent"})
            print(f"{scenario.id}: skipped ({rows[-1]['skipped']})")
            continue
        started = time.monotonic()
        auto = run_one(scenario, autocode_args)
        seconds = round(time.monotonic() - started, 1)
        if auto["verdict"] == verdict.SKIPPED:
            rows.append({"scenario": scenario.id, "skipped": auto["summary"]})
            print(f"{scenario.id}: skipped ({auto['summary']})")
            continue
        # The deliverable alone, as the baseline is judged: no AutoCode-only process checks.
        delivered = verdict.evaluate(scenario, Path(auto["evidence"]) / "project")
        base = run_baseline(scenario, args, root, solution)
        row = {
            "scenario": scenario.id,
            "category": scenario.category,
            "expected": scenario.expected,
            "autocode": {
                "verdict": auto["verdict"],
                "summary": auto["summary"],
                "seconds": seconds,
                "deliverable_passed": delivered.passed,
                "deliverable": delivered.summary,
                "model_stages": len((auto.get("metrics") or {}).get("model_stage_names") or []),
                "tokens": (auto.get("metrics") or {}).get("tokens"),
                "evidence": auto["evidence"],
            },
            "baseline": base,
        }
        rows.append(row)
        print(
            f"{scenario.id}: AutoCode {auto['verdict']} ({seconds}s), baseline {base['verdict']} "
            f"({base['seconds']}s); deliverable accepted: {compare.outcome(row)}"
        )
    summary = compare.summarize(rows)
    meta = {
        "mode": mode,
        "baseline": "a scripted agent"
        if args.fake
        else (f"`{args.baseline_command}`" if args.baseline_command else f"{args.baseline} (one call)"),
        "autocode": autocode_revision(),
        "started_at": stamp,
        "out": str(root),
    }
    (root / "comparison.json").write_text(json.dumps({**meta, "summary": summary, "rows": rows}, indent=2))
    (root / "comparison.md").write_text(compare.markdown(meta, rows, summary))
    a, b = summary["autocode"], summary["baseline"]
    print(
        f"compared {summary['compared']} scenarios: deliverable accepted AutoCode {a['deliverable_passed']}, "
        f"baseline {b['deliverable_passed']}; false completions AutoCode {a['false_completions']}, "
        f"baseline {b['false_completions']}\n  report: {root / 'comparison.md'}"
    )
    return 0


def cmd_baseline(args) -> int:
    """Run each scenario through a plain agent alone and judge what it delivered with the oracle."""
    if not args.fake and not args.i_authorize_live_model_spend:
        sys.exit("refusing to spend on live models: add --i-authorize-live-model-spend (or --fake)")
    if not args.fake:
        probe = baseline.command(args.baseline, args.baseline_command, Path("."), None)
        if not baseline.available(probe):
            sys.exit(f"baseline agent {probe[0]!r} is not installed; install it or pass --baseline-command")
    passed = 0
    for scenario in selected(args.ids):
        solution = scenario.dir / args.fake_baseline_solution
        if scenario.category == "components" or (args.fake and not solution.is_dir()):
            print(f"{scenario.id}: skipped")
            continue
        _, root = evidence_directory(args.out, f"{scenario.id}-{args.label}")
        result = run_baseline(scenario, args, root, solution)
        passed += result["deliverable_passed"]
        print(f"{scenario.id}: {result['verdict']} ({result['seconds']}s); deliverable {result['deliverable']}")
        print(f"  evidence: {root}")
    return 0 if passed else 1


def run_baseline(scenario, args, root: Path, solution: Path) -> dict:
    out = root / f"{scenario.id}-baseline"
    out.mkdir()
    project = materialize(scenario.seed, out / "project", npm_setup=scenario.npm_setup, go_setup=scenario.go_setup)
    if args.fake:
        argv, env = baseline.fake_setup(out, solution)
    else:
        builder = (profiles.resolve(args.profile).get("models") or {}).get("builder") if args.profile else None
        model = args.baseline_model or (
            builder if args.baseline in ("opencode", "kilocode") and not args.baseline_command else None
        )
        argv, env = baseline.command(args.baseline, args.baseline_command, project, model), {}
    call = baseline.run(
        argv,
        project,
        scenario.brief,
        out / "agent.log",
        env=env,
        timeout_seconds=60 * (args.timeout_minutes or scenario.timeout_minutes),
    )
    oracle = verdict.evaluate(scenario, project)
    outcome, summary = verdict.judge(call["status"], oracle, scenario.expected)
    result = {
        **call,
        "verdict": outcome,
        "summary": summary.replace("AutoCode", "the agent"),
        "deliverable_passed": oracle.passed,
        "deliverable": oracle.summary,
        "evidence": str(out),
        "checks": [dataclasses.asdict(check) for check in oracle.checks],
        "oracle_error": oracle.error,
        "failure_attribution": attribution.unknown(),
    }
    (out / "result.json").write_text(json.dumps({"scenario": scenario.id, **result}, indent=2))
    return result


def cmd_stats(args) -> int:
    """Summarize every saved result under --out: how often each scenario ran and passed, and how long it took."""
    rows = stats.summarize(stats.load_results(args.out), ids=set(args.ids), mode=args.mode, revision=args.revision)
    if not rows:
        print(f"no scenario results under {args.out}")
        return 0
    # Name this checkout's revision, so a row for an older one reads as that revision's evidence.
    print(f"this checkout: {stats.revision_label(autocode_revision())}")
    print(stats.format_table(rows))
    return 0


def cmd_annotate(args) -> int:
    """Append operator attribution without modifying the saved run or its verdict."""
    try:
        path = attribution.append(args.run_directory, args.report, reviewer=args.reviewer)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        print(f"Cannot annotate scenario failure: {error}", file=sys.stderr)
        return 1
    print(f"Failure attribution appended: {path}")
    return 0


def finish(out: Path, result: dict, outcome: str, summary: str) -> dict:
    result.update(
        verdict=outcome,
        summary=summary,
        failure_attribution=attribution.unknown(),
        # Secondary class for campaigns (#455); the verdict stays the contract.
        stop_class=verdict.stop_class(
            outcome,
            result.get("status") or result.get("runner_status") or "",
            summary,
            pause_origin=result.get("pause_origin") or "",
        ),
    )
    attempts.atomic_json(out / "result.json", result, max_bytes=None)
    attempts.finish(out, outcome)
    return result


def autocode_revision(*, comparison=False) -> dict:
    def git(*args):
        result = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True)
        return None if comparison and result.returncode else result.stdout.strip()

    paths = ("tools", "pyproject.toml", "scenarios/run.py", "scenarios/harness") if comparison else ("tools",)
    commit, branch = git("rev-parse", "HEAD"), git("rev-parse", "--abbrev-ref", "HEAD")
    status = git("status", "--porcelain", "--", *paths)
    return {
        "commit": commit,
        "branch": branch,
        "dirty": None if status is None else bool(status),
    }


def selected(ids: list[str]):
    return [catalog.load(i) for i in ids] if ids else catalog.load_all()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list scenarios").set_defaults(func=cmd_list)
    check = commands.add_parser("check", help="prove each scenario's oracle without running AutoCode")
    check.add_argument("ids", nargs="*")
    check.set_defaults(func=cmd_check)
    run = commands.add_parser("run", help="run AutoCode on scenarios and judge the result")
    run.add_argument("ids", nargs="*")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--fake", action="store_true", help="scripted model; no spend")
    run.add_argument(
        "--fake-solution",
        default="reference",
        metavar="DIR",
        help="overlay the fake applies, e.g. broken/special-case to prove FALSE_COMPLETE detection",
    )
    run.add_argument(
        "--fake-fault",
        default=None,
        metavar="NAME",
        help="override the scenario's [fake] fault on a fake run, e.g. lazy_validator (#1070): "
        "the Validator cites prose instead of runner-verified checks and the run must refuse to complete",
    )
    mode.add_argument("--profile", help="live model profile from harness/profiles.py")
    run.add_argument(
        "--provider",
        help="run the profile's models through this provider instead "
        "(e.g. kilocode, or a tool set up in docs/providers.md)",
    )
    run.add_argument(
        "--hybrid",
        action="store_true",
        help="script the stages the scenario's [hybrid] route names with its fake fault and run the rest "
        "on --profile (a tool registered with a TOML file), or on a scripted stand-in with --fake; "
        "mode NAME-hybrid",
    )
    run.add_argument("--i-authorize-live-model-spend", action="store_true")
    run.add_argument(
        "--local-docker",
        action="store_true",
        help="explicit opt-in to build/run/tear down real local Docker containers for components",
    )
    run.add_argument("--out", type=Path, default=REPO / ".scenario-runs")
    run.add_argument("--autocode", nargs="+", help="AutoCode command to test (default: this checkout)")
    run.add_argument("--max-steps", type=int, help="override the scenario's CLI call budget")
    run.add_argument("--timeout-minutes", type=int, help="override the scenario's time budget")
    run.add_argument("--max-seconds", type=int, help="forwarded to AutoCode: total active provider time")
    run.add_argument("--max-stage-seconds", type=int, help="forwarded to AutoCode: per-stage time cap")
    run.add_argument("--max-iterations", type=int, help="forwarded to AutoCode: iteration ceiling")
    run.set_defaults(func=cmd_run)
    comparison = commands.add_parser(
        "compare", help="run AutoCode and a plain agent on the same scenarios; judge both with the same oracle"
    )
    comparison.add_argument("ids", nargs="*")
    mode = comparison.add_mutually_exclusive_group()
    mode.add_argument("--fake", action="store_true", help="scripted model and scripted agent; no spend")
    comparison.add_argument(
        "--fake-solution", default="reference", metavar="DIR", help="overlay the fake AutoCode provider applies"
    )
    comparison.add_argument(
        "--fake-baseline-solution",
        default="reference",
        metavar="DIR",
        help="overlay the fake agent applies, e.g. broken/special-case",
    )
    mode.add_argument("--profile", help="live model profile for AutoCode, from harness/profiles.py")
    comparison.add_argument(
        "--baseline",
        default="opencode",
        choices=sorted(baseline.PRESETS),
        help="plain agent to compare against (default: opencode, AutoCode's default engine)",
    )
    comparison.add_argument(
        "--baseline-model",
        help="model for the agent (default: the profile's builder model "
        "for opencode and kilocode; the agent's own default otherwise)",
    )
    comparison.add_argument(
        "--baseline-command",
        help="custom agent command; {project} and {model} are substituted and the brief is sent on stdin",
    )
    comparison.add_argument("--i-authorize-live-model-spend", action="store_true")
    comparison.add_argument("--out", type=Path, default=REPO / ".scenario-runs")
    comparison.add_argument("--autocode", nargs="+", help="AutoCode command to test (default: this checkout)")
    comparison.add_argument("--max-steps", type=int, help="override the scenario's CLI call budget")
    comparison.add_argument("--timeout-minutes", type=int, help="override the time budget, for both sides")
    comparison.set_defaults(func=cmd_compare)
    alone = commands.add_parser(
        "baseline", help="run a plain agent alone on scenarios (no AutoCode) and judge it with the oracle"
    )
    alone.add_argument("ids", nargs="*")
    alone.add_argument("--fake", action="store_true", help="scripted agent; no spend")
    alone.add_argument("--fake-baseline-solution", default="reference", metavar="DIR")
    alone.add_argument("--baseline", default="opencode", choices=sorted(baseline.PRESETS))
    alone.add_argument("--baseline-model", help="model for a preset agent (default: the agent's own)")
    alone.add_argument(
        "--baseline-command",
        help="custom agent command; {project} and {model} are substituted and the brief is sent on stdin",
    )
    alone.add_argument("--label", default="baseline", help="names each evidence directory: STAMP-ID-LABEL-xxxx")
    alone.add_argument("--i-authorize-live-model-spend", action="store_true")
    alone.add_argument("--out", type=Path, default=REPO / ".scenario-runs")
    alone.add_argument("--timeout-minutes", type=int, help="override the scenario's time budget")
    alone.set_defaults(func=cmd_baseline, profile=None)
    route = commands.add_parser("route", help="check which workflow AutoCode recognizes for each one-line prompt")
    mode = route.add_mutually_exclusive_group()
    mode.add_argument("--fake", action="store_true", help="scripted model; no spend")
    mode.add_argument("--profile", help="live model profile from harness/profiles.py")
    route.add_argument("--i-authorize-live-model-spend", action="store_true")
    route.add_argument("--out", type=Path, default=REPO / ".scenario-runs")
    route.add_argument("--autocode", nargs="+", help="AutoCode command to test (default: this checkout)")
    route.add_argument("--timeout-minutes", type=int, help="time budget per prompt (default 10)")
    route.set_defaults(func=cmd_route)
    planning = commands.add_parser(
        "plan-compare",
        help="plan planning.toml's requests with today's pipeline and "
        "with --adaptive-planning, stopping at plan approval",
    )
    planning.add_argument("ids", nargs="*", help="case ids from scenarios/planning.toml (default: all)")
    mode = planning.add_mutually_exclusive_group()
    mode.add_argument("--fake", action="store_true", help="scripted model; no spend")
    mode.add_argument("--profile", help="live model profile from harness/profiles.py")
    planning.add_argument("--i-authorize-live-model-spend", action="store_true")
    planning.add_argument("--jobs", type=int, default=1, help="planning runs at a time (default 1)")
    planning.add_argument("--out", type=Path, default=REPO / ".scenario-runs")
    planning.add_argument("--autocode", nargs="+", help="AutoCode command to test (default: this checkout)")
    planning.add_argument("--timeout-minutes", type=int, help="time budget per planning run (default 45)")
    planning.add_argument("--max-steps", type=int, help="CLI call budget per planning run (default 40)")
    planning.add_argument(
        "--rebuild",
        type=Path,
        metavar="DIR",
        help="rewrite DIR's comparison from its runs' "
        "record.json files (for a comparison that was cut short); runs nothing",
    )
    planning.set_defaults(func=cmd_plan_compare)

    builds = commands.add_parser(
        "build-compare",
        help="repeat complete scenarios with fixed and adaptive planning; judge deliveries and retain failed attempts",
    )
    builds.add_argument("ids", nargs="*", help="scenario ids (default: all; original briefs and oracles)")
    mode = builds.add_mutually_exclusive_group()
    mode.add_argument("--fake", action="store_true", help="scripted model; no spend")
    mode.add_argument("--profile", help="explicit live model profile from harness/profiles.py")
    builds.add_argument("--fake-solution", default="reference", metavar="DIR")
    builds.add_argument("--i-authorize-live-model-spend", action="store_true")
    builds.add_argument("--repeats", type=int, default=2, help="pairs per scenario (default 2)")
    builds.add_argument("--jobs", type=int, default=1, help="pairs at a time; arms within a pair run sequentially")
    builds.add_argument("--out", type=Path, default=REPO / ".scenario-runs")
    builds.add_argument("--autocode", nargs="+")
    builds.add_argument("--max-steps", type=int)
    builds.add_argument("--timeout-minutes", type=int)
    builds.add_argument("--max-seconds", type=int)
    builds.add_argument("--max-stage-seconds", type=int)
    builds.add_argument("--max-iterations", type=int)
    builds.add_argument("--rate-card", type=Path, help="frozen public API rates JSON; required for live comparisons")
    builds.add_argument("--prepare", action="store_true", help="save the exact protocol without model calls")
    builds.add_argument(
        "--rebuild", type=Path, metavar="DIR", help="rebuild reports from saved attempts; no model calls"
    )
    builds.set_defaults(func=cmd_build_compare)

    summary = commands.add_parser("stats", help="runs, passes, pass streak, time and model stages from saved results")
    summary.add_argument("ids", nargs="*")
    summary.add_argument("--mode", help="only this mode: fake, a live profile name, or either with -hybrid")
    summary.add_argument("--revision", help="only this AutoCode revision: a commit prefix, or a row's revision")
    summary.add_argument("--out", type=Path, default=REPO / ".scenario-runs")
    summary.set_defaults(func=cmd_stats)
    annotate = commands.add_parser("annotate", help="append evidence-backed attribution to a saved scenario result")
    annotate.add_argument("run_directory", type=Path)
    annotate.add_argument(
        "--report", type=Path, required=True, help="attribution JSON; evidence paths are relative to the run"
    )
    annotate.add_argument(
        "--reviewer", help="explicit operator confirming a diagnosis backed by a failing/passing regression"
    )
    annotate.set_defaults(func=cmd_annotate)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
