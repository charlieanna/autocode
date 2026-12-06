"""A change set's completed peers whose checkouts a member's proof may load (#4561)."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_changeset_store as store
import autocode_linked_inputs as linked_inputs
import autocode_util as util


def git_repo(root: Path, files: dict) -> None:
    root.mkdir(parents=True)
    for name, text in files.items():
        (root / name).write_text(text)
    for args in (
        ("init", "-q"),
        ("add", "-A"),
        ("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-qm", "base"),
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True)
    (root / ".git" / "info" / "exclude").write_text(".autocode/\n")


class AdmittedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        patcher = mock.patch.dict(os.environ, {"AUTOCODE_HOME": str(self.root / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.consumer = self.root / "consumer"
        self.producer = self.root / "producer"
        git_repo(self.consumer, {"go.mod": "module example.test/consumer\n"})
        git_repo(self.producer, {"go.mod": "module example.test/producer\n", "tree.go": "package producer\n"})
        self.consumer_run = self.consumer / ".autocode" / "runs" / "consumer-run"
        self.producer_run = self.producer / ".autocode" / "runs" / "producer-run"
        self.consumer_run.mkdir(parents=True)
        self.producer_run.mkdir(parents=True)
        record = store.reserve(
            source_workspace=self.consumer,
            source_run_dir=self.consumer_run,
            target="example.test/producer",
            workspace=self.producer,
            brief="the producer's part",
        )
        store.bind(record["id"], "example.test/producer", self.producer_run)
        self.revision = util.snapshot(self.producer)["revision"]
        self.views = {
            str(self.producer_run): {"status": "TASK_COMPLETE", "verification": {"source_revision": self.revision}}
        }

    def admitted(self, run_dir=None):
        def status(_workspace, peer_run_dir):
            return self.views.get(str(peer_run_dir))

        with mock.patch.object(linked_inputs, "status_view", status):
            return linked_inputs.admitted_for_run(self.consumer_run if run_dir is None else run_dir)

    def intact(self, run_dir, linked):
        def status(_workspace, peer_run_dir):
            return self.views.get(str(peer_run_dir))

        with mock.patch.object(linked_inputs, "status_view", status):
            return linked_inputs.intact(str(run_dir), linked)

    def test_a_completed_peer_still_at_its_checked_source_is_admitted(self):
        self.assertFalse(hasattr(linked_inputs, "_run_in"))
        expected = [
            {
                "target": "example.test/producer",
                "workspace": str(self.producer),
                "run_dir": str(self.producer_run),
                "source_revision": self.revision,
            }
        ]
        self.assertEqual(expected, self.admitted())
        self.assertTrue(self.intact(self.consumer_run, expected))

    def test_two_change_sets_and_an_unrelated_run_in_one_checkout_are_isolated(self):
        second_consumer_run = self.consumer / ".autocode" / "runs" / "consumer-run-2"
        second_producer = self.root / "producer-2"
        second_producer_run = second_producer / ".autocode" / "runs" / "producer-run-2"
        unrelated_run = self.consumer / ".autocode" / "runs" / "unrelated-run"
        git_repo(second_producer, {"go.mod": "module example.test/producer2\n"})
        second_consumer_run.mkdir(parents=True)
        second_producer_run.mkdir(parents=True)
        unrelated_run.mkdir(parents=True)
        second = store.reserve(
            source_workspace=self.consumer,
            source_run_dir=second_consumer_run,
            target="example.test/producer2",
            workspace=second_producer,
            brief="second producer's part",
        )
        store.bind(second["id"], "example.test/producer2", second_producer_run)
        second_revision = util.snapshot(second_producer)["revision"]
        self.views[str(second_producer_run)] = {
            "status": "TASK_COMPLETE",
            "verification": {"source_revision": second_revision},
        }
        self.assertEqual(["example.test/producer"], [row["target"] for row in self.admitted(self.consumer_run)])
        self.assertEqual(["example.test/producer2"], [row["target"] for row in self.admitted(second_consumer_run)])
        self.assertEqual([], self.admitted(unrelated_run))

    def test_reuse_checks_membership_completion_and_checkout_revision(self):
        saved = self.admitted()
        self.assertTrue(self.intact(self.consumer_run, saved))

        # 1) Checkout revision changed.
        (self.producer / "tree.go").write_text("package producer\n\nconst Changed = 1\n")
        self.assertEqual([], self.admitted())
        self.assertFalse(self.intact(self.consumer_run, saved))
        (self.producer / "tree.go").write_text("package producer\n")
        self.assertTrue(self.intact(self.consumer_run, saved))

        # 2) Producer completion changed.
        self.views[str(self.producer_run)]["status"] = "RUNNING"
        self.assertFalse(self.intact(self.consumer_run, saved))
        self.views[str(self.producer_run)]["status"] = "TASK_COMPLETE"
        self.assertTrue(self.intact(self.consumer_run, saved))

        # 3) Membership changed (unrelated run or deleted change set).
        self.assertFalse(self.intact(self.consumer / ".autocode" / "runs" / "other", saved))
        store.path().unlink()
        self.assertFalse(self.intact(self.consumer_run, saved))
        self.assertFalse(self.intact(self.consumer_run, []))

    def test_a_peer_that_is_not_complete_or_has_no_readable_status_is_not_admitted(self):
        self.views[str(self.producer_run)]["status"] = "RUNNING"
        self.assertEqual([], self.admitted())
        del self.views[str(self.producer_run)]
        self.assertEqual([], self.admitted())

    def test_a_workspace_holding_no_change_set_run_admits_nothing(self):
        other = self.root / "other"
        git_repo(other, {"go.mod": "module example.test/other\n"})
        self.assertEqual([], self.admitted(other))

    def test_a_peer_status_that_cannot_be_read_is_none(self):
        self.assertIsNone(linked_inputs.status_view(self.producer, self.root / "no-such-run"))


if __name__ == "__main__":
    unittest.main()
