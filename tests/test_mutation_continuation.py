"""A bounded study advances through untouched sites, retaining authenticated failures."""

import contextlib
import copy
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import autocode_changed_code_continuation as continuation
import autocode_changed_code_evidence as policy
import autocode_changed_code_measurement as measurement
import autocode_changed_code_proof as changed_code
import autocode_command_receipt as command_receipt
import autocode_mutation_check as mutation
import autocode_mutation_checkpoint as checkpoint
import autocode_regression as regression
import autocode_util as util
import autocode_verify as verify

from tests import test_mutation_check as fixtures
from tests.test_verify import isolated_python


class CollectorTests(unittest.TestCase):
    setUp = fixtures.RunnerTests.setUp

    def collect(self, clock, calls, *, previous=None, forced=None):
        fake = fixtures.FakeRun(self.tree, fixtures.WEAK)

        def run(command, label, timeout):
            clock.now += 225
            calls.append(label)
            row = fake(command, label, timeout)
            row.update(output=str(self.evidence / f"{len(calls)}-{label}.log"), command=command)
            row["results"].update(skipped=[], total=2, collection_errors=[])
            if forced and label != "unmutated":
                row.update(forced)
            return row

        return mutation.collect_selected_tests(
            "unittest",
            fixtures.COMMAND,
            [fixtures.C1, fixtures.C2],
            self.tree,
            self.evidence,
            [("app.py", "modified")],
            lambda files: fixtures.DIFF,
            run,
            clock=clock,
            enforcement=True,
            previous=previous,
        )

    def test_resume_runs_only_unattempted_sites_and_keeps_survivors_and_kills(self):
        calls = []
        first = self.collect(fixtures.Clock(), calls)
        rows = first["files"][0]["mutants"]
        self.assertEqual(
            ["killed", "survived", "survived", "not_run", "not_run", "not_run"], [r["outcome"] for r in rows]
        )
        self.assertEqual(["unmutated", "mutant-01", "mutant-02", "mutant-03"], calls)
        saved = copy.deepcopy(first)
        calls.clear()
        final = self.collect(fixtures.Clock(), calls, previous=first)
        self.assertEqual(["unmutated", "mutant-04", "mutant-05", "mutant-06"], calls)
        self.assertEqual(saved, first, "the old report is immutable")
        self.assertEqual(rows[:3], final["files"][0]["mutants"][:3])
        self.assertNotIn("not_run", [row["outcome"] for row in final["files"][0]["mutants"]])
        self.assertEqual(fixtures.WINDOW, (self.tree / "app.py").read_text())

    def test_timeout_and_incomplete_attempt_are_retained_without_relaunch(self):
        for forced in ({"timed_out": True}, {"error": "capture incomplete"}):
            with self.subTest(forced=forced):
                calls = []
                first = self.collect(fixtures.Clock(), calls, forced=forced)
                calls.clear()
                final = self.collect(fixtures.Clock(), calls, previous=first)
                self.assertEqual(["unmutated", "mutant-04", "mutant-05", "mutant-06"], calls)
                self.assertEqual(first["files"][0]["mutants"][:3], final["files"][0]["mutants"][:3])

    @unittest.skipUnless(shutil.which("go"), "go is not installed")
    def test_go_continuation_keeps_observations_across_early_and_late_build_failures(self):
        # Dropping the call leaves m unused. Replacing return n with return nil fails later.
        (self.tree / "go.mod").write_text("module example.com/p\n\ngo 1.21\n")
        source = "package p\nfunc f(n int) int {\n m:=n\n println(m)\n if n > 4 {\n return n\n }\n return 1\n}\n"
        (self.tree / "app.go").write_text(source)
        (self.tree / "app_test.go").write_text(
            'package p\nimport "testing"\nfunc TestF(t *testing.T) { if f(5) != 5 { t.Fatal("wrong value") } }\n'
        )
        framework = verify.Framework("go", "go test ./...")
        calls, receipts, clock = [], [], fixtures.Clock()

        def run(command, label, timeout):
            calls.append(label)
            clock.now += 300
            receipt = verify.run_suite(framework, command, self.tree, self.evidence, label, timeout=timeout)
            receipts.append(receipt)
            return receipt

        def collect(previous=None):
            return mutation.collect_selected_tests(
                "go",
                "go test ./...",
                ["example.com/p::TestF"],
                self.tree,
                self.evidence,
                [("app.go", "modified")],
                lambda files: "diff --git a/app.go b/app.go\n--- a/app.go\n+++ b/app.go\n@@ -1,0 +3,4 @@\n",
                run,
                clock=clock,
                enforcement=True,
                previous=previous,
            )

        first = collect()
        self.assertTrue(first["collected"], first["note"])
        self.assertEqual(["unmutated", "mutant-01", "mutant-02"], calls)
        self.assertEqual(2, continuation.pending({"mutation_check": first}))
        calls.clear()
        final = collect(first)
        self.assertEqual(["unmutated", "mutant-03", "mutant-04"], calls)
        self.assertIsNone(checkpoint.replacement_error(first, final))
        self.assertEqual(0, continuation.pending({"mutation_check": final}))
        self.assertEqual(first["files"][0]["mutants"][0], final["files"][0]["mutants"][0])
        self.assertEqual(2, len(final["files"][0]["notes"]))
        envelope = measurement.mutation_envelope(
            final, source_revision="source", proof_context="proof", receipts=receipts, root=self.evidence
        )
        self.assertEqual(
            [(5, "killed"), (5, "survived")],
            [(m["line"], m["outcome"]) for m in envelope["files"][0]["mutants"]],
        )
        self.assertEqual(source, (self.tree / "app.go").read_text())

    def test_a_continuations_reference_does_not_spend_its_mutants_budget(self):
        first = self.collect(fixtures.Clock(), [])
        for outer, expected in (
            (None, ["unmutated", "mutant-04", "mutant-05", "mutant-06"]),
            (900, ["unmutated", "mutant-04"]),
        ):
            with self.subTest(outer=outer):
                clock, calls = fixtures.Clock(), []
                fake = fixtures.FakeRun(self.tree, fixtures.WEAK)

                def run(command, label, timeout, clock=clock, calls=calls, fake=fake):
                    clock.now += 800 if label == "unmutated" else 100
                    calls.append(label)
                    row = fake(command, label, timeout)
                    row.update(output=str(self.evidence / f"{len(calls)}-{label}.log"), command=command)
                    row["results"].update(skipped=[], total=2, collection_errors=[])
                    return row

                final = mutation.collect_selected_tests(
                    "unittest",
                    fixtures.COMMAND,
                    [fixtures.C1, fixtures.C2],
                    self.tree,
                    self.evidence,
                    [("app.py", "modified")],
                    lambda files: fixtures.DIFF,
                    run,
                    clock=clock,
                    deadline=None if outer is None else clock.now + outer,
                    enforcement=True,
                    previous=first,
                )
                # The 800 s reference leaves the window's whole budget to the remaining sites; a total
                # allowance the caller set still ends the window where it did.
                self.assertEqual(expected, calls)
                self.assertTrue(final["collected"])

    def test_changed_tests_or_policy_refuse_before_reference_launch(self):
        first = self.collect(fixtures.Clock(), [])
        for change in ("tests", "policy"):
            with self.subTest(change=change):
                prior = copy.deepcopy(first)
                if change == "tests":
                    prior["selected_tests"] = [fixtures.C1]
                else:
                    prior["execution_policy"] = "another-policy"
                calls = []
                result = self.collect(fixtures.Clock(), calls, previous=prior)
                self.assertFalse(result["collected"])
                self.assertEqual([], calls)

    def test_changed_site_or_source_reruns_the_file_instead_of_transferring_outcomes(self):
        # #4217: a file whose bytes or site inventory changed is re-planned and re-run; its prior
        # outcomes are not transferred, and the study is not refused wholesale.
        first = self.collect(fixtures.Clock(), [])
        for change in ("site", "source"):
            with self.subTest(change=change):
                prior = copy.deepcopy(first)
                if change == "site":
                    prior["files"][0]["mutants"][0]["site_id"] = "another-site"
                else:
                    (self.tree / "app.py").write_text(fixtures.WINDOW + "# changed bytes\n")
                calls = []
                result = self.collect(fixtures.Clock(), calls, previous=prior)
                self.assertTrue(result["collected"])
                self.assertEqual(["unmutated", "mutant-01", "mutant-02", "mutant-03", "mutant-04"], calls)
                (self.tree / "app.py").write_text(fixtures.WINDOW)

    def test_limited_or_unstarted_reference_records_the_budget_without_launching_a_site(self):
        first = self.collect(fixtures.Clock(), [])
        before = copy.deepcopy(first)
        for deadline in (0, 30):
            with self.subTest(deadline=deadline):
                calls = []

                def unavailable(command, label, timeout):
                    calls.append(label)
                    return {"output": str(self.evidence / "timed-out.log"), "timed_out": True, "exit_code": None}

                report = mutation.collect_selected_tests(
                    "unittest",
                    fixtures.COMMAND,
                    [fixtures.C1, fixtures.C2],
                    self.tree,
                    self.evidence,
                    [("app.py", "modified")],
                    lambda files: fixtures.DIFF,
                    unavailable,
                    clock=fixtures.Clock(),
                    deadline=deadline,
                    enforcement=True,
                    previous=first,
                )
                self.assertFalse(report["collected"])
                self.assertEqual([] if deadline == 0 else ["unmutated"], calls)
                reference = report["reference_attempt"]
                self.assertTrue(reference["budget_limited"])
                self.assertEqual(deadline, reference["timeout_seconds"])
                self.assertEqual(deadline == 0, reference.get("not_started", False))
                self.assertEqual(deadline != 0, reference["timed_out"])
                self.assertEqual(before, first)


