"""A review-only run (`--review-only`, the "Review only" run mode): judge a change and change nothing else.

Owner decision 2026-11-27: alongside the slow lane, the fast lane and Plan only, the person may start a chat
that reviews a pull request, a branch, a patch or an uncommitted change (or, since 2026-12-04, a proposal: an
issue or a design document). It takes the same path as every task
(#3010): Requirements, the Planner, the Plan Reviewer, the exact-plan approval, the Builder, the Tester and the
Completion Reviewer. No retired stage comes back. What the mode adds:

- the job is the review job (``--workflow review``), so Requirements does not have to read it from the words;
- every stage is told the one deliverable, ``REPORT`` in a fixed shape, and how to find the change under
  review (``instruction``), so the person does not have to spell out a findings format or "change nothing";
- the Builder may write only under ``WRITES``. Before its first attempt the runner saves the whole workspace as a
  Git object (``capture_start``), uncommitted changes included, since the change under review is often an
  uncommitted one that Git alone cannot put back. Any other file a Builder changes is put back from it and the
  Builder goes again at once (``check_writes``), as a spec-first Builder that touches the Tester's tests does
  (autocode_acceptance_tests.check_untouched); after ``DIRECT_RETRIES`` such attempts the attempt is rejected
  through the ordinary invalid-output path (StrayWrites);
- completion is refused while the turn changed anything outside ``WRITES`` (``ready``), the backstop for a
  write the Builder guard did not see (a parallel batch);
- the chat's result is the review's verdict and its blocking findings (``summary``), recorded when the Builder's
  report is applied, since the chat history reads no report files.

Chosen when a new run starts and saved as ``settings.review_only``; a saved run keeps its choice, and a
follow-up turn in the same chat is review-only too. "Fix them" belongs in a new chat on a lane that builds.

State key written here: ``review_only`` = {"start": the saved workspace's Git commit, "start_turn": the turn index
that captured it, "start_stage": the index of the stage it was taken before, "fixed": whether a Builder launch
fixed it for the turn, "builder_edits": [{"turn", "contract_hash", "paths", "resolved"?}], "findings": the latest
Builder's summary of ``REPORT`` or None, "findings_turn" and "findings_contract": the turn and plan
that admitted it}. Read here, by
autocode_chat_history and by the completion gate. Imports only lower-level modules.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_code_checkpoints as code_checkpoints
    from . import autocode_prompts as prompts
    from . import autocode_review_evidence as evidence
    from . import autocode_source_snapshot as source_snapshot
    from . import autocode_stray_writes as stray_writes
    from . import autocode_util as util
    from .autocode_change_report import UNVERIFIED
    from .autocode_draft_examples import unique_object
except ImportError:
    import autocode_code_checkpoints as code_checkpoints
    import autocode_prompts as prompts
    import autocode_review_evidence as evidence
    import autocode_source_snapshot as source_snapshot
    import autocode_stray_writes as stray_writes
    import autocode_util as util
    from autocode_change_report import UNVERIFIED
    from autocode_draft_examples import unique_object

SETTING = "review_only"
FLAG = "--review-only"
WORKFLOW = "review"
WRITES = ("review/",)
REPORT = "review/findings.json"
# Builder attempts that changed a file outside WRITES and were sent straight back, per contract, before the
# runner rejects one through its ordinary invalid-output path instead (the same bound as a spec-first Builder).
DIRECT_RETRIES = 2
VERDICTS = {"approve": "approve", "request_changes": "request changes", UNVERIFIED: "requirements unverified"}
SHOWN_FINDINGS = 10


def add_argument(parser) -> None:
    parser.add_argument(
        FLAG,
        action="store_true",
        default=None,
        help="New run: review a pull request, branch, patch or uncommitted change, or a proposal (an issue or design "
        "document), and change nothing else. "
        f"Runs as --workflow {WORKFLOW}; the only file written is {REPORT}. Needs joint planning",
    )


def new_run_setting(args, joint: bool) -> bool:
    """Off unless asked for; refused where it cannot hold (no Plan Reviewer, another job, plan only, no build)."""
    if not getattr(args, "review_only", None):
        return False
    if not joint:
        raise ValueError(f"{FLAG} needs joint planning: the Plan Reviewer checks the review plan before you approve it")
    if getattr(args, "workflow", None) not in (None, WORKFLOW):
        raise ValueError(f"{FLAG} runs the {WORKFLOW} job; it cannot be combined with --workflow {args.workflow}")
    if getattr(args, "plan_only", None):
        raise ValueError(f"{FLAG} cannot be combined with --plan-only: a plan-only run never writes the review")
    if getattr(args, "skip_to_build", False):
        raise ValueError(f"{FLAG} cannot be combined with --skip-to-build: the review plan still needs approval")
    if getattr(args, "fast_lane", None) or getattr(args, "review_routing", None) == "combined":
        raise ValueError(
            f"{FLAG} needs the Plan Reviewer and a separate Tester to confirm blocking findings; "
            "it cannot run on the fast lane or with --review-routing combined"
        )
    return True


def resume_refused(saved_settings: dict, args) -> bool:
    """A saved run keeps its choice; repeating it is harmless."""
    requested = getattr(args, "review_only", None)
    return requested is not None and bool(requested) != bool(saved_settings.get(SETTING))


def enabled(state: RunState) -> bool:
    return bool((state.get("settings") or {}).get(SETTING))


def workflow(args, state: RunState) -> str | None:
    """The job a new run pins at start: ``--workflow`` when given, else the review job on a review-only run."""
    named = getattr(args, "workflow", None)
    if named or getattr(args, "run_dir", None):
        return named
    return WORKFLOW if getattr(args, "review_only", None) or enabled(state) else None


def outside(paths) -> list[str]:
    """The changed paths a review-only run may not change, sorted. Runner-owned .autocode/ files are never counted."""
    return sorted(
        str(path) for path in paths or () if not str(path).startswith((*WRITES, ".autocode/")) and str(path).strip()
    )


def instruction(state: RunState) -> str:
    """The rule every stage of a review-only run reads; "" on any other run."""
    return (
        prompts.get("fragments/review-only/rule.md").format(report=REPORT, writes=WRITES[0]) if enabled(state) else ""
    )


def builder_note(state: RunState) -> str:
    """The Builder's line naming the files it changed outside WRITES last time and the runner put back."""
    if not enabled(state):
        return ""
    last = _unresolved(state)
    restored = (
        "\nYour previous attempt changed " + ", ".join(last) + ", outside " + WRITES[0] + "; the runner put "
        "them back. This is a review: write your findings in " + REPORT + " and change no other file.\n"
        if last
        else ""
    )
    problems = (state.get("review_only") or {}).get("report_repairs") or []
    if problems and problems[-1].get("turn") == _turn(state) and not problems[-1].get("resolved"):
        restored += (
            "\nCorrect the findings report before it is independently checked: " + problems[-1]["problem"] + "\n"
        )
    return restored + f"\nThis run is Review only: the only file you may create or change is {REPORT}.\n"


