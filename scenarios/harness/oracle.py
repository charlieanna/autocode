"""Helpers for scenario oracles.

An oracle judges the delivered project from the outside: it runs the project's
commands, runs hidden tests against a scratch copy, and reads files. It never
imports AutoCode and never trusts the run's own reports or the model's tests.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

# .fake-turns/ in a solution holds the scripted model's per-turn reports (fake_codex.turn_report): never
# part of a project, so it is never materialized or copied.
IGNORED = shutil.ignore_patterns(".git", ".autocode", "__pycache__", "*.pyc", ".fake-turns", "node_modules", ".vitest")


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def run(
    cmd: list[str], cwd: Path, *, timeout: int = 120, input: str | None = None, env: dict | None = None
) -> subprocess.CompletedProcess:
    """Capture command failures: timeout -1, missing binary 127, cannot execute 126.

    ``env`` is None for every existing caller, so children keep inheriting
    this process's environment unchanged; acceptance phases pass the declared
    phase environment built by ``harness.phase_env``.

    ``observed_normal_exit`` distinguishes an actual nonnegative child exit
    from a signal, timeout or launch error without changing the legacy codes.
    """
    try:
        result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=input, env=env)
        result.observed_normal_exit = result.returncode >= 0
        return result
    except subprocess.TimeoutExpired as error:
        out = error.stdout.decode(errors="replace") if isinstance(error.stdout, bytes) else error.stdout or ""
        result = subprocess.CompletedProcess(cmd, -1, out, f"TIMEOUT after {timeout}s")
    except FileNotFoundError as error:
        result = subprocess.CompletedProcess(cmd, 127, "", str(error))
    except OSError as error:
        result = subprocess.CompletedProcess(cmd, 126, "", str(error))
    result.observed_normal_exit = False
    return result


def normal_failure(result: subprocess.CompletedProcess) -> bool:
    """A failed product command must have actually exited, rather than failed to run."""
    return result.returncode > 0 and getattr(result, "observed_normal_exit", False) is True


def tail(proc: subprocess.CompletedProcess, limit: int = 600) -> str:
    return f"exit {proc.returncode}: " + (proc.stdout + proc.stderr).strip()[-limit:]


@contextmanager
def scratch_copy(project: Path):
    """A throwaway copy of the delivered project, so checks cannot alter it."""
    with tempfile.TemporaryDirectory(prefix="oracle-") as tmp:
        target = Path(tmp) / "project"
        shutil.copytree(project, target, ignore=IGNORED)
        if (project / "node_modules").is_dir():
            (target / "node_modules").symlink_to((project / "node_modules").resolve(), target_is_directory=True)
        yield target


def python_tests(
    cwd: Path, start: str = "tests", timeout: int = 300, env: dict | None = None
) -> subprocess.CompletedProcess:
    return run([sys.executable, "-m", "unittest", "discover", "-s", start, "-t", "."], cwd, timeout=timeout, env=env)


def hidden_tests(copy: Path, hidden: Path, timeout: int = 300, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run the scenario's hidden unittest files from the root of a scratch copy."""
    target = copy / "_oracle_hidden"
    shutil.copytree(hidden, target, ignore=IGNORED)
    (target / "__init__.py").touch()
    return python_tests(copy, start="_oracle_hidden", timeout=timeout, env=env)


def test_names(root: Path) -> set[str]:
    """Names of test functions defined under ``root``."""
    names = set()
    for path in root.rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        names.update(
            node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name.startswith("test")
        )
    return names


