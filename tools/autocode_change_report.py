"""What `autocode verify` and `autocode simplify` say about a check: outcomes, gaps, text lines and next steps.

A pure module over the report dicts of autocode_change_check and autocode_simplify (#4379, #4522): it derives
the test outcome, the review outcome, the gaps (what the check could not show even when it found no defect),
the first and last lines of the text, and the structured ``next`` continuation directive, so the CLI, the
agent step and MCP tell the same story. It imports nothing from AutoCode.

Layer: domain; pure functions over a report.
"""

from __future__ import annotations

SKIPPED_REASON = "Tests only was asked for (--no-review)"
CHANGED_DURING = "The checkout changed while it was checked"
SNAPSHOT_AGAIN = "The checkout could not be snapshotted again after the check"

GAP_NO_TEST = "no test shows what the change does"
GAP_SKIPPED = "no model reviewed the change (tests only was asked for)"
GAP_UNAVAILABLE = "no reviewer could run"
GAP_FAILED = "the review gave no usable answer"
GAP_SAME_VENDOR = "the review was by the same vendor that wrote it"
GAP_UNKNOWN = "the independence of the reviewer is unknown"

DEFECTS, SHOWN, NOT_SHOWN, NOT_RUN, NOT_APPLICABLE = "defects", "shown", "not_shown", "not_run", "not_applicable"
BLOCKING, APPROVED, SKIPPED, UNAVAILABLE, FAILED = "blocking", "approved", "skipped", "unavailable", "failed"
UNVERIFIED = "requirements_unverified"
CHANGED_VERDICT = "The change was not checked: the code tested is not what is in the folder now."
MAX_FIX_ATTEMPTS = 2


def files(changes: dict, untracked) -> list[dict]:
    """``[{path, status, untracked}]`` sorted by path, from {path: status} and the untracked paths."""
    held = set(untracked)
    return [{"path": path, "status": status, "untracked": path in held} for path, status in sorted(changes.items())]


def test_outcome(report: dict) -> str | None:
    """None with nothing to check; defects if any failure; not_applicable for doc-only diffs without proof tests; else not_run, shown or not_shown."""
    if report.get("nothing_to_check"):
        return None
    if any(report.get(key) for key in ("regressions", "failing_changed_tests", "lost_tests", "other_failures")):
        return DEFECTS
    if report.get("doc_only") and not (report.get("proven_by") or report.get("preserved_by")):
        return NOT_APPLICABLE
    if not report.get("test_command"):
        return NOT_RUN
    return SHOWN if (report.get("proven_by") or report.get("preserved_by")) else NOT_SHOWN


def review_outcome(review: dict | None) -> str | None:
    """Keep a completed review with missing requirements distinct from a failed call."""
    if not review:
        return None
    if review.get("requested") is False:
        return SKIPPED
    if not review.get("reviewer"):
        return UNAVAILABLE
    if not review.get("verdict"):
        return FAILED
    if review.get("blocking"):
        return BLOCKING
    return UNVERIFIED if review["verdict"] == UNVERIFIED else APPROVED


def gaps(report: dict) -> list[str]:
    """What the check could not show, in order: the tests, the review, then each unverified item."""
    if report.get("nothing_to_check"):
        return []
    found = (
        []
        if report.get("doc_only") and report.get("test_outcome") == NOT_APPLICABLE
        else ([GAP_NO_TEST] if report.get("test_outcome") in (NOT_SHOWN, NOT_RUN) else [])
    )
    review = report.get("review") or {}
    outcome = report.get("review_outcome")
    if outcome == SKIPPED:
        found.append(GAP_SKIPPED)
    elif outcome == UNAVAILABLE:
        found.append(GAP_UNAVAILABLE)
    elif outcome == FAILED:
        found.append(GAP_FAILED)
    elif outcome in (APPROVED, BLOCKING, UNVERIFIED) and not review.get("independent"):
        found.append(GAP_SAME_VENDOR if review.get("same_vendor") else GAP_UNKNOWN)
    if outcome in (BLOCKING, UNVERIFIED):
        found.extend(review.get("unverified") or [])
    return found + list(report.get("unverified") or [])


def first_line(report: dict) -> str:
    change = report["change"]
    shown = ", ".join(
        f"{row['path']} ({row['status']}{', untracked' if row['untracked'] else ''})" for row in change["files"]
    )
    return f"Checked the working change {change['snapshot'][:12]} against {change['base'][:12]}: {shown}."


def _lowered(reason: str) -> str:
    return reason[:1].lower() + reason[1:]


