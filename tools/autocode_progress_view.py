"""How far a run has got, counted only from saved records: `view.progress`.

One line a person can read ("Builder working · 2 of 5 tasks done · 3 of 6
requirements checked · 1 open problem · nothing needed from you") and the
counts behind it, so a caller never has to assemble them from state keys.

Rules (#29): every number comes from a saved record (the plan's milestones,
the accepted milestone checkpoints, the Tester's criterion results, the
person's review receipts, the findings); no percentages; nothing is estimated
from elapsed time; a requirement nobody has checked is never shown as checked,
and one checked before the latest build says so.

Pure: the caller passes what needs controller services (the accepted milestone
IDs, the criteria with a valid review receipt, the stage's screen name, the
view's `needs`, and whether the recorded workers are gone). The lower attempt
ledger distinguishes an open record from a settled one; it grants no liveness or result authority.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_acceptance_retry_next as retry_next
    from . import autocode_attempt_ledger as attempt_ledger
    from . import autocode_completion_continuity as completion_continuity
    from . import autocode_failures as failure_ledger
    from . import autocode_person_text as person_text
    from . import autocode_plan_only as plan_only
    from . import autocode_recovery_history as recovery_history
    from . import autocode_run_status as run_status
    from . import autocode_stage_activity as stage_activity
except ImportError:
    import autocode_acceptance_retry_next as retry_next
    import autocode_attempt_ledger as attempt_ledger
    import autocode_completion_continuity as completion_continuity
    import autocode_failures as failure_ledger
    import autocode_person_text as person_text
    import autocode_plan_only as plan_only
    import autocode_recovery_history as recovery_history
    import autocode_run_status as run_status
    import autocode_stage_activity as stage_activity

COMPLETE = ("TASK_COMPLETE", "COMPLETE")
# What each `needs.kind` asks of a person, and the headline while it waits.
WAITING = {
    "answer": "Waiting for you",
    "review": "Waiting for you",
    "approve_plan": "Waiting for you",
    "planning_budget": "Waiting for you",
    "resume": "Paused",
    "retry_job": "Paused",
    "dependency": "Waiting for another run",
}
# The stop of a design check that found conflicts (autocode_design_check_job.STOP_STATUS).
DESIGN_CONFLICT = "PAUSED_DESIGN_CONFLICT"
# A validation archived with this reason was never applied to the run (autopilot.apply_review_result).
NOT_APPLIED = "Stored during an open correction; not applied to the current candidate"
# The headline that claims the run stopped with nothing saved. One reading of it can be a clean
# finish caught between the worker exiting and its report landing, so a chat log waits for a second
# reading that says the same before writing it as history (#2608).
STOP_CLAIM = "stopped without saving a report"
# The headline of a run AutoCode ended itself with a recorded outcome (autocode_stop.end, #2485). No stage
# runs again, so naming the next one ("Next: Builder") read as work still to come.
ENDED = "Stopped: AutoCode could not finish this task"
# The stage in which the Tester writes the approved tests before the Builder starts
# (autocode_acceptance_tests_job.STAGE, named in recovery_history to avoid importing a workflow job).
# "Tester working" there read as a Tester checking finished work while no task was done yet.
TESTS_FIRST_STAGE = recovery_history.TEST_WRITER_STAGE
# What the same stage does when it runs after the Builder or a review (recovery_history.test_writer_purpose):
# "writing tests first" there read as a restart while the Tester strengthened finished work (#3924).
TEST_WRITER_PURPOSE = {"strengthening": "strengthening tests", "repair": "repairing tests"}
# The id prefix of the Requirements review gate question (autocode_requirements_review.PREFIX; kept
# literal so the progress view reads the published record it is given, not the review module).
REQUIREMENTS_REVIEW_PREFIX = "requirements-review-"


def claims_a_stop(headline) -> bool:
    """True when this progress headline asserts the run stopped with nothing saved."""
    return isinstance(headline, str) and STOP_CLAIM in headline


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def progress(
    state: RunState,
    *,
    accepted,
    stage: str | None,
    needs: dict | None,
    reviewed=(),
    stopped: str | None = None,
    finished: bool = False,
    following: str | None = None,
    controller_running: bool = False,
    continuing: bool = False,
    internal_failure=None,
    liveness=None,
    recovery=None,
    next_command=None,
    person_input=None,
    gathered: dict | None = None,
    retained: dict | None = None,
) -> dict:
    """The progress projection of one run.

    accepted  milestone IDs accepted under the current contract (autocode_milestones.accepted_ids)
    stage     screen name of the running stage, else of the next one; None when there is none
    needs     the status view's `needs`
    reviewed  criterion IDs whose human review receipt is valid now (autocode_goals.missing_human_reviews)
    stopped   the next action when the recorded workers are gone with no saved report, else None
    finished  the running stage's turn is over (its report is saved, not yet applied)
    following screen name of the job after that finished stage, when the run already knows it
              (#1711: a finished Builder must not keep the headline across a Builder→Tester handoff)
    controller_running  the run's own controller is alive (autocode_controller_owner "running"), so a
              stage it names next is being started, not waiting for anyone
    continuing  a live controller holds a saved stop or closed attempt (autocode_controller_owner.continuing): a resume or a
              raised limit is being applied, so the stop no longer waits for the person
    liveness  the same fresh classified stage observation as the public view; an open accounting
              slot or a saved timestamp alone never establishes working activity
    recovery  the public recovery card, including whether the core classified this pause as blocked
    next_command, person_input  the public actions, so a blocked card cannot hide a real person decision
    gathered  the status view's published Requirements record (`requirements`), so a run with no plan
              yet names the requirements it gathered instead of "no requirements yet" (#3864)
    retained  the status view's `acceptance_verification_retry` (autocode_acceptance_retry_next), so a resume
              that only re-checks the Tester's saved tests, or a spent one, is named as what it is (#3927)
    """
    status = state.get("status", "")
    done = status in COMPLETE
    contract = _mapping(state.get("goal_contract"))
    body = _mapping(contract.get("body"))
    earlier = _earlier_request(state, contract)
    if earlier:
        body = {}
    active = _mapping(state.get("active_stage"))
    open_record = attempt_ledger.running_stage(state)
    working = stage_activity.working_stage(state, liveness)
    # What the working attempt is a retry of, from the settled records of the same stage: a stage
    # that is on its second or later attempt after a stall looks identical to a busy one in the
    # headline ("Requirements working" for fifteen minutes while the provider never emitted a
    # first event, live run 2026-12-31), so the retry and its cause belong in the one line every
    # client reads. Trailing failures only: a later settled attempt that was not a failure ends
    # the run of failures, and a finished stage's branches below never read this.
    retrying = None
    if working:
        stage_id = working.get("original_stage") or working.get("stage")
        settled = [
            row
            for row in _rows(state.get("stages"))
            if stage_id and (row.get("original_stage") or row.get("stage")) == stage_id and row.get("finished_at")
        ]
        failures = 0
        for row in reversed(settled):
            if (
                row.get("rejected")
                or row.get("timed_out")
                or (type(row.get("exit_code")) is int and row["exit_code"] != 0)
            ):
                failures += 1
            else:
                break
        if failures:
            newest = settled[-1]
            if newest.get("stall_phase") == "before_first_event":
                cause = "the model provider has not started responding"
            elif newest.get("timed_out"):
                cause = "the last attempt timed out"
            elif newest.get("rejected"):
                cause = "the last answer was not accepted"
            else:
                cause = "the last attempt did not finish"
            retrying = {"failures": failures, "attempt": failures + 1, "cause": cause}
    planned_only = plan_only.owns(state)
    tasks = _tasks(
        state,
        body,
        set(accepted or ()),
        done,
        running=bool(working) and not stopped and not finished,
        planned_only=planned_only,
    )
    requirements = _requirements(
        state,
        contract if not earlier else {},
        body,
        set(reviewed or ()),
        legacy=not earlier,
        planned_only=planned_only,
    )
    if earlier:
        tasks["label"] = "no task list yet for this request"
        requirements["label"] = "no requirements yet for this request"
    elif not requirements["items"] and (label := _gathered_label(gathered, needs)):
        # Requirements gathered, no implementation criteria yet: `total` still counts criteria (0).
        requirements["label"] = label
    problems = _problems(state, _rows(state.get("turns")))
    kind = (needs or {}).get("kind")
    asked = _asked(needs, state)
    retained_next = _mapping(retained).get("next")
    if kind == "resume" and retained_next == retry_next.RECHECK:
        asked = "resume to re-check the saved tests"
    observed_continuation = False
    if internal_failure:
        headline = internal_failure["title"]
        asked = "nothing needed from you"
    elif done:
        headline = plan_only.ACCEPTED_HEADLINE if plan_only.owns(state) else "Complete"
    elif continuing:
        # The controller still owns this transition and the view withholds the saved recovery outcome.
        headline, stage = "Continuing", None
        asked = "nothing needed from you"
        observed_continuation = True
    elif status == "PAUSED_INTERVENTION" and str(state.get("stop_reason") or "").startswith(run_status.ENDED_PREFIX):
        headline, stage = ENDED, None
        asked = "nothing needed from you"
    elif (
        _mapping(recovery).get("category") == "blocked"
        and kind == "resume"
        and (needs or {}).get("resume_unavailable")
        and not next_command
        and not person_input
    ):
        headline, asked = "Task blocked", "nothing needed from you"
    elif status == "PAUSED_SOURCE_UNAVAILABLE":
        headline = "Recovering source access" if kind == "continue" else "Source access unavailable"
        asked = "nothing needed from you"
    elif stopped:
        headline = f"{stage or 'The stage'} {STOP_CLAIM}"
        # A stale run's next action can be the command itself; the person reads only its words.
        asked = person_text.for_person(stopped) or "inspect the stopped stage, then resume"
    elif retained_next == retry_next.BLOCKED and not needs and status == retry_next.PAUSE:
        headline, asked = "Task blocked", "nothing needed from you"
    elif retained_next == retry_next.EXHAUSTED and not needs and status == retry_next.PAUSE:
        # No re-check of the saved tests is left and no resume is offered: never a misleading "Next: Tester".
        headline, asked = "Paused", "explain what should change"
    elif retained_next == retry_next.EXHAUSTED and kind == "continue" and status == retry_next.PAUSE:
        # No re-check of the saved tests is left: the next resume ends the run with a report (#4037).
        headline, stage = "Ending with a report", None
        asked = "nothing needed from you"
    elif kind in WAITING:
        headline = WAITING[kind]
    elif status == "AWAITING_GOAL_APPROVAL":
        # The plan is saved but its approval token is not yet (needs.kind "continue"); a
        # --chat run is asking at its prompt, and otherwise the next launch shows it.
        headline, asked = "Waiting for you", "plan approval needed"
    elif status == "RESOLVER_PENDING" and kind == "continue" and (needs or {}).get("action") == "--no-chat":
        if controller_running:
            headline, asked = "Publishing decision", "nothing needed from you"
        else:
            headline, asked = "Pending decision refresh", "refresh pending decision"
    elif stage and active and finished:
        # The attempt saved its report. Name the job that comes next when the run
        # already knows it, so a finished Builder does not keep the headline while
        # the Tester is already queued (#1711).
        headline = f"{stage} finished · Next: {following}" if following else f"{stage} finished"
    elif stage and active and not open_record:
        # A failed or interrupted attempt can remain here awaiting reconciliation.
        # Its recorded end is not a saved successful report or confirmed cleanup.
        headline = f"{stage} attempt ended"
    elif stage and working:
        headline = f"{stage} working"
        if working.get("stage") == TESTS_FIRST_STAGE:
            # One stage, three purposes; the recovery record that dispatched it says which (#3924).
            purpose = recovery_history.test_writer_purpose(state)
            headline = (
                f"{stage} {TEST_WRITER_PURPOSE[purpose['kind']]}"
                + recovery_history.rounds(purpose["round"], purpose["round_limit"])
                if purpose
                else f"{stage} writing tests first"
            )
        if retrying:
            headline = f"{headline} · retry {retrying['attempt']} after {retrying['cause']}"
    elif stage and open_record:
        headline = f"{stage}: activity could not be confirmed."
    elif (check := _mapping(state.get("active_runner_check"))).get("summary"):
        # Between two stages the runner checks the saved work itself (the Tester's tests, the
        # regression proof). Naming the next job there showed "Next: Tester" for minutes while
        # the runner was busy, as if nothing were running.
        headline = str(check["summary"])
    elif unchosen(state):
        # A new run's first save holds the default next stage until the run chooses its first one,
        # a moment later; naming it put "Next: Planner" ahead of Requirements in the chat's log.
        headline, stage = "Starting the run", None
    elif stage and controller_running and status == "RUNNING":
        # The controller is getting the stage ready (workspace checks, the provider's own checks) before
        # its model starts. "Next: Requirements" read as a queue the person's "hi" was waiting in.
        headline = f"Starting {stage}"
    elif stage:
        headline = f"Next: {stage}"
    else:
        headline = status.replace("_", " ").capitalize() or "Not started"
    line = " · ".join(
        [headline, tasks["label"], requirements["label"], _count(problems["open"], "open problem"), asked]
    )
    return {
        "line": line,
        "headline": headline,
        # The same retry the headline names, for programs: failures so far, the attempt now
        # running, why the last one failed, and the streak limit the core stops at. The status
        # reader may replace this with the failure ledger's episode (same shape) when it has one.
        "retry": ({**retrying, "limit": failure_ledger.REPEAT_THRESHOLD} if retrying else None),
        "continuing": observed_continuation,
        "stage": stage,
        "needs_you": asked,
        "for_earlier_request": earlier,
        "tasks": tasks,
        "requirements": requirements,
        "problems": problems,
    }


def unchosen(state: RunState) -> bool:
    """A new run saved before it chose its first stage: no phase, no stage run, no contract, and the
    creation default (``autocode_run_setup``) still in ``next_stage``."""
    return (
        state.get("status") == "RUNNING"
        and not state.get("phase")
        and not state.get("stages")
        and not state.get("goal_contract")
        and not state.get("active_stage")
        and state.get("next_stage") == "plan_task"
    )


def _earlier_request(state: RunState, contract):
    """True when a --follow-up came after the saved plan was drafted: that plan, its tasks and
    its checks answer the previous request, not the one the run is on now."""
    turns = _rows(state.get("turns"))
    drafted = contract.get("created_at") or _mapping(contract.get("approval_event")).get("at")
    return bool(
        turns
        and contract
        and isinstance(drafted, str)
        and isinstance(turns[-1].get("at"), str)
        and drafted < turns[-1]["at"]
    )


def _tasks(state: RunState, body, accepted, done, running, *, planned_only: bool = False):
    milestones = _rows(body.get("milestones"))
    built_done = done and not planned_only
    tracked = built_done or (
        _mapping(_mapping(state.get("settings")).get("milestone_checkpoints")).get("enabled") is True
    )
    task = _mapping(state.get("current_task"))
    current = set(task.get("milestone_ids") or [task.get("milestone_id")]) - {None}
    working = running and state.get("status") == "RUNNING" and bool(state.get("active_stage"))
    items = []
    for number, milestone in enumerate(milestones, 1):
        mid = milestone.get("id")
        if built_done or (not planned_only and mid in accepted):
            item_state = "done"
        elif not planned_only and mid in current and working:
            item_state = "working"
        else:
            item_state = "waiting" if (tracked or planned_only) else "unknown"
        items.append(
            {
                "number": number,
                "id": mid,
                "label": milestone.get("objective") or milestone.get("title") or str(mid),
                "state": item_state,
                "current": mid in current and not done,
            }
        )
    finished = sum(item["state"] == "done" for item in items)
    if not items:
        label = "no task list yet"
    elif planned_only:
        label = f"{_count(len(items), 'task')} planned (nothing built)"
    elif tracked:
        label = f"{finished} of {_count(len(items), 'task')} done"
    else:
        label = f"{_count(len(items), 'task')}, completion not tracked"
    return {
        "known": bool(items) and tracked and not planned_only,
        "done": finished,
        "total": len(items),
        "label": label,
        "items": items,
    }


def _requirements(state: RunState, contract, body, reviewed, legacy, *, planned_only: bool = False):
    """Each criterion's newest PASS or FAIL across the Tester results under this contract.

    NOT_VERIFIED and a missing row say nothing new, so an earlier verdict stands. Only the
    current validation, with no source change recorded since, counts as `checked`; a pass from
    an earlier validation, or from one the code has changed since, is `checked_earlier`."""
    criteria = body.get("acceptance_criteria") or (state.get("acceptance_criteria") if legacy else None) or []
    criteria = [row if isinstance(row, dict) else {"id": None, "criterion": str(row)} for row in criteria]
    chash = contract.get("hash")

    def same_contract(record):
        return record.get("contract_hash") == chash if chash else True

    validation = _mapping(state.get("validation")) if criteria else {}
    current = validation if validation and same_contract(validation) else {}
    rebuilt = _rebuilt_since(state, current)
    history = (
        [
            _mapping(entry.get("validation"))
            for entry in _rows(state.get("validation_archive"))
            if entry.get("reason") != NOT_APPLIED
        ]
        if criteria
        else []
    )
    verdicts = {}
    for record in [*(row for row in history if same_contract(row)), *([current] if current else [])]:
        for row in _rows(record.get("criterion_results")):
            outcome: str | None = str(row.get("status") or "").upper()
            if outcome in ("PASS", "FAIL"):
                verdicts[row.get("id")] = (outcome, record is current and not rebuilt)
    items = []
    for criterion in criteria:
        cid = criterion.get("id")
        outcome, fresh = verdicts.get(cid, (None, False))
        if cid is not None and cid in reviewed:
            # The receipt binds the current validation; after a rebuild it accepted earlier code.
            item_state = "checked_earlier" if rebuilt else "reviewed"
        elif outcome == "FAIL":
            item_state = "failed"
        elif outcome == "PASS" and criterion.get("human_review") is True and fresh:
            item_state = "awaiting_review"
        elif outcome == "PASS":
            item_state = "checked" if fresh else "checked_earlier"
        else:
            item_state = "unchecked"
        items.append(
            {"id": cid, "label": criterion.get("criterion") or criterion.get("text") or str(cid), "state": item_state}
        )
    counts = {
        name: sum(item["state"] == name for item in items)
        for name in ("checked", "checked_earlier", "reviewed", "failed", "awaiting_review", "unchecked")
    }
    passed = counts["checked"] + counts["checked_earlier"] + counts["reviewed"]
    review_verdicts = completion_continuity.current_review_verdicts(
        state, contract=contract, validation=current, rebuilt=rebuilt
    )
    disagreed = bool(
        review_verdicts
        and any(
            item["state"] in ("checked", "checked_earlier")
            and review_verdicts.get(str(item["id"])) in ("unverified", "blocked")
            for item in items
        )
    )
    if not items:
        label = "no requirements yet"
    elif planned_only and passed == 0 and not counts["failed"]:
        label = f"{_count(len(items), 'requirement')} in accepted plan"
    elif disagreed and review_verdicts is not None:
        review_verified = sum(
            1 for item in items if review_verdicts.get(str(item["id"])) == "verified" or item["state"] == "reviewed"
        )
        label = (
            f"{review_verified} of {_count(len(items), 'requirement')} verified in completion review "
            f"({passed} passed Tester)"
        )
        if counts["failed"]:
            label += f", {counts['failed']} failed"
        if counts["awaiting_review"]:
            label += f", {counts['awaiting_review']} awaiting your review"
    else:
        notes = [
            text
            for number, text in (
                (counts["checked_earlier"], f"{counts['checked_earlier']} from earlier checks"),
                (counts["reviewed"], f"{counts['reviewed']} accepted in review"),
            )
            if number
        ]
        label = f"{passed} of {_count(len(items), 'requirement')} checked" + (f" ({', '.join(notes)})" if notes else "")
        if counts["failed"]:
            label += f", {counts['failed']} failed"
        if counts["awaiting_review"]:
            label += f", {counts['awaiting_review']} awaiting your review"
    return {
        **counts,
        "total": len(items),
        "validated_source_revision": current.get("source_revision"),
        "rebuilt_since_check": rebuilt,
        "label": label,
        "items": items,
    }


def _gathered_label(gathered, needs) -> str | None:
    """The published Requirements record's count while no plan has criteria, or None when it has none.

    Ready for review only while the Requirements review gate question waits for the person (#3864):
    before it is asked, or after it is approved while the Planner drafts or asks its own question,
    the requirements are gathered but no plan has been made from them yet."""
    count = len(_rows(_mapping(gathered).get("requirements")))
    if not count:
        return None
    needs = _mapping(needs)
    asked = needs.get("kind") == "answer" and any(
        str(question.get("id") or "").startswith(REQUIREMENTS_REVIEW_PREFIX)
        for question in _rows(needs.get("questions"))
    )
    noun = _count(count, "gathered requirement")
    return f"{noun} ready for review" if asked else f"{noun}, no plan yet"


def _rebuilt_since(state: RunState, validation):
    """Whether a stage recorded after this validation saw different source than it checked.

    Stage records carry the source revision after the stage; a Builder that changed nothing,
    or a dispatch record with no revision, does not count."""
    checked = validation.get("source_revision")
    stages = _rows(state.get("stages"))
    index = next(
        (
            number
            for number, record in enumerate(stages)
            if validation.get("output") and record.get("output") == validation["output"]
        ),
        None,
    )
    return bool(
        checked
        and index is not None
        and any(
            record.get("source_revision") and record["source_revision"] != checked for record in stages[index + 1 :]
        )
    )


def _problems(state: RunState, turns):
    """Open findings: the build ledger, and the counts a review or design workflow saves instead of it
    (only those its job wrote for the current request: not before the latest --follow-up)."""
    items = [
        {
            **{key: row.get(key) for key in ("id", "finding", "source", "severity")},
            "blocking": row.get("blocking", True),
        }
        for row in _rows(state.get("findings_ledger"))
        if row.get("status") == "open"
    ]
    kind = _mapping(state.get("workflow")).get("kind")
    reports = []
    for key, workflow in (("review", "review"), ("design_review", "design")):
        record = _mapping(state.get(key))
        if kind == workflow and isinstance(record.get("blocking"), int) and _since_last_turn(state, record, turns):
            reports.append(
                {
                    "kind": key,
                    "blocking": record["blocking"],
                    "advisory": record.get("advisory") or 0,
                    "report_path": record.get("report_path"),
                    # A design review's open questions and which revision of it this is.
                    **(
                        {"questions": record.get("questions") or 0, "revision": record.get("revision") or 1}
                        if key == "design_review"
                        else {}
                    ),
                }
            )
    check = _mapping(state.get("design_check"))
    if state.get("status") == DESIGN_CONFLICT and isinstance(check.get("conflicts"), int):
        reports.append(
            {
                "kind": "design_check",
                "blocking": check["conflicts"],
                "advisory": 0,
                "report_path": check.get("blockers"),
            }
        )
    total = len(items) + sum(report["blocking"] + report["advisory"] for report in reports)
    return {"open": total, "items": items, "reports": reports}


def _raised_bound(needs) -> str | None:
    """The bound a person may raise to continue, in words ('total active time'), or None (#2044)."""
    rows = needs.get("command_inputs")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    label = rows[0].get("label")
    return label.split(" (")[0].lower() if isinstance(label, str) and label else None


def _asked(needs, state: RunState | None = None):
    kind = (needs or {}).get("kind")
    if (
        (state or {}).get("status") == "PAUSED_PROCESS_CLEANUP"
        and (needs or {}).get("native_cleanup") is True
        and needs.get("recovery_hint")
    ):
        return person_text.for_person(needs["recovery_hint"]) or "inspect the pause, then resume"
    if kind == "answer":
        if needs.get("resolver_scope") in ("blocker", "operational_exhaustion") and not needs.get("route"):
            # Words for a person, never a flag (#2607); a limit is raised, not explained away.
            if bound := _raised_bound(needs):
                return f"raise the {bound} to continue, or leave the run paused"
            return "send AutoResolver corrective information"
        questions = needs.get("questions") or []
        if len(questions) == 1 and isinstance(questions[0], dict) and questions[0].get("id") == "requirements_review":
            return "requirements confirmation needed"
        if needs.get("request_kind") == "connection":
            # What help is needed, where every client reads it: "1 question to answer" hid it.
            return "help reaching the model provider: check the network, VPN or sign-in, then answer"
        return f"{_count(len(questions), 'question')} to answer"
    if kind == "review":
        return f"{_count(len(needs.get('criteria') or []), 'requirement')} to review"
    if kind == "approve_plan":
        return "plan approval needed"
    # Words for a person only: the command that answers is `next_command`, never this text (#2607).
    if kind == "planning_budget":
        if needs.get("action"):
            return "continue planning"
        return "give plan feedback or raise the planning review limit"
    if kind == "resume":
        if needs.get("new_run_required"):
            return "preserve this run; start a fresh component run with valid caller binding and new plan approval"
        if needs.get("edit_required"):
            feedback = " or give feedback on it" if needs.get("feedback_action") else ""
            return f"correct the plan{feedback}; fresh approval needed"
        if (bound := _raised_bound(needs)) and needs.get("action", "").endswith(" N"):
            return f"raise the {bound} to continue"
        if str(needs.get("action") or "").startswith("--feedback"):
            return "inspect the pause, then say what changed"
        return "inspect the pause, then resume"
    if kind == "retry_job" and needs.get("route"):
        route = needs["route"]
        job = route.get("job") or "job"
        # Once a person named the model (job_failure.route_assignment), only the retry is left (#463).
        if not needs.get("retry_unavailable") and _mapping(
            _mapping((state or {}).get("job_failure")).get("route_assignment")
        ):
            return f"retry the {job} on {route.get('current_model')}"
        if needs.get("retry_unavailable") and needs.get("effort_drift"):
            return f"review the model and reasoning level for the {job}, then retry it"
        return f"name another model for the {job}, then retry it"
    if kind == "retry_job":
        return "inspect the failed job, then retry"
    if kind == "recover_source":
        return "inspect the archived attempt and current source before starting a new run"
    if kind == "dependency":
        return "nothing needed from you until the other run delivers"
    return "nothing needed from you"


def _since_last_turn(state: RunState, record, turns):
    if not turns:
        return True
    started = next(
        (
            row.get("started_at")
            for row in _rows(state.get("stages"))
            if record.get("output") and row.get("output") == record["output"]
        ),
        None,
    )
    return isinstance(started, str) and isinstance(turns[-1].get("at"), str) and started > turns[-1]["at"]
