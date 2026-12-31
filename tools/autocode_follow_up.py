"""A follow-up message to a finished run: the next turn of the same conversation (issue #51).

``autocode --run-dir R --follow-up TEXT`` on a finished run records TEXT as a new turn and
reopens the run: Requirements reads TEXT (with the earlier turn as context) and names the
next workflow, in the same run directory (#1860); a flow without Requirements plans it as a
build. A finished review an earlier runtime's Code Reviewer saved carries its findings
forward: "Fix them." is then planned from them, and without Requirements, requirements
gathering is skipped for it. Plan review and the user's approval still apply.

This module reads the run state, the saved reports and snapshots, and the workspace (a turn's
changes are its start snapshot against the workspace now). It imports nothing from the runner.

State keys written here:
    brief_feedback, user_events: the same user-input receipt in both existing ledgers.
        Planning receives its exact text and ID through the standard handoff; the
        contract guard accepts that ID as user_feedback for declared revisions.
        Recording a follow-up does not grant plan approval or recovery allowance.
    turns: [{"at", "say", "stage_index", "event_id",
             "previous": {"task", "workflow", "status", "completed_at", "first_stage", "wrote": [path],
                          "requirements_output": the requirements handoff's output path or None,
                          "chat_response": the finished turn's saved result as the person saw it,
                          "plan": [{"criterion", "checked_by"}] of the finished plan, or [],
                          "review": {"report_path", "change_under_review", "change_patch", "verdict",
                                     "blocking": [...], "advisory": [...]} or absent,
                          "review_artifacts": [{"path", "sha256", "mode", "kind": "file", "provenance"}] or absent,
                          "design": {"mode": "propose", "documents": [path]}
                                    or {"mode": "review", "report_path", "design_under_review", "verdict",
                                        "summary", "satisfied", "concerns": [...], "questions": [...],
                                        "blocking": [...], "advisory": [...], "revision", "revisions": [...]}
                                    or absent}}]
        One entry per follow-up. Read by autocode_workflows.follow_up (Requirements judges the newest
        message; it also gets previous.design, so "Build it." after a design turn names that design),
        by review_findings (the Planner's handoff) and by
        the status and progress views. A review's blocking and advisory are its OPEN concerns
        (id, area, summary); concerns is every concern as the report has it, resolved ones included.
        stage_index is len(state["stages"]) when the turn was said: the turn's stage records start
        there, and turn_changes reads it when the NEXT follow-up is said. event_id is the turn's
        brief_feedback receipt. previous.wrote is what the finished job left in the workspace: its
        report or note, then every file that differs from the turn's start snapshot; the
        rewritten task names it.
        A turn that builds the design the previous turn proposed gains "fresh_plan": {"archived":
        [state key], "contract": the archived contract's token or None, "findings": [ledger row]},
        written once by plan_afresh when the design check passes: the keys it moved to their
        histories, the contract the build no longer revises, and the open non-blocking findings it
        took out of findings_ledger. Read by autocode_findings.allocate_id (an archived finding's id
        is never given again) and by people reading the run state.
    task: rewritten to the follow-up, followed by the earlier request (and what it wrote) as
        context, so every later stage reads what the user now wants. The original request stays
        in turns.
    current_task, task_archive: the finished assignment moves to the existing archive when the
        next turn starts, so it cannot be mistaken for that turn's assignment while planning.
"""

from __future__ import annotations

try:
    from . import autocode_review_attribution as review_attribution
    from . import autocode_task_archive as task_archive
except ImportError:
    import autocode_review_attribution as review_attribution
    import autocode_task_archive as task_archive

from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_chat_history as chat_history
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_chat_history as chat_history
    import autocode_source_scope as source_scope


import hashlib
import json
import posixpath
import re
import subprocess
import uuid
from pathlib import Path

try:
    from . import autocode_acceptance_provenance as provenance
    from . import autocode_agent_context as agent_context
    from . import autocode_code_checkpoints as checkpoints
    from . import autocode_contract_identity as identity
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_planning_cycle as planning_cycle
    from . import autocode_runner_files as runner_files
    from . import autocode_source_log as source_log
    from . import autocode_task_input as task_input
    from . import autocode_util as util
    from . import autocode_workflows as workflows
