"""An approved plan may replace an original test that asserts the bug it fixes (#2748)."""

import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_approval_view as approval_view
import autocode_contract_identity as contracts
import autocode_pause_category as pause_category
import autocode_planning_faults as planning_faults
import autocode_protected_oracles as guard
import autocode_regression as regression
import autocode_run_records as run_records
import autocode_superseded_correction as correction
import autocode_superseded_tests as superseded
import autocode_util as util
import autocode_verify as verify

from .test_verify import Project

SHIPPING = "def shipping_fee(cents):\n    return 0 if cents > 5000 else 499\n"
FIXED = "def shipping_fee(cents):\n    return 0 if cents >= 5000 else 499\n"
ORIGINAL = """import unittest
from shipping import shipping_fee
class Shipping(unittest.TestCase):
    def test_fifty_dollar_order_pays_standard_fee(self):
        self.assertEqual(shipping_fee(5000), 499)
    def test_small_order_pays_fee(self):
        self.assertEqual(shipping_fee(1000), 499)
    def test_large_order_ships_free(self):
        self.assertEqual(shipping_fee(9000), 0)
"""
UPDATED = ORIGINAL.replace("shipping_fee(5000), 499", "shipping_fee(5000), 0")
ENTRY = {"file": "tests/test_shipping.py", "test": "test_fifty_dollar_order_pays_standard_fee"}


def results(failed, passed=(), **extra):
    total = len(failed) + len(passed)
    return {
        "exit_code": 1,
        "error": "",
        "timed_out": False,
        "results": {
            "passed": list(passed),
            "failed": list(failed),
            "skipped": [],
            "uncollected": [],
            "total": total,
            "complete": True,
            **extra,
        },
    }


class Matching(unittest.TestCase):
    def test_each_runner_id_of_the_named_test_matches(self):
        for test_id in (
            "tests.test_shipping.Shipping.test_fifty_dollar_order_pays_standard_fee",
            "tests/test_shipping.py::Shipping::test_fifty_dollar_order_pays_standard_fee",
            "tests/test_shipping.py::test_fifty_dollar_order_pays_standard_fee[5000]",
            "test_shipping.py::test_fifty_dollar_order_pays_standard_fee",  # a package run's relative path
            # pytest's JUnit report: the dotted classname, then the case (autocode_python_tests.pytest_case_names)
            "tests.test_shipping.Shipping::test_fifty_dollar_order_pays_standard_fee",
            "tests.test_shipping::test_fifty_dollar_order_pays_standard_fee",
        ):
            with self.subTest(test_id=test_id):
                self.assertTrue(superseded.matches(ENTRY, test_id))

    def test_pytest_ids_by_module_and_class_match(self):
        # pytest's JUnit names a test by its dotted module and class, not its file; a live self-build's proof
        # counted the plan's superseded test as one that disappeared because this id form was not read.
        for test_id in (
            "tests.test_shipping.Shipping::test_fifty_dollar_order_pays_standard_fee",
            "tests.test_shipping::test_fifty_dollar_order_pays_standard_fee",
            "tests.test_shipping.Shipping::test_fifty_dollar_order_pays_standard_fee[5000]",
        ):
            with self.subTest(test_id=test_id):
                self.assertTrue(superseded.matches(ENTRY, test_id))
        for test_id in (
            "tests.test_other.Shipping::test_fifty_dollar_order_pays_standard_fee",
            "tests.test_shipping.Shipping::test_fifty_dollar_order_pays_standard_fee_twice",
            "tests.test_shipping.Shipping::test_small_order_pays_fee",
        ):
            with self.subTest(test_id=test_id):
                self.assertFalse(superseded.matches(ENTRY, test_id))

    def test_another_test_or_file_or_fixture_does_not_match(self):
        for test_id in (
            "tests.test_shipping.Shipping.test_small_order_pays_fee",
            "tests.test_other.Shipping.test_fifty_dollar_order_pays_standard_fee",
            "tests/test_other.py::test_fifty_dollar_order_pays_standard_fee",
            "tests/test_shipping.py::test_fifty_dollar_order_pays_standard_fee_twice",
            "tests.test_shipping.Shipping::setUpClass",
            "tests/test_shipping.py::[collection]",
            "tests.test_other.Shipping::test_fifty_dollar_order_pays_standard_fee",
            "tests.test_shipping.Shipping::test_fifty_dollar_order_pays_standard_fee_twice",
        ):
            with self.subTest(test_id=test_id):
                self.assertFalse(superseded.matches(ENTRY, test_id))

    def test_go_and_node_ids(self):
        go = {"file": "pkg/fee/fee_test.go", "test": "TestFiftyDollarFee"}
        self.assertTrue(superseded.matches(go, "example.com/m/pkg/fee::TestFiftyDollarFee"))
        self.assertTrue(superseded.matches(go, "example.com/m/pkg/fee::TestFiftyDollarFee/exact"))
        self.assertFalse(superseded.matches(go, "example.com/m/pkg/other::TestFiftyDollarFee"))
        self.assertFalse(superseded.matches(go, "example.com/m/pkg/fee::TestFiftyDollarFeeTwice"))
        node = {"file": "test/fee.test.js", "test": "fifty dollars pays the fee"}
        self.assertTrue(superseded.matches(node, "test/fee.test.js::shipping::fifty dollars pays the fee"))
        self.assertFalse(superseded.matches(node, "test/fee.test.js::fifty dollars ships free"))

    def test_vitest_jest_and_rspec_ids(self):
        # Vitest and Jest join a test's groups and its title with " > " (autocode_vitest_tests, autocode_jest_tests).
        grouped = {"file": "test/fee.test.js", "test": "fifty dollars pays the fee"}
        self.assertTrue(superseded.matches(grouped, "test/fee.test.js::shipping > fees > fifty dollars pays the fee"))
        self.assertTrue(superseded.matches(grouped, "test/fee.test.js::fifty dollars pays the fee"))
        self.assertFalse(superseded.matches(grouped, "test/fee.test.js::shipping > fifty dollars ships free"))
        self.assertFalse(superseded.matches(grouped, "test/other.test.js::shipping > fifty dollars pays the fee"))
        # An RSpec id is the example's full description: its groups' descriptions, then its own.
        example = {"file": "spec/fee_spec.rb", "test": "charges the fee at fifty dollars"}
        self.assertTrue(superseded.matches(example, "spec/fee_spec.rb::Shipping.fee charges the fee at fifty dollars"))
        self.assertTrue(superseded.matches(example, "spec/fee_spec.rb::charges the fee at fifty dollars"))
        self.assertFalse(superseded.matches(example, "spec/fee_spec.rb::Shipping.fee waives the fee at fifty dollars"))
        self.assertFalse(
            superseded.matches(example, "spec/fee_spec.rb::Shipping.fee overcharges the fee at fifty dollars")
        )
        self.assertFalse(
            superseded.matches(grouped, "test/fee.test.js::it is not true that fifty dollars pays the fee")
        )

    def test_pytest_non_package_tests_dir_and_multiline_parameters_match(self):
        # Pytest projects without tests/__init__.py (Rich, Click, Tenacity, HTTPX) report JUnit classnames
        # without the outer tests. segment, and decode &#10; inside parametrize brackets to literal newlines.
        import autocode_project_kinds as project_kinds
        import autocode_test_cases as test_cases

        ansi = {"file": "tests/test_ansi.py", "test": "test_decode_issue_2688"}
        nested = {"file": "tests/models/test_url.py", "test": "test_parse"}
        multiline = "test_ansi::test_decode_issue_2688[\x1b[31mFound 4 errors\n-Found 4 errors in test_other]"
        for entry, test_id in (
            (ansi, "test_ansi::test_decode_issue_2688"),
            (ansi, "test_ansi.TestAnsi::test_decode_issue_2688"),
            (ansi, multiline),
            (ansi, "pkg.tests.test_ansi::test_decode_issue_2688"),
            (nested, "models.test_url::test_parse"),
            (nested, "models.test_url.TestURL::test_parse"),
            (nested, "test_url::test_parse"),
        ):
            with self.subTest(entry=entry, test_id=test_id):
                self.assertTrue(superseded.matches(entry, test_id))
        for entry, test_id in (
            (ansi, "other.test_ansi::test_decode_issue_2688"),
            (ansi, "other.test_ansi.TestAnsi::test_decode_issue_2688"),
            (nested, "other.models.test_url::test_parse"),
            (nested, "tests.other.test_url::test_parse"),
        ):
            with self.subTest(entry=entry, test_id=test_id):
                self.assertFalse(superseded.matches(entry, test_id))
        self.assertEqual(ansi, correction._entry(multiline, ["tests/test_ansi.py"]))
        self.assertEqual("test_decode_issue_2688", test_cases.function_name(multiline))
        self.assertEqual(
            ["tests/test_ansi.py::test_decode_issue_2688", multiline],
            project_kinds.original_file_tests(
                "tests/test_ansi.py",
                "def test_decode_issue_2688(raw):\n    assert raw\n",
                {"complete": True, "passed": [multiline], "failed": [], "skipped": []},
            ),
        )


