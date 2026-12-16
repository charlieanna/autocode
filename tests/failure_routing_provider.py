#!/usr/bin/env python3
"""Isolated #610 provider faults; all ordinary stages use the existing fixture."""

import io
import json
import os
import runpy
import shlex
import sys
import time
import uuid
from pathlib import Path


def main():
    provider = runpy.run_path(os.environ["FAILURE_ROUTING_PROVIDER"])
    original = provider["main"]
    if sys.argv[1:] == ["login", "status"]:
        return original()
    prompt = sys.stdin.read()
    data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
    if data.get("report_repair"):
        data["stage"] = data["original"]["stage"] + "_report_repair"
    log = Path(os.environ["FAILURE_ROUTING_TRACE"])

    def record(event, **extra):
        with log.open("a") as stream:
            stream.write(
                json.dumps(
                    dict(
                        event=event,
                        stage=data["stage"],
                        model=sys.argv[sys.argv.index("--model") + 1],
                        pid=os.getpid(),
                        argv=sys.argv[1:],
                        workspace=str(Path.cwd()),
                        handoff=data,
                        **extra,
                    )
                )
                + "\n"
            )

    record("call")
    session = sys.argv[sys.argv.index("resume") + 1] if "resume" in sys.argv else str(uuid.uuid4())
    if data["stage"] == "investigate_stuck" and sys.argv[sys.argv.index("--model") + 1] == os.environ.get(
        "FAILURE_ROUTING_QUOTA_MODEL"
    ):
        assert data.get("builder_failure"), "The quota fault requires a real Builder classification"
        assert sys.argv[sys.argv.index("--sandbox") + 1] == "read-only"
        print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
        error = (
            {"statusCode": 401, "message": "Authentication failed"}
            if os.environ.get("FAILURE_ROUTING_STOP_KIND")
            else {"message": "subscription usage limit reached"}
        )
        print(json.dumps({"type": "error", "error": error}), flush=True)
        raise SystemExit(3)
    retained_rework = os.environ.get("FAILURE_ROUTING_RETAINED_REWORK") == "1"
    if data["stage"] == "investigate_stuck_report_repair":
        result = json.loads(Path(data["original"]["output"]).read_text())
        if os.environ.get("FAILURE_ROUTING_MALFORMED_DIAGNOSIS"):
            # Repair report format only, preserving the pinned cause/ID/refs/probe.
            result["example"] = result["diagnosis"]
        print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
        Path(sys.argv[sys.argv.index("-o") + 1]).write_text(json.dumps(result))
        record("preserved_diagnosis_repair", report=result)
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 10}}), flush=True)
        return
    failure = data.get("builder_failure")
    if data["stage"] == "investigate_stuck" and failure:
        choice = os.environ.get("FAILURE_ROUTING_DIAGNOSIS", "unknown")
        refs = failure["evidence_refs"]
        report = Path(failure["record"]["output"])
        if choice in ("execution", "stale"):
            if retained_rework and failure["record"].get("stage") == "review_completion":
                diagnosis = "The saved Reviewer blocker identifies the approved greeting that the first Builder did not deliver."
                condition = (
                    "assert r['status']=='BLOCKED' and r['user_request']['kind']=='blocker'; "
                    + "assert r['task_id']=="
                    + repr(failure["binding"]["task_id"])
                    + "; "
                    + "assert r['contract_hash']=="
                    + repr(failure["binding"]["contract_hash"])
                    + "; "
                    + "from pathlib import Path; assert not Path('main.py').exists()"
                )
            else:
                diagnosis = "The prescribed check actually failed on the unchanged implementation."
                condition = "assert 'check exit=1' in r['results']"
        elif choice == "plan":
            diagnosis = "The approved milestone prints goodbye, but the original goal requires hello. The milestone check passes without satisfying that goal."
            condition = "assert 'check exit=0' in r['results']"
        else:
            diagnosis = "The Builder returned without a source change. This alone does not establish an execution defect or a faulty approach."
            condition = ""
        probe = (
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import json; r=json.load(open(" + repr("run/" + report.name) + ")); " + condition,
                ]
            )
            if condition
            else ""
        )
        needs_user = bool(os.environ.get("FAILURE_ROUTING_NEEDS_USER"))
        routable = choice in ("execution", "plan", "stale") and not needs_user
        counterexample = {"file": "", "find": "", "replace": ""}
        if probe:
            original_report = report.read_text()
            opposite = json.loads(original_report)
            if retained_rework and failure["record"].get("stage") == "review_completion":
                opposite["status"] = "COMPLETE"
            else:
                opposite["results"] = ["check exit=1" if choice == "plan" else "check exit=0"]
            counterexample = {
                "file": "run/" + report.name,
                "find": original_report,
                "replace": json.dumps(opposite),
            }
        result = dict(
            diagnosis=diagnosis,
            cause="needs_user" if needs_user else "other",
            guidance=diagnosis if routable else "",
            recommendation="retry" if routable else "pause",
            user_question="",
            evidence_refs=[str(report)],
            example=diagnosis,
            probe=probe,
            counterexample=counterexample,
            project_notes=[],
            untestable="" if probe else "An empty source diff cannot distinguish the cause.",
            failure_class="execution" if choice == "stale" else choice,
            failure_id="stale-incident" if choice == "stale" else failure["failure_id"],
        )
        if needs_user:
            result["user_question"] = "Should this run stop or continue with the existing approved scope?"
        assert str(report) in refs
        record("diagnosis", report=result)
        session = sys.argv[sys.argv.index("resume") + 1] if "resume" in sys.argv else str(uuid.uuid4())
        print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
        if os.environ.get("FAILURE_ROUTING_HOLD"):
            (log.parent / "investigator-ready").write_text(str(os.getpid()))
            deadline = time.monotonic() + 30
            while not (log.parent / "release-investigator").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            if not (log.parent / "release-investigator").exists():
                raise SystemExit(8)
        delivered = dict(result)
        if os.environ.get("FAILURE_ROUTING_MALFORMED_DIAGNOSIS"):
            delivered.pop("example")
        Path(sys.argv[sys.argv.index("-o") + 1]).write_text(json.dumps(delivered))
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 10}}), flush=True)
        return
    sys.stdin = io.StringIO(prompt)
    scope_spec_path = os.environ.get("FAILURE_ROUTING_SCOPE_EXCLUSION_SPEC")
    scope_spec = json.loads(Path(scope_spec_path).read_text()) if scope_spec_path else None
    if scope_spec and data["stage"] == "builder":
        builder_calls = sum(
            row["event"] == "call" and row["stage"] == "builder"
            for row in (json.loads(line) for line in log.read_text().splitlines())
        )
        if builder_calls >= 2:
            preserve_path = scope_spec.get("preserve_file")
            if preserve_path:
                record(
                    "candidate_check",
                    path=preserve_path,
                    content=Path(preserve_path).read_text() if Path(preserve_path).is_file() else None,
                    open_findings=data.get("open_findings") or [],
                    repair_plan=data.get("repair_plan"),
                )
            spec = json.loads(Path(os.environ["BUILD_AUDIT_SPEC"]).read_text())
            if scope_spec.get("repair_mode") == "bad":
                bad_file = scope_spec["violating_file"]
                comment = scope_spec.get("bad_comment_prefix", "//") + f" bad repair attempt {builder_calls}\n"
                spec["payloads"]["M1"] = {bad_file: Path(bad_file).read_text() + comment}
            else:
                spec["payloads"]["M1"] = dict(scope_spec["repaired_payloads"])
            candidate_spec = log.parent / (f"scope-repair-{builder_calls}-{os.getpid()}.json")
            candidate_spec.write_text(json.dumps(spec))
            os.environ["BUILD_AUDIT_SPEC"] = str(candidate_spec)
    elif scope_spec and data["stage"] == "tester" and scope_spec.get("repaired_payloads"):
        spec = json.loads(Path(os.environ["BUILD_AUDIT_SPEC"]).read_text())
        spec["payloads"]["M1_repaired"] = dict(scope_spec["repaired_payloads"])
        tester_spec = log.parent / (f"scope-tester-{os.getpid()}.json")
        tester_spec.write_text(json.dumps(spec))
        os.environ["BUILD_AUDIT_SPEC"] = str(tester_spec)
    correcting = os.environ.get("FAILURE_ROUTING_REWORK") == "correct"
    corrected_objective = "Correct original goal: CLI prints hello instead of goodbye"
    corrected_check = (
        "import subprocess,sys; assert subprocess.check_output([sys.executable,'main.py'],text=True) == 'hello\\n'"
    )
    corrected = (data.get("current_task") or {}).get("objective") == corrected_objective
    if correcting and corrected:
        # Scripted model follows the fresh task's corrected approach. This is a
        # provider input fixture, never a contract or runner-state replacement.
        spec = json.loads(Path(os.environ["BUILD_AUDIT_SPEC"]).read_text())
        # A corrected delivery, like any other, ships the test that proves it (#2474). The
        # original goodbye code had no tests, so the delivery also keeps one test of the behavior
        # it preserves (a clean one-line CLI) that passes on the original and on the fix (#2259).
        corrected_tests = provider["HELLO_TESTS"] + (
            "    def test_cli_prints_one_clean_line(self):\n"
            "        result = subprocess.run([sys.executable, 'main.py'], capture_output=True, text=True)\n"
            "        self.assertEqual((0, 1, ''), (result.returncode, len(result.stdout.splitlines()), result.stderr))\n"
        )
        spec["payloads"]["M1"] = {"main.py": "print('hello')\n", "test_main.py": corrected_tests}
        spec["checks"]["M1"] = corrected_check
        spec["complete_product"] = True
        spec["contract"]["milestones"][0]["objective"] = corrected_objective
        spec["contract"]["milestones"][0]["affected_paths"] = ["main.py", "test_main.py"]
        candidate_spec = log.parent / ("corrected-provider-" + str(os.getpid()) + ".json")
        candidate_spec.write_text(json.dumps(spec))
        os.environ["BUILD_AUDIT_SPEC"] = str(candidate_spec)
    original()
    if scope_spec and data["stage"] in ("review_completion", "resolve"):
        output = Path(sys.argv[sys.argv.index("-o") + 1])
        result = json.loads(output.read_text())
        violating = Path(scope_spec["violating_file"])
        present = violating.is_file() and scope_spec["violation_marker"] in violating.read_text()
        open_ids = [row["id"] for row in data.get("open_findings") or [] if isinstance(row, dict) and row.get("id")]
        criteria_ids = [
            row["id"] for row in (data.get("goal_contract") or {}).get("body", {}).get("acceptance_criteria") or []
        ]
        if data["stage"] == "review_completion":
            if present:
                if scope_spec.get("block_as_goal_change"):
                    result.update(
                        status="BLOCKED",
                        blocker=scope_spec["block_reason"],
                        user_request=dict(
                            kind="goal_change",
                            discovered=scope_spec["finding"],
                            impact=scope_spec["block_reason"],
                            decision_needed="Approve expanding scope or revert the unapproved product change?",
                            options=["Keep approved scope and revert", "Expand the approved scope"],
                            proposed_delta="",
                        ),
                    )
                else:
                    reemit = not (open_ids and scope_spec.get("keep_open_ledger_only"))
                    result.update(
                        status="REWORK",
                        next_objective=scope_spec["rework_objective"],
                        affected_paths=scope_spec.get("rework_paths") or result["affected_paths"],
                        findings=(
                            [
                                dict(
                                    id="",
                                    severity="high",
                                    blocking=True,
                                    finding=scope_spec["finding"],
                                    evidence=scope_spec["finding_evidence"],
                                )
                            ]
                            if reemit
                            else []
                        ),
                        finding_dispositions=[],
                        evidence=[scope_spec["finding_evidence"]],
                        next_task=dict(
                            kind="implement",
                            milestone_id="M1",
                            requirements=[scope_spec["rework_requirement"]],
                            acceptance_criteria=criteria_ids,
                            validation_plan=[scope_spec["validation_command"]],
                            findings=open_ids if not reemit else [],
                        ),
                    )
                record("scope_review_rejection", report=result)
                output.write_text(json.dumps(result))
            elif open_ids:
                result["finding_dispositions"] = [
                    dict(
                        id=fid,
                        disposition="resolved",
                        evidence=f"Verified {scope_spec['violating_file']} no longer contains disallowed declarations",
                    )
                    for fid in open_ids
                ]
                record("scope_review_resolved", report=result)
                output.write_text(json.dumps(result))
        elif data["stage"] == "resolve":
            result.update(
                status="REWORK",
                diagnosis=scope_spec["resolver_diagnosis"],
                next_objective=scope_spec["rework_objective"],
                affected_paths=scope_spec.get("rework_paths") or result["affected_paths"],
                recovery_change=None,
                evidence=[data["resolution_request"]["source_output"]],
                next_task=dict(
                    kind="implement",
                    milestone_id="M1",
                    requirements=[scope_spec["rework_requirement"]],
                    acceptance_criteria=criteria_ids,
                    validation_plan=[scope_spec["validation_command"]],
                    findings=open_ids,
                ),
            )
            record("scope_resolver_rework", report=result)
            output.write_text(json.dumps(result))
    if retained_rework:
        # Opted-in provider responses only: never read or alter runner state.
        output = Path(sys.argv[sys.argv.index("-o") + 1])
        result = json.loads(output.read_text())
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        modified = False
        if (
            data["stage"] == "builder"
            and sum(row["event"] == "call" and row["stage"] == "builder" for row in calls) == 1
        ):
            assert result["changed_files"] == [] and result["results"] == ["check exit=1"]
            result["user_request"] = dict(
                kind="blocker",
                discovered="The prescribed local check failed before the approved greeting artifact was delivered.",
                impact="The approved greeting remains unavailable.",
                decision_needed="Diagnose this saved execution before another Builder attempt.",
                options=["Diagnose the retained local failure", "Stop with the evidence preserved"],
                proposed_delta="",
            )
            modified = True
            record("retained_execution_blocker", report=result)
        elif data["stage"] == "review_completion" and (
            ((data.get("agent_request") or {}).get("request") or {}).get("kind") == "blocker"
        ):
            result.update(status="BLOCKED", user_request=data["agent_request"]["request"])
            result["blocker"] = result["user_request"]["decision_needed"]
            modified = True
            record("retained_blocker_review", report=result)
        elif data["stage"] == "resolve":
            result.update(
                status="REWORK",
                next_objective="Deliver the approved greeting after the local failure is diagnosed",
                recovery_change=None,
                diagnosis="The saved Reviewer blocker requires the unfinished approved implementation, without a scope change.",
                evidence=[data["resolution_request"]["source_output"]],
            )
            assert result["next_task"]["kind"] == "implement"
            modified = True
            record("retained_rework", report=result)
        if modified:
            output.write_text(json.dumps(result))
    rework = os.environ.get("FAILURE_ROUTING_REWORK")
    if (
        data["stage"] in ("review_completion", "resolve")
        and rework == "unchanged"
        or data["stage"] in ("review_completion", "resolve")
        and correcting
        and not corrected
    ):
        output = Path(sys.argv[sys.argv.index("-o") + 1])
        result = json.loads(output.read_text())
        result["status"] = "REWORK"
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        investigation = next(row for row in rows if row["event"] == "diagnosis")
        result["evidence"] = investigation["report"]["evidence_refs"]
        if correcting:
            result["next_objective"] = corrected_objective
            # The corrected delivery ships its test (#2474), so the fresh task must own it.
            result["affected_paths"] = ["main.py", "test_main.py"]
            result["next_task"].update(
                kind="implement",
                milestone_id="M1",
                requirements=["Print hello to satisfy the original goal, not goodbye"],
                acceptance_criteria=["C1"],
                validation_plan=[corrected_check],
                findings=[],
            )
        record("corrected_rework" if correcting else "unchanged_rework", report=result)
        output.write_text(json.dumps(result))


if __name__ == "__main__":
    main()
