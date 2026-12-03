"""The Builder's cleanup pass runs and is recorded (#4477): a diff read after the last edit, or one send-back."""

import json
import unittest

import autocode_diff_review as diff_review

from tests import test_subprocess


def edit(item_id="edit"):
    return {"type": "item.completed", "item": {"id": item_id, "type": "file_change", "changes": []}}


def command(text, item_id="cmd", exit_code=0):
    return {
        "type": "item.completed",
        "item": {"id": item_id, "type": "command_execution", "command": text, "exit_code": exit_code},
    }


class DiffReadTests(unittest.TestCase):
    def test_a_diff_read_counts_only_after_the_last_edit(self):
        self.assertEqual("d", diff_review.diff_read([edit(), command("git diff", "d")]))
        self.assertIsNone(diff_review.diff_read([command("git diff", "d"), edit()]))
        self.assertEqual(
            "d2", diff_review.diff_read([edit(), command("git diff", "d1"), edit(), command("git diff", "d2")])
        )
        self.assertEqual("d", diff_review.diff_read([command("git diff", "d")]), "no edit shows: any read counts")

    def test_the_diff_command_forms_it_recognizes(self):
        for text in ("git diff", "git --no-pager diff --stat", "git -C src diff HEAD", "cd x && git diff -- a.py"):
            with self.subTest(command=text):
                self.assertEqual("c", diff_review.diff_read([edit(), command(text, "c")]))
        for text in ("git difftool", "git status", "echo git diff-ish", "rg diff"):
            with self.subTest(command=text):
                self.assertIsNone(diff_review.diff_read([edit(), command(text, "c")]))
        self.assertIsNone(diff_review.diff_read([edit(), command("git diff", "c", exit_code=128)]))

    def test_a_run_saved_without_the_setting_is_never_sent_back(self):
        state = {"settings": {}, "current_task": {"id": "t1"}}
        self.assertFalse(diff_review.check(state, {"changed_files": ["a.py"], "events": "/nonexistent"}))
        self.assertNotIn(diff_review.KEY, state)


class CliTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def after_build(self, state):
        stages = [row["stage"] for row in state["stages"] if not row.get("runner_owned")]
        return stages[stages.index("builder") :]

    def test_a_builder_that_reads_no_diff_goes_back_once_and_the_pass_is_recorded(self):
        self.env.update(AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_BUILDER_EDIT_EVENTS="skip")
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        run, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertEqual(["builder", "builder"], self.after_build(state)[:2])
        self.assertNotEqual("builder", self.after_build(state)[2])
        first, second = state[diff_review.KEY]
        self.assertEqual((None, True), (first["diff_event"], first["sent_back"]))
        self.assertTrue(first["changed_files"])
        self.assertEqual(("diff", False, []), (second["diff_event"], second["sent_back"], second["changed_files"]))
        builders = [row for row in state["stages"] if row["stage"] == "builder"]
        prompts = [(run / "iterations").glob(f"*/{name}") for name in ("builder-*.prompt.md",)]
        texts = sorted(path.read_text() for group in prompts for path in group)
        self.assertEqual(len(builders), len(texts))
        self.assertEqual(1, sum(diff_review.NOTE in text for text in texts), "only the follow-up carries the note")
        view = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        self.assertTrue(view["done"])

    def test_a_builder_that_reads_its_diff_goes_straight_to_the_tester(self):
        self.env.update(AUTOCODE_FIXTURE_MODE="no-human", AUTOCODE_FIXTURE_BUILDER_EDIT_EVENTS="review")
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        _, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertNotEqual("builder", self.after_build(state)[1])
        [row] = state[diff_review.KEY]
        self.assertEqual(("diff", False), (row["diff_event"], row["sent_back"]))


if __name__ == "__main__":
    unittest.main()
