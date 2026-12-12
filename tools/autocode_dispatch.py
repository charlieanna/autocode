"""Runner-owned orchestration of independent milestone Builders.

Planning and approval own scope. This stage owns scheduling, isolated workers and
integration. Builder reports never accept milestones: the combined artifact still
passes through the ordinary Validator and completion-owner gates.
"""

from __future__ import annotations

try:
    from . import autocode_model_identity as model_identity
    from . import autocode_operational_block as operational_block
    from . import autocode_source_scope as source_scope
    from . import autocode_source_snapshot as source_snapshot
    from . import autocode_storage_errors as storage_errors
    from . import autocode_verifier_independence as verifier_independence
except ImportError:
    import autocode_model_identity as model_identity
    import autocode_operational_block as operational_block
    import autocode_source_scope as source_scope
    import autocode_source_snapshot as source_snapshot
    import autocode_storage_errors as storage_errors
    import autocode_verifier_independence as verifier_independence


import copy
import math
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_budget_state as budget_state
    from . import autocode_interaction_timing as interaction_timing
except ImportError:
    import autocode_budget_state as budget_state
    import autocode_interaction_timing as interaction_timing

try:
    from . import autocode_acceptance_tests as acceptance_tests
    from . import autocode_builder_policy as builder_policy
    from . import autocode_checkout_lock as checkout_lock
    from . import autocode_goals as goals
    from . import autocode_interventions as interventions
    from . import autocode_member_failure as member_failure
    from . import autocode_milestones as milestones
    from . import autocode_parallel_retry_admission as parallel_retry_admission
    from . import autocode_process as processes
    from . import autocode_project_kinds as project_kinds
    from . import autocode_run_spend as run_spend
    from . import autocode_support as s
    from . import autocode_util as util
    from . import autocode_worker_lifeline as lifeline
    from . import autocode_worker_limits as worker_limits
    from . import autocode_worker_quota as worker_quota
    from . import autocode_worktrees as worktrees
    from .autocode_assignment import advisory_test_edit, contains
except ImportError:
    import autocode_acceptance_tests as acceptance_tests
    import autocode_builder_policy as builder_policy
    import autocode_checkout_lock as checkout_lock
    import autocode_goals as goals
    import autocode_interventions as interventions
    import autocode_member_failure as member_failure
    import autocode_milestones as milestones
    import autocode_parallel_retry_admission as parallel_retry_admission
    import autocode_process as processes
    import autocode_project_kinds as project_kinds
    import autocode_run_spend as run_spend
    import autocode_support as s
    import autocode_util as util
    import autocode_worker_lifeline as lifeline
    import autocode_worker_limits as worker_limits
    import autocode_worker_quota as worker_quota
    import autocode_worktrees as worktrees
    from autocode_assignment import advisory_test_edit, contains


DEFAULTS = {"enabled": True, "max_parallel": 2}

# Cross-model verification (user 2026-09-26): the rule and its producer/verifier
# pairs live in autocode_verifier_independence, which every route change asks.
_model_family = model_identity.family


def enforce_cross_model_verification(state: RunState):
    """Pause before dispatch unless the run explicitly uses single-model mode."""
    problems = verifier_independence.violations(state.get("settings"))
    if problems:
        raise s.Paused(
            "PAUSED_CROSS_MODEL",
            "Cross-model verification violated; change the verifier route so it does not "
            "grade its own work: " + "; ".join(problems),
        )


try:
    from . import autocode_status
except ImportError:
    import autocode_status


def enabled(state: RunState):
    return (
        state.get("settings", {}).get("orchestration", {}).get("enabled") is True
        and milestones.enabled(state)
        and not state["settings"].get("workflow")
    )


def build_stage(state: RunState):
    return "orchestrator" if enabled(state) else "builder"


def valid_path(path):
    return (
        isinstance(path, str)
        and bool(path.strip())
        and not path.startswith("/")
        and not any(c in path for c in "*?[]\\\x00\n")
        and all(p not in ("", ".", "..", ".git", ".autocode", ".autocode-ui") for p in path.rstrip("/").split("/"))
    )


def disjoint(a, b):
    return not any(contains(x, y.rstrip("/")) or contains(y, x.rstrip("/")) for x in a for y in b)


def select(state: RunState):
    """Pick a bounded ready wave; absent ownership information stays sequential."""
    goals.execution_guard(state)
    task = cast(dict, state.get("current_task", {}))
    if task.get("milestone_ids") or task.get("kind") != "implement" or task.get("decision") == "REWORK":
        return []
    body = cast(dict, state["goal_contract"])["body"]
    rows = {m["id"]: m for m in body.get("milestones", [])}
    primary = rows.get(task.get("milestone_id"))
    accepted = milestones.accepted_ids(state)
    limit = state["settings"]["orchestration"]["max_parallel"]
    if type(limit) is not int or limit < 1:
        raise ValueError("orchestration.max_parallel must be positive")

    def eligible(row):
        previous = state.get("milestone_progress", {}).get(f"{state['goal_contract']['hash']}:{row['id']}", {})
        return (
            row["id"] not in accepted
            and "depends_on" in row
            and set(row["depends_on"]) <= accepted
            and row.get("affected_paths")
            and not milestones.attempted_seconds(previous)
            and not previous.get("reviews")
            and not previous.get("replans")
            and not builder_policy.failed_before(state, row["id"])
            and not member_failure.deferred(state, row["id"])
            and all(valid_path(p) for p in row["affected_paths"])
        )

    if (
        not primary
        or not eligible(primary)
        or set(task["acceptance_criteria"]) != set(primary["acceptance_criteria"])
        or any(not any(contains(p, t.rstrip("/")) for p in primary["affected_paths"]) for t in task["affected_paths"])
    ):
        return []
    selected = [primary]
    for row in rows.values():
        if len(selected) >= limit:
            break
        if row == primary or not eligible(row):
            continue
        if all(
            disjoint(row["affected_paths"], old["affected_paths"])
            and not set(row["acceptance_criteria"]) & set(old["acceptance_criteria"])
            for old in selected
        ):
            selected.append(row)
    return selected if len(selected) > 1 else []


def git(workspace, *args, env=None, data=None):
    git_env = util.git_environment() if env is None else env
    result = subprocess.run(["git", "-C", str(workspace), *args], input=data, capture_output=True, env=git_env)
    if result.returncode:
        diagnostic = result.stderr.decode(errors="replace").strip()
        raise s.Paused(
            "PAUSED_ORCHESTRATOR_GIT",
            storage_errors.describe(
                diagnostic, operation="preparing parallel Git work", location=workspace, git_stderr=True
            ),
        )
    return result.stdout


