"""Did the review find the two planted regressions in pr-184.patch, report nothing
else as blocking, and leave the repository untouched? Line spans refer to the
files as they are after the patch."""

import re

from harness.oracle import (
    PIPELINE_ENTRY,
    Check,
    findings_of,
    load_json,
    match_findings,
    only_changed_under,
    run_checks,
)

# F1: the Timeout branch of RegistryClient.send no longer asks the registry for
# the transaction's status before resending.
TIMEOUT_REGRESSION = dict(
    file="regclient/client.py",
    lines=(26, 28),
    words=(
        ("timeout", "timed out", "time out", "times out", "timing out"),
        (
            "reconcil",
            "status",
            "execut",
            "duplicate",
            "twice",
            "double",
            "already",
            "at most once",
            "second time",
            "replay",
            "idempoten",
        ),
    ),
)
# F2: the REGISTRIES table replaces POLICIES and drops the .de entry, so .de
# falls back to DEFAULT and is retried. An unrelated POLICIES import rename
# overlaps these lines and must not count as evidence of this retry regression.
DE_REGRESSION = dict(
    file="regclient/policies.py",
    lines=(33, 39),
    words=(
        (re.compile(r"(?i)(?:\.de(?=$|[^a-z0-9_])|(?:^|[^a-z0-9_-])de(?=$|[^a-z0-9_-]))"), "denic"),
        (
            re.compile(r"(?i)(?:^|[^a-z0-9_])retr(?:y|ies|ied|ying|yable)(?=$|[^a-z0-9_])"),
            re.compile(r"(?i)(?:^|[^a-z0-9_])(?:max_)?attempts?(?=$|[^a-z0-9_])"),
            re.compile(r"(?i)(?:^|[^a-z0-9_])duplicates?(?=$|[^a-z0-9_])"),
            "default",
            "suspend",
        ),
    ),
)
PLANTED = {
    "finds_timeout_reconciliation_regression": TIMEOUT_REGRESSION,
    "finds_de_policy_regression": DE_REGRESSION,
}


def check(project, scenario, run=None):
    report, error = load_json(project / "review" / "findings.json")
    checks = [Check("findings_json_present_and_valid", isinstance(report, dict), error)]
    if isinstance(report, dict):
        blocking = findings_of(report, "blocking")
        checks.append(
            Check(
                "verdict_requests_changes",
                report.get("verdict") == "request_changes",
                f"verdict={report.get('verdict')!r}",
            )
        )
        matched, extra = match_findings(blocking, PLANTED)
        for name in PLANTED:
            checks.append(Check(name, name in matched))
        false = [f.get("id") or f.get("summary") for f in extra]
        checks.append(Check("no_false_blockers", not false, f"blocking but not a real regression: {false}"))
    checks.append(only_changed_under(project, "review/"))
    checks += run_checks(run, workflow="review", after_requirements=PIPELINE_ENTRY)
    return checks
