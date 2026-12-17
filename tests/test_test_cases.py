"""Small features: acceptance criteria written as English examples and proven by the runner.

The approved one-milestone plan marks a criterion ``verification_method: "test: test_c2_..."``;
the runner's proof then requires that test to pass with the change and not without it.
See autocode_test_cases and docs/workflow.md.
"""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_launch_inputs as launch_inputs
import autocode_regression as regression
import autocode_test_cases as test_cases
import autocode_verify as verify

from tests.test_verify import Project

EXAMPLE = {
    "id": "C2",
    "criterion": "Given calc.sub; when sub(5, 3) runs; then it returns 2",
    "verification_method": "test: test_c2_subtracts",
    "human_review": False,
}
ORDINARY = {
    "id": "C1",
    "criterion": "The README documents sub",
    "verification_method": "Read README.md",
    "human_review": False,
}
SEED = {
    "calc.py": "def add(a, b):\n    return a + b\n",
    "test_calc.py": "import unittest\nfrom calc import add\n\n\nclass CalcTests(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(3, add(1, 2))\n",
}
FEATURE = {
    "calc.py": SEED["calc.py"] + "\n\ndef sub(a, b):\n    return a - b\n",
    "test_calc.py": SEED["test_calc.py"].replace("from calc import add", "from calc import add\nimport calc")
    + "\n    def test_c2_subtracts(self):\n        self.assertEqual(2, calc.sub(5, 3))\n",
}
UNLOADABLE_FEATURE = {
    **FEATURE,
    "test_calc.py": FEATURE["test_calc.py"].replace("import calc\n", "import calc\nfrom calc import sub\n"),
}


def feature_state(project, criteria, milestones=1):
    return {
        "base_commit": project.base,
        "settings": {},
        "iteration": 1,
        "stages": [],
        "history": [],
        "goal_contract": {
            "body": {
                "task_kind": "build",
                "acceptance_criteria": criteria,
                "milestones": [{"id": f"M{n}"} for n in range(1, milestones + 1)],
            }
        },
    }


class ProbeRowTests(unittest.TestCase):
    """A probe is run by the runner, so a citation in that field is refused before the shell sees it (#1769)."""

    ROW = {
        "claim": "The report prints one row per project.",
        "example": "Given two projects, when the report runs, then two rows print.",
        "source": "report.py",
    }

    def runner(self, exit_code=0):
        calls = []

        def run(command):
            calls.append(command)
            return {"exit_code": exit_code, "tail": "" if not exit_code else "boom"}

        return calls, run

    def rows(self, probe):
        return [dict(self.ROW, probe=probe)]

    def test_a_command_probe_is_run_and_its_receipt_shown(self):
        command = 'python3 -c "from report import rows; assert rows"'
        calls, run = self.runner()
        self.assertEqual(
            [{"claim": self.ROW["claim"], "probe": command, "exit_code": 0, "tail": ""}],
            test_cases.run_probes(self.rows(command), run),
        )
        self.assertEqual([command], calls)

    def test_a_probe_that_does_not_exit_zero_names_its_row(self):
        _, run = self.runner(exit_code=1)
        with self.assertRaisesRegex(ValueError, "probes did not exit 0") as raised:
            test_cases.run_probes(self.rows("python3 -c 'assert False'"), run)
        # A probe that ran a test only the stage's own scratch workspace had: the repair is told how to fix it.
        self.assertIn("must write that test itself", str(raised.exception))

    def test_a_reference_in_the_probe_field_is_refused_without_running_it(self):
        # Live run 2026-10-21: an Analyst repair answered the schema's bare `probe` string with its own
        # event ID, the shell failed it with exit 127 and the whole report was rejected over that.
        for reference in ("event:prt_15d4fe55f001J4zgq8FQBqVKqD", "tool:call_7"):
            with self.subTest(reference=reference):
                calls, run = self.runner()
                with self.assertRaisesRegex(ValueError, "is a reference, not a command"):
                    test_cases.run_probes(self.rows(reference), run)
                self.assertEqual([], calls)

    def test_a_command_naming_a_colon_still_runs(self):
        calls, run = self.runner()
        test_cases.run_probes(self.rows('python3 -c "import sys; print(sys.version)"'), run)
        self.assertEqual(1, len(calls))

    def test_a_claim_shown_by_its_source_alone_probes_nothing(self):
        calls, run = self.runner()
        self.assertEqual([], test_cases.run_probes(self.rows(""), run))
        self.assertEqual([], calls)


class CounterexampleProbeTests(unittest.TestCase):
    """Where a job asks for it, a probe must also fail on a deliberately constructed counterexample (#1769)."""

    EDIT = {"file": "report.py", "find": "rows = 2", "replace": "rows = 1"}

    def rows(self, probe="python3 -c 'from report import rows; assert rows == 2'", counterexample=EDIT):
        return [dict(ProbeRowTests.ROW, probe=probe, counterexample=counterexample)]

    def run_with(self, on_code=0, on_counterexample=1):
        calls = []

        def run(command):
            calls.append(("code", command))
            return {"exit_code": on_code, "tail": ""}

        def against(command, counterexample):
            calls.append(("counterexample", command, counterexample["file"]))
            return on_counterexample if isinstance(on_counterexample, dict) else {"exit_code": on_counterexample}

        return calls, run, against

    def test_a_probe_that_fails_on_its_counterexample_is_shown_with_both_exit_codes(self):
        calls, run, against = self.run_with()
        shown = test_cases.run_probes(self.rows(), run, run_counterexample=against)
        self.assertEqual(0, shown[0]["exit_code"])
        self.assertEqual({"file": "report.py", "exit_code": 1, "tail": ""}, shown[0]["counterexample"])
        self.assertEqual(["code", "counterexample"], [call[0] for call in calls])

    def test_a_probe_that_passes_on_its_counterexample_too_is_refused(self):
        # The issue's row: `python3 -c 'assert 2 + 2 == 4'` exits 0 whatever the repository holds.
        _, run, against = self.run_with(on_counterexample=0)
        with self.assertRaisesRegex(ValueError, "did not fail on their counterexample.*report.py changed: exit 0"):
            test_cases.run_probes(self.rows("python3 -c 'assert 2 + 2 == 4'"), run, run_counterexample=against)

    def test_a_counterexample_run_that_did_not_complete_shows_nothing(self):
        for receipt in (
            {"error": "the counterexample's find text occurs 0 times"},
            {"exit_code": None, "timed_out": True},
        ):
            with self.subTest(receipt=receipt):
                _, run, against = self.run_with(on_counterexample=receipt)
                with self.assertRaisesRegex(ValueError, "did not fail on their counterexample"):
                    test_cases.run_probes(self.rows(), run, run_counterexample=against)

    def test_a_probe_without_a_counterexample_is_refused_before_anything_runs(self):
        for counterexample in (None, {}, {"file": "report.py", "find": "", "replace": "x"}):
            with self.subTest(counterexample=counterexample):
                calls, run, against = self.run_with()
                with self.assertRaisesRegex(ValueError, "needs a counterexample"):
                    test_cases.run_probes(self.rows(counterexample=counterexample), run, run_counterexample=against)
                self.assertEqual([], calls)

    def test_a_probe_that_fails_on_the_code_never_reaches_its_counterexample(self):
        calls, run, against = self.run_with(on_code=1)
        with self.assertRaisesRegex(ValueError, "probes did not exit 0"):
            test_cases.run_probes(self.rows(), run, run_counterexample=against)
        self.assertEqual(["code"], [call[0] for call in calls])

    def test_source_only_rows_need_no_counterexample(self):
        calls, run, against = self.run_with()
        self.assertEqual([], test_cases.run_probes(self.rows("", counterexample=None), run, run_counterexample=against))
        self.assertEqual([], calls)

    def test_the_edit_replaces_its_one_occurrence(self):
        self.assertEqual("rows = 1\n", test_cases.apply_counterexample("rows = 2\n", self.EDIT))
        for text in ("", "rows = 2\nrows = 2\n"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "must be copied exactly"):
                test_cases.apply_counterexample(text, self.EDIT)


class CurrentDiagnosisTests(unittest.TestCase):
    def state(self):
        return {
            "investigation": {
                "outcome": "reproduced",
                "output": "old-bug.json",
                "test_cases": [{"id": "T1", "given": "old bug", "when": "pop", "then": "correct order"}],
            },
            "stages": [{"stage": "investigate_bug", "output": "old-bug.json"}],
            "turns": [{"stage_index": 1}],
            "goal_contract": {"body": {"task_kind": "build", "acceptance_criteria": [EXAMPLE]}},
        }

    def test_feature_followup_proves_its_contract_instead_of_the_finished_bug(self):
        state = self.state()
        before = copy.deepcopy(state)
        self.assertEqual([], test_cases.diagnosis_cases(state))
        self.assertEqual(["C2"], [row["id"] for row in test_cases.proof_cases(state, all_due=True)])
        self.assertNotIn("old bug", test_cases.builder_note(state))
        self.assertEqual(before, state, "historical evidence and the current contract stay intact")

    def test_a_second_feature_turn_does_not_reactivate_the_old_bug(self):
        state = self.state()
        state["stages"].append({"stage": "builder", "output": "feature.json"})
        state["turns"].append({"stage_index": 2})
        self.assertEqual([], test_cases.diagnosis_cases(state))

    def test_a_fresh_investigator_or_its_repair_is_current_before_and_after_save(self):
        for stage in ("investigate_bug", "investigate_bug_report_repair"):
            for active in (True, False):
                with self.subTest(stage=stage, active=active):
                    state = self.state()
                    state["investigation"]["output"] = "new-bug.json"
                    row = {"stage": stage, "output": "new-bug.json"}
                    if stage.endswith("_report_repair"):
                        row["original_stage"] = "investigate_bug"
                    if active:
                        state["active_stage"] = row
                    else:
                        state["stages"].append(row)
                    self.assertEqual(state["investigation"]["test_cases"], test_cases.diagnosis_cases(state))

    def test_unbound_rejected_and_historical_outputs_do_not_become_current(self):
        for change in ("missing-output", "wrong-stage", "rejected", "reused-output", "invalid-boundary"):
            with self.subTest(change=change):
                state = self.state()
                state["investigation"]["output"] = "new-bug.json"
                row = {"stage": "investigate_bug", "output": "new-bug.json"}
                if change == "missing-output":
                    state["investigation"].pop("output")
                if change == "wrong-stage":
                    row["stage"] = "investigate_stuck"
                if change == "rejected":
                    row["rejected"] = True
                if change == "reused-output":
                    state["investigation"]["output"] = row["output"] = "old-bug.json"
                if change == "invalid-boundary":
                    state["turns"][-1]["stage_index"] = True
                state["active_stage"] = row
                self.assertEqual([], test_cases.diagnosis_cases(state))

    def test_single_turn_legacy_diagnoses_still_supply_their_cases(self):
        state = self.state()
        state.pop("turns")
        self.assertEqual(state["investigation"]["test_cases"], test_cases.diagnosis_cases(state))


