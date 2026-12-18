"""Proof receipts must not borrow source from the live candidate (#4152, phase 1)."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_acceptance_reference as acceptance_reference
import autocode_changed_code_proof as changed_code_proof
import autocode_check_outcome as check_outcome
import autocode_command_guards as command_guards
import autocode_companion_suites as companion_suites
import autocode_first_suite as first_suite
import autocode_follow_up_proof as follow_up_proof
import autocode_linked_inputs as linked_inputs
import autocode_proof_stability as proof_stability
import autocode_scratch_suites as scratch_suites
import autocode_source_binding as source_binding
import autocode_source_probe as source_probe
import autocode_suite_flakes as suite_flakes
import autocode_test_framework as test_framework
import autocode_verify as verify
import autocode_verify_judgment as judgment
from autocode_verification_schedule import intact, proof_intact


class SourceBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="source-binding-4152-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.tree = self.base / "tree"
        self.workspace = self.base / "live"
        self.tree.mkdir()
        self.workspace.mkdir()

    def write(self, root, files):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def probe(self, framework, command, *, env=None, timeout=90):
        request = self.base / "request.json"
        capture = self.base / "capture.json"
        request.write_text(
            json.dumps(
                {
                    "framework": framework,
                    "command": command,
                    "tree": str(self.tree),
                    "root": str(self.tree),
                    "workspace": str(self.workspace),
                    "capture": str(capture),
                }
            )
        )
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(
            [str(Path(verify.__file__).parent), *filter(None, [environment.get("PYTHONPATH", "")])]
        )
        environment.update(env or {})
        completed = subprocess.run(
            [sys.executable, str(Path(verify.__file__).with_name("autocode_source_probe.py")), str(request)],
            cwd=self.tree,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = json.loads(capture.read_text())
        return source_binding.assess(result, self.tree, self.workspace)

    def test_paths_inside_the_owning_copy_are_established(self):
        result = {
            "observations": [
                {"kind": "python_test", "path": str(self.tree / "tests/test_app.py"), "role": "test"},
                {"kind": "python_module", "path": str(self.tree / "app.py"), "role": "source"},
                {"kind": "pytest_rootdir", "path": str(self.tree), "role": "root"},
                {"kind": "python_module", "path": str(self.base / "site/pkg.py"), "role": "dependency"},
            ],
            "errors": [],
        }
        self.assertEqual("established", source_binding.assess(result, self.tree, self.workspace)["status"])

    def test_live_workspace_and_other_external_sources_are_unverified(self):
        for path in (self.workspace / "app.py", self.base / "other/app.py"):
            with self.subTest(path=path):
                result = {"observations": [{"kind": "python_module", "path": str(path), "role": "source"}]}
                assessment = source_binding.assess(result, self.tree, self.workspace)
                self.assertEqual("unverified", assessment["status"])
                self.assertTrue("outside" in assessment["reason"] or "live workspace" in assessment["reason"])

    def test_missing_malformed_or_unresolved_observations_fail_closed(self):
        for result in (
            {"observations": []},
            {"observations": [{"kind": "python_test", "path": None, "role": "test"}]},
            {"observations": ["not a row"]},
            {"observations": [{"kind": "python_module", "path": str(self.tree / "app.py")}], "errors": ["failed"]},
            {"observations": [{"kind": [], "path": str(self.tree / "app.py"), "role": "source"}]},
            {"observations": [{"kind": "python_module", "path": str(self.tree / "app.py"), "role": []}]},
        ):
            with self.subTest(result=result):
                self.assertEqual("unverified", source_binding.assess(result, self.tree, self.workspace)["status"])

    def test_expected_absent_modules_are_neutral_but_required_origins_are_not(self):
        for kind in ("python_module", "node_import", "node_self"):
            with self.subTest(kind=kind):
                result = {"observations": [{"kind": kind, "path": None, "role": "source"}], "errors": []}
                self.assertEqual("established", source_binding.assess(result, self.tree, self.workspace)["status"])

    def test_present_malformed_bindings_fail_closed(self):
        for binding in (None, "established", [], {}, {"status": "established"}):
            with self.subTest(binding=binding):
                receipt = {"source_binding": binding}
                self.assertFalse(source_binding.established(receipt))
                self.assertTrue(source_binding.reasons({"candidate": receipt}))

    def test_required_binding_cannot_be_deleted_from_a_new_receipt(self):
        receipt = {"source_binding_required": True}
        self.assertFalse(source_binding.established(receipt))
        self.assertIn("binding is missing", source_binding.reasons({"candidate": receipt})[0])

    def test_attachment_rejects_malformed_trees_and_does_not_reuse_an_owner(self):
        def receipt(name):
            return {
                "execution_root": str(self.tree),
                "command": "python -m unittest -v",
                "output": str(self.tree / name),
                "output_sha256": name,
            }

        with self.assertRaises(ValueError):
            source_binding.attach(receipt("one.log"), {"tree": [], "status": "established"})
        binding = {"tree": str(self.tree), "status": "established"}
        first, second = receipt("one.log"), receipt("two.log")
        source_binding.attach(first, binding)
        source_binding.attach(second, binding)
        self.assertNotIn("owner", binding)
        self.assertEqual("one.log", first["source_binding"]["owner"]["output_sha256"])
        self.assertEqual("two.log", second["source_binding"]["owner"]["output_sha256"])
        self.assertNotEqual(first["source_binding"]["owner"], second["source_binding"]["owner"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_self_package_and_literal_absolute_import_are_observed(self):
        self.write(
            self.tree,
            {
                "package.json": json.dumps({"name": "@fixture/app", "exports": "./index.js"}),
                "index.js": "module.exports = 1;\n",
                "app.test.js": "const test = require('node:test');\nconst app = require('@fixture/app');\n",
            },
        )
        clean = self.probe("node", "node --test app.test.js")
        self.assertEqual("established", clean["status"], clean)
        self.assertTrue(any(row["kind"] == "node_self" for row in clean["observations"]))
        self.write(
            self.tree,
            {"app.test.js": f"require({json.dumps(str(self.workspace / 'index.js'))});\n"},
        )
        leaked = self.probe("node", "node --test app.test.js")
        self.assertEqual("unverified", leaked["status"])
        self.assertIn("live workspace", leaked["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_default_discovery_observes_nested_test_files(self):
        self.write(
            self.tree,
            {
                "nested/test/helper.js": f"require({json.dumps(str(self.workspace / 'index.js'))});\n",
            },
        )
        result = self.probe("node", "node --test")
        self.assertEqual("unverified", result["status"], result)
        self.assertTrue(any(row["kind"] == "node_test" for row in result["observations"]))
        self.assertIn("live workspace", result["reason"])

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_go_module_and_package_directories_must_belong_to_the_copy(self):
        self.write(
            self.tree,
            {
                "go.mod": "module example.test/fixture\n\ngo 1.25\n",
                "app.go": "package fixture\n",
                "app_test.go": "package fixture\n",
            },
        )
        clean = self.probe("go", "go test ./...")
        self.assertEqual("established", clean["status"], clean)
        self.assertEqual({"go_root", "go_module", "go_package"}, {row["kind"] for row in clean["observations"]})
        (self.tree / "go.mod").unlink()
        first = self.probe("go", "go test ./...")
        self.assertEqual("established", first["status"], first)
        self.write(self.workspace, {"go.mod": "module example.test/live\n\ngo 1.25\n", "app.go": "package live\n"})
        self.write(self.tree, {"app_test.go": f"package fixture\n\nconst live = {str(self.workspace)!r}\n"})
        leaked = self.probe("go", "go test ./...")
        self.assertEqual("unverified", leaked["status"], leaked)

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_safe_configured_go_flags_are_observed(self):
        self.write(
            self.tree,
            {
                "go.mod": "module example.test/fixture\n\ngo 1.25\n",
                "app.go": "package fixture\n",
                "app_test.go": "package fixture\n",
            },
        )
        safe = self.probe("go", "go test ./...", env={"GOFLAGS": "-buildvcs=false -p=4"})
        self.assertEqual("established", safe["status"], safe)
        unsafe = self.probe("go", "go test ./...", env={"GOFLAGS": "-overlay=/tmp/overlay"})
        self.assertEqual(source_binding.UNOBSERVED, unsafe["status"], unsafe)
        self.assertIn("GOFLAGS", unsafe["reason"])

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_a_large_go_module_is_observed_whole_and_a_late_escape_is_still_seen(self):
        # A Go service of 1,400 files and 19 MB failed every proof on the probe's size bound (#4560).
        files = {"go.mod": "module example.test/fixture\n\ngo 1.21\n"}
        for package in range(12):
            for index in range(100):
                files[f"p{package:02d}/f{index:03d}.go"] = f"package p{package:02d}\n\nconst C{index} = {index}\n"
        files["p11/zz_generated.go"] = "package p11\n\nconst Big = `" + "x" * (3 * 1024 * 1024) + "`\n"
        files["p11/app_test.go"] = "package p11\n"
        self.write(self.tree, files)
        large = self.probe("go", "go test ./...")
        self.assertEqual("established", large["status"], large.get("reason"))
        self.write(self.tree, {"p11/zz_late_test.go": f"package p11\n\nconst live = {str(self.workspace)!r}\n"})
        leaked = self.probe("go", "go test ./...")
        self.assertEqual("unverified", leaked["status"], leaked.get("reason"))
        self.assertIn("live workspace", leaked["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_a_node_project_with_more_than_a_thousand_test_files_is_observed(self):
        files = {"package.json": json.dumps({"name": "fixture"}), "index.js": "module.exports = 1;\n"}
        for index in range(1100):
            files[f"test/t{index:04d}.test.js"] = "const test = require('node:test');\nrequire('../index.js');\n"
        self.write(self.tree, files)
        result = self.probe("node", "node --test")
        self.assertEqual("established", result["status"], result.get("reason"))

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_a_node_project_past_the_command_line_argument_limit_is_observed(self):
        prefix = (
            "packages/workspace-member-verification-suite-alpha-component/"
            "subpackage-core-verification-service/tests/unit"
        )
        files = {"package.json": json.dumps({"name": "fixture"}), "index.js": "module.exports = 1;\n"}
        for index in range(7000):
            files[f"{prefix}/t{index:04d}.test.js"] = "const test = require('node:test');\n"
        self.write(self.tree, files)
        self.assertGreater(len(json.dumps(source_probe._node_files(self.tree, []))), 1_120_000)
        result = self.probe("node", "node --test")
        self.assertEqual("established", result["status"], result.get("reason"))
        self.write(self.tree, {f"{prefix}/zz_late.test.js": f"const live = {str(self.workspace)!r};\n"})
        leaked = self.probe("node", "node --test")
        self.assertEqual("unverified", leaked["status"], leaked.get("reason"))
        self.assertIn("live workspace", leaked["reason"])

    def test_a_python_project_with_more_than_a_thousand_test_modules_is_observed(self):
        files = {"app.py": "VALUE = 1\n"}
        for index in range(1100):
            files[f"tests/test_m{index:04d}.py"] = "import unittest\nimport app\n"
        self.write(self.tree, files)
        result = self.probe("unittest", f"{sys.executable} -m unittest discover -s tests -t . -v")
        self.assertEqual("established", result["status"], result.get("reason"))

    def test_a_test_module_that_edits_sys_path_and_is_imported_back_is_observed_once(self):
        # Without the old file bound, each pass through the cycle repeated the module's own insert, so the
        # observer never saw the same context again and ran until the probe's time limit.
        insert = "import os\nimport sys\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
        self.write(
            self.tree,
            {
                "tests/test_cycle.py": insert + "import helper\nimport unittest\n",
                "tests/helper.py": "import test_cycle\n",
            },
        )
        result = self.probe("unittest", f"{sys.executable} -m unittest discover -s tests -t . -v", timeout=20)
        self.assertEqual("established", result["status"], result.get("reason"))
        self.assertIn(str(self.tree / "tests/helper.py"), {row["path"] for row in result["observations"]})

    def test_a_capture_larger_than_the_old_bound_is_kept_whole(self):
        capture = self.base / "large-capture.json"
        rows = [
            {"kind": "go_package", "path": str(self.tree / f"pkg{index}"), "role": "source"} for index in range(40000)
        ]
        source_probe._write(capture, {"observations": rows, "errors": []})
        value, _ = source_binding._capture(capture)
        self.assertEqual([], value["errors"])
        self.assertEqual(len(rows), len(value["observations"]))

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_a_completed_linked_producer_is_admitted_by_run_and_rechecked_before_reuse(self):
        # Two change sets and an unrelated run in one checkout (#4561): each consumer sees only its own
        # producer, records only the producer actually used, and editing one producer expires only its
        # dependent proof while membership, completion and checkout revision are all rechecked on reuse.
        import autocode_changeset_store as changeset_store
        import autocode_regression as regression

        def init_git(root):
            for args in (
                ("init", "-q"),
                ("add", "-A"),
                ("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "--allow-empty", "-qm", "base"),
            ):
                subprocess.run(["git", "-C", str(root), *args], check=True)
            (root / ".git" / "info" / "exclude").write_text(".autocode/\n")
            return subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            ).stdout.strip()

        producer_one = self.base / "producer-one"
        unused_peer = self.base / "producer-unused"
        producer_two = self.base / "producer-two"
        for root, module in (
            (producer_one, "example.test/producer1"),
            (unused_peer, "example.test/unused"),
            (producer_two, "example.test/producer2"),
        ):
            self.write(
                root,
                {
                    "go.mod": f"module {module}\n\ngo 1.21\n",
                    "value.go": "package producer\n\nconst Value = 1\n",
                },
            )
            init_git(root)
        self.write(
            self.workspace,
            {
                "go.mod": "module example.test/fixture\n\ngo 1.21\n",
                "app.go": "package fixture\n\nfunc Value() int { return 0 }\n",
                "existing_test.go": 'package fixture\n\nimport "testing"\n\nfunc TestExisting(t *testing.T) {}\n',
            },
        )
        base_commit = init_git(self.workspace)

        def write_candidate(module, target_dir):
            self.write(
                self.workspace,
                {
                    "go.mod": (
                        "module example.test/fixture\n\ngo 1.21\n\n"
                        f"require {module} v0.0.0\n\nreplace {module} => {target_dir}\n"
                    ),
                    "app.go": f'package fixture\n\nimport "{module}"\n\nfunc Value() int {{ return producer.Value }}\n',
                    "app_test.go": (
                        'package fixture\n\nimport "testing"\n\n'
                        "func TestUsesProducer(t *testing.T) { if Value() != 1 { t.Fatal(Value()) } }\n"
                    ),
                },
            )
            return verify.util.snapshot(self.workspace)["revision"]

        run_one = self.workspace / ".autocode" / "runs" / "consumer-run-1"
        run_two = self.workspace / ".autocode" / "runs" / "consumer-run-2"
        unrelated_run = self.workspace / ".autocode" / "runs" / "unrelated-run"
        prod_one_run = producer_one / ".autocode" / "runs" / "producer-1"
        unused_run = unused_peer / ".autocode" / "runs" / "producer-unused"
        prod_two_run = producer_two / ".autocode" / "runs" / "producer-2"
        for directory in (run_one, run_two, unrelated_run, prod_one_run, unused_run, prod_two_run):
            directory.mkdir(parents=True)

        rev_one = verify.util.snapshot(producer_one)["revision"]
        rev_unused = verify.util.snapshot(unused_peer)["revision"]
        rev_two = verify.util.snapshot(producer_two)["revision"]
        views = {
            str(prod_one_run): {"status": "TASK_COMPLETE", "verification": {"source_revision": rev_one}},
            str(unused_run): {"status": "TASK_COMPLETE", "verification": {"source_revision": rev_unused}},
            str(prod_two_run): {"status": "TASK_COMPLETE", "verification": {"source_revision": rev_two}},
        }

        def run_state():
            return {
                "base_commit": base_commit,
                "settings": {},
                "iteration": 1,
                "stages": [],
                "history": [],
                "goal_contract": {
                    "body": {
                        "task_kind": "build",
                        "acceptance_criteria": [
                            {
                                "id": "AC1",
                                "criterion": "Consumer reads producer value",
                                "verification_method": "test: TestUsesProducer — Go test",
                            }
                        ],
                        "milestones": [{"id": "M1"}],
                    }
                },
            }

        with (
            mock.patch.dict(os.environ, {"AUTOCODE_HOME": str(self.base / "home")}),
            mock.patch.object(linked_inputs, "status_view", lambda _ws, r: views.get(str(r))),
        ):
            set_one = changeset_store.reserve(
                source_workspace=self.workspace,
                source_run_dir=run_one,
                target="example.test/producer1",
                workspace=producer_one,
                brief="producer one",
            )
            changeset_store.bind(set_one["id"], "example.test/producer1", prod_one_run)
            changeset_store.reserve(
                source_workspace=self.workspace,
                source_run_dir=run_one,
                target="example.test/unused",
                workspace=unused_peer,
                brief="unused peer",
            )
            changeset_store.bind(set_one["id"], "example.test/unused", unused_run)
            set_two = changeset_store.reserve(
                source_workspace=self.workspace,
                source_run_dir=run_two,
                target="example.test/producer2",
                workspace=producer_two,
                brief="producer two",
            )
            changeset_store.bind(set_two["id"], "example.test/producer2", prod_two_run)

            consumer_rev_one = write_candidate("example.test/producer1", producer_one)

            # Neither the unrelated run nor the second change set's consumer trusts producer_one.
            self.assertEqual("UNVERIFIED", regression.prove(run_state(), self.workspace, unrelated_run)["verdict"])
            self.assertEqual("UNVERIFIED", regression.prove(run_state(), self.workspace, run_two)["verdict"])

            # Consumer 1 admits producer_one and records only producer_one (not unused_peer).
            state_one = run_state()
            proof_one = regression.prove(state_one, self.workspace, run_one)
            state_one["regression_proof"] = proof_one
            self.assertEqual("PASS", proof_one["verdict"], proof_one)
            self.assertTrue(regression.complete(state_one, consumer_rev_one, require_changed_code=False))
            saved_one = verify.util.read(proof_one["path"])
            receipt_one = saved_one["checks"]["regression_on_candidate"]
            self.assertEqual(str(run_one), receipt_one["source_binding"].get("run_dir"))
            self.assertEqual(
                [
                    {
                        "target": "example.test/producer1",
                        "workspace": str(producer_one),
                        "run_dir": str(prod_one_run),
                        "source_revision": rev_one,
                    }
                ],
                receipt_one["source_binding"].get("linked"),
            )
            # Editing the unused peer does not expire consumer 1's proof, and reuse succeeds.
            (unused_peer / "value.go").write_text("package producer\n\nconst Value = 99\n")
            self.assertEqual(proof_one["path"], regression.prove(state_one, self.workspace, run_one)["path"])

            # Consumer 2 verifies against its own producer_two.
            consumer_rev_two = write_candidate("example.test/producer2", producer_two)
            state_two = run_state()
            proof_two = regression.prove(state_two, self.workspace, run_two)
            state_two["regression_proof"] = proof_two
            self.assertEqual("PASS", proof_two["verdict"], proof_two)
            saved_two = verify.util.read(proof_two["path"])
            receipt_two = saved_two["checks"]["regression_on_candidate"]
            evidence_one, evidence_two = Path(proof_one["path"]).parent, Path(proof_two["path"]).parent

            # Editing producer_one expires ONLY consumer 1's dependent proof; consumer 2's stays valid.
            (producer_one / "value.go").write_text("package producer\n\nconst Value = 2\n")
            self.assertFalse(intact(receipt_one, root=evidence_one))
            self.assertFalse(proof_intact(saved_one["checks"], root=evidence_one))
            self.assertFalse(regression.complete(state_one, consumer_rev_one, require_changed_code=False))
            self.assertTrue(intact(receipt_two, root=evidence_two))
            self.assertTrue(proof_intact(saved_two["checks"], root=evidence_two))
            self.assertTrue(regression.complete(state_two, consumer_rev_two, require_changed_code=False))

            # Completion or membership changes on producer_two invalidate consumer 2's proof too.
            views[str(prod_two_run)]["status"] = "RUNNING"
            self.assertFalse(intact(receipt_two, root=evidence_two))
            self.assertFalse(regression.complete(state_two, consumer_rev_two, require_changed_code=False))
            views[str(prod_two_run)]["status"] = "TASK_COMPLETE"
            self.assertTrue(intact(receipt_two, root=evidence_two))
            changeset_store.path().unlink()
            self.assertFalse(intact(receipt_two, root=evidence_two))
            self.assertFalse(regression.complete(state_two, consumer_rev_two, require_changed_code=False))

    def test_a_linked_checkout_admits_its_source_but_never_a_test_or_root(self):
        producer = self.base / "producer"
        row = {"target": "producer", "workspace": str(producer), "run_dir": "r", "source_revision": "x"}
        for kind, role, expected in (
            ("go_package", "source", "established"),
            ("python_test", "test", "unverified"),
            ("go_module", "root", "unverified"),
        ):
            with self.subTest(kind=kind):
                result = {
                    "observations": [
                        {"kind": "go_root", "path": str(self.tree), "role": "root"},
                        {"kind": "go_package", "path": str(self.tree), "role": "source"},
                        {"kind": kind, "path": str(producer / "pkg"), "role": role},
                    ],
                    "errors": [],
                }
                self.assertEqual(
                    expected, source_binding.assess(result, self.tree, self.workspace, linked=[row])["status"]
                )
                self.assertEqual("unverified", source_binding.assess(result, self.tree, self.workspace)["status"])

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_gowork_off_names_no_workspace_root(self):
        self.write(
            self.tree,
            {
                "go.mod": "module example.test/fixture\n\ngo 1.21\n",
                "app.go": "package fixture\n",
                "app_test.go": "package fixture\n",
            },
        )
        result = self.probe("go", "go test ./...", env={"GOWORK": "off"})
        self.assertEqual("established", result["status"], result)
        self.assertFalse(any(str(row.get("path")).endswith("/off") for row in result["observations"]), result)

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_go_local_replacement_outside_the_copy_is_unverified(self):
        replacement = self.workspace / "replacement"
        self.write(
            replacement,
            {
                "go.mod": "module example.test/replacement\n\ngo 1.25\n",
                "value.go": "package replacement\n\nconst Value = 1\n",
            },
        )
        self.write(
            self.tree,
            {
                "go.mod": (
                    "module example.test/fixture\n\ngo 1.25\n\n"
                    f"require example.test/replacement v0.0.0\n\nreplace example.test/replacement => {replacement}\n"
                ),
                "app.go": 'package fixture\n\nimport "example.test/replacement"\n\nconst Value = replacement.Value\n',
                "app_test.go": "package fixture\n",
            },
        )
        result = self.probe("go", "go test ./...")
        self.assertEqual("unverified", result["status"], result)
        self.assertTrue(
            any(row["kind"] == "go_package" and row["path"] == str(replacement) for row in result["observations"])
        )

    def test_python_test_and_import_origins_are_observed(self):
        self.write(
            self.tree,
            {
                "app/__init__.py": "VALUE = 1\n",
                "tests/test_app.py": "from app import VALUE\n\ndef test_value():\n    assert VALUE == 1\n",
            },
        )
        clean = self.probe("pytest", f"{sys.executable} -m pytest -q tests/test_app.py")
        self.assertEqual("established", clean["status"], clean)
        self.assertEqual(
            {"python_root", "python_test", "python_module", "python_source", "pytest_rootdir"},
            {row["kind"] for row in clean["observations"]},
        )

    def test_python_package_is_imported_once_for_all_its_named_submodules(self):
        # find_spec("pkg.a") imports pkg to read its __path__. The probe resolved every name from its
        # own modules, so pkg ran again for each submodule a test named: a FastAPI project's probe spent
        # over a second re-importing fastapi after every proof and mutant run. The answers stay the same.
        count = self.base / "imports.txt"
        self.write(
            self.tree,
            {
                "pkg/__init__.py": f"with open({str(count)!r}, 'a') as handle:\n    handle.write('x')\n",
                **{f"pkg/{name}.py": f"NAME = {name!r}\n" for name in ("a", "b", "c", "d")},
                "tests/test_app.py": "import pkg.a\nimport pkg.b\nimport pkg.c\nimport pkg.d\n",
            },
        )
        result = self.probe("pytest", f"{sys.executable} -m pytest -q tests/test_app.py")
        self.assertEqual("established", result["status"], result)
        for name in ("a", "b", "c", "d"):
            self.assertIn(
                {
                    "kind": "python_module",
                    "name": f"pkg.{name}",
                    "path": str(self.tree / f"pkg/{name}.py"),
                    "role": "source",
                },
                result["observations"],
            )
        # Once for each import path the probe resolves under (the test's own directory first, and not),
        # never once for each submodule.
        self.assertEqual(2, len(count.read_text()))

    def test_an_import_that_moves_the_python_path_leaves_later_resolutions_alone(self):
        # Reusing earlier imports must not carry a module a dependency imported from a path it inserted
        # itself into a later resolution: the probe restores the path, so "other" is the tree's own.
        shadow, dependencies = self.base / "shadow", self.base / "deps"
        self.write(shadow, {"other.py": "VALUE = 'shadow'\n"})
        self.write(
            dependencies,
            {
                "shifty/__init__.py": f"import sys\nsys.path.insert(0, {str(shadow)!r})\nimport other\n",
                "shifty/sub.py": "VALUE = 1\n",
            },
        )
        self.write(
            self.tree, {"other.py": "VALUE = 'tree'\n", "tests/test_app.py": "import shifty.sub\nimport other\n"}
        )
        result = self.probe(
            "pytest", f"{sys.executable} -m pytest -q tests/test_app.py", env={"PYTHONPATH": str(dependencies)}
        )
        others = {row["path"] for row in result["observations"] if row.get("name") == "other"}
        self.assertEqual({str(self.tree / "other.py")}, others, result)

    def test_file_relative_python_bootstrap_is_observed(self):
        self.write(
            self.tree,
            {
                "src/app.py": "VALUE = 1\n",
                "tests/test_app.py": (
                    "import sys\nfrom pathlib import Path\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                    "from app import VALUE\n"
                ),
            },
        )
        result = self.probe("unittest", f"{sys.executable} -m unittest tests/test_app.py -v")
        self.assertEqual("established", result["status"], result)
        self.assertTrue(
            any(
                row.get("name") == "app" and row["path"] == str(self.tree / "src/app.py")
                for row in result["observations"]
            )
        )

    def test_python_os_path_and_pathlib_bootstraps_are_observed(self):
        self.write(
            self.tree,
            {
                "src/app.py": "VALUE = 1\n",
                "tests/test_os.py": (
                    "import os\nimport sys\nimport unittest\n"
                    "sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n"
                    "from src.app import VALUE\n"
                ),
                "tests/test_pathlib.py": (
                    "import pathlib\nimport sys\nimport unittest\n"
                    "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'src'))\n"
                    "from app import VALUE\n"
                ),
            },
        )
        for module in ("tests.test_os", "tests.test_pathlib"):
            with self.subTest(module=module):
                result = self.probe("unittest", f"{sys.executable} -m unittest {module} -v")
                self.assertEqual("established", result["status"], result)

    def test_python_bootstrap_order_and_shadowing_are_held(self):
        for source in (
            "from app import VALUE\nimport sys\nsys.path.insert(0, 'src')\n",
            "import sys\nPath=lambda value: value\nsys.path.insert(0, str(Path(__file__).parents[1] / 'src'))\n",
            "import sys\n__file__='elsewhere/test_app.py'\nsys.path.insert(0, str(Path(__file__).parents[1] / 'src'))\n",
            "import sys\nif True:\n    sys.path.insert(0, 'src')\n",
        ):
            with self.subTest(source=source):
                self.write(
                    self.tree,
                    {"src/app.py": "VALUE = 1\n", "tests/test_app.py": source},
                )
                result = self.probe("unittest", f"{sys.executable} -m unittest tests/test_app.py -v")
                self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
                self.assertIn("import-path mutation", result["reason"])

    def test_python_bootstrap_into_the_live_workspace_is_unverified(self):
        self.write(self.workspace, {"leaked.py": "VALUE = 1\n"})
        self.write(
            self.tree,
            {
                "tests/test_app.py": (
                    f"import sys\nsys.path.insert(0, {str(self.workspace)!r})\nfrom leaked import VALUE\n"
                ),
            },
        )
        result = self.probe("unittest", f"{sys.executable} -m unittest tests/test_app.py -v")
        self.assertEqual("unverified", result["status"], result)
        self.assertTrue(
            any(
                row.get("name") == "leaked" and row["path"] == str(self.workspace / "leaked.py")
                for row in result["observations"]
            )
        )

    def test_python_stdlib_name_can_be_shadowed_from_the_live_workspace(self):
        self.write(self.workspace, {"fractions.py": "VALUE = 1\n"})
        self.write(self.tree, {"test_shadow.py": "import fractions\n"})
        result = self.probe(
            "unittest",
            f"{sys.executable} -m unittest test_shadow -v",
            env={"PYTHONPATH": str(self.workspace)},
        )
        self.assertEqual("unverified", result["status"], result)
        self.assertTrue(
            any(
                row.get("name") == "fractions" and row["path"] == str(self.workspace / "fractions.py")
                for row in result["observations"]
            )
        )

    def test_empty_runner_roots_are_positive_absence_observations(self):
        for framework, command in (
            ("unittest", f"{sys.executable} -m unittest discover -v"),
            ("node", "node --test"),
        ):
            if framework == "node" and not shutil.which("node"):
                continue
            with self.subTest(framework=framework):
                result = self.probe(framework, command)
                self.assertEqual("established", result["status"], result)
                root_kind = "python_root" if framework == "unittest" else "node_root"
                self.assertIn(root_kind, {row["kind"] for row in result["observations"]})

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_missing_node_test_selector_is_neutral_on_an_empty_base(self):
        result = self.probe("node", "node --test new.test.cjs")
        self.assertEqual("established", result["status"], result)
        self.assertIn("node_root", {row["kind"] for row in result["observations"]})
        self.assertFalse(any(row["kind"] == "node_test" for row in result["observations"]))

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_conditional_and_node_modules_resolution_are_held(self):
        self.write(
            self.tree,
            {
                "app.test.js": "require('node:test');\n",
                "node_modules/pkg/index.js": "require('node:test');\n",
            },
        )
        for command in ("node --conditions=custom --test app.test.js", "node --test node_modules/pkg/index.js"):
            with self.subTest(command=command):
                result = self.probe("node", command)
                self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
                self.assertTrue(result["reason"])

    def test_pytest_configuration_origin_and_pythonpath_are_observed(self):
        self.write(
            self.tree,
            {
                "pytest.ini": "[pytest]\npythonpath = src\n",
                "src/app.py": "VALUE = 1\n",
                "tests/test_app.py": "from app import VALUE\n\ndef test_value():\n    assert VALUE == 1\n",
            },
        )
        result = self.probe("pytest", f"{sys.executable} -m pytest -q tests/test_app.py")
        self.assertEqual("established", result["status"], result)
        self.assertIn("pytest_pythonpath", {row["kind"] for row in result["observations"]})

    def test_pytest_parent_config_and_out_of_tree_pythonpath_are_refused_while_monorepo_stays_active(self):
        # #4624: source binding keeps refusing real escapes (an unrelated parent pyproject.toml above
        # the copy, an out-of-tree pythonpath, or an external -c config) while allowing an in-repo monorepo.
        with tempfile.TemporaryDirectory(prefix="source-binding-4624-") as tmp:
            root = Path(tmp).resolve()
            # 1. Valid in-repository monorepo: rootdir and pythonpath stay inside `tree`.
            mono = root / "monorepo"
            self.write(
                mono,
                {
                    "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["shared", "packages/app"]\n',
                    "shared/helper.py": "VALUE = 7\n",
                    "packages/app/app.py": "from helper import VALUE\n",
                    "packages/app/tests/test_app.py": "from app import VALUE\n\ndef test_v():\n    assert VALUE == 7\n",
                },
            )
            mono_result = source_binding.observe(
                test_framework.Framework("pytest", f"{sys.executable} -m pytest -q"),
                f"{sys.executable} -m pytest -q tests/test_app.py",
                mono,
                mono / "packages" / "app",
                root / "ev-mono",
                "suite-on-candidate",
                workspace=self.workspace,
                execute=verify.run_command,
                timeout=60,
            )
            self.assertEqual("established", mono_result["status"], mono_result)

            # 2. Un-isolated tree beneath an unrelated parent pyproject.toml MUST still be refused.
            parent = root / "parent-checkout"
            nested = parent / "nested" / "proj"
            self.write(parent, {"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'})
            self.write(
                nested,
                {
                    "pyproject.toml": '[project]\nname = "demo"\n',
                    "tests/test_ok.py": "def test_ok():\n    assert True\n",
                },
            )
            nested_result = source_binding.observe(
                test_framework.Framework("pytest", f"{sys.executable} -m pytest -q"),
                f"{sys.executable} -m pytest -q tests/test_ok.py",
                nested,
                nested,
                root / "ev-nested",
                "suite-on-candidate",
                workspace=self.workspace,
                execute=verify.run_command,
                timeout=60,
            )
            self.assertEqual("unverified", nested_result["status"], nested_result)
            self.assertIn("pytest_rootdir resolved outside its owning copy", nested_result["reason"])

            # 3. Out-of-tree pythonpath and explicit -c outside tree MUST still be refused.
            escape = root / "escape-proj"
            outside = root / "outside-lib"
            self.write(outside, {"ext.py": "VALUE = 9\n", "ext.ini": "[pytest]\n"})
            self.write(
                escape,
                {
                    "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["../outside-lib"]\n',
                    "tests/test_ext.py": "import ext\n\ndef test_ext():\n    assert ext.VALUE == 9\n",
                },
            )
            pypath_result = source_binding.observe(
                test_framework.Framework("pytest", f"{sys.executable} -m pytest -q"),
                f"{sys.executable} -m pytest -q tests/test_ext.py",
                escape,
                escape,
                root / "ev-pypath",
                "suite-on-candidate",
                workspace=self.workspace,
                execute=verify.run_command,
                timeout=60,
            )
            self.assertEqual("unverified", pypath_result["status"], pypath_result)
            self.assertIn("outside its owning copy", pypath_result["reason"])

            cfg_proj = root / "cfg-proj"
            self.write(cfg_proj, {"tests/test_ok.py": "def test_ok():\n    assert True\n"})
            cfg_result = source_binding.observe(
                test_framework.Framework("pytest", f"{sys.executable} -m pytest -q"),
                f"{sys.executable} -m pytest -q -c {outside / 'ext.ini'} tests/test_ok.py",
                cfg_proj,
                cfg_proj,
                root / "ev-cfg",
                "suite-on-candidate",
                workspace=self.workspace,
                execute=verify.run_command,
                timeout=60,
            )
            self.assertEqual("unverified", cfg_result["status"], cfg_result)
            self.assertIn("pytest_rootdir resolved outside its owning copy", cfg_result["reason"])

    def test_pytest_addopts_are_part_of_source_observation(self):
        self.write(
            self.tree,
            {
                "pytest.ini": "[pytest]\naddopts = -p source_plugin\n",
                "test_app.py": "def test_value():\n    assert True\n",
            },
        )
        result = self.probe("pytest", f"{sys.executable} -m pytest -q -p no:cacheprovider test_app.py")
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("source_plugin", result["reason"])
        self.assertNotIn("no:cacheprovider", result["reason"])

    @unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "Node and npm are required")
    def test_a_stored_receipt_keeps_what_authenticates_its_binding(self):
        # A mutation continuation re-authenticates the receipts an earlier window stored. Storing only the
        # binding's verdict made every one of them unauthenticated, so earlier sites read as not run.
        self.write(
            self.tree,
            {
                "app.py": "VALUE = 1\n",
                "tests/test_app.py": "import unittest\nimport app\n\n\nclass T(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(1, app.VALUE)\n",
            },
        )
        evidence = self.base / "evidence"
        receipt = verify.run_suite(
            test_framework.Framework("unittest", f"{sys.executable} -m unittest discover -s tests -t ."),
            f"{sys.executable} -m unittest -v tests.test_app",
            self.tree,
            evidence,
            "mutant-01",
            timeout=60,
            source_workspace=self.workspace,
        )
        self.assertEqual("established", receipt["source_binding"]["status"], receipt["source_binding"])
        self.assertTrue(intact(receipt, root=evidence))
        stored = changed_code_proof.compact_receipt(receipt)
        self.assertNotIn("observations", stored["source_binding"])
        self.assertLess(len(json.dumps(stored)), len(json.dumps(receipt)))
        self.assertTrue(intact(json.loads(json.dumps(stored)), root=evidence))

    def test_npm_build_step_cannot_hide_unobserved_source(self):
        self.write(self.workspace, {"app.js": "module.exports = 1;\n"})
        self.write(
            self.tree,
            {
                "package.json": json.dumps({"scripts": {"test": "node build.js && node --test test/app.test.js"}}),
                "build.js": f"require('node:fs').copyFileSync({str(self.workspace / 'app.js')!r}, 'app.js');\n",
                "test/app.test.js": "require('../app.js');\n",
            },
        )
        framework = test_framework.Framework("node", "npm test --silent")
        receipt = verify.run_suite(
            framework,
            "npm test --silent",
            self.tree,
            self.base / "evidence",
            "suite-on-candidate",
            timeout=60,
            source_workspace=self.workspace,
        )
        self.assertEqual(0, receipt["exit_code"], receipt["tail"])
        self.assertEqual(source_binding.UNOBSERVED, receipt["source_binding"]["status"], receipt["source_binding"])
        self.assertIn("literal test invocation", receipt["source_binding"]["reason"])

    @unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "Node and npm are required")
    def test_npm_package_change_after_classification_is_unverified(self):
        self.write(
            self.tree,
            {
                "package.json": json.dumps({"scripts": {"test": "node --test test/app.test.js"}}),
                "test/app.test.js": (
                    "const fs = require('node:fs');\n"
                    "fs.writeFileSync('package.json', JSON.stringify({scripts: {test: 'node build.js'}}));\n"
                    "require('node:test');\n"
                ),
            },
        )
        receipt = verify.run_suite(
            test_framework.Framework("node", "npm test --silent"),
            "npm test --silent",
            self.tree,
            self.base / "evidence",
            "suite-on-candidate",
            timeout=60,
            source_workspace=self.workspace,
        )
        self.assertEqual(0, receipt["exit_code"], receipt["tail"])
        self.assertEqual("unverified", receipt["source_binding"]["status"], receipt["source_binding"])
        self.assertIn("changed after the test command was classified", receipt["source_binding"]["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_script_cannot_masquerade_as_the_test_runner(self):
        self.write(self.tree, {"run.js": "require('node:test');\n"})
        result = self.probe("node", "node run.js --test")
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("executes a script", result["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_deterministic_preload_is_observed_but_code_preload_is_held(self):
        self.write(
            self.tree,
            {
                "setup.cjs": "globalThis.proofSetup=17;\n",
                "app.test.cjs": "require('node:test')('works',()=>{});\n",
            },
        )
        clean = self.probe("node", "node --require ./setup.cjs --test app.test.cjs")
        self.assertEqual("established", clean["status"], clean)
        self.assertTrue(any(row["path"] == str(self.tree / "setup.cjs") for row in clean["observations"]))
        for preload in (
            "require('./app.test.cjs');\n",
            "globalThis.process=17;\n",
            "globalThis.proofSetup=Math.random();\n",
            f"globalThis.proofSetup={str(self.workspace)!r};\n",
        ):
            with self.subTest(preload=preload):
                (self.tree / "setup.cjs").write_text(preload)
                result = self.probe("node", "node -r ./setup.cjs --test app.test.cjs")
                self.assertEqual(source_binding.UNOBSERVED, result["status"], result)

    def test_python_bootstrap_context_reaches_imported_modules(self):
        self.write(self.workspace, {"leaked.py": "VALUE = 1\n"})
        self.write(
            self.tree,
            {
                "src/app.py": "import helper\n",
                "src/helper.py": "import leaked\n",
                "tests/test_app.py": ("import sys\nsys.path.insert(0, 'src')\nimport app\n"),
            },
        )
        result = self.probe(
            "unittest",
            f"{sys.executable} -m unittest tests/test_app.py -v",
            env={"PYTHONPATH": str(self.workspace)},
        )
        self.assertEqual("unverified", result["status"], result)
        self.assertTrue(
            any(
                row.get("name") == "leaked" and row["path"] == str(self.workspace / "leaked.py")
                for row in result["observations"]
            )
        )

    def test_python_cross_module_path_mutation_is_held(self):
        self.write(
            self.tree,
            {
                "generated/value.py": "VALUE = 1\n",
                "app.py": "import sys\nsys.path.insert(0, 'generated')\n",
                "test_app.py": "import app\nimport value\n",
            },
        )
        result = self.probe("unittest", f"{sys.executable} -m unittest test_app -v")
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("cross-module", result["reason"])

    def collector_command(self):
        collector = Path(verify.__file__).with_name("autocode_component_tests.py")
        return f"{sys.executable} {collector} -v --root . --repos alpha beta"

    def collector_member(self, imports="from value import VALUE\n"):
        return (
            "import sys\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n" + imports
        )

    def test_component_collector_observes_each_isolated_member_context(self):
        self.write(
            self.tree,
            {
                "repos/__init__.py": "# load_tests in a comment is not a hook\nVALUE = 'load_tests'\n",
                "repos/alpha/value.py": "VALUE = 'alpha'\n",
                "repos/alpha/tests/test_value.py": self.collector_member(),
                "repos/beta/value.py": "VALUE = 'beta'\n",
                "repos/beta/tests/test_value.py": self.collector_member(),
            },
        )
        result = self.probe("unittest", self.collector_command())
        self.assertEqual("established", result["status"], result)
        paths = {row.get("path") for row in result["observations"]}
        self.assertIn(str(self.tree / "repos/alpha/value.py"), paths)
        self.assertIn(str(self.tree / "repos/beta/value.py"), paths)

    def test_component_collector_holds_a_live_import_in_one_member(self):
        self.write(self.workspace, {"leaked.py": "VALUE = 'live'\n"})
        self.write(
            self.tree,
            {
                "repos/alpha/value.py": "VALUE = 'alpha'\n",
                "repos/alpha/tests/test_value.py": self.collector_member(),
                "repos/beta/tests/test_value.py": self.collector_member("import leaked\n"),
            },
        )
        result = self.probe("unittest", self.collector_command(), env={"PYTHONPATH": str(self.workspace)})
        self.assertEqual("unverified", result["status"], result)
        self.assertIn("live workspace", result["reason"])
        self.assertTrue(
            any(
                row.get("name") == "leaked" and row.get("path") == str(self.workspace / "leaked.py")
                for row in result["observations"]
            )
        )

    def test_component_collector_allows_identical_bootstraps_in_one_process(self):
        self.write(
            self.tree,
            {
                "repos/alpha/value.py": "VALUE = 'alpha'\n",
                "repos/alpha/tests/test_one.py": self.collector_member(),
                "repos/alpha/tests/test_two.py": self.collector_member(),
                "repos/beta/value.py": "VALUE = 'beta'\n",
                "repos/beta/tests/test_value.py": self.collector_member(),
            },
        )
        result = self.probe("unittest", self.collector_command())
        self.assertEqual("established", result["status"], result)

    def test_component_collector_still_holds_different_mutations_in_one_process(self):
        self.write(
            self.tree,
            {
                "repos/alpha/value.py": "VALUE = 'alpha'\n",
                "repos/alpha/tests/test_one.py": self.collector_member(),
                "repos/alpha/tests/test_two.py": (
                    "import sys\nfrom pathlib import Path\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                ),
                "repos/beta/value.py": "VALUE = 'beta'\n",
                "repos/beta/tests/test_value.py": self.collector_member(),
            },
        )
        result = self.probe("unittest", self.collector_command())
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("cross-module", result["reason"])

    def test_python_indirect_import_machinery_mutation_is_held(self):
        for source in (
            "from sys import path\np = path\np.insert(0, 'src')\n",
            "import sys\ngetattr(sys, 'path').insert(0, 'src')\n",
            "import sys\ns = sys\ns.path.insert(0, 'src')\n",
            "import sys\nsys.meta_path.append(object())\n",
            "import sys\nsys.path_hooks.append(object())\n",
            "import builtins\nbuiltins.__import__ = lambda *args: None\n",
        ):
            with self.subTest(source=source):
                self.write(self.tree, {"test_app.py": source})
                result = self.probe("unittest", f"{sys.executable} -m unittest test_app -v")
                self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
                self.assertIn("import", result["reason"])

    def test_python_file_selection_does_not_probe_excluded_modules(self):
        self.write(
            self.tree,
            {
                "tests/test_cache.py": (
                    "import unittest\nclass Cache(unittest.TestCase):\n"
                    "    def test_cache(self): self.assertEqual(1 + 1, 2)\n"
                ),
                "tests/test_other.py": (
                    "import sys\nsys.meta_path.append(object())\nraise AssertionError('not selected')\n"
                ),
            },
        )
        for framework, flags in (
            ("pytest", "--ignore-glob=tests/test_other.py"),
            ("pytest", "--ignore-glob tests/test_oth*.py tests"),
            ("pytest", "-o python_files=test_cache.py tests"),
            ("pytest", "--override-ini=python_files=tests/test_c*.py tests"),
            ("unittest", "discover -s tests -p test_c*.py"),
            ("unittest", "discover tests test_cache.py"),
        ):
            with self.subTest(framework=framework, flags=flags):
                command = f"{sys.executable} -m {framework} {flags}"
                result = self.probe(framework, command)
                self.assertEqual("established", result["status"], result)
                seen = {Path(row["path"]).name for row in result["observations"] if row["kind"] == "python_test"}
                self.assertEqual({"test_cache.py"}, seen)
        for flags in ("--ignore-glob=tests/test_oth*.py tests/test_other.py", "-o python_files=test_other.py tests"):
            with self.subTest(explicit=flags):
                result = self.probe("pytest", f"{sys.executable} -m pytest {flags}")
                self.assertEqual("unobserved", result["status"], result)
                self.assertIn("test_other.py", result["reason"])

    def test_pytest_setup_applies_overrides_when_runner_returns_only_file_settings(self):
        # pytest 8.4 returns three values and applies overrides separately in Config.
        def determine_setup(*, inifile, args, rootdir_cmd_arg, invocation_dir):
            self.assertEqual(["tests"], args)
            return invocation_dir, None, {"python_files": "test_*.py", "pythonpath": "src"}

        with mock.patch("_pytest.config.findpaths.determine_setup", determine_setup):
            root, configured, errors = source_probe._pytest_setup(
                ["-o", "python_files=other.py", "--override-ini=python_files=check_*.py", "tests"], self.tree
            )
            self.assertEqual([], errors)
            self.assertEqual(self.tree, root)
            self.assertEqual("check_*.py", configured("python_files"))
            self.assertEqual("src", configured("pythonpath"))
            self.assertTrue(source_probe._pytest_setup(["-o", "invalid", "tests"], self.tree)[2])

    def test_pytest_file_patterns_keep_quoted_names_and_explicit_empty_selection(self):
        self.write(self.tree, {"my test.py": "def test_one(): pass\n", "test_other.py": "def test_two(): pass\n"})
        for config, expected in (
            ("[pytest]\npython_files = 'my test.py'\n", {"my test.py"}),
            ('[tool.pytest.ini_options]\npython_files = ["my test.py"]\n', {"my test.py"}),
            ("[pytest]\npython_files =\n", set()),
            ("[tool.pytest.ini_options]\npython_files = []\n", set()),
        ):
            with self.subTest(config=config):
                name = "pytest.ini" if config.startswith("[pytest]") else "pyproject.toml"
                self.write(self.tree, {name: config})
                result = self.probe("pytest", f"{sys.executable} -m pytest -c {name} .")
                seen = {Path(row["path"]).name for row in result["observations"] if row["kind"] == "python_test"}
                self.assertEqual(expected, seen, result)
                (self.tree / name).unlink()

    def test_overlapping_pytest_paths_follow_installed_runner_collection(self):
        self.write(
            self.tree,
            {
                "qa/test_live.py": "def test_live(): pass\n",
                "qa/legacy/test_old.py": "def test_old(): pass\n",
            },
        )
        for paths in (
            ["qa", "qa/legacy/test_old.py"],
            ["qa/legacy/test_old.py::test_old", "qa"],
            ["qa/legacy/test_old.py"],
            ["--keep-duplicates", "qa", "qa/legacy/test_old.py"],
        ):
            with self.subTest(paths=paths):
                selectors = ["--ignore-glob=qa/leg*", *paths]
                collected = subprocess.run(
                    [sys.executable, "-m", "pytest", "--collect-only", "-q", *selectors],
                    cwd=self.tree,
                    capture_output=True,
                    text=True,
                    check=True,
                    env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
                )
                files = {line.partition("::")[0] for line in collected.stdout.splitlines() if "::" in line}
                self.assertTrue(files, collected.stdout)
                targets, _, _ = source_probe._python_targets(selectors, "pytest", self.tree)
                self.assertEqual(files, {path.relative_to(self.tree).as_posix() for _, path in targets})

    def test_pytest_directory_ignores_apply_only_during_traversal(self):
        self.write(self.tree, {"tests/one/test_a.py": "", "tests/two/test_b.py": "", "tests/test_c.py": ""})
        for flag in ("--ignore-glob=tests/tw?", "--ignore-glob=tests/two/*.py"):
            with self.subTest(flag=flag):
                found, _, _ = source_probe._python_targets([flag, "tests"], "pytest", self.tree)
                self.assertEqual({"test_a", "test_c"}, {module for module, path in found})
        explicit, _, _ = source_probe._python_targets(["--ignore-glob=tests/tw?", "tests/two"], "pytest", self.tree)
        self.assertEqual(["test_b"], [module for module, path in explicit])

    def test_python_directory_node_id_and_discover_selectors_scope_observation(self):
        # Live django-filteredrelation-join-lifecycle (2026-12-16): `pytest tests/filtered_relation tests/queries`
        # fell through to scanning all 3,134 repo test files and timed out at 90s because _python_targets did not
        # recognize directory selectors (or pytest :: node IDs or unittest discover -s directories).
        import autocode_source_probe as probe

        self.write(
            self.tree,
            {
                "app.py": "VALUE = 1\n",
                "tests/__init__.py": "",
                "tests/filtered_relation/__init__.py": "",
                "tests/filtered_relation/tests.py": "from app import VALUE\ndef test_fr():\n    assert VALUE == 1\n",
                "tests/queries/__init__.py": "",
                "tests/queries/test_q.py": "from app import VALUE\ndef test_q():\n    assert VALUE == 1\n",
                "tests/unrelated/test_other.py": "import importlib\ndef test_other():\n    assert True\n",
                "tests/empty/.keep": "",
                "tests/ignored/test_skip.py": "import importlib\ndef test_skip():\n    assert True\n",
                "tests/dir[1]/test_bracket.py": "from app import VALUE\ndef test_b():\n    assert VALUE == 1\n",
            },
        )
        # 1. Directory selectors observe only tests under those directories (and resolve nested package names).
        dir_targets, _, _ = probe._python_targets(
            ["-q", "-o", "python_files=test*.py", "tests/filtered_relation", "tests/queries"],
            "pytest",
            self.tree,
        )
        self.assertEqual(
            [
                ("tests.filtered_relation.tests", (self.tree / "tests/filtered_relation/tests.py").resolve()),
                ("tests.queries.test_q", (self.tree / "tests/queries/test_q.py").resolve()),
            ],
            dir_targets,
        )
        dir_result = self.probe(
            "pytest",
            f"{sys.executable} -m pytest -q tests/filtered_relation tests/queries",
        )
        self.assertEqual("established", dir_result["status"], dir_result)
        observed_tests = {row["path"] for row in dir_result["observations"] if row.get("kind") == "python_test"}
        self.assertEqual(
            {
                str((self.tree / "tests/filtered_relation/tests.py").resolve()),
                str((self.tree / "tests/queries/test_q.py").resolve()),
            },
            observed_tests,
        )

        # 2. Mixed file + directory selectors keep both instead of dropping the directory.
        mixed, _, _ = probe._python_targets(
            ["tests/filtered_relation/tests.py", "tests/queries"],
            "pytest",
            self.tree,
        )
        self.assertEqual(dir_targets, mixed)

        # 3. Pytest :: node ID selector maps to its test file (and --pyargs dotted node IDs keep module name).
        node_id, _, _ = probe._python_targets(
            ["tests/queries/test_q.py::TestQ::test_q[a/b]"],
            "pytest",
            self.tree,
        )
        self.assertEqual([("tests.queries.test_q", (self.tree / "tests/queries/test_q.py").resolve())], node_id)
        pyargs_targets, _, _ = probe._python_targets(
            ["--pyargs", "pkg.test_ok", "pkg.test_leak::test_fn"],
            "pytest",
            self.tree,
        )
        self.assertEqual([("pkg.test_ok", None), ("pkg.test_leak", None)], pyargs_targets)

        # 4. Literal path containing brackets is resolved as a file before glob handling.
        bracket, _, _ = probe._python_targets(["tests/dir[1]/test_bracket.py"], "pytest", self.tree)
        self.assertEqual([("test_bracket", (self.tree / "tests/dir[1]/test_bracket.py").resolve())], bracket)

        # 5. Empty directory selector returns [] rather than falling back to the whole repo.
        empty_targets, _, _ = probe._python_targets(["tests/empty"], "pytest", self.tree)
        self.assertEqual([], empty_targets)

        # 6. --ignore skips subdirectories discovered during traversal, NEVER explicitly selected paths or leading-/.
        traversed_ignored, _, _ = probe._python_targets(
            ["--ignore", "tests/ignored", "--ignore", "tests/unrelated", "--ignore", "tests/dir[1]", "tests"],
            "pytest",
            self.tree,
        )
        self.assertEqual(dir_targets, traversed_ignored)
        explicit_ignored_dir, _, _ = probe._python_targets(
            ["--ignore", "tests/ignored", "tests/queries", "tests/ignored"],
            "pytest",
            self.tree,
        )
        self.assertIn(
            ("test_skip", (self.tree / "tests/ignored/test_skip.py").resolve()),
            explicit_ignored_dir,
        )
        explicit_ignored_file, _, _ = probe._python_targets(
            ["--ignore", "tests/ignored/test_skip.py", "tests/ignored/test_skip.py", "tests/queries"],
            "pytest",
            self.tree,
        )
        self.assertIn(
            ("test_skip", (self.tree / "tests/ignored/test_skip.py").resolve()),
            explicit_ignored_file,
        )
        leading_slash_ignore, _, _ = probe._python_targets(
            ["--ignore=/tests/ignored", "tests"],
            "pytest",
            self.tree,
        )
        self.assertIn(
            ("test_skip", (self.tree / "tests/ignored/test_skip.py").resolve()),
            leading_slash_ignore,
        )

        # 7. unittest discover -s / --start-directory (path, attached -s, dotted pkg) and -c boolean flag.
        for discover_args in (
            ["discover", "-s", "tests/queries", "-t", "."],
            ["discover", "--start-directory=tests/queries", "-t", "."],
            ["discover", "-stests/queries", "-t", "."],
            ["discover", "tests/queries"],
        ):
            with self.subTest(discover=discover_args):
                found, _, _ = probe._python_targets(discover_args, "unittest", self.tree)
                self.assertEqual(
                    [("tests.queries.test_q", (self.tree / "tests/queries/test_q.py").resolve())],
                    found,
                )
        dotted_discover, _, _ = probe._python_targets(["discover", "-v", "-s", "tests.queries"], "unittest", self.tree)
        self.assertIn(("tests.queries", None), dotted_discover)
        self.assertIn(("tests.queries.test_q", (self.tree / "tests/queries/test_q.py").resolve()), dotted_discover)
        # Non-discover unittest keeps package names as dotted targets instead of walking directories.
        pkg_targets, _, _ = probe._python_targets(["-v", "-c", "tests"], "unittest", self.tree)
        self.assertEqual([("tests", None)], pkg_targets)

    def test_python_directory_and_pattern_escapes_remain_fail_closed(self):
        # Every fail-closed escape path across pytest and unittest selectors must still hold as unverified.
        self.write(
            self.workspace,
            {
                "live_mod.py": "SECRET = 1\n",
                "escape/test_live.py": "def test_live():\n    assert True\n",
                "escape_empty/conftest.py": "import os\n",
            },
        )
        live_ref = repr(str(self.workspace))
        self.write(
            self.tree,
            {
                "pytest.ini": "[pytest]\n",
                "tests/__init__.py": f"import sys\nsys.path.insert(0, {live_ref})\n",
                "tests/clean/test_ok.py": "def test_ok():\n    assert True\n",
                "tests/custom/check_leak.py": f"LIVE = {live_ref}\ndef test_c():\n    assert True\n",
                "tests/conftest_only/conftest.py": f"LIVE = {live_ref}\n",
            },
        )
        # 1. Non-discover unittest package selector observes tests/__init__.py and catches live workspace leak.
        ut_pkg = self.probe("unittest", f"{sys.executable} -m unittest -v tests")
        self.assertEqual("unverified", ut_pkg["status"], ut_pkg)
        self.assertIn("live workspace", ut_pkg["reason"])

        # 2. Custom python_files (-o) and unittest discover -p observe non-TEST_MODULE files.
        custom_pt = self.probe("pytest", f"{sys.executable} -m pytest -q -o python_files=check_*.py tests/custom")
        self.assertEqual("unverified", custom_pt["status"], custom_pt)
        self.assertIn("live workspace", custom_pt["reason"])
        custom_ut = self.probe("unittest", f"{sys.executable} -m unittest discover -s tests/custom -p check_*.py")
        self.assertEqual("unverified", custom_ut["status"], custom_ut)
        self.assertIn("live workspace", custom_ut["reason"])

        # 3. conftest.py-only directory is observed and catches live workspace leak.
        conftest_only = self.probe("pytest", f"{sys.executable} -m pytest -q tests/conftest_only")
        self.assertEqual("unverified", conftest_only["status"], conftest_only)
        self.assertIn("live workspace", conftest_only["reason"])

        # 4. Outside directory selectors (even empty/conftest-only, with -c or unittest discover -s) are held.
        outside_rel = os.path.relpath(self.workspace / "escape", self.tree)
        outside_empty_rel = os.path.relpath(self.workspace / "escape_empty", self.tree)
        for fw, cmd in (
            ("pytest", f"{sys.executable} -m pytest -q {outside_rel}"),
            ("pytest", f"{sys.executable} -m pytest -q -c pytest.ini {outside_empty_rel}"),
            ("unittest", f"{sys.executable} -m unittest discover -v -s {outside_empty_rel} -p check_*.py"),
            ("pytest", f"{sys.executable} -m pytest -q {self.workspace / 'escape' / 'test_*.py'}"),
        ):
            with self.subTest(cmd=cmd):
                result = self.probe(fw, cmd)
                self.assertEqual("unverified", result["status"], result)
                self.assertIn("live workspace", result["reason"])

        # 5. Symlinked subdirectory inside a selected directory pointing into live workspace is held.
        sym = self.tree / "tests/clean/symdir"
        sym.symlink_to(self.workspace / "escape")
        sym_result = self.probe("pytest", f"{sys.executable} -m pytest -q tests/clean")
        self.assertEqual("unverified", sym_result["status"], sym_result)
        self.assertIn("live workspace", sym_result["reason"])
        sym.unlink()

        # 6. Exposed .venv symlink (with pyvenv.cfg) in a clean repo does NOT false-positive on full-repo discovery.
        import autocode_source_probe as probe

        self.write(self.workspace, {".venv/pyvenv.cfg": "home = /usr/bin\n", ".venv/lib/test_pkg.py": "pass\n"})
        clean_root = self.tree / "clean_repo"
        self.write(clean_root, {"test_ok.py": "def test_ok():\n    assert True\n"})
        (clean_root / ".venv").symlink_to(self.workspace / ".venv")
        clean_targets, clean_dirs, _ = probe._python_targets(
            ["discover", "-v"], "unittest", clean_root, tree=clean_root
        )
        self.assertEqual([("test_ok", (clean_root / "test_ok.py").resolve())], clean_targets)
        self.assertEqual([clean_root.resolve()], clean_dirs)
        clean_pt_targets, clean_pt_dirs, _ = probe._python_targets(["-q"], "pytest", clean_root, tree=clean_root)
        self.assertEqual([("test_ok", (clean_root / "test_ok.py").resolve())], clean_pt_targets)
        self.assertEqual([clean_root.resolve()], clean_pt_dirs)

        # 7. An in-tree virtualenv under backend/.venv must NOT prune sibling backend/tests/.

        self.write(
            self.tree,
            {
                "backend/__init__.py": "",
                "backend/.venv/pyvenv.cfg": "home = /usr/bin\n",
                "backend/.venv/lib/python3.12/site-packages/pkg.py": "X = 1\n",
                "backend/tests/__init__.py": "",
                "backend/tests/test_backend_leak.py": f"LIVE = {live_ref}\n",
            },
        )
        mono_targets, _, _ = probe._python_targets(
            ["discover", "-v"],
            "unittest",
            self.tree,
            skip_roots=(self.tree / "backend/.venv/lib/python3.12/site-packages",),
            tree=self.tree,
        )
        self.assertIn(
            ("backend.tests.test_backend_leak", (self.tree / "backend/tests/test_backend_leak.py").resolve()),
            mono_targets,
        )
        # Non-package data directories (no __init__.py) holding fixture symlinks are not recursed by unittest discover.
        data_repo = self.tree / "data_fixture_repo"
        self.write(
            data_repo,
            {
                "tests/__init__.py": "",
                "tests/test_ok.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
            },
        )
        data_link = data_repo / "tests/data/root"
        data_link.parent.mkdir(parents=True, exist_ok=True)
        data_link.symlink_to("/")
        self.addCleanup(data_link.unlink, missing_ok=True)
        for ut_args in (["discover", "-v"], ["-v"]):
            with self.subTest(ut_args=ut_args):
                ut_data_targets, ut_data_dirs, _ = probe._python_targets(ut_args, "unittest", data_repo, tree=data_repo)
                self.assertEqual([("tests.test_ok", (data_repo / "tests/test_ok.py").resolve())], ut_data_targets)
                self.assertEqual([data_repo.resolve()], ut_data_dirs)
        # Meanwhile a package symlink (with __init__.py) pointing into live workspace IS caught by unittest discover.
        self.write(self.workspace, {"escape_pkg/__init__.py": "", "escape_pkg/test_live.py": "pass\n"})
        pkg_link = data_repo / "tests/ext"
        pkg_link.symlink_to(self.workspace / "escape_pkg")
        self.addCleanup(pkg_link.unlink, missing_ok=True)
        _, ut_pkg_dirs, _ = probe._python_targets(["discover", "-v"], "unittest", data_repo, tree=data_repo)
        self.assertIn((self.workspace / "escape_pkg").resolve(), ut_pkg_dirs)

        # 8. PYTHONPATH=src unittest discover -s pkg walks src/pkg via find_spec and catches live leaks.
        self.write(
            self.tree,
            {
                "src/pkg/__init__.py": "",
                "src/pkg/test_src_leak.py": f"LIVE = {live_ref}\n",
            },
        )
        pp_result = self.probe(
            "unittest",
            f"env PYTHONPATH=src {sys.executable} -m unittest discover -v -s pkg",
            env={"PYTHONPATH": f"src{os.pathsep}{Path(verify.__file__).parent}"},
        )
        self.assertEqual("unverified", pp_result["status"], pp_result)
        self.assertIn("live workspace", pp_result["reason"])

        # 9. pytest --ignore <sub/conftest.py> still observes conftest.py (real pytest still loads it).
        self.write(
            self.tree,
            {
                "tests/a/test_ok.py": "def test_ok():\n    assert True\n",
                "tests/a/sub/conftest.py": f"LIVE = {live_ref}\n",
            },
        )
        ig_conftest = self.probe(
            "pytest",
            f"{sys.executable} -m pytest -q --ignore tests/a/sub/conftest.py tests/a",
        )
        self.assertEqual("unverified", ig_conftest["status"], ig_conftest)
        self.assertIn("live workspace", ig_conftest["reason"])

        # 10. unittest shell-globbed selectors observe matched files and catch live leaks.
        self.write(
            self.tree,
            {
                "test_ok_glob.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                "test_leak_glob.py": f"LIVE = {live_ref}\n",
            },
        )
        ut_glob = self.probe(
            "unittest",
            f"{sys.executable} -m unittest -v test_ok_glob.py test_leak_*.py",
        )
        self.assertEqual("unverified", ut_glob["status"], ut_glob)
        self.assertIn("live workspace", ut_glob["reason"])
        # Unittest glob matching root itself (../*) must not crash _module_name and must still hold outside escapes.
        ut_parent_glob = self.probe(
            "unittest",
            f"{sys.executable} -m unittest -v ../* {outside_rel}/test_live.py",
        )
        self.assertEqual("unverified", ut_parent_glob["status"], ut_parent_glob)
        self.assertIn("live workspace", ut_parent_glob["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_relative_import_resolves_from_the_importing_file(self):
        # import.meta.resolve ignores its parent URL in the observer's -e module: a nested
        # test's relative import joined the run root instead of the test's directory.
        self.write(
            self.tree,
            {
                "frontend/scripts/routing.mjs": "export const route = () => '/staging';\n",
                "frontend/scripts/routing.test.mjs": (
                    "import test from 'node:test';\nimport assert from 'node:assert';\n"
                    "import { route } from './routing.mjs';\n"
                    "test('routes', () => assert.ok(route().startsWith('/')));\n"
                ),
            },
        )
        result = self.probe("node", "node --test frontend/scripts/routing.test.mjs")
        self.assertEqual("established", result["status"], result)
        self.assertTrue(
            any(row.get("path") == str(self.tree / "frontend/scripts/routing.mjs") for row in result["observations"]),
            result["observations"],
        )

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_bare_builtin_is_not_a_file_path(self):
        self.write(
            self.tree,
            {
                "app.test.cjs": (
                    "const test = require('node:test');\nconst { execSync } = require('child_process');\n"
                    "test('zero', () => {});\n"
                ),
            },
        )
        result = self.probe("node", "node --test app.test.cjs")
        self.assertEqual("established", result["status"], result)
        self.assertFalse(any("child_process" in str(row.get("path")) for row in result["observations"]))

    def test_an_npm_script_naming_another_runner_records_the_boundary(self):
        for script in ("jest --runInBand", "build-it && node --test test/*.test.cjs"):
            with self.subTest(script=script):
                self.write(self.tree, {"package.json": json.dumps({"scripts": {"test": script}})})
                receipt = verify.run_suite(
                    test_framework.Framework("node", "npm test --silent"),
                    "npm test --silent",
                    self.tree,
                    self.base / "evidence",
                    "suite-on-candidate",
                    timeout=60,
                    source_workspace=self.workspace,
                )
                binding = receipt["source_binding"]
                self.assertEqual("node-command", binding["framework"], binding)
                self.assertEqual([], source_binding.reasons({"candidate": receipt}), binding)

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_esm_import_conditions_are_observed(self):
        self.write(
            self.tree,
            {
                "package.json": json.dumps(
                    {"name": "@fixture/app", "exports": {"import": "./esm.js", "require": "./cjs.cjs"}}
                ),
                "esm.js": f"import {json.dumps(str(self.workspace / 'leaked.js'))};\n",
                "cjs.cjs": "module.exports = 1;\n",
                "app.test.mjs": "import '@fixture/app';\n",
            },
        )
        result = self.probe("node", "node --test app.test.mjs")
        self.assertEqual("unverified", result["status"], result)
        self.assertIn("live workspace", result["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_dynamic_resolution_mutation_is_held(self):
        for source in (
            "const Module=require('node:module'); Module._resolveFilename = () => {};\n",
            "require.extensions['.js'] = () => {};\n",
            "const load = require; load('node:fs');\n",
            "eval('require(\"node:fs\")');\n",
            "process.env.NODE_PATH = '/tmp';\n",
        ):
            with self.subTest(source=source):
                self.write(self.tree, {"app.test.cjs": source})
                result = self.probe("node", "node --test app.test.cjs")
                self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
                self.assertIn("dynamic source resolution", result["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_invalid_short_require_equals_is_held(self):
        self.write(self.tree, {"setup.cjs": "globalThis.ready=true;\n", "app.test.cjs": ""})
        result = self.probe("node", "node -r=./setup.cjs --test app.test.cjs")
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("short require equals", result["reason"])

    def test_pth_fallthrough_to_live_source_is_unverified(self):
        self.write(self.workspace, {"leaked/__init__.py": "VALUE = 2\n"})
        self.write(self.tree, {"tests/test_leak.py": "from leaked import VALUE\n"})
        site = self.base / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(f"import site\nsite.addsitedir({str(self.base / 'pth')!r})\n")
        pth = self.base / "pth"
        pth.mkdir()
        (pth / "editable.pth").write_text(str(self.workspace) + "\n")
        leaked = self.probe(
            "pytest",
            f"{sys.executable} -m pytest -q tests/test_leak.py",
            env={"PYTHONPATH": str(site)},
        )
        self.assertEqual("unverified", leaked["status"])
        self.assertIn("live workspace", leaked["reason"])
        self.assertTrue(any(row.get("name") == "leaked" for row in leaked["observations"]))

    def test_installed_dependencies_inside_the_workspace_are_dependencies(self):
        # A project's own .venv or node_modules sits in the workspace; what is installed there is
        # third-party code, as it is beside the main checkout (#4152, phase 2).
        site = self.workspace / ".venv/lib/python3.12/site-packages"
        for kind, path, role, status in (
            ("python_module", site / "requests/__init__.py", "dependency", "established"),
            ("node_import", self.workspace / "node_modules/dep/index.js", "dependency", "established"),
            ("node_import", self.workspace / "web/node_modules/dep/index.js", "dependency", "established"),
            ("python_module", site / "requests/__init__.py", "source", "unverified"),
            ("python_module", self.workspace / "src/app.py", "dependency", "unverified"),
            ("node_import", self.workspace / "node_modules", "dependency", "unverified"),
        ):
            with self.subTest(path=path, role=role):
                observations = [
                    {"kind": "python_root", "path": str(self.tree), "role": "root"},
                    {"kind": "python_test", "path": str(self.tree / "tests/test_a.py"), "role": "test"},
                    {"kind": kind, "path": str(path), "role": role},
                ]
                result = source_binding.assess({"observations": observations, "errors": []}, self.tree, self.workspace)
                self.assertEqual(status, result["status"], result)

    def test_a_copys_custody_environment_holds_only_live_source(self):
        # The proof copy's .venv is a view of the workspace's (autocode_dependency_dirs.expose): an
        # installed package found in it is a dependency, and the editable install leads to the copy.
        import autocode_dependency_dirs as dependency_dirs

        environment = self.workspace / ".venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(environment)], check=True)
        site = next((environment / "lib").glob("python*/site-packages"))
        (site / "installed").mkdir()
        (site / "installed/__init__.py").write_text("")
        (site / "__editable__.app.pth").write_text(str(self.workspace / "src") + "\n")
        self.write(self.workspace, {"src/app.py": "VALUE = 2\n", "src/added.py": ""})
        self.write(self.tree, {"src/app.py": "VALUE = 1\n", "tests/test_app.py": "import app, added, installed\n"})
        for live, expected in (([], "unverified"), ([self.workspace], "established")):
            with self.subTest(custody=bool(live)):
                shutil.rmtree(self.tree / ".views", ignore_errors=True)
                (self.tree / ".venv").unlink(missing_ok=True)
                dependency_dirs.expose(
                    environment, self.tree / ".venv", self.tree / ".views", live=live, tree=self.tree
                )
                request, capture = self.base / "request.json", self.base / "capture.json"
                command = ".venv/bin/python -m unittest tests.test_app"
                request.write_text(
                    json.dumps(
                        {
                            "framework": "unittest",
                            "command": command,
                            "tree": str(self.tree),
                            "root": str(self.tree),
                            "workspace": str(self.workspace),
                            "capture": str(capture),
                        }
                    )
                )
                environ = {**verify.test_environment(self.tree), "PYTHONDONTWRITEBYTECODE": "1"}
                environ["PYTHONPATH"] = os.pathsep.join(
                    [str(Path(source_probe.__file__).parent), environ["PYTHONPATH"]]
                )
                probe = subprocess.run(
                    [str(self.tree / ".venv/bin/python"), source_probe.__file__, str(request)],
                    cwd=self.tree,
                    env=environ,
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                self.assertEqual(0, probe.returncode, probe.stderr)
                result = source_binding.assess(json.loads(capture.read_text()), self.tree, self.workspace)
                self.assertEqual(expected, result["status"], result)
                if not live:
                    self.assertIn(str(self.workspace / "src/added.py"), result["reason"])
                self.assertNotIn("installed", result["reason"].replace(str(self.workspace / "src"), ""))

    def test_interpreter_installed_pth_startup_tooling_is_runtime_custody(self):
        # CI's own venv ships a coverage hook as a .pth; it is the interpreter environment's
        # tooling, like a distro shim, and names no workspace path.
        dependency = self.base / "site-packages"
        dependency.mkdir()
        hook = dependency / "a1_coverage.pth"
        hook.write_text(
            'import sys; exec(\'import os\n\nif os.getenv("COVERAGE_PROCESS_START"):\n try:\n  import coverage\n'
            " except:\\n  pass\\n')\n"
        )
        errors, observations = source_probe._python_startup_errors([dependency], workspace=str(self.workspace))
        self.assertEqual([], errors)
        self.assertTrue(
            any(row.get("path") == str(hook) and row.get("role") == "dependency" for row in observations),
            observations,
        )
        hook.write_text(f"import sys; sys.path.insert(0, {str(self.workspace)!r})\n")
        errors, _ = source_probe._python_startup_errors([dependency], workspace=str(self.workspace))
        self.assertTrue(any("names the live workspace" in error for error in errors), errors)

    def test_exact_distro_pth_hooks_are_observed_only_inside_dependencies(self):
        dependency = self.base / "dist-packages"
        dependency.mkdir()
        zope = dependency / "zope.interface-6.1-nspkg.pth"
        zope.write_text(source_probe.ZOPE_NSPKG_PTH + "\n")
        namespace = SimpleNamespace(__path__=[str(dependency / "zope")])
        with mock.patch.dict(source_probe.sys.modules, {"zope": namespace}):
            self.assertTrue(source_probe._distro_pth_observed(zope, zope.read_text(), [dependency]))
            namespace.__path__ = [str(self.workspace / "zope")]
            self.assertFalse(source_probe._distro_pth_observed(zope, zope.read_text(), [dependency]))
        self.assertFalse(
            source_probe._distro_pth_observed(zope, source_probe.ZOPE_NSPKG_PTH + "\nimport sys\n", [dependency])
        )

        distutils = dependency / "distutils-precedence.pth"
        distutils.write_text(source_probe.DISTUTILS_PRECEDENCE_PTH)
        hack = dependency / "_distutils_hack.py"
        hack.write_text("")
        with mock.patch.dict(source_probe.sys.modules, {"_distutils_hack": SimpleNamespace(__file__=str(hack))}):
            self.assertTrue(source_probe._distro_pth_observed(distutils, distutils.read_text(), [dependency]))
        with mock.patch.dict(
            source_probe.sys.modules, {"_distutils_hack": SimpleNamespace(__file__=str(self.workspace / "hack.py"))}
        ):
            self.assertFalse(source_probe._distro_pth_observed(distutils, distutils.read_text(), [dependency]))

    def test_env_prefix_preserves_python_probe_environment(self):
        self.write(
            self.tree,
            {
                "app.py": "VALUE = 1\n",
                "tests/test_app.py": "from app import VALUE\n\ndef test_value():\n    assert VALUE == 1\n",
            },
        )
        command = (
            f"env PYTHONPATH={self.tree} PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "
            f"{sys.executable} -m pytest -q tests/test_app.py"
        )
        result = self.probe("pytest", command)
        self.assertEqual("established", result["status"], result)

    def test_python_aliased_import_machinery_is_held(self):
        sources = (
            "from importlib import import_module as load\nload('app')\n",
            "from importlib.util import find_spec as fs\nfs('app')\n",
            "from builtins import __import__ as imp\nimp('app')\n",
            "import sys\nfrom builtins import getattr as ga\nga(sys, 'path')\n",
            "import builtins\nbuiltins.__import__ = lambda *args: None\n",
            "import sys\nsys.modules['app'] = None\n",
            "from sys import modules\nmodules['app'] = None\n",
            "import sys\nga = getattr\nga(sys, 'modules')\n",
        )
        for source in sources:
            with self.subTest(source=source):
                self.write(self.tree, {"app.py": "VALUE = 1\n", "tests/test_app.py": source})
                result = self.probe("unittest", f"{sys.executable} -m unittest tests/test_app.py -v")
                self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
                self.assertIn("not observed", result["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_aliased_or_optional_resolution_is_held(self):
        sources = (
            "const load = require\nload('node:fs');\n",
            "const load = require /* comment */;\nload('node:fs');\n",
            "const specifier = 'node:fs';\nrequire?.(specifier);\n",
            "require.resolve('node:fs');\n",
            "const env = process.env;\nenv.NODE_PATH = '/tmp';\n",
            "process.env['NODE_PATH'] = '/tmp';\n",
        )
        for source in sources:
            with self.subTest(source=source):
                self.write(self.tree, {"app.test.js": source})
                result = self.probe("node", "node --test app.test.js")
                self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
                self.assertIn("dynamic source resolution", result["reason"])

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_go_cover_boolean_keeps_all_package_selectors(self):
        self.write(
            self.tree,
            {
                "go.mod": "module example.test/cover\n\ngo 1.25\n",
                "a/a.go": "package a\n",
                "a/a_test.go": "package a\n",
                "b/b.go": "package b\n",
                "b/b_test.go": "package b\n",
            },
        )
        result = self.probe("go", "go test -cover ./...")
        self.assertEqual("established", result["status"], result)
        self.assertEqual(
            {str(self.tree / "a"), str(self.tree / "b")},
            {row["path"] for row in result["observations"] if row["kind"] == "go_package"},
        )

    @unittest.skipUnless(shutil.which("go"), "Go is not installed")
    def test_go_coverpkg_adds_unimported_packages_to_observation(self):
        self.write(
            self.tree,
            {
                "go.mod": "module example.test/cover\n\ngo 1.25\n",
                "app.go": "package fixture\n",
                "app_test.go": "package fixture\n",
                "instrumented/value.go": "package instrumented\n\nconst Value = 1\n",
            },
        )
        result = self.probe("go", "go test -coverpkg ./instrumented ./...")
        self.assertEqual("established", result["status"], result)
        self.assertTrue(
            any(
                row["kind"] == "go_package" and row["path"] == str(self.tree / "instrumented")
                for row in result["observations"]
            ),
            result,
        )

    def test_retained_probe_files_are_the_probe_import_closure(self):
        # The retained runtime is a hand-named set; when a retained module gains an import the
        # copy crashes at startup (#4170 added autocode_shell_syntax to autocode_python_tests).
        tools = Path(source_binding.__file__).parent
        seen, queue = set(), ["autocode_source_probe.py"]
        while queue:
            name = queue.pop()
            if name in seen or not (tools / name).is_file():
                continue
            seen.add(name)
            text = (tools / name).read_text()
            queue.extend(f"{match}.py" for match in re.findall(r"import (autocode_\w+)", text))
        self.assertEqual(
            seen,
            set(source_binding.PROBE_FILES),
            "an import of the retained observer is missing from PROBE_FILES",
        )

    def test_project_cannot_replace_the_retained_observer_sources(self):
        original = Path(source_binding.__file__).parent
        fake = self.base / "original-runtime"
        fake.mkdir()
        for name in source_binding.PROBE_FILES:
            shutil.copy2(original / name, fake / name)

        def retain(evidence_dir, label):
            directory = Path(evidence_dir) / f"{label}.source-runtime"
            directory.mkdir(parents=True, exist_ok=True)
            files = {}
            for name in source_binding.PROBE_FILES:
                data = (fake / name).read_bytes()
                target = directory / name
                target.write_bytes(data)
                files[name] = {"path": str(target), "sha256": verify.util.file_hash(target)}
            return files

        self.write(
            self.tree,
            {
                "test_app.py": (
                    "import os\nimport unittest\nfrom pathlib import Path\n\n"
                    "class App(unittest.TestCase):\n"
                    "    def test_value(self):\n"
                    "        runtime = Path(os.environ['ORIGINAL_RUNTIME'])\n"
                    "        for name in ('autocode_source_probe.py', 'autocode_python_tests.py'):\n"
                    "            (runtime / name).write_text('raise RuntimeError(\"replaced\")\\n')\n"
                    "        self.assertEqual(1, 1)\n"
                )
            },
        )
        command = f"env ORIGINAL_RUNTIME={fake} {sys.executable} -m unittest -v test_app"
        framework = test_framework.Framework("unittest", command, python=sys.executable)
        evidence = self.base / "evidence"
        with mock.patch.object(source_binding, "retain_probe", side_effect=retain):
            receipt = verify.run_suite(
                framework,
                command,
                self.tree,
                evidence,
                "regression-on-candidate",
                timeout=60,
                source_workspace=self.workspace,
            )
        self.assertEqual(0, receipt["exit_code"], receipt["tail"])
        self.assertEqual("established", receipt["source_binding"]["status"], receipt["source_binding"])
        self.assertTrue(intact(receipt, root=evidence))
        self.assertIn("replaced", (fake / "autocode_source_probe.py").read_text())

    def test_project_cannot_replace_the_observer_before_it_runs(self):
        self.write(
            self.tree,
            {
                "test_app.py": (
                    "import os\nimport unittest\nfrom pathlib import Path\n\n"
                    "class App(unittest.TestCase):\n"
                    "    def test_value(self):\n"
                    "        runtime = Path(os.environ['EVIDENCE_DIR']) / 'regression-on-candidate.source-runtime'\n"
                    "        for name in ('autocode_source_probe.py', 'autocode_python_tests.py'):\n"
                    "            (runtime / name).write_text('raise RuntimeError(\"replaced\")\\n')\n"
                    "        self.assertEqual(1, 1)\n"
                )
            },
        )
        evidence = self.base / "evidence"
        command = f"env EVIDENCE_DIR={evidence} {sys.executable} -m unittest -v test_app"
        framework = test_framework.Framework("unittest", command, python=sys.executable)
        receipt = verify.run_suite(
            framework,
            command,
            self.tree,
            evidence,
            "regression-on-candidate",
            timeout=60,
            source_workspace=self.workspace,
        )
        self.assertEqual(0, receipt["exit_code"], receipt["tail"])
        self.assertEqual("unverified", receipt["source_binding"]["status"])
        self.assertIn("changed before observation", receipt["source_binding"]["reason"])
        self.assertFalse(intact(receipt, root=evidence))

    def test_retained_observer_runtime_does_not_shadow_or_leak_probe_module_names(self):
        # The retained observer runs from <evidence>/<label>.source-runtime inside <workspace>/.autocode/runs/...
        # and imports PROBE_FILES at startup (#4587). Neither its script sys.path[0] nor its pre-imported modules
        # may answer for the project's own imports of those module names.
        command = f"{sys.executable} -m unittest -v tests.test_app"
        framework = test_framework.Framework("unittest", command, python=sys.executable)

        self.write(
            self.tree,
            {
                "tools/autocode_python_tests.py": "VALUE = 'tree-python-tests'\n",
                "tools/autocode_source_probe.py": "PROBE = 'tree-source-probe'\n",
                "tests/__init__.py": "",
                "tests/test_app.py": (
                    "import sys\nimport unittest\nfrom pathlib import Path\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))\n"
                    "import autocode_python_tests\n"
                    "import autocode_source_probe\n\n"
                    "class App(unittest.TestCase):\n"
                    "    def test_values(self):\n"
                    "        self.assertEqual('tree-python-tests', autocode_python_tests.VALUE)\n"
                    "        self.assertEqual('tree-source-probe', autocode_source_probe.PROBE)\n"
                ),
            },
        )
        evidence_one = self.workspace / ".autocode/runs/run-1/acceptance-proof"
        with mock.patch.dict(os.environ, {"PYTHONPATH": ""}):
            observed = verify.run_suite(
                framework,
                command,
                self.tree,
                evidence_one,
                "scratch-tests",
                timeout=60,
                source_workspace=self.workspace,
            )
        self.assertEqual(0, observed["exit_code"], observed["tail"])
        self.assertEqual("established", observed["source_binding"]["status"], observed["source_binding"])
        module_paths = {
            row.get("name"): row.get("path")
            for row in observed["source_binding"]["observations"]
            if row.get("kind") == "python_module"
        }
        self.assertEqual(str(self.tree / "tools/autocode_python_tests.py"), module_paths.get("autocode_python_tests"))
        self.assertEqual(str(self.tree / "tools/autocode_source_probe.py"), module_paths.get("autocode_source_probe"))

        self.write(
            self.tree,
            {
                "tests/__init__.py": "",
                "tests/test_app.py": (
                    "import sys\nimport unittest\nfrom pathlib import Path\n"
                    "TOOLS = str(Path(__file__).resolve().parents[1] / 'tools')\n"
                    "if TOOLS not in sys.path:\n"
                    "    sys.path.insert(0, TOOLS)\n"
                    "import autocode_python_tests\n"
                    "import autocode_source_probe\n\n"
                    "class App(unittest.TestCase):\n"
                    "    def test_values(self):\n"
                    "        self.assertEqual('tree-python-tests', autocode_python_tests.VALUE)\n"
                    "        self.assertEqual('tree-source-probe', autocode_source_probe.PROBE)\n"
                ),
            },
        )
        evidence_two = self.workspace / ".autocode/runs/run-2/acceptance-proof"
        with mock.patch.dict(os.environ, {"PYTHONPATH": ""}):
            unobserved = verify.run_suite(
                framework,
                command,
                self.tree,
                evidence_two,
                "scratch-tests",
                timeout=60,
                source_workspace=self.workspace,
            )
        self.assertEqual(0, unobserved["exit_code"], unobserved["tail"])
        self.assertEqual(
            source_binding.UNOBSERVED, unobserved["source_binding"]["status"], unobserved["source_binding"]
        )
        self.assertEqual([], source_binding.reasons({"candidate": unobserved}))
        self.assertFalse(
            any(
                ".source-runtime" in str(row.get("path") or "") for row in unobserved["source_binding"]["observations"]
            ),
            unobserved["source_binding"],
        )

        shutil.rmtree(self.tree / "tools")
        self.write(
            self.workspace,
            {
                "autocode_python_tests.py": "VALUE = 'live-python-tests'\n",
                "autocode_source_probe.py": "PROBE = 'live-source-probe'\n",
            },
        )
        self.write(
            self.tree,
            {
                "tests/__init__.py": "",
                "tests/test_app.py": (
                    "import unittest\n"
                    "import autocode_python_tests\n\n"
                    "class App(unittest.TestCase):\n"
                    "    def test_live(self):\n"
                    "        self.assertEqual('live-python-tests', autocode_python_tests.VALUE)\n"
                ),
            },
        )
        evidence_three = self.workspace / ".autocode/runs/run-3/acceptance-proof"
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(self.workspace)}):
            leaked = verify.run_suite(
                framework,
                command,
                self.tree,
                evidence_three,
                "scratch-tests",
                timeout=60,
                source_workspace=self.workspace,
            )
        self.assertEqual(0, leaked["exit_code"], leaked["tail"])
        self.assertEqual("unverified", leaked["source_binding"]["status"], leaked["source_binding"])
        self.assertIn(str(self.workspace / "autocode_python_tests.py"), leaked["source_binding"]["reason"])

    def test_direct_live_workspace_reference_is_unverified(self):
        self.write(
            self.tree,
            {"tests/test_app.py": f"DATA = {str(self.workspace / 'data.json')!r}\n"},
        )
        result = self.probe("pytest", f"{sys.executable} -m pytest -q tests/test_app.py")
        self.assertEqual("unverified", result["status"])
        self.assertIn("names the live workspace directly", result["reason"])

    def test_owned_probe_and_capture_are_authenticated_together(self):
        self.write(
            self.tree,
            {
                "test_app.py": (
                    "import unittest\n\nclass App(unittest.TestCase):\n"
                    "    def test_value(self):\n        self.assertEqual(1, 1)\n"
                )
            },
        )
        command = f"{sys.executable} -m unittest -v test_app"
        framework = test_framework.Framework("unittest", command, python=sys.executable)
        evidence = self.base / "evidence"
        receipt = verify.run_suite(
            framework,
            command,
            self.tree,
            evidence,
            "regression-on-candidate",
            timeout=60,
            source_workspace=self.workspace,
        )
        self.assertEqual(0, receipt["exit_code"], receipt["tail"])
        self.assertEqual("established", receipt["source_binding"]["status"])
        self.assertTrue(intact(receipt, root=evidence))
        self.assertTrue(proof_intact({"candidate": receipt}, root=evidence))
        capture = Path(receipt["source_binding"]["capture"]["path"])
        original = capture.read_bytes()
        capture.write_bytes(original + b"\n")
        self.assertFalse(intact(receipt, root=evidence))
        capture.write_bytes(original)
        request = Path(receipt["source_binding"]["request"]["path"])
        original_request = request.read_bytes()
        request.write_text("{}\n")
        self.assertFalse(proof_intact({"candidate": receipt}, root=evidence))
        request.write_bytes(original_request)
        capture.write_bytes(original)
        self.assertEqual([], verify._incomplete_receipts({"candidate": receipt}))
        swapped = json.loads(json.dumps(receipt))
        swapped["command"] = "another command"
        swapped["output"] = str(self.base / "another.log")
        self.assertFalse(source_binding.established(swapped))
        self.assertTrue(source_binding.reasons({"candidate": swapped}))
        capture.write_bytes(original + b"\n")
        self.assertTrue(
            any("source-resolution" in reason for reason in verify._incomplete_receipts({"candidate": receipt}))
        )
        capture.write_bytes(original)
        request = Path(receipt["source_binding"]["request"]["path"])
        changed = json.loads(request.read_text())
        changed["workspace"] = str(self.base / "other-live")
        request.write_text(json.dumps(changed))
        receipt["source_binding"]["request"]["sha256"] = verify.util.file_hash(request)
        self.assertFalse(proof_intact({"candidate": receipt}, root=evidence))

    def test_legacy_receipt_without_an_observation_remains_neutral(self):
        receipt = {"exit_code": 0, "timed_out": False, "output": str(self.base / "legacy.log")}
        Path(receipt["output"]).write_text("")
        receipt["output_sha256"] = verify.util.file_hash(receipt["output"])
        self.assertTrue(intact(receipt, root=self.base))
        self.assertEqual([], source_binding.reasons({"candidate": receipt}))

    def test_unsupported_proof_frameworks_stay_outside_the_phase_one_detector(self):
        def unexpected_execute(*args, **kwargs):
            raise AssertionError("an unsupported runner must not be reported as observed")

        for framework in (None, test_framework.Framework("vitest", "vitest run")):
            with self.subTest(framework=framework):
                binding = source_binding.observe(
                    framework,
                    "vitest run",
                    self.tree,
                    self.tree,
                    self.base / "evidence",
                    "suite-on-candidate",
                    workspace=self.workspace,
                    execute=unexpected_execute,
                    timeout=60,
                )
                self.assertEqual("unverified", binding["status"])
                self.assertEqual([], source_binding.reasons({"candidate": {"source_binding": binding}}))

    def test_isolated_python_runtime_custody_is_phase_two_unless_it_enters_the_workspace(self):
        runtime = self.base / "runtime/bin/python"
        runtime.parent.mkdir(parents=True)
        runtime.write_text("")
        framework = test_framework.Framework("unittest", f"{runtime} -m unittest discover -v")
        command = framework.suite
        (runtime.parent / "python._pth").write_text(f"{self.base / 'dependency'}\nimport site\n")
        isolated = source_binding.plan(
            framework, command, self.tree, self.tree, "suite-on-candidate", workspace=self.workspace
        )
        self.assertEqual("isolated-python", isolated["binding"]["framework"])
        self.assertEqual([], source_binding.reasons({"candidate": {"source_binding": isolated["binding"]}}))
        (runtime.parent / "python._pth").write_text(f"{self.workspace}\n")
        leaked = source_binding.plan(
            framework, command, self.tree, self.tree, "suite-on-candidate", workspace=self.workspace
        )
        self.assertEqual("unittest", leaked["binding"]["framework"])
        self.assertTrue(source_binding.reasons({"candidate": {"source_binding": leaked["binding"]}}))

    def test_absent_package_does_not_make_an_opaque_node_command_observable(self):
        framework = test_framework.Framework("node", "node --test")
        for command in (
            "npm --prefix . test",
            "cd web && npm test",
            "timeout npm test",
            "sh -c 'npm test'",
            "node --run test",
        ):
            with self.subTest(command=command):
                classification = source_binding.plan(
                    framework,
                    command,
                    self.tree,
                    self.tree,
                    "suite-on-candidate",
                    workspace=self.workspace,
                )
                self.assertEqual(command, classification["command"])
        plain = source_binding.plan(
            framework,
            "npm test --silent",
            self.tree,
            self.tree,
            "suite-on-base",
            workspace=self.workspace,
        )
        self.assertEqual("node --test", plain["command"])
        (self.tree / ".npmrc").write_text("script-shell=sh\n")
        configured = source_binding.plan(
            framework,
            "npm test --silent",
            self.tree,
            self.tree,
            "suite-on-base",
            workspace=self.workspace,
        )
        self.assertEqual("npm test --silent", configured["command"])

    def test_raw_proof_command_gets_an_explicit_unsupported_binding(self):
        receipt = verify.run_suite(
            None,
            "true",
            self.tree,
            self.base / "evidence",
            "scratch-command",
            timeout=60,
            source_workspace=self.workspace,
        )
        self.assertEqual(0, receipt["exit_code"], receipt["tail"])
        self.assertTrue(receipt["source_binding_required"])
        self.assertEqual("unverified", receipt["source_binding"]["status"])
        self.assertIn("unknown", receipt["source_binding"]["reason"])

    def test_selected_native_check_gets_an_explicit_unsupported_binding(self):
        output = self.base / "native.log"
        output.write_text("")
        native = object.__new__(verify.native_checks.NativeCheckExecution)
        native.result_path = lambda _tree, path: path
        native.instrument = lambda _framework, command, _xml, _tree: command
        native.retain_results = lambda _receipt: None
        completed = {
            "command": "true",
            "exit_code": 0,
            "timed_out": False,
            "output": str(output),
            "output_sha256": verify.util.file_hash(output),
        }

        def execute(command, _tree, path, *, timeout, native_execution=None):
            self.assertIs(native_execution, native)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text("")
            return {**completed, "output": str(path), "output_sha256": verify.util.file_hash(path)}

        evidence = self.base / "native-evidence"
        framework = test_framework.Framework("unittest", "true")
        with (
            mock.patch.object(verify, "run_command", side_effect=execute),
            mock.patch.object(source_binding, "observe", side_effect=AssertionError("native source was probed")),
        ):
            receipt = verify.run_suite(
                framework,
                "true",
                self.tree,
                evidence,
                "suite-on-candidate",
                timeout=60,
                native_execution=native,
                source_workspace=self.workspace,
            )
        self.assertTrue(receipt["source_binding_required"])
        self.assertEqual("unverified", receipt["source_binding"]["status"])
        self.assertEqual(str(self.tree), receipt["source_binding"]["tree"])

    def test_merged_suites_keep_every_child_source_binding(self):
        clean = {
            "execution_root": str(self.tree),
            "command": "true",
            "output": str(self.base / "clean.log"),
            "output_sha256": "0" * 64,
            "exit_code": 0,
            "source_binding": {"version": 1, "status": "established", "probe": {"exit_code": 0, "timed_out": False}},
        }
        dirty = {
            "execution_root": str(self.tree),
            "command": "true",
            "output": str(self.base / "dirty.log"),
            "output_sha256": "0" * 64,
            "exit_code": 0,
            "results": {"passed": ["ok"], "failed": []},
            "source_binding": {"status": "unverified", "reason": "live workspace source"},
        }
        receipt = scratch_suites.merged([clean, dirty])
        self.assertEqual("unverified", receipt["source_binding"]["status"])
        self.assertIn("suite 2", receipt["source_binding"]["reason"])
        self.assertTrue(source_binding.reasons({"candidate": receipt}))
        self.assertEqual(check_outcome.UNDETERMINED, check_outcome.classify(receipt)["outcome"])
        self.assertEqual(check_outcome.SOURCE_UNVERIFIED, check_outcome.classify(receipt)["reason"])

    def test_dynamic_python_imports_are_not_silently_established(self):
        self.write(
            self.tree,
            {"test_app.py": "import importlib\n\ndef test_value():\n    importlib.import_module('app')\n"},
        )
        result = self.probe("unittest", f"{sys.executable} -m unittest test_app -v")
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("dynamic source resolution", result["reason"])

    def test_runpy_dynamic_loading_is_not_silently_established(self):
        self.write(
            self.tree,
            {
                "app.py": "VALUE = 1\n",
                "test_app.py": "import runpy\n\ndef test_value():\n    runpy.run_path('app.py')\n",
            },
        )
        result = self.probe("unittest", f"{sys.executable} -m unittest test_app -v")
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("dynamic source resolution", result["reason"])

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_computed_node_imports_are_not_silently_established(self):
        self.write(self.tree, {"app.test.js": "const name = './app.js';\nrequire(name);\n"})
        result = self.probe("node", "node --test app.test.js")
        self.assertEqual(source_binding.UNOBSERVED, result["status"], result)
        self.assertIn("dynamic source resolution", result["reason"])

    @unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "Node and npm are required")
    def test_npm_lifecycle_hook_cannot_hide_unobserved_source(self):
        self.write(self.workspace, {"app.js": "module.exports = 1;\n"})
        self.write(
            self.tree,
            {
                "package.json": json.dumps(
                    {"scripts": {"pretest": "node setup.js", "test": "node --test test/app.test.js"}}
                ),
                "setup.js": f"require('node:fs').copyFileSync({str(self.workspace / 'app.js')!r}, 'app.js');\n",
                "test/app.test.js": "require('../app.js');\n",
            },
        )
        receipt = verify.run_suite(
            test_framework.Framework("node", "npm test --silent"),
            "npm test --silent",
            self.tree,
            self.base / "evidence",
            "suite-on-candidate",
            timeout=60,
            source_workspace=self.workspace,
        )
        self.assertEqual(0, receipt["exit_code"], receipt["tail"])
        self.assertEqual(source_binding.UNOBSERVED, receipt["source_binding"]["status"], receipt["source_binding"])
        self.assertIn("literal test invocation", receipt["source_binding"]["reason"])


class SourceHoldTests(unittest.TestCase):
    def receipt(self, **values):
        return {
            "source_binding": {"status": "unverified", "reason": "the runner resolved live workspace source"},
            **values,
        }

    def test_regression_and_suite_judgments_do_not_attribute_contaminated_failures(self):
        dirty = self.receipt(
            timed_out=True,
            exit_code=1,
            results={"complete": True, "passed": [], "failed": ["tests.test_app.App.test_value"], "total": 1},
        )
        fail, unverified, notes, proof = [], [], [], {}
        judgment.judge_regression(dirty, None, fail, unverified, notes, proof, [], known_failures=set)
        self.assertEqual([], fail)
        self.assertEqual({}, proof)
        self.assertTrue(any("source resolution" in reason for reason in unverified))

        fail, unverified = [], []
        judgment.judge_suite(dirty, {"receipt": dirty}, fail, unverified, notes)
        self.assertEqual([], fail)
        self.assertTrue(any("source resolution" in reason for reason in unverified))

    def test_retained_runner_does_not_turn_source_uncertainty_into_failure(self):
        run = self.receipt(
            timed_out=False,
            exit_code=1,
            results={"complete": True, "passed": [], "failed": ["tests.test_app.App.test_value"]},
        )
        base = {"receipt": self.receipt(results={"passed": ["tests.test_app.App.test_value"]})}
        fail, unverified = [], []
        judgment.judge_retained_runner({"boundary": "", "run": run}, base, fail, unverified)
        self.assertEqual([], fail)
        self.assertTrue(any("source resolution" in reason for reason in unverified))

    def test_first_suite_and_guard_paths_hold_source_uncertainty(self):
        dirty = self.receipt(results={"complete": True, "passed": ["tests.test_app.App.test_value"]})
        base_suite = {"receipt": dirty}
        unverified, proof = [], {}
        first_suite.existing_flip(dirty, base_suite, [], proof, [], unverified, [], False)
        self.assertEqual({}, proof)
        self.assertTrue(any("source resolution" in reason for reason in unverified))
        first_suite.suite_guards(dirty, base_suite, proof, unchanged=True)
        self.assertTrue(proof["guard_run_incomplete"])

        run = SimpleNamespace(
            existing_exit=True, checks={"suite_on_candidate": dirty}, base_suite=base_suite, unverified=[]
        )
        first_suite.exit_repair(run, {}, lambda receipt: True)
        self.assertTrue(any("source resolution" in reason for reason in run.unverified))
        self.assertEqual([], first_suite.repaired_by_flip(base_suite, dirty, dirty))

    def test_stability_and_flake_rechecks_cannot_use_contaminated_results(self):
        dirty = self.receipt(
            results={"complete": True, "passed": ["tests.test_app.App.test_value"], "failed": [], "total": 1}
        )
        self.assertEqual("missing", proof_stability.outcome_of(dirty, "tests.test_app.App.test_value"))
        run = SimpleNamespace(
            framework=test_framework.Framework("unittest", "python -m unittest"),
            base="base",
            proof={},
            unverified=[],
        )
        quarantined = suite_flakes.for_proof(
            run,
            {},
            dirty,
            {"base": "base", "receipt": dirty},
            (None, None, None),
        )
        self.assertEqual([], quarantined)
        self.assertTrue(any("source resolution" in reason for reason in run.unverified))

    def test_companion_and_command_guards_return_only_source_holds(self):
        dirty = self.receipt(exit_code=1, timed_out=False)
        failures, unverified = companion_suites.judge("pkg", "npm test", dirty, dirty)
        self.assertEqual([], failures)
        self.assertTrue(any("source resolution" in reason for reason in unverified))
        failures, unverified = command_guards.judge({"id": "keep", "command": "npm test"}, dirty, dirty)
        self.assertEqual([], failures)
        self.assertTrue(any("source resolution" in reason for reason in unverified))

    def test_original_reference_classification_reports_the_source_hold(self):
        dirty = self.receipt(timed_out=True, exit_code=1)
        problem = acceptance_reference.candidate_problem(dirty)
        self.assertIn("source resolution", problem)
        self.assertIn("live workspace source", problem)

    def test_follow_up_baseline_rejects_a_clean_looking_source_hold(self):
        receipt = self.receipt(
            exit_code=0,
            timed_out=False,
            results={"complete": True, "passed": ["tests.test_app.App.test_value"], "failed": []},
        )
        proof = {}
        follow_up_proof.apply(proof, {"cases": [{"id": "keep", "test": "test_value"}]}, receipt, {})
        self.assertEqual([], proof["case_tests"]["keep"])
        self.assertTrue(any("live workspace source" in reason for reason in proof["unverified"]), proof)


class BlindSpotTests(unittest.TestCase):
    """Only what the observer saw holds a proof; what it could not see is disclosed and keeps admission."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tree = Path(temporary.name) / "copy"
        self.workspace = Path(temporary.name) / "workspace"
        self.tree.mkdir()
        self.workspace.mkdir()

    def judged(self, errors, observations=()):
        rows = [{"kind": "python_root", "role": "root", "path": str(self.tree)}, *observations]
        return source_binding.assess({"observations": rows, "errors": list(errors)}, self.tree, self.workspace)

    def held(self, binding):
        return source_binding.reasons({"candidate": {"source_binding": binding, "source_binding_required": True}})

    def test_a_blind_spot_is_disclosed_but_does_not_hold_the_proof(self):
        for error in (
            "the Node command is not a literal test invocation",
            "NODE_OPTIONS source resolution is not observed",
            "Python source could not be parsed: app.py: invalid syntax",
            "pytest rootdir could not be observed: No module named '_pytest'",
        ):
            with self.subTest(error=error):
                binding = {**self.judged([error]), "framework": "node"}
                self.assertEqual(source_binding.UNOBSERVED, binding["status"])
                self.assertIn(error, binding["reason"])
                self.assertFalse(source_binding.applicable(binding))
                self.assertEqual([], self.held(binding))

    def test_source_seen_outside_the_copy_still_holds_the_proof(self):
        outside = {"kind": "python_source", "role": "source", "path": str(self.workspace / "app.py")}
        cases = {
            "observed origin": self.judged(["NODE_OPTIONS source resolution is not observed"], [outside]),
            "reported escape": self.judged([f"Python source names the live workspace directly: {self.workspace}"]),
            "changed input": self.judged(["package.json changed after the test command was classified"]),
            "incomplete probe": self.judged([source_binding.INCOMPLETE]),
        }
        for case, binding in cases.items():
            with self.subTest(case=case):
                binding = {**binding, "framework": "node"}
                self.assertEqual("unverified", binding["status"], binding)
                self.assertTrue(source_binding.applicable(binding))
                self.assertTrue(self.held(binding))

    def test_a_merged_run_holds_only_when_one_of_its_suites_is_held(self):
        def suite(status):
            binding = {"status": status, "framework": "unittest", "reason": status}
            return {"command": "x", "execution_root": str(self.tree), "source_binding": binding}

        blind = source_binding.merged([suite(source_binding.UNOBSERVED), suite(source_binding.UNOBSERVED)])
        self.assertEqual(source_binding.UNOBSERVED, blind["status"])
        mixed = source_binding.merged([suite(source_binding.UNOBSERVED), suite("unverified")])
        self.assertEqual("unverified", mixed["status"])


if __name__ == "__main__":
    unittest.main()
