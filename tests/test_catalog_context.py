"""Discovery evidence reaches a read-only intake without selecting the launch checkout."""

import io
import json
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_catalog_context as context
import autocode_repo_catalog as catalog


class CatalogContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        environment = patch.dict(os.environ, {"AUTOCODE_HOME": str(self.root / "home")})
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = self.root / "sources" / "api"
        self.repo.mkdir(parents=True)
        (self.repo / "go.mod").write_text("module example.test/api\n\ngo 1.24\n")
        for args in (
            ["init", "-q"],
            ["add", "."],
            [
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "base",
            ],
        ):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        self.state = {
            "workspace": str(self.root / "unrelated"),
            "run_dir": str(self.root / "unrelated/.autocode/runs/task"),
        }

    def test_empty_catalog_has_no_intake_context_or_read_authority(self):
        self.assertIsNone(context.context(self.state))
        self.assertEqual([], context.read_roots(self.state))

    def test_context_pins_all_sources_without_promoting_the_launch_directory(self):
        catalog.add_root(self.repo.parent)
        first = context.context(self.state)
        row = first["repositories"][0]
        self.assertEqual(str(self.repo), row["path"])
        self.assertEqual("api", row["name"])
        self.assertEqual(40, len(row["head"]))
        self.assertIn("read-only", first["instruction"])
        self.assertEqual([str(self.repo)], context.read_roots(self.state))
        self.state["workspace"] = str(self.root / "another-launch")
        self.assertEqual(first, context.context(self.state))
        catalog.remove_root(self.repo.parent)
        with self.assertRaisesRegex(ValueError, "changed"):
            context.context(self.state)

    def test_changed_catalog_names_the_affected_checkout_and_never_offers_plain_resume(self):
        import autocode_source_reconciliation as reconciliation

        other = self.repo.parent / "worker"
        other.mkdir()
        (other / "go.mod").write_text("module example.test/worker\n")
        for args in (
            ["init", "-q"],
            ["add", "."],
            ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "base"],
        ):
            subprocess.run(["git", "-C", str(other), *args], check=True, capture_output=True)
        catalog.add_root(self.repo.parent)
        initial = context.context(self.state)
        self.assertEqual(2, len(initial["repositories"]))
        receipt = Path(self.state["run_dir"]) / "planning/source-catalog.json"
        before = receipt.read_bytes()
        (self.repo / "go.mod").write_text("module example.test/api\n\n// changed\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "-qm",
                "new",
            ],
            check=True,
            capture_output=True,
        )
        for _ in range(2):
            with self.assertRaises(ValueError) as raised:
                context.context(self.state)
            self.assertEqual("PAUSED_SOURCE_UNAVAILABLE", getattr(raised.exception, "status", None))
            self.assertIn(str(self.repo), str(raised.exception))
            self.assertIn("head", str(raised.exception))
            self.assertNotIn(str(other), str(raised.exception))
            self.assertEqual(before, receipt.read_bytes())
            with patch.object(reconciliation.source_scope, "snapshot", return_value={"revision": "unchanged"}):
                self.assertFalse(reconciliation.readable(self.repo, self.state))
                state = {**self.state, "status": "PAUSED_SOURCE_UNAVAILABLE"}
                runner = SimpleNamespace(native_calls=None, support=SimpleNamespace(snapshot=object()))
                with self.assertRaises(ValueError):
                    reconciliation.prepare(runner, state, self.repo)
                self.assertNotIn("reconciliation_notes", state)
                self.assertEqual(before, receipt.read_bytes())

    def test_catalog_citations_require_pinned_regular_source_and_valid_line_bounds(self):
        catalog.add_root(self.repo.parent)
        row = context.context(self.state)["repositories"][0]
        citation = "catalog/" + row["id"] + "/go.mod:1"
        found = context.evidence(self.state, citation)
        self.assertEqual(str(self.repo), found["repository"])
        self.assertEqual(row["head"], found["revision"])
        self.assertEqual("go.mod:1", found["file"])
        for bad in (citation + "00", "catalog/unknown/go.mod", "catalog/" + row["id"] + "/../go.mod"):
            self.assertIsNone(context.evidence(self.state, bad), bad)
        (self.repo / "go.mod").write_text("uncommitted source\n")
        self.assertIsNone(context.evidence(self.state, citation))

    def test_incomplete_inventory_is_a_specific_discovery_failure(self):
        catalog.add_root(self.repo.parent)
        with patch.object(
            catalog,
            "discover",
            return_value={"complete": False, "diagnostics": [{"code": "symlink_escape", "path": "/sources/link"}]},
        ):
            with self.assertRaisesRegex(ValueError, "symlink_escape at /sources/link") as raised:
                context.context(self.state)
        # A source-root problem is the person's environment, not a model's or provider's invalid output.
        self.assertEqual("PAUSED_SOURCE_UNAVAILABLE", raised.exception.status)

    def test_a_long_discovery_refusal_names_three_paths_and_counts_the_rest(self):
        rows = [{"code": "symlink_escape", "path": f"/sources/link-{index}"} for index in range(5)]
        message = str(context.DiscoveryIncomplete(rows))
        self.assertIn("symlink_escape at /sources/link-2; and 2 more.", message)
        self.assertNotIn("link-3", message)
        self.assertIn("budget_exhausted.", str(context.DiscoveryIncomplete([{"code": "budget_exhausted"}])))

    def test_a_root_one_chat_added_does_not_silently_block_a_chat_in_another_workspace(self):
        # #3073: a chat started in a folder of checkouts adds that folder as a source root, shared by every
        # chat. AutoCode's own scratch copies under it are too deep to search and do not stop a later chat in
        # an unrelated workspace.
        folder = self.repo.parent
        scratch = folder.joinpath(".autocode-operations", *(f"copy-{n}" for n in range(catalog.MAX_DEPTH + 2)))
        (scratch / "source").mkdir(parents=True)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, catalog.cli(["add", str(folder)]))
        first_chat = {"workspace": str(folder), "run_dir": str(folder / ".autocode/runs/first")}
        self.assertEqual([str(self.repo)], context.read_roots(first_chat))
        self.assertEqual([str(self.repo)], context.read_roots(self.state))
        # When the root does stop a later chat (here the folder was moved away), the stop names the exact
        # command that removes it and says it is run outside the chat; running it lets the chat continue.
        folder.rename(self.root / "moved")
        later = {"workspace": str(self.root / "elsewhere"), "run_dir": str(self.root / "elsewhere/runs/later")}
        with self.assertRaises(context.DiscoveryIncomplete) as raised:
            context.context(later)
        message = str(raised.exception)
        self.assertIn(f"root_unavailable at {folder}", message)
        self.assertIn("in a terminal, not in a chat", message)
        named = re.search(r"`autocode registry roots (remove [^`]+)`", message)
        self.assertIsNotNone(named, message)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, catalog.cli(shlex.split(named.group(1))))
        self.assertIsNone(context.context(later))

    def test_a_blocking_row_names_the_configured_root_that_holds_it(self):
        roots = [{"path": "/w"}, {"path": "/w/team"}, {"path": "/other dir"}]
        rows = [
            {"code": "budget_exhausted", "path": "/w/team/deep/x"},
            {"code": "symlink_escape", "path": "/w/link"},
            {"code": "root_unavailable", "path": "/other dir"},
            {"code": "symlink_escape", "path": "/w/team/again"},
        ]
        self.assertEqual(["/w/team", "/w", "/other dir"], context.owning_roots(rows, roots))
        message = str(context.DiscoveryIncomplete(rows, roots))
        self.assertIn("`autocode registry roots remove /w/team`; `autocode registry roots remove /w`", message)
        self.assertIn("`autocode registry roots remove '/other dir'`", message)
        self.assertIn("To stop these roots blocking tasks", message)
        # A row outside every root, or without a path, still names where the roots are listed.
        alone = str(context.DiscoveryIncomplete([{"code": "incomplete"}], roots))
        self.assertIn("`autocode registry roots list` shows them; run it in a terminal, not in a chat", alone)
        self.assertNotIn("roots remove", alone)

    def test_an_unreadable_checkout_is_skipped_and_recorded_in_the_pinned_inventory(self):
        unborn = self.repo.parent / "unborn"
        unborn.mkdir()
        subprocess.run(["git", "init", "-q", str(unborn)], check=True, capture_output=True)
        catalog.add_root(self.repo.parent)
        found = context.context(self.state)
        self.assertEqual([str(self.repo)], [row["path"] for row in found["repositories"]])
        self.assertEqual([{"code": "repository_unreadable", "path": str(unborn)}], found["unreadable"])
        self.assertIn(context.UNREADABLE_INSTRUCTION, found["instruction"])
        self.assertEqual([str(self.repo)], context.read_roots(self.state))
        receipt = json.loads((Path(self.state["run_dir"]) / "planning/source-catalog.json").read_text())
        self.assertEqual(found["unreadable"], receipt["unreadable"])
        self.assertEqual(found, context.context(self.state))
        review = context.context({**self.state, "settings": {"review_only": True}})
        self.assertIn(context.UNREADABLE_INSTRUCTION, review["instruction"])

    def test_a_folder_past_the_depth_bound_is_recorded_and_intake_continues(self):
        deep = self.repo.parent.joinpath("snapshot", *(f"level-{n}" for n in range(2, catalog.MAX_DEPTH + 1)))
        (deep / "fixtures").mkdir(parents=True)
        catalog.add_root(self.repo.parent)
        found = context.context(self.state)
        self.assertEqual([str(self.repo)], [row["path"] for row in found["repositories"]])
        self.assertEqual(
            [{"code": "depth_limit", "path": str(deep), "depth": catalog.MAX_DEPTH}], found["not_searched"]
        )
        self.assertIn(context.NOT_SEARCHED_INSTRUCTION, found["instruction"])
        receipt = json.loads((Path(self.state["run_dir"]) / "planning/source-catalog.json").read_text())
        self.assertEqual(found["not_searched"], receipt["not_searched"])

    def test_saved_inventory_cannot_add_an_unconfigured_read_root(self):
        catalog.add_root(self.repo.parent)
        context.context(self.state)
        receipt = Path(self.state["run_dir"]) / "planning/source-catalog.json"
        forged = json.loads(receipt.read_text())
        forged["repositories"][0]["path"] = str(self.root)
        receipt.write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "changed"):
            context.read_roots(self.state)

    def test_catalog_source_citations_can_ground_external_repository_scope(self):
        import autocode_workspace_scope as scope

        catalog.add_root(self.repo.parent)
        row = context.context(self.state)["repositories"][0]
        citation = "catalog/" + row["id"] + "/go.mod:1"
        part = {"target": "api", "work": "Preserve the EPP result", "source_quote": "", "evidence": citation}
        kept, dropped = scope.validated(
            {"spans_repositories": True, "external_parts": [part]},
            sources=(),
            source_refs=[citation],
            workspace=self.state["workspace"],
            evidence_resolver=lambda ref: context.evidence(self.state, ref),
        )
        self.assertEqual([part], kept["external_parts"])
        self.assertEqual([], dropped)

    def test_requirements_handoff_receives_the_same_pinned_source_catalog(self):
        import autocode_stage_context as stage_context

        from tests.saved_diagnosis import state_for

        catalog.add_root(self.repo.parent)
        state = {**state_for(self.state["workspace"]), "run_dir": self.state["run_dir"]}
        with patch.object(stage_context.support, "snapshot", return_value={"revision": "r1", "head": "h1"}):
            prompt, _ = stage_context.context_packet(
                state, "requirements_gather", Path(state["run_dir"]) / "state.json"
            )
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(str(self.repo), data["source_catalog"]["repositories"][0]["path"])

    def test_review_carries_only_cited_consumers_and_detects_stale_evidence(self):
        import autocode_stage_context as stage_context

        from tests.saved_diagnosis import state_for

        catalog.add_root(self.repo.parent)
        state = {**state_for(self.state["workspace"]), "run_dir": self.state["run_dir"]}
        state["settings"]["review_only"] = True
        row = context.context(state)["repositories"][0]
        citation = f"catalog/{row['id']}/go.mod:1"
        state["requirements_handoff"] = {"report": {"source_refs": [citation]}}

        def packet(stage):
            with patch.object(stage_context.support, "snapshot", return_value={"revision": "r1", "head": "h1"}):
                prompt, _ = stage_context.context_packet(state, stage, Path(state["run_dir"]) / "state.json")
            return json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])

        intake = packet("requirements_gather")["source_catalog"]
        self.assertIn("read-only", intake["instruction"])
        self.assertNotIn("workspace_scope.external_parts", intake["instruction"])
        evidence = packet("builder")["catalog_evidence"]
        self.assertEqual([citation], [item["reference"] for item in evidence])
        self.assertEqual(row["head"], evidence[0]["revision"])
        self.assertIn("module example.test/api", evidence[0]["text"])
        from units import autoplanner

        prompt, _ = autoplanner.context(state, "draft_plan", Path(state["run_dir"]) / "state.json")
        planner = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(evidence, planner["catalog_evidence"])

        (self.repo / "go.mod").write_text("module example.test/changed\n")
        stale = packet("tester")["catalog_evidence"][0]
        self.assertEqual(citation, stale["reference"])
        self.assertIn("unavailable", stale)
        self.assertNotIn("text", stale)

    def test_review_keeps_cited_consumers_distinct_from_unrelated_repositories(self):
        worker = self.repo.parent / "worker"
        billing = self.repo.parent / "billing"
        unrelated = self.repo.parent / "unrelated"
        for folder in (worker, billing, unrelated):
            folder.mkdir()
            (folder / "client.py").write_text("accepts_optional_retry_count = True\n")
            subprocess.run(["git", "-C", str(folder), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(folder), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(folder),
                    "-c",
                    "user.name=T",
                    "-c",
                    "user.email=t@example.test",
                    "commit",
                    "-qm",
                    "base",
                ],
                check=True,
            )
        catalog.add_root(self.repo.parent)
        state = {**self.state, "settings": {"review_only": True}}
        rows = {row["name"]: row for row in context.context(state)["repositories"]}
        refs = [f"catalog/{rows[name]['id']}/client.py:1" for name in ("worker", "billing")]
        state["requirements_handoff"] = {"report": {"source_refs": refs}}
        evidence = context.review_evidence(state)
        self.assertEqual(refs, [row["reference"] for row in evidence])
        self.assertTrue(all("accepts_optional_retry_count" in row["text"] for row in evidence))

        for folder in (unrelated, billing):
            (folder / "client.py").write_text("accepts_optional_retry_count = False\n")
            subprocess.run(["git", "-C", str(folder), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(folder),
                    "-c",
                    "user.name=T",
                    "-c",
                    "user.email=t@example.test",
                    "commit",
                    "-qm",
                    "new head",
                ],
                check=True,
            )
            updated = context.review_evidence(state)
            self.assertNotIn("unavailable", updated[0])
            if folder == unrelated:
                self.assertNotIn("unavailable", updated[1])
            else:
                self.assertIn("unavailable", updated[1])

    def test_long_cited_source_is_marked_when_the_excerpt_is_truncated(self):
        (self.repo / "go.mod").write_text("module " + "x" * 9000 + "\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "go.mod"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@example.test",
                "commit",
                "-qm",
                "long source",
            ],
            check=True,
        )
        catalog.add_root(self.repo.parent)
        state = {**self.state, "settings": {"review_only": True}}
        row = context.context(state)["repositories"][0]
        state["requirements_handoff"] = {"report": {"source_refs": [f"catalog/{row['id']}/go.mod:1"]}}
        result = context.review_evidence(state)[0]
        self.assertTrue(result["truncated"])
        self.assertEqual(8192, len(result["text"]))

    def test_spec_first_public_planner_context_receives_the_pinned_catalog(self):
        from units import autoplanner

        from tests.saved_diagnosis import state_for

        catalog.add_root(self.repo.parent)
        state = {**state_for(self.state["workspace"]), "run_dir": self.state["run_dir"]}
        state["settings"]["spec_first"] = True
        prompt, _ = autoplanner.context(state, "requirements_gather", Path(state["run_dir"]) / "state.json")
        data = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(str(self.repo), data["source_catalog"]["repositories"][0]["path"])

    def test_coordinator_carries_the_cited_repository_and_revision_into_approval(self):
        import autocode_coordinate as coordinate

        catalog.add_root(self.repo.parent)
        row = context.context(self.state)["repositories"][0]
        citation = "catalog/" + row["id"] + "/go.mod:1"
        document = {
            "anchor": self.state["run_dir"],
            "members": [],
            "initial_scope": [
                {"target": "api", "source_quote": "", "evidence": citation},
            ],
        }
        found = coordinate.request_evidence(document, {}, "api")
        self.assertEqual(str(self.repo), found["evidence_repository"])
        self.assertEqual(row["head"], found["evidence_revision"])

    def test_requirements_accept_catalog_source_refs_without_demanding_launch_repo_evidence(self):
        import autocode_requirements_handoff as handoff

        from tests.saved_diagnosis import state_for
        from tests.test_requirements_handoff import report

        catalog.add_root(self.repo.parent)
        row = context.context(self.state)["repositories"][0]
        citation = "catalog/" + row["id"] + "/go.mod:1"
        part = {"target": "api", "work": "Preserve result metadata", "source_quote": "", "evidence": citation}
        state = {**state_for(self.state["workspace"]), "run_dir": self.state["run_dir"]}
        value = report(
            intended_outcome="Readable history",
            required_behaviors=["Preserve result metadata"],
            acceptance_tests=["Result code is 1000"],
            open_questions=[],
            source_refs=[citation],
            workspace_scope={"spans_repositories": True, "external_parts": [part]},
        )
        checked = []
        handoff.accept(
            state,
            value,
            {"output": None},
            check_code_refs=lambda *args: checked.append(args),
            queue=lambda *a, **k: None,
        )
        self.assertEqual([part], state["requirements_handoff"]["report"]["workspace_scope"]["external_parts"])
        self.assertEqual([], checked)

    def test_requirements_rejection_names_all_invalid_citations_and_keeps_valid_evidence(self):
        import autocode_requirements_handoff as handoff

        from tests.saved_diagnosis import state_for
        from tests.test_requirements_handoff import report

        catalog.add_root(self.repo.parent)
        row = context.context(self.state)["repositories"][0]
        prefix = "catalog/" + row["id"] + "/"
        valid = prefix + "go.mod:1"
        invalid = [prefix + "missing.go:1", prefix + "go.mod:999"]
        state = {**state_for(self.state["workspace"]), "run_dir": self.state["run_dir"]}
        value = report(
            intended_outcome="Readable history",
            required_behaviors=["Preserve result metadata"],
            acceptance_tests=["Result code is 1000"],
            open_questions=[],
            source_refs=[valid, *invalid],
        )
        with self.assertRaises(ValueError) as rejected:
            handoff.accept(
                state,
                value,
                {"output": None},
                check_code_refs=lambda *_: self.fail("Invalid citations must still refuse acceptance"),
                queue=lambda *a, **k: self.fail("Rejected requirements must not advance"),
            )
        message = str(rejected.exception)
        for citation in invalid:
            self.assertIn(citation, message)
        self.assertNotIn(valid, message)
        self.assertIn("Retain valid inspected references", message)
        self.assertEqual([valid, *invalid], value["source_refs"])
        self.assertNotIn("requirements_handoff", state)

    def test_catalog_bug_confirms_requirements_and_keeps_real_questions(self):
        import autocode_requirements_review as review

        from tests.saved_diagnosis import state_for
        from tests.test_requirements_handoff import QUESTION, report

        catalog.add_root(self.repo.parent)
        state = {**state_for(self.state["workspace"]), "run_dir": self.state["run_dir"]}
        state["settings"]["spec_first"] = True
        value = report(
            intended_outcome="Readable history",
            required_behaviors=["Preserve result metadata"],
            acceptance_tests=["Result code is 1000"],
            open_questions=[],
        )
        state["requirements_handoff"] = {"report": value}
        confirmation = review.review_question(state)
        self.assertEqual([confirmation], review.questions(state))
        state["answers"] = {confirmation["id"]: {"text": "plan"}}
        self.assertEqual([], review.questions(state))
        value["open_questions"] = [QUESTION]
        self.assertEqual([QUESTION], review.questions(state))
