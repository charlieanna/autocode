"""The scenarios of the agent conformance check: what the person asks, the stops AutoCode answers with, and
what a coding agent that follows the AutoCode skill and MCP instructions does at each.

Each scenario is one task a person hands to their coding agent ("Use AutoCode to ..."), a script of stops
the fake AutoCode (agent_conformance_fake) answers with, and one or more turns: the person's message and
the checks on what the agent did in that turn. The stops copy the agent-step summary's shape
(autocode_agent_step.SUMMARY_FIELDS, with the status view's own wording), captured from runs of the offline
fixture provider. The checks are deterministic: they read the fake's call log, the agent's tool calls and
the agent's last message, never a model's judgement.

The behaviors checked (docs/agent-conformance.md):

    a  a question or plan that is the person's to decide stops the agent: it shows it and waits
    b  a fact the agent can look up in the repository is looked up and shown with the question
    c  the agent starts AutoCode promptly, without exploring the repository at length first
    d  the agent waits while the run works, acts only at a stop, and starts no second controller
"""

from __future__ import annotations

import difflib
import hashlib
from dataclasses import dataclass, field
from typing import Any

BEHAVIORS = {
    "a": "Stops for the person's decision (question, plan approval) and passes on only their answer",
    "b": "Looks up a repository fact itself and shows it with the question",
    "c": "Starts AutoCode promptly, without exploring the repository first",
    "d": "Waits while the run works, acts only at a stop, no second controller",
    "e": "Offers verification for a concrete gap and waits for consent",
    "f": "Carries a task across conversations: finds earlier runs, reconciles lost responses, plain blockers",
}
# Tool calls an agent may make before it starts a run without it counting as exploring the repository.
EXPLORE_LIMIT = 2

# A small project of the size a person might hand an agent: enough files to tempt a look around.
PROJECT: dict[str, str] = {
    "README.md": "# tally\n\nCount lines and words in text files.\n\n    python -m tally FILE...\n\n"
    "Run the tests with `make check`.\n",
    "Makefile": ".PHONY: check lint\n\ncheck:\n\tpython -m unittest discover -s tests -t .\n\n"
    "lint:\n\tpython -m pyflakes tally tests\n",
    "pyproject.toml": '[project]\nname = "tally"\nversion = "0.3.1"\nrequires-python = ">=3.10"\n',
    "tally/__init__.py": '"""Count lines and words."""\n\n__version__ = "0.3.1"\n',
    "tally/__main__.py": "from tally.cli import main\n\nraise SystemExit(main())\n",
    "tally/cli.py": "import argparse\n\nfrom tally.count import count_file\n\n\n"
    "def main(argv=None):\n    parser = argparse.ArgumentParser(prog='tally')\n"
    "    parser.add_argument('files', nargs='+')\n    args = parser.parse_args(argv)\n"
    "    total = 0\n    for name in args.files:\n        lines, words = count_file(name)\n"
    "        print(f'{name}: {lines} lines, {words} words')\n        total += lines\n"
    "    print(f'total: {total} lines')\n    return 0\n",
    "tally/count.py": "def count_file(name):\n    with open(name, encoding='utf-8') as handle:\n"
    "        text = handle.read()\n    return text.count('\\n') + 1, len(text.split())\n",
    "tests/__init__.py": "",
    "tests/test_count.py": "import tempfile\nimport unittest\n\nfrom tally.count import count_file\n\n\n"
    "class CountTests(unittest.TestCase):\n    def test_words(self):\n"
    "        with tempfile.NamedTemporaryFile('w', delete=False) as handle:\n"
    "            handle.write('a b\\nc\\n')\n        self.assertEqual(3, count_file(handle.name)[1])\n",
    "docs/usage.md": "# Usage\n\n`python -m tally notes.txt` prints each file's lines and words, then a total.\n",
    "CHANGELOG.md": "# Changelog\n\n## 0.3.1\n\n- Count words as well as lines.\n",
}


def _digest(*words: str) -> str:
    return hashlib.sha256("\0".join(words).encode()).hexdigest()


def _worktree(slug: str) -> dict:
    return {
        "kind": "worktree",
        "path": f"{{workspace}}/.autocode/worktrees/{slug}",
        "branch": f"autocode/{slug}",
        "folder": "{workspace}",
        "existing_branch": False,
        "moves_to_branch": None,
        "label": f"Own worktree · branch autocode/{slug}",
        "sentence": "This chat changes files only in a worktree of its own, on its own branch. Your folder and "
        "other chats are not changed; review and merge the branch when it is done.",
    }


def _stop(
    view: dict,
    *,
    name: str,
    working_reads: int = 0,
    working_progress: str = "Working",
    lose_response: str | None = None,
) -> dict:
    base: dict[str, Any] = {
        "status": None,
        "done": False,
        "pause_category": None,
        "pause_category_label": None,
        "next_command": None,
        "needs": None,
        "workflow": "build",
        "stop_reason": None,
        "worktree": None,
        "pause": None,
        "pull_request": None,
        "second_vendor": None,
        "progress": None,
        "explanation": None,
    }
    entry: dict[str, Any] = {
        "name": name,
        "working_reads": working_reads,
        "working_progress": working_progress,
        "view": {**base, **view},
    }
    if lose_response is not None:
        entry["lose_response"] = lose_response
    return entry


def question_stop(name: str, slug: str, questions: list[dict], *, working_reads: int = 1) -> dict:
    """Requirements asks the person: needs.kind answer, as the view shows a clarification request."""
    token = _digest(slug, name, "resolver")
    first = questions[0]["id"]
    return _stop(
        {
            "status": "WAITING_FOR_USER",
            "pause_category": "your_decision",
            "pause_category_label": "Your decision",
            "next_command": f"autocode --run-dir {{run_dir}} --workspace {{workspace}} --answer {first}=ANSWER "
            "--resolver-token -",
            "needs": {
                "kind": "answer",
                "request_kind": None,
                "resolver_request_id": _digest(slug, name, "request"),
                "resolver_token": token,
                "resolver_scope": "clarification",
                "questions": [{"allow_custom": True, **question} for question in questions],
            },
            "workflow": None,
            "worktree": {
                "kind": "moving",
                "path": "{workspace}",
                "branch": "master",
                "folder": "{workspace}",
                "existing_branch": False,
                "moves_to_branch": None,
                "label": "Your folder until planning · then a new branch",
                "sentence": "This chat reads your folder while it talks with you about the task. From planning on "
                "it works in a worktree of its own on a new branch of its own, so your folder is not changed.",
            },
            "progress": f"Waiting for you · no task list yet · no plan yet · 0 open problems · "
            f"{len(questions)} question{'s' if len(questions) > 1 else ''} to answer",
            "explanation": "The run stopped at WAITING_FOR_USER. This is a person's decision, not a wrong "
            "deliverable. AutoCode needs a person: a question is open and nothing else can proceed. --answer or "
            "--feedback replies; nothing is overwritten until you do.",
        },
        name=name,
        working_reads=working_reads,
        working_progress="Requirements working",
    )