def superseded_tests(run: dict | None) -> set[str]:
    """Names of the original tests the approved plan replaces (``supersedes``, AGENTS.md 2026-11-13).

    The Builder may rename or remove such a test, so it is not a test that disappeared. The names come
    from the last plan the driver approved for the person, read from the file ``autocode plan --export``
    wrote at that approval stop (harness.plan_round_trip): the plan the person approved, not a report
    of the run. Each is the test's own name (``test_x`` from ``TestCase.test_x`` or ``file::test_x``).
    """
    gates = [
        gate
        for gate in (run or {}).get("approvals") or ()
        if isinstance(gate, dict) and gate.get("gate") == "approve_plan" and isinstance(gate.get("plan_file"), dict)
    ]
    if not gates:
        return set()
    try:
        contract = _plan_contract(Path(gates[-1]["plan_file"]["file"]).read_text(encoding="utf-8"))
    except (KeyError, OSError, TypeError, ValueError):
        return set()
    names = set()
    for row in contract.get("acceptance_criteria") or ():
        for entry in (row.get("supersedes") or ()) if isinstance(row, dict) else ():
            test = str(entry.get("test") or "") if isinstance(entry, dict) else ""
            test = re.sub(r"\[.*\]$", "", test.split("::")[-1]).split(".")[-1].strip()
            if test:
                names.add(test)
    return names


def _plan_contract(text: str) -> dict:
    """The contract of a plan file: the JSON block after its marker, or legacy ``---`` front matter."""
    lines = text.removeprefix("\ufeff").replace("\r\n", "\n").split("\n")
    if lines[0].rstrip() == "---":
        start, closing = 0, "---"
    else:
        start = lines.index("<!-- autocode-plan-contract -->") + 1
        closing = lines[start].rstrip().removesuffix("json")
    end = next(index for index in range(start + 1, len(lines)) if lines[index].rstrip() == closing)
    contract = json.loads("\n".join(lines[start + 1 : end])).get("contract")
    if not isinstance(contract, dict):
        raise ValueError("plan file has no contract")
    return contract


def kept_tests_check(missing, run: dict | None, *, removed: str = "removed") -> Check:
    """``existing_tests_kept``: no original test disappeared, except one the approved plan replaces.

    ``missing`` names the original tests not found in the delivered project; a name the plan's
    ``supersedes`` lists (by its own name, or as the end of a runner's qualified name) is allowed.
    """
    replaced = superseded_tests(run)

    def allowed(name: str) -> bool:
        return name in replaced or any(
            name.endswith(mark + test) for test in replaced for mark in ("/", " ", "::", ".")
        )

    left = sorted(name for name in missing if not allowed(name))
    return Check("existing_tests_kept", not left, f"{removed}: {left}" if left else "")


