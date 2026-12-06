"""A linked run's stages are told about the other runs of its change set (#4561)."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_changeset_context as changeset_context
import autocode_changeset_store as store
import autocode_linked_inputs as linked_inputs
import autocode_stage_context as runtime
from units import autoplanner


class ChangesetContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        environment = patch.dict(os.environ, {"AUTOCODE_HOME": str(self.root / "catalog")})
        environment.start()
        self.addCleanup(environment.stop)
        self.workspace = self.root / "consumer"
        self.workspace.mkdir()
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(
            ["git", "-c", "user.name=F", "-c", "user.email=f@e.test", "commit", "--allow-empty", "-qm", "base"],
            cwd=self.workspace,
            check=True,
        )
        self.run = self.workspace / ".autocode/runs/consumer"
        self.run.mkdir(parents=True)
        self.producer = self.root / "producer"
        self.producer_run = self.producer / ".autocode/runs/producer"
        self.state = {
            "task": "Build the ES removal tree and wire it in",
            "workspace": str(self.workspace),
            "run_dir": str(self.run),
            "settings": {"roles": {}},
            "iteration": 1,
            "stages": [],
            "acceptance_criteria": [],
        }
        self.record = store.reserve(
            source_workspace=self.workspace,
            source_run_dir=self.run,
            target="example.test/producer",
            workspace=self.producer,
            brief="Implement and register the ES removal tree",
        )
        store.bind(self.record["id"], "example.test/producer", self.producer_run)

    def context(self, state=None, complete=()):
        rows = [{"run_dir": str(self.producer_run)}] if complete else []
        with patch.object(linked_inputs, "admitted_for_run", return_value=rows):
            return changeset_context.context(state or self.state)

    def test_a_source_run_is_told_what_its_peer_owns_where_and_whether_it_is_complete(self):
        found = self.context()
        self.assertEqual("consumer", found["repository"])
        self.assertEqual(
            [
                {
                    "target": "example.test/producer",
                    "role": "member",
                    "owns": "Implement and register the ES removal tree",
                    "workspace": str(self.producer),
                    "complete": False,
                }
            ],
            found["peers"],
        )
        self.assertIn("Do not ask the person which version", found["instruction"])
        self.assertIn("absolute path", found["instruction"])
        self.assertTrue(self.context(complete=True)["peers"][0]["complete"])

    def test_a_member_run_is_told_the_source_run_owns_the_rest_of_the_request(self):
        member = {**self.state, "workspace": str(self.producer), "run_dir": str(self.producer_run)}
        found = self.context(member)
        self.assertEqual("example.test/producer", found["repository"])
        self.assertEqual(["consumer"], [peer["target"] for peer in found["peers"]])
        self.assertIn("rest of the original request", found["peers"][0]["owns"])

    def test_a_member_run_starting_before_its_link_is_bound_is_told_too(self):
        # changeset link binds the run directory after the run has started; its first Requirements pass ran
        # in between and was told nothing, so it asked the person for the source run's contract.
        self.producer.mkdir()
        record = store.reserve(
            source_workspace=self.workspace,
            source_run_dir=self.run,
            target="example.test/other",
            workspace=self.root / "other",
            brief="Other part",
        )
        self.assertEqual(self.record["id"], record["id"])
        starting = {
            **self.state,
            "workspace": str(self.root / "other"),
            "run_dir": str(self.root / "other/.autocode/runs/new"),
        }
        found = self.context(starting)
        self.assertEqual("example.test/other", found["repository"])
        self.assertEqual(["consumer", "example.test/producer"], sorted(peer["target"] for peer in found["peers"]))

    def test_a_run_in_no_set_or_an_automatic_set_gets_no_change_set_context(self):
        self.assertIsNone(self.context({**self.state, "run_dir": str(self.root / "unrelated")}))
        store.set_fields(self.record["id"], {"automatic_anchor": str(self.root / "anchor")})
        self.assertIsNone(self.context())

    def test_planning_and_build_stages_receive_the_change_set_context(self):
        import autocode_report_repair_context as repair_context
        import autocode_source_log as source_log

        issues = [{"id": "issue:4561", "title": "Consumer proof", "body": "Link producer"}]
        with (
            patch.object(linked_inputs, "admitted_for_run", return_value=[]),
            patch.object(source_log, "linked_issue_records", return_value=issues),
        ):
            for stage in ("requirements_gather", "draft_plan", "review_plan"):
                with self.subTest(stage=stage):
                    prompt, _ = autoplanner.context(self.state, stage, self.run / "state.json")
                    packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
                    self.assertEqual(
                        ["example.test/producer"], [p["target"] for p in packet["changeset_member"]["peers"]]
                    )
                    if stage == "requirements_gather":
                        self.assertEqual(issues, packet["linked_issues"])
            prompt, _ = runtime.context_packet(self.state, "requirements_gather", self.run / "state.json")
            packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
            self.assertIn("changeset_member", packet)
            self.assertEqual(issues, packet["linked_issues"])
            prompt, _ = runtime.context_packet(self.state, "builder", self.run / "state.json")
            packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
            self.assertIn("changeset_member", packet)
            self.assertIn("changeset_member", repair_context.clarification_context(self.state, "draft_plan"))


if __name__ == "__main__":
    unittest.main()