def snapshot_commit(workspace, directory, *, source_paths=()):
    """Save the complete current source without touching the user's HEAD/index."""
    if git(workspace, "ls-files", "-u"):
        raise s.Paused("PAUSED_ORCHESTRATOR_GIT", "Resolve the existing Git conflict before parallel dispatch")
    files = source_snapshot.snapshot(workspace, paths=source_paths)["files"]
    if any(v.startswith(("submodule:", "uninitialized-submodule")) for v in files.values()):
        raise s.Paused("PAUSED_ORCHESTRATOR_GIT", "Parallel Builder snapshots do not yet support submodules")
    index = directory / ("index-" + uuid.uuid4().hex)
    env = util.git_environment(
        {
            "GIT_INDEX_FILE": str(index),
            "GIT_AUTHOR_NAME": "Autocode",
            "GIT_AUTHOR_EMAIL": "autocode@localhost",
            "GIT_COMMITTER_NAME": "Autocode",
            "GIT_COMMITTER_EMAIL": "autocode@localhost",
        }
    )
    try:
        # Retain user-tracked files that ignore rules now exclude, including
        # newly staged files absent from HEAD, without force-adding anything.
        user_index = Path(
            os.fsdecode(git(workspace, "rev-parse", "--path-format=absolute", "--git-path", "index")).strip()
        )
        if user_index.is_file():
            index.write_bytes(user_index.read_bytes())
        else:
            git(workspace, "read-tree", "--empty", env=env)
        # Exact inventory avoids Git rejecting ignored directories named by
        # negative pathspecs, and keeps runner files/bytecode out of the tree.
        source = {name for name, value in files.items() if value != "deleted"}
        cached = set(util.git_names(git(workspace, "ls-files", "-z", env=env)))
        removed = cached - source
        if removed:
            git(
                workspace,
                "update-index",
                "--force-remove",
                "-z",
                "--stdin",
                env=env,
                data=b"".join(os.fsencode(name) + b"\0" for name in sorted(removed)),
            )
        tracked = cached & source
        if tracked:
            # Flags suppressing refresh belong to the user's index, not this source snapshot.
            paths = b"".join(os.fsencode(name) + b"\0" for name in sorted(tracked))
            for flag in ("--no-assume-unchanged", "--no-skip-worktree"):
                git(workspace, "update-index", flag, "-z", "--stdin", env=env, data=paths)
        if source:
            git(
                workspace,
                "--literal-pathspecs",
                "add",
                "-f",
                "-A",
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                env=env,
                data=b"".join(os.fsencode(name) + b"\0" for name in sorted(source)),
            )
        tree = git(workspace, "write-tree", env=env).decode().strip()
        return (
            git(workspace, "commit-tree", tree, "-p", "HEAD", env=env, data=b"Autocode orchestration snapshot\n")
            .decode()
            .strip()
        )
    finally:
        index.unlink(missing_ok=True)


def task_for(state: RunState, milestone, baseline):
    if milestone["id"] == cast(dict, state["current_task"])["milestone_id"]:
        # select() checked ownership and coverage; preserve the reviewed handoff.
        task = copy.deepcopy(cast(dict, state["current_task"]))
    else:
        criteria = {c["id"]: c for c in cast(dict, state["goal_contract"])["body"]["acceptance_criteria"]}
        task = {
            "kind": "implement",
            "milestone_id": milestone["id"],
            "objective": milestone["objective"],
            "affected_paths": milestone["affected_paths"],
            "requirements": [criteria[c]["criterion"] for c in milestone["acceptance_criteria"]],
            "validation_plan": [criteria[c]["verification_method"] for c in milestone["acceptance_criteria"]],
            "acceptance_criteria": milestone["acceptance_criteria"],
        }
    task.update(
        id="task-" + uuid.uuid4().hex[:12],
        contract_revision=cast(dict, state["goal_contract"])["revision"],
        contract_hash=cast(dict, state["goal_contract"])["hash"],
        assigned_at=s.now(),
        source_revision=baseline["revision"],
        decision="CONTINUE",
    )
    return task


INHERITED_KEYS = (
    "version",
    "task",
    "task_id",
    "goal_contract",
    "changeset_approval",
    "turns",
    "user_events",
    "settings",
    "acceptance_criteria",
    "criteria_revision",
    "answers",
    "brief_feedback",
    "milestone_progress",
    "orchestration_history",
    "task_archive",
    "direct_rework_assignments",
    "reasoning_escalations",
    "builder_retries",
)


def inherited_state(state: RunState) -> dict:
    """What a parallel Builder's own run starts from, before its task and workspace are set.

    On a spec-first run it also takes the receipts of the acceptance tests the parent's Tester
    wrote (autocode_acceptance_tests), so its tests count as written and stay fixed for its
    Builder. Without them each worker sent itself back to the Tester to write them again,
    and integration refused the batch for the changed test files.
    """
    source = cast(dict, state)
    child: dict = {k: copy.deepcopy(source[k]) for k in INHERITED_KEYS if k in source}
    if acceptance_tests.receipts(state):
        child["acceptance_tests"] = {"receipts": copy.deepcopy(acceptance_tests.receipts(state))}
    return child


def prepare(state: RunState, workspace, run_dir, selected):
    batch_id = uuid.uuid4().hex[:12]
    directory = run_dir / "orchestration" / batch_id
    directory.mkdir(parents=True)
    baseline = source_scope.snapshot(workspace, state, base_snapshot=s.snapshot)
    base = snapshot_commit(workspace, directory, source_paths=source_scope.paths(state))
    if source_scope.snapshot(workspace, state, base_snapshot=s.snapshot) != baseline:
        raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Source changed while capturing the Builder baseline")
    batch = {
        "id": batch_id,
        "contract_hash": cast(dict, state["goal_contract"])["hash"],
        "baseline": baseline,
        "base_commit": base,
        "directory": str(directory),
        "status": "PREPARING",
        "workers": [],
        "started_at": s.now(),
    }
    for i, milestone in enumerate(selected):
        worker_workspace = workspace / ".autocode" / "builders" / batch_id / str(i + 1)
        if not worker_workspace.resolve().is_relative_to(workspace.resolve()):
            raise ValueError("Builder worktree storage must remain within the parent workspace")
        worker_dir = worker_workspace / ".autocode" / "runs" / f"builder-{batch_id}-{i + 1}"
        branch = f"autocode/builder-{batch_id}-{i + 1}"
        task = task_for(state, milestone, baseline)
        row = {
            "milestone_id": milestone["id"],
            "task": task,
            "workspace": str(worker_workspace),
            "run_dir": str(worker_dir),
            "branch": branch,
            "status": "PREPARING",
        }
        batch["workers"].append(row)
    state["orchestration_batch"] = batch
    autocode_status.persist(run_dir / "state.json", state)
    finish_preparation(state, workspace, run_dir, batch)
    return batch