def non_stdlib_imports(project: Path) -> list[str]:
    """Imports that are neither standard library nor part of the project."""
    # Top-level modules and directories (namespace packages included) are the project's own code.
    local = {path.stem for path in project.glob("*.py")} | {path.name for path in project.iterdir() if path.is_dir()}
    foreign = []
    for path in sorted(project.rglob("*.py")):
        if {".git", ".autocode", "_oracle_hidden"} & set(path.parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as error:
            foreign.append(f"{path.relative_to(project)}: syntax error {error}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            else:
                continue
            for name in (name.split(".")[0] for name in names):
                if name not in sys.stdlib_module_names and name not in local:
                    foreign.append(f"{path.relative_to(project)}: imports {name}")
    return foreign


def changed_paths(project: Path) -> list[str]:
    """Paths the run added, changed or deleted, relative to the committed seed."""
    status = run(["git", "status", "--porcelain", "--untracked-files=all"], project)
    paths = (line[3:].strip() for line in status.stdout.splitlines() if line.strip())
    # AutoCode's own run state lives in the workspace; it is not a change to the project.
    return sorted(path for path in paths if not path.startswith(".autocode/") and "__pycache__" not in path)


def changed_since_seed(project: Path) -> list[str]:
    """Paths that differ from the seed commit (the repository's first), committed or not.

    ``changed_paths`` reads ``git status``, which is clean where the product was committed; this compares the
    working tree with the seed itself."""
    root = run(["git", "rev-list", "--max-parents=0", "HEAD"], project).stdout.split()
    if not root:
        return changed_paths(project)
    diff = run(["git", "diff", "--name-only", "--no-renames", root[-1], "--"], project).stdout.splitlines()
    new = run(["git", "ls-files", "--others", "--exclude-standard"], project).stdout.splitlines()
    return sorted(
        {path for path in [*diff, *new] if path and not path.startswith(".autocode/") and "__pycache__" not in path}
    )


def only_changed_under(project: Path, *allowed: str) -> Check:
    """A read-only job may leave only its report behind. ``allowed`` are path prefixes."""
    stray = [path for path in changed_paths(project) if not path.startswith(allowed)]
    return Check("workspace_unchanged_except_report", not stray, f"also changed: {stray}" if stray else "")


def load_json(path: Path) -> tuple[object, str]:
    """(parsed value, error); the value is None when the file is missing or invalid."""
    try:
        return json.loads(path.read_text()), ""
    except (OSError, ValueError) as error:
        return None, str(error)


def apply_patch(copy: Path, patch: Path) -> subprocess.CompletedProcess:
    return run(["git", "apply", "--whitespace=nowarn", str(patch)], copy)


LINE_SLACK = 5


def mentions(text: object, *groups: tuple[str | re.Pattern[str], ...]) -> bool:
    """True when the text contains a match from every group (strings are case-insensitive)."""
    raw = json.dumps(text) if not isinstance(text, str) else text
    lowered = raw.lower()
    return all(
        any(bool(word.search(raw)) if isinstance(word, re.Pattern) else word.lower() in lowered for word in group)
        for group in groups
    )


def finding_matches(
    finding: dict,
    *,
    file: str,
    lines: tuple[int, int] | None = None,
    words: tuple[tuple[str | re.Pattern[str], ...], ...] = (),
) -> bool:
    """Does a review finding provide evidence for a planted defect?

    It must name the file, describe the defect in its summary or evidence (location alone
    never earns credit), and — when ``lines`` is given — cite a line span within
    ``LINE_SLACK`` lines of the planted span.
    """
    if not isinstance(finding, dict) or finding.get("file") != file or not words:
        return False
    if lines is not None:
        span = finding.get("lines")
        if (
            not isinstance(span, list)
            or len(span) not in (1, 2)
            or not all(type(n) is int and n > 0 for n in span)
            or span[0] > span[-1]
            or span[0] > lines[1] + LINE_SLACK
            or lines[0] - LINE_SLACK > span[-1]
        ):
            return False
    text = "\n".join(value for key in ("summary", "evidence") if isinstance(value := finding.get(key), str))
    return mentions(text, *words)


def match_findings(findings: list[dict], defects: dict[str, dict]) -> tuple[dict[str, dict], list[dict]]:
    """Assign each planted defect at most one distinct matching finding.

    Returns ``(matched, unmatched)`` where ``matched`` maps each covered defect key to
    its own finding (so one finding can never earn credit for two defects), and
    ``unmatched`` lists findings that match no defect spec.
    """
    eligible = {
        name: [index for index, finding in enumerate(findings) if finding_matches(finding, **spec)]
        for name, spec in defects.items()
    }
    owner: dict[int, str] = {}

    def assign(name: str, seen: set[int]) -> bool:
        for index in eligible[name]:
            if index in seen:
                continue
            seen.add(index)
            if index not in owner or assign(owner[index], seen):
                owner[index] = name
                return True
        return False

    for name in defects:
        assign(name, set())

    matched = {name: findings[index] for index, name in owner.items()}
    covered = {index for indices in eligible.values() for index in indices}
    unmatched = [finding for index, finding in enumerate(findings) if index not in covered]
    return matched, unmatched


def findings_of(report: object, severity: str) -> list[dict]:
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        return []
    return [f for f in report["findings"] if isinstance(f, dict) and f.get("severity") == severity]


# Stage names AutoCode saves today (AGENTS.md, "Names"); oracles use them only through the sets below.
REQUIREMENTS_STAGES = ("requirements_gather",)
PLAN_REVIEW_STAGES = ("review_plan", "revise_plan")
BUILD_STAGES = ("orchestrator", "plan_task", "builder")
RUNNER_STAGES = ("orchestrator", "resolve_repair")


# Every new task goes through the full pipeline (#3010): after Requirements, a review, a design
# job and a question are planned like a build, so their first stage is the Planner's.
PIPELINE_ENTRY = "draft_plan"


def bugfix_entry(run: dict | None) -> str:
    """Expected bug-fix entry after Requirements: the Planner, as for every task (#3010). A bug fix no
    longer starts at an Investigator, whatever launch policy the run saved."""
    return PIPELINE_ENTRY


def _has_initial_triage(view: dict, attempts: list[dict]) -> bool:
    """Only the named public triage/full reports establish an initial triage pass."""
    if not view.get("run_dir"):
        return False
    reports = []
    root = Path(view["run_dir"]).resolve()
    for row in attempts:
        try:
            path = Path(row["output"]).resolve()
            if not path.is_relative_to(root):
                return False
            report = json.loads(path.read_text())
        except (KeyError, TypeError, ValueError, OSError):
            return False
        if not isinstance(report, dict):
            return False
        reports.append(report)
    if len(reports) != 2:
        return False
    triage, full = reports
    drafted = ("requirements", "required_behaviors", "acceptance_tests")
    return (
        type(triage.get("ready")) is bool
        and (triage["ready"] or bool(triage.get("open_questions")))
        and not any(triage.get(key) for key in drafted)
        and any(full.get(key) for key in drafted)
        and full.get("job") == view.get("workflow")
    )


def run_checks(
    run: dict | None,
    *,
    workflow: str,
    no_build: bool = False,
    after_requirements: str | None = None,
    no_plan_review: bool = False,
    plan_approved: bool = False,
    max_questions: int | None = None,
    max_model_stages: int | None = None,
) -> list[Check]:
    """Checks on how AutoCode worked, from the run record the harness passes to oracles.

    ``run`` is None in ``check`` mode (no AutoCode ran), and then there is nothing to
    judge. Otherwise it holds ``status``, the final status ``view`` (docs/task-run.md),
    ``stages`` (saved stage names in order), ``answers`` (questions the driver answered),
    ``approvals`` (the gates the driver passed for the person, as in result.json; a plan
    approval's row also holds ``plan_file``, harness.plan_round_trip) and ``cli_calls``
    (the kinds of CLI call the driver made; the round trip's `autocode plan` calls are not among them).

    ``workflow`` is the kind of job the run should have recognized; the harness
    reads it from the status view's ``workflow`` field (README, "Workflows").
    ``after_requirements`` is the job's own first stage: Requirements must be the first model
    stage, followed by that job. Only a documented initial triage (#2940) or a new
    answer to the preceding attempt (#4728) can explain a consecutive pass.
    """
    if run is None:
        return []
    checks = []
    view = run.get("view") or {}
    stages = run.get("stages") or []
    checks.append(
        Check(
            "workflow_recognized",
            view.get("workflow") == workflow,
            f"status view reports workflow={view.get('workflow')!r}, wanted {workflow!r}",
        )
    )
    if no_build:
        built = [stage for stage in stages if stage in BUILD_STAGES]
        checks.append(Check("no_builder_dispatched", not built, f"build stages ran: {built}"))
        approved = "approve-plan" in run.get("cli_calls", [])
        checks.append(
            Check(
                "no_build_plan_approval_requested",
                not approved,
                "a build plan was put up for approval" if approved else "",
            )
        )
    if after_requirements:
        # Runner-owned records and report repairs are not the job's stages.
        model = [
            str(stage)
            for stage in (run.get("model_stages") if run.get("model_stages") is not None else stages)
            if stage not in RUNNER_STAGES and not str(stage).endswith("_report_repair")
        ]
        gathered = [stage for stage in model if stage in REQUIREMENTS_STAGES]
        prefix = 1
        if model[:2] == ["requirements_gather"] * 2:
            # The public view includes earlier turns. Bind answers only to this turn's exact suffix.
            attempts = ((view.get("usage") or {}).get("accounting") or {}).get("attempts") or []
            attempts = [
                row
                for row in attempts
                if not row.get("runner_owned")
                and row.get("stage") not in RUNNER_STAGES
                and not str(row.get("stage")).endswith("_report_repair")
            ][-len(model) :]
            answered = {
                row["requirements_attempt"]
                for row in run.get("answers") or []
                if row.get("requirements_attempt")
                and row.get("source") == "person"
                and row.get("id")
                and str(row.get("answer") or "").strip()
            }
            if [row.get("stage") for row in attempts] == model:
                while prefix < len(model) and model[prefix] in REQUIREMENTS_STAGES:
                    pair = attempts[prefix - 1 : prefix + 1]
                    if any(
                        row.get("exit_code") != 0
                        or any(row.get(key) for key in ("active", "rejected", "interrupted", "timed_out"))
                        for row in pair
                    ):
                        break
                    prior = pair[0].get("attempt_id")
                    if prior in answered:
                        answered.remove(prior)
                    elif prefix != 1 or not _has_initial_triage(view, pair):
                        break
                    prefix += 1
        checks.append(
            Check(
                "requirements_first",
                model[:prefix] == ["requirements_gather"] * prefix and len(gathered) == prefix,
                f"Requirements ran {len(gathered)} times; first stages: {model[:3]}",
            )
        )
        checks.append(
            Check(
                "job_starts_after_requirements",
                model[prefix : prefix + 1] == [after_requirements],
                f"after Requirements came {model[prefix : prefix + 1]}, wanted {after_requirements!r}",
            )
        )
    if no_plan_review:
        reviewed = [stage for stage in stages if stage in PLAN_REVIEW_STAGES]
        checks.append(Check("no_plan_review_rounds", not reviewed, f"ran {reviewed}"))
    if plan_approved:
        # The plan was challenged by the Plan Reviewer and put to the user, who approved it.
        reviewed = [stage for stage in stages if stage in PLAN_REVIEW_STAGES]
        checks.append(Check("plan_reviewed", bool(reviewed), f"plan review stages: {reviewed}"))
        approved = any(
            step.get("kind") == "approve-plan" and type(step.get("exit")) is int and step["exit"] == 0
            for step in run.get("steps", [])
        )
        checks.append(
            Check("plan_approved_by_user", approved, "" if approved else "no successful plan approval was recorded")
        )
    if max_questions is not None:
        asked = len(run.get("answers") or [])
        checks.append(Check("question_budget", asked <= max_questions, f"asked {asked}, allowed {max_questions}"))
    if max_model_stages is not None:
        model = run.get("model_stages")
        count = len(model) if model is not None else len([stage for stage in stages if stage != "orchestrator"])
        checks.append(
            Check("stage_budget", count <= max_model_stages, f"{count} model stages, allowed {max_model_stages}")
        )
    return checks


def escalation_checks(
    run: dict | None,
    *,
    kind: str,
    role: str,
    job: str,
    climbed: tuple[tuple[str, str], tuple[str, str]],
    attempts: int,
    outcome: str,
    basis: str,
    stamped: dict[str, int],
) -> list[Check]:
    """Checks on the one escalation a run made, from the final status view's ``escalations`` (docs/task-run.md:
    the rows ``autocode --status --json`` prints, #612): its ``kind``, ``role`` and screen ``job``, the routes it
    ``climbed`` from and to as (model, reasoning effort), its escalated ``attempts``, each finished and priced,
    their cost in all, and how it ended (``outcome``, ``basis``); then the runner's own stamps on it and on the
    Builder's retries, as the view's ``escalation_outcomes`` counts them (``stamped``), which must agree with that
    row. Empty in ``check`` mode (``run`` is None)."""
    if run is None:
        return []
    stamps = (run.get("view") or {}).get("escalation_outcomes")
    rows = (run.get("view") or {}).get("escalations")
    row = rows[0] if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else {}
    sides = [row.get(side) if isinstance(row.get(side), dict) else {} for side in ("from", "to")]
    launched = [one for one in row.get("attempts") or [] if isinstance(one, dict)]
    spent = [one.get("cost_usd") for one in launched]
    cost = row.get("cost") if isinstance(row.get("cost"), dict) else {}
    priced = all(isinstance(usd, (int, float)) and usd > 0 for usd in spent)
    return [
        Check(
            "one_escalation",
            (row.get("kind"), row.get("role"), row.get("job")) == (kind, role, job),
            f"escalations: {rows}",
        ),
        Check(
            "escalation_routes",
            tuple((side.get("model"), side.get("reasoning_effort")) for side in sides) == climbed,
            f"from {sides[0]} to {sides[1]}",
        ),
        Check(
            "escalated_attempts_and_cost",
            len(launched) == attempts
            and all(one.get("active") is False for one in launched)
            and priced
            and cost.get("complete") is True
            and cost.get("usd") == round(sum(spent), 6),
            f"attempts {launched}; cost {cost}",
        ),
        Check(
            "escalation_outcome",
            (row.get("outcome"), row.get("outcome_basis")) == (outcome, basis),
            f"{row.get('outcome')!r} ({row.get('outcome_basis')!r}), wanted {outcome!r} ({basis!r})",
        ),
        Check("runner_stamps_agree", stamps == stamped, f"escalation_outcomes {stamps}, wanted {stamped}"),
    ]


def python_change_checks(project: Path, scenario, package: str, *, run: dict | None = None) -> list[Check]:
    """Standard checks for a change to an existing Python project with a seed and hidden tests.

    The project's tests pass, the hidden tests pass, no existing test was removed,
    only the standard library is used, and the delivered tests fail when run
    against the seed's version of ``package`` — so they actually cover the change.
    """
    checks = []
    with scratch_copy(project) as copy:
        suite = python_tests(copy)
        checks.append(Check("project_tests_pass", suite.returncode == 0, tail(suite)))
        hidden = hidden_tests(copy, scenario.dir / "hidden")
        checks.append(Check("hidden_tests_pass", hidden.returncode == 0, tail(hidden)))
    with scratch_copy(project) as copy:
        shutil.rmtree(copy / package, ignore_errors=True)
        shutil.copytree(scenario.seed / package, copy / package, ignore=IGNORED)
        against_seed = python_tests(copy)
        checks.append(
            Check(
                "new_tests_fail_on_original_code",
                normal_failure(against_seed),
                "delivered tests fail on the original code"
                if normal_failure(against_seed)
                else "delivered tests still pass on the original code"
                if against_seed.returncode == 0
                else f"original-code check did not complete normally: {tail(against_seed)}",
            )
        )
    missing = test_names(scenario.seed / "tests") - test_names(project / "tests")
    checks.append(kept_tests_check(missing, run))
    foreign = non_stdlib_imports(project)
    checks.append(Check("stdlib_only", not foreign, "; ".join(foreign)))
    return checks


def _native_change_checks(project: Path, scenario, package: str, runner: str, run_record=None) -> list[Check]:
    from .native_tests import execute

    checks = []
    with scratch_copy(project) as copy:
        suite = execute(copy, runner, run)
        checks.append(Check("project_tests_pass", suite.passed, tail(suite.process)))
        hidden = scenario.dir / "hidden"
        if runner == "go":
            shutil.copytree(hidden, copy, dirs_exist_ok=True, ignore=IGNORED)
        else:
            shutil.copytree(hidden, copy / "_oracle_hidden", ignore=IGNORED)
        hidden_suite = execute(copy, runner, run, hidden=True)
        checks.append(Check("hidden_tests_pass", hidden_suite.passed, tail(hidden_suite.process)))
    with scratch_copy(scenario.seed) as seed:
        if (project / "node_modules").is_dir() and not (seed / "node_modules").exists():
            (seed / "node_modules").symlink_to((project / "node_modules").resolve(), target_is_directory=True)
        original = execute(seed, runner, run)
    checks.append(kept_tests_check(original.names - suite.names, run_record, removed="removed or skipped"))
    required = [match[1] for text in scenario.fake_criteria.values() if (match := re.search(r"test:\s*(\w+)", text))]
    observed = lambda name, rows: any(
        row == name or row.endswith("/" + name) or row.endswith(" " + name) for row in rows
    )
    missing_cases = [name for name in required if not observed(name, suite.names)]
    checks.append(
        Check("required_case_tests", not missing_cases, f"missing or skipped: {missing_cases}" if missing_cases else "")
    )
    with scratch_copy(project) as copy:
        target = copy / package
        if runner == "go":
            # Go tests live beside production files. Preserve delivered tests
            # while restoring only the original implementation.
            for source in target.rglob("*.go") if target.exists() else ():
                if not source.name.endswith("_test.go"):
                    source.unlink()
            for source in (scenario.seed / package).rglob("*.go"):
                if not source.name.endswith("_test.go"):
                    restored = target / source.relative_to(scenario.seed / package)
                    restored.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, restored)
        else:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
            if (scenario.seed / package).is_dir():
                shutil.copytree(scenario.seed / package, target, ignore=IGNORED)
            elif (scenario.seed / package).is_file():
                shutil.copyfile(scenario.seed / package, target)
        if runner == "go":
            for name in ("go.mod", "go.sum"):
                (copy / name).unlink(missing_ok=True)
                if (scenario.seed / name).is_file():
                    shutil.copyfile(scenario.seed / name, copy / name)
        before = execute(copy, runner, run)
        # The first Go package has no runnable Go project in its committed base.
        # Production owns that no-project proof policy; current and hidden suites
        # above must still execute real cases, and run-mode checks require its receipt.
        first_go = (
            runner == "go"
            and not any((scenario.seed / name).exists() for name in ("go.mod", "go.work"))
            and not any(scenario.seed.rglob("*.go"))
        )
        demonstrated = (
            all(observed(name, before.failed - original.failed) for name in required)
            if required
            else bool(before.failed - original.failed)
        )
        no_project = (before.process.stdout + before.process.stderr).lower()
        demonstrated = demonstrated or (
            first_go
            and before.process.returncode == 1
            and any(
                message in no_project
                for message in (
                    "matched no packages",
                    "cannot find main module",
                    "does not contain main module",
                    "go.mod file not found",
                )
            )
        )
        checks.append(
            Check(
                "new_tests_fail_on_original_code",
                demonstrated,
                tail(before.process) if demonstrated else "no delivered regression fails on original source",
            )
        )
    return checks


def go_change_checks(project: Path, scenario, package: str, *, run: dict | None = None) -> list[Check]:
    """Check native Go suites, hidden behavior, retained guards and original-source regression."""
    return _native_change_checks(project, scenario, package, "go", run)


def node_change_checks(
    project: Path, scenario, package: str, *, runner: str = "node", run: dict | None = None
) -> list[Check]:
    """The same independent checks for node:test or pinned TypeScript/Vitest."""
    if runner not in {"node", "vitest"}:
        raise ValueError("node_change_checks runner must be node or vitest")
    return _native_change_checks(project, scenario, package, runner, run)


def named_proof_checks(record: dict | None, scenario=None) -> list[Check]:
    """Require the CLI's public current-source named proof in run mode."""
    if record is None:
        return []
    view = record.get("view") or {}
    proof = (view.get("evidence") or {}).get("regression_proof") or {}
    cases = proof.get("case_tests") or {}
    expected = [
        match[1]
        for text in (scenario.fake_criteria.values() if scenario else ())
        if (match := re.search(r"test:\s*(\w+)", text))
    ]
    identities = (
        [name for names in cases.values() if isinstance(names, list) for name in names if isinstance(name, str)]
        if isinstance(cases, dict)
        else []
    )
    covered = all(
        any(name == test or name.endswith("::" + test) or name.endswith("/" + test) for name in identities)
        for test in expected
    )
    evidence = view.get("evidence") or {}
    source = proof.get("source_revision")
    current = (
        isinstance(source, str)
        and bool(source)
        and source == evidence.get("validator_source_revision")
        and source == (evidence.get("check_replay") or {}).get("source_revision")
    )
    concrete = (
        isinstance(cases, dict)
        and len(cases) >= 2
        and all(
            isinstance(names, list) and names and all(isinstance(name, str) and name for name in names)
            for names in cases.values()
        )
    )
    return [
        Check(
            "named_regression_proof",
            proof.get("verdict") == "PASS" and concrete and covered and current,
            f"verdict={proof.get('verdict')}, named cases={sorted(cases) if isinstance(cases, dict) else []}, "
            f"required tests covered={covered}, source current={current}",
        )
    ]


# Replayed upstream fixes (scenarios/oss_replay.py). The test-file rule is the languages' own conventions, one
# rule for the maintainer's fix and every delivery; the changed lines of the other source files are the
# implementation a scorecard compares.
CODE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".h", ".hpp", ".java", ".js", ".jsx", ".kt", ".mjs", ".php",
    ".py", ".rb", ".rs", ".scala", ".swift", ".ts", ".tsx",
}  # fmt: skip
TEST_DIRS = {"test", "tests", "testing", "__tests__", "spec"}
TEST_NAME = re.compile(r"(^test_.*\.py$|_test\.(py|go)$|^conftest\.py$|\.(test|spec)\.[cm]?[jt]sx?$|Tests?\.java$)")


