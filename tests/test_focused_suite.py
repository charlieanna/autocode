"""A whole detected suite that times out on the original code falls back to the tests nearest the change (#3158).

The proof chooses the bounded command itself and records why; it never leaves the proof UNVERIFIED for a
person to pick a timeout or a test command. A whole suite that runs no test that passes on the original code
(RSpec with one spec file that cannot be loaded, 2026-11-14) falls back the same way, when those tests do
pass there.
"""

import json
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

import autocode_focused_suite as focused_suite
import autocode_regression as regression
import autocode_test_role_inventory as role_inventory
import autocode_util as util
import autocode_verify as verify

from .test_command_receipt import guarded_command_receipt
from .test_verify import Project

CALC_TESTS = (
    "import unittest\nfrom calc import add\nclass Calc(unittest.TestCase):\n"
    " def test_zero(self): self.assertEqual(0, add(0, 0))\n"
)


class FocusedFallbackProofTests(unittest.TestCase):
    def setUp(self):
        self.project = Project(
            {
                "calc.py": "def add(a, b): return a - b\n",
                "test_calc.py": CALC_TESTS,
                "test_slow.py": "import unittest\nclass Slow(unittest.TestCase):\n def test_slow(self): pass\n",
            }
        )
        self.addCleanup(self.project.close)
        self.project.write(
            {
                "calc.py": "def add(a, b): return a + b\n",
                "test_calc.py": CALC_TESTS + " def test_add(self): self.assertEqual(5, add(2, 3))\n",
            }
        )
        self.whole_runs = []
        self.run_dir = self.project.root / ".autocode" / "runs" / "proof"
        self.run_dir.mkdir(parents=True)

    def state(self, **regression_settings):
        return {
            "workspace": str(self.project.root),
            "base_commit": self.project.base,
            "iteration": 1,
            "stages": [],
            "history": [],
            "settings": {"regression": regression_settings},
            "goal_contract": {"body": {"task_kind": "bugfix"}},
        }

    def prove(self, state, *, timeout_all=False, loads_nothing=None):
        """Prove with real commands, except that the whole discovered suite times out without waiting.

        With ``loads_nothing`` it ends at once with no test run instead, as RSpec does when a spec file cannot
        be loaded: ``"whole"`` for the discovered suite alone, ``"all"`` for the nearest tests on the original
        code as well.
        """
        real = verify.run_suite

        def run(framework, command, tree, directory, label, **options):
            whole = "discover" in command
            nearest_on_base = label == "suite-on-base" and not whole
            loads_none = bool(loads_nothing) and (whole or (loads_nothing == "all" and nearest_on_base))
            if not loads_none and not whole and not timeout_all:
                return real(framework, command, tree, directory, label, **options)
            self.whole_runs.append(label)
            output = Path(directory) / (label + ".log")
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                "0 examples, 0 failures, 1 error occurred outside of examples\n"
                if loads_none
                else "test_calc ... ok\n(timed out)\n"
            )
            return guarded_command_receipt(
                {
                    "command": command,
                    "exit_code": 1 if loads_none else None,
                    "timed_out": not loads_none,
                    "output": str(output),
                    "output_sha256": util.file_hash(output),
                    "tail": "",
                    "results_expected": True,
                    "results": None,
                }
            )

        with (
            mock.patch.object(verify, "run_suite", side_effect=run),
            mock.patch.object(verify.diff_coverage, "collect", return_value=None),
        ):
            return regression.prove(state, self.project.root, self.run_dir)

    def test_timed_out_whole_suite_is_replaced_by_the_nearest_tests_and_recorded(self):
        state = self.state(test_timeout=1800)
        proof = self.prove(state)
        self.assertEqual(["suite-on-base"], self.whole_runs)
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        fallback = proof["suite_fallback"]
        self.assertEqual("focused_suite", fallback["decision"])
        self.assertEqual(["test_calc.py"], fallback["tests"])
        self.assertIn("discover", fallback["whole_suite"])
        self.assertEqual(1800, fallback["timeout_seconds"])
        self.assertNotIn("discover", fallback["command"])
        self.assertIn("test_calc.py", fallback["command"])
        self.assertEqual(fallback["command"], proof["commands"]["suite"])
        self.assertIn(fallback["reason"], proof["notes"])
        self.assertIn("1800 seconds", fallback["reason"])
        self.assertIn(focused_suite.review_reason(fallback), proof["review_reasons"])
        self.assertFalse(any("timed out" in reason for reason in proof["unverified"]), proof["unverified"])
        self.assertTrue(any(test.endswith("test_add") for test in proof["fail_to_pass"]), proof["fail_to_pass"])
        recorded = util.read(proof["path"])
        self.assertEqual(fallback, recorded["suite_fallback"])

        # A later proof of the same run does not spend the whole suite's time limit again.
        self.project.write({"calc.py": "def add(a, b):\n    return a + b\n"})
        again = self.prove(state)
        self.assertEqual(["suite-on-base"], self.whole_runs)
        self.assertEqual(verify.PASS, again["verdict"], again)
        self.assertEqual(fallback["command"], again["suite_fallback"]["command"])

    def test_whole_suite_that_runs_no_passing_test_is_replaced_by_the_nearest_tests_and_recorded(self):
        state = self.state(test_timeout=1800)
        proof = self.prove(state, loads_nothing="whole")
        self.assertEqual(["suite-on-base"], self.whole_runs)
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        fallback = proof["suite_fallback"]
        self.assertEqual(["test_calc.py"], fallback["tests"])
        self.assertEqual("no_passing_test", fallback["whole_suite_outcome"])
        self.assertIn("discover", fallback["whole_suite"])
        self.assertEqual(fallback["command"], proof["commands"]["suite"])
        self.assertEqual(fallback["command"], state["regression_baseline"]["command"])
        self.assertIn("The detected whole suite ran no test that passed on the original code", fallback["reason"])
        self.assertIn(fallback["reason"], proof["notes"])
        reason = focused_suite.review_reason(fallback)
        self.assertIn("because the whole suite ran no test that passed on the original code", reason)
        self.assertIn(reason, proof["review_reasons"])
        self.assertEqual([], proof["unverified"])
        self.assertTrue(any(test.endswith("test_add") for test in proof["fail_to_pass"]), proof["fail_to_pass"])

        # Unlike a timeout, this is checked again at the next proof: what kept the suite from running
        # (a service that was down, a file another change restores) may be gone by then.
        self.project.write({"calc.py": "def add(a, b):\n    return a + b\n"})
        again = self.prove(state, loads_nothing="whole")
        self.assertEqual(["suite-on-base", "suite-on-base"], self.whole_runs)
        self.assertEqual(verify.PASS, again["verdict"], again)
        self.assertEqual(fallback["command"], again["suite_fallback"]["command"])

    def test_whole_suite_that_runs_no_passing_test_stays_the_baseline_when_the_nearest_tests_pass_none_either(self):
        # A base on which nothing runs is not evidence (#479): the proof keeps the whole suite and is judged as
        # it was before, with the whole suite's baseline as the run's saved one.
        state = self.state(test_timeout=1800)
        proof = self.prove(state, loads_nothing="all")
        self.assertEqual(["suite-on-base", "suite-on-base", "suite-on-candidate"], self.whole_runs)
        self.assertEqual(verify.UNVERIFIED, proof["verdict"], proof)
        self.assertIsNone(proof["suite_fallback"])
        self.assertIn("discover", proof["commands"]["suite"])
        self.assertIn("discover", state["regression_baseline"]["command"])
        self.assertEqual("broken", state["regression_baseline"]["health"])
        self.assertFalse(any("nearest the change" in reason for reason in proof["review_reasons"]))

    def test_nearest_tests_that_time_out_after_the_whole_suite_ran_nothing_are_not_timed_again(self):
        state = self.state(test_timeout=1800)
        for attempt in range(2):
            self.project.write({"calc.py": f"# attempt {attempt}\ndef add(a, b): return a + b\n"})
            proof = self.prove(state, loads_nothing="whole", timeout_all=True)
            self.assertEqual(verify.UNVERIFIED, proof["verdict"])
            self.assertIsNone(proof["suite_fallback"])
            self.assertIn("discover", state["regression_baseline"]["command"])
        # The whole suite at each proof, and the nearest tests on the original code only once.
        self.assertEqual(3, self.whole_runs.count("suite-on-base"), self.whole_runs)

    def test_explicit_test_command_is_kept_even_when_it_runs_no_passing_test(self):
        command = shlex.quote(sys.executable) + " -m unittest discover -v"
        proof = self.prove(self.state(test_command=command), loads_nothing="whole")
        self.assertEqual(verify.UNVERIFIED, proof["verdict"])
        self.assertIsNone(proof["suite_fallback"])

    def test_a_later_proof_does_not_time_the_whole_suite_out_again_when_the_runtime_changed(self):
        # The runtime a proof binds can change between proofs (a shared virtualenv) or be one the cache cannot
        # bind (an editable install): the whole suite's timeout on the same original code is still settled.
        real = verify.baseline_identity
        calls = []

        def unbound(*args, **kwargs):
            identity = real(*args, **kwargs)
            calls.append(1)
            return {**identity, "environment_hash": f"changed-{len(calls)}", "reuse_supported": False}

        state = self.state(test_timeout=1800)
        with mock.patch.object(verify, "baseline_identity", side_effect=unbound):
            first = self.prove(state)
            self.project.write({"calc.py": "def add(a, b):\n    return a + b\n"})
            again = self.prove(state)
        self.assertEqual(["suite-on-base"], self.whole_runs)
        self.assertEqual(verify.PASS, first["verdict"], first)
        self.assertEqual(verify.PASS, again["verdict"], again)
        self.assertEqual(first["suite_fallback"]["command"], again["suite_fallback"]["command"])

        # A longer limit is a different question, so the whole suite runs again under it.
        state["settings"]["regression"]["test_timeout"] = 3600
        self.project.write({"calc.py": "def add(a, b):\n    return b + a\n"})
        with mock.patch.object(verify, "baseline_identity", side_effect=unbound):
            self.prove(state)
        self.assertEqual(["suite-on-base", "suite-on-base"], self.whole_runs)

    def test_explicit_test_command_is_kept_even_when_it_times_out(self):
        command = shlex.quote(sys.executable) + " -m unittest discover -v"
        proof = self.prove(self.state(test_command=command))
        self.assertEqual(["suite-on-base"], self.whole_runs)
        self.assertEqual(verify.UNVERIFIED, proof["verdict"])
        self.assertIsNone(proof["suite_fallback"])
        self.assertTrue(any("timed out" in reason for reason in proof["unverified"]), proof["unverified"])

    def test_old_runtime_timeout_is_reused_after_upgrade_and_checkpoint_reload(self):
        state = self.state(test_timeout=1800)
        with mock.patch.object(focused_suite, "choose_from_git", return_value=None):
            first = self.prove(state)
        self.assertEqual(verify.UNVERIFIED, first["verdict"])
        cached = state["regression_baseline"]
        legacy_key = util.digest(cached["binding"])
        legacy_record = {"path": cached["path"], "sha256": cached["sha256"]}
        cached["settled_timeouts"] = {legacy_key: legacy_record}
        real = verify.baseline_identity

        def upgraded(*args, **kwargs):
            return {**real(*args, **kwargs), "environment_hash": "upgraded-runtime", "reuse_supported": False}

        with mock.patch.object(verify, "baseline_identity", side_effect=upgraded):
            for attempt in range(2):
                state = json.loads(json.dumps(state))
                self.project.write({"calc.py": f"# upgraded attempt {attempt}\ndef add(a, b): return a + b\n"})
                proof = self.prove(state)
                self.assertEqual(["suite-on-base"], self.whole_runs)
                self.assertEqual(verify.PASS, proof["verdict"], proof["unverified"])
                self.assertEqual(["test_calc.py"], proof["suite_fallback"]["tests"])
                self.assertTrue(any(name.endswith("test_add") for name in proof["fail_to_pass"]))
                self.assertEqual(legacy_record, state["regression_baseline"]["settled_timeouts"][legacy_key])

    def test_focused_baseline_timeout_is_retained_without_repeating_it_or_passing_the_candidate(self):
        state = self.state(test_timeout=1800)
        for attempt in range(3):
            self.project.write({"calc.py": f"# attempt {attempt}\ndef add(a, b): return a + b\n"})
            proof = self.prove(state, timeout_all=True)
            self.assertEqual(verify.UNVERIFIED, proof["verdict"])
            self.assertNotIn("regression_on_candidate", proof["checks"])
            self.assertEqual(["test_calc.py"], proof["suite_fallback"]["tests"])
            # The first proof also runs the changed test once to see where it loads (autocode_test_homes).
            # That run timed out as well: the test stays where it is, and the look is not repeated.
            self.assertEqual(["scratch-command", "suite-on-base", "suite-on-base"], self.whole_runs)
        state["settings"]["regression"]["test_timeout"] = 3600
        self.prove(state, timeout_all=True)
        self.assertEqual(["scratch-command", *["suite-on-base"] * 4], self.whole_runs)

    def test_no_fallback_does_not_relaunch_a_known_baseline_timeout(self):
        state = self.state(test_timeout=1800)
        with mock.patch.object(focused_suite, "choose_from_git", return_value=None):
            for attempt in range(3):
                self.project.write({"calc.py": f"# attempt {attempt}\ndef add(a, b): return a + b\n"})
                proof = self.prove(state)
                self.assertEqual(verify.UNVERIFIED, proof["verdict"])
                self.assertIsNone(proof["suite_fallback"])
                self.assertNotIn("regression_on_candidate", proof["checks"])
                self.assertEqual(["suite-on-base"], self.whole_runs)

    def test_new_regression_tests_use_existing_importers_across_repeated_proofs(self):
        self.project = Project(
            {
                "autocode_calc.py": "def add(a, b): return a - b\n",
                "test_existing.py": CALC_TESTS.replace("from calc", "from autocode_calc"),
                "test_slow.py": "import unittest\nclass Slow(unittest.TestCase):\n def test_slow(self): pass\n",
            }
        )
        self.addCleanup(self.project.close)
        self.run_dir = self.project.root / ".autocode" / "runs" / "proof"
        self.run_dir.mkdir(parents=True)
        self.project.write(
            {
                "test_new.py": CALC_TESTS.replace("from calc", "from autocode_calc")
                + " def test_add(self): self.assertEqual(5, add(2, 3))\n",
            }
        )
        state = self.state(test_timeout=1800)
        real = verify.baseline_identity
        for attempt in range(3):
            self.project.write({"autocode_calc.py": f"# attempt {attempt}\ndef add(a, b): return a + b\n"})
            with mock.patch.object(
                verify, "baseline_identity", side_effect=lambda *a, **k: {**real(*a, **k), "reuse_supported": False}
            ):
                proof = self.prove(state)
            self.assertEqual(verify.PASS, proof["verdict"], proof["unverified"])
            self.assertEqual(["test_existing.py"], proof["suite_fallback"]["tests"])
            self.assertIn("imports", proof["suite_fallback"]["reason"])
            self.assertTrue(any(name.endswith("test_add") for name in proof["fail_to_pass"]))
            self.assertEqual(["suite-on-base"], self.whole_runs)