def _turn(state: RunState) -> int:
    return len(state.get("turns") or [])


def start_commit(state: RunState) -> str | None:
    """The current turn's captured workspace commit on a Review only run, or None."""
    if not enabled(state):
        return None
    entry = state.get("review_only") or {}
    commit = entry.get("start")
    return commit if isinstance(commit, str) and commit and entry.get("start_turn", 0) == _turn(state) else None


def capture_start(state: RunState, workspace, directory=None, *, builder: bool = False) -> None:
    """Save the workspace as the review found it, before each stage of a turn until its first Builder launch.

    Every file outside WRITES must stay as the Builder found it; ``restore_from_start`` puts one back from this
    object across retries within the turn, and ``changed_outside`` compares completion with the stage it was
    taken before. Until the turn's first Builder (``builder``) no stage may write, so a change found then is the
    person's: an agent that fixed what the planner found while the plan waited for approval had its own fix
    refused at completion as the run's write, with rework to put it back. From the Builder on the object stays
    fixed for the turn, and a follow-up turn captures the workspace anew, so edits made between turns are kept
    and treated by the proof as the code under review. A workspace Git cannot capture (a nested repository)
    keeps the attempt-snapshot restore of stray_writes."""
    if not enabled(state):
        return
    turn = _turn(state)
    entry = state.setdefault("review_only", {"builder_edits": [], "findings": None})
    # A run saved before ``fixed`` existed keeps the start it took.
    if entry.get("start_turn", 0) == turn and ("start" in entry or "start_error" in entry) and entry.get("fixed", True):
        return
    entry.pop("start", None)
    entry.pop("start_error", None)
    entry["start_turn"] = turn
    entry["fixed"] = builder
    entry["start_stage"] = len(state.get("stages") or [])
    try:
        commit = code_checkpoints.capture_tree(workspace, source_snapshot.snapshot(workspace), directory)
        ref = f"refs/autocode/review-only/{util.digest(str(Path(workspace).resolve()))[:20]}/turn-{turn}"
        code_checkpoints.git(workspace, "update-ref", ref, commit)
        entry["start"] = commit
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as problem:
        entry["start_error"] = str(problem)[:500]