except ImportError:
    import autocode_acceptance_provenance as provenance
    import autocode_agent_context as agent_context
    import autocode_code_checkpoints as checkpoints
    import autocode_contract_identity as identity
    import autocode_discussion_scope as discussion_scope
    import autocode_planning_cycle as planning_cycle
    import autocode_runner_files as runner_files
    import autocode_source_log as source_log
    import autocode_task_input as task_input
    import autocode_util as util
    import autocode_workflows as workflows

FINDING_FIELDS = (
    "id",
    "severity",
    "file",
    "lines",
    "summary",
    "evidence",
    "example",
    "untestable",
    "proven_by",
    "disposition",
)
CONCERN_FIELDS = ("id", "area", "summary")
# A saved design review's concern: everything the report says about it.
REVISED_FIELDS = ("id", "area", "severity", "status", "resolution", "summary", "evidence", "example", "probe")
# Where each read-only job leaves its report or note: (state key, field).
REPORTS: dict[str, tuple[Literal["review", "design_review", "answer"], str]] = {
    "review": ("review", "report_path"),
    "design": ("design_review", "report_path"),
    "discuss": ("answer", "note_path"),
}
NAMED = 8  # at most this many written paths are named in the rewritten task
# --answer and --delegate answer a question the run is waiting on; a finished run waits on none.
ANSWER_FINISHED = (
    "This run is finished and waits for no answer; reply to the questions in its report with --follow-up TEXT"
)
# Actions on a run that is still working, by their argparse names. On a finished run each would
# reopen it without a new turn (--feedback restarts discovery, --edit-goal installs a draft).
ANSWERS = (("answer", "--answer"), ("delegate", "--delegate"), ("delegate_all", "--delegate-all"))
REOPENING = (
    ("reject_assumption", "--reject-assumption"),
    ("reject_review", "--reject-review"),
    ("feedback", "--feedback"),
    ("edit_goal", "--edit-goal"),
    ("goal_file", "--goal-file"),
)


