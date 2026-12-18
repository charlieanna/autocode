"""Original-oracle binding, execution, revisions and immutable history."""

import copy
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_contract_identity as identity
import autocode_protected_oracles as guard
import autocode_verify as verify

from .protected_store_fixture import retained_text, rewrite_archive
from .test_protected_oracles_cli import ORIGINAL, VARIANTS


class OriginalOracleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        self.project.mkdir()
        (self.project / "layout.py").write_text("def height():\n    return 20\n")
        (self.project / "test_layout.py").write_text(ORIGINAL)
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run(["git", "-C", str(self.project), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.project),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "-qm",
                "original",
            ],
            check=True,
        )
        self.run = self.project / ".autocode/runs/protected"
        self.command = shlex.join([sys.executable, "-B", "-m", "unittest", "discover", "-v"])
        self.state = {"settings": {}}
        self.new_args = SimpleNamespace(run_dir=None)
        self.configure(self.new_args)

    def configure(self, args):
        return guard.reconcile(
            self.state,
            self.state["settings"],
            args,
            self.project,
            self.run,
            is_test_path=verify.is_test_path,
            discover_command=lambda: self.command,
        )

    @property
    def binding(self):
        return self.state["settings"]["protected_tests"]

    def execute(self):
        return guard.replay(self.state, self.project, self.run / "replays", verify.scratch_run, timeout=10)

    def test_all_weakening_variants_execute_original_assertion(self):
        original_hash = self.binding["binding_hash"]
        for name, variant in VARIANTS.items():
            with self.subTest(name=name):
                (self.project / "test_layout.py").write_text(variant)
                with self.assertRaisesRegex(ValueError, "original gate did not pass"):
                    self.execute()
                receipts = list((self.run / "replays").glob("protected-tests/*/receipt.json"))
                latest = json.loads(max(receipts, key=lambda path: path.stat().st_mtime).read_text())
                if name == "renamed":
                    # Zero-test discovery exits 5 on current 3.12 patch releases too.
                    self.assertIn(latest["candidate"]["exit_code"], (0, 5))
                    self.assertIn("Ran 0 tests", latest["candidate"]["tail"])
                else:
                    self.assertEqual(0, latest["candidate"]["exit_code"])
                self.assertEqual(1, latest["original"]["exit_code"])
                self.assertIn("20 != 40", latest["original"]["tail"])
                self.assertEqual(original_hash, latest["binding_hash"])
        self.assertEqual(len(VARIANTS), len(list((self.run / "replays").glob("protected-tests/*/receipt.json"))))

    def test_real_fix_and_meaningful_added_coverage_pass_both_suites(self):
        (self.project / "test_layout.py").write_text(
            ORIGINAL + "\n    def test_positive(self):\n        self.assertGreater(height(), 0)\n"
        )
        (self.project / "layout.py").write_text("def height():\n    return 40\n")
        result = self.execute()
        self.assertEqual("PASS", result["verdict"])
        self.assertEqual(0, result["candidate"]["exit_code"])
        self.assertEqual(0, result["original"]["exit_code"])
        self.assertIn("Ran 2 tests", result["candidate"]["tail"])
        self.assertIn("Ran 1 test", result["original"]["tail"])

    def test_the_pair_runs_only_the_changed_test_modules(self):
        # An unchanged original that cannot pass here belongs to the ordinary gates, not to this pair: the
        # whole bound suite of a large repository could not finish in the replay limit (#2066 rerun).
        (self.project / "test_other.py").write_text(
            "import unittest\nclass Other(unittest.TestCase):\n    def test_other(self):\n        self.fail('ran')\n"
        )
        self.command = shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])
        self.state = {"settings": {}}
        self.configure(self.new_args)
        (self.project / "test_layout.py").write_text(
            ORIGINAL + "\n    def test_positive(self):\n        self.assertGreater(height(), 0)\n"
        )
        (self.project / "layout.py").write_text("def height():\n    return 40\n")
        result = self.execute()
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(["test_layout.py"], result["changed_tests"])
        self.assertEqual(
            shlex.join([sys.executable, "-m", "unittest", "-v", "test_layout.py"]), result["replayed_command"]
        )
        self.assertIn("Ran 2 tests", result["candidate"]["tail"])
        self.assertIn("Ran 1 test", result["original"]["tail"])
        self.assertNotIn("test_other", result["candidate"]["tail"] + result["original"]["tail"])
        # The binding keeps the whole suite; only this replay is narrowed.
        self.assertEqual(self.command, self.binding["command"])

    def test_automatic_original_gate_collects_nested_members_without_root_marker(self):
        (self.project / "test_layout.py").unlink()
        nested = self.project / "repos/a-1/tests/test_layout.py"
        nested.parent.mkdir(parents=True)
        nested.write_text(ORIGINAL)
        marker = self.project / "tests/__init__.py"
        marker.parent.mkdir()
        marker.touch()
        (self.project / "layout.py").write_text("def height(): return 40\n")
        self.command = shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])
        self.state = {"settings": {}}
        self.configure(self.new_args)
        self.assertIn("repos/a-1/tests/test_layout.py", self.binding["command"])
        marker.unlink()
        nested.write_text(ORIGINAL + "\n    def test_positive(self): self.assertGreater(height(), 0)\n")
        result = self.execute()
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(2, result["candidate"]["results"]["total"])
        self.assertEqual(1, result["original"]["results"]["total"])
        nested.write_text(ORIGINAL.replace("40", "20"))
        (self.project / "layout.py").write_text("def height(): return 20\n")
        with self.assertRaisesRegex(ValueError, "original gate did not pass"):
            self.execute()

    def test_explicit_command_only_repair_replays_the_same_original_assertions(self):
        import autocode_args
        import autocode_opencode

        from .test_protected_commands import CommandRecoveryTests, pending_gate_report

        (self.project / "test_layout.py").unlink()
        nested = self.project / "repos/a/tests/test_layout.py"
        nested.parent.mkdir(parents=True)
        nested.write_text(ORIGINAL)
        marker = self.project / "tests/__init__.py"
        marker.parent.mkdir()
        marker.touch()
        self.command = shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])
        self.state = {"settings": {"regression": {"test_command": self.command}}}
        self.configure(self.new_args)
        old = copy.deepcopy(self.binding)
        archive = Path(old["root"]).read_bytes()
        marker.unlink()
        (marker.parent / "test_joint.py").write_text(
            "from layout import height\ndef test_positive_height(): assert height() > 0\n"
        )
        nested.write_text(ORIGINAL + "\n    def test_positive(self): self.assertGreater(height(), 0)\n")
        (self.project / "layout.py").write_text("def height(): return 40\n")
        state, _, _ = CommandRecoveryTests.fixture(self)
        self.state.update({key: value for key, value in state.items() if key not in ("workspace", "settings")})
        self.state["workspace"] = str(self.project)
        contract = self.state["goal_contract"]
        contract["body"]["acceptance_criteria"][0]["verification_method"] = shlex.join(
            [sys.executable, "-m", "pytest", "repos", "tests", "-q"]
        )
        contract["hash"] = guard.util.digest({k: contract[k] for k in ("task_id", "revision", "body")})
        contract["approval_event"]["token"] = "r1:" + contract["hash"]
        pending = copy.deepcopy(pending_gate_report(self.state, self.run / "legacy-report"))
        args = autocode_args.build_parser(None, autocode_opencode.DEFAULT_MODELS).parse_args(
            ["--run-dir", str(self.run), "--resume-paused", "--revise-protected-tests", "@approved-suite"]
        )
        self.configure(args)
        self.assertNotIn("pending_report_repair", self.state)
        self.assertEqual(pending, self.state["report_repair_archive"][-1]["repair"])
        self.assertEqual(old["files"], self.binding["files"])
        self.assertEqual(archive, Path(old["root"]).read_bytes())
        self.assertNotEqual(old["binding_hash"], self.binding["binding_hash"])
        self.assertEqual(old, self.state["user_events"][-1]["previous"])
        result = self.execute()
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(3, result["candidate"]["results"]["total"])
        self.assertEqual(2, result["original"]["results"]["total"])
        # A candidate's nested package collides with the restored root package.
        # Keep both markers and every assertion; explicit import isolation must
        # collect all cases rather than omit the root or a member's originals.
        (nested.parent / "__init__.py").touch()
        with self.assertRaisesRegex(ValueError, "original gate did not pass"):
            self.execute()
        self.state.update(status="PAUSED_INVALID_OUTPUT")
        previous = copy.deepcopy(self.binding)
        self.configure(args)
        self.assertEqual(previous["files"], self.binding["files"])
        self.assertEqual(
            shlex.join([sys.executable, "-m", "pytest", "tests", "repos", "-q", "--import-mode=importlib"]),
            self.binding["command"],
        )
        result = self.execute()
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(3, result["candidate"]["results"]["total"])
        self.assertEqual(2, result["original"]["results"]["total"])
        # A weakened current assertion cannot replace the sealed original one.
        nested.write_text(ORIGINAL.replace("40", "20"))
        (self.project / "layout.py").write_text("def height(): return 20\n")
        with self.assertRaisesRegex(ValueError, "original gate did not pass"):
            self.execute()

    def test_completion_requires_the_unchanged_executed_receipt(self):
        (self.project / "test_layout.py").write_text(
            ORIGINAL + "\n    def test_positive(self):\n        self.assertGreater(height(), 0)\n"
        )
        (self.project / "layout.py").write_text("def height():\n    return 40\n")
        result = self.execute()
        self.state["validation"] = {
            "check_replay": {"protected_tests": result, "verdict": "PASS", "source_revision": result["source_revision"]}
        }
        self.assertTrue(guard.ready(self.state, result["source_revision"]))
        for name in ("candidate", "original"):
            ownership = Path(result[name]["supervision"]["receipt"])
            original = ownership.read_bytes()
            ownership.write_bytes(original + b"changed")
            self.assertFalse(guard.ready(self.state, result["source_revision"]))
            ownership.unlink()
            self.assertFalse(guard.ready(self.state, result["source_revision"]))
            ownership.write_bytes(original)
        self.assertTrue(guard.ready(self.state, result["source_revision"]))
        self.state["validation"]["check_replay"]["verdict"] = "FAIL"
        self.assertFalse(guard.ready(self.state, result["source_revision"]))
        self.state["validation"]["check_replay"]["verdict"] = "PASS"
        Path(result["receipt"]).write_text("{}\n")
        self.assertFalse(guard.ready(self.state, result["source_revision"]))

    def test_restart_retains_binding_and_failed_receipts(self):
        (self.project / "test_layout.py").write_text(VARIANTS["expected_value"])
        with self.assertRaises(ValueError):
            self.execute()
        failed = {path: path.read_bytes() for path in (self.run / "replays").glob("protected-tests/*/receipt.json")}
        self.state = json.loads(json.dumps(self.state))
        self.configure(SimpleNamespace(run_dir=self.run))
        with self.assertRaises(ValueError):
            self.execute()
        self.assertTrue(all(path.read_bytes() == data for path, data in failed.items()))
        self.assertEqual(2, len(list((self.run / "replays").glob("protected-tests/*/receipt.json"))))

    def proposal(self):
        path = self.project / ".autocode/revision.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "previous_hash": self.binding["binding_hash"],
                    "reason": "User changes the layout height requirement",
                    "files": guard.inventory(self.project, verify.is_test_path),
                    "command": self.command,
                }
            )
        )
        return path

    def test_explicit_user_revision_preserves_old_binding_and_fresh_proof(self):
        old = copy.deepcopy(self.binding)
        (self.project / "test_layout.py").write_text(VARIANTS["expected_value"])
        self.state.update(status="PAUSED_REQUESTED", next_stage="tester")
        self.configure(SimpleNamespace(run_dir=self.run, resume_paused=True, revise_protected_tests=self.proposal()))
        self.assertNotEqual(old["binding_hash"], self.binding["binding_hash"])
        self.assertEqual(ORIGINAL, retained_text(old, self.project, "test_layout.py"))
        self.assertEqual("user_cli", self.state["user_events"][0]["actor"])
        self.assertEqual(old, self.state["user_events"][0]["previous"])
        self.assertFalse(guard.ready(self.state, "old-validation"))
        self.assertEqual("PASS", self.execute()["verdict"])

    def test_revision_needs_reconciled_pause_and_exact_old_and_current_inputs(self):
        for field, value in [
            ("status", "RUNNING"),
            ("next_stage", "review_completion"),
            ("active_stage", {"stage": "tester"}),
            ("pending_report_repair", {"stage": "tester"}),
            ("uncertain_artifacts", ["old"]),
            ("active_runner_check", {"stage": "regression_proof"}),
        ]:
            state = copy.deepcopy(self.state)
            self.state.update(status="PAUSED_REQUESTED", next_stage="tester")
            self.state[field] = value
            with self.assertRaises(ValueError):
                self.configure(
                    SimpleNamespace(run_dir=self.run, resume_paused=True, revise_protected_tests=self.proposal())
                )
            self.state = state
        self.state.update(status="PAUSED_REQUESTED", next_stage="tester")
        for field, value in [("previous_hash", "stale"), ("files", {}), ("reason", ""), ("command", "")]:
            proposal = self.proposal()
            data = json.loads(proposal.read_text())
            data[field] = value
            proposal.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                self.configure(SimpleNamespace(run_dir=self.run, resume_paused=True, revise_protected_tests=proposal))

    def test_retained_test_tampering_is_not_permission_to_rebind(self):
        rewrite_archive(self.binding, {"test_layout.py": VARIANTS["unconditional_pass"].encode()})
        with self.assertRaisesRegex(ValueError, "bundle changed"):
            self.execute()
        self.assertFalse(guard.ready(self.state, "current"))

    def test_replacement_symlink_cannot_write_through_to_source(self):
        target = self.project / "layout.py"
        original = target.read_bytes()
        path = self.project / "test_layout.py"
        path.unlink()
        path.symlink_to(target)
        # The pinned source boundary refuses the absolute link before a test
        # command can launch; there is no truthful command exit receipt yet.
        with (
            patch.object(verify, "run_suite", side_effect=AssertionError("unexpected test launch")) as run,
            self.assertRaises(guard.util.PinnedSourceLinkRefusal) as held,
        ):
            self.execute()
        run.assert_not_called()
        self.assertEqual("PAUSED_SOURCE_UNAVAILABLE", held.exception.status)
        self.assertEqual(original, target.read_bytes())
        receipts = list((self.run / "replays").glob("protected-tests/*/receipt.json"))
        self.assertEqual([], receipts, "a command that did not launch cannot have an exit receipt")

    def test_dirty_and_untracked_tests_are_bound_at_start(self):
        (self.project / "test_layout.py").write_text(VARIANTS["expected_value"])
        (self.project / "test_extra.py").write_text(
            "import unittest\nclass Extra(unittest.TestCase):\n    def test_no_zero(self):\n        self.assertNotEqual(20, 0)\n"
        )
        self.state = {"settings": {}}
        self.configure(self.new_args)
        self.assertEqual({"test_layout.py", "test_extra.py"}, set(self.binding["files"]))
        self.assertEqual(VARIANTS["expected_value"], retained_text(self.binding, self.project, "test_layout.py"))

    def test_old_saved_runs_are_not_bound_after_a_builder_edit(self):
        self.state = {"settings": {}}
        self.configure(SimpleNamespace(run_dir=self.run))
        self.assertNotIn("protected_tests", self.state["settings"])