OTHER = "def pick(n):\n    if n > 0:\n        return n\n    return 0\n"
OTHER_DIFF = "diff --git a/other.py b/other.py\n--- a/other.py\n+++ b/other.py\n@@ -1,0 +2,3 @@\n"
TWO_DIFFS = {"app.py": fixtures.DIFF, "other.py": OTHER_DIFF}


class PerFileRetentionTests(unittest.TestCase):
    """#4217: retention is per file, so editing one file between proofs keeps the others' observations.

    A deterministic fake ``run`` reports every selected test passing, so each site survives and the
    only thing under test is which sites are retained, re-run, and in what order. No model is launched.
    """

    def setUp(self):
        fixtures.RunnerTests.setUp(self)
        (self.tree / "other.py").write_text(OTHER)

    def collect(self, calls, *, previous=None):
        def run(command, label, timeout):
            calls.append(label)
            return {
                "output": str(self.evidence / f"{len(calls)}-{label}.log"),
                "command": command,
                "exit_code": 0,
                "timed_out": False,
                "duration_seconds": 0.5,
                "results": {
                    "complete": True,
                    "passed": [fixtures.C1, fixtures.C2],
                    "failed": [],
                    "skipped": [],
                    "total": 2,
                    "collection_errors": [],
                },
            }

        return mutation.collect_selected_tests(
            "unittest",
            fixtures.COMMAND,
            [fixtures.C1, fixtures.C2],
            self.tree,
            self.evidence,
            [("app.py", "modified"), ("other.py", "modified")],
            lambda chosen: TWO_DIFFS[chosen[0][0]],
            run,
            clock=fixtures.Clock(),
            enforcement=True,
            previous=previous,
        )

    def test_an_unchanged_file_keeps_its_outcomes_when_another_file_changes_bytes(self):
        calls = []
        first = self.collect(calls)
        self.assertTrue(first["collected"])
        app_rows = first["files"][0]["mutants"]
        other_rows = first["files"][1]["mutants"]
        self.assertEqual(6, len(app_rows))
        self.assertEqual(6, len(other_rows))
        # app.py is planned first (sites 01-06), other.py second (sites 07-12); every site ran.
        self.assertEqual(["unmutated", *[f"mutant-{n:02d}" for n in range(1, 13)]], calls)

        # The Builder edits only other.py; app.py's bytes are untouched.
        (self.tree / "other.py").write_text(OTHER + "# touched\n")
        calls.clear()
        second = self.collect(calls, previous=first)
        self.assertTrue(second["collected"])
        # app.py's authenticated outcomes are retained verbatim, not re-run.
        self.assertEqual(app_rows, second["files"][0]["mutants"])
        self.assertEqual(["unmutated", *[f"mutant-{n:02d}" for n in range(7, 13)]], calls)
        # other.py re-planned and re-ran: its outcomes carry this window's fresh evidence.
        rerun = second["files"][1]["mutants"]
        self.assertEqual(len(other_rows), len(rerun))
        self.assertNotEqual(other_rows, rerun)
        self.assertTrue(all(row["evidence"] for row in rerun))
        self.assertEqual(OTHER + "# touched\n", (self.tree / "other.py").read_text())
        self.assertEqual(fixtures.WINDOW, (self.tree / "app.py").read_text())

    def test_changed_selected_tests_transfer_no_outcome_even_for_unchanged_files(self):
        calls = []
        first = self.collect(calls)
        prior = copy.deepcopy(first)
        prior["selected_tests"] = [fixtures.C1]  # a different test set than the current selection
        calls.clear()
        result = self.collect(calls, previous=prior)
        self.assertFalse(result["collected"])
        self.assertEqual([], calls, "no mutant may run against a mismatched retained study")
        self.assertIn("does not match the selected tests", result["note"])

    def test_never_observed_sites_run_before_a_re_run_of_an_observed_site(self):
        calls = []
        first = self.collect(calls)
        prior = copy.deepcopy(first)
        # app.py stays byte-identical, but its first site is a symbol-narrowed survivor: it must run
        # again on every selected test, so it is a re-run. other.py's bytes change, so its sites are
        # never-observed. In plan order app.py's re-run precedes other.py, but coverage comes first.
        prior["files"][0]["mutants"][0]["selection_rule"] = "symbol_closure"
        prior["files"][0]["mutants"][0]["outcome"] = "survived"
        (self.tree / "other.py").write_text(OTHER + "# touched\n")
        calls.clear()
        second = self.collect(calls, previous=prior)
        self.assertTrue(second["collected"])
        # other.py's never-observed sites (07-12) run before app.py's re-run site (01).
        self.assertEqual(
            ["unmutated", *[f"mutant-{n:02d}" for n in range(7, 13)], "mutant-01"],
            calls,
        )