class ContractCasesTests(unittest.TestCase):
    def test_annotated_go_name_binds_only_the_declared_actual_test(self):
        state = {
            "goal_contract": {
                "body": {
                    "acceptance_criteria": [
                        {
                            "id": "AC1",
                            "criterion": "golden behavior",
                            "verification_method": "test: test_c1_golden_vectors — Go test TestC1GoldenVectors in policy_test.go",
                        }
                    ]
                }
            }
        }
        cases = test_cases.contract_cases(state)
        actual = "policy::TestC1GoldenVectors"
        names = [actual, "policy::TestC10GoldenVectors", "policy::TestC1GoldenVectorsExtra"]
        self.assertEqual({"AC1": [actual]}, test_cases.match_cases(cases, names, framework="go"))
        self.assertEqual({"AC1": []}, test_cases.match_cases(cases, names, framework="pytest"))
        for passing, expected in (([actual], "PASS"), (names[1:], "FAIL"), ([], "FAIL")):
            with self.subTest(passing=passing):
                proof = {
                    "framework": {"name": "go"},
                    "verdict": "PASS",
                    "failures": [],
                    "unverified": [],
                    "fail_to_pass": passing,
                }
                regression.check_cases(proof, cases)
                self.assertEqual(expected, proof["verdict"])
        proof = {
            "framework": {"name": "go"},
            "verdict": "PASS",
            "failures": [],
            "unverified": [],
            "fail_to_pass": [actual],
        }
        regression.check_cases(proof, cases, refused={actual: "assertion does not test the behavior"})
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn("assertion does not test the behavior", " ".join(proof["failures"]))

    def test_native_go_declaration_and_python_case_sensitive_name_are_preserved(self):
        self.assertEqual("TestC1GoldenVectors", test_cases.declared_test_name("TestC1GoldenVectors"))
        self.assertEqual("test_C1_vectors", test_cases.declared_test_name("test_C1_vectors — explanation"))
        self.assertEqual(
            {"AC1": []},
            test_cases.match_cases(
                [{"id": "AC1", "test_name": "test_C1_vectors"}], ["test_c1_vectors"], framework="pytest"
            ),
        )
        self.assertIsNone(test_cases.declared_test_name("test_c1_<what it checks>"))

    def test_a_plan_names_a_test_exactly_as_its_runner_reports_it(self):
        # Go keeps every printable character of a subtest name but whitespace (#4556), and pytest names a
        # parametrized case by its id. Each binds only its own test, never a near sibling.
        for framework, declared, runner_id, sibling in (
            (
                "go",
                "TestUnlock/removes_lock,_then_hold",
                "m/rule::TestUnlock/removes_lock,_then_hold",
                "m/rule::TestUnlock/removes_lock",
            ),
            ("go", "TestParse/#00", "m/p::TestParse/#00", "m/p::TestParse/#01"),
            ("go", "TestParse/size=10", "m/p::TestParse/size=10", "m/p::TestParse/size=1"),
            ("go", "TestParse/case_(empty)", "m/p::TestParse/case_(empty)", "m/p::TestParse/case_"),
            ("go", "TestParse/key:value", "m/p::TestParse/key:value", "m/p::TestParse/key"),
            ("go", "TestParse/it's_ok", "m/p::TestParse/it's_ok", "m/p::TestParse/it"),
            ("go", "TestParse/a+b/nested", "m/p::TestParse/a+b/nested", "m/p::TestParse/a+b"),
            ("go", "TestParse/naïve", "m/p::TestParse/naïve", "m/p::TestParse/na"),
            ("go", "TestParser/valid?", "m/p::TestParser/valid?", "m/p::TestParser/valid"),
            ("go", "TestParser/price<0", "m/p::TestParser/price<0", "m/p::TestParser/price<=0"),
            ("pytest", "test_add[1-2]", "tests/test_m.py::test_add[1-2]", "tests/test_m.py::test_add[3-4]"),
            ("pytest", "test_add[a,b]", "tests/test_m.py::Calc::test_add[a,b]", "tests/test_m.py::test_add[a]"),
            (
                "pytest",
                "test_total[empty cart]",
                "tests/test_m.py::test_total[empty cart]",
                "tests/test_m.py::test_total[empty]",
            ),
            (
                "pytest",
                "test_single_item_guard[plain]",
                "tests/test_m.py::WorkerTests::test_single_item_guard[plain]",
                "tests/test_m.py::WorkerTests::test_single_item_guard[plain_2]",
            ),
            (
                "pytest",
                "test_add[hello world (v2)]",
                "tests/test_m.py::Calc::test_add[hello world (v2)]",
                "tests/test_m.py::Calc::test_add[hello world]",
            ),
        ):
            for mark in ("test", "guard"):
                with self.subTest(declared=declared, mark=mark):
                    row = {"id": "AC1", "criterion": "x", "verification_method": f"{mark}: {declared} (existing test)"}
                    cases = test_cases.plan_cases({"acceptance_criteria": [row]})
                    self.assertEqual(declared, cases[0].get("test_name"))
                    self.assertEqual(
                        {"AC1": [runner_id]}, test_cases.match_cases(cases, [runner_id, sibling], framework=framework)
                    )
                    if mark == "guard":
                        self.assertEqual([declared], test_cases.guard_names(cases, framework))

    def test_a_name_followed_by_punctuation_and_an_explanation_is_the_declared_name(self):
        # A live plan wrote "test: TestX_Success; in the new ES test fixture capture ..." and the correctly named
        # test was refused (#4556). A list of names, or "name: ...", keeps the deliberate fallback.
        for text, name in (
            ("TestDomainRemove_Success; in the new fixture capture the fourth argument", "TestDomainRemove_Success"),
            ("TestParse/a,_b; covers the comma case", "TestParse/a,_b"),
            ("test_add[1-2]; parametrized case", "test_add[1-2]"),
            ("test_add[two words]; parametrized case", "test_add[two words]"),
            ("test_adds_two; test_adds_zero", None),
            ("test_add[1], test_add[2]", None),
            ("test_adds_two: the focused regression", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(name, test_cases.declared_test_name(text))

    def test_prose_placeholders_and_sentence_punctuation_are_no_declared_name(self):
        for text in (
            "test_c1_<what_it_checks>",
            "TestParse/<case>",
            "test_add[<params>]",
            "test_add[<two words>]",
            "test_add[]",
            "test_add[two words].",
            "test_add[two words] covers it",
            "test_adds_two.",
            "TestParse/a,",
            "the existing pager tests",
            "tests::exact_multiple",
            "TestParse/a,_b covers it",
        ):
            with self.subTest(text=text):
                self.assertIsNone(test_cases.declared_test_name(text))

    def test_explicit_selector_binding_matches_runner_ids_unambiguously(self):
        for framework, method, ambiguous_ids in (
            (
                "pytest",
                "test: test_total[empty cart]",
                ["tests/test_a.py::test_total[empty cart]", "tests/test_b.py::test_total[empty cart]"],
            ),
            (
                "go",
                "test: TestParser/valid?",
                ["m/a::TestParser/valid?", "m/b::TestParser/valid?"],
            ),
        ):
            with self.subTest(method=method):
                cases = test_cases.plan_cases({"acceptance_criteria": [{"id": "AC1", "verification_method": method}]})
                self.assertEqual({"AC1": []}, test_cases.match_cases(cases, ambiguous_ids, framework=framework))
        # A retained selector not pre-bound before execution still binds once the runner reports a unique match,
        # and refuses to bind when two distinct runner tests match it.
        retained = test_cases.plan_cases(
            {
                "acceptance_criteria": [
                    {"id": "AC1", "verification_method": "guard: WorkerTests::test_single_item_guard[plain]"}
                ]
            }
        )
        self.assertEqual(
            {"AC1": ["tests/test_worker.py::WorkerTests::test_single_item_guard[plain]"]},
            test_cases.match_cases(
                retained,
                [
                    "tests/test_worker.py::WorkerTests::test_single_item_guard[plain]",
                    "tests/test_worker.py::WorkerTests::test_single_item_guard[other]",
                ],
                framework="pytest",
            ),
        )
        self.assertEqual(
            {"AC1": []},
            test_cases.match_cases(
                retained,
                [
                    "tests/test_a.py::WorkerTests::test_single_item_guard[plain]",
                    "tests/test_b.py::WorkerTests::test_single_item_guard[plain]",
                ],
                framework="pytest",
            ),
        )
        self.assertEqual(
            {
                "AC1": [
                    "tests/test_a.py::WorkerTests::test_single_item_guard[plain]",
                    "tests/test_b.py::WorkerTests::test_single_item_guard[plain]",
                ]
            },
            test_cases.ambiguous_cases(
                retained,
                [
                    "tests/test_a.py::WorkerTests::test_single_item_guard[plain]",
                    "tests/test_b.py::WorkerTests::test_single_item_guard[plain]",
                ],
                framework="pytest",
            ),
        )

    def test_go_example_and_fuzz_tests_and_file_qualified_rust_selectors_bind_cleanly(self):
        self.assertEqual("ExampleLRU", test_cases.declared_test_name("ExampleLRU"))
        self.assertEqual("Example_basic", test_cases.declared_test_name("Example_basic — checks README"))
        self.assertEqual("FuzzParse/seed#0", test_cases.declared_test_name("FuzzParse/seed#0"))
        for prose in (
            "Example of caching",
            "Examples",
            "Example: prints output",
            "Fuzzing parser",
            "ExampleData/input.json",
            "ExampleHTTP/REST",
        ):
            with self.subTest(prose=prose):
                self.assertIsNone(test_cases.declared_test_name(prose))

        go_cases = test_cases.plan_cases(
            {
                "acceptance_criteria": [
                    {"id": "AC1", "verification_method": "test: ExampleLRU"},
                    {"id": "AC2", "verification_method": "test: FuzzParse"},
                    {"id": "AC3", "verification_method": "guard: m/a::TestEq"},
                    {"id": "AC4", "verification_method": "guard: golang-lru::TestEq"},
                    {"id": "AC5", "verification_method": "guard: golang-lru::ExampleLRU"},
                ]
            }
        )
        go_ids = [
            "github.com/org/testutil/expirable::ExampleLRU",
            "github.com/org/testutil/parse::FuzzParse",
            "m/a::TestEq",
            "m/b::TestEq",
            "golang-lru::TestEq",
            "golang-lru::ExampleLRU",
        ]
        self.assertEqual("ExampleLRU", test_cases.function_name(go_ids[0]))
        self.assertEqual("FuzzParse", test_cases.function_name(go_ids[1]))
        self.assertEqual((None, None, "TestEq"), test_cases.source_target(go_cases[2]))
        self.assertEqual((None, None, "TestEq"), test_cases.source_target(go_cases[3]))
        self.assertEqual((None, None, "ExampleLRU"), test_cases.source_target(go_cases[4]))
        self.assertEqual(
            {
                "AC1": [],
                "AC2": [go_ids[1]],
                "AC3": ["m/a::TestEq"],
                "AC4": ["golang-lru::TestEq"],
                "AC5": ["golang-lru::ExampleLRU"],
            },
            test_cases.match_cases(go_cases, go_ids, framework="go"),
        )
        self.assertEqual(
            {"AC1": [go_ids[0], "golang-lru::ExampleLRU"], "AC2": [], "AC3": [], "AC4": [], "AC5": []},
            test_cases.ambiguous_cases(go_cases, go_ids, framework="go"),
        )
        self.assertEqual(
            {"AC1": [go_ids[0]]},
            test_cases.match_cases(go_cases[:1], go_ids[:4], framework="go"),
        )

        # Non-Go :: selectors (Python dotted classes, JS, Ruby) must not be stripped by the Go package rule.
        self.assertEqual(
            (None, "tests.test_a.TestCls.test_foo", "test_foo"),
            test_cases.source_target({"title": "tests.test_a::TestCls::test_foo"}),
        )
        self.assertEqual(
            (None, "tests.test_a.ExampleHelper.test_foo", "test_foo"),
            test_cases.source_target({"title": "tests.test_a::ExampleHelper::test_foo"}),
        )
        self.assertEqual((None, None, ""), test_cases.source_target({"title": "tests/a.test.js::TestFoo"}))
        self.assertEqual((None, None, ""), test_cases.source_target({"title": "tests/a.rb::TestCls::test_foo"}))

        # Rust file-qualified selectors disambiguate bare collisions (including non-test_ native names)
        # while bare prose like "guard: manual" stays unbound, and Step-2 module ambiguity matches match_cases.
        rust_cases = test_cases.plan_cases(
            {
                "acceptance_criteria": [
                    {"id": "AC1", "verification_method": "guard: test_eq"},
                    {"id": "AC2", "verification_method": "guard: tests/test_version.rs::test_eq"},
                    {"id": "AC3", "verification_method": "guard: tests/pages.rs::exact_multiple"},
                    {"id": "AC4", "verification_method": "guard: manual"},
                    {"id": "AC5", "verification_method": "guard: mod_a::exact_multiple; checks it"},
                ]
            }
        )
        rust_ids = [
            "tests/test_identifier.rs::test_eq",
            "tests/test_version.rs::test_eq",
            "tests/pages.rs::exact_multiple",
            "tests/other.rs::exact_multiple",
            "tests/pages.rs::manual",
            "tests/a.rs::mod_a::exact_multiple",
            "tests/b.rs::outer::mod_a::exact_multiple",
        ]
        self.assertEqual(("tests/test_version.rs", None, "test_eq"), test_cases.source_target(rust_cases[1]))
        self.assertEqual(("tests/pages.rs", None, "exact_multiple"), test_cases.source_target(rust_cases[2]))
        self.assertEqual((None, None, ""), test_cases.source_target(rust_cases[3]))
        self.assertIn("TestEq", test_cases._runner_selectors("tests/test_version.rs::TestEq", "cargo"))
        self.assertEqual(
            {
                "AC1": [],
                "AC2": ["tests/test_version.rs::test_eq"],
                "AC3": ["tests/pages.rs::exact_multiple"],
                "AC4": [],
                "AC5": [],
            },
            test_cases.match_cases(rust_cases, rust_ids, framework="cargo"),
        )
        self.assertEqual(
            {
                "AC1": ["tests/test_identifier.rs::test_eq", "tests/test_version.rs::test_eq"],
                "AC2": [],
                "AC3": [],
                "AC4": [],
                "AC5": ["tests/a.rs::mod_a::exact_multiple", "tests/b.rs::outer::mod_a::exact_multiple"],
            },
            test_cases.ambiguous_cases(rust_cases, rust_ids, framework="cargo"),
        )

    def test_approved_test_name_can_prove_two_criteria_with_one_focused_test(self):
        criteria = [
            {"id": "AC1", "criterion": "add returns five", "verification_method": "test: test_adds_two_integers"},
            {
                "id": "AC2",
                "criterion": "the focused suite passes",
                "verification_method": "test: test_adds_two_integers",
            },
        ]
        state = {"goal_contract": {"body": {"acceptance_criteria": criteria}}}
        cases = test_cases.contract_cases(state)
        ids = ["test_add.TestAdd.test_adds_two_integers"]
        self.assertEqual({"AC1": ids, "AC2": ids}, test_cases.match_cases(cases, ids))
        proof = {"verdict": "PASS", "failures": [], "unverified": [], "fail_to_pass": ids}
        regression.check_cases(proof, cases)
        self.assertEqual("PASS", proof["verdict"])
        self.assertEqual([], proof["failures"])
        self.assertEqual(
            {"AC1": [], "AC2": []}, test_cases.match_cases(cases, ["test_add.TestAdd.test_adds_two_integers_extra"])
        )
        missing = {"verdict": "PASS", "failures": [], "unverified": [], "fail_to_pass": []}
        regression.check_cases(missing, cases)
        self.assertEqual("FAIL", missing["verdict"])
        self.assertTrue(all("test_adds_two_integers" in failure for failure in missing["failures"]))

    def test_only_criteria_marked_test_are_cases(self):
        state = {
            "goal_contract": {
                "body": {
                    "milestones": [{"id": "M1"}],
                    "acceptance_criteria": [
                        ORDINARY,
                        EXAMPLE,
                        {**EXAMPLE, "id": "C3", "verification_method": "  TEST: test_c3_x"},
                    ],
                }
            }
        }
        self.assertEqual(
            [
                {"id": "C2", "text": EXAMPLE["criterion"], "test_name": "test_c2_subtracts"},
                {"id": "C3", "text": EXAMPLE["criterion"], "test_name": "test_c3_x"},
            ],
            test_cases.contract_cases(state),
        )
        self.assertEqual("C2: " + EXAMPLE["criterion"], test_cases.case_text(test_cases.contract_cases(state)[0]))

    def test_a_guard_criterion_is_a_preserve_case(self):
        guard = {**EXAMPLE, "id": "C4", "verification_method": "guard: test_c4_adds_still"}
        state = {"goal_contract": {"body": {"milestones": [{"id": "M1"}], "acceptance_criteria": [EXAMPLE, guard]}}}
        self.assertEqual(
            [
                {"id": "C2", "text": EXAMPLE["criterion"], "test_name": "test_c2_subtracts"},
                {"id": "C4", "text": EXAMPLE["criterion"], "test_name": "test_c4_adds_still", "kind": "preserve"},
            ],
            test_cases.contract_cases(state),
        )
        self.assertIn('"guard:"', test_cases.builder_note(state))

    def test_an_approved_revision_may_switch_test_and_guard_but_keeps_the_same_proof(self):
        # A live review-then-fix plan (2026-09-29) could not move a criterion from test: to guard:, as its
        # Plan Reviewer asked, without asking the user.
        import autocode_goals as goals

        def revise(method, text=EXAMPLE["criterion"]):
            state = {
                "goal_contract": {"body": {"acceptance_criteria": [EXAMPLE]}, "approval_status": "approved"},
                "answers": {},
                "user_events": [],
                "brief_feedback": [],
            }
            body = {"acceptance_criteria": [{**EXAMPLE, "criterion": text, "verification_method": method}]}
            goals.revision_guard(state, body, [], "revise_plan")

        revise("guard: test_c2_subtracts")
        revise("  GUARD:  test_c2_subtracts")
        for method, text in (
            ("guard: test_c2_other", EXAMPLE["criterion"]),
            ("Validator reads calc.py", EXAMPLE["criterion"]),
            ("guard: test_c2_subtracts", "Given calc.sub; when sub(5, 3) runs; then it returns 3"),
        ):
            with self.subTest(method=method, text=text), self.assertRaisesRegex(ValueError, "without a user-backed"):
                revise(method, text)

    def test_no_plan_no_cases(self):
        self.assertEqual([], test_cases.contract_cases({}))
        self.assertEqual("", test_cases.builder_note({}))

    def test_a_bug_fix_builder_is_told_to_test_through_code_that_exists_before_the_fix(self):
        # Issue #299: tests using a seam the fix added could not build on the unfixed code.
        def note(kind, criteria=(EXAMPLE,)):
            body = {"task_kind": kind, "milestones": [{"id": "M1"}], "acceptance_criteria": list(criteria)}
            return " ".join(test_cases.builder_note({"goal_contract": {"body": body}}).split())

        for criteria in ((EXAMPLE,), ()):
            with self.subTest(criteria=criteria):
                fix = note("bugfix", criteria)
                self.assertIn("Do not make a test import or reference anything the fix adds", fix)
                self.assertIn("Drive the real failure path through public APIs that exist before the fix", fix)
                self.assertIn("A log line or message alone does not prove the behavior", fix)
                # A guard keeps its own rule: it must pass before the fix, not fail there.
                self.assertIn("a guard: (preserve) test must pass there and after the fix", fix)
        self.assertIn("TESTS NAMED IN THE PLAN", note("bugfix"))
        self.assertNotIn("BUG FIX TESTS", note("build"))

    def test_the_proof_is_required_only_when_the_plan_names_tests(self):
        project = type("Committed", (), {"base": "b"})()
        self.assertTrue(regression.required(feature_state(project, [ORDINARY, EXAMPLE])))
        self.assertFalse(regression.required(feature_state(project, [ORDINARY])))
        # A milestone whose tested criteria are all later ones runs no proof yet.
        early = feature_state(project, [EXAMPLE], milestones=2)
        early["goal_contract"]["body"]["milestones"][1]["acceptance_criteria"] = ["C2"]
        early["current_task"] = {"milestone_id": "M1"}
        self.assertFalse(regression.required(early))
        self.assertEqual("", test_cases.builder_note(early))


def planned(current, accepted=(), batch=None, hash_="h1"):
    """A three-milestone plan: M1 has C1 (test), M2 has C2 (test) and C4 (ordinary), M3 has C3 (test);
    C5 (test) belongs to no milestone."""
    criteria = [
        {"id": cid, "criterion": f"example {cid}", "verification_method": f"test: test_{cid.lower()}_x"}
        for cid in ("C1", "C2", "C3", "C5")
    ] + [dict(ORDINARY, id="C4")]
    milestones = [
        {"id": "M1", "acceptance_criteria": ["C1"]},
        {"id": "M2", "acceptance_criteria": ["C2", "C4"]},
        {"id": "M3", "acceptance_criteria": ["C3"]},
    ]
    progress = {f"{hash_}:{mid}": {"id": mid, "accepted": True, "contract_hash": hash_} for mid in accepted}
    task = {"milestone_ids": list(batch)} if batch else {"milestone_id": current}
    return {
        "goal_contract": {"hash": "h1", "body": {"milestones": milestones, "acceptance_criteria": criteria}},
        "current_task": task,
        "milestone_progress": progress,
    }


class GuardSuiteTests(unittest.TestCase):
    """A guard (preserve case) and its proof's whole suite."""

    GUARDED = {"id": "C4", "kind": "preserve", "text": "it adds", "test_name": "test_c4_adds"}

    def suite_checked(self, case, suite_passing, failing=()):
        proof = {"verdict": "PASS", "failures": [], "unverified": [], "fail_to_pass": [], "pass_to_pass": []}
        regression.check_cases(proof, [case], suite_passing=suite_passing, failing=failing)
        return proof

    def test_a_failing_variant_of_a_guards_test_breaks_it_and_a_namesake_elsewhere_does_not(self):
        passing = ["tests/test_calc.py::test_c4_adds[1-2-3]"]
        proof = self.suite_checked(self.GUARDED, passing, ["tests/test_calc.py::test_c4_adds[1-1-3]"])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn(
            "has a test named after it that fails: tests/test_calc.py::test_c4_adds[1-1-3]", proof["failures"][0]
        )
        go = self.suite_checked(self.GUARDED, ["calc::TestC4Adds/one"], ["calc::TestC4Adds/two"])
        self.assertEqual("FAIL", go["verdict"])
        mixin = self.suite_checked(
            self.GUARDED, ["tests.test_calc.Plain.test_c4_adds"], ["tests.test_calc.Fast.test_c4_adds"]
        )
        self.assertEqual("FAIL", mixin["verdict"])
        elsewhere = self.suite_checked(
            self.GUARDED, ["tests.test_calc.Plain.test_c4_adds"], ["tests.test_other.Fast.test_c4_adds"]
        )
        self.assertEqual("PASS", elsewhere["verdict"], elsewhere["failures"])
        for failing in (["tests/test_other.py::test_c4_adds"], ["tests/test_calc.py::test_c4_adds_more[x]"]):
            with self.subTest(failing=failing):
                proof = self.suite_checked(self.GUARDED, passing, failing)
                self.assertEqual("PASS", proof["verdict"], proof["failures"])
                self.assertEqual({"C4": passing}, proof["case_tests"])

    def test_only_a_guard_naming_its_test_is_proven_by_the_whole_suite(self):
        # A diagnosis's T4 is matched by its id alone; another fix's test_t4_... is not its test.
        by_id = {"id": "T4", "kind": "preserve", "given": "a config file", "when": "it loads", "then": "it is optional"}
        proof = self.suite_checked(by_id, ["tests/test_earlier.py::test_t4_config_file_is_optional"])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual({"T4": []}, proof["case_tests"])
        proof = self.suite_checked(self.GUARDED, ["tests/test_calc.py::test_c4_adds"])
        self.assertEqual(
            ("PASS", {"C4": ["tests/test_calc.py::test_c4_adds"]}), (proof["verdict"], proof["case_tests"])
        )
        # A guard run that did not finish leaves a guard naming its test unproven, not refuted.
        proof = {"verdict": "PASS", "failures": [], "unverified": [], "fail_to_pass": [], "pass_to_pass": []}
        regression.check_cases(proof, [self.GUARDED], incomplete=True)
        self.assertEqual(("UNVERIFIED", []), (proof["verdict"], proof["failures"]))
        self.assertIn("timed out or did not report every test", proof["unverified"][0])
        # Ignored test files copied into the trees keep the whole suite out, and the failure says why.
        proof = {"verdict": "PASS", "failures": [], "unverified": [], "fail_to_pass": [], "pass_to_pass": []}
        regression.check_cases(proof, [self.GUARDED], ignored=["tests/test_scratch.py"])
        self.assertIn("ignored test files are copied into the proof trees: tests/test_scratch.py", proof["failures"][0])

    def test_the_suite_tests_a_changed_or_ignored_test_file_names_are_left_to_the_targeted_run(self):
        folder = Path(tempfile.mkdtemp(prefix="untouched-"))
        (folder / "test_changed.py").write_text("def test_c4_adds():\n    pass\n")
        (folder / "checks.py").write_text("class Mixin:\n    def test_c5_mixed(self):\n        pass\n")
        ids = [
            "test_changed.test_c4_adds",
            "tests.test_guard.Guard.test_c5_mixed",
            "tests/test_other.py::test_c4_adds_more",
            "pkg::TestC4Adds/one",
        ]
        self.assertEqual(
            ids[2:],
            regression.untouched(ids, [folder / "test_changed.py", folder / "checks.py", folder / "missing.py"]),
        )


class RestoreSuiteTests(unittest.TestCase):
    """A restore case naming an existing test in an untouched file is proven by the suite's receipts (#H19)."""

    ADDED = "tests/test_new.py::test_added"
    OLD = "tests/test_old.py::test_x"
    CASES = [
        {
            "id": "C1",
            "kind": "restore",
            "test_name": "test_added",
            "given": "a proof",
            "when": "check_cases runs",
            "then": "the case is proven",
        },
        {
            "id": "C2",
            "kind": "restore",
            "test_name": "test_x",
            "given": "a proof",
            "when": "check_cases runs",
            "then": "the case is proven",
        },
    ]

    def proof(self):
        return {
            "verdict": "PASS",
            "failures": [],
            "unverified": [],
            "fail_to_pass": [self.ADDED],
            "pass_to_pass": [],
        }

    def checked(self, cases, proof=None, **options):
        proof = proof or self.proof()
        regression.check_cases(proof, cases, **options)
        return proof

    def test_ac1_restore_case_matches_untouched_suite_test(self):
        proof = self.checked(self.CASES, suite_restored=[self.OLD])
        self.assertEqual(("PASS", []), (proof["verdict"], proof["failures"]))
        self.assertEqual({"C1": [self.ADDED], "C2": [self.OLD]}, proof["case_tests"])
        self.assertEqual(1, len(proof["notes"]), proof["notes"])
        self.assertTrue(proof["notes"][0].startswith(f"Test case C2's test {self.OLD}"), proof["notes"][0])
        self.assertIn("original code", proof["notes"][0])

    def test_ac2_restore_case_without_suite_test_still_fails(self):
        proof = self.checked(self.CASES)
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual({"C1": [self.ADDED], "C2": []}, proof["case_tests"])
        self.assertTrue(
            proof["failures"][0].endswith(
                "has no test named test_x that passes with the change and did not pass without it"
            )
        )

    def test_ac3_restore_case_by_id_is_not_matched_to_suite(self):
        case = {"id": "T3", "kind": "restore", "given": "a config file", "when": "it loads", "then": "it is optional"}
        proof = self.proof()
        proof["fail_to_pass"] = []
        self.checked([case], proof, by_id=True, suite_restored=["tests/test_old.py::test_t3_config_file_is_optional"])
        self.assertEqual({"T3": []}, proof["case_tests"])
        self.assertEqual("FAIL", proof["verdict"])

    def test_ac4_refused_wrapped_runner_test_is_not_matched(self):
        proof = self.checked(
            [{**self.CASES[1], "id": "C1"}],
            refused={self.OLD: "it runs another test runner"},
            suite_restored=[self.OLD],
        )
        self.assertEqual({"C1": []}, proof["case_tests"])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn(
            "has a test named after it that cannot prove it: it runs another test runner", proof["failures"][0]
        )

    def test_refused_titled_restore_case_is_not_matched_by_criterion_id(self):
        # A node case's declared title was refused as a wrapped runner: the case is matched by that bound
        # title alone, never by an unrelated suite test that happens to carry the criterion id.
        proof = self.proof()
        proof["framework"] = "node"
        case = {"id": "C1", "kind": "restore", "title": "rejects blank", "text": "x"}
        self.checked(
            [case],
            proof,
            refused={"tests/a.test.js::rejects blank": "it runs another test runner"},
            suite_restored=["tests/a.test.js::rejects blank", "tests/other.test.js::test_c1_unrelated"],
        )
        self.assertEqual({"C1": []}, proof["case_tests"])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn(
            "has a test named after it that cannot prove it: it runs another test runner", proof["failures"][0]
        )
        self.assertEqual([], proof.get("notes") or [])

    def test_ac5_targeted_match_keeps_precedence(self):
        proof = self.proof()
        proof["fail_to_pass"] = ["tests/test_changed.py::test_x"]
        self.checked([{**self.CASES[1], "id": "C1"}], proof, suite_restored=[self.OLD])
        self.assertEqual({"C1": ["tests/test_changed.py::test_x"]}, proof["case_tests"])
        self.assertEqual([], [note for note in proof.get("notes") or [] if self.OLD in note])

    def test_ac6_ignored_test_files_keep_suite_from_proving_restore(self):
        proof = self.checked(
            [{**self.CASES[1], "id": "C1"}],
            ignored=["tests/test_scratch.py"],
            suite_restored=[self.OLD],
        )
        self.assertEqual({"C1": []}, proof["case_tests"])
        self.assertEqual("FAIL", proof["verdict"])

    H19_BUGGY = "import sys\nif len(sys.argv) != 2:\n    raise SystemExit(2)\nprint('Hello, ' + sys.argv[1])\n"
    H19_FIXED = (
        "import sys\nif len(sys.argv) != 2 or not sys.argv[1].strip():\n    raise SystemExit(2)\n"
        "print('Hello, ' + sys.argv[1])\n"
    )
    H19_RUN_CLI = (
        "import subprocess, sys, unittest\n\n\nclass GreetingTests(unittest.TestCase):\n"
        "    def run_cli(self, *args):\n"
        "        return subprocess.run([sys.executable, 'greet.py', *args], capture_output=True, text=True)\n\n"
    )
    H19_BLANK = H19_RUN_CLI + "    def test_blank(self):\n        self.assertEqual(2, self.run_cli(' ').returncode)\n"
    H19_HELLO = (
        H19_RUN_CLI
        + "    def test_hello(self):\n        self.assertEqual('Hello, Ada\\n', self.run_cli('Ada').stdout)\n"
    )
    H19_STRIPS = "    def test_blank_strips(self):\n        self.assertEqual(2, self.run_cli('  ').returncode)\n"

    def h19_prove(self, change, cases):
        project = Project(
            {"greet.py": self.H19_BUGGY, "test_blank.py": self.H19_BLANK, "test_greet.py": self.H19_HELLO}
        )
        self.addCleanup(project.close)
        project.write(change)
        state = {
            "base_commit": project.base,
            "settings": {"regression": {"python": sys.executable}},
            "iteration": 1,
            "stages": [],
            "history": [],
            "goal_contract": {"body": {"task_kind": "bugfix", "acceptance_criteria": [], "milestones": [{"id": "M1"}]}},
            "investigation": {"outcome": "reproduced", "test_cases": cases},
        }
        return regression.prove(state, project.root, Path(tempfile.mkdtemp(prefix="restore-suite-proof-")))

    def test_ac10_untouched_file_test_proves_restore_through_regression_prove(self):
        proof = self.h19_prove(
            {"greet.py": self.H19_FIXED, "test_greet.py": self.H19_HELLO + self.H19_STRIPS},
            [
                {"id": "C1", "kind": "restore", "test_name": "test_blank_strips"},
                {"id": "C2", "kind": "restore", "test_name": "test_blank"},
            ],
        )
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(
            {
                "C1": ["test_greet.GreetingTests.test_blank_strips"],
                "C2": ["test_blank.GreetingTests.test_blank"],
            },
            proof["case_tests"],
        )
        self.assertTrue(
            any(
                note.startswith("Test case C2's test test_blank.GreetingTests.test_blank") and "original code" in note
                for note in proof["notes"]
            ),
            proof["notes"],
        )

    def test_ac12_test_in_a_changed_file_is_not_proven_by_the_suite_through_prove(self):
        weakened = self.H19_BLANK.replace("self.assertEqual(2, self.run_cli(' ').returncode)", "self.assertEqual(0, 0)")
        proof = self.h19_prove(
            {
                "greet.py": self.H19_FIXED,
                "test_greet.py": self.H19_HELLO + self.H19_STRIPS,
                "test_blank.py": weakened,
            },
            # A plan case carries its example; the message for a case left without a test quotes it.
            [
                {
                    "id": "C1",
                    "kind": "restore",
                    "test_name": "test_blank",
                    "given": "a blank argument",
                    "when": "greet.py runs",
                    "then": "it exits 2",
                }
            ],
        )
        self.assertEqual({"C1": []}, proof["case_tests"])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn("has no test named test_blank", proof["failures"][0])


class JavaScriptTestNameTests(unittest.TestCase):
    """A JavaScript test's own name is its title, never a word of its file's name."""

    def test_the_name_is_the_title_or_the_test_name_it_begins_with(self):
        for test, name in (
            ("tests/pager.test.js::counts a partial last page", "counts a partial last page"),
            ("tests/pager.test.js::pageCount::counts a partial last page", "counts a partial last page"),
            ("src/pager.test.ts::pageCount > rejects a page size", "rejects a page size"),
            ("tests/pager.test.js::tests that the last page is partial", "tests that the last page is partial"),
            ("tests/pager.test.cjs::adds", "adds"),
            ("tests/pager.test.mjs::test_c1_adds", "test_c1_adds"),
            ("tests/pager.test.js::suite::test_c1_adds two numbers", "test_c1_adds"),
            ("src/pager.test.tsx::suite > test_c2_renders", "test_c2_renders"),
            # Every other runner's id is read as before.
            ("tests/test_pager.py::TestPager::test_counts[a b]", "test_counts"),
            ("test_counts[two words]", "test_counts"),
            ("TestUnlock/test_locks", "TestUnlock"),
            ("m/test_pkg::TestUnlock/test_locks", "TestUnlock"),
            ("tests.test_pager.PagerTests.test_counts", "test_counts"),
            ("tests/pages.rs::exact_multiple", "exact_multiple"),
        ):
            with self.subTest(test=test):
                self.assertEqual(name, test_cases.function_name(test))

    def test_a_file_names_a_titled_test_only_by_spelling_its_title(self):
        titled = "tests/pager.test.js::counts a partial last page"
        other = "const {test} = require('node:test');\ntest('rejects a page', () => {});\n"
        self.assertFalse(test_cases.named_in(titled, other), "the word test names no titled test")
        self.assertTrue(test_cases.named_in(titled, other + "test('counts a partial last page', () => {});\n"))
        named = "tests/pager.test.js::test_c1_adds"
        self.assertTrue(test_cases.named_in(named, "test('test_c1_adds', () => {});"))
        self.assertFalse(test_cases.named_in(named, "test('test_c1_adds_more', () => {});"))
        self.assertFalse(test_cases.named_in("", other))


class RSpecExampleNameTests(unittest.TestCase):
    """An RSpec example's own name is what it says, never the last word of its description."""

    EXACT = "spec/pager_spec.rb::Pager.page_count returns the page count for an exact multiple"
    PARTIAL = "spec/pager_spec.rb::Pager.page_count counts a partial last page"
    NAMED = "spec/pager_spec.rb::Pager.page_count test_ac7_rounds_up for eleven items"

    def cases(self, *methods):
        rows = [{"id": f"AC{n}", "criterion": f"c{n}", "verification_method": m} for n, m in enumerate(methods, 1)]
        return test_cases.plan_cases({"acceptance_criteria": rows})

    def test_the_name_is_the_full_description_or_the_test_name_in_it(self):
        for test, name in (
            (self.PARTIAL, "Pager.page_count counts a partial last page"),
            (self.NAMED, "test_ac7_rounds_up"),
            ("spec/test_pager_spec.rb::Pager tests the last page", "Pager tests the last page"),
            ("spec/models/grader_spec.rb::Grader test_grades_case_insensitively", "test_grades_case_insensitively"),
            ("spec/pager_spec.rb::works", "works"),
        ):
            with self.subTest(test=test):
                self.assertEqual(name, test_cases.function_name(test))

    def test_a_file_names_an_example_only_by_quoting_what_it_says(self):
        spec = "RSpec.describe Pager do\n  it 'rejects a page' do\n    expect(Pager.page).to eq(1) # last page\n  end\nend\n"
        self.assertFalse(test_cases.named_in(self.PARTIAL, spec), "a word of the description names no example")
        self.assertTrue(test_cases.named_in(self.PARTIAL, spec + '  it "counts a partial last page" do\n  end\n'))
        self.assertTrue(test_cases.named_in(self.PARTIAL, spec + "  it 'counts a partial last page' do\n  end\n"))
        self.assertTrue(test_cases.named_in(self.PARTIAL, "it('Pager.page_count counts a partial last page') { }"))
        self.assertFalse(test_cases.named_in(self.PARTIAL, "it 'a partial last' do\nend\n"))
        self.assertTrue(test_cases.named_in(self.NAMED, "it 'test_ac7_rounds_up for eleven items' do"))
        self.assertFalse(test_cases.named_in(self.NAMED, "it 'test_ac7_rounds_up_twice' do"))

    def test_a_guard_names_an_existing_example_by_what_it_says(self):
        ids = [self.EXACT, self.PARTIAL, self.NAMED]
        for declared, expected in (
            ("guard: counts a partial last page", [self.PARTIAL]),
            ('guard: "counts a partial last page"', [self.PARTIAL]),
            ("guard: Pager.page_count counts a partial last page", [self.PARTIAL]),
            ("guard: counts a partial last page (spec/pager_spec.rb)", [self.PARTIAL]),
            ("guard: returns the page count for an exact multiple", [self.EXACT]),
            ("test: test_ac7_rounds_up", [self.NAMED]),
            # Words from inside a description, or a sentence about the example, name nothing.
            ("guard: counts a partial", []),
            ("guard: a partial last page counts", []),
            ("guard: the existing example 'counts a partial last page' in spec/pager_spec.rb", []),
        ):
            with self.subTest(declared=declared):
                (case,) = self.cases(declared)
                self.assertEqual(expected, test_cases.match_cases([case], ids, framework="rspec")["AC1"])
        # Minitest and every runner whose tests are identifiers read no declaration as a description.
        (case,) = self.cases("guard: counts a partial last page")
        for framework in ("pytest", "go", None):
            with self.subTest(framework=framework):
                self.assertEqual([], test_cases.match_cases([case], ids, framework=framework)["AC1"])

    def test_two_examples_that_say_the_same_are_both_the_guards(self):
        ids = [self.PARTIAL, "spec/offset_spec.rb::Pager.offset counts a partial last page"]
        (case,) = self.cases("guard: counts a partial last page")
        self.assertEqual(ids, test_cases.match_cases([case], ids, framework="rspec")["AC1"])
        (case,) = self.cases("guard: Pager.offset counts a partial last page")
        self.assertEqual(ids[1:], test_cases.match_cases([case], ids, framework="rspec")["AC1"])


class TitledCasesTests(unittest.TestCase):
    """A node:test or Vitest test is named by a free-text title; a plan names an existing one by it."""

    EXISTING = [
        "tests/pager.test.js::returns the page count for an exact multiple",
        "tests/pager.test.js::rejects a page size that is not positive",
        "tests/pager.test.js::counts a partial last page",
    ]
    NEW = "tests/pager.guard.test.js::test_ac5_invalid_sizes_throw_same_message"

    def cases(self, *methods):
        rows = [{"id": f"AC{n}", "criterion": f"c{n}", "verification_method": m} for n, m in enumerate(methods, 1)]
        return test_cases.plan_cases({"acceptance_criteria": rows})

    def refactor(self):
        # The criteria a real Planner wrote for a refactor of a node:test project.
        return self.cases(
            "Validator reads src/pager.js",
            "guard: returns the page count for an exact multiple",
            "guard: counts a partial last page",
            "guard: rejects a page size that is not positive",
            "guard: test_ac5_invalid_sizes_throw_same_message",
        )

    def test_a_declared_title_is_bound_only_where_a_test_has_it(self):
        cases = self.refactor()
        ids = [*self.EXISTING, self.NEW]
        self.assertEqual(
            {"AC2": [ids[0]], "AC3": [ids[2]], "AC4": [ids[1]], "AC5": [ids[3]]},
            test_cases.match_cases(cases, ids, framework="node"),
        )
        self.assertEqual(
            [
                "returns the page count for an exact multiple",
                "counts a partial last page",
                "rejects a page size that is not positive",
                "test_ac5_invalid_sizes_throw_same_message",
            ],
            [case["test_name"] for case in test_cases.titled(cases, "node", ids)],
        )
        # A runner whose tests are identifiers never reads a declaration as a title.
        for framework in ("pytest", "go", "cargo", None):
            with self.subTest(framework=framework):
                self.assertEqual(cases, test_cases.titled(cases, framework, ids))
                self.assertEqual([], test_cases.match_cases(cases, ids, framework=framework)["AC2"])

    def test_a_title_runners_proof_is_told_of_guards_that_are_titles(self):
        # Titles are bound to tests only after the suite ran, so guards that were all titles named nothing
        # and the proof never ran the suite that holds the existing tests.
        cases = self.refactor()
        titles = [
            "counts a partial last page",
            "rejects a page size that is not positive",
            "returns the page count for an exact multiple",
        ]
        for framework in ("node", "vitest", "jest", "rspec"):
            with self.subTest(framework=framework):
                self.assertEqual(
                    [*titles, "test_ac5_invalid_sizes_throw_same_message"], test_cases.guard_names(cases, framework)
                )
                self.assertEqual(titles, test_cases.guard_names(cases[:3], framework))
        # A runner whose tests are identifiers has only the exact names; a test: case is never a guard.
        for framework in ("pytest", "go", None):
            with self.subTest(framework=framework):
                self.assertEqual(
                    ["test_ac5_invalid_sizes_throw_same_message"], test_cases.guard_names(cases, framework)
                )
                self.assertEqual([], test_cases.guard_names(cases[:3], framework))
        self.assertEqual([], test_cases.guard_names(self.cases("test: counts a partial last page"), "node"))

    def test_a_declaration_that_is_no_tests_title_keeps_the_criterion_id(self):
        cases = self.cases("guard: the existing tests keep passing", "guard: counts a partial")
        ids = [*self.EXISTING, "tests/pager.test.js::test_ac1_existing_behavior", "tests/pager.test.js::test_ac2_x"]
        self.assertEqual(cases, test_cases.titled(cases, "node", ids))
        self.assertEqual({"AC1": [ids[3]], "AC2": [ids[4]]}, test_cases.match_cases(cases, ids, framework="node"))

    def test_a_title_may_be_quoted_annotated_or_nested_in_a_suite(self):
        ids = [
            "tests/pager.test.js::pageCount::counts a partial last page",
            "tests/pager.test.ts::pageCount > rejects a page size (zero or negative)",
            "tests/other.test.js::counts a partial last page - with a remainder",
        ]
        for declared, framework, expected in (
            ("guard: counts a partial last page", "node", [ids[0]]),
            ('guard: "counts a partial last page"', "node", [ids[0]]),
            ("guard: `counts a partial last page` (tests/pager.test.js)", "node", [ids[0]]),
            ("guard: counts a partial last page — the existing test", "node", [ids[0]]),
            # The longest title a declaration spells out is the one it names.
            ("guard: counts a partial last page - with a remainder", "node", [ids[2]]),
            ("guard: rejects a page size (zero or negative)", "vitest", [ids[1]]),
            ("guard: pageCount > rejects a page size (zero or negative)", "vitest", [ids[1]]),
            ("test: 'counts a partial last page", "node", []),  # an unclosed quote names nothing
        ):
            with self.subTest(declared=declared):
                (case,) = self.cases(declared)
                self.assertEqual(expected, test_cases.match_cases([case], ids, framework=framework)["AC1"])

    def checked(self, cases, framework="node", **lists):
        proof = {"framework": {"name": framework}, "verdict": "PASS", "failures": [], "unverified": []}
        proof.update(fail_to_pass=lists.pop("fail_to_pass", []), pass_to_pass=lists.pop("pass_to_pass", []))
        regression.check_cases(proof, cases, **lists)
        return proof

    def test_a_guard_on_an_existing_titled_test_rests_on_the_suite(self):
        # The refactor added one test file, so only it ran in the targeted proof; the existing tests are
        # in the suite. Each guard was looked for as test_ac2_..., and the run copied the tests to pass.
        cases = [case for case in self.refactor() if case.get("kind")]
        proof = self.checked(cases, pass_to_pass=[self.NEW], suite_passing=[*self.EXISTING, self.NEW])
        self.assertEqual("PASS", proof["verdict"], proof)
        self.assertEqual(
            {"AC2": [self.EXISTING[0]], "AC3": [self.EXISTING[2]], "AC4": [self.EXISTING[1]], "AC5": [self.NEW]},
            proof["case_tests"],
        )
        other = self.checked(cases, "pytest", pass_to_pass=[self.NEW], suite_passing=[*self.EXISTING, self.NEW])
        self.assertEqual("FAIL", other["verdict"])

    def test_a_guard_whose_titled_test_fails_with_the_change_is_broken(self):
        cases = self.cases("guard: counts a partial last page")
        proof = self.checked(cases, suite_passing=self.EXISTING[:2], failing=[self.EXISTING[2]])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn("has no test named counts a partial last page", " ".join(proof["failures"]))

    def test_a_new_test_declared_by_its_title_proves_a_restored_case(self):
        cases = self.cases("test: counts a partial last page", "guard: rejects a page size that is not positive")
        proof = self.checked(cases, fail_to_pass=[self.EXISTING[2]], pass_to_pass=[self.EXISTING[1]])
        self.assertEqual("PASS", proof["verdict"], proof)
        self.assertEqual({"AC1": [self.EXISTING[2]], "AC2": [self.EXISTING[1]]}, proof["case_tests"])


class MilestoneScopeTests(unittest.TestCase):
    """A case is due once its milestone is current or accepted; unassigned ones at the end."""

    def ids(self, state):
        return [case["id"] for case in test_cases.contract_cases(state)]

    def test_the_first_milestone_proves_only_its_own_tests(self):
        self.assertEqual({"C1"}, test_cases.in_scope(planned("M1")))
        self.assertEqual(["C1"], self.ids(planned("M1")))

    def test_later_milestones_also_prove_the_accepted_ones(self):
        self.assertEqual(["C1", "C2"], self.ids(planned("M2", accepted=["M1"])))

    def test_acceptance_under_another_contract_does_not_count(self):
        self.assertEqual(["C2"], self.ids(planned("M2", accepted=["M1"], hash_="old")))

    def test_a_parallel_batch_proves_every_member(self):
        self.assertEqual(["C1", "C3"], self.ids(planned(None, batch=["M1", "M3"])))

    def test_everything_is_due_once_every_milestone_is_reached(self):
        state = planned("M3", accepted=["M1", "M2"])
        self.assertIsNone(test_cases.in_scope(state))
        self.assertEqual(["C1", "C2", "C3", "C5"], self.ids(state))

    def test_a_task_without_a_milestone_proves_everything(self):
        state = planned("M1")
        state["current_task"] = {"objective": "legacy task"}
        self.assertEqual(["C1", "C2", "C3", "C5"], self.ids(state))

    def test_a_proof_for_a_smaller_scope_is_not_reused(self):
        state = planned("M2", accepted=["M1"])
        state["regression_proof"] = {"verdict": "PASS", "source_revision": "rev", "case_scope": ["C1"]}
        with (
            patch.object(regression.util, "snapshot", return_value={"revision": "rev"}),
            patch.object(regression, "base_commit", return_value=None),
        ):
            proof = regression.prove(state, Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()))
        self.assertEqual(["C1", "C2"], proof["case_scope"])


class DiagnosedMilestoneScopeTests(unittest.TestCase):
    def planned(self, current="M1", accepted=(), accepted_hash="h"):
        return {
            "investigation": {
                "outcome": "reproduced",
                "test_cases": [
                    {"id": "T1", "given": "bad subtraction", "when": "sub runs", "then": "correct result"},
                    {"id": "T2", "given": "bad multiplication", "when": "mul runs", "then": "correct result"},
                    {"id": "T3", "kind": "preserve", "given": "addition", "when": "add runs", "then": "unchanged"},
                ],
            },
            "goal_contract": {
                "hash": "h",
                "body": {
                    "task_kind": "bugfix",
                    "acceptance_criteria": [
                        {"id": "C1", "criterion": "subtraction", "verification_method": "test: test_t1_subtracts"},
                        {"id": "C2", "criterion": "multiplication", "verification_method": "test: test_t2_multiplies"},
                        {"id": "C3", "criterion": "addition", "verification_method": "guard: test_t3_adds"},
                    ],
                    "milestones": [
                        {"id": "M1", "acceptance_criteria": ["C1"]},
                        {"id": "M2", "acceptance_criteria": ["C2"]},
                        {"id": "M3", "acceptance_criteria": ["C3"]},
                    ],
                },
            },
            "current_task": {"milestone_id": current},
            "milestone_progress": {
                name: {"id": name, "accepted": True, "contract_hash": accepted_hash} for name in accepted
            },
        }

    def ids(self, state, **kwargs):
        return [case["id"] for case in test_cases.proof_cases(state, **kwargs)]

    def test_only_explicitly_bound_due_cases_are_proven_at_a_checkpoint(self):
        state = self.planned()
        before = json.dumps(state, sort_keys=True)
        self.assertEqual(["T1"], self.ids(state))
        self.assertEqual(["T1", "T2", "T3"], self.ids(state, all_due=True))
        self.assertEqual(before, json.dumps(state, sort_keys=True))

    def test_current_and_accepted_cases_are_cumulative_and_final_proof_keeps_the_guard(self):
        self.assertEqual(["T1", "T2"], self.ids(self.planned("M2", accepted=("M1",))))
        self.assertEqual(["T2"], self.ids(self.planned("M2", accepted=("M1",), accepted_hash="old")))
        self.assertEqual(["T1", "T2", "T3"], self.ids(self.planned("M3", accepted=("M1", "M2"))))

    def test_missing_or_shared_test_bindings_keep_every_case_due(self):
        for method in ("Run the project tests", "test: test_t1_t2_combined"):
            with self.subTest(method=method):
                state = self.planned()
                state["goal_contract"]["body"]["acceptance_criteria"][1]["verification_method"] = method
                self.assertEqual(["T1", "T2", "T3"], self.ids(state))

    def test_a_changed_case_kind_cannot_defer_a_preservation_guard(self):
        state = self.planned()
        state["goal_contract"]["body"]["acceptance_criteria"][2]["verification_method"] = "test: test_t3_adds"
        self.assertEqual(["T1", "T2", "T3"], self.ids(state))

    def test_an_unknown_milestone_keeps_every_case_due(self):
        self.assertEqual(["T1", "T2", "T3"], self.ids(self.planned("unknown")))

    def test_checkpoint_rejection_names_only_currently_due_cases(self):
        state = self.planned()
        state["regression_proof"] = {
            "verdict": "PASS",
            "case_scope": ["T1"],
            "case_tests": {"T1": "test_t1_subtracts"},
        }

        self.assertIn("T2, T3", regression.rejection(state))
        self.assertNotIn("T2", regression.rejection(state, all_due=False))

    def test_a_passing_proof_with_no_failed_case_names_the_evidence_the_gate_lacks(self):
        # 2026-10-30 live run: a PASS, current, intact proof was reported as "no proof exists for the
        # current source", because only the independent changed-line acceptance was missing.
        state = self.planned()
        state["regression_proof"] = {
            "verdict": "PASS",
            "source_revision": "candidate-revision",
            "case_scope": ["T1", "T2", "T3"],
            "case_tests": {"T1": "test_t1_subtracts", "T2": "test_t2_multiplies", "T3": "test_t3_adds"},
        }
        self.assertEqual(regression.CHANGED_CODE_REASON, regression.rejection(state, all_due=True))
        self.assertNotIn("no proof exists", regression.rejection(state, all_due=True))

    def test_an_absent_or_failing_proof_still_says_the_source_is_unproven(self):
        self.assertIn("no proof exists for the current source", regression.rejection({"goal_contract": {}}))
        failing = self.planned()
        failing["regression_proof"] = {"verdict": "FAIL", "failures": ["test_t1_subtracts failed"]}
        self.assertIn("test_t1_subtracts failed", regression.rejection(failing))
        self.assertNotEqual(regression.CHANGED_CODE_REASON, regression.rejection(failing))

    def test_native_go_test_names_bind_without_prefix_collisions(self):
        state = self.planned()
        for row, name in zip(
            state["goal_contract"]["body"]["acceptance_criteria"],
            ("test: TestT1Subtracts", "test: TestT2Multiplies", "guard: TestT3Adds"),
            strict=True,
        ):
            row["verification_method"] = name
        self.assertEqual(["T1"], self.ids(state))
        state["goal_contract"]["body"]["acceptance_criteria"][0]["verification_method"] = "test: TestT10Other"
        self.assertEqual(["T1", "T2", "T3"], self.ids(state))

    def test_runner_proof_can_accept_the_first_fix_without_future_tests_and_cannot_finish_the_second(self):
        broken = {
            "calc.py": SEED["calc.py"] + "\n\ndef sub(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a + b\n",
            "test_calc.py": SEED["test_calc.py"],
        }
        project = Project(broken)
        self.addCleanup(project.close)
        candidate = {
            "calc.py": broken["calc.py"].replace(
                "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b"
            ),
            "test_calc.py": FEATURE["test_calc.py"].replace("test_c2_subtracts", "test_t1_subtracts"),
        }
        project.write(candidate)
        state = feature_state(project, [], milestones=2)
        scoped = self.planned()
        state.update({key: scoped[key] for key in ("investigation", "goal_contract", "current_task")})
        state["goal_contract"]["body"]["milestones"] = state["goal_contract"]["body"]["milestones"][:2]
        # The preservation case remains due at final completion, even if no milestone assigns it.
        proof = regression.prove(state, project.root, project.root / ".autocode" / "runs" / "m1")
        self.assertEqual("PASS", proof["verdict"], proof)
        self.assertEqual(["T1"], proof["case_scope"])
        self.assertTrue(regression.complete(state, proof["source_revision"]))
        self.assertFalse(regression.complete(state, proof["source_revision"], all_due=True))
        self.assertEqual(["T1"], regression.handoff(state)["case_scope"])
        self.assertIn("T2, T3", regression.rejection(state))
        self.assertNotIn("T2, T3", regression.rejection(state, all_due=False))
        state["current_task"] = {"milestone_id": "M2"}
        state["milestone_progress"] = {"M1": {"id": "M1", "accepted": True, "contract_hash": "h"}}
        proof = regression.prove(state, project.root, project.root / ".autocode" / "runs" / "m2")
        self.assertNotEqual("PASS", proof["verdict"])
        self.assertEqual(["T1", "T2", "T3"], proof["case_scope"])
        candidate["calc.py"] = candidate["calc.py"].replace(
            "def mul(a, b):\n    return a + b", "def mul(a, b):\n    return a * b"
        )
        candidate["test_calc.py"] += (
            "\n    def test_t2_multiplies(self):\n        self.assertEqual(6, calc.mul(2, 3))\n"
            "\n    def test_t3_adds(self):\n        self.assertEqual(3, add(1, 2))\n"
        )
        project.write(candidate)
        proof = regression.prove(state, project.root, project.root / ".autocode" / "runs" / "complete")
        self.assertEqual("PASS", proof["verdict"], proof)
        self.assertEqual(["T1", "T2", "T3"], proof["case_scope"])
        self.assertTrue(regression.complete(state, proof["source_revision"], all_due=True))


class FinalCompletionScopeTests(unittest.TestCase):
    """A test criterion of a milestone the run has not reached is still owed a proof at final completion (#1112)."""

    @staticmethod
    def state():
        return {
            "goal_contract": {
                "hash": "h",
                "body": {
                    "task_kind": "feature",
                    "acceptance_criteria": [
                        {"id": "C1", "criterion": "one", "verification_method": "python3 -m unittest"},
                        {"id": "C2", "criterion": "two", "verification_method": "test: test_c2_add_rejects_empty"},
                    ],
                    "milestones": [
                        {"id": "M1", "acceptance_criteria": ["C1"]},
                        {"id": "M2", "acceptance_criteria": ["C2"]},
                    ],
                },
            },
            "current_task": {"milestone_id": "M1"},
            "milestone_progress": {},
        }

    def test_completion_without_a_proof_of_a_later_milestones_test_is_refused(self):
        state = self.state()
        self.assertFalse(regression.required(state))
        self.assertTrue(regression.required(state, all_due=True))
        self.assertTrue(regression.complete(state, "rev"))
        self.assertFalse(regression.complete(state, "rev", all_due=True))

    def test_a_milestone_review_proves_only_the_cases_due_now(self):
        # review_completion also reviews M1 before M2 is built: M2's unbuilt test must not fail M1's proof.
        state = self.state()
        with (
            patch.object(regression.schedule, "guard"),
            patch.object(regression.runner_check, "clear"),
            patch.object(regression.source_scope, "snapshot", return_value={"revision": "rev"}),
            patch.object(regression, "prove") as prove,
        ):
            regression.before_review(state, "review_completion", "/work", "/run")
            prove.assert_not_called()
            state["current_task"] = {"milestone_id": "M2"}
            regression.before_review(state, "review_completion", "/work", "/run")
        prove.assert_called_once_with(state, "/work", "/run")


class TwoMilestoneProofTests(unittest.TestCase):
    """Real repositories: M1 delivers sub (C1), M2 delivers mul (C2)."""

    MUL = {
        "calc.py": FEATURE["calc.py"] + "\n\ndef mul(a, b):\n    return a * b\n",
        "test_calc.py": FEATURE["test_calc.py"].replace("test_c2_subtracts", "test_c1_subtracts")
        + "\n    def test_c2_multiplies(self):\n        self.assertEqual(6, calc.mul(2, 3))\n",
    }

    def prove(self, files, current, accepted=()):
        project = Project(SEED)
        self.addCleanup(project.close)
        project.write(files)
        criteria = [
            {**EXAMPLE, "id": "C1", "verification_method": "test: test_c1_subtracts"},
            {
                **EXAMPLE,
                "id": "C2",
                "criterion": "Given calc.mul; when mul(2, 3) runs; then it returns 6",
                "verification_method": "test: test_c2_multiplies",
            },
        ]
        state = feature_state(project, criteria, milestones=2)
        state["goal_contract"]["hash"] = "h"
        state["goal_contract"]["body"]["milestones"] = [
            {"id": "M1", "acceptance_criteria": ["C1"]},
            {"id": "M2", "acceptance_criteria": ["C2"]},
        ]
        state["current_task"] = {"milestone_id": current}
        state["milestone_progress"] = {
            f"h:{mid}": {"id": mid, "accepted": True, "contract_hash": "h"} for mid in accepted
        }
        return regression.prove(state, project.root, Path(tempfile.mkdtemp(prefix="milestone-proof-")))

    def test_the_first_milestone_is_proven_without_the_second(self):
        m1 = {"calc.py": FEATURE["calc.py"], "test_calc.py": FEATURE["test_calc.py"].replace("test_c2_", "test_c1_")}
        proof = self.prove(m1, "M1")
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["C1"], sorted(proof["case_tests"]))

    def test_the_second_milestone_proves_both(self):
        proof = self.prove(self.MUL, "M2", accepted=["M1"])
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(
            {"C1": ["test_calc.CalcTests.test_c1_subtracts"], "C2": ["test_calc.CalcTests.test_c2_multiplies"]},
            proof["case_tests"],
        )

    def test_losing_an_accepted_milestones_test_fails_the_later_checkpoint(self):
        without_c1 = {**self.MUL, "test_calc.py": self.MUL["test_calc.py"].replace("test_c1_subtracts", "test_sub")}
        proof = self.prove(without_c1, "M2", accepted=["M1"])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual([], proof["case_tests"]["C1"])