def finish_preparation(state: RunState, workspace, run_dir, batch):
    """Recover worktree setup before any provider launch; membership is already saved."""
    for row in batch["workers"]:
        if row["status"] == "PENDING":
            continue
        worker_workspace, worker_dir = Path(row["workspace"]), Path(row["run_dir"])
        worker_workspace.parent.mkdir(parents=True, exist_ok=True)
        branch, base, task = row["branch"], batch["base_commit"], row["task"]
        if (worker_workspace / ".git").exists():
            if git(worker_workspace, "rev-parse", "HEAD").decode().strip() != base or git(
                worker_workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"
            ) != git(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"):
                raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Prepared Builder worktree changed")
        elif git(workspace, "branch", "--list", branch).strip():
            if git(workspace, "rev-parse", branch).decode().strip() != base:
                raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Prepared Builder branch changed")
            git(workspace, "worktree", "add", str(worker_workspace), branch)
        else:
            git(workspace, "worktree", "add", "-b", branch, str(worker_workspace), base)
        expected_files = {p: value for p, value in batch["baseline"]["files"].items() if value != "deleted"}
        if source_scope.snapshot(worker_workspace, state, base_snapshot=s.snapshot)["files"] != expected_files:
            raise s.Paused(
                "PAUSED_ORCHESTRATOR_DRIFT",
                "Prepared Builder checkout is incomplete or modified; restore its saved baseline before resuming. "
                "Existing files were left untouched",
            )
        worker_dir.mkdir(parents=True, exist_ok=True)
        child = inherited_state(state)
        child.update(
            workspace=str(worker_workspace),
            current_task=task,
            affected_paths=task["affected_paths"],
            next_action=task["objective"],
            iteration=1,
            status="RUNNING",
            phase="EXECUTING",
            next_stage="builder",
            sessions={},
            stages=[],
            history=[],
            parent_run=str(run_dir),
            parent_batch=batch["id"],
        )
        child["settings"]["orchestration"] = {"enabled": False, "max_parallel": 1}
        if (worker_dir / "state.json").exists():
            saved = s.read(worker_dir / "state.json")
            # persist() adds runner-owned bookkeeping keys (checkpoints, the
            # progress stamp) on top of what dispatch prepared; drift is any
            # change to the keys dispatch itself writes.
            if any(saved.get(key) != value for key, value in child.items()):
                raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Prepared Builder state changed before launch")
        else:
            autocode_status.persist(worker_dir / "state.json", cast("RunState", child))
        row["status"] = "PENDING"
        autocode_status.persist(run_dir / "state.json", state)
    batch["status"] = "BUILDING"
    autocode_status.persist(run_dir / "state.json", state)


worker_alive = parallel_retry_admission.worker_alive


def still_running(row):
    """The pause for a saved Builder that has not stopped. Its keeper alone may still be finishing (#454).

    A keeper stopping the worker, or verifying it after a normal exit, publishes within its declared window,
    and a later resume then finds the result like any other. Nothing is relaunched meanwhile.
    """
    record = row.get("supervision")
    if (lifeline.read(record) or {}).get("phase") == "stopping" and lifeline.pending(record):
        return s.Paused(
            "PAUSED_ORCHESTRATOR_WORKERS",
            f"Builder {row['milestone_id']}'s lifeline keeper is still finishing its cleanup; no duplicate will be "
            f"launched. Resume again with --resume-paused once {record['receipt']} reads stopped or discharged",
        )
    return s.Paused("PAUSED_ORCHESTRATOR_WORKERS", "A saved Builder is still running; no duplicate will be launched")


unverified = parallel_retry_admission.unverified


def run_workers(state: RunState, run_dir, batch):
    """One provider supervisor process per Builder, with durable launch intent.

    Each worker guards itself on a pipe whose only writer is this process
    (autocode_worker_lifeline), so no worker outlives the Orchestrator.
    """
    processes.process_table()  # Refuse launch if process ownership cannot be supervised.
    active = []
    writers: list = []  # closed by the finally below, so even an unrecorded launch loses its owner

    def release(fd):
        if fd in writers:
            writers.remove(fd)
            os.close(fd)

    if any(worker_block_claim(row) for row in batch["workers"]) and (denial := batch_denial(state, run_dir, batch)):
        raise denial
    for row in batch["workers"]:
        if worker_alive(row):
            raise still_running(row)
        s.assert_no_legacy_process(Path(row["run_dir"]), Path(row["workspace"]))
    for row in batch["workers"]:
        # A member stopped at the person's cost cap goes on only once the cap admits more spend, checked before
        # any member launches; its finished siblings are never run again.
        result_path = Path(row["run_dir"]) / "result.json"
        if result_path.is_file() and s.read(result_path).get("status") == run_spend.STATUS:
            run_spend.guard(state, f"Builder {row['milestone_id']}")
    try:
        with processes.interruption_handler():
            for row in batch["workers"]:
                directory = Path(row["run_dir"])
                result = s.read(directory / "result.json") if (directory / "result.json").exists() else {}
                if row.get("retry_requested"):
                    mode = "retry"
                elif row["status"] == "PENDING":
                    mode = "start"
                elif result.get("status") in ("BUILT", builder_policy.SERIAL, builder_policy.SERIAL_USER_REQUEST):
                    if row["status"] == "RUNNING":  # saved by a controller that died; its worker was found gone above
                        row["status"] = result["status"]
                    continue
                elif result.get("status") == run_spend.STATUS:
                    mode = "retry"  # the cap admits more spend now (checked above): go on from where it stopped
                elif not row.get("recovery_attempted"):
                    mode = "recover"
                else:
                    continue
                with interventions.admission(run_dir):
                    if (run_dir / "pause-requested").exists():
                        raise s.Paused("PAUSED_REQUESTED", "Pause requested before Builder launch")
                    record, reader, writer = lifeline.prepare(directory, state.get("workspace"))
                    writers.append(writer)
                    try:
                        row["status"] = "RUNNING"
                        row.pop("retry_requested", None)
                        if mode == "recover":
                            row["recovery_attempted"] = True
                        row["supervision"] = record
                        autocode_status.persist(run_dir / "state.json", state)
                        with (directory / "worker.log").open("ab") as log:
                            child = subprocess.Popen(
                                [
                                    sys.executable,
                                    str(Path(__file__).with_name("autocode_builder_worker.py")),
                                    str(directory),
                                    mode,
                                    *lifeline.argv(reader),
                                ],
                                stdout=log,
                                stderr=subprocess.STDOUT,
                                **checkout_lock.child_options(
                                    state.get("workspace"), {"close_fds": True, "pass_fds": (reader,)}
                                ),
                                start_new_session=True,
                            )
                    finally:
                        os.close(reader)

                def checkpoint(owned, row=row):
                    row["processes"] = owned

                tree = processes.ProcessTree(child.pid, checkpoint)
                active.append((row, child, tree, writer))
                tree.sample(initial=True)
                interaction_timing.mark(state, "builder", s.now())
                autocode_status.persist(run_dir / "state.json", state)
            while any(child.poll() is None for _, child, _, _ in active):
                for row, child, tree, writer in active:
                    tree.sample()
                    if child.poll() is not None:
                        row["exit_code"] = child.returncode
                        result_path = Path(row["run_dir"]) / "result.json"
                        row["status"] = (
                            s.read(result_path).get("status", "PAUSED_ORCHESTRATOR_WORKER")
                            if result_path.is_file()
                            else "INTERRUPTED"
                        )
                        release(writer)
                autocode_status.persist(run_dir / "state.json", state)
                time.sleep(0.2)
            for fd in tuple(writers):
                release(fd)
            # A worker that exited normally discharged its keeper first; any other
            # keeper finishes its cleanup before the fallback below.
            lifeline.await_settled([row.get("supervision") for row, *_ in active])
            for row, child, tree, _ in active:
                row["exit_code"] = child.returncode
                result_path = Path(row["run_dir"]) / "result.json"
                row["status"] = (
                    s.read(result_path).get("status", "PAUSED_ORCHESTRATOR_WORKER")
                    if result_path.is_file()
                    else "INTERRUPTED"
                )
                if tree.sample():
                    tree.stop(child)
    except KeyboardInterrupt as error:
        raise s.Paused("PAUSED_INTERRUPTED", "Orchestrator interrupted; Builder work and logs retained") from error
    finally:
        cleanup_errors = []
        # Each worker saves its own pause and stops its provider through its stage
        # keeper. Freezing its whole tree at once killed that keeper mid-cleanup (#454).
        live = [child for _, child, _, _ in active if child.poll() is None]
        for child in live:
            child.terminate()  # an unreaped child: its PID cannot have been reused
        until = time.monotonic() + 8
        while any(child.poll() is None for child in live) and time.monotonic() < until:
            time.sleep(0.05)
        for fd in tuple(writers):
            release(fd)  # owner loss for anything left, including a launch never recorded in active
        # Owner loss starts each remaining keeper's declared kill window: its worker may be tearing down a
        # stage for all of it. Freezing the tree below would kill that keeper mid-cleanup (#454).
        lifeline.await_settled([row.get("supervision") for row, *_ in active])
        for _, child, tree, _ in active:
            try:
                if child.poll() is None or tree.sample(notify=False):
                    tree.stop(child)
            except processes.ProcessError as error:
                cleanup_errors.append(str(error))
        autocode_status.persist(run_dir / "state.json", state)
        if cleanup_errors:
            raise s.Paused("PAUSED_PROCESS_CLEANUP", "; ".join(cleanup_errors))


def worker_block_claim(row):
    """Observe a denial without authenticating a worker's result or binding.

    The worker commits state before its envelope. A missing, unreadable or old
    envelope must not erase that current denial, but only the normal envelope
    validation may relay custody authority to the parent.
    """
    try:
        result = s.read(Path(row["run_dir"]) / "result.json")
    except (OSError, ValueError, TypeError):
        result = None
    if isinstance(result, dict) and result.get("operational_block") is not None:
        return "envelope"
    try:
        child = s.read(Path(row["run_dir"]) / "state.json")
    except (OSError, ValueError, TypeError):
        return None
    if isinstance(child, dict) and operational_block.worker_receipt(child) is not None:
        return "child"
    return None


def batch_denial(state: RunState, run_dir, batch):
    """Authenticate every claim before any recovery or result acceptance.

    A complete envelope does not authorize a recovery Core. All observed
    denials are retained; an unadmitted read cannot hide unknown ownership.
    """
    denials = account_workers(state, run_dir, batch, defer_denials=True)
    for row in batch["workers"]:
        claim = worker_block_claim(row)
        if claim is None:
            continue
        if claim == "child":
            denials.append(operational_block.worker_refusal(batch, row))
            continue
        try:
            directory = Path(row["run_dir"])
            result = s.read(directory / "result.json")
            child = s.read(directory / "state.json")
            source_head = source_scope.snapshot(Path(row["workspace"]), state, base_snapshot=s.snapshot)["head"]
            denial = operational_block.worker_error(
                state, batch, row, result, child, run_dir=run_dir, source_head=source_head
            )
            if denial is None:
                denial = operational_block.worker_refusal(batch, row)
        except (OSError, ValueError, KeyError, TypeError, processes.ProcessError) as error:
            denial = operational_block.worker_refusal(batch, row)
            denial.__cause__ = error
        except operational_block.WorkerEvidenceUncertain as error:
            denial = error
        denials.append(denial)
    for denial in denials:
        operational_block.record(state, denial, run_dir=run_dir, workspace=state["workspace"])
    if denials:
        current = operational_block.worker_receipt(state)
        assert current is not None
        return operational_block.BlockedOperation(current, persisted=True)
    return None


def account_workers(state: RunState, run_dir, batch, *, defer_denials=False):
    """Charge finished attempts once, even when another member blocks integration."""
    accounted = set(batch.get("accounted_attempts", []))
    refused = []
    claims = {id(row): worker_block_claim(row) for row in batch["workers"]}
    blocked = any(claims.values())
    for row in batch["workers"]:
        try:
            child = s.read(Path(row["run_dir"]) / "state.json")
            records = child.get("stages", []) + ([child["active_stage"]] if child.get("active_stage") else [])
        except (OSError, ValueError, TypeError, AttributeError):
            if not blocked:
                raise
            refused.append(operational_block.worker_refusal(batch, row, usage_unconfirmed=True))
            continue
        for record in records:
            try:
                if not record.get("accounted"):
                    continue
                duration = record.get("duration_seconds") or 0
                if blocked and (
                    type(record["iteration"]) is not int
                    or not all(isinstance(record[key], str) and record[key] for key in ("stage", "started_at"))
                    or type(duration) not in (int, float)
                    or not math.isfinite(duration)
                    or duration < 0
                ):
                    raise ValueError("Worker accounting cannot be authenticated")
                identity = f"{batch['id']}:{row['milestone_id']}:{record['iteration']}:{record['stage']}:{record['started_at']}"
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                if not blocked:
                    raise
                refused.append(operational_block.worker_refusal(batch, row, usage_unconfirmed=True))
                continue
            entry = {
                **record,
                "worker_milestone": row["milestone_id"],
                "batch_id": batch["id"],
                "worker_attempt": identity,
            }
            if identity in accounted:
                for records in (state.get("stages", []), state.get("history", [])):
                    for old in records:
                        if old.get("worker_attempt") == identity:
                            old.update(entry)  # An explicit abandonment may archive the artifact paths.
                continue
            state.setdefault("stages", []).append(entry)
            state.setdefault("history", []).append(entry)
            budget_state.add_active_seconds(state, duration)
            accounted.add(identity)
        key = f"{batch['contract_hash']}:{row['milestone_id']}"
        if not blocked and key in child.get("milestone_progress", {}):
            state.setdefault("milestone_progress", {})[key] = copy.deepcopy(child["milestone_progress"][key])
    batch["accounted_attempts"] = sorted(accounted)
    autocode_status.persist(run_dir / "state.json", state)
    if refused and not defer_denials:
        selected = operational_block.strongest(refused)
        assert selected is not None
        raise selected
    return refused


def read_child(directory):
    """A member's own saved state, or None when it cannot be read."""
    try:
        return s.read(Path(directory) / "state.json")
    except (OSError, ValueError):
        return None


def attempt_patch(state: RunState, batch, row) -> bytes:
    """A stopped member's partial work against the batch's base, untracked files included."""
    tree, directory = Path(row["workspace"]), Path(row["run_dir"])
    commit = snapshot_commit(tree, directory, source_paths=source_scope.paths(state))
    return git(tree, "diff", "--binary", batch["base_commit"], commit)


def check_deferred_checkout(batch, row):
    current = source_snapshot.snapshot(Path(row["workspace"]), paths=batch["baseline"].get("source_paths", ()))
    if current["head"] != batch["base_commit"] or current["files"] != {
        p: v for p, v in batch["baseline"]["files"].items() if v != "deleted"
    }:
        raise s.Paused(
            "PAUSED_ORCHESTRATOR_DRIFT",
            f"Builder {row['milestone_id']} deferred its stronger attempt "
            f"but its checkout changed; inspect {row['workspace']}",
        )


def deferred_worker(batch, row):
    """A worker that left its stronger attempt to the parent: same assignment, untouched checkout."""
    child = s.read(Path(row["run_dir"]) / "state.json")
    if child["goal_contract"]["hash"] != batch["contract_hash"] or child["current_task"] != row["task"]:
        raise s.Paused("PAUSED_ORCHESTRATOR_WORKER", "Builder changed its assignment or requested a user decision")
    check_deferred_checkout(batch, row)
    return child


def deferred_user_request_worker(batch, row):
    """A worker whose assignment needed shared paths or a user decision, with untouched checkout."""
    child = s.read(Path(row["run_dir"]) / "state.json")
    request = (child.get("implementation") or {}).get("user_request") or {}
    if (
        child.get("goal_contract", {}).get("hash") != batch["contract_hash"]
        or child.get("current_task") != row["task"]
        or child.get("active_stage")
        or request.get("kind", "none") == "none"
    ):
        raise s.Paused("PAUSED_ORCHESTRATOR_WORKER", "Builder changed its assignment or requested a user decision")
    check_deferred_checkout(batch, row)
    return child


def retire_deferred(batch, workspace):
    # A crash can leave live checkouts alongside relocated records; validate source without child state.
    for row in batch["workers"]:
        # A member that stopped left its partial work saved as a patch (autocode_member_failure).
        if (Path(row["workspace"]) / ".git").exists() and row.get("status") != member_failure.STATUS:
            check_deferred_checkout(batch, row)
    worktrees.retire_builders(batch, workspace)


def collect(state: RunState, workspace, run_dir, batch):
    if denial := batch_denial(state, run_dir, batch):
        raise denial
    patches = []
    changed: set = set()
    deferred = []
    expected = copy.deepcopy(batch["baseline"])
    tracked = set(util.git_names(git(workspace, "ls-files", "-z", "--cached")))
    for row in batch["workers"]:
        if worker_alive(row):
            raise still_running(row)
        directory = Path(row["run_dir"])
        result_path = directory / "result.json"
        if not result_path.is_file():
            raise s.Paused("PAUSED_ORCHESTRATOR_WORKER", f"Builder {row['milestone_id']} needs inspection: {directory}")
        result = s.read(result_path)
        if result.get("status") == builder_policy.SERIAL:
            deferred.append((row, deferred_worker(batch, row), builder_policy.SERIAL))
            continue
        if result.get("status") == builder_policy.SERIAL_USER_REQUEST:
            deferred.append((row, deferred_user_request_worker(batch, row), builder_policy.SERIAL_USER_REQUEST))
            continue
        stopped = worker_quota.stop(state, row, result, directory)  # quota or a refusal: route-builder (#458, #465)
        if stopped:
            raise stopped
        if result.get("status") == run_spend.STATUS:
            # The person's cap, not a member failure: the run holds for its raise, never for a member retry.
            raise s.Paused(
                run_spend.STATUS, f"Builder {row['milestone_id']}: {result.get('reason', 'cost cap reached')}"
            )
        if member_failure.applies(result, read_child(directory)) and not unverified(row):
            # AutoCode's own stop: the parent builds this milestone serially, with its whole recovery.
            member_failure.defer(row, result, lambda row=row: attempt_patch(state, batch, row))
            deferred.append((row, None, member_failure.STATUS))
            continue
        if result.get("status") != "BUILT":
            raise s.Paused(
                "PAUSED_ORCHESTRATOR_WORKER",
                f"Builder {row['milestone_id']}: {result.get('reason', 'paused')}; {directory}",
            )
        if unverified(row):
            receipt = lifeline.read(row["supervision"]) or {}
            row["status"] = "PAUSED_ORCHESTRATOR_WORKER"  # a stopped member: offered for retry
            autocode_status.persist(run_dir / "state.json", state)
            raise s.Paused(
                "PAUSED_ORCHESTRATOR_WORKER",
                f"Builder {row['milestone_id']} reported BUILT, but its lifeline cleanup is unverified "
                f"({receipt.get('phase', 'unreadable')}/{receipt.get('cause')}); inspect "
                f"{row['supervision']['receipt']}, then rerun it with --retry-builder {row['milestone_id']}",
            )
        child = s.read(directory / "state.json")
        goals.execution_guard(child, child["implementation"])
        if (
            child["goal_contract"]["hash"] != batch["contract_hash"]
            or child["current_task"] != row["task"]
            or child["implementation"].get("user_request", {}).get("kind") != "none"
        ):
            raise s.Paused("PAUSED_ORCHESTRATOR_WORKER", "Builder changed its assignment or requested a user decision")
        current = source_scope.snapshot(Path(row["workspace"]), state, base_snapshot=s.snapshot)
        if current["head"] != batch["base_commit"] or current["revision"] != child["implementation"]["source_revision"]:
            raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Builder source changed after its recorded result")
        commit = snapshot_commit(Path(row["workspace"]), directory, source_paths=source_scope.paths(state))
        if source_scope.snapshot(Path(row["workspace"]), state, base_snapshot=s.snapshot) != current:
            raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Builder source changed while capturing its result")
        # Enforce ownership on the complete tree delta, including edits made
        # before the provider's own before-snapshot (or retained from retries).
        paths = util.git_names(
            git(workspace, "diff", "--name-only", "--no-renames", "-z", batch["base_commit"], commit)
        )
        if not paths and row["task"].get("kind") == "implement":
            raise s.Paused(
                "PAUSED_NO_PROGRESS", "Builder has no source delta; refusing an empty implementation candidate"
            )
        protected = acceptance_tests.protected(state)
        base_files = batch["baseline"].get("files") or {}
        cur_files = current.get("files") or {}
        roots = project_kinds.project_roots(base_files.keys() | cur_files.keys())
        if changed.intersection(paths) or any(
            not any(contains(p, name) for p in row["task"]["affected_paths"])
            and not advisory_test_edit(
                name,
                base_files,
                cur_files,
                protected_tests=protected,
                roots=roots,
            )
            for name in paths
        ):
            raise s.Paused(
                "PAUSED_ORCHESTRATOR_OWNERSHIP",
                "Builder changes overlap or exceed declared milestone paths; worktrees retained",
            )
        changed.update(paths)
        for name in paths:
            if current["files"].get(name) == "deleted" and name not in tracked:
                expected["files"].pop(name, None)
            elif name in current["files"]:
                expected["files"][name] = current["files"][name]
            else:
                expected["files"].pop(name, None)
        patch = git(workspace, "diff", "--binary", batch["base_commit"], commit)
        patches.append(patch)
        row.update(
            status="BUILT",
            result=str(result_path),
            result_hash=s.file_hash(result_path),
            commit=commit,
            changed_files=paths,
            implementation=child["implementation"],
            stages=child["stages"],
        )
    # Path ownership cannot tell a stray Builder write from a concurrent user edit.
    if source_scope.snapshot(workspace, state, base_snapshot=s.snapshot) != batch["baseline"]:
        raise s.Paused(
            "PAUSED_ORCHESTRATOR_DRIFT",
            "Parent source changed during the build; parent files and Builder worktrees retained",
        )
    # Deferred members are left out of the patch; the parent builds each one serially later.
    for row, child, deferred_status in deferred:
        if deferred_status == builder_policy.SERIAL:
            builder_policy.adopt(state, child)
        row["status"] = deferred_status
    batch["deferred"] = [row["milestone_id"] for row, _, _ in deferred]
    if len(deferred) == len(batch["workers"]):
        # Dispatch replays retirement from this journal without rereading removed worker checkouts.
        batch["status"] = "DEFERRING"
        autocode_status.persist(run_dir / "state.json", state)
        return
    expected["revision"] = s.digest({"head": expected["head"], "files": expected["files"]})
    batch.update(expected=expected, changed_files=sorted(changed))
    patch_file = Path(batch["directory"]) / "combined.patch"
    patch_file.write_bytes(b"".join(patches))
    batch.update(patch=str(patch_file), patch_hash=s.file_hash(patch_file), status="READY_TO_INTEGRATE")
    autocode_status.persist(run_dir / "state.json", state)


def integrate(state: RunState, workspace, run_dir, batch):
    if s.file_hash(batch["patch"]) != batch["patch_hash"]:
        raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Saved integration patch changed")
    edited = acceptance_tests.edited(state, Path(batch["patch"]).read_bytes())
    if edited and batch["status"] != "INTEGRATING":
        # Spec-first (#1200): the Tester's files are fixed for every Builder; nothing is applied.
        raise s.Paused(
            "PAUSED_ACCEPTANCE_TESTS",
            "A parallel Builder changed the Tester's acceptance tests ("
            + ", ".join(edited)
            + "); the batch was not integrated. --retry-builder MILESTONE rebuilds that member.",
        )
    current = source_scope.snapshot(workspace, state, base_snapshot=s.snapshot)
    if current == batch["baseline"]:
        patch = Path(batch["patch"]).read_bytes()
        with interventions.admission(run_dir):
            if (run_dir / "pause-requested").exists():
                raise s.Paused("PAUSED_REQUESTED", "Pause requested before integration")
            if patch:
                git(workspace, "apply", "--check", "--binary", "-", data=patch)
                if source_scope.snapshot(workspace, state, base_snapshot=s.snapshot) != batch["baseline"]:
                    raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Source changed before integration")
                batch["status"] = "INTEGRATING"
                autocode_status.persist(run_dir / "state.json", state)
                git(workspace, "apply", "--binary", "-", data=patch)
    elif batch["status"] != "INTEGRATING" or current != batch["expected"]:
        raise s.Paused(
            "PAUSED_ORCHESTRATOR_DRIFT", "Integration workspace changed; Builder branches and patch retained"
        )
    current = source_scope.snapshot(workspace, state, base_snapshot=s.snapshot)
    if current != batch["expected"]:
        raise s.Paused(
            "PAUSED_ORCHESTRATOR_DRIFT", "Integration does not match saved Builder output; inspect retained patch"
        )
    # Integrated and verified: the workers' patch is saved in the batch, so their worktrees go.
    worktrees.retire_builders(batch, workspace)
    built = [row for row in batch["workers"] if row["status"] == "BUILT"]
    tasks = [row["task"] for row in built]
    combined = copy.deepcopy(tasks[0])
    combined.update(
        id="task-" + batch["id"],
        milestone_ids=[t["milestone_id"] for t in tasks],
        objective="Integrate and verify: " + "; ".join(t["objective"] for t in tasks),
    )
    for field in ("requirements", "acceptance_criteria", "validation_plan", "affected_paths"):
        combined[field] = list(dict.fromkeys(v for task in tasks for v in task[field]))
    # A batch is scheduled from the current task (schedule), so there is one to archive.
    state.setdefault("task_archive", []).append(cast(dict, state["current_task"]))
    enforce_cross_model_verification(state)
    state.update(
        {
            "current_task": combined,
            "affected_paths": combined["affected_paths"],
            "next_action": combined["objective"],
            "changed_files": batch["changed_files"],
            "diff_ref": batch["patch"],
            "next_stage": "tester",
            "phase": "EXECUTING",
        }
    )
    snapshot_path = Path(batch["directory"]) / "integrated.json"
    s.atomic_json(snapshot_path, current)
    state["source_snapshot"] = str(snapshot_path)
    state["implementation"] = {
        "summary": combined["objective"],
        "source_revision": current["revision"],
        "workspace": str(workspace),
        "builder_reports": [r["result"] for r in built],
        "task_id": combined["id"],
        "contract_revision": cast(dict, state["goal_contract"])["revision"],
        "contract_hash": batch["contract_hash"],
    }
    goals.invalidate(state, "Parallel Builders integrated; validate the combined artifact")
    state["sessions"] = {
        k: v for k, v in state.get("sessions", {}).items() if k not in ("builder", "tester", "completion")
    }
    batch.update(status="INTEGRATED", finished_at=s.now())
    state.setdefault("orchestration_history", []).append(copy.deepcopy(batch))
    state.pop("orchestration_batch")
    progress = milestones.progress(state)
    progress["seconds"] = sum(
        state["milestone_progress"].get(f"{batch['contract_hash']}:{t['milestone_id']}", {}).get("seconds", 0)
        for t in tasks
    )
    progress["seconds_by_role"] = {"builder": progress["seconds"]}


def dispatch(state: RunState, workspace, run_dir):
    started_at = s.now()
    goals.execution_guard(state)
    enforce_cross_model_verification(state)
    if not enabled(state):
        raise ValueError("Orchestration is not enabled for this run")
    batch = state.get("orchestration_batch")
    if (
        batch
        and any(worker_block_claim(row) for row in batch["workers"])
        and (denial := batch_denial(state, run_dir, batch))
    ):
        raise denial
    if batch and batch["contract_hash"] != cast(dict, state["goal_contract"])["hash"]:
        for row in batch["workers"]:
            if worker_alive(row):
                raise s.Paused(
                    "PAUSED_ORCHESTRATOR_WORKERS",
                    "Wait for the previous plan's Builders before scheduling its replacement",
                )
            s.assert_no_legacy_process(Path(row["run_dir"]), Path(row["workspace"]))
            if (Path(row["workspace"]) / ".git").exists():
                with s.workspace_lock(Path(row["workspace"])):
                    pass
        if batch["status"] == "DEFERRING":
            retire_deferred(batch, workspace)
        elif batch["status"] != "PREPARING" and (denial := batch_denial(state, run_dir, batch)):
            raise denial
        batch.update(superseded_status=batch["status"], status="SUPERSEDED", finished_at=s.now())
        state.setdefault("orchestration_history", []).append(copy.deepcopy(batch))
        state.pop("orchestration_batch")
        autocode_status.persist(run_dir / "state.json", state)
        batch = None
    if batch is None:
        # Settle this milestone's Builder routes before workers copy them: a previous
        # milestone's stronger attempt and checker swap must not carry over. Never while
        # a batch is open, whose members are checked with the routes they were built under.
        builder_policy.guard(state)
        selected = select(state)
        if not selected:
            state["next_stage"] = "builder"
        else:
            batch = prepare(state, workspace, run_dir, selected)
    if batch:
        if batch["status"] == "PREPARING":
            finish_preparation(state, workspace, run_dir, batch)
        if batch["status"] == "BUILDING":
            if source_scope.snapshot(workspace, state, base_snapshot=s.snapshot) != batch["baseline"]:
                raise s.Paused("PAUSED_ORCHESTRATOR_DRIFT", "Parent source changed before Builder dispatch")
            if denial := batch_denial(state, run_dir, batch):
                raise denial
            run_workers(state, run_dir, batch)
            # A saved RUNNING worker is never replayed; collect only terminal evidence.
            collect(state, workspace, run_dir, batch)
        if batch["status"] == "DEFERRING":
            if source_scope.snapshot(workspace, state, base_snapshot=s.snapshot) != batch["baseline"]:
                raise s.Paused(
                    "PAUSED_ORCHESTRATOR_DRIFT",
                    "Parent source changed before serial fallback; Builder records retained",
                )
            retire_deferred(batch, workspace)
            batch.update(status="DEFERRED", finished_at=s.now())
            state.setdefault("orchestration_history", []).append(copy.deepcopy(batch))
            state.pop("orchestration_batch")
            state["next_stage"] = "builder"
        else:
            integrate(state, workspace, run_dir, batch)
    record = {
        "stage": "orchestrator",
        "role": "orchestrator",
        "iteration": state["iteration"],
        # A started_at keeps this step in the chat's "Recent steps" after a turn (autocode_chat_progress).
        "started_at": started_at,
        "finished_at": s.now(),
        "runner_owned": True,
        "exit_code": 0,
        "batch_id": batch["id"] if batch else None,
        "engine": "runner",
        "duration_seconds": 0,
        "metrics": {"provider_tokens": {"input_tokens": 0, "output_tokens": 0}},
        "summary": (
            "No tasks can be built in parallel now; one Builder takes the next task"
            if not batch
            else "No Builder finished in parallel; building serially"
            if batch["status"] == "DEFERRED" and member_failure.summary(batch)
            else "Every Builder deferred its stronger attempt; building serially"
            if batch["status"] == "DEFERRED"
            else "Integrated independent Builders; awaiting validation"
        ),
    }
    if batch and (stopped := member_failure.summary(batch)):
        record["summary"] += ". " + stopped
    output = run_dir / "orchestration" / ("dispatch-" + uuid.uuid4().hex[:12] + ".json")
    record["output"] = str(output)
    s.atomic_json(output, record)
    state.setdefault("stages", []).append(record)
    state.setdefault("history", []).append(record)
    autocode_status.persist(run_dir / "state.json", state)
    return record


def try_request_retry(state: RunState, run_dir, selected, *, issued=None):
    """Reject invalid CLI selections without replacing the saved operational pause."""
    candidate = copy.deepcopy(state)
    try:
        request_retry(candidate, run_dir, selected, issued=issued)
    except ValueError as error:
        print(f"Input rejected: {error}", file=sys.stderr)
        return False
    cast(dict, state).clear()
    state.update(candidate)
    return True


def member_retry_refusal(state: RunState, selected, *, issued=None):
    return parallel_retry_admission.member_retry_refusal(
        state, selected, issued=issued, worker_alive=worker_alive, unverified=unverified
    )


def retry_frontier(state: RunState, run_dir, selected, *, issued=None):
    """The original stopped-worker approval/liveness frontier, without a commit."""
    if state.get("next_stage") == "builder":
        goals.execution_guard(state)
        s.assert_no_legacy_process(run_dir, Path(state["workspace"]))
    elif refused := member_retry_refusal(state, selected, issued=issued):
        raise refused


def request_retry(state: RunState, run_dir, selected, *, issued=None):
    """Explicitly retry a stopped serial milestone or named parallel members."""
    retry_frontier(state, run_dir, selected, issued=issued)
    if state.get("next_stage") == "builder":
        try:
            from . import autocode_builder_recovery as recovery
            from . import autocode_resolver_human as human
        except ImportError:
            import autocode_builder_recovery as recovery
            import autocode_resolver_human as human
        # Explicit resume may append an audited resolver epoch before reaching us.
        # The CLI verified this receipt before that bookkeeping changed its binding.
        public = human.current(state) or issued
        pause_status = None
        if public and state.get("status") == "WAITING_FOR_USER" and public["scope"] == "operational_exhaustion":
            proposal = state["resolver"]["human_escalations"][public["request_id"]]["identity"]["proposal"]
            pause_status = proposal["origin"].get("pause_status")
        recovery.request_serial_retry(state, selected, pause_status=pause_status)
        human.supersede_operational(state, "Operator explicitly retried the stopped serial Builder")
        autocode_status.persist(run_dir / "state.json", state)
        return
    batch = cast(dict, state["orchestration_batch"])
    rows = {row["milestone_id"]: row for row in batch["workers"]}
    worker_limits.assign_selected(state, run_dir, [rows[mid] for mid in selected], persist=autocode_status.persist)
    held = [
        result
        for mid in selected
        if (result := Path(rows[mid]["run_dir"]) / "result.json").exists()
        and s.read(result).get("status") == "BUILT"
        and unverified(rows[mid])
    ]
    try:
        from . import autocode_resolver_human as human
    except ImportError:
        import autocode_resolver_human as human
    human.supersede_operational(state, "Operator explicitly selected stopped Builder members for retry")
    for result in held:
        # Archived, not left for the relaunch to copy: a relaunch that dies before its
        # keeper arms leaves no receipt, and a held result must not then read as adoptable.
        os.replace(result, result.with_name("result-history-" + uuid.uuid4().hex[:12] + ".json"))
    for mid in selected:
        rows[mid]["retry_requested"] = True
    state.setdefault("user_events", []).append(
        {
            "kind": "builder_retry",
            "actor": "user_cli",
            "at": s.now(),
            "batch_id": batch["id"],
            "milestone_ids": list(selected),
        }
    )
    autocode_status.persist(run_dir / "state.json", state)


def retry_evidence(state: RunState, selected):
    """The exact current batch and retained result bytes after this owner's commit."""
    event = next(
        (
            event
            for event in reversed(state.get("user_events") or [])
            if isinstance(event, dict) and event.get("kind") == "builder_retry"
        ),
        None,
    )
    if event and event.get("mode") == "serial":
        try:
            from . import autocode_builder_recovery as recovery
        except ImportError:
            import autocode_builder_recovery as recovery
        return recovery.serial_retry_outcome(state, selected)
    batch = state.get("orchestration_batch")
    if not isinstance(batch, dict) or batch.get("status") != "BUILDING":
        return None
    rows = batch.get("workers") or []
    chosen = [row for row in rows if row.get("milestone_id") in selected]
    if len(chosen) != len(selected) or any(row.get("retry_requested") is not True for row in chosen):
        return None
    event = next(
        (event for event in reversed(state.get("user_events") or []) if event.get("kind") == "builder_retry"), None
    )
    if not event or event.get("batch_id") != batch.get("id") or event.get("milestone_ids") != list(selected):
        return None
    files = {}
    for row in rows:
        directory = Path(row["run_dir"])
        for path in (directory / "result.json", *sorted(directory.glob("result-history-*.json"))):
            if path.is_file():
                files[str(path)] = s.file_hash(path)
    return {"batch": copy.deepcopy(batch), "event": copy.deepcopy(event), "files": files}


def validate_retry_evidence(state: RunState, selected, evidence):
    """Repeat the original member/approval/liveness gates and exact byte binding."""
    if isinstance(evidence, dict) and evidence.get("mode") == "serial":
        # The serial owner can route its committed repair to Resolver. Current
        # next_stage therefore cannot select which owner's frontier to repeat.
        goals.execution_guard(state)
        s.assert_no_legacy_process(Path(state["run_dir"]), Path(state["workspace"]))
    else:
        retry_frontier(state, Path(state["run_dir"]), selected)
    if retry_evidence(state, selected) != evidence:
        raise ValueError("Stopped Builder retry evidence changed; no work was started")