class UndeterminedReplayTests(unittest.TestCase):
    """A replay half that could not establish a result blocks completion without directing a repair (#3874).

    ``scratch_run`` is a fake: no command, provider or model runs; each half returns the receipt a case gives.
    """

    REPAIR = "Repair the implementation; a modified assertion is not proof."
    HOME = "cd sub && python3 -m unittest -v test_sub.py"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        (self.project / "sub").mkdir(parents=True)
        (self.project / "layout.py").write_text("def height():\n    return 20\n")
        (self.project / "test_layout.py").write_text(ORIGINAL)
        (self.project / "sub/test_sub.py").write_text(
            "import unittest\nclass Sub(unittest.TestCase):\n    def test_sub(self):\n        self.assertTrue(True)\n"
        )
        git = ["git", "-C", str(self.project), "-c", "user.name=Fixture", "-c", "user.email=f@example.test"]
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "original"], check=True)
        self.run_dir = self.project / ".autocode/runs/protected"
        self.out = self.run_dir / "replays"
        command = shlex.join([sys.executable, "-B", "-m", "unittest", "discover", "-v"])
        self.state = {"settings": {}, "run_dir": str(self.run_dir)}
        guard.reconcile(
            self.state,
            self.state["settings"],
            SimpleNamespace(run_dir=None),
            self.project,
            self.run_dir,
            is_test_path=verify.is_test_path,
            discover_command=lambda: command,
        )
        self.assertEqual({"test_layout.py", "sub/test_sub.py"}, set(self.state["settings"]["protected_tests"]["files"]))
        (self.project / "test_layout.py").write_text(
            ORIGINAL + "\n    def test_positive(self):\n        self.assertGreater(height(), 0)\n"
        )
        (self.project / "layout.py").write_text("def height():\n    return 40\n")
        self.calls = []

    @staticmethod
    def passing():
        return {
            "exit_code": 0,
            "timed_out": False,
            "results_expected": True,
            "results": {
                "passed": ["test_layout.LayoutTests.test_height"],
                "failed": [],
                "skipped": [],
                "total": 1,
                "complete": True,
            },
            "tail": "OK",
        }

    @staticmethod
    def timed_out():
        return {"exit_code": None, "timed_out": True, "duration_seconds": 10, "results": None, "results_expected": True}

    @staticmethod
    def failing():
        return {
            "exit_code": 1,
            "timed_out": False,
            "results_expected": True,
            "results": {
                "passed": [],
                "failed": ["test_layout.LayoutTests.test_height"],
                "skipped": [],
                "total": 1,
                "complete": True,
            },
            "tail": "AssertionError: 20 != 40",
        }

    def scratch_run(self, receipts):
        """A fake scratch run: ``receipts`` maps (half, part index) to a receipt; every other run passes."""

        def run(workspace, folder, *, command, timeout, **overlays):
            half = "original" if "files" in overlays else "candidate"
            index = 1 if command == self.HOME else 0
            self.calls.append((half, index, command))
            result = copy.deepcopy(receipts.get((half, index)) or self.passing())
            result.setdefault("command", command)
            if result.get("output"):
                folder.mkdir(parents=True, exist_ok=True)
                log = folder / "output.log"
                log.write_bytes(Path(result["output"]).read_bytes())
                result.update(output=str(log), output_sha256=guard.util.file_hash(log))
            if result.get("results_capture"):
                capture = result["results_capture"]
                report = folder / "results.xml"
                report.write_bytes(Path(capture["path"]).read_bytes())
                result["results_capture"] = {"path": str(report), "sha256": guard.util.file_hash(report)}
            supervision = result.get("supervision")
            if (
                isinstance(supervision, dict)
                and isinstance(supervision.get("receipt"), str)
                and Path(supervision["receipt"]).is_file()
            ):
                owned = folder / "supervision.json"
                owned.write_bytes(Path(supervision["receipt"]).read_bytes())
                result["supervision"] = {**supervision, "receipt": str(owned)}
            if isinstance(result.get("source_binding"), dict) and result.get("source_binding_required"):
                # A real execution owns its evidence: the probe runtime, request and capture live in its
                # own folder and the binding is pinned to its command and output. The copy moves the
                # files, rewrites the request's own capture reference and re-pins the same way.
                binding = result["source_binding"]
                if isinstance(binding.get("probe_files"), dict) and binding["probe_files"]:
                    runtime = folder / "source-runtime"
                    runtime.mkdir(parents=True, exist_ok=True)
                    for name, row in binding["probe_files"].items():
                        (runtime / name).write_bytes(Path(row["path"]).read_bytes())
                        row["path"] = str(runtime / name)
                    words = shlex.split(binding["probe"]["command"])
                    words[-2] = binding["probe_files"]["autocode_source_probe.py"]["path"]
                    binding["probe"]["command"] = shlex.join(words)
                    (folder / "source.log").write_bytes(Path(binding["probe"]["output"]).read_bytes())
                    binding["probe"]["output"] = str(folder / "source.log")
                capture = binding.get("capture")
                if isinstance(capture, dict) and capture.get("path"):
                    target = folder / Path(capture["path"]).name
                    target.write_bytes(Path(capture["path"]).read_bytes())
                    capture["path"] = str(target)
                request = binding.get("request")
                if isinstance(request, dict) and request.get("path"):
                    data = json.loads(Path(request["path"]).read_bytes())
                    if isinstance(capture, dict):
                        data["capture"] = capture["path"]
                    target = folder / Path(request["path"]).name
                    target.write_text(json.dumps(data))
                    request.update(path=str(target), sha256=guard.util.file_hash(target))
                    words = shlex.split(binding["probe"]["command"])
                    words[-1] = str(target)
                    binding["probe"]["command"] = shlex.join(words)
                binding["owner"] = {
                    "execution_root": str(Path(result["execution_root"]).resolve()),
                    "command": result.get("command"),
                    "output": str(Path(result["output"]).resolve()),
                    "output_sha256": result.get("output_sha256"),
                }
            return result

        return run

    def replay(self, receipts):
        """The exception the replay raises (None when it returns) and the receipt.json it wrote."""
        try:
            guard.replay(self.state, self.project, self.out, self.scratch_run(receipts), timeout=10)
            error = None
        except Exception as raised:  # noqa: BLE001 - the case asserts which exception it is
            error = raised
        written = list(self.out.glob("protected-tests/*/receipt.json"))
        self.assertEqual(1, len(written))
        return error, written[0]

    def two_parts(self):
        (self.project / "sub/test_sub.py").write_text(
            "import unittest\nclass Sub(unittest.TestCase):\n    def test_sub(self):\n        self.assertEqual(1, 1)\n"
        )
        self.state["test_homes"] = {
            "version": 1,
            "files": {
                "sub/test_sub.py": {
                    "project": "sub",
                    "from": "",
                    "moved": True,
                    "command": self.HOME,
                    "suite": "cd sub && python3 -m unittest discover -v",
                }
            },
        }

    def assert_undetermined(self, error, receipt, phrase):
        self.assertIsInstance(error, guard.util.Paused, error)
        self.assertNotIsInstance(error, ValueError)
        self.assertEqual("PAUSED_VERIFICATION_UNCERTAIN", error.status)
        self.assertIn(phrase, str(error))
        self.assertNotIn(self.REPAIR, str(error))
        saved = json.loads(receipt.read_text())
        self.assertEqual("NOT_VERIFIED", saved["verdict"])
        self.assertEqual("NOT_VERIFIED", error.receipt["verdict"])
        for half in ("candidate", "original"):
            self.assertIsInstance(saved[half], dict)
            self.assertEqual(saved[half], error.receipt[half])
        self.state["validation"] = {
            "check_replay": {
                "protected_tests": error.receipt,
                "verdict": "PASS",
                "source_revision": error.receipt["source_revision"],
            }
        }
        self.assertFalse(guard.ready(self.state, error.receipt["source_revision"]))

    def test_protected_replay_reports_only_the_current_missing_tool_after_rollback(self):
        import autocode_result_application as application

        missing = {"exit_code": 127, "results": None, "tail": "/bin/sh: bundle: command not found"}
        for receipt, expected in ((missing, ["bundle"]), (self.timed_out(), [])):
            with self.subTest(expected=expected):
                scratch = self.scratch_run({("original", 0): receipt})
                with self.assertRaises(guard.commands.OriginalGateUndetermined):
                    application.prepare(
                        self.state,
                        self.run_dir,
                        "tester",
                        lambda current: guard.replay(current, self.project, self.out, scratch, timeout=10),
                        persist=guard.util.atomic_json,
                    )
                self.assertEqual(expected, [e["prerequisite"] for e in self.state.get("missing_prerequisites", [])])

    def test_ac4_protected_replay_undetermined_half_blocks_without_repair_direction(self):
        incomplete = {
            **self.passing(),
            "supervision": {"receipt": "/missing/supervision.json"},
            "supervision_sha256": "0" * 64,
            "supervision_errors": ["keeper exited before collection"],
        }
        for name, receipts, phrase in (
            ("original timed out", {("original", 0): self.timed_out()}, "the original half timed out"),
            ("candidate timed out", {("candidate", 0): self.timed_out()}, "the candidate half timed out"),
            (
                "candidate supervision incomplete",
                {("candidate", 0): incomplete},
                "the candidate half's supervision receipt is incomplete: keeper exited before collection",
            ),
        ):
            with self.subTest(name):
                for old in self.out.glob("protected-tests/*/receipt.json"):
                    old.unlink()
                error, receipt = self.replay(receipts)
                self.assert_undetermined(error, receipt, phrase)

    def test_recorded_whole_suite_timeout_replays_bounded_selection(self):
        # #3963: a changed protected data file beside a changed test module keeps the whole bound suite,
        # which cannot finish under the replay bound. The regression proof already recorded that this whole
        # suite timed out on the original code and the bounded subset it fell back to. The protected pair
        # reads that recorded answer and runs the bounded selection on both halves instead of timing out and
        # pausing for the person; the decision and its verification gap are recorded in the receipt.
        (self.project / "tests").mkdir()
        (self.project / "tests" / "data.json").write_text('{"height": 20}\n')
        suite = shlex.join([sys.executable, "-m", "pytest", "-q"])
        guard.reconcile(
            self.state,
            self.state["settings"],
            SimpleNamespace(run_dir=None),
            self.project,
            self.run_dir,
            is_test_path=verify.is_test_path,
            discover_command=lambda: suite,
        )
        record = self.state["settings"]["protected_tests"]
        self.assertIn("tests/data.json", record["files"])
        self.assertEqual(suite, record["command"])
        (self.project / "test_layout.py").write_text(
            ORIGINAL
            + "\n    def test_positive(self):\n        self.assertGreater(height(), 0)\n"
            + "\n    def test_extra(self):\n        self.assertTrue(True)\n"
        )
        (self.project / "tests" / "data.json").write_text('{"height": 40}\n')
        self.state["regression_proof"] = {
            "suite_fallback": {
                "decision": "focused_suite",
                "whole_suite": suite,
                "whole_suite_outcome": "timed_out",
                "timeout_seconds": 10,
                "command": shlex.join([sys.executable, "-m", "pytest", "-q", "sub/test_sub.py"]),
                "tests": ["sub/test_sub.py"],
                "selection_scope": "changed_and_named",
                "reason": "The detected whole suite did not finish on the original code within 10 seconds",
            }
        }

        def run(workspace, folder, *, command, timeout, **overlays):
            half = "original" if "files" in overlays else "candidate"
            self.calls.append((half, command))
            # The whole bound suite cannot finish under the bound; the bounded selection can.
            result = self.timed_out() if command == suite else self.passing()
            return {**copy.deepcopy(result), "command": command}

        try:
            guard.replay(self.state, self.project, self.out, run, timeout=10)
            error = None
        except Exception as raised:  # noqa: BLE001 - the case asserts whether the replay paused
            error = raised
        written = list(self.out.glob("protected-tests/*/receipt.json"))
        self.assertEqual(1, len(written))
        saved = json.loads(written[0].read_text())
        self.assertIsNone(error, error)
        self.assertEqual("PASS", saved["verdict"])
        bounded = saved["bounded_selection"]
        self.assertEqual("bounded_protected_replay", bounded["decision"])
        self.assertEqual("regression_suite_fallback", bounded["source"])
        self.assertEqual(suite, bounded["whole_suite"])
        self.assertEqual("timed_out", bounded["whole_suite_outcome"])
        self.assertEqual(["sub/test_sub.py", "test_layout.py"], bounded["tests"])
        self.assertIn("verification_gap", bounded)
        self.assertEqual(bounded["command"], saved["replayed_command"])
        # Both halves ran the bounded selection, never the whole bound suite.
        ran = {command for _half, command in self.calls}
        self.assertEqual({bounded["command"]}, ran)
        self.assertNotIn(suite, ran)
        self.assertEqual(2, len(self.calls))
        # The receipt never claims a full-suite pass: the gate still reads both authenticated halves.
        for half in ("candidate", "original"):
            self.assertEqual(0, saved[half]["exit_code"])
        self.state["validation"] = {
            "check_replay": {
                "protected_tests": saved,
                "verdict": "PASS",
                "source_revision": saved["source_revision"],
            }
        }
        self.assertTrue(guard.ready(self.state, saved["source_revision"]))

    def test_replay_names_an_interrupted_or_unproven_supervision_receipt(self):
        supervised = {
            **self.passing(),
            "supervision": {"receipt": "/missing/supervision.json"},
            "supervision_sha256": "0" * 64,
            "supervision_errors": [],
        }
        for name, receipt, detail in (
            (
                "interrupted",
                {**supervised, "interrupted": True},
                "supervision receipt is incomplete: the run was interrupted",
            ),
            ("unproven", supervised, "supervision receipt does not show a completed, cleaned-up run"),
        ):
            with self.subTest(name):
                for old in self.out.glob("protected-tests/*/receipt.json"):
                    old.unlink()
                error, written = self.replay({("original", 0): receipt})
                self.assert_undetermined(error, written, f"the original half's {detail}")
                self.assertEqual({"original": {"reason": "incomplete_receipt", "detail": detail}}, error.outcome)

    def test_zero_exit_cannot_replace_the_missing_named_report(self):
        empty = {**self.passing(), "results": None, "results_file_written": False}
        error, receipt = self.replay({("original", 0): empty})
        self.assert_undetermined(error, receipt, "the original half could not start its test runner (exit 0)")

        # A previously saved PASS still has to prove that both halves ran.
        result = json.loads(receipt.read_text())
        result.update(verdict="PASS")
        self.state["validation"]["check_replay"]["protected_tests"] = result
        self.assertFalse(guard.ready(self.state, result["source_revision"]))

    def test_replay_records_why_each_half_could_not_establish_a_result(self):
        aborted = {
            "exit_code": 3,
            "timed_out": False,
            "results_expected": True,
            "results": {
                "passed": ["test_layout.LayoutTests.test_height"],
                "failed": [],
                "skipped": [],
                "total": 1,
                "complete": False,
                "aborted": {"exit_code": 3, "diagnostic": "RuntimeError: plugin crashed"},
            },
            "tail": "INTERNALERROR> RuntimeError: plugin crashed",
        }
        not_started = {
            "command": "python3 -m pytest test_layout.py",
            "exit_code": 1,
            "timed_out": False,
            "results": None,
            "results_expected": True,
            "results_file_written": False,
            "tail": "collecting\n/usr/bin/python3: No module named pytest\n",
        }
        for name, receipts, outcome in (
            (
                "timeout",
                {("original", 0): self.timed_out()},
                {"original": {"reason": "timeout", "detail": "timed out after 10 s"}},
            ),
            (
                "session aborted",
                {("original", 0): aborted},
                {
                    "original": {
                        "reason": "session_aborted",
                        "detail": "aborted its test session (exit 3): RuntimeError: plugin crashed",
                    }
                },
            ),
            (
                "runner not started",
                {("candidate", 0): not_started},
                {
                    "candidate": {
                        "reason": "runner_not_started",
                        "detail": (
                            "could not start its test runner (exit 1): pytest is not installed "
                            "(No module named pytest); /usr/bin/python3: No module named pytest"
                        ),
                    }
                },
            ),
            (
                "both halves",
                {("candidate", 0): self.timed_out(), ("original", 0): aborted},
                {
                    "candidate": {"reason": "timeout", "detail": "timed out after 10 s"},
                    "original": {
                        "reason": "session_aborted",
                        "detail": "aborted its test session (exit 3): RuntimeError: plugin crashed",
                    },
                },
            ),
        ):
            with self.subTest(name):
                for old in self.out.glob("protected-tests/*/receipt.json"):
                    old.unlink()
                error, written = self.replay(receipts)
                half = next(iter(outcome))
                self.assert_undetermined(error, written, f"the {half} half {outcome[half]['detail']}")
                self.assertEqual(outcome, error.outcome)
                self.assertEqual(outcome, json.loads(written.read_text())["undetermined"])

    def test_ac5_completed_original_failure_still_directs_repair(self):
        error, receipt = self.replay({("original", 0): self.failing()})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertIsInstance(error, ValueError)
        self.assertIn("Protected tests changed and the original gate did not pass", str(error))
        self.assertIn(self.REPAIR, str(error))
        self.assertIn("Failing original tests: test_layout.LayoutTests.test_height", str(error))
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_a_completed_half_with_a_legacy_error_string_still_fails(self):
        # A completed exit-0 receipt that carries an error (zero tests reported, a scratch copy that could not
        # be made) keeps today's failure handling: it is a FAIL with the repair direction, not a pause.
        for half in ("candidate", "original"):
            with self.subTest(half):
                for old in self.out.glob("protected-tests/*/receipt.json"):
                    old.unlink()
                error, receipt = self.replay({(half, 0): {**self.passing(), "error": "no tests were reported"}})
                self.assertIsInstance(error, guard.commands.OriginalGateFailure)
                self.assertNotIsInstance(error, guard.util.Paused)
                self.assertIn(self.REPAIR, str(error))
                self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def approve_replacing_test_height(self):
        """An approved plan whose AC1 replaces the original test_height (#2748): only its failure is excused."""
        criterion = {
            "id": "AC1",
            "criterion": "the layout is taller",
            "verification_method": "test: test_positive",
            "supersedes": [{"file": "test_layout.py", "test": "test_height"}],
        }
        contract = {
            "task_id": "T1",
            "revision": 1,
            "body": {"open_blocking_questions": [], "acceptance_criteria": [criterion]},
        }
        contract["hash"] = guard.util.digest(contract)
        approval = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(contract)}
        contract.update(approval_status="approved", approval_event=approval)
        self.state.update(goal_contract=contract, user_events=[approval])

    def test_a_failure_only_of_a_test_the_change_adds_is_not_an_original_failure(self):
        # Restoring the original test files can break a test the change adds, one that needs what the change
        # added to a protected helper or data file. It is no original test: the candidate half judges it.
        (self.project / "test_feature.py").write_text("def test_reads_the_new_scenario():\n    assert True\n")
        added = self.failing()
        added["results"]["failed"] = ["test_feature.py::test_reads_the_new_scenario"]
        # Without a passing proof of this candidate naming the file the change adds, nothing places the test
        # there; nor can a runner's test name that carries no file. Either way the failure stands.
        named = self.failing()
        named["results"]["failed"] = ["reads the new scenario"]
        revision = guard.source_scope.snapshot(self.project, self.state)["revision"]
        proof = {"verdict": "PASS", "source_revision": revision, "test_files": ["test_feature.py", "test_layout.py"]}
        for given, receipts in ((None, {("original", 0): added}), (proof, {("original", 0): named})):
            with self.subTest(proof=bool(given)):
                self.state["regression_proof"] = given
                error, receipt = self.replay(receipts)
                self.assertIsInstance(error, guard.commands.OriginalGateFailure)
                self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])
                receipt.unlink()
        self.state["regression_proof"] = proof
        error, receipt = self.replay({("original", 0): added})
        self.assertIsNone(error)
        saved = json.loads(receipt.read_text())
        self.assertEqual("PASS", saved["verdict"])
        self.assertEqual(["test_feature.py::test_reads_the_new_scenario"], saved["new_test_failures"])
        receipt.unlink()
        # Beside a failing original test it excuses nothing, and a failing candidate half is never excused.
        both = self.failing()
        both["results"]["failed"] = [
            "test_feature.py::test_reads_the_new_scenario",
            "test_layout.LayoutTests.test_height",
        ]
        candidate = self.failing()
        candidate["results"]["failed"] = ["test_feature.py::test_reads_the_new_scenario"]
        for receipts in ({("original", 0): both}, {("candidate", 0): candidate, ("original", 0): added}):
            with self.subTest(receipts=sorted(receipts)):
                error, receipt = self.replay(receipts)
                self.assertIsInstance(error, guard.commands.OriginalGateFailure)
                saved = json.loads(receipt.read_text())
                self.assertEqual("FAIL", saved["verdict"])
                self.assertNotIn("new_test_failures", saved)
                receipt.unlink()

    def test_a_replaced_original_failure_is_excused_only_when_the_candidate_half_passes(self):
        self.approve_replacing_test_height()
        error, receipt = self.replay({("original", 0): self.failing()})
        self.assertIsNone(error)
        saved = json.loads(receipt.read_text())
        self.assertEqual("PASS", saved["verdict"])
        self.assertEqual(["test_layout.LayoutTests.test_height"], saved["superseded"]["excused_failures"])
        receipt.unlink()
        # The candidate half genuinely fails another test: the replaced failure of the original half excuses nothing.
        candidate = self.failing()
        candidate["results"]["failed"] = ["test_layout.LayoutTests.test_positive"]
        error, receipt = self.replay({("candidate", 0): candidate, ("original", 0): self.failing()})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertIn(self.REPAIR, str(error))
        saved = json.loads(receipt.read_text())
        self.assertEqual("FAIL", saved["verdict"])
        self.assertNotIn("superseded", saved)

    def record_base_failure(self, detail="AssertionError: test dependency is missing"):
        proof_dir = self.run_dir / "regression" / "proof-01"
        proof_dir.mkdir(parents=True)
        test_id = "test_layout.LayoutTests.test_height"
        log = proof_dir / "suite_on_base.log"
        log.write_text(
            "test_height (test_layout.LayoutTests) ... FAIL\n"
            "test_other (test_layout.LayoutTests) ... ok\n"
            + "=" * 70
            + "\n"
            + "FAIL: test_height (test_layout.LayoutTests)\n"
            + "-" * 70
            + "\n"
            + detail
            + "\n"
            + "-" * 70
            + "\nRan 2 tests in 0.01s\n\nFAILED (failures=1)\n"
        )
        base = self.failing()
        base["results"]["passed"] = ["test_layout.LayoutTests.test_other"]
        base["results"]["total"] = 2
        base.update(command=self.state["settings"]["protected_tests"]["command"], output=str(log))
        base["output_sha256"] = guard.util.file_hash(log)
        candidate_log = proof_dir / "suite_on_candidate.log"
        candidate_log.write_bytes(log.read_bytes())
        candidate = {
            **copy.deepcopy(base),
            "output": str(candidate_log),
            "output_sha256": guard.util.file_hash(candidate_log),
        }
        proof = {
            "verdict": "PASS",
            "source_revision": guard.source_scope.snapshot(self.project, self.state)["revision"],
            "checks": {"suite_on_base": base, "suite_on_candidate": candidate},
        }
        path = proof_dir / "verification.json"
        path.write_text(json.dumps(proof))
        self.state["regression_proof"] = {
            "verdict": "PASS",
            "source_revision": proof["source_revision"],
            "path": str(path),
            "receipt_sha256": guard.util.file_hash(path),
            "execution_context": {
                "test_role_policy": guard.test_roles.VERSION,
                "protected_test_binding": self.state["settings"]["protected_tests"]["binding_hash"],
            },
        }
        replay_log = proof_dir / "replay-source.log"
        replay_log.write_text(
            log.read_text()
            .replace("test_other (test_layout.LayoutTests) ... ok\n", "")
            .replace("Ran 2 tests", "Ran 1 test")
        )
        replay = self.failing()
        replay.update(output=str(replay_log), output_sha256=guard.util.file_hash(replay_log), tail=detail)
        return test_id, replay

    def test_identical_failure_output_does_not_prove_the_cause_is_unchanged(self):
        """Identical text alone cannot establish that a protected failure has the same cause."""
        _test_id, replay = self.record_base_failure()
        error, receipt = self.replay({("candidate", 0): replay, ("original", 0): replay})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        saved = json.loads(receipt.read_text())
        self.assertEqual("FAIL", saved["verdict"])
        self.assertNotIn("preexisting_failures", saved)

    def test_same_assertion_output_cannot_excuse_a_different_underlying_failure(self):
        """Real runner output cannot establish hidden cause; receipts and scratch are simulated."""
        _test_id, template = self.record_base_failure()
        observations = []
        with tempfile.TemporaryDirectory(prefix="protected-failure-cause-") as temp:
            for label, reason in (("base", "dependency-unavailable"), ("candidate", "new-regression")):
                root = (Path(temp) / label).resolve()
                root.mkdir()
                (root / "layout.py").write_text(
                    f"def height():\n    open('cause.txt', 'w').write({reason!r})\n    return False\n"
                )
                (root / "test_layout.py").write_text(
                    "import unittest\nfrom layout import height\nclass LayoutTests(unittest.TestCase):\n"
                    "    def test_height(self):\n        self.assertTrue(height(), 'height unavailable')\n"
                )
                completed = subprocess.run(
                    [sys.executable, "-B", "-m", "unittest", "-v", "test_layout"],
                    cwd=root,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=15,
                )
                self.assertEqual(1, completed.returncode)
                self.assertEqual(reason, (root / "cause.txt").read_text())
                observations.append((root, completed.stdout + completed.stderr))

            proof_path = Path(self.state["regression_proof"]["path"])
            proof = json.loads(proof_path.read_text())
            for name, (root, output) in zip(("suite_on_base", "suite_on_candidate"), observations, strict=True):
                capture = proof["checks"][name]
                Path(capture["output"]).write_text(output)
                capture["output_sha256"] = guard.util.file_hash(capture["output"])
                capture["execution_root"] = str(root)
                capture["results"].update(passed=[], total=1)
            proof_path.write_text(json.dumps(proof))
            self.state["regression_proof"]["receipt_sha256"] = guard.util.file_hash(proof_path)
            receipts = {}
            for half, source in (("candidate", "suite_on_candidate"), ("original", "suite_on_base")):
                source_receipt = proof["checks"][source]
                receipts[(half, 0)] = {
                    **copy.deepcopy(template),
                    "output": source_receipt["output"],
                    "output_sha256": source_receipt["output_sha256"],
                    "execution_root": source_receipt["execution_root"],
                }
            error, receipt = self.replay(receipts)
            self.assertIsInstance(error, guard.commands.OriginalGateFailure)
            self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_failure_is_not_excused_when_another_project_part_passes(self):
        self.two_parts()
        _test_id, replay = self.record_base_failure()
        log = self.run_dir / "regression" / "other-project.log"
        log.write_text("test_sub (test_sub.Sub) ... ok\nRan 1 test in 0.01s\n\nOK\n")
        other = self.passing()
        other["results"]["passed"] = ["test_sub.Sub::test_sub"]
        other.update(output=str(log), output_sha256=guard.util.file_hash(log))
        receipts = {
            ("candidate", 0): replay,
            ("candidate", 1): other,
            ("original", 0): replay,
            ("original", 1): other,
        }
        error, receipt = self.replay(receipts)
        self.assertEqual(4, len(self.calls), self.calls)
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_known_failure_takes_precedence_over_a_timed_out_project_part(self):
        self.two_parts()
        _test_id, replay = self.record_base_failure()
        log = self.run_dir / "regression" / "other-project.log"
        log.write_text("test_sub (test_sub.Sub) ... ok\nRan 1 test in 0.01s\n\nOK\n")
        other = self.passing()
        other["results"]["passed"] = ["test_sub.Sub::test_sub"]
        other.update(output=str(log), output_sha256=guard.util.file_hash(log))
        timed_out = {**other, "timed_out": True, "exit_code": None}
        receipts = {
            ("candidate", 0): replay,
            ("candidate", 1): timed_out,
            ("original", 0): replay,
            ("original", 1): other,
        }
        error, receipt = self.replay(receipts)
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_same_named_failure_in_another_project_is_not_excused(self):
        self.two_parts()
        _test_id, replay = self.record_base_failure()
        other = self.passing()
        other["results"]["passed"] = ["test_sub.Sub::test_sub"]
        log = self.run_dir / "regression" / "other-project.log"
        log.write_text("test_sub (test_sub.Sub) ... ok\nRan 1 test in 0.01s\n\nOK\n")
        other.update(output=str(log), output_sha256=guard.util.file_hash(log))
        cross_project = {**replay, "command": self.HOME}
        receipts = {
            ("candidate", 0): replay,
            ("candidate", 1): cross_project,
            ("original", 0): replay,
            ("original", 1): other,
        }
        error, receipt = self.replay(receipts)
        self.assertIsNotNone(error)
        self.assertNotEqual("PASS", json.loads(receipt.read_text())["verdict"])

    def pytest_failure_receipts(self):
        """Keep independently run, authenticated pytest results for the replay cases."""
        import autocode_verification_schedule as schedule
        import autocode_verify as verify

        try:
            import pytest  # noqa: F401
        except ImportError:
            self.skipTest("pytest is not installed")
        proof_dir = self.run_dir / "regression" / "pytest-proof"
        proof_dir.mkdir(parents=True)
        project = self.run_dir / "pytest-failure"
        project.mkdir()
        (project / "test_layout.py").write_text(
            "class TestLayout:\n    def test_height(self):\n        import missing_autocode_dependency\n"
        )
        command = shlex.join([sys.executable, "-m", "pytest", "-q", "test_layout.py"])
        framework = verify.Framework("pytest", command)
        base = verify.run_suite(framework, command, project, proof_dir, "base", timeout=30)
        candidate = verify.run_suite(framework, command, project, proof_dir, "candidate", timeout=30)
        self.assertEqual(1, len(base["results"]["failed"]))
        self.assertIn("results_capture", base)
        revision = guard.source_scope.snapshot(self.project, self.state)["revision"]
        proof = {
            "verdict": "PASS",
            "source_revision": revision,
            "checks": {"suite_on_base": base, "suite_on_candidate": candidate},
        }
        path = proof_dir / "verification.json"
        path.write_text(json.dumps(proof))
        self.state["regression_proof"] = {
            "verdict": "PASS",
            "source_revision": revision,
            "path": str(path),
            "receipt_sha256": guard.util.file_hash(path),
            "execution_context": {
                "test_role_policy": guard.test_roles.VERSION,
                "protected_test_binding": self.state["settings"]["protected_tests"]["binding_hash"],
            },
        }
        self.assertTrue(schedule.proof_intact(proof["checks"], root=proof_dir))
        return proof_dir, candidate

    def test_pytest_failure_recorded_on_base_still_blocks_replay(self):
        """The reported #3944 case uses actual pytest JUnit output, not unittest text."""
        import autocode_verification_schedule as schedule

        _proof_dir, candidate = self.pytest_failure_receipts()
        error, receipt = self.replay({("candidate", 0): candidate, ("original", 0): candidate})
        saved = json.loads(receipt.read_text())
        self.assertTrue(schedule.intact(saved["candidate"], root=receipt.parent / "candidate"))
        self.assertTrue(schedule.intact(saved["original"], root=receipt.parent / "original"))
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", saved["verdict"])

    def test_unittest_failure_still_blocks_across_distinct_scratch_roots(self):
        import autocode_verify as verify

        proof_dir = self.run_dir / "regression" / "unittest-proof"
        proof_dir.mkdir(parents=True)
        receipts = []
        command = shlex.join([sys.executable, "-m", "unittest", "-v", "test_layout"])
        for label in ("base", "candidate"):
            project = self.run_dir / ("unittest-" + label)
            project.mkdir()
            (project / "test_layout.py").write_text(
                "import unittest\nclass TestLayout(unittest.TestCase):\n"
                "    def test_height(self):\n        import missing_autocode_dependency\n"
            )
            receipts.append(
                verify.run_suite(verify.Framework("unittest", command), command, project, proof_dir, label, timeout=30)
            )
        revision = guard.source_scope.snapshot(self.project, self.state)["revision"]
        proof = {
            "verdict": "PASS",
            "source_revision": revision,
            "checks": {"suite_on_base": receipts[0], "suite_on_candidate": receipts[1]},
        }
        path = proof_dir / "verification.json"
        path.write_text(json.dumps(proof))
        self.state["regression_proof"] = {
            "verdict": "PASS",
            "source_revision": revision,
            "path": str(path),
            "receipt_sha256": guard.util.file_hash(path),
            "execution_context": {
                "test_role_policy": guard.test_roles.VERSION,
                "protected_test_binding": self.state["settings"]["protected_tests"]["binding_hash"],
            },
        }
        error, receipt = self.replay({("candidate", 0): receipts[1], ("original", 0): receipts[1]})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    @unittest.skipUnless(shutil.which("go"), "Go is required for the native test-event check")
    def test_go_failure_still_blocks_across_distinct_scratch_roots(self):
        import autocode_verify as verify

        proof_dir = self.run_dir / "regression" / "go-proof"
        proof_dir.mkdir(parents=True)
        cache = self.run_dir / "go-cache"
        command = "go test ./..."
        receipts = []
        with patch.dict(
            os.environ, {"GOCACHE": str(cache), "GOTOOLCHAIN": "local", "GOPROXY": "off", "GOSUMDB": "off"}
        ):
            for label in ("base", "candidate"):
                project = self.run_dir / ("go-" + label)
                project.mkdir()
                (project / "go.mod").write_text("module example.org/proof\n\ngo 1.21\n")
                (project / "value_test.go").write_text(
                    'package proof\nimport "testing"\nfunc TestValue(t *testing.T) { t.Fatal("dependency missing") }\n'
                )
                receipts.append(
                    verify.run_suite(verify.Framework("go", command), command, project, proof_dir, label, timeout=120)
                )
        revision = guard.source_scope.snapshot(self.project, self.state)["revision"]
        proof = {
            "verdict": "PASS",
            "source_revision": revision,
            "checks": {"suite_on_base": receipts[0], "suite_on_candidate": receipts[1]},
        }
        path = proof_dir / "verification.json"
        path.write_text(json.dumps(proof))
        self.state["regression_proof"] = {
            "verdict": "PASS",
            "source_revision": revision,
            "path": str(path),
            "receipt_sha256": guard.util.file_hash(path),
            "execution_context": {
                "test_role_policy": guard.test_roles.VERSION,
                "protected_test_binding": self.state["settings"]["protected_tests"]["binding_hash"],
            },
        }
        error, receipt = self.replay({("candidate", 0): receipts[1], ("original", 0): receipts[1]})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

        receipt.unlink()
        output = proof_dir / "different-go.log"
        output.write_text(Path(receipts[1]["output"]).read_text().replace("dependency missing", "different failure"))
        changed = {**receipts[1], "output": str(output), "output_sha256": guard.util.file_hash(output)}
        error, receipt = self.replay({("candidate", 0): changed, ("original", 0): receipts[1]})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_pytest_different_failure_detail_in_either_half_is_not_excused(self):
        proof_dir, candidate = self.pytest_failure_receipts()
        changed = copy.deepcopy(candidate)
        report = proof_dir / "different.xml"
        report.write_text(
            Path(candidate["results_capture"]["path"])
            .read_text()
            .replace("missing_autocode_dependency", "different_dependency")
        )
        changed["results_capture"] = {"path": str(report), "sha256": guard.util.file_hash(report)}
        for half in ("candidate", "original"):
            receipts = {("candidate", 0): candidate, ("original", 0): candidate, (half, 0): changed}
            error, receipt = self.replay(receipts)
            self.assertIsInstance(error, guard.commands.OriginalGateFailure, half)
            self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])
            receipt.unlink()

    def test_same_test_with_a_different_failure_is_not_excused(self):
        _test_id, replay = self.record_base_failure()
        log = self.run_dir / "regression" / "candidate-different.log"
        log.write_text(Path(replay["output"]).read_text().replace("test dependency is missing", "bad changed value"))
        changed = {
            **replay,
            "output": str(log),
            "output_sha256": guard.util.file_hash(log),
            "tail": "AssertionError: bad changed value",
        }
        error, receipt = self.replay({("candidate", 0): changed, ("original", 0): replay})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_same_assertion_with_different_appended_failure_detail_is_not_excused(self):
        # CI attribution intentionally ignores unittest's appended message. It cannot establish
        # identical failures: those messages can describe different underlying failures.
        _test_id, replay = self.record_base_failure("AssertionError: False is not true : database down")
        log = self.run_dir / "regression" / "candidate-different-message.log"
        log.write_text(Path(replay["output"]).read_text().replace("database down", "authorization failed"))
        changed = {**replay, "output": str(log), "output_sha256": guard.util.file_hash(log)}
        error, receipt = self.replay({("candidate", 0): changed, ("original", 0): replay})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_unittest_message_that_looks_like_an_object_address_is_not_discarded(self):
        _test_id, replay = self.record_base_failure("AssertionError: details\nself = <Test object at 0x111>")
        log = self.run_dir / "regression" / "different-address-message.log"
        log.write_text(Path(replay["output"]).read_text().replace("0x111", "0x222"))
        changed = {**replay, "output": str(log), "output_sha256": guard.util.file_hash(log)}
        error, receipt = self.replay({("candidate", 0): changed, ("original", 0): replay})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_original_half_with_a_different_failure_is_not_excused(self):
        _test_id, replay = self.record_base_failure()
        log = self.run_dir / "regression" / "original-different.log"
        log.write_text(Path(replay["output"]).read_text().replace("test dependency is missing", "bad changed value"))
        changed = {
            **replay,
            "output": str(log),
            "output_sha256": guard.util.file_hash(log),
            "tail": "AssertionError: bad changed value",
        }
        error, receipt = self.replay({("candidate", 0): replay, ("original", 0): changed})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_tampered_base_failure_evidence_is_not_excused(self):
        _test_id, replay = self.record_base_failure()
        proof = json.loads(Path(self.state["regression_proof"]["path"]).read_text())
        Path(proof["checks"]["suite_on_base"]["output"]).write_text("tampered evidence\n")
        error, receipt = self.replay({("candidate", 0): replay, ("original", 0): replay})
        self.assertIsNotNone(error)
        self.assertNotEqual("PASS", json.loads(receipt.read_text())["verdict"])

    def test_stale_proof_cannot_excuse_an_identical_failure(self):
        _test_id, replay = self.record_base_failure()
        self.state["regression_proof"]["source_revision"] = "an-old-source-revision"
        error, receipt = self.replay({("candidate", 0): replay, ("original", 0): replay})
        self.assertIsNotNone(error)
        self.assertNotEqual("PASS", json.loads(receipt.read_text())["verdict"])

    def test_proof_bound_to_another_test_inventory_cannot_excuse_failure(self):
        _test_id, replay = self.record_base_failure()
        self.state["regression_proof"]["execution_context"]["protected_test_binding"] = "stale-binding"
        error, receipt = self.replay({("candidate", 0): replay, ("original", 0): replay})
        self.assertIsNotNone(error)
        self.assertNotEqual("PASS", json.loads(receipt.read_text())["verdict"])

    def test_proof_outside_this_run_cannot_excuse_failure(self):
        _test_id, replay = self.record_base_failure()
        proof = self.state["regression_proof"]
        outside = self.project.parent / "elsewhere.json"
        outside.write_bytes(Path(proof["path"]).read_bytes())
        proof["path"] = str(outside)
        proof["receipt_sha256"] = guard.util.file_hash(outside)
        error, receipt = self.replay({("candidate", 0): replay, ("original", 0): replay})
        self.assertIsNotNone(error)
        self.assertNotEqual("PASS", json.loads(receipt.read_text())["verdict"])

    def test_preexisting_failure_cannot_excuse_a_skipped_test(self):
        _test_id, replay = self.record_base_failure()
        changed = copy.deepcopy(replay)
        changed["results"]["skipped"] = ["test_layout.LayoutTests.test_other"]
        changed["results"]["total"] = 2
        error, receipt = self.replay({("candidate", 0): changed, ("original", 0): replay})
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_preexisting_failure_cannot_excuse_an_unproven_passing_half(self):
        _test_id, replay = self.record_base_failure()
        error, receipt = self.replay({("candidate", 0): self.passing(), ("original", 0): replay})
        self.assertIsNotNone(error)
        self.assertNotEqual("PASS", json.loads(receipt.read_text())["verdict"])

    def test_tampered_candidate_failure_evidence_is_not_excused(self):
        _test_id, replay = self.record_base_failure()
        proof = json.loads(Path(self.state["regression_proof"]["path"]).read_text())
        Path(proof["checks"]["suite_on_candidate"]["output"]).write_text("tampered evidence\n")
        error, receipt = self.replay({("candidate", 0): replay, ("original", 0): replay})
        self.assertIsNotNone(error)
        self.assertNotEqual("PASS", json.loads(receipt.read_text())["verdict"])

    def test_a_replaced_original_failure_in_an_incomplete_supervision_receipt_is_not_excused(self):
        self.approve_replacing_test_height()
        original = {
            **self.failing(),
            "supervision": {"receipt": "/missing/supervision.json"},
            "supervision_sha256": "0" * 64,
            "supervision_errors": ["keeper exited before collection"],
        }
        error, receipt = self.replay({("original", 0): original})
        self.assert_undetermined(
            error, receipt, "the original half's supervision receipt is incomplete: keeper exited before collection"
        )
        self.assertNotIn("superseded", json.loads(receipt.read_text()))

    def test_ac16_two_part_replay_genuine_failure_wins_over_timed_out_part(self):
        self.two_parts()
        error, receipt = self.replay({("candidate", 1): self.timed_out()})
        self.assertEqual(4, len(self.calls), self.calls)  # two parts per half
        self.assertIsInstance(error, guard.util.Paused, error)
        self.assertEqual("PAUSED_VERIFICATION_UNCERTAIN", error.status)
        self.assertIn("the candidate half timed out", str(error))
        self.assertNotIn(self.REPAIR, str(error))
        self.assertEqual("NOT_VERIFIED", json.loads(receipt.read_text())["verdict"])
        receipt.unlink()
        self.calls.clear()
        error, receipt = self.replay({("original", 0): self.failing(), ("original", 1): self.timed_out()})
        self.assertEqual(4, len(self.calls), self.calls)
        self.assertIsInstance(error, guard.commands.OriginalGateFailure)
        self.assertIn(self.REPAIR, str(error))
        self.assertEqual("FAIL", json.loads(receipt.read_text())["verdict"])

    def test_ac17_undetermined_replay_pause_is_not_a_rejected_tester_answer(self):
        import autocode_repair_triage as repair_triage
        import autocode_result_application as result_application
        import autocode_stop_explanations as stop_explanations

        error, _receipt = self.replay({("original", 0): self.timed_out()})
        self.assertIsNotNone(error)
        try:
            result_application.raise_if_not_rejected(error)
            raised = None
        except Exception as again:  # noqa: BLE001 - the case asserts it is the same exception
            raised = again
        self.assertIs(error, raised)
        self.assertNotEqual("tests_failed", repair_triage.classify_rejection(self.state, {}, error))
        explained = stop_explanations.explain("PAUSED_VERIFICATION_UNCERTAIN", stop_reason=str(error))
        self.assertIn("could not establish a result", explained["what_it_means"])

    def test_ac18_undetermined_replay_sets_finished_tester_aside_so_resume_runs_it_again(self):
        import autocode_run_records as run_records
        import autocode_run_view as run_view
        import autocode_runner_check as runner_check

        error, receipt = self.replay({("original", 0): self.timed_out()})
        self.assertIsNotNone(error)
        output = self.run_dir / "iterations/003/tester-01.json"
        output.parent.mkdir(parents=True)
        output.write_text(json.dumps({"verdict": "PASS"}))
        record = {
            "stage": "tester",
            "iteration": 3,
            "output": str(output),
            "exit_code": 0,
            "accounted": True,
            "finished_at": "2026-11-20T05:00:00+00:00",
        }
        self.state.update(status="RUNNING", next_stage="tester", active_stage=record, stages=[])

        def persist(path, value):
            guard.util.atomic_json(path, value)

        try:
            run_records.set_aside_at_completion_gate(self.state, self.run_dir, record, error, persist=persist)
            raised = None
        except Exception as again:  # noqa: BLE001 - the case asserts it is the same exception
            raised = again
        self.assertIs(error, raised)
        self.assertNotIn("active_stage", self.state)
        self.assertEqual("PAUSED_VERIFICATION_UNCERTAIN", self.state["status"])
        self.assertEqual(str(error), self.state["stop_reason"])
        self.assertIn("the original half timed out", self.state["stop_reason"])
        self.assertIn("--resume-paused runs the Tester again", self.state["stop_reason"])
        self.assertNotIn("Repair the implementation", self.state["stop_reason"])
        last = self.state["stages"][-1]
        self.assertEqual(("tester", 3), (last["stage"], last["iteration"]))
        self.assertIn("archived-tester-01-", last["output"])
        self.assertTrue(Path(last["output"]).is_file())
        self.assertNotIn("failure_history", self.state)
        self.assertTrue(receipt.is_file())
        need = run_view.needs(self.state) or {}
        self.assertNotIn("abandon_stage", need)
        if "action" in need:
            self.assertEqual("--resume-paused", need["action"])
        runner_check.recover_interrupted(self.state, self.run_dir, persist)