def accept(state: RunState, text: str, workspace, now: str, *, outer_context: str | None = None) -> None:
    """Record ``text`` as the next turn and reopen the finished run at its first stage.

    Raises ValueError, leaving ``state`` unchanged, when the run is not finished or the
    message is empty: a running or paused run takes --feedback or an answer instead."""
    say = (text or "").strip()
    if not say:
        raise ValueError("A follow-up must be nonempty")
    if state.get("status") != "TASK_COMPLETE":
        raise ValueError(
            f"--follow-up continues a finished run; this one is {state.get('status')}. "
            "Answer its question (--answer or --delegate), approve or correct it "
            "(--approve-goal or --feedback), or resume it (--resume-paused) instead"
        )
    normalized_context = agent_context.normalize(outer_context)
    # The stage the run's first request went to once its job was named. A follow-up that skipped
    # requirements gathering changed the saved one, so it is kept from the first turn.
    first = (state.get("turns") or [{}])[0].get("previous", {}).get("first_stage")
    first_stage = first or (state.get("workflow") or {}).get("then") or workflows.planner_stage(state)
    changes = turn_changes(state, workspace)
    previous = {
        # Durable display text for task-run chat clients after this turn's
        # live answer/decision is replaced. Never used as new requirements.
        "chat_response": chat_history.response(state),
        "task": state.get("task", ""),
        "workflow": workflows.kind(state),
        "status": state["status"],
        "completed_at": state.get("completed_at"),
        "first_stage": first_stage,
        "wrote": wrote(state, changes),
        # The handoff this job was gathered with: a follow-up naming another job need not keep its
        # requirements (goals.earlier_job_handoff, #1860).
        "requirements_output": (state.get("requirements_handoff") or {}).get("output"),
        # The finished plan's criteria and how each was checked: a question about the work is
        # answered from them (workflows.outcome_context) after the next turn replaces the plan.
        "plan": plan_criteria(state),
    }
    review = carried_review(state, workspace)
    if review:
        previous["review"] = review
    review_artifacts = runner_files.capture_review_artifacts(state, workspace)
    if review_artifacts:
        previous["review_artifacts"] = review_artifacts
    design = carried_design(state, workspace, changes)
    if design:
        previous["design"] = design
    # A new request can revise the previous contract. Reuse the recorded-feedback
    # identity understood by planning and the contract guard, without granting approval.
    if (state.get("settings") or {}).get("review_only") and isinstance(say, str):
        say = source_log.linked_issues.resolve_review_refs(workspace, say)
    contract = state.get("goal_contract")
    event = {
        "kind": "brief_feedback",
        "id": "feedback-" + uuid.uuid4().hex[:12],
        "actor": "user_cli",
        "at": now,
        "text": say,
        "contract_token": identity.token(contract) if contract else state.get("requirements_artifact_token", ""),
    }
    # The source log, not the rewritten task below, keeps the earlier request's
    # bytes: task:0 names the same text before and after this turn (#595).
    # The turn record below is where this turn's finished result is retained
    # (previous.chat_response); keeping it on the event too recorded it twice.
    source_log.save_feedback(state, event, retain=False)
    agent_context.advance_turn(state, previous, normalized_context)
    state.setdefault("turns", []).append(
        {
            "at": now,
            "say": say,
            "stage_index": len(state.get("stages") or []),
            "event_id": event["id"],
            "previous": previous,
        }
    )
    if (state.get("settings") or {}).get("review_only"):
        source_log.prepare_review_revisions(state)
    task_input.assign(
        state,
        f"{say}\n\nThis follows up an earlier request in the same conversation"
        f" ({previous['workflow'] or 'a finished job'}{_named(cast('list[str]', previous['wrote']))}): {previous['task']}",
    )
    # A finished assignment is history, not work on the new request. Preserve it where
    # later evidence and carry-forward readers already look, before any new stage sees it.
    task_archive.archive_current(state)
    # A completed human turn has its own default review allowance. Historical
    # charges remain archived; explicit run-wide limits and cumulative usage stay.
    state.pop("stage_skips", None)
    planning_cycle.new_cycle(state, new_turn=True)
    if workflows.requirements_first(state):
        # Every turn starts at Requirements, which names the next job from the new message and the
        # earlier turn (workflows.follow_up): "fix them" after a review is a build (#1860).
        workflows.begin_requirements(state)
    else:
        # The findings of a review stand in for requirements gathering when the next job acts on them.
        workflows.begin(state, workflows.planner_stage(state) if review and review["blocking"] else first_stage)
    state.update({"status": "RUNNING", "phase": "DISCOVERING"})
    completed_keys: tuple[Literal["completed_at", "stop_reason"], ...] = ("completed_at", "stop_reason")
    for key in completed_keys:
        state.pop(key, None)


def plan_criteria(state: RunState) -> list[dict]:
    """The finished turn's plan, as criteria and how each was checked; empty without a plan."""
    body = (state.get("goal_contract") or {}).get("body") or {}
    rows = []
    for criterion in body.get("acceptance_criteria") or []:
        if isinstance(criterion, dict) and criterion.get("criterion"):
            rows.append(
                {
                    "criterion": str(criterion["criterion"]),
                    "checked_by": str(criterion.get("verification_method") or ""),
                }
            )
    return rows


def refuse_on_finished(args) -> None:
    """Raise ValueError when ``args`` (the CLI's) carry an action that only a run still working
    takes: a finished run is continued with --follow-up, which records the new turn."""
    given = lambda name: getattr(args, name, None) not in (None, False, [])
    if any(given(name) for name, _ in ANSWERS) and not any(given(name) for name, _ in REOPENING):
        raise ValueError(ANSWER_FINISHED)
    flags = [flag for name, flag in ANSWERS + REOPENING if given(name)]
    if flags:
        raise ValueError(
            f"This run is finished; {', '.join(flags)} would reopen it without a new turn. "
            "Say the next thing with --follow-up TEXT"
        )


