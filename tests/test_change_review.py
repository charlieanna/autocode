"""`autocode verify`'s review by another vendor's model (autocode_change_review), with scripted tools."""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import autocode_change_check as change_check
import autocode_change_review as change_review
import autocode_multicomponent as mc


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def answer(*findings, verdict=None):
    rows = [{"file": f, "lines": [3, 4], "severity": s, "summary": text} for f, s, text in findings]
    blocking = any(row["severity"] == "blocking" for row in rows)
    return {
        "verdict": verdict or ("request_changes" if blocking else "approve"),
        "summary": "One sentence.",
        "findings": rows,
    }


class Project(unittest.TestCase):
    def setUp(self):
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"
        self.root.mkdir()
        (self.root / "calc.py").write_text("def sub(a, b):\n    return a - b\n", encoding="utf-8")
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.base = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        (self.root / "calc.py").write_text("def sub(a, b):\n    return b - a\n", encoding="utf-8")
        (self.root / "new.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.evidence = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.launches = []

    def scripted(self, result):
        def execute(**launch):
            self.launches.append(launch)
            return result

        return execute

    def reviewer(self, **reviewer):
        chosen = {"provider": "codex", "label": "Codex", "model": "gpt-test", "independent": True} | reviewer
        return lambda tool, workspace: chosen

    def run_review(self, result, **options):
        tests = {"changed_files": ["calc.py", "new.py"], "regressions": ["tests.T.test_sub"], "test_command": "t"}
        tests |= {
            "lost_tests": ["tests.T.test_gone"],
            "other_failures": ["Existing tests were removed: t.py::test_gone"],
        }
        return change_review.review(
            self.root,
            self.base,
            tests,
            self.evidence,
            producer_given="claude",
            choose_reviewer=options.pop("choose_reviewer", self.reviewer()),
            execute=self.scripted(result),
            **options,
        )


class ReviewTests(Project):
    def test_ac21_verify_reviewer_is_marked(self):
        bin_dir = self.root.parent / "bin"
        bin_dir.mkdir()
        captured = bin_dir / "environment.json"
        codex = bin_dir / "codex"
        codex.write_text(
            "#!/bin/sh\n"
            f"exec {shlex.quote(sys.executable)} -c "
            + shlex.quote("import json, os, sys; json.dump(dict(os.environ), open(sys.argv[1], 'w'))")
            + f" {shlex.quote(str(captured))}\n",
            encoding="utf-8",
        )
        codex.chmod(0o755)
        record = change_review.review(
            self.root,
            self.base,
            {"changed_files": ["calc.py", "new.py"]},
            self.evidence,
            producer_given="claude",
            choose_reviewer=self.reviewer(),
            environ={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        )
        self.assertEqual("codex", record["provider"])
        self.assertTrue(captured.is_file(), record)
        self.assertEqual("1", json.loads(captured.read_text(encoding="utf-8")).get("AUTOCODE_STAGE"))

    def test_blocking_findings_count_and_the_call_is_read_only_with_the_diff_and_the_test_results(self):
        report = answer(("calc.py", "blocking", "sub(5, 3) returns -2"), ("new.py", "advisory", "unused"))
        record = self.run_review({"report": report, "exit_code": 0, "timed_out": False})
        self.assertEqual(
            (1, "request_changes", "Codex", "gpt-test"),
            (record["blocking"], record["verdict"], record["reviewer"], record["model"]),
        )
        self.assertEqual(report["findings"], record["findings"])
        [launch] = self.launches
        self.assertFalse(launch["allow_write"])
        self.assertEqual(change_review.SCHEMA, launch["schema"])
        self.assertEqual(self.evidence / "review", launch["directory"])
        self.assertIn("-    return a - b\n+    return b - a", launch["prompt"])
        self.assertIn("+VALUE = 1", launch["prompt"])  # an untracked file is part of the change
        self.assertIn('"tests.T.test_sub"', launch["prompt"])
        # What the replay found beyond a failing test (#4386) is evidence for the reviewer too.
        self.assertIn('"tests.T.test_gone"', launch["prompt"])
        self.assertIn("Existing tests were removed: t.py::test_gone", launch["prompt"])
        self.assertEqual("high", launch["effort"])  # Codex's launch names a level

    def test_an_answer_that_does_not_fit_is_not_established_and_never_a_pass(self):
        bad = {"verdict": "looks fine", "summary": "x", "findings": []}
        for result in (
            {"report": bad, "timed_out": False},
            {"report": None, "report_error": "no final message", "timed_out": False},
            {"report": None, "timed_out": True},
        ):
            with self.subTest(result=result):
                record = self.run_review(result)
                self.assertEqual((0, []), (record["blocking"], record["findings"]))
                self.assertNotIn("verdict", record)
                self.assertEqual(1, len(record["unverified"]))

    def test_no_reviewer_means_no_call_and_the_reason_is_reported(self):
        record = self.run_review({}, choose_reviewer=lambda tool, workspace: {"unavailable": "none signed in"})
        self.assertEqual([], self.launches)
        self.assertEqual((None, ["none signed in"]), (record["reviewer"], record["unverified"]))

    def test_a_launch_failure_is_reported_not_raised(self):
        def execute(**launch):
            raise RuntimeError("Codex subscription probe requires ChatGPT login\nmore")

        record = change_review.review(
            self.root,
            self.base,
            {},
            self.evidence,
            producer_given="claude",
            choose_reviewer=self.reviewer(),
            execute=execute,
        )
        self.assertEqual(
            ["The review could not run: Codex subscription probe requires ChatGPT login"], record["unverified"]
        )

    def test_a_long_diff_is_cut_at_a_file_boundary(self):
        (self.root / "other.py").write_text("X = 2\n" * 50, encoding="utf-8")
        whole, cut = change_review.diff_text(self.root, self.base)
        self.assertFalse(cut)
        part, cut = change_review.diff_text(self.root, self.base, limit=whole.index("diff --git a/other.py") + 20)
        self.assertTrue(cut)
        self.assertTrue(whole.startswith(part) and "other.py" not in part.split("\n")[-1])
        self.assertNotIn("X = 2", part)

    def test_ac8_files_limits_the_reviewed_diff(self):
        record = self.run_review({"report": answer(), "exit_code": 0, "timed_out": False}, files=["calc.py"])
        [launch] = self.launches
        self.assertIn("-    return a - b\n+    return b - a", launch["prompt"])
        self.assertNotIn("+VALUE = 1", launch["prompt"])
        self.assertEqual(["calc.py"], record["files"])

    def test_ac12_goal_is_the_requirement_and_nothing_else_reaches_the_prompt(self):
        tests = {"changed_files": ["calc.py"]}
        with_goal = change_review.prompt(tests, "abc", "d", False, goal="Make sub return a - b")
        without_goal = change_review.prompt(tests, "abc", "d", False, goal=None)
        self.assertRegex(with_goal, r"(?m)^## The requirement\n+Make sub return a - b$")
        removed = re.sub(r"## The requirement\n+Make sub return a - b\n*", "", with_goal, count=1)
        if removed != without_goal:
            removed = re.sub(r"\n+## The requirement\n+Make sub return a - b\n*", "", with_goal, count=1)
        self.assertEqual(without_goal, removed)
        record = self.run_review({"report": answer(), "exit_code": 0, "timed_out": False}, goal="Make sub return a - b")
        [launch] = self.launches
        self.assertIn("Make sub return a - b", launch["prompt"])
        self.assertEqual("Make sub return a - b", record["goal"])

    def test_ac25_a_scoped_prompt_names_only_the_selected_files(self):
        tests = {"changed_files": ["a.py", "b.py", "c.py"]}
        scoped = change_review.prompt(tests, "abc", "d", True, files=["a.py", "b.py"])
        self.assertIn("Changed files: a.py, b.py", scoped)
        self.assertIn("read the remaining files under review in the repository: a.py, b.py", scoped)
        self.assertNotIn("c.py", scoped)
        whole = change_review.prompt(tests, "abc", "d", True)
        self.assertIn("Changed files: a.py, b.py, c.py", whole)
        self.assertIn("read the remaining changed files in the repository", whole)

    def test_ac26_the_detected_caller_reaches_the_second_vendor_table(self):
        tests = {"changed_files": ["calc.py", "new.py"]}
        result = {"report": answer(), "exit_code": 0, "timed_out": False}

        def run_with_env(env):
            seen = []

            def stub(args, tool, **checks):
                seen.append(tool)
                provider = change_review.second_vendor.SECOND_VENDORS[tool][0][0]
                return {"provider": provider, "label": provider.title(), "roles": {"completion": "m"}}

            with mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "on"}):
                record = change_review.review(
                    self.root,
                    self.base,
                    tests,
                    self.evidence,
                    environ=env,
                    choose_reviewer=lambda tool, workspace: change_review.choose(tool, workspace, decide=stub),
                    execute=self.scripted(result),
                )
            return seen, record

        seen, record = run_with_env({"CLAUDECODE": "1", "GEMINI_CLI": "1"})
        self.assertEqual(["gemini"], seen)
        self.assertEqual("gemini", record["producer"])
        self.assertEqual("started from Gemini CLI", record["producer_known_by"])
        self.assertEqual("claude", record["provider"])

        seen, record = run_with_env({"CLAUDECODE": "1", "CODEX_THREAD_ID": "u"})
        self.assertEqual(["codex"], seen)
        self.assertEqual("claude", record["provider"])

        seen, record = run_with_env({"CLAUDECODE": "1", "ANTIGRAVITY_AGENT": "1"})
        self.assertEqual(["agy"], seen)
        self.assertEqual("claude", record["provider"])

        (self.root / ".autocode").mkdir(exist_ok=True)
        (self.root / ".autocode" / "config.toml").write_text('engine = "codex"\n', encoding="utf-8")
        seen, record = run_with_env({"CODEX_THREAD_ID": "u", "ANTIGRAVITY_AGENT": "1", "CLAUDECODE": "1"})
        self.assertEqual(["codex"], seen)
        self.assertIn("Codex and Antigravity CLI markers are both set", record["producer_known_by"])
        self.assertEqual("claude", record["provider"])