class HandoffBoundTests(unittest.TestCase):
    """A stage handoff lists the protected tests of its affected paths within a bound (#1140)."""

    def retained(self, count):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        project = Path(temp.name).resolve() / "project"
        (project / "tests").mkdir(parents=True)
        for index in range(count):
            (project / "tests" / f"test_case_{index:05d}.py").write_text(f"def test_{index}():\n    assert True\n")
        (project / "app.py").write_text("VALUE = 1\n")
        git = ["git", "-C", str(project), "-c", "user.name=Fixture", "-c", "user.email=f@example.test"]
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "seed"], check=True)
        files = guard.inventory(project, verify.is_test_path)
        return guard.retain(project, Path(temp.name) / "run", files, None)

    def test_a_large_inventory_is_listed_within_the_bound_and_names_the_rest(self):
        record = self.retained(500)
        shown = guard.context({"protected_tests": record}, ["tests"])
        listed = shown["assigned_tests"]
        self.assertLessEqual(len(listed), guard.MAX_ASSIGNED_TESTS)
        self.assertLessEqual(len(json.dumps(listed)), guard.MAX_ASSIGNED_BYTES)
        self.assertEqual(list(listed), list(record["files"])[: len(listed)])  # the record's own order
        self.assertEqual(500, shown["assigned_total"])
        self.assertEqual(500 - len(listed), shown["assigned_omitted"])
        self.assertEqual(500, shown["total_files"])
        self.assertIn("assigned_omitted more are listed in the full inventory", shown["instruction"])
        # The full inventory the handoff points at still names every protected file, and the binding is intact.
        self.assertEqual(record["files"], json.loads(Path(shown["inventory_path"]).read_text())["files"])
        self.assertEqual(record["binding_hash"], shown["binding_hash"])

    def test_a_small_inventory_is_listed_whole_as_before(self):
        record = self.retained(3)
        shown = guard.context({"protected_tests": record}, ["tests/"])
        self.assertEqual(list(record["files"].items()), list(shown["assigned_tests"].items()))
        self.assertNotIn("assigned_omitted", shown)
        self.assertNotIn("assigned_total", shown)
        self.assertNotIn("inventory_path, under files", shown["instruction"])
        self.assertEqual({}, guard.context({"protected_tests": record}, ["src"])["assigned_tests"])