class KillConfirmationTests(unittest.TestCase):
    """#4217 review: a kill is a fact about the whole candidate, so it never transfers to another one.

    ``app.py``'s mutants are killed by its strong tests. The Builder then edits only ``other.py`` and, in the
    masking case, that edit makes every test pass whatever ``app.py`` does, as ``total = 30`` in place of
    ``total = rate() * 10`` would. ``app.py``'s bytes, site inventory and selected tests are unchanged, so
    per-file retention alone would have kept its mutants ``killed`` on a candidate where no test notices them.
    """

    MASK = "# masks app.py\n"

    def setUp(self):
        fixtures.RunnerTests.setUp(self)
        (self.tree / "other.py").write_text(OTHER)

    def collect(self, calls, *, previous=None):
        strong = fixtures.FakeRun(self.tree, fixtures.STRONG)

        def run(command, label, timeout):
            calls.append(label)
            selected = [test for test in (fixtures.C1, fixtures.C2) if test in command] or [fixtures.C1, fixtures.C2]
            row = strong(command, label, timeout)
            passed, failed = row["results"]["passed"], row["results"]["failed"]
            if (self.tree / "other.py").read_text().endswith(self.MASK):
                passed, failed = passed + failed, []
            passed, failed = [t for t in passed if t in selected], [t for t in failed if t in selected]
            return {
                "output": str(self.evidence / f"{len(calls)}-{label}.log"),
                "command": command,
                "exit_code": 1 if failed else 0,
                "timed_out": False,
                "duration_seconds": 0.5,
                "results": {
                    "complete": True,
                    "passed": passed,
                    "failed": failed,
                    "skipped": [],
                    "total": len(passed) + len(failed),
                    "collection_errors": [],
                },
            }

        return mutation.collect_selected_tests(
            "unittest",
            fixtures.COMMAND,
            [fixtures.C1, fixtures.C2],
            self.tree,
            self.evidence,
            [("app.py", "modified"), ("other.py", "modified")],
            lambda chosen: TWO_DIFFS[chosen[0][0]],
            run,
            clock=fixtures.Clock(),
            enforcement=True,
            previous=previous,
        )

    def app(self, study):
        return next(file["mutants"] for file in study["files"] if file["path"] == "app.py")

    def first(self):
        study = self.collect([])
        killed = [row for row in self.app(study) if row["outcome"] == "killed"]
        self.assertTrue(killed, "the strong tests kill app.py's mutants on the first candidate")
        return study, killed

    def test_an_edit_elsewhere_that_masks_a_kill_leaves_the_line_untested(self):
        first, killed = self.first()
        (self.tree / "other.py").write_text(OTHER + self.MASK)
        calls = []
        second = self.collect(calls, previous=first)
        self.assertTrue(second["collected"])
        rows = {row["site_id"]: row for row in self.app(second)}
        for prior in killed:
            row = rows[prior["site_id"]]
            # Its killing tests pass now, so it ran on every test the site selects, and survived.
            self.assertEqual("survived", row["outcome"], row)
            self.assertEqual([], row["failed_tests"])
            self.assertEqual("survived", row["kill_confirmation"]["outcome"])
            self.assertEqual(prior["failed_tests"], row["kill_confirmation"]["tests"])
            self.assertTrue(set(row["evidence"]).isdisjoint(prior["evidence"]))
        self.assertTrue(any(label.endswith("-kill") for label in calls))
        self.assertEqual(fixtures.WINDOW, (self.tree / "app.py").read_text())

    def test_a_kill_that_still_holds_is_observed_again_with_only_its_killing_tests(self):
        first, killed = self.first()
        (self.tree / "other.py").write_text(OTHER + "# builder edit\n")
        calls = []
        second = self.collect(calls, previous=first)
        rows = {row["site_id"]: row for row in self.app(second)}
        for prior in killed:
            row = rows[prior["site_id"]]
            self.assertEqual("killed", row["outcome"], row)
            self.assertEqual("prior_kill", row["selection_rule"])
            self.assertEqual(prior["failed_tests"], row["selected_tests"])
            self.assertEqual(prior["failed_tests"], row["failed_tests"])
            self.assertTrue(set(row["evidence"]).isdisjoint(prior["evidence"]), "a fresh capture, not the old one")
            self.assertNotIn("kill_confirmation", row)
        # One run per kill, on its killing tests alone: never the site's whole selection after a kill.
        self.assertEqual(len(killed), sum(label.endswith("-kill") for label in calls))

    def test_an_identical_candidate_still_keeps_its_kills_verbatim(self):
        first, killed = self.first()
        calls = []
        second = self.collect(calls, previous=first)
        self.assertEqual(self.app(first), self.app(second))
        self.assertEqual(["unmutated"], calls)