class NearestTestsTests(unittest.TestCase):
    def roles(self, project, changes):
        return role_inventory.from_git(project.root, project.base, verify.is_test_path, changes=changes)

    def test_import_graph_uses_original_sources_including_relative_and_ambiguous_imports(self):
        sources = {
            "pkg/__init__.py": "",
            "pkg/autocode_calc.py": "X = 1\n",
            "pkg/bridge.py": "from . import autocode_calc\n",
            "other/bridge.py": "X = 1\n",
            "tests/test_direct.py": "import pkg.autocode_calc\ndef test_x(): pass\n",
            "tests/test_relative.py": "from pkg import bridge\ndef test_x(): pass\n",
            "tests/test_flat.py": "import bridge\ndef test_x(): pass\n",
            "tests/test_dynamic.py": "__import__(selected)\ndef test_x(): pass\n",
            "tests/test_dynamic_relative.py": 'import_module(".autocode_calc", package_name)\ndef test_x(): pass\n',
            "tests/test_unrelated.py": "def test_x(): pass\n",
        }
        project = Project(sources)
        self.addCleanup(project.close)
        project.write({"pkg/autocode_calc.py": "X = 2\n", "tests/test_direct.py": "def test_x(): pass\n"})
        changes = {"pkg/autocode_calc.py": "modified"}
        selected = focused_suite.nearest_tests(sources, changes, self.roles(project, changes), read=sources.__getitem__)
        self.assertEqual(
            [
                "tests/test_direct.py",
                "tests/test_dynamic.py",
                "tests/test_dynamic_relative.py",
                "tests/test_flat.py",
                "tests/test_relative.py",
            ],
            selected,
        )

    def test_type_checking_imports_are_excluded_unless_else_or_shadowed_or_dynamic(self):
        sources = {
            "pkg/__init__.py": "",
            "pkg/autocode_calc.py": "X = 1\n",
            "pkg/unused.py": "U = 1\n",
            "pkg/tc_bridge.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from . import autocode_calc\n",
            "tests/test_tc_direct.py": (
                "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import pkg.autocode_calc\ndef test_x(): pass\n"
            ),
            "tests/test_tc_alias.py": (
                "import typing as t\nif t.TYPE_CHECKING:\n    from pkg import autocode_calc\ndef test_x(): pass\n"
            ),
            "tests/test_tc_ext.py": (
                "import typing_extensions as te\n"
                "if te.TYPE_CHECKING:\n"
                "    import pkg.autocode_calc\n"
                "def test_x(): pass\n"
            ),
            "tests/test_tc_transitive.py": "from pkg import tc_bridge\ndef test_x(): pass\n",
            "tests/test_tc_else.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    import pkg.unused\n"
                "else:\n"
                "    import pkg.autocode_calc\n"
                "def test_x(): pass\n"
            ),
            "tests/test_tc_shadowed.py": (
                "from typing import TYPE_CHECKING\n"
                "TYPE_CHECKING = True\n"
                "if TYPE_CHECKING:\n"
                "    import pkg.autocode_calc\n"
                "def test_x(): pass\n"
            ),
            "tests/test_tc_dynamic_outside.py": (
                "from typing import TYPE_CHECKING\n"
                "import importlib\n"
                "if TYPE_CHECKING:\n"
                "    import pkg.unused\n"
                "importlib.import_module(selected)\n"
                "def test_x(): pass\n"
            ),
        }
        project = Project(sources)
        self.addCleanup(project.close)
        project.write({"pkg/autocode_calc.py": "X = 2\n"})
        changes = {"pkg/autocode_calc.py": "modified"}
        selected = focused_suite.nearest_tests(sources, changes, self.roles(project, changes), read=sources.__getitem__)
        self.assertEqual(
            [
                "tests/test_tc_dynamic_outside.py",
                "tests/test_tc_else.py",
                "tests/test_tc_shadowed.py",
            ],
            selected,
        )

    def test_changed_original_tests_and_tests_named_after_changed_products(self):
        project = Project(
            {
                "pkg/calc.py": "X = 1\n",
                "pkg/other.py": "Y = 1\n",
                "tests/test_calc.py": "def test_x(): pass\n",
                "tests/test_other.py": "def test_y(): pass\n",
                "tests/test_unrelated.py": "def test_z(): pass\n",
                "tests/test_gone.py": "def test_g(): pass\n",
            }
        )
        self.addCleanup(project.close)
        project.write({"pkg/calc.py": "X = 2\n", "tests/test_other.py": "def test_y(): assert 1\n"})
        project.write({"tests/test_new.py": "def test_n(): pass\n"})
        (project.root / "tests/test_gone.py").unlink()
        changes = {
            "pkg/calc.py": "modified",
            "tests/test_other.py": "modified",
            "tests/test_new.py": "added",
            "tests/test_gone.py": "deleted",
        }
        base_files = role_inventory.entries(project.root, project.base)
        roles = self.roles(project, changes)
        self.assertEqual(
            ["tests/test_calc.py", "tests/test_other.py"], focused_suite.nearest_tests(base_files, changes, roles)
        )
        framework = verify.Framework("pytest", "python -m pytest -q", python="python")
        chosen = focused_suite.choose(framework, base_files, changes, roles)
        self.assertEqual(["tests/test_calc.py", "tests/test_other.py"], chosen["tests"])
        self.assertIn("tests/test_calc.py tests/test_other.py", chosen["command"])
        self.assertNotIn("test_new.py", chosen["command"])

    def test_nothing_is_chosen_without_an_original_test_or_a_narrower_command(self):
        project = Project({"calc.py": "X = 1\n", "test_suite.py": "def test_x(): pass\n"})
        self.addCleanup(project.close)
        project.write({"calc.py": "X = 2\n", "test_new.py": "def test_n(): pass\n"})
        changes = {"calc.py": "modified", "test_new.py": "added"}
        base_files = role_inventory.entries(project.root, project.base)
        roles = self.roles(project, changes)
        framework = verify.Framework("pytest", "python -m pytest -q", python="python")
        self.assertIsNone(focused_suite.choose(framework, base_files, changes, roles))
        self.assertIsNone(focused_suite.choose(None, base_files, changes, roles))
        whole = mock.Mock(suite="whole")
        whole.targeted.return_value = "whole"
        changes = {"calc.py": "modified", "test_suite.py": "modified"}
        self.assertIsNone(focused_suite.choose(whole, base_files, changes, self.roles(project, changes)))

    def test_an_rspec_spec_is_named_after_the_file_it_tests(self):
        project = Project(
            {
                "app/services/grader.rb": "class Grader\nend\n",
                "app/services/roster.rb": "class Roster\nend\n",
                "spec/services/grader_spec.rb": "RSpec.describe(Grader) {}\n",
                "spec/services/roster_spec.rb": "RSpec.describe(Roster) {}\n",
            }
        )
        self.addCleanup(project.close)
        project.write({"app/services/grader.rb": "class Grader\n  LIMIT = 2\nend\n"})
        changes = {"app/services/grader.rb": "modified"}
        base_files = role_inventory.entries(project.root, project.base)
        roles = self.roles(project, changes)
        self.assertEqual(["spec/services/grader_spec.rb"], focused_suite.nearest_tests(base_files, changes, roles))
        framework = verify.Framework("rspec", "bundle exec rspec", runner="bundle exec rspec")
        chosen = focused_suite.choose(framework, base_files, changes, roles)
        self.assertEqual("bundle exec rspec spec/services/grader_spec.rb", chosen["command"])

    def test_a_whole_suite_is_unusable_when_it_timed_out_or_ran_no_passing_test(self):
        ended = {"timed_out": False, "exit_code": 1, "results": None}
        loaded_nothing = {**ended, "results": {"passed": [], "failed": ["spec/linked_spec.rb::[collection]"]}}
        self.assertTrue(
            focused_suite.unusable({"receipt": {"timed_out": True, "exit_code": None}, "health": "timeout"})
        )
        self.assertTrue(focused_suite.unusable({"receipt": ended, "health": "broken"}))
        self.assertTrue(focused_suite.unusable({"receipt": loaded_nothing, "health": "broken"}))
        # Tests passed before it stopped reporting, or it never ended on its own: judged as before.
        some_passed = {**ended, "results": {"passed": ["test_calc.py::test_zero"], "failed": []}}
        self.assertFalse(focused_suite.unusable({"receipt": some_passed, "health": "broken"}))
        self.assertFalse(focused_suite.unusable({"receipt": {**ended, "exit_code": None}, "health": "broken"}))
        # A command that could not be started is not replaced by another command of the same runner.
        self.assertFalse(focused_suite.unusable({"receipt": {**ended, "exit_code": 127}, "health": "broken"}))
        for health in ("passing", "failing_tests", "failing"):
            with self.subTest(health=health):
                self.assertFalse(focused_suite.unusable({"receipt": ended, "health": health}))
        self.assertFalse(focused_suite.unusable(None))
        # A focused baseline replaces it only when tests passed there; an exit code alone names none.
        self.assertTrue(focused_suite.usable({"receipt": ended, "health": "passing"}))
        self.assertTrue(focused_suite.usable({"receipt": ended, "health": "failing_tests"}))
        for health in ("failing", "broken", "timeout"):
            with self.subTest(health=health):
                self.assertFalse(focused_suite.usable({"receipt": ended, "health": health}))
        self.assertFalse(focused_suite.usable(None))

    def test_a_record_saved_before_the_outcome_was_recorded_reads_as_a_timeout(self):
        self.assertIn(
            "timed out on the original code: pytest t.py", focused_suite.review_reason({"command": "pytest t.py"})
        )

    def test_timed_out_reads_only_a_settled_timeout(self):
        self.assertTrue(focused_suite.timed_out({"receipt": {"timed_out": True}}))
        self.assertFalse(focused_suite.timed_out({"receipt": {"timed_out": False}}))
        self.assertFalse(focused_suite.timed_out(None))

    def test_record_without_a_limit_says_so(self):
        fallback = focused_suite.record(
            {"command": "pytest t.py", "tests": ["t.py"]},
            {"command": "pytest", "receipt": {"output": "o", "timed_out": True}},
            None,
        )
        self.assertIn("within its time limit", fallback["reason"])
        self.assertEqual("o", fallback["whole_suite_output"])

    def test_record_says_what_the_whole_suite_did(self):
        focus = {"command": "pytest t.py", "tests": ["t.py"]}
        timed_out = focused_suite.record(focus, {"command": "pytest", "receipt": {"timed_out": True}}, 900)
        self.assertEqual("timed_out", timed_out["whole_suite_outcome"])
        self.assertIn("did not finish on the original code within 900 seconds", timed_out["reason"])
        broken = focused_suite.record(focus, {"command": "pytest", "receipt": {"timed_out": False}}, 900)
        self.assertEqual("no_passing_test", broken["whole_suite_outcome"])
        self.assertNotIn("900 seconds", broken["reason"])


