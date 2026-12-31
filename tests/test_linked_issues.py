"""Linked origin GitHub issue and pull-request intake (#3344)."""

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import autocode_brief_obligations as brief_obligations
import autocode_goals as goals
import autocode_linked_issues as linked_issues
import autocode_report_repair_context as report_repair_context
import autocode_requirements_handoff as requirements_handoff
import autocode_source_log as source_log
import autocode_source_trace as source_trace
from units import autoplanner

from tests import GIT_TEST_CONFIG


def _init_origin_repo(root: Path, remote_url: str) -> None:
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    for key, value in GIT_TEST_CONFIG.items():
        subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test User"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(root), "remote", "add", "origin", remote_url], check=True)


class _GitHubFixtureHandler(BaseHTTPRequestHandler):
    routes: dict[str, tuple[int, object]] = {}
    requests: list[str] = []

    def log_message(self, format, *args):  # noqa: A002 - BaseHTTPRequestHandler signature
        return

    def do_GET(self):
        self.__class__.requests.append(self.path)
        status, payload = self.__class__.routes.get(self.path, (404, {"message": "Not Found"}))
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _serve_github(routes: dict[str, tuple[int, object]]):
    class Handler(_GitHubFixtureHandler):
        pass

    Handler.routes = routes
    Handler.requests = []
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, Handler


