"""The literals a brief states survive into the goal contract (tools/autocode_brief_literals.py)."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import autocode_brief_literals as literals
import autocode_goals as goals
import autocode_planning as planning
from goal_fixtures import body

from tests import context_fixtures

TODO_BRIEF = (Path(__file__).resolve().parents[1] / "scenarios/catalog/greenfield-todo-cli/brief.md").read_text()


def todo_contract(listed="1 buy milk [open]"):
    contract = body()
    contract["deliverables"] = ["todo.py", "test_todo.py", "README.md with the command summary"]
    contract["acceptance_criteria"] = [
        {
            "id": "C1",
            "criterion": "Given an empty store; when `todo.py add buy milk` runs; then it exits 0",
            "verification_method": "test: test_c1_add",
            "human_review": False,
        },
        {
            "id": "C2",
            "criterion": f"Given one to-do; when `todo.py list` runs; then stdout is exactly `{listed}`",
            "verification_method": "test: test_c2_list",
            "human_review": False,
        },
        {
            "id": "C3",
            "criterion": "Given one to-do; when `todo.py complete 1` runs; then `todo.py list` shows it done",
            "verification_method": "test: test_c3_complete",
            "human_review": False,
        },
    ]
    return contract


class LiteralsTests(unittest.TestCase):
    def test_a_source_location_label_is_metadata_but_inline_outputs_and_file_scope_are_not(self):
        text = "- `tools/parser.py:292–363`: reject `event:`.\nPrint `tools/parser.py:292–363` exactly."
        self.assertEqual(["event:", "tools/parser.py:292–363"], literals.literals([text]))
        self.assertEqual(["tools/parser.py"], literals.literals(["Change only `tools/parser.py`."]))
        self.assertEqual(
            ["tools/parser.py:292–363"],
            literals.literals(["Expected output:\n\n- `tools/parser.py:292–363`: location."]),
        )

    def test_inline_spans_in_order_without_repeats_or_fenced_blocks(self):
        text = (
            "Run `a  b`, then `c`, `a  b`, `   `, and `a b`.\n```\n`not a literal`\n```\nAlso `d`.\n```unterminated `e`"
        )
        self.assertEqual(["a  b", "c", "a b", "d"], literals.literals([text]))

    def test_double_space_literals_match_verbatim_across_missing_trace_and_source_trace(self):
        """#4400: a double-space output literal keeps exact raw whitespace across extraction, trace and source trace."""
        import autocode_source_trace as source_trace
        import autocode_trace_coverage as trace_coverage

        raw_literal = "2026-11-01T13:00  25.0%"
        brief = f"Output each row as `{raw_literal}`."
        found = literals.literals([brief])
        self.assertEqual([raw_literal], found)

        contract = body()
        contract["acceptance_criteria"] = [
            {
                "id": "C1",
                "criterion": f"Given sample input; when CLI runs; then stdout contains `{raw_literal}`",
                "verification_method": "test: test_c1_row",
                "human_review": False,
                "sources": [{"source_id": "task", "quote": brief}],
            }
        ]
        self.assertEqual([], literals.missing(found, contract))
        # Hard-wrapped prose still matches via normalized whitespace (#1777).
        wrapped = body()
        wrapped["required_behaviors"] = ["Output each row as 2026-11-01T13:00\n25.0%"]
        self.assertEqual([], literals.missing(found, wrapped))

        # trace_coverage.proxy_gaps matches raw double-space literal verbatim against citing criterion.
        contract["constraints"] = ["The renderer lives outside this checkout."]
        requirements = [{"id": "R1", "text": brief, "source_quote": brief}]
        trace = [{"requirement_id": "R1", "disposition": "covered", "evidence": "C1"}]
        self.assertEqual([], trace_coverage.proxy_gaps(requirements, trace, contract))

        # source_trace keeps the exact double-space literal without false drop errors.
        state = {"task": brief, "answers": {}, "brief_feedback": []}
        source_trace.verify(state, contract, [{"id": "task", "text": brief}], ready=True)

    def test_the_todo_brief_states_four_literals(self):
        self.assertEqual(
            ["todo.py add TEXT", "todo.py list", "ID TEXT [open|done]", "todo.py complete ID"],
            literals.literals([TODO_BRIEF]),
        )

    def test_placeholders_and_alternations_make_a_template_file_names_and_values_do_not(self):
        self.assertIsNone(literals.template("todo.py list"))
        self.assertIsNone(literals.template("README.md"))
        self.assertIsNone(literals.template("2024-W54"))
        self.assertTrue(literals.template("ID TEXT [open|done]").search("7 buy milk [done]"))
        self.assertFalse(literals.template("ID TEXT [open|done]").search("7 buy milk done"))
        self.assertTrue(literals.template("--name=NAME").search("run --name=Ada"))

    def test_adjacent_placeholders_match_the_same_text_without_backtracking_for_minutes(self):
        # Seen 2026-12-04: a design review quoting `CREATE INDEX IF NOT EXISTS charges_event_id ON charges (event_id)`
        # held the runner at 100% CPU after the Plan Reviewer. Its five capitalized words are adjacent placeholders,
        # and searching a criterion for them tried every way to split its words among them.
        sql = "CREATE INDEX IF NOT EXISTS charges_event_id ON charges (event_id)"
        criterion = (
            "Given the complete proposed revision 3, when its parts are reviewed, then parts has one row for every "
            "section, step, removal, target and gate in proposal order, including each of the four goals, all four "
            "design steps and their substeps, every crash/recovery row, both database concurrency arguments, "
            "notification and history constraints, rollout and rollback, and every proposed test commitment. Each row "
            "states holds, needs change or blocks, explains the evidence, and links advisory or blocking findings when "
            "applicable; a holds row links no finding. Judge the proposal's commitments as written, including all "
            "literal values, negations and operational preconditions, rather than treating them as implementation "
            "work authorized by this review."
        )
        script = (
            "import json, sys, autocode_brief_literals as literals\n"
            "sql, criterion = json.loads(sys.argv[1])\n"
            "print(json.dumps(literals.missing([sql], {'acceptance_criteria': [{'criterion': criterion}]})))\n"
        )
        tools = Path(literals.__file__).resolve().parent
        done = subprocess.run(
            [sys.executable, "-c", script, json.dumps([sql, criterion])],
            env={**os.environ, "PYTHONPATH": str(tools)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual([sql], json.loads(done.stdout), done.stderr)
        # The same strings still match: a run of placeholders takes at least one word each, and any more.
        pattern = literals.template(sql)
        self.assertTrue(pattern.search("run CREATE UNIQUE INDEX IF NOT EXISTS charges_event_id ON charges (event_id)"))
        self.assertTrue(pattern.search("CREATE INDEX IF NOT EXISTS charges_event_id ON charges (event_id)"))
        self.assertFalse(pattern.search("INDEX IF NOT EXISTS charges_event_id ON charges (event_id)"))
        self.assertTrue(literals.template("A B C").fullmatch("x  y z w"))
        self.assertFalse(literals.template("A B C").fullmatch("x y"))


class MissingTests(unittest.TestCase):
    def setUp(self):
        self.found = literals.literals([TODO_BRIEF])

    def test_the_live_false_completion_is_caught(self):
        # 2026-10-01: the examples wrote the brief's `ID TEXT [open|done]` as `1 buy milk open`.
        self.assertEqual(["ID TEXT [open|done]"], literals.missing(self.found, todo_contract("1 buy milk open")))

    def test_filled_in_examples_keep_every_literal(self):
        self.assertEqual([], literals.missing(self.found, todo_contract()))

    def test_quoting_the_template_itself_keeps_it(self):
        self.assertEqual([], literals.missing(self.found, todo_contract("ID TEXT [open|done]")))

    def test_a_format_quoted_verbatim_anywhere_is_kept(self):
        # Whether the examples then agree with it is the Plan Reviewer's check (BRIEF_TRACE_RULE).
        contract = todo_contract("1 buy milk open")
        contract["required_behaviors"].append("list prints every to-do as `ID TEXT [open|done]`")
        self.assertEqual([], literals.missing(self.found, contract))

    def test_a_template_filled_in_outside_the_criteria_is_not_kept(self):
        contract = todo_contract("1 buy milk open")
        contract["required_behaviors"].append("list prints lines such as 1 buy milk [open]")
        self.assertEqual(["ID TEXT [open|done]"], literals.missing(self.found, contract))

    def test_a_plain_literal_may_be_anywhere_in_the_contract(self):
        self.assertEqual([], literals.missing(["README.md"], todo_contract()))
        self.assertEqual(["todos.json"], literals.missing(["todos.json"], todo_contract()))

    def test_the_error_names_every_dropped_literal(self):
        message = literals.error(["ID TEXT [open|done]", "todos.json"])
        self.assertIn("`ID TEXT [open|done]`", message)
        self.assertIn("`todos.json`", message)


class DisagreementTests(unittest.TestCase):
    """A worked example renders a cited template as written (#2941)."""

    LIST = "ID TEXT [open|done]"

    def wrong(self, examples, cited=(LIST,), known=()):
        return [example for example, _ in literals.disagreements(list(cited), examples, known)]

    def test_the_live_example_is_refused_and_the_brief_rendering_kept(self):
        # 2026-10-01: the brief's `ID TEXT [open|done]` was written as `1 buy milk open`.
        self.assertEqual([("1 buy milk open", self.LIST)], literals.disagreements([self.LIST], ["1 buy milk open"]))
        self.assertEqual([], self.wrong(["1 buy milk [open]", "2 walk dog [done]", self.LIST]))

    def test_changed_brackets_separators_casing_and_field_order_are_refused(self):
        examples = ["1 buy milk (open)", "1 buy milk [Open]", "1 buy milk OPEN", "[open] 1 buy milk"]
        self.assertEqual(examples, self.wrong(examples))
        self.assertEqual(["5 Dollars"], self.wrong(["5 Dollars", "5 dollars"], cited=["AMOUNT dollars"]))

    def test_the_brief_commands_beside_the_format_are_their_own_literals(self):
        known = literals.literals([TODO_BRIEF])
        commands = ["todo.py add water plants done", "todo.py complete 1", "todo.py list"]
        self.assertEqual([], self.wrong(commands, known=known))
        self.assertEqual(["todo.py add water plants done"], self.wrong(commands))

    def test_an_example_without_the_format_markers_is_not_a_reordering(self):
        self.assertEqual([], self.wrong(["done 1 buy milk"]))
        self.assertEqual([], self.wrong(["open 1 buy milk"], cited=["ID TEXT open|done"]))

    def test_fields_the_template_spaces_apart_stay_spaced(self):
        flag = ["--project NAME"]
        self.assertEqual([], self.wrong(["--project-file x", "--by-project", "--project=x"], cited=flag))
        self.assertEqual(["--Project x"], self.wrong(["--Project x"], cited=flag))
        self.assertEqual(["Todo.py complete 1"], self.wrong(["Todo.py complete 1"], cited=["todo.py complete ID"]))

    def test_a_fixed_part_matches_only_a_whole_word(self):
        self.assertEqual([], self.wrong(["2 water plants undone"]))
        self.assertEqual(
            ["open 1 buy milk"], self.wrong(["opener 1 buy", "open 1 buy milk"], cited=["[open|done] ID TEXT"])
        )

    def test_a_template_with_nothing_fixed_is_left_to_the_plan_reviewer(self):
        self.assertEqual([], self.wrong(["1 buy milk"], cited=["ID: TEXT"]))
        self.assertEqual([], self.wrong(["1 buy milk"], cited=["todo.py list"]))

    def test_bounds_keep_the_comparison_short(self):
        self.assertEqual([], self.wrong(["1 a b c open"], cited=["ID A B C [open|done]"]))
        self.assertEqual(["1 a b open"], self.wrong(["1 a b open"], cited=["ID A B [open|done]"]))
        long = "1 " + "x" * (literals.MAX_EXAMPLE - 7) + " open"
        self.assertEqual([long], self.wrong([long]))
        self.assertEqual([], self.wrong([long + "!"]))
        self.assertEqual(["[open] 1 x a b"], self.wrong(["[open] 1 x a b"], cited=["ID x A B [open|done]"]))
        self.assertEqual([], self.wrong(["[open] 1 x a y b"], cited=["ID x A y B [open|done]"]))
        self.assertEqual(["1 X a y b open"], self.wrong(["1 X a y b open"], cited=["ID x A y B [open|done]"]))


class PlannerDraftTests(unittest.TestCase):
    """Through goals.check_requirement_trace, which the runner calls on every planner draft."""

    def state(self, **extra):
        return {"task": TODO_BRIEF, "answers": {}, "brief_feedback": [], **extra}

    def test_a_draft_that_drops_a_brief_literal_goes_back_to_the_planner(self):
        with self.assertRaisesRegex(ValueError, r"drops literals.*`ID TEXT \[open\|done\]`"):
            goals.check_requirement_trace(self.state(), {}, todo_contract("1 buy milk open"))

    def test_a_draft_that_keeps_them_passes(self):
        goals.check_requirement_trace(self.state(), {}, todo_contract())

    def test_a_documentary_source_label_does_not_block_the_planner_draft(self):
        task = TODO_BRIEF + "\nSource locations:\n- `tools/parser.py:292–363`: existing list parsing lives here."
        goals.check_requirement_trace(self.state(task=task), {}, todo_contract())
        with self.assertRaisesRegex(ValueError, "tools/parser.py:292"):
            goals.check_requirement_trace(
                self.state(task=TODO_BRIEF + "\nPrint `tools/parser.py:292–363` exactly."), {}, todo_contract()
            )

    def test_a_clarification_only_draft_is_not_checked(self):
        goals.check_requirement_trace(self.state(), {}, todo_contract("1 buy milk open"), coverage=False)

    def test_literals_in_the_users_answers_count_and_a_delegated_default_does_not(self):
        answers = {"Q1": {"text": "Store it in `todos.json`", "kind": "user"}}
        with self.assertRaisesRegex(ValueError, "`todos.json`"):
            goals.check_requirement_trace(self.state(answers=answers), {}, todo_contract())
        answers = {"Q1": {"text": "Store it in `todos.json`", "kind": "delegated"}}
        goals.check_requirement_trace(self.state(answers=answers), {}, todo_contract())


class PlannerPromptTests(unittest.TestCase):
    """The drafting stages are told which literals the runner will check, so a draft need not be sent back.
    In the 2026-10-04 live runs every bug-fix draft first dropped `2024-W54`, the wrong output its report quotes."""

    def prompt(self, stage):
        state = {
            "version": 3,
            "task_id": "task-1",
            "task": TODO_BRIEF,
            "workspace": "/absent-workspace",
            "settings": {"joint_planning": True, "roles": {"plan_reviewer": {}}},
            "answers": {},
            "user_events": [],
            "acceptance_criteria": [],
        }
        return planning.context(state, stage, context_fixtures.state_path(self))[0]

    def test_each_drafting_stage_names_every_literal(self):
        for stage in ("draft_plan", "revise_plan", "finalize_plan"):
            text = self.prompt(stage)
            with self.subTest(stage=stage):
                self.assertIn("BRIEF LITERALS", text)
                for literal in literals.literals([TODO_BRIEF]):
                    self.assertIn(f"`{literal}`", text.split("BRIEF LITERALS", 1)[1].split("\n", 1)[0])

    def test_the_rule_says_worked_examples_keep_the_format(self):
        text = self.prompt("draft_plan").split("BRIEF LITERALS", 1)[1].split("\n", 1)[0]
        self.assertIn("keeps its brackets, separators, field order and casing exactly", text)

    def test_a_stage_whose_draft_is_not_checked_gets_no_list(self):
        self.assertNotIn("BRIEF LITERALS", self.prompt("requirements_gather"))


if __name__ == "__main__":
    unittest.main()