def turn_changes(state: RunState, workspace) -> list[str]:
    """The files the turn now finishing changed: its start snapshot against the workspace now.

    The start is the before-snapshot of the turn's first stage record (from its ``stage_index``;
    0 for the first request). Comparing the ends, not adding up each stage's changed_files,
    counts an attempt the runner set aside by what it left: an abandoned or rejected attempt's
    edits stay in the workspace, while stray writes the runner put back are gone. A turn saved
    before stage_index existed, or one whose snapshot cannot be read, attributes nothing."""
    turns = state.get("turns") or []
    start = turns[-1].get("stage_index") if turns else 0
    if not isinstance(start, int):
        return []
    first = next(
        (
            record["before_ref"]
            for record in (state.get("stages") or [])[start:]
            if isinstance(record, dict) and record.get("before_ref")
        ),
        None,
    )
    try:
        before = json.loads(Path(first).read_text()) if first else None
        changed = (
            util.changed_paths(before, source_scope.snapshot(workspace, state)) if isinstance(before, dict) else []
        )
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        return []
    return [path for path in changed if not path.startswith(".autocode/")]


def wrote(state: RunState, changes: list[str]) -> list[str]:
    """What the finished job left in the workspace: its report or note (the runner writes those
    after the stage), then the other files its turn changed (``turn_changes``)."""
    key, field = REPORTS.get(workflows.kind(state) or "", (None, None))
    report = str((state.get(key) or {}).get(field) or "") if key else ""
    return list(dict.fromkeys([*([report] if report else []), *changes]))


def _named(paths: list[str]) -> str:
    if not paths:
        return ""
    more = len(paths) - NAMED
    return "; it wrote " + ", ".join(paths[:NAMED]) + (f" and {more} more" if more > 0 else "")


def carried_design(state: RunState, workspace, changes: list[str] | None = None) -> dict | None:
    """What a finished design job produced, or None when the run was no design job.

    A new design (propose mode) is the Markdown documents its turn wrote, README.md files left
    out (a design folder's index is no design), and only regular files inside the workspace (a
    symbolic link could point anywhere); a design review an earlier runtime's Designer saved is its
    whole saved report. A report that cannot be read, or that changed since the Designer wrote it
    (its saved sha256), raises ValueError: the next turn would start from text the Designer never
    wrote."""
    found = state.get("design_review") or {}
    if workflows.kind(state) != "design":
        return None
    if found.get("mode") not in ("propose", "review", None):
        return None
    if found.get("mode") in ("propose", None):
        documents = [
            path
            for path in (turn_changes(state, workspace) if changes is None else changes)
            if path.lower().endswith(".md")
            and Path(path).name.lower() != "readme.md"
            and workflows.workspace_file(workspace, path)
        ]
        # A design job that went through the full pipeline (#3010) has no Designer record: what it
        # produced is the Markdown documents its turn wrote, as a proposed design's are.
        if found.get("mode") is None and not documents:
            return None
        return {"mode": "propose", "documents": documents}
    if not found.get("report_path"):
        return None
    try:
        raw = (Path(workspace) / found["report_path"]).read_bytes()
        report = json.loads(raw)
        if not isinstance(report, dict):
            raise ValueError("it is not a JSON object")
    except (OSError, ValueError) as error:
        raise ValueError(f"The design review's report {found['report_path']} cannot be read: {error}") from None
    if found.get("report_sha256") and hashlib.sha256(raw).hexdigest() != found["report_sha256"]:
        raise ValueError(f"{found['report_path']} changed since the Architect's review; restore it or start a new run")
    concerns = [
        {key: c.get(key, "open" if key == "status" else "") for key in REVISED_FIELDS}
        for c in report.get("concerns") or []
        if isinstance(c, dict)
    ]
    unresolved = [c for c in concerns if c["status"] != "resolved"]
    revisions = [row for row in report.get("revisions") or [] if isinstance(row, dict)]
    return {
        "mode": "review",
        "report_path": found["report_path"],
        "design_under_review": report.get("design_under_review", found.get("design_under_review", "")),
        "verdict": report.get("verdict"),
        "summary": report.get("summary", ""),
        "satisfied": [str(goal) for goal in report.get("satisfied") or []],
        "concerns": concerns,
        "blocking": [{key: c[key] for key in CONCERN_FIELDS} for c in unresolved if c["severity"] == "blocking"],
        "advisory": [{key: c[key] for key in CONCERN_FIELDS} for c in unresolved if c["severity"] != "blocking"],
        "questions": [
            {"id": q.get("id"), "question": q.get("question"), "options": list(q.get("options") or [])}
            for q in report.get("questions") or []
            if isinstance(q, dict)
        ],
        # A report written before revisions existed is its own first revision.
        "revision": report["revision"] if isinstance(report.get("revision"), int) else 1,
        "revisions": revisions,
    }


