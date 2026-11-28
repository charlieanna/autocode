#!/usr/bin/env python3
"""Offline Builder fixture; a rendezvous verifies actual concurrent processes."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path


def _fixed_file():
    """A workspace file a scripted Tester's probe_reason names: a reason stands only when it names a path
    that exists in the workspace (tools/autocode_tester_probes.py)."""
    root = Path.cwd()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_file() and "." in path.name[1:] and not any(part.startswith(".") for part in relative.parts):
            return relative.as_posix()
    return ""


SOURCE_VERDICT = {
    "verdict": "PASS",
    "uncovered": [],
    "summary": "Offline fixture: every criterion traces to the brief",
}


def _cite(draft, data):
    """Trace criteria to the run's human sources (#595 / #1201)."""
    citations = [
        {"source_id": row["id"], "quote": row["text"]}
        for row in data.get("source_inventory") or []
        if isinstance(row, dict) and row.get("id") and row.get("text")
    ]
    if citations:
        for row in draft.get("acceptance_criteria") or []:
            row["sources"] = [dict(citation) for citation in citations]
    return draft


def _source_trace(draft):
    return {"out_of_scope": [], "negation_waivers": []}


def plan():
    from goal_fixtures import body

    draft = body(human=False)
    draft["accepted_assumptions"] = []
    draft["acceptance_criteria"] = [
        {
            "id": f"C{i}",
            "criterion": f"Output {i} works",
            "verification_method": f"Execute output {i}",
            "human_review": False,
            "sources": [],
        }
        for i in (1, 2, 3)
    ]
    draft["milestones"] = [
        {
            "id": f"M{i}",
            "objective": f"Output {i}",
            "acceptance_criteria": [f"C{i}"],
            "depends_on": [] if i < 3 else ["M1", "M2"],
            "affected_paths": [path],
        }
        for i, path in enumerate(("a.txt", "b.txt", "combined.txt"), 1)
    ]
    return draft


def report(data):
    if data["stage"] == "investigate_stuck":
        return {
            "diagnosis": "Offline fixture: it cannot diagnose; the run pauses as before.",
            "cause": "other",
            "guidance": "",
            "recommendation": "pause",
            "user_question": "",
            "evidence_refs": [],
            "example": "",
            "probe": "",
            "untestable": "",
        }
    if data["stage"] == "draft_plan":
        return {"contract": _cite(plan(), data), "summary": "Two independent outputs, then combine"}
    common = {
        "contract_revision": data["goal_contract"]["revision"],
        "contract_hash": data["goal_contract"]["hash"],
        "task_id": (data.get("current_task") or {}).get("id", ""),
        "deferred_backlog": [],
        "user_request": {
            "kind": "none",
            "discovered": "",
            "impact": "",
            "decision_needed": "",
            "options": [],
            "proposed_delta": "",
        },
    }
    if data["stage"] == "tester":
        command = [
            sys.executable,
            "-c",
            "from pathlib import Path; print({p:Path(p).read_text() for p in ('a.txt','b.txt','combined.txt') if Path(p).exists()})",
        ]
        checked = subprocess.run(command, capture_output=True, text=True)
        print(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "check",
                        "type": "command_execution",
                        "command": shlex.join(command),
                        "exit_code": checked.returncode,
                        "aggregated_output": checked.stdout,
                    },
                }
            )
        )
        done = Path("combined.txt").exists()
        value = {
            **common,
            "verdict": "PASS",
            "checks_run": ["read-outputs"],
            "findings": [],
            "unverified_criteria": [] if done else ["C3"],
            "checks": [{"command": shlex.join(command), "exit_code": 0, "evidence_ref": "event:check"}],
            "criterion_results": [
                {"id": f"C{i}", "status": "PASS" if i < 3 or done else "NOT_VERIFIED", "evidence_refs": ["event:check"]}
                for i in (1, 2, 3)
            ],
            # The scripted Tester reads the outputs once and varies no input, so it records why for each PASS
            # criterion (autocode_tester_probes).
            "end_to_end_result": {
                "status": "PASS" if done else "NOT_VERIFIED",
                "summary": "Read combined output" if done else "Inputs pass; combined output is not built yet",
                "evidence_refs": ["event:check"],
                "technical_result": None,
                "pending_human_criteria": [],
            },
            "finding_dispositions": [],
        }
        for row in value["criterion_results"]:
            if row["status"] == "PASS":
                row["probe_reason"] = (
                    f"Scripted Tester: {row['id']} is a fixed output file; no input can vary; {_fixed_file()} holds the input"
                )
        if data["current_task"].get("milestone_ids"):
            value["milestone_results"] = [
                {"milestone_id": mid, "status": "PASS", "summary": "Output executed", "evidence_refs": ["event:check"]}
                for mid in data["current_task"]["milestone_ids"]
            ]
        return value
    done = Path("combined.txt").exists() and bool(data.get("validation"))
    # After the parallel wave, the next milestone not yet built: one a member left to a serial Builder, then M3.
    paths = {"M1": "a.txt", "M2": "b.txt", "M3": "combined.txt"}
    unbuilt = [mid for mid in ("M1", "M2") if not Path(paths[mid]).exists()]
    mid = (unbuilt[0] if unbuilt else "M3") if data.get("validation") else "M1"
    value = {
        **common,
        "status": "COMPLETE" if done else "CONTINUE",
        "acceptance_criteria": [
            {**c, "status": "verified" if done else "unverified", "evidence": "event:check" if done else ""}
            for c in data["acceptance_criteria"]
        ],
        "next_objective": "" if done else "Build " + mid,
        "next_task": {
            "kind": "none" if done else "implement",
            "milestone_id": "" if done else mid,
            "requirements": [] if done else ["Produce output"],
            "acceptance_criteria": [] if done else ["C" + mid[1:] if mid != "M1" else "C1"],
            "validation_plan": [] if done else ["Read all outputs"],
            "findings": [],
        },
        "findings": [],
        "plan": ["Build outputs"],
        "affected_paths": [] if done else [paths[mid]],
        "evidence": ["event:check"],
        "blocker": "",
        "agreed_limitations": [],
        "finding_dispositions": [],
    }
    if (
        data["stage"] == "review_completion"
        and ((data.get("goal_contract") or {}).get("body") or {}).get("source_trace") is not None
    ):
        value["source_verdict"] = dict(SOURCE_VERDICT)
    return value


