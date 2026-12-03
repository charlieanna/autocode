"""CLI flag parsing contracts for autocode_args (#4392)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import autocode_args
import autocode_configure


class PlaceFlagOrderTests(unittest.TestCase):
    """--in-place and --build-in-worktree follow last-flag-wins semantics (#4392)."""

    def _parse(self, *flags: str):
        with tempfile.TemporaryDirectory() as folder:
            args, _ = autocode_args.parse(
                None,
                ["--workspace", str(Path(folder)), "--brief", "Fix bug", "--no-chat", *flags],
                autocode_configure.DEFAULT_ROLE_MODELS,
            )
            return args

    def test_in_place_and_build_in_worktree_last_flag_wins(self):
        cases = (
            ((), False, False),
            (("--in-place",), True, False),
            (("--build-in-worktree",), True, True),
            (("--in-place", "--build-in-worktree"), True, True),
            (("--build-in-worktree", "--in-place"), True, False),
            (("--in-place", "--build-in-worktree", "--in-place"), True, False),
        )
        for flags, expect_in_place, expect_worktree in cases:
            with self.subTest(flags=flags):
                parsed = self._parse(*flags)
                self.assertEqual((expect_in_place, expect_worktree), (parsed.in_place, parsed.build_in_worktree))


if __name__ == "__main__":
    unittest.main()