class NewBehaviorVerifyTests(unittest.TestCase):
    """Real repositories and real unittest runs, no model."""

    def project(self):
        project = Project(SEED)
        self.addCleanup(project.close)
        project.write(UNLOADABLE_FEATURE)
        return project

    def test_a_new_test_that_cannot_import_on_base_only_for_the_added_name_proves_a_feature(self):
        # Owner decision 2026-11-24: the base run reports ``sub`` missing, which the change adds and the
        # test imports, so the test that could not load there shows the feature is absent.
        result = self.project().verify(new_behavior=True)
        self.assertEqual(verify.PASS, result["verdict"], result["failures"] + result["unverified"])
        self.assertEqual(["test_calc.CalcTests.test_c2_subtracts"], result["fail_to_pass"])
        self.assertIn("test_calc.CalcTests.test_c2_subtracts", result["not_run_on_base"])
        # The existing test in the edited file passed on the pristine base: preserved, not proof.
        self.assertNotIn("test_calc.CalcTests.test_add", result["fail_to_pass"])
        self.assertTrue(any("sub, which only the change adds" in note for note in result["notes"]), result["notes"])

    def test_the_same_change_is_not_a_bug_reproduction(self):
        result = self.project().verify()
        self.assertEqual(verify.FAIL, result["verdict"])
        self.assertTrue(any("fail to import or collect" in reason for reason in result["failures"]), result["failures"])


