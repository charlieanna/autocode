"""Review report inspection preserves the verdict while exposing changed evidence."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import autocode_review_result as review_result


class ReviewResultTests(unittest.TestCase):
    def test_pr_verdict_is_current_only_while_both_remote_revisions_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "review/findings.json"
            report.parent.mkdir()
            report.write_bytes(b"recorded review")
            result = {
                "outcome": "approve",
                "artifact": "review/findings.json",
                "artifact_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                "source_revision": "source-a",
                "pull_request": {
                    "url": "https://github.com/acme/widget/pull/77",
                    "base_commit": "a" * 40,
                    "head_commit": "b" * 40,
                },
            }
            client = Mock()
            client.pull_request.return_value = {"base": {"sha": "a" * 40}, "head": {"sha": "b" * 40}}
            with patch.object(review_result.linked_issues, "_client", return_value=client):
                self.assertEqual("current", review_result.inspect(result, root, "source-a")["freshness"])
                client.pull_request.return_value["head"]["sha"] = "c" * 40
                stale = review_result.inspect(result, root, "source-a")
                self.assertEqual("stale_or_unverified", stale["freshness"])
                self.assertIn("pull request", " ".join(stale["reasons"]).lower())
                client.pull_request.side_effect = OSError("offline")
                self.assertEqual("unknown", review_result.inspect(result, root, "source-a")["freshness"])
                missing = {**result, "pull_request": {**result["pull_request"], "head_commit": None}}
                self.assertEqual("stale_or_unverified", review_result.inspect(missing, root, "source-a")["freshness"])

    def test_current_missing_modified_unbound_and_unsafe_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "review/findings.json"
            report.parent.mkdir()
            report.write_bytes(b"recorded review")
            result = {
                "outcome": "approve",
                "artifact": "review/findings.json",
                "artifact_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                "source_revision": "source-a",
            }

            def inspect(**changes):
                return review_result.inspect({**result, **changes}, root, "source-a")

            self.assertEqual("current", inspect()["freshness"])
            self.assertEqual("stale_or_unverified", inspect(source_revision="source-b")["freshness"])
            self.assertEqual("unknown", inspect(source_revision=None)["freshness"])
            self.assertEqual("stale_or_unverified", inspect(artifact="../secret")["freshness"])
            report.write_bytes(b"changed review")
            self.assertEqual("stale_or_unverified", inspect()["freshness"])
            report.unlink()
            self.assertEqual("approve", inspect()["outcome"])
            self.assertEqual("stale_or_unverified", inspect()["freshness"])
