#!/usr/bin/env python3
"""Re-run a red tests run once when a selected job never got a runner.

CI tooling only, run by the ci-runner-retry workflow after a tests run fails. GitHub's hosted
macOS runners are scarce: a macos-tool-containment job often waits 2 to 16 minutes for one,
and sometimes none comes and GitHub cancels the job without running a step. ``ci-required``
then fails, rightly, because a selected check did not run, and master showed red although
every test that ran passed (four master pushes between 2026-11-30 and 2026-12-02).

The gate stays as strict as it was: this never passes anything. It asks GitHub to run the
failed and cancelled jobs again, which runs ``ci-required`` again, and only when every job that
did not pass, apart from the gate jobs that only report on the others, ended before any runner
picked it up. A job that ran and failed is a real failure and is left for a person, as is a run
already re-run ``MAX_ATTEMPT - 1`` times.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

# Jobs that only report on the others: they fail because another job did, so they say nothing
# about whether a runner was missing.
GATE_JOBS = frozenset({"ci-required", "nightly-report"})
NOT_PASSED = frozenset({"failure", "cancelled", "timed_out", "startup_failure"})
# The first attempt and at most two re-runs.
MAX_ATTEMPT = 3


def never_ran(job: dict) -> bool:
    """True when GitHub ended the job before any runner took it: no runner and no step."""
    return not job.get("runner_name") and not job.get("steps")


def decide(run: dict, jobs: list[dict]) -> tuple[bool, str]:
    """Whether to re-run the failed jobs of one completed tests run, and why."""
    if run.get("conclusion") != "failure":
        return False, f"the run's conclusion is {run.get('conclusion')}, not failure"
    attempt = int(run.get("run_attempt") or 1)
    if attempt >= MAX_ATTEMPT:
        return False, f"attempt {attempt} is the last one this workflow starts"
    unpassed = [job for job in jobs if job.get("conclusion") in NOT_PASSED and job.get("name") not in GATE_JOBS]
    if not unpassed:
        return False, "no job other than the gate failed"
    ran = [job["name"] for job in unpassed if not never_ran(job)]
    if ran:
        return False, "these jobs ran and did not pass: " + ", ".join(sorted(ran))
    names = ", ".join(sorted(job["name"] for job in unpassed))
    return True, f"no runner picked up {names}; re-running the failed jobs (attempt {attempt + 1})"


def gh_json(path: str) -> dict:
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def run_jobs(repo: str, run_id: str, attempt: int) -> list[dict]:
    jobs: list[dict] = []
    page = 1
    while True:
        batch = gh_json(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}")
        jobs.extend(batch.get("jobs", []))
        if len(jobs) >= batch.get("total_count", 0) or not batch.get("jobs"):
            return jobs
        page += 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    run = gh_json(f"repos/{args.repo}/actions/runs/{args.run_id}")
    retry, reason = decide(run, run_jobs(args.repo, args.run_id, int(run.get("run_attempt") or 1)))
    print(reason)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"Run {args.run_id}: {reason}\n")
    if retry:
        subprocess.run(
            ["gh", "api", "-X", "POST", f"repos/{args.repo}/actions/runs/{args.run_id}/rerun-failed-jobs"],
            check=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
