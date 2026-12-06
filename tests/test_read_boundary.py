"""A proof command cannot read the live workspace or another proof copy (#4152, phase 3)."""

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_read_boundary as read_boundary
import autocode_scratch_location as scratch_location
import autocode_verify as verify


def git(*arguments, cwd):
    return subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class PlanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.live = self.base / "project"
        self.tree = self.base / "project.autocode-scratch/.autocode/runs/r/tree"
        for path in (self.live / ".venv", self.live / ".autocode/runs/r/evidence", self.tree):
            path.mkdir(parents=True)
        (self.tree / ".venv").symlink_to(self.tree / ".autocode/dependencies/.venv")
        (self.tree / ".autocode/dependencies/.venv").mkdir(parents=True)

    def test_the_copy_its_outputs_and_its_dependencies_are_shown_inside_what_is_hidden(self):
        other = self.base / "project.autocode-scratch/.autocode/runs/r/other"
        other.mkdir()
        rules = read_boundary.plan(
            self.tree, hidden=[self.live, other, self.tree], outputs=[self.live / ".autocode/runs/r/evidence"]
        )
        self.assertEqual(
            [
                (read_boundary.HIDE, self.live),
                (read_boundary.SHOW, self.live / ".venv"),
                (read_boundary.HIDE, other),
                (read_boundary.SHOW, self.live / ".autocode/runs/r/evidence"),
            ],
            rules,
        )

    def test_a_task_worktree_inside_a_shown_directory_is_hidden_again(self):
        worktree = self.live / ".autocode/runs/r/evidence/worktree"  # deeper than a shown path
        worktree.mkdir()
        rules = read_boundary.plan(
            self.tree, hidden=[self.live, worktree], outputs=[self.live / ".autocode/runs/r/evidence"]
        )
        order = [path for _, path in rules]
        self.assertLess(order.index(self.live / ".autocode/runs/r/evidence"), order.index(worktree))
        self.assertIn((read_boundary.HIDE, worktree), rules)

    def test_nothing_to_hide_or_a_checkout_holding_home_gives_no_boundary(self):
        self.assertIsNone(read_boundary.plan(self.tree, hidden=[]))
        self.assertIsNone(read_boundary.plan(self.tree, hidden=[self.base / "missing"]))
        with mock.patch.object(Path, "home", return_value=self.live / "user"):
            self.assertIsNone(read_boundary.plan(self.tree, hidden=[self.live]))

    def test_seatbelt_denies_contents_in_rule_order_so_the_deeper_rule_wins(self):
        rules = [(read_boundary.HIDE, Path("/w")), (read_boundary.SHOW, Path("/w/.venv"))]
        profile = read_boundary.seatbelt_profile(rules)
        self.assertIn('(allow process-exec (literal "/bin/ps") (with no-sandbox))', profile)
        self.assertLess(
            profile.index('(deny file-read-data (subpath "/w"))'),
            profile.index('(allow file-read-data (subpath "/w/.venv"))'),
        )
        arguments = read_boundary.bubblewrap_arguments(rules)
        self.assertEqual(["--tmpfs", "/w", "--bind", "/w/.venv", "/w/.venv", "--"], arguments[-6:])

    def test_a_host_without_a_boundary_runs_the_command_unchanged_and_says_why(self):
        with mock.patch.object(read_boundary, "problem", return_value="no bubblewrap"):
            argv, record = read_boundary.wrap(["sh", "-c", ":"], self.tree, hidden=[self.live])
        self.assertEqual((["sh", "-c", ":"], {"backend": None, "reason": "no bubblewrap"}), (argv, record))
        self.assertEqual("no read boundary is available on win32", read_boundary.problem("win32"))

    def test_a_directory_outside_a_scratch_mirror_is_not_a_proof_copy(self):
        git("init", "-q", cwd=self.live)
        self.assertIsNone(read_boundary.copy_of(self.live))
        self.assertIsNone(read_boundary.copy_of(self.base))
        prefix, record = read_boundary.for_command(self.live)
        self.assertEqual(([], None), (prefix, record["backend"]))