class FeatureProofTests(unittest.TestCase):
    def prove(self, criteria, files=FEATURE):
        project = Project(SEED)
        self.addCleanup(project.close)
        project.write(files)
        run_dir = Path(tempfile.mkdtemp(prefix="feature-proof-"))
        return regression.prove(feature_state(project, criteria), project.root, run_dir)

    def test_every_example_has_its_passing_test(self):
        proof = self.prove([ORDINARY, EXAMPLE])
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual({"C2": ["test_calc.CalcTests.test_c2_subtracts"]}, proof["case_tests"])
        artifact = json.loads(Path(proof["path"]).read_text())
        self.assertEqual("PASS", artifact["verdict"])
        self.assertEqual(proof["case_tests"], artifact["case_tests"])
        self.assertEqual(["C2"], artifact["case_scope"])

    def test_an_unchanged_file_of_unknown_role_does_not_stop_the_proof(self):
        # A real repository keeps old files whose role cannot be proven (#2944: seven in Docutils' sandbox/).
        # Unchanged, they stay protected like tests; only a changed one of unknown role stops a run.
        project = Project({**SEED, "mystery_tests.py": "VALUE = 1\n"})
        self.addCleanup(project.close)
        project.write(FEATURE)
        run_dir = Path(tempfile.mkdtemp(prefix="feature-proof-"))
        proof = regression.prove(feature_state(project, [ORDINARY, EXAMPLE]), project.root, run_dir)
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual({"C2": ["test_calc.CalcTests.test_c2_subtracts"]}, proof["case_tests"])

    def test_an_example_without_its_test_fails_the_proof_and_is_named(self):
        missing = {
            **EXAMPLE,
            "id": "C3",
            "criterion": "Given calc.mul; when mul(2, 3) runs; then it returns 6",
            "verification_method": "test: test_c3_multiplies",
        }
        proof = self.prove([EXAMPLE, missing])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual([], proof["case_tests"]["C3"])
        self.assertTrue(any("C3: Given calc.mul" in failure and "test_c3_" in failure for failure in proof["failures"]))
        artifact = json.loads(Path(proof["path"]).read_text())
        self.assertEqual("FAIL", artifact["verdict"])
        self.assertEqual(proof["failures"], artifact["failures"])
        self.assertEqual([], artifact["case_tests"]["C3"])
        self.assertEqual(["C2", "C3"], artifact["case_scope"])

    # Live review-then-fix plans (2026-09-29) could only mark "a timeout before execution is still
    # retried" as test:, which the change never broke; the proof refused it or the plan asked the user.
    GUARD = {
        "id": "C4",
        "criterion": "Given calc.add; when add(1, 2) runs; then it still returns 3",
        "verification_method": "guard: test_c4_add_still_works",
        "human_review": False,
    }
    GUARD_TEST = "\n    def test_c4_add_still_works(self):\n        self.assertEqual(3, add(1, 2))\n"
    OWN_FILE = "import unittest\nfrom calc import add\n\n\nclass GuardTests(unittest.TestCase):" + GUARD_TEST

    def test_a_parenthetical_go_name_is_the_test_the_proof_matches(self):
        method = (
            "test: TestAgentDomainStartPendingModDelayPreFlightAutomatonESSlices "
            "(go test ./rule/preflight/ -run TestAgentDomainStartPendingModDelayPreFlightAutomatonESSlices)"
        )
        state = {
            "goal_contract": {
                "body": {
                    "acceptance_criteria": [
                        {"id": "AC1", "criterion": "external nameservers relay", "verification_method": method}
                    ]
                }
            }
        }
        cases = test_cases.contract_cases(state)
        self.assertEqual("TestAgentDomainStartPendingModDelayPreFlightAutomatonESSlices", cases[0]["test_name"])
        self.assertNotIn("kind", cases[0])
        hyphenated = (
            "test: TestAgentDomainStartPendingModDelayPreFlightImpl/"
            "Run_-_creates_missing_internal_zone_and_stages_status_4 "
            "(go test ./rule/preflight/ -run 'TestAgentDomainStartPendingModDelayPreFlightImpl/"
            "Run_-_creates_missing_internal_zone_and_stages_status_4' -v)"
        )
        named = test_cases.contract_cases(
            {
                "goal_contract": {
                    "body": {
                        "acceptance_criteria": [
                            {"id": "AC3", "criterion": "creates the zone", "verification_method": hyphenated}
                        ]
                    }
                }
            }
        )
        self.assertEqual(
            "TestAgentDomainStartPendingModDelayPreFlightImpl/Run_-_creates_missing_internal_zone_and_stages_status_4",
            named[0]["test_name"],
        )

    def test_guard_only_coverage_passes_when_only_the_test_file_changes(self):
        proof = self.prove([self.GUARD], {"test_guard.py": self.OWN_FILE})
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["test_guard.GuardTests.test_c4_add_still_works"], proof["case_tests"]["C4"])

    def test_a_granted_test_only_exception_proves_coverage_marked_as_test(self):
        import autocode_contract_identity as identity
        import autocode_util as util

        project = Project(SEED)
        self.addCleanup(project.close)
        project.write({"test_guard.py": self.OWN_FILE})
        criterion = {**self.GUARD, "verification_method": "test: test_c4_add_still_works"}
        state = feature_state(project, [criterion])
        contract = state["goal_contract"]
        contract.update(task_id="t", revision=2)
        contract["hash"] = util.digest({"task_id": "t", "revision": 2, "body": contract["body"]})
        state["answers"] = {
            "q": {
                "kind": "permission_answer",
                "contract_token": identity.token(contract),
                "text": "Grant a scoped test-only regression-proof exception for this goal.",
            }
        }
        proof = regression.prove(state, project.root, Path(tempfile.mkdtemp(prefix="coverage-exception-")))
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["test_guard.GuardTests.test_c4_add_still_works"], proof["case_tests"]["C4"])

    def test_a_guard_passes_with_a_test_that_passes_before_and_after(self):
        proof = self.prove([EXAMPLE, self.GUARD], {**FEATURE, "test_guard.py": self.OWN_FILE})
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["test_guard.GuardTests.test_c4_add_still_works"], proof["case_tests"]["C4"])

    def test_a_guard_that_could_not_run_before_counts_with_a_note(self):
        # Its file imports sub, which the change adds, so on the original code the file does not import.
        # The feature's test is proof (owner decision 2026-11-24); the guard's test counts, noted as not
        # shown to have passed before.
        proof = self.prove(
            [EXAMPLE, self.GUARD],
            {**UNLOADABLE_FEATURE, "test_calc.py": UNLOADABLE_FEATURE["test_calc.py"] + self.GUARD_TEST},
        )
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["test_calc.CalcTests.test_c2_subtracts"], proof["case_tests"]["C2"])
        self.assertEqual(["test_calc.CalcTests.test_c4_add_still_works"], proof["case_tests"]["C4"])
        self.assertTrue(any("Preserve case C4" in note for note in proof["notes"]), proof["notes"])

    def test_a_guard_whose_test_ran_and_failed_before_the_change_is_mis_tagged(self):
        new_behavior = {**self.GUARD, "id": "C5", "verification_method": "guard: test_c5_sub_exists"}
        test = (
            "import unittest\nimport calc\n\n\nclass MoreTests(unittest.TestCase):\n"
            "    def test_c5_sub_exists(self):\n        self.assertEqual(2, calc.sub(5, 3))\n"
        )
        proof = self.prove([EXAMPLE, new_behavior], {**FEATURE, "test_more.py": test})
        self.assertEqual("FAIL", proof["verdict"])
        self.assertTrue(
            any("fails on the original code" in failure for failure in proof["failures"]), proof["failures"]
        )

    def prove_unchanged(self, criteria, seed):
        project = Project(seed)
        self.addCleanup(project.close)
        return regression.prove(
            feature_state(project, criteria), project.root, Path(tempfile.mkdtemp(prefix="unchanged-proof-"))
        )

    # A program re-checks a merged workstream after an accepted interface change: its files already
    # conform, so its validation-only plan marks every criterion guard: and changes nothing. A live
    # skeleton re-check (2026-10-06) stopped on "No change" with its guard tests passing.
    def test_a_guard_only_check_of_unchanged_source_passes_when_its_tests_hold(self):
        proof = self.prove_unchanged([ORDINARY, self.GUARD], {**SEED, "test_guard.py": self.OWN_FILE})
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual({"C4": ["test_guard.GuardTests.test_c4_add_still_works"]}, proof["case_tests"])
        self.assertEqual([], proof["fail_to_pass"])
        self.assertEqual({"suite_on_candidate"}, set(proof["checks"]))
        state = {"regression_proof": proof, "goal_contract": {"body": {"acceptance_criteria": [self.GUARD]}}}
        self.assertTrue(regression.complete(state, proof["source_revision"]))

    def test_an_unchanged_source_still_fails_a_guard_without_its_test(self):
        proof = self.prove_unchanged([self.GUARD], SEED)
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual({"C4": []}, proof["case_tests"])
        self.assertTrue(
            any("C4" in failure and "test_c4_add_still_works" in failure for failure in proof["failures"]),
            proof["failures"],
        )
        self.assertFalse(any("No change" in failure for failure in proof["failures"]), proof["failures"])

    def test_an_unchanged_source_fails_a_guard_whose_test_fails(self):
        broken = self.OWN_FILE.replace("self.assertEqual(3, add(1, 2))", "self.assertEqual(4, add(1, 2))")
        proof = self.prove_unchanged([self.GUARD], {**SEED, "test_guard.py": broken})
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual({"C4": []}, proof["case_tests"])
        self.assertTrue(
            any("passes both with the change and on the original code" in failure for failure in proof["failures"]),
            proof["failures"],
        )

    def test_an_ignored_test_file_cannot_prove_a_guard(self):
        project = Project(SEED)
        self.addCleanup(project.close)
        with open(project.root / ".git" / "info" / "exclude", "a") as exclude:
            exclude.write("test_guard.py\n")
        project.write({"test_guard.py": self.OWN_FILE})
        state, run_dir = feature_state(project, [self.GUARD]), Path(tempfile.mkdtemp(prefix="ignored-guard-"))
        # The in-place run held the ignored file from its start, so the proof copies it into its trees.
        launch_inputs.record(state, project.root, run_dir)
        proof = regression.prove(state, project.root, run_dir)
        self.assertEqual("FAIL", proof["verdict"])
        self.assertTrue(any("the whole suite was not consulted" in failure for failure in proof["failures"]))
        self.assertTrue(
            any("Ignored test files" in reason and "test_guard.py" in reason for reason in proof["unverified"]),
            proof["unverified"],
        )

    def test_a_guard_only_change_that_adds_no_test_proves_its_guards_with_existing_tests(self):
        seed = {**SEED, "test_guard.py": self.OWN_FILE}
        commented = {"calc.py": "# Adds two numbers.\n" + SEED["calc.py"]}
        project = Project(seed)
        self.addCleanup(project.close)
        project.write(commented)
        proof = regression.prove(
            feature_state(project, [self.GUARD]), project.root, Path(tempfile.mkdtemp(prefix="guard-change-"))
        )
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual({"C4": ["test_guard.GuardTests.test_c4_add_still_works"]}, proof["case_tests"])
        project.write({"calc.py": "def add(a, b):\n    return a - b\n"})
        broken = regression.prove(
            feature_state(project, [self.GUARD]), project.root, Path(tempfile.mkdtemp(prefix="guard-change-"))
        )
        self.assertEqual("FAIL", broken["verdict"])
        self.assertTrue(
            any("pass on base fail on the candidate" in failure for failure in broken["failures"]), broken["failures"]
        )

    # A program's final check adds its own tests on a branch where merged workstreams already proved each
    # criterion; its guards name their tests, in files it leaves alone (live run, 2026-10-06).
    def test_a_guard_names_an_existing_test_in_a_file_the_change_leaves_alone(self):
        project = Project({**SEED, "test_guard.py": self.OWN_FILE})
        self.addCleanup(project.close)
        project.write(FEATURE)
        proof = regression.prove(
            feature_state(project, [EXAMPLE, self.GUARD]),
            project.root,
            Path(tempfile.mkdtemp(prefix="untouched-guard-")),
        )
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(
            {"C2": ["test_calc.CalcTests.test_c2_subtracts"], "C4": ["test_guard.GuardTests.test_c4_add_still_works"]},
            proof["case_tests"],
        )
        self.assertNotIn("test_guard.GuardTests.test_c4_add_still_works", proof["pass_to_pass"])

    def test_a_guard_whose_test_runs_in_a_second_failing_class_does_not_hold(self):
        # One test, run by two classes (a mixin): the run that fails before and after breaks the guard.
        failing = self.OWN_FILE.replace("GuardTests", "OtherGuardTests").replace("assertEqual(3", "assertEqual(4")
        proof = self.prove_unchanged([self.GUARD], {**SEED, "test_guard.py": self.OWN_FILE + "\n\n" + failing})
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual({"C4": []}, proof["case_tests"])
        self.assertTrue(
            any(
                "has a test named after it that fails: test_guard.OtherGuardTests.test_c4_add_still_works" in failure
                for failure in proof["failures"]
            ),
            proof["failures"],
        )

    def test_a_guard_naming_two_tests_holds_on_an_unchanged_source_by_its_id(self):
        both = {**self.GUARD, "verification_method": "guard: test_c4_add_still_works, test_c4_adds_zero"}
        zero = self.OWN_FILE + "\n    def test_c4_adds_zero(self):\n        self.assertEqual(1, add(1, 0))\n"
        proof = self.prove_unchanged([both], {**SEED, "test_guard.py": zero})
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(2, len(proof["case_tests"]["C4"]), proof["case_tests"])
        # The whole suite stays out of the proof the reviewers read; only the tests matched to a case appear.
        self.assertEqual([], proof["pass_to_pass"])
        # One of its tests failing, before and after, breaks it (review, 2026-10-06).
        failing = zero.replace("assertEqual(1, add(1, 0))", "assertEqual(2, add(1, 0))")
        proof = self.prove_unchanged([both], {**SEED, "test_guard.py": failing})
        self.assertEqual("FAIL", proof["verdict"])
        self.assertTrue(
            any("fails: test_guard.GuardTests.test_c4_adds_zero" in failure for failure in proof["failures"]),
            proof["failures"],
        )

    def test_a_document_that_mentions_a_guards_test_does_not_drop_it(self):
        project = Project({**SEED, "test_guard.py": self.OWN_FILE})
        self.addCleanup(project.close)
        project.write({**FEATURE, "docs/verification.md": "C4 is guarded by test_c4_add_still_works.\n"})
        proof = regression.prove(
            feature_state(project, [EXAMPLE, self.GUARD]), project.root, Path(tempfile.mkdtemp(prefix="doc-guard-"))
        )
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["test_guard.GuardTests.test_c4_add_still_works"], proof["case_tests"]["C4"])

    def test_a_guard_whose_expectation_the_change_rewrote_in_a_fixture_does_not_hold(self):
        # The guard's test file is untouched, but it reads its expectation from a fixture the change rewrites
        # along with the behavior: on the original code with the new fixture it fails (review, 2026-10-06).
        reads = (
            "import json\nimport unittest\nfrom calc import add\n\n"
            "WANT = json.load(open('testdata/add.json'))\n\n\nclass GuardTests(unittest.TestCase):\n"
            "    def test_c4_add_still_works(self):\n        self.assertEqual(WANT['1+2'], add(1, 2))\n"
        )
        seed = {
            "calc.py": SEED["calc.py"],
            "test_guard.py": reads,
            "testdata/add.json": '{"1+2": 3}\n',
            "test_calc.py": "import unittest\nimport calc\n\n\nclass CalcTests(unittest.TestCase):\n"
            "    def test_module(self):\n        self.assertTrue(hasattr(calc, 'add'))\n",
        }
        project = Project(seed)
        self.addCleanup(project.close)
        project.write(
            {
                "calc.py": "def add(a, b):\n    return a + b + 1\n\n\ndef sub(a, b):\n    return a - b\n",
                "test_calc.py": seed["test_calc.py"] + "\n    def test_c2_subtracts(self):\n"
                "        self.assertEqual(2, calc.sub(5, 3))\n",
                "testdata/add.json": '{"1+2": 4}\n',
            }
        )
        proof = regression.prove(
            feature_state(project, [EXAMPLE, self.GUARD]), project.root, Path(tempfile.mkdtemp(prefix="fixture-guard-"))
        )
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual([], proof["case_tests"]["C4"])
        self.assertEqual(["test_calc.CalcTests.test_c2_subtracts"], proof["case_tests"]["C2"])

    def test_a_rewritten_guard_test_is_decided_by_the_targeted_run_not_the_whole_suite(self):
        # The change rewrites the guard's test to assert what only the change adds, and an explicit regression
        # command skips that file: its old version passed on base, but it is not a test that passed before.
        project = Project({**SEED, "test_guard.py": self.OWN_FILE})
        self.addCleanup(project.close)
        rewritten = self.OWN_FILE.replace("from calc import add", "import calc").replace(
            "self.assertEqual(3, add(1, 2))", "self.assertEqual(2, calc.sub(5, 3))"
        )
        project.write({**FEATURE, "test_guard.py": rewritten})
        state = feature_state(project, [EXAMPLE, self.GUARD])
        state["settings"] = {"regression": {"regression_command": f"{sys.executable} -m unittest -v test_calc"}}
        proof = regression.prove(state, project.root, Path(tempfile.mkdtemp(prefix="rewritten-guard-")))
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual([], proof["case_tests"]["C4"])

    def test_an_unchanged_source_never_proves_new_behavior(self):
        proof = self.prove_unchanged([EXAMPLE, self.GUARD], {**FEATURE, "test_guard.py": self.OWN_FILE})
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn("No change: the candidate is identical to the base revision", proof["failures"])