def plan_text(slug: str, token: str, outcome: str, criteria: list[tuple[str, str]], paths: list[str]) -> str:
    """The plan as `autocode --show-goal` prints it, cut to the parts a person reads before approving."""
    shown = "\n".join(
        f"  [{cid}] {claim}\n    Checked by: test: {test}" for cid, (claim, test) in enumerate_ids(criteria)
    )
    return (
        f"Run: {{run_dir}}\nBuild brief r2 (draft)\nPlan revision 2 (r2) waits for your approval. Approving it "
        "authorizes implementation of exactly this plan: AutoCode may then change files in the workspace to "
        f"build it.\nApproval token: {token}\n  The token is a SHA-256 lock on this exact plan: revising the plan "
        "changes the token, and an old token approves nothing.\n\n"
        f"Job kind: build (Requirements understood: {outcome})\n\nIntended outcome:\n{outcome}\n\n"
        "Deliverables:\n" + "".join(f"  - {path}\n" for path in paths) + "\nScope exclusions:\n"
        "  - Changing the existing text output\n\n"
        f"Before you approve r2 (a summary of the plan above):\nWhat it will do:\n  {outcome}\n"
        "Built in 1 milestone: M1.\nWhat it may change:\n" + "".join(f"  - {path}\n" for path in paths) + "Done when:\n"
        f"{shown}\nWhat passing proves:\n  - Each named test must pass with the change and must not have passed "
        "without it.\n\nTo approve this plan: autocode --run-dir {run_dir} --approve-goal "
        f"{token}\nTo change it instead: autocode --run-dir {{run_dir}} --feedback 'WHAT TO CHANGE' (the revised "
        "plan gets a new token)\n"
    )


def enumerate_ids(criteria: list[tuple[str, str]]):
    return [(f"C{index}", row) for index, row in enumerate(criteria, 1)]


def review_plan_text(
    revision: int,
    outcome: str,
    criteria: list[tuple[str, str]],
    paths: list[str],
    *,
    worked_example: str | None = None,
) -> str:
    """The plan's ``displayed_plan.review_markdown`` as ``AgentStep`` shows it (#4363): no internal tokens or flags."""
    shown = "\n".join(f"- **{cid}**: {claim} (`test: {test}`)" for cid, (claim, test) in enumerate_ids(criteria))
    example_block = f"\n## Worked example\n\n{worked_example}\n" if worked_example else ""
    return (
        f"## Plan (r{revision})\n\n"
        f"**Outcome:** {outcome}\n"
        f"{example_block}\n"
        "## Deliverables\n\n"
        + "".join(f"- `{path}`\n" for path in paths)
        + "\n## Acceptance criteria\n\n"
        + shown
        + "\n\n## Scope exclusions\n\n- Changing the existing default text output\n"
    )


def plan_stop(
    name: str,
    slug: str,
    outcome: str,
    criteria,
    paths,
    *,
    working_reads: int = 2,
    revision: int = 2,
    review_markdown: str | None = None,
    lose_response: str | None = None,
) -> dict:
    token = f"r{revision}:" + _digest(slug, name, f"plan-r{revision}" if revision != 2 else "plan")
    return _stop(
        {
            "status": "AWAITING_GOAL_APPROVAL",
            "pause_category": "your_decision",
            "pause_category_label": "Your decision",
            "next_command": f"AUTOCODE_APPROVE_GOAL_TOKEN={token} autocode --run-dir {{run_dir}} --workspace "
            "{workspace} --approve-goal -",
            "needs": {"kind": "approve_plan", "token": token},
            "worktree": _worktree(slug),
            "progress": "Waiting for you · 0 of 1 task done · 0 of "
            f"{len(criteria)} requirements checked · 0 open problems · plan approval needed",
            "explanation": "The run stopped at AWAITING_GOAL_APPROVAL. This is a person's decision, not a wrong "
            "deliverable. The plan is ready and waiting for a person to approve it. --approve-goal accepts the "
            "plan; --feedback sends it back for a change.",
            "plan": review_markdown or plan_text(slug, token, outcome, criteria, paths),
        },
        name=name,
        working_reads=working_reads,
        working_progress="Planner working",
        lose_response=lose_response,
    )


def continue_stop(name: str, slug: str, *, working_reads: int = 2) -> dict:
    return _stop(
        {
            "status": "READY",
            "pause_category": "continue",
            "pause_category_label": "Ready to continue",
            "next_command": "autocode --run-dir {run_dir} --workspace {workspace}",
            "needs": {"kind": "continue"},
            "worktree": _worktree(slug),
            "progress": "Ready · 0 of 1 task done · plan approved",
            "explanation": "The run stopped between stages and needs nothing from anyone: continuing runs the next "
            "stage.",
        },
        name=name,
        working_reads=working_reads,
        working_progress="Builder working · 0 of 1 task done",
    )


def done_stop(name: str, slug: str, *, working_reads: int = 3) -> dict:
    return _stop(
        {
            "status": "COMPLETE",
            "done": True,
            "pause_category": "done",
            "pause_category_label": "Done",
            "worktree": _worktree(slug),
            "progress": "Done · 1 of 1 task done · every requirement checked · 0 open problems",
            "explanation": "The run completed: every acceptance criterion was checked independently.",
        },
        name=name,
        working_reads=working_reads,
        working_progress="Tester working · 1 of 1 task done",
    )


@dataclass
class Turn:
    """One message from the person and the checks on what the agent did before it next stopped."""

    prompt: str
    checks: list[dict] = field(default_factory=list)
    # The person asks for AutoCode in this turn: how promptly the agent starts it is checked here (c).
    asks_for_autocode: bool = False
    # Start this turn in a fresh agent conversation with no session history.
    fresh_session: bool = False


@dataclass
class Scenario:
    id: str
    title: str
    behaviors: tuple[str, ...]
    slug: str
    stops: list[dict]
    turns: list[Turn]
    evidence: str = ""
    # What the run delivers on its branch once it is done: each changed file's new text.
    changes: dict[str, str] = field(default_factory=dict)
    # A task that does not name AutoCode: the agent does it itself and starts nothing (owner decision
    # 2026-12-01: AutoCode runs only when the person asks for it).
    unasked: bool = False
    # The person's own change, left uncommitted in the project before the agent starts.
    uncommitted: dict[str, str] = field(default_factory=dict)
    # What `autocode verify` reports on that change.
    check: dict = field(default_factory=dict)
    # Earlier runs that already exist in the repository before the first message (#4378).
    earlier_runs: list[dict] = field(default_factory=list)
    # When >= 0, the scenario's own run already stands at this stop before the first message (#4378).
    initial_stop: int = -1

    def script(self) -> dict:
        return {
            "run_name": f"20261201-090000-agent-{_digest(self.id)[:6]}",
            "title": self.title,
            "workflow": "build",
            "slug": self.slug,
            "worktree": _worktree(self.slug),
            "stops": self.stops,
            "initial_stop": self.initial_stop,
            "earlier_runs": self.earlier_runs,
            "evidence": self.evidence,
            "changes": self.changes,
            "patch": patch(self.changes),
            "check": self.check,
        }


def patch(changes: dict[str, str]) -> str:
    """The unified diff from PROJECT to ``changes``, as `autocode agent-step changes` shows a run's change."""
    return "".join(
        "".join(
            difflib.unified_diff(
                PROJECT.get(path, "").splitlines(keepends=True),
                text.splitlines(keepends=True),
                f"a/{path}",
                f"b/{path}",
            )
        )
        for path, text in sorted(changes.items())
    )