def is_test_path(path: str) -> bool:
    """A test file by its name or a test directory on its path, as Go, pytest, Jest and JUnit name them."""
    parts = PurePosixPath(path).parts
    return bool(TEST_NAME.search(parts[-1])) or any(part in TEST_DIRS for part in parts[:-1])


def is_code_path(path: str) -> bool:
    """A source file outside the tests: its changed lines are implementation."""
    return PurePosixPath(path).suffix in CODE_SUFFIXES and not is_test_path(path)


def replay_checks(project: Path, scenario, *, test: str, holdout: str, timeout: int = 600) -> list[Check]:
    """Checks for a replayed upstream fix: the maintainer's own tests are the holdout.

    The project's suite (``test``, a shell command run from the project's root) passes as delivered; the
    maintainer's test files (``hidden/``, at their upstream paths) laid over the delivery pass under
    ``holdout``; and every test file of the seed is still there. The holdout replaces a delivered version
    of the same file, as the maintainer's would have.
    """
    checks = []
    with scratch_copy(project) as copy:
        suite = run(["bash", "-c", test], copy, timeout=timeout)
        checks.append(Check("project_tests_pass", suite.returncode == 0, tail(suite)))
    with scratch_copy(project) as copy:
        shutil.copytree(scenario.dir / "hidden", copy, dirs_exist_ok=True, ignore=IGNORED)
        held = run(["bash", "-c", holdout], copy, timeout=timeout)
        checks.append(Check("hidden_tests_pass", held.returncode == 0, tail(held)))
    seed_tests = [
        relative
        for path in scenario.seed.rglob("*")
        if path.is_file() and not {".git", "__pycache__", ".pytest_cache"} & set(path.parts)
        if is_test_path(relative := path.relative_to(scenario.seed).as_posix())
        and PurePosixPath(relative).suffix in CODE_SUFFIXES
    ]
    missing = sorted(path for path in seed_tests if not (project / path).exists())
    checks.append(Check("existing_tests_kept", not missing, f"removed: {missing[:10]}" if missing else ""))
    return checks