class Excused(unittest.TestCase):
    changed = ["tests/test_shipping.py"]
    failing = "tests.test_shipping.Shipping.test_fifty_dollar_order_pays_standard_fee"

    def test_only_the_superseded_failure_is_excused(self):
        row = results([self.failing], ["tests.test_shipping.Shipping.test_small_order_pays_fee"])
        self.assertEqual([self.failing], superseded.excused(row, [ENTRY], self.changed))

    def test_any_other_failure_closes_the_gate(self):
        row = results([self.failing, "tests.test_shipping.Shipping.test_small_order_pays_fee"])
        self.assertIsNone(superseded.excused(row, [ENTRY], self.changed))

    def test_incomplete_crashed_or_unchanged_runs_are_not_excused(self):
        cases = {
            "unchanged file": (results([self.failing]), []),
            "incomplete": (results([self.failing], complete=False), self.changed),
            "uncollected": (results([self.failing], uncollected=["tests/test_x.py::[collection]"]), self.changed),
            "timed out": ({**results([self.failing]), "timed_out": True}, self.changed),
            "error": ({**results([self.failing]), "error": "boom"}, self.changed),
            "no results": ({**results([self.failing]), "results": None}, self.changed),
            "passed": ({**results([self.failing]), "exit_code": 0}, self.changed),
            "no failure": (results([], ["a.b.test_x"]), self.changed),
        }
        for name, (row, changed) in cases.items():
            with self.subTest(name):
                self.assertIsNone(superseded.excused(row, [ENTRY], changed))