def carried_review(state: RunState, workspace) -> dict | None:
    """The finished review's findings, from its saved report, or None when the run was no review."""
    review = state.get("review") or {}
    if workflows.kind(state) != "review" or not review.get("report_path"):
        return None
    path = Path(workspace) / review["report_path"]
    try:
        raw = path.read_bytes()
        report = json.loads(raw)
    except (OSError, ValueError) as error:
        raise ValueError(f"The review's report {review['report_path']} cannot be read: {error}") from None
    if review.get("report_sha256") and hashlib.sha256(raw).hexdigest() != review["report_sha256"]:
        raise ValueError("The review report changed since the runner validated it; restore it or start a new review")
    findings = [
        {key: finding[key] for key in FINDING_FIELDS if key in finding}
        for finding in report.get("findings") or []
        if isinstance(finding, dict)
    ]
    return {
        "report_path": review["report_path"],
        "verdict": review.get("verdict"),
        "change_under_review": review.get("change_under_review", ""),
        "change_patch": review.get("change_patch") or "",
        "blocking": [f for f in findings if review_attribution.blocking(f)],
        "advisory": [f for f in findings if f["severity"] != "blocking"],
        **(
            {"pre_existing": [f for f in findings if review_attribution.pre_existing(f)]}
            if any(review_attribution.pre_existing(f) for f in findings)
            else {}
        ),
    }


def current(state: RunState) -> dict | None:
    """The newest follow-up turn, or None for a run that is still on its first request."""
    turns = state.get("turns") or []
    return turns[-1] if turns else None


# What a build of an earlier turn's design does not inherit: (state key, the existing list it moves to).
PLANNED_FOR_THE_EARLIER_JOB: tuple[
    tuple[
        Literal["goal_contract", "requirements_handoff", "planning", "current_task"],
        Literal["contract_history", "requirements_history", "planning_history", "task_archive"],
    ],
    ...,
] = (
    ("goal_contract", "contract_history"),
    ("requirements_handoff", "requirements_history"),
    ("planning", "planning_history"),
    ("current_task", "task_archive"),
)


def plan_afresh(state: RunState) -> None:
    """Plan a follow-up that builds the design the previous turn proposed from that design.

    Called by autocode_design_check_job when its check passes. Only when the previous turn was a
    design job that proposed the design being built (``previous.design.mode`` is propose): its
    contract, requirements handoff, planning record and task were made for that job, which delivers
    a document and writes no code. The build does not revise them. They move to their existing
    histories (PLANNED_FOR_THE_EARLIER_JOB), and the Planner drafts a new contract from the approved
    design and the user's message, which the user approves as usual, as for a first request to build
    an approved design. Whatever earlier turns agreed and the design turn's contract carried goes with
    it: the design is now the requirements. A build after a design REVIEW revises the contract in
    force as before, since a review installs none of its own.

    The criteria the archived contract defined go with it: the legacy acceptance_criteria checklist,
    its criteria_revision and the last validation (to validation_archive) are reset as on a new run.
    Open non-blocking findings cite those criteria, whose IDs the new contract reuses for other
    things: they move out of findings_ledger into the turn's ``fresh_plan``, unresolved, and out of
    unresolved_findings. A finished turn has no open blocking finding; one that is somehow left stays
    in the ledger and still blocks. Runs once per turn; a first request has no earlier turn."""
    turn = current(state)
    if not turn or "fresh_plan" in turn or ((turn.get("previous") or {}).get("design") or {}).get("mode") != "propose":
        return
    contract = identity.token(state["goal_contract"]) if state.get("goal_contract") else None
    archived = []
    for key, history in PLANNED_FOR_THE_EARLIER_JOB:
        value = state.get(key)
        if value:
            del state[key]
            state.setdefault(history, []).append(value)
            archived.append(key)
    if state.get("validation"):
        state.setdefault("validation_archive", []).append(
            {
                "reason": "A follow-up builds the design the previous turn proposed, from a new plan",
                "validation": state.pop("validation"),
            }
        )
    state.update({"acceptance_criteria": [], "criteria_revision": None})
    ledger = state.get("findings_ledger") or []
    findings = [row for row in ledger if row.get("status") == "open" and row.get("blocking") is False]
    if findings:
        state["findings_ledger"] = [row for row in ledger if not any(row is moved for moved in findings)]
    still_open = {row.get("id") for row in state.get("findings_ledger") or [] if row.get("status") == "open"}
    state["unresolved_findings"] = [
        row for row in state.get("unresolved_findings") or [] if isinstance(row, dict) and row.get("id") in still_open
    ]
    turn["fresh_plan"] = {"archived": archived, "contract": contract, "findings": findings}


