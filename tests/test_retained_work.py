"""Retained Builder work across attempts: a compiled program a build left behind is not source.

A live Go run's `go build .` wrote ./policy into the repository (2026-09-29). The serial scope gate
already excused it (autocode_assignment.build_output); the retained-work routes must too, and must
not hand it to the Validator as a changed file.
"""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_builder_failure as builder_failure
import autocode_resolver_recovery as resolver_recovery
import autocode_retained_work as retained_work
import autocode_util as util

ELF = b"\x7fELF\x02\x01\x01" + b"\0" * 64


class RetainedWorkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.workspace = self.dir / "project"
        (self.workspace / "src").mkdir(parents=True)
        (self.workspace / "src" / "new.go").write_text("package src\n")

    def snapshot(self, name, files, revision):
        path = self.dir / name
        path.write_text(json.dumps({"head": "h", "files": files, "revision": revision}))
        return str(path)

    def state(self, after_files):
        """A first attempt that left work, then a retry that changed nothing."""
        start = self.snapshot("a.before", {}, "r0")
        left = self.snapshot("a.after", after_files, "r1")
        first = {
            "stage": "builder",
            "iteration": 1,
            "task_id": "task-1",
            "started_at": "t1",
            "before_ref": start,
            "after_ref": left,
            "changed_files": sorted(after_files),
        }
        retry = {
            "stage": "builder",
            "iteration": 1,
            "task_id": "task-1",
            "started_at": "t2",
            "before_ref": left,
            "after_ref": self.snapshot("b.after", after_files, "r1"),
            "changed_files": [],
            "source_revision": "r1",
            "output": "terra-02.json",
        }
        state = {
            "workspace": str(self.workspace),
            "goal_contract": {"hash": "c"},
            "stages": [first],
            "current_task": {"id": "task-1", "kind": "implement", "affected_paths": ["src"]},
        }
        return state, retry

    def test_a_build_left_binary_is_neither_out_of_scope_nor_part_of_the_candidate(self):
        (self.workspace / "policy").write_bytes(ELF)
        state, retry = self.state({"src/new.go": "1", "policy": "executable:x"})
        self.assertEqual(
            {"source_revision": "r1", "retained_paths": ["src/new.go"]},
            retained_work.fresh_candidate(state, retry, "r1"),
        )

    def test_a_binary_alone_is_no_candidate(self):
        (self.workspace / "src" / "new.go").unlink()
        (self.workspace / "policy").write_bytes(ELF)
        state, retry = self.state({"policy": "executable:x"})
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))

    def test_any_other_file_outside_the_assignment_still_stops_the_route(self):
        (self.workspace / "notes.txt").write_text("stray\n")
        state, retry = self.state({"src/new.go": "1", "notes.txt": "n"})
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))
        (self.workspace / "policy").write_text("#!/bin/sh\n")  # executable text is not build output
        state, retry = self.state({"src/new.go": "1", "policy": "executable:x"})
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))

    def repaired_assignment(self):
        state, retry = self.state({"src/new.go": "1"})
        earlier = {**state["current_task"], "contract_hash": "c", "milestone_id": "M1"}
        state["task_archive"] = [earlier]
        state["current_task"] = {**earlier, "id": "repair-2", "source_revision": "r1"}
        retry["task_id"] = "repair-2"
        return state, retry

    def test_new_repair_assignment_retains_same_milestone_candidate_for_fresh_review(self):
        state, retry = self.repaired_assignment()
        self.assertEqual(
            {"source_revision": "r1", "retained_paths": ["src/new.go"], "origin_task_id": "task-1"},
            retained_work.fresh_candidate(state, retry, "r1"),
        )

    def test_repair_cannot_inherit_other_contract_milestone_scope_or_source(self):
        state, retry = self.repaired_assignment()
        for change in (
            {"contract_hash": "other"},
            {"milestone_id": "M2"},
            {"affected_paths": ["elsewhere"]},
            {"kind": "validate"},
        ):
            with self.subTest(change=change):
                modified = copy.deepcopy(state)
                modified["task_archive"][0].update(change)
                self.assertIsNone(retained_work.fresh_candidate(modified, retry, "r1"))
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "changed-again"))
        Path(state["stages"][0]["before_ref"]).unlink()
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))

    def reapproved_assignment(self):
        state, retry = self.repaired_assignment()
        events, history = [], []
        for revision in (1, 2):
            contract = {
                "task_id": "goal",
                "revision": revision,
                "body": {
                    "open_blocking_questions": [],
                    "permission_boundaries": ["Only src/"],
                    "constraints": ["Keep tests"],
                    "acceptance_criteria": [{"id": "C1", "criterion": "Source works"}],
                },
                "origin": "agent_plan",
            }
            contract["hash"] = util.digest({k: contract[k] for k in ("task_id", "revision", "body")})
            event = {"kind": "goal_approval", "actor": "user_cli", "token": f"r{revision}:{contract['hash']}"}
            contract.update(approval_status="approved", approval_event=event)
            events.append(event)
            history.append(contract)
        state.update(goal_contract=history[1], contract_history=history[:1], user_events=events, turns=[])
        state["task_archive"][0].update(contract_hash=history[0]["hash"], acceptance_criteria=["C1"])
        state["current_task"].update(contract_hash=history[1]["hash"], acceptance_criteria=["C1"])
        return state, retry

    def test_reapproved_same_scope_retains_real_candidate_only_for_fresh_review(self):
        state, retry = self.reapproved_assignment()
        before = copy.deepcopy(state)
        result = retained_work.fresh_candidate(state, retry, "r1")
        self.assertEqual(
            {"source_revision": "r1", "retained_paths": ["src/new.go"], "origin_task_id": "task-1"}, result
        )
        self.assertEqual(before, state)
        state["contract_history"][0].update(approval_status="draft", approval_event=None)
        self.assertEqual(result, retained_work.fresh_candidate(state, retry, "r1"))

    def additive_plan(self, *, original="Source works"):
        state, retry = self.reapproved_assignment()
        contract = state["goal_contract"]
        criteria = contract["body"]["acceptance_criteria"]
        criteria[0].update(criterion=original, verification_method="test: test_working")
        criteria.append({"id": "C2", "criterion": "Check relocated tests"})
        contract["hash"] = util.digest({key: contract[key] for key in ("task_id", "revision", "body")})
        contract["approval_event"]["token"] = f"r2:{contract['hash']}"
        state["current_task"].update(contract_hash=contract["hash"], acceptance_criteria=["C2", "C1"])
        return state, retry

    def test_adding_approved_checks_sends_the_exact_retained_source_for_fresh_proof(self):
        state, retry = self.additive_plan()
        before = copy.deepcopy(state)
        self.assertEqual(
            {"source_revision": "r1", "retained_paths": ["src/new.go"], "origin_task_id": "task-1"},
            retained_work.fresh_candidate(state, retry, "r1"),
        )
        self.assertEqual(before, state)
        self.assertFalse(retained_work._reapproved_scope(state, state["task_archive"][0], state["current_task"]))

    def test_added_checks_cannot_transfer_replaced_criteria_or_unproven_source(self):
        state, retry = self.additive_plan(original="Replace the old behavior")
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))
        for change in (
            lambda s: s["current_task"].update(acceptance_criteria=["C2"]),
            lambda s: s["current_task"]["acceptance_criteria"].append("unapproved"),
            lambda s: s["current_task"].update(source_revision="drift"),
            lambda s: s["task_archive"][0].update(acceptance_criteria=[]),
            lambda s: s["stages"][0].update(rolled_back=True),
            lambda s: s["stages"][0].pop("after_ref"),
            lambda s: s["stages"][0].update(after_ref=self.snapshot("drift", {"src/new.go": "0"}, "r0")),
            lambda s: s["user_events"].pop(0),
        ):
            state, retry = self.additive_plan()
            change(state)
            self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))

    def test_reapproval_cannot_borrow_unapproved_changed_or_other_turn_work(self):
        state, retry = self.reapproved_assignment()
        controls = [
            lambda s: s["user_events"].pop(0),
            lambda s: s["goal_contract"].update(approval_status="draft"),
            lambda s: s["task_archive"][0].update(acceptance_criteria=["C2"]),
            lambda s: s["task_archive"][0].update(affected_paths=["elsewhere"]),
            lambda s: s["task_archive"][0].update(milestone_id="M2"),
            lambda s: s["task_archive"][0].update(rolled_back=True),
            lambda s: s["contract_history"][0]["body"].update(permission_boundaries=["Other scope"]),
            lambda s: s.update(turns=[{"event_id": "absent-turn"}]),
        ]
        for change in controls:
            modified = copy.deepcopy(state)
            change(modified)
            self.assertIsNone(retained_work.fresh_candidate(modified, retry, "r1"))
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "changed-source"))

    def held_reapproval(self):
        state, retry = self.reapproved_assignment()
        output = self.dir / "builder-02.json"
        output.write_text("{}")
        retry.update(output=str(output.resolve()), exit_code=0)
        state["stages"].append(retry)
        evidence = builder_failure.evidence(state, retry)
        builder_failure.hold(
            state,
            evidence,
            "PAUSED_BUILDER_CLASSIFICATION",
            "Builder completed an implementation attempt without source changes",
        )
        state["status"] = "RUNNING"  # The caller has explicitly resumed the saved pause.
        return state, retry

    def test_explicit_resume_retires_only_the_proven_reapproval_no_change_hold(self):
        state, retry = self.held_reapproval()
        before = copy.deepcopy(state)
        with patch.object(builder_failure.source_scope, "snapshot", return_value={"revision": "r1"}):
            builder_failure.dispatch_guard(state, "builder", self.workspace)
        before.pop("builder_failure_hold")
        self.assertEqual(before, state, "retire only the hold; keep all history, limits and proof requirements")

    def test_corrupt_evidence_other_holds_or_pending_ownership_do_not_release(self):
        for change in (
            lambda s, r: s["builder_failure_hold"].update(reason="Provider refused"),
            lambda s, r: s.update(active_stage="owned-stage"),
            lambda s, r: s.update(status="PAUSED_BUILDER_CLASSIFICATION"),
            lambda s, r: s["builder_failure_hold"].update(classification_retry={"pending": True}),
            lambda s, r: Path(r["output"]).write_text("corrupted"),
        ):
            state, retry = self.held_reapproval()
            change(state, retry)
            with patch.object(builder_failure.source_scope, "snapshot", return_value={"revision": "r1"}):
                with self.assertRaises(builder_failure.util.Paused):
                    builder_failure.dispatch_guard(state, "builder", self.workspace)
            self.assertIn("builder_failure_hold", state)

    def test_repair_does_not_hide_an_earlier_out_of_scope_edit(self):
        state, retry = self.repaired_assignment()
        after = Path(retry["after_ref"])
        data = json.loads(after.read_text())
        data["files"]["outside.txt"] = "stray"
        after.write_text(json.dumps(data))
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))

    def accepted_recheck(self):
        state, retry = self.state({"src/new.go": "1"})
        state["stages"] = []
        contract = {"task_id": "goal", "revision": 1, "body": {"open_blocking_questions": []}, "origin": "agent_plan"}
        contract["hash"] = util.digest({key: contract[key] for key in ("task_id", "revision", "body")})
        approval = {"actor": "user_cli", "token": f"r1:{contract['hash']}"}
        contract.update(approval_status="approved", approval_event=approval)
        state.update(goal_contract=contract, user_events=[approval])
        state["current_task"]["contract_hash"] = contract["hash"]
        meta = self.workspace / ".autocode/task-workspace.json"
        meta.parent.mkdir()
        receipt = {
            "snapshot": json.loads(Path(retry["before_ref"]).read_text()),
            "approved_plan": {"token": "r1:prior", "run_dir": "prior-run"},
            "verification": {"head": "h", "verdict": "PASS"},
        }
        meta.write_text(json.dumps({"accepted_recheck": receipt}))
        return state, retry, meta, receipt

    def test_exact_accepted_source_is_candidate_for_fresh_review_not_cached_credit(self):
        state, retry, _, _ = self.accepted_recheck()
        value = retained_work.fresh_candidate(state, retry, "r1")
        self.assertEqual(
            {
                "source_revision": "r1",
                "retained_paths": [],
                "accepted_recheck": True,
                "prior_approved_plan": "r1:prior",
            },
            value,
        )
        self.assertNotIn("validation", value)
        self.assertNotIn("completion", value)

    def test_unchanged_recheck_requires_fresh_approval_exact_source_and_current_task(self):
        state, retry, _, _ = self.accepted_recheck()
        for change in ({"approval_status": "draft"}, {"approval_event": {"actor": "user", "token": "old"}}):
            modified = copy.deepcopy(state)
            modified["goal_contract"].update(change)
            self.assertIsNone(retained_work.fresh_candidate(modified, retry, "r1"))
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "different"))
        for fields in ({"task_id": "other"}, {"rolled_back": True}):
            self.assertIsNone(retained_work.fresh_candidate(state, {**retry, **fields}, "r1"))
        Path(retry["after_ref"]).write_text(json.dumps({"head": "h", "revision": "r1", "files": {"different": "x"}}))
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))

    def test_revoked_rolled_back_or_checked_earlier_receipts_are_not_candidates(self):
        state, retry, meta, receipt = self.accepted_recheck()
        for key in ("rolled_back", "checked_earlier"):
            changed = copy.deepcopy(receipt)
            changed["verification"][key] = True
            meta.write_text(json.dumps({"accepted_recheck": changed}))
            self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))
        meta.write_text(json.dumps({"accepted_recheck": {**receipt, "revoked": True}}))
        self.assertIsNone(retained_work.fresh_candidate(state, retry, "r1"))


