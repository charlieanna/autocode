"""Git's filenames and added text stay distinct in changed-line evidence."""

import subprocess
import tempfile
import unittest
from pathlib import Path

import autocode_diff_coverage as coverage


class DiffHunksTests(unittest.TestCase):
    def test_added_header_like_text_cannot_reassign_hunks(self):
        diff = (
            "diff --git a/calc.c b/calc.c\n--- a/calc.c\n+++ b/calc.c\n"
            "@@ -1 +1,2 @@\n-old\n+++ count;\n+next\n"
            "@@ -5 +6 @@\n-old\n+++ b/pretend.py\n"
            "diff --git a/other.py b/other.py\n--- a/other.py\n+++ b/other.py\n"
            "@@ -0,0 +1 @@\n+value = 1\n"
        )
        self.assertEqual(
            [
                {"path": "calc.c", "hunks": [{"start": 1, "end": 2}, {"start": 6, "end": 6}]},
                {"path": "other.py", "hunks": [{"start": 1, "end": 1}]},
            ],
            coverage.hunks(diff),
        )

    def test_git_paths_round_trip_for_added_and_modified_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

            git("init", "-q")
            git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-qm", "base")
            names = [
                "café.py",
                "a b.py",
                "trailing .py ",
                "tab\tname.py",
                "line\nname.py",
                'quote"name.py',
                "back\\slash.py",
            ]
            for name in names:
                (root / name).write_text("value = 1\n")
            for status in ("added", "modified"):
                if status == "modified":
                    git("add", ".")
                    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "files")
                    for name in names:
                        (root / name).write_text("value = 2\n")
                for name in names:
                    with self.subTest(status=status, name=name):
                        diff = coverage.product_diff(root, "HEAD", [(name, status)])
                        self.assertEqual([{"path": name, "hunks": [{"start": 1, "end": 1}]}], coverage.hunks(diff))
