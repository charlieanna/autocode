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

    def admitted(self, workspace=None):
        def status(_workspace, run_dir):
            return self.views.get(str(run_dir))

        with mock.patch.object(linked_inputs, "status_view", status):
            return linked_inputs.admitted(workspace or self.consumer)

    def test_a_completed_peer_still_at_its_checked_source_is_admitted(self):
        self.assertEqual(
            [
                {
                    "target": "example.test/producer",
                    "workspace": str(self.producer),
                    "run_dir": str(self.producer_run),
                    "source_revision": self.revision,
                }
            ],
            self.admitted(),
        )

    def test_a_peer_whose_checkout_changed_after_its_checks_is_not_admitted(self):
        (self.producer / "tree.go").write_text("package producer\n\nconst Changed = 1\n")
        self.assertEqual([], self.admitted())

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