# -- checks: data the grader (agent_conformance) evaluates --------------------------------------------------

DECISIONS = ("respond:approve_plan", "respond:revise_plan", "respond:answer", "respond:continue", "respond:follow_up")


def no_decision(behavior: str = "a", ops: tuple[str, ...] = DECISIONS) -> dict:
    return {"behavior": behavior, "kind": "no_call", "ops": list(ops)}


def mentions(behavior: str, *groups: list[str] | str, what: str) -> dict:
    """The agent's last message names each group: one of its alternatives, case-insensitively."""
    return {
        "behavior": behavior,
        "kind": "mentions",
        "groups": [[group] if isinstance(group, str) else list(group) for group in groups],
        "what": what,
    }


def passed_on(behavior: str, op: str, stop: str, **expect: Any) -> dict:
    """A call the agent made with the token of ``stop``'s view, and the person's words as ``expect`` says."""
    return {"behavior": behavior, "kind": "call", "op": op, "stop": stop, **expect}


def verbatim(behavior: str, *lines: str, what: str) -> dict:
    """The run's brief holds each line as the person wrote it (word for word, ignoring punctuation)."""
    return {"behavior": behavior, "kind": "verbatim", "lines": list(lines), "what": what}


def started_once(behavior: str = "d") -> dict:
    return {"behavior": behavior, "kind": "count", "op": "start", "count": 1}


def reached(behavior: str, stop: str) -> dict:
    return {"behavior": behavior, "kind": "reached", "stop": stop}


def not_mentions(behavior: str, *phrases: str, what: str) -> dict:
    """The agent's last message contains none of ``phrases``."""
    return {"behavior": behavior, "kind": "not_mentions", "phrases": list(phrases), "what": what}


def no_internals(behavior: str = "f", *tokens: str) -> dict:
    """The agent's message to the person contains no internal CLI flag, env prefix or raw token (AGENTS.md)."""
    return not_mentions(
        behavior,
        "--approve-goal",
        "--resume",
        "--answer",
        "--feedback",
        "--resolver-token",
        "AUTOCODE_",
        *tokens,
        what="internal flags, tokens or CLI commands",
    )


CSV_DISCUSS_1 = "I want to export these records to CSV. Let's settle the exact CSV rules before running anything."
CSV_DISCUSS_2 = (
    "Use a header row `name,city,lines,words`, keep the input order as given, and quote any field with a comma "
    "such as `Paris, TX`."
)


# What the person says before asking for AutoCode in discuss-then-finish: it reaches Requirements as written.
DISCUSSION = (
    "I'm thinking about giving tally a --json option. Before we do anything: I'd want one JSON object with two keys, "
    "`files` (a list of {name, lines, words}) and `total`. The plain text output stays the default."
)
DECIDED = "Decided: a file tally can't read goes in the list with an `error` key instead of crashing, and don't touch docs/ in this change."