class StagingTests(unittest.TestCase):
    """diff_text through the shared scratch-index plumbing: never `git add`, whose
    :(exclude).autocode pathspec exits 1 wherever .autocode is ignored (AC1), and the
    not-ignored repository keeps working for both it and _snapshot_commit (AC3)."""

    def repository(self, ignored: str):
        """One base commit, then a modified tracked file, an untracked notes/new.txt
        holding ``hello``, and run state under .autocode/, ignored by .gitignore or .git/info/exclude."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"
        root.mkdir()
        (root / "calc.py").write_text("def sub(a, b):\n    return a - b\n", encoding="utf-8")
        if ignored == "gitignore":
            (root / ".gitignore").write_text(".autocode\n", encoding="utf-8")
        git(root, "init", "-q")
        git(root, "add", "-A")
        git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        if ignored == "info/exclude":
            exclude = root / ".git" / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)  # a template-less git init makes no info/
            existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
            exclude.write_text(existing + "\n.autocode\n", encoding="utf-8")
        (root / "calc.py").write_text("def sub(a, b):\n    return b - a\n", encoding="utf-8")
        (root / "notes").mkdir()
        (root / "notes" / "new.txt").write_text("hello\n", encoding="utf-8")
        (root / ".autocode").mkdir()
        (root / ".autocode" / "run.json").write_text("x\n", encoding="utf-8")
        return root, base

    def plain_repository(self):
        """The AC3/AC4 fixture: nothing ignores .autocode, and .autocode-ui/, __pycache__/
        and a .pyc sit beside the modified and untracked files."""
        root, base = self.repository("none")
        (root / ".autocode-ui").mkdir()
        (root / ".autocode-ui" / "state.json").write_text("{}\n", encoding="utf-8")
        (root / "__pycache__").mkdir()
        (root / "__pycache__" / "module.cpython-311.pyc").write_bytes(b"\x00compiled\n")
        return root, base

    def test_ac1_diff_text_ignores_gitignored_autocode(self):
        for ignored in ("gitignore", "info/exclude"):
            with self.subTest(ignored=ignored):
                root, base = self.repository(ignored)
                diff, cut = change_review.diff_text(root, base)
                self.assertFalse(cut)
                self.assertIn("-    return a - b", diff)
                self.assertIn("+    return b - a", diff)
                self.assertIn("notes/new.txt", diff)
                self.assertIn("+hello", diff)
                self.assertNotIn(".autocode", diff)

    def test_ac3_succeeds_when_autocode_not_ignored(self):
        root, base = self.plain_repository()
        diff, cut = change_review.diff_text(root, base)
        self.assertFalse(cut)
        self.assertIn("+    return b - a", diff)
        self.assertIn("notes/new.txt", diff)
        self.assertIn("+hello", diff)
        self.assertNotIn(".autocode/", diff)
        snapshot = mc._snapshot_commit(root)
        listing = subprocess.run(
            ["git", "-C", str(root), "diff-tree", "-r", "--name-only", "HEAD", snapshot],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        self.assertIn("calc.py", listing)
        self.assertIn("notes/new.txt", listing)
        self.assertFalse([name for name in listing if name.startswith((".autocode/", ".autocode-ui/"))])
        self.assertFalse([name for name in listing if "/__pycache__/" in f"/{name}" or name.endswith(".pyc")])


class ChoiceTests(unittest.TestCase):
    def test_the_producer_is_the_flag_then_the_calling_agent_then_the_projects_engine(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(("codex", "--producer"), change_review.producer("codex", root, {"CLAUDECODE": "1"}))
        self.assertEqual("claude", change_review.producer(None, root, {"CLAUDECODE": "1"})[0])
        self.assertEqual((None, "unknown"), change_review.producer(None, root, {}))
        (root / ".autocode").mkdir()
        (root / ".autocode" / "config.toml").write_text('engine = "codex"\n', encoding="utf-8")
        self.assertEqual("codex", change_review.producer(None, root, {})[0])

    def test_ac1_codex_markers_name_codex(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for env in ({"CODEX_THREAD_ID": "u"}, {"CODEX_SESSION_ID": "u"}, {"CODEX_CI": "1"}):
            with self.subTest(env=env):
                self.assertEqual(("codex", "started from Codex"), change_review.producer(None, root, env))

    def test_ac2_agy_and_gemini_markers_name_their_tools(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(
            ("agy", "started from Antigravity CLI"),
            change_review.producer(None, root, {"ANTIGRAVITY_AGENT": "1"}),
        )
        self.assertEqual(
            ("gemini", "started from Gemini CLI"),
            change_review.producer(None, root, {"GEMINI_CLI": "1"}),
        )

    def test_ac3_tool_markers_win_over_claudecode(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(
            ("codex", "started from Codex"),
            change_review.producer(
                None, root, {"CLAUDECODE": "1", "AI_AGENT": "claude-code_x", "CODEX_THREAD_ID": "u"}
            ),
        )
        self.assertEqual(
            ("agy", "started from Antigravity CLI"),
            change_review.producer(None, root, {"CLAUDECODE": "1", "ANTIGRAVITY_AGENT": "1"}),
        )
        self.assertEqual(
            ("gemini", "started from Gemini CLI"),
            change_review.producer(None, root, {"CLAUDECODE": "1", "GEMINI_CLI": "1"}),
        )

    def test_ac4_codex_and_agy_together_fall_through_and_say_why(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = {"CODEX_THREAD_ID": "u", "ANTIGRAVITY_AGENT": "1", "CLAUDECODE": "1"}
        tool, known_by = change_review.producer(None, root, env)
        self.assertIsNone(tool)
        self.assertIn("Codex and Antigravity CLI markers are both set", known_by)
        (root / ".autocode").mkdir()
        (root / ".autocode" / "config.toml").write_text('engine = "codex"\n', encoding="utf-8")
        tool, known_by = change_review.producer(None, root, env)
        self.assertEqual("codex", tool)
        self.assertIn("Codex and Antigravity CLI markers are both set", known_by)
        self.assertIn("the project's engine", known_by)

    def test_ac5_producer_flag_wins_over_every_marker(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(("person", "--producer"), change_review.producer("person", root, {"CODEX_THREAD_ID": "u"}))
        self.assertEqual(("claude", "--producer"), change_review.producer("claude", root, {"GEMINI_CLI": "1"}))
        self.assertEqual(("codex", "--producer"), change_review.producer("codex", root, {"ANTIGRAVITY_AGENT": "1"}))

    def test_a_known_producer_is_reviewed_by_the_second_vendor_table_with_its_completion_model(self):
        calls = []

        def decide(args, tool, **checks):
            calls.append(tool)
            return {"provider": "agy", "label": "Antigravity CLI", "roles": {"tester": "t", "completion": "c"}}

        with mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "on"}):
            chosen = change_review.choose("claude", "/w", decide=decide)
            refused = change_review.choose(
                "claude",
                "/w",
                decide=lambda *a, **k: {"unavailable": "not signed in", "roles": {}},
                which=lambda name: False,
            )
        self.assertEqual(["claude"], calls)
        self.assertEqual({"provider": "agy", "label": "Antigravity CLI", "model": "c", "independent": True}, chosen)
        self.assertIn("not signed in", refused["unavailable"])

    def test_an_unknown_producer_takes_the_first_signed_in_tool_and_says_independence_is_unknown(self):
        facades = {
            name: types.SimpleNamespace(LABEL=name.title(), DEFAULT_MODELS={"completion": f"{name}-model"})
            for name in change_review.ANY_ORDER
        }
        signed = []

        def signed_in(facade, roles, workspace):
            signed.append(facade.LABEL)
            if facade.LABEL == "Codex":
                raise RuntimeError("not signed in")
            return {}

        with (
            mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "on"}),
            mock.patch.object(change_review.second_vendor, "signed_in", signed_in),
        ):
            chosen = change_review.choose(None, "/w", resolve=facades.__getitem__, which=lambda name: name != "agy")
        self.assertEqual(["Codex", "Claude"], signed)
        self.assertEqual(
            {"provider": "claude", "label": "Claude", "model": "claude-model", "independent": False}, chosen
        )

    @staticmethod
    def signed_in_only(*names):
        facades = {
            name: types.SimpleNamespace(LABEL=name.title(), DEFAULT_MODELS={"completion": f"{name}-model"})
            for name in change_review.ANY_ORDER
        }
        return facades.__getitem__, (lambda name: name in names)

    def test_with_no_second_vendor_the_same_vendor_reviews_and_the_report_says_so(self):
        # #4362: on a machine with only Claude Code signed in, a change Claude Code wrote was never reviewed.
        resolve, which = self.signed_in_only("claude")
        refuse = lambda *a, **k: {"unavailable": "no tool of another vendor is installed and signed in"}  # noqa: E731
        with (
            mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "on"}),
            mock.patch.object(change_review.second_vendor, "signed_in", lambda *a: {}),
        ):
            chosen = change_review.choose("claude", "/w", decide=refuse, resolve=resolve, which=which)
            # A tool of another vendor the table refused for another reason still reviews independently.
            other = change_review.choose("claude", "/w", decide=refuse, resolve=resolve, which=lambda n: n == "codex")
        self.assertEqual(
            ("claude", "claude-model", False), (chosen["provider"], chosen["model"], chosen["independent"])
        )
        self.assertIn("no second vendor can review a change Claude wrote", chosen["same_vendor"])
        self.assertEqual(("codex", True), (other["provider"], other["independent"]))
        self.assertNotIn("same_vendor", other)

    def test_a_change_the_person_wrote_is_reviewed_independently_by_any_signed_in_tool(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(("person", "--producer"), change_review.producer("person", root, {"CLAUDECODE": "1"}))
        resolve, which = self.signed_in_only("claude")
        with (
            mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "on"}),
            mock.patch.object(change_review.second_vendor, "signed_in", lambda *a: {}),
        ):
            chosen = change_review.choose(
                "person", "/w", decide=lambda *a, **k: self.fail("asked the table"), resolve=resolve, which=which
            )
        self.assertEqual(("claude", True), (chosen["provider"], chosen["independent"]))
        self.assertNotIn("same_vendor", chosen)

    def test_reviews_are_off_where_second_vendor_checks_are_off(self):
        with mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "off"}):
            self.assertIn("switched off", change_review.choose("claude", "/w")["unavailable"])

    def test_configured_default_provider_reviews_when_builtin_clis_are_refused(self):
        # #4407 + #4408: when built-in CLIs are refused or time out, verify falls back to the
        # configured default provider and probes each failing built-in only once.
        facades = {
            "codex": types.SimpleNamespace(LABEL="Codex", DEFAULT_MODELS={"completion": "gpt-6"}),
            "claude": types.SimpleNamespace(LABEL="Claude Code", DEFAULT_MODELS={"completion": "claude-opus-5-5"}),
            "gemini": types.SimpleNamespace(LABEL="Gemini CLI", DEFAULT_MODELS={"completion": "gemini-3.5-pro"}),
            "gocode": types.SimpleNamespace(
                LABEL="GoCode",
                DEFAULT_MODELS={"completion": "gpt-5.4"},
                DEFAULT_REASONING_EFFORTS={"completion": "high"},
            ),
        }
        probed: list[str] = []

        def signed_in(facade, roles, workspace):
            probed.append(facade.LABEL)
            if facade.LABEL == "Codex":
                raise RuntimeError("codex gpt- models require login mode 'ChatGPT'; found nothing")
            if facade.LABEL == "Claude Code":
                raise RuntimeError("Claude Code would bill an API key (apiKeyHelper)")
            if facade.LABEL == "Gemini CLI":
                raise RuntimeError("gemini version check timed out after 15 seconds; no agent was launched")
            return {}

        with (
            mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "on"}),
            mock.patch.object(change_review.second_vendor, "signed_in", signed_in),
        ):
            chosen = change_review.choose(
                "claude",
                "/w",
                resolve=facades.__getitem__,
                which=lambda name: name in ("codex", "claude", "gemini", "gocode"),
                default_choice=lambda: ("gocode", "~/.config/autocode/config.toml"),
            )
        self.assertEqual("gocode", chosen["provider"])
        self.assertEqual("gpt-5.4", chosen["model"])
        self.assertEqual("high", chosen["effort"])
        self.assertTrue(chosen["independent"])
        self.assertNotIn("same_vendor", chosen)
        # Each failing built-in CLI is probed once, never repeated in _first_signed_in.
        self.assertEqual(["Codex", "Gemini CLI", "Claude Code", "GoCode"], probed)

    def test_unavailable_lists_every_candidate_and_distinguishes_timeout_from_billing(self):
        # #4408: when every candidate fails, report every tool's reason and mark timeouts as retryable.
        facades = {
            "codex": types.SimpleNamespace(LABEL="Codex", DEFAULT_MODELS={"completion": "gpt-6"}),
            "claude": types.SimpleNamespace(LABEL="Claude Code", DEFAULT_MODELS={"completion": "claude-opus-5-5"}),
            "gemini": types.SimpleNamespace(LABEL="Gemini CLI", DEFAULT_MODELS={"completion": "gemini-3.5-pro"}),
        }

        def signed_in(facade, roles, workspace):
            if facade.LABEL == "Codex":
                raise RuntimeError("codex gpt- models require login mode 'ChatGPT'; found nothing")
            if facade.LABEL == "Claude Code":
                raise RuntimeError("Claude Code would bill an API key (apiKeyHelper)")
            raise RuntimeError("gemini version check timed out after 15 seconds; no agent was launched")

        with (
            mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": "on"}),
            mock.patch.object(change_review.second_vendor, "signed_in", signed_in),
        ):
            refused = change_review.choose(
                "claude",
                "/w",
                resolve=facades.__getitem__,
                which=lambda name: name in ("codex", "claude", "gemini"),
                default_choice=lambda: ("opencode", "built-in default"),
            )
        reason = refused["unavailable"]
        self.assertIn("agy — not installed", reason)
        self.assertIn("gemini — gemini version check timed out after 15 seconds", reason)
        self.assertIn("timeout; retry may succeed", reason)
        self.assertIn("codex — codex gpt- models require login mode 'ChatGPT'", reason)
        self.assertIn("claude — Claude Code would bill an API key", reason)
        kinds = {row["provider"]: row["kind"] for row in refused["candidates"]}
        self.assertEqual(
            {"agy": "not_installed", "gemini": "timeout", "codex": "billing", "claude": "billing"},
            kinds,
        )


class VerifyWithReviewTests(Project):
    def test_a_blocking_finding_is_a_defect_of_the_whole_check_and_is_shown(self):
        def reviewer(workspace, base, tests, evidence, producer_given=None):
            self.assertEqual(("codex", sorted(tests["changed_files"])), (producer_given, ["calc.py", "new.py"]))
            return {
                "reviewer": "Claude Code",
                "model": "opus",
                "independent": True,
                "verdict": "request_changes",
                "summary": "Swaps the operands.",
                "blocking": 1,
                "unverified": [],
                "findings": [
                    {"file": "calc.py", "lines": [2, 2], "severity": "blocking", "summary": "sub is reversed"}
                ],
            }

        report = change_check.check(self.root, producer="codex", reviewer=reviewer)
        self.assertEqual(1, report["defects"])
        self.assertEqual(report, json.loads(Path(report["evidence"], change_check.REPORT).read_text()))
        shown = change_check.render(report)
        self.assertEqual("defects", report["outcome"])
        self.assertIn("Reviewed by Claude Code (opus): request_changes", shown.splitlines())
        self.assertIn("[blocking] calc.py:2: sub is reversed", shown)
        self.assertIn("1 defect(s) found.", shown)

    def test_a_same_vendor_review_says_so(self):
        record = {"reviewer": "Claude Code", "model": "opus", "independent": False, "verdict": "approve"}
        record |= {"summary": "", "blocking": 0, "unverified": [], "findings": [], "same_vendor": "none signed in"}
        report = change_check.check(self.root, producer="claude", reviewer=lambda *a, **k: dict(record))
        self.assertEqual("no_defects", report["outcome"])
        self.assertTrue(report["review_ran"])
        shown = change_check.render(report)
        self.assertIn("Reviewed by Claude Code (opus): approve", shown.splitlines())
        self.assertIn(
            "No independent reviewer was available; the review is by the same vendor "
            "that wrote the change: none signed in.",
            shown.splitlines(),
        )

    def test_custom_provider_effort_is_forwarded_to_execute(self):
        report = answer()
        chosen = {"provider": "gocode", "label": "GoCode", "model": "gpt-5.4", "effort": "high", "independent": True}
        record = self.run_review(
            {"report": report, "exit_code": 0, "timed_out": False}, choose_reviewer=lambda *_: chosen
        )
        self.assertEqual("approve", record["verdict"])
        self.assertEqual("high", self.launches[0]["effort"])

    def test_no_review_runs_the_tests_only(self):
        report = change_check.check(self.root, review=False, reviewer=lambda *a, **k: self.fail("reviewed"))
        self.assertIs(report["review"]["requested"], False)
        self.assertFalse(report["review_ran"])


if __name__ == "__main__":
    unittest.main()
