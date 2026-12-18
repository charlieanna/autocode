"""A review follow-up is proven against the change the review judged (#51).

"Review change.patch", then "Fix them.": the fix lands the patch with the review's findings
fixed. The findings exist only with the patch applied, so the regression proof's "original
code" is the base with the patch applied. Against the code before the patch (live
review-then-fix runs, 2026-09-29), a test for a finding passed (the behavior was fine before
the change) and was rejected, while every test the patch rewrote counted as a flip.

These run real unittest suites in scratch Git worktrees; no provider is launched.
"""

from __future__ import annotations

import copy
import subprocess
import tempfile
import unittest
from pathlib import Path

import autocode_acceptance_reference as acceptance
import autocode_contract_identity as identity
import autocode_early_baseline as early
import autocode_follow_up as follow_up
import autocode_follow_up_proof as follow_proof
import autocode_regression as regression
import autocode_source_log as sources
import autocode_util as util
import autocode_verify as verify

from tests.test_verify import isolated_python

SEED = {
    "rates.py": 'POLICIES = {"de": 1}\n\n\ndef attempts(tld):\n    return POLICIES.get(tld, 3)\n',
    "test_rates.py": (
        "import unittest\n\nfrom rates import attempts\n\n\n"
        "class RateTests(unittest.TestCase):\n"
        "    def test_default(self):\n        self.assertEqual(3, attempts('xyz'))\n"
    ),
}
# The reviewed change: per-registry attempts, a rewritten test file, and .de silently dropped.
PATCHED = {
    "rates.py": (
        'REGISTRIES = {"com": 4}\n\n\ndef attempts(tld, table=None):\n    return (table or REGISTRIES).get(tld, 3)\n'
    ),
    "test_rates.py": (
        "import unittest\n\nfrom rates import attempts\n\n\n"
        "class RateTests(unittest.TestCase):\n"
        "    def test_default(self):\n        self.assertEqual(3, attempts('xyz'))\n\n"
        "    def test_com(self):\n        self.assertEqual(4, attempts('com'))\n"
    ),
}
# The follow-up: the patch landed with .de restored, and a regression test for the finding.
FIXED = {
    "rates.py": PATCHED["rates.py"].replace('{"com": 4}', '{"com": 4, "de": 1}'),
    "test_rates.py": PATCHED["test_rates.py"] + "\n    def test_de_is_never_retried(self):\n"
    "        self.assertEqual(1, attempts('de'))\n",
}
DE_TEST = "test_rates.RateTests.test_de_is_never_retried"
BASELINE = "Use the seed with change.patch applied as the proof baseline."


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def write(root, files):
    for name, text in files.items():
        (root / name).write_text(text)