class ProofTests(unittest.TestCase):
    def setUp(self):
        fixtures.ProofTests.setUp(self)
        self.state["settings"]["regression"] = {"python": isolated_python(self)}

    def partial(self, allowance=0):
        original = mutation.collect_selected_tests

        def sliced(*args, **kwargs):
            args = list(args)
            run = args[7]
            clock = fixtures.Clock()

            def execute(*parameters):
                result = run(*parameters)
                clock.now += 400
                return result

            args[7] = execute
            kwargs["clock"] = clock
            return original(*args, **kwargs)

        patcher = mock.patch.object(mutation, "collect_selected_tests", side_effect=sliced)
        patcher.start()
        self.addCleanup(patcher.stop)
        with mock.patch.object(continuation, "allowance", return_value=allowance):
            proof = regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(verify.PASS, proof["verdict"], proof.get("failures", []) + proof.get("unverified", []))
        if not allowance:
            self.assertGreater(continuation.pending(proof), 0)
        return proof

    def test_a_fresh_study_on_a_runtime_that_cannot_be_reused_finishes_in_the_same_invocation(self):
        """Live run 2026-11-20: the project's tests ran on the system python3, so the proof's identity was
        fresh_execution_only. Its 181-site study stopped at the 900 s window with 107 sites unrun, nothing
        continued it, the unrun lines kept no evidence and the run paused for a person."""
        identity = verify.execution_identity

        def fresh_only(*args, **kwargs):
            return {**identity(*args, **kwargs), "reuse_supported": False, "cache_policy": "fresh_execution_only"}

        with mock.patch.object(verify, "execution_identity", side_effect=fresh_only):
            final = self.partial(allowance=3600)
        self.assertFalse(final["execution_context"]["identity"]["reuse_supported"])
        self.assertEqual(0, continuation.pending(final))
        self.assertIn("mutation_continuation", final)
        self.assertEqual(0, sum(self.state["stages"][-1]["metrics"]["provider_tokens"].values()))
        # A saved proof from an earlier invocation is still not continued on such an identity.
        saved = {**final, "mutation_check": copy.deepcopy(self.partial_study(final))}
        with mock.patch.object(continuation, "_window", side_effect=AssertionError("saved proof continued")):
            self.assertIs(
                saved,
                continuation.continue_proof(
                    self.state,
                    self.root,
                    self.run_dir,
                    saved,
                    None,
                    None,
                    lambda: saved["execution_context"]["identity"],
                ),
            )

    @staticmethod
    def partial_study(proof):
        study = copy.deepcopy(proof["mutation_check"])
        row = study["files"][0]["mutants"][-1]
        row.update(outcome="not_run", evidence=[])
        return study

    def test_cached_partial_proof_finishes_remaining_sites_without_repeating_functional_checks(self):
        first = self.partial()
        saved = Path(first["path"]).read_bytes()
        before = json.loads(saved)
        old_outputs = {row["output"]: Path(row["output"]).read_bytes() for row in before["changed_code_receipts"]}
        with mock.patch.object(verify, "verify", side_effect=AssertionError("functional proof repeated")):
            final = regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(0, continuation.pending(final))
        self.assertEqual(saved, Path(first["path"]).read_bytes())
        after = json.loads(Path(final["path"]).read_bytes())
        self.assertEqual(before["checks"], after["checks"])
        self.assertNotEqual(first["path"], final["path"])
        self.assertTrue(changed_code.intact(final, after))
        self.assertGreater(self.state["active_seconds"], 0)
        self.assertEqual(0, sum(self.state["stages"][-1]["metrics"]["provider_tokens"].values()))
        for output, data in old_outputs.items():
            self.assertEqual(data, Path(output).read_bytes())
        self.assertTrue(set(old_outputs) <= {row["output"] for row in after["changed_code_receipts"]})
        rows = [row for file in final["mutation_check"]["files"] for row in file["mutants"]]
        attempted = [row for file in first["mutation_check"]["files"] for row in file["mutants"] if row["evidence"]]
        self.assertTrue(all(row in rows for row in attempted))
        # The weak test is still weak. Finishing collection grants no completion.
        self.assertEqual("UNVERIFIED", final["changed_code_evidence"]["status"])
        self.assertFalse(regression.complete(self.state, final["source_revision"], all_due=True))
        with mock.patch.object(verify, "run_suite", side_effect=AssertionError("completed study repeated")):
            cached = regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(final["path"], cached["path"])

    def reference_failure(self, kind):
        first = self.partial()
        original_bytes = Path(first["path"]).read_bytes()
        original_study = copy.deepcopy(first["mutation_check"])
        original_history = len(self.state["history"])
        run_suite = verify.run_suite
        observed = []

        def timed_out(proof, result, framework, workspace, out, tree, context, **kwargs):
            # This unavailable measurement deliberately has no completed capture.
            # The transaction must retain its prior authenticated checkpoint.
            output = Path(out) / "reference-timeout.log"
            output.write_text("")
            receipt = {"output": str(output), "timed_out": True, "exit_code": None, "duration_seconds": 0}
            observed.append(receipt)
            proof.setdefault("changed_code_receipts", []).append(receipt)
            return mutation.record("the reference exhausted its remaining window")

        def run(framework, command, tree, evidence_dir, label, **kwargs):
            if label != "unmutated":
                self.fail("No mutant may run after an unavailable reference")
            test = Path(tree) / "tests/test_calc.py"
            source, times = test.read_bytes(), test.stat()
            try:
                if kind == "assertion":
                    self.assertIn(b"self.assertEqual(10, limit(50))", source)
                    test.write_bytes(
                        source.replace(b"self.assertEqual(10, limit(50))", b"self.assertEqual(11, limit(50))")
                    )
                else:
                    self.assertEqual("missing_test", kind)
                    test.write_bytes(source.replace(b"def test_t1_caps_large_values", b"def test_unrelated"))
                receipt = run_suite(framework, command, tree, evidence_dir, label, **kwargs)
                observed.append(receipt)
                return receipt
            finally:
                test.write_bytes(source)
                os.utime(test, ns=(times.st_atime_ns, times.st_mtime_ns))

        with mock.patch.object(verify, "verify", side_effect=AssertionError("functional proof repeated")):
            reference = (
                mock.patch.object(changed_code, "collect", side_effect=timed_out)
                if kind == "timeout"
                else mock.patch.object(verify, "run_suite", side_effect=run)
            )
            with reference, contextlib.suppress(util.Paused):
                regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(1, len(observed))
        if kind == "timeout":
            self.assertTrue(observed[0]["timed_out"])
        else:
            self.assertNotEqual(0, observed[0]["exit_code"])
        self.assertEqual(original_bytes, Path(first["path"]).read_bytes())
        retained = self.state["regression_proof"]
        self.assertEqual(original_study, retained["mutation_check"], "an unavailable refresh cannot erase the study")
        self.assertEqual(first["source_revision"], retained["source_revision"])
        self.assertEqual(continuation.pending(first), continuation.pending(retained))
        self.assertEqual("UNVERIFIED", changed_code.reviewed(retained, [])["status"])
        self.assertFalse(regression.complete(self.state, retained["source_revision"], all_due=True))
        self.assertEqual(original_history + 1, len(self.state["history"]))
        record = self.state["history"][-1]
        self.assertTrue(record.get("error_kind"), "the unsuccessful window remains an accounted attempt")
        self.assertIn("retained", record["summary"])
        self.assertEqual(0, sum(record["metrics"]["provider_tokens"].values()))
        failure = json.loads(Path(record["output"]).read_text())
        continuation_record = failure.get("mutation_continuation", failure)
        self.assertEqual(first["path"], continuation_record["previous_path"])
        self.assertEqual(first["receipt_sha256"], continuation_record["previous_sha256"])
        self.assertIn(observed[0]["output"], json.dumps(failure), "retain the failed command receipt")

    def test_timed_out_reference_retains_the_study_and_failed_attempt(self):
        self.reference_failure("timeout")

    def test_exhausted_window_retains_progress_and_a_fresh_success_clears_its_blocker(self):
        first = self.partial()
        original = util.read(first["path"])
        unavailable = mutation.record("preparation exhausted this window")
        unavailable["reference_attempt"] = {"not_started": True, "budget_limited": True}
        with mock.patch.object(changed_code, "collect", return_value=unavailable):
            retained = continuation._window(
                self.state,
                self.root,
                self.run_dir,
                first,
                original,
                None,
                None,
                first["execution_context"],
                -1,
                lambda: first["execution_context"]["identity"],
            )
        self.assertEqual(first["mutation_check"], retained["mutation_check"])
        self.assertEqual("PASS", retained["verdict"])
        self.assertEqual("UNVERIFIED", retained["changed_code_evidence"]["status"])
        self.assertEqual("window_budget_exhausted", retained["changed_code_inputs"]["mutation_refresh_failure"]["kind"])
        self.assertTrue(changed_code.intact(retained, util.read(retained["path"])))
        with mock.patch.object(verify, "verify", side_effect=AssertionError("functional proof repeated")):
            final = regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(0, continuation.pending(final))
        self.assertNotIn("mutation_refresh_failure", final["changed_code_inputs"])
        self.assertTrue(changed_code.intact(final, util.read(final["path"])))
        self.assertNotIn("Mutation refresh", changed_code.reviewed(final, [])["reason"])

    def test_failing_reference_retains_the_study_and_failed_attempt(self):
        self.reference_failure("assertion")

    def test_incomplete_reference_retains_the_study_and_failed_attempt(self):
        self.reference_failure("missing_test")

    def test_policy_three_cannot_reuse_authority_before_refresh_retention_was_enforced(self):
        first = self.partial()
        first["execution_context"]["changed_code_policy"] = 3
        with mock.patch.object(verify, "verify", side_effect=AssertionError("old policy requires a fresh proof")):
            with self.assertRaisesRegex(AssertionError, "old policy requires a fresh proof"):
                regression.prove(self.state, self.root, self.run_dir)

    def test_lost_or_changed_custody_cannot_continue_or_silently_restart(self):
        first = self.partial()
        with mock.patch.object(verify, "make_tree", side_effect=AssertionError("unsafe launch")):
            with self.assertRaises(util.Paused):
                continuation.continue_proof(
                    self.state,
                    self.root,
                    self.run_dir,
                    first,
                    None,
                    None,
                    lambda: {**first["execution_context"]["identity"], "runtime_sources": "changed"},
                )
        saved = json.loads(Path(first["path"]).read_text())
        output = Path(saved["changed_code_receipts"][0]["output"])
        output.write_text("tampered")
        with mock.patch.object(verify, "make_tree", side_effect=AssertionError("unsafe launch")):
            with self.assertRaises(util.Paused):
                continuation.continue_proof(
                    self.state,
                    self.root,
                    self.run_dir,
                    first,
                    None,
                    None,
                    lambda: first["execution_context"]["identity"],
                )

    def test_ownership_uncertainty_retains_the_tree_and_original_proof(self):
        first = self.partial()
        old = Path(first["path"]).read_bytes()
        with mock.patch.object(changed_code, "collect", side_effect=command_receipt.OwnershipUncertain("unknown")):
            with self.assertRaises(command_receipt.OwnershipUncertain):
                regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(old, Path(first["path"]).read_bytes())
        self.assertEqual(first["path"], self.state["regression_proof"]["path"])
        self.assertTrue(list(Path(first["path"]).parent.glob("mutation-continuation-*/scratch/candidate")))
        record = self.state["history"][-1]
        self.assertEqual("OwnershipUncertain", record["error_kind"])
        self.assertEqual(first["receipt_sha256"], json.loads(Path(record["output"]).read_text())["previous_sha256"])
        self.assertGreater(record["duration_seconds"], 0)

    def test_no_progress_window_stops_without_repeating_it_or_spending_a_model_call(self):
        first = self.partial()
        with mock.patch.object(continuation, "_window", return_value=first) as window:
            result = regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(first["path"], result["path"])
        window.assert_called_once()
        self.assertEqual(1, len(self.state["stages"]))

    def test_ac10_continuation_admits_a_proof_reusable_by_runtime_binding(self):
        first = self.partial()
        identity = first["execution_context"]["identity"]
        global_context = {
            **first["execution_context"],
            "identity": {**identity, "reuse_supported": False},
            "runtime_binding": {"reuse_supported": True},
        }
        venv_context = {**first["execution_context"], "identity": {**identity, "reuse_supported": True}}
        unbound_context = {
            **first["execution_context"],
            "identity": {**identity, "reuse_supported": False},
            "runtime_binding": {"reuse_supported": False},
        }

        def continues(context):
            proof = {**first, "execution_context": context}
            with mock.patch.object(continuation, "_window", side_effect=lambda *args, **kwargs: proof) as window:
                with mock.patch.object(continuation, "allowance", return_value=3600):
                    continuation.continue_proof(
                        self.state,
                        self.root,
                        self.run_dir,
                        proof,
                        None,
                        None,
                        lambda: context["identity"],
                    )
            return bool(window.mock_calls)

        def defers(context):
            state = {
                **self.state,
                "regression_proof": {
                    **first,
                    "execution_context": context,
                    "changed_code_inputs": {
                        **first["changed_code_inputs"],
                        "mutation_refresh_failure": {"kind": "window_budget_exhausted"},
                    },
                },
            }
            with mock.patch.object(continuation, "allowance", return_value=3600):
                return continuation.defer_review(state, None)

        self.assertTrue(defers(venv_context))
        self.assertTrue(continues(venv_context))
        self.assertTrue(defers(global_context))
        self.assertTrue(continues(global_context))
        self.assertEqual(defers(venv_context), defers(global_context))
        self.assertEqual(continues(venv_context), continues(global_context))
        self.assertEqual((False, False), (continues(unbound_context), defers(unbound_context)))


