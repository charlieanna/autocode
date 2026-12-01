"""A harness run names its lane, because AutoCode picks one for a new run that names none (harness/driver.py)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import driver  # noqa: E402

done = subprocess.CompletedProcess([], 0, "", "")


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

    def test_the_driver_names_the_lane_whatever_setup_made_its_flags(self):
        # A hybrid rehearsal builds its own flags (harness/hybrid.py); the driver names the lane of every new run.
        launched = []
        root = Path(tempfile.mkdtemp())  # the driver logs its steps under its root, never in the checkout
        self.addCleanup(shutil.rmtree, root, True)
        made = driver.Driver(root, root, ["--joint-planning"], {}, autocode=["cli"], max_steps=9, timeout_seconds=60)
        with patch("harness.driver.run_cli", side_effect=lambda cmd, *a, **k: launched.append(cmd) or done):
            made.call("start", task="Build")
            made.run_dir = root / "saved-run"
            made.call("resume", "--resume-paused")
        first, then = launched
        self.assertEqual(["--joint-planning", "--no-auto-lane"], first[first.index("--no-chat") + 1 :])
        self.assertNotIn("--no-auto-lane", then)
        self.assertEqual(["--joint-planning"], made.flags)


if __name__ == "__main__":
    unittest.main()