class ReviewedPatchProofTests(unittest.TestCase):
    def setUp(self):
        self.python = isolated_python(self)
        temp = tempfile.TemporaryDirectory(prefix="reviewed-patch-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "project"
        self.root.mkdir()
        self.evidence = Path(temp.name) / "evidence"
        write(self.root, SEED)
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "seed")
        self.base = git(self.root, "rev-parse", "HEAD").strip()
        write(self.root, PATCHED)
        patch = git(self.root, "diff")
        git(self.root, "checkout", "-q", "--", ".")
        (self.root / "change.patch").write_text(patch)
        git(self.root, "add", "change.patch")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "the PR")
        self.base = git(self.root, "rev-parse", "HEAD").strip()
        write(self.root, FIXED)

    def verify(self, base_patch=None):
        framework = verify.detect_framework(self.root, python=self.python)
        base_suite = verify.baseline(
            self.root,
            self.base,
            self.evidence,
            framework=framework,
            suite_command=framework.suite,
            timeout=120,
            base_patch=base_patch,
        )
        return verify.verify(
            self.root,
            self.base,
            self.evidence,
            framework=framework,
            base_suite=base_suite,
            timeout=120,
            base_patch=base_patch,
        )

    def reviewed(
        self,
        *,
        task="Review change.patch before I merge it.",
        quote=None,
        source_id="task:0",
        guard=True,
        say="Fix them.",
        cite=True,
        paths=None,
        clean=False,
        approach=BASELINE,
        exclusions=(),
    ):
        git(self.root, "checkout", "-q", "--", ".")
        self.evidence.mkdir()
        before = self.evidence / "before.json"
        util.atomic_json(before, util.snapshot(self.root))
        report = "review/findings.json"
        util.atomic_json(
            self.root / report,
            {"verdict": "approve", "findings": []}
            if clean
            else {
                "verdict": "request_changes",
                "findings": [
                    {
                        "id": "F1",
                        "severity": "blocking",
                        "file": "rates.py",
                        "summary": "DE retries",
                        "disposition": {"kind": "pre_existing"},
                    },
                    {"id": "F2", "severity": "advisory", "summary": "Style"},
                ],
            },
        )
        after = util.snapshot(self.root)
        completed = self.evidence / "after.json"
        util.atomic_json(completed, after)

        def contract(revision, criteria, paths):
            row = {
                "task_id": "task",
                "revision": revision,
                "body": {
                    "task_kind": "build" if revision == 1 else "bugfix",
                    "technical_approach": [approach] if revision == 2 else [],
                    "scope_exclusions": list(exclusions) if revision == 2 else [],
                    "acceptance_criteria": criteria,
                    "open_blocking_questions": [],
                    "milestones": [
                        {"id": "M1", "affected_paths": paths, "acceptance_criteria": [c["id"] for c in criteria]}
                    ],
                },
            }
            row["hash"] = util.digest(row)
            approval = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(row)}
            row.update(approval_status="approved", approval_event=approval, origin="draft_plan")
            return row

        prior = contract(
            1,
            [
                {
                    "id": "AC1",
                    "criterion": "Report the reviewed changes and blocking findings in review/findings.json",
                    "verification_method": "inspect",
                    "sources": [{"source_id": source_id, "quote": quote or task}],
                }
            ],
            [report],
        )
        state = {
            "task": task,
            "settings": {"regression": {"python": self.python}},
            "workflow": {"kind": "review"},
            "base_commit": self.base,
            "workspace": str(self.root),
            "run_dir": str(self.evidence),
            "goal_contract": prior,
            "user_events": [prior["approval_event"]],
            "status": "TASK_COMPLETE",
            "stages": [
                {
                    "stage": "builder",
                    "exit_code": 0,
                    "contract_hash": prior["hash"],
                    "source_revision": after["revision"],
                    "before_ref": str(before),
                    "after_ref": str(completed),
                }
            ],
            "validation": {"verdict": "PASS", "source_revision": after["revision"], "contract_hash": prior["hash"]},
        }
        sources.seed(state)
        follow_up.accept(state, say, self.root, "now")
        self.assertEqual([report], [row["path"] for row in follow_up.current(state)["previous"]["review_artifacts"]])
        criteria = [{"id": "AC2", "criterion": "Restore DE", "verification_method": "test: test_de_is_never_retried"}]
        if cite:
            criteria[0]["sources"] = [{"source_id": "feedback:" + follow_up.current(state)["event_id"], "quote": say}]
        if guard:
            criteria.append({"id": "AC3", "criterion": "Keep COM", "verification_method": "guard: test_com"})
        current = contract(2, criteria, list(FIXED) if paths is None else paths)
        state.update(
            goal_contract=current,
            contract_history=[prior],
            workflow={"kind": "build"},
            validation_archive=[{"validation": state.pop("validation")}],
        )
        state["user_events"].append(current["approval_event"])
        write(self.root, FIXED)
        return state

    def test_validated_patch_review_supplies_planner_and_all_reference_checks(self):
        state = self.reviewed()
        findings = follow_up.review_findings(state)
        self.assertIsNotNone(findings)
        self.assertEqual("change.patch", findings["change_patch"])
        self.assertEqual(["F1"], [row["id"] for row in findings["blocking"]])
        self.assertNotIn("disposition", findings["blocking"][0])
        self.assertEqual(["F2"], [row["id"] for row in findings["advisory"]])
        patch = self.root / "change.patch"
        self.assertEqual(patch, regression.reviewed_patch(state, self.root))
        self.assertEqual(patch, early.select_suite(state, self.root, self.evidence)[4])
        observed = self.reference(state)
        self.assertEqual({"AC2": "fails", "AC3": "passes"}, observed.get("verdicts"), observed)

    def test_planner_can_see_the_validated_report_before_the_prior_contract_is_archived(self):
        state = self.reviewed(say="Fix them.")
        state["goal_contract"] = state.pop("contract_history")[0]
        state["user_events"].pop()
        state["validation"] = state.pop("validation_archive")[0]["validation"]
        self.assertEqual("change.patch", (follow_up.review_findings(state) or {}).get("change_patch"))
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_same_bytes_via_a_symlink_or_project_copy_cannot_supply_a_missing_review_input(self):
        state = self.reviewed()
        patch = self.root / "change.patch"
        copy = self.evidence / patch.name
        patch.rename(copy)
        state["project_workspace"] = str(self.evidence)
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)
        patch.symlink_to(copy)
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def reference(self, state):
        return acceptance.collect(
            state,
            self.root,
            self.evidence,
            self.evidence / "reference",
            {"AC2": [DE_TEST], "AC3": ["test_rates.RateTests.test_com"]},
            ["test_rates.py"],
            command=f"{self.python} -m unittest -v test_rates",
        )

    def test_review_reference_is_both_the_regression_and_the_guard_source(self):
        state = self.reviewed()
        proof = regression.prove(state, self.root, self.evidence, all_due=True)
        self.assertEqual(verify.PASS, proof["verdict"], (proof["failures"], proof["unverified"]))
        self.assertEqual([DE_TEST], proof["fail_to_pass"])
        self.assertEqual([DE_TEST], proof["case_tests"]["AC2"])
        self.assertEqual(["test_rates.RateTests.test_com"], proof["case_tests"]["AC3"])
        baseline = proof["follow_up_baseline"]
        self.assertEqual(self.base, baseline["commit"])
        self.assertEqual(util.file_hash(self.root / "change.patch"), baseline["patch_sha256"])
        self.assertEqual(proof["checks"]["regression_on_base"], proof["checks"]["follow_up_baseline"])
        revision = proof["source_revision"]
        self.assertTrue(regression.complete(state, revision, all_due=True, require_changed_code=False))
        self.assertFalse(regression._review_needs_proof(state, self.root))
        unpatched = copy.deepcopy(state)
        unpatched["regression_proof"]["execution_context"]["base_patch"] = None
        with self.subTest(gate="unpatched"):
            self.assertFalse(regression.complete(unpatched, revision, all_due=True, require_changed_code=False))
            self.assertTrue(regression._review_needs_proof(unpatched, self.root))
        (self.evidence / "before.json").write_text("{}")
        with self.subTest(gate="completion"):
            self.assertFalse(regression.complete(state, revision, all_due=True, require_changed_code=False))
        with self.subTest(gate="review"):
            self.assertTrue(regression._review_needs_proof(state, self.root))
        stale = regression.prove(state, self.root, self.evidence, all_due=True)
        self.assertEqual(verify.UNVERIFIED, stale["verdict"])

    def test_patch_guard_requires_a_fresh_result_for_the_actual_reference(self):
        state = self.reviewed()
        context = follow_proof.context(state, self.root, self.evidence, regression.cases(state, all_due=True))
        self.assertNotIn("error", context)
        receipt = follow_proof.collect(
            context,
            self.root,
            self.evidence,
            {"checks": {}},
            None,
            verify=verify,
            dependencies=None,
            inputs=None,
            timeout=1,
        )
        self.assertIn("reviewed", receipt["error"])

    def test_changed_patch_or_report_blocks_every_reference_even_without_a_guard(self):
        state = self.reviewed(guard=False)
        patch = self.root / "change.patch"
        contents = patch.read_bytes()
        patch.write_bytes(contents + b"\n")
        self.assertFalse(verify.patch_applies(self.root, self.base, patch))
        with self.subTest(check="early"):
            self.assertIsNone(early.select_suite(state, self.root, self.evidence))
        with self.subTest(check="attribution"):
            self.assertIsNone(regression.clean_base_run(state, self.root, self.evidence))
        with self.subTest(check="acceptance"):
            observed = self.reference(state)
            self.assertIn("review", observed.get("error", "").lower(), observed.get("verdicts"))
        for changed in ("patch", "report"):
            with self.subTest(changed=changed):
                if changed == "report":
                    patch.write_bytes(contents)
                    (self.root / "review/findings.json").write_text("{}")
                proof = regression.prove(state, self.root, self.evidence, all_due=True)
                self.assertEqual(verify.UNVERIFIED, proof["verdict"])
                self.assertIn("review", " ".join(proof["unverified"]).lower())
                self.assertFalse(proof["commands"])

    def test_stale_unapproved_or_ambiguous_evidence_cannot_choose_a_patch(self):
        state = self.reviewed()
        for mutation in ("base", "ledger", "approval", "ambiguous", "artifacts", "snapshot", "scope"):
            with self.subTest(mutation=mutation):
                altered = copy.deepcopy(state)
                previous = follow_up.current(altered)["previous"]
                if mutation == "base":
                    altered["base_commit"] = git(self.root, "rev-parse", "HEAD~1").strip()
                elif mutation == "ledger":
                    altered["brief_feedback"] = []
                elif mutation == "approval":
                    altered["user_events"].pop(0)
                elif mutation == "ambiguous":
                    previous["task"] = altered["source_log"][0]["text"] = "Review change.patch and other.diff."
                elif mutation == "artifacts":
                    previous["review_artifacts"] *= 2
                elif mutation == "snapshot":
                    previous["review_artifacts"][0]["provenance"]["source_revision"] = "wrong"
                else:
                    altered["goal_contract"]["approval_status"] = "pending"
                with self.assertRaisesRegex(ValueError, "[Rr]eview"):
                    regression.reviewed_patch(altered, self.root)

    def test_review_request_and_approved_citation_must_agree(self):
        state = self.reviewed(quote="Review unrelated.diff before I merge it.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_patch_named_only_in_a_negative_instruction_is_not_a_review_target(self):
        state = self.reviewed(task="Review my branch. Do not review change.patch.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_new_review_approval_must_follow_the_follow_up_request(self):
        state = self.reviewed()
        state["user_events"].insert(0, state["user_events"].pop())
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_unrelated_follow_up_does_not_adopt_or_require_the_earlier_patch(self):
        state = self.reviewed(say="Update the project documentation.", paths=["README.md"], approach="Write a guide.")
        self.assertIsNone(follow_up.review_findings(state))
        self.assertIsNone(regression.reviewed_patch(state, self.root))
        (self.root / "change.patch").unlink()
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_approval_scope_decides_which_review_a_follow_up_acts_on(self):
        state = self.reviewed(say="Fix them.", paths=["docs/notes.md"], approach="Correct today's notes.")
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_an_unrelated_plan_needs_no_review_citation(self):
        state = self.reviewed(say="Write a README.", paths=["README.md"], cite=False, approach="Write a guide.")
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_a_clean_patch_review_does_not_block_a_later_unrelated_build(self):
        state = self.reviewed(say="Write a README.", paths=["README.md"], clean=True, approach="Write a guide.")
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_prior_review_and_accepted_follow_up_allow_unseen_phrasings(self):
        state = self.reviewed(
            task="The proposed change is in `change.patch`. Please check it before merge.",
            quote="The proposed change is in `change.patch`.",
            say="Please fix both blocking findings from the review.",
        )
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_the_verified_file_can_bind_a_follow_up_without_a_report_path_in_its_request(self):
        state = self.reviewed(say="Fix all of them.")
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_the_cited_report_binds_a_follow_up_without_a_pronoun(self):
        state = self.reviewed(say="Land the PR with every blocking finding in review/findings.json fixed.")
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_independent_change_in_the_same_file_stays_on_master(self):
        state = self.reviewed(
            say="Do not apply change.patch. Separately ensure rates.py on master still allows just one .de attempt.",
            guard=False,
            approach="Use the unmodified master revision as the reference.",
        )
        self.assertIsNone(regression.reviewed_patch(state, self.root))
        self.assertEqual("passes", self.reference(state)["verdicts"]["AC2"])

    def test_same_file_and_report_mention_cannot_supply_a_missing_approved_baseline(self):
        state = self.reviewed(say="Fix all blockers in review/findings.json.", approach="Inspect review/findings.json.")
        self.assertIsNone(regression.reviewed_patch(state, self.root))
        context = follow_proof.context(state, self.root, self.evidence, regression.cases(state, all_due=True))
        self.assertIn("checkpoint", context["error"])

    def test_an_api_reference_cannot_turn_a_passing_test_on_master_into_a_regression(self):
        state = self.reviewed(
            guard=False,
            say="Work on rates.py independently on master. Read the patch as background only.",
            approach="Consult change.patch as an API reference. Use master as the proof baseline.",
        )
        proof = regression.prove(state, self.root, self.evidence, all_due=True)
        self.assertEqual(verify.FAIL, proof["verdict"], proof.get("fail_to_pass"))
        self.assertNotIn(DE_TEST, proof["fail_to_pass"] or [])
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_a_docstring_link_in_the_same_file_does_not_require_a_patch_baseline(self):
        state = self.reviewed(
            say="Add a docstring to rates.py referencing review/findings.json. Keep behavior unchanged.",
            approach="Add a note pointing to the report.",
        )
        self.assertIsNone(regression.reviewed_patch(state, self.root))
        self.assertEqual("passes", self.reference(state)["verdicts"]["AC2"])

    def test_a_stale_report_cannot_block_independent_work(self):
        state = self.reviewed(say="Write a README.", paths=["README.md"], approach="Write a guide.")
        (self.root / "review/findings.json").unlink()
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_a_review_of_two_patches_cannot_block_independent_work(self):
        state = self.reviewed(
            task="Review change.patch and other.diff.",
            say="Write a README.",
            paths=["README.md"],
            approach="Write a guide.",
        )
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_the_canonical_approved_baseline_needs_no_file_overlap(self):
        state = self.reviewed(
            say="Prove the regression in a new test.",
            paths=["test_rates.py"],
            approach="Use the seed with change.patch applied as the proof baseline.",
        )
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_confirming_an_assumption_does_not_designate_an_approved_baseline(self):
        state = self.reviewed(
            approach="Before implementation, confirm that the runner uses the seed with change.patch applied as its proof baseline."
        )
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_question_cannot_select_the_reference(self):
        state = self.reviewed(approach="Ask whether to use the seed with change.patch applied as the proof baseline.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_condition_cannot_select_the_reference(self):
        state = self.reviewed(
            approach="Only if the owner agrees, use the seed with change.patch applied as the proof baseline."
        )
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_an_option_cannot_select_the_reference(self):
        state = self.reviewed(approach="Possible option: Use the seed with change.patch applied as the proof baseline.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_two_approved_proof_baselines_are_ambiguous(self):
        state = self.reviewed(approach=BASELINE + " Use master as the proof baseline.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_report_mentioned_only_as_documentation_is_not_the_proof_reference(self):
        state = self.reviewed(say="Document review/findings.json.", paths=["README.md"], approach="Link the report.")
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_a_comparison_to_the_original_reference_does_not_select_the_patch(self):
        state = self.reviewed(
            say="Fix all blockers in review/findings.json.",
            approach="Compare change.patch to the original proof baseline on master.",
        )
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_missing_follow_up_event_cannot_choose_a_patch(self):
        state = self.reviewed()
        event_id = follow_up.current(state)["event_id"]
        state["user_events"] = [e for e in state["user_events"] if e.get("id") != event_id]
        self.assertIsNone(follow_up.review_findings(state))
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_an_api_constraint_does_not_exclude_the_patch(self):
        state = self.reviewed(say="Fix the blockers in change.patch without changing the public API.")
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_a_relative_path_still_excludes_the_reviewed_patch(self):
        state = self.reviewed(say="Do not apply ./change.patch. Work on rates.py independently.")
        proof = regression.prove(state, self.root, self.evidence, all_due=True)
        self.assertEqual(verify.UNVERIFIED, proof["verdict"])
        self.assertFalse(proof["commands"])

    def test_normalized_scope_exclusions_still_apply(self):
        state = self.reviewed(exclusions=["Applying patches/../change.patch"])
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_passive_exclusion_still_refuses_the_patch(self):
        state = self.reviewed(say="The change.patch must not be used. Work on the original rates.py.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_later_feedback_can_exclude_the_patch(self):
        state = self.reviewed()
        event = {"kind": "brief_feedback", "id": "later", "actor": "user_cli", "text": "Do not apply change.patch."}
        state["brief_feedback"].append(event)
        state["user_events"].insert(-1, event)
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_repo_relative_spelling_agrees_with_the_approved_baseline(self):
        state = self.reviewed(task="Review ./change.patch before I merge it.")
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_repo_relative_baseline_uses_the_canonical_snapshot_path(self):
        state = self.reviewed(
            task="Review ./change.patch.", approach=BASELINE.replace("change.patch", "./change.patch")
        )
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_patch_selection_does_not_normalize_parent_traversal(self):
        name = "untrusted/../change.patch"
        state = self.reviewed(task=f"Review {name}.", approach=BASELINE.replace("change.patch", name))
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_an_instruction_about_the_reviewed_patch_can_exclude_it(self):
        state = self.reviewed(say="Do not apply the reviewed patch. Fix rates.py on master only.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_independent_restriction_after_the_patch_is_preserved(self):
        state = self.reviewed(say="Fix change.patch but do not edit unrelated files.")
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_conflicting_approved_reference_never_overrides_an_explicit_exclusion(self):
        state = self.reviewed(say="Do not apply change.patch. Work on rates.py independently.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_approved_scope_exclusion_prevents_using_the_reviewed_change(self):
        state = self.reviewed(exclusions=["Applying change.patch"])
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_an_ambiguous_proof_reference_is_unverified(self):
        state = self.reviewed(approach="Use change.patch or other.diff as proof baseline.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_review_source_survives_a_framed_agent_request_with_more_than_one_message(self):
        brief = "Review change.patch"
        task = f"{brief}\n\n{sources.PERSON_HEADER}\n\nPerson: Check all registries."
        state = self.reviewed(task=task, quote=brief)
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))
        state["source_log"][1]["text"] = "Something else"
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_an_approved_quote_can_point_to_the_second_framed_source(self):
        task = f"Review the changes.\n\n{sources.PERSON_HEADER}\n\nPerson: Check change.patch."
        state = self.reviewed(task=task, quote="Check change.patch.", source_id="task:1")
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))

    def test_a_patch_quote_assigned_to_the_wrong_framed_source_is_refused(self):
        task = f"Review the changes.\n\n{sources.PERSON_HEADER}\n\nPerson: Check change.patch."
        state = self.reviewed(task=task, quote="Check change.patch.", source_id="task:0")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_source_quote_must_name_the_whole_reviewed_path(self):
        state = self.reviewed(quote="ange.patch")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_second_patch_in_another_framed_source_is_ambiguous(self):
        task = f"Review change.patch.\n\n{sources.PERSON_HEADER}\n\nPerson: Check other.diff too."
        state = self.reviewed(task=task, quote="Review change.patch.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_missing_source_and_contract_cannot_restore_an_unpatched_reference(self):
        state = self.reviewed()
        state.pop("contract_history")
        state.pop("source_log")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)
        follow_up.current(state)["previous"].pop("task")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_approved_follow_up_plan_must_cite_the_request_to_fix_the_review(self):
        state = self.reviewed(cite=False)
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_missing_or_damaged_request_bytes_do_not_revert_to_the_original_code(self):
        state = self.reviewed()
        state["source_log"][0]["sha256"] = "wrong"
        with self.subTest(problem="bad hash"), self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)
        state["source_log"] = []
        follow_up.current(state)["previous"].pop("task")
        with self.subTest(problem="missing bytes"), self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_ambiguous_review_even_with_a_matching_approved_citation_is_refused(self):
        state = self.reviewed(task="Review change.patch and other.diff.")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_review_of_a_report_named_after_a_patch_does_not_select_the_patch(self):
        state = self.reviewed(task="Review change.patch.md", approach="Revise the report.")
        self.assertIsNone(regression.reviewed_patch(state, self.root))

    def test_an_approved_patch_baseline_needs_an_actual_patch_review(self):
        state = self.reviewed(task="Review change.patch.md")
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_the_same_path_in_an_unrelated_report_does_not_replace_turn_validation(self):
        state = self.reviewed()
        [report] = follow_up.current(state)["previous"]["review_artifacts"]
        state["review"] = {"report_path": report["path"], "report_sha256": report["sha256"]}
        state["validation_archive"].clear()
        with self.assertRaisesRegex(ValueError, "[Rr]eview"):
            regression.reviewed_patch(state, self.root)

    def test_a_review_without_a_patch_target_does_not_infer_one_from_the_checkout(self):
        state = self.reviewed(task="Review the code in this branch.", approach="Fix the branch.")
        self.assertIsNone(regression.reviewed_patch(state, self.root))
        context = follow_proof.context(state, self.root, self.evidence, regression.cases(state, all_due=True))
        self.assertIn("checkpoint", context["error"])

    def test_against_the_code_before_the_patch_the_finding_s_test_proves_nothing(self):
        result = self.verify()
        self.assertNotIn(DE_TEST, result["fail_to_pass"] or [])
        self.assertIn("test_rates.RateTests.test_com", result["fail_to_pass"])  # a test the patch rewrote

    def test_against_the_reviewed_change_only_the_finding_s_test_flips(self):
        result = self.verify(base_patch=self.root / "change.patch")
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertEqual([DE_TEST], result["fail_to_pass"])
        self.assertIn("test_rates.RateTests.test_com", result["pass_to_pass"])
        self.assertEqual(str(self.root / "change.patch"), result["base_patch"])
        self.assertEqual("", git(self.root, "status", "--porcelain", "--", "change.patch"))  # workspace untouched

    def test_a_patch_is_checked_against_the_base_without_a_worktree(self):
        self.assertEqual("", verify.patch_applies(self.root, self.base, self.root / "change.patch"))
        (self.root / "other.patch").write_text(
            (self.root / "change.patch").read_text().replace("POLICIES", "NOT_THERE")
        )
        self.assertIn("patch", verify.patch_applies(self.root, self.base, self.root / "other.patch").lower())

    def test_the_proof_uses_the_patch_of_the_review_the_run_follows_up(self):
        state = {
            "workflow": {"kind": "build"},
            "turns": [
                {
                    "say": "Fix them.",
                    "previous": {
                        "workflow": "review",
                        "review": {
                            "report_path": "review/findings.json",
                            "change_under_review": "",
                            "change_patch": "change.patch",
                            "blocking": [{"id": "F1"}],
                            "advisory": [],
                        },
                    },
                }
            ],
        }
        self.assertEqual(self.root / "change.patch", regression.reviewed_patch(state, self.root))
        self.assertIsNone(regression.reviewed_patch({**state, "workflow": {"kind": "discuss"}}, self.root))
        self.assertIsNone(regression.reviewed_patch({"workflow": {"kind": "build"}}, self.root))

    def test_a_reviewed_patch_that_no_longer_applies_leaves_the_proof_unverified(self):
        (self.root / "change.patch").write_text((self.root / "change.patch").read_text().replace("POLICIES", "GONE"))
        state = {
            "base_commit": self.base,
            "settings": {},
            "stages": [],
            "workflow": {"kind": "build"},
            "turns": [
                {
                    "say": "Fix them.",
                    "previous": {
                        "workflow": "review",
                        "review": {
                            "report_path": "review/findings.json",
                            "change_under_review": "",
                            "change_patch": "change.patch",
                            "blocking": [{"id": "F1"}],
                            "advisory": [],
                        },
                    },
                }
            ],
        }
        proof = regression.prove(state, self.root, self.evidence)
        self.assertEqual(verify.UNVERIFIED, proof["verdict"])
        [reason] = proof["unverified"]
        self.assertIn("The reviewed change change.patch cannot be applied to the base revision", reason)

    def test_replacing_patch_bytes_at_same_ignored_path_invalidates_baseline(self):
        import autocode_util as util

        patch = self.root / ".autocode" / "review.patch"
        patch.parent.mkdir()
        patch.write_text((self.root / "change.patch").read_text())
        state = {
            "base_commit": self.base,
            "settings": {"regression": {"python": self.python}},
            "goal_contract": {"body": {"task_kind": "bugfix"}},
            "workflow": {"kind": "build"},
            "turns": [
                {
                    "say": "Fix them.",
                    "previous": {
                        "workflow": "review",
                        "review": {
                            "report_path": "review/findings.json",
                            "change_under_review": "",
                            "change_patch": ".autocode/review.patch",
                            "blocking": [{"id": "F1"}],
                            "advisory": [],
                        },
                    },
                }
            ],
        }
        first = regression.prove(state, self.root, self.evidence)
        self.assertEqual(verify.PASS, first["verdict"], first)
        original_revision = util.snapshot(self.root)["revision"]
        old_baseline = state["regression_baseline"]["path"]
        patch.write_text(patch.read_text().replace('+REGISTRIES = {"com": 4}', '+REGISTRIES = {"com": 4, "de": 1}'))
        self.assertEqual(original_revision, util.snapshot(self.root)["revision"])
        second = regression.prove(state, self.root, self.evidence)
        self.assertEqual(verify.FAIL, second["verdict"], second)
        self.assertNotEqual(old_baseline, state["regression_baseline"]["path"])
        self.assertTrue(Path(old_baseline).is_file())
        self.assertIn("do not reproduce the bug", " ".join(second["failures"]))


if __name__ == "__main__":
    unittest.main()