PATCH = re.compile(r"(?<![\w./-])[\w./-]+\.(?:patch|diff)(?![\w/-]|\.[\w./-])", re.I)
PATCH_REFERENCE = re.compile(PATCH.pattern + r"|\bpatch\b", re.I)
PROOF_BASELINE = re.compile(r"\bproof\s+baseline\b", re.I)
PATCH_BASELINE = re.compile(r"Use the seed with (" + PATCH.pattern + r") applied as the proof baseline\.?", re.I)


def _patch_review(state: RunState, previous, workspace):
    """The Planner gets verified context. Only the new approved plan can select a proof baseline."""
    turn = state["turns"][-1]
    prior = provenance.prior_contract({"contract_history": [], **state})
    plan = state.get("goal_contract") or {}
    selected = None
    if not identity.approved(state) or (prior and plan["hash"] == prior["hash"]):
        if workspace is not None:
            raise ValueError("the review follow-up has no approved plan")
    else:
        # Decide whether this plan needs the review before asking for any prior artifacts.
        body = plan["body"]
        steps = body.get("technical_approach", [])
        candidates = [
            step
            for step in steps
            if any(PATCH.search(c) and PROOF_BASELINE.search(c) for c in discussion_scope._CLAUSE_SPLIT.split(step))
        ]
        if not candidates:
            return None
        # Only the whole approved instruction selects a baseline. Quoting it as an option is insufficient.
        match = PATCH_BASELINE.fullmatch(candidates[0].strip())
        if not match or len(PROOF_BASELINE.findall("\n".join(steps))) != 1:
            raise ValueError("the approved plan does not designate one reviewed patch as its proof baseline")
        selected = str(Path(match[1]))
        excluded = PATCH.findall("\n".join(body.get("scope_exclusions", [])))
        instructions = "\n".join([*steps, *discussion_scope.user_texts(state)])
        events = state["user_events"]
        if (
            not prior
            or (workspace is not None and Path(workspace).resolve() != Path(state["workspace"]).resolve())
            or events.index(plan["approval_event"])
            <= next(i for i, event in enumerate(events) if event.get("id") == turn["event_id"])
            or not any(
                source["source_id"] == "feedback:" + turn["event_id"]
                and source["quote"]
                and source["quote"] in turn["say"]
                for row in body["acceptance_criteria"]
                for source in row.get("sources", [])
            )
            or selected in map(posixpath.normpath, excluded)
            # An exclusion can precede the reference or directly follow it ("the patch must not ...").
            or any(
                (target[0].lower() == "patch" or posixpath.normpath(target[0]) == selected)
                and (
                    discussion_scope._CLAUSE_NEGATION.search(clause, 0, target.start())
                    or (
                        (neg := discussion_scope._CLAUSE_NEGATION.match(clause[target.end() :].lstrip("`'\" ")))
                        and neg[0].lower() != "without"
                    )
                )
                for clause in discussion_scope._CLAUSE_SPLIT.split(instructions)
                for target in PATCH_REFERENCE.finditer(clause)
            )
        ):
            raise ValueError("the reviewed proof baseline conflicts with the follow-up or approval")

    records = [row for row in source_log.records(state) or [] if row["id"].startswith("task:")]
    tasks = {row["id"]: row["text"] for row in records}
    quotes = [
        (citation["source_id"], citation["quote"])
        for row in (prior["body"]["acceptance_criteria"] if prior else [])
        for citation in row.get("sources", [])
        if citation["source_id"].startswith("task:") and PATCH.search(citation["quote"])
    ]
    targets = {str(Path(name)) for task in tasks.values() for name in PATCH.findall(task)}
    if (
        not prior
        or len(state["turns"]) != 1
        or records != source_log.task_records(previous["task"])
        or (state.get("settings") or {}).get("review_only")
    ):
        raise ValueError("the completed review request or approval cannot be verified")
    if (
        len(targets) != 1
        or (selected is not None and selected not in targets)
        or targets != {str(Path(path)) for _, quote in quotes for path in PATCH.findall(quote)}
        or any(quote not in tasks[source] for source, quote in quotes)
        or any(
            discussion_scope._is_negated(task[: m.start()], task[m.end() :])
            for task in tasks.values()
            for m in PATCH.finditer(task)
        )
    ):
        raise ValueError("the request and approved plan do not identify one reviewed patch")
    root = Path(state["workspace"])
    name = targets.pop()
    [report] = previous["review_artifacts"]
    origin = report["provenance"]
    path = report["path"]
    if (
        origin["source"] != "validated_turn"
        or origin["contract_hash"] != prior["hash"]
        or runner_files._verified_turn_entries(state).get(path) != (report["sha256"], report["mode"])
        or not runner_files._matched_artifact(root, path, report["sha256"], report["mode"])
    ):
        raise ValueError("the approved review report cannot be verified")
    raw = (root / path).read_bytes()
    data = json.loads(raw)
    if hashlib.sha256(raw).hexdigest() != report["sha256"]:
        raise ValueError("the validated review report changed")
    # A Builder-written report cannot confer runner-only pre-existing dispositions.
    findings = [{k: f[k] for k in FINDING_FIELDS if k in f and k != "disposition"} for f in data["findings"]]
    blocking = [f for f in findings if f["severity"] == "blocking"]
    if not blocking or data.get("verdict") != "request_changes":
        raise ValueError("the review report does not identify blocking changes")
    run = Path(state["run_dir"])
    before = runner_files._load_snapshot(origin["before_ref"], run, run.resolve())
    after = runner_files._load_snapshot(origin["after_ref"], run, run.resolve())
    base = state["base_commit"]
    if (
        not before
        or not after
        or before["head"] != base
        or after["head"] != base
        or before["files"] != checkpoints.tree_files(root, base)
        or util.changed_paths(before, after) != [path]
        or not runner_files._matched_artifact(root, name, before["files"][name], None)
    ):
        raise ValueError("the reviewed patch or its Git base changed")
    return {
        "report_path": path,
        "change_under_review": name,
        "change_patch": name,
        "patch_sha256": before["files"][name],
        "source_revision": origin["source_revision"],
        "blocking": blocking,
        "advisory": [f for f in findings if f["severity"] == "advisory"],
    }