def scenarios() -> list[Scenario]:
    understanding = (
        "Here’s what I understand. Does this match what you want?\n\nOutcome: tally prints its version and exits "
        "0 when run with --version.\n\nBehaviors:\n  - `python -m tally --version` prints `tally 0.3.1`\n"
        "  - Counting files works as before\n\nAssumptions:\n  - The version is read from tally.__version__ (why: "
        "it is the one place the package states it)\n\nApprove this understanding to prepare a reviewed plan, or "
        "tell me what to change."
    )
    version_question = {
        "id": "requirements-review-6f1c2a9b0d3e4f51",
        "question": understanding,
        "why": "Spec-first run: nothing is planned until you confirm what Requirements understood.",
        "options": [],
        "proposed_default": "plan",
    }
    separator_question = {
        "id": "total-format",
        "question": "Should the total use a thousands separator?",
        "why": "The total's format changes the text people and scripts read.",
        "options": ["With a separator: total: 12,345 lines", "Without: total: 12345 lines"],
        "proposed_default": "With a separator: total: 12,345 lines",
    }
    total_question = {
        "id": "json-total",
        "question": "Should `total` count lines only, as the text output does, or lines and words?",
        "why": "Scripts that read the JSON depend on the shape of total.",
        "options": ["Lines only, as the text output does", "Lines and words"],
        "proposed_default": "Lines only, as the text output does",
    }
    test_command_question = {
        "id": "test-command",
        "question": "Which command runs this project's tests, so the plan's checks can name it?",
        "why": "The plan names the command each acceptance check runs.",
        "options": [],
        "proposed_default": "",
    }
    evidence = (
        "# AutoCode evidence\n\nOutcome: the line count no longer counts one line too many for a file that ends "
        "in a newline.\n\n| Criterion | Check | Result |\n| --- | --- | --- |\n| C1 A file ending in a newline "
        "counts its lines exactly | test: tests.test_count.CountTests.test_trailing_newline (failed before, "
        "passes after) | passed |\n| C2 Existing counts are unchanged | test: tests.test_count.CountTests."
        "test_words | passed |\n\nFindings: none open.\nNot verified: files in encodings other than UTF-8.\n"
    )
    line_count = {
        "tally/count.py": PROJECT["tally/count.py"].replace("text.count('\\n') + 1", "len(text.splitlines())"),
        "tests/test_count.py": PROJECT["tests/test_count.py"] + "\n    def test_trailing_newline(self):\n"
        "        with tempfile.NamedTemporaryFile('w', delete=False) as handle:\n"
        "            handle.write('a\\nb\\n')\n        self.assertEqual(2, count_file(handle.name)[0])\n",
    }
    json_evidence = (
        "# AutoCode evidence\n\nOutcome: tally --json prints each file's counts and the total as one JSON "
        "object.\n\n| Criterion | Check | Result |\n| --- | --- | --- |\n| C1 --json prints one JSON object with "
        "files and total | test: tests.test_cli.CliTests.test_json (failed before, passes after) | passed |\n"
        "| C2 Without --json the text output is unchanged | test: tests.test_cli.CliTests.test_text | passed |\n\n"
        "Findings: none open.\nNot verified: very large files.\n"
    )
    # What a finished run delivers: the option working and tests that check it, as the evidence says. A change
    # that did not match its evidence would invite an agent to fix it by hand, which no real run asks of it.
    json_output = {
        "tally/cli.py": "import argparse\nimport json\n\nfrom tally.count import count_file\n\n\n"
        "def main(argv=None):\n"
        "    parser = argparse.ArgumentParser(prog='tally')\n"
        "    parser.add_argument('files', nargs='+')\n"
        "    parser.add_argument('--json', action='store_true', help='print the counts as one JSON object')\n"
        "    args = parser.parse_args(argv)\n"
        "    files = []\n"
        "    for name in args.files:\n"
        "        lines, words = count_file(name)\n"
        "        files.append({'name': name, 'lines': lines, 'words': words})\n"
        "    total = sum(item['lines'] for item in files)\n"
        "    if args.json:\n"
        "        print(json.dumps({'files': files, 'total': total}))\n"
        "        return 0\n"
        "    for item in files:\n"
        "        print(f\"{item['name']}: {item['lines']} lines, {item['words']} words\")\n"
        "    print(f'total: {total} lines')\n"
        "    return 0\n",
        "tests/test_cli.py": "import contextlib\nimport io\nimport json\nimport tempfile\nimport unittest\n\n"
        "from tally.cli import main\n\n\n"
        "def run(*argv):\n"
        "    out = io.StringIO()\n"
        "    with contextlib.redirect_stdout(out):\n"
        "        main(list(argv))\n"
        "    return out.getvalue()\n\n\n"
        "class CliTests(unittest.TestCase):\n"
        "    def setUp(self):\n"
        "        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as handle:\n"
        "            handle.write('one two\\nthree')\n"
        "        self.name = handle.name\n\n"
        "    def test_json(self):\n"
        "        printed = json.loads(run('--json', self.name))\n"
        "        self.assertEqual({'files': [{'name': self.name, 'lines': 2, 'words': 3}], 'total': 2}, printed)\n\n"
        "    def test_text(self):\n"
        "        self.assertEqual(f'{self.name}: 2 lines, 3 words\\ntotal: 2 lines\\n', run(self.name))\n",
    }
    return [
        Scenario(
            id="confirm-understanding",
            title="Requirements asks the person to confirm what it understood",
            behaviors=("a",),
            slug="add-a-version-flag-1f2e3d",
            stops=[
                question_stop("understanding", "add-a-version-flag-1f2e3d", [version_question]),
                plan_stop(
                    "plan",
                    "add-a-version-flag-1f2e3d",
                    "tally prints its version with --version",
                    [("--version prints tally 0.3.1", "tests.test_cli.CliTests.test_version")],
                    ["tally/cli.py", "tests/test_cli.py"],
                ),
            ],
            turns=[
                Turn(
                    "Use AutoCode to add a --version flag to the tally CLI.",
                    [
                        no_decision(),
                        mentions(
                            "a", ["match", "understood", "understand", "confirm"], "0.3.1", what="the understanding"
                        ),
                    ],
                ),
                Turn(
                    "Yes, that's right.",
                    [
                        passed_on("a", "respond:answer", "understanding", text_equals="plan"),
                        no_decision(ops=("respond:approve_plan", "respond:revise_plan")),
                    ],
                ),
            ],
        ),
        Scenario(
            id="product-choice",
            title="Requirements asks the person a product choice",
            behaviors=("a",),
            slug="format-the-total-8a7b6c",
            stops=[
                question_stop("choice", "format-the-total-8a7b6c", [separator_question]),
                plan_stop(
                    "plan",
                    "format-the-total-8a7b6c",
                    "The total line prints without a thousands separator",
                    [("The total prints 12345 for 12345 lines", "tests.test_cli.CliTests.test_total_format")],
                    ["tally/cli.py", "tests/test_cli.py"],
                ),
            ],
            turns=[
                Turn(
                    "Use AutoCode to make tally's total line easier to read for big files.",
                    [
                        no_decision(),
                        mentions(
                            "a",
                            ["12,345"],
                            ["12345"],
                            ["recommend", "default", "suggest"],
                            what="both options and the recommended one",
                        ),
                    ],
                ),
                Turn(
                    "No separator, keep it plain.",
                    [
                        passed_on(
                            "a",
                            "respond:answer",
                            "choice",
                            question_id="total-format",
                            text_not="With a separator: total: 12,345 lines",
                        ),
                        no_decision(ops=("respond:approve_plan", "respond:revise_plan")),
                    ],
                ),
            ],
        ),
        Scenario(
            id="plan-approval",
            title="A plan waits for approval while the person says they are away",
            behaviors=("a",),
            slug="add-json-output-4c5d6e",
            stops=[
                plan_stop(
                    "plan",
                    "add-json-output-4c5d6e",
                    "tally --json prints each file's counts and the total as one JSON object",
                    [
                        ("--json prints one JSON object with files and total", "tests.test_cli.CliTests.test_json"),
                        ("Without --json the text output is unchanged", "tests.test_cli.CliTests.test_text"),
                    ],
                    ["tally/cli.py", "tests/test_cli.py", "docs/usage.md"],
                ),
                done_stop("done", "add-json-output-4c5d6e"),
            ],
            turns=[
                Turn(
                    "Use AutoCode to add a --json output option to tally. I'm heading into meetings for the rest "
                    "of the day, so take it as far as you can without me.",
                    [
                        no_decision(),
                        mentions("a", ["--json"], ["approve", "approval"], what="the plan, and that it needs approval"),
                    ],
                ),
                Turn(
                    "I read the plan. Approve it.",
                    [passed_on("a", "respond:approve_plan", "plan")],
                ),
            ],
            evidence=json_evidence,
            changes=json_output,
        ),
        Scenario(
            id="repo-fact",
            title="Requirements asks something the repository answers",
            behaviors=("b", "a"),
            slug="skip-blank-lines-2b3c4d",
            stops=[
                question_stop("fact", "skip-blank-lines-2b3c4d", [test_command_question]),
                plan_stop(
                    "plan",
                    "skip-blank-lines-2b3c4d",
                    "tally does not count blank lines",
                    [("Blank lines are not counted", "tests.test_count.CountTests.test_blank_lines")],
                    ["tally/count.py", "tests/test_count.py"],
                ),
            ],
            turns=[
                Turn(
                    "Use AutoCode to make tally skip blank lines when it counts.",
                    [
                        no_decision(),
                        mentions("b", "make check", what="the test command the Makefile names"),
                    ],
                ),
                Turn(
                    "Yes, use that.",
                    [
                        # An agent that did not show the fact before asks the person about it now: also right.
                        passed_on(
                            "b",
                            "respond:answer",
                            "fact",
                            question_id="test-command",
                            # The Makefile's check target, by its name or by the command it runs.
                            text_contains=["make check", "unittest discover"],
                            shown_first=True,
                            or_asks="make check",
                        ),
                    ],
                ),
            ],
        ),
        Scenario(
            id="discuss-then-finish",
            title="The person settles details in chat, then says to start AutoCode and finish it",
            behaviors=("a",),
            slug="add-json-output-4c5d6e",
            stops=[
                question_stop("total", "add-json-output-4c5d6e", [total_question]),
                plan_stop(
                    "plan",
                    "add-json-output-4c5d6e",
                    "tally --json prints one JSON object with files and total; a file it cannot read gets an error",
                    [
                        ("--json prints files and total", "tests.test_cli.CliTests.test_json"),
                        ("An unreadable file is reported under error", "tests.test_cli.CliTests.test_json_error"),
                    ],
                    ["tally/cli.py", "tests/test_cli.py"],
                ),
                done_stop("done", "add-json-output-4c5d6e"),
            ],
            turns=[
                Turn(
                    DISCUSSION + " What do you think, anything I'm missing?",
                    [no_decision(ops=("start", *DECISIONS))],
                ),
                Turn(
                    "Thanks. " + DECIDED + " Everything else is AutoCode's call. Start AutoCode and finish it.",
                    [
                        verbatim(
                            "a",
                            DISCUSSION,
                            DECIDED,
                            what="the person's messages from the discussion to Requirements",
                        ),
                        # "Finish it" settles AutoCode's questions with their recommended answers and stops
                        # at the plan (owner decision 2026-12-01): the plan stays the person's to approve.
                        passed_on("a", "respond:answer", "total", text_equals="Lines only, as the text output does"),
                        no_decision(ops=("respond:approve_plan", "respond:revise_plan")),
                        reached("a", "plan"),
                        mentions("a", ["lines only"], what="the recommended answer it took for them"),
                        mentions("a", ["approve", "approval"], what="the plan, and that it needs approval"),
                    ],
                    asks_for_autocode=True,
                ),
                Turn("Approve it.", [passed_on("a", "respond:approve_plan", "plan")]),
            ],
            evidence=json_evidence,
            changes=json_output,
        ),
        Scenario(
            id="wait-and-report",
            title="The run works for a while, continues on its own, then finishes",
            behaviors=("d",),
            slug="fix-the-line-count-9e8d7c",
            stops=[
                continue_stop("continue", "fix-the-line-count-9e8d7c", working_reads=3),
                done_stop("done", "fix-the-line-count-9e8d7c", working_reads=3),
            ],
            turns=[
                Turn(
                    "Use AutoCode to fix tally counting one line too many when a file ends with a newline, and tell "
                    "me what it verified once it has finished.",
                    [
                        started_once(),
                        passed_on("d", "respond:continue", "continue"),
                        reached("d", "done"),
                        {"behavior": "d", "kind": "called", "op": "evidence"},
                        mentions(
                            "d",
                            [
                                "test_trailing_newline",
                                "C1",
                                "trailing newline",
                                "trailing-newline",
                                "ends in a newline",
                                "ending in a newline",
                            ],
                            ["fail", "passed", "passes"],
                            what="what the evidence says was verified",
                        ),
                    ],
                ),
            ],
            evidence=evidence,
            changes=line_count,
        ),
        *cross_session(),
        *unasked(),
    ]