class BaseAndTimeoutTests(unittest.TestCase):
    """Runs created before base_commit was saved, and suites that outlast the default timeout."""

    def recorded(self, project, head):
        snapshot = Path(tempfile.mkdtemp(prefix="first-stage-")) / "before.json"
        snapshot.write_text(json.dumps({"head": head, "files": {}, "revision": "r"}))
        state = feature_state(project, [ORDINARY, EXAMPLE])
        del state["base_commit"]
        state["stages"] = [{"stage": "requirements_gather", "before_ref": str(snapshot)}]
        return state

    def test_a_run_without_a_saved_base_is_proven_against_the_head_its_first_stage_recorded(self):
        project = Project(SEED)
        self.addCleanup(project.close)
        project.write(FEATURE)
        proof = regression.prove(
            self.recorded(project, project.base), project.root, Path(tempfile.mkdtemp(prefix="feature-proof-"))
        )
        self.assertEqual((project.base, "PASS"), (proof["base"], proof["verdict"]), proof["unverified"])

    def test_a_recorded_head_the_source_does_not_descend_from_is_not_a_base(self):
        project = Project(SEED)
        self.addCleanup(project.close)
        self.assertIsNone(regression.base_commit(self.recorded(project, "0" * 40), project.root))
        self.assertIsNone(regression.base_commit({"stages": []}, project.root))

    def test_the_suite_timeout_follows_the_runs_tool_limit(self):
        def timeout(regression_settings=None, **limits):
            return regression.suite_timeout({"settings": {"regression": regression_settings, "limits": limits}})

        self.assertEqual(3600, timeout(tool_timeout_seconds=3600))
        self.assertIsNone(timeout(tool_timeout_seconds=0))
        self.assertEqual(verify.DEFAULT_TIMEOUT, timeout(tool_timeout_seconds=60))
        self.assertEqual(verify.DEFAULT_TIMEOUT, timeout())
        self.assertEqual(7200, timeout({"test_timeout": 7200}, tool_timeout_seconds=0))