def review_lines(review: dict | None) -> list[str]:
    """The text about the review: not run, no reviewer, no usable answer, or its verdict and findings."""
    if not review:
        return []
    outcome = review_outcome(review)
    reasons = "; ".join(review.get("unverified") or []) or "no reason given"
    if outcome == SKIPPED:
        return ["Review: not run, tests only was asked for."]
    if outcome == UNAVAILABLE:
        return [f"Review: no reviewer could run: {reasons}"]
    if outcome == FAILED:
        return [f"Review: {review['reviewer']} ({review['model']}) ran but gave no usable answer: {_lowered(reasons)}"]
    on = f" on {', '.join(review['files'])}" if review.get("files") else ""
    lines = [f"Reviewed by {review['reviewer']} ({review['model']}){on}: {review['verdict']}"]
    if review.get("same_vendor"):
        lines.append(
            "No independent reviewer was available; the review is by the same vendor that wrote the change: "
            f"{review['same_vendor']}."
        )
    elif not review.get("independent"):
        lines.append("The independence of the reviewer is unknown: the vendor that wrote the change is not known.")
    for row in review.get("findings") or []:
        where = f"{row['file']}:{row['lines'][0]}" if row["lines"][0] else row["file"]
        lines.append(f"  [{row['severity']}] {where}: {row['summary']}")
    if review.get("summary"):
        lines.append(f"  {review['summary']}")
    return lines


def unchecked(report: dict) -> bool:
    """True when the checkout changed, or could not be read again, while it was checked."""
    return any(item == CHANGED_DURING or item.startswith(SNAPSHOT_AGAIN) for item in report.get("unverified") or [])


def last_line(report: dict) -> str:
    """The verdict: the defects, a changed checkout, what was not checked, the gaps, or a clear result."""
    if report["defects"]:
        return f"{report['defects']} defect(s) found."
    found = report.get("gaps") or []
    if CHANGED_DURING in (report.get("unverified") or []):
        return CHANGED_VERDICT
    if report.get("outcome") == "not_checked":
        return "Not checked: " + "; ".join(found) + "." if found else "Not checked."
    if report.get("review_outcome") == UNVERIFIED:
        return "Requirements unverified. Approval withheld."
    if found:
        return "No defects found, but this does not show the change is right: " + "; ".join(found) + "."
    if report.get("doc_only") and report.get("test_outcome") == NOT_APPLICABLE:
        return "No defects found by the review."
    return "No defects found by the tests or the review."


def reverify_command(
    workspace: str,
    *,
    base: str,
    test_command: str | None,
    producer: str | None,
    files: list[str] | None,
    goal: str | None,
    review: bool,
    plan: str | None = None,
) -> list[str]:
    """Exact CLI argument array that re-runs the same verify check."""
    command = ["autocode", "verify", "--workspace", workspace, "--base", base]
    if test_command:
        command += (
            [f"--test-command={test_command}"] if test_command.startswith("-") else ["--test-command", test_command]
        )
    if producer:
        command += ["--producer", producer]
    if files:
        command += ["--files", *(f"./{path}" if path.startswith("-") else path for path in files)]
    if goal:
        command += [f"--goal={goal}"] if goal.startswith("-") else ["--goal", goal]
    if plan:
        command += ["--plan", plan]
    if not review:
        command.append("--no-review")
    command.append("--json")
    return command


def verify_next(
    report: dict,
    *,
    workspace: str,
    base: str,
    test_command_given: str | None,
    producer: str | None,
    files: list[str] | None,
    goal: str | None,
    review: bool,
    prior_failures: int,
    defect_files: list[str],
    defect_ranges: list[dict],
    plan: str | None = None,
) -> dict:
    """Structured continuation directive for `autocode verify` (#4522)."""
    if report.get("outcome") != DEFECTS:
        return {"action": "none"}
    attempts = min(MAX_FIX_ATTEMPTS, max(0, prior_failures))
    if attempts >= MAX_FIX_ATTEMPTS:
        brief = goal or f"Fix the defects verify found in {', '.join(defect_files or ['the working change'])}"
        start = ["autocode", "agent-step", "--workspace", workspace, "start"]
        start += ["--", brief] if brief.startswith("-") else [brief]
        return {
            "action": "escalate_to_run",
            "attempts": attempts,
            "files": defect_files,
            "ranges": defect_ranges,
            "command": start,
            "guidance": "Failed fix_and_reverify twice; stop editing and tell the person or start a full AutoCode run.",
        }
    return {
        "action": "fix_and_reverify",
        "attempts": attempts,
        "files": defect_files,
        "ranges": defect_ranges,
        "command": reverify_command(
            workspace,
            base=base,
            test_command=test_command_given,
            producer=producer,
            files=files,
            goal=goal,
            review=review,
            plan=plan,
        ),
    }


def simplify_next(report: dict) -> dict:
    """Structured continuation directive for `autocode simplify` (#4522)."""
    if report.get("applied"):
        return {"action": "reload_files", "files": list(report["modified_files"])}
    return {"action": "none"}