class OwnRepairSourceTests(unittest.TestCase):
    """The source a packet-bound Builder retry starts from: the packet's, or its own attempts' retained work.

    Live feature-stock-refusals run (2026-10-06): a rejected repair attempt kept its test edit, the runner
    removed the backup it wrote outside its assignment, and the retry's admission called that a stale handoff.
    """

    PACKET = {"path": "packet.json", "sha256": "p"}
    BOUND = {"stock.py": "s0", "tests/test_stock.py": "t0", "README.md": "d0"}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def snapshot(self, name, files, revision, head="h"):
        path = self.dir / name
        path.write_text(json.dumps({"head": head, "files": files, "revision": revision}))
        return str(path)

    def attempt(self, name, before, after, packet=PACKET, **row):
        return {
            "stage": "builder",
            "before_ref": self.snapshot(name + ".before", *before),
            "after_ref": self.snapshot(name + ".after", *after),
            "recovery_novelty": {"packet": packet},
            **row,
        }

    def rejected(self):
        """The live attempt: a test edit in scope and a backup the runner then removed."""
        left = {**self.BOUND, "tests/test_stock.py": "t1", "stock_current.py": "s0"}
        return [
            {"stage": "resolve", "recovery_novelty": {"packet": self.PACKET}},
            self.attempt("builder-01", (self.BOUND, "r0"), (left, "r1"), rejected=True),
        ]

    def own(self, stages, files, head="h", bound="r0"):
        return retained_work.own_recovery_source(stages, bound, {"head": head, "files": files})

    def test_the_rejected_attempts_retained_edit_and_the_runners_cleanup_are_its_own_work(self):
        retained = {**self.BOUND, "tests/test_stock.py": "t1"}
        self.assertTrue(self.own(self.rejected(), retained))
        # An edit the runner restored to its bound content, or never removed, is still the attempt's own.
        self.assertTrue(self.own(self.rejected(), self.BOUND))
        self.assertTrue(self.own(self.rejected(), {**retained, "stock_current.py": "s0"}))

    def test_a_later_attempt_under_the_same_packet_carries_the_earlier_ones_work(self):
        later = {**self.BOUND, "tests/test_stock.py": "t1", "stock.py": "s2"}
        stages = [
            *self.rejected(),
            self.attempt(
                "builder-02", ({**self.BOUND, "tests/test_stock.py": "t1"}, "r1"), (later, "r2"), timed_out=True
            ),
        ]
        self.assertTrue(self.own(stages, later))
        self.assertFalse(self.own(stages, {**later, "stock.py": "s1"}))

    def test_any_other_change_is_not_autocodes_own(self):
        retained = {**self.BOUND, "tests/test_stock.py": "t1"}
        for name, files, head in (
            ("a person's edit of another file", {**retained, "README.md": "d1"}, "h"),
            ("a further edit of the retained file", {**retained, "tests/test_stock.py": "t2"}, "h"),
            ("a new file", {**retained, "notes.txt": "n"}, "h"),
            ("a deleted file", {key: value for key, value in retained.items() if key != "stock.py"}, "h"),
            ("a new commit", retained, "h2"),
        ):
            with self.subTest(name):
                self.assertFalse(self.own(self.rejected(), files, head))

    def test_a_head_the_attempt_moved_is_not_its_own_work(self):
        # A Builder that committed, reset or switched branches moved HEAD itself: fail closed.
        retained = {**self.BOUND, "tests/test_stock.py": "t1"}
        moved = [self.attempt("builder-01", (self.BOUND, "r0"), (retained, "r1", "h-commit"), rejected=True)]
        for head in ("h-commit", "h"):
            with self.subTest(head=head):
                self.assertFalse(self.own(moved, retained, head))

    def test_missing_evidence_or_another_starting_source_proves_nothing(self):
        retained = {**self.BOUND, "tests/test_stock.py": "t1"}
        self.assertFalse(self.own([], retained))
        self.assertFalse(self.own(self.rejected(), retained, bound="another-revision"))
        # An attempt that started from some other source is not in the chain from the bound one.
        other = [self.attempt("other", (self.BOUND, "r9"), (retained, "r1"))]
        self.assertFalse(self.own(other, retained))
        stages = self.rejected()
        Path(stages[-1]["after_ref"]).unlink()
        self.assertFalse(self.own(stages, retained))

    def test_the_runners_own_rounds_after_the_packet_and_a_timed_out_retry_are_its_own_work(self):
        """Live run 2026-11-20 (#3874 group): a repair Builder admitted under a packet, then the runner's
        own changed-code rework rounds, which carry no packet (#2815), then one that hit the 3600 s stage
        wall with partial edits. Its retry asked whether the tree was this packet's latest attempt's, saw
        the later rounds' work, and paused PAUSED_STALE_HANDOFF for a person to resume, which refused again."""
        first = {**self.BOUND, "stock.py": "s1"}
        second = {**first, "tests/test_stock.py": "t1"}
        partial = {**second, "stock.py": "s3", "tests/test_new.py": "n1"}
        stages = [
            self.attempt("builder-01", (self.BOUND, "r0"), (first, "r1")),
            {**self.attempt("builder-02", (first, "r1"), (second, "r2")), "recovery_novelty": None},
            {
                **self.attempt("builder-03", (second, "r2"), (partial, "r3")),
                "recovery_novelty": None,
                "timed_out": True,
            },
        ]
        self.assertTrue(self.own(stages, partial))
        # A person's edit on top of that work is still somebody else's change.
        self.assertFalse(self.own(stages, {**partial, "README.md": "d1"}))

        # The packet's Builder dispatch binds the packet's revision for that tree, and the current one
        # for a person's edit, which admission then refuses as a stale handoff.
        packet = {"binding": {"source_revision": "r0"}}
        for files, revision, bound in ((partial, "r3", "r0"), ({**partial, "README.md": "d1"}, "r4", "r4")):
            current = {"head": "h", "files": files, "revision": revision}
            with (
                self.subTest(revision=revision),
                patch.object(resolver_recovery.source_scope, "snapshot", return_value=current),
            ):
                state = {"stages": stages}
                self.assertEqual(bound, resolver_recovery._source_revision(state, "builder", self.PACKET, packet, "ws"))


if __name__ == "__main__":
    unittest.main()