def restore_from_start(state: RunState, workspace, paths) -> tuple[list[str], list[str]]:
    """Put ``paths`` back as the saved start had them (absent there: removed); return (restored, kept)."""
    commit = start_commit(state)
    if not commit:
        raise ValueError("No review-only start snapshot for the current turn")
    root, restored, kept = Path(workspace), [], []
    for path in paths:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-tree", "-z", str(commit), "--", path], capture_output=True, check=True
        ).stdout.split(b"\0")[0]
        target = root / path
        try:
            if not listed:
                if target.is_symlink() or target.is_file():
                    target.unlink()
                restored.append(path)
                continue
            mode, kind, oid = listed.split(b"\t", 1)[0].decode().split()
            if kind != "blob" or mode not in ("100644", "100755", "120000"):
                kept.append(path)
                continue
            content = subprocess.run(
                ["git", "-C", str(root), "cat-file", "blob", oid], capture_output=True, check=True
            ).stdout
            if target.is_symlink() or target.is_file():
                target.unlink()
            target.parent.mkdir(parents=True, exist_ok=True)
            if mode == "120000":
                target.symlink_to(content.decode())
            else:
                target.write_bytes(content)
                target.chmod(0o755 if mode == "100755" else 0o644)
            restored.append(path)
        except (OSError, ValueError) as problem:
            kept.append(f"{path} (restore failed: {problem})")
    return restored, kept


def check_writes(state: RunState, record: dict, workspace) -> bool:
    """Put back any file outside WRITES a Builder attempt changed; True when the Builder goes again at once.

    After DIRECT_RETRIES such attempts under one contract the attempt is rejected (StrayWrites, with nothing
    left for the runner's own restore). False when the attempt kept to WRITES, or on any other run."""
    if not enabled(state):
        return False
    stray = outside(record.get("changed_files"))
    entry = state.setdefault("review_only", {"builder_edits": [], "findings": None})
    if not stray:
        for row in entry.get("builder_edits") or []:
            row["resolved"] = True  # a clean attempt: the Builder's prompt stops naming the old edit
        found, problem = inspect_report(Path(workspace) / REPORT, evidence.expected(state))
        if not problem and found and found["verdict"] == "approve":
            try:
                from . import autocode_source_log as source_log
            except ImportError:
                import autocode_source_log as source_log
            linked, missing = source_log.review_issues(state)
            pulls = [row for row in linked if row["id"].startswith("pr:")]
            if missing or (
                pulls and (len(pulls) != 1 or not pulls[0].get("base_commit") or not pulls[0].get("head_commit"))
            ):
                problem = (
                    "The pull request target or its exact revisions are unavailable. Record the gap in unverified."
                )
        repairs = entry.setdefault("report_repairs", [])
        if problem:
            attempts = [row for row in repairs if row.get("turn") == _turn(state)]
            if len(attempts) >= DIRECT_RETRIES:
                raise stray_writes.StrayWrites(problem, [])
            repairs.append({"turn": _turn(state), "problem": problem})
            state["next_stage"] = "builder"
            return True
        entry["findings"] = found
        entry["findings_turn"] = _turn(state)
        entry["findings_contract"] = (state.get("goal_contract") or {}).get("hash")
        for row in repairs:
            row["resolved"] = True
        return False
    try:
        if start_commit(state):
            restored, kept = restore_from_start(state, workspace, stray)
        else:
            restored, kept = stray_writes.restore(workspace, record, stray)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as problem:
        restored, kept = [], [f"{path} (restore failed: {problem})" for path in stray]
    turn = _turn(state)
    current = (state.get("goal_contract") or {}).get("hash")
    retries = [
        row
        for row in entry.get("builder_edits") or []
        if row.get("contract_hash") == current and row.get("turn", 0) == turn
    ]
    if len(retries) < DIRECT_RETRIES and not kept:
        entry.setdefault("builder_edits", []).append({"turn": turn, "contract_hash": current, "paths": restored})
        state["next_stage"] = "builder"
        return True
    note = ("; left as they are (changed since, or not clean before the attempt): " + ", ".join(kept)) if kept else ""
    raise stray_writes.StrayWrites(
        f"A Review only run changes nothing but {REPORT}; this attempt changed "
        + ", ".join(stray)
        + (" (restored: " + ", ".join(restored) + ")" if restored else "")
        + note
        + f". Write the findings in {REPORT} and change no other file.",
        [],
    )