@unittest.skipIf(read_boundary.problem(), f"no read boundary on this host: {read_boundary.problem()}")
class BoundaryTests(unittest.TestCase):
    """Run on a host with the boundary: Linux with bubblewrap (the CI suite), macOS with sandbox-exec."""

    def test_a_proof_copy_reads_its_own_source_and_never_the_live_tree(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        live = Path(temporary.name).resolve() / "project"
        live.mkdir()
        (live / "app.py").write_text("VALUE = 1\n")
        (live / ".gitignore").write_text(".venv/\n.autocode/\n")
        git("init", "-q", cwd=live)
        git("add", "-A", cwd=live)
        git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "base", cwd=live)
        head = git("rev-parse", "HEAD", cwd=live)
        (live / "app.py").write_text("VALUE = 2\n")  # the candidate, uncommitted in the live workspace
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(live / ".venv")], check=True)
        destination = scratch_location.relocate(live / ".autocode/runs/r/scratch/base", live)
        tree = verify.make_tree(live, head, destination, live, {}, dependencies_from=live)
        self.addCleanup(verify.remove_tree, live, tree)
        evidence = live / ".autocode/runs/r/evidence"
        evidence.mkdir(parents=True)
        code = "\n".join(
            [
                "import app, pathlib, sys",
                "print('copy', app.VALUE, sys.prefix)",
                f"path = pathlib.Path({str(live / 'app.py')!r})",
                "try:\n    print('live', path.read_text().strip())\nexcept OSError:\n    print('live hidden')",
                f"pathlib.Path({str(evidence / 'out.xml')!r}).write_text('<x/>')",
            ]
        )
        receipt = verify.run_command(
            ".venv/bin/python -c " + shlex.quote(code), tree, evidence / "check.log", timeout=60
        )
        output = Path(receipt["output"]).read_text()
        self.assertEqual(0, receipt["exit_code"], output)
        # The copy's own interpreter: its .venv, or on macOS the dependency view that .venv links to.
        prefix = Path(output.splitlines()[0].removeprefix("copy 1 "))
        self.assertTrue(output.startswith("copy 1 "), output)
        self.assertTrue(prefix.is_relative_to(tree), output)
        self.assertIn("live hidden", output)
        self.assertEqual("<x/>", (evidence / "out.xml").read_text())
        self.assertEqual(str(live), receipt["read_boundary"]["hidden"][0])
        # The live workspace itself is untouched and still readable outside the boundary.
        self.assertEqual("VALUE = 2\n", (live / "app.py").read_text())
        self.assertTrue(os.access(live / "app.py", os.R_OK))

    def test_bin_ps_runs_inside_boundary_while_hidden_reads_and_denied_writes_hold(self):
        # #4484: macOS /bin/ps is setuid-root; Seatbelt must allow executing /bin/ps without
        # weakening hidden-checkout read hiding or deny_writes enforcement.
        if not Path("/bin/ps").is_file():
            self.skipTest("/bin/ps not present on this host")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        live = base / "live"
        tree = base / "scratch"
        live.mkdir()
        tree.mkdir()
        secret = live / "secret.txt"
        secret.write_text("hidden\n")
        probe_write = tree / "write.txt"
        code = "\n".join(
            [
                "import os, pathlib, subprocess",
                "ps = subprocess.run(['/bin/ps', '-p', str(os.getpid())], capture_output=True, text=True)",
                "print('ps_exit', ps.returncode)",
                f"try:\n    pathlib.Path({str(secret)!r}).read_text()\n    print('read_allowed')\nexcept OSError:\n    print('read_denied')",
                f"try:\n    pathlib.Path({str(probe_write)!r}).write_text('x')\n    print('write_allowed')\nexcept OSError:\n    print('write_denied')",
            ]
        )
        argv, record = read_boundary.wrap(
            [sys.executable, "-c", code],
            tree,
            hidden=[live],
            deny_writes=True,
        )
        self.assertIsNotNone(record["backend"])
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("ps_exit 0", proc.stdout)
        self.assertIn("read_denied", proc.stdout)
        if record["backend"] == "seatbelt":
            self.assertIn("write_denied", proc.stdout)
            self.assertFalse(probe_write.exists())

    def test_ancestor_walking_check_succeeds_in_contained_task_worktree_check_replay(self):
        import shutil

        import autocode_check_replay as check_replay

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        project = Path(temporary.name).resolve() / "project"
        project.mkdir()
        (project / ".gitignore").write_text(".autocode/\n")
        (project / "pkg").mkdir()
        (project / "pkg" / "mod.py").write_text("VALUE = 1\n")
        (project / "tests").mkdir()
        (project / "tests" / "test_mod.py").write_text(
            "import unittest\n\nfrom pkg.mod import VALUE\n\n\n"
            "class T(unittest.TestCase):\n    def test_v(self):\n        self.assertEqual(1, VALUE)\n"
        )
        git("init", "-q", cwd=project)
        git("add", "-A", cwd=project)
        git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "base", cwd=project)
        worktree = project / ".autocode" / "worktrees" / "task-1"
        git("worktree", "add", "-q", "-b", "task-1", str(worktree), "HEAD", cwd=project)
        (project / "pyproject.toml").write_text("invalid === toml\n")
        self.addCleanup(shutil.rmtree, scratch_location.external_root(project), ignore_errors=True)
        rev = git("rev-parse", "HEAD", cwd=worktree)
        run_dir = worktree / ".autocode" / "runs" / "r1"
        run_dir.mkdir(parents=True)
        walker = (
            "from pathlib import Path; "
            "parents = [Path.cwd(), *Path.cwd().parents]; "
            "seen = [p / name for p in parents for name in ('.git', '.gitignore', 'pyproject.toml') "
            "if (p / name).exists()]; "
            f"assert all(not p.is_relative_to(Path({str(project)!r})) for p in parents), parents; "
            "assert not any(p.name == 'pyproject.toml' for p in seen), seen"
        )
        command = f"{shlex.quote(sys.executable)} -c {shlex.quote(walker)}"
        checks = [{"command": command, "exit_code": 0, "evidence_ref": "event:1"}]
        record = {"output": str(run_dir / "tester-01.json"), "source_revision": rev}
        result = check_replay.replay(checks, worktree, run_dir, record, verify.scratch_run)
        self.assertEqual("PASS", result["verdict"])


if __name__ == "__main__":
    unittest.main()