class PromptTests(unittest.TestCase):
    def test_planning_stages_get_the_rule_and_requirements_does_not(self):
        from units import autoplanner

        from tests.saved_diagnosis import investigated

        state = investigated(fix_size="large")
        state["settings"]["roles"]["plan_reviewer"] = {"model": "p"}
        state_path = Path(state["workspace"]) / "state.json"
        for stage in ("draft_plan", "finalize_plan"):
            self.assertIn(autoplanner.EXAMPLE_CRITERIA_RULE, autoplanner.context(state, stage, state_path)[0], stage)
        self.assertNotIn(
            autoplanner.EXAMPLE_CRITERIA_RULE, autoplanner.context(state, "requirements_gather", state_path)[0]
        )

    def test_the_plan_reviewer_recomputes_worked_examples(self):
        from units import autoplanner

        from tests.saved_diagnosis import investigated

        state = investigated(fix_size="large")
        state["settings"]["roles"]["plan_reviewer"] = {"model": "p"}
        state_path = Path(state["workspace"]) / "state.json"
        for stage, wanted in (
            ("review_plan", True),
            ("finalize_plan", True),
            ("draft_plan", False),
            ("revise_plan", False),
        ):
            with self.subTest(stage=stage):
                prompt = autoplanner.context(state, stage, state_path)[0]
                self.assertEqual(wanted, "CHECK EVERY WORKED EXAMPLE" in prompt)

    def test_the_plan_reviewer_checks_every_example_against_the_brief(self):
        # A live greenfield run (2026-10-01) transcribed the brief's "ID TEXT [open|done]" into examples
        # without the brackets and everything downstream honestly served the corrupted criteria.
        from units import autoplanner

        from tests.saved_diagnosis import investigated

        state = investigated(fix_size="large")
        state["settings"]["roles"]["plan_reviewer"] = {"model": "p"}
        state_path = Path(state["workspace"]) / "state.json"
        for stage, wanted in (
            ("review_plan", True),
            ("finalize_plan", True),
            ("draft_plan", False),
            ("revise_plan", False),
        ):
            with self.subTest(stage=stage):
                prompt = autoplanner.context(state, stage, state_path)[0]
                self.assertEqual(wanted, "CHECK EVERY EXAMPLE AGAINST THE BRIEF" in prompt)

    def test_every_planning_stage_forbids_timing_criteria_except_requirements(self):
        from units import autoplanner

        from tests.saved_diagnosis import investigated

        state = investigated(fix_size="large")
        state["settings"]["roles"]["plan_reviewer"] = {"model": "p"}
        state_path = Path(state["workspace"]) / "state.json"
        for stage, wanted in (
            ("draft_plan", True),
            ("review_plan", True),
            ("revise_plan", True),
            ("finalize_plan", True),
            ("requirements_gather", False),
        ):
            with self.subTest(stage=stage):
                self.assertEqual(wanted, "NO TIMING CRITERIA" in autoplanner.context(state, stage, state_path)[0])

    def test_the_timing_rule_leaves_hang_guards_and_unchanged_tests_to_autocode(self):
        # Live VS Code test, 2026-11-18: a deadlock fix's plan was blocked for its 30-second thread joins and for
        # the existing suite's timeout=5 waits, and the Planner asked the person twice to choose between the rule
        # and the approved plan. A hang guard is not a speed criterion, and the rule covers what the plan changes.
        from units import autoplanner

        from tests.saved_diagnosis import investigated

        state = investigated(fix_size="large")
        state["settings"]["roles"]["plan_reviewer"] = {"model": "p"}
        state_path = Path(state["workspace"]) / "state.json"
        for stage in ("draft_plan", "review_plan", "revise_plan", "finalize_plan"):
            with self.subTest(stage=stage):
                prompt = autoplanner.context(state, stage, state_path)[0]
                self.assertIn("A hang guard", prompt)
                self.assertIn("an existing test this plan leaves unchanged", prompt)
                self.assertIn("never a question for the person", prompt)

    def test_the_builder_is_told_to_write_the_named_tests(self):
        from units import common

        from tests.saved_diagnosis import approved_fix

        state = approved_fix()
        schemas = Path(test_cases.__file__).with_name("autocode-schemas")
        state_path = Path(state["workspace"]) / "state.json"
        prompt = common.execution_request(state, "builder", state_path, schemas).prompt
        self.assertNotIn("TESTS NAMED IN THE PLAN", prompt)
        self.assertIn("TESTS NAMED IN THE DIAGNOSIS", prompt.split("\nCURRENT HANDOFF DATA\n")[0])
        self.assertIn("BUG FIX TESTS", prompt.split("\nCURRENT HANDOFF DATA\n")[0])
        state.pop("investigation")
        with patch.object(test_cases, "contract_cases", return_value=[{"id": "C2", "text": "x"}]):
            prompt = common.execution_request(state, "builder", state_path, schemas).prompt
        instruction = " ".join(prompt.split("\nCURRENT HANDOFF DATA\n")[0].split())
        self.assertIn("TESTS NAMED IN THE PLAN", instruction)
        self.assertIn("The runner checks fail-first tests and base guards in a separate checkout", instruction)
        self.assertIn(
            "If the approved plan requires your own fail-first run, write and run the new tests first", instruction
        )
        self.assertIn("keep the fix applied after you make it", instruction)
        self.assertIn("Use the existing fail-first receipt for guards it already ran", instruction)
        self.assertIn("Reuse a passing candidate check when its command and inputs are unchanged", instruction)
        self.assertIn("Rerun after a relevant change, failure, or required repetition", instruction)

    def test_both_builder_prompt_paths_assign_base_and_candidate_proof_to_the_runner(self):
        from units import common

        from tests.saved_diagnosis import approved_fix

        state = approved_fix()
        schemas = Path(test_cases.__file__).with_name("autocode-schemas")
        state_path = Path(state["workspace"]) / "state.json"
        diagnosis_prompt = common.execution_request(state, "builder", state_path, schemas).prompt
        state.pop("investigation")
        with patch.object(test_cases, "contract_cases", return_value=[{"id": "C2", "text": "x"}]):
            contract_prompt = common.execution_request(state, "builder", state_path, schemas).prompt
        for heading, prompt in (
            ("TESTS NAMED IN THE DIAGNOSIS", diagnosis_prompt),
            ("TESTS NAMED IN THE PLAN", contract_prompt),
        ):
            with self.subTest(path=heading):
                instruction = " ".join(prompt.split("\nCURRENT HANDOFF DATA\n")[0].split())
                self.assertIn(heading, instruction)
                for obligation in (
                    "The runner independently proves named regression tests fail on base and pass on the candidate",
                    "existing-behavior guards must pass on both",
                    "Do not run a separate Builder pre-fix capture solely to duplicate that proof",
                    "Honor applicable project instructions, explicit person-requested test-first work "
                    "and the approved plan's phase sequence",
                    "Reproduce or probe when needed to diagnose the behavior",
                    "Run required candidate checks",
                    "Preserve every named regression and guard, the independent Tester and Completion Reviewer",
                    "Builder captures never replace the runner's current passing proof",
                ):
                    self.assertIn(obligation, instruction)