class ExtractLinksTests(unittest.TestCase):
    def test_ignores_non_url_phrases_and_short_refs(self):
        self.assertEqual([], linked_issues.extract_links("pick an issue for me and fix #42"))
        self.assertEqual([], linked_issues.extract_links("See https://github.com/acme/widget/issues/new"))
        self.assertEqual([], linked_issues.extract_links("See http://github.com/acme/widget/issues/42"))

    def test_skips_preformatted_issue_briefs(self):
        formatted = "Resolve GitHub issue acme/widget#42: Bug\nURL: https://github.com/acme/widget/issues/42\n"
        self.assertEqual([], linked_issues.extract_links(formatted))

    def test_extracts_unique_issue_and_pr_links_with_safe_ids(self):
        text = (
            "Fix https://github.com/acme/widget/issues/42#issuecomment-99, "
            "compare https://github.com/acme/widget/pull/77."
        )
        links = linked_issues.extract_links(text)
        self.assertEqual(["issue:acme:widget:42", "pr:acme:widget:77"], [row["id"] for row in links])
        self.assertEqual(["issues", "pull"], [row["route"] for row in links])

    def test_resolves_origin_issue_and_pr_numbers_for_reviews_without_false_positives(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _init_origin_repo(root, "git@github.com:acme/widget.git")
            for raw, expected_url in (
                ("Review issue #4549.", "https://github.com/acme/widget/issues/4549"),
                ("Review issue 4549", "https://github.com/acme/widget/issues/4549"),
                ("Review #4549", "https://github.com/acme/widget/issues/4549"),
                ("Review acme/widget#4549", "https://github.com/acme/widget/issues/4549"),
                ("Review PR #77", "https://github.com/acme/widget/pull/77"),
            ):
                with self.subTest(raw=raw):
                    resolved = linked_issues.resolve_review_refs(root, raw)
                    self.assertIn(expected_url, resolved)
                    self.assertFalse(resolved.startswith("Resolve GitHub"))
                    self.assertEqual(resolved, linked_issues.resolve_review_refs(root, resolved))
            for untouched in (
                "Review section #2 of docs/design.md and `issue #42`.",
                "Review other/repo#9.",
                "Review https://github.com/acme/widget/issues/4549.",
            ):
                with self.subTest(untouched=untouched):
                    self.assertEqual(untouched, linked_issues.resolve_review_refs(root, untouched))


class LinkedIssueIntakeTests(unittest.TestCase):
    def test_review_fetches_only_missing_pinned_objects_without_moving_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            upstream, clone = root / "upstream", root / "clone"
            upstream.mkdir()
            _init_origin_repo(upstream, "https://github.com/acme/widget.git")
            git = linked_issues.util.git
            git(root, "clone", "-q", str(upstream), str(clone))
            before = git(clone, "show-ref")
            base = git(clone, "rev-parse", "HEAD")
            (upstream / "CONTEXT.md").write_text("Proposed rules")
            git(upstream, "add", "CONTEXT.md")
            git(upstream, "commit", "-qm", "proposed")
            head = git(upstream, "rev-parse", "HEAD")
            git(upstream, "commit", "-qm", "later", "--allow-empty")
            (clone / "dirty").write_text("local")
            self.assertEqual("", git(clone, "cat-file", "-t", head, check=False))
            pull = {"id": "pr:acme:widget:77", "base_commit": base, "head_commit": head}
            with patch.object(source_log, "review_issues", return_value=([pull], "")):
                source_log.prepare_review_revisions({"workspace": str(clone)})
                self.assertEqual("Proposed rules", git(clone, "show", head + ":CONTEXT.md"))
                self.assertEqual(before, git(clone, "show-ref"))
                self.assertFalse((clone / ".git/FETCH_HEAD").exists())
                self.assertEqual("?? dirty", git(clone, "status", "--short"))
                with patch.object(linked_issues.util, "git", wraps=git) as calls:
                    source_log.prepare_review_revisions({"workspace": str(clone)})
                    self.assertFalse(any("fetch" in call.args for call in calls.call_args_list))

    def test_ambiguous_review_never_fetches_and_missing_objects_never_use_head(self):
        rows = [{"id": "pr:acme:widget:1", "base_commit": "a" * 40, "head_commit": "b" * 40}]
        with (
            patch.object(source_log, "review_issues", return_value=(rows, "ambiguous")) as sources,
            patch.object(linked_issues.util, "git", return_value="") as git,
        ):
            source_log.prepare_review_revisions({"workspace": "."})
            git.assert_not_called()
            sources.return_value = (rows, "")
            git.side_effect = ["", ValueError("offline"), "commit"]
            source_log.prepare_review_revisions({"workspace": "."})
            self.assertEqual(["cat-file", "fetch", "cat-file"], [call.args[1] for call in git.call_args_list])
            self.assertEqual(("origin", "a" * 40), git.call_args_list[1].args[-2:])

    def test_review_diff_shows_the_existing_case_next_to_a_new_one(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _init_origin_repo(root, "https://github.com/acme/widget.git")
            git = linked_issues.util.git
            cases = root / "spec.rb"
            existing = '  it "keeps precision" do'
            cases.write_text("describe 'numbers' do\n" + existing + "\n" + "    check\n" * 16 + "  end\nend\n")
            git(root, "add", "spec.rb")
            git(root, "commit", "-qm", "base")
            base = git(root, "rev-parse", "HEAD")
            cases.write_text(cases.read_text().removesuffix("end\n") + "  it 'rounds' do\n  end\nend\n")
            git(root, "commit", "-qam", "proposal")
            head = git(root, "rev-parse", "HEAD")
            git(root, "checkout", "-q", base)
            self.assertNotIn(existing, git(root, "diff", "-U3", base, head))
            pull = {"id": "pr:acme:widget:77", "base_commit": base, "head_commit": head, "text": "Round"}
            with patch.object(source_log, "review_issues", return_value=([pull], "")):
                intake = report_repair_context.requirements_sources(
                    {"settings": {"review_only": True}}, "requirements_gather"
                )
                self.assertNotIn("review_context_diff", intake)
                self.assertIn("review_scope", intake)
                for stage in ("draft_plan", "review_plan", "builder", "tester", "review_completion"):
                    packet = {}
                    source_log.add_linked_context({"settings": {"review_only": True}}, packet, stage)
                    command = packet["review_context_diff"]
                    self.assertEqual("git", command[0])
                    diff = git(root, *command[1:])
                    self.assertIn(existing, diff)
                    self.assertIn("+  it 'rounds'", diff)

    def test_review_passes_one_source_inventory_to_every_stage(self):
        state = {"settings": {"review_only": True}}
        pr = {
            "id": "pr:acme:widget:77",
            "text": "Resolve GitHub pull request acme/widget#77\n\nPull request description:\n\n> Fixes #42\n> - No trailing bytes\n> - Empty inputs\n>\n> `run unit` and `lint src` pass.\n\nReviews (1):\n\n> [... 17 more characters not shown]",
        }
        issue = {
            "id": "issue:acme:widget:42",
            "text": "Issue description:\n\n> ## Reproduction\n> Sample\n> ## Expected\n> Keeps zero bytes.",
        }
        with patch.object(source_log, "review_issues", return_value=([pr, issue], "")):
            for stage in ("requirements_gather", "draft_plan", "review_plan", "builder", "tester", "review_completion"):
                packet = {}
                source_log.add_linked_context(state, packet, stage)
                self.assertNotIn("review_context_diff", packet)
                scope = packet["review_scope"]
                self.assertEqual(
                    ["Fixes #42", "- No trailing bytes", "- Empty inputs", "`run unit` and `lint src` pass."],
                    scope["description"],
                )
                self.assertEqual(["## Reproduction", "## Expected"], scope["issues"][issue["id"]])
                self.assertEqual([{"source": pr["id"], "omitted_characters": 17}], scope["truncated"])
                self.assertNotIn("Reviews (1)", str(scope))
            repair = report_repair_context.requirements_sources(state, "requirements_gather")
            self.assertEqual(scope, repair["review_scope"])
            packet = {}
            source_log.add_linked_context({}, packet, "builder")
            self.assertNotIn("review_scope", packet)

    def test_origin_issue_and_pr_fetched_grounded_and_citable(self):
        server, handler = _serve_github(
            {
                "/repos/acme/widget/issues/42": (
                    200,
                    {
                        "number": 42,
                        "title": "Parser drops trailing zeros",
                        "html_url": "https://github.com/acme/widget/issues/42",
                        "body": "The `parse()` helper must never drop trailing zero\nbytes when `strict=True`.",
                        "labels": [{"name": "bug"}],
                        "comments": 1,
                    },
                ),
                "/repos/acme/widget/issues/42/comments?per_page=30&page=1": (
                    200,
                    [
                        {
                            "user": {"login": "reporter"},
                            "created_at": "2026-11-10T10:00:00Z",
                            "body": "Bystander note that must stay optional to cite.",
                        }
                    ],
                ),
                "/repos/acme/widget/pulls/77": (
                    200,
                    {
                        "number": 77,
                        "title": "Add strict parser flag",
                        "html_url": "https://github.com/acme/widget/pull/77",
                        "body": "Preserve 2 decimal places on `format_price()`.",
                        "comments": 1,
                    },
                ),
                "/repos/acme/widget/issues/77/comments?per_page=30&page=1": (200, []),
            }
        )
        try:
            with (
                tempfile.TemporaryDirectory() as directory,
                patch.dict(os.environ, {"AUTOCODE_GITHUB_API": f"http://127.0.0.1:{server.server_port}"}),
            ):
                root = Path(directory)
                _init_origin_repo(root, "https://github.com/acme/widget.git")
                state = {
                    "workspace": str(root),
                    "task": (
                        "Fix https://github.com/acme/widget/issues/42 "
                        "(do not fetch https://github.com/other/repo/issues/9)."
                    ),
                    "user_events": [],
                    "brief_feedback": [],
                    "answers": {},
                }
                source_log.seed(state)
                ids = [row["id"] for row in state["source_log"]]
                self.assertEqual(["task:0", "issue:acme:widget:42"], ids)
                issue_rec = state["source_log"][1]
                self.assertEqual("linked issue", issue_rec["kind"])
                self.assertEqual("https://github.com/acme/widget/issues/42", issue_rec["url"])
                self.assertTrue(issue_rec.get("fetched_at"))
                self.assertEqual(hashlib.sha256(issue_rec["text"].encode()).hexdigest(), issue_rec["sha256"])
                # Non-origin repo was never queried.
                self.assertFalse(any("/other/repo/" in path for path in handler.requests))

                # Quote grounding works even across Markdown `> ` prefixes and without out_of_scope noise.
                self.assertTrue(any("issue #42" in t or "Parser drops" in t for t in goals.source_texts(state)))
                self.assertEqual(1, len(goals.scan_texts(state)))

                req_report = {
                    "job": "bugfix",
                    "summary": "Keep trailing zero bytes in parse() when strict=True (#42).",
                    "intended_outcome": "Keep trailing zero bytes in parse() when strict=True.",
                    "required_behaviors": ["parse() keeps trailing zero bytes when strict=True."],
                    "important_failure_cases": [],
                    "scope_exclusions": [],
                    "constraints": [],
                    "permission_boundaries": [],
                    "accepted_assumptions": [],
                    "delegated_decisions": [],
                    "acceptance_tests": ["pytest proves parse() preserves trailing zero bytes when strict=True."],
                    "open_questions": [],
                    "ignored_statements": [],
                    "ignored_requirements": [],
                    "source_refs": ["task", "issue:acme:widget:42"],
                    "requirements": [
                        {
                            "id": "R1",
                            "text": "Keep trailing zero bytes in parse() when strict=True",
                            "source_quote": "The `parse()` helper must never drop trailing zero bytes when `strict=True`.",
                        },
                        {
                            "id": "R0",
                            "text": "Fix origin issue #42 without fetching external-repo URLs.",
                            "source_quote": (
                                "Fix https://github.com/acme/widget/issues/42 "
                                "(do not fetch https://github.com/other/repo/issues/9)."
                            ),
                        },
                    ],
                }
                requirements_handoff.accept(
                    state,
                    req_report,
                    {"output": str(root / "req.json")},
                    check_code_refs=lambda *_a, **_k: None,
                    queue=lambda *_a, **_k: None,
                )
                self.assertIn("strict=True", state["requirements_handoff"]["report"]["requirements"][0]["source_quote"])

                # Later feedback referencing an origin PR also enters source_log and authenticates it.
                feedback_event = {
                    "kind": "brief_feedback",
                    "id": "feedback-pr77",
                    "actor": "user_cli",
                    "text": "Also align with https://github.com/acme/widget/pull/77.",
                }
                source_log.save_feedback(state, feedback_event)
                self.assertIn("pr:acme:widget:77", [row["id"] for row in source_log.sources(state)])

                # Repair context & planner handoff expose linked_issues.
                repair_ctx = report_repair_context.requirements_sources(state, "requirements_gather")
                self.assertEqual(
                    ["issue:acme:widget:42", "pr:acme:widget:77"],
                    [row["id"] for row in repair_ctx["linked_issues"]],
                )

                # Plan acceptance & SourceTrace validate without requiring bystander comment exclusions,
                # while still enforcing survival of cited linked-issue literals and negations.
                events_path = root / "review.jsonl"
                output_path = root / "review.json"
                events_path.write_text('{"type":"turn.completed"}\n')
                review_record = {"stage": "review_plan", "events": str(events_path), "output": str(output_path)}
                records = brief_obligations.sources(state)
                body = {
                    "intended_outcome": "Keep trailing zero bytes and preserve 2 decimal places.",
                    "intended_user": "Library callers",
                    "deliverables": ["Updated parser and formatter"],
                    "required_behaviors": [
                        "The `parse()` helper must never drop trailing zero bytes when `strict=True`.",
                        "Preserve 2 decimal places on `format_price()`.",
                    ],
                    "important_failure_cases": [],
                    "scope_exclusions": [],
                    "constraints": [],
                    "permission_boundaries": [],
                    "accepted_assumptions": [],
                    "delegated_decisions": [],
                    "acceptance_criteria": [
                        {
                            "id": "C1",
                            "criterion": (
                                "test: test_trailing_zero verifies `parse()` must never drop trailing zero bytes "
                                "when `strict=True` and matches `format_price()` to 2 decimal places."
                            ),
                            "verification_method": "pytest",
                            "human_review": False,
                            "sources": [
                                {"source_id": "task:0", "quote": state["task"]},
                                {
                                    "source_id": "feedback:feedback-pr77",
                                    "quote": "Also align with https://github.com/acme/widget/pull/77.",
                                },
                                {
                                    "source_id": "issue:acme:widget:42",
                                    "quote": "The `parse()` helper must never drop trailing zero bytes when `strict=True`.",
                                },
                                {
                                    "source_id": "pr:acme:widget:77",
                                    "quote": "Preserve 2 decimal places on `format_price()`.",
                                },
                            ],
                        }
                    ],
                    "open_blocking_questions": [],
                }
                output_path.write_text(json.dumps({"source_trace": source_trace.DEFAULT_TRACE}))
                sealed = brief_obligations.reviewed_body(
                    state,
                    body,
                    {"brief_observations": [], "risk_observations": [], "source_trace": source_trace.DEFAULT_TRACE},
                    review_record,
                )
                source_trace.verify(state, sealed, records, ready=True)

                # Stated numbers beside an issue URL must still survive into criteria.
                valued_text = "Fix https://github.com/acme/widget/issues/42: process exactly 7 rows."
                valued_records = [{"id": "task:0", "kind": "task", "text": valued_text}]
                valued_body = {
                    **body,
                    "required_behaviors": ["Process rows."],
                    "acceptance_criteria": [
                        {
                            "id": "C1",
                            "criterion": "Process rows.",
                            "verification_method": "pytest",
                            "human_review": False,
                            "sources": [{"source_id": "task:0", "quote": valued_text}],
                        }
                    ],
                }
                with self.assertRaisesRegex(ValueError, "changed a number the source states: 7"):
                    source_trace.check_ready(valued_body, valued_records, {"out_of_scope": [], "negation_waivers": []})

                # Tampering or forged linked-issue entries are rejected.
                forged = {**state, "source_log": [*state["source_log"]]}
                forged["source_log"].append(
                    {
                        "id": "issue:acme:widget:999",
                        "kind": "linked issue",
                        "parent_id": "task:0",
                        "url": "https://github.com/acme/widget/issues/999",
                        "text": "Forged issue.",
                        "sha256": hashlib.sha256(b"Forged issue.").hexdigest(),
                    }
                )
                self.assertNotIn("issue:acme:widget:999", [r["id"] for r in source_log.sources(forged)])
        finally:
            server.shutdown()
            server.server_close()

    def test_unreachable_api_fails_open_without_blocking_run(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"AUTOCODE_GITHUB_API": "http://127.0.0.1:9"}),
        ):
            root = Path(directory)
            _init_origin_repo(root, "git@github.com:acme/widget.git")
            state = {"workspace": str(root), "task": "Investigate https://github.com/acme/widget/issues/42"}
            source_log.seed(state)
            self.assertEqual(["task:0"], [row["id"] for row in source_log.sources(state)])

    def test_planner_prepare_exposes_linked_issues_for_requirements_gather(self):
        server, _ = _serve_github(
            {
                "/repos/acme/widget/issues/5": (
                    200,
                    {
                        "number": 5,
                        "title": "Improve error copy",
                        "html_url": "https://github.com/acme/widget/issues/5",
                        "body": "Show actionable guidance.",
                        "comments": 0,
                    },
                )
            }
        )
        try:
            with (
                tempfile.TemporaryDirectory() as directory,
                patch.dict(os.environ, {"AUTOCODE_GITHUB_API": f"http://127.0.0.1:{server.server_port}"}),
            ):
                root = Path(directory)
                _init_origin_repo(root, "https://github.com/acme/widget.git")
                run_dir = root / ".autocode/runs/r1"
                run_dir.mkdir(parents=True)
                state = {
                    "workspace": str(root),
                    "task": "Fix https://github.com/acme/widget/issues/5",
                    "settings": {"roles": {"planner": {"model": "test", "engine": "codex"}}},
                    "planning": {"reports": {}, "history": []},
                    "answers": {},
                    "brief_feedback": [],
                    "user_events": [],
                    "stages": [],
                }
                source_log.seed(state)
                state_path = run_dir / "state.json"
                state_path.write_text(json.dumps(state))
                req = autoplanner.prepare(state, "requirements_gather", str(state_path), run_dir)
                self.assertIn("linked_issues", req.prompt)
                self.assertIn("issue:acme:widget:5", req.prompt)
        finally:
            server.shutdown()
            server.server_close()

    def test_pr_review_auto_detects_branch_pr_follows_one_hop_issues_and_renders_reviews(self):
        server, handler = _serve_github(
            {
                "/repos/acme/widget/pulls?state=open&head=acme%3Afeat%2Fstrict-parse&per_page=10": (
                    200,
                    [{"number": 77, "title": "Add strict parser flag"}],
                ),
                "/repos/acme/widget/pulls/77": (
                    200,
                    {
                        "number": 77,
                        "title": "Add strict parser flag",
                        "html_url": "https://github.com/acme/widget/pull/77",
                        "body": "Fixes #42 and closes acme/widget#43. Resolves #44. Related #45.\n\nSee also `issue #99` and PR #78.",
                        "base": {"sha": "a" * 40},
                        "head": {"sha": "b" * 40},
                        "comments": 1,
                        "review_comments": 1,
                    },
                ),
                "/repos/acme/widget/issues/77/comments?per_page=30&page=1": (
                    200,
                    [
                        {
                            "user": {"login": "commenter"},
                            "created_at": "2026-12-20T10:00:00Z",
                            "body": "Bystander comment mentioning #999 must not trigger 1-hop fetch.",
                        }
                    ],
                ),
                "/repos/acme/widget/pulls/77/reviews?per_page=30&page=1": (
                    200,
                    [
                        {
                            "user": {"login": "reviewer1"},
                            "state": "CHANGES_REQUESTED",
                            "submitted_at": "2026-12-21T08:00:00Z",
                            "body": "Check empty buffer handling.",
                        }
                    ],
                ),
                "/repos/acme/widget/pulls/77/comments?per_page=30&page=1": (
                    200,
                    [
                        {
                            "user": {"login": "reviewer1"},
                            "path": "src/parser.py",
                            "line": 18,
                            "created_at": "2026-12-21T08:01:00Z",
                            "body": "Off-by-one when buffer is empty.",
                        }
                    ],
                ),
                "/repos/acme/widget/issues/42": (
                    200,
                    {
                        "number": 42,
                        "title": "Parser drops trailing zeros",
                        "html_url": "https://github.com/acme/widget/issues/42",
                        "body": "Keep trailing zero bytes; related to #500 (must not 2-hop fetch #500).",
                        "comments": 0,
                    },
                ),
                "/repos/acme/widget/issues/43": (
                    200,
                    {
                        "number": 43,
                        "title": "Document strict parser flag",
                        "html_url": "https://github.com/acme/widget/issues/43",
                        "body": "Add docstring and CLI note for --strict.",
                        "comments": 0,
                    },
                ),
            }
        )
        try:
            with (
                tempfile.TemporaryDirectory() as directory,
                patch.dict(os.environ, {"AUTOCODE_GITHUB_API": f"http://127.0.0.1:{server.server_port}"}),
            ):
                root = Path(directory)
                _init_origin_repo(root, "https://github.com/acme/widget.git")
                subprocess.run(["git", "-C", str(root), "checkout", "-q", "-b", "feat/strict-parse"], check=True)

                resolved = linked_issues.resolve_review_refs(root, "Please review this PR before merge.")
                self.assertIn("https://github.com/acme/widget/pull/77", resolved)

                state = {
                    "workspace": str(root),
                    "task": resolved,
                    "user_events": [],
                    "brief_feedback": [],
                    "answers": {},
                }
                source_log.seed(state)
                live_ids = [row["id"] for row in source_log.sources(state)]
                self.assertEqual(
                    ["task:0", "pr:acme:widget:77", "issue:acme:widget:42", "issue:acme:widget:43"],
                    live_ids,
                )
                linked = {row["id"]: row["text"] for row in source_log.linked_issue_records(state)}
                self.assertIn("Reviews (1):", linked["pr:acme:widget:77"])
                self.assertIn("@reviewer1 [CHANGES_REQUESTED]", linked["pr:acme:widget:77"])
                self.assertIn("Inline review comments (1):", linked["pr:acme:widget:77"])
                self.assertIn("on src/parser.py:18", linked["pr:acme:widget:77"])
                self.assertIn("Keep trailing zero bytes", linked["issue:acme:widget:42"])
                self.assertIn("Add docstring and CLI note", linked["issue:acme:widget:43"])
                pr = source_log.linked_issue_records(state)[0]
                self.assertEqual(("a" * 40, "b" * 40), (pr["base_commit"], pr["head_commit"]))
                self.assertEqual(["issue:acme:widget:44"], pr["unavailable_requirements"])
                self.assertIn("issue:acme:widget:45", pr["unavailable_references"])
                # A later review must fetch the PR again, even when its URL is unchanged.
                state["settings"] = {"review_only": True}
                pr_route = "/repos/acme/widget/pulls/77"
                changed_pr = {**handler.routes[pr_route][1], "head": {"sha": "c" * 40}}
                handler.routes[pr_route] = (200, changed_pr)
                event = {"kind": "brief_feedback", "id": "again", "actor": "user_cli", "text": resolved}
                source_log.save_feedback(state, event, retain=False)
                pr = source_log.linked_issue_records(state)[0]
                self.assertEqual("c" * 40, pr["head_commit"])

                # An unavailable refresh cannot quietly reuse the old PR or its issues.
                handler.routes[pr_route] = (404, {"message": "not found"})
                event = {**event, "id": "unavailable"}
                source_log.save_feedback(state, event, retain=False)
                rows = source_log.linked_issue_records(state)
                self.assertTrue(rows[0]["unavailable"])
                self.assertNotIn("head_commit", rows[0])
                self.assertFalse(any(row["id"].startswith("issue:") for row in rows))
                import autocode_review_only as review_only

                report = root / review_only.REPORT
                report.parent.mkdir()
                report.write_text(json.dumps({"verdict": "approve", "findings": []}))
                self.assertTrue(review_only.check_writes(state, {"changed_files": [review_only.REPORT]}, root))
                self.assertIn("pull request", review_only.builder_note(state).lower())

                # A different PR in a later turn must not inherit the first PR's sources.
                second_route = "/repos/acme/widget/pulls/88"
                handler.routes[second_route] = (
                    200,
                    {
                        **changed_pr,
                        "number": 88,
                        "html_url": "https://github.com/acme/widget/pull/88",
                        "body": "No linked issues.",
                    },
                )
                handler.routes["/repos/acme/widget/issues/88/comments?per_page=30&page=1"] = (200, [])
                handler.routes["/repos/acme/widget/pulls/88/reviews?per_page=30&page=1"] = (200, [])
                handler.routes["/repos/acme/widget/pulls/88/comments?per_page=30&page=1"] = (200, [])
                say = "Review https://github.com/acme/widget/pull/88."
                event = {**event, "id": "other", "text": say}
                source_log.save_feedback(state, event, retain=False)
                state["turns"] = [{"say": say, "event_id": "other"}]
                rows, missing = source_log.review_issues(state)
                self.assertFalse(missing)
                self.assertEqual(["pr:acme:widget:88"], [row["id"] for row in rows])
                # Code-fenced #99, bystander-comment #999, PR #78, and 2-hop #500 were never fetched as issues.
                for skipped in ("/issues/99", "/issues/999", "/issues/500", "/issues/78"):
                    self.assertFalse(any(skipped in path for path in handler.requests), skipped)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