def repair_report(data):
    original = data["original"]
    result = json.loads(Path(original["output"]).read_text())
    if original.get("stage") == "builder":
        result.setdefault("summary", "Repaired report without replaying implementation")
    if isinstance(result.get("contract"), dict):
        _cite(result["contract"], data)
        if original.get("stage") in ("review_plan", "finalize_plan"):
            result.setdefault("source_trace", _source_trace(result["contract"]))
    return result


def write_report(result):
    if "--output-schema" in sys.argv:
        schema = json.loads(Path(sys.argv[sys.argv.index("--output-schema") + 1]).read_text())
        props = schema.get("properties", {})
        if "source_trace" in props:
            result.setdefault("source_trace", {"out_of_scope": [], "negation_waivers": []})
        if "source_verdict" in props:
            result.setdefault(
                "source_verdict",
                {"verdict": "PASS", "uncovered": [], "summary": "Scripted: every criterion traces to the brief"},
            )
        if "ambiguity_audit" in props:
            rest = {"status": "not_applicable", "refs": []}
            result.setdefault(
                "ambiguity_audit",
                {
                    "outcome_scope": {"status": "specified_in_source", "refs": ["task"]},
                    "inputs_and_edge_cases": dict(rest),
                    "error_and_failure_behavior": dict(rest),
                    "compatibility_and_callers": dict(rest),
                    "ux_and_output_contract": dict(rest),
                    "state_and_side_effects": dict(rest),
                },
            )
        if "approach" in props:
            result.setdefault(
                "approach", {"summary": "", "pieces": [], "band": "", "alternatives": [], "out_of_scope": []}
            )
            if "findings" in props:
                # #4237: no source settles the scripted discussion, so it answers with one evidence gap.
                ids = [str(r["id"]) for r in result.get("requirements") or [] if isinstance(r, dict) and r.get("id")]
                gap = {
                    "requirement_ids": ids,
                    "kind": "evidence_gap",
                    "statement": "The scripted provider read no source that settles this.",
                    "evidence": [],
                    "would_settle": "A real model reading the repository.",
                }
                answers = not (result.get("required_behaviors") or result.get("acceptance_tests"))
                result.setdefault("findings", [gap] if answers else [])
        if "counterexample" in props:
            result.setdefault("counterexample", {"file": "", "find": "", "replace": ""})
        if "project_notes" in props:
            result.setdefault("project_notes", [])
    Path(sys.argv[sys.argv.index("-o") + 1]).write_text(json.dumps(result))


def finished():
    """The terminal row; AUTOCODE_BUILDER_COST_USD makes the provider report what each request cost."""
    row = {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 10}}
    if os.environ.get("AUTOCODE_BUILDER_COST_USD"):
        row["cost_usd"] = float(os.environ["AUTOCODE_BUILDER_COST_USD"])
    print(json.dumps(row))


