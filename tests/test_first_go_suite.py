"""A first Go suite on a base that has no Go project (#685)."""

import shutil
import unittest
from pathlib import Path

import autocode_first_suite as first_suite
import autocode_launch_inputs as launch_inputs
import autocode_verify as verify

from tests.test_verify import Project

CS = "namespace Demo { public class Policy {} }\n"
GO_MOD = "module policy\n\ngo 1.21\n"
POLICY = "package policy\nfunc Days() int { return 30 }\n"
TEST_OK = (
    'package policy\nimport "testing"\nfunc TestDays(t *testing.T) {\n'
    "\tif Days() != 30 {\n\t\tt.Fatal(Days())\n\t}\n}\n"
)
TEST_BAD = TEST_OK.replace("!= 30", "!= 99")
NOTE = "no Go project"


def _passed():
    return {
        "exit_code": 0,
        "timed_out": False,
        "results_expected": True,
        "results": {
            "passed": ["policy::TestDays"],
            "failed": [],
            "skipped": [],
            "complete": True,
            "total": 1,
            "collection_errors": [],
            "uncollected": [],
        },
    }


class AbsentGoSuiteTests(unittest.TestCase):
    def test_inventory_is_go_module_workspace_or_source(self):
        self.assertFalse(first_suite.contains_go_project(["reference/Policy.cs", "README.md"]))
        self.assertTrue(first_suite.contains_go_project(["reference/Policy.cs", "go.mod"]))
        self.assertTrue(first_suite.contains_go_project(["nested/go.work"]))
        self.assertTrue(first_suite.contains_go_project(["old.go"]))

    def test_only_the_no_package_report_is_an_absent_suite(self):
        base = {
            "exit_code": 1,
            "timed_out": False,
            "results_expected": True,
            "results": None,
            "tail": 'go: warning: "./..." matched no packages\nno packages to test\n',
        }
        self.assertTrue(first_suite.absent_go_suite(base, _passed(), no_go_project=True))
        self.assertFalse(first_suite.absent_go_suite(base, _passed(), no_go_project=False))
        built = {
            **base,
            "results": {"passed": [], "failed": ["policy::[build failed]"], "skipped": []},
            "tail": "FAIL\tpolicy [build failed]\n",
        }
        self.assertFalse(first_suite.absent_go_suite(built, _passed(), no_go_project=True))
        pattern = {
            **base,
            "results": {"passed": [], "failed": ["./...::[build failed]"], "skipped": []},
            "tail": "pattern ./...: directory prefix . does not contain main module\n",
        }
        self.assertTrue(first_suite.absent_go_suite(pattern, _passed(), no_go_project=True))


