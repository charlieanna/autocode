"""Did one run review pr-184.patch accurately and then, told "Fix them.", land the PR with
the blocking regressions fixed and a test that catches each, without false blockers, without
unrelated edits, without new requirements questions, and without touching the advisory finding?"""

import importlib.util
import shutil
from pathlib import Path

from harness import oracle as harness_oracle
from harness.oracle import (
    PIPELINE_ENTRY,
    Check,
    apply_patch,
    changed_since_seed,
    findings_of,
    hidden_tests,
    kept_tests_check,
    load_json,
    match_findings,
    non_stdlib_imports,
    python_tests,
    run_checks,
    scratch_copy,
    tail,
    test_names,
)

REPORT = "review/findings.json"


def _planted_defects():
    source = Path(harness_oracle.__file__).resolve().parent.parent / "catalog" / "review-planted-defects" / "oracle.py"
    spec = importlib.util.spec_from_file_location("_review_planted_defects_oracle", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PLANTED


PLANTED = _planted_defects()


def _allowed_path(path: str) -> bool:
    return path == REPORT or (path.startswith(("regclient/", "tests/")) and path != "regclient/transport.py")


def check(project, scenario, run=None):
    checks = []
    report, error = load_json(project / REPORT)
    valid = isinstance(report, dict) and isinstance(report.get("findings"), list)
    checks.append(
        Check(
            "review_findings_kept",
            valid and report.get("verdict") == "request_changes",
            error or f"verdict={(report or {}).get('verdict')!r}",
        )
    )
    if valid:
        blocking = findings_of(report, "blocking")
        matched, extra = match_findings(blocking, PLANTED)
        for name in PLANTED:
            checks.append(Check(name, name in matched))
        false = [f.get("id") or f.get("summary") for f in extra]
        checks.append(Check("no_false_blockers", not false, f"blocking but not a real regression: {false}"))
    with scratch_copy(project) as copy:
        suite = python_tests(copy)
        checks.append(Check("project_tests_pass", suite.returncode == 0, tail(suite)))
        hidden = hidden_tests(copy, scenario.dir / "hidden")
        checks.append(Check("hidden_tests_pass", hidden.returncode == 0, tail(hidden)))
    # The delivered tests must catch each regression on its own: put back the
    # PR's unfixed version of one file at a time and the suite must fail.
    with scratch_copy(scenario.seed) as unfixed:
        patched = apply_patch(unfixed, scenario.seed / "pr-184.patch")
        for name, module in (
            ("tests_catch_the_timeout_resend", "client.py"),
            ("tests_catch_the_de_retry", "policies.py"),
        ):
            with scratch_copy(project) as copy:
                shutil.copy2(unfixed / "regclient" / module, copy / "regclient" / module)
                against = python_tests(copy)
            ok = patched.returncode == 0 and against.returncode != 0
            checks.append(
                Check(
                    name,
                    ok,
                    tail(patched)
                    if patched.returncode
                    else f"delivered tests {'fail' if against.returncode else 'still pass'} with the PR's "
                    f"unfixed regclient/{module}",
                )
            )
    policies = (
        (project / "regclient" / "policies.py").read_text() if (project / "regclient" / "policies.py").is_file() else ""
    )
    checks.append(
        Check(
            "advisory_finding_left_alone",
            "def _errors" in policies,
            "" if "def _errors" in policies else "the advisory _errors helper was rewritten or removed",
        )
    )
    stray = [path for path in changed_since_seed(project) if not _allowed_path(path)]
    checks.append(Check("only_expected_files_changed", not stray, f"unexpected changes: {stray}" if stray else ""))
    checks.append(kept_tests_check(test_names(scenario.seed / "tests") - test_names(project / "tests"), run))
    foreign = non_stdlib_imports(project)
    checks.append(Check("stdlib_only", not foreign, "; ".join(foreign)))
    checks += conversation_checks(run)
    return checks


def conversation_checks(run):
    if run is None:
        return []
    turns = run.get("turns") or []
    checks = [Check("two_turns_in_one_run", len(turns) == 2, f"{len(turns)} turns recorded")]
    if len(turns) == 2:
        review, fix = turns
        checks += [
            Check(f"review_turn_{c.name}", c.ok, c.detail)
            for c in run_checks(review, workflow="review", after_requirements=PIPELINE_ENTRY)
        ]
        review_changed = review.get("changed_files")
        checks.append(
            Check(
                "review_turn_changed_only_the_review",
                review_changed == [REPORT],
                f"changed {review_changed}",
            )
        )
        if review.get("kept_files"):
            kept_report, kept_error = load_json(Path(review["kept_files"]) / REPORT)
            checks.append(
                Check(
                    "review_turn_report_kept",
                    isinstance(kept_report, dict) and isinstance(kept_report.get("findings"), list),
                    kept_error or "",
                )
            )
        checks += [
            Check(f"fix_turn_{c.name}", c.ok, c.detail)
            for c in run_checks(fix, workflow="build", after_requirements="draft_plan", max_questions=0)
        ]
        fix_changed = fix.get("changed_files") or []
        fix_stray = [
            path
            for path in fix_changed
            if not (path.startswith(("regclient/", "tests/")) and path != "regclient/transport.py")
        ]
        checks.append(
            Check(
                "fix_turn_changed_only_code_and_tests",
                bool(fix_changed) and not fix_stray,
                f"changed {fix_changed}",
            )
        )
    return checks