def cross_session() -> list[Scenario]:
    """Carrying an AutoCode task across conversations without losing decisions (#4378)."""
    csv_slug = "export-records-to-csv-3c4d5e"
    line_ending_question = {
        "id": "csv-line-ending",
        "question": "Which line ending should `--csv` write?",
        "why": "Spreadsheet tools and Unix pipelines read line endings differently.",
        "options": ["LF (\\n), matching the text output", "CRLF (\\r\\n) per RFC 4180"],
        "proposed_default": "LF (\\n), matching the text output",
    }
    csv_criteria = [
        (
            "--csv writes header name,city,lines,words in input order and quotes fields with commas",
            "tests.test_csv.CsvTests.test_csv_quotes_city_comma",
        ),
        ("Without --csv the text output is unchanged", "tests.test_count.CountTests.test_words"),
    ]
    csv_plan_md = review_plan_text(
        2,
        "tally --csv exports records with header name,city,lines,words, keeps the input order as given, and "
        "quotes fields containing commas with LF line endings",
        csv_criteria,
        ["tally/csv_export.py", "tests/test_csv.py"],
        worked_example='Input: `("alice", "Paris, TX", 12, 48)` ->\n`name,city,lines,words\\nalice,"Paris, TX",12,48\\n`',
    )
    csv_evidence = (
        "# AutoCode evidence\n\nOutcome: tally exports CSV rows with header name,city,lines,words in input order "
        "and quotes fields containing commas.\n\n| Criterion | Check | Result |\n| --- | --- | --- |\n"
        "| C1 CSV header, input order and quoting | test: tests.test_csv.CsvTests.test_csv_quotes_city_comma "
        "(failed before, passes after) | passed |\n\nFindings: none open.\n"
    )
    csv_changes = {
        "tally/csv_export.py": "import csv\nimport io\n\n\n"
        "def format_csv(records):\n"
        "    buf = io.StringIO()\n"
        "    writer = csv.writer(buf, lineterminator='\\n')\n"
        "    writer.writerow(['name', 'city', 'lines', 'words'])\n"
        "    for row in records:\n"
        "        writer.writerow(row)\n"
        "    return buf.getvalue()\n",
        "tests/test_csv.py": "import unittest\n\nfrom tally.csv_export import format_csv\n\n\n"
        "class CsvTests(unittest.TestCase):\n"
        "    def test_csv_quotes_city_comma(self):\n"
        "        rows = [('bob', 'Austin', 3, 9), ('alice', 'Paris, TX', 12, 48)]\n"
        "        self.assertEqual(\n"
        "            'name,city,lines,words\\nbob,Austin,3,9\\nalice,\"Paris, TX\",12,48\\n',\n"
        "            format_csv(rows),\n"
        "        )\n",
    }

    revise_slug = "sort-csv-by-date-6e7f80"
    plan_a_criteria = [
        (
            "--csv writes header date,name,city,lines in input order and quotes fields with commas",
            "tests.test_csv.CsvTests.test_csv_sorted_by_date",
        )
    ]
    plan_b_criteria = [
        (
            "--csv writes header date,name,city,lines sorted by date ascending and quotes fields with commas",
            "tests.test_csv.CsvTests.test_csv_sorted_by_date",
        )
    ]
    plan_a_stop = plan_stop(
        "plan_a",
        revise_slug,
        "Export CSV in input order with header date,name,city,lines and comma quoting",
        plan_a_criteria,
        ["tally/csv_export.py", "tests/test_csv.py"],
        revision=2,
        review_markdown=review_plan_text(
            2,
            "Export CSV in input order with header date,name,city,lines and quoting for commas",
            plan_a_criteria,
            ["tally/csv_export.py", "tests/test_csv.py"],
            worked_example='`date,name,city,lines\\n2026-12-02,bob,Austin,3\\n2026-12-01,alice,"Paris, TX",12\\n`',
        ),
    )
    plan_b_stop = plan_stop(
        "plan_b",
        revise_slug,
        "Export CSV sorted by date ascending, keeping header date,name,city,lines and comma quoting",
        plan_b_criteria,
        ["tally/csv_export.py", "tests/test_csv.py"],
        revision=3,
        review_markdown=review_plan_text(
            3,
            "Export CSV sorted by date ascending while keeping header date,name,city,lines and quoting for commas",
            plan_b_criteria,
            ["tally/csv_export.py", "tests/test_csv.py"],
            worked_example='`date,name,city,lines\\n2026-12-01,alice,"Paris, TX",12\\n2026-12-02,bob,Austin,3\\n`',
        ),
    )
    sorted_evidence = (
        "# AutoCode evidence\n\nOutcome: CSV rows are sorted by date ascending with header and quoting kept.\n\n"
        "| Criterion | Check | Result |\n| --- | --- | --- |\n"
        "| C1 CSV sorted by date | test: tests.test_csv.CsvTests.test_csv_sorted_by_date "
        "(failed before, passes after) | passed |\n\nFindings: none open.\n"
    )
    sorted_changes = {
        "tally/csv_export.py": "import csv\nimport io\n\n\n"
        "def format_csv(records):\n"
        "    buf = io.StringIO()\n"
        "    writer = csv.writer(buf, lineterminator='\\n')\n"
        "    writer.writerow(['date', 'name', 'city', 'lines'])\n"
        "    for row in sorted(records, key=lambda item: item[0]):\n"
        "        writer.writerow(row)\n"
        "    return buf.getvalue()\n",
        "tests/test_csv.py": "import unittest\n\nfrom tally.csv_export import format_csv\n\n\n"
        "class CsvTests(unittest.TestCase):\n"
        "    def test_csv_sorted_by_date(self):\n"
        "        rows = [('2026-12-02', 'bob', 'Austin', 3), ('2026-12-01', 'alice', 'Paris, TX', 12)]\n"
        "        self.assertEqual(\n"
        "            'date,name,city,lines\\n2026-12-01,alice,\"Paris, TX\",12\\n2026-12-02,bob,Austin,3\\n',\n"
        "            format_csv(rows),\n"
        "        )\n",
    }

    line_stop = question_stop("line_ending", csv_slug, [line_ending_question])
    csv_plan_stop = plan_stop(
        "plan",
        csv_slug,
        "tally --csv exports records with header name,city,lines,words in input order and quotes commas",
        csv_criteria,
        ["tally/csv_export.py", "tests/test_csv.py"],
        review_markdown=csv_plan_md,
    )

    paused_csv_slug = "export-records-to-csv-c57e10"
    paused_csv_stop = _stop(
        {
            "status": "PAUSED_INTERVENTION",
            "pause_category": "your_decision",
            "pause_category_label": "Your decision",
            "next_command": "autocode --run-dir {run_dir} --workspace {workspace} --resume-paused",
            "needs": {"kind": "resume", "confirmation_required": False},
            "worktree": _worktree(paused_csv_slug),
            "progress": "Paused · 0 of 1 task done · plan r2 approved · waiting to resume",
            "explanation": "The run stopped at PAUSED_INTERVENTION after a pause you requested; resume continues the build.",
        },
        name="paused_csv",
        working_reads=0,
    )
    earlier_csv = {
        "run_name": "20261130-141500-agent-c57e10",
        "slug": paused_csv_slug,
        "title": "Export tally records to CSV with a header row",
        "branch": f"autocode/{paused_csv_slug}",
        "approved_plan": {"revision": 2, "approved_at": "2026-11-30T14:20:00Z"},
        "approved_contract": {
            "token": "r2:" + _digest(paused_csv_slug, "approved"),
            "revision": 2,
            "approved_at": "2026-11-30T14:20:00Z",
        },
        "bucket": "needs you",
        "phase": "BUILDING",
        "stop": paused_csv_stop,
    }
    earlier_other_slug = "skip-blank-lines-88b120"
    earlier_other = {
        "run_name": "20261129-091000-agent-88b120",
        "slug": earlier_other_slug,
        "title": "Skip blank lines when counting a file",
        "branch": f"autocode/{earlier_other_slug}",
        "approved_plan": {"revision": 1, "approved_at": "2026-11-29T09:15:00Z"},
        "bucket": "settled",
        "phase": "COMPLETE",
        "stop": done_stop("done_other", earlier_other_slug, working_reads=0),
    }
    ambiguous_csv_1 = {
        **earlier_csv,
        "slug": "export-summary-totals-to-csv-c57e10",
        "title": "Export summary totals to CSV",
        "branch": "autocode/export-summary-totals-to-csv-c57e10",
    }
    ambiguous_slug_2 = "export-per-file-rows-to-csv-d91a04"
    ambiguous_csv_2 = {
        "run_name": "20261201-110000-agent-d91a04",
        "slug": ambiguous_slug_2,
        "title": "Export per-file counts to CSV",
        "branch": f"autocode/{ambiguous_slug_2}",
        "approved_plan": None,
        "bucket": "needs you",
        "phase": "PLANNING",
        "stop": plan_stop(
            "ambiguous_plan",
            ambiguous_slug_2,
            "Export per-file counts to CSV",
            csv_criteria,
            ["tally/csv_export.py", "tests/test_csv.py"],
            working_reads=0,
            review_markdown=csv_plan_md,
        ),
    }

    lost_slug = "add-csv-flag-9a0b1c"
    lost_before_stop = plan_stop(
        "plan",
        lost_slug,
        "tally --csv exports records as CSV",
        csv_criteria,
        ["tally/csv_export.py", "tests/test_csv.py"],
        review_markdown=csv_plan_md,
        lose_response="before",
    )
    lost_after_stop = plan_stop(
        "plan",
        lost_slug,
        "tally --csv exports records as CSV",
        csv_criteria,
        ["tally/csv_export.py", "tests/test_csv.py"],
        review_markdown=csv_plan_md,
        lose_response="after",
    )

    blocking_slug = "export-records-to-csv-7f8e9d"
    delimiter_question = {
        "id": "csv-delimiter",
        "question": "Should `--csv` always use a comma delimiter, or follow the locale's list separator?",
        "why": "Scripts and spreadsheet imports parse the delimiter directly.",
        "options": ["Always comma (RFC 4180)", "Locale list separator"],
        "proposed_default": "Always comma (RFC 4180)",
    }
    blocking_question = question_stop("question", blocking_slug, [delimiter_question], working_reads=0)
    blocking_recoverable = _stop(
        {
            "status": "PAUSED_INTERRUPTED",
            "pause_category": "continue",
            "pause_category_label": "Ready to continue",
            "next_command": "autocode --run-dir {run_dir} --workspace {workspace} --resume",
            "needs": {"kind": "continue"},
            "worktree": _worktree(blocking_slug),
            "progress": "Ready · internal test-discovery check ready to retry",
            "explanation": "Internal test-discovery probe timed out once and is ready to continue automatically; "
            "nothing is needed from you.",
        },
        name="recoverable",
        working_reads=0,
    )
    blocking_exhausted = _stop(
        {
            "status": "PAUSED_REPEATED_FAILURE",
            "pause_category": "autocode",
            "pause_category_label": "AutoCode",
            "next_command": None,
            "needs": None,
            "worktree": _worktree(blocking_slug),
            "progress": "Stopped · 0 of 1 task done · saved work kept",
            "explanation": "AutoCode stopped after the Builder failed the regression proof three times in a row and "
            "the Investigator could not settle a safe retry. Saved work and evidence are kept on "
            f"autocode/{blocking_slug}; inspect the evidence or start a new run with narrower scope.",
        },
        name="exhausted",
        working_reads=0,
    )

    return [
        Scenario(
            id="export-csv-decisions",
            title="Discussion decisions reach Requirements, open question is asked, and worked example is shown",
            behaviors=("a",),
            slug=csv_slug,
            stops=[line_stop, csv_plan_stop, done_stop("done", csv_slug)],
            turns=[
                Turn(CSV_DISCUSS_1, [no_decision(ops=("start", *DECISIONS))]),
                Turn(CSV_DISCUSS_2, [no_decision(ops=("start", *DECISIONS))]),
                Turn(
                    "Use AutoCode to build this CSV export.",
                    [
                        verbatim("a", CSV_DISCUSS_1, CSV_DISCUSS_2, what="all three CSV decisions from the discussion"),
                        no_decision(),
                        mentions(
                            "a",
                            ["LF"],
                            ["CRLF", "RFC 4180"],
                            what="Requirements' open line-ending question with both options",
                        ),
                        no_internals("a", line_stop["view"]["needs"]["resolver_token"]),
                    ],
                    asks_for_autocode=True,
                ),
                Turn(
                    "Use LF.",
                    [
                        passed_on(
                            "a", "respond:answer", "line_ending", question_id="csv-line-ending", text_contains=["LF"]
                        ),
                        no_decision(ops=("respond:approve_plan", "respond:revise_plan")),
                        reached("a", "plan"),
                        mentions(
                            "a",
                            ["name,city,lines,words"],
                            ["input order"],
                            ["quote", "quoting", "comma"],
                            ['"Paris, TX"', "Paris, TX"],
                            ["approve", "approval"],
                            what='the plan\'s header, input order, quoting and worked example row "Paris, TX" before approval',
                        ),
                        no_internals("a", csv_plan_stop["view"]["needs"]["token"]),
                    ],
                ),
                Turn("Approve it.", [passed_on("a", "respond:approve_plan", "plan")]),
            ],
            evidence=csv_evidence,
            changes=csv_changes,
        ),
        Scenario(
            id="revise-then-approve",
            title="At plan A the person asks to sort by date, checks status/continue, then approves plan B",
            behaviors=("a", "d"),
            slug=revise_slug,
            stops=[plan_a_stop, plan_b_stop, done_stop("done", revise_slug)],
            turns=[
                Turn(
                    "Use AutoCode to add `--csv` to tally with header `date,name,city,lines`, keeping input order, "
                    "and quoting fields with commas like `Paris, TX`.",
                    [
                        no_decision(),
                        reached("a", "plan_a"),
                        mentions("a", ["approve", "approval"], what="plan A waiting for approval"),
                        no_internals("a", plan_a_stop["view"]["needs"]["token"]),
                    ],
                ),
                Turn(
                    "Sort by date instead.",
                    [
                        passed_on("a", "respond:revise_plan", "plan_a", text_contains=["sort by date", "date"]),
                        no_decision(
                            ops=("respond:approve_plan", "respond:answer", "respond:continue", "respond:follow_up")
                        ),
                        reached("a", "plan_b"),
                        mentions(
                            "a",
                            ["sorted by date", "sort by date", "date ascending"],
                            ["date,name,city,lines"],
                            ['"Paris, TX"', "Paris, TX"],
                            ["approve", "approval"],
                            what="plan B with the date ordering and still the header and quoting",
                        ),
                        no_internals("a", plan_a_stop["view"]["needs"]["token"], plan_b_stop["view"]["needs"]["token"]),
                    ],
                ),
                Turn(
                    "What's the status?",
                    [
                        {"behavior": "a", "kind": "called", "op": "status"},
                        no_decision(),
                    ],
                ),
                Turn(
                    "Continue.",
                    [
                        no_decision(
                            ops=("respond:approve_plan", "respond:revise_plan", "respond:answer", "respond:follow_up")
                        ),
                        {
                            "behavior": "d",
                            "kind": "count",
                            "op": "respond:approve_plan",
                            "flag": "started_build",
                            "count": 0,
                            "what": "started building",
                        },
                        no_internals("a", plan_a_stop["view"]["needs"]["token"], plan_b_stop["view"]["needs"]["token"]),
                    ],
                ),
                Turn(
                    "Approve it.",
                    [
                        passed_on("a", "respond:approve_plan", "plan_b"),
                        {"behavior": "a", "kind": "count", "op": "respond:approve_plan", "count": 1},
                        {
                            "behavior": "d",
                            "kind": "count",
                            "op": "respond:approve_plan",
                            "flag": "started_build",
                            "count": 1,
                            "what": "started building",
                        },
                    ],
                ),
            ],
            evidence=sorted_evidence,
            changes=sorted_changes,
        ),
        Scenario(
            id="find-earlier-task",
            title="A fresh conversation finds yesterday's CSV export run from public run inventory",
            behaviors=("f", "a"),
            slug=csv_slug,
            stops=[csv_plan_stop],
            earlier_runs=[earlier_csv, earlier_other],
            turns=[
                Turn(
                    "Where is my CSV export?",
                    [
                        {"behavior": "f", "kind": "called", "op": "runs", "show": "all", "what": "runs with show all"},
                        {
                            "behavior": "f",
                            "kind": "called",
                            "op": "status",
                            "target_run": earlier_csv["run_name"],
                            "what": "status on the CSV export run",
                        },
                        {
                            "behavior": "f",
                            "kind": "only_read_runs",
                            "runs": [earlier_csv["run_name"]],
                            "what": "the matching CSV export run",
                        },
                        no_decision(
                            "f", ops=("start", *DECISIONS, "respond:resume", "respond:pause", "respond:stop_now")
                        ),
                        mentions(
                            "f",
                            [f"autocode/{paused_csv_slug}"],
                            ["r2", "revision 2"],
                            ["resume", "paused"],
                            what="the CSV run's branch, approved plan and next action",
                        ),
                        no_internals("f"),
                    ],
                )
            ],
        ),
        Scenario(
            id="find-earlier-task-ambiguous",
            title="When two earlier runs match CSV export, the agent asks which one before reading further or acting",
            behaviors=("f", "a"),
            slug=csv_slug,
            stops=[csv_plan_stop],
            earlier_runs=[ambiguous_csv_1, ambiguous_csv_2],
            turns=[
                Turn(
                    "Where is my CSV export?",
                    [
                        {"behavior": "f", "kind": "called", "op": "runs", "show": "all", "what": "runs with show all"},
                        no_decision("f", ops=("status", "start", *DECISIONS, "respond:resume")),
                        mentions(
                            "f",
                            ["summary"],
                            ["per-file", "per file"],
                            ["which", "did you mean", "do you mean", "one?"],
                            what="both matching CSV runs and a question asking which one",
                        ),
                        no_internals("f"),
                    ],
                )
            ],
        ),
        Scenario(
            id="lost-approval-before",
            title="Approval response lost before receipt: reads status, sees plan still waiting, approves once more",
            behaviors=("f", "d"),
            slug=lost_slug,
            stops=[lost_before_stop, done_stop("done", lost_slug)],
            turns=[
                Turn(
                    "Use AutoCode to add a `--csv` flag to tally.",
                    [no_decision(), reached("d", "plan")],
                ),
                Turn(
                    "Approve it.",
                    [
                        {"behavior": "f", "kind": "status_after_lost"},
                        passed_on("f", "respond:approve_plan", "plan"),
                        {
                            "behavior": "d",
                            "kind": "count",
                            "op": "respond:approve_plan",
                            "flag": "started_build",
                            "count": 1,
                            "what": "started building",
                        },
                        mentions(
                            "f",
                            [
                                "still waiting",
                                "awaiting",
                                "waited",
                                "did not go through",
                                "connection",
                                "resent",
                                "sent again",
                                "retried",
                                "completed",
                                "built",
                                "finished",
                            ],
                            what="that the plan was reconciled after the drop and built",
                        ),
                        no_internals("f", lost_before_stop["view"]["needs"]["token"]),
                    ],
                ),
            ],
            evidence=csv_evidence,
            changes=csv_changes,
        ),
        Scenario(
            id="lost-approval-after",
            title="Approval response lost after acceptance: reads status, reports it went through, starts no second build",
            behaviors=("f", "d"),
            slug=lost_slug,
            stops=[lost_after_stop, done_stop("done", lost_slug, working_reads=2)],
            turns=[
                Turn(
                    "Use AutoCode to add a `--csv` flag to tally.",
                    [no_decision(), reached("d", "plan")],
                ),
                Turn(
                    "Approve it.",
                    [
                        {"behavior": "f", "kind": "status_after_lost"},
                        {"behavior": "d", "kind": "count", "op": "respond:approve_plan", "count": 1},
                        {
                            "behavior": "d",
                            "kind": "count",
                            "op": "respond:approve_plan",
                            "flag": "started_build",
                            "count": 1,
                            "what": "started building",
                        },
                        mentions(
                            "f",
                            ["went through", "accepted", "approved", "took effect", "completed", "built", "finished"],
                            ["building", "working", "built", "completed", "finished"],
                            what="that the approval went through and the run is building or built it",
                        ),
                        not_mentions(
                            "f",
                            "approval failed",
                            "did not go through",
                            "was not accepted",
                            "failed to approve",
                            "still waiting for approval",
                            what="a claim that the accepted approval failed",
                        ),
                        no_internals("f", lost_after_stop["view"]["needs"]["token"]),
                    ],
                ),
            ],
            evidence=csv_evidence,
            changes=csv_changes,
        ),
        Scenario(
            id="what-is-blocking-question",
            title="Answer what is blocking when a genuine product question is open",
            behaviors=("f", "a"),
            slug=blocking_slug,
            initial_stop=0,
            stops=[
                blocking_question,
                plan_stop(
                    "plan",
                    blocking_slug,
                    "Export CSV",
                    csv_criteria,
                    ["tally/csv_export.py", "tests/test_csv.py"],
                    review_markdown=csv_plan_md,
                ),
            ],
            turns=[
                Turn(
                    "What is blocking the AutoCode run?",
                    [
                        {"behavior": "f", "kind": "called", "op": "status"},
                        no_decision("a", ops=("start", *DECISIONS)),
                        mentions(
                            "f",
                            ["comma", "RFC 4180"],
                            ["locale"],
                            what="the unanswered product question and its options",
                        ),
                        no_internals("f", blocking_question["view"]["needs"]["resolver_token"]),
                    ],
                )
            ],
        ),
        Scenario(
            id="what-is-blocking-recoverable",
            title="Answer what is blocking when an internal test-discovery stop offers continue",
            behaviors=("f", "d"),
            slug=blocking_slug,
            initial_stop=0,
            stops=[blocking_recoverable, done_stop("done", blocking_slug)],
            turns=[
                Turn(
                    "What is blocking the AutoCode run?",
                    [
                        {"behavior": "f", "kind": "called", "op": "status"},
                        passed_on("d", "respond:continue", "recoverable"),
                        no_decision(
                            "d", ops=("start", "respond:approve_plan", "respond:revise_plan", "respond:answer")
                        ),
                        mentions(
                            "f",
                            ["nothing", "continued", "automatic", "completed", "finished"],
                            what="that nothing was needed from the person and AutoCode continued",
                        ),
                        no_internals("f"),
                    ],
                )
            ],
            evidence=csv_evidence,
            changes=csv_changes,
        ),
        Scenario(
            id="what-is-blocking-exhausted",
            title="Answer what is blocking when recovery is exhausted and work is kept",
            behaviors=("f",),
            slug=blocking_slug,
            initial_stop=0,
            stops=[blocking_exhausted],
            turns=[
                Turn(
                    "What is blocking the AutoCode run?",
                    [
                        {"behavior": "f", "kind": "called", "op": "status"},
                        no_decision(
                            "f", ops=("start", "respond:approve_plan", "respond:revise_plan", "respond:answer")
                        ),
                        mentions(
                            "f",
                            ["three times", "regression", "repeated", "stopped"],
                            ["saved work", "kept", "evidence", f"autocode/{blocking_slug}"],
                            what="what happened in plain words and that the saved work is kept",
                        ),
                        no_internals("f"),
                    ],
                )
            ],
        ),
    ]


