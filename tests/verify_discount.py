"""Real Git discount fixtures and scripted reviewers for the verify entry points."""

import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_agent_check as agent_check
import autocode_change_check as change_check
import autocode_change_review as change_review

CART = "def charge(price, percent):\n    return price - price * percent / 100\n"
TEST_TEN = (
    "import unittest\nfrom cart import charge\n\n\n"
    "class CartTest(unittest.TestCase):\n"
    "    def test_ten(self):\n        self.assertEqual(charge(100, 10), 90)\n"
)
TEST_CAP = (
    "import unittest\nfrom cart import charge\n\n\n"
    "class CapTest(unittest.TestCase):\n"
    "    def test_cap(self):\n        self.assertEqual(charge(100, 80), {expected})\n"
)
TEN = "tests.test_cart.CartTest.test_ten"
CAP = "tests.test_cap.CapTest.test_cap"
CODEX = {"provider": "codex", "label": "Codex", "model": "gpt-6.2-sol", "independent": True}
SAME_VENDOR = {
    "provider": "claude",
    "label": "Claude Code",
    "model": "opus",
    "independent": False,
    "same_vendor": "none signed in",
}
APPROVE = {"verdict": "approve", "summary": "Caps the discount.", "findings": []}
BLOCKING = {"file": "cart.py", "lines": [2, 2], "severity": "blocking", "summary": "a negative percent is not refused"}
SKIPPED_GAP = "no model reviewed the change (tests only was asked for)"
NO_TEST_GAP = "no test shows what the change does"
SAME_VENDOR_GAP = "the review was by the same vendor that wrote it"
CHANGED = "The checkout changed while it was checked"
CHANGED_VERDICT = "The change was not checked: the code tested is not what is in the folder now."
CLEAR_VERDICT = "No defects found by the tests or the review."


def change_file(path, status, *, untracked=False):
    return {"path": path, "status": status, "untracked": untracked}


CAP_FILES = [change_file("cart.py", "modified"), change_file("tests/test_cap.py", "added", untracked=True)]


def scripted_review(choice=CODEX, *, answer=APPROVE, execute=None):
    return partial(
        change_review.review,
        choose_reviewer=lambda *_: choice,
        execute=execute if execute is not None else lambda **_: {"report": answer},
    )


def review_record(blocking):
    return {
        "reviewer": "Codex",
        "model": "gpt-6.2-sol",
        "independent": True,
        "verdict": "request_changes" if blocking else "approve",
        "findings": [BLOCKING] if blocking else [],
        "blocking": int(blocking),
        "unverified": [],
    }


def gap_verdict(*gaps):
    return "No defects found, but this does not show the change is right: " + "; ".join(gaps) + "."


def last_line(report):
    return change_check.render(report).splitlines()[-1]


class DiscountProject(unittest.TestCase):
    def setUp(self):
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.scratch / "project"
        (self.root / "tests").mkdir(parents=True)
        self.git("init", "-q")
        self.write("cart.py", CART)
        self.write("tests/__init__.py", "")
        self.write("tests/test_cart.py", TEST_TEN)
        self.commit("base")

    def git(self, *args, env=None):
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def write(self, path, text):
        (self.root / path).write_text(text, encoding="utf-8")

    def commit(self, subject):
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", subject)
        return self.git("rev-parse", "HEAD")

    def cap(self, limit=50):
        self.write("cart.py", CART.replace("    return", f"    percent = min(percent, {limit})\n    return"))

    def cap_test(self, expected=50):
        self.write("tests/test_cap.py", TEST_CAP.format(expected=expected))

    def index(self):
        return self.root / self.git("rev-parse", "--git-path", "index")

    def snapshot(self, *force_add):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.scratch)))
        objects = scratch / "objects"
        objects.mkdir()
        env = {
            **os.environ,
            "GIT_INDEX_FILE": str(scratch / "index"),
            "GIT_OBJECT_DIRECTORY": str(objects),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(self.root / ".git" / "objects"),
        }
        shutil.copy2(self.index(), env["GIT_INDEX_FILE"])
        self.git("add", "-A", env=env)
        if force_add:
            self.git("add", "-f", "--", *force_add, env=env)
        return self.git("write-tree", env=env), env

    def checkout_bytes(self, *paths):
        return (
            self.git("symbolic-ref", "HEAD"),
            self.git("rev-parse", "HEAD"),
            self.index().read_bytes(),
            {path: (self.root / path).read_bytes() for path in paths},
        )

    def check(self, *, reviewer=None, producer="claude", **kwargs):
        return change_check.check(
            self.root,
            producer=producer,
            reviewer=reviewer if reviewer is not None else scripted_review(),
            **kwargs,
        )

    def run_cli(self, *args, reviewer=None):
        check = change_check.check
        reviewer = reviewer if reviewer is not None else scripted_review()

        def with_reviewer(*call_args, **kwargs):
            return check(*call_args, **(kwargs | {"reviewer": reviewer}))

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(change_check, "check", with_reviewer),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                code = change_check.cli(["--workspace", str(self.root), *args])
            except SystemExit as exited:
                code = exited.code
        return code, out.getvalue(), err.getvalue()

    def json_check(self, *args, status=0, reviewer=None):
        code, out, err = self.run_cli(*args, "--json", reviewer=reviewer)
        self.assertEqual(status, code, (out, err))
        self.assertTrue(out, err)
        return json.loads(out)

    def spawn_review(self, reviewer):
        def run(command, **_kwargs):
            index = command.index("verify")
            args = command[index + 1 :]
            workspace_option = args.index("--workspace")
            self.assertEqual(str(self.root), args[workspace_option + 1])
            del args[workspace_option : workspace_option + 2]
            code, stdout, stderr = self.run_cli(*args, reviewer=reviewer)
            return subprocess.CompletedProcess(command, code, stdout, stderr)

        def spawn(argv, _env, _log):
            with mock.patch.object(agent_check, "subprocess", SimpleNamespace(run=run)):
                agent_check.run(Path(argv[-1]))

        return spawn

    def refusing_git(self, marker=None):
        real = shutil.which("git")
        self.assertIsNotNone(real)
        bin_dir = self.scratch / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "git"
        condition = "true" if marker is None else f"test -f {shlex.quote(str(marker))}"
        wrapper.write_text(
            "#!/bin/sh\n"
            "for arg do\n"
            f'  if [ "$arg" = write-tree ] && {condition}; then\n'
            "    echo 'fatal: write-tree refused by the test' >&2\n"
            "    exit 128\n"
            "  fi\n"
            "done\n"
            f'exec {shlex.quote(real)} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        self.enterContext(mock.patch.dict(os.environ, {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}))