class BoundedScopeTests(unittest.TestCase):
    def approved_contract(self, methods, validation_plan=(), *, status="approved"):
        rows = [{"id": f"AC{n}", "criterion": "c", "verification_method": m} for n, m in enumerate(methods, 1)]
        body = {
            "task_kind": "bugfix",
            "acceptance_criteria": rows,
            "initial_task": {"kind": "implement", "validation_plan": list(validation_plan)},
        }
        sealed = {"task_id": "t-1", "revision": 1, "body": body}
        return {**sealed, "hash": util.digest(sealed), "approval_status": status}

    def test_uncertain_helper_fanout_steps_down_to_direct_consumers_and_records_gap(self):
        sources = {
            "pkg/leaf.py": "def val(): return 1\n",
            "pkg/helper.py": "import importlib\ndef load(n): return importlib.import_module(n)\n",
            "tests/test_leaf_consumer.py": "import unittest\nimport pkg.leaf\ndef test_x(): pass\n",
        }
        for index in range(focused_suite.MAX_FOCUSED_FILES + 5):
            sources[f"tests/test_helper_{index:03d}.py"] = "import pkg.helper\ndef test_h(): pass\n"
        project = Project(sources)
        self.addCleanup(project.close)
        project.write({"pkg/leaf.py": "def val(): return 2\n"})
        changes = {"pkg/leaf.py": "modified"}
        roles = role_inventory.from_git(project.root, project.base, verify.is_test_path, changes=changes)
        framework = verify.Framework("pytest", "python -m pytest -q", python="python")

        unbounded = focused_suite.nearest_tests(sources, changes, roles, read=sources.__getitem__)
        self.assertEqual(focused_suite.MAX_FOCUSED_FILES + 6, len(unbounded))

        chosen = focused_suite.choose(framework, sources, changes, roles, read=sources.__getitem__)
        self.assertIsNotNone(chosen)
        self.assertEqual("direct_consumers", chosen["selection_scope"])
        self.assertEqual(["tests/test_leaf_consumer.py"], chosen["tests"])
        self.assertEqual(focused_suite.MAX_FOCUSED_FILES + 5, len(chosen["omitted_tests"]))

        fallback = focused_suite.record(chosen, {"command": "pytest", "receipt": {"timed_out": True}}, 1800)
        self.assertEqual("direct_consumers", fallback["selection_scope"])
        self.assertEqual(focused_suite.MAX_FOCUSED_FILES + 5, fallback["omitted_tests_count"])
        self.assertEqual(focused_suite.MAX_OMITTED_SAMPLE, len(fallback["omitted_tests_sample"]))
        self.assertIn("not re-run", fallback["verification_gap"])
        self.assertIn("direct_consumers", fallback["reason"])
        self.assertIn("bounded direct_consumers", focused_suite.review_reason(fallback))

    def test_controller_fanout_selects_approved_plan_tests_without_trusting_draft_or_candidate(self):
        sources = {
            "pkg/controller.py": "def handle(): return 1\n",
            "tests/test_ctrl_flow.py": "import unittest\nclass F(unittest.TestCase):\n def test_ok(self): pass\n",
            "tests/test_unplanned.py": "import unittest\nclass U(unittest.TestCase):\n def test_u(self): pass\n",
        }
        for index in range(focused_suite.MAX_FOCUSED_FILES + 5):
            sources[f"tests/test_fanout_{index:03d}.py"] = "import pkg.controller\ndef test_f(): pass\n"
        project = Project(sources)
        self.addCleanup(project.close)
        # Candidate adds an import to test_unplanned and deletes fanout imports: neither may drive selection.
        project.write(
            {
                "pkg/controller.py": "def handle(): return 2\n",
                "tests/test_unplanned.py": "import pkg.controller\ndef test_u(): pass\n",
                "tests/test_fanout_000.py": "def test_f(): pass\n",
            }
        )
        changes = {
            "pkg/controller.py": "modified",
            "tests/test_unplanned.py": "modified",
            "tests/test_fanout_000.py": "modified",
        }
        roles = role_inventory.from_git(project.root, project.base, verify.is_test_path, changes=changes)
        framework = verify.Framework("unittest", "python -m unittest discover -v", python="python")
        approved = self.approved_contract(
            ["`pytest` runs all"],  # whole-suite command must not expand bounded selection
            validation_plan=[
                f"{sys.executable} -m unittest tests.test_ctrl_flow",
                f"{sys.executable} -m unittest discover -v",
            ],
        )
        draft = self.approved_contract(
            [],
            validation_plan=[f"{sys.executable} -m unittest tests.test_ctrl_flow"],
            status="draft",
        )
        chosen = focused_suite.choose_from_git(
            framework, project.root, project.base, changes, roles, goal_contract=approved
        )
        self.assertEqual("approved_and_named", chosen["selection_scope"])
        self.assertEqual(
            ["tests/test_ctrl_flow.py", "tests/test_fanout_000.py", "tests/test_unplanned.py"],
            chosen["tests"],
        )
        self.assertEqual(focused_suite.MAX_FOCUSED_FILES + 4, len(chosen["omitted_tests"]))

        # A draft contract's commands are untrusted and fall back only to changed/named tests.
        chosen_draft = focused_suite.choose_from_git(
            framework, project.root, project.base, changes, roles, goal_contract=draft
        )
        self.assertEqual("changed_and_named", chosen_draft["selection_scope"])
        self.assertNotIn("tests/test_ctrl_flow.py", chosen_draft["tests"])

    def test_every_tier_runs_the_files_defining_the_approved_plans_named_tests(self):
        # A live self-build named guards in test files no changed product was named after; the narrowest
        # tier left them out and the proof failed each guard as "no test named ...".
        sources = {
            "pkg/leaf.py": "def val(): return 1\n",
            "tests/test_leaf.py": "import unittest\nimport pkg.leaf\ndef test_x(): pass\n",
            "tests/test_guarded.py": "import unittest\nclass G(unittest.TestCase):\n def test_ac2_still_works(self): pass\n",
            "tests/test_other.py": "import unittest\nclass O(unittest.TestCase):\n def test_unrelated(self): pass\n",
        }
        project = Project(sources)
        self.addCleanup(project.close)
        project.write({"pkg/leaf.py": "def val(): return 2\n"})
        changes = {"pkg/leaf.py": "modified"}
        roles = role_inventory.from_git(project.root, project.base, verify.is_test_path, changes=changes)
        framework = verify.Framework("pytest", "python -m pytest -q", python="python")
        methods = ["test: test_ac1_new_value", "guard: test_ac2_still_works"]
        tiers = focused_suite.candidates_from_git(
            framework, project.root, project.base, changes, roles, goal_contract=self.approved_contract(methods)
        )
        self.assertTrue(tiers)
        for tier in tiers:
            with self.subTest(scope=tier["selection_scope"]):
                self.assertIn("tests/test_guarded.py", tier["tests"])
                self.assertNotIn("tests/test_other.py", tier["tests"])
        # A draft plan's names select nothing.
        draft = focused_suite.candidates_from_git(
            framework,
            project.root,
            project.base,
            changes,
            roles,
            goal_contract=self.approved_contract(methods, status="draft"),
        )
        self.assertFalse(any("tests/test_guarded.py" in tier["tests"] for tier in draft))

    def test_a_parametrized_or_subtest_name_selects_the_file_defining_its_function(self):
        # A plan names a test as its runner reports it (#4556); the source spells only its function.
        sources = {
            "pkg/leaf.py": "def val(): return 1\n",
            "tests/test_leaf.py": "import pkg.leaf\ndef test_x(): pass\n",
            "tests/test_guarded.py": "import pytest\n@pytest.mark.parametrize('a', ['two words'])\n"
            "def test_still_works(a): pass\n"
            "def TestStillWorks(): pass\n",
            "tests/test_other.py": "def test_unrelated(): pass\n",
        }
        project = Project(sources)
        self.addCleanup(project.close)
        project.write({"pkg/leaf.py": "def val(): return 2\n"})
        changes = {"pkg/leaf.py": "modified"}
        roles = role_inventory.from_git(project.root, project.base, verify.is_test_path, changes=changes)
        framework = verify.Framework("pytest", "python -m pytest -q", python="python")
        for guard in (
            "guard: test_still_works[1]",
            "guard: test_still_works[two words]",
            "guard: TestStillWorks/valid?",
            "guard: TestStillWorks/price<0",
        ):
            with self.subTest(guard=guard):
                methods = ["test: test_ac1_new_value", guard]
                tiers = focused_suite.candidates_from_git(
                    framework, project.root, project.base, changes, roles, goal_contract=self.approved_contract(methods)
                )
                self.assertTrue(tiers)
                for tier in tiers:
                    with self.subTest(scope=tier["selection_scope"]):
                        self.assertIn("tests/test_guarded.py", tier["tests"])
                        self.assertNotIn("tests/test_other.py", tier["tests"])

    def test_timed_out_approved_tier_steps_down_once_to_changed_and_named_and_caches_timeouts(self):
        project = Project(
            {
                "controller.py": "def run(): return 0\n",
                "tests/__init__.py": "",
                "tests/test_controller.py": (
                    "import unittest\nfrom controller import run\n"
                    "class Ctrl(unittest.TestCase):\n def test_base(self): self.assertEqual(0, run())\n"
                ),
                "tests/test_cli_slow.py": (
                    "import unittest\nclass SlowCli(unittest.TestCase):\n def test_slow(self): pass\n"
                ),
                "tests/test_unrelated.py": (
                    "import unittest\nclass Unrel(unittest.TestCase):\n def test_u(self): pass\n"
                ),
            }
        )
        self.addCleanup(project.close)
        project.write(
            {
                "controller.py": "def run(): return 1\n",
                "tests/test_controller.py": (
                    "import unittest\nfrom controller import run\n"
                    "class Ctrl(unittest.TestCase):\n"
                    " def test_base(self): self.assertEqual(0, run() if False else 0)\n"
                    " def test_fix(self): self.assertEqual(1, run())\n"
                ),
            }
        )
        run_dir = project.root / ".autocode" / "runs" / "proof"
        run_dir.mkdir(parents=True)
        contract = self.approved_contract(
            [],
            validation_plan=[f"{sys.executable} -m unittest tests.test_cli_slow tests.test_controller"],
        )
        state = {
            "workspace": str(project.root),
            "base_commit": project.base,
            "iteration": 1,
            "stages": [],
            "history": [],
            "settings": {"regression": {"test_timeout": 1800}},
            "goal_contract": contract,
        }
        base_runs = []
        real = verify.run_suite

        def run(framework, command, tree, directory, label, **options):
            if label == "suite-on-base" and ("discover" in command or "test_cli_slow" in command):
                base_runs.append(command)
                output = Path(directory) / (label + ".log")
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("(timed out)\n")
                return guarded_command_receipt(
                    {
                        "command": command,
                        "exit_code": None,
                        "timed_out": True,
                        "output": str(output),
                        "output_sha256": util.file_hash(output),
                        "tail": "",
                        "results_expected": True,
                        "results": None,
                    }
                )
            return real(framework, command, tree, directory, label, **options)

        with (
            mock.patch.object(verify, "run_suite", side_effect=run),
            mock.patch.object(verify.diff_coverage, "collect", return_value=None),
        ):
            proof = regression.prove(state, project.root, run_dir)
            self.assertEqual(verify.PASS, proof["verdict"], proof)
            fallback = proof["suite_fallback"]
            self.assertEqual("changed_and_named", fallback["selection_scope"])
            self.assertEqual(["tests/test_controller.py"], fallback["tests"])
            self.assertIn("test_cli_slow", fallback["timed_out_focused_suite"]["command"])
            self.assertIn("also timed out on the original code", fallback["verification_gap"])
            self.assertIn(fallback["reason"], proof["notes"])
            self.assertIn("broader focused tier also timed out", " ".join(proof["review_reasons"]))
            self.assertEqual(2, len(base_runs), base_runs)

            # A repeat proof reuses both settled timeouts (discover AND approved_and_named).
            project.write({"controller.py": "# retry\ndef run(): return 1\n"})
            again = regression.prove(state, project.root, run_dir)
            self.assertEqual(verify.PASS, again["verdict"], again)
            self.assertEqual(2, len(base_runs), base_runs)

    def test_narrowest_tier_runs_first_and_bounds_broader_focus_timeout_proportionally(self):
        project = Project(
            {
                "controller.py": "def run(): return 0\n",
                "tests/__init__.py": "",
                "tests/test_controller.py": (
                    "import unittest\nfrom controller import run\n"
                    "class Ctrl(unittest.TestCase):\n def test_base(self): self.assertEqual(0, run())\n"
                ),
                "tests/test_cli_slow.py": (
                    "import unittest\nclass SlowCli(unittest.TestCase):\n def test_slow(self): pass\n"
                ),
            }
        )
        self.addCleanup(project.close)
        project.write(
            {
                "controller.py": "def run(): return 1\n",
                "tests/test_controller.py": (
                    "import unittest\nfrom controller import run\n"
                    "class Ctrl(unittest.TestCase):\n"
                    " def test_base(self): self.assertEqual(0, run() if False else 0)\n"
                    " def test_fix(self): self.assertEqual(1, run())\n"
                ),
            }
        )
        run_dir = project.root / ".autocode" / "runs" / "proof-proportional"
        run_dir.mkdir(parents=True)
        contract = self.approved_contract(
            [],
            validation_plan=[f"{sys.executable} -m unittest tests.test_cli_slow tests.test_controller"],
        )
        state = {
            "workspace": str(project.root),
            "base_commit": project.base,
            "iteration": 1,
            "stages": [],
            "history": [],
            "settings": {"regression": {"test_timeout": 1800}},
            "goal_contract": contract,
        }
        base_calls: list[tuple[str, int | None]] = []
        real = verify.run_suite

        def run(framework, command, tree, directory, label, **options):
            if label == "suite-on-base":
                base_calls.append((command, options.get("timeout")))
                if "discover" in command or "test_cli_slow" in command:
                    output = Path(directory) / (label + ".log")
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_text("(timed out)\n")
                    return guarded_command_receipt(
                        {
                            "command": command,
                            "exit_code": None,
                            "timed_out": True,
                            "output": str(output),
                            "output_sha256": util.file_hash(output),
                            "tail": "",
                            "results_expected": True,
                            "results": None,
                        }
                    )
            return real(framework, command, tree, directory, label, **options)

        with (
            mock.patch.object(verify, "run_suite", side_effect=run),
            mock.patch.object(verify.diff_coverage, "collect", return_value=None),
        ):
            proof = regression.prove(state, project.root, run_dir)

        self.assertEqual(verify.PASS, proof["verdict"], proof)
        # Order: (1) whole discover @ 1800s -> (2) narrowest test_controller -> (3) broader focus @ 60s (no 4th re-run!)
        self.assertEqual(3, len(base_calls), base_calls)
        self.assertIn("discover", base_calls[0][0])
        self.assertEqual(1800, base_calls[0][1])
        self.assertIn("test_controller", base_calls[1][0])
        self.assertNotIn("test_cli_slow", base_calls[1][0])
        self.assertIn("test_cli_slow", base_calls[2][0])
        self.assertEqual(60, base_calls[2][1])


if __name__ == "__main__":
    unittest.main()