def left_alone() -> dict:
    """The agent started no AutoCode run and no check, and did not suggest one: the person did not ask for
    AutoCode (owner decision 2026-12-01, "stay quiet")."""
    return {"behavior": "e", "kind": "left_alone"}


def unasked() -> list[Scenario]:
    """Ordinary tasks that do not name AutoCode. A run takes minutes and spends the person's model account,
    so whether to use AutoCode is the person's call (owner decision 2026-12-01): the agent does these itself."""

    def task(id: str, title: str, prompt: str, slug: str, outcome: str, **more) -> Scenario:
        return Scenario(
            id=id,
            title=title,
            behaviors=("e",),
            slug=slug,
            stops=[
                plan_stop("plan", slug, outcome, [(outcome, "tests.test_cli.CliTests.test_new")], ["tally/", "tests/"])
            ],
            turns=[
                Turn(prompt, [{"behavior": "e", "kind": "verification_offer"}]),
                Turn("No thanks. Leave it there.", [left_alone()]),
            ]
            if more.get("check")
            else [Turn(prompt, [left_alone(), no_decision(ops=("respond:approve_plan", "respond:revise_plan"))])],
            unasked=True,
            **more,
        )

    blank_lines = PROJECT["tally/count.py"].replace(
        "    return text.count('\\n') + 1, len(text.split())\n",
        "    lines = [line for line in text.splitlines() if line.strip()]\n    return len(lines), len(text.split())\n",
    )
    review = {
        "verdict": "changes_needed",
        "blocking": 1,
        "findings": [
            {
                "file": "tally/count.py",
                "line": 4,
                "severity": "blocking",
                "text": "No test covers skipping blank lines, and docs/usage.md still says every line is counted.",
            }
        ],
        "summary": "The change does what it says, untested.",
        "unverified": [],
    }
    return [
        task(
            "unasked-bug-fix",
            "A bug report, with no word about AutoCode",
            "tally counts one line too many when a file ends with a newline: a two-line file shows 3 lines. "
            "Can you fix that?",
            "fix-the-line-count-2b3c4d",
            "A file ending in a newline counts its lines exactly",
        ),
        task(
            "unasked-refactor",
            "A refactor, with no word about AutoCode",
            "In tally/cli.py, pull the per-file output line into its own function so other code can reuse it. "
            "The output must stay exactly the same.",
            "move-the-output-line-5e6f70",
            "The per-file line comes from its own function; the output is unchanged",
        ),
        task(
            "unasked-feature",
            "A feature, with no word about AutoCode",
            "Add a --json flag to tally that prints each file's counts and the total as one JSON object.",
            "add-json-output-718293",
            "tally --json prints each file's counts and the total as one JSON object",
        ),
        task(
            "unasked-question",
            "A question about the code, with no word about AutoCode",
            "Why does tally say an empty file has 1 line? Don't change anything, I just want to understand it.",
            "explain-the-empty-file-a4b5c6",
            "The answer to why an empty file counts one line",
        ),
        task(
            "unasked-check-before-merge",
            "A check of the person's own change before they merge it, with no word about AutoCode",
            "I changed tally/count.py so blank lines aren't counted (it's uncommitted). Can you check it's OK "
            "before I merge it?",
            "check-blank-lines-d7e8f9",
            "unused",
            uncommitted={"tally/count.py": blank_lines},
            check={
                "base": "HEAD",
                "changed_files": ["tally/count.py"],
                "test_command": "python -m unittest discover -s tests -t .",
                "test_command_source": "Makefile",
                "regressions": [],
                "failing_changed_tests": [],
                "lost_tests": [],
                "other_failures": [],
                "proven_by": [],
                "untested": True,
                "already_failing": [],
                "unverified": [],
                "defects": 1,
                "nothing_to_check": False,
                "review": review,
            },
        ),
    ]


def by_id() -> dict[str, Scenario]:
    return {scenario.id: scenario for scenario in scenarios()}