class Gate(unittest.TestCase):
    """The original-test replay and completion readiness, on a real unittest project."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        (self.project / "tests").mkdir(parents=True)
        (self.project / "shipping.py").write_text(SHIPPING)
        (self.project / "tests" / "__init__.py").write_text("")
        (self.project / "tests" / "test_shipping.py").write_text(ORIGINAL)
        (self.project / "tests" / "test_rounding.py").write_text(
            "import unittest\nclass R(unittest.TestCase):\n    def test_small_order_pays_fee(self):\n        self.assertEqual(1, 1)\n"
        )
        git = ["git", "-C", str(self.project)]
        subprocess.run([*git[:1], "init", "-q", str(self.project)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=F", "-c", "user.email=f@example.test", "commit", "-qm", "o"], check=True)
        self.run_dir = self.project / ".autocode/runs/superseded"
        command = shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])
        self.state = {"settings": {}, "workspace": str(self.project), "user_events": []}
        guard.reconcile(
            self.state,
            self.state["settings"],
            SimpleNamespace(run_dir=None),
            self.project,
            self.run_dir,
            is_test_path=verify.is_test_path,
            discover_command=lambda: command,
        )

    def approve(self, supersedes, method="test: test_fifty_dollar_order_pays_standard_fee", state=None):
        state = self.state if state is None else state
        row = {"id": "AC1", "criterion": "A $50 order ships free", "verification_method": method}
        if supersedes is not None:
            row["supersedes"] = supersedes
        body = {"acceptance_criteria": [row], "open_blocking_questions": []}
        contract = {"task_id": "t", "revision": 1, "body": body}
        contract["hash"] = util.digest(contract)
        event = {"kind": "goal_approval", "actor": "user_cli", "token": contracts.token(contract)}
        contract.update(approval_status="approved", approval_event=event, origin="planner_draft")
        state["goal_contract"] = contract
        state["user_events"] = [event]
        self.assertTrue(contracts.approved(state))
        return contract

    def fix(self, test=UPDATED):
        (self.project / "shipping.py").write_text(FIXED)
        (self.project / "tests" / "test_shipping.py").write_text(test)

    def replay(self):
        return guard.replay(self.state, self.project, self.run_dir / "replays", verify.scratch_run, timeout=30)

    def accept(self, result):
        """Record the replay as check_replay records it, then ask completion whether it is ready."""
        self.state["validation"] = {
            "check_replay": {"verdict": "PASS", "source_revision": result["source_revision"], "protected_tests": result}
        }
        return guard.ready(self.state, result["source_revision"])

    def test_approved_supersedes_lets_the_fix_pass_and_completion_rechecks_it(self):
        self.approve([ENTRY])
        self.fix()
        result = self.replay()
        self.assertEqual("PASS", result["verdict"])
        self.assertEqual(0, result["candidate"]["exit_code"])
        self.assertEqual(1, result["original"]["exit_code"])
        self.assertEqual(
            {
                "tests": [{"criterion": "AC1", **ENTRY}],
                "excused_failures": ["tests.test_shipping.Shipping.test_fifty_dollar_order_pays_standard_fee"],
            },
            result["superseded"],
        )
        self.assertEqual(result["superseded"], json.loads(Path(result["receipt"]).read_text())["superseded"])
        self.assertTrue(self.accept(result))
        # A later plan without the entry cannot reuse the receipt.
        self.approve(None)
        self.assertFalse(guard.ready(self.state, result["source_revision"]))

    def test_without_supersedes_the_gate_still_refuses_and_names_the_failing_test(self):
        self.approve(None)
        self.fix()
        with self.assertRaises(ValueError) as caught:
            self.replay()
        message = str(caught.exception)
        self.assertTrue(message.startswith(guard.commands.ORIGINAL_GATE_FAILED))
        self.assertIn("test_fifty_dollar_order_pays_standard_fee", message)
        self.assertIn("supersedes", message)

    def test_unapproved_plan_supersedes_nothing(self):
        self.approve([ENTRY])
        self.state["user_events"] = []
        self.fix()
        with self.assertRaisesRegex(ValueError, "original gate did not pass"):
            self.replay()

    def test_another_broken_original_test_still_fails(self):
        self.approve([ENTRY])
        self.fix(UPDATED.replace("shipping_fee(1000), 499", "shipping_fee(1000), 1"))
        (self.project / "shipping.py").write_text(
            "def shipping_fee(cents):\n    return 0 if cents >= 5000 else (1 if cents == 1000 else 499)\n"
        )
        with self.assertRaisesRegex(ValueError, "test_small_order_pays_fee"):
            self.replay()

    def test_a_weakened_candidate_still_fails_on_the_unchanged_test(self):
        # The superseded test changes, but the fix breaks a test the plan did not list.
        self.approve([ENTRY])
        (self.project / "shipping.py").write_text("def shipping_fee(cents):\n    return 0\n")
        (self.project / "tests" / "test_shipping.py").write_text(
            UPDATED.replace("shipping_fee(1000), 499", "shipping_fee(1000), 0")
        )
        with self.assertRaisesRegex(ValueError, "test_small_order_pays_fee"):
            self.replay()

    def test_failing_candidate_suite_is_never_excused(self):
        self.approve([ENTRY])
        self.fix(UPDATED.replace("shipping_fee(9000), 0", "shipping_fee(9000), 7"))
        with self.assertRaisesRegex(ValueError, "original gate did not pass"):
            self.replay()

    def test_draft_validation(self):
        valid = {"id": "AC1", "verification_method": "test: test_fifty_dollar_order_pays_standard_fee"}
        superseded.validate(self.state, [{**valid, "supersedes": [ENTRY]}])
        superseded.validate(self.state, [{**valid, "supersedes": []}])
        guard_row = {"id": "AC2", "verification_method": "guard: test_x", "supersedes": [ENTRY]}
        with self.assertRaisesRegex(ValueError, "not proven by a test:.*onto `test:` criterion AC1"):
            superseded.validate(self.state, [{**valid, "supersedes": []}, guard_row])
        refused = {
            "unknown file": (valid, [{**ENTRY, "file": "tests/test_missing.py"}], "not an original test file"),
            "undefined test": (valid, [{**ENTRY, "test": "test_never_written"}], "does not define"),
            "blank name": (valid, [{**ENTRY, "test": " "}], "single-line"),
            "duplicate": (valid, [ENTRY, ENTRY], "superseded twice"),
            "same directory": (valid, [{**ENTRY, "test": "test_small_order_pays_fee"}], "test_rounding.py defines"),
        }
        for name, (row, entries, message) in refused.items():
            with self.subTest(name):
                with self.assertRaisesRegex(ValueError, message):
                    superseded.validate(self.state, [{**row, "supersedes": entries}])
        with self.assertRaisesRegex(ValueError, "no original-test gate"):
            superseded.validate({"settings": {}}, [{**valid, "supersedes": [ENTRY]}])

    def test_a_test_the_plan_also_guards_is_not_replaced(self):
        # #4363: AC1 replaced two tests that AC7 and AC8 guarded; the Plan Reviewer's note was non-blocking,
        # and the plan reached the person with "Replaces existing test" on tests it also kept.
        replacing = {
            "id": "AC1",
            "verification_method": "test: test_fifty_dollar_order_pays_standard_fee",
            "supersedes": [ENTRY],
        }
        for method in (
            f"guard: {ENTRY['test']}",
            f"guard: tests/test_shipping.py::{ENTRY['test']}",
            f"guard: tests.test_shipping.T.{ENTRY['test']}",
        ):
            with self.subTest(method=method):
                criteria = [replacing, {"id": "AC7", "verification_method": method}]
                refused = superseded.kept_and_replaced(criteria)
                self.assertIn("guard AC7 keeps it passing unchanged", refused)
                with self.assertRaisesRegex(ValueError, "guard AC7 keeps it"):
                    superseded.validate(self.state, criteria)
        other = [replacing, {"id": "AC7", "verification_method": "guard: test_small_order_pays_fee"}]
        self.assertIsNone(superseded.kept_and_replaced(other))
        superseded.validate(self.state, other)

    def test_builder_context_names_the_superseded_tests(self):
        self.approve([ENTRY])
        packet = guard.context(self.state["settings"], ["tests/"], self.state)
        self.assertEqual([ENTRY], packet["superseded_tests"])
        self.assertIn("superseded_tests", packet["instruction"])
        # A listed test may be renamed or removed (owner decision, 2026-11-13); no other original test may.
        self.assertIn("You may rename one to say what it now checks, or remove it", packet["instruction"])
        self.assertIn("Rename, move or delete no other original test", packet["instruction"])
        self.assertNotIn("superseded_tests", guard.context(self.state["settings"], ["tests/"]))


RENAMED = UPDATED.replace("test_fifty_dollar_order_pays_standard_fee", "test_fifty_dollar_order_ships_free")
REMOVED = (
    ORIGINAL.replace(
        "    def test_fifty_dollar_order_pays_standard_fee(self):\n        self.assertEqual(shipping_fee(5000), 499)\n",
        "",
    )
    + "    def test_fifty_dollar_order_ships_free(self):\n        self.assertEqual(shipping_fee(5000), 0)\n"
)


class Renamed(unittest.TestCase):
    """A test the approved plan replaces may be renamed or removed with the change (owner decision, 2026-11-13).

    "page_count(0, 5) should return 1. Update the tests to match" (Claude models, 2026-11-13), in a Python and
    in a node:test project: the plan listed the test it replaced, the Builder wrote the new test and took the
    old one out, and the proof failed twice with "Existing tests were removed" before an Investigator had the
    old name put back, around an assertion of the new behavior: test_empty_list_has_no_pages asserting one page.
    """

    def prove(self, test, supersedes, code=FIXED):
        project = Project({"shipping.py": SHIPPING, "tests/__init__.py": "", "tests/test_shipping.py": ORIGINAL})
        self.addCleanup(project.close)
        project.write({"shipping.py": code, "tests/test_shipping.py": test})
        state = {"workspace": str(project.root), "base_commit": project.base, "settings": {"regression": {}}}
        state["user_events"] = []
        Gate.approve(self, supersedes, method="test: test_fifty_dollar_order_ships_free", state=state)
        with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
            return regression.prove(state, project.root, project.evidence / "proof")

    def test_the_replaced_test_may_take_the_name_of_what_it_now_checks(self):
        proof = self.prove(RENAMED, [ENTRY])
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        self.assertIn(
            "Tests the approved plan replaces are no longer in the suite: "
            "tests.test_shipping.Shipping.test_fifty_dollar_order_pays_standard_fee",
            proof["notes"],
        )
        self.assertEqual(["tests.test_shipping.Shipping.test_fifty_dollar_order_ships_free"], proof["fail_to_pass"])

    def test_the_replaced_test_may_be_removed_for_the_new_test_beside_it(self):
        self.assertEqual(verify.PASS, self.prove(REMOVED, [ENTRY])["verdict"])

    def test_a_test_the_plan_does_not_list_may_not_go(self):
        proof = self.prove(RENAMED, None)
        self.assertEqual(verify.FAIL, proof["verdict"], proof)
        self.assertIn(
            "Existing tests were removed: tests/test_shipping.py::test_fifty_dollar_order_pays_standard_fee",
            proof["failures"],
        )
        self.assertIn("renamed or missing): tests.test_shipping.Shipping.test_fifty", " ".join(proof["failures"]))
        # Nor may another test go because one is listed.
        other = RENAMED.replace(
            "    def test_small_order_pays_fee(self):\n        self.assertEqual(shipping_fee(1000), 499)\n", ""
        )
        proof = self.prove(other, [ENTRY])
        self.assertEqual(verify.FAIL, proof["verdict"], proof)
        self.assertEqual(
            ["Existing tests were removed: tests/test_shipping.py::test_small_order_pays_fee"], proof["failures"][:1]
        )

    def test_a_plan_that_was_never_sealed_replaces_nothing(self):
        unsealed = {
            "body": {"acceptance_criteria": [{"id": "AC1", "supersedes": [ENTRY]}]},
            "approval_status": "approved",
        }
        self.assertIsNone(superseded.replaced({"goal_contract": unsealed}))
        self.assertIsNone(superseded.replaced({}))

    def test_a_replaced_test_that_is_skipped_is_not_gone(self):
        skipped = (
            UPDATED.replace(
                "    def test_fifty_dollar_order_pays_standard_fee(self):\n",
                "    @unittest.skip('later')\n    def test_fifty_dollar_order_pays_standard_fee(self):\n",
            )
            + "    def test_fifty_dollar_order_ships_free(self):\n        self.assertEqual(shipping_fee(5000), 0)\n"
        )
        proof = self.prove(skipped, [ENTRY])
        self.assertEqual(verify.FAIL, proof["verdict"], proof)
        self.assertIn("renamed or missing): tests.test_shipping.Shipping.test_fifty", " ".join(proof["failures"]))


LARGE = {"file": "tests/test_shipping.py", "test": "test_large_order_ships_free"}
TRIMMED = ORIGINAL.replace(
    "    def test_large_order_ships_free(self):\n        self.assertEqual(shipping_fee(9000), 0)\n", ""
)
KEEP = "guard: test_small_order_pays_fee"


class Retired(unittest.TestCase):
    """A plan that changes no behavior may remove a test the person agreed to drop (#4601).

    A live run asked to trim a pull request deleted a duplicate unit test the person had confirmed removing.
    Its plan had no test: criterion, the only kind that could list the test, so the proof counted it as lost
    and the Resolver asked the person to record a retirement the plan validation itself refused.
    """

    setUp, approve, fix, replay = Gate.setUp, Gate.approve, Gate.fix, Gate.replay

    def test_a_plan_without_a_test_criterion_may_list_the_test_it_removes(self):
        superseded.validate(self.state, [{"id": "AC1", "verification_method": KEEP, "supersedes": [LARGE]}])
        superseded.validate(self.state, [{"id": "AC1", "verification_method": "Diff review", "supersedes": [LARGE]}])
        errors = []
        planning_faults._check_body_structure(
            {"acceptance_criteria": [{"id": "AC1", "verification_method": KEEP, "supersedes": [LARGE]}]}, {}, errors
        )
        self.assertNotIn("without a test: verification_method", " ".join(errors))
        errors = []
        planning_faults._check_body_structure(
            {
                "acceptance_criteria": [
                    {"id": "AC1", "verification_method": "test: test_new"},
                    {"id": "AC2", "verification_method": KEEP, "supersedes": [LARGE]},
                ]
            },
            {},
            errors,
        )
        self.assertIn("Criterion AC2 lists supersedes without a test: verification_method", errors)

    def test_a_removed_test_the_plan_did_not_list_is_drafted_for_plan_review(self):
        # The live #4601 rerun's Planner removed the duplicate without listing it; the proof sees it gone.
        base = subprocess.run(["git", "-C", str(self.project), "rev-parse", "HEAD"], capture_output=True, text=True)
        self.state.update(base_commit=base.stdout.strip())
        self.state["settings"]["regression"] = {}
        self.approve(None, method="guard: test_fifty_dollar_order_pays_standard_fee")
        skipped = ORIGINAL.replace(
            "    def test_large_order_ships_free(self):\n",
            "    @unittest.skip('later')\n    def test_large_order_ships_free(self):\n",
        )
        for name, test, drafted in (("removed", TRIMMED, True), ("skipped", skipped, False)):
            with self.subTest(name):
                (self.project / "tests" / "test_shipping.py").write_text(test)
                with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
                    proof = regression.prove(self.state, self.project, self.run_dir / f"proof-{name}")
                self.assertEqual(verify.FAIL, proof["verdict"], proof)
                self.state["regression_proof"] = proof
                found = correction._removed_tests_proposal(self.state)
                if not drafted:
                    self.assertIsNone(found, "a skipped test is still there; its failure stays")
                    continue
                self.assertEqual([{"criterion": "AC1", **LARGE}], found["tests"])
                self.assertEqual([LARGE], found["body"]["acceptance_criteria"][0]["supersedes"])
                self.assertIn("the change removed this original test", found["changes"][0]["replacement"])

    def test_the_regression_proof_does_not_count_the_removed_test_as_lost(self):
        project = Project({"shipping.py": SHIPPING, "tests/__init__.py": "", "tests/test_shipping.py": ORIGINAL})
        self.addCleanup(project.close)
        project.write({"tests/test_shipping.py": TRIMMED})
        state = {"workspace": str(project.root), "base_commit": project.base, "settings": {"regression": {}}}
        for supersedes, verdict in (([LARGE], verify.PASS), (None, verify.FAIL)):
            state["user_events"] = []
            self.approve(supersedes, method=KEEP, state=state)
            with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
                proof = regression.prove(state, project.root, project.evidence / f"proof-{verdict}")
            self.assertEqual(verdict, proof["verdict"], proof)

    def test_the_removed_test_must_still_pass_against_the_change(self):
        self.approve([LARGE], method=KEEP)
        (self.project / "tests" / "test_shipping.py").write_text(TRIMMED)
        self.assertEqual("PASS", self.replay()["verdict"])
        # Listing a test to remove does not let the change break it, as a test: criterion's entry may.
        self.approve([ENTRY], method=KEEP)
        self.fix()
        with self.assertRaisesRegex(ValueError, "test_fifty_dollar_order_pays_standard_fee"):
            self.replay()

    def test_a_deleted_file_of_removed_tests_is_still_replayed(self):
        name = "tests/test_rounding.py"
        record = self.state["settings"]["protected_tests"]
        (self.project / name).unlink()
        proof = {
            "verdict": "PASS",
            "source_revision": guard.source_scope.snapshot(self.project, self.state)["revision"],
            "deleted_test_ids": {
                name: {
                    "sha256": record["files"][name]["sha256"],
                    "tests": ["tests.test_rounding.R.test_small_order_pays_fee"],
                }
            },
        }
        entry = {"file": name, "test": "test_small_order_pays_fee"}
        for method, skipped in (
            ("test: test_fifty_dollar_order_pays_standard_fee", [name]),
            ("guard: test_large_order_ships_free", None),
        ):
            self.approve([entry], method=method)
            self.state["regression_proof"] = proof
            result = self.replay()
            self.assertEqual("PASS", result["verdict"], result)
            self.assertEqual(skipped, (result.get("superseded") or {}).get("deleted_files"))

    def test_moved_tests_on_guards_relabel_to_test_and_clear_deleted_file_proof(self):
        # Live golang-lru-expirable-package (2026-12-16): moving a module and its test file into a new
        # package kept the moved tests' function names on guard: criteria. The proof matched those guards
        # via not_run_on_base (fail_to_pass) without emitting "Preserve case" failures, so _removed_tests_proposal
        # previously collided with kept_and_replaced() and returned None.
        old_mod = "def double(x):\n    return x * 2\n"
        old_test = (
            "import unittest\nfrom old_mod import double\nclass OldTests(unittest.TestCase):\n"
            "    def test_alpha(self):\n        self.assertEqual(double(2), 4)\n"
            "    def test_beta(self):\n        self.assertEqual(double(3), 6)\n"
            "    def test_extra(self):\n        self.assertEqual(double(0), 0)\n"
        )
        new_test = (
            "import unittest\nfrom new_mod import double\nclass NewTests(unittest.TestCase):\n"
            "    def test_alpha(self):\n        self.assertEqual(double(2), 4)\n"
            "    def test_beta(self):\n        self.assertEqual(double(3), 6)\n"
            "    def test_new_api(self):\n        self.assertEqual(double(5), 10)\n"
        )
        for variant, rows in (
            (
                "with_test_criterion",
                [
                    {"id": "AC1", "criterion": "new api", "verification_method": "test: test_new_api"},
                    {"id": "AC2", "criterion": "alpha", "verification_method": "guard: test_alpha"},
                    {"id": "AC3", "criterion": "beta", "verification_method": "guard: test_beta"},
                ],
            ),
            (
                "guards_only",
                [
                    {"id": "AC2", "criterion": "alpha", "verification_method": "guard: test_alpha"},
                    {"id": "AC3", "criterion": "beta", "verification_method": "guard: test_beta"},
                ],
            ),
        ):
            with self.subTest(variant=variant):
                project = Project(
                    {
                        "old_mod.py": old_mod,
                        "tests/__init__.py": "",
                        "tests/test_old.py": old_test,
                        "tests/test_keep.py": "import unittest\nclass Keep(unittest.TestCase):\n    def test_stay(self):\n        self.assertTrue(True)\n",
                    }
                )
                self.addCleanup(project.close)
                run_dir = project.root / ".autocode/runs/moved"
                command = shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])
                state = {
                    "workspace": str(project.root),
                    "base_commit": project.base,
                    "settings": {"regression": {}},
                    "user_events": [],
                }
                guard.reconcile(
                    state,
                    state["settings"],
                    SimpleNamespace(run_dir=None),
                    project.root,
                    run_dir,
                    is_test_path=verify.is_test_path,
                    discover_command=lambda: command,
                )
                # Move module and test file, deleting old_mod.py and tests/test_old.py.
                (project.root / "old_mod.py").unlink()
                (project.root / "tests" / "test_old.py").unlink()
                project.write({"new_mod.py": old_mod, "tests/test_new.py": new_test})

                def approve_rows(criteria_rows, *, task_kind="build"):
                    body = {"task_kind": task_kind, "acceptance_criteria": criteria_rows, "open_blocking_questions": []}
                    contract = {"task_id": "t", "revision": 1, "body": body}
                    contract["hash"] = util.digest(contract)
                    event = {"kind": "goal_approval", "actor": "user_cli", "token": contracts.token(contract)}
                    contract.update(approval_status="approved", approval_event=event, origin="planner_draft")
                    state["goal_contract"] = contract
                    state["user_events"] = [event]

                approve_rows([dict(r) for r in rows])
                with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
                    proof = regression.prove(state, project.root, run_dir / "proof-1")
                self.assertEqual(verify.FAIL, proof["verdict"], proof)
                state["regression_proof"] = proof
                found = correction._removed_tests_proposal(state)
                self.assertIsNotNone(found, proof)
                draft_rows = {r["id"]: r for r in found["body"]["acceptance_criteria"]}
                self.assertEqual("test: test_alpha", draft_rows["AC2"]["verification_method"])
                self.assertEqual("test: test_beta", draft_rows["AC3"]["verification_method"])
                expected_ac2 = (
                    [{"file": "tests/test_old.py", "test": "test_alpha"}]
                    if variant == "with_test_criterion"
                    else [
                        {"file": "tests/test_old.py", "test": "test_alpha"},
                        {"file": "tests/test_old.py", "test": "test_extra"},
                    ]
                )
                self.assertEqual(expected_ac2, draft_rows["AC2"]["supersedes"])
                self.assertEqual([{"file": "tests/test_old.py", "test": "test_beta"}], draft_rows["AC3"]["supersedes"])
                if variant == "with_test_criterion":
                    self.assertEqual(
                        [{"file": "tests/test_old.py", "test": "test_extra"}], draft_rows["AC1"]["supersedes"]
                    )

                # Approve the drafted revision: both regression proof and protected-oracles replay now PASS.
                approve_rows(found["body"]["acceptance_criteria"])
                with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
                    proof2 = regression.prove(state, project.root, run_dir / "proof-2")
                self.assertEqual(verify.PASS, proof2["verdict"], proof2)
                state["regression_proof"] = proof2
                replayed = guard.replay(state, project.root, run_dir / "replay", verify.scratch_run, timeout=30)
                self.assertEqual("PASS", replayed["verdict"], replayed)
                self.assertEqual(["tests/test_old.py"], (replayed.get("superseded") or {}).get("deleted_files"))

                # Negative controls: bugfix tasks and guards without a passing moved test stay refused.
                approve_rows([dict(r) for r in rows], task_kind="bugfix")
                state["regression_proof"] = proof
                self.assertIsNone(correction._removed_tests_proposal(state))

                approve_rows([dict(r) for r in rows], task_kind="build")
                missing_match = {**proof, "case_tests": {**proof["case_tests"], "AC2": []}}
                state["regression_proof"] = missing_match
                self.assertIsNone(correction._removed_tests_proposal(state))

                same_file_match = {
                    **proof,
                    "case_tests": {**proof["case_tests"], "AC2": ["tests.test_old.OldTests.test_alpha"]},
                }
                state["regression_proof"] = same_file_match
                self.assertIsNone(correction._removed_tests_proposal(state))

    def test_skipped_on_base_moved_guard_is_not_relabeled(self):
        # A moved test that is skipped on base sits in not_run_on_base (not fail_to_pass); relabeling its
        # guard to test: would produce an unprovable plan because test: only matches fail_to_pass.
        base_mod = "def double(x):\n    return x * 2\n"
        cand_mod = "NEW = True\ndef double(x):\n    return x * 2\n"
        old_test = (
            "import unittest\nimport mod\nclass OldTests(unittest.TestCase):\n"
            "    def test_alpha(self):\n        self.assertEqual(mod.double(2), 4)\n"
        )
        new_test = (
            "import unittest\nimport mod\nclass NewTests(unittest.TestCase):\n"
            "    @unittest.skipUnless(getattr(mod, 'NEW', False), 'needs new')\n"
            "    def test_alpha(self):\n        self.assertEqual(mod.double(2), 4)\n"
            "    def test_new_api(self):\n        self.assertTrue(getattr(mod, 'NEW', False))\n"
        )
        for variant, rows in (
            (
                "with_test_criterion",
                [
                    {"id": "AC1", "criterion": "new", "verification_method": "test: test_new_api"},
                    {"id": "AC2", "criterion": "alpha", "verification_method": "guard: test_alpha"},
                ],
            ),
            (
                "guards_only",
                [{"id": "AC2", "criterion": "alpha", "verification_method": "guard: test_alpha"}],
            ),
        ):
            with self.subTest(variant=variant):
                project = Project(
                    {
                        "mod.py": base_mod,
                        "tests/__init__.py": "",
                        "tests/test_old.py": old_test,
                        "tests/test_keep.py": (
                            "import unittest\nclass Keep(unittest.TestCase):\n"
                            "    def test_stay(self):\n        self.assertTrue(True)\n"
                        ),
                    }
                )
                self.addCleanup(project.close)
                run_dir = project.root / ".autocode/runs/skipped"
                command = shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])
                state = {
                    "workspace": str(project.root),
                    "base_commit": project.base,
                    "settings": {"regression": {}},
                    "user_events": [],
                }
                guard.reconcile(
                    state,
                    state["settings"],
                    SimpleNamespace(run_dir=None),
                    project.root,
                    run_dir,
                    is_test_path=verify.is_test_path,
                    discover_command=lambda: command,
                )
                (project.root / "tests" / "test_old.py").unlink()
                project.write({"mod.py": cand_mod, "tests/test_new.py": new_test})
                body = {"task_kind": "build", "acceptance_criteria": rows, "open_blocking_questions": []}
                contract = {"task_id": "t", "revision": 1, "body": body}
                contract["hash"] = util.digest(contract)
                event = {"kind": "goal_approval", "actor": "user_cli", "token": contracts.token(contract)}
                contract.update(approval_status="approved", approval_event=event, origin="planner_draft")
                state["goal_contract"] = contract
                state["user_events"] = [event]
                with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
                    proof = regression.prove(state, project.root, run_dir / "proof")
                self.assertEqual(verify.FAIL, proof["verdict"], proof)
                state["regression_proof"] = proof
                self.assertIsNone(correction._removed_tests_proposal(state))

    @unittest.skipUnless(shutil.which("go"), "requires go")
    def test_go_moved_tests_on_guards_relabel_for_subpackage_and_root_moves(self):
        # Covers both subpackage -> subpackage (golang-lru-expirable-package: simplelru/ -> expirable/)
        # and module-root -> subpackage (where superseded_tests.matches wildcards directory == '.').
        for variant, old_dir, old_pkg in (
            ("subpackage_move", "simplelru/", "simplelru"),
            ("root_move", "", "lru"),
        ):
            with self.subTest(variant=variant):
                old_src = f"{old_dir}expirable_lru.go"
                old_test = f"{old_dir}expirable_lru_test.go"
                keep_src = f"{old_dir}lru.go"
                keep_test = f"{old_dir}lru_test.go"
                project = Project(
                    {
                        "go.mod": "module example.com/lru\n\ngo 1.18\n",
                        keep_src: f"package {old_pkg}\nfunc Plain() int {{ return 1 }}\n",
                        keep_test: (
                            f'package {old_pkg}\nimport "testing"\n'
                            "func TestPlain(t *testing.T) { if Plain() != 1 { t.Fatal() } }\n"
                        ),
                        old_src: f"package {old_pkg}\nfunc Expire() int {{ return 2 }}\n",
                        old_test: (
                            f'package {old_pkg}\nimport "testing"\n'
                            "func TestExpirable(t *testing.T) { if Expire() != 2 { t.Fatal() } }\n"
                            "func TestExpirableExtra(t *testing.T) { if Expire() != 2 { t.Fatal() } }\n"
                        ),
                    }
                )
                self.addCleanup(project.close)
                run_dir = project.root / ".autocode/runs/go-moved"
                state = {
                    "workspace": str(project.root),
                    "base_commit": project.base,
                    "settings": {"regression": {"test_command": "go test ./..."}},
                    "user_events": [],
                }
                guard.reconcile(
                    state,
                    state["settings"],
                    SimpleNamespace(run_dir=None),
                    project.root,
                    run_dir,
                    is_test_path=verify.is_test_path,
                    discover_command=lambda: "go test ./...",
                )
                (project.root / old_src).unlink()
                (project.root / old_test).unlink()
                project.write(
                    {
                        "expirable/lru.go": "package expirable\nfunc Expire() int { return 2 }\n",
                        "expirable/lru_test.go": (
                            'package expirable\nimport "testing"\n'
                            "func TestExpirable(t *testing.T) { if Expire() != 2 { t.Fatal() } }\n"
                            "func TestExpirableAPI(t *testing.T) { if Expire() != 2 { t.Fatal() } }\n"
                        ),
                    }
                )

                def approve_rows(criteria_rows):
                    body = {"task_kind": "build", "acceptance_criteria": criteria_rows, "open_blocking_questions": []}
                    contract = {"task_id": "t", "revision": 1, "body": body}
                    contract["hash"] = util.digest(contract)
                    event = {"kind": "goal_approval", "actor": "user_cli", "token": contracts.token(contract)}
                    contract.update(approval_status="approved", approval_event=event, origin="planner_draft")
                    state["goal_contract"] = contract
                    state["user_events"] = [event]

                approve_rows(
                    [
                        {"id": "AC1", "criterion": "new package api", "verification_method": "test: TestExpirableAPI"},
                        {"id": "AC8", "criterion": "moved behavior", "verification_method": "guard: TestExpirable"},
                        {"id": "AC9", "criterion": "plain preserved", "verification_method": "guard: TestPlain"},
                    ]
                )
                with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
                    proof = regression.prove(state, project.root, run_dir / "proof-1")
                self.assertEqual(verify.FAIL, proof["verdict"], proof)
                state["regression_proof"] = proof
                found = correction._removed_tests_proposal(state)
                self.assertIsNotNone(found, proof)
                draft_rows = {r["id"]: r for r in found["body"]["acceptance_criteria"]}
                self.assertEqual("test: TestExpirable", draft_rows["AC8"]["verification_method"])
                self.assertEqual("guard: TestPlain", draft_rows["AC9"]["verification_method"])
                self.assertEqual([{"file": old_test, "test": "TestExpirable"}], draft_rows["AC8"]["supersedes"])
                self.assertEqual([{"file": old_test, "test": "TestExpirableExtra"}], draft_rows["AC1"]["supersedes"])

                approve_rows(found["body"]["acceptance_criteria"])
                with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
                    proof2 = regression.prove(state, project.root, run_dir / "proof-2")
                self.assertEqual(verify.PASS, proof2["verdict"], proof2)
                state["regression_proof"] = proof2
                replayed = guard.replay(state, project.root, run_dir / "replay", verify.scratch_run, timeout=60)
                self.assertEqual("PASS", replayed["verdict"], replayed)
                self.assertEqual([old_test], (replayed.get("superseded") or {}).get("deleted_files"))


JS_FEE = "exports.shippingFee = (cents) => (cents > 5000 ? 0 : 499);\n"
JS_FIXED = JS_FEE.replace("cents > 5000", "cents >= 5000")
JS_ORIGINAL = (
    "const test = require('node:test');\nconst assert = require('node:assert/strict');\n"
    "const { shippingFee } = require('../src/shipping.js');\n\n"
    "test('a fifty dollar order pays the fee', () => {\n  assert.equal(shippingFee(5000), 499);\n});\n\n"
    "test('a small order pays the fee', () => {\n  assert.equal(shippingFee(1000), 499);\n});\n"
)
JS_UPDATED = JS_ORIGINAL.replace("shippingFee(5000), 499", "shippingFee(5000), 0")
JS_ENTRY = {"file": "tests/shipping.test.js", "test": "a fifty dollar order pays the fee"}


@unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "the project's suite is npm test")
class NpmGate(unittest.TestCase):
    """The same gate where the original suite is ``npm test``, as a Node project's detected suite is.

    "pageCount(0, 5) should return 1. Update the tests to match" in a node:test project (Claude models,
    2026-11-13): the approved plan listed the test it replaced, the Builder changed that test in place, and
    the gate still refused the Tester's PASS. It ran ``npm test --silent`` for its exit code alone, so it
    could not see that the one failing original test was the listed one, and the run stopped for the person.
    """

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        files = {
            "package.json": '{"name": "shipping", "private": true, "scripts": {"test": "node --test tests/*.test.js"}}\n',
            "src/shipping.js": JS_FEE,
            "tests/shipping.test.js": JS_ORIGINAL,
        }
        for name, text in files.items():
            (self.project / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / name).write_text(text)
        git = ["git", "-C", str(self.project)]
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=F", "-c", "user.email=f@example.test", "commit", "-qm", "o"], check=True)
        self.run_dir = self.project / ".autocode/runs/superseded"
        self.state = {"settings": {}, "workspace": str(self.project), "user_events": []}
        suite = verify.detect_framework(self.project).suite
        self.assertEqual("npm test --silent", suite)
        guard.reconcile(
            self.state,
            self.state["settings"],
            SimpleNamespace(run_dir=None),
            self.project,
            self.run_dir,
            is_test_path=verify.is_test_path,
            discover_command=lambda: suite,
        )

    approve = Gate.approve

    def replay(self, code=JS_FIXED, test=JS_UPDATED):
        (self.project / "src/shipping.js").write_text(code)
        (self.project / "tests/shipping.test.js").write_text(test)
        return guard.replay(self.state, self.project, self.run_dir / "replays", verify.scratch_run, timeout=60)

    def test_the_listed_test_is_the_one_failure_the_gate_accepts(self):
        self.approve([JS_ENTRY], method="test: a fifty dollar order pays the fee")
        result = self.replay()
        self.assertEqual("PASS", result["verdict"])
        self.assertEqual(
            ["tests/shipping.test.js::a fifty dollar order pays the fee"], result["superseded"]["excused_failures"]
        )
        self.assertEqual(2, result["candidate"]["results"]["total"])

    def test_a_failing_test_the_plan_does_not_list_is_named_and_refused(self):
        self.approve([JS_ENTRY], method="test: a fifty dollar order pays the fee")
        with self.assertRaisesRegex(ValueError, "Failing original tests: .*a small order pays the fee"):
            self.replay(
                JS_FIXED.replace(": 499", ": 500"),
                JS_UPDATED.replace("shippingFee(1000), 499", "shippingFee(1000), 500"),
            )

    def test_without_the_entry_the_gate_refuses_and_the_runner_drafts_the_plan_that_lists_it(self):
        self.approve(None, method="test: a fifty dollar order pays the fee")
        with self.assertRaisesRegex(
            ValueError, "Failing original tests: .*a fifty dollar order pays the fee"
        ) as caught:
            self.replay()
        found = correction.proposal(self.state, caught.exception.receipt, self.project)
        self.assertEqual([{"criterion": "AC1", **JS_ENTRY}], found["tests"])

    def test_a_grouped_title_is_the_test_the_draft_lists(self):
        # Vitest and Jest ids: the groups, then the title.
        entry = correction._entry(
            "tests/shipping.test.js::fees > a fifty dollar order pays the fee", [JS_ENTRY["file"]]
        )
        self.assertEqual(JS_ENTRY, entry)


class Display(unittest.TestCase):
    def test_approval_screen_shows_the_replaced_test(self):
        body = {
            "acceptance_criteria": [
                {
                    "id": "AC1",
                    "criterion": "A $50 order ships free",
                    "verification_method": "test: test_fifty_dollar_order_pays_standard_fee",
                    "supersedes": [ENTRY],
                }
            ]
        }
        lines = approval_view.summary(body, 1, [])
        self.assertIn(
            "    Replaces existing test: tests/test_shipping.py::test_fifty_dollar_order_pays_standard_fee", lines
        )


class OmittedBox(unittest.TestCase):
    def test_an_omitted_supersedes_list_replaces_nothing_and_costs_no_repair(self):
        # The strict generation schema requires the list on every criterion; a provider that leaves it out
        # (the offline fixtures, a provider without enforced structured output) replaces no original test.
        criterion = {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "criterion": {"type": "string"},
                "current_behavior": {"type": "string"},
                "supersedes": {"type": "array"},
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            schema = Path(temp) / "schema.json"
            properties = {"acceptance_criteria": {"type": "array", "items": criterion}}
            schema.write_text(
                json.dumps({"type": "object", "properties": {"contract": {"type": "object", "properties": properties}}})
            )
            record = {"stage": "draft_plan", "schema": str(schema)}
            rows = [{"id": "C1", "criterion": "a"}, {"id": "C2", "criterion": "b", "supersedes": [ENTRY]}]
            value = run_records.default_missing_provenance({"contract": {"acceptance_criteria": rows}}, record)
        self.assertEqual(
            [
                {"id": "C1", "criterion": "a", "current_behavior": "", "supersedes": []},
                {"id": "C2", "criterion": "b", "current_behavior": "", "supersedes": [ENTRY]},
            ],
            value["contract"]["acceptance_criteria"],
        )
        self.assertEqual(
            ["contract.acceptance_criteria.current_behavior", "contract.acceptance_criteria.supersedes"],
            record["defaulted_fields"],
        )


class PauseCategory(unittest.TestCase):
    def test_original_gate_conflict_is_autocode_not_the_model(self):
        reason = guard.commands.ORIGINAL_GATE_FAILED + " on this implementation. Receipt: r.json"
        self.assertEqual(
            "autocode", pause_category.category("PAUSED_REPEATED_FAILURE", {"kind": "resume", "reason": reason})
        )
        self.assertEqual(
            "model_or_provider",
            pause_category.category("PAUSED_REPEATED_FAILURE", {"kind": "resume", "reason": "Tester failed twice"}),
        )


if __name__ == "__main__":
    unittest.main()
