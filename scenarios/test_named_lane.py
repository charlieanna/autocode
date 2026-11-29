"""A harness run names its lane, because AutoCode picks one for a new run that names none (harness/driver.py)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import driver  # noqa: E402


class NamedLaneTests(unittest.TestCase):
    def test_a_run_naming_no_lane_keeps_the_slow_lane_the_oracles_expect(self):
        self.assertEqual(["--joint-planning", "--no-auto-lane"], driver.named_lane(["--joint-planning"]))
        self.assertEqual("--no-auto-lane", driver.live_setup("claude-tiers")[0][-1])

    def test_a_lane_the_scenario_or_profile_names_is_kept(self):
        for named in (["--fast-lane"], ["--no-fast-lane"], ["--auto-lane"], ["--review-routing", "combined"]):
            with self.subTest(named=named):
                self.assertEqual(named, driver.named_lane(named))
        self.assertNotIn("--no-auto-lane", driver.live_setup("claude-tiers-fast")[0])
        self.assertEqual(["--review-routing=combined"], driver.named_lane(["--review-routing=combined"]))


if __name__ == "__main__":
    unittest.main()