def summary(path: Path) -> dict | None:
    """The verdict and findings of a findings file, bounded, or None when it is missing or not the shape."""
    return inspect_report(path, {})[0]


def inspect_report(path: Path, cases: dict) -> tuple[dict | None, str]:
    """Preflight and admission check the same bytes used for the recorded summary and digest."""
    try:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            raise ValueError("expected a regular file")
        raw = path.read_bytes()
        report = json.loads(raw, object_pairs_hook=unique_object)
    except (OSError, ValueError) as error:
        # Without an observation contract the Tester's existing report criterion handles absence.
        return None, f"Cannot read {REPORT}: {error}" if cases else ""
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("verdict"), str)
        or report["verdict"] not in VERDICTS
        or not isinstance(report.get("findings", []), list)
        or not isinstance(report.get("unverified", []), list)
    ):
        return None, "The verdict, findings and unverified requirements must use the report's documented shape."
    rows = [row for row in report.get("findings") or [] if isinstance(row, dict)]

    def shown(row: dict) -> dict:
        lines = row.get("lines")
        span = lines if isinstance(lines, list) and all(type(n) is int for n in lines) else []
        return {
            "id": str(row.get("id") or ""),
            "file": str(row.get("file") or ""),
            "lines": span[:2],
            "summary": str(row.get("summary") or "")[:600],
        }

    blocking = [row for row in rows if row.get("severity") == "blocking"]
    details: list[str] = []
    for key, label in (("unverified", "Unverified"), ("remaining_work", "Remaining work"), ("checked", "Checked")):
        items = report.get(key)
        if isinstance(items, list):
            details.extend(
                f"{label}: {item[:500]}" for item in items[:SHOWN_FINDINGS] if isinstance(item, str) and item.strip()
            )
    verdict = report["verdict"]
    if blocking:
        verdict = "request_changes"
    elif report.get("unverified"):
        verdict = UNVERIFIED
    problems = evidence.report_problems(report, cases) if cases else []
    if report["verdict"] != verdict:
        problems.append(f"The findings and unverified requirements require verdict {verdict}.")
    elif verdict == UNVERIFIED and not report.get("unverified"):
        problems.append("List each unverified requirement and its missing evidence in unverified.")
    return {
        "verdict": verdict,
        "details": details,
        "artifact_sha256": hashlib.sha256(raw).hexdigest(),
        "change_under_review": str(report.get("change_under_review") or "")[:300],
        "blocking": [shown(row) for row in blocking[:SHOWN_FINDINGS]],
        "blocking_count": len(blocking),
        "advisory_count": sum(1 for row in rows if row.get("severity") == "advisory"),
    }, " ".join(problems)