def main():
    if sys.argv[1:] == ["login", "status"]:
        print("Logged in using ChatGPT (offline fixture)")
        return
    data = json.loads(sys.stdin.read().split("CURRENT HANDOFF DATA\n", 1)[1])
    if "acceptance_criteria_ref" in data:
        data["acceptance_criteria"] = [
            {k: c[k] for k in ("id", "criterion")} for c in data["goal_contract"]["body"]["acceptance_criteria"]
        ]
    session = sys.argv[sys.argv.index("resume") + 1] if "resume" in sys.argv else str(uuid.uuid4())
    print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
    if data.get("report_repair"):
        result = repair_report(data)
        write_report(result)
        finished()
        return
    if data["stage"] != "builder":
        write_report(report(data))
        finished()
        return
    task = data["current_task"]
    marker = Path(os.environ["AUTOCODE_BUILDER_BARRIER"])
    marker.mkdir(exist_ok=True)
    (marker / task["milestone_id"]).write_text(
        json.dumps({"started": time.time(), "pid": os.getpid(), "workspace": str(Path.cwd())})
    )
    deadline = time.monotonic() + 10
    while len(list(marker.iterdir())) < 2:
        if time.monotonic() > deadline:
            raise RuntimeError("Builders were not concurrent")
        time.sleep(0.02)
    if os.environ.get("AUTOCODE_BUILDER_QUOTA_FAIL_ONCE") == task["milestone_id"]:
        once = Path(data["state_file"]).parent / "quota-failed-once"
        if not once.exists():
            once.write_text(task["milestone_id"])
            print(json.dumps({"type": "error", "error": {"message": "subscription usage limit reached"}}), flush=True)
            raise SystemExit(2)
    if os.environ.get("AUTOCODE_BUILDER_RESULT_STATUS") == task["milestone_id"]:
        print(json.dumps({"type": "error", "error": {"message": "Selected model is at capacity"}}), flush=True)
        raise SystemExit(2)
    if os.environ.get("AUTOCODE_BUILDER_FAIL") == task["milestone_id"]:
        raise SystemExit(9)
    # Only in a parallel member's own checkout (under .autocode/builders/): the same milestone built serially works.
    if os.environ.get("AUTOCODE_BUILDER_FAIL_ISOLATED") == task["milestone_id"] and "/.autocode/builders/" in str(
        Path.cwd()
    ):
        raise SystemExit(9)
    paths = task["affected_paths"]
    for name in paths:
        p = Path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith(".remove"):
            p.unlink()
        elif name.endswith(".link"):
            p.symlink_to("a.txt")
        elif name.endswith(".bin"):
            p.write_bytes(b"\x00\xffbinary\x00")
        else:
            content = task["milestone_id"] + "\n"
            if "Append the SHA-256 digest of the milestone ID." in task["requirements"]:
                content += hashlib.sha256(task["milestone_id"].encode()).hexdigest() + "\n"
            p.write_text(content)
            if name.endswith(".sh"):
                p.chmod(0o755)
    commands = []
    if "Verify the output checksum." in task["validation_plan"]:
        command = [
            sys.executable,
            "-c",
            "import hashlib,sys; from pathlib import Path; "
            "rows=[Path(p).read_text().splitlines() for p in sys.argv[1:]]; "
            "assert all(len(r)==2 and r[1]==hashlib.sha256(r[0].encode()).hexdigest() for r in rows)",
            *paths,
        ]
        checked = subprocess.run(command, capture_output=True, text=True)
        commands.append(shlex.join(command))
        print(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "checksum",
                        "type": "command_execution",
                        "command": commands[-1],
                        "exit_code": checked.returncode,
                        "aggregated_output": checked.stdout + checked.stderr,
                    },
                }
            ),
            flush=True,
        )
        checked.check_returncode()
    if os.environ.get("AUTOCODE_BUILDER_ESCAPE") == task["milestone_id"]:
        Path("outside.txt").write_text("out of scope")
    if os.environ.get("AUTOCODE_BUILDER_STRAY") == task["milestone_id"]:
        # A live Builder resolved its paths against the shared parent workspace (the directory
        # above .autocode/builders/) instead of its worktree: the same file lands in both.
        parent = Path.cwd().resolve().parents[3]
        for name in paths:
            (parent / name).parent.mkdir(parents=True, exist_ok=True)
            (parent / name).write_text("stray " + task["milestone_id"] + "\n")
    evidence = Path(data["state_file"]).parent / (task["id"] + "-evidence.txt")
    evidence.write_text("Fixture outputs written: " + ", ".join(paths))
    result = {
        "summary": "Fixture built " + task["milestone_id"],
        "changed_files": paths,
        "commands_run": commands,
        "results": ["Written"],
        "remaining_risks": [],
        "evidence_refs": [str(evidence)],
        "addressed_requirements": task["requirements"],
        "untested_behavior": [],
        "recommended_checks": [],
        "contract_revision": data["goal_contract"]["revision"],
        "contract_hash": data["goal_contract"]["hash"],
        "task_id": task["id"],
        "deferred_backlog": [],
        "user_request": {
            "kind": "none",
            "discovered": "",
            "impact": "",
            "decision_needed": "",
            "options": [],
            "proposed_delta": "",
        },
    }
    if os.environ.get("AUTOCODE_BUILDER_BAD_REPORT") == task["milestone_id"]:
        result.pop("summary")
    write_report(result)
    finished()


if __name__ == "__main__":
    main()