class BudgetTests(unittest.TestCase):
    def proof(self, attempted):
        return {
            "verdict": "PASS",
            "source_revision": "source",
            "execution_context": {"policy": "current", "identity": {"reuse_supported": True}},
            "mutation_check": {
                "collected": True,
                "reference_output": "reference.log",
                "files": [
                    {
                        "mutants": [
                            {
                                "site_id": str(i),
                                "outcome": "killed" if i < attempted else "not_run",
                                "evidence": [str(i)] if i < attempted else [],
                            }
                            for i in range(3)
                        ]
                    }
                ],
            },
            "changed_code_receipts": [{"output": "reference.log", "duration_seconds": 15}],
        }

    def test_review_waits_for_progressing_local_work_and_changes_no_limits(self):
        previous = self.proof(1)
        state = {
            "settings": {"limits": {"stage_timeout_seconds": 3600, "max_seconds": 10000}},
            "active_seconds": 200,
            "regression_proof": self.proof(2),
        }
        saved = copy.deepcopy(state)
        self.assertTrue(continuation.defer_review(state, previous))
        self.assertEqual(saved, state)
        self.assertFalse(continuation.defer_review(state, state["regression_proof"]))
        state["regression_proof"] = self.proof(3)
        self.assertFalse(continuation.defer_review(state, previous))
        state["regression_proof"] = self.proof(0)
        state["regression_proof"]["execution_context"] = {"policy": "new"}
        self.assertFalse(continuation.defer_review(state, previous), "no new observed site means no automatic loop")
        state["regression_proof"] = self.proof(1)
        self.assertTrue(continuation.defer_review(state, None))

    def test_unreusable_measurements_do_not_repeat_their_mutation_prefix(self):
        previous = self.proof(1)
        state = {"settings": {}, "regression_proof": self.proof(2)}
        for identity in ({}, None, "invalid", {"reuse_supported": False}, {"reuse_supported": "yes"}):
            with self.subTest(identity=identity):
                state["regression_proof"]["execution_context"]["identity"] = identity
                self.assertFalse(continuation.defer_review(state, previous))

    def test_unverified_or_unavailable_measurements_cannot_authorize_a_deferred_review(self):
        previous = self.proof(1)
        state = {"settings": {}, "regression_proof": self.proof(2)}
        for verdict in ("FAIL", "UNVERIFIED"):
            state["regression_proof"]["verdict"] = verdict
            self.assertFalse(continuation.defer_review(state, previous))
        state["regression_proof"]["verdict"] = "PASS"
        for failure in ({}, None, "invalid", {"kind": "reference_unavailable"}):
            state["regression_proof"]["changed_code_inputs"] = {"mutation_refresh_failure": failure}
            self.assertFalse(continuation.defer_review(state, previous))
        state["regression_proof"]["changed_code_inputs"] = {
            "mutation_refresh_failure": {"kind": "window_budget_exhausted"}
        }
        self.assertTrue(continuation.defer_review(state, previous))
        state["regression_proof"]["changed_code_inputs"] = {"custody_gaps": ["source changed"]}
        self.assertFalse(continuation.defer_review(state, previous))

    def test_next_window_reserves_the_observed_reference_and_respects_the_total_cap(self):
        previous, current = self.proof(1), self.proof(2)
        self.assertEqual(75, continuation.minimum_window(current))
        for value in (None, "15", -1, float("nan")):
            current["changed_code_receipts"][0]["duration_seconds"] = value
            self.assertEqual(mutation.MUTANT_FLOOR_SECONDS, continuation.minimum_window(current))
        current["changed_code_receipts"][0]["duration_seconds"] = 15
        state = {
            "settings": {"limits": {"stage_timeout_seconds": 3600, "max_seconds": 10000}},
            "active_seconds": 9990,
            "regression_proof": current,
        }
        saved = copy.deepcopy(state)
        with self.assertRaises(util.Paused) as blocked:
            continuation.defer_review(state, previous)
        self.assertEqual("PAUSED_TIME_LIMIT", blocked.exception.status)
        self.assertEqual(saved, state)
        current["changed_code_receipts"] = []
        self.assertEqual(mutation.MUTANT_FLOOR_SECONDS, continuation.minimum_window(current))

    def test_saved_stage_and_total_limits_bound_continuation_without_changes(self):
        state = {"settings": {"limits": {"stage_timeout_seconds": 3600, "max_seconds": 10000}}, "active_seconds": 9500}
        saved = copy.deepcopy(state)
        self.assertEqual(500, continuation.allowance(state))
        self.assertEqual(saved, state)
        state["active_seconds"] = 10001
        self.assertEqual(0, continuation.allowance(state))
        state["settings"]["limits"]["max_seconds"] = 0
        self.assertEqual(3600, continuation.allowance(state))


