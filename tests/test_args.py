"""CLI flag parsing contracts for autocode_args (#4392)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import autocode_args
import autocode_configure


class PlaceFlagOrderTests(unittest.TestCase):
    """--in-place and --build-in-worktree accept idempotent duplicates and refuse contradictions (#4456)."""

    def _parse(self, *flags: str):
        with tempfile.TemporaryDirectory() as folder:
            args, _ = autocode_args.parse(
                None,
                ["--workspace", str(Path(folder)), "--brief", "Fix bug", "--no-chat", *flags],
                autocode_configure.DEFAULT_ROLE_MODELS,
            )
            return args

    def test_valid_place_flags_and_idempotent_duplicates_succeed(self):
        cases = (
            ((), False, False),
            (("--in-place",), True, False),
            (("--in-place", "--in-place"), True, False),
            (("--build-in-worktree",), True, True),
            (("--build-in-worktree", "--build-in-worktree"), True, True),
            (("--build-in-worktree", "--worktree-branch", "feat"), True, True),
        )
        for flags, expect_in_place, expect_worktree in cases:
            with self.subTest(flags=flags):
                parsed = self._parse(*flags)
                self.assertEqual((expect_in_place, expect_worktree), (parsed.in_place, parsed.build_in_worktree))

    def test_contradictory_place_flags_are_refused(self):
        import contextlib
        import io

        for flags in (
            ("--in-place", "--build-in-worktree"),
            ("--build-in-worktree", "--in-place"),
            ("--in-place", "--build-in-worktree", "--in-place"),
            ("--in-place", "--worktree-branch", "feat"),
            ("--worktree-branch", "feat"),
        ):
            with self.subTest(flags=flags), contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as caught:
                    self._parse(*flags)
                self.assertEqual(2, caught.exception.code)
                self.assertIn("--", err.getvalue())


if __name__ == "__main__":
    unittest.main()