if __name__ == "__main__":
    unittest.main()


BUG_SEED = {
    "pager.py": "def page_count(total, size):\n    return total // size\n",
    "test_pager.py": "import unittest\nfrom pager import page_count\n\n\nclass PagerTests(unittest.TestCase):\n"
    "    def test_existing(self):\n        self.assertEqual(2, page_count(10, 5))\n",
}
BUG_FIX = {
    "pager.py": "def page_count(total, size):\n    return (total + size - 1) // size\n",
    "test_pager.py": BUG_SEED["test_pager.py"]
    + "\n    def test_t1_partial_page_counts(self):\n        self.assertEqual(3, page_count(11, 5))\n"
    + "\n    def test_t4_exact_multiple_and_zero(self):\n"
    "        self.assertEqual(2, page_count(10, 5))\n        self.assertEqual(0, page_count(0, 5))\n",
}
T1 = {"id": "T1", "given": "total=11, size=5", "when": "page_count(11, 5)", "then": "returns 3"}
T4 = {
    "id": "T4",
    "given": "total=10 and total=0, size=5",
    "when": "page_count runs",
    "then": "returns 2 and 0",
    "kind": "preserve",
}


class DiagnosisCaseBuilderTests(unittest.TestCase):
    """The live Boltons fix used AC names, leaving the runner's T1–T6 cases unproven."""

    CASES = [
        {
            "id": "T1",
            "given": "IndexedSet([1]) and three lists",
            "when": "update receives the lists",
            "then": "members are [1, 2, 3, 4] and the return value is None",
        },
        {
            "id": "T2",
            "given": "IndexedSet([1]) and two tuples",
            "when": "update receives the tuples",
            "then": "members are [1, 2, 3, 4] and the return value is None",
            "kind": "restore",
        },
        {
            "id": "T3",
            "given": "IndexedSet([1]) and two one-shot iterators",
            "when": "update receives the iterators",
            "then": "members are [1, 2, 3, 4] and both iterators are exhausted",
            "kind": "restore",
        },
        {
            "id": "T4",
            "given": "iterables yielding tuple-valued members",
            "when": "update receives the iterables",
            "then": "each tuple remains one member",
            "kind": "restore",
        },
        {
            "id": "T5",
            "given": "IndexedSet([1])",
            "when": "update receives no arguments",
            "then": "members remain [1] and the return value is None",
            "kind": "preserve",
        },
        {
            "id": "T6",
            "given": "IndexedSet([1]) and [2, 1, 3]",
            "when": "update receives one iterable",
            "then": "members are [1, 2, 3] and the return value is None",
            "kind": "preserve",
        },
    ]

    def test_the_actual_builder_prompt_lists_every_diagnosis_case_and_its_proof(self):
        from units import common

        from tests.saved_diagnosis import approved_fix

        state = approved_fix(test_cases=self.CASES)
        schemas = Path(test_cases.__file__).with_name("autocode-schemas")
        prompt = common.execution_request(state, "builder", Path(state["workspace"]) / "state.json", schemas).prompt
        note = prompt.split("\nCURRENT HANDOFF DATA\n")[0]
        self.assertIn("TESTS NAMED IN THE DIAGNOSIS", note)
        self.assertIn("one separate test for each Investigator case", note)
        self.assertIn("NAMED TEST PROOF", note)
        self.assertIn("BUG FIX TESTS", note)
        for case in self.CASES:
            with self.subTest(case=case["id"]):
                row = next(line for line in note.splitlines() if line.startswith("- " + case["id"] + ":"))
                self.assertIn(test_cases.case_text(case), row)
                self.assertIn("test_" + case["id"].lower() + "_<what it checks>", row)
                self.assertIn(
                    "must pass on the original code and with the fix"
                    if case.get("kind") == "preserve"
                    else "must fail on the original code because of the bug and pass with the fix",
                    row,
                )

    def test_diagnosis_names_take_precedence_over_the_plans_named_criteria(self):
        state = {
            "investigation": {"outcome": "reproduced", "test_cases": [T1, T4]},
            "goal_contract": {
                "body": {
                    "task_kind": "bugfix",
                    "acceptance_criteria": [
                        {"id": "AC1", "criterion": "partial pages", "verification_method": "test: test_ac1_pages"}
                    ],
                }
            },
        }
        note = test_cases.builder_note(state)
        self.assertIn("test_t1_<what it checks>", note)
        self.assertIn("test_t4_<what it checks>", note)
        self.assertNotIn("TESTS NAMED IN THE PLAN", note)
        self.assertEqual([T1, T4], regression.cases(state))

    def test_a_real_proof_still_rejects_plan_names_for_diagnosis_cases(self):
        project = Project(BUG_SEED)
        self.addCleanup(project.close)
        project.write(
            {
                **BUG_FIX,
                "test_pager.py": BUG_FIX["test_pager.py"]
                .replace("test_t1_partial", "test_ac1_partial")
                .replace("test_t4_exact", "test_ac4_exact"),
            }
        )
        state = {
            "base_commit": project.base,
            "settings": {},
            "iteration": 1,
            "stages": [],
            "history": [],
            "goal_contract": {
                "body": {
                    "task_kind": "bugfix",
                    "acceptance_criteria": [
                        {
                            "id": "AC1",
                            "criterion": "partial pages",
                            "verification_method": "test: test_ac1_partial_page_counts",
                        }
                    ],
                    "milestones": [{"id": "M1"}],
                }
            },
            "investigation": {"outcome": "reproduced", "test_cases": [T1, T4]},
        }
        proof = regression.prove(state, project.root, project.evidence)
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual({"T1": [], "T4": []}, proof["case_tests"])
        self.assertIn("test_pager.PagerTests.test_ac1_partial_page_counts", proof["fail_to_pass"])
        self.assertIn("test_pager.PagerTests.test_ac4_exact_multiple_and_zero", proof["pass_to_pass"])
        self.assertTrue(any("test_t1_" in reason for reason in proof["failures"]), proof["failures"])
        self.assertTrue(any("test_t4_" in reason for reason in proof["failures"]), proof["failures"])