OTHER_BASE = "def pick(n):\n    return n\n"
OTHER = "def pick(n):\n    if n > 1:\n        return n\n    return 0\n"
CALC = "def limit(n):\n    if n > 10:\n        return 9\n    return n\n"
STRONG_TEST = (
    "import unittest\n\nfrom calc import limit\nfrom other import pick\n\n\n"
    "class LimitTests(unittest.TestCase):\n"
    "    def test_t1_caps_large_values(self):\n"
    "        self.assertEqual(9, limit(50))\n"
    "        self.assertEqual(9, limit(11))\n"
    "        self.assertEqual(10, limit(10))\n"
    "        self.assertEqual(2, pick(2))\n"
    "        self.assertEqual(0, pick(1))\n"
    "        self.assertEqual(0, pick(-1))\n"
)


class FreshRetentionTests(unittest.TestCase):
    """#4217: a fresh proof of an edited candidate retains an unchanged file's authenticated observations.

    Through the public entry point: two real proofs of one project with two changed product files, a
    Builder edit to one of them between the proofs, and the custody the second proof's completion still
    needs. The measured waste was the fresh caller never offering the prior study, so every proof
    re-burned the budget on the same sites. No model is launched.
    """

    def setUp(self):
        fixtures.ProofTests.setUp(self)
        # A second product file in the base, so the candidate changes two files and the Builder can
        # edit one while the other stays byte-identical.
        (self.root / "calc.py").write_text(fixtures.LIMIT)
        (self.root / "tests" / "test_calc.py").unlink()
        (self.root / "other.py").write_text(OTHER_BASE)
        fixtures.git(self.root, "add", "-A")
        fixtures.git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "other")
        self.state["base_commit"] = fixtures.git(self.root, "rev-parse", "HEAD")
        (self.root / "calc.py").write_text(CALC)
        (self.root / "other.py").write_text(OTHER)
        (self.root / "tests" / "test_calc.py").write_text(STRONG_TEST)
        self.state["investigation"]["test_cases"][0]["then"] = "returns 9"
        self.state["settings"]["regression"] = {"python": isolated_python(self)}

    def prove(self):
        proof = regression.prove(self.state, self.root, self.run_dir)
        self.assertEqual(verify.PASS, proof["verdict"], proof.get("failures", []) + proof.get("unverified", []))
        return proof

    def edit_other(self):
        (self.root / "other.py").write_text(OTHER + "# builder edit\n")

    def rows(self, proof):
        return {file["path"]: file["mutants"] for file in proof["mutation_check"]["files"]}

    def outputs(self, proof):
        return {row["output"] for row in proof["changed_code_receipts"]}

    def offered(self, proof):
        """The prior study the fresh measurement was offered, or None."""
        with mock.patch.object(changed_code, "collect", wraps=changed_code.collect) as collect:
            result = self.prove()
        return collect.call_args.kwargs.get("previous"), result

    def test_an_unchanged_file_keeps_its_observations_when_the_builder_edits_another(self):
        first = self.prove()
        before = Path(first["path"]).read_bytes()
        self.edit_other()
        second = self.prove()
        kept, rerun = self.rows(first), self.rows(second)
        self.assertNotEqual(kept["other.py"], rerun["other.py"], "the edited file is measured again")
        old = self.outputs(first)
        prior = {row["site_id"]: row for row in kept["calc.py"]}
        self.assertEqual(set(prior), {row["site_id"] for row in rerun["calc.py"]})
        self.assertTrue(any(row["outcome"] == "killed" for row in kept["calc.py"]))
        for row in rerun["calc.py"]:
            was = prior[row["site_id"]]
            self.assertTrue(row["evidence"])
            if was["outcome"] == "killed":
                # A kill is observed again on the edited candidate, with only the tests that killed it (#4217).
                self.assertEqual(("killed", "prior_kill"), (row["outcome"], row["selection_rule"]))
                self.assertEqual(was["failed_tests"], row["selected_tests"])
                self.assertTrue(all(ref not in old for ref in row["evidence"]))
            else:
                self.assertEqual(was, row, "an outcome that claims no kill is retained verbatim")
                self.assertTrue(all(ref in old for ref in row["evidence"]))
        self.assertTrue(all(ref not in old for row in rerun["other.py"] for ref in row["evidence"]))
        self.assertEqual(before, Path(first["path"]).read_bytes(), "the prior proof stays immutable")
        # Every carried receipt stays inside the root this proof's own artifact pins.
        self.assertTrue(changed_code.intact(second, util.read(second["path"])))
        self.assertEqual("PASS", second["changed_code_evidence"]["status"], second["changed_code_evidence"])
        self.assertTrue(regression.complete(self.state, second["source_revision"], all_due=True))

    def test_the_fresh_measurement_is_offered_the_prior_study(self):
        first = self.prove()
        self.edit_other()
        previous, _ = self.offered(first)
        self.assertIs(first, previous, "the fresh proof must pass the saved proof, not measure from scratch")

    def test_a_changed_execution_context_retains_nothing(self):
        first = self.prove()
        self.edit_other()
        self.state["settings"]["regression"]["test_timeout"] = 1200
        previous, second = self.offered(first)
        self.assertTrue(previous is None, "a changed execution context offers no prior study")
        self.assertNotEqual(self.rows(first)["calc.py"], self.rows(second)["calc.py"])
        self.assertTrue(changed_code.intact(second, util.read(second["path"])))

    def test_a_missing_or_tampered_prior_capture_retains_nothing_and_still_proves(self):
        for damage in ("missing", "tampered"):
            with self.subTest(damage=damage):
                first = self.prove()
                victim = self.rows(first)["calc.py"][0]["evidence"][0]
                if damage == "missing":
                    Path(victim).unlink()
                else:
                    Path(victim).write_text("tampered capture")
                self.edit_other()
                previous, second = self.offered(first)
                self.assertTrue(previous is None, "a prior proof that cannot authenticate itself is not offered")
                rerun = self.rows(second)["calc.py"]
                self.assertNotEqual(self.rows(first)["calc.py"], rerun)
                self.assertTrue(all(victim not in row["evidence"] for row in rerun))
                self.assertTrue(changed_code.intact(second, util.read(second["path"])))
                self.assertTrue(regression.complete(self.state, second["source_revision"], all_due=True))
                self.state.pop("regression_proof")

    def test_a_changed_test_file_retains_nothing_even_with_the_same_proving_test_ids(self):
        first = self.prove()
        self.edit_other()
        # The same test ID still passes, but its bytes changed: a prior kill measured against the old
        # assertion is no longer evidence about this candidate.
        (self.root / "tests" / "test_calc.py").write_text(
            STRONG_TEST.replace("self.assertEqual(9, limit(11))", "self.assertEqual(9, limit(12))")
        )
        _, second = self.offered(first)
        self.assert_measured_again(first, second)

    def test_a_new_proving_test_transfers_no_prior_outcome(self):
        first = self.prove()
        self.edit_other()
        (self.root / "tests" / "test_calc.py").write_text(
            STRONG_TEST + "    def test_t2_boundary(self):\n        self.assertEqual(9, limit(11))\n"
        )
        _, second = self.offered(first)
        self.assert_measured_again(first, second)

    def test_newly_passing_test_in_unchanged_file_reruns_study_without_false_no_site(self):
        # #4483: in progressive slices, an unchanged test file can gain a newly passing test when a later
        # slice implements its product behavior. retention_identity matches, so changed_code.collect must
        # detect the selected_tests shift and run a fresh study instead of aborting into runner_no_site.
        (self.root / "other.py").write_text("READY = False\n" + OTHER_BASE)
        multi_slice_test = (
            "import unittest\n\nimport other\nfrom calc import limit\n\n\n"
            "class LimitTests(unittest.TestCase):\n"
            "    def test_t1_caps_large_values(self):\n"
            "        self.assertEqual(9, limit(50))\n"
            "        self.assertEqual(9, limit(11))\n"
            "        self.assertEqual(10, limit(10))\n\n"
            "    @unittest.skipUnless(other.READY, 'slice 2')\n"
            "    def test_s2_picks_positive(self):\n"
            "        self.assertEqual(2, other.pick(2))\n"
            "        self.assertEqual(0, other.pick(1))\n"
            "        self.assertEqual(0, other.pick(-1))\n"
        )
        (self.root / "tests" / "test_calc.py").write_text(multi_slice_test)
        fixtures.git(self.root, "add", "other.py", "tests/test_calc.py")
        (self.root / "calc.py").write_text(fixtures.LIMIT)
        fixtures.git(self.root, "add", "calc.py")
        fixtures.git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "slices")
        self.state["base_commit"] = fixtures.git(self.root, "rev-parse", "HEAD")

        # Slice 1: calc.py is implemented and other.py is touched, while test_s2_picks_positive stays skipped.
        (self.root / "calc.py").write_text(CALC)
        (self.root / "other.py").write_text("READY = False\n" + OTHER)
        first = self.prove()
        self.assertTrue(first["mutation_check"]["collected"])
        self.assertNotIn("tests.test_calc.LimitTests.test_s2_picks_positive", first["mutation_check"]["selected_tests"])

        # Slice 2: tests/test_calc.py is untouched (same retention_identity), test_s2_picks_positive now
        # passes, and other.py introduces an untested defect branch that must NOT become runner_no_site.
        untested = "READY = True\ndef pick(n):\n    if n == 99:\n        return -1\n    if n > 1:\n        return n\n    return 0\n"
        (self.root / "other.py").write_text(untested)
        offered, second = self.offered(first)
        self.assertIs(first, offered)
        self.assertEqual(
            first["changed_code_inputs"]["retention_identity"], second["changed_code_inputs"]["retention_identity"]
        )
        self.assertTrue(second["mutation_check"]["collected"], second["mutation_check"])
        self.assertIn("tests.test_calc.LimitTests.test_s2_picks_positive", second["mutation_check"]["selected_tests"])
        self.assert_measured_again(first, second)
        self.assertEqual("UNVERIFIED", second["changed_code_evidence"]["status"], second["changed_code_evidence"])
        defect_gaps = [
            row
            for row in second["changed_code_evidence"]["obligations"]
            if row["path"] == "other.py" and row["line"] == 4
        ]
        self.assertEqual(1, len(defect_gaps))
        self.assertEqual("reason_required", defect_gaps[0]["status"], defect_gaps[0])
        self.assertEqual({"survived"}, set(defect_gaps[0]["mutation_outcomes"]), defect_gaps[0])
        self.assertNotEqual(policy.RUNNER_NO_SITE, defect_gaps[0]["fallback"], defect_gaps[0])
        self.assertFalse(regression.complete(self.state, second["source_revision"], all_due=True))

    def test_uncollected_or_unauthenticated_mutation_report_never_grants_no_site(self):
        # Defense-in-depth (#4483): neither an aborted retention-mismatch record nor an uncollected or
        # baseline-unauthenticated report may expose processed-file empty mutants that settle runner_no_site.
        first = self.prove()
        mismatched = {**copy.deepcopy(first["mutation_check"]), "selected_tests": ["tests.other.Case.test_only"]}
        aborted = mutation.collect_selected_tests(
            "unittest",
            f"{isolated_python(self)} -m unittest discover -v",
            first["mutation_check"]["selected_tests"],
            self.root,
            self.run_dir / "aborted-check",
            [("calc.py", "modified"), ("other.py", "modified")],
            lambda chosen: verify.product_diff(self.root, self.state["base_commit"], chosen),
            lambda *args: self.fail("mismatched study must stop before launching a command"),
            enforcement=True,
            previous=mismatched,
        )
        self.assertFalse(aborted["collected"])
        self.assertTrue(all("sha256" not in row for row in aborted["files"]))

        digest = util.file_hash(self.root / "calc.py")
        inventory = [{"path": "calc.py", "sha256": digest, "lines": [2, 3]}]
        for bad_report in (
            aborted,
            {"collected": False, "files": [{"path": "calc.py", "sha256": digest, "mutants": []}]},
            {
                "collected": True,
                "selected_tests": ["tests.test_calc.LimitTests.test_t1_caps_large_values"],
                "reference_output": str(self.run_dir / "missing-reference.log"),
                "files": [{"path": "calc.py", "sha256": digest, "mutants": []}],
            },
        ):
            with self.subTest(report=bad_report.get("note") or bad_report.get("collected")):
                envelope = measurement.mutation_envelope(
                    bad_report,
                    source_revision="source-one",
                    proof_context="context-one",
                    receipts=[],
                    root=self.run_dir,
                )
                self.assertEqual([], envelope["files"])
                assessed = policy.assess(
                    inventory,
                    None,
                    envelope,
                    source_revision="source-one",
                    proof_context="context-one",
                    settle_no_site=True,
                )
                self.assertEqual("UNVERIFIED", assessed["status"])
                self.assertTrue(all(row["status"] == "reason_required" for row in assessed["obligations"]))
                self.assertTrue(all(row["fallback"] != policy.RUNNER_NO_SITE for row in assessed["obligations"]))

    def assert_measured_again(self, first, second):
        """No prior outcome transferred: the unchanged file was measured again, with its own captures."""
        rerun = self.rows(second)["calc.py"]
        self.assertNotEqual(self.rows(first)["calc.py"], rerun)
        old = self.outputs(first)
        self.assertTrue(all(ref not in old for row in rerun for ref in row["evidence"]))
        self.assertTrue(changed_code.intact(second, util.read(second["path"])))

    def collect_changed(self, prior, context):
        """The gate as the fresh caller meets it: a result with no measured inputs yet, and a prior proof."""
        result = util.read(prior["path"])
        result.pop("changed_code_inputs", None)
        proof = {**copy.deepcopy(prior), "verdict": verify.UNVERIFIED}
        out = self.root.parent / "gate-out"
        out.mkdir(exist_ok=True)
        changed_code.collect(proof, result, None, self.root, out, self.root, context, previous=prior)
        return proof

    def test_the_gate_accepts_a_changed_candidate_whose_prior_proof_authenticates_itself(self):
        first = self.prove()
        self.edit_other()
        proof = self.collect_changed(first, first["execution_context"])
        self.assertTrue(
            self.outputs(first) <= {row["output"] for row in proof["changed_code_receipts"]},
            "the prior receipts are carried forward for the retained observations",
        )
        self.assertEqual(
            first["changed_code_inputs"]["retention_identity"], proof["changed_code_inputs"]["retention_identity"]
        )

    def test_the_gate_still_refuses_a_changed_execution_context(self):
        first = self.prove()
        for key, value in (("test_command", "another command"), ("contract_identity", "another contract")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.collect_changed(first, {**first["execution_context"], key: value})

    def test_the_gate_still_refuses_a_prior_proof_whose_own_custody_is_broken(self):
        first = self.prove()
        Path(self.rows(first)["calc.py"][0]["evidence"][0]).write_text("tampered capture")
        with self.assertRaises(ValueError):
            self.collect_changed(first, first["execution_context"])

    def test_the_gate_still_refuses_a_prior_artifact_that_is_not_the_pinned_bytes(self):
        first = self.prove()
        Path(first["path"]).write_text(json.dumps({**util.read(first["path"]), "verdict": "FAIL"}))
        with self.assertRaises(ValueError):
            self.collect_changed(first, first["execution_context"])
