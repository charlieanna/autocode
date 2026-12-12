"""The serial assignment boundary measures the whole assignment, from saved snapshots."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import autocode_assignment as assignment


class RetainedChangesTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def snapshot(self, name, files):
        path = self.dir / name
        path.write_text(json.dumps({"head": "h", "files": files, "revision": name}))
        return str(path)

    def attempt(self, started, before, after, **extra):
        return {
            "stage": "builder",
            "iteration": 1,
            "task_id": "task-1",
            "started_at": started,
            "before_ref": before,
            "after_ref": after,
            **extra,
        }

    def test_an_earlier_attempts_edit_counts_against_a_retry_that_changed_nothing(self):
        start = self.snapshot("a.before", {"src/a.py": "1", "notes.txt": "n"})
        left = self.snapshot("a.after", {"src/a.py": "2", "notes.txt": "stray"})
        first = self.attempt("t1", start, left, changed_files=["notes.txt", "src/a.py"])
        retry = self.attempt(
            "t2", left, self.snapshot("b.after", {"src/a.py": "2", "notes.txt": "stray"}), changed_files=[]
        )
        self.assertEqual(["notes.txt"], assignment.outside(["src"], [first], retry))

    def test_a_deleted_path_is_a_change(self):
        start = self.snapshot("a.before", {"src/a.py": "1", "keep.txt": "k"})
        first = self.attempt("t1", start, self.snapshot("a.after", {"src/a.py": "2"}))
        self.assertEqual(["keep.txt"], assignment.outside(["src/"], [], first))

    def test_the_archived_copy_of_an_attempt_is_found_when_another_copy_is_stale(self):
        archived = self.snapshot("archived.before", {"src/a.py": "1"})
        stale = self.attempt("t1", str(self.dir / "moved.before"), None)
        rejected = dict(stale, before_ref=archived, rejected=True)
        retry = self.attempt("t2", archived, self.snapshot("b.after", {"src/a.py": "2"}))
        self.assertEqual([], assignment.outside(["src"], [stale, rejected], retry))

    def test_an_unreadable_start_is_missing_evidence_not_an_empty_delta(self):
        first = self.attempt("t1", str(self.dir / "gone"), None)
        retry = self.attempt("t2", str(self.dir / "gone"), self.snapshot("b.after", {}), changed_files=[])
        self.assertIsNone(assignment.outside(["src"], [first], retry))

    def test_a_new_compiled_program_a_build_left_behind_is_not_a_scope_violation(self):
        # A live Go run's Builder ran `go build .`, which wrote ./policy; the stage was refused for it.
        workspace = Path(tempfile.mkdtemp())
        (workspace / "policy").write_bytes(b"\x7fELF\x02\x01\x01" + b"\0" * 64)
        (workspace / "notes.txt").write_text("stray")
        (workspace / "script.sh").write_text("#!/bin/sh\necho hi\n")
        start = self.snapshot("a.before", {"src/a.go": "1"})
        after = self.snapshot(
            "a.after", {"src/a.go": "2", "policy": "executable:x", "notes.txt": "n", "script.sh": "executable:y"}
        )
        first = self.attempt("t1", start, after)
        self.assertEqual(["notes.txt", "script.sh"], assignment.outside(["src"], [], first, workspace=workspace))
        # Without the workspace nothing can be read, so nothing is excused.
        self.assertEqual(["notes.txt", "policy", "script.sh"], assignment.outside(["src"], [], first))

    def test_changing_an_existing_executable_still_counts(self):
        workspace = Path(tempfile.mkdtemp())
        (workspace / "tool").write_bytes(b"\x7fELF" + b"\0" * 64)
        start = self.snapshot("a.before", {"src/a.go": "1", "tool": "executable:old"})
        first = self.attempt("t1", start, self.snapshot("a.after", {"src/a.go": "2", "tool": "executable:new"}))
        self.assertEqual(["tool"], assignment.outside(["src"], [], first, workspace=workspace))

    def test_a_first_attempt_without_snapshots_falls_back_to_its_measured_delta(self):
        only = {"stage": "builder", "changed_files": ["src/a.py", "other.txt"]}
        self.assertEqual(["other.txt"], assignment.outside(["src"], [], only))

    def test_track_a3_go_test_file_edit_outside_affected_paths_is_advisory(self):
        # Reproduces go-http2-hung-reset-health: Builder updates http2/transport_test.go beside http2/transport.go.
        start = self.snapshot(
            "go.before",
            {"http2/transport.go": "1", "http2/transport_test.go": "1", "http2/go.mod": "1"},
        )
        after = self.snapshot(
            "go.after",
            {"http2/transport.go": "2", "http2/transport_test.go": "2", "http2/go.mod": "1"},
        )
        attempt = self.attempt("t1", start, after, changed_files=["http2/transport.go", "http2/transport_test.go"])
        self.assertEqual([], assignment.outside(["http2/transport.go"], [], attempt))
        self.assertIsNone(assignment.check_scope(["http2/transport.go"], True, [], attempt, self.dir))

    def test_track_a3_new_test_helper_outside_affected_paths_is_advisory(self):
        start = self.snapshot("py.before", {"src/a.py": "1"})
        after = self.snapshot("py.after", {"src/a.py": "2", "tests/conftest.py": "1", "tests/test_a.py": "1"})
        attempt = self.attempt("t1", start, after)
        self.assertEqual([], assignment.outside(["src/a.py"], [], attempt))

    def test_track_a3_deleting_an_existing_test_file_outside_affected_paths_still_counts(self):
        start = self.snapshot("del.before", {"src/a.py": "1", "tests/test_a.py": "1"})
        after = self.snapshot("del.after", {"src/a.py": "2"})
        attempt = self.attempt("t1", start, after)
        self.assertEqual(["tests/test_a.py"], assignment.outside(["src/a.py"], [], attempt))


class UndoCreatedTests(RetainedChangesTests):
    """Out-of-scope files the assignment created are removed; anything else is kept for a person (2026-09-30).

    Since #218: a pre-existing file the snapshots prove clean at the assignment's start is restored from Git,
    so one stray edit cannot refuse every retry; unprovably-clean files keep today's behavior."""

    def workspace(self, files):
        root = Path(tempfile.mkdtemp())
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        return root

    def snapshot_at(self, name, files, head):
        path = self.dir / name
        path.write_text(json.dumps({"head": head, "files": files, "revision": name}))
        return str(path)

    def git_workspace(self, files):
        import subprocess

        root = self.workspace(files)

        def git(*args):
            subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

        git("init", "-q")
        git("add", "-A")
        git("-c", "user.email=fixture@example.com", "-c", "user.name=fixture", "commit", "-qm", "start")
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        return root, head

    def test_a_created_file_is_removed_and_an_edited_one_is_kept(self):
        import autocode_stray_writes as stray

        root = self.workspace({"src/a.py": "2", "README.md": "new", "notes.txt": "edited"})
        start = self.snapshot("a.before", {"src/a.py": "1", "notes.txt": "n"})
        after = self.snapshot(
            "a.after", {name: stray.current(root / name) for name in ("src/a.py", "README.md", "notes.txt")}
        )
        first = self.attempt("t1", start, after)
        paths = assignment.outside(["src"], [], first)
        self.assertEqual(["README.md", "notes.txt"], paths)
        message = assignment.undo_created(paths, [], first, root)
        self.assertEqual(
            "Builder attempts for this task changed files outside the assigned paths; the runner removed "
            "the files they created, so a retry starts without them: README.md; edits retained for "
            "inspection: notes.txt",
            message,
        )
        self.assertFalse((root / "README.md").exists())
        self.assertEqual("edited", (root / "notes.txt").read_text())

    def test_a_created_file_changed_since_the_attempt_is_kept(self):
        import autocode_stray_writes as stray

        root = self.workspace({"README.md": "the attempt's"})
        after = self.snapshot("a.after", {"README.md": stray.current(root / "README.md")})
        first = self.attempt("t1", self.snapshot("a.before", {}), after)
        (root / "README.md").write_text("changed by someone since")
        self.assertIn(
            "edits retained for inspection: README.md", assignment.undo_created(["README.md"], [], first, root)
        )
        self.assertTrue((root / "README.md").exists())

    def test_an_edited_committed_file_is_restored_and_the_retry_is_not_refused(self):
        import autocode_stray_writes as stray

        root, head = self.git_workspace({"src/a.py": "1", "notes.txt": "committed note\n"})
        start = self.snapshot_at(
            "a.before",
            {"src/a.py": stray.current(root / "src/a.py"), "notes.txt": stray.current(root / "notes.txt")},
            head,
        )
        (root / "notes.txt").write_text("edited out of scope\n")
        after = self.snapshot_at("a.after", {"notes.txt": stray.current(root / "notes.txt")}, head)
        first = self.attempt("t1", start, after)
        self.assertEqual(["notes.txt"], assignment.outside(["src"], [], first))
        message = assignment.undo_created(["notes.txt"], [], first, root)
        self.assertIn(
            "the runner restored pre-existing files to their committed content, so a retry is not "
            "refused for them: notes.txt",
            message,
        )
        self.assertEqual("committed note\n", (root / "notes.txt").read_text())
        # The retry is gated against the same starting snapshot, now over a restored tree.
        retry = self.attempt(
            "t2",
            start,
            self.snapshot_at(
                "b.after",
                {"src/a.py": stray.current(root / "src/a.py"), "notes.txt": stray.current(root / "notes.txt")},
                head,
            ),
        )
        self.assertEqual([], assignment.outside(["src"], [first], retry))

    def test_a_file_that_held_uncommitted_edits_at_start_is_kept(self):
        import autocode_stray_writes as stray

        root, head = self.git_workspace({"src/a.py": "1", "notes.txt": "committed\n"})
        (root / "notes.txt").write_text("uncommitted before the assignment\n")
        start = self.snapshot_at("a.before", {"notes.txt": stray.current(root / "notes.txt")}, head)
        (root / "notes.txt").write_text("edited further\n")
        after = self.snapshot_at("a.after", {"notes.txt": stray.current(root / "notes.txt")}, head)
        first = self.attempt("t1", start, after)
        message = assignment.undo_created(["notes.txt"], [], first, root)
        self.assertIn("edits retained for inspection: notes.txt", message)
        self.assertEqual("edited further\n", (root / "notes.txt").read_text())

    def test_a_deleted_committed_file_is_restored(self):
        import autocode_stray_writes as stray

        root, head = self.git_workspace({"src/a.py": "1", "notes.txt": "committed note\n"})
        start = self.snapshot_at(
            "a.before",
            {"src/a.py": stray.current(root / "src/a.py"), "notes.txt": stray.current(root / "notes.txt")},
            head,
        )
        (root / "notes.txt").unlink()
        after = self.snapshot_at("a.after", {"src/a.py": stray.current(root / "src/a.py")}, head)
        first = self.attempt("t1", start, after)
        message = assignment.undo_created(["notes.txt"], [], first, root)
        self.assertIn("the runner restored pre-existing files", message)
        self.assertEqual("committed note\n", (root / "notes.txt").read_text())

    def test_uncommitted_prior_milestone_file_is_restored_from_saved_checkpoint_commit(self):
        import subprocess

        import autocode_code_checkpoints as code_checkpoints
        import autocode_stray_writes as stray

        root, head = self.git_workspace({"src/m2.py": "0\n", "tests/m1.sh": "#!/bin/sh\necho m0\n"})
        # M1 left an uncommitted executable test edit in the worktree and saved a code checkpoint commit.
        (root / "tests/m1.sh").write_text("#!/bin/sh\necho m1\n")
        (root / "tests/m1.sh").chmod(0o755)
        (root / "notes.txt").write_text("user local note\n")
        subprocess.run(["git", "-C", str(root), "add", "--", "tests/m1.sh"], check=True)
        m1_commit = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.email=fixture@example.com",
                "-c",
                "user.name=fixture",
                "commit-tree",
                subprocess.run(
                    ["git", "-C", str(root), "write-tree"], capture_output=True, text=True, check=True
                ).stdout.strip(),
                "-p",
                head,
                "-m",
                "M1 saved checkpoint",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        subprocess.run(["git", "-C", str(root), "reset", "-q", "HEAD"], check=True)
        # M2 begins with M1's uncommitted executable file on disk, plus an external user note not in any checkpoint.
        m2_start = self.snapshot_at(
            "m2.before",
            {
                "src/m2.py": stray.current(root / "src/m2.py"),
                "tests/m1.sh": stray.current(root / "tests/m1.sh"),
                "notes.txt": stray.current(root / "notes.txt"),
            },
            head,
        )
        self.assertIsNotNone(code_checkpoints)
        # An out-of-scope M2 attempt edits both tests/m1.sh (stripping +x) and notes.txt.
        (root / "tests/m1.sh").write_text("#!/bin/sh\necho m2-broke-m1\n")
        (root / "tests/m1.sh").chmod(0o644)
        (root / "notes.txt").write_text("m2 touched external edit\n")
        m2_after = self.snapshot_at(
            "m2.after",
            {
                "src/m2.py": stray.current(root / "src/m2.py"),
                "tests/m1.sh": stray.current(root / "tests/m1.sh"),
                "notes.txt": stray.current(root / "notes.txt"),
            },
            head,
        )
        m2_first = self.attempt("t2", m2_start, m2_after)
        message = assignment.undo_created(
            ["notes.txt", "tests/m1.sh"],
            [],
            m2_first,
            root,
            checkpoints=[{"id": "code-m1", "commit": m1_commit}],
        )
        self.assertIn(
            "restored pre-existing files to their committed content, so a retry is not refused for them: tests/m1.sh",
            message,
        )
        self.assertIn("edits retained for inspection: notes.txt", message)
        self.assertEqual("#!/bin/sh\necho m1\n", (root / "tests/m1.sh").read_text())
        self.assertTrue(os.access(root / "tests/m1.sh", os.X_OK))
        self.assertEqual("m2 touched external edit\n", (root / "notes.txt").read_text())

    def test_undo_created_restores_spec_first_acceptance_test_from_verified_archive_and_refuses_tampered(self):
        import hashlib
        from types import SimpleNamespace

        import autocode_resolver_recovery as resolver_recovery
        import autocode_stray_writes as stray

        root, head = self.git_workspace({"src/m1.py": "one\n", "tests/editor.test.cjs": "committed();\n"})
        # Spec-first write_acceptance_tests modifies tests/editor.test.cjs without committing and archives it.
        tester_bytes = b"committed();\nacceptance_case();\n"
        (root / "tests/editor.test.cjs").write_bytes(tester_bytes)
        archive_file = root / ".autocode-archive-editor.test.cjs"
        archive_file.write_bytes(tester_bytes)
        tester_sha = hashlib.sha256(tester_bytes).hexdigest()

        m1_start = self.snapshot_at(
            "m1.before",
            {
                "src/m1.py": stray.current(root / "src/m1.py"),
                "tests/editor.test.cjs": stray.current(root / "tests/editor.test.cjs"),
            },
            head,
        )
        # Milestone 1 Builder touches out-of-scope tests/editor.test.cjs.
        (root / "tests/editor.test.cjs").write_bytes(b"committed();\nacceptance_case();\nbuilder_extra();\n")
        m1_after = self.snapshot_at(
            "m1.after",
            {
                "src/m1.py": stray.current(root / "src/m1.py"),
                "tests/editor.test.cjs": stray.current(root / "tests/editor.test.cjs"),
            },
            head,
        )
        attempt = self.attempt("t1", m1_start, m1_after)

        # Tampered sha256 in receipt archive is refused (fails closed).
        bad_msg = assignment.check_scope(
            ["src/m1.py"],
            True,
            [],
            attempt,
            root,
            archived={"tests/editor.test.cjs": {"sha256": "0" * 64, "archive": str(archive_file)}},
        )
        self.assertIn("edits retained for inspection: tests/editor.test.cjs", bad_msg)

        # Verified archive restores tests/editor.test.cjs to the exact spec-first content so retries succeed.
        ok_msg = assignment.check_scope(
            ["src/m1.py"],
            True,
            [],
            attempt,
            root,
            archived={"tests/editor.test.cjs": {"sha256": tester_sha, "archive": str(archive_file)}},
        )
        self.assertIn("restored pre-existing files", ok_msg)
        self.assertNotIn("edits retained for inspection", ok_msg)
        self.assertEqual(tester_bytes, (root / "tests/editor.test.cjs").read_bytes())

        # Non-stage operation names in _no_progress_outcome stay verbatim (no .title() mangling shell commands).
        cmd = ".venv/bin/ruff check tools/ tests/ scenarios/"
        cmd_incident = SimpleNamespace(id="inc-1", operation=cmd, invariant="planned_check", failure="F401 unused")
        cmd_outcome = resolver_recovery._no_progress_outcome(cmd_incident, "repair", {"path": "p"}, "tester")
        self.assertIn(f"the {cmd} step kept failing", cmd_outcome["reason"])
        stage_incident = SimpleNamespace(id="inc-2", operation="builder", invariant="scope", failure="outside paths")
        stage_outcome = resolver_recovery._no_progress_outcome(stage_incident, "repair", {"path": "p"}, "builder")
        self.assertIn("the Builder step kept failing", stage_outcome["reason"])

    def test_advisory_test_edit_keeps_oracle_replay_and_deleted_test_protection(self):
        import autocode_protected_oracles as protected_oracles
        import autocode_stray_writes as stray
        import autocode_verify as proof

        root, head = self.git_workspace(
            {
                "transport.py": "def keep_alive() -> int:\n    return 30\n",
                "tests/__init__.py": "",
                "tests/test_transport.py": (
                    "import unittest\nfrom transport import keep_alive\n\n\n"
                    "class TransportTests(unittest.TestCase):\n"
                    "    def test_existing_keep_alive(self):\n"
                    "        self.assertEqual(keep_alive(), 30)\n"
                ),
            }
        )
        run_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        framework = proof.detect_framework(root)
        retained = protected_oracles.retain(
            root,
            run_dir,
            protected_oracles.inventory(root, proof.is_test_path),
            framework.suite,
        )
        base_suite = proof.baseline(
            root, head, run_dir / "base-evidence", framework=framework, suite_command=framework.suite, timeout=30
        )

        before = self.snapshot_at(
            "before",
            {
                "transport.py": stray.current(root / "transport.py"),
                "tests/test_transport.py": stray.current(root / "tests/test_transport.py"),
            },
            head,
        )
        # 1. Legitimate test edit outside affected_paths=["transport.py"] is advisory (not reverted).
        (root / "tests/test_transport.py").write_text(
            "import unittest\nfrom transport import keep_alive\n\n\n"
            "class TransportTests(unittest.TestCase):\n"
            "    def test_existing_keep_alive(self):\n"
            "        self.assertEqual(keep_alive(), 30)\n\n"
            "    def test_keep_alive_positive(self):\n"
            "        self.assertGreater(keep_alive(), 0)\n"
        )
        after_ok = self.snapshot_at(
            "after.ok",
            {
                "transport.py": stray.current(root / "transport.py"),
                "tests/test_transport.py": stray.current(root / "tests/test_transport.py"),
            },
            head,
        )
        self.assertIsNone(
            assignment.check_scope(["transport.py"], True, [], self.attempt("t1", before, after_ok), root)
        )

        # 2. Adversarial weakening of an original test outside affected_paths is STILL caught by protected_oracles.
        (root / "transport.py").write_text("def keep_alive() -> int:\n    return 999\n")
        (root / "tests/test_transport.py").write_text(
            "import unittest\nfrom transport import keep_alive\n\n\n"
            "class TransportTests(unittest.TestCase):\n"
            "    def test_existing_keep_alive(self):\n"
            "        self.assertEqual(keep_alive(), 999)\n"
        )
        with self.assertRaises(protected_oracles.commands.OriginalGateFailure) as ctx:
            protected_oracles.replay(
                {
                    "workspace": str(root),
                    "settings": {"protected_tests": retained},
                },
                root,
                run_dir / "oracle-evidence",
                proof.scratch_run,
                timeout=30,
            )
        self.assertIn("test_existing_keep_alive", str(ctx.exception))

        # 3. Adversarial deletion of an original test outside affected_paths is STILL caught by proof.verify.
        (root / "transport.py").write_text("def keep_alive() -> int:\n    return 30\n")
        (root / "tests/test_transport.py").write_text(
            "import unittest\nfrom transport import keep_alive\n\n\n"
            "class TransportTests(unittest.TestCase):\n"
            "    def test_replacement_only(self):\n"
            "        self.assertGreater(keep_alive(), 0)\n"
        )
        result = proof.verify(
            root,
            head,
            run_dir / "verify-evidence",
            framework=framework,
            suite_command=framework.suite,
            base_suite=base_suite,
            timeout=30,
        )
        self.assertEqual("FAIL", result["verdict"])
        self.assertTrue(any("test_existing_keep_alive" in item for item in result.get("failures") or []))

    def test_tracked_test_helper_deletion_with_deleted_sentinel_is_not_advisory(self):
        # F2: autocode_util.snapshot() records deleted tracked files with the 'deleted' sentinel
        # while keeping the path key present in after['files']. Deleting an out-of-scope committed
        # test helper MUST still be refused and restored, never treated as advisory.
        import json

        import autocode_util as util

        root, _head = self.git_workspace({"src/app.py": "x = 1\n", "tests/helpers.py": "HELPER = 1\n"})
        before = util.snapshot(root)
        (root / "tests/helpers.py").unlink()
        after = util.snapshot(root)
        self.assertEqual("deleted", after["files"]["tests/helpers.py"])
        self.assertFalse(assignment.advisory_test_edit("tests/helpers.py", before["files"], after["files"]))
        snap_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        before_path = snap_dir / "f2.before.json"
        after_path = snap_dir / "f2.after.json"
        before_path.write_text(json.dumps(before), encoding="utf-8")
        after_path.write_text(json.dumps(after), encoding="utf-8")
        attempt = self.attempt("t-del", str(before_path), str(after_path))
        self.assertEqual(["tests/helpers.py"], assignment.outside(["src/app.py"], [], attempt, root))
        msg = assignment.check_scope(["src/app.py"], True, [], attempt, root)
        self.assertIsNotNone(msg)
        self.assertIn("tests/helpers.py", msg)
        self.assertEqual("HELPER = 1\n", (root / "tests/helpers.py").read_text())


if __name__ == "__main__":
    unittest.main()