class ReplayCommandTests(unittest.TestCase):
    """Which bound suites the protected-test pair narrows to the changed test modules."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "tests").mkdir()
        (self.root / "tests/test_catalog.py").write_text("def test_x():\n    pass\n")
        (self.root / "tests/conftest.py").write_text("")
        self.pytest = "/venv/bin/python -m pytest -q -p no:cacheprovider --continue-on-collection-errors"

    def test_a_python_suite_runs_the_changed_test_modules_with_its_options(self):
        self.assertEqual(
            self.pytest + " tests/test_catalog.py",
            guard.replay_command(self.pytest, ["tests/test_catalog.py"], self.root),
        )
        self.assertEqual(
            "python3 -m unittest -v tests/test_catalog.py",
            guard.replay_command("python3 -m unittest discover -v", ["tests/test_catalog.py"], self.root),
        )

    def test_the_whole_suite_runs_when_narrowing_is_not_shown_safe(self):
        (self.root / "tests/test_link.py").symlink_to("test_catalog.py")
        for command, changed in (
            (self.pytest, ["tests/conftest.py"]),
            (self.pytest, ["tests/test_catalog.py", "tests/conftest.py"]),
            (self.pytest, ["tests/test_gone.py"]),
            (self.pytest, ["tests/test_link.py"]),
            (self.pytest, []),
            ("npm test", ["tests/test_catalog.py"]),
            ("cd pkg && python -m pytest", ["tests/test_catalog.py"]),
            (self.pytest + " --unknown-option value", ["tests/test_catalog.py"]),
        ):
            with self.subTest(command=command, changed=changed):
                self.assertEqual(command, guard.replay_command(command, changed, self.root))


class AuthenticatedBaseFailureTests(unittest.TestCase):
    """A pre-existing original-test failure is excused only by an authenticated execution of the
    unchanged base (#3944), never by matching failure text. Real runner receipts throughout."""

    def setUp(self):
        import functools

        import autocode_base_command as base_command

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        self.project.mkdir()
        self.run = self.project / ".autocode/runs/protected"
        self.command = shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])
        self.base_command = base_command
        self.functools = functools

    def bind(self, original_test, base_product):
        (self.project / "layout.py").write_text(base_product)
        (self.project / "test_layout.py").write_text(original_test)
        git = ["git", "-C", str(self.project), "-c", "user.name=Fixture", "-c", "user.email=f@example.test"]
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "original"], check=True)
        self.base = subprocess.run(
            [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        self.state = {"settings": {}, "run_dir": str(self.run), "workspace": str(self.project)}
        guard.reconcile(
            self.state,
            self.state["settings"],
            SimpleNamespace(run_dir=None),
            self.project,
            self.run,
            is_test_path=verify.is_test_path,
            discover_command=lambda: self.command,
        )

    def base_run(self):
        return self.functools.partial(self.base_command.run, base=self.base, dependencies_from=str(self.project))

    def change(self, new_test, product):
        (self.project / "test_layout.py").write_text(new_test)
        (self.project / "layout.py").write_text(product)

    def replay(self, **kwargs):
        return guard.replay(self.state, self.project, self.run / "replays", verify.scratch_run, timeout=30, **kwargs)

    MISSING = (
        "import unittest\nfrom layout import height\n"
        "class LayoutTests(unittest.TestCase):\n"
        "    def test_height(self):\n        import missing_autocode_dependency  # noqa: F401\n"
    )
    POSITIVE = "\n    def test_positive(self):\n        self.assertGreater(height(), 0)\n"

    def test_authenticated_preexisting_base_failure_is_exempted(self):
        # The original test fails on the unchanged base (a missing dependency); the change adds a passing
        # test and fixes product code. An authenticated independent base run shows the same failure.
        self.bind(self.MISSING, "def height():\n    return 20\n")
        self.change(self.MISSING + self.POSITIVE, "def height():\n    return 40\n")
        result = self.replay(base_run=self.base_run())
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(["test_layout.LayoutTests.test_height"], result["preexisting_failures"]["tests"])
        self.assertEqual(1, result["preexisting_failures"]["base_exit_code"])
        self.state["validation"] = {
            "check_replay": {"protected_tests": result, "verdict": "PASS", "source_revision": result["source_revision"]}
        }
        self.assertTrue(guard.ready(self.state, result["source_revision"]))

    def test_without_a_base_runner_the_same_failure_is_still_refused(self):
        self.bind(self.MISSING, "def height():\n    return 20\n")
        self.change(self.MISSING + self.POSITIVE, "def height():\n    return 40\n")
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay()

    def test_matching_halves_but_an_authenticated_base_that_passes_is_refused(self):
        # Both halves fail with identical text on the candidate, but the failure is the change's: the
        # authenticated unchanged base passes the original test. Matching text cannot excuse it.
        original = (
            "import unittest\nfrom layout import height\n"
            "class LayoutTests(unittest.TestCase):\n"
            "    def test_height(self):\n        self.assertEqual(height(), 20)\n"
        )
        self.bind(original, "def height():\n    return 20\n")
        self.change(
            original + "\n    def test_negative(self):\n        self.assertLess(height(), 0)\n",
            "def height():\n    return -1\n",
        )
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay(base_run=self.base_run())
        receipt = json.loads(max((self.run / "replays").glob("protected-tests/*/receipt.json")).read_text())
        self.assertEqual("FAIL", receipt["verdict"])
        self.assertNotIn("preexisting_failures", receipt)

    def test_a_test_failing_on_the_base_with_another_message_is_excused(self):
        # The original test fails on the base (10 != 20) and with the change (30 != 20). It asserted nothing
        # that held before the change, so the base explains it test by test, whatever its message: messages
        # carry run-specific detail (a Go panic's addresses, a timestamp) that no rule lists for every runner.
        original = (
            "import unittest\nfrom layout import height\n"
            "class LayoutTests(unittest.TestCase):\n"
            "    def test_height(self):\n        self.assertEqual(height(), 20)\n"
        )
        self.bind(original, "def height():\n    return 10\n")
        self.change(original + self.POSITIVE, "def height():\n    return 30\n")
        result = self.replay(base_run=self.base_run())
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual("per_test", result["preexisting_failures"]["comparison"])

    def test_a_test_passing_on_the_base_that_the_change_makes_skip_is_refused(self):
        # The pre-existing failure is authenticated, but the change makes another original test, which passes
        # on the base, skip instead: a test that stops passing is the change's, never excused.
        width = "\n    def test_width(self):\n        self.assertGreater(height(), 0)\n"
        self.bind(self.MISSING + width, "def height():\n    return 20\n")
        self.change(
            self.MISSING + width + self.POSITIVE,
            "import unittest\ndef height():\n    raise unittest.SkipTest('no height')\n",
        )
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay(base_run=self.base_run())
        receipt = json.loads(max((self.run / "replays").glob("protected-tests/*/receipt.json")).read_text())
        self.assertEqual("FAIL", receipt["verdict"])
        self.assertNotIn("preexisting_failures", receipt)

    def test_a_new_failing_test_beside_the_excused_one_is_refused(self):
        # The pre-existing failure is authenticated, but the change also adds a test that fails for its own
        # reason: the candidate half fails on a test the original half does not, so nothing is excused.
        self.bind(self.MISSING, "def height():\n    return 20\n")
        broken = self.MISSING + "\n    def test_broken(self):\n        self.assertEqual(height(), 999)\n"
        self.change(broken, "def height():\n    return 40\n")
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay(base_run=self.base_run())

    def test_a_changed_assertion_on_a_test_failing_on_the_base_is_excused(self):
        # The candidate edits an original test that fails on the unchanged base (40 -> 30), and it still fails.
        # The original half runs the original assertion, which fails on the base and with the change alike, so
        # the edit hid nothing: the base explains both halves' failure of that test.
        original = (
            "import unittest\nfrom layout import height\n"
            "class LayoutTests(unittest.TestCase):\n"
            "    def test_height(self):\n        self.assertEqual(height(), 40)\n"
        )
        self.bind(original, "def height():\n    return 20\n")
        self.change(
            "import unittest\nfrom layout import height\n"
            "class LayoutTests(unittest.TestCase):\n"
            "    def test_height(self):\n        self.assertEqual(height(), 30)\n",
            "def height():\n    return 20\n",
        )
        result = self.replay(base_run=self.base_run())
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(["test_layout.LayoutTests.test_height"], result["preexisting_failures"]["tests"])

    def test_a_runner_that_names_no_test_on_the_base_is_compared_by_whole_output(self):
        # Where the base run names no complete per-test results, the halves are compared with it by whole
        # output, as before: another failure message there is the change's.
        import autocode_base_command as base_command

        original = (
            "import unittest\nfrom layout import height\n"
            "class LayoutTests(unittest.TestCase):\n"
            "    def test_height(self):\n        self.assertEqual(height(), 20)\n"
        )
        self.bind(original, "def height():\n    return 10\n")
        self.change(original + self.POSITIVE, "def height():\n    return 30\n")

        def unnamed(*args, **kwargs):
            return {
                **base_command.run(*args, **kwargs, base=self.base, dependencies_from=str(self.project)),
                "results": None,
            }

        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay(base_run=unnamed)
        receipt = json.loads(max((self.run / "replays").glob("protected-tests/*/receipt.json")).read_text())
        self.assertNotIn("preexisting_failures", receipt)

    def _approve_supersedes(self, test_name="test_old_behavior"):
        body = {
            "open_blocking_questions": [],
            "acceptance_criteria": [
                {
                    "id": "C1",
                    "criterion": "height is 40",
                    "verification_method": "test: test_new_behavior",
                    "supersedes": [{"file": "test_layout.py", "test": test_name}],
                }
            ],
        }
        contract = {"task_id": "goal-1", "revision": 1, "body": body}
        contract["hash"] = guard.util.digest(contract)
        approval = {
            "kind": "goal_approval",
            "token": f"r1:{contract['hash']}",
            "actor": "user_cli",
            "at": "2026-12-03T00:00:00Z",
        }
        contract.update(approval_status="approved", approval_event=approval)
        self.state["task_id"] = "goal-1"
        self.state["goal_contract"] = contract
        self.state["user_events"] = [approval]

    def test_superseded_and_base_failing_original_tests_are_excused_in_one_partition(self):
        # #4509: original fails on an approved superseded test AND an authenticated pre-existing base failure,
        # while candidate passes/replaces the superseded test and fails only on the pre-existing base failure.
        original_tests = (
            self.MISSING
            + "\n    def test_old_behavior(self):\n        self.assertEqual(height(), 20)\n"
            + "\n    def test_kept_pass(self):\n        self.assertGreater(height(), 0)\n"
        )
        self.bind(original_tests, "def height():\n    return 20\n")
        self._approve_supersedes("test_old_behavior")
        candidate_tests = (
            self.MISSING
            + "\n    def test_old_behavior(self):\n        self.assertEqual(height(), 40)\n"
            + "\n    def test_kept_pass(self):\n        self.assertGreater(height(), 0)\n"
        )
        self.change(candidate_tests, "def height():\n    return 40\n")
        result = self.replay(base_run=self.base_run())
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(["test_layout.LayoutTests.test_old_behavior"], result["superseded"]["excused_failures"])
        self.assertEqual(["test_layout.LayoutTests.test_height"], result["preexisting_failures"]["tests"])
        self.state["validation"] = {
            "check_replay": {"protected_tests": result, "verdict": "PASS", "source_revision": result["source_revision"]}
        }
        self.assertTrue(guard.ready(self.state, result["source_revision"]))

        # Removing either half's evidence from the saved receipt invalidates ready().
        for dropped in ("superseded", "preexisting_failures"):
            tampered = copy.deepcopy(result)
            tampered.pop(dropped, None)
            tampered_without_meta = {k: v for k, v in tampered.items() if k not in ("receipt", "receipt_sha256")}
            Path(tampered["receipt"]).write_text(json.dumps(tampered_without_meta))
            tampered["receipt_sha256"] = guard.util.file_hash(tampered["receipt"])
            self.state["validation"]["check_replay"]["protected_tests"] = tampered
            self.assertFalse(guard.ready(self.state, tampered["source_revision"]), dropped)

    def test_mixed_partition_refuses_superseded_failure_or_skip_or_lost_pass_in_candidate(self):
        original_tests = (
            self.MISSING
            + "\n    def test_old_behavior(self):\n        self.assertEqual(height(), 20)\n"
            + "\n    def test_kept_pass(self):\n        self.assertGreater(height(), 0)\n"
        )
        self.bind(original_tests, "def height():\n    return 20\n")
        self._approve_supersedes("test_old_behavior")

        # 1. Superseded test still fails in candidate: refused.
        still_failing = (
            self.MISSING
            + "\n    def test_old_behavior(self):\n        self.assertEqual(height(), 99)\n"
            + "\n    def test_kept_pass(self):\n        self.assertGreater(height(), 0)\n"
        )
        self.change(still_failing, "def height():\n    return 40\n")
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay(base_run=self.base_run())

        # 2. Superseded test newly skipped in candidate: refused.
        skipped_superseded = (
            self.MISSING
            + "\n    def test_old_behavior(self):\n        self.skipTest('skip instead of proving')\n"
            + "\n    def test_kept_pass(self):\n        self.assertGreater(height(), 0)\n"
        )
        self.change(skipped_superseded, "def height():\n    return 40\n")
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay(base_run=self.base_run())

        # 3. Unsuperseded test that passed on base removed in candidate: refused.
        dropped_kept = self.MISSING + "\n    def test_old_behavior(self):\n        self.assertEqual(height(), 40)\n"
        self.change(dropped_kept, "def height():\n    return 40\n")
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay(base_run=self.base_run())


class PerTestBaseFailureTests(unittest.TestCase):
    """A pre-existing failure is recognized by per-test outcome on every runner the replay instruments
    (cobra's TestFailGenFishCompletionFile, which fails whenever tests run as root). The base copy runs the
    command the way both halves run it, so Go's ``go test -json`` and node:test's reporter name their tests on
    all three runs; whole outputs differ between runs (timestamps, panic addresses) and never decide."""

    def setUp(self):
        import functools

        import autocode_base_command as base_command

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        self.project.mkdir()
        self.run = self.project / ".autocode/runs/protected"
        self.base_run = lambda: functools.partial(base_command.run, base=self.base, dependencies_from=str(self.project))

    def bind(self, files, command):
        for name, text in files.items():
            (self.project / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / name).write_text(text)
        git = ["git", "-C", str(self.project), "-c", "user.name=Fixture", "-c", "user.email=f@example.test"]
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "original"], check=True)
        self.base = subprocess.run(
            [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        self.state = {"settings": {}, "run_dir": str(self.run), "workspace": str(self.project)}
        guard.reconcile(
            self.state,
            self.state["settings"],
            SimpleNamespace(run_dir=None),
            self.project,
            self.run,
            is_test_path=verify.is_test_path,
            discover_command=lambda: command,
        )

    def change(self, files):
        for name, text in files.items():
            (self.project / name).write_text(text)

    def replay(self):
        return guard.replay(
            self.state, self.project, self.run / "replays", verify.scratch_run, timeout=120, base_run=self.base_run()
        )

    def receipt(self):
        return json.loads(max((self.run / "replays").glob("protected-tests/*/receipt.json")).read_text())

    def assert_excused(self, result, tests):
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual(tests, result["preexisting_failures"]["tests"])
        self.assertEqual("per_test", result["preexisting_failures"]["comparison"])
        self.state["validation"] = {
            "check_replay": {"protected_tests": result, "verdict": "PASS", "source_revision": result["source_revision"]}
        }
        self.assertTrue(guard.ready(self.state, result["source_revision"]))

    # Go: a panicking test (as cobra's does under root) ends its package; the halves and the base differ in
    # every timestamp and panic address, and only the per-test outcomes can be compared.
    GO = {
        "go.mod": "module example.com/layout\n\ngo 1.21\n",
        "layout.go": "package layout\n\nfunc Height() int { return 20 }\n",
        "a_test.go": (
            'package layout\n\nimport "testing"\n\n'
            "func TestWidth(t *testing.T) {\n\tif Height() <= 0 {\n\t\tt.Fatal(Height())\n\t}\n}\n"
        ),
        "z_test.go": (
            'package layout\n\nimport "testing"\n\n'
            "func TestAsRoot(t *testing.T) {\n\tvar seen map[string]int\n\tseen[t.Name()]++\n}\n"
        ),
    }
    POSITIVE_GO = "\nfunc TestPositive(t *testing.T) {\n\tif Height() != 40 {\n\t\tt.Fatal(Height())\n\t}\n}\n"

    @unittest.skipUnless(shutil.which("go"), "go is not installed")
    def test_go_panic_that_fails_on_the_base_is_excused_by_per_test_outcome(self):
        self.bind(self.GO, "go test ./...")
        self.change(
            {
                "a_test.go": self.GO["a_test.go"] + self.POSITIVE_GO,
                "layout.go": self.GO["layout.go"].replace("20", "40"),
            }
        )
        self.assert_excused(self.replay(), ["example.com/layout::TestAsRoot"])

    @unittest.skipUnless(shutil.which("go"), "go is not installed")
    def test_go_test_that_passes_on_the_base_and_fails_with_the_change_is_refused(self):
        # The same pre-existing panic, but the change also breaks TestWidth, which passes on the base.
        self.bind(self.GO, "go test ./...")
        self.change(
            {
                "a_test.go": self.GO["a_test.go"] + self.POSITIVE_GO,
                "layout.go": self.GO["layout.go"].replace("20", "-1"),
            }
        )
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay()
        self.assertNotIn("preexisting_failures", self.receipt())

    @unittest.skipUnless(shutil.which("go"), "go is not installed")
    def test_go_package_that_does_not_build_on_the_base_is_excused(self):
        # #4326: a package that did not build on the unchanged base either (bou.ke/monkey on darwin/arm64)
        # named no tests, so the three runs were "incomplete", fell back to whole-output comparison, and the
        # change was blamed for `api::[build failed]` and the run ended.
        broken = {
            "broken/broken.go": "package broken\n\nfunc F() int { return undefinedSymbol }\n",
            "broken/broken_test.go": 'package broken\n\nimport "testing"\n\nfunc TestF(t *testing.T) { F() }\n',
        }
        self.bind({**self.GO, **broken}, "go test ./...")
        self.change(
            {
                "a_test.go": self.GO["a_test.go"] + self.POSITIVE_GO,
                "layout.go": self.GO["layout.go"].replace("20", "40"),
            }
        )
        self.assert_excused(
            self.replay(), ["example.com/layout/broken::[build failed]", "example.com/layout::TestAsRoot"]
        )

    @unittest.skipUnless(shutil.which("go"), "go is not installed")
    def test_go_package_the_change_stops_building_is_refused(self):
        # The same mechanism refuses a package that builds on the base and not with the change.
        extra = {
            "other/other.go": "package other\n\nfunc G() int { return 1 }\n",
            "other/other_test.go": 'package other\n\nimport "testing"\n\nfunc TestG(t *testing.T) { G() }\n',
        }
        self.bind({**self.GO, **extra}, "go test ./...")
        self.change(
            {
                "a_test.go": self.GO["a_test.go"] + self.POSITIVE_GO,
                "layout.go": self.GO["layout.go"].replace("20", "40"),
                "other/other.go": "package other\n\nfunc G() int { return undefinedSymbol }\n",
            }
        )
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay()
        self.assertNotIn("preexisting_failures", self.receipt())

    def test_python_module_that_does_not_import_on_the_base_is_excused(self):
        # The same mechanism on another runner: a unittest module that fails to import on the base too.
        python = {
            "layout.py": "def height():\n    return 20\n",
            "test_a.py": "import unittest\nfrom layout import height\n\n"
            "class A(unittest.TestCase):\n    def test_width(self):\n        self.assertGreater(height(), 0)\n",
            "test_broken.py": "import unittest\nimport not_installed_anywhere\n\n"
            "class B(unittest.TestCase):\n    def test_b(self):\n        pass\n",
        }
        self.bind(python, f"{shlex.quote(sys.executable)} -m unittest")
        self.change(
            {
                "test_a.py": python["test_a.py"]
                + "\n    def test_positive(self):\n        self.assertEqual(height(), 40)\n",
                "layout.py": "def height():\n    return 40\n",
            }
        )
        result = self.replay()
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual("per_test", result["preexisting_failures"]["comparison"])

    # node:test, through its own reporter: the same mechanism, another runner and language.
    NODE = {
        "package.json": '{"name": "layout", "private": true, "scripts": {"test": "node --test"}}\n',
        "layout.js": "exports.height = () => 20;\n",
        "test/a.test.js": (
            "const test = require('node:test');\nconst assert = require('node:assert');\n"
            "const { height } = require('../layout');\n"
            "test('width', () => assert.ok(height() > 0));\n"
        ),
        "test/z.test.js": (
            "const test = require('node:test');\n"
            "test('as root', () => { if (process.getuid && process.getuid() >= 0) throw new Error('root'); });\n"
        ),
    }
    POSITIVE_NODE = "test('positive', () => assert.strictEqual(height(), 40));\n"

    def test_only_proven_ids_may_be_absent_from_original_comparison(self):
        from .test_superseded_tests import results

        old = "test_old.Legacy.test_width"
        kept = "test_kept.Other.test_width"
        broken = "test_host.Env.test_config"
        base = results([broken], [old, kept])
        original = results([broken], [kept])
        candidate = results([broken], [kept, "test_new.New.test_width"])
        edited = [{"file": "test_old.py", "test": "test_width"}]
        self.assertIsNone(guard._base_explains(original, candidate, base, edited_entries=edited))
        for label, before, after, expected in (
            ("only proved deletion", original, candidate, True),
            ("other original gone", results([broken]), candidate, False),
            ("other candidate gone", original, results([broken]), False),
            ("new failure", results([broken, kept]), results([broken, kept]), False),
            ("deleted test failed", results([broken, old], [kept]), candidate, False),
        ):
            with self.subTest(label=label):
                comparison = guard._base_explains(before, after, base, edited_entries=edited, omitted={old})
                self.assertEqual(expected, comparison is not None)

    def test_completion_rechecks_the_recorded_deleted_files(self):
        from .test_superseded_tests import Gate

        old = "test_old.py"
        test = "import unittest\nclass T(unittest.TestCase):\n    def test_width(self):\n        pass\n"
        self.bind(
            {old: test, "test_kept.py": test.replace("width", "height")},
            f"{shlex.quote(sys.executable)} -m unittest -v",
        )
        Gate.approve(self, [{"file": old, "test": "test_width"}])
        (self.project / old).unlink()
        revision = guard.source_scope.snapshot(self.project, self.state)["revision"]
        digest = self.state["settings"]["protected_tests"]["files"][old]["sha256"]
        self.state["regression_proof"] = {
            "verdict": "PASS",
            "source_revision": revision,
            "deleted_test_ids": {old: {"sha256": digest, "tests": ["test_old.T.test_width"]}},
        }
        result = self.replay()
        self.assertEqual([old], result["superseded"]["deleted_files"])
        self.assertTrue(Gate.accept(self, result))
        with patch.dict(self.state, regression_proof={}):
            self.assertFalse(guard.ready(self.state, revision))
        # A rewritten list, even with a matching receipt digest, is not the approved proof.
        path = Path(result["receipt"])
        for changed in ({**result["superseded"], "deleted_files": ["test_kept.py"]}, {}, "invalid"):
            with self.subTest(changed=changed):
                result["superseded"] = changed
                path.write_text(json.dumps({k: v for k, v in result.items() if k not in ("receipt", "receipt_sha256")}))
                result["receipt_sha256"] = guard.util.file_hash(path)
                self.assertFalse(guard.ready(self.state, revision))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_proven_deletion_and_unrelated_node_base_failure(self):
        # #4715: the original overlay intentionally lacks a whole superseded file.
        # An unrelated failure runs on all three trees, making the base comparison necessary.
        import autocode_regression as regression

        from .test_superseded_tests import Gate

        old = "test/old.test.js"
        original = "const test = require('node:test');\ntest('retired', () => {});\n"
        self.bind({**self.NODE, old: original}, "node --test")
        self.state.update(base_commit=self.base)
        self.state["settings"]["regression"] = {"test_command": "node --test"}
        Gate.approve(self, [{"file": old, "test": "retired"}], method="test: test_ac1_height")
        (self.project / old).unlink()
        self.change(
            {
                "layout.js": "exports.height = () => 40;\n",
                "test/a.test.js": self.NODE["test/a.test.js"]
                + self.POSITIVE_NODE.replace("positive", "test_ac1_height"),
            }
        )
        with patch.object(verify.diff_coverage, "collect", return_value=None):
            proof = regression.prove(self.state, self.project, self.run)
        self.assertEqual("PASS", proof["verdict"], proof.get("failures"))
        self.assertEqual([f"{old}::retired"], proof["deleted_test_ids"][old]["tests"])
        result = self.replay()
        self.assert_excused(result, ["test/z.test.js::as root"])
        self.assertEqual([old], result["superseded"]["deleted_files"])
        for half in ("candidate", "original"):
            self.assertEqual(1, result[half]["exit_code"])
            self.assertEqual(["test/z.test.js::as root"], result[half]["results"]["failed"])

        revision = result["source_revision"]
        evidence = proof["deleted_test_ids"][old]
        for label, change in (
            ("stale proof", {"source_revision": "older"}),
            ("unproven", {"verdict": "FAIL"}),
            ("wrong bytes", {"deleted_test_ids": {old: {**evidence, "sha256": "other"}}}),
            ("unapproved test", {"deleted_test_ids": {old: {**evidence, "tests": [f"{old}::other"]}}}),
            ("altered ids", {"deleted_test_ids": {old: {**evidence, "tests": evidence["tests"] * 2}}}),
            ("missing receipt", {"path": None}),
            ("wrong receipt", {"receipt_sha256": "other"}),
            ("missing ids", {"deleted_test_ids": {}}),
        ):
            with self.subTest(label=label), patch.dict(self.state, regression_proof={**proof, **change}):
                self.assertFalse(guard.ready(self.state, revision))
        (self.project / old).write_text(original)
        self.assertFalse(guard.ready(self.state, revision))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_node_test_that_fails_on_the_base_is_excused_by_per_test_outcome(self):
        self.bind(self.NODE, "node --test")
        self.change(
            {
                "test/a.test.js": self.NODE["test/a.test.js"] + self.POSITIVE_NODE,
                "layout.js": "exports.height = () => 40;\n",
            }
        )
        result = self.replay()
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual("per_test", result["preexisting_failures"]["comparison"])
        self.assertEqual(1, len(result["preexisting_failures"]["tests"]))
        self.assertIn("as root", result["preexisting_failures"]["tests"][0])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_node_test_that_passes_on_the_base_and_fails_with_the_change_is_refused(self):
        self.bind(self.NODE, "node --test")
        self.change(
            {
                "test/a.test.js": self.NODE["test/a.test.js"] + self.POSITIVE_NODE,
                "layout.js": "exports.height = () => -1;\n",
            }
        )
        with self.assertRaises(guard.commands.OriginalGateFailure):
            self.replay()
        self.assertNotIn("preexisting_failures", self.receipt())


if __name__ == "__main__":
    unittest.main()