def current_findings(state: RunState) -> dict | None:
    """Only a finished review of this turn may supply a verdict."""
    if not enabled(state) or state.get("status") != "TASK_COMPLETE":
        return None
    entry = state.get("review_only") or {}
    return entry.get("findings") if entry.get("findings_turn", 0) == _turn(state) else None


def response(state: RunState) -> str | None:
    """The finished review as the chat shows it: verdict, counts and the blocking findings; None off this mode."""
    if not enabled(state) or state.get("status") != "TASK_COMPLETE":
        return None
    found = current_findings(state)
    if not isinstance(found, dict):
        return f"Review complete. The findings are in {REPORT}; nothing else was changed."
    reviewed = f" of {found['change_under_review']}" if found.get("change_under_review") else ""
    lines = [
        f"Review{reviewed} complete: {VERDICTS.get(str(found.get('verdict')), found.get('verdict'))}. "
        f"{found.get('blocking_count', 0)} blocking, {found.get('advisory_count', 0)} advisory. "
        "Nothing in the project was changed.",
    ]
    for row in found.get("blocking") or []:
        span = row.get("lines") or []
        where = row["file"] + (
            f":{span[0]}" + (f"-{span[1]}" if len(span) > 1 and span[1] != span[0] else "") if span else ""
        )
        lines.append(f"- {row['id']} ({where}): {row['summary']}")
    more = int(found.get("blocking_count") or 0) - len(found.get("blocking") or [])
    if more > 0:
        lines.append(f"- and {more} more blocking findings")
    lines.extend(found.get("details") or [])
    lines.append(f"\nEvery finding, with its evidence, is in {REPORT}.")
    return "\n".join(lines)


def ready(state: RunState, current) -> bool:
    """The checked report is still current and nothing outside the review changed."""
    return not rejection(state, current)


def changed_outside(state: RunState, current) -> list[str]:
    """The files this turn changed outside WRITES, from its first stage's before-snapshot to ``current``."""
    if not enabled(state) or not isinstance(current, dict) or not isinstance(current.get("files"), dict):
        return []
    turns = state.get("turns") or []
    start = turns[-1].get("stage_index") if turns else 0
    entry = state.get("review_only") or {}
    if entry.get("start_turn", 0) == _turn(state) and isinstance(entry.get("start_stage"), int):
        start = entry["start_stage"]  # the stage the review's start was taken before (capture_start)
    if not isinstance(start, int):
        return []
    first = next(
        (
            row["before_ref"]
            for row in (state.get("stages") or [])[start:]
            if isinstance(row, dict) and row.get("before_ref")
        ),
        None,
    )
    try:
        before = util.read(first) if first else None
    except (OSError, ValueError):
        return []
    if not isinstance(before, dict) or not isinstance(before.get("files"), dict):
        return []
    return outside(util.changed_paths(before, current))


def rejection(state: RunState, current) -> str:
    """Require the very report admitted for this turn, even on a completion retry."""
    if enabled(state) and evidence.expected(state):
        entry = state.get("review_only") or {}
        digest = (entry.get("findings") or {}).get("artifact_sha256")
        files = (current or {}).get("files") or {}
        if (
            not digest
            or entry.get("findings_turn") != _turn(state)
            or entry.get("findings_contract") != (state.get("goal_contract") or {}).get("hash")
            or files.get(REPORT) != digest
        ):
            return f"Completion rejected: {REPORT} is missing or differs from the checked report. Request REWORK."
    changed = changed_outside(state, current)
    if not changed:
        return ""
    return (
        f"Completion rejected: a Review only run changes nothing but {REPORT}, and this one changed "
        + ", ".join(changed[:20])
        + (f" and {len(changed) - 20} more" if len(changed) > 20 else "")
        + ". Request REWORK with a next_task that puts those files back as they were."
    )


def _unresolved(state: RunState) -> list[str]:
    edits = (state.get("review_only") or {}).get("builder_edits") or []
    current = (state.get("goal_contract") or {}).get("hash")
    last = edits[-1] if edits else {}
    return (
        list(last.get("paths") or [])
        if last.get("contract_hash") == current and last.get("turn", 0) == _turn(state) and not last.get("resolved")
        else []
    )