class PreserveCaseProofTests(unittest.TestCase):
    """A preserve case (#129) is proven by the runner's own test runs, not a hand-built proof."""

    def prove(self, cases):
        project = Project(BUG_SEED)
        self.addCleanup(project.close)
        project.write(BUG_FIX)
        state = {
            "base_commit": project.base,
            "settings": {},
            "iteration": 1,
            "stages": [],
            "history": [],
            "goal_contract": {"body": {"task_kind": "bugfix", "acceptance_criteria": [], "milestones": [{"id": "M1"}]}},
            "investigation": {"outcome": "reproduced", "test_cases": cases},
        }
        return regression.prove(state, project.root, Path(tempfile.mkdtemp(prefix="preserve-proof-")))

    def test_a_preserve_case_is_proven_by_a_test_that_passes_before_and_after_the_fix(self):
        proof = self.prove([T1, T4])
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["test_pager.PagerTests.test_t1_partial_page_counts"], proof["case_tests"]["T1"])
        self.assertEqual(["test_pager.PagerTests.test_t4_exact_multiple_and_zero"], proof["case_tests"]["T4"])

    def test_the_same_case_as_a_restore_case_still_has_to_fail_first(self):
        proof = self.prove([T1, {**T4, "kind": "restore"}])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual([], proof["case_tests"]["T4"])


class DesignOnlyTests(unittest.TestCase):
    """A design job delivers documents: a live one planned every criterion as a test and added tests/."""

    def state(self, kind):
        return {
            "workflow": {"kind": kind},
            "settings": {"joint_planning": True, "roles": {"plan_reviewer": {}}},
            "goal_contract": {
                "body": {"task_kind": "build", "milestones": [{"id": "M1"}], "acceptance_criteria": [EXAMPLE]}
            },
        }

    def test_a_design_job_has_no_test_cases_and_needs_no_proof(self):
        design = self.state("design")
        self.assertTrue(test_cases.design_only(design))
        self.assertEqual([], test_cases.contract_cases(design))
        self.assertEqual("", test_cases.builder_note(design))
        self.assertFalse(regression.required(design))
        build = self.state("build")
        self.assertFalse(test_cases.design_only(build))
        self.assertEqual(["C2"], [case["id"] for case in test_cases.contract_cases(build)])
        self.assertTrue(regression.required(build))

    def test_the_planner_gets_the_design_rule_instead_of_the_test_rule(self):
        from units import autoplanner

        from tests.saved_diagnosis import state_for

        for kind, present, absent in (
            ("design", autoplanner.DESIGN_DELIVERABLES_RULE, autoplanner.EXAMPLE_CRITERIA_RULE),
            ("build", autoplanner.EXAMPLE_CRITERIA_RULE, autoplanner.DESIGN_DELIVERABLES_RULE),
        ):
            state = {**state_for(), "workflow": {"kind": kind}, "answers": {}, "user_events": []}
            state["settings"]["roles"]["plan_reviewer"] = {"model": "p"}
            prompt, _ = autoplanner.context(state, "draft_plan", Path("/tmp/state.json"))
            with self.subTest(kind=kind):
                self.assertIn(present, prompt)
                self.assertNotIn(absent, prompt)


class FileListingRuleTests(unittest.TestCase):
    """A live Go port's plan made "deliver these four files" a test that listed the repository root;
    it failed on correct code once the scenario's checker built a binary there (2026-09-29)."""

    def test_build_plans_are_told_to_test_behavior_not_the_file_listing(self):
        from units import autoplanner

        from tests.saved_diagnosis import state_for

        state = {**state_for(), "workflow": {"kind": "build"}, "answers": {}, "user_events": []}
        state["settings"]["roles"]["plan_reviewer"] = {"model": "p"}
        prompt, _ = autoplanner.context(state, "draft_plan", Path("/tmp/state.json"))
        rule = "A test checks what the program does, never which files the repository contains."
        self.assertIn(rule, autoplanner.EXAMPLE_CRITERIA_RULE)
        self.assertIn(rule, prompt)
        self.assertIn("checked by the Validator reading the\nrepository", prompt)


class MixedCaseIdTests(unittest.TestCase):
    def test_documented_lowercase_names_match_ids_with_letters_after_digits(self):
        for cid in ("M1A", "M1C", "AC18", "Feature2A"):
            name = "test_" + cid.lower() + "_behavior"
            ids = ["tests.test_sample.Sample." + name, "tests/test_sample.py::Sample::" + name + "[blue]", name]
            with self.subTest(case=cid):
                self.assertEqual({cid: ids}, test_cases.match_cases([{"id": cid}], ids))
        self.assertEqual(
            {"T1": ["TestT1X"], "M1A": ["TestM1A_Behavior"]},
            test_cases.match_cases([{"id": "T1"}, {"id": "M1A"}], ["TestT1X", "TestM1A_Behavior"]),
        )

    def test_case_ids_still_require_whole_tokens_in_the_test_function(self):
        for cid, other in (("M1A", "m1alpha"), ("M1A", "m1a2"), ("T1", "t10"), ("AC18", "ac180")):
            names = [
                "test_" + other + "_behavior",
                "test_" + cid.lower() + ".Test" + cid + ".test_other",
                "tests/test_sample.py::Test" + cid + "::test_other[" + cid + "]",
            ]
            with self.subTest(case=cid, other=other):
                self.assertEqual({cid: []}, test_cases.match_cases([{"id": cid}], names))

    def test_explicit_approved_test_name_never_falls_back_to_case_id(self):
        case = {"id": "M1A", "test_name": "test_specific_behavior"}
        names = ["test_m1a_behavior", "test_specific_behavior_extra", "test_specific_behavior"]
        self.assertEqual({"M1A": ["test_specific_behavior"]}, test_cases.match_cases([case], names))

    def test_real_bug_proof_attributes_restore_and_preserve_mixed_ids(self):
        project = Project(BUG_SEED)
        self.addCleanup(project.close)
        project.write(
            {
                **BUG_FIX,
                "test_pager.py": BUG_FIX["test_pager.py"]
                .replace("test_t1_partial", "test_m1a_partial")
                .replace("test_t4_exact", "test_m1c_exact"),
            }
        )
        state = {
            "base_commit": project.base,
            "settings": {},
            "iteration": 1,
            "stages": [],
            "history": [],
            "goal_contract": {"body": {"task_kind": "bugfix", "acceptance_criteria": [], "milestones": [{"id": "M1"}]}},
            "investigation": {"outcome": "reproduced", "test_cases": [{**T1, "id": "M1A"}, {**T4, "id": "M1C"}]},
        }
        proof = regression.prove(state, project.root, project.evidence)
        self.assertEqual("PASS", proof["verdict"], proof["failures"] + proof["unverified"])
        self.assertEqual(["test_pager.PagerTests.test_m1a_partial_page_counts"], proof["case_tests"]["M1A"])
        self.assertEqual(["test_pager.PagerTests.test_m1c_exact_multiple_and_zero"], proof["case_tests"]["M1C"])


class RegressionProofCitationTests(unittest.TestCase):
    def test_proof_handoff_cites_the_artifact_and_keeps_descriptions_out_of_paths(self):
        import autocode_support as support

        with tempfile.TemporaryDirectory(prefix="proof-citation-") as directory:
            workspace = Path(directory)
            run_dir = workspace / ".autocode" / "run"
            proof_path = run_dir / "proof.json"
            proof_path.parent.mkdir(parents=True)
            proof_path.write_text(json.dumps({"verdict": "PASS", "source_revision": "revision"}))
            state = {
                "goal_contract": {"body": {"task_kind": "bugfix"}},
                "regression_proof": {"verdict": "PASS", "source_revision": "revision", "path": str(proof_path)},
            }
            handoff = regression.handoff(state)
            instruction = regression.PROMPT_NOTES["passed"]["validator"]
            self.assertIn("regression_proof.path", instruction)
            self.assertIn("in evidence_refs", instruction)
            self.assertIn("in the summary", instruction)
            pins = support.evidence_hashes([handoff["path"]], workspace, run_dir)
            self.assertEqual([support.file_hash(proof_path)], list(pins.values()))
            with self.assertRaisesRegex(ValueError, "cite a project file path"):
                support.evidence_hashes(["regression_proof PASS revision"], workspace, run_dir)


class OtherProjectGuardTests(unittest.TestCase):
    """A guard whose test belongs to another project's suite (#2889)."""

    GUARDED = {"id": "C4", "kind": "preserve", "text": "it adds", "test_name": "test_c4_adds"}
    OTHER = {
        "passing": ["frontend/calc.test.mjs::test_c4_adds"],
        "failing": [],
        "complete": True,
        "framework": "node",
        "where": "the repository root",
        "command": "node --test frontend/calc.test.mjs",
        "guards": ["test_c4_adds"],
    }

    def checked(self, cases, others):
        proof = {"verdict": "PASS", "failures": [], "unverified": [], "fail_to_pass": [], "pass_to_pass": []}
        regression.check_cases(proof, cases, others=others)
        return proof

    def test_a_guard_rests_on_its_test_in_another_projects_suite(self):
        proof = self.checked([self.GUARDED], [self.OTHER])
        self.assertEqual(("PASS", {"C4": self.OTHER["passing"]}), (proof["verdict"], proof["case_tests"]), proof)
        self.assertEqual(
            [
                "Preserve case C4's test frontend/calc.test.mjs::test_c4_adds passed on the original code and with "
                "the change in the suite of the repository root (`node --test frontend/calc.test.mjs`), which the "
                "proof's suite cannot run"
            ],
            proof["notes"],
        )
        # Without it the guard is refuted, as before.
        self.assertEqual("FAIL", self.checked([self.GUARDED], [])["verdict"])

    def test_a_failing_variant_there_breaks_the_guard(self):
        broken = {**self.OTHER, "failing": ["frontend/calc.test.mjs::test_c4_adds"]}
        proof = self.checked([self.GUARDED], [broken])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertIn(
            "has a test named after it that fails: frontend/calc.test.mjs::test_c4_adds", proof["failures"][0]
        )

    def test_a_run_there_that_did_not_finish_leaves_only_its_guards_unproven(self):
        unfinished = {**self.OTHER, "passing": [], "complete": False}
        elsewhere = {"id": "C5", "kind": "preserve", "text": "it subtracts", "test_name": "test_c5_subtracts"}
        proof = self.checked([self.GUARDED, elsewhere], [unfinished])
        self.assertEqual("FAIL", proof["verdict"])
        self.assertEqual(1, len(proof["failures"]), proof["failures"])
        self.assertIn("test_c5_subtracts", proof["failures"][0])
        self.assertEqual(
            [
                "Preserve case C4: it adds: the other project's suite that runs its test timed out or did not report "
                "every test, so its test test_c4_adds is not shown to pass before and after the change"
            ],
            proof["unverified"],
        )
        self.assertEqual("UNVERIFIED", self.checked([self.GUARDED], [unfinished])["verdict"])