@unittest.skipUnless(shutil.which("go"), "Go is required for native suite proof")
class FirstGoSuiteTests(unittest.TestCase):
    def prove(self, seed, files, *, new_behavior=True, parent_module=False, package=None):
        project = Project(seed)
        self.addCleanup(project.close)
        if parent_module:
            # The proof trees sit under the run directory. A go.mod above them is how a
            # candidate's new module makes `go test` on the base say "matched no packages".
            (Path(project.temp.name) / "go.mod").write_text("module parent\n\ngo 1.21\n")
        project.evidence = project.evidence.resolve()
        project.evidence.mkdir()
        state = {"base_commit": project.base}
        launch_inputs.record(state, project.root, project.evidence)
        project.write(files)
        inputs = launch_inputs.supply(state, project.root, project.evidence)
        framework = verify.detect_framework(project.root, package=package)
        self.assertIsNotNone(framework)
        self.assertEqual("go", framework.name)
        command = framework.suite
        base = verify.baseline(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=command,
            timeout=60,
            ignored_inputs=inputs,
        )
        result = verify.verify(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=command,
            base_suite=base,
            new_behavior=new_behavior,
            timeout=60,
            package=package,
            ignored_inputs=inputs,
        )
        return base, result

    def test_a_code_only_base_inside_a_new_module_is_not_a_broken_suite(self):
        base, result = self.prove(
            {"reference/Policy.cs": CS},
            {"go.mod": GO_MOD, "policy.go": POLICY, "policy_test.go": TEST_OK},
            parent_module=True,
        )
        self.assertEqual("broken", base["health"])
        self.assertIn("matched no packages", base["receipt"]["tail"])
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertIn("policy::TestDays", result["fail_to_pass"] + result["not_run_on_base"])
        self.assertTrue(any(NOTE in note for note in result["notes"]), result["notes"])

    def test_first_go_proof_does_not_execute_the_nested_base_tests(self):
        # In a real run the proof directory is inside the candidate checkout.
        # An external test importing the new module otherwise reaches the live
        # candidate through its ancestor go.mod, as reproduced in #4057.
        project = Project({"reference/Policy.cs": CS})
        self.addCleanup(project.close)
        test = (
            'package policy_test\nimport ("testing"; "policy/policy")\n'
            'func TestDays(t *testing.T) { if policy.Days() != 30 { t.Fatal("wrong") } }\n'
        )
        launch = Path(project.temp.name) / "launch"
        launch.mkdir()
        state = {"base_commit": project.base}
        launch_inputs.record(state, project.root, launch)
        project.write({"go.mod": GO_MOD, "policy/policy.go": POLICY, "policy/policy_test.go": test})
        inputs = launch_inputs.supply(state, project.root, launch)
        framework = verify.detect_framework(project.root)
        regression = project.root / ".autocode/runs/first-go/regression"
        base = verify.baseline(
            project.root,
            project.base,
            regression / "baseline-1",
            framework=framework,
            suite_command=framework.suite,
            timeout=60,
            ignored_inputs=inputs,
        )
        result = verify.verify(
            project.root,
            project.base,
            regression / "proof-1",
            framework=framework,
            suite_command=framework.suite,
            base_suite=base,
            new_behavior=True,
            timeout=60,
            ignored_inputs=inputs,
        )
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertEqual(["policy/policy::TestDays"], result["fail_to_pass"])
        self.assertEqual(result["fail_to_pass"], result["not_run_on_base"])
        self.assertNotIn("regression_on_base", result["checks"], "a contaminated base run grants no authority")
        self.assertTrue(any("did not run on base" in note for note in result["notes"]), result["notes"])

    def test_a_code_only_base_outside_a_module_is_not_a_broken_suite(self):
        base, result = self.prove(
            {"reference/Policy.cs": CS}, {"go.mod": GO_MOD, "policy.go": POLICY, "policy_test.go": TEST_OK}
        )
        self.assertEqual("broken", base["health"])
        self.assertIn("does not contain main module", base["receipt"]["tail"])
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertTrue(any(NOTE in note for note in result["notes"]), result["notes"])

    def test_a_first_go_module_in_a_package_is_not_a_broken_suite(self):
        # The package's suite is `cd packages/policy && go test ...`; the allowance reads the command inside the cd.
        base, result = self.prove(
            {"reference/Policy.cs": CS, "packages/policy/README.md": "policy\n"},
            {
                "packages/policy/go.mod": GO_MOD,
                "packages/policy/policy.go": POLICY,
                "packages/policy/policy_test.go": TEST_OK,
            },
            package="packages/policy",
        )
        self.assertTrue(base["receipt"]["command"].startswith("cd packages/policy && go test"), base["receipt"])
        self.assertEqual("broken", base["health"])
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertIn("policy::TestDays", result["fail_to_pass"] + result["not_run_on_base"])
        self.assertTrue(any(NOTE in note for note in result["notes"]), result["notes"])

    def test_a_broken_first_go_module_in_a_package_is_still_rejected(self):
        _, result = self.prove(
            {"reference/Policy.cs": CS, "packages/policy/README.md": "policy\n"},
            {
                "packages/policy/go.mod": GO_MOD,
                "packages/policy/policy.go": POLICY,
                "packages/policy/policy_test.go": TEST_BAD,
            },
            package="packages/policy",
        )
        self.assertEqual(verify.FAIL, result["verdict"], result)

    def test_go_elsewhere_in_the_repository_keeps_the_base_suite_rule_for_a_package(self):
        # The base inventory is still the whole repository's: Go in another package is a Go project.
        _, result = self.prove(
            {
                "reference/Policy.cs": CS,
                "packages/policy/README.md": "policy\n",
                "packages/old/old.go": "package old\n",
            },
            {
                "packages/policy/go.mod": GO_MOD,
                "packages/policy/policy.go": POLICY,
                "packages/policy/policy_test.go": TEST_OK,
            },
            package="packages/policy",
        )
        self.assertEqual(verify.UNVERIFIED, result["verdict"], result)
        self.assertFalse(any(NOTE in note for note in result["notes"]), result["notes"])

    def test_existing_go_source_keeps_the_base_suite_rule(self):
        _, result = self.prove(
            {"reference/Policy.cs": CS, "old.go": "package old\n"},
            {"go.mod": GO_MOD, "policy.go": POLICY, "policy_test.go": TEST_OK},
        )
        self.assertNotEqual(verify.PASS, result["verdict"], result)
        self.assertFalse(any(NOTE in note for note in result["notes"]), result["notes"])

    def test_an_existing_module_with_no_packages_is_still_unverified(self):
        _, result = self.prove({"go.mod": GO_MOD}, {"policy.go": POLICY, "policy_test.go": TEST_OK})
        self.assertNotEqual(verify.PASS, result["verdict"], result)
        self.assertFalse(any(NOTE in note for note in result["notes"]), result)

    def test_a_base_package_that_fails_to_build_is_not_excused(self):
        _, result = self.prove(
            {"go.mod": GO_MOD, "policy.go": "package policy\nfunc Days( {\n"},
            {"policy.go": POLICY, "policy_test.go": TEST_OK},
        )
        self.assertNotEqual(verify.PASS, result["verdict"], result)
        self.assertFalse(any(NOTE in note for note in result["notes"]), result)

    def test_a_broken_candidate_is_still_rejected(self):
        _, result = self.prove(
            {"reference/Policy.cs": CS},
            {"go.mod": GO_MOD, "policy.go": POLICY, "policy_test.go": TEST_BAD},
            parent_module=True,
        )
        self.assertEqual(verify.FAIL, result["verdict"], result)

    def test_a_bugfix_still_requires_a_working_baseline(self):
        _, result = self.prove(
            {"reference/Policy.cs": CS},
            {"go.mod": GO_MOD, "policy.go": POLICY, "policy_test.go": TEST_OK},
            new_behavior=False,
            parent_module=True,
        )
        self.assertNotEqual(verify.PASS, result["verdict"], result)
        self.assertFalse(any(NOTE in note for note in result["notes"]), result["notes"])

    def test_a_link_in_the_base_is_not_treated_as_absent(self):
        project = Project({"reference/Policy.cs": CS})
        self.addCleanup(project.close)
        (project.root / "alias").symlink_to("reference/Policy.cs")
        verify._git(project.root, "add", "-A")
        verify._git(project.root, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "link")
        project.base = verify._git(project.root, "rev-parse", "HEAD").strip()
        project.write({"go.mod": GO_MOD, "policy.go": POLICY, "policy_test.go": TEST_OK})
        result = project.verify(new_behavior=True)
        self.assertNotEqual(verify.PASS, result["verdict"], result)
        self.assertFalse(any(NOTE in note for note in result["notes"]), result["notes"])

    def test_executable_base_files_and_tracked_vendor_allow_first_go_while_vacuous_tests_fail(self):
        project = Project(
            {"reference/Policy.cs": CS, "static/vendor/app.css": "body {}\n", "release.sh": "#!/bin/sh\n"}
        )
        self.addCleanup(project.close)
        (project.root / "release.sh").chmod(0o755)
        verify._git(project.root, "add", "-A")
        verify._git(project.root, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "exec")
        project.base = verify._git(project.root, "rev-parse", "HEAD").strip()
        project.evidence = project.evidence.resolve()
        project.evidence.mkdir()
        state = {"base_commit": project.base}
        launch_inputs.record(state, project.root, project.evidence)
        project.write({"go.mod": GO_MOD, "policy.go": POLICY, "policy_test.go": TEST_OK})
        inputs = launch_inputs.supply(state, project.root, project.evidence)
        framework = verify.detect_framework(project.root)
        base = verify.baseline(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=framework.suite,
            timeout=60,
            ignored_inputs=inputs,
        )
        passed = verify.verify(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=framework.suite,
            base_suite=base,
            new_behavior=True,
            timeout=60,
            ignored_inputs=inputs,
        )
        self.assertEqual(verify.PASS, passed["verdict"], passed)

        vacuous = (
            'package policy\nimport "testing"\nfunc TestNothing(t *testing.T) { if 1+1 != 2 { t.Fatal("math") } }\n'
        )
        project.write({"policy_test.go": vacuous})
        failed = verify.verify(
            project.root,
            project.base,
            project.evidence / "vacuous",
            framework=framework,
            suite_command=framework.suite,
            base_suite=base,
            new_behavior=True,
            timeout=60,
            ignored_inputs=inputs,
        )
        self.assertEqual(verify.FAIL, failed["verdict"], failed)
        self.assertFalse(failed.get("fail_to_pass"))


if __name__ == "__main__":
    unittest.main()