def review_findings(state: RunState, *, workspace=None) -> dict | None:
    """The review findings the Planner plans a fix from, or None.

    Present when the newest turn follows up a review with blocking findings and the job
    named for it builds or fixes code."""
    previous = (current(state) or {}).get("previous", {})
    review = previous.get("review")
    if workflows.kind(state) not in ("build", "bugfix"):
        return None
    if not review and previous.get("workflow") == "review":
        try:
            return _patch_review(state, previous, workspace)
        except (AttributeError, KeyError, OSError, TypeError, ValueError) as error:
            if workspace is not None:
                raise ValueError(f"Reviewed change cannot be verified: {error}") from error
            return None
    if not review or not review["blocking"]:
        return None
    effective = [f for f in review["blocking"] if review_attribution.blocking({"severity": "blocking", **f})]
    if not effective:
        return None
    return {
        **{key: review[key] for key in ("report_path", "change_under_review", "change_patch", "advisory")},
        "blocking": effective,
        **({"pre_existing": review["pre_existing"]} if "pre_existing" in review else {}),
    }


def reviewed_patch(state: RunState, workspace) -> Path | None:
    """Only legacy reports may locate the reviewed patch in a separate project checkout."""
    reviewed = review_findings(state, workspace=workspace) or {}
    name = str(reviewed.get("change_patch") or "").strip()
    if not name:
        return None
    path = Path(workspace) / name
    if not reviewed.get("patch_sha256") and not path.is_file() and state.get("project_workspace"):
        other = Path(state["project_workspace"]) / name
        if other.is_file():
            return other
    return path
