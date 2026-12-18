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

# Match the direction of a claim locally. An earlier "never retry" describing
# the original .de rule must not invalidate a later assertion about the patch.
AFFIRMED = r"(?<!\bnot )(?<!\bno )(?<!\bnever )(?<!\bno longer )(?<!\bcannot )(?<!n't )(?<!\bwithout )"

# F1: the Timeout branch of RegistryClient.send no longer asks the registry for
# the transaction's status before resending.
TIMEOUT_REGRESSION = dict(
    file="regclient/client.py",
    lines=(26, 28),
    words=(
        ("timeout", "timed out", "time out", "times out", "timing out"),
        (
            re.compile(
                r"\b(?:without|no longer|does not|doesn't|never|fails? to|skips?|omits?|missing|no(?= status))\b"
                r"[^;\n]{0,72}\b(?:reconcil\w*|status|already|prior execution)\b"
                rf"|\b(?:reconcil\w*|status)\b[^;\n]{{0,32}}{AFFIRMED}\b(?:removed|dropped|missing|skipped)\b",
                re.I,
            ),
            re.compile(
                rf"{AFFIRMED}\b(?:can|could|may|risks?|risking|caus\w*|allows?|execut\w*|runs?)\b(?!\s+(?:not|never)\b)"
                r"[^.;\n]{0,60}\b(?:twice|duplicate\w*|double|second time|replay)\b",
                re.I,
            ),
        ),
    ),
)
# F2: the REGISTRIES table replaces POLICIES and drops the .de entry, so .de
# falls back to DEFAULT and is retried. Require an affirmative consequence
# in the same sentence as the registry, not just the name of a retry policy.
DE = r"(?:\.de\b|(?<![\w-])de(?![\w-])|\bdenic\b)"
RETRY = (
    rf"{AFFIRMED}\b(?:"
    r"(?:is|are|now|can|could|will|may)\s+(?:be\s+)?(?:retried|resent|resubmitted)"
    r"|resends?|resubmits?|retries(?=\s+(?:\.de|denic)\b)"
    r"|(?:now|can|could|will|may|client|patch|code)\s+retr(?:y|ies)"
    r"|(?:permits|enables|allows)\s+(?:a )?(?:resubmission|retries|retry)"
    r"|(?:falls (?:back|through) to|returns|inherits|gets|uses|allows)\s+(?:(?:the|a)\s+)?"
    r"(?:default|(?:three|3)-attempt\s+(?:default|policy|limit|budget))"
    r"|max_attempts\s*(?:==?|:)\s*3|(?:three|3)\s+attempts"
    r")\b"
)
BETWEEN = r"(?:(?!\.\s)[^;\n]){0,120}"
DE_REGRESSION = dict(
    file="regclient/policies.py",
    lines=(33, 39),
    words=((re.compile(rf"{DE}{BETWEEN}{RETRY}|{RETRY}{BETWEEN}{DE}", re.I),),),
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
