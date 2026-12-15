"""AutoCode as one step inside a coding agent the person already runs (#693).

A Claude Code, Codex or Cursor session starts an AutoCode run in its repository,
reads where the run stands, passes on the person's plan approval or answer, and
reports the evidence. The Claude Code skill (examples/agent-step) runs this
module's command line; the MCP server (autocode_mcp) calls the same four
operations: ``start``, ``status``, ``respond`` and ``evidence``, lists every
project's runs with ``runs``, and checks a change already made with ``verify``
(`autocode verify`, which is not a run, in a process of its own: autocode_agent_check). Both reach a run
only through the task-run interface: ``TaskRun`` and the status view it returns
(docs/task-run.md). Nothing here imports the runner or reads a run's saved state
(AGENTS.md rule 5), and nothing outside the standard library is needed.

Every operation returns one summary: the run directory, the status view's own
fields that say what happens next (``SUMMARY_FIELDS``, copied unchanged), the
progress line and, while a plan waits for approval, the plan a person reads
before approving it. Decisions stay with the person. ``respond`` approves only
the plan token and answers only the question token it is given, which the agent
copies from the view the person saw. A published blocker takes the person’s choice as
corrective information. It refuses other kinds of stops (a
review, a recovery, a budget, an operational request) and names the command
the person runs instead. Continuing a run that needs nothing from anyone is the
only step it takes without a decision. On the person's word it also takes the pause
the view offers a working run, and resumes a pause they asked for.

A new run starts as a new chat in the other clients does, from the core's own lists
(``modes list --json``, ``worktrees list --json``): with the start flags of the run
mode the person chose (default: the core's default) and of the default place to
work, a worktree and branch of the run's own in a Git checkout. A review works in
the folder, since it judges the folder's uncommitted change.

No call waits for the work (#3984). A start, an approval, an answer or a continue saves
what it was given and hands the work to the run's next stop to a detached process
(autocode_agent_background), then returns with ``working`` true. ``status`` says when
that process is done, and every call takes ``wait``: up to that many seconds for the
next stop, so an agent can wait within its own tool time limit. A call that would
advance a run while its process works is refused, never queued.

    autocode agent-step start "Fix the off-by-one in pager.py"
    autocode agent-step status --wait 25
    AUTOCODE_APPROVE_GOAL_TOKEN=... autocode agent-step approve -
    autocode agent-step evidence --markdown

`python -m autocode_cli.autocode_agent_step` runs the same command line.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from . import autocode_agent_background as background
    from . import autocode_agent_check as agent_check
    from . import autocode_taskrun as taskrun
    from .autocode_taskrun import TaskRun, TaskRunError
except ImportError:
    import autocode_agent_background as background
    import autocode_agent_check as agent_check
    import autocode_taskrun as taskrun
    from autocode_taskrun import TaskRun, TaskRunError

# The job kinds --workflow names (autocode_workflows.WORKFLOWS; a test keeps the two equal).
WORKFLOWS = ("build", "bugfix", "review", "design", "discuss")
REPORTING_WORKFLOWS = ("review", "design", "discuss")
# The status view's fields an agent acts on, copied unchanged (docs/task-run.md#status-view).
SUMMARY_FIELDS = (
    "status",
    "done",
    "pause_category",
    "pause_category_label",
    "next_command",
    "needs",
    "workflow",
    "stop_reason",
    # Where the run changes files: its own worktree and branch, or the person's folder.
    "worktree",
    # The pause a working run offers (label, effect, requested, stop_now); null when nothing works.
    "pause",
    # A done run's pull-request step (branch, repository, url, label); null until one is offered.
    "pull_request",
    # Second-vendor checking tool chosen at launch (provider, label, roles, kept, reason, line); null when none moved.
    "second_vendor",
)
# What a working run's summary says in place of the view's stop explanation (#4302).
WORKING_EXPLANATION = (
    "AutoCode is continuing this run in the background. Run nothing for it: wait for its next stop "
    "(status --wait) and act on that."
)
# What respond() can do. approve_plan, answer, continue and resume are each the needs.kind they answer;
# revise_plan sends the person's changes to a plan waiting for approval or a pause whose chat input offers
# --feedback to revise the plan (#4496), follow_up asks a finished run for the next change on the same branch,
# pause and stop_now take the pause the view offers while the run works, and open_pr takes a done run's
# pull-request step.
ACTIONS = ("approve_plan", "revise_plan", "answer", "continue", "follow_up", "pause", "stop_now", "resume", "open_pr")
# The actions taken while the run works: the view's own pause offer (view.pause), never queued work.
WHILE_WORKING = ("pause", "stop_now")
# AutoResolver requests about recovering the run, not questions about the work: the person's (docs/task-run.md).
OPERATIONAL_SCOPES = ("blocker", "operational_exhaustion")
# The variables a "-" token argument is read from: the same ones the view's next_command uses.
APPROVE_TOKEN_VARIABLE = "AUTOCODE_APPROVE_GOAL_TOKEN"
RESOLVER_TOKEN_VARIABLE = "AUTOCODE_RESOLVER_TOKEN"
JOB_RETRY_TOKEN_VARIABLE = "AUTOCODE_JOB_RETRY_TOKEN"
EXPECTED_RECOVERY_TOKEN_VARIABLE = "AUTOCODE_EXPECTED_RECOVERY_TOKEN"
TIME_BUDGET_FLAGS = {
    "PAUSED_TIME_LIMIT": ("max_seconds", "--max-seconds"),
    "PAUSED_MILESTONE_BUDGET": ("max_milestone_seconds", "--max-milestone-seconds"),
    "PAUSED_MILESTONE_TIME_LIMIT": ("max_milestone_seconds", "--max-milestone-seconds"),
}
# Which runs runs() lists, and the `autocode runs` flag that selects them (docs/cli.md).
SHOWN = {"active": ("--active",), "needs": ("--needs",), "all": ()}
# What `autocode verify --producer` names: a tool, or the person (autocode_change_review.PRODUCERS; a test
# keeps the two equal).
PRODUCERS = ("claude", "codex", "agy", "gemini", "person")
# How long the read-only `autocode runs --all --json` may take before runs() gives up.
RUNS_TIMEOUT_SECONDS = 60
# Outer-agent investigation context bound (autocode_agent_context.MAX_CHARS; a test keeps the two equal).
MAX_CONTEXT_CHARS = 32_000
# The start flag of the Review only run mode (autocode_review_only.FLAG): the mode a review the agent asks for runs in.
REVIEW_ONLY_FLAG = "--review-only"
# How long each read-only list a new run starts from (`modes list`, `worktrees list`) may take.
LIST_TIMEOUT_SECONDS = 60
# What a start's brief says before the conversation that led to it (owner decision 2026-12-01): the agent passes the
# conversation as it happened and Requirements reads it, since the agent the person talks with may not tell
# what the person decided from what it suggested.
# A conversation before a start (owner decision 2026-12-01: it reaches Requirements as it happened) is split by
# who said what. The person's messages join the brief, as theirs; the whole conversation, the agent's replies
# with them, goes to the advisory context (autocode_agent_context), so no agent suggestion is recorded as a
# requirement the person stated, and Requirements still sees what the person agreed to.
PERSON_HEADER = taskrun.PERSON_HEADER
CONVERSATION_HEADER = taskrun.CONVERSATION_HEADER
SPEAKERS = ("Person:", "Agent:")
# The longest wait one call takes; an agent asks for less than its own tool time limit.
MAX_WAIT_SECONDS = 3600
# The argument that runs this module as a launch's background process (autocode_agent_background).
DRIVE_FLAG = "--background-drive"


class StepError(RuntimeError):
    """The step refused a call, or AutoCode rejected it. The message says what to do instead."""


@dataclass
class AgentStep:
    """One agent's access to the AutoCode runs in one workspace."""

    workspace: Path
    # Engine, model and budget flags for a new run. Later calls use the run's saved settings.
    options: tuple[str, ...] = ()
    # Recorded as each call's caller in the run's activity log (autocode_activity_log).
    caller: str = "agent-step"
    env: dict[str, str] | None = None
    timeout: float | None = None
    # The run this agent started or last named; the default for the calls after it.
    run_dir: Path | None = None
    # Starts a launch's background process (autocode_agent_background.Spawn); tests run it in process.
    spawn: background.Spawn = background.detached
    # Told the run's progress line every few seconds while a call waits for the run (the MCP server's
    # progress notifications); None reports nothing.
    progress: Callable[[str], None] | None = None

    def __post_init__(self):
        self.workspace = Path(self.workspace).expanduser().resolve()
        self.options = tuple(self.options)

    def start(
        self,
        brief: str,
        *,
        workflow: str | None = None,
        mode: str | None = None,
        context: str | None = None,
        wait: float = 0,
        conversation: str | None = None,
        issue: str | None = None,
        requirements_file: str | Path | None = None,
    ) -> dict:
        """Start a run on ``brief``; it works in the background until it needs a person or completes.

        A new run starts as a new chat in the other clients does: with the start flags of the run ``mode``
        the person chose (default: the core's default mode) and of the default place to work, from the
        core's own lists (``modes list --json``, ``worktrees list --json``), passed unchanged.
        """
        if refusal := taskrun.stage_refusal():
            raise StepError(refusal)
        brief, context = with_conversation(brief, conversation, context)
        if issue is not None and (not isinstance(issue, str) or not issue.strip()):
            raise StepError("issue must be a GitHub issue number or URL")
        if workflow is not None and workflow not in WORKFLOWS:
            raise StepError(f"workflow must be one of {', '.join(WORKFLOWS)}, not {workflow!r}")
        if mode is not None and not isinstance(mode, str):
            raise StepError("mode must be a run mode's id")
        req_args: list[str] = []
        if requirements_file is not None:
            if not isinstance(requirements_file, (str, Path)) or not str(requirements_file).strip():
                raise StepError("requirements_file must be a path to a UTF-8 JSON requirements handoff")
            req_path = Path(requirements_file).expanduser().resolve()
            if not req_path.is_file():
                raise StepError(f"requirements file does not exist: {req_path}")
            req_args = ["--requirements-file", str(req_path)]
        context = _context(context)
        wait = _wait(wait)
        # A review the agent asks for (its own change, judged) is the Review only mode, which changes nothing
        # but its findings; the core keeps such a run in the folder, where an uncommitted change under review is.
        mode_args = self._mode_args(mode, reviews=workflow == "review")
        if issue is None and REVIEW_ONLY_FLAG in mode_args:
            brief = taskrun.linked_issues.resolve_review_refs(self.workspace, brief)
        place_flags = ("--in-place", "--build-in-worktree")
        has_place = any(opt in place_flags for opt in (*mode_args, *self.options))
        start_args = [*mode_args, *([] if has_place else self._place_args()), *req_args]
        _call(
            lambda: taskrun.validate_start_options(
                self.workspace,
                brief,
                start_options=(*start_args, *self.options, *(("--workflow", workflow) if workflow else ())),
                agent_context=context,
            )
        )
        run_dir = background.fresh_run_dir(self.workspace)
        self.run_dir = run_dir
        self._launch(
            run_dir,
            {
                "operation": "start",
                "brief": brief,
                "context": context,
                "workflow": workflow,
                "start_args": start_args,
                "issue": issue,
            },
        )
        return self._settled(run_dir, wait)

    def plan(
        self,
        brief: str | None = None,
        *,
        requirements_file: str | Path | None = None,
        export: str | Path | None = None,
        context: str | None = None,
        conversation: str | None = None,
        wait: float = 0,
        run_dir: str | Path | None = None,
    ) -> dict:
        """Start a lean plan-only run (`mode="plan"`), or export an existing run's plan (`export=PATH`)."""
        if export is not None:
            if brief is not None or requirements_file is not None or conversation is not None or context is not None:
                raise StepError(
                    "export reads an existing run's plan and cannot be combined with brief or requirements_file"
                )
            chosen = self._named(run_dir)
            dest = Path(export).expanduser().resolve()
            line = _call(lambda: self._task_run(chosen).export_plan(dest))
            return {"run_dir": str(chosen), "export_path": str(dest), "message": line}
        if brief is None:
            raise StepError("plan requires a brief to start a plan run, or --export PATH to export an existing plan")
        return self.start(
            brief,
            mode="plan",
            requirements_file=requirements_file,
            context=context,
            conversation=conversation,
            wait=wait,
        )

    def status(self, run_dir: str | Path | None = None, *, full: bool = False, wait: float = 0) -> dict:
        """Where the run stands, after up to ``wait`` seconds for its next stop. Reads only.

        ``full`` adds the whole status view.
        """
        wait = _wait(wait)
        return self._settled(self._named(run_dir), wait, full=full)

    def respond(
        self,
        action: str,
        *,
        token: str | None = None,
        question_id: str | None = None,
        text: str | None = None,
        answers: dict[str, str] | None = None,
        context: str | None = None,
        max_seconds: int | None = None,
        max_milestone_seconds: int | None = None,
        run_dir: str | Path | None = None,
        wait: float = 0,
    ) -> dict:
        """Pass on the person's decision, or continue a run that needs none; it then works in the background.

        ``approve_plan`` takes ``needs.token`` and ``answer`` takes ``needs.resolver_token`` (or a stopped
        workflow job's ``needs.job_retry_token`` when ``needs.route`` asks a model question) from the
        view the person decided on; AutoCode refuses a token for anything but that exact plan or request.
        ``revise_plan`` takes the person's requested changes as ``text`` and drafts a revised plan for a
        new approval; ``follow_up`` takes the next change the person asks a finished run for as ``text``.
        ``answer`` takes one answer (``question_id``, ``text``), ``answers`` (question id to the person's
        answer), or both, all under the one token. ``resume`` resumes a resumable intervention or invalid-output
        pause, or extends ``PAUSED_TIME_LIMIT`` / ``PAUSED_MILESTONE_BUDGET`` when given ``max_seconds`` or
        ``max_milestone_seconds`` with ``recovery.token``. ``open_pr`` pushes a done run's branch and opens, or
        updates, its draft pull request: the view's own ``pull_request`` step, when the person asks for it.
        """
        if action not in ACTIONS:
            raise StepError(f"action must be one of {', '.join(ACTIONS)}, not {action!r}")
        if context is not None and action != "follow_up":
            raise StepError("context applies only to start or follow_up")
        if (max_seconds is not None or max_milestone_seconds is not None) and action != "resume":
            raise StepError("max_seconds and max_milestone_seconds apply only to resume")
        if max_seconds is not None and max_milestone_seconds is not None:
            raise StepError("pass at most one of max_seconds or max_milestone_seconds")
        for name, value in (("max_seconds", max_seconds), ("max_milestone_seconds", max_milestone_seconds)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise StepError(f"{name} must be a positive integer")
        context = _context(context)
        wait = _wait(wait)
        run = self._run(run_dir)
        if action in WHILE_WORKING:
            return self._pause(run, now=action == "stop_now", wait=wait)
        if action == "approve_plan":
            # An approval already accepted is answered, not refused, wherever the run has got to (#4378).
            view = _call(run.status)
            already = already_approved(view, token)
            if already is not None:
                summary = self._settled(run.run_dir, wait)
                summary["already_done"] = already
                return summary
            self._refuse_while_working(run.run_dir)
        else:
            self._refuse_while_working(run.run_dir)
            view = _call(run.status)
        if held_elsewhere(view):
            raise StepError(
                f"Another AutoCode process is working on this run ({run.run_dir}); read its status "
                "(with wait) until it stops, then act on that stop"
            )
        refusal = _not_now(
            view,
            action,
            has_time_extension=max_seconds is not None or max_milestone_seconds is not None,
        )
        if refusal:
            raise StepError(refusal)
        if action == "approve_plan":
            stale = stale_approval(view, token)
            if stale:
                raise StepError(stale)
        if action == "open_pr":
            opened = _call(run.open_pull_request)
            summary = self._summary(run, _call(run.status))
            summary["opened"] = {key: opened.get(key) for key in ("url", "opened", "branch", "number", "base")}
            return summary
        if action == "approve_plan":
            if not token:
                raise StepError("approve_plan needs needs.token from the view whose plan the person approved")
            _decide(lambda: run.approve_plan(token))
        elif action in ("revise_plan", "follow_up"):
            if not isinstance(text, str) or not text.strip():
                what = "the changes the person asked for" if action == "revise_plan" else "the person's next request"
                raise StepError(f"{action} needs text: {what}, in their words")
            _decide(
                lambda: (
                    run.feedback(text)
                    if action == "revise_plan"
                    else (run.follow_up(text, agent_context=context) if context is not None else run.follow_up(text))
                )
            )
        elif action == "answer":
            given = _answers(question_id, text, answers)
            if not given or not token:
                raise StepError(
                    "answer needs question_id with the person's answer as text (or answers: each question id with "
                    "the person's answer), and needs.resolver_token (or a stopped job's needs.job_retry_token) "
                    "from the view the person answered"
                )
            if (job_route := _job_route(view.get("needs") or {})) is not None:
                expected_id = job_route.get("question_id") or f"route-{job_route['role']}"
                if set(given) != {expected_id}:
                    raise StepError(
                        f"This stopped job asks only {expected_id} (its model route), not {', '.join(sorted(given))}"
                    )
                answered = _decide(
                    lambda: run.assign_model(job_route["role"], given[expected_id], job_retry_token=token)
                )
                answered_need = answered.get("needs") or {}
                fresh = answered_need.get("job_retry_token") if answered_need.get("kind") == "retry_job" else None
                if not fresh:
                    return self._summary(run, answered)
                self._launch(run.run_dir, {"operation": "retry_job", "job_retry_token": fresh})
                return self._settled(run.run_dir, wait)
            if blocker_id := _blocker_question(view):
                need = view["needs"]
                if token != need["resolver_token"] or set(given) != {blocker_id}:
                    raise StepError("Answer only the current blocker question with the token shown for it.")
                choice = given[blocker_id]
                options = need["questions"][0].get("options")
                if options and choice not in options:
                    raise StepError("Choose one of the options shown for the current blocker.")
                answered = _decide(lambda: run.respond_operational(need["resolver_request_id"], token, choice))
            else:
                answered = _decide(lambda: run.answer_many(given, resolver_token=token))
            if (answered.get("needs") or {}).get("kind") != "continue":
                return self._summary(run, answered)  # the questions left, under a new token, or another stop
        elif action == "resume":
            expected_token = (view.get("recovery") or {}).get("token")
            expected_token = expected_token if isinstance(expected_token, str) and expected_token else None
            operator_blocked = (
                _operator_blocked_time_pause(view)
                if (max_seconds is not None or max_milestone_seconds is not None) and _time_budget_pause(view) is None
                else None
            )
            if (budget_pause := _time_budget_pause(view) or operator_blocked) is not None:
                field_name, flag_name = budget_pause
                other_value = max_milestone_seconds if field_name == "max_seconds" else max_seconds
                chosen = max_seconds if field_name == "max_seconds" else max_milestone_seconds
                pause_name = (view.get("needs") or {}).get("pause_origin") or view.get("status")
                if other_value is not None or chosen is None:
                    raise StepError(
                        f"Resuming {pause_name} requires {flag_name} SECONDS and "
                        f"--expected-recovery-token TOKEN (reads {EXPECTED_RECOVERY_TOKEN_VARIABLE} when '-')"
                    )
                rows = (view.get("needs") or {}).get("command_inputs") or ()
                row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
                minimum, maximum = row.get("minimum"), row.get("maximum")
                if minimum is None and operator_blocked is not None:
                    saved_limit = (((view.get("related_profile") or {}).get("settings") or {}).get("limits") or {}).get(
                        "max_seconds"
                    )
                    elapsed = (view.get("delivery_timing") or {}).get("active_seconds")
                    bound = max(
                        saved_limit
                        if isinstance(saved_limit, (int, float)) and not isinstance(saved_limit, bool)
                        else 0,
                        elapsed if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) else 0,
                    )
                    minimum = int(bound) + 1
                if type(minimum) is int and chosen < minimum:
                    raise StepError(f"{flag_name} must be at least {minimum} seconds, not {chosen}")
                if type(maximum) is int and chosen > maximum:
                    raise StepError(f"{flag_name} must be at most {maximum} seconds, not {chosen}")
                if not token:
                    raise StepError(
                        f"Resuming {pause_name} requires the current recovery token "
                        f"(--expected-recovery-token TOKEN or '-', reading {EXPECTED_RECOVERY_TOKEN_VARIABLE})"
                    )
                if expected_token is not None and token != expected_token:
                    raise StepError(
                        "This recovery token does not match the current saved pause; "
                        "read status again and pass its current token"
                    )
                resume_request: dict[str, Any] = {
                    "operation": "resume",
                    field_name: chosen,
                    "expected_recovery_token": token,
                }
            else:
                if max_seconds is not None or max_milestone_seconds is not None:
                    raise StepError(
                        "max_seconds and max_milestone_seconds apply only when resuming "
                        "PAUSED_TIME_LIMIT or PAUSED_MILESTONE_BUDGET"
                    )
                resumable = _resumable_command(view) or {"retry_report": None, "needs_recovery_token": False}
                if resumable["needs_recovery_token"] and not token:
                    raise StepError(
                        "This pause requires the current recovery token "
                        f"(--expected-recovery-token TOKEN or '-', reading {EXPECTED_RECOVERY_TOKEN_VARIABLE})"
                    )
                if token is not None and expected_token is not None and token != expected_token:
                    raise StepError(
                        "This recovery token does not match the current saved pause; "
                        "read status again and pass its current token"
                    )
                resume_request = {
                    "operation": "resume",
                    **({"retry_report": resumable["retry_report"]} if resumable["retry_report"] else {}),
                    **({"expected_recovery_token": token} if token else {}),
                }
            self._launch(run.run_dir, resume_request)
            return self._settled(run.run_dir, wait)
        self._launch(run.run_dir, {"operation": "advance"})
        return self._settled(run.run_dir, wait)

    def changes(self, run_dir: str | Path | None = None, *, working: bool = False) -> dict:
        """What the run has changed so far, display only: its whole change from the code it saved (the view's
        ``code_checkpoints.all_changes``), or with ``working`` what the running Builder has changed (``working``).

        Reads only, so it is allowed while the run works. ``patch`` is the unified diff, ``changed_files``
        the files it names; ``truncated`` says a long diff was cut.
        """
        run = self._run(run_dir)
        shown = _call(lambda: run.changes(working=working))
        return {"run_dir": str(run.run_dir), **shown}

    def _pause(self, run: TaskRun, *, now: bool, wait: float) -> dict:
        """Take the pause the view offers a working run (``view.pause``, or its ``stop_now``), on the person's word.

        The pause is the view's own named command, checked by the rules every client shares; the run
        stops at the boundary it names, and resuming it is the person's ``resume`` afterwards.
        """
        view = _call(run.status)
        if view.get("done"):
            raise StepError(f"The run has finished ({view.get('status')}); read its evidence, or send a follow_up.")
        explanation = (view.get("explanation") or {}).get("explanation")
        if not view.get("needs") and view.get("pause_category") and not view.get("pause") and explanation:
            raise StepError(explanation)  # a stop that offers no pause: what happened, said by the view
        request_id = f"{self.caller}-pause-{os.urandom(8).hex()}"
        try:
            run.request_pause(request_id, now=now)
        except TaskRunError as error:
            raise StepError(f"{error}; a pause is offered only while the run works: read its status") from None
        return self._settled(run.run_dir, wait)

    def _mode_args(self, mode: str | None, *, reviews: bool = False) -> list[str]:
        """The start flags of the run mode ``mode`` names, or of the core's default mode, unchanged.

        ``reviews`` takes the listed mode that reviews (its start flags hold ``REVIEW_ONLY_FLAG``) instead
        of the default, and refuses any other ``mode``."""
        listed = self._list(["modes", "list", "--json"], "the run modes")
        rows = [row for row in listed.get("modes") or [] if isinstance(row, dict) and isinstance(row.get("id"), str)]
        review_row = next((row for row in rows if REVIEW_ONLY_FLAG in (row.get("start_args") or [])), None)
        chosen = (
            review_row["id"]
            if reviews and mode is None and review_row
            else (mode if mode is not None else listed.get("default"))
        )
        row = next((row for row in rows if row["id"] == chosen), None)
        if row is None:
            ids = ", ".join(f"{row['id']} ({row.get('label') or row['id']})" for row in rows)
            raise StepError(f"mode must be one of {ids}, not {chosen!r}")
        flags = _flags(row.get("start_args"), f"run mode {chosen}")
        if reviews and REVIEW_ONLY_FLAG not in flags:
            review_name = (
                f"{review_row['id']} ({review_row.get('label') or review_row['id']})" if review_row else "review"
            )
            raise StepError(
                f"workflow 'review' runs in mode {review_name}, which changes nothing but its findings; "
                f"it cannot be combined with mode {chosen!r} ({row.get('label') or chosen})"
            )
        return flags

    def _place_args(self) -> list[str]:
        """The start flags of where a new chat in the workspace works: ``worktrees list``'s default place.

        In a Git checkout it is a new worktree and branch of the run's own, so the run never edits the
        person's folder or another run's files; the core decides the place, as for every client, and keeps
        a Review only run in the folder it reviews (autocode_build_worktree.request).
        """
        listed = self._list(["worktrees", "list", "--workspace", str(self.workspace), "--json"], "where a run works")
        wanted = listed.get("default")
        places = [row for row in listed.get("places") or [] if isinstance(row, dict)]
        place = next((row for row in places if row.get("id") == wanted), None)
        if place is None:
            raise StepError(f"could not read where a run works: the list names no {wanted!r} place")
        return _flags(place.get("start_args"), f"place {place.get('id')}")

    def _list(self, words: list[str], what: str) -> dict:
        """One of the core's read-only lists, as JSON."""
        try:
            proc = taskrun.run_process(
                [*taskrun.AUTOCODE, *words],
                env={**os.environ, **self._env()},
                cwd=self.workspace,
                timeout=LIST_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            raise StepError(f"could not read {what}: no answer in {LIST_TIMEOUT_SECONDS} seconds") from None
        try:
            listed = json.loads(proc.stdout) if proc.returncode == 0 else None
        except ValueError:
            listed = None
        if not isinstance(listed, dict):
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["nothing was printed"]
            raise StepError(f"could not read {what}: {detail[0]}")
        return listed

    def evidence(self, run_dir: str | Path | None = None) -> dict:
        """The completed run's canonical evidence report.

        A build's report must still match the workspace (``current``). A job that only reports, such as a
        review (``run.workflow`` in ``REPORTING_WORKFLOWS``, or a legacy report's ``workflow_result``),
        delivers no build to keep current: its authenticated report as recorded is its evidence, as
        ``autocode review-pr`` reads it. A stale report is refused.
        """
        run = self._run(run_dir)
        self._refuse_while_working(run.run_dir)
        report = _call(lambda: run.evidence_report(require_current=False))
        document = report.get("document") or {}
        reported = (
            bool(document.get("workflow_result")) or (document.get("run") or {}).get("workflow") in REPORTING_WORKFLOWS
        )
        if report.get("availability") not in (("current", "recorded") if reported else ("current",)):
            raise StepError(
                "Canonical evidence report is unavailable or not current: "
                + "; ".join(report.get("reasons") or ["Complete/revalidate the owned run first"])
            )
        return {
            "run_dir": str(run.run_dir),
            "availability": report.get("availability"),
            "markdown": report.get("markdown"),
            "markdown_path": report.get("markdown_path"),
            "json_path": report.get("json_path"),
        }

    def verify(
        self,
        check: str | None = None,
        *,
        base: str | None = None,
        producer: str | None = None,
        review: bool = True,
        files: list[str] | None = None,
        goal: str | None = None,
        plan: str | Path | None = None,
        wait: float = 0,
    ) -> dict:
        """Check the change in the workspace with `autocode verify`, or read the check ``check`` names.

        A check is not a run: it plans nothing, edits nothing and asks the person nothing (AGENTS.md,
        "Verify a change" needs no plan). It replays the project's tests on ``base`` (default ``HEAD``) and
        on the change, then has another vendor's model review it: ``producer`` is the tool that wrote the change.
        When ``plan`` names an accepted plan run, the proof engine honors its approved
        ``supersedes`` and ``guard:`` pass-to-pass criteria and the reviewer checks the diff against the plan. It works in a
        process of its own (autocode_agent_check) and the call returns at once, or after up to ``wait``
        seconds, with ``working`` true until it ends; then ``report`` is the check's report, ``outcome`` what it
        could say and ``defects`` its count, None when it could check nothing (``not_checked``). The report's
        ``change`` (base, snapshot, files), ``test_outcome``, ``review_outcome``, ``gaps`` and ``next`` come
        beside them, and ``check_id`` is the name of its saved report, which `autocode verify --show` prints.
        ``producer`` ``person`` says the person wrote the change. ``files`` are the paths you changed, which the
        review reads alone, and ``goal`` is one line of what the change is for. Reading a check takes only its
        id and ``wait``.
        """
        wait = _wait(wait)
        if check is not None:
            if base is not None or producer is not None or not review or files or goal or plan is not None:
                raise StepError(
                    "check reads a check already started; base, producer and review are for a new one, "
                    "and so are files, goal and plan"
                )
        else:
            if refusal := taskrun.stage_refusal():
                raise StepError(refusal)
            if base is not None and (not isinstance(base, str) or not base.strip() or base.startswith("-")):
                raise StepError("base must be a Git revision")
            if producer is not None and producer not in PRODUCERS:
                raise StepError(f"producer must be one of {', '.join(PRODUCERS)}, not {producer!r}")
            plan_args: list[str] = []
            if plan is not None:
                if not isinstance(plan, (str, Path)) or not str(plan).strip():
                    raise StepError("plan must be a path to an accepted plan run directory")
                raw_plan = Path(plan).expanduser()
                if raw_plan.is_symlink() or (raw_plan.parent != raw_plan and raw_plan.parent.is_symlink()):
                    raise StepError(f"refusing symlinked plan path: {raw_plan}")
                plan_args = ["--plan", str(raw_plan.resolve())]
            command = [*taskrun.AUTOCODE, "verify", "--workspace", str(self.workspace), "--json"]
            command += [*(("--base", base) if base else ()), *(("--producer", producer) if producer else ())]
            command += [] if review else ["--no-review"]
            command += [*(("--files", *(f"./{f}" if f.startswith("-") else f for f in files)) if files else ())]
            command += [*(("--goal=" + goal,) if goal and goal.startswith("-") else ("--goal", goal) if goal else ())]
            command += plan_args
            try:
                check = agent_check.start(self.workspace, command, {**os.environ, **self._env()}, self.spawn)
            except OSError as error:
                raise StepError(f"could not start the check: {error}") from None
        report_to = self.progress
        tick = (lambda: report_to("Checking the change")) if report_to is not None else None
        try:
            found = agent_check.wait(self.workspace, check, wait, tick=tick)
        except agent_check.CheckError as error:
            raise StepError(str(error)) from None
        report = found["report"]
        return {
            "check": found["check"],
            "working": found["state"] == "working",
            "state": found["state"],
            # A check that could look at nothing reports no count, so "0 defects" never stands for it (#4362).
            "defects": report.get("defects") if report and report.get("outcome") != "not_checked" else None,
            "outcome": report.get("outcome") if report else None,
            "review_ran": (
                bool(report["review_ran"])
                if report and "review_ran" in report
                else bool((report.get("review") or {}).get("verdict"))
                if report
                else None
            ),
            "test_outcome": report.get("test_outcome") if report else None,
            "review_outcome": report.get("review_outcome") if report else None,
            "gaps": report.get("gaps") if report else None,
            "change": report.get("change") if report else None,
            "check_id": (report.get("change") or {}).get("check_id") if report else None,
            "next": report.get("next") if report else None,
            "report": report,
            "error": found["error"],
        }

    def runs(self, show: str = "active") -> dict:
        """The runs of every project the person has used AutoCode in, as `autocode runs --all --json` prints them.

        Reads only. ``show`` is ``active`` (waiting on the person or still working), ``needs`` (waiting on
        the person) or ``all`` (settled and unreadable runs too); ``counts`` always covers every run. A run
        of another project is the person's to act on there: its row names the workspace and the command.
        """
        if show not in SHOWN:
            raise StepError(f"show must be one of {', '.join(SHOWN)}, not {show!r}")
        argv = [*taskrun.AUTOCODE, "runs", "--all", "--json", *SHOWN[show]]
        try:
            proc = taskrun.run_process(
                argv, env={**os.environ, **self._env()}, cwd=self.workspace, timeout=RUNS_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired:
            raise StepError(f"could not list the runs: no answer in {RUNS_TIMEOUT_SECONDS} seconds") from None
        try:
            listed = json.loads(proc.stdout) if proc.returncode == 0 else None
        except ValueError:
            listed = None
        if not isinstance(listed, dict) or not isinstance(listed.get("runs"), list):
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["no listing was printed"]
            raise StepError(f"could not list the runs: {detail[0]}")
        return listed

    def _named(self, run_dir: str | Path | None) -> Path:
        """The run a call means: a saved run, or one this step is still starting in the background.

        A start whose background work ended before it saved a run is named too, so its status says why: the
        start had returned ``working`` and exit 0, and its error was only in the step's records (a Codex
        sandbox that stopped the worker supervising its processes), while ``status`` said "is not a run" or,
        with no run named, showed the workspace's earlier run as if nothing had happened."""
        chosen = run_dir or self.run_dir
        if chosen is not None:
            named = Path(chosen).expanduser().resolve()
            if not self._saved(named):
                launch = background.state(self.workspace, named) or {}
                if launch.get("operation") != "start":
                    raise StepError(f"{named} is not a run in {self.workspace}")
                if launch.get("state") != "working" and not self._saved(named):
                    raise self._start_failure(named, launch)
        else:
            if (failed := self._failed_start()) is not None:
                raise self._start_failure(failed, background.state(self.workspace, failed) or {})
            runs = list(
                dict.fromkeys(path.resolve() for path in (*TaskRun.workspace_runs(self.workspace), *self._starting()))
            )
            if not runs:
                raise StepError(f"{self.workspace} has no AutoCode run yet; start one")
            if len(runs) > 1:
                how = "run_dir" if self.caller == "mcp" else "--run-dir RUN"
                raise StepError(
                    f"name the run with {how}: {self.workspace} has {len(runs)} runs ({', '.join(map(str, runs))})"
                )
            named = runs[0]
        self.run_dir = named
        return named

    @staticmethod
    def _start_failure(run_dir: Path, launch: dict) -> StepError:
        return StepError(f"The run did not start ({run_dir}): {launch.get('error') or 'no run was saved'}")

    def _failed_start(self) -> Path | None:
        """The workspace's latest launch when it was a start whose work ended before saving a run, else None."""
        launched = background.launched_runs(self.workspace)
        if not launched:
            return None
        latest = launched[-1].resolve()
        launch = background.state(self.workspace, latest) or {}
        if launch.get("operation") != "start" or launch.get("state") in (None, "working") or self._saved(latest):
            return None
        # A run saved since (another client's start, or an older run taken further) is newer news.
        asked = background.requested_at(self.workspace, latest)
        if asked is None:
            return None
        try:
            if any(
                Path(run).stat().st_mtime > asked for run in TaskRun.workspace_runs(self.workspace, include_moved=True)
            ):
                return None
        except OSError:
            return None
        return latest

    def _starting(self) -> list[Path]:
        return [
            run_dir
            for run_dir in background.launched_runs(self.workspace)
            if not self._saved(run_dir) and (background.state(self.workspace, run_dir) or {}).get("state") == "working"
        ]

    def _run(self, run_dir: str | Path | None) -> TaskRun:
        named = self._named(run_dir)
        if not self._saved(named):
            self._refuse_while_working(named)
            raise StepError(f"{named} is not a run in {self.workspace}")
        return self._task_run(named)

    def _saved(self, run_dir: Path) -> bool:
        return run_dir.resolve() in set(TaskRun.workspace_runs(self.workspace, include_moved=True))

    def _task_run(self, run_dir: Path) -> TaskRun:
        return TaskRun(TaskRun.run_workspace(self.workspace, run_dir), run_dir, env=self._env(), timeout=self.timeout)

    def _refuse_while_working(self, run_dir: Path) -> None:
        if (background.state(self.workspace, run_dir) or {}).get("state") == "working":
            raise StepError(
                f"The run is still working in the background ({run_dir}); read its status "
                "(with wait) until it stops, then act on that stop"
            )

    def _launch(self, run_dir: Path, request: dict) -> None:
        """Hand the work to the run's next stop to a background process (autocode_agent_background)."""
        request = {**request, "options": list(self.options), "caller": self.caller, "timeout": self.timeout}
        environment = {**os.environ, **self._env()}
        argv = [sys.executable, str(Path(__file__).resolve()), DRIVE_FLAG]
        try:
            background.launch(self.workspace, run_dir, request, argv, environment, self.spawn)
        except OSError as error:
            raise StepError(f"could not start the run's background work: {error}") from None

    def _settled(self, run_dir: Path, wait: float, *, full: bool = False) -> dict:
        """The summary, after up to ``wait`` seconds for the background work on ``run_dir`` to reach a stop."""
        tick = (lambda: self._report(run_dir)) if self.progress is not None else None
        launched = background.wait(self.workspace, run_dir, wait, tick=tick)
        working = (launched or {}).get("state") == "working"
        if not self._saved(run_dir):
            if working:  # a start whose run is not saved yet
                summary: dict[str, Any] = {"run_dir": str(run_dir), **dict.fromkeys(SUMMARY_FIELDS)}
                summary.update(
                    progress="Starting",
                    explanation=None,
                    working=True,
                    background=launched,
                    token=None,
                    token_variable=None,
                )
                return summary
            raise StepError(f"The run did not start: {(launched or {}).get('error') or 'no run was saved'}")
        run = self._task_run(run_dir)
        view = _call(run.status)
        # A controller another process started (the person's terminal, another client) holds the run too (#4446).
        summary = self._summary(run, view, full=full, working=working or held_elsewhere(view))
        summary["background"] = launched
        return summary

    def _report(self, run_dir: Path) -> None:
        """Tell ``progress`` where the working run stands: its progress line, read from the status view."""
        line = "Starting"
        if self._saved(run_dir):
            try:
                view = self._task_run(run_dir).status()
            except TaskRunError:
                line = "Working"  # a read that failed while the run works; the next one may not
            else:
                line = (view.get("progress") or {}).get("line") or view.get("status") or "Working"
        if self.progress is not None:
            self.progress(line)

    def _env(self) -> dict[str, str]:
        return {**(self.env or {}), "AUTOCODE_CALLER": self.caller}

    def _summary(self, run: TaskRun, view: dict, *, full: bool = False, working: bool = False) -> dict:
        summary: dict[str, Any] = {"run_dir": str(run.run_dir)}
        summary.update((name, view.get(name)) for name in SUMMARY_FIELDS)
        summary["progress"] = (view.get("progress") or {}).get("line")
        summary["explanation"] = (view.get("explanation") or {}).get("explanation")
        # True while the background work goes on: the view's stop fields are not a stop to act on yet.
        summary["working"] = working
        if held_elsewhere(view):
            summary["needs"] = None  # nothing to take while another controller holds the run (#4446)
        # The token the current stop's step takes, under one name whatever the stop (#4317): approve takes the
        # plan's needs.token, answer takes needs.resolver_token (or needs.job_retry_token when a stopped workflow
        # job asks needs.route, #4523). token_variable is where '-' reads it from.
        need = view.get("needs") or {}
        resumable = _resumable_command(view)
        recovery_token = (view.get("recovery") or {}).get("token")
        recovery_token = recovery_token if isinstance(recovery_token, str) and recovery_token else None
        token, variable = (
            (need.get("token"), APPROVE_TOKEN_VARIABLE)
            if need.get("kind") == "approve_plan"
            else (recovery_token, EXPECTED_RECOVERY_TOKEN_VARIABLE)
            if _time_budget_pause(view) is not None
            else (need.get("resolver_token"), RESOLVER_TOKEN_VARIABLE)
            if need.get("kind") == "answer"
            else (need.get("job_retry_token"), JOB_RETRY_TOKEN_VARIABLE)
            if _job_route(need)
            else (recovery_token, EXPECTED_RECOVERY_TOKEN_VARIABLE)
            if resumable and resumable["needs_recovery_token"]
            else (None, None)
        )
        summary.update(token=token or None, token_variable=variable if token else None)
        if working:
            # The saved run reads as a checkpoint nothing runs until its next_command, because the background
            # process has not picked it up yet; that command would start a second controller (#4302).
            summary.update(next_command=None, explanation=WORKING_EXPLANATION, token=None, token_variable=None)
        if not working and (view.get("needs") or {}).get("kind") == "approve_plan":
            # Displaying the brief binds the plan to its token; the person reads the plan's own terms (#4363).
            brief = None if taskrun.stage_refusal() else _call(run.show_goal)
            plan = person_plan(view, run) or brief
            if plan is not None:
                summary["plan"] = plan
        if full:
            summary["view"] = _bounded_view(view)
        return summary


def _bounded_view(view: dict) -> dict:
    """Copy ``view`` without large per-API-request diagnostic arrays and redundant chat tails."""
    bounded = dict(view)
    usage = bounded.get("usage")
    if isinstance(usage, dict):
        accounting = usage.get("accounting")
        if isinstance(accounting, dict) and isinstance(accounting.get("attempts"), list):
            attempts = [
                {key: value for key, value in row.items() if key != "requests"} if isinstance(row, dict) else row
                for row in accounting["attempts"]
            ]
            bounded["usage"] = {**usage, "accounting": {**accounting, "attempts": attempts}}
    request_context = bounded.get("request_context")
    if isinstance(request_context, dict):
        updated_rc = dict(request_context)
        for slot in ("last", "last_completed_stage"):
            entry = updated_rc.get(slot)
            if (
                isinstance(entry, dict)
                and isinstance(entry.get("accounting"), dict)
                and "requests" in entry["accounting"]
            ):
                acct = {key: value for key, value in entry["accounting"].items() if key != "requests"}
                updated_rc[slot] = {**entry, "accounting": acct}
        bounded["request_context"] = updated_rc
    chat = bounded.get("chat")
    if isinstance(chat, dict) and ("log" in chat or "activity" in chat):
        bounded["chat"] = {key: value for key, value in chat.items() if key not in ("log", "activity")}
    return bounded


def person_plan(view: dict, run: TaskRun) -> str | None:
    """The plan waiting for approval as the person reads it: the view's ``displayed_plan.review_markdown``.

    It is the plan's complete terms (what is delivered, the criteria and the tests that prove them, the tests
    it replaces, scope and limits) without the runner's records. ``--show-goal`` also prints the run
    directory, request ids, call counts, file hashes and a contract diff (26 KB on one small plan), so no
    agent showed it as it was, and the person approved the agent's paraphrase (#4363). That brief stays in
    ``status --full`` and ``--show-goal``. None when the view has no displayed plan for this token."""
    need = view.get("needs") or {}
    for current in (view, None):
        if current is None:
            try:
                current = run.status()
            except TaskRunError:
                return None
        shown = current.get("displayed_plan") or {}
        if shown.get("review_markdown") and shown.get("token") == need.get("token"):
            text = str(shown["review_markdown"])
            other = shown.get("other_open_work_note")
            if other:
                text += f"\n\n{other}"
            review = current.get("plan_review") or {}
            blocking = review.get("blocking") or []
            if review.get("verdict") == "unresolved" and blocking:
                by_id = {
                    row.get("id"): str(row.get("concern") or row.get("requested_change") or "").strip()
                    for row in review.get("concerns") or ()
                    if isinstance(row, dict)
                }
                notes = [f"- **[{cid}]** {by_id.get(cid) or 'Open reviewer concern'}" for cid in blocking]
                text += (
                    "\n\n## Open Plan Reviewer concerns (review cap reached)\n\n"
                    "You can accept this plan as-is, ask to revise it, or stop:\n\n" + "\n".join(notes)
                )
            return text
    return None


def with_conversation(brief: Any, conversation: Any = None, context: Any = None) -> tuple[str, Any]:
    """The brief and the context a run starts on. Without a conversation, both as given. With one (each message
    starting ``Person:`` or ``Agent:`` on its own line), the person's messages join the brief under
    ``PERSON_HEADER`` and the whole conversation joins the context under ``CONVERSATION_HEADER``."""
    if not isinstance(brief, str) or not brief.strip():
        raise StepError("start needs the request: what to build, fix, review, design or discuss")
    if conversation is None or (isinstance(conversation, str) and not conversation.strip()):
        return brief, context
    if not isinstance(conversation, str):
        raise StepError("conversation must be the conversation's text, each message as it was written")
    messages: list[list[str]] = []
    for line in conversation.strip().splitlines():
        speaker = next((name for name in SPEAKERS if line.lstrip().startswith(name)), None)
        if speaker is not None:
            messages.append([speaker, line.lstrip()[len(speaker) :].strip()])
        elif messages:
            messages[-1][1] += "\n" + line
        else:
            raise StepError("each message of the conversation starts Person: or Agent: on its own line")
    person = [text.strip() for speaker, text in messages if speaker == "Person:" and text.strip()]
    if not person:
        raise StepError("the conversation has none of the person's messages (lines starting Person:)")
    said = "\n".join(f"Person: {text}" for text in person)
    whole = f"{CONVERSATION_HEADER}\n\n{conversation.strip()}"
    joined = f"{context.rstrip()}\n\n{whole}" if isinstance(context, str) and context.strip() else whole
    return f"{brief.rstrip()}\n\n{PERSON_HEADER}\n\n{said}\n", joined


def _answers(question_id, text, answers) -> dict[str, str]:
    """The person's answers, by question id: ``question_id`` with ``text``, and each of ``answers``; {} if malformed."""
    given: dict[str, str] = {}
    if question_id is not None or text is not None:
        if not isinstance(question_id, str) or not question_id or not isinstance(text, str) or not text.strip():
            return {}
        given[question_id] = text
    if answers is not None:
        if not isinstance(answers, dict) or not answers:
            return {}
        for key, value in answers.items():
            if not isinstance(key, str) or not key or not isinstance(value, str) or not value.strip():
                return {}
            if given.get(key, value) != value:
                return {}  # two different answers to one question
            given[key] = value
    return given


def _job_route(need: dict) -> dict | None:
    """A stopped workflow job's model question (``needs.kind`` ``retry_job`` with ``route``), else None."""
    route = need.get("route") if need.get("kind") == "retry_job" and need.get("job_retry_token") else None
    return route if isinstance(route, dict) and isinstance(route.get("role"), str) and route["role"] else None


def _time_budget_pause(view: dict) -> tuple[str, str] | None:
    """``(field, flag)`` when ``view`` holds a run or milestone active-time limit pause, else None."""
    need = view.get("needs") or {}
    if (
        view.get("done")
        or not need
        or need.get("new_run_required")
        or need.get("edit_required")
        or need.get("resume_unavailable")
        or need.get("abandon_stage")
        or need.get("route")
    ):
        return None
    pause = need.get("pause_origin") if need.get("resolver_scope") == "operational_exhaustion" else view.get("status")
    if pause not in TIME_BUDGET_FLAGS and view.get("status") in TIME_BUDGET_FLAGS:
        pause = view.get("status")
    return TIME_BUDGET_FLAGS.get(pause) if isinstance(pause, str) else None


def _operator_blocked_time_pause(view: dict) -> tuple[str, str] | None:
    """``("max_seconds", "--max-seconds")`` when an exhausted default ``PAUSED_TIME_LIMIT`` holds a recovery token."""
    recovery = view.get("recovery") or {}
    if (
        view.get("done")
        or view.get("needs")
        or view.get("status") != "PAUSED_TIME_LIMIT"
        or recovery.get("category") != "blocked"
        or not isinstance(recovery.get("token"), str)
        or not recovery.get("token")
    ):
        return None
    return TIME_BUDGET_FLAGS["PAUSED_TIME_LIMIT"]


def _resumable_command(view: dict) -> dict[str, Any] | None:
    """Resume kwargs when ``view`` is a resumable requested, intervention or invalid-output pause, else None."""
    need = view.get("needs") or {}
    if (
        view.get("done")
        or need.get("kind") != "resume"
        or need.get("new_run_required")
        or need.get("edit_required")
        or need.get("resume_unavailable")
        or need.get("abandon_stage")
    ):
        return None
    if need.get("confirmation_required") is False:
        command = view.get("next_command")
        needs_token = isinstance(command, str) and "--expected-recovery-token" in command
        return {"retry_report": None, "needs_recovery_token": needs_token}
    if view.get("status") not in ("PAUSED_INTERVENTION", "PAUSED_INVALID_OUTPUT"):
        return None
    command = view.get("next_command")
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    while words and words[0] != "autocode" and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words.pop(0)
    if words[:1] != ["autocode"]:
        return None
    argv = words[1:]
    for flag in ("--run-dir", "--workspace"):
        if flag in argv:
            idx = argv.index(flag)
            if idx + 1 >= len(argv):
                return None
            del argv[idx : idx + 2]
    needs_token = False
    if argv[-2:] == ["--expected-recovery-token", "-"]:
        needs_token = True
        argv = argv[:-2]
    if argv == ["--resume-paused"]:
        return {"retry_report": None, "needs_recovery_token": needs_token}
    if (
        view.get("status") == "PAUSED_INVALID_OUTPUT"
        and len(argv) == 3
        and argv[:2] == ["--resume-paused", "--retry-report"]
        and argv[2]
    ):
        return {"retry_report": argv[2], "needs_recovery_token": needs_token}
    return None


def _revises_plan(view: dict) -> bool:
    """Whether ``view`` offers ``revise_plan``: a plan waiting for approval, or a stop whose chat input
    offers ``--feedback`` to revise the plan (#4496)."""
    need = view.get("needs") or {}
    kind = need.get("kind")
    if kind == "approve_plan":
        return True
    if kind in ("answer", "continue") or (kind == "resume" and need.get("confirmation_required") is False):
        return False
    offered = (view.get("chat") or {}).get("input") or {}
    return offered.get("kind") == "feedback" and bool(offered.get("next_command"))


def _blocker_question(view: dict) -> str | None:
    """The single published human blocker whose answer is corrective information."""
    need = view.get("needs") or {}
    questions = need.get("questions") or []
    if (
        view.get("status") == "WAITING_FOR_USER"
        and need.get("kind") == "answer"
        and need.get("resolver_scope") == "blocker"
        and need.get("request_kind") == "blocker"
        and not need.get("route")
        and need.get("resolver_request_id")
        and need.get("resolver_token")
        and len(questions) == 1
    ):
        return questions[0].get("id")
    return None


def _stop_hint(view: dict) -> str:
    """How the current stop is taken, for every refusal (one wording, #4378).

    A stop the agent takes on the person's word (a plan to approve, a question that is not an operational
    request, a pause the person asked for) names the step and the MCP ``autocode_respond`` action, never the
    view's next_command, a token or a flag: a client never shows a person an internal command to type
    (AGENTS.md). A stop that is the person's to run in a terminal names next_command as the view wrote it. A
    stopped run that needs nothing named is explained by the view itself."""
    need = view.get("needs") or {}
    kind = need.get("kind")
    command = view.get("next_command")
    if not need:
        return (view.get("explanation") or {}).get("explanation") or "Show them the status."
    if kind == "approve_plan":
        return (
            "Show them the status; their approval goes in with the `approve` step and their changes to the plan "
            "with the `revise` step (the MCP `autocode_respond` actions approve_plan and revise_plan)."
        )
    if (
        kind == "answer"
        and (need.get("resolver_scope") not in OPERATIONAL_SCOPES or need.get("route") or _blocker_question(view))
    ) or _job_route(need):
        return (
            "Show them the status; their answer goes in with the `answer` step "
            "(the MCP `autocode_respond` action answer)."
        )
    if _resumable_command(view) is not None or _time_budget_pause(view) is not None:
        return (
            "Show them the status; resuming goes in with the `resume` step on their word "
            "(the MCP `autocode_respond` action resume)."
        )
    if kind == "continue":
        return (
            "It needs nothing from anyone: the `continue` step (the MCP `autocode_respond` action continue) takes it."
        )
    return "Show them the status" + (f" and the command they run: {command}" if command else ".")


def _not_now(view: dict, action: str, *, has_time_extension: bool = False) -> str | None:
    """Why ``action`` is not this stop's, or None when it is."""
    need = view.get("needs") or {}
    kind = need.get("kind")
    if view.get("done"):
        if action in ("open_pr", "follow_up"):
            return None  # the step itself says why it offers none (not on its own branch, no GitHub remote)
        return f"The run has finished ({view.get('status')}); read its evidence, or send a follow_up."
    if action == "revise_plan" and _revises_plan(view):
        return None
    if action == "resume" and has_time_extension and _operator_blocked_time_pause(view) is not None:
        return None
    explanation = (view.get("explanation") or {}).get("explanation")
    if not need and explanation:
        # A stopped run that needs nothing named says what happened, never "the person's to decide" (#4378).
        return explanation
    if action in ("open_pr", "follow_up"):
        return f"{action} is for a finished run; this one is still in progress: {_stop_hint(view)}"
    if action == "resume":
        if _time_budget_pause(view) is not None or _resumable_command(view) is not None:
            return None
        if kind == "resume":
            return f"This pause needs the person to settle its cause before it resumes. {_stop_hint(view)}"
    if (
        action != "revise_plan"
        and kind == action
        and not (
            # A route question (a stopped model's ``route``) is answered with --answer, as docs/task-run.md says:
            # the person's model choice, bound to the token they were shown, is relayed like a plan approval
            # (#4466). A published blocker uses its separate response command below.
            kind == "answer" and need.get("resolver_scope") in OPERATIONAL_SCOPES and not need.get("route")
        )
    ):
        return None
    if action == "answer" and (_job_route(need) or _blocker_question(view)):
        return None
    if action == "answer" and view.get("status") == "RESOLVER_PENDING":
        # #4399: a binding refresh can project RESOLVER_PENDING/continue while the caller holds the
        # displayed question token; let core's atomic rebind_stale decide instead of dropping answers.
        return None
    if kind == "continue":
        return "The run needs nothing from anyone: continue it."
    shown = f"{view.get('pause_category_label') or 'a stop'} ({view.get('status')}, needs {kind})"
    return f"The run is waiting on {shown}, which is the person's to decide. {_stop_hint(view)}"


def _revision(token: Any) -> int | None:
    """The plan revision a token's ``rN:`` prefix names (every plan token the core writes has one), else None."""
    match = re.match(r"r(\d+):", token) if isinstance(token, str) else None
    return int(match.group(1)) if match else None


def already_approved(view: dict, token: str | None) -> dict | None:
    """``already_done`` when ``token`` is, whole, the token of the plan in force (``approved_contract.token``)."""
    approved = view.get("approved_contract")
    if not token or not isinstance(approved, dict) or approved.get("token") != token:
        return None
    return {"action": "approve_plan", "revision": approved.get("revision"), "approved_at": approved.get("approved_at")}


def stale_approval(view: dict, token: str | None) -> str | None:
    """Why a plan waiting for approval is not approved with ``token``: it is not the plan's own token."""
    need = view.get("needs") or {}
    if need.get("kind") != "approve_plan" or not token or token == need.get("token"):
        return None
    current, given = _revision(need.get("token")), _revision(token)
    now = f"r{current}" if current is not None else "the current version"
    show = "Show the person the current plan (`status`) and pass on their approval of that one."
    if current is not None and given is not None and given < current:
        return (
            f"This approval was for an earlier version of the plan (r{given}); the plan was revised since "
            f"(it is now {now}). {show}"
        )
    named = f" (it names r{given})" if given is not None else ""
    return f"This approval token is not the one of the plan waiting for approval ({now}){named}. {show}"


def _flags(words: Any, what: str) -> list[str]:
    """A listed row's ``start_args``: flags only, since a bare word would be read as a task or a value."""
    if not isinstance(words, list) or not all(isinstance(word, str) and word.startswith("--") for word in words):
        raise StepError(f"could not read the start flags of {what}: {words!r}")
    return list(words)


def drive(request_path: Path) -> int:
    """A launch's background process: start or advance the run to its next stop, and record how it ended."""
    request = background.read_request(request_path)
    workspace, run_dir = Path(request["workspace"]), Path(request["run_dir"])
    step = AgentStep(workspace, tuple(request.get("options") or ()), caller=request.get("caller") or "agent-step")
    step.timeout = request.get("timeout")
    try:
        if request.get("operation") == "start":
            workflow = request.get("workflow")
            start_args = tuple(request.get("start_args") or ())
            reviews = workflow == "review" or REVIEW_ONLY_FLAG in start_args
            brief = request["brief"]
            if issue := request.get("issue"):
                brief = (
                    taskrun.issue_brief(workspace, issue, brief, review=True)
                    if reviews
                    else taskrun.issue_brief(workspace, issue, brief)
                )
            elif reviews:
                brief = taskrun.linked_issues.resolve_review_refs(workspace, brief)
            run = TaskRun.start(
                workspace,
                brief,
                start_options=(
                    *(request.get("start_args") or ()),
                    *step.options,
                    *(("--workflow", workflow) if workflow else ()),
                ),
                agent_context=request.get("context"),
                env=step._env(),
                timeout=step.timeout,
                run_dir=run_dir,
            )
        else:
            run = step._task_run(run_dir)
            if request.get("operation") == "resume":
                resume_kwargs = {
                    key: request[key]
                    for key in ("max_seconds", "max_milestone_seconds", "expected_recovery_token", "retry_report")
                    if request.get(key) is not None
                }
                run.resume_paused(**resume_kwargs)
            elif request.get("operation") == "retry_job":
                run.retry_job(request["job_retry_token"])
        run.advance_until_input()
        outcome = {"state": "stopped"}
    except TaskRunError as error:
        outcome = {"state": "failed", "error": str(error)}
    except Exception as error:  # recorded, so status reports it instead of a lost launch
        outcome = {"state": "failed", "error": f"{type(error).__name__}: {error}"}
    background.finish(request, outcome)
    return 0 if outcome["state"] == "stopped" else 1


def in_process(argv: list[str], env: dict[str, str], log: Path) -> None:
    """A Spawn that runs the launch, or a check's command, here and now: for tests."""
    if Path(argv[-2]).name == Path(agent_check.__file__).name:
        agent_check.run(Path(argv[-1]))
    else:
        drive(Path(argv[-1]))
    return None


def _wait(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MAX_WAIT_SECONDS:
        raise StepError(f"wait must be a number of seconds from 0 to {MAX_WAIT_SECONDS}")
    return float(value)


# The run's own refusal while another AutoCode process still holds it (autocode_legacy_process.LegacyProcessBusy).
# It is a check before anything is written, so the same call may be made again.
def held_elsewhere(view: dict) -> bool:
    """Whether a live controller this step did not start holds the run: the core's own ownership answer (#4446).

    The view's ``controller`` is the core's fresh inspection of the run's controller receipt and run lock
    (autocode_controller_owner.inspect): ``running`` names a live, birth-bound controller and ``busy`` a held
    run or checkout lock. Who launched it does not matter. An agent polling status then waits, as it does for
    its own background work, instead of reading the saved stop and offering its resume.
    """
    controller = view.get("controller") if isinstance(view, dict) else None
    if not isinstance(controller, dict) or view.get("done"):
        return False
    if controller.get("kind") == "busy":
        return True
    pid = ((controller.get("receipt") or {}).get("identity") or {}).get("pid")
    return controller.get("kind") == "running" and controller.get("alive") is True and pid != os.getpid()


BUSY_REFUSAL = "is active; leave it untouched"
# How long a decision waits for a controller that is still exiting at the boundary it saved (#4330).
BUSY_GRACE_SECONDS = 20.0
BUSY_POLL_SECONDS = 0.5


def _call(function: Callable[[], Any]) -> Any:
    try:
        return function()
    except TaskRunError as error:
        raise StepError(str(error)) from None


def _decide(function: Callable[[], Any], *, sleep: Callable[[float], None] | None = None) -> Any:
    """``_call`` for a person's decision, which waits out a controller still exiting at the stop it saved.

    The status view shows the stop as soon as the controller saves it, a moment before that process ends; a
    decision passed on in that moment was refused with "Existing run process N is active" and the agent read
    the run as stuck (#4330). The refusal comes before anything is written, so the call is made again until
    the process has gone, for a bounded time; a process that stays is refused as before."""
    pause = sleep or time.sleep
    deadline = time.monotonic() + BUSY_GRACE_SECONDS
    while True:
        try:
            return function()
        except TaskRunError as error:
            if BUSY_REFUSAL not in str(error) or time.monotonic() >= deadline:
                raise StepError(str(error)) from None
        pause(BUSY_POLL_SECONDS)


def _token(value: str, *variables: str) -> str:
    if value != "-":
        return value
    token = next((found for name in variables if (found := os.environ.get(name, ""))), "")
    if not token and sys.stdin is not None and not sys.stdin.isatty():
        token = sys.stdin.read().strip()
    if not token:
        names = " or ".join(variables)
        raise StepError(f"'-' reads the token from {names}, which is not set")
    return token


def _context(value: str | None, *, flag: str = "context") -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise StepError(f"{flag} must contain non-whitespace UTF-8 text")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise StepError(f"{flag} must contain valid UTF-8 text") from None
    if len(value) > MAX_CONTEXT_CHARS:
        raise StepError(f"{flag} exceeds {MAX_CONTEXT_CHARS} characters; summarize the relevant findings and repro")
    return value


def _read_context(text: str | None, path: Path | None, *, brief_stdin: bool = False) -> str | None:
    if text is not None and path is not None:
        raise StepError("--context and --context-file cannot be combined")
    if brief_stdin and text == "-":
        raise StepError("brief '-' and --context '-' cannot both read standard input")
    if path is not None:
        try:
            raw = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeError) as error:
            raise StepError(f"cannot read --context-file: {error}") from None
        return _context(raw, flag="--context-file")
    if text == "-":
        return _context(sys.stdin.read(), flag="--context")
    return _context(text, flag="--context")


def _add_context_options(subparser: argparse.ArgumentParser) -> None:
    group = subparser.add_mutually_exclusive_group()
    group.add_argument(
        "--context",
        help="non-authoritative investigation context from the outer coding session; '-' reads standard input",
    )
    group.add_argument(
        "--context-file", type=Path, help="read outer-session investigation context from this UTF-8 file"
    )


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        prog="autocode agent-step",
        description="Start, read, answer and report on an AutoCode run from another coding agent. "
        "Prints one JSON summary (docs/agent-step.md).",
        allow_abbrev=False,
    )
    command.add_argument("--workspace", default=".", help="the repository the run works in (default: here)")
    command.add_argument("--run-dir", help="the run to act on (default: the workspace's only run)")
    # The same two options are taken after the step's name too (`status --run-dir RUN`), where an agent told
    # to "add --run-dir" puts them; there they were refused as unrecognized arguments. SUPPRESS keeps a step
    # that does not name them from replacing what was given before the step's name.
    where = argparse.ArgumentParser(add_help=False)
    where.add_argument("--workspace", default=argparse.SUPPRESS, help="the repository the run works in")
    where.add_argument("--run-dir", default=argparse.SUPPRESS, help="the run to act on")
    steps = command.add_subparsers(dest="step", required=True)
    # `runs` lists every project's runs, so it names no run: only the workspace its read starts from.
    workspace_only = argparse.ArgumentParser(add_help=False)
    workspace_only.add_argument("--workspace", default=argparse.SUPPRESS, help="the repository to start from")

    def step(name: str, **kwargs) -> argparse.ArgumentParser:
        return steps.add_parser(name, parents=[where], **kwargs)

    start = step("start", help="start a run; engine, model and budget flags follow --")
    start.add_argument("brief", help="the request; '-' reads it from standard input")
    start.add_argument("--issue", help="issue number or URL in the workspace origin repository")
    start.add_argument(
        "--workflow", choices=WORKFLOWS, help="name the kind of job instead of having Requirements name it"
    )
    start.add_argument(
        "--conversation",
        metavar="FILE",
        help="the conversation that led to the request, each message as written; '-' reads it from standard input",
    )
    start.add_argument(
        "--mode",
        metavar="ID",
        help="the run mode the person chose, by its `autocode modes list` id (default: its default)",
    )
    start.add_argument(
        "--requirements-file",
        metavar="PATH",
        help="validated JSON requirements handoff gathered by an outer agent (skips AutoCode's Requirements stage)",
    )
    _add_context_options(start)
    plan = step("plan", help="start a lean plan-only run, or export an existing run's plan; engine flags follow --")
    plan.add_argument("brief", nargs="?", help="the request; '-' reads it from standard input (omit with --export)")
    plan.add_argument(
        "--requirements-file",
        metavar="PATH",
        help="validated JSON requirements handoff gathered by an outer agent (skips AutoCode's Requirements stage)",
    )
    plan.add_argument(
        "--conversation",
        metavar="FILE",
        help="the conversation that led to the request, each message as written; '-' reads it from standard input",
    )
    plan.add_argument(
        "--export",
        metavar="PATH",
        help="export the run's plan to PATH (`autocode plan --export`) instead of starting a new run",
    )
    _add_context_options(plan)
    status = step("status", help="where the run stands (reads only)")
    status.add_argument("--full", action="store_true", help="add the whole status view")
    approve = step("approve", help="approve the displayed plan, then continue")
    approve.add_argument(
        "token",
        nargs="?",
        help=f"needs.token from the view the person approved; '-' reads {APPROVE_TOKEN_VARIABLE}",
    )
    approve.add_argument(
        "--token",
        "--approve-goal",
        dest="token_flag",
        help=f"needs.token from the view the person approved; '-' reads {APPROVE_TOKEN_VARIABLE}",
    )
    answer = step("answer", help="answer a question (or several), then continue once none are left")
    answer.add_argument(
        "question_id",
        help="the id of the question in needs.questions, or QUESTION_ID=TEXT as the view's next_command writes it",
    )
    answer.add_argument("text", nargs="?", help="the person's answer")
    answer.add_argument(
        "--and",
        dest="more",
        nargs=2,
        action="append",
        default=[],
        metavar=("QUESTION_ID", "TEXT"),
        help="another question of the same request and the person's answer to it (repeatable)",
    )
    answer.add_argument(
        "--token",
        "--resolver-token",
        "--job-retry-token",
        dest="token",
        required=True,
        help=(
            "needs.resolver_token (or a stopped job's needs.job_retry_token: the summary's token) from the view; "
            f"'-' reads {RESOLVER_TOKEN_VARIABLE} or {JOB_RETRY_TOKEN_VARIABLE}"
        ),
    )
    revise = step("revise", help="send the person's changes to the plan; a revised plan follows")
    revise.add_argument("text", help="what the person wants changed in the plan, in their words")
    follow = step("follow-up", help="ask a finished run for the next change, on the same branch")
    follow.add_argument("text", help="the person's next request, in their words")
    _add_context_options(follow)
    proceed = step("continue", help="continue a run that needs nothing from anyone")
    pause = step("pause", help="pause the working run after its current step, as the person asked")
    pause.add_argument("--now", action="store_true", help="end the running step now instead (the view's stop_now)")
    resume = step("resume", help="resume a paused run, extending a time cap when authorized")
    resume.add_argument(
        "--max-seconds",
        type=int,
        metavar="SECONDS",
        help="new total active-time limit in seconds when resuming PAUSED_TIME_LIMIT",
    )
    resume.add_argument(
        "--max-milestone-seconds",
        type=int,
        metavar="SECONDS",
        help="new milestone active-time limit in seconds when resuming PAUSED_MILESTONE_BUDGET",
    )
    resume.add_argument(
        "--token",
        "--expected-recovery-token",
        dest="token",
        help=(
            "recovery.token (the summary's token) for a recovery-bound resume; "
            f"'-' reads {EXPECTED_RECOVERY_TOKEN_VARIABLE}"
        ),
    )
    step("pr", help="push a finished run's branch and open or update its draft pull request, as asked")
    changes = step("changes", help="what the run has changed so far, as a diff (reads only)")
    changes.add_argument("--working", action="store_true", help="what the running Builder has changed so far")
    verify = step("verify", help="check the change in the workspace: its tests and another vendor's review")
    verify.add_argument("--check", metavar="ID", help="read the check this id names instead of starting one")
    verify.add_argument("--base", help="what the change is compared with (default: HEAD)")
    verify.add_argument("--producer", choices=PRODUCERS, help="the tool that wrote the change")
    verify.add_argument("--no-review", action="store_true", help="run the tests only, with no model review")
    verify.add_argument("--files", nargs="+", metavar="PATH", help="the paths you changed: the review reads only these")
    verify.add_argument("--goal", help="one line of what the change is for, shown to the reviewer")
    verify.add_argument(
        "--plan",
        metavar="RUN",
        help="accepted plan run directory: honors supersedes and guard criteria",
    )
    for working in (start, plan, status, approve, revise, follow, answer, proceed, pause, resume, verify):
        working.add_argument(
            "--wait",
            type=float,
            default=0,
            metavar="SECONDS",
            help="wait up to SECONDS for the run's next stop before printing (default: print at once)",
        )
    runs = steps.add_parser(
        "runs",
        parents=[workspace_only],
        help="every project's runs, finished ones with --show all, to find a task from an earlier conversation "
        "(reads only)",
    )
    runs.add_argument(
        "--show",
        choices=tuple(SHOWN),
        default="active",
        help="active (default): waiting on the person or working; needs: waiting on the person; all: every run",
    )
    evidence = step("evidence", help="the completed run's evidence report")
    evidence.add_argument("--markdown", action="store_true", help="print the report itself instead of JSON")
    return command


def main(argv: list[str] | None = None, *, step_type: Callable[..., AgentStep] = AgentStep) -> int:
    """Run one step's command line. ``step_type`` makes the step; the agent conformance check
    (agent_conformance_fake) passes a scripted one, so an agent is checked against this very command line."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) == 2 and argv[0] == DRIVE_FLAG:
        return drive(Path(argv[1]))
    options: list[str] = []
    if "--" in argv:
        at = argv.index("--")
        argv, options = argv[:at], argv[at + 1 :]
    arguments = parser().parse_args(argv)
    if options and arguments.step not in ("start", "plan"):
        print("autocode-agent-step: engine options follow -- only on start or plan", file=sys.stderr)
        return 2
    run_dir = Path(arguments.run_dir) if arguments.run_dir else None
    step = step_type(Path(arguments.workspace), tuple(options), run_dir=run_dir)
    try:
        if arguments.step == "start":
            if refusal := taskrun.stage_refusal():
                raise StepError(refusal)
            readers = [arguments.brief, arguments.conversation, arguments.context]
            if readers.count("-") > 1:
                print(
                    "autocode-agent-step: only one of the request, the conversation and the context can read "
                    "standard input",
                    file=sys.stderr,
                )
                return 2
            context = _read_context(arguments.context, arguments.context_file, brief_stdin=arguments.brief == "-")
            brief = sys.stdin.read() if arguments.brief == "-" else arguments.brief
            conversation = arguments.conversation
            if conversation is not None:
                try:
                    conversation = (
                        sys.stdin.read() if conversation == "-" else Path(conversation).read_text(encoding="utf-8")
                    )
                except OSError as error:
                    print(f"autocode-agent-step: could not read the conversation: {error}", file=sys.stderr)
                    return 2
            result = step.start(
                brief,
                workflow=arguments.workflow,
                mode=arguments.mode,
                context=context,
                wait=arguments.wait,
                conversation=conversation,
                **({"issue": arguments.issue} if arguments.issue is not None else {}),
                **({"requirements_file": arguments.requirements_file} if arguments.requirements_file else {}),
            )
        elif arguments.step == "plan":
            if arguments.export is not None:
                result = step.plan(export=arguments.export)
            else:
                if refusal := taskrun.stage_refusal():
                    raise StepError(refusal)
                if arguments.brief is None:
                    raise StepError("plan requires BRIEF or --export PATH")
                readers = [arguments.brief, arguments.conversation, arguments.context]
                if readers.count("-") > 1:
                    print(
                        "autocode-agent-step: only one of the request, the conversation and the context can read "
                        "standard input",
                        file=sys.stderr,
                    )
                    return 2
                context = _read_context(arguments.context, arguments.context_file, brief_stdin=arguments.brief == "-")
                brief = sys.stdin.read() if arguments.brief == "-" else arguments.brief
                conversation = arguments.conversation
                if conversation is not None:
                    try:
                        conversation = (
                            sys.stdin.read() if conversation == "-" else Path(conversation).read_text(encoding="utf-8")
                        )
                    except OSError as error:
                        print(f"autocode-agent-step: could not read the conversation: {error}", file=sys.stderr)
                        return 2
                result = step.plan(
                    brief,
                    requirements_file=arguments.requirements_file,
                    context=context,
                    conversation=conversation,
                    wait=arguments.wait,
                )
        elif arguments.step == "status":
            result = step.status(full=arguments.full, wait=arguments.wait)
        elif arguments.step == "approve":
            if arguments.token is not None and arguments.token_flag is not None:
                print(
                    "autocode-agent-step: pass the approval token once (either positional TOKEN or --token TOKEN)",
                    file=sys.stderr,
                )
                return 2
            raw_token = arguments.token_flag if arguments.token_flag is not None else arguments.token
            if raw_token is None:
                print(
                    "autocode-agent-step: approve takes TOKEN or --token TOKEN "
                    f"(needs.token from the view; '-' reads {APPROVE_TOKEN_VARIABLE})",
                    file=sys.stderr,
                )
                return 2
            token = _token(raw_token, APPROVE_TOKEN_VARIABLE)
            result = step.respond("approve_plan", token=token, wait=arguments.wait)
        elif arguments.step == "answer":
            token = _token(arguments.token, RESOLVER_TOKEN_VARIABLE, JOB_RETRY_TOKEN_VARIABLE)
            question_id, text = arguments.question_id, arguments.text
            if text is None:
                # The view's next_command writes an answer as --answer QUESTION_ID=ANSWER (#4314).
                question_id, equals, text = question_id.partition("=")
                if not equals or not question_id or not text:
                    print("autocode-agent-step: answer takes QUESTION_ID TEXT (or QUESTION_ID=TEXT)", file=sys.stderr)
                    return 2
            more = dict(arguments.more)
            if len(more) != len(arguments.more):
                print("autocode-agent-step: --and names one question twice", file=sys.stderr)
                return 2
            result = step.respond(
                "answer",
                token=token,
                question_id=question_id,
                text=text,
                answers=more or None,
                wait=arguments.wait,
            )
        elif arguments.step == "revise":
            result = step.respond("revise_plan", text=arguments.text, wait=arguments.wait)
        elif arguments.step == "follow-up":
            context = _read_context(arguments.context, arguments.context_file)
            result = step.respond("follow_up", text=arguments.text, context=context, wait=arguments.wait)
        elif arguments.step == "continue":
            result = step.respond("continue", wait=arguments.wait)
        elif arguments.step == "pause":
            result = step.respond("stop_now" if arguments.now else "pause", wait=arguments.wait)
        elif arguments.step == "resume":
            recovery_token = (
                _token(arguments.token, EXPECTED_RECOVERY_TOKEN_VARIABLE) if arguments.token is not None else None
            )
            result = step.respond(
                "resume",
                token=recovery_token,
                max_seconds=arguments.max_seconds,
                max_milestone_seconds=arguments.max_milestone_seconds,
                wait=arguments.wait,
            )
        elif arguments.step == "runs":
            result = step.runs(arguments.show)
        elif arguments.step == "pr":
            result = step.respond("open_pr")
        elif arguments.step == "changes":
            result = step.changes(working=arguments.working)
        elif arguments.step == "verify":
            result = step.verify(
                arguments.check,
                base=arguments.base,
                producer=arguments.producer,
                review=not arguments.no_review,
                **({"files": arguments.files} if arguments.files else {}),
                **({"goal": arguments.goal} if arguments.goal else {}),
                **({"plan": arguments.plan} if arguments.plan else {}),
                wait=arguments.wait,
            )
        else:
            result = step.evidence()
            if arguments.markdown:
                print(result["markdown"])
                return 0
    except StepError as error:
        print(f"autocode-agent-step: {error}", file=sys.stderr)
        print(json.dumps({"error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


# `autocode agent-step` (autocode_subcommands) runs main with the arguments after the command word.
cli = main


if __name__ == "__main__":
    raise SystemExit(main())
