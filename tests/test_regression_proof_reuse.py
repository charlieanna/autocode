"""A saved PASS regression proof is reused when its runtime binding is complete (issue #4381).

The regression proof re-ran in full whenever a Tester attempt was retried on an unchanged
candidate, because its reuse gate read only the isolated-virtualenv answer of
``autocode_verify.execution_identity``. A project run on the global python3 (as the fake
scenarios run) therefore never reused, although the base-suite cache already treats that
runtime's binding as complete. These tests drive the public ``regression.prove`` entry point
on the plan's greeter fixture: the unchanged second proof is reused and recorded, and every
input that can change the result still runs a fresh proof.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_regression as regression
import autocode_util as util
import autocode_verify as verify

GREETER = "def greet(name):\n    return name\n"
PUNCT = 'def punct():\n    return ""\n'
GREET_TEST = (
    "import os\nimport unittest\n\nfrom greeter import greet\nfrom punct import punct\n\n"
    'NOTE = os.environ.get("GREET_NOTE", "")\n\n\n'
    "class GreetTests(unittest.TestCase):\n"
    "    def test_greeting_is_punctuated(self):\n"
    '        self.assertEqual("hi, ada!", greet("ada") + punct(), NOTE)\n'
)
MORE_TEST = '\n    def test_greeting_starts_with_hi(self):\n        self.assertTrue(greet("ada").startswith("hi"))\n'
FIXED_GREETER = 'def greet(name):\n    return "hi, " + name\n'
FIXED_PUNCT = 'def punct():\n    return "!"\n'
CANDIDATE = {"greeter.py": FIXED_GREETER, "punct.py": FIXED_PUNCT}
SEED = {
    "greeter.py": GREETER,
    "punct.py": PUNCT,
    ".gitignore": "node_modules/\n",
    "tests/__init__.py": "",
    "tests/test_greet.py": GREET_TEST,
}
NODE_SEED = {
    "greet.js": "module.exports = function greet(name) {\n  return name;\n};\n",
    "tests/greet.test.cjs": (
        "'use strict';\n\nconst test = require('node:test');\nconst assert = require('node:assert/strict');\n"
        "const greet = require('../greet.js');\n\n"
        "test('test_greeting_is_punctuated', () => {\n  assert.equal(greet('ada'), 'hi, ada!');\n});\n"
    ),
    ".gitignore": "node_modules/\n",
}
NODE_CANDIDATE = {"greet.js": "module.exports = function greet(name) {\n  return 'hi, ' + name + '!';\n};\n"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def global_python():
    """The system python3 outside any virtualenv: the interpreter the fake scenarios use."""
    for candidate in (shutil.which("python3"), sys._base_executable):
        if candidate and not (Path(candidate).parent.parent / "pyvenv.cfg").is_file():
            return candidate
    raise AssertionError("this host has no python3 outside a virtualenv")


def contract(revision=1, criterion="greets ada with punctuation", *, kind="bugfix", test="test_greeting_is_punctuated"):
    rows = [{"id": "C1", "criterion": criterion, "verification_method": f"test: {test}"}]
    sealed = {"task_id": "task-1", "revision": revision, "body": {"task_kind": kind, "acceptance_criteria": rows}}
    return {**sealed, "hash": util.digest(sealed), "approval_status": "approved"}


class Project:
    """A committed greeter seed; tests overlay candidate files on the working tree."""

    def __init__(self, files=SEED):
        self.temp = tempfile.TemporaryDirectory(prefix="proof-reuse-")
        self.root = Path(self.temp.name).resolve() / "project"
        self.root.mkdir()
        self.write(files)
        git(self.root, "init", "-q")
        git(self.root, "config", "maintenance.auto", "false")
        git(self.root, "config", "gc.auto", "0")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "seed")
        self.base = git(self.root, "rev-parse", "HEAD")

    def write(self, files):
        for name, data in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)

    def close(self):
        self.temp.cleanup()


class ProofFixture(unittest.TestCase):
    def setUp(self):
        self.environment = mock.patch.dict(os.environ)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        os.environ.pop("PYTHONPATH", None)
        os.environ["GREET_NOTE"] = "first"

    def make(self, *, files=SEED, overlay=CANDIDATE, python=None, settings=None):
        self.project = Project(files)
        self.addCleanup(self.project.close)
        self.project.write(overlay or {})
        self.run_dir = Path(self.project.temp.name) / "run"
        self.state = {
            "workspace": str(self.project.root),
            "base_commit": self.project.base,
            "iteration": 1,
            "stages": [],
            "history": [],
            "next_stage": "tester",
            "settings": {"regression": {"python": python or global_python(), "test_timeout": 60, **(settings or {})}},
            "goal_contract": contract(),
        }

    def prove(self):
        with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
            return regression.prove(self.state, self.project.root, self.run_dir)

    def proof_dirs(self):
        root = Path(self.run_dir) / "regression"
        return sorted(str(path.relative_to(root)) for path in root.rglob("proof-*") if path.is_dir())

    def reuse_rows(self):
        return [row for row in self.state.get("efficiency_observations") or [] if row.get("kind") == "reuse"]

    def prime(self):
        first = self.prove()
        self.assertEqual(verify.PASS, first["verdict"], (first.get("failures") or []) + (first.get("unverified") or []))
        self.assertEqual(1, len(self.state["regression_proofs"]), self.state["regression_proofs"])
        self.assertEqual(1, len(self.proof_dirs()), self.proof_dirs())
        second = self.prove()
        self.assertEqual(
            verify.PASS, second["verdict"], (second.get("failures") or []) + (second.get("unverified") or [])
        )
        self.assertEqual(1, len(self.state["regression_proofs"]), self.state["regression_proofs"])
        self.assertEqual(1, len(self.proof_dirs()), self.proof_dirs())
        return first, second

    def assert_ran_again(self):
        self.assertEqual(2, len(self.state["regression_proofs"]), self.state["regression_proofs"])
        self.assertEqual(2, len(self.proof_dirs()), self.proof_dirs())


class ReuseTests(ProofFixture):
    def test_ac1_second_proof_on_unchanged_global_interpreter_candidate_is_reused(self):
        self.make()
        first, second = self.prime()
        rows = self.state.get("efficiency_observations") or []
        self.assertEqual(1, len(rows), rows)
        row = rows[0]
        self.assertEqual("reuse", row.get("kind"), row)
        self.assertEqual("functional_proof", row.get("category"), row)
        provenance = row.get("provenance") or {}
        self.assertEqual("tester", provenance.get("stage"), provenance)
        said = json.dumps(provenance, sort_keys=True)
        self.assertIn("regression", said)
        self.assertTrue(first["path"] in said or first["receipt_sha256"] in said, provenance)

    def test_ac2_planted_product_defect_after_a_reused_pass_runs_and_fails(self):
        self.make()
        self.prime()
        self.project.write({"punct.py": PUNCT})
        proof = self.prove()
        self.assert_ran_again()
        self.assertEqual(verify.FAIL, proof["verdict"], (proof.get("failures") or []) + (proof.get("unverified") or []))
        self.assertTrue(proof["failures"] or proof.get("unverified"), proof)

    def test_ac3_changed_test_file_after_a_reused_pass_runs_again(self):
        self.make()
        self.prime()
        self.project.write({"tests/test_greet.py": GREET_TEST + MORE_TEST})
        proof = self.prove()
        self.assert_ran_again()
        self.assertEqual(verify.PASS, proof["verdict"], (proof.get("failures") or []) + (proof.get("unverified") or []))

    def test_ac4_changed_test_command_after_a_reused_pass_runs_again(self):
        self.make()
        self.prime()
        self.state["settings"]["regression"]["test_command"] = (
            f"{self.state['settings']['regression']['python']} -m unittest discover -s tests -t ."
        )
        proof = self.prove()
        self.assert_ran_again()
        self.assertEqual(verify.PASS, proof["verdict"], (proof.get("failures") or []) + (proof.get("unverified") or []))

    def test_ac5_changed_environment_variable_after_a_reused_pass_runs_again(self):
        self.make()
        self.prime()
        os.environ["GREET_NOTE"] = "second"
        proof = self.prove()
        self.assert_ran_again()
        self.assertEqual(verify.PASS, proof["verdict"], (proof.get("failures") or []) + (proof.get("unverified") or []))

    def test_ac6_changed_dependency_directory_file_after_a_reused_pass_runs_again(self):
        self.make()
        self.prime()
        dependency = self.project.root / "node_modules" / "dep"
        dependency.mkdir(parents=True)
        (dependency / "package.json").write_text('{"name": "dep"}')
        proof = self.prove()
        self.assert_ran_again()
        self.assertEqual(verify.PASS, proof["verdict"], (proof.get("failures") or []) + (proof.get("unverified") or []))

    def test_ac7_changed_contract_or_timeout_after_a_reused_pass_runs_again(self):
        for change in (
            lambda: self.state.__setitem__("goal_contract", contract(revision=2, criterion="greets ada with punct")),
            lambda: self.state["settings"]["regression"].__setitem__("test_timeout", 120),
            lambda: self.state["settings"]["regression"].__setitem__("test_report", "junit:test-results.xml"),
        ):
            with self.subTest(change=change):
                self.make()
                self.prime()
                change()
                self.prove()
                self.assert_ran_again()
                self.project.close()
                self.project = None


SHOUT_TEST = (
    "import unittest\n\nfrom greeter import shout\n\n\n"
    "class ShoutTests(unittest.TestCase):\n"
    "    def test_shout_uppercases_the_greeting(self):\n"
    '        self.assertEqual("HI, ADA", shout("ada"))\n'
)
SHOUT = FIXED_GREETER + "\n\ndef shout(name):\n    return greet(name).upper()\n"
FEATURE_SEED = {**SEED, **CANDIDATE}
FEATURE = {"greeter.py": SHOUT, "tests/test_shout.py": SHOUT_TEST}


class FeatureTestThatCannotLoadOnBase(ProofFixture):
    """A new test that imports what the change adds cannot load on the original code (#4381).

    The proof accepts it (the 2026-11-24 rule: those tests are recorded in ``not_run_on_base``), but
    the reuse gate judged the base run again and refused it for its unloaded entry, so every repeat
    of such a feature's proof ran in full: one of the measured repeats was
    feature-timesheet-by-project. The gate now reads the proof's recorded answer.
    """

    def make_feature(self):
        self.make(files=FEATURE_SEED, overlay=FEATURE)
        self.state["goal_contract"] = contract(
            criterion="shouts the greeting", kind="feature", test="test_shout_uppercases_the_greeting"
        )

    def test_the_unchanged_repeat_is_reused(self):
        self.make_feature()
        first, _ = self.prime()
        self.assertTrue(first.get("not_run_on_base"), first)
        self.assertEqual(1, len(self.reuse_rows()), self.state.get("efficiency_observations"))

    def test_a_planted_defect_after_the_reused_pass_still_fails(self):
        self.make_feature()
        self.prime()
        self.project.write({"greeter.py": SHOUT.replace(".upper()", ".lower()")})
        proof = self.prove()
        self.assert_ran_again()
        self.assertEqual(verify.FAIL, proof["verdict"], (proof.get("failures") or []) + (proof.get("unverified") or []))

    def test_an_incomplete_base_result_without_the_recorded_answer_is_not_reused(self):
        self.make_feature()
        self.prime()
        saved = self.state["regression_proof"]
        result = util.read(saved["path"])
        result["not_run_on_base"] = []
        Path(saved["path"]).write_text(json.dumps(result))
        saved["receipt_sha256"] = util.file_hash(saved["path"])
        self.prove()
        self.assert_ran_again()


class FreshExecutionGuards(ProofFixture):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_ac8_direct_node_test_command_still_runs_fresh_every_time(self):
        self.make(
            files=NODE_SEED,
            overlay=NODE_CANDIDATE,
            settings={"test_command": "node --test tests/greet.test.cjs"},
        )
        first = self.prove()
        self.assertEqual(verify.PASS, first["verdict"], (first.get("failures") or []) + (first.get("unverified") or []))
        self.assertEqual(1, len(self.state["regression_proofs"]), self.state["regression_proofs"])
        self.assertEqual(1, len(self.proof_dirs()), self.proof_dirs())
        second = self.prove()
        self.assertEqual(
            verify.PASS, second["verdict"], (second.get("failures") or []) + (second.get("unverified") or [])
        )
        self.assertEqual(2, len(self.state["regression_proofs"]), self.state["regression_proofs"])
        self.assertEqual(2, len(self.proof_dirs()), self.proof_dirs())
        self.assertEqual([], self.reuse_rows())

    def test_ac9_relative_pythonpath_and_unbound_editable_proof_still_runs_fresh(self):
        with self.subTest(binding="relative PYTHONPATH"):
            os.environ["PYTHONPATH"] = "../outside-src"
            self.make()
            first = self.prove()
            self.assertEqual(
                verify.PASS, first["verdict"], (first.get("failures") or []) + (first.get("unverified") or [])
            )
            second = self.prove()
            self.assertEqual(
                verify.PASS, second["verdict"], (second.get("failures") or []) + (second.get("unverified") or [])
            )
            self.assertEqual(2, len(self.state["regression_proofs"]), self.state["regression_proofs"])
            self.assertEqual(2, len(self.proof_dirs()), self.proof_dirs())
            self.assertEqual([], self.reuse_rows())
            os.environ.pop("PYTHONPATH", None)
            self.project.close()
            self.project = None
        with self.subTest(binding="unbound editable install"):
            self.make(
                files={**SEED, ".gitignore": "node_modules/\n.venv\n"},
                overlay={},
            )
            site = f".venv/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
            self.project.write(
                {
                    ".venv/pyvenv.cfg": "include-system-site-packages = false\n",
                    ".venv/bin/.keep": "",
                    f"{site}/demo-1.dist-info/direct_url.json": json.dumps(
                        {"dir_info": {"editable": True}, "url": (self.project.root.parent / "outside").as_uri()}
                    ),
                }
            )
            python = self.project.root / ".venv" / "bin" / "python"
            python.symlink_to(sys._base_executable)
            self.project.write(CANDIDATE)
            self.state["settings"]["regression"]["python"] = str(python)
            first = self.prove()
            self.assertEqual(
                verify.PASS, first["verdict"], (first.get("failures") or []) + (first.get("unverified") or [])
            )
            second = self.prove()
            self.assertEqual(
                verify.PASS, second["verdict"], (second.get("failures") or []) + (second.get("unverified") or [])
            )
            self.assertEqual(2, len(self.state["regression_proofs"]), self.state["regression_proofs"])
            self.assertEqual(2, len(self.proof_dirs()), self.proof_dirs())
            self.assertEqual([], self.reuse_rows())


class RetainedStrictnessGuards(ProofFixture):
    def test_ac14_fail_proof_is_never_reused_and_is_proved_twice_before_rework(self):
        self.make(overlay={"greeter.py": FIXED_GREETER, "punct.py": PUNCT})
        for call in range(1, 4):
            regression.before_review(self.state, "review_completion", self.project.root, self.run_dir)
            self.assertEqual(
                min(call, 2), len(self.state["regression_proofs"]), (call, self.state["regression_proofs"])
            )
            self.assertEqual(min(call, 2), len(self.proof_dirs()), (call, self.proof_dirs()))
        self.assertEqual(["FAIL", "FAIL"], [row["verdict"] for row in self.state["regression_proofs"]])
        self.assertEqual([], self.reuse_rows())

    def test_ac15_tampered_or_incomplete_saved_proof_is_not_reused(self):
        for tamper in ("receipt hash no longer matches", "one check result made incomplete"):
            with self.subTest(tamper=tamper):
                self.make()
                first = self.prove()
                self.assertEqual(
                    verify.PASS, first["verdict"], (first.get("failures") or []) + (first.get("unverified") or [])
                )
                self.assertEqual(1, len(self.state["regression_proofs"]), self.state["regression_proofs"])
                self.assertEqual(1, len(self.proof_dirs()), self.proof_dirs())
                artifact = Path(first["path"])
                if tamper == "receipt hash no longer matches":
                    artifact.write_text(artifact.read_text() + " ")
                else:
                    saved = json.loads(artifact.read_text())
                    saved["checks"]["suite_on_candidate"]["results"]["complete"] = False
                    artifact.write_text(json.dumps(saved))
                    self.state["regression_proof"]["receipt_sha256"] = util.file_hash(artifact)
                second = self.prove()
                self.assertEqual(2, len(self.state["regression_proofs"]), self.state["regression_proofs"])
                self.assertEqual(2, len(self.proof_dirs()), self.proof_dirs())
                self.assertEqual([], self.reuse_rows())
                self.assertIsNotNone(second.get("path"))
                self.project.close()
                self.project = None


class SharedRuleTests(ProofFixture):
    """The one runtime-binding rule both caches read, and the admission it feeds (#4381)."""

    def test_the_one_function_computes_the_base_suites_binding_and_the_junit_exception(self):
        import types

        self.make(overlay={})
        command = f"{self.state['settings']['regression']['python']} -m unittest discover -s tests -t ."
        self.assertEqual(
            verify.baseline_identity(self.project.root, command=command),
            verify.runtime_binding(self.project.root, command=command),
        )
        binding = verify.runtime_binding(
            self.project.root, command=command, framework=types.SimpleNamespace(name="junit")
        )
        # The JUnit fresh exception lives inside the one function, not at any call site.
        self.assertFalse(binding["reuse_supported"])
        self.assertEqual("fresh_junit_runtime_execution", binding["cache_policy"])

    def test_a_global_interpreter_binding_is_reusable(self):
        import shlex

        self.make(overlay={})
        command = shlex.join([global_python(), "-m", "unittest", "discover", "-s", "tests", "-t", "."])
        binding = verify.runtime_binding(self.project.root, command=command)
        self.assertTrue(binding["cache_binding_complete"], binding)
        self.assertTrue(binding["reuse_supported"], binding)
        self.assertEqual("baseline_runtime_identity", binding["cache_policy"])

    def test_admission_reads_the_identity_or_the_runtime_binding_of_a_real_shape(self):
        import shlex

        import autocode_changed_code_continuation as continuation

        self.make(overlay={})
        command = shlex.join([global_python(), "-m", "unittest", "discover", "-s", "tests", "-t", "."])
        identity = verify.execution_identity(self.project.root, command=command)
        binding = verify.runtime_binding(self.project.root, command=command, identity=identity)
        self.assertTrue(continuation.runtime_reusable({"identity": identity, "runtime_binding": binding}))
        self.assertTrue(continuation.runtime_reusable({"identity": {**identity, "reuse_supported": True}}))
        self.assertFalse(continuation.runtime_reusable({"identity": identity}))
        # A record whose identity both declares its own binding complete and marks the runtime
        # fresh-execution-only contradicts every identity execution_identity returns: #3951's
        # refusal is kept for it.
        contradictory = {**identity, "cache_binding_complete": True}
        self.assertFalse(continuation.runtime_reusable({"identity": contradictory, "runtime_binding": binding}))


if __name__ == "__main__":
    unittest.main()
