"""The approved plan's environment reaches the suite AutoCode detected (#4327)."""

import shutil
import unittest

import autocode_command_environment as command_environment
import autocode_package_scope as package_scope
import autocode_plan_environment as plan_environment
import autocode_regression as regression
from autocode_test_framework import Framework

from tests.test_verify import Project


def _contract(*methods):
    return {
        "approval_status": "approved",
        "body": {
            "task_kind": "build",
            "acceptance_criteria": [
                {"id": f"AC{index}", "criterion": "c", "verification_method": method}
                for index, method in enumerate(methods, 1)
            ],
            "milestones": [{"id": "M1"}],
        },
    }


class DeclaredEnvironmentTests(unittest.TestCase):
    go = Framework("go", "go test ./...")

    def test_every_plan_command_for_the_runner_sets_it(self):
        contract = _contract(
            "run `env GOARCH=amd64 GONOPROXY=none go test ./emulator -run '^TestC07'`",
            "run `env GOARCH=amd64 GOFLAGS=-mod=readonly go test ./...`",
            # Another program's command says nothing about the Go runner's environment.
            "run `ginkgo ./...` and `grep -n Registrar emulator/domain.go`",
        )
        environment, why = plan_environment.declared(contract, self.go)
        self.assertEqual({"GOARCH": "amd64"}, environment)
        self.assertIn("GOARCH=amd64", why)
        found = plan_environment.for_run({"goal_contract": contract}, self.go)
        self.assertEqual("env GOARCH=amd64 go test ./...", found.suite)
        self.assertEqual("env GOARCH=amd64 go test ./emulator", found.targeted(["emulator/domain_test.go"]))
        self.assertIn("GOARCH=amd64", found.to_dict()["note"])
        self.assertEqual("go test ./...", self.go.suite, "the detected framework itself is left as it was")

    def test_no_environment_is_guessed(self):
        cases = {
            "commands disagree": _contract("`env GOARCH=amd64 go test ./a`", "`env GOARCH=arm64 go test ./b`"),
            "one sets nothing": _contract("`env GOARCH=amd64 go test ./a`", "`go test ./b`"),
            "env option": _contract("`env -u GOARCH go test ./a`"),
            "not approved": {**_contract("`env GOARCH=amd64 go test ./a`"), "approval_status": "draft"},
            "none": _contract("`go test ./...`"),
        }
        for name, contract in cases.items():
            with self.subTest(name):
                found = plan_environment.for_run({"goal_contract": contract}, self.go)
                self.assertEqual("go test ./...", found.suite)
                self.assertEqual("go test ./a", found.targeted(["a/x_test.go"]))
        disagree = plan_environment.for_run({"goal_contract": cases["commands disagree"]}, self.go)
        self.assertIn("do not all set GOARCH", disagree.note)

    def test_a_typed_suite_keeps_its_own_environment(self):
        contract = _contract("`env GOARCH=amd64 go test ./...`")
        self.assertIs(self.go, plan_environment.for_run({"goal_contract": contract}, self.go, typed="go test ./..."))

    def test_a_package_suite_enters_its_directory_before_the_environment(self):
        found = package_scope.PackageFramework(Framework("go", "go test ./..."), "backend")
        applied = plan_environment.apply(found, {"GOARCH": "amd64"})
        self.assertEqual("cd backend && env GOARCH=amd64 go test ./...", applied.suite)
        self.assertEqual("cd backend && env GOARCH=amd64 go test ./api", applied.targeted(["backend/api/x_test.go"]))

    def test_a_command_that_already_sets_it_is_left_alone(self):
        environment = {"GOARCH": "amd64"}
        self.assertEqual(
            "env GOARCH=amd64 go test ./a", command_environment.prefixed("env GOARCH=amd64 go test ./a", environment)
        )
        self.assertEqual(
            "env GOARCH=amd64 GOOS=linux go test ./a",
            command_environment.prefixed("GOOS=linux go test ./a", environment),
        )


@unittest.skipUnless(shutil.which("go"), "requires real Go compiler")
class PlanEnvironmentProofTests(unittest.TestCase):
    def test_the_proof_builds_the_tests_with_the_environment_the_plan_declares(self):
        # The project's tests build only with a tag the plan's every Go command sets, as a test that patches
        # machine code builds only with GOARCH=amd64. The detected `go test ./...` without it failed to build.
        project = Project(
            {
                "go.mod": "module policy\n\ngo 1.21\n",
                "policy.go": "package policy\nfunc RetentionDays() int { return 0 }\n",
                "fixture_test.go": "//go:build fixture\n\npackage policy\nconst fixtureMode = true\n",
                "existing_test.go": 'package policy\nimport "testing"\nfunc TestRetentionIsNotNegative'
                '(t *testing.T) { if !fixtureMode || RetentionDays() < 0 { t.Fatal("negative") } }\n',
            }
        )
        self.addCleanup(project.close)
        project.write(
            {
                "policy.go": "package policy\nfunc RetentionDays() int { return 30 }\n",
                "policy_test.go": 'package policy\nimport "testing"\nfunc TestAc3DefaultsTo30'
                '(t *testing.T) { if !fixtureMode || RetentionDays() != 30 { t.Fatal("wrong retention") } }\n',
            }
        )
        contract = _contract(
            "test: test_ac3_defaults_to_30 — native Go behavior; run `env GOFLAGS=-tags=fixture go test ./...`"
        )
        state = {"base_commit": project.base, "settings": {}, "iteration": 1, "stages": [], "history": []}
        state["goal_contract"] = contract
        run = project.root / ".autocode/runs/proof-fixture"
        run.mkdir(parents=True)
        proof = regression.prove(state, project.root, run)
        self.assertEqual("PASS", proof["verdict"], proof)
        self.assertEqual({"AC1": ["policy::TestAc3DefaultsTo30"]}, proof["case_tests"])
        self.assertIn("policy::TestRetentionIsNotNegative", proof["pass_to_pass"])
        self.assertTrue(str(proof["commands"]["suite"]).startswith("env GOFLAGS=-tags=fixture go test"), proof)


if __name__ == "__main__":
    unittest.main()
